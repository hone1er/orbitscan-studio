# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for Iteration 2 non-bridging bottom closure and Stage-2 ortho marker gate."""

from __future__ import annotations

import math
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import trimesh

from backend import mesh_metrology
from backend.cad_cleanup import close_mesh_watertight


def _build_two_ear_arch_with_open_bottom_loop() -> trimesh.Trimesh:
    """Create a single connected 2-ear arch shell whose bottom open loop spans empty air.

    Two narrow mounting ears (30x12 mm each, separated by an 80 mm air gap) carry an upper arch
    at Z = 16..40 mm, joined at Z = 0..1.2 mm by a thin lip (simulating RealityKit fusing dark
    shadow under the arch down to Z = 0). Removing the downward face at Z = 0 leaves ONE connected
    component with ONE giant 30x92 = 2760 mm^2 open bottom loop, while slicing at Z = 3.5 mm cuts
    cleanly through ONLY the 2 disjoint ears (720 mm^2, slice_components == 2, ratio == 3.83).
    """
    ear_l = trimesh.creation.box(extents=[30.0, 12.0, 40.0])
    ear_l.apply_translation([0.0, -40.0, 20.0])
    ear_r = trimesh.creation.box(extents=[30.0, 12.0, 40.0])
    ear_r.apply_translation([0.0, 40.0, 20.0])
    arch = trimesh.creation.box(extents=[30.0, 92.0, 24.0])
    arch.apply_translation([0.0, 0.0, 28.0])
    base_bridge = trimesh.creation.box(extents=[30.0, 92.0, 1.2])
    base_bridge.apply_translation([0.0, 0.0, 0.6])
    shell = trimesh.boolean.union([ear_l, ear_r, arch, base_bridge])

    keep_mask = ~((shell.face_normals[:, 2] < -0.9) & (shell.triangles_center[:, 2] <= 0.1))
    return shell.submesh([np.where(keep_mask)[0]], append=True)


def test_open_box_still_caps_watertight() -> None:
    box = trimesh.creation.box(extents=[80.0, 60.0, 40.0])
    box.apply_translation([0.0, 0.0, 20.0])
    keep = np.where(box.face_normals[:, 2] > -0.9)[0]
    open_box = box.submesh([keep], append=True)

    closed, info = close_mesh_watertight(open_box, taubin_iterations=0)
    assert info["is_watertight"] is True
    assert info["closure_method"] == "planar_earclip_cap"
    assert info["arch_bridge_guard"]["detected"] is False
    assert abs(float(closed.volume)) == pytest.approx(80.0 * 60.0 * 40.0, rel=0.02)


def test_open_hollow_cup_still_caps_watertight() -> None:
    outer = trimesh.creation.cylinder(radius=40.0, height=55.0, sections=48)
    outer.apply_translation([0.0, 0.0, 27.5])
    inner = trimesh.creation.cylinder(radius=36.0, height=51.0, sections=48)
    inner.apply_translation([0.0, 0.0, 29.5])
    cup = outer.difference(inner)
    keep = np.where(cup.face_normals[:, 2] > -0.9)[0]
    open_cup = cup.submesh([keep], append=True)

    closed, info = close_mesh_watertight(open_cup, taubin_iterations=0)
    assert info["is_watertight"] is True
    assert info["arch_bridge_guard"]["detected"] is False
    assert info["closure_method"] in ("planar_earclip_cap", "trimesh_fill_holes", "manifold_level_set_solid")
    assert closed.extents[2] == pytest.approx(55.0, abs=1.0)


def test_two_ear_arch_skips_flat_slab_bridge() -> None:
    arch = _build_two_ear_arch_with_open_bottom_loop()
    closed, info = close_mesh_watertight(arch, taubin_iterations=0)

    assert info["closure_method"] == "skipped_arch_bridge"
    assert info["arch_bridge_guard"]["detected"] is True
    assert info["arch_bridge_guard"]["slice_components"] == 2
    assert info["arch_bridge_guard"]["area_ratio"] > 2.2
    assert info["is_watertight"] is False
    assert len(closed.faces) == len(arch.faces)


def test_two_ear_arch_allow_override_caps_normally() -> None:
    arch = _build_two_ear_arch_with_open_bottom_loop()
    _, info = close_mesh_watertight(arch, taubin_iterations=0, allow_arch_bridge=True)

    assert info["closure_method"] != "skipped_arch_bridge"
    assert info["arch_bridge_guard"]["detected"] is False


def _run_ortho_gate_case(tmp_path: Path, matched_count: int, o_rms: float) -> dict:
    """Exercise Stage-2 ortho marker gate directly inside calibrate_and_export_mesh."""
    import json

    from backend import calibration_mat
    from tests.test_submm_platter_pipeline import _build_platter_and_hollow_shell_obj, _rot_xyz

    layout = calibration_mat.compute_xl_platter_layout()
    marker_ids = sorted(int(k) for k in layout["markers"])[:matched_count]
    s_true = 850.0
    R_true = _rot_xyz(12.0, -18.0, 40.0)
    t_true = np.array([10.0, -6.0, 4.0], dtype=np.float64)
    raw_obj = tmp_path / "platter_and_cup.obj"
    _build_platter_and_hollow_shell_obj(raw_obj, layout, s_rk=s_true, R_rk=R_true, t_rk=t_true, ortho_scale_bias=0.97)

    rk_poses = []
    aruco_poses = {}
    for i in range(10):
        az = math.radians(i * 36.0)
        el = math.radians(32.0 + 25.0 * (i % 2))
        cam_mm = np.array([430.0 * math.cos(el) * math.cos(az), 430.0 * math.cos(el) * math.sin(az), 430.0 * math.sin(el)])
        cam_rk = (R_true.T @ (cam_mm - t_true)) / s_true
        fname = f"shot_{i:02d}.jpg"
        rk_poses.append({"id": i, "filename": fname, "position": cam_rk.tolist(), "rotation_quat_xyzw": [0, 0, 0, 1]})
        aruco_poses[fname] = {"camera_center_mm": cam_mm.tolist()}
    rk_poses_path = tmp_path / "rk_poses.json"
    rk_poses_path.write_text(json.dumps({"poses": rk_poses}), encoding="utf-8")

    fake_corners = [np.array([[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]], dtype=np.float32) for _ in marker_ids]
    fake_ids = np.array([[mid] for mid in marker_ids], dtype=np.int32)
    fake_info = {"units_per_px": 0.5, "x_min": -300.0, "y_max": 300.0}
    fake_rgb = np.full((128, 128, 3), 30, dtype=np.uint8)

    with (
        patch.object(mesh_metrology, "rasterize_ortho_mat_texture", return_value=(fake_rgb, fake_info)),
        patch.object(mesh_metrology, "_detect_ortho_aruco_polarity", return_value=(fake_corners, fake_ids, None)),
        patch.object(
            mesh_metrology,
            "solve_umeyama_2d",
            return_value=(1.005, np.eye(2), np.zeros(2), o_rms, o_rms * 1.4),
        ),
    ):
        report = mesh_metrology.calibrate_and_export_mesh(
            raw_obj,
            tmp_path / f"out_{matched_count}_{o_rms}",
            preset_name="xl_450",
            z_crop_mm=0.45,
            rk_poses_path=rk_poses_path,
            frame_aruco_poses=aruco_poses,
            export_alt_formats=False,
        )
    return report["pose_direct_calibration"]["ortho_refinement"]


@pytest.mark.parametrize(
    ("matched", "rms", "expect_applied", "expect_gate"),
    [
        (5, 0.65, True, 0.8),
        (5, 0.95, False, 0.8),
        (4, 0.40, True, 0.8),
        (3, 0.20, False, None),
        (6, 1.05, True, 1.2),
    ],
)
def test_stage2_ortho_marker_gate_thresholds(
    tmp_path: Path,
    matched: int,
    rms: float,
    expect_applied: bool,
    expect_gate: float | None,
) -> None:
    ortho_ref = _run_ortho_gate_case(tmp_path, matched, rms)
    assert ortho_ref["ortho_markers_found"] == matched
    assert ortho_ref["ortho_applied"] is expect_applied
    if expect_gate is None:
        assert "ortho_rms_gate_mm" not in ortho_ref
    else:
        assert ortho_ref["ortho_rms_gate_mm"] == expect_gate
