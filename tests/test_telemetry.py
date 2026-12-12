import pytest
from sakura_avenue.protocol import (
    DeviceState,
    Telemetry,
    decode_telemetry,
    encode_telemetry,
)

# tests/host/test.cpp と protocol/specification.md と同じバイト列。
ARMED = "53520101010203040064ff9c00001c9e005affa10001ffff01f4fe0c0000f448"
BRAKING = "5352018000000007" + "00" * 24


def test_telemetry_vectors():
    t = Telemetry(
        DeviceState.ARMED,
        False,
        0x01020304,
        (100, -100, 0, 7326),
        (90, -95, 1, -1),
        (500, -500, 0, -3000),
    )
    assert encode_telemetry(t).hex() == ARMED
    assert decode_telemetry(bytes.fromhex(ARMED)) == t
    b = decode_telemetry(bytes.fromhex(BRAKING))
    assert b.braking and b.state == DeviceState.DISARM and b.counter == 7


@pytest.mark.parametrize(
    "data",
    [
        bytes.fromhex(ARMED)[:-1],
        bytes.fromhex(ARMED) + b"\0",
        bytes.fromhex("5354" + ARMED[4:]),  # magic
        bytes.fromhex("535202" + ARMED[6:]),  # version
        bytes.fromhex("53520104" + ARMED[8:]),  # 予約ビット
    ],
)
def test_telemetry_rejects(data):
    with pytest.raises(ValueError):
        decode_telemetry(data)
