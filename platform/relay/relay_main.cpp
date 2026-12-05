/**
 * @file relay_main.cpp
 * @brief リレー単体起動用
 */

#include <Arduino.h>

#include "relay/relay.hpp"

void setup() {
    Serial.begin(115200);

    relaybegin();

    Serial.println("relay test ready");
}

void loop(){
    if (Serial.available() > 0){
        relaytoggle(1);
        relaystate(1);
        relaytoggle(2);
        relaystate(2);
    }
}