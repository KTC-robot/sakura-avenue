from types import SimpleNamespace
import pytest
from sakura_avenue.command import DriveCommand
from sakura_avenue.protocol import Action, Packet
from sakura_avenue.safety import Safety, State
from sakura_avenue.session import ArmSession, Phase

NEUTRAL = DriveCommand()
MOVED = DriveCommand(0.5, 0.0, 0.0)


def run(session, times, command=NEUTRAL):
    return [session.update(t, command) for t in times]


def test_disarm_until_link_time_then_arm_then_drive():
    s = ArmSession(link_time=1.0, arm_packets=3)
    early = run(s, [0.0, 0.5, 0.99])
    assert all(a == Action.DISARM for a, _ in early)
    arms = run(s, [1.0, 1.02, 1.04])
    assert [a for a, _ in arms] == [Action.ARM] * 3
    assert all(c == NEUTRAL for _, c in arms)
    assert s.phase == Phase.DRIVING
    action, cmd = s.update(1.06, MOVED)
    assert (action, cmd) == (Action.DRIVE, MOVED)


def test_moving_sticks_restart_link_timer():
    s = ArmSession(link_time=1.0)
    s.update(0.0, NEUTRAL)
    assert s.update(0.9, MOVED) == (Action.DISARM, NEUTRAL)
    # 動かした時点から数え直す。0.9+1.0に届くまでARMしない。
    assert s.update(1.5, NEUTRAL)[0] == Action.DISARM
    assert s.update(1.89, NEUTRAL)[0] == Action.DISARM
    assert s.update(1.91, NEUTRAL)[0] == Action.ARM


def test_move_during_arming_aborts_to_linking():
    s = ArmSession(link_time=1.0, arm_packets=5)
    s.update(0.0, NEUTRAL)
    assert s.update(1.0, NEUTRAL)[0] == Action.ARM
    assert s.phase == Phase.ARMING
    assert s.update(1.02, MOVED) == (Action.DISARM, NEUTRAL)
    assert s.phase == Phase.LINKING


def test_no_arm_never_arms():
    s = ArmSession(link_time=0.2, auto_arm=False)
    acts = {a for a, _ in run(s, [i * 0.1 for i in range(50)])}
    assert acts == {Action.DISARM}


@pytest.mark.parametrize(
    "kwargs", [{"link_time": 0.1}, {"link_time": float("nan")}, {"arm_packets": 0}]
)
def test_invalid_args(kwargs):
    with pytest.raises(ValueError):
        ArmSession(**kwargs)


def test_receiver_reaches_armed_and_drives():
    """参照安全状態機械が、この送信手順でARMEDになりDRIVEを受け付ける。"""
    s = ArmSession(link_time=0.5, arm_packets=3)
    safety = Safety()
    seq, now, armed_at = 0, 0.0, None
    for _ in range(60):
        action, cmd = s.update(now, NEUTRAL)
        armed = safety.accept(Packet(seq, action, cmd), now)
        if armed and armed_at is None:
            armed_at = now
        seq, now = seq + 1, now + 0.02
    assert armed_at is not None and armed_at >= 0.5
    assert safety.state == State.ARMED
    assert safety.accept(Packet(seq, *s.update(now, MOVED)), now) is True


def test_cli_waits_links_arms_and_drives(monkeypatch):
    import sakura_avenue.main as pilot

    packets, released = [], []
    clock = {"t": 100.0}
    calls = {"n": 0}

    def read_events(timeout):
        calls["n"] += 1
        if calls["n"] > 80:  # 50Hz で約1.6秒後に終了
            raise KeyboardInterrupt
        return []

    fake = SimpleNamespace(
        axis_info={}, read_events=read_events, close=lambda: released.append("device")
    )

    class Transport:
        def __init__(self, *args):
            pass

        def send(self, packet):
            packets.append(packet)

        def poll_status(self):
            return []

        def close(self):
            released.append("transport")

    monkeypatch.setattr(pilot, "find_controller", lambda: fake)
    monkeypatch.setattr(pilot, "UdpTransport", Transport)
    monkeypatch.setattr(pilot.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        pilot.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + 0.02)
    )
    monkeypatch.setattr(
        "sys.argv", ["sakura-pilot", "--host", "127.0.0.1", "--port", "50000"]
    )
    pilot.main()
    actions = [p.action for p in packets]
    first_arm = actions.index(pilot.Action.ARM)
    assert all(a == pilot.Action.DISARM for a in actions[:first_arm])
    assert first_arm >= 50  # 約1秒のリンク時間
    assert actions[first_arm : first_arm + 5] == [pilot.Action.ARM] * 5
    assert pilot.Action.DRIVE in actions
    assert actions[-1] == pilot.Action.DISARM
    assert released == ["transport", "device"]


def test_cli_no_arm_sends_only_disarm(monkeypatch):
    import sakura_avenue.main as pilot

    packets, clock, calls = [], {"t": 0.0}, {"n": 0}

    def read_events(timeout):
        calls["n"] += 1
        if calls["n"] > 100:
            raise KeyboardInterrupt
        return []

    fake = SimpleNamespace(axis_info={}, read_events=read_events, close=lambda: None)

    class Transport:
        def __init__(self, *args):
            pass

        def send(self, packet):
            packets.append(packet)

        def poll_status(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(pilot, "find_controller", lambda: fake)
    monkeypatch.setattr(pilot, "UdpTransport", Transport)
    monkeypatch.setattr(pilot.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        pilot.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + 0.02)
    )
    monkeypatch.setattr(
        "sys.argv",
        ["sakura-pilot", "--host", "127.0.0.1", "--port", "50000", "--no-arm"],
    )
    pilot.main()
    assert {p.action for p in packets} == {pilot.Action.DISARM}


def _drive(s, t0=0.0):
    """リンクからARM送信まで進め、DRIVING入りした時刻を返す。"""
    s.update(t0, NEUTRAL)
    t = t0 + 1.0
    while s.phase != Phase.DRIVING:
        s.update(t, NEUTRAL)
        t += 0.02
    return t


def test_status_not_armed_restarts_linking():
    s = ArmSession(link_time=1.0, arm_packets=3)
    t = _drive(s)
    assert s.on_status(t + 1.0, armed=False) is True
    assert s.phase == Phase.LINKING
    # DISARMからやり直し、link_time後に再びARMする。
    assert s.update(t + 1.0, NEUTRAL)[0] == Action.DISARM
    assert s.update(t + 1.5, NEUTRAL)[0] == Action.DISARM
    assert s.update(t + 2.01, NEUTRAL)[0] == Action.ARM


def test_status_armed_keeps_driving():
    s = ArmSession(link_time=1.0, arm_packets=3)
    t = _drive(s)
    assert s.on_status(t + 1.0, armed=True) is False
    assert s.phase == Phase.DRIVING


def test_status_within_grace_is_ignored():
    """送信前に作られた古いハートビート(DISARM)ではやり直さない。"""
    s = ArmSession(link_time=1.0, arm_packets=3)
    t = _drive(s)
    assert s.on_status(t + 0.1, armed=False) is False
    assert s.phase == Phase.DRIVING


def test_status_ignored_before_driving():
    s = ArmSession(link_time=1.0)
    assert s.on_status(5.0, armed=False) is False
    assert s.phase == Phase.LINKING


def test_receiver_recovers_when_it_was_not_ready_at_first():
    """ESPの起動が遅れてFAULTになっても、状態報告で復帰してARMEDになる。"""
    s = ArmSession(link_time=0.5, arm_packets=3)
    safety = Safety()
    seq, now, ready_at = 0, 0.0, 2.0  # 2秒までESPは健全でない
    for _ in range(400):
        healthy = now >= ready_at
        action, cmd = s.update(now, NEUTRAL)
        safety.accept(Packet(seq, action, cmd), now, healthy)
        s.on_status(now, safety.state == State.ARMED)
        seq, now = seq + 1, now + 0.02
    assert safety.state == State.ARMED
    assert s.phase == Phase.DRIVING


def test_stop_sends_brake_until_recover():
    s = ArmSession(link_time=1.0, arm_packets=3)
    t = _drive(s)
    s.stop()
    assert s.phase == Phase.STOPPED
    # スティックを動かしていてもBRAKEのみ。状態報告でもやり直さない。
    assert s.update(t, MOVED) == (Action.BRAKE, NEUTRAL)
    assert s.on_status(t + 5.0, armed=False) is False
    assert s.update(t + 5.0, NEUTRAL)[0] == Action.BRAKE
    assert s.recover() is True
    assert s.recover() is False  # 停止中でなければ何もしない
    assert s.update(t + 5.0, NEUTRAL)[0] == Action.DISARM
    assert s.update(t + 5.5, NEUTRAL)[0] == Action.DISARM
    assert s.update(t + 6.01, NEUTRAL)[0] == Action.ARM


def test_hold_blocks_arm_and_restarts_link_time():
    s = ArmSession(link_time=1.0)
    s.update(0.0, NEUTRAL)
    assert s.update(2.0, NEUTRAL, hold=True)[0] == Action.DISARM
    assert s.update(2.5, NEUTRAL)[0] == Action.DISARM  # 解除から数え直す
    assert s.update(3.01, NEUTRAL)[0] == Action.ARM


def test_brake_reference_safety():
    """参照安全状態機械: ARMEDからのBRAKEだけブレーキし、FAULTは解除しない。"""
    safety = Safety()
    safety.accept(Packet(0, Action.BRAKE), 0.0)
    assert safety.state == State.DISARM and not safety.braking
    safety.fault()
    safety.accept(Packet(1, Action.BRAKE), 0.01)
    assert safety.state == State.FAULT
    safety.accept(Packet(2, Action.DISARM), 0.02)
    assert safety.accept(Packet(3, Action.ARM), 0.03)
    assert not safety.accept(Packet(4, Action.BRAKE), 0.04)
    assert safety.state == State.DISARM and safety.braking
    assert not safety.accept(Packet(5, Action.ARM), 0.05)  # 先にDISARMが要る
    safety.accept(Packet(6, Action.DISARM), 0.06)
    assert safety.accept(Packet(7, Action.ARM), 0.07)
    assert not safety.braking


def test_stop_and_recover_with_reference_receiver():
    s = ArmSession(link_time=0.5, arm_packets=3)
    safety = Safety()
    seq, now = 0, 0.0

    def step(command=NEUTRAL):
        nonlocal seq, now
        action, cmd = s.update(now, command)
        safety.accept(Packet(seq, action, cmd), now)
        seq, now = seq + 1, now + 0.02
        return action

    while s.phase != Phase.DRIVING:
        step()
    assert step(MOVED) == Action.DRIVE and safety.state == State.ARMED
    s.stop()
    assert step(MOVED) == Action.BRAKE
    assert safety.state == State.DISARM and safety.braking
    for _ in range(20):
        step(MOVED)
    assert safety.state == State.DISARM
    s.recover()
    for _ in range(60):
        step()
    assert safety.state == State.ARMED and not safety.braking


def _button_cli(monkeypatch, script):
    """scriptの(周期, ボタン, 状態)を順に入力し、送ったActionの列を返す。"""
    import sakura_avenue.main as pilot
    from sakura_avenue.controller.model import ButtonEvent

    packets, clock, calls = [], {"t": 0.0}, {"n": 0}

    def read_events(timeout):
        calls["n"] += 1
        if calls["n"] > 300:
            raise KeyboardInterrupt
        return [ButtonEvent(b, st) for n, b, st in script if n == calls["n"]]

    fake = SimpleNamespace(axis_info={}, read_events=read_events, close=lambda: None)

    class Transport:
        def __init__(self, *args):
            pass

        def send(self, packet):
            packets.append(packet.action)

        def poll_status(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(pilot, "find_controller", lambda: fake)
    monkeypatch.setattr(pilot, "UdpTransport", Transport)
    monkeypatch.setattr(pilot.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        pilot.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + 0.02)
    )
    monkeypatch.setattr(
        "sys.argv", ["sakura-pilot", "--host", "127.0.0.1", "--port", "50000"]
    )
    pilot.main()
    return packets


def test_cli_circle_stops_and_options_recovers(monkeypatch):
    import sakura_avenue.main as pilot
    from sakura_avenue.controller.enum import ButtonCode, ButtonState

    A = pilot.Action
    actions = _button_cli(
        monkeypatch,
        [
            (100, ButtonCode.CIRCLE_BTN, ButtonState.PRESSED),
            (101, ButtonCode.CIRCLE_BTN, ButtonState.RELEASED),
            (150, ButtonCode.OPTIONS_BTN, ButtonState.PRESSED),
        ],
    )
    assert actions[98] == A.DRIVE
    assert actions[99:149] == [A.BRAKE] * 50
    after = actions[149:]
    assert after[0] == A.DISARM
    assert A.ARM in after and A.DRIVE in after
    assert A.BRAKE not in after


def test_cli_stop_wins_over_recover(monkeypatch):
    import sakura_avenue.main as pilot
    from sakura_avenue.controller.enum import ButtonCode, ButtonState

    A = pilot.Action
    actions = _button_cli(
        monkeypatch,
        [
            (100, ButtonCode.CIRCLE_BTN, ButtonState.PRESSED),
            (100, ButtonCode.OPTIONS_BTN, ButtonState.PRESSED),
            # ○を押したままのOPTIONSも無視する
            (120, ButtonCode.OPTIONS_BTN, ButtonState.PRESSED),
        ],
    )
    assert set(actions[99:-1]) == {A.BRAKE}


def test_cli_rejects_auto_arm_rate_slower_than_receiver_timeout(monkeypatch):
    import sakura_avenue.main as pilot

    monkeypatch.setattr("sys.argv", ["sakura-pilot", "--hz", "5"])
    with pytest.raises(SystemExit):
        pilot.main()


def test_cli_accepts_slow_rate_with_no_arm(monkeypatch):
    import sakura_avenue.main as pilot

    packets, clock, calls = [], {"t": 0.0}, {"n": 0}

    def read_events(timeout):
        calls["n"] += 1
        if calls["n"] > 3:
            raise KeyboardInterrupt
        return []

    fake = SimpleNamespace(axis_info={}, read_events=read_events, close=lambda: None)

    class Transport:
        def __init__(self, *args):
            pass

        def send(self, packet):
            packets.append(packet)

        def poll_status(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(pilot, "find_controller", lambda: fake)
    monkeypatch.setattr(pilot, "UdpTransport", Transport)
    monkeypatch.setattr(pilot.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        pilot.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + 0.2)
    )
    monkeypatch.setattr(
        "sys.argv",
        ["sakura-pilot", "--host", "127.0.0.1", "--port", "50000"]
        + ["--hz", "5", "--no-arm"],
    )
    pilot.main()
    assert packets and {p.action for p in packets} == {pilot.Action.DISARM}
