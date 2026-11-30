#include <Arduino.h>
#include <Wire.h>

#include "servo.hpp"

void setup() {
    Serial.begin(115200);

    Wire.begin(I2C_SDA, I2C_SCL);

    pwm.begin();
    pwm.setPWMFreq(SERVO_FREQ);

    delay(10);

    zeropoint();

    Serial.println("Servo test ready");
    Serial.println("OPEN 0 / CLOSE 0");
}

void loop() {
    gripcommand();
}