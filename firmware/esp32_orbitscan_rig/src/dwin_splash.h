// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Start animation for the color screen (pure C++, zero Arduino dependencies).
 *
 * A phone circles a hex nut. Points appear where it has looked, the points become clean edges, and the letters
 * of ORBITSCAN light up one by one. At the end the view tilts until the orbit is the round gauge of the status
 * page, which takes over from there.
 *
 * Everything is drawn with dots and lines, because the serial link only carries about 11 kB per second: a frame
 * is roughly 800 bytes, so about 15 frames per second. The screen itself draws faster than the link can deliver.
 */

#pragma once

#include "dwin_page.h"

namespace orbitscan {

class ScreenSplash {
 public:
  void start(uint32_t nowMs);
  void setStatus(const char* text);  // One line below the lettering, for example "Connecting to Wi-Fi"

  // Writes the next command, or returns 0 when nothing is due right now. The show goes on until `ready`.
  size_t next(uint32_t nowMs, bool ready, uint8_t* out, size_t cap);
  void stop() { m_running = false; }
  bool done() const { return !m_running; }

 private:
  static constexpr int BUFFER_BYTES = 1500;
  static constexpr int COMMANDS_MAX = 64;
  static constexpr int LETTERS = 9;
  static constexpr int OPENING_PARTS = 1 + LETTERS;

  void clearBuffer();
  void buildOpening(int part);
  void buildFrame(uint32_t nowMs, bool ready);
  void drawStage();
  void drawRing();
  void drawPing();
  void drawPhone();
  void drawCloud();
  void drawEdges();
  void drawLetter(int index, uint16_t color);
  void drawLetters();
  void drawStatus();

  uint8_t* room() { return m_buffer + m_length; }
  size_t left() const;
  void add(size_t bytes);
  void fill(uint16_t color, int x0, int y0, int x1, int y1);
  void dots(uint16_t color, int w, int h, const int16_t* xy, int count);
  void line(uint16_t color, const int16_t* xy, int count);
  void project(float x, float y, float z, int16_t* out) const;

  uint8_t m_buffer[BUFFER_BYTES];
  uint8_t m_sizes[COMMANDS_MAX];
  size_t m_length = 0;
  size_t m_sent = 0;
  int m_commands = 0;
  int m_nextCommand = 0;

  bool m_running = false;
  bool m_lastFrame = false;
  int m_opening = 0;
  int m_frame = 0;
  uint32_t m_lastMs = 0;
  float m_time = 0.0f;      // Seconds since the start
  float m_phone = 0.0f;     // Where the phone is on its orbit, radians
  float m_swept = 0.0f;     // How far the phone has gone around the nut, radians
  float m_firstSeen = 0.0f;  // The side of the nut it looked at first, radians
  float m_nut = 0.0f;       // How far the nut has turned, radians
  float m_nutSpeed = 0.0f;
  float m_slice = 0.0f;     // Height up to which the points have become edges, 0..1
  float m_hold = 0.0f;      // Seconds since the edges were complete
  float m_tilt = 0.0f;      // 0 = seen from the side, 1 = seen from the top
  float m_sin = 0.0f;
  float m_cos = 0.0f;
  float m_scale = 1.0f;
  uint8_t m_letterStep[LETTERS] = {};
  bool m_statusDirty = false;
  char m_status[33] = "";
};

}  // namespace orbitscan
