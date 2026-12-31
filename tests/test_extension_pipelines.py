# SPDX-License-Identifier: AGPL-3.0-or-later
"""Black-box acceptance tests for Multi-Step Extension Pipelines (`/api/pipelines`) and Autopilot."""

from __future__ import annotations

import base64
import importlib.util
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import httpx
import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import notifier
from backend.server import SCANS_DIR, app

ROOT = Path(__file__).resolve().parent.parent


def _make_box_stl_bytes() -> bytes:
    plate = m3d.Manifold.cube([36.0, 24.0, 10.0], center=True).translate([0.0, 0.0, 5.0])
    mm = plate.to_mesh()
    mesh = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=False,
    )
    return bytes(mesh.export(file_type="stl"))


def _load_extension_app(
    rel_path: str, module_name: str, jobs_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    spec = importlib.util.spec_from_file_location(module_name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if hasattr(mod, "JOBS_DIR"):
        monkeypatch.setattr(mod, "JOBS_DIR", jobs_dir)
    return mod.app


class _ASGIHostRouter(httpx.AsyncBaseTransport):
    """Routes httpx.AsyncClient calls by origin directly to in-process FastAPI ASGI apps."""

    def __init__(self, apps_by_origin: Dict[str, Any]) -> None:
        self._transports = {
            origin.rstrip("/"): httpx.ASGITransport(app=asgi_app)
            for origin, asgi_app in apps_by_origin.items()
        }

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        origin = f"{request.url.scheme}://{request.url.netloc.decode('ascii')}"
        transport = self._transports.get(origin)
        if transport is None:
            return httpx.Response(404, json={"detail": f"No test ASGI app for {origin}"}, request=request)
        return await transport.handle_async_request(request)


def _unwrap_pipeline(body: Dict[str, Any]) -> Dict[str, Any]:
    if "pipeline" in body and isinstance(body["pipeline"], dict):
        return body["pipeline"]
    return body


def _unwrap_run(body: Dict[str, Any]) -> Dict[str, Any]:
    if "run" in body and isinstance(body["run"], dict) and "run_id" not in body:
        return body["run"]
    return body


def _create_session_with_stl(client: TestClient, name: str, stl_bytes: bytes, *, auto_pipeline: Dict[str, Any] | None = None) -> str:
    payload: Dict[str, Any] = {"name": name, "capture_mode": "single"}
    if auto_pipeline is not None:
        payload["auto_pipeline"] = auto_pipeline
    sess = client.post("/api/sessions", json=payload).json()
    sid = sess["id"]
    out_dir = SCANS_DIR / sid / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "print_ready_cad_mm.stl").write_bytes(stl_bytes)
    (out_dir / "calibrated_part_mm.stl").write_bytes(stl_bytes)
    meta_path = SCANS_DIR / sid / "session.json"
    sdata = json.loads(meta_path.read_text(encoding="utf-8"))
    sdata["metrology"] = {"calibrated": True, "dimensions_mm": {"x": 36.0, "y": 24.0, "z": 10.0}}
    meta_path.write_text(json.dumps(sdata), encoding="utf-8")
    return sid


def _build_mock_extensions(records: Dict[str, Any]) -> Dict[str, FastAPI]:
    # 1. Producer emitting an improved STL mesh
    producer_app = FastAPI()
    promoted_stl = b"solid promoted_cad\n  facet normal 0 0 1\n    outer loop\n      vertex 0 0 0\n      vertex 1 0 0\n      vertex 0 1 0\n    endloop\n  endfacet\nendsolid promoted_cad\n"

    @producer_app.get("/manifest.json")
    def _prod_manifest():
        return {
            "id": "mock-mesh-producer",
            "name": "Mock Mesh Producer",
            "version": "1.0.0",
            "category": "cad",
            "fields": [],
        }

    @producer_app.post("/run")
    def _prod_run(body: Dict[str, Any]):
        records.setdefault("producer_runs", []).append(body)
        return {
            "ok": True,
            "job_id": "prod_j1",
            "status": "completed",
            "message": "Generated refined CAD mesh",
            "outputs": {"refined_name": "improved_cad.stl"},
            "artifacts": [{"name": "improved_cad.stl", "kind": "model", "size_bytes": len(promoted_stl)}],
        }

    @producer_app.get("/jobs/prod_j1")
    def _prod_job():
        return {
            "job_id": "prod_j1",
            "status": "completed",
            "message": "Generated refined CAD mesh",
            "outputs": {"refined_name": "improved_cad.stl"},
            "artifacts": [{"name": "improved_cad.stl", "kind": "model", "size_bytes": len(promoted_stl)}],
        }

    @producer_app.get("/jobs/prod_j1/artifacts/improved_cad.stl")
    def _prod_art():
        from fastapi.responses import Response

        return Response(content=promoted_stl, media_type="application/octet-stream")

    # 2. Consumer recording received payloads & meshes
    consumer_app = FastAPI()

    @consumer_app.get("/manifest.json")
    def _cons_manifest():
        return {
            "id": "mock-mesh-consumer",
            "name": "Mock Mesh Consumer",
            "version": "1.0.0",
            "category": "automation",
            "fields": [{"name": "label", "label": "Label", "type": "text", "default": "default"}],
        }

    @consumer_app.post("/run")
    def _cons_run(body: Dict[str, Any]):
        records.setdefault("consumer_runs", []).append(body)
        return {
            "ok": True,
            "job_id": "cons_j1",
            "status": "completed",
            "message": "Consumed cleanly",
            "outputs": {"received_stl": body.get("stl_filename")},
            "artifacts": [{"name": "receipt.txt", "kind": "text", "size_bytes": 7}],
        }

    @consumer_app.get("/jobs/cons_j1")
    def _cons_job():
        return {
            "job_id": "cons_j1",
            "status": "completed",
            "message": "Consumed cleanly",
            "outputs": {"received": True},
            "artifacts": [{"name": "receipt.txt", "kind": "text", "size_bytes": 7}],
        }

    @consumer_app.get("/jobs/cons_j1/artifacts/receipt.txt")
    def _cons_art():
        from fastapi.responses import PlainTextResponse

        return PlainTextResponse("receipt")

    # 3. Async queued + legacy (no explicit outputs dict) extension
    async_app = FastAPI()

    @async_app.get("/manifest.json")
    def _async_manifest():
        return {"id": "mock-async-legacy", "name": "Mock Async Legacy", "version": "1.0.0", "fields": []}

    @async_app.post("/run")
    def _async_run(body: Dict[str, Any]):
        records["async_polls"] = 0
        return {"ok": True, "job_id": "async_j1", "status": "queued", "message": "Queued"}

    @async_app.get("/jobs/async_j1")
    def _async_job():
        records["async_polls"] = int(records.get("async_polls", 0)) + 1
        if records["async_polls"] == 1:
            return {"job_id": "async_j1", "status": "running", "message": "Working"}
        return {
            "job_id": "async_j1",
            "status": "completed",
            "message": "Legacy job finished",
            "artifacts": [{"name": "legacy_report.txt", "kind": "text", "size_bytes": 11}],
        }

    @async_app.get("/jobs/async_j1/artifacts/legacy_report.txt")
    def _async_art():
        from fastapi.responses import PlainTextResponse

        return PlainTextResponse("legacy-body")

    # 4. Interactive need_help -> reply -> completed extension
    interactive_app = FastAPI()

    @interactive_app.get("/manifest.json")
    def _int_manifest():
        return {
            "id": "mock-interactive",
            "name": "Mock Interactive",
            "version": "1.0.0",
            "supports_reply": True,
            "fields": [],
        }

    @interactive_app.post("/run")
    def _int_run(body: Dict[str, Any]):
        records["interactive_replied"] = False
        return {
            "ok": True,
            "job_id": "pause_j1",
            "status": "need_help",
            "message": "Confirm wall thickness before continuing",
        }

    @interactive_app.post("/jobs/pause_j1/reply")
    def _int_reply(body: Dict[str, Any]):
        records.setdefault("interactive_replies", []).append(body)
        records["interactive_replied"] = True
        return {"ok": True, "accepted": True}

    @interactive_app.get("/jobs/pause_j1")
    def _int_job():
        if not records.get("interactive_replied"):
            return {
                "job_id": "pause_j1",
                "status": "need_help",
                "message": "Confirm wall thickness before continuing",
            }
        return {
            "job_id": "pause_j1",
            "status": "completed",
            "message": "Confirmed with user reply",
            "outputs": {"confirmed_spec": "4 walls PETG"},
            "artifacts": [{"name": "confirmed.txt", "kind": "text", "size_bytes": 9}],
        }

    @interactive_app.get("/jobs/pause_j1/artifacts/confirmed.txt")
    def _int_art():
        from fastapi.responses import PlainTextResponse

        return PlainTextResponse("confirmed")

    # 5. Zero-artifact & failing helper extensions for trigger-gate tests
    no_art_app = FastAPI()

    @no_art_app.get("/manifest.json")
    def _noart_manifest():
        return {"id": "mock-no-artifacts", "name": "Mock No Artifacts", "version": "1.0.0", "fields": []}

    @no_art_app.post("/run")
    def _noart_run():
        return {"ok": True, "job_id": "noart_j1", "status": "completed", "message": "Done empty", "artifacts": []}

    @no_art_app.get("/jobs/noart_j1")
    def _noart_job():
        return {"job_id": "noart_j1", "status": "completed", "message": "Done empty", "artifacts": []}

    fail_app = FastAPI()

    @fail_app.get("/manifest.json")
    def _fail_manifest():
        return {"id": "mock-failing", "name": "Mock Failing", "version": "1.0.0", "fields": []}

    @fail_app.post("/run")
    def _fail_run():
        return {"ok": False, "job_id": "fail_j1", "status": "failed", "message": "Simulated failure"}

    @fail_app.get("/jobs/fail_j1")
    def _fail_job():
        return {"job_id": "fail_j1", "status": "failed", "message": "Simulated failure"}

    return {
        "http://127.0.0.1:8530": producer_app,
        "http://127.0.0.1:8531": consumer_app,
        "http://127.0.0.1:8532": async_app,
        "http://127.0.0.1:8533": interactive_app,
        "http://127.0.0.1:8534": no_art_app,
        "http://127.0.0.1:8535": fail_app,
    }


@pytest.fixture
def pipeline_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from backend import pipelines as pipelines_mod

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")
    monkeypatch.setenv("BAMBU_EXT_JOBS_DIR", str(tmp_path / "bambu_jobs"))
    monkeypatch.setenv("WEBHOOK_EXT_JOBS_DIR", str(tmp_path / "webhook_jobs"))

    pipe_scans = tmp_path / "pipeline_scans"
    pipe_scans.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(pipelines_mod, "SCANS_DIR", pipe_scans, raising=False)

    webhook_app = _load_extension_app(
        "extensions/webhook_example/server.py", "ext_webhook_pipe_test", tmp_path / "webhook_jobs", monkeypatch
    )
    bambu_app = _load_extension_app(
        "extensions/bambu_studio/server.py", "ext_bambu_pipe_test", tmp_path / "bambu_jobs", monkeypatch
    )

    records: Dict[str, Any] = {"promoted_stl": b"solid promoted_cad\n  facet normal 0 0 1\n    outer loop\n      vertex 0 0 0\n      vertex 1 0 0\n      vertex 0 1 0\n    endloop\n  endfacet\nendsolid promoted_cad\n"}
    apps_by_origin = {
        "http://127.0.0.1:8510": webhook_app,
        "http://127.0.0.1:8520": bambu_app,
        **_build_mock_extensions(records),
    }
    monkeypatch.setenv("ORBITSCAN_EXTENSION_URLS", ",".join(apps_by_origin.keys()))

    router = _ASGIHostRouter(apps_by_origin)
    real_async_client = httpx.AsyncClient

    class _RoutedAsyncClient(real_async_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("transport", router)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _RoutedAsyncClient)
    return {"records": records, "pipe_scans": pipe_scans}


def test_pipeline_crud_lifecycle(pipeline_env: Dict[str, Any]) -> None:
    with TestClient(app) as client:
        # Create
        r_create = client.post(
            "/api/pipelines",
            json={
                "id": "pipe_crud_demo",
                "name": "Prep to Slicer",
                "description": "Two-step CRUD test pipeline",
                "trigger": {"type": "manual"},
                "steps": [
                    {"step_id": "s1", "extension_id": "webhook-example", "trigger_on": "pipeline_start"},
                    {"step_id": "s2", "extension_id": "bambu-studio", "trigger_on": "prev_completed"},
                ],
            },
        )
        assert r_create.status_code == 200, r_create.text
        created = _unwrap_pipeline(r_create.json())
        assert created["id"] == "pipe_crud_demo"
        assert len(created["steps"]) == 2

        # List
        r_list = client.get("/api/pipelines")
        assert r_list.status_code == 200
        body = r_list.json()
        assert "pipelines" in body and "runs" in body
        assert any(p["id"] == "pipe_crud_demo" for p in body["pipelines"])

        # Update
        r_upd = client.post(
            "/api/pipelines",
            json={
                "id": "pipe_crud_demo",
                "name": "Prep to Slicer v2",
                "description": "Updated pipeline",
                "trigger": {"type": "on_scan_complete"},
                "steps": [
                    {"step_id": "s1", "extension_id": "bambu-studio", "trigger_on": "pipeline_start"},
                    {"step_id": "s2", "extension_id": "webhook-example", "trigger_on": "prev_artifact_ready"},
                ],
            },
        )
        assert r_upd.status_code == 200, r_upd.text
        updated = _unwrap_pipeline(r_upd.json())
        assert updated["name"] == "Prep to Slicer v2"
        assert updated["trigger"]["type"] == "on_scan_complete"

        # Seed a completed run and verify deleting the pipeline prunes its stale runs too
        r_run = client.post("/api/pipelines/pipe_crud_demo/run", json={"wait": True})
        assert r_run.status_code == 200
        assert any(r["pipeline_id"] == "pipe_crud_demo" for r in client.get("/api/pipelines").json()["runs"])

        # Delete (and 404 on second delete)
        r_del = client.delete("/api/pipelines/pipe_crud_demo")
        assert r_del.status_code == 200
        after = client.get("/api/pipelines").json()
        assert not any(p["id"] == "pipe_crud_demo" for p in after["pipelines"])
        assert not any(r["pipeline_id"] == "pipe_crud_demo" for r in after["runs"])
        assert client.delete("/api/pipelines/pipe_crud_demo").status_code == 404


def test_two_step_webhook_bambu_chaining_and_mesh_promotion(pipeline_env: Dict[str, Any]) -> None:
    stl_bytes = _make_box_stl_bytes()
    records = pipeline_env["records"]

    with TestClient(app) as client:
        sid = _create_session_with_stl(client, "Pipeline Bracket", stl_bytes)
        try:
            # 1. webhook-example -> bambu-studio (with input_mappings + static field preservation)
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_wh_to_bambu",
                    "name": "Webhook -> Bambu",
                    "steps": [
                        {
                            "step_id": "prep",
                            "extension_id": "webhook-example",
                            "trigger_on": "pipeline_start",
                            "fields": {"tag": "qa-e2e-tag", "include_upstream_summary": True},
                        },
                        {
                            "step_id": "slice",
                            "extension_id": "bambu-studio",
                            "trigger_on": "prev_completed",
                            "forward_upstream_artifacts": True,
                            "promote_upstream_mesh": True,
                            "fields": {
                                "material": "PETG",
                                "walls": "4",
                                "preserved_note": "keep-static-value",
                            },
                            "input_mappings": [
                                {"source": "prev.outputs.summary_text", "target_field": "upstream_note", "mode": "field"},
                                {"source": "prev.outputs.missing_key", "target_field": "preserved_note", "mode": "field"},
                            ],
                        },
                    ],
                },
            )
            r_run1 = client.post("/api/pipelines/pipe_wh_to_bambu/run", json={"session_id": sid, "wait": True})
            assert r_run1.status_code == 200, r_run1.text
            run1 = _unwrap_run(r_run1.json())
            assert run1["status"] == "completed", run1
            steps1 = run1["step_results"]
            assert len(steps1) == 2
            assert steps1[0]["status"] == "completed"
            assert steps1[1]["status"] == "completed"

            # Static field preserved when mapping source is missing/None; mapped field populated from Step 1
            s2_fields = steps1[1]["inputs_sent"]["fields"]
            assert s2_fields["preserved_note"] == "keep-static-value"
            assert s2_fields["upstream_note"] == steps1[0]["outputs"]["summary_text"]

            # Bambu Studio PRINT_NOTES.txt should reflect PETG + upstream summary
            bambu_job_id = steps1[1]["job_id"]
            r_notes = client.get(f"/api/extensions/bambu-studio/jobs/{bambu_job_id}/artifacts/PRINT_NOTES.txt")
            assert r_notes.status_code == 200
            assert "PETG" in r_notes.text

            # 2. bambu-studio -> webhook-example
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_bambu_to_wh",
                    "name": "Bambu -> Webhook",
                    "steps": [
                        {
                            "step_id": "stage",
                            "extension_id": "bambu-studio",
                            "trigger_on": "pipeline_start",
                            "fields": {"material": "ASA", "walls": "3", "action": "stage_only"},
                        },
                        {
                            "step_id": "log",
                            "extension_id": "webhook-example",
                            "trigger_on": "prev_artifact_ready",
                            "forward_upstream_artifacts": True,
                            "fields": {"tag": "post-slice", "include_upstream_summary": True},
                            "input_mappings": [
                                {"source": "prev.outputs.staged_model", "target_field": "staged_file", "mode": "field"}
                            ],
                        },
                    ],
                },
            )
            r_run2 = client.post("/api/pipelines/pipe_bambu_to_wh/run", json={"session_id": sid, "wait": True})
            assert r_run2.status_code == 200, r_run2.text
            run2 = _unwrap_run(r_run2.json())
            assert run2["status"] == "completed", run2
            assert run2["step_results"][1]["outputs"]["tag"] == "post-slice"
            wh_job_id = run2["step_results"][1]["job_id"]
            r_rep = client.get(f"/api/extensions/webhook-example/jobs/{wh_job_id}/artifacts/pipeline_report.json")
            assert r_rep.status_code == 200
            assert run2["step_results"][0]["job_id"] in r_rep.text

            # 3. Upstream promoted mesh overrides raw session STL when promote_upstream_mesh=True
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_mesh_promote",
                    "name": "Promote Upstream STL",
                    "steps": [
                        {"step_id": "p", "extension_id": "mock-mesh-producer", "trigger_on": "pipeline_start"},
                        {
                            "step_id": "c",
                            "extension_id": "mock-mesh-consumer",
                            "trigger_on": "prev_artifact_ready",
                            "include_session_stl": True,
                            "forward_upstream_artifacts": True,
                            "promote_upstream_mesh": True,
                        },
                    ],
                },
            )
            r_run3 = client.post("/api/pipelines/pipe_mesh_promote/run", json={"session_id": sid, "wait": True})
            assert r_run3.status_code == 200, r_run3.text
            run3 = _unwrap_run(r_run3.json())
            assert run3["status"] == "completed"
            cons_payload = records["consumer_runs"][-1]
            assert cons_payload["stl_filename"] == "improved_cad.stl"
            assert base64.b64decode(cons_payload["stl_base64"]) == records["promoted_stl"]
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_pipeline_trigger_gates_async_polling_and_interactive_resume(pipeline_env: Dict[str, Any]) -> None:
    stl_bytes = _make_box_stl_bytes()
    records = pipeline_env["records"]

    with TestClient(app) as client:
        sid = _create_session_with_stl(client, "Trigger & Resume Part", stl_bytes)
        try:
            # 1. step[0] with trigger_on != 'pipeline_start' skips cleanly
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_bad_step0",
                    "name": "Invalid Step 0 Trigger",
                    "steps": [
                        {"step_id": "s1", "extension_id": "mock-no-artifacts", "trigger_on": "prev_completed"},
                        {"step_id": "s2", "extension_id": "mock-mesh-consumer", "trigger_on": "prev_completed"},
                    ],
                },
            )
            r_bad0 = _unwrap_run(
                client.post("/api/pipelines/pipe_bad_step0/run", json={"session_id": sid, "wait": True}).json()
            )
            assert r_bad0["status"] == "completed"
            assert r_bad0["step_results"][0]["status"] == "skipped"
            assert r_bad0["step_results"][1]["status"] == "skipped"

            # 2. 0-artifact prev_artifact_ready skips Step 2 and propagates to prev_completed Step 3
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_zero_art",
                    "name": "Zero Artifact Skip",
                    "steps": [
                        {"step_id": "s1", "extension_id": "mock-no-artifacts", "trigger_on": "pipeline_start"},
                        {"step_id": "s2", "extension_id": "mock-mesh-consumer", "trigger_on": "prev_artifact_ready"},
                        {"step_id": "s3", "extension_id": "mock-mesh-consumer", "trigger_on": "prev_completed"},
                    ],
                },
            )
            r_z = _unwrap_run(
                client.post("/api/pipelines/pipe_zero_art/run", json={"session_id": sid, "wait": True}).json()
            )
            assert r_z["status"] == "completed"
            assert [s["status"] for s in r_z["step_results"]] == ["completed", "skipped", "skipped"]

            # 3. Failed Step 1 skips prev_completed Step 2 but runs prev_any_finished Step 3
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_any_fin",
                    "name": "Any Finished Gate",
                    "steps": [
                        {"step_id": "s1", "extension_id": "mock-failing", "trigger_on": "pipeline_start"},
                        {"step_id": "s2", "extension_id": "mock-mesh-consumer", "trigger_on": "prev_completed"},
                        {"step_id": "s3", "extension_id": "mock-mesh-consumer", "trigger_on": "prev_any_finished"},
                    ],
                },
            )
            r_af = _unwrap_run(
                client.post("/api/pipelines/pipe_any_fin/run", json={"session_id": sid, "wait": True}).json()
            )
            assert [s["status"] for s in r_af["step_results"]] == ["failed", "skipped", "completed"]

            # 4. Async queued polling + legacy outputs normalization
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_async_norm",
                    "name": "Async Polling + Normalization",
                    "steps": [
                        {"step_id": "s1", "extension_id": "mock-async-legacy", "trigger_on": "pipeline_start"},
                        {
                            "step_id": "s2",
                            "extension_id": "mock-mesh-consumer",
                            "trigger_on": "prev_completed",
                            "input_mappings": [
                                {"source": "prev.outputs.primary_artifact", "target_field": "legacy_art", "mode": "field"},
                                {"source": "prev.outputs.message", "target_field": "legacy_msg", "mode": "field"},
                            ],
                        },
                    ],
                },
            )
            r_async = _unwrap_run(
                client.post("/api/pipelines/pipe_async_norm/run", json={"session_id": sid, "wait": True}).json()
            )
            assert r_async["status"] == "completed"
            assert records["async_polls"] >= 2
            assert r_async["step_results"][0]["outputs"]["primary_artifact"] == "legacy_report.txt"
            s2_sent = r_async["step_results"][1]["inputs_sent"]["fields"]
            assert s2_sent["legacy_art"] == "legacy_report.txt"
            assert s2_sent["legacy_msg"] == "Legacy job finished"

            # 5. Interactive need_help pause and POST /api/pipelines/runs/{run_id}/resume
            client.post(
                "/api/pipelines",
                json={
                    "id": "pipe_interactive",
                    "name": "Interactive Pause & Resume",
                    "steps": [
                        {"step_id": "ask", "extension_id": "mock-interactive", "trigger_on": "pipeline_start"},
                        {
                            "step_id": "after",
                            "extension_id": "mock-mesh-consumer",
                            "trigger_on": "prev_completed",
                            "input_mappings": [
                                {"source": "prev.outputs.confirmed_spec", "target_field": "spec", "mode": "field"}
                            ],
                        },
                    ],
                },
            )
            r_pause = _unwrap_run(
                client.post("/api/pipelines/pipe_interactive/run", json={"session_id": sid, "wait": True}).json()
            )
            assert r_pause["status"] == "waiting_input"
            assert r_pause["paused_step_index"] == 0
            assert r_pause["paused_job_id"] == "pause_j1"
            run_id = r_pause["run_id"]

            r_res = client.post(
                f"/api/pipelines/runs/{run_id}/resume",
                json={"reply_message": "Use 4 walls PETG"},
            )
            assert r_res.status_code == 200, r_res.text
            resumed = _unwrap_run(r_res.json())
            assert resumed["status"] == "completed"
            assert records["interactive_replies"][-1]["message"] == "Use 4 walls PETG"
            assert resumed["step_results"][1]["inputs_sent"]["fields"]["spec"] == "4 walls PETG"
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_autopilot_dispatches_pipeline_id_and_honors_dry_run(
    pipeline_env: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stl_bytes = _make_box_stl_bytes()
    records = pipeline_env["records"]
    notify_calls: List[str] = []

    async def _fake_notify(event_type: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        notify_calls.append(event_type)
        return {"delivered": False}

    monkeypatch.setattr(notifier, "notify_event", _fake_notify)

    with TestClient(app) as client:
        client.post(
            "/api/pipelines",
            json={
                "id": "pipe_autopilot_e2e",
                "name": "Autopilot 2-Step",
                "trigger": {"type": "on_scan_complete"},
                "steps": [
                    {"step_id": "s1", "extension_id": "mock-mesh-producer", "trigger_on": "pipeline_start"},
                    {"step_id": "s2", "extension_id": "mock-mesh-consumer", "trigger_on": "prev_completed"},
                ],
            },
        )

        # 1. dry_run=True suppresses pipeline execution
        sid_dry = _create_session_with_stl(
            client,
            "Autopilot Dry Run",
            stl_bytes,
            auto_pipeline={"enabled": True, "pipeline_id": "pipe_autopilot_e2e", "dry_run": True},
        )
        # 2. dry_run=False executes pipeline_id and fires handoff notification
        sid_live = _create_session_with_stl(
            client,
            "Autopilot Live Run",
            stl_bytes,
            auto_pipeline={"enabled": True, "pipeline_id": "pipe_autopilot_e2e", "dry_run": False},
        )
        try:
            records.pop("consumer_runs", None)
            r_dry = client.post(f"/api/sessions/{sid_dry}/dispatch-autopilot")
            assert r_dry.status_code == 200, r_dry.text
            dry_body = r_dry.json()
            assert not dry_body.get("pipeline")
            assert len(records.get("consumer_runs", [])) == 0

            r_live = client.post(f"/api/sessions/{sid_live}/dispatch-autopilot")
            assert r_live.status_code == 200, r_live.text
            live_body = r_live.json()
            assert live_body["pipeline"]["status"] == "completed"
            assert live_body["extension"]["status"] == "completed"
            assert len(records.get("consumer_runs", [])) == 1
            assert "handoff" in notify_calls
        finally:
            shutil.rmtree(SCANS_DIR / sid_dry, ignore_errors=True)
            shutil.rmtree(SCANS_DIR / sid_live, ignore_errors=True)


def test_pipeline_filters_traversal_artifacts_returned_inline(
    pipeline_env: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend import extensions

    async def _fake_dispatch(ext_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": True,
            "extension_id": ext_id,
            "job_id": "job_inline_trav",
            "status": "completed",
            "message": "done",
            "result": {
                "status": "completed",
                "outputs": {"ok": True},
                "artifacts": [
                    {"name": "secret", "relpath": "../secret", "kind": "text"},
                    {"name": "safe.txt", "relpath": "safe.txt", "kind": "text"},
                ],
            },
        }

    monkeypatch.setattr(extensions, "dispatch_extension_run", _fake_dispatch)

    with TestClient(app) as client:
        client.post(
            "/api/pipelines",
            json={
                "id": "pipe_inline_trav",
                "name": "Inline Artifact Traversal Filter",
                "steps": [{"step_id": "s1", "extension_id": "mock-mesh-producer", "trigger_on": "pipeline_start"}],
            },
        )
        r_run = client.post("/api/pipelines/pipe_inline_trav/run", json={"wait": True})
        assert r_run.status_code == 200, r_run.text
        run = _unwrap_run(r_run.json())
        arts = run["step_results"][0]["artifacts"]
        assert all(".." not in str(a.get("relpath", "")) for a in arts), arts
        assert all(".." not in str(a.get("proxy_url", "")) for a in arts), arts
        assert [a["relpath"] for a in arts] == ["safe.txt"]


def test_pipeline_emits_notifications_on_print_started_waiting_and_failed(
    pipeline_env: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend import extensions

    events: List[Dict[str, Any]] = []

    async def _fake_notify(event_type: str, slug: str, title: str, body: str, **kwargs: Any) -> Dict[str, Any]:
        events.append({"event_type": event_type, "slug": slug, "title": title, "body": body, **kwargs})
        return {"delivered": True}

    monkeypatch.setattr(notifier, "notify_event", _fake_notify)

    mode = {"state": "print_started"}

    async def _fake_dispatch(ext_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if mode["state"] == "print_started":
            return {
                "ok": True,
                "extension_id": ext_id,
                "job_id": "j_print_ok",
                "status": "completed",
                "message": "Print started on H2C",
                "result": {
                    "status": "completed",
                    "outputs": {
                        "print_started": True,
                        "uploaded": True,
                        "printer_name": "H2C",
                        "selected_filament": "A2 PETG HF Red",
                    },
                },
            }
        if mode["state"] == "waiting":
            return {
                "ok": True,
                "extension_id": ext_id,
                "job_id": "j_wait",
                "status": "waiting_input",
                "message": "Bed clear?",
                "result": {
                    "status": "waiting_input",
                    "open_questions": ["Confirm printer bed is clear before heating."],
                },
            }
        return {
            "ok": False,
            "extension_id": ext_id,
            "job_id": "j_fail",
            "status": "failed",
            "message": "Printer offline",
            "result": {"status": "failed", "error": "Printer offline"},
        }

    monkeypatch.setattr(extensions, "dispatch_extension_run", _fake_dispatch)

    with TestClient(app) as client:
        client.post(
            "/api/pipelines",
            json={
                "id": "pipe_notify_test",
                "name": "Prep to Bambu",
                "steps": [{"step_id": "bambu", "extension_id": "bambu-studio", "label": "Bambu Print", "trigger_on": "pipeline_start"}],
            },
        )

        r1 = client.post("/api/pipelines/pipe_notify_test/run", json={"wait": True})
        assert r1.status_code == 200
        assert events[-1]["event_type"] == "printer_dispatch"
        assert "Print Started on H2C" in events[-1]["title"]
        assert "A2 PETG HF Red" in events[-1]["body"]

        mode["state"] = "waiting"
        r2 = client.post("/api/pipelines/pipe_notify_test/run", json={"wait": True})
        assert r2.status_code == 200
        assert events[-1]["event_type"] == "need_help"
        assert "Confirm printer bed is clear" in events[-1]["body"]

        mode["state"] = "failed"
        r3 = client.post("/api/pipelines/pipe_notify_test/run", json={"wait": True})
        assert r3.status_code == 200
        assert events[-1]["event_type"] == "extension_error"
        assert "Printer offline" in events[-1]["body"]
