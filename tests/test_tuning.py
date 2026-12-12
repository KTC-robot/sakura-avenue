import json
import os
import socket
import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from sakura_avenue.network import TELEMETRY_KEEP, UdpTransport
from sakura_avenue.protocol import (
    DeviceState,
    Telemetry,
    Tuning,
    TuningReply,
    TuningResult,
    decode_tuning,
    decode_tuning_reply,
    encode_telemetry,
    encode_tuning,
    encode_tuning_reply,
)
from sakura_avenue.tuning import DEFAULT, TuningSync, check, load

VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "protocol/tuning_vectors.json").read_text()
)
KEYS = ("kp", "ki", "max_current", "speed_fraction", "slew_rpm_s")
EXAMPLE = Path(__file__).resolve().parents[1] / "gains.example.toml"


def toml(**values) -> str:
    return "\n".join(f"{k} = {v!r}" for k, v in values.items()) + "\n"


def write(path: Path, text: str, bump: int) -> None:
    """mtimeを確実に変えて書き込む(同じ秒の書き換えでも検出させる)。"""
    path.write_text(text)
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + bump * 1_000_000_000))


@pytest.mark.parametrize("v", VECTORS)
def test_tuning_vectors(v):
    tuning = Tuning(*(v[k] for k in KEYS))
    if v["kind"] == "request":
        assert encode_tuning(tuning).hex() == v["hex"]
        assert decode_tuning(bytes.fromhex(v["hex"])) == tuning
    else:
        reply = TuningReply(TuningResult(v["result"]), tuning)
        assert encode_tuning_reply(reply).hex() == v["hex"]
        assert decode_tuning_reply(bytes.fromhex(v["hex"])) == reply


def test_reply_rejects_invalid():
    good = bytes.fromhex(VECTORS[1]["hex"])
    for data in (good[:-1], b"ST" + good[2:], good[:2] + b"\x02" + good[3:]):
        with pytest.raises(ValueError):
            decode_tuning_reply(data)
    with pytest.raises(ValueError):
        decode_tuning_reply(good[:3] + b"\x09" + good[4:])  # result


def test_example_and_default_are_valid():
    assert load(EXAMPLE) == load(EXAMPLE)
    check(DEFAULT)
    # 例のslew 7326.4 はfloat32にすると上限と同じ値。
    assert encode_tuning(load(EXAMPLE)) == encode_tuning(DEFAULT)


@pytest.mark.parametrize(
    "name,value",
    [
        ("kp", 20.01),
        ("ki", -0.1),
        ("max_current", 99.0),
        ("max_current", 3001.0),
        ("speed_fraction", 0.81),
        ("speed_fraction", 0.04),
        ("slew_rpm_s", 7327.0),
        ("slew_rpm_s", 499.0),
        ("kp", float("nan")),
        ("max_current", 10**40),  # float32にできない巨大な整数
    ],
)
def test_out_of_range(name, value):
    values = dict(zip(KEYS, DEFAULT.values())) | {name: value}
    with pytest.raises(ValueError):
        check(Tuning(**values))


def test_load_requires_all_keys(tmp_path):
    values = dict(zip(KEYS, DEFAULT.values()))
    p = tmp_path / "g.toml"
    p.write_text(toml(**{k: v for k, v in values.items() if k != "ki"}))
    with pytest.raises(ValueError, match="不足"):
        load(p)
    p.write_text(toml(**values, kd=1.0))
    with pytest.raises(ValueError, match="不明"):
        load(p)
    p.write_text(toml(**values | {"kp": "fast"}))
    with pytest.raises(ValueError):
        load(p)
    p.write_text("kp = [")
    with pytest.raises(ValueError):
        load(p)
    p.write_text(toml(**values | {"max_current": 2000}))  # 整数も可
    assert load(p).max_current == 2000.0


def reply(tuning, result=TuningResult.APPLIED):
    return TuningReply(result, tuning)


def test_sync_sends_until_confirmed_and_resends(tmp_path):
    p = tmp_path / "g.toml"
    p.write_text(EXAMPLE.read_text())
    sync = TuningSync(p)
    assert sync.pending
    assert sync.due(0.0)
    assert not sync.due(0.1)  # 再送間隔0.2秒
    assert sync.due(0.2)
    # 違う値・拒否の応答では確定しない。
    other = Tuning(1.0, 1.0, 1500.0, 0.5, 1000.0)
    sync.on_reply(reply(other))
    sync.on_reply(reply(sync.desired, TuningResult.NOT_DISARMED))
    assert sync.pending
    sync.on_reply(reply(sync.desired))
    assert not sync.pending and not sync.due(1.0)


def test_sync_reloads_changed_file_and_keeps_old_on_error(tmp_path, caplog):
    p = tmp_path / "g.toml"
    values = dict(zip(KEYS, DEFAULT.values()))
    write(p, toml(**values), 0)
    sync = TuningSync(p)
    sync.on_reply(reply(sync.desired))
    assert not sync.pending
    write(p, toml(**values | {"kp": 12.0}), 1)
    assert sync.poll_file(1.0)
    assert sync.desired.kp == 12.0 and sync.pending
    assert not sync.poll_file(1.1)  # 確認間隔0.5秒
    write(p, toml(**values | {"kp": 99.0}), 2)  # 範囲外は無視
    assert not sync.poll_file(2.0)
    assert sync.desired.kp == 12.0
    assert "直前の値を維持" in caplog.text
    write(p, "kp = [", 3)  # 編集途中
    assert not sync.poll_file(3.0)
    assert sync.desired.kp == 12.0


def test_sync_resends_after_receiver_restart(tmp_path):
    p = tmp_path / "g.toml"
    p.write_text(EXAMPLE.read_text())
    sync = TuningSync(p)
    sync.on_status(10)
    sync.on_reply(reply(sync.desired))
    sync.on_status(11)
    assert not sync.pending
    sync.on_status(0)  # 連番が戻った = 受信側が再起動した
    assert sync.pending


def test_sync_resends_confirmed_value_after_unconfirmed_change():
    """未確認の値が受信側に届いた可能性があるので、確認済みの値へ戻すときも送り直す。"""
    sync = TuningSync(None, DEFAULT)
    sync.on_reply(reply(DEFAULT))
    assert not sync.pending
    candidate = Tuning(5.0, 1.0, *DEFAULT.values()[2:])
    sync.request(candidate)
    assert sync.due(0.0)  # 送ったが応答が失われた
    sync.request(DEFAULT)
    assert sync.pending and sync.due(1.0)
    sync.on_reply(reply(DEFAULT))
    assert not sync.pending
    # 確認済みの値から変えるときは、確認を保ったまま(戻せばそのまま反映済み)。
    sync.request(candidate)
    sync.on_reply(reply(candidate))
    sync.request(DEFAULT)
    sync.request(candidate)
    assert not sync.pending


def test_sync_warns_once_without_reply(tmp_path, caplog):
    p = tmp_path / "g.toml"
    p.write_text(EXAMPLE.read_text())
    sync = TuningSync(p)
    t = 0.0
    while t < 10:
        sync.due(t)
        t += 0.2
    assert caplog.text.count("調整値の応答がありません") == 1


def test_send_tuning_and_reply_over_udp():
    esp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    esp.bind(("127.0.0.1", 0))
    esp.settimeout(1)
    transport = UdpTransport(*esp.getsockname())
    pi = ("127.0.0.1", transport.socket.getsockname()[1])
    try:
        transport.send_tuning(DEFAULT)
        assert decode_tuning(esp.recv(100)) == Tuning(*DEFAULT.values())
        esp.sendto(encode_tuning_reply(reply(DEFAULT)), pi)
        esp.sendto(bytes.fromhex("535401010f0001020304"), pi)  # ハートビートも届く
        time.sleep(0.05)
        statuses = transport.poll_status()
        assert len(statuses) == 1
        assert transport.take_replies() == [reply(DEFAULT)]
        assert transport.take_replies() == []
    finally:
        transport.close()
        esp.close()


def test_untaken_telemetry_is_bounded():
    """sakura-pilotはテレメトリを取り出さない。溜め続けず、新しい分だけ残す。"""
    esp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    esp.bind(("127.0.0.1", 0))
    transport = UdpTransport(*esp.getsockname())
    pi = ("127.0.0.1", transport.socket.getsockname()[1])
    total = TELEMETRY_KEEP + 100
    try:
        for i in range(total):
            t = Telemetry(DeviceState.ARMED, False, i, (0,) * 4, (0,) * 4, (0,) * 4)
            esp.sendto(encode_telemetry(t), pi)
            if i % 50 == 49:
                time.sleep(0.01)
                transport.poll_status()
        # 最後のパケットが届くまで読む(固定の待ち時間に頼らない)。
        kept = []
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            transport.poll_status()
            kept = list(transport._telemetry)
            if kept and kept[-1].counter == total - 1:
                break
            time.sleep(0.01)
        kept = transport.take_telemetry()
        assert len(kept) == TELEMETRY_KEEP
        assert [t.counter for t in kept] == list(range(total - TELEMETRY_KEEP, total))
        assert transport.take_telemetry() == []
    finally:
        transport.close()
        esp.close()


def test_cli_gains_requires_host(monkeypatch):
    import sakura_avenue.main as pilot

    monkeypatch.setattr("sys.argv", ["sakura-pilot", "--gains", str(EXAMPLE)])
    with pytest.raises(SystemExit):
        pilot.main()


def test_cli_holds_arm_until_tuning_applied(monkeypatch):
    """調整値の反映を確認するまでARMせず、確認後にlink_timeを経てARMする。"""
    import sakura_avenue.main as pilot

    sent, clock, calls = [], {"t": 0.0}, {"n": 0}
    replies = []

    def read_events(timeout):
        calls["n"] += 1
        if calls["n"] > 250:  # 50Hzで約5秒
            raise KeyboardInterrupt
        return []

    fake = SimpleNamespace(axis_info={}, read_events=read_events, close=lambda: None)

    class Transport:
        def __init__(self, *args):
            pass

        def send(self, packet):
            sent.append(packet.action)

        def send_tuning(self, tuning):
            sent.append("SG")
            # 2秒たってから受信側が適用したと応答する
            if clock["t"] >= 2.0:
                replies.append(TuningReply(TuningResult.APPLIED, tuning))

        def poll_status(self):
            return []

        def take_replies(self):
            out = replies[:]
            replies.clear()
            return out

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
        ["sakura-pilot", "--host", "127.0.0.1", "--port", "50000"]
        + ["--gains", str(EXAMPLE)],
    )
    pilot.main()
    first_arm = sent.index(pilot.Action.ARM)
    last_sg = len(sent) - 1 - sent[::-1].index("SG")
    assert last_sg < first_arm  # 反映後は送らない
    assert sent.count("SG") >= 10  # 0.2秒ごとに再送
    # 反映確認(約2秒)から1秒のリンク時間を経てARMする。
    assert first_arm >= 3.0 / 0.02
    assert pilot.Action.DRIVE in sent
