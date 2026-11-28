"""自動走行の指令列。各軸を短く往復させ、元の位置へ戻す。

車体の速度は vehicle_config.hpp と同じ式で、正規化1.0・speed_fraction=f のとき
並進 3.57×f [m/s]、旋回 10.1×f [rad/s]。距離は指令からの推定で、滑ると実距離とずれる。
"""

import math
from dataclasses import dataclass
from ..command import DriveCommand

MOTOR_MAX_RPM = 482.0 * 19.0  # kMotorMaxRpm
GEAR_RATIO = 19.0
WHEEL_RADIUS_M = 0.05
CENTER_TO_WHEEL_M = 0.25
AXES = ("vx", "vy", "wz")
MAX_SPEED = 0.5  # 正規化指令の上限(床での自動走行)
MAX_DISTANCE_M = 2.0
MIN_LEG_S = 0.3  # 1区間がこれより短いと応答を測れない
REST_S = 0.8  # 停止区間の長さ(slewの時間に加える)


def wheel_speed(speed: float, speed_fraction: float) -> float:
    """正規化指令speedでの車輪の周速[m/s]。"""
    rpm = MOTOR_MAX_RPM * speed_fraction * speed
    return rpm / GEAR_RATIO * 2 * math.pi * WHEEL_RADIUS_M / 60


def axis_speed(axis: str, speed: float, speed_fraction: float) -> float:
    """軸ごとの速さ。並進は車体速度[m/s]、旋回は車輪の移動速度[m/s]。

    並進は45度配置なので、車輪1本の周速は車体速度のcos45倍。
    旋回は車輪が中心まわりの円周上を周速で動く(距離は車輪の移動量とする)。
    """
    v = wheel_speed(speed, speed_fraction)
    return v / math.cos(math.pi / 4) if axis in ("vx", "vy") else v


@dataclass(frozen=True)
class Segment:
    command: DriveCommand
    duration: float


class Pattern:
    """「+ステップ→停止→−ステップ→停止」を軸ごとに並べた指令列。"""

    def __init__(
        self,
        axes: tuple[str, ...],
        speed: float,
        distance: float,
        speed_fraction: float,
        slew_rpm_s: float,
    ):
        """distanceは片道の推定距離[m](旋回は車輪の移動量)。

        Raises:
            ValueError: 軸・速度・距離が範囲外、または区間が短すぎる場合。
        """
        if not axes or any(a not in AXES for a in axes):
            raise ValueError(f"axes must be from {AXES}")
        if not 0 < speed <= MAX_SPEED:
            raise ValueError(f"speed must be 0 < speed <= {MAX_SPEED}")
        if not 0 < distance <= MAX_DISTANCE_M:
            raise ValueError(f"distance must be 0 < distance <= {MAX_DISTANCE_M}")
        ramp = MOTOR_MAX_RPM * speed_fraction * speed / slew_rpm_s
        self.segments: list[Segment] = []
        self.leg_s = {}
        for axis in axes:
            # slewの立ち上がりと立ち下がりの面積は打ち消し合うので、
            # 指令を出す時間 × 速度 が移動距離になる。
            leg = distance / axis_speed(axis, speed, speed_fraction)
            if leg < MIN_LEG_S:
                raise ValueError(
                    f"{axis}: 1区間が{leg:.2f}秒と短すぎます"
                    "(距離を延ばすか速度を下げてください)"
                )
            self.leg_s[axis] = leg
            rest = REST_S + ramp
            for sign in (1, -1):
                self.segments.append(Segment(_command(axis, sign * speed), leg))
                self.segments.append(Segment(DriveCommand(), rest))
        self.duration = sum(s.duration for s in self.segments)

    def command_at(self, t: float) -> DriveCommand | None:
        """開始からt秒の指令。終わったらNone。"""
        if t < 0:
            return DriveCommand()
        for segment in self.segments:
            if t < segment.duration:
                return segment.command
            t -= segment.duration
        return None


def _command(axis: str, value: float) -> DriveCommand:
    return DriveCommand(**{axis: value})
