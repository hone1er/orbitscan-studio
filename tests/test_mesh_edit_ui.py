# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scan editing in the 3D view: the place the user points at must be the place that gets cut."""

from __future__ import annotations

import json
import math
import random
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import trimesh
from shapely.geometry import Polygon

from backend.mesh_edit import apply_operations

ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "frontend" / "index.html"
JS_DIR = ROOT / "frontend" / "assets" / "js"
LOGIC_JS = ROOT / "frontend" / "assets" / "mesh_edit_logic.js"


def _run_js(body: str, data: object) -> object:
    """Run `body` in Node with the shipped module as `M` and `data` as `input`; returns what it passes to `done`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = (
        f"const M = require({json.dumps(str(LOGIC_JS))});"
        "const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "const done = (v) => process.stdout.write(JSON.stringify(v));" + body
    )
    res = subprocess.run([node, "-e", js], input=json.dumps(data), capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# A lopsided part, away from the origin, so a swapped axis or a missing shift cannot cancel out
STL_MIN, STL_MAX = np.array([12.0, -71.0, 4.5]), np.array([93.0, -8.0, 151.0])


def _camera(eye: list[float], target: list[float], fov_deg: float, aspect: float) -> tuple[np.ndarray, np.ndarray]:
    """Textbook perspective projection and look-at matrices (row-major), written without Three.js."""
    near, far = 0.5, 5000.0
    f = 1 / math.tan(math.radians(fov_deg) / 2)
    proj = np.array([
        [f / aspect, 0, 0, 0],
        [0, f, 0, 0],
        [0, 0, (far + near) / (near - far), 2 * far * near / (near - far)],
        [0, 0, -1, 0],
    ])
    back = np.subtract(eye, target)
    back = back / np.linalg.norm(back)
    right = np.cross([0, 1, 0], back)
    right /= np.linalg.norm(right)
    rot = np.array([right, np.cross(back, right), back])
    view = np.eye(4)
    view[:3, :3], view[:3, 3] = rot, -rot @ np.array(eye)
    return proj, view


def _shown_at(p: np.ndarray) -> np.ndarray:
    """Where the 3D view draws an STL point: turned upright (Z up becomes Y up), centered, standing on the grid."""
    center = (STL_MIN + STL_MAX) / 2
    return np.array([p[0] - center[0], p[2] - STL_MIN[2], center[1] - p[1]])


def test_points_survive_the_trip_between_stl_and_screen_both_ways() -> None:
    rng = np.random.default_rng(7)
    points = np.vstack([STL_MIN, STL_MAX, rng.uniform(STL_MIN, STL_MAX, (40, 3))])
    normals = rng.normal(size=(len(points), 3))
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    proj, view = _camera([160.0, 95.0, -40.0], [3.0, 60.0, 5.0], 42, 1.7)
    shown = np.array([_shown_at(p) for p in points])
    shown_normals = np.column_stack([normals[:, 0], normals[:, 2], -normals[:, 1]])

    out = _run_js(
        """
        const m = M.stlToViewMatrix(input.min, input.max);
        done({
          view_proj: M.stlToClipMatrix(input.proj, input.view, m),
          points: input.shown.map(p => M.viewToStlPoint(m, p)),
          normals: input.shownNormals.map(n => M.viewToStlDirection(m, n)),
        });
        """,
        {
            "min": STL_MIN.tolist(), "max": STL_MAX.tolist(),
            "proj": proj.T.ravel().tolist(), "view": view.T.ravel().tolist(),  # column-major, like Three.js
            "shown": shown.tolist(), "shownNormals": shown_normals.tolist(),
        },
    )

    # View back to STL: a tapped point and its normal
    np.testing.assert_allclose(out["points"], points, atol=1e-9)
    np.testing.assert_allclose(out["normals"], normals, atol=1e-9)

    # STL to screen: what the server computes from `view_proj` is where the view drew the point
    view_proj = np.array(out["view_proj"]).reshape(4, 4, order="F")
    from_server = (view_proj @ np.column_stack([points, np.ones(len(points))]).T).T
    on_screen = (proj @ view @ np.column_stack([shown, np.ones(len(shown))]).T).T
    np.testing.assert_allclose(from_server[:, :3] / from_server[:, 3:], on_screen[:, :3] / on_screen[:, 3:], atol=1e-9)
    assert (from_server[:, 3] > 0).all()  # in front of the camera


def _strokes() -> list[list[list[float]]]:
    """Loops the way people draw them: wobbly, not closed, overshooting, doubled, or as a figure of eight."""
    rng = random.Random(3)
    strokes = []
    for i in range(300):
        turns = rng.choice([0.8, 0.97, 1.0, 1.08, 1.3, 2.1])
        steps = rng.randint(12, 900)
        cx, cy, rx, ry = rng.uniform(150, 650), rng.uniform(100, 350), rng.uniform(20, 200), rng.uniform(20, 140)
        wobble, phase = rng.choice([0, 1, 3]) * min(rx, ry) / 60, rng.uniform(0, 6)
        eight = i % 10 == 0
        snap = i % 3 == 0  # mouse: whole pixels, so points and lines coincide exactly
        stroke = []
        for k in range(steps):
            a = phase + turns * 2 * math.pi * k / steps
            x = cx + rx * math.cos(a) + rng.uniform(-wobble, wobble)
            y = cy + ry * math.sin(2 * a if eight else a) + rng.uniform(-wobble, wobble)
            stroke.append([round(x), round(y)] if snap else [x, y])
        strokes.append(stroke)
    return strokes


def test_hand_drawn_loops_become_valid_polygons() -> None:
    width, height = 800, 460
    strokes = _strokes()
    loops = _run_js("done(input.map(s => M.loopFromStroke(s, 800, 460)))", strokes)
    for i, (stroke, loop) in enumerate(zip(strokes, loops, strict=True)):
        assert loop is not None, i
        assert 3 <= len(loop) <= 256 and loop[0] != loop[-1], i
        assert all(-1 <= c <= 1 for p in loop for c in p), i
        drawn = Polygon(loop)
        assert drawn.is_valid, i
        # It is the loop that was drawn, not a scrap of it: compare with everything the line encloses
        if i % 10 == 0:
            continue  # only one half of a figure of eight can be kept
        px = Polygon([((x + 1) / 2 * width, (1 - y) / 2 * height) for x, y in loop])
        inside = [p for p in stroke if 0 <= p[0] <= width and 0 <= p[1] <= height]
        meant = Polygon(inside).convex_hull
        assert px.area > 0.6 * meant.area, (i, px.area, meant.area)


def test_a_loop_keeps_its_place_and_its_size() -> None:
    # Clockwise from the top left corner, with a tail that overshoots the start
    stroke = [[200, 115], [600, 115], [600, 345], [200, 345], [200, 100]]
    loop = _run_js("done(M.loopFromStroke(input, 800, 460))", stroke)
    assert Polygon(loop).symmetric_difference(Polygon([(-0.5, 0.5), (0.5, 0.5), (0.5, -0.5), (-0.5, -0.5)])).area < 1e-3


@pytest.mark.parametrize("stroke", [[], [[5, 5]], [[5, 5], [90, 90]], [[5, 5], [90, 90], [5, 5]], [[5, 5], [9, 5], [9, 9], [5, 9]]])
def test_a_line_that_encloses_nothing_is_not_a_loop(stroke: list) -> None:
    assert _run_js("done(M.loopFromStroke(input, 800, 460))", stroke) is None


def test_hole_direction_ignores_scan_noise_and_the_far_side_of_a_wall() -> None:
    rng = np.random.default_rng(1)
    tilt = np.array([0.3, 0.2, 1.0]) / np.linalg.norm([0.3, 0.2, 1.0])
    side = np.cross(tilt, [1, 0, 0])
    side /= np.linalg.norm(side)
    up = np.cross(tilt, side)
    size = 30
    grid = np.array([[(i * side + j * up) * 0.5 + tilt * rng.normal(0, 0.06) for j in range(size)] for i in range(size)])
    tris = []
    for i in range(size - 1):
        for j in range(size - 1):
            a, b, c, d = grid[i, j], grid[i + 1, j], grid[i + 1, j + 1], grid[i, j + 1]
            tris += [[a, b, c], [a, c, d], [a - 2 * tilt, c - 2 * tilt, b - 2 * tilt]]  # the last one is the back of a thin wall
    tris = np.array(tris)
    middle = grid[size // 2, size // 2]
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    near = [n for t, n in zip(tris, normals, strict=True) if np.linalg.norm(t.mean(0) - middle) < 1.5 and n @ tilt > 0]
    worst = min(near, key=lambda n: n @ tilt)

    got = np.array(_run_js(
        "done(M.averageNormal(input.tris, input.point, input.hit, 5))",
        {"tris": tris.ravel().tolist(), "point": middle.tolist(), "hit": worst.tolist()},
    ))
    off = lambda n: math.degrees(math.acos(min(1.0, float(n @ tilt))))  # noqa: E731
    assert off(worst) > 5 and off(got) < 1.5

    # One big triangle: its own normal is the answer
    flat = [0, 0, 0, 900, 0, 0, 0, 900, 0]
    assert _run_js("done(M.averageNormal(input, [5, 5, 0], [0, 0, 1], 2))", flat) == [0, 0, 1]


def test_an_older_state_never_replaces_a_newer_one() -> None:
    cases = [({"seq": 4}, {"seq": 5}, True), ({"seq": 5}, {"seq": 5}, False), ({"seq": 6}, {"seq": 5}, False), ({"seq": 0}, None, False)]
    assert _run_js("done(input.map(([n, c]) => M.isOlderState(n, c)))", [c[:2] for c in cases]) == [c[2] for c in cases]


def test_a_drawn_circle_and_a_tap_cut_the_part_where_the_user_pointed(tmp_path: Path) -> None:
    """The whole way: where the view shows a post, through the page's code, to what is gone from the saved STL."""

    def box(size: list[float], center: list[float]) -> trimesh.Trimesh:
        mesh = trimesh.creation.box(size)
        mesh.apply_translation(center)
        return mesh

    # A plate with a post near two opposite corners, so a mirrored or turned view would take the wrong one
    size = STL_MAX - STL_MIN
    plate = box([size[0], size[1], 10], [*(STL_MIN + size / 2)[:2], STL_MIN[2] + 5])
    tall = box([10, 10, size[2] - 5], [STL_MIN[0] + 12, STL_MIN[1] + 12, STL_MIN[2] + 5 + (size[2] - 5) / 2])
    short = box([10, 10, 60], [STL_MAX[0] - 12, STL_MAX[1] - 12, STL_MIN[2] + 35])
    src, dst = tmp_path / "part.stl", tmp_path / "edited.stl"
    trimesh.boolean.union([plate, tall, short], engine="manifold").export(src)

    width, height = 800, 460
    proj, view = _camera([190.0, 150.0, 260.0], [0.0, 60.0, 0.0], 42, width / height)

    def pixel(p: list[float]) -> list[float]:
        clip = proj @ view @ np.append(_shown_at(np.array(p)), 1)
        return [(clip[0] / clip[3] + 1) / 2 * width, (1 - clip[1] / clip[3]) / 2 * height]

    corners = [[x, y, z] for x in short.bounds[:, 0] for y in short.bounds[:, 1] for z in (STL_MIN[2] + 18, short.bounds[1, 2])]
    xs, ys = zip(*(pixel(c) for c in corners), strict=True)
    stroke = [[min(xs) - 3, min(ys) - 3], [max(xs) + 3, min(ys) - 3], [max(xs) + 3, max(ys)], [min(xs) - 3, max(ys)]]
    tapped = [STL_MAX[0] - 30, STL_MIN[1] + 10, STL_MIN[2] + 10]  # on top of the plate
    sent = _run_js(
        """
        const m = M.stlToViewMatrix(input.min, input.max);
        done({
          lasso: {
            kind: "lasso", depth: "front", polygon: M.loopFromStroke(input.stroke, input.width, input.height),
            view_proj: M.stlToClipMatrix(input.proj, input.view, m),
          },
          point: M.viewToStlPoint(m, input.tapped), normal: M.viewToStlDirection(m, [0, 1, 0]),
        });
        """,
        {
            "min": STL_MIN.tolist(), "max": STL_MAX.tolist(), "stroke": stroke, "width": width, "height": height,
            "proj": proj.T.ravel().tolist(), "view": view.T.ravel().tolist(), "tapped": _shown_at(np.array(tapped)).tolist(),
        },
    )
    apply_operations(src, dst, [
        {"op": "remove_region", "selection": sent["lasso"]},
        {"op": "hole", "point": sent["point"], "direction": [-v for v in sent["normal"]], "diameter_mm": 8, "depth_mm": None},
    ])

    after = trimesh.load(dst, force="mesh")
    assert after.bounds[1][2] == pytest.approx(STL_MAX[2], abs=0.01)  # the tall post still stands
    near_short = np.abs(after.vertices[:, :2] - short.bounds.mean(axis=0)[:2]).max(axis=1) < 8
    assert after.vertices[near_short, 2].max() < STL_MIN[2] + 25  # the circled one is cut off
    wall = np.abs(np.hypot(after.vertices[:, 0] - tapped[0], after.vertices[:, 1] - tapped[1]) - 4) < 0.05
    assert after.vertices[wall, 2].min() == pytest.approx(STL_MIN[2], abs=0.01)
    assert after.vertices[wall, 2].max() == pytest.approx(tapped[2], abs=0.01)


def test_the_page_uses_one_transform_for_the_model_and_its_preview() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert '<script src="/assets/mesh_edit_logic.js' in html
    viewport_js = (JS_DIR / "viewport3d.js").read_text(encoding="utf-8")
    viewport = viewport_js.split("export function createOrbit3DViewport(", 1)[1]
    assert viewport.count("geom.applyMatrix4(new THREE.Matrix4().fromArray(stlToView));") >= 2
    assert "rotateX(" not in viewport and "geom.translate(" not in viewport

    app_js = (JS_DIR / "app.js").read_text(encoding="utf-8")
    editor = app_js.split("// Editing the scan (docs/MESH_EDIT.md)", 1)[1].split("let viewerModelMode", 1)[0]
    assert "stlToClipMatrix(camera.projectionMatrix.elements, camera.matrixWorldInverse.elements, stlToView)" in editor
    assert "direction: normal.map(v => -v)" in editor  # into the part
    assert editor.count('"/accept"') == 2  # the Keep button's action, and clearing the text box after it


def test_a_nearly_level_cut_becomes_exactly_level() -> None:
    tilt = lambda deg, sign=1: [math.sin(math.radians(deg)), 0.0, sign * math.cos(math.radians(deg))]  # noqa: E731
    got = _run_js(
        "done(input.map(n => M.levelNormal(n)))",
        [tilt(0), tilt(4.9), tilt(4.9, -1), tilt(5.1), tilt(5.1, -1), [0.0, 1.0, 0.0]],
    )
    assert got[:3] == [[0, 0, 1], [0, 0, 1], [0, 0, -1]]
    np.testing.assert_allclose(got[3:], [tilt(5.1), tilt(5.1, -1), [0, 1, 0]])


@pytest.mark.parametrize("other_side", [False, True])
def test_cut_flat_here_keeps_the_part_on_its_turntable(tmp_path: Path, other_side: bool) -> None:
    """A tap on the turntable's slightly tilted top: the part above stays, with a level base; Other side keeps the turntable."""
    turntable = trimesh.creation.cylinder(radius=60, height=20, sections=96)
    turntable.apply_transform(trimesh.transformations.rotation_matrix(math.radians(1), [1, 0, 0]))  # scanned 1° off level
    turntable.apply_translation([10, -20, 10])
    part = trimesh.creation.cylinder(radius=15, height=50, sections=48)
    part.apply_translation([10, -20, 44])
    src, dst = tmp_path / "scan.stl", tmp_path / "cut.stl"
    trimesh.boolean.union([turntable.subdivide_to_size(4), part], engine="manifold").export(src)

    mesh = trimesh.load(src, force="mesh")
    spot = np.array([45.0, -20.0, 20.0])
    lo, hi = mesh.bounds
    shown = mesh.triangles.reshape(-1, 3)
    shown = np.column_stack([shown[:, 0] - (lo[0] + hi[0]) / 2, shown[:, 2] - lo[2], (lo[1] + hi[1]) / 2 - shown[:, 1]])
    hits = mesh.ray.intersects_location([spot + [0, 0, 50]], [[0, 0, -1]])[0]
    hit = hits[hits[:, 2].argmax()]  # the top of the turntable, where the user taps
    sent = _run_js(
        """
        const m = M.stlToViewMatrix(input.min, input.max);
        const shownHit = [input.hit[0] - (input.min[0] + input.max[0]) / 2, input.hit[2] - input.min[2], (input.min[1] + input.max[1]) / 2 - input.hit[1]];
        const normal = M.viewToStlDirection(m, M.averageNormal(input.tris, shownHit, [0, 1, 0], 6));
        done({ point: M.viewToStlPoint(m, shownHit), normal: M.levelNormal(normal), raw: normal });
        """,
        {"min": lo.tolist(), "max": hi.tolist(), "tris": shown.ravel().tolist(), "hit": hit.tolist()},
    )
    assert sent["raw"] != [0, 0, 1] and sent["normal"] == [0, 0, 1]
    normal = [-v for v in sent["normal"]] if other_side else sent["normal"]
    apply_operations(src, dst, [{"op": "cut_plane", "point": sent["point"], "normal": normal}])

    after = trimesh.load(dst, force="mesh")
    if other_side:  # the turntable, shaved flat
        assert after.bounds[1][2] == pytest.approx(hit[2], abs=1e-4)
        assert after.bounds[1][0] - after.bounds[0][0] == pytest.approx(120, abs=0.5)
    else:  # the part, standing on a level base the size of its foot
        assert after.bounds[0][2] == pytest.approx(hit[2], abs=1e-4)
        assert after.bounds[1][2] == pytest.approx(69, abs=1e-4)
        assert np.isclose(after.vertices[:, 2], hit[2]).sum() >= 48
        # Level, not along the tilted top: where the top rises above the cut, a sliver of the turntable stays
        sliver = after.vertices[np.hypot(after.vertices[:, 0] - 10, after.vertices[:, 1] + 20) > 16]
        assert sliver[:, 2].max() - hit[2] < 60 * math.tan(math.radians(1)) + 0.05
