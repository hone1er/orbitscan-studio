// SPDX-License-Identifier: AGPL-3.0-or-later
/** Host tests for the privacy mode of the displays and for the presses of the knob. */
#include <unity.h>

#include <vector>

#include "display_privacy.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

namespace {

constexpr uint32_t SHORT_MAX = 1200, HOLD = 1500, GAP = 400;

// Presses the knob for the given times, one after the other: down, up, down, up, ... and lists what was reported
std::vector<int> press(const std::vector<uint32_t>& times, bool twoMatters, uint32_t start = 0) {
  KnobReader knob(SHORT_MAX, HOLD, GAP);
  std::vector<int> seen;
  uint32_t now = start;
  bool down = true;
  for (uint32_t time : times) {
    for (uint32_t i = 0; i < time; i += 5, now += 5) {
      const KnobPress p = knob.update(down, now, twoMatters);
      if (p != KNOB_NONE) seen.push_back(p);
    }
    down = !down;
  }
  return seen;
}

using Presses = std::vector<int>;

}  // namespace

static void test_details_are_hidden_unless_asked_for() {
  DisplayPrivacy privacy;
  TEST_ASSERT_TRUE(privacy.enabled());
  TEST_ASSERT_TRUE(privacy.hides(0));
  TEST_ASSERT_FALSE(privacy.shows(0));
  TEST_ASSERT_EQUAL_INT(-1, privacy.timeLeft(0));
  TEST_ASSERT_FALSE(privacy.hide());
}

static void test_details_are_shown_for_a_limited_time() {
  for (uint32_t start : {0U, 5000U, 0xFFFFFFFFU - 3000U}) {  // Also across the wrap-around of the clock
    DisplayPrivacy privacy;
    privacy.show(start, 20000);
    TEST_ASSERT_FALSE(privacy.hides(start));
    TEST_ASSERT_EQUAL_INT(1000, privacy.timeLeft(start));
    TEST_ASSERT_EQUAL_INT(500, privacy.timeLeft(start + 10000));
    TEST_ASSERT_FALSE(privacy.hides(start + 19999));
    TEST_ASSERT_TRUE(privacy.hides(start + 20000));
    TEST_ASSERT_EQUAL_INT(-1, privacy.timeLeft(start + 20000));
    TEST_ASSERT_TRUE(privacy.hides(start + 100));  // Over is over, whatever the clock says later
  }
}

static void test_details_can_be_hidden_early() {
  DisplayPrivacy privacy;
  privacy.show(100, 20000);
  TEST_ASSERT_TRUE(privacy.hide());
  TEST_ASSERT_TRUE(privacy.hides(200));
  privacy.show(300, 20000);
  privacy.setEnabled(true);  // Saving the setting again must not leave them visible
  TEST_ASSERT_TRUE(privacy.hides(400));
}

static void test_without_privacy_mode_nothing_is_hidden() {
  DisplayPrivacy privacy;
  privacy.setEnabled(false);
  TEST_ASSERT_FALSE(privacy.hides(0));
  privacy.show(0, 20000);
  TEST_ASSERT_FALSE(privacy.shows(1));  // No bar that counts down
  TEST_ASSERT_EQUAL_INT(-1, privacy.timeLeft(1));
  privacy.setEnabled(true);
  TEST_ASSERT_TRUE(privacy.hides(2));
}

static void test_one_press() {
  TEST_ASSERT_TRUE(press({200, 10}, false) == Presses({KNOB_ONCE}));  // At once
  TEST_ASSERT_TRUE(press({200, 300}, true) == Presses());             // Waits for a second press
  TEST_ASSERT_TRUE(press({200, 500}, true) == Presses({KNOB_ONCE}));
  TEST_ASSERT_TRUE(press({200, 450, 200, 600}, true) == Presses({KNOB_ONCE, KNOB_ONCE}));  // Too slow for two
  TEST_ASSERT_TRUE(press({200, 100, 200, 100}, false) == Presses({KNOB_ONCE, KNOB_ONCE}));
}

static void test_two_quick_presses() {
  TEST_ASSERT_TRUE(press({200, 200, 200, 1000}, true) == Presses({KNOB_TWICE}));
  TEST_ASSERT_TRUE(press({200, 390, 600, 1000}, true) == Presses({KNOB_TWICE}));  // The second one may be slower
  TEST_ASSERT_TRUE(press({100, 100, 100, 100, 100, 1000}, true) == Presses({KNOB_TWICE, KNOB_ONCE}));
  TEST_ASSERT_TRUE(press({200, 200, 200, 1000}, true, 0xFFFFFFFFU - 300U) == Presses({KNOB_TWICE}));
}

static void test_holding_is_reported_while_the_knob_is_down() {
  TEST_ASSERT_TRUE(press({1495}, true) == Presses());
  TEST_ASSERT_TRUE(press({1505}, true) == Presses({KNOB_HOLD}));
  TEST_ASSERT_TRUE(press({6000, 1000}, true) == Presses({KNOB_HOLD}));       // Only once, and nothing on release
  TEST_ASSERT_TRUE(press({200, 200, 2000, 1000}, true) == Presses({KNOB_HOLD}));  // Stops, does not start as well
  TEST_ASSERT_TRUE(press({1300, 1000}, true) == Presses());                  // Neither short nor long
}

static void test_length_of_the_press() {
  KnobReader knob(SHORT_MAX, HOLD, GAP);
  knob.update(true, 1000, false);
  TEST_ASSERT_EQUAL_INT(KNOB_ONCE, knob.update(false, 1250, false));
  TEST_ASSERT_EQUAL_INT(250, knob.heldMs());
  knob.update(true, 2000, false);
  TEST_ASSERT_EQUAL_INT(KNOB_HOLD, knob.update(true, 3600, false));
  TEST_ASSERT_EQUAL_INT(1600, knob.heldMs());
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_details_are_hidden_unless_asked_for);
  RUN_TEST(test_details_are_shown_for_a_limited_time);
  RUN_TEST(test_details_can_be_hidden_early);
  RUN_TEST(test_without_privacy_mode_nothing_is_hidden);
  RUN_TEST(test_one_press);
  RUN_TEST(test_two_quick_presses);
  RUN_TEST(test_holding_is_reported_while_the_knob_is_down);
  RUN_TEST(test_length_of_the_press);
  return UNITY_END();
}
