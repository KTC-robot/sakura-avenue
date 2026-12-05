/**
 * @file relay.hpp
 * @brief リレー制御の設定と関数宣言を行う。
 */

#pragma once

constexpr int relay1 = 8;
constexpr int relay2 = 9;

extern bool relay1state;
extern bool relay2state;

/**
 * @brief リレー制御を初期化する
 */
void relaybegin();

/**
 * @brief 指定したリレーの状態を取得する
 * @param relay リレー番号
 * @return リレーの状態
 */
bool relaystate(int relay);

/**
 * @brief すべてのリレーをOFFにする
 */
void relaydisableAll();

/**
 * @brief 指定したリレーのON/OFF状態を反転させる
 * @param relay リレー番号
 */
void relaytoggle(int relay);