# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sacrificial support fence: posts on a bed flange that hold a part by small breakaway teeth on hidden surfaces.

The part is turned into its print pose and lifted. Teeth may only touch the regions the spec allows. Each tooth sits on
a post; near posts are joined by walls; one flange ties everything together on the bed. The result is the part with
its fence, already in print pose, so it is sliced with `pose_from_spec=false`.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import igl
import manifold3d
import numpy as np
from scipy.sparse.csgraph import minimum_spanning_tree
from scipy.spatial import cKDTree
import trimesh

from meshkit.cad_ops import to_manifold, to_trimesh
from meshkit.evidence import set_verdict, staged_outputs, stamp_sources
from meshkit.io_utils import load_trimesh, to_json_safe
from meshkit.mesh_checks import strict_mesh_qa

# Sizes from the two fences that were built by hand before (Magnum v7, Derbi center cover).
DEFAULTS = {"pitch_mm": 7.0, "neck_mm": 1.2, "embed_mm": 0.8, "gap_mm": 1.2, "clearance_mm": 0.6, "lift_mm": 3.0, "flange_mm": 1.2}
POST_R = 1.25
WALL_R = 0.8
FLANGE_REACH = 4.0
MAX_GAP = 5.0

# Assumptions of the strength estimate. None of these was measured on a print here.
NECK_STRENGTH_MPA = 15.0
BED_ADHESION_MPA = 0.05
SIDE_FORCE_N = 5.0


FACING_DEG = 30.0


class Allowed:
    """The hidden surfaces teeth may touch: inside a region box and facing within 30 degrees of `facing`, in model coordinates."""

    def __init__(self, regions: Sequence[Mapping[str, Any]], to_model: np.ndarray) -> None:
        self.regions = regions
        self.to_model = to_model

    def which(self, pts: np.ndarray, normals: np.ndarray, tol: float = 0.0) -> np.ndarray:
        """Index of the region each print-pose point belongs to, -1 for none."""
        q = trimesh.transform_points(pts, self.to_model)
        n = normals @ self.to_model[:3, :3].T
        out = np.full(len(pts), -1)
        for i, r in enumerate(self.regions):
            lo, hi, f = (np.asarray(v, float) for v in (r["region"][:3], r["region"][3:], r["facing"]))
            inside = np.all((q >= lo - tol) & (q <= hi + tol), axis=1) & (n @ (f / np.linalg.norm(f)) > math.cos(math.radians(FACING_DEG)))
            out[(out < 0) & inside] = i
        return out

    def surface_near(self, part: trimesh.Trimesh, margin: float = 2.0) -> tuple[np.ndarray, np.ndarray]:
        """Evenly spread points and normals on all of the part's surface in and around the regions."""
        m = part.copy()
        m.apply_transform(self.to_model)
        tri = m.triangles
        pts, nrm = [], []
        for r in self.regions:
            lo, hi = np.asarray(r["region"][:3], float) - margin, np.asarray(r["region"][3:], float) + margin
            faces = np.flatnonzero(np.all((tri.max(axis=1) >= lo) & (tri.min(axis=1) <= hi), axis=1))
            if not len(faces):
                continue
            # Large flat triangles are split first, so that only the part near the region is sampled.
            v, f, src = trimesh.remesh.subdivide_to_size(m.vertices, m.faces[faces], max_edge=4.0, return_index=True)
            c = v[f].mean(axis=1)
            keep = np.all((c >= lo - 2) & (c <= hi + 2), axis=1)
            if not keep.any():
                continue
            sub = trimesh.Trimesh(v, f[keep], process=False)
            q, k = trimesh.sample.sample_surface(sub, int(np.clip(sub.area / 0.1, 500, 150000)), seed=1)
            pts.append(q)
            nrm.append(m.face_normals[faces[src[keep][k]]])
        if not pts:
            return np.empty((0, 3)), np.empty((0, 3))
        back = np.linalg.inv(self.to_model)
        return trimesh.transform_points(np.vstack(pts), back), np.vstack(nrm) @ back[:3, :3].T


class _Tree:
    """One libigl AABB tree per mesh, reused for every distance and ray query (dense scans have 1M+ faces)."""

    def __init__(self, mesh: trimesh.Trimesh) -> None:
        self.V = np.ascontiguousarray(mesh.vertices, dtype=np.float64)
        self.F = np.ascontiguousarray(mesh.faces, dtype=np.int64)
        self.tree = igl.AABB()
        self.tree.init(self.V, self.F)

    def distance(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        sq, face, _ = self.tree.squared_distance(self.V, self.F, np.ascontiguousarray(np.atleast_2d(pts), dtype=np.float64))
        return np.sqrt(sq), np.asarray(face)

    def hits_below(self, p: np.ndarray) -> bool:
        fid, t, _ = self.tree.intersect_ray_first(self.V, self.F, p[None].astype(np.float64), np.array([[0.0, 0.0, -1.0]]))
        return bool(fid[0] >= 0 and np.isfinite(t[0]) and t[0] > 0)


_LAST: list[tuple[trimesh.Trimesh, _Tree]] = []


def _tree(mesh: trimesh.Trimesh) -> _Tree:
    if not _LAST or _LAST[0][0] is not mesh:
        _LAST[:] = [(mesh, _Tree(mesh))]
    return _LAST[0][1]


def _distance(mesh: trimesh.Trimesh, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return _tree(mesh).distance(pts)


def _cylinder(a: np.ndarray, b: np.ndarray, ra: float, rb: float, n: int = 24) -> manifold3d.Manifold:
    d = b - a
    length = float(np.linalg.norm(d))
    z = d / length
    x = np.cross([0.0, 1.0, 0.0] if abs(z[1]) < 0.9 else [1.0, 0.0, 0.0], z)
    x /= np.linalg.norm(x)
    frame = np.column_stack([x, np.cross(z, x), z, a])
    return manifold3d.Manifold.cylinder(length, ra, rb, n).transform(frame)


def _upright(xy: np.ndarray, top_z: float, r: float, n: int, z0: float = 0.4) -> manifold3d.Manifold:
    return manifold3d.Manifold.cylinder(top_z - z0, r, r, n).translate([xy[0], xy[1], z0])


def _tooth(contact: np.ndarray, post_top: np.ndarray, neck_r: float, embed: float) -> manifold3d.Manifold:
    """Neck of constant width through the surface, so the break is always at the same size, then a cone to the post."""
    d = (post_top - contact) / np.linalg.norm(post_top - contact)
    # The cone starts inside the post, never flush with its top.
    return _cylinder(contact - embed * d, contact + 0.3 * d, neck_r, neck_r) + _cylinder(contact + 0.2 * d, post_top + 0.2 * d, neck_r * 0.98, POST_R * 0.8)


def _post_top(part: trimesh.Trimesh, c: np.ndarray, n: np.ndarray, p: Mapping[str, float]) -> np.ndarray | None:
    """Where a post for contact `c` can end. The tooth stands square on the surface, so its break-off mark is a small disc."""
    d = np.array([n[0], n[1], min(n[2], 0.0)])
    d /= np.linalg.norm(d)
    ring = np.array([[math.cos(a), math.sin(a), 0.0] for a in np.linspace(0, 2 * math.pi, 12, endpoint=False)]) * POST_R
    for gap in np.arange(p["gap_mm"], MAX_GAP, 0.3):
        top = c + gap * d
        high = _post_height(c, top)
        if top[2] < p["flange_mm"] + 0.5 or _tree(part).hits_below(top):
            return None  # no room above the flange (raise lift_mm), or the part itself is below
        z = np.linspace(0.0, high, max(2, int(high / 0.5)))
        shell = (top * [1, 1, 0] + ring)[:, None, :] + z[None, :, None] * np.array([0.0, 0.0, 1.0])
        if _distance(part, shell.reshape(-1, 3))[0].min() > p["clearance_mm"] + 0.1:
            return top
    return None


def _post_height(contact: np.ndarray, top: np.ndarray) -> float:
    """A sideways tooth needs the post to reach above its axis."""
    d = (top - contact) / np.linalg.norm(top - contact)
    return float(top[2] + POST_R * math.hypot(d[0], d[1]))


def _footprint_allowed(part: trimesh.Trimesh, allowed: Allowed, c: np.ndarray, n: np.ndarray, r: float) -> bool:
    """Every surface point around the neck, projected onto the part, lies on an allowed surface."""
    u = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
    u /= np.linalg.norm(u)
    v = np.cross(n, u)
    ang = np.linspace(0, 2 * np.pi, 16, endpoint=False)
    ring = c + r * (np.outer(np.cos(ang), u) + np.outer(np.sin(ang), v))
    t = _tree(part)
    _, face = t.distance(ring)
    sq, _, closest = t.tree.squared_distance(t.V, t.F, ring)
    return bool(np.all(allowed.which(closest, part.face_normals[face], tol=0.02) >= 0))


def _find_posts(part: trimesh.Trimesh, allowed: Allowed, p: Mapping[str, float]) -> list[dict[str, Any]]:
    """Contact points with room for a tooth and a post down to the bed, lowest first, `pitch_mm` apart."""
    pts, nrm = allowed.surface_near(part)
    if not len(pts):
        return []
    region = allowed.which(pts, nrm)
    ok = (region >= 0) & (nrm[:, 2] < 0.5)
    if (region < 0).any():  # keep the whole neck on the allowed surface
        ok &= cKDTree(pts[region < 0]).query(pts)[0] > p["neck_mm"] / 2 + 0.3
    chosen: list[dict[str, Any]] = []
    for i in np.flatnonzero(ok)[np.argsort(pts[ok, 2], kind="stable")]:
        if chosen and min(np.linalg.norm(pts[i] - q["contact"]) for q in chosen) < p["pitch_mm"]:
            continue
        if not _footprint_allowed(part, allowed, pts[i], nrm[i], p["neck_mm"] / 2 + 0.25):
            continue
        top = _post_top(part, pts[i], nrm[i], p)
        if top is not None:
            chosen.append({"contact": pts[i], "top": top, "region": int(region[i])})
    return chosen


def _wall(part: trimesh.Trimesh, a: np.ndarray, b: np.ndarray, clearance: float) -> manifold3d.Manifold | None:
    """A wall between two posts, lowered until it clears the part; None when there is no room for a useful one."""
    apart = float(np.linalg.norm((a - b)[:2]))
    if apart < 2 * POST_R:
        return None  # the posts already overlap
    for share in (1.0, 0.75, 0.5, 0.3):
        za, zb = a[2] * share - 0.4, b[2] * share - 0.4
        za, zb = min(za, zb + apart), min(zb, za + apart)  # no steeper than 45 degrees
        if min(za, zb) < 1.5:
            return None
        n = max(2, int(apart / 0.5))
        t = np.linspace(0, 1, n)[:, None]
        tops = np.hstack([a[:2] * (1 - t) + b[:2] * t, za * (1 - t) + zb * t])
        levels = [np.hstack([tops[:, :2], tops[:, 2:] * f]) for f in np.linspace(0.05, 1, 12)]
        if _distance(part, np.vstack(levels))[0].min() > WALL_R + clearance + 0.1:
            posts = [_upright(q[:2], z, WALL_R, 16) for q, z in ((a, za), (b, zb))]
            return manifold3d.Manifold.batch_hull(posts)
    return None


def _links(tops: np.ndarray) -> list[tuple[int, int]]:
    if len(tops) < 2:
        return []
    d = np.linalg.norm(tops[:, None, :2] - tops[None, :, :2], axis=2)
    tree = minimum_spanning_tree(d + 1e-6).tocoo()
    return [(int(i), int(j)) for i, j in zip(tree.row, tree.col, strict=False)]


def check_fence(
    part: trimesh.Trimesh, allowed: Allowed, body: manifold3d.Manifold, teeth: Sequence[manifold3d.Manifold], clearance_mm: float
) -> tuple[list[str], dict[str, Any]]:
    """Blocking problems of a fence in print pose, measured on the real solids: loose pieces, contacts, clearance."""
    solid = to_manifold(part)
    blocking: list[str] = []
    gap = float(body.min_gap(solid, clearance_mm + 1.0))
    if gap < clearance_mm:
        blocking.append(f"The fence comes within {gap:.2f} mm of the part; {clearance_mm:g} mm is needed so that it does not fuse.")

    misses = outside = 0
    where: list[list[float]] = []
    touching = []
    for t in teeth:
        contact = t ^ solid
        touching.append(contact.volume() > 1e-3)
        if not touching[-1]:
            misses += 1
            continue
        v = to_trimesh(contact, process=False).vertices
        dist, face = _distance(part, v)
        bad = (dist < 1e-3) & (allowed.which(v, part.face_normals[face], tol=0.02) < 0)
        if bad.any():
            outside += 1
            where.append(np.round(v[bad].mean(axis=0), 1).tolist())
    if misses:
        blocking.append(f"{misses} teeth do not reach the part.")
    if outside:
        blocking.append(f"{outside} teeth touch or pierce a surface outside the allowed regions, in print pose at {where[:5]}.")

    loose = 0
    pieces = manifold3d.Manifold.batch_boolean([body, *teeth], manifold3d.OpType.Add).decompose()
    for piece in pieces:
        if (piece ^ solid).volume() <= 1e-3:
            loose += 1
    if loose:
        blocking.append(f"{loose} of {len(pieces)} fence pieces have no tooth, so they hold nothing and can come loose.")
    return blocking, {"min_clearance_mm": round(gap, 3), "pieces": len(pieces), "pieces_without_teeth": loose, "teeth_off_allowed_surface": outside}


def estimate_hold(part: trimesh.Trimesh, contacts: np.ndarray, neck_mm: float, flange: manifold3d.CrossSection) -> dict[str, Any]:
    """A rough estimate of what the fence alone withstands when the nozzle pushes the part sideways at its top."""
    area = math.pi * (neck_mm / 2) ** 2
    top = float(part.bounds[1, 2])
    mid = contacts.mean(axis=0)
    r = contacts - mid
    footprint = np.vstack(flange.hull().to_polygons())
    flange_area = float(flange.area())
    weight = float(part.volume) * 1.27e-6 * 9.81
    worst_neck = worst_bed = math.inf
    for ang in np.radians(np.arange(0, 360, 15)):
        u = np.array([math.cos(ang), math.sin(ang)])
        lever = top - mid[2]
        # Distance of each neck from the tilting axis, which is horizontal and at right angles to the push.
        arm = np.hypot(r[:, :2] @ u, r[:, 2])
        # A single neck, or necks on that axis, still resist with their own bending section.
        inertia = float(np.sum(area * arm**2)) + len(contacts) * math.pi * (neck_mm / 2) ** 4 / 4
        stress = 1.0 / (len(contacts) * area) + lever * (float(arm.max()) + neck_mm / 2) / inertia  # MPa per N
        worst_neck = min(worst_neck, NECK_STRENGTH_MPA / stress)
        half = float((footprint @ u).max() - part.center_mass[:2] @ u)
        base = float(np.ptp(footprint @ u)) / 2
        worst_bed = min(worst_bed, (max(0.0, weight * half) + BED_ADHESION_MPA * flange_area * base) / top)
    return {
        "note": "Estimate, not a measurement. It ignores slicer supports, which add to it.",
        "side_force_at_top_before_teeth_break_N": round(worst_neck, 1),
        "side_force_at_top_before_it_tips_N": round(worst_bed, 1),
        "compared_with_N": SIDE_FORCE_N,
        "assumptions": {
            "neck_strength_MPa": NECK_STRENGTH_MPA,
            "bed_adhesion_MPa": BED_ADHESION_MPA,
            "nozzle_side_force_N": SIDE_FORCE_N,
            "posts_and_flange": "stiff compared with the necks",
        },
        "centre_of_mass_over_flange": bool(_inside(footprint, part.center_mass[:2])),
    }


def _inside(poly: np.ndarray, p: np.ndarray) -> bool:
    a, b = poly, np.roll(poly, -1, axis=0)
    cross = (b[:, 0] - a[:, 0]) * (p[1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (p[0] - a[:, 0])
    return bool(np.all(cross >= -1e-9) or np.all(cross <= 1e-9))


def add_support_fence(
    path: str | Path, out_path: str | Path, fence: Mapping[str, Any], rotate_deg: Sequence[float] | None = None, expected_bodies: int = 1
) -> dict[str, Any]:
    """Build the fence, check it on the real solids, and write part plus fence in print pose as one 3MF."""
    if Path(out_path).suffix.lower() != ".3mf":
        raise ValueError("out_path must be a .3mf: the file carries the hash of the mesh it was made from.")
    p = {**DEFAULTS, **{k: float(v) for k, v in fence.items() if k in DEFAULTS}}
    part = load_trimesh(path, process=False, merge_vertices=True)
    pose = trimesh.transformations.euler_matrix(*np.radians(rotate_deg or (0, 0, 0)), "sxyz")
    for r in fence["regions"]:
        one = Allowed([r], np.eye(4))
        if not (one.which(*one.surface_near(part)) >= 0).any():
            raise ValueError(f"Fence region {r['name']!r} holds no surface facing {r['facing']}. Regions are in model coordinates, not in print pose.")
    b = trimesh.transform_points(part.bounding_box.vertices if np.allclose(pose, np.eye(4)) else part.vertices, pose)
    pose[:3, 3] = [-(b[:, 0].min() + b[:, 0].max()) / 2, -(b[:, 1].min() + b[:, 1].max()) / 2, p["lift_mm"] - b[:, 2].min()]
    part.apply_transform(pose)
    allowed = Allowed(fence["regions"], np.linalg.inv(pose))

    posts = _find_posts(part, allowed, p)
    with staged_outputs([out_path]) as staged:
        if not posts:
            return to_json_safe(set_verdict({"out_path": None, "teeth": 0}, [
                "No tooth fits on the allowed regions in this pose: they face up, sit too close to the bed (raise lift_mm), have the part below them, or are narrower than the neck. "
                "Turn the part, or allow another hidden surface."
            ]))  # fmt: skip
        tops = np.array([q["top"] for q in posts])
        contacts = np.array([q["contact"] for q in posts])
        links = _links(tops)
        walls = [w for i, j in links if np.linalg.norm((tops[i] - tops[j])[:2]) < 2.5 * p["pitch_mm"] and (w := _wall(part, tops[i], tops[j], p["clearance_mm"])) is not None]
        discs = [manifold3d.CrossSection.circle(FLANGE_REACH + POST_R, 32).translate(t[:2]) for t in tops]
        strips = [manifold3d.CrossSection.batch_hull([manifold3d.CrossSection.circle(FLANGE_REACH, 24).translate(tops[k][:2]) for k in ij]) for ij in links]
        flange_2d = manifold3d.CrossSection.batch_boolean([*discs, *strips], manifold3d.OpType.Add)
        flange_2d = flange_2d.simplify(0.02)
        # Posts and walls start inside the flange, so the bed face is one clean plane.
        columns = [_upright(t[:2], _post_height(c, t), POST_R, 24) for c, t in zip(contacts, tops, strict=False)]
        body = manifold3d.Manifold.batch_boolean([flange_2d.extrude(p["flange_mm"]), *columns, *walls], manifold3d.OpType.Add)
        teeth = [_tooth(q["contact"], q["top"], p["neck_mm"] / 2, p["embed_mm"]) for q in posts]

        blocking, measured = check_fence(part, allowed, body, teeth, p["clearance_mm"])
        whole = to_trimesh(manifold3d.Manifold.batch_boolean([to_manifold(part), body, *teeth], manifold3d.OpType.Add), process=False)
        whole.export(str(staged.path(out_path)))
        qa = strict_mesh_qa(staged.path(out_path), expected_bodies=expected_bodies)
        blocking += [f"Part with fence: {b}" for b in qa["blocking"]]
        hold = estimate_hold(part, contacts, p["neck_mm"], flange_2d)
        warnings = [f"Part with fence: {w}" for w in qa["warnings"]]
        for key, what in (("side_force_at_top_before_teeth_break_N", "teeth break"), ("side_force_at_top_before_it_tips_N", "it tips over")):
            if hold[key] < 2 * SIDE_FORCE_N:
                warnings.append(f"Estimate: {what} at {hold[key]:g} N of side force at the top, less than twice the assumed {SIDE_FORCE_N:g} N. Add regions, a closer pitch, or rely on slicer supports as well.")
        if not blocking:
            stamp_sources(staged.path(out_path), [path])
            staged.commit()
    _LAST.clear()
    rep = {
        "out_path": str(out_path) if not blocking else None,
        "teeth": len(posts),
        "walls": len(walls),
        "tallest_post_mm": round(float(tops[:, 2].max()), 1),
        **measured,
        "fence_cm3": round(float(body.volume()) / 1000, 2),
        "teeth_per_region": {r["name"]: sum(q["region"] == i for q in posts) for i, r in enumerate(fence["regions"])},
        "estimate": hold,
        "settings": p,
        "next_step": "Slice with bambu_slice --no-pose-from-spec: this file is already turned and lifted. Layer ranges count from the bed, so the part starts at lift_mm.",
    }  # fmt: skip
    return to_json_safe(set_verdict(rep, blocking, warnings))
