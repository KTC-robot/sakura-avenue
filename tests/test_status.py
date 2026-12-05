import json
import logging
from pathlib import Path
import pytest
from sakura_avenue.protocol import (
    DeviceState,
    Status,
    decode,
    decode_status,
    encode_status,
)
from conftest import FakeTransport

VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "protocol/golden_vectors.json").read_text()
)["statuses"]


@pytest.mark.parametrize("v", VECTORS)
def test_status_vectors(v):
    status = Status(DeviceState(v["state"]), v["flags"], v["counter"])
    assert encode_status(status).hex() == v["hex"]
    assert decode_status(bytes.fromhex(v["hex"])) == status


def test_status_flags():
    s = decode_status(bytes.fromhex(VECTORS[0]["hex"]))
    assert s.state == DeviceState.ARMED and s.motor_ok and s.interlock_ok
    f = decode_status(bytes.fromhex(VECTORS[1]["hex"]))
    assert f.wifi_ok and not f.motor_ok and not f.can_ok and not f.feedback_ok


@pytest.mark.parametrize(
    "data",
    [
        b"",
        bytes.fromhex(VECTORS[0]["hex"])[:-1],
        bytes.fromhex("0102000000010100"),  # COMMAND種別
        bytes.fromhex("0201000000010100"),  # 旧version
        bytes.fromhex("0202000000010900"),  # state
    ],
)
def test_status_rejects_invalid(data):
    with pytest.raises(ValueError):
        decode_status(data)
    assert decode(data) is None


def test_motor_ok_needs_can_and_feedback():
    assert Status(DeviceState.DISARM, 0b0110, 0).motor_ok
    assert not Status(DeviceState.DISARM, 0b0100, 0).motor_ok
    assert not Status(DeviceState.DISARM, 0b0010, 0).motor_ok


def test_cli_logs_status_warns_on_silence_and_reconnects(run_pilot, caplog):
    beats = [Status(DeviceState.ARMED, 0x0F, 1), Status(DeviceState.DISARM, 0x04, 2)]
    transport = FakeTransport()
    # 最初の2周期だけハートビートが届き、その後は途絶える
    transport.inbound = lambda now: [beats.pop(0)] if beats else []
    with caplog.at_level(logging.INFO):
        run_pilot(transport, [], ticks=300)
    text = caplog.text
    assert "STATUS=ARMED モータOK" in text
    assert "STATUS=DISARM モータNG" in text
    assert text.count("STATUS応答なし") == 1
    assert transport.resets == 1  # セッションを張り直す
