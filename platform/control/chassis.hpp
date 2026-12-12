/**
 * @file chassis.hpp
 * @brief 運動学・RPM制限・slew・PIを結合し、4輪の電流指令を生成する。
 */
#pragma once
#include "control/omni.hpp"
#include "control/speed_controller.hpp"
#include <array>
#include <cstdint>
namespace sakura {
/**
 * @brief 速度[m/s・rad/s]、RPM上限、slew[RPM/s]、deadzoneの設定。
 */
struct Limits {
  float vx, vy, wz, max_motor_rpm, slew_rpm_s, deadzone;
};
/**
 * @brief 運動学・RPM制限・slew・PIを結合する。
 */
class Chassis {
  Omni omni_;
  Limits limits_;
  Four target_{};
  std::array<SpeedController, 4> pi_{};
  /// 強制停止専用のPI。調整値とは独立した固定値を使う。
  std::array<SpeedController, 4> brake_pi_{};

public:
  /**
   * @brief 幾何と制御上限を検証する。
   * @throws std::invalid_argument 上限・deadzoneが無効な場合。
   */
  Chassis(std::array<WheelConfig, 4> wheels, Limits limits);
  /**
   * @brief 全輪のPIゲインを変更する。積分はリセットしない。
   */
  void set_gains(float kp, float ki);
  /**
   * @brief 全輪の電流指令の上限(±)を変更する。
   */
  void set_current_limit(float limit);
  /**
   * @brief 速度・slew上限を差し替える。目標RPMはリセットする。
   * @throws std::invalid_argument 上限・deadzoneが無効な場合(元の値を保つ)。
   */
  void set_limits(Limits limits);
  /**
   * @brief 強制停止に使うPIのゲインと電流上限を設定する。
   */
  void set_brake(float kp, float ki, float current_limit);
  /**
   * @brief ブレーキを始める。通常・ブレーキ用PIの積分と目標RPMをリセットする。
   */
  void begin_brake();
  /**
   * @brief 目標0RPM(slewなし)で全輪を止める電流指令を計算する。
   * @param measured モーター軸RPM。
   * @param dt 制御間隔[s]。
   * @return motor_index順のC620電流指令。入力が無効ならゼロ。
   */
  std::array<int16_t, 4> brake(Four measured, float dt);
  /**
   * @brief 目標RPMと全PI積分をリセットする。
   */
  void reset();
  /**
   * @brief 制限後の目標RPMを取得する。
   * @return motor_index順のモーター軸RPM。
   */
  Four targets() const { return target_; }
  /**
   * @brief 走行要求から電流指令を計算する。
   * @param cmd 正規化要求（各軸±1）。
   * @param measured モーター軸RPM。
   * @param dt 制御間隔[s]。
   * @param allowed falseなら即時リセットする。
   * @return motor_index順のC620電流指令。
   */
  std::array<int16_t, 4> update(DriveCommand cmd, Four measured, float dt,
                                bool allowed);
};
} // namespace sakura
