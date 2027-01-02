# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Rank 1 Optical Multipliers:
- Curated `macro_close_2x` preset & `ReconPreset` optical field serialization / backward compatibility.
- `close_2x_telephoto` capture profile propagation (`start_auto_scan`, `_run_auto_scan_loop`, `resume_auto_scan`,
  and `set_capture_profile` WS broadcast with `zoom_factor: 2.0`).
- `focus_bracket_count` validation, clamping (`1..5`), `continuous_sweep` -> `stop_and_go` safety fallback,
  platter-centered `focus_bracket_positions`, and end-to-end `_ingest_focus_bracket` + `focus_stack_images` integration.
- Graceful single-frame fallback when a client responds with a normal `/upload` during a focus-bracketed Auto-Scan.
- `prescan_scale_reference` / `calibration_scale_mm_per_unit` metadata persistence, carry-forward, and resume preservation.
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any, Dict, List

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from backend import server
from backend.focus_stack import focus_stack_images
from backend.recon_engine import (
    ReconPreset,
    get_recon_preset,
    list_recon_presets,
    resolve_recon_preset,
)


def _make_split_focus_planes(width: int = 240, height: int = 160) -> List[np.ndarray]:
    """Create 3 synthetic focus planes where left, center, and right bands are sharply focused in turn."""
    rng = np.random.default_rng(2027)
    base = rng.integers(40, 215, size=(height, width, 3), dtype=np.uint8)
    for x in range(12, width, 16):
        cv2.line(base, (x, 10), (x, height - 10), (20, 20, 20), 2)
    for y in range(12, height, 16):
        cv2.line(base, (10, y), (width - 10, y), (240, 240, 240), 1)

    blurred = cv2.GaussianBlur(base, (15, 15), 4.5)
    t1 = width // 3
    t2 = (2 * width) // 3

    p0 = blurred.copy()
    p0[:, :t1] = base[:, :t1]

    p1 = blurred.copy()
    p1[:, t1:t2] = base[:, t1:t2]

    p2 = blurred.copy()
    p2[:, t2:] = base[:, t2:]
    return [p0, p1, p2]


def _encode_rgb_jpeg(rgb: np.ndarray) -> bytes:
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    assert ok
    return buf.tobytes()


# ---------------------------------------------------------------------------
# 1. Preset Optical Fields & Backward Compatibility
# ---------------------------------------------------------------------------


def test_recon_preset_optical_fields_defaults_and_macro_close_2x(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    # Legacy constructor signature without optical kwargs keeps safe defaults
    legacy = ReconPreset(
        id="legacy_custom",
        label="Legacy Custom",
        description="Test backward compatibility",
        detail="full",
        rings=[25.0],
        shots_per_ring=18,
        max_image_dim=3024,
        max_polys=120_000,
        cad_fast=False,
    )
    assert legacy.capture_profile == "standard_rear_1x"
    assert legacy.focus_bracket_count == 1
    assert legacy.zoom_factor == 1.0
    legacy_d = legacy.to_dict()
    assert legacy_d["capture_profile"] == "standard_rear_1x"
    assert legacy_d["focus_bracket_count"] == 1
    assert legacy_d["zoom_factor"] == 1.0

    # Curated macro_close_2x preset is registered and serialized cleanly
    macro = get_recon_preset("macro_close_2x")
    assert macro is not None
    assert macro.capture_profile == "close_2x_telephoto"
    assert macro.focus_bracket_count == 3
    assert macro.zoom_factor == pytest.approx(2.0)
    assert macro.cad_fast is False
    assert len(macro.rings) >= 3

    # Existing presets retain default optical values
    cad_p = resolve_recon_preset("cad_precision")
    assert cad_p.capture_profile == "standard_rear_1x"
    assert cad_p.focus_bracket_count == 1
    assert cad_p.zoom_factor == pytest.approx(1.0)

    all_presets = list_recon_presets()
    macro_entry = next(p for p in all_presets if p["id"] == "macro_close_2x")
    assert macro_entry["capture_profile"] == "close_2x_telephoto"
    assert macro_entry["focus_bracket_count"] == 3
    assert macro_entry["zoom_factor"] == pytest.approx(2.0)

    with TestClient(server.app) as client:
        r = client.get("/api/recon/presets")
        assert r.status_code == 200
        body = r.json()
        api_macro = next(p for p in body["presets"] if p["id"] == "macro_close_2x")
        assert api_macro["capture_profile"] == "close_2x_telephoto"
        assert api_macro["focus_bracket_count"] == 3
        assert api_macro["zoom_factor"] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# 2. Validation, Clamping, Preset Inheritance & Sweep Fallback in start_auto_scan
# ---------------------------------------------------------------------------


def test_start_auto_scan_focus_bracket_validation_clamping_and_preset_inheritance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "is_simulated", True)
    monkeypatch.setattr(server.hub.rig, "url", "mock://simulator")
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "sweep_supported", True)

    async def _noop_loop(*_args, **kwargs) -> None:
        sid_arg = kwargs.get("session_id")
        if sid_arg:
            await server.hub.hardware_lease.release("auto_scan", session_id=sid_arg, force=True)

    monkeypatch.setattr(server, "_run_auto_scan_loop", _noop_loop)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Optics Start Validation"}).json()["id"]

        # Reject invalid focus_bracket_count inputs with HTTP 400
        for bad_fb in (0, -2, True, False, "abc"):
            r_bad = client.post(
                f"/api/sessions/{sid}/auto-scan/start",
                json={"dry_run": True, "focus_bracket_count": bad_fb},
            )
            assert r_bad.status_code == 400, f"Expected 400 for focus_bracket_count={bad_fb!r}"

        # Reject invalid focus_bracket_positions
        for bad_pos in ([0.5], [-0.1, 0.5], [0.2, 1.2], [True, 0.5], "0.2,0.8"):
            r_badp = client.post(
                f"/api/sessions/{sid}/auto-scan/start",
                json={"dry_run": True, "focus_bracket_count": 3, "focus_bracket_positions": bad_pos},
            )
            assert r_badp.status_code == 400, f"Expected 400 for focus_bracket_positions={bad_pos!r}"

        # High focus_bracket_count clamps cleanly to 5 and forces stop_and_go if continuous_sweep requested
        r_clamp = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "dry_run": True,
                "capture_profile": "close_2x_telephoto",
                "capture_mode": "continuous_sweep",
                "focus_bracket_count": 9,
                "elevation_angles": [20.0],
                "shots_per_ring": 6,
            },
        )
        assert r_clamp.status_code == 200, r_clamp.text
        st = r_clamp.json()
        assert st["capture_profile"] == "close_2x_telephoto"
        assert st["zoom_factor"] == pytest.approx(2.0)
        assert st["focus_bracket_count"] == 5
        assert len(st["focus_bracket_positions"]) == 5
        assert all(0.0 <= p <= 1.0 for p in st["focus_bracket_positions"])
        assert st["capture_mode"] == "stop_and_go"
        assert st["sweep_fallback_reason"] is not None
        assert "focus" in st["sweep_fallback_reason"].lower()

        server.hub.auto_scans.clear()
        server.hub.auto_scan_tasks.clear()

        # Selecting preset="macro_close_2x" automatically inherits close_2x_telephoto + 3-plane bracketing
        r_preset = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "dry_run": True,
                "preset": "macro_close_2x",
                "elevation_angles": [20.0],
                "shots_per_ring": 6,
            },
        )
        assert r_preset.status_code == 200, r_preset.text
        stp = r_preset.json()
        assert stp["preset"] == "macro_close_2x"
        assert stp["capture_profile"] == "close_2x_telephoto"
        assert stp["zoom_factor"] == pytest.approx(2.0)
        assert stp["focus_bracket_count"] == 3
        assert len(stp["focus_bracket_positions"]) == 3


# ---------------------------------------------------------------------------
# 3. close_2x_telephoto WS Broadcast, Platter-Centered Focus Bracket & _ingest_focus_bracket Integration
# ---------------------------------------------------------------------------


def test_close_2x_telephoto_focus_bracket_autoscan_ingests_stacked_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()
    server.hub.upload_waiters.clear()
    server.hub.shutter_waiters.clear()
    server.hub.shot_rig_poses.clear()

    planes_rgb = _make_split_focus_planes()
    stacked_direct, direct_stats = focus_stack_images(planes_rgb, align=False)
    assert stacked_direct.shape == planes_rgb[0].shape
    assert direct_stats["input_count"] == 3
    assert direct_stats["sharpness_gain"] > 1.25
    planes_jpg = [_encode_rgb_jpeg(p) for p in planes_rgb]

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "2x Focus Bracket Integration"}).json()["id"]

        async def _run() -> None:
            monkeypatch.setattr(server.hub.rig, "connected", True)
            monkeypatch.setattr(server.hub.rig, "is_simulated", True)
            monkeypatch.setattr(server.hub.rig, "url", "mock://simulator")
            monkeypatch.setattr(server.hub.rig, "arm_homed", True)
            monkeypatch.setattr(server.hub.rig, "_stop_requested", False)
            monkeypatch.setattr(
                server.hub,
                "connected_devices",
                lambda _sid: [{"client_id": "iphone_2x", "role": "single"}],
            )
            # Simulate a phone whose platter focus locks at 0.42
            server.hub.clients[sid] = {
                object(): {
                    "client_id": "iphone_2x",
                    "role": "single",
                    "focus_supported": True,
                    "focus_locked": True,
                    "focus_source": "manual",
                    "focus_position": 0.42,
                }
            }

            ws_messages: List[Dict[str, Any]] = []

            async def fake_move(**kw):
                if "arm_deg" in kw and kw["arm_deg"] is not None:
                    server.hub.rig.arm_deg = float(kw["arm_deg"])
                if "turntable_deg" in kw and kw["turntable_deg"] is not None:
                    server.hub.rig.turntable_deg = float(kw["turntable_deg"])
                return server.hub.rig.status_dict()

            async def fake_home():
                return server.hub.rig.status_dict()

            async def fake_broadcast(_sid: str, payload: Dict[str, Any], roles=None):
                ws_messages.append(dict(payload))
                if payload.get("type") == "capture_photo" and payload.get("capture_mode") == "focus_bracket":
                    pid = payload["pair_id"]
                    # Simulate phone uploading 3 focus planes to /upload-focus-bracket via _ingest_focus_bracket
                    from starlette.datastructures import UploadFile

                    upload_files = [
                        UploadFile(filename=f"plane_{i}.jpg", file=io.BytesIO(planes_jpg[i]))
                        for i in range(3)
                    ]
                    await server._ingest_focus_bracket(
                        sid,
                        upload_files,
                        pid,
                        "iPhone 16 Pro 2x",
                        False,
                    )

            monkeypatch.setattr(server.hub.rig, "move", fake_move)
            monkeypatch.setattr(server.hub.rig, "home", fake_home)
            monkeypatch.setattr(server.hub, "broadcast", fake_broadcast)

            server.hub.auto_scans[sid] = {
                "status": "running",
                "stop_requested": False,
                "captured_photos": 0,
                "completed_shots": 0,
                "ring_completed_shots": 0,
                "total_shots": 2,
                "capture_profile": "close_2x_telephoto",
                "focus_bracket_count": 3,
            }
            await server._run_auto_scan_loop(
                session_id=sid,
                elevation_angles=[30.0],
                shots_per_ring=2,
                settle_ms=0,
                upload_timeout_s=5.0,
                auto_reconstruct=False,
                recon_detail="full",
                dry_run=False,
                capture_profile="close_2x_telephoto",
                focus_bracket_count=3,
            )

            st = server.hub.auto_scans[sid]
            assert st["status"] == "completed"
            assert st["completed_shots"] == 2
            assert st["captured_photos"] == 2
            assert st["focus_stacked_photos"] == 2
            assert st["single_frame_fallback_photos"] == 0
            assert st["zoom_factor"] == pytest.approx(2.0)

            # Verify set_capture_profile broadcast carried zoom_factor=2.0 + focus bracket hints
            prof_msgs = [m for m in ws_messages if m.get("type") == "set_capture_profile"]
            assert len(prof_msgs) == 1
            assert prof_msgs[0]["profile"] == "close_2x_telephoto"
            assert prof_msgs[0]["zoom_factor"] == pytest.approx(2.0)
            assert prof_msgs[0]["focus_bracket_count"] == 3
            assert len(prof_msgs[0]["focus_bracket_positions"]) == 3

            # Verify capture_photo messages centered around locked platter focus 0.42
            cap_msgs = [m for m in ws_messages if m.get("type") == "capture_photo"]
            assert len(cap_msgs) == 2
            for cm in cap_msgs:
                assert cm["capture_mode"] == "focus_bracket"
                assert cm["capture_profile"] == "close_2x_telephoto"
                assert cm["zoom_factor"] == pytest.approx(2.0)
                assert cm["focus_bracket_count"] == 3
                assert cm["upload_endpoint"] == f"/api/sessions/{sid}/upload-focus-bracket"
                assert cm["focus_bracket_positions"] == [0.28, 0.42, 0.56]

            # Verify frames persisted in session.json with focus stack telemetry + rig pose + 2x metadata
            sdata = server._load_session(sid)
            assert len(sdata["frames"]) == 2
            for fr in sdata["frames"]:
                assert fr["is_focus_stacked"] is True
                assert fr["focus_bracket_count"] == 3
                assert fr["focus_stack"]["sharpness_gain"] > 1.25
                assert fr["sensor_mode"] == "close_2x_telephoto"
                assert fr["zoom_factor"] == pytest.approx(2.0)
                assert fr["rig_pose"]["from_autoscan"] is True
                assert fr["rig_pose"]["arm_deg"] == pytest.approx(30.0)

        asyncio.run(_run())
        server.hub.clients.pop(sid, None)


# ---------------------------------------------------------------------------
# 4. Graceful Single-Frame Fallback When Client Ignores Focus Bracket Hint
# ---------------------------------------------------------------------------


def test_focus_bracket_autoscan_graceful_single_frame_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()
    server.hub.upload_waiters.clear()
    server.hub.shutter_waiters.clear()
    server.hub.shot_rig_poses.clear()

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Single Frame Fallback"}).json()["id"]

    async def _run() -> None:
        monkeypatch.setattr(server.hub.rig, "connected", True)
        monkeypatch.setattr(server.hub.rig, "is_simulated", True)
        monkeypatch.setattr(server.hub.rig, "url", "mock://simulator")
        monkeypatch.setattr(server.hub.rig, "arm_homed", True)
        monkeypatch.setattr(server.hub.rig, "_stop_requested", False)
        monkeypatch.setattr(
            server.hub,
            "connected_devices",
            lambda _sid: [{"client_id": "legacy_phone", "role": "single"}],
        )

        async def fake_move(**kw):
            return server.hub.rig.status_dict()

        async def fake_home():
            return server.hub.rig.status_dict()

        async def fake_broadcast(_sid: str, payload: Dict[str, Any], roles=None):
            if payload.get("type") == "capture_photo":
                pid = payload["pair_id"]
                waiter = server.hub.upload_waiters.get((sid, pid))
                if waiter is not None:
                    ev, rec_list = waiter
                    # Simulate a legacy client uploading a standard single frame (no is_focus_stacked)
                    rec_list.append({"id": f"single_{pid}", "analysis": {"verdict": "pass"}})
                    ev.set()

        monkeypatch.setattr(server.hub.rig, "move", fake_move)
        monkeypatch.setattr(server.hub.rig, "home", fake_home)
        monkeypatch.setattr(server.hub, "broadcast", fake_broadcast)

        server.hub.auto_scans[sid] = {
            "status": "running",
            "stop_requested": False,
            "captured_photos": 0,
            "completed_shots": 0,
            "ring_completed_shots": 0,
            "total_shots": 2,
            "capture_profile": "close_2x_telephoto",
            "focus_bracket_count": 3,
        }
        await server._run_auto_scan_loop(
            session_id=sid,
            elevation_angles=[25.0],
            shots_per_ring=2,
            settle_ms=0,
            upload_timeout_s=2.0,
            auto_reconstruct=False,
            recon_detail="full",
            dry_run=False,
            capture_profile="close_2x_telephoto",
            focus_bracket_count=3,
        )

        st = server.hub.auto_scans[sid]
        assert st["status"] == "completed"
        assert st["captured_photos"] == 2
        assert st["focus_stacked_photos"] == 0
        assert st["single_frame_fallback_photos"] == 2

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. Pre-Scan Scale Metadata Preservation & Stop/Resume Round-Trip
# ---------------------------------------------------------------------------


def test_prescan_scale_reference_persists_carries_forward_and_survives_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "is_simulated", True)
    monkeypatch.setattr(server.hub.rig, "url", "mock://simulator")
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)

    captured_resume_kwargs: List[Dict[str, Any]] = []

    async def _noop_loop(*_args, **kwargs) -> None:
        captured_resume_kwargs.append(dict(kwargs))
        sid_arg = kwargs.get("session_id")
        if sid_arg:
            await server.hub.hardware_lease.release("auto_scan", session_id=sid_arg, force=True)

    monkeypatch.setattr(server, "_run_auto_scan_loop", _noop_loop)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Pre-Scan Scale Carry"}).json()["id"]

        # Reject invalid scale values
        r_bad_scale = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"dry_run": True, "calibration_scale_mm_per_unit": -5.0},
        )
        assert r_bad_scale.status_code == 400

        r_bad_ref = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"dry_run": True, "prescan_scale_reference": "not-a-dict"},
        )
        assert r_bad_ref.status_code == 400

        # Start close_2x_telephoto scan with prescan_scale_reference
        r_start = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "dry_run": True,
                "capture_profile": "close_2x_telephoto",
                "focus_bracket_count": 3,
                "elevation_angles": [20.0, 50.0],
                "shots_per_ring": 6,
                "prescan_scale_reference": {
                    "source": "aruco_mat_prescan",
                    "scale_mm_per_unit": 1002.45,
                    "mat_preset": "standard",
                    "detected_markers": 12,
                    "rms_error_mm": 0.21,
                    "distance_mm": 235.0,
                },
            },
        )
        assert r_start.status_code == 200, r_start.text
        st = r_start.json()
        assert st["calibration_scale_mm_per_unit"] == pytest.approx(1002.45)
        assert st["prescan_scale_reference"]["source"] == "aruco_mat_prescan"
        assert st["prescan_scale_reference"]["detected_markers"] == 12
        assert st["prescan_scale_reference"]["rms_error_mm"] == pytest.approx(0.21)

        # Persisted on session.json
        session_json = client.get(f"/api/sessions/{sid}").json()
        assert session_json["calibration_scale_mm_per_unit"] == pytest.approx(1002.45)
        assert session_json["prescan_scale_reference"]["source"] == "aruco_mat_prescan"

        # Simulate stopping mid-scan -> resume context preserves optical + scale fields
        live_state = server.hub.auto_scans[sid]
        live_state["status"] = "stopped"
        live_state["completed_shots"] = 2
        live_state["_next_ring_idx"] = 0
        live_state["_next_shot_idx"] = 2
        server._attach_autoscan_resume_context(live_state)
        assert live_state["can_resume"] is True
        ctx = live_state["resume_context"]
        assert ctx["capture_profile"] == "close_2x_telephoto"
        assert ctx["zoom_factor"] == pytest.approx(2.0)
        assert ctx["focus_bracket_count"] == 3
        assert ctx["calibration_scale_mm_per_unit"] == pytest.approx(1002.45)
        assert ctx["prescan_scale_reference"]["source"] == "aruco_mat_prescan"

        # Resume preserves all fields and passes focus_bracket_count + capture_profile into _run_auto_scan_loop
        captured_resume_kwargs.clear()
        r_res = client.post(
            f"/api/sessions/{sid}/auto-scan/resume",
            json={"auto_connect_rig": False},
        )
        assert r_res.status_code == 200, r_res.text
        res_st = r_res.json()
        assert res_st["capture_profile"] == "close_2x_telephoto"
        assert res_st["zoom_factor"] == pytest.approx(2.0)
        assert res_st["focus_bracket_count"] == 3
        assert res_st["calibration_scale_mm_per_unit"] == pytest.approx(1002.45)
        assert res_st["prescan_scale_reference"]["source"] == "aruco_mat_prescan"
        assert captured_resume_kwargs[-1]["capture_profile"] == "close_2x_telephoto"
        assert captured_resume_kwargs[-1]["focus_bracket_count"] == 3

        # Starting a fresh scan on the same session without repeating scale metadata carries it forward from session.json
        server.hub.auto_scans.clear()
        server.hub.auto_scan_tasks.clear()
        r_next = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "dry_run": True,
                "capture_profile": "close_2x_telephoto",
                "elevation_angles": [45.0],
                "shots_per_ring": 6,
            },
        )
        assert r_next.status_code == 200, r_next.text
        next_st = r_next.json()
        assert next_st["calibration_scale_mm_per_unit"] == pytest.approx(1002.45)
        assert next_st["prescan_scale_reference"]["source"] == "aruco_mat_prescan"
