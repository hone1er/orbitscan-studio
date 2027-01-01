# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bambu Lab H2C: plate layout, profiles, support strategies, headless slicing and G-code audit."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Mapping, Sequence
import zipfile

import numpy as np
from scipy.spatial import ConvexHull, cKDTree
from shapely.geometry import Polygon, box as shapely_box
import trimesh

from meshkit.evidence import set_verdict, stamp_sources, staged_outputs
from meshkit.io_utils import load_trimesh, to_json_safe
from meshkit.plate import read_plate
from meshkit.spec import SUPPORT_STRATEGIES

__all__ = [
    "DEFAULT_BAMBU_BIN",
    "H2C_EXCLUSION_BOXES",
    "place_on_h2c_plate",
    "audit_gcode",
    "SHARED_BED",
    "LEFT_BED",
    "slice_bambu_plate",
]

DEFAULT_BAMBU_BIN = "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"
# Bambu H2C wrapping-detection exclusion zone (mm)
H2C_EXCLUSION_BOXES: tuple[tuple[float, float, float, float], ...] = ((145.0, 310.0, 251.0, 330.0),)
# Area both nozzles reach, and the larger area of the left nozzle alone: ((x0, x1), (y0, y1))
SHARED_BED = ((25.0, 325.0), (10.0, 320.0))
LEFT_BED = ((0.0, 325.0), (0.0, 320.0))


_BAMBU_PREFS_CONFIGURED = False


def _ensure_bambu_headless_prefs_macos() -> None:
    """Best-effort guard disabling macOS persistent-UI crash dialogs before headless BambuStudio CLI runs."""
    global _BAMBU_PREFS_CONFIGURED
    if _BAMBU_PREFS_CONFIGURED:
        return
    if sys.platform != "darwin" or "PYTEST_CURRENT_TEST" in os.environ:
        return
    if os.environ.get("ORBITSCAN_SKIP_SLICER_LAUNCH") == "1":
        return
    _BAMBU_PREFS_CONFIGURED = True
    try:
        subprocess.run(
            ["defaults", "write", "com.bambulab.bambu-studio", "ApplePersistenceIgnoreState", "-bool", "YES"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


def _hull_polygon_2d(vertices_xy: np.ndarray) -> Polygon:
    pts = np.asarray(vertices_xy, dtype=np.float64)
    if len(pts) < 3:
        x0, y0 = float(pts[:, 0].min()), float(pts[:, 1].min())
        x1, y1 = float(pts[:, 0].max()), float(pts[:, 1].max())
        return shapely_box(x0, y0, max(x1, x0 + 0.1), max(y1, y0 + 0.1))
    hull = ConvexHull(pts)
    return Polygon(pts[hull.vertices])


def _find_prime_tower_xy(
    footprints: Sequence[Polygon],
    bed_x: tuple[float, float],
    bed_y: tuple[float, float],
    exclusion_boxes: Sequence[tuple[float, float, float, float]],
    brim_mm: float = 10.0,
    tower_size_xy: tuple[float, float] = (40.0, 45.0),
    clearance_mm: float = 12.0,
) -> tuple[float, float] | None:
    """Locate a collision-free prime-tower (x, y) spot inside the safe bed area."""
    excl_polys = [shapely_box(*eb) for eb in exclusion_boxes]
    tw, th = float(tower_size_xy[0]), float(tower_size_xy[1])
    x_lo, x_hi = float(bed_x[0]), float(bed_x[1])
    y_lo, y_hi = float(bed_y[0]), float(bed_y[1])
    min_dist = float(brim_mm) + float(clearance_mm)

    for ty in np.arange(y_lo, max(y_lo + 1.0, y_hi - th), 5.0):
        for tx in np.arange(max(x_lo, x_hi - tw), x_lo - 1e-6, -5.0):
            tb = shapely_box(tx - 5.0, ty - 5.0, tx + tw, ty + th)
            if tb.bounds[0] < x_lo or tb.bounds[2] > x_hi or tb.bounds[1] < y_lo or tb.bounds[3] > y_hi:
                continue
            if any(tb.intersects(ep) for ep in excl_polys):
                continue
            if all(tb.distance(fp) >= min_dist for fp in footprints):
                return (round(float(tx), 1), round(float(ty), 1))
    return None


def _place_diagonal(m: trimesh.Trimesh, bed_x: tuple[float, float], bed_y: tuple[float, float], exclusion: Sequence[Polygon]) -> float:
    """Turn a long part about Z to the angle with the most room on the bed and centre it; returns the angle in degrees."""
    pts = np.asarray(_hull_polygon_2d(m.vertices[:, :2]).exterior.coords)
    width, depth = bed_x[1] - bed_x[0], bed_y[1] - bed_y[0]
    best: tuple[float, float, float] | None = None
    for deg in np.arange(0.0, 360.0, 0.25):
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        q = pts @ np.array([[c, s], [-s, c]])
        size = np.ptp(q, axis=0)
        room = min(width - size[0], depth - size[1]) / 2.0
        if best is not None and room <= best[0]:
            continue
        # Centre it, then move down out of the exclusion zone when there is space for that.
        q = q - q.min(axis=0) + [bed_x[0] + (width - size[0]) / 2.0, 0.0]
        for y0 in (bed_y[0] + (depth - size[1]) / 2.0, bed_y[0]):
            if not any(Polygon(q + [0.0, y0]).intersects(e) for e in exclusion):
                best = (room, deg, y0)
                break
    if best is None:
        raise ValueError("No angle keeps this part out of the printer's exclusion zone.")
    _, deg, y0 = best
    m.apply_transform(trimesh.transformations.rotation_matrix(math.radians(deg), [0, 0, 1]))
    m.apply_translation([bed_x[0] + (width - m.extents[0]) / 2.0 - m.bounds[0, 0], y0 - m.bounds[0, 1], -m.bounds[0, 2]])
    return float(deg)


def place_on_h2c_plate(
    mesh_paths: Sequence[str | Path],
    out_dir: str | Path,
    brim_mm: float = 10.0,
    gap_mm: float = 16.0,
    bed_x: tuple[float, float] = SHARED_BED[0],
    bed_y: tuple[float, float] = SHARED_BED[1],
    exclusion_boxes: Sequence[tuple[float, float, float, float]] = H2C_EXCLUSION_BOXES,
    placement: str = "auto",
    rotate_deg: Sequence[float] | None = None,
    need_tower: bool = True,
) -> dict[str, Any]:
    """Pose the meshes and put them on the plate, avoiding exclusion zones, and find a prime-tower spot.

    `rotate_deg` turns every mesh about X, then Y, then Z first. `placement`: "auto" packs side by side along X,
    "diagonal" turns one long part to the angle with the most room, "as_is" keeps X and Y. All rest on Z = 0.
    """
    if not mesh_paths:
        raise ValueError("mesh_paths must contain at least one mesh.")
    if placement not in ("auto", "diagonal", "as_is"):
        raise ValueError(f"placement must be auto, diagonal or as_is, got {placement!r}")
    if placement == "diagonal" and len(mesh_paths) != 1:
        raise ValueError("Diagonal placement takes one mesh per plate.")
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    x_lo, x_hi = float(bed_x[0]), float(bed_x[1])
    y_lo, y_hi = float(bed_y[0]), float(bed_y[1])
    excl_polys = [shapely_box(*eb) for eb in exclusion_boxes]

    loaded = [(Path(mp), load_trimesh(mp, process=False, merge_vertices=True)) for mp in mesh_paths]
    if rotate_deg is not None:
        if len(rotate_deg) != 3:
            raise ValueError("rotate_deg needs three angles in degrees: about X, Y and Z.")
        pose = trimesh.transformations.euler_matrix(*np.radians(np.asarray(rotate_deg, dtype=np.float64)), axes="sxyz")
        for _, m in loaded:
            m.apply_transform(pose)

    total_w = sum(float(m.extents[0]) for _, m in loaded) + float(gap_mm) * (len(loaded) - 1)
    x_cursor = max(0.5 * (x_lo + x_hi) - 0.5 * total_w, x_lo + float(brim_mm))
    records: list[dict[str, Any]] = []
    footprints: list[Polygon] = []
    for idx, (p, m) in enumerate(loaded):
        turned = 0.0
        start = m.bounds[0].copy()
        if placement == "diagonal":
            turned = _place_diagonal(m, (x_lo, x_hi), (y_lo, y_hi), excl_polys)
        elif placement == "as_is":
            m.apply_translation([0.0, 0.0, -float(m.bounds[0, 2])])
        else:  # kept low in Y, away from the exclusion zone at the back
            m.apply_translation([x_cursor, y_lo + float(brim_mm) + 4.0, 0.0] - m.bounds[0])
            x_cursor = float(m.bounds[1, 0]) + float(gap_mm)
        dst = out_p / f"plate_{idx:02d}_{p.stem}.stl"
        m.export(str(dst))
        fp = _hull_polygon_2d(m.vertices[:, :2])
        footprints.append(fp)
        records.append(
            {
                "source": str(p),
                "exported_stl": str(dst),
                "translation_mm": np.round(m.bounds[0] - start, 3).tolist() if not turned else None,
                "turned_deg": round(turned, 2),
                "bounds_mm": np.round(m.bounds, 2).tolist(),
                "extents_mm": np.round(m.extents, 2).tolist(),
                "in_exclusion": any(fp.intersects(ep) for ep in excl_polys),
            }
        )

    problems: list[str] = []
    for rec in records:
        lo, hi = rec["bounds_mm"]
        over = max(x_lo - lo[0], hi[0] - x_hi, y_lo - lo[1], hi[1] - y_hi)
        name = Path(rec["source"]).name
        if over > 1e-3:
            problems.append(f"Does not fit the safe bed: {name} reaches {over:.1f} mm outside X {x_lo:g}-{x_hi:g}, Y {y_lo:g}-{y_hi:g}.")
        elif over + float(brim_mm) > 1e-3 and brim_mm > 0:
            problems.append(f"Brim does not fit the safe bed: {over + float(brim_mm):.1f} mm of the {brim_mm:g} mm brim of {name} is outside it.")
        if rec["in_exclusion"]:
            problems.append(f"Does not fit the safe bed: {name} lies in the printer's exclusion zone.")
    for i in range(len(footprints)):
        for k in range(i):
            if footprints[i].intersects(footprints[k]):
                problems.append(f"Parts overlap on the plate: {Path(records[k]['source']).name} and {Path(records[i]['source']).name}.")
    tower_xy = None
    if need_tower:
        tower_xy = _find_prime_tower_xy(footprints, bed_x=(x_lo, x_hi), bed_y=(y_lo, y_hi), exclusion_boxes=exclusion_boxes, brim_mm=brim_mm)
        if tower_xy is None:
            problems.append("No free spot for the prime tower on the safe bed.")
    return to_json_safe(
        {
            "out_dir": str(out_p),
            "bed_x_mm": [x_lo, x_hi],
            "bed_y_mm": [y_lo, y_hi],
            "placement": placement,
            "placements": records,
            "wipe_tower_xy": list(tower_xy) if tower_xy is not None else None,
            "problems": problems,
            "fits_safe_bed": not any(p.startswith("Does not fit") for p in problems),
        }
    )


_RE_X = re.compile(r"(?:^|\s)X(-?[\d.]+)")
_RE_Y = re.compile(r"(?:^|\s)Y(-?[\d.]+)")
_RE_Z = re.compile(r"(?:^|\s)Z(-?[\d.]+)")
_RE_E = re.compile(r"(?:^|\s)E(-?[\d.]+)")
_RE_I = re.compile(r"(?:^|\s)I(-?[\d.]+)")
_RE_J = re.compile(r"(?:^|\s)J(-?[\d.]+)")
_RE_TOOL = re.compile(r"^(T\d+)\b")


def _read_gcode_lines(path: Path) -> tuple[list[str], str]:
    if not path.is_file():
        raise FileNotFoundError(f"G-code / 3MF file not found: {path}")
    if path.suffix.lower() == ".3mf":
        with zipfile.ZipFile(path, "r") as zf:
            gfiles = sorted(n for n in zf.namelist() if n.lower().endswith(".gcode"))
            if not gfiles:
                raise ValueError(f"No .gcode found inside 3MF archive: {path}")
            return zf.read(gfiles[0]).decode("utf-8", errors="ignore").splitlines(), gfiles[0]
    return path.read_text(encoding="utf-8", errors="ignore").splitlines(), path.name


def audit_gcode(
    path_3mf_or_gcode: str | Path,
    exclusion_boxes: Sequence[tuple[float, float, float, float]] = H2C_EXCLUSION_BOXES,
    probe_points: Sequence[Sequence[float]] | None = None,
    probe_tool: str | None = "T0",
    probe_radius_mm: float = 0.6,
    probe_z_tol_mm: float = 0.25,
    layer_ranges: Sequence[Sequence[float]] = (),
) -> dict[str, Any]:
    """Audit sliced G-code (standalone `.gcode` or embedded inside a sliced `.3mf`).

    Checks:
    - XY extrusion bounds and moves inside printer exclusion zones (`moves_in_exclusion == 0`)
    - Layer count and observed layer heights (verifies variable-layer ranges actually sliced)
    - Per-tool extrusion move counts (`T0`, `T1`, ...)
    - Optional 3D `probe_points` (`[[x, y, z], ...]`) to verify a specific tool (e.g. `T0` PETG)
      actually extrudes at critical necks, sacrificial support teeth, or raised text.
    """
    src = Path(path_3mf_or_gcode)
    lines, gcode_member = _read_gcode_lines(src)

    need_probe = bool(probe_points)
    cur_x: float | None = None
    cur_y: float | None = None
    cur_z: float = 0.0
    cur_tool: str = "T0"
    rel_e = True
    prev_e = 0.0

    x_min = math.inf
    x_max = -math.inf
    y_min = math.inf
    y_max = -math.inf
    z_max = 0.0
    extrude_moves = 0
    tool_moves: dict[str, int] = {}
    moves_in_exclusion = 0
    layer_z_vals: list[float] = []
    seen_layer_z: set[float] = set()

    # Only collect dense XY points per layer when probe_points are requested
    probe_layers: dict[float, list[tuple[float, float]]] = {}
    probe_zs = [float(pt[2]) for pt in probe_points] if probe_points else []

    def _near_any_probe_z(z_val: float) -> bool:
        return any(abs(z_val - pz) <= float(probe_z_tol_mm) + 0.35 for pz in probe_zs)

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            if line.startswith("; Z_HEIGHT:"):
                try:
                    cur_z = float(line.split(":", 1)[1].strip())
                    rz = round(cur_z, 3)
                    if rz not in seen_layer_z:
                        seen_layer_z.add(rz)
                        layer_z_vals.append(rz)
                except ValueError:
                    pass
            continue

        m_tool = _RE_TOOL.match(line)
        if m_tool:
            cur_tool = m_tool.group(1)
            continue
        if line.startswith("M83"):
            rel_e = True
            continue
        if line.startswith("M82"):
            rel_e = False
            continue
        if line.startswith("G92"):
            me = _RE_E.search(line)
            if me:
                prev_e = float(me.group(1))
            continue

        code = line[:3]
        if code not in ("G0 ", "G1 ", "G2 ", "G3 ") and line not in ("G0", "G1"):
            continue

        mz = _RE_Z.search(line)
        if mz:
            cur_z = float(mz.group(1))
        mx = _RE_X.search(line)
        my = _RE_Y.search(line)
        me = _RE_E.search(line)

        nx = float(mx.group(1)) if mx else cur_x
        ny = float(my.group(1)) if my else cur_y

        is_extrude = False
        if me is not None:
            e_val = float(me.group(1))
            if rel_e:
                is_extrude = e_val > 0.0
            else:
                is_extrude = e_val > prev_e
                prev_e = e_val

        if is_extrude and (mx or my) and nx is not None and ny is not None:
            extrude_moves += 1
            tool_moves[cur_tool] = tool_moves.get(cur_tool, 0) + 1
            rz = round(cur_z, 3)
            if rz not in seen_layer_z:
                seen_layer_z.add(rz)
                layer_z_vals.append(rz)

            sx = cur_x if cur_x is not None else nx
            sy = cur_y if cur_y is not None else ny
            x_min = min(x_min, sx, nx)
            x_max = max(x_max, sx, nx)
            y_min = min(y_min, sy, ny)
            y_max = max(y_max, sy, ny)
            z_max = max(z_max, cur_z)

            for ex0, ey0, ex1, ey1 in exclusion_boxes:
                if (ex0 <= nx <= ex1 and ey0 <= ny <= ey1) or (ex0 <= sx <= ex1 and ey0 <= sy <= ey1):
                    moves_in_exclusion += 1
                    break

            if need_probe and (probe_tool is None or cur_tool == probe_tool) and _near_any_probe_z(cur_z):
                bucket = probe_layers.setdefault(round(cur_z, 2), [])
                if code in ("G2 ", "G3 "):
                    mi = _RE_I.search(line)
                    mj = _RE_J.search(line)
                    cx = sx + (float(mi.group(1)) if mi else 0.0)
                    cy = sy + (float(mj.group(1)) if mj else 0.0)
                    rr = math.hypot(sx - cx, sy - cy)
                    a0 = math.atan2(sy - cy, sx - cx)
                    a1 = math.atan2(ny - cy, nx - cx)
                    if code == "G3 ":
                        while a1 <= a0 + 1e-9:
                            a1 += 2.0 * math.pi
                    else:
                        while a1 >= a0 - 1e-9:
                            a1 -= 2.0 * math.pi
                    steps = max(4, min(200, int(abs(a1 - a0) * rr / 0.15)))
                    for a in np.linspace(a0, a1, steps):
                        bucket.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
                else:
                    dist = math.hypot(nx - sx, ny - sy)
                    steps = max(2, min(200, int(dist / 0.2) + 1))
                    for t in np.linspace(0.0, 1.0, steps):
                        bucket.append((sx + t * (nx - sx), sy + t * (ny - sy)))

        cur_x, cur_y = nx, ny

    layer_z_sorted = sorted(z for z in layer_z_vals if z > 0.0)
    layer_deltas = [round(layer_z_sorted[i + 1] - layer_z_sorted[i], 3) for i in range(len(layer_z_sorted) - 1)]
    layer_deltas = [d for d in layer_deltas if 0.01 <= d <= 1.0]
    unique_lh = sorted({round(d, 2) for d in layer_deltas})

    probe_summary: dict[str, Any] | None = None
    probes_ok = True
    if need_probe and probe_points:
        zk = np.array(sorted(probe_layers.keys()), dtype=np.float64)
        trees = {k: cKDTree(np.asarray(v, dtype=np.float64)) for k, v in probe_layers.items() if v}
        hits = 0
        misses: list[dict[str, Any]] = []
        dists: list[float] = []
        for idx, pt in enumerate(probe_points):
            px, py, pz = float(pt[0]), float(pt[1]), float(pt[2])
            if len(zk) == 0:
                best_d = float("inf")
                best_z = None
            else:
                cand_mask = np.abs(zk - pz) <= float(probe_z_tol_mm)
                cand_zs = zk[cand_mask] if np.any(cand_mask) else np.array([zk[int(np.argmin(np.abs(zk - pz)))]])
                best_d = float("inf")
                best_z = None
                for cz in cand_zs:
                    tr = trees.get(float(cz))
                    if tr is None:
                        continue
                    d_val, _ = tr.query([px, py])
                    if float(d_val) < best_d:
                        best_d = float(d_val)
                        best_z = float(cz)
            dists.append(best_d)
            if best_d <= float(probe_radius_mm):
                hits += 1
            else:
                misses.append(
                    {
                        "index": idx,
                        "point_mm": [round(px, 2), round(py, 2), round(pz, 2)],
                        "nearest_mm": round(best_d, 3) if math.isfinite(best_d) else None,
                        "checked_z": best_z,
                    }
                )
        probes_ok = hits == len(probe_points)
        finite_d = [d for d in dists if math.isfinite(d)]
        probe_summary = {
            "tool": probe_tool,
            "radius_mm": float(probe_radius_mm),
            "total": len(probe_points),
            "hits": hits,
            "misses": len(misses),
            "max_distance_mm": round(max(finite_d), 3) if finite_d else None,
            "median_distance_mm": round(float(np.median(finite_d)), 3) if finite_d else None,
            "missed_points": misses[:10],
            "passed": probes_ok,
        }

    extents = (
        {
            "x_min": round(x_min, 2),
            "x_max": round(x_max, 2),
            "y_min": round(y_min, 2),
            "y_max": round(y_max, 2),
            "z_max": round(z_max, 2),
        }
        if extrude_moves > 0
        else None
    )
    blocking: list[str] = []
    if extrude_moves == 0:
        blocking.append("The G-code extrudes nothing.")
    if moves_in_exclusion:
        blocking.append(f"{moves_in_exclusion} extrusion moves are inside the printer's exclusion zone.")
    if not probes_ok:
        blocking.append(f"{probe_summary['misses']} of {probe_summary['total']} probe points are not printed by {probe_tool}.")
    ranges = []
    for z0, z1, height in layer_ranges:
        zs = np.asarray([z for z in layer_z_sorted if float(z0) + 1e-6 < z <= float(z1) + 1e-6])
        steps = np.diff(zs)
        share = float(np.mean(np.abs(steps - float(height)) < 0.011)) if len(steps) else 0.0
        ranges.append({"min_z": float(z0), "max_z": float(z1), "wanted_mm": float(height), "layers": int(len(zs)), "share_at_height": round(share, 3)})
        if share < 0.8:
            blocking.append(f"Layers between Z {z0:g} and {z1:g} are not {height:g} mm high as asked ({share:.0%} of {len(zs)} are).")

    rep = to_json_safe(
        {
            "path": str(src),
            "gcode_member": gcode_member,
            "extrude_moves": extrude_moves,
            "tool_moves": tool_moves,
            "layer_count": len(layer_z_sorted),
            "observed_layer_heights_mm": unique_lh,
            "extrusion_extents_mm": extents,
            "moves_in_exclusion": moves_in_exclusion,
            "probe_audit": probe_summary,
            **({"layer_ranges": ranges} if ranges else {}),
        }
    )
    return set_verdict(rep, blocking)


# ---------------------------------------------------------------------------
# Profiles and support strategies
# ---------------------------------------------------------------------------

PROFILE_DIR = Path(__file__).resolve().parent / "profiles" / "h2c"
SYSTEM_FILAMENTS = Path("/Applications/BambuStudio.app/Contents/Resources/profiles/BBL/filament")
H2C_PRINTER = "Bambu Lab H2C 0.4 nozzle"
_BUNDLED_FILAMENTS = {"PETG": "petg.json", "PLA": "pla.json"}

# Gaps from the user's working Magnum plate (PETG part, PETG interface, 2026-12-08). The Z gap there was one layer.
SAME_MATERIAL_SUPPORT = {
    "support_type": "tree(auto)",
    "support_style": "default",
    "support_object_xy_distance": "0.35",
    "support_interface_spacing": "0.5",
    "support_bottom_interface_spacing": "0.5",
    "support_interface_top_layers": "2",
    "support_interface_bottom_layers": "2",
    "support_interface_pattern": "auto",
    "support_base_pattern_spacing": "2.5",
}


def _flatten_system_profile(name: str, folder: Path) -> dict[str, Any]:
    src = folder / f"{name}.json"
    if not src.is_file():
        raise ValueError(f"Bambu Studio has no system profile {name!r} in {folder}.")
    own = json.loads(src.read_text(encoding="utf-8"))
    out: dict[str, Any] = {}
    for parent in [own.get("inherits"), *(own.get("include") or [])]:
        if parent:
            out.update(_flatten_system_profile(parent, folder))
    out.update({k: v for k, v in own.items() if k not in ("inherits", "include")})
    return out


def filament_profile(material: str, cfg_dir: str | Path | None = None, system_dir: str | Path = SYSTEM_FILAMENTS) -> dict[str, Any]:
    """The H2C filament profile for a material, or an error that lists what exists. Nothing falls back to PETG.

    PETG and PLA are bundled. Other materials come from Bambu Studio's own system profiles, by type ("PPS-CF",
    "ASA") or by product name ("Bambu PETG HF").
    """
    wanted = " ".join(str(material or "").split())
    if not wanted:
        raise ValueError("No material given. Say what the part is printed in.")
    if wanted.upper() in _BUNDLED_FILAMENTS:
        src = Path(cfg_dir or PROFILE_DIR) / _BUNDLED_FILAMENTS[wanted.upper()]
        return json.loads(src.read_text(encoding="utf-8"))
    folder = Path(system_dir)
    by_name = {p.stem.casefold(): p.stem for p in folder.glob("*@BBL H2C*.json")} if folder.is_dir() else {}
    for brand in ("", "Bambu ", "Generic "):
        for suffix in (" @BBL H2C 0.4 nozzle", " @BBL H2C"):
            name = by_name.get(f"{brand}{wanted}{suffix}".casefold())
            if name is None:
                continue
            prof = _flatten_system_profile(name, folder)
            if H2C_PRINTER in (prof.get("compatible_printers") or []):
                prof.update(filament_settings_id=[name], name=name)
                prof["from"] = "system"
                return prof
    known = sorted({re.sub(r"^(Bambu|Generic) ", "", s).split(" @")[0] for s in by_name.values()})
    raise ValueError(f"No H2C 0.4 mm profile for material {material!r}. Available: {', '.join(sorted({*_BUNDLED_FILAMENTS, *known}))}.")


def support_setup(strategy: str | None, part_type: str, layer_height: float) -> tuple[list[str], dict[str, str]]:
    """Filament types to load (the part first) and the process settings for an explicitly chosen support strategy."""
    if strategy not in SUPPORT_STRATEGIES:
        raise ValueError(f"Choose a support strategy, there is no default: {', '.join(SUPPORT_STRATEGIES)}. Got {strategy!r}. The print log (print_log) says what worked.")
    if strategy == "none":
        return [part_type], {"enable_support": "0"}
    body, face = {
        "all_petg": ("PETG", "PETG"),
        "petg_body_pla_interface": ("PETG", "PLA"),
        "all_pla": ("PLA", "PLA"),
        "same_as_part": (part_type, part_type),
    }[strategy]
    if strategy != "same_as_part" and part_type not in ("PETG", "PLA"):
        raise ValueError(f"Support strategy {strategy!r} is for PETG and PLA parts. For {part_type} choose same_as_part or none.")
    types = list(dict.fromkeys([part_type, body, face]))
    proc = {
        "enable_support": "1",
        # 0 = the part's own filament, as in the user's plate
        "support_filament": "0" if body == part_type and face == part_type else str(types.index(body) + 1),
        "support_interface_filament": "0" if face == part_type and body == part_type else str(types.index(face) + 1),
        "support_on_build_plate_only": "0",
    }
    if face == part_type:
        gap = f"{float(layer_height):g}"
        proc.update(SAME_MATERIAL_SUPPORT, support_top_z_distance=gap, support_bottom_z_distance=gap)
    return types, proc


def slice_verdict(hard: Sequence[str], soft: Sequence[str], accepted: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """One verdict for a slice. Every warning blocks unless it was accepted, by quoting it, with a written reason.

    `hard` problems (slicer error, wrong material, exclusion zone) cannot be accepted.
    """
    blocking = list(hard)
    warnings: list[str] = []
    taken: list[dict[str, str]] = []
    used: set[int] = set()
    for a in accepted:
        if len(str(a.get("match") or "").strip()) < 8 or not str(a.get("reason") or "").strip():
            raise ValueError("An accepted warning needs match (8 characters or more of its text) and a reason.")
    for text in soft:
        hit = next((i for i, a in enumerate(accepted) if str(a["match"]).strip().casefold() in text.casefold()), None)
        if hit is None:
            blocking.append(f"Not accepted: {text}")
        else:
            used.add(hit)
            taken.append({"warning": text, "reason": str(accepted[hit]["reason"])})
            warnings.append(f"{text} (accepted: {accepted[hit]['reason']})")
    warnings += [f"Accepted warning {a['match']!r} did not occur; remove it from the spec." for i, a in enumerate(accepted) if i not in used]
    return set_verdict({"accepted_warnings": taken}, blocking, warnings)


def _warning_lines(result: Mapping[str, Any], plate: Mapping[str, Any] | None) -> list[str]:
    lines: list[str] = []
    for pl in result.get("sliced_plates") or []:
        w = pl.get("warning_message") or []
        lines += [x.strip() for item in (w if isinstance(w, list) else [w]) for x in str(item).splitlines() if x.strip()]
    lines += [w.strip() for w in (plate or {}).get("slicer_warnings", []) if w.strip()]
    return list(dict.fromkeys(lines))


# ---------------------------------------------------------------------------
# Slicing
# ---------------------------------------------------------------------------


def _with_layer_ranges(project: Path, dst: Path, ranges: Sequence[Sequence[float]], n_objects: int) -> None:
    """Copy a sliced project without its G-code and add height ranges, which the CLI applies on the next slice.

    The CLI ignores Metadata/layer_heights_profile.txt; only layer_config_ranges.xml works.
    """
    body = "".join(
        f'  <range min_z="{z0:g}" max_z="{z1:g}">\n   <option opt_key="extruder">0</option>\n   <option opt_key="layer_height">{h:g}</option>\n  </range>\n'
        for z0, z1, h in ranges
    )
    xml = '<?xml version="1.0" encoding="utf-8"?>\n<objects>\n' + "".join(f' <object id="{i}">\n{body} </object>\n' for i in range(1, n_objects + 1)) + "</objects>\n"
    with zipfile.ZipFile(project) as zi, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for it in zi.infolist():
            if not it.filename.endswith((".gcode", ".gcode.md5")):
                zo.writestr(it, zi.read(it.filename))
        zo.writestr("Metadata/layer_config_ranges.xml", xml)


def slice_bambu_plate(
    mesh_paths: Sequence[str | Path],
    out_3mf: str | Path,
    material: str,
    support_strategy: str | None,
    layer_height: float | None = None,
    nozzle: str = "both",
    placement: str = "auto",
    rotate_deg: Sequence[float] | None = None,
    brim_mm: float = 10.0,
    layer_ranges: Sequence[Sequence[float]] = (),
    process_overrides: Mapping[str, Any] | None = None,
    accepted_warnings: Sequence[Mapping[str, Any]] = (),
    color: str | None = None,
    bare: bool = False,
    template_3mf: str | Path | None = None,
    cfg_dir: str | Path | None = None,
    work_dir: str | Path | None = None,
    bambu_bin: str = DEFAULT_BAMBU_BIN,
) -> dict[str, Any]:
    """Place meshes on an H2C plate, slice headlessly, read the plate back and audit its G-code.

    `out_3mf` is replaced only by a plate that passed; after a failure an older plate is renamed to `.stale` and
    the rejected one is kept in `work_dir` (when given). `bare` slices the part alone, without supports, brim or
    tower, to weigh it. `template_3mf` carries over process settings from a plate saved in the app.
    """
    bs_path = Path(bambu_bin)
    if not bs_path.is_file():
        raise FileNotFoundError(f"BambuStudio binary not found at: {bs_path}")
    cfg = Path(cfg_dir).expanduser().resolve() if cfg_dir is not None else PROFILE_DIR
    for req in ("mach.json", "proc_base.json"):
        if not (cfg / req).is_file():
            raise FileNotFoundError(f"Missing Bambu config file in {cfg}: {req}")
    if nozzle not in ("both", "left"):
        raise ValueError(f"nozzle must be both or left, got {nozzle!r}")

    proc = json.loads((cfg / "proc_base.json").read_text(encoding="utf-8"))
    if template_3mf is not None:
        with zipfile.ZipFile(template_3mf) as zf:
            user_cfg = json.loads(zf.read("Metadata/project_settings.config"))
        skip = {"inherits", "name", "from", "version", "setting_id", "print_settings_id"}
        proc.update({k: v for k, v in user_cfg.items() if k in proc and k not in skip})
    if layer_height is not None:
        proc["layer_height"] = f"{float(layer_height):g}"
    part = filament_profile(material, cfg)
    part_type = part["filament_type"][0]
    strategy = "none" if bare else support_strategy
    types, support = support_setup(strategy, part_type, float(proc["layer_height"]))
    proc.update(support)
    filaments = [part, *(filament_profile(t, cfg) for t in types[1:])]
    if nozzle == "left":
        if len(filaments) > 1:
            raise ValueError(f"The left nozzle alone prints one material, but support strategy {strategy!r} needs {' and '.join(types)}.")
        proc.update(filament_map=["1"], filament_map_mode="Manual")
    if bare:
        brim_mm = 0.0
    if len(filaments) == 1:
        proc["enable_prime_tower"] = "0"
    else:
        proc.update(enable_prime_tower="1", prime_tower_width="20")
    proc.update({"brim_type": "no_brim"} if brim_mm <= 0 else {"brim_width": f"{float(brim_mm):g}"})
    if process_overrides:
        unknown = sorted(set(process_overrides) - set(proc) - {"filament_map", "filament_map_mode", "wall_sequence"})
        if unknown:
            raise ValueError(f"Unknown process settings: {', '.join(unknown)}")
        proc.update({k: v if isinstance(v, (str, list)) else str(v) for k, v in process_overrides.items()})

    out_target = Path(out_3mf)
    own_work = work_dir is None
    wdir = Path(tempfile.mkdtemp(prefix="meshkit_slice_")) if own_work else Path(work_dir).expanduser().resolve()
    wdir.mkdir(parents=True, exist_ok=True)
    try:
        with staged_outputs([out_target]) as staged:
            bed = LEFT_BED if nozzle == "left" else SHARED_BED
            shutil.rmtree(wdir / "placed", ignore_errors=True)
            layout = place_on_h2c_plate(
                mesh_paths, wdir / "placed", brim_mm=brim_mm, bed_x=bed[0], bed_y=bed[1], placement=placement, rotate_deg=rotate_deg,
                need_tower=len(filaments) > 1,
            )  # fmt: skip
            if layout["wipe_tower_xy"] is not None:
                proc["wipe_tower_x"] = [f"{layout['wipe_tower_xy'][0]:.1f}"]
                proc["wipe_tower_y"] = [f"{layout['wipe_tower_xy'][1]:.1f}"]
            (wdir / "proc.json").write_text(json.dumps(proc, indent=2), encoding="utf-8")
            fil_paths = []
            for i, f in enumerate(filaments):
                if color and i == 0:
                    f["filament_colour"] = [str(color)]
                fil_paths.append(wdir / f"filament_{i + 1}.json")
                fil_paths[-1].write_text(json.dumps(f, indent=2), encoding="utf-8")

            def run(inputs: Sequence[str | Path], folder: Path) -> tuple[int, dict[str, Any], Path]:
                # A fresh folder each time: an old result.json or plate must never be read as this run's.
                shutil.rmtree(folder, ignore_errors=True)
                folder.mkdir(parents=True)
                _ensure_bambu_headless_prefs_macos()
                cmd = [str(bs_path), "--debug", "2", "--allow-mix-temp", "--load-settings", f"{cfg / 'mach.json'};{wdir / 'proc.json'}",
                       "--load-filaments", ";".join(map(str, fil_paths)), "--arrange", "0", "--slice", "0", "--outputdir", str(folder),
                       "--export-3mf", out_target.name, *map(str, inputs)]  # fmt: skip
                res = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=folder)
                (folder / "bambu.log").write_text(res.stdout + "\n" + res.stderr, encoding="utf-8")
                rj = folder / "result.json"
                return res.returncode, json.loads(rj.read_text(encoding="utf-8")) if rj.is_file() else {}, folder / out_target.name

            code, result, made = run([r["exported_stl"] for r in layout["placements"]], wdir / "slice")
            if layer_ranges and made.is_file():
                project = wdir / "with_ranges.3mf"
                _with_layer_ranges(made, project, layer_ranges, len(layout["placements"]))
                code, result, made = run([project], wdir / "slice_ranges")

            hard: list[str] = []
            plate = audit = None
            if code != 0 or result.get("return_code", 0) != 0:
                hard.append(f"Bambu Studio failed (exit {code}): {result.get('error_string') or (made.parent / 'bambu.log').read_text(encoding='utf-8').strip()[-300:]}")
            if not made.is_file():
                hard.append("Bambu Studio wrote no plate.")
            else:
                _stamp_different_settings(made, proc)
                stamp_sources(made, mesh_paths)
                plate = read_plate(made)
                try:
                    audit = audit_gcode(made, layer_ranges=layer_ranges)
                    hard += audit["blocking"]
                except ValueError as exc:
                    hard.append(str(exc))
                hard += _settings_mismatch(plate, types, strategy, nozzle)
            soft = [*layout["problems"], *_warning_lines(result, plate)]
            verdict = slice_verdict(hard, soft, accepted_warnings)
            if bare:  # weighed, never printed: what the slicer says about printing it without supports does not matter
                verdict = set_verdict({"accepted_warnings": []}, hard, soft)
            if plate is not None:
                shutil.copy2(made, staged.path(out_target))
                if verdict["passed"]:
                    staged.commit()
        rep = {
            "out_3mf": str(out_target) if verdict["passed"] else None,
            "rejected_3mf": str(made) if plate is not None and not verdict["passed"] and not own_work else None,
            "old_plate_renamed": staged.stale or None,
            "returncode": code,
            "error_string": result.get("error_string"),
            "material": part_type,
            "filament_profiles": [f["name"] for f in filaments],
            "support_strategy": strategy,
            "nozzles_used": plate["nozzles_used"] if plate else None,
            "time_h": plate["hours"] if plate else None,
            "used": plate["used"] if plate else [],
            "layout": {k: v for k, v in layout.items() if k != "out_dir"},
            "gcode_audit": audit,
            **verdict,
        }
        return to_json_safe(rep)
    finally:
        if own_work:
            shutil.rmtree(wdir, ignore_errors=True)


def _stamp_different_settings(plate_3mf: Path, proc: Mapping[str, Any]) -> None:
    """Record process overrides in different_settings_to_system[0] so Bambu Studio GUI preserves them on open."""
    sys_proc_dir = Path("/Applications/BambuStudio.app/Contents/Resources/profiles/BBL/process")
    with zipfile.ZipFile(plate_3mf, "r") as zin:
        if "Metadata/project_settings.config" not in zin.namelist():
            return
        cfg = json.loads(zin.read("Metadata/project_settings.config"))
        preset = cfg.get("print_settings_id")
        if not preset or not sys_proc_dir.is_dir():
            return
        try:
            sys_cfg = _flatten_system_profile(str(preset), sys_proc_dir)
        except Exception:
            return
        skip = {
            "name", "from", "inherits", "version", "setting_id", "print_settings_id",
            "filament_map", "filament_map_mode", "different_settings_to_system", "compatible_printers",
        }
        def _norm(v: Any) -> str:
            if isinstance(v, list):
                return str(v[0]) if v else ""
            return str(v)
        diff = sorted(
            k for k in proc
            if k not in skip and k in cfg and (k not in sys_cfg or _norm(cfg[k]) != _norm(sys_cfg[k]))
        )
        if not diff:
            return
        ds = list(cfg.get("different_settings_to_system") or ["", "", ""])
        if not ds:
            ds = ["", "", ""]
        existing = [x for x in str(ds[0]).split(";") if x]
        ds[0] = ";".join(sorted(set(existing) | set(diff)))
        cfg["different_settings_to_system"] = ds
        new_bytes = json.dumps(cfg, indent=4).encode("utf-8")
        tmp = plate_3mf.with_suffix(".tmp.3mf")
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "Metadata/project_settings.config":
                    zout.writestr(item, new_bytes)
                else:
                    zout.writestr(item, zin.read(item.filename))
    tmp.replace(plate_3mf)


def _settings_mismatch(plate: Mapping[str, Any], types: Sequence[str], strategy: str, nozzle: str) -> list[str]:
    """Compare what was asked with what the finished plate says."""
    out = []
    got = [f["type"] for f in plate["filaments"]][: len(types)]
    if got != list(types):
        out.append(f"The plate is set up for {got}, not {list(types)}.")
    actual = plate["materials"]["support_strategy"]
    same = {"all_petg": "PETG", "all_pla": "PLA"}.get(strategy)
    if actual != strategy and not (strategy == "same_as_part" and actual in ("all_petg", "all_pla")) and not (same == types[0] and actual == "same_as_part"):
        out.append(f"The plate uses support strategy {actual!r}, not {strategy!r}.")
    if strategy == "none" and plate["support_used"]:
        out.append("The plate contains supports although none were asked for.")
    if nozzle == "left" and plate["sliced"] and plate["nozzles_used"] != ["left"]:
        out.append(f"The plate uses nozzles {plate['nozzles_used']}, not the left one alone.")
    return out
