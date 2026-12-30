// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * A pretend color screen for the host tests. It checks every command strictly and keeps a picture, so a test can
 * look at what is visible, or compare a page that changed step by step with the same page drawn from scratch.
 */

#pragma once

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <string>
#include <vector>

#include "dwin_commands.h"

class FakeScreen {
 public:
  // careful: nothing may cut through a text that is visible, and text needs an empty background
  explicit FakeScreen(bool careful) : m_careful(careful), m_drawn(PIXELS, 0xFFFFFFFFU), m_visible(m_drawn) {}

  // Returns nullptr when the command is fine, otherwise what is wrong with it
  const char* take(const uint8_t* f, size_t len) {
    static const uint8_t TAIL[] = {0xCC, 0x33, 0xC3, 0x3C};
    if (len < 6 || len > orbitscan::SCREEN_FRAME_MAX) return "bad length";
    if (f[0] != 0xAA || memcmp(f + len - 4, TAIL, 4) != 0) return "bad frame";
    const uint8_t* data = f + 2;
    const size_t size = len - 6;
    switch (f[1]) {
      case 0x01: return clear(data, size);
      case 0x02: return points(data, size);
      case 0x03: return lines(data, size);
      case 0x05: return box(data, size);
      case 0x11: return text(data, size);
      case 0x34: return size == 3 ? nullptr : "bad direction command";
      case 0x3D:
        if (size != 0) return "bad update command";
        updates++;
        m_visible = m_drawn;
        m_visibleTexts = m_texts;
        return nullptr;
      default: return "unknown command";
    }
  }

  int updates = 0;

  bool upToDate() const { return m_visible == m_drawn; }
  bool looksLike(const FakeScreen& other) const { return m_visible == other.m_visible; }
  uint32_t pixel(int x, int y) const { return m_visible[index(x, y)]; }
  bool shows(const char* words) const {
    for (const Text& t : m_visibleTexts) {
      if (t.words.find(words) != std::string::npos) return true;
    }
    return false;
  }

 private:
  struct Text {
    std::string words;
    int x0, y0, x1, y1;
  };
  static constexpr size_t PIXELS = static_cast<size_t>(orbitscan::SCREEN_W) * orbitscan::SCREEN_H;

  static int word(const uint8_t* p) { return p[0] * 256 + p[1]; }
  static size_t index(int x, int y) { return static_cast<size_t>(y) * orbitscan::SCREEN_W + static_cast<size_t>(x); }
  static bool onScreen(int x, int y) { return x >= 0 && y >= 0 && x < orbitscan::SCREEN_W && y < orbitscan::SCREEN_H; }

  const char* clear(const uint8_t* p, size_t size) {
    if (size != 2) return "bad clear command";
    m_drawn.assign(PIXELS, static_cast<uint32_t>(word(p)));
    m_texts.clear();
    return nullptr;
  }

  const char* paint(int x0, int y0, int x1, int y1, uint32_t color) {
    if (x0 > x1 || y0 > y1 || !onScreen(x0, y0) || !onScreen(x1, y1)) return "drawing off the screen";
    for (size_t i = m_texts.size(); i-- > 0;) {
      const Text& t = m_texts[i];
      if (x0 > t.x1 || x1 < t.x0 || y0 > t.y1 || y1 < t.y0) continue;
      if (x0 <= t.x0 && y0 <= t.y0 && x1 >= t.x1 && y1 >= t.y1) {
        m_texts.erase(m_texts.begin() + static_cast<std::ptrdiff_t>(i));
      } else if (m_careful) {
        return "drawing through a text";
      }
    }
    for (int y = y0; y <= y1; y++) {
      for (int x = x0; x <= x1; x++) m_drawn[index(x, y)] = color;
    }
    return nullptr;
  }

  const char* points(const uint8_t* p, size_t size) {
    if (size < 8 || size % 4 != 0 || p[2] == 0 || p[3] == 0) return "bad points command";
    for (size_t i = 4; i < size; i += 4) {
      const int x = word(p + i);
      const int y = word(p + i + 2);
      if (const char* error = paint(x, y, x + p[2] - 1, y + p[3] - 1, static_cast<uint32_t>(word(p)))) return error;
    }
    return nullptr;
  }

  const char* lines(const uint8_t* p, size_t size) {
    if (size < 10 || size % 4 != 2) return "bad line command";
    for (size_t i = 2; i + 4 < size; i += 4) {
      int x = word(p + i);
      int y = word(p + i + 2);
      const int toX = word(p + i + 4);
      const int toY = word(p + i + 6);
      if (!onScreen(x, y) || !onScreen(toX, toY)) return "line off the screen";
      const int dx = abs(toX - x), dy = -abs(toY - y);
      for (int error = dx + dy;;) {
        if (const char* wrong = paint(x, y, x, y, static_cast<uint32_t>(word(p)))) return wrong;
        if (x == toX && y == toY) break;
        const int twice = 2 * error;
        if (twice >= dy) { error += dy; x += x < toX ? 1 : -1; }
        if (twice <= dx) { error += dx; y += y < toY ? 1 : -1; }
      }
    }
    return nullptr;
  }

  const char* box(const uint8_t* p, size_t size) {
    if (size != 11 || p[0] != 1) return "bad rectangle command";
    return paint(word(p + 3), word(p + 5), word(p + 7), word(p + 9), static_cast<uint32_t>(word(p + 1)));
  }

  const char* text(const uint8_t* p, size_t size) {
    if (size < 10 || p[0] < orbitscan::SCREEN_FONT_8X16 || p[0] > orbitscan::SCREEN_FONT_32X64) return "bad text command";
    const orbitscan::ScreenFont font = static_cast<orbitscan::ScreenFont>(p[0]);
    const uint32_t ink = static_cast<uint32_t>(word(p + 1)), paper = static_cast<uint32_t>(word(p + 3));
    const int w = orbitscan::screenFontWidth(font), h = orbitscan::screenFontHeight(font);
    const std::string words(reinterpret_cast<const char*>(p + 9), size - 9);
    if (ink == paper) return "text in the color of its background";
    Text t = {words, word(p + 5), word(p + 7), 0, 0};
    t.x1 = t.x0 + w * static_cast<int>(words.size()) - 1;
    t.y1 = t.y0 + h;  // The font the screen comes with draws the tails of g, p and y one row below the box
    if (!onScreen(t.x0, t.y0) || !onScreen(t.x1, t.y1)) return "text off the screen";
    for (size_t i = 0; i < words.size(); i++) {
      const char c = words[i];
      if (c < 0x20 || c > 0x7E) return "character the screen cannot draw";
      if (c == ' ') continue;
      const bool tail = strchr("gjpqy,;()[]{}|/\\_@Q$", c) != nullptr;
      for (int y = t.y0; y < t.y0 + h + (tail ? 1 : 0); y++) {
        for (int x = t.x0 + static_cast<int>(i) * w; x < t.x0 + (static_cast<int>(i) + 1) * w; x++) {
          uint32_t& dot = m_drawn[index(x, y)];
          if (m_careful && dot != paper) return "text over something else";
          dot = (static_cast<uint32_t>(static_cast<uint8_t>(c)) << 24) | ink;  // Stands for the letter
        }
      }
    }
    m_texts.push_back(t);
    return nullptr;
  }

  bool m_careful;
  std::vector<uint32_t> m_drawn;    // What has been drawn so far
  std::vector<uint32_t> m_visible;  // What it was at the last update
  std::vector<Text> m_texts;
  std::vector<Text> m_visibleTexts;
};
