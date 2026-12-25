# SPDX-License-Identifier: AGPL-3.0-or-later
"""AGPL-3.0-clean O(N) rig-neighbor sparse feature matcher for HyperMesh Bundle Adjustment.

Matches strictly within a bounded circular rig-neighbor graph:
- ``±window`` adjacent views within each elevation ring.
- Nearest cross-elevation ring neighbors between adjacent rings.
Never performs ``O(N^2)`` all-pairs matching.

Backends:
- Built-in OpenCV ``AKAZE`` (default) and ``ORB`` + Lowe ratio test + RANSAC Fundamental
  Matrix geometric verification (zero external downloads, works on any Apple Silicon Mac).
- Optional pluggable CoreML FP16 hook for Apache-2.0 ``xfeat`` + ``lightglue``, strictly
  gated through :mod:`tools.hypermesh_ml.model_registry` (pinned SHA-256 + symlink-safe
  local cache; zero auto-download, zero PyTorch runtime, zero NC weights).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from tools.hypermesh_ml.model_registry import (
    DigestMismatchError,
    UnpinnedModelError,
    UnsafeCachePathError,
    get_model_spec,
    resolve_model_cache_path,
    resolve_pinned_digest,
    verify_model_artifact_sha256,
)

VALID_MATCHER_BACKENDS = frozenset({"auto", "akaze", "orb", "coreml_xfeat"})
_DEFAULT_MAX_IMAGE_DIM = 1280


@dataclass(frozen=True)
class RigMatchView:
    """Normalized view metadata + image reference for O(N) rig-neighbor matching."""

    view_id: str
    image: Union[np.ndarray, Path, str]
    turntable_deg: Optional[float] = None
    arm_deg: Optional[float] = None
    ring_id: Optional[Union[str, int]] = None
    R: Optional[np.ndarray] = None
    t: Optional[np.ndarray] = None


def _normalize_view(raw: Union[RigMatchView, Mapping[str, Any]], idx: int) -> RigMatchView:
    if isinstance(raw, RigMatchView):
        return raw
    if not isinstance(raw, Mapping):
        raise TypeError(f"Expected RigMatchView or mapping for view index {idx}")
    vid = str(raw.get("view_id") or raw.get("id") or f"view_{idx:03d}")
    img = raw.get("image")
    if img is None:
        img = raw.get("image_path")
    if img is None:
        raise ValueError(f"View '{vid}' is missing 'image' or 'image_path'")
    tt = raw.get("turntable_deg")
    arm = raw.get("arm_deg")
    ring = raw.get("ring_id")
    return RigMatchView(
        view_id=vid,
        image=img,
        turntable_deg=float(tt) if tt is not None else None,
        arm_deg=float(arm) if arm is not None else None,
        ring_id=ring,
        R=np.asarray(raw["R"], dtype=np.float64).reshape(3, 3) if raw.get("R") is not None else None,
        t=np.asarray(raw["t"], dtype=np.float64).reshape(3) if raw.get("t") is not None else None,
    )


def _view_spherical_angles(view: RigMatchView, fallback_idx: int, total: int) -> Tuple[float, float]:
    """Return ``(azimuth_deg in [0, 360), elevation_deg in [-90, 90])`` for rig graph ordering."""
    if view.turntable_deg is not None and view.arm_deg is not None:
        return float(view.turntable_deg) % 360.0, float(view.arm_deg)
    if view.R is not None and view.t is not None:
        c_pos = -(view.R.T @ view.t)
        r = float(np.linalg.norm(c_pos))
        if r > 1e-6:
            az = math.degrees(math.atan2(float(c_pos[1]), float(c_pos[0]))) % 360.0
            el = math.degrees(math.asin(max(-1.0, min(1.0, float(c_pos[2]) / r))))
            return (
                float(view.turntable_deg) % 360.0 if view.turntable_deg is not None else az,
                float(view.arm_deg) if view.arm_deg is not None else el,
            )
    az_fallback = (360.0 * float(fallback_idx) / float(max(1, total))) % 360.0
    el_fallback = float(view.arm_deg) if view.arm_deg is not None else 30.0
    return (
        float(view.turntable_deg) % 360.0 if view.turntable_deg is not None else az_fallback,
        el_fallback,
    )


def _circular_angle_diff_deg(a: float, b: float) -> float:
    return abs(((a - b + 180.0) % 360.0) - 180.0)


def build_rig_neighbor_pairs(
    views: Sequence[Union[RigMatchView, Mapping[str, Any]]],
    *,
    window: int = 2,
    cross_ring_neighbors: int = 1,
) -> List[Tuple[int, int]]:
    """Build strictly ``O(N)`` undirected neighbor index pairs ``(idx_a, idx_b)`` across rig rings.

    - Within each elevation ring: connects each view to ``±window`` circular neighbors.
    - Across adjacent elevation rings: connects each view to the ``cross_ring_neighbors``
      nearest-azimuth views in the next ring.
    """
    n = len(views)
    if n < 2:
        return []

    win = max(1, min(6, int(window)))
    cross_k = max(0, min(3, int(cross_ring_neighbors)))

    norm_views = [_normalize_view(v, i) for i, v in enumerate(views)]
    angles = [_view_spherical_angles(v, i, n) for i, v in enumerate(norm_views)]

    # Group into elevation rings (explicit ring_id or 5-degree quantized elevation band)
    rings: Dict[Any, List[Tuple[int, float, float]]] = {}
    for idx, (v, (az, el)) in enumerate(zip(norm_views, angles, strict=True)):
        key: Any = ("explicit", v.ring_id) if v.ring_id is not None else ("band", int(round(el / 5.0)) * 5)
        rings.setdefault(key, []).append((idx, az, el))

    # Sort rings by mean elevation ascending, and views within each ring by azimuth ascending
    ordered_rings: List[List[Tuple[int, float, float]]] = []
    for _k, members in rings.items():
        members.sort(key=lambda item: item[1])
        ordered_rings.append(members)
    ordered_rings.sort(key=lambda ring: sum(m[2] for m in ring) / float(len(ring)))

    pair_set: set[Tuple[int, int]] = set()

    def _add_pair(a: int, b: int) -> None:
        if a != b:
            pair_set.add((a, b) if a < b else (b, a))

    # 1. Intra-ring circular ±window neighbors
    for ring in ordered_rings:
        ring_len = len(ring)
        if ring_len < 2:
            continue
        eff_win = min(win, ring_len - 1)
        for pos in range(ring_len):
            idx_a = ring[pos][0]
            for step in range(1, eff_win + 1):
                idx_b = ring[(pos + step) % ring_len][0]
                _add_pair(idx_a, idx_b)

    # 2. Adjacent cross-elevation ring nearest-azimuth neighbors
    if cross_k > 0 and len(ordered_rings) >= 2:
        for r_idx in range(len(ordered_rings) - 1):
            ring_lo = ordered_rings[r_idx]
            ring_hi = ordered_rings[r_idx + 1]
            # Connect from smaller or both directions via nearest azimuth (bounded O(N))
            for idx_a, az_a, _el_a in ring_lo:
                ranked = sorted(
                    ring_hi,
                    key=lambda item: _circular_angle_diff_deg(az_a, item[1]),
                )
                for idx_b, _az_b, _el_b in ranked[:cross_k]:
                    _add_pair(idx_a, idx_b)
            # Also ensure every view in ring_hi has at least one neighbor in ring_lo
            if len(ring_hi) > len(ring_lo):
                for idx_b, az_b, _el_b in ring_hi:
                    best_lo = min(ring_lo, key=lambda item: _circular_angle_diff_deg(az_b, item[1]))
                    _add_pair(best_lo[0], idx_b)

    return sorted(pair_set)


def _load_grayscale_bounded(
    image_src: Union[np.ndarray, Path, str],
    max_dim: int = _DEFAULT_MAX_IMAGE_DIM,
) -> Tuple[np.ndarray, float]:
    """Load an image into uint8 grayscale bounded to ``max_dim``, returning ``(gray, inv_scale)``."""
    if isinstance(image_src, np.ndarray):
        arr = image_src
    else:
        p = Path(image_src)
        if p.is_symlink():
            raise ValueError(f"Refusing symlinked input image: {p.name}")
        arr = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
        if arr is None:
            raise FileNotFoundError(f"Could not read image: {p.name}")

    if arr.ndim == 3:
        if arr.shape[2] == 4:
            gray = cv2.cvtColor(arr, cv2.COLOR_BGRA2GRAY)
        else:
            gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    elif arr.ndim == 2:
        gray = arr
    else:
        raise ValueError(f"Unsupported image shape: {arr.shape}")

    if gray.dtype != np.uint8:
        gray = np.clip(gray, 0, 255).astype(np.uint8)

    h, w = gray.shape[:2]
    max_side = max(h, w)
    if max_dim > 0 and max_side > max_dim:
        scale = float(max_dim) / float(max_side)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        gray = cv2.resize(gray, (new_w, new_h), interpolation=cv2.INTER_AREA)
        return gray, 1.0 / scale
    return gray, 1.0


def _load_rgb_bounded_for_xfeat(
    image_src: Union[np.ndarray, Path, str],
    max_dim: int = _DEFAULT_MAX_IMAGE_DIM,
) -> Tuple[np.ndarray, float]:
    """Load an image into RGB uint8 bounded to ``max_dim`` (<0.8 GB RAM), returning ``(rgb, inv_scale)``."""
    if isinstance(image_src, np.ndarray):
        arr = image_src
    else:
        p = Path(image_src)
        if p.is_symlink():
            raise ValueError(f"Refusing symlinked input image: {p.name}")
        arr = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if arr is None:
            raise FileNotFoundError(f"Could not read image: {p.name}")
        arr = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)

    if arr.ndim == 2:
        rgb = np.stack([arr, arr, arr], axis=-1)
    elif arr.ndim == 3 and arr.shape[2] == 4:
        rgb = arr[:, :, :3]
    elif arr.ndim == 3 and arr.shape[2] == 3:
        rgb = arr
    else:
        raise ValueError(f"Unsupported image shape: {arr.shape}")

    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)

    h, w = rgb.shape[:2]
    max_side = max(h, w)
    if max_dim > 0 and max_side > max_dim:
        scale = float(max_dim) / float(max_side)
        new_w = max(16, int(round(w * scale)))
        new_h = max(16, int(round(h * scale)))
        rgb = cv2.resize(rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
        return np.ascontiguousarray(rgb, dtype=np.uint8), 1.0 / scale
    return np.ascontiguousarray(rgb, dtype=np.uint8), 1.0


def _resolve_existing_model_path(
    primary_id: str,
    fallback_id: str,
    *,
    models_dir: Optional[Path] = None,
) -> Tuple[str, Optional[Path]]:
    """Resolve symlink-safe local path checking ``primary_id`` then ``fallback_id``."""
    primary_path = resolve_model_cache_path(primary_id, models_dir=models_dir)
    if primary_path.exists():
        return primary_id, primary_path
    fallback_path = resolve_model_cache_path(fallback_id, models_dir=models_dir)
    if fallback_path.exists():
        return fallback_id, fallback_path
    return primary_id, None


def _try_load_verified_coreml_xfeat_lightglue(
    models_dir: Optional[Path] = None,
    *,
    manifest_path: Optional[Path] = None,
    pinned_digests: Optional[Mapping[str, str]] = None,
) -> Optional[Tuple[Any, Optional[Any]]]:
    """Attempt to load pinned, symlink-safe CoreML FP16 ``xfeat-fp16`` (+ optional ``lightglue-fp16``).

    Returns ``None`` if ``coremltools`` or local ``xfeat`` artifact is unavailable.
    Strictly enforces ``model_registry`` symlink + pinned SHA-256 verification (fail-closed!).
    """
    xfeat_id, xfeat_path = _resolve_existing_model_path("xfeat-fp16", "xfeat", models_dir=models_dir)
    if xfeat_path is None:
        return None

    xfeat_sha = resolve_pinned_digest(
        xfeat_id,
        pinned_digests=pinned_digests,
        manifest_path=manifest_path,
        models_dir=models_dir,
    )
    # Fail closed if artifact exists on disk without a valid pinned SHA-256 or digest mismatches
    verify_model_artifact_sha256(xfeat_path, xfeat_sha, model_id=xfeat_id)

    lg_id, lg_path = _resolve_existing_model_path("lightglue-fp16", "lightglue", models_dir=models_dir)
    lg_verified_path: Optional[Path] = None
    if lg_path is not None:
        lg_sha = resolve_pinned_digest(
            lg_id,
            pinned_digests=pinned_digests,
            manifest_path=manifest_path,
            models_dir=models_dir,
        )
        if lg_sha:
            verify_model_artifact_sha256(lg_path, lg_sha, model_id=lg_id)
            lg_verified_path = lg_path

    try:
        import coremltools as ct  # type: ignore[import-not-found]
    except ImportError:
        return None

    get_model_spec(xfeat_id)
    xfeat_model = ct.models.MLModel(str(xfeat_path), compute_units=ct.ComputeUnit.ALL)
    lg_model = (
        ct.models.MLModel(str(lg_verified_path), compute_units=ct.ComputeUnit.ALL)
        if lg_verified_path is not None
        else None
    )
    return xfeat_model, lg_model


def _extract_coreml_xfeat_features(
    rgb: np.ndarray,
    inv_scale: float,
    xfeat_model: Any,
    *,
    max_keypoints: int,
) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    """Run CoreML FP16 XFeat model to extract bounded ``(K, 2)`` keypoints and ``(K, D)`` float32 descriptors."""
    cap = max(64, min(4096, int(max_keypoints)))
    nchw = np.ascontiguousarray(
        np.transpose(rgb.astype(np.float32) / np.float32(255.0), (2, 0, 1))[None, ...],
        dtype=np.float32,
    )
    out = xfeat_model.predict({"image": nchw})
    if not isinstance(out, Mapping):
        raise ValueError("CoreML XFeat predictor must return a mapping with 'keypoints' and 'descriptors'")
    raw_kps = np.asarray(out.get("keypoints", np.zeros((0, 2))), dtype=np.float32)
    raw_desc = np.asarray(out.get("descriptors", np.zeros((0, 64))), dtype=np.float32)
    if raw_kps.ndim == 3 and raw_kps.shape[0] == 1:
        raw_kps = raw_kps[0]
    if raw_desc.ndim == 3 and raw_desc.shape[0] == 1:
        raw_desc = raw_desc[0]
    if raw_kps.ndim != 2 or raw_kps.shape[1] < 2 or raw_kps.shape[0] == 0 or raw_desc.ndim != 2:
        return np.zeros((0, 2), dtype=np.float32), None

    k_n = min(int(raw_kps.shape[0]), int(raw_desc.shape[0]), cap)
    pts = np.ascontiguousarray(raw_kps[:k_n, :2] * np.float32(inv_scale), dtype=np.float32)
    desc = np.ascontiguousarray(raw_desc[:k_n], dtype=np.float32)
    norms = np.linalg.norm(desc, axis=1, keepdims=True)
    desc = desc / np.maximum(norms, np.float32(1e-6))
    return pts, desc


def _match_pair_coreml_xfeat(
    pts_a: np.ndarray,
    desc_a: Optional[np.ndarray],
    pts_b: np.ndarray,
    desc_b: Optional[np.ndarray],
    *,
    lightglue_model: Optional[Any] = None,
    ratio_thresh: float = 0.82,
    ransac_reproj_px: float = 3.0,
    min_inliers: int = 8,
) -> Tuple[np.ndarray, np.ndarray]:
    """Match CoreML XFeat descriptors via optional CoreML LightGlue or vectorized cosine MNN + RANSAC F."""
    if desc_a is None or desc_b is None or len(desc_a) < 2 or len(desc_b) < 2:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)

    if lightglue_model is not None:
        lg_out = lightglue_model.predict({
            "keypoints0": pts_a[None, ...],
            "keypoints1": pts_b[None, ...],
            "descriptors0": desc_a[None, ...],
            "descriptors1": desc_b[None, ...],
        })
        matches = np.asarray(lg_out.get("matches", np.zeros((0, 2), dtype=np.int32)), dtype=np.int32)
        if matches.ndim == 3 and matches.shape[0] == 1:
            matches = matches[0]
        if matches.ndim != 2 or matches.shape[1] < 2 or len(matches) < min_inliers:
            return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)
        valid = (
            (matches[:, 0] >= 0)
            & (matches[:, 0] < len(pts_a))
            & (matches[:, 1] >= 0)
            & (matches[:, 1] < len(pts_b))
        )
        matches = matches[valid]
        if len(matches) < min_inliers:
            return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)
        pa = np.ascontiguousarray(pts_a[matches[:, 0]], dtype=np.float32)
        pb = np.ascontiguousarray(pts_b[matches[:, 1]], dtype=np.float32)
    else:
        # Vectorized cosine similarity + mutual nearest neighbor + Lowe ratio test
        sim = desc_a @ desc_b.T  # (Ka, Kb) float32
        order_a = np.argsort(-sim, axis=1)
        best_b = order_a[:, 0]
        best_a_for_b = np.argmax(sim, axis=0)
        idx_a = np.arange(len(pts_a), dtype=np.int32)
        mutual = best_a_for_b[best_b] == idx_a
        # Convert cosine similarity to L2 distance on unit vectors: d = sqrt(max(0, 2 - 2*s))
        d1 = np.sqrt(np.maximum(np.float32(0.0), np.float32(2.0) - np.float32(2.0) * sim[idx_a, best_b]))
        second_b = order_a[:, 1]
        d2 = np.sqrt(np.maximum(np.float32(0.0), np.float32(2.0) - np.float32(2.0) * sim[idx_a, second_b]))
        good = mutual & (d1 < np.float32(ratio_thresh) * np.maximum(d2, np.float32(1e-6)))
        if int(np.count_nonzero(good)) < min_inliers:
            return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)
        pa = np.ascontiguousarray(pts_a[idx_a[good]], dtype=np.float32)
        pb = np.ascontiguousarray(pts_b[best_b[good]], dtype=np.float32)

    if len(pa) >= 8:
        _f_mat, inlier_mask = cv2.findFundamentalMat(
            pa,
            pb,
            method=cv2.FM_RANSAC,
            ransacReprojThreshold=float(ransac_reproj_px),
            confidence=0.995,
        )
        if inlier_mask is not None:
            mask_flat = inlier_mask.ravel().astype(bool)
            pa = pa[mask_flat]
            pb = pb[mask_flat]

    if len(pa) < min_inliers:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)
    return np.ascontiguousarray(pa, dtype=np.float32), np.ascontiguousarray(pb, dtype=np.float32)


def _create_akaze_detector() -> Optional[Any]:
    """Create an OpenCV AKAZE detector cleanly across OpenCV 4.x and OpenCV 5.x."""
    fn = getattr(cv2, "AKAZE_create", None)
    if callable(fn):
        return fn()
    xf = getattr(cv2, "xfeatures2d", None)
    fn_xf = getattr(xf, "AKAZE_create", None) if xf is not None else None
    if callable(fn_xf):
        return fn_xf()
    return None


def _extract_opencv_features(
    gray: np.ndarray,
    inv_scale: float,
    *,
    detector_kind: str,
    max_keypoints: int,
) -> Tuple[np.ndarray, Optional[np.ndarray], str]:
    """Extract bounded keypoints ``(K, 2) float32`` in original image coordinates and binary descriptors."""
    cap = max(64, min(4096, int(max_keypoints)))
    det = None
    used_kind = detector_kind
    if detector_kind != "orb":
        det = _create_akaze_detector()
        if det is None:
            used_kind = "orb"
    if det is None:
        det = cv2.ORB_create(nfeatures=cap)
        used_kind = "orb"

    kps, desc = det.detectAndCompute(gray, None)
    if used_kind == "akaze" and kps and desc is not None and len(kps) > cap:
        order = np.argsort([-kp.response for kp in kps])[:cap]
        kps = [kps[int(i)] for i in order]
        desc = desc[order]

    if not kps or desc is None or len(kps) == 0:
        return np.zeros((0, 2), dtype=np.float32), None, used_kind

    pts = np.array([[kp.pt[0] * inv_scale, kp.pt[1] * inv_scale] for kp in kps], dtype=np.float32)
    return pts, desc, used_kind


def _match_pair_opencv(
    pts_a: np.ndarray,
    desc_a: Optional[np.ndarray],
    pts_b: np.ndarray,
    desc_b: Optional[np.ndarray],
    *,
    ratio_thresh: float = 0.78,
    ransac_reproj_px: float = 3.0,
    min_inliers: int = 8,
) -> Tuple[np.ndarray, np.ndarray]:
    """Lowe ratio test + RANSAC Fundamental Matrix verification between two binary descriptor sets."""
    if desc_a is None or desc_b is None or len(desc_a) < 2 or len(desc_b) < 2:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)

    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    knn = bf.knnMatch(desc_a, desc_b, k=2)

    good_a: List[np.ndarray] = []
    good_b: List[np.ndarray] = []
    seen_train: set[int] = set()
    for pair in knn:
        if len(pair) < 2:
            continue
        m, n = pair[0], pair[1]
        if m.distance < ratio_thresh * n.distance and m.trainIdx not in seen_train:
            seen_train.add(m.trainIdx)
            good_a.append(pts_a[m.queryIdx])
            good_b.append(pts_b[m.trainIdx])

    if len(good_a) < min_inliers:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)

    pa = np.asarray(good_a, dtype=np.float32)
    pb = np.asarray(good_b, dtype=np.float32)

    # Geometric RANSAC verification via Fundamental Matrix (requires >= 8 correspondences)
    if len(pa) >= 8:
        _f_mat, inlier_mask = cv2.findFundamentalMat(
            pa,
            pb,
            method=cv2.FM_RANSAC,
            ransacReprojThreshold=float(ransac_reproj_px),
            confidence=0.995,
        )
        if inlier_mask is not None:
            mask_flat = inlier_mask.ravel().astype(bool)
            pa = pa[mask_flat]
            pb = pb[mask_flat]

    if len(pa) < min_inliers:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)
    return np.ascontiguousarray(pa, dtype=np.float32), np.ascontiguousarray(pb, dtype=np.float32)


def match_rig_neighbors(
    views: Sequence[Union[RigMatchView, Mapping[str, Any]]],
    *,
    window: int = 2,
    backend: str = "auto",
    max_keypoints: int = 1024,
    cross_ring_neighbors: int = 1,
    min_inliers: int = 8,
    max_image_dim: int = _DEFAULT_MAX_IMAGE_DIM,
    models_dir: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
    pinned_digests: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Match sparse features strictly across ``O(N)`` rig-neighbor pairs for Bundle Adjustment.

    Returns a list of verified pair dicts:
    ``{"view_a": str, "view_b": str, "pts_a": (K, 2) float32, "pts_b": (K, 2) float32, "inliers": int, "backend": str}``.
    """
    eff_backend = str(backend or "auto").strip().lower()
    if eff_backend not in VALID_MATCHER_BACKENDS:
        raise ValueError(
            f"Unsupported matcher backend '{backend}'. Allowed: {', '.join(sorted(VALID_MATCHER_BACKENDS))}"
        )

    if len(views) < 2:
        return []

    norm_views = [_normalize_view(v, i) for i, v in enumerate(views)]
    pairs = build_rig_neighbor_pairs(
        norm_views,
        window=window,
        cross_ring_neighbors=cross_ring_neighbors,
    )
    if not pairs:
        return []

    # Optional CoreML FP16 XFeat (+ optional LightGlue) hook gated strictly via model_registry
    coreml_bundle: Optional[Tuple[Any, Optional[Any]]] = None
    if eff_backend == "coreml_xfeat":
        coreml_bundle = _try_load_verified_coreml_xfeat_lightglue(
            models_dir=models_dir,
            manifest_path=manifest_path,
            pinned_digests=pinned_digests,
        )
        if coreml_bundle is None:
            raise RuntimeError(
                "CoreML XFeat + LightGlue artifacts or coremltools runtime are not available locally "
                "(zero auto-download; use backend='auto', 'akaze', or 'orb' for built-in OpenCV matching)."
            )
    elif eff_backend == "auto":
        try:
            coreml_bundle = _try_load_verified_coreml_xfeat_lightglue(
                models_dir=models_dir,
                manifest_path=manifest_path,
                pinned_digests=pinned_digests,
            )
        except (UnsafeCachePathError, DigestMismatchError):
            raise
        except (UnpinnedModelError, Exception):
            # Clean fallback to built-in OpenCV AKAZE/ORB when unpinned or runtime absent
            coreml_bundle = None

    needed_indices = sorted({idx for pair in pairs for idx in pair})
    eff_min_inliers = max(4, int(min_inliers))

    if coreml_bundle is not None:
        xfeat_model, lg_model = coreml_bundle
        backend_tag = "coreml_xfeat_lightglue" if lg_model is not None else "coreml_xfeat"
        cm_feats: Dict[int, Tuple[np.ndarray, Optional[np.ndarray]]] = {}
        for idx in needed_indices:
            rgb, inv_scale = _load_rgb_bounded_for_xfeat(norm_views[idx].image, max_dim=max_image_dim)
            cm_feats[idx] = _extract_coreml_xfeat_features(
                rgb,
                inv_scale,
                xfeat_model,
                max_keypoints=max_keypoints,
            )
        results: List[Dict[str, Any]] = []
        for idx_a, idx_b in pairs:
            pts_a, desc_a = cm_feats[idx_a]
            pts_b, desc_b = cm_feats[idx_b]
            matched_a, matched_b = _match_pair_coreml_xfeat(
                pts_a,
                desc_a,
                pts_b,
                desc_b,
                lightglue_model=lg_model,
                min_inliers=eff_min_inliers,
            )
            inlier_count = int(matched_a.shape[0])
            if inlier_count >= eff_min_inliers:
                results.append({
                    "view_a": norm_views[idx_a].view_id,
                    "view_b": norm_views[idx_b].view_id,
                    "pts_a": matched_a,
                    "pts_b": matched_b,
                    "inliers": inlier_count,
                    "backend": backend_tag,
                })
        cm_feats.clear()
        return results

    # Built-in OpenCV AKAZE / ORB path (bounded memory, zero persistent global cache)
    detector_kind = "orb" if eff_backend == "orb" else "akaze"
    actual_kind = detector_kind

    feats: Dict[int, Tuple[np.ndarray, Optional[np.ndarray]]] = {}
    for idx in needed_indices:
        gray, inv_scale = _load_grayscale_bounded(norm_views[idx].image, max_dim=max_image_dim)
        pts_i, desc_i, used_i = _extract_opencv_features(
            gray,
            inv_scale,
            detector_kind=detector_kind,
            max_keypoints=max_keypoints,
        )
        actual_kind = used_i
        feats[idx] = (pts_i, desc_i)
    backend_tag = f"opencv_{actual_kind}"

    results = []
    for idx_a, idx_b in pairs:
        pts_a, desc_a = feats[idx_a]
        pts_b, desc_b = feats[idx_b]
        matched_a, matched_b = _match_pair_opencv(
            pts_a,
            desc_a,
            pts_b,
            desc_b,
            min_inliers=eff_min_inliers,
        )
        inlier_count = int(matched_a.shape[0])
        if inlier_count >= eff_min_inliers:
            results.append({
                "view_a": norm_views[idx_a].view_id,
                "view_b": norm_views[idx_b].view_id,
                "pts_a": matched_a,
                "pts_b": matched_b,
                "inliers": inlier_count,
                "backend": backend_tag,
            })

    feats.clear()
    return results


__all__ = [
    "RigMatchView",
    "VALID_MATCHER_BACKENDS",
    "build_rig_neighbor_pairs",
    "match_rig_neighbors",
]
