// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The menu that turning the knob opens on the screen (pure C++, zero Arduino dependencies).
 *
 * It only knows its lists and where the user is. The caller does what turn() and press() ask for, and shows the lines.
 */

#pragma once

#include <stdint.h>

namespace orbitscan {

enum MenuItem : uint8_t {
  MENU_NONE,
  MENU_BACK,  // First line of every list: leaves it, or says no to a question
  MENU_YES,
  MENU_SCAN,
  MENU_START_SCAN,
  MENU_PHOTOS,
  MENU_MOVE,
  MENU_TABLE,
  MENU_ARM,
  MENU_GO_TO_START,
  MENU_LIGHT,
  MENU_SCREEN,
  MENU_BRIGHTNESS,
  MENU_DARK_AFTER,
  MENU_PRIVACY,
  MENU_REVERSE_KNOB,
  MENU_RIG,
  MENU_REVERSE_ARM,
  MENU_WIFI_SETUP,
  MENU_RESTART,
  MENU_ABOUT,
  MENU_ADDRESS,
  MENU_NETWORK,
  MENU_SIGNAL,
  MENU_SOFTWARE
};

enum MenuKind : uint8_t {
  MENU_OPENS,  // Pressing opens a list
  MENU_DOES,   // Pressing does it at once
  MENU_ASKS,   // Pressing asks first, and only "Yes" does it
  MENU_SETS    // Pressing starts to change the value by turning, pressing again keeps it
};

struct MenuLine {
  MenuItem item;
  MenuItem list;      // The list or question this line is in, or MENU_NONE for the first list
  MenuKind kind;
  const char* label;  // At most 15 letters
};

class RigMenu {
 public:
  void open(uint32_t nowMs);
  void close();
  void closeIfForgotten(uint32_t nowMs);
  bool isOpen() const { return m_open; }

  // Both return what has to be done now, or MENU_NONE. For turn() that is the value to change by that many clicks.
  MenuItem turn(int clicks, uint32_t nowMs);
  MenuItem press(uint32_t nowMs);

  void leaveOut(MenuItem item, bool out);  // For what this rig does not have

  MenuItem list() const { return m_list; }  // The list or question that is open, MENU_NONE for the first one
  const char* title() const;
  bool asking() const;
  bool setting() const { return m_setting; }  // The value of the chosen line is being changed
  int count() const;
  int chosen() const { return m_chosen; }
  const MenuLine& line(int index) const;

 private:
  static constexpr uint32_t FORGOTTEN_MS = 60000;

  void enter(MenuItem list);
  void leave();
  int indexOf(MenuItem item) const;

  bool m_open = false;
  bool m_setting = false;
  MenuItem m_list = MENU_NONE;
  int m_chosen = 0;
  uint32_t m_usedMs = 0;
  uint32_t m_leftOut = 0;  // One bit per item
};

}  // namespace orbitscan
