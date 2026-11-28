#include "control/tuning.hpp"
#include "control/vehicle_config.hpp"
#include <cmath>
#include <stdexcept>
namespace sakura {
namespace {
using namespace sakura::vehicle;
/// 範囲はベンチの g コマンド(motor_bench/omni_bench)と同じ。
constexpr float kMaxKp = 20.0f, kMaxKi = 10.0f;
/// 電流上限の範囲。上はC620生値の参考上限。
constexpr float kMinCurrent = 100.0f, kMaxCurrentTuned = 3000.0f;
/// 速度と加減速は既定値より下げる方向だけ許す。
constexpr float kMinSpeedFraction = 0.05f, kMinSlewRpmPerS = 500.0f;

bool within(float v, float lo, float hi) {
  return std::isfinite(v) && v >= lo && v <= hi;
}
} // namespace
Tuning default_tuning() {
  return {kSpeedKp, kSpeedKi, static_cast<float>(kMaxCurrent), kSpeedFraction,
          kSlewRpmPerS};
}
bool valid_tuning(const Tuning &t) {
  return within(t.kp, 0, kMaxKp) && within(t.ki, 0, kMaxKi) &&
         within(t.max_current, kMinCurrent, kMaxCurrentTuned) &&
         within(t.speed_fraction, kMinSpeedFraction, kSpeedFraction) &&
         within(t.slew_rpm_s, kMinSlewRpmPerS, kSlewRpmPerS);
}
Limits tuned_limits(const Tuning &t) {
  const float scale = t.speed_fraction / kSpeedFraction;
  return {kLimits.vx * scale, kLimits.vy * scale,
          kLimits.wz * scale, kLimits.max_motor_rpm * scale,
          t.slew_rpm_s,       kLimits.deadzone};
}
void apply_tuning(const Tuning &t, Chassis &chassis) {
  if (!valid_tuning(t))
    throw std::invalid_argument("tuning out of range");
  chassis.set_limits(tuned_limits(t));
  chassis.set_gains(t.kp, t.ki);
  chassis.set_current_limit(t.max_current);
}
} // namespace sakura
