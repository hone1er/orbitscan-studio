# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Arm Vibration Resonance Analyzer, Input Shaper API, IMU Settle Gate & Timeout Hardening."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.rig_vibration as rv
import backend.server as server


def test_sanitize_imu_samples_bounds_and_rejects_bad_entries() -> None:
    raw = [
        {"t_ms": 100.0, "gx": 5000.0, "gy": -5000.0, "gz": 1.25, "ax": 120.0, "ay": -2.0, "az": 0.5},
        {"t_ms": True, "gx": 1.0, "gy": 1.0, "gz": 1.0},
        {"t_ms": float("nan"), "gx": 1.0, "gy": 1.0, "gz": 1.0},
        {"t_ms": 110.0, "gx": float("inf"), "gy": 0.0, "gz": 0.0},
        "not-a-dict",
    ]
    clean = rv.sanitize_imu_samples(raw)
    assert len(clean) == 1
    assert clean[0]["gx"] == 2000.0
    assert clean[0]["gy"] == -2000.0
    assert clean[0]["ax"] == 100.0


def test_analyze_ringdown_recovers_frequency_damping_and_shaper_reduction() -> None:
    true_f = 4.2
    true_zeta = 0.055
    baseline = rv.generate_synthetic_ringdown_samples(
        freq_hz=true_f, damping=true_zeta, peak_deg_s=0.0, duration_s=1.0, seed=1
    )
    trials = [
        {
            "t_stop_ms": 0.0,
            "samples": rv.generate_synthetic_ringdown_samples(
                freq_hz=true_f, damping=true_zeta, peak_deg_s=7.2, duration_s=2.4, seed=10 + i
            ),
        }
        for i in range(2)
    ]
    res = rv.analyze_ringdown_trials(trials, baseline_samples=baseline)
    assert abs(res["freq_hz"] - true_f) <= 0.15, res
    assert abs(res["damping"] - true_zeta) <= 0.025, res
    assert res["recommended_shaper"] in ("zvd", "ei")
    assert res["predicted_reduction_pct"] >= 90.0
    assert res["snr"] > 5.0
    assert len(res["spectrum"]["freqs_hz"]) == len(res["spectrum"]["power_db"])
    assert len(res["spectrum"]["freqs_hz"]) <= 100

    # Shaper attenuation math: ZVD/EI strongly attenuate both nominal and ±15% off-frequency
    assert rv.simulate_shaper_reduction_pct(4.2, 0.055, "zvd") >= 95.0
    assert rv.simulate_shaper_reduction_pct(4.2 * 1.15, 0.055, "ei", shaper_freq_hz=4.2) >= 85.0
    assert rv.simulate_shaper_reduction_pct(4.2, 0.055, "none") == 0.0


def test_vibration_profile_persistence_refuses_symlink(tmp_path: Path) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    link = scans_dir / rv.VIBRATION_PROFILE_FILENAME
    link.symlink_to(outside)

    assert rv.load_rig_vibration_profile(scans_dir) is None
    with pytest.raises(ValueError, match="symlink"):
        rv.save_rig_vibration_profile(scans_dir, {"recommended_shaper": "zvd"})


@pytest.fixture()
def isolated_vib_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "vib-test-master-token")
    orig_rig = server.hub.rig
    rig = server.RigController(
        names_path_getter=lambda: scans_dir / "_rig_names.json",
        state_path_getter=lambda: scans_dir / "_rig_state.json",
    )
    monkeypatch.setattr(server.hub, "rig", rig)
    server.hub.vibration_state = {"active": False, "phase": "idle"}
    server.hub.vibration_stop_requested = False
    server.hub.imu_buffers.clear()
    server.hub.imu_last_rx_mono.clear()
    server.hub.imu_recording_target = None
    yield scans_dir, "vib-test-master-token"
    server.hub.rig = orig_rig
    server.hub.vibration_state = {"active": False, "phase": "idle"}
    server.hub.imu_buffers.clear()
    server.hub.imu_last_rx_mono.clear()
    server.hub.imu_recording_target = None


def test_vibration_endpoints_auth_guards_and_simulated_full_run(isolated_vib_env: tuple[Path, str]) -> None:
    scans_dir, tok = isolated_vib_env
    hdr = {"X-OrbitScan-Token": tok}
    client = TestClient(server.app, client=("127.0.0.1", 50000))

    # Auth matrix enforcement
    for method, path in (
        ("GET", "/api/rig/vibration/status"),
        ("POST", "/api/rig/vibration/calibrate"),
        ("POST", "/api/rig/vibration/apply"),
        ("POST", "/api/rig/vibration/stop"),
    ):
        r = client.request(method, path)
        assert r.status_code == 401, (method, path, r.status_code)

    # Disconnected rig returns 400
    assert client.post("/api/rig/vibration/calibrate", headers=hdr, json={}).status_code == 400

    # Connect simulated rig in XL stepper mode, unhomed first -> 409 guard on elevation test
    rig = server.hub.rig
    asyncio.run(rig.connect("mock://simulator"))
    rig.elev_mode = "stepper"
    rig.rig_profile = "xl_450"
    rig.arm_homed = False
    r_unhomed = client.post(
        "/api/rig/vibration/calibrate",
        headers=hdr,
        json={"test_turntable": True, "test_elevation": True},
    )
    assert r_unhomed.status_code == 409

    # Busy / active autoscan conflict -> 409
    rig.arm_homed = True
    server.hub.auto_scans["busy_sid"] = {"status": "running", "active": True}
    try:
        assert client.post("/api/rig/vibration/calibrate", headers=hdr, json={}).status_code == 409
        assert client.post("/api/rig/vibration/apply", headers=hdr, json={"shaper_type": "zvd", "tt_freq_hz": 4.1}).status_code == 409
    finally:
        server.hub.auto_scans.clear()

    # Full simulated vibration calibration with automatic shaper apply + verification
    r_ok = client.post(
        "/api/rig/vibration/calibrate",
        headers=hdr,
        json={"test_turntable": True, "test_elevation": True, "auto_apply": True, "verify_after": True},
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    prof = body["profile"]
    assert prof["applied_to_rig"] is True
    assert abs(prof["turntable"]["freq_hz"] - 4.1) <= 0.15
    assert abs(prof["elevation"]["freq_hz"] - 3.4) <= 0.15
    assert prof["verification"]["measured_reduction_pct"] >= 80.0
    assert (scans_dir / rv.VIBRATION_PROFILE_FILENAME).is_file()

    # Status reflects saved profile & active shaper
    r_st = client.get("/api/rig/vibration/status", headers=hdr)
    assert r_st.status_code == 200
    assert r_st.json()["shaper_supported"] is True
    assert r_st.json()["input_shaper"]["type"] in ("zvd", "ei")

    # Apply manual EI preset and disable
    r_apply = client.post(
        "/api/rig/vibration/apply",
        headers=hdr,
        json={"shaper_type": "ei", "tt_freq_hz": 4.5, "elev_freq_hz": 3.5, "damping": 0.06},
    )
    assert r_apply.status_code == 200
    assert r_apply.json()["input_shaper"] == {"type": "ei", "tt_freq_hz": 4.5, "elev_freq_hz": 3.5, "damping": 0.06}

    # Stop endpoint
    r_stop = client.post("/api/rig/vibration/stop", headers=hdr)
    assert r_stop.status_code == 200
    assert r_stop.json()["stopped"] is True


def test_real_rig_set_input_shaper_legacy_fw_and_supported_fw(isolated_vib_env: tuple[Path, str]) -> None:
    _scans_dir, _tok = isolated_vib_env
    sent: list[dict[str, Any]] = []

    class _FakeClient:
        is_closed = False

        async def post(self, url: str, json: Any = None, **_kw: Any) -> httpx.Response:
            sent.append({"url": url, "json": json})
            return httpx.Response(
                200,
                json={"online": True, "shaper_supported": True, "input_shaper": json["input_shaper"]},
                request=httpx.Request("POST", url),
            )

    rig = server.hub.rig
    rig.connected = True
    rig.is_simulated = False
    rig.url = "http://orbitscan-rig.local"
    rig._client = _FakeClient()  # type: ignore[assignment]
    rig.shaper_supported = False

    with pytest.raises(ValueError, match="v0.3.1"):
        asyncio.run(rig.set_input_shaper(shaper_type="zvd", tt_freq_hz=4.0))

    rig.shaper_supported = True
    st = asyncio.run(rig.set_input_shaper(shaper_type="zvd", tt_freq_hz=4.2, elev_freq_hz=3.5, damping=0.05))
    assert st["input_shaper"] == {"type": "zvd", "tt_freq_hz": 4.2, "elev_freq_hz": 3.5, "damping": 0.05}
    assert sent[0]["url"].endswith("/config")
    assert sent[0]["json"] == {
        "input_shaper": {"type": "zvd", "tt_freq_hz": 4.2, "elev_freq_hz": 3.5, "damping": 0.05}
    }


def test_wait_for_arm_settle_uses_live_imu_gate(isolated_vib_env: tuple[Path, str]) -> None:
    _scans_dir, _tok = isolated_vib_env
    rig = server.hub.rig
    rig.connected = True
    rig.is_simulated = False
    rig.rig_profile = "xl_450"

    async def _run() -> dict[str, Any]:
        # Pre-seed a quiet IMU buffer simulating an already-settled arm
        from collections import deque
        import time as _t

        now_ms = _t.time() * 1000.0
        server.hub.imu_buffers["s:1"] = deque(
            [{"t_ms": now_ms - 200 + i * 10, "gx": 0.04, "gy": 0.03, "gz": 0.02} for i in range(21)],
            maxlen=1500,
        )
        server.hub.imu_last_rx_mono["s:1"] = _t.monotonic()
        return await server._wait_for_arm_settle(is_arm_move=False, max_wait_s=2.0, still_hold_s=0.08)

    res = asyncio.run(_run())
    assert res["mode"] == "imu_gate"
    assert res["settled_imu"] is True
    assert res["elapsed_s"] < 0.8


def test_calibration_correspondences_saved_and_symlink_safe(isolated_vib_env: tuple[Path, str]) -> None:
    scans_dir, _tok = isolated_vib_env
    p = server._save_last_rig_cal_correspondences(
        [{"frame_id": "f1", "rig_pose": {"turntable_deg": 15.0, "arm_deg": 42.0}, "obj_pts_mm": [], "img_pts_px": [], "image_size": [4032, 3024], "K_init": [[2850, 0, 2016], [0, 2850, 1512], [0, 0, 1]]}],
        run_id="rcal_test1",
        mat_preset="xl_450",
    )
    assert p.name == "_rig_calibration_last_correspondences.json"
    assert p.is_file()
    p.unlink()
    outside = scans_dir.parent / "target.json"
    outside.write_text("{}", encoding="utf-8")
    p.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        server._save_last_rig_cal_correspondences([], run_id="rcal_test2", mat_preset="xl_450")


def test_rig_cal_aborts_after_two_consecutive_upload_timeouts(
    isolated_vib_env: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scans_dir, tok = isolated_vib_env
    hdr = {"X-OrbitScan-Token": tok}
    rig = server.hub.rig
    asyncio.run(rig.connect("mock://simulator"))
    rig.elev_mode = "stepper"
    rig.rig_profile = "xl_450"
    rig.arm_homed = True

    class _SilentPhoneWs:
        async def send_text(self, _text: str) -> None:
            return None

    server.hub.clients[server.RIG_CALIBRATION_WS_ID] = {
        _SilentPhoneWs(): {"role": "single", "device_name": "Silent iPhone", "ready": True}
    }
    monkeypatch.setattr(server, "_RIG_CAL_PRELOAD_SETTLE_S", 0.0)
    real_wait_for = asyncio.wait_for

    async def _fast_wait_for(aw: Any, timeout: float | None = None) -> Any:
        return await real_wait_for(aw, timeout=0.01 if (timeout or 0) >= 10.0 else timeout)

    monkeypatch.setattr(asyncio, "wait_for", _fast_wait_for)
    try:
        client = TestClient(server.app, client=("127.0.0.1", 50000))
        r = client.post("/api/rig/calibrate", headers=hdr, json={"mat_preset": "xl_450"})
        assert r.status_code == 400
        assert "2 consecutive timeouts" in r.json()["detail"]
        assert server.hub.calibration_state.get("timeout_shots") == 2
        assert "timeout" in str(server.hub.calibration_state.get("message") or "").lower()
    finally:
        server.hub.clients.pop(server.RIG_CALIBRATION_WS_ID, None)
