# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bambu Studio & 3D Printer Slicer Connector Extension for OrbitScan Studio.

Implements the standard OrbitScan Extension HTTP contract:
  GET  /manifest.json
  GET  /status
  POST /run
  GET  /jobs
  GET  /jobs/{job_id}
  POST /jobs/{job_id}/reply
  GET  /jobs/{job_id}/artifacts/{name}

Security Model:
- Binds strictly to `127.0.0.1` by default (loopback-only local slicer bridge).
- Launches ONLY fixed, auto-detected local slicer applications (`Bambu Studio`,
  `OrcaSlicer`, `PrusaSlicer`) via `subprocess.Popen(..., shell=False)` — never
  accepts arbitrary executables or shell arguments over HTTP.
- All staged models and artifacts are strictly confined within `JOBS_DIR`.
- Optional Bambu LAN-Mode credentials (`BAMBU_LAN_HOST`, `BAMBU_LAN_SERIAL`,
  `BAMBU_LAN_ACCESS_CODE`) are read strictly from local environment variables
  and never echoed in API responses.

Run locally:
  .venv/bin/python extensions/bambu_studio/server.py
Connect in OrbitScan Studio:
  Set ORBITSCAN_EXTENSION_URLS="http://127.0.0.1:8520" (or add the URL in the
  Extensions tab).
"""

from __future__ import annotations

import base64
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional
import urllib.parse
import uuid

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
import httpx

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "manifest.json"
JOBS_DIR = Path(os.environ.get("BAMBU_EXT_JOBS_DIR", str(HERE / "_slicer_jobs"))).resolve()
JOBS_DIR.mkdir(parents=True, exist_ok=True)
MAX_MODEL_BYTES = 120 * 1024 * 1024  # 120 MB cap
MESH_EXTS = (".stl", ".3mf", ".obj")

app = FastAPI(title="OrbitScan Bambu Studio & Slicer Connector", version="0.2.0")
_JOBS: Dict[str, Dict[str, Any]] = {}

# Strictly allowlisted slicer definitions (never arbitrary commands over HTTP)
_SLICER_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "bambu_studio",
        "name": "Bambu Studio",
        "mac_app": "BambuStudio",
        "mac_paths": [
            "/Applications/BambuStudio.app",
            "/Applications/Bambu Studio.app",
        ],
        "cli_bins": ["bambu-studio", "BambuStudio"],
    },
    {
        "id": "orca_slicer",
        "name": "OrcaSlicer",
        "mac_app": "OrcaSlicer",
        "mac_paths": [
            "/Applications/OrcaSlicer.app",
        ],
        "cli_bins": ["orca-slicer", "OrcaSlicer"],
    },
    {
        "id": "prusa_slicer",
        "name": "PrusaSlicer",
        "mac_app": "PrusaSlicer",
        "mac_paths": [
            "/Applications/PrusaSlicer.app",
            "/Applications/Original Prusa Drivers/PrusaSlicer.app",
        ],
        "cli_bins": ["prusa-slicer", "PrusaSlicer"],
    },
]


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _safe_within(base: Path, target: Path) -> Path:
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise ValueError("Path escapes jobs directory")
    return resolved_target


def _safe_filename(raw_name: str, fallback: str = "artifact.bin") -> str:
    clean = Path(str(raw_name or "").replace("\\", "/")).name
    clean = "".join(ch for ch in clean if ch.isalnum() or ch in ("-", "_", ".")).lstrip(".")
    return clean or fallback


def detect_installed_slicers() -> List[Dict[str, Any]]:
    """Detect installed Bambu Studio / OrcaSlicer / PrusaSlicer binaries on this machine."""
    detected: List[Dict[str, Any]] = []
    for entry in _SLICER_CATALOG:
        found_path: Optional[str] = None
        if sys.platform == "darwin":
            for mp in entry["mac_paths"]:
                if Path(mp).exists():
                    found_path = mp
                    break
        if found_path is None:
            for bin_name in entry["cli_bins"]:
                which = shutil.which(bin_name)
                if which:
                    found_path = which
                    break
        detected.append({
            "id": entry["id"],
            "name": entry["name"],
            "installed": found_path is not None,
            "path": found_path,
        })
    return detected


def _pick_slicer(requested: str) -> Optional[Dict[str, Any]]:
    installed = [s for s in detect_installed_slicers() if s["installed"]]
    if not installed:
        return None
    req = (requested or "auto").strip().lower()
    if req in ("", "auto"):
        return installed[0]
    for s in installed:
        if s["name"].lower() == req or s["id"].lower() == req:
            return s
    return None


def launch_in_local_slicer(model_path: Path, requested_slicer: str = "auto") -> Dict[str, Any]:
    """Open a staged .3mf or .stl file directly in an installed allowlisted slicer."""
    slicer = _pick_slicer(requested_slicer)
    if slicer is None:
        return {
            "launched": False,
            "slicer": requested_slicer,
            "message": "No supported local slicer (Bambu Studio, OrcaSlicer, PrusaSlicer) detected. File staged for manual import.",
        }

    # Skip GUI spawning during automated pytest runs
    if os.environ.get("ORBITSCAN_SKIP_SLICER_LAUNCH") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
        return {
            "launched": False,
            "simulated": True,
            "slicer": slicer["name"],
            "path": slicer["path"],
            "message": f"Dry-run launch verified for {slicer['name']}.",
        }

    slicer_path = str(slicer["path"])
    try:
        if sys.platform == "darwin" and slicer_path.endswith(".app"):
            subprocess.Popen(
                ["/usr/bin/open", "-a", slicer_path, str(model_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
        else:
            subprocess.Popen(
                [slicer_path, str(model_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
        return {
            "launched": True,
            "slicer": slicer["name"],
            "path": slicer_path,
            "message": f"Opened {model_path.name} in {slicer['name']}.",
        }
    except Exception as exc:
        return {
            "launched": False,
            "slicer": slicer["name"],
            "message": f"Could not launch {slicer['name']}: {exc}",
        }


def _load_printer_bridge():
    """Import `backend.printer_bridge` lazily so standalone runs from extensions/ also work."""
    repo_root = str(HERE.parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from backend import printer_bridge

    return printer_bridge


def _build_filament_slot_options() -> List[Dict[str, str]]:
    """Build dynamic `filament_slot` manifest options strictly from cached local disk state (zero network I/O)."""
    default_label = "Use Printer Default Slot"
    options: List[Dict[str, str]] = [
        {"value": "printer_default", "label": default_label},
        {"value": "auto_match", "label": "Auto-Match Loaded Spool to Material"},
    ]
    try:
        pb = _load_printer_bridge()
        payload = pb.list_synced_filaments_payload()
    except Exception:
        return options
    if payload.get("has_connection") and payload.get("connection_name"):
        pname = str(payload["connection_name"])
        saved_slot = str(payload.get("selected_filament_slot") or "").strip()
        if saved_slot:
            options[0]["label"] = f"Use Printer Default ({pname} · {saved_slot})"
        else:
            options[0]["label"] = f"Use Printer Default ({pname})"
    for tray in payload.get("filaments") or []:
        if not isinstance(tray, dict) or not tray.get("slot_key"):
            continue
        options.append({
            "value": str(tray["slot_key"]),
            "label": str(pb.format_filament_label(tray)),
        })
    return options


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_studio_printer_endpoint(raw_url: str) -> str:
    parsed = urllib.parse.urlparse(str(raw_url or "").strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Studio printer relay URL must use http:// or https://")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("Studio printer relay URL must not contain userinfo")
    if parsed.query or parsed.fragment:
        raise ValueError("Studio printer relay URL must not contain query or fragment")
    host = (parsed.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError("Studio printer relay URL must point to loopback")
    if parsed.path != "/api/extensions/internal/printer-dispatch":
        raise ValueError("Unexpected Studio printer relay path")
    return str(raw_url).strip()


async def _dispatch_to_lan_printer(
    model_path: Path,
    jdir: Path,
    *,
    profile: Dict[str, Any],
    start_print: bool,
    studio_printer_bridge: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Slice (if needed) and upload/start on the active configured LAN printer via Studio relay or printer_bridge."""
    if isinstance(studio_printer_bridge, dict) and studio_printer_bridge.get("endpoint") and studio_printer_bridge.get("token"):
        endpoint = _validate_studio_printer_endpoint(str(studio_printer_bridge["endpoint"]))
        tok = str(studio_printer_bridge["token"]).strip()
        payload_relay = {
            "model_filename": model_path.name,
            "model_base64": base64.b64encode(model_path.read_bytes()).decode("ascii"),
            "profile": dict(profile),
            "start_print": bool(start_print),
        }
        async with httpx.AsyncClient(timeout=180.0, verify=False, follow_redirects=False) as client:
            resp = await client.post(
                endpoint,
                headers={"X-OrbitScan-Printer-Token": tok},
                json=payload_relay,
            )
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "waiting_input": True,
                    "uploaded": False,
                    "print_started": False,
                    "printer_name": None,
                    "message": f"Studio printer relay failed (HTTP {resp.status_code}): {resp.text[:200]}",
                }
            data = resp.json()
            if isinstance(data, dict):
                return data
            raise RuntimeError("Studio printer relay returned invalid JSON")

    pb = _load_printer_bridge()
    conn = pb.get_active_connection_raw()
    if conn is None:
        return {
            "ok": False,
            "waiting_input": True,
            "uploaded": False,
            "print_started": False,
            "printer_name": None,
            "message": "No connected LAN printer configured in Rig & Defaults → Printers. Add your printer, then reply 'approve'.",
        }
    printer_name = str(conn.get("name") or conn.get("id") or "LAN Printer")
    planned_material = str(profile.get("material") or "PETG")
    req_slot = str(profile.get("filament_slot") or "printer_default").strip() or "printer_default"
    fil_sel = pb.resolve_filament_selection(conn, slot_key=req_slot, material=planned_material)

    if start_print and fil_sel.get("material_mismatch") and not profile.get("ignore_filament_mismatch"):
        sel_lbl = str(fil_sel.get("label") or fil_sel.get("slot_key") or "selected spool")
        tray_mat = str(fil_sel.get("material") or "unknown")
        return {
            "ok": False,
            "waiting_input": True,
            "uploaded": False,
            "print_started": False,
            "printer_name": printer_name,
            "filament_slot": fil_sel.get("slot_key") or req_slot,
            "selected_filament": sel_lbl,
            "ams_slot": fil_sel.get("ams_slot"),
            "filament_id": fil_sel.get("filament_id") or "",
            "message": (
                f"Selected spool '{sel_lbl}' ({tray_mat}) does not match planned material '{planned_material}'. "
                "Switch slots or reply 'approve' to print anyway."
            ),
        }

    if start_print and req_slot == "auto_match" and fil_sel.get("auto_match_missed") and not profile.get("ignore_filament_mismatch"):
        return {
            "ok": False,
            "waiting_input": True,
            "uploaded": False,
            "print_started": False,
            "printer_name": printer_name,
            "filament_slot": "auto_match",
            "selected_filament": "",
            "ams_slot": fil_sel.get("ams_slot"),
            "filament_id": "",
            "message": (
                f"No synced loaded spool matched '{planned_material}' on '{printer_name}'. "
                "Sync filaments or load a matching spool, or reply 'approve' to use the printer default slot."
            ),
        }

    # Use per-job overrides when supplied by upstream Print Prep
    eff_conn = dict(conn)
    eff_conn["use_ams"] = bool(fil_sel["use_ams"])
    eff_conn["ams_slot"] = int(fil_sel["ams_slot"])
    eff_conn["_resolved_filament"] = fil_sel
    if profile.get("layer_height_mm"):
        eff_conn["layer_height_mm"] = str(profile["layer_height_mm"])
    eff_material = planned_material
    if fil_sel.get("matched") and fil_sel.get("material"):
        eff_conn["material_override"] = "match_project"
        eff_material = str(fil_sel["material"])
    elif profile.get("material"):
        eff_conn["material_override"] = str(profile["material"]).lower()

    if start_print:
        status = await pb.probe_printer_status(eff_conn, timeout_s=8.0)
        if not status.get("connected") or not status.get("printer_idle"):
            state_lbl = status.get("state") or "offline/busy"
            err_detail = str(status.get("error") or "").strip()
            err_suffix = f": {err_detail}" if err_detail else ""
            return {
                "ok": False,
                "waiting_input": True,
                "uploaded": False,
                "print_started": False,
                "printer_name": printer_name,
                "filament_slot": fil_sel.get("slot_key") or req_slot,
                "selected_filament": fil_sel.get("label") or "",
                "ams_slot": fil_sel.get("ams_slot"),
                "filament_id": fil_sel.get("filament_id") or "",
                "message": (
                    f"Printer '{printer_name}' is not verified idle ({state_lbl}{err_suffix}). "
                    "Clear/ready the printer, then reply 'approve'."
                ),
            }

    file_to_send = model_path
    if not str(model_path.name).lower().endswith(".gcode.3mf"):
        slice_res = await pb.slice_model_for_printer(
            model_path,
            jdir / "_sliced",
            eff_conn,
            session_material=eff_material,
        )
        if slice_res.get("sliced") and slice_res.get("output_path"):
            file_to_send = Path(str(slice_res["output_path"]))
        elif start_print:
            reason = str(slice_res.get("fallback_reason") or "Local slicer CLI unavailable.")
            return {
                "ok": False,
                "waiting_input": True,
                "uploaded": False,
                "print_started": False,
                "printer_name": printer_name,
                "filament_slot": fil_sel.get("slot_key") or req_slot,
                "selected_filament": fil_sel.get("label") or "",
                "ams_slot": fil_sel.get("ams_slot"),
                "filament_id": fil_sel.get("filament_id") or "",
                "message": f"Cannot auto-print unsliced mesh ({reason}). Slice manually or reply 'approve' to retry.",
            }

    upload_res = await pb.upload_to_printer(eff_conn, file_to_send, start_print=start_print)
    return {
        "ok": True,
        "waiting_input": False,
        "uploaded": True,
        "print_started": bool(upload_res.get("print_started", False)),
        "printer_name": printer_name,
        "remote_filename": upload_res.get("remote_filename"),
        "filament_slot": fil_sel.get("slot_key") or req_slot,
        "selected_filament": fil_sel.get("label") or "",
        "ams_slot": fil_sel.get("ams_slot"),
        "filament_id": fil_sel.get("filament_id") or "",
        "start_blocked_reason": upload_res.get("start_blocked_reason"),
        "message": str(upload_res.get("message") or f"Dispatched to {printer_name}."),
    }


def _bambu_lan_status() -> Dict[str, Any]:
    host = os.environ.get("BAMBU_LAN_HOST", "").strip()
    serial = os.environ.get("BAMBU_LAN_SERIAL", "").strip()
    has_code = bool(os.environ.get("BAMBU_LAN_ACCESS_CODE", "").strip())
    return {
        "configured": bool(host and serial and has_code),
        "host_set": bool(host),
        "serial_set": bool(serial),
        "access_code_set": has_code,
    }


@app.get("/", response_class=HTMLResponse)
async def home_page() -> HTMLResponse:
    slicers = detect_installed_slicers()
    rows = "".join(
        f"<li><strong>{s['name']}</strong>: {'Detected (' + str(s['path']) + ')' if s['installed'] else 'Not installed'}</li>"
        for s in slicers
    )
    html = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>OrbitScan Bambu Studio Connector</title>
<style>body{{font-family:system-ui,sans-serif;background:#0b1120;color:#e2e8f0;max-width:720px;margin:40px auto;padding:0 20px;line-height:1.5;}}
code{{background:#1e293b;padding:2px 6px;border-radius:4px;}} .card{{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:16px;margin-top:16px;}}</style>
</head>
<body>
<h1>🖨️ OrbitScan Bambu Studio &amp; Slicer Connector</h1>
<p>Local extension bridge for sending calibrated OrbitScan STLs and pre-packed AutoRig <code>.3mf</code> plates directly to Bambu Studio, OrcaSlicer, or PrusaSlicer.</p>
<div class="card"><h3>Detected Local Slicers</h3><ul>{rows}</ul></div>
<div class="card"><h3>Connect to OrbitScan Studio</h3>
<p>Add <code>http://127.0.0.1:{int(os.environ.get('PORT', '8520'))}</code> in OrbitScan Studio's <strong>Extensions</strong> tab, or set <code>ORBITSCAN_EXTENSION_URLS</code>.</p>
</div>
</body></html>"""
    return HTMLResponse(html)


@app.get("/manifest.json")
async def get_manifest() -> Dict[str, Any]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    port = int(os.environ.get("PORT", "8520"))
    data["url"] = f"http://127.0.0.1:{port}"
    data["standalone_url"] = f"http://127.0.0.1:{port}"
    fields = data.get("fields")
    if isinstance(fields, list):
        for field in fields:
            if isinstance(field, dict) and field.get("name") == "filament_slot":
                field["options"] = _build_filament_slot_options()
                break
    return data


@app.get("/filaments")
async def get_filaments(connection_id: Optional[str] = None) -> Dict[str, Any]:
    pb = _load_printer_bridge()
    return pb.list_synced_filaments_payload(connection_id)


@app.post("/sync-filaments")
async def sync_filaments(payload: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    pb = _load_printer_bridge()
    conn_id = str((payload or {}).get("connection_id") or "").strip() or None
    try:
        return await pb.sync_printer_filaments(conn_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Filament sync failed: {str(exc)[:240]}") from exc


@app.get("/status")
async def get_status() -> Dict[str, Any]:
    fil_count = 0
    fil_synced_at = ""
    try:
        fp = _load_printer_bridge().list_synced_filaments_payload()
        fil_count = int(fp.get("count") or 0)
        fil_synced_at = str(fp.get("synced_at") or "")
    except Exception:
        pass
    return {
        "ok": True,
        "extension": "bambu-studio",
        "slicers": detect_installed_slicers(),
        "bambu_lan_mode": _bambu_lan_status(),
        "synced_filaments_count": fil_count,
        "filaments_synced_at": fil_synced_at,
        "jobs_count": len(_JOBS),
    }


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"bambu_{uuid.uuid4().hex[:8]}"
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    title = str(payload.get("session_name") or payload.get("stl_filename") or job_id).strip()
    jdir = _safe_within(JOBS_DIR, JOBS_DIR / job_id)
    jdir.mkdir(parents=True, exist_ok=True)

    upstream = payload.get("upstream") if isinstance(payload.get("upstream"), dict) else {}
    upstream_outputs = upstream.get("outputs") if isinstance(upstream.get("outputs"), dict) else {}
    raw_arts_in = payload.get("artifacts_in") if isinstance(payload.get("artifacts_in"), list) else []

    artifacts: List[Dict[str, Any]] = []
    seen_names: set[str] = set()
    staged_model: Optional[Path] = None
    total_bytes = 0
    upstream_artifacts_saved: List[str] = []

    # 1. Inspect artifacts_in first (preferring upstream .stl/.3mf/.obj mesh artifact when present)
    for art in raw_arts_in:
        if not isinstance(art, dict):
            continue
        raw_name = str(art.get("name") or art.get("relpath") or "").strip()
        b64_art = art.get("base64")
        if not raw_name or not b64_art:
            continue
        safe_name = _safe_filename(raw_name)
        if safe_name in ("slicer_profile.json", "PRINT_NOTES.txt") or safe_name in seen_names:
            safe_name = f"upstream_{safe_name}"
        try:
            art_bytes = base64.b64decode(b64_art, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid base64 artifact '{safe_name}'") from exc
        total_bytes += len(art_bytes)
        if total_bytes > MAX_MODEL_BYTES:
            raise HTTPException(status_code=413, detail="Model/artifact payload exceeds 120 MB safety limit")
        dst = _safe_within(jdir, jdir / safe_name)
        dst.write_bytes(art_bytes)
        seen_names.add(safe_name)
        upstream_artifacts_saved.append(safe_name)
        is_mesh = safe_name.lower().endswith(MESH_EXTS)
        artifacts.append({
            "name": safe_name,
            "relpath": safe_name,
            "kind": "mesh" if is_mesh else str(art.get("kind") or "artifact"),
            "size_bytes": len(art_bytes),
        })
        if is_mesh and staged_model is None:
            staged_model = dst

    # 2. Fallback to model_base64 / stl_base64 if no upstream mesh artifact was staged
    b64_data = payload.get("model_base64") or payload.get("stl_base64")
    if staged_model is None and b64_data:
        raw_name = _safe_filename(str(payload.get("stl_filename") or payload.get("filename") or "part_mm.stl"), "part_mm.stl")
        if not raw_name.lower().endswith(MESH_EXTS):
            raw_name = "part_mm.stl"
        try:
            raw_bytes = base64.b64decode(b64_data, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 model payload") from exc
        total_bytes += len(raw_bytes)
        if total_bytes > MAX_MODEL_BYTES:
            raise HTTPException(status_code=413, detail="Model exceeds 120 MB safety limit")
        dst = _safe_within(jdir, jdir / raw_name)
        dst.write_bytes(raw_bytes)
        seen_names.add(raw_name)
        staged_model = dst
        artifacts.append({
            "name": raw_name,
            "relpath": raw_name,
            "kind": "mesh",
            "size_bytes": len(raw_bytes),
        })

    upstream_summary_text = str(upstream_outputs.get("summary_text") or "").strip()
    upstream_message = str(upstream.get("message") or "").strip()
    field_notes = str(fields.get("notes") or "").strip()

    part_fil = payload.get("part_filament") if isinstance(payload.get("part_filament"), dict) else {}
    inherited_material = str(payload.get("material") or part_fil.get("material") or "PETG").strip() or "PETG"
    inherited_slot = str(payload.get("filament_slot") or part_fil.get("filament_slot") or "").strip()

    raw_req_mat = str(fields.get("material") or "").strip()
    eff_material = inherited_material if raw_req_mat in ("", "inherit_part") else raw_req_mat

    raw_req_slot = str(fields.get("filament_slot") or "").strip()
    if raw_req_slot in ("", "inherit_part", "printer_default"):
        requested_filament_slot = inherited_slot or "printer_default"
    else:
        requested_filament_slot = raw_req_slot
    # A slot the operator picked while answering Print Prep is newer than the part's saved slot.
    requested_filament_slot = str(upstream_outputs.get("operator_filament_slot") or "").strip() or requested_filament_slot

    cached_fil_meta: Dict[str, Any] = {}
    if requested_filament_slot not in ("", "printer_default"):
        try:
            pb = _load_printer_bridge()
            conn = pb.get_active_connection_raw()
            if conn is not None:
                cached_fil_meta = pb.resolve_filament_selection(
                    conn,
                    slot_key=requested_filament_slot,
                    material=eff_material,
                )
        except Exception:
            cached_fil_meta = {}

    profile: Dict[str, Any] = {
        "job_id": job_id,
        "title": title,
        "staged_model": staged_model.name if staged_model else None,
        "printer_preset": str(fields.get("printer_preset") or "Bambu Lab H2D / H2C (325x320)"),
        "filament_slot": requested_filament_slot,
        "selected_filament": str(cached_fil_meta.get("label") or ""),
        "ams_slot": cached_fil_meta.get("ams_slot"),
        "filament_id": str(cached_fil_meta.get("filament_id") or ""),
        "material": eff_material,
        "nozzle_mm": str(fields.get("nozzle_mm") or upstream_outputs.get("nozzle_mm") or "").strip(),
        "layer_height_mm": str(fields.get("layer_height_mm") or "0.20"),
        "walls": str(fields.get("walls") or "4"),
        "infill_pct": str(fields.get("infill_pct") or "20"),
        "infill_pattern": str(fields.get("infill_pattern") or "gyroid"),
        "support_type": str(fields.get("support_type") or "tree_slim"),
        "brim_mm": str(fields.get("brim_mm") if fields.get("brim_mm") is not None else "4"),
        "readiness_verdict": str(fields.get("readiness_verdict") or upstream_outputs.get("readiness_verdict") or "").strip().upper(),
        "bed_clear_confirmed": bool(fields.get("bed_clear_confirmed", False)),
        "dimensions_mm": payload.get("dimensions_mm"),
        "slicer_requested": str(fields.get("slicer") or "auto"),
    }
    if upstream:
        profile["upstream"] = {
            "step_id": upstream.get("step_id"),
            "extension_id": upstream.get("extension_id"),
            "job_id": upstream.get("job_id"),
            "message": upstream_message,
            "summary_text": upstream_summary_text,
        }
    if field_notes:
        profile["notes"] = field_notes
    if upstream_artifacts_saved:
        profile["upstream_artifacts"] = upstream_artifacts_saved

    profile_bytes = (json.dumps(profile, indent=2) + "\n").encode("utf-8")
    _safe_within(jdir, jdir / "slicer_profile.json").write_bytes(profile_bytes)
    artifacts.append({
        "name": "slicer_profile.json",
        "relpath": "slicer_profile.json",
        "kind": "report",
        "size_bytes": len(profile_bytes),
    })

    action = str(fields.get("action") or "open_in_slicer").strip().lower()
    launch_info: Dict[str, Any] = {"launched": False, "message": "Staged model only (stage_only selected)."}
    dispatch_info: Dict[str, Any] = {"uploaded": False, "print_started": False, "printer_name": None}
    job_status = "completed"
    needs_reply = False
    open_questions: List[str] = []

    studio_printer_bridge = (
        payload.get("studio_printer_bridge")
        if isinstance(payload.get("studio_printer_bridge"), dict)
        else None
    )
    upstream_approved = (
        upstream_outputs.get("ready_to_print") is True
        or profile["readiness_verdict"] == "APPROVED"
    )
    if staged_model is not None and action == "open_in_slicer":
        launch_info = launch_in_local_slicer(staged_model, profile["slicer_requested"])
    elif staged_model is not None and action in ("upload_only", "upload_and_print"):
        if action == "upload_and_print" and profile["readiness_verdict"] == "FAIL" and not upstream_approved:
            job_status = "waiting_input"
            needs_reply = True
            msg = "Auto-print blocked because upstream print readiness verdict is FAIL. Fix the orientation/issues or reply 'approve' to override."
            open_questions.append(msg)
            launch_info = {"launched": False, "message": msg}
        elif action == "upload_and_print" and not profile["bed_clear_confirmed"]:
            job_status = "waiting_input"
            needs_reply = True
            msg = "Confirm the printer bed is clear before heating & starting the print. Reply 'bed clear' or 'approve' to proceed."
            open_questions.append(msg)
            launch_info = {"launched": False, "message": msg}
        else:
            try:
                dispatch_info = await _dispatch_to_lan_printer(
                    staged_model,
                    jdir,
                    profile=profile,
                    start_print=(action == "upload_and_print"),
                    studio_printer_bridge=studio_printer_bridge,
                )
                launch_info = {"launched": False, "message": dispatch_info["message"]}
                if dispatch_info.get("waiting_input"):
                    job_status = "waiting_input"
                    needs_reply = True
                    open_questions.append(dispatch_info["message"])
            except Exception as exc:
                job_status = "waiting_input"
                needs_reply = True
                err_msg = f"Printer dispatch failed: {exc}"
                open_questions.append(err_msg)
                launch_info = {"launched": False, "message": err_msg}
    elif staged_model is None and action in ("upload_only", "upload_and_print"):
        job_status = "waiting_input"
        needs_reply = True
        open_questions.append("No 3D mesh was provided to upload/print.")
        launch_info = {"launched": False, "message": open_questions[0]}

    nozzle_txt = f"{profile['nozzle_mm']} mm nozzle · " if profile.get("nozzle_mm") else ""
    notes_lines = [
        f"OrbitScan -> Bambu Studio / Slicer Job ({job_id})",
        f"Model: {staged_model.name if staged_model else 'None'}",
        f"Printer: {profile['printer_preset']}",
        (
            f"Recommended Settings: {profile['material']} · {nozzle_txt}{profile['layer_height_mm']} mm layer · "
            f"{profile['walls']} walls · {profile['infill_pct']}% {profile['infill_pattern']} infill · "
            f"supports={profile['support_type']} · brim={profile['brim_mm']} mm"
        ),
        f"Dispatch: {launch_info.get('message')}",
    ]
    if dispatch_info.get("filament_slot"):
        profile["filament_slot"] = dispatch_info["filament_slot"]
    if dispatch_info.get("selected_filament"):
        profile["selected_filament"] = dispatch_info["selected_filament"]
    if dispatch_info.get("ams_slot") is not None:
        profile["ams_slot"] = dispatch_info["ams_slot"]
    if dispatch_info.get("filament_id"):
        profile["filament_id"] = dispatch_info["filament_id"]

    if any(dispatch_info.get(k) for k in ("selected_filament", "filament_id")) or dispatch_info.get("ams_slot") is not None:
        updated_profile_bytes = (json.dumps(profile, indent=2) + "\n").encode("utf-8")
        _safe_within(jdir, jdir / "slicer_profile.json").write_bytes(updated_profile_bytes)
        for art in artifacts:
            if art.get("name") == "slicer_profile.json":
                art["size_bytes"] = len(updated_profile_bytes)
                break

    if profile.get("selected_filament"):
        notes_lines.append(f"Selected Filament: {profile['selected_filament']}")
    elif profile.get("filament_slot") and profile["filament_slot"] != "printer_default":
        notes_lines.append(f"Filament Slot: {profile['filament_slot']}")
    if profile["readiness_verdict"]:
        notes_lines.append(f"Readiness Verdict: {profile['readiness_verdict']}")
    if field_notes:
        notes_lines.append(f"Notes: {field_notes}")
    if upstream:
        notes_lines.append(
            f"Upstream: {upstream.get('extension_id') or '-'} (job={upstream.get('job_id') or '-'})"
        )
        if upstream_message:
            notes_lines.append(f"Upstream Message: {upstream_message}")
        if upstream_summary_text:
            notes_lines.append("Upstream Summary:\n" + upstream_summary_text)

    notes_txt = "\n".join(notes_lines) + "\n"
    notes_bytes = notes_txt.encode("utf-8")
    _safe_within(jdir, jdir / "PRINT_NOTES.txt").write_bytes(notes_bytes)
    artifacts.append({
        "name": "PRINT_NOTES.txt",
        "relpath": "PRINT_NOTES.txt",
        "kind": "report",
        "size_bytes": len(notes_bytes),
    })

    slicer_used = str(launch_info.get("slicer") or profile["slicer_requested"])
    outputs = {
        "staged_model": staged_model.name if staged_model else None,
        "slicer_profile": "slicer_profile.json",
        "print_notes": "PRINT_NOTES.txt",
        "slicer_used": slicer_used,
        "launched": bool(launch_info.get("launched", False)),
        "uploaded": bool(dispatch_info.get("uploaded", False)),
        "print_started": bool(dispatch_info.get("print_started", False)),
        "start_blocked_reason": str(dispatch_info.get("start_blocked_reason") or ""),
        "printer_name": dispatch_info.get("printer_name"),
        "selected_filament": str(dispatch_info.get("selected_filament") or profile.get("selected_filament") or ""),
        "filament_slot": str(dispatch_info.get("filament_slot") or profile.get("filament_slot") or "printer_default"),
        "ams_slot": dispatch_info.get("ams_slot") if dispatch_info.get("ams_slot") is not None else profile.get("ams_slot"),
        "filament_id": str(dispatch_info.get("filament_id") or profile.get("filament_id") or ""),
        "nozzle_mm": str(profile.get("nozzle_mm") or ""),
    }
    if isinstance(dispatch_info.get("slice_summary"), dict) and dispatch_info["slice_summary"]:
        outputs["slice_summary"] = dispatch_info["slice_summary"]

    if dispatch_info.get("print_started"):
        stage_label = f"Printing on {dispatch_info.get('printer_name')}"
    elif dispatch_info.get("start_blocked_reason"):
        stage_label = "Not started: start it in Bambu Studio"
    elif dispatch_info.get("uploaded"):
        stage_label = f"Uploaded to {dispatch_info.get('printer_name')}"
    elif job_status == "waiting_input":
        stage_label = "Awaiting Confirmation"
    else:
        stage_label = f"Opened in {launch_info['slicer']}" if launch_info.get("launched") else "Staged for Slicer"

    job = {
        "job_id": job_id,
        "title": title,
        "status": job_status,
        "stage": stage_label,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "message": str(launch_info.get("message") or f"Staged {len(artifacts)} artifact(s)."),
        "needs_reply": needs_reply,
        "open_questions": open_questions,
        "launch": launch_info,
        "dispatch": dispatch_info,
        "profile": profile,
        "outputs": outputs,
        "messages": [{"role": "assistant", "text": notes_txt.strip()}],
        "artifacts": artifacts,
        "_action": action,
        "_staged_model_name": staged_model.name if staged_model else None,
        "_studio_printer_bridge": studio_printer_bridge,
    }
    _JOBS[job_id] = job
    return {
        "ok": True,
        "job_id": job_id,
        "status": job["status"],
        "message": job["message"],
        "needs_reply": needs_reply,
        "open_questions": open_questions,
        "outputs": outputs,
        "job": {k: v for k, v in job.items() if not k.startswith("_")},
    }


@app.get("/jobs")
async def list_jobs() -> Dict[str, Any]:
    public = [{k: v for k, v in j.items() if not k.startswith("_")} for j in reversed(list(_JOBS.values()))]
    return {"jobs": public, "count": len(public)}


@app.get("/jobs/{job_id}")
async def get_job(job_id: str) -> Dict[str, Any]:
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return {k: v for k, v in job.items() if not k.startswith("_")}


@app.post("/jobs/{job_id}/reply")
async def reply_job(job_id: str, payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    msg = str(payload.get("message") or "").strip()
    decision = str(payload.get("decision") or "").strip().lower()
    if not msg and not decision:
        raise HTTPException(status_code=400, detail="message required")
    job["messages"].append({"role": "user", "text": msg or decision})
    job["updated_at"] = _now_iso()

    confirmed = decision in ("approve", "approved") or any(
        tok in msg.lower() for tok in ("approve", "bed clear", "clear", "proceed", "print")
    )
    if job.get("status") == "waiting_input" and confirmed and job.get("_staged_model_name"):
        jdir = _safe_within(JOBS_DIR, JOBS_DIR / job_id)
        model_path = _safe_within(jdir, jdir / str(job["_staged_model_name"]))
        action = str(job.get("_action") or "upload_and_print")
        profile_copy = dict(job.get("profile") or {})
        profile_copy["ignore_filament_mismatch"] = True
        relay_bridge = (
            payload.get("studio_printer_bridge")
            if isinstance(payload.get("studio_printer_bridge"), dict)
            else job.get("_studio_printer_bridge")
        )
        try:
            dispatch_info = await _dispatch_to_lan_printer(
                model_path,
                jdir,
                profile=profile_copy,
                start_print=(action == "upload_and_print"),
                studio_printer_bridge=relay_bridge,
            )
            job["dispatch"] = dispatch_info
            job["outputs"]["uploaded"] = bool(dispatch_info.get("uploaded", False))
            job["outputs"]["print_started"] = bool(dispatch_info.get("print_started", False))
            job["outputs"]["start_blocked_reason"] = str(dispatch_info.get("start_blocked_reason") or "")
            job["outputs"]["printer_name"] = dispatch_info.get("printer_name")
            if dispatch_info.get("selected_filament") is not None:
                job["outputs"]["selected_filament"] = str(dispatch_info.get("selected_filament") or "")
            if dispatch_info.get("filament_slot"):
                job["outputs"]["filament_slot"] = str(dispatch_info["filament_slot"])
            if dispatch_info.get("ams_slot") is not None:
                job["outputs"]["ams_slot"] = dispatch_info["ams_slot"]
            if dispatch_info.get("filament_id") is not None:
                job["outputs"]["filament_id"] = str(dispatch_info.get("filament_id") or "")
            if isinstance(dispatch_info.get("slice_summary"), dict) and dispatch_info["slice_summary"]:
                job["outputs"]["slice_summary"] = dispatch_info["slice_summary"]
            job["message"] = dispatch_info["message"]
            if dispatch_info.get("waiting_input"):
                job["status"] = "waiting_input"
                job["needs_reply"] = True
                job["open_questions"] = [dispatch_info["message"]]
            else:
                job["status"] = "completed"
                job["needs_reply"] = False
                job["open_questions"] = []
                job["stage"] = (
                    f"Printing on {dispatch_info.get('printer_name')}"
                    if dispatch_info.get("print_started")
                    else f"Uploaded to {dispatch_info.get('printer_name')}"
                )
        except Exception as exc:
            job["status"] = "waiting_input"
            job["needs_reply"] = True
            job["message"] = f"Printer dispatch failed: {exc}"
            job["open_questions"] = [job["message"]]
        return {"ok": True, "job_id": job_id, "status": job["status"], "message_sent": msg, "outputs": job["outputs"]}
    return {"ok": True, "job_id": job_id, "status": job["status"], "message_sent": msg}


@app.get("/jobs/{job_id}/artifacts/{name}")
async def get_artifact(job_id: str, name: str) -> FileResponse:
    safe_job = _safe_filename(job_id)
    safe_name = _safe_filename(name)
    try:
        cand = _safe_within(JOBS_DIR, JOBS_DIR / safe_job / safe_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid artifact path") from exc
    if not cand.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return FileResponse(
        cand,
        filename=safe_name,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8520"))
    uvicorn.run(app, host=host, port=port, log_level="info")
