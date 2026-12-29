# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fit checks: does hardware pass through an opening, and does a mating part clear the model."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import manifold3d
import numpy as np
import trimesh

from meshkit.cad_ops import box_manifold, to_manifold, to_trimesh
from meshkit.evidence import set_verdict
from meshkit.io_utils import load_trimesh, raycast_first_hit, to_json_safe

MeshLike = str | Path | trimesh.Trimesh
MAX_INTERFERENCE_MM3 = 1e-3


def _bbox_of(mf: manifold3d.Manifold) -> dict[str, Any]:
    b = np.asarray(mf.bounding_box(), dtype=np.float64)
    return {"xyz_mm": np.round((b[:3] + b[3:]) / 2, 2).tolist(), "size_mm": round(float(np.linalg.norm(b[3:] - b[:3])), 2)}


def audit_mating_fit(
    path_or_mesh_a: MeshLike,
    path_or_mesh_b: MeshLike,
    min_clearance_mm: float = 0.20,
    max_interference_mm3: float = MAX_INTERFERENCE_MM3,
    near_band_mm: float = 5.0,
    zone: Sequence[float] | None = None,
    samples: int = 30000,
    seed: int = 42,
) -> dict[str, Any]:
    """Interference volume and exact smallest gap between two parts in their assembled positions.

    `zone=[xmin, ymin, zmin, xmax, ymax, zmax]` limits the check to a box. The check fails when it cannot say
    anything: an open mesh, a zone without both parts, or parts further apart than `near_band_mm`.
    """
    ma = load_trimesh(path_or_mesh_a, process=False, merge_vertices=True)
    mb = load_trimesh(path_or_mesh_b, process=False, merge_vertices=True)
    if len(ma.faces) == 0 or len(mb.faces) == 0:
        raise ValueError("Both meshes must be non-empty for mating-fit audit.")
    if zone is not None and len(zone) != 6:
        raise ValueError(f"zone must have 6 values [xmin,ymin,zmin,xmax,ymax,zmax], got {zone}")

    blocking: list[str] = []
    solids: list[manifold3d.Manifold] = []
    for label, m in (("A", ma), ("B", mb)):
        try:
            if not m.is_watertight:
                raise ValueError("mesh is not watertight")
            solids.append(to_manifold(m))
        except ValueError as exc:
            blocking.append(f"Part {label} is not a valid solid, so interference cannot be computed: {exc}.")
    interference = gap = None
    where = None
    stats = {"near_zone_samples": 0, "p5_clearance_mm": None, "median_clearance_mm": None}
    if not blocking:
        if zone is not None:
            box = box_manifold(zone[:3], zone[3:])
            solids = [s ^ box for s in solids]
            blocking += [f"The zone contains nothing of part {label}, so it checks nothing." for label, s in zip("AB", solids, strict=False) if s.is_empty()]
    if not blocking:
        a, b = solids
        overlap = a ^ b
        interference = max(0.0, float(overlap.volume()))
        search = max(float(near_band_mm), float(min_clearance_mm) + 1.0)
        if interference > float(max_interference_mm3):
            gap = 0.0
            where = _bbox_of(overlap)
            blocking.append(f"Parts collide: {interference:.3f} mm^3 of overlap around {where['xyz_mm']}.")
        else:
            gap = float(a.min_gap(b, search))
            if gap >= search - 1e-6:
                blocking.append(f"The parts are more than {search:g} mm apart, so this is not a fit. Check that both are in assembled position.")
            elif gap + 1e-4 < float(min_clearance_mm):
                blocking.append(f"Smallest gap is {gap:.3f} mm, needs {min_clearance_mm:g}.")
        stats = _gap_stats(to_trimesh(a), to_trimesh(b), float(near_band_mm), int(samples), int(seed))

    rep = {
        "path_a": None if isinstance(path_or_mesh_a, trimesh.Trimesh) else str(Path(path_or_mesh_a)),
        "path_b": None if isinstance(path_or_mesh_b, trimesh.Trimesh) else str(Path(path_or_mesh_b)),
        "zone": list(zone) if zone is not None else None,
        "interference_mm3": round(interference, 6) if interference is not None else None,
        "max_interference_mm3": float(max_interference_mm3),
        "has_interference": None if interference is None else interference > float(max_interference_mm3),
        "collision": where,
        "min_clearance_req_mm": float(min_clearance_mm),
        "near_band_mm": float(near_band_mm),
        "min_clearance_mm": round(gap, 4) if gap is not None else None,
        **stats,
    }
    set_verdict(rep, blocking)
    rep["clearance_ok"] = rep["passed"]
    return to_json_safe(rep)


def _gap_stats(a: trimesh.Trimesh, b: trimesh.Trimesh, band: float, samples: int, seed: int) -> dict[str, Any]:
    """Spread of the gap over the surface of A that lies near B (information only; the verdict uses the exact gap)."""
    import igl

    pts, _ = trimesh.sample.sample_surface(a, count=max(2000, samples), seed=seed)
    d2, _, _ = igl.point_mesh_squared_distance(pts, np.asarray(b.vertices, dtype=np.float64), np.asarray(b.faces, dtype=np.int64))
    d = np.sqrt(np.maximum(d2, 0.0))
    near = d[d <= band]
    if len(near) == 0:
        return {"near_zone_samples": 0, "p5_clearance_mm": None, "median_clearance_mm": None}
    return {
        "near_zone_samples": int(len(near)),
        "p5_clearance_mm": round(float(np.quantile(near, 0.05)), 4),
        "median_clearance_mm": round(float(np.median(near)), 4),
    }


def check_pass_through(mesh: MeshLike, check: Mapping[str, Any]) -> dict[str, Any]:
    """Push the envelope of a piece of hardware straight through an opening and see whether it touches the part.

    The envelope is a box (`size_mm=[width, depth]`, width along `width_dir`) or cylinder (`size_mm=[diameter]`),
    grown by `clearance_mm` on every side, `length_mm` long along `axis` and centred on `center`. It must not
    overlap the part, it must really run through an opening (the part surrounds it somewhere), and both of its
    ends must lie outside that opening, so a blind hole or a misplaced envelope cannot pass.
    """
    m = load_trimesh(mesh, process=False, merge_vertices=True)
    axis = np.asarray(check["axis"], dtype=np.float64)
    axis = axis / np.linalg.norm(axis)
    if check["shape"] == "box":
        w = np.asarray(check["width_dir"], dtype=np.float64)
        w = w - (w @ axis) * axis
        half = np.asarray(check["size_mm"], dtype=np.float64) / 2.0
    else:
        w = np.cross(axis, [1.0, 0.0, 0.0] if abs(axis[0]) < 0.9 else [0.0, 1.0, 0.0])
        half = np.full(2, float(check["size_mm"][0]) / 2.0)
    w = w / np.linalg.norm(w)
    v = np.cross(axis, w)
    center = np.asarray(check["center"], dtype=np.float64)
    length, clearance = float(check["length_mm"]), float(check.get("clearance_mm", 0.0))
    grown = half + clearance

    if check["shape"] == "box":
        tool = manifold3d.Manifold.cube([2 * grown[0], 2 * grown[1], length], center=True)
    else:
        tool = manifold3d.Manifold.cylinder(length, grown[0] / math.cos(math.pi / 128), circular_segments=128, center=True)
    tool = tool.transform(np.column_stack([w, v, axis, center]).tolist())

    blocking: list[str] = []
    hit = None
    volume = None
    if not m.is_watertight:
        blocking.append("The part is not a closed solid, so the overlap cannot be computed.")
    else:
        overlap = to_manifold(m) ^ tool
        volume = max(0.0, float(overlap.volume()))
        if volume > MAX_INTERFERENCE_MM3:
            hit = _bbox_of(overlap)
            blocking.append(
                f"Does not pass: {volume:.2f} mm^3 of the part is in the way around {hit['xyz_mm']} (clearance {clearance:g} mm per side included)."
            )

    # How much of the way round the part surrounds the envelope, at stations along its length.
    n_st, n_dir = 41, 72
    t = np.linspace(-length / 2, length / 2, n_st)
    ang = np.linspace(0.0, 2 * math.pi, n_dir, endpoint=False)
    local = np.column_stack([np.cos(ang), np.sin(ang)])
    d = local[:, [0]] * w + local[:, [1]] * v
    if check["shape"] == "box":
        with np.errstate(divide="ignore"):
            surface = np.min(grown / np.maximum(np.abs(local), 1e-12), axis=1)
    else:
        surface = np.full(n_dir, grown[0])
    origins = np.repeat(center + t[:, None] * axis, n_dir, axis=0)
    ray, _, loc = raycast_first_hit(m, origins, np.tile(d, (n_st, 1)))
    beyond = np.full(n_st * n_dir, np.inf)
    beyond[ray] = np.linalg.norm(loc - origins[ray], axis=1) - np.tile(surface, n_st)[ray]
    reach = 2.0 * float(half.max()) + 10.0
    around = np.mean(beyond.reshape(n_st, n_dir) < reach, axis=1)
    close = np.mean(beyond.reshape(n_st, n_dir) < 3.0, axis=1)
    if not blocking:
        if around[1:-1].max() < 0.5:
            blocking.append("The envelope is not inside any opening of the part: check center, axis and length_mm.")
        elif max(close[0], close[-1]) >= 0.5:
            blocking.append("The envelope ends inside the opening, so it does not prove that the item gets through: increase length_mm.")

    rep = {
        "name": check["name"],
        "type": "pass_through",
        "envelope_mm": [round(float(2 * g), 3) for g in (grown if check["shape"] == "box" else grown[:1])],
        "clearance_mm": clearance,
        "overlap_mm3": None if volume is None else round(volume, 4),
        "collision": hit,
        "surrounded_fraction": round(float(around.max()), 3),
    }
    return to_json_safe(set_verdict(rep, blocking))


def run_fit_checks(path: str | Path, checks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Run every named fit check of a spec on one mesh; one verdict for all of them."""
    if not checks:
        rep = {
            "ok": True,
            "path": str(Path(path)),
            "checks": [],
            "skipped": True,
            "skip_reason": "No fit_checks declared in spec.",
            "input_files": [],
        }
        return to_json_safe(set_verdict(rep, []))
    mesh = load_trimesh(path, process=False, merge_vertices=True)
    results, blocking = [], []
    for c in checks:
        if c["type"] == "pass_through":
            r = check_pass_through(mesh, c)
        else:
            full = audit_mating_fit(mesh, c["other"], min_clearance_mm=float(c["min_clearance_mm"]), zone=c.get("zone"))
            keys = ("interference_mm3", "collision", "min_clearance_req_mm", "min_clearance_mm", "passed", "blocking")
            r = {"name": c["name"], "type": "mating", "other": str(c["other"]), **{k: full[k] for k in keys}}
        r.update(size_source=c["source"], size_tag=c["tag"])
        results.append(r)
        blocking += [f"{c['name']}: {b}" for b in r["blocking"]]
    rep = {"path": str(Path(path)), "checks": results, "input_files": [str(c["other"]) for c in checks if c["type"] == "mating"]}
    return to_json_safe(set_verdict(rep, blocking))
