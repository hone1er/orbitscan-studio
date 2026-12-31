// SPDX-License-Identifier: AGPL-3.0-or-later
/** Host tests for what can be chosen on the main page of the rig's screen. */
#include <unity.h>

#include <initializer_list>

#include "rig_home.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

namespace {

HomeSituation ready() {
  HomeSituation now;
  now.online = now.detailsHide = now.turns = true;
  return now;
}

bool offers(const HomeSituation& now, HomeItem box, HomeItem first, HomeItem second) {
  const HomeItems items = homeItemsFor(now);
  return items.box == box && items.first == first && items.second == second;
}

}  // namespace

static void test_what_there_is_to_choose() {
  HomeSituation now = ready();
  TEST_ASSERT_TRUE(offers(now, HOME_DETAILS, HOME_START_SCAN, HOME_MENU));
  now.detailsHide = false;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_START_SCAN, HOME_MENU));

  now = ready();
  now.online = false;
  TEST_ASSERT_TRUE(offers(now, HOME_DETAILS, HOME_MENU, HOME_NOTHING));
  now.setup = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_SHOW_CODE, HOME_MENU));

  now = ready();
  now.busy = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_STOP, HOME_NOTHING));
  now.waitsForArm = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_NEXT_RING, HOME_STOP));
  now.stopped = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_NOTHING, HOME_NOTHING));

  now = ready();
  now.message = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_NOTHING, HOME_NOTHING));
}

static void test_a_button_that_nobody_can_turn_has_one_choice() {
  HomeSituation now = ready();
  now.turns = false;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_START_SCAN, HOME_NOTHING));
  now.busy = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_STOP, HOME_NOTHING));
  now.waitsForArm = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_NEXT_RING, HOME_NOTHING));
  now = HomeSituation();
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_NOTHING, HOME_NOTHING));
  now.setup = true;
  TEST_ASSERT_TRUE(offers(now, HOME_NOTHING, HOME_SHOW_CODE, HOME_NOTHING));
}

static void test_in_every_situation() {
  for (int bits = 0; bits < 512; bits++) {
    HomeSituation now;
    now.moving = bits & 1;
    now.stopped = bits & 2;
    now.waitsForArm = bits & 4;
    now.busy = bits & 8;
    now.message = bits & 16;
    now.setup = bits & 32;
    now.online = bits & 64;
    now.detailsHide = bits & 128;
    now.turns = bits & 256;
    const HomeItems items = homeItemsFor(now);
    RigHome home;
    home.offer(items, 0);

    if (now.moving) TEST_ASSERT_TRUE(home.chosen() == HOME_STOP && items.box == HOME_NOTHING && items.second == HOME_NOTHING);
    if (items.has(HOME_MENU)) TEST_ASSERT_TRUE(now.isFree() && now.turns);
    if (items.has(HOME_START_SCAN)) TEST_ASSERT_TRUE(now.isFree() && now.online && !now.setup);
    if (items.has(HOME_NEXT_RING)) TEST_ASSERT_TRUE(now.waitsForArm && !now.stopped);
    if (items.has(HOME_DETAILS)) TEST_ASSERT_TRUE(now.detailsHide && now.turns && !now.setup);
    if (!now.turns) TEST_ASSERT_TRUE(items.box == HOME_NOTHING && items.second == HOME_NOTHING);
    if (items.second != HOME_NOTHING) TEST_ASSERT_TRUE(items.first != HOME_NOTHING);
    const bool nothing = items.box == HOME_NOTHING && items.first == HOME_NOTHING;
    TEST_ASSERT_TRUE(nothing ? home.chosen() == HOME_NOTHING : items.has(home.chosen()));  // Always one highlight
    TEST_ASSERT_FALSE(items.has(HOME_NOTHING));
  }
}

static void test_turning_moves_the_highlight() {
  RigHome home;
  home.turn(1, 0);  // Nothing is there yet
  TEST_ASSERT_EQUAL_INT(HOME_NOTHING, home.chosen());
  home.offer(homeItemsFor(ready()), 0);
  TEST_ASSERT_EQUAL_INT(HOME_START_SCAN, home.chosen());
  home.turn(1, 0);
  TEST_ASSERT_EQUAL_INT(HOME_MENU, home.chosen());
  home.turn(5, 0);
  TEST_ASSERT_EQUAL_INT(HOME_MENU, home.chosen());  // It does not go round
  home.turn(-1, 0);
  TEST_ASSERT_EQUAL_INT(HOME_START_SCAN, home.chosen());
  home.turn(-1, 0);
  TEST_ASSERT_EQUAL_INT(HOME_DETAILS, home.chosen());
  home.turn(-7, 0);
  TEST_ASSERT_EQUAL_INT(HOME_DETAILS, home.chosen());
  home.turn(2, 0);
  TEST_ASSERT_EQUAL_INT(HOME_MENU, home.chosen());

  // Without the box there is nothing above the first button
  HomeSituation open = ready();
  open.detailsHide = false;
  home.offer(homeItemsFor(open), 0);
  home.turn(-7, 0);
  TEST_ASSERT_EQUAL_INT(HOME_START_SCAN, home.chosen());
}

static void test_the_highlight_stays_where_the_user_put_it() {
  const HomeItems free = homeItemsFor(ready());
  for (uint32_t start : {0U, 0xFFFFFFFFU - 30000U}) {  // Also across the wrap-around of the clock
    RigHome home;
    home.offer(free, start);
    home.turn(1, start);
    home.offer(free, start + 59999);
    TEST_ASSERT_EQUAL_INT(HOME_MENU, home.chosen());
    home.offer(free, start + 60000);  // Forgotten, so the next user finds it as always
    TEST_ASSERT_EQUAL_INT(HOME_START_SCAN, home.chosen());
  }

  RigHome home;
  home.offer(free, 0);
  home.turn(1, 0);
  HomeSituation other = ready();
  other.online = false;
  home.offer(homeItemsFor(other), 10);
  TEST_ASSERT_EQUAL_INT(HOME_MENU, home.chosen());  // It is still there, in another place
  home.offer(free, 20);
  TEST_ASSERT_EQUAL_INT(HOME_MENU, home.chosen());

  // Not back to where it was once the page had something else in between
  other.moving = true;
  home.offer(homeItemsFor(other), 30);
  TEST_ASSERT_EQUAL_INT(HOME_STOP, home.chosen());
  home.offer(free, 40);
  TEST_ASSERT_EQUAL_INT(HOME_START_SCAN, home.chosen());
}

static void test_only_what_is_there_can_be_highlighted() {
  RigHome home;
  home.offer(homeItemsFor(ready()), 0);
  home.choose(HOME_STOP, 0);
  TEST_ASSERT_EQUAL_INT(HOME_START_SCAN, home.chosen());
  home.choose(HOME_NOTHING, 0);
  TEST_ASSERT_EQUAL_INT(HOME_START_SCAN, home.chosen());
  home.choose(HOME_MENU, 0);
  TEST_ASSERT_EQUAL_INT(HOME_MENU, home.chosen());
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_what_there_is_to_choose);
  RUN_TEST(test_a_button_that_nobody_can_turn_has_one_choice);
  RUN_TEST(test_in_every_situation);
  RUN_TEST(test_turning_moves_the_highlight);
  RUN_TEST(test_the_highlight_stays_where_the_user_put_it);
  RUN_TEST(test_only_what_is_there_can_be_highlighted);
  return UNITY_END();
}
