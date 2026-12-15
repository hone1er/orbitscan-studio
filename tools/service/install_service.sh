#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
TEMPLATE="${SCRIPT_DIR}/com.orbitscan.studio.plist.template"
LABEL="com.orbitscan.studio"
PLIST_DIR="${HOME}/Library/LaunchAgents"
PLIST_DST="${PLIST_DIR}/${LABEL}.plist"
LOG_DIR="${HOME}/Library/Logs"
LOG_OUT="${LOG_DIR}/orbitscan-studio.out.log"
LOG_ERR="${LOG_DIR}/orbitscan-studio.err.log"
PYTHON_BIN="${PROJECT_ROOT}/.venv/bin/python"
PORT="${ORBITSCAN_PORT:-8443}"
if [[ -f "${PROJECT_ROOT}/.env" && -z "${ORBITSCAN_PORT:-}" ]]; then
  ENV_PORT="$(grep -E '^ORBITSCAN_PORT=' "${PROJECT_ROOT}/.env" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]\"'\''' || true)"
  if [[ -n "${ENV_PORT}" ]]; then
    PORT="${ENV_PORT}"
  fi
fi
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --port)
      PORT="${2:?--port requires a value}"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $(basename "$0") [--dry-run] [--port 8443]"
      echo "Installs and starts the always-on macOS LaunchAgent (${LABEL}) for OrbitScan Studio."
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ ! -f "${TEMPLATE}" ]]; then
  echo "ERROR: Missing plist template at ${TEMPLATE}" >&2
  exit 1
fi

if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "ERROR: Missing venv Python at ${PYTHON_BIN}" >&2
  exit 1
fi

PATH_ENV="${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

TMP_PLIST="$(mktemp /tmp/com.orbitscan.studio.plist.XXXXXX)"
trap 'rm -f "${TMP_PLIST}"' EXIT

"${PYTHON_BIN}" - "${TEMPLATE}" "${TMP_PLIST}" "${PROJECT_ROOT}" "${PYTHON_BIN}" "${LOG_OUT}" "${LOG_ERR}" "${PORT}" "${PATH_ENV}" <<'PY'
import sys
from pathlib import Path
from xml.sax.saxutils import escape

tpl, dst, root, py_bin, log_out, log_err, port, path_env = sys.argv[1:]
text = Path(tpl).read_text(encoding="utf-8")
for k, v in (
    ("__PROJECT_ROOT__", root),
    ("__PYTHON_BIN__", py_bin),
    ("__LOG_OUT__", log_out),
    ("__LOG_ERR__", log_err),
    ("__PORT__", port),
    ("__PATH_ENV__", path_env),
):
    text = text.replace(k, escape(v))
Path(dst).write_text(text, encoding="utf-8")
PY

plutil -lint "${TMP_PLIST}"

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "Dry-run OK (plist valid). Would install to: ${PLIST_DST}"
  cat "${TMP_PLIST}"
  exit 0
fi

mkdir -p "${PLIST_DIR}" "${LOG_DIR}"
mv "${TMP_PLIST}" "${PLIST_DST}"
chmod 644 "${PLIST_DST}"

UID_NUM="$(id -u)"
launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "${PLIST_DST}"
launchctl kickstart -k "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true

echo "LaunchAgent ${LABEL} installed at ${PLIST_DST}"
echo "Waiting for OrbitScan Studio health check on https://localhost:${PORT}/api/system ..."

HEALTH_OK=0
for _ in $(seq 1 20); do
  if curl -skf --max-time 2 "https://localhost:${PORT}/api/system" >/dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  sleep 0.5
done

if [[ "${HEALTH_OK}" -eq 1 ]]; then
  echo "OK: OrbitScan Studio is live at https://localhost:${PORT} (logs: ${LOG_OUT})"
else
  echo "WARNING: LaunchAgent loaded, but health check did not respond within 10s. Check ${LOG_ERR}" >&2
  exit 1
fi
