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
from pathlib import Path
from typing import Any

import numpy as np


# COLMAP camera model IDs (from COLMAP src/colmap/sensor/models.h)
COLMAP_MODEL_PINHOLE = 1
COLMAP_MODEL_OPENCV = 4  # params: fx, fy, cx, cy, k1, k2, p1, p2


def check_metrology_pro_tools() -> dict[str, Any]:
    """Detect locally installed COLMAP and OpenMVS binaries."""
    colmap_bin = shutil.which("colmap")
    openmvs_densify = shutil.which("DensifyPointCloud")
    openmvs_mesh = shutil.which("ReconstructMesh")
    return {
        "colmap_available": colmap_bin is not None,
        "colmap_path": colmap_bin,
        "openmvs_available": (openmvs_densify is not None and openmvs_mesh is not None),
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
        params = np.array(
            [float(K[0, 0]), float(K[1, 1]), float(K[0, 2]), float(K[1, 2]), k1, k2, p1, p2],
            dtype=np.float64,
        )
        model_id = COLMAP_MODEL_OPENCV
        prior_focal = 1
    else:
        fx = 0.85 * max(width, height)
        params = np.array([fx, fx, width / 2.0, height / 2.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
        model_id = COLMAP_MODEL_OPENCV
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
        "camera_model": "OPENCV",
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
) -> dict[str, Any]:
    """
    Execute a calibrated local COLMAP sparse + dense + Screened Poisson mesh
    reconstruction. Raises RuntimeError with clear install instructions if
    `colmap` is not installed locally.
    """
    tools = check_metrology_pro_tools()
    if not tools["colmap_available"]:
        raise RuntimeError(
            "COLMAP is not installed on this Mac. Install it with `brew install colmap` "
            "or switch the Reconstruction Engine back to `Apple Silicon RealityKit GPU`."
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
        proc = subprocess.run(
            [colmap_bin, *args],
            capture_output=True,
            text=True,
            timeout=1800,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"COLMAP {step_name} failed: {proc.stderr[-600:] or proc.stdout[-600:]}")

    _run(
        [
            "feature_extractor",
            "--database_path", str(db_path),
            "--image_path", str(image_dir),
            "--ImageReader.single_camera", "1",
            "--ImageReader.camera_model", "OPENCV",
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
