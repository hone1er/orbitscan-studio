# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contract tests for canonical iOS telemetry fixtures against OrbitScan Studio backend.

Verifies portrait (EXIF 6), landscape-left (EXIF 1), and landscape-right (EXIF 3)
orientation, gravity, LiDAR depth sidecar staging (`ae4e27d`), and `camera_azimuth_deg`
conventions documented in `docs/IOS_TELEMETRY_CONTRACT.md`.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from PIL import Image
import pytest

from backend.server import _parse_frame_meta, _photo_exif_orientation, _stage_depth_sidecar
from backend.vision_pipeline import (
    _extract_frame_radar_pose,
    _phone_motion_azimuth_deg,
    _phone_motion_elevation_deg,
    compute_coverage_radar,
)


# Canonical shared fixture cases matching docs/IOS_TELEMETRY_CONTRACT.md (orbitscan-ios @ 8e3511a)
CANONICAL_IOS_FIXTURES: List[Dict[str, Any]] = [
    {
        "name": "portrait_upright",
        "exif_orientation": 6,
        "video_rotation_angle": 90,
        "photo_sensor_size": (1280, 960),
        "photo_upright_size": (960, 1280),
        "depth_meta": {
            "width": 128,
            "height": 96,
            "is_filtered": True,
            "accuracy": "absolute",
            "gravity": [0.0, -0.866, -0.5],
            "pitch_deg": 60.0,
            "roll_deg": 0.0,
            "yaw_deg": 120.0,
            "camera_azimuth_deg": 120.0,
            "tilt_elevation_deg": 30,
        },
        "expected_staged_orientation_when_turned_upright": 6,
        "expected_elevation_deg": 30.0,
    },
    {
        "name": "landscape_left",
        "exif_orientation": 1,
        "video_rotation_angle": 0,
        "photo_sensor_size": (1280, 960),
        "photo_upright_size": (1280, 960),
        "depth_meta": {
            "width": 128,
            "height": 96,
            "is_filtered": True,
            "accuracy": "absolute",
            "gravity": [-0.866, 0.0, -0.5],
            "pitch_deg": 0.0,
            "roll_deg": -60.0,
            "yaw_deg": 30.0,
            "camera_azimuth_deg": 30.0,
            "tilt_elevation_deg": 30,
        },
        "expected_staged_orientation_when_turned_upright": 1,
        "expected_elevation_deg": 30.0,
    },
    {
        "name": "landscape_right",
        "exif_orientation": 3,
        "video_rotation_angle": 180,
        "photo_sensor_size": (1280, 960),
        "photo_upright_size": (1280, 960),
        "depth_meta": {
            "width": 128,
            "height": 96,
            "is_filtered": True,
            "accuracy": "absolute",
            "gravity": [0.866, 0.0, -0.5],
            "pitch_deg": 0.0,
            "roll_deg": 60.0,
            "yaw_deg": 300.0,
            "camera_azimuth_deg": 300.0,
            "tilt_elevation_deg": 30,
        },
        "expected_staged_orientation_when_turned_upright": 3,
        "expected_elevation_deg": 30.0,
    },
]


def _write_fixture_photo_and_depth(tmp_path: Path, case: Dict[str, Any]) -> Path:
    """Create a sensor-oriented JPEG with EXIF tag 274 + tightly packed Float32 depth sidecar."""
    stem = case["name"]
    photo = tmp_path / f"{stem}.jpg"
    sw, sh = case["photo_sensor_size"]
    img = Image.new("RGB", (sw, sh), color=(140, 150, 160))
    exif = Image.Exif()
    exif[274] = case["exif_orientation"]
    img.save(photo, format="JPEG", exif=exif.tobytes())

    dw = case["depth_meta"]["width"]
    dh = case["depth_meta"]["height"]
    depth_bin = tmp_path / f"{stem}_depth.bin"
    depth_json = tmp_path / f"{stem}_depth.json"
    np.full((dh, dw), 0.45, dtype="<f4").tofile(depth_bin)
    depth_json.write_text(json.dumps(case["depth_meta"]), encoding="utf-8")
    return photo


@pytest.mark.parametrize("case", CANONICAL_IOS_FIXTURES, ids=lambda c: c["name"])
def test_canonical_fixture_geometry_and_gravity_invariants(case: Dict[str, Any]) -> None:
    meta = case["depth_meta"]
    gx, gy, gz = meta["gravity"]

    # Gravity is a unit vector pointing downward along Earth gravity
    norm = math.sqrt(gx * gx + gy * gy + gz * gz)
    assert norm == pytest.approx(1.0, abs=1e-3)

    # Tilt elevation formula matches PrecisionCameraController: round(asin(|gz|) * 180 / pi)
    expected_tilt = int(round(math.asin(min(1.0, max(0.0, abs(gz)))) * 180.0 / math.pi))
    assert meta["tilt_elevation_deg"] == expected_tilt
    assert _phone_motion_elevation_deg(meta) == pytest.approx(case["expected_elevation_deg"])

    # Camera azimuth stays strictly inside [0, 360)
    az = _phone_motion_azimuth_deg(meta)
    assert az is not None
    assert 0.0 <= az < 360.0

    # Native LiDAR depth dimensions are always landscape sensor orientation (w > h)
    # and match sensor photo aspect ratio within RealityKit's 2% tolerance
    dw, dh = meta["width"], meta["height"]
    sw, sh = case["photo_sensor_size"]
    assert dw > dh
    assert abs((dw / dh) / (sw / sh) - 1.0) < 0.02

    # Upright display dimensions swap (w, h) iff EXIF orientation is in {5, 6, 7, 8}
    uw, uh = case["photo_upright_size"]
    if case["exif_orientation"] in (5, 6, 7, 8):
        assert (uw, uh) == (sh, sw)
    else:
        assert (uw, uh) == (sw, sh)


@pytest.mark.parametrize("case", CANONICAL_IOS_FIXTURES, ids=lambda c: c["name"])
def test_depth_sidecar_staging_preserves_exif_orientation(tmp_path: Path, case: Dict[str, Any]) -> None:
    src_dir = tmp_path / "src"
    stage_upright = tmp_path / "stage_upright"
    stage_raw = tmp_path / "stage_raw"
    src_dir.mkdir()
    stage_upright.mkdir()
    stage_raw.mkdir()

    photo = _write_fixture_photo_and_depth(src_dir, case)
    assert _photo_exif_orientation(photo) == case["exif_orientation"]

    # 1. When Studio turns photo upright (e.g., undistort/enhance), staged depth JSON gets EXIF orientation
    assert _stage_depth_sidecar(photo, stage_upright, turned_upright=True) is True
    staged_meta = json.loads((stage_upright / f"{case['name']}_depth.json").read_text(encoding="utf-8"))
    assert staged_meta["orientation"] == case["expected_staged_orientation_when_turned_upright"]
    assert staged_meta["gravity"] == case["depth_meta"]["gravity"]
    assert staged_meta["width"] == case["depth_meta"]["width"]
    assert staged_meta["height"] == case["depth_meta"]["height"]

    # Original source sidecar must NOT be mutated (hardlink safety)
    orig_meta = json.loads((src_dir / f"{case['name']}_depth.json").read_text(encoding="utf-8"))
    assert "orientation" not in orig_meta

    # 2. When photo is passed through untouched, depth JSON is linked/copied without injecting orientation
    assert _stage_depth_sidecar(photo, stage_raw, turned_upright=False) is True
    raw_meta = json.loads((stage_raw / f"{case['name']}_depth.json").read_text(encoding="utf-8"))
    assert "orientation" not in raw_meta
    assert raw_meta["gravity"] == case["depth_meta"]["gravity"]


def test_camera_azimuth_ccw_to_cw_radar_mapping_and_wraparound() -> None:
    # Fixtures represent a 90 deg CW walk around the object:
    # portrait (120 deg) -> landscape_left (30 deg, -90 CCW = +90 CW) -> landscape_right (300 deg, -180 CCW = +180 CW)
    frames = [
        {"motion_meta": dict(case["depth_meta"])}
        for case in CANONICAL_IOS_FIXTURES
    ]

    base_yaw = CANONICAL_IOS_FIXTURES[0]["depth_meta"]["camera_azimuth_deg"]
    poses = [
        _extract_frame_radar_pose(frame, base_yaw=base_yaw, use_manual_rig_az=False)
        for frame in frames
    ]
    assert poses[0] == pytest.approx((0.0, 30.0, "phone_sensor"))
    assert poses[1] == pytest.approx((90.0, 30.0, "phone_sensor"))
    assert poses[2] == pytest.approx((180.0, 30.0, "phone_sensor"))

    # Full radar aggregation across 12 bins (30 deg/bin): bins 0, 3, 6 populated in mid_low_el (22.5..38 deg)
    radar = compute_coverage_radar(frames, bins=12)
    assert radar["pose_source"] == "phone_sensor"
    assert radar["last_sector"]["source"] == "phone_sensor"
    assert radar["rings"]["mid_low_el"][0] == 1
    assert radar["rings"]["mid_low_el"][3] == 1
    assert radar["rings"]["mid_low_el"][6] == 1
    assert sum(radar["rings"]["all"]) == 3


@pytest.mark.parametrize("case", CANONICAL_IOS_FIXTURES, ids=lambda c: c["name"])
def test_parse_frame_meta_preserves_valid_gravity_vector(case: Dict[str, Any]) -> None:
    """Verify scalar telemetry fields and finite 3-float motion_meta.gravity survive `_parse_frame_meta`."""
    sample_motion = case["depth_meta"]
    parsed = _parse_frame_meta(json.dumps(sample_motion), kind="motion")
    assert parsed is not None
    assert parsed["camera_azimuth_deg"] == pytest.approx(sample_motion["camera_azimuth_deg"])
    assert parsed["tilt_elevation_deg"] == sample_motion["tilt_elevation_deg"]
    assert parsed["pitch_deg"] == pytest.approx(sample_motion["pitch_deg"])
    assert parsed["roll_deg"] == pytest.approx(sample_motion["roll_deg"])
    assert parsed["yaw_deg"] == pytest.approx(sample_motion["yaw_deg"])
    assert parsed["gravity"] == [round(float(v), 4) for v in sample_motion["gravity"]]


def test_parse_frame_meta_clamps_and_drops_invalid_gravity_values() -> None:
    """Reject malformed gravity values (non-list, len != 3, NaN/Inf, strings, bools) and camera_meta lists."""
    # Out-of-range finite floats are clamped to [-10.0, 10.0] and rounded to 4 decimals
    clamped = _parse_frame_meta(json.dumps({"gravity": [-25.123456, 0, 99.987654]}), kind="motion")
    assert clamped == {"gravity": [-10.0, 0.0, 10.0]}

    # Invalid values must be dropped while leaving valid sibling scalar fields intact
    invalid_payloads = [
        {"pitch_deg": 10.0, "gravity": "0,-1,0"},
        {"pitch_deg": 10.0, "gravity": 1.0},
        {"pitch_deg": 10.0, "gravity": None},
        {"pitch_deg": 10.0, "gravity": []},
        {"pitch_deg": 10.0, "gravity": [0.0, -1.0]},
        {"pitch_deg": 10.0, "gravity": [0.0, -1.0, 0.0, 0.0]},
        {"pitch_deg": 10.0, "gravity": [0.0, "bad", -1.0]},
        {"pitch_deg": 10.0, "gravity": [True, 0.0, -1.0]},
        {"pitch_deg": 10.0, "gravity": [0.0, False, -1.0]},
        {"pitch_deg": 10.0, "gravity": [0.0, None, -1.0]},
    ]
    for payload in invalid_payloads:
        parsed = _parse_frame_meta(json.dumps(payload), kind="motion")
        assert parsed == {"pitch_deg": 10.0}, f"Unexpected gravity acceptance for {payload!r}: {parsed!r}"

    # JSON NaN / Infinity tokens (Python json.loads parses them unless rejected by math.isfinite)
    for raw_nonfinite in (
        '{"pitch_deg": 10.0, "gravity": [0.0, NaN, -1.0]}',
        '{"pitch_deg": 10.0, "gravity": [Infinity, 0.0, -1.0]}',
        '{"pitch_deg": 10.0, "gravity": [0.0, -Infinity, -1.0]}',
    ):
        parsed = _parse_frame_meta(raw_nonfinite, kind="motion")
        assert parsed == {"pitch_deg": 10.0}, f"Non-finite gravity leaked for {raw_nonfinite!r}"

    # Arbitrary non-gravity list keys on motion_meta remain dropped
    other_list = _parse_frame_meta(json.dumps({"pitch_deg": 5.0, "matrix": [1.0, 2.0, 3.0]}), kind="motion")
    assert other_list == {"pitch_deg": 5.0}

    # camera_meta never accepts gravity list
    cam_gravity = _parse_frame_meta(json.dumps({"lens": "wide", "gravity": [0.0, -1.0, 0.0]}), kind="camera")
    assert cam_gravity == {"lens": "wide"}
