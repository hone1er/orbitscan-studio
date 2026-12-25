# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Project HyperMesh Wave 3 local CoreML ML modules.

Covers:
- ``model_registry.py`` Wave 3 FP16 specs (``dsine-fp16``, ``xfeat-fp16``,
  ``lightglue-fp16``), ``list_registered_models(include_fp16_aliases=...)``,
  ``load_local_pinned_digests``, and ``resolve_pinned_digest``.
- ``normal_estimator.py`` selective CoreML FP16 DSINE estimation, NC license
  guard, graceful skip/unavailable states, aspect-preserving 640 px clamp,
  camera-to-world normal rotation, selective masking, atomic ``.bin`` round-trip,
  and symlink rejection.
- ``neighbor_matcher.py`` Wave 3 CoreML ``xfeat-fp16`` (+ optional
  ``lightglue-fp16``) hooks, RANSAC verification, unpinned fallback, tampered
  digest rejection, and symlinked ``models_dir`` rejection.
- ``tools.hypermesh_ml`` Wave 3 package exports.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import types
from typing import Any, Dict, List, Tuple

import cv2
import numpy as np
import pytest

import tools.hypermesh_ml as hypermesh_ml
from tools.hypermesh_ml.model_registry import (
    DigestMismatchError,
    LicensePolicyError,
    UnpinnedModelError,
    UnsafeCachePathError,
    compute_artifact_sha256,
    get_model_spec,
    list_registered_models,
    load_local_pinned_digests,
    resolve_pinned_digest,
)
from tools.hypermesh_ml.neighbor_matcher import (
    RigMatchView,
    match_rig_neighbors,
)
from tools.hypermesh_ml.normal_estimator import (
    DEFAULT_DSINE_MODEL_ID,
    MAX_NORMAL_ESTIMATOR_DIM,
    estimate_selective_normals,
    read_world_normals_bin,
    write_world_normals_bin,
)

_DUMMY_HEX_A = "a" * 64
_DUMMY_HEX_B = "b" * 64
_DUMMY_HEX_C = "c" * 64


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_fake_mlpackage(models_dir: Path, model_id: str, filename: str, tag: bytes = b"weights-v1") -> Tuple[Path, str]:
    """Create a real local ``.mlpackage`` directory tree and return ``(path, sha256)``."""
    pkg = models_dir / model_id / filename
    data_dir = pkg / "Data" / "com.apple.CoreML"
    data_dir.mkdir(parents=True, exist_ok=True)
    (pkg / "Manifest.json").write_text('{"fileFormatVersion":"1.0.0"}\n', encoding="utf-8")
    (data_dir / "weights.bin").write_bytes(tag)
    return pkg, compute_artifact_sha256(pkg)


def _write_manifest(path: Path, payload: Dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _make_fake_coremltools(model_factory: Any) -> types.SimpleNamespace:
    class _FakeComputeUnit:
        ALL = "ALL"

    class _FakeModels:
        @staticmethod
        def MLModel(path: str, compute_units: object = None) -> Any:
            return model_factory(path, compute_units)

    return types.SimpleNamespace(ComputeUnit=_FakeComputeUnit, models=_FakeModels)


def _make_synthetic_textured_bgr(width: int = 512, height: int = 512) -> np.ndarray:
    """Create a deterministic high-contrast textured BGR uint8 image for OpenCV fallback."""
    rng = np.random.default_rng(20260703)
    gray = np.full((height, width), 120, dtype=np.uint8)

    coarse = rng.integers(0, 60, size=(height // 8, width // 8), dtype=np.uint8)
    gray = cv2.add(gray, cv2.resize(coarse, (width, height), interpolation=cv2.INTER_LINEAR))

    block = 32
    for row in range(3, 13):
        for col in range(3, 13):
            if (row + col) % 2 == 0:
                y0, x0 = row * block, col * block
                color = 235 if (row * 7 + col * 3) % 3 != 0 else 25
                cv2.rectangle(gray, (x0, y0), (x0 + block - 4, y0 + block - 4), int(color), -1)

    for _ in range(40):
        cx = int(rng.integers(48, width - 48))
        cy = int(rng.integers(48, height - 48))
        rad = int(rng.integers(6, 22))
        col_val = int(rng.choice([10, 245]))
        thickness = -1 if int(rng.integers(0, 2)) == 0 else 2
        cv2.circle(gray, (cx, cy), rad, col_val, thickness)

    for _ in range(25):
        x1 = int(rng.integers(32, width - 32))
        y1 = int(rng.integers(32, height - 32))
        x2 = int(np.clip(x1 + rng.integers(-60, 61), 16, width - 16))
        y2 = int(np.clip(y1 + rng.integers(-60, 61), 16, height - 16))
        cv2.line(gray, (x1, y1), (x2, y2), int(rng.choice([0, 255])), 2)

    noise = rng.integers(-12, 13, size=(height, width), dtype=np.int16)
    gray = np.clip(gray.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def _make_epipolar_synthetic_features() -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Generate deterministic corresponding 2D keypoints for 2 pinhole views + unit descriptors."""
    rng = np.random.default_rng(1337)
    n_pts = 20
    # Spread 3D points well across depth so F is well-conditioned
    pts_3d = np.column_stack([
        rng.uniform(-40.0, 40.0, size=n_pts),
        rng.uniform(-40.0, 40.0, size=n_pts),
        rng.uniform(180.0, 320.0, size=n_pts),
    ]).astype(np.float64)

    K = np.array([
        [450.0, 0.0, 160.0],
        [0.0, 450.0, 120.0],
        [0.0, 0.0, 1.0],
    ], dtype=np.float64)

    # View 0 at origin; View 1 translated and rotated slightly around Y
    theta = np.deg2rad(8.0)
    R1 = np.array([
        [np.cos(theta), 0.0, np.sin(theta)],
        [0.0, 1.0, 0.0],
        [-np.sin(theta), 0.0, np.cos(theta)],
    ], dtype=np.float64)
    t1 = np.array([-25.0, 6.0, 4.0], dtype=np.float64)

    proj0 = (K @ pts_3d.T).T
    pts0 = (proj0[:, :2] / proj0[:, 2:3]).astype(np.float32)

    pts_cam1 = (R1 @ pts_3d.T).T + t1
    proj1 = (K @ pts_cam1.T).T
    pts1 = (proj1[:, :2] / proj1[:, 2:3]).astype(np.float32)

    # Distinct orthonormal 64-D unit descriptors -> cosine sim 1.0 for matches, 0.0 otherwise
    desc = np.eye(64, dtype=np.float32)[:n_pts]
    return pts0, pts1, desc


# ---------------------------------------------------------------------------
# 1. model_registry.py Wave 3 coverage
# ---------------------------------------------------------------------------


def test_wave3_package_exports() -> None:
    expected = {
        "DEFAULT_DSINE_MODEL_ID",
        "MAX_NORMAL_ESTIMATOR_DIM",
        "estimate_selective_normals",
        "load_local_pinned_digests",
        "read_world_normals_bin",
        "resolve_pinned_digest",
        "write_world_normals_bin",
    }
    assert expected.issubset(set(hypermesh_ml.__all__))
    for name in expected:
        assert hasattr(hypermesh_ml, name)


def test_model_registry_wave3_fp16_specs_and_listing() -> None:
    dsine = get_model_spec("dsine-fp16")
    xfeat = get_model_spec("xfeat-fp16")
    lightglue = get_model_spec("lightglue-fp16")

    assert dsine.license_spdx == "MIT"
    assert dsine.sha256 is None
    assert xfeat.license_spdx == "Apache-2.0"
    assert xfeat.sha256 is None
    assert lightglue.license_spdx == "Apache-2.0"
    assert lightglue.sha256 is None

    base_ids = {spec.model_id for spec in list_registered_models(include_fp16_aliases=False)}
    assert base_ids == {"xfeat", "lightglue", "dsine", "birefnet-lite"}
    assert len(base_ids) == 4

    all_ids = {spec.model_id for spec in list_registered_models(include_fp16_aliases=True)}
    assert all_ids == {
        "xfeat",
        "lightglue",
        "dsine",
        "birefnet-lite",
        "dsine-fp16",
        "xfeat-fp16",
        "lightglue-fp16",
    }
    assert len(all_ids) == 7


def test_load_local_pinned_digests_valid_flat_and_nested(tmp_path: Path) -> None:
    flat_path = _write_manifest(
        tmp_path / "flat.json",
        {"dsine-fp16": _DUMMY_HEX_A.upper()},
    )
    assert load_local_pinned_digests(flat_path) == {"dsine-fp16": _DUMMY_HEX_A}

    nested_path = _write_manifest(
        tmp_path / "nested.json",
        {
            "version": 1,
            "models": {
                "xfeat-fp16": {"sha256": _DUMMY_HEX_B.upper()},
                "lightglue-fp16": _DUMMY_HEX_C.upper(),
            },
        },
    )
    assert load_local_pinned_digests(nested_path) == {
        "xfeat-fp16": _DUMMY_HEX_B,
        "lightglue-fp16": _DUMMY_HEX_C,
    }


def test_load_local_pinned_digests_security_and_validation(tmp_path: Path) -> None:
    # Symlinked manifest path -> UnsafeCachePathError
    real_manifest = _write_manifest(tmp_path / "real.json", {"dsine-fp16": _DUMMY_HEX_A})
    link_manifest = tmp_path / "link.json"
    link_manifest.symlink_to(real_manifest)
    with pytest.raises(UnsafeCachePathError):
        load_local_pinned_digests(link_manifest)

    # Oversized manifest (> 1 MiB) -> ValueError
    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b" " * (1024 * 1024 + 1))
    with pytest.raises(ValueError, match="1 MiB"):
        load_local_pinned_digests(oversized)

    # Invalid / short / placeholder digests -> UnpinnedModelError
    for bad_digest in ("", "short", "TODO_PIN_SHA256", "z" * 64, "a" * 63):
        bad_path = _write_manifest(tmp_path / "bad_digest.json", {"dsine-fp16": bad_digest})
        with pytest.raises(UnpinnedModelError):
            load_local_pinned_digests(bad_path)

    # Banned NC models -> LicensePolicyError
    for banned_id in ("vggt-1b", "dust3r", "mast3r", "superpoint", "2dgs"):
        nc_path = _write_manifest(tmp_path / f"nc_{banned_id}.json", {banned_id: _DUMMY_HEX_A})
        with pytest.raises(LicensePolicyError):
            load_local_pinned_digests(nc_path)

    # Unknown model ID -> KeyError
    unknown_path = _write_manifest(tmp_path / "unknown.json", {"nonexistent-model-xyz": _DUMMY_HEX_A})
    with pytest.raises(KeyError):
        load_local_pinned_digests(unknown_path)


def test_resolve_pinned_digest_sources_and_alias_fallback(tmp_path: Path) -> None:
    # Explicit mapping + alias fallback (dsine <-> dsine-fp16)
    assert resolve_pinned_digest("dsine-fp16", pinned_digests={"dsine-fp16": _DUMMY_HEX_A.upper()}) == _DUMMY_HEX_A
    assert resolve_pinned_digest("dsine", pinned_digests={"dsine-fp16": _DUMMY_HEX_A}) == _DUMMY_HEX_A
    assert resolve_pinned_digest("dsine-fp16", pinned_digests={"dsine": _DUMMY_HEX_B}) == _DUMMY_HEX_B

    # Explicit manifest_path
    explicit_manifest = _write_manifest(tmp_path / "explicit.json", {"xfeat-fp16": _DUMMY_HEX_C})
    assert resolve_pinned_digest("xfeat-fp16", manifest_path=explicit_manifest) == _DUMMY_HEX_C
    assert resolve_pinned_digest("xfeat", manifest_path=explicit_manifest) == _DUMMY_HEX_C

    # Default <models_dir>/pinned_digests.json
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    _write_manifest(models_dir / "pinned_digests.json", {"dsine": _DUMMY_HEX_A})
    assert resolve_pinned_digest("dsine-fp16", models_dir=models_dir) == _DUMMY_HEX_A

    # Symlinked default pinned_digests.json -> UnsafeCachePathError
    sym_models = tmp_path / "sym_models"
    sym_models.mkdir()
    (sym_models / "pinned_digests.json").symlink_to(explicit_manifest)
    with pytest.raises(UnsafeCachePathError):
        resolve_pinned_digest("dsine-fp16", models_dir=sym_models)


# ---------------------------------------------------------------------------
# 2. normal_estimator.py Wave 3 coverage
# ---------------------------------------------------------------------------


def test_normal_estimator_blocks_nc_model_immediately(tmp_path: Path) -> None:
    called = False

    def _boom(_x: np.ndarray) -> np.ndarray:
        nonlocal called
        called = True
        raise AssertionError("Predictor must never run for banned NC model")

    img = np.zeros((64, 64, 3), dtype=np.uint8)
    with pytest.raises(LicensePolicyError):
        estimate_selective_normals(
            img,
            model_id="vggt-1b",
            models_dir=tmp_path / "never_touched",
            predictor=_boom,
        )
    assert called is False


def test_normal_estimator_graceful_skip_and_unavailable_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img = np.zeros((64, 64, 3), dtype=np.uint8)

    # Photometric stereo preferred -> skipped cleanly (no ML used)
    ps_res = estimate_selective_normals(img, has_photometric_stereo=True)
    assert ps_res["available"] is True
    assert ps_res["skipped"] is True
    assert ps_res["used_ml"] is False
    assert ps_res["reason"] == "photometric_stereo_preferred"
    assert ps_res["normal_bin_path"] is None

    # Empty low_confidence_mask -> skipped cleanly (no ML used)
    empty_mask = np.zeros((64, 64), dtype=bool)
    mask_res = estimate_selective_normals(img, low_confidence_mask=empty_mask)
    assert mask_res["available"] is True
    assert mask_res["skipped"] is True
    assert mask_res["used_ml"] is False
    assert mask_res["reason"] == "no_low_confidence_pixels"
    assert mask_res["normal_bin_path"] is None

    # Missing .mlpackage -> available=False, reason="missing_artifact"
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    miss_res = estimate_selective_normals(img, models_dir=models_dir)
    assert miss_res["available"] is False
    assert miss_res["skipped"] is True
    assert miss_res["used_ml"] is False
    assert miss_res["reason"] == "missing_artifact"

    # Existing .mlpackage without pinned digest
    _pkg_path, pkg_sha = _create_fake_mlpackage(models_dir, DEFAULT_DSINE_MODEL_ID, "dsine_fp16.mlpackage")
    unpin_res = estimate_selective_normals(img, models_dir=models_dir)
    assert unpin_res["available"] is False
    assert unpin_res["skipped"] is True
    assert unpin_res["used_ml"] is False
    assert unpin_res["reason"] == "unpinned_sha256"

    with pytest.raises(UnpinnedModelError):
        estimate_selective_normals(img, models_dir=models_dir, strict_unpinned=True)

    # Wrong pinned digest -> DigestMismatchError
    wrong_sha = ("0" * 64) if pkg_sha != ("0" * 64) else ("1" * 64)
    with pytest.raises(DigestMismatchError):
        estimate_selective_normals(
            img,
            models_dir=models_dir,
            pinned_digests={DEFAULT_DSINE_MODEL_ID: wrong_sha},
        )

    # Verified pinned .mlpackage with coremltools absent -> missing_coremltools
    monkeypatch.setitem(sys.modules, "coremltools", None)
    no_ct_res = estimate_selective_normals(
        img,
        models_dir=models_dir,
        pinned_digests={DEFAULT_DSINE_MODEL_ID: pkg_sha},
    )
    assert no_ct_res["available"] is False
    assert no_ct_res["skipped"] is True
    assert no_ct_res["used_ml"] is False
    assert no_ct_res["reason"] == "missing_coremltools"


def test_normal_estimator_mocked_coreml_clamp_rotate_mask_and_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models_dir = tmp_path / "models"
    _pkg_path, pkg_sha = _create_fake_mlpackage(models_dir, "dsine-fp16", "dsine_fp16.mlpackage")
    _write_manifest(models_dir / "pinned_digests.json", {"dsine-fp16": pkg_sha})

    captured_shapes: List[Tuple[int, ...]] = []

    # Non-unit camera-space normal [2, 0, 0] -> normalized [1, 0, 0]
    class _FakeDsineModel:
        def get_spec(self) -> Any:
            return types.SimpleNamespace(
                description=types.SimpleNamespace(input=[types.SimpleNamespace(name="image")])
            )

        def predict(self, inputs: Dict[str, Any]) -> Dict[str, np.ndarray]:
            x = np.asarray(inputs["image"])
            captured_shapes.append(tuple(x.shape))
            _b, _c, h, w = x.shape
            out = np.zeros((1, 3, h, w), dtype=np.float32)
            out[:, 0, :, :] = 2.0
            return {"normals": out}

    fake_ct = _make_fake_coremltools(lambda _path, _cu: _FakeDsineModel())
    monkeypatch.setitem(sys.modules, "coremltools", fake_ct)

    # Oversized 900x1200 RGB image -> clamped to 480x640 (max_dim <= 640, aspect preserved)
    rgb = np.full((900, 1200, 3), 127, dtype=np.uint8)
    mask = np.zeros((900, 1200), dtype=bool)
    mask[300:600, 400:800] = True

    # 90-degree rotation around Z (non-symmetric so R^T vs R is verified)
    r_w2c = np.array([
        [0.0, -1.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0],
    ], dtype=np.float32)
    expected_world = r_w2c.T @ np.array([1.0, 0.0, 0.0], dtype=np.float32)  # [0, -1, 0]

    out_bin = tmp_path / "out" / "normals.bin"
    res = estimate_selective_normals(
        rgb,
        low_confidence_mask=mask,
        R_world_to_cam=r_w2c,
        output_bin_path=out_bin,
        models_dir=models_dir,
    )

    assert res["available"] is True
    assert res["skipped"] is False
    assert res["used_ml"] is True
    assert res["model_id"] == "dsine-fp16"
    assert res["reason"] is None
    assert res["height"] == 480
    assert res["width"] == 640
    assert max(res["height"], res["width"]) <= MAX_NORMAL_ESTIMATOR_DIM
    assert captured_shapes == [(1, 3, 480, 640)]
    assert res["normal_bin_path"] == str(out_bin)
    assert out_bin.is_file()

    # Check selective masking and unit world normals
    normals = res["normals"]
    assert normals.shape == (480, 640, 3)
    assert normals.dtype == np.float32

    mask_small = cv2.resize(mask.astype(np.uint8), (640, 480), interpolation=cv2.INTER_NEAREST) > 0
    assert res["masked_pixel_count"] == int(np.count_nonzero(mask_small))
    assert res["total_pixel_count"] == 480 * 640

    # Unmasked pixels strictly [0.0, 0.0, 0.0]
    np.testing.assert_array_equal(normals[~mask_small], 0.0)

    # Masked pixels unit vectors matching R^T @ n_cam
    masked_vecs = normals[mask_small]
    np.testing.assert_allclose(np.linalg.norm(masked_vecs, axis=1), 1.0, atol=1e-6)
    np.testing.assert_allclose(masked_vecs, np.broadcast_to(expected_world, masked_vecs.shape), atol=1e-6)

    # Bit-for-bit float32 round-trip via read_world_normals_bin
    reloaded = read_world_normals_bin(out_bin, 480, 640)
    assert reloaded.shape == (480, 640, 3)
    assert reloaded.dtype == np.float32
    np.testing.assert_array_equal(reloaded, normals)


def test_normal_estimator_symlink_rejections(tmp_path: Path) -> None:
    arr = np.zeros((32, 32, 3), dtype=np.float32)
    arr[:, :, 2] = 1.0

    # Symlinked output_bin_path
    real_out = tmp_path / "real_normals.bin"
    real_out.write_bytes(b"")
    link_out = tmp_path / "link_normals.bin"
    link_out.symlink_to(real_out)
    with pytest.raises(UnsafeCachePathError):
        write_world_normals_bin(link_out, arr)

    # Symlinked parent directory
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir)
    with pytest.raises(UnsafeCachePathError):
        write_world_normals_bin(link_dir / "normals.bin", arr)

    # Symlinked read_world_normals_bin path
    valid_bin = write_world_normals_bin(real_dir / "valid.bin", arr)
    link_read = tmp_path / "link_read.bin"
    link_read.symlink_to(valid_bin)
    with pytest.raises(UnsafeCachePathError):
        read_world_normals_bin(link_read, 32, 32)

    # Symlinked input image path
    real_img = tmp_path / "real_img.png"
    cv2.imwrite(str(real_img), np.zeros((32, 32, 3), dtype=np.uint8))
    link_img = tmp_path / "link_img.png"
    link_img.symlink_to(real_img)
    with pytest.raises(UnsafeCachePathError):
        estimate_selective_normals(
            link_img,
            predictor=lambda x: np.zeros((1, 3, x.shape[2], x.shape[3]), dtype=np.float32),
        )


# ---------------------------------------------------------------------------
# 3. neighbor_matcher.py Wave 3 CoreML hooks coverage
# ---------------------------------------------------------------------------


def _make_xfeat_lightglue_views() -> Tuple[List[RigMatchView], np.ndarray, np.ndarray, np.ndarray]:
    pts0, pts1, desc = _make_epipolar_synthetic_features()
    # Encode view index in pixel channel [0, 0, 0] so fake XFeat returns exact view features
    img0 = np.full((240, 320, 3), 0, dtype=np.uint8)
    img1 = np.full((240, 320, 3), 100, dtype=np.uint8)
    views = [
        RigMatchView(view_id="v0", image=img0, turntable_deg=0.0, arm_deg=25.0, ring_id=0),
        RigMatchView(view_id="v1", image=img1, turntable_deg=20.0, arm_deg=25.0, ring_id=0),
    ]
    return views, pts0, pts1, desc


@pytest.mark.parametrize("requested_backend", ["coreml_xfeat", "auto"])
def test_neighbor_matcher_coreml_xfeat_only_pinned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requested_backend: str,
) -> None:
    models_dir = tmp_path / "models"
    _xf_path, xf_sha = _create_fake_mlpackage(models_dir, "xfeat-fp16", "xfeat_fp16.mlpackage", b"xfeat-v1")
    manifest = _write_manifest(tmp_path / "manifest.json", {"xfeat-fp16": xf_sha})

    views, pts0, pts1, desc = _make_xfeat_lightglue_views()

    class _FakeXFeat:
        def predict(self, inputs: Dict[str, Any]) -> Dict[str, np.ndarray]:
            nchw = np.asarray(inputs["image"])
            is_view1 = float(nchw[0, 0, 0, 0]) > 0.2
            return {
                "keypoints": pts1 if is_view1 else pts0,
                "descriptors": desc,
            }

    fake_ct = _make_fake_coremltools(lambda _path, _cu: _FakeXFeat())
    monkeypatch.setitem(sys.modules, "coremltools", fake_ct)

    results = match_rig_neighbors(
        views,
        window=1,
        backend=requested_backend,
        models_dir=models_dir,
        manifest_path=manifest,
        min_inliers=8,
    )
    assert len(results) == 1
    item = results[0]
    assert item["view_a"] == "v0"
    assert item["view_b"] == "v1"
    assert item["backend"] == "coreml_xfeat"
    assert item["inliers"] >= 8
    assert item["pts_a"].shape == (item["inliers"], 2)
    assert item["pts_b"].shape == (item["inliers"], 2)


def test_neighbor_matcher_coreml_xfeat_plus_lightglue_pinned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models_dir = tmp_path / "models"
    _xf_path, xf_sha = _create_fake_mlpackage(models_dir, "xfeat-fp16", "xfeat_fp16.mlpackage", b"xfeat-v1")
    _lg_path, lg_sha = _create_fake_mlpackage(
        models_dir,
        "lightglue-fp16",
        "lightglue_xfeat_fp16.mlpackage",
        b"lightglue-v1",
    )

    views, pts0, pts1, desc = _make_xfeat_lightglue_views()

    class _FakeXFeat:
        def predict(self, inputs: Dict[str, Any]) -> Dict[str, np.ndarray]:
            nchw = np.asarray(inputs["image"])
            is_view1 = float(nchw[0, 0, 0, 0]) > 0.2
            return {
                "keypoints": pts1 if is_view1 else pts0,
                "descriptors": desc,
            }

    class _FakeLightGlue:
        def predict(self, inputs: Dict[str, Any]) -> Dict[str, np.ndarray]:
            n = int(np.asarray(inputs["keypoints0"]).shape[1])
            idx = np.arange(n, dtype=np.int32)
            return {"matches": np.stack([idx, idx], axis=1)[None, ...]}

    def _factory(path: str, _cu: object) -> Any:
        return _FakeLightGlue() if "lightglue" in Path(path).name else _FakeXFeat()

    monkeypatch.setitem(sys.modules, "coremltools", _make_fake_coremltools(_factory))

    results = match_rig_neighbors(
        views,
        window=1,
        backend="auto",
        models_dir=models_dir,
        pinned_digests={"xfeat-fp16": xf_sha, "lightglue-fp16": lg_sha},
        min_inliers=8,
    )
    assert len(results) == 1
    item = results[0]
    assert item["backend"] == "coreml_xfeat_lightglue"
    assert item["inliers"] >= 8
    assert item["pts_a"].shape == (item["inliers"], 2)
    assert item["pts_b"].shape == (item["inliers"], 2)


def test_neighbor_matcher_unpinned_fallback_tampered_digest_and_symlink_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models_dir = tmp_path / "models"
    _xf_path, xf_sha = _create_fake_mlpackage(models_dir, "xfeat-fp16", "xfeat_fp16.mlpackage", b"xfeat-v1")

    # Synthetic textured views with small known perspective warp for OpenCV fallback
    base_bgr = _make_synthetic_textured_bgr(512, 512)
    h, w = base_bgr.shape[:2]
    src_quad = np.array([[40, 40], [w - 40, 40], [w - 40, h - 40], [40, h - 40]], dtype=np.float32)
    dst_quad = src_quad + np.array([[8, 2], [6, 5], [7, 4], [9, 1]], dtype=np.float32)
    warped_bgr = cv2.warpPerspective(base_bgr, cv2.getPerspectiveTransform(src_quad, dst_quad), (w, h))
    textured_views = [
        RigMatchView(view_id="t0", image=base_bgr, turntable_deg=0.0, arm_deg=20.0, ring_id=0),
        RigMatchView(view_id="t1", image=warped_bgr, turntable_deg=20.0, arm_deg=20.0, ring_id=0),
    ]

    # Ensure coremltools would succeed if called, so we truly test digest/pin gating
    monkeypatch.setitem(
        sys.modules,
        "coremltools",
        _make_fake_coremltools(lambda _p, _cu: pytest.fail("Unverified model must not load")),
    )

    # 1. Unpinned xfeat-fp16: coreml_xfeat raises UnpinnedModelError
    with pytest.raises(UnpinnedModelError):
        match_rig_neighbors(textured_views, window=1, backend="coreml_xfeat", models_dir=models_dir)

    # 2. Unpinned xfeat-fp16: auto cleanly falls back to OpenCV with verified matches
    fallback_res = match_rig_neighbors(textured_views, window=1, backend="auto", models_dir=models_dir)
    assert len(fallback_res) == 1
    assert fallback_res[0]["backend"] in ("opencv_akaze", "opencv_orb")
    assert fallback_res[0]["inliers"] >= 8

    # 3. Tampered / mismatched digest raises DigestMismatchError even with backend="auto"
    wrong_sha = ("0" * 64) if xf_sha != ("0" * 64) else ("1" * 64)
    with pytest.raises(DigestMismatchError):
        match_rig_neighbors(
            textured_views,
            window=1,
            backend="auto",
            models_dir=models_dir,
            pinned_digests={"xfeat-fp16": wrong_sha},
        )

    # 4. Symlinked models_dir raises UnsafeCachePathError even with backend="auto"
    sym_models_dir = tmp_path / "models_symlink"
    sym_models_dir.symlink_to(models_dir)
    with pytest.raises(UnsafeCachePathError):
        match_rig_neighbors(
            textured_views,
            window=1,
            backend="auto",
            models_dir=sym_models_dir,
        )
