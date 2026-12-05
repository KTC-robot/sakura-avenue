/**
 * @file tuning.hpp
 * @brief Piから変更できる調整値(PIゲイン・電流上限・速度・slew)と許容範囲。
 *
 * 範囲はPi側(src/sakura_avenue/tuning.py)と同じ。変更時は両方を直す。
 */
#pragma once
#include "control/chassis.hpp"
#include <cstddef>
namespace sakura {
/**
 * @brief 走行に使う調整値。並びは通信(SG/SP)の順と同じ。
 */
struct Tuning {
  float kp;             ///< 比例ゲイン[カウント/RPM]。
  float ki;             ///< 積分ゲイン[カウント/(RPM・s)]。
  float max_current;    ///< 電流指令の上限[C620生値]。
  float speed_fraction; ///< 最高回転数に対する使用割合。
  float slew_rpm_s;     ///< 加減速の上限[RPM/s]。
};
/// 調整値の個数。
constexpr size_t tuning_value_count = 5;
/**
 * @brief 起動時の既定値(vehicle_config.hppの値)。
 */
Tuning default_tuning();
/**
 * @brief 全値が有限で許容範囲内ならtrue。
 */
bool valid_tuning(const Tuning &t);
/**
 * @brief speed_fractionとslewを反映した速度上限を返す。
 */
Limits tuned_limits(const Tuning &t);
/**
 * @brief 調整値をchassisへ反映する。
 * @throws std::invalid_argument 調整値が範囲外の場合(chassisは変更しない)。
 */
void apply_tuning(const Tuning &t, Chassis &chassis);
} // namespace sakura
