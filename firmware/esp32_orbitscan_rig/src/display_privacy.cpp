// SPDX-License-Identifier: AGPL-3.0-or-later
#include "display_privacy.h"

namespace orbitscan {

void DisplayPrivacy::setEnabled(bool on) {
  m_enabled = on;
  m_showing = false;
}

void DisplayPrivacy::show(uint32_t nowMs, uint32_t forMs) {
  if (!m_enabled || forMs == 0) return;
  m_showing = true;
  m_sinceMs = nowMs;
  m_forMs = forMs;
}

bool DisplayPrivacy::hide() {
  const bool wasShowing = m_showing;
  m_showing = false;
  return wasShowing;
}

bool DisplayPrivacy::shows(uint32_t nowMs) {
  if (m_showing && nowMs - m_sinceMs >= m_forMs) m_showing = false;
  return m_showing;
}

bool DisplayPrivacy::hides(uint32_t nowMs) { return m_enabled && !shows(nowMs); }

int DisplayPrivacy::timeLeft(uint32_t nowMs) {
  if (!shows(nowMs)) return -1;
  return static_cast<int>(static_cast<uint64_t>(m_forMs - (nowMs - m_sinceMs)) * 1000U / m_forMs);
}

KnobPress KnobReader::update(bool down, uint32_t nowMs, bool twoMatters) {
  if (down != m_down) {
    m_down = down;
    if (down) {
      m_downMs = nowMs;
      m_holdReported = false;
      return KNOB_NONE;
    }
    const bool second = m_waiting;
    m_waiting = false;
    if (m_holdReported || nowMs - m_downMs >= m_shortMaxMs) return KNOB_NONE;  // Neither short nor long
    m_heldMs = nowMs - m_downMs;
    if (second) return KNOB_TWICE;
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

}  // namespace orbitscan
