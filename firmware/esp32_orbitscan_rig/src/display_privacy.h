// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Privacy mode of the rig's displays, and the knob presses that control it (pure C++, zero Arduino dependencies).
 *
 * With privacy mode on, the displays leave out the Wi-Fi name, the address, the setup password and the name of
 * the rig, so the rig can be filmed or stand in a shared room. Two quick presses show them for a short time.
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

enum KnobPress : uint8_t { KNOB_NONE, KNOB_ONCE, KNOB_TWICE, KNOB_HOLD };

// Tells one press, two quick presses and holding apart. The contact must already be debounced.
class KnobReader {
 public:
  KnobReader(uint32_t shortMaxMs, uint32_t holdMs, uint32_t gapMs)
      : m_shortMaxMs(shortMaxMs), m_holdMs(holdMs), m_gapMs(gapMs) {}

  // A single press is reported at once, unless twoMatters: then it has to wait and see if a second one follows.
  // Holding is reported while the knob is still down.
  KnobPress update(bool down, uint32_t nowMs, bool twoMatters);
  uint32_t heldMs() const { return m_heldMs; }  // How long the press that was reported last took

 private:
  const uint32_t m_shortMaxMs;
  const uint32_t m_holdMs;
  const uint32_t m_gapMs;
  bool m_down = false;
  bool m_holdReported = false;
  bool m_waiting = false;  // One press is over, a second one may follow
  uint32_t m_downMs = 0;
  uint32_t m_upMs = 0;
  uint32_t m_heldMs = 0;
};

}  // namespace orbitscan
