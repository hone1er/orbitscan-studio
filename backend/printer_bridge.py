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
import uuid
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend import notifier, process_launcher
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
        "ams_slot": int(conn.get("ams_slot", 0)),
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

    try:
        ams_slot = int(payload.get("ams_slot", (existing or {}).get("ams_slot", 0)))
    except (TypeError, ValueError):
        ams_slot = 0
    ams_slot = max(0, min(15, ams_slot))

    # Wipe stored credentials if host changes and caller did not re-supply them
    host_changed = bool(existing and str(existing.get("host") or "").strip().lower() != clean_host)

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
        "use_ams": bool(payload.get("use_ams", (existing or {}).get("use_ams", False))),
        "ams_slot": ams_slot,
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


def resolve_slicer_profiles(
    slicer_info: Dict[str, Any],
    *,
    profile_id: str,
    material: str,
    layer_height_mm: str,
) -> Optional[Dict[str, str]]:
    """Locate built-in Bambu/Orca system JSON profiles for headless CLI slicing."""
    bin_path = str(slicer_info.get("path") or "")
    if ".app/Contents/MacOS/" not in bin_path:
        return None
    app_root = Path(bin_path.split(".app/Contents/MacOS/", 1)[0] + ".app")
    bbl_root = app_root / "Contents" / "Resources" / "profiles" / "BBL"
    if not bbl_root.is_dir():
        return None

    tags = _PROFILE_TO_BBL_TAG.get(profile_id, ())
    machine_names = _PROFILE_TO_BBL_MACHINE.get(profile_id, ())
    machine_file: Optional[Path] = None
    mach_dir = bbl_root / "machine"
    if mach_dir.is_dir():
        for name in machine_names:
            cand = mach_dir / name
            if cand.is_file():
                machine_file = cand
                break
        if machine_file is None and tags:
            for p in sorted(mach_dir.glob("*.json")):
                if any(t in p.name for t in tags) and "0.4 nozzle" in p.name and "template" not in p.name.lower():
                    machine_file = p
                    break

    process_file: Optional[Path] = None
    proc_dir = bbl_root / "process"
    if proc_dir.is_dir() and tags:
        lh = str(layer_height_mm or "0.20")
        for tag in tags:
            for pat in (f"{lh}mm Standard @BBL {tag}.json", f"{lh}mm Strength @BBL {tag}.json", f"*{lh}mm*{tag}*.json"):
                matches = sorted(proc_dir.glob(pat))
                if matches:
                    process_file = matches[0]
                    break
            if process_file is not None:
                break

    mat_key = str(material or "petg").strip().lower()
    mat_label = _MATERIAL_MAP.get(mat_key, "PETG")
    filament_file: Optional[Path] = None
    fil_dir = bbl_root / "filament"
    if fil_dir.is_dir() and tags:
        for tag in tags:
            for pat in (
                f"Generic {mat_label} @BBL {tag}.json",
                f"Bambu {mat_label} Basic @BBL {tag}.json",
                f"*{mat_label}*{tag}*.json",
            ):
                matches = [p for p in sorted(fil_dir.glob(pat)) if "0.2 nozzle" not in p.name]
                if matches:
                    filament_file = matches[0]
                    break
            if filament_file is not None:
                break

    if not (machine_file and process_file and filament_file):
        return None
    return {
        "machine": str(machine_file),
        "process": str(process_file),
        "filament": str(filament_file),
    }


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
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = _SAFE_FILENAME_RE.sub("_", model_path.stem).strip("._") or "orbitscan_part"

    if slicer_info["family"] == "bambu":
        profiles = resolve_slicer_profiles(
            slicer_info,
            profile_id=str(conn.get("profile_id") or "bambu_h2d_h2c"),
            material=eff_material,
            layer_height_mm=str(conn.get("layer_height_mm") or "0.20"),
        )
        if profiles is None:
            return {
                "sliced": False,
                "slicer_used": slicer_info["name"],
                "output_path": None,
                "fallback_reason": (
                    f"No matching built-in system preset found in {slicer_info['name']} "
                    f"for {conn.get('profile_id')} / {eff_material} / {conn.get('layer_height_mm')}mm."
                ),
            }
        out_path = out_dir / f"{stem}.gcode.3mf"
        argv = [
            str(slicer_info["path"]),
            "--arrange", "1",
            "--ensure-on-bed",
            "--load-settings", f"{profiles['machine']};{profiles['process']}",
            "--load-filaments", profiles["filament"],
            "--slice", "0",
            "--export-3mf", str(out_path),
            str(model_path),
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
        proc = await process_launcher.create_async_proc(
            argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=180.0)
        if proc.returncode != 0:
            err_txt = stderr.decode("utf-8", errors="replace").strip()[:300]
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
    return {
        "sliced": True,
        "slicer_used": slicer_info["name"],
        "output_path": str(out_path),
        "gcode_entry": detail,
        "size_bytes": int(out_path.stat().st_size),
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

        deadline = asyncio.get_running_loop().time() + timeout_s
        while asyncio.get_running_loop().time() < deadline:
            remaining = max(0.2, deadline - asyncio.get_running_loop().time())
            pt, pb = await asyncio.wait_for(_mqtt_read_packet(reader), timeout=remaining)
            if (pt & 0xF0) != 0x30:
                continue
            _, data = _mqtt_parse_publish(pt, pb)
            try:
                parsed = json.loads(data.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and isinstance(parsed.get("print"), dict):
                return parsed
        return {}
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
            return {
                "connected": bool(p),
                "printer_idle": gstate in _BAMBU_IDLE_STATES,
                "state": gstate.lower(),
                "nozzle_temp_c": p.get("nozzle_temper"),
                "bed_temp_c": p.get("bed_temper"),
                "progress_pct": p.get("mc_percent"),
                "subtask_name": p.get("subtask_name"),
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
        if start_print:
            ams_slot = max(0, min(15, int(conn.get("ams_slot", 0))))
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
                    "use_ams": bool(conn.get("use_ams", False)),
                    "ams_mapping": [ams_slot],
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
        return {
            "ok": True,
            "protocol": protocol,
            "remote_filename": safe_name,
            "print_started": bool(start_print),
            "message": f"{'Uploaded and started printing' if start_print else 'Uploaded'} {safe_name} on Moonraker.",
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
        return {
            "ok": True,
            "protocol": protocol,
            "remote_filename": safe_name,
            "print_started": bool(start_print),
            "message": f"{'Uploaded and started printing' if start_print else 'Uploaded'} {safe_name} on OctoPrint.",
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
        return {
            "ok": True,
            "protocol": protocol,
            "remote_filename": safe_name,
            "print_started": bool(start_print),
            "message": f"{'Uploaded and started printing' if start_print else 'Uploaded'} {safe_name} on PrusaLink.",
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

    session_material = str((job or {}).get("material") or (session_data.get("auto_pipeline") or {}).get("material") or "PETG")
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
            "message": str(launch_res.get("message") or "Opened in local slicer."),
            "timestamp": _now_iso(),
        }
        _update_session_dispatch_state(sdir, last_dispatch=record, clear_arm=True)
        return record

    # Attempt headless slicing via allowlisted local CLI
    dispatch_dir = ensure_within_dir(sdir, sdir / "output" / "printer_dispatch")
    slice_res = await slice_model_for_printer(model_path, dispatch_dir, conn, session_material=session_material)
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
            up_res = await upload_to_printer(conn, upload_path, start_print=eff_start_print, gcode_entry=gcode_entry)
        else:
            up_res = await upload_to_printer(conn, upload_path, start_print=eff_start_print)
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
