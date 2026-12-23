# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mesh edits: every operation on simple shapes whose right answer is known."""

import math

import numpy as np
import pytest
import trimesh

from backend.mesh_edit import MeshEditError, apply_operations, describe_selection, validate_operations, validate_selection

OFFSET = np.array([30.0, -20.0, 5.0])  # parts are rarely centred, so the tests are not either


def _view_proj(eye, target, up=(0.0, 0.0, 1.0), fov=40.0, near=1.0, far=2000.0):
    """The same matrix Three.js makes: column-major, STL mm to clip space."""
    eye, target = np.array(eye, dtype=float), np.array(target, dtype=float)
    back = (eye - target) / np.linalg.norm(eye - target)
    right = np.cross(up, back)
    right /= np.linalg.norm(right)
    view = np.eye(4)
    view[:3, :3] = [right, np.cross(back, right), back]
    view[:3, 3] = -view[:3, :3] @ eye
    f = 1.0 / math.tan(math.radians(fov) / 2.0)
    proj = np.array([
        [f, 0, 0, 0], [0, f, 0, 0],
        [0, 0, (far + near) / (near - far), 2 * far * near / (near - far)], [0, 0, -1, 0],
    ])
    return proj @ view


def _lasso(corners, matrix, depth="through", reverse=False):
    """Draw a loop on screen through these places in the model."""
    clip = np.c_[np.array(corners, dtype=float), np.ones(len(corners))] @ matrix.T
    loop = (clip[:, :2] / clip[:, 3:]).tolist()
    return {"kind": "lasso", "polygon": loop[::-1] if reverse else loop, "view_proj": matrix.T.ravel().tolist(), "depth": depth}


def _save(tmp_path, *meshes):
    mesh = trimesh.boolean.union(list(meshes), engine="manifold") if len(meshes) > 1 else meshes[0]
    mesh.apply_translation(OFFSET)
    path = tmp_path / "model.stl"
    mesh.export(path)
    return path


def _box(size, center):
    return trimesh.creation.box(size, trimesh.transformations.translation_matrix(center))


def _at(x, y, z):
    return (OFFSET + [x, y, z]).tolist()


def _run(src, *operations):
    before = src.read_bytes()
    dst = src.with_name("edited.stl")
    report = apply_operations(src, dst, list(operations))
    assert src.read_bytes() == before
    mesh = trimesh.load(str(dst), force="mesh")
    assert mesh.is_watertight and report["is_watertight"]
    assert sorted(p.name for p in src.parent.iterdir()) == ["edited.stl", "model.stl"]
    return report, mesh


@pytest.fixture
def two_posts(tmp_path):
    """A plate with two posts, one behind the other when seen from -Y."""
    return _save(tmp_path, _box([60, 60, 10], [0, 0, 5]), _box([10, 10, 30], [0, -20, 20]), _box([10, 10, 30], [0, 20, 20]))


FRONT = _view_proj(_at(0, -300, 20), _at(0, 0, 20))


def _around_posts(depth, **kwargs):
    # A loop in the plane y = 0, clear of both posts and above the plate
    return _lasso([_at(-12, 0, 12), _at(12, 0, 12), _at(12, 0, 45), _at(-12, 0, 45)], FRONT, depth, **kwargs)


@pytest.mark.parametrize("reverse", [False, True])
def test_remove_region_through_takes_everything_behind_the_loop(two_posts, reverse):
    report, mesh = _run(two_posts, {"op": "remove_region", "selection": _around_posts("through", reverse=reverse)})
    assert mesh.bounds[1, 2] - OFFSET[2] < 13.5
    assert report["volume_removed_cm3"] == pytest.approx(2 * 100 * 23 / 1000, rel=0.06)
    assert report["volume_added_cm3"] == 0
    assert np.allclose(mesh.bounds[0], OFFSET + [-30, -30, 0], atol=1e-3)


def test_remove_region_front_leaves_what_is_behind(two_posts):
    _, mesh = _run(two_posts, {"op": "remove_region", "selection": _around_posts("front")})
    top = mesh.vertices[mesh.vertices[:, 2] > OFFSET[2] + 15] - OFFSET
    assert len(top) and top[:, 1].min() > 0  # only the far post is still tall
    assert mesh.bounds[1, 2] == pytest.approx(OFFSET[2] + 35, abs=1e-3)


def test_lasso_next_to_the_part_is_refused(two_posts):
    miss = _lasso([_at(100, 0, 0), _at(110, 0, 0), _at(110, 0, 10)], FRONT)
    with pytest.raises(MeshEditError, match="does not touch"):
        apply_operations(two_posts, two_posts.with_name("out.stl"), [{"op": "remove_region", "selection": miss}])
    assert not two_posts.with_name("out.stl").exists()


def test_removing_everything_is_refused(two_posts):
    everything = _lasso([_at(-90, 0, -50), _at(90, 0, -50), _at(90, 0, 90), _at(-90, 0, 90)], FRONT)
    with pytest.raises(MeshEditError, match="whole part"):
        apply_operations(two_posts, two_posts.with_name("out.stl"), [{"op": "remove_region", "selection": everything}])


def test_cut_plane_keeps_the_side_the_normal_points_to(two_posts):
    _, mesh = _run(two_posts, {"op": "cut_plane", "point": _at(0, 0, 4), "normal": [0, 0, 3]})
    assert np.allclose(mesh.bounds[:, 2], OFFSET[2] + [4, 35], atol=1e-3)


def test_hole_through_has_the_asked_size(tmp_path):
    src = _save(tmp_path, _box([40, 40, 10], [0, 0, 5]))
    report, mesh = _run(src, {"op": "hole", "point": _at(5, 3, 10), "direction": [0, 0, -1], "diameter_mm": 12})
    assert report["volume_removed_cm3"] == pytest.approx(math.pi * 36 * 10 / 1000, rel=0.002)
    assert mesh.euler_number == 0  # one hole goes all the way through
    ring = mesh.section([0, 0, 1], _at(0, 0, 5)).discrete
    hole = min(ring, key=lambda loop: np.ptp(loop[:, 0]))
    assert np.ptp(hole[:, 0]) == pytest.approx(12, abs=0.02)
    assert np.allclose((hole[:, :2].max(axis=0) + hole[:, :2].min(axis=0)) / 2 - OFFSET[:2], [5, 3], atol=0.01)


def test_blind_hole_stops_at_its_depth_and_says_so_when_it_cannot(tmp_path):
    src = _save(tmp_path, _box([40, 40, 10], [0, 0, 5]))
    hole = {"op": "hole", "point": _at(0, 0, 10), "direction": [0, 0, -1], "diameter_mm": 5}
    report, mesh = _run(src, {**hole, "depth_mm": 4})
    assert report["volume_removed_cm3"] == pytest.approx(math.pi * 6.25 * 4 / 1000, rel=0.01)
    assert mesh.euler_number == 2 and report["warnings"] == []
    report, _ = _run(src, {**hole, "depth_mm": 15})
    assert "all the way through" in report["warnings"][0]


def test_hole_beside_the_part_is_refused(tmp_path):
    src = _save(tmp_path, _box([40, 40, 10], [0, 0, 5]))
    with pytest.raises(MeshEditError, match="misses"):
        apply_operations(src, tmp_path / "out.stl", [
            {"op": "hole", "point": _at(80, 0, 10), "direction": [0, 0, -1], "diameter_mm": 5}
        ])


@pytest.mark.parametrize("shape,size,volume", [("cylinder", [8, 12], math.pi * 16 * 12), ("box", [8, 6, 12], 576.0)])
def test_add_shape_stands_on_the_surface(tmp_path, shape, size, volume):
    src = _save(tmp_path, _box([40, 40, 10], [0, 0, 5]))
    report, mesh = _run(src, {"op": "add_shape", "shape": shape, "point": _at(0, 0, 10), "direction": [0, 0, 1], "size_mm": size})
    assert report["dimensions_after_mm"] == {"x": 40.0, "y": 40.0, "z": 22.0}
    assert report["volume_added_cm3"] == pytest.approx(volume / 1000, rel=0.002)
    assert report["warnings"] == [] and mesh.body_count == 1


def test_smooth_region_flattens_bumps_only_inside_the_loop(tmp_path):
    plate = trimesh.creation.box([60, 60, 10])
    for _ in range(5):
        plate = plate.subdivide()
    top = np.isclose(plate.vertices[:, 2], 5) & (np.abs(plate.vertices[:, :2]) < 29).all(axis=1)
    plate.vertices[top, 2] += np.random.default_rng(1).uniform(-0.8, 0.8, top.sum())
    src = _save(tmp_path, plate)
    above = _view_proj(_at(0, 0, 300), _at(0, 0, 0), up=(0, 1, 0))
    circle = [_at(18 * math.cos(a), 18 * math.sin(a), 5) for a in np.linspace(0, 2 * math.pi, 48, endpoint=False)]
    _, mesh = _run(src, {"op": "smooth_region", "selection": _lasso(circle, above), "strength": 1.0})
    v = mesh.vertices - OFFSET
    r, upper = np.linalg.norm(v[:, :2], axis=1), v[:, 2] > 0
    assert v[upper & (r < 10), 2].std() < 0.15
    assert v[upper & (r > 21) & (np.abs(v[:, :2]).max(axis=1) < 28), 2].std() > 0.35
    assert np.allclose(mesh.bounds[0] - OFFSET, [-30, -30, -5], atol=1e-3)
    assert np.allclose(v[~upper & (np.abs(v[:, :2]).max(axis=1) < 29), 2], -5, atol=1e-3)  # the far side is untouched


def test_operations_run_in_order(tmp_path):
    src = _save(tmp_path, _box([40, 40, 10], [0, 0, 5]))
    _, mesh = _run(
        src,
        {"op": "add_shape", "shape": "cylinder", "point": _at(0, 0, 10), "direction": [0, 0, 1], "size_mm": [20, 10]},
        {"op": "hole", "point": _at(0, 0, 20), "direction": [0, 0, -1], "diameter_mm": 6},
    )
    assert mesh.euler_number == 0
    assert mesh.volume == pytest.approx(16000 + math.pi * (100 * 10 - 9 * 20), rel=0.002)


def test_crumbs_go_and_big_pieces_are_reported(tmp_path):
    src = _save(tmp_path, _box([40, 40, 10], [0, 0, 5]), _box([1, 1, 4], [15, 15, 12]), _box([4, 4, 30], [0, 0, 20]))
    # Cuts the thin spike and the post off the plate: the spike is a crumb, the post is a real piece
    level = _lasso([_at(-25, 0, 10.5), _at(25, 0, 10.5), _at(25, 0, 12), _at(-25, 0, 12)], FRONT)
    report, mesh = _run(src, {"op": "remove_region", "selection": level})
    assert report["pieces_dropped"] == 1 and mesh.body_count == 2
    assert any("2 separate pieces" in w for w in report["warnings"])


def test_model_with_a_gap_is_closed_in_place(tmp_path):
    plate = _box([40, 40, 10], [0, 0, 5]).subdivide().subdivide()
    keep = np.ones(len(plate.faces), dtype=bool)
    keep[np.flatnonzero(plate.face_normals[:, 2] < -0.9)[:3]] = False
    plate.update_faces(keep)
    src = _save(tmp_path, plate)
    report, mesh = _run(src, {"op": "hole", "point": _at(0, 0, 10), "direction": [0, 0, -1], "diameter_mm": 6})
    assert report["warnings"]
    assert np.allclose(mesh.bounds, OFFSET + np.array([[-20, -20, 0], [20, 20, 10]]), atol=0.5)


def test_describe_lasso_gives_size_place_and_plane(two_posts):
    info = describe_selection(two_posts, _around_posts("front"))
    assert info["size_mm"][0] == pytest.approx(10, abs=0.1)
    assert np.allclose(info["normal"], [0, -1, 0], atol=0.05)
    assert info["is_flat"] and info["center"][1] == pytest.approx(OFFSET[1] - 25, abs=0.1)


def test_describe_small_lasso_on_a_large_flat_face(tmp_path):
    """After a flat cut a whole face can be two triangles, far larger than the loop."""
    src = _save(tmp_path, _box([40, 40, 10], [0, 0, 5]))
    above = _view_proj(_at(0, -200, 200), _at(0, 0, 10))
    info = describe_selection(src, _lasso([_at(x, y, 10) for x, y in [(8, 8), (12, 8), (12, 12), (8, 12)]], above))
    assert np.allclose(info["center"], _at(10, 10, 10), atol=0.3) and np.allclose(info["normal"], [0, 0, 1], atol=1e-3)
    assert info["is_flat"] and np.allclose(info["plane"]["normal"], [0, 0, 1], atol=1e-3)


def test_describe_point_on_a_round_part_is_not_flat(tmp_path):
    ball = trimesh.creation.icosphere(subdivisions=4, radius=20)
    src = _save(tmp_path, ball, _box([2, 2, 2], [0, 0, 0]))
    info = describe_selection(src, {"kind": "point", "point": _at(0, 0, 20), "normal": [0, 0, 1]})
    assert np.allclose(info["center"], _at(0, 0, 20), atol=0.1)
    assert np.allclose(info["normal"], [0, 0, 1], atol=0.05)


BAD_LASSO = {"kind": "lasso", "polygon": [[0, 0], [1, 0]], "view_proj": [1.0] * 16}


@pytest.mark.parametrize("operations", [
    None, [], "hole", [{"op": "explode"}], [{"op": ["hole"]}], [None],
    [{"op": "hole", "point": [0, 0, 0], "direction": [0, 0, 0], "diameter_mm": 5}],
    [{"op": "hole", "point": [0, 0, float("nan")], "direction": [0, 0, 1], "diameter_mm": 5}],
    [{"op": "hole", "point": [0, 0, 0], "direction": [0, 0, 1], "diameter_mm": True}],
    [{"op": "hole", "point": [0, 0, 0], "direction": [0, 0, 1], "diameter_mm": -4}],
    [{"op": "add_shape", "shape": "cone", "point": [0, 0, 0], "direction": [0, 0, 1], "size_mm": [1, 2]}],
    [{"op": "add_shape", "shape": "box", "point": [0, 0, 0], "direction": [0, 0, 1], "size_mm": [1, 2]}],
    [{"op": "remove_region", "selection": BAD_LASSO}],
    [{"op": "remove_region", "selection": {**BAD_LASSO, "polygon": [[0, 0], [1, 0], [1, 1]]}}],  # no inverse
    [{"op": "remove_region", "selection": {"kind": "point", "point": [0, 0, 0], "normal": [0, 0, 1]}}],
    [{"op": "cut_plane", "point": [0, 0, 0], "normal": [0, 0, 1]}] * 11,
])
def test_bad_operations_are_refused(operations):
    with pytest.raises(MeshEditError):
        validate_operations(operations)


def test_validation_keeps_only_known_fields():
    clean = validate_operations([{"op": "cut_plane", "point": [1, 2, 3], "normal": [0, 0, 2], "code": "import os"}])
    assert clean == [{"op": "cut_plane", "point": [1.0, 2.0, 3.0], "normal": [0.0, 0.0, 1.0]}]
    assert validate_operations(clean) == clean
    point = {"kind": "point", "point": [1, 2, 3], "normal": [0, 1, 0]}
    assert validate_selection({**point, "extra": 1}) == {"kind": "point", "point": [1.0, 2.0, 3.0], "normal": [0.0, 1.0, 0.0]}


def test_rigid_transform_js_helpers_and_viewer_wiring():
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    js_path = root / "frontend" / "assets" / "mesh_edit_logic.js"
    script = f"""
const assert = require("assert");
const {{ parseRigid4x4, invertRigid4x4, rowMajorToColMajor }} = require({str(js_path)!r});

const a = -25.21 * Math.PI / 180;
const c = Math.cos(a), s = Math.sin(a);
const m = [
  [c, -s, 0, 3.25],
  [s, c, 0, -4.5],
  [0, 0, 1, 0.75],
  [0, 0, 0, 1],
];
const parsed = parseRigid4x4(m);
assert.ok(parsed);
const inv = invertRigid4x4(parsed);
for (let r = 0; r < 4; r++) {{
  for (let col = 0; col < 4; col++) {{
    let sum = 0;
    for (let k = 0; k < 4; k++) sum += parsed[r][k] * inv[k][col];
    assert.ok(Math.abs(sum - (r === col ? 1 : 0)) < 1e-6);
  }}
}}
const cm = rowMajorToColMajor(inv);
assert.strictEqual(cm.length, 16);
assert.strictEqual(cm[12], inv[0][3]);
assert.strictEqual(cm[13], inv[1][3]);
assert.strictEqual(cm[14], inv[2][3]);
assert.strictEqual(cm[15], 1);

// Reject reflection, scale, bad bottom row, booleans, strings, NaN
assert.strictEqual(parseRigid4x4([[-1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]), null);
assert.strictEqual(parseRigid4x4([[2,0,0,0],[0,2,0,0],[0,0,2,0],[0,0,0,1]]), null);
assert.strictEqual(parseRigid4x4([[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,2]]), null);
assert.strictEqual(parseRigid4x4([[true,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]), null);
assert.strictEqual(parseRigid4x4([["1",0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]), null);
assert.strictEqual(parseRigid4x4([[NaN,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]), null);
assert.strictEqual(parseRigid4x4(null), null);
console.log("RIGID_JS_OK");
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert "RIGID_JS_OK" in proc.stdout

    js_src = (
        (root / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
        + "\n"
        + (root / "frontend" / "assets" / "js" / "viewport3d.js").read_text(encoding="utf-8")
    )
    assert "keepCamera" in js_src
    assert "alignedPair" in js_src
    assert "preTransform" in js_src
    assert "parseRigid4x4" in js_src
    assert "shownBox = null;" in js_src
