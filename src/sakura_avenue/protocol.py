"""v2アプリメッセージの符号化と検証。仕様の基準はprotocol/specification.md。

メッセージはDTLS 1.2のレコード1つに1つ入れて運ぶ(link.py)。機密性・完全性・
送信元認証・リプレイ拒否はDTLSが担う。
"""

import math
import struct
from dataclasses import dataclass
from enum import IntEnum
from .command import DriveCommand, valid

VERSION = 2


class MessageType(IntEnum):
    """メッセージ種別(先頭1バイト)。"""

    COMMAND = 1
    STATUS = 2
    CONFIG_SET = 3
    CONFIG_ACK = 4


class Action(IntEnum):
    """操作種別。"""

    DISARM = 0
    ARM = 1
    DRIVE = 2
    STOP = 3


COMMAND = struct.Struct("!BBIBfff")
STATUS = struct.Struct("!BBIBB")
CONFIG_HEAD = struct.Struct("!BBIB")
CONFIG_ENTRY = struct.Struct("!Bf")
CONFIG_ACK = struct.Struct("!BBIB")
CONFIG_MAX_PARAMS = 8


@dataclass(frozen=True)
class Packet:
    """セッション内連番・操作種別・走行要求を持つ指令。"""

    sequence: int
    action: Action
    command: DriveCommand = DriveCommand()


def validate(packet: Packet) -> None:
    """指令が仕様に適合するか検証する。

    Raises:
        ValueError: 操作・連番・要求値が仕様外の場合。
    """
    if not valid(packet.command) or not 0 <= packet.sequence <= 0xFFFFFFFF:
        raise ValueError("invalid command or sequence")
    if Action(packet.action) != Action.DRIVE and packet.command != DriveCommand():
        raise ValueError("non-drive command must be neutral")


def encode_command(packet: Packet) -> bytes:
    """指令をCOMMAND(19バイト)へ符号化する。

    Raises:
        ValueError: 仕様外の場合。
    """
    validate(packet)
    c = packet.command
    return COMMAND.pack(
        MessageType.COMMAND,
        VERSION,
        packet.sequence,
        Action(packet.action),
        c.vx,
        c.vy,
        c.wz,
    )


def decode_command(data: bytes) -> Packet:
    """COMMANDを検証してPacketへ変換する(テスト・疑似受信側用)。

    Raises:
        ValueError: 長さ・種別・version・要求値が仕様外の場合。
    """
    if len(data) != COMMAND.size:
        raise ValueError("length")
    kind, version, seq, action, vx, vy, wz = COMMAND.unpack(data)
    if kind != MessageType.COMMAND or version != VERSION:
        raise ValueError("type/version")
    packet = Packet(seq, Action(action), DriveCommand(vx, vy, wz))
    validate(packet)
    return packet


class DeviceState(IntEnum):
    """受信側(ESP)の安全状態。値は仕様のstateと一致する。"""

    DISARM = 0
    ARMED = 1
    STOP = 2
    FAULT = 3


@dataclass(frozen=True)
class Status:
    """受信側から1秒ごとに届くハートビート。counterはセッションごとに1から。"""

    state: DeviceState
    flags: int
    counter: int

    @property
    def wifi_ok(self) -> bool:
        """Wi-Fiが接続済みか。"""
        return bool(self.flags & 1)

    @property
    def can_ok(self) -> bool:
        """CANが健全か。"""
        return bool(self.flags & 2)

    @property
    def feedback_ok(self) -> bool:
        """全C620のフィードバックが期限内か。"""
        return bool(self.flags & 4)

    @property
    def interlock_ok(self) -> bool:
        """物理インターロックが許可か。"""
        return bool(self.flags & 8)

    @property
    def motor_ok(self) -> bool:
        """モーター系が使える状態か(CAN健全かつ全C620のフィードバック有効)。"""
        return self.can_ok and self.feedback_ok


def encode_status(status: Status) -> bytes:
    """ハートビートをSTATUS(8バイト)へ符号化する(テスト・疑似受信側用)。"""
    return STATUS.pack(
        MessageType.STATUS,
        VERSION,
        status.counter,
        DeviceState(status.state),
        status.flags & 0xFF,
    )


def decode_status(data: bytes) -> Status:
    """STATUSをハートビートへ変換する。

    Raises:
        ValueError: 長さ・種別・version・stateが仕様外の場合。
    """
    if len(data) != STATUS.size:
        raise ValueError("length")
    kind, version, counter, state, flags = STATUS.unpack(data)
    if kind != MessageType.STATUS or version != VERSION:
        raise ValueError("type/version")
    return Status(DeviceState(state), flags, counter)


class Param(IntEnum):
    """変更できる設定値。追加するときは末尾に番号を足す。"""

    SPEED_KP = 1
    SPEED_KI = 2


# 許容範囲(両端を含む)。C++側(platform/protocol/protocol.hpp)と同じ。
RANGES: dict[Param, tuple[float, float]] = {
    Param.SPEED_KP: (0.0, 20.0),
    Param.SPEED_KI: (0.0, 10.0),
}
NAMES = {"kp": Param.SPEED_KP, "ki": Param.SPEED_KI}


class ConfigResult(IntEnum):
    """CONFIG_SETの結果。"""

    APPLIED = 0
    OUT_OF_RANGE = 1
    NOT_DISARMED = 2
    UNKNOWN_PARAM = 3
    MALFORMED = 4


@dataclass(frozen=True)
class ConfigAck:
    """受信側の設定変更の応答。"""

    request_id: int
    result: ConfigResult


def f32(value: float) -> float:
    """float32へ丸める。受信側はfloat32で検査する。"""
    return struct.unpack("!f", struct.pack("!f", value))[0]


def check_params(params: dict[Param, float]) -> None:
    """全項目が有限で範囲内か検査する。

    Raises:
        ValueError: 個数・項目・範囲が不正な場合。
    """
    if not 1 <= len(params) <= CONFIG_MAX_PARAMS:
        raise ValueError("1..8 params required")
    for param, value in params.items():
        low, high = RANGES[Param(param)]
        if not (math.isfinite(value) and low <= f32(value) <= high):
            raise ValueError(f"{Param(param).name}={value} out of range {low}..{high}")


def encode_config_set(request_id: int, params: dict[Param, float]) -> bytes:
    """CONFIG_SETへ符号化する。

    Raises:
        ValueError: 値が範囲外の場合。
    """
    check_params(params)
    return CONFIG_HEAD.pack(
        MessageType.CONFIG_SET, VERSION, request_id, len(params)
    ) + b"".join(CONFIG_ENTRY.pack(Param(p), v) for p, v in params.items())


def decode_config_ack(data: bytes) -> ConfigAck:
    """CONFIG_ACKを変換する。

    Raises:
        ValueError: 長さ・種別・version・結果が仕様外の場合。
    """
    if len(data) != CONFIG_ACK.size:
        raise ValueError("length")
    kind, version, request_id, result = CONFIG_ACK.unpack(data)
    if kind != MessageType.CONFIG_ACK or version != VERSION:
        raise ValueError("type/version")
    return ConfigAck(request_id, ConfigResult(result))


def encode_config_ack(ack: ConfigAck) -> bytes:
    """CONFIG_ACKへ符号化する(テスト・疑似受信側用)。"""
    return CONFIG_ACK.pack(
        MessageType.CONFIG_ACK, VERSION, ack.request_id, ConfigResult(ack.result)
    )


def decode(data: bytes) -> Status | ConfigAck | None:
    """受信側から届いたメッセージを変換する。不正・未知の種別はNone。"""
    if len(data) < 2:
        return None
    try:
        if data[0] == MessageType.STATUS:
            return decode_status(data)
        if data[0] == MessageType.CONFIG_ACK:
            return decode_config_ack(data)
    except ValueError:
        return None
    return None
