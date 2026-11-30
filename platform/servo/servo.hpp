/**
 * @file servo.hpp
 * @brief PCA9685を使用したサーボ制御の設定と関数宣言を行う。
 */
#pragma once

#include <Arduino.h>
#include <Preferences.h>
#include <Adafruit_PWMServoDriver.h>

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

// グリッパーの開閉角度
constexpr int OPEN_ANGLE = 80;
constexpr int CLOSE_ANGLE = 108;

// 起動時の基準角度
constexpr int ZEROPOINT_ANGLE = 90;

// ゼロ点設定の対象チャンネル
constexpr uint8_t SERVO_CHANNELS[] = {
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11
};
constexpr int SERVO_COUNT = 12;

/**
 * @brief シリアル通信で受信した指令に応じてグリッパーを操作する。
 * @note OPENまたはCLOSEに続けてチャンネル番号を送信する。
 */
void gripcommand();

/**
 * @brief 登録された全サーボを基準角度に移動させる。
 * @note SERVO_CHANNELSに登録されたチャンネルが対象。
 */
void zeropoint();