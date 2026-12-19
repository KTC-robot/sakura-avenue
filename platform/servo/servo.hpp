/**
 * @file servo.hpp
 * @brief PCA9685を使用したサーボ制御の設定と関数宣言を行う。
 */
#pragma once

#include <Adafruit_PWMServoDriver.h>
#include <Arduino.h>
#include <Preferences.h>

namespace servoconfig {
// サーボ制御用オブジェクト
extern Preferences preferences;
extern Adafruit_PWMServoDriver pwm;

// I2C通信の設定
constexpr int I2C_SDA = 4;
constexpr int I2C_SCL = 5;

// PCA9685の設定
constexpr uint8_t PCA9685_ADDRESS = 0x40;
constexpr int SERVO_FREQ = 50;
constexpr uint8_t SERVO_CHANNEL = 0;

// アームの開閉角度 [0:開く、1:閉じる]
constexpr int bottle_grip_angle[] = {90, 110};

// サイコロを回す角度X軸 [初期値:90]
constexpr int diceAngleX[] = {0, 90, 180};
// サイコロを回す角度Z軸 [初期値:90]
constexpr int diceAngleZ[] = {90, 180};
// サイコロを掴む角度 [0:開く、1:閉じる]
constexpr int dice_grip_angle[] = {90, 135};

// ゼロ点設定の対象チャンネル
constexpr uint8_t SERVO_CHANNELS[] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11};
constexpr uint8_t DICE_ROTATE_CHANNEL = 1;

constexpr int SERVO_COUNT = 12;
} // namespace servoconfig

/**
 * @brief PCA9685を初期化する。
 */
void servobegin();

/**
 * @brief 登録された全サーボを基準角度に移動させる。
 * @note SERVO_CHANNELSに登録されたチャンネルが対象。
 */
void zeropoint();

/**
 * @brief 全チャンネルのサーボ出力を停止する。
 */
void servodisableAll();

/**
 * @brief 指定したチャンネルのアームを開閉する。
 * @param channel 操作するサーボのチャンネル番号
 * @param openState 開閉状態（0：開く、1：閉じる）
 */
void bottlegrip(uint8_t channel, uint8_t openState);

/**
 * @brief 指定したチャンネルのサイコロを回転させる。
 * @param channel 操作するサーボのチャンネル番号
 * @param dicerotateAngle 目標位置の番号（0～3、1は初期位置）
 */
void dicerotate(uint8_t channel, uint8_t dicerotateAngle);

/**
 * @brief サイコロを掴むアームを開閉する。
 * @param channel 操作するサーボのチャンネル番号
 * @param openState 開閉状態（0：開く、1：閉じる）
 */
void dicegrip(uint8_t channel, uint8_t openState);