# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keeps a scanned part with and without the thing it was standing on.

Nothing in a scan proves that something in another color does not belong to the part. So a scan with something under
the part is finished twice. `calibrated_part_mm.stl` is always the version in use, the other one lies next to it.
`under_part` in the metrology report says which is which, and one click exchanges them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

import cv2
import numpy as np
import trimesh

from backend.part_support import UnderPart, find_under_part, leave_out

PART_STL = "calibrated_part_mm.stl"
WITH_SUPPORT_STL = "part_with_support_mm.stl"
WITHOUT_SUPPORT_STL = "part_without_support_mm.stl"
PICTURE_PNG = "under_part.png"
REPORT_JSON = "metrology_report.json"
CHOICES = ("auto", "remove", "keep")  # "auto": leave out what is plain to see, ask about the rest

Finish = Callable[[np.ndarray, np.ndarray], Tuple[trimesh.Trimesh, Dict[str, Any]]]


def part_numbers(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    """Size and quality of a finished part, as the metrology report shows them."""
    closed = bool(mesh.is_watertight)
    return {
        "dimensions_mm": {axis: round(float(size), 2) for axis, size in zip("xyz", mesh.extents, strict=True)},
        "triangle_count": int(len(mesh.faces)),
        "vertex_count": int(len(mesh.vertices)),
        "is_watertight": closed,
        "volume_cm3": round(abs(float(mesh.volume)) / 1000.0, 3) if closed else None,
        "surface_area_cm2": round(float(mesh.area) / 100.0, 2),
    }


def finish_both(
    output_dir: Path,
    verts_mm: np.ndarray,
    faces: np.ndarray,
    face_lab: np.ndarray,
    *,
    platter_lab: np.ndarray,
    part_radius_mm: float,
    scale_factor: float,
    whole: Tuple[trimesh.Trimesh, Dict[str, Any]],
    finish: Finish,
    choice: str = "auto",
    notes: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[trimesh.Trimesh, Dict[str, Any], Dict[str, Any]]]:
    """Looks for something under the part. If there is, finishes the part without it and stores the version not in use.

    `whole` is the finished part as it is cropped from the platter, and `finish` makes a finished part from other faces.
    Returns the version to use, how it was closed, and the `under_part` block for the report. None: nothing found.
    """
    found = find_under_part(
        verts_mm, faces, face_lab, part_radius_mm=part_radius_mm, platter_lab=platter_lab, notes=notes
    )
    if found is None:
        return None
    alone = finish(*leave_out(verts_mm, faces, found))
    if len(alone[0].faces) < 100 or float(alone[0].extents.min()) < 0.5:
        return None
    about = {
        "kind": found.kind,
        "sure": found.sure,
        "left_out": True,
        "decided": choice != "auto",
        **found.info,
        "picture": None,
        "marked_in": None,
        "other": None,
    }
    if _same_part(whole[0], alone[0]):
        return whole[0], whole[1], about  # paper went with the platter, so there is nothing to choose
    left_out = choice == "remove" or (choice == "auto" and found.sure)
    used, other = (alone, whole) if left_out else (whole, alone)
    other_name = WITH_SUPPORT_STL if left_out else WITHOUT_SUPPORT_STL
    other[0].export(output_dir / other_name)
    picture = mark = None
    try:
        mark = draw_under_part(output_dir / PICTURE_PNG, verts_mm, faces, face_lab, found)
        picture = PICTURE_PNG
    except (OSError, ValueError, cv2.error):
        pass  # the question can be asked without a picture
    about.update(
        left_out=left_out,
        picture=picture,
        marked_in=mark,
        other=_about_other(other_name, part_numbers(other[0]), other[1], scale_factor),
    )
    return used[0], used[1], about


def _same_part(a: trimesh.Trimesh, b: trimesh.Trimesh) -> bool:
    return bool(np.abs(a.extents - b.extents).max() < 0.5 and abs(a.area - b.area) < 0.02 * max(a.area, b.area))


def _about_other(name: str, numbers: Dict[str, Any], closure: Any, scale_factor: float) -> Dict[str, Any]:
    # The scale tells later how much the part in use was resized since this file was written.
    return {
        "file": name,
        "dimensions_mm": numbers["dimensions_mm"],
        "is_watertight": numbers["is_watertight"],
        "closure": closure,
        "scale_factor": round(float(scale_factor), 6),
    }


def has_other_version(report: Any) -> bool:
    under = report.get("under_part") if isinstance(report, dict) else None
    return isinstance(under, dict) and isinstance(under.get("other"), dict)


def describe(under: Any) -> Optional[str]:
    """One line for the build log. None if nothing lies under the part."""
    if not isinstance(under, dict):
        return None
    (wide, deep), high = (round(float(v)) for v in under["size_mm"]), float(under["height_mm"])
    what = f"about {wide} × {deep} mm, " + (f"{high:.0f} mm high" if high >= 1.0 else "less than 1 mm high")
    if not under.get("other"):
        return f"Left out what the part was lying on ({what})."
    if under["left_out"]:
        return f"Left out what the part was standing on ({what}). If it belongs to the part, you can put it back."
    if under["decided"]:
        return f"Kept what the part is standing on ({what}), as you chose."
    return f"Something in another color is under the part ({what}). It is still in the model until you say it isn't part of it."


def note(under: Any) -> str:
    """One more sentence for the "your model is ready" message. Empty if there is nothing to look at."""
    if not isinstance(under, dict) or not under.get("other") or under["decided"]:
        return ""
    if under["left_out"]:
        return "Studio left out what your part was standing on."
    return "Something in another color is under your part: Studio needs to know if it belongs to it."


def choose_version(output_dir: Path, left_out: bool) -> Dict[str, Any]:
    """Makes the part with or without the thing under it the one in use. Returns the new metrology report.

    Files made from the old version (cleaned up, rebuilt as CAD, stitched) are not touched here.
    """
    report_path = _plain_file(output_dir, REPORT_JSON)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not has_other_version(report):
        raise FileNotFoundError("Studio found nothing under this part, so there is only one version of it.")
    under = report["under_part"]
    under["decided"] = True
    old_name = None
    if bool(under["left_out"]) != left_out:
        old_name = _exchange(output_dir, report, left_out)
    _write_text(report_path, json.dumps(report, indent=2))
    if old_name is not None:
        (output_dir / old_name).unlink(missing_ok=True)
        # An undo of the last caliper measurement would bring back the version that is no longer in use.
        from backend.mesh_metrology import _CALIPER_BACKUP_META, _CALIPER_BACKUP_STL

        for name in (_CALIPER_BACKUP_META, _CALIPER_BACKUP_STL):
            (output_dir / name).unlink(missing_ok=True)
    return report


def _exchange(output_dir: Path, report: Dict[str, Any], left_out: bool) -> str:
    """Swaps both versions on disk and in the report. Returns the old file, which can go once the report is saved."""
    under, other = report["under_part"], report["under_part"]["other"]
    old_name = WITHOUT_SUPPORT_STL if left_out else WITH_SUPPORT_STL
    new_name = WITH_SUPPORT_STL if left_out else WITHOUT_SUPPORT_STL
    if other.get("file") != old_name:
        raise ValueError("The other version of this part does not fit its report. Build the model again.")
    part_path, old_path = _plain_file(output_dir, PART_STL), _plain_file(output_dir, old_name)
    mesh = trimesh.load(str(old_path), force="mesh")
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise ValueError("The other version of this part can't be read. Build the model again.")
    scale_now = float(report.get("scale_factor_applied") or 1.0)
    resize = scale_now / float(other.get("scale_factor") or scale_now)
    if abs(resize - 1.0) > 1e-9:
        verts = np.asarray(mesh.vertices, dtype=np.float64)
        middle = np.array([*verts[:, :2].mean(axis=0), verts[:, 2].min()])
        mesh.vertices = (verts - middle) * resize + [middle[0], middle[1], 0.0]

    kept = {k: report.get(k) for k in ("dimensions_mm", "is_watertight")}
    new_path = output_dir / new_name
    if new_path.is_symlink():
        raise ValueError(f"Refusing symlink for {new_name}")
    _write_bytes(new_path, part_path.read_bytes())
    tmp = output_dir / f".{PART_STL}.{os.getpid()}.stl"
    mesh.export(tmp)
    os.replace(tmp, part_path)
    for suffix in (".obj", ".ply"):
        path = part_path.with_suffix(suffix)
        if path.is_file() and not path.is_symlink():
            mesh.export(path)

    closure = report.get("closure")
    report.update(part_numbers(mesh))
    report["closure"] = other.get("closure")
    report["flip_recommendation"] = None  # belongs to the other version, the server works it out again
    for key in ("derived_outputs_outdated", "derived_outdated", "printer_fit"):
        report.pop(key, None)
    under["left_out"] = left_out
    under["other"] = _about_other(new_name, kept, closure, scale_now)
    return old_name


def forget_versions(output_dir: Path) -> None:
    """Removes what belongs to an older scan."""
    for name in (WITH_SUPPORT_STL, WITHOUT_SUPPORT_STL, PICTURE_PNG):
        (output_dir / name).unlink(missing_ok=True)


def _plain_file(output_dir: Path, name: str) -> Path:
    path = output_dir / name
    if output_dir.is_symlink() or path.is_symlink():
        raise ValueError(f"Refusing symlink for {name}")
    if not path.is_file():
        raise FileNotFoundError(f"{name} is missing. Build the model again.")
    return path


def _write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _write_text(path: Path, text: str) -> None:
    _write_bytes(path, text.encode("utf-8"))


# ── The picture for "Is this part of your object?" ───────────────────────────

_MARKS = {"orange": (255.0, 122.0, 0.0), "blue": (30.0, 144.0, 255.0)}


def draw_under_part(
    path: Path, verts_mm: np.ndarray, faces: np.ndarray, face_lab: np.ndarray, found: UnderPart, *, size: int = 640
) -> str:
    """Draws the scan with the thing under the part in a bright color and returns the name of that color.

    It shines through where the part hides it.
    """
    tri = np.asarray(verts_mm, dtype=np.float64)[faces]
    center = tri.mean(axis=1)
    both = found.faces | found.part
    if not found.faces.any() or not found.part.any():
        raise ValueError("Nothing to draw")
    low, high = tri[both].reshape(-1, 3).min(axis=0), tri[both].reshape(-1, 3).max(axis=0)
    middle, reach = (low + high) / 2.0, float(np.linalg.norm(high - low)) / 2.0
    # Only a little of the platter around it, so that the part stays large
    shown = both | ((np.hypot(center[:, 0] - middle[0], center[:, 1] - middle[1]) < 1.05 * reach) & (center[:, 2] < 1.5))

    lab8 = np.clip(np.round(face_lab), 0, 255).astype(np.uint8).reshape(-1, 1, 3)
    color = cv2.cvtColor(lab8, cv2.COLOR_LAB2RGB).reshape(-1, 3).astype(np.float64)
    of_part = np.median(color[found.part], axis=0)
    gap = {name: float(np.abs(of_part / max(of_part.max(), 1.0) - np.array(rgb) / 255.0).sum()) for name, rgb in _MARKS.items()}
    gray = np.ptp(of_part) < 0.35 * max(of_part.max(), 1.0)
    name = "orange" if gray else max(gap, key=gap.__getitem__)
    mark = np.array(_MARKS[name])
    bright = float(np.percentile(color[found.part].max(axis=1), 90))
    color *= float(np.clip(170.0 / max(bright, 1.0), 1.0, 2.2))  # dark parts are hard to see on a dark page
    color[~both] *= 0.55  # the platter steps back
    color[found.faces] = 0.3 * color[found.faces] + 0.7 * mark

    turn, tilt = np.radians(-60.0), np.radians(16.0)
    right = np.array([-np.sin(turn), np.cos(turn), 0.0])
    ahead = -np.array([np.cos(tilt) * np.cos(turn), np.cos(tilt) * np.sin(turn), np.sin(tilt)])
    up = np.cross(right, ahead)
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    length = np.linalg.norm(normal, axis=1)
    normal /= np.maximum(length, 1e-12)[:, None]
    draw = np.flatnonzero(shown & (length > 1e-12) & (normal @ ahead < 0.0))
    depth = (center[draw] - middle) @ ahead
    order = np.argsort(-depth, kind="stable")
    draw = draw[order]
    light = 0.5 + 0.5 * np.clip(normal[draw] @ np.array([0.33, -0.24, 0.91]), 0.0, 1.0)
    shade = np.clip(color[draw] * light[:, None], 0, 255).astype(np.uint8).tolist()
    offset = tri[draw] - middle
    scale = size / (2.1 * reach)
    points = np.stack([size / 2.0 + (offset @ right) * scale, size / 2.0 - (offset @ up) * scale], axis=-1)
    points = np.round(points * 16.0).astype(np.int32)  # four binary digits after the point

    picture = np.zeros((size, size, 3), dtype=np.uint8)
    filled, support = np.zeros((size, size), dtype=np.uint8), np.zeros((size, size), dtype=np.uint8)
    marked, on_top = found.faces[draw], np.zeros((size, size), dtype=np.uint8)
    for i in range(len(draw)):
        cv2.fillConvexPoly(picture, points[i], shade[i], cv2.LINE_8, 4)
        cv2.fillConvexPoly(filled, points[i], 255, cv2.LINE_8, 4)
        cv2.fillConvexPoly(on_top, points[i], 255 if marked[i] else 0, cv2.LINE_8, 4)
        if marked[i]:
            cv2.fillConvexPoly(support, points[i], 255, cv2.LINE_8, 4)
    hidden = np.where(on_top == 0, support, 0).astype(np.uint8)
    hidden = cv2.morphologyEx(hidden, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    picture[hidden] = (0.6 * picture[hidden] + 0.4 * mark).astype(np.uint8)
    rows, cols = np.flatnonzero(filled.any(axis=1)), np.flatnonzero(filled.any(axis=0))
    if not len(rows):
        raise ValueError("Nothing to draw")
    window = np.s_[rows[0] : rows[-1] + 1, cols[0] : cols[-1] + 1]
    ok, png = cv2.imencode(".png", np.dstack([picture[window][..., ::-1], filled[window]]))
    if not ok:
        raise ValueError("The picture could not be written")
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {path.name}")
    _write_bytes(path, png.tobytes())
    return name
