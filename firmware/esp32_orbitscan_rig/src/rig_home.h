// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * What can be chosen on the main page of the rig's screen (pure C++, zero Arduino dependencies).
 *
 * Turning the knob only moves the highlight, and pressing it only does what is highlighted. What there is to choose
 * depends on what the rig is doing: while it moves or scans, that is the stop button.
 */

#pragma once

#include <stdint.h>

namespace orbitscan {

enum HomeItem : uint8_t {
  HOME_NOTHING,
  HOME_DETAILS,     // The box with the Wi-Fi details, to show or hide them
  HOME_START_SCAN,
  HOME_NEXT_RING,   // The arm is moved by hand, and the scan goes on when it is at its new angle
  HOME_STOP,
  HOME_SHOW_CODE,   // For joining the setup Wi-Fi of the rig with a phone
  HOME_MENU
};

struct HomeSituation {
  bool moving = false;       // A motor moves, or is about to
  bool stopped = false;      // The page says that everything has been stopped
  bool waitsForArm = false;  // A scan waits until someone has moved the arm
  bool busy = false;         // A scan is running
  bool message = false;      // Something else to read, while nothing can be done
  bool setup = false;        // The rig has its own Wi-Fi, for setting it up
  bool online = false;
  bool detailsHide = false;  // Privacy mode, so there is something to show or hide
  bool turns = false;        // The knob can be turned, so there can be more than one choice

  // Nothing is going on, so the menu can cover the page
  bool isFree() const { return !moving && !stopped && !waitsForArm && !busy && !message; }
};

struct HomeItems {
  HomeItem box = HOME_NOTHING;     // The box with the Wi-Fi details
  HomeItem first = HOME_NOTHING;   // The buttons below it
  HomeItem second = HOME_NOTHING;

  HomeItems() {}
  HomeItems(HomeItem inBox, HomeItem firstButton, HomeItem secondButton)
      : box(inBox), first(firstButton), second(secondButton) {}
  bool has(HomeItem item) const { return item != HOME_NOTHING && (item == box || item == first || item == second); }
};

HomeItems homeItemsFor(const HomeSituation& now);

class RigHome {
 public:
  // To be called whenever something may have changed. The highlight stays where the user has put it, as long as that
  // choice is still there and the knob is in use. Otherwise it goes back to the first button.
  void offer(const HomeItems& items, uint32_t nowMs);
  void turn(int clicks, uint32_t nowMs);
  void choose(HomeItem item, uint32_t nowMs);

  const HomeItems& items() const { return m_items; }
  HomeItem chosen() const { return m_chosen; }

 private:
  static constexpr uint32_t FORGOTTEN_MS = 60000;

  HomeItems m_items;
  HomeItem m_chosen = HOME_NOTHING;
  bool m_byUser = false;  // The user has put the highlight there
  uint32_t m_usedMs = 0;
};

}  // namespace orbitscan
