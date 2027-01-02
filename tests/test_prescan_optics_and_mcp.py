# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive tests for deterministic Pre-Scan Optics CV engine and Pre-Scan MCP tools."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import pytest

from backend import mcp_mesh_tools, prescan_optics
from backend.calibration_mat import get_aruco_dictionary


class _FakeHTTPResponse:
    def __init__(self, body: Dict[str, Any]) -> None:
        self._raw = json.dumps(body).encode("utf-8")

    def read(self, n: int = -1) -> bytes:
        return self._raw if n < 0 else self._raw[:n]

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *_exc: Any) -> bool:
        return False


def _make_synthetic_part_frame(
    *,
    width: int = 640,
    height: int = 480,
    bg_rgb: Tuple[int, int, int] = (224, 224, 224),
    part_box: Optional[Tuple[int, int, int, int]] = (200, 140, 440, 340),
    part_rgb: Tuple[int, int, int] = (55, 82, 130),
    add_texture: bool = True,
    glare_box: Optional[Tuple[int, int, int, int]] = None,
    aruco_corners: bool = False,
    outer_clutter: bool = False,
) -> np.ndarray:
    """Create a deterministic synthetic RGB frame for pre-scan CV testing."""
    img = np.empty((height, width, 3), dtype=np.uint8)
    img[:, :] = bg_rgb

    if outer_clutter:
        # Dark table clutter along far edges outside the ArUco platter ring
        img[:26, :90] = (30, 30, 30)
        img[height - 26 :, width - 90 :] = (25, 40, 25)

    if aruco_corners:
        aruco_dict = get_aruco_dictionary("DICT_5X5_250")
        marker_sz = 56
        placements = [
            (0, 42, 34),
            (5, width - 42 - marker_sz, 34),
            (10, width - 42 - marker_sz, height - 34 - marker_sz),
            (15, 42, height - 34 - marker_sz),
        ]
        for mid, mx, my in placements:
            # Matte white quiet zone around each marker
            pad = 8
            img[my - pad : my + marker_sz + pad, mx - pad : mx + marker_sz + pad] = (246, 246, 246)
            m_gray = cv2.aruco.generateImageMarker(aruco_dict, mid, marker_sz)
            img[my : my + marker_sz, mx : mx + marker_sz] = cv2.cvtColor(m_gray, cv2.COLOR_GRAY2RGB)

    if part_box is not None:
        x0, y0, x1, y1 = part_box
        img[y0:y1, x0:x1] = part_rgb
        if add_texture:
            # Deterministic crisp checker/rib lines inside part for high sharpness
            for xx in range(x0 + 12, x1 - 8, 18):
                cv2.line(img, (xx, y0 + 10), (xx, y1 - 10), (min(255, part_rgb[0] + 45), min(255, part_rgb[1] + 45), min(255, part_rgb[2] + 45)), 2)
            for yy in range(y0 + 12, y1 - 8, 18):
                cv2.line(img, (x0 + 10, yy), (x1 - 10, yy), (max(0, part_rgb[0] - 25), max(0, part_rgb[1] - 25), max(0, part_rgb[2] - 25)), 1)
        if glare_box is not None:
            gx0, gy0, gx1, gy1 = glare_box
            img[gy0:gy1, gx0:gx1] = (255, 255, 255)

    return img


def _make_probe_stub(
    *,
    zoom_factor: float,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    arm_deg: float = 30.0,
    turntable_deg: float = 0.0,
    mean_luma: float = 125.0,
    shadow_clipped_pct: float = 1.0,
    highlight_clipped_pct: float = 0.5,
    specular_glare_pct: float = 0.2,
    torch: bool = False,
    aruco_markers_visible: int = 8,
    roi_sharpness: float = 220.0,
) -> Dict[str, Any]:
    w = x1 - x0
    h = y1 - y0
    margins = {"left": x0, "right": 1.0 - x1, "top": y0, "bottom": 1.0 - y1}
    min_m = min(margins.values())
    return {
        "object_found": True,
        "zoom_factor": zoom_factor,
        "arm_deg": arm_deg,
        "turntable_deg": turntable_deg,
        "bbox": [x0, y0, x1, y1],
        "center": [(x0 + x1) / 2.0, (y0 + y1) / 2.0],
        "width_frac": w,
        "height_frac": h,
        "part_fill_pct": max(w, h) * 100.0,
        "edge_margins": margins,
        "min_edge_margin": min_m,
        "in_frame": min_m >= 0.03,
        "clipped_edges": [k for k, v in margins.items() if v < 0.03],
        "roi_sharpness": roi_sharpness,
        "edge_p95_sharpness": roi_sharpness * 1.3,
        "mean_luma": mean_luma,
        "shadow_clipped_pct": shadow_clipped_pct,
        "highlight_clipped_pct": highlight_clipped_pct,
        "specular_glare_pct": specular_glare_pct,
        "torch": torch,
        "torch_recommended": mean_luma < 80.0 and specular_glare_pct < 6.0,
        "aruco_markers_visible": aruco_markers_visible,
    }


# ---------------------------------------------------------------------------
# 1. Camera Capabilities Normalization
# ---------------------------------------------------------------------------


def test_normalize_camera_capabilities_defaults_and_aliases() -> None:
    defaults = prescan_optics.normalize_camera_capabilities(None)
    assert defaults["available_zooms"] == [0.5, 1.0, 1.5, 2.0, 3.0]
    assert defaults["min_zoom"] == pytest.approx(0.5)
    assert defaults["max_zoom"] == pytest.approx(5.0)
    assert defaults["supports_manual_focus"] is True
    assert defaults["supports_torch"] is True
    assert defaults["focal_lengths_mm"]["1"] == pytest.approx(24.0)
    assert defaults["focal_lengths_mm"]["2"] == pytest.approx(48.0)

    aliased = prescan_optics.normalize_camera_capabilities(
        {
            "zoom_stops": [3.0, 1.0, 0.5, 2.0, -1.0, "bad", 2.0],
            "min_zoom_factor": 0.5,
            "max_zoom_factor": 6.0,
            "focus_supported": False,
            "torch_available": False,
            "focal_lengths_mm": {"0.5": 13.0, "1": 24.0, "2": 48.0, "3": 77.0},
        }
    )
    assert aliased["available_zooms"] == [0.5, 1.0, 2.0, 3.0]
    assert aliased["min_zoom"] == pytest.approx(0.5)
    assert aliased["max_zoom"] == pytest.approx(6.0)
    assert aliased["supports_manual_focus"] is False
    assert aliased["supports_torch"] is False
    assert aliased["focal_lengths_mm"]["3"] == pytest.approx(77.0)


# ---------------------------------------------------------------------------
# 2. Synthetic Frame Analysis (analyze_prescan_probe)
# ---------------------------------------------------------------------------


def test_analyze_prescan_probe_centered_offcenter_clipped_and_empty() -> None:
    # A. Centered part
    img_centered = _make_synthetic_part_frame(part_box=(200, 140, 440, 340))
    res_c = prescan_optics.analyze_prescan_probe(img_centered, zoom_factor=1.0, arm_deg=30.0, turntable_deg=0.0)
    assert res_c["object_found"] is True
    assert res_c["in_frame"] is True
    assert res_c["clipped_edges"] == []
    assert res_c["center"][0] == pytest.approx(0.5, abs=0.02)
    assert res_c["center"][1] == pytest.approx(0.5, abs=0.02)
    assert res_c["width_frac"] == pytest.approx(240.0 / 640.0, abs=0.02)
    assert res_c["height_frac"] == pytest.approx(200.0 / 480.0, abs=0.02)
    assert res_c["part_fill_pct"] == pytest.approx((200.0 / 480.0) * 100.0, abs=2.5)
    assert res_c["min_edge_margin"] >= 0.25
    assert res_c["roi_sharpness"] > 50.0

    # B. Off-center part shifted right
    img_off = _make_synthetic_part_frame(part_box=(400, 160, 560, 320))
    res_off = prescan_optics.analyze_prescan_probe(img_off, zoom_factor=1.0)
    assert res_off["object_found"] is True
    assert res_off["in_frame"] is True
    assert res_off["center"][0] == pytest.approx(0.75, abs=0.02)
    assert res_off["edge_margins"]["right"] == pytest.approx(80.0 / 640.0, abs=0.02)
    assert res_off["edge_margins"]["left"] > 0.55

    # C. Clipped edge touching right border
    img_clip = _make_synthetic_part_frame(part_box=(460, 120, 640, 360))
    res_clip = prescan_optics.analyze_prescan_probe(img_clip, zoom_factor=1.5)
    assert res_clip["object_found"] is True
    assert res_clip["in_frame"] is False
    assert res_clip["min_edge_margin"] < 0.03
    assert "right" in res_clip["clipped_edges"]

    # D. Empty uniform platter
    img_empty = _make_synthetic_part_frame(part_box=None)
    res_empty = prescan_optics.analyze_prescan_probe(img_empty, zoom_factor=1.0)
    assert res_empty["object_found"] is False
    assert res_empty["in_frame"] is False
    assert res_empty["bbox"] is None
    assert res_empty["width_frac"] == 0.0


def test_analyze_prescan_probe_dark_scene_vs_glossy_glare_and_aruco_isolation() -> None:
    # A. Dark low-luma scene -> torch recommended
    img_dark = _make_synthetic_part_frame(
        bg_rgb=(54, 54, 58),
        part_box=(210, 140, 430, 340),
        part_rgb=(16, 18, 22),
        add_texture=False,
    )
    res_dark = prescan_optics.analyze_prescan_probe(img_dark, zoom_factor=1.0, torch=False)
    assert res_dark["object_found"] is True
    assert res_dark["mean_luma"] < 40.0
    assert res_dark["shadow_clipped_pct"] >= 50.0
    assert res_dark["specular_glare_pct"] == 0.0
    assert res_dark["torch_recommended"] is True

    # B. Glossy specular-glare scene -> torch NOT recommended
    img_glare = _make_synthetic_part_frame(
        bg_rgb=(215, 215, 215),
        part_box=(200, 130, 440, 350),
        part_rgb=(50, 70, 110),
        add_texture=False,
        glare_box=(265, 185, 375, 295),  # ~23% pure white specular glare hotspot inside part
    )
    res_glare = prescan_optics.analyze_prescan_probe(img_glare, zoom_factor=1.0, torch=True)
    assert res_glare["object_found"] is True
    assert res_glare["specular_glare_pct"] >= 15.0
    assert res_glare["highlight_clipped_pct"] >= 15.0
    assert res_glare["torch_recommended"] is False

    # C. ArUco platter isolation ignores markers and outer desk clutter
    img_mat = _make_synthetic_part_frame(
        bg_rgb=(242, 242, 242),
        part_box=(240, 170, 400, 310),
        part_rgb=(45, 75, 125),
        aruco_corners=True,
        outer_clutter=True,
    )
    res_mat = prescan_optics.analyze_prescan_probe(img_mat, zoom_factor=1.0, mat_preset="standard")
    assert res_mat["aruco_markers_visible"] == 4
    assert res_mat["object_found"] is True
    assert res_mat["segmentation_method"] == "aruco_platter"
    assert res_mat["width_frac"] == pytest.approx(160.0 / 640.0, abs=0.03)
    assert res_mat["height_frac"] == pytest.approx(140.0 / 480.0, abs=0.03)

    # D. Sharp vs blurred frame sharpness ranking
    img_sharp = _make_synthetic_part_frame(part_box=(200, 140, 440, 340), add_texture=True)
    img_blur = cv2.GaussianBlur(img_sharp, (15, 15), 4.0)
    r_s = prescan_optics.analyze_prescan_probe(img_sharp)
    r_b = prescan_optics.analyze_prescan_probe(img_blur)
    assert r_s["roi_sharpness"] > r_b["roi_sharpness"] * 4.0
    assert r_s["edge_p95_sharpness"] > r_b["edge_p95_sharpness"] * 4.0


# ---------------------------------------------------------------------------
# 3. Continuous Fine Zoom Recommendation (recommend_best_zoom)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target_zoom", "width_at_1x", "expected_profile"),
    [
        (1.35, 0.84 / 1.355, "standard_rear_1x"),
        (1.75, 0.84 / 1.755, "standard_rear_1x"),
        (2.42, 0.84 / 2.425, "close_2x_telephoto"),
    ],
)
def test_recommend_best_zoom_solves_fine_continuous_non_stop_values(
    target_zoom: float,
    width_at_1x: float,
    expected_profile: str,
) -> None:
    half = width_at_1x / 2.0
    probes = [
        _make_probe_stub(zoom_factor=1.0, x0=0.5 - half, y0=0.35, x1=0.5 + half, y1=0.65, turntable_deg=0.0),
        _make_probe_stub(zoom_factor=1.0, x0=0.5 - half * 0.8, y0=0.38, x1=0.5 + half * 0.8, y1=0.62, turntable_deg=90.0),
    ]
    rec = prescan_optics.recommend_best_zoom(
        probes,
        candidate_zooms=(0.5, 1.0, 1.5, 2.0, 3.0),
        min_zoom=0.5,
        max_zoom=5.0,
        min_edge_margin=0.07,
        max_fill_dim=0.84,
    )
    assert rec["recommended_zoom"] == pytest.approx(target_zoom, abs=0.01)
    assert rec["capture_profile"] == expected_profile
    assert rec["stays_in_frame_across_range"] is True
    assert rec["predicted_min_margin"] >= 0.07 - 1e-4
    assert rec["predicted_max_width_frac"] <= 0.84 + 1e-4
    assert rec["predicted_max_height_frac"] <= 0.84 + 1e-4
    assert isinstance(rec["nearest_optical_stop"], float)
    assert rec["digital_zoom_ratio"] >= 1.0

    # Verify optional snapping mode snaps down to a coarse stop while default stays continuous
    rec_snapped = prescan_optics.recommend_best_zoom(
        probes,
        candidate_zooms=(0.5, 1.0, 1.5, 2.0, 3.0),
        min_zoom=0.5,
        max_zoom=5.0,
        min_edge_margin=0.07,
        max_fill_dim=0.84,
        snap_to_optical_stops=True,
    )
    assert rec_snapped["recommended_zoom"] in (0.5, 1.0, 1.5, 2.0, 3.0)
    assert rec_snapped["recommended_zoom"] < rec["recommended_zoom"]


def test_recommend_best_zoom_respects_worst_case_offcenter_multi_angle_envelope() -> None:
    # Angle 0° is well-centered, but Angle 180° has an off-center protrusion reaching x1=0.75 (r=0.25)
    # Margin limit at r=0.25 with min_edge_margin=0.07: (0.5 - 0.07) / 0.25 = 1.72x
    probes = [
        _make_probe_stub(zoom_factor=1.0, x0=0.38, y0=0.38, x1=0.62, y1=0.62, arm_deg=20.0, turntable_deg=0.0),
        _make_probe_stub(zoom_factor=1.0, x0=0.45, y0=0.40, x1=0.75, y1=0.62, arm_deg=45.0, turntable_deg=180.0),
    ]
    rec = prescan_optics.recommend_best_zoom(probes, min_zoom=0.5, max_zoom=4.0, min_edge_margin=0.07, max_fill_dim=0.84)
    assert rec["recommended_zoom"] == pytest.approx(1.72, abs=0.01)
    assert rec["stays_in_frame_across_range"] is True
    assert rec["predicted_min_margin"] >= 0.07 - 1e-4
    # Confirm 2.0x would have violated margin on angle 180° (0.5 + 0.25*2 = 1.0 -> 0 margin)
    cand_2x = next(c for c in rec["evaluated_candidates"] if c["zoom_factor"] == pytest.approx(2.0))
    assert cand_2x["safe"] is False
    assert cand_2x["predicted_min_margin"] <= 0.01


# ---------------------------------------------------------------------------
# 4. Focus Sweep, Torch Selection, Calibration Need & Full Plan
# ---------------------------------------------------------------------------


def test_evaluate_focus_sweep_peak_close_zoom_bracketing_and_fallbacks() -> None:
    samples = [
        {"focus_position": 0.20, "roi_sharpness": 65.0},
        {"focus_position": 0.35, "roi_sharpness": 140.0},
        {"focus_position": 0.50, "roi_sharpness": 420.0},
        {"focus_position": 0.65, "roi_sharpness": 135.0},
        {"focus_position": 0.80, "roi_sharpness": 55.0},
    ]

    # Standard 1.0x with sharp single peak -> 1 plane manual focus
    f_1x = prescan_optics.evaluate_focus_sweep(samples, recommended_zoom=1.0)
    assert f_1x["focus_mode"] == "manual"
    assert f_1x["focus_position"] == pytest.approx(0.50)
    assert f_1x["focus_bracket_count"] == 1
    assert f_1x["focus_bracket_positions"] == []

    # Close zoom (2.42x >= 1.8x) -> 3-plane centered focus bracket clamped in [0.05, 0.95]
    f_close = prescan_optics.evaluate_focus_sweep(samples, recommended_zoom=2.42)
    assert f_close["focus_mode"] == "manual"
    assert f_close["focus_position"] == pytest.approx(0.50)
    assert f_close["focus_bracket_count"] == 3
    assert len(f_close["focus_bracket_positions"]) == 3
    assert f_close["focus_bracket_positions"][1] == pytest.approx(0.50)
    assert all(0.05 <= p <= 0.95 for p in f_close["focus_bracket_positions"])
    assert f_close["focus_bracket_positions"][0] < f_close["focus_bracket_positions"][1] < f_close["focus_bracket_positions"][2]

    # Broad curve at 1.0x -> also enables 3-plane focus bracketing
    broad_samples = [
        {"focus_position": 0.20, "roi_sharpness": 50.0},
        {"focus_position": 0.35, "roi_sharpness": 275.0},
        {"focus_position": 0.50, "roi_sharpness": 300.0},
        {"focus_position": 0.65, "roi_sharpness": 280.0},
        {"focus_position": 0.80, "roi_sharpness": 60.0},
    ]
    f_broad = prescan_optics.evaluate_focus_sweep(broad_samples, recommended_zoom=1.2)
    assert f_broad["focus_bracket_count"] == 3
    assert f_broad["broad_curve"] is True
    assert all(0.05 <= p <= 0.95 for p in f_broad["focus_bracket_positions"])

    # Near-edge peak clamps cleanly inside [0.05, 0.95]
    edge_samples = [{"focus_position": 0.04, "roi_sharpness": 350.0}, {"focus_position": 0.5, "roi_sharpness": 40.0}]
    f_edge = prescan_optics.evaluate_focus_sweep(edge_samples, recommended_zoom=2.0)
    assert all(0.05 <= p <= 0.95 for p in f_edge["focus_bracket_positions"])
    assert len(set(f_edge["focus_bracket_positions"])) == 3

    # Empty samples -> graceful auto fallback
    f_empty = prescan_optics.evaluate_focus_sweep([], recommended_zoom=1.0)
    assert f_empty["focus_mode"] == "auto"
    assert f_empty["focus_position"] is None
    assert f_empty["focus_bracket_count"] == 1


def test_select_torch_setting_never_keeps_torch_on_with_glare_blowout() -> None:
    # A. Dark torch-off vs cleanly exposed torch-on -> torch ON
    p_dark_off = _make_probe_stub(zoom_factor=1.0, x0=0.3, y0=0.3, x1=0.7, y1=0.7, mean_luma=42.0, shadow_clipped_pct=35.0, specular_glare_pct=0.0, torch=False)
    p_clean_on = _make_probe_stub(zoom_factor=1.0, x0=0.3, y0=0.3, x1=0.7, y1=0.7, mean_luma=128.0, shadow_clipped_pct=2.0, specular_glare_pct=0.8, torch=True)
    t_on = prescan_optics.select_torch_setting([p_dark_off, p_clean_on])
    assert t_on["torch"] is True
    assert t_on["auto_torch"] is False

    # B. Dark torch-off vs glossy glare-blowout torch-on -> torch MUST be OFF
    p_glare_on = _make_probe_stub(zoom_factor=1.0, x0=0.3, y0=0.3, x1=0.7, y1=0.7, mean_luma=155.0, shadow_clipped_pct=1.0, highlight_clipped_pct=18.0, specular_glare_pct=12.5, torch=True)
    t_veto = prescan_optics.select_torch_setting([p_dark_off, p_glare_on])
    assert t_veto["torch"] is False
    assert t_veto["auto_torch"] is False
    assert "glare" in t_veto["reason"].lower()


def test_assess_calibration_need_with_and_without_existing_calibration() -> None:
    # Zoom > 1.25 without calibration -> requires empty-platter calibration
    c_need = prescan_optics.assess_calibration_need(
        session_data={},
        rig_calibration=None,
        recommended_zoom=1.75,
        aruco_visible_at_zoom=6,
    )
    assert c_need["needs_part_removal_calibration"] is True
    assert c_need["has_existing_calibration"] is False

    # Low markers (< 4) even at 1.0x -> requires calibration
    c_low_m = prescan_optics.assess_calibration_need(
        session_data={},
        rig_calibration=None,
        recommended_zoom=1.0,
        aruco_visible_at_zoom=2,
    )
    assert c_low_m["needs_part_removal_calibration"] is True

    # Sufficient markers at 1.0x -> no calibration needed
    c_ok_1x = prescan_optics.assess_calibration_need(
        session_data={},
        rig_calibration=None,
        recommended_zoom=1.0,
        aruco_visible_at_zoom=8,
    )
    assert c_ok_1x["needs_part_removal_calibration"] is False

    # Valid rig_calibration satisfies zoomed-in scan without removing part
    valid_rig_cal = {
        "valid": True,
        "turntable": {"center_mm": [0.0, 0.0, 0.0], "axis_unit": [0.0, 0.0, 1.0]},
        "elevation_arm": {"pivot_mm": [0.0, -150.0, 50.0], "axis_unit": [1.0, 0.0, 0.0]},
        "camera_to_arm_extrinsic": {"offset_mm": [0.0, 0.0, 20.0]},
    }
    c_rig = prescan_optics.assess_calibration_need(
        session_data={},
        rig_calibration=valid_rig_cal,
        recommended_zoom=2.42,
        aruco_visible_at_zoom=0,
    )
    assert c_rig["has_existing_calibration"] is True
    assert c_rig["needs_part_removal_calibration"] is False

    # Valid prescan_scale_reference on session also satisfies zoomed-in scan
    c_ref = prescan_optics.assess_calibration_need(
        session_data={
            "prescan_scale_reference": {
                "source": "aruco_mat_prescan",
                "scale_mm_per_unit": 1001.2,
                "detected_markers": 10,
            }
        },
        rig_calibration=None,
        recommended_zoom=2.42,
        aruco_visible_at_zoom=0,
    )
    assert c_ref["has_existing_calibration"] is True
    assert c_ref["needs_part_removal_calibration"] is False

    # Failed rig calibration does NOT count as valid
    c_bad = prescan_optics.assess_calibration_need(
        session_data={},
        rig_calibration={"valid": False, "status": "fail"},
        recommended_zoom=2.0,
        aruco_visible_at_zoom=0,
    )
    assert c_bad["has_existing_calibration"] is False
    assert c_bad["needs_part_removal_calibration"] is True


def test_build_prescan_setup_plan_end_to_end() -> None:
    # Part filling 34.6% at 1.0x -> continuous zoom ~2.42x, close_2x_telephoto, 3-plane focus bracket
    half = (0.84 / 2.425) / 2.0
    probes = [
        _make_probe_stub(zoom_factor=1.0, x0=0.5 - half, y0=0.38, x1=0.5 + half, y1=0.62, mean_luma=52.0, shadow_clipped_pct=28.0, specular_glare_pct=0.0, torch=False, aruco_markers_visible=0),
        _make_probe_stub(zoom_factor=1.0, x0=0.5 - half, y0=0.38, x1=0.5 + half, y1=0.62, mean_luma=132.0, shadow_clipped_pct=2.0, specular_glare_pct=0.4, torch=True, aruco_markers_visible=0),
    ]
    focus_samples = [
        {"focus_position": 0.25, "roi_sharpness": 90.0},
        {"focus_position": 0.48, "roi_sharpness": 510.0},
        {"focus_position": 0.72, "roi_sharpness": 110.0},
    ]
    plan = prescan_optics.build_prescan_setup_plan(
        probes=probes,
        focus_samples=focus_samples,
        session_data={},
        rig_calibration=None,
        camera_capabilities={"available_zooms": [0.5, 1.0, 2.0, 3.0], "min_zoom": 0.5, "max_zoom": 5.0},
    )
    assert plan["object_found"] is True
    assert plan["zoom_factor"] == pytest.approx(2.42, abs=0.01)
    assert plan["capture_profile"] == "close_2x_telephoto"
    assert plan["focus_mode"] == "manual"
    assert plan["focus_position"] == pytest.approx(0.48)
    assert plan["focus_bracket_count"] == 3
    assert len(plan["focus_bracket_positions"]) == 3
    assert plan["torch"] is True
    assert plan["auto_torch"] is False
    assert plan["needs_part_removal_calibration"] is True
    assert isinstance(plan["calibration_reason"], str) and plan["calibration_reason"]
    assert isinstance(plan["summary"], str) and "2.42x" in plan["summary"]
    assert plan["diagnostics"]["nearest_optical_stop"] == pytest.approx(2.0)
    assert plan["diagnostics"]["digital_zoom_ratio"] == pytest.approx(1.21, abs=0.01)

    # Capability downgrades: camera without manual focus or torch
    plan_limited = prescan_optics.build_prescan_setup_plan(
        probes=probes,
        focus_samples=focus_samples,
        camera_capabilities={"supports_manual_focus": False, "supports_torch": False},
    )
    assert plan_limited["focus_mode"] == "auto"
    assert plan_limited["focus_position"] is None
    assert plan_limited["focus_bracket_count"] == 1
    assert plan_limited["torch"] is False


# ---------------------------------------------------------------------------
# 5. Pre-Scan Setup MCP Tools: Registration, Schema, Continuous Zoom & Proxy
# ---------------------------------------------------------------------------


PRESCAN_MCP_TOOLS = (
    "prescan_setup_status",
    "probe_prescan_view",
    "run_prescan_optics_analysis",
    "request_part_removal_calibration",
    "apply_prescan_optics",
)


def test_prescan_mcp_tools_registered_and_schemas_document_continuous_zoom() -> None:
    spec_by_name = {t["name"]: t for t in mcp_mesh_tools.MCP_TOOLS_SPEC}
    for name in PRESCAN_MCP_TOOLS:
        assert name in mcp_mesh_tools.TOOL_FUNCTIONS
        assert name in spec_by_name

    # JSON-RPC tools/list exposes all 5 prescan setup tools
    rpc_list = mcp_mesh_tools._handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert rpc_list is not None
    listed_names = {t["name"] for t in rpc_list["result"]["tools"]}
    assert set(PRESCAN_MCP_TOOLS).issubset(listed_names)

    # Probe and apply schemas explicitly document fine continuous zoom (0.01 precision)
    for zoom_tool in ("probe_prescan_view", "apply_prescan_optics"):
        spec = spec_by_name[zoom_tool]
        desc_low = spec["description"].lower()
        assert "continuous" in desc_low and "0.01" in desc_low
        z_prop = spec["inputSchema"]["properties"]["zoom_factor"]
        assert z_prop["type"] == "number"
        assert z_prop["minimum"] == pytest.approx(0.5)
        assert z_prop["maximum"] == pytest.approx(8.0)
        assert "enum" not in z_prop


def test_prescan_mcp_tools_http_dispatch_and_continuous_zoom_passthrough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: List[Dict[str, Any]] = []

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            body_raw = req.data.decode("utf-8") if req.data else None
            recorded.append(
                {
                    "method": req.get_method(),
                    "url": req.full_url,
                    "headers": {k.lower(): v for k, v in req.header_items()},
                    "body": json.loads(body_raw) if body_raw else None,
                    "timeout": timeout,
                }
            )
            return _FakeHTTPResponse({"ok": True, "echo_url": req.full_url})

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "prescan-secret-tok")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _FakeOpener())

    # 1. prescan_setup_status
    r1 = mcp_mesh_tools.prescan_setup_status("scan_ps_01")
    assert r1["ok"] is True

    # 2. probe_prescan_view with non-stop continuous zooms 1.35, 1.75, 2.42
    for z_val in (1.35, 1.75, 2.42):
        rp = mcp_mesh_tools.probe_prescan_view(
            "scan_ps_01",
            turntable_deg=45.0,
            arm_deg=30.0,
            zoom_factor=z_val,
            focus_mode="manual",
            focus_position=0.44,
            torch=False,
            ev_bias=-0.25,
            keep_optics=True,
        )
        assert rp["ok"] is True

    # 3. run_prescan_optics_analysis
    r3 = mcp_mesh_tools.run_prescan_optics_analysis(
        "scan_ps_01",
        probe_ids=["probe_1", "probe_2"],
        camera_capabilities={"available_zooms": [0.5, 1.0, 2.0, 3.0], "max_zoom": 5.0},
    )
    assert r3["ok"] is True

    # 4. request_part_removal_calibration
    r4 = mcp_mesh_tools.request_part_removal_calibration(
        "scan_ps_01",
        reason="2.42x crops perimeter ArUco markers; empty platter locks metric scale.",
        allow_override=True,
    )
    assert r4["ok"] is True

    # 5. apply_prescan_optics with non-stop continuous zooms 1.35, 1.75, 2.42 (also via JSON-RPC tools/call)
    for z_val in (1.35, 1.75, 2.42):
        rpc_resp = mcp_mesh_tools._handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {
                    "name": "apply_prescan_optics",
                    "arguments": {
                        "session_id": "scan_ps_01",
                        "zoom_factor": z_val,
                        "focus_mode": "manual",
                        "focus_position": 0.48,
                        "focus_bracket_count": 3,
                        "focus_bracket_positions": [0.34, 0.48, 0.62],
                        "torch": True,
                        "auto_torch": False,
                        "ev_bias": 0.25,
                        "capture_profile": "close_2x_telephoto" if z_val >= 1.8 else "standard_rear_1x",
                        "calibration_overridden": False,
                        "notes": f"Locked continuous zoom {z_val:.2f}x",
                        "start_queued_scan": True,
                    },
                },
            }
        )
        assert rpc_resp is not None
        assert rpc_resp["result"]["isError"] is False
        assert rpc_resp["result"]["structuredContent"]["ok"] is True

    assert len(recorded) == 9
    for rec in recorded:
        assert rec["headers"].get("x-orbitscan-token") == "prescan-secret-tok"

    assert recorded[0]["method"] == "GET"
    assert recorded[0]["url"] == "https://127.0.0.1:8443/api/sessions/scan_ps_01/prescan-setup/status"

    assert [recorded[i]["body"]["zoom_factor"] for i in (1, 2, 3)] == [1.35, 1.75, 2.42]
    assert recorded[1]["url"] == "https://127.0.0.1:8443/api/sessions/scan_ps_01/prescan-setup/probe"
    assert recorded[1]["body"]["keep_optics"] is True

    assert recorded[4]["url"] == "https://127.0.0.1:8443/api/sessions/scan_ps_01/prescan-setup/analyze"
    assert recorded[4]["body"]["probe_ids"] == ["probe_1", "probe_2"]

    assert recorded[5]["url"] == "https://127.0.0.1:8443/api/sessions/scan_ps_01/prescan-setup/request-calibration"
    assert recorded[5]["body"]["allow_override"] is True

    assert [recorded[i]["body"]["zoom_factor"] for i in (6, 7, 8)] == [1.35, 1.75, 2.42]
    assert recorded[6]["url"] == "https://127.0.0.1:8443/api/sessions/scan_ps_01/prescan-setup/apply"
    assert recorded[8]["body"]["focus_bracket_positions"] == [0.34, 0.48, 0.62]
    assert recorded[8]["body"]["start_queued_scan"] is True


def test_prescan_mcp_tools_validation_ssrf_and_error_scrubbing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://evil.example:8443")
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *_h: (_ for _ in ()).throw(AssertionError("Must block SSRF before network")),
    )
    with pytest.raises(ValueError, match="loopback"):
        mcp_mesh_tools.prescan_setup_status("scan_ok")

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    with pytest.raises(ValueError):
        mcp_mesh_tools.probe_prescan_view("../escape")
    with pytest.raises(ValueError, match="zoom_factor"):
        mcp_mesh_tools.probe_prescan_view("scan_ok", zoom_factor=0.49)
    with pytest.raises(ValueError, match="zoom_factor"):
        mcp_mesh_tools.probe_prescan_view("scan_ok", zoom_factor=8.01)
    with pytest.raises(ValueError, match="arm_deg"):
        mcp_mesh_tools.probe_prescan_view("scan_ok", arm_deg=70.0)
    with pytest.raises(ValueError, match="torch"):
        mcp_mesh_tools.probe_prescan_view("scan_ok", torch="yes")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="reason"):
        mcp_mesh_tools.request_part_removal_calibration("scan_ok", reason="   ")
    with pytest.raises(ValueError, match="focus_bracket_count"):
        mcp_mesh_tools.apply_prescan_optics("scan_ok", zoom_factor=1.75, focus_bracket_count=6)
    with pytest.raises(ValueError, match="focus_bracket_positions"):
        mcp_mesh_tools.apply_prescan_optics("scan_ok", zoom_factor=1.75, focus_bracket_count=3, focus_bracket_positions=[0.5])

    # Verify HTTP error scrubs ORBITSCAN_API_TOKEN
    secret_tok = "prescan-ultra-secret-42"

    class _ErrOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> Any:
            err_body = json.dumps({"detail": f"Denied; leaked {secret_tok}"}).encode("utf-8")
            raise urllib.error.HTTPError(req.full_url, 409, "Conflict", hdrs={}, fp=io.BytesIO(err_body))

    monkeypatch.setenv("ORBITSCAN_API_TOKEN", secret_tok)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _ErrOpener())
    err_res = mcp_mesh_tools.apply_prescan_optics("scan_ok", zoom_factor=1.75)
    assert err_res["ok"] is False
    assert err_res["status_code"] == 409
    assert secret_tok not in json.dumps(err_res)
    assert "[REDACTED]" in json.dumps(err_res)


def test_prescan_mcp_probe_image_content_cli_strip_and_planned_optics(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify probe_prescan_view attaches MCP JPEG image blocks, strips them in --cli, and forwards planned_optics."""
    scans_dir = tmp_path / "scans"
    probe_dir = scans_dir / "scan_img_01" / "prescan_probes"
    probe_dir.mkdir(parents=True, exist_ok=True)
    probe_path = probe_dir / "prescan_abc.jpg"
    from PIL import Image

    Image.new("RGB", (64, 48), (120, 150, 180)).save(probe_path, format="JPEG", quality=85)

    recorded: List[Dict[str, Any]] = []

    class _ImgOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> Any:
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            recorded.append({"url": req.full_url, "body": body})
            if req.full_url.endswith("/probe"):
                return _FakeHTTPResponse(
                    {
                        "ok": True,
                        "probe": {
                            "id": "psp_1",
                            "saved_path": "prescan_probes/prescan_abc.jpg",
                            "optics": {"zoom_factor": 1.62},
                        },
                    }
                )
            return _FakeHTTPResponse({"ok": True})

    monkeypatch.setenv("ORBITSCAN_SCANS_DIR", str(scans_dir))
    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "tok-img")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _ImgOpener())

    rpc_resp = mcp_mesh_tools._handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "probe_prescan_view",
                "arguments": {"session_id": "scan_img_01", "zoom_factor": 1.62, "include_cv_metrics": False},
            },
        }
    )
    assert rpc_resp is not None
    content = rpc_resp["result"]["content"]
    assert any(c.get("type") == "image" and c.get("mimeType") == "image/jpeg" and c.get("data") for c in content)
    assert "_mcp_image_content" not in rpc_resp["result"]["structuredContent"]
    assert recorded[0]["body"]["include_cv_metrics"] is False

    # --cli mode strips _mcp_image_content cleanly
    assert mcp_mesh_tools.main(["--cli", "probe_prescan_view", "--args", json.dumps({"session_id": "scan_img_01", "zoom_factor": 1.62})]) == 0

    # request_part_removal_calibration forwards planned_optics
    r_cal = mcp_mesh_tools.request_part_removal_calibration(
        "scan_img_01",
        reason="Need empty platter scale.",
        allow_override=True,
        planned_optics={"zoom_factor": 1.62, "focus_mode": "auto"},
    )
    assert r_cal["ok"] is True
    assert recorded[-1]["body"]["planned_optics"] == {"zoom_factor": 1.62, "focus_mode": "auto"}


def test_recommend_best_zoom_filters_glare_and_snaps_ultrawide_below_1x() -> None:
    """Ignore tiny glare-only fragment probes, snap <1.0x back-out to 0.50 stop, keep >=1.0x continuous."""
    # 1. Tiny glare corner fragment (0.4% area, 61.7% highlight clipped) must not force zoom-out when valid probe exists
    glare_probe = {
        **_make_probe_stub(zoom_factor=1.0, x0=0.0, y0=0.0, x1=0.19, y1=0.064, highlight_clipped_pct=61.7),
        "part_area_pct": 0.41,
        "in_frame": False,
        "clipped_edges": ["left", "top"],
    }
    good_probe = {
        **_make_probe_stub(zoom_factor=1.0, x0=0.32, y0=0.28, x1=0.68, y1=0.72),
        "part_area_pct": 16.0,
    }
    res_glare = prescan_optics.recommend_best_zoom(
        [glare_probe, good_probe],
        candidate_zooms=(0.5, 1.0, 2.0, 3.0),
        min_zoom=0.5,
        max_zoom=5.0,
    )
    assert res_glare["recommended_zoom"] > 1.0

    # 2. Real clipped part at 1.0x with ultra-wide stop available snaps cleanly to 0.50 (not 0.86!)
    clipped_part = {
        **_make_probe_stub(zoom_factor=1.0, x0=0.02, y0=0.10, x1=0.98, y1=0.90),
        "part_area_pct": 48.0,
        "in_frame": False,
        "clipped_edges": ["left", "right"],
    }
    res_uw = prescan_optics.recommend_best_zoom(
        [clipped_part],
        candidate_zooms=(0.5, 1.0, 2.0, 3.0),
        min_zoom=0.5,
        max_zoom=5.0,
    )
    assert res_uw["recommended_zoom"] == 0.5
