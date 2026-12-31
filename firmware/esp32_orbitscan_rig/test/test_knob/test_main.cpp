// SPDX-License-Identifier: AGPL-3.0-or-later
/** Host tests for pressing and turning the knob. */
#include <unity.h>

#include <vector>

#include "knob.h"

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

// Clicks after each group of changes, with 5 ms between the groups
std::vector<int> turn(const std::vector<int>& counts) {
  KnobTurns turns;
  std::vector<int> seen;
  uint32_t now = 0xFFFFFFFFU - 7U;  // The clock wraps around on the way
  for (int c : counts) seen.push_back(turns.update(c, now += 5));
  return seen;
}

using Clicks = std::vector<int>;

}  // namespace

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

static void test_a_stop_forgets_the_presses_before_it() {
  KnobReader knob(SHORT_MAX, HOLD, GAP);
  knob.update(true, 0, true);
  knob.update(false, 100, true);
  knob.forget();  // It was waiting for a second press
  TEST_ASSERT_EQUAL_INT(KNOB_NONE, knob.update(false, 600, true));
  knob.update(true, 1000, true);
  knob.forget();  // The knob is still down
  TEST_ASSERT_EQUAL_INT(KNOB_NONE, knob.update(false, 1100, true));
  TEST_ASSERT_EQUAL_INT(KNOB_NONE, knob.update(false, 1600, true));
  knob.update(true, 2000, true);
  knob.forget();
  TEST_ASSERT_EQUAL_INT(KNOB_HOLD, knob.update(true, 3500, true));  // Something may move again by now
  knob.update(false, 3600, true);
  knob.update(true, 4000, false);
  TEST_ASSERT_EQUAL_INT(KNOB_ONCE, knob.update(false, 4100, false));
}

static void test_the_second_press_stands_alone_when_two_mean_nothing_any_more() {
  KnobReader knob(SHORT_MAX, HOLD, GAP);
  knob.update(true, 0, true);
  knob.update(false, 100, true);
  knob.update(true, 200, false);  // The menu has opened meanwhile
  TEST_ASSERT_EQUAL_INT(KNOB_ONCE, knob.update(false, 300, false));
  TEST_ASSERT_EQUAL_INT(KNOB_NONE, knob.update(false, 900, false));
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

static void test_one_click_is_four_changes() {
  TEST_ASSERT_TRUE(turn({1, 1, 1, 1, 0}) == Clicks({0, 0, 1, 0, 0}));
  TEST_ASSERT_TRUE(turn({-1, -1, -1, -1, 0}) == Clicks({0, 0, -1, 0, 0}));
  TEST_ASSERT_TRUE(turn({4, 4, -4, -4}) == Clicks({1, 1, -1, -1}));
  TEST_ASSERT_TRUE(turn({40, -80, 40}) == Clicks({10, -20, 10}));  // Counted while the main loop was busy
}

static void test_a_shaky_contact_does_not_click_back_and_forth() {
  // Rests on the edge of the third change, and then of the fourth
  TEST_ASSERT_TRUE(turn({3, -1, 1, -1, 1}) == Clicks({1, 0, 0, 0, 0}));
  TEST_ASSERT_TRUE(turn({4, -1, 1, -1, 1}) == Clicks({1, 0, 0, 0, 0}));
}

static void test_a_touch_without_a_click_is_forgotten() {
  KnobTurns turns;
  uint32_t now = 1000;
  for (int i = 0; i < 20; i++) {  // Many small touches, always the same way
    TEST_ASSERT_EQUAL_INT(0, turns.update(2, now));
    for (int wait = 0; wait < 70; wait++) TEST_ASSERT_EQUAL_INT(0, turns.update(0, now += 5));
  }
  TEST_ASSERT_EQUAL_INT(1, turns.update(4, now));
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_one_press);
  RUN_TEST(test_two_quick_presses);
  RUN_TEST(test_holding_is_reported_while_the_knob_is_down);
  RUN_TEST(test_a_stop_forgets_the_presses_before_it);
  RUN_TEST(test_the_second_press_stands_alone_when_two_mean_nothing_any_more);
  RUN_TEST(test_length_of_the_press);
  RUN_TEST(test_one_click_is_four_changes);
  RUN_TEST(test_a_shaky_contact_does_not_click_back_and_forth);
  RUN_TEST(test_a_touch_without_a_click_is_forgotten);
  return UNITY_END();
}
