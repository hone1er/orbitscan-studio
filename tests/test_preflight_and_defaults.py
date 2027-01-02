# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Pre-Flight Run Brief, Saved Studio Defaults, and Autopilot CAD forwarding."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
import trimesh

import backend.cad_agent as cad_agent
import backend.notifier as notifier
import backend.server as server


EXPECTED_DEFAULT_WORKFLOW_PREFS: Dict[str, Any] = {
    "default_next_step": "cad_agent",
    "auto_launch_next_step": False,
    "require_independent_review": True,
    "default_mat_preset": "standard",
    "default_material": "PETG",
    "default_support_material": "off",
    "default_checkpoints": {
        "scan_approval": False,
        "mesh_approval": False,
        "cad_approval": False,
        "print_approval": False,
    },
    "default_cad_goal": "exact_replica",
    "default_cad_feature_flags": [],
    "default_cad_include_scan_photos": True,
    "default_cad_scan_photo_count": 8,
    "default_surface_mode": "standard",
    "default_capture_profile": "standard_rear_1x",
    "default_autopilot_enabled": False,
    "default_autopilot_auto_cad": True,
    "default_autopilot_nbv_infill": False,
    "default_ai_prescan_setup": False,
    "skip_preflight_when_defaults_ready": False,
}


def test_workflow_preferences_defaults_roundtrip_clamping_and_strict_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    assert set(server.DEFAULT_WORKFLOW_PREFS.keys()) == set(EXPECTED_DEFAULT_WORKFLOW_PREFS.keys())
    assert len(server.DEFAULT_WORKFLOW_PREFS) == 18

    with TestClient(server.app) as client:
        r_get = client.get("/api/workflow/preferences")
        assert r_get.status_code == 200
        assert r_get.json() == EXPECTED_DEFAULT_WORKFLOW_PREFS

        # Full round-trip update (including case-insensitive material and duplicate feature flags)
        update_payload = {
            "default_next_step": "pipeline:pipe_smoke",
            "auto_launch_next_step": True,
            "require_independent_review": False,
            "default_mat_preset": "xl_450",
            "default_material": "petg-cf",
            "default_support_material": "pla",
            "default_checkpoints": {"cad_approval": True, "scan_approval": True},
            "default_cad_goal": "functional_replacement",
            "default_cad_feature_flags": [
                "keep_vents_louvers",
                "flat_base_for_printing",
                "keep_vents_louvers",
            ],
            "default_cad_include_scan_photos": False,
            "default_cad_scan_photo_count": 12,
            "default_surface_mode": "smooth_plastic",
            "default_capture_profile": "two_pass_lidar_macro",
            "default_autopilot_enabled": True,
            "default_autopilot_auto_cad": False,
            "default_autopilot_nbv_infill": True,
            "default_ai_prescan_setup": True,
            "skip_preflight_when_defaults_ready": True,
        }
        r_post = client.post("/api/workflow/preferences", json=update_payload)
        assert r_post.status_code == 200, r_post.text
        saved = r_post.json()
        assert saved["default_next_step"] == "pipeline:pipe_smoke"
        assert saved["auto_launch_next_step"] is True
        assert saved["require_independent_review"] is False
        assert saved["default_mat_preset"] == "xl_450"
        assert saved["default_material"] == "PETG-CF"
        assert saved["default_support_material"] == "PLA"
        assert saved["default_checkpoints"] == {
            "scan_approval": True,
            "mesh_approval": False,
            "cad_approval": True,
            "print_approval": False,
        }
        assert saved["default_cad_goal"] == "functional_replacement"
        assert saved["default_cad_feature_flags"] == ["keep_vents_louvers", "flat_base_for_printing"]
        assert saved["default_cad_include_scan_photos"] is False
        assert saved["default_cad_scan_photo_count"] == 12
        assert saved["default_surface_mode"] == "smooth_plastic"
        assert saved["default_capture_profile"] == "two_pass_lidar_macro"
        assert saved["default_autopilot_enabled"] is True
        assert saved["default_autopilot_auto_cad"] is False
        assert saved["default_autopilot_nbv_infill"] is True
        assert saved["default_ai_prescan_setup"] is True
        assert saved["skip_preflight_when_defaults_ready"] is True

        # Reload via GET matches saved state
        r_reload = client.get("/api/workflow/preferences")
        assert r_reload.status_code == 200
        assert r_reload.json() == saved

        # Photo count clamping 4..16
        r_low = client.post("/api/workflow/preferences", json={"default_cad_scan_photo_count": 1})
        assert r_low.status_code == 200
        assert r_low.json()["default_cad_scan_photo_count"] == 4

        r_high = client.post("/api/workflow/preferences", json={"default_cad_scan_photo_count": 99})
        assert r_high.status_code == 200
        assert r_high.json()["default_cad_scan_photo_count"] == 16

        # Strict validation rejects bad inputs with HTTP 400
        invalid_payloads: List[Dict[str, Any]] = [
            {"default_cad_scan_photo_count": True},
            {"default_cad_scan_photo_count": False},
            {"default_cad_scan_photo_count": 8.5},
            {"default_cad_scan_photo_count": "8"},
            {"default_cad_scan_photo_count": None},
            {"auto_launch_next_step": "true"},
            {"require_independent_review": 1},
            {"default_cad_include_scan_photos": "yes"},
            {"default_autopilot_enabled": 0},
            {"default_autopilot_auto_cad": "false"},
            {"default_mat_preset": "bogus_mat"},
            {"default_autopilot_nbv_infill": None},
            {"default_ai_prescan_setup": "yes"},
            {"skip_preflight_when_defaults_ready": 1},
            {"default_material": "NYLON"},
            {"default_material": 123},
            {"default_support_material": "NYLON"},
            {"default_support_material": None},
            {"default_checkpoints": "yes"},
            {"default_checkpoints": {"unknown_gate": True}},
            {"default_checkpoints": {"cad_approval": "true"}},
            {"default_cad_goal": "sculpt_art"},
            {"default_surface_mode": "mirror_chrome"},
            {"default_capture_profile": "telephoto_5x"},
            {"default_cad_feature_flags": "symmetric_lr"},
            {"default_cad_feature_flags": ["symmetric_lr", "unknown_flag"]},
            {"default_next_step": "shell:rm -rf /"},
            {"default_next_step": ""},
        ]
        for bad in invalid_payloads:
            r_bad = client.post("/api/workflow/preferences", json=bad)
            assert r_bad.status_code == 400, f"Expected 400 for {bad}, got {r_bad.status_code}: {r_bad.text}"


def test_workflow_prefs_symlink_refusal_and_dynamic_scans_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Dynamic SCANS_DIR follow when WORKFLOW_PREFS_FILE equals _DEFAULT_WORKFLOW_PREFS_FILE
    dyn_scans = tmp_path / "dynamic_scans"
    dyn_scans.mkdir()
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", server._DEFAULT_WORKFLOW_PREFS_FILE)
    monkeypatch.setattr(server, "SCANS_DIR", dyn_scans)

    assert server._workflow_prefs_path() == dyn_scans / "_workflow_prefs.json"

    # Write prefs and verify file lands under dynamic SCANS_DIR
    saved = server._save_workflow_prefs({**server.DEFAULT_WORKFLOW_PREFS, "default_material": "ASA"})
    assert saved["default_material"] == "ASA"
    assert (dyn_scans / "_workflow_prefs.json").is_file()
    assert server._load_workflow_prefs()["default_material"] == "ASA"

    # 2. Symlink refusal on both read and write
    secret_target = tmp_path / "outside_secret.json"
    secret_target.write_text(json.dumps({"default_material": "TPU", "default_autopilot_enabled": True}), encoding="utf-8")

    sym_scans = tmp_path / "sym_scans"
    sym_scans.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", sym_scans)
    sym_prefs = sym_scans / "_workflow_prefs.json"
    sym_prefs.symlink_to(secret_target)

    # Read must NOT follow symlink; returns clean defaults
    loaded = server._load_workflow_prefs()
    assert loaded == EXPECTED_DEFAULT_WORKFLOW_PREFS

    # Direct write must refuse symlink and leave target untouched
    with pytest.raises(HTTPException) as exc_info:
        server._save_workflow_prefs({**server.DEFAULT_WORKFLOW_PREFS, "default_material": "PLA"})
    assert exc_info.value.status_code == 400
    assert json.loads(secret_target.read_text(encoding="utf-8"))["default_material"] == "TPU"

    # HTTP POST also refuses symlink with 400
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    with TestClient(server.app) as client:
        r_sym = client.post("/api/workflow/preferences", json={"default_material": "PLA"})
        assert r_sym.status_code == 400
    assert json.loads(secret_target.read_text(encoding="utf-8"))["default_material"] == "TPU"


def test_normalize_auto_pipeline_defaults_aliases_clamping_and_timestamp() -> None:
    # None preserves auto_cad=False and provides new defaults
    d = server._normalize_auto_pipeline(None)
    assert d["auto_cad"] is False
    assert d["cad_goal"] == "exact_replica"
    assert d["cad_scan_photo_count"] == 8
    assert d["cad_context"] is None
    assert d["preflight_confirmed_at"] is None

    # Alias coercion (goal, purpose, caliper_dims) + clamping + control-char stripping & 40-char cap
    raw = {
        "cad_scan_photo_count": 99,
        "cad_context": {
            "goal": "fit_dummy",
            "purpose": "Battery clip enclosure\nwith side tab",
            "caliper_dims": [{"feature": "outer width", "mm": 42.5}],
            "feature_flags": ["symmetric_lr", "flat_base_for_printing", "symmetric_lr"],
        },
        "preflight_confirmed_at": "2026-12-28T16:30:00Z\r\n\x00\x07" + ("X" * 40),
    }
    norm = server._normalize_auto_pipeline(raw)
    assert norm["cad_scan_photo_count"] == 16
    assert norm["cad_goal"] == "fit_dummy"
    assert norm["cad_context"] == {
        "rebuild_goal": "fit_dummy",
        "feature_flags": ["symmetric_lr", "flat_base_for_printing"],
        "critical_measurements": [{"feature": "outer width", "mm": 42.5}],
        "part_function": "Battery clip enclosure with side tab",
    }
    assert norm["preflight_confirmed_at"] is not None
    assert len(norm["preflight_confirmed_at"]) == 40
    assert "\r" not in norm["preflight_confirmed_at"]
    assert "\n" not in norm["preflight_confirmed_at"]
    assert "\x00" not in norm["preflight_confirmed_at"]
    assert norm["preflight_confirmed_at"].startswith("2026-12-28T16:30:00Z")

    # Lower clamp + invalid cad_context falls back cleanly to None in non-strict mode
    norm_bad = server._normalize_auto_pipeline(
        {
            "cad_scan_photo_count": 1,
            "cad_context": {"unknown_key": "oops"},
            "preflight_confirmed_at": "\x00\r\n   ",
        }
    )
    assert norm_bad["cad_scan_photo_count"] == 4
    assert norm_bad["cad_context"] is None
    assert norm_bad["cad_goal"] == "exact_replica"
    assert norm_bad["preflight_confirmed_at"] is None


def test_support_material_is_off_by_default_inherited_and_kept_by_other_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for raw in (None, {}, {"multi_material": "yes"}, {"multi_material": {"support": "wood"}}, {"multi_material": {"support": 1}}):
        assert server._normalize_auto_pipeline(raw)["multi_material"] == {"support": "off"}
    assert server._normalize_auto_pipeline({"multi_material": {"support": "petg"}})["multi_material"] == {"support": "PETG"}

    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    with TestClient(server.app) as client:
        assert client.post("/api/workflow/preferences", json={"default_support_material": "auto"}).status_code == 200
        inherited = client.post("/api/sessions", json={"name": "Inherits"}).json()
        assert inherited["auto_pipeline"]["multi_material"] == {"support": "auto"}

        own = client.post(
            "/api/sessions", json={"name": "Own", "auto_pipeline": {"multi_material": {"support": "off"}}}
        ).json()
        assert own["auto_pipeline"]["multi_material"] == {"support": "off"}

        url = f"/api/sessions/{inherited['id']}/settings"
        edited = client.post(url, json={"auto_pipeline": {"material": "PLA"}}).json()
        assert edited["auto_pipeline"]["material"] == "PLA"
        assert edited["auto_pipeline"]["multi_material"] == {"support": "auto"}


def test_create_session_inherits_studio_defaults_and_respects_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(server.app) as client:
        # Configure non-default Studio Defaults
        r_pref = client.post(
            "/api/workflow/preferences",
            json={
                "default_material": "ASA",
                "default_cad_goal": "functional_replacement",
                "default_cad_feature_flags": ["symmetric_lr", "flat_base_for_printing"],
                "default_cad_include_scan_photos": False,
                "default_cad_scan_photo_count": 14,
                "require_independent_review": False,
                "default_surface_mode": "smooth_plastic",
                "default_capture_profile": "front_truedepth_ir",
                "default_autopilot_enabled": True,
                "default_autopilot_auto_cad": True,
                "default_autopilot_nbv_infill": True,
            },
        )
        assert r_pref.status_code == 200, r_pref.text

        # 1. Plain session inherits all Studio Defaults
        r_s1 = client.post("/api/sessions", json={"name": "Inherited Part"})
        assert r_s1.status_code == 200, r_s1.text
        s1 = r_s1.json()
        assert s1["surface_mode"] == "smooth_plastic"
        assert s1["capture_profile"] == "front_truedepth_ir"
        ap1 = s1["auto_pipeline"]
        assert ap1["enabled"] is True
        assert ap1["auto_cad"] is True
        assert ap1["ai_nbv_infill"] is True
        assert ap1["material"] == "ASA"
        assert ap1["cad_goal"] == "functional_replacement"
        assert ap1["cad_include_scan_photos"] is False
        assert ap1["cad_scan_photo_count"] == 14
        assert ap1["cad_require_review"] is False
        assert ap1["preflight_confirmed_at"] is None
        expected_ctx = {
            "rebuild_goal": "functional_replacement",
            "feature_flags": ["symmetric_lr", "flat_base_for_printing"],
            "critical_measurements": [],
            "part_function": "",
        }
        assert ap1["cad_context"] == expected_ctx
        assert s1["last_cad_context"] == expected_ctx

        # 2. Explicit overrides win over Studio Defaults
        r_s2 = client.post(
            "/api/sessions",
            json={
                "name": "Override Part",
                "surface_mode": "standard",
                "capture_profile": "photometric_4led",
                "auto_pipeline": {
                    "enabled": False,
                    "auto_cad": False,
                    "material": "TPU",
                    "cad_goal": "fit_dummy",
                    "cad_scan_photo_count": 6,
                },
            },
        )
        assert r_s2.status_code == 200, r_s2.text
        s2 = r_s2.json()
        assert s2["surface_mode"] == "standard"
        assert s2["capture_profile"] == "photometric_4led"
        ap2 = s2["auto_pipeline"]
        assert ap2["enabled"] is False
        assert ap2["auto_cad"] is False
        assert ap2["material"] == "TPU"
        assert ap2["cad_goal"] == "fit_dummy"
        assert ap2["cad_scan_photo_count"] == 6

        # 3. pipeline_id or extension_id without explicit auto_cad leaves auto_cad=False
        r_s3 = client.post(
            "/api/sessions",
            json={
                "name": "Pipeline Session",
                "auto_pipeline": {"enabled": True, "pipeline_id": "pipe_custom"},
            },
        )
        assert r_s3.status_code == 200, r_s3.text
        assert r_s3.json()["auto_pipeline"]["auto_cad"] is False

        r_s4 = client.post(
            "/api/sessions",
            json={
                "name": "Extension Session",
                "auto_pipeline": {"enabled": True, "extension_id": "ext_custom"},
            },
        )
        assert r_s4.status_code == 200, r_s4.text
        assert r_s4.json()["auto_pipeline"]["auto_cad"] is False


def test_session_settings_strict_validation_and_last_cad_context_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(server.app) as client:
        r_create = client.post("/api/sessions", json={"name": "Settings Test Part"})
        assert r_create.status_code == 200
        sid = r_create.json()["id"]

        # Invalid surface_mode -> 400
        r_bad_sm = client.post(f"/api/sessions/{sid}/settings", json={"surface_mode": "glossy_wet"})
        assert r_bad_sm.status_code == 400

        # Invalid capture_profile -> 400
        r_bad_cp = client.post(f"/api/sessions/{sid}/settings", json={"capture_profile": "macro_99x"})
        assert r_bad_cp.status_code == 400

        # Invalid cad_context (unknown key) -> 400
        r_bad_ctx = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"cad_context": {"unknown_field": "nope"}}},
        )
        assert r_bad_ctx.status_code == 400

        # Invalid cad_context (wrong type) -> 400
        r_bad_ctx2 = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"cad_context": "not-an-object"}},
        )
        assert r_bad_ctx2.status_code == 400

        # Valid update with alias cad_context syncs cad_goal & last_cad_context + surface_mode & capture_profile
        r_ok = client.post(
            f"/api/sessions/{sid}/settings",
            json={
                "surface_mode": "smooth_plastic",
                "capture_profile": "two_pass_lidar_macro",
                "auto_pipeline": {
                    "cad_scan_photo_count": 10,
                    "preflight_confirmed_at": "2026-12-28T16:45:00Z",
                    "cad_context": {
                        "goal": "fit_dummy",
                        "purpose": "Dash bezel mount",
                        "caliper_dims": [{"feature": "screw pitch", "mm": 32.0}],
                        "feature_flags": ["keep_buttons_recesses"],
                    },
                },
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        body = r_ok.json()
        assert body["surface_mode"] == "smooth_plastic"
        assert body["capture_profile"] == "two_pass_lidar_macro"
        expected_ctx = {
            "rebuild_goal": "fit_dummy",
            "feature_flags": ["keep_buttons_recesses"],
            "critical_measurements": [{"feature": "screw pitch", "mm": 32.0}],
            "part_function": "Dash bezel mount",
        }
        assert body["auto_pipeline"]["cad_goal"] == "fit_dummy"
        assert body["auto_pipeline"]["cad_scan_photo_count"] == 10
        assert body["auto_pipeline"]["preflight_confirmed_at"] == "2026-12-28T16:45:00Z"
        assert body["auto_pipeline"]["cad_context"] == expected_ctx
        assert body["last_cad_context"] == expected_ctx

        # Persisted on GET /api/sessions/{id}
        r_get = client.get(f"/api/sessions/{sid}")
        assert r_get.status_code == 200
        assert r_get.json()["last_cad_context"] == expected_ctx


def test_autopilot_cad_dispatch_forwards_photo_count_and_cad_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(notifier, "SCANS_DIR", tmp_path)

    captured_payloads: List[Dict[str, Any]] = []

    async def _fake_start_cad(payload: Dict[str, Any], *, triggered_by_autopilot: bool = False) -> Dict[str, Any]:
        assert triggered_by_autopilot is True
        captured_payloads.append(dict(payload))
        return {"ok": True, "job_id": "cad_test_123", "job": {"id": "cad_test_123", "status": "running"}}

    async def _fake_notify(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(cad_agent, "start_cad_agent_job_internal", _fake_start_cad)
    monkeypatch.setattr(notifier, "notify_event", _fake_notify)

    # Case 1: explicit cad_context + custom scan_photo_count
    sid1 = "scan_dispatch_ctx"
    sdir1 = tmp_path / sid1
    (sdir1 / "frames").mkdir(parents=True, exist_ok=True)
    (sdir1 / "output").mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((20, 20, 20)).export(sdir1 / "output" / "calibrated_part_mm.stl")
    explicit_ctx = {
        "rebuild_goal": "functional_replacement",
        "feature_flags": ["symmetric_lr", "flat_base_for_printing"],
        "critical_measurements": [{"feature": "bore_id", "mm": 12.4}],
        "part_function": "Motor mount bracket",
    }
    doc1 = {
        "id": sid1,
        "name": "Motor Bracket",
        "mat_preset": "standard",
        "printer_scale_factor": 1.0,
        "frames": [],
        "reconstruction": {"status": "done", "progress": 1.0, "log": []},
        "auto_pipeline": {
            "enabled": True,
            "clean_mesh": False,
            "auto_cad": True,
            "dry_run": False,
            "material": "PETG-CF",
            "notes": "Keep boss walls >= 3mm",
            "cad_require_review": False,
            "cad_include_scan_photos": True,
            "cad_scan_photo_count": 12,
            "cad_goal": "functional_replacement",
            "cad_context": explicit_ctx,
        },
    }
    (sdir1 / "session.json").write_text(json.dumps(doc1), encoding="utf-8")

    res1 = asyncio.run(server._dispatch_autopilot(sid1))
    assert res1["cad_agent"]["ok"] is True
    assert len(captured_payloads) == 1
    p1 = captured_payloads[0]
    assert p1["scan_id"] == sid1
    assert p1["part_name"] == "Motor Bracket"
    assert p1["material"] == "PETG-CF"
    assert p1["notes"] == "Keep boss walls >= 3mm"
    assert p1["require_review"] is False
    assert p1["include_scan_photos"] is True
    assert p1["scan_photo_count"] == 12
    assert p1["cad_context"] == explicit_ctx

    # Case 2: cad_context omitted -> fallback dict populated from cad_goal
    sid2 = "scan_dispatch_fallback"
    sdir2 = tmp_path / sid2
    (sdir2 / "frames").mkdir(parents=True, exist_ok=True)
    (sdir2 / "output").mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((20, 20, 20)).export(sdir2 / "output" / "calibrated_part_mm.stl")
    doc2 = {
        "id": sid2,
        "name": "Simple Shell",
        "mat_preset": "standard",
        "printer_scale_factor": 1.0,
        "frames": [],
        "reconstruction": {"status": "done", "progress": 1.0, "log": []},
        "auto_pipeline": {
            "enabled": True,
            "clean_mesh": False,
            "auto_cad": True,
            "dry_run": False,
            "material": "ASA",
            "notes": "",
            "cad_require_review": True,
            "cad_include_scan_photos": False,
            "cad_scan_photo_count": 6,
            "cad_goal": "fit_dummy",
            "cad_context": None,
        },
    }
    (sdir2 / "session.json").write_text(json.dumps(doc2), encoding="utf-8")

    res2 = asyncio.run(server._dispatch_autopilot(sid2))
    assert res2["cad_agent"]["ok"] is True
    assert len(captured_payloads) == 2
    p2 = captured_payloads[1]
    assert p2["scan_photo_count"] == 6
    assert p2["cad_context"] == {
        "rebuild_goal": "fit_dummy",
        "feature_flags": [],
        "critical_measurements": [],
        "part_function": "",
    }


def test_new_project_endpoint_accepts_setup_settings_and_inherits_default_mat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(server.app) as client:
        assert client.post("/api/workflow/preferences", json={"default_mat_preset": "macro"}).status_code == 200

        # Omitting mat_preset inherits default_mat_preset
        r_inh = client.post("/api/projects/new", json={"name": "Inherited Mat Part"})
        assert r_inh.status_code == 200
        s_inh = client.get(f"/api/sessions/{r_inh.json()['id']}").json()
        assert s_inh["mat_preset"] == "macro"

        # Explicit New Project Setup payload overrides mat_preset & seeds Autopilot/CAD brief
        r_new = client.post(
            "/api/projects/new",
            json={
                "name": "Headlamp Bracket",
                "mat_preset": "xl_450",
                "surface_mode": "smooth_plastic",
                "capture_profile": "two_pass_lidar_macro",
                "auto_pipeline": {
                    "enabled": True,
                    "auto_cad": True,
                    "ai_nbv_infill": False,
                    "material": "ASA",
                    "cad_goal": "functional_replacement",
                    "cad_include_scan_photos": True,
                    "cad_scan_photo_count": 12,
                    "cad_context": {
                        "rebuild_goal": "functional_replacement",
                        "feature_flags": ["symmetric_lr"],
                        "critical_measurements": [],
                        "part_function": "Holds 6V lamp bezel",
                    },
                    "preflight_confirmed_at": "2026-12-28T16:45:00Z",
                },
            },
        )
        assert r_new.status_code == 200
        s_new = client.get(f"/api/sessions/{r_new.json()['id']}").json()
        assert s_new["name"] == "Headlamp Bracket"
        assert s_new["mat_preset"] == "xl_450"
        assert s_new["surface_mode"] == "smooth_plastic"
        assert s_new["capture_profile"] == "two_pass_lidar_macro"
        ap = s_new["auto_pipeline"]
        assert ap["enabled"] is True
        assert ap["auto_cad"] is True
        assert ap["material"] == "ASA"
        assert ap["cad_goal"] == "functional_replacement"
        assert ap["cad_include_scan_photos"] is True
        assert ap["cad_scan_photo_count"] == 12
        assert ap["cad_context"]["part_function"] == "Holds 6V lamp bezel"
        assert ap["preflight_confirmed_at"] == "2026-12-28T16:45:00Z"


def test_per_project_cad_ai_provider_and_model_validation_and_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Normalization & sanitization
    d = server._normalize_auto_pipeline(None)
    assert d["cad_ai_provider"] == ""
    assert d["cad_model"] == ""

    norm = server._normalize_auto_pipeline(
        {
            "cad_ai_provider": "  CLAUDE_CODE  ",
            "cad_model": "  opus\x00\n" + ("a" * 200),
        }
    )
    assert norm["cad_ai_provider"] == "claude_code"
    assert norm["cad_model"] == "opus" + ("a" * 156)

    norm_unknown = server._normalize_auto_pipeline({"cad_ai_provider": "bogus_ai", "cad_model": 123})
    assert norm_unknown["cad_ai_provider"] == ""
    assert norm_unknown["cad_model"] == ""

    # 2. HTTP /api/projects/new and /api/sessions/{id}/settings persistence & 400 on unknown provider
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(server.app) as client:
        r_new = client.post(
            "/api/projects/new",
            json={
                "name": "Model Override Part",
                "auto_pipeline": {
                    "enabled": True,
                    "auto_cad": True,
                    "cad_ai_provider": "claude_code",
                    "cad_model": "opus",
                },
            },
        )
        assert r_new.status_code == 200
        sid = r_new.json()["id"]
        ap = client.get(f"/api/sessions/{sid}").json()["auto_pipeline"]
        assert ap["cad_ai_provider"] == "claude_code"
        assert ap["cad_model"] == "opus"

        # Valid update
        r_ok = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"cad_ai_provider": "t3_code", "cad_model": "antigravity:gemini-4-neon"}},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["auto_pipeline"]["cad_ai_provider"] == "t3_code"
        assert r_ok.json()["auto_pipeline"]["cad_model"] == "antigravity:gemini-4-neon"

        # Unknown provider -> 400
        r_bad = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"cad_ai_provider": "evil_provider"}},
        )
        assert r_bad.status_code == 400
        r_bad_type = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"cad_ai_provider": 42}},
        )
        assert r_bad_type.status_code == 400

        # Empty string clears override cleanly
        r_clr = client.post(
            f"/api/sessions/{sid}/settings",
            json={"auto_pipeline": {"cad_ai_provider": "", "cad_model": ""}},
        )
        assert r_clr.status_code == 200
        assert r_clr.json()["auto_pipeline"]["cad_ai_provider"] == ""
        assert r_clr.json()["auto_pipeline"]["cad_model"] == ""

    # 3. _dispatch_autopilot forwards ai_provider & model when set, omits when empty
    captured: List[Dict[str, Any]] = []

    async def _fake_start(payload: Dict[str, Any], *, triggered_by_autopilot: bool = False) -> Dict[str, Any]:
        captured.append(dict(payload))
        return {"job_id": f"cad_{len(captured)}", "job": {"status": "running"}}

    async def _fake_notify(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(cad_agent, "start_cad_agent_job_internal", _fake_start)
    monkeypatch.setattr(notifier, "notify_event", _fake_notify)

    for idx, (prov, mdl) in enumerate([("opencode", "opencode/big-pickle"), ("", "")]):
        s_id = f"scan_model_fwd_{idx}"
        s_dir = scans_dir / s_id
        (s_dir / "frames").mkdir(parents=True, exist_ok=True)
        (s_dir / "output").mkdir(parents=True, exist_ok=True)
        trimesh.creation.box((20, 20, 20)).export(s_dir / "output" / "calibrated_part_mm.stl")
        (s_dir / "session.json").write_text(
            json.dumps(
                {
                    "id": s_id,
                    "name": f"Fwd {idx}",
                    "mat_preset": "standard",
                    "printer_scale_factor": 1.0,
                    "frames": [],
                    "reconstruction": {"status": "done", "progress": 1.0, "log": []},
                    "auto_pipeline": {
                        "enabled": True,
                        "clean_mesh": False,
                        "auto_cad": True,
                        "dry_run": False,
                        "cad_ai_provider": prov,
                        "cad_model": mdl,
                    },
                }
            ),
            encoding="utf-8",
        )
        res = asyncio.run(server._dispatch_autopilot(s_id))
        assert res["cad_agent"]["ok"] is True

    assert captured[0]["ai_provider"] == "opencode"
    assert captured[0]["model"] == "opencode/big-pickle"
    assert "ai_provider" not in captured[1]
    assert "model" not in captured[1]


def test_workflow_prefs_parent_symlink_and_size_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_dir = tmp_path / "real_scans"
    real_dir.mkdir()
    sym_parent = tmp_path / "sym_scans_dir"
    sym_parent.symlink_to(real_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", server._DEFAULT_WORKFLOW_PREFS_FILE)
    monkeypatch.setattr(server, "SCANS_DIR", sym_parent)

    (real_dir / "_workflow_prefs.json").write_text(json.dumps({"default_material": "TPU"}), encoding="utf-8")
    assert server._load_workflow_prefs()["default_material"] == "PETG"
    with pytest.raises(HTTPException) as exc:
        server._save_workflow_prefs({**server.DEFAULT_WORKFLOW_PREFS, "default_material": "ASA"})
    assert exc.value.status_code == 400

    # Oversized prefs file returns defaults safely
    monkeypatch.setattr(server, "SCANS_DIR", real_dir)
    (real_dir / "_workflow_prefs.json").write_text(
        json.dumps({"default_material": "TPU", "pad": "x" * (server._MAX_WORKFLOW_PREFS_BYTES + 16)}),
        encoding="utf-8",
    )
    assert server._load_workflow_prefs()["default_material"] == "PETG"
