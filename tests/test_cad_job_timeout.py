# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for CAD agent job timeout defaults, overrides, and active-progress auto-extension."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict

import pytest

from backend.cad_agent import runners as cad_runners


def test_resolve_cad_job_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", raising=False)
    monkeypatch.delenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", raising=False)
    assert cad_runners._resolve_cad_job_timeouts() == (7200, 14400)

    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "3600")
    monkeypatch.delenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", raising=False)
    assert cad_runners._resolve_cad_job_timeouts() == (3600, 3600)

    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "3600")
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", "9000")
    assert cad_runners._resolve_cad_job_timeouts() == (3600, 9000)

    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "not-a-number")
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", "bad-val")
    assert cad_runners._resolve_cad_job_timeouts() == (7200, 14400)

    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "30")
    monkeypatch.delenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", raising=False)
    assert cad_runners._resolve_cad_job_timeouts() == (120, 120)

    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "1800")
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", "600")
    assert cad_runners._resolve_cad_job_timeouts() == (1800, 1800)


def _setup_fake_t3_clock(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[float, int], Dict[str, Any]],
) -> Dict[str, float]:
    clock = {"now": 0.0}
    polls = {"count": 0}

    monkeypatch.setattr(cad_runners.time, "monotonic", lambda: clock["now"])

    async def _fake_sleep(delay: float) -> None:
        clock["now"] += float(delay)

    monkeypatch.setattr(cad_runners.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(cad_runners, "CAD_JOB_PROGRESS_EXTENSION_STEP_S", 60)

    def _fake_run_cmd(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[1:3] == ["thread", "show"]
        polls["count"] += 1
        payload = handler(clock["now"], polls["count"])
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(cad_runners.process_launcher, "run_cmd", _fake_run_cmd)
    return clock


def _make_job(job_id: str = "cad_test_timeout") -> Dict[str, Any]:
    return {
        "id": job_id,
        "status": "running",
        "ai_provider": "t3_code",
        "model": "anthropic:claude-opus",
        "log": [],
        "started_epoch": time.time(),
        "agent_step_count": 0,
    }


def test_poll_t3_thread_live_extends_on_active_progress_and_completes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "120")
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", "300")

    job_dir = tmp_path / "cad_job" / "cad_active"
    job_dir.mkdir(parents=True, exist_ok=True)
    job = _make_job("cad_active")

    def _handler(now: float, poll_idx: int) -> Dict[str, Any]:
        if now >= 180.0:
            return {
                "thread": {
                    "threadId": "thr-active",
                    "status": "completed",
                    "itemCount": poll_idx,
                },
                "messages": [{"role": "assistant", "text": "Finished CAD rebuild."}],
            }
        return {
            "thread": {
                "threadId": "thr-active",
                "status": "running",
                "activeRunId": "run-1",
                "itemCount": poll_idx,
            },
            "messages": [],
        }

    clock = _setup_fake_t3_clock(monkeypatch, _handler)
    reply = asyncio.run(
        cad_runners._poll_t3_thread_live(
            job=job,
            job_dir=job_dir,
            t3_bin="t3",
            t3_env={},
            thread_id="thr-active",
        )
    )
    assert reply == "Finished CAD rebuild."
    assert clock["now"] == 180.0
    assert any("extending timeout window to 180s" in line for line in job["log"])


def test_poll_t3_thread_live_stalled_thread_times_out_at_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "120")
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", "300")

    job_dir = tmp_path / "cad_job" / "cad_stalled"
    job_dir.mkdir(parents=True, exist_ok=True)
    job = _make_job("cad_stalled")

    def _handler(_now: float, _poll_idx: int) -> Dict[str, Any]:
        return {
            "thread": {
                "threadId": "thr-stalled",
                "status": "running",
                "activeRunId": "run-stuck",
                "itemCount": 0,
            },
            "messages": [],
        }

    clock = _setup_fake_t3_clock(monkeypatch, _handler)
    with pytest.raises(RuntimeError, match=r"timed out after 120s\."):
        asyncio.run(
            cad_runners._poll_t3_thread_live(
                job=job,
                job_dir=job_dir,
                t3_bin="t3",
                t3_env={},
                thread_id="thr-stalled",
            )
        )
    assert clock["now"] == 120.0
    assert not any("extending timeout window" in line for line in job["log"])


def test_poll_t3_thread_live_stops_at_hard_max_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_TIMEOUT_S", "120")
    monkeypatch.setenv("ORBITSCAN_CAD_JOB_MAX_TIMEOUT_S", "240")

    job_dir = tmp_path / "cad_job" / "cad_runaway"
    job_dir.mkdir(parents=True, exist_ok=True)
    job = _make_job("cad_runaway")

    def _handler(_now: float, poll_idx: int) -> Dict[str, Any]:
        return {
            "thread": {
                "threadId": "thr-runaway",
                "status": "running",
                "activeRunId": "run-long",
                "itemCount": poll_idx,
            },
            "messages": [],
        }

    clock = _setup_fake_t3_clock(monkeypatch, _handler)
    with pytest.raises(RuntimeError, match=r"timed out after 240s\."):
        asyncio.run(
            cad_runners._poll_t3_thread_live(
                job=job,
                job_dir=job_dir,
                t3_bin="t3",
                t3_env={},
                thread_id="thr-runaway",
            )
        )
    assert clock["now"] == 240.0
    assert any("extending timeout window to 180s" in line for line in job["log"])
    assert any("extending timeout window to 240s" in line for line in job["log"])
