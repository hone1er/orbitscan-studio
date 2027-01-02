# SPDX-License-Identifier: AGPL-3.0-or-later
"""Integration tests for `/api/sessions/{sid}/chat-events`, `/chat/send`, `/chat/gates/{gate_id}/act`,
auth_matrix coverage, hardware lease HTTP 409 contention, and Chloe's pre-scan polish #1.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

import backend.auth_matrix as auth_matrix
from backend import chat_stream
from backend import prescan_setup_routes
from backend import server
from backend.cad_agent import store as cad_store


@pytest.fixture()
def isolated_studio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_store, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_store, "_PERSISTED_JOBS_LOADED", True)
    monkeypatch.setattr(cad_store, "_JOBS", {})
    monkeypatch.setattr(server, "get_api_token", lambda: "")
    # Reset hardware lease cleanly
    asyncio.run(server.hub.hardware_lease.preempt_estop())

    sid = "sess_chat_test"
    sdir = scans_dir / sid
    sdir.mkdir(parents=True, exist_ok=True)
    session_data = {
        "id": sid,
        "name": "Test Bracket",
        "created_at": "2027-01-01T00:00:00",
        "frames": [],
        "auto_pipeline": {"notes": ""},
        "prescan_setup": prescan_setup_routes._default_prescan_setup(),
    }
    (sdir / "session.json").write_text(json.dumps(session_data), encoding="utf-8")
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    yield client, sid, scans_dir
    asyncio.run(server.hub.hardware_lease.preempt_estop())


def test_chat_routes_auth_matrix_100_percent_coverage() -> None:
    reg_count, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert reg_count > 0
    assert missing == [], f"Missing from ROUTE_AUTH_MATRIX: {missing}"
    assert orphans == [], f"Orphan ROUTE_AUTH_MATRIX entries: {orphans}"
    for method, path in (
        ("GET", "/api/sessions/demo/chat-events"),
        ("POST", "/api/sessions/demo/chat/send"),
        ("POST", "/api/sessions/demo/chat/gates/g1/act"),
    ):
        assert auth_matrix.policy_tier_for_request(path, method) == auth_matrix.TIER_PAIRED_DEVICE


def test_chat_events_get_and_cad_brief_send_and_after_seq(isolated_studio) -> None:
    client, sid, _ = isolated_studio

    r0 = client.get(f"/api/sessions/{sid}/chat-events?after_seq=0&limit=300")
    assert r0.status_code == 200
    body0 = r0.json()
    assert body0["ok"] is True
    assert body0["session_id"] == sid
    assert body0["events"] == []
    assert body0["latest_seq"] == 0
    assert body0["pending_gates"] == []
    assert any(t["kind"] == "cad_brief" for t in body0["active_targets"])
    assert body0["hardware_lease"] is None

    # Send explicit cad_brief note
    r_send = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={
            "client_message_id": "msg_brief_1",
            "target": {"kind": "cad_brief", "id": None},
            "text": "Keep outer flange 3.2 mm thick",
        },
    )
    assert r_send.status_code == 200
    sb = r_send.json()
    assert sb["ok"] is True
    assert sb["delivery_mode"] == "cad_brief"
    assert sb["delivery_tag"] == "Saved to CAD brief"
    assert sb["event"]["id"] == "msg_brief_1"
    assert sb["latest_seq"] == 1
    assert "3.2 mm" in server._load_session(sid)["auto_pipeline"]["notes"]

    # Incremental replay with after_seq=1 returns empty, after_seq=0 returns the event
    r1 = client.get(f"/api/sessions/{sid}/chat-events?after_seq=1")
    assert r1.status_code == 200
    assert r1.json()["events"] == []
    assert r1.json()["latest_seq"] == 1


def test_explicit_targets_never_fall_back_to_cad_brief_on_error(isolated_studio) -> None:
    client, sid, _ = isolated_studio

    # Prescan is idle -> must return 409, NOT append to auto_pipeline.notes!
    r_ps = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "prescan_steer", "id": None}, "text": "Zoom in closer"},
    )
    assert r_ps.status_code == 409
    assert server._load_session(sid)["auto_pipeline"]["notes"] == ""

    # Missing CAD job -> 404, notes untouched
    r_cad = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "cad_reply", "id": "job_missing"}, "text": "Use M3"},
    )
    assert r_cad.status_code == 404
    assert server._load_session(sid)["auto_pipeline"]["notes"] == ""

    # Paused / handoff_ready CAD job -> cad_revision must return 409, notes untouched
    cad_store._JOBS["job_paused"] = {
        "id": "job_paused",
        "scan_id": sid,
        "status": "paused",
        "pause_reason": "usage_limit",
    }
    r_rev = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "cad_revision", "id": "job_paused"}, "text": "Add fillet"},
    )
    assert r_rev.status_code == 409
    assert server._load_session(sid)["auto_pipeline"]["notes"] == ""

    # No waiting pipeline -> 409, notes untouched
    r_pl = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "pipeline_gate", "id": None}, "text": "approve"},
    )
    assert r_pl.status_code == 409
    assert server._load_session(sid)["auto_pipeline"]["notes"] == ""

    # Missing extension job -> 404, notes untouched
    r_ext = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "extension_reply", "id": "missing_job"}, "text": "ok"},
    )
    assert r_ext.status_code == 404
    assert server._load_session(sid)["auto_pipeline"]["notes"] == ""

    # Invalid target.kind -> 400, notes untouched
    r_bad = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "bogus_target"}, "text": "hello"},
    )
    assert r_bad.status_code == 400
    assert server._load_session(sid)["auto_pipeline"]["notes"] == ""


def test_explicit_target_routing_delegates_across_kinds(isolated_studio, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = isolated_studio
    calls: list[tuple[str, Any]] = []

    # 1. Prescan steer
    data = server._load_session(sid)
    data["prescan_setup"]["status"] = "probing"
    data["prescan_setup"]["run_id"] = "ps_run_1"
    server._save_session(sid, data)
    r_ps = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "prescan_queue_steer", "id": "ps_run_1"}, "text": "Focus on top lip"},
    )
    assert r_ps.status_code == 200
    assert r_ps.json()["delivery_mode"] == "queued_next_round"

    # 2. CAD queue steer
    cad_store._JOBS["job_run_1"] = {
        "id": "job_run_1",
        "scan_id": sid,
        "status": "running",
        "chat_events": [],
        "log": [],
    }
    r_cad = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "cad_queue_steer", "id": "job_run_1"}, "text": "Keep chamfers 1mm"},
    )
    assert r_cad.status_code == 200
    assert r_cad.json()["delivery_mode"] == "queued_between_steps"

    # 3. CAD revision on completed job
    cad_store._JOBS["job_done_1"] = {
        "id": "job_done_1",
        "scan_id": sid,
        "status": "completed",
        "waiting_for_agent": False,
    }
    from backend.cad_agent import routes as cad_routes

    async def _fake_req_changes(job_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        calls.append(("cad_revision", (job_id, payload)))
        return {"ok": True, "job": {"id": job_id, "status": "running"}}

    monkeypatch.setattr(cad_routes, "api_cad_agent_request_changes", _fake_req_changes)
    r_rev = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "cad_revision", "id": "job_done_1"}, "text": "Thicken ribs by 0.5mm"},
    )
    assert r_rev.status_code == 200
    assert calls[-1][0] == "cad_revision"
    assert calls[-1][1][0] == "job_done_1"

    # 4. Mesh edit
    from backend import mesh_edit_sessions

    async def _fake_me_get(_sid: str) -> Dict[str, Any]:
        return {"version": 2, "pending": None}

    async def _fake_me_preview(_sid: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        calls.append(("mesh_edit", payload))
        return {"version": 2, "pending": {"edit_id": "e_1234567890ab", "status": "planning"}}

    monkeypatch.setattr(mesh_edit_sessions, "get_mesh_edit", _fake_me_get)
    monkeypatch.setattr(mesh_edit_sessions, "preview_mesh_edit", _fake_me_preview)
    r_me = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "mesh_edit", "id": None}, "text": "Smooth top face"},
    )
    assert r_me.status_code == 200
    assert calls[-1] == ("mesh_edit", {"base_version": 2, "instructions": "Smooth top face"})

    # 5. Pipeline gate
    from backend import pipelines

    async def _fake_get_run(rid: str) -> Dict[str, Any]:
        return {"id": rid, "session_id": sid, "status": "waiting_input"}

    async def _fake_resume_run(rid: str, **kwargs: Any) -> Dict[str, Any]:
        calls.append(("pipeline_gate", (rid, kwargs)))
        return {"id": rid, "status": "running"}

    monkeypatch.setattr(pipelines, "get_run", _fake_get_run)
    monkeypatch.setattr(pipelines, "resume_pipeline_run", _fake_resume_run)
    r_pl = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "pipeline_gate", "id": "pr_99"}, "text": "Use PETG"},
    )
    assert r_pl.status_code == 200
    assert calls[-1][0] == "pipeline_gate"

    # 6. Extension reply
    from backend import extensions

    async def _fake_ext_reply(ext_id: str, job_id: str, message: str = "", **kwargs: Any) -> Dict[str, Any]:
        calls.append(("extension_reply", (ext_id, job_id, message)))
        return {"ok": True, "extension_id": ext_id, "job_id": job_id}

    monkeypatch.setattr(extensions, "reply_extension_job", _fake_ext_reply)
    r_ext = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={"target": {"kind": "extension_reply", "id": "dfm-inspector:ej_5"}, "text": "Ignore thin rib"},
    )
    assert r_ext.status_code == 200
    assert calls[-1] == ("extension_reply", ("dfm-inspector", "ej_5", "Ignore thin rib"))


def test_gate_act_idempotent_and_dispatches_all_kinds(isolated_studio, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = isolated_studio
    dispatched: list[tuple[str, Any]] = []

    # Seed workflow_checkpoint gate
    data = server._load_session(sid)
    data["auto_pipeline"]["checkpoints"] = {"mesh_approval": True}
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:cp_mesh",
            "source": "checkpoint",
            "type": "gate",
            "stage": "mesh_approval",
            "text": "Approve mesh",
            "gate": {
                "gate_id": "cp_mesh",
                "gate_kind": "workflow_checkpoint",
                "status": "pending",
                "blocking": True,
                "title": "Mesh Approval",
                "detail": "Approve reconstructed mesh",
                "inspect_target": {"stage": 1, "layer": "raw"},
                "actions": [{"id": "approve", "label": "Approve 3D Mesh", "cls": "emerald"}],
                "meta": {"checkpoint": "mesh_approval"},
            },
        },
    )
    # Seed cad_exec_consent gate
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:cad_exec_1",
            "source": "cad",
            "type": "gate",
            "text": "Enable local exec",
            "gate": {
                "gate_id": "cad_exec_1",
                "gate_kind": "cad_exec_consent",
                "status": "pending",
                "blocking": True,
                "title": "Enable Local Execution",
                "detail": "Needs consent",
                "actions": [
                    {"id": "enable", "label": "Enable", "cls": "primary"},
                    {"id": "dismiss", "label": "Dismiss", "cls": "ghost"},
                ],
                "meta": {"job_id": "j1"},
            },
        },
    )
    # Seed part_flip gate
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:flip_1",
            "source": "active_vision",
            "type": "gate",
            "text": "Flip part",
            "gate": {
                "gate_id": "flip_1",
                "gate_kind": "part_flip",
                "status": "pending",
                "blocking": True,
                "title": "Flip Part",
                "detail": "Flip upside down",
                "inspect_target": {"stage": 1, "layer": "raw"},
                "actions": [
                    {"id": "flipped", "label": "Part Flipped", "cls": "emerald"},
                    {"id": "dismissed", "label": "Skip", "cls": "ghost"},
                ],
                "meta": {"flip_id": "flip_1"},
            },
        },
    )
    server._save_session(sid, data)

    # 1. Act on workflow_checkpoint gate
    r1 = client.post(
        f"/api/sessions/{sid}/chat/gates/cp_mesh/act",
        json={"action_id": "approve", "note": "Looks great"},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["ok"] is True
    assert b1["already_resolved"] is False
    assert b1["event"]["gate"]["status"] == "resolved"
    assert b1["event"]["gate"]["resolved_action"] == "approve"

    # 2. Second call is idempotent -> already_resolved=True
    r2 = client.post(
        f"/api/sessions/{sid}/chat/gates/cp_mesh/act",
        json={"action_id": "approve"},
    )
    assert r2.status_code == 200
    assert r2.json()["already_resolved"] is True

    # 3. cad_exec_consent respects hard ORBITSCAN_ALLOW_CAD_CODE_EXEC=0 lock (HTTP 409)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
    r_exec_locked = client.post(
        f"/api/sessions/{sid}/chat/gates/cad_exec_1/act",
        json={"action_id": "enable"},
    )
    assert r_exec_locked.status_code == 409

    # 4. Dismiss cad_exec_consent resolves cleanly
    r_exec_dismiss = client.post(
        f"/api/sessions/{sid}/chat/gates/cad_exec_1/act",
        json={"action_id": "dismiss"},
    )
    assert r_exec_dismiss.status_code == 200
    assert r_exec_dismiss.json()["already_resolved"] is False

    # 5. part_flip gate dispatches to active_vision_routes.acknowledge_active_vision_part_flip
    from backend import active_vision_routes

    async def _fake_flip_ack(s: str, pl: Dict[str, Any]) -> Dict[str, Any]:
        dispatched.append(("part_flip", (s, pl)))
        return {"ok": True, "flip_request": {"status": pl["status"]}}

    monkeypatch.setattr(active_vision_routes, "acknowledge_active_vision_part_flip", _fake_flip_ack)
    r_flip = client.post(
        f"/api/sessions/{sid}/chat/gates/flip_1/act",
        json={"action_id": "flipped", "note": "Centered on mat"},
    )
    assert r_flip.status_code == 200
    assert r_flip.json()["already_resolved"] is False
    assert dispatched[-1] == ("part_flip", (sid, {"status": "flipped", "user_note": "Centered on mat"}))


def test_hardware_lease_blocks_rig_jog_with_409_and_estop_preempts(isolated_studio, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = isolated_studio
    monkeypatch.setattr(server.hub.rig, "connected", True)

    async def _fake_stop(**_kw: Any) -> Dict[str, Any]:
        return {"connected": True, "stopped": True}

    monkeypatch.setattr(server.hub.rig, "stop", _fake_stop)

    asyncio.run(server.hub.hardware_lease.acquire("prescan", session_id=sid, label="AI Pre-Scan Setup"))

    # Manual jog while prescan holds lease -> 409 hardware_busy
    r_busy = client.post("/api/rig/jog", json={"delta_deg": 10.0})
    assert r_busy.status_code == 409
    err_body = r_busy.json()
    assert err_body["error_code"] == "hardware_busy"
    assert err_body["current_lease"]["holder"] == "prescan"

    # GET /chat-events exposes current hardware_lease
    r_ev = client.get(f"/api/sessions/{sid}/chat-events")
    assert r_ev.status_code == 200
    assert r_ev.json()["hardware_lease"]["holder"] == "prescan"

    # E-Stop via /api/rig/jog {"stop": true} preempts lease immediately
    r_stop = client.post("/api/rig/jog", json={"stop": True})
    assert r_stop.status_code == 200
    assert server.hub.hardware_lease.current_lease_dict() is None


def test_prescan_apply_updates_agent_summary_clearing_stale_probe_text(isolated_studio) -> None:
    """Regression test for Chloe's minor polish #1: stale Probe 1 text must not linger after apply."""
    client, sid, _ = isolated_studio
    data = server._load_session(sid)
    data["prescan_setup"]["status"] = "probing"
    data["prescan_setup"]["agent_summary"] = "Probe 1 shows part slightly under-filled at 1.00x; zooming in..."
    server._save_session(sid, data)

    r_apply = client.post(
        f"/api/sessions/{sid}/prescan-setup/apply",
        json={"zoom_factor": 2.15, "focus_mode": "auto", "torch": False, "ev_bias": 0.0},
    )
    assert r_apply.status_code == 200
    ps_out = r_apply.json()["prescan_setup"]
    assert "Probe 1" not in ps_out["agent_summary"]
    assert "2.15×" in ps_out["agent_summary"]
    assert ps_out["agent_summary"] == ps_out["message"]


def test_chat_routes_enforce_mutation_gate_on_lan_and_non_json(
    isolated_studio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #1 [P0]: Non-loopback LAN clients without ORBITSCAN_API_TOKEN get 403; non-JSON gets 415."""
    _local_client, sid, _ = isolated_studio
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")

    data = server._load_session(sid)
    for gid, gkind, act_id, meta in (
        ("g_exec", "cad_exec_consent", "enable", {"job_id": "j1"}),
        ("g_q", "cad_question", "reply", {"job_id": "j1"}),
        ("g_ul", "cad_usage_limit", "resume", {"job_id": "j1"}),
        ("g_me", "mesh_edit_preview", "accept", {"edit_id": "e_1234567890ab"}),
    ):
        chat_stream.append_project_chat_event(
            data,
            {
                "id": f"gate:{gid}",
                "source": "cad" if gkind.startswith("cad_") else "mesh_edit",
                "type": "gate",
                "text": gid,
                "gate": {
                    "gate_id": gid,
                    "gate_kind": gkind,
                    "status": "pending",
                    "blocking": True,
                    "title": gid,
                    "actions": [{"id": act_id, "label": "Go"}],
                    "meta": meta,
                },
            },
        )
    server._save_session(sid, data)

    with TestClient(server.app, client=("203.0.113.20", 50000)) as remote:
        for gid, act in (
            ("g_exec", "enable"),
            ("g_q", "reply"),
            ("g_ul", "resume"),
            ("g_me", "accept"),
        ):
            r = remote.post(f"/api/sessions/{sid}/chat/gates/{gid}/act", json={"action_id": act})
            assert r.status_code == 403, f"Expected 403 for remote gate {gid}, got {r.status_code}: {r.text}"

        for tkind, tid in (
            ("cad_reply", "j1"),
            ("cad_live_steer", "j1"),
            ("cad_queue_steer", "j1"),
            ("cad_revision", "j1"),
            ("mesh_edit", None),
        ):
            r = remote.post(
                f"/api/sessions/{sid}/chat/send",
                json={"target": {"kind": tkind, "id": tid}, "text": "hello"},
            )
            assert r.status_code == 403, f"Expected 403 for remote target {tkind}, got {r.status_code}: {r.text}"

    with TestClient(server.app, client=("127.0.0.1", 50000)) as local:
        r_415 = local.post(
            f"/api/sessions/{sid}/chat/send",
            content='{"target":{"kind":"mesh_edit","id":null},"text":"cut"}',
            headers={"Content-Type": "text/plain"},
        )
        assert r_415.status_code == 415
        r_415_gate = local.post(
            f"/api/sessions/{sid}/chat/gates/g_exec/act",
            content='{"action_id":"enable"}',
            headers={"Content-Type": "text/plain"},
        )
        assert r_415_gate.status_code == 415


def test_extensions_note_target_saves_project_notes_and_appends_event(isolated_studio) -> None:
    """Finding #2 [P1]: Idle Stage 4 extensions_note target returns 200 and saves project notes."""
    client, sid, _ = isolated_studio
    r = client.post(
        f"/api/sessions/{sid}/chat/send",
        json={
            "client_message_id": "msg_ext_note_1",
            "target": {"kind": "extensions_note", "id": ""},
            "text": "Prefer PETG for production batch",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["delivery_mode"] == "extensions_note"
    assert body["delivery_tag"] == "Saved to project notes"
    assert "PETG" in server._load_session(sid)["auto_pipeline"]["notes"]
    assert any(e["id"] == "msg_ext_note_1" for e in server._load_session(sid)["project_chat_events"])


@pytest.mark.asyncio
async def test_mesh_edit_preview_gate_omits_undo_when_can_undo_false(
    isolated_studio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #5 [P2]: First mesh edit preview gate card hides Undo until history exists."""
    _client, sid, _ = isolated_studio
    from backend import mesh_edit_sessions

    captured: list[Dict[str, Any]] = []

    async def _fake_record(_sid: str, event: Dict[str, Any], **_kw: Any) -> Dict[str, Any]:
        captured.append(event)
        return event

    monkeypatch.setattr(chat_stream, "record_session_chat_event", _fake_record)

    await mesh_edit_sessions._emit_mesh_edit_blackboard(
        sid,
        {
            "can_undo": False,
            "pending": {"edit_id": "e_000000000001", "status": "ready", "summary": "First cut", "preview_url": "/x.stl"},
        },
    )
    gate_first = next(e for e in captured if e.get("type") == "gate")
    assert [a["id"] for a in gate_first["gate"]["actions"]] == ["accept", "discard"]

    captured.clear()
    await mesh_edit_sessions._emit_mesh_edit_blackboard(
        sid,
        {
            "can_undo": True,
            "pending": {"edit_id": "e_000000000002", "status": "ready", "summary": "Second cut", "preview_url": "/y.stl"},
        },
    )
    gate_second = next(e for e in captured if e.get("type") == "gate")
    assert [a["id"] for a in gate_second["gate"]["actions"]] == ["accept", "discard", "undo"]


def test_direct_checkpoint_approve_broadcasts_chat_event_and_activity(
    isolated_studio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #5 [P2]: Direct checkpoint approve broadcasts gate resolution & activity state."""
    client, sid, _ = isolated_studio
    from backend.checkpoints import compute_artifact_signature

    data = server._load_session(sid)
    data["auto_pipeline"]["checkpoints"] = {"mesh_approval": True}
    sig = compute_artifact_signature(data, "mesh_approval")
    chat_stream.append_project_chat_event(
        data,
        {
            "id": f"gate:checkpoint:mesh_approval:{sig}",
            "source": "checkpoint",
            "type": "gate",
            "stage": "mesh_approval",
            "text": "Approve mesh",
            "gate": {
                "gate_id": f"checkpoint:mesh_approval:{sig}",
                "gate_kind": "workflow_checkpoint",
                "status": "pending",
                "blocking": True,
                "title": "Mesh Approval",
                "actions": [{"id": "approve", "label": "Approve"}],
                "meta": {"checkpoint": "mesh_approval"},
            },
        },
    )
    server._save_session(sid, data)

    chat_events_bc: list[tuple[str, Dict[str, Any]]] = []
    activity_bc: list[str] = []

    async def _fake_bc_ev(s: str, ev: Dict[str, Any], _seq: int) -> None:
        chat_events_bc.append((s, ev))

    from backend import chat_routes

    async def _fake_bc_act(s: str) -> None:
        activity_bc.append(s)

    monkeypatch.setattr(chat_stream, "broadcast_project_chat_event", _fake_bc_ev)
    monkeypatch.setattr(chat_routes, "broadcast_session_activity", _fake_bc_act)

    r = client.post(f"/api/sessions/{sid}/checkpoints/mesh_approval/approve", json={"note": "Ship it", "resume": False})
    assert r.status_code == 200
    assert len(chat_events_bc) == 1
    assert chat_events_bc[0][0] == sid
    assert chat_events_bc[0][1]["gate"]["status"] == "resolved"
    assert activity_bc == [sid]
