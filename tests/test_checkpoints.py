# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and integration tests for Pre-Flight Workflow Checkpoints (approval gates)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

import backend.auth_matrix as auth_matrix
import backend.cad_agent.routes as cad_routes
import backend.cad_agent.runners as cad_runners
import backend.checkpoints as checkpoints
import backend.extensions as extensions
import backend.extensions_advisor as extensions_advisor
import backend.notifier as notifier
import backend.pipelines as pipelines
import backend.printer_bridge as printer_bridge
import backend.server as server


def _setup_isolated_scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.setattr(extensions, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_routes, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_runners, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(pipelines, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    return scans_dir


def _seed_session_mesh(scans_dir: Path, session_id: str, *, with_cad: bool = False) -> Path:
    sdir = scans_dir / session_id
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    mesh_path = out_dir / "calibrated_part_mm.stl"
    mesh_path.write_bytes(b"solid test\nendsolid test\n")
    if with_cad:
        (out_dir / "rebuilt_cad_mm.stl").write_bytes(b"solid cad\nendsolid cad\n")
    return mesh_path


def test_checkpoints_normalization_strict_validation_and_signature_invalidation() -> None:
    assert checkpoints.normalize_checkpoints_config(None) == checkpoints.DEFAULT_CHECKPOINTS
    assert checkpoints.normalize_checkpoints_config({"cad_approval": True, "bogus": True}) == {
        "scan_approval": False,
        "mesh_approval": False,
        "cad_approval": True,
        "print_approval": False,
    }
    with pytest.raises(ValueError):
        checkpoints.normalize_checkpoints_config("bad", strict=True)
    with pytest.raises(ValueError):
        checkpoints.normalize_checkpoints_config({"unknown": True}, strict=True)
    with pytest.raises(ValueError):
        checkpoints.normalize_checkpoints_config({"cad_approval": "yes"}, strict=True)

    session: Dict[str, Any] = {
        "id": "scan_sig",
        "auto_pipeline": {"checkpoints": {"cad_approval": True}},
        "cad_rebuild": {"job_id": "job_1", "revision_count": 0, "completed_at": "2027-01-01T00:00:00", "promoted": True},
    }
    assert checkpoints.is_checkpoint_blocking(session, "cad_approval") is True
    checkpoints.mark_checkpoint_approved(session, "cad_approval")
    st1 = checkpoints.evaluate_checkpoint_states(session)["cad_approval"]
    assert st1["green"] is True
    assert st1["status"] == "approved"
    assert st1["stale"] is False

    # Producing Revision #1 invalidates approval automatically
    session["cad_rebuild"]["revision_count"] = 1
    st2 = checkpoints.evaluate_checkpoint_states(session)["cad_approval"]
    assert st2["green"] is False
    assert st2["stale"] is True
    assert st2["status"] == "pending"


def test_checkpoint_routes_registered_in_auth_matrix() -> None:
    _, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert not missing, f"Unregistered routes: {missing}"
    assert not orphans, f"Orphan auth matrix entries: {orphans}"
    for method, path in (
        ("GET", "/api/sessions/scan_1/checkpoints"),
        ("POST", "/api/sessions/scan_1/checkpoints/cad_approval/approve"),
        ("POST", "/api/sessions/scan_1/checkpoints/cad_approval/reset"),
    ):
        assert auth_matrix.resolve_route_policy(path, method).tier == auth_matrix.TIER_PAIRED_DEVICE


def test_manual_workflow_gates_return_409_and_approve_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = _setup_isolated_scans(tmp_path, monkeypatch)
    dispatched_extensions: List[str] = []
    dispatched_pipelines: List[str] = []
    launched_recon: List[str] = []
    dispatched_printer: List[str] = []

    async def fake_launch_recon(session_id: str, payload: Any = None, **kwargs: Any) -> Dict[str, Any]:
        launched_recon.append(session_id)
        return {"status": "queued", "session_id": session_id}

    async def fake_resolve_ext(ext_id: str) -> Dict[str, Any]:
        return {"id": ext_id, "name": "Cost Estimator", "url": "http://127.0.0.1:9999"}

    class FakeHttpResponse:
        status_code = 200

        def json(self) -> Dict[str, Any]:
            return {"ok": True, "job_id": "ext_job_1", "status": "queued", "message": "queued"}

    class FakeHttpClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FakeHttpClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def post(self, url: str, json: Any = None) -> FakeHttpResponse:
            dispatched_extensions.append(url)
            return FakeHttpResponse()

    async def fake_get_pipeline(pid: str) -> Dict[str, Any]:
        return {
            "id": pid,
            "name": "Smoke Pipe",
            "trigger": {"type": "manual"},
            "steps": [{"step_id": "s1", "extension_id": "cost-estimator", "trigger_on": "pipeline_start", "timeout_s": 30}],
        }

    async def fake_persist_run(run: Dict[str, Any], broadcast_event: Any = None) -> None:
        return None

    async def fake_notify_started(run: Dict[str, Any]) -> None:
        return None

    async def fake_exec_steps(run: Dict[str, Any], pipeline: Dict[str, Any], start_idx: int, **kwargs: Any) -> Dict[str, Any]:
        dispatched_pipelines.append(pipeline["id"])
        run["status"] = "completed"
        return run

    async def fake_printer_dispatch(session_id: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        dispatched_printer.append(session_id)
        return {"ok": True, "status": "uploaded", "message": "Uploaded"}

    monkeypatch.setattr(server, "_launch_reconstruction_job", fake_launch_recon)
    monkeypatch.setattr(extensions, "_resolve_live_extension", fake_resolve_ext)
    monkeypatch.setattr(extensions.httpx, "AsyncClient", FakeHttpClient)
    monkeypatch.setattr(pipelines, "get_pipeline", fake_get_pipeline)
    monkeypatch.setattr(pipelines, "_persist_run_snapshot", fake_persist_run)
    monkeypatch.setattr(pipelines, "_notify_pipeline_started", fake_notify_started)
    monkeypatch.setattr(pipelines, "_execute_steps_from", fake_exec_steps)
    monkeypatch.setattr(printer_bridge, "dispatch_session_to_printer", fake_printer_dispatch)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        sess = client.post(
            "/api/sessions",
            json={
                "name": "Gate Test",
                "auto_pipeline": {
                    "checkpoints": {
                        "scan_approval": True,
                        "mesh_approval": True,
                        "cad_approval": True,
                        "print_approval": True,
                    }
                },
            },
        ).json()
        sid = sess["id"]
        _seed_session_mesh(scans_dir, sid, with_cad=True)

        # Invalid checkpoint key -> 400
        bad = client.post(f"/api/sessions/{sid}/settings", json={"auto_pipeline": {"checkpoints": {"nope": True}}})
        assert bad.status_code == 400

        # 1. Manual reconstruct blocked on scan_approval -> 409, then approve executes queued reconstruct
        r_recon = client.post(f"/api/sessions/{sid}/reconstruct", json={"detail": "fast"})
        assert r_recon.status_code == 409
        body = r_recon.json()
        assert body["checkpoint_required"] is True
        assert body["checkpoint"] == "scan_approval"
        assert isinstance(body["detail"], str)
        assert not launched_recon

        r_app_scan = client.post(f"/api/sessions/{sid}/checkpoints/scan_approval/approve", json={"resume": True})
        assert r_app_scan.status_code == 200
        assert launched_recon == [sid]

        # Idempotent double-approve
        r_dup = client.post(f"/api/sessions/{sid}/checkpoints/scan_approval/approve", json={"resume": True})
        assert r_dup.status_code == 200
        assert r_dup.json()["already_approved"] is True
        assert launched_recon == [sid]

        # 2. Manual CAD run blocked on mesh_approval -> 409
        monkeypatch.setattr(
            cad_routes,
            "_resolve_scan_mesh",
            lambda scan_id, prefer_cleaned=False: (
                scans_dir / scan_id,
                scans_dir / scan_id / "output" / "calibrated_part_mm.stl",
                server._load_session(scan_id),
            ),
        )
        r_cad = client.post("/api/cad-agent/run", json={"scan_id": sid})
        assert r_cad.status_code == 409
        assert r_cad.json()["checkpoint"] == "mesh_approval"
        assert r_cad.json()["checkpoint_required"] is True

        # Approve mesh_approval directly via route (use resume=False so we don't spin a real CAD worker)
        r_app_mesh = client.post(f"/api/sessions/{sid}/checkpoints/mesh_approval/approve", json={"resume": False})
        assert r_app_mesh.status_code == 200
        assert r_app_mesh.json()["checkpoint_summary"]["mesh_approval"]["green"] is True

        # 3. Manual extension & pipeline blocked on cad_approval -> 409
        r_ext = client.post("/api/extensions/cost-estimator/run", json={"session_id": sid, "fields": {}})
        assert r_ext.status_code == 409
        assert r_ext.json()["checkpoint"] == "cad_approval"
        assert not dispatched_extensions

        r_pipe = client.post("/api/pipelines/pipe_smoke/run", json={"session_id": sid, "wait": False})
        assert r_pipe.status_code == 409
        assert r_pipe.json()["checkpoint"] == "cad_approval"
        assert not dispatched_pipelines

        # Printer dispatch blocked on cad_approval first
        r_pr1 = client.post(f"/api/sessions/{sid}/printer/dispatch", json={"start_print": False})
        assert r_pr1.status_code == 409
        assert r_pr1.json()["checkpoint"] == "cad_approval"

        # Approve cad_approval -> extension & pipeline resume, printer still blocked on print_approval!
        r_app_cad = client.post(f"/api/sessions/{sid}/checkpoints/cad_approval/approve", json={"resume": True})
        assert r_app_cad.status_code == 200
        assert len(dispatched_extensions) == 1
        assert dispatched_pipelines == ["pipe_smoke"]
        assert not dispatched_printer

        r_pr2 = client.post(f"/api/sessions/{sid}/printer/dispatch", json={"start_print": False})
        assert r_pr2.status_code == 409
        assert r_pr2.json()["checkpoint"] == "print_approval"
        assert not dispatched_printer

        r_app_pr = client.post(f"/api/sessions/{sid}/checkpoints/print_approval/approve", json={"resume": True})
        assert r_app_pr.status_code == 200
        assert dispatched_printer == [sid]

        # Reset turns gate amber again
        r_rst = client.post(f"/api/sessions/{sid}/checkpoints/cad_approval/reset")
        assert r_rst.status_code == 200
        assert r_rst.json()["checkpoint_summary"]["cad_approval"]["green"] is False


def test_autopilot_pauses_at_checkpoints_and_resumes_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = _setup_isolated_scans(tmp_path, monkeypatch)
    notified: List[tuple[str, str]] = []
    launched_recon: List[str] = []
    cad_calls: List[str] = []
    cad_complete_triggers: List[str] = []

    async def fake_notify(event: str, session_id: str, title: str, body: str, **kwargs: Any) -> None:
        notified.append((event, title))

    async def fake_launch_recon(session_id: str, payload: Any = None, **kwargs: Any) -> Dict[str, Any]:
        launched_recon.append(session_id)
        return {"status": "queued"}

    async def fake_clean(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": True}

    async def fake_start_cad(payload: Dict[str, Any], *, triggered_by_autopilot: bool = False) -> Dict[str, Any]:
        cad_calls.append(str(payload.get("scan_id") or ""))
        return {"ok": True, "job_id": "cad_auto_1", "job": {"id": "cad_auto_1", "status": "running"}}

    async def fake_trigger_pipes(event: str, session_id: str, **kwargs: Any) -> List[Dict[str, Any]]:
        if event == "on_cad_complete":
            cad_complete_triggers.append(session_id)
        return []

    monkeypatch.setattr(notifier, "notify_event", fake_notify)
    monkeypatch.setattr(server, "_launch_reconstruction_job", fake_launch_recon)
    monkeypatch.setattr(server, "_clean_up_model", fake_clean)
    monkeypatch.setattr("backend.cad_agent.start_cad_agent_job_internal", fake_start_cad)
    monkeypatch.setattr(pipelines, "trigger_pipelines_for_event", fake_trigger_pipes)
    monkeypatch.setattr(printer_bridge, "get_active_connection_raw", lambda conn_id=None: None)

    async def run() -> None:
        sess = await server.create_session(
            {
                "name": "Auto Gate",
                "auto_pipeline": {
                    "enabled": True,
                    "auto_cad": True,
                    "clean_mesh": True,
                    "checkpoints": {
                        "scan_approval": True,
                        "mesh_approval": True,
                        "cad_approval": True,
                    },
                },
            }
        )
        sid = sess["id"]
        _seed_session_mesh(scans_dir, sid, with_cad=False)

        # 1. Auto-scan completion pauses at scan_approval
        state: Dict[str, Any] = {"status": "completed"}
        res1 = await server._maybe_auto_start_reconstruction(sid, state, {"detail": "high"})
        assert res1["status"] == "waiting_approval"
        assert res1["checkpoint"] == "scan_approval"
        assert not launched_recon
        assert any(ev == "need_help" for ev, _ in notified)

        # Approve scan_approval -> reconstruction launches
        await server.approve_session_checkpoint(sid, "scan_approval", {"resume": True})
        assert launched_recon == [sid]

        # 2. _dispatch_autopilot cleans mesh then pauses at mesh_approval
        ap_res = await server._dispatch_autopilot(sid)
        assert ap_res["stage"] == "awaiting_checkpoint"
        assert ap_res["checkpoint"] == "mesh_approval"
        assert not cad_calls

        # Approve mesh_approval -> AI CAD launches automatically
        await server.approve_session_checkpoint(sid, "mesh_approval", {"resume": True})
        assert cad_calls == [sid]

        # 3. Unchecking a waiting gate clears autopilot_state wait
        await server._pause_at_checkpoint(
            sid,
            "cad_approval",
            reason="Wait for CAD",
            set_autopilot_waiting=True,
            notify=False,
        )
        updated = await server.update_session_settings(
            sid, {"auto_pipeline": {"checkpoints": {"cad_approval": False}}}
        )
        assert updated["autopilot_state"]["stage"] == "idle"
        assert updated["checkpoint_summary"]["cad_approval"]["status"] == "disabled"

        # 4. Re-enable cad_approval and simulate post-finalize pause + approve resuming on_cad_complete
        await server.update_session_settings(
            sid, {"auto_pipeline": {"checkpoints": {"cad_approval": True}}}
        )
        await server._pause_at_checkpoint(
            sid,
            "cad_approval",
            reason="Finalized CAD ready",
            pending_action={"kind": "cad_post_finalize", "job_id": "cad_auto_1", "label": "Extensions"},
            set_autopilot_waiting=True,
            cad_job_id="cad_auto_1",
            notify=True,
        )
        assert not cad_complete_triggers
        await server.approve_session_checkpoint(sid, "cad_approval", {"resume": True})
        assert cad_complete_triggers == [sid]
        fresh = server._load_session(sid)
        assert fresh["autopilot_state"]["stage"] == "ready_for_inspection"

    asyncio.run(run())


def test_extension_printer_dispatch_relay_respects_print_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = _setup_isolated_scans(tmp_path, monkeypatch)
    monkeypatch.setattr(
        printer_bridge,
        "get_active_connection_raw",
        lambda conn_id=None: {"id": "p1", "name": "H2C", "protocol": "bambu_lan", "enabled": True},
    )
    monkeypatch.setattr(
        printer_bridge,
        "resolve_filament_selection",
        lambda conn, slot_key=None, material="PETG": {"use_ams": False, "ams_slot": 254, "label": "PETG"},
    )
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        sess = client.post(
            "/api/sessions",
            json={"name": "Relay Gate", "auto_pipeline": {"checkpoints": {"print_approval": True}}},
        ).json()
        sid = sess["id"]
        _seed_session_mesh(scans_dir, sid, with_cad=True)

        grant = extensions_advisor.mint_printer_dispatch_token("bambu-studio", session_id=sid)
        import base64

        r = client.post(
            "/api/extensions/internal/printer-dispatch",
            headers={extensions_advisor.PRINTER_TOKEN_HEADER: grant["token"]},
            json={
                "model_filename": "part.stl",
                "model_base64": base64.b64encode(b"solid a\nendsolid a\n").decode("ascii"),
                "start_print": False,
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["waiting_input"] is True
        assert data["checkpoint_required"] is True
        assert data["checkpoint"] == "print_approval"
        assert json.loads((scans_dir / sid / "session.json").read_text())["workflow_checkpoints"]["print_approval"]["status"] == "waiting_approval"


def test_skip_auto_pipelines_overrides_automatic_triggers_without_blocking_cad_or_manual_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = _setup_isolated_scans(tmp_path, monkeypatch)
    cad_calls: List[str] = []
    pipe_exec_calls: List[str] = []
    ext_http_calls: List[str] = []
    printer_dispatch_calls: List[str] = []

    async def fake_clean(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": True}

    async def fake_start_cad(payload: Dict[str, Any], *, triggered_by_autopilot: bool = False) -> Dict[str, Any]:
        cad_calls.append(str(payload.get("scan_id") or ""))
        return {"ok": True, "job_id": "cad_ov_1", "job": {"id": "cad_ov_1", "status": "running"}}

    async def fake_list_pipelines() -> List[Dict[str, Any]]:
        return [
            {
                "id": "pipe_auto_cad",
                "name": "Prep -> Print",
                "trigger": {"type": "on_cad_complete"},
                "steps": [{"step_id": "s1", "extension_id": "print-prep", "trigger_on": "pipeline_start", "timeout_s": 30}],
            },
            {
                "id": "pipe_auto_scan",
                "name": "Scan Pipe",
                "trigger": {"type": "on_scan_complete"},
                "steps": [{"step_id": "s1", "extension_id": "cost-estimator", "trigger_on": "pipeline_start", "timeout_s": 30}],
            },
        ]

    async def fake_get_pipeline(pid: str) -> Dict[str, Any]:
        return {
            "id": pid,
            "name": "Manual Pipe",
            "trigger": {"type": "manual"},
            "steps": [{"step_id": "s1", "extension_id": "cost-estimator", "trigger_on": "pipeline_start", "timeout_s": 30}],
        }

    async def fake_persist_run(run: Dict[str, Any], broadcast_event: Any = None) -> None:
        return None

    async def fake_notify_started(run: Dict[str, Any]) -> None:
        return None

    async def fake_exec_steps(run: Dict[str, Any], pipeline: Dict[str, Any], start_idx: int, **kwargs: Any) -> Dict[str, Any]:
        pipe_exec_calls.append(str(pipeline["id"]))
        run["status"] = "completed"
        return run

    async def fake_resolve_ext(ext_id: str) -> Dict[str, Any]:
        return {"id": ext_id, "name": "Cost Estimator", "url": "http://127.0.0.1:9999"}

    class FakeHttpResp:
        status_code = 200

        def json(self) -> Dict[str, Any]:
            return {"ok": True, "job_id": "ext_manual_1", "status": "queued", "message": "ok"}

    class FakeHttpClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FakeHttpClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def post(self, url: str, json: Any = None) -> FakeHttpResp:
            ext_http_calls.append(url)
            return FakeHttpResp()

    async def fake_dispatch_printer(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        printer_dispatch_calls.append("called")
        return {"ok": True, "status": "uploaded"}

    monkeypatch.setattr(server, "_clean_up_model", fake_clean)
    monkeypatch.setattr("backend.cad_agent.start_cad_agent_job_internal", fake_start_cad)
    monkeypatch.setattr(pipelines, "list_pipelines", fake_list_pipelines)
    monkeypatch.setattr(pipelines, "get_pipeline", fake_get_pipeline)
    monkeypatch.setattr(pipelines, "_persist_run_snapshot", fake_persist_run)
    monkeypatch.setattr(pipelines, "_notify_pipeline_started", fake_notify_started)
    monkeypatch.setattr(pipelines, "_execute_steps_from", fake_exec_steps)
    monkeypatch.setattr(extensions, "_resolve_live_extension", fake_resolve_ext)
    monkeypatch.setattr(extensions.httpx, "AsyncClient", FakeHttpClient)
    monkeypatch.setattr(
        printer_bridge,
        "get_active_connection_raw",
        lambda conn_id=None: {
            "id": "p1",
            "name": "H2C",
            "protocol": "bambu_lan",
            "enabled": True,
            "auto_dispatch_mode": "upload_and_print",
        },
    )
    monkeypatch.setattr(printer_bridge, "dispatch_session_to_printer", fake_dispatch_printer)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        sess = client.post(
            "/api/sessions",
            json={
                "name": "CAD Only Override",
                "auto_pipeline": {
                    "enabled": True,
                    "auto_cad": True,
                    "clean_mesh": True,
                    "pipeline_id": "pipe_auto_scan",
                    "extension_id": "cost-estimator",
                    "skip_auto_pipelines": True,
                },
            },
        ).json()
        sid = sess["id"]
        _seed_session_mesh(scans_dir, sid, with_cad=True)

        assert sess["auto_pipeline"]["skip_auto_pipelines"] is True

        # Strict boolean validation
        r_bad = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"skip_auto_pipelines": "yes"}},
        )
        assert r_bad.status_code == 400

    async def run() -> None:
        # 1. Event-triggered pipelines are skipped completely
        assert await pipelines.trigger_pipelines_for_event("on_scan_complete", sid, wait=False) == []
        assert await pipelines.trigger_pipelines_for_event("on_cad_complete", sid, wait=False) == []
        assert not pipe_exec_calls

        # 2. Autopilot still runs AI CAD, but skips pipeline_id & extension_id
        ap_res = await server._dispatch_autopilot(sid)
        assert cad_calls == [sid]
        assert ap_res["extension"]["status"] == "skipped_by_preflight"
        assert ap_res["extension"]["skip_auto_pipelines"] is True
        assert not pipe_exec_calls
        assert not ext_http_calls

        # 3. Printer auto-dispatch is skipped cleanly
        sdata = server._load_session(sid)
        pr_res = await printer_bridge.maybe_auto_dispatch_to_printer(
            scan_id=sid,
            job={"id": "cad_ov_1", "status": "completed", "promoted": True},
            sdir=scans_dir / sid,
            out_dir=scans_dir / sid / "output",
        )
        assert pr_res is not None
        assert pr_res["status"] == "skipped_by_preflight"
        assert not printer_dispatch_calls

        # 4. Manual runs remain allowed
        assert sdata["auto_pipeline"]["skip_auto_pipelines"] is True
        manual_ext = await extensions.dispatch_extension_run("cost-estimator", {"session_id": sid, "fields": {}})
        assert manual_ext["ok"] is True
        assert len(ext_http_calls) == 1
        manual_pipe = await pipelines.execute_pipeline_by_id("pipe_manual", session_id=sid, wait=True)
        assert manual_pipe["status"] == "completed"
        assert pipe_exec_calls == ["pipe_manual"]

    asyncio.run(run())
