# SPDX-License-Identifier: AGPL-3.0-or-later
"""DFM & Printability Inspector Extension for OrbitScan Studio.

Runs real geometric Design-for-Manufacturing (DFM) checks on calibrated `.stl`, `.3mf`,
or `.obj` meshes before slicing, quoting, or machining:
- Manifold / watertightness & disconnected-shell check
- Build-volume fit check (flat & 45° diagonal) across standard 3D printers
- Surface-normal overhang & flat-bridge area calculation
- Bed-contact footprint & height-to-base stability (brim recommendation)
- Minimum wall / feature thickness check (bounding extent + interior clearance estimate)
- Optional interactive operator sign-off (`waiting_input` -> `/reply` `"approve"` / `"reject"`)

Run locally:
  .venv/bin/python extensions/dfm_inspector/server.py
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional
import uuid

import trimesh

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
import numpy as np

EXTENSIONS_ROOT = Path(__file__).resolve().parent.parent
if str(EXTENSIONS_ROOT) not in sys.path:
    sys.path.insert(0, str(EXTENSIONS_ROOT))

from _common import (  # noqa: E402
    PRINTER_BEDS_MM,
    check_bed_fit,
    compute_overhang_and_bed_contact,
    extract_mesh_payload,
    list_job_artifacts,
    load_mesh_bytes,
    mesh_basic_metrics,
    now_iso,
    safe_filename,
    safe_within,
)

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "manifest.json"
JOBS_DIR = Path(os.environ.get("DFM_EXT_JOBS_DIR", str(HERE / "_dfm_jobs"))).resolve()
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="OrbitScan DFM & Printability Inspector", version="1.0.0")
_JOBS: Dict[str, Dict[str, Any]] = {}


def analyze_mesh_dfm(
    mesh: Any,
    *,
    process: str,
    printer_bed: str,
    overhang_limit_deg: float,
    min_wall_mm: float,
) -> Dict[str, Any]:
    """Run quantitative DFM checks on a loaded trimesh."""
    metrics = mesh_basic_metrics(mesh)
    ov = compute_overhang_and_bed_contact(mesh, overhang_angle_deg=overhang_limit_deg)
    dims = metrics["dimensions_mm"]
    bed_mm = PRINTER_BEDS_MM.get(printer_bed, (325.0, 320.0, 320.0))
    bed_fit = check_bed_fit((dims["x"], dims["y"], dims["z"]), bed_mm)

    checks: List[Dict[str, Any]] = []
    warnings: List[str] = []
    failures: List[str] = []

    # 1. Watertight / manifold check
    if metrics["is_watertight"]:
        checks.append({"name": "Watertight Manifold", "status": "PASS", "detail": "Closed solid ready for slicing/CAM."})
    else:
        failures.append("Mesh is not watertight (open boundary edges detected) — run CAD Cleanup / Watertight Close first.")
        checks.append({"name": "Watertight Manifold", "status": "FAIL", "detail": "Non-watertight mesh with open edges."})

    # 2. Disconnected floating shells
    if metrics["components"] == 1:
        checks.append({"name": "Single Solid Body", "status": "PASS", "detail": "1 connected shell."})
    else:
        warnings.append(f"Mesh contains {metrics['components']} disconnected shells — verify no floating scan noise.")
        checks.append({"name": "Single Solid Body", "status": "WARN", "detail": f"{metrics['components']} disconnected shells."})

    # 3. Build volume fit
    if bed_fit["fits"]:
        checks.append({
            "name": "Build Volume Fit",
            "status": "PASS",
            "detail": f"Fits {printer_bed} ({bed_fit['orientation']}).",
        })
    else:
        failures.append(
            f"Part ({dims['x']}×{dims['y']}×{dims['z']} mm) exceeds {printer_bed} build volume."
        )
        checks.append({
            "name": "Build Volume Fit",
            "status": "FAIL",
            "detail": f"Exceeds {bed_fit['bed_mm']} mm envelope.",
        })

    # 4. Overhang & support audit (process-aware)
    supports_recommended = False
    if process == "SLS / MJF Nylon":
        checks.append({
            "name": "Overhangs & Supports",
            "status": "PASS",
            "detail": "Self-supporting powder bed (SLS/MJF requires zero external supports).",
        })
    elif process == "3-Axis CNC Milling":
        if ov["overhang_area_mm2"] > 25.0:
            supports_recommended = True
            warnings.append(
                f"Detected {ov['overhang_area_mm2']} mm² of undercut faces (> {overhang_limit_deg}°) — requires multi-setup flipping or 5-axis CNC."
            )
            checks.append({
                "name": "CNC Undercut Audit",
                "status": "WARN",
                "detail": f"{ov['overhang_area_mm2']} mm² undercut area ({ov['overhang_pct']}%).",
            })
        else:
            checks.append({"name": "CNC Undercut Audit", "status": "PASS", "detail": "3-axis accessible from +Z setup."})
    else:
        if ov["overhang_pct"] > 8.0 or ov["flat_bridge_mm2"] > 120.0:
            supports_recommended = True
            warnings.append(
                f"Overhangs cover {ov['overhang_pct']}% ({ov['overhang_area_mm2']} mm², flat bridges {ov['flat_bridge_mm2']} mm²) — enable tree/organic supports or re-orient."
            )
            checks.append({
                "name": "Overhangs & Supports",
                "status": "WARN",
                "detail": f"{ov['overhang_area_mm2']} mm² ({ov['overhang_pct']}%) > {overhang_limit_deg}°.",
            })
        else:
            checks.append({
                "name": "Overhangs & Supports",
                "status": "PASS",
                "detail": f"Low overhang ({ov['overhang_pct']}%, {ov['overhang_area_mm2']} mm²) — support-free friendly.",
            })

    # 5. Bed contact & stability (brim recommendation)
    min_xy = max(min(dims["x"], dims["y"]), 0.1)
    aspect_ratio = dims["z"] / min_xy
    brim_recommended = False
    if process in ("FDM 3D Printing", "SLA Resin"):
        if ov["bed_contact_mm2"] < 80.0 or aspect_ratio > 2.5:
            brim_recommended = True
            warnings.append(
                f"Small bed contact ({ov['bed_contact_mm2']} mm²) or tall aspect ratio ({aspect_ratio:.1f}:1) — add a 5 mm outer brim."
            )
            checks.append({
                "name": "Bed Adhesion & Stability",
                "status": "WARN",
                "detail": f"Contact {ov['bed_contact_mm2']} mm², Z/XY={aspect_ratio:.1f}. Brim recommended.",
            })
        else:
            checks.append({
                "name": "Bed Adhesion & Stability",
                "status": "PASS",
                "detail": f"Solid bed footprint ({ov['bed_contact_mm2']} mm², Z/XY={aspect_ratio:.1f}).",
            })

    # 6. Minimum wall thickness via deterministic inward raycast (M7: seed=42 + opposing parallel wall filter)
    min_dim = min(dims["x"], dims["y"], dims["z"])
    equiv_wall_mm = (2.0 * metrics["volume_mm3"] / max(metrics["surface_area_mm2"], 1e-6)) if metrics["surface_area_mm2"] > 0 else min_dim
    ray_min_wall_mm: Optional[float] = None
    try:
        n_rays = min(1800, max(300, len(mesh.faces) * 2))
        pts, fidx = trimesh.sample.sample_surface(mesh, n_rays, seed=42)
        centers = np.asarray(mesh.triangles_center, dtype=np.float64)
        fn_all = np.asarray(mesh.face_normals, dtype=np.float64)
        if len(centers) <= 1200:
            extra_pts = centers
            extra_n = fn_all
        else:
            step = max(1, len(centers) // 600)
            extra_pts = centers[::step]
            extra_n = fn_all[::step]
        n_extra = len(extra_pts)
        all_pts = np.vstack([np.asarray(pts, dtype=np.float64), extra_pts])
        all_n = np.vstack([fn_all[fidx], extra_n])
        n_surf = len(pts)
        eps = 1e-3
        origins = all_pts - all_n * eps
        dirs = -all_n
        locs, idx_ray, idx_tri = mesh.ray.intersects_location(origins, dirs, multiple_hits=False)
        if len(idx_ray) > 0:
            hit_dists = np.linalg.norm(locs - all_pts[idx_ray], axis=1)
            # Require opposing nearly-parallel wall normals (dot < -0.95 -> within ~18 deg of anti-parallel)
            # so acute corners / solid 20-45 deg wedges & cones never trigger false thin-wall warnings.
            cos_opp = np.sum(all_n[idx_ray] * fn_all[idx_tri], axis=1)
            valid_mask = (hit_dists > 0.02) & (cos_opp < -0.95)
            valid = hit_dists[valid_mask]
            ray_candidates: list[float] = []
            if len(valid) >= 3:
                ray_candidates.append(float(np.percentile(valid, 2)))
            if n_extra > 0:
                fc_mask = valid_mask & (idx_ray >= n_surf)
                fc_valid = hit_dists[fc_mask]
                if len(fc_valid) >= 2:
                    ray_candidates.append(float(np.partition(fc_valid, 1)[1]))
            if ray_candidates:
                ray_min_wall_mm = min(ray_candidates)
    except Exception:
        ray_min_wall_mm = None

    candidates_wall = [min_dim, equiv_wall_mm]
    if ray_min_wall_mm is not None:
        candidates_wall.append(ray_min_wall_mm)
    est_min_wall_mm = round(float(min(candidates_wall)), 2)
    if est_min_wall_mm < min_wall_mm:
        warnings.append(
            f"Thin feature detected (~{est_min_wall_mm} mm < {min_wall_mm} mm min for {process}) — increase wall thickness or check nozzle size."
        )
        checks.append({
            "name": "Minimum Wall / Feature Size",
            "status": "WARN",
            "detail": f"Est. min section ~{est_min_wall_mm} mm (limit {min_wall_mm} mm).",
        })
    else:
        checks.append({
            "name": "Minimum Wall / Feature Size",
            "status": "PASS",
            "detail": f"Est. min section ~{est_min_wall_mm} mm >= {min_wall_mm} mm.",
        })

    # 7. Triangle density sanity check
    edge_lengths = np.asarray(mesh.edges_unique_length, dtype=np.float64)
    median_edge_mm = round(float(np.median(edge_lengths)), 3) if len(edge_lengths) else 0.0
    if failures:
        verdict = "FAIL"
    elif warnings:
        verdict = "WARN"
    else:
        verdict = "PASS"

    summary_parts = [
        f"DFM {verdict} ({process})",
        f"{dims['x']}×{dims['y']}×{dims['z']} mm",
        f"vol={metrics['volume_cm3']} cm³",
        f"overhang={ov['overhang_pct']}%",
        "supports=YES" if supports_recommended else "supports=NO",
        "brim=YES" if brim_recommended else "brim=NO",
    ]
    if failures:
        summary_parts.append("FAILURES: " + "; ".join(failures))
    elif warnings:
        summary_parts.append("WARNINGS: " + "; ".join(warnings))
    return {
        "verdict": verdict,
        "process": process,
        "printer_bed": printer_bed,
        "metrics": metrics,
        "overhang": ov,
        "bed_fit": bed_fit,
        "supports_recommended": supports_recommended,
        "brim_recommended": brim_recommended,
        "estimated_min_wall_mm": est_min_wall_mm,
        "median_edge_mm": median_edge_mm,
        "checks": checks,
        "warnings": warnings,
        "failures": failures,
        "summary_text": " · ".join(summary_parts),
    }


@app.get("/", response_class=HTMLResponse)
async def home_page() -> HTMLResponse:
    port = int(os.environ.get("PORT", "8530"))
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>OrbitScan DFM Inspector</title></head>"
        f"<body style='font-family:system-ui;background:#0b1120;color:#e2e8f0;max-width:680px;margin:40px auto;padding:0 20px;'>"
        f"<h1>🔍 OrbitScan DFM &amp; Printability Inspector</h1>"
        f"<p>Automated manifold, overhang, bed-fit, and thin-wall quality gate for OrbitScan Studio pipelines.</p>"
        f"<p>Connect via <code>ORBITSCAN_EXTENSION_URLS=http://127.0.0.1:{port}</code></p>"
        f"</body></html>"
    )


@app.get("/manifest.json")
async def get_manifest() -> Dict[str, Any]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    port = int(os.environ.get("PORT", "8530"))
    data["url"] = f"http://127.0.0.1:{port}"
    data["standalone_url"] = f"http://127.0.0.1:{port}"
    return data


@app.get("/status")
async def get_status() -> Dict[str, Any]:
    return {"ok": True, "extension": "dfm-inspector", "jobs_count": len(_JOBS)}


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"dfm_{uuid.uuid4().hex[:10]}"
    job_dir = safe_within(JOBS_DIR, JOBS_DIR / job_id)
    job_dir.mkdir(parents=True, exist_ok=True)

    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    session_name = str(payload.get("session_name") or payload.get("session_id") or "Part").strip()
    process = str(fields.get("process") or "FDM 3D Printing")
    printer_bed = str(fields.get("printer_bed") or "Bambu Lab H2D / H2C (325x320x320)")
    overhang_limit = float(fields.get("overhang_limit_deg") or 50.0)
    min_wall_mm = float(fields.get("min_wall_mm") or 0.8)
    require_signoff = bool(fields.get("require_signoff_on_warn", False))
    notes = str(fields.get("notes") or "").strip()

    fname, raw_bytes, upstream_names = extract_mesh_payload(payload)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="DFM Inspector requires a calibrated .stl, .3mf, or .obj mesh")

    mesh = load_mesh_bytes(raw_bytes, fname or "part.stl")
    report = analyze_mesh_dfm(
        mesh,
        process=process,
        printer_bed=printer_bed,
        overhang_limit_deg=overhang_limit,
        min_wall_mm=min_wall_mm,
    )

    verified_name = safe_filename(f"verified_{fname}", "verified_part.stl")
    safe_within(job_dir, job_dir / verified_name).write_bytes(raw_bytes)

    full_report = {
        "job_id": job_id,
        "created_at": now_iso(),
        "session_id": payload.get("session_id"),
        "session_name": session_name,
        "source_model": fname,
        "verified_model": verified_name,
        "upstream_artifacts": upstream_names,
        "notes": notes,
        **report,
    }
    safe_within(job_dir, job_dir / "dfm_report.json").write_text(
        json.dumps(full_report, indent=2), encoding="utf-8"
    )

    checklist_lines = [
        f"OrbitScan DFM & Printability Audit — {session_name}",
        f"Verdict: {report['verdict']} | Process: {process} | Bed: {printer_bed}",
        f"Dimensions: {report['metrics']['dimensions_mm']['x']} x {report['metrics']['dimensions_mm']['y']} x {report['metrics']['dimensions_mm']['z']} mm",
        f"Volume: {report['metrics']['volume_cm3']} cm³ | Surface Area: {report['metrics']['surface_area_cm2']} cm² | Triangles: {report['metrics']['triangles']}",
        f"Overhangs (> {overhang_limit}°): {report['overhang']['overhang_area_mm2']} mm² ({report['overhang']['overhang_pct']}%) | Supports: {'YES' if report['supports_recommended'] else 'NO'}",
        f"Bed Contact: {report['overhang']['bed_contact_mm2']} mm² | Brim: {'YES' if report['brim_recommended'] else 'NO'}",
        "",
        "Checks:",
    ]
    for chk in report["checks"]:
        checklist_lines.append(f"  [{chk['status']}] {chk['name']}: {chk['detail']}")
    if notes:
        checklist_lines.extend(["", f"Operator Notes: {notes}"])
    safe_within(job_dir, job_dir / "DFM_CHECKLIST.txt").write_text("\n".join(checklist_lines) + "\n", encoding="utf-8")

    # Determine job status: DFM FAIL halts pipelines by default (unless interactive sign-off is enabled)
    open_questions: List[str] = []
    error_msg: Optional[str] = None
    if report["verdict"] == "FAIL" and require_signoff:
        status = "waiting_input"
        stage = "Awaiting engineer review (DFM FAIL)"
        open_questions = [
            f"DFM FAIL ({'; '.join(report['failures'])}). Use Approve Override or Reject to decide."
        ]
    elif report["verdict"] == "FAIL":
        status = "failed"
        stage = "DFM FAIL (pipeline halted)"
        error_msg = "; ".join(report["failures"]) or "DFM audit failed."
    elif report["verdict"] == "WARN" and require_signoff:
        status = "waiting_input"
        stage = "Awaiting engineer sign-off (DFM WARN)"
        open_questions = [
            f"DFM warnings detected ({'; '.join(report['warnings'])}). Use Approve Override or Reject to decide."
        ]
    else:
        status = "completed"
        stage = f"DFM {report['verdict']}"

    outputs = {
        "dfm_verdict": report["verdict"],
        "supports_recommended": report["supports_recommended"],
        "brim_recommended": report["brim_recommended"],
        "fits_bed": report["bed_fit"]["fits"],
        "overhang_pct": report["overhang"]["overhang_pct"],
        "summary_text": report["summary_text"],
        "verified_model": verified_name,
    }
    now = now_iso()
    logs = [
        f"[{now}] Audited {fname} ({report['metrics']['triangles']} tris, {report['metrics']['volume_cm3']} cm³) for {process}.",
        f"[{now}] {report['summary_text']}",
    ]
    for w in report["warnings"]:
        logs.append(f"[{now}] WARN: {w}")
    for f_msg in report["failures"]:
        logs.append(f"[{now}] FAIL: {f_msg}")

    _JOBS[job_id] = {
        "job_id": job_id,
        "title": f"DFM Audit: {session_name} [{report['verdict']}]",
        "status": status,
        "stage": stage,
        "progress": 80 if status == "waiting_input" else 100,
        "created_at": now,
        "updated_at": now,
        "message": report["summary_text"],
        "error": error_msg,
        "needs_reply": status == "waiting_input",
        "open_questions": open_questions,
        "decision_options": ["approve", "reject"] if status == "waiting_input" else [],
        "log": logs,
        "messages": [],
        "outputs": outputs,
        "job_dir": str(job_dir),
    }

    return {
        "ok": status != "failed",
        "job_id": job_id,
        "status": status,
        "error": error_msg,
        "message": report["summary_text"],
        "open_questions": open_questions,
        "failures": report["failures"],
        "warnings": report["warnings"],
        "decision_options": ["approve", "reject"] if status == "waiting_input" else [],
        "outputs": outputs,
        "artifacts": list_job_artifacts(job_dir),
    }


@app.get("/jobs")
async def list_jobs() -> Dict[str, Any]:
    rows = [
        {
            "job_id": j["job_id"],
            "title": j["title"],
            "status": j["status"],
            "stage": j["stage"],
            "progress": j["progress"],
            "created_at": j["created_at"],
            "updated_at": j["updated_at"],
            "message": j["message"],
            "needs_reply": j["needs_reply"],
            "open_questions": j["open_questions"],
        }
        for j in sorted(_JOBS.values(), key=lambda x: x["created_at"], reverse=True)
    ]
    return {"jobs": rows}


@app.get("/jobs/{job_id}")
async def job_detail(job_id: str) -> Dict[str, Any]:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return {
        **{k: v for k, v in job.items() if k != "job_dir"},
        "artifacts": list_job_artifacts(Path(job["job_dir"])),
    }


@app.post("/jobs/{job_id}/reply")
async def reply_job(job_id: str, payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    raw_decision = str(payload.get("decision") or "").strip().lower()
    msg = str(payload.get("message") or "").strip()
    if not raw_decision and not msg:
        raise HTTPException(status_code=400, detail="Either decision ('approve'|'reject') or message is required")
    if raw_decision and raw_decision not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="decision must be 'approve' or 'reject'")

    now = now_iso()
    operator_text = msg or raw_decision
    job["messages"].append({"role": "operator", "text": operator_text, "timestamp": now})

    # Never infer approval/rejection from arbitrary free-form sentences!
    # Accept ONLY explicit structured `decision` ('approve' | 'reject') or an exact single-word token.
    decision: Optional[str] = raw_decision or None
    if decision is None:
        exact_token = re.sub(r"[\s.!]+$", "", msg.lower().strip())
        if exact_token in ("approve", "approve_override"):
            decision = "approve"
        elif exact_token in ("reject", "reject_override"):
            decision = "reject"

    if decision == "reject":
        job["status"] = "failed"
        job["stage"] = "Rejected by engineer"
        job["progress"] = 100
        job["needs_reply"] = False
        job["open_questions"] = []
        job["decision_options"] = []
        job["error"] = f"DFM gate rejected by engineer ({operator_text})"
        job["outputs"]["dfm_verdict"] = "REJECTED"
        job["log"].append(f"[{now}] Operator rejected DFM gate: {operator_text}")
    elif decision == "approve":
        job["status"] = "completed"
        job["stage"] = "Approved by engineer"
        job["progress"] = 100
        job["needs_reply"] = False
        job["open_questions"] = []
        job["decision_options"] = []
        job["error"] = None
        job["outputs"]["dfm_verdict"] = "APPROVED_OVERRIDE"
        job["log"].append(f"[{now}] Operator signed off DFM gate: {operator_text}")
    else:
        rep = job.get("outputs") or {}
        reason_text = str(rep.get("summary_text") or "See DFM_CHECKLIST.txt for details.")
        job["status"] = "waiting_input"
        job["needs_reply"] = True
        job["messages"].append({
            "role": "assistant",
            "text": (
                f"DFM gate remains paused ({reason_text}). "
                "Use the Approve Override or Reject button (or send decision='approve'/'reject' or exact token 'approve'/'reject')."
            ),
            "timestamp": now,
        })
        job["log"].append(f"[{now}] Free-text reply kept DFM gate waiting for explicit decision: {operator_text}")
    job["updated_at"] = now
    return {"ok": True, "accepted": True, "status": job["status"], "dfm_verdict": job["outputs"].get("dfm_verdict")}


@app.get("/jobs/{job_id}/artifacts/{name}")
async def get_artifact(job_id: str, name: str) -> FileResponse:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    clean = safe_filename(name, "")
    if not clean or clean != name:
        raise HTTPException(status_code=400, detail="Invalid artifact filename")
    try:
        fpath = safe_within(Path(job["job_dir"]), Path(job["job_dir"]) / clean)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid artifact path") from exc
    if not fpath.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return FileResponse(fpath, filename=fpath.name)


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8530"))
    uvicorn.run(app, host=host, port=port)
