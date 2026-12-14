# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Multi-Printer Profiles, 3D Fit Solver, XL 450 mm Tiled Mat, and AutoRig XL Gear Ratio."""

from __future__ import annotations

from pathlib import Path

import cv2
import pytest
from fastapi.testclient import TestClient

from backend import printer_profiles
from backend.calibration_mat import generate_calibration_mat_files
from backend.server import app


@pytest.fixture
def isolated_printer_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(printer_profiles, "SCANS_DIR", tmp_path)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_DEFAULT_PRINTER", raising=False)
    return tmp_path


def test_printers_catalog_and_default_persistence(isolated_printer_config: Path) -> None:
    expected_ids = {
        "bambu_h2s",
        "bambu_h2d_h2c",
        "bambu_x1c_p1s_a1",
        "bambu_a1_mini",
        "prusa_mk4s",
        "prusa_core_one",
        "prusa_xl",
        "creality_ender3_v3",
        "creality_k1_max",
        "creality_k2_plus",
        "voron_24_350",
        "elegoo_neptune4_max",
        "qidi_plus4",
        "anycubic_kobra3_max",
        "custom",
    }

    with TestClient(app) as client:
        r0 = client.get("/api/printers")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["default_printer_id"] == "bambu_h2d_h2c"
        by_id = {p["id"]: p for p in d0["printers"]}
        assert expected_ids.issubset(by_id.keys())
        assert by_id["bambu_h2s"]["build_volume_mm"] == [340.0, 320.0, 340.0]
        assert by_id["bambu_h2d_h2c"]["build_volume_mm"] == [325.0, 320.0, 320.0]
        assert by_id["creality_ender3_v3"]["can_print_compact_rig"] is True
        assert by_id["creality_ender3_v3"]["can_print_xl_rig_modular"] is True
        assert by_id["bambu_a1_mini"]["can_print_xl_rig_modular"] is False

        # Set default to Prusa CORE One and verify persistence on /api/printers & /api/system
        r1 = client.post("/api/printers/default", json={"printer_id": "prusa_core_one"})
        assert r1.status_code == 200
        assert r1.json()["default_printer_id"] == "prusa_core_one"
        assert (isolated_printer_config / "_printer_config.json").is_file()

        sys_data = client.get("/api/system").json()
        assert sys_data["default_printer"]["id"] == "prusa_core_one"
        assert "xl_450" in sys_data["presets"]

        # Set custom printer volume
        r2 = client.post(
            "/api/printers/default",
            json={"printer_id": "custom", "custom_volume_mm": [310, 290, 300]},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["default_printer_id"] == "custom"
        assert d2["custom_volume_mm"] == [310.0, 290.0, 300.0]
        assert d2["default_printer"]["build_volume_mm"] == [310.0, 290.0, 300.0]

        # Reject unknown printer_id & invalid custom volume
        assert client.post("/api/printers/default", json={"printer_id": "nonexistent_printer"}).status_code == 400
        assert (
            client.post("/api/printers/default", json={"printer_id": "custom", "custom_volume_mm": [-10, 200, 200]}).status_code
            == 400
        )


def test_printer_fit_flat_diagonal_and_438mm_overflow(isolated_printer_config: Path) -> None:
    with TestClient(app) as client:
        # 1. Flat fit: 180 x 120 x 45 mm on Bambu H2D (325 x 320 x 320)
        r_flat = client.post(
            "/api/printers/check-fit",
            json={"dimensions_mm": [180.0, 120.0, 45.0], "printer_id": "bambu_h2d_h2c"},
        )
        assert r_flat.status_code == 200
        f1 = r_flat.json()
        assert f1["fits"] is True
        assert f1["fits_flat"] is True
        assert f1["overflow_mm"] == 0.0

        # 2. 45° diagonal fit: 380 x 45 x 25 mm on Bambu H2D (325 x 320 x 320)
        r_diag = client.post(
            "/api/printers/check-fit",
            json={"dimensions_mm": [380.0, 45.0, 25.0], "printer_id": "bambu_h2d_h2c"},
        )
        assert r_diag.status_code == 200
        f2 = r_diag.json()
        assert f2["fits"] is True
        assert f2["fits_flat"] is False
        assert f2["fits_diagonal"] is True
        assert f2["recommended_rotation_deg"] > 0

        # 3. 438 mm motorcycle floorboard overflow on Bambu X1C (256 x 256 x 256)
        r_over = client.post(
            "/api/printers/check-fit",
            json={"dimensions_mm": [438.0, 95.0, 35.0], "printer_id": "bambu_x1c_p1s_a1"},
        )
        assert r_over.status_code == 200
        f3 = r_over.json()
        assert f3["fits"] is False
        assert f3["fits_flat"] is False
        assert f3["fits_diagonal"] is False
        assert f3["overflow_mm"] > 50.0
        assert "split" in f3["recommendation"].lower() or "exceed" in f3["recommendation"].lower()

        # 4. Same 438 mm narrow part fits diagonally on Elegoo Neptune 4 Max (420 x 420 x 480)
        r_max = client.post(
            "/api/printers/check-fit",
            json={"dimensions_mm": [438.0, 80.0, 35.0], "printer_id": "elegoo_neptune4_max"},
        )
        assert r_max.status_code == 200
        f4 = r_max.json()
        assert f4["fits"] is True
        assert f4["fits_diagonal"] is True


def test_xl_450_calibration_mat_generation_aruco_and_tiled_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    # 1. Generate xl_450 mat directly and verify 24/24 ArUco markers are detected cleanly
    files = generate_calibration_mat_files(tmp_path, preset_name="xl_450", paper="letter")
    assert files["pdf"].is_file() and files["pdf"].stat().st_size > 20_000
    assert files["png"].is_file()
    assert files["json"].is_file()

    img = cv2.imread(str(files["png"]))
    assert img is not None
    aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    det = cv2.aruco.ArucoDetector(aruco_dict, cv2.aruco.DetectorParameters())
    _, ids, _ = det.detectMarkers(img)
    assert ids is not None and len(ids) == 24, f"Expected 24 ArUco markers on xl_450 mat, got {0 if ids is None else len(ids)}"

    # 2. Download 3x3 tiled Letter, A4, and Poster PDFs via both query & path routes
    with TestClient(app) as client:
        for url in (
            "/api/calibration-mat?preset=xl_450&paper=letter",
            "/api/calibration-mat/xl_450/a4",
            "/api/calibration-mat/xl_450/poster",
        ):
            r = client.get(url)
            assert r.status_code == 200, f"GET {url} returned {r.status_code}"
            assert r.headers.get("content-type") == "application/pdf"
            assert r.content[:4] == b"%PDF"


def test_rig_elevation_gear_ratio_xl_and_compact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(app) as client:
        try:
            r_conn = client.post("/api/rig/connect", json={"url": "mock://simulator"})
            assert r_conn.status_code == 200
            d0 = r_conn.json()
            assert d0["elevation_gear_ratio"] == 1.0
            assert d0["rig_profile"] == "compact"
            assert d0["elev_mode"] == "servo"

            # Hardware safety interlock: changing gear ratio / elev_mode without confirm_hardware=True MUST return 400
            assert client.post("/api/rig/config", json={"elevation_gear_ratio": 10.0}).status_code == 400
            assert (
                client.post(
                    "/api/rig/config",
                    json={"elevation_gear_ratio": 10.0, "confirm_hardware": False},
                ).status_code
                == 400
            )
            assert client.post("/api/rig/config", json={"rig_profile": "xl_450"}).status_code == 400
            assert client.post("/api/rig/config", json={"elev_mode": "stepper"}).status_code == 400

            # Switch to AutoRig XL (All-Metal PG10 10:1 planetary NEMA 17 stepper) with confirm_hardware=True
            r_xl = client.post(
                "/api/rig/config",
                json={"rig_profile": "xl_450", "elev_mode": "stepper", "elevation_gear_ratio": 10.0, "confirm_hardware": True},
            )
            assert r_xl.status_code == 200
            d_xl = r_xl.json()
            assert d_xl["elev_mode"] == "stepper"
            assert d_xl["elevation_gear_ratio"] == 10.0
            assert d_xl["rig_profile"] == "xl_450"
            assert d_xl["arm_homed"] is False

            st = client.get("/api/rig/status").json()
            assert st["elev_mode"] == "stepper"
            assert st["elevation_gear_ratio"] == 10.0
            assert st["rig_profile"] == "xl_450"
            assert st["arm_homed"] is False
            assert "home_switch_triggered" in st

            # Unhomed stepper arm move MUST return HTTP 409; turntable-only move stays allowed
            r_unhomed = client.post("/api/rig/jog", json={"arm_deg": 35.0})
            assert r_unhomed.status_code == 409
            assert client.post("/api/rig/jog", json={"turntable_deg": 45.0}).status_code == 200

            # Safe pre-home direction probe (-3..+3 deg) works while unhomed WITHOUT setting arm_homed=True
            r_probe = client.post("/api/rig/jog", json={"arm_probe_deg": -2.0})
            assert r_probe.status_code == 200
            assert r_probe.json()["arm_homed"] is False
            # Out-of-range arm_probe_deg (> 3.0 deg) is rejected with HTTP 400
            assert client.post("/api/rig/jog", json={"arm_probe_deg": 5.0}).status_code == 400
            # Normal arm_deg still returns 409 after probe because arm is still unhomed
            assert client.post("/api/rig/jog", json={"arm_deg": 35.0}).status_code == 409

            # Homing clears the unhomed lock and allows arm moves
            r_home = client.post("/api/rig/jog", json={"home": True})
            assert r_home.status_code == 200
            assert r_home.json()["arm_homed"] is True
            r_arm = client.post("/api/rig/jog", json={"arm_deg": 35.0})
            assert r_arm.status_code == 200
            assert r_arm.json()["arm_deg"] == 35.0

            # Toggling elev_dir_invert requires confirm_hardware=True and clears arm_homed
            assert client.post("/api/rig/config", json={"elev_dir_invert": True}).status_code == 400
            r_inv = client.post(
                "/api/rig/config",
                json={"elev_dir_invert": True, "confirm_hardware": True},
            )
            assert r_inv.status_code == 200
            assert r_inv.json()["elev_dir_invert"] is True
            assert r_inv.json()["arm_homed"] is False
            assert client.post("/api/rig/jog", json={"arm_deg": 35.0}).status_code == 409

            # Reset elev_dir_invert back to False
            r_inv_off = client.post(
                "/api/rig/config",
                json={"elev_dir_invert": False, "confirm_hardware": True},
            )
            assert r_inv_off.status_code == 200
            assert r_inv_off.json()["elev_dir_invert"] is False

            # Switch planetary ratio to PG14 (13.73:1) -> clears arm_homed until re-homed
            r_pg14 = client.post(
                "/api/rig/config",
                json={"elev_mode": "stepper", "elevation_gear_ratio": 13.73, "confirm_hardware": True},
            )
            assert r_pg14.status_code == 200
            assert abs(r_pg14.json()["elevation_gear_ratio"] - 13.73) < 0.01
            assert r_pg14.json()["arm_homed"] is False

            # Switch back to Compact (Servo 1:1) via rig_profile with confirm_hardware=True
            r_cmp = client.post(
                "/api/rig/config",
                json={"rig_profile": "compact", "confirm_hardware": True},
            )
            assert r_cmp.status_code == 200
            assert r_cmp.json()["elev_mode"] == "servo"
            assert r_cmp.json()["elevation_gear_ratio"] == 1.0
            assert r_cmp.json()["rig_profile"] == "compact"

            # Reject out-of-range gear ratios (> 27.0) even with confirm_hardware=True
            assert (
                client.post(
                    "/api/rig/config",
                    json={"elevation_gear_ratio": 30.0, "confirm_hardware": True},
                ).status_code
                == 400
            )
        finally:
            client.post("/api/rig/disconnect")
