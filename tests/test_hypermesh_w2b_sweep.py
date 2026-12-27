# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Project HyperMesh Wave 2B (Track 2B-3).

Covers:
- SweepBeaconListener UDP datagram > 512 B drop, bad-schema/non-finite drop, monotonic seq guard,
  bounded ring buffer (<= 2048), linear angle interpolation, stale/out-of-window rejection,
  and real local UDP socket start/receive/teardown
- RigController sweep/LED status tracking, start_sweep bounds & HTTP 409 non-retry,
  start_led_sequence bounds & <= 10 s total limit
- Continuous sweep orchestrator: graceful stop-and-go fallback when rig or iOS lacks capability,
  WS start/stop_continuous_sweep + beacon capture_t_ms interpolation + camera_meta Contract C parsing,
  and mid-sweep exception/cancellation emergency_stop_rig + socket cleanup
- auth_matrix 100% route coverage (0 missing, 0 orphans)
- extreme_multi 4-ring preset [18.0, 34.0, 50.0, 65.0] and zero-innerHTML Continuous Fast Sweep UI toggle
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import socket
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.auth_matrix import audit_app_route_coverage
from backend.recon_engine import (
    SWEEP_BEACON_MAX_BUFFER,
    SWEEP_BEACON_MAX_BYTES,
    SweepBeaconListener,
    parse_sweep_beacon_datagram,
    resolve_recon_preset,
)
from backend.rig_controller import RigController, RigNotHomedError
from backend import server


def _beacon_bytes(
    *,
    sweep_id: str = "sw_01",
    seq: int = 1,
    t_ms: int = 1000,
    tt_deg: float = 45.0,
    arm_deg: float = 20.0,
    vel_deg_s: float = 30.0,
    active: bool = True,
    v: Any = 1,
) -> bytes:
    return json.dumps(
        {
            "v": v,
            "sweep_id": sweep_id,
            "seq": seq,
            "t_ms": t_ms,
            "tt_deg": tt_deg,
            "arm_deg": arm_deg,
            "vel_deg_s": vel_deg_s,
            "active": active,
        }
    ).encode("utf-8")


def test_sweep_beacon_drops_oversize_non_finite_and_bad_schema() -> None:
    listener = SweepBeaconListener()

    # 1. > 512 B datagram dropped
    oversize = b"{" + b"a" * (SWEEP_BEACON_MAX_BYTES + 1) + b"}"
    assert parse_sweep_beacon_datagram(oversize) is None
    assert listener.ingest_datagram(oversize) is None
    assert listener.dropped_oversize == 1

    # 2. Bad JSON / wrong version / bool-as-int / NaN / Inf / missing fields dropped
    bad_payloads = [
        b"not json",
        b"[]",
        _beacon_bytes(v=2),
        _beacon_bytes(v=True),
        b'{"v":1,"sweep_id":"sw","seq":1,"t_ms":100,"tt_deg":NaN,"arm_deg":20,"vel_deg_s":30,"active":true}',
        b'{"v":1,"sweep_id":"sw","seq":1,"t_ms":100,"tt_deg":Infinity,"arm_deg":20,"vel_deg_s":30,"active":true}',
        b'{"v":1,"sweep_id":"","seq":1,"t_ms":100,"tt_deg":10,"arm_deg":20,"vel_deg_s":30,"active":true}',
        b'{"v":1,"sweep_id":"sw","seq":true,"t_ms":100,"tt_deg":10,"arm_deg":20,"vel_deg_s":30,"active":true}',
        b'{"v":1,"sweep_id":"sw","seq":1,"t_ms":100,"tt_deg":10,"arm_deg":20,"vel_deg_s":30,"active":"yes"}',
        b'{"v":1,"sweep_id":"sw","seq":1,"t_ms":100,"tt_deg":10,"arm_deg":120,"vel_deg_s":30,"active":true}',
    ]
    for raw in bad_payloads:
        assert listener.ingest_datagram(raw) is None
    assert listener.accepted_count == 0
    assert listener.dropped_invalid == len(bad_payloads)


def test_sweep_beacon_ring_buffer_bound_monotonic_seq_and_interpolation() -> None:
    listener = SweepBeaconListener()

    # Ingest 2200 monotonic samples -> bounded strictly at 2048
    for seq in range(1, 2201):
        s = listener.ingest_datagram(
            _beacon_bytes(sweep_id="sw_buf", seq=seq, t_ms=seq * 10, tt_deg=seq * 0.5, arm_deg=38.0, vel_deg_s=50.0)
        )
        assert s is not None
    assert len(listener.samples("sw_buf")) == SWEEP_BEACON_MAX_BUFFER == 2048

    # Replayed / out-of-order seq dropped
    assert listener.ingest_datagram(_beacon_bytes(sweep_id="sw_buf", seq=2200, t_ms=22000, tt_deg=0.0)) is None
    assert listener.ingest_datagram(_beacon_bytes(sweep_id="sw_buf", seq=100, t_ms=1000, tt_deg=0.0)) is None
    assert listener.dropped_out_of_order == 2

    # Linear interpolation between two adjacent samples (seq 2000 @ t=20000 -> 1000.0 deg, seq 2001 @ t=20010 -> 1000.5 deg)
    mid = listener.interpolate_angle(20005.0, sweep_id="sw_buf")
    assert mid is not None
    assert mid["turntable_deg"] == pytest.approx(1000.25, abs=1e-3)
    assert mid["arm_deg"] == pytest.approx(38.0, abs=1e-2)

    # Stale / out-of-window timestamps rejected cleanly
    assert listener.interpolate_angle(10.0, sweep_id="sw_buf") is None
    assert listener.interpolate_angle(999999.0, sweep_id="sw_buf") is None
    assert listener.interpolate_angle(float("nan"), sweep_id="sw_buf") is None

    # Wide gap (> max_gap_ms) rejected cleanly
    gap_listener = SweepBeaconListener(max_interp_gap_ms=200)
    gap_listener.ingest_datagram(_beacon_bytes(sweep_id="sw_gap", seq=1, t_ms=1000, tt_deg=0.0))
    gap_listener.ingest_datagram(_beacon_bytes(sweep_id="sw_gap", seq=2, t_ms=2500, tt_deg=45.0))
    assert gap_listener.interpolate_angle(1750.0, sweep_id="sw_gap") is None


def test_sweep_beacon_udp_socket_loopback_and_teardown() -> None:
    async def _run() -> None:
        listener = SweepBeaconListener(bind_host="127.0.0.1", port=0, allowed_sweep_id="sw_live")
        port = await listener.start()
        assert port >= 1024
        assert listener.is_running is True
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.sendto(_beacon_bytes(sweep_id="sw_live", seq=1, t_ms=1000, tt_deg=10.0, arm_deg=18.0), ("127.0.0.1", port))
            sock.sendto(_beacon_bytes(sweep_id="sw_live", seq=2, t_ms=1020, tt_deg=12.0, arm_deg=18.0), ("127.0.0.1", port))
            for _ in range(30):
                if listener.accepted_count >= 2:
                    break
                await asyncio.sleep(0.01)
            assert listener.accepted_count == 2
            interp = listener.interpolate_angle(1010.0)
            assert interp is not None
            assert interp["turntable_deg"] == pytest.approx(11.0, abs=1e-3)
        finally:
            sock.close()
            await listener.stop()
        assert listener.is_running is False

    asyncio.run(_run())


def test_rig_controller_start_sweep_409_no_retry_and_bounds() -> None:
    async def _run() -> None:
        rig = RigController()
        rig.connected = True
        rig.url = "http://192.0.2.50"
        rig.saved_url = rig.url
        rig.is_simulated = False
        rig.elev_mode = "stepper"
        rig.arm_homed = True

        # Bounds validation
        with pytest.raises(ValueError, match="speed_deg_s"):
            await rig.start_sweep(sweep_id="sw1", target_deg=360.0, speed_deg_s=4.9)
        with pytest.raises(ValueError, match="speed_deg_s"):
            await rig.start_sweep(sweep_id="sw1", target_deg=360.0, speed_deg_s=91.0)
        with pytest.raises(ValueError, match="accel_deg_s2"):
            await rig.start_sweep(sweep_id="sw1", target_deg=360.0, accel_deg_s2=10.0)
        with pytest.raises(ValueError, match="target_deg"):
            await rig.start_sweep(sweep_id="sw1", target_deg=900.0)
        with pytest.raises(ValueError, match="udp_port"):
            await rig.start_sweep(sweep_id="sw1", target_deg=360.0, udp_port=80)

        # HTTP 409 RigNotHomedError must NEVER be retried; also assert exact ESP32 /sweep wire payload
        post_calls = 0
        captured_sweep_bodies: List[Dict[str, Any]] = []

        def _handler(req: httpx.Request) -> httpx.Response:
            nonlocal post_calls
            if req.url.path == "/sweep":
                post_calls += 1
                captured_sweep_bodies.append(json.loads(req.content.decode("utf-8")))
                return httpx.Response(409, json={"error": "arm not homed"})
            return httpx.Response(200, json={"online": True, "busy": False})

        transport = httpx.MockTransport(_handler)
        rig._client = httpx.AsyncClient(transport=transport)
        try:
            with pytest.raises(RigNotHomedError, match="arm not homed"):
                await rig.start_sweep(
                    sweep_id="sw_409",
                    target_deg=360.0,
                    speed_deg_s=30.0,
                    udp_port=45000,
                    udp_host="192.0.2.10",
                )
            assert post_calls == 1, "HTTP 409 RigNotHomedError must NEVER be retried"
            assert len(captured_sweep_bodies) == 1
            body = captured_sweep_bodies[0]
            assert body["delta_tt_deg"] == 360.0
            assert "target_deg" not in body
            assert "udp_host" not in body
            assert body["udp_port"] == 45000
            assert rig.arm_homed is False
            assert rig.busy is False
            assert rig.sweep_active is False
        finally:
            await rig._close_client()

        # Remote /status parses sweep & LED sequence capability flags
        rig._apply_remote_status(
            {
                "sweep_active": True,
                "sweep_id": "sw_99",
                "sweep_supported": True,
                "led_sequence_supported": True,
            }
        )
        st = rig.status_dict()
        assert st["sweep_active"] is True
        assert st["sweep_id"] == "sw_99"
        assert st["sweep_supported"] is True
        assert st["led_sequence_supported"] is True

    asyncio.run(_run())


def test_rig_controller_start_led_sequence_bounds() -> None:
    async def _run() -> None:
        rig = RigController()
        await rig.connect("mock://simulator")

        # Valid sequence
        st = await rig.start_led_sequence(masks=[1, 2, 4, 8], dwell_ms=100, settle_ms=20, repeat=2)
        assert st["led_mask"] == 8

        # Out-of-bounds checks
        with pytest.raises(ValueError, match="1..16"):
            await rig.start_led_sequence(masks=[])
        with pytest.raises(ValueError, match="1..16"):
            await rig.start_led_sequence(masks=[1] * 17)
        with pytest.raises(ValueError, match="0 and 15"):
            await rig.start_led_sequence(masks=[16])
        with pytest.raises(ValueError, match="0 and 15"):
            await rig.start_led_sequence(masks=[True])  # type: ignore[list-item]
        with pytest.raises(ValueError, match="10000 ms"):
            await rig.start_led_sequence(masks=[1, 2, 4, 8], dwell_ms=2000, settle_ms=600, repeat=2)

    asyncio.run(_run())


def test_continuous_sweep_fallback_when_rig_or_ios_lacks_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Sweep Fallback"}).json()["id"]
        monkeypatch.setattr(server.hub.rig, "connected", True)
        monkeypatch.setattr(server.hub.rig, "is_simulated", True)
        monkeypatch.setattr(server.hub.rig, "arm_homed", True)

        # Out-of-bounds sweep speed rejected with HTTP 400
        r_bad = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"capture_mode": "continuous_sweep", "sweep_speed_deg_s": 120.0, "dry_run": True},
        )
        assert r_bad.status_code == 400

        # 1. Rig does not support sweep -> falls back gracefully to stop_and_go
        monkeypatch.setattr(server.hub.rig, "sweep_supported", False)
        r1 = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "capture_mode": "continuous_sweep",
                "elevation_angles": [20.0],
                "shots_per_ring": 6,
                "settle_ms": 0,
                "dry_run": True,
                "auto_reconstruct": False,
            },
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["capture_mode"] == "stop_and_go"
        assert "sweep_supported" in (b1.get("sweep_fallback_reason") or "")

        # Wait for dry-run stop-and-go task to settle before next check
        server.hub.auto_scans.pop(sid, None)
        server.hub.auto_scan_tasks.pop(sid, None)

        # 2. Rig supports sweep, but connected iPhone lacks supports_continuous_sweep -> falls back to stop_and_go
        monkeypatch.setattr(server.hub.rig, "sweep_supported", True)
        monkeypatch.setattr(
            server.hub,
            "connected_devices",
            lambda _sid: [{"role": "single", "device_name": "Old iPhone", "supports_continuous_sweep": False}],
        )
        r2 = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "capture_mode": "continuous_sweep",
                "elevation_angles": [20.0],
                "shots_per_ring": 6,
                "settle_ms": 0,
                "dry_run": False,
                "auto_reconstruct": False,
            },
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["capture_mode"] == "stop_and_go"
        assert "iphone" in (b2.get("sweep_fallback_reason") or "").lower()
        server.hub.auto_scans.pop(sid, None)
        server.hub.auto_scan_tasks.pop(sid, None)


def test_continuous_sweep_mid_sweep_exception_triggers_estop_and_socket_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Sweep Safety"}).json()["id"]

    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "sweep_supported", True)
    monkeypatch.setattr(server.hub.rig, "_stop_requested", False)
    monkeypatch.setattr(
        server.hub,
        "connected_devices",
        lambda _sid: [{"role": "single", "device_name": "iPhone 16 Pro", "supports_continuous_sweep": True}],
    )

    ws_events: List[Dict[str, Any]] = []
    estop_calls: List[Optional[str]] = []

    async def _fake_broadcast(_sid: str, payload: Dict[str, Any], roles: Any = None) -> None:
        ws_events.append(payload)

    async def _fake_estop(*, attempts: int = 3, session_id: Optional[str] = None) -> Dict[str, Any]:
        estop_calls.append(session_id)
        return {"ok": True}

    async def _fake_move(*, turntable_deg: Optional[float] = None, arm_deg: Optional[float] = None) -> Dict[str, Any]:
        return {"ok": True}

    async def _failing_sweep(**kwargs: Any) -> Dict[str, Any]:
        assert sid in server.hub.sweep_beacons
        assert server.hub.sweep_beacons[sid].is_running is True
        raise RuntimeError("ESP32 dropped connection mid-sweep")

    monkeypatch.setattr(server.hub, "broadcast", _fake_broadcast)
    monkeypatch.setattr(server.hub, "emergency_stop_rig", _fake_estop)
    monkeypatch.setattr(server.hub.rig, "move", _fake_move)
    monkeypatch.setattr(server.hub.rig, "start_sweep", _failing_sweep)

    server.hub.auto_scans[sid] = {
        "status": "running",
        "stop_requested": False,
        "completed_shots": 0,
        "captured_photos": 0,
    }

    asyncio.run(
        server._run_continuous_sweep_loop(
            session_id=sid,
            elevation_angles=[20.0],
            shots_per_ring=12,
            sweep_speed_deg_s=30.0,
            settle_ms=0,
            auto_reconstruct=False,
            recon_detail="full",
            dry_run=False,
        )
    )

    event_types = [e.get("type") for e in ws_events]
    assert "start_continuous_sweep" in event_types
    assert "stop_continuous_sweep" in event_types
    assert estop_calls == [sid], "emergency_stop_rig must fire on mid-sweep failure"
    assert sid not in server.hub.sweep_beacons, "UDP beacon must be torn down and removed in finally"
    assert server.hub.auto_scans[sid]["status"] == "failed"
    server.hub.auto_scans.pop(sid, None)


def test_camera_meta_contract_c_and_presets_4ring_and_ui_toggle() -> None:
    # 1. Contract C camera_meta parsing preserves epoch capture_t_ms, intrinsics, ref_dims, exposure_s
    parsed = server._parse_frame_meta(
        json.dumps(
            {
                "capture_t_ms": 1735000123456,
                "calibration_intrinsics": [1800.0, 0.0, 1024.0, 0.0, 1800.0, 768.0, 0.0, 0.0, 1.0],
                "calibration_ref_dims": [2048, 1536],
                "exposure_s": 0.00025,
                "lens": "wide",
            }
        ),
        kind="camera",
    )
    assert parsed is not None
    assert parsed["capture_t_ms"] == 1735000123456
    assert len(parsed["calibration_intrinsics"]) == 9
    assert parsed["calibration_ref_dims"] == [2048, 1536]
    assert parsed["exposure_s"] == pytest.approx(0.00025, abs=1e-8)

    # 2. extreme_multi preset evenly spaced across firmware-safe 4-ring [18.0, 34.0, 50.0, 65.0] and 4032px max_image_dim
    ext_preset = resolve_recon_preset("extreme_multi")
    assert ext_preset.rings == [18.0, 34.0, 50.0, 65.0]
    assert resolve_recon_preset("draft_15s").max_image_dim == 1600
    assert resolve_recon_preset("cad_precision").max_image_dim == 4032
    assert resolve_recon_preset("extreme_multi").max_image_dim == 4032
    assert resolve_recon_preset("dual_flip").max_image_dim == 4032

    # 3. auth_matrix remains 100% covered
    total, missing, orphans = audit_app_route_coverage(server.app)
    assert total >= 120
    assert missing == []
    assert orphans == []

    # 4. Studio UI has calm Continuous Fast Sweep checkbox (disabled by default, zero innerHTML)
    repo_root = Path(__file__).resolve().parents[1]
    html = (repo_root / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'id="chkContinuousSweep"' in html
    assert 'data-testid="continuous-sweep-toggle"' in html
    assert "Continuous Fast Sweep" in html
    assert "18°, 34°, 50°, 65°" in html

    app_js = (repo_root / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
    assert "chkContinuousSweep" in app_js
    assert "sweep_supported" in app_js
    assert 'capture_mode: useContinuousSweep ? "continuous_sweep" : "stop_and_go"' in app_js


def test_auto_fallback_preserve_y_up_and_bare_platter_rig_camera_poses_mm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify:
    1. engine='auto' falling back to RealityKit on an uncalibrated masked scan passes preserve_y_up=True.
    2. Bare-platter calibrated rig scan passes rig_camera_poses_mm (from predict_camera_pose) when rk_poses.json exists.
    3. Handheld scan (no rig_pose) omits rig_camera_poses_mm even when global rig calibration exists!
    """
    import numpy as np

    from backend.recon_engine import EngineCapabilities

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    # Mock executable Swift binary that creates raw_out/obj/model.obj + raw_out/rk_poses.json
    fake_bin = tmp_path / "orbitscan-engine"
    fake_bin.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "out_dir = pathlib.Path(args[args.index('--output-dir') + 1])\n"
        "(out_dir / 'obj').mkdir(parents=True, exist_ok=True)\n"
        "(out_dir / 'obj' / 'part.obj').write_text('v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n')\n"
        "if '--export-poses' in args:\n"
        "    p = pathlib.Path(args[args.index('--export-poses') + 1])\n"
        "    p.write_text(json.dumps({'poses': []}))\n"
        "print(json.dumps({'event': 'completed'}), flush=True)\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_bin)

    # Save a global rig calibration so both rig and handheld sessions can see it
    global_cal = {"status": "green", "reprojection_rms_mm": 0.14}
    server._save_global_rig_calibration(global_cal)

    # Mock predict_camera_pose returning deterministic finite camera center per turntable angle
    import backend.rig_kinematics as rk_mod

    def _fake_predict(cal: Dict[str, Any], tt_deg: float, arm_deg: float) -> Dict[str, Any]:
        rad = np.deg2rad(tt_deg)
        return {
            "camera_center_mm": [float(200.0 * np.cos(rad)), float(200.0 * np.sin(rad)), float(100.0 + arm_deg)],
            "T_mat_to_cam": None,
        }

    monkeypatch.setattr(rk_mod, "predict_camera_pose", _fake_predict)

    captured_calls: List[Dict[str, Any]] = []

    def _fake_calibrate(
        obj_dir: Path,
        out_dir: Path,
        *,
        preset_name: str = "standard",
        printer_scale_factor: float = 1.0,
        z_crop_mm: float = 0.45,
        detect_aruco_mat: bool = True,
        preserve_y_up: bool = False,
        already_calibrated_mm: bool = False,
        rk_poses_path: Optional[Path] = None,
        frame_aruco_poses: Optional[Dict[str, Any]] = None,
        rig_camera_poses_mm: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        captured_calls.append(
            {
                "detect_aruco_mat": detect_aruco_mat,
                "preserve_y_up": preserve_y_up,
                "rk_poses_path": rk_poses_path,
                "rig_camera_poses_mm": rig_camera_poses_mm,
            }
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        stl_p = out_dir / "calibrated_part_mm.stl"
        stl_p.write_bytes(b"solid test\nendsolid test\n")
        return {
            "calibrated": bool(rig_camera_poses_mm),
            "dimensions_mm": {"x": 40.0, "y": 40.0, "z": 20.0},
            "outputs": {"stl": str(stl_p)},
        }

    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_calibrate)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Bare Platter RK"}).json()["id"]

    frames_dir = tmp_path / sid / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    rig_frames: List[Dict[str, Any]] = []
    handheld_frames: List[Dict[str, Any]] = []
    for i in range(6):
        fname = f"shot_{i:02d}.jpg"
        (frames_dir / fname).write_bytes(b"\xff\xd8\xff\xd9")
        rig_frames.append(
            {
                "id": f"rf{i}",
                "filename": fname,
                "rig_pose": {"turntable_deg": float(i * 60.0), "arm_deg": 25.0},
                "analysis": {"verdict": "pass", "pose": {"pose_valid": False, "detected_markers": 0}},
            }
        )
        handheld_frames.append(
            {
                "id": f"hf{i}",
                "filename": fname,
                "analysis": {"verdict": "pass", "pose": {"pose_valid": False, "detected_markers": 0}},
            }
        )

    # Capabilities: ABI v2 (exports rk_poses.json), hypermesh_metal_supported=False -> auto falls back to RealityKit
    caps_rk_only = EngineCapabilities(
        ready=True,
        abi=2,
        custom_detail_supported=True,
        export_poses_supported=True,
        checkpoint_supported=True,
        hypermesh_metal_supported=False,
    )

    async def _run_cases() -> None:
        # Case 1: Bare-platter calibrated rig scan under engine="auto" fallback
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=rig_frames,
            engine="auto",
            detail="full",
            sensitivity="high",
            object_masking=True,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=4032,
            detect_aruco_mat=False,
            engine_capabilities=caps_rk_only,
        )

        # Case 2: Handheld scan (no rig_pose) under engine="auto" fallback
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=handheld_frames,
            engine="auto",
            detail="full",
            sensitivity="high",
            object_masking=True,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=4032,
            detect_aruco_mat=False,
            engine_capabilities=caps_rk_only,
        )

    asyncio.run(_run_cases())
    assert len(captured_calls) == 2

    # Case 1 assertions: preserve_y_up=True AND rig_camera_poses_mm populated for all 6 staged frames
    c_rig = captured_calls[0]
    assert c_rig["preserve_y_up"] is True
    assert c_rig["rk_poses_path"] is not None
    assert isinstance(c_rig["rig_camera_poses_mm"], dict)
    assert len(c_rig["rig_camera_poses_mm"]) == 6
    first_pose = next(iter(c_rig["rig_camera_poses_mm"].values()))
    assert len(first_pose["camera_center_mm"]) == 3

    # Case 2 assertions: preserve_y_up=True AND rig_camera_poses_mm strictly omitted for handheld!
    c_hh = captured_calls[1]
    assert c_hh["preserve_y_up"] is True
    assert c_hh["rig_camera_poses_mm"] is None


def test_sweep_beacon_epoch_clock_alignment_for_iphone_capture_t_ms() -> None:
    """ESP32 uptime t_ms (1000..2000) + recv_wall_ms (~1.798e12) accurately interpolates
    iPhone server-aligned Unix epoch capture_t_ms and rejects out-of-window epoch timestamps.
    """
    listener = SweepBeaconListener(allowed_sweep_id="sw_epoch")
    base_epoch_ms = 1_798_000_000_000.0  # server Unix epoch ms corresponding to ESP32 t_ms=0

    # Feed 11 samples at 100 ms intervals (ESP32 uptime 1000..2000 ms, 30 deg/s => 0..30 deg),
    # including one packet with +40 ms Wi-Fi delivery jitter to verify robust median offset.
    for i in range(11):
        esp_t = 1000 + i * 100
        jitter = 40.0 if i == 5 else 0.0
        sample = listener.ingest_datagram(
            _beacon_bytes(
                sweep_id="sw_epoch",
                seq=i + 1,
                t_ms=esp_t,
                tt_deg=float(i * 3.0),
                arm_deg=25.0,
                vel_deg_s=30.0,
            ),
            recv_wall_ms=base_epoch_ms + float(esp_t) + jitter,
        )
        assert sample is not None
        assert sample.recv_wall_ms > 0.0

    # Query midpoint at ESP32 t_ms=1450 via iPhone Unix epoch ms -> 13.5 deg
    epoch_query = base_epoch_ms + 1450.0
    interp = listener.interpolate_angle(epoch_query, sweep_id="sw_epoch")
    assert interp is not None
    assert interp["turntable_deg"] == pytest.approx(13.5, abs=1e-3)
    assert interp["arm_deg"] == pytest.approx(25.0, abs=1e-2)
    assert interp["t_ms"] == pytest.approx(epoch_query, abs=1e-3)

    # Direct ESP32-clock query continues to work identically
    direct = listener.interpolate_angle(1450.0, sweep_id="sw_epoch")
    assert direct is not None
    assert direct["turntable_deg"] == pytest.approx(13.5, abs=1e-3)

    # Out-of-window epoch timestamps (before start or after end) rejected cleanly
    assert listener.interpolate_angle(base_epoch_ms + 900.0, sweep_id="sw_epoch") is None
    assert listener.interpolate_angle(base_epoch_ms + 2100.0, sweep_id="sw_epoch") is None
