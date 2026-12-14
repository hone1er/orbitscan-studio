#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail

LABEL="com.orbitscan.studio"
PLIST_DST="${HOME}/Library/LaunchAgents/${LABEL}.plist"
UID_NUM="$(id -u)"

launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true

if [[ -f "${PLIST_DST}" ]]; then
  rm -f "${PLIST_DST}"
  echo "Removed ${PLIST_DST} and unloaded ${LABEL}."
else
  echo "LaunchAgent ${LABEL} was not installed (${PLIST_DST} not found)."
fi
