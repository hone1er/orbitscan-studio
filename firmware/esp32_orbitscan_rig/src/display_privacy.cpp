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

}  // namespace orbitscan
