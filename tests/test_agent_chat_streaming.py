# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backend unit tests for rich Agent Chat streaming, secret-free MCP tracing, and live /reply steering."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import backend.cad_agent as cad_agent_pkg
import backend.cad_agent.routes as cad_routes
import backend.cad_agent.runners as cad_runners
import backend.mcp_mesh_tools as mcp_mesh_tools
import backend.server as server
from backend.cad_agent.store import append_job_chat_event, build_cad_job_ws_payload
from meshkit import tools as meshkit_tools


def _seed_session(scans_dir: Path, sid: str = "scan_chat_01") -> Path:
    sdir = scans_dir / sid
    (sdir / "cad_job").mkdir(parents=True, exist_ok=True)
    (sdir / "renders").mkdir(parents=True, exist_ok=True)
    (sdir / "session.json").write_text(json.dumps({"id": sid, "name": "Bracket"}), encoding="utf-8")
    return sdir


def test_mcp_trace_redacts_secrets_home_paths_and_refuses_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    sdir = _seed_session(scans_dir)
    preview_png = sdir / "renders" / "closeup.png"
    preview_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    monkeypatch.setattr(mcp_mesh_tools, "_mcp_scans_dir", lambda: scans_dir)

    def _fake_tool(**kwargs: Any) -> dict[str, Any]:
        alice_path = "/" + "Users/" + "alice/private/file.txt"
        return {
            "ok": True,
            "verdict": "pass",
            "api_key": "sk-SUPER-SECRET-TOKEN",
            "saved_path": str(preview_png),
            "note": f"checked {alice_path} and {sdir}/renders/closeup.png",
            "_mcp_image_content": {"data": "BASE64_OMITTED"},
        }

    bob_path = "/" + "home/" + "bob/secret/doc.md"
    monkeypatch.setitem(mcp_mesh_tools.TOOL_FUNCTIONS, "mock_trace_probe", _fake_tool)
    out = mcp_mesh_tools.dispatch_tool(
        "mock_trace_probe",
        {
            "session_id": "scan_chat_01",
            "token": "Bearer-DO-NOT-LOG",
            "note": bob_path,
        },
    )
    assert out["ok"] is True

    trace_path = sdir / "cad_job" / "_mcp_trace.jsonl"
    assert trace_path.is_file()
    raw = trace_path.read_text(encoding="utf-8")
    assert "sk-SUPER-SECRET-TOKEN" not in raw
    assert "Bearer-DO-NOT-LOG" not in raw
    assert "BASE64_OMITTED" not in raw
    assert ("/" + "Users/" + "alice/") not in raw
    assert ("/" + "home/" + "bob/") not in raw
    entry = json.loads(raw.splitlines()[-1])
    assert entry["server"] == "OrbitScan MCP"
    assert entry["tool"] == "mock_trace_probe"
    assert entry["ok"] is True
    assert entry["thumbnail_rel"] == "renders/closeup.png"

    # Symlinked _mcp_trace.jsonl must be refused cleanly
    target_outside = tmp_path / "outside.jsonl"
    target_outside.write_text("", encoding="utf-8")
    trace_path.unlink()
    trace_path.symlink_to(target_outside)
    mcp_mesh_tools.dispatch_tool("mock_trace_probe", {"session_id": "scan_chat_01"})
    assert target_outside.read_text(encoding="utf-8") == ""


def test_meshkit_call_tool_writes_server_tagged_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    sdir = _seed_session(scans_dir, "scan_mk_01")
    out_png = sdir / "renders" / "qa_sheet.png"
    out_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    spec = meshkit_tools.ToolSpec(
        name="sc_mock_eval",
        group="cad",
        read_only=False,
        fn=lambda **kw: {"ok": True, "grade": "A", "p95_mm": 0.42, "out_png": str(out_png), "api_key": "secret-123"},
    )
    monkeypatch.setitem(meshkit_tools.TOOLS, "sc_mock_eval", spec)
    carol_path = "/" + "Users/" + "carol/tmp.stl"
    monkeypatch.setitem(
        meshkit_tools.TOOLS,
        "qa_mock_fail",
        meshkit_tools.ToolSpec(
            name="qa_mock_fail",
            group="qa",
            read_only=True,
            fn=lambda **kw: (_ for _ in ()).throw(RuntimeError(f"bad mesh {carol_path}")),
        ),
    )

    meshkit_tools.call_tool("sc_mock_eval", path=str(sdir / "model.stl"), secret="top-secret")
    with pytest.raises(RuntimeError, match="bad mesh"):
        meshkit_tools.call_tool("qa_mock_fail", path=str(sdir / "model.stl"))

    trace_path = sdir / "cad_job" / "_mcp_trace.jsonl"
    raw = trace_path.read_text(encoding="utf-8")
    assert "secret-123" not in raw
    assert "top-secret" not in raw
    assert ("/" + "Users/" + "carol/") not in raw
    lines = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["server"] == "SolidCraft"
    assert lines[0]["thumbnail_rel"] == "renders/qa_sheet.png"
    assert "P95 0.42 mm" in lines[0]["result_summary"]
    assert lines[1]["server"] == "MeshKit"
    assert lines[1]["ok"] is False
    assert "RuntimeError" in lines[1]["result_summary"]


def test_consume_mcp_trace_enriches_matching_cli_event_within_5s(tmp_path: Path) -> None:
    sdir = _seed_session(tmp_path / "scans", "scan_dedupe_01")
    now = time.time()
    job: dict[str, Any] = {
        "id": "cad_01",
        "scan_id": "scan_dedupe_01",
        "chat_events": [
            {
                "id": "cli_tu_1",
                "type": "mcp_call",
                "server": "OrbitScan MCP",
                "tool": "fetch_scan_photo",
                "status": "running",
                "ok": True,
                "ts": now,
            }
        ],
    }
    trace_path = sdir / "cad_job" / "_mcp_trace.jsonl"
    trace_records = [
        {
            "id": "mcp_1",
            "ts": now + 1.5,
            "server": "OrbitScan MCP",
            "tool": "fetch_scan_photo",
            "args_summary": "photo #4",
            "result_summary": "Returned photo #4",
            "ok": True,
            "duration_ms": 145,
            "thumbnail_rel": "frames/frame_004.jpg",
        },
        {
            "id": "mcp_2",
            "ts": now + 2.0,
            "server": "MeshKit",
            "tool": "qa_audit",
            "args_summary": "model.stl",
            "result_summary": "PASS · watertight",
            "ok": True,
            "duration_ms": 310,
            "thumbnail_rel": None,
        },
    ]
    trace_path.write_text("\n".join(json.dumps(r) for r in trace_records) + "\n", encoding="utf-8")

    new_cursor, added = cad_runners._consume_mcp_trace_for_job(job, sdir, 0)
    assert new_cursor == trace_path.stat().st_size
    assert added == 2
    assert len(job["chat_events"]) == 2
    enriched = job["chat_events"][0]
    assert enriched["id"] == "cli_tu_1"
    assert enriched["status"] == "ok"
    assert enriched["args_summary"] == "photo #4"
    assert enriched["thumbnail_url"] == "/api/sessions/scan_dedupe_01/files/frames/frame_004.jpg"
    assert job["chat_events"][1]["tool"] == "qa_audit"
    assert job["chat_events"][1]["server"] == "MeshKit"


def test_ws_payload_includes_chat_event_count_and_strips_home_paths() -> None:
    job: dict[str, Any] = {
        "id": "cad_ws_1",
        "scan_id": "scan_ws_1",
        "status": "running",
        "stage": "rebuild",
    }
    alice_stl = "/" + "Users/" + "alice/orbitscan-studio/scans/x.stl"
    ev = append_job_chat_event(job, {
        "id": "ev_1",
        "type": "assistant",
        "text": f"Loaded {alice_stl}",
    })
    assert ("/" + "Users/" + "alice/") not in ev["text"]
    assert ev["text"].startswith("Loaded ~/")

    # Updating by same ID mutates in place instead of duplicating
    append_job_chat_event(job, {"id": "ev_1", "type": "assistant", "text": "Updated narration"})
    assert len(job["chat_events"]) == 1
    assert job["chat_events"][0]["text"] == "Updated narration"

    payload = build_cad_job_ws_payload(job)
    assert payload["chat_event_count"] == 1
    assert "Updated narration" not in json.dumps(payload)


def test_reply_endpoint_supports_live_thread_reply_resuming_and_queued_steer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    sdir = _seed_session(scans_dir, "scan_reply_01")
    job_dir_t3 = sdir / "cad_job" / "cad_t3"
    job_dir_cli = sdir / "cad_job" / "cad_cli"
    job_dir_idle = sdir / "cad_job" / "cad_idle"
    for d in (job_dir_t3, job_dir_cli, job_dir_idle):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_routes, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_routes, "_find_t3_bin", lambda: "/usr/local/bin/t3")
    sent_cmds: list[list[str]] = []

    def _fake_run_cmd(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        sent_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(cad_routes.process_launcher, "run_cmd", _fake_run_cmd)
    jobs: dict[str, dict[str, Any]] = {
        "cad_t3": {
            "id": "cad_t3",
            "scan_id": "scan_reply_01",
            "status": "running",
            "stage": "rebuild",
            "ai_provider": "t3_code",
            "thread_id": "thr_abc",
            "log": [],
            "chat_events": [],
        },
        "cad_cli": {
            "id": "cad_cli",
            "scan_id": "scan_reply_01",
            "status": "running",
            "stage": "rebuild",
            "ai_provider": "claude_code",
            "log": [],
            "chat_events": [],
        },
        "cad_idle": {
            "id": "cad_idle",
            "scan_id": "scan_reply_01",
            "status": "completed",
            "stage": "export",
            "ai_provider": "claude_code",
            "log": [],
            "chat_events": [],
        },
    }
    monkeypatch.setattr(cad_routes, "_get_or_load_job", lambda jid: jobs.get(jid))
    monkeypatch.setitem(cad_agent_pkg._JOBS, "cad_t3", jobs["cad_t3"])
    monkeypatch.setitem(cad_agent_pkg._JOBS, "cad_cli", jobs["cad_cli"])
    monkeypatch.setitem(cad_agent_pkg._JOBS, "cad_idle", jobs["cad_idle"])

    client = TestClient(server.app, client=("127.0.0.1", 50000))

    # 1) Live T3 thread while running -> live_thread
    r_live = client.post(
        "/api/cad-agent/jobs/cad_t3/reply",
        json={"message": "Keep the top chamfer 1.2 mm", "client_message_id": "cmsg_live_1"},
    )
    assert r_live.status_code == 200, r_live.text
    d_live = r_live.json()
    assert d_live["delivery_mode"] == "live_thread"
    assert d_live["delivery_tag"] == "Sent to live thread (next turn)"
    assert d_live["job"]["chat_events"][-1]["id"] == "cmsg_live_1"
    assert sent_cmds[-1][-2:] == ["thr_abc", "Keep the top chamfer 1.2 mm"]

    # 2) T3 thread while waiting_input -> reply_resuming
    jobs["cad_t3"]["status"] = "waiting_input"
    jobs["cad_t3"]["pending_question"] = "Is bore 10 or 11 mm?"
    r_wait = client.post("/api/cad-agent/jobs/cad_t3/reply", json={"message": "11 mm"})
    assert r_wait.status_code == 200, r_wait.text
    d_wait = r_wait.json()
    assert d_wait["delivery_mode"] == "reply_resuming"
    assert d_wait["delivery_tag"] == "Reply sent · Resuming"
    assert jobs["cad_t3"]["status"] == "running"
    assert jobs["cad_t3"]["pending_question"] is None

    # 3) Active non-T3 job -> queued_between_steps + work/user_messages.md
    r_q = client.post(
        "/api/cad-agent/jobs/cad_cli/reply",
        json={"message": "Check underside rib", "pins": [{"seq": 1, "faceLabel": "Bottom", "stlPoint": [1, 2, 3], "note": "Thicken 0.5 mm"}]},
    )
    assert r_q.status_code == 200, r_q.text
    d_q = r_q.json()
    assert d_q["delivery_mode"] == "queued_between_steps"
    assert d_q["delivery_tag"] == "Queued for agent (checked between steps)"
    um_file = job_dir_cli / "work" / "user_messages.md"
    assert um_file.is_file()
    um_txt = um_file.read_text(encoding="utf-8")
    assert "Check underside rib" in um_txt
    assert "Thicken 0.5 mm" in um_txt
    drained = cad_runners._drain_pending_user_messages(jobs["cad_cli"])
    assert "Check underside rib" in drained

    # 4) Inactive non-T3 job -> HTTP 400 pointing to /request-changes
    r_idle = client.post("/api/cad-agent/jobs/cad_idle/reply", json={"message": "Change height"})
    assert r_idle.status_code == 400
    assert "/request-changes" in r_idle.json()["detail"]
