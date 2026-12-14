# SPDX-License-Identifier: AGPL-3.0-or-later
"""Launch all bundled OrbitScan Studio manufacturing extensions with one command.

Usage:
  .venv/bin/python extensions/run_all.py              # Start all 6 local extensions on 127.0.0.1
  .venv/bin/python extensions/run_all.py --print-env  # Print ORBITSCAN_EXTENSION_URLS line & exit
  .venv/bin/python extensions/run_all.py --only dfm-inspector cost-estimator production-batch bambu-studio
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Dict, List

EXTENSIONS_DIR = Path(__file__).resolve().parent

EXTENSION_CATALOG: List[Dict[str, object]] = [
    {"id": "dfm-inspector", "dir": "dfm_inspector", "port": 8530, "label": "DFM & Printability Inspector"},
    {"id": "cost-estimator", "dir": "cost_estimator", "port": 8535, "label": "Manufacturing Cost & Margin Estimator"},
    {"id": "cnc-cam-prep", "dir": "cnc_cam_prep", "port": 8540, "label": "CNC Stock, 2D DXF/SVG & CAM Prep"},
    {"id": "production-batch", "dir": "production_batch", "port": 8545, "label": "Production Batch Nesting & Traveler"},
    {"id": "bambu-studio", "dir": "bambu_studio", "port": 8520, "label": "Bambu Studio & Slicer Connector"},
    {"id": "webhook-example", "dir": "webhook_example", "port": 8510, "label": "Minimal Webhook Reference"},
]


def build_extension_urls(selected: List[Dict[str, object]], host: str = "127.0.0.1") -> str:
    return ",".join(f"http://{host}:{int(item['port'])}" for item in selected)


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch bundled OrbitScan Studio manufacturing extensions.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1 loopback)")
    parser.add_argument(
        "--only",
        nargs="+",
        default=[],
        help="Optional subset of extension IDs to start (e.g., dfm-inspector cost-estimator bambu-studio)",
    )
    parser.add_argument(
        "--print-env",
        action="store_true",
        help="Print the ORBITSCAN_EXTENSION_URLS env string for .env and exit without launching servers",
    )
    args = parser.parse_args(argv)

    if args.only:
        wanted = set(args.only)
        selected = [e for e in EXTENSION_CATALOG if e["id"] in wanted]
        unknown = wanted - {str(e["id"]) for e in selected}
        if unknown:
            print(f"Unknown extension ID(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
    else:
        selected = list(EXTENSION_CATALOG)

    env_urls = build_extension_urls(selected, host=args.host)
    if args.print_env:
        print(f"ORBITSCAN_EXTENSION_URLS={env_urls}")
        return 0

    procs: List[subprocess.Popen] = []

    def _shutdown(*_args: object) -> None:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print("Starting OrbitScan Studio Manufacturing Extensions:")
    for item in selected:
        script = EXTENSIONS_DIR / str(item["dir"]) / "server.py"
        if not script.is_file():
            print(f"  [SKIP] {item['id']} ({script} not found)")
            continue
        child_env = os.environ.copy()
        child_env["HOST"] = args.host
        child_env["PORT"] = str(item["port"])
        proc = subprocess.Popen([sys.executable, str(script)], env=child_env)
        procs.append(proc)
        print(f"  [LIVE] {item['id']:<18s} http://{args.host}:{item['port']}  ({item['label']})")

    print("\nAdd to .env (or OrbitScan auto-discovers local manifests on these default ports):")
    print(f"  ORBITSCAN_EXTENSION_URLS={env_urls}")
    print("\nPress Ctrl+C to stop all extensions.")

    try:
        while procs and any(p.poll() is None for p in procs):
            time.sleep(0.5)
    finally:
        _shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
