# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared utilities for OrbitScan Studio first-party manufacturing extensions.

Provides:
- Safe path confinement & filename sanitization
- Standard mesh extraction from OrbitScan `/run` payloads (supporting `stl_base64`,
  `model_base64`, and upstream-forwarded `artifacts_in` meshes)
- Robust `trimesh` loading for `.stl`, `.3mf`, and `.obj` byte payloads
- Standard FDM printer bed catalog & build-volume fit helper (flat & 45° diagonal)
"""

from __future__ import annotations

import base64
from datetime import datetime
import io
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
import numpy as np
import trimesh

MAX_MODEL_BYTES = 120 * 1024 * 1024  # 120 MB safety cap
MESH_EXTS = (".stl", ".3mf", ".obj")

PRINTER_BEDS_MM: Dict[str, Tuple[float, float, float]] = {
    "Bambu Lab H2D / H2C (325x320x320)": (325.0, 320.0, 320.0),
    "Bambu Lab X1C / P1S / A1 (256x256x256)": (256.0, 256.0, 256.0),
    "Bambu Lab A1 Mini (180x180x180)": (180.0, 180.0, 180.0),
    "Prusa MK4S (250x210x220)": (250.0, 210.0, 220.0),
    "Generic 220x220x250 Bed": (220.0, 220.0, 250.0),
    "Large Format 350x350x350 (Voron / K2)": (350.0, 350.0, 350.0),
}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def safe_within(base: Path, target: Path) -> Path:
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise ValueError("Path escapes jobs directory")
    return resolved_target


def safe_filename(raw_name: str, fallback: str = "part.stl") -> str:
    clean = Path(str(raw_name or "").replace("\\", "/")).name
    clean = "".join(ch for ch in clean if ch.isalnum() or ch in ("-", "_", ".")).lstrip(".")
    return clean or fallback


def extract_mesh_payload(payload: Dict[str, Any]) -> Tuple[Optional[str], Optional[bytes], List[str]]:
    """Extract the best 3D mesh from an OrbitScan `/run` payload.

    Checks `model_base64` / `stl_base64` first, then falls back to any mesh artifact
    forwarded in `artifacts_in`. Also returns a list of all upstream artifact filenames.
    """
    upstream_names: List[str] = []
    artifacts_in = payload.get("artifacts_in")
    fallback_art_name: Optional[str] = None
    fallback_art_b64: Optional[str] = None

    if isinstance(artifacts_in, list):
        for art in artifacts_in:
            if not isinstance(art, dict):
                continue
            aname = safe_filename(str(art.get("name") or ""), "")
            if aname:
                upstream_names.append(aname)
            ab64 = art.get("content_base64")
            if (
                fallback_art_b64 is None
                and isinstance(ab64, str)
                and ab64.strip()
                and aname.lower().endswith(MESH_EXTS)
            ):
                fallback_art_name = aname
                fallback_art_b64 = ab64

    model_b64 = payload.get("model_base64") or payload.get("stl_base64") or fallback_art_b64
    raw_name = (
        payload.get("model_filename")
        or payload.get("stl_filename")
        or fallback_art_name
        or "calibrated_part_mm.stl"
    )
    fname = safe_filename(str(raw_name), "calibrated_part_mm.stl")

    if not isinstance(model_b64, str) or not model_b64.strip():
        return fname, None, upstream_names

    try:
        raw_bytes = base64.b64decode(model_b64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 mesh payload: {exc}") from exc

    if len(raw_bytes) > MAX_MODEL_BYTES:
        raise HTTPException(status_code=413, detail="Mesh payload exceeds 120 MB extension limit")

    return fname, raw_bytes, upstream_names


def load_mesh_bytes(raw_bytes: bytes, filename: str) -> trimesh.Trimesh:
    """Load an STL, 3MF, or OBJ byte payload into a single `trimesh.Trimesh`."""
    ext = Path(filename).suffix.lower().lstrip(".") or "stl"
    if ext not in ("stl", "3mf", "obj"):
        ext = "stl"
    try:
        loaded = trimesh.load(io.BytesIO(raw_bytes), file_type=ext, force="mesh")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse {ext.upper()} mesh: {exc}") from exc

    if isinstance(loaded, trimesh.Scene):
        geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0]
        if not geoms:
            raise HTTPException(status_code=400, detail="Mesh scene contains no triangle geometry")
        mesh = trimesh.util.concatenate(geoms)
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise HTTPException(status_code=400, detail="Unsupported geometry object in mesh file")

    if len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        raise HTTPException(status_code=400, detail="Mesh contains zero triangles")
    return mesh


def check_bed_fit(extents_mm: Tuple[float, float, float], bed_mm: Tuple[float, float, float]) -> Dict[str, Any]:
    """Check whether a part's (X, Y, Z) fits a printer bed flat (0°/90°) or rotated 45°."""
    px, py, pz = sorted((float(extents_mm[0]), float(extents_mm[1])), reverse=True)[0], min(
        float(extents_mm[0]), float(extents_mm[1])
    ), float(extents_mm[2])
    bx, by, bz = max(float(bed_mm[0]), float(bed_mm[1])), min(float(bed_mm[0]), float(bed_mm[1])), float(bed_mm[2])

    fits_z = pz <= bz + 1e-6
    fits_flat = fits_z and (px <= bx + 1e-6 and py <= by + 1e-6)
    diag_span = (px + py) / math.sqrt(2.0)
    fits_diagonal = fits_z and (diag_span <= by + 1e-6)
    if fits_flat:
        orientation = "flat"
    elif fits_diagonal:
        orientation = "diagonal_45deg"
    else:
        orientation = "overflow"
    return {
        "fits": fits_flat or fits_diagonal,
        "orientation": orientation,
        "part_mm": [round(float(extents_mm[0]), 2), round(float(extents_mm[1]), 2), round(float(extents_mm[2]), 2)],
        "bed_mm": [round(float(bed_mm[0]), 1), round(float(bed_mm[1]), 1), round(float(bed_mm[2]), 1)],
    }


def list_job_artifacts(job_dir: Path) -> List[Dict[str, Any]]:
    """Return sorted OrbitScan-contract artifact descriptors for files in `job_dir`."""
    artifacts: List[Dict[str, Any]] = []
    if not job_dir.is_dir():
        return artifacts
    for fp in sorted(job_dir.iterdir()):
        if not fp.is_file() or fp.name.startswith("."):
            continue
        suf = fp.suffix.lower()
        if suf in MESH_EXTS:
            kind = "model"
        elif suf == ".json":
            kind = "json"
        elif suf == ".csv":
            kind = "csv"
        elif suf in (".dxf", ".svg"):
            kind = "drawing"
        else:
            kind = "text"
        artifacts.append({"name": fp.name, "kind": kind, "size_bytes": fp.stat().st_size})
    return artifacts


def mesh_basic_metrics(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    """Compute core physical metrics on a trimesh in millimeters."""
    bounds = mesh.bounds
    extents = bounds[1] - bounds[0]
    vol_mm3 = float(abs(mesh.volume)) if mesh.is_volume else float(abs(mesh.volume))
    if not math.isfinite(vol_mm3) or vol_mm3 <= 0.0:
        # Fallback convex hull fraction for non-watertight scans
        try:
            vol_mm3 = float(abs(mesh.convex_hull.volume)) * 0.65
        except Exception:
            vol_mm3 = float(extents[0] * extents[1] * extents[2]) * 0.35
    area_mm2 = float(mesh.area) if math.isfinite(float(mesh.area)) else 0.0
    return {
        "bounds_min_mm": [round(float(v), 3) for v in bounds[0]],
        "bounds_max_mm": [round(float(v), 3) for v in bounds[1]],
        "dimensions_mm": {
            "x": round(float(extents[0]), 2),
            "y": round(float(extents[1]), 2),
            "z": round(float(extents[2]), 2),
        },
        "volume_mm3": round(vol_mm3, 2),
        "volume_cm3": round(vol_mm3 / 1000.0, 3),
        "surface_area_mm2": round(area_mm2, 2),
        "surface_area_cm2": round(area_mm2 / 100.0, 3),
        "triangles": int(len(mesh.faces)),
        "vertices": int(len(mesh.vertices)),
        "is_watertight": bool(mesh.is_watertight),
        "is_winding_consistent": bool(mesh.is_winding_consistent),
        "euler_number": int(mesh.euler_number),
        "components": int(len(mesh.split(only_watertight=False))),
    }


def compute_overhang_and_bed_contact(
    mesh: trimesh.Trimesh,
    overhang_angle_deg: float = 50.0,
) -> Dict[str, Any]:
    """Compute true overhang area (> threshold from vertical, above Z_min) & bed contact footprint."""
    z_min = float(mesh.bounds[0][2])
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    centroids = np.asarray(mesh.triangles_center, dtype=np.float64)

    # Bed contact faces: near Z_min (within 0.35 mm) and facing downward (n_z < -0.85)
    bed_mask = (centroids[:, 2] <= z_min + 0.35) & (normals[:, 2] < -0.85)
    bed_contact_mm2 = float(areas[bed_mask].sum())

    # Overhang faces: strictly above bed (> z_min + 0.5 mm) and downward slope exceeds threshold
    # A face tilted `theta` degrees past vertical has n_z = -sin(theta)
    nz_limit = -math.sin(math.radians(float(overhang_angle_deg)))
    overhang_mask = (centroids[:, 2] > z_min + 0.5) & (normals[:, 2] < nz_limit)
    overhang_mm2 = float(areas[overhang_mask].sum())

    flat_bridge_mask = (centroids[:, 2] > z_min + 0.5) & (normals[:, 2] < -0.95)
    flat_bridge_mm2 = float(areas[flat_bridge_mask].sum())

    total_area = max(float(areas.sum()), 1e-6)
    return {
        "bed_contact_mm2": round(bed_contact_mm2, 2),
        "overhang_area_mm2": round(overhang_mm2, 2),
        "overhang_pct": round(100.0 * overhang_mm2 / total_area, 2),
        "flat_bridge_mm2": round(flat_bridge_mm2, 2),
        "overhang_threshold_deg": round(float(overhang_angle_deg), 1),
    }
