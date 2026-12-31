// SPDX-License-Identifier: AGPL-3.0-or-later
/** Host tests for the privacy mode of the displays. */
#include <unity.h>

#include <initializer_list>

#include "display_privacy.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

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

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_details_are_hidden_unless_asked_for);
  RUN_TEST(test_details_are_shown_for_a_limited_time);
  RUN_TEST(test_details_can_be_hidden_early);
  RUN_TEST(test_without_privacy_mode_nothing_is_hidden);
  return UNITY_END();
}
