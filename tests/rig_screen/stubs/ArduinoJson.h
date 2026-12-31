// SPDX-License-Identifier: AGPL-3.0-or-later
// As much of ArduinoJson as the start button uses: a text or a number for each name
#pragma once
#include <Arduino.h>
struct JsonDocument {
  struct Value {
    std::string& all;
    std::string name;
    void operator=(const char* text) { all += (all.empty() ? "" : ", ") + name + ": " + text; }
    void operator=(const String& text) { *this = text.c_str(); }
    template <typename Number> void operator=(Number number) { *this = std::to_string(number).c_str(); }
  };
  std::string all;
  Value operator[](const char* name) { return {all, name}; }
};
inline void serializeJson(const JsonDocument& doc, String& out) { out = String(doc.all.c_str()); }
