"""PS操縦CLI。送信先と鍵を明示した場合のみ、DTLSセッション上でリンク成立後にARMする。"""

import argparse
import logging
import time
from .command import CommandMapper, DriveCommand
from .config_sync import ConfigSync
from .controller.device import find_controller
from .controller.enum import ButtonCode, ButtonState
from .controller.model import AxisInputEvent, ControllerState
from .keys import load_key
from .network import UdpTransport
from .protocol import NAMES, Action, ConfigAck, DeviceState
from .session import ArmSession

log = logging.getLogger(__name__)
# ハートビート(1秒周期)がこの時間途絶えたら警告し、セッションを張り直す。
STATUS_TIMEOUT_S = 3.0
# 受信側の指令タイムアウト[s]。C++ default_timeout_ms / safety.Safety の既定値と同じ。
RECEIVER_TIMEOUT_S = 0.18


def _new_state(device) -> ControllerState:
    """デバイスの現在軸値から入力状態を作る。"""
    return ControllerState(
        {k: v.value for k, v in device.axis_info.items() if v.value is not None},
        device.axis_info,
    )


def _param(text: str):
    """NAME=VALUE を (Param, float) へ変換する。"""
    name, sep, value = text.partition("=")
    if not sep or name not in NAMES:
        raise argparse.ArgumentTypeError(f"expected {'|'.join(NAMES)}=VALUE")
    try:
        return NAMES[name], float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def main() -> None:
    """PS入力を読み、送信先の指定時にリンク成立後のARMとDRIVEを送信する。

    受信側とDTLSセッションを確立し、--paramの設定が反映されたことを確認してから、
    コントローラー接続後スティックがニュートラルのままlink-time続いたらARMを送る。
    セッションを張り直したらリンクからやり直す。切断・終了時はDISARMを送って終了する。
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", help="Explicit test receiver IPv4; omitted = preview")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument(
        "--key-file", help="operator key file (sakura-keygen); required with --host"
    )
    parser.add_argument(
        "--param",
        type=_param,
        action="append",
        default=[],
        help="receiver setting NAME=VALUE (kp, ki); applied while DISARM",
    )
    parser.add_argument("--verbose", action="store_true")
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
    try:
        session_args = dict(
            link_time=args.link_time,
            arm_packets=args.arm_packets,
            auto_arm=not args.no_arm,
        )
        ArmSession(**session_args)
        config = ConfigSync(dict(args.param))
    except ValueError as e:
        parser.error(str(e))
    key = None
    if args.host:
        if not args.key_file:
            parser.error("--key-file is required with --host")
        try:
            key = load_key(args.key_file)
        except (OSError, ValueError) as e:
            parser.error(f"key file: {e}")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    transport = UdpTransport(args.host, args.port, key) if key else None
    device = None
    state = None
    session = None
    mapper = CommandMapper()
    known_session = None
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
            established = True
            if transport:
                for message in transport.poll(start):
                    if isinstance(message, ConfigAck):
                        config.on_ack(message)
                        continue
                    last_status, no_status_warned = start, False
                    log.info(
                        "STATUS=%s モータ%s",
                        message.state.name,
                        "OK" if message.motor_ok else "NG",
                    )
                    if session is not None and session.on_status(
                        start, message.state == DeviceState.ARMED
                    ):
                        log.warning("受信側がARMEDでないため、DISARMからやり直します")
                if not no_status_warned and start - last_status > STATUS_TIMEOUT_S:
                    no_status_warned = True
                    log.warning("STATUS応答なし(%.0f秒)", STATUS_TIMEOUT_S)
                    if transport.session is not None:
                        log.warning("DTLSセッションを張り直します")
                        transport.reset()
                if transport.session != known_session:
                    known_session = transport.session
                    if known_session is not None:
                        log.info("DTLSセッション確立(#%d)", known_session)
                        last_status, no_status_warned = start, False
                        config.on_session()
                        if device is not None:
                            session = ArmSession(**session_args)
                established = transport.session is not None
            action, command = Action.DISARM, DriveCommand()
            if device is not None:
                for event in device.read_events(0):
                    if isinstance(event, AxisInputEvent):
                        state.axis_values[event.code] = event.value
                    else:
                        state.buttons[event.code] = event.state
                        log.info("button=%s state=%s", event.code, event.state)
                        if (
                            event.code == ButtonCode.PS_BTN
                            and event.state == ButtonState.PRESSED
                        ):
                            raise KeyboardInterrupt
                demand = mapper.map(state)
                log.debug("preview demand=%s", demand)
                # 設定の反映を確認するまでは、ARMへ進めずDISARMを送り続ける。
                if established and not config.pending:
                    before = session.phase
                    action, command = session.update(start, demand)
                    if session.phase != before:
                        log.info(
                            "session phase: %s -> %s", before.name, session.phase.name
                        )
            if transport:
                transport.send(action, command)
                if established and config.due(start):
                    transport.send_config(config.request_id, config.params)
            time.sleep(max(0, 1 / args.hz - (time.monotonic() - start)))
    except (KeyboardInterrupt, OSError):
        log.info("controller stopped/disconnected; DISARM")
    finally:
        try:
            if transport:
                try:
                    transport.send(Action.DISARM, DriveCommand())
                finally:
                    transport.close()
        finally:
            if device is not None:
                device.close()
