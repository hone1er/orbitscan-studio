# SPDX-License-Identifier: AGPL-3.0-or-later
"""Made-up scans for the tests about things that lie under a part.

Like a real scan, each one is a single skin with colors: the platter, something on it, and the part on top of that.
Light comes from above, so tops are brighter than sides, and no two faces have exactly the same color.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import manifold3d as m3d
import numpy as np
from PIL import Image

from backend import calibration_mat

Color = Tuple[int, int, int]

PLATTER, UNDER, PART, SLOPE = 0, 1, 2, 3
BLACK: Color = (36, 36, 39)
GRAY: Color = (105, 100, 97)
CARDBOARD: Color = (168, 132, 92)
PAPER: Color = (226, 224, 216)
PUTTY: Color = (60, 95, 200)
YELLOW: Color = (215, 165, 25)

EDGE_MM = 3.2  # longest edge of a triangle near the part
FINE_RADIUS_MM = 110.0  # farther out the platter has larger triangles
DISC_RADIUS_MM = 130.0


def block(x: float, y: float, z: float, *, at: float = 0.0, dx: float = 0.0, dy: float = 0.0) -> m3d.Manifold:
    """A box that stands at height `at`."""
    return m3d.Manifold.cube([x, y, z], True).translate([dx, dy, z / 2.0 + at])


def roll(diameter: float, height: float, *, at: float = 0.0, dx: float = 0.0, dy: float = 0.0) -> m3d.Manifold:
    return m3d.Manifold.cylinder(height, diameter / 2.0, diameter / 2.0, 48).translate([dx, dy, at])


def housing(at: float) -> m3d.Manifold:
    """An open box, 90 × 60 × 24 mm, with a floor of 4 mm and a hole in it."""
    return block(90, 60, 24, at=at) - block(82, 52, 24, at=at + 4) - roll(10, 20, at=at - 5, dx=28, dy=12)


def slope_under(support: m3d.Manifold, part: m3d.Manifold, at: float, height: float) -> m3d.Manifold:
    """No camera sees the gap under a part that hangs over its support. A scan closes it with a slope like this."""
    narrow = support.slice(at - height).extrude(0.05).translate([0, 0, at - height])
    wide = part.slice(at + 0.2).hull().offset(-0.15, m3d.JoinType.Miter).extrude(0.05).translate([0, 0, at - 0.04])
    return m3d.Manifold.batch_hull([narrow, wide])


@dataclass
class Scan:
    verts: np.ndarray
    faces: np.ndarray
    owner: np.ndarray  # PLATTER, UNDER, PART or SLOPE for every face
    colors: np.ndarray
    color_of: np.ndarray  # which of the colors every face has
    platter_radius: float

    @property
    def lab(self) -> np.ndarray:
        """8-bit OpenCV LAB, as the calibration reads it from the texture."""
        lab = cv2.cvtColor(self.colors.reshape(-1, 1, 3), cv2.COLOR_RGB2LAB).reshape(-1, 3)
        return lab[self.color_of].astype(np.float64)

    def lab_of(self, owner: int) -> np.ndarray:
        return np.median(self.lab[self.owner == owner], axis=0)


def make_scan(
    under: Optional[m3d.Manifold],
    part: m3d.Manifold,
    *,
    under_rgb: Color = CARDBOARD,
    part_rgb: Color = BLACK,
    platter_rgb: Color = GRAY,
    platter_radius: float = 285.0,
    painted_below: Tuple[float, Color] = (0.0, BLACK),
    slope: Optional[m3d.Manifold] = None,
    slope_rgb: Optional[Color] = None,
    edge_mm: float = EDGE_MM,
    noise_mm: float = 0.05,
    seed: int = 0,
) -> Scan:
    """`painted_below`: below this height the part itself has another color.

    `slope`: see `slope_under`. Without a color of its own it gets a mix of the support and the part.
    """
    rng = np.random.default_rng(seed)
    solids = [m3d.Manifold.cylinder(5, DISC_RADIUS_MM, DISC_RADIUS_MM, 96).translate([0, 0, -5]).as_original()]
    owners = {solids[0].original_id(): PLATTER}
    for solid, owner in ((under, UNDER), (slope, SLOPE), (part, PART)):
        if solid is not None:
            solids.append(solid.as_original())
            owners[solids[-1].original_id()] = owner
    skin = solids[0]
    for solid in solids[1:]:
        skin = skin + solid
    mesh = skin.refine_to_length(edge_mm).to_mesh()
    verts = np.asarray(mesh.vert_properties, dtype=np.float64)[:, :3]
    faces = np.asarray(mesh.tri_verts, dtype=np.int64)
    owner = np.zeros(len(faces), dtype=np.int64)
    runs = np.asarray(mesh.run_index) // 3
    for number, original in enumerate(np.asarray(mesh.run_original_id)):
        owner[runs[number] : runs[number + 1]] = owners[int(original)]

    # A camera sees nothing below the top of the platter
    keep = (owner != PLATTER) | (verts[faces][:, :, 2].min(axis=1) > -0.5)
    faces, owner = faces[keep], owner[keep]
    r = np.hypot(verts[:, 0], verts[:, 1])
    grow = np.ones(len(verts))
    outer = r > FINE_RADIUS_MM
    stretch = (platter_radius - FINE_RADIUS_MM) / (DISC_RADIUS_MM - FINE_RADIUS_MM)
    grow[outer] = (FINE_RADIUS_MM + (r[outer] - FINE_RADIUS_MM) * stretch) / r[outer]
    verts[:, :2] *= grow[:, None]
    verts += rng.normal(0.0, noise_mm, verts.shape)

    # Tops are the brightest, and every spot of 8 mm is a little lighter or darker than the next
    tri = verts[faces]
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    up = normal[:, 2] / np.maximum(np.linalg.norm(normal, axis=1), 1e-12)
    side = np.where(up > 0.6, 0, np.where(up < -0.6, 2, 1))
    material = np.where((owner == PART) & (tri[:, :, 2].mean(axis=1) < painted_below[0]), 4, owner)
    spot = (np.floor(tri.mean(axis=1) / 8.0).astype(np.int64) @ np.array([73, 179, 283])) % 7
    mix = slope_rgb or (np.array(under_rgb) + np.array(part_rgb)) / 2.0
    base = np.array([platter_rgb, under_rgb, part_rgb, mix, painted_below[1]], dtype=np.float64)
    light = np.array([1.0, 0.74, 0.62])[None, :, None] * np.exp(rng.normal(0.0, 0.07, (5, 3, 7)))
    colors = (base[:, None, None, :] * light[..., None] + rng.normal(0.0, 2.0, (5, 3, 7, 3))).reshape(-1, 3)
    return Scan(verts, faces, owner, np.clip(np.round(colors), 0, 255).astype(np.uint8), (material * 3 + side) * 7 + spot, platter_radius)


_TURN = np.linalg.qr(np.array([[0.72, -0.61, 0.33], [0.58, 0.79, 0.19], [-0.38, 0.05, 0.92]]))[0]
_TURN *= np.sign(np.linalg.det(_TURN))
_SHIFT = np.array([10.0, -6.0, 4.0])
MM_PER_UNIT = 850.0  # a raw scan has its own unit and its own axes


def _to_raw(points_mm: np.ndarray) -> np.ndarray:
    return ((points_mm - _SHIFT) @ _TURN) / MM_PER_UNIT


def write_raw_scan(folder: Path, scan: Scan, layout: Dict[str, Any], *, white_markers: bool) -> Path:
    """Writes the scan as the photo engine does: an OBJ in its own unit, with a texture that shows the markers."""
    folder.mkdir(parents=True, exist_ok=True)
    reach, side = scan.platter_radius + 2.0, 1400
    on_platter = scan.owner == PLATTER
    picture = np.empty((side, side, 3), dtype=np.uint8)
    picture[:] = np.median(scan.colors[scan.color_of[on_platter]], axis=0)

    def pixel(xy: Any) -> List[float]:
        return [(xy[0] + reach) / (2.0 * reach) * (side - 1), (reach - xy[1]) / (2.0 * reach) * (side - 1)]

    dictionary = calibration_mat.get_aruco_dictionary(layout["dictionary"])
    for marker in layout["markers"].values():
        image = cv2.aruco.generateImageMarker(dictionary, int(marker["id"]), 64)
        image = 255 - image if white_markers else image
        corners = np.array([pixel(c) for c in marker["corners_mm"]], dtype=np.float32)
        to_mat = cv2.getPerspectiveTransform(np.array([[0, 0], [63, 0], [63, 63], [0, 63]], dtype=np.float32), corners)
        drawn = cv2.warpPerspective(cv2.cvtColor(image, cv2.COLOR_GRAY2RGB), to_mat, (side, side), flags=cv2.INTER_NEAREST)
        where = np.zeros((side, side), dtype=np.uint8)
        cv2.fillConvexPoly(where, np.round(corners).astype(np.int32), 255)
        picture[where > 0] = drawn[where > 0]

    # Below the picture of the platter there is a small field for every other color
    field = 8
    strip = np.zeros((field, side, 3), dtype=np.uint8)
    strip[:, : len(scan.colors) * field] = np.repeat(scan.colors, field, axis=0)[None]
    texture = np.vstack([picture, strip])
    Image.fromarray(texture).save(folder / "scan.png")
    (folder / "scan.mtl").write_text("newmtl skin\nmap_Kd scan.png\n", encoding="utf-8")

    numbers = np.arange(len(scan.colors))
    px = np.vstack([[pixel(v) for v in scan.verts], np.column_stack([(numbers + 0.5) * field, np.full(len(numbers), side + field / 2.0)])])
    uv = np.column_stack([px[:, 0] / (side - 1), 1.0 - px[:, 1] / (len(texture) - 1)])
    uv_of_face = np.where(on_platter[:, None], scan.faces, len(scan.verts) + scan.color_of[:, None])
    lines = ["mtllib scan.mtl", "usemtl skin"]
    lines += [f"v {x:.6f} {y:.6f} {z:.6f}" for x, y, z in _to_raw(scan.verts)]
    lines += [f"vt {u:.6f} {v:.6f}" for u, v in uv]
    lines += [
        f"f {a + 1}/{ta + 1} {b + 1}/{tb + 1} {c + 1}/{tc + 1}"
        for (a, b, c), (ta, tb, tc) in zip(scan.faces.tolist(), uv_of_face.tolist(), strict=True)
    ]
    path = folder / "scan.obj"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def camera_places(folder: Path, count: int = 10) -> Tuple[Path, Dict[str, Dict[str, Any]]]:
    """Where the photo engine and the markers saw each photo. The calibration gets the scale from both."""
    raw, by_marker = [], {}
    for number in range(count):
        around, up = math.radians(number * 360.0 / count), math.radians(32.0 + 25.0 * (number % 2))
        place = 430.0 * np.array([math.cos(up) * math.cos(around), math.cos(up) * math.sin(around), math.sin(up)])
        name = f"shot_{number:02d}.jpg"
        raw.append({"id": number, "filename": name, "position": _to_raw(place).tolist(), "rotation_quat_xyzw": [0, 0, 0, 1]})
        by_marker[name] = {"camera_center_mm": place.tolist()}
    path = folder / "rk_poses.json"
    path.write_text(json.dumps({"poses": raw}), encoding="utf-8")
    return path, by_marker
