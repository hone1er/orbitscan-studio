# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for live pipeline WebSocket broadcasts, start notifications, and sub-stage progress."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend import extensions, notifier, pipelines


def test_execute_pipeline_broadcasts_live_progress_and_notifies_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    sdir = scans_dir / "scan_live_01"
    sdir.mkdir(parents=True)
    (sdir / "session.json").write_text('{"name": "Live Part"}', encoding="utf-8")

    monkeypatch.setattr(pipelines, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(pipelines, "POLL_INTERVAL_S", 0.01)
    pipelines._RUNS.clear()

    broadcasts: List[Dict[str, Any]] = []
    notifications: List[Dict[str, Any]] = []

    async def _fake_broadcast(session_id: str, payload: Dict[str, Any]) -> None:
        broadcasts.append({"session_id": session_id, **payload})

    async def _fake_notify(event_type: str, slug: str, title: str, body: str, **kwargs: Any) -> Dict[str, Any]:
        notifications.append({"event_type": event_type, "slug": slug, "title": title, "body": body, **kwargs})
        return {"delivered": True}

    monkeypatch.setattr(pipelines, "_WS_BROADCASTER", _fake_broadcast)
    monkeypatch.setattr(notifier, "notify_event", _fake_notify)

    async def _fake_dispatch(ext_id: str, _payload: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": True,
            "extension_id": ext_id,
            "job_id": "prep_live_1",
            "status": "queued",
            "message": "Queued print prep",
            "result": {"status": "queued", "job_id": "prep_live_1"},
        }

    poll_seq = [
        {"status": "running", "stage": "Evaluating orientations", "message": "Scoring faces..."},
        {"status": "running", "stage": "Consulting AI advisor", "message": "Asking advisor..."},
        {
            "status": "completed",
            "stage": "Simulation PASS",
            "message": "Ready to print",
            "outputs": {"readiness_verdict": "PASS"},
            "artifacts": [],
        },
    ]

    async def _fake_detail(_ext_id: str, _job_id: str) -> Dict[str, Any]:
        return poll_seq.pop(0) if poll_seq else {"status": "completed", "outputs": {}, "artifacts": []}

    monkeypatch.setattr(extensions, "dispatch_extension_run", _fake_dispatch)
    monkeypatch.setattr(extensions, "fetch_extension_job_detail", _fake_detail)

    async def _run() -> Dict[str, Any]:
        await pipelines.save_pipeline(
            {
                "id": "pipe_live_vis",
                "name": "Print Prep -> Bambu",
                "trigger": {"type": "on_cad_complete"},
                "steps": [
                    {
                        "step_id": "print_prep",
                        "extension_id": "print-prep",
                        "trigger_on": "pipeline_start",
                        "timeout_s": 10.0,
                    }
                ],
            }
        )
        triggered = await pipelines.trigger_pipelines_for_event("on_cad_complete", "scan_live_01", wait=True)
        return triggered[0]

    run = asyncio.run(_run())
    assert run["status"] == "completed"

    # Start notification fired with trigger context
    started_notifs = [n for n in notifications if n["event_type"] == "queue_started"]
    assert len(started_notifs) == 1
    assert "Live Part" in started_notifs[0]["title"]
    assert "after CAD completed" in started_notifs[0]["body"]
    assert "print-prep" in started_notifs[0]["body"]

    # WebSocket received started, step_started, live step_progress stages, step_completed, completed, and pipelines_triggered
    ev_names = [b.get("event") for b in broadcasts if b.get("type") == "pipeline_run_updated"]
    assert "started" in ev_names
    assert "step_started" in ev_names
    assert "step_progress" in ev_names
    assert "step_completed" in ev_names
    assert "completed" in ev_names

    stages_seen = [
        ((b.get("run") or {}).get("step_results") or [{}])[0].get("stage")
        for b in broadcasts
        if b.get("type") == "pipeline_run_updated" and b.get("event") == "step_progress"
    ]
    assert "Evaluating orientations" in stages_seen
    assert "Consulting AI advisor" in stages_seen

    trig_msgs = [b for b in broadcasts if b.get("type") == "pipelines_triggered"]
    assert len(trig_msgs) == 1
    assert trig_msgs[0]["trigger_event"] == "on_cad_complete"
    assert trig_msgs[0]["session_id"] == "scan_live_01"
