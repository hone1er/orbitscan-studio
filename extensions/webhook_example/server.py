# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal Reference Extension Server for OrbitScan Studio.

Demonstrates the standard OrbitScan Extension HTTP contract & multi-step
pipeline chaining (`upstream` + `artifacts_in` -> structured `outputs`):
  GET  /manifest.json
  POST /run
  GET  /jobs
  GET  /jobs/{job_id}
  POST /jobs/{job_id}/reply
  GET  /jobs/{job_id}/artifacts/{name}

Run locally:
  python extensions/webhook_example/server.py
Then start OrbitScan Studio with:
  ORBITSCAN_EXTENSION_URLS="http://127.0.0.1:8510"
"""

from __future__ import annotations

import base64
from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
import uuid

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "manifest.json"
JOBS_DIR = Path(os.environ.get("WEBHOOK_EXT_JOBS_DIR", str(HERE / "_example_jobs"))).resolve()
JOBS_DIR.mkdir(parents=True, exist_ok=True)
MAX_ARTIFACT_BYTES = 80 * 1024 * 1024
MESH_EXTS = (".stl", ".3mf", ".obj")

app = FastAPI(title="OrbitScan Webhook Example Extension", version="1.1.0")
_JOBS: Dict[str, Dict[str, Any]] = {}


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


def _bool_field(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(val)


@app.get("/manifest.json")
async def get_manifest() -> Dict[str, Any]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    port = int(os.environ.get("PORT", "8510"))
    data["url"] = f"http://127.0.0.1:{port}"
    data["standalone_url"] = f"http://127.0.0.1:{port}"
    return data


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"job_{uuid.uuid4().hex[:8]}"
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    title = str(payload.get("session_name") or payload.get("stl_filename") or job_id)
    jdir = _safe_within(JOBS_DIR, JOBS_DIR / job_id)
    jdir.mkdir(parents=True, exist_ok=True)

    tag = str(fields.get("tag") or "qa-verified").strip() or "qa-verified"
    include_upstream = _bool_field(fields.get("include_upstream_summary"), default=True)
    upstream = payload.get("upstream") if isinstance(payload.get("upstream"), dict) else {}
    upstream_job_id: Optional[str] = str(upstream.get("job_id") or "").strip() or None

    artifacts: List[Dict[str, Any]] = []
    seen_names: set[str] = set()
    forwarded_model: Optional[str] = None
    total_bytes = 0

    b64_model = payload.get("stl_base64") or payload.get("model_base64")
    if b64_model:
        stl_name = _safe_filename(str(payload.get("stl_filename") or "part_mm.stl"), "part_mm.stl")
        try:
            raw = base64.b64decode(b64_model, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 mesh payload") from exc
        total_bytes += len(raw)
        if total_bytes > MAX_ARTIFACT_BYTES:
            raise HTTPException(status_code=413, detail="Model payload exceeds 80 MB limit")
        dst = _safe_within(jdir, jdir / stl_name)
        dst.write_bytes(raw)
        seen_names.add(stl_name)
        forwarded_model = stl_name
        artifacts.append({"name": stl_name, "relpath": stl_name, "kind": "mesh", "size_bytes": len(raw)})

    forwarded_artifacts: List[str] = []
    raw_arts_in = payload.get("artifacts_in") if isinstance(payload.get("artifacts_in"), list) else []
    for art in raw_arts_in:
        if not isinstance(art, dict):
            continue
        raw_name = str(art.get("name") or art.get("relpath") or "").strip()
        if not raw_name:
            continue
        safe_name = _safe_filename(raw_name)
        if safe_name in ("summary.txt", "pipeline_report.json") or safe_name in seen_names:
            safe_name = f"upstream_{safe_name}"
        b64_art = art.get("base64")
        if not b64_art:
            continue
        try:
            art_bytes = base64.b64decode(b64_art, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid base64 artifact '{safe_name}'") from exc
        total_bytes += len(art_bytes)
        if total_bytes > MAX_ARTIFACT_BYTES:
            raise HTTPException(status_code=413, detail="Forwarded artifacts exceed 80 MB limit")
        dst = _safe_within(jdir, jdir / safe_name)
        dst.write_bytes(art_bytes)
        seen_names.add(safe_name)
        forwarded_artifacts.append(safe_name)
        kind = str(art.get("kind") or ("mesh" if safe_name.lower().endswith(MESH_EXTS) else "artifact"))
        artifacts.append({
            "name": safe_name,
            "relpath": safe_name,
            "kind": kind,
            "size_bytes": len(art_bytes),
        })
        if forwarded_model is None and safe_name.lower().endswith(MESH_EXTS):
            forwarded_model = safe_name

    lines = [
        f"OrbitScan Extension Job: {job_id}",
        f"Part: {title}",
        f"Tag: {tag}",
        f"Dimensions (mm): {payload.get('dimensions_mm')}",
        f"Forwarded Model: {forwarded_model or 'None'}",
        f"Fields: {json.dumps(fields, indent=2)}",
    ]
    if include_upstream and upstream:
        lines.append(
            f"Upstream Step: {upstream.get('step_id') or '-'} ({upstream.get('extension_id') or '-'})"
            f" · job={upstream_job_id or '-'}"
        )
        if upstream.get("message"):
            lines.append(f"Upstream Message: {upstream.get('message')}")
        if upstream.get("outputs"):
            lines.append(f"Upstream Outputs: {json.dumps(upstream.get('outputs'), indent=2)}")
    if forwarded_artifacts:
        lines.append(f"Forwarded Artifacts: {', '.join(forwarded_artifacts)}")

    summary_txt = "\n".join(lines) + "\n"
    summary_bytes = summary_txt.encode("utf-8")
    _safe_within(jdir, jdir / "summary.txt").write_bytes(summary_bytes)
    artifacts.append({
        "name": "summary.txt",
        "relpath": "summary.txt",
        "kind": "report",
        "size_bytes": len(summary_bytes),
    })

    outputs = {
        "summary_text": summary_txt.strip(),
        "report_filename": "pipeline_report.json",
        "forwarded_model": forwarded_model,
        "tag": tag,
        "upstream_job_id": upstream_job_id,
    }

    report_obj = {
        "job_id": job_id,
        "title": title,
        "tag": tag,
        "dimensions_mm": payload.get("dimensions_mm"),
        "fields": fields,
        "forwarded_model": forwarded_model,
        "forwarded_artifacts": forwarded_artifacts,
        "upstream": upstream or None,
        "outputs": outputs,
        "generated_at": _now_iso(),
    }
    report_bytes = (json.dumps(report_obj, indent=2) + "\n").encode("utf-8")
    _safe_within(jdir, jdir / "pipeline_report.json").write_bytes(report_bytes)
    artifacts.append({
        "name": "pipeline_report.json",
        "relpath": "pipeline_report.json",
        "kind": "report",
        "size_bytes": len(report_bytes),
    })

    job = {
        "job_id": job_id,
        "title": title,
        "status": "completed",
        "stage": "Exported",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "message": f"Saved {len(artifacts)} artifact(s) to {jdir.name} (tag={tag}).",
        "needs_reply": False,
        "messages": [{"role": "assistant", "text": f"Received '{title}' with fields: {fields}"}],
        "artifacts": artifacts,
        "outputs": outputs,
    }
    _JOBS[job_id] = job
    return {
        "ok": True,
        "job_id": job_id,
        "status": "completed",
        "message": job["message"],
        "outputs": outputs,
        "job": job,
    }


@app.get("/jobs")
async def list_jobs() -> Dict[str, Any]:
    return {"jobs": list(reversed(list(_JOBS.values())))}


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

    port = int(os.environ.get("PORT", "8510"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
