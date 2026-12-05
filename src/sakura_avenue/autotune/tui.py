"""自動調整の画面。描画内容は純粋な関数(render)で作り、cursesは書き出すだけ。"""

import curses
import logging
import unicodedata
from collections import deque
from .trial import Autotuner, Key, Stage

WHEELS = ("ID1", "ID2", "ID3", "ID4")
BAR_WIDTH = 20
HISTORY_ROWS = 8
KEYS = {
    ord(" "): Key.STOP,
    ord("\n"): Key.START,
    ord("\r"): Key.START,
    curses.KEY_ENTER: Key.START,
    ord("r"): Key.RETRY,
    ord("x"): Key.REJECT,
    ord("f"): Key.FINISH,
}
QUIT_KEY = ord("q")
HELP = "space=停止 Enter=開始/次へ r=やり直し x=不良として記録 f=打ち切り q=終了"


def width(text: str) -> int:
    """端末上の表示幅(全角を2とする)。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clip(text: str, columns: int) -> str:
    """表示幅columnsに収まるよう切る。"""
    out, used = [], 0
    for c in text:
        w = width(c)
        if used + w > columns:
            break
        out.append(c)
        used += w
    return "".join(out)


def bar(value: float, scale: float, columns: int = BAR_WIDTH) -> str:
    """-scale〜+scaleを中央0の棒で表す。"""
    half = columns // 2
    n = 0 if scale <= 0 else round(min(1.0, abs(value) / scale) * half)
    left = " " * (half - n) + "#" * n if value < 0 else " " * half
    right = "#" * n + " " * (half - n) if value > 0 else " " * half
    return left + "|" + right


def render(tuner: Autotuner, logs: list[str], rows: int, columns: int) -> list[str]:
    """画面の各行を作る。"""
    lines = []
    state = tuner.device_state.name if tuner.device_state is not None else "応答なし"
    mode = "手動" if tuner.manual else "自動"
    lines.append(
        f"自動ゲイン調整({mode})  段階={tuner.stage.name}  ESP={state}  "
        f"試行 {tuner.done_trials}/{tuner.trials}"
    )
    gains = tuner.current or (tuner.sync.desired.kp, tuner.sync.desired.ki)
    applied = "反映待ち" if tuner.sync.pending else "反映済み"
    lines.append(f"現在 kp={gains[0]:.3f} ki={gains[1]:.3f} ({applied})")
    best = tuner.bo.best
    if best:
        (kp, ki), cost = best
        lines.append(f"最良 kp={kp:.3f} ki={ki:.3f} 評価値={cost:.4f}")
    else:
        lines.append("最良 なし")
    lines.append(f"> {tuner.message}")
    lines.append("")
    t = tuner.latest
    scale = (
        max([abs(v) for v in (t.target + t.measured)] if t else [], default=0) or 1.0
    )
    limit = tuner.base.max_current
    lines.append(f"輪   目標RPM 実測RPM   電流  実測(±{scale:.0f}RPM)            電流")
    for i, name in enumerate(WHEELS):
        if t is None:
            lines.append(f"{name}  ---")
            continue
        lines.append(
            f"{name} {t.target[i]:8d} {t.measured[i]:7d} {t.current[i]:6d}  "
            f"{bar(t.measured[i], scale)} {bar(t.current[i], limit, 10)}"
        )
    lines.append("")
    last = tuner.records[-1] if tuner.records else None
    if last and last.cost:
        c = last.cost
        lines.append(
            f"直前の評価 合計={c.total:.4f} IAE={c.iae:.4f} 超過={c.overshoot:.4f} "
            f"飽和={c.saturation:.3f} ばたつき={c.chatter:.4f} ({c.samples}件)"
        )
    else:
        lines.append("直前の評価 なし")
    lines.append("  #      kp      ki     評価値  状態")
    for r in tuner.records[-HISTORY_ROWS:]:
        value = r.cost.total if r.cost else r.penalty
        shown = f"{value:10.4f}" if value is not None else "         -"
        lines.append(f"{r.index:3d} {r.kp:7.3f} {r.ki:7.3f} {shown}  {r.status}")
    lines.append("")
    lines.append(HELP)
    free = rows - len(lines) - 1
    if free > 0:
        lines.append("-" * min(columns - 1, 60))
        lines.extend(logs[-(free - 1) :] if free > 1 else [])
    return [clip(line, columns - 1) for line in lines[:rows]]


class LogBuffer(logging.Handler):
    """ログを画面の下段へ流すための保持先。"""

    def __init__(self, size: int = 200):
        super().__init__()
        self.lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class Screen:
    """cursesの画面。nodelayでキーを読み、render の結果を書く。"""

    def __init__(self, stdscr):
        self.stdscr = stdscr
        curses.curs_set(0)
        stdscr.nodelay(True)
        stdscr.keypad(True)

    def keys(self) -> list[int]:
        out = []
        while (k := self.stdscr.getch()) != -1:
            out.append(k)
        return out

    def draw(self, tuner: Autotuner, logs: list[str]) -> None:
        rows, columns = self.stdscr.getmaxyx()
        self.stdscr.erase()
        for y, line in enumerate(render(tuner, logs, rows, columns)):
            try:
                attr = curses.A_BOLD if y == 3 and tuner.stage == Stage.STOPPED else 0
                self.stdscr.addstr(y, 0, line, attr)
            except curses.error:
                pass  # 端末が小さいときの最終行
        self.stdscr.refresh()
