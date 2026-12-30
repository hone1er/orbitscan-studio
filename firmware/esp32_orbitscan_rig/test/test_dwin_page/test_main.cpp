// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Host tests for the page on the Ender 3 V2 color screen.
 *
 * FakeScreen decodes the commands the way the real screen does and keeps a picture, so the tests can compare
 * a page that was changed step by step with the same page drawn from scratch.
 */
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <unity.h>

#include <string>
#include <vector>

#include "dwin_page.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

namespace {

class FakeScreen {
 public:
  FakeScreen() : m_pixels(static_cast<size_t>(SCREEN_W) * SCREEN_H, 0xFFFFFFFFU) {}

  // Returns nullptr when the command is fine, otherwise what is wrong with it
  const char* take(const uint8_t* f, size_t len) {
    static const uint8_t TAIL[] = {0xCC, 0x33, 0xC3, 0x3C};
    if (len < 6 || len > SCREEN_FRAME_MAX) return "bad length";
    if (f[0] != 0xAA || memcmp(f + len - 4, TAIL, 4) != 0) return "bad frame";
    m_shown = false;
    switch (f[1]) {
      case 0x34: return len == 9 ? nullptr : "bad direction command";
      case 0x01: {
        if (len != 8) return "bad clear command";
        m_pixels.assign(m_pixels.size(), word(f + 2));
        m_fixed.clear();
        return nullptr;
      }
      case 0x05: return takeRect(f, len);
      case 0x11: return takeText(f, len);
      case 0x3D: {
        if (len != 6) return "bad update command";
        m_shown = true;
        return nullptr;
      }
      default: return "unknown command";
    }
  }

  bool shown() const { return m_shown; }
  bool sameAs(const FakeScreen& other) const { return m_pixels == other.m_pixels; }

 private:
  static uint16_t word(const uint8_t* p) { return static_cast<uint16_t>((p[0] << 8) | p[1]); }
  static size_t index(int x, int y) { return static_cast<size_t>(y) * SCREEN_W + static_cast<size_t>(x); }
  uint32_t& at(int x, int y) { return m_pixels[index(x, y)]; }

  // Labels and divider lines are drawn once, before the status band. Remember where they are: every pixel that
  // differs from the left edge of its row, which is always background.
  void rememberFixedParts() {
    m_fixed.resize(m_pixels.size());
    for (int y = 0; y < SCREEN_H; y++) {
      for (int x = 0; x < SCREEN_W; x++) m_fixed[index(x, y)] = (at(x, y) != at(0, y));
    }
  }
  bool isFixed(int x, int y) const { return !m_fixed.empty() && m_fixed[index(x, y)]; }

  const char* takeRect(const uint8_t* f, size_t len) {
    if (len != 17 || f[2] != 1) return "bad rectangle command";
    const int x0 = word(f + 5), y0 = word(f + 7), x1 = word(f + 9), y1 = word(f + 11);
    if (x0 > x1 || y0 > y1 || x1 >= SCREEN_W || y1 >= SCREEN_H) return "rectangle off the screen";
    if (m_fixed.empty() && x0 == 0 && y0 > 0) rememberFixedParts();  // The status band
    for (int y = y0; y <= y1; y++) {
      for (int x = x0; x <= x1; x++) {
        if (isFixed(x, y)) return "rectangle over a label or a divider line";
        at(x, y) = word(f + 3);
      }
    }
    return nullptr;
  }

  const char* takeText(const uint8_t* f, size_t len) {
    if (len < 16 || f[2] < SCREEN_FONT_8X16 || f[2] > SCREEN_FONT_16X32) return "bad text command";
    const ScreenFont font = static_cast<ScreenFont>(f[2]);
    const uint32_t ink = word(f + 3), paper = word(f + 5);
    const int x0 = word(f + 7), y0 = word(f + 9);
    const int chars = static_cast<int>(len) - 15;
    const int w = screenFontWidth(font), h = screenFontHeight(font);
    if (x0 + chars * w > SCREEN_W || y0 + h > SCREEN_H) return "text off the screen";
    if (ink == paper) return "text in the color of its background";
    for (int i = 0; i < chars; i++) {
      const uint8_t c = f[11 + i];
      if (c < 0x20 || c > 0x7E) return "character the screen cannot draw";
      for (int y = y0; y < y0 + h; y++) {
        for (int x = x0 + i * w; x < x0 + (i + 1) * w; x++) {
          if (at(x, y) != paper) return "text over something else";
          // Stands for the letter; a real letter would leave part of the background visible
          if (c != ' ') at(x, y) = (static_cast<uint32_t>(c) << 24) | ink;
        }
      }
    }
    return nullptr;
  }

  std::vector<uint32_t> m_pixels;
  std::vector<bool> m_fixed;
  bool m_shown = false;
};

struct DrawResult {
  int commands = 0;
  size_t bytes = 0;
  const char* error = nullptr;
};

DrawResult drawAll(ScreenPainter& painter, const ScreenPage& page, FakeScreen& screen) {
  DrawResult r;
  uint8_t frame[SCREEN_FRAME_MAX];
  while (r.error == nullptr && r.commands < 500) {
    const size_t len = painter.next(page, frame, sizeof(frame));
    if (len == 0) return r;
    r.commands++;
    r.bytes += len;
    r.error = screen.take(frame, len);
  }
  if (r.error == nullptr) r.error = "never finished";
  return r;
}

ScreenPage samplePage() {
  ScreenPage p;
  screenCopyText(p.name, sizeof(p.name), "OrbitScan Rig");
  screenSetStatus(p, "Ring 1/4  12/96", "TT:60d  Arm:30d");
  screenFormatDegrees(p.arm, 30.0f, false);
  screenFormatDegrees(p.table, 60.0f, true);
  screenCopyText(p.network, sizeof(p.network), "Workshop");
  screenCopyText(p.address, sizeof(p.address), "172.16.0.10");
  screenCopyText(p.hint2, sizeof(p.hint2), "Hold knob: stop");
  return p;
}

// Small repeatable random numbers, so a failure can be repeated
uint32_t g_seed = 1;
uint32_t roll(uint32_t n) {
  g_seed = g_seed * 1664525U + 1013904223U;
  return (g_seed >> 16) % n;
}

void changeSomething(ScreenPage& p) {
  static const char* const LINES[] = {"Ready",           "Ring 1/4  12/96", "Ring 2/4  96/96",  "Scan Complete!",
                                      "*** STOPPED! ***", "Phone Reconnect", "Move Arm -> ~30d", "Turntable Move",
                                      "",                "Homing Arm...",   "WWWWWWWWWWWWWWWW", "Wi-Fi lost"};
  char text[32];
  switch (roll(8)) {
    case 0: screenSetStatus(p, LINES[roll(12)], LINES[roll(12)]); break;
    case 1: screenFormatDegrees(p.arm, static_cast<float>(roll(1000)) / 10.0f - 10.0f, false); break;
    case 2: screenFormatDegrees(p.table, static_cast<float>(roll(9000)) / 10.0f - 450.0f, true); break;
    case 3: screenCopyText(p.name, sizeof(p.name), roll(2) ? "A rig with a very long name" : "Rig"); break;
    case 4: screenCopyText(p.network, sizeof(p.network), roll(2) ? "" : "A network with 32 characters ab"); break;
    case 5: screenCopyText(p.address, sizeof(p.address), roll(2) ? "172.16.100.100" : "Not connected"); break;
    case 6: screenCopyText(p.hint1, sizeof(p.hint1), roll(2) ? "" : "Press knob: start scan"); break;
    default:
      snprintf(text, sizeof(text), "Ring %u/4  %u/96", 1U + roll(4), roll(97));
      screenSetStatus(p, text, "TT:60d  Arm:30d");
      break;
  }
}

}  // namespace

static void test_handshake_and_answer() {
  uint8_t out[SCREEN_FRAME_MAX];
  static const uint8_t WANT[] = {0xAA, 0x00, 0xCC, 0x33, 0xC3, 0x3C};
  TEST_ASSERT_EQUAL_INT(sizeof(WANT), screenHandshake(out, sizeof(out)));
  TEST_ASSERT_EQUAL_INT(0, memcmp(out, WANT, sizeof(WANT)));

  ScreenAnswerScanner scanner;
  static const uint8_t NOISE[] = {0xAA, 0xAA, 0x00, 'O', 'X', 0x00, 0xAA, 0x00, 'O'};
  for (uint8_t b : NOISE) TEST_ASSERT_FALSE(scanner.feed(b));
  TEST_ASSERT_TRUE(scanner.feed('K'));
  TEST_ASSERT_FALSE(scanner.feed('K'));
}

static void test_command_bytes_match_the_protocol() {
  uint8_t out[SCREEN_FRAME_MAX];
  static const uint8_t RECT[] = {0xAA, 0x05, 0x01, 0xF8, 0x00, 0x00, 0x08, 0x00, 0x2C,
                                 0x01, 0x07, 0x00, 0xBB, 0xCC, 0x33, 0xC3, 0x3C};
  TEST_ASSERT_EQUAL_INT(sizeof(RECT), screenFillRect(0xF800, 8, 44, 263, 187, out, sizeof(out)));
  TEST_ASSERT_EQUAL_INT(0, memcmp(out, RECT, sizeof(RECT)));

  static const uint8_t TEXT[] = {0xAA, 0x11, 0x02, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x0A,
                                 0x01, 0x04, 'H',  'i',  0xCC, 0x33, 0xC3, 0x3C};
  TEST_ASSERT_EQUAL_INT(sizeof(TEXT), screenText(SCREEN_FONT_10X20, 0xFFFF, 0x0000, 10, 260, "Hi", out, sizeof(out)));
  TEST_ASSERT_EQUAL_INT(0, memcmp(out, TEXT, sizeof(TEXT)));

  static const uint8_t DIM[] = {0xAA, 0x30, 0x0A, 0xCC, 0x33, 0xC3, 0x3C};
  TEST_ASSERT_EQUAL_INT(sizeof(DIM), screenBrightness(10, out, sizeof(out)));
  TEST_ASSERT_EQUAL_INT(0, memcmp(out, DIM, sizeof(DIM)));
}

static void test_command_that_does_not_fit_is_not_sent() {
  uint8_t out[8];
  memset(out, 0x55, sizeof(out));
  TEST_ASSERT_EQUAL_INT(0, screenFillRect(0, 0, 0, 1, 1, out, 4));
  TEST_ASSERT_EQUAL_INT(0x55, out[4]);  // Nothing written past the end
}

static void test_text_is_cut_and_cleaned() {
  char text[6];
  screenCopyText(text, sizeof(text), "abcdefgh");
  TEST_ASSERT_EQUAL_STRING("abcde", text);
  screenCopyText(text, sizeof(text), "a\n\xC3\xA9  ");
  TEST_ASSERT_EQUAL_STRING("a", text);
  screenCopyText(text, sizeof(text), nullptr);
  TEST_ASSERT_EQUAL_STRING("", text);
}

static void test_degrees() {
  char text[6];
  screenFormatDegrees(text, 352.52f, true);
  TEST_ASSERT_EQUAL_STRING("352.5", text);
  screenFormatDegrees(text, 359.97f, true);  // Rounds up to a full turn
  TEST_ASSERT_EQUAL_STRING("  0.0", text);
  screenFormatDegrees(text, -90.0f, true);
  TEST_ASSERT_EQUAL_STRING("270.0", text);
  screenFormatDegrees(text, 725.0f, true);
  TEST_ASSERT_EQUAL_STRING("  5.0", text);
  screenFormatDegrees(text, -0.4f, false);
  TEST_ASSERT_EQUAL_STRING(" -0.4", text);
  screenFormatDegrees(text, -0.04f, false);
  TEST_ASSERT_EQUAL_STRING("  0.0", text);
  screenFormatDegrees(text, NAN, false);
  TEST_ASSERT_EQUAL_STRING("   --", text);
}

static void test_status_color() {
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_IDLE, screenToneFor("Ready"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_IDLE, screenToneFor(nullptr));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_BUSY, screenToneFor("Ring 1/4  12/96"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_BUSY, screenToneFor("Elevation Move"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_BUSY, screenToneFor("Homing Arm..."));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_WAIT, screenToneFor("Move Arm -> ~30d"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_WAIT, screenToneFor("Phone Reconnect"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_DONE, screenToneFor("Scan Complete!"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_DONE, screenToneFor("OTA Verified!"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_STOP, screenToneFor("*** STOPPED! ***"));
}

static void test_progress() {
  TEST_ASSERT_EQUAL_INT(125, screenProgressFor("Ring 1/4  12/96"));  // The last pair counts, not the ring
  TEST_ASSERT_EQUAL_INT(1000, screenProgressFor("CleanUp 12/12"));
  TEST_ASSERT_EQUAL_INT(0, screenProgressFor("CleanUp 0/12"));
  TEST_ASSERT_EQUAL_INT(-1, screenProgressFor("Ring 1/4  100/24"));  // Cut off after 16 characters
  TEST_ASSERT_EQUAL_INT(-1, screenProgressFor("Ready"));
  TEST_ASSERT_EQUAL_INT(-1, screenProgressFor("/"));
  TEST_ASSERT_EQUAL_INT(-1, screenProgressFor("1/"));
  TEST_ASSERT_EQUAL_INT(-1, screenProgressFor("0/0"));
  TEST_ASSERT_EQUAL_INT(-1, screenProgressFor(""));
  TEST_ASSERT_EQUAL_INT(-1, screenProgressFor(nullptr));
}

static void test_first_drawing_is_complete_and_then_stops() {
  ScreenPainter painter;
  FakeScreen screen;
  const DrawResult first = drawAll(painter, samplePage(), screen);
  if (first.error != nullptr) printf("%s\n", first.error);
  TEST_ASSERT_NULL(first.error);
  TEST_ASSERT_TRUE(screen.shown());
  TEST_ASSERT_LESS_THAN(900, static_cast<int>(first.bytes));  // Under 80 ms at 115200 baud
  TEST_ASSERT_EQUAL_INT(0, drawAll(painter, samplePage(), screen).commands);
}

static void test_only_the_changed_part_is_sent() {
  ScreenPainter painter;
  FakeScreen screen;
  ScreenPage page = samplePage();
  drawAll(painter, page, screen);
  screenFormatDegrees(page.table, 63.75f, true);
  const DrawResult r = drawAll(painter, page, screen);
  TEST_ASSERT_NULL(r.error);
  TEST_ASSERT_EQUAL_INT(3, r.commands);  // Wipe, new text, update

  screenSetStatus(page, "Ring 1/4  13/96", page.line2);
  const DrawResult next = drawAll(painter, page, screen);
  TEST_ASSERT_NULL(next.error);
  TEST_ASSERT_EQUAL_INT(4, next.commands);  // Wipe, new text, a bit more bar, update
}

static void test_every_field_at_full_length_stays_in_its_place() {
  ScreenPage page = samplePage();
  static const char WIDE[] = "WWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWW";
  screenCopyText(page.name, sizeof(page.name), WIDE);
  screenCopyText(page.line1, sizeof(page.line1), WIDE);
  screenCopyText(page.line2, sizeof(page.line2), WIDE);
  screenCopyText(page.arm, sizeof(page.arm), WIDE);
  screenCopyText(page.table, sizeof(page.table), WIDE);
  screenCopyText(page.network, sizeof(page.network), WIDE);
  screenCopyText(page.address, sizeof(page.address), WIDE);
  screenCopyText(page.hint1, sizeof(page.hint1), WIDE);
  screenCopyText(page.hint2, sizeof(page.hint2), WIDE);
  page.progress = 1000;
  ScreenPainter painter;
  FakeScreen screen;
  const DrawResult r = drawAll(painter, page, screen);  // Fails if anything covers a label, a line or other text
  if (r.error != nullptr) printf("%s\n", r.error);
  TEST_ASSERT_NULL(r.error);
}

static void test_changes_in_the_middle_of_drawing_leave_no_old_text() {
  for (uint32_t run = 1; run <= 60; run++) {
    g_seed = run;
    ScreenPainter painter;
    FakeScreen screen;
    ScreenPage page = samplePage();
    uint8_t frame[SCREEN_FRAME_MAX];
    for (int step = 0; step < 300; step++) {
      if (roll(3) == 0) changeSomething(page);
      const size_t len = painter.next(page, frame, sizeof(frame));
      if (len == 0) continue;
      const char* error = screen.take(frame, len);
      if (error != nullptr) printf("run %u, step %d: %s\n", static_cast<unsigned>(run), step, error);
      TEST_ASSERT_NULL(error);
    }
    TEST_ASSERT_NULL(drawAll(painter, page, screen).error);

    ScreenPainter freshPainter;
    FakeScreen fresh;
    TEST_ASSERT_NULL(drawAll(freshPainter, page, fresh).error);
    TEST_ASSERT_TRUE(screen.sameAs(fresh));
  }
}

static void test_reset_draws_everything_again() {
  ScreenPainter painter;
  FakeScreen before;
  const int first = drawAll(painter, samplePage(), before).commands;
  painter.reset();
  FakeScreen after;  // As if the screen had been switched off and on
  TEST_ASSERT_EQUAL_INT(first, drawAll(painter, samplePage(), after).commands);
  TEST_ASSERT_TRUE(after.sameAs(before));
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_handshake_and_answer);
  RUN_TEST(test_command_bytes_match_the_protocol);
  RUN_TEST(test_command_that_does_not_fit_is_not_sent);
  RUN_TEST(test_text_is_cut_and_cleaned);
  RUN_TEST(test_degrees);
  RUN_TEST(test_status_color);
  RUN_TEST(test_progress);
  RUN_TEST(test_first_drawing_is_complete_and_then_stops);
  RUN_TEST(test_only_the_changed_part_is_sent);
  RUN_TEST(test_every_field_at_full_length_stays_in_its_place);
  RUN_TEST(test_changes_in_the_middle_of_drawing_leave_no_old_text);
  RUN_TEST(test_reset_draws_everything_again);
  return UNITY_END();
}
