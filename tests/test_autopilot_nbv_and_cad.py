# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Zero-Touch Autopilot (NBV mesh infill -> clean -> AI CAD -> quiet final ping) & headless button."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi import HTTPException
import pytest
import trimesh

import backend.active_vision_routes as av_routes
import backend.cad_agent as cad_agent
import backend.cad_agent.runners as cad_runners
import backend.cad_agent.store as cad_store
from backend import notifier
import backend.server as server


def _seed_session(
    scans_dir: Path,
    sid: str,
    *,
    auto_pipeline: Dict[str, Any] | None = None,
    active_vision_armed: bool = False,
    with_stl: bool = True,
) -> Path:
    sdir = scans_dir / sid
    (sdir / "frames").mkdir(parents=True, exist_ok=True)
    (sdir / "output").mkdir(parents=True, exist_ok=True)
    (sdir / "frames" / "f001.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    if with_stl:
        trimesh.creation.box((20, 20, 20)).export(sdir / "output" / "calibrated_part_mm.stl")
    doc: Dict[str, Any] = {
        "id": sid,
        "name": "Autopilot Part",
        "mat_preset": "standard",
        "printer_scale_factor": 1.0,
        "frames": [{"id": "f001", "filename": "f001.jpg", "analysis": {"verdict": "pass"}}],
        "reconstruction": {"status": "running", "progress": 0.05, "started_at": 1700000100.0, "log": []},
        "auto_pipeline": auto_pipeline or {"enabled": False},
        "active_vision_armed": active_vision_armed,
    }
    (sdir / "session.json").write_text(json.dumps(doc), encoding="utf-8")
    return sdir


def test_normalize_auto_pipeline_defaults_and_clamping() -> None:
    d = server._normalize_auto_pipeline(None)
    assert d["enabled"] is False
    assert d["ai_nbv_infill"] is False
    assert d["nbv_max_views"] == 6
    assert d["nbv_min_views_threshold"] == 2
    assert d["clean_mesh"] is True
    assert d["auto_cad"] is False
    assert d["cad_include_scan_photos"] is True
    assert d["cad_require_review"] is True
    assert d["quiet_until_final"] is False
    assert d["scan_recipe"] == "high"
    assert d["recon_detail"] == "full"

    c = server._normalize_auto_pipeline(
        {
            "enabled": True,
            "ai_nbv_infill": True,
            "nbv_max_views": 999,
            "nbv_min_views_threshold": -5,
            "clean_mesh": False,
            "auto_cad": True,
            "quiet_until_final": True,
            "scan_recipe": "invalid",
            "recon_detail": "raw",
        }
    )
    assert c["enabled"] is True
    assert c["nbv_max_views"] == 24
    assert c["nbv_min_views_threshold"] == 1
    assert c["clean_mesh"] is False
    assert c["auto_cad"] is True
    assert c["quiet_until_final"] is True
    assert c["scan_recipe"] == "high"
    assert c["recon_detail"] == "full"

    assert notifier.EVENT_TOGGLE_KEY["cad_ready"] == "notify_handoff"
    assert notifier.EVENT_TOGGLE_KEY["cad_failed"] == "notify_need_help"
    assert notifier.EVENT_SUBTITLE["cad_ready"] == "CAD Ready for Inspection"


def test_resolve_scan_mesh_prefer_cleaned_and_symlink_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cad_store, "SCANS_DIR", tmp_path)
    sid = "scan_clean_pref"
    sdir = _seed_session(tmp_path, sid, with_stl=True)
    cleaned = sdir / "output" / "print_ready_cad_mm.stl"
    trimesh.creation.box((20, 20, 20)).export(cleaned)

    _, raw_p, _ = cad_store._resolve_scan_mesh(sid, prefer_cleaned=False)
    assert raw_p.name == "calibrated_part_mm.stl"

    _, clean_p, _ = cad_store._resolve_scan_mesh(sid, prefer_cleaned=True)
    assert clean_p.name == "print_ready_cad_mm.stl"

    # Symlink refusal
    cleaned.unlink()
    cleaned.symlink_to(sdir / "output" / "calibrated_part_mm.stl")
    with pytest.raises(HTTPException):
        cad_store._resolve_scan_mesh(sid, prefer_cleaned=True)


def test_autopilot_quiet_until_final_cleans_and_hands_off_to_cad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(notifier, "SCANS_DIR", tmp_path)
    sid = "scan_quiet_cad"
    sdir = _seed_session(
        tmp_path,
        sid,
        auto_pipeline={
            "enabled": True,
            "ai_nbv_infill": False,
            "clean_mesh": True,
            "auto_cad": True,
            "quiet_until_final": True,
            "material": "PETG",
        },
    )

    events: List[Dict[str, Any]] = []
    cad_calls: List[Dict[str, Any]] = []
    clean_calls: List[Dict[str, Any]] = []

    async def _fake_notify(event_type, slug, title, body, **kwargs):
        events.append({"event_type": event_type, "slug": slug, "title": title, "body": body})
        return {"delivered": True}

    async def _fake_clean(session_id: str, input_name: str = "calibrated_part_mm.stl", **kwargs: Any):
        clean_calls.append({"session_id": session_id, "input_name": input_name})
        return {"ok": True, "download_url": f"/api/sessions/{session_id}/artifacts/print_ready_cad_mm.stl"}

    async def _fake_start_cad(payload: Dict[str, Any], *, triggered_by_autopilot: bool = False) -> Dict[str, Any]:
        cad_calls.append({**payload, "triggered_by_autopilot": triggered_by_autopilot})
        return {"ok": True, "job_id": "cad_ap_01", "job": {"id": "cad_ap_01", "status": "running"}}

    def _fake_colmap(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        out_obj = Path(args[1]) / "obj"
        out_obj.mkdir(parents=True, exist_ok=True)
        mp = out_obj / "model.obj"
        mp.write_text("# dummy\n", encoding="utf-8")
        return {"ok": True, "mesh_path": str(mp)}

    def _fake_cal(raw_obj: Path, out_dir: Path, **kwargs: Any) -> Dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        stl = out_dir / "calibrated_part_mm.stl"
        trimesh.creation.box((20, 20, 20)).export(stl)
        return {"calibrated": True, "dimensions_mm": {"x": 20, "y": 20, "z": 20}, "outputs": {"stl": str(stl)}}

    monkeypatch.setattr(notifier, "notify_event", _fake_notify)
    monkeypatch.setattr(server, "_clean_up_model", _fake_clean)
    monkeypatch.setattr(cad_agent, "start_cad_agent_job_internal", _fake_start_cad)
    monkeypatch.setattr(server, "run_colmap_metrology_pipeline", _fake_colmap)
    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_cal)

    server.hub.active_jobs[sid] = {
        "status": "running",
        "stage": "staging",
        "progress": 0.05,
        "started_at": 1700000100.0,
        "log": [],
    }
    doc = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=doc["frames"],
            engine="colmap",
            detail="medium",
            sensitivity="normal",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
        )
    )

    # Quiet mode suppressed intermediate recon_complete ping, cleaned mesh, and launched AI CAD with prefer_cleaned=True
    assert events == []
    assert len(clean_calls) == 1
    assert len(cad_calls) == 1
    assert cad_calls[0]["prefer_cleaned"] is True
    assert cad_calls[0]["triggered_by_autopilot"] is True
    saved = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert saved["autopilot_state"]["stage"] == "cad_running"
    assert saved["autopilot_result"]["cad_job_id"] == "cad_ap_01"


def test_autopilot_nbv_runs_once_and_skips_when_disarmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(notifier, "SCANS_DIR", tmp_path)
    sid = "scan_nbv_once"
    sdir = _seed_session(
        tmp_path,
        sid,
        auto_pipeline={
            "enabled": True,
            "ai_nbv_infill": True,
            "nbv_max_views": 4,
            "clean_mesh": False,
            "auto_cad": False,
            "quiet_until_final": True,
        },
        active_vision_armed=True,
    )

    nbv_calls: List[Dict[str, Any]] = []
    relaunch_calls: List[Dict[str, Any]] = []
    events: List[str] = []

    async def _fake_nbv(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        nbv_calls.append({"session_id": session_id, "payload": payload})
        return {"ok": True, "captured_count": 3}

    async def _fake_launch(session_id: str, payload: Dict[str, Any], *, is_nbv_rebuild: bool = False) -> Dict[str, Any]:
        relaunch_calls.append({"session_id": session_id, "payload": payload, "is_nbv_rebuild": is_nbv_rebuild})
        return {"status": "queued"}

    async def _fake_notify(event_type, *args, **kwargs):
        events.append(event_type)
        return {"delivered": True}

    def _fake_colmap(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        out_obj = Path(args[1]) / "obj"
        out_obj.mkdir(parents=True, exist_ok=True)
        mp = out_obj / "model.obj"
        mp.write_text("# dummy\n", encoding="utf-8")
        return {"ok": True, "mesh_path": str(mp)}

    def _fake_cal(raw_obj: Path, out_dir: Path, **kwargs: Any) -> Dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        stl = out_dir / "calibrated_part_mm.stl"
        trimesh.creation.box((20, 20, 20)).export(stl)
        return {"calibrated": True, "dimensions_mm": {"x": 20, "y": 20, "z": 20}, "outputs": {"stl": str(stl)}}

    monkeypatch.setattr(av_routes, "is_ai_rig_control_enabled", lambda: True)
    monkeypatch.setattr(av_routes, "execute_active_vision_nbv", _fake_nbv)
    monkeypatch.setattr(server, "_launch_reconstruction_job", _fake_launch)
    monkeypatch.setattr(notifier, "notify_event", _fake_notify)
    monkeypatch.setattr(server, "run_colmap_metrology_pipeline", _fake_colmap)
    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_cal)
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "_stop_requested", False)
    monkeypatch.setattr(server.hub, "connected_devices", lambda _sid: [{"device_name": "iPhone"}])

    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.05, "started_at": 1.0, "log": []}
    doc = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    # Pass 1 triggers NBV once and schedules single is_nbv_rebuild=True follow-up
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=doc["frames"],
            engine="colmap",
            detail="medium",
            sensitivity="normal",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            is_nbv_rebuild=False,
        )
    )
    assert len(nbv_calls) == 1
    assert len(relaunch_calls) == 1
    assert relaunch_calls[0]["is_nbv_rebuild"] is True

    # Follow-up rebuild skips NBV (no infinite loop!) and emits single final handoff ping
    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.05, "started_at": 2.0, "log": []}
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=doc["frames"],
            engine="colmap",
            detail="medium",
            sensitivity="normal",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            is_nbv_rebuild=True,
        )
    )
    assert len(nbv_calls) == 1
    assert events == ["handoff"]

    # Disarmed session safely skips NBV without crashing
    doc["active_vision_armed"] = False
    (sdir / "session.json").write_text(json.dumps(doc), encoding="utf-8")
    events.clear()
    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.05, "started_at": 3.0, "log": []}
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=doc["frames"],
            engine="colmap",
            detail="medium",
            sensitivity="normal",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            is_nbv_rebuild=False,
        )
    )
    assert len(nbv_calls) == 1
    saved = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert saved["autopilot_result"]["nbv_infill"]["skipped_reason"] == "session_not_armed"


def test_headless_physical_rig_button_starts_autoscan_only_without_studio_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    sid = "scan_headless_btn"
    _seed_session(
        tmp_path,
        sid,
        auto_pipeline={"enabled": True, "scan_recipe": "fast", "recon_detail": "medium"},
    )
    server._set_open_project_id(sid)
    server.hub.auto_scans.clear()
    server.hub.clients.clear()

    calls: List[Dict[str, Any]] = []

    async def _fake_start_auto(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        calls.append({"session_id": session_id, "payload": payload})
        return {"status": "running"}

    monkeypatch.setattr(server, "start_auto_scan", _fake_start_auto)

    # 1. No studio client -> handled headlessly by server
    ev1 = {"action": "start_scan", "seq": 1, "source": "physical_button"}
    asyncio.run(server.hub._on_rig_button_event(ev1))
    assert ev1.get("handled_by_server") is True
    assert ev1.get("handled_action") == "start_scan"
    assert len(calls) == 1
    assert calls[0]["session_id"] == sid
    assert calls[0]["payload"]["elevation_angles"] == [18.0, 50.0]
    assert calls[0]["payload"]["detail"] == "medium"

    # The number of photos set in the menu of the rig counts more than the recipe of the project
    asyncio.run(server.hub._on_rig_button_event({"action": "start_scan", "seq": 2, "photos": 96}))
    assert calls[1]["payload"]["elevation_angles"] == [18.0, 34.0, 50.0, 65.0]
    assert calls[1]["payload"]["shots_per_ring"] == 24
    assert calls[1]["payload"]["detail"] == "medium"
    calls.clear()

    # 2. Studio client connected -> defers cleanly to browser tab
    server.hub.clients[sid] = {object(): {"role": "studio"}}
    ev2 = {"action": "start_scan", "seq": 3, "source": "physical_button", "photos": 36}
    asyncio.run(server.hub._on_rig_button_event(ev2))
    assert ev2.get("handled_by_server") is None
    assert ev2["scan_plan"] == {"elevation_angles": [18.0, 50.0], "shots_per_ring": 18}
    assert calls == []


def test_autopilot_audit_regressions_symlinks_and_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    monkeypatch.setattr(cad_store, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_runners, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)

    # 1a. _resolve_scan_mesh refuses symlinked SCANS_DIR / sid
    target_dir = _seed_session(outside_dir, "real_scan", with_stl=True)
    link_sdir = scans_dir / "scan_symlink_dir"
    link_sdir.symlink_to(target_dir)
    with pytest.raises(HTTPException) as exc_dir:
        cad_store._resolve_scan_mesh("scan_symlink_dir")
    assert exc_dir.value.status_code == 400

    # 1b. _resolve_scan_mesh refuses symlinked recon_raw in fallback branch (no mesh in output/)
    sdir_raw = _seed_session(scans_dir, "scan_symlink_raw", with_stl=False)
    outside_recon = outside_dir / "recon_raw"
    outside_recon.mkdir()
    trimesh.creation.box((10, 10, 10)).export(outside_recon / "part.stl")
    (sdir_raw / "recon_raw").symlink_to(outside_recon)
    with pytest.raises(HTTPException) as exc_raw:
        cad_store._resolve_scan_mesh("scan_symlink_raw")
    assert exc_raw.value.status_code == 400

    # 2. _on_rig_button_event skips headless start_scan during active recon or stitch
    sid_btn = "scan_btn_guard"
    _seed_session(scans_dir, sid_btn, auto_pipeline={"enabled": True, "scan_recipe": "fast"})
    server._set_open_project_id(sid_btn)
    server.hub.auto_scans.clear()
    server.hub.clients.clear()
    server.hub.active_jobs.clear()
    server.hub.active_stitches.clear()

    calls: List[Dict[str, Any]] = []

    async def _fake_start_auto(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        calls.append({"session_id": session_id, "payload": payload})
        return {"status": "running"}

    monkeypatch.setattr(server, "start_auto_scan", _fake_start_auto)

    server.hub.active_jobs[sid_btn] = {"status": "running"}
    ev_recon = {"action": "start_scan", "seq": 10, "source": "physical_button"}
    asyncio.run(server.hub._on_rig_button_event(ev_recon))
    assert ev_recon.get("handled_by_server") is None
    assert calls == []

    server.hub.active_jobs.clear()
    server.hub.active_stitches.append(sid_btn)
    ev_stitch = {"action": "start_scan", "seq": 11, "source": "physical_button"}
    asyncio.run(server.hub._on_rig_button_event(ev_stitch))
    assert ev_stitch.get("handled_by_server") is None
    assert calls == []
    server.hub.active_stitches.clear()

    # 3a. _sync_autopilot_cad_outcome refuses symlinked session.json without writing target
    sdir_sync_bad = scans_dir / "scan_sync_symlink"
    sdir_sync_bad.mkdir()
    outside_meta = outside_dir / "session.json"
    outside_meta.write_text(json.dumps({"id": "outside"}), encoding="utf-8")
    (sdir_sync_bad / "session.json").symlink_to(outside_meta)
    cad_runners._sync_autopilot_cad_outcome(
        sdir_sync_bad,
        {"id": "cad_01", "status": "completed", "triggered_by_autopilot": True},
        stage="cad_ready",
        message="Done",
    )
    assert json.loads(outside_meta.read_text(encoding="utf-8")) == {"id": "outside"}

    # 3b. _sync_autopilot_cad_outcome updates autopilot_state on a valid session dir
    sdir_sync_ok = _seed_session(scans_dir, "scan_sync_ok")
    cad_runners._sync_autopilot_cad_outcome(
        sdir_sync_ok,
        {"id": "cad_02", "status": "completed", "triggered_by_autopilot": True},
        stage="cad_ready",
        message="Ready for inspection",
    )
    saved = json.loads((sdir_sync_ok / "session.json").read_text(encoding="utf-8"))
    assert saved["autopilot_state"]["stage"] == "cad_ready"
    assert saved["autopilot_state"]["message"] == "Ready for inspection"
    assert saved["autopilot_state"]["cad_job_id"] == "cad_02"
    assert saved["autopilot_state"]["cad_job_status"] == "completed"


def test_get_session_normalizes_legacy_auto_pipeline_without_mutating_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    sid = "scan_legacy_auto_pl"
    legacy_ap = {
        "dry_run": False,
        "enabled": False,
        "extension_id": "",
        "fields": {},
        "material": "PETG",
        "notes": "",
        "pipeline_id": "",
    }
    sdir = _seed_session(tmp_path, sid, auto_pipeline=legacy_ap, with_stl=False)
    meta_path = sdir / "session.json"
    raw_before = meta_path.read_text(encoding="utf-8")
    mtime_before = meta_path.stat().st_mtime_ns

    res = asyncio.run(server.get_session(sid))
    ap = res["auto_pipeline"]
    assert ap["ai_nbv_infill"] is False
    assert ap["nbv_max_views"] == 6
    assert ap["nbv_min_views_threshold"] == 2
    assert ap["clean_mesh"] is True
    assert ap["auto_cad"] is False
    assert ap["cad_include_scan_photos"] is True
    assert ap["cad_require_review"] is True
    assert ap["quiet_until_final"] is False
    assert ap["scan_recipe"] == "high"
    assert ap["recon_detail"] == "full"
    # Legacy keys preserved
    assert ap["material"] == "PETG"
    assert ap["enabled"] is False
    # Zero disk mutation
    assert meta_path.read_text(encoding="utf-8") == raw_before
    assert meta_path.stat().st_mtime_ns == mtime_before


def test_autoscan_extreme_multi_preserves_preset_and_guards_unguarded_raw(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 8192.0})
    sid = "scan_extreme_raw"
    _seed_session(tmp_path, sid, with_stl=False)

    # 1. Valid extreme_multi preset preserved so W3-E uses preset's max_image_dim=4032 (capped to 3600 on 16 GB)
    p_extreme = server._build_autoscan_recon_payload(
        {"detail": "raw", "preset": "extreme_multi", "cpu_mode": "balanced"},
        recon_detail="raw",
        scan_pass=1,
    )
    assert p_extreme["preset"] == "extreme_multi"
    assert p_extreme["detail"] == "raw"
    assert p_extreme["scan_pass"] == 1

    # 2. Unguarded detail='raw' without a preset safely falls back to 'full' on <= 16.5 GB hosts
    p_raw_no_preset = server._build_autoscan_recon_payload(
        {"detail": "raw", "preset": None, "cpu_mode": "balanced"},
        recon_detail="raw",
        scan_pass=1,
    )
    assert "preset" not in p_raw_no_preset
    assert p_raw_no_preset["detail"] == "full"

    # 3. On > 16.5 GB hosts, detail='raw' without a preset is preserved
    monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 32768.0, "ram_available_mb": 20000.0})
    p_raw_32gb = server._build_autoscan_recon_payload(
        {"detail": "raw", "preset": None, "cpu_mode": "balanced"},
        recon_detail="raw",
    )
    assert p_raw_32gb["detail"] == "raw"

    # 4. start_auto_scan persists validated preset in state (and drops unknown preset)
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "led_sequence_supported", False)
    monkeypatch.setattr(server.hub, "connected_devices", lambda _sid: [{"device_name": "iPhone"}])
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()

    async def _noop_loop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(server, "_run_auto_scan_loop", _noop_loop)
    st = asyncio.run(
        server.start_auto_scan(
            sid,
            {
                "elevation_angles": [18.0, 34.0, 50.0, 65.0],
                "shots_per_ring": 24,
                "detail": "raw",
                "preset": "extreme_multi",
                "auto_reconstruct": True,
                "dry_run": True,
            },
        )
    )
    assert st["preset"] == "extreme_multi"
    assert st["detail"] == "raw"
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()


def test_blurbg_full_2400_ui_preset_nbv_1x_and_stop_rebuild_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient

    import backend.cad_agent.routes as cad_routes
    import backend.cad_agent.store as cad_store
    import backend.mcp_mesh_tools as mcp_tools
    from backend.recon_engine.contracts import EngineCapabilities

    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_store, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_routes, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(mcp_tools, "_mcp_scans_dir", lambda: tmp_path)
    monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9000.0})

    # 1. Blur-BG + detail='full' caps max_image_dim=2400 on 16 GB even with preset='extreme_multi'
    sid = "scan_blurbg_2400"
    sdir = tmp_path / sid
    fdir = sdir / "frames"
    fdir.mkdir(parents=True)
    frames = []
    for i in range(12):
        fname = f"f{i:02d}.jpg"
        (fdir / fname).write_bytes(b"\xff\xd8\xff\xd9")
        frames.append({
            "id": f"f{i}",
            "filename": fname,
            "rig_pose": {"turntable_deg": float(i * 30), "arm_deg": 18.0 if i < 6 else 50.0},
            "analysis": {"verdict": "pass", "pose": {"detected_markers": 8, "pose_valid": True}},
        })
    sess = {
        "id": sid,
        "name": "BlurBG Test",
        "mat_preset": "xl_450",
        "frames": frames,
        "auto_pipeline": {
            "enabled": True,
            "ai_nbv_infill": True,
            "nbv_max_views": 4,
            "clean_mesh": False,
            "auto_cad": False,
        },
        "active_vision_armed": True,
    }
    (sdir / "session.json").write_text(json.dumps(sess), encoding="utf-8")

    async def _fake_probe() -> EngineCapabilities:
        return EngineCapabilities(ready=True, abi=2, vision_masking=True, custom_detail_supported=True)

    def _fake_submit(**kwargs: Any) -> Any:
        class _Dummy:
            def add_done_callback(self, _cb: Any) -> None:
                pass
        return _Dummy()

    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *_a, **_kw: None)
    monkeypatch.setattr(server.hub, "probe_swift_engine_capabilities", _fake_probe)
    monkeypatch.setattr(server.hub, "broadcast", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(server.heavy_job_runner, "submit", _fake_submit)
    server.hub.active_jobs.clear()
    job_recon = asyncio.run(
        server._launch_reconstruction_job(
            sid,
            {"preset": "extreme_multi", "detail": "full"},
            preloaded_data=sess,
        )
    )
    assert job_recon["background_blur_mask"] is True
    assert job_recon["detail"] == "full"
    assert job_recon["max_image_dim"] == 2400

    # 2. Autopilot NBV passes prefer_closeup_zoom=1.0
    nbv_payloads: List[Dict[str, Any]] = []

    async def _fake_nbv(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        nbv_payloads.append(dict(payload))
        return {"ok": True, "captured_count": 0}

    monkeypatch.setattr(av_routes, "is_ai_rig_control_enabled", lambda: True)
    monkeypatch.setattr(av_routes, "execute_active_vision_nbv", _fake_nbv)
    monkeypatch.setattr(server, "_launch_reconstruction_job", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(notifier, "notify_event", lambda *_a, **_kw: asyncio.sleep(0, result={"delivered": True}))
    monkeypatch.setattr(
        server,
        "run_colmap_metrology_pipeline",
        lambda *args, **kwargs: (
            (Path(args[1]) / "obj").mkdir(parents=True, exist_ok=True),
            (Path(args[1]) / "obj" / "model.obj").write_text("# d\n", encoding="utf-8"),
            {"ok": True, "mesh_path": str(Path(args[1]) / "obj" / "model.obj")},
        )[-1],
    )
    monkeypatch.setattr(
        server,
        "calibrate_and_export_mesh",
        lambda raw_obj, out_dir, **kwargs: (
            out_dir.mkdir(parents=True, exist_ok=True),
            trimesh.creation.box((20, 20, 20)).export(out_dir / "calibrated_part_mm.stl"),
            {"calibrated": True, "dimensions_mm": {"x": 20, "y": 20, "z": 20}, "outputs": {"stl": str(out_dir / "calibrated_part_mm.stl")}},
        )[-1],
    )
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "_stop_requested", False)
    monkeypatch.setattr(server.hub, "connected_devices", lambda _sid: [{"device_name": "iPhone"}])
    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.05, "started_at": 1.0, "log": []}
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames[:6],
            engine="colmap",
            detail="medium",
            sensitivity="normal",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
        )
    )
    assert len(nbv_payloads) == 1
    assert nbv_payloads[0]["prefer_closeup_zoom"] == 1.0

    # 3. POST /api/cad-agent/jobs/{id}/cancel cancels immediately & MCP writes reject cancelled jobs
    jid = "cad_cancel_test_01"
    job_dir = sdir / "cad_job" / jid
    job_dir.mkdir(parents=True, exist_ok=True)
    cad_job = {
        "id": jid,
        "scan_id": sid,
        "status": "running",
        "stage": "executing_cad",
        "process_alive": True,
        "log": [],
    }
    cad_store._JOBS[jid] = cad_job
    cad_store._save_job_state(job_dir, cad_job)
    fake_cancelled = {"called": False}

    class _FakeTask:
        def done(self) -> bool:
            return False

        def cancel(self) -> None:
            fake_cancelled["called"] = True

    cad_store._JOB_TASKS[jid] = _FakeTask()  # type: ignore[assignment]
    try:
        with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
            res = client.post(
                f"/api/cad-agent/jobs/{jid}/cancel",
                headers={"Content-Type": "application/json"},
                json={},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["job"]["status"] == "cancelled"
            assert body["job"]["stage"] == "cancelled"
            assert body["job"]["process_alive"] is False
            assert fake_cancelled["called"] is True
    finally:
        cad_store._JOB_TASKS.pop(jid, None)
        cad_store._JOBS.pop(jid, None)

    with pytest.raises(RuntimeError, match="cancelled"):
        mcp_tools.report_cad_progress(jid, "late update", stage="executing_cad", progress=0.8)
    dummy_stl = job_dir / "late.stl"
    trimesh.creation.box((10, 10, 10)).export(dummy_stl)
    with pytest.raises(RuntimeError, match="cancelled"):
        mcp_tools.submit_cad_result(jid, str(dummy_stl))

    # 3b. Terminal jobs are safe no-ops and t3 CLI is gated by ORBITSCAN_ALLOW_CAD_CODE_EXEC
    av_stop_calls: List[str] = []
    t3_find_calls: List[str] = []

    class _FakeHub:
        async def emergency_stop_rig(self, attempts: int = 3, session_id: str = "") -> None:
            av_stop_calls.append(session_id)

    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
    monkeypatch.setattr(cad_routes, "is_cad_code_exec_enabled", lambda: False)
    monkeypatch.setattr(cad_routes, "_find_t3_bin", lambda: (t3_find_calls.append("called"), "/usr/bin/t3")[1])
    monkeypatch.setattr(av_routes, "get_busy_session", lambda: sid)
    monkeypatch.setitem(av_routes._CTX, "get_hub", lambda: _FakeHub())

    done_jid = "cad_done_noop_01"
    done_job = {
        "id": done_jid,
        "scan_id": sid,
        "status": "completed",
        "stage": "done",
        "thread_id": "thread-valid-01",
        "process_alive": False,
        "log": [],
    }
    cad_store._JOBS[done_jid] = done_job
    try:
        with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
            res_done = client.post(
                f"/api/cad-agent/jobs/{done_jid}/cancel",
                headers={"Content-Type": "application/json"},
                json={},
            )
            assert res_done.status_code == 200, res_done.text
            assert res_done.json()["job"]["status"] == "completed"
            assert not done_job.get("cancel_requested")
            assert av_stop_calls == []
            assert t3_find_calls == []
    finally:
        cad_store._JOBS.pop(done_jid, None)

    gated_jid = "cad_exec_gated_01"
    gated_dir = sdir / "cad_job" / gated_jid
    gated_dir.mkdir(parents=True, exist_ok=True)
    gated_job = {
        "id": gated_jid,
        "scan_id": sid,
        "status": "running",
        "stage": "executing_cad",
        "thread_id": "thread-valid-02",
        "process_alive": False,
        "log": [],
    }
    cad_store._JOBS[gated_jid] = gated_job
    cad_store._save_job_state(gated_dir, gated_job)
    try:
        with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
            res_gated = client.post(
                f"/api/cad-agent/jobs/{gated_jid}/cancel",
                headers={"Content-Type": "application/json"},
                json={},
            )
            assert res_gated.status_code == 200, res_gated.text
            assert res_gated.json()["job"]["status"] == "cancelled"
            assert av_stop_calls == [sid]
            assert t3_find_calls == []
    finally:
        cad_store._JOBS.pop(gated_jid, None)

    # 4. Frontend handleCadNextAction sends Content-Type: application/json on /cancel
    app_js = (Path(__file__).resolve().parents[1] / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
    idx = app_js.index("async function handleCadNextAction")
    snippet = app_js[idx : idx + 700]
    assert 'headers: { "Content-Type": "application/json" }' in snippet
    assert "body: JSON.stringify({})" in snippet


def test_auto_scan_focus_phone_on_platter_wait_skip_and_preserve_manual(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = "scan_auto_focus_platter"
    sent: List[Dict[str, Any]] = []
    messages: List[str] = []
    state: Dict[str, Any] = {"stop_requested": False, "message": ""}

    async def _push() -> None:
        messages.append(state["message"])

    async def _fake_broadcast(session_id: str, msg: Dict[str, Any], roles: Any = None) -> None:
        sent.append({"session_id": session_id, "msg": msg, "roles": set(roles or ())})
        # Simulate phone sending focus_complete right after receiving platter command
        if msg.get("type") == "set_focus" and msg.get("focus_position") == "platter":
            ev = server.hub.focus_waiters.get(session_id)
            if ev is not None:
                for m in server.hub.clients.get(session_id, {}).values():
                    m["focus_locked"] = True
                    m["focus_source"] = "platter"
                    m["focus_position"] = 0.56
                ev.set()

    monkeypatch.setattr(server.hub, "broadcast", _fake_broadcast)
    monkeypatch.setattr(server.hub.rig, "_stop_requested", False)

    # 1. Phone reports focus_supported=True -> broadcasts platter, waits for focus_complete, locks 0.56
    fake_ws = object()
    monkeypatch.setattr(
        server.hub,
        "clients",
        {sid: {fake_ws: {"role": "single", "focus_supported": True, "focus_locked": False, "focus_source": "auto"}}},
    )
    pos = asyncio.run(server._focus_phone_on_platter(sid, state, _push, timeout_s=1.0, dry_run=False))
    assert pos == pytest.approx(0.56)
    assert sent[-1]["msg"] == {"type": "set_focus", "focus_position": "platter"}
    assert sent[-1]["roles"] == {"single"}
    assert sid not in server.hub.focus_waiters
    assert any("Platter focus locked (0.56)" in m for m in messages)

    # 2. Legacy phone without focus_supported -> sends command without waiting/creating waiter
    sent.clear()
    messages.clear()
    monkeypatch.setattr(server.hub, "clients", {sid: {fake_ws: {"role": "single"}}})
    asyncio.run(server._focus_phone_on_platter(sid, state, _push, timeout_s=1.0, dry_run=False))
    assert sent[-1]["msg"] == {"type": "set_focus", "focus_position": "platter"}
    assert messages == []

    # 3. Explicit manual/point lock is preserved without overwriting
    for src in ("manual", "point"):
        sent.clear()
        monkeypatch.setattr(
            server.hub,
            "clients",
            {
                sid: {
                    fake_ws: {
                        "role": "single",
                        "focus_supported": True,
                        "focus_locked": True,
                        "focus_source": src,
                        "focus_position": 0.44,
                    }
                }
            },
        )
        preserved = asyncio.run(server._focus_phone_on_platter(sid, state, _push, timeout_s=1.0, dry_run=False))
        assert preserved == pytest.approx(0.44)
        assert sent == []

    # 4. dry_run skips entirely
    assert asyncio.run(server._focus_phone_on_platter(sid, state, _push, timeout_s=1.0, dry_run=True)) is None
    assert sent == []


def test_autonomous_handoff_prompt_av_section_and_autopilot_arm_ui() -> None:
    root = Path(__file__).resolve().parents[1]
    runners_src = (root / "backend" / "cad_agent" / "runners.py").read_text(encoding="utf-8")
    assert "_format_active_vision_handoff_section(" in runners_src
    assert "_is_active_vision_enabled()" in runners_src
    assert "active_vision_enabled=_is_active_vision_enabled()" in runners_src
    assert "def _read_session_active_vision_max_shots(" in runners_src
    assert "max_shots=_read_session_active_vision_max_shots(sdir)" in runners_src
    assert "active_vision_max_shots=_read_session_active_vision_max_shots(sdir)" in runners_src
    assert "--out-md {job_dir / 'run' / 'review.md'}" in runners_src
    assert "IS allowed to use OrbitScan MCP for verification" in runners_src
    assert "work/review_*.png" in runners_src

    routes_src = (root / "backend" / "cad_agent" / "routes.py").read_text(encoding="utf-8")
    assert "--out-md {job_dir / 'run' / 'review.md'}" in routes_src
    assert "IS allowed to use OrbitScan MCP" in routes_src
    assert "work/review_*.png" in routes_src

    index_html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    for marker in (
        'id="autopilotRigArmBox"',
        'id="autopilotRigArmBadge"',
        'id="autopilotRigArmHint"',
        'id="btnAutopilotOpenSettings"',
        'id="btnAutopilotArmRig"',
    ):
        assert marker in index_html

    app_js = (root / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
    assert "renderAutopilotUI(currentSession);" in app_js
    assert '"Arm Rig Needed"' in app_js
    assert '"On · Rig Armed"' in app_js
    assert 'getElementById("btnAutopilotOpenSettings")?.addEventListener' in app_js
    fn_start = app_js.index("function renderAutopilotUI(")
    fn_end = app_js.index("async function persistAutopilotSettings(")
    assert "innerHTML" not in app_js[fn_start:fn_end]

