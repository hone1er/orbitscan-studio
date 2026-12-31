// SPDX-License-Identifier: AGPL-3.0-or-later
// As much of Arduino and FreeRTOS as the firmware needs here, with a clock that only the test moves
#pragma once
#include <math.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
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
inline unsigned long micros() { return static_cast<unsigned long>(fakeMs * 1000.0); }
inline void delay(unsigned long ms) { fakeMs += static_cast<double>(ms); }
inline void delayMicroseconds(unsigned int us) { fakeMs += us / 1000.0; }

constexpr int LOW = 0, HIGH = 1, OUTPUT = 3, INPUT_PULLUP = 5;
inline void pinMode(int, int) {}
void digitalWrite(int pin, int level);
int digitalRead(int pin);

constexpr float PI = 3.14159265f;
template <typename T> T min(T a, T b) { return a < b ? a : b; }
template <typename T> T max(T a, T b) { return a > b ? a : b; }
template <typename T> T constrain(T v, T low, T high) { return v < low ? low : (v > high ? high : v); }

inline size_t copyText(char* out, const char* text, size_t size) {  // Not every C library has strlcpy()
  snprintf(out, size, "%s", text);
  return strlen(text);
}
#undef strlcpy
#define strlcpy copyText

struct HardwareSerial {
  void begin(unsigned long) {}
  void printf(const char*, ...) {}
  void println(const char*) {}
};
extern HardwareSerial Serial;
struct EspClass {
  void restart() {}
};
extern EspClass ESP;

typedef void* SemaphoreHandle_t;
typedef int BaseType_t;
constexpr BaseType_t pdPASS = 1;
constexpr uint32_t portMAX_DELAY = 0xFFFFFFFFU;
inline SemaphoreHandle_t xSemaphoreCreateMutex() { return nullptr; }
inline void xSemaphoreTake(SemaphoreHandle_t, uint32_t) {}
inline void xSemaphoreGive(SemaphoreHandle_t) {}
inline BaseType_t xTaskCreatePinnedToCore(void (*task)(void*), const char*, uint32_t, void* with, int, void*, int) {
  task(with);
  return pdPASS;
}
inline void vTaskDelete(void*) {}
