// SPDX-License-Identifier: AGPL-3.0-or-later
#include "dwin_commands.h"

namespace orbitscan {

static int mix(int a, int b, int amount) { return (a * (255 - amount) + b * amount + 127) / 255; }

uint16_t screenBlend(uint16_t a, uint16_t b, uint8_t amount) {
  const int red = mix(a >> 11, b >> 11, amount);
  const int green = mix((a >> 5) & 63, (b >> 5) & 63, amount);
  const int blue = mix(a & 31, b & 31, amount);
  return static_cast<uint16_t>((red << 11) | (green << 5) | blue);
}

uint8_t screenFontWidth(ScreenFont font) {
  static const uint8_t WIDTHS[] = {6, 8, 10, 12, 14, 16, 20, 24, 28, 32};
  return WIDTHS[font <= SCREEN_FONT_32X64 ? font : SCREEN_FONT_16X32];
}

uint8_t screenFontHeight(ScreenFont font) { return static_cast<uint8_t>(screenFontWidth(font) * 2); }

size_t screenHandshake(uint8_t* out, size_t cap) {
  ScreenCommand c(0x00, out, cap);
  return c.end();
}

size_t screenPortrait(uint8_t* out, size_t cap) {
  ScreenCommand c(0x34, out, cap);
  c.byte(0x5A);
  c.byte(0xA5);
  c.byte(1);  // 90 degrees: upright with the knob at the bottom. DACAI ignores this and is always upright.
  return c.end();
}

size_t screenUpdate(uint8_t* out, size_t cap) {
  ScreenCommand c(0x3D, out, cap);
  return c.end();
}

size_t screenBrightness(uint8_t level, uint8_t* out, size_t cap) {
  ScreenCommand c(0x30, out, cap);
  c.byte(level);
  return c.end();
}

size_t screenClear(uint16_t color, uint8_t* out, size_t cap) {
  ScreenCommand c(0x01, out, cap);
  c.word(color);
  return c.end();
}

size_t screenFillRect(uint16_t color, uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1, uint8_t* out, size_t cap) {
  ScreenCommand c(0x05, out, cap);
  c.byte(1);  // filled
  c.word(color);
  c.word(x0);
  c.word(y0);
  c.word(x1);
  c.word(y1);
  return c.end();
}

size_t screenText(ScreenFont font, uint16_t ink, uint16_t paper, uint16_t x, uint16_t y, const char* text,
                  uint8_t* out, size_t cap) {
  ScreenCommand c(0x11, out, cap);
  c.byte(static_cast<uint8_t>(font));  // Upper bits 0: fixed width, and no background behind the letters
  c.word(ink);
  c.word(paper);
  c.word(x);
  c.word(y);
  for (size_t i = 0; text != nullptr && text[i] != '\0'; i++) c.byte(static_cast<uint8_t>(text[i]));
  return c.end();
}

}  // namespace orbitscan
