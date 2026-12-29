# SPDX-License-Identifier: AGPL-3.0-or-later
"""Calibrated CAD-over-photo reprojection gate (`meshkit photo_reproject`).

Projects sharp CAD dihedral crease edges, boundary edges, and view-dependent
silhouette edges onto calibrated real reference photos in float64, renders a
high-resolution composite inspection sheet (>= 960x720 per panel), and computes
deterministic 2D silhouette IoU and contour pixel-distance metrics.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping, Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

from meshkit.io_utils import load_trimesh, to_json_safe

_NEAR_PLANE_MM = 1.0
_MIN_PANEL_W = 960
_MIN_PANEL_H = 720
_BANNER_H = 38
_SHEET_HEADER_H = 44
_PANEL_PAD = 10
_SCORE_MAX_DIM = 1600
_MAX_SESSION_JSON_BYTES = 16 * 1024 * 1024
_MAX_VIEWS_LIMIT = 24
_GRABCUT_MAX_DIM = 480
_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"})
_HEIF_EXTS = frozenset({".heic", ".heif"})
_RECON_FALLBACK_EXTS: tuple[str, ...] = (".jpg", ".jpeg", ".png")
_HEIF_OPENER_READY: bool | None = None


def _ensure_heif_opener() -> bool:
    """Register `pillow_heif` opener on demand when installed; return True if HEIF decoding is available."""
    global _HEIF_OPENER_READY
    if _HEIF_OPENER_READY is not None:
        return _HEIF_OPENER_READY
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        _HEIF_OPENER_READY = True
    except Exception:
        _HEIF_OPENER_READY = False
    return _HEIF_OPENER_READY


def resolve_canonical_transform_matrix(loaded_tf: Any) -> list[list[float]] | None:
    """Resolve a finite 4x4 raw-to-canonical transform matrix from a list/array or transform dict.

    Accepts:
    - raw 4x4 list/array, OR
    - dict containing `canonical_transform_4x4`, `scan_raw_to_canonical_4x4`,
      `transform_4x4`, `matrix`, OR `canonical_to_scan_raw_4x4` (automatically
      inverting when only `canonical_to_scan_raw_4x4` is present).
    """
    if loaded_tf is None:
        return None

    invert = False
    raw_mat: Any = loaded_tf
    if isinstance(loaded_tf, Mapping):
        raw_mat = None
        for key in ("canonical_transform_4x4", "scan_raw_to_canonical_4x4", "transform_4x4", "matrix"):
            val = loaded_tf.get(key)
            if val is not None:
                raw_mat = val
                break
        if raw_mat is None and loaded_tf.get("canonical_to_scan_raw_4x4") is not None:
            raw_mat = loaded_tf["canonical_to_scan_raw_4x4"]
            invert = True
        if raw_mat is None:
            raise ValueError(
                "Transform dict must contain one of canonical_transform_4x4, "
                "scan_raw_to_canonical_4x4, transform_4x4, matrix, or canonical_to_scan_raw_4x4."
            )

    try:
        mat = np.asarray(raw_mat, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError("Canonical transform must be a numeric 4x4 matrix.") from exc

    if mat.shape != (4, 4) or not np.all(np.isfinite(mat)):
        raise ValueError(f"Canonical transform must be a finite 4x4 matrix, got shape {mat.shape}.")

    if invert:
        det = float(np.linalg.det(mat))
        if not math.isfinite(det) or abs(det) < 1e-12:
            raise ValueError("canonical_to_scan_raw_4x4 is singular and cannot be inverted.")
        mat = np.linalg.inv(mat)
        if not np.all(np.isfinite(mat)):
            raise ValueError("Inverted canonical_to_scan_raw_4x4 produced non-finite entries.")

    return mat.tolist()

# Canonical diverse viewing directions (label, unit vector in world frame)
_CANONICAL_VIEWS: tuple[tuple[str, tuple[float, float, float]], ...] = (
    ("Front", (0.0, -0.9063, 0.4226)),
    ("Side-R", (0.9063, 0.0, 0.4226)),
    ("Rear-3/4", (-0.6409, 0.6409, 0.4226)),
    ("Top/High", (0.0, -0.2588, 0.9659)),
    ("Underside/Low", (0.7071, 0.7071, 0.0872)),
    ("Side-L", (-0.9063, 0.0, 0.4226)),
)


def _reject_symlink(path: Path, label: str) -> None:
    """Reject a symlink path before resolution."""
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path}")


def _reject_symlink_ancestors(path: Path, label: str) -> None:
    """Reject symlinked parent and non-root ancestor directories prior to mkdir/resolve."""
    for anc in path.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        # Allow macOS top-level OS symlinks (/var -> private/var, /tmp -> private/tmp)
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        _reject_symlink(anc, f"{label} ancestor")


def _validate_child_path(root_dir: Path, raw_rel: str, label: str) -> Path:
    """Validate a relative path under `root_dir`, rejecting traversal and symlinks along the chain."""
    rel_str = str(raw_rel).strip()
    if not rel_str or "\x00" in rel_str or "\\" in rel_str or rel_str.startswith("/"):
        raise ValueError(f"Unsafe relative path for {label}: {rel_str!r}")
    rel = Path(rel_str)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError(f"Path traversal refused for {label}: {rel_str!r}")
    cur = root_dir
    for part in rel.parts:
        cur = cur / part
        _reject_symlink(cur, f"{label} component '{part}'")
    resolved_root = root_dir.resolve()
    resolved_cur = cur.resolve()
    try:
        resolved_cur.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"Path escapes {root_dir} for {label}: {rel_str!r}") from exc
    return cur


def _atomic_write_bytes(target: Path, data: bytes, label: str) -> Path:
    """Atomically write bytes to `target` using a same-directory temp file and `os.replace`."""
    _reject_symlink(target, label)
    _reject_symlink_ancestors(target, label)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
        return target
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _atomic_save_png(img: Image.Image, target: Path) -> Path:
    """Atomically save a PIL image as PNG to `target`."""
    _reject_symlink(target, "out_png")
    _reject_symlink_ancestors(target, "out_png")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp.png",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
        img.save(tmp_path, format="PNG")
        os.replace(tmp_path, target)
        tmp_path = None
        return target
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _parse_k_matrix(raw_k: Any) -> np.ndarray | None:
    """Parse a 3x3 intrinsic camera matrix in float64."""
    if raw_k is None:
        return None
    try:
        arr = np.asarray(raw_k, dtype=np.float64)
        if arr.size != 9:
            return None
        K = arr.reshape(3, 3)
        if not np.all(np.isfinite(K)):
            return None
        if K[0, 0] <= 0.0 or K[1, 1] <= 0.0:
            return None
        return K
    except (TypeError, ValueError):
        return None


def _parse_dist_coeffs(raw_dist: Any) -> np.ndarray | None:
    """Parse optional OpenCV distortion coefficients in float64."""
    if raw_dist is None:
        return None
    try:
        arr = np.asarray(raw_dist, dtype=np.float64).reshape(-1)
        if arr.size == 0 or not np.all(np.isfinite(arr)):
            return None
        if arr.size not in (4, 5, 8, 12, 14):
            if arr.size < 4:
                padded = np.zeros(4, dtype=np.float64)
                padded[: arr.size] = arr
                arr = padded
            elif arr.size < 8:
                padded = np.zeros(8, dtype=np.float64)
                padded[: arr.size] = arr
                arr = padded
            else:
                arr = arr[:14]
        return arr
    except (TypeError, ValueError):
        return None


def _rescale_k_if_needed(K: np.ndarray, ref_dims: Any, img_w: int, img_h: int) -> np.ndarray:
    """Rescale intrinsics `K` if calibration reference dimensions differ from the loaded photo size."""
    if ref_dims is None:
        return K
    try:
        if isinstance(ref_dims, Mapping):
            rw = float(ref_dims.get("width", 0.0))
            rh = float(ref_dims.get("height", 0.0))
        else:
            vals = list(ref_dims)
            if len(vals) < 2:
                return K
            rw, rh = float(vals[0]), float(vals[1])
        if rw > 0.0 and rh > 0.0 and (abs(rw - img_w) > 0.5 or abs(rh - img_h) > 0.5):
            sx = float(img_w) / rw
            sy = float(img_h) / rh
            scaled = K.copy()
            scaled[0, 0] *= sx
            scaled[0, 1] *= sx
            scaled[0, 2] *= sx
            scaled[1, 1] *= sy
            scaled[1, 2] *= sy
            return scaled
    except (TypeError, ValueError):
        pass
    return K


def _project_so3(M: np.ndarray) -> np.ndarray:
    U, _, Vt = np.linalg.svd(np.asarray(M, dtype=np.float64).reshape(3, 3))
    R = U @ Vt
    if float(np.linalg.det(R)) < 0.0:
        U[:, -1] *= -1.0
        R = U @ Vt
    return R


def _extract_rt_from_mapping(d: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray] | None:
    """Resolve world-to-cam `(R, t)` (3x3, 3,) in float64 from a pose dictionary."""
    if d.get("pose_valid") is False:
        return None

    for key in ("T_world_to_cam", "T_mat_to_cam"):
        raw_t = d.get(key)
        if raw_t is not None:
            T = np.asarray(raw_t, dtype=np.float64)
            if T.shape == (4, 4) and np.all(np.isfinite(T)):
                return _project_so3(T[:3, :3]), T[:3, 3].copy()

    if d.get("T_cam_to_world") is not None:
        T_c2w = np.asarray(d["T_cam_to_world"], dtype=np.float64)
        if T_c2w.shape == (4, 4) and np.all(np.isfinite(T_c2w)):
            R_c2w = _project_so3(T_c2w[:3, :3])
            t_c2w = T_c2w[:3, 3]
            R = R_c2w.T
            t = -(R @ t_c2w)
            return R, t

    for r_key, t_key in (("R", "t"), ("R_world_to_cam", "t_world_to_cam_mm"), ("R_world_to_cam", "t_world_to_cam")):
        if d.get(r_key) is not None and d.get(t_key) is not None:
            R_raw = np.asarray(d[r_key], dtype=np.float64)
            t_raw = np.asarray(d[t_key], dtype=np.float64).reshape(-1)
            if R_raw.size == 9 and t_raw.size == 3 and np.all(np.isfinite(R_raw)) and np.all(np.isfinite(t_raw)):
                return _project_so3(R_raw.reshape(3, 3)), t_raw.copy()

    if d.get("rvec") is not None and (d.get("tvec_mm") is not None or d.get("tvec") is not None):
        rvec = np.asarray(d["rvec"], dtype=np.float64).reshape(3, 1)
        tvec = np.asarray(
            d["tvec_mm"] if d.get("tvec_mm") is not None else d["tvec"],
            dtype=np.float64,
        ).reshape(3)
        if np.all(np.isfinite(rvec)) and np.all(np.isfinite(tvec)):
            R_cv, _ = cv2.Rodrigues(rvec)
            return _project_so3(R_cv), tvec

    return None


def _extract_k_and_dist_from_mapping(d: Mapping[str, Any]) -> tuple[np.ndarray | None, np.ndarray | None, Any]:
    """Extract `(K, dist_coeffs, ref_dims)` from a calibration/pose/frame dictionary."""
    K: np.ndarray | None = None
    for k_key in ("K", "camera_matrix", "intrinsics", "calibration_intrinsics"):
        K = _parse_k_matrix(d.get(k_key))
        if K is not None:
            break
    if K is None and d.get("fx") is not None and d.get("fy") is not None:
        try:
            fx, fy = float(d["fx"]), float(d["fy"])
            cx = float(d.get("cx", 0.0))
            cy = float(d.get("cy", 0.0))
            if fx > 0.0 and fy > 0.0 and all(math.isfinite(v) for v in (fx, fy, cx, cy)):
                K = np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=np.float64)
        except (TypeError, ValueError):
            K = None

    dist: np.ndarray | None = None
    for d_key in ("dist_coeffs", "dist", "distortion_coeffs"):
        dist = _parse_dist_coeffs(d.get(d_key))
        if dist is not None:
            break

    ref_dims = d.get("calibration_ref_dims") or d.get("ref_dims")
    if ref_dims is None and d.get("image_width") and d.get("image_height"):
        ref_dims = (d["image_width"], d["image_height"])
    elif ref_dims is None and d.get("width") and d.get("height"):
        ref_dims = (d["width"], d["height"])
    return K, dist, ref_dims


def _camera_angles_deg(R: np.ndarray, t: np.ndarray, target_center: np.ndarray) -> tuple[float, float, np.ndarray]:
    """Return `(azimuth_deg, elevation_deg, unit_dir_from_target)` for world-to-cam `(R, t)`."""
    cam_center = -(R.T @ t)
    vec = cam_center - target_center
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm <= 1e-9:
        return 0.0, 0.0, np.array([0.0, -1.0, 0.0], dtype=np.float64)
    u = vec / norm
    az = float(math.degrees(math.atan2(u[1], u[0])) % 360.0)
    el = float(math.degrees(math.asin(max(-1.0, min(1.0, float(u[2]))))))
    return az, el, u


def _semantic_view_label(az_deg: float, el_deg: float) -> str:
    """Assign a human-readable canonical view label from azimuth & elevation angles."""
    if el_deg >= 52.0:
        return "Top/High"
    if el_deg <= 12.0:
        return "Underside/Low"
    # Standard turntable azimuth quadrants
    az = az_deg % 360.0
    if 247.5 <= az < 292.5:
        return "Front"
    if 292.5 <= az < 337.5:
        return "Front-3/4-R"
    if az >= 337.5 or az < 22.5:
        return "Side-R"
    if 22.5 <= az < 67.5:
        return "Rear-3/4-R"
    if 67.5 <= az < 112.5:
        return "Rear"
    if 112.5 <= az < 157.5:
        return "Rear-3/4-L"
    if 157.5 <= az < 202.5:
        return "Side-L"
    return "Front-3/4-L"


def _resolve_photo_entries_explicit(
    photo_entries: Sequence[Mapping[str, Any]],
    cad_center_world: np.ndarray,
    max_views: int,
) -> list[dict[str, Any]]:
    """Validate and resolve explicit `photo_entries` dicts."""
    resolved: list[dict[str, Any]] = []
    for idx, raw in enumerate(photo_entries):
        if not isinstance(raw, Mapping):
            raise ValueError(f"photo_entries[{idx}] must be a dict, got {type(raw).__name__}")
        raw_path = raw.get("photo_path") or raw.get("path") or raw.get("image_path")
        if not raw_path:
            raise ValueError(f"photo_entries[{idx}] is missing 'photo_path'.")
        p = Path(str(raw_path)).expanduser()
        _reject_symlink(p, f"photo_entries[{idx}].photo_path")
        _reject_symlink_ancestors(p, f"photo_entries[{idx}].photo_path")
        if not p.is_file():
            raise FileNotFoundError(f"Photo not found: {p}")
        if p.suffix.lower() in _HEIF_EXTS and not _ensure_heif_opener():
            raise ValueError(f"HEIF photo requires pillow_heif: {p}")

        rt = _extract_rt_from_mapping(raw)
        if rt is None and isinstance(raw.get("camera_pose"), Mapping):
            rt = _extract_rt_from_mapping(raw["camera_pose"])
        if rt is None:
            raise ValueError(f"photo_entries[{idx}] has no valid camera pose (T_world_to_cam or R/t).")
        R, t = rt

        K, dist, ref_dims = _extract_k_and_dist_from_mapping(raw)
        if K is None and isinstance(raw.get("camera_calibration"), Mapping):
            K, dist_c, ref_dims = _extract_k_and_dist_from_mapping(raw["camera_calibration"])
            dist = dist if dist is not None else dist_c
        if K is None and isinstance(raw.get("camera_pose"), Mapping):
            K, dist_p, ref_dims = _extract_k_and_dist_from_mapping(raw["camera_pose"])
            dist = dist if dist is not None else dist_p
        if K is None:
            raise ValueError(f"photo_entries[{idx}] has no valid 3x3 intrinsic matrix K.")

        mask_path: Path | None = None
        if raw.get("mask_path"):
            mp = Path(str(raw["mask_path"])).expanduser()
            _reject_symlink(mp, f"photo_entries[{idx}].mask_path")
            _reject_symlink_ancestors(mp, f"photo_entries[{idx}].mask_path")
            if mp.is_file():
                mask_path = mp

        az, el, u_dir = _camera_angles_deg(R, t, cad_center_world)
        label = str(raw.get("label") or "").strip() or f"{_semantic_view_label(az, el)} ({p.stem})"
        resolved.append(
            {
                "photo_path": p,
                "K": K,
                "ref_dims": ref_dims,
                "R": R,
                "t": t,
                "dist_coeffs": dist,
                "label": label,
                "pose_source": "photo_entries",
                "azimuth_deg": az,
                "elevation_deg": el,
                "view_dir": u_dir,
                "quality_score": float(raw.get("quality_score", 100.0) or 100.0),
                "mask_path": mask_path,
                "mask_array": raw.get("mask"),
                "auto_discovered_mask": False,
            }
        )
    return resolved[:max_views]


def _resolve_recon_input_fallback(recon_input_dir: Path, raw_name: str) -> Path | None:
    """Look up `<stem>.jpg/.jpeg/.png` inside `session_dir/recon_input` with strict child-path checks."""
    if not recon_input_dir.is_dir():
        return None
    stem = Path(raw_name).stem
    if not stem or stem in (".", ".."):
        return None
    for ext in _RECON_FALLBACK_EXTS:
        cand = _validate_child_path(recon_input_dir, f"{stem}{ext}", "recon_input fallback")
        if cand.is_file():
            return cand
    return None


def _resolve_photo_entries_from_session(
    session_dir: Path,
    cad_center_world: np.ndarray,
    max_views: int,
) -> list[dict[str, Any]]:
    """Resolve 4-6 diverse calibrated views from `session_dir/session.json`."""
    _reject_symlink(session_dir, "session_dir")
    if not session_dir.is_dir():
        raise FileNotFoundError(f"session_dir not found: {session_dir}")

    session_json_path = session_dir / "session.json"
    _reject_symlink(session_json_path, "session.json")
    if not session_json_path.is_file():
        raise FileNotFoundError(f"session.json not found in {session_dir}")
    if session_json_path.stat().st_size > _MAX_SESSION_JSON_BYTES:
        raise ValueError(f"session.json exceeds 16 MiB limit: {session_json_path}")

    frames_dir = session_dir / "frames"
    if frames_dir.exists():
        _reject_symlink(frames_dir, "session frames dir")
    recon_input_dir = session_dir / "recon_input"
    if recon_input_dir.exists():
        _reject_symlink(recon_input_dir, "session recon_input dir")
    masks_dir = session_dir / "masks"
    if masks_dir.exists():
        _reject_symlink(masks_dir, "session masks dir")

    session_data = json.loads(session_json_path.read_text(encoding="utf-8"))
    if not isinstance(session_data, Mapping):
        raise ValueError("session.json must contain a JSON object.")

    # Session-level fallback intrinsics & distortion
    sess_k: np.ndarray | None = None
    sess_dist: np.ndarray | None = None
    sess_ref_dims: Any = None
    sess_cal_sources: list[Mapping[str, Any]] = []
    for key in ("camera_calibration", "camera_intrinsics"):
        if isinstance(session_data.get(key), Mapping):
            sess_cal_sources.append(session_data[key])
    rig_cal = session_data.get("rig_calibration")
    if isinstance(rig_cal, Mapping) and isinstance(rig_cal.get("solved_intrinsics"), Mapping):
        sess_cal_sources.append(rig_cal["solved_intrinsics"])
    for src in sess_cal_sources:
        k_c, d_c, r_c = _extract_k_and_dist_from_mapping(src)
        if sess_k is None and k_c is not None:
            sess_k, sess_ref_dims = k_c, r_c
        if sess_dist is None and d_c is not None:
            sess_dist = d_c

    raw_frames = session_data.get("frames")
    if not isinstance(raw_frames, list):
        raise ValueError("session.json has no 'frames' list.")

    candidates: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for frame in raw_frames:
        if not isinstance(frame, Mapping):
            continue
        # Resolve image path safely inside session_dir (with HEIC/HEIF -> recon_input fallback)
        photo_path: Path | None = None
        if isinstance(frame.get("filename"), str) and frame["filename"].strip():
            fname = frame["filename"].strip()
            ext = Path(fname).suffix.lower()
            cand_frame: Path | None = None
            if frames_dir.is_dir():
                cand_frame = _validate_child_path(frames_dir, fname, "frame.filename")
            if ext in _HEIF_EXTS:
                # Validate relative safety even if frames_dir is absent
                if cand_frame is None:
                    _validate_child_path(session_dir, fname, "frame.filename")
                photo_path = _resolve_recon_input_fallback(recon_input_dir, fname)
                if photo_path is None and cand_frame is not None and cand_frame.is_file() and _ensure_heif_opener():
                    photo_path = cand_frame
            elif cand_frame is not None and cand_frame.is_file() and ext in _PHOTO_EXTS:
                photo_path = cand_frame
        if photo_path is None and isinstance(frame.get("image_path"), str) and frame["image_path"].strip():
            raw_img_rel = frame["image_path"].strip()
            cand = _validate_child_path(session_dir, raw_img_rel, "frame.image_path")
            ext = cand.suffix.lower()
            if ext in _HEIF_EXTS:
                photo_path = _resolve_recon_input_fallback(recon_input_dir, cand.name)
                if photo_path is None and cand.is_file() and _ensure_heif_opener():
                    photo_path = cand
            elif cand.is_file() and ext in _PHOTO_EXTS:
                photo_path = cand
        if photo_path is None:
            continue
        p_key = str(photo_path.resolve())
        if p_key in seen_paths:
            continue

        # Resolve camera pose (R, t)
        pose_sources: list[tuple[str, Mapping[str, Any]]] = []
        if isinstance(frame.get("camera_pose"), Mapping):
            pose_sources.append(("session.camera_pose", frame["camera_pose"]))
        pose_sources.append(("session.frame", frame))
        if isinstance(frame.get("aruco_pose"), Mapping):
            pose_sources.append(("session.aruco_pose", frame["aruco_pose"]))
        if isinstance(frame.get("pose"), Mapping):
            pose_sources.append(("session.pose", frame["pose"]))
        analysis = frame.get("analysis") if isinstance(frame.get("analysis"), Mapping) else {}
        if isinstance(analysis.get("pose"), Mapping):
            pose_sources.append(("session.analysis.pose", analysis["pose"]))

        rt: tuple[np.ndarray, np.ndarray] | None = None
        pose_source = "session_json"
        for src_name, p_dict in pose_sources:
            rt = _extract_rt_from_mapping(p_dict)
            if rt is not None:
                pose_source = src_name
                break
        if rt is None:
            continue
        R, t = rt

        # Resolve intrinsics K + optional dist_coeffs
        K: np.ndarray | None = None
        dist: np.ndarray | None = None
        ref_dims: Any = None
        k_sources: list[Mapping[str, Any]] = []
        for k_field in ("camera_calibration", "camera_pose", "camera_meta", "pose"):
            if isinstance(frame.get(k_field), Mapping):
                k_sources.append(frame[k_field])
        k_sources.append(frame)
        if isinstance(analysis.get("pose"), Mapping):
            k_sources.append(analysis["pose"])
        if isinstance(analysis, Mapping) and analysis:
            k_sources.append(analysis)

        for k_src in k_sources:
            k_c, d_c, r_c = _extract_k_and_dist_from_mapping(k_src)
            if K is None and k_c is not None:
                K, ref_dims = k_c, r_c
            if dist is None and d_c is not None:
                dist = d_c
        if K is None:
            K = sess_k
            ref_dims = sess_ref_dims
        if dist is None:
            dist = sess_dist
        if K is None:
            continue

        # Optional precomputed mask in session_dir/masks/<stem>.png (flagged as auto_discovered_mask)
        mask_path: Path | None = None
        auto_discovered_mask = False
        if masks_dir.is_dir():
            cand_mask = masks_dir / f"{photo_path.stem}.png"
            if cand_mask.exists() and not cand_mask.is_symlink() and cand_mask.is_file():
                mask_path = cand_mask
                auto_discovered_mask = True

        az, el, u_dir = _camera_angles_deg(R, t, cad_center_world)
        rejected = analysis.get("verdict") == "reject"
        q_score = float(analysis.get("quality_score") or frame.get("quality_score") or 50.0)
        seen_paths.add(p_key)
        candidates.append(
            {
                "photo_path": photo_path,
                "K": K,
                "ref_dims": ref_dims,
                "R": R,
                "t": t,
                "dist_coeffs": dist,
                "label": str(frame.get("label") or "").strip() or _semantic_view_label(az, el),
                "pose_source": pose_source,
                "azimuth_deg": az,
                "elevation_deg": el,
                "view_dir": u_dir,
                "rejected": rejected,
                "quality_score": q_score,
                "mask_path": mask_path,
                "mask_array": None,
                "auto_discovered_mask": auto_discovered_mask,
            }
        )

    if not candidates:
        raise ValueError(f"No calibrated frames with both intrinsics K and 6-DoF pose found in {session_json_path}")

    non_rejected = [c for c in candidates if not c.get("rejected")]
    pool = non_rejected if len(non_rejected) >= min(max_views, 2) else candidates
    return _select_diverse_views(pool, max_views=max_views)


def _select_diverse_views(candidates: list[dict[str, Any]], max_views: int) -> list[dict[str, Any]]:
    """Select up to `max_views` diverse calibrated views covering Front, Side, Rear-3/4, Top/High, Underside/Low."""
    if len(candidates) <= max_views:
        return candidates

    selected: list[dict[str, Any]] = []
    used_idx: set[int] = set()

    # Step 1: match canonical orthogonal / 3/4 / High / Low directions first
    for target_label, raw_dir in _CANONICAL_VIEWS:
        if len(selected) >= max_views:
            break
        t_vec = np.asarray(raw_dir, dtype=np.float64)
        t_vec /= float(np.linalg.norm(t_vec))
        best_i: int | None = None
        best_score = -1e9
        for i, cand in enumerate(candidates):
            if i in used_idx:
                continue
            align = float(np.dot(cand["view_dir"], t_vec))
            # Prefer angular alignment strongly, with slight tie-break for higher photo quality
            score = align + 0.001 * min(100.0, max(0.0, float(cand.get("quality_score", 50.0))))
            # Avoid selecting nearly identical views (< 20 deg apart)
            if selected:
                max_sim = max(float(np.dot(cand["view_dir"], s["view_dir"])) for s in selected)
                if max_sim > math.cos(math.radians(20.0)):
                    score -= 0.5
            if score > best_score:
                best_score = score
                best_i = i
        if best_i is not None:
            chosen = dict(candidates[best_i])
            if not chosen.get("label") or chosen["label"] == _semantic_view_label(
                chosen["azimuth_deg"], chosen["elevation_deg"]
            ):
                chosen["label"] = f"{target_label} ({chosen['photo_path'].stem})"
            selected.append(chosen)
            used_idx.add(best_i)

    # Step 2: farthest-point fill if more slots remain
    while len(selected) < max_views and len(used_idx) < len(candidates):
        best_i = None
        best_min_angle = -1.0
        for i, cand in enumerate(candidates):
            if i in used_idx:
                continue
            min_angle = min(
                math.acos(max(-1.0, min(1.0, float(np.dot(cand["view_dir"], s["view_dir"]))))) for s in selected
            )
            if min_angle > best_min_angle:
                best_min_angle = min_angle
                best_i = i
        if best_i is None:
            break
        selected.append(candidates[best_i])
        used_idx.add(best_i)

    return selected


def _extract_mesh_topology_edges(
    vertices: np.ndarray,
    faces: np.ndarray,
    crease_angle_deg: float,
) -> dict[str, Any]:
    """Precompute face normals, face centers, crease edges, boundary edges, and interior edge adjacency."""
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int64)
    n_faces = len(f)
    if n_faces == 0:
        raise ValueError("CAD mesh contains no triangles.")

    tri_v0 = v[f[:, 0]]
    tri_v1 = v[f[:, 1]]
    tri_v2 = v[f[:, 2]]
    raw_normals = np.cross(tri_v1 - tri_v0, tri_v2 - tri_v0)
    norms = np.linalg.norm(raw_normals, axis=1, keepdims=True)
    safe_norms = np.where(norms > 1e-15, norms, 1.0)
    face_normals = raw_normals / safe_norms
    face_centers = (tri_v0 + tri_v1 + tri_v2) / 3.0

    # Build undirected edge -> incident faces mapping
    half_edges = f[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    undirected = np.sort(half_edges, axis=1)
    face_ids = np.repeat(np.arange(n_faces, dtype=np.int64), 3)

    n_verts = int(len(v))
    edge_keys = undirected[:, 0] * n_verts + undirected[:, 1]
    order = np.argsort(edge_keys, kind="stable")
    sorted_keys = edge_keys[order]
    sorted_edges = undirected[order]
    sorted_faces = face_ids[order]

    # Identify group boundaries for identical undirected edges
    change = np.empty(len(sorted_keys) + 1, dtype=bool)
    change[0] = True
    change[-1] = True
    change[1:-1] = sorted_keys[1:] != sorted_keys[:-1]
    starts = np.flatnonzero(change[:-1])
    counts = np.diff(np.flatnonzero(change))

    boundary_mask = counts == 1
    nonmanifold_mask = counts > 2
    interior_mask = counts == 2

    boundary_idx = starts[boundary_mask | nonmanifold_mask]
    boundary_edges = sorted_edges[boundary_idx]

    interior_starts = starts[interior_mask]
    interior_edges = sorted_edges[interior_starts]
    interior_f0 = sorted_faces[interior_starts]
    interior_f1 = sorted_faces[interior_starts + 1]

    if len(interior_edges) > 0:
        dots = np.einsum("ij,ij->i", face_normals[interior_f0], face_normals[interior_f1])
        dots = np.clip(dots, -1.0, 1.0)
        angles_deg = np.degrees(np.arccos(dots))
        crease_edges = interior_edges[angles_deg > float(crease_angle_deg)]
    else:
        crease_edges = np.empty((0, 2), dtype=np.int64)

    return {
        "face_normals": face_normals,
        "face_centers": face_centers,
        "boundary_edges": boundary_edges,
        "interior_edges": interior_edges,
        "interior_f0": interior_f0,
        "interior_f1": interior_f1,
        "crease_edges": crease_edges,
    }


def _silhouette_edges_for_camera(
    topo: Mapping[str, Any],
    cam_center_world: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Return `(silhouette_edges, front_facing_face_mask)` for camera center in world frame."""
    face_normals: np.ndarray = topo["face_normals"]
    face_centers: np.ndarray = topo["face_centers"]
    view_vecs = cam_center_world[None, :] - face_centers
    view_dots = np.einsum("ij,ij->i", face_normals, view_vecs)
    front_facing = view_dots > 0.0

    interior_edges: np.ndarray = topo["interior_edges"]
    if len(interior_edges) == 0:
        return np.empty((0, 2), dtype=np.int64), front_facing

    d0 = view_dots[topo["interior_f0"]]
    d1 = view_dots[topo["interior_f1"]]
    sil_mask = ((d0 > 0.0) & (d1 <= 0.0)) | ((d0 <= 0.0) & (d1 > 0.0))
    return interior_edges[sil_mask], front_facing


def _clip_segment_near_plane(
    p0: np.ndarray,
    p1: np.ndarray,
    z_near: float = _NEAR_PLANE_MM,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Clip a 3D camera-space segment against `z >= z_near` in float64."""
    z0, z1 = float(p0[2]), float(p1[2])
    if z0 <= z_near and z1 <= z_near:
        return None
    if z0 > z_near and z1 > z_near:
        return p0, p1
    denom = z1 - z0
    if abs(denom) < 1e-15:
        return None
    alpha = (z_near - z0) / denom
    p_clip = p0 + alpha * (p1 - p0)
    p_clip[2] = z_near
    if z0 <= z_near:
        return p_clip, p1
    return p0, p_clip


def _clip_line_2d_liang_barsky(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> tuple[float, float, float, float] | None:
    """Exact float64 Liang-Barsky 2D viewport line clipping."""
    dx = x1 - x0
    dy = y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)):
        if abs(p) < 1e-15:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    return (x0 + t0 * dx, y0 + t0 * dy, x0 + t1 * dx, y0 + t1 * dy)


def _project_cam_points_2d(
    pts_cam: np.ndarray,
    K: np.ndarray,
    dist_coeffs: np.ndarray | None,
) -> np.ndarray:
    """Project `(N, 3)` camera-space float64 points (`z > 0`) to `(N, 2)` image pixels."""
    if len(pts_cam) == 0:
        return np.empty((0, 2), dtype=np.float64)
    has_dist = dist_coeffs is not None and bool(np.any(np.abs(dist_coeffs) > 1e-12))
    if not has_dist:
        z = pts_cam[:, 2:3]
        xn = pts_cam[:, 0:1] / z
        yn = pts_cam[:, 1:2] / z
        u = K[0, 0] * xn + K[0, 1] * yn + K[0, 2]
        v = K[1, 1] * yn + K[1, 2]
        return np.hstack([u, v])
    rvec = np.zeros((3, 1), dtype=np.float64)
    tvec = np.zeros((3, 1), dtype=np.float64)
    proj, _ = cv2.projectPoints(
        np.ascontiguousarray(pts_cam, dtype=np.float64).reshape(-1, 1, 3),
        rvec,
        tvec,
        np.ascontiguousarray(K, dtype=np.float64),
        np.ascontiguousarray(dist_coeffs, dtype=np.float64),
    )
    return proj.reshape(-1, 2).astype(np.float64)


def _project_and_clip_edges(
    verts_cam: np.ndarray,
    edges: np.ndarray,
    K: np.ndarray,
    dist_coeffs: np.ndarray | None,
    img_w: int,
    img_h: int,
) -> np.ndarray:
    """Clip 3D edges at `z_cam > 1.0`, project to 2D in float64, and clip to `[0, W-1] x [0, H-1]`."""
    if len(edges) == 0:
        return np.empty((0, 4), dtype=np.float64)

    p0 = verts_cam[edges[:, 0]]
    p1 = verts_cam[edges[:, 1]]
    z0 = p0[:, 2]
    z1 = p1[:, 2]

    both_in = (z0 > _NEAR_PLANE_MM) & (z1 > _NEAR_PLANE_MM)
    straddle = (z0 > _NEAR_PLANE_MM) ^ (z1 > _NEAR_PLANE_MM)

    seg_a_list: list[np.ndarray] = []
    seg_b_list: list[np.ndarray] = []
    if np.any(both_in):
        seg_a_list.append(p0[both_in])
        seg_b_list.append(p1[both_in])
    if np.any(straddle):
        a_s = p0[straddle].copy()
        b_s = p1[straddle].copy()
        za = a_s[:, 2]
        zb = b_s[:, 2]
        alpha = (_NEAR_PLANE_MM - za) / np.where(np.abs(zb - za) > 1e-15, zb - za, 1.0)
        p_clip = a_s + alpha[:, None] * (b_s - a_s)
        p_clip[:, 2] = _NEAR_PLANE_MM
        a_behind = za <= _NEAR_PLANE_MM
        a_s[a_behind] = p_clip[a_behind]
        b_s[~a_behind] = p_clip[~a_behind]
        seg_a_list.append(a_s)
        seg_b_list.append(b_s)

    if not seg_a_list:
        return np.empty((0, 4), dtype=np.float64)

    seg_a = np.vstack(seg_a_list)
    seg_b = np.vstack(seg_b_list)

    # Subdivide once when non-zero lens distortion is active so curved edges stay smooth
    has_dist = dist_coeffs is not None and bool(np.any(np.abs(dist_coeffs) > 1e-12))
    if has_dist:
        mid = 0.5 * (seg_a + seg_b)
        seg_a_sub = np.vstack([seg_a, mid])
        seg_b_sub = np.vstack([mid, seg_b])
        seg_a, seg_b = seg_a_sub, seg_b_sub

    uv_a = _project_cam_points_2d(seg_a, K, dist_coeffs)
    uv_b = _project_cam_points_2d(seg_b, K, dist_coeffs)

    xmax = float(img_w - 1)
    ymax = float(img_h - 1)
    clipped: list[tuple[float, float, float, float]] = []
    for (x0, y0), (x1, y1) in zip(uv_a, uv_b, strict=True):
        if not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(x1) and math.isfinite(y1)):
            continue
        if (x0 < 0.0 and x1 < 0.0) or (x0 > xmax and x1 > xmax) or (y0 < 0.0 and y1 < 0.0) or (y0 > ymax and y1 > ymax):
            continue
        seg = _clip_line_2d_liang_barsky(float(x0), float(y0), float(x1), float(y1), 0.0, 0.0, xmax, ymax)
        if seg is not None:
            clipped.append(seg)
    if not clipped:
        return np.empty((0, 4), dtype=np.float64)
    return np.asarray(clipped, dtype=np.float64)


def _clip_triangle_near_plane(tri_cam: np.ndarray, z_near: float = _NEAR_PLANE_MM) -> list[np.ndarray]:
    """Sutherland-Hodgman clip one 3D triangle against `z >= z_near`, returning 0, 1, or 2 triangles."""
    pts = [tri_cam[0], tri_cam[1], tri_cam[2]]
    out: list[np.ndarray] = []
    for i in range(3):
        a = pts[i]
        b = pts[(i + 1) % 3]
        a_in = float(a[2]) >= z_near
        b_in = float(b[2]) >= z_near
        if a_in and b_in:
            out.append(b)
        elif a_in and not b_in:
            t = (z_near - float(a[2])) / (float(b[2]) - float(a[2]))
            c = a + t * (b - a)
            c[2] = z_near
            out.append(c)
        elif not a_in and b_in:
            t = (z_near - float(a[2])) / (float(b[2]) - float(a[2]))
            c = a + t * (b - a)
            c[2] = z_near
            out.append(c)
            out.append(b)
    if len(out) < 3:
        return []
    if len(out) == 3:
        return [np.stack(out, axis=0)]
    return [np.stack([out[0], out[1], out[2]], axis=0), np.stack([out[0], out[2], out[3]], axis=0)]


def _rasterize_cad_silhouette_mask(
    verts_cam: np.ndarray,
    faces: np.ndarray,
    front_facing: np.ndarray,
    is_watertight: bool,
    K: np.ndarray,
    dist_coeffs: np.ndarray | None,
    img_w: int,
    img_h: int,
    work_w: int,
    work_h: int,
) -> np.ndarray:
    """Rasterize filled 2D CAD silhouette onto `(work_h, work_w)` boolean mask without even-odd holes."""
    mask = np.zeros((work_h, work_w), dtype=np.uint8)
    scale_x = float(work_w) / float(img_w)
    scale_y = float(work_h) / float(img_h)

    use_faces = faces[front_facing] if (is_watertight and np.any(front_facing)) else faces
    if len(use_faces) == 0:
        return mask.astype(bool)

    z_all = verts_cam[:, 2]
    f_z = z_all[use_faces]
    all_in = np.all(f_z > _NEAR_PLANE_MM, axis=1)
    straddle = np.any(f_z > _NEAR_PLANE_MM, axis=1) & ~all_in

    # Fast path: project all vertices with z > z_near once
    valid_v = z_all > _NEAR_PLANE_MM
    uv_all = np.zeros((len(verts_cam), 2), dtype=np.float64)
    if np.any(valid_v):
        uv_valid = _project_cam_points_2d(verts_cam[valid_v], K, dist_coeffs)
        uv_valid[:, 0] *= scale_x
        uv_valid[:, 1] *= scale_y
        uv_all[valid_v] = uv_valid

    if np.any(all_in):
        tris_2d = uv_all[use_faces[all_in]]  # (K, 3, 2)
        finite_ok = np.all(np.isfinite(tris_2d), axis=(1, 2))
        tris_2d = tris_2d[finite_ok]
        if len(tris_2d) > 0:
            # Coarse viewport cull
            in_x = (np.max(tris_2d[:, :, 0], axis=1) >= 0.0) & (np.min(tris_2d[:, :, 0], axis=1) < float(work_w))
            in_y = (np.max(tris_2d[:, :, 1], axis=1) >= 0.0) & (np.min(tris_2d[:, :, 1], axis=1) < float(work_h))
            tris_2d = tris_2d[in_x & in_y]
            tris_int = np.rint(tris_2d).astype(np.int32)
            for tri in tris_int:
                cv2.fillConvexPoly(mask, tri, 255)

    # Near-plane straddling triangles
    if np.any(straddle):
        clipped_tris: list[np.ndarray] = []
        for tri_idx in use_faces[straddle]:
            clipped_tris.extend(_clip_triangle_near_plane(verts_cam[tri_idx], _NEAR_PLANE_MM))
        if clipped_tris:
            stacked = np.vstack(clipped_tris)
            uv_clip = _project_cam_points_2d(stacked, K, dist_coeffs)
            uv_clip[:, 0] *= scale_x
            uv_clip[:, 1] *= scale_y
            uv_clip = uv_clip.reshape(-1, 3, 2)
            for tri in np.rint(uv_clip).astype(np.int32):
                cv2.fillConvexPoly(mask, tri, 255)

    return mask > 0


def _select_roi_components(fg_roi: np.ndarray, cad_roi: np.ndarray) -> np.ndarray | None:
    """Clean and retain foreground connected components overlapping the dilated CAD zone (or largest)."""
    roi_h, roi_w = fg_roi.shape[:2]
    cleaned = ndimage.binary_opening(fg_roi, iterations=1)
    cleaned = ndimage.binary_closing(cleaned, iterations=2)
    cleaned = ndimage.binary_fill_holes(cleaned)

    labeled, n_comp = ndimage.label(cleaned)
    if n_comp == 0:
        return None
    counts = np.bincount(labeled.ravel())
    counts[0] = 0
    overlap_zone = ndimage.binary_dilation(cad_roi, iterations=max(6, min(roi_h, roi_w) // 12))
    overlap_ids = np.unique(labeled[overlap_zone])
    valid_overlap_ids = overlap_ids[(overlap_ids > 0) & (counts[overlap_ids] >= 25)]
    if valid_overlap_ids.size > 0:
        keep = np.isin(labeled, valid_overlap_ids)
    else:
        largest_id = int(np.argmax(counts))
        if largest_id > 0 and int(counts[largest_id]) >= 25:
            keep = labeled == largest_id
        else:
            return None
    if int(np.count_nonzero(keep)) < 25:
        return None
    return keep


def _run_independent_grabcut(
    roi_rgb: np.ndarray,
    score_map: np.ndarray,
    cad_roi: np.ndarray,
    *,
    bg_p90: float,
    bg_p98: float,
    thresh: float,
) -> np.ndarray | None:
    """Run GrabCut seeded strictly from border background stats + chroma/edge separation (never `cad_mask` sure-FG)."""
    roi_h, roi_w = roi_rgb.shape[:2]
    if roi_h < 16 or roi_w < 16:
        return None

    # Downscale large ROIs to keep GrabCut fast and deterministic, then resize binary mask back.
    max_side = max(roi_h, roi_w)
    if max_side > _GRABCUT_MAX_DIM:
        scale = float(_GRABCUT_MAX_DIM) / float(max_side)
        gw = max(16, int(round(roi_w * scale)))
        gh = max(16, int(round(roi_h * scale)))
        gc_rgb = cv2.resize(roi_rgb, (gw, gh), interpolation=cv2.INTER_AREA)
        gc_score = cv2.resize(score_map, (gw, gh), interpolation=cv2.INTER_AREA)
    else:
        gw, gh = roi_w, roi_h
        gc_rgb = roi_rgb
        gc_score = score_map

    # Seed strictly from background border statistics + chroma/edge separation:
    # - outer ROI border & pixels clearly matching bg_med -> GC_BGD (sure background)
    # - high chroma/luma-diff pixels inside ROI -> GC_PR_FGD (probable foreground)
    # - everything else -> GC_PR_BGD (probable background)
    # Never mark cad_mask as GC_FGD so a misaligned CAD still scores low IoU!
    gc_mask = np.full((gh, gw), cv2.GC_PR_BGD, dtype=np.uint8)

    border_px = max(2, min(8, min(gh, gw) // 20))
    outer_border = np.zeros((gh, gw), dtype=bool)
    outer_border[:border_px, :] = True
    outer_border[-border_px:, :] = True
    outer_border[:, :border_px] = True
    outer_border[:, -border_px:] = True

    sure_bg_score = max(bg_p90 + 1.5, 4.0)
    sure_bg = (gc_score <= sure_bg_score) | (outer_border & (gc_score <= max(bg_p98 + 4.0, thresh)))

    # Edge magnitude cue to help preserve interior high-contrast object boundaries without leaking BG
    gray = cv2.cvtColor(gc_rgb, cv2.COLOR_RGB2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad_mag = cv2.magnitude(gx, gy)
    grad_hi = float(np.percentile(grad_mag, 90))
    edge_support = (grad_mag > max(20.0, grad_hi)) & (gc_score > max(bg_p98 + 1.0, 0.75 * thresh))

    prob_fg = ((gc_score > thresh) | edge_support) & ~outer_border

    gc_mask[prob_fg] = cv2.GC_PR_FGD
    gc_mask[sure_bg] = cv2.GC_BGD

    bg_count = int(np.count_nonzero((gc_mask == cv2.GC_BGD) | (gc_mask == cv2.GC_PR_BGD)))
    fg_count = int(np.count_nonzero(gc_mask == cv2.GC_PR_FGD))
    if bg_count < 25 or fg_count < 25:
        return None

    gc_bgr = np.ascontiguousarray(cv2.cvtColor(gc_rgb, cv2.COLOR_RGB2BGR))
    bgd_model = np.zeros((1, 65), dtype=np.float64)
    fgd_model = np.zeros((1, 65), dtype=np.float64)
    try:
        cv2.grabCut(gc_bgr, gc_mask, None, bgd_model, fgd_model, 3, cv2.GC_INIT_WITH_MASK)
    except Exception:
        return None

    fg_small = (gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)
    fg_area_small = int(np.count_nonzero(fg_small))
    if fg_area_small < 20 or fg_area_small > int(0.92 * gh * gw):
        return None

    if (gw, gh) != (roi_w, roi_h):
        fg_u8 = cv2.resize(fg_small.astype(np.uint8) * 255, (roi_w, roi_h), interpolation=cv2.INTER_NEAREST)
        fg_roi = fg_u8 > 127
    else:
        fg_roi = fg_small

    keep = _select_roi_components(fg_roi, cad_roi)
    if keep is None:
        return None
    area = int(np.count_nonzero(keep))
    if area < 25 or area > int(0.92 * roi_h * roi_w):
        return None
    return keep


def _segment_photo_foreground_mask(
    rgb_work: np.ndarray,
    cad_mask: np.ndarray,
    provided_mask_path: Path | None,
    provided_mask_array: Any,
    *,
    auto_discovered_mask: bool = False,
) -> tuple[np.ndarray | None, str, str | None]:
    """Resolve photo foreground silhouette mask (provided mask, GrabCut chroma, or border chroma fallback)."""
    h, w = cad_mask.shape
    mask_rejected_reason: str | None = None

    # 1. Explicit mask array or file path
    if provided_mask_array is not None:
        arr = np.asarray(provided_mask_array)
        if arr.ndim == 3:
            arr = arr[:, :, 0]
        if arr.ndim == 2 and arr.size > 0:
            if arr.shape != (h, w):
                arr = cv2.resize(arr.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST)
            return ((arr > 0) if arr.dtype == bool or arr.max() <= 1 else (arr > 127)), "provided", None

    if provided_mask_path is not None:
        _reject_symlink(provided_mask_path, "mask_path")
        with Image.open(provided_mask_path) as m_img:
            m_arr = np.asarray(m_img.convert("L"), dtype=np.uint8)
        if m_arr.shape != (h, w):
            m_arr = cv2.resize(m_arr, (w, h), interpolation=cv2.INTER_NEAREST)
        m_bin = m_arr > 127

        if auto_discovered_mask:
            mask_area = int(np.count_nonzero(m_bin))
            mask_frac = float(mask_area) / float(max(1, h * w))
            borders_touched = (
                int(bool(np.any(m_bin[0, :])))
                + int(bool(np.any(m_bin[-1, :])))
                + int(bool(np.any(m_bin[:, 0])))
                + int(bool(np.any(m_bin[:, -1])))
            )
            cad_area = int(np.count_nonzero(cad_mask))
            inter = int(np.count_nonzero(m_bin & cad_mask))
            union = int(np.count_nonzero(m_bin | cad_mask))
            iou_with_cad = float(inter / union) if union > 0 else 0.0
            is_platter_mask = (mask_frac > 0.65) or (
                borders_touched >= 3 and mask_area > 2.2 * float(cad_area) and iou_with_cad < 0.45
            )
            if is_platter_mask:
                mask_rejected_reason = "platter_mask_ignored"
            else:
                return m_bin, "provided", None
        else:
            return m_bin, "provided", None

    # 2. Clean background-border chroma/luma segmentation bounded inside projected CAD bbox margin
    ys, xs = np.nonzero(cad_mask)
    if len(xs) < 25:
        return None, "unavailable", mask_rejected_reason

    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    bw = max(1, x1 - x0 + 1)
    bh = max(1, y1 - y0 + 1)
    pad_x = max(48, int(round(0.60 * bw)))
    pad_y = max(48, int(round(0.60 * bh)))
    rx0 = max(0, x0 - pad_x)
    ry0 = max(0, y0 - pad_y)
    rx1 = min(w, x1 + pad_x + 1)
    ry1 = min(h, y1 + pad_y + 1)

    roi_rgb = rgb_work[ry0:ry1, rx0:rx1]
    roi_h, roi_w = roi_rgb.shape[:2]
    if roi_h < 12 or roi_w < 12:
        return None, "unavailable", mask_rejected_reason

    full_lab = cv2.cvtColor(rgb_work, cv2.COLOR_RGB2LAB).astype(np.float32)
    roi_lab = full_lab[ry0:ry1, rx0:rx1]

    # Sample background from the outer image border (excluding dilated CAD region) so an
    # undersized or shifted CAD bbox never puts the background sample ring onto the real part.
    img_border = np.zeros((h, w), dtype=bool)
    b_strip = max(4, min(14, min(h, w) // 16))
    img_border[:b_strip, :] = True
    img_border[-b_strip:, :] = True
    img_border[:, :b_strip] = True
    img_border[:, -b_strip:] = True

    cad_dil_full = ndimage.binary_dilation(cad_mask, iterations=max(4, b_strip))
    bg_samples_full = img_border & ~cad_dil_full
    if int(np.count_nonzero(bg_samples_full)) < 40:
        bg_samples_full = img_border

    bg_pixels = full_lab[bg_samples_full]
    bg_med = np.median(bg_pixels, axis=0)
    bg_mad = np.median(np.abs(bg_pixels - bg_med), axis=0)
    bg_scale = np.maximum(bg_mad * 1.4826, np.array([5.0, 3.0, 3.0], dtype=np.float32))

    # Combined normalized Lab distance + raw Euclidean Lab distance
    bg_diff_border = bg_pixels - bg_med[None, :]
    bg_scores = 0.5 * np.linalg.norm(bg_diff_border, axis=1) + 2.5 * np.linalg.norm(
        bg_diff_border / bg_scale[None, :], axis=1
    )

    diff = roi_lab - bg_med[None, None, :]
    d_euc = np.linalg.norm(diff, axis=2)
    d_norm = np.linalg.norm(diff / bg_scale[None, None, :], axis=2)
    score_map = 0.5 * d_euc + 2.5 * d_norm

    cad_roi = cad_mask[ry0:ry1, rx0:rx1]
    fg_probe = score_map[cad_roi]
    bg_p90 = float(np.percentile(bg_scores, 90))
    bg_p98 = float(np.percentile(bg_scores, 98))
    fg_p50 = float(np.percentile(fg_probe, 50)) if fg_probe.size > 0 else 0.0
    fg_p75 = float(np.percentile(fg_probe, 75)) if fg_probe.size > 0 else 0.0
    roi_p92 = float(np.percentile(score_map, 92))
    fg_signal = max(fg_p75, roi_p92)

    # If the photo has no clean foreground separation from its border, report unavailable
    if fg_signal < max(bg_p90 + 6.0, 12.0):
        return None, "unavailable", mask_rejected_reason

    thresh = max(bg_p98 + 2.0, 0.5 * (bg_p90 + max(fg_p50, fg_signal)))
    thresh = min(thresh, max(bg_p90 + 18.0, 0.65 * fg_signal))

    # 2a. Independent OpenCV GrabCut seeded strictly from border stats + chroma/edge separation
    gc_keep = _run_independent_grabcut(
        roi_rgb,
        score_map,
        cad_roi,
        bg_p90=bg_p90,
        bg_p98=bg_p98,
        thresh=thresh,
    )
    if gc_keep is not None:
        full_mask = np.zeros((h, w), dtype=bool)
        full_mask[ry0:ry1, rx0:rx1] = gc_keep
        return full_mask, "grabcut_chroma", mask_rejected_reason

    # 2b. Graceful fallback to border chroma threshold segmentation
    keep = _select_roi_components(score_map > thresh, cad_roi)
    if keep is None:
        return None, "unavailable", mask_rejected_reason

    full_mask = np.zeros((h, w), dtype=bool)
    full_mask[ry0:ry1, rx0:rx1] = keep
    return full_mask, "auto_border_chroma", mask_rejected_reason


def _score_silhouette_pair(
    cad_mask: np.ndarray,
    photo_mask: np.ndarray | None,
    px_scale: float,
) -> tuple[float | None, float | None, float | None, np.ndarray | None]:
    """Compute `(silhouette_iou, contour_median_px, contour_p90_px, all_contour_distances_px)`."""
    if photo_mask is None:
        return None, None, None, None
    cad_n = int(np.count_nonzero(cad_mask))
    photo_n = int(np.count_nonzero(photo_mask))
    if cad_n == 0 or photo_n == 0:
        return 0.0 if (cad_n > 0 or photo_n > 0) else None, None, None, None

    inter = int(np.count_nonzero(cad_mask & photo_mask))
    union = int(np.count_nonzero(cad_mask | photo_mask))
    iou = float(inter / union) if union > 0 else 0.0

    cad_boundary = cad_mask ^ ndimage.binary_erosion(cad_mask)
    photo_boundary = photo_mask ^ ndimage.binary_erosion(photo_mask)
    if not np.any(cad_boundary):
        cad_boundary = cad_mask
    if not np.any(photo_boundary):
        photo_boundary = photo_mask

    dt_to_photo = ndimage.distance_transform_edt(~photo_boundary)
    dt_to_cad = ndimage.distance_transform_edt(~cad_boundary)
    d_c2p = dt_to_photo[cad_boundary]
    d_p2c = dt_to_cad[photo_boundary]
    all_d = np.concatenate([d_c2p, d_p2c]).astype(np.float64) * float(px_scale)
    if all_d.size == 0:
        return iou, 0.0, 0.0, np.zeros(1, dtype=np.float64)

    return iou, float(np.median(all_d)), float(np.percentile(all_d, 90)), all_d


def _render_panel_overlay(
    photo_rgb: np.ndarray,
    crease_segs: np.ndarray,
    boundary_segs: np.ndarray,
    silhouette_segs: np.ndarray,
    tile_w: int,
    tile_h: int,
) -> Image.Image:
    """Letterbox photo into `(tile_w, tile_h)` and draw crisp anti-aliased CAD edges on top."""
    img_h, img_w = photo_rgb.shape[:2]
    scale = min(float(tile_w) / float(img_w), float(tile_h) / float(img_h))
    nw = max(1, int(round(img_w * scale)))
    nh = max(1, int(round(img_h * scale)))
    ox = (tile_w - nw) // 2
    oy = (tile_h - nh) // 2

    canvas = np.full((tile_h, tile_w, 3), 24, dtype=np.uint8)
    resized = cv2.resize(photo_rgb, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC)
    canvas[oy : oy + nh, ox : ox + nw] = resized

    def _draw_segments(
        target_rgb: np.ndarray,
        segs: np.ndarray,
        color_rgb: tuple[int, int, int],
        thickness: int,
        alpha: float,
        halo: bool = False,
    ) -> np.ndarray:
        if len(segs) == 0:
            return target_rgb
        overlay = target_rgb.copy()
        scaled = np.empty_like(segs, dtype=np.float64)
        scaled[:, 0] = segs[:, 0] * scale + ox
        scaled[:, 1] = segs[:, 1] * scale + oy
        scaled[:, 2] = segs[:, 2] * scale + ox
        scaled[:, 3] = segs[:, 3] * scale + oy
        pts = np.rint(scaled).astype(np.int32)
        if halo:
            for x0, y0, x1, y1 in pts:
                cv2.line(overlay, (int(x0), int(y0)), (int(x1), int(y1)), (12, 14, 18), thickness + 2, cv2.LINE_AA)
        for x0, y0, x1, y1 in pts:
            cv2.line(overlay, (int(x0), int(y0)), (int(x1), int(y1)), color_rgb, thickness, cv2.LINE_AA)
        if alpha >= 0.999:
            return overlay
        return cv2.addWeighted(overlay, alpha, target_rgb, 1.0 - alpha, 0.0)

    # Layer order: cyan sharp creases -> yellow boundary -> dark-haloed lime/orange silhouette
    canvas = _draw_segments(canvas, crease_segs, (0, 235, 255), thickness=2, alpha=0.82, halo=False)
    canvas = _draw_segments(canvas, boundary_segs, (255, 220, 0), thickness=2, alpha=0.90, halo=False)
    canvas = _draw_segments(canvas, silhouette_segs, (58, 255, 68), thickness=3, alpha=0.95, halo=True)
    return Image.fromarray(canvas, mode="RGB")


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in (
        "/System/Library/Fonts/SFNSMono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _verdict_from_metrics(
    mean_iou: float | None,
    median_px: float | None,
) -> str:
    if mean_iou is None or median_px is None:
        return "warn"
    if mean_iou >= 0.85 and median_px <= 10.0:
        return "pass"
    if mean_iou >= 0.72:
        return "warn"
    return "fail"


def reproject_cad_on_photos(
    cad_mesh_path: str | Path,
    out_png: str | Path,
    *,
    session_dir: str | Path | None = None,
    photo_entries: Sequence[dict[str, Any]] | None = None,
    canonical_transform_4x4: Sequence[Sequence[float]] | None = None,
    max_views: int = 6,
    crease_angle_deg: float = 28.0,
    out_json: str | Path | None = None,
) -> dict[str, Any]:
    """Project sharp CAD creases and silhouettes onto calibrated photos and score 2D silhouette fit.

    Parameters
    ----------
    cad_mesh_path:
        Path to CAD mesh (`.stl`, `.3mf`, `.obj`, `.ply`) in canonical build frame (or raw world frame).
    out_png:
        Destination path for the high-resolution composite overlay PNG (`>= 960x720` per panel).
    session_dir:
        Optional OrbitScan session directory containing `session.json` and `frames/`.
    photo_entries:
        Optional explicit sequence of calibrated view dicts (`photo_path`, `K`, `T_world_to_cam` or `R`/`t`,
        optional `dist_coeffs`, `label`, `mask_path`/`mask`). Takes priority over `session_dir`.
    canonical_transform_4x4:
        Optional 4x4 transform from raw scan/mat frame into canonical CAD build frame. When provided,
        CAD vertices are mapped back to raw scan/mat frame via `inv(canonical_transform_4x4)` before projection.
    max_views:
        Maximum number of views to render and score (default 6).
    crease_angle_deg:
        Dihedral angle threshold in degrees for sharp crease edge extraction (default 28.0).
    out_json:
        Optional path to atomically write the structured JSON report.
    """
    if int(max_views) < 1 or int(max_views) > _MAX_VIEWS_LIMIT:
        raise ValueError(f"max_views must be between 1 and {_MAX_VIEWS_LIMIT}, got {max_views}")

    cad_path = Path(cad_mesh_path).expanduser()
    out_png_path = Path(out_png).expanduser()
    out_json_path = Path(out_json).expanduser() if out_json is not None else None
    sess_path = Path(session_dir).expanduser() if session_dir is not None else None

    # Pre-resolve symlink checks on all caller-supplied paths and non-root ancestors before mkdir/open
    _reject_symlink(cad_path, "cad_mesh_path")
    _reject_symlink_ancestors(cad_path, "cad_mesh_path")
    _reject_symlink(out_png_path, "out_png")
    _reject_symlink_ancestors(out_png_path, "out_png")
    if out_json_path is not None:
        _reject_symlink(out_json_path, "out_json")
        _reject_symlink_ancestors(out_json_path, "out_json")
    if sess_path is not None:
        _reject_symlink(sess_path, "session_dir")
        _reject_symlink_ancestors(sess_path, "session_dir")

    if not cad_path.is_file():
        raise FileNotFoundError(f"CAD mesh not found: {cad_path}")

    mesh = load_trimesh(cad_path, process=False, merge_vertices=True)
    verts_world = np.asarray(mesh.vertices, dtype=np.float64).copy()
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(verts_world) == 0 or len(faces) == 0:
        raise ValueError(f"CAD mesh contains no geometry: {cad_path}")

    if canonical_transform_4x4 is not None:
        resolved_tf = resolve_canonical_transform_matrix(canonical_transform_4x4)
        T_canon = np.asarray(resolved_tf, dtype=np.float64)
        det = float(np.linalg.det(T_canon))
        if abs(det) < 1e-12:
            raise ValueError("canonical_transform_4x4 is singular and cannot be inverted.")
        T_inv = np.linalg.inv(T_canon)
        verts_world = (verts_world @ T_inv[:3, :3].T) + T_inv[:3, 3]

    cad_center_world = np.mean(verts_world, axis=0)
    is_watertight = bool(mesh.is_watertight)
    topo = _extract_mesh_topology_edges(verts_world, faces, crease_angle_deg=float(crease_angle_deg))

    # Resolve views: priority (a) explicit photo_entries, (b) session_dir/session.json
    if photo_entries is not None and len(photo_entries) > 0:
        views_cfg = _resolve_photo_entries_explicit(photo_entries, cad_center_world, max_views=int(max_views))
    elif sess_path is not None:
        views_cfg = _resolve_photo_entries_from_session(sess_path, cad_center_world, max_views=int(max_views))
    else:
        raise ValueError("Provide either photo_entries or session_dir with calibrated views.")

    if not views_cfg:
        raise ValueError("No calibrated photo views could be resolved.")

    panel_images: list[tuple[Image.Image, dict[str, Any]]] = []
    view_reports: list[dict[str, Any]] = []
    ious: list[float] = []
    pooled_contour_px: list[np.ndarray] = []

    for idx, cfg in enumerate(views_cfg):
        photo_p: Path = cfg["photo_path"]
        _reject_symlink(photo_p, f"view[{idx}].photo_path")
        with Image.open(photo_p) as im:
            photo_rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
        img_h, img_w = photo_rgb.shape[:2]
        if img_w <= 0 or img_h <= 0:
            raise ValueError(f"Invalid image dimensions for {photo_p}")

        K = _rescale_k_if_needed(cfg["K"], cfg.get("ref_dims"), img_w, img_h)
        R: np.ndarray = cfg["R"]
        t: np.ndarray = cfg["t"]
        dist: np.ndarray | None = cfg.get("dist_coeffs")

        verts_cam = (verts_world @ R.T) + t[None, :]
        cam_center_world = -(R.T @ t)

        sil_edges, front_facing = _silhouette_edges_for_camera(topo, cam_center_world)
        crease_segs = _project_and_clip_edges(verts_cam, topo["crease_edges"], K, dist, img_w, img_h)
        boundary_segs = _project_and_clip_edges(verts_cam, topo["boundary_edges"], K, dist, img_w, img_h)
        sil_segs = _project_and_clip_edges(verts_cam, sil_edges, K, dist, img_w, img_h)

        # Working resolution for silhouette rasterization & distance transform (true photo px preserved)
        max_dim = max(img_w, img_h)
        if max_dim > _SCORE_MAX_DIM:
            s_work = float(_SCORE_MAX_DIM) / float(max_dim)
            work_w = max(64, int(round(img_w * s_work)))
            work_h = max(64, int(round(img_h * s_work)))
            rgb_work = cv2.resize(photo_rgb, (work_w, work_h), interpolation=cv2.INTER_AREA)
            px_scale = float(img_w) / float(work_w)
        else:
            work_w, work_h = img_w, img_h
            rgb_work = photo_rgb
            px_scale = 1.0

        cad_mask = _rasterize_cad_silhouette_mask(
            verts_cam=verts_cam,
            faces=faces,
            front_facing=front_facing,
            is_watertight=is_watertight,
            K=K,
            dist_coeffs=dist,
            img_w=img_w,
            img_h=img_h,
            work_w=work_w,
            work_h=work_h,
        )
        photo_mask, mask_source, mask_rejected_reason = _segment_photo_foreground_mask(
            rgb_work=rgb_work,
            cad_mask=cad_mask,
            provided_mask_path=cfg.get("mask_path"),
            provided_mask_array=cfg.get("mask_array"),
            auto_discovered_mask=bool(cfg.get("auto_discovered_mask", False)),
        )
        iou, med_px, p90_px, dist_vec = _score_silhouette_pair(cad_mask, photo_mask, px_scale=px_scale)
        if iou is not None:
            ious.append(iou)
        if dist_vec is not None and dist_vec.size > 0:
            pooled_contour_px.append(dist_vec)

        view_verdict = _verdict_from_metrics(iou, med_px)
        view_meta = {
            "index": idx + 1,
            "label": str(cfg["label"]),
            "photo_path": str(photo_p),
            "image_size": [int(img_w), int(img_h)],
            "pose_source": str(cfg["pose_source"]),
            "azimuth_deg": round(float(cfg["azimuth_deg"]), 2),
            "elevation_deg": round(float(cfg["elevation_deg"]), 2),
            "crease_segments": int(len(crease_segs)),
            "boundary_segments": int(len(boundary_segs)),
            "silhouette_segments": int(len(sil_segs)),
            "silhouette_iou": round(float(iou), 5) if iou is not None else None,
            "contour_median_px": round(float(med_px), 3) if med_px is not None else None,
            "contour_p90_px": round(float(p90_px), 3) if p90_px is not None else None,
            "mask_source": mask_source,
            "mask_rejected_reason": mask_rejected_reason,
            "verdict": view_verdict,
        }
        view_reports.append(view_meta)

        panel = _render_panel_overlay(
            photo_rgb=photo_rgb,
            crease_segs=crease_segs,
            boundary_segs=boundary_segs,
            silhouette_segs=sil_segs,
            tile_w=_MIN_PANEL_W,
            tile_h=_MIN_PANEL_H,
        )
        panel_images.append((panel, view_meta))

    mean_iou = float(np.mean(ious)) if ious else None
    if pooled_contour_px:
        all_px = np.concatenate(pooled_contour_px)
        median_px = float(np.median(all_px))
        p90_px = float(np.percentile(all_px, 90))
    else:
        median_px = None
        p90_px = None

    verdict = _verdict_from_metrics(mean_iou, median_px)
    ok = verdict != "fail"

    # Compose high-resolution contact sheet (>= 960x720 per panel)
    n_views = len(panel_images)
    n_cols = 1 if n_views == 1 else (2 if n_views <= 4 else 3)
    n_rows = int(math.ceil(n_views / n_cols))
    sheet_w = n_cols * _MIN_PANEL_W + (n_cols + 1) * _PANEL_PAD
    sheet_h = _SHEET_HEADER_H + n_rows * (_MIN_PANEL_H + _BANNER_H) + (n_rows + 1) * _PANEL_PAD
    sheet = Image.new("RGB", (sheet_w, sheet_h), (16, 18, 22))
    draw = ImageDraw.Draw(sheet)
    font_hdr = _load_font(18)
    font_tile = _load_font(15)

    verdict_colors = {
        "pass": (56, 214, 108),
        "warn": (245, 190, 56),
        "fail": (245, 78, 78),
    }
    iou_str = f"{mean_iou:.3f}" if mean_iou is not None else "n/a"
    med_str = f"{median_px:.1f}px" if median_px is not None else "n/a"
    p90_str = f"{p90_px:.1f}px" if p90_px is not None else "n/a"
    header_txt = (
        f"CAD Photo Reprojection [{verdict.upper()}]  |  "
        f"Mean IoU: {iou_str}  |  Contour Med/P90: {med_str} / {p90_str}  |  "
        f"Green=Silhouette  Cyan=Crease>{crease_angle_deg:g}deg"
    )
    draw.rectangle([0, 0, sheet_w, _SHEET_HEADER_H], fill=(24, 28, 36))
    draw.text((14, 12), header_txt, fill=verdict_colors[verdict], font=font_hdr)

    for idx, (panel, meta) in enumerate(panel_images):
        r = idx // n_cols
        c = idx % n_cols
        x = _PANEL_PAD + c * (_MIN_PANEL_W + _PANEL_PAD)
        y = _SHEET_HEADER_H + _PANEL_PAD + r * (_MIN_PANEL_H + _BANNER_H + _PANEL_PAD)

        draw.rectangle([x, y, x + _MIN_PANEL_W, y + _BANNER_H], fill=(28, 32, 42))
        v_iou = f"{meta['silhouette_iou']:.3f}" if meta["silhouette_iou"] is not None else "n/a"
        v_med = f"{meta['contour_median_px']:.1f}px" if meta["contour_median_px"] is not None else "n/a"
        v_p90 = f"{meta['contour_p90_px']:.1f}px" if meta["contour_p90_px"] is not None else "n/a"
        banner_txt = (
            f"#{meta['index']} {meta['label']}  (az={meta['azimuth_deg']:.0f} el={meta['elevation_deg']:.0f})  |  "
            f"IoU={v_iou}  med={v_med}  p90={v_p90}  [{meta['verdict'].upper()}]"
        )
        draw.text((x + 10, y + 10), banner_txt[:115], fill=verdict_colors[meta["verdict"]], font=font_tile)
        sheet.paste(panel, (x, y + _BANNER_H))

    _atomic_save_png(sheet, out_png_path)

    report = to_json_safe(
        {
            "ok": ok,
            "out_png": str(out_png_path),
            "out_json": str(out_json_path) if out_json_path is not None else None,
            "views_rendered": n_views,
            "mean_silhouette_iou": round(mean_iou, 5) if mean_iou is not None else None,
            "median_contour_px": round(median_px, 3) if median_px is not None else None,
            "p90_contour_px": round(p90_px, 3) if p90_px is not None else None,
            "verdict": verdict,
            "views": view_reports,
        }
    )

    if out_json_path is not None:
        _atomic_write_bytes(
            out_json_path,
            (json.dumps(report, indent=2) + "\n").encode("utf-8"),
            label="out_json",
        )

    return report
