// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Privacy mode of the rig's displays (pure C++, zero Arduino dependencies).
 *
 * With privacy mode on, the displays leave out the Wi-Fi name, the address and the name of the rig, so the rig can be
 * filmed or stand in a shared room. They are shown for a short time when someone asks for them at the rig.
 */

#pragma once

#include <stdint.h>

namespace orbitscan {

class DisplayPrivacy {
 public:
  void setEnabled(bool on);  // Also hides details that are being shown
  bool enabled() const { return m_enabled; }

  void show(uint32_t nowMs, uint32_t forMs);
  bool hide();  // Returns true when the details were being shown

  bool hides(uint32_t nowMs);   // True while the details must not be visible
  bool shows(uint32_t nowMs);   // True while they are visible for a limited time
  int timeLeft(uint32_t nowMs);  // 1000 down to 0 while shows(), otherwise -1

 private:
  bool m_enabled = true;
  bool m_showing = false;
  uint32_t m_sinceMs = 0;
  uint32_t m_forMs = 0;
};

}  // namespace orbitscan
