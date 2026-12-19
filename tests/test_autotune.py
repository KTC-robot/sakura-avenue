import math
from dataclasses import replace
import pytest
from sakura_avenue.autotune import app
from sakura_avenue.autotune.bayes import BayesOpt, Space
from sakura_avenue.autotune.cost import evaluate
from sakura_avenue.autotune.pattern import Pattern, axis_speed
from sakura_avenue.autotune.trial import Autotuner, Key, Stage
from sakura_avenue.autotune.tui import bar, clip, render, width
from sakura_avenue.command import DriveCommand
from sakura_avenue.protocol import (
    Action,
    DeviceState,
    Status,
    Telemetry,
    TuningReply,
    TuningResult,
)
from sakura_avenue.tuning import DEFAULT

SPACE = Space((1.0, 20.0), (0.0, 10.0))


def test_space_round_trip_and_validation():
    for kp, ki in [(1.0, 0.0), (20.0, 10.0), (4.5, 3.3)]:
        back = SPACE.from_unit(*SPACE.to_unit(kp, ki))
        assert back == pytest.approx((kp, ki))
    with pytest.raises(ValueError):
        Space((0.0, 20.0), (0.0, 10.0))
    with pytest.raises(ValueError):
        Space((1.0, 20.0), (5.0, 5.0))


def test_zero_kp_baseline_starts_at_lower_bound():
    """kp=0は調整値として有効。探索範囲の下限へ寄せて最初に試す。"""
    assert SPACE.to_unit(0.0, 3.0) == pytest.approx((0.0, 0.3))
    tuner = Autotuner(replace(DEFAULT, kp=0.0), SPACE, 2, _pattern(), seed=0)
    assert tuner.bo.suggest() == pytest.approx((1.0, 3.0))


def test_bayes_finds_minimum_of_bowl():
    def f(kp, ki):
        return (math.log(kp) - math.log(6)) ** 2 + ((ki - 4) / 5) ** 2

    bo = BayesOpt(SPACE, (10.0, 3.0), seed=1)
    assert bo.suggest() == pytest.approx((10.0, 3.0))  # 最初は基準ゲイン
    for _ in range(20):
        g = bo.suggest()
        assert bo.suggest() == g  # observeまで同じ点
        bo.observe(g, f(*g))
    (kp, ki), cost = bo.best
    assert cost < 0.01 and abs(kp - 6) < 1.5 and abs(ki - 4) < 1.0


def _samples(target, measured, current=0, n=50):
    return [
        Telemetry(DeviceState.ARMED, False, i, (target,) * 4, (m,) * 4, (current,) * 4)
        for i, m in enumerate(measured(i) for i in range(n))
    ]


def test_cost_terms():
    good = evaluate(_samples(1000, lambda i: 1000), 1500)
    assert good.total == pytest.approx(0)
    lag = evaluate(_samples(1000, lambda i: 900), 1500)
    assert lag.iae == pytest.approx(0.1)
    over = evaluate(_samples(1000, lambda i: 1200 if i == 10 else 1000), 1500)
    assert over.overshoot == pytest.approx(0.2) and over.total > good.total
    sat = evaluate(_samples(1000, lambda i: 1000, current=1500), 1500)
    assert sat.saturation == 1 and sat.total == pytest.approx(0.5)
    with pytest.raises(ValueError):
        evaluate(_samples(1000, lambda i: 1000, n=5), 1500)
    with pytest.raises(ValueError):
        evaluate(_samples(50, lambda i: 50), 1500)
    braking = [
        Telemetry(DeviceState.DISARM, True, 0, (0,) * 4, (999,) * 4, (0,) * 4)
    ] * 100
    with pytest.raises(ValueError):
        evaluate(braking, 1500)


def test_pattern_returns_and_limits_distance():
    p = Pattern(("vx", "wz"), 0.3, 0.5, DEFAULT.speed_fraction, DEFAULT.slew_rpm_s)
    dt = 0.001
    travelled = {"vx": 0.0, "wz": 0.0}
    out = {"vx": 0.0, "wz": 0.0}
    t = 0.0
    while (c := p.command_at(t)) is not None:
        for axis in travelled:
            v = getattr(c, axis)
            s = axis_speed(axis, abs(v), DEFAULT.speed_fraction) * dt
            travelled[axis] += math.copysign(s, v) if v else 0
            out[axis] = max(out[axis], travelled[axis])
        t += dt
    assert t == pytest.approx(p.duration, abs=2 * dt)
    for axis in travelled:
        assert abs(travelled[axis]) < 0.01  # 往復で戻る
        assert out[axis] <= 0.5 + 0.01  # 片道は上限以内
    assert p.command_at(p.duration + 1) is None
    with pytest.raises(ValueError):
        Pattern(("vx",), 0.6, 0.5, DEFAULT.speed_fraction, DEFAULT.slew_rpm_s)
    with pytest.raises(ValueError):
        Pattern(("vx",), 0.3, 3.0, DEFAULT.speed_fraction, DEFAULT.slew_rpm_s)
    with pytest.raises(ValueError):
        Pattern(("vx",), 0.5, 0.05, DEFAULT.speed_fraction, DEFAULT.slew_rpm_s)
    with pytest.raises(ValueError):
        Pattern(("x",), 0.3, 0.5, DEFAULT.speed_fraction, DEFAULT.slew_rpm_s)


class FakeEsp:
    """受信側の簡易モデル。DISARM中だけ調整値を受け、1次遅れのモーターをPIで回す。"""

    def __init__(self, plant_tau=0.05, deliver_telemetry=True):
        self.state = DeviceState.DISARM
        self.tuning = DEFAULT
        self.neutral = False
        self.tau = plant_tau
        self.rpm = 0.0
        self.integral = 0.0
        self.counter = 0
        self.deliver = deliver_telemetry

    def receive(self, action, command):
        if self.state == DeviceState.FAULT:
            return
        if action == Action.DISARM:
            self.state = DeviceState.DISARM
            self.neutral = True
            self.integral = 0.0
        elif action == Action.ARM and self.neutral:
            self.state = DeviceState.ARMED
        elif action == Action.BRAKE:
            self.state = DeviceState.DISARM
            self.neutral = False

    def tune(self, tuning):
        if self.state != DeviceState.DISARM:
            return TuningReply(TuningResult.NOT_DISARMED, self.tuning)
        self.tuning = tuning
        return TuningReply(TuningResult.APPLIED, self.tuning)

    def step(self, command, dt):
        target = command.vx * 7326.4 if self.state == DeviceState.ARMED else 0.0
        e = target - self.rpm
        self.integral += e * dt
        limit = self.tuning.max_current
        current = max(
            -limit, min(limit, self.tuning.kp * e + self.tuning.ki * self.integral)
        )
        if self.state != DeviceState.ARMED:
            current = 0.0
        # 電流→定常RPMの係数は適当(1500で約9000RPM)。
        self.rpm += (current * 6 - self.rpm) * dt / self.tau
        self.counter += 1
        return Telemetry(
            self.state,
            False,
            self.counter,
            (round(target),) * 4,
            (round(self.rpm),) * 4,
            (round(current),) * 4,
        )


def _drive(tuner, esp, seconds, demand=None, dt=0.02, start=0.0):
    now = start
    while now < start + seconds:
        action, command = tuner.step(now, demand)
        esp.receive(action, command)
        if tuner.tuning_due(now):
            tuner.on_reply(esp.tune(tuner.sync.desired))
        if esp.deliver:
            for _ in range(2):
                tuner.on_telemetry(now, esp.step(command, dt / 2))
        now += dt
        if tuner.stage == Stage.DONE:
            break
    return now


def _pattern():
    return Pattern(("vx",), 0.3, 0.5, DEFAULT.speed_fraction, DEFAULT.slew_rpm_s)


def test_auto_trials_run_to_completion_and_apply_best():
    tuner = Autotuner(DEFAULT, SPACE, 3, _pattern(), continuous=True, seed=0)
    esp = FakeEsp()
    now = _drive(tuner, esp, 1.0)
    assert tuner.stage == Stage.IDLE  # Enter待ち
    tuner.on_key(Key.START)
    _drive(tuner, esp, 60.0, start=now)
    assert tuner.stage == Stage.DONE
    assert [r.status for r in tuner.records] == ["完了"] * 3
    assert all(r.cost.samples > 100 for r in tuner.records)
    (kp, ki), _ = tuner.best
    assert esp.tuning.kp == pytest.approx(kp, rel=1e-6)  # 最良の値が反映されている
    assert esp.state == DeviceState.DISARM


def test_stop_key_brakes_then_retry_and_reject():
    tuner = Autotuner(DEFAULT, SPACE, 5, _pattern(), seed=0)
    esp = FakeEsp()
    tuner.on_key(Key.START)
    now = 0.0
    while tuner.stage != Stage.RUN:
        now = _drive(tuner, esp, 0.02, start=now)
    now = _drive(tuner, esp, 0.3, start=now)
    tuner.on_key(Key.STOP)
    action, _ = tuner.step(now, None)
    assert tuner.stage == Stage.STOPPED and action == Action.BRAKE
    tuner.on_key(Key.START)  # 停止中のEnterは無視
    assert tuner.stage == Stage.STOPPED
    gains = tuner.current
    tuner.on_key(Key.RETRY)
    tuner.on_key(Key.START)
    assert tuner.current == gains  # 同じゲインでやり直す
    tuner.on_key(Key.STOP)
    tuner.on_key(Key.REJECT)
    assert tuner.records[-1].status == "不良" and tuner.records[-1].penalty >= 2
    assert tuner.done_trials == 1 and tuner.stage == Stage.IDLE


def test_finish_never_applies_rejected_gains():
    """不良だけで終えたら、どのゲインも選ばず反映しない(終了時に基準へ戻す)。"""
    tuner = Autotuner(DEFAULT, SPACE, 5, _pattern(), seed=0)
    esp = FakeEsp()
    for _ in range(2):
        tuner.on_key(Key.START)
        now = 0.0
        while tuner.stage != Stage.RUN:
            now = _drive(tuner, esp, 0.02, start=now)
        tuner.on_key(Key.STOP)
        tuner.on_key(Key.REJECT)
    assert [r.status for r in tuner.records] == ["不良"] * 2
    assert tuner.best is None
    tuner.on_key(Key.FINISH)
    assert tuner.stage == Stage.DONE and tuner.result is None


def test_best_ignores_rejected_trials():
    tuner = Autotuner(DEFAULT, SPACE, 2, _pattern(), continuous=True, seed=0)
    esp = FakeEsp()
    tuner.on_key(Key.START)
    now = 0.0
    while tuner.stage != Stage.RUN:
        now = _drive(tuner, esp, 0.02, start=now)
    tuner.on_key(Key.STOP)
    tuner.on_key(Key.REJECT)  # 1試行目は不良
    tuner.on_key(Key.START)
    _drive(tuner, esp, 30.0, start=now)
    assert tuner.stage == Stage.DONE
    assert [r.status for r in tuner.records] == ["不良", "完了"]
    good = tuner.records[1]
    assert tuner.best == ((good.kp, good.ki), good.cost.total)
    assert tuner.result.kp == good.kp and esp.tuning.kp == pytest.approx(good.kp)


class FakeTransport:
    """restore() 用の送信路。調整要求を受けたら、ackならAPPLIEDを返す。"""

    def __init__(self, ack=True):
        self.ack = ack
        self.tunings = []
        self.actions = []
        self._replies = []

    def send(self, packet):
        self.actions.append(packet.action)

    def send_tuning(self, tuning):
        self.tunings.append(tuning)
        if self.ack:
            self._replies.append(TuningReply(TuningResult.APPLIED, tuning))

    def poll_status(self):
        return []

    def take_replies(self):
        replies, self._replies = self._replies, []
        return replies


def _rejected_only_tuner():
    """2試行とも不良にして終える。最初の候補は基準なので、2試行目で値が変わる。"""
    tuner = Autotuner(DEFAULT, SPACE, 5, _pattern(), seed=0)
    esp = FakeEsp()
    now = 0.0
    for _ in range(2):
        tuner.on_key(Key.START)
        while tuner.stage != Stage.RUN:
            now = _drive(tuner, esp, 0.02, start=now)
        tuner.on_key(Key.STOP)
        tuner.on_key(Key.REJECT)
    assert esp.tuning != DEFAULT  # 受信側には不良の候補が残っている
    tuner.on_key(Key.FINISH)
    assert tuner.stage == Stage.DONE and tuner.result is None
    return tuner


def test_restore_sends_baseline_after_rejected_only_finish():
    tuner = _rejected_only_tuner()
    transport = FakeTransport()
    app.restore(transport, tuner, 0)
    assert transport.tunings and transport.tunings[-1] == DEFAULT
    assert tuner.restored


def test_restore_waits_for_ack_after_unconfirmed_candidate(monkeypatch):
    """候補を送って応答が失われたあとでも、基準を送り直して応答を待つ。"""
    monkeypatch.setattr(app, "RESTORE_S", 0.2)
    tuner = Autotuner(DEFAULT, SPACE, 5, _pattern(), seed=0)
    tuner.on_reply(TuningReply(TuningResult.APPLIED, DEFAULT))  # 基準は確認済み
    tuner.sync.request(replace(DEFAULT, kp=5.0))
    assert tuner.sync.due(0.0)  # 候補を送ったが応答なし
    transport = FakeTransport(ack=False)
    app.restore(transport, tuner, 0)
    assert transport.tunings == [DEFAULT] and not tuner.restored
    transport.ack = True
    app.restore(transport, tuner, 0)
    assert transport.tunings[-1] == DEFAULT and tuner.restored


def test_restore_keeps_braking_when_quit_while_stopped(monkeypatch):
    """強制停止の直後に終えても、制動に必要な時間BRAKEを送ってからDISARMする。"""
    monkeypatch.setattr(app, "BRAKE_S", 0.1)
    tuner = Autotuner(DEFAULT, SPACE, 5, _pattern(), seed=0)
    tuner.on_reply(TuningReply(TuningResult.APPLIED, DEFAULT))
    tuner.on_key(Key.START)
    tuner.on_key(Key.STOP)  # 同じ入力処理でspaceとqを読んだ場合
    assert tuner.stage == Stage.STOPPED and not tuner.sync.pending
    transport = FakeTransport()
    app.restore(transport, tuner, 0)
    assert transport.actions[0] == Action.BRAKE
    assert transport.actions.count(Action.BRAKE) >= 3
    assert tuner.restored


def test_continuous_waits_for_enter_after_retry():
    """連続実行でも、停止から復旧したあとはEnterを待つ。"""
    tuner = Autotuner(DEFAULT, SPACE, 5, _pattern(), continuous=True, seed=0)
    esp = FakeEsp()
    tuner.on_key(Key.START)
    now = 0.0
    while tuner.done_trials < 1 or tuner.stage != Stage.RUN:
        now = _drive(tuner, esp, 0.02, start=now)
    assert tuner.records[-1].status == "完了"  # 1試行目は正常に終わった
    tuner.on_key(Key.STOP)
    tuner.on_key(Key.RETRY)
    now = _drive(tuner, esp, 1.0, start=now)
    assert tuner.stage == Stage.IDLE and esp.state == DeviceState.DISARM
    tuner.on_key(Key.START)
    _drive(tuner, esp, 1.5, start=now)
    assert tuner.stage == Stage.RUN


def test_missing_telemetry_stops():
    tuner = Autotuner(DEFAULT, SPACE, 2, _pattern(), seed=0)
    esp = FakeEsp(deliver_telemetry=False)
    tuner.on_key(Key.START)
    _drive(tuner, esp, 5.0)
    assert tuner.stage == Stage.STOPPED and "テレメトリ" in tuner.message


def test_fault_status_while_running_stops():
    tuner = Autotuner(DEFAULT, SPACE, 2, _pattern(), seed=0)
    esp = FakeEsp()
    tuner.on_key(Key.START)
    now = 0.0
    while tuner.stage != Stage.RUN:
        now = _drive(tuner, esp, 0.02, start=now)
    now = _drive(tuner, esp, 0.6, start=now)
    tuner.on_status(now, Status(DeviceState.FAULT, 0, 1))
    assert tuner.stage == Stage.STOPPED


def test_manual_mode_needs_controller_and_excitation():
    tuner = Autotuner(DEFAULT, SPACE, 1, None, seed=0, manual_excite_s=1.0)
    esp = FakeEsp()
    tuner.on_key(Key.START)
    tuner.step(0.0, None)
    assert tuner.stage == Stage.STOPPED  # コントローラーなし
    tuner.on_key(Key.RETRY)
    tuner.on_key(Key.START)
    now = _drive(tuner, esp, 2.0, demand=DriveCommand())  # 中立でARM
    assert tuner.stage == Stage.RUN
    now = _drive(tuner, esp, 1.5, demand=DriveCommand(vx=0.2), start=now)
    assert tuner.stage == Stage.RUN  # 動かしている間は終わらない
    _drive(tuner, esp, 10.0, demand=DriveCommand(), start=now)
    assert tuner.stage == Stage.DONE and tuner.records[0].status == "完了"


def test_render_is_plain_text():
    tuner = Autotuner(DEFAULT, SPACE, 2, _pattern(), seed=0)
    lines = render(tuner, ["log1", "log2"], 40, 80)
    assert any("自動ゲイン調整" in line for line in lines)
    assert all(width(line) <= 79 for line in lines)
    tuner.on_telemetry(
        0.0,
        Telemetry(DeviceState.ARMED, False, 1, (100,) * 4, (-50,) * 4, (300,) * 4),
    )
    assert any("ID1" in line and "#" in line for line in render(tuner, [], 40, 80))
    assert len(render(tuner, [], 5, 80)) == 5
    assert width(clip("あいう", 5)) == 4
    assert bar(5, 10, 4) == "  |# " and bar(-10, 10, 4) == "##|  "
