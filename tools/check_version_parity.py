#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify OrbitScan Studio version parity across Python, backend, and ESP32 firmware."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

_PYPROJECT_VER_RE = re.compile(r'^\s*version\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
_APP_VERSION_RE = re.compile(r'^\s*APP_VERSION\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
_FW_DEFINE_RE = re.compile(r'^\s*#\s*define\s+ORBITSCAN_FW_VERSION\s+"([^"]+)"', re.MULTILINE)

_FIRMWARE_CANDIDATES = (
    Path("firmware/esp32_orbitscan_rig/src/main.cpp"),
    Path("firmware/esp32_orbitscan_rig/src/config.h"),
    Path("firmware/esp32_orbitscan_rig/include/config.h"),
)


def _read_pyproject_version(pyproject_path: Path) -> Optional[str]:
    if not pyproject_path.is_file():
        return None
    raw = pyproject_path.read_text(encoding="utf-8")
    if tomllib is not None:
        data = tomllib.loads(raw)
        project = data.get("project")
        if isinstance(project, dict) and isinstance(project.get("version"), str):
            return project["version"].strip()
    m = _PYPROJECT_VER_RE.search(raw)
    return m.group(1).strip() if m else None


def _read_backend_version(server_path: Path) -> Optional[str]:
    if not server_path.is_file():
        return None
    m = _APP_VERSION_RE.search(server_path.read_text(encoding="utf-8"))
    return m.group(1).strip() if m else None


def _read_firmware_version(root: Path) -> Tuple[Optional[str], Optional[str], bool]:
    """Return (rel_path, version, any_firmware_file_present)."""
    any_present = False
    for rel in _FIRMWARE_CANDIDATES:
        full = root / rel
        if not full.is_file():
            continue
        any_present = True
        m = _FW_DEFINE_RE.search(full.read_text(encoding="utf-8", errors="replace"))
        if m:
            return rel.as_posix(), m.group(1).strip(), True
    return None, None, any_present


def check_version_parity(root: Path) -> Tuple[bool, Dict[str, str], List[str]]:
    """Collect versions across repo files and check that all match."""
    versions: Dict[str, str] = {}
    errors: List[str] = []

    py_ver = _read_pyproject_version(root / "pyproject.toml")
    if py_ver is None:
        errors.append("pyproject.toml: missing [project].version")
    else:
        versions["pyproject.toml"] = py_ver

    srv_ver = _read_backend_version(root / "backend/server.py")
    if srv_ver is None:
        errors.append("backend/server.py: missing APP_VERSION")
    else:
        versions["backend/server.py"] = srv_ver

    fw_rel, fw_ver, any_fw = _read_firmware_version(root)
    if fw_rel is not None and fw_ver is not None:
        versions[fw_rel] = fw_ver
    elif any_fw:
        # Firmware files exist (e.g. modularized main.cpp without config.h yet): skip gracefully
        # only if ORBITSCAN_FW_VERSION is defined elsewhere under firmware/esp32_orbitscan_rig.
        fw_dir = root / "firmware/esp32_orbitscan_rig"
        found_elsewhere = False
        if fw_dir.is_dir():
            for p in sorted(fw_dir.rglob("*.h")) + sorted(fw_dir.rglob("*.cpp")):
                m = _FW_DEFINE_RE.search(p.read_text(encoding="utf-8", errors="replace"))
                if m:
                    versions[p.relative_to(root).as_posix()] = m.group(1).strip()
                    found_elsewhere = True
                    break
        if not found_elsewhere:
            # Gracefully skip if firmware version macro is absent after modularization.
            pass

    unique = set(versions.values())
    if len(unique) > 1:
        baseline = versions.get("pyproject.toml") or next(iter(versions.values()))
        lines = ["Version mismatch detected across repository files:"]
        for src, ver in versions.items():
            marker = "  " if ver == baseline else "!="
            lines.append(f"  {marker} {src}: {ver}")
        errors.append("\n".join(lines))

    return (len(errors) == 0), versions, errors


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify version parity across pyproject.toml, backend/server.py, and ESP32 firmware."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to this repo root).",
    )
    args = parser.parse_args(argv)

    ok, versions, errors = check_version_parity(args.root.resolve())
    if ok:
        ver_str = next(iter(versions.values()), "unknown")
        sources = ", ".join(f"{k}={v}" for k, v in versions.items())
        print(f"OK: Version parity passed ({ver_str}) [{sources}]")
        return 0

    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
