// SPDX-License-Identifier: AGPL-3.0-or-later
/** Host tests for the menu on the screen. */
#include <unity.h>

#include <cstring>
#include <set>

#include "rig_menu.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

namespace {

bool showing(const RigMenu& menu, const char* title) { return menu.isOpen() && strcmp(menu.title(), title) == 0; }
bool on(const RigMenu& menu, const char* label) { return strcmp(menu.line(menu.chosen()).label, label) == 0; }

// Turns to the line with this label
void turnTo(RigMenu& menu, const char* label) {
  menu.turn(-100, 0);
  while (!on(menu, label) && menu.chosen() < menu.count() - 1) menu.turn(1, 0);
}

// Goes there and presses
MenuItem choose(RigMenu& menu, const char* label) {
  turnTo(menu, label);
  return on(menu, label) ? menu.press(0) : MENU_NONE;
}

void visit(RigMenu& menu, std::set<int>& seen) {
  TEST_ASSERT_TRUE(menu.count() >= 2 && menu.count() <= 7);  // As many lines as the screens library can take
  TEST_ASSERT_TRUE(strlen(menu.title()) <= 14);              // A question mark is added to some
  const int start = menu.chosen();
  const MenuItem list = menu.list();
  for (int i = 0; i < menu.count(); i++) {
    const MenuLine line = menu.line(i);
    TEST_ASSERT_TRUE(strlen(line.label) >= 2 && strlen(line.label) <= 15);
    TEST_ASSERT_TRUE((line.item == MENU_BACK) == (i == 0));
    if (line.item == MENU_BACK || line.item == MENU_YES) continue;
    TEST_ASSERT_TRUE(seen.insert(line.item).second);  // Only in one place
    if (line.kind != MENU_OPENS && line.kind != MENU_ASKS) continue;
    menu.turn(i - menu.chosen(), 0);
    TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.press(0));
    TEST_ASSERT_EQUAL_INT(line.item, menu.list());
    visit(menu, seen);
    menu.turn(-100, 0);
    TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.press(0));
    TEST_ASSERT_TRUE(menu.isOpen() && menu.list() == list && menu.chosen() == i);  // Back where it came from
  }
  menu.turn(start - menu.chosen(), 0);
}

}  // namespace

static void test_every_line_can_be_reached_and_left() {
  RigMenu menu;
  menu.open(0);
  std::set<int> seen;
  visit(menu, seen);
  TEST_ASSERT_EQUAL_INT(MENU_RESTART - MENU_PHOTOS + 1, static_cast<int>(seen.size()));
}

static void test_opening_and_closing() {
  RigMenu menu;
  TEST_ASSERT_FALSE(menu.isOpen());
  TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.press(0));
  TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.turn(1, 0));
  TEST_ASSERT_FALSE(menu.isOpen());
  menu.open(0);
  TEST_ASSERT_TRUE(showing(menu, "Menu") && on(menu, "Photos"));
  choose(menu, "Close");
  TEST_ASSERT_FALSE(menu.isOpen());

  // It always opens at the start, wherever it was closed
  menu.open(0);
  choose(menu, "Screen");
  choose(menu, "Brightness");
  menu.close();
  menu.open(0);
  TEST_ASSERT_TRUE(showing(menu, "Menu") && on(menu, "Photos") && !menu.setting());
}

static void test_turning_stops_at_the_ends() {
  RigMenu menu;
  menu.open(0);
  menu.turn(-5, 0);
  TEST_ASSERT_TRUE(on(menu, "Close"));
  menu.turn(100, 0);
  TEST_ASSERT_TRUE(on(menu, "Rig"));
  menu.turn(-1, 0);
  TEST_ASSERT_TRUE(on(menu, "Screen"));
}

static void test_a_value_is_changed_by_turning() {
  RigMenu menu;
  menu.open(0);
  choose(menu, "Move");
  TEST_ASSERT_EQUAL_INT(MENU_NONE, choose(menu, "Turn table"));
  TEST_ASSERT_TRUE(menu.setting() && showing(menu, "Move"));
  TEST_ASSERT_EQUAL_INT(MENU_TABLE, menu.turn(3, 0));
  TEST_ASSERT_EQUAL_INT(MENU_TABLE, menu.turn(-1, 0));
  TEST_ASSERT_TRUE(on(menu, "Turn table"));
  TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.press(0));
  TEST_ASSERT_TRUE(!menu.setting() && on(menu, "Turn table"));
  TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.turn(1, 0));
  TEST_ASSERT_TRUE(on(menu, "Tilt arm"));
}

static void test_things_that_happen_at_once() {
  RigMenu menu;
  menu.open(0);
  TEST_ASSERT_EQUAL_INT(MENU_LIGHT, choose(menu, "Light"));
  TEST_ASSERT_EQUAL_INT(MENU_LIGHT, menu.press(0));  // The menu stays where it is
  TEST_ASSERT_EQUAL_INT(MENU_PAIR_PHONE, choose(menu, "Pair phone"));
}

static void test_a_question_needs_a_yes() {
  struct Question { const char* list; const char* label; MenuItem item; };
  for (Question q : {Question{"Move", "Reverse arm", MENU_REVERSE_ARM}, Question{"Rig", "Wi-Fi setup", MENU_WIFI_SETUP},
                     Question{"Rig", "Restart", MENU_RESTART}}) {
    RigMenu menu;
    menu.open(0);
    choose(menu, q.list);
    TEST_ASSERT_EQUAL_INT(MENU_NONE, choose(menu, q.label));
    TEST_ASSERT_TRUE(menu.asking() && showing(menu, q.label) && on(menu, "No"));

    // Pressing again without turning says no, however often
    TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.press(0));
    TEST_ASSERT_TRUE(!menu.asking() && showing(menu, q.list) && on(menu, q.label));
    for (int i = 0; i < 10; i++) TEST_ASSERT_EQUAL_INT(MENU_NONE, menu.press(0));

    TEST_ASSERT_TRUE(showing(menu, q.list));
    menu.press(0);
    menu.turn(1, 0);
    TEST_ASSERT_TRUE(on(menu, "Yes"));
    TEST_ASSERT_EQUAL_INT(q.item, menu.press(0));
    TEST_ASSERT_TRUE(showing(menu, q.list) && on(menu, q.label));
  }
}

static void test_a_forgotten_menu_closes() {
  for (uint32_t start : {0U, 0xFFFFFFFFU - 70000U, 0xFFFFFFFFU - 100U}) {  // Also across the wrap-around of the clock
    RigMenu menu;
    menu.open(start);
    menu.closeIfForgotten(start + 59999);
    TEST_ASSERT_TRUE(menu.isOpen());
    menu.turn(1, start + 59999);
    menu.closeIfForgotten(start + 60001);
    menu.press(start + 100000);
    menu.closeIfForgotten(start + 159999);
    TEST_ASSERT_TRUE(menu.isOpen());
    menu.closeIfForgotten(start + 160000);
    TEST_ASSERT_FALSE(menu.isOpen());
  }
}

static void test_what_the_rig_does_not_have_is_left_out() {
  RigMenu menu;
  menu.leaveOut(MENU_REVERSE_ARM, true);
  menu.open(0);
  choose(menu, "Move");
  TEST_ASSERT_EQUAL_INT(4, menu.count());
  menu.turn(100, 0);
  TEST_ASSERT_TRUE(on(menu, "Go to start"));
  menu.leaveOut(MENU_REVERSE_ARM, true);  // No change
  TEST_ASSERT_TRUE(menu.isOpen());
  menu.leaveOut(MENU_REVERSE_ARM, false);  // Now a press could hit another line than the one on the screen
  TEST_ASSERT_FALSE(menu.isOpen());
  menu.open(0);
  choose(menu, "Move");
  menu.turn(100, 0);
  TEST_ASSERT_TRUE(on(menu, "Reverse arm") && menu.count() == 5);
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_every_line_can_be_reached_and_left);
  RUN_TEST(test_opening_and_closing);
  RUN_TEST(test_turning_stops_at_the_ends);
  RUN_TEST(test_a_value_is_changed_by_turning);
  RUN_TEST(test_things_that_happen_at_once);
  RUN_TEST(test_a_question_needs_a_yes);
  RUN_TEST(test_a_forgotten_menu_closes);
  RUN_TEST(test_what_the_rig_does_not_have_is_left_out);
  return UNITY_END();
}
