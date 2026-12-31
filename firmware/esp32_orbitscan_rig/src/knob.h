// SPDX-License-Identifier: AGPL-3.0-or-later
/** The knob of the rig: what its contacts say, as presses and clicks (pure C++, zero Arduino dependencies). */

#pragma once

#include <stdint.h>

namespace orbitscan {

enum KnobPress : uint8_t { KNOB_NONE, KNOB_ONCE, KNOB_TWICE, KNOB_HOLD };

// Tells one press, two quick presses and holding apart. The contact must already be debounced.
class KnobReader {
 public:
  KnobReader(uint32_t shortMaxMs, uint32_t holdMs, uint32_t gapMs)
      : m_shortMaxMs(shortMaxMs), m_holdMs(holdMs), m_gapMs(gapMs) {}

  // A single press is reported at once, unless twoMatters: then it has to wait and see if a second one follows.
  // Holding is reported while the knob is still down.
  KnobPress update(bool down, uint32_t nowMs, bool twoMatters);
  // No press that has begun counts any more. Holding still does.
  void forget() {
    m_waiting = false;
    m_forgotten = m_down;
  }
  uint32_t heldMs() const { return m_heldMs; }  // How long the press that was reported last took

 private:
  const uint32_t m_shortMaxMs;
  const uint32_t m_holdMs;
  const uint32_t m_gapMs;
  bool m_down = false;
  bool m_holdReported = false;
  bool m_forgotten = false;  // The press that is going on
  bool m_waiting = false;  // One press is over, a second one may follow
  uint32_t m_downMs = 0;
  uint32_t m_upMs = 0;
  uint32_t m_heldMs = 0;
};

// Turns the changes of the two turning contacts into clicks. One click of the knob is four changes.
class KnobTurns {
 public:
  // counts: changes since the last call, negative for the other direction. Returns clicks.
  int update(int counts, uint32_t nowMs);

 private:
  static constexpr int COUNTS_PER_CLICK = 4;
  static constexpr int CLICK_AT = 3;            // Some knobs rest right on the edge of the last change
  static constexpr uint32_t FORGET_MS = 300;    // Touching the knob without a click must not add up

  int m_counts = 0;
  uint32_t m_lastMs = 0;
};

}  // namespace orbitscan
