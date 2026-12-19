"""調整値ファイル(TOML)の読込・検査と、受信側への反映管理。

範囲はC++側(platform/control/tuning.cpp)と同じ。受信側はfloat32で検査するため、
こちらもfloat32へ丸めた値で比べる。
"""

import logging
import math
import os
import struct
import tomllib
from dataclasses import fields
from pathlib import Path
from .protocol import Tuning, TuningReply, TuningResult, encode_tuning

log = logging.getLogger(__name__)


def f32(value: float) -> float:
    """float32へ丸める。"""
    return struct.unpack("!f", struct.pack("!f", value))[0]


# 既定値と上限はvehicle_config.hppと同じ計算(float32)。
_SPEED_FRACTION = f32(0.8)
_SLEW_MAX = f32(f32(482.0 * 19.0) * _SPEED_FRACTION)
RANGES: dict[str, tuple[float, float]] = {
    "kp": (0.0, 20.0),
    "ki": (0.0, 10.0),
    "max_current": (100.0, 3000.0),
    "speed_fraction": (f32(0.05), _SPEED_FRACTION),
    "slew_rpm_s": (500.0, _SLEW_MAX),
}
DEFAULT = Tuning(10.0, 3.0, 1500.0, _SPEED_FRACTION, _SLEW_MAX)
RESEND_S = 0.2  # 応答が来るまでの再送間隔
WATCH_S = 0.5  # ファイル更新の確認間隔
NO_REPLY_WARN_S = 3.0  # 送り続けても応答がないときに警告するまでの時間


def check(tuning: Tuning) -> None:
    """全値が有限で範囲内か検査する。

    Raises:
        ValueError: 範囲外の値がある場合。
    """
    for name, (low, high) in RANGES.items():
        value = getattr(tuning, name)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"{name}: 数値ではありません")
        try:
            ok = math.isfinite(value) and low <= f32(value) <= high
        except (OverflowError, struct.error):
            ok = False
        if not ok:
            raise ValueError(f"{name}={value} は範囲外です({low:g}〜{high:g})")


def load(path: Path) -> Tuning:
    """調整値ファイルを読み、検査する。5項目すべてが必要。

    Raises:
        OSError: 読めない場合。
        ValueError: TOMLの形式・項目・範囲が不正な場合。
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"TOMLとして読めません: {e}") from e
    names = [f.name for f in fields(Tuning)]
    missing = [n for n in names if n not in data]
    unknown = [k for k in data if k not in names]
    if missing or unknown:
        raise ValueError(f"項目が不足: {missing} / 不明な項目: {unknown}")
    tuning = Tuning(**{n: data[n] for n in names})
    check(tuning)
    return Tuning(*(float(v) for v in tuning.values()))


class TuningSync:
    """調整値ファイルを監視し、受信側で反映が確認されるまで送り直す。

    pendingの間はARMしない(ArmSession.updateのhold)。走行中に変わった値は、
    強制停止してDISARMになったときに送られる。
    """

    def __init__(self, path: Path | None, initial: Tuning | None = None):
        """ファイルを読み込む。起動時に不正なら例外(OSError/ValueError)。

        path=Noneならファイルを監視せず、initialから始めて request() で変える
        (自動ゲイン調整用)。
        """
        self.path = path
        if path is not None:
            self.desired = load(path)
        elif initial is not None:
            check(initial)
            self.desired = initial
        else:
            raise ValueError("path か initial が必要です")
        self.confirmed: Tuning | None = None
        self._mtime = self._stat()
        self._last_check = float("-inf")
        self._last_send = float("-inf")
        self._sending_since: float | None = None
        self._warned = False
        self._rejected: Tuning | None = None
        self._counter: int | None = None

    def on_status(self, counter: int) -> None:
        """ハートビートの連番を見る。戻ったら受信側の再起動とみなし、送り直す。

        受信側はNVSに保存した値で起動するが、保存に失敗していた場合に備える。
        """
        if self._counter is not None and counter < self._counter:
            if self.confirmed is not None:
                log.info("受信側の再起動を検出。調整値を送り直します")
            self.confirmed = None
            self._sending_since = None
        self._counter = counter

    def request(self, tuning: Tuning) -> None:
        """送る値を変える。反映が確認されるまで pending になる。

        Raises:
            ValueError: 範囲外の場合。
        """
        check(tuning)
        if tuning == self.desired:
            return
        self._replace(tuning)

    def _replace(self, tuning: Tuning) -> None:
        """送る値を差し替える。

        直前の値を送ったが未確認なら、応答が失われただけで受信側に反映されている
        かもしれない。確認済みの値へ戻すときも送り直して応答を待つよう、確認を捨てる。
        """
        if self.pending and self._sending_since is not None:
            self.confirmed = None
        self.desired = tuning
        self._sending_since = None
        self._warned = False

    def _stat(self) -> int | None:
        if self.path is None:
            return None
        try:
            return os.stat(self.path).st_mtime_ns
        except OSError:
            return None

    @property
    def pending(self) -> bool:
        """受信側で反映が確認できていなければTrue。"""
        return self.confirmed is None or encode_tuning(self.confirmed) != encode_tuning(
            self.desired
        )

    def poll_file(self, now: float) -> bool:
        """ファイルの更新を確認する。新しい値を取り込んだらTrue。

        壊れた・範囲外のファイルは警告し、直前の値を保つ(編集途中の保存に備える)。
        """
        if self.path is None or now - self._last_check < WATCH_S:
            return False
        self._last_check = now
        mtime = self._stat()
        if mtime == self._mtime:
            return False
        self._mtime = mtime
        try:
            tuning = load(self.path)
        except (OSError, ValueError) as e:
            log.warning("調整値ファイルを無視します(直前の値を維持): %s", e)
            return False
        if tuning == self.desired:
            return False
        self._replace(tuning)
        log.info("調整値の変更を検出: %s", _format(tuning))
        return True

    def due(self, now: float) -> bool:
        """今回、調整要求を送るべきならTrue(送信時刻も記録する)。

        受信側がDISARMの間だけ呼ぶ。応答がないまま続いたら一度だけ警告する。
        """
        if not self.pending or now - self._last_send < RESEND_S:
            return False
        self._last_send = now
        if self._sending_since is None:
            self._sending_since = now
        elif not self._warned and now - self._sending_since >= NO_REPLY_WARN_S:
            self._warned = True
            log.warning(
                "調整値の応答がありません(%.0f秒)。受信側のファームが古いか、"
                "DISARMになっていません。反映されるまでARMしません",
                NO_REPLY_WARN_S,
            )
        return True

    def on_reply(self, reply: TuningReply) -> None:
        """受信側の応答を反映する。"""
        same = encode_tuning(reply.tuning) == encode_tuning(self.desired)
        if reply.result == TuningResult.APPLIED:
            if same and self.pending:
                self.confirmed = self.desired
                self._sending_since = None
                log.info("調整値を反映しました: %s", _format(reply.tuning))
        elif reply.result == TuningResult.OUT_OF_RANGE:
            if self._rejected != self.desired:
                self._rejected = self.desired
                log.error("受信側が調整値を範囲外として拒否しました")
        else:
            log.debug("受信側がDISARMでないため調整値は保留されました")


def dump(tuning: Tuning) -> str:
    """調整値をTOML(load で読める形)へ書き出す。float32の値をそのまま残す。"""
    return "".join(f"{name} = {getattr(tuning, name)!r}\n" for name in RANGES)


def _format(t: Tuning) -> str:
    return (
        f"kp={t.kp:g} ki={t.ki:g} max_current={t.max_current:g} "
        f"speed_fraction={t.speed_fraction:g} slew_rpm_s={t.slew_rpm_s:g}"
    )
