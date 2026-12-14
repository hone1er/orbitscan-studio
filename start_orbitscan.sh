#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

if [ "$(uname -s)" = "Darwin" ] && command -v swift >/dev/null 2>&1; then
  if [ ! -x "$ROOT_DIR/swift-engine/.build/release/orbitscan-engine" ]; then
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
exec "$PYTHON_BIN" -m backend.server
