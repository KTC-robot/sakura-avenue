import json
import math
from pathlib import Path
import pytest
from sakura_avenue.command import CommandMapper, DriveCommand, normalize
from sakura_avenue.controller.enum import AxisCode, ButtonState
from sakura_avenue.controller.model import AxisInfo, ControllerState
from sakura_avenue.protocol import (
    Action,
    ConfigAck,
    ConfigResult,
    Packet,
    Param,
    decode,
    decode_command,
    encode_command,
    encode_config_ack,
    encode_config_set,
)
from sakura_avenue.safety import Safety, State


@pytest.mark.parametrize(
    "value,expected", [(0, -1), (128, 0), (255, 1), (130, 0), (-1, -1), (256, 1)]
)
def test_normalize(value, expected):
    assert normalize(value, AxisInfo(128, 0, 255)) == expected


def test_missing_invalid_axis():
    assert normalize(2, None) == 0
    assert normalize(2, AxisInfo(0, 1, 1)) == 0
    with pytest.raises(ValueError):
        normalize(0, None, 1)


def test_mapping():
    infos = {
        code: AxisInfo(127, 0, 254)
        for code in (
            AxisCode.LEFT_STICK_X,
            AxisCode.LEFT_STICK_Y,
            AxisCode.RIGHT_STICK_X,
        )
    }
    state = ControllerState(
        {AxisCode.LEFT_STICK_X: 0, AxisCode.LEFT_STICK_Y: 0, AxisCode.RIGHT_STICK_X: 0},
        infos,
    )
    assert CommandMapper().map(state) == DriveCommand(1, 1, 1)
    state.axis_info[AxisCode.LEFT_TRIGGER_L2] = AxisInfo(0, 0, 255)
    state.axis_values[AxisCode.LEFT_TRIGGER_L2] = 255
    assert CommandMapper().map(state) == DriveCommand(0.25, 0.25, 0.25)
    assert ButtonState.PRESSED == 1 and ButtonState.RELEASED == 0


VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "protocol/golden_vectors.json").read_text()
)


@pytest.mark.parametrize("v", VECTORS["commands"], ids=lambda v: v["name"])
def test_command_vectors(v):
    packet = Packet(
        v["sequence"], Action(v["action"]), DriveCommand(v["vx"], v["vy"], v["wz"])
    )
    assert encode_command(packet).hex() == v["hex"]
    assert decode_command(bytes.fromhex(v["hex"])) == packet


def test_config_vectors():
    for v in VECTORS["config_sets"]:
        params = {Param(p): x for p, x in v["params"]}
        assert encode_config_set(v["request_id"], params).hex() == v["hex"]
    for v in VECTORS["config_acks"]:
        ack = ConfigAck(v["request_id"], ConfigResult(v["result"]))
        assert encode_config_ack(ack).hex() == v["hex"]
        assert decode(bytes.fromhex(v["hex"])) == ack


@pytest.mark.parametrize("offset,value", [(0, 0), (1, 1), (6, 255)])
def test_bad_header(offset, value):
    b = bytearray(encode_command(Packet(1, Action.DISARM)))
    b[offset] = value
    with pytest.raises(ValueError):
        decode_command(bytes(b))


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 1.1])
def test_invalid_values(value):
    with pytest.raises(ValueError):
        encode_command(Packet(1, Action.DRIVE, DriveCommand(value, 0, 0)))


def test_lengths():
    data = encode_command(Packet(1, Action.DISARM))
    for n in range(len(data)):
        with pytest.raises(ValueError):
            decode_command(data[:n])
    with pytest.raises(ValueError):
        decode_command(data + b"0")
    with pytest.raises(ValueError):
        encode_command(Packet(1, Action.ARM, DriveCommand(1, 0, 0)))


@pytest.mark.parametrize(
    "params",
    [
        {},
        {Param.SPEED_KP: 20.5},
        {Param.SPEED_KI: -0.1},
        {Param.SPEED_KP: math.nan},
    ],
)
def test_config_range(params):
    with pytest.raises(ValueError):
        encode_config_set(1, params)


def test_safety_rearm_and_timeout():
    safety = Safety()
    assert not safety.accept(Packet(0, Action.ARM), 0)
    assert not safety.accept(Packet(1, Action.DISARM), 0.01)
    assert safety.accept(Packet(2, Action.ARM), 0.02)
    safety.tick(0.201)
    assert safety.state == State.FAULT
    assert not safety.accept(Packet(3, Action.ARM), 0.21)
    safety.accept(Packet(4, Action.DISARM), 0.22)
    assert safety.accept(Packet(5, Action.ARM), 0.23)
    # 新しい認証セッションでは、ARMEDはFAULTになりDISARM→ARMからやり直す。
    safety.new_session()
    assert safety.state == State.FAULT
    assert not safety.accept(Packet(1, Action.ARM), 0.24)
    safety.accept(Packet(2, Action.DISARM), 0.25)
    safety.accept(Packet(3, Action.ARM), 0.26)
    safety.accept(Packet(4, Action.STOP), 0.27)
    assert safety.state == State.STOP
    assert not safety.accept(Packet(5, Action.ARM), 0.28)
    safety.tick(0.29, False)
    assert safety.state == State.FAULT
