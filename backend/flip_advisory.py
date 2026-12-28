# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic geometric advisory indicating when a scanned part should be flipped and rescanned."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import trimesh

_CAP_CLOSURE_METHODS = frozenset(
    {
        "planar_earclip_cap",
        "level_set_solidify",
        "trimesh_fill_holes",
        "skipped_arch_bridge",
    }
)


def _safe_finite_float(value: Any, default: float = 0.0) -> float:
    try:
        fv = float(value)
    except (TypeError, ValueError):
        return default
    return fv if np.isfinite(fv) else default


def assess_flip_recommendation(
    mesh: trimesh.Trimesh,
    *,
    closure_info: Optional[Dict[str, Any]] = None,
    platter_crop_diag: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate a calibrated upright mesh and return a structured flip-rescan recommendation."""
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        return {
            "recommended": False,
            "severity": "none",
            "score": 0.0,
            "headline": "No mesh available for flip check",
            "summary": "Build a 3D mesh first to evaluate whether flipping the part will improve accuracy.",
            "reasons": [],
            "metrics": {
                "base_cap_area_mm2": 0.0,
                "base_area_fraction": 0.0,
                "downward_overhang_area_mm2": 0.0,
                "downward_overhang_fraction": 0.0,
                "solidity_ratio": None,
                "aspect_height_mm": 0.0,
                "closure_method": str((closure_info or {}).get("closure_method") or ""),
                "arch_bridge_detected": False,
            },
            "suggested_orientation": "No flip needed.",
        }

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    z_min = float(np.min(verts[:, 2]))
    z_max = float(np.max(verts[:, 2]))
    height_mm = max(0.0, z_max - z_min)

    tri_verts = verts[faces]
    face_z_mean = np.mean(tri_verts[:, :, 2], axis=1)
    face_areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total_area_mm2 = float(np.sum(face_areas))
    denom_area = max(total_area_mm2, 1e-6)
    face_normals_z = np.asarray(mesh.face_normals[:, 2], dtype=np.float64)

    base_mask = (face_z_mean <= z_min + 2.5) & (face_normals_z <= -0.75)
    base_cap_area_mm2 = float(np.sum(face_areas[base_mask]))
    base_area_fraction = base_cap_area_mm2 / denom_area

    overhang_mask = (face_z_mean > z_min + 2.5) & (face_normals_z < -0.40)
    downward_overhang_area_mm2 = float(np.sum(face_areas[overhang_mask]))
    downward_overhang_fraction = downward_overhang_area_mm2 / denom_area

    solidity_ratio: Optional[float] = None
    if bool(mesh.is_watertight):
        try:
            mesh_vol = abs(float(mesh.volume))
            if len(verts) > 25000:
                step = max(1, len(verts) // 25000)
                hull_pts = verts[::step]
                hull_mesh = trimesh.convex.convex_hull(hull_pts)
                hull_vol = float(hull_mesh.volume)
            else:
                hull_vol = float(mesh.convex_hull.volume)
            if np.isfinite(mesh_vol) and np.isfinite(hull_vol) and hull_vol > 1e-6:
                solidity_ratio = float(np.clip(mesh_vol / hull_vol, 0.0, 1.0))
        except Exception:
            solidity_ratio = None

    closure_dict = closure_info if isinstance(closure_info, dict) else {}
    closure_method = str(closure_dict.get("closure_method") or "")
    arch_info = closure_dict.get("arch_bridge")
    arch_bridge_detected = bool(
        closure_method == "skipped_arch_bridge"
        or (isinstance(arch_info, dict) and arch_info.get("detected"))
    )

    score = 0.0
    reasons: List[Dict[str, Any]] = []

    if arch_bridge_detected:
        score += 0.60
        reasons.append(
            {
                "code": "arch_bridge_underside",
                "label": "Open underside arch detected",
                "detail": (
                    "The resting base spans separate contact legs or ears, so the underside bay "
                    "was left open to avoid filling it with a flat slab."
                ),
            }
        )

    if not bool(mesh.is_watertight):
        score += 0.45
        reasons.append(
            {
                "code": "non_watertight_underside",
                "label": "Open / non-watertight base",
                "detail": (
                    "The reconstructed mesh is still open, usually where the part sat on the "
                    "platter or shadowed itself."
                ),
            }
        )

    if downward_overhang_fraction >= 0.12:
        score += 0.50
        reasons.append(
            {
                "code": "downward_overhangs",
                "label": f"Large downward-facing area ({downward_overhang_fraction * 100:.0f}%)",
                "detail": (
                    f"{downward_overhang_area_mm2 / 100.0:.1f} cm² of elevated faces point downward "
                    "where single-pass camera angles are occluded."
                ),
            }
        )
    elif downward_overhang_fraction >= 0.06:
        score += 0.35
        reasons.append(
            {
                "code": "downward_overhangs",
                "label": f"Occluded downward-facing surfaces ({downward_overhang_fraction * 100:.0f}%)",
                "detail": (
                    f"{downward_overhang_area_mm2 / 100.0:.1f} cm² of elevated faces angle downward "
                    "and will sharpen significantly when scanned flipped."
                ),
            }
        )

    if solidity_ratio is not None and height_mm >= 20.0:
        if solidity_ratio < 0.55:
            score += 0.40
            reasons.append(
                {
                    "code": "concave_cavity",
                    "label": f"Deep concave / hollow shape ({solidity_ratio:.2f} solidity)",
                    "detail": (
                        "Hollow or strongly concave geometry traps shadows inside pockets and walls "
                        "in a single upright orientation."
                    ),
                }
            )
        elif solidity_ratio < 0.72:
            score += 0.30
            reasons.append(
                {
                    "code": "concave_cavity",
                    "label": f"Concave / recessed shape ({solidity_ratio:.2f} solidity)",
                    "detail": (
                        "Recessed or undercut regions are partially occluded from a single top pass; "
                        "a flipped second pass reveals them directly."
                    ),
                }
            )

    if closure_method in _CAP_CLOSURE_METHODS and (
        base_cap_area_mm2 >= 600.0 or base_area_fraction >= 0.10
    ):
        score += 0.35 if base_cap_area_mm2 >= 2500.0 else 0.25
        reasons.append(
            {
                "code": "capped_resting_base",
                "label": f"Synthetically capped resting base ({base_cap_area_mm2 / 100.0:.1f} cm²)",
                "detail": (
                    "The bottom contact surface was closed geometrically because the platter hid it; "
                    "scan it flipped for real underside geometry."
                ),
            }
        )

    crop_dict = platter_crop_diag if isinstance(platter_crop_diag, dict) else {}
    if (
        crop_dict.get("albedo_aware") is True
        and int(_safe_finite_float(crop_dict.get("platter_faces_dropped"), 0.0)) >= 200
        and base_cap_area_mm2 >= 1000.0
    ):
        score += 0.15
        reasons.append(
            {
                "code": "dark_underside_skirt",
                "label": "Shadowed platter-contact skirt",
                "detail": (
                    "Albedo-aware platter cropping removed dark contact faces right at the base, "
                    "indicating possible residual bridging or shadow fill."
                ),
            }
        )

    score = round(min(1.0, max(0.0, score)), 3)
    if score >= 0.65:
        severity = "strong"
        recommended = True
        headline = "Flip & rescan strongly recommended"
        summary = (
            "Large occluded underside, overhang, or hollow cavity features were detected. "
            "Flipping the part in this same project will recover true bottom and cavity geometry for sub-1 mm results."
        )
        suggested_orientation = (
            "Flip the part 180° upside down (mouth or hollow underside facing up, resting on a stable support/ring if needed)."
        )
    elif score >= 0.42:
        severity = "recommended"
        recommended = True
        headline = "Flip & rescan recommended"
        summary = (
            "Meaningful occluded bottom or downward-facing geometry was detected. "
            "Adding a flipped Pass 2 in this same project improves accuracy and removes synthetic base caps."
        )
        suggested_orientation = (
            "Flip the part upside down or onto an alternate stable face so the hidden underside faces the camera."
        )
    elif score >= 0.22:
        severity = "optional"
        recommended = False
        headline = "Single pass usable (flip optional)"
        summary = (
            "Minor underside capping or occlusion is present. Flip only if the bottom face requires tight dimensional accuracy."
        )
        suggested_orientation = (
            "Optional: flip 180° upside down if you need measured detail on the resting bottom face."
        )
    else:
        severity = "none"
        recommended = False
        headline = "Single pass looks complete"
        summary = "Low occlusion and minimal base capping detected; flipping is usually unnecessary for this part."
        suggested_orientation = "No flip needed."

    return {
        "recommended": recommended,
        "severity": severity,
        "score": score,
        "headline": headline,
        "summary": summary,
        "reasons": reasons,
        "metrics": {
            "base_cap_area_mm2": round(base_cap_area_mm2, 2),
            "base_area_fraction": round(base_area_fraction, 4),
            "downward_overhang_area_mm2": round(downward_overhang_area_mm2, 2),
            "downward_overhang_fraction": round(downward_overhang_fraction, 4),
            "solidity_ratio": round(solidity_ratio, 4) if solidity_ratio is not None else None,
            "aspect_height_mm": round(height_mm, 2),
            "closure_method": closure_method,
            "arch_bridge_detected": arch_bridge_detected,
        },
        "suggested_orientation": suggested_orientation,
    }


def assess_flip_recommendation_from_stl(
    stl_path: Path,
    *,
    closure_info: Optional[Dict[str, Any]] = None,
    platter_crop_diag: Optional[Dict[str, Any]] = None,
    max_bytes: int = 128 * 1024 * 1024,
) -> Optional[Dict[str, Any]]:
    """Load an STL safely (refusing symlinks/oversized files) and compute its flip recommendation."""
    p = Path(stl_path)
    try:
        if p.parent.is_symlink() or p.is_symlink():
            return None
        if not p.is_file():
            return None
        st = p.stat()
        if st.st_size <= 0 or st.st_size > max_bytes:
            return None
        mesh = trimesh.load(str(p), force="mesh")
    except Exception:
        return None
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        return None
    return assess_flip_recommendation(
        mesh,
        closure_info=closure_info,
        platter_crop_diag=platter_crop_diag,
    )
