// SPDX-License-Identifier: AGPL-3.0-or-later
#include "dwin_page.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "config.h"

namespace orbitscan {

namespace {

constexpr uint16_t rgb(uint8_t r, uint8_t g, uint8_t b) {
  return static_cast<uint16_t>(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3));
}

// Dark on purpose: a bright screen next to the platter would light the part being photographed
constexpr uint16_t COLOR_PAGE = rgb(10, 14, 20);
constexpr uint16_t COLOR_HEADER = rgb(24, 34, 48);
constexpr uint16_t COLOR_LINE = rgb(48, 60, 76);
constexpr uint16_t COLOR_TEXT = rgb(240, 244, 248);
constexpr uint16_t COLOR_MUTED = rgb(144, 158, 176);

struct ToneColors {
  uint16_t band;
  uint16_t track;
  uint16_t bar;
};

constexpr ToneColors TONES[] = {
    {rgb(24, 34, 48), rgb(48, 60, 76), rgb(120, 180, 255)},    // idle
    {rgb(16, 56, 104), rgb(32, 80, 136), rgb(120, 200, 255)},  // busy
    {rgb(16, 80, 48), rgb(32, 112, 72), rgb(112, 232, 152)},   // done
    {rgb(112, 68, 0), rgb(144, 96, 24), rgb(255, 208, 96)},    // waiting for someone
    {rgb(136, 24, 24), rgb(168, 56, 56), rgb(255, 176, 176)},  // stopped
};

constexpr uint16_t MARGIN = 8;
constexpr uint16_t RIGHT_TILE = 140;
constexpr uint16_t BAND_TOP = 44;
constexpr uint16_t BAND_BOTTOM = 187;
constexpr uint16_t BAR_TOP = 150;
constexpr uint16_t BAR_BOTTOM = 167;
constexpr int BAR_LENGTH = SCREEN_W - 2 * MARGIN;

struct FieldSpec {
  uint16_t x;
  uint16_t y;
  uint8_t chars;
  ScreenFont font;
};

enum FieldId { F_NAME, F_LINE1, F_LINE2, F_ARM, F_TABLE, F_NETWORK, F_ADDRESS, F_HINT1, F_HINT2 };

constexpr FieldSpec FIELDS[] = {
    {MARGIN, 10, 21, SCREEN_FONT_12X24},      // name
    {MARGIN, 60, 16, SCREEN_FONT_16X32},      // line 1
    {MARGIN, 102, 16, SCREEN_FONT_16X32},     // line 2
    {MARGIN, 228, 5, SCREEN_FONT_16X32},      // arm
    {RIGHT_TILE, 228, 5, SCREEN_FONT_16X32},  // turntable
    {MARGIN, 314, 25, SCREEN_FONT_10X20},     // network
    {MARGIN, 366, 21, SCREEN_FONT_12X24},     // address
    {MARGIN, 412, 25, SCREEN_FONT_10X20},     // hint 1
    {MARGIN, 436, 25, SCREEN_FONT_10X20},     // hint 2
};

struct Label {
  uint16_t x;
  uint16_t y;
  ScreenFont font;
  const char* text;
};

constexpr Label LABELS[] = {
    {MARGIN, 202, SCREEN_FONT_10X20, "Arm"},
    {RIGHT_TILE, 202, SCREEN_FONT_10X20, "Turntable"},
    {MARGIN + 86, 238, SCREEN_FONT_10X20, "deg"},
    {RIGHT_TILE + 86, 238, SCREEN_FONT_10X20, "deg"},
    {MARGIN, 290, SCREEN_FONT_10X20, "Wi-Fi"},
    {MARGIN, 342, SCREEN_FONT_10X20, "Address"},
};
constexpr int LABEL_COUNT = static_cast<int>(sizeof(LABELS) / sizeof(LABELS[0]));

const char* fieldText(const ScreenPage& page, int id) {
  switch (id) {
    case F_NAME: return page.name;
    case F_LINE1: return page.line1;
    case F_LINE2: return page.line2;
    case F_ARM: return page.arm;
    case F_TABLE: return page.table;
    case F_NETWORK: return page.network;
    case F_ADDRESS: return page.address;
    case F_HINT1: return page.hint1;
    default: return page.hint2;
  }
}

// Builds 0xAA, the bytes added to it, and the four end bytes
class Frame {
 public:
  Frame(uint8_t command, uint8_t* out, size_t cap) : m_out(out), m_cap(cap) {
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

size_t screenPortrait(uint8_t* out, size_t cap) {
  Frame f(0x34, out, cap);
  f.byte(0x5A);
  f.byte(0xA5);
  f.byte(1);  // 90 degrees: upright with the knob at the bottom. DACAI ignores this and is always upright.
  return f.end();
}

size_t screenUpdate(uint8_t* out, size_t cap) {
  Frame f(0x3D, out, cap);
  return f.end();
}

bool isDigit(char c) { return c >= '0' && c <= '9'; }

}  // namespace

uint8_t screenFontWidth(ScreenFont font) {
  switch (font) {
    case SCREEN_FONT_8X16: return 8;
    case SCREEN_FONT_10X20: return 10;
    case SCREEN_FONT_12X24: return 12;
    case SCREEN_FONT_14X28: return 14;
    default: return 16;
  }
}

uint8_t screenFontHeight(ScreenFont font) { return static_cast<uint8_t>(screenFontWidth(font) * 2); }

void screenCopyText(char* dst, size_t dstSize, const char* src) {
  if (dst == nullptr || dstSize == 0) return;
  size_t len = 0;
  if (src != nullptr) {
    for (; src[len] != '\0' && len + 1 < dstSize; len++) {
      const char c = src[len];
      dst[len] = (c >= 0x20 && c <= 0x7E) ? c : ' ';
    }
  }
  while (len > 0 && dst[len - 1] == ' ') len--;
  dst[len] = '\0';
}

ScreenTone screenToneFor(const char* line1) {
  struct Rule {
    const char* word;
    ScreenTone tone;
  };
  // The first match wins, so the most urgent words come first
  static constexpr Rule RULES[] = {
      {"STOPPED", SCREEN_TONE_STOP},    {"Reconnect", SCREEN_TONE_WAIT}, {"Move Arm", SCREEN_TONE_WAIT},
      {"Wi-Fi", SCREEN_TONE_WAIT},      {"Complete", SCREEN_TONE_DONE},  {"Done", SCREEN_TONE_DONE},
      {"Verified", SCREEN_TONE_DONE},   {"Ring ", SCREEN_TONE_BUSY},     {"4LED ", SCREEN_TONE_BUSY},
      {"CleanUp", SCREEN_TONE_BUSY},    {"Homing", SCREEN_TONE_BUSY},    {"Probe", SCREEN_TONE_BUSY},
      {" Move", SCREEN_TONE_BUSY},      {"Pressed", SCREEN_TONE_BUSY},   {"Connecting", SCREEN_TONE_BUSY},
      {"OTA", SCREEN_TONE_BUSY},
  };
  for (const Rule& rule : RULES) {
    if (line1 != nullptr && strstr(line1, rule.word) != nullptr) return rule.tone;
  }
  return SCREEN_TONE_IDLE;
}

int screenProgressFor(const char* line1) {
  if (line1 == nullptr) return -1;
  int best = -1;
  for (size_t i = 1; line1[i - 1] != '\0' && line1[i] != '\0'; i++) {
    if (line1[i] != '/' || !isDigit(line1[i - 1]) || !isDigit(line1[i + 1])) continue;
    size_t start = i - 1;
    while (start > 0 && isDigit(line1[start - 1])) start--;
    long done = 0;
    for (size_t k = start; k < i; k++) done = done * 10 + (line1[k] - '0');
    long total = 0;
    for (size_t k = i + 1; isDigit(line1[k]); k++) total = total * 10 + (line1[k] - '0');
    // A cut-off "100/24" would be nonsense, so it shows no bar
    best = (total >= 1 && done <= total) ? static_cast<int>(done * 1000L / total) : -1;
  }
  return best;
}

void screenSetStatus(ScreenPage& page, const char* line1, const char* line2) {
  screenCopyText(page.line1, sizeof(page.line1), line1);
  screenCopyText(page.line2, sizeof(page.line2), line2);
  page.tone = screenToneFor(page.line1);
  page.progress = (page.tone == SCREEN_TONE_DONE) ? 1000 : screenProgressFor(page.line1);
}

void screenFormatDegrees(char out[6], float degrees, bool wrap) {
  if (!isfinite(degrees) || fabsf(degrees) > 1.0e6f) {
    screenCopyText(out, 6, "   --");
    return;
  }
  long tenths = lroundf(degrees * 10.0f);
  if (wrap) {
    tenths %= 3600L;
    if (tenths < 0) tenths += 3600L;
  }
  char number[24];
  char text[32];
  snprintf(number, sizeof(number), "%s%ld.%ld", tenths < 0 ? "-" : "", labs(tenths) / 10L, labs(tenths) % 10L);
  snprintf(text, sizeof(text), "%5s", number);
  screenCopyText(out, 6, text);
}

size_t screenHandshake(uint8_t* out, size_t cap) {
  Frame f(0x00, out, cap);
  return f.end();
}

size_t screenBrightness(uint8_t level, uint8_t* out, size_t cap) {
  Frame f(0x30, out, cap);
  f.byte(level);
  return f.end();
}

size_t screenClear(uint16_t color, uint8_t* out, size_t cap) {
  Frame f(0x01, out, cap);
  f.word(color);
  return f.end();
}

size_t screenFillRect(uint16_t color, uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1, uint8_t* out, size_t cap) {
  Frame f(0x05, out, cap);
  f.byte(1);  // filled
  f.word(color);
  f.word(x0);
  f.word(y0);
  f.word(x1);
  f.word(y1);
  return f.end();
}

size_t screenText(ScreenFont font, uint16_t ink, uint16_t paper, uint16_t x, uint16_t y, const char* text,
                  uint8_t* out, size_t cap) {
  Frame f(0x11, out, cap);
  f.byte(static_cast<uint8_t>(font));  // Upper bits 0: fixed width, and no background behind the letters
  f.word(ink);
  f.word(paper);
  f.word(x);
  f.word(y);
  for (size_t i = 0; text != nullptr && text[i] != '\0'; i++) f.byte(static_cast<uint8_t>(text[i]));
  return f.end();
}

bool ScreenAnswerScanner::feed(uint8_t value) {
  static constexpr uint8_t ANSWER[] = {0xAA, 0x00, 'O', 'K'};
  if (value == ANSWER[m_matched]) {
    m_matched++;
  } else {
    m_matched = (value == ANSWER[0]) ? 1 : 0;
  }
  if (m_matched < sizeof(ANSWER)) return false;
  m_matched = 0;
  return true;
}

void ScreenPainter::reset() { *this = ScreenPainter(); }

void ScreenPainter::forgetBand() {
  m_known[F_LINE1] = false;
  m_known[F_LINE2] = false;
  m_barPx = BAR_NONE;
  m_wiped = -1;
}

// Everything that never changes: background, header, divider lines, labels and the version
size_t ScreenPainter::nextFixed(uint8_t* out, size_t cap) {
  const int step = m_fixedStep++;
  switch (step) {
    case 0: return screenPortrait(out, cap);
    case 1: return screenClear(COLOR_PAGE, out, cap);
    case 2: return screenFillRect(COLOR_HEADER, 0, 0, SCREEN_W - 1, BAND_TOP - 1, out, cap);
    case 3: return screenFillRect(COLOR_LINE, MARGIN, 276, SCREEN_W - 1 - MARGIN, 277, out, cap);
    case 4: return screenFillRect(COLOR_LINE, MARGIN, 400, SCREEN_W - 1 - MARGIN, 401, out, cap);
    case 5:
      return screenText(SCREEN_FONT_8X16, COLOR_MUTED, COLOR_PAGE, MARGIN, 462, "OrbitScan v" ORBITSCAN_FW_VERSION,
                        out, cap);
    default: break;
  }
  const int label = step - 6;
  if (label < LABEL_COUNT) {
    const Label& l = LABELS[label];
    return screenText(l.font, COLOR_MUTED, COLOR_PAGE, l.x, l.y, l.text, out, cap);
  }
  m_fixedStep = -1;  // All drawn
  return 0;
}

size_t ScreenPainter::next(const ScreenPage& want, uint8_t* out, size_t cap) {
  if (m_fixedStep >= 0) {
    m_needsUpdate = true;
    const size_t len = nextFixed(out, cap);
    if (len > 0) return len;
  }

  const ToneColors& tone = TONES[want.tone];
  if (m_tone != want.tone) {
    m_tone = want.tone;
    forgetBand();
    m_needsUpdate = true;
    return screenFillRect(tone.band, 0, BAND_TOP, SCREEN_W - 1, BAND_BOTTOM, out, cap);
  }

  for (int id = 0; id < FIELD_COUNT; id++) {
    const char* text = fieldText(want, id);
    if (m_known[id] && strcmp(m_shown[id], text) == 0) continue;
    const FieldSpec& spec = FIELDS[id];
    const uint16_t paper = (id == F_NAME) ? COLOR_HEADER : (id == F_LINE1 || id == F_LINE2) ? tone.band : COLOR_PAGE;
    m_needsUpdate = true;
    if (m_wiped != id) {
      m_wiped = id;
      m_known[id] = false;
      const uint16_t x1 = static_cast<uint16_t>(spec.x + spec.chars * screenFontWidth(spec.font) - 1);
      const uint16_t y1 = static_cast<uint16_t>(spec.y + screenFontHeight(spec.font) - 1);
      return screenFillRect(paper, spec.x, spec.y, x1, y1, out, cap);
    }
    m_wiped = -1;
    m_known[id] = true;
    screenCopyText(m_shown[id], sizeof(m_shown[id]), text);
    if (text[0] == '\0') continue;
    const bool quiet = (id == F_NETWORK || id == F_HINT1 || id == F_HINT2);
    return screenText(spec.font, quiet ? COLOR_MUTED : COLOR_TEXT, paper, spec.x, spec.y, text, out, cap);
  }

  const int wantPx = (want.progress < 0) ? BAR_NONE : (want.progress > 1000 ? 1000 : want.progress) * BAR_LENGTH / 1000;
  if (wantPx != m_barPx) {
    m_needsUpdate = true;
    if (wantPx == BAR_NONE) {
      m_barPx = BAR_NONE;
      return screenFillRect(tone.band, MARGIN, BAR_TOP, MARGIN + BAR_LENGTH - 1, BAR_BOTTOM, out, cap);
    }
    if (m_barPx == BAR_NONE || wantPx < m_barPx) {
      m_barPx = 0;
      return screenFillRect(tone.track, MARGIN, BAR_TOP, MARGIN + BAR_LENGTH - 1, BAR_BOTTOM, out, cap);
    }
    const uint16_t from = static_cast<uint16_t>(MARGIN + m_barPx);
    m_barPx = wantPx;
    return screenFillRect(tone.bar, from, BAR_TOP, static_cast<uint16_t>(MARGIN + wantPx - 1), BAR_BOTTOM, out, cap);
  }

  if (m_needsUpdate) {
    m_needsUpdate = false;
    return screenUpdate(out, cap);
  }
  return 0;
}

}  // namespace orbitscan
