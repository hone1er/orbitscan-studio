# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for CAD Agent usage-limit detection, clean mid-job pause, and seamless /resume continuation."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

import backend.cad_agent as cad_agent
import backend.server as server_mod


# ---------------------------------------------------------------------------
# Autouse isolation & shared helpers
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _isolate_cad_agent_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate SCANS_DIR, in-memory job state, caches, and API token per test."""
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server_mod, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "_JOBS", {})
    monkeypatch.setattr(cad_agent, "_JOB_TASKS", {})
    monkeypatch.setattr(cad_agent, "_MODEL_CATALOG_CACHE", {})
    monkeypatch.setattr(cad_agent, "_PUBLIC_CATALOG_CACHE", {})
    monkeypatch.setattr(cad_agent, "_ACTIVE_JOB_TASK", None)
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)
    return scans_dir


def _write_tiny_png(path: Path, size: tuple[int, int] = (16, 16)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (30, 60, 100)).save(path, format="PNG")
    return path


def _make_scan_session(scans_dir: Path, scan_id: str = "scan_ul_01") -> Path:
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((40.0, 30.0, 12.0)).export(out_dir / "calibrated_part_mm.stl")
    (out_dir / "agent_handoff.md").write_text("# Scan handoff\nBox 40x30x12 mm.\n", encoding="utf-8")
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": scan_id,
                "name": "Test Enclosure",
                "metrology": {"calibrated": True, "calibration_method": "handheld_known_dimension"},
                "frames": [],
            }
        ),
        encoding="utf-8",
    )
    return sdir


def _stub_fast_mesh_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    compare_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> None:
    monkeypatch.setattr(
        cad_agent,
        "inspect_scan_mesh",
        lambda _p: {
            "extents_mm": {"x": 40.0, "y": 30.0, "z": 12.0},
            "watertight": True,
            "scale_sanity": "ok",
        },
    )
    monkeypatch.setattr(cad_agent, "slice_cross_sections", lambda _p, **k: {"slices": []})
    monkeypatch.setattr(
        cad_agent,
        "detect_primitive_features",
        lambda _p: {"circular_features": [], "wall_thickness_mm": {"median_mm": 2.4, "p10_mm": 2.0}},
    )
    monkeypatch.setattr(
        cad_agent,
        "qa_printability",
        lambda _p: {
            "printable": True,
            "watertight": True,
            "overhang_gt45_pct": 0.0,
            "recommended_orientation": "as-is",
            "extents_mm": {"x": 40.0, "y": 30.0, "z": 12.0},
        },
    )

    def _default_compare(_scan_stl: str, _cad_stl: str, **_: Any) -> Dict[str, Any]:
        return {
            "grade": "PASS",
            "median_mm": 0.12,
            "p95_mm": 0.25,
            "max_mm": 0.4,
            "within_050mm_pct": 98.5,
        }

    monkeypatch.setattr(cad_agent, "compare_cad_to_scan", compare_fn or _default_compare)

    def _fake_render_cmp(_scan: str, _cad: Optional[str] = None, out_png: str = "", **_: Any) -> Dict[str, Any]:
        if out_png:
            _write_tiny_png(Path(out_png))
        return {"width": 16, "height": 16, "views": []}

    monkeypatch.setattr(cad_agent, "render_comparison_views", _fake_render_cmp)
    monkeypatch.setattr(cad_agent, "render_reference_views", lambda _m, out_p: _write_tiny_png(Path(out_p)))
    monkeypatch.setattr(cad_agent, "render_sections", lambda _m, out_p: _write_tiny_png(Path(out_p)))
    monkeypatch.setattr(cad_agent, "render_scan_vs_cad", lambda _s, _c, out_p: _write_tiny_png(Path(out_p)))
    monkeypatch.setattr(cad_agent, "describe_geometry", lambda _m, _c=None: "Box 40x30x12 mm")
    monkeypatch.setattr(cad_agent, "describe_mismatch", lambda _s, _c, chk: f"Mismatch P95={chk['p95_mm']:.2f} mm")
    monkeypatch.setattr(cad_agent, "_verify_openscad_source_matches_stl", lambda *a, **k: (True, ""))


def _write_fake_python_script(path: Path, body: str) -> Path:
    """Create an executable script launched by `sys.executable`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    os.chmod(path, path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_fake_httpx_client_cls(
    responder: Callable[[str, Dict[str, Any]], httpx.Response],
    captured_requests: Optional[List[Dict[str, Any]]] = None,
) -> type:
    """Build a minimal fake `httpx.AsyncClient` returning deterministic `httpx.Response` objects."""

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            if captured_requests is not None:
                captured_requests.append({"url": url, **kwargs})
            return responder(url, kwargs)

    return _FakeAsyncClient


def _seed_paused_job(
    scans_dir: Path,
    *,
    job_id: str = "paused_job_01",
    scan_id: str = "scan_ul_01",
    ai_provider: str = "claude_code",
    model: str = "opus",
    cad_adapter: str = "openscad",
    thread_id: Optional[str] = None,
    with_stl: bool = False,
) -> tuple[Path, Dict[str, Any]]:
    sdir = scans_dir / scan_id
    job_dir = sdir / "cad_job" / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "spec.json").write_text(
        json.dumps({"part_name": "Test Enclosure", "dimensions_mm": [40, 30, 12]}),
        encoding="utf-8",
    )
    (job_dir / "model.scad").write_text("// checkpoint\ncube([40, 30, 12]);\n", encoding="utf-8")
    if with_stl:
        trimesh.creation.box((38.0, 29.0, 11.0)).export(job_dir / "rebuilt_cad_mm.stl")

    ws_files = ["model.scad", "spec.json"] + (["rebuilt_cad_mm.stl"] if with_stl else [])
    job: Dict[str, Any] = {
        "job_id": job_id,
        "scan_id": scan_id,
        "part_name": "Test Enclosure",
        "material": "PETG",
        "notes": "Keep mounting holes.",
        "real_measurement_mm": "40.0",
        "scale_confirmed": True,
        "require_review": False,
        "ai_provider": ai_provider,
        "model": model,
        "cad_adapter": cad_adapter,
        "status": "paused",
        "stage": "usage_limit",
        "pause_reason": "usage_limit",
        "can_resume": True,
        "waiting_for_agent": False,
        "process_alive": False,
        "resume_count": 0,
        "model_history": [],
        "progress": 0.52,
        "error": "You've hit your limit · resets 2pm",
        "usage_limit": {
            "provider": ai_provider,
            "model": model,
            "message": "You've hit your limit · resets 2pm",
            "retry_after_seconds": None,
            "reset_hint": "resets 2pm",
            "detected_at": "2026-12-22T11:00:00",
            "previous_stage": "executing_cad",
            "workspace_files": ws_files,
        },
        "artifacts": [],
        "log": ["PAUSED (USAGE LIMIT): You've hit your limit · resets 2pm"],
        "started_epoch": time.time() - 30.0,
        "elapsed_seconds": 30,
        "workspace_file_count": len(ws_files),
    }
    if thread_id is not None:
        job["thread_id"] = thread_id
    cad_agent._JOBS[job_id] = job
    cad_agent._save_job_state(job_dir, job)
    return job_dir, job


def _wait_for_job_terminal(job_id: str, timeout_s: float = 10.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while cad_agent._JOBS[job_id]["status"] in ("running", "queued") and time.monotonic() < deadline:
        time.sleep(0.02)
    job = cad_agent._JOBS[job_id]
    assert job["status"] not in ("running", "queued"), f"Job did not settle: {job.get('log')}"
    return job


# ---------------------------------------------------------------------------
# 1. Classifier & detection tests
# ---------------------------------------------------------------------------
def test_detect_usage_limit_status_codes_and_retry_after() -> None:
    res_429 = cad_agent._detect_usage_limit(
        "Rate limit exceeded — try again in 45s",
        status_code=429,
        retry_after="45",
    )
    assert res_429 is not None
    assert res_429["retry_after_seconds"] == 45

    res_402 = cad_agent._detect_usage_limit(
        "Your credit balance is too low",
        status_code=402,
    )
    assert res_402 is not None
    assert "credit balance" in res_402["message"].lower()

    res_529 = cad_agent._detect_usage_limit(
        "overloaded_error: API temporarily busy",
        status_code=529,
    )
    assert res_529 is not None
    assert "overloaded" in res_529["message"].lower()

    real_5hr = (
        "Claude Code (opus) exited with code 1: [Tool] Bash "
        "You've hit your 5-hour limit · resets 1:50pm (America/Los_Angeles) "
        "You've hit your 5-hour limit · resets 1:50pm (America/Los_Angeles)"
    )
    res_5hr = cad_agent._detect_usage_limit(real_5hr)
    assert res_5hr is not None
    assert res_5hr["reset_hint"] == "resets 1:50pm (America/Los_Angeles)"

    res_400_quota = cad_agent._detect_usage_limit(
        "insufficient_quota: please check your plan",
        status_code=400,
    )
    assert res_400_quota is not None

    res_403_billing = cad_agent._detect_usage_limit(
        "Account reached billing hard limit",
        status_code=403,
    )
    assert res_403_billing is not None

    assert cad_agent._detect_usage_limit("invalid JSON body", status_code=400) is None
    assert cad_agent._detect_usage_limit("Access denied: invalid JSON", status_code=403) is None


@pytest.mark.parametrize(
    "text",
    [
        "syntax error near token ';'",
        "part exceeds build plate limit of 256mm",
        "stop_reason=max_tokens",
        "mesh is non-manifold with 12 boundary edges",
        "subprocess timeout after 90s",
    ],
)
def test_detect_usage_limit_negative_cases(text: str) -> None:
    assert cad_agent._detect_usage_limit(text) is None
    assert cad_agent._detect_usage_limit(text, status_code=400) is None


def test_call_ai_provider_429_raises_usage_limit_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gemini_key = "dummy-gemini-key-01"
    openai_key = "dummy-openai-key-02"

    def _responder(url: str, _kwargs: Dict[str, Any]) -> httpx.Response:
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(
                429,
                headers={"Retry-After": "30"},
                json={
                    "error": {
                        "status": "RESOURCE_EXHAUSTED",
                        "message": f"Quota exceeded. Debug header Bearer {gemini_key}",
                    }
                },
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            429,
            headers={"Retry-After": "12"},
            json={
                "error": {
                    "code": "insufficient_quota",
                    "type": "insufficient_quota",
                    "message": f"You exceeded your current quota. Auth Bearer {openai_key}",
                }
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "AsyncClient", _make_fake_httpx_client_cls(_responder))

    with pytest.raises(cad_agent._UsageLimitError) as gem_exc:
        asyncio.run(
            cad_agent._call_ai_provider_for_cad_script(
                provider_id="google_gemini",
                model="gemini-4-neon",
                base_url="https://generativelanguage.googleapis.com/v1beta",
                api_key=gemini_key,
                system_prompt="sys",
                user_prompt="user",
            )
        )
    assert gem_exc.value.provider == "google_gemini"
    assert gem_exc.value.retry_after_seconds == 30
    assert gemini_key not in str(gem_exc.value)
    assert "x-goog-api-key" not in str(gem_exc.value).lower()

    with pytest.raises(cad_agent._UsageLimitError) as oai_exc:
        asyncio.run(
            cad_agent._call_ai_provider_for_cad_script(
                provider_id="openai",
                model="gpt-4o",
                base_url="https://api.openai.com/v1",
                api_key=openai_key,
                system_prompt="sys",
                user_prompt="user",
            )
        )
    assert oai_exc.value.provider == "openai"
    assert oai_exc.value.retry_after_seconds == 12
    assert openai_key not in str(oai_exc.value)
    assert "authorization" not in str(oai_exc.value).lower()


def test_stream_cli_subprocess_claude_stream_json_exit_0_usage_limit(tmp_path: Path) -> None:
    job_dir = tmp_path / "cli_job"
    job_dir.mkdir(parents=True, exist_ok=True)
    fake_cli = _write_fake_python_script(
        tmp_path / "fake_claude.py",
        """
import json, sys
print(json.dumps({"type": "system", "subtype": "init", "model": "opus"}), flush=True)
print(json.dumps({"type": "result", "is_error": True, "result": "You've hit your limit · resets 2pm"}), flush=True)
sys.exit(0)
""",
    )
    job: Dict[str, Any] = {
        "ai_provider": "claude_code",
        "model": "opus",
        "log": [],
        "started_epoch": time.time(),
    }
    with pytest.raises(cad_agent._UsageLimitError) as exc_info:
        asyncio.run(
            cad_agent._stream_cli_subprocess(
                cmd=[str(fake_cli)],
                run_env=dict(os.environ),
                job=job,
                job_dir=job_dir,
                provider_label="Claude Code",
                is_claude_stream_json=True,
            )
        )
    assert exc_info.value.provider == "claude_code"
    assert exc_info.value.model == "opus"
    assert exc_info.value.reset_hint == "resets 2pm"
    assert job["process_alive"] is False


def test_poll_t3_thread_live_failed_rate_limit_raises_fast(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_dir = tmp_path / "t3_job"
    job_dir.mkdir(parents=True, exist_ok=True)

    async def _instant_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(cad_agent.asyncio, "sleep", _instant_sleep)

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[1:3] == ["thread", "show"]
        payload = {
            "thread": {
                "threadId": "thr-123",
                "status": "failed",
                "error": "Claude API rate limit reached",
            },
            "messages": [],
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(cad_agent.subprocess, "run", _fake_run)

    job: Dict[str, Any] = {
        "ai_provider": "t3_code",
        "model": "anthropic:claude-opus",
        "log": [],
        "started_epoch": time.time(),
    }
    with pytest.raises(cad_agent._UsageLimitError) as exc_info:
        asyncio.run(
            cad_agent._poll_t3_thread_live(
                job=job,
                job_dir=job_dir,
                t3_bin="t3",
                t3_env={},
                thread_id="thr-123",
            )
        )
    assert exc_info.value.provider == "t3_code"
    assert "rate limit" in exc_info.value.message.lower()


# ---------------------------------------------------------------------------
# 2. End-to-end pause tests
# ---------------------------------------------------------------------------
def test_claude_cli_mid_job_usage_limit_pauses_and_preserves_workspace(
    _isolate_cad_agent_state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = _isolate_cad_agent_state
    _make_scan_session(scans_dir, "scan_cli_pause")
    _stub_fast_mesh_tools(monkeypatch)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")

    job_dir_pat = f"({re.escape(str(scans_dir))}/[^/'\"\\s]+/cad_job/[^/'\"\\s]+)"
    fake_claude = _write_fake_python_script(
        tmp_path / "fake_claude_pause.py",
        f"""
import json, re, sys
from pathlib import Path

prompt = sys.argv[-1]
m = re.search({job_dir_pat!r}, prompt)
assert m, f"job_dir not found in prompt: {{prompt[:200]}}"
job_dir = Path(m.group(1))
job_dir.mkdir(parents=True, exist_ok=True)
(job_dir / "spec.json").write_text(json.dumps({{"part_name": "Clip"}}), encoding="utf-8")
(job_dir / "model.scad").write_text("cube([40, 30, 12]);\\n", encoding="utf-8")
print(json.dumps({{"type": "system", "subtype": "init", "model": "opus"}}), flush=True)
print(json.dumps({{"type": "result", "is_error": True, "result": "You've hit your limit · resets 2pm"}}), flush=True)
sys.exit(0)
""",
    )
    monkeypatch.setattr(cad_agent, "_find_claude_bin", lambda: str(fake_claude))

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_cli_pause",
                "ai_provider": "claude_code",
                "model": "opus",
                "cad_adapter": "openscad",
                "require_review": False,
            },
        )
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]
        job = _wait_for_job_terminal(job_id)

    job_dir = scans_dir / "scan_cli_pause" / "cad_job" / job_id
    assert job["status"] == "paused"
    assert job["stage"] == "usage_limit"
    assert job["pause_reason"] == "usage_limit"
    assert job["can_resume"] is True
    assert job["waiting_for_agent"] is False
    assert job["process_alive"] is False

    ul = job["usage_limit"]
    assert ul["provider"] == "claude_code"
    assert ul["model"] == "opus"
    assert ul["reset_hint"] == "resets 2pm"
    assert "spec.json" in ul["workspace_files"]
    assert "model.scad" in ul["workspace_files"]

    assert (job_dir / "spec.json").is_file()
    assert (job_dir / "model.scad").is_file()
    persisted = json.loads((job_dir / "job_state.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "paused"
    assert persisted["pause_reason"] == "usage_limit"


def test_direct_api_gemini_429_on_attempt_2_preserves_attempt_1_outputs(
    _isolate_cad_agent_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = _isolate_cad_agent_state
    _make_scan_session(scans_dir, "scan_api_pause")
    _stub_fast_mesh_tools(
        monkeypatch,
        compare_fn=lambda _s, _c, **_: {
            "grade": "FAIL",
            "median_mm": 1.2,
            "p95_mm": 3.5,
            "max_mm": 5.0,
            "within_050mm_pct": 25.0,
        },
    )
    cad_agent._write_config_atomic_0600(
        {
            "ai_provider": "google_gemini",
            "model": "gemini-4-neon",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": "dummy-gemini-key-01",
            "cad_adapter": "openscad",
            "cad_settings": {},
            "allow_local_agent_exec": True,
        }
    )
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")

    call_count = 0

    def _responder(url: str, _kwargs: Dict[str, Any]) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [{"text": "```openscad\n// attempt 1\ncube([40, 30, 12]);\n```"}]
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            429,
            headers={"Retry-After": "30"},
            json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
            request=httpx.Request("POST", url),
        )

    def _fake_execute(_adapter: str, script: str, job_dir: Path, **_: Any) -> Dict[str, Any]:
        stl = Path(job_dir) / "rebuilt_cad_mm.stl"
        trimesh.creation.box((39.0, 29.0, 11.0)).export(stl)
        (Path(job_dir) / "model.scad").write_text(script, encoding="utf-8")
        return {"ok": True, "output_stl": str(stl)}

    monkeypatch.setattr(httpx, "AsyncClient", _make_fake_httpx_client_cls(_responder))
    monkeypatch.setattr(cad_agent, "execute_cad_script", _fake_execute)

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_api_pause",
                "ai_provider": "google_gemini",
                "model": "gemini-4-neon",
                "cad_adapter": "openscad",
                "require_review": False,
                "max_attempts": 4,
            },
        )
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]
        job = _wait_for_job_terminal(job_id)

    job_dir = scans_dir / "scan_api_pause" / "cad_job" / job_id
    assert call_count == 2
    assert job["status"] == "paused"
    assert job["pause_reason"] == "usage_limit"
    assert job["can_resume"] is True
    assert job["usage_limit"]["retry_after_seconds"] == 30
    assert (job_dir / "rebuilt_cad_mm.stl").is_file()
    assert (job_dir / "model.scad").is_file()
    assert "// attempt 1" in (job_dir / "model.scad").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 3. Resume endpoint & continuation tests
# ---------------------------------------------------------------------------
def test_resume_same_provider_claude_opus_to_sonnet(
    _isolate_cad_agent_state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = _isolate_cad_agent_state
    _make_scan_session(scans_dir, "scan_resume_claude")
    _stub_fast_mesh_tools(monkeypatch)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    job_dir, _ = _seed_paused_job(
        scans_dir,
        job_id="job_claude_pause",
        scan_id="scan_resume_claude",
        ai_provider="claude_code",
        model="opus",
        cad_adapter="openscad",
    )

    argv_record = tmp_path / "claude_argv.json"
    fake_claude = _write_fake_python_script(
        tmp_path / "fake_claude_resume.py",
        f"""
import json, sys
from pathlib import Path
import trimesh

Path({str(argv_record)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
job_dir = Path({str(job_dir)!r})
trimesh.creation.box((40.0, 30.0, 12.0)).export(job_dir / "rebuilt_cad_mm.stl")
print(json.dumps({{"type": "result", "is_error": False, "result": "Finished fillet and exported STL."}}), flush=True)
sys.exit(0)
""",
    )
    monkeypatch.setattr(cad_agent, "_find_claude_bin", lambda: str(fake_claude))

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/jobs/job_claude_pause/resume",
            json={"ai_provider": "claude_code", "model": "sonnet", "notes": "finish fillet"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert data["job_id"] == "job_claude_pause"
        assert data["resumed_from"] == {"provider": "claude_code", "model": "opus"}
        assert data["ai_provider"] == "claude_code"
        assert data["model"] == "sonnet"
        assert data["resume_count"] == 1
        assert isinstance(data["job"], dict)
        job = _wait_for_job_terminal("job_claude_pause")

    assert job["status"] == "completed"
    assert job["pause_reason"] is None
    assert job["can_resume"] is False
    assert job["model_history"][0]["provider"] == "claude_code"
    assert job["model_history"][0]["model"] == "opus"
    assert job["model_history"][0]["ended_reason"] == "usage_limit"

    prompt_txt = (job_dir / "resume_prompt_1.md").read_text(encoding="utf-8")
    assert "spec.json" in prompt_txt
    assert "model.scad" in prompt_txt
    assert "finish fillet" in prompt_txt

    argv = json.loads(argv_record.read_text(encoding="utf-8"))
    model_idx = argv.index("--model")
    assert argv[model_idx + 1] == "sonnet"


def test_resume_cross_provider_claude_to_t3_code_codex(
    _isolate_cad_agent_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = _isolate_cad_agent_state
    _make_scan_session(scans_dir, "scan_resume_t3")
    _stub_fast_mesh_tools(monkeypatch)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    job_dir, _ = _seed_paused_job(
        scans_dir,
        job_id="job_to_t3",
        scan_id="scan_resume_t3",
        ai_provider="claude_code",
        model="opus",
        cad_adapter="openscad",
        thread_id="prev-thread-001",
    )

    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "t3")
    captured_start_cmd: List[str] = []

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1:3] == ["thread", "start"]:
            captured_start_cmd.extend(cmd)
            trimesh.creation.box((40.0, 30.0, 12.0)).export(job_dir / "rebuilt_cad_mm.stl")
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"threadId": "new-thread-002", "link": "t3://thread/new-thread-002"}),
                stderr="",
            )
        if cmd[1:3] == ["thread", "show"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"thread": {"threadId": "new-thread-002", "status": "completed"}, "messages": []}),
                stderr="",
            )
        raise AssertionError(f"Unexpected t3 command: {cmd}")

    async def _instant_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(cad_agent.subprocess, "run", _fake_run)
    monkeypatch.setattr(cad_agent.asyncio, "sleep", _instant_sleep)

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/jobs/job_to_t3/resume",
            json={"ai_provider": "t3_code", "model": "codex:gpt-6-luna"},
        )
        assert resp.status_code == 200, resp.text
        job = _wait_for_job_terminal("job_to_t3")

    assert job["status"] == "completed"
    assert job["previous_thread_ids"] == ["prev-thread-001"]
    assert job["thread_id"] == "new-thread-002"
    p_idx = captured_start_cmd.index("--provider")
    m_idx = captured_start_cmd.index("--model")
    assert captured_start_cmd[p_idx + 1] == "codex"
    assert captured_start_cmd[m_idx + 1] == "gpt-6-luna"
    prompt_arg = captured_start_cmd[-1]
    assert "spec.json" in prompt_arg
    assert str(job_dir) in prompt_arg


def test_resume_cross_provider_gemini_direct_api_and_multihop_pause(
    _isolate_cad_agent_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = _isolate_cad_agent_state
    _make_scan_session(scans_dir, "scan_resume_gem")
    _stub_fast_mesh_tools(monkeypatch)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")

    initial_cfg = {
        "ai_provider": "google_gemini",
        "model": "gemini-4-neon",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key": "dummy-gemini-key-01",
        "cad_adapter": "openscad",
        "cad_settings": {},
        "allow_local_agent_exec": False,
        "recent_models": [],
    }
    cad_agent._write_config_atomic_0600(initial_cfg)

    job_dir, _ = _seed_paused_job(
        scans_dir,
        job_id="job_multihop",
        scan_id="scan_resume_gem",
        ai_provider="claude_code",
        model="opus",
        cad_adapter="openscad",
        with_stl=True,
    )

    captured_prompts: List[str] = []
    call_idx = 0

    def _responder(url: str, kwargs: Dict[str, Any]) -> httpx.Response:
        nonlocal call_idx
        call_idx += 1
        body = kwargs.get("json") or {}
        parts = ((body.get("contents") or [{}])[0].get("parts")) or []
        captured_prompts.append("\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)))
        if call_idx == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "15"},
                json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Rate limit reached"}},
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": "```openscad\n// resumed ok\ncube([40, 30, 12]);\n```"}]},
                        "finishReason": "STOP",
                    }
                ]
            },
            request=httpx.Request("POST", url),
        )

    def _fake_execute(_adapter: str, script: str, jdir: Path, **_: Any) -> Dict[str, Any]:
        stl = Path(jdir) / "rebuilt_cad_mm.stl"
        trimesh.creation.box((40.0, 30.0, 12.0)).export(stl)
        (Path(jdir) / "model.scad").write_text(script, encoding="utf-8")
        return {"ok": True, "output_stl": str(stl)}

    monkeypatch.setattr(httpx, "AsyncClient", _make_fake_httpx_client_cls(_responder))
    monkeypatch.setattr(cad_agent, "execute_cad_script", _fake_execute)

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        # Hop 1: claude_code -> google_gemini (hits 429, pauses again cleanly)
        r1 = client.post(
            "/api/cad-agent/jobs/job_multihop/resume",
            json={"ai_provider": "google_gemini", "model": "gemini-4-neon"},
        )
        assert r1.status_code == 200, r1.text
        job1 = _wait_for_job_terminal("job_multihop")
        assert job1["status"] == "paused"
        assert job1["pause_reason"] == "usage_limit"
        assert job1["usage_limit"]["provider"] == "google_gemini"
        assert job1["resume_count"] == 1
        assert (job_dir / "attempts" / "resume1_baseline" / "rebuilt_cad_mm.stl").is_file()
        assert "spec.json" in captured_prompts[0]
        assert "model.scad" in captured_prompts[0]
        assert "Current Best Candidate vs Scan" in captured_prompts[0]

        # Hop 2: resume again onto google_gemini -> succeeds!
        r2 = client.post(
            "/api/cad-agent/jobs/job_multihop/resume",
            json={"ai_provider": "google_gemini", "model": "gemini-4-neon"},
        )
        assert r2.status_code == 200, r2.text
        job2 = _wait_for_job_terminal("job_multihop")

    assert job2["status"] == "completed"
    assert job2["resume_count"] == 2
    assert len(job2["model_history"]) == 2
    assert job2["model_history"][0]["provider"] == "claude_code"
    assert job2["model_history"][1]["provider"] == "google_gemini"
    assert job2["model_history"][1]["ended_reason"] == "usage_limit"

    # Global config fields must NOT be mutated by /resume (only recent_models updates).
    after_cfg = json.loads((scans_dir / "_cad_agent_config.json").read_text(encoding="utf-8"))
    for key in ("ai_provider", "model", "api_key", "base_url", "allow_local_agent_exec"):
        assert after_cfg[key] == initial_cfg[key]
    assert after_cfg["recent_models"]


def test_resume_validation_security_and_state_preservation(
    _isolate_cad_agent_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = _isolate_cad_agent_state
    _make_scan_session(scans_dir, "scan_val")
    initial_cfg = {
        "ai_provider": "google_gemini",
        "model": "gemini-4-neon",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key": "dummy-gemini-key-01",
        "cad_adapter": "openscad",
        "cad_settings": {},
        "allow_local_agent_exec": False,
        "recent_models": [],
    }
    cad_agent._write_config_atomic_0600(initial_cfg)

    _seed_paused_job(
        scans_dir,
        job_id="job_paused_safe",
        scan_id="scan_val",
        ai_provider="claude_code",
        model="opus",
        cad_adapter="openscad",
    )
    _seed_paused_job(
        scans_dir,
        job_id="job_paused_fusion",
        scan_id="scan_val",
        ai_provider="claude_code",
        model="opus",
        cad_adapter="fusion360",
    )
    _seed_paused_job(
        scans_dir,
        job_id="job_paused_freecad",
        scan_id="scan_val",
        ai_provider="claude_code",
        model="opus",
        cad_adapter="freecad",
    )
    # Seed a running job to verify 409 on target status == running
    cad_agent._JOBS["job_running_now"] = {
        "job_id": "job_running_now",
        "scan_id": "scan_val",
        "ai_provider": "claude_code",
        "model": "opus",
        "cad_adapter": "openscad",
        "status": "running",
        "log": [],
    }

    def _assert_paused_untouched(job_id: str) -> None:
        j = cad_agent._JOBS[job_id]
        assert j["status"] == "paused"
        assert j["pause_reason"] == "usage_limit"
        assert j["can_resume"] is True
        assert j["resume_count"] == 0

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        # 404 nonexistent job
        assert client.post("/api/cad-agent/jobs/does_not_exist/resume", json={}).status_code == 404

        # 409 when target job is running
        assert (
            client.post(
                "/api/cad-agent/jobs/job_running_now/resume",
                json={"ai_provider": "google_gemini"},
            ).status_code
            == 409
        )

        # 409 when _ACTIVE_JOB_TASK is active
        class _FakeRunningTask:
            def done(self) -> bool:
                return False

        monkeypatch.setattr(cad_agent, "_ACTIVE_JOB_TASK", _FakeRunningTask())
        assert (
            client.post(
                "/api/cad-agent/jobs/job_paused_safe/resume",
                json={"ai_provider": "google_gemini"},
            ).status_code
            == 409
        )
        _assert_paused_untouched("job_paused_safe")
        monkeypatch.setattr(cad_agent, "_ACTIVE_JOB_TASK", None)

        # 400 unknown provider
        assert (
            client.post(
                "/api/cad-agent/jobs/job_paused_safe/resume",
                json={"ai_provider": "mystery_provider"},
            ).status_code
            == 400
        )

        # 400 external_agent
        assert (
            client.post(
                "/api/cad-agent/jobs/job_paused_safe/resume",
                json={"ai_provider": "external_agent"},
            ).status_code
            == 400
        )

        # 400 incompatible provider <-> adapter (google_gemini + fusion360)
        assert (
            client.post(
                "/api/cad-agent/jobs/job_paused_fusion/resume",
                json={"ai_provider": "google_gemini", "model": "gemini-4-neon"},
            ).status_code
            == 400
        )

        # 400 missing API key (openai without saved key)
        assert (
            client.post(
                "/api/cad-agent/jobs/job_paused_safe/resume",
                json={"ai_provider": "openai", "model": "gpt-4o"},
            ).status_code
            == 400
        )

        # 400 local exec OFF (claude_code, t3_code, and freecad adapter)
        monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
        for jid, prov in (
            ("job_paused_safe", "claude_code"),
            ("job_paused_safe", "t3_code"),
            ("job_paused_freecad", "google_gemini"),
        ):
            assert (
                client.post(
                    f"/api/cad-agent/jobs/{jid}/resume",
                    json={"ai_provider": prov},
                ).status_code
                == 400
            )

        # 400 unexpected secret/config fields
        for bad_field in (
            {"api_key": "dummy-anthropic-key-03"},
            {"base_url": "https://example.com/v1"},
            {"allow_local_agent_exec": True},
            {"cad_settings": {"openscad_path": "/bin/sh"}},
        ):
            assert (
                client.post(
                    "/api/cad-agent/jobs/job_paused_safe/resume",
                    json={"ai_provider": "google_gemini", **bad_field},
                ).status_code
                == 400
            )

    _assert_paused_untouched("job_paused_safe")
    _assert_paused_untouched("job_paused_fusion")
    _assert_paused_untouched("job_paused_freecad")

    # Global config must remain completely untouched after rejected requests
    after_cfg = json.loads((scans_dir / "_cad_agent_config.json").read_text(encoding="utf-8"))
    assert after_cfg == initial_cfg
