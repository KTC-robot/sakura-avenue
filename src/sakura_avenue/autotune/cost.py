"""1試行のテレメトリから評価値(小さいほど良い)を計算する。"""

from dataclasses import dataclass
from ..protocol import DeviceState, Telemetry

# 各項の重み。IAEを基準(1.0)に、目立つ不具合ほど重くする。
W_OVERSHOOT = 1.0
W_SATURATION = 0.5
W_CHATTER = 2.0
SATURATION_RATIO = 0.98  # 上限のこの割合以上を飽和とみなす
MIN_AMPLITUDE_RPM = 100.0  # これ未満の目標しかない試行は評価しない
MIN_SAMPLES = 20


@dataclass(frozen=True)
class Cost:
    """評価値と内訳。"""

    total: float
    iae: float  # |目標-実測| の平均 / 振幅
    overshoot: float  # 目標を超えた量の最大 / 振幅(4輪平均)
    saturation: float  # 電流が上限に張り付いたサンプルの割合
    chatter: float  # |Δ電流| の平均 / 上限
    samples: int


def evaluate(samples: list[Telemetry], max_current: float) -> Cost:
    """ARMEDかつブレーキ中でないサンプルだけで評価する。

    Raises:
        ValueError: サンプルが少ない、または目標が小さすぎて評価できない場合。
    """
    used = [s for s in samples if s.state == DeviceState.ARMED and not s.braking]
    if len(used) < MIN_SAMPLES:
        raise ValueError(f"サンプル不足({len(used)}件)")
    amplitude = max(abs(t) for s in used for t in s.target)
    if amplitude < MIN_AMPLITUDE_RPM:
        raise ValueError(f"目標RPMが小さすぎます(最大{amplitude:.0f}RPM)")
    n = len(used) * 4
    iae = sum(abs(t - m) for s in used for t, m in zip(s.target, s.measured))
    iae /= n * amplitude
    overshoot = 0.0
    for i in range(4):
        worst = 0.0
        for s in used:
            t, m = s.target[i], s.measured[i]
            if abs(t) >= 0.2 * amplitude:
                worst = max(worst, (m if t > 0 else -m) - abs(t))
        overshoot += worst / amplitude / 4
    limit = SATURATION_RATIO * max_current
    saturation = sum(abs(c) >= limit for s in used for c in s.current) / n
    chatter = sum(
        abs(b - a) for p, q in zip(used, used[1:]) for a, b in zip(p.current, q.current)
    ) / (max(1, len(used) - 1) * 4 * max_current)
    total = (
        iae + W_OVERSHOOT * overshoot + W_SATURATION * saturation + W_CHATTER * chatter
    )
    return Cost(total, iae, overshoot, saturation, chatter, len(used))
