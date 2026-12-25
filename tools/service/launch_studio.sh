#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# LaunchAgent / service wrapper for OrbitScan Studio.
# Ensures `swift-engine/.build/release/orbitscan-engine` is verified and rebuilt on
# source-tree or binary SHA-256 mismatch before exec'ing `backend.server`.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PYTHON_BIN=""
BUILD_TIMEOUT="${ORBITSCAN_ENGINE_BUILD_TIMEOUT_S:-120}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo-dir)
      REPO_DIR="${2:?--repo-dir requires a value}"
      shift 2
      ;;
    --python)
      PYTHON_BIN="${2:?--python requires a value}"
      shift 2
      ;;
    --timeout)
      BUILD_TIMEOUT="${2:?--timeout requires a value}"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $(basename "$0") [--repo-dir <path>] [--python <venv-python>] [--timeout 120]"
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

REPO_DIR="$(cd "${REPO_DIR}" && pwd)"
cd "${REPO_DIR}"

if [[ -z "${PYTHON_BIN}" ]]; then
  if [[ -x "${REPO_DIR}/.venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
  else
    PYTHON_BIN="$(command -v python3 || command -v python)"
  fi
fi

if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "ERROR: Python interpreter not executable: ${PYTHON_BIN}" >&2
  exit 1
fi

if [[ "$(uname -s)" == "Darwin" && -f "${REPO_DIR}/tools/swift_engine_build.py" ]]; then
  if ! "${PYTHON_BIN}" "${REPO_DIR}/tools/swift_engine_build.py" --repo-dir "${REPO_DIR}" --check-stale >/dev/null 2>&1; then
    echo "WARNING: orbitscan-engine is missing, stale, or failed SHA-256 verification; rebuilding via tools/swift_engine_build.py --ensure..." >&2
    if ! "${PYTHON_BIN}" "${REPO_DIR}/tools/swift_engine_build.py" --repo-dir "${REPO_DIR}" --ensure --timeout "${BUILD_TIMEOUT}"; then
      echo "ERROR: Failed to rebuild orbitscan-engine; refusing to start with a stale or invalid binary." >&2
      exit 1
    fi
  fi
fi

exec "${PYTHON_BIN}" -m backend.server
