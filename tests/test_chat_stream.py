# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for `backend.chat_stream` — canonical Project Blackboard event store."""

from __future__ import annotations

from pathlib import Path

from backend import chat_stream
from backend.cad_agent import store as cad_store


def test_append_project_chat_event_idempotent_upsert_and_monotonic_seq() -> None:
    session: dict = {"id": "sess_1"}

    ev1 = chat_stream.append_project_chat_event(
        session,
        {
            "id": "call_1",
            "source": "prescan",
            "type": "mcp_call",
            "tool": "probe_prescan_view",
            "status": "running",
            "ok": None,
            "args_summary": "1.00x",
        },
    )
    assert ev1["seq"] == 1
    assert session["project_chat_seq"] == 1
    assert len(session["project_chat_events"]) == 1

    # Exact duplicate upsert is a true no-op (no duplicate entry, no seq churn)
    ev1_dup = chat_stream.append_project_chat_event(
        session,
        {
            "id": "call_1",
            "source": "prescan",
            "type": "mcp_call",
            "tool": "probe_prescan_view",
            "status": "running",
            "ok": None,
            "args_summary": "1.00x",
        },
    )
    assert ev1_dup["seq"] == 1
    assert session["project_chat_seq"] == 1
    assert len(session["project_chat_events"]) == 1

    # Updating the same event id mutates in-place AND bumps seq so after_seq replay observes it
    ev1_done = chat_stream.append_project_chat_event(
        session,
        {
            "id": "call_1",
            "status": "ok",
            "ok": True,
            "result_summary": "fill 64%",
            "duration_ms": 420,
            "thumbnail_url": "/api/sessions/sess_1/files/prescan_probes/probe_01.jpg",
        },
    )
    assert len(session["project_chat_events"]) == 1
    assert ev1_done["seq"] == 2
    assert ev1_done["status"] == "ok"
    assert ev1_done["ok"] is True
    assert ev1_done["tool"] == "probe_prescan_view"
    assert ev1_done["thumbnail_url"] == "/api/sessions/sess_1/files/prescan_probes/probe_01.jpg"

    # Incremental replay from after_seq=1 sees the updated event
    replayed, latest = chat_stream.get_events_after(session, after_seq=1)
    assert latest == 2
    assert [e["id"] for e in replayed] == ["call_1"]
    assert replayed[0]["status"] == "ok"


def test_home_path_redaction_secret_stripping_and_thumbnail_allowlist() -> None:
    session: dict = {"id": "sess_sec"}
    mac_home = "/" + "Users" + "/alice/"
    lin_home = "/" + "home" + "/bob/"
    ev = chat_stream.append_project_chat_event(
        session,
        {
            "id": "sec_1",
            "source": "cad",
            "type": "mcp_call",
            "tool": "build_cad",
            "text": f"Loaded {mac_home}secret_project/part.stl and {lin_home}work/a.sc with sk-1234567890abcdef12345",
            "args_summary": "C:\\Users\\carol\\file.stl Bearer supersecrettoken12345",
            "args_detail": {
                "api_key": "sk-topsecret",
                "Authorization": "Bearer abcdefghijklmnop",
                "nested": {
                    "password": "hunter2",
                    "cookie": "sid=123",
                    "input_tokens": 512,
                    "output_tokens": 128,
                    "path": f"{mac_home}scans/a.stl",
                },
            },
            "thumbnail_url": "https://evil.example/a.png",
        },
    )
    assert mac_home not in ev["text"]
    assert lin_home not in ev["text"]
    assert "~/secret_project/part.stl" in ev["text"]
    assert "~/work/a.sc" in ev["text"]
    assert "sk-1234567890abcdef12345" not in ev["text"]
    assert "C:\\Users\\carol\\" not in ev["args_summary"]
    assert "supersecrettoken12345" not in ev["args_summary"]
    assert "api_key" not in ev["args_detail"]
    assert "Authorization" not in ev["args_detail"]
    assert "password" not in ev["args_detail"]["nested"]
    assert "cookie" not in ev["args_detail"]["nested"]
    # Benign token count keys preserved
    assert ev["args_detail"]["nested"]["input_tokens"] == 512
    assert ev["args_detail"]["nested"]["output_tokens"] == 128
    assert ev["args_detail"]["nested"]["path"] == "~/scans/a.stl"
    # External thumbnail URL stripped
    assert ev["thumbnail_url"] is None

    # Disallowed paths rejected; allowlisted path accepted
    assert chat_stream.sanitize_thumbnail_url("/api/sessions/sess_sec/files/../etc/passwd.png") is None
    assert chat_stream.sanitize_thumbnail_url("/api/sessions/sess_sec/files/cad_job/secret.json") is None
    assert chat_stream.sanitize_thumbnail_url("/api/sessions/sess_sec/files/unknown_root/a.png") is None
    assert (
        chat_stream.sanitize_thumbnail_url("/api/sessions/sess_sec/files/cad_job/active_closeups/shot_1.jpg")
        == "/api/sessions/sess_sec/files/cad_job/active_closeups/shot_1.jpg"
    )


def test_ring_buffer_cap_preserves_monotonic_seq() -> None:
    session: dict = {"id": "sess_ring"}
    for idx in range(1, 12):
        chat_stream.append_project_chat_event(
            session,
            {"id": f"e_{idx}", "source": "system", "type": "milestone", "text": f"Step {idx}"},
            max_events=5,
        )
    assert len(session["project_chat_events"]) == 5
    assert session["project_chat_seq"] == 11
    assert [e["id"] for e in session["project_chat_events"]] == ["e_7", "e_8", "e_9", "e_10", "e_11"]
    assert [e["seq"] for e in session["project_chat_events"]] == [7, 8, 9, 10, 11]

    ev_after, latest = chat_stream.get_events_after(session, after_seq=9, limit=10)
    assert latest == 11
    assert [e["id"] for e in ev_after] == ["e_10", "e_11"]


def test_resolve_project_gate_idempotent() -> None:
    session: dict = {"id": "sess_gate"}
    chat_stream.append_project_chat_event(
        session,
        {
            "id": "gate:g1",
            "source": "checkpoint",
            "type": "gate",
            "text": "Approve mesh",
            "gate": {
                "gate_id": "g1",
                "gate_kind": "workflow_checkpoint",
                "status": "pending",
                "blocking": True,
                "title": "Mesh Approval",
                "detail": "Inspect 3D mesh before CAD",
                "inspect_target": {"stage": 1, "layer": "raw"},
                "actions": [{"id": "approve", "label": "Approve", "cls": "emerald"}],
            },
        },
    )
    assert len(chat_stream.get_pending_gates(session)) == 1

    ev_res, already1 = chat_stream.resolve_project_gate(
        session,
        "g1",
        action_id="approve",
        resolved_label="Approved",
    )
    assert already1 is False
    assert ev_res is not None
    assert ev_res["seq"] == 2
    assert ev_res["gate"]["status"] == "resolved"
    assert ev_res["gate"]["blocking"] is False
    assert ev_res["gate"]["resolved_action"] == "approve"
    assert ev_res["gate"]["resolved_label"] == "Approved"
    assert ev_res["gate"]["resolved_at"]
    assert chat_stream.get_pending_gates(session) == []

    # Second resolution is idempotent and does not bump seq
    ev_res2, already2 = chat_stream.resolve_project_gate(
        session,
        "g1",
        action_id="approve",
        resolved_label="Approved again",
    )
    assert already2 is True
    assert ev_res2 is not None
    assert ev_res2["seq"] == 2
    assert session["project_chat_seq"] == 2


def test_activity_state_excludes_paused_handoff_and_waiting_for_agent_from_cad_revision() -> None:
    base_session = {"id": "sess_act", "metrology": {"dimensions_mm": {"x": 20, "y": 20, "z": 10}}}

    for blocked_status in ("paused", "handoff_ready", "waiting_for_agent", "running", "queued", "waiting_input"):
        act = chat_stream.build_project_activity_state(
            base_session,
            cad_job={"id": "job_1", "status": blocked_status, "stage": "generating_cad"},
        )
        kinds = [t["kind"] for t in act["active_targets"]]
        assert "cad_revision" not in kinds, f"status={blocked_status} must NOT expose cad_revision"

    # waiting_for_agent=True flag must ALSO exclude cad_revision even if status says completed
    act_flag = chat_stream.build_project_activity_state(
        base_session,
        cad_job={"id": "job_2", "status": "completed", "waiting_for_agent": True},
    )
    assert "cad_revision" not in [t["kind"] for t in act_flag["active_targets"]]

    # Completed normal CAD job DOES expose cad_revision
    act_done = chat_stream.build_project_activity_state(
        base_session,
        cad_job={"id": "job_3", "status": "completed", "waiting_for_agent": False},
    )
    kinds_done = [t["kind"] for t in act_done["active_targets"]]
    assert "cad_revision" in kinds_done
    assert "mesh_edit" in kinds_done
    assert "cad_brief" in kinds_done

    # Active prescan + pipeline_gate + extension_reply + waiting CAD reply
    act_all = chat_stream.build_project_activity_state(
        {
            "id": "sess_act",
            "prescan_setup": {"status": "probing", "run_id": "ps_1", "agent_thread_id": "thr_1"},
        },
        cad_job={"id": "job_w", "status": "waiting_input", "thread_id": "thr_cad"},
        pipeline_runs=[{"id": "pr_1", "status": "waiting_input", "pipeline_name": "DFM"}],
        extension_jobs=[{"extension_id": "dfm-inspector", "job_id": "ej_1", "status": "waiting_input"}],
    )
    kinds_all = [t["kind"] for t in act_all["active_targets"]]
    assert "cad_reply" in kinds_all
    assert "pipeline_gate" in kinds_all
    assert "extension_reply" in kinds_all
    assert "prescan_live_steer" in kinds_all
    assert "cad_brief" in kinds_all


def test_cad_store_mirrors_sources_and_reviewer_stays_isolated() -> None:
    session_store: dict = {"sess_iso": {"id": "sess_iso"}}
    prev_io = chat_stream.get_session_io()
    try:
        chat_stream.bind_session_io(
            load_session=lambda sid: session_store[sid],
            save_session=lambda sid, d: session_store.__setitem__(sid, d),
        )
        job = {"id": "job_iso", "scan_id": "sess_iso", "stage": "generating_cad", "chat_events": []}
        cad_store.append_job_chat_event(job, {"id": "c1", "type": "assistant", "sender": "CAD Agent", "text": "Building"})
        cad_store.append_job_chat_event(
            job,
            {
                "id": "r1",
                "type": "assistant",
                "sender": "Independent Reviewer",
                "stage": "independent_review",
                "text": "Review pass",
            },
        )
        events = session_store["sess_iso"]["project_chat_events"]
        by_id = {e["id"]: e for e in events}
        assert by_id["c1"]["source"] == "cad"
        assert by_id["r1"]["source"] == "review"
        # Backward compat: job["chat_events"] intact
        assert [e["id"] for e in job["chat_events"]] == ["c1", "r1"]
    finally:
        if prev_io.get("load_session") and prev_io.get("save_session"):
            chat_stream.bind_session_io(
                load_session=prev_io["load_session"],
                save_session=prev_io["save_session"],
                session_lock=prev_io.get("session_lock"),
            )

    # Strict independent reviewer context isolation check: vlm_judge never reads project_chat_events or chat_events
    vlm_judge_src = Path(__file__).resolve().parent.parent / "backend" / "cad_agent" / "vlm_judge.py"
    text = vlm_judge_src.read_text(encoding="utf-8")
    assert "project_chat_events" not in text
    assert "chat_events" not in text
