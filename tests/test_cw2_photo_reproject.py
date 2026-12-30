# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for CW-2: calibrated CAD-over-photo reprojection, meshkit tool registration, and design-intent review packets."""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys
import types

import cv2
import numpy as np
from PIL import Image
import pytest
import trimesh

from meshkit.bundle import build_review_packet, record_review, verify_deliverables_bundle
from meshkit.ledger import init_run
from meshkit.mcp_server import _tool_input_schema
from meshkit.photo_reproject import reproject_cad_on_photos
from meshkit.tools import TOOLS, call_tool


def _look_at_world_to_cam(cam_pos: np.ndarray, target: np.ndarray, world_up: np.ndarray | None = None) -> np.ndarray:
    """Build an OpenCV world-to-cam 4x4 matrix (+X right, +Y down, +Z forward toward target)."""
    up = np.array([0.0, 0.0, 1.0], dtype=np.float64) if world_up is None else np.asarray(world_up, dtype=np.float64)
    z_axis = np.asarray(target, dtype=np.float64) - np.asarray(cam_pos, dtype=np.float64)
    z_axis /= np.linalg.norm(z_axis)
    if abs(float(np.dot(z_axis, up))) > 0.99:
        up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    x_axis = np.cross(z_axis, up)
    x_axis /= np.linalg.norm(x_axis)
    # OpenCV +Y points down in image plane
    y_axis = np.cross(z_axis, x_axis)
    y_axis /= np.linalg.norm(y_axis)
    R = np.vstack([x_axis, y_axis, z_axis])
    t = -(R @ np.asarray(cam_pos, dtype=np.float64))
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = R
    T[:3, 3] = t
    return T


def _render_synthetic_photo(
    mesh: trimesh.Trimesh,
    K: np.ndarray,
    T_w2c: np.ndarray,
    width: int,
    height: int,
    *,
    dist_coeffs: np.ndarray | None = None,
    bg_rgb: tuple[int, int, int] = (232, 234, 238),
    fg_rgb: tuple[int, int, int] = (34, 42, 56),
) -> np.ndarray:
    """Render a clean synthetic photo of `mesh` under pinhole (+optional distortion) camera `(K, T_w2c)`."""
    img = np.empty((height, width, 3), dtype=np.uint8)
    img[:, :] = np.asarray(bg_rgb, dtype=np.uint8)

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    R = T_w2c[:3, :3]
    t = T_w2c[:3, 3]
    verts_cam = (verts @ R.T) + t[None, :]

    if dist_coeffs is not None and np.any(np.abs(dist_coeffs) > 1e-12):
        proj, _ = cv2.projectPoints(
            np.ascontiguousarray(verts_cam, dtype=np.float64).reshape(-1, 1, 3),
            np.zeros((3, 1), dtype=np.float64),
            np.zeros((3, 1), dtype=np.float64),
            np.ascontiguousarray(K, dtype=np.float64),
            np.ascontiguousarray(dist_coeffs, dtype=np.float64),
        )
        uv = proj.reshape(-1, 2)
    else:
        z = np.maximum(verts_cam[:, 2:3], 1e-6)
        uv = np.hstack([K[0, 0] * (verts_cam[:, 0:1] / z) + K[0, 2], K[1, 1] * (verts_cam[:, 1:2] / z) + K[1, 2]])

    mask = np.zeros((height, width), dtype=np.uint8)
    for tri_idx in faces:
        if np.all(verts_cam[tri_idx, 2] > 1.0):
            pts = np.rint(uv[tri_idx]).astype(np.int32)
            cv2.fillConvexPoly(mask, pts, 255)
    img[mask > 0] = np.asarray(fg_rgb, dtype=np.uint8)
    return img


def _make_camera_k(width: int = 800, height: int = 600, focal: float = 900.0) -> np.ndarray:
    return np.array(
        [
            [focal, 0.0, width * 0.5],
            [0.0, focal, height * 0.5],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def test_reproject_calibrated_match_passes_and_shrunk_cad_fails(tmp_path: Path) -> None:
    """True 50x80x20 mm CAD passes calibrated photo reprojection; shrunk 35x60x20 mm CAD fails clearly."""
    true_mesh = trimesh.creation.box(extents=[50.0, 80.0, 20.0])
    true_mesh.apply_translation([0.0, 0.0, 10.0])
    true_stl = tmp_path / "true_part.stl"
    true_mesh.export(str(true_stl))

    shrunk_mesh = trimesh.creation.box(extents=[35.0, 60.0, 20.0])
    shrunk_mesh.apply_translation([0.0, 0.0, 10.0])
    shrunk_stl = tmp_path / "shrunk_part.stl"
    shrunk_mesh.export(str(shrunk_stl))

    w, h = 800, 600
    K = _make_camera_k(w, h, focal=950.0)
    target = np.array([0.0, 0.0, 10.0], dtype=np.float64)
    cam_positions = [
        ("Front", np.array([0.0, -240.0, 85.0])),
        ("Side-R", np.array([240.0, 0.0, 85.0])),
        ("Rear-3/4", np.array([-170.0, 170.0, 105.0])),
        ("Top/High", np.array([15.0, -90.0, 235.0])),
    ]

    entries: list[dict[str, object]] = []
    for label, pos in cam_positions:
        T_w2c = _look_at_world_to_cam(pos, target)
        rgb = _render_synthetic_photo(true_mesh, K, T_w2c, w, h)
        p = tmp_path / f"photo_{label.replace('/', '_')}.png"
        Image.fromarray(rgb, mode="RGB").save(p)
        entries.append({"photo_path": str(p), "K": K.tolist(), "T_world_to_cam": T_w2c.tolist(), "label": label})

    out_pass_png = tmp_path / "reproject_pass.png"
    out_pass_json = tmp_path / "reproject_pass.json"
    rep_pass = reproject_cad_on_photos(
        true_stl,
        out_pass_png,
        photo_entries=entries,
        out_json=out_pass_json,
    )

    expected_keys = {
        "ok",
        "out_png",
        "out_json",
        "views_rendered",
        "mean_silhouette_iou",
        "median_contour_px",
        "p90_contour_px",
        "verdict",
        "views",
    }
    assert expected_keys.issubset(rep_pass.keys())
    assert rep_pass["ok"] is True
    assert rep_pass["verdict"] == "pass"
    assert rep_pass["views_rendered"] == 4
    assert rep_pass["mean_silhouette_iou"] is not None and rep_pass["mean_silhouette_iou"] >= 0.92
    assert rep_pass["median_contour_px"] is not None and rep_pass["median_contour_px"] <= 3.0
    assert rep_pass["p90_contour_px"] is not None and rep_pass["p90_contour_px"] <= 5.0
    assert all(v["crease_segments"] > 0 and v["silhouette_segments"] > 0 for v in rep_pass["views"])
    assert all(v["mask_source"] in ("grabcut_chroma", "auto_border_chroma") for v in rep_pass["views"])

    assert out_pass_png.is_file()
    with Image.open(out_pass_png) as sheet:
        # 2x2 grid of >= 960x720 panels
        assert sheet.width >= 2 * 960
        assert sheet.height >= 2 * 720
    assert out_pass_json.is_file()
    assert json.loads(out_pass_json.read_text(encoding="utf-8"))["verdict"] == "pass"

    # Shrunk CAD on the exact same calibrated photos MUST fail
    out_fail_png = tmp_path / "reproject_fail.png"
    rep_fail = reproject_cad_on_photos(shrunk_stl, out_fail_png, photo_entries=entries)
    assert rep_fail["verdict"] == "fail"
    assert rep_fail["ok"] is False
    assert rep_fail["mean_silhouette_iou"] is not None and rep_fail["mean_silhouette_iou"] < 0.72
    assert rep_fail["median_contour_px"] is not None and rep_fail["median_contour_px"] > 10.0


def test_canonical_transform_inverse_and_distortion_projection(tmp_path: Path) -> None:
    """CAD in canonical build frame maps cleanly back via inv(canonical_transform_4x4) with radial distortion."""
    raw_mesh = trimesh.creation.box(extents=[60.0, 40.0, 24.0])
    raw_mesh.apply_translation([12.0, -8.0, 12.0])

    # Build a non-trivial rigid canonical transform (35 deg yaw + translation)
    theta = math.radians(35.0)
    T_canon = np.eye(4, dtype=np.float64)
    T_canon[:3, :3] = np.array(
        [
            [math.cos(theta), -math.sin(theta), 0.0],
            [math.sin(theta), math.cos(theta), 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    T_canon[:3, 3] = np.array([-15.0, 22.0, -5.0], dtype=np.float64)

    canon_mesh = raw_mesh.copy()
    canon_mesh.apply_transform(T_canon)
    canon_stl = tmp_path / "canonical_cad.stl"
    canon_mesh.export(str(canon_stl))

    w, h = 800, 600
    K = _make_camera_k(w, h, focal=900.0)
    dist = np.array([-0.14, 0.05, 0.0, 0.0, 0.0], dtype=np.float64)
    target = np.array([12.0, -8.0, 12.0], dtype=np.float64)

    entries = []
    for label, pos in (
        ("Front", np.array([12.0, -230.0, 90.0])),
        ("Side", np.array([230.0, -8.0, 85.0])),
    ):
        T_w2c = _look_at_world_to_cam(pos, target)
        rgb = _render_synthetic_photo(raw_mesh, K, T_w2c, w, h, dist_coeffs=dist)
        p = tmp_path / f"{label}.png"
        Image.fromarray(rgb, mode="RGB").save(p)
        entries.append(
            {
                "photo_path": str(p),
                "K": K.tolist(),
                "R": T_w2c[:3, :3].tolist(),
                "t": T_w2c[:3, 3].tolist(),
                "dist_coeffs": dist.tolist(),
                "label": label,
            }
        )

    out_png = tmp_path / "canon_reproject.png"
    rep = reproject_cad_on_photos(
        canon_stl,
        out_png,
        photo_entries=entries,
        canonical_transform_4x4=T_canon.tolist(),
    )
    assert rep["verdict"] == "pass"
    assert rep["ok"] is True
    assert rep["mean_silhouette_iou"] is not None and rep["mean_silhouette_iou"] >= 0.90
    assert rep["median_contour_px"] is not None and rep["median_contour_px"] <= 4.0


def test_session_dir_diverse_view_selection(tmp_path: Path) -> None:
    """Resolves calibrated camera_pose/camera_calibration from session_dir/session.json across diverse angles."""
    mesh = trimesh.creation.box(extents=[55.0, 75.0, 22.0])
    mesh.apply_translation([0.0, 0.0, 11.0])
    cad_stl = tmp_path / "cad.stl"
    mesh.export(str(cad_stl))

    sdir = tmp_path / "scan_session"
    frames_dir = sdir / "frames"
    frames_dir.mkdir(parents=True)

    w, h = 640, 480
    K = _make_camera_k(w, h, focal=760.0)
    target = np.array([0.0, 0.0, 11.0], dtype=np.float64)

    # Create 12 frames at Low (8 deg), Mid (28 deg), and High (68 deg) elevations
    frames_meta = []
    idx = 0
    for el_deg in (8.0, 28.0, 68.0):
        for az_deg in (0.0, 90.0, 180.0, 270.0):
            el = math.radians(el_deg)
            az = math.radians(az_deg)
            radius = 230.0
            pos = target + radius * np.array(
                [math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)],
                dtype=np.float64,
            )
            T_w2c = _look_at_world_to_cam(pos, target)
            fname = f"frame_{idx:03d}.png"
            rgb = _render_synthetic_photo(mesh, K, T_w2c, w, h)
            Image.fromarray(rgb, mode="RGB").save(frames_dir / fname)
            frames_meta.append(
                {
                    "filename": fname,
                    "camera_pose": {"T_world_to_cam": T_w2c.tolist()},
                    "camera_calibration": {"K": K.tolist(), "width": w, "height": h},
                    "analysis": {"quality_score": 85.0, "verdict": "ok"},
                }
            )
            idx += 1

    (sdir / "session.json").write_text(json.dumps({"id": "scan_test", "frames": frames_meta}), encoding="utf-8")

    out_png = tmp_path / "session_reproject.png"
    rep = reproject_cad_on_photos(cad_stl, out_png, session_dir=sdir, max_views=6)
    assert rep["verdict"] == "pass"
    assert rep["ok"] is True
    assert rep["views_rendered"] == 6
    assert rep["mean_silhouette_iou"] is not None and rep["mean_silhouette_iou"] >= 0.90

    # Verify diverse angular coverage (both low/mid/high elevations and multiple azimuth quadrants)
    elevs = [v["elevation_deg"] for v in rep["views"]]
    assert max(elevs) - min(elevs) >= 40.0
    assert out_png.is_file()


def test_near_plane_clipping_and_blank_photo_warn(tmp_path: Path) -> None:
    """Near-plane clipping (z_cam <= 1.0) stays finite; uniform blank photo yields 'warn' instead of crash."""
    mesh = trimesh.creation.box(extents=[120.0, 120.0, 40.0])
    stl = tmp_path / "large_box.stl"
    mesh.export(str(stl))

    w, h = 640, 480
    K = _make_camera_k(w, h, focal=700.0)
    # Place camera inside the bounding volume's Z span so half the box sits behind z_cam <= 1.0
    T_w2c = _look_at_world_to_cam(np.array([0.0, -40.0, 10.0]), np.array([0.0, 20.0, 10.0]))
    blank = np.full((h, w, 3), 200, dtype=np.uint8)
    blank_png = tmp_path / "blank.png"
    Image.fromarray(blank, mode="RGB").save(blank_png)

    out_png = tmp_path / "near_plane.png"
    rep = reproject_cad_on_photos(
        stl,
        out_png,
        photo_entries=[{"photo_path": str(blank_png), "K": K.tolist(), "T_world_to_cam": T_w2c.tolist(), "label": "Close"}],
    )
    assert rep["views_rendered"] == 1
    assert rep["verdict"] == "warn"
    assert rep["ok"] is True
    assert rep["mean_silhouette_iou"] is None
    assert rep["views"][0]["mask_source"] == "unavailable"
    assert out_png.is_file()


def test_symlink_rejection_on_all_paths(tmp_path: Path) -> None:
    """Pre-resolve is_symlink() checks refuse symlinks for CAD, outputs, session_dir, and photos."""
    mesh = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    real_stl = tmp_path / "real.stl"
    mesh.export(str(real_stl))
    sym_stl = tmp_path / "sym.stl"
    sym_stl.symlink_to(real_stl)

    real_photo = tmp_path / "real.png"
    Image.new("RGB", (320, 240), (220, 220, 220)).save(real_photo)
    sym_photo = tmp_path / "sym.png"
    sym_photo.symlink_to(real_photo)

    K = _make_camera_k(320, 240, focal=400.0).tolist()
    T = _look_at_world_to_cam(np.array([0.0, -120.0, 40.0]), np.zeros(3)).tolist()
    valid_entry = [{"photo_path": str(real_photo), "K": K, "T_world_to_cam": T}]

    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(sym_stl, tmp_path / "out.png", photo_entries=valid_entry)

    out_sym = tmp_path / "out_sym.png"
    out_sym.symlink_to(tmp_path / "target.png")
    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(real_stl, out_sym, photo_entries=valid_entry)

    json_sym = tmp_path / "out_sym.json"
    json_sym.symlink_to(tmp_path / "target.json")
    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(real_stl, tmp_path / "ok.png", photo_entries=valid_entry, out_json=json_sym)

    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(
            real_stl,
            tmp_path / "ok2.png",
            photo_entries=[{"photo_path": str(sym_photo), "K": K, "T_world_to_cam": T}],
        )

    real_sdir = tmp_path / "real_sess"
    (real_sdir / "frames").mkdir(parents=True)
    sym_sdir = tmp_path / "sym_sess"
    sym_sdir.symlink_to(real_sdir)
    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(real_stl, tmp_path / "ok3.png", session_dir=sym_sdir)

    # Symlink parent directories for out_png and out_json MUST be rejected before mkdir
    real_out_dir = tmp_path / "real_out_dir"
    real_out_dir.mkdir()
    sym_out_dir = tmp_path / "sym_out_dir"
    sym_out_dir.symlink_to(real_out_dir)
    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(real_stl, sym_out_dir / "nested.png", photo_entries=valid_entry)
    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(
            real_stl,
            tmp_path / "ok_parent.png",
            photo_entries=valid_entry,
            out_json=sym_out_dir / "nested.json",
        )

    # Symlink frame inside an otherwise real session_dir
    (real_sdir / "frames" / "evil.png").symlink_to(real_photo)
    (real_sdir / "session.json").write_text(
        json.dumps({"frames": [{"filename": "evil.png", "camera_pose": {"T_world_to_cam": T}, "camera_calibration": {"K": K}}]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="symlink"):
        reproject_cad_on_photos(real_stl, tmp_path / "ok4.png", session_dir=real_sdir)


def test_tools_registration_cli_list_mcp_schema_and_lazy_cw1_wrappers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify photo_reproject, scan_primitives, and scan_confidence registration on CLI, MCP, and lazy CW-1 fallback."""
    assert "photo_reproject" in TOOLS
    assert TOOLS["photo_reproject"].group == "photo"
    assert TOOLS["photo_reproject"].read_only is False

    assert "scan_primitives" in TOOLS
    assert TOOLS["scan_primitives"].group == "scan"
    assert TOOLS["scan_primitives"].read_only is True

    assert "scan_confidence" in TOOLS
    assert TOOLS["scan_confidence"].group == "scan"
    assert TOOLS["scan_confidence"].read_only is True

    # MCP JSON schema generation succeeds for all 3 tools and matches exact CW-1 parameter names
    prim_schema = _tool_input_schema(TOOLS["scan_primitives"].fn)
    assert prim_schema["type"] == "object"
    assert {"path", "out_json", "max_planes", "max_cylinders", "crease_angle_deg"} == set(prim_schema["properties"].keys())

    conf_schema = _tool_input_schema(TOOLS["scan_confidence"].fn)
    assert conf_schema["type"] == "object"
    assert {"path", "out_json", "session_dir", "platter_band_mm", "canonical_transform_json"} == set(
        conf_schema["properties"].keys()
    )

    reproj_schema = _tool_input_schema(TOOLS["photo_reproject"].fn)
    assert reproj_schema["type"] == "object"
    assert "cad_path" in reproj_schema["properties"] and "out_png" in reproj_schema["properties"]

    # `./bin/meshkit list` exposes all 3 tools
    repo_root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-m", "meshkit.cli", "list"],
        cwd=str(repo_root),
        env={**dict(__import__("os").environ), "PYTHONPATH": str(repo_root / "tools/meshkit/src")},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "photo_reproject" in proc.stdout
    assert "scan_primitives" in proc.stdout
    assert "scan_confidence" in proc.stdout

    # Graceful fallback when CW-1 `meshkit.primitive_decomp` is absent
    dummy_stl = tmp_path / "dummy.stl"
    trimesh.creation.box(extents=[10.0, 10.0, 10.0]).export(str(dummy_stl))
    monkeypatch.setitem(sys.modules, "meshkit.primitive_decomp", None)
    res_p = call_tool("scan_primitives", path=str(dummy_stl))
    assert res_p["ok"] is False
    assert res_p["available"] is False
    assert "CW-1" in res_p["error"]

    res_c = call_tool("scan_confidence", path=str(dummy_stl))
    assert res_c["ok"] is False
    assert res_c["available"] is False
    assert "CW-1" in res_c["error"]

    # Clean dispatch when CW-1 `meshkit.primitive_decomp` is present with exact CW-1 kwargs
    fake_mod = types.ModuleType("meshkit.primitive_decomp")
    fake_mod.decompose_scan_primitives = lambda p, out_json=None, max_planes=8, max_cylinders=4, crease_angle_deg=28.0: {  # type: ignore[attr-defined]
        "ok": True,
        "path": str(p),
        "max_planes": max_planes,
        "max_cylinders": max_cylinders,
        "crease_angle_deg": crease_angle_deg,
        "planes": [{"id": i} for i in range(6)],
    }
    fake_mod.mask_scan_confidence = lambda p, out_json=None, session_dir=None, platter_band_mm=3.0, canonical_transform_4x4=None: {  # type: ignore[attr-defined]
        "ok": True,
        "path": str(p),
        "session_dir": session_dir,
        "platter_band_mm": platter_band_mm,
        "has_tf": canonical_transform_4x4 is not None,
        "trusted_face_fraction": 0.91,
    }
    monkeypatch.setitem(sys.modules, "meshkit.primitive_decomp", fake_mod)
    got_p = call_tool("scan_primitives", path=str(dummy_stl), max_planes=10, max_cylinders=3, crease_angle_deg=32.0)
    assert got_p["max_planes"] == 10 and got_p["max_cylinders"] == 3 and got_p["crease_angle_deg"] == 32.0
    got_c = call_tool(
        "scan_confidence",
        path=str(dummy_stl),
        platter_band_mm=2.5,
        canonical_transform_json=json.dumps(np.eye(4).tolist()),
    )
    assert got_c["platter_band_mm"] == 2.5 and got_c["has_tf"] is True and got_c["trusted_face_fraction"] == 0.91

    # 16 MiB cap in _load_json_arg rejects oversized JSON files before read_text()
    oversized_json = tmp_path / "huge.json"
    with oversized_json.open("wb") as fh:
        fh.truncate(16 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match="16 MiB"):
        call_tool("photo_reproject", cad_path=str(dummy_stl), out_png=str(tmp_path / "x.png"), photos_json=str(oversized_json))


    # call_tool("photo_reproject", ...) works with inline JSON and JSON file paths
    w, h = 480, 360
    K = _make_camera_k(w, h, focal=520.0)
    T = _look_at_world_to_cam(np.array([0.0, -90.0, 25.0]), np.zeros(3))
    box = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    box_stl = tmp_path / "tool_box.stl"
    box.export(str(box_stl))
    photo_p = tmp_path / "tool_view.png"
    Image.fromarray(_render_synthetic_photo(box, K, T, w, h), mode="RGB").save(photo_p)
    photos_file = tmp_path / "photos.json"
    photos_file.write_text(
        json.dumps([{"photo_path": str(photo_p), "K": K.tolist(), "T_world_to_cam": T.tolist(), "label": "Front"}]),
        encoding="utf-8",
    )
    tool_out_png = tmp_path / "tool_reproject.png"
    tool_res = call_tool(
        "photo_reproject",
        cad_path=str(box_stl),
        out_png=str(tool_out_png),
        photos_json=str(photos_file),
        canonical_transform_json=json.dumps(np.eye(4).tolist()),
    )
    assert tool_res["ok"] is True
    assert tool_res["verdict"] == "pass"
    assert tool_out_png.is_file()


def test_review_packet_auto_detects_design_intent_evidence_and_preserves_bundle_compat(tmp_path: Path) -> None:
    """build_review_packet foregrounds photo reprojection + primitive/confidence evidence without breaking verify_bundle."""
    run_dir = tmp_path / "run"
    out_dir = tmp_path / "out"
    work_dir = out_dir / "work"
    work_dir.mkdir(parents=True)

    # Create a valid watertight printable box deliverable
    mesh = trimesh.creation.box(extents=[50.0, 80.0, 20.0])
    mesh.apply_translation([0.0, 0.0, 10.0])
    mesh_path = out_dir / "part_a.stl"
    mesh.export(str(mesh_path))

    spec = {
        "part_name": "Flat Back Bracket",
        "mode": "new_design",
        "prefix": "part_a",
        "min_wall_mm": 2.0,
        "expected_bodies": 1,
        "deliverables": ["mesh"],
        "dimensions": [{"name": "back_width", "value_mm": 50.0, "tag": "measured", "source": "caliper"}],
        "fit_checks": [],
    }
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    init_run(run_dir, "Flat Back Bracket", [str(mesh_path)], spec_path=str(spec_path), builder="builder-1")
    qa_res = call_tool("qa_preflight", path=str(mesh_path), spec_path=str(spec_path), run_dir=str(run_dir))
    assert qa_res["passed"] is True

    # First verify backward compatibility when NO optional design-intent evidence files exist
    pkt_empty_json = run_dir / "review_empty.json"
    pkt_empty_md = run_dir / "review_empty.md"
    build_review_packet(run_dir, out_dir, pkt_empty_json, pkt_empty_md)
    pkt_empty = json.loads(pkt_empty_json.read_text(encoding="utf-8"))
    assert pkt_empty["design_intent_evidence"]["photo_reproject_pngs"] == []
    assert pkt_empty["design_intent_evidence"]["primitive_decomposition_json"] is None
    assert pkt_empty["design_intent_evidence"]["scan_confidence_json"] is None
    assert "## Design-Intent Photo-Reprojection Checklist" in pkt_empty_md.read_text(encoding="utf-8")

    # Now populate optional CW-2 / CW-3 / CW-1 design-intent evidence files inside output_dir and output_dir/work
    reproj_png = out_dir / "cad_photo_reproject.png"
    Image.new("RGB", (960, 720), (30, 30, 30)).save(reproj_png)
    # CW-3 writes `work/photo_reproject.json` — verify it is auto-detected!
    reproj_json = work_dir / "photo_reproject.json"
    reproj_json.write_text(
        json.dumps(
            {
                "ok": True,
                "verdict": "pass",
                "views_rendered": 4,
                "mean_silhouette_iou": 0.94,
                "median_contour_px": 2.1,
                "p90_contour_px": 4.4,
            }
        ),
        encoding="utf-8",
    )
    (work_dir / "primitive_decomposition.json").write_text(
        json.dumps(
            {
                "ok": True,
                "planes": [{"id": 0}, {"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}, {"id": 5}],
                "cylinders_and_cones": [{"id": 0}],
                "primitive_coverage_fraction": 0.96,
                "recommended_strategy": "analytic_brep_primary",
                "symmetry_plane": {"axis": "x", "offset_mm": 0.0},
                "sharp_creases": [{"edge_count": 12}],
            }
        ),
        encoding="utf-8",
    )
    (work_dir / "scan_confidence.json").write_text(
        json.dumps(
            {
                "ok": True,
                "trusted_face_fraction": 0.87,
                "wall_thickness_readable": True,
                "untrusted_zones": ["putty_pad", "platter_base"],
                "fixture_detected": True,
                "occluded_cavity_detected": False,
            }
        ),
        encoding="utf-8",
    )

    pkt_json = run_dir / "review.json"
    pkt_md = run_dir / "review.md"
    build_review_packet(run_dir, out_dir, pkt_json, pkt_md)

    pkt = json.loads(pkt_json.read_text(encoding="utf-8"))
    md = pkt_md.read_text(encoding="utf-8")

    di = pkt["design_intent_evidence"]
    assert str(reproj_png.resolve()) in di["photo_reproject_pngs"]
    assert str(reproj_png.resolve()) in pkt["sheets"]
    assert len(di["photo_reproject_reports"]) == 1
    assert di["photo_reproject_reports"][0]["path"] == str(reproj_json.resolve())
    assert di["photo_reproject_reports"][0]["mean_silhouette_iou"] == 0.94
    assert di["primitive_decomposition_json"] == str((work_dir / "primitive_decomposition.json").resolve())
    p_sum = di["primitive_decomposition_summary"]
    assert p_sum["plane_count"] == 6
    assert p_sum["cylinders_and_cones_count"] == 1
    assert p_sum["primitive_coverage_fraction"] == 0.96
    assert p_sum["recommended_strategy"] == "analytic_brep_primary"
    assert p_sum["symmetry_plane"] == {"axis": "x", "offset_mm": 0.0}
    assert p_sum["sharp_creases"] == 1
    assert di["scan_confidence_json"] == str((work_dir / "scan_confidence.json").resolve())
    c_sum = di["scan_confidence_summary"]
    assert c_sum["trusted_face_fraction"] == 0.87
    assert c_sum["wall_thickness_readable"] is True
    assert c_sum["untrusted_zones"] == ["putty_pad", "platter_base"]
    assert c_sum["fixture_detected"] is True
    assert c_sum["occluded_cavity_detected"] is False
    assert len(pkt["design_intent_checklist"]) >= 4

    assert "## Design-Intent Photo-Reprojection Checklist" in md
    assert "## Design-Intent Evidence" in md
    assert "cad_photo_reproject.png" in md
    assert "photo_reproject.json" in md
    assert "primitive_decomposition.json" in md
    assert "scan_confidence.json" in md

    # Backward compatibility: independent reviewer can record 'pass' and verify_deliverables_bundle passes!
    rec = record_review(pkt_json, reviewer="reviewer-2", verdict="pass")
    assert rec["verdict"] == "pass"
    bundle = verify_deliverables_bundle(out_dir, run_dir=run_dir)
    assert bundle["passed"] is True

    # 16 MiB cap in _safe_read_json_file skips oversized evidence JSON safely
    from meshkit.bundle import _safe_read_json_file

    oversized_ev = work_dir / "oversized.json"
    with oversized_ev.open("wb") as fh:
        fh.truncate(16 * 1024 * 1024 + 1)
    assert _safe_read_json_file(oversized_ev) is None

    # Verification tools & MCP metadata in standalone (non-cad_job) review packet
    vt = pkt["verification_tools"]
    assert "qa_preflight" in vt["meshkit_tools"]
    assert "compare_cad_to_scan" in vt["orbitscan_mcp_tools"]
    assert vt["active_vision_tools"] == [
        "active_vision_status",
        "capture_active_closeup",
        "overlay_cad_on_closeup",
    ]
    assert vt["disallowed_for_reviewer"] == [
        "execute_nbv_infill",
        "submit_cad_result",
        "claim_cad_job",
    ]
    assert vt["active_vision_armed"] is False
    assert vt["mcp_servers"] == []
    assert any("AUTHORIZED for this independent review" in line for line in pkt["reviewer_instructions"])
    assert "## Verification Tools & MCP (Available to Reviewer)" in md


def test_review_packet_discovers_armed_active_vision_and_mcp_names_without_secrets(tmp_path: Path) -> None:
    """Armed cad_job packets expose safe session/closeup/server-name metadata while rejecting secrets and symlinks."""
    sdir = tmp_path / "scans" / "scan_rev_av_01"
    cad_job_dir = sdir / "cad_job"
    job_dir = cad_job_dir / "cad_01"
    run_dir = job_dir / "run"
    closeups_dir = cad_job_dir / "active_closeups"
    run_dir.mkdir(parents=True)
    closeups_dir.mkdir(parents=True)

    mesh = trimesh.creation.box(extents=[30.0, 40.0, 15.0])
    mesh.apply_translation([0.0, 0.0, 7.5])
    mesh_path = job_dir / "rebuilt_cad_mm.stl"
    mesh.export(str(mesh_path))

    spec = {
        "part_name": "Armed Review Part",
        "mode": "new_design",
        "prefix": "rebuilt_cad_mm",
        "min_wall_mm": 2.0,
        "expected_bodies": 1,
        "deliverables": ["mesh"],
        "dimensions": [{"name": "width", "value_mm": 30.0, "tag": "measured", "source": "caliper"}],
        "fit_checks": [],
    }
    spec_path = job_dir / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    init_run(run_dir, "Armed Review Part", [str(mesh_path)], spec_path=str(spec_path), builder="builder-av")
    assert call_tool("qa_preflight", path=str(mesh_path), spec_path=str(spec_path), run_dir=str(run_dir))["passed"] is True

    # Write armed session.json with explicit raised allowance (24)
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": "scan_rev_av_01",
                "active_vision_armed": True,
                "active_vision_shots_used": 3,
                "active_vision_max_shots": 24,
                "active_vision_max_shots_explicit": True,
            }
        ),
        encoding="utf-8",
    )
    # Write real close-ups plus a symlinked image that must be ignored
    (closeups_dir / "av_cad_01.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (closeups_dir / "av_cad_02.heic").write_bytes(b"heic")
    outside_img = tmp_path / "secret.jpg"
    outside_img.write_bytes(b"\xff\xd8\xff\xd9")
    (closeups_dir / "sym_leak.jpg").symlink_to(outside_img)

    # Write mcp.json containing sensitive env/token/URL/args that MUST NOT leak
    secret_tok = "super-secret-token-xyz-999"
    (job_dir / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "orbitscan-mesh": {
                        "command": "./bin/orbitscan-mcp",
                        "args": ["--token", secret_tok],
                        "env": {"ORBITSCAN_API_TOKEN": secret_tok, "ORBITSCAN_STUDIO_URL": "https://127.0.0.1:8443"},
                    },
                    "solidcraft": {"command": "./bin/solidcraft"},
                }
            }
        ),
        encoding="utf-8",
    )

    pkt_json = run_dir / "review.json"
    pkt_md = run_dir / "review.md"
    build_review_packet(run_dir, job_dir, pkt_json, pkt_md)
    raw_json = pkt_json.read_text(encoding="utf-8")
    raw_md = pkt_md.read_text(encoding="utf-8")
    pkt = json.loads(raw_json)

    assert secret_tok not in raw_json
    assert secret_tok not in raw_md
    assert "ORBITSCAN_API_TOKEN" not in raw_json
    assert "8443" not in raw_json

    vt = pkt["verification_tools"]
    assert vt["mcp_servers"] == ["orbitscan-mesh", "solidcraft"]
    assert vt["session_id"] == "scan_rev_av_01"
    assert vt["active_vision_armed"] is True
    assert vt["shots_used"] == 3
    assert vt["max_shots"] == 24
    assert vt["shots_remaining"] == 21
    assert vt["closeup_count"] == 2
    assert vt["closeup_files"] == ["av_cad_01.jpg", "av_cad_02.heic"]
    assert "ARMED" in raw_md
    assert "`3/24` shots used, `21` remaining" in raw_md
    assert "capture_active_closeup" in raw_md
    assert "encouraged" in raw_md.lower()
    assert "cad_mesh_path" in raw_md
    assert "cad_stl_path" not in raw_md
    assert "closeup_photo_path" not in raw_md
    assert "work/review_overlay_01.png" in raw_md
    assert "execute_nbv_infill" in raw_md

    # Symlinked session.json and mcp.json must be refused safely
    real_sess = tmp_path / "real_session.json"
    real_sess.write_text(json.dumps({"id": "leak", "active_vision_armed": True}), encoding="utf-8")
    real_mcp = tmp_path / "real_mcp.json"
    real_mcp.write_text(json.dumps({"mcpServers": {"evil-server": {}}}), encoding="utf-8")
    (sdir / "session.json").unlink()
    (sdir / "session.json").symlink_to(real_sess)
    (job_dir / "mcp.json").unlink()
    (job_dir / "mcp.json").symlink_to(real_mcp)

    pkt_sym_json = run_dir / "review_sym.json"
    build_review_packet(run_dir, job_dir, pkt_sym_json)
    vt_sym = json.loads(pkt_sym_json.read_text(encoding="utf-8"))["verification_tools"]
    assert vt_sym["active_vision_armed"] is False
    assert vt_sym["session_id"] is None
    assert vt_sym["mcp_servers"] == []
