# SPDX-License-Identifier: AGPL-3.0-or-later
"""Multi-protocol LAN 3D printer bridge, allowlisted local slicer CLI wrapper, and all-gates auto-dispatch.

Supported protocols:
  - `bambu_lan`  : Bambu Lab LAN-Only Mode (implicit FTPS port 990 + MQTT 3.1.1 over TLS port 8883)
  - `moonraker`  : Klipper / Moonraker HTTP API (default port 7125)
  - `octoprint`  : OctoPrint HTTP API (default port 80)
  - `prusalink`  : PrusaLink HTTP API (default port 80)

Security invariants:
  - Persists credentials strictly inside `scans/_printer_connections.json` with mode `0600` (temp created `0600`).
  - API responses never echo raw secrets (`access_code`, `api_key`, `password`, `serial`).
  - Host validation rejects cloud metadata, link-local, CGNAT, unspecified, multicast, and loopback (unless opted in),
    resolving DNS off-loop (including `.local`) at both save time and connect/upload time.
  - Slicer CLI execution allows ONLY fixed, locally detected binaries (`BambuStudio`, `OrcaSlicer`, `PrusaSlicer`)
    via `shell=False` — never arbitrary executable paths over HTTP.
  - Auto-printing requires every CAD/QA/review/bundle/fit/scale gate, overhang safety, verified sliced output,
    live idle printer status, and a per-run one-shot `bed_clear_armed` latch (automatically cleared on fire/failure).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import ftplib
import functools
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import struct
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx

from backend import notifier, process_launcher
from backend.part_names import copy_named_after_part
from backend.printer_profiles import PRINTER_BY_ID, check_part_fit
from backend.security import BLOCKED_METADATA_HOSTS, _is_blocked_ip, ensure_within_dir

ROOT_DIR = Path(__file__).resolve().parent.parent
SCANS_DIR = ROOT_DIR / "scans"

SUPPORTED_PROTOCOLS = ("bambu_lan", "moonraker", "octoprint", "prusalink")
PROTOCOL_DEFAULT_PORTS: Dict[str, int] = {
    "bambu_lan": 990,
    "moonraker": 7125,
    "octoprint": 80,
    "prusalink": 80,
}
AUTO_DISPATCH_MODES = ("off", "upload_only", "upload_and_print", "open_in_slicer")
FALLBACK_MODES = ("open_in_slicer", "stage_only", "upload_raw_3mf")
VALID_SLICER_IDS = ("auto", "bambu_studio", "orca_slicer", "prusa_slicer", "none")
VALID_LAYER_HEIGHTS = ("0.12", "0.16", "0.20", "0.24")
VALID_MATERIAL_OVERRIDES = ("match_project", "pla", "petg", "asa", "abs", "tpu")

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_BAMBU_MAX_MQTT_FRAME = 256 * 1024  # 256 KiB frame cap
_BAMBU_IDLE_STATES = frozenset({"IDLE", "FINISH", "FAILED"})
_MOONRAKER_IDLE_STATES = frozenset({"standby", "complete", "cancelled", "error"})
_PRUSALINK_IDLE_STATES = frozenset({"IDLE", "FINISHED", "STOPPED"})

_SLICER_BIN_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "bambu_studio",
        "name": "Bambu Studio",
        "family": "bambu",
        "mac_bins": (
            "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
            "/Applications/Bambu Studio.app/Contents/MacOS/BambuStudio",
        ),
        "cli_names": ("bambu-studio", "BambuStudio"),
    },
    {
        "id": "orca_slicer",
        "name": "OrcaSlicer",
        "family": "bambu",
        "mac_bins": ("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",),
        "cli_names": ("orca-slicer", "OrcaSlicer"),
    },
    {
        "id": "prusa_slicer",
        "name": "PrusaSlicer",
        "family": "prusa",
        "mac_bins": (
            "/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer",
            "/Applications/Original Prusa Drivers/PrusaSlicer.app/Contents/MacOS/PrusaSlicer",
        ),
        "cli_names": ("prusa-slicer", "PrusaSlicer"),
    },
)

_PROFILE_TO_BBL_TAG: Dict[str, Tuple[str, ...]] = {
    "bambu_h2d_h2c": ("H2D", "H2C"),
    "bambu_h2s": ("H2S",),
    "bambu_x1c_p1s_a1": ("X1C", "X1 Carbon", "P1S", "A1"),
    "bambu_a1_mini": ("A1 mini", "A1M"),
}
_PROFILE_TO_BBL_MACHINE: Dict[str, Tuple[str, ...]] = {
    "bambu_h2d_h2c": ("Bambu Lab H2D 0.4 nozzle.json", "Bambu Lab H2C 0.4 nozzle.json"),
    "bambu_h2s": ("Bambu Lab H2S 0.4 nozzle.json",),
    "bambu_x1c_p1s_a1": ("Bambu Lab X1 Carbon 0.4 nozzle.json", "Bambu Lab P1S 0.4 nozzle.json", "Bambu Lab A1 0.4 nozzle.json"),
    "bambu_a1_mini": ("Bambu Lab A1 mini 0.4 nozzle.json",),
}
_MATERIAL_MAP: Dict[str, str] = {
    "pla": "PLA",
    "pla+": "PLA",
    "petg": "PETG",
    "petg-cf": "PETG-CF",
    "asa": "ASA",
    "abs": "ABS",
    "tpu": "TPU",
}
_BAMBU_NAMED_COLORS: Tuple[Tuple[str, Tuple[int, int, int]], ...] = (
    ("White", (255, 255, 255)),
    ("Black", (22, 22, 22)),
    ("Gray", (128, 128, 128)),
    ("Silver", (192, 192, 192)),
    ("Red", (215, 38, 43)),
    ("Orange", (255, 106, 19)),
    ("Yellow", (244, 208, 63)),
    ("Green", (0, 174, 66)),
    ("Teal", (0, 150, 136)),
    ("Blue", (0, 102, 204)),
    ("Navy", (25, 42, 86)),
    ("Purple", (128, 70, 170)),
    ("Pink", (236, 112, 163)),
    ("Brown", (121, 85, 72)),
    ("Beige", (212, 189, 150)),
)
_SELECTED_SLOT_RE = re.compile(r"^(ams:\d{1,3}:\d{1,2}|ext:\d{1,3})$")
_MAX_SYNCED_FILAMENTS = 32


def _safe_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def _safe_pct(val: Any) -> Optional[int]:
    iv = _safe_int(val)
    if iv is None or iv < 0:
        return None
    return max(0, min(100, iv))


def _is_valid_ams_slot(slot: int) -> bool:
    return (0 <= slot <= 15) or (128 <= slot <= 135) or (254 <= slot <= 255)


def _normalize_ams_slot(raw: Any, fallback: int = 0) -> int:
    iv = _safe_int(raw)
    if iv is not None and _is_valid_ams_slot(iv):
        return iv
    return fallback if _is_valid_ams_slot(fallback) else 0


def _normalize_selected_filament_slot(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low in ("printer_default", "auto_match"):
        return low
    if _SELECTED_SLOT_RE.match(low):
        return low
    return ""


def _parse_slot_key(slot_key: str) -> Optional[Tuple[bool, int]]:
    low = str(slot_key or "").strip().lower()
    if low.startswith("ams:"):
        parts = low.split(":")
        if len(parts) == 3:
            unit_id = _safe_int(parts[1])
            tray_id = _safe_int(parts[2])
            if unit_id is not None and tray_id is not None:
                if 0 <= unit_id <= 3 and 0 <= tray_id <= 3:
                    return True, unit_id * 4 + tray_id
                if 128 <= unit_id <= 135:
                    return True, unit_id
    elif low.startswith("ext:"):
        ext_id = _safe_int(low.split(":", 1)[1])
        if ext_id is not None and 254 <= ext_id <= 255:
            return False, ext_id
    return None


def _normalize_tray_color(raw_hex: Any) -> Tuple[str, str]:
    cleaned = str(raw_hex or "").strip().lstrip("#")
    if len(cleaned) >= 6:
        rgb_hex = cleaned[:6].upper()
        if re.fullmatch(r"[0-9A-F]{6}", rgb_hex):
            r = int(rgb_hex[0:2], 16)
            g = int(rgb_hex[2:4], 16)
            b = int(rgb_hex[4:6], 16)
            best_name = min(
                _BAMBU_NAMED_COLORS,
                key=lambda item: (r - item[1][0]) ** 2 + (g - item[1][1]) ** 2 + (b - item[1][2]) ** 2,
            )[0]
            return f"#{rgb_hex}", best_name
    return "", ""


def _base_material_family(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    if not s:
        return ""
    for prefix in ("BAMBU ", "GENERIC ", "SUNLU ", "POLYMAKER ", "ESUN ", "OVERTURE ", "PRUSAMENT "):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    token = re.split(r"[\s\-_/]+", s, maxsplit=1)[0]
    if token.startswith("PLA"):
        return "PLA"
    if token.startswith("PETG"):
        return "PETG"
    if token.startswith("ASA"):
        return "ASA"
    if token.startswith("ABS"):
        return "ABS"
    if token.startswith("TPU") or token.startswith("TPE"):
        return "TPU"
    if token.startswith("PA") or token.startswith("NYLON"):
        return "PA"
    if token.startswith("PC"):
        return "PC"
    if token.startswith("PVA"):
        return "PVA"
    if token.startswith("SUPPORT"):
        return "SUPPORT"
    return token


def _sanitize_tray_dict(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    slot_key = _normalize_selected_filament_slot(raw.get("slot_key"))
    if not slot_key or slot_key in ("printer_default", "auto_match"):
        return None
    material = str(raw.get("material") or "").strip()[:40]
    if not material:
        return None
    source = str(raw.get("source") or ("external" if slot_key.startswith("ext:") else "ams")).strip().lower()
    if source not in ("ams", "ams_ht", "external"):
        source = "external" if slot_key.startswith("ext:") else "ams"
    color_hex, inferred_color = _normalize_tray_color(raw.get("color_hex"))
    color_name = str(raw.get("color_name") or inferred_color).strip()[:32]
    ams_slot = _normalize_ams_slot(raw.get("ams_slot"), 254 if source == "external" else 0)
    unit_id = _safe_int(raw.get("unit_id"))
    tray_id = _safe_int(raw.get("tray_id"))
    if tray_id is None:
        tray_id = ams_slot
    return {
        "slot_key": slot_key,
        "source": source,
        "unit_id": unit_id,
        "tray_id": tray_id,
        "use_ams": bool(raw.get("use_ams", source != "external")),
        "ams_slot": ams_slot,
        "unit_label": str(raw.get("unit_label") or ("External Spool" if source == "external" else "AMS"))[:32],
        "slot_label": str(raw.get("slot_label") or slot_key)[:24],
        "material": material,
        "filament_name": str(raw.get("filament_name") or material).strip()[:80],
        "filament_id": str(raw.get("filament_id") or "").strip()[:32],
        "tray_id_name": str(raw.get("tray_id_name") or "").strip()[:32],
        "color_hex": color_hex,
        "color_name": color_name,
        "remain_pct": _safe_pct(raw.get("remain_pct")),
        "nozzle_temp_min": _safe_int(raw.get("nozzle_temp_min")),
        "nozzle_temp_max": _safe_int(raw.get("nozzle_temp_max")),
        "bed_temp": _safe_int(raw.get("bed_temp")),
        "is_active": bool(raw.get("is_active", False)),
    }


def _extract_tray_entry(
    tray: Dict[str, Any],
    *,
    slot_key: str,
    source: str,
    unit_id: Optional[int],
    tray_id: int,
    ams_slot: int,
    unit_label: str,
    slot_label: str,
    tray_now: Optional[int],
) -> Optional[Dict[str, Any]]:
    tray_type = str(tray.get("tray_type") or "").strip()[:40]
    if not tray_type:
        return None
    sub_brand = str(tray.get("tray_sub_brands") or "").strip()[:80]
    color_hex, color_name = _normalize_tray_color(tray.get("tray_color"))
    return {
        "slot_key": slot_key,
        "source": source,
        "unit_id": unit_id,
        "tray_id": tray_id,
        "use_ams": source != "external",
        "ams_slot": ams_slot,
        "unit_label": unit_label,
        "slot_label": slot_label,
        "material": tray_type,
        "filament_name": sub_brand or tray_type,
        "filament_id": str(tray.get("tray_info_idx") or "").strip()[:32],
        "tray_id_name": str(tray.get("tray_id_name") or "").strip()[:32],
        "color_hex": color_hex,
        "color_name": color_name,
        "remain_pct": _safe_pct(tray.get("remain")),
        "nozzle_temp_min": _safe_int(tray.get("nozzle_temp_min")),
        "nozzle_temp_max": _safe_int(tray.get("nozzle_temp_max")),
        "bed_temp": _safe_int(tray.get("bed_temp")),
        "is_active": (tray_now is not None and tray_now == ams_slot),
    }


def parse_bambu_filaments_from_print_report(print_obj: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse loaded AMS, AMS HT, and external/virtual spool trays from a Bambu MQTT `print` payload."""
    if not isinstance(print_obj, dict):
        return []
    ams_root = print_obj.get("ams") if isinstance(print_obj.get("ams"), dict) else {}
    raw_tray_now = _safe_int(ams_root.get("tray_now"))
    tray_now = raw_tray_now if raw_tray_now is not None and raw_tray_now != 255 else None

    filaments: List[Dict[str, Any]] = []
    ams_units = ams_root.get("ams") if isinstance(ams_root.get("ams"), list) else []
    for unit in ams_units:
        if not isinstance(unit, dict):
            continue
        unit_id = _safe_int(unit.get("id"))
        if unit_id is None:
            continue
        trays = unit.get("tray") if isinstance(unit.get("tray"), list) else []
        for tray in trays:
            if not isinstance(tray, dict):
                continue
            tray_id = _safe_int(tray.get("id"))
            if tray_id is None:
                continue
            if 0 <= unit_id <= 3:
                if not (0 <= tray_id <= 3):
                    continue
                ams_slot = unit_id * 4 + tray_id
                slot_label = f"{'ABCD'[unit_id]}{tray_id + 1}"
                unit_label = f"AMS {unit_id + 1}"
                source = "ams"
            elif 128 <= unit_id <= 135:
                ams_slot = unit_id
                slot_label = f"HT{unit_id - 127}"
                unit_label = f"AMS HT {unit_id - 127}"
                source = "ams_ht"
            else:
                continue
            entry = _extract_tray_entry(
                tray,
                slot_key=f"ams:{unit_id}:{tray_id}",
                source=source,
                unit_id=unit_id,
                tray_id=tray_id,
                ams_slot=ams_slot,
                unit_label=unit_label,
                slot_label=slot_label,
                tray_now=tray_now,
            )
            if entry is not None:
                filaments.append(entry)

    seen_ext: set[int] = set()
    ext_candidates: List[Dict[str, Any]] = []
    if isinstance(print_obj.get("vt_tray"), dict):
        ext_candidates.append(print_obj["vt_tray"])
    if isinstance(print_obj.get("vir_slot"), list):
        ext_candidates.extend(x for x in print_obj["vir_slot"] if isinstance(x, dict))

    for ext_tray in ext_candidates:
        ext_id = _safe_int(ext_tray.get("id"))
        if ext_id is None:
            ext_id = 254
        if ext_id in seen_ext or not (254 <= ext_id <= 255):
            continue
        seen_ext.add(ext_id)
        slot_label = "Ext" if ext_id == 254 else f"Ext {ext_id - 253}"
        entry = _extract_tray_entry(
            ext_tray,
            slot_key=f"ext:{ext_id}",
            source="external",
            unit_id=None,
            tray_id=ext_id,
            ams_slot=ext_id,
            unit_label="External Spool",
            slot_label=slot_label,
            tray_now=tray_now,
        )
        if entry is not None:
            filaments.append(entry)

    return filaments[:_MAX_SYNCED_FILAMENTS]


def _sanitize_nozzle_dict(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    raw_dia = raw.get("diameter_mm") if raw.get("diameter_mm") is not None else raw.get("diameter")
    try:
        dia = float(raw_dia)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(dia) and 0.15 <= dia <= 1.2):
        return None
    raw_id = str(raw.get("id") or "").strip()[:32]
    ext_id = _safe_int(raw.get("extruder_id"))
    if not raw_id:
        raw_id = f"e{ext_id}" if ext_id is not None else f"{dia:.1f}"
    ntype = str(raw.get("nozzle_type") or raw.get("type") or "").strip()[:48]
    return {
        "id": raw_id,
        "extruder_id": ext_id,
        "diameter_mm": round(dia, 2),
        "nozzle_type": ntype,
        "installed": bool(raw.get("installed", True)),
    }


def _sanitize_unidentified_slots(raw: Any) -> List[Dict[str, str]]:
    """Slots holding a spool whose filament type the printer does not know."""
    out: List[Dict[str, str]] = []
    for item in (raw if isinstance(raw, list) else [])[:_MAX_SYNCED_FILAMENTS]:
        if not isinstance(item, dict):
            continue
        slot_key = _normalize_selected_filament_slot(item.get("slot_key"))
        if slot_key and slot_key not in ("printer_default", "auto_match"):
            out.append({"slot_key": slot_key, "slot_label": str(item.get("slot_label") or slot_key)[:24]})
    return out


def parse_bambu_unidentified_slots(print_obj: Dict[str, Any]) -> List[Dict[str, str]]:
    """List AMS slots that hold a spool (`tray_exist_bits`) but report no filament type."""
    ams_root = print_obj.get("ams") if isinstance(print_obj, dict) else None
    if not isinstance(ams_root, dict):
        return []
    try:
        exist_bits = int(str(ams_root.get("tray_exist_bits") or "0"), 16)
    except ValueError:
        return []
    out: List[Dict[str, str]] = []
    for unit in ams_root.get("ams") if isinstance(ams_root.get("ams"), list) else []:
        unit_id = _safe_int(unit.get("id")) if isinstance(unit, dict) else None
        if unit_id is None or not 0 <= unit_id <= 3:
            continue
        for tray in unit.get("tray") if isinstance(unit.get("tray"), list) else []:
            tray_id = _safe_int(tray.get("id")) if isinstance(tray, dict) else None
            if tray_id is None or not 0 <= tray_id <= 3 or str(tray.get("tray_type") or "").strip():
                continue
            if exist_bits >> (unit_id * 4 + tray_id) & 1:
                out.append({"slot_key": f"ams:{unit_id}:{tray_id}", "slot_label": f"{'ABCD'[unit_id]}{tray_id + 1}"})
    return out


def parse_bambu_nozzles_from_print_report(print_obj: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse installed nozzle telemetry from multi-nozzle (H2C/H2D) and legacy single-nozzle Bambu MQTT reports."""
    if not isinstance(print_obj, dict):
        return []
    nozzles: List[Dict[str, Any]] = []
    seen_keys: set[Tuple[str, Optional[int], float]] = set()

    def _add(entry: Optional[Dict[str, Any]]) -> None:
        if entry is None:
            return
        key = (entry["id"], entry["extruder_id"], entry["diameter_mm"])
        if key in seen_keys or len(nozzles) >= 16:
            return
        seen_keys.add(key)
        nozzles.append(entry)

    dev = print_obj.get("device") if isinstance(print_obj.get("device"), dict) else {}
    dev_nozzle = dev.get("nozzle") if isinstance(dev.get("nozzle"), dict) else {}
    noz_info = dev_nozzle.get("info")
    exist_mask = _safe_int(dev_nozzle.get("exist"))
    if isinstance(noz_info, list):
        for idx, item in enumerate(noz_info):
            if not isinstance(item, dict):
                continue
            dia_raw = item.get("diameter") if item.get("diameter") is not None else item.get("nozzle_diameter")
            noz_id = _safe_int(item.get("id"))
            ext_id = _safe_int(item.get("extruder_id"))
            # H2C lists the two toolhead nozzles as ids 0-1 and its hotend rack as ids 16+.
            if ext_id is None and noz_id is not None and noz_id < 16:
                ext_id = noz_id
            installed = item.get("installed", True)
            if exist_mask is not None and noz_id is not None and 0 <= noz_id < 64:
                installed = bool(exist_mask >> noz_id & 1)
            ntype = str(item.get("type") or "")
            raw_id = str(item.get("id") if item.get("id") is not None else idx)
            _add(_sanitize_nozzle_dict({
                "id": raw_id,
                "extruder_id": ext_id,
                "diameter_mm": dia_raw,
                "nozzle_type": ntype,
                "installed": installed,
            }))

    dev_ext = dev.get("extruder") if isinstance(dev.get("extruder"), dict) else {}
    ext_info = dev_ext.get("info")
    if isinstance(ext_info, list) and not nozzles:
        for idx, item in enumerate(ext_info):
            if not isinstance(item, dict):
                continue
            _add(_sanitize_nozzle_dict({
                "id": str(item.get("id") if item.get("id") is not None else idx),
                "extruder_id": _safe_int(item.get("id") if item.get("id") is not None else idx),
                "diameter_mm": item.get("nozzle_diameter") if item.get("nozzle_diameter") is not None else item.get("diameter"),
                "nozzle_type": str(item.get("nozzle_type") or item.get("type") or ""),
                "installed": item.get("installed", True),
            }))

    raw_dias = dev_nozzle.get("nozzle_diameters") or print_obj.get("nozzle_diameters")
    if isinstance(raw_dias, list) and not nozzles:
        for idx, dval in enumerate(raw_dias):
            _add(_sanitize_nozzle_dict({
                "id": str(idx),
                "extruder_id": idx,
                "diameter_mm": dval,
                "nozzle_type": "",
                "installed": True,
            }))

    if not nozzles and print_obj.get("nozzle_diameter") is not None:
        raw_nd = print_obj.get("nozzle_diameter")
        if isinstance(raw_nd, list):
            for idx, dval in enumerate(raw_nd):
                _add(_sanitize_nozzle_dict({
                    "id": str(idx),
                    "extruder_id": idx,
                    "diameter_mm": dval,
                    "nozzle_type": str(print_obj.get("nozzle_type") or ""),
                    "installed": True,
                }))
        else:
            _add(_sanitize_nozzle_dict({
                "id": "0",
                "extruder_id": 0,
                "diameter_mm": raw_nd,
                "nozzle_type": str(print_obj.get("nozzle_type") or ""),
                "installed": True,
            }))

    return nozzles


def format_filament_label(tray: Dict[str, Any]) -> str:
    """Format a synced tray into a concise human-readable label for UI dropdowns and notes."""
    unit_label = str(tray.get("unit_label") or "").strip()
    slot_label = str(tray.get("slot_label") or "").strip()
    slot_part = f"{unit_label} · {slot_label}" if unit_label and slot_label and unit_label != slot_label else (slot_label or unit_label or str(tray.get("slot_key") or "Slot"))
    name = str(tray.get("filament_name") or tray.get("material") or "Filament").strip()
    details: List[str] = []
    color_name = str(tray.get("color_name") or "").strip()
    if color_name:
        details.append(color_name)
    remain = _safe_pct(tray.get("remain_pct"))
    if remain is not None:
        details.append(f"{remain}%")
    suffix = f" ({', '.join(details)})" if details else ""
    active = " [Active]" if tray.get("is_active") else ""
    return f"{slot_part} — {name}{suffix}{active}"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connections_path() -> Path:
    return SCANS_DIR / "_printer_connections.json"


def _write_json_0600(path: Path, data: Any) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Refusing to write printer connections through a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    payload = json.dumps(data, indent=2).encode("utf-8")
    fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(payload)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _repair_0600(path: Path) -> None:
    try:
        if path.is_file() and not path.is_symlink():
            mode = path.stat().st_mode & 0o777
            if mode != 0o600:
                os.chmod(path, 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# SSRF-Safe LAN Host Validation
# ---------------------------------------------------------------------------
def _validate_printer_host_sync(
    host: str,
    port: int,
    *,
    allow_loopback: bool = False,
    resolve_dns: bool = True,
) -> Tuple[str, int, str]:
    clean_host = str(host or "").strip().lower().rstrip(".")
    if not clean_host or any(ch in clean_host for ch in ("/", "\\", "@", " ", "\x00", "\r", "\n")):
        raise ValueError("Invalid printer hostname or IP address")
    if clean_host.startswith("[") and clean_host.endswith("]"):
        clean_host = clean_host[1:-1]
    try:
        port_num = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Printer port must be an integer between 1 and 65535") from exc
    if not (1 <= port_num <= 65535):
        raise ValueError("Printer port must be between 1 and 65535")
    if clean_host in BLOCKED_METADATA_HOSTS:
        raise ValueError(f"Blocked metadata host: {clean_host}")
    if not allow_loopback and (clean_host == "localhost" or clean_host.endswith(".localhost")):
        raise ValueError(f"Blocked loopback host: {clean_host}")

    # Direct IP literal check
    try:
        ip_obj = ipaddress.ip_address(clean_host)
        if _is_blocked_ip(ip_obj, allow_loopback=allow_loopback):
            raise ValueError(f"Blocked IP address: {clean_host}")
        return clean_host, port_num, str(ip_obj)
    except ValueError as exc:
        if "Blocked IP address" in str(exc):
            raise

    # Legacy decimal/hex IPv4 forms
    try:
        packed = socket.inet_aton(clean_host)
        ip_obj = ipaddress.IPv4Address(packed)
        if _is_blocked_ip(ip_obj, allow_loopback=allow_loopback):
            raise ValueError(f"Blocked IP address: {clean_host}")
        return clean_host, port_num, str(ip_obj)
    except OSError:
        pass

    if not resolve_dns:
        return clean_host, port_num, clean_host

    try:
        infos = socket.getaddrinfo(clean_host, port_num, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve printer host '{clean_host}': {exc}") from exc
    if not infos:
        raise ValueError(f"Printer host '{clean_host}' resolved to no addresses")

    checked_ip = ""
    for info in infos:
        addr = str(info[4][0])
        try:
            ip_obj = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise ValueError(f"Printer host '{clean_host}' returned invalid address '{addr}'") from exc
        if _is_blocked_ip(ip_obj, allow_loopback=allow_loopback):
            raise ValueError(f"Printer host '{clean_host}' resolves to blocked IP address {addr}")
        if not checked_ip:
            checked_ip = str(ip_obj)
    return clean_host, port_num, checked_ip


async def validate_printer_host(
    host: str,
    port: int,
    *,
    allow_loopback: bool = False,
    resolve_dns: bool = True,
) -> Tuple[str, int, str]:
    """Validate printer host & port off the event loop (including `.local`), failing closed on error."""
    return await asyncio.to_thread(
        _validate_printer_host_sync,
        host,
        port,
        allow_loopback=allow_loopback,
        resolve_dns=resolve_dns,
    )


# ---------------------------------------------------------------------------
# Atomic 0600 Connection Store
# ---------------------------------------------------------------------------
def _load_store() -> Dict[str, Any]:
    path = _connections_path()
    default: Dict[str, Any] = {"default_connection_id": "", "connections": []}
    if not path.is_file() or path.is_symlink():
        return default
    _repair_0600(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default
        conns = [c for c in (raw.get("connections") or []) if isinstance(c, dict) and c.get("id")]
        def_id = str(raw.get("default_connection_id") or "").strip()
        if def_id and not any(c.get("id") == def_id for c in conns):
            def_id = str(conns[0]["id"]) if conns else ""
        return {"default_connection_id": def_id, "connections": conns}
    except Exception:
        return default


def _save_store(store: Dict[str, Any]) -> None:
    _write_json_0600(_connections_path(), store)


def _mask_serial(raw_serial: str) -> str:
    s = str(raw_serial or "").strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "•" * len(s)
    return f"••••{s[-4:]}"


def sanitize_connection_public(conn: Dict[str, Any]) -> Dict[str, Any]:
    """Return a public representation with zero raw credentials or unmasked serials."""
    synced_raw = conn.get("synced_filaments") if isinstance(conn.get("synced_filaments"), list) else []
    synced_filaments = [t for t in (_sanitize_tray_dict(item) for item in synced_raw[:_MAX_SYNCED_FILAMENTS]) if t is not None]
    nozzles_raw = conn.get("synced_nozzles") if isinstance(conn.get("synced_nozzles"), list) else []
    synced_nozzles = [n for n in (_sanitize_nozzle_dict(item) for item in nozzles_raw[:16]) if n is not None]
    return {
        "id": str(conn.get("id") or ""),
        "name": str(conn.get("name") or ""),
        "protocol": str(conn.get("protocol") or "bambu_lan"),
        "host": str(conn.get("host") or ""),
        "port": int(conn.get("port") or PROTOCOL_DEFAULT_PORTS.get(str(conn.get("protocol") or ""), 80)),
        "mqtt_port": int(conn.get("mqtt_port") or 8883),
        "use_tls": bool(conn.get("use_tls", False)),
        "verify_tls": bool(conn.get("verify_tls", True)),
        "profile_id": str(conn.get("profile_id") or "bambu_h2d_h2c"),
        "slicer_id": str(conn.get("slicer_id") or "auto"),
        "layer_height_mm": str(conn.get("layer_height_mm") or "0.20"),
        "material_override": str(conn.get("material_override") or "match_project"),
        "allow_auto_supports": bool(conn.get("allow_auto_supports", False)),
        "overhang_auto_print_limit_pct": float(conn.get("overhang_auto_print_limit_pct", 15.0)),
        "use_ams": bool(conn.get("use_ams", False)),
        "ams_slot": _normalize_ams_slot(conn.get("ams_slot", 0), 0),
        "selected_filament_slot": _normalize_selected_filament_slot(conn.get("selected_filament_slot")),
        "synced_filaments": synced_filaments,
        "synced_nozzles": synced_nozzles,
        "unidentified_slots": _sanitize_unidentified_slots(conn.get("unidentified_slots")),
        "filaments_synced_at": str(conn.get("filaments_synced_at") or ""),
        "bed_leveling": bool(conn.get("bed_leveling", True)),
        "timelapse": bool(conn.get("timelapse", False)),
        "auto_dispatch_mode": str(conn.get("auto_dispatch_mode") or "off"),
        "fallback_when_no_slicer": str(conn.get("fallback_when_no_slicer") or "open_in_slicer"),
        "enabled": bool(conn.get("enabled", True)),
        "allow_loopback": bool(conn.get("allow_loopback", False)),
        "has_serial": bool(str(conn.get("serial") or "").strip()),
        "serial_masked": _mask_serial(str(conn.get("serial") or "")),
        "has_access_code": bool(str(conn.get("access_code") or "").strip()),
        "has_api_key": bool(str(conn.get("api_key") or "").strip()),
        "has_username": bool(str(conn.get("username") or "").strip()),
        "has_password": bool(str(conn.get("password") or "").strip()),
        "updated_at": str(conn.get("updated_at") or ""),
    }


def list_connections_payload() -> Dict[str, Any]:
    store = _load_store()
    return {
        "default_connection_id": store["default_connection_id"],
        "connections": [sanitize_connection_public(c) for c in store["connections"]],
        "detected_slicers": detect_slicer_clis(),
        "supported_protocols": list(SUPPORTED_PROTOCOLS),
    }


def get_connection_raw(conn_id: str) -> Optional[Dict[str, Any]]:
    clean = str(conn_id or "").strip()
    if not clean:
        return None
    store = _load_store()
    return next((c for c in store["connections"] if str(c.get("id") or "") == clean), None)


def get_active_connection_raw(conn_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    store = _load_store()
    if conn_id:
        match = next((c for c in store["connections"] if str(c.get("id") or "") == str(conn_id).strip()), None)
        return match
    def_id = store["default_connection_id"]
    if def_id:
        match = next((c for c in store["connections"] if str(c.get("id") or "") == def_id), None)
        if match is not None:
            return match
    return store["connections"][0] if store["connections"] else None


async def upsert_connection(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Printer connection payload must be a JSON object")
    store = _load_store()
    raw_id = str(payload.get("id") or "").strip()
    if raw_id:
        if not _SAFE_ID_RE.match(raw_id):
            raise ValueError("Connection id must match ^[A-Za-z0-9_-]{1,64}$")
        conn_id = raw_id
    else:
        conn_id = f"prt_{uuid.uuid4().hex[:8]}"

    existing = next((c for c in store["connections"] if c.get("id") == conn_id), None)
    protocol = str(payload.get("protocol") or (existing or {}).get("protocol") or "bambu_lan").strip().lower()
    if protocol not in SUPPORTED_PROTOCOLS:
        raise ValueError(f"Unsupported protocol '{protocol}'. Allowed: {', '.join(SUPPORTED_PROTOCOLS)}")

    name = str(payload.get("name") or (existing or {}).get("name") or "").strip()[:80]
    if not name:
        raise ValueError("Printer name is required")

    default_port = PROTOCOL_DEFAULT_PORTS[protocol]
    raw_port = payload.get("port", (existing or {}).get("port", default_port))
    allow_loopback = os.environ.get("ORBITSCAN_ALLOW_LOOPBACK_PRINTER") == "1"
    raw_host = str(payload.get("host") or (existing or {}).get("host") or "").strip()
    clean_host, port_num, _ = await validate_printer_host(
        raw_host,
        int(raw_port),
        allow_loopback=allow_loopback,
        resolve_dns=os.environ.get("ORBITSCAN_SKIP_PRINTER_DNS") != "1",
    )

    raw_mqtt_port = payload.get("mqtt_port", (existing or {}).get("mqtt_port", 8883))
    mqtt_port = int(raw_mqtt_port)
    if not (1 <= mqtt_port <= 65535):
        raise ValueError("mqtt_port must be between 1 and 65535")

    profile_id = str(payload.get("profile_id") or (existing or {}).get("profile_id") or "bambu_h2d_h2c").strip().lower()
    if profile_id not in PRINTER_BY_ID and profile_id != "custom":
        profile_id = "bambu_h2d_h2c"

    slicer_id = str(payload.get("slicer_id") or (existing or {}).get("slicer_id") or "auto").strip().lower()
    if slicer_id not in VALID_SLICER_IDS:
        raise ValueError(f"Invalid slicer_id '{slicer_id}'")

    layer_height_mm = str(payload.get("layer_height_mm") or (existing or {}).get("layer_height_mm") or "0.20").strip()
    if layer_height_mm not in VALID_LAYER_HEIGHTS:
        layer_height_mm = "0.20"

    mat_override = str(payload.get("material_override") or (existing or {}).get("material_override") or "match_project").strip().lower()
    if mat_override not in VALID_MATERIAL_OVERRIDES:
        mat_override = "match_project"

    auto_mode = str(payload.get("auto_dispatch_mode") or (existing or {}).get("auto_dispatch_mode") or "off").strip().lower()
    if auto_mode not in AUTO_DISPATCH_MODES:
        raise ValueError(f"Invalid auto_dispatch_mode '{auto_mode}'")

    fallback_mode = str(payload.get("fallback_when_no_slicer") or (existing or {}).get("fallback_when_no_slicer") or "open_in_slicer").strip().lower()
    if fallback_mode not in FALLBACK_MODES:
        fallback_mode = "open_in_slicer"

    try:
        overhang_limit = float(payload.get("overhang_auto_print_limit_pct", (existing or {}).get("overhang_auto_print_limit_pct", 15.0)))
    except (TypeError, ValueError):
        overhang_limit = 15.0
    overhang_limit = max(0.0, min(80.0, overhang_limit))

    ams_slot = _normalize_ams_slot(payload.get("ams_slot", (existing or {}).get("ams_slot", 0)), 0)
    use_ams = bool(payload.get("use_ams", (existing or {}).get("use_ams", False)))

    # Wipe stored credentials and synced filaments if host changes and caller did not re-supply them
    host_changed = bool(existing and str(existing.get("host") or "").strip().lower() != clean_host)

    synced_filaments: List[Dict[str, Any]] = []
    synced_nozzles: List[Dict[str, Any]] = []
    unidentified_slots: List[Dict[str, str]] = []
    filaments_synced_at = ""
    if existing and not host_changed:
        raw_synced = existing.get("synced_filaments") if isinstance(existing.get("synced_filaments"), list) else []
        synced_filaments = [t for t in (_sanitize_tray_dict(x) for x in raw_synced[:_MAX_SYNCED_FILAMENTS]) if t is not None]
        raw_nozzles = existing.get("synced_nozzles") if isinstance(existing.get("synced_nozzles"), list) else []
        synced_nozzles = [n for n in (_sanitize_nozzle_dict(x) for x in raw_nozzles[:16]) if n is not None]
        unidentified_slots = _sanitize_unidentified_slots(existing.get("unidentified_slots"))
        filaments_synced_at = str(existing.get("filaments_synced_at") or "")

    if "selected_filament_slot" in payload:
        selected_filament_slot = _normalize_selected_filament_slot(payload.get("selected_filament_slot"))
    elif existing and not host_changed:
        selected_filament_slot = _normalize_selected_filament_slot(existing.get("selected_filament_slot"))
    else:
        selected_filament_slot = ""

    if selected_filament_slot and selected_filament_slot not in ("printer_default", "auto_match"):
        matched_tray = next((t for t in synced_filaments if t["slot_key"] == selected_filament_slot), None)
        if matched_tray is not None:
            if "use_ams" not in payload:
                use_ams = bool(matched_tray["use_ams"])
            if "ams_slot" not in payload:
                ams_slot = int(matched_tray["ams_slot"])
        else:
            parsed_slot = _parse_slot_key(selected_filament_slot)
            if parsed_slot is not None:
                if "use_ams" not in payload:
                    use_ams = parsed_slot[0]
                if "ams_slot" not in payload:
                    ams_slot = parsed_slot[1]

    def _resolve_secret(field: str, clear_flag: str) -> str:
        if payload.get(clear_flag) is True:
            return ""
        if field in payload and str(payload.get(field) or "").strip():
            return str(payload[field]).strip()[:256]
        if existing and not host_changed:
            return str(existing.get(field) or "")
        return ""

    record: Dict[str, Any] = {
        "id": conn_id,
        "name": name,
        "protocol": protocol,
        "host": clean_host,
        "port": port_num,
        "mqtt_port": mqtt_port,
        "use_tls": bool(payload.get("use_tls", (existing or {}).get("use_tls", protocol == "bambu_lan"))),
        "verify_tls": bool(payload.get("verify_tls", (existing or {}).get("verify_tls", protocol != "bambu_lan"))),
        "profile_id": profile_id,
        "slicer_id": slicer_id,
        "layer_height_mm": layer_height_mm,
        "material_override": mat_override,
        "allow_auto_supports": bool(payload.get("allow_auto_supports", (existing or {}).get("allow_auto_supports", False))),
        "overhang_auto_print_limit_pct": round(overhang_limit, 1),
        "use_ams": use_ams,
        "ams_slot": ams_slot,
        "selected_filament_slot": selected_filament_slot,
        "synced_filaments": synced_filaments,
        "synced_nozzles": synced_nozzles,
        "unidentified_slots": unidentified_slots,
        "filaments_synced_at": filaments_synced_at,
        "bed_leveling": bool(payload.get("bed_leveling", (existing or {}).get("bed_leveling", True))),
        "timelapse": bool(payload.get("timelapse", (existing or {}).get("timelapse", False))),
        "auto_dispatch_mode": auto_mode,
        "fallback_when_no_slicer": fallback_mode,
        "enabled": bool(payload.get("enabled", (existing or {}).get("enabled", True))),
        "allow_loopback": allow_loopback,
        "serial": _resolve_secret("serial", "clear_serial"),
        "access_code": _resolve_secret("access_code", "clear_access_code"),
        "api_key": _resolve_secret("api_key", "clear_api_key"),
        "username": _resolve_secret("username", "clear_username"),
        "password": _resolve_secret("password", "clear_password"),
        "updated_at": _now_iso(),
    }

    if existing is not None:
        idx = store["connections"].index(existing)
        store["connections"][idx] = record
    else:
        store["connections"].append(record)

    if payload.get("set_default") is True or not store["default_connection_id"]:
        store["default_connection_id"] = conn_id

    _save_store(store)
    return {
        "ok": True,
        "connection": sanitize_connection_public(record),
        **list_connections_payload(),
    }


def delete_connection(conn_id: str) -> Dict[str, Any]:
    clean = str(conn_id or "").strip()
    store = _load_store()
    before = len(store["connections"])
    store["connections"] = [c for c in store["connections"] if str(c.get("id") or "") != clean]
    if len(store["connections"]) == before:
        raise FileNotFoundError(f"Printer connection '{clean}' not found")
    if store["default_connection_id"] == clean:
        store["default_connection_id"] = str(store["connections"][0]["id"]) if store["connections"] else ""
    _save_store(store)
    return {"ok": True, "deleted": clean, **list_connections_payload()}


def _persist_synced_filaments(
    conn_id: str,
    filaments: Optional[List[Dict[str, Any]]],
    nozzles: Optional[List[Dict[str, Any]]] = None,
    unidentified_slots: Optional[List[Dict[str, str]]] = None,
) -> Optional[Dict[str, Any]]:
    """Cache printer telemetry; `None` keeps the value already stored."""
    clean = str(conn_id or "").strip()
    if not clean:
        return None
    store = _load_store()
    idx = next((i for i, c in enumerate(store["connections"]) if str(c.get("id") or "") == clean), None)
    if idx is None:
        return None
    rec = dict(store["connections"][idx])
    if filaments is not None:
        rec["synced_filaments"] = [
            t for t in (_sanitize_tray_dict(x) for x in filaments[:_MAX_SYNCED_FILAMENTS]) if t is not None
        ]
        rec["filaments_synced_at"] = _now_iso()
    if unidentified_slots is not None:
        rec["unidentified_slots"] = _sanitize_unidentified_slots(unidentified_slots)
    if nozzles:
        sanitized_noz = [n for n in (_sanitize_nozzle_dict(x) for x in nozzles[:16]) if n is not None]
        if sanitized_noz:
            rec["synced_nozzles"] = sanitized_noz
    store["connections"][idx] = rec
    _save_store(store)
    return rec


def list_synced_filaments_payload(conn_id: Optional[str] = None) -> Dict[str, Any]:
    """Read cached synced filaments and nozzles from `_printer_connections.json` without network I/O."""
    req_id = None if conn_id in (None, "", "active") else str(conn_id).strip()
    conn = get_active_connection_raw(req_id)
    if conn is None:
        return {
            "ok": True,
            "has_connection": False,
            "connection_id": "",
            "connection_name": "",
            "protocol": "",
            "synced_at": "",
            "selected_filament_slot": "",
            "use_ams": False,
            "ams_slot": 0,
            "filaments": [],
            "synced_nozzles": [],
            "unidentified_slots": [],
            "count": 0,
        }
    pub = sanitize_connection_public(conn)
    fils = pub["synced_filaments"]
    return {
        "ok": True,
        "has_connection": True,
        "connection_id": pub["id"],
        "connection_name": pub["name"],
        "protocol": pub["protocol"],
        "synced_at": pub["filaments_synced_at"],
        "selected_filament_slot": pub["selected_filament_slot"],
        "use_ams": pub["use_ams"],
        "ams_slot": pub["ams_slot"],
        "filaments": fils,
        "synced_nozzles": pub["synced_nozzles"],
        "unidentified_slots": pub["unidentified_slots"],
        "count": len(fils),
    }


def resolve_filament_selection(
    conn: Dict[str, Any],
    *,
    slot_key: Optional[str] = None,
    material: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve explicit, auto-matched, or connection-default filament tray selection."""
    synced_raw = conn.get("synced_filaments") if isinstance(conn.get("synced_filaments"), list) else []
    synced = [t for t in (_sanitize_tray_dict(x) for x in synced_raw[:_MAX_SYNCED_FILAMENTS]) if t is not None]
    default_use_ams = bool(conn.get("use_ams", False))
    default_slot = _normalize_ams_slot(conn.get("ams_slot", 0), 0)

    req_key = _normalize_selected_filament_slot(slot_key)
    saved_key = _normalize_selected_filament_slot(conn.get("selected_filament_slot"))
    eff_key = req_key if (req_key and req_key != "printer_default") else saved_key

    planned_mat = str(material or "").strip()
    planned_fam = _base_material_family(planned_mat)

    def _from_tray(tray: Dict[str, Any], *, match_mode: str) -> Dict[str, Any]:
        tray_fam = _base_material_family(tray["material"])
        mismatch = bool(planned_fam and tray_fam and planned_fam != tray_fam)
        return {
            "matched": True,
            "match_mode": match_mode,
            "slot_key": tray["slot_key"],
            "use_ams": bool(tray["use_ams"]),
            "ams_slot": int(tray["ams_slot"]),
            "filament_id": str(tray.get("filament_id") or ""),
            "filament_name": str(tray.get("filament_name") or tray["material"]),
            "material": str(tray["material"]),
            "color_hex": str(tray.get("color_hex") or ""),
            "color_name": str(tray.get("color_name") or ""),
            "remain_pct": tray.get("remain_pct"),
            "label": format_filament_label(tray),
            "material_mismatch": mismatch,
            "planned_material": planned_mat,
            "auto_match_missed": False,
            "explicit_unverified": False,
        }

    if eff_key == "auto_match":
        candidates = [
            t for t in synced
            if planned_fam and _base_material_family(t["material"]) == planned_fam
        ]
        if candidates:
            best = sorted(
                candidates,
                key=lambda t: (
                    0 if t.get("is_active") else 1,
                    -(t["remain_pct"] if t.get("remain_pct") is not None else 50),
                    int(t.get("ams_slot", 0)),
                ),
            )[0]
            return _from_tray(best, match_mode="auto_match")
        return {
            "matched": False,
            "match_mode": "auto_match",
            "slot_key": "auto_match",
            "use_ams": default_use_ams,
            "ams_slot": default_slot,
            "filament_id": "",
            "filament_name": "",
            "material": planned_mat,
            "color_hex": "",
            "color_name": "",
            "remain_pct": None,
            "label": "",
            "material_mismatch": False,
            "planned_material": planned_mat,
            "auto_match_missed": True,
            "explicit_unverified": False,
        }

    if eff_key and eff_key != "printer_default":
        match = next((t for t in synced if t["slot_key"] == eff_key), None)
        if match is not None:
            return _from_tray(match, match_mode="explicit")
        parsed_slot = _parse_slot_key(eff_key)
        if parsed_slot is not None:
            return {
                "matched": False,
                "match_mode": "explicit_unverified",
                "slot_key": eff_key,
                "use_ams": parsed_slot[0],
                "ams_slot": parsed_slot[1],
                "filament_id": "",
                "filament_name": "",
                "material": planned_mat,
                "color_hex": "",
                "color_name": "",
                "remain_pct": None,
                "label": eff_key,
                "material_mismatch": False,
                "planned_material": planned_mat,
                "auto_match_missed": False,
                "explicit_unverified": True,
            }

    return {
        "matched": False,
        "match_mode": "printer_default",
        "slot_key": "printer_default",
        "use_ams": default_use_ams,
        "ams_slot": default_slot,
        "filament_id": "",
        "filament_name": "",
        "material": planned_mat,
        "color_hex": "",
        "color_name": "",
        "remain_pct": None,
        "label": "",
        "material_mismatch": False,
        "planned_material": planned_mat,
        "auto_match_missed": False,
        "explicit_unverified": False,
    }


# ---------------------------------------------------------------------------
# Allowlisted Local Slicer CLI Detection & Headless Slicing
# ---------------------------------------------------------------------------
def detect_slicer_clis() -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for spec in _SLICER_BIN_SPECS:
        found_bin: Optional[str] = None
        if sys.platform == "darwin":
            for mp in spec["mac_bins"]:
                p = Path(mp)
                if p.is_file() and os.access(p, os.X_OK):
                    found_bin = str(p)
                    break
        if found_bin is None:
            for name in spec["cli_names"]:
                hit = shutil.which(name)
                if hit:
                    found_bin = hit
                    break
        app_root: Optional[Path] = None
        if found_bin and ".app/Contents/MacOS/" in found_bin:
            app_root = Path(found_bin.split(".app/Contents/MacOS/", 1)[0] + ".app")
        results.append({
            "id": spec["id"],
            "name": spec["name"],
            "family": spec["family"],
            "installed": found_bin is not None,
            "path": found_bin,
            "profiles_available": bool(
                app_root and (app_root / "Contents" / "Resources" / "profiles" / "BBL").is_dir()
            ),
        })
    return results


def _pick_slicer_cli(slicer_id: str, protocol: str) -> Optional[Dict[str, Any]]:
    req = str(slicer_id or "auto").strip().lower()
    if req == "none":
        return None
    installed = [s for s in detect_slicer_clis() if s["installed"]]
    if not installed:
        return None
    if req != "auto":
        return next((s for s in installed if s["id"] == req), None)
    preferred = ("bambu_studio", "orca_slicer", "prusa_slicer") if protocol == "bambu_lan" else ("orca_slicer", "prusa_slicer", "bambu_studio")
    for pid in preferred:
        hit = next((s for s in installed if s["id"] == pid), None)
        if hit is not None:
            return hit
    return installed[0]


@functools.lru_cache(maxsize=8)
def _index_bbl_filament_bases(fil_dir_str: str) -> Tuple[Dict[str, Tuple[str, ...]], Dict[str, Tuple[str, ...]]]:
    """Scan Bambu/Orca `@base.json` filament presets once per directory for exact ID & name matching."""
    fil_dir = Path(fil_dir_str)
    by_id: Dict[str, List[str]] = {}
    by_name: Dict[str, List[str]] = {}
    if not fil_dir.is_dir():
        return {}, {}
    for p in sorted(fil_dir.rglob("*@base.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        base_name = str(data.get("name") or p.stem).strip()
        if not base_name:
            continue
        fid = str(data.get("filament_id") or "").strip().upper()
        if fid:
            by_id.setdefault(fid, [])
            if base_name not in by_id[fid]:
                by_id[fid].append(base_name)
        disp = re.sub(r"\s*@base$", "", base_name, flags=re.IGNORECASE).strip().lower()
        if disp:
            by_name.setdefault(disp, [])
            if base_name not in by_name[disp]:
                by_name[disp].append(base_name)
    return (
        {k: tuple(v) for k, v in by_id.items()},
        {k: tuple(v) for k, v in by_name.items()},
    )


def _filament_compatible_with_nozzle(filename: str, nozzle_s: str) -> bool:
    """Reject filament profiles pinned to a DIFFERENT nozzle diameter than `nozzle_s`."""
    m = re.search(r"\b(\d\.\d)\s+nozzle\b", filename.lower())
    if m is None:
        return True
    return m.group(1) == nozzle_s


def _find_bbl_filament_for_bases(
    fil_dir: Path,
    base_names: Tuple[str, ...],
    tags: Tuple[str, ...],
    *,
    nozzle_s: str = "0.4",
) -> Optional[Path]:
    if not base_names or not tags:
        return None
    base_set = {b.lower() for b in base_names}
    base_prefixes = tuple(re.sub(r"\s*@base$", "", b, flags=re.IGNORECASE).strip().lower() for b in base_names)
    for tag in tags:
        exact_noz: List[Path] = []
        generic_tag: List[Path] = []
        for p in sorted(fil_dir.rglob(f"*@BBL {tag}*.json")):
            if not _filament_compatible_with_nozzle(p.name, nozzle_s):
                continue
            if f" {nozzle_s} nozzle" in p.name.lower():
                exact_noz.append(p)
            else:
                generic_tag.append(p)
        for group in (exact_noz, generic_tag):
            # First pass: exact JSON "inherits" match
            for p in group:
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                inherits = str(data.get("inherits") or "").strip().lower()
                if inherits and inherits in base_set:
                    return p
            # Second pass: filename stem prefix match
            for p in group:
                low_name = p.name.lower()
                if any(pref and low_name.startswith(pref) for pref in base_prefixes):
                    return p
    return None


_HEX_RGB_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_INFILL_PATTERN_TO_BBL = {
    "gyroid": "gyroid",
    "cubic": "cubic",
    "adaptive_cubic": "adaptivecubic",
    "rectilinear": "zig-zag",
}
_SUPPORT_STYLE_MAP = {
    "none": ("tree(auto)", "default", "0"),
    "tree_slim": ("tree(auto)", "tree_slim", "1"),
    "tree_auto": ("tree(auto)", "default", "1"),
    "tree_strong": ("tree(auto)", "tree_strong", "1"),
    "normal_snug": ("normal(auto)", "snug", "1"),
}
_PRINT_PREP_PROCESS_KEYS = (
    "layer_height",
    "wall_loops",
    "sparse_infill_density",
    "sparse_infill_pattern",
    "enable_support",
    "support_type",
    "support_style",
    "support_threshold_angle",
    "support_on_build_plate_only",
    "support_top_z_distance",
    "support_interface_top_layers",
    "brim_type",
    "brim_width",
    "elefant_foot_compensation",
    "outer_wall_speed",
    "default_acceleration",
    "detect_thin_wall",
)


def _normalize_nozzle_str(nozzle_mm: Any) -> str:
    try:
        val = float(nozzle_mm)
    except (TypeError, ValueError):
        val = 0.4
    if val <= 0.25:
        return "0.2"
    if val >= 0.75:
        return "0.8"
    if val >= 0.55:
        return "0.6"
    return "0.4"


@functools.lru_cache(maxsize=12)
def _index_bbl_dir_profiles(search_dir_str: str) -> Dict[str, Dict[str, Any]]:
    search_dir = Path(search_dir_str)
    by_name: Dict[str, Dict[str, Any]] = {}
    if not search_dir.is_dir():
        return by_name
    for p in sorted(search_dir.rglob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and data.get("name"):
            by_name[str(data["name"])] = data
    return by_name


def _flatten_bbl_profile(leaf_path: Path, search_dir: Path) -> Dict[str, Any]:
    """Flatten a Bambu/Orca profile recursively across both `inherits` and `include`."""
    by_name = _index_bbl_dir_profiles(str(search_dir))

    def _resolve(obj: Dict[str, Any], seen: set[str]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        parents: List[str] = []
        inh = obj.get("inherits")
        if isinstance(inh, str) and inh:
            parents.append(inh)
        inc = obj.get("include")
        if isinstance(inc, list):
            parents.extend(str(x) for x in inc if x)
        elif isinstance(inc, str) and inc:
            parents.append(inc)
        for pname in parents:
            if pname in seen or pname not in by_name:
                continue
            out.update(_resolve(by_name[pname], seen | {pname}))
        out.update({k: v for k, v in obj.items() if k not in ("inherits", "include")})
        return out

    cur = json.loads(leaf_path.read_text(encoding="utf-8"))
    if not isinstance(cur, dict):
        return {}
    return _resolve(cur, {str(cur.get("name") or "")})


def _seed_multi_extruder_nozzles(mach_flat: Dict[str, Any]) -> None:
    """Populate multi-extruder nozzle arrays so Bambu Studio CLI accepts H2C/H2D `.3mf` slicing."""
    raw_max = mach_flat.get("extruder_max_nozzle_count")
    raw_dia = mach_flat.get("nozzle_diameter")
    if isinstance(raw_max, list) and len(raw_max) > 1:
        counts = [max(1, int(x)) for x in raw_max]
    elif isinstance(raw_dia, list) and len(raw_dia) > 1:
        counts = [1] * len(raw_dia)
    else:
        return
    dias = raw_dia if isinstance(raw_dia, list) and raw_dia else ["0.4"] * len(counts)
    raw_vols = mach_flat.get("default_nozzle_volume_type")
    vols = raw_vols if isinstance(raw_vols, list) and raw_vols else ["Standard"] * len(counts)
    exp_dias: List[str] = []
    exp_vols: List[str] = []
    stats: List[str] = []
    for idx, cnt in enumerate(counts):
        d = str(dias[idx] if idx < len(dias) else dias[-1])
        v = str(vols[idx] if idx < len(vols) else vols[-1])
        exp_dias.extend([d] * cnt)
        exp_vols.extend([v] * cnt)
        stats.append(f"{v}#{cnt}")
    mach_flat["extruder_nozzle_count"] = [str(c) for c in counts]
    mach_flat["extruder_nozzle_diameter"] = exp_dias
    mach_flat["extruder_nozzle_volume_type"] = exp_vols
    mach_flat["extruder_nozzle_slot"] = [str(k) for k in range(sum(counts))]
    mach_flat["extruder_nozzle_stats"] = stats
    mach_flat["extruder_nozzle_stats_new"] = list(stats)


def resolve_slicer_profiles(
    slicer_info: Dict[str, Any],
    *,
    profile_id: str,
    material: str,
    layer_height_mm: str,
    filament_id: Optional[str] = None,
    filament_name: Optional[str] = None,
    printer_name: Optional[str] = None,
    nozzle_mm: Optional[Any] = None,
) -> Optional[Dict[str, str]]:
    """Locate built-in Bambu/Orca system JSON profiles for headless CLI slicing."""
    bin_path = str(slicer_info.get("path") or "")
    if ".app/Contents/MacOS/" not in bin_path:
        return None
    app_root = Path(bin_path.split(".app/Contents/MacOS/", 1)[0] + ".app")
    bbl_root = app_root / "Contents" / "Resources" / "profiles" / "BBL"
    if not bbl_root.is_dir():
        return None

    nozzle_s = _normalize_nozzle_str(nozzle_mm) if nozzle_mm is not None else "0.4"
    tags = _PROFILE_TO_BBL_TAG.get(profile_id, ())
    base_machines = _PROFILE_TO_BBL_MACHINE.get(profile_id, ())
    pname_low = str(printer_name or "").lower()
    if profile_id == "bambu_h2d_h2c" and "h2c" in pname_low and "h2d" not in pname_low:
        tags = ("H2C", "H2D")
        base_machines = ("Bambu Lab H2C 0.4 nozzle.json", "Bambu Lab H2D 0.4 nozzle.json")

    machine_names: List[str] = []
    if nozzle_s != "0.4":
        machine_names.extend(m.replace("0.4 nozzle", f"{nozzle_s} nozzle") for m in base_machines)
    machine_names.extend(base_machines)

    machine_file: Optional[Path] = None
    mach_dir = bbl_root / "machine"
    if mach_dir.is_dir():
        for name in machine_names:
            cand = mach_dir / name
            if cand.is_file():
                machine_file = cand
                break
        if machine_file is None and tags:
            for tag in tags:
                for p in sorted(mach_dir.glob("*.json")):
                    if tag in p.name and f"{nozzle_s} nozzle" in p.name and "template" not in p.name.lower():
                        machine_file = p
                        break
                if machine_file is not None:
                    break
        if machine_file is None and tags and nozzle_s != "0.4":
            for p in sorted(mach_dir.glob("*.json")):
                if any(t in p.name for t in tags) and "0.4 nozzle" in p.name and "template" not in p.name.lower():
                    machine_file = p
                    break

    process_file: Optional[Path] = None
    proc_dir = bbl_root / "process"
    if proc_dir.is_dir() and tags:
        lh = str(layer_height_mm or "0.20")
        try:
            target_lh = float(lh)
        except ValueError:
            target_lh = 0.20
        for tag in tags:
            if nozzle_s != "0.4":
                cands = [
                    p for p in sorted(proc_dir.glob(f"*@BBL {tag} {nozzle_s} nozzle.json"))
                    if "template" not in p.name.lower()
                ]
            else:
                cands = [
                    p for p in sorted(proc_dir.glob(f"*@BBL {tag}.json"))
                    if "template" not in p.name.lower() and " nozzle" not in p.name.lower()
                ]
            if not cands:
                continue
            for pat in (
                f"{lh}mm Standard",
                f"{lh}mm Balanced Quality",
                f"{lh}mm Balanced Strength",
                f"{lh}mm High Quality",
                f"{lh}mm Strength",
                f"{lh}mm Optimal",
                f"{lh}mm",
            ):
                hit = next((p for p in cands if p.name.startswith(pat)), None)
                if hit is not None:
                    process_file = hit
                    break
            if process_file is None:
                def _lh_dist(p: Path) -> float:
                    m = re.match(r"^(\d+\.\d+)mm", p.name)
                    return abs(float(m.group(1)) - target_lh) if m else 9.9
                process_file = min(cands, key=_lh_dist)
            if process_file is not None:
                break

    mat_key = str(material or "petg").strip().lower()
    mat_label = _MATERIAL_MAP.get(mat_key, str(material or "PETG").strip().upper() or "PETG")
    filament_file: Optional[Path] = None
    filament_match_source = "generic_material"
    fil_dir = bbl_root / "filament"
    if fil_dir.is_dir() and tags:
        by_id, by_name = _index_bbl_filament_bases(str(fil_dir))
        clean_fid = str(filament_id or "").strip().upper()
        if clean_fid and clean_fid in by_id:
            hit = _find_bbl_filament_for_bases(fil_dir, by_id[clean_fid], tags, nozzle_s=nozzle_s)
            if hit is not None:
                filament_file = hit
                filament_match_source = "filament_id"

        clean_fname = str(filament_name or "").strip().lower()
        if filament_file is None and clean_fname:
            base_hits = list(by_name.get(clean_fname, ()))
            if not base_hits:
                for b_disp, b_list in by_name.items():
                    if clean_fname in b_disp or b_disp.endswith(clean_fname):
                        base_hits.extend(b_list)
            if base_hits:
                hit = _find_bbl_filament_for_bases(fil_dir, tuple(dict.fromkeys(base_hits)), tags, nozzle_s=nozzle_s)
                if hit is not None:
                    filament_file = hit
                    filament_match_source = "filament_name"
            if filament_file is None:
                for tag in tags:
                    matches = [
                        p for p in sorted(fil_dir.rglob(f"*@BBL {tag}*.json"))
                        if _filament_compatible_with_nozzle(p.name, nozzle_s) and clean_fname in p.name.lower()
                    ]
                    if matches:
                        matches.sort(key=lambda p: (0 if f" {nozzle_s} nozzle" in p.name.lower() else 1, p.name))
                        filament_file = matches[0]
                        filament_match_source = "filament_name"
                        break

        if filament_file is None:
            for tag in tags:
                for pat in (
                    f"Generic {mat_label} @BBL {tag} {nozzle_s} nozzle.json",
                    f"Generic {mat_label} @BBL {tag}.json",
                    f"Bambu {mat_label} Basic @BBL {tag} {nozzle_s} nozzle.json",
                    f"Bambu {mat_label} Basic @BBL {tag}.json",
                    f"*{mat_label}*{tag}*.json",
                ):
                    matches = [
                        p for p in sorted(fil_dir.glob(pat))
                        if _filament_compatible_with_nozzle(p.name, nozzle_s)
                    ]
                    if matches:
                        filament_file = matches[0]
                        filament_match_source = "generic_material"
                        break
                if filament_file is not None:
                    break

    if not (machine_file and process_file and filament_file):
        return None
    return {
        "machine": str(machine_file),
        "process": str(process_file),
        "filament": str(filament_file),
        "filament_match_source": filament_match_source,
    }


def _inspect_print_prep_3mf(path: Path) -> Tuple[bool, bool, Dict[str, Any], Dict[str, Any]]:
    """Inspect a Print Prep `.3mf` and check whether Bambu Studio can slice it natively without `--load-settings`."""
    if path.suffix.lower() != ".3mf" or not path.is_file() or path.is_symlink():
        return False, False, {}, {}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "Metadata/project_settings.config" not in names or "Metadata/orbitscan_print_prep.json" not in names:
                return False, False, {}, {}
            try:
                ps = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
            except Exception:
                ps = {}
            try:
                pp_meta = json.loads(zf.read("Metadata/orbitscan_print_prep.json").decode("utf-8"))
            except Exception:
                pp_meta = {}
    except (zipfile.BadZipFile, OSError):
        return False, False, {}, {}
    if not isinstance(ps, dict):
        ps = {}
    if not isinstance(pp_meta, dict):
        pp_meta = {}

    has_machine = bool(str(ps.get("gcode_flavor") or "").strip()) and bool(str(ps.get("machine_start_gcode") or "").strip())
    nozzles_ok = True
    raw_max = ps.get("extruder_max_nozzle_count")
    if isinstance(raw_max, list) and len(raw_max) > 1:
        try:
            counts = [max(1, int(x)) for x in raw_max]
        except (TypeError, ValueError):
            nozzles_ok = False
        else:
            enc = ps.get("extruder_nozzle_count") or []
            ens = ps.get("extruder_nozzle_slot") or []
            end = ps.get("extruder_nozzle_diameter") or []
            nozzles_ok = (
                isinstance(enc, list)
                and len(enc) == len(counts)
                and isinstance(ens, list)
                and len(ens) == sum(counts)
                and isinstance(end, list)
                and len(end) == sum(counts)
            )
    return True, bool(has_machine and nozzles_ok), ps, pp_meta


def _is_preconfigured_print_prep_3mf(path: Path) -> bool:
    """Return True when a `.3mf` is a natively sliceable Print Prep `.3mf` with complete machine & nozzle metadata."""
    return _inspect_print_prep_3mf(path)[1]


def _scale_list_setting(existing: Any, value: Any) -> Any:
    if isinstance(existing, list) and len(existing) > 0:
        scalar = value[0] if isinstance(value, list) and value else value
        return [str(scalar)] * len(existing)
    if isinstance(value, list) and len(value) > 0:
        return str(value[0])
    return str(value)


def _extract_print_prep_process_overrides(
    proc_flat: Dict[str, Any],
    ps: Dict[str, Any],
    pp_meta: Dict[str, Any],
) -> Dict[str, Any]:
    """Extract Print Prep process overrides from embedded `project_settings.config` or `recommended_settings`."""
    overrides: Dict[str, Any] = {}
    rec = pp_meta.get("recommended_settings") if isinstance(pp_meta.get("recommended_settings"), dict) else {}
    if rec:
        sup_key = str(rec.get("support_type") or "tree_slim").strip().lower()
        sup_type, sup_style, sup_enable = _SUPPORT_STYLE_MAP.get(sup_key, ("tree(auto)", "tree_slim", "1"))
        brim_mm = int(rec.get("brim_mm") or 0)
        infill_pat = _INFILL_PATTERN_TO_BBL.get(str(rec.get("infill_pattern") or "gyroid"), "gyroid")
        outer_speed = str(int(rec.get("outer_wall_speed_mm_s") or 80))
        accel_cap = str(int(rec.get("tall_part_accel_cap_mm_s2") or 3500))
        overrides.update({
            "layer_height": str(rec.get("layer_height_mm") or "0.20"),
            "wall_loops": str(int(rec.get("walls") or 4)),
            "sparse_infill_density": f"{int(rec.get('infill_pct') or 20)}%",
            "sparse_infill_pattern": infill_pat,
            "enable_support": sup_enable,
            "support_type": sup_type,
            "support_style": sup_style,
            "support_threshold_angle": str(int(rec.get("support_threshold_deg") or 30)),
            "support_on_build_plate_only": "1" if rec.get("support_on_build_plate_only", True) else "0",
            "support_top_z_distance": f"{float(rec.get('support_top_z_mm') or 0.24):.2f}",
            "support_interface_top_layers": str(
                int(rec.get("support_interface_layers") if rec.get("support_interface_layers") is not None else 2)
            ),
            "brim_type": "outer_only" if brim_mm > 0 else "no_brim",
            "brim_width": str(brim_mm),
            "elefant_foot_compensation": f"{float(rec.get('elephant_foot_comp_mm') if rec.get('elephant_foot_comp_mm') is not None else 0.15):.2f}",
            "outer_wall_speed": _scale_list_setting(proc_flat.get("outer_wall_speed"), outer_speed),
            "default_acceleration": _scale_list_setting(proc_flat.get("default_acceleration"), accel_cap),
            "detect_thin_wall": "1" if rec.get("detect_thin_wall", True) else "0",
        })
    for key in _PRINT_PREP_PROCESS_KEYS:
        if key not in ps or ps[key] is None:
            continue
        if key in ("outer_wall_speed", "default_acceleration"):
            overrides[key] = _scale_list_setting(proc_flat.get(key), ps[key])
        else:
            overrides[key] = ps[key]
    return overrides


def _extract_3mf_mesh_to_stl(src_3mf: Path, dst_stl: Path) -> Path:
    """Extract clean mesh geometry from a `.3mf` into an STL so partial metadata cannot crash Bambu Studio CLI."""
    try:
        import trimesh

        mesh = trimesh.load(str(src_3mf), force="mesh")
        if hasattr(mesh, "export") and len(getattr(mesh, "faces", ())) > 0:
            mesh.export(str(dst_stl))
            if dst_stl.is_file() and dst_stl.stat().st_size > 0:
                return dst_stl
    except Exception:
        pass
    return src_3mf


def _norm_cfg_val(v: Any) -> str:
    if isinstance(v, list):
        return str(v[0]) if v else ""
    return str(v)


def _stamp_different_settings_3mf(
    path_3mf: Path,
    bbl_root: Optional[Path],
    proc_overrides: Dict[str, Any],
    *,
    extra_filament_keys: Sequence[str] = (),
    extra_machine_keys: Sequence[str] = (),
) -> None:
    """Stamp `different_settings_to_system` so Bambu Studio GUI shows Print Prep overrides on open."""
    if not path_3mf.is_file() or path_3mf.is_symlink():
        return
    try:
        with zipfile.ZipFile(path_3mf, "r") as zin:
            if "Metadata/project_settings.config" not in zin.namelist():
                return
            cfg = json.loads(zin.read("Metadata/project_settings.config").decode("utf-8"))
            if not isinstance(cfg, dict):
                return
            sys_cfg: Dict[str, Any] = {}
            preset = str(cfg.get("print_settings_id") or "").strip()
            if bbl_root is not None and preset:
                proc_dir = bbl_root / "process"
                cand = proc_dir / f"{preset}.json"
                if cand.is_file():
                    try:
                        sys_cfg = _flatten_bbl_profile(cand, proc_dir)
                    except Exception:
                        sys_cfg = {}
            skip = {
                "name", "from", "inherits", "include", "version", "setting_id",
                "print_settings_id", "different_settings_to_system", "compatible_printers",
            }
            proc_diff = sorted(
                k for k in proc_overrides
                if k not in skip and k in cfg and (not sys_cfg or k not in sys_cfg or _norm_cfg_val(cfg[k]) != _norm_cfg_val(sys_cfg[k]))
            )
            ds = list(cfg.get("different_settings_to_system") or ["", "", ""])
            while len(ds) < 3:
                ds.append("")

            def _merge(idx: int, keys: Sequence[str]) -> None:
                if not keys:
                    return
                existing = [x for x in str(ds[idx] or "").split(";") if x]
                ds[idx] = ";".join(sorted(set(existing) | set(keys)))

            _merge(0, proc_diff)
            _merge(1, extra_filament_keys)
            _merge(2, extra_machine_keys)
            cfg["different_settings_to_system"] = ds
            new_bytes = json.dumps(cfg, indent=4).encode("utf-8")
            tmp_path = path_3mf.with_name(f".{path_3mf.name}.diff.tmp")
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    if item.filename == "Metadata/project_settings.config":
                        zout.writestr(item, new_bytes)
                    else:
                        zout.writestr(item, zin.read(item.filename))
        os.replace(tmp_path, path_3mf)
    except Exception:
        pass


def _extract_slice_summary(path_3mf: Path) -> Dict[str, Any]:
    """Read compact `support_used` / time / weight / nozzle telemetry from a sliced `.gcode.3mf`."""
    if path_3mf.suffix.lower() != ".3mf" or not path_3mf.is_file() or path_3mf.is_symlink():
        return {}
    try:
        with zipfile.ZipFile(path_3mf, "r") as zf:
            if "Metadata/slice_info.config" not in zf.namelist():
                return {}
            root = ET.fromstring(zf.read("Metadata/slice_info.config"))
    except Exception:
        return {}
    meta: Dict[str, str] = {}
    for elem in root.findall(".//plate/metadata"):
        k = elem.attrib.get("key")
        v = elem.attrib.get("value")
        if k and v is not None:
            meta[k] = v
    summary: Dict[str, Any] = {}
    if "support_used" in meta:
        summary["support_used"] = meta["support_used"].strip().lower() == "true"
    if "prediction" in meta:
        try:
            summary["prediction_s"] = int(float(meta["prediction"]))
        except ValueError:
            pass
    if "weight" in meta:
        try:
            summary["weight_g"] = round(float(meta["weight"]), 2)
        except ValueError:
            pass
    if "nozzle_diameters" in meta:
        summary["nozzle_diameters"] = meta["nozzle_diameters"].strip()
    return summary


def _filament_entry_is_used(elem: ET.Element) -> bool:
    """Return False only when slice metadata shows this filament was unused."""
    usage_vals: List[float] = []
    for attr in ("used_g", "used_m"):
        raw = elem.attrib.get(attr)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            usage_vals.append(float(raw))
        except ValueError:
            pass
    if usage_vals:
        return any(v > 0.0 for v in usage_vals)
    directly = str(elem.attrib.get("directly_used") or "").strip().lower()
    if directly == "false":
        return False
    return True


def sliced_filament_types(path: Path) -> List[str]:
    """The material of every filament a sliced `.gcode.3mf` really uses, e.g. `["PETG", "PLA"]`."""
    if path.suffix.lower() != ".3mf" or not path.is_file() or path.is_symlink():
        return []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            root = ET.fromstring(zf.read("Metadata/slice_info.config"))
    except Exception:
        return []
    # A file can hold several plates that use the same filament, and unused entries may appear on a plate.
    used: Dict[str, str] = {}
    for i, f in enumerate(root.findall(".//plate/filament")):
        if not _filament_entry_is_used(f):
            continue
        fid = f.attrib.get("id", str(i))
        if fid not in used:
            used[fid] = f.attrib.get("type") or "?"
    return list(used.values())


def validate_sliced_artifact(path: Path) -> Tuple[bool, str]:
    """Validate that a sliced `.gcode.3mf` or `.gcode` file is non-empty and actually contains G-code."""
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        return False, "Sliced output file is missing or empty."
    low = path.name.lower()
    if low.endswith(".3mf"):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = zf.namelist()
                gcode_entries = [n for n in names if n.startswith("Metadata/plate_") and n.endswith(".gcode")]
                if not gcode_entries:
                    return False, "Exported .3mf does not contain sliced Metadata/plate_*.gcode."
                if zf.getinfo(gcode_entries[0]).file_size <= 0:
                    return False, "Sliced G-code entry inside .3mf is empty."
                return True, gcode_entries[0]
        except zipfile.BadZipFile:
            return False, "Exported .3mf archive is invalid."
    if low.endswith(".gcode"):
        return True, path.name
    return False, f"Unsupported sliced output format: {path.suffix}"


_BAMBU_PREFS_CONFIGURED = False


def _ensure_bambu_headless_prefs_macos() -> None:
    """Best-effort guard disabling macOS persistent-UI crash dialogs before headless BambuStudio CLI runs."""
    global _BAMBU_PREFS_CONFIGURED
    if _BAMBU_PREFS_CONFIGURED:
        return
    if sys.platform != "darwin" or "PYTEST_CURRENT_TEST" in os.environ:
        return
    if os.environ.get("ORBITSCAN_SKIP_SLICER_LAUNCH") == "1":
        return
    _BAMBU_PREFS_CONFIGURED = True
    try:
        process_launcher.run_cmd(
            ["defaults", "write", "com.bambulab.bambu-studio", "ApplePersistenceIgnoreState", "-bool", "YES"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


async def slice_model_for_printer(
    model_path: Path,
    out_dir: Path,
    conn: Dict[str, Any],
    *,
    session_material: str = "PETG",
) -> Dict[str, Any]:
    """Slice a model via an allowlisted local slicer CLI, returning `{sliced, output_path, fallback_reason}`."""
    slicer_info = _pick_slicer_cli(str(conn.get("slicer_id") or "auto"), str(conn.get("protocol") or "bambu_lan"))
    if slicer_info is None:
        return {
            "sliced": False,
            "slicer_used": None,
            "output_path": None,
            "fallback_reason": "No supported local slicer CLI (Bambu Studio, OrcaSlicer, PrusaSlicer) is installed or enabled.",
        }

    eff_material = (
        session_material
        if str(conn.get("material_override") or "match_project") == "match_project"
        else str(conn.get("material_override"))
    )
    # The slicer runs from a scratch directory, so its path arguments must be absolute.
    model_path, out_dir = Path(os.path.abspath(model_path)), Path(os.path.abspath(out_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = _SAFE_FILENAME_RE.sub("_", model_path.stem).strip("._") or "orbitscan_part"

    filament_preset_name: Optional[str] = None
    filament_match_source: Optional[str] = None
    stamp_bbl_root: Optional[Path] = None
    stamp_proc_overrides: Dict[str, Any] = {}
    stamp_fil_keys: List[str] = []
    stamp_mach_keys: List[str] = []
    with tempfile.TemporaryDirectory(prefix="orbitscan_slice_cfg_", dir=str(out_dir)) as cfg_td:
        cfg_dir = Path(cfg_td)
        if slicer_info["family"] == "bambu":
            out_path = out_dir / f"{stem}.gcode.3mf"
            is_print_prep, is_sliceable_native, pp_ps, pp_meta = _inspect_print_prep_3mf(model_path)
            if is_sliceable_native:
                # Preserve all Print Prep embedded nozzle, filament, support, wall, infill, and brim settings.
                filament_preset_name = "embedded_print_prep_3mf"
                filament_match_source = "embedded_print_prep_3mf"
                argv = [
                    str(slicer_info["path"]),
                    "--allow-mix-temp",
                    "--ensure-on-bed",
                    "--slice", "0",
                    "--export-3mf", str(out_path),
                    str(model_path),
                ]
            else:
                resolved = conn.get("_resolved_filament") if isinstance(conn.get("_resolved_filament"), dict) else None
                if resolved is None:
                    resolved = resolve_filament_selection(conn, material=eff_material)
                prof_material = eff_material
                prof_fid: Optional[str] = None
                prof_fname: Optional[str] = None
                if resolved.get("matched") and str(conn.get("material_override") or "match_project") == "match_project":
                    if resolved.get("material"):
                        prof_material = str(resolved["material"])
                    prof_fid = str(resolved.get("filament_id") or "") or None
                    prof_fname = str(resolved.get("filament_name") or "") or None
                rec = pp_meta.get("recommended_settings") if isinstance(pp_meta.get("recommended_settings"), dict) else {}
                printer_hint = str(
                    pp_ps.get("printer_model")
                    or pp_ps.get("printer_settings_id")
                    or conn.get("name")
                    or ""
                )
                nozzle_hint: Optional[Any] = None
                if is_print_prep:
                    if rec.get("nozzle_mm") is not None:
                        nozzle_hint = rec.get("nozzle_mm")
                    elif isinstance(pp_ps.get("nozzle_diameter"), list) and pp_ps["nozzle_diameter"]:
                        nozzle_hint = pp_ps["nozzle_diameter"][0]
                    elif pp_ps.get("nozzle_diameter"):
                        nozzle_hint = pp_ps["nozzle_diameter"]
                if nozzle_hint is None and conn.get("nozzle_mm") not in (None, ""):
                    nozzle_hint = conn.get("nozzle_mm")
                layer_h_hint = str(
                    (rec.get("layer_height_mm") or pp_ps.get("layer_height") or conn.get("layer_height_mm") or "0.20")
                    if is_print_prep
                    else (conn.get("layer_height_mm") or "0.20")
                )
                profiles = resolve_slicer_profiles(
                    slicer_info,
                    profile_id=str(conn.get("profile_id") or "bambu_h2d_h2c"),
                    material=prof_material,
                    layer_height_mm=layer_h_hint,
                    filament_id=prof_fid,
                    filament_name=prof_fname,
                    printer_name=printer_hint,
                    nozzle_mm=nozzle_hint,
                )
                if profiles is None:
                    return {
                        "sliced": False,
                        "slicer_used": slicer_info["name"],
                        "output_path": None,
                        "fallback_reason": (
                            f"No matching built-in system preset found in {slicer_info['name']} "
                            f"for {conn.get('profile_id')} / {prof_material} / {layer_h_hint}mm."
                        ),
                    }
                filament_preset_name = Path(profiles["filament"]).name
                filament_match_source = str(profiles.get("filament_match_source") or "generic_material")

                mach_path = Path(profiles["machine"])
                proc_path = Path(profiles["process"])
                fil_path = Path(profiles["filament"])
                if mach_path.is_file() and proc_path.is_file() and fil_path.is_file():
                    bbl_root = mach_path.parent.parent
                    stamp_bbl_root = bbl_root
                    mach_flat = _flatten_bbl_profile(mach_path, bbl_root / "machine")
                    _seed_multi_extruder_nozzles(mach_flat)
                    if prof_material.upper() not in ("PLA", "PVA"):
                        if mach_flat.get("curr_bed_type") != "Textured PEI Plate":
                            stamp_mach_keys.append("curr_bed_type")
                        mach_flat["curr_bed_type"] = "Textured PEI Plate"
                    proc_flat = _flatten_bbl_profile(proc_path, bbl_root / "process")
                    fil_flat = _flatten_bbl_profile(fil_path, bbl_root / "filament")
                    if is_print_prep:
                        stamp_proc_overrides = _extract_print_prep_process_overrides(proc_flat, pp_ps, pp_meta)
                        proc_flat.update(stamp_proc_overrides)
                        raw_col = pp_ps.get("filament_colour")
                        col_val = str(raw_col[0] if isinstance(raw_col, list) and raw_col else (raw_col or "")).strip().upper()
                        if _HEX_RGB_RE.match(col_val):
                            fil_flat["default_filament_colour"] = [col_val]
                            stamp_fil_keys.append("filament_colour")
                    mach_out = cfg_dir / "machine.json"
                    proc_out = cfg_dir / "process.json"
                    fil_out = cfg_dir / "filament.json"
                    mach_out.write_text(json.dumps(mach_flat), encoding="utf-8")
                    proc_out.write_text(json.dumps(proc_flat), encoding="utf-8")
                    fil_out.write_text(json.dumps(fil_flat), encoding="utf-8")
                    mach_arg, proc_arg, fil_arg = str(mach_out), str(proc_out), str(fil_out)
                else:
                    mach_arg, proc_arg, fil_arg = profiles["machine"], profiles["process"], profiles["filament"]

                slice_input = model_path
                if model_path.suffix.lower() == ".3mf" and os.environ.get("ORBITSCAN_SKIP_SLICER_LAUNCH") != "1":
                    slice_input = await asyncio.to_thread(
                        _extract_3mf_mesh_to_stl, model_path, cfg_dir / f"{stem}.stl"
                    )
                argv = [
                    str(slicer_info["path"]),
                    "--allow-mix-temp",
                    "--arrange", "1",
                    "--ensure-on-bed",
                    "--load-settings", f"{mach_arg};{proc_arg}",
                    "--load-filaments", fil_arg,
                    "--slice", "0",
                    "--export-3mf", str(out_path),
                    str(slice_input),
                ]
        else:
            out_path = out_dir / f"{stem}.gcode"
            argv = [
                str(slicer_info["path"]),
                "--export-gcode",
                "--output", str(out_path),
                str(model_path),
            ]

        if os.environ.get("ORBITSCAN_SKIP_SLICER_LAUNCH") == "1":
            return {
                "sliced": False,
                "slicer_used": slicer_info["name"],
                "output_path": None,
                "fallback_reason": "Slicer CLI launch skipped (ORBITSCAN_SKIP_SLICER_LAUNCH=1).",
                "argv_preview": argv,
            }

        try:
            if slicer_info["family"] == "bambu":
                await asyncio.to_thread(_ensure_bambu_headless_prefs_macos)
            proc = await process_launcher.create_async_proc(
                argv,
                cwd=str(cfg_dir),  # Bambu Studio drops a result.json into its working directory
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=180.0)
            if proc.returncode != 0:
                err_raw = stderr.decode("utf-8", errors="replace").strip()
                out_raw = stdout.decode("utf-8", errors="replace").strip()
                real_err_lines = [
                    ln.strip()
                    for ln in err_raw.splitlines()
                    if ln.strip() and "ApplePersistenceIgnoreState" not in ln
                ]
                if real_err_lines:
                    err_txt = " ".join(real_err_lines)[:300]
                else:
                    out_err_lines = [ln.strip() for ln in out_raw.splitlines() if "[error]" in ln.lower()]
                    if out_err_lines:
                        err_txt = " ".join(out_err_lines[-2:])[:300]
                    elif err_raw:
                        err_txt = err_raw[:300]
                    else:
                        err_txt = out_raw[-300:]
                return {
                    "sliced": False,
                    "slicer_used": slicer_info["name"],
                    "output_path": None,
                    "fallback_reason": f"{slicer_info['name']} exited with code {proc.returncode}: {err_txt}",
                }
        except asyncio.TimeoutError:
            return {
                "sliced": False,
                "slicer_used": slicer_info["name"],
                "output_path": None,
                "fallback_reason": f"{slicer_info['name']} headless slicing timed out after 180 s.",
            }
        except Exception as exc:
            return {
                "sliced": False,
                "slicer_used": slicer_info["name"],
                "output_path": None,
                "fallback_reason": f"{slicer_info['name']} launch failed: {str(exc)[:200]}",
            }

    ok, detail = validate_sliced_artifact(out_path)
    if not ok:
        return {
            "sliced": False,
            "slicer_used": slicer_info["name"],
            "output_path": None,
            "fallback_reason": detail,
        }
    if slicer_info["family"] == "bambu" and (stamp_proc_overrides or stamp_fil_keys or stamp_mach_keys):
        await asyncio.to_thread(
            _stamp_different_settings_3mf,
            out_path,
            stamp_bbl_root,
            stamp_proc_overrides,
            extra_filament_keys=stamp_fil_keys,
            extra_machine_keys=stamp_mach_keys,
        )
    slice_summary = await asyncio.to_thread(_extract_slice_summary, out_path) if out_path.suffix.lower() == ".3mf" else {}
    return {
        "sliced": True,
        "slicer_used": slicer_info["name"],
        "output_path": str(out_path),
        "gcode_entry": detail,
        "size_bytes": int(out_path.stat().st_size),
        "filament_preset": filament_preset_name,
        "filament_match_source": filament_match_source,
        "slice_summary": slice_summary,
    }


# ---------------------------------------------------------------------------
# Pure-Stdlib Async Bambu LAN MQTT 3.1.1 over TLS + Implicit FTPS
# ---------------------------------------------------------------------------
def _mqtt_encode_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


def _mqtt_encode_rem_len(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n % 128
        n //= 128
        if n > 0:
            byte |= 0x80
        out.append(byte)
        if n == 0:
            break
    return bytes(out)


def _mqtt_build_connect(client_id: str, username: str, password: str, keepalive_s: int = 15) -> bytes:
    var_hdr = _mqtt_encode_str("MQTT") + bytes([0x04, 0xC2]) + struct.pack("!H", keepalive_s)
    payload = _mqtt_encode_str(client_id) + _mqtt_encode_str(username) + _mqtt_encode_str(password)
    body = var_hdr + payload
    return b"\x10" + _mqtt_encode_rem_len(len(body)) + body


def _mqtt_build_subscribe(packet_id: int, topic: str) -> bytes:
    body = struct.pack("!H", packet_id) + _mqtt_encode_str(topic) + b"\x00"
    return b"\x82" + _mqtt_encode_rem_len(len(body)) + body


def _mqtt_build_publish(topic: str, payload_bytes: bytes) -> bytes:
    body = _mqtt_encode_str(topic) + payload_bytes
    return b"\x30" + _mqtt_encode_rem_len(len(body)) + body


async def _mqtt_read_packet(reader: asyncio.StreamReader) -> Tuple[int, bytes]:
    first = await reader.readexactly(1)
    pkt_type = first[0]
    mult = 1
    rem_len = 0
    for _ in range(4):
        b = (await reader.readexactly(1))[0]
        rem_len += (b & 0x7F) * mult
        if (b & 0x80) == 0:
            break
        mult *= 128
    if rem_len > _BAMBU_MAX_MQTT_FRAME:
        raise ValueError(f"MQTT packet exceeds {(_BAMBU_MAX_MQTT_FRAME // 1024)} KiB cap")
    body = await reader.readexactly(rem_len) if rem_len > 0 else b""
    return pkt_type, body


def _mqtt_parse_publish(pkt_type: int, body: bytes) -> Tuple[str, bytes]:
    if len(body) < 2:
        return "", b""
    topic_len = struct.unpack_from("!H", body, 0)[0]
    idx = 2 + topic_len
    if idx > len(body):
        return "", b""
    topic = body[2:idx].decode("utf-8", errors="replace")
    qos = (pkt_type >> 1) & 0x03
    if qos > 0:
        idx += 2
    return topic, body[idx:]


def _build_bambu_ssl_context(verify_tls: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not verify_tls:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def _bambu_mqtt_exchange(
    connect_host: str,
    mqtt_port: int,
    serial: str,
    access_code: str,
    *,
    verify_tls: bool = False,
    publish_payload: Optional[Dict[str, Any]] = None,
    wait_for_ams: bool = False,
    timeout_s: float = 8.0,
) -> Dict[str, Any]:
    ctx = _build_bambu_ssl_context(verify_tls)
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(connect_host, mqtt_port, ssl=ctx),
        timeout=timeout_s,
    )
    try:
        cid = f"orbitscan-{uuid.uuid4().hex[:8]}"
        writer.write(_mqtt_build_connect(cid, "bblp", access_code))
        await writer.drain()
        pkt_type, body = await asyncio.wait_for(_mqtt_read_packet(reader), timeout=timeout_s)
        if (pkt_type & 0xF0) != 0x20 or len(body) < 2 or body[1] != 0x00:
            code = body[1] if len(body) >= 2 else -1
            raise PermissionError(f"Bambu MQTT authentication refused (CONNACK code {code})")

        report_topic = f"device/{serial}/report"
        request_topic = f"device/{serial}/request"
        writer.write(_mqtt_build_subscribe(1, report_topic))
        await writer.drain()
        await asyncio.wait_for(_mqtt_read_packet(reader), timeout=timeout_s)

        if publish_payload is not None:
            writer.write(_mqtt_build_publish(request_topic, json.dumps(publish_payload).encode("utf-8")))
        else:
            pushall = {"pushing": {"sequence_id": "1", "command": "pushall"}}
            writer.write(_mqtt_build_publish(request_topic, json.dumps(pushall).encode("utf-8")))
        await writer.drain()

        merged_print: Dict[str, Any] = {}
        deadline = asyncio.get_running_loop().time() + timeout_s
        while asyncio.get_running_loop().time() < deadline:
            remaining = max(0.2, deadline - asyncio.get_running_loop().time())
            try:
                pt, pb = await asyncio.wait_for(_mqtt_read_packet(reader), timeout=remaining)
            except asyncio.TimeoutError:
                break
            if (pt & 0xF0) != 0x30:
                continue
            _, data = _mqtt_parse_publish(pt, pb)
            try:
                parsed = json.loads(data.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and isinstance(parsed.get("print"), dict):
                merged_print.update(parsed["print"])
                if not wait_for_ams:
                    return {"print": merged_print}
                if any(k in merged_print for k in ("ams", "vt_tray", "vir_slot")):
                    return {"print": merged_print}
        return {"print": merged_print} if merged_print else {}
    finally:
        try:
            writer.write(b"\xe0\x00")
            await writer.drain()
        except Exception:
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


class _ImplicitFtpTls(ftplib.FTP_TLS):
    """Implicit FTPS (port 990) with TLS session reuse on the data connection for Bambu printers."""

    def connect(self, host: str = "", port: int = 990, timeout: float = -999, source_address=None):
        if host:
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -999:
            self.timeout = timeout
        if source_address is not None:
            self.source_address = source_address
        sock = socket.create_connection((self.host, self.port), self.timeout, source_address=self.source_address)
        self.af = sock.family
        self.sock = self.context.wrap_socket(sock, server_hostname=self.host)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd: str, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(
                conn,
                server_hostname=self.host,
                session=self.sock.session if isinstance(self.sock, ssl.SSLSocket) else None,
            )
        return conn, size


def _bambu_ftps_upload_sync(
    connect_host: str,
    port: int,
    access_code: str,
    local_path: Path,
    remote_name: str,
    *,
    verify_tls: bool = False,
    timeout_s: float = 60.0,
) -> Dict[str, Any]:
    ctx = _build_bambu_ssl_context(verify_tls)
    ftp = _ImplicitFtpTls(context=ctx)
    try:
        ftp.connect(connect_host, port, timeout=timeout_s)
        ftp.login("bblp", access_code)
        ftp.prot_p()
        with local_path.open("rb") as fp:
            ftp.storbinary(f"STOR /{remote_name}", fp)
        return {"ok": True, "remote_name": remote_name}
    finally:
        try:
            ftp.quit()
        except Exception:
            try:
                ftp.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Protocol Status Probes & Upload/Print Dispatchers
# ---------------------------------------------------------------------------
def _base_http_url(conn: Dict[str, Any], connect_ip: str) -> str:
    scheme = "https" if conn.get("use_tls") else "http"
    port = int(conn.get("port") or PROTOCOL_DEFAULT_PORTS.get(str(conn.get("protocol") or ""), 80))
    host_disp = f"[{connect_ip}]" if ":" in connect_ip else connect_ip
    default_port = 443 if scheme == "https" else 80
    return f"{scheme}://{host_disp}" if port == default_port else f"{scheme}://{host_disp}:{port}"


async def probe_printer_status(conn: Dict[str, Any], *, timeout_s: float = 8.0) -> Dict[str, Any]:
    """Probe live LAN printer status (online, idle state, temps, progress)."""
    protocol = str(conn.get("protocol") or "bambu_lan").lower()
    port = int(conn.get("port") or PROTOCOL_DEFAULT_PORTS.get(protocol, 80))
    allow_loopback = bool(conn.get("allow_loopback", False))
    resolve_dns = os.environ.get("ORBITSCAN_SKIP_PRINTER_DNS") != "1"
    try:
        clean_host, port_num, checked_ip = await validate_printer_host(
            str(conn.get("host") or ""),
            port,
            allow_loopback=allow_loopback,
            resolve_dns=resolve_dns,
        )
    except ValueError as exc:
        return {"connected": False, "printer_idle": False, "state": "invalid_host", "error": str(exc)}

    try:
        if protocol == "bambu_lan":
            serial = str(conn.get("serial") or "").strip()
            access_code = str(conn.get("access_code") or "").strip()
            if not serial or not access_code:
                return {
                    "connected": False,
                    "printer_idle": False,
                    "state": "missing_credentials",
                    "error": "Bambu LAN requires serial number and LAN access code.",
                }
            msg = await _bambu_mqtt_exchange(
                checked_ip,
                int(conn.get("mqtt_port") or 8883),
                serial,
                access_code,
                verify_tls=bool(conn.get("verify_tls", False)),
                timeout_s=timeout_s,
            )
            p = msg.get("print") if isinstance(msg.get("print"), dict) else {}
            gstate = str(p.get("gcode_state") or "UNKNOWN").upper()
            filaments = parse_bambu_filaments_from_print_report(p)
            nozzles = parse_bambu_nozzles_from_print_report(p)
            if (filaments or nozzles) and conn.get("id"):
                try:
                    _persist_synced_filaments(
                        str(conn["id"]),
                        filaments or None,
                        nozzles=nozzles or None,
                        unidentified_slots=parse_bambu_unidentified_slots(p) if filaments else None,
                    )
                except Exception:
                    pass
            return {
                "connected": bool(p),
                "printer_idle": gstate in _BAMBU_IDLE_STATES,
                "state": gstate.lower(),
                "nozzle_temp_c": p.get("nozzle_temper"),
                "bed_temp_c": p.get("bed_temper"),
                "progress_pct": p.get("mc_percent"),
                "subtask_name": p.get("subtask_name"),
                "filaments_count": len(filaments),
                "synced_filaments": filaments,
                "synced_nozzles": nozzles,
                "error": None if p else "Connected to Bambu MQTT, awaiting status report.",
            }

        base_url = _base_http_url(conn, checked_ip)
        verify = bool(conn.get("verify_tls", True)) if conn.get("use_tls") else True
        headers: Dict[str, str] = {"Host": clean_host if port_num in (80, 443) else f"{clean_host}:{port_num}"}
        auth = None
        if protocol == "moonraker":
            if conn.get("api_key"):
                headers["X-Api-Key"] = str(conn["api_key"])
            async with httpx.AsyncClient(timeout=timeout_s, verify=verify, follow_redirects=False) as client:
                resp = await client.get(
                    f"{base_url}/printer/objects/query?print_stats&extruder&heater_bed&webhooks",
                    headers=headers,
                )
                resp.raise_for_status()
                st = ((resp.json().get("result") or {}).get("status") or {})
                ps = st.get("print_stats") or {}
                wh = st.get("webhooks") or {}
                pstate = str(ps.get("state") or "unknown").lower()
                wh_state = str(wh.get("state") or "unknown").lower()
                return {
                    "connected": True,
                    "printer_idle": wh_state == "ready" and pstate in _MOONRAKER_IDLE_STATES,
                    "state": pstate,
                    "nozzle_temp_c": (st.get("extruder") or {}).get("temperature"),
                    "bed_temp_c": (st.get("heater_bed") or {}).get("temperature"),
                    "progress_pct": None,
                    "error": None,
                }

        if protocol == "octoprint":
            if conn.get("api_key"):
                headers["X-Api-Key"] = str(conn["api_key"])
            async with httpx.AsyncClient(timeout=timeout_s, verify=verify, follow_redirects=False) as client:
                resp = await client.get(f"{base_url}/api/printer", headers=headers)
                resp.raise_for_status()
                body = resp.json()
                flags = ((body.get("state") or {}).get("flags") or {})
                temps = body.get("temperature") or {}
                idle = bool(
                    flags.get("operational")
                    and flags.get("ready")
                    and not flags.get("printing")
                    and not flags.get("paused")
                )
                return {
                    "connected": True,
                    "printer_idle": idle,
                    "state": str((body.get("state") or {}).get("text") or "unknown").lower(),
                    "nozzle_temp_c": (temps.get("tool0") or {}).get("actual"),
                    "bed_temp_c": (temps.get("bed") or {}).get("actual"),
                    "progress_pct": None,
                    "error": None,
                }

        if protocol == "prusalink":
            if conn.get("api_key"):
                headers["X-Api-Key"] = str(conn["api_key"])
            elif conn.get("username") and conn.get("password"):
                auth = httpx.DigestAuth(str(conn["username"]), str(conn["password"]))
            async with httpx.AsyncClient(timeout=timeout_s, verify=verify, auth=auth, follow_redirects=False) as client:
                resp = await client.get(f"{base_url}/api/v1/status", headers=headers)
                resp.raise_for_status()
                body = resp.json()
                pr = body.get("printer") or {}
                job = body.get("job") or {}
                pstate = str(pr.get("state") or "UNKNOWN").upper()
                return {
                    "connected": True,
                    "printer_idle": pstate in _PRUSALINK_IDLE_STATES,
                    "state": pstate.lower(),
                    "nozzle_temp_c": pr.get("temp_nozzle"),
                    "bed_temp_c": pr.get("temp_bed"),
                    "progress_pct": job.get("progress"),
                    "error": None,
                }

        return {"connected": False, "printer_idle": False, "state": "unsupported", "error": f"Unknown protocol: {protocol}"}
    except Exception as exc:
        return {"connected": False, "printer_idle": False, "state": "offline", "error": str(exc)[:240]}


async def sync_printer_filaments(conn_id: Optional[str] = None, *, timeout_s: float = 10.0) -> Dict[str, Any]:
    """Connect to a saved Bambu LAN printer over MQTT TLS, read loaded AMS/spool filaments, and cache them."""
    req_id = None if conn_id in (None, "", "active") else str(conn_id).strip()
    conn = get_active_connection_raw(req_id)
    if conn is None:
        label = req_id or "active"
        raise FileNotFoundError(f"Printer connection '{label}' not found")
    protocol = str(conn.get("protocol") or "bambu_lan").lower()
    if protocol != "bambu_lan":
        raise ValueError(f"Filament sync currently requires a Bambu LAN connection (got '{protocol}').")
    serial = str(conn.get("serial") or "").strip()
    access_code = str(conn.get("access_code") or "").strip()
    if not serial or not access_code:
        raise ValueError("Bambu LAN requires serial number and LAN access code.")

    port = int(conn.get("port") or PROTOCOL_DEFAULT_PORTS.get(protocol, 990))
    allow_loopback = bool(conn.get("allow_loopback", False))
    resolve_dns = os.environ.get("ORBITSCAN_SKIP_PRINTER_DNS") != "1"
    _, _, checked_ip = await validate_printer_host(
        str(conn.get("host") or ""),
        port,
        allow_loopback=allow_loopback,
        resolve_dns=resolve_dns,
    )
    msg = await _bambu_mqtt_exchange(
        checked_ip,
        int(conn.get("mqtt_port") or 8883),
        serial,
        access_code,
        verify_tls=bool(conn.get("verify_tls", False)),
        wait_for_ams=True,
        timeout_s=timeout_s,
    )
    p = msg.get("print") if isinstance(msg.get("print"), dict) else {}
    filaments = parse_bambu_filaments_from_print_report(p)
    nozzles = parse_bambu_nozzles_from_print_report(p)
    updated_conn = _persist_synced_filaments(
        str(conn["id"]),
        filaments,
        nozzles=nozzles or None,
        unidentified_slots=parse_bambu_unidentified_slots(p),
    ) or conn
    pub = sanitize_connection_public(updated_conn)
    gstate = str(p.get("gcode_state") or "UNKNOWN").upper()
    return {
        "ok": True,
        "connection_id": pub["id"],
        "connection_name": pub["name"],
        "protocol": pub["protocol"],
        "synced_at": pub["filaments_synced_at"],
        "selected_filament_slot": pub["selected_filament_slot"],
        "filaments": pub["synced_filaments"],
        "synced_nozzles": pub["synced_nozzles"],
        "count": len(pub["synced_filaments"]),
        "status": {
            "connected": bool(p),
            "printer_idle": gstate in _BAMBU_IDLE_STATES,
            "state": gstate.lower(),
            "nozzle_temp_c": p.get("nozzle_temper"),
            "bed_temp_c": p.get("bed_temper"),
        },
        "connection": pub,
    }


async def upload_to_printer(
    conn: Dict[str, Any],
    file_path: Path,
    *,
    start_print: bool = False,
    gcode_entry: str = "Metadata/plate_1.gcode",
    timeout_s: float = 60.0,
) -> Dict[str, Any]:
    """Upload a sliced file (or raw .3mf when upload-only fallback allows) and optionally start printing."""
    protocol = str(conn.get("protocol") or "bambu_lan").lower()
    port = int(conn.get("port") or PROTOCOL_DEFAULT_PORTS.get(protocol, 80))
    allow_loopback = bool(conn.get("allow_loopback", False))
    resolve_dns = os.environ.get("ORBITSCAN_SKIP_PRINTER_DNS") != "1"
    clean_host, port_num, checked_ip = await validate_printer_host(
        str(conn.get("host") or ""),
        port,
        allow_loopback=allow_loopback,
        resolve_dns=resolve_dns,
    )
    safe_name = _SAFE_FILENAME_RE.sub("_", file_path.name).strip("._") or "orbitscan_part.3mf"

    # Studio can only tell the printer about one spool. Started from here, a print with several materials would
    # print with the wrong ones, so the file is sent and the person starts it where every spool can be chosen.
    start_blocked_reason = ""
    materials = await asyncio.to_thread(sliced_filament_types, file_path) if start_print else []
    if len(materials) > 1:
        start_print = False
        slicer_hint = "Bambu Studio" if protocol == "bambu_lan" else "your slicer"
        start_blocked_reason = (
            f"Not started: this print uses {len(materials)} materials ({' and '.join(materials)}), and Studio can only "
            f"choose one spool. Open the print file in {slicer_hint}, pick a spool for each material, and print from there."
        )

    if protocol == "bambu_lan":
        serial = str(conn.get("serial") or "").strip()
        access_code = str(conn.get("access_code") or "").strip()
        if not serial or not access_code:
            raise ValueError("Bambu LAN requires serial number and LAN access code.")
        await asyncio.wait_for(
            asyncio.to_thread(
                _bambu_ftps_upload_sync,
                checked_ip,
                port_num,
                access_code,
                file_path,
                safe_name,
                verify_tls=bool(conn.get("verify_tls", False)),
                timeout_s=timeout_s,
            ),
            timeout=timeout_s + 5.0,
        )
        print_started = False
        print_note = f"Uploaded {safe_name} to Bambu printer via FTPS."
        if start_blocked_reason:
            print_note = f"{print_note} {start_blocked_reason}"
        if start_print:
            use_ams = bool(conn.get("use_ams", False))
            ams_slot = _normalize_ams_slot(conn.get("ams_slot", 0), 0 if use_ams else 254)
            mapping_slot = ams_slot if use_ams else (ams_slot if ams_slot >= 254 else 0)
            cmd = {
                "print": {
                    "sequence_id": str(int(datetime.now().timestamp())),
                    "command": "project_file",
                    "param": gcode_entry or "Metadata/plate_1.gcode",
                    "subtask_name": Path(safe_name).stem[:64],
                    "url": f"ftp:///{safe_name}",
                    "timelapse": bool(conn.get("timelapse", False)),
                    "bed_leveling": bool(conn.get("bed_leveling", True)),
                    "flow_cali": False,
                    "vibration_cali": False,
                    "layer_inspect": False,
                    "use_ams": use_ams,
                    "ams_mapping": [mapping_slot],
                }
            }
            resp_msg = await _bambu_mqtt_exchange(
                checked_ip,
                int(conn.get("mqtt_port") or 8883),
                serial,
                access_code,
                verify_tls=bool(conn.get("verify_tls", False)),
                publish_payload=cmd,
                timeout_s=10.0,
            )
            p_resp = resp_msg.get("print") if isinstance(resp_msg.get("print"), dict) else {}
            res_str = str(p_resp.get("result") or "").upper()
            reason = str(p_resp.get("reason") or p_resp.get("err_code") or "").strip()
            if res_str == "FAIL" or (reason and "auth" in reason.lower()):
                raise RuntimeError(
                    f"Bambu printer rejected print-start ({reason or res_str}). "
                    "On newer firmware, enable LAN-Only Mode + Developer Mode on the printer."
                )
            print_started = True
            print_note = f"Uploaded {safe_name} and requested print start on Bambu printer."
        return {
            "ok": True,
            "protocol": protocol,
            "remote_filename": safe_name,
            "print_started": print_started,
            "start_blocked_reason": start_blocked_reason or None,
            "message": print_note,
        }

    base_url = _base_http_url(conn, checked_ip)
    verify = bool(conn.get("verify_tls", True)) if conn.get("use_tls") else True
    headers: Dict[str, str] = {"Host": clean_host if port_num in (80, 443) else f"{clean_host}:{port_num}"}
    file_bytes = await asyncio.to_thread(file_path.read_bytes)

    if protocol == "moonraker":
        if conn.get("api_key"):
            headers["X-Api-Key"] = str(conn["api_key"])
        async with httpx.AsyncClient(timeout=timeout_s, verify=verify, follow_redirects=False) as client:
            resp = await client.post(
                f"{base_url}/server/files/upload",
                headers=headers,
                data={"root": "gcodes", "print": "true" if start_print else "false"},
                files={"file": (safe_name, file_bytes, "application/octet-stream")},
            )
            resp.raise_for_status()
        message = f"{'Uploaded and started printing' if start_print else 'Uploaded'} {safe_name} on Moonraker."
        if start_blocked_reason:
            message = f"{message} {start_blocked_reason}"
        return {
            "ok": True,
            "protocol": protocol,
            "remote_filename": safe_name,
            "print_started": bool(start_print),
            "start_blocked_reason": start_blocked_reason or None,
            "message": message,
        }

    if protocol == "octoprint":
        if conn.get("api_key"):
            headers["X-Api-Key"] = str(conn["api_key"])
        async with httpx.AsyncClient(timeout=timeout_s, verify=verify, follow_redirects=False) as client:
            resp = await client.post(
                f"{base_url}/api/files/local",
                headers=headers,
                data={"select": "true" if start_print else "false", "print": "true" if start_print else "false"},
                files={"file": (safe_name, file_bytes, "application/octet-stream")},
            )
            resp.raise_for_status()
        message = f"{'Uploaded and started printing' if start_print else 'Uploaded'} {safe_name} on OctoPrint."
        if start_blocked_reason:
            message = f"{message} {start_blocked_reason}"
        return {
            "ok": True,
            "protocol": protocol,
            "remote_filename": safe_name,
            "print_started": bool(start_print),
            "start_blocked_reason": start_blocked_reason or None,
            "message": message,
        }

    if protocol == "prusalink":
        auth = None
        if conn.get("api_key"):
            headers["X-Api-Key"] = str(conn["api_key"])
        elif conn.get("username") and conn.get("password"):
            auth = httpx.DigestAuth(str(conn["username"]), str(conn["password"]))
        headers["Print-After-Upload"] = "?1" if start_print else "?0"
        headers["Overwrite"] = "?1"
        async with httpx.AsyncClient(timeout=timeout_s, verify=verify, auth=auth, follow_redirects=False) as client:
            resp = await client.put(
                f"{base_url}/api/v1/files/usb/{safe_name}",
                headers=headers,
                content=file_bytes,
            )
            resp.raise_for_status()
        message = f"{'Uploaded and started printing' if start_print else 'Uploaded'} {safe_name} on PrusaLink."
        if start_blocked_reason:
            message = f"{message} {start_blocked_reason}"
        return {
            "ok": True,
            "protocol": protocol,
            "remote_filename": safe_name,
            "print_started": bool(start_print),
            "start_blocked_reason": start_blocked_reason or None,
            "message": message,
        }

    raise ValueError(f"Unsupported protocol: {protocol}")


# ---------------------------------------------------------------------------
# All-Gates Evaluator & Auto-Dispatch Orchestration
# ---------------------------------------------------------------------------
def _resolve_session_model_for_dispatch(sdir: Path, session_data: Dict[str, Any], job: Optional[Dict[str, Any]], version: str = "best") -> Optional[Path]:
    out_dir = sdir / "output"
    if out_dir.is_symlink() or not out_dir.is_dir():
        return None
    safe_out = ensure_within_dir(sdir, out_dir)
    if version == "scan":
        candidates = ("calibrated_part_mm.stl",)
    elif version == "cad":
        candidates = ("rebuilt_cad_mm.3mf", "rebuilt_cad_mm.stl")
    else:
        candidates = ("rebuilt_cad_mm.3mf", "rebuilt_cad_mm.stl", "calibrated_part_mm.stl")
    for name in candidates:
        cand = safe_out / name
        if cand.is_file() and not cand.is_symlink():
            try:
                return ensure_within_dir(safe_out, cand)
            except ValueError:
                continue
    return None


def evaluate_cad_print_gates(
    session_data: Dict[str, Any],
    job: Optional[Dict[str, Any]],
    conn: Optional[Dict[str, Any]],
    *,
    sdir: Path,
    require_auto_print_gates: bool = False,
    sliced_ready: Optional[bool] = None,
    printer_status: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate all safety, QA, review, bundle, build-plate fit, and auto-print arm gates."""
    job_d = job if isinstance(job, dict) else {}
    qa = job_d.get("printability") if isinstance(job_d.get("printability"), dict) else {}
    dev = job_d.get("deviation") if isinstance(job_d.get("deviation"), dict) else {}
    met = session_data.get("metrology") if isinstance(session_data.get("metrology"), dict) else {}
    arm = session_data.get("auto_print_arm") if isinstance(session_data.get("auto_print_arm"), dict) else {}
    sid = str(session_data.get("id") or sdir.name)
    conn_id = str((conn or {}).get("id") or "")

    grade_up = str(dev.get("grade") or qa.get("grade") or "").upper()
    cad_completed = bool(
        job_d.get("status") == "completed"
        and job_d.get("promoted") is True
        and not job_d.get("qa_override")
    )
    qa_preflight_passed = bool(
        qa.get("watertight") is True
        and qa.get("printable") is True
        and grade_up != "FAIL"
    )
    independent_review_passed = bool(job_d.get("review_passed") is True)
    bundle_verified = bool(job_d.get("verified_export") is True)

    dims = qa.get("extents_mm") or met.get("dimensions_mm")
    fits_plate = False
    if qa.get("fits_build_plate") is True and dims and conn is not None:
        try:
            fit_res = check_part_fit(dims, printer_id=str(conn.get("profile_id") or "bambu_h2d_h2c"))
            fits_plate = bool(fit_res.get("fits"))
        except Exception:
            fits_plate = False

    scale_confirmed = bool(
        met.get("calibrated") is True
        or job_d.get("scale_confirmed") is True
    )
    model_path = _resolve_session_model_for_dispatch(sdir, session_data, job_d, version="cad")
    model_ready = model_path is not None

    gates: Dict[str, bool] = {
        "cad_completed": cad_completed,
        "qa_preflight_passed": qa_preflight_passed,
        "independent_review_passed": independent_review_passed,
        "bundle_verified": bundle_verified,
        "fits_build_plate": fits_plate,
        "scale_confirmed": scale_confirmed,
        "model_file_ready": model_ready,
    }
    all_base_passed = all(gates.values())

    overhang_pct = qa.get("overhang_gt45_pct")
    if isinstance(overhang_pct, (int, float)) and math.isfinite(float(overhang_pct)):
        overhang_limit = float((conn or {}).get("overhang_auto_print_limit_pct", 15.0))
        overhang_safe = bool(float(overhang_pct) <= overhang_limit or (conn or {}).get("allow_auto_supports") is True)
    else:
        overhang_safe = bool((conn or {}).get("allow_auto_supports") is True)

    bed_clear_armed = bool(
        arm.get("armed") is True
        and str(arm.get("session_id") or "") == sid
        and (not conn_id or str(arm.get("connection_id") or "") == conn_id)
    )
    gates["bed_clear_armed"] = bed_clear_armed
    gates["overhang_safe"] = overhang_safe
    if sliced_ready is not None:
        gates["sliced_ready"] = bool(sliced_ready)
    if printer_status is not None:
        gates["printer_idle_verified"] = bool(
            printer_status.get("connected") is True and printer_status.get("printer_idle") is True
        )

    base_blockers = [k for k in ("cad_completed", "qa_preflight_passed", "independent_review_passed", "bundle_verified", "fits_build_plate", "scale_confirmed", "model_file_ready") if not gates[k]]
    auto_print_keys = [*list(gates.keys())]
    auto_blockers = [k for k in auto_print_keys if not gates[k]]

    return {
        "gates": gates,
        "all_gates_passed": all_base_passed,
        "auto_print_eligible": len(auto_blockers) == 0,
        "blocking": auto_blockers if require_auto_print_gates else base_blockers,
        "base_blocking": base_blockers,
        "auto_print_blocking": auto_blockers,
        "model_path": str(model_path) if model_path is not None else None,
    }


def _update_session_dispatch_state(
    sdir: Path,
    *,
    last_dispatch: Optional[Dict[str, Any]] = None,
    clear_arm: bool = False,
) -> Dict[str, Any]:
    meta_path = ensure_within_dir(sdir, sdir / "session.json")
    if not meta_path.is_file() or meta_path.is_symlink():
        return {}
    sdata = json.loads(meta_path.read_text(encoding="utf-8"))
    if clear_arm:
        sdata["auto_print_arm"] = {"armed": False, "disarmed_at": _now_iso()}
    if last_dispatch is not None:
        sdata["last_printer_dispatch"] = last_dispatch
    tmp = meta_path.with_name(f".session.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(sdata, indent=2), encoding="utf-8")
    os.replace(tmp, meta_path)
    return sdata


async def dispatch_session_to_printer(
    session_id: str,
    sdir: Path,
    session_data: Dict[str, Any],
    *,
    conn_id: Optional[str] = None,
    job: Optional[Dict[str, Any]] = None,
    start_print: bool = False,
    auto_triggered: bool = False,
    confirm_bed_clear: bool = False,
    version: str = "best",
    filament_slot: Optional[str] = None,
) -> Dict[str, Any]:
    """Slice (when available), check gates, and upload (or optionally print) a session model."""
    conn = get_active_connection_raw(conn_id)
    if conn is None:
        return {
            "ok": False,
            "status": "no_printer_configured",
            "auto_triggered": auto_triggered,
            "message": "No 3D printer connection configured in Rig & Defaults → Printers.",
            "timestamp": _now_iso(),
        }
    if not conn.get("enabled", True):
        return {
            "ok": False,
            "status": "printer_disabled",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "auto_triggered": auto_triggered,
            "message": f"Printer '{conn['name']}' is disabled.",
            "timestamp": _now_iso(),
        }

    # Manual start_print strictly requires explicit confirm_bed_clear=True
    if start_print and not auto_triggered and confirm_bed_clear is not True:
        raise ValueError("confirm_bed_clear must be true before starting a print.")

    gate_eval = evaluate_cad_print_gates(
        session_data,
        job,
        conn,
        sdir=sdir,
        require_auto_print_gates=bool(start_print and auto_triggered),
    )

    if auto_triggered and not gate_eval["all_gates_passed"]:
        record = {
            "ok": False,
            "status": "blocked_by_gates",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "auto_triggered": True,
            "blocking": gate_eval["base_blocking"],
            "gates": gate_eval["gates"],
            "message": f"Auto-dispatch blocked by gates: {', '.join(gate_eval['base_blocking'])}.",
            "timestamp": _now_iso(),
        }
        _update_session_dispatch_state(sdir, last_dispatch=record, clear_arm=True)
        return record

    # Check if auto-print is requested without required extra pre-slice gates
    eff_start_print = bool(start_print)
    downgraded_reason = ""
    if auto_triggered and eff_start_print:
        pre_blockers = [k for k in ("bed_clear_armed", "overhang_safe") if not gate_eval["gates"].get(k)]
        if pre_blockers:
            eff_start_print = False
            downgraded_reason = f"Uploaded only (auto-print gate(s) not met: {', '.join(pre_blockers)})."

    model_path = _resolve_session_model_for_dispatch(sdir, session_data, job, version="cad" if auto_triggered else version)
    if model_path is None:
        record = {
            "ok": False,
            "status": "no_model_file",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "auto_triggered": auto_triggered,
            "message": "No ready .3mf or .stl model file found to dispatch.",
            "timestamp": _now_iso(),
        }
        if auto_triggered:
            _update_session_dispatch_state(sdir, last_dispatch=record, clear_arm=True)
        return record

    # The slicer's title bar and the printer's screen show the file name, so they get a copy named after the part.
    dispatch_dir = ensure_within_dir(sdir, sdir / "output" / "printer_dispatch")
    model_path = await asyncio.to_thread(copy_named_after_part, model_path, dispatch_dir, session_data.get("name"))

    auto_pl = session_data.get("auto_pipeline") if isinstance(session_data.get("auto_pipeline"), dict) else {}
    session_material = str((job or {}).get("material") or auto_pl.get("material") or "PETG")
    req_slot = str(filament_slot or "").strip()
    eff_slot_key = req_slot if (req_slot and req_slot != "printer_default") else str(auto_pl.get("filament_slot") or "").strip() or None
    fil_sel = resolve_filament_selection(conn, slot_key=eff_slot_key, material=session_material)
    eff_conn = dict(conn)
    eff_conn["use_ams"] = bool(fil_sel["use_ams"])
    eff_conn["ams_slot"] = int(fil_sel["ams_slot"])
    eff_conn["_resolved_filament"] = fil_sel

    if auto_triggered and str(conn.get("auto_dispatch_mode") or "") == "open_in_slicer":
        from backend.server import launch_3mf_in_slicer

        launch_res = await asyncio.to_thread(launch_3mf_in_slicer, model_path, slicer_id=str(conn.get("slicer_id") or "auto"))
        record = {
            "ok": bool(launch_res.get("launched") or launch_res.get("simulated")),
            "status": "opened_in_slicer",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "auto_triggered": True,
            "model_file": model_path.name,
            "filament_slot": fil_sel.get("slot_key") or "",
            "filament_label": fil_sel.get("label") or "",
            "filament_id": fil_sel.get("filament_id") or "",
            "message": str(launch_res.get("message") or "Opened in local slicer."),
            "timestamp": _now_iso(),
        }
        _update_session_dispatch_state(sdir, last_dispatch=record, clear_arm=True)
        return record

    # Attempt headless slicing via allowlisted local CLI
    slice_res = await slice_model_for_printer(model_path, dispatch_dir, eff_conn, session_material=session_material)
    upload_path: Optional[Path] = Path(slice_res["output_path"]) if slice_res.get("sliced") and slice_res.get("output_path") else None

    if not slice_res.get("sliced"):
        # NEVER start printing an unsliced mesh
        eff_start_print = False
        fb_mode = str(conn.get("fallback_when_no_slicer") or "open_in_slicer")
        if fb_mode == "upload_raw_3mf" and model_path.suffix.lower() == ".3mf":
            upload_path = model_path
            downgraded_reason = f"Slicer CLI unavailable ({slice_res.get('fallback_reason')}); uploaded raw .3mf without printing."
        elif fb_mode == "open_in_slicer":
            from backend.server import launch_3mf_in_slicer

            launch_res = await asyncio.to_thread(launch_3mf_in_slicer, model_path, slicer_id=str(conn.get("slicer_id") or "auto"))
            record = {
                "ok": False,
                "status": "fallback_open_in_slicer",
                "connection_id": conn["id"],
                "connection_name": conn["name"],
                "auto_triggered": auto_triggered,
                "model_file": model_path.name,
                "sliced": False,
                "fallback_reason": slice_res.get("fallback_reason"),
                "message": f"Headless slicing unavailable ({slice_res.get('fallback_reason')}). {launch_res.get('message') or 'Opened in slicer.'}",
                "timestamp": _now_iso(),
            }
            _update_session_dispatch_state(sdir, last_dispatch=record, clear_arm=auto_triggered)
            return record
        else:
            record = {
                "ok": False,
                "status": "fallback_staged",
                "connection_id": conn["id"],
                "connection_name": conn["name"],
                "auto_triggered": auto_triggered,
                "model_file": model_path.name,
                "sliced": False,
                "fallback_reason": slice_res.get("fallback_reason"),
                "message": f"Staged locally only — headless slicing unavailable ({slice_res.get('fallback_reason')}).",
                "timestamp": _now_iso(),
            }
            _update_session_dispatch_state(sdir, last_dispatch=record, clear_arm=auto_triggered)
            return record

    if upload_path is None:
        return {
            "ok": False,
            "status": "slice_missing",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "auto_triggered": auto_triggered,
            "message": "No sliced output file available to upload.",
            "timestamp": _now_iso(),
        }

    # Verify live idle state before starting any print
    printer_status: Optional[Dict[str, Any]] = None
    if eff_start_print:
        printer_status = await probe_printer_status(conn)
        if not (printer_status.get("connected") is True and printer_status.get("printer_idle") is True):
            eff_start_print = False
            st_label = printer_status.get("state") or "unknown"
            downgraded_reason = f"Uploaded only (printer not confirmed idle: {st_label})."

    try:
        gcode_entry = str(slice_res.get("gcode_entry") or "").strip()
        if gcode_entry and gcode_entry != "Metadata/plate_1.gcode":
            up_res = await upload_to_printer(eff_conn, upload_path, start_print=eff_start_print, gcode_entry=gcode_entry)
        else:
            up_res = await upload_to_printer(eff_conn, upload_path, start_print=eff_start_print)
        msg = str(up_res.get("message") or "Uploaded to printer.")
        if downgraded_reason:
            msg = f"{msg} — {downgraded_reason}"
        record = {
            "ok": True,
            "status": "printed" if up_res.get("print_started") else "uploaded",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "protocol": conn["protocol"],
            "auto_triggered": auto_triggered,
            "model_file": model_path.name,
            "uploaded_file": up_res.get("remote_filename"),
            "sliced": bool(slice_res.get("sliced")),
            "slicer_used": slice_res.get("slicer_used"),
            "print_started": bool(up_res.get("print_started")),
            "filament_slot": fil_sel.get("slot_key") or "",
            "filament_label": fil_sel.get("label") or "",
            "filament_id": fil_sel.get("filament_id") or "",
            "filament_preset": slice_res.get("filament_preset"),
            "gates": gate_eval["gates"],
            "downgraded_reason": downgraded_reason or None,
            "message": msg,
            "timestamp": _now_iso(),
        }
    except Exception as exc:
        record = {
            "ok": False,
            "status": "upload_failed",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "protocol": conn["protocol"],
            "auto_triggered": auto_triggered,
            "model_file": model_path.name,
            "sliced": bool(slice_res.get("sliced")),
            "print_started": False,
            "error": str(exc)[:300],
            "message": f"Printer dispatch failed: {str(exc)[:240]}",
            "timestamp": _now_iso(),
        }

    # One-shot latch: disarm auto-print immediately once it fires or fails
    _update_session_dispatch_state(sdir, last_dispatch=record, clear_arm=(auto_triggered or eff_start_print))
    return record


async def maybe_auto_dispatch_to_printer(
    *,
    scan_id: str,
    job: Dict[str, Any],
    sdir: Path,
    out_dir: Path,
) -> Optional[Dict[str, Any]]:
    """Run automatically when a CAD job finishes. Clears stale arm latches on failed builds."""
    del out_dir
    meta_path = ensure_within_dir(sdir, sdir / "session.json")
    if not meta_path.is_file() or meta_path.is_symlink():
        return None
    session_data = json.loads(meta_path.read_text(encoding="utf-8"))

    if job.get("status") != "completed" or job.get("promoted") is not True:
        # Never keep a stale auto-print arm latch after a failed CAD build
        if (session_data.get("auto_print_arm") or {}).get("armed"):
            _update_session_dispatch_state(sdir, clear_arm=True)
        return None

    conn = get_active_connection_raw()
    if conn is None or not conn.get("enabled", True):
        return None
    mode = str(conn.get("auto_dispatch_mode") or "off").lower()
    if mode == "off":
        return None

    from backend.pipelines import (
        effective_pipeline_overrides as _effective_pipeline_overrides,
        is_auto_print_excluded as _is_auto_print_excluded,
    )

    raw_ap = session_data.get("auto_pipeline") if isinstance(session_data.get("auto_pipeline"), dict) else {}
    if _is_auto_print_excluded(raw_ap):
        po = _effective_pipeline_overrides(raw_ap)
        msg = (
            "Auto-dispatch skipped by pre-flight override (Auto-Print muted for this project)."
            if po["mode"] == "custom"
            else "Auto-dispatch skipped by pre-flight override (Don't auto-run extensions or pipelines)."
        )
        return {
            "ok": False,
            "status": "skipped_by_preflight",
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "auto_triggered": True,
            "message": msg,
            "timestamp": _now_iso(),
        }

    from backend.checkpoints import CHECKPOINT_SPEC_BY_ID, is_checkpoint_blocking

    gate_to_block: Optional[str] = None
    if is_checkpoint_blocking(session_data, "cad_approval"):
        gate_to_block = "cad_approval"
    elif is_checkpoint_blocking(session_data, "print_approval"):
        gate_to_block = "print_approval"
    if gate_to_block is not None:
        from backend import server as _server

        reason = CHECKPOINT_SPEC_BY_ID[gate_to_block]["default_block_reason"]
        job_id_str = str(job.get("id") or job.get("job_id") or "")
        await _server._pause_at_checkpoint(
            scan_id,
            gate_to_block,
            reason=reason,
            pending_action={
                "kind": "printer_dispatch",
                "auto_triggered": True,
                "conn_id": str(conn["id"]),
                "start_print": (mode == "upload_and_print"),
                "job_id": job_id_str,
                "label": f"Send to {conn['name']}",
            },
            set_autopilot_waiting=bool(job.get("triggered_by_autopilot")),
            cad_job_id=job_id_str or None,
            notify=True,
        )
        return {
            "ok": False,
            "status": "waiting_approval",
            "checkpoint": gate_to_block,
            "connection_id": conn["id"],
            "connection_name": conn["name"],
            "auto_triggered": True,
            "message": reason,
            "timestamp": _now_iso(),
        }

    res = await dispatch_session_to_printer(
        scan_id,
        sdir,
        session_data,
        conn_id=str(conn["id"]),
        job=job,
        start_print=(mode == "upload_and_print"),
        auto_triggered=True,
    )
    try:
        await notifier.notify_event(
            "printer_dispatch",
            scan_id,
            f"OrbitScan Printer: {conn['name']}",
            str(res.get("message") or res.get("status") or "Dispatch finished"),
            dedupe_key=f"{scan_id}:printer_dispatch:{job.get('job_id') or job.get('id') or 'cad'}",
        )
    except Exception:
        pass
    return res
