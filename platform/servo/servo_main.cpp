/**
 * @file servo_main.cpp
 * @brief サーボ単体起動用
*/

#include <Arduino.h>
#include <Wire.h>

#include "servo/servo.hpp"

void setup() {
    Serial.begin(115200);

    servobegin();

    zeropoint();

    

    Serial.println("Servo test ready");
    Serial.println("\n dice command");
    Serial.println("dice 0 1 / bottle_grip 0 1 / dice_grip 0 1");
    Serial.println("操作指定 チャンネル 角度");
}
void loop() {
    if (Serial.available() > 0) {
        String command = Serial.readStringUntil('\n');
        command.trim();

        if (command.length() < 5) return;

        char mode = command.charAt(0);
        String args = command.substring(2);

        int separator = args.indexOf(' ');

        if (separator < 0) return;

        int channel = args.substring(0, separator).toInt();
        int angle = args.substring(separator + 1).toInt();

        if (channel < 0 || channel >= 16) return;

        switch (mode) {
            case 'a':
                if (angle >= 0 && angle < 2) {
                    bottlegrip(channel, angle);
                }
                break;

            case 'b':
                if (angle >= 0 && angle < 2) {
                    dicegrip(channel, angle);
                }
                break;

            case 'c':
                if (angle >= 0 && angle < 4) {
                    dicerotate(channel, angle);
                }
                break;
        }
    }
}
/*
void loop() {
    if (Serial.available() > 0){
        String command = Serial.readStringUntil('\n');
        command.trim();

        if (command.startsWith("a")){
            String args = command.substring(5);

            int separator = args.indexOf(' ');

            if (separator >= 0) {
                int channel = args.substring(0, separator).toInt();
                int angle = args.substring(separator + 1).toInt();

                if (channel >= 0 && channel < 16 &&
                    angle >= 0 && angle < 2) {
                    bottlegrip(channel, angle);
                }
            }
        }else if (command.startsWith("b")){
            String args = command.substring(5);

            int separator = args.indexOf(' ');

            if (separator >= 0) {
                int channel = args.substring(0, separator).toInt();
                int angle = args.substring(separator + 1).toInt();

                if (channel >= 0 && channel < 16 &&
                    angle >= 0 && angle < 2) {
                    dicegrip(channel, angle);
                }
            }
        }else if (command.startsWith("c")){
            String args = command.substring(5);

            int separator = args.indexOf(' ');

            if (separator >= 0) {
                int channel = args.substring(0, separator).toInt();
                int angle = args.substring(separator + 1).toInt();

                if (channel >= 0 && channel < 16 &&
                    angle >= 0 && angle < 4) {
                    dicerotate(channel, angle);
                }
            }
        }
    }
}
    */