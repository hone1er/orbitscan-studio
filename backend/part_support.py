# SPDX-License-Identifier: AGPL-3.0-or-later
"""Finds what a part was standing on during a scan: paper, cardboard, a block, a roll, putty.

People put things under a part to lift it off the platter, or to give a dark part a light
background. The scan shows both as one skin. This module splits that skin into "what stands on
the platter" and "the part on top of it".

Nothing in a scan says for certain that something does not belong to the part, so it takes
several independent clues, and all of them have to fit:

1. it stands on the platter and the part above it does not;
2. the color changes along one clean line all the way around. Sides are compared with sides and
   tops with tops, because light from above makes the top of any part look brighter;
3. it is clearly narrower or wider than the part.

`UnderPart.sure` is set only for plain cases (a thin sheet, or a simple block or roll). A lamp
with a foot in another color gives the same clues as a part on a stand, so callers must always
offer a way to put it back.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from scipy.sparse import coo_matrix, csr_matrix, diags
from scipy.sparse.csgraph import breadth_first_order, connected_components, maximum_flow
from scipy.spatial import cKDTree
from trimesh.intersections import slice_faces_plane

PATCH_MM = 3.0  # faces are compared in patches of this size, single faces are too noisy
SHADE_WEIGHT = 0.35  # "the same color in other light" counts only this much of "another color"
NO_LIGHT = np.array([-16.0, 0.0, 0.0])  # with less light every CIELAB color moves straight towards this point
PLATTER_LEVEL_MM = 0.8  # below this the platter itself is meant
OVERHANG_COST = 0.3  # a surface that faces down rather belongs to the part
NEW_COLOR = 14.0  # farther away than this is simply another color
SAME_COLOR = 8.0  # closer than this counts as the same material
FOLD = 0.35  # a border costs less where the surface folds inwards: that is where two things touch
UP, SIDE, DOWN = 0, 1, 2

MIN_CONTRAST = 12.0  # CIELAB distance between both materials
MIN_BASE_SHARE = 0.85  # share of the lowest band that belongs to the thing under the part
MAX_PART_ON_PLATTER = 0.02  # share of the part that may reach down to the platter
MAX_FOOTPRINT_OVERLAP = 0.70  # 1.0 = same outline seen from above
MAX_BORDER_RAGGEDNESS = 2.0  # length of the color border / shortest line around it
MAX_MIXED_COLOR = 0.12  # share of one side that has the color of the other side
MIN_CREASE = 0.15  # share of the border where two things visibly touch. Paint: 0.0, putty in real scans: 0.2 to 0.3
THIN_SHEET_MM = 1.0  # paper, thin card
MAX_SHEET_MM = 5.0  # corrugated cardboard
CUT_ABOVE_EDGE_MM = 0.6
MIN_UNDERSIDE = 0.35  # share of the outline: more than this and the scan shows the lower side of the part itself


@dataclass
class UnderPart:
    """What lies under the part. `faces` and `part` mark both in the scan."""

    faces: np.ndarray
    part: np.ndarray
    kind: str  # "sheet" or "stand"
    sure: bool  # plain enough to leave it out without asking first
    cut_z: Optional[float] = None  # the part starts at this height all around. None: at different heights
    info: Dict[str, Any] = field(default_factory=dict)


@dataclass
class _Skin:
    """The scanned surface near the middle of the platter, grouped into small patches."""

    verts: np.ndarray
    faces: np.ndarray
    center: np.ndarray
    normal: np.ndarray
    area: np.ndarray
    lab: np.ndarray
    patch_of: np.ndarray  # patch of every face
    edge: Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]  # face, neighbor, shared length, folds inwards
    edge_ends: np.ndarray  # the two points of every shared edge
    p_area: np.ndarray
    p_center: np.ndarray
    p_lab: np.ndarray
    p_side: np.ndarray  # UP, SIDE or DOWN
    p_up: np.ndarray  # 1.0 faces straight up, -1.0 straight down
    border: csr_matrix  # length of the shared border between patches
    seam: csr_matrix  # the same, shorter where the surface folds inwards (likely contact line)


def _cielab(lab8: np.ndarray) -> np.ndarray:
    """OpenCV's 8-bit LAB to real CIELAB units."""
    lab = np.asarray(lab8, dtype=np.float64)
    return np.column_stack([lab[:, 0] / 2.55, lab[:, 1] - 128.0, lab[:, 2] - 128.0])


def _same_material_in_other_light(lab: np.ndarray, ref: np.ndarray, *, brighter: float = 15.0, tint: float = 8.0) -> np.ndarray:
    """True where a color can be `ref` in the shade or slightly brighter: less light, same tint."""
    level = np.clip(lab[:, 0] / max(float(ref[0]), 1.0), 0.0, 1.3)
    off = np.linalg.norm(lab[:, 1:] - ref[None, 1:] * level[:, None], axis=1)
    return (off < tint) & (lab[:, 0] < ref[0] + brighter)


def _joined(verts: np.ndarray, faces: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Texture seams split points that lie at the same place: join them, or neighbors get lost."""
    used, faces = np.unique(faces, return_inverse=True)
    place = np.round(verts[used] * 1000.0).astype(np.int64)
    place -= place.min(axis=0)
    size = place.max(axis=0) + 1
    _, first, same = np.unique((place[:, 0] * size[1] + place[:, 1]) * size[2] + place[:, 2], return_index=True, return_inverse=True)
    return verts[used[first]], same.reshape(-1)[faces.reshape(-1, 3)]


def _build_skin(verts: np.ndarray, faces: np.ndarray, lab: np.ndarray) -> _Skin:
    verts, faces = _joined(verts, faces)
    tri = verts[faces]
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    double = np.linalg.norm(normal, axis=1)
    normal = normal / np.maximum(double, 1e-12)[:, None]
    area, center = double / 2.0, tri.mean(axis=1)
    side = np.where(normal[:, 2] > 0.6, UP, np.where(normal[:, 2] < -0.6, DOWN, SIDE))
    cell = np.floor((center + [0.0, 0.0, PATCH_MM / 2.0]) / PATCH_MM).astype(np.int64)
    _, patch = np.unique(np.column_stack([cell, side]), axis=0, return_inverse=True)
    patch = patch.reshape(-1)
    n = int(patch.max()) + 1
    weight = area + 1e-9
    p_area = np.bincount(patch, weight, n)

    def mean(values: np.ndarray) -> np.ndarray:
        return np.column_stack([np.bincount(patch, weight * values[:, k], n) / p_area for k in range(values.shape[1])])

    # Pairs of faces that share an edge
    ends = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1).astype(np.int64)
    key = ends[:, 0] * (len(verts) + 1) + ends[:, 1]
    order = np.argsort(key, kind="stable")
    key = key[order]
    twin = np.flatnonzero(key[1:] == key[:-1])
    a, b, e = order[twin] % len(faces), order[twin + 1] % len(faces), ends[order[twin]]
    length = np.linalg.norm(verts[e[:, 0]] - verts[e[:, 1]], axis=1)
    step = center[b] - center[a]
    step /= np.maximum(np.linalg.norm(step, axis=1), 1e-9)[:, None]
    inward = np.einsum("ij,ij->i", step, normal[a] - normal[b]) / 2.0 > 0.15

    pa, pb = patch[a], patch[b]
    k = pa != pb

    def graph(values: np.ndarray) -> csr_matrix:
        return coo_matrix(
            (np.r_[values[k], values[k]], (np.r_[pa[k], pb[k]], np.r_[pb[k], pa[k]])), shape=(n, n)
        ).tocsr()

    p_side = np.zeros(n, dtype=np.int64)
    p_side[patch] = side
    return _Skin(
        verts, faces, center, normal, area, lab, patch, (a, b, length, inward), e, p_area, mean(center), mean(lab), p_side,
        mean(normal[:, 2:])[:, 0], graph(length + 1e-6), graph(length * np.where(inward, FOLD, 1.0) + 1e-6),
    )


def _regions(skin: _Skin, members: np.ndarray) -> np.ndarray:
    """Number of the connected region for every patch, -1 for patches that are not members."""
    ids = np.flatnonzero(members)
    out = np.full(len(members), -1, dtype=np.int64)
    if len(ids):
        out[ids] = connected_components(skin.border[ids][:, ids], directed=False)[1]
    return out


def _largest_region(skin: _Skin, members: np.ndarray) -> np.ndarray:
    region = _regions(skin, members)
    if region.max(initial=-1) < 0:
        return np.zeros(len(members), dtype=bool)
    return region == int(np.argmax(np.bincount(region[region >= 0], skin.p_area[region >= 0])))


def _distance_to(lab: np.ndarray, centers: np.ndarray, *, brighter: float = SHADE_WEIGHT) -> np.ndarray:
    """Color distance to the nearest center. More or less light on the same material counts only a little."""
    out = np.full(len(lab), np.inf)
    for center in centers:
        ray = center - NO_LIGHT
        ray = ray / np.linalg.norm(ray)
        off = lab - center
        along = off @ ray
        weight = np.where(along > 0.0, brighter, SHADE_WEIGHT)
        out = np.minimum(out, np.maximum((off**2).sum(axis=1) - along**2, 0.0) + (weight * along) ** 2)
    return np.sqrt(out)


def _main_colors(lab: np.ndarray, weight: np.ndarray, count: int, min_share: float = 0.06) -> np.ndarray:
    """The few colors that make up a surface (k-means that starts at the average color)."""

    def nearest(centers: np.ndarray) -> np.ndarray:
        return np.argmin(np.column_stack([_distance_to(lab, c[None]) for c in centers]), axis=1)

    centers = np.average(lab, axis=0, weights=weight)[None]
    while len(centers) < min(count, len(lab)):
        far = np.average(lab, axis=0, weights=weight * _distance_to(lab, centers) ** 2 + 1e-12)
        centers = np.vstack([centers, far + 1e-3])
        for _ in range(8):
            near = nearest(centers)
            for j in range(len(centers)):
                if np.any(near == j):
                    centers[j] = np.average(lab[near == j], axis=0, weights=weight[near == j])
    share = np.bincount(nearest(centers), weight, len(centers)) / weight.sum()
    return centers[share >= min(min_share, share.max())]


def _material(lab: np.ndarray, area: np.ndarray, side: np.ndarray, count: int) -> Tuple[np.ndarray, np.ndarray]:
    """The colors of a surface, one set for tops and one for sides: light from above makes tops brighter."""
    out = []
    for of_side in (side == UP, side == SIDE):
        use = of_side if area[of_side].sum() > 80.0 else np.ones(len(area), dtype=bool)
        out.append(_main_colors(lab[use], area[use], count))
    return out[0], out[1]


def _off_material(lab: np.ndarray, side: np.ndarray, material: Tuple[np.ndarray, np.ndarray]) -> np.ndarray:
    return np.where(side == UP, _distance_to(lab, material[0]), _distance_to(lab, material[1]))


def _cheapest_border(
    pairs: Tuple[np.ndarray, np.ndarray, np.ndarray],
    lab: np.ndarray,
    area: np.ndarray,
    side: np.ndarray,
    models: Tuple[Tuple[np.ndarray, np.ndarray], Tuple[np.ndarray, np.ndarray]],
    fixed_under: np.ndarray,
    fixed_part: np.ndarray,
) -> np.ndarray:
    """Splits a surface in two so that colors fit and the border is short (minimum cut). True = under."""
    n = len(area)
    row, col, length = pairs
    step = (lab[row] - lab[col]) * [0.45, 1.0, 1.0]
    alike = np.exp(-(step**2).sum(axis=1) / (2.0 * 7.0**2))
    border = 3.0 * length * (0.15 + 0.85 * alike)
    # A color that fits neither side says nothing about where it belongs. Then the shape decides.
    off_under, off_part = (np.minimum(_off_material(lab, side, m), NEW_COLOR) / 10.0 * area for m in models)
    # What something stands on hardly ever has an underside of its own, and undersides get the least light.
    off_under = off_under + np.where(side == DOWN, OVERHANG_COST * area, 0.0)
    source, sink = n, n + 1
    capacity = np.concatenate([border, np.where(fixed_under, 1e6, off_part), np.where(fixed_part, 1e6, off_under)])
    rows = np.concatenate([row, np.full(n, source), np.arange(n)])
    cols = np.concatenate([col, np.arange(n), np.full(n, sink)])
    graph = csr_matrix((np.minimum(np.round(capacity * 10.0), 1e8).astype(np.int32), (rows, cols)), shape=(n + 2, n + 2))
    rest = graph - maximum_flow(graph, source, sink).flow
    rest.data = np.maximum(rest.data, 0)
    rest.eliminate_zeros()
    under = np.zeros(n + 2, dtype=bool)
    under[breadth_first_order(rest, source, return_predecessors=False)] = True
    return under[:n]


def _split(skin: _Skin, body: np.ndarray, seed_under: np.ndarray, seed_part: np.ndarray) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Grows both seeds until they meet. Returns the patches and the faces under the part."""
    ids = np.flatnonzero(body)
    lab, area, side = skin.p_lab[ids], skin.p_area[ids], skin.p_side[ids]
    seed_u, seed_p = seed_under[ids], seed_part[ids] & ~seed_under[ids]
    if not seed_u.any() or not seed_p.any():
        return None
    seam, border = skin.seam[ids][:, ids].tocoo(), skin.border[ids][:, ids]
    under, part, learn_u, learn_p = seed_u, seed_p, seed_u, seed_p
    for _ in range(6):
        models = tuple(_material(lab[k], area[k], side[k], count) for k, count in ((learn_u, 3), (learn_p, 4)))
        cut = np.flatnonzero(_cheapest_border((seam.row, seam.col, seam.data), lab, area, side, models, seed_u, seed_p))
        region = connected_components(border[cut][:, cut], directed=False)[1]
        grown = np.zeros(len(ids), dtype=bool)
        grown[cut[np.isin(region, np.unique(region[seed_u[cut]]))]] = True
        done = float(np.mean(grown == under)) > 0.998
        under, part = grown, ~grown
        if done or not part.any():
            break
        # Each side learns only from what looks like itself. Near the line where both meet the colors of a scan
        # run into each other, and without this one side would eat its way into the other, round after round.
        like_under = _off_material(lab, side, models[0]) <= _off_material(lab, side, models[1])
        learn_u, learn_p = seed_u | (under & like_under), seed_p | (part & ~like_under)
    if not part.any():
        return None
    out = np.zeros(len(body), dtype=bool)
    out[ids] = under
    return out, _sharpen(skin, out, body, models)


def _sharpen(
    skin: _Skin, under: np.ndarray, body: np.ndarray, models: Tuple[Tuple[np.ndarray, np.ndarray], Tuple[np.ndarray, np.ndarray]]
) -> np.ndarray:
    """Moves the border from the edges of the patches to the best edges of single faces close to it."""
    on_body, faces_under = _faces_of(skin, body), _faces_of(skin, under)
    a, b, length, inward = skin.edge
    inside = on_body[a] & on_body[b]
    a, b, length, inward = a[inside], b[inside], length[inside], inward[inside]
    border = faces_under[a] != faces_under[b]
    if not border.any():
        return faces_under
    middle = (skin.center[a[border]] + skin.center[b[border]]) / 2.0
    reach = 1.5 * PATCH_MM
    ids = np.flatnonzero(on_body)
    ids = ids[np.isfinite(cKDTree(middle).query(skin.center[ids], distance_upper_bound=reach + PATCH_MM)[0])]
    free = np.isfinite(cKDTree(middle).query(skin.center[ids], distance_upper_bound=reach)[0])
    local = np.full(len(skin.faces), -1, dtype=np.int64)
    local[ids] = np.arange(len(ids))
    k = (local[a] >= 0) & (local[b] >= 0)
    la, lb, cost = local[a[k]], local[b[k]], length[k] * np.where(inward[k], FOLD, 1.0)
    old = faces_under[ids]
    new = _cheapest_border(
        (np.r_[la, lb], np.r_[lb, la], np.r_[cost, cost]), skin.lab[ids], skin.area[ids],
        skin.p_side[skin.patch_of[ids]], models, old & ~free, ~old & ~free,
    )
    faces_under[ids[free]] = new[free]
    return faces_under


def _median(values: np.ndarray, weight: np.ndarray) -> np.ndarray:
    out = []
    for column in np.atleast_2d(values.T):
        order = np.argsort(column)
        total = np.cumsum(weight[order])
        out.append(float(column[order][np.searchsorted(total, total[-1] / 2.0)]))
    return np.array(out)


def _outline(points: np.ndarray, origin: np.ndarray, shape: Tuple[int, int]) -> np.ndarray:
    mask = np.zeros(shape, dtype=np.uint8)
    if len(points) >= 3:
        cv2.fillConvexPoly(mask, cv2.convexHull(np.round(points - origin).astype(np.int32)), 1)
    return mask.astype(bool)


def _footprint_overlap(skin: _Skin, low: np.ndarray, part: np.ndarray) -> float:
    """How much the outlines of both cover the same place seen from above (1.0 = the same outline)."""
    xy = skin.p_center[:, :2]
    both = xy[low | part]
    origin = both.min(axis=0) - 2.0
    shape = tuple(int(v) for v in (np.ceil(both.max(axis=0) - origin) + 3)[::-1])
    foot, region = np.zeros(shape, dtype=bool), _regions(skin, low)
    for number in range(region.max(initial=-1) + 1):
        foot |= _outline(xy[region == number], origin, shape)
    top = _outline(xy[part], origin, shape)
    return float((foot & top).sum()) / max(float((foot | top).sum()), 1.0)


def _border_line(skin: _Skin, under: np.ndarray, part: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """End points and length of every edge where the part meets the thing under it (faces)."""
    a, b, length, _ = skin.edge
    hit = (under[a] & part[b]) | (under[b] & part[a])
    return skin.edge_ends[hit], length[hit]


def _main_level(skin: _Skin, ends: np.ndarray, length: np.ndarray) -> Tuple[float, float]:
    """The height where most of the border runs, and the share of the border within 1.5 mm of it."""
    z = skin.verts[ends][:, :, 2].mean(axis=1)
    order = np.argsort(z)
    total = np.r_[0.0, np.cumsum(length[order])]
    inside = total[np.searchsorted(z[order], z[order] + 3.0, side="right")] - total[:-1]
    best = int(np.argmax(inside))
    near = (z >= z[order][best]) & (z <= z[order][best] + 3.0)
    return float(np.average(z[near], weights=length[near])), float(inside[best] / total[-1])


def _lower_edge(skin: _Skin, under: np.ndarray, part: np.ndarray, level: float) -> float:
    """The height where the walls of the part turn into its lower side (faces). `level` if it has no such edge.

    Colors run into each other near the contact, by up to a millimeter. The shape shows the edge to about 0.1 mm.
    """
    z, nz, body = skin.center[:, 2], skin.normal[:, 2], under | part
    down = body & (nz < -0.45)
    outline = part & (np.abs(z - level) < 6.0)
    if not outline.any():
        return level
    hull = cv2.convexHull(skin.center[outline][:, :2].astype(np.float32))
    seen = down & (z > level - 12.0) & (z < level + 1.0)
    if -(nz[seen] * skin.area[seen]).sum() < 0.08 * float(cv2.contourArea(hull)):
        return level
    a, b, length, _ = skin.edge
    height = skin.verts[skin.edge_ends][:, :, 2].mean(axis=1)
    turn = np.flatnonzero(body[a] & body[b] & (down[a] != down[b]) & (np.abs(height - level) < 3.0))
    lower = np.where(down[a[turn]], z[a[turn]] - z[b[turn]], z[b[turn]] - z[a[turn]])
    turn = turn[lower < 0.3]
    if length[turn].sum() < 1.0:
        return level
    return float(_median(height[turn][:, None], length[turn])[0])


def _crease(skin: _Skin, under: np.ndarray, part: np.ndarray, ends: np.ndarray, length: np.ndarray, reach: float = 5.0) -> float:
    """Share of the border where two things touch: the surface folds inwards there. Paint on a wall has no crease.

    A camera never sees the gap under a part. Scans close it with an invented slope that runs from the edge of
    the part down to its support. So an underside right below the border counts as well.
    """
    middle = skin.verts[ends].mean(axis=1)
    sides = []
    for group in (under, part):
        # Colors run past the fold by a millimeter. So this looks a few millimeters far to both sides, and small
        # faces are joined first: the nearest ones could all lie on the same side of the fold.
        cell = np.unique(np.floor(skin.center[group] / (PATCH_MM / 2.0)).astype(np.int64), axis=0, return_inverse=True)[1].reshape(-1)
        area = np.bincount(cell, skin.area[group] + 1e-9)
        normals, centers = (
            np.column_stack([np.bincount(cell, (skin.area[group] + 1e-9) * v[group, k]) for k in range(3)]) for v in (skin.normal, skin.center)
        )
        away, near = cKDTree(centers / area[:, None]).query(middle, k=list(range(1, 13)), distance_upper_bound=reach)
        found = np.isfinite(away)
        near = np.where(found, near, 0)
        normal, center = ((v[near] * found[..., None]).sum(axis=1) for v in (normals, centers))
        total = np.maximum((area[near] * found).sum(axis=1), 1e-9)
        sides.append((normal / np.maximum(np.linalg.norm(normal, axis=1), 1e-9)[:, None], center / total[:, None]))
    (n_under, c_under), (n_part, c_part) = sides
    step = c_part - c_under
    step /= np.maximum(np.linalg.norm(step, axis=1), 1e-9)[:, None]
    fold = np.einsum("ij,ij->i", step, n_under - n_part)  # 2 sin(angle / 2) for an even fold
    slope = (n_under[:, 2] < -0.45) & (n_part[:, 2] > -0.45)
    return float(length[(fold > 0.45) | slope].sum() / length.sum())


def _raggedness(skin: _Skin, ends: np.ndarray, length: np.ndarray) -> float:
    """Border length compared with the shortest line around its main loops. Worn paint has far too much border."""
    points, local = np.unique(ends, return_inverse=True)
    local = local.reshape(-1, 2)
    graph = coo_matrix((np.ones(len(local)), (local[:, 0], local[:, 1])), shape=(len(points), len(points)))
    count, loop = connected_components(graph, directed=False)
    around = np.zeros(count)
    for number in range(count):
        xy = skin.verts[points[loop == number]][:, :2].astype(np.float32)
        around[number] = float(cv2.arcLength(cv2.convexHull(xy), True)) if len(xy) >= 3 else 0.0
    main = around >= 0.25 * around.max(initial=0.0)
    return float(length.sum()) / max(float(around[main].sum()), 1.0)


def _contrast(skin: _Skin, under: np.ndarray, part: np.ndarray) -> Optional[float]:
    """Color distance of both materials in the same light: the smaller one of sides and tops."""
    out: List[float] = []
    for side in (UP, SIDE):
        u, p = under & (skin.p_side == side), part & (skin.p_side == side)
        if skin.p_area[u].sum() < 80.0 or skin.p_area[p].sum() < 80.0:
            continue
        gap = _median(skin.p_lab[u], skin.p_area[u]) - _median(skin.p_lab[p], skin.p_area[p])
        out.append(float(np.linalg.norm(gap)))
    if out:
        return min(out)
    gap = _median(skin.p_lab[under], skin.p_area[under]) - _median(skin.p_lab[part], skin.p_area[part])
    return float(np.linalg.norm(gap[1:]))  # only the tint: brightness cannot be compared here


def _mixed_colors(skin: _Skin, under: np.ndarray, part: np.ndarray) -> float:
    lab, area, side = skin.p_lab, skin.p_area, skin.p_side
    to_under = _off_material(lab, side, _material(lab[under], area[under], side[under], 3))
    to_part = _off_material(lab, side, _material(lab[part], area[part], side[part], 4))
    wrong_under = area[under & (to_part < to_under)].sum() / area[under].sum()
    wrong_part = area[part & (to_under < to_part)].sum() / area[part].sum()
    return float(max(wrong_under, wrong_part))


def _is_plain_shape(skin: _Skin, under: np.ndarray, top: float) -> bool:
    """A block, a roll or a board: upright walls and the same outline at different heights."""
    z = skin.p_center[:, 2]
    if top < 8.0:  # too low to judge its walls: a board has a flat top
        flat = under & (skin.p_side == UP)
        return bool(skin.p_area[flat].sum() > 400.0 and np.percentile(z[flat], 95) - np.percentile(z[flat], 5) < 2.0)
    lower, upper = ((under & (skin.p_side != UP) & (z >= a * top) & (z < b * top)) for a, b in ((0.06, 0.22), (0.22, 0.38)))
    walls = under & (z > 0.06 * top) & (z < 0.38 * top)
    if min(lower.sum(), upper.sum()) < 6:
        return False
    upright = skin.p_area[walls & (skin.p_side == SIDE)].sum() / skin.p_area[walls & (skin.p_side != UP)].sum()
    return bool(upright > 0.9 and _footprint_overlap(skin, lower, upper) > 0.85)


def _describe(skin: _Skin, under: np.ndarray, foot: np.ndarray, lab: np.ndarray) -> Dict[str, Any]:
    pts = skin.p_center[under]
    size = np.ptp(skin.p_center[foot], axis=0) + PATCH_MM / 2.0  # an invented slope would make the upper end look wider
    lab8 = np.clip(np.round([[lab[0] * 2.55, lab[1] + 128.0, lab[2] + 128.0]]), 0, 255).astype(np.uint8)
    rgb = cv2.cvtColor(lab8.reshape(1, 1, 3), cv2.COLOR_LAB2RGB).reshape(3)
    return {
        "size_mm": [round(float(size[0]), 1), round(float(size[1]), 1)],
        "height_mm": round(float(max(np.percentile(pts[:, 2], 98), 0.0)), 1),
        "color": "#{:02x}{:02x}{:02x}".format(*(int(c) for c in rgb)),
    }


def _none(why: str, clues: Optional[Dict[str, Any]] = None) -> UnderPart:
    nothing = np.zeros(0, dtype=bool)
    return UnderPart(nothing, nothing, "none", False, None, {"why": why, "clues": clues or {}})


def _edge_sharpness(skin: _Skin, sheet: np.ndarray, around: np.ndarray, step: np.ndarray) -> float:
    """How much of the full color step happens within a few mm at the edge. A spot of light fades out slowly."""
    pairs = skin.border.tocoo()
    edge = sheet[pairs.row] & around[pairs.col]
    if not edge.any():
        return 1.0
    inner, outer = np.zeros(len(sheet), dtype=bool), np.zeros(len(sheet), dtype=bool)
    inner[pairs.row[edge]] = outer[pairs.col[edge]] = True

    def next_to(ids: np.ndarray, group: np.ndarray) -> np.ndarray:
        """Average color of the neighbors in `group`, or the own color without any."""
        weights = skin.border[ids] @ diags(group.astype(np.float64))
        total = np.asarray(weights.sum(axis=1)).ravel()
        return np.where(total[:, None] > 0, (weights @ skin.p_lab) / np.maximum(total, 1e-9)[:, None], skin.p_lab[ids])

    gap = next_to(pairs.row[edge], sheet & ~inner) - next_to(pairs.col[edge], around & ~outer)
    share = gap @ step / max(float(step @ step), 1.0)
    return float(_median(share[:, None], pairs.data[edge])[0])


def _is_platter_center(skin: _Skin, sheet: np.ndarray) -> bool:
    """A round area exactly around the axis: the center piece of the platter, printed in another color."""
    xy = skin.p_center[sheet][:, :2]
    direction = ((np.arctan2(xy[:, 1], xy[:, 0]) + np.pi) / (2.0 * np.pi) * 36).astype(np.int64) % 36
    rim = np.zeros(36)
    np.maximum.at(rim, direction, np.hypot(xy[:, 0], xy[:, 1]))
    rim = rim[rim > 0]  # the part can hide some directions
    return bool(len(rim) >= 9 and np.mean(np.abs(rim - np.median(rim)) < PATCH_MM) > 0.8)


def _find_sheet(skin: _Skin, on_platter: np.ndarray, platter: np.ndarray) -> UnderPart:
    """Paper or cardboard: a flat area in another color than the platter, with the part on top of it."""
    z, area = skin.p_center[:, 2], skin.p_area
    low = (skin.p_side == UP) & (z > -2.5) & (z < MAX_SHEET_MM + 0.5)
    smooth = diags(1.0 / (np.asarray(skin.border.sum(axis=1)).ravel() + 3.0)) @ (skin.border @ skin.p_lab + 3.0 * skin.p_lab)
    sheet = _largest_region(skin, low & ~_same_material_in_other_light(smooth, platter))
    if area[sheet].sum() < 800.0:
        return _none("no flat area in another color than the platter")
    if _is_platter_center(skin, sheet):
        return _none("the center of the platter has another color")
    top = float(np.percentile(z[sheet], 95))
    lab = _median(skin.p_lab[sheet], area[sheet])
    body = _largest_region(skin, sheet | ~on_platter)  # with the shadow around the part, which looks like the platter
    seed_part = body & (z > top + 3.0)
    if area[seed_part].sum() < 150.0:
        seed_part = body & ~sheet & (z > top + 0.8)
    if area[seed_part].sum() < 150.0:
        return _none("nothing lies on the flat area")
    split = _split(skin, body, sheet & body, seed_part)
    if split is None:
        return _none("the part does not touch the flat area")
    under, faces_under = split
    under &= z < top + 2.0
    part = _largest_region(skin, body & ~under)
    if area[part].sum() < 300.0:
        return _none("nothing lies on the flat area")
    alike = area[part & (_distance_to(skin.p_lab, lab[None]) < SAME_COLOR)].sum() / area[part].sum()
    sharp = _edge_sharpness(skin, sheet, low & ~sheet & on_platter, lab - platter)
    # The part has to lie on it, not beside it.
    pairs = skin.border.tocoo()
    base = part[pairs.row] & (z[pairs.row] < top + 6.0)
    on_sheet = pairs.data[base & under[pairs.col]].sum()
    on_plate = pairs.data[base & (low & ~under & on_platter)[pairs.col]].sum()
    share = float(on_sheet) / max(float(on_sheet + on_plate), 1e-9)
    clues = {"same_color_as_part": round(float(alike), 3), "sharp_edge": round(sharp, 2), "part_on_it": round(share, 2)}
    if alike > 0.15 or sharp < 0.6 or share < 0.6:
        return _none("flat area does not look like a sheet under the part", clues)
    info = {**_describe(skin, sheet, sheet, lab), "clues": clues}
    level = float(_median(z[sheet][:, None], area[sheet])[0])
    info["height_mm"] = round(max(level, 0.0), 1)
    faces_under &= skin.center[:, 2] < top + 2.0
    return UnderPart(
        faces_under, _faces_of(skin, part) & ~faces_under, "sheet", bool(level <= THIN_SHEET_MM and top <= 2.5), level, info
    )


@dataclass
class _Contact:
    """Where the part and the thing under it meet."""

    under: np.ndarray  # patches
    slope: np.ndarray  # patches of the invented slope, part of `under`
    faces_under: np.ndarray
    ends: np.ndarray
    length: np.ndarray
    crease: float
    level: float
    level_share: float


def _made_up_slope(skin: _Skin, body: np.ndarray, under: np.ndarray) -> np.ndarray:
    """Patches that hang between the support and the part in a color that the part does not have.

    A scan closes the gap under an overhanging part with a slope that does not exist. Its color is a mix of all
    that the cameras saw behind it. A real lower side is never lighter than the walls: no light reaches it.
    """
    rest, slope = body & ~under, np.zeros(len(body), dtype=bool)
    hangs = rest & (skin.p_up < -0.25)
    walls = rest & ~hangs
    if skin.p_area[walls].sum() < 100.0:
        return slope
    colors = _material(skin.p_lab[walls], skin.p_area[walls], skin.p_side[walls], 4)[1]
    region, pairs = _regions(skin, hangs), skin.border.tocoo()
    for number in np.unique(region[pairs.col[under[pairs.row] & hangs[pairs.col]]]):
        ids = np.flatnonzero(region == number)
        off = _distance_to(skin.p_lab[ids], colors, brighter=1.0)
        if _median(off[:, None], skin.p_area[ids])[0] > SAME_COLOR:
            slope[ids] = True
    return slope


def _find_contact(skin: _Skin, body: np.ndarray, seed_under: np.ndarray, seed_part: np.ndarray) -> Optional[_Contact]:
    split = _split(skin, body, seed_under, seed_part)
    if split is None:
        return None
    under, faces_under = split
    on_body, slope = _faces_of(skin, body), _made_up_slope(skin, body, under)
    if slope.any():
        under = under | slope
        side = np.where(slope, SIDE, skin.p_side)  # lower sides are compared with the colors of the walls
        models = tuple(_material(skin.p_lab[k], skin.p_area[k], side[k], 4) for k in (under, body & ~under))
        faces_under = _sharpen(skin, under, body, models)

    def measure() -> Optional[_Contact]:
        rest = on_body & ~faces_under
        ends, length = _border_line(skin, faces_under, rest)
        if not len(ends):
            return None
        return _Contact(under, slope, faces_under, ends, length, _crease(skin, faces_under, rest, ends, length), *_main_level(skin, ends, length))

    contact = measure()
    if contact is None or contact.level_share < 0.3:
        return contact
    # Between the edge of the part and its support a scan often has an invented slope, in any color.
    # Everything of the part that is lower than its edge faces down then. Real parts have walls there, too.
    low = on_body & ~faces_under & (skin.center[:, 2] < contact.level - 1.5)
    facing, weight = skin.normal[low, 2], skin.area[low]
    if weight.sum() > 0 and weight[facing < -0.2].sum() > 0.9 * weight.sum() and weight[facing > 0.2].sum() < 0.03 * weight.sum():
        slope = slope | (body & ~under & (skin.p_center[:, 2] < contact.level - 1.0) & (skin.p_side != UP))
        under, faces_under = under | slope, faces_under | low
        contact = measure()
    return contact


def _find_stand(skin: _Skin, on_platter: np.ndarray) -> UnderPart:
    """A block, a roll, putty: something in another color between the platter and the part."""
    z, area = skin.p_center[:, 2], skin.p_area
    body = _largest_region(skin, ~on_platter & (z > PLATTER_LEVEL_MM))
    if area[body].sum() < 600.0:
        return _none("nothing stands on the platter")
    height = float(np.percentile(z[body], 99.5))
    if height < 6.0:
        return _none("too flat")
    from_top = np.flatnonzero(body)[np.argsort(-z[body])]
    top = np.zeros(len(body), dtype=bool)
    top[from_top[: 1 + np.searchsorted(np.cumsum(area[from_top]), max(200.0, 0.12 * area[body].sum()))]] = True
    unlike = _off_material(skin.p_lab, skin.p_side, _material(skin.p_lab[top], area[top], skin.p_side[top], 4)) > SAME_COLOR
    foreign = lowest = np.zeros(len(body), dtype=bool)
    foreign_share = 0.0
    for low, high in ((PLATTER_LEVEL_MM, 2.5), (PLATTER_LEVEL_MM, 4.0), (3.0, 9.0)):
        base = body & ~top & (z > low) & (z < min(high, 0.3 * height))
        if area[base].sum() < 30.0:
            continue
        lowest = lowest if lowest.any() else base
        if foreign_share < 0.6:
            foreign, foreign_share = base & unlike, float(area[base & unlike].sum() / area[base].sum())
    if foreign_share < 0.6:
        return _none("the lowest band has the color of the part", {"foreign_share": round(foreign_share, 2)})
    # A small dot of putty can be missing in that thin band: add what is low and has the same color.
    colors = _material(skin.p_lab[foreign], area[foreign], skin.p_side[foreign], 3)
    foreign |= body & ~top & unlike & (z < min(4.5, 0.3 * height)) & (_off_material(skin.p_lab, skin.p_side, colors) < SAME_COLOR)
    best: Optional[_Contact] = None
    two_colors = False
    for _ in range(3):
        contact = _find_contact(skin, body, foreign, top)
        if contact is None:
            break
        if best is None or contact.crease > best.crease:
            best = contact
        if contact.crease >= MIN_CREASE:
            break
        # Only the color changes here, the surface runs straight on. So the part itself has two colors.
        middle = cKDTree(skin.verts[contact.ends].mean(axis=1))
        paint = contact.under & ~foreign & np.isfinite(middle.query(skin.p_center, distance_upper_bound=2.0 * PATCH_MM)[0])
        if not paint.any():
            break
        top |= paint
        two_colors = True
    if best is None:
        return _none("no border between two colors")
    under, slope, level, crease = best.under, best.slope, best.level, best.crease

    part = _largest_region(skin, body & ~under)
    if min(area[under].sum(), area[part].sum()) < 100.0 or area[part].sum() < 0.08 * area[body].sum():
        return _none("one side is too small")
    own = under & ~slope  # the slope has no color of its own
    foot = own & (z < max(0.5 * level, 4.0))
    contrast = _contrast(skin, own, part)
    clues = {
        "contrast": round(contrast, 1),
        "crease": round(crease, 2),
        "base_share": round(float(area[under & lowest].sum() / max(area[lowest].sum(), 1e-9)), 2),
        "part_on_platter": round(float(area[part & (z < 3.0)].sum() / area[part].sum()), 3),
        "footprint_overlap": round(_footprint_overlap(skin, foot, part), 2),
        "border_raggedness": round(_raggedness(skin, best.ends, best.length), 2),
        "mixed_color": round(_mixed_colors(skin, own, part), 3),
    }
    if (
        contrast < MIN_CONTRAST
        or crease < MIN_CREASE
        or clues["base_share"] < MIN_BASE_SHARE
        or clues["part_on_platter"] > MAX_PART_ON_PLATTER
        or clues["footprint_overlap"] > MAX_FOOTPRINT_OVERLAP
        or clues["border_raggedness"] > MAX_BORDER_RAGGEDNESS
        or clues["mixed_color"] > MAX_MIXED_COLOR
    ):
        return _none("not all clues fit", clues)

    # Most often the part starts at one height all around. Then a flat cut gives it a clean lower side again.
    # A bowl that hangs over its support does not: too much of it is lower than the line where both meet.
    flat = best.level_share > 0.6 and area[part & (z < level - 3.0)].sum() < 0.05 * area[part].sum()
    sure = flat and not two_colors and crease > 0.6 and contrast > MIN_CONTRAST + 2.0 and _is_plain_shape(skin, own, level)
    faces_under = best.faces_under
    faces_part = _faces_of(skin, body) & ~faces_under
    lab = _median(skin.p_lab[own], area[own])
    return UnderPart(
        faces_under, faces_part, "stand", bool(sure), _lower_edge(skin, faces_under, faces_part, level) if flat else None,
        {**_describe(skin, under, foot, lab), "clues": clues},
    )


def _faces_of(skin: _Skin, patches: np.ndarray) -> np.ndarray:
    return patches[skin.patch_of]


def find_under_part(
    verts_mm: np.ndarray,
    faces: np.ndarray,
    face_lab: Optional[np.ndarray],
    *,
    part_radius_mm: float,
    platter_lab: np.ndarray,
    notes: Optional[Dict[str, Any]] = None,
) -> Optional[UnderPart]:
    """Looks for something between the platter (z = 0) and the part. None if there is nothing.

    `face_lab` and `platter_lab` are 8-bit OpenCV LAB colors. `notes` collects why nothing was found.
    """
    if face_lab is None or len(faces) == 0:
        return None
    verts, faces = np.asarray(verts_mm, dtype=np.float64), np.asarray(faces, dtype=np.int64)
    x, y, height = (verts[faces, k].mean(axis=1) for k in range(3))
    zone = np.flatnonzero((np.hypot(x, y) <= part_radius_mm) & (height > -2.5))
    if len(zone) < 200:
        return None
    platter = _cielab(np.asarray(platter_lab, dtype=np.float64).reshape(1, 3))[0]
    skin = _build_skin(verts, faces[zone], _cielab(np.asarray(face_lab)[zone]))

    def on_scan(marked: np.ndarray) -> np.ndarray:
        out = np.zeros(len(faces), dtype=bool)
        out[zone] = marked
        return out

    z, far = skin.p_center[:, 2], np.hypot(skin.p_center[:, 0], skin.p_center[:, 1]) > 0.8 * part_radius_mm
    # The platter is the low, flat area in its color that reaches outwards. The flat top of a thin part does not.
    flat = _regions(skin, (skin.p_side == UP) & (z < 3.0) & _same_material_in_other_light(skin.p_lab, platter))
    on_platter = (flat >= 0) & np.isin(flat, np.unique(flat[far]))
    for name, found in (("sheet", _find_sheet(skin, on_platter, platter)), ("stand", _find_stand(skin, on_platter))):
        if found.kind != "none":
            return replace(found, faces=on_scan(found.faces), part=on_scan(found.part))
        if notes is not None:
            notes[name] = found.info
    return None


def _underside(tri: np.ndarray, normal: np.ndarray, level: float) -> Optional[float]:
    """Height of the lower side of the part if the camera saw it, None if the scan does not show it."""
    z = tri[:, :, 2].mean(axis=1)
    low = np.abs(z - level) < 3.0
    down = low & (normal[:, 2] < 0.0)
    if not down.any():
        return None
    seen = -normal[down, 2] / 2.0  # area as seen from below
    outline = cv2.convexHull(tri[low][:, :, :2].reshape(-1, 2).astype(np.float32))
    if seen.sum() < MIN_UNDERSIDE * max(float(cv2.contourArea(outline)), 1.0):
        return None
    return float(_median(z[down][:, None], seen)[0])


def leave_out(verts_mm: np.ndarray, faces: np.ndarray, found: UnderPart) -> Tuple[np.ndarray, np.ndarray]:
    """The part without the thing under it, still open where it stood. Returns points and faces."""
    verts = np.asarray(verts_mm, dtype=np.float64)
    if found.cut_z is None:
        return verts, faces[found.part]
    tri = verts[faces]
    center = tri.mean(axis=1)
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    if found.kind == "sheet":
        # What is flat and level with the sheet is the sheet, too: a dark shadow on it can look like a dark part.
        flat = normal[:, 2] > 0.78 * np.maximum(np.linalg.norm(normal, axis=1), 1e-12)
        on_sheet = (tri[:, :, 2].max(axis=1) <= found.cut_z + 0.5) | (flat & (center[:, 2] < found.cut_z + 0.8))
        return verts, faces[found.part & ~on_sheet]
    level = _underside(tri[found.part], normal[found.part], found.cut_z)
    if level is not None:
        # Keep that side as it is. Only shreds of the support can still hang down around the holes it leaves.
        hangs = found.part & (tri[:, :, 2].min(axis=1) < level - 0.5)
        if hangs.any() and found.faces.any():
            touch = cKDTree(center[found.faces]).query(center[hangs], distance_upper_bound=8.0)[0]
            hangs[hangs] = np.isfinite(touch)
        return verts, faces[found.part & ~hangs]
    # A flat cut leaves an even edge that closes well. Right at the lower edge it would leave shreds,
    # so it runs a bit higher, and the walls are then pulled straight down to where they really end.
    near = found.faces & (np.abs(center[:, 2] - found.cut_z) < 4.0)
    if near.any() and found.part.any():
        close = cKDTree(center[found.part]).query(center[near], distance_upper_bound=2.5)[0]
        near[near] = np.isfinite(close)
    ids, height = np.flatnonzero(found.part | near), found.cut_z + CUT_ABOVE_EDGE_MM
    cut_verts, cut_faces, _ = slice_faces_plane(verts, faces[ids], [0.0, 0.0, 1.0], [0.0, 0.0, height])
    cut_verts = np.array(cut_verts)
    cut_verts[cut_verts[:, 2] < height + 1e-6, 2] = found.cut_z
    return cut_verts, np.asarray(cut_faces)
