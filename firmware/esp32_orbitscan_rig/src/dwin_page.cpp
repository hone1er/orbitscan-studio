// SPDX-License-Identifier: AGPL-3.0-or-later
#include "dwin_page.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace orbitscan {

namespace {

constexpr float PI_F = 3.14159265f;

constexpr uint16_t COLOR_CARD = screenRgb(18, 27, 42);
constexpr uint16_t COLOR_TEXT = screenRgb(241, 245, 249);
constexpr uint16_t COLOR_MUTED = screenRgb(138, 156, 182);
constexpr uint16_t COLOR_LABEL = screenRgb(104, 122, 150);
constexpr uint16_t COLOR_CYAN = screenRgb(34, 211, 238);
constexpr uint16_t COLOR_BLUE = screenRgb(59, 130, 246);
constexpr uint16_t COLOR_DEEP = screenRgb(30, 64, 140);
constexpr uint16_t COLOR_DIM = screenRgb(44, 60, 86);
constexpr uint16_t COLOR_GREEN = screenRgb(52, 211, 153);
constexpr uint16_t COLOR_AMBER = screenRgb(251, 191, 36);
constexpr uint16_t COLOR_RED = screenRgb(248, 80, 80);

// Colors a gauge dot can have. The plain dot is small, the others are bigger and round.
enum DotColor : uint8_t { D_NONE, D_PLAIN, D_DEEP, D_BLUE, D_CYAN, D_WHITE, D_GREEN, D_AMBER, D_RED };
constexpr uint16_t DOT_COLORS[] = {SCREEN_COLOR_PAGE, COLOR_DIM,   COLOR_DEEP,  COLOR_BLUE, COLOR_CYAN,
                                   COLOR_TEXT,        COLOR_GREEN, COLOR_AMBER, COLOR_RED};

constexpr uint32_t LIGHT_STEP_MS = 85;

// Letters with a tail (g, p, y) reach this far below their box in the font the screen comes with
constexpr int TAIL_ROWS = 1;

constexpr uint16_t CARD_LEFT = 10;
constexpr uint16_t CARD_RIGHT = SCREEN_W - 1 - CARD_LEFT;
constexpr uint16_t TILE_TOP = 288;
constexpr uint16_t TILE_BOTTOM = 347;
constexpr uint16_t TILE_WIDTH = 122;
constexpr uint16_t TILE2_LEFT = CARD_RIGHT - TILE_WIDTH + 1;
constexpr uint16_t NET_TOP = 356;
constexpr uint16_t NET_BOTTOM = 413;
constexpr uint16_t HINT_TOP = 424;

struct Box {
  uint16_t x0;
  uint16_t y0;
  uint16_t x1;
  uint16_t y1;
};

constexpr Box CARDS[] = {
    {CARD_LEFT, TILE_TOP, CARD_LEFT + TILE_WIDTH - 1, TILE_BOTTOM},
    {TILE2_LEFT, TILE_TOP, CARD_RIGHT, TILE_BOTTOM},
    {CARD_LEFT, NET_TOP, CARD_RIGHT, NET_BOTTOM},
};
constexpr int CARD_COUNT = 3;

struct Label {
  uint16_t x;
  uint16_t y;
  const char* text;
};
constexpr Label LABELS[] = {{CARD_LEFT + 10, TILE_TOP + 6, "ARM"}, {TILE2_LEFT + 10, TILE_TOP + 6, "TABLE"}};
constexpr int LABEL_COUNT = 2;

// The lock in front of the network lines, and the bar below them
constexpr int LOCK_X = CARD_LEFT + 13;
constexpr int LOCK_Y = NET_TOP + 17;
constexpr int LOCK_PARTS = 5;
constexpr int BAR_LEFT = CARD_LEFT + 10;
constexpr int BAR_WIDTH = CARD_RIGHT - CARD_LEFT - 19;
constexpr int BAR_TOP = NET_BOTTOM - 4;

// Middle of the little arm and turntable drawings
constexpr int DIAL_X[2] = {CARD_LEFT + TILE_WIDTH - 32, TILE2_LEFT + TILE_WIDTH - 18};
constexpr int DIAL_Y[2] = {TILE_TOP + 41, TILE_TOP + 30};

bool isDigit(char c) { return c >= '0' && c <= '9'; }

int textWidth(const char* text, ScreenFont font) { return static_cast<int>(strlen(text)) * screenFontWidth(font); }

// Middle of a gauge dot; dot 0 is at the top and they go around clockwise
void dotAt(int index, int* x, int* y) {
  const float a = 2.0f * PI_F * index / GAUGE_DOTS;
  *x = GAUGE_X + static_cast<int>(lroundf(GAUGE_RADIUS * sinf(a)));
  *y = GAUGE_Y - static_cast<int>(lroundf(GAUGE_RADIUS * cosf(a)));
}

// The largest font in which the text is not wider than the room
ScreenFont fontFor(size_t length, int room) {
  static const ScreenFont SIZES[] = {SCREEN_FONT_32X64, SCREEN_FONT_24X48, SCREEN_FONT_20X40, SCREEN_FONT_16X32,
                                     SCREEN_FONT_14X28, SCREEN_FONT_12X24, SCREEN_FONT_10X20};
  for (ScreenFont font : SIZES) {
    if (static_cast<int>(length) * screenFontWidth(font) <= room) return font;
  }
  return SCREEN_FONT_10X20;
}

// Copies as much of the text as fits next to each other in the room
void copyWhatFits(char* dst, size_t dstSize, const char* text, int room, ScreenFont font) {
  const size_t most = static_cast<size_t>(room / screenFontWidth(font)) + 1;
  screenCopyText(dst, most < dstSize ? most : dstSize, text);
}

size_t fillBox(uint16_t color, int x0, int y0, int x1, int y1, uint8_t* out, size_t cap) {
  return screenFillRect(color, static_cast<uint16_t>(x0), static_cast<uint16_t>(y0), static_cast<uint16_t>(x1),
                        static_cast<uint16_t>(y1), out, cap);
}

size_t drawLine(uint16_t color, const int* xy, int points, uint8_t* out, size_t cap) {
  ScreenCommand c(0x03, out, cap);
  c.word(color);
  for (int i = 0; i < 2 * points; i++) c.word(static_cast<uint16_t>(xy[i]));
  return c.end();
}

}  // namespace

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
    screenCopyText(out, 6, "--");
    return;
  }
  long tenths = lroundf(degrees * 10.0f);
  if (wrap) {
    tenths %= 3600L;
    if (tenths < 0) tenths += 3600L;
  }
  char number[24];
  snprintf(number, sizeof(number), "%s%ld.%ld", tenths < 0 ? "-" : "", labs(tenths) / 10L, labs(tenths) % 10L);
  screenCopyText(out, 6, number);
}

int screenSignalBars(int rssi) {
  if (rssi >= 0) return 0;  // Not connected
  if (rssi >= -55) return 4;
  if (rssi >= -65) return 3;
  if (rssi >= -75) return 2;
  return 1;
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

// While photos are taken the percentage is the big line. Otherwise the first status line is, in the largest
// letters that fit, on two lines if that makes them bigger.
void screenArrangeWords(const ScreenPage& page, ScreenWords& words) {
  char first[17];
  size_t from = 0;
  while (page.line1[from] == '*' || page.line1[from] == ' ') from++;  // "*** STOPPED! ***" needs no stars here
  screenCopyText(first, sizeof(first), page.line1 + from);
  size_t length = strlen(first);
  while (length > 0 && (first[length - 1] == '*' || first[length - 1] == ' ')) first[--length] = '\0';

  for (int i = 0; i < 3; i++) {
    words.text[i][0] = '\0';
    words.font[i] = SCREEN_FONT_10X20;
  }
  constexpr int ROOM_ONE = 178;  // Free width across the middle of the gauge
  constexpr int ROOM_TWO = 164;

  if (page.progress >= 0 && page.tone == SCREEN_TONE_BUSY) {
    snprintf(words.text[0], sizeof(words.text[0]), "%d%%", (page.progress > 1000 ? 1000 : page.progress) / 10);
    words.font[0] = SCREEN_FONT_32X64;
    screenCopyText(words.text[2], sizeof(words.text[2]), first);
  } else {
    words.font[0] = fontFor(length, ROOM_ONE);
    screenCopyText(words.text[0], sizeof(words.text[0]), first);
    size_t split = 0;
    size_t longest = length;
    for (size_t i = 1; i + 1 < length; i++) {
      if (first[i] != ' ') continue;
      const size_t part = i > length - i - 1 ? i : length - i - 1;
      if (part < longest) {
        longest = part;
        split = i;
      }
    }
    const ScreenFont smaller = fontFor(longest, ROOM_TWO);
    if (split > 0 && smaller > words.font[0] && words.font[0] < SCREEN_FONT_16X32) {
      words.font[0] = words.font[1] = smaller < SCREEN_FONT_20X40 ? smaller : SCREEN_FONT_20X40;
      first[split] = '\0';
      screenCopyText(words.text[0], sizeof(words.text[0]), first);
      screenCopyText(words.text[1], sizeof(words.text[1]), first + split + 1);
    }
    screenCopyText(words.text[2], sizeof(words.text[2]), page.line2);
  }

  static const int GAP_ABOVE[3] = {0, 2 * TAIL_ROWS, 8};
  int height = 0;
  for (int i = 0; i < 3; i++) {
    if (words.text[i][0] == '\0') continue;
    height += screenFontHeight(words.font[i]) + (height > 0 ? GAP_ABOVE[i] : 0);
  }
  const int top = GAUGE_Y - height / 2;
  int y = top;
  for (int i = 0; i < 3; i++) {
    const bool empty = words.text[i][0] == '\0';
    if (!empty && y > top) y += GAP_ABOVE[i];
    words.x[i] = static_cast<int16_t>(GAUGE_X - textWidth(words.text[i], words.font[i]) / 2);
    words.y[i] = static_cast<int16_t>(y);
    if (!empty) y += screenFontHeight(words.font[i]);
  }
}

void ScreenPainter::reset() { *this = ScreenPainter(); }

uint16_t ScreenPainter::paperOf(int slot) {
  return (slot == S_ARM || slot == S_TABLE || slot == S_NETWORK || slot == S_ADDRESS) ? COLOR_CARD
                                                                                      : SCREEN_COLOR_PAGE;
}

// Everything that never changes: background, cards, labels and the knob
size_t ScreenPainter::nextFixed(uint8_t* out, size_t cap) {
  int step = m_fixedStep++;
  if (step == 0) return screenPortrait(out, cap);
  if (step == 1) return screenClear(SCREEN_COLOR_PAGE, out, cap);
  step -= 2;
  if (step < 3 * CARD_COUNT) {  // Three boxes on top of each other make a card with round corners
    const Box& b = CARDS[step / 3];
    const int in = (step % 3 == 0) ? 4 : (step % 3 == 1 ? 1 : 0);
    const int cut = (step % 3 == 0) ? 0 : (step % 3 == 1 ? 1 : 4);
    return fillBox(COLOR_CARD, b.x0 + in, b.y0 + cut, b.x1 - in, b.y1 - cut, out, cap);
  }
  step -= 3 * CARD_COUNT;
  if (step < LABEL_COUNT) {
    return screenText(SCREEN_FONT_8X16, COLOR_LABEL, COLOR_CARD, LABELS[step].x, LABELS[step].y, LABELS[step].text, out,
                      cap);
  }
  step -= LABEL_COUNT;
  constexpr int KNOB_X = CARD_LEFT + 13;
  constexpr int KNOB_Y = HINT_TOP + 22;
  switch (step) {
    case 0: return fillBox(COLOR_DEEP, KNOB_X - 7, KNOB_Y - 11, KNOB_X + 7, KNOB_Y + 11, out, cap);
    case 1: return fillBox(COLOR_DEEP, KNOB_X - 11, KNOB_Y - 7, KNOB_X + 11, KNOB_Y + 7, out, cap);
    case 2: return fillBox(COLOR_DEEP, KNOB_X - 9, KNOB_Y - 9, KNOB_X + 9, KNOB_Y + 9, out, cap);
    case 3: return fillBox(COLOR_CYAN, KNOB_X - 1, KNOB_Y - 8, KNOB_X + 1, KNOB_Y - 2, out, cap);
    default: break;
  }
  m_fixedStep = -1;  // All drawn
  return 0;
}

// Wipes every text that changes first, and only then writes, because a new line may reach into an old one
size_t ScreenPainter::nextText(const ScreenPage& want, uint8_t* out, size_t cap) {
  ScreenWords words;
  screenArrangeWords(want, words);
  const uint16_t wordInk = want.tone == SCREEN_TONE_STOP   ? COLOR_RED
                           : want.tone == SCREEN_TONE_WAIT ? COLOR_AMBER
                           : want.tone == SCREEN_TONE_DONE ? COLOR_GREEN
                                                           : COLOR_TEXT;
  struct Wanted {
    const char* text;
    ScreenFont font;
    uint16_t ink;
    int x;
    int y;
  };
  const int hint2Y = want.hint1[0] == '\0' ? HINT_TOP + 12 : HINT_TOP + 24;
  // With the details hidden, the first of the two network lines is the big one, and a lock goes in front
  const int netX = CARD_LEFT + (want.locked ? 42 : 10);
  const ScreenFont netFont = want.locked ? SCREEN_FONT_12X24 : SCREEN_FONT_10X20;
  const ScreenFont addressFont = want.locked ? SCREEN_FONT_10X20 : SCREEN_FONT_12X24;
  char network[sizeof(want.network)];
  char address[sizeof(want.address)];
  copyWhatFits(network, sizeof(network), want.network, CARD_RIGHT - netX, netFont);
  copyWhatFits(address, sizeof(address), want.address, CARD_RIGHT - netX, addressFont);
  const Wanted list[SLOTS] = {
      {want.name, SCREEN_FONT_12X24, COLOR_TEXT, CARD_LEFT + 2, 10},
      {want.arm, SCREEN_FONT_14X28, COLOR_TEXT, CARD_LEFT + 10, TILE_TOP + 25},
      {want.table, SCREEN_FONT_14X28, COLOR_TEXT, TILE2_LEFT + 10, TILE_TOP + 25},
      {network, netFont, want.locked ? COLOR_TEXT : COLOR_MUTED, netX, NET_TOP + 5},
      {address, addressFont, want.locked ? COLOR_MUTED : COLOR_TEXT, netX, NET_TOP + (want.locked ? 32 : 28)},
      {want.hint1, SCREEN_FONT_10X20, COLOR_MUTED, CARD_LEFT + 36, HINT_TOP},
      {want.hint2, SCREEN_FONT_10X20, COLOR_MUTED, CARD_LEFT + 36, hint2Y},
      {words.text[0], words.font[0], wordInk, words.x[0], words.y[0]},
      {words.text[1], words.font[1], wordInk, words.x[1], words.y[1]},
      {words.text[2], words.font[2], COLOR_MUTED, words.x[2], words.y[2]},
  };
  if (m_degreeAfter >= 0) {  // A small square ring as the degree sign, which not every font has
    const Slot& s = m_slots[m_degreeAfter];
    m_degreeAfter = -1;
    const int x = s.x + textWidth(s.text, s.font) + 1;
    const int xy[10] = {x, s.y + 4, x + 4, s.y + 4, x + 4, s.y + 8, x, s.y + 8, x, s.y + 4};
    return drawLine(COLOR_MUTED, xy, 5, out, cap);
  }
  bool changed[SLOTS];
  for (int i = 0; i < SLOTS; i++) {
    const Slot& s = m_slots[i];
    const Wanted& w = list[i];
    const bool sameText = strcmp(s.text, w.text) == 0;
    changed[i] = !(sameText && (w.text[0] == '\0' || (s.font == w.font && s.ink == w.ink && s.x == w.x && s.y == w.y)));
  }
  for (int i = 0; i < SLOTS; i++) {
    Slot& s = m_slots[i];
    if (!changed[i] || s.text[0] == '\0') continue;
    const int degree = (i == S_ARM || i == S_TABLE) ? 6 : 0;
    const int x1 = s.x + textWidth(s.text, s.font) - 1 + degree;
    const int y1 = s.y + screenFontHeight(s.font) - 1 + TAIL_ROWS;
    s.text[0] = '\0';
    return fillBox(paperOf(i), s.x, s.y, x1, y1, out, cap);
  }
  if (!want.locked && m_lockStep > 0) {
    m_lockStep = 0;
    return fillBox(COLOR_CARD, LOCK_X, LOCK_Y, LOCK_X + 17, LOCK_Y + 23, out, cap);
  }
  for (int i = 0; i < SLOTS; i++) {
    if (!changed[i]) continue;
    Slot& s = m_slots[i];
    const Wanted& w = list[i];
    screenCopyText(s.text, sizeof(s.text), w.text);
    s.font = w.font;
    s.ink = w.ink;
    s.x = static_cast<int16_t>(w.x);
    s.y = static_cast<int16_t>(w.y);
    if ((i == S_ARM || i == S_TABLE) && isDigit(s.text[strlen(s.text) - 1])) m_degreeAfter = i;
    return screenText(s.font, s.ink, paperOf(i), static_cast<uint16_t>(s.x), static_cast<uint16_t>(s.y), s.text, out,
                      cap);
  }
  return 0;
}

// Little drawings of the arm (0) and the turntable (1) that move with the numbers
size_t ScreenPainter::nextDial(int which, const char* degrees, uint8_t* out, size_t cap) {
  const bool known = isDigit(degrees[0]) || (degrees[0] == '-' && isDigit(degrees[1]));
  const int angle = known ? static_cast<int>(lroundf(static_cast<float>(atof(degrees)))) : ANGLE_UNKNOWN;
  if (m_dialAngle[which] == angle && m_dialStep[which] == 0) return 0;
  if (m_dialAngle[which] != angle) {
    m_dialAngle[which] = angle;
    m_dialStep[which] = 0;
  }
  const int cx = DIAL_X[which];
  const int cy = DIAL_Y[which];
  const int step = m_dialStep[which]++;
  constexpr int REACH = 23;
  if (which == 0) {
    if (step == 0) return fillBox(COLOR_CARD, cx - 2, cy - REACH - 2, cx + REACH + 2, cy + 2, out, cap);
    if (step == 1) {  // A quarter circle from flat to straight up
      int xy[2 * 8];
      for (int i = 0; i < 8; i++) {
        const float a = PI_F / 2.0f * i / 7.0f;
        xy[2 * i] = cx + static_cast<int>(lroundf(REACH * cosf(a)));
        xy[2 * i + 1] = cy - static_cast<int>(lroundf(REACH * sinf(a)));
      }
      return drawLine(COLOR_DIM, xy, 8, out, cap);
    }
    const float a = (angle < 0 ? 0 : (angle > 90 ? 90 : angle)) * PI_F / 180.0f;
    const int x = cx + static_cast<int>(lroundf(REACH * cosf(a)));
    const int y = cy - static_cast<int>(lroundf(REACH * sinf(a)));
    if (step == 2 && known) {
      const int xy[4] = {cx, cy, x, y};
      return drawLine(COLOR_CYAN, xy, 2, out, cap);
    }
    if (step == 3 && known) {
      m_dialStep[which] = 0;
      return fillBox(COLOR_TEXT, x - 2, y - 2, x + 2, y + 2, out, cap);
    }
    m_dialStep[which] = 0;
    return 0;
  }
  constexpr int RIM = 14;
  if (step == 0) return fillBox(COLOR_CARD, cx - RIM - 2, cy - RIM - 2, cx + RIM + 2, cy + RIM + 2, out, cap);
  if (step == 1) {
    int xy[2 * 17];
    for (int i = 0; i < 17; i++) {
      const float a = 2.0f * PI_F * i / 16.0f;
      xy[2 * i] = cx + static_cast<int>(lroundf(RIM * sinf(a)));
      xy[2 * i + 1] = cy - static_cast<int>(lroundf(RIM * cosf(a)));
    }
    return drawLine(COLOR_DIM, xy, 17, out, cap);
  }
  const float a = (known ? angle : 0) * PI_F / 180.0f;
  const int x = cx + static_cast<int>(lroundf(RIM * sinf(a)));
  const int y = cy - static_cast<int>(lroundf(RIM * cosf(a)));
  if (step == 2 && known) {
    const int xy[4] = {cx, cy, x, y};
    return drawLine(COLOR_CYAN, xy, 2, out, cap);
  }
  m_dialStep[which] = 0;
  return known ? fillBox(COLOR_TEXT, x - 2, y - 2, x + 2, y + 2, out, cap) : 0;
}

size_t ScreenPainter::nextSignal(const ScreenPage& want, uint8_t* out, size_t cap) {
  for (int i = 0; i < 4; i++) {
    const int lit = i < want.signal ? 1 : 0;
    if (m_bars[i] == lit) continue;
    m_bars[i] = lit;
    const int x = CARD_RIGHT - 24 + i * 6;
    return fillBox(lit ? COLOR_CYAN : COLOR_DIM, x, 26 - i * 4, x + 3, 29, out, cap);
  }
  return 0;
}

size_t ScreenPainter::nextLock(bool locked, uint8_t* out, size_t cap) {
  if (!locked || m_lockStep >= LOCK_PARTS) return 0;  // nextText() wipes it, before it writes in its place
  constexpr int X = LOCK_X;
  constexpr int Y = LOCK_Y;
  switch (m_lockStep++) {
    case 0: return fillBox(COLOR_CYAN, X + 4, Y, X + 13, Y + 10, out, cap);  // The bow
    case 1: return fillBox(COLOR_CYAN, X + 3, Y + 1, X + 14, Y + 10, out, cap);
    case 2: return fillBox(COLOR_CARD, X + 6, Y + 3, X + 11, Y + 10, out, cap);
    case 3: return fillBox(COLOR_CYAN, X, Y + 10, X + 17, Y + 23, out, cap);
    default: return fillBox(COLOR_CARD, X + 8, Y + 14, X + 9, Y + 19, out, cap);  // The keyhole
  }
}

size_t ScreenPainter::nextTimeLeft(int timeLeft, uint8_t* out, size_t cap) {
  const int part = timeLeft < 0 ? 0 : (timeLeft > 1000 ? 1000 : timeLeft);
  const int width = part * BAR_WIDTH / 1000;
  if (width == m_timeBar) return 0;
  const bool grows = width > m_timeBar;
  const int from = BAR_LEFT + (grows ? m_timeBar : width);
  const int to = BAR_LEFT + (grows ? width : m_timeBar) - 1;
  m_timeBar = width;
  return fillBox(grows ? COLOR_CYAN : COLOR_CARD, from, BAR_TOP, to, BAR_TOP + 1, out, cap);
}

size_t ScreenPainter::nextDot(const ScreenPage& want, uint32_t nowMs, uint8_t* out, size_t cap) {
  const bool circling = want.tone == SCREEN_TONE_IDLE || (want.tone == SCREEN_TONE_BUSY && want.progress < 0);
  if (m_dotIndex < 0) {
    if (circling && static_cast<uint32_t>(nowMs - m_lightMs) >= LIGHT_STEP_MS) {
      m_lightMs = nowMs;
      m_light = (m_light + 1) % GAUGE_DOTS;
    }
    const int lit = want.progress < 0 ? 0 : (want.progress * GAUGE_DOTS + 500) / 1000;
    for (int i = 0; i < GAUGE_DOTS && m_dotIndex < 0; i++) {
      uint8_t color = D_PLAIN;
      if (circling) {
        static const uint8_t TAIL[] = {D_WHITE, D_CYAN, D_CYAN, D_BLUE, D_BLUE, D_DEEP, D_DEEP};
        const int behind = (m_light - i + GAUGE_DOTS) % GAUGE_DOTS;
        if (behind < static_cast<int>(sizeof(TAIL))) color = TAIL[behind];
      } else if (want.tone == SCREEN_TONE_BUSY) {
        if (i < lit) color = (i == lit - 1 && lit < GAUGE_DOTS) ? D_WHITE : D_CYAN;
      } else {
        color = want.tone == SCREEN_TONE_DONE ? D_GREEN : (want.tone == SCREEN_TONE_WAIT ? D_AMBER : D_RED);
      }
      if (color == m_dots[i]) continue;
      m_dotIndex = i;
      m_dotStep = 0;
      m_dotColor = color;
      m_dotBefore = m_dots[i];
    }
    if (m_dotIndex < 0) return 0;
  }
  int x = 0;
  int y = 0;
  dotAt(m_dotIndex, &x, &y);
  const uint16_t color = DOT_COLORS[m_dotColor];
  if (m_dotColor == D_PLAIN) {  // Back to the small dot: wipe the big one first
    if (m_dotStep++ == 0 && m_dotBefore > D_PLAIN) {
      return fillBox(SCREEN_COLOR_PAGE, x - 3, y - 3, x + 3, y + 3, out, cap);
    }
    m_dots[m_dotIndex] = m_dotColor;
    m_dotIndex = -1;
    return fillBox(color, x - 1, y - 1, x + 1, y + 1, out, cap);
  }
  if (m_dotStep++ == 0) return fillBox(color, x - 3, y - 2, x + 3, y + 2, out, cap);
  m_dots[m_dotIndex] = m_dotColor;
  m_dotIndex = -1;
  return fillBox(color, x - 2, y - 3, x + 2, y + 3, out, cap);
}

size_t ScreenPainter::next(const ScreenPage& want, uint32_t nowMs, uint8_t* out, size_t cap) {
  size_t len = 0;
  if (m_fixedStep >= 0) len = nextFixed(out, cap);
  if (len == 0) len = nextText(want, out, cap);
  if (len == 0) len = nextLock(want.locked, out, cap);
  if (len == 0) len = nextTimeLeft(want.timeLeft, out, cap);
  if (len == 0) len = nextSignal(want, out, cap);
  if (len == 0) len = nextDial(0, want.arm, out, cap);
  if (len == 0) len = nextDial(1, want.table, out, cap);
  if (len == 0) len = nextDot(want, nowMs, out, cap);
  if (len > 0) {
    m_needsUpdate = true;
    return len;
  }
  if (!m_needsUpdate) return 0;
  m_needsUpdate = false;
  return screenUpdate(out, cap);
}

}  // namespace orbitscan
