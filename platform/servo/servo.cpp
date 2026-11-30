/**
 * @file servo.cpp
 * @brief PCA9685を使用したサーボの角度制御とグリッパー操作を行う。
 */

#include <Wire.h>

#include "servo.hpp"

Preferences preferences;
Adafruit_PWMServoDriver pwm(PCA9685_ADDRESS);

// 指定したチャンネルのサーボを指定角度に動かす
void setangle(uint8_t channel, int angle){
    int pulse = map(angle, 0, 180, 500, 2500);
    pwm.writeMicroseconds(channel, pulse);
}

// グリッパーを開く
void gripopen(uint8_t channel){
    setangle(channel, OPEN_ANGLE);
}

// グリッパーを閉じる
void gripclose(uint8_t channel){
    setangle(channel, CLOSE_ANGLE);
}

void gripcommand(){
    if (Serial.available() > 0){
        String command = Serial.readStringUntil('\n');
        command.trim();

        if (command.startsWith("OPEN")){
            int channel = command.substring(5).toInt();
            gripopen(channel);
        }else if (command.startsWith("CLOSE")){
            int channel = command.substring(6).toInt();
            gripclose(channel);
        }
    }
}

void zeropoint(){
    for (uint8_t i = 0; i < SERVO_COUNT; i++){
        setangle(SERVO_CHANNELS[i], ZEROPOINT_ANGLE);
    }
}