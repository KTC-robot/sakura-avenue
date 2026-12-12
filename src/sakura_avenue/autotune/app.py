"""自動ゲイン調整のTUI(sakura-autotune)。docs/autotune.md を参照。"""

import argparse
import csv
import curses
import locale
import logging
import time
from pathlib import Path
from ..command import CommandMapper, DriveCommand
from ..controller.device import find_controller
from ..controller.enum import ButtonCode, ButtonState
from ..controller.model import AxisInputEvent, ControllerState
from ..network import UdpTransport
from ..protocol import Action, Packet
from ..tuning import RANGES, dump, load
from .bayes import Space
from .pattern import AXES, Pattern
from .trial import Autotuner, Stage
from .tui import KEYS, QUIT_KEY, LogBuffer, Screen

log = logging.getLogger(__name__)
HZ = 50.0
DRAW_S = 0.1
SCAN_S = 2.0
BRAKE_S = 1.1  # 走行中に終えたときBRAKEを送る時間(受信側のブレーキは最長1秒)
RESTORE_S = 2.0  # 途中で終えたとき、基準の値へ戻す応答を待つ時間
STOP_BUTTON = ButtonCode.CIRCLE_BTN


def _range(text: str, name: str) -> tuple[float, float]:
    try:
        low, high = (float(v) for v in text.split(","))
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"{name}: 'low,high' の形で指定") from e
    limit_low, limit_high = RANGES[name]
    if not limit_low <= low < high <= limit_high:
        raise argparse.ArgumentTypeError(
            f"{name}: {limit_low:g} <= low < high <= {limit_high:g}"
        )
    return low, high


class _OncePerMessage(logging.Filter):
    """コントローラー探索の同じ警告(2秒ごと)を、画面へ一度だけ出す。"""

    def __init__(self):
        super().__init__()
        self._seen: set[str] = set()

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.name.endswith("controller.device"):
            return True
        message = record.getMessage()
        if message in self._seen:
            return False
        self._seen.add(message)
        return True


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sakura-autotune",
        description="走行させて応答を測り、PI速度ゲイン(kp, ki)をベイズ最適化で探す",
    )
    parser.add_argument("--host", required=True, help="ESP32-C5のIPv4")
    parser.add_argument("--port", type=int, default=50000)
    parser.add_argument("--source-port", type=int, default=50001)
    parser.add_argument(
        "--gains",
        type=Path,
        required=True,
        help="基準の調整値TOML。kp/ki以外はこの値で固定する",
    )
    parser.add_argument("--mode", choices=("auto", "manual"), default="auto")
    parser.add_argument("--trials", type=int, default=20)
    parser.add_argument("--axes", default="vx", help=f"自動走行の軸({','.join(AXES)})")
    parser.add_argument("--distance", type=float, default=0.5, help="自動走行の片道[m]")
    parser.add_argument(
        "--speed", type=float, default=0.3, help="自動走行の正規化指令(0〜0.5)"
    )
    parser.add_argument("--kp-range", default="1,20")
    parser.add_argument("--ki-range", default="0,10")
    parser.add_argument("--out", type=Path, default=Path("gains.best.toml"))
    parser.add_argument("--log", type=Path, default=Path("autotune_log.csv"))
    parser.add_argument(
        "--continuous", action="store_true", help="試行ごとのEnterを省く"
    )
    parser.add_argument("--seed", type=int)
    args = parser.parse_args(argv)
    try:
        args.kp_range = _range(args.kp_range, "kp")
        args.ki_range = _range(args.ki_range, "ki")
        if args.kp_range[0] <= 0:
            raise argparse.ArgumentTypeError("kp: low は0より大きくする")
    except argparse.ArgumentTypeError as e:
        parser.error(str(e))
    if args.trials < 1:
        parser.error("trials must be >= 1")
    if args.out.resolve() == args.gains.resolve():
        parser.error("--out は --gains と別のファイルにしてください")
    try:
        args.base = load(args.gains)
        args.pattern = None
        if args.mode == "auto":
            args.pattern = Pattern(
                tuple(a.strip() for a in args.axes.split(",")),
                args.speed,
                args.distance,
                args.base.speed_fraction,
                args.base.slew_rpm_s,
            )
        args.tuner = Autotuner(
            args.base,
            Space(args.kp_range, args.ki_range),
            args.trials,
            args.pattern,
            continuous=args.continuous,
            seed=args.seed,
        )
    except (OSError, ValueError) as e:
        parser.error(str(e))
    return args


def write_log(path: Path, tuner: Autotuner) -> None:
    """全試行をCSVへ書く(毎回書き直す)。"""
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            ["trial", "kp", "ki", "cost", "iae", "overshoot", "saturation", "chatter"]
            + ["samples", "penalty", "status"]
        )
        for r in tuner.records:
            c = r.cost
            parts = (
                [c.total, c.iae, c.overshoot, c.saturation, c.chatter, c.samples]
                if c
                else [""] * 6
            )
            w.writerow([r.index, r.kp, r.ki, *parts, r.penalty or "", r.status])


def run(stdscr, args, logs: LogBuffer) -> None:
    screen = Screen(stdscr)
    tuner: Autotuner = args.tuner
    transport = UdpTransport(args.host, args.port, args.source_port)
    mapper = CommandMapper()
    device = state = None
    sequence = 0
    last_scan = last_draw = float("-inf")
    written_records = 0
    saved = False
    try:
        while True:
            now = time.monotonic()
            if device is None and now - last_scan >= SCAN_S:
                last_scan = now
                device = find_controller()
                if device is not None:
                    state = ControllerState(
                        {
                            k: v.value
                            for k, v in device.axis_info.items()
                            if v.value is not None
                        },
                        device.axis_info,
                    )
                    log.info("コントローラーを接続しました(○で停止)")
            for status in transport.poll_status():
                tuner.on_status(now, status)
            for telemetry in transport.take_telemetry():
                tuner.on_telemetry(now, telemetry)
            for reply in transport.take_replies():
                tuner.on_reply(reply)
            for key in screen.keys():
                if key == QUIT_KEY:
                    return
                if key in KEYS:
                    tuner.on_key(KEYS[key])
            demand = None
            if device is not None:
                try:
                    for event in device.read_events(0):
                        if isinstance(event, AxisInputEvent):
                            state.axis_values[event.code] = event.value
                            continue
                        state.buttons[event.code] = event.state
                        if event.state != ButtonState.PRESSED:
                            continue
                        if event.code == STOP_BUTTON:
                            tuner.stop("○ボタン")
                        elif event.code == ButtonCode.PS_BTN:
                            return
                    demand = mapper.map(state)
                except OSError:
                    log.warning("コントローラーが切断されました")
                    device.close()
                    device = None
            action, command = tuner.step(now, demand)
            transport.send(Packet(sequence, action, command))
            sequence = (sequence + 1) & 0xFFFFFFFF
            if tuner.tuning_due(now):
                transport.send_tuning(tuner.sync.desired)
            if len(tuner.records) != written_records:
                written_records = len(tuner.records)
                write_log(args.log, tuner)
            if tuner.stage == Stage.DONE and tuner.result and not saved:
                saved = True
                args.out.write_text(dump(tuner.result), encoding="utf-8")
                log.info("最良の値を %s に書きました", args.out)
            if now - last_draw >= DRAW_S:
                last_draw = now
                screen.draw(tuner, list(logs.lines))
            time.sleep(max(0, 1 / HZ - (time.monotonic() - now)))
    finally:
        try:
            sequence = restore(transport, tuner, sequence)
            transport.send(Packet(sequence, Action.DISARM, DriveCommand()))
        finally:
            transport.close()
            if device is not None:
                device.close()


def restore(transport: UdpTransport, tuner: Autotuner, sequence: int) -> int:
    """途中で終えたとき、受信側の値を基準(--gains)へ戻す。

    受信側は試した値をNVSに保存しているため、戻さないと次の起動でも残る。
    DISARMを送りながら最大RESTORE_S秒待つ。
    """
    if tuner.stage in (Stage.RUN, Stage.ARMING, Stage.STOPPED):
        # 走行中・強制停止中に終えたときは、ブレーキを最後まで送る。DISARMだけで通信を
        # 切ると受信期限でFAULTになり、制動が途中で解除される(受信側はブレーキ中の
        # 調整も拒否する)。
        end = time.monotonic() + BRAKE_S
        while time.monotonic() < end:
            transport.send(Packet(sequence, Action.BRAKE, DriveCommand()))
            sequence = (sequence + 1) & 0xFFFFFFFF
            time.sleep(1 / HZ)
    if tuner.stage == Stage.DONE and tuner.result:
        return sequence
    tuner.sync.request(tuner.base)
    if not tuner.sync.pending:
        tuner.restored = True  # 受信側は既に基準の値
        return sequence
    end = time.monotonic() + RESTORE_S
    while time.monotonic() < end:
        now = time.monotonic()
        transport.poll_status()
        for reply in transport.take_replies():
            tuner.on_reply(reply)
        if not tuner.sync.pending:
            tuner.restored = True
            break
        transport.send(Packet(sequence, Action.DISARM, DriveCommand()))
        sequence = (sequence + 1) & 0xFFFFFFFF
        if tuner.sync.due(now):
            transport.send_tuning(tuner.sync.desired)
        time.sleep(1 / HZ)
    return sequence


def main(argv=None) -> None:
    args = parse_args(argv)
    locale.setlocale(locale.LC_ALL, "")
    logs = LogBuffer()
    logs.addFilter(_OncePerMessage())
    root = logging.getLogger()
    root.handlers[:] = [logs]
    root.setLevel(logging.INFO)
    try:
        curses.wrapper(run, args, logs)
    except KeyboardInterrupt:
        pass
    tuner: Autotuner = args.tuner
    print(f"試行 {tuner.done_trials}/{tuner.trials}。記録: {args.log}")
    best = tuner.best
    if best:
        (kp, ki), cost = best
        print(f"最良 kp={kp:.4g} ki={ki:.4g} 評価値={cost:.4f}")
    if tuner.stage == Stage.DONE and tuner.result:
        print(f"保存: {args.out}(sakura-pilot --gains で使えます)")
    elif tuner.restored:
        print("途中で終了したため、受信側の値を基準(--gains)へ戻しました")
    else:
        print(
            "途中で終了しました。受信側の値を基準へ戻せていません。"
            "sakura-pilot --gains で基準の値を送り直してください"
        )
