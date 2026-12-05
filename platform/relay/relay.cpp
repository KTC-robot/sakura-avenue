#include <Arduino.h>

#include "relay/relay.hpp"

bool relay1state = false;
bool relay2state = false;

void relaybegin(){
    pinMode(relay1, OUTPUT);
    pinMode(relay2, OUTPUT);

    digitalWrite(relay1, LOW);
    digitalWrite(relay2, LOW);

    relay1state = false;
    relay2state = false;
}

void relayset(int relay, bool on){
    if (relay == 1){
        digitalWrite(relay1, on);
        relay1state = on;
        Serial.println("GPIO8 HIGH/LOW");
    }else if (relay == 2){
        digitalWrite(relay2, on);
        relay2state = on;
        Serial.println("GPIO9 HIGH/LOW");
    }
}

bool relaystate(int relay){
    if (relay == 1){
        return relay1state;
    }else if (relay == 2){
        return relay2state;
    }
    return false;
}

void relaytoggle(int relay){
    relayset(relay, !relaystate(relay));
}

void relaydisableAll(){
    digitalWrite(relay1, LOW);
    digitalWrite(relay2, LOW);
    relay1state = false;
    relay2state = false;
}