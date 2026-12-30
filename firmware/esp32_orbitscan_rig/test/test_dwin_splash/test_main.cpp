// SPDX-License-Identifier: AGPL-3.0-or-later
/** Host tests for the start animation of the color screen. The serial link is simulated at its real speed. */
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <unity.h>

#include "../fake_screen.h"
#include "dwin_art.h"
#include "dwin_splash.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

namespace {

constexpr double BYTES_PER_MS = 11.52;  // 115200 baud, 10 bits per byte

struct Show {
  explicit Show(uint32_t start = 0) : from(start), screen(false) { splash.start(start); }

  // Runs until the show is over or the time is up
  void run(double untilMs, double readyAtMs) {
    uint8_t frame[SCREEN_FRAME_MAX];
    while (ms < untilMs && !splash.done() && error == nullptr) {
      const size_t len = splash.next(from + static_cast<uint32_t>(ms), ms >= readyAtMs, frame, sizeof(frame));
      if (len == 0) {
        ms += 1.0;
        continue;
      }
      ms += static_cast<double>(len) / BYTES_PER_MS;
      stream.insert(stream.end(), frame, frame + len);
      error = screen.take(frame, len);
      frameBytes += len;
      frameCommands++;
      if (frame[1] != 0x3D) continue;
      if (screen.updates == 1) {
        firstPictureMs = ms;
      } else {
        if (ms - lastUpdateMs > longestFrameMs) longestFrameMs = ms - lastUpdateMs;
        if (frameBytes > mostBytes) mostBytes = frameBytes;
        if (frameCommands > mostCommands) mostCommands = frameCommands;
      }
      lastUpdateMs = ms;
      frameBytes = 0;
      frameCommands = 0;
      if (onUpdate != nullptr) onUpdate(*this);
    }
    if (error != nullptr) printf("after %.0f ms: %s\n", ms, error);
  }

  const uint32_t from;
  ScreenSplash splash;
  FakeScreen screen;
  std::vector<uint8_t> stream;
  const char* error = nullptr;
  double ms = 0.0, lastUpdateMs = 0.0, firstPictureMs = 0.0, longestFrameMs = 0.0;
  size_t frameBytes = 0, mostBytes = 0;
  int frameCommands = 0, mostCommands = 0;
  void (*onUpdate)(Show&) = nullptr;
};

bool somethingAt(const FakeScreen& screen, int x0, int y0, int x1, int y1) {
  for (int y = y0; y <= y1; y++) {
    for (int x = x0; x <= x1; x++) {
      if (screen.pixel(x, y) != SCREEN_COLOR_PAGE) return true;
    }
  }
  return false;
}

}  // namespace

static void test_the_whole_show() {
  Show show;
  show.splash.setStatus("Connecting to Wi-Fi");
  show.run(20000.0, 1500.0);
  TEST_ASSERT_NULL(show.error);
  TEST_ASSERT_TRUE(show.splash.done());
  TEST_ASSERT_TRUE(show.ms > 4000.0 && show.ms < 6000.0);
  TEST_ASSERT_TRUE(show.screen.updates / show.ms * 1000.0 > 13.0);  // Pictures per second
  TEST_ASSERT_TRUE(show.longestFrameMs < 110.0);
  // Far enough from the size of the buffer that no part of a picture was left out
  TEST_ASSERT_TRUE(show.mostBytes < 1380U && show.mostCommands < 63);
}

static void test_the_scene_appears_in_one_piece() {
  Show show;
  show.splash.setStatus("Connecting to Wi-Fi");
  show.onUpdate = [](Show& s) {
    if (s.screen.updates != 1) return;
    if (!s.screen.shows("Connecting to Wi-Fi") || !s.screen.shows("v" ORBITSCAN_FW_VERSION)) s.error = "a text is missing";
    for (const ArtLetter& letter : ART_LETTERS) {
      const int x = (SCREEN_W - ART_WORD_WIDTH) / 2 + letter.x;
      if (!somethingAt(s.screen, x, 300, x + letter.width - 1, 326)) s.error = "a letter is missing";
    }
    if (!somethingAt(s.screen, 20, 60, 250, 270)) s.error = "the orbit is missing";
  };
  show.run(1000.0, 0.0);
  TEST_ASSERT_NULL(show.error);
  TEST_ASSERT_TRUE(show.firstPictureMs < 300.0);
}

static void test_it_goes_on_until_the_rig_is_ready() {
  Show show;
  show.run(30000.0, 1.0e9);
  TEST_ASSERT_NULL(show.error);
  TEST_ASSERT_FALSE(show.splash.done());
  TEST_ASSERT_TRUE(show.ms - show.lastUpdateMs < 110.0);  // Still moving
  show.run(40000.0, 0.0);
  TEST_ASSERT_TRUE(show.splash.done() && show.ms < 31500.0);
}

static void test_it_ends_on_the_gauge_of_the_page() {
  Show show;
  show.splash.setStatus("Connected");
  show.run(20000.0, 0.0);
  for (int i = 0; i < GAUGE_DOTS; i++) {
    const double a = 2.0 * 3.14159265358979 * i / GAUGE_DOTS;
    const int x = GAUGE_X + static_cast<int>(lround(GAUGE_RADIUS * sin(a)));
    const int y = GAUGE_Y - static_cast<int>(lround(GAUGE_RADIUS * cos(a)));
    TEST_ASSERT_TRUE(somethingAt(show.screen, x - 1, y - 1, x + 1, y + 1));
  }
  TEST_ASSERT_FALSE(somethingAt(show.screen, 80, 110, 190, 220));                      // The nut is gone
  TEST_ASSERT_FALSE(somethingAt(show.screen, 0, 298, SCREEN_W - 1, SCREEN_H - 1));    // And so is the lettering
}

static void test_the_status_line_changes_cleanly() {
  Show show;
  show.splash.setStatus("Trying to connect");
  show.run(600.0, 1.0e9);
  TEST_ASSERT_TRUE(show.screen.shows("Trying to connect"));
  show.splash.setStatus("");
  show.run(900.0, 1.0e9);
  TEST_ASSERT_FALSE(show.screen.shows("Trying"));
  TEST_ASSERT_FALSE(somethingAt(show.screen, 30, 342, 240, 365));  // No tail of a "y" or "g" is left
  const size_t before = show.stream.size();
  show.splash.setStatus("");
  show.run(1000.0, 1.0e9);
  TEST_ASSERT_NULL(show.error);
  TEST_ASSERT_TRUE(show.stream.size() > before);
}

static void test_a_break_does_not_make_it_jump() {
  Show whole;
  whole.run(20000.0, 0.0);
  Show broken;
  broken.run(1000.0, 0.0);
  broken.ms += 10000.0;  // The main loop was busy with something else
  broken.lastUpdateMs = broken.ms;
  broken.run(30000.0, 0.0);
  TEST_ASSERT_NULL(broken.error);
  TEST_ASSERT_TRUE(fabs(broken.ms - 10000.0 - whole.ms) < 250.0);
}

static void test_the_clock_may_wrap_around() {
  Show normal;
  normal.run(20000.0, 1500.0);
  Show wrapped(0xFFFFFFFFU - 2000U);
  wrapped.run(20000.0, 1500.0);
  TEST_ASSERT_TRUE(wrapped.splash.done());
  TEST_ASSERT_TRUE(wrapped.stream == normal.stream);
}

static void test_stop_and_start_again() {
  Show show;
  show.run(1000.0, 0.0);
  show.splash.stop();
  uint8_t frame[SCREEN_FRAME_MAX];
  TEST_ASSERT_TRUE(show.splash.done());
  TEST_ASSERT_EQUAL_INT(0, show.splash.next(1100, true, frame, sizeof(frame)));
  show.splash.start(1200);
  TEST_ASSERT_FALSE(show.splash.done());
  TEST_ASSERT_TRUE(show.splash.next(1200, true, frame, sizeof(frame)) > 0U);
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_the_whole_show);
  RUN_TEST(test_the_scene_appears_in_one_piece);
  RUN_TEST(test_it_goes_on_until_the_rig_is_ready);
  RUN_TEST(test_it_ends_on_the_gauge_of_the_page);
  RUN_TEST(test_the_status_line_changes_cleanly);
  RUN_TEST(test_a_break_does_not_make_it_jump);
  RUN_TEST(test_the_clock_may_wrap_around);
  RUN_TEST(test_stop_and_start_again);
  return UNITY_END();
}
