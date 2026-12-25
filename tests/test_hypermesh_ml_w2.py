# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Project HyperMesh Wave 2A Track 2C.

Covers:
- ``IncrementalVisualHullSession`` speed, batch parity, degenerate-mask protection,
  ``min_views`` gating, ``OSMB`` / gzip output, decimation, and ``coverage_gaps()``.
- Soren Wave 1 Low fixes (``unpack_osmb`` bounds check, ``hmac.compare_digest``).
- ``neighbor_matcher`` strictly ``O(N)`` rig graph, synthetic AKAZE/ORB matching
  against ground-truth homographies, CoreML fail-closed hook, and symlink guard.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import math
from pathlib import Path
from typing import Dict, List, Tuple

import cv2
import numpy as np
import pytest
import trimesh

from backend import mesh_preview
from tools.hypermesh_ml import model_registry
from tools.hypermesh_ml.neighbor_matcher import (
    RigMatchView,
    build_rig_neighbor_pairs,
    match_rig_neighbors,
)
from tools.hypermesh_ml.visual_hull_preview import (
    OSMB_HEADER_STRUCT,
    OSMB_MAGIC,
    IncrementalVisualHullSession,
    VisualHullCameraView,
    build_visual_hull_preview,
    pack_osmb,
    unpack_osmb,
)


def _look_at_camera(
    eye: np.ndarray,
    target: np.ndarray,
    *,
    width: int = 192,
    height: int = 192,
    focal: float = 240.0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build OpenCV world-to-camera ``(K, R, t)`` looking from ``eye`` toward ``target``."""
    eye_v = np.asarray(eye, dtype=np.float64).reshape(3)
    target_v = np.asarray(target, dtype=np.float64).reshape(3)
    forward = target_v - eye_v
    forward /= np.linalg.norm(forward)

    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if abs(float(np.dot(forward, world_up))) > 0.99:
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)

    right = np.cross(forward, world_up)
    right /= np.linalg.norm(right)
    down = np.cross(forward, right)

    R = np.stack((right, down, forward), axis=0)
    t = -(R @ eye_v)
    K = np.array(
        [
            [focal, 0.0, (width - 1) * 0.5],
            [0.0, focal, (height - 1) * 0.5],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    return K, R, t


def _camera_rays_world(
    K: np.ndarray,
    R: np.ndarray,
    t: np.ndarray,
    width: int,
    height: int,
) -> Tuple[np.ndarray, np.ndarray]:
    xs = np.arange(width, dtype=np.float64)
    ys = np.arange(height, dtype=np.float64)
    uu, vv = np.meshgrid(xs, ys)
    dx = (uu - K[0, 2]) / K[0, 0]
    dy = (vv - K[1, 2]) / K[1, 1]
    dz = np.ones_like(dx)
    dirs_cam = np.stack((dx, dy, dz), axis=-1)
    dirs_cam /= np.linalg.norm(dirs_cam, axis=-1, keepdims=True)
    dirs_world = dirs_cam @ R
    eye = -(R.T @ t)
    return eye, dirs_world


def _render_sphere_mask(
    K: np.ndarray,
    R: np.ndarray,
    t: np.ndarray,
    *,
    radius_mm: float,
    center_mm: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    width: int = 192,
    height: int = 192,
) -> np.ndarray:
    eye, dirs = _camera_rays_world(K, R, t, width, height)
    oc = np.asarray(center_mm, dtype=np.float64) - eye
    proj = dirs @ oc
    dist_sq = float(np.dot(oc, oc)) - proj * proj
    hit = (proj > 0.0) & (dist_sq <= radius_mm * radius_mm)
    return hit.astype(np.uint8) * 255


def _orbit_eye(distance_mm: float, azimuth_deg: float, elevation_deg: float) -> np.ndarray:
    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)
    r_xy = distance_mm * math.cos(el)
    return np.array(
        [
            r_xy * math.cos(az),
            r_xy * math.sin(az),
            distance_mm * math.sin(el),
        ],
        dtype=np.float64,
    )


def _make_sphere_views_with_angles(
    *,
    radius_mm: float = 25.0,
    distance_mm: float = 140.0,
    azimuths_deg: Tuple[float, ...] = tuple(i * 30.0 for i in range(12)),
    elevations_deg: Tuple[float, ...] = (15.0, 45.0, 75.0),
    width: int = 192,
    height: int = 192,
    focal: float = 240.0,
) -> List[Tuple[VisualHullCameraView, float, float]]:
    items: List[Tuple[VisualHullCameraView, float, float]] = []
    target = np.zeros(3, dtype=np.float64)
    idx = 0
    for el in elevations_deg:
        for az in azimuths_deg:
            eye = _orbit_eye(distance_mm, az, el)
            K, R, t = _look_at_camera(eye, target, width=width, height=height, focal=focal)
            mask = _render_sphere_mask(K, R, t, radius_mm=radius_mm, width=width, height=height)
            view = VisualHullCameraView(mask=mask, K=K, R=R, t=t, view_id=f"sphere_{idx:02d}")
            items.append((view, az, el))
            idx += 1
    return items


def _make_synthetic_textured_image(width: int = 512, height: int = 512) -> np.ndarray:
    """Create a deterministic high-contrast textured uint8 grayscale image."""
    rng = np.random.default_rng(20260420)
    canvas = np.full((height, width), 120, dtype=np.uint8)

    # Low-frequency deterministic speckle for rich local gradient texture
    coarse = rng.integers(0, 60, size=(height // 8, width // 8), dtype=np.uint8)
    coarse_up = cv2.resize(coarse, (width, height), interpolation=cv2.INTER_LINEAR)
    canvas = cv2.add(canvas, coarse_up)

    # High-contrast checker/corner blocks in the central region
    block = 32
    for row in range(3, 13):
        for col in range(3, 13):
            if (row + col) % 2 == 0:
                y0, x0 = row * block, col * block
                color = 235 if (row * 7 + col * 3) % 3 != 0 else 25
                cv2.rectangle(canvas, (x0, y0), (x0 + block - 4, y0 + block - 4), int(color), -1)

    # Distinct circles and rings at deterministic positions
    for _ in range(40):
        cx = int(rng.integers(48, width - 48))
        cy = int(rng.integers(48, height - 48))
        rad = int(rng.integers(6, 22))
        col_val = int(rng.choice([10, 245]))
        thickness = -1 if int(rng.integers(0, 2)) == 0 else 2
        cv2.circle(canvas, (cx, cy), rad, col_val, thickness)

    # Diagonal line segments for corner diversity
    for _ in range(25):
        x1 = int(rng.integers(32, width - 32))
        y1 = int(rng.integers(32, height - 32))
        x2 = int(np.clip(x1 + rng.integers(-60, 61), 16, width - 16))
        y2 = int(np.clip(y1 + rng.integers(-60, 61), 16, height - 16))
        cv2.line(canvas, (x1, y1), (x2, y2), int(rng.choice([0, 255])), 2)

    # Fine deterministic noise
    noise = rng.integers(-12, 13, size=(height, width), dtype=np.int16)
    out = np.clip(canvas.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    return out


def _project_points_homography(pts: np.ndarray, H: np.ndarray) -> np.ndarray:
    ones = np.ones((pts.shape[0], 1), dtype=np.float64)
    hom = np.hstack((pts.astype(np.float64), ones))
    proj = hom @ H.T
    denom = np.where(np.abs(proj[:, 2:3]) < 1e-12, 1e-12, proj[:, 2:3])
    return proj[:, :2] / denom


# ---------------------------------------------------------------------------
# 1. IncrementalVisualHullSession: speed, parity, OSMB/gzip, decimation
# ---------------------------------------------------------------------------


def test_incremental_hull_speed_parity_osmb_and_gzip() -> None:
    bounds = [[-60.0, -60.0, -60.0], [60.0, 60.0, 60.0]]
    grid_res = 96
    view_items = _make_sphere_views_with_angles(radius_mm=25.0)
    views = [v for v, _az, _el in view_items]

    sess = IncrementalVisualHullSession(bounds_mm=bounds, grid_res=grid_res)
    per_view_ms: List[float] = []
    for idx, (view, az, el) in enumerate(view_items):
        status = sess.add_view(
            view.mask,
            view.K,
            view.R,
            view.t,
            arm_deg=el,
            turntable_deg=az,
            view_id=view.view_id,
        )
        assert status["accepted"] is True
        assert status["ignored"] is False
        assert status["reason"] is None
        assert status["views_applied"] == idx + 1
        assert status["ready"] is True
        per_view_ms.append(float(status["elapsed_ms"]))

    mean_ms = float(np.mean(per_view_ms))
    assert mean_ms < 15.0, f"Expected mean add_view < 15.0 ms, got {mean_ms:.3f} ms"

    batch = build_visual_hull_preview(views, grid_res=grid_res, bounds_mm=bounds)
    assert sess.occupied_voxels == batch.occupied_voxels

    osmb_raw = sess.extract_osmb()
    assert len(osmb_raw) >= OSMB_HEADER_STRUCT.size
    assert osmb_raw[:4] == OSMB_MAGIC == mesh_preview.OSMB_MAGIC
    assert OSMB_HEADER_STRUCT.size == 36
    assert OSMB_HEADER_STRUCT.format == mesh_preview.OSMB_HEADER_STRUCT.format

    verts, faces, mesh_bounds = unpack_osmb(osmb_raw)
    assert verts.shape[0] == batch.vertices.shape[0]
    assert faces.shape[0] == batch.faces.shape[0]
    assert len(osmb_raw) == 36 + 12 * verts.shape[0] + 12 * faces.shape[0]
    assert osmb_raw == mesh_preview._pack_osmb(verts, faces, mesh_bounds)

    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    assert mesh.is_watertight is True
    extents = mesh_bounds[1] - mesh_bounds[0]
    np.testing.assert_allclose(extents, [50.0, 50.0, 50.0], atol=4.0)

    # Decimation cap
    osmb_decimated = sess.extract_osmb(max_faces=4000)
    dv, df, _db = unpack_osmb(osmb_decimated)
    assert len(dv) >= 3
    assert 0 < len(df) <= 4500

    # Gzip round-trip & compression
    osmb_gz = sess.extract_osmb_gzip(compresslevel=1)
    assert len(osmb_gz) < len(osmb_raw)
    assert gzip.decompress(osmb_gz) == osmb_raw


def test_incremental_hull_ignores_degenerate_masks_and_non_finite_camera() -> None:
    bounds = [[-50.0, -50.0, -50.0], [50.0, 50.0, 50.0]]
    view_items = _make_sphere_views_with_angles(
        radius_mm=25.0,
        azimuths_deg=(0.0, 90.0, 180.0, 270.0),
        elevations_deg=(15.0,),
    )
    sess = IncrementalVisualHullSession(bounds_mm=bounds, grid_res=48)
    for view, az, el in view_items:
        res = sess.add_view(view.mask, view.K, view.R, view.t, arm_deg=el, turntable_deg=az)
        assert res["accepted"] is True

    stable_voxels = sess.occupied_voxels
    stable_views = sess.views_applied
    assert stable_voxels > 0

    ref_view = view_items[0][0]
    # 1. All-zero mask
    r_zero = sess.add_view(np.zeros_like(ref_view.mask), ref_view.K, ref_view.R, ref_view.t)
    assert r_zero["accepted"] is False
    assert r_zero["ignored"] is True
    assert sess.occupied_voxels == stable_voxels
    assert sess.views_applied == stable_views

    # 2. All-ones mask
    r_full = sess.add_view(np.full_like(ref_view.mask, 255), ref_view.K, ref_view.R, ref_view.t)
    assert r_full["accepted"] is False
    assert r_full["ignored"] is True
    assert sess.occupied_voxels == stable_voxels
    assert sess.views_applied == stable_views

    # 3. Non-finite camera matrix
    bad_K = ref_view.K.copy()
    bad_K[0, 0] = np.nan
    r_nan = sess.add_view(ref_view.mask, bad_K, ref_view.R, ref_view.t)
    assert r_nan["accepted"] is False
    assert r_nan["ignored"] is True
    assert sess.occupied_voxels == stable_voxels
    assert sess.views_applied == stable_views


def test_incremental_hull_min_views_gating() -> None:
    bounds = [[-50.0, -50.0, -50.0], [50.0, 50.0, 50.0]]
    view_items = _make_sphere_views_with_angles(
        radius_mm=25.0,
        azimuths_deg=(0.0, 120.0, 240.0),
        elevations_deg=(20.0,),
    )
    sess = IncrementalVisualHullSession(bounds_mm=bounds, grid_res=48, min_views=3)

    for idx in range(2):
        v, az, el = view_items[idx]
        res = sess.add_view(v.mask, v.K, v.R, v.t, arm_deg=el, turntable_deg=az)
        assert res["accepted"] is True
        assert res["ready"] is False

    empty_osmb = sess.extract_osmb()
    assert len(empty_osmb) == 36
    assert empty_osmb[:4] == b"OSMB"
    ev, ef, _eb = unpack_osmb(empty_osmb)
    assert ev.shape == (0, 3)
    assert ef.shape == (0, 3)

    v3, az3, el3 = view_items[2]
    res3 = sess.add_view(v3.mask, v3.K, v3.R, v3.t, arm_deg=el3, turntable_deg=az3)
    assert res3["accepted"] is True
    assert res3["ready"] is True

    ready_osmb = sess.extract_osmb()
    rv, rf, _rb = unpack_osmb(ready_osmb)
    assert rv.shape[0] > 0
    assert rf.shape[0] > 0


def test_incremental_hull_coverage_gaps_partial_and_full() -> None:
    bounds = [[-50.0, -50.0, -50.0], [50.0, 50.0, 50.0]]
    partial_items = _make_sphere_views_with_angles(
        radius_mm=25.0,
        azimuths_deg=(15.0, 45.0, 75.0, 105.0, 135.0, 165.0),
        elevations_deg=(15.0, 45.0),
        width=64,
        height=64,
        focal=80.0,
    )
    sess_partial = IncrementalVisualHullSession(bounds_mm=bounds, grid_res=32)
    for v, az, el in partial_items:
        sess_partial.add_view(v.mask, v.K, v.R, v.t, arm_deg=el, turntable_deg=az, view_id=v.view_id)

    rep_partial = sess_partial.coverage_gaps()
    assert rep_partial["coverage_pct"] < 60.0
    assert rep_partial["blind_spot_count"] > 0
    assert len(rep_partial["recommended_cleanup_targets"]) > 0
    for target in rep_partial["recommended_cleanup_targets"]:
        assert set(target.keys()) == {"turntable_deg", "arm_deg", "reason"}

    full_items = _make_sphere_views_with_angles(
        radius_mm=25.0,
        azimuths_deg=tuple(15.0 + i * 30.0 for i in range(12)),
        elevations_deg=(15.0, 45.0, 75.0),
        width=64,
        height=64,
        focal=80.0,
    )
    sess_full = IncrementalVisualHullSession(bounds_mm=bounds, grid_res=32)
    for v, az, el in full_items:
        sess_full.add_view(v.mask, v.K, v.R, v.t, arm_deg=el, turntable_deg=az, view_id=v.view_id)

    rep_full = sess_full.coverage_gaps()
    assert rep_full["coverage_pct"] == 100.0
    assert rep_full["blind_spot_count"] == 0
    assert rep_full["recommended_cleanup_targets"] == []


# ---------------------------------------------------------------------------
# 2. Soren Wave 1 Low fixes
# ---------------------------------------------------------------------------


def test_unpack_osmb_rejects_out_of_range_face_indices() -> None:
    bounds = np.array([[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]], dtype=np.float32)

    # Case 1: v_count=3, f_count=1 with index 99 out of range
    verts_3 = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype="<f4")
    bad_face = np.array([[0, 1, 99]], dtype="<u4")
    payload_bad_idx = pack_osmb(verts_3, bad_face, bounds)
    with pytest.raises(ValueError, match="out of range"):
        unpack_osmb(payload_bad_idx)

    # Case 2: v_count=0, f_count=1
    empty_verts = np.zeros((0, 3), dtype="<f4")
    one_face = np.array([[0, 0, 0]], dtype="<u4")
    payload_zero_verts = pack_osmb(empty_verts, one_face, bounds)
    with pytest.raises(ValueError, match="out of range"):
        unpack_osmb(payload_zero_verts)


def test_verify_model_artifact_sha256_uses_hmac_compare_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact = tmp_path / "weights.bin"
    data = b"hypermesh-constant-time-digest-check"
    artifact.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()
    mismatched = ("0" * 64) if expected != ("0" * 64) else ("1" * 64)

    calls: List[Tuple[str, str]] = []
    real_compare = hmac.compare_digest

    def _spy(a: str, b: str) -> bool:
        calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(model_registry.hmac, "compare_digest", _spy)

    # Matching digest
    got = model_registry.verify_model_artifact_sha256(artifact, expected, model_id="xfeat")
    assert got == expected
    assert len(calls) == 1
    assert calls[0] == (expected, expected)

    # Mismatched digest
    with pytest.raises(model_registry.DigestMismatchError):
        model_registry.verify_model_artifact_sha256(artifact, mismatched, model_id="xfeat")
    assert len(calls) == 2
    assert calls[1] == (expected, mismatched)


# ---------------------------------------------------------------------------
# 3. O(N) rig-neighbor matcher (neighbor_matcher.py)
# ---------------------------------------------------------------------------


def _make_dummy_ring_views(n_rings: int, views_per_ring: int) -> List[RigMatchView]:
    dummy_img = np.zeros((16, 16), dtype=np.uint8)
    views: List[RigMatchView] = []
    for r in range(n_rings):
        arm_deg = 20.0 + r * 25.0
        for k in range(views_per_ring):
            az_deg = (360.0 * k) / float(views_per_ring)
            views.append(
                RigMatchView(
                    view_id=f"r{r}_v{k:02d}",
                    image=dummy_img,
                    turntable_deg=az_deg,
                    arm_deg=arm_deg,
                    ring_id=r,
                )
            )
    return views


def test_build_rig_neighbor_pairs_is_strictly_linear() -> None:
    views_36 = _make_dummy_ring_views(n_rings=3, views_per_ring=12)
    pairs_36 = build_rig_neighbor_pairs(views_36, window=2, cross_ring_neighbors=1)
    n36 = len(views_36)

    assert len(pairs_36) <= 3 * n36
    assert len(pairs_36) < (n36 * (n36 - 1)) // 2
    assert len(pairs_36) == len(set(pairs_36))
    for a, b in pairs_36:
        assert 0 <= a < b < n36

    # Circular wrap-around inside ring 0: 330 deg (idx 11) connects to 0 deg (idx 0)
    assert (0, 11) in pairs_36

    # Adjacent cross-ring connections exist, while ring 0 <-> ring 2 never connects directly
    ring0 = set(range(0, 12))
    ring1 = set(range(12, 24))
    ring2 = set(range(24, 36))
    has_0_1 = any((a in ring0 and b in ring1) or (a in ring1 and b in ring0) for a, b in pairs_36)
    has_1_2 = any((a in ring1 and b in ring2) or (a in ring2 and b in ring1) for a, b in pairs_36)
    has_0_2 = any((a in ring0 and b in ring2) or (a in ring2 and b in ring0) for a, b in pairs_36)
    assert has_0_1 is True
    assert has_1_2 is True
    assert has_0_2 is False

    # Linear scaling at N=120
    views_120 = _make_dummy_ring_views(n_rings=3, views_per_ring=40)
    pairs_120 = build_rig_neighbor_pairs(views_120, window=2, cross_ring_neighbors=1)
    n120 = len(views_120)
    assert len(pairs_120) <= 4 * n120
    assert len(pairs_120) < (n120 * (n120 - 1)) // 2


@pytest.mark.parametrize("backend", ["auto", "orb"])
def test_match_rig_neighbors_synthetic_textured_views(backend: str) -> None:
    base_img = _make_synthetic_textured_image(width=512, height=512)
    h, w = base_img.shape
    src_quad = np.array(
        [[40.0, 40.0], [w - 40.0, 40.0], [w - 40.0, h - 40.0], [40.0, h - 40.0]],
        dtype=np.float32,
    )

    # 6 views across 2 rings (3 views per ring) with small known perspective warps
    offsets: List[Tuple[str, int, float, float, np.ndarray]] = [
        ("r0_v0", 0, 0.0, 20.0, np.array([[0, 0], [0, 0], [0, 0], [0, 0]], dtype=np.float32)),
        ("r0_v1", 0, 20.0, 20.0, np.array([[8, 2], [6, 5], [7, 4], [9, 1]], dtype=np.float32)),
        ("r0_v2", 0, 40.0, 20.0, np.array([[15, -3], [12, 3], [14, 1], [16, -2]], dtype=np.float32)),
        ("r1_v0", 1, 0.0, 45.0, np.array([[-3, 10], [2, 11], [1, 8], [-4, 9]], dtype=np.float32)),
        ("r1_v1", 1, 20.0, 45.0, np.array([[6, 12], [9, 15], [8, 13], [5, 10]], dtype=np.float32)),
        ("r1_v2", 1, 40.0, 45.0, np.array([[13, 8], [15, 12], [16, 10], [12, 7]], dtype=np.float32)),
    ]

    views: List[RigMatchView] = []
    homographies: Dict[str, np.ndarray] = {}
    for vid, ring_id, az_deg, el_deg, delta in offsets:
        dst_quad = src_quad + delta
        H = cv2.getPerspectiveTransform(src_quad, dst_quad)
        warped = cv2.warpPerspective(
            base_img,
            H,
            (w, h),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=0,
        )
        homographies[vid] = H
        views.append(
            RigMatchView(
                view_id=vid,
                image=warped,
                turntable_deg=az_deg,
                arm_deg=el_deg,
                ring_id=ring_id,
            )
        )

    matches = match_rig_neighbors(views, window=1, backend=backend, max_keypoints=1024)
    assert len(matches) > 0

    expected_keys = {"view_a", "view_b", "pts_a", "pts_b", "inliers", "backend"}
    for item in matches:
        assert set(item.keys()) == expected_keys
        inliers = int(item["inliers"])
        pts_a = item["pts_a"]
        pts_b = item["pts_b"]
        assert inliers >= 8
        assert pts_a.shape == (inliers, 2)
        assert pts_b.shape == (inliers, 2)
        assert pts_a.dtype == np.float32
        assert pts_b.dtype == np.float32
        assert item["backend"] in ("opencv_akaze", "opencv_orb")
        if backend == "orb":
            assert item["backend"] == "opencv_orb"

        H_ab = homographies[item["view_b"]] @ np.linalg.inv(homographies[item["view_a"]])
        projected = _project_points_homography(pts_a, H_ab)
        errs = np.linalg.norm(projected - pts_b.astype(np.float64), axis=1)
        median_err = float(np.median(errs))
        assert median_err < 3.5, (
            f"Pair ({item['view_a']}, {item['view_b']}) median error {median_err:.3f} px >= 3.5 px"
        )


def test_neighbor_matcher_coreml_fail_closed_invalid_backend_and_symlink_guard(tmp_path: Path) -> None:
    views = _make_dummy_ring_views(n_rings=1, views_per_ring=2)

    # CoreML backend fails closed when runtime / artifacts are absent (zero download)
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    with pytest.raises(RuntimeError):
        match_rig_neighbors(views, backend="coreml_xfeat", models_dir=models_dir)
    assert list(models_dir.iterdir()) == []

    # Invalid backend raises ValueError
    with pytest.raises(ValueError):
        match_rig_neighbors(views, backend="not_a_real_backend")

    # Symlinked image file path is rejected with ValueError
    real_img = tmp_path / "frame.png"
    cv2.imwrite(str(real_img), _make_synthetic_textured_image(128, 128))
    link_img = tmp_path / "frame_link.png"
    link_img.symlink_to(real_img)
    symlink_views = [
        RigMatchView(view_id="v0", image=real_img, turntable_deg=0.0, arm_deg=20.0, ring_id=0),
        RigMatchView(view_id="v1", image=link_img, turntable_deg=20.0, arm_deg=20.0, ring_id=0),
    ]
    with pytest.raises(ValueError, match="symlink"):
        match_rig_neighbors(symlink_views, window=1, backend="orb")
