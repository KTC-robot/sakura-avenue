"""UDP v1の符号化と検証。仕様の基準はprotocol/specification.md。"""

import struct
from dataclasses import dataclass
from enum import IntEnum
from .command import DriveCommand, valid


class Action(IntEnum):
    """UDP v1の操作種別。"""

    DISARM = 0
    ARM = 1
    DRIVE = 2
    STOP = 3
    BRAKE = 4  # 強制停止。受信側はDISARMへ移り、ARMEDからなら全輪をブレーキする。


WIRE = struct.Struct("!2sBBIfff")


@dataclass(frozen=True)
class Packet:
    """連番・操作種別・走行要求を持つ通信パケット。"""

    sequence: int
    action: Action
    command: DriveCommand = DriveCommand()


def encode(packet: Packet) -> bytes:
    """パケットをbig endianの20バイトへ符号化する。

    Raises:
        ValueError: 操作・連番・要求値が仕様外の場合。
    """
    if not valid(packet.command) or not 0 <= packet.sequence <= 0xFFFFFFFF:
        raise ValueError("invalid command or sequence")
    action = Action(packet.action)
    if action != Action.DRIVE and packet.command != DriveCommand():
        raise ValueError("non-drive command must be neutral")
    return WIRE.pack(
        b"SA",
        1,
        action,
        packet.sequence,
        packet.command.vx,
        packet.command.vy,
        packet.command.wz,
    )


def decode(data: bytes) -> Packet:
    """受信bytesを検証し、Packetへ変換する。

    Raises:
        ValueError: 長さ・ヘッダー・要求値が仕様外の場合。
    """
    if len(data) != WIRE.size:
        raise ValueError("length")
    magic, version, action, seq, vx, vy, wz = WIRE.unpack(data)
    if magic != b"SA" or version != 1:
        raise ValueError("magic/version")
    packet = Packet(seq, Action(action), DriveCommand(vx, vy, wz))
    encode(packet)
    return packet


def newer(sequence: int, previous: int) -> bool:
    """uint32のwrapを考慮して連番を比較する。

    Returns:
        差分が0より大きく半周未満ならTrue。
    """
    return 0 < ((sequence - previous) & 0xFFFFFFFF) < 0x80000000


STATUS_WIRE = struct.Struct("!2sBBBBI")


class DeviceState(IntEnum):
    """受信側(ESP)の安全状態。値は仕様のstateと一致する。"""

    DISARM = 0
    ARMED = 1
    STOP = 2
    FAULT = 3


@dataclass(frozen=True)
class Status:
    """受信側から1秒ごとに届くハートビート。"""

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
    """ハートビートを10バイトへ符号化する(テスト・疑似受信側用)。"""
    return STATUS_WIRE.pack(
        b"ST", 1, DeviceState(status.state), status.flags & 0xFF, 0, status.counter
    )


def decode_status(data: bytes) -> Status:
    """受信bytesをハートビートへ変換する。

    Raises:
        ValueError: 長さ・magic・version・stateが仕様外の場合。
    """
    if len(data) != STATUS_WIRE.size:
        raise ValueError("length")
    magic, version, state, flags, reserved, counter = STATUS_WIRE.unpack(data)
    if magic != b"ST" or version != 1 or reserved != 0:
        raise ValueError("magic/version")
    return Status(DeviceState(state), flags, counter)


# 調整要求(Pi→ESP "SG")と調整応答(ESP→Pi "SP")。どちらも24バイト。
TUNING_WIRE = struct.Struct("!2sBB5f")


@dataclass(frozen=True)
class Tuning:
    """受信側の調整値。並びは通信の順と同じ。範囲はtuning.pyで検査する。"""

    kp: float
    ki: float
    max_current: float
    speed_fraction: float
    slew_rpm_s: float

    def values(self) -> tuple[float, float, float, float, float]:
        """通信の順で値を返す。"""
        return (
            self.kp,
            self.ki,
            self.max_current,
            self.speed_fraction,
            self.slew_rpm_s,
        )


class TuningResult(IntEnum):
    """調整応答の結果。"""

    APPLIED = 0
    NOT_DISARMED = 1
    OUT_OF_RANGE = 2


@dataclass(frozen=True)
class TuningReply:
    """受信側からの調整応答。tuningは応答時点で受信側が使っている値。"""

    result: TuningResult
    tuning: Tuning


def encode_tuning(tuning: Tuning) -> bytes:
    """調整要求を24バイトへ符号化する。

    Raises:
        ValueError: 値がfloat32で表せない場合。
    """
    try:
        return TUNING_WIRE.pack(b"SG", 1, 0, *tuning.values())
    except (struct.error, OverflowError) as e:
        raise ValueError("tuning value") from e


def decode_tuning(data: bytes) -> Tuning:
    """調整要求を復号する(テスト・疑似受信側用)。

    Raises:
        ValueError: 長さ・magic・version・予約が仕様外の場合。
    """
    if len(data) != TUNING_WIRE.size:
        raise ValueError("length")
    magic, version, reserved, *values = TUNING_WIRE.unpack(data)
    if magic != b"SG" or version != 1 or reserved != 0:
        raise ValueError("magic/version")
    return Tuning(*values)


def encode_tuning_reply(reply: TuningReply) -> bytes:
    """調整応答を24バイトへ符号化する(テスト・疑似受信側用)。"""
    return TUNING_WIRE.pack(
        b"SP", 1, TuningResult(reply.result), *reply.tuning.values()
    )


def decode_tuning_reply(data: bytes) -> TuningReply:
    """調整応答を復号する。

    Raises:
        ValueError: 長さ・magic・version・resultが仕様外の場合。
    """
    if len(data) != TUNING_WIRE.size:
        raise ValueError("length")
    magic, version, result, *values = TUNING_WIRE.unpack(data)
    if magic != b"SP" or version != 1:
        raise ValueError("magic/version")
    return TuningReply(TuningResult(result), Tuning(*values))


# テレメトリ(ESP→Pi "SR")。32バイト。駆動中のみ10msごとに届く。情報用。
TELEMETRY_WIRE = struct.Struct("!2sBBI12h")
TELEMETRY_BRAKING = 0x80


@dataclass(frozen=True)
class Telemetry:
    """各輪の目標RPM(slew後)・実測RPM・送信した電流指令(C620生値)。"""

    state: DeviceState
    braking: bool
    counter: int
    target: tuple[int, int, int, int]
    measured: tuple[int, int, int, int]
    current: tuple[int, int, int, int]


def encode_telemetry(t: Telemetry) -> bytes:
    """テレメトリを32バイトへ符号化する(テスト・疑似受信側用)。"""
    flags = int(DeviceState(t.state)) | (TELEMETRY_BRAKING if t.braking else 0)
    return TELEMETRY_WIRE.pack(
        b"SR", 1, flags, t.counter, *t.target, *t.measured, *t.current
    )


def decode_telemetry(data: bytes) -> Telemetry:
    """受信bytesをテレメトリへ変換する。

    Raises:
        ValueError: 長さ・magic・version・stateが仕様外の場合。
    """
    if len(data) != TELEMETRY_WIRE.size:
        raise ValueError("length")
    magic, version, flags, counter, *values = TELEMETRY_WIRE.unpack(data)
    if magic != b"SR" or version != 1 or flags & 0x7C:
        raise ValueError("magic/version")
    return Telemetry(
        DeviceState(flags & 0x03),
        bool(flags & TELEMETRY_BRAKING),
        counter,
        tuple(values[0:4]),
        tuple(values[4:8]),
        tuple(values[8:12]),
    )
