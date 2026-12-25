# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Project HyperMesh Wave 1 (Visual Hull preview, OSMB parity, model registry, CoreML bench)."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import sys
from typing import List, Tuple

import numpy as np
import pytest
import trimesh

from backend import mesh_preview
from tools.hypermesh_ml.benchmark_coreml import benchmark_coreml_model
from tools.hypermesh_ml.model_registry import (
    ALLOWED_LICENSES,
    BANNED_NON_COMMERCIAL_MODELS,
    DigestMismatchError,
    LicensePolicyError,
    ModelSpec,
    UnpinnedModelError,
    UnsafeCachePathError,
    compute_artifact_sha256,
    get_model_spec,
    list_registered_models,
    register_model_spec,
    resolve_model_cache_path,
    verify_model_artifact_sha256,
)
from tools.hypermesh_ml.visual_hull_preview import (
    OSMB_HEADER_STRUCT,
    OSMB_MAGIC,
    VisualHullCameraView,
    build_visual_hull_preview,
    compute_coverage_gaps,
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
    """Return optical center ``(3,)`` and unit ray directions ``(H, W, 3)`` in world coords."""
    xs = np.arange(width, dtype=np.float64)
    ys = np.arange(height, dtype=np.float64)
    uu, vv = np.meshgrid(xs, ys)
    dx = (uu - K[0, 2]) / K[0, 0]
    dy = (vv - K[1, 2]) / K[1, 1]
    dz = np.ones_like(dx)
    dirs_cam = np.stack((dx, dy, dz), axis=-1)
    dirs_cam /= np.linalg.norm(dirs_cam, axis=-1, keepdims=True)
    dirs_world = dirs_cam @ R  # R^T @ d_cam for row vectors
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
    """Analytic ray-sphere silhouette mask in uint8 ``{0, 255}``."""
    eye, dirs = _camera_rays_world(K, R, t, width, height)
    oc = np.asarray(center_mm, dtype=np.float64) - eye
    proj = dirs @ oc
    dist_sq = float(np.dot(oc, oc)) - proj * proj
    hit = (proj > 0.0) & (dist_sq <= radius_mm * radius_mm)
    return (hit.astype(np.uint8) * 255)


def _render_box_mask(
    K: np.ndarray,
    R: np.ndarray,
    t: np.ndarray,
    *,
    extents_mm: Tuple[float, float, float],
    center_mm: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    width: int = 192,
    height: int = 192,
) -> np.ndarray:
    """Analytic ray-AABB silhouette mask using the slab method in uint8 ``{0, 255}``."""
    eye, dirs = _camera_rays_world(K, R, t, width, height)
    center = np.asarray(center_mm, dtype=np.float64)
    half = np.asarray(extents_mm, dtype=np.float64) * 0.5
    bmin = center - half
    bmax = center + half

    tmin = np.full((height, width), -np.inf, dtype=np.float64)
    tmax = np.full((height, width), np.inf, dtype=np.float64)
    valid = np.ones((height, width), dtype=bool)

    for axis in range(3):
        d = dirs[..., axis]
        parallel = np.abs(d) < 1e-12
        inside_slab = (eye[axis] >= bmin[axis]) & (eye[axis] <= bmax[axis])
        valid &= (~parallel) | inside_slab

        safe_d = np.where(parallel, 1.0, d)
        t1 = (bmin[axis] - eye[axis]) / safe_d
        t2 = (bmax[axis] - eye[axis]) / safe_d
        t_lo = np.minimum(t1, t2)
        t_hi = np.maximum(t1, t2)
        tmin = np.where(parallel, tmin, np.maximum(tmin, t_lo))
        tmax = np.where(parallel, tmax, np.minimum(tmax, t_hi))

    hit = valid & (tmax >= np.maximum(tmin, 0.0))
    return (hit.astype(np.uint8) * 255)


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


def _make_sphere_views(
    *,
    radius_mm: float = 25.0,
    distance_mm: float = 140.0,
    azimuths_deg: Tuple[float, ...] = tuple(i * 30.0 for i in range(12)),
    elevations_deg: Tuple[float, ...] = (-15.0, 15.0, 45.0),
    width: int = 192,
    height: int = 192,
    focal: float = 240.0,
) -> List[VisualHullCameraView]:
    views: List[VisualHullCameraView] = []
    target = np.zeros(3, dtype=np.float64)
    idx = 0
    for el in elevations_deg:
        for az in azimuths_deg:
            eye = _orbit_eye(distance_mm, az, el)
            K, R, t = _look_at_camera(eye, target, width=width, height=height, focal=focal)
            mask = _render_sphere_mask(K, R, t, radius_mm=radius_mm, width=width, height=height)
            views.append(VisualHullCameraView(mask=mask, K=K, R=R, t=t, view_id=f"sphere_{idx:02d}"))
            idx += 1
    return views


def _make_box_views(
    *,
    extents_mm: Tuple[float, float, float] = (40.0, 30.0, 20.0),
    distance_mm: float = 300.0,
    azimuths_deg: Tuple[float, ...] = tuple(i * 30.0 for i in range(12)),
    elevations_deg: Tuple[float, ...] = (-30.0, 0.0, 30.0),
    width: int = 192,
    height: int = 192,
    focal: float = 500.0,
) -> List[VisualHullCameraView]:
    views: List[VisualHullCameraView] = []
    target = np.zeros(3, dtype=np.float64)
    idx = 0
    for el in elevations_deg:
        for az in azimuths_deg:
            eye = _orbit_eye(distance_mm, az, el)
            K, R, t = _look_at_camera(eye, target, width=width, height=height, focal=focal)
            mask = _render_box_mask(K, R, t, extents_mm=extents_mm, width=width, height=height)
            views.append(VisualHullCameraView(mask=mask, K=K, R=R, t=t, view_id=f"box_{idx:02d}"))
            idx += 1
    return views


def _make_dummy_view(azimuth_deg: float, elevation_deg: float, view_id: str) -> VisualHullCameraView:
    eye = _orbit_eye(150.0, azimuth_deg, elevation_deg)
    K, R, t = _look_at_camera(eye, np.zeros(3, dtype=np.float64), width=32, height=32, focal=40.0)
    mask = np.zeros((32, 32), dtype=np.uint8)
    return VisualHullCameraView(mask=mask, K=K, R=R, t=t, view_id=view_id)


# ---------------------------------------------------------------------------
# 1. Synthetic multi-view Visual Hull carving
# ---------------------------------------------------------------------------


def test_visual_hull_sphere_watertight_extents_and_speed() -> None:
    views = _make_sphere_views(radius_mm=25.0)
    result = build_visual_hull_preview(
        views,
        grid_res=96,
        bounds_mm=[[-40.0, -40.0, -40.0], [40.0, 40.0, 40.0]],
    )

    assert result.occupied_voxels > 0
    assert result.vertices.shape[0] > 0
    assert result.faces.shape[0] > 0
    assert result.views_used == len(views)
    assert result.elapsed_ms < 1500.0, f"Expected <1.5s, took {result.elapsed_ms:.2f} ms"

    extents = result.bounds_mm[1] - result.bounds_mm[0]
    np.testing.assert_allclose(extents, [50.0, 50.0, 50.0], atol=4.0)

    mesh = trimesh.Trimesh(vertices=result.vertices, faces=result.faces, process=False)
    assert mesh.is_watertight is True


def test_visual_hull_box_tracks_extents() -> None:
    target_extents = (40.0, 30.0, 20.0)
    views = _make_box_views(extents_mm=target_extents)
    result = build_visual_hull_preview(
        views,
        grid_res=96,
        bounds_mm=[[-35.0, -35.0, -35.0], [35.0, 35.0, 35.0]],
    )

    assert result.occupied_voxels > 0
    assert result.elapsed_ms < 1500.0

    extents = result.bounds_mm[1] - result.bounds_mm[0]
    np.testing.assert_allclose(extents, target_extents, atol=4.0)

    mesh = trimesh.Trimesh(vertices=result.vertices, faces=result.faces, process=False)
    assert mesh.is_watertight is True


def test_visual_hull_missed_view_tolerance() -> None:
    views = _make_sphere_views(radius_mm=25.0)
    corrupt_view = VisualHullCameraView(
        mask=np.zeros_like(views[0].mask),
        K=views[0].K,
        R=views[0].R,
        t=views[0].t,
        view_id="corrupt_empty",
    )
    corrupted = [corrupt_view, *views[1:]]

    strict = build_visual_hull_preview(
        corrupted,
        grid_res=64,
        bounds_mm=[[-40.0, -40.0, -40.0], [40.0, 40.0, 40.0]],
        missed_view_tolerance=0,
    )
    assert strict.occupied_voxels == 0
    assert strict.vertices.shape == (0, 3)
    assert strict.faces.shape == (0, 3)

    tolerant = build_visual_hull_preview(
        corrupted,
        grid_res=64,
        bounds_mm=[[-40.0, -40.0, -40.0], [40.0, 40.0, 40.0]],
        missed_view_tolerance=1,
    )
    assert tolerant.occupied_voxels > 0
    extents = tolerant.bounds_mm[1] - tolerant.bounds_mm[0]
    np.testing.assert_allclose(extents, [50.0, 50.0, 50.0], atol=5.0)
    mesh = trimesh.Trimesh(vertices=tolerant.vertices, faces=tolerant.faces, process=False)
    assert mesh.is_watertight is True


# ---------------------------------------------------------------------------
# 2. OSMB 36-byte binary format compatibility & round-trip
# ---------------------------------------------------------------------------


def test_osmb_header_compatibility_and_roundtrip() -> None:
    assert OSMB_HEADER_STRUCT.size == 36
    assert OSMB_HEADER_STRUCT.format == mesh_preview.OSMB_HEADER_STRUCT.format
    assert OSMB_MAGIC == mesh_preview.OSMB_MAGIC

    views = _make_sphere_views(radius_mm=25.0, azimuths_deg=tuple(i * 45.0 for i in range(8)), elevations_deg=(0.0, 35.0))
    result = build_visual_hull_preview(
        views,
        grid_res=48,
        bounds_mm=[[-40.0, -40.0, -40.0], [40.0, 40.0, 40.0]],
    )

    data = result.osmb_bytes
    v_count = result.vertices.shape[0]
    f_count = result.faces.shape[0]

    assert data[:4] == b"OSMB"
    assert len(data) == 36 + 12 * v_count + 12 * f_count

    verts_rt, faces_rt, bounds_rt = unpack_osmb(data)
    assert np.array_equal(verts_rt, result.vertices)
    assert np.array_equal(faces_rt, result.faces)
    assert np.array_equal(bounds_rt, result.bounds_mm.astype(np.float32))

    backend_packed = mesh_preview._pack_osmb(result.vertices, result.faces, result.bounds_mm)
    assert data == backend_packed


# ---------------------------------------------------------------------------
# 3. Coverage-gap / blind-spot angular report
# ---------------------------------------------------------------------------


def test_coverage_gaps_partial_hemisphere() -> None:
    views: List[VisualHullCameraView] = []
    idx = 0
    for el in (15.0, 45.0):
        for az in (15.0, 45.0, 75.0, 105.0, 135.0, 165.0):
            views.append(_make_dummy_view(az, el, f"partial_{idx:02d}"))
            idx += 1

    report = compute_coverage_gaps(views, object_center_mm=np.zeros(3))
    assert report["total_bins"] == 36
    assert report["observed_bins"] == 12
    assert report["coverage_pct"] < 60.0
    assert report["blind_spot_count"] > 0

    back_sector_gaps = [g for g in report["blind_spots"] if 180.0 <= g["azimuth_deg"] <= 360.0]
    assert len(back_sector_gaps) > 0

    high_el_gaps = [g for g in report["blind_spots"] if g["elevation_deg"] >= 60.0]
    assert len(high_el_gaps) > 0

    targets = report["recommended_cleanup_targets"]
    assert len(targets) > 0
    for entry in targets:
        assert set(entry.keys()) == {"turntable_deg", "arm_deg", "reason"}
        assert 0.0 <= entry["turntable_deg"] <= 360.0
        assert 15.0 <= entry["arm_deg"] <= 85.0
        assert entry["reason"] == "unobserved_sector"


def test_coverage_gaps_full_hemisphere() -> None:
    views: List[VisualHullCameraView] = []
    idx = 0
    for el in (15.0, 45.0, 75.0):
        for i in range(12):
            az = 15.0 + i * 30.0
            views.append(_make_dummy_view(az, el, f"full_{idx:02d}"))
            idx += 1

    report = compute_coverage_gaps(views, object_center_mm=np.zeros(3))
    assert report["total_bins"] == 36
    assert report["observed_bins"] == 36
    assert report["coverage_pct"] == 100.0
    assert report["blind_spot_count"] == 0
    assert report["blind_spots"] == []
    assert report["recommended_cleanup_targets"] == []


# ---------------------------------------------------------------------------
# 4. AGPL-3.0-safe model_registry.py
# ---------------------------------------------------------------------------


def test_registry_preregistered_models_are_safe_and_unpinned() -> None:
    models = list_registered_models()
    ids = {m.model_id for m in models}
    assert ids == {"xfeat", "lightglue", "dsine", "birefnet-lite"}
    for spec in models:
        assert spec.license_spdx in ALLOWED_LICENSES
        assert spec.sha256 is None
        assert spec.to_dict()["sha256_pinned"] is False


@pytest.mark.parametrize(
    "banned_id",
    sorted(BANNED_NON_COMMERCIAL_MODELS.keys()),
)
def test_registry_rejects_banned_models(banned_id: str) -> None:
    with pytest.raises(LicensePolicyError):
        get_model_spec(banned_id)

    temp_registry: dict[str, ModelSpec] = {}
    spec = ModelSpec(
        model_id=banned_id,
        display_name=f"Banned {banned_id}",
        role="test",
        license_spdx="MIT",
        artifact_filename="weights.mlpackage",
    )
    with pytest.raises(LicensePolicyError):
        register_model_spec(spec, registry=temp_registry)
    assert banned_id not in temp_registry


@pytest.mark.parametrize(
    "bad_license",
    ["CC-BY-NC-SA-4.0", "Non-Commercial", "Research-Only", "GPL-3.0-only", "Proprietary", ""],
)
def test_registry_rejects_disallowed_licenses(bad_license: str) -> None:
    temp_registry: dict[str, ModelSpec] = {}
    spec = ModelSpec(
        model_id="safe-custom-model",
        display_name="Custom",
        role="test",
        license_spdx=bad_license,
        artifact_filename="custom.mlpackage",
    )
    with pytest.raises(LicensePolicyError):
        register_model_spec(spec, registry=temp_registry)
    assert not temp_registry


def test_resolve_model_cache_path_rejects_symlinks_and_traversal(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "payload.bin"
    outside_file.write_bytes(b"outside")

    # 1. Symlinked models_dir root
    symlink_root = tmp_path / "models_root_link"
    symlink_root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(UnsafeCachePathError):
        resolve_model_cache_path("xfeat", models_dir=symlink_root)

    # 2. Symlinked model subdir
    root_sub = tmp_path / "cache_sub"
    root_sub.mkdir()
    (root_sub / "xfeat").symlink_to(outside, target_is_directory=True)
    with pytest.raises(UnsafeCachePathError):
        resolve_model_cache_path("xfeat", models_dir=root_sub)

    # 3. Symlinked artifact file
    root_file = tmp_path / "cache_file"
    subdir = root_file / "xfeat"
    subdir.mkdir(parents=True)
    (subdir / "xfeat_fp16.mlpackage").symlink_to(outside_file)
    with pytest.raises(UnsafeCachePathError):
        resolve_model_cache_path("xfeat", models_dir=root_file)

    # 4. Path traversal in model_id
    with pytest.raises(UnsafeCachePathError):
        resolve_model_cache_path("../evil", models_dir=root_file)

    # 5. Nested symlink inside a .mlpackage directory
    bundle_dir = root_file / "dsine" / "dsine_fp16.mlpackage"
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "Manifest.json").write_text("{}", encoding="utf-8")
    (bundle_dir / "evil_weights.bin").symlink_to(outside_file)
    with pytest.raises(UnsafeCachePathError):
        compute_artifact_sha256(bundle_dir)


def test_verify_model_artifact_sha256_file_and_bundle(tmp_path: Path) -> None:
    artifact_file = tmp_path / "model.bin"
    payload = b"orbitscan-deterministic-weights"
    artifact_file.write_bytes(payload)
    expected_file_digest = hashlib.sha256(payload).hexdigest()

    # Unpinned / invalid digests fail closed
    for bad_digest in (None, "", "placeholder", "deadbeef"):
        with pytest.raises(UnpinnedModelError):
            verify_model_artifact_sha256(artifact_file, bad_digest, model_id="xfeat")

    # Wrong 64-hex digest fails
    wrong_digest = "0" * 64 if expected_file_digest != "0" * 64 else "1" * 64
    with pytest.raises(DigestMismatchError):
        verify_model_artifact_sha256(artifact_file, wrong_digest, model_id="xfeat")

    # Matching file digest succeeds
    assert verify_model_artifact_sha256(artifact_file, expected_file_digest, model_id="xfeat") == expected_file_digest

    # Multi-file .mlpackage directory bundle deterministic digest
    bundle = tmp_path / "xfeat_fp16.mlpackage"
    data_dir = bundle / "Data" / "com.apple.CoreML"
    data_dir.mkdir(parents=True)
    (bundle / "Manifest.json").write_bytes(b'{"version":1}')
    (data_dir / "model.mlmodel").write_bytes(b"mlmodel-bytes")
    (data_dir / "weights.bin").write_bytes(b"weights-bytes")

    bundle_digest = compute_artifact_sha256(bundle)
    assert len(bundle_digest) == 64
    assert verify_model_artifact_sha256(bundle, bundle_digest, model_id="xfeat") == bundle_digest

    wrong_bundle_digest = "f" * 64 if bundle_digest != "f" * 64 else "a" * 64
    with pytest.raises(DigestMismatchError):
        verify_model_artifact_sha256(bundle, wrong_bundle_digest, model_id="xfeat")


# ---------------------------------------------------------------------------
# 5. benchmark_coreml.py graceful CI/lean behavior
# ---------------------------------------------------------------------------


def test_benchmark_coreml_missing_artifact_skips_cleanly(tmp_path: Path) -> None:
    res = benchmark_coreml_model("xfeat", models_dir=tmp_path)
    assert res.status == "skipped_missing_artifact"
    assert res.model_id == "xfeat"
    assert res.license_spdx == "Apache-2.0"
    assert list(tmp_path.iterdir()) == []


def test_benchmark_coreml_rejects_banned_model(tmp_path: Path) -> None:
    with pytest.raises(LicensePolicyError):
        benchmark_coreml_model("vggt-1b", models_dir=tmp_path)


def test_benchmark_coreml_refuses_unpinned_artifact(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "xfeat" / "xfeat_fp16.mlpackage"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "Manifest.json").write_text("{}", encoding="utf-8")

    with pytest.raises(UnpinnedModelError):
        benchmark_coreml_model("xfeat", models_dir=tmp_path)


def test_benchmark_coreml_missing_runtime_skips_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_dir = tmp_path / "xfeat" / "xfeat_fp16.mlpackage"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "Manifest.json").write_text("{}", encoding="utf-8")

    monkeypatch.setitem(sys.modules, "coremltools", None)
    res = benchmark_coreml_model("xfeat", models_dir=tmp_path, require_pinned_sha256=False)
    assert res.status == "skipped_missing_runtime"
    assert res.model_id == "xfeat"
    assert res.license_spdx == "Apache-2.0"
