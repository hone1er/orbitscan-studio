# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the split backend.cad_agent package facade and backend.schemas contracts."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import cad_agent
from backend.cad_agent import (
    diagnostics,
    models_catalog,
    prompts,
    providers,
    routes,
    runners,
    store,
)
from backend.schemas import (
    HandoffResponse,
    JobEnvelopeResponse,
    JobListResponse,
    JobResponse,
    SessionResponse,
)

_SUBMODULE_NAMES = (
    "store",
    "diagnostics",
    "providers",
    "models_catalog",
    "prompts",
    "runners",
    "routes",
)

_EXPECTED_FACADE_SYMBOLS = (
    "ROOT_DIR",
    "SCANS_DIR",
    "PROVIDER_SPECS",
    "_JOBS",
    "_JOB_TASKS",
    "_ACTIVE_JOB_TASK",
    "_PERSISTED_JOBS_LOADED",
    "_MODEL_CATALOG_CACHE",
    "_PUBLIC_CATALOG_CACHE",
    "_require_cad_agent_mutation_gate",
    "active_job_ids",
    "has_active_job_for_scan",
    "cancel_jobs_for_scan",
    "_save_job_state",
    "_load_persisted_jobs",
    "_build_failure_guidance",
    "_detect_usage_limit",
    "_resolve_resume_scan_photo_consent",
    "_strip_scan_photos_handoff_section",
    "_run_cad_agent_job",
    "_run_resumed_cad_agent_job",
    "_run_direct_model_revision_job",
    "api_cad_agent_status",
    "api_cad_agent_run",
    "api_cad_agent_job_resume",
)


def _make_cad_agent_client() -> TestClient:
    app = FastAPI()
    app.include_router(cad_agent.router)
    return TestClient(app)


def _write_persisted_job(scans_dir: Path, scan_id: str, job_id: str, payload: dict) -> Path:
    session_dir = scans_dir / scan_id
    job_dir = session_dir / "cad_job" / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "session.json").write_text(
        json.dumps({"id": scan_id, "name": "Test Scan", "status": "completed"}),
        encoding="utf-8",
    )
    state_path = job_dir / "job_state.json"
    state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return state_path


# ---------------------------------------------------------------------------
# 1. Package & submodule structure + compatibility facade
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("submodule_name", _SUBMODULE_NAMES)
def test_submodules_import_cleanly_and_attach_to_package(submodule_name: str) -> None:
    mod = importlib.import_module(f"backend.cad_agent.{submodule_name}")
    assert getattr(cad_agent, submodule_name) is mod


def test_router_aliases_point_to_same_instance() -> None:
    assert cad_agent.router is cad_agent.cad_agent_router
    assert cad_agent.router is routes.router


@pytest.mark.parametrize("symbol", _EXPECTED_FACADE_SYMBOLS)
def test_facade_exposes_expected_public_and_patched_symbols(symbol: str) -> None:
    assert hasattr(cad_agent, symbol), f"backend.cad_agent missing {symbol}"


def test_root_dir_and_logger_name() -> None:
    assert (cad_agent.ROOT_DIR / "backend").is_dir()
    assert (cad_agent.ROOT_DIR / "skills").is_dir()
    assert cad_agent.logger.name == "backend.cad_agent"


# ---------------------------------------------------------------------------
# 2. Facade monkeypatch propagation & reverse scalar sync
# ---------------------------------------------------------------------------


def test_scans_dir_monkeypatch_propagates_and_drives_job_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scan_id = "scan-facade-001"
    job_id = "job-facade-001"
    persisted = {
        "id": job_id,
        "scan_id": scan_id,
        "status": "completed",
        "stage": "done",
        "created_at": "2026-12-22T12:00:00",
        "revision_count": 1,
        "artifacts": [
            {
                "name": "rebuilt_cad_mm.stl",
                "url": f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.stl",
            }
        ],
        "deviation": {"rms_mm": 0.12, "max_mm": 0.45},
        "model_history": [{"provider": "external_agent", "model": "manual"}],
    }
    _write_persisted_job(tmp_path, scan_id, job_id, persisted)

    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_agent, "_JOBS", {})
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)

    assert store.SCANS_DIR == tmp_path
    assert providers.SCANS_DIR == tmp_path
    assert runners.SCANS_DIR == tmp_path
    assert routes.SCANS_DIR == tmp_path
    assert store._config_path() == tmp_path / "_cad_agent_config.json"

    client = _make_cad_agent_client()

    list_resp = client.get("/api/cad-agent/jobs")
    assert list_resp.status_code == 200
    listed_jobs = list_resp.json()["jobs"]
    assert len(listed_jobs) == 1
    assert listed_jobs[0]["id"] == job_id
    assert listed_jobs[0]["scan_id"] == scan_id

    detail_resp = client.get(f"/api/cad-agent/jobs/{job_id}")
    assert detail_resp.status_code == 200
    detail_payload = detail_resp.json()
    assert detail_payload["id"] == job_id
    assert detail_payload["scan_id"] == scan_id
    assert detail_payload["status"] == "completed"

    validated = JobResponse.model_validate(detail_payload)
    assert validated.id == job_id
    assert validated.scan_id == scan_id
    assert validated.status == "completed"
    assert validated.revision_count == 1
    assert validated.model_extra["model_history"] == persisted["model_history"]


def test_jobs_and_loaded_flag_propagation_and_reverse_scalar_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replacement_jobs: dict[str, dict] = {}
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_agent, "_JOBS", replacement_jobs)
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)

    assert store._JOBS is replacement_jobs
    assert models_catalog._JOBS is replacement_jobs
    assert runners._JOBS is replacement_jobs
    assert routes._JOBS is replacement_jobs
    assert store._PERSISTED_JOBS_LOADED is False
    assert cad_agent._PERSISTED_JOBS_LOADED is False

    store._load_persisted_jobs()

    assert store._PERSISTED_JOBS_LOADED is True
    assert cad_agent._PERSISTED_JOBS_LOADED is True


def test_helper_function_monkeypatch_propagates_and_restores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orig_find_claude = cad_agent._find_claude_bin
    orig_save_job_state = cad_agent._save_job_state

    def fake_find_claude() -> str:
        return "/fake/bin/claude"

    def fake_save_job_state(job_dir: Path, job: dict) -> None:
        return None

    with monkeypatch.context() as mp:
        mp.setattr(cad_agent, "_find_claude_bin", fake_find_claude)
        mp.setattr(cad_agent, "_save_job_state", fake_save_job_state)

        assert providers._find_claude_bin is fake_find_claude
        assert models_catalog._find_claude_bin is fake_find_claude
        assert runners._find_claude_bin is fake_find_claude
        assert routes._find_claude_bin is fake_find_claude

        assert store._save_job_state is fake_save_job_state
        assert diagnostics._save_job_state is fake_save_job_state
        assert runners._save_job_state is fake_save_job_state
        assert routes._save_job_state is fake_save_job_state

    assert cad_agent._find_claude_bin is orig_find_claude
    assert providers._find_claude_bin is orig_find_claude
    assert models_catalog._find_claude_bin is orig_find_claude
    assert runners._find_claude_bin is orig_find_claude
    assert routes._find_claude_bin is orig_find_claude

    assert cad_agent._save_job_state is orig_save_job_state
    assert store._save_job_state is orig_save_job_state
    assert diagnostics._save_job_state is orig_save_job_state
    assert runners._save_job_state is orig_save_job_state
    assert routes._save_job_state is orig_save_job_state


def test_prompts_submodule_accessible_via_facade() -> None:
    assert cad_agent._strip_scan_photos_handoff_section is prompts._strip_scan_photos_handoff_section


# ---------------------------------------------------------------------------
# 3. Typed Pydantic v2 backend/schemas.py contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model_cls", (JobResponse, HandoffResponse, SessionResponse))
def test_schema_models_allow_extra_fields(model_cls: type) -> None:
    assert model_cls.model_config.get("extra") == "allow"


def test_job_response_validates_full_and_minimal_payloads() -> None:
    full_payload = {
        "id": "job-123",
        "scan_id": "scan-456",
        "status": "paused",
        "stage": "generating_cad",
        "ui_state": {"label": "Paused", "tone": "warn"},
        "revision_count": 2,
        "handoff_reason": "usage_limit",
        "handoff_detail": "Switch provider or resume later.",
        "failure_guidance": {"summary": "Rate limit hit", "actions": ["resume"]},
        "artifacts": [{"name": "part.step", "url": "/api/cad-agent/jobs/job-123/artifacts/part.step"}],
        "deviation": {"rms_mm": 0.18, "max_mm": 0.62},
        "process_alive": False,
        "elapsed_seconds": 42.5,
        "last_activity_age_seconds": 9.3,
        "state_save_error": None,
        "model_history": [{"provider": "anthropic", "model": "claude-sonnet-4-5"}],
        "usage_limit": {"retry_after_seconds": 120},
    }
    full = JobResponse.model_validate(full_payload)
    assert full.id == "job-123"
    assert full.scan_id == "scan-456"
    assert full.status == "paused"
    assert full.stage == "generating_cad"
    assert full.ui_state == {"label": "Paused", "tone": "warn"}
    assert full.revision_count == 2
    assert full.handoff_reason == "usage_limit"
    assert full.handoff_detail == "Switch provider or resume later."
    assert full.failure_guidance == {"summary": "Rate limit hit", "actions": ["resume"]}
    assert len(full.artifacts) == 1
    assert full.deviation == {"rms_mm": 0.18, "max_mm": 0.62}
    assert full.process_alive is False
    assert full.elapsed_seconds == pytest.approx(42.5)
    assert full.last_activity_age_seconds == pytest.approx(9.3)
    assert full.state_save_error is None
    assert full.model_extra["model_history"] == full_payload["model_history"]
    assert full.model_extra["usage_limit"] == full_payload["usage_limit"]

    minimal = JobResponse.model_validate({"id": "job-min", "scan_id": "scan-min", "status": "queued"})
    assert minimal.id == "job-min"
    assert minimal.scan_id == "scan-min"
    assert minimal.status == "queued"
    assert minimal.revision_count == 0
    assert minimal.artifacts == []

    with pytest.raises(ValidationError):
        JobResponse.model_validate({"scan_id": "scan-min", "status": "queued"})

    with pytest.raises(ValidationError):
        JobResponse.model_validate({"id": "job-min", "scan_id": "scan-min"})


def test_handoff_response_validates_full_payload_and_defaults() -> None:
    full = HandoffResponse.model_validate(
        {
            "reason": "exec_consent_required",
            "detail": "Enable local execution to run CLI automatically.",
            "cli_command": "solidcraft eval script.sc",
            "code_exec_enabled": True,
            "env_disabled": False,
            "workspace_path": "scans/scan-1/cad_job/job-1",
            "extra_hint": "paste-ready",
        }
    )
    assert full.reason == "exec_consent_required"
    assert full.detail == "Enable local execution to run CLI automatically."
    assert full.cli_command == "solidcraft eval script.sc"
    assert full.code_exec_enabled is True
    assert full.env_disabled is False
    assert full.workspace_path == "scans/scan-1/cad_job/job-1"
    assert full.model_extra["extra_hint"] == "paste-ready"

    defaults = HandoffResponse.model_validate({})
    assert defaults.code_exec_enabled is False
    assert defaults.env_disabled is False
    assert defaults.reason is None


def test_session_response_validates_full_payload_and_requires_id() -> None:
    full = SessionResponse.model_validate(
        {
            "id": "scan-789",
            "name": "Gear Housing",
            "status": "completed",
            "photo_count": 48,
            "cad_rebuild": {"status": "completed", "job_id": "job-789"},
            "dual_pass_stitch": {"enabled": True, "rms_mm": 0.09},
            "metrology": {"scale_source": "aruco", "bbox_mm": [40.0, 32.0, 18.0]},
            "frame_count": 120,
            "calibrated": True,
        }
    )
    assert full.id == "scan-789"
    assert full.name == "Gear Housing"
    assert full.status == "completed"
    assert full.photo_count == 48
    assert full.cad_rebuild == {"status": "completed", "job_id": "job-789"}
    assert full.dual_pass_stitch == {"enabled": True, "rms_mm": 0.09}
    assert full.metrology == {"scale_source": "aruco", "bbox_mm": [40.0, 32.0, 18.0]}
    assert full.model_extra["frame_count"] == 120
    assert full.model_extra["calibrated"] is True

    with pytest.raises(ValidationError):
        SessionResponse.model_validate({"name": "Missing ID", "status": "idle"})


def test_core_routes_attach_response_models_and_preserve_extra_keys() -> None:
    """Verify server.py and cad_agent/routes.py attach typed response_model annotations without stripping keys."""
    from typing import List as TypingList

    from fastapi.routing import APIRoute

    import backend.server as server_mod

    route_models: dict[tuple[str, str], object] = {}

    def _walk(routes_seq: object) -> None:
        for r in routes_seq:  # type: ignore[union-attr]
            if isinstance(r, APIRoute):
                for method in r.methods or ():
                    route_models[(method.upper(), r.path)] = r.response_model
            elif getattr(r, "original_router", None) is not None:
                _walk(r.original_router.routes)

    _walk(server_mod.app.routes)

    expected_models: dict[tuple[str, str], object] = {
        ("GET", "/api/cad-agent/jobs"): JobListResponse,
        ("GET", "/api/cad-agent/jobs/{job_id}"): JobResponse,
        ("POST", "/api/cad-agent/run"): JobEnvelopeResponse,
        ("POST", "/api/cad-agent/jobs/{job_id}/reply"): JobEnvelopeResponse,
        ("POST", "/api/cad-agent/jobs/{job_id}/request-changes"): JobEnvelopeResponse,
        ("POST", "/api/cad-agent/jobs/{job_id}/resume"): JobEnvelopeResponse,
        ("POST", "/api/cad-agent/jobs/{job_id}/cancel"): JobEnvelopeResponse,
        ("GET", "/api/sessions"): TypingList[SessionResponse],
        ("POST", "/api/sessions"): SessionResponse,
        ("GET", "/api/sessions/{session_id}"): SessionResponse,
        ("POST", "/api/sessions/{session_id}/settings"): SessionResponse,
        ("POST", "/api/projects/new"): SessionResponse,
        ("POST", "/api/projects/{session_id}/open"): SessionResponse,
        ("GET", "/api/sessions/{session_id}/handoff"): HandoffResponse,
    }
    for key, expected in expected_models.items():
        assert route_models.get(key) == expected, f"Route {key} expected response_model={expected!r}, got {route_models.get(key)!r}"

    # Verify JobEnvelopeResponse & JobListResponse allow extra keys and accept legacy job_id
    env = JobEnvelopeResponse.model_validate(
        {"ok": True, "job_id": "j-1", "extra_top": 42, "job": {"job_id": "j-1", "scan_id": "s-1", "status": "queued", "extra_nested": True}}
    )
    assert env.job.id == "j-1"
    assert env.model_extra["extra_top"] == 42
    assert env.job.model_extra["extra_nested"] is True


def test_http_client_wired_into_cad_agent_submodules() -> None:
    """Confirm hardened HTTP client helpers are wired into models_catalog, providers, and routes."""
    import backend.http_client as http_client

    assert models_catalog.build_hardened_async_client is http_client.build_hardened_async_client
    assert models_catalog.read_bounded_json is http_client.read_bounded_json
    assert providers.build_hardened_async_client is http_client.build_hardened_async_client
    assert providers.validate_google_gemini_url is http_client.validate_google_gemini_url
    assert routes.build_hardened_async_client is http_client.build_hardened_async_client

    # Verify strict Gemini pinning accepts /v1 and /v1beta and rejects lookalike hosts
    assert providers._validate_provider_url("google_gemini", "https://generativelanguage.googleapis.com/v1beta") == (
        "https://generativelanguage.googleapis.com/v1beta"
    )
    assert providers._validate_provider_url("google_gemini", "https://generativelanguage.googleapis.com/v1") == (
        "https://generativelanguage.googleapis.com/v1"
    )
    with pytest.raises(ValueError):
        providers._validate_provider_url("google_gemini", "https://evil.example.com/v1beta")
