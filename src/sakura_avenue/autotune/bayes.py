"""2次元(kp, ki)のベイズ最適化。依存を増やさないよう純Pythonで書く。

ガウス過程(Matern 5/2 + 観測ノイズ)で評価値を近似し、Expected Improvementが
最大の点を次に試す。試行は数十回なので、O(n^3)のCholesky分解で足りる。
"""

import math
import random
from dataclasses import dataclass

# 超パラメータの候補。評価値は標準化するので、信号の分散は1に固定する。
LENGTH_SCALES = (0.1, 0.2, 0.3, 0.5, 0.8)
NOISES = (1e-3, 1e-2, 1e-1)
XI = 0.01  # 探索寄りにする余裕(標準化した評価値の単位)
RANDOM_CANDIDATES = 400
LOCAL_CANDIDATES = 100
LOCAL_SIGMA = 0.05


@dataclass(frozen=True)
class Space:
    """探索範囲。kpは対数スケール(0より大きい)、kiは線形で[0, 1]^2へ写す。"""

    kp: tuple[float, float]
    ki: tuple[float, float]

    def __post_init__(self):
        lo, hi = self.kp
        if not (0 < lo < hi) or not math.isfinite(hi):
            raise ValueError("kp range must satisfy 0 < low < high")
        lo, hi = self.ki
        if not (0 <= lo < hi) or not math.isfinite(hi):
            raise ValueError("ki range must satisfy 0 <= low < high")

    def to_unit(self, kp: float, ki: float) -> tuple[float, float]:
        """ゲインを[0, 1]^2へ写す(範囲外は端に寄せる)。"""
        lo, hi = self.kp
        kp = min(hi, max(lo, kp))  # kp=0(基準として有効)でもlogを取れるように
        u = (math.log(kp) - math.log(lo)) / (math.log(hi) - math.log(lo))
        v = (ki - self.ki[0]) / (self.ki[1] - self.ki[0])
        return _clip(u), _clip(v)

    def from_unit(self, u: float, v: float) -> tuple[float, float]:
        """[0, 1]^2の点をゲインへ戻す。"""
        lo, hi = self.kp
        kp = math.exp(math.log(lo) + _clip(u) * (math.log(hi) - math.log(lo)))
        ki = self.ki[0] + _clip(v) * (self.ki[1] - self.ki[0])
        return kp, ki


def _clip(x: float) -> float:
    return min(1.0, max(0.0, x))


def _matern52(a: tuple[float, float], b: tuple[float, float], length: float) -> float:
    r = math.dist(a, b) / length
    s = math.sqrt(5) * r
    return (1 + s + s * s / 3) * math.exp(-s)


def _cholesky(m: list[list[float]]) -> list[list[float]]:
    """正定値行列の下三角分解。失敗したらValueError。"""
    n = len(m)
    low = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = m[i][j] - sum(low[i][k] * low[j][k] for k in range(j))
            if i == j:
                if s <= 0:
                    raise ValueError("not positive definite")
                low[i][i] = math.sqrt(s)
            else:
                low[i][j] = s / low[j][j]
    return low


def _solve_lower(low: list[list[float]], b: list[float]) -> list[float]:
    x = []
    for i, row in enumerate(low):
        x.append((b[i] - sum(row[k] * x[k] for k in range(i))) / row[i])
    return x


def _solve_upper(low: list[list[float]], b: list[float]) -> list[float]:
    """low^T x = b を解く。"""
    n = len(low)
    x = [0.0] * n
    for i in reversed(range(n)):
        s = sum(low[k][i] * x[k] for k in range(i + 1, n))
        x[i] = (b[i] - s) / low[i][i]
    return x


class _Gp:
    """標準化した観測へのガウス過程回帰。"""

    def __init__(self, xs, ys, length: float, noise: float):
        self.xs, self.length = xs, length
        k = [[_matern52(a, b, length) for b in xs] for a in xs]
        for i in range(len(xs)):
            k[i][i] += noise
        self.low = _cholesky(k)
        self.alpha = _solve_upper(self.low, _solve_lower(self.low, ys))
        # 対数周辺尤度(定数項を除く)。
        self.log_likelihood = -0.5 * sum(y * a for y, a in zip(ys, self.alpha)) - sum(
            math.log(self.low[i][i]) for i in range(len(xs))
        )

    def predict(self, x) -> tuple[float, float]:
        """平均と標準偏差。"""
        ks = [_matern52(x, b, self.length) for b in self.xs]
        mean = sum(k * a for k, a in zip(ks, self.alpha))
        v = _solve_lower(self.low, ks)
        var = max(1e-12, 1.0 - sum(t * t for t in v))
        return mean, math.sqrt(var)


def _expected_improvement(mean: float, sd: float, best: float) -> float:
    """最小化のEI。"""
    z = (best - mean - XI) / sd
    cdf = 0.5 * (1 + math.erf(z / math.sqrt(2)))
    pdf = math.exp(-0.5 * z * z) / math.sqrt(2 * math.pi)
    return (best - mean - XI) * cdf + sd * pdf


def latin_hypercube(n: int, rng: random.Random) -> list[tuple[float, float]]:
    """[0, 1]^2のラテン超方格の点。"""
    us = [(i + rng.random()) / n for i in range(n)]
    vs = [(i + rng.random()) / n for i in range(n)]
    rng.shuffle(vs)
    return list(zip(us, vs))


class BayesOpt:
    """評価値(小さいほど良い)を最小にする kp, ki を探す。

    最初は基準ゲインとラテン超方格の点を順に返し、その後はEIで選ぶ。
    """

    def __init__(
        self,
        space: Space,
        start: tuple[float, float],
        initial_points: int = 4,
        seed: int | None = None,
    ):
        """startは基準ゲイン(kp, ki)。範囲外なら範囲内へ寄せて最初に試す。"""
        self.space = space
        self.rng = random.Random(seed)
        self._queue = [space.to_unit(*start)] + latin_hypercube(
            initial_points, self.rng
        )
        self.observations: list[tuple[tuple[float, float], float]] = []

    def suggest(self) -> tuple[float, float]:
        """次に試すゲイン(kp, ki)。observe() するまで同じ点を返す。"""
        if self._queue:
            return self.space.from_unit(*self._queue[0])
        point = self._acquire()
        self._queue.append(point)
        return self.space.from_unit(*point)

    def observe(self, gains: tuple[float, float], cost: float) -> None:
        """試した結果を記録する。suggest() の点なら待ち行列から外す。"""
        if not math.isfinite(cost):
            raise ValueError("cost must be finite")
        x = self.space.to_unit(*gains)
        if self._queue and math.dist(self._queue[0], x) < 1e-9:
            self._queue.pop(0)
        self.observations.append((x, cost))

    @property
    def best(self) -> tuple[tuple[float, float], float] | None:
        """これまでで最小の評価値と、そのゲイン(kp, ki)。"""
        if not self.observations:
            return None
        x, cost = min(self.observations, key=lambda o: o[1])
        return self.space.from_unit(*x), cost

    def _fit(self) -> tuple[_Gp, float]:
        xs = [x for x, _ in self.observations]
        raw = [c for _, c in self.observations]
        mean = sum(raw) / len(raw)
        sd = math.sqrt(sum((c - mean) ** 2 for c in raw) / len(raw)) or 1.0
        ys = [(c - mean) / sd for c in raw]
        best = None
        for length in LENGTH_SCALES:
            for noise in NOISES:
                try:
                    gp = _Gp(xs, ys, length, noise)
                except ValueError:
                    continue
                if best is None or gp.log_likelihood > best.log_likelihood:
                    best = gp
        if best is None:
            raise ValueError("gaussian process fit failed")
        return best, min(ys)

    def _acquire(self) -> tuple[float, float]:
        if len(self.observations) < 2:
            return (self.rng.random(), self.rng.random())
        gp, best_y = self._fit()
        best_x = min(self.observations, key=lambda o: o[1])[0]
        candidates = [
            (self.rng.random(), self.rng.random()) for _ in range(RANDOM_CANDIDATES)
        ]
        candidates += [
            (
                _clip(self.rng.gauss(best_x[0], LOCAL_SIGMA)),
                _clip(self.rng.gauss(best_x[1], LOCAL_SIGMA)),
            )
            for _ in range(LOCAL_CANDIDATES)
        ]
        return max(
            candidates,
            key=lambda c: _expected_improvement(*gp.predict(c), best_y),
        )
