// SPDX-License-Identifier: AGPL-3.0-or-later
#include "knob.h"

namespace orbitscan {

KnobPress KnobReader::update(bool down, uint32_t nowMs, bool twoMatters) {
  if (down != m_down) {
    m_down = down;
    if (down) {
      m_downMs = nowMs;
      m_holdReported = false;
      m_forgotten = false;
      return KNOB_NONE;
    }
    const bool second = m_waiting;
    m_waiting = false;
    if (m_holdReported || m_forgotten || nowMs - m_downMs >= m_shortMaxMs) return KNOB_NONE;  // Neither short nor long
    m_heldMs = nowMs - m_downMs;
    if (second && twoMatters) return KNOB_TWICE;
    if (!twoMatters) return KNOB_ONCE;
    m_waiting = true;
    m_upMs = nowMs;
    return KNOB_NONE;
  }
  if (m_down) {
    if (m_holdReported || nowMs - m_downMs < m_holdMs) return KNOB_NONE;
    m_holdReported = true;
    m_heldMs = nowMs - m_downMs;
    return KNOB_HOLD;
  }
  if (!m_waiting || nowMs - m_upMs < m_gapMs) return KNOB_NONE;
  m_waiting = false;
  return KNOB_ONCE;
}

int KnobTurns::update(int counts, uint32_t nowMs) {
  if (counts != 0) {
    m_counts += counts;
    m_lastMs = nowMs;
  } else if (nowMs - m_lastMs >= FORGET_MS) {
    m_counts = 0;
  }
  int clicks = 0;
  for (; m_counts >= CLICK_AT; m_counts -= COUNTS_PER_CLICK) clicks++;
  for (; m_counts <= -CLICK_AT; m_counts += COUNTS_PER_CLICK) clicks--;
  return clicks;
}

}  // namespace orbitscan
