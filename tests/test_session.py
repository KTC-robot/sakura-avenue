import pytest
from sakura_avenue.command import DriveCommand
from sakura_avenue.protocol import Action, Packet
from sakura_avenue.safety import Safety, State
from sakura_avenue.session import ArmSession, Phase
from conftest import FakeTransport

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


def test_cli_rejects_auto_arm_rate_slower_than_receiver_timeout(monkeypatch):
    import sakura_avenue.main as pilot

    monkeypatch.setattr("sys.argv", ["sakura-pilot", "--hz", "5"])
    with pytest.raises(SystemExit):
        pilot.main()


def test_cli_waits_links_arms_and_drives(run_pilot):
    transport, released = FakeTransport(), []
    pilot, _ = run_pilot(transport, [], ticks=80, released=released)
    actions = transport.actions
    first_arm = actions.index(pilot.Action.ARM)
    assert all(a == pilot.Action.DISARM for a in actions[:first_arm])
    assert first_arm >= 50  # 約1秒のリンク時間
    assert actions[first_arm : first_arm + 5] == [pilot.Action.ARM] * 5
    assert pilot.Action.DRIVE in actions
    assert actions[-1] == pilot.Action.DISARM
    assert transport.released + released == ["transport", "device"]


def test_cli_does_not_send_until_session_established(run_pilot):
    """DTLSセッション確立前は指令を送らない。確立したらリンクからやり直す。"""
    transport = FakeTransport(session=None)

    def inbound(now):
        if now >= 101.0:
            transport.session = 1
        return []

    transport.inbound = inbound
    pilot, _ = run_pilot(transport, [], ticks=150)
    actions = transport.actions
    # 確立(1秒後)からさらにlink-time(1秒)経つまではARMしない。
    assert actions.index(pilot.Action.ARM) >= 50
    assert pilot.Action.DRIVE in actions


def test_cli_holds_arm_until_config_applied(run_pilot):
    from sakura_avenue.protocol import ConfigAck, ConfigResult, Param

    transport = FakeTransport()

    def inbound(now):
        if now >= 103.0 and transport.configs:
            return [ConfigAck(transport.configs[-1][0], ConfigResult.APPLIED)]
        return []

    transport.inbound = inbound
    pilot, _ = run_pilot(transport, ["--param", "kp=12", "--param", "ki=2"], 250)
    assert transport.configs[0][1] == {Param.SPEED_KP: 12.0, Param.SPEED_KI: 2.0}
    actions = transport.actions
    assert actions.index(pilot.Action.ARM) >= 150  # 反映(3秒後)まではDISARMのみ
    assert pilot.Action.DRIVE in actions


def test_cli_never_arms_when_config_rejected(run_pilot):
    from sakura_avenue.protocol import ConfigAck, ConfigResult

    transport = FakeTransport()

    def inbound(now):
        if transport.configs:
            return [ConfigAck(transport.configs[-1][0], ConfigResult.OUT_OF_RANGE)]
        return []

    transport.inbound = inbound
    pilot, _ = run_pilot(transport, ["--param", "kp=12"], 150)
    assert set(transport.actions) == {pilot.Action.DISARM}
    assert len(transport.configs) == 1  # 拒否されたら送り直さない


@pytest.mark.parametrize("arg", ["kp=21", "ki=-1", "kd=1", "kp"])
def test_cli_rejects_invalid_param(run_pilot, arg):
    with pytest.raises(SystemExit):
        run_pilot(FakeTransport(), ["--param", arg], 1)


def test_cli_requires_key_file(monkeypatch):
    import sakura_avenue.main as pilot

    monkeypatch.setattr("sys.argv", ["sakura-pilot", "--host", "127.0.0.1"])
    with pytest.raises(SystemExit):
        pilot.main()


def test_cli_no_arm_sends_only_disarm(run_pilot):
    transport = FakeTransport()
    pilot, _ = run_pilot(transport, ["--no-arm"], 100)
    assert set(transport.actions) == {pilot.Action.DISARM}


def test_cli_accepts_slow_rate_with_no_arm(run_pilot):
    transport = FakeTransport()
    pilot, _ = run_pilot(transport, ["--hz", "5", "--no-arm"], 3, dt=0.2)
    assert transport.actions and set(transport.actions) == {pilot.Action.DISARM}
