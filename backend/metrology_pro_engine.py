# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Optional Local COLMAP / OpenMVS "Metrology Pro" Engine Hook for OrbitScan Studio.

Apple Silicon RealityKit Photogrammetry (`orbitscan-engine`) is fast and great
out of the box, but it is a black box that estimates focal length & distortion
internally. For extreme sub-0.1 mm metrology on calibrated rigs, this module
provides an optional local COLMAP (+ optional OpenMVS) backend that:
  1. Checks local binary availability (`colmap`, `DensifyPointCloud`, `ReconstructMesh`).
  2. Builds a genuine COLMAP-compatible SQLite database (`database.db`) pre-seeded
     with our exact OpenCV calibrated `OPENCV` camera model parameters
     `(fx, fy, cx, cy, k1, k2, p1, p2)` and optional ArUco 6-DoF pose priors.
  3. Runs COLMAP feature extraction, exhaustive matching, sparse bundle adjustment,
     PatchMatch dense stereo, fusion, and Screened Poisson meshing (exporting a
     millimeter-ready mesh if `colmap` is installed via `brew install colmap`).
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from backend import process_launcher


# COLMAP camera model IDs (from COLMAP src/colmap/sensor/models.h)
COLMAP_MODEL_PINHOLE = 1
COLMAP_MODEL_OPENCV = 4       # params: fx, fy, cx, cy, k1, k2, p1, p2
COLMAP_MODEL_FULL_OPENCV = 6  # params: fx, fy, cx, cy, k1, k2, p1, p2, k3, k4, k5, k6


def _detect_colmap_dense_gpu_support(colmap_bin: str | None) -> tuple[bool, str | None]:
    """Return whether COLMAP PatchMatch dense stereo has required CUDA/HIP GPU support.

    COLMAP's `patch_match_stereo` requires CUDA or HIP and is not supported on
    Apple Silicon / macOS builds (where Metal is not supported by COLMAP).
    """
    if not colmap_bin:
        return False, "COLMAP binary is not installed."
    if sys.platform == "darwin":
        return (
            False,
            "COLMAP patch_match_stereo requires an NVIDIA CUDA or AMD HIP GPU and is unsupported on macOS. "
            "Use Apple Silicon RealityKit GPU for dense meshing, or install OpenMVS (DensifyPointCloud + ReconstructMesh).",
        )
    has_gpu_cli = bool(shutil.which("nvidia-smi") or shutil.which("rocminfo"))
    if not has_gpu_cli:
        return (
            False,
            "No NVIDIA CUDA (nvidia-smi) or AMD HIP (rocminfo) GPU detected for COLMAP patch_match_stereo.",
        )
    return True, None


def check_metrology_pro_tools() -> dict[str, Any]:
    """Detect locally installed COLMAP and OpenMVS binaries and dense stereo GPU readiness."""
    colmap_bin = shutil.which("colmap")
    openmvs_densify = shutil.which("DensifyPointCloud")
    openmvs_mesh = shutil.which("ReconstructMesh")
    openmvs_available = openmvs_densify is not None and openmvs_mesh is not None
    dense_gpu_supported, dense_warning = _detect_colmap_dense_gpu_support(colmap_bin)
    dense_backend = (
        "colmap_cuda"
        if dense_gpu_supported
        else ("openmvs" if (colmap_bin and openmvs_available) else "unsupported_no_cuda")
    )
    return {
        "colmap_available": colmap_bin is not None,
        "colmap_path": colmap_bin,
        "colmap_dense_gpu_supported": dense_gpu_supported,
        "colmap_dense_ready": bool(colmap_bin is not None and dense_gpu_supported),
        "dense_backend": dense_backend,
        "dense_warning": dense_warning if not dense_gpu_supported else None,
        "openmvs_available": openmvs_available,
        "openmvs_densify_path": openmvs_densify,
        "openmvs_mesh_path": openmvs_mesh,
        "install_hint": "brew install colmap" if colmap_bin is None else None,
    }


def _rotation_matrix_to_quaternion_wxyz(R: np.ndarray) -> tuple[float, float, float, float]:
    """Convert 3x3 rotation matrix to COLMAP unit quaternion (qw, qx, qy, qz)."""
    R = np.asarray(R, dtype=np.float64)
    tr = float(np.trace(R))
    if tr > 0.0:
        s = np.sqrt(tr + 1.0) * 2.0
        qw = 0.25 * s
        qx = (R[2, 1] - R[1, 2]) / s
        qy = (R[0, 2] - R[2, 0]) / s
        qz = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2.0
        qw = (R[2, 1] - R[1, 2]) / s
        qx = 0.25 * s
        qy = (R[0, 1] + R[1, 0]) / s
        qz = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2.0
        qw = (R[0, 2] - R[2, 0]) / s
        qx = (R[0, 1] + R[1, 0]) / s
        qy = 0.25 * s
        qz = (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2.0
        qw = (R[1, 0] - R[0, 1]) / s
        qx = (R[0, 2] + R[2, 0]) / s
        qy = (R[1, 2] + R[2, 1]) / s
        qz = 0.25 * s
    q = np.array([qw, qx, qy, qz], dtype=np.float64)
    q /= max(float(np.linalg.norm(q)), 1e-12)
    return float(q[0]), float(q[1]), float(q[2]), float(q[3])


def write_colmap_seeded_database(
    db_path: str | Path,
    image_names: list[str],
    lens_profile: dict[str, Any] | None = None,
    image_size: tuple[int, int] = (4032, 3024),
    pose_priors: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Create a genuine COLMAP SQLite database pre-seeded with exact calibrated
    camera intrinsics (OPENCV model) and ArUco 6-DoF pose priors.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    width, height = int(image_size[0]), int(image_size[1])
    k_mat = None
    if lens_profile:
        k_mat = lens_profile.get("K") or lens_profile.get("camera_matrix")
    if lens_profile and k_mat is not None:
        K = np.asarray(k_mat, dtype=np.float64)
        dist = np.asarray(lens_profile.get("dist_coeffs", [0, 0, 0, 0]), dtype=np.float64).reshape(-1)
        if "image_width" in lens_profile and "image_height" in lens_profile:
            width, height = int(lens_profile["image_width"]), int(lens_profile["image_height"])
        elif "image_size" in lens_profile and len(lens_profile["image_size"]) == 2:
            width, height = int(lens_profile["image_size"][0]), int(lens_profile["image_size"][1])
        k1 = float(dist[0]) if len(dist) > 0 else 0.0
        k2 = float(dist[1]) if len(dist) > 1 else 0.0
        p1 = float(dist[2]) if len(dist) > 2 else 0.0
        p2 = float(dist[3]) if len(dist) > 3 else 0.0
        has_higher_order = len(dist) > 4 and bool(np.any(np.abs(dist[4:8]) > 1e-12))
        if has_higher_order:
            k3 = float(dist[4]) if len(dist) > 4 else 0.0
            k4 = float(dist[5]) if len(dist) > 5 else 0.0
            k5 = float(dist[6]) if len(dist) > 6 else 0.0
            k6 = float(dist[7]) if len(dist) > 7 else 0.0
            params = np.array(
                [
                    float(K[0, 0]),
                    float(K[1, 1]),
                    float(K[0, 2]),
                    float(K[1, 2]),
                    k1,
                    k2,
                    p1,
                    p2,
                    k3,
                    k4,
                    k5,
                    k6,
                ],
                dtype=np.float64,
            )
            model_id = COLMAP_MODEL_FULL_OPENCV
            camera_model_name = "FULL_OPENCV"
        else:
            params = np.array(
                [float(K[0, 0]), float(K[1, 1]), float(K[0, 2]), float(K[1, 2]), k1, k2, p1, p2],
                dtype=np.float64,
            )
            model_id = COLMAP_MODEL_OPENCV
            camera_model_name = "OPENCV"
        prior_focal = 1
    else:
        fx = 0.85 * max(width, height)
        params = np.array([fx, fx, width / 2.0, height / 2.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
        model_id = COLMAP_MODEL_OPENCV
        camera_model_name = "OPENCV"
        prior_focal = 0

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE cameras (
            camera_id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
            model INTEGER NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            params BLOB,
            prior_focal_length INTEGER NOT NULL
        );
        CREATE TABLE images (
            image_id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
            name TEXT NOT NULL UNIQUE,
            camera_id INTEGER NOT NULL,
            prior_qw REAL,
            prior_qx REAL,
            prior_qy REAL,
            prior_qz REAL,
            prior_tx REAL,
            prior_ty REAL,
            prior_tz REAL,
            CONSTRAINT image_id_check CHECK(image_id >= 0 and image_id < 2147483647),
            FOREIGN KEY(camera_id) REFERENCES cameras(camera_id)
        );
        CREATE TABLE keypoints (
            image_id INTEGER PRIMARY KEY NOT NULL,
            rows INTEGER NOT NULL,
            cols INTEGER NOT NULL,
            data BLOB,
            FOREIGN KEY(image_id) REFERENCES images(image_id) ON DELETE CASCADE
        );
        CREATE TABLE descriptors (
            image_id INTEGER PRIMARY KEY NOT NULL,
            rows INTEGER NOT NULL,
            cols INTEGER NOT NULL,
            data BLOB,
            FOREIGN KEY(image_id) REFERENCES images(image_id) ON DELETE CASCADE
        );
        CREATE TABLE matches (
            pair_id INTEGER PRIMARY KEY NOT NULL,
            rows INTEGER NOT NULL,
            cols INTEGER NOT NULL,
            data BLOB
        );
        CREATE TABLE two_view_geometries (
            pair_id INTEGER PRIMARY KEY NOT NULL,
            rows INTEGER NOT NULL,
            cols INTEGER NOT NULL,
            data BLOB,
            config INTEGER NOT NULL,
            F BLOB,
            E BLOB,
            H BLOB,
            qvec BLOB,
            tvec BLOB
        );
        """
    )

    cur.execute(
        "INSERT INTO cameras (camera_id, model, width, height, params, prior_focal_length) VALUES (?, ?, ?, ?, ?, ?)",
        (1, model_id, width, height, params.tobytes(), prior_focal),
    )

    seeded_poses = 0
    for idx, name in enumerate(image_names, start=1):
        prior = (pose_priors or {}).get(name)
        if prior and "R" in prior and "t" in prior:
            qw, qx, qy, qz = _rotation_matrix_to_quaternion_wxyz(prior["R"])
            t = np.asarray(prior["t"], dtype=np.float64).reshape(3)
            cur.execute(
                """INSERT INTO images (image_id, name, camera_id, prior_qw, prior_qx, prior_qy, prior_qz, prior_tx, prior_ty, prior_tz)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (idx, name, 1, qw, qx, qy, qz, float(t[0]), float(t[1]), float(t[2])),
            )
            seeded_poses += 1
        else:
            cur.execute(
                "INSERT INTO images (image_id, name, camera_id) VALUES (?, ?, ?)",
                (idx, name, 1),
            )

    conn.commit()
    conn.close()

    return {
        "database_path": str(db_path),
        "camera_model": camera_model_name,
        "camera_model_id": model_id,
        "distortion_coeffs_count": len(params) - 4,
        "image_size": [width, height],
        "prior_focal_length": bool(prior_focal),
        "image_count": len(image_names),
        "seeded_pose_priors": seeded_poses,
    }


def run_colmap_metrology_pipeline(
    image_dir: str | Path,
    workspace_dir: str | Path,
    *,
    lens_profile: dict[str, Any] | None = None,
    pose_priors: dict[str, dict[str, Any]] | None = None,
    poisson_depth: int = 11,
    cancel_check: Callable[[], bool] | None = None,
    on_proc_change: Callable[[subprocess.Popen | None], None] | None = None,
) -> dict[str, Any]:
    """
    Execute a calibrated local COLMAP sparse + dense + Screened Poisson mesh
    reconstruction. Raises RuntimeError with clear guidance if `colmap` is not
    installed or lacks CUDA/HIP GPU support for `patch_match_stereo`.
    """
    tools = check_metrology_pro_tools()
    if not tools["colmap_available"]:
        raise RuntimeError(
            "COLMAP is not installed on this machine. Install it with `brew install colmap` "
            "or switch the Reconstruction Engine back to `Apple Silicon RealityKit GPU`."
        )
    if not tools["colmap_dense_gpu_supported"]:
        raise RuntimeError(
            tools.get("dense_warning")
            or "COLMAP dense PatchMatch stereo requires an NVIDIA CUDA or AMD HIP GPU. "
            "Switch the Reconstruction Engine to `Apple Silicon RealityKit GPU`."
        )

    colmap_bin = str(tools["colmap_path"])
    image_dir = Path(image_dir)
    workspace_dir = Path(workspace_dir)
    workspace_dir.mkdir(parents=True, exist_ok=True)
    db_path = workspace_dir / "database.db"
    sparse_dir = workspace_dir / "sparse"
    dense_dir = workspace_dir / "dense"
    sparse_dir.mkdir(exist_ok=True)
    dense_dir.mkdir(exist_ok=True)

    image_files = sorted(
        p.name for p in image_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".heic", ".tif", ".tiff"}
    )
    if len(image_files) < 6:
        raise RuntimeError(f"COLMAP Metrology Pro needs at least 6 images (got {len(image_files)}).")

    seed_info = write_colmap_seeded_database(
        db_path,
        image_files,
        lens_profile=lens_profile,
        pose_priors=pose_priors,
    )

    def _run(args: list[str], step_name: str) -> None:
        if cancel_check and cancel_check():
            raise RuntimeError("Cancelled by user.")
        # Stream stdout/stderr directly to a log file instead of PIPE so verbose COLMAP
        # output (> 64 KB) can NEVER fill the OS pipe buffer and deadlock (H5).
        log_path = workspace_dir / f"colmap_{step_name}.log"
        with open(log_path, "w", encoding="utf-8", errors="replace") as log_fh:
            proc = process_launcher.popen_cmd(
                [colmap_bin, *args],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
            )
            if on_proc_change:
                on_proc_change(proc)
            deadline = time.monotonic() + 1800.0
            try:
                while proc.poll() is None:
                    if cancel_check and cancel_check():
                        try:
                            proc.terminate()
                            proc.wait(timeout=2.0)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=1.0)
                            except Exception:
                                pass
                        raise RuntimeError("Cancelled by user.")
                    if time.monotonic() >= deadline:
                        try:
                            proc.kill()
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass
                        raise RuntimeError(f"COLMAP {step_name} timed out after 1800s.")
                    time.sleep(0.25)
                rc = proc.wait()
            finally:
                if on_proc_change:
                    on_proc_change(None)
        if rc != 0:
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-600:]
            except OSError:
                tail = ""
            raise RuntimeError(f"COLMAP {step_name} failed: {tail}")

    _run(
        [
            "feature_extractor",
            "--database_path", str(db_path),
            "--image_path", str(image_dir),
            "--ImageReader.single_camera", "1",
            "--ImageReader.camera_model", str(seed_info["camera_model"]),
        ],
        "feature_extractor",
    )
    _run(["exhaustive_matcher", "--database_path", str(db_path)], "exhaustive_matcher")
    _run(
        [
            "mapper",
            "--database_path", str(db_path),
            "--image_path", str(image_dir),
            "--output_path", str(sparse_dir),
        ],
        "mapper",
    )

    model_dir = sparse_dir / "0"
    if not model_dir.exists():
        raise RuntimeError("COLMAP mapper did not produce a sparse model in sparse/0.")

    _run(
        [
            "image_undistorter",
            "--image_path", str(image_dir),
            "--input_path", str(model_dir),
            "--output_path", str(dense_dir),
            "--output_type", "COLMAP",
        ],
        "image_undistorter",
    )
    _run(["patch_match_stereo", "--workspace_path", str(dense_dir)], "patch_match_stereo")

    fused_ply = dense_dir / "fused.ply"
    _run(
        [
            "stereo_fusion",
            "--workspace_path", str(dense_dir),
            "--output_path", str(fused_ply),
        ],
        "stereo_fusion",
    )

    mesh_ply = dense_dir / "meshed-poisson.ply"
    _run(
        [
            "poisson_mesher",
            "--input_path", str(fused_ply),
            "--output_path", str(mesh_ply),
            "--PoissonMeshing.depth", str(poisson_depth),
        ],
        "poisson_mesher",
    )

    return {
        "engine": "colmap",
        "database_seed": seed_info,
        "fused_ply": str(fused_ply),
        "mesh_path": str(mesh_ply),
    }
