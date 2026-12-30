// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Commands of the DWIN T5UIC1 color screen and its copies (pure C++, zero Arduino dependencies).
 *
 * Every command is 0xAA, a command byte, its data, then CC 33 C3 3C. Colors are RGB565, positions are pixels
 * from the top left corner of the upright 272x480 screen. Each function returns the number of bytes written to
 * `out`, or 0 if they do not fit in `cap`.
 */

#pragma once

#include <stddef.h>
#include <stdint.h>

namespace orbitscan {

static constexpr uint16_t SCREEN_W = 272;
static constexpr uint16_t SCREEN_H = 480;
static constexpr size_t SCREEN_FRAME_MAX = 120;  // Longest command we build; fits in the 128-byte serial buffer

enum ScreenFont : uint8_t {
  SCREEN_FONT_8X16 = 1,
  SCREEN_FONT_10X20 = 2,
  SCREEN_FONT_12X24 = 3,
  SCREEN_FONT_14X28 = 4,
  SCREEN_FONT_16X32 = 5,
  SCREEN_FONT_20X40 = 6,
  SCREEN_FONT_24X48 = 7,
  SCREEN_FONT_28X56 = 8,
  SCREEN_FONT_32X64 = 9
};

constexpr uint16_t screenRgb(uint8_t r, uint8_t g, uint8_t b) {
  return static_cast<uint16_t>(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3));
}

// Mixes two colors; amount 0 gives a, 255 gives b
uint16_t screenBlend(uint16_t a, uint16_t b, uint8_t amount);

// Builds one command: 0xAA, the bytes added to it, and the four end bytes
class ScreenCommand {
 public:
  ScreenCommand(uint8_t command, uint8_t* out, size_t cap) : m_out(out), m_cap(cap) {
    byte(0xAA);
    byte(command);
  }
  void byte(uint8_t value) {
    if (m_len < m_cap) m_out[m_len] = value;
    m_len++;
  }
  void word(uint16_t value) {
    byte(static_cast<uint8_t>(value >> 8));
    byte(static_cast<uint8_t>(value & 0xFF));
  }
  size_t end() {
    byte(0xCC);
    byte(0x33);
    byte(0xC3);
    byte(0x3C);
    return m_len <= m_cap ? m_len : 0;
  }

 private:
  uint8_t* m_out;
  size_t m_cap;
  size_t m_len = 0;
};

uint8_t screenFontWidth(ScreenFont font);
uint8_t screenFontHeight(ScreenFont font);

size_t screenHandshake(uint8_t* out, size_t cap);
size_t screenPortrait(uint8_t* out, size_t cap);
size_t screenUpdate(uint8_t* out, size_t cap);
size_t screenBrightness(uint8_t level, uint8_t* out, size_t cap);
size_t screenClear(uint16_t color, uint8_t* out, size_t cap);
size_t screenFillRect(uint16_t color, uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1, uint8_t* out, size_t cap);
size_t screenText(ScreenFont font, uint16_t ink, uint16_t paper, uint16_t x, uint16_t y, const char* text,
                  uint8_t* out, size_t cap);

}  // namespace orbitscan
