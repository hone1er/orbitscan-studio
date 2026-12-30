// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Status page for the 4.3-inch color screen of a Creality Ender 3 V2 (pure C++, zero Arduino dependencies).
 *
 * The screen has its own fonts and takes short serial commands, see dwin_commands.h. DWIN made the first
 * version (T5UIC1); DACAI, SYNWIT and TJC make copies of it. The page only uses rectangles, lines and text,
 * which all four share.
 *
 * ScreenPainter compares the page we want with what the screen already shows and hands out one short command
 * at a time, so the caller never has to wait for the serial port.
 */

#pragma once

#include "dwin_commands.h"

namespace orbitscan {

// The round gauge in the upper half. The start animation ends on the same circle.
static constexpr int GAUGE_X = 136;
static constexpr int GAUGE_Y = 168;
static constexpr int GAUGE_RADIUS = 106;
static constexpr int GAUGE_DOTS = 48;

// Dark on purpose: a bright screen next to the platter would light the part being photographed
static constexpr uint16_t SCREEN_COLOR_PAGE = screenRgb(8, 12, 19);

// Color of the gauge
enum ScreenTone : uint8_t {
  SCREEN_TONE_IDLE = 0,
  SCREEN_TONE_BUSY = 1,
  SCREEN_TONE_DONE = 2,
  SCREEN_TONE_WAIT = 3,
  SCREEN_TONE_STOP = 4
};

struct ScreenPage {
  char name[19] = "";      // Header: rig name
  char line1[17] = "";     // Inside the gauge, the same two lines the 1602 LCD shows
  char line2[17] = "";
  ScreenTone tone = SCREEN_TONE_IDLE;
  int progress = -1;       // 0..1000, or -1 for none
  int signal = 0;          // Wi-Fi bars, 0..4
  char arm[6] = "";        // Degrees, or "--" before the arm is homed
  char table[6] = "";      // Degrees
  char network[24] = "";
  char address[20] = "";
  bool locked = false;     // The two lines above only say that details are hidden: a small lock goes in front
  int timeLeft = -1;       // 1000 down to 0 while details are shown for a limited time, or -1
  char hint1[22] = "";
  char hint2[22] = "";
};

// Copies printable ASCII only, cut to the size of dst, without trailing spaces
void screenCopyText(char* dst, size_t dstSize, const char* src);

// Picks the gauge color from the first status line that Studio and the firmware already send
ScreenTone screenToneFor(const char* line1);

// Reads the last "12/96" in the line as 0..1000; -1 when there is none
int screenProgressFor(const char* line1);

// Sets both status lines, and the color and progress that go with them
void screenSetStatus(ScreenPage& page, const char* line1, const char* line2);

// Writes degrees with one decimal; wrap keeps a turning platter within 0..359.9
void screenFormatDegrees(char out[6], float degrees, bool wrap);

// Wi-Fi strength in dBm as 0..4 bars
int screenSignalBars(int rssi);

// Watches the bytes the screen sends for its answer to the handshake (AA 00 'O' 'K')
class ScreenAnswerScanner {
 public:
  bool feed(uint8_t byte);  // true once, on the byte that completes the answer
 private:
  uint8_t m_matched = 0;
};

// The words inside the gauge: one or two big lines, and a small one below
struct ScreenWords {
  char text[3][17];
  ScreenFont font[3];
  int16_t x[3];
  int16_t y[3];
};
void screenArrangeWords(const ScreenPage& page, ScreenWords& words);

class ScreenPainter {
 public:
  // Forget what the screen shows and draw everything again
  void reset();

  // Writes the next command that brings the screen closer to `want`; returns 0 when it is up to date.
  // nowMs moves the light that circles the gauge while the rig is idle.
  size_t next(const ScreenPage& want, uint32_t nowMs, uint8_t* out, size_t cap);

 private:
  enum SlotId { S_NAME, S_ARM, S_TABLE, S_NETWORK, S_ADDRESS, S_HINT1, S_HINT2, S_WORD1, S_WORD2, S_WORD3, SLOTS };
  struct Slot {
    char text[24] = "";
    ScreenFont font = SCREEN_FONT_8X16;
    uint16_t ink = 0;
    int16_t x = 0;
    int16_t y = 0;
  };
  static constexpr int ANGLE_UNKNOWN = -1000;

  size_t nextFixed(uint8_t* out, size_t cap);
  size_t nextText(const ScreenPage& want, uint8_t* out, size_t cap);
  size_t nextDial(int which, const char* degrees, uint8_t* out, size_t cap);
  size_t nextSignal(const ScreenPage& want, uint8_t* out, size_t cap);
  size_t nextLock(bool locked, uint8_t* out, size_t cap);
  size_t nextTimeLeft(int timeLeft, uint8_t* out, size_t cap);
  size_t nextDot(const ScreenPage& want, uint32_t nowMs, uint8_t* out, size_t cap);
  static uint16_t paperOf(int slot);

  int m_fixedStep = 0;
  bool m_needsUpdate = false;
  Slot m_slots[SLOTS];
  int m_dialAngle[2] = {ANGLE_UNKNOWN - 1, ANGLE_UNKNOWN - 1};
  int m_dialStep[2] = {0, 0};
  int m_bars[4] = {-1, -1, -1, -1};
  int m_degreeAfter = -1;           // Slot that still needs its degree sign
  int m_lockStep = 0;               // Parts of the lock drawn so far
  int m_timeBar = 0;                // Width of the bar that shows the time left
  uint8_t m_dots[GAUGE_DOTS] = {};  // Color of every dot on the screen; 0 = not drawn yet
  int m_dotIndex = -1;              // The dot being changed right now
  int m_dotStep = 0;
  uint8_t m_dotColor = 0;
  uint8_t m_dotBefore = 0;
  int m_light = 0;                  // Dot where the circling light is
  uint32_t m_lightMs = 0;
};

}  // namespace orbitscan
