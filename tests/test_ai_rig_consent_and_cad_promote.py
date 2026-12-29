# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for UI AI Rig Control consent, per-session arming wiring, and manual CAD promotion."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest
import trimesh

import backend.auth_matrix as auth_matrix
import backend.cad_adapters as cad_adapters
import backend.cad_agent as cad_agent
import backend.cad_agent.providers as cad_providers
import backend.cad_agent.runners as cad_runners
import backend.cad_agent.store as cad_store
import backend.mcp_mesh_tools as mcp_mesh_tools
import backend.server as server_mod


def _write_box_stl(path: Path, extents: tuple[float, float, float] = (20.0, 20.0, 20.0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=extents)
    mesh.export(str(path))
    return path


def _make_cad_job(
    scans_dir: Path,
    scan_id: str,
    job_id: str,
    *,
    status: str = "completed",
    promoted: bool = False,
    grade: str = "FAIL",
    extents: tuple[float, float, float] = (25.0, 20.0, 15.0),
    with_step: bool = False,
    with_3mf: bool = False,
) -> tuple[Path, Path]:
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    job_dir.mkdir(parents=True, exist_ok=True)
    _write_box_stl(job_dir / "rebuilt_cad_mm.stl", extents=extents)
    if with_step:
        (job_dir / "rebuilt_cad_mm.step").write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    if with_3mf:
        (job_dir / "rebuilt_cad_mm.3mf").write_bytes(b"PK\x03\x04dummy-3mf")
    job_state: Dict[str, Any] = {
        "id": job_id,
        "scan_id": scan_id,
        "part_name": "Bracket Test",
        "cad_adapter": "solidcraft",
        "ai_provider": "external_agent",
        "model": "mcp",
        "status": status,
        "stage": "done" if status == "completed" else "generating_cad",
        "progress": 1.0 if status == "completed" else 0.5,
        "promoted": promoted,
        "created_at": "2026-12-27T12:00:00",
        "revision_count": 0,
        "output_scale": 1.0,
        "deviation": {"grade": grade, "p95_mm": 3.2 if grade == "FAIL" else 0.4},
        "printability": {
            "watertight": True,
            "printable": True,
            "extents_mm": {"x": extents[0], "y": extents[1], "z": extents[2]},
        },
        "log": [],
        "artifacts": [],
    }
    (job_dir / "job_state.json").write_text(json.dumps(job_state, indent=2), encoding="utf-8")
    cad_store._JOBS[job_id] = job_state
    return sdir, job_dir


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
    monkeypatch.setattr(server_mod, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_store, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_runners, "SCANS_DIR", tmp_path)
    cad_store._JOBS.clear()
    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        sid = client.post("/api/sessions", json={"name": "ConsentPromoteTest"}).json()["id"]
        yield client, sid, tmp_path
    cad_store._JOBS.clear()


def test_ai_rig_control_consent_priority_and_arm_flow(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, scans_dir = isolated_env

    # 1. Default off on fresh install
    st0 = client.get(f"/api/sessions/{sid}/active-vision/status")
    assert st0.status_code == 200
    assert st0.json()["env_enabled"] is False
    assert st0.json()["control_enabled"] is False
    assert st0.json()["control_source"] == "default_off"

    cad_st0 = client.get("/api/cad-agent/status")
    assert cad_st0.status_code == 200
    assert cad_st0.json()["ai_rig_control_enabled"] is False
    assert cad_st0.json()["ai_rig_control_source"] == "default_off"

    assert client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True},
    ).status_code == 403

    # 2. Strict validation on consent endpoint
    assert client.post(
        "/api/cad-agent/ai-rig-control-consent",
        json={"enabled": "yes", "acknowledged_risk": True},
    ).status_code == 400
    assert client.post(
        "/api/cad-agent/ai-rig-control-consent",
        json={"enabled": True, "acknowledged_risk": False},
    ).status_code == 400

    # 3. Grant UI consent -> persists, survives POST /config, allows arming
    r_on = client.post(
        "/api/cad-agent/ai-rig-control-consent",
        json={"enabled": True, "acknowledged_risk": True},
    )
    assert r_on.status_code == 200
    assert r_on.json()["ai_rig_control_enabled"] is True
    assert r_on.json()["ai_rig_control_source"] == "ui_consent"
    assert r_on.json()["config"]["allow_ai_rig_control"] is True

    # Config update must preserve allow_ai_rig_control
    r_cfg = client.post(
        "/api/cad-agent/config",
        json={"ai_provider": "external_agent", "cad_adapter": "solidcraft"},
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["ai_rig_control_enabled"] is True
    assert r_cfg.json()["ai_rig_control_source"] == "ui_consent"

    st_ui = client.get(f"/api/sessions/{sid}/active-vision/status").json()
    assert st_ui["env_enabled"] is True
    assert st_ui["control_enabled"] is True
    assert st_ui["control_source"] == "ui_consent"

    r_arm = client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True, "max_shots": 12},
    )
    assert r_arm.status_code == 200
    assert r_arm.json()["armed"] is True

    # 4. Hard env lock (=0) overrides UI consent for both API and consent toggle (409)
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "0")
    assert cad_adapters.ai_rig_control_source(scans_dir) == "env_disabled"
    assert client.post(
        "/api/cad-agent/ai-rig-control-consent",
        json={"enabled": True, "acknowledged_risk": True},
    ).status_code == 409
    assert client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True},
    ).status_code == 403
    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0},
    ).status_code == 403

    # 5. Env unset again -> revoke UI consent -> back to 403
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
    r_off = client.post(
        "/api/cad-agent/ai-rig-control-consent",
        json={"enabled": False, "acknowledged_risk": False},
    )
    assert r_off.status_code == 200
    assert r_off.json()["ai_rig_control_source"] == "default_off"
    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0},
    ).status_code == 403


def test_direct_cad_tool_bundle_honors_ui_consent_and_arm_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
    scans_dir = tmp_path / "scans"
    sdir = scans_dir / "sess_av_1"
    job_dir = sdir / "cad_job" / "cad_01"
    job_dir.mkdir(parents=True)
    mesh_path = _write_box_stl(sdir / "calibrated_part_mm.stl")
    (sdir / "session.json").write_text(json.dumps({"active_vision_armed": True}), encoding="utf-8")
    monkeypatch.setattr(cad_runners, "SCANS_DIR", scans_dir)

    av_names = {"active_vision_status", "capture_active_closeup", "overlay_cad_on_closeup"}

    # No UI consent -> omitted
    _, schemas_off = cad_runners._maybe_build_direct_cad_tool_bundle(
        job_dir=job_dir,
        eval_scan=mesh_path,
        cad_adapter="openscad",
        active_vision_session_id="sess_av_1",
        active_vision_armed=cad_runners._read_session_active_vision_armed(sdir),
        scans_dir=scans_dir,
    )
    assert schemas_off is not None
    assert av_names.isdisjoint({s["name"] for s in schemas_off})

    # Grant UI consent -> exposed when armed
    (scans_dir / "_cad_agent_config.json").write_text(
        json.dumps({"allow_ai_rig_control": True}),
        encoding="utf-8",
    )
    schemas_on, _ = cad_providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=job_dir,
        active_vision_session_id="sess_av_1",
        active_vision_armed=True,
        scans_dir=scans_dir,
    )
    assert av_names.issubset({s["name"] for s in schemas_on})

    # Hard env lock blocks even with UI consent + armed
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "0")
    schemas_locked, _ = cad_providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=job_dir,
        active_vision_session_id="sess_av_1",
        active_vision_armed=True,
        scans_dir=scans_dir,
    )
    assert av_names.isdisjoint({s["name"] for s in schemas_locked})

    # Unarmed session omits tools even with UI consent
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
    (sdir / "session.json").write_text(json.dumps({"active_vision_armed": False}), encoding="utf-8")
    assert cad_runners._read_session_active_vision_armed(sdir) is False


def test_manual_promote_replaces_cad_and_clears_stale_siblings(isolated_env) -> None:
    client, sid, scans_dir = isolated_env

    # Prior accepted job had .stl, .step, and .3mf in session output/
    sdir, _old_job_dir = _make_cad_job(
        scans_dir, sid, "cad_old_01", promoted=True, grade="PASS", with_step=True, with_3mf=True
    )
    out_dir = sdir / "output"
    _write_box_stl(out_dir / "rebuilt_cad_mm.stl", extents=(10.0, 10.0, 10.0))
    (out_dir / "rebuilt_cad_mm.step").write_text("OLD STEP", encoding="utf-8")
    (out_dir / "rebuilt_cad_mm.3mf").write_bytes(b"OLD-3MF")

    # New job was held by QA (promoted=False) and only produced .stl (no .step or .3mf)
    _, new_job_dir = _make_cad_job(
        scans_dir,
        sid,
        "cad_new_02",
        status="completed",
        promoted=False,
        grade="FAIL",
        extents=(30.0, 22.0, 16.0),
        with_step=False,
        with_3mf=False,
    )
    new_bytes = (new_job_dir / "rebuilt_cad_mm.stl").read_bytes()

    # Busy job must reject manual promote with 409
    _make_cad_job(scans_dir, sid, "cad_busy_03", status="running", promoted=False)
    assert client.post("/api/cad-agent/jobs/cad_busy_03/promote", json={}).status_code == 409

    # Symlinked STL must reject with 400
    _, sym_job_dir = _make_cad_job(scans_dir, sid, "cad_sym_04", status="completed", promoted=False)
    sym_stl = sym_job_dir / "rebuilt_cad_mm.stl"
    target_outside = scans_dir / "outside.stl"
    _write_box_stl(target_outside)
    sym_stl.unlink()
    os.symlink(target_outside, sym_stl)
    assert client.post("/api/cad-agent/jobs/cad_sym_04/promote", json={}).status_code == 400

    # Manual promote succeeds, replaces STL, clears stale .step/.3mf, updates session.json
    resp = client.post("/api/cad-agent/jobs/cad_new_02/promote", json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["promoted"] is True
    assert body["manual_promoted"] is True
    assert set(body["removed_stale_files"]) == {"rebuilt_cad_mm.step", "rebuilt_cad_mm.3mf"}

    assert (out_dir / "rebuilt_cad_mm.stl").read_bytes() == new_bytes
    assert not (out_dir / "rebuilt_cad_mm.step").exists()
    assert not (out_dir / "rebuilt_cad_mm.3mf").exists()

    sdata = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert sdata["cad_rebuild"]["job_id"] == "cad_new_02"
    assert sdata["cad_rebuild"]["promoted"] is True
    assert sdata["cad_rebuild"]["manual_promoted"] is True
    assert sdata["last_cad_attempt"]["job_id"] == "cad_new_02"


def test_auto_promote_and_mcp_submit_prune_stale_siblings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cad_runners, "SCANS_DIR", tmp_path)
    sdir, job_dir = _make_cad_job(
        tmp_path, "sess_prune", "cad_p1", promoted=False, grade="PASS", with_step=True, with_3mf=False
    )
    out_dir = sdir / "output"
    (out_dir / "rebuilt_cad_mm.step").write_text("OLD STEP", encoding="utf-8")
    (out_dir / "rebuilt_cad_mm.3mf").write_bytes(b"OLD-3MF")
    (out_dir / "preview.stl").write_bytes(b"OLD-PREVIEW")

    promoted_extra, removed_stale = cad_runners.promote_cad_job_artifacts(
        job_dir, out_dir, job_dir / "rebuilt_cad_mm.stl"
    )
    assert list(promoted_extra.keys()) == ["rebuilt_cad_mm.step"]
    assert set(removed_stale) == {"rebuilt_cad_mm.3mf", "preview.stl"}
    assert (out_dir / "rebuilt_cad_mm.step").read_text(encoding="utf-8").startswith("ISO-10303-21")
    assert not (out_dir / "rebuilt_cad_mm.3mf").exists()
    assert not (out_dir / "preview.stl").exists()

    # Verify MCP submit_cad_result also clears stale siblings when absent
    sdir2 = tmp_path / "sess_mcp"
    out2 = sdir2 / "output"
    jdir2 = sdir2 / "cad_job" / "cad_mcp_1"
    out2.mkdir(parents=True)
    jdir2.mkdir(parents=True)
    scan_stl = _write_box_stl(out2 / "calibrated_part_mm.stl", extents=(20.0, 20.0, 20.0))
    cand_stl = _write_box_stl(jdir2 / "candidate.stl", extents=(20.0, 20.0, 20.0))
    (out2 / "rebuilt_cad_mm.step").write_text("STALE STEP", encoding="utf-8")
    (out2 / "rebuilt_cad_mm.3mf").write_bytes(b"STALE 3MF")
    (sdir2 / "session.json").write_text(json.dumps({"id": "sess_mcp", "name": "MCP"}), encoding="utf-8")
    (jdir2 / "job_state.json").write_text(
        json.dumps(
            {
                "id": "cad_mcp_1",
                "scan_id": "sess_mcp",
                "part_name": "MCP Box",
                "cad_adapter": "solidcraft",
                "revision_count": 0,
                "artifacts": [],
                "log": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORBITSCAN_SCANS_DIR", str(tmp_path))
    monkeypatch.setattr(
        mcp_mesh_tools,
        "compare_cad_to_scan",
        lambda *_a, **_kw: {"grade": "PASS", "p95_mm": 0.2, "max_mm": 0.4},
    )
    monkeypatch.setattr(
        mcp_mesh_tools,
        "qa_printability",
        lambda *_a, **_kw: {"watertight": True, "printable": True, "extents_mm": {"x": 20, "y": 20, "z": 20}},
    )
    monkeypatch.setattr(mcp_mesh_tools, "render_comparison_views", lambda *_a, **_kw: None)
    _ = scan_stl
    res = mcp_mesh_tools.submit_cad_result("cad_mcp_1", str(cand_stl), agent_name="test-agent")
    assert res["ok"] is True
    assert res["promoted"] is True
    assert not (out2 / "rebuilt_cad_mm.step").exists()
    assert not (out2 / "rebuilt_cad_mm.3mf").exists()


def test_auth_matrix_coverage_and_frontend_elements() -> None:
    _, missing, orphans = auth_matrix.audit_app_route_coverage(server_mod.app)
    assert missing == []
    assert orphans == []
    assert auth_matrix.policy_tier_for_request("/api/cad-agent/ai-rig-control-consent", "POST") == auth_matrix.TIER_MASTER
    assert (
        auth_matrix.policy_tier_for_request("/api/cad-agent/jobs/cad_123/promote", "POST")
        == auth_matrix.TIER_PAIRED_DEVICE_CAD_EXEC
    )

    repo_root = Path(__file__).resolve().parent.parent
    html = (repo_root / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (repo_root / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
    for elem_id in (
        "cadAiRigConsentCard",
        "cadAiRigConsentBadge",
        "btnToggleAiRigConsent",
        "cadActiveVisionBar",
        "avStatusBadge",
        "avShotBudgetText",
        "avShotBudgetFill",
        "btnToggleActiveVisionArm",
        "avMaxShotsSelect",
        "btnAvAddShots6",
        "btnAvAddShots12",
        "btnAiRigAddShots",
        "btnAutopilotAddShots",
        "btnAvResetShots",
        "cadManualPromoteBar",
        "btnCadManualPromote",
    ):
        assert f'id="{elem_id}"' in html, f"Missing element id={elem_id} in frontend/index.html"
    assert "/api/cad-agent/ai-rig-control-consent" in js
    assert "/active-vision/arm" in js
    assert "/active-vision/budget" in js
    assert "/promote" in js
    assert '"Content-Type": "application/json"' in js


def test_manual_promote_rejects_intra_scans_symlinks_corrupt_stl_and_recovers_failed_draft(
    isolated_env,
) -> None:
    client, sid, scans_dir = isolated_env
    sdir, job_dir = _make_cad_job(
        scans_dir, sid, "cad_safe_01", status="failed", promoted=False, grade="FAIL", with_step=False
    )
    job_state = cad_store._JOBS["cad_safe_01"]
    job_state["promoted"] = None
    (job_dir / "job_state.json").write_text(json.dumps(job_state, indent=2), encoding="utf-8")

    # 1. Intra-SCANS_DIR symlink at output/rebuilt_cad_mm.step -> ../session.json must return 400 and leave target intact
    out_dir = sdir / "output"
    session_json_path = sdir / "session.json"
    orig_session_bytes = session_json_path.read_bytes()
    sym_step = out_dir / "rebuilt_cad_mm.step"
    os.symlink(session_json_path, sym_step)
    assert client.post("/api/cad-agent/jobs/cad_safe_01/promote", json={}).status_code == 400
    assert session_json_path.read_bytes() == orig_session_bytes
    assert not (out_dir / "rebuilt_cad_mm.stl").exists()
    sym_step.unlink()

    # 2. Intra-SCANS_DIR symlink at output/rebuilt_cad_mm.stl -> other session file must return 400 and leave target intact
    other_file = scans_dir / "other_session_keep.stl"
    _write_box_stl(other_file, extents=(11.0, 11.0, 11.0))
    other_bytes = other_file.read_bytes()
    sym_out_stl = out_dir / "rebuilt_cad_mm.stl"
    sym_out_stl.unlink(missing_ok=True)
    os.symlink(other_file, sym_out_stl)
    assert client.post("/api/cad-agent/jobs/cad_safe_01/promote", json={}).status_code == 400
    assert other_file.read_bytes() == other_bytes
    sym_out_stl.unlink()

    # 3. Intermediate sdir/cad_job symlink into another session inside SCANS_DIR must return 400
    sdir_other, _ = _make_cad_job(scans_dir, "sess_other_link", "cad_link_target", status="completed", promoted=False)
    sdir_mid = scans_dir / "sess_mid_sym"
    sdir_mid.mkdir(parents=True)
    (sdir_mid / "session.json").write_text(json.dumps({"id": "sess_mid_sym"}), encoding="utf-8")
    os.symlink(sdir_other / "cad_job", sdir_mid / "cad_job")
    mid_state = dict(cad_store._JOBS["cad_link_target"], id="cad_mid_01", scan_id="sess_mid_sym")
    cad_store._JOBS["cad_mid_01"] = mid_state
    assert client.post("/api/cad-agent/jobs/cad_mid_01/promote", json={}).status_code == 400

    # 4. Corrupt STL returns 400 (never 500)
    _, corrupt_dir = _make_cad_job(scans_dir, sid, "cad_corrupt_01", status="completed", promoted=False)
    (corrupt_dir / "rebuilt_cad_mm.stl").write_bytes(b"not a valid stl file at all")
    assert client.post("/api/cad-agent/jobs/cad_corrupt_01/promote", json={}).status_code == 400

    # 5. Failed/timed-out job with valid draft STL promotes cleanly once symlinks are gone
    r_ok = client.post("/api/cad-agent/jobs/cad_safe_01/promote", json={})
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["promoted"] is True
    assert (out_dir / "rebuilt_cad_mm.stl").read_bytes() == (job_dir / "rebuilt_cad_mm.stl").read_bytes()
