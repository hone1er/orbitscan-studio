// SPDX-License-Identifier: AGPL-3.0-or-later
// As much of Arduino as the display code uses, with a clock that only the test moves
#pragma once
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string>
class String {
 public:
  String(const char* text = "") : m_text(text) {}
  const char* c_str() const { return m_text.c_str(); }
  size_t length() const { return m_text.length(); }
 private:
  std::string m_text;
};
extern double fakeMs;
inline unsigned long millis() { return static_cast<unsigned long>(fakeMs); }
inline void delay(unsigned long ms) { fakeMs += static_cast<double>(ms); }
inline void delayMicroseconds(unsigned int us) { fakeMs += us / 1000.0; }
template <typename T> T min(T a, T b) { return a < b ? a : b; }
template <typename T> T constrain(T v, T low, T high) { return v < low ? low : (v > high ? high : v); }
struct HardwareSerial {
  void printf(const char*, ...) {}
};
extern HardwareSerial Serial;
