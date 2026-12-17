#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

if [ "$(uname -s)" = "Darwin" ] && command -v swift >/dev/null 2>&1; then
  ENGINE_BIN="$ROOT_DIR/swift-engine/.build/release/orbitscan-engine"
  ENGINE_SRC="$ROOT_DIR/swift-engine/Sources/OrbitScanEngine/main.swift"
  # Also rebuild after an update, or a fixed engine would never be used
  if [ ! -x "$ENGINE_BIN" ] || [ "$ENGINE_SRC" -nt "$ENGINE_BIN" ]; then
    echo "Building native Apple Silicon RealityKit engine..."
    (cd "$ROOT_DIR/swift-engine" && swift build -c release)
  fi
else
  echo "Skipping macOS RealityKit Swift build on $(uname -s) (capture hub + COLMAP/metrology run cross-platform)."
fi

PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

PORT="${ORBITSCAN_PORT:-8443}"
if [ -f "$ROOT_DIR/.env" ] && [ -z "${ORBITSCAN_PORT:-}" ]; then
  ENV_PORT="$(grep -E '^ORBITSCAN_PORT=' "$ROOT_DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]\"'\''' || true)"
  if [ -n "$ENV_PORT" ]; then
    PORT="$ENV_PORT"
  fi
fi

if command -v lsof >/dev/null 2>&1; then
  EXISTING_PID="$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
  if [ -n "$EXISTING_PID" ]; then
    echo ""
    echo "ERROR: Port $PORT is already in use by PID $EXISTING_PID."
    echo "  • If OrbitScan Studio is running as a macOS background service, stop it with:"
    echo "      bash tools/service/uninstall_service.sh"
    echo "  • Or run this copy on another port:"
    echo "      ORBITSCAN_PORT=$((PORT + 1)) ./start_orbitscan.sh"
    echo ""
    exit 1
  fi
fi

exec "$PYTHON_BIN" -m backend.server
