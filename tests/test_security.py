import os
import subprocess
import time
from pathlib import Path
import pytest
from sakura_avenue.command import DriveCommand
from sakura_avenue.config_sync import ConfigSync
from sakura_avenue.keys import (
    OperatorKey,
    cpp_config,
    generate_key,
    load_key,
    write_key,
)
from sakura_avenue.network import UdpTransport
from sakura_avenue.protocol import (
    Action,
    ConfigAck,
    ConfigResult,
    DeviceState,
    Param,
    Status,
    decode_command,
    encode_config_ack,
    encode_status,
)

KEY = OperatorKey("operator", bytes(range(1, 33)))


def test_key_file_roundtrip_and_permissions(tmp_path):
    path = tmp_path / "op.key"
    key = generate_key("operator")
    write_key(path, key)
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_key(path) == key
    with pytest.raises(FileExistsError):
        write_key(path, key)  # 上書きしない
    path.chmod(0o644)
    with pytest.raises(PermissionError):
        load_key(path)
    assert key.psk.hex() not in repr(key)  # 鍵をログへ出さない
    assert key.psk.hex()[:2] in cpp_config(key).replace("0x", "")


@pytest.mark.parametrize("text", ['identity = "op"\n', 'psk = "00"\n', "junk"])
def test_key_file_rejects_invalid(tmp_path, text):
    path = tmp_path / "bad.key"
    path.write_text(text)
    path.chmod(0o600)
    with pytest.raises(ValueError):
        load_key(path)


@pytest.mark.parametrize(
    "identity,psk",
    [
        ("", b"\1" * 32),
        ("op", b"\0" * 32),
        ("op", b"\1" * 31),
        ('op";int x;//', b"\1" * 32),  # C++/TOMLへの注入
    ],
)
def test_operator_key_validation(identity, psk):
    with pytest.raises(ValueError):
        OperatorKey(identity, psk)


class FakeLink:
    def __init__(self):
        self.connected, self.generation = False, 0
        self.inbox, self.sent = [], []

    def establish(self):
        self.connected, self.generation = True, self.generation + 1

    def step(self, now):
        got, self.inbox = self.inbox, []
        return got

    def send(self, data):
        self.sent.append(data)
        return self.connected

    def reset(self):
        self.connected = False

    close = reset


def test_transport_sequence_per_session_and_drops_stale_status():
    link = FakeLink()
    t = UdpTransport("127.0.0.1", 1, KEY, link=link)
    assert t.session is None and not t.send(Action.DISARM)
    link.establish()
    assert t.send(Action.DISARM) and t.send(Action.ARM)
    assert [decode_command(d).sequence for d in link.sent] == [1, 2]
    link.inbox = [
        encode_status(Status(DeviceState.ARMED, 0, 2)),
        encode_status(Status(DeviceState.DISARM, 0, 1)),  # 古い
        encode_config_ack(ConfigAck(7, ConfigResult.APPLIED)),
        b"\xff\x02garbage",
    ]
    got = t.poll(0)
    assert got == [Status(DeviceState.ARMED, 0, 2), ConfigAck(7, ConfigResult.APPLIED)]
    # 新しいセッションでは連番とSTATUSの順序を数え直す。
    link.establish()
    link.sent.clear()
    link.inbox = [encode_status(Status(DeviceState.DISARM, 0, 1))]
    assert t.poll(0) == [Status(DeviceState.DISARM, 0, 1)]
    assert t.send(Action.DISARM) and decode_command(link.sent[0]).sequence == 1
    assert t.session == 2


def test_config_sync_waits_for_matching_ack():
    sync = ConfigSync({Param.SPEED_KP: 12.0})
    sync.on_session()
    assert sync.due(0.0) and not sync.due(0.1) and sync.due(0.2)
    sync.on_ack(ConfigAck(sync.request_id + 1, ConfigResult.APPLIED))  # 別の要求
    assert sync.pending
    sync.on_ack(ConfigAck(sync.request_id, ConfigResult.NOT_DISARMED))
    assert sync.pending and not sync.failed
    sync.on_ack(ConfigAck(sync.request_id, ConfigResult.APPLIED))
    assert not sync.pending
    sync.on_session()  # 受信側の再起動に備えて送り直す
    assert sync.pending
    assert not ConfigSync({}).pending


def _peer_binary() -> Path | None:
    env = os.environ.get("SAKURA_DTLS_PEER")
    if env:
        assert Path(env).exists(), f"SAKURA_DTLS_PEER={env} not found"
        return Path(env)
    built = Path(__file__).resolve().parents[1] / "build/host/dtls_peer"
    return built if built.exists() else None


@pytest.fixture
def dtls_peer():
    """C++のReceiver(ESP32と同じコード)をlocalhostのUDPで起動する。"""
    binary = _peer_binary()
    if binary is None:
        pytest.skip("build tests/host first (dtls_peer)")

    def start(identity="operator", psk=KEY.psk, port=47210):
        proc = subprocess.Popen(
            [str(binary), str(port), identity, psk.hex(), "5"],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert proc.stdout.readline().strip() == "ready"
        procs.append(proc)
        return port, proc

    procs = []
    yield start
    for p in procs:
        p.kill()
        p.wait()


def _run(transport, seconds, on_tick):
    seen, start = [], time.monotonic()
    while time.monotonic() - start < seconds:
        now = time.monotonic()
        seen += transport.poll(now)
        on_tick(now - start, seen)
        time.sleep(0.01)
    return seen


def test_interop_with_cpp_receiver(dtls_peer):
    port, proc = dtls_peer()
    t = UdpTransport("127.0.0.1", port, KEY)
    state = {"est": None}

    def tick(elapsed, seen):
        if t.session is None:
            return
        state["est"] = state["est"] or elapsed
        dt = elapsed - state["est"]
        if not any(isinstance(m, ConfigAck) for m in seen):
            t.send_config(1, {Param.SPEED_KP: 12.0})
        if dt < 0.3:
            t.send(Action.DISARM)
        elif dt < 0.4:
            t.send(Action.ARM)
        else:
            t.send(Action.DRIVE, DriveCommand(0.5, 0, 0))

    try:
        seen = _run(t, 1.5, tick)
    finally:
        t.close()
    assert state["est"] is not None and state["est"] < 1.0
    assert ConfigAck(1, ConfigResult.APPLIED) in seen
    states = [m.state for m in seen if isinstance(m, Status)]
    assert DeviceState.DISARM in states and states[-1] == DeviceState.ARMED


def test_interop_rejects_wrong_key(dtls_peer):
    port, _ = dtls_peer()
    wrong = OperatorKey("operator", bytes(32 * [7]))
    t = UdpTransport("127.0.0.1", port, wrong)
    try:
        seen = _run(t, 0.8, lambda elapsed, seen: t.send(Action.ARM))
        assert t.session is None and seen == []
    finally:
        t.close()


def test_keygen_writes_both_files(tmp_path, monkeypatch, capsys):
    from sakura_avenue import keygen

    out = tmp_path / "operator.key"
    monkeypatch.setattr("sys.argv", ["sakura-keygen", "--out", str(out)])
    keygen.main()
    key = load_key(out)
    cpp = Path(f"{out}.hpp")
    assert cpp.stat().st_mode & 0o777 == 0o600
    assert cpp.read_text().strip() == cpp_config(key)
    assert key.psk.hex() not in capsys.readouterr().out  # 鍵は端末へ出さない
