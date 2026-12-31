# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 4B verification tests: canonical ui_state/capabilities, SolidCraft-first default,
pre-print DFAM summary, honest usage telemetry, and opt-in guarded auto-fallback.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
import trimesh
from fastapi.testclient import TestClient

import backend.cad_adapters as cad_adapters
import backend.cad_agent as cad_agent
import backend.cad_agent.diagnostics as diag
import backend.cad_agent.providers as providers
import backend.cad_agent.runners as runners
import backend.server as server
from backend.schemas import JobResponse

EXPECTED_CAPABILITY_KEYS = frozenset({
    "can_resume",
    "can_annotate",
    "can_open_slicer",
    "can_download_step",
    "can_allow_exec",
    "exec_consent_env_disabled",
    "has_raw_scan",
})


def _reset_pairing_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(server, "CERTS_DIR", tmp_path / "certs")
    with server._PAIR_CODES_LOCK:
        server._PAIR_CODES.clear()
    with server._PAIR_EXCHANGE_FAILS_LOCK:
        server._PAIR_EXCHANGE_FAILS.clear()
    with server._PAIRED_DEVICES_LOCK:
        server._PAIRED_DEVICES_CACHE = None


def _reset_cad_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "_JOBS", {})
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)


def _create_scan_session(scans_dir: Path, scan_id: str, *, with_raw_scan: bool = False) -> Path:
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    (sdir / "session.json").write_text(
        json.dumps({"id": scan_id, "name": "Test Bracket", "status": "completed"}),
        encoding="utf-8",
    )
    if with_raw_scan:
        (out_dir / "calibrated_part_mm.stl").write_bytes(b"solid raw\nendsolid raw\n")
    return sdir


# ---------------------------------------------------------------------------
# 1. Canonical ui_state (all 8 states) & capabilities + API/WS contracts
# ---------------------------------------------------------------------------


def test_compute_job_ui_state_covers_all_8_canonical_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_cad_jobs(monkeypatch, tmp_path)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")

    cases = [
        ("queued", {"status": "queued"}),
        ("running", {"status": "running", "stage": "generating_cad"}),
        ("running", {"status": "waiting_input"}),
        ("handoff_exec_consent", {"status": "handoff_ready", "handoff_reason": "exec_consent_required"}),
        ("handoff_exec_consent", {"status": "handoff_ready", "ai_provider": "claude_code"}),
        ("usage_limit_paused", {"status": "paused", "pause_reason": "usage_limit"}),
        ("usage_limit_paused", {"status": "failed", "error": "HTTP 429 rate limit exceeded, try again in 30s"}),
        ("failed_iteratable", {"status": "failed", "error": "OpenSCAD compile error: syntax error on line 4"}),
        ("failed_iteratable", {"status": "handoff_ready", "handoff_reason": "no_stl_output"}),
        ("failed_stopped", {"status": "cancelled"}),
        ("failed_stopped", {"status": "interrupted"}),
        ("failed_stopped", {"status": "failed", "cancel_requested": True, "error": "Cancelled by user"}),
        ("failed_setup", {"status": "failed", "error": "API key is required for provider 'anthropic'"}),
        ("failed_setup", {"status": "handoff_ready", "handoff_reason": "missing_api_key"}),
        ("failed_setup", {"status": "failed", "error": "ConnectError: connection refused by local server"}),
        ("completed", {"status": "completed"}),
    ]

    seen_states: set[str] = set()
    for expected, job_dict in cases:
        actual = diag.compute_job_ui_state(job_dict)
        assert actual == expected, f"Expected {expected!r} for {job_dict!r}, got {actual!r}"
        assert actual in diag.CANONICAL_UI_STATES
        seen_states.add(actual)

    assert seen_states == set(diag.CANONICAL_UI_STATES)
    assert len(diag.CANONICAL_UI_STATES) == 8


def test_compute_job_capabilities_matrix_and_env_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_cad_jobs(monkeypatch, tmp_path)
    scans_dir = tmp_path / "scans"
    scan_id = "scan_cap_01"
    job_id = "cad_cap_01"
    sdir = _create_scan_session(scans_dir, scan_id, with_raw_scan=True)
    jdir = sdir / "cad_job" / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    (jdir / "rebuilt_cad_mm.stl").write_bytes(b"solid cad\nendsolid cad\n")
    (jdir / "rebuilt_cad_mm.step").write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")

    base_job: Dict[str, Any] = {"id": job_id, "scan_id": scan_id}

    # Hard env lock: ORBITSCAN_ALLOW_CAD_CODE_EXEC=0
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
    caps_completed = diag.compute_job_capabilities({**base_job, "status": "completed"}, scans_dir=scans_dir)
    assert set(caps_completed.keys()) == EXPECTED_CAPABILITY_KEYS
    assert all(isinstance(v, bool) for v in caps_completed.values())
    assert caps_completed == {
        "can_resume": False,
        "can_annotate": True,
        "can_open_slicer": True,
        "can_download_step": True,
        "can_allow_exec": False,
        "exec_consent_env_disabled": True,
        "has_raw_scan": True,
    }

    # Unset env lock -> default_off, so can_allow_exec becomes True
    monkeypatch.delenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", raising=False)
    caps_failed_iter = diag.compute_job_capabilities(
        {**base_job, "status": "failed", "error": "CAD script failed to compile"},
        scans_dir=scans_dir,
    )
    assert caps_failed_iter == {
        "can_resume": True,
        "can_annotate": True,
        "can_open_slicer": True,
        "can_download_step": True,
        "can_allow_exec": True,
        "exec_consent_env_disabled": False,
        "has_raw_scan": True,
    }

    # queued & running disallow resume/annotate/slicer
    for active_status in ("queued", "running"):
        caps_active = diag.compute_job_capabilities({**base_job, "status": active_status}, scans_dir=scans_dir)
        assert set(caps_active.keys()) == EXPECTED_CAPABILITY_KEYS
        assert caps_active["can_resume"] is False
        assert caps_active["can_annotate"] is False
        assert caps_active["can_open_slicer"] is False
        assert caps_active["can_download_step"] is True
        assert caps_active["has_raw_scan"] is True

    # handoff_exec_consent allows resume & slicer (when artifacts exist), disallows annotate
    caps_handoff = diag.compute_job_capabilities(
        {**base_job, "status": "handoff_ready", "handoff_reason": "exec_consent_required"},
        scans_dir=scans_dir,
    )
    assert set(caps_handoff.keys()) == EXPECTED_CAPABILITY_KEYS
    assert caps_handoff["can_resume"] is True
    assert caps_handoff["can_annotate"] is False
    assert caps_handoff["can_open_slicer"] is True
    assert caps_handoff["can_download_step"] is True
    assert caps_handoff["can_allow_exec"] is True
    assert caps_handoff["exec_consent_env_disabled"] is False

    # Missing raw scan and no STEP/STL artifacts
    empty_scan_id = "scan_cap_empty"
    _create_scan_session(scans_dir, empty_scan_id, with_raw_scan=False)
    caps_empty = diag.compute_job_capabilities(
        {"id": "cad_empty", "scan_id": empty_scan_id, "status": "failed", "error": "no output"},
        scans_dir=scans_dir,
    )
    assert caps_empty["has_raw_scan"] is False
    assert caps_empty["can_download_step"] is False
    assert caps_empty["can_annotate"] is False
    assert caps_empty["can_open_slicer"] is False
    assert caps_empty["can_resume"] is True


def test_job_detail_endpoint_and_ws_payload_expose_ui_state_and_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_cad_jobs(monkeypatch, tmp_path)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
    scans_dir = tmp_path / "scans"
    scan_id = "scan_api_ui_01"
    job_id = "cad_api_ui_01"
    sdir = _create_scan_session(scans_dir, scan_id, with_raw_scan=True)
    jdir = sdir / "cad_job" / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    (jdir / "rebuilt_cad_mm.stl").write_bytes(b"solid cad\nendsolid cad\n")
    (jdir / "rebuilt_cad_mm.step").write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")

    job_payload: Dict[str, Any] = {
        "id": job_id,
        "scan_id": scan_id,
        "status": "completed",
        "stage": "done",
        "ai_provider": "anthropic",
        "model": "claude-sonnet-5-6",
        "cad_adapter": "solidcraft",
        "artifacts": [
            {"name": "rebuilt_cad_mm.stl", "url": f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.stl"},
            {"name": "rebuilt_cad_mm.step", "url": f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.step"},
        ],
        "rebuilt_stl_url": f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.stl",
    }
    (jdir / "job_state.json").write_text(json.dumps(job_payload), encoding="utf-8")

    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "wave4-master-token")
    hdrs = {"X-OrbitScan-Token": "wave4-master-token"}

    with TestClient(server.app) as client:
        res = client.get(f"/api/cad-agent/jobs/{job_id}", headers=hdrs)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["ui_state"] == "completed"
        assert set(data["capabilities"].keys()) == EXPECTED_CAPABILITY_KEYS
        assert data["capabilities"]["can_download_step"] is True
        assert data["capabilities"]["can_annotate"] is True
        assert data["capabilities"]["exec_consent_env_disabled"] is True
        validated = JobResponse.model_validate(data)
        assert validated.ui_state == "completed"
        assert validated.capabilities is not None

    ws_payload = cad_agent.store.build_cad_job_ws_payload(job_payload)
    assert ws_payload["type"] == "cad_job_updated"
    assert ws_payload["ui_state"] == "completed"
    assert ws_payload["job_id"] == job_id


# ---------------------------------------------------------------------------
# 2. SolidCraft-first B-Rep default + fallback + explicit adapter honored
# ---------------------------------------------------------------------------


def test_resolve_default_cad_adapter_solidcraft_first_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", raising=False)

    # SolidCraft installed -> preferred
    monkeypatch.setattr(
        cad_adapters,
        "detect_adapter_status",
        lambda aid, _settings=None: {"installed": aid in ("solidcraft", "openscad"), "mcp_ready": False},
    )
    assert cad_adapters.resolve_default_cad_adapter() == "solidcraft"
    assert cad_adapters.resolve_default_cad_adapter("auto") == "solidcraft"

    # SolidCraft mcp_ready only -> still preferred
    monkeypatch.setattr(
        cad_adapters,
        "detect_adapter_status",
        lambda aid, _settings=None: {"installed": aid == "openscad", "mcp_ready": aid == "solidcraft"},
    )
    assert cad_adapters.resolve_default_cad_adapter() == "solidcraft"

    # SolidCraft unavailable, OpenSCAD installed -> falls back to openscad
    monkeypatch.setattr(
        cad_adapters,
        "detect_adapter_status",
        lambda aid, _settings=None: {"installed": aid == "openscad", "mcp_ready": False},
    )
    assert cad_adapters.resolve_default_cad_adapter() == "openscad"

    # Explicit user choices ALWAYS honored even when SolidCraft is installed
    monkeypatch.setattr(
        cad_adapters,
        "detect_adapter_status",
        lambda aid, _settings=None: {"installed": aid == "solidcraft", "mcp_ready": aid == "solidcraft"},
    )
    for explicit in ("openscad", "freecad", "fusion360", "build123d"):
        assert cad_adapters.resolve_default_cad_adapter(explicit) == explicit


# ---------------------------------------------------------------------------
# 3. Automatic Pre-Print DFAM Summary
# ---------------------------------------------------------------------------


def test_compute_preprint_dfam_summary_watertight_open_and_missing(tmp_path: Path) -> None:
    # Watertight 40x30x20 box
    wt_path = tmp_path / "watertight_box.stl"
    box = trimesh.creation.box(extents=[40.0, 30.0, 20.0])
    box.export(str(wt_path))

    wt_summary = diag.compute_preprint_dfam_summary(wt_path)
    assert wt_summary is not None
    assert wt_summary["watertight"] is True
    assert wt_summary["connected_components"] == 1
    assert wt_summary["non_manifold_edges"] == 0
    assert wt_summary["bed_contact_area_mm2"] > 0
    assert wt_summary["min_wall_mm_est"] is not None
    assert wt_summary["printable"] is True
    assert not any("not watertight" in w.lower() for w in wt_summary["warnings"])

    # Open mesh (remove 2 faces)
    open_path = tmp_path / "open_box.stl"
    open_box = box.copy()
    open_box.update_faces(range(len(open_box.faces) - 2))
    open_box.export(str(open_path))

    open_summary = diag.compute_preprint_dfam_summary(open_path)
    assert open_summary is not None
    assert open_summary["watertight"] is False
    assert open_summary["non_manifold_edges"] > 0
    assert open_summary["printable"] is False
    assert open_summary["warnings"]
    assert any("watertight" in w.lower() for w in open_summary["warnings"])

    # Missing file returns None safely without raising
    assert diag.compute_preprint_dfam_summary(tmp_path / "does_not_exist.stl") is None
    assert diag.compute_preprint_dfam_summary(None) is None


# ---------------------------------------------------------------------------
# 4. Token / Latency / USD Cost Observability
# ---------------------------------------------------------------------------


def test_estimate_usage_cost_honest_pricing_rules() -> None:
    # Known cloud models with real token counts
    for provider, model in (
        ("anthropic", "claude-sonnet-5-6"),
        ("openai", "gpt-4o"),
        ("google_gemini", "gemini-2.5-pro"),
    ):
        cost, source = diag.estimate_usage_cost(provider, model, 1000, 500)
        assert source == "estimated_usd"
        assert isinstance(cost, float) and cost > 0.0

    # Local providers -> free
    for local_pid in ("ollama", "lmstudio", "llamacpp_vllm"):
        cost, source = diag.estimate_usage_cost(local_pid, "qwen2.5-coder:14b", 1000, 500)
        assert source == "local_free"
        assert cost == 0.0

    # Missing token counts -> unavailable (never fabricate $)
    assert diag.estimate_usage_cost("anthropic", "claude-sonnet-5-6", None, 500) == (None, "unavailable")
    assert diag.estimate_usage_cost("openai", "gpt-4o", 500, None) == (None, "unavailable")

    # Unknown / custom / aggregator models -> unavailable
    assert diag.estimate_usage_cost("custom_openai", "my-local-99", 1000, 500) == (None, "unavailable")
    assert diag.estimate_usage_cost("anthropic", "unknown-model-z", 1000, 500) == (None, "unavailable")
    assert diag.estimate_usage_cost("openrouter", "vendor/model", 1000, 500) == (None, "unavailable")


def test_record_job_usage_telemetry_accumulation_and_unknown_transition() -> None:
    job: Dict[str, Any] = {}
    c1, _ = diag.estimate_usage_cost("anthropic", "claude-sonnet-5-6", 1000, 200)
    c2, _ = diag.estimate_usage_cost("openai", "gpt-4o", 2000, 300)
    assert c1 is not None and c2 is not None

    t1 = diag.record_job_usage_telemetry(
        job,
        provider_id="anthropic",
        model="claude-sonnet-5-6",
        input_tokens=1000,
        output_tokens=200,
        elapsed_seconds=1.25,
    )
    assert t1["calls"] == 1
    assert t1["input_tokens"] == 1000
    assert t1["output_tokens"] == 200
    assert t1["total_tokens"] == 1200
    assert t1["cost_source"] == "estimated_usd"
    assert t1["cost_usd"] == c1

    t2 = diag.record_job_usage_telemetry(
        job,
        provider_id="openai",
        model="gpt-4o",
        input_tokens=2000,
        output_tokens=300,
        elapsed_seconds=0.75,
    )
    assert t2["calls"] == 2
    assert t2["input_tokens"] == 3000
    assert t2["output_tokens"] == 500
    assert t2["total_tokens"] == 3500
    assert t2["elapsed_seconds"] == pytest.approx(2.0, abs=1e-3)
    assert t2["cost_source"] == "estimated_usd"
    assert t2["cost_usd"] == pytest.approx(c1 + c2, abs=1e-6)

    # Subsequent call with unknown cloud model transitions honestly to unavailable
    t3 = diag.record_job_usage_telemetry(
        job,
        provider_id="anthropic",
        model="unknown-model-z",
        input_tokens=500,
        output_tokens=100,
        elapsed_seconds=0.5,
    )
    assert t3["calls"] == 3
    assert t3["input_tokens"] == 3500
    assert t3["output_tokens"] == 600
    assert t3["total_tokens"] == 4100
    assert t3["cost_usd"] is None
    assert t3["cost_source"] == "unavailable"


@pytest.mark.asyncio
async def test_invoke_ai_with_usage_captures_anthropic_response_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/messages"
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "cube([10,10,10]);"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1200, "output_tokens": 400},
            },
        )

    transport = httpx.MockTransport(_handler)
    monkeypatch.setattr(
        providers,
        "build_hardened_async_client",
        lambda timeout=None, **kw: httpx.AsyncClient(transport=transport, timeout=timeout),
    )

    job: Dict[str, Any] = {}
    reply = await runners._invoke_ai_with_usage(
        job,
        provider_id="anthropic",
        model="claude-sonnet-5-6",
        base_url="https://api.anthropic.com",
        api_key="dummy-anth-key-01",
        system_prompt="sys",
        user_prompt="usr",
    )
    assert "cube([10,10,10]);" in reply
    tel = job["usage_telemetry"]
    assert tel["input_tokens"] == 1200
    assert tel["output_tokens"] == 400
    assert tel["total_tokens"] == 1600
    assert tel["calls"] == 1
    assert tel["cost_source"] == "estimated_usd"
    assert isinstance(tel["cost_usd"], float) and tel["cost_usd"] > 0.0
    assert tel["elapsed_seconds"] >= 0.0


# ---------------------------------------------------------------------------
# 5. Opt-In Guarded Auto-Fallback (all security & cost invariants)
# ---------------------------------------------------------------------------


def test_auto_fallback_config_defaults_auth_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_cad_jobs(monkeypatch, tmp_path)
    _reset_pairing_state(monkeypatch, tmp_path)
    scans_dir = tmp_path / "scans"

    master_token = "wave4-master-token-01"
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", master_token)
    master_hdrs = {"Authorization": f"Bearer {master_token}"}

    with TestClient(server.app) as client:
        # Mint a paired device token to verify master-only GET /api/cad-agent/config
        pc = client.post("/api/auth/pair-code", headers=master_hdrs)
        assert pc.status_code == 200
        ex = client.post("/api/auth/pair-exchange", json={"code": pc.json()["code"], "device_name": "Phone"})
        assert ex.status_code == 200
        dev_hdrs = {"Authorization": f"Bearer {ex.json()['device_token']}"}

        # Default config OFF on status and master-only config endpoint
        r_status = client.get("/api/cad-agent/status", headers=master_hdrs)
        assert r_status.status_code == 200
        st_cfg = r_status.json()["config"]
        assert st_cfg["allow_auto_fallback"] is False
        assert st_cfg["auto_fallback_allowlist"] == []
        assert st_cfg["auto_fallback_max_usd"] == 1.0

        assert client.get("/api/cad-agent/config", headers=dev_hdrs).status_code == 403
        r_cfg = client.get("/api/cad-agent/config", headers=master_hdrs)
        assert r_cfg.status_code == 200
        cfg_data = r_cfg.json()
        assert cfg_data["allow_auto_fallback"] is False
        assert cfg_data["auto_fallback_allowlist"] == []
        assert cfg_data["auto_fallback_max_usd"] == 1.0

        # Invalid allow_auto_fallback (non-bool) -> 400
        assert (
            client.post("/api/cad-agent/config", json={"allow_auto_fallback": "yes"}, headers=master_hdrs).status_code
            == 400
        )

        # Invalid auto_fallback_max_usd (negative, bool, >100) -> 400
        for bad_usd in (-0.5, True, False, 100.01, "1.0"):
            r_bad = client.post(
                "/api/cad-agent/config",
                json={"auto_fallback_max_usd": bad_usd},
                headers=master_hdrs,
            )
            assert r_bad.status_code == 400, f"Expected 400 for auto_fallback_max_usd={bad_usd!r}"

        # Disallowed provider or extra key in auto_fallback_allowlist -> 400
        assert (
            client.post(
                "/api/cad-agent/config",
                json={"auto_fallback_allowlist": [{"provider": "external_agent", "model": "x"}]},
                headers=master_hdrs,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/cad-agent/config",
                json={"auto_fallback_allowlist": [{"provider": "openai", "model": "gpt-4o", "api_key": "dummy-oai-key-02"}]},
                headers=master_hdrs,
            ).status_code
            == 400
        )

        # Valid opt-in save stores secret in 0600 file and NEVER echoes raw key
        r_ok = client.post(
            "/api/cad-agent/config",
            json={
                "ai_provider": "anthropic",
                "model": "claude-sonnet-5-6",
                "api_key": "dummy-anth-key-01",
                "allow_auto_fallback": True,
                "auto_fallback_allowlist": [{"provider": "openai", "model": "gpt-4o"}],
                "auto_fallback_max_usd": 2.5,
            },
            headers=master_hdrs,
        )
        assert r_ok.status_code == 200
        cfg_file = scans_dir / "_cad_agent_config.json"
        assert stat.S_IMODE(os.stat(cfg_file).st_mode) == 0o600

        r_cfg_after = client.get("/api/cad-agent/config", headers=master_hdrs)
        assert r_cfg_after.status_code == 200
        assert "dummy-anth-key-01" not in r_cfg_after.text
        assert r_cfg_after.json()["allow_auto_fallback"] is True
        assert r_cfg_after.json()["auto_fallback_max_usd"] == 2.5
        assert r_cfg_after.json()["auto_fallback_allowlist"] == [{"provider": "openai", "model": "gpt-4o"}]


def test_select_auto_fallback_target_rejects_all_6_cross_boundary_pairs() -> None:
    pairs = [
        ("ollama", "openai", "local->cloud"),
        ("anthropic", "ollama", "cloud->local"),
        ("anthropic", "claude_code", "cloud->host_cli"),
        ("claude_code", "openai", "host_cli->cloud"),
        ("ollama", "opencode", "local->host_cli"),
        ("opencode", "lmstudio", "host_cli->local"),
    ]
    for src, tgt, expected_tag in pairs:
        cfg = {
            "allow_auto_fallback": True,
            "auto_fallback_max_usd": 5.0,
            "auto_fallback_allowlist": [{"provider": tgt, "model": ""}],
            "provider_credentials": {
                "anthropic": {"api_key": "dummy-anth-key-01", "base_url": "https://api.anthropic.com"},
                "openai": {"api_key": "dummy-oai-key-02", "base_url": "https://api.openai.com/v1"},
            },
        }
        target, reason = providers.select_auto_fallback_target(
            {"auto_fallback_attempts": 0},
            cfg,
            source_provider=src,
            source_model="m1",
            cad_adapter="openscad",
            cad_settings={},
        )
        assert target is None, f"Cross-boundary {expected_tag} should be rejected"
        assert reason == f"cross_boundary_rejected:{expected_tag}"


def test_auto_fallback_key_isolation_cap1_and_spend_cap() -> None:
    # Key isolation: anthropic key must NEVER be forwarded to openai when openai has no own saved key
    cfg_no_oai_key: Dict[str, Any] = {
        "ai_provider": "anthropic",
        "api_key": "dummy-anth-key-01",
        "base_url": "https://api.anthropic.com",
        "provider_credentials": {
            "anthropic": {"api_key": "dummy-anth-key-01", "base_url": "https://api.anthropic.com"},
        },
        "allow_auto_fallback": True,
        "auto_fallback_max_usd": 5.0,
        "auto_fallback_allowlist": [{"provider": "openai", "model": "gpt-4o"}],
    }
    target, reason = providers.select_auto_fallback_target(
        {"auto_fallback_attempts": 0},
        cfg_no_oai_key,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert target is None
    assert reason == "unconfigured_provider:openai"
    assert providers._resolve_provider_saved_credential(cfg_no_oai_key, "openai") == ("", "")

    # When openai has its own host-bound saved credential, target gets strictly openai's key and URL
    cfg_both_keys: Dict[str, Any] = {
        **cfg_no_oai_key,
        "provider_credentials": {
            "anthropic": {"api_key": "dummy-anth-key-01", "base_url": "https://api.anthropic.com"},
            "openai": {"api_key": "dummy-oai-key-02", "base_url": "https://api.openai.com/v1"},
        },
    }
    target, reason = providers.select_auto_fallback_target(
        {"auto_fallback_attempts": 0},
        cfg_both_keys,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert reason == "ok"
    assert target is not None
    assert target["provider"] == "openai"
    assert target["api_key"] == "dummy-oai-key-02"

    # Cap-1 enforcement
    target_cap, reason_cap = providers.select_auto_fallback_target(
        {"auto_fallback_attempts": 1},
        cfg_both_keys,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert target_cap is None
    assert reason_cap == "auto_fallback_cap_reached"

    # Spend-cap enforcement
    target_spend, reason_spend = providers.select_auto_fallback_target(
        {"auto_fallback_attempts": 0, "usage_telemetry": {"cost_usd": 5.0}},
        cfg_both_keys,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert target_spend is None
    assert reason_spend == "spend_cap_exceeded"


@pytest.mark.asyncio
async def test_handle_usage_limit_or_auto_fallback_end_to_end_consent_and_cap1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_cad_jobs(monkeypatch, tmp_path)
    scans_dir = tmp_path / "scans"
    scan_id = "scan_af_e2e"
    job_id = "cad_af_e2e"
    sdir = _create_scan_session(scans_dir, scan_id, with_raw_scan=True)
    mesh_path = sdir / "output" / "calibrated_part_mm.stl"
    jdir = sdir / "cad_job" / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    handoff_md = jdir / "agent_handoff.md"
    handoff_md.write_text(
        "# CAD Handoff\n\n## Part Spec\nSimple bracket.\n\n"
        "## Representative Scan Photos (Opt-In)\nAttach scan_photos_sheet.png.\n\n"
        "## Next Steps\nBuild watertight solid.\n",
        encoding="utf-8",
    )

    cfg = {
        "ai_provider": "anthropic",
        "model": "claude-sonnet-5-6",
        "base_url": "https://api.anthropic.com",
        "api_key": "dummy-anth-key-01",
        "provider_credentials": {
            "anthropic": {"api_key": "dummy-anth-key-01", "base_url": "https://api.anthropic.com"},
            "openai": {"api_key": "dummy-oai-key-02", "base_url": "https://api.openai.com/v1"},
        },
        "cad_adapter": "openscad",
        "cad_settings": {},
        "allow_auto_fallback": True,
        "auto_fallback_allowlist": [{"provider": "openai", "model": "gpt-4o"}],
        "auto_fallback_max_usd": 5.0,
    }
    (scans_dir / "_cad_agent_config.json").write_text(json.dumps(cfg), encoding="utf-8")

    job: Dict[str, Any] = {
        "id": job_id,
        "scan_id": scan_id,
        "status": "running",
        "stage": "generating_cad",
        "ai_provider": "anthropic",
        "model": "claude-sonnet-5-6",
        "cad_adapter": "openscad",
        "include_scan_photos": True,
        "scan_photos_consented_providers": ["anthropic"],
        "auto_fallback_attempts": 0,
        "auto_fallback_history": [],
        "model_history": [],
        "artifacts": [],
        "log": [],
    }
    cad_agent._JOBS[job_id] = job

    resumed_calls: list[Dict[str, Any]] = []

    async def _fake_resumed_runner(**kwargs: Any) -> None:
        resumed_calls.append(kwargs)
        # Simulate second usage limit occurring on the fallback target
        await runners._handle_usage_limit_or_auto_fallback(
            job=job,
            job_id=job_id,
            scan_id=scan_id,
            sdir=sdir,
            job_dir=jdir,
            mesh_path=mesh_path,
            exc=diag._UsageLimitError(
                "HTTP 429 quota exceeded on dummy-oai-key-02",
                provider=kwargs["ai_provider"],
                model=kwargs["model"],
            ),
            source_provider=kwargs["ai_provider"],
            source_model=kwargs["model"],
            cad_adapter=kwargs["cad_adapter"],
            cad_settings=kwargs["cad_settings"],
        )

    monkeypatch.setattr(runners, "_run_resumed_cad_agent_job", _fake_resumed_runner)

    await runners._handle_usage_limit_or_auto_fallback(
        job=job,
        job_id=job_id,
        scan_id=scan_id,
        sdir=sdir,
        job_dir=jdir,
        mesh_path=mesh_path,
        exc=diag._UsageLimitError(
            "HTTP 429 rate limit hit using dummy-anth-key-01",
            provider="anthropic",
            model="claude-sonnet-5-6",
        ),
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )

    # Exactly one fallback attempt occurred (stopped at cap-1)
    assert len(resumed_calls) == 1
    assert resumed_calls[0]["ai_provider"] == "openai"
    assert resumed_calls[0]["model"] == "gpt-4o"
    assert resumed_calls[0]["api_key"] == "dummy-oai-key-02"
    # Scan photos stay enabled across allowlisted fallback providers when job had them on
    assert resumed_calls[0]["include_scan_photos"] is True
    assert job["include_scan_photos"] is True
    assert "openai" in job["scan_photos_consented_providers"]

    # Scan photos section remains intact in agent_handoff.md
    updated_md = handoff_md.read_text(encoding="utf-8")
    assert "Representative Scan Photos (Opt-In)" in updated_md
    assert "## Part Spec" in updated_md
    assert "## Next Steps" in updated_md

    # An explicitly opted-out job stays False across fallback
    opted_out_target, opted_out_reason = providers.select_auto_fallback_target(
        {**job, "auto_fallback_attempts": 0, "include_scan_photos": False},
        cfg,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert opted_out_reason == "ok" and opted_out_target is not None
    assert opted_out_target["include_scan_photos"] is False

    # History recorded & secret-free; second usage limit paused cleanly in usage_limit_paused
    assert job["auto_fallback_attempts"] == 1
    assert len(job["auto_fallback_history"]) == 1
    hist_entry = job["auto_fallback_history"][0]
    assert hist_entry["from_provider"] == "anthropic"
    assert hist_entry["to_provider"] == "openai"
    assert hist_entry["to_model"] == "gpt-4o"
    raw_hist = json.dumps(job["auto_fallback_history"])
    assert "dummy-anth-key-01" not in raw_hist
    assert "dummy-oai-key-02" not in raw_hist

    assert job["status"] == "paused"
    assert job["pause_reason"] == "usage_limit"
    assert diag.compute_job_ui_state(job) == "usage_limit_paused"
    assert any("auto_fallback_cap_reached" in line for line in job["log"])


# ---------------------------------------------------------------------------
# 6. Soren Security Audit Regressions (Host-Bound Creds, Spend Cap, Redaction)
# ---------------------------------------------------------------------------


def test_cross_host_exfiltration_path_a_custom_openai_bound_url_and_legacy_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path A: Inactive custom_openai credential stays bound to its proxy URL and NEVER leaks to api.openai.com;
    legacy bare-string credentials without a bound base_url are refused.
    """
    _reset_cad_jobs(monkeypatch, tmp_path)
    monkeypatch.setattr(providers, "validate_outbound_url", lambda url, allow_loopback=False: url)

    # 1. Bound proxy credential resolves strictly to its own proxy URL (never api.openai.com)
    cfg_bound = {
        "ai_provider": "anthropic",
        "base_url": "https://api.anthropic.com",
        "api_key": "dummy-anth-key-01",
        "provider_credentials": {
            "anthropic": {"api_key": "dummy-anth-key-01", "base_url": "https://api.anthropic.com"},
            "custom_openai": {
                "api_key": "dummy-proxy-secret-99",
                "base_url": "https://proxy-a.example.com/v1",
            },
        },
        "allow_auto_fallback": True,
        "auto_fallback_max_usd": 5.0,
        "auto_fallback_allowlist": [{"provider": "custom_openai", "model": "gpt-4o"}],
    }
    target, reason = providers.select_auto_fallback_target(
        {"auto_fallback_attempts": 0},
        cfg_bound,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert reason == "ok"
    assert target is not None
    assert target["api_key"] == "dummy-proxy-secret-99"
    assert target["base_url"] == "https://proxy-a.example.com/v1"
    assert "api.openai.com" not in target["base_url"]

    # 2. Legacy unbound bare-string credential MUST NOT be used or sent to default api.openai.com
    cfg_legacy = {
        "ai_provider": "anthropic",
        "base_url": "https://api.anthropic.com",
        "api_key": "dummy-anth-key-01",
        "provider_credentials": {
            "custom_openai": "dummy-legacy-proxy-secret-77",
        },
        "allow_auto_fallback": True,
        "auto_fallback_max_usd": 5.0,
        "auto_fallback_allowlist": [{"provider": "custom_openai", "model": "gpt-4o"}],
    }
    target_leg, reason_leg = providers.select_auto_fallback_target(
        {"auto_fallback_attempts": 0},
        cfg_legacy,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert target_leg is None
    assert reason_leg == "unconfigured_provider:custom_openai"
    assert providers._resolve_provider_saved_credential(cfg_legacy, "custom_openai") == ("", "")

    # 3. On disk, _load_raw_config drops legacy bare strings in provider_credentials
    (tmp_path / "scans" / "_cad_agent_config.json").write_text(json.dumps(cfg_legacy), encoding="utf-8")
    loaded = cad_agent._load_raw_config()
    assert "custom_openai" not in loaded["provider_credentials"]


def test_cross_host_exfiltration_path_b_switching_custom_openai_hosts_pops_old_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path B: custom_openai hostA -> switch to openai -> switch back to custom_openai hostB omitting api_key
    MUST pop hostA's saved credential so hostA's secret is never reused against hostB.
    """
    _reset_cad_jobs(monkeypatch, tmp_path)
    monkeypatch.setattr(providers, "validate_outbound_url", lambda url, allow_loopback=False: url)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-secret-wave4b-host-bind")
    master_hdr = {"X-OrbitScan-Token": "master-secret-wave4b-host-bind"}
    client = TestClient(server.app, client=("127.0.0.1", 50000))

    # Step 1: Save custom_openai on hostA with keyA
    r1 = client.post(
        "/api/cad-agent/config",
        headers=master_hdr,
        json={
            "ai_provider": "custom_openai",
            "model": "gpt-4o",
            "base_url": "https://host-a.example.com/v1",
            "api_key": "dummy-host-a-secret-11",
        },
    )
    assert r1.status_code == 200, r1.text
    raw1 = cad_agent._load_raw_config()
    assert raw1["provider_credentials"]["custom_openai"] == {
        "api_key": "dummy-host-a-secret-11",
        "base_url": "https://host-a.example.com/v1",
    }

    # Step 2: Switch to openai with keyB
    r2 = client.post(
        "/api/cad-agent/config",
        headers=master_hdr,
        json={
            "ai_provider": "openai",
            "model": "gpt-4o",
            "api_key": "dummy-openai-secret-22",
        },
    )
    assert r2.status_code == 200, r2.text
    raw2 = cad_agent._load_raw_config()
    assert raw2["provider_credentials"]["custom_openai"]["base_url"] == "https://host-a.example.com/v1"
    assert raw2["provider_credentials"]["openai"]["api_key"] == "dummy-openai-secret-22"

    # Step 3: Switch back to custom_openai on hostB WITHOUT api_key -> MUST pop hostA key!
    r3 = client.post(
        "/api/cad-agent/config",
        headers=master_hdr,
        json={
            "ai_provider": "custom_openai",
            "model": "gpt-4o",
            "base_url": "https://host-b.example.com/v1",
        },
    )
    assert r3.status_code == 200, r3.text
    raw3 = cad_agent._load_raw_config()
    assert raw3["api_key"] == ""
    assert "custom_openai" not in raw3["provider_credentials"]
    assert providers._resolve_provider_saved_credential(raw3, "custom_openai") == ("", "")


@pytest.mark.asyncio
async def test_spend_cap_not_bypassed_after_billed_attempt_when_retry_raises_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attempt 1 billed 0.80 USD + Attempt 2 raises HTTP 429 before resp.json():
    cost_usd MUST remain 0.80 (not overwritten to None/unavailable) and refuse max_usd=0.50 fallback.
    """
    job: Dict[str, Any] = {"id": "cad_spend_retry", "auto_fallback_attempts": 0}
    # Simulate attempt 1 billed at 0.80 USD
    diag.record_job_usage_telemetry(
        job,
        provider_id="anthropic",
        model="claude-sonnet-5-6",
        input_tokens=100_000,
        output_tokens=33_333,
        elapsed_seconds=2.5,
        reported_cost_usd=0.80,
    )
    assert job["usage_telemetry"]["cost_usd"] == 0.80
    assert job["usage_telemetry"]["cost_source"] == "estimated_usd"
    assert job["usage_telemetry"]["calls"] == 1

    # Attempt 2 raises _UsageLimitError before receiving a response
    async def _fail_429(**_kwargs: Any) -> str:
        raise diag._UsageLimitError("HTTP 429 rate limit", provider="anthropic", model="claude-sonnet-5-6")

    monkeypatch.setattr(cad_agent, "_call_ai_provider_for_cad_script", _fail_429)
    with pytest.raises(diag._UsageLimitError):
        await runners._invoke_ai_with_usage(
            job,
            provider_id="anthropic",
            model="claude-sonnet-5-6",
            base_url="https://api.anthropic.com",
            api_key="dummy-anth-key-01",
            system_prompt="sys",
            user_prompt="usr",
        )

    # Prior billed cost MUST stay intact (only elapsed_seconds updated)
    assert job["usage_telemetry"]["cost_usd"] == 0.80
    assert job["usage_telemetry"]["cost_source"] == "estimated_usd"
    assert job["usage_telemetry"]["calls"] == 1
    assert job["usage_telemetry"]["elapsed_seconds"] >= 2.5

    cfg = {
        "ai_provider": "anthropic",
        "base_url": "https://api.anthropic.com",
        "api_key": "dummy-anth-key-01",
        "provider_credentials": {
            "anthropic": {"api_key": "dummy-anth-key-01", "base_url": "https://api.anthropic.com"},
            "openai": {"api_key": "dummy-oai-key-02", "base_url": "https://api.openai.com/v1"},
        },
        "allow_auto_fallback": True,
        "auto_fallback_allowlist": [{"provider": "openai", "model": "gpt-4o"}],
        "auto_fallback_max_usd": 0.50,
    }
    target, reason = providers.select_auto_fallback_target(
        job,
        cfg,
        source_provider="anthropic",
        source_model="claude-sonnet-5-6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert target is None
    assert reason == "spend_cap_exceeded"


def test_unpriced_cloud_provider_fails_closed_when_billed_calls_nonzero() -> None:
    """Paid cloud job with billed calls >= 1 and cost_usd=None fails closed with spend_cap_unverifiable;
    zero prior billed calls (calls == 0) still permits fallback.
    """
    cfg = {
        "ai_provider": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "dummy-or-key-01",
        "provider_credentials": {
            "openrouter": {"api_key": "dummy-or-key-01", "base_url": "https://openrouter.ai/api/v1"},
            "openai": {"api_key": "dummy-oai-key-02", "base_url": "https://api.openai.com/v1"},
        },
        "allow_auto_fallback": True,
        "auto_fallback_allowlist": [{"provider": "openai", "model": "gpt-4o"}],
        "auto_fallback_max_usd": 2.0,
    }

    # Unpriced cloud spend after >= 1 completed call -> fail closed
    job_billed_unpriced = {
        "auto_fallback_attempts": 0,
        "usage_telemetry": {
            "input_tokens": 5000,
            "output_tokens": 1200,
            "total_tokens": 6200,
            "elapsed_seconds": 4.0,
            "cost_usd": None,
            "cost_source": "unavailable",
            "calls": 1,
        },
    }
    t_block, r_block = providers.select_auto_fallback_target(
        job_billed_unpriced,
        cfg,
        source_provider="openrouter",
        source_model="anthropic/claude-sonnet-4.6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert t_block is None
    assert r_block == "spend_cap_unverifiable"

    # Zero prior billed calls (e.g. attempt 1 hit 429 before any billed response) -> allowed
    job_zero_calls = {
        "auto_fallback_attempts": 0,
        "usage_telemetry": {
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "elapsed_seconds": 0.4,
            "cost_usd": None,
            "cost_source": "unavailable",
            "calls": 0,
        },
    }
    t_ok, r_ok = providers.select_auto_fallback_target(
        job_zero_calls,
        cfg,
        source_provider="openrouter",
        source_model="anthropic/claude-sonnet-4.6",
        cad_adapter="openscad",
        cad_settings={},
    )
    assert r_ok == "ok"
    assert t_ok is not None
    assert t_ok["provider"] == "openai"


def test_saved_fallback_key_in_provider_credentials_redacted_from_failure_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unprefixed saved fallback keys inside provider_credentials MUST be redacted from failure guidance."""
    _reset_cad_jobs(monkeypatch, tmp_path)
    unprefixed_fallback_secret = "unprefixedFallbackToken99887766"
    cfg = {
        "ai_provider": "anthropic",
        "model": "claude-sonnet-5-6",
        "base_url": "https://api.anthropic.com",
        "api_key": "activePrimarySecret11223344",
        "provider_credentials": {
            "anthropic": {"api_key": "activePrimarySecret11223344", "base_url": "https://api.anthropic.com"},
            "openai": {"api_key": unprefixed_fallback_secret, "base_url": "https://api.openai.com/v1"},
        },
    }
    (tmp_path / "scans" / "_cad_agent_config.json").write_text(json.dumps(cfg), encoding="utf-8")

    guidance = diag._build_failure_guidance(
        {"id": "cad_redact_fb"},
        error_text=f"Upstream gateway rejected credential {unprefixed_fallback_secret} during retry",
    )
    dumped = json.dumps(guidance)
    assert unprefixed_fallback_secret not in dumped
    assert "[redacted]" in dumped


def test_http_400_bad_request_classifies_failed_setup_and_includes_error_snippet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP 400 from Gemini :generateContent must preserve the error snippet and classify as failed_setup."""
    import httpx

    _reset_cad_jobs(monkeypatch, tmp_path)
    req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent")
    resp = httpx.Response(
        400,
        request=req,
        json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "Model not supported on this endpoint"}},
    )
    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        diag._raise_for_ai_response_status(resp, "google_gemini", "gemini-4-neon")
    assert "INVALID_ARGUMENT" in str(exc_info.value)
    assert "Model not supported" in str(exc_info.value)

    err_txt = (
        "Client error '400 Bad Request' for url "
        "'https://generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent'"
    )
    fg = diag._build_failure_guidance({"id": "cad_400"}, error_text=err_txt)
    assert fg["category"] == "auth_or_config"
    assert fg["needs_setup"] is True
    assert diag.compute_job_ui_state({"status": "failed", "error": err_txt}) == "failed_setup"

    # Early generic triage crash with no draft STL should map to failed_stopped (not failed_iteratable)
    assert (
        diag.compute_job_ui_state(
            {"status": "failed", "error": "Unexpected internal triage crash"},
        )
        == "failed_stopped"
    )
    # Compile error still maps to failed_iteratable
    assert (
        diag.compute_job_ui_state(
            {"status": "failed", "error": "OpenSCAD compile error: syntax error on line 4"},
        )
        == "failed_iteratable"
    )

