// SPDX-License-Identifier: AGPL-3.0-or-later
#pragma once
#include <WiFi.h>
#include <stddef.h>
#include <stdint.h>
struct HTTPClient {
  void setConnectTimeout(int) {}
  void setTimeout(int) {}
  bool begin(WiFiClient&, const char*) { return true; }
  void addHeader(const char*, const char*) {}
  int POST(uint8_t* body, size_t size);
  void end() {}
};
