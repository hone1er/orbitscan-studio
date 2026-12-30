// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Status page for the 4.3-inch color screen of a Creality Ender 3 V2 (pure C++, zero Arduino dependencies).
 *
 * The screen has its own fonts and takes short serial commands: 0xAA, a command byte, its data, then
 * CC 33 C3 3C. DWIN made the first version (T5UIC1); DACAI, SYNWIT and TJC make copies of it. The page only
 * uses the commands and the five text sizes that all four share.
 *
 * ScreenPainter compares the page we want with what the screen already shows and hands out one short command
 * at a time, so the caller never has to wait for the serial port.
 */

#pragma once

#include <stddef.h>
#include <stdint.h>

namespace orbitscan {

static constexpr uint16_t SCREEN_W = 272;
static constexpr uint16_t SCREEN_H = 480;
static constexpr size_t SCREEN_FRAME_MAX = 48;  // Longest command we build, in bytes

enum ScreenFont : uint8_t {
  SCREEN_FONT_8X16 = 1,
  SCREEN_FONT_10X20 = 2,
  SCREEN_FONT_12X24 = 3,
  SCREEN_FONT_14X28 = 4,
  SCREEN_FONT_16X32 = 5
};

// Color of the status band
enum ScreenTone : uint8_t {
  SCREEN_TONE_IDLE = 0,
  SCREEN_TONE_BUSY = 1,
  SCREEN_TONE_DONE = 2,
  SCREEN_TONE_WAIT = 3,
  SCREEN_TONE_STOP = 4
};

struct ScreenPage {
  char name[22] = "";      // Header: rig name
  char line1[17] = "";     // Status band, the same two lines the 1602 LCD shows
  char line2[17] = "";
  ScreenTone tone = SCREEN_TONE_IDLE;
  int progress = -1;       // 0..1000, or -1 for no bar
  char arm[6] = "";        // Degrees, or "--" before the arm is homed
  char table[6] = "";      // Degrees
  char network[26] = "";
  char address[22] = "";
  char hint1[26] = "";
  char hint2[26] = "";
};

uint8_t screenFontWidth(ScreenFont font);
uint8_t screenFontHeight(ScreenFont font);

// Copies printable ASCII only, cut to the size of dst, without trailing spaces
void screenCopyText(char* dst, size_t dstSize, const char* src);

// Picks the band color from the first status line that Studio and the firmware already send
ScreenTone screenToneFor(const char* line1);

// Reads the last "12/96" in the line as 0..1000; -1 when there is none
int screenProgressFor(const char* line1);

// Sets both status lines, and the color and progress bar that go with them
void screenSetStatus(ScreenPage& page, const char* line1, const char* line2);

// Writes degrees with one decimal, right-aligned next to the unit; wrap keeps a turning platter within 0..359.9
void screenFormatDegrees(char out[6], float degrees, bool wrap);

// Commands. Each returns the number of bytes written to out, or 0 if they do not fit in cap.
size_t screenHandshake(uint8_t* out, size_t cap);
size_t screenBrightness(uint8_t level, uint8_t* out, size_t cap);
size_t screenClear(uint16_t color, uint8_t* out, size_t cap);
size_t screenFillRect(uint16_t color, uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1, uint8_t* out, size_t cap);
size_t screenText(ScreenFont font, uint16_t ink, uint16_t paper, uint16_t x, uint16_t y, const char* text,
                  uint8_t* out, size_t cap);

// Watches the bytes the screen sends for its answer to the handshake (AA 00 'O' 'K')
class ScreenAnswerScanner {
 public:
  bool feed(uint8_t byte);  // true once, on the byte that completes the answer
 private:
  uint8_t m_matched = 0;
};

class ScreenPainter {
 public:
  // Forget what the screen shows and draw everything again
  void reset();

  // Writes the next command that brings the screen closer to `want`; returns 0 when it is up to date
  size_t next(const ScreenPage& want, uint8_t* out, size_t cap);

 private:
  static constexpr int FIELD_COUNT = 9;
  static constexpr int BAR_NONE = -1;

  size_t nextFixed(uint8_t* out, size_t cap);
  void forgetBand();

  int m_fixedStep = 0;
  int m_tone = -1;
  int m_barPx = BAR_NONE;
  int m_wiped = -1;          // The field that was wiped and still needs its text
  bool m_needsUpdate = false;
  bool m_known[FIELD_COUNT] = {};
  char m_shown[FIELD_COUNT][26] = {};
};

}  // namespace orbitscan
