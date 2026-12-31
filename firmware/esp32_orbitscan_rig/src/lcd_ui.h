// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Status text for the optional displays: a 1602A (16x2) I2C character LCD (PCF8574A 0x3F / PCF8574 0x27), and a
 * screen from the OrbitScan Screens library (https://github.com/hone1er/orbitscan-screens).
 *
 * Performs zero writes to a display that is not there, and pauses all writes while stepper/homing motion is
 * active so pulse timing stays jitter-free.
 */

#pragma once

#include <Arduino.h>
#include <OrbitScanScreens.h>
#include <stdint.h>

// Which screen of the library to use: "auto" finds it by itself, "off" uses none, or the id of a screen
bool lcdSetScreen(const char* choice);  // False when this version does not know it, and then nothing changes
const char* lcdScreen();
void lcdStartScreen(bool serialPinsFree);
void lcdStopScreen();                              // Lets go of its pins
const orbitscan::ScreenEntry* lcdScreenInUse();    // nullptr while no screen is found
bool lcdScreenAnswers();

void lcdInit(const char* bootTitle);
void lcdShowImmediate(const char* line1, const char* line2);
void lcdTriggerBanner(const char* line1, const char* line2, unsigned long durationMs, bool clearOverride);
void lcdSetOverride(const char* rawLine1,
                    const char* rawLine2,
                    bool backlight,
                    float ttlSec,
                    char clean1Out[17],
                    char clean2Out[17]);
void lcdService(bool apMode, bool wifiConnected, const char* ipStr, const char* wifiSsid);
void lcdServiceWhileConnecting(const char* wifiSsid);  // For the Wi-Fi wait in setup(), before loop() runs

// Privacy mode hides the Wi-Fi name, address, setup password and rig name until the user asks for them
void lcdSetPrivacy(bool on);
bool lcdPrivacy();
bool lcdHidesDetails();
void lcdToggleDetails();     // Shows them for a short time, or hides them again
void lcdPrepareForMotion();  // Hides them before a motor starts, because nothing is drawn while it moves

// The menu on the screen
bool lcdMenuAllowed();  // There is a screen to show it on, no scan is running and nothing more important is shown
bool lcdWake();         // Someone uses the knob. True when the screen was dark, so this only brings the light back

bool lcdIsDetected();       // Either display
const char* lcdTypeName();  // "lcd1602_i2c", the id of the screen, or "none"
uint8_t lcdAddress();       // I2C address of the 1602, or 0
bool lcdIsOverrideActive();
bool lcdOverrideHasExpiry();
unsigned long lcdLastWriteMs();
