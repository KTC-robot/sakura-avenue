"""自動調整の試行を進める状態機械。時刻と入力を引数で受け取り、送る操作を返す。

1試行: 候補のゲインを送る(DISARM中) → 反映を確認 → 中立でARM → 走行して
テレメトリを集める → DISARM → 評価値をベイズ最適化へ渡す。
走行は自動(Patternの往復)か手動(コントローラー)。
"""

import logging
from dataclasses import dataclass, replace
from enum import Enum, auto
from ..command import DriveCommand
from ..protocol import Action, DeviceState, Status, Telemetry, Tuning, TuningReply
from ..session import ArmSession, Phase
from ..tuning import TuningSync
from .bayes import BayesOpt, Space
from .cost import Cost, evaluate
from .pattern import Pattern

log = logging.getLogger(__name__)
NEUTRAL = DriveCommand()
SETTLE_S = 0.3  # 走行後、評価の前にDISARMを送る時間(遅れて届くテレメトリを待つ)
TELEMETRY_TIMEOUT_S = 0.3  # 走行中にテレメトリがこれだけ途絶えたら止める
STATUS_GRACE_S = 0.5  # ARM直後、古い状態通知で止めないための猶予
MANUAL_EXCITE_S = 8.0  # 手動: スティックを動かした時間がこれだけたまったら終了可


class Stage(Enum):
    IDLE = auto()  # 開始待ち(Enter)
    ARMING = auto()  # ゲインの反映待ち → 中立でARM
    RUN = auto()  # 走行中。テレメトリを集める
    SETTLE = auto()  # DISARMを送って評価待ち
    STOPPED = auto()  # 強制停止中(BRAKE)。キーで再開
    FINISH = auto()  # 最良のゲインを反映中
    DONE = auto()  # 完了


class Key(Enum):
    START = auto()  # 試行を始める
    STOP = auto()  # 強制停止
    RETRY = auto()  # 停止から復旧し、同じゲインでやり直す
    REJECT = auto()  # 停止中のゲインを不良として記録し、次へ
    FINISH = auto()  # 残りの試行をやめ、最良の値を反映して終える


@dataclass(frozen=True)
class Record:
    """1試行の記録。costがNoneなら評価していない(statusに理由)。"""

    index: int
    kp: float
    ki: float
    cost: Cost | None
    penalty: float | None
    status: str


class Autotuner:
    """試行の進行を管理する。送信・画面・入力デバイスは呼び出し側が扱う。"""

    def __init__(
        self,
        base: Tuning,
        space: Space,
        trials: int,
        pattern: Pattern | None,
        continuous: bool = False,
        seed: int | None = None,
        link_time: float = 1.0,
        manual_excite_s: float = MANUAL_EXCITE_S,
    ):
        """patternがNoneなら手動走行。baseのkp/ki以外の値は固定する。"""
        if trials < 1:
            raise ValueError("trials must be >= 1")
        self.base = base
        self.trials = trials
        self.pattern = pattern
        self.continuous = continuous
        self.link_time = link_time
        self.manual_excite_s = manual_excite_s
        self.sync = TuningSync(None, base)
        self.bo = BayesOpt(space, (base.kp, base.ki), seed=seed)
        self.stage = Stage.IDLE
        self.records: list[Record] = []
        self.current: tuple[float, float] | None = None
        self.samples: list[Telemetry] = []
        self.latest: Telemetry | None = None
        self.device_state: DeviceState | None = None
        self.message = "Enterで試行を始めます"
        self.result: Tuning | None = None
        self.restored = False  # 途中終了時に基準の値へ戻せたか(app.restore)
        self.excited = 0.0
        self._session: ArmSession | None = None
        self._since = 0.0
        self._last_telemetry: float | None = None
        self._last_now: float | None = None
        self._last_action = Action.DISARM
        # 連続実行で次の試行を自動で始めてよいか。試行が正常に評価されたときだけ立てる。
        self._auto_next = False

    @property
    def manual(self) -> bool:
        return self.pattern is None

    @property
    def done_trials(self) -> int:
        """評価値を記録した試行の数(不良として記録したものを含む)。"""
        return len(self.bo.observations)

    @property
    def best(self) -> tuple[tuple[float, float], float] | None:
        """評価できた試行のうち評価値が最小のゲイン(kp, ki)と評価値。

        不良として記録した試行は、ベイズ最適化には罰則として渡すが、ここでは選ばない。
        """
        done = [r for r in self.records if r.cost is not None]
        if not done:
            return None
        r = min(done, key=lambda r: r.cost.total)
        return (r.kp, r.ki), r.cost.total

    def _tuning(self, gains: tuple[float, float]) -> Tuning:
        return replace(self.base, kp=gains[0], ki=gains[1])

    # 入力 -----------------------------------------------------------------

    def on_status(self, now: float, status: Status) -> None:
        """1秒ごとの状態通知。走行中にARMEDでなくなったら止める。"""
        self.sync.on_status(status.counter)
        self.device_state = status.state
        if (
            self.stage == Stage.RUN
            and status.state != DeviceState.ARMED
            and now - self._since >= STATUS_GRACE_S
        ):
            self.stop(f"受信側が{status.state.name}になりました")

    def on_telemetry(self, now: float, telemetry: Telemetry) -> None:
        """10msごとのテレメトリ。走行中だけ評価用に集める。"""
        self.latest = telemetry
        self._last_telemetry = now
        if self.stage != Stage.RUN:
            return
        if telemetry.state == DeviceState.FAULT:
            self.stop("受信側がFAULTになりました")
            return
        self.samples.append(telemetry)

    def on_reply(self, reply: TuningReply) -> None:
        self.sync.on_reply(reply)

    def on_key(self, key: Key) -> None:
        if key == Key.STOP:
            self.stop("停止キー")
        elif key == Key.START and self.stage == Stage.IDLE:
            self._begin()
        elif key == Key.RETRY and self.stage == Stage.STOPPED:
            self.stage = Stage.IDLE
            self.message = "復旧しました。Enterで同じゲインをやり直します"
            log.info("復旧: 同じゲインでやり直します")
        elif key == Key.REJECT and self.stage == Stage.STOPPED and self.current:
            self._reject()
        elif key == Key.FINISH and self.stage in (Stage.IDLE, Stage.STOPPED):
            self.trials = self.done_trials
            self.stage = Stage.IDLE
            self._finish()

    def stop(self, reason: str) -> None:
        """強制停止する(BRAKEを送る)。キー入力で再開する。"""
        if self.stage == Stage.STOPPED:
            return
        self.stage = Stage.STOPPED
        self._session = None
        self._auto_next = False
        log.warning("強制停止: %s", reason)
        self.message = f"停止: {reason}。r=やり直し x=このゲインを不良に q=終了"

    # 進行 -----------------------------------------------------------------

    def _begin(self) -> None:
        if self.done_trials >= self.trials:
            self._finish()
            return
        self._auto_next = False
        gains = self.bo.suggest()
        self.current = gains
        self.sync.request(self._tuning(gains))
        self._session = ArmSession(link_time=self.link_time)
        self.samples = []
        self.excited = 0.0
        self.stage = Stage.ARMING
        n = self.done_trials + 1
        self.message = f"試行{n}: kp={gains[0]:.3g} ki={gains[1]:.3g}"
        if self.manual:
            self.message += "。スティックを中立にするとARMします"
        log.info(self.message)

    def _record(self, cost: Cost | None, penalty: float | None, status: str) -> None:
        kp, ki = self.current
        index = len(self.records) + 1
        self.records.append(Record(index, kp, ki, cost, penalty, status))

    def _penalty(self) -> float:
        worst = max((c for _, c in self.bo.observations), default=1.0)
        return max(2.0, 2.0 * worst)

    def _reject(self) -> None:
        penalty = self._penalty()
        self.bo.observe(self.current, penalty)
        self._record(None, penalty, "不良")
        log.info("ゲインを不良として記録しました(評価値%.3g)", penalty)
        self.current = None
        self.stage = Stage.IDLE
        self.message = "不良として記録しました。Enterで次の試行"

    def _evaluate(self) -> None:
        try:
            cost = evaluate(self.samples, self.base.max_current)
        except ValueError as e:
            self._record(None, None, f"評価なし: {e}")
            log.warning("評価できません(%s)。Enterで同じゲインをやり直します", e)
            self.message = f"評価できません: {e}。Enterでやり直し"
            self.stage = Stage.IDLE
            return
        self.bo.observe(self.current, cost.total)
        self._record(cost, None, "完了")
        log.info(
            "試行%d: kp=%.3g ki=%.3g 評価値=%.4f",
            self.done_trials,
            *self.current,
            cost.total,
        )
        self.current = None
        self.stage = Stage.IDLE
        self._auto_next = True
        if self.done_trials >= self.trials:
            self._finish()
        else:
            self.message = f"試行{self.done_trials}完了。Enterで次の試行"

    def _finish(self) -> None:
        best = self.best
        if best is None:
            self.stage = Stage.DONE
            self.message = "評価できた試行がありません。qで終了(基準の値へ戻します)"
            return
        (kp, ki), cost = best
        self.result = self._tuning((kp, ki))
        self.sync.request(self.result)
        self.stage = Stage.FINISH
        self.message = f"最良 kp={kp:.3g} ki={ki:.3g}(評価値{cost:.4f})を反映中"
        log.info(self.message)

    def step(
        self, now: float, demand: DriveCommand | None
    ) -> tuple[Action, DriveCommand]:
        """今回送る操作と走行要求を返す。

        Args:
            now: 単調時計[s]。
            demand: コントローラーの走行要求。未接続ならNone。
        """
        dt = 0.0 if self._last_now is None else now - self._last_now
        self._last_now = now
        action, command = self._step(now, dt, demand)
        self._last_action = action
        return action, command

    def _step(self, now, dt, demand) -> tuple[Action, DriveCommand]:
        if self.stage == Stage.STOPPED:
            return Action.BRAKE, NEUTRAL
        if self.stage == Stage.IDLE:
            # 連続実行は、直前の試行が正常に終わってIDLEへ来たときだけ(異常の繰り返しを
            # 防ぐ)。停止からの復旧後はEnterを待つ。
            if self.continuous and self._auto_next and self.done_trials < self.trials:
                self._begin()
            elif self.done_trials >= self.trials:
                self._finish()
            return Action.DISARM, NEUTRAL
        if self.stage == Stage.ARMING:
            if self.manual and demand is None:
                self.stop("コントローラーが接続されていません")
                return Action.BRAKE, NEUTRAL
            stick = demand if self.manual else NEUTRAL
            before = self._session.phase
            action, command = self._session.update(now, stick, self.sync.pending)
            if self._session.phase == Phase.DRIVING:
                self.stage = Stage.RUN
                self._since = now
                self.message = (
                    "走行中(自動)。spaceで停止"
                    if not self.manual
                    else f"走行中(手動)。{self.manual_excite_s:.0f}秒ほど操作してください"
                )
            elif before != Phase.ARMING and self._session.phase == Phase.ARMING:
                log.info("ARMします")
            return action, command
        if self.stage == Stage.RUN:
            if now - self._since >= TELEMETRY_TIMEOUT_S + STATUS_GRACE_S and (
                self._last_telemetry is None
                or now - self._last_telemetry > TELEMETRY_TIMEOUT_S
            ):
                self.stop("テレメトリが届きません(ESPのファームが古い?)")
                return Action.BRAKE, NEUTRAL
            if self.manual:
                if demand is None:
                    self.stop("コントローラーが切断されました")
                    return Action.BRAKE, NEUTRAL
                if demand != NEUTRAL:
                    self.excited += dt
                if self.excited >= self.manual_excite_s:
                    if demand == NEUTRAL:
                        return self._settle(now)
                    self.message = "十分なデータが集まりました。スティックを戻すと次へ"
                return Action.DRIVE, demand
            command = self.pattern.command_at(now - self._since)
            if command is None:
                return self._settle(now)
            return Action.DRIVE, command
        if self.stage == Stage.SETTLE:
            if now - self._since >= SETTLE_S:
                self._evaluate()
            return Action.DISARM, NEUTRAL
        if self.stage == Stage.FINISH and not self.sync.pending:
            self.stage = Stage.DONE
            self.message = "完了。最良の値を反映・保存しました。qで終了"
            log.info(self.message)
        return Action.DISARM, NEUTRAL

    def _settle(self, now: float) -> tuple[Action, DriveCommand]:
        self.stage = Stage.SETTLE
        self._since = now
        self.message = "評価中"
        return Action.DISARM, NEUTRAL

    def tuning_due(self, now: float) -> bool:
        """今回、調整要求を送るべきならTrue。直前にDISARMを送ったときだけ。"""
        return self._last_action == Action.DISARM and self.sync.due(now)
