// SPDX-License-Identifier: AGPL-3.0-or-later
#pragma once
#include <Arduino.h>
#include <assert.h>
#include <string.h>
bool isMotionActive();
// A 1602 LCD behind a PCF8574A: P0 = RS, P2 = enable, P4..P7 = data, two halves per byte
struct TwoWire {
  char text[2][17] = {"                ", "                "};
  int row = 0, column = 0, half = -1, writes = 0, begun = 0;
  bool wide = true, enabled = false, plugged = true;
  uint8_t address = 0;
  void begin(int, int) { begun++; wide = true; half = -1; }
  void end() {}
  void setClock(uint32_t) {}
  void setTimeOut(uint16_t) {}
  void beginTransmission(uint8_t to) { address = to; }
  uint8_t endTransmission() { return plugged && address == 0x3F ? 0 : 2; }
  void write(uint8_t v) {
    assert(!isMotionActive());  // It would disturb the steps of the motor
    writes++;
    const bool enable = (v & 0x04) != 0;
    if (enabled && !enable) latch(v >> 4, v & 0x01);
    enabled = enable;
  }
  void latch(int bits, int isText) {
    if (wide) { wide = bits != 2; return; }  // Until the command that switches to halves
    if (half < 0) { half = bits; return; }
    const int value = half * 16 + bits;
    half = -1;
    if (isText) { if (column < 16) text[row][column++] = static_cast<char>(value); return; }
    if (value == 0x01) { memset(text[0], ' ', 16); memset(text[1], ' ', 16); }
    if (value & 0x80) { row = (value & 0x40) ? 1 : 0; column = value & 0x3F; }
  }
};
extern TwoWire Wire;
