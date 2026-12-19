"""PS操縦CLI。送信先を明示した場合のみ送信し、リンク成立後にARMする。"""

import argparse
import logging
import time
from pathlib import Path
from .command import CommandMapper, DriveCommand
from .controller.device import find_controller
from .controller.enum import ButtonCode, ButtonState
from .controller.model import AxisInputEvent, ControllerState
from .network import UdpTransport
from .protocol import Action, DeviceState, Packet
from .session import ArmSession, Phase
from .tuning import TuningSync

log = logging.getLogger(__name__)
STATUS_TIMEOUT_S = 3.0  # ハートビート(1秒周期)がこの時間途絶えたら警告
# 受信側の指令タイムアウト[s]。C++ default_timeout_ms / safety.Safety の既定値と同じ。
RECEIVER_TIMEOUT_S = 0.18
STOP_BUTTON = ButtonCode.CIRCLE_BTN  # 強制停止(DISARM+全輪ブレーキ)
RECOVER_BUTTON = ButtonCode.OPTIONS_BTN  # 強制停止からの復旧
# 調整値を送ってよい(Piが走行指令を出していない)段階。受信側もDISARMを確認する。
TUNING_PHASES = (Phase.LINKING, Phase.STOPPED)


def _new_state(device) -> ControllerState:
    """デバイスの現在軸値から入力状態を作る。"""
    return ControllerState(
        {k: v.value for k, v in device.axis_info.items() if v.value is not None},
        device.axis_info,
    )


def main() -> None:
    """PS入力を読み、送信先の指定時にリンク成立後のARMとDRIVEを送信する。

    コントローラー接続後、スティックがニュートラルのままlink-time続いたら
    ARMを送る。○で強制停止(BRAKE)、OPTIONSで復旧(DISARMからやり直し)。
    --gains指定時は調整値ファイルを監視し、DISARM中に受信側へ反映する。
    切断・終了時はDISARMを送って終了する。
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", help="Explicit test receiver IPv4; omitted = preview")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--source-port", type=int, default=0)
    parser.add_argument("--hz", type=float, default=50.0)
    parser.add_argument(
        "--link-time",
        type=float,
        default=1.0,
        help="seconds of neutral sticks after connect before ARM (>= 0.2)",
    )
    parser.add_argument("--arm-packets", type=int, default=5)
    parser.add_argument(
        "--no-arm", action="store_true", help="send DISARM only; never ARM/DRIVE"
    )
    parser.add_argument(
        "--gains",
        type=Path,
        help="tuning TOML watched and applied while DISARM (see gains.example.toml)",
    )
    args = parser.parse_args()
    if not 1 <= args.hz <= 200:
        parser.error("hz must be 1..200")
    # 送信間隔がタイムアウトを超えるとARMパケットでFAULTし、永久にARMできない。
    # sleepの揺らぎを見込み、間隔はタイムアウトの半分以下にする。
    if not args.no_arm and 1 / args.hz > RECEIVER_TIMEOUT_S / 2:
        parser.error(
            f"hz must be >= {2 / RECEIVER_TIMEOUT_S:.1f} when auto-ARM is enabled"
            " (use --no-arm for slower rates)"
        )
    if args.gains and not args.host:
        parser.error("--gains requires --host")
    try:
        session_args = dict(
            link_time=args.link_time,
            arm_packets=args.arm_packets,
            auto_arm=not args.no_arm,
        )
        ArmSession(**session_args)
    except ValueError as e:
        parser.error(str(e))
    tuner = None
    if args.gains:
        try:
            tuner = TuningSync(args.gains)
        except (OSError, ValueError) as e:
            parser.error(f"--gains: {e}")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    transport = (
        UdpTransport(args.host, args.port, args.source_port) if args.host else None
    )
    device = None
    state = None
    session = None
    mapper = CommandMapper()
    sequence = 0
    last_scan = float("-inf")
    last_status = time.monotonic()
    no_status_warned = False
    try:
        while True:
            start = time.monotonic()
            if device is None and start - last_scan >= 2.0:
                last_scan = start
                device = find_controller()
                if device is not None:
                    state = _new_state(device)
                    session = ArmSession(**session_args)
                    log.info("controller connected; linking (neutral sticks)")
            if transport:
                for status in transport.poll_status():
                    last_status, no_status_warned = start, False
                    if tuner:
                        tuner.on_status(status.counter)
                    log.info(
                        "STATUS=%s モータ%s",
                        status.state.name,
                        "OK" if status.motor_ok else "NG",
                    )
                    if session is not None and session.on_status(
                        start, status.state == DeviceState.ARMED
                    ):
                        log.warning("受信側がARMEDでないため、DISARMからやり直します")
                if not no_status_warned and start - last_status > STATUS_TIMEOUT_S:
                    no_status_warned = True
                    log.warning("STATUS応答なし(%.0f秒)", STATUS_TIMEOUT_S)
            if tuner:
                for reply in transport.take_replies():
                    tuner.on_reply(reply)
                if tuner.poll_file(start) and (
                    session is not None and session.phase not in TUNING_PHASES
                ):
                    log.warning("調整値は保留中です。○で停止すると反映します")
            action, command = Action.DISARM, DriveCommand()
            if device is not None:
                stop = recover = False
                for event in device.read_events(0):
                    if isinstance(event, AxisInputEvent):
                        state.axis_values[event.code] = event.value
                    else:
                        state.buttons[event.code] = event.state
                        log.info("button=%s state=%s", event.code, event.state)
                        pressed = event.state == ButtonState.PRESSED
                        if event.code == ButtonCode.PS_BTN and pressed:
                            raise KeyboardInterrupt
                        stop |= event.code == STOP_BUTTON and pressed
                        recover |= event.code == RECOVER_BUTTON and pressed
                # 停止を優先する。○を押したままの復旧も受け付けない。
                if stop:
                    session.stop()
                    log.warning("強制停止(BRAKE)。OPTIONSで復旧します")
                elif (
                    recover
                    and state.buttons.get(STOP_BUTTON) != ButtonState.PRESSED
                    and session.recover()
                ):
                    log.info("復旧: DISARMからやり直します(スティックはニュートラルに)")
                demand = mapper.map(state)
                log.debug("preview demand=%s", demand)
                before = session.phase
                hold = tuner is not None and tuner.pending
                action, command = session.update(start, demand, hold)
                if session.phase != before:
                    log.info("session phase: %s -> %s", before.name, session.phase.name)
            if transport:
                transport.send(Packet(sequence, action, command))
                sequence = (sequence + 1) & 0xFFFFFFFF
                if (
                    tuner
                    and (session is None or session.phase in TUNING_PHASES)
                    and tuner.due(start)
                ):
                    transport.send_tuning(tuner.desired)
            time.sleep(max(0, 1 / args.hz - (time.monotonic() - start)))
    except (KeyboardInterrupt, OSError):
        log.info("controller stopped/disconnected; DISARM")
    finally:
        try:
            if transport:
                try:
                    transport.send(Packet(sequence, Action.DISARM, DriveCommand()))
                finally:
                    transport.close()
        finally:
            if device is not None:
                device.close()
