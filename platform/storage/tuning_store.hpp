/**
 * @file tuning_store.hpp
 * @brief 調整値をESP32のNVS(Preferences)へ保存・読込する。本番ファーム専用。
 */
#pragma once
#include "control/tuning.hpp"
namespace sakura {
/**
 * @brief 保存済みの調整値を読む。
 * @return 保存があり、形式と範囲が正しければtrue。falseなら t は変更しない。
 */
bool load_tuning(Tuning &t);
/**
 * @brief 調整値を保存する。保存済みの値と同じなら書き込まない。
 * @return 保存済み(または同じ値)ならtrue。
 */
bool save_tuning(const Tuning &t);
} // namespace sakura
