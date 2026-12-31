# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for Track AV-1 Active Vision Geometry, NBV Planner & Wireframe Overlay."""

from __future__ import annotations

import math
from pathlib import Path
import time
from typing import Any, Dict, List

import cv2
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend.active_vision import (
    VALID_ZOOM_STOPS,
    plan_nbv_mesh_views,
    project_cad_wireframe_on_photo,
    solve_aim_pose_for_feature,
    verify_part_stationary_on_platter,
)
from backend.calibration_mat import render_mat_png
from backend.rig_kinematics import predict_camera_pose, solve_rig_kinematics


# ---------------------------------------------------------------------------
# Helpers for deterministic synthetic fixtures
# ---------------------------------------------------------------------------


def _make_open_top_cup_mesh() -> trimesh.Trimesh:
    """Create a watertight hollow open-top box/cup sitting on z = 0 (60x60x50 mm, 6 mm walls)."""
    # Build as union/concatenation of 5 box slabs (bottom + 4 walls) or exact boolean difference
    outer = trimesh.creation.box(extents=[60.0, 60.0, 50.0])
    outer.apply_translation([0.0, 0.0, 25.0])
    inner = trimesh.creation.box(extents=[48.0, 48.0, 46.0])
    inner.apply_translation([0.0, 0.0, 29.0])
    try:
        cup = outer.difference(inner)
        if isinstance(cup, trimesh.Trimesh) and len(cup.faces) >= 12:
            return cup
    except Exception:
        pass

    # Fallback: explicit 5-slab hollow open-top box (zero external boolean dependency)
    slabs = [
        trimesh.creation.box(extents=[60.0, 60.0, 6.0], transform=trimesh.transformations.translation_matrix([0.0, 0.0, 3.0])),
        trimesh.creation.box(extents=[6.0, 60.0, 44.0], transform=trimesh.transformations.translation_matrix([27.0, 0.0, 28.0])),
        trimesh.creation.box(extents=[6.0, 60.0, 44.0], transform=trimesh.transformations.translation_matrix([-27.0, 0.0, 28.0])),
        trimesh.creation.box(extents=[48.0, 6.0, 44.0], transform=trimesh.transformations.translation_matrix([0.0, 27.0, 28.0])),
        trimesh.creation.box(extents=[48.0, 6.0, 44.0], transform=trimesh.transformations.translation_matrix([0.0, -27.0, 28.0])),
    ]
    return trimesh.util.concatenate(slabs)


def _make_synthetic_rig_calibration(radius_mm: float = 350.0) -> Dict[str, Any]:
    """Build a valid solved rig_calibration via `solve_rig_kinematics` for exact pose tests."""
    observations: List[Dict[str, Any]] = []
    pivot = np.array([0.0, 0.0, 0.0], dtype=np.float64)
    for arm_deg in (20.0, 40.0, 60.0):
        el = math.radians(arm_deg)
        for tt_deg in (0.0, 60.0, 120.0, 180.0, 240.0, 300.0):
            az = math.radians(tt_deg)
            cam_pos = np.array(
                [
                    radius_mm * math.cos(el) * math.cos(az),
                    radius_mm * math.cos(el) * math.sin(az),
                    radius_mm * math.sin(el),
                ],
                dtype=np.float64,
            )
            # Look-at rotation (OpenCV +Z forward, +X right, +Y down)
            fwd = (pivot - cam_pos) / np.linalg.norm(pivot - cam_pos)
            up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
            right = np.cross(fwd, up)
            right /= np.linalg.norm(right)
            down = np.cross(fwd, right)
            down /= np.linalg.norm(down)
            R_m2c = np.vstack([right, down, fwd])
            t_m2c = -(R_m2c @ cam_pos)
            T = np.eye(4, dtype=np.float64)
            T[:3, :3] = R_m2c
            T[:3, 3] = t_m2c
            observations.append(
                {
                    "turntable_deg": tt_deg,
                    "arm_deg": arm_deg,
                    "T_mat_to_cam": T.tolist(),
                }
            )
    cal = solve_rig_kinematics(
        observations,
        device_fingerprint={
            "phone_model": "synthetic_phone",
            "lens": "wide",
            "zoom_factor": 1.0,
            "rig_profile": "compact",
        },
    )
    cal["solved_intrinsics"] = {
        "K": [[1600.0, 0.0, 640.0], [0.0, 1600.0, 480.0], [0.0, 0.0, 1.0]],
        "dist_coeffs": [0.0, 0.0, 0.0, 0.0, 0.0],
        "image_size": [1280, 960],
    }
    return cal


def _make_look_at_T(cam_pos_mm: np.ndarray, look_at_mm: np.ndarray) -> np.ndarray:
    fwd = look_at_mm - cam_pos_mm
    fwd = fwd / np.linalg.norm(fwd)
    up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    right = np.cross(fwd, up)
    right = right / np.linalg.norm(right)
    down = np.cross(fwd, right)
    down = down / np.linalg.norm(down)
    R = np.vstack([right, down, fwd])
    t = -(R @ cam_pos_mm)
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = R
    T[:3, 3] = t
    return T


# ---------------------------------------------------------------------------
# 1. Tests for solve_aim_pose_for_feature
# ---------------------------------------------------------------------------


class TestSolveAimPoseForFeature:
    EXPECTED_KEYS = {
        "turntable_deg",
        "arm_deg",
        "zoom_factor",
        "torch_recommended",
        "incidence_deg",
        "expected_mm_per_px",
        "reachable",
        "fallback_note",
    }

    def test_nominal_fallback_and_normal_alignment(self) -> None:
        # Normal tilted 40 deg up along +Y axis -> turntable should aim near 90 deg, arm near 40 deg
        el = math.radians(40.0)
        res = solve_aim_pose_for_feature(
            [0.0, 0.0, 0.0],
            normal_xyz=[0.0, math.cos(el), math.sin(el)],
        )
        assert set(res.keys()) == self.EXPECTED_KEYS
        assert res["fallback_note"] is not None and "380" in res["fallback_note"]
        assert abs(res["turntable_deg"] - 90.0) < 0.5
        assert abs(res["arm_deg"] - 40.0) < 0.5
        assert res["incidence_deg"] < 0.5
        assert res["reachable"] is True
        assert res["torch_recommended"] is True  # arm_deg < 45.0
        assert res["zoom_factor"] == 1.0
        assert res["expected_mm_per_px"] > 0.0

    def test_canonical_to_mat_transform_rotates_target_and_normal(self) -> None:
        # Rotate +90 deg around Z: canonical +X normal becomes mat +Y normal (turntable ~90 deg)
        T_c2m = np.array(
            [
                [0.0, -1.0, 0.0, 5.0],
                [1.0, 0.0, 0.0, -2.0],
                [0.0, 0.0, 1.0, 10.0],
                [0.0, 0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        el = math.radians(52.0)
        res = solve_aim_pose_for_feature(
            [10.0, 0.0, 0.0],
            normal_xyz=[math.cos(el), 0.0, math.sin(el)],
            canonical_to_mat_4x4=T_c2m,
        )
        assert abs(res["turntable_deg"] - 90.0) < 3.0
        assert 45.0 <= res["arm_deg"] <= 60.0
        assert res["torch_recommended"] is False  # arm_deg >= 45 and upward normal
        assert res["reachable"] is True

        with pytest.raises(ValueError):
            solve_aim_pose_for_feature([0, 0, 0], canonical_to_mat_4x4=np.eye(3))
        bad_mat = np.eye(4)
        bad_mat[0, 3] = float("nan")
        with pytest.raises(ValueError):
            solve_aim_pose_for_feature([0, 0, 0], canonical_to_mat_4x4=bad_mat)

    def test_arm_bounds_clamp_and_torch_for_cavity_and_low_elev(self) -> None:
        # Top-facing normal [0, 0, 1] -> clamped at upper arm bound 65.0 deg, torch False
        res_top = solve_aim_pose_for_feature([0.0, 0.0, 20.0], normal_xyz=[0.0, 0.0, 1.0])
        assert res_top["arm_deg"] == pytest.approx(65.0, abs=1e-3)
        assert res_top["torch_recommended"] is False
        assert res_top["reachable"] is True

        # Horizontal normal [1, 0, 0] -> clamped at lower arm bound 15.0 deg, torch True
        res_side = solve_aim_pose_for_feature([25.0, 0.0, 15.0], normal_xyz=[1.0, 0.0, 0.0])
        assert res_side["arm_deg"] == pytest.approx(15.0, abs=1e-3)
        assert res_side["torch_recommended"] is True
        assert res_side["reachable"] is True

        # Downward-facing cavity normal -> torch True and unreachable from above platter
        res_under = solve_aim_pose_for_feature([0.0, 0.0, 30.0], normal_xyz=[0.0, 0.0, -1.0])
        assert 15.0 <= res_under["arm_deg"] <= 65.0
        assert res_under["torch_recommended"] is True
        assert res_under["reachable"] is False

        # Custom tighter arm bounds strictly respected
        res_custom = solve_aim_pose_for_feature(
            [0.0, 0.0, 0.0],
            normal_xyz=[0.0, 0.0, 1.0],
            arm_bounds_deg=(25.0, 50.0),
        )
        assert 25.0 <= res_custom["arm_deg"] <= 50.0
        assert res_custom["arm_deg"] == pytest.approx(50.0, abs=1e-3)

    def test_zoom_selection_prefer_and_feature_span(self) -> None:
        res_pref = solve_aim_pose_for_feature([10.0, 0.0, 10.0], prefer_zoom=1.9)
        assert res_pref["zoom_factor"] == 2.0
        assert res_pref["zoom_factor"] in VALID_ZOOM_STOPS

        # Small 18 mm boss should zoom in tightly (4.0x)
        res_small = solve_aim_pose_for_feature([0.0, 0.0, 10.0], feature_span_mm=18.0)
        assert res_small["zoom_factor"] == 4.0

        # Large 300 mm housing should pull back to 0.5x
        res_large = solve_aim_pose_for_feature([0.0, 0.0, 10.0], feature_span_mm=300.0)
        assert res_large["zoom_factor"] == 0.5

        assert res_small["expected_mm_per_px"] < res_large["expected_mm_per_px"]

    def test_rig_calibration_and_session_frames_orbit_paths(self) -> None:
        cal = _make_synthetic_rig_calibration(radius_mm=340.0)
        el = math.radians(35.0)
        az = math.radians(120.0)
        res_cal = solve_aim_pose_for_feature(
            [0.0, 0.0, 0.0],
            normal_xyz=[math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)],
            rig_calibration=cal,
        )
        assert res_cal["fallback_note"] is None
        assert res_cal["incidence_deg"] < 1.5
        assert res_cal["reachable"] is True

        # Session frames orbit fallback when rig_calibration is None
        frames = [
            {
                "rig_pose": {"turntable_deg": float(a), "arm_deg": 30.0},
                "analysis": {
                    "pose": {
                        "pose_valid": True,
                        "camera_center_mm": [
                            300.0 * math.cos(math.radians(30.0)) * math.cos(math.radians(a)),
                            300.0 * math.cos(math.radians(30.0)) * math.sin(math.radians(a)),
                            300.0 * math.sin(math.radians(30.0)),
                        ],
                    }
                },
            }
            for a in (0, 90, 180, 270)
        ]
        res_sf = solve_aim_pose_for_feature([30.0, 0.0, 10.0], normal_xyz=None, session_frames=frames)
        assert res_sf["fallback_note"] is not None and "300.0" in res_sf["fallback_note"]
        assert abs(res_sf["turntable_deg"] - 0.0) < 5.0 or abs(res_sf["turntable_deg"] - 360.0) < 5.0

        # Invalid/failed rig_calibration must fall back cleanly instead of trusting bad params
        bad_cal = dict(cal)
        bad_cal["valid"] = False
        bad_cal["status"] = "fail"
        res_bad = solve_aim_pose_for_feature([20.0, 0.0, 10.0], rig_calibration=bad_cal)
        assert res_bad["fallback_note"] is not None


# ---------------------------------------------------------------------------
# 2. Tests for plan_nbv_mesh_views
# ---------------------------------------------------------------------------


class TestPlanNbvMeshViews:
    def test_hollow_cup_shadowed_side_reduces_occlusion_and_respects_bounds(self, tmp_path: Path) -> None:
        cup = _make_open_top_cup_mesh()
        mesh_path = tmp_path / "open_cup.stl"
        cup.export(str(mesh_path))

        # Existing frames ONLY see the +X side at low elevation (20 deg), leaving -X side & interior shadowed
        existing_frames = [
            {
                "rig_pose": {"turntable_deg": tt, "arm_deg": 20.0},
                "analysis": {
                    "pose": {
                        "pose_valid": True,
                        "camera_center_mm": [
                            380.0 * math.cos(math.radians(20.0)) * math.cos(math.radians(tt)),
                            380.0 * math.cos(math.radians(20.0)) * math.sin(math.radians(tt)),
                            380.0 * math.sin(math.radians(20.0)),
                        ],
                    }
                },
            }
            for tt in (-15.0, 0.0, 15.0)
        ]

        t0 = time.perf_counter()
        plan = plan_nbv_mesh_views(
            mesh_path,
            existing_frames,
            max_views=8,
            arm_bounds_deg=(18.0, 62.0),
            min_views_threshold=2,
            prefer_closeup_zoom=1.5,
            enable_torch_below_deg=45.0,
        )
        elapsed_s = time.perf_counter() - t0
        assert elapsed_s < 2.0, f"NBV planning too slow: {elapsed_s:.2f}s"

        assert set(plan.keys()) == {"ok", "mesh_path", "total_samples", "visible_frac", "occluded_frac", "views"}
        assert plan["ok"] is True
        assert plan["total_samples"] <= 6000
        assert abs((plan["visible_frac"] + plan["occluded_frac"]) - 1.0) < 1e-3
        assert plan["occluded_frac"] > 0.35
        assert 1 <= len(plan["views"]) <= 8

        required_view_keys = {
            "turntable_deg",
            "arm_deg",
            "zoom_factor",
            "torch",
            "led_mask",
            "focus_mode",
            "reason",
            "target_xyz_mm",
            "expected_gain_pct",
        }
        for v in plan["views"]:
            assert set(v.keys()) == required_view_keys
            assert 18.0 <= v["arm_deg"] <= 62.0
            assert 0.0 <= v["turntable_deg"] < 360.0
            assert v["zoom_factor"] in VALID_ZOOM_STOPS
            assert v["torch"] is (v["arm_deg"] < 45.0)
            assert v["led_mask"] == 0
            assert v["focus_mode"] == "auto"
            assert isinstance(v["reason"], str) and len(v["reason"]) > 5
            assert len(v["target_xyz_mm"]) == 3
            assert v["expected_gain_pct"] > 0.0

        # Continuous prefer_closeup_zoom values in [0.5, 8.0] are preserved verbatim (not snapped to 4.0)
        plan_hi = plan_nbv_mesh_views(
            mesh_path,
            existing_frames,
            max_views=8,
            arm_bounds_deg=(18.0, 62.0),
            min_views_threshold=2,
            prefer_closeup_zoom=6.75,
        )
        assert any(v["zoom_factor"] == pytest.approx(6.75) for v in plan_hi["views"])

        # Verify minimal turntable motion ordering: circular travel cost is <= unsorted / worst-case sweep
        def _circ_travel(vs: List[Dict[str, Any]]) -> float:
            def _d(a: float, b: float) -> float:
                x = abs((a - b) % 360.0)
                return min(x, 360.0 - x)

            total = _d(0.0, vs[0]["turntable_deg"])
            for a, b in zip(vs, vs[1:], strict=False):
                total += _d(a["turntable_deg"], b["turntable_deg"])
            return total

        planned_travel = _circ_travel(plan["views"])
        assert planned_travel <= 360.0 + 1e-6

        # Re-evaluating coverage after adding the planned NBV views must significantly reduce occluded_frac
        augmented_frames = list(existing_frames) + [
            {"rig_pose": {"turntable_deg": v["turntable_deg"], "arm_deg": v["arm_deg"]}} for v in plan["views"]
        ]
        plan_after = plan_nbv_mesh_views(
            mesh_path,
            augmented_frames,
            max_views=4,
            arm_bounds_deg=(18.0, 62.0),
            min_views_threshold=2,
        )
        assert plan_after["occluded_frac"] < plan["occluded_frac"] - 0.15

    def test_max_views_clamped_to_24_and_symlink_refusal(self, tmp_path: Path) -> None:
        cup = _make_open_top_cup_mesh()
        real_mesh = tmp_path / "cup.stl"
        cup.export(str(real_mesh))

        plan = plan_nbv_mesh_views(real_mesh, session_frames=[], max_views=99)
        assert len(plan["views"]) <= 24

        link_mesh = tmp_path / "cup_link.stl"
        link_mesh.symlink_to(real_mesh)
        with pytest.raises(ValueError, match="symlink"):
            plan_nbv_mesh_views(link_mesh, session_frames=[])

    def test_fallback_without_accelerated_ray_engine_runs_fast(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import backend.active_vision as av

        sphere = trimesh.creation.icosphere(subdivisions=3, radius=35.0)
        sphere.apply_translation([0.0, 0.0, 35.0])
        mesh_path = tmp_path / "sphere.stl"
        sphere.export(str(mesh_path))

        monkeypatch.setattr(av, "_has_accelerated_ray_engine", lambda _m: False)
        t0 = time.perf_counter()
        plan = plan_nbv_mesh_views(mesh_path, session_frames=[], max_views=6)
        elapsed_s = time.perf_counter() - t0
        assert elapsed_s < 1.5
        assert plan["ok"] is True
        assert 1 <= len(plan["views"]) <= 6


# ---------------------------------------------------------------------------
# 3. Tests for project_cad_wireframe_on_photo
# ---------------------------------------------------------------------------


class TestProjectCadWireframeOnPhoto:
    def test_synthetic_cube_overlay_has_cyan_and_green_pixels(self, tmp_path: Path) -> None:
        cube = trimesh.creation.box(extents=[50.0, 50.0, 50.0])
        cube.apply_translation([0.0, 0.0, 25.0])
        mesh_path = tmp_path / "cube.stl"
        cube.export(str(mesh_path))

        w, h = 640, 480
        photo_rgb = np.full((h, w, 3), 24, dtype=np.uint8)
        photo_path = tmp_path / "photo.png"
        Image.fromarray(photo_rgb).save(photo_path)

        cam_pos = np.array([220.0, 180.0, 160.0], dtype=np.float64)
        T = _make_look_at_T(cam_pos, np.array([0.0, 0.0, 25.0], dtype=np.float64))
        K = np.array([[700.0, 0.0, w / 2.0], [0.0, 700.0, h / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)

        out_path = tmp_path / "overlay.png"
        res = project_cad_wireframe_on_photo(
            mesh_path,
            photo_path,
            out_path,
            T_mat_to_cam=T,
            K=K,
            zoom_factor=1.0,
        )

        assert set(res.keys()) == {
            "ok",
            "out_png_path",
            "edges_drawn",
            "crease_edges",
            "silhouette_edges",
            "image_size",
            "zoom_factor",
        }
        assert res["ok"] is True
        assert res["out_png_path"] == str(out_path)
        assert res["image_size"] == [w, h]
        assert res["crease_edges"] > 0
        assert res["silhouette_edges"] > 0
        assert res["edges_drawn"] >= 6
        assert out_path.is_file()

        # Verify nonzero bright cyan/green overlay pixels drawn on top of dark background
        out_img = np.asarray(Image.open(out_path).convert("RGB"))
        assert out_img.shape == (h, w, 3)
        green_or_cyan = (out_img[:, :, 1] > 180) & (out_img[:, :, 0] < 100)
        assert int(np.count_nonzero(green_or_cyan)) > 150

    def test_rig_calibration_projection_and_behind_camera_clipping(self, tmp_path: Path) -> None:
        cal = _make_synthetic_rig_calibration(radius_mm=340.0)
        pred = predict_camera_pose(cal, 45.0, 35.0)
        assert pred["T_mat_to_cam"] is not None

        # Cube + an extra edge extending behind camera to exercise near-plane z_cam <= 1.0 clipping
        cube = trimesh.creation.box(extents=[40.0, 40.0, 40.0])
        cube.apply_translation([0.0, 0.0, 20.0])
        mesh_path = tmp_path / "cube_cal.stl"
        cube.export(str(mesh_path))

        photo_path = tmp_path / "photo_cal.png"
        Image.fromarray(np.full((480, 640, 3), 30, dtype=np.uint8)).save(photo_path)
        out_path = tmp_path / "overlay_cal.png"

        res = project_cad_wireframe_on_photo(
            mesh_path,
            photo_path,
            out_path,
            rig_calibration=cal,
            turntable_deg=45.0,
            arm_deg=35.0,
            zoom_factor=1.5,
        )
        assert res["ok"] is True
        assert res["edges_drawn"] > 0
        assert res["zoom_factor"] == 1.5
        assert out_path.is_file()

        # Explicit behind-camera straddling + canonical_to_mat_4x4 test (z_cam <= 1.0 clipping)
        long_bar = trimesh.creation.box(extents=[30.0, 30.0, 400.0])
        bar_path = tmp_path / "bar.stl"
        long_bar.export(str(bar_path))
        # Camera outside bar at (50, -60, 40) looking at (0, +100, 0); bar spans y in [-200, +200]
        T_close = _make_look_at_T(np.array([50.0, -60.0, 40.0]), np.array([0.0, 100.0, 0.0]))
        T_c2m = np.eye(4, dtype=np.float64)
        # Rotate bar so long 400mm axis runs along Y from -200 to +200 (crossing camera at y=-60)
        T_c2m[:3, :3] = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])
        K_close = np.array([[600.0, 0.0, 320.0], [0.0, 600.0, 240.0], [0.0, 0.0, 1.0]])
        out_clip = tmp_path / "overlay_clipped.png"
        res_clip = project_cad_wireframe_on_photo(
            bar_path,
            photo_path,
            out_clip,
            T_mat_to_cam=T_close,
            K=K_close,
            canonical_to_mat_4x4=T_c2m,
        )
        assert res_clip["ok"] is True
        assert res_clip["edges_drawn"] > 0
        assert out_clip.is_file()

    def test_symlink_refusal_on_mesh_photo_and_output(self, tmp_path: Path) -> None:
        cube = trimesh.creation.box(extents=[30.0, 30.0, 30.0])
        real_mesh = tmp_path / "m.stl"
        cube.export(str(real_mesh))
        real_photo = tmp_path / "p.png"
        Image.fromarray(np.full((240, 320, 3), 20, dtype=np.uint8)).save(real_photo)
        real_out = tmp_path / "o.png"
        real_out.write_bytes(b"")

        T = _make_look_at_T(np.array([150.0, 150.0, 120.0]), np.zeros(3))
        K = np.array([[400.0, 0.0, 160.0], [0.0, 400.0, 120.0], [0.0, 0.0, 1.0]])

        link_mesh = tmp_path / "link_m.stl"
        link_mesh.symlink_to(real_mesh)
        with pytest.raises(ValueError, match="symlink"):
            project_cad_wireframe_on_photo(link_mesh, real_photo, tmp_path / "out1.png", T_mat_to_cam=T, K=K)

        link_photo = tmp_path / "link_p.png"
        link_photo.symlink_to(real_photo)
        with pytest.raises(ValueError, match="symlink"):
            project_cad_wireframe_on_photo(real_mesh, link_photo, tmp_path / "out2.png", T_mat_to_cam=T, K=K)

        link_out = tmp_path / "link_o.png"
        link_out.symlink_to(real_out)
        with pytest.raises(ValueError, match="symlink"):
            project_cad_wireframe_on_photo(real_mesh, real_photo, link_out, T_mat_to_cam=T, K=K)

        # Dangling symlink on out_png_path must also be refused before resolve/write
        dangling_out = tmp_path / "dangling_out.png"
        dangling_out.symlink_to(tmp_path / "nonexistent_target.png")
        with pytest.raises(ValueError, match="symlink"):
            project_cad_wireframe_on_photo(real_mesh, real_photo, dangling_out, T_mat_to_cam=T, K=K)

        # Symlinked parent directory (and nested ancestor) on input or output must be refused before mkdir/resolve
        real_dir = tmp_path / "real_dir"
        real_dir.mkdir()
        cube.export(str(real_dir / "nested_m.stl"))
        sym_dir = tmp_path / "sym_dir"
        sym_dir.symlink_to(real_dir)

        with pytest.raises(ValueError, match="symlink"):
            project_cad_wireframe_on_photo(sym_dir / "nested_m.stl", real_photo, tmp_path / "out_ok.png", T_mat_to_cam=T, K=K)
        with pytest.raises(ValueError, match="symlink"):
            project_cad_wireframe_on_photo(real_mesh, real_photo, sym_dir / "escaped_out.png", T_mat_to_cam=T, K=K)
        with pytest.raises(ValueError, match="symlink"):
            project_cad_wireframe_on_photo(
                real_mesh, real_photo, sym_dir / "new_subdir" / "escaped_out.png", T_mat_to_cam=T, K=K
            )
        assert not (real_dir / "new_subdir").exists()
        assert not (real_dir / "escaped_out.png").exists()


# ---------------------------------------------------------------------------
# 4. Tests for verify_part_stationary_on_platter
# ---------------------------------------------------------------------------


class TestVerifyPartStationaryOnPlatter:
    EXPECTED_KEYS = {"stationary", "shift_mm", "area_ratio", "method", "warning"}

    def test_identical_image_is_stationary_zero_shift(self, tmp_path: Path) -> None:
        img = np.full((480, 640, 3), 235, dtype=np.uint8)
        cv2.rectangle(img, (250, 180), (390, 300), (40, 45, 55), -1)
        ref_path = tmp_path / "ref.png"
        fresh_path = tmp_path / "fresh.png"
        Image.fromarray(img).save(ref_path)
        Image.fromarray(img).save(fresh_path)

        res = verify_part_stationary_on_platter(ref_path, fresh_path, max_shift_mm=3.0)
        assert set(res.keys()) == self.EXPECTED_KEYS
        assert res["stationary"] is True
        assert res["shift_mm"] == pytest.approx(0.0, abs=0.1)
        assert res["area_ratio"] == pytest.approx(1.0, abs=0.05)
        assert res["warning"] is None

    def test_shifted_silhouette_is_non_stationary_with_warning(self, tmp_path: Path) -> None:
        ref = np.full((480, 640, 3), 235, dtype=np.uint8)
        cv2.rectangle(ref, (240, 180), (360, 300), (35, 40, 50), -1)

        fresh = np.full((480, 640, 3), 235, dtype=np.uint8)
        # Shift part silhouette by +36 px in X (~11 mm at nominal scale)
        cv2.rectangle(fresh, (276, 180), (396, 300), (35, 40, 50), -1)

        ref_path = tmp_path / "ref_shift.png"
        fresh_path = tmp_path / "fresh_shift.png"
        Image.fromarray(ref).save(ref_path)
        Image.fromarray(fresh).save(fresh_path)

        res = verify_part_stationary_on_platter(ref_path, fresh_path, max_shift_mm=3.0)
        assert set(res.keys()) == self.EXPECTED_KEYS
        assert res["stationary"] is False
        assert res["shift_mm"] > 3.0
        assert res["area_ratio"] == pytest.approx(1.0, abs=0.1)
        assert isinstance(res["warning"], str) and len(res["warning"]) > 10

    def test_aruco_mat_anchored_stationarity_detection(self, tmp_path: Path) -> None:
        mat_rgb, _ = render_mat_png("standard", dpi=110)
        h, w = mat_rgb.shape[:2]
        cx, cy = w // 2, h // 2

        ref_img = mat_rgb.copy()
        cv2.circle(ref_img, (cx, cy), 45, (30, 35, 45), -1)

        moved_img = mat_rgb.copy()
        # Shift dark part by ~15 mm on the mat (at 110 dpi, 1 mm ≈ 4.33 px -> ~65 px)
        cv2.circle(moved_img, (cx + 65, cy), 45, (30, 35, 45), -1)

        ref_p = tmp_path / "mat_ref.png"
        moved_p = tmp_path / "mat_moved.png"
        Image.fromarray(ref_img).save(ref_p)
        Image.fromarray(moved_img).save(moved_p)

        res_same = verify_part_stationary_on_platter(ref_p, ref_p, preset_name="standard", max_shift_mm=3.0)
        assert res_same["stationary"] is True
        assert res_same["shift_mm"] == pytest.approx(0.0, abs=0.1)

        res_moved = verify_part_stationary_on_platter(ref_p, moved_p, preset_name="standard", max_shift_mm=3.0)
        assert res_moved["stationary"] is False
        assert res_moved["method"] == "aruco_silhouette"
        assert res_moved["shift_mm"] == pytest.approx(15.0, abs=1.5)
        assert res_moved["warning"] is not None

    def test_symlink_refusal_on_either_frame(self, tmp_path: Path) -> None:
        img = np.full((240, 320, 3), 200, dtype=np.uint8)
        real_a = tmp_path / "a.png"
        real_b = tmp_path / "b.png"
        Image.fromarray(img).save(real_a)
        Image.fromarray(img).save(real_b)

        link_a = tmp_path / "link_a.png"
        link_a.symlink_to(real_a)
        with pytest.raises(ValueError, match="symlink"):
            verify_part_stationary_on_platter(link_a, real_b)

        link_b = tmp_path / "link_b.png"
        link_b.symlink_to(real_b)
        with pytest.raises(ValueError, match="symlink"):
            verify_part_stationary_on_platter(real_a, link_b)
