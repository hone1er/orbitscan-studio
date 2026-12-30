// SPDX-License-Identifier: AGPL-3.0-or-later
/** Host tests for the commands and the status page of the color screen. */
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <unity.h>

#include "../fake_screen.h"
#include "dwin_page.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

namespace {

constexpr uint32_t LIGHT_STEP = 85;

struct DrawResult {
  int commands = 0;
  size_t bytes = 0;
  const char* error = nullptr;
};

DrawResult drawAll(ScreenPainter& painter, const ScreenPage& page, FakeScreen& screen, uint32_t nowMs = 0) {
  DrawResult r;
  uint8_t frame[SCREEN_FRAME_MAX];
  while (r.error == nullptr && r.commands < 1000) {
    const size_t len = painter.next(page, nowMs, frame, sizeof(frame));
    if (len == 0) {
      if (!screen.upToDate()) r.error = "something was drawn but not made visible";
      break;
    }
    r.commands++;
    r.bytes += len;
    r.error = screen.take(frame, len);
  }
  if (r.commands >= 1000) r.error = "never finished";
  if (r.error != nullptr) printf("%s\n", r.error);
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
  screenCopyText(p.hint2, sizeof(p.hint2), "Hold: stop");
  p.signal = 3;
  return p;
}

// Everything the firmware and Studio write in the first line
const char* const LINES[] = {"Ready",           "Ring 1/4  12/96", "Ring 2/4  96/96",  "Scan Complete!",   "*** STOPPED! ***",
                             "Phone Reconnect", "Move Arm -> ~30d", "Turntable Move",   "Elevation Move",   "Homing Arm...",
                             "Wi-Fi lost",      "Wi-Fi setup",     "Sweep Complete!",  "Button Pressed!",  "OTA Verified!",
                             "4LED CleanUp",    "",                "WWWWWWWWWWWWWWWW", "gggggggg gggggggg"};
constexpr int LINE_COUNT = static_cast<int>(sizeof(LINES) / sizeof(LINES[0]));

// Small repeatable random numbers, so a failure can be repeated
uint32_t g_seed = 1;
int roll(int n) {
  g_seed = g_seed * 1664525U + 1013904223U;
  return static_cast<int>((g_seed >> 16) % static_cast<uint32_t>(n));
}

void changeSomething(ScreenPage& p) {
  char text[32];
  switch (roll(11)) {
    case 0: screenSetStatus(p, LINES[roll(LINE_COUNT)], LINES[roll(LINE_COUNT)]); break;
    case 1: screenFormatDegrees(p.arm, static_cast<float>(roll(1000)) / 10.0f - 10.0f, false); break;
    case 2: screenFormatDegrees(p.table, static_cast<float>(roll(9000)) / 10.0f - 450.0f, true); break;
    case 3: screenCopyText(p.name, sizeof(p.name), roll(2) ? "A rig with a very long name" : "Rig"); break;
    case 4: screenCopyText(p.network, sizeof(p.network), roll(2) ? "" : "A network with 32 characters ab"); break;
    case 5: screenCopyText(p.address, sizeof(p.address), roll(2) ? "172.16.100.100" : "Not connected"); break;
    case 6: screenCopyText(p.hint1, sizeof(p.hint1), roll(2) ? "" : "Press: start scan"); break;
    case 7: p.locked = roll(2) == 1; break;
    case 8: p.timeLeft = roll(1002) - 1; break;
    case 9: p.signal = roll(5); break;
    default:
      snprintf(text, sizeof(text), "Ring %d/4  %d/96", 1 + roll(4), roll(97));
      screenSetStatus(p, text, "TT:60d  Arm:30d");
      break;
  }
}

// The light that circles the gauge may be somewhere else, so let it go on until it is in the same place
bool looksLikeFreshlyDrawn(ScreenPainter& painter, const ScreenPage& page, FakeScreen& screen, uint32_t nowMs) {
  ScreenPainter freshPainter;
  FakeScreen fresh(true);
  if (drawAll(freshPainter, page, fresh).error != nullptr) return false;
  for (int i = 0; i <= GAUGE_DOTS; i++) {
    if (screen.looksLike(fresh)) return true;
    if (drawAll(painter, page, screen, nowMs + LIGHT_STEP * static_cast<uint32_t>(i + 1)).error != nullptr) return false;
  }
  return false;
}

}  // namespace

static void test_the_answer_of_the_screen_is_recognized() {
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

  static const uint8_t UPRIGHT[] = {0xAA, 0x34, 0x5A, 0xA5, 0x01, 0xCC, 0x33, 0xC3, 0x3C};
  TEST_ASSERT_EQUAL_INT(sizeof(UPRIGHT), screenPortrait(out, sizeof(out)));
  TEST_ASSERT_EQUAL_INT(0, memcmp(out, UPRIGHT, sizeof(UPRIGHT)));
}

static void test_a_command_that_does_not_fit_is_not_sent() {
  uint8_t out[8];
  memset(out, 0x55, sizeof(out));
  TEST_ASSERT_EQUAL_INT(0, screenFillRect(0, 0, 0, 1, 1, out, 4));
  TEST_ASSERT_EQUAL_INT(0x55, out[4]);  // Nothing written past the end
}

static void test_colors_mix() {
  const uint16_t a = screenRgb(255, 0, 80), b = screenRgb(0, 255, 160);
  TEST_ASSERT_EQUAL_INT(a, screenBlend(a, b, 0));
  TEST_ASSERT_EQUAL_INT(b, screenBlend(a, b, 255));
  TEST_ASSERT_EQUAL_INT(screenRgb(120, 128, 120), screenBlend(a, b, 128));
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
  TEST_ASSERT_EQUAL_STRING("0.0", text);
  screenFormatDegrees(text, -90.0f, true);
  TEST_ASSERT_EQUAL_STRING("270.0", text);
  screenFormatDegrees(text, 725.0f, true);
  TEST_ASSERT_EQUAL_STRING("5.0", text);
  screenFormatDegrees(text, -0.4f, false);
  TEST_ASSERT_EQUAL_STRING("-0.4", text);
  screenFormatDegrees(text, -0.04f, false);
  TEST_ASSERT_EQUAL_STRING("0.0", text);
  screenFormatDegrees(text, NAN, false);
  TEST_ASSERT_EQUAL_STRING("--", text);
}

static void test_status_color() {
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_IDLE, screenToneFor("Ready"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_IDLE, screenToneFor(nullptr));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_BUSY, screenToneFor("Ring 1/4  12/96"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_BUSY, screenToneFor("Elevation Move"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_BUSY, screenToneFor("Homing Arm..."));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_WAIT, screenToneFor("Move Arm -> ~30d"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_WAIT, screenToneFor("Phone Reconnect"));
  TEST_ASSERT_EQUAL_INT(SCREEN_TONE_WAIT, screenToneFor("Wi-Fi lost"));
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

static void test_signal_bars() {
  TEST_ASSERT_EQUAL_INT(0, screenSignalBars(0));  // Not connected
  TEST_ASSERT_EQUAL_INT(4, screenSignalBars(-50));
  TEST_ASSERT_EQUAL_INT(3, screenSignalBars(-60));
  TEST_ASSERT_EQUAL_INT(2, screenSignalBars(-70));
  TEST_ASSERT_EQUAL_INT(1, screenSignalBars(-90));
}

static void test_words_stay_inside_the_gauge() {
  constexpr int FREE = GAUGE_RADIUS - 4;  // The dots of the gauge are seven pixels wide
  for (const char* line1 : LINES) {
    for (const char* line2 : {"", "WWWWWWWWWWWWWWWW"}) {
      ScreenPage page;
      screenSetStatus(page, line1, line2);
      ScreenWords words;
      screenArrangeWords(page, words);
      int last = -1;
      for (int i = 0; i < 3; i++) {
        const int length = static_cast<int>(strlen(words.text[i]));
        if (length == 0) continue;
        const int x = GAUGE_X - words.x[i];  // Half the width
        const int top = words.y[i] - GAUGE_Y;
        const int bottom = top + screenFontHeight(words.font[i]);
        TEST_ASSERT_EQUAL_INT(length * screenFontWidth(words.font[i]), 2 * x);
        TEST_ASSERT_TRUE(x * x + top * top <= FREE * FREE);
        TEST_ASSERT_TRUE(x * x + bottom * bottom <= FREE * FREE);
        TEST_ASSERT_TRUE(last < 0 || words.y[i] > last);  // A tail does not reach into the next line
        last = words.y[i] + screenFontHeight(words.font[i]);
      }
    }
  }
}

static void test_the_first_drawing_is_complete_and_then_stops() {
  ScreenPainter painter;
  FakeScreen screen(true);
  const DrawResult first = drawAll(painter, samplePage(), screen);
  TEST_ASSERT_NULL(first.error);
  TEST_ASSERT_EQUAL_INT(1, screen.updates);  // Becomes visible in one piece
  TEST_ASSERT_LESS_THAN(2400, static_cast<int>(first.bytes));  // Under 0.21 s at 115200 baud
  for (const char* words : {"OrbitScan Rig", "12%", "Ring 1/4  12/96", "ARM", "TABLE", "30.0", "60.0", "Workshop",
                            "172.16.0.10", "Hold: stop"}) {
    TEST_ASSERT_TRUE(screen.shows(words));
  }
  TEST_ASSERT_EQUAL_INT(0, drawAll(painter, samplePage(), screen, 5000).commands);
}

static void test_only_the_changed_part_is_sent() {
  ScreenPainter painter;
  FakeScreen screen(true);
  ScreenPage page = samplePage();
  drawAll(painter, page, screen);
  screenFormatDegrees(page.table, 63.75f, true);
  const DrawResult turned = drawAll(painter, page, screen);
  TEST_ASSERT_NULL(turned.error);
  TEST_ASSERT_EQUAL_INT(8, turned.commands);  // Wipe, number, degree sign, four for the little drawing, update

  screenSetStatus(page, "Ring 1/4  13/96", page.line2);
  const DrawResult photo = drawAll(painter, page, screen);
  TEST_ASSERT_NULL(photo.error);
  TEST_ASSERT_LESS_THAN(250, static_cast<int>(photo.bytes));  // Under 22 ms
}

static void test_the_light_circles_only_while_nothing_else_is_shown() {
  ScreenPainter painter;
  FakeScreen screen(true);
  ScreenPage page = samplePage();
  screenSetStatus(page, "Ready", "Press to scan");
  drawAll(painter, page, screen);
  for (uint32_t i = 1; i <= 100; i++) {
    const DrawResult r = drawAll(painter, page, screen, i * LIGHT_STEP);
    TEST_ASSERT_NULL(r.error);
    TEST_ASSERT_TRUE(r.commands > 1 && r.bytes < 220);  // Uses less than a quarter of the link
  }
  screenSetStatus(page, "Scan Complete!", "96 photos saved");
  TEST_ASSERT_NULL(drawAll(painter, page, screen, 9000).error);
  TEST_ASSERT_EQUAL_INT(0, drawAll(painter, page, screen, 20000).commands);
}

static void test_every_field_at_full_length_stays_in_its_place() {
  static const char WIDE[] = "WgWgWgWgWgWgWgWgWgWgWgWgWgWgWgWgWgWgWgWg";
  for (int locked = 0; locked < 2; locked++) {
    for (const char* hint1 : {"", WIDE}) {
      ScreenPage page = samplePage();
      screenCopyText(page.name, sizeof(page.name), WIDE);
      screenCopyText(page.line1, sizeof(page.line1), WIDE);
      screenCopyText(page.line2, sizeof(page.line2), WIDE);
      screenCopyText(page.arm, sizeof(page.arm), WIDE);
      screenCopyText(page.table, sizeof(page.table), WIDE);
      screenCopyText(page.network, sizeof(page.network), WIDE);
      screenCopyText(page.address, sizeof(page.address), WIDE);
      screenCopyText(page.hint1, sizeof(page.hint1), hint1);
      screenCopyText(page.hint2, sizeof(page.hint2), WIDE);
      page.locked = locked == 1;
      page.timeLeft = 1000;
      page.progress = 1000;
      ScreenPainter painter;
      FakeScreen screen(true);
      TEST_ASSERT_NULL(drawAll(painter, page, screen).error);
    }
  }
}

static void test_changes_in_the_middle_of_drawing_leave_nothing_behind() {
  for (uint32_t run = 1; run <= 80; run++) {
    g_seed = run;
    ScreenPainter painter;
    FakeScreen screen(true);
    ScreenPage page = samplePage();
    uint8_t frame[SCREEN_FRAME_MAX];
    uint32_t now = 0;
    for (int step = 0; step < 400; step++) {
      if (roll(4) == 0) changeSomething(page);
      now += static_cast<uint32_t>(roll(30));
      const size_t len = painter.next(page, now, frame, sizeof(frame));
      if (len == 0) continue;
      const char* error = screen.take(frame, len);
      if (error != nullptr) printf("run %u, step %d: %s\n", static_cast<unsigned>(run), step, error);
      TEST_ASSERT_NULL(error);
    }
    TEST_ASSERT_NULL(drawAll(painter, page, screen, now).error);
    const bool same = looksLikeFreshlyDrawn(painter, page, screen, now);
    if (!same) printf("run %u: something old is still visible\n", static_cast<unsigned>(run));
    TEST_ASSERT_TRUE(same);
  }
}

static void test_reset_draws_everything_again() {
  ScreenPainter painter;
  FakeScreen before(true);
  const int first = drawAll(painter, samplePage(), before).commands;
  painter.reset();
  FakeScreen after(true);  // As if the screen had been switched off and on
  TEST_ASSERT_EQUAL_INT(first, drawAll(painter, samplePage(), after).commands);
  TEST_ASSERT_TRUE(after.looksLike(before));
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_the_answer_of_the_screen_is_recognized);
  RUN_TEST(test_command_bytes_match_the_protocol);
  RUN_TEST(test_a_command_that_does_not_fit_is_not_sent);
  RUN_TEST(test_colors_mix);
  RUN_TEST(test_text_is_cut_and_cleaned);
  RUN_TEST(test_degrees);
  RUN_TEST(test_status_color);
  RUN_TEST(test_progress);
  RUN_TEST(test_signal_bars);
  RUN_TEST(test_words_stay_inside_the_gauge);
  RUN_TEST(test_the_first_drawing_is_complete_and_then_stops);
  RUN_TEST(test_only_the_changed_part_is_sent);
  RUN_TEST(test_the_light_circles_only_while_nothing_else_is_shown);
  RUN_TEST(test_every_field_at_full_length_stays_in_its_place);
  RUN_TEST(test_changes_in_the_middle_of_drawing_leave_nothing_behind);
  RUN_TEST(test_reset_draws_everything_again);
  return UNITY_END();
}
