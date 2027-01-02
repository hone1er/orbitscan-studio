# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and integration tests for per-project pipeline_overrides and multi-gate checkpoint approval."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

import backend.auth_matrix as auth_matrix
import backend.cad_agent as cad_agent
import backend.cad_agent.routes as cad_routes
import backend.cad_agent.runners as cad_runners
import backend.checkpoints as checkpoints
import backend.extensions as extensions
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
    monkeypatch.setattr(printer_bridge, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    return scans_dir


def _seed_session_mesh(scans_dir: Path, session_id: str, *, with_cad: bool = True) -> Path:
    sdir = scans_dir / session_id
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    mesh_path = out_dir / "calibrated_part_mm.stl"
    mesh_path.write_bytes(b"solid test\nendsolid test\n")
    if with_cad:
        (out_dir / "rebuilt_cad_mm.stl").write_bytes(b"solid cad\nendsolid cad\n")
    return mesh_path


def test_pipeline_overrides_normalization_and_strict_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_isolated_scans(tmp_path, monkeypatch)

    # Pure helper normalization
    assert pipelines.normalize_pipeline_overrides(None) == {
        "mode": "auto",
        "include_ids": [],
        "exclude_ids": [],
    }
    norm = pipelines.normalize_pipeline_overrides(
        {
            "mode": "  CUSTOM ",
            "include_ids": [" p_a ", "p_b", "p_a"],
            "exclude_ids": ["__auto_print__", "__auto_print__", "p_c"],
        },
        strict=True,
    )
    assert norm == {
        "mode": "custom",
        "include_ids": ["p_a", "p_b"],
        "exclude_ids": ["__auto_print__", "p_c"],
    }

    # Exact 50-item boundary passes; 51 items fail strictly
    ok_50 = [f"pipe_{i}" for i in range(50)]
    assert len(pipelines.normalize_pipeline_overrides({"mode": "custom", "include_ids": ok_50}, strict=True)["include_ids"]) == 50
    with pytest.raises(ValueError):
        pipelines.normalize_pipeline_overrides({"mode": "custom", "include_ids": [f"p_{i}" for i in range(51)]}, strict=True)
    with pytest.raises(ValueError):
        pipelines.normalize_pipeline_overrides({"mode": "custom", "exclude_ids": [f"p_{i}" for i in range(51)]}, strict=True)

    # Strict HTTP 400 validation in create_session and update_session_settings
    invalid_payloads: List[Dict[str, Any]] = [
        {"pipeline_overrides": None},
        {"pipeline_overrides": "none"},
        {"pipeline_overrides": ["p1"]},
        {"pipeline_overrides": {"mode": "bogus"}},
        {"pipeline_overrides": {"mode": 123}},
        {"pipeline_overrides": {"mode": "custom", "unknown": []}},
        {"pipeline_overrides": {"mode": "custom", "include_ids": "p1"}},
        {"pipeline_overrides": {"mode": "custom", "include_ids": None}},
        {"pipeline_overrides": {"mode": "custom", "include_ids": [""]}},
        {"pipeline_overrides": {"mode": "custom", "include_ids": ["   "]}},
        {"pipeline_overrides": {"mode": "custom", "include_ids": [42]}},
        {"pipeline_overrides": {"mode": "custom", "exclude_ids": [f"p_{i}" for i in range(51)]}},
        {"skip_auto_pipelines": "yes"},
    ]

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        for bad_ap in invalid_payloads:
            r_create = client.post("/api/sessions", json={"name": "Bad Create", "auto_pipeline": bad_ap})
            assert r_create.status_code == 400, f"Expected 400 on create for {bad_ap}, got {r_create.status_code}"

        sess = client.post("/api/sessions", json={"name": "Good Session"}).json()
        sid = sess["id"]
        assert sess["auto_pipeline"]["pipeline_overrides"] == {
            "mode": "auto",
            "include_ids": [],
            "exclude_ids": [],
        }
        assert sess["auto_pipeline"]["skip_auto_pipelines"] is False

        for bad_ap in invalid_payloads:
            r_upd = client.post(f"/api/sessions/{sid}/settings", json={"auto_pipeline": bad_ap})
            assert r_upd.status_code == 400, f"Expected 400 on settings for {bad_ap}, got {r_upd.status_code}"


def test_skip_auto_pipelines_bidirectional_backward_compatibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = _setup_isolated_scans(tmp_path, monkeypatch)

    # Legacy session dict on disk with skip_auto_pipelines=True and no pipeline_overrides
    legacy_norm = server._normalize_auto_pipeline({"skip_auto_pipelines": True})
    assert legacy_norm["skip_auto_pipelines"] is True
    assert legacy_norm["pipeline_overrides"] == {"mode": "none", "include_ids": [], "exclude_ids": []}

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        # 1. create_session with skip_auto_pipelines=True (without pipeline_overrides) -> mode="none"
        s1 = client.post(
            "/api/sessions",
            json={"name": "Legacy Skip", "auto_pipeline": {"skip_auto_pipelines": True}},
        ).json()
        assert s1["auto_pipeline"]["skip_auto_pipelines"] is True
        assert s1["auto_pipeline"]["pipeline_overrides"]["mode"] == "none"

        # 2. update skip_auto_pipelines=False (without pipeline_overrides) -> mode flips "none" -> "auto"
        r2 = client.post(
            f"/api/sessions/{s1['id']}/settings",
            json={"auto_pipeline": {"skip_auto_pipelines": False}},
        )
        assert r2.status_code == 200
        assert r2.json()["auto_pipeline"]["skip_auto_pipelines"] is False
        assert r2.json()["auto_pipeline"]["pipeline_overrides"]["mode"] == "auto"

        # 3. update pipeline_overrides.mode="custom" -> skip_auto_pipelines=False
        r3 = client.post(
            f"/api/sessions/{s1['id']}/settings",
            json={
                "auto_pipeline": {
                    "pipeline_overrides": {
                        "mode": "custom",
                        "include_ids": ["pipe_manual", "pipe_manual"],
                        "exclude_ids": ["__auto_print__"],
                    }
                }
            },
        )
        assert r3.status_code == 200
        ap3 = r3.json()["auto_pipeline"]
        assert ap3["skip_auto_pipelines"] is False
        assert ap3["pipeline_overrides"] == {
            "mode": "custom",
            "include_ids": ["pipe_manual"],
            "exclude_ids": ["__auto_print__"],
        }

        # 4. update skip_auto_pipelines=False while mode=="custom" -> keeps mode=="custom"!
        r4 = client.post(
            f"/api/sessions/{s1['id']}/settings",
            json={"auto_pipeline": {"skip_auto_pipelines": False}},
        )
        assert r4.status_code == 200
        ap4 = r4.json()["auto_pipeline"]
        assert ap4["skip_auto_pipelines"] is False
        assert ap4["pipeline_overrides"] == {
            "mode": "custom",
            "include_ids": ["pipe_manual"],
            "exclude_ids": ["__auto_print__"],
        }

        # 5. update skip_auto_pipelines=True while mode=="custom" -> switches mode to "none"
        r5 = client.post(
            f"/api/sessions/{s1['id']}/settings",
            json={"auto_pipeline": {"skip_auto_pipelines": True}},
        )
        assert r5.status_code == 200
        assert r5.json()["auto_pipeline"]["skip_auto_pipelines"] is True
        assert r5.json()["auto_pipeline"]["pipeline_overrides"]["mode"] == "none"

        # 6. create_session with pipeline_overrides.mode="none" -> skip_auto_pipelines=True
        s2 = client.post(
            "/api/sessions",
            json={"name": "Override None", "auto_pipeline": {"pipeline_overrides": {"mode": "none"}}},
        ).json()
        assert s2["auto_pipeline"]["skip_auto_pipelines"] is True
        assert s2["auto_pipeline"]["pipeline_overrides"]["mode"] == "none"

        # 7. update pipeline_overrides.mode="auto" -> skip_auto_pipelines=False
        r7 = client.post(
            f"/api/sessions/{s2['id']}/settings",
            json={"auto_pipeline": {"pipeline_overrides": {"mode": "auto"}}},
        )
        assert r7.status_code == 200
        assert r7.json()["auto_pipeline"]["skip_auto_pipelines"] is False
        assert r7.json()["auto_pipeline"]["pipeline_overrides"]["mode"] == "auto"

        # Verify persisted session.json on disk stays canonical
        on_disk = json.loads((scans_dir / s2["id"] / "session.json").read_text(encoding="utf-8"))
        assert on_disk["auto_pipeline"]["skip_auto_pipelines"] is False
        assert on_disk["auto_pipeline"]["pipeline_overrides"]["mode"] == "auto"


def test_trigger_pipelines_for_event_honors_auto_none_and_custom_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_isolated_scans(tmp_path, monkeypatch)

    saved_pipelines = [
        {
            "id": "pipe_scan_dfm",
            "name": "DFM on Scan",
            "trigger": {"type": "on_scan_complete"},
            "steps": [{"step_id": "s1", "extension_id": "dfm-inspector", "trigger_on": "pipeline_start", "timeout_s": 30}],
        },
        {
            "id": "pipe_cad_quote",
            "name": "Quote on CAD",
            "trigger": {"type": "on_cad_complete"},
            "steps": [{"step_id": "s1", "extension_id": "cost-estimator", "trigger_on": "pipeline_start", "timeout_s": 30}],
        },
        {
            "id": "pipe_cad_bambu",
            "name": "Bambu Auto Print",
            "trigger": {"type": "on_cad_complete"},
            "steps": [{"step_id": "s1", "extension_id": "bambu-studio", "trigger_on": "pipeline_start", "timeout_s": 30}],
        },
        {
            "id": "pipe_manual_cnc",
            "name": "Manual CNC Prep",
            "trigger": {"type": "manual"},
            "steps": [{"step_id": "s1", "extension_id": "cnc-cam-prep", "trigger_on": "pipeline_start", "timeout_s": 30}],
        },
    ]
    executed: List[tuple[str, str]] = []

    async def fake_list_pipelines() -> List[Dict[str, Any]]:
        return list(saved_pipelines)

    async def fake_execute_pipeline(
        pipeline_id: str,
        *,
        session_id: str | None = None,
        fields_by_step: Any = None,
        wait: bool = True,
        trigger_event: str | None = None,
    ) -> Dict[str, Any]:
        executed.append((pipeline_id, str(trigger_event or "")))
        return {"run_id": f"run_{pipeline_id}", "pipeline_id": pipeline_id, "status": "completed"}

    monkeypatch.setattr(pipelines, "list_pipelines", fake_list_pipelines)
    monkeypatch.setattr(pipelines, "execute_pipeline_by_id", fake_execute_pipeline)

    async def run() -> None:
        # 1. mode="auto" -> runs matching event triggers only, never manual
        s_auto = await server.create_session({"name": "Auto Mode", "auto_pipeline": {"auto_cad": True}})
        executed.clear()
        await pipelines.trigger_pipelines_for_event("on_scan_complete", s_auto["id"], wait=False)
        await pipelines.trigger_pipelines_for_event("on_cad_complete", s_auto["id"], wait=False)
        assert executed == [
            ("pipe_scan_dfm", "on_scan_complete"),
            ("pipe_cad_quote", "on_cad_complete"),
            ("pipe_cad_bambu", "on_cad_complete"),
        ]

        # 2. mode="none" -> runs nothing
        s_none = await server.create_session(
            {"name": "None Mode", "auto_pipeline": {"pipeline_overrides": {"mode": "none"}}}
        )
        executed.clear()
        assert await pipelines.trigger_pipelines_for_event("on_scan_complete", s_none["id"], wait=False) == []
        assert await pipelines.trigger_pipelines_for_event("on_cad_complete", s_none["id"], wait=False) == []
        assert executed == []

        # 3. mode="custom" with auto_cad=True:
        #    - excludes pipe_cad_bambu
        #    - includes pipe_manual_cnc (should NOT run on_scan_complete, SHOULD run on_cad_complete)
        #    - includes pipe_scan_dfm explicitly (should run on_scan_complete, NOT on_cad_complete)
        s_custom_cad = await server.create_session(
            {
                "name": "Custom CAD Final",
                "auto_pipeline": {
                    "auto_cad": True,
                    "pipeline_overrides": {
                        "mode": "custom",
                        "include_ids": ["pipe_manual_cnc", "pipe_scan_dfm"],
                        "exclude_ids": ["pipe_cad_bambu"],
                    },
                },
            }
        )
        executed.clear()
        await pipelines.trigger_pipelines_for_event("on_scan_complete", s_custom_cad["id"], wait=False)
        assert executed == [("pipe_scan_dfm", "on_scan_complete")]

        executed.clear()
        await pipelines.trigger_pipelines_for_event("on_cad_complete", s_custom_cad["id"], wait=False)
        assert executed == [
            ("pipe_cad_quote", "on_cad_complete"),
            ("pipe_manual_cnc", "on_cad_complete"),
        ]

        # 4. mode="custom" with auto_cad=False:
        #    - on_scan_complete IS the session's final stage -> manual opt-in runs on_scan_complete!
        s_custom_scan = await server.create_session(
            {
                "name": "Custom Scan Final",
                "auto_pipeline": {
                    "auto_cad": False,
                    "pipeline_overrides": {
                        "mode": "custom",
                        "include_ids": ["pipe_manual_cnc"],
                        "exclude_ids": ["pipe_scan_dfm"],
                    },
                },
            }
        )
        executed.clear()
        await pipelines.trigger_pipelines_for_event("on_scan_complete", s_custom_scan["id"], wait=False)
        assert executed == [("pipe_manual_cnc", "on_scan_complete")]

    asyncio.run(run())


def test_auto_print_mute_in_printer_bridge_and_finalize_rebuilt_cad_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = _setup_isolated_scans(tmp_path, monkeypatch)
    printer_dispatch_calls: List[str] = []
    triggered_events: List[tuple[str, str]] = []

    monkeypatch.setattr(
        printer_bridge,
        "get_active_connection_raw",
        lambda conn_id=None: {
            "id": "p1",
            "name": "Bambu H2C",
            "protocol": "bambu_lan",
            "enabled": True,
            "auto_dispatch_mode": "upload_and_print",
        },
    )

    async def fake_dispatch_printer(scan_id: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        printer_dispatch_calls.append(scan_id)
        return {"ok": True, "status": "uploaded", "message": "Uploaded"}

    async def fake_trigger_event(event: str, session_id: str, **kwargs: Any) -> List[Dict[str, Any]]:
        triggered_events.append((event, session_id))
        return [{"run_id": "prun_1", "pipeline_id": "pipe_cad_quote", "status": "completed"}]

    monkeypatch.setattr(printer_bridge, "dispatch_session_to_printer", fake_dispatch_printer)
    monkeypatch.setattr(pipelines, "trigger_pipelines_for_event", fake_trigger_event)

    # Stub geometry/render helpers for _finalize_rebuilt_cad_job
    monkeypatch.setattr(
        cad_agent,
        "compare_cad_to_scan",
        lambda _s, _c: {"grade": "PASS", "p95_mm": 0.2, "median_mm": 0.08, "max_mm": 0.4},
    )
    monkeypatch.setattr(cad_agent, "_maybe_compute_per_face_deviation", lambda _s, _c: None)
    monkeypatch.setattr(
        cad_agent,
        "qa_printability",
        lambda _c: {"watertight": True, "printable": True, "extents_mm": {"x": 30.0, "y": 20.0, "z": 10.0}},
    )
    monkeypatch.setattr(cad_agent, "render_comparison_views", lambda *_a, **_kw: {"width": 16, "height": 16})

    async def run() -> None:
        # 1. Direct maybe_auto_dispatch_to_printer skips when mode="custom" and "__auto_print__" excluded
        sess_muted = await server.create_session(
            {
                "name": "Mute Auto Print",
                "auto_pipeline": {
                    "pipeline_overrides": {
                        "mode": "custom",
                        "include_ids": [],
                        "exclude_ids": ["__auto_print__"],
                    }
                },
            }
        )
        sid = sess_muted["id"]
        mesh_path = _seed_session_mesh(scans_dir, sid, with_cad=True)
        sdir = scans_dir / sid
        out_dir = sdir / "output"
        job_dir = sdir / "cad_job" / "job_mute_1"
        job_dir.mkdir(parents=True, exist_ok=True)
        rebuilt_stl = job_dir / "rebuilt.stl"
        rebuilt_stl.write_bytes(b"solid cad\nendsolid cad\n")

        direct_res = await printer_bridge.maybe_auto_dispatch_to_printer(
            scan_id=sid,
            job={"id": "job_mute_1", "status": "completed", "promoted": True},
            sdir=sdir,
            out_dir=out_dir,
        )
        assert direct_res is not None
        assert direct_res["status"] == "skipped_by_preflight"
        assert not printer_dispatch_calls

        # 2. _finalize_rebuilt_cad_job lets non-excluded pipelines run while skipping auto-printer dispatch
        job_obj: Dict[str, Any] = {
            "id": "job_mute_1",
            "job_id": "job_mute_1",
            "scan_id": sid,
            "status": "running",
            "log": [],
            "artifacts": [],
            "require_review": False,
        }
        await cad_agent._finalize_rebuilt_cad_job(
            job=job_obj,
            job_id="job_mute_1",
            scan_id=sid,
            sdir=sdir,
            out_dir=out_dir,
            job_dir=job_dir,
            mesh_path=mesh_path,
            rebuilt_stl=rebuilt_stl,
            part_name="mute_part",
            cad_adapter="solidcraft",
            label="TestRunner",
        )
        assert job_obj["status"] == "completed"
        assert triggered_events == [("on_cad_complete", sid)]
        assert job_obj["printer_dispatch"]["status"] == "skipped_by_preflight"
        assert not printer_dispatch_calls

        # 3. mode="none" skips BOTH pipelines and printer auto-dispatch in _finalize_rebuilt_cad_job
        sess_none = await server.create_session(
            {
                "name": "None Override",
                "auto_pipeline": {"pipeline_overrides": {"mode": "none"}},
            }
        )
        sid_none = sess_none["id"]
        mesh_none = _seed_session_mesh(scans_dir, sid_none, with_cad=True)
        sdir_none = scans_dir / sid_none
        out_none = sdir_none / "output"
        job_dir_none = sdir_none / "cad_job" / "job_none_1"
        job_dir_none.mkdir(parents=True, exist_ok=True)
        rebuilt_none = job_dir_none / "rebuilt.stl"
        rebuilt_none.write_bytes(b"solid cad\nendsolid cad\n")

        triggered_events.clear()
        job_none: Dict[str, Any] = {
            "id": "job_none_1",
            "job_id": "job_none_1",
            "scan_id": sid_none,
            "status": "running",
            "log": [],
            "artifacts": [],
            "require_review": False,
        }
        await cad_agent._finalize_rebuilt_cad_job(
            job=job_none,
            job_id="job_none_1",
            scan_id=sid_none,
            sdir=sdir_none,
            out_dir=out_none,
            job_dir=job_dir_none,
            mesh_path=mesh_none,
            rebuilt_stl=rebuilt_none,
            part_name="none_part",
            cad_adapter="solidcraft",
            label="TestRunner",
        )
        assert job_none["status"] == "completed"
        assert triggered_events == []
        assert "printer_dispatch" not in job_none
        assert not printer_dispatch_calls

    asyncio.run(run())


def test_multi_gate_unapproved_gates_and_atomic_also_approve_for_manual_print(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = _setup_isolated_scans(tmp_path, monkeypatch)
    dispatched_printer: List[Dict[str, Any]] = []

    async def fake_printer_dispatch(session_id: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        dispatched_printer.append({"session_id": session_id, "version": kwargs.get("version")})
        return {"ok": True, "status": "uploaded", "message": "Uploaded to printer"}

    monkeypatch.setattr(printer_bridge, "dispatch_session_to_printer", fake_printer_dispatch)

    # Pure unit check of get_unapproved_gates and build_checkpoint_blocked_payload
    sample_session: Dict[str, Any] = {
        "id": "scan_multi",
        "auto_pipeline": {"checkpoints": {"cad_approval": True, "print_approval": True}},
    }
    assert checkpoints.get_unapproved_gates(
        sample_session, ("cad_approval", "print_approval", "cad_approval")
    ) == ["cad_approval", "print_approval"]
    with pytest.raises(ValueError):
        checkpoints.get_unapproved_gates(sample_session, ("bogus_gate",))

    blocked_payload = checkpoints.build_checkpoint_blocked_payload(
        sample_session,
        "cad_approval",
        unapproved_gates=["cad_approval", "print_approval"],
    )
    assert blocked_payload["checkpoint"] == "cad_approval"
    assert blocked_payload["unapproved_gates"] == ["cad_approval", "print_approval"]

    # Auth matrix must remain 100% clean (no unregistered routes added)
    _, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert not missing, f"Unregistered routes: {missing}"
    assert not orphans, f"Orphan auth matrix entries: {orphans}"

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        sess = client.post(
            "/api/sessions",
            json={
                "name": "Multi Gate Print",
                "auto_pipeline": {
                    "checkpoints": {
                        "cad_approval": True,
                        "print_approval": True,
                    }
                },
            },
        ).json()
        sid = sess["id"]
        _seed_session_mesh(scans_dir, sid, with_cad=True)

        # 1. Manual Stage 3 print dispatch returns 409 with BOTH unapproved gates (strictly blocked!)
        r_block = client.post(f"/api/sessions/{sid}/printer/dispatch", json={"start_print": False, "version": "best"})
        assert r_block.status_code == 409
        body = r_block.json()
        assert body["checkpoint_required"] is True
        assert body["checkpoint"] == "cad_approval"
        assert body["unapproved_gates"] == ["cad_approval", "print_approval"]
        assert not dispatched_printer

        # 1b. Reload / GET checkpoints must preserve required_gates so UI keeps combined CTA after reload
        r_chk = client.get(f"/api/sessions/{sid}/checkpoints")
        assert r_chk.status_code == 200
        chk_map = r_chk.json()["checkpoint_summary"]
        assert chk_map["cad_approval"]["status"] == "waiting_approval"
        assert chk_map["cad_approval"]["required_gates"] == ["cad_approval", "print_approval"]
        assert chk_map["print_approval"]["required_gates"] == []

        # Disabling print_approval shrinks cad_approval.required_gates dynamically to ["cad_approval"]
        r_dis = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"checkpoints": {"cad_approval": True, "print_approval": False}}},
        )
        assert r_dis.status_code == 200
        chk_shrunk = client.get(f"/api/sessions/{sid}/checkpoints").json()["checkpoint_summary"]
        assert chk_shrunk["cad_approval"]["required_gates"] == ["cad_approval"]

        # Re-enabling print_approval restores ["cad_approval", "print_approval"] while still waiting
        r_reen = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"checkpoints": {"cad_approval": True, "print_approval": True}}},
        )
        assert r_reen.status_code == 200
        chk_restored = client.get(f"/api/sessions/{sid}/checkpoints").json()["checkpoint_summary"]
        assert chk_restored["cad_approval"]["required_gates"] == ["cad_approval", "print_approval"]

        # 2. Strict HTTP 400 validation for invalid also_approve entries
        for bad_also in ("print_approval", 123, {"print_approval": True}, ["bogus_gate"], [123], [""]):
            r_bad = client.post(
                f"/api/sessions/{sid}/checkpoints/cad_approval/approve",
                json={"also_approve": bad_also, "resume": True},
            )
            assert r_bad.status_code == 400, f"Expected 400 for also_approve={bad_also!r}"
        assert not dispatched_printer

        # 3. Single-click atomic approval ("Approve CAD & Print") approves both gates and dispatches immediately!
        r_app = client.post(
            f"/api/sessions/{sid}/checkpoints/cad_approval/approve",
            json={"also_approve": ["print_approval"], "resume": True, "note": "Verified CAD & bed"},
        )
        assert r_app.status_code == 200
        app_body = r_app.json()
        assert app_body["ok"] is True
        assert app_body["already_approved"] is False
        assert app_body["approved_gates"] == ["cad_approval", "print_approval"]
        assert app_body["checkpoint_summary"]["cad_approval"]["green"] is True
        assert app_body["checkpoint_summary"]["print_approval"]["green"] is True
        assert app_body["checkpoint_summary"]["cad_approval"]["required_gates"] == []
        assert app_body["checkpoint_summary"]["print_approval"]["required_gates"] == []
        assert len(app_body["resumed"]) == 1
        assert app_body["resumed"][0]["kind"] == "printer_dispatch"
        assert app_body["resumed"][0]["ok"] is True
        assert dispatched_printer == [{"session_id": sid, "version": "best"}]

        # 4. Idempotent repeat call does NOT re-dispatch printer
        r_dup = client.post(
            f"/api/sessions/{sid}/checkpoints/cad_approval/approve",
            json={"also_approve": ["print_approval"], "resume": True},
        )
        assert r_dup.status_code == 200
        assert r_dup.json()["already_approved"] is True
        assert r_dup.json()["resumed"] == []
        assert len(dispatched_printer) == 1

        # 5. Resetting print_approval only: partial already_approved approves print_approval cleanly
        r_rst = client.post(f"/api/sessions/{sid}/checkpoints/print_approval/reset")
        assert r_rst.status_code == 200
        assert r_rst.json()["checkpoint_summary"]["cad_approval"]["green"] is True
        assert r_rst.json()["checkpoint_summary"]["print_approval"]["green"] is False

        r_block_scan = client.post(
            f"/api/sessions/{sid}/printer/dispatch", json={"start_print": False, "version": "scan"}
        )
        assert r_block_scan.status_code == 409
        assert r_block_scan.json()["checkpoint"] == "print_approval"
        assert r_block_scan.json()["unapproved_gates"] == ["print_approval"]

        # Approving cad_approval with also_approve=["print_approval"] still approves print_approval and resumes!
        r_partial = client.post(
            f"/api/sessions/{sid}/checkpoints/cad_approval/approve",
            json={"also_approve": ["print_approval"], "resume": True},
        )
        assert r_partial.status_code == 200
        assert r_partial.json()["already_approved"] is False
        assert r_partial.json()["checkpoint_summary"]["print_approval"]["green"] is True
        assert len(dispatched_printer) == 2
        assert dispatched_printer[-1]["version"] == "scan"
