# SPDX-License-Identifier: AGPL-3.0-or-later
"""From a circle drawn on a review sheet to a place on the model.

Every sheet with a model in it is saved with `<sheet>.camera.json`: the camera and pixel box of each panel and the
hash of the meshes shown. `locate_callouts` uses it to turn a circled pixel into a panel, a point and a normal.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from PIL import Image

from meshkit.evidence import file_record
from meshkit.io_utils import load_trimesh, raycast_first_hit

MIN_MATCHES = 25


def sidecar_path(sheet_png: str | Path) -> Path:
    return Path(f"{sheet_png}.camera.json")


def write_sidecar(
    sheet_png: str | Path, size: Sequence[int], meshes: Mapping[str, Any], panels: Sequence[Mapping[str, Any]]
) -> str | None:
    """Save the cameras of a sheet. A panel is `{name, box, eye, target, ortho_scale | fov_deg, shows: [mesh names]}`.

    Returns None, and leaves no older sidecar behind, when a mesh came from memory and has no file to refer to.
    """
    out = sidecar_path(sheet_png)
    out.unlink(missing_ok=True)
    if not all(isinstance(m, (str, Path)) for m in meshes.values()):
        return None
    data = {"size": list(map(int, size)), "meshes": {k: file_record(v) for k, v in meshes.items()}, "panels": list(panels)}
    out.write_text(json.dumps(data) + "\n", encoding="utf-8")
    return str(out)


def _place_screenshot(marked: Image.Image, sheet: Image.Image) -> tuple[float, float, float]:
    """`(scale, dx, dy)` with sheet_px = scale * marked_px + d, found by matching the picture itself.

    Handles a screenshot that shows the sheet at another zoom, cropped, or with window borders around it.
    """
    if abs(marked.width / sheet.width - marked.height / sheet.height) < 0.005 * marked.width / sheet.width:
        # Probably the whole sheet, perhaps at another zoom: true when nearly everything outside the mark is equal.
        size = (500, max(1, round(500 * sheet.height / sheet.width)))
        a, b = (np.asarray(im.resize(size, Image.Resampling.BOX), dtype=float) for im in (marked, sheet))
        if np.mean(np.abs(a - b).max(axis=2) < 16) > 0.97:
            return sheet.width / marked.width, 0.0, 0.0

    from skimage.feature import ORB, match_descriptors
    from skimage.measure import ransac
    from skimage.transform import SimilarityTransform

    def features(im: Image.Image) -> tuple[np.ndarray, np.ndarray]:
        f = min(1.0, 1800.0 / max(im.size))
        small = im.convert("L").resize((max(1, round(im.width * f)), max(1, round(im.height * f))), Image.Resampling.LANCZOS)
        orb = ORB(n_keypoints=3000, fast_threshold=0.04, n_scales=10, downscale=1.2)
        orb.detect_and_extract(np.asarray(small, dtype=float) / 255.0)
        return (orb.keypoints[:, ::-1] + 0.5) / f, orb.descriptors

    try:
        pm, dm = features(marked)
        ps, ds = features(sheet)
        pairs = match_descriptors(dm, ds, cross_check=True, max_ratio=0.85)
        model, inliers = ransac(
            (pm[pairs[:, 0]], ps[pairs[:, 1]]), SimilarityTransform, min_samples=2, residual_threshold=3.0, max_trials=4000, rng=0
        )
        found = int(np.sum(inliers)) if inliers is not None else 0
    except (RuntimeError, ValueError, IndexError):
        found = 0
    if found < MIN_MATCHES or abs(model.rotation) > math.radians(1.0):
        raise ValueError(
            f"The marked image does not match the sheet ({found} matching spots), so a circle cannot be placed on the model. "
            "Ask the user to mark the sheet itself, or check that this is the right sheet."
        )
    return float(model.scale), float(model.translation[0]), float(model.translation[1])


def _rays(panel: Mapping[str, Any], px: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Camera rays through sheet pixels, with the same projection the renderers use."""
    from meshkit.render_judge import _camera_basis

    x0, y0, x1, y1 = panel["box"]
    w, h = x1 - x0, y1 - y0
    u = (px[:, 0] - x0) / w - 0.5
    v = 0.5 - (px[:, 1] - y0) / h
    eye = np.asarray(panel["eye"], dtype=float)
    forward, right, up, _ = _camera_basis(eye, panel["target"])
    if panel.get("ortho_scale") is not None:
        s = float(panel["ortho_scale"]) / max(w, h)
        origins = eye + np.outer(u * w * s, right) + np.outer(v * h * s, up)
        return origins, np.tile(forward, (len(px), 1))
    half_h = math.tan(math.radians(float(panel["fov_deg"])) / 2)
    d = forward + np.outer(2 * u * half_h * w / h, right) + np.outer(2 * v * half_h, up)
    return np.tile(eye, (len(px), 1)), d / np.linalg.norm(d, axis=1, keepdims=True)


def _first_hits(meshes: Mapping[str, Any], shows: Sequence[str], origins: np.ndarray, dirs: np.ndarray) -> dict[int, dict[str, Any]]:
    best: dict[int, dict[str, Any]] = {}
    for name in shows:
        m = meshes[name]
        for r, tri, loc in zip(*raycast_first_hit(m, origins, dirs), strict=False):
            dist = float(np.linalg.norm(loc - origins[r]))
            if int(r) not in best or dist < best[int(r)]["dist"]:
                n = m.face_normals[tri]
                best[int(r)] = {"dist": dist, "mesh": name, "point": loc, "normal": n if n @ dirs[r] <= 0 else -n}
    return best


def locate_callouts(
    callouts: Sequence[dict[str, Any]], marked_image: str | Path, sheet_png: str | Path | None = None
) -> dict[str, Any]:
    """Add `location` (panel, point, normal, region) to each callout found on a marked sheet or a screenshot of one."""
    sheet = Path(sheet_png or marked_image)
    side = sidecar_path(sheet)
    if not side.is_file():
        raise FileNotFoundError(f"{sheet.name} has no camera file ({side.name}). Only sheets rendered by render_sheet, render_compare, render_studio or a close-up have one.")
    cam = json.loads(side.read_text(encoding="utf-8"))
    for rec in cam["meshes"].values():
        if file_record(rec["path"]) != rec:
            raise ValueError(f"{Path(rec['path']).name} has changed since this sheet was rendered, so the circle points at an older shape. Restore that file or render a new sheet.")
    with Image.open(marked_image) as im:
        marked = im.convert("RGB")
    if sheet.resolve() != Path(marked_image).resolve():
        with Image.open(sheet) as im:
            s, dx, dy = _place_screenshot(marked, im.convert("RGB"))
    elif list(marked.size) == cam["size"]:
        s, dx, dy = 1.0, 0.0, 0.0
    else:
        raise ValueError("The sheet's size no longer matches its camera file. Render the sheet again.")

    meshes = {k: load_trimesh(r["path"], process=False, merge_vertices=True) for k, r in cam["meshes"].items()}
    for c in callouts:
        x0, y0, x1, y1 = c["bbox_xyxy"]
        centre = np.array([s * (x0 + x1) / 2 + dx, s * (y0 + y1) / 2 + dy])
        half = np.maximum([s * (x1 - x0) / 2, s * (y1 - y0) / 2], 1.0)
        panel = next((p for p in cam["panels"] if p["box"][0] <= centre[0] < p["box"][2] and p["box"][1] <= centre[1] < p["box"][3]), None)
        if panel is None:
            c["location"] = {"panel": None, "why": "the circle is on a label or border, not on a view"}
            continue
        g = np.linspace(-1, 1, 31)
        grid = np.array([[a, b] for a in g for b in g if a * a + b * b <= 1.0])
        grid = grid[np.argsort(np.linalg.norm(grid * half, axis=1))]  # centre first
        px = centre + grid * half
        keep = (px[:, 0] >= panel["box"][0]) & (px[:, 0] < panel["box"][2]) & (px[:, 1] >= panel["box"][1]) & (px[:, 1] < panel["box"][3])
        hits = _first_hits(meshes, panel["shows"], *_rays(panel, px[keep]))
        if not hits:
            c["location"] = {"panel": panel["name"], "why": "nothing of the model is inside the circle"}
            continue
        first = hits[min(hits)]
        pts = np.array([h["point"] for h in hits.values()])
        c["location"] = {
            "panel": panel["name"],
            "mesh": first["mesh"],
            "point": np.round(first["point"], 2).tolist(),
            "normal": np.round(first["normal"], 3).tolist(),
            "at": "centre of the circle" if min(hits) == 0 else "nearest surface to the centre of the circle",
            "circled_region": [*np.round(pts.min(axis=0), 1).tolist(), *np.round(pts.max(axis=0), 1).tolist()],
        }
    return {"sheet": str(sheet), "screenshot_scale": round(s, 4)}
