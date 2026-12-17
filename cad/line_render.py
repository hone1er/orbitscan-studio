# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Small line-art renderer for assembly pictures: flat shading with an outline round every part.

Needs only NumPy and Pillow, so the pictures can be rebuilt on any machine. The view is parallel, so equal parts look
equal everywhere in a picture.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

import manifold3d as m3d
import matplotlib
import numpy as np
from PIL import Image, ImageDraw, ImageFont

SS = 2                     # drawn this many times larger, then scaled down for smooth lines
INK = (38, 44, 54)
ACCENT = (200, 55, 30)     # arrows
PAPER = (255, 255, 255)
LIGHT = np.array([-0.35, 0.55, 0.76])  # in view space: right, up, towards the viewer
_FONTS = Path(matplotlib.get_data_path()) / "fonts" / "ttf"

Vec = Sequence[float]


@dataclass
class Item:
    name: str
    solid: m3d.Manifold
    color: str
    ghost: bool = False    # drawn see-through, on top of the rest


@dataclass
class Label:
    text: str
    target: Union[str, Vec, None]     # an item name, a point, or None for plain text
    at: Tuple[float, float]           # centre of the text as a fraction of the panel
    bold: bool = True


@dataclass
class Arrow:
    points: Sequence[Vec]             # the head is at the last point
    color: Tuple[int, int, int] = ACCENT
    width: float = 5.0


@dataclass
class Guide:
    """Dashed line that shows where a part goes."""

    start: Vec
    end: Vec


@dataclass
class Panel:
    items: List[Item]
    az: float                         # where the viewer stands: 0 = +X, 90 = +Y
    el: float                         # how far above the table, in degrees
    title: str = ""
    labels: List[Label] = field(default_factory=list)
    arrows: List[Arrow] = field(default_factory=list)
    guides: List[Guide] = field(default_factory=list)
    focus: Optional[Sequence[float]] = None   # bounding box to zoom in on: x0, y0, z0, x1, y1, z1
    width: float = 1.0                # share of the row
    margin: float = 0.07
    turn: Optional[np.ndarray] = None  # rotation of everything in the panel, for example upside down


def _font(size: float, bold: bool = True) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(_FONTS / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")), int(size))


def _rgb(color: str) -> np.ndarray:
    return np.array([int(color[i : i + 2], 16) for i in (1, 3, 5)], dtype=float)


def view_axes(az: float, el: float) -> np.ndarray:
    """Rows: screen right, screen up, towards the viewer."""
    a, e = math.radians(az), math.radians(el)
    towards = np.array([math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e)])
    right = np.array([-math.sin(a), math.cos(a), 0.0])
    return np.array([right, np.cross(towards, right), towards])


def _triangles(items: Sequence[Item], turn: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    tris, owner = [], []
    for i, it in enumerate(items):
        mesh = it.solid.to_mesh()
        pts = np.asarray(mesh.vert_properties, dtype=float)[:, :3] @ turn.T
        tris.append(pts[np.asarray(mesh.tri_verts)])
        owner.append(np.full(len(mesh.tri_verts), i))
    return np.concatenate(tris), np.concatenate(owner)


def _rasterize(tri: np.ndarray, w: int, h: int) -> Tuple[np.ndarray, np.ndarray]:
    """Nearest triangle at every pixel. `tri` is (n, 3, 3) as pixel x, pixel y, height towards the viewer."""
    depth = np.full(w * h, -np.inf)
    index = np.full(w * h, -1, dtype=np.int64)
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    det = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
    lo = np.maximum(np.ceil(tri[:, :, :2].min(axis=1) - 0.5), 0).astype(int)
    hi = np.minimum(np.floor(tri[:, :, :2].max(axis=1) - 0.5), [w - 1, h - 1]).astype(int)
    size = hi - lo + 1
    # Screen y points down, so triangles that face the viewer have a negative determinant
    ok = np.flatnonzero((det < -1e-9) & (size > 0).all(axis=1))
    order = ok[np.argsort(size[ok].max(axis=1))]
    start = 0
    while start < len(order):
        # Triangles of about the same size are handled together
        stop = start + 1
        budget = 4_000_000
        while stop < len(order) and (stop - start + 1) * int(size[order[stop]].max()) ** 2 <= budget:
            stop = min(len(order), stop + max(1, (stop - start) // 4))
        ids = order[start:stop]
        start = stop
        n = size[ids].max(axis=0)
        gx, gy = np.meshgrid(np.arange(n[0]), np.arange(n[1]))
        px = lo[ids, 0][:, None] + gx.ravel()[None]
        py = lo[ids, 1][:, None] + gy.ravel()[None]
        inside = (px <= hi[ids, 0][:, None]) & (py <= hi[ids, 1][:, None])
        dx, dy = px + 0.5 - a[ids, 0][:, None], py + 0.5 - a[ids, 1][:, None]
        e1, e2 = b[ids] - a[ids], c[ids] - a[ids]
        u = (dx * e2[:, 1][:, None] - dy * e2[:, 0][:, None]) / det[ids][:, None]
        v = (dy * e1[:, 0][:, None] - dx * e1[:, 1][:, None]) / det[ids][:, None]
        inside &= (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9)
        z = a[ids, 2][:, None] + u * e1[:, 2][:, None] + v * e2[:, 2][:, None]
        pix, zz = (py * w + px)[inside], z[inside]
        who = np.broadcast_to(ids[:, None], inside.shape)[inside]
        near_first = np.lexsort((-zz, pix))
        pix, zz, who = pix[near_first], zz[near_first], who[near_first]
        first = np.ones(len(pix), dtype=bool)
        first[1:] = pix[1:] != pix[:-1]
        pix, zz, who = pix[first], zz[first], who[first]
        closer = zz > depth[pix]
        depth[pix[closer]], index[pix[closer]] = zz[closer], who[closer]
    return depth.reshape(h, w), index.reshape(h, w)


def _shade(items: Sequence[Item], tri: np.ndarray, owner: np.ndarray, w: int, h: int, scale: float) -> Tuple[np.ndarray, np.ndarray]:
    """Picture and the item number at every pixel (-1 for empty paper)."""
    depth, index = _rasterize(tri, w, h)
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    normal[:, :2] *= scale  # back to real proportions: x and y are in pixels, height is in mm
    normal[:, 0] *= -1.0    # screen y points down, which mirrors the cross product
    normal[:, 2] *= -1.0
    normal /= np.linalg.norm(normal, axis=1, keepdims=True) + 1e-12
    hit = index >= 0
    who = np.where(hit, owner[index], -1)
    n = np.where(hit[..., None], normal[index], 0.0)
    light = LIGHT / np.linalg.norm(LIGHT)
    tone = 0.62 + 0.42 * np.clip(n @ light, 0.0, 1.0)
    colors = np.array([_rgb(it.color) for it in items])
    img = np.where(hit[..., None], np.clip(colors[who] * tone[..., None], 0, 255), np.array(PAPER, dtype=float))

    edge = np.zeros((h, w), dtype=bool)    # between parts
    crease = np.zeros((h, w), dtype=bool)  # inside one part
    z = np.where(hit, depth, -1e6)
    for ax in (0, 1):
        a = [slice(None)] * 2
        b = [slice(None)] * 2
        a[ax], b[ax] = slice(None, -1), slice(1, None)
        a, b = tuple(a), tuple(b)
        edge[a] |= who[a] != who[b]
        same = (who[a] == who[b]) & hit[a]
        crease[a] |= same & ((n[a] * n[b]).sum(axis=-1) < math.cos(math.radians(28.0)))
        bend = np.zeros((h, w))
        mid = [slice(None)] * 2
        mid[ax] = slice(1, -1)
        bend[tuple(mid)] = np.abs(np.diff(z, 2, axis=ax))
        crease |= hit & (bend > 2.0) & (bend < 1e5)
    thick = edge.copy()
    thick[1:] |= edge[:-1]
    thick[:, 1:] |= edge[:, :-1]
    img[crease] = img[crease] * 0.45 + np.array(INK) * 0.55
    img[thick] = INK
    return img, who


def _render(panel: Panel, w: int, h: int, top: int) -> Image.Image:
    turn = np.eye(3) if panel.turn is None else panel.turn
    axes = view_axes(panel.az, panel.el)
    tri, owner = _triangles(panel.items, turn)
    seen = tri @ axes.T
    if panel.focus is None:
        corners = seen.reshape(-1, 3)
        extra = [p for ar in panel.arrows for p in ar.points]
        if extra:
            corners = np.vstack([corners, np.asarray(extra, dtype=float) @ turn.T @ axes.T])
    else:
        f = np.asarray(panel.focus, dtype=float)
        corners = np.array([[f[i], f[j], f[k]] for i in (0, 3) for j in (1, 4) for k in (2, 5)]) @ turn.T @ axes.T
    lo, hi = corners[:, :2].min(axis=0), corners[:, :2].max(axis=0)
    scale = min(w * (1 - 2 * panel.margin) / (hi[0] - lo[0]), (h - top) * (1 - 2 * panel.margin) / (hi[1] - lo[1]))
    mid = (lo + hi) / 2.0

    def flat(v: np.ndarray) -> np.ndarray:
        out = np.array(v, dtype=float)
        out[..., 0] = (v[..., 0] - mid[0]) * scale + w / 2.0
        out[..., 1] = -(v[..., 1] - mid[1]) * scale + (h + top) / 2.0
        return out

    def spot(p: Vec) -> Tuple[float, float]:
        q = flat(np.asarray(p, dtype=float) @ turn.T @ axes.T)
        return float(q[0]), float(q[1])

    px = flat(seen)
    solid = np.array([not it.ghost for it in panel.items])[owner]
    img, who = _shade(panel.items, px[solid], owner[solid], w, h, scale)
    if not solid.all():
        over, ghosts = _shade(panel.items, px[~solid], owner[~solid], w, h, scale)
        img = np.where((ghosts >= 0)[..., None], img * 0.68 + over * 0.32, img)
        who = np.where(who < 0, ghosts, who)
    picture = Image.fromarray(img.astype(np.uint8))
    draw = ImageDraw.Draw(picture)

    for g in panel.guides:
        _dashed(draw, spot(g.start), spot(g.end))
    for ar in panel.arrows:
        _arrow(draw, [spot(p) for p in ar.points], ar.color, ar.width * SS)
    font_size = 19 * SS
    for lb in panel.labels:
        x, y = lb.at[0] * w, lb.at[1] * h
        font = _font(font_size, lb.bold)
        box = draw.multiline_textbbox((x, y), lb.text, font=font, anchor="mm", align="center", spacing=3 * SS)
        pad = 6 * SS
        box = (box[0] - pad, box[1] - pad * 0.7, box[2] + pad, box[3] + pad * 0.7)
        if box[0] < 0 or box[1] < 0 or box[2] > w or box[3] > h:
            raise ValueError(f"Label leaves the picture: {lb.text!r}")
        if lb.target is not None:
            tx, ty = _seen_spot(panel, who, lb.target) if isinstance(lb.target, str) else spot(lb.target)
            sx, sy = min(max(tx, box[0]), box[2]), min(max(ty, box[1]), box[3])
            draw.line([(sx, sy), (tx, ty)], fill=PAPER, width=5 * SS)
            draw.line([(sx, sy), (tx, ty)], fill=INK, width=2 * SS)
            r = 4 * SS
            draw.ellipse([tx - r, ty - r, tx + r, ty + r], fill=INK, outline=PAPER, width=SS)
        draw.rounded_rectangle(box, radius=5 * SS, fill=PAPER, outline=INK if lb.target is not None else PAPER, width=SS)
        draw.multiline_text((x, y), lb.text, font=font, fill=INK, anchor="mm", align="center", spacing=3 * SS)
    if panel.title:
        draw.rectangle([0, 0, w, top + 6 * SS], fill=PAPER)
        draw.text((14 * SS, 12 * SS), panel.title, font=_font(21 * SS), fill=INK)
    return picture


def _seen_spot(panel: Panel, who: np.ndarray, name: str) -> Tuple[float, float]:
    """A pixel well inside the visible area of an item."""
    number = next((i for i, it in enumerate(panel.items) if it.name == name), None)
    if number is None:
        raise ValueError(f"No such item in this panel: {name}")
    mask = who == number
    if mask.sum() < 60:
        raise ValueError(f"{name} cannot be seen in this panel")
    core = mask
    for _ in range(40):  # peel the edges off, so the line ends inside the part
        inner = core.copy()
        for k in (2, -2):
            inner &= np.roll(core, k, axis=0) & np.roll(core, k, axis=1)
        if not inner.any():
            break
        core = inner
    ys, xs = np.nonzero(core)
    i = int(np.argmin((xs - xs.mean()) ** 2 + (ys - ys.mean()) ** 2))
    return float(xs[i]), float(ys[i])


def _dashed(draw: ImageDraw.ImageDraw, p: Tuple[float, float], q: Tuple[float, float]) -> None:
    length = math.dist(p, q)
    step, dash = 11.0 * SS, 6.5 * SS
    for s in np.arange(0.0, length, step):
        t0, t1 = s / length, min(s + dash, length) / length
        seg = [(p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t) for t in (t0, t1)]
        draw.line(seg, fill=ACCENT, width=2 * SS)


def _arrow(draw: ImageDraw.ImageDraw, pts: List[Tuple[float, float]], color: Tuple[int, int, int], width: float) -> None:
    (x0, y0), (x1, y1) = pts[-2], pts[-1]
    d = max(math.hypot(x1 - x0, y1 - y0), 1e-6)
    ux, uy = (x1 - x0) / d, (y1 - y0) / d
    head = width * 3.2
    neck = (x1 - ux * head * 0.8, y1 - uy * head * 0.8)
    for grow, fill in ((3.0 * SS, PAPER), (0.0, color)):
        wide = head * 0.62 + grow
        tip = (x1 + ux * grow, y1 + uy * grow)
        back = (x1 - ux * (head + grow * 0.5), y1 - uy * (head + grow * 0.5))
        draw.line([*pts[:-1], neck], fill=fill, width=int(width + 2 * grow), joint="curve")
        draw.polygon([tip, (back[0] - uy * wide, back[1] + ux * wide), (back[0] + uy * wide, back[1] - ux * wide)], fill=fill)


def draw_figure(rows: Sequence[Sequence[Panel]], path: Path, size: Tuple[int, int]) -> None:
    """Draw rows of panels into one PNG of `size` pixels."""
    w, h = size[0] * SS, size[1] * SS
    sheet = Image.new("RGB", (w, h), PAPER)
    draw = ImageDraw.Draw(sheet)
    row_h = h // len(rows)
    for r, row in enumerate(rows):
        total, x = sum(p.width for p in row), 0
        for c, panel in enumerate(row):
            pw = int(w * panel.width / total)
            sheet.paste(_render(panel, pw, row_h, 36 * SS if panel.title else 0), (x, r * row_h))
            if c:
                draw.line([(x, r * row_h + 16 * SS), (x, (r + 1) * row_h - 16 * SS)], fill=(205, 210, 217), width=SS)
            x += pw
        if r:
            draw.line([(16 * SS, r * row_h), (w - 16 * SS, r * row_h)], fill=(205, 210, 217), width=SS)
    small = sheet.resize(size, Image.Resampling.LANCZOS)
    # Few colors keep the files small. This method also keeps the rare ones, such as the pins
    small = small.quantize(160, method=Image.Quantize.MAXCOVERAGE, dither=Image.Dither.NONE)
    path.parent.mkdir(parents=True, exist_ok=True)
    small.save(path, optimize=True)


__all__: List[str] = ["Arrow", "Guide", "Item", "Label", "Panel", "draw_figure", "view_axes"]
