# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal Reference Extension Server for OrbitScan Studio.

Demonstrates the standard OrbitScan Extension HTTP contract:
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
from typing import Any, Dict, List
import uuid

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "manifest.json"
JOBS_DIR = HERE / "_example_jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="OrbitScan Webhook Example Extension", version="1.0.0")
_JOBS: Dict[str, Dict[str, Any]] = {}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@app.get("/manifest.json")
async def get_manifest() -> Dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"job_{uuid.uuid4().hex[:8]}"
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    title = str(payload.get("session_name") or payload.get("stl_filename") or job_id)
    jdir = JOBS_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    artifacts: List[Dict[str, Any]] = []
    if payload.get("stl_base64"):
        stl_name = Path(str(payload.get("stl_filename") or "part_mm.stl")).name
        raw = base64.b64decode(payload["stl_base64"])
        (jdir / stl_name).write_bytes(raw)
        artifacts.append({"name": stl_name, "relpath": stl_name, "kind": "mesh", "size_bytes": len(raw)})

    summary_txt = (
        f"OrbitScan Extension Job: {job_id}\n"
        f"Part: {title}\n"
        f"Dimensions (mm): {payload.get('dimensions_mm')}\n"
        f"Fields: {json.dumps(fields, indent=2)}\n"
    )
    (jdir / "summary.txt").write_text(summary_txt, encoding="utf-8")
    artifacts.append({
        "name": "summary.txt",
        "relpath": "summary.txt",
        "kind": "report",
        "size_bytes": len(summary_txt.encode("utf-8")),
    })

    job = {
        "job_id": job_id,
        "title": title,
        "status": "completed",
        "stage": "Exported",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "message": f"Saved {len(artifacts)} artifact(s) to {jdir.name}.",
        "needs_reply": False,
        "messages": [{"role": "assistant", "text": f"Received '{title}' with fields: {fields}"}],
        "artifacts": artifacts,
    }
    _JOBS[job_id] = job
    return {"ok": True, "job_id": job_id, "status": "completed", "message": job["message"], "job": job}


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
    safe_name = Path(name).name
    cand = (JOBS_DIR / job_id / safe_name).resolve()
    if not cand.is_relative_to(JOBS_DIR.resolve()) or not cand.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return FileResponse(cand, filename=safe_name)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8510"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
