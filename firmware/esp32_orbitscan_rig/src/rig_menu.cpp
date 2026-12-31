// SPDX-License-Identifier: AGPL-3.0-or-later
#include "rig_menu.h"

namespace orbitscan {

namespace {

constexpr MenuLine LINES[] = {
    {MENU_SCAN, MENU_NONE, MENU_OPENS, "Scan"},
    {MENU_START_SCAN, MENU_SCAN, MENU_DOES, "Start scan"},
    {MENU_PHOTOS, MENU_SCAN, MENU_SETS, "Photos"},
    {MENU_MOVE, MENU_NONE, MENU_OPENS, "Move"},
    {MENU_TABLE, MENU_MOVE, MENU_SETS, "Turn table"},
    {MENU_ARM, MENU_MOVE, MENU_SETS, "Tilt arm"},
    {MENU_GO_TO_START, MENU_MOVE, MENU_DOES, "Go to start"},
    {MENU_LIGHT, MENU_NONE, MENU_DOES, "Light"},
    {MENU_SCREEN, MENU_NONE, MENU_OPENS, "Screen"},
    {MENU_BRIGHTNESS, MENU_SCREEN, MENU_SETS, "Brightness"},
    {MENU_DARK_AFTER, MENU_SCREEN, MENU_SETS, "Dark after"},
    {MENU_PRIVACY, MENU_SCREEN, MENU_DOES, "Privacy"},
    {MENU_REVERSE_KNOB, MENU_SCREEN, MENU_DOES, "Reverse knob"},
    {MENU_RIG, MENU_NONE, MENU_OPENS, "Rig"},
    {MENU_REVERSE_ARM, MENU_RIG, MENU_ASKS, "Reverse arm"},
    {MENU_WIFI_SETUP, MENU_RIG, MENU_ASKS, "Wi-Fi setup"},
    {MENU_RESTART, MENU_RIG, MENU_ASKS, "Restart"},
    {MENU_ABOUT, MENU_NONE, MENU_OPENS, "About"},
    {MENU_ADDRESS, MENU_ABOUT, MENU_DOES, "Address"},
    {MENU_NETWORK, MENU_ABOUT, MENU_DOES, "Wi-Fi"},
    {MENU_SIGNAL, MENU_ABOUT, MENU_DOES, "Signal"},
    {MENU_SOFTWARE, MENU_ABOUT, MENU_DOES, "Software"},
};

constexpr MenuLine CLOSE = {MENU_BACK, MENU_NONE, MENU_DOES, "Close"};
constexpr MenuLine BACK = {MENU_BACK, MENU_NONE, MENU_DOES, "Back"};
constexpr MenuLine NO = {MENU_BACK, MENU_NONE, MENU_DOES, "No"};
constexpr MenuLine YES = {MENU_YES, MENU_NONE, MENU_DOES, "Yes"};

const MenuLine* find(MenuItem item) {
  for (const MenuLine& line : LINES) {
    if (line.item == item) return &line;
  }
  return nullptr;
}

}  // namespace

void RigMenu::open(uint32_t nowMs) {
  m_open = true;
  m_usedMs = nowMs;
  enter(MENU_NONE);
}

void RigMenu::close() {
  m_open = false;
  m_setting = false;
}

void RigMenu::closeIfForgotten(uint32_t nowMs) {
  if (m_open && nowMs - m_usedMs >= FORGOTTEN_MS) close();
}

MenuItem RigMenu::turn(int clicks, uint32_t nowMs) {
  if (!m_open) return MENU_NONE;
  m_usedMs = nowMs;
  if (m_setting) return line(m_chosen).item;
  const int last = count() - 1;
  m_chosen += clicks;
  if (m_chosen < 0) m_chosen = 0;
  if (m_chosen > last) m_chosen = last;
  return MENU_NONE;
}

MenuItem RigMenu::press(uint32_t nowMs) {
  if (!m_open) return MENU_NONE;
  m_usedMs = nowMs;
  if (m_setting) {
    m_setting = false;
    return MENU_NONE;
  }
  const MenuLine& pressed = line(m_chosen);
  if (pressed.item == MENU_BACK || pressed.item == MENU_YES) {
    const MenuItem answered = m_list;
    leave();
    return pressed.item == MENU_YES ? answered : MENU_NONE;
  }
  if (pressed.kind == MENU_DOES) return pressed.item;
  if (pressed.kind == MENU_SETS) {
    m_setting = true;
  } else {
    enter(pressed.item);
  }
  return MENU_NONE;
}

void RigMenu::leaveOut(MenuItem item, bool out) {
  const uint32_t before = m_leftOut;
  const uint32_t bit = 1UL << item;
  m_leftOut = out ? (m_leftOut | bit) : (m_leftOut & ~bit);
  if (m_leftOut != before) close();  // The lines have moved
}

const char* RigMenu::title() const { return m_list == MENU_NONE ? "Menu" : find(m_list)->label; }

bool RigMenu::asking() const { return m_list != MENU_NONE && find(m_list)->kind == MENU_ASKS; }

int RigMenu::count() const {
  if (asking()) return 2;
  int lines = 1;
  for (const MenuLine& line : LINES) {
    if (line.list == m_list && !(m_leftOut & (1UL << line.item))) lines++;
  }
  return lines;
}

const MenuLine& RigMenu::line(int index) const {
  if (asking()) return index == 0 ? NO : YES;
  for (const MenuLine& line : LINES) {
    if (index <= 0) break;
    if (line.list == m_list && !(m_leftOut & (1UL << line.item)) && --index == 0) return line;
  }
  return m_list == MENU_NONE ? CLOSE : BACK;
}

void RigMenu::enter(MenuItem list) {
  m_list = list;
  m_setting = false;
  m_chosen = asking() ? 0 : 1;  // A question starts on "No"
}

void RigMenu::leave() {
  if (m_list == MENU_NONE) {
    close();
    return;
  }
  const MenuItem from = m_list;
  m_list = find(from)->list;
  m_chosen = indexOf(from);
}

int RigMenu::indexOf(MenuItem item) const {
  for (int i = count() - 1; i > 0; i--) {
    if (line(i).item == item) return i;
  }
  return 0;
}

}  // namespace orbitscan
