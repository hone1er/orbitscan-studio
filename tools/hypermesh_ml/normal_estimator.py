# SPDX-License-Identifier: AGPL-3.0-or-later
"""Selective CoreML FP16 DSINE surface-normal estimator for HyperMesh Wave 3.

Design & Security Guarantees (16 GB RackMac safe, zero PyTorch, zero auto-download):
- Runs MIT-licensed ``dsine-fp16`` strictly via Apple Silicon CoreML FP16 (or injected
  predictor for unit tests), bounded to ``max_dim <= 640`` (<1.5 GB RAM).
- Strictly selective: skips ML entirely when 4-LED Photometric Stereo is present or when
  ``low_confidence_mask`` has zero low-confidence/hole pixels; zeroes out high-confidence
  pixels so ML never overrides confident MVS or 4-LED PS geometry.
- Fail-closed model loading via :mod:`tools.hypermesh_ml.model_registry` (NC blocklist,
  symlink-rejected cache, pinned 64-hex SHA-256 verification).
- Writes row-major little-endian float32 ``H×W×3`` unit world-normal ``.bin`` files
  atomically (symlink-rejected) matching Contract W3-C ``normal_bin_path``.
- Gracefully returns ``{"available": False, "reason": ...}`` when ``coremltools`` or a
  pinned ``.mlpackage`` is absent so lean installs and CI never break.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Union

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

DEFAULT_DSINE_MODEL_ID = "dsine-fp16"
MAX_NORMAL_ESTIMATOR_DIM = 640


def _load_rgb_bounded(
    image_src: Union[np.ndarray, Path, str],
    max_dim: int = MAX_NORMAL_ESTIMATOR_DIM,
) -> Tuple[np.ndarray, Tuple[int, int]]:
    """Load an image into RGB uint8 bounded strictly to ``<= 640`` px on the longest side."""
    cap = max(64, min(MAX_NORMAL_ESTIMATOR_DIM, int(max_dim)))
    if isinstance(image_src, np.ndarray):
        arr = image_src
    else:
        p = Path(image_src)
        if p.is_symlink():
            raise UnsafeCachePathError(f"Refusing symlinked input image: {p.name}")
        if not p.is_file():
            raise FileNotFoundError(f"Input image not found: {p.name}")
        arr = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if arr is None:
            raise ValueError(f"Could not decode input image: {p.name}")
        arr = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)

    if arr.ndim == 2:
        rgb = np.stack([arr, arr, arr], axis=-1)
    elif arr.ndim == 3 and arr.shape[2] == 4:
        rgb = arr[:, :, :3]
    elif arr.ndim == 3 and arr.shape[2] == 3:
        rgb = arr
    else:
        raise ValueError(f"Unsupported image shape for normal estimation: {arr.shape}")

    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)

    orig_h, orig_w = int(rgb.shape[0]), int(rgb.shape[1])
    max_side = max(orig_h, orig_w)
    if max_side > cap:
        scale = float(cap) / float(max_side)
        new_w = max(16, int(round(orig_w * scale)))
        new_h = max(16, int(round(orig_h * scale)))
        rgb = cv2.resize(rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(rgb, dtype=np.uint8), (orig_h, orig_w)


def _normalize_normal_tensor(raw_out: Any, target_hw: Tuple[int, int]) -> np.ndarray:
    """Normalize CoreML/predictor output into contiguous ``(H, W, 3)`` float32 unit vectors."""
    if isinstance(raw_out, Mapping):
        if "normals" in raw_out:
            arr = np.asarray(raw_out["normals"], dtype=np.float32)
        else:
            first_val = next(iter(raw_out.values()))
            arr = np.asarray(first_val, dtype=np.float32)
    else:
        arr = np.asarray(raw_out, dtype=np.float32)

    if arr.ndim == 4 and arr.shape[0] == 1:
        arr = arr[0]
    if arr.ndim != 3:
        raise ValueError(f"Expected 3D normal map tensor, got shape {arr.shape}")
    if arr.shape[0] == 3 and arr.shape[2] != 3:
        arr = np.transpose(arr, (1, 2, 0))
    if arr.shape[2] != 3:
        raise ValueError(f"Normal map must have 3 channels, got shape {arr.shape}")

    th, tw = int(target_hw[0]), int(target_hw[1])
    if arr.shape[0] != th or arr.shape[1] != tw:
        arr = cv2.resize(arr, (tw, th), interpolation=cv2.INTER_LINEAR)

    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32, copy=False)
    norms = np.linalg.norm(arr, axis=2, keepdims=True)
    degenerate = norms < np.float32(1e-6)
    safe_norms = np.where(degenerate, np.float32(1.0), norms)
    unit = arr / safe_norms
    if np.any(degenerate):
        unit[degenerate[:, :, 0]] = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    return np.ascontiguousarray(unit, dtype=np.float32)


def write_world_normals_bin(output_bin_path: Path, normals_hw3: np.ndarray) -> Path:
    """Atomically write row-major little-endian float32 ``H×W×3`` normals to ``output_bin_path``.

    Rejects symlinks on the target file and its parent directory BEFORE ``.resolve()``.
    """
    out_p = Path(output_bin_path)
    if out_p.is_symlink():
        raise UnsafeCachePathError(f"Refusing symlinked normal_bin_path: {out_p.name}")
    if out_p.parent.is_symlink():
        raise UnsafeCachePathError(f"Refusing symlinked output directory: {out_p.parent.name}")

    arr = np.ascontiguousarray(normals_hw3, dtype="<f4")
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) normal array, got {arr.shape}")

    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_name(f".{out_p.name}.{os.getpid()}.tmp")
    if tmp_p.is_symlink():
        raise UnsafeCachePathError(f"Refusing symlinked temp file: {tmp_p.name}")
    try:
        tmp_p.write_bytes(arr.tobytes())
        os.replace(tmp_p, out_p)
    except Exception:
        try:
            tmp_p.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return out_p


def read_world_normals_bin(bin_path: Path, height: int, width: int) -> np.ndarray:
    """Read a row-major little-endian float32 ``H×W×3`` world-normal ``.bin`` file safely."""
    p = Path(bin_path)
    if p.is_symlink():
        raise UnsafeCachePathError(f"Refusing symlinked normal_bin_path: {p.name}")
    if not p.is_file():
        raise FileNotFoundError(f"Normal .bin file not found: {p.name}")
    expected_bytes = int(height) * int(width) * 3 * 4
    raw = p.read_bytes()
    if len(raw) != expected_bytes:
        raise ValueError(
            f"Normal .bin size mismatch for ({height}, {width}, 3): expected {expected_bytes} bytes, got {len(raw)}"
        )
    return np.frombuffer(raw, dtype="<f4").reshape(int(height), int(width), 3).copy()


def _load_coreml_dsine_predictor(
    model_id: str,
    *,
    models_dir: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
    pinned_digests: Optional[Mapping[str, str]] = None,
    strict_unpinned: bool = False,
) -> Tuple[Optional[Callable[[np.ndarray], Any]], Optional[str]]:
    """Verify local pinned DSINE CoreML artifact and return ``(predictor_fn, unavailable_reason)``."""
    spec = get_model_spec(model_id)
    artifact_path = resolve_model_cache_path(spec.model_id, models_dir=models_dir)
    if not artifact_path.exists():
        # Also allow fallback lookup under base model id ("dsine") if user cached it there
        if spec.model_id == "dsine-fp16":
            alt_path = resolve_model_cache_path("dsine", models_dir=models_dir)
            if alt_path.exists():
                artifact_path = alt_path
            else:
                return None, "missing_artifact"
        else:
            return None, "missing_artifact"

    expected_sha = resolve_pinned_digest(
        spec.model_id,
        pinned_digests=pinned_digests,
        manifest_path=manifest_path,
        models_dir=models_dir,
    )
    if not expected_sha:
        if strict_unpinned:
            raise UnpinnedModelError(
                f"Refusing unpinned DSINE model '{spec.model_id}': pin a 64-hex SHA-256 digest first."
            )
        return None, "unpinned_sha256"

    verify_model_artifact_sha256(artifact_path, expected_sha, model_id=spec.model_id)

    try:
        import coremltools as ct  # type: ignore[import-not-found]
    except ImportError:
        return None, "missing_coremltools"

    mlmodel = ct.models.MLModel(str(artifact_path), compute_units=ct.ComputeUnit.ALL)
    spec_proto = mlmodel.get_spec()
    inputs_desc = spec_proto.description.input
    if not inputs_desc:
        return None, "invalid_coreml_model"
    input_name = str(inputs_desc[0].name)

    def _predict(nchw_f32: np.ndarray) -> Any:
        return mlmodel.predict({input_name: nchw_f32})

    return _predict, None


def estimate_selective_normals(
    image: Union[np.ndarray, Path, str],
    *,
    low_confidence_mask: Optional[np.ndarray] = None,
    R_world_to_cam: Optional[np.ndarray] = None,
    output_bin_path: Optional[Path] = None,
    max_dim: int = MAX_NORMAL_ESTIMATOR_DIM,
    model_id: str = DEFAULT_DSINE_MODEL_ID,
    models_dir: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
    pinned_digests: Optional[Mapping[str, str]] = None,
    has_photometric_stereo: bool = False,
    strict_unpinned: bool = False,
    predictor: Optional[Callable[[np.ndarray], Any]] = None,
) -> Dict[str, Any]:
    """Run selective CoreML FP16 DSINE surface-normal estimation on low-confidence/hole pixels.

    - Strictly validates ``model_id`` against AGPL-3.0 allowlist / NC blocklist.
    - Skips ML entirely if ``has_photometric_stereo=True`` or ``low_confidence_mask`` is empty.
    - Gracefully returns ``{"available": False, "reason": ...}`` when ``coremltools`` or a
      pinned ``.mlpackage`` is absent (never downloads weights).
    - When ``output_bin_path`` is supplied, atomically writes row-major float32 ``H×W×3`` unit
      world normals matching Contract W3-C ``normal_bin_path``.
    """
    # Always enforce AGPL-3.0 license guard & NC blocklist first
    spec = get_model_spec(model_id)

    if has_photometric_stereo:
        return {
            "available": True,
            "skipped": True,
            "used_ml": False,
            "model_id": spec.model_id,
            "reason": "photometric_stereo_preferred",
            "normal_bin_path": None,
        }

    if low_confidence_mask is not None:
        mask_arr = np.asarray(low_confidence_mask)
        if mask_arr.ndim != 2 or mask_arr.size == 0:
            raise ValueError("low_confidence_mask must be a non-empty 2D array")
        if int(np.count_nonzero(mask_arr > 0)) == 0:
            return {
                "available": True,
                "skipped": True,
                "used_ml": False,
                "model_id": spec.model_id,
                "reason": "no_low_confidence_pixels",
                "normal_bin_path": None,
            }

    if predictor is None:
        try:
            pred_fn, unavail_reason = _load_coreml_dsine_predictor(
                spec.model_id,
                models_dir=models_dir,
                manifest_path=manifest_path,
                pinned_digests=pinned_digests,
                strict_unpinned=strict_unpinned,
            )
        except (UnsafeCachePathError, DigestMismatchError, UnpinnedModelError):
            raise
        if pred_fn is None:
            return {
                "available": False,
                "skipped": True,
                "used_ml": False,
                "model_id": spec.model_id,
                "reason": unavail_reason or "unavailable",
                "normal_bin_path": None,
            }
    else:
        pred_fn = predictor

    rgb_u8, _orig_hw = _load_rgb_bounded(image, max_dim=max_dim)
    h_out, w_out = int(rgb_u8.shape[0]), int(rgb_u8.shape[1])

    # Prepare bounded float32 NCHW tensor [0, 1] (< 10 MB even at 640x640)
    nchw = np.ascontiguousarray(
        np.transpose(rgb_u8.astype(np.float32) / np.float32(255.0), (2, 0, 1))[None, ...],
        dtype=np.float32,
    )
    raw_pred = pred_fn(nchw)
    normals_cam = _normalize_normal_tensor(raw_pred, target_hw=(h_out, w_out))

    # Rotate camera-space unit normals to world frame if R_world_to_cam provided:
    # Since p_cam = R @ p_world + t, n_world = R^T @ n_cam = n_cam @ R for row vectors.
    if R_world_to_cam is not None:
        r_mat = np.asarray(R_world_to_cam, dtype=np.float32).reshape(3, 3)
        if not np.all(np.isfinite(r_mat)):
            raise ValueError("R_world_to_cam must be a finite 3x3 rotation matrix")
        normals_world = normals_cam @ r_mat
        norms = np.linalg.norm(normals_world, axis=2, keepdims=True)
        safe_norms = np.where(norms < np.float32(1e-6), np.float32(1.0), norms)
        normals_world = np.ascontiguousarray(normals_world / safe_norms, dtype=np.float32)
    else:
        normals_world = normals_cam

    masked_pixels = h_out * w_out
    if low_confidence_mask is not None:
        mask_u8 = (np.asarray(low_confidence_mask) > 0).astype(np.uint8)
        if mask_u8.shape[0] != h_out or mask_u8.shape[1] != w_out:
            mask_u8 = cv2.resize(mask_u8, (w_out, h_out), interpolation=cv2.INTER_NEAREST)
        sel = mask_u8 > 0
        masked_pixels = int(np.count_nonzero(sel))
        # Strictly zero out high-confidence pixels so ML prior never overrides MVS/PS geometry
        normals_world = np.where(sel[:, :, None], normals_world, np.float32(0.0)).astype(np.float32, copy=False)

    written_path: Optional[str] = None
    if output_bin_path is not None:
        written = write_world_normals_bin(output_bin_path, normals_world)
        written_path = str(written)

    return {
        "available": True,
        "skipped": False,
        "used_ml": True,
        "model_id": spec.model_id,
        "reason": None,
        "height": h_out,
        "width": w_out,
        "masked_pixel_count": masked_pixels,
        "total_pixel_count": h_out * w_out,
        "normals": normals_world,
        "normal_bin_path": written_path,
    }


__all__ = [
    "DEFAULT_DSINE_MODEL_ID",
    "MAX_NORMAL_ESTIMATOR_DIM",
    "estimate_selective_normals",
    "read_world_normals_bin",
    "write_world_normals_bin",
]
