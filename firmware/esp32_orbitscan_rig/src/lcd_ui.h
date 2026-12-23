// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Optional 1602A (16x2) I2C Character LCD UI (PCF8574A 0x3F / PCF8574 0x27).
 *
 * Performs zero I2C writes when no display is detected at boot, and pauses all
 * I2C writes while stepper/homing motion is active so pulse timing stays jitter-free.
 */

#pragma once

#include <Arduino.h>
#include <stdint.h>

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

bool lcdIsDetected();
uint8_t lcdAddress();
bool lcdIsOverrideActive();
bool lcdOverrideHasExpiry();
unsigned long lcdLastWriteMs();
