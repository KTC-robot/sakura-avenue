#include <Wire.h>

#include "servo/servo.hpp"

using namespace servoconfig;

namespace servoconfig {
    Preferences preferences;
    Adafruit_PWMServoDriver pwm(PCA9685_ADDRESS);
}

void servobegin(){
    Wire.begin(I2C_SDA, I2C_SCL);

    Serial.println("I2C started");

    if (!pwm.begin()){
        Serial.println("PCA9685 init failed");
        return;
    }

    Serial.println("PCA9685 init success");

    pwm.setPWMFreq(SERVO_FREQ);
    delay(10);

    
}

static void setangle(uint8_t channel, int angle, int maxangle){
    angle = constrain(angle, 0, maxangle);

    int pulse = map(angle, 0, maxangle, 500, 2500);

    Serial.printf("CH:%d ANGLE:%d PULSE:%d\n",channel, angle, pulse);
    
    pwm.writeMicroseconds(channel, pulse);
}

void bottlegrip(uint8_t channel, uint8_t openState){
    if (openState >= 2) return;

    setangle(channel, bottle_grip_angle[openState], 180);

    Serial.print("bottle_grip ");
    Serial.print(channel);
    Serial.print(" ");
    Serial.println(bottle_grip_angle[openState]);
}

void zeropoint(){
    for (uint8_t i = 0; i < SERVO_COUNT; i++){
        setangle(SERVO_CHANNELS[i], bottle_grip_angle[0], 180);
    }

    setangle(DICE_ROTATE_CHANNEL, 90, 270);
}

void servodisableAll(){
    for (uint8_t i = 0; i < SERVO_COUNT; i++){
        setangle(SERVO_CHANNELS[i], bottle_grip_angle[0], 180);
    }

    setangle(DICE_ROTATE_CHANNEL, 90, 270);

    delay(1000);

    for (uint8_t channel = 0; channel < 16; channel++){
        pwm.setPWM(channel, 0, 4096);
    }
}

void dicerotate(uint8_t channel, uint8_t dicerotateAngle){
    if (dicerotateAngle >= 5) return;

    setangle(channel, diceAngleX[dicerotateAngle], 270);

    Serial.print("dice ");
    Serial.print(channel);
    Serial.print(" ");
    Serial.println(diceAngleX[dicerotateAngle]);
}

void dicegrip(uint8_t channel, uint8_t openState){
    if (openState >= 2) return;

    setangle(channel, dice_grip_angle[openState], 180);

    Serial.print("dice_grip ");
    Serial.print(channel);
    Serial.print(" ");
    Serial.println(dice_grip_angle[openState]);
}