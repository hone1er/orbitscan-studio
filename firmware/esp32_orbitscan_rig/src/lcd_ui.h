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

#include "rig_home.h"

// Which screen of the library to use: "auto" finds it by itself, "off" uses none, or the id of a screen
bool lcdSetScreen(const char* choice);  // False when this version does not know it, and then nothing changes
const char* lcdScreen();
void lcdStartScreen(bool serialPinsFree);
void lcdStopScreen();                              // Lets go of its pins
const orbitscan::ScreenEntry* lcdScreenInUse();    // nullptr while no screen is found
bool lcdScreenAnswers();
bool lcdShowsPage();  // It shows what can be chosen, and not its start animation any more
void lcdSkipIntro();  // The user does not want to wait for the end of that
int lcdCodeRoom();    // The largest QR code that a phone can read on it, in dots on each side, or 0

void lcdInit(const char* bootTitle);
void lcdShowImmediate(const char* line1, const char* line2);  // Before the rig is busy and nobody can use the knob
void lcdPrepareForMotion(const char* line1, const char* line2);  // Nothing is drawn while a motor moves
void lcdTriggerBanner(const char* line1, const char* line2, unsigned long durationMs, bool clearOverride);
void lcdSetOverride(const char* rawLine1,
                    const char* rawLine2,
                    bool backlight,
                    float ttlSec,
                    char clean1Out[17],
                    char clean2Out[17]);
void lcdService(bool apMode, bool wifiConnected, const char* ipStr, const char* wifiSsid);
void lcdServiceWhileConnecting();  // For the Wi-Fi wait in setup(), before loop() runs

// Privacy mode hides the Wi-Fi name, address and rig name until the user asks for them
void lcdSetPrivacy(bool on);
bool lcdPrivacy();
bool lcdHidesDetails();
void lcdToggleDetails();  // Shows them for a short time, or hides them again

// For the knob
orbitscan::HomeSituation lcdSituation();  // What the rig is doing, as far as the user can see it
const char* lcdNextRing();                // "Ring 2" while a scan waits for someone to move the arm, otherwise ""
bool lcdWake();  // Someone uses the knob. True when the screen was dark, so this only brings the light back

bool lcdIsDetected();       // Either display
const char* lcdTypeName();  // "lcd1602_i2c", the id of the screen, or "none"
uint8_t lcdAddress();       // I2C address of the 1602, or 0
bool lcdOverrideHasExpiry();
