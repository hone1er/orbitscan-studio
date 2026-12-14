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
import uuid

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "manifest.json"
JOBS_DIR = Path(os.environ.get("BAMBU_EXT_JOBS_DIR", str(HERE / "_slicer_jobs"))).resolve()
JOBS_DIR.mkdir(parents=True, exist_ok=True)
MAX_MODEL_BYTES = 120 * 1024 * 1024  # 120 MB cap

app = FastAPI(title="OrbitScan Bambu Studio & Slicer Connector", version="1.0.0")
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
    return data


@app.get("/status")
async def get_status() -> Dict[str, Any]:
    return {
        "ok": True,
        "extension": "bambu-studio",
        "slicers": detect_installed_slicers(),
        "bambu_lan_mode": _bambu_lan_status(),
        "jobs_count": len(_JOBS),
    }


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"bambu_{uuid.uuid4().hex[:8]}"
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    title = str(payload.get("session_name") or payload.get("stl_filename") or job_id).strip()
    jdir = _safe_within(JOBS_DIR, JOBS_DIR / job_id)
    jdir.mkdir(parents=True, exist_ok=True)

    artifacts: List[Dict[str, Any]] = []
    staged_model: Optional[Path] = None

    b64_data = payload.get("model_base64") or payload.get("stl_base64")
    if b64_data:
        raw_name = Path(str(payload.get("stl_filename") or payload.get("filename") or "part_mm.stl")).name
        if not raw_name.lower().endswith((".stl", ".3mf", ".obj")):
            raw_name = "part_mm.stl"
        try:
            raw_bytes = base64.b64decode(b64_data)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 model payload") from exc
        if len(raw_bytes) > MAX_MODEL_BYTES:
            raise HTTPException(status_code=413, detail="Model exceeds 120 MB safety limit")
        dst = _safe_within(jdir, jdir / raw_name)
        dst.write_bytes(raw_bytes)
        staged_model = dst
        artifacts.append({
            "name": raw_name,
            "relpath": raw_name,
            "kind": "mesh",
            "size_bytes": len(raw_bytes),
        })

    profile = {
        "job_id": job_id,
        "title": title,
        "printer_preset": str(fields.get("printer_preset") or "Bambu Lab H2D / H2C (325x320)"),
        "material": str(fields.get("material") or "PETG"),
        "layer_height_mm": str(fields.get("layer_height_mm") or "0.20"),
        "walls": str(fields.get("walls") or "4"),
        "infill_pct": str(fields.get("infill_pct") or "20"),
        "dimensions_mm": payload.get("dimensions_mm"),
        "slicer_requested": str(fields.get("slicer") or "auto"),
    }
    profile_bytes = (json.dumps(profile, indent=2) + "\n").encode("utf-8")
    (jdir / "slicer_profile.json").write_bytes(profile_bytes)
    artifacts.append({
        "name": "slicer_profile.json",
        "relpath": "slicer_profile.json",
        "kind": "report",
        "size_bytes": len(profile_bytes),
    })

    action = str(fields.get("action") or "open_in_slicer").strip().lower()
    launch_info: Dict[str, Any] = {"launched": False, "message": "Staged model only (stage_only selected)."}
    if staged_model is not None and action == "open_in_slicer":
        launch_info = launch_in_local_slicer(staged_model, profile["slicer_requested"])

    notes_txt = (
        f"OrbitScan -> Bambu Studio / Slicer Job ({job_id})\n"
        f"Model: {staged_model.name if staged_model else 'None'}\n"
        f"Printer: {profile['printer_preset']}\n"
        f"Recommended Settings: {profile['material']} · {profile['layer_height_mm']} mm layer · "
        f"{profile['walls']} walls · {profile['infill_pct']}% gyroid infill\n"
        f"Dispatch: {launch_info.get('message')}\n"
    )
    notes_bytes = notes_txt.encode("utf-8")
    (jdir / "PRINT_NOTES.txt").write_bytes(notes_bytes)
    artifacts.append({
        "name": "PRINT_NOTES.txt",
        "relpath": "PRINT_NOTES.txt",
        "kind": "report",
        "size_bytes": len(notes_bytes),
    })

    stage_label = f"Opened in {launch_info['slicer']}" if launch_info.get("launched") else "Staged for Slicer"
    job = {
        "job_id": job_id,
        "title": title,
        "status": "completed",
        "stage": stage_label,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "message": str(launch_info.get("message") or f"Staged {len(artifacts)} artifact(s)."),
        "needs_reply": False,
        "launch": launch_info,
        "profile": profile,
        "messages": [{"role": "assistant", "text": notes_txt.strip()}],
        "artifacts": artifacts,
    }
    _JOBS[job_id] = job
    return {
        "ok": True,
        "job_id": job_id,
        "status": "completed",
        "message": job["message"],
        "job": job,
    }


@app.get("/jobs")
async def list_jobs() -> Dict[str, Any]:
    return {"jobs": list(reversed(list(_JOBS.values()))), "count": len(_JOBS)}


@app.get("/jobs/{job_id}")
async def get_job(job_id: str) -> Dict[str, Any]:
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.post("/jobs/{job_id}/reply")
async def reply_job(job_id: str, payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    msg = str(payload.get("message") or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="message required")
    job["messages"].append({"role": "user", "text": msg})
    job["updated_at"] = _now_iso()
    return {"ok": True, "job_id": job_id, "message_sent": msg}


@app.get("/jobs/{job_id}/artifacts/{name}")
async def get_artifact(job_id: str, name: str) -> FileResponse:
    safe_name = Path(name).name
    try:
        cand = _safe_within(JOBS_DIR, JOBS_DIR / job_id / safe_name)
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
