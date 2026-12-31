// SPDX-License-Identifier: AGPL-3.0-or-later
// The QR code generator of the ESP32. The size is the real one, and the dots are only good for comparing.
#pragma once
#include <stdint.h>
#include <string.h>

#include <driver/pcnt.h>  // esp_err_t

typedef const char* esp_qrcode_handle_t;
constexpr int ESP_QRCODE_ECC_LOW = 0;
struct esp_qrcode_config_t {
  void (*display_func)(esp_qrcode_handle_t code);
  int max_qrcode_version;
  int qrcode_ecc_level;
};

inline int esp_qrcode_get_size(esp_qrcode_handle_t text) {
  static constexpr size_t LETTERS[] = {17, 32, 53, 78, 106, 134, 154, 192, 230, 271};  // Versions 1 to 10 at this level
  for (int i = 0; i < 10; i++) {
    if (strlen(text) <= LETTERS[i]) return 21 + 4 * i;
  }
  return 0;
}
inline bool esp_qrcode_get_module(esp_qrcode_handle_t text, int x, int y) {
  const int at = (y * esp_qrcode_get_size(text) + x) % static_cast<int>(8 * strlen(text));
  return (text[at / 8] >> (at % 8) & 1) != 0;
}
inline esp_err_t esp_qrcode_generate(const esp_qrcode_config_t* config, const char* text) {
  const int size = esp_qrcode_get_size(text);
  if (size == 0 || size > 17 + 4 * config->max_qrcode_version) return -1;
  config->display_func(text);
  return ESP_OK;
}
