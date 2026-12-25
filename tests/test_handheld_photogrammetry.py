# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & regression tests for OrbitScan Studio Handheld Pro Photogrammetry Pipeline.

Uses 100% synthetic meshes and synthetic images (zero personal files or external scans).
Covers:
  1. Generic objective benchmark tool (tools/benchmark_photogrammetry.py)
  2. Handheld low-light/low-texture preprocessing & outlier filtering (backend/vision_pipeline.py)
  3. Surgical multi-pass RANSAC support-plane removal, UV-seam welding, salient
     foreground extraction & guaranteed float32-STL watertight closure
     (backend/mesh_metrology.py & backend/cad_cleanup.py)
  4. 1-Click handheld rescale endpoint POST /api/sessions/{sid}/rescale & honest
     handheld coaching (backend/server.py)
"""

from __future__ import annotations

import builtins
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend.cad_cleanup import close_mesh_watertight
from backend.mesh_metrology import calibrate_and_export_mesh, rescale_session_mesh
from backend import server as server_mod
from backend.vision_pipeline import (
    enhance_handheld_image,
    filter_handheld_frame_outliers,
    preprocess_handheld_frame_file,
)
from tools.benchmark_photogrammetry import benchmark_meshes


def _make_open_bottom_box(extents: tuple[float, float, float], center_xy: tuple[float, float] = (0.0, 0.0), z_base: float = 0.0) -> trimesh.Trimesh:
    """Create a synthetic rectangular box with its bottom (-Z) face removed."""
    box = trimesh.creation.box(extents=extents)
    box.apply_translation([center_xy[0], center_xy[1], z_base + extents[2] / 2.0])
    # Remove bottom faces whose normal points -Z
    keep = box.face_normals[:, 2] > -0.8
    sub = box.submesh([keep], append=True)
    return sub


def _make_synthetic_carpet_scene(tmp_path: Path) -> Path:
    """Build a synthetic textured OBJ with:
    - A large bumpy 800x800mm dark support plane (simulating carpet at Z ~= 0)
    - A tall curled dark perimeter rim at the outer edge (more faces than the part!)
    - A bright elevated central open-bottom part (120x45x38mm) with split UV-seam vertices
    """
    # 1. Noisy 800x800mm carpet grid (40x40 cells -> 3,200 faces)
    rng = np.random.default_rng(7)
    gx = np.linspace(-0.40, 0.40, 41)
    gy = np.linspace(-0.40, 0.40, 41)
    xx, yy = np.meshgrid(gx, gy)
    zz = rng.normal(0.0, 0.0012, size=xx.shape)  # ~1.2mm carpet roughness (in meters)
    # Curl outer perimeter up to +0.06m (60mm) like room walls / carpet edges!
    rr = np.hypot(xx, yy)
    outer = rr > 0.34
    zz[outer] += (rr[outer] - 0.34) * 0.9

    c_verts = np.column_stack([xx.ravel(), yy.ravel(), zz.ravel()])
    c_faces = []
    ny, nx = xx.shape
    for j in range(ny - 1):
        for i in range(nx - 1):
            v0 = j * nx + i
            v1 = v0 + 1
            v2 = (j + 1) * nx + i
            v3 = v2 + 1
            c_faces.append([v0, v1, v3])
            c_faces.append([v0, v3, v2])
    c_faces_np = np.asarray(c_faces, dtype=np.int64)
    # Map carpet UVs to dark left half of texture (u in [0.05, 0.35])
    c_uv = np.column_stack([
        np.full(len(c_verts), 0.20, dtype=np.float64),
        np.full(len(c_verts), 0.50, dtype=np.float64),
    ])

    # 2. Central elevated open-bottom plastic part (0.120 x 0.045 x 0.038 m = 120 x 45 x 38 mm)
    # Subdivide so it has realistic triangle density, then intentionally duplicate vertices per face
    # to simulate RealityKit UV-seam vertex splitting!
    part = _make_open_bottom_box((0.120, 0.045, 0.038), center_xy=(0.015, -0.010), z_base=0.001)
    part = part.subdivide().subdivide()
    # Rotate 35 deg around Z to verify handheld PCA XY alignment straightens it
    rot = trimesh.transformations.rotation_matrix(np.deg2rad(35.0), [0.0, 0.0, 1.0])
    part.apply_transform(rot)

    p_tris = part.vertices[part.faces]  # (Fp, 3, 3) split vertices!
    p_verts = p_tris.reshape(-1, 3)
    p_faces = np.arange(len(p_verts), dtype=np.int64).reshape(-1, 3) + len(c_verts)
    # Map part UVs to bright right half of texture (u = 0.80)
    p_uv = np.column_stack([
        np.full(len(p_verts), 0.80, dtype=np.float64),
        np.full(len(p_verts), 0.50, dtype=np.float64),
    ])

    all_verts = np.vstack([c_verts, p_verts])
    all_faces = np.vstack([c_faces_np, p_faces])
    all_uv = np.vstack([c_uv, p_uv])

    # Create 2-tone albedo texture: left half dark brown carpet (55, 50, 45), right half white plastic (235, 235, 235)
    tex = np.zeros((64, 64, 3), dtype=np.uint8)
    tex[:, :32] = (55, 50, 45)
    tex[:, 32:] = (235, 235, 235)
    tex_img = Image.fromarray(tex)

    mat = trimesh.visual.material.SimpleMaterial(image=tex_img)
    vis = trimesh.visual.TextureVisuals(uv=all_uv, material=mat)
    scene_mesh = trimesh.Trimesh(vertices=all_verts, faces=all_faces, visual=vis, process=False)

    obj_dir = tmp_path / "raw_obj"
    obj_dir.mkdir(parents=True, exist_ok=True)
    obj_path = obj_dir / "synthetic_scene.obj"
    scene_mesh.export(obj_path)
    tex_img.save(obj_dir / "albedo_tex.png")
    return obj_dir


def test_benchmark_tool_rigid_and_similarity_alignment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Benchmark CLI accurately measures rigid identity, similarity scale, and no-matplotlib PNG fallback."""
    ref = trimesh.creation.box(extents=(120.0, 45.0, 30.0))
    ref_path = tmp_path / "ref.stl"
    ref.export(ref_path)

    # Candidate: rotated 42 deg, translated, and scaled 2.0x (as in uncalibrated handheld scan)
    cand = ref.copy()
    cand.apply_scale(2.0)
    T = trimesh.transformations.rotation_matrix(np.deg2rad(42.0), [0.2, 0.5, 1.0])
    T[:3, 3] = [35.0, -20.0, 12.0]
    cand.apply_transform(T)
    cand_path = tmp_path / "cand.stl"
    cand.export(cand_path)

    render_path = tmp_path / "bench.png"
    rep = benchmark_meshes(cand_path, ref_path, samples=10000, icp_iters=30, render_path=render_path)

    assert rep["candidate"]["watertight"] is True
    assert rep["aspect_ratio"]["aspect_ratio_mean_err_pct"] < 1.0
    assert abs(rep["estimated_scale_factor"] - 0.5) < 0.03
    assert rep["similarity_icp"]["chamfer_mm"] < 1.5
    assert rep["similarity_icp"]["fscore_2mm_pct"] > 95.0
    assert rep["similarity_icp"]["completeness_5mm_pct"] > 99.0
    assert rep["rigid_metric_icp"]["chamfer_mm"] > 10.0  # Unscaled 2x mesh fails metric rigid ICP
    assert render_path.is_file() and render_path.stat().st_size > 5000

    # Verify OpenCV/Pillow render fallback works cleanly even when matplotlib is not installed (CI)
    real_import = builtins.__import__

    def _block_matplotlib(name, *args, **kwargs):
        if name == "matplotlib" or name.startswith("matplotlib."):
            raise ImportError("Simulated missing matplotlib in CI")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_matplotlib)
    fallback_png = tmp_path / "bench_no_mpl.png"
    benchmark_meshes(cand_path, ref_path, samples=2000, icp_iters=15, render_path=fallback_png)
    assert fallback_png.is_file() and fallback_png.stat().st_size > 5000
    with Image.open(fallback_png) as img:
        assert img.size == (1440, 880)


def test_handheld_photo_enhancement_and_outlier_filtering(tmp_path: Path) -> None:
    """Low-light enhancement lifts dim/flat frames while leaving well-lit frames untouched."""
    rng = np.random.default_rng(12)
    # Dim low-contrast synthetic frame (mean ~48, low std)
    dim = np.clip(rng.normal(48.0, 14.0, size=(240, 320, 3)), 0, 255).astype(np.uint8)
    dim[80:160, 100:220] = np.clip(dim[80:160, 100:220].astype(np.int32) + 35, 0, 255).astype(np.uint8)

    enh, info = enhance_handheld_image(dim, auto_only=True)
    assert info["enhanced"] is True
    assert enh.shape == dim.shape and enh.dtype == np.uint8
    assert info["after_luma"] > info["before_luma"] + 15.0
    assert info["after_std"] > info["before_std"]

    # Well-lit high-contrast frame should pass through untouched in auto_only mode
    bright = np.full((120, 160, 3), 185, dtype=np.uint8)
    bright[:, :80] = 90
    out_b, info_b = enhance_handheld_image(bright, auto_only=True)
    assert info_b["enhanced"] is False
    assert np.array_equal(out_b, bright)

    # File-level preprocessing preserves readable JPEG
    src_jpg = tmp_path / "dim.jpg"
    dst_jpg = tmp_path / "dim_enh.jpg"
    Image.fromarray(dim).save(src_jpg, format="JPEG", quality=92)
    finfo = preprocess_handheld_frame_file(src_jpg, dst_jpg, auto_only=True)
    assert finfo["enhanced"] is True
    assert dst_jpg.is_file()
    with Image.open(dst_jpg) as reloaded:
        assert reloaded.size == (320, 240)

    # Outlier filter drops extreme blur & black frames while enforcing min_keep floor
    frames = [
        {"id": f"f{i}", "analysis": {"verdict": "pass", "quality": {"sharpness_global": 160.0, "mean_luma": 110.0}}}
        for i in range(15)
    ]
    frames.append({"id": "blurry", "analysis": {"verdict": "warn", "quality": {"sharpness_global": 18.0, "mean_luma": 110.0}}})
    frames.append({"id": "black", "analysis": {"verdict": "warn", "quality": {"sharpness_global": 150.0, "mean_luma": 5.0}}})
    kept, dropped = filter_handheld_frame_outliers(frames, min_keep=12)
    dropped_ids = {f["id"] for f in dropped}
    assert "blurry" in dropped_ids and "black" in dropped_ids
    assert len(kept) == 15


def test_handheld_support_plane_removal_foreground_extraction_and_watertight_stl(tmp_path: Path) -> None:
    """Full handheld metrology strips noisy carpet + perimeter rim and exports a watertight STL."""
    obj_dir = _make_synthetic_carpet_scene(tmp_path)
    out_dir = tmp_path / "out"

    report = calibrate_and_export_mesh(obj_dir, out_dir)
    assert report["calibrated"] is False
    assert report["calibration_method"] == "uncalibrated_handheld_foreground_extract"
    assert report["handheld_extraction"]["support_plane_removed"] is True
    assert report["is_watertight"] is True
    assert report["volume_cm3"] is not None and report["volume_cm3"] > 50.0

    # Reload exported binary STL (float32!) to prove real slicer-ready watertightness
    reloaded = trimesh.load(str(out_dir / "calibrated_part_mm.stl"), force="mesh")
    assert reloaded.is_watertight is True
    # Resting base seated cleanly at Z = 0.0
    assert abs(float(reloaded.bounds[0][2])) < 0.05

    # Carpet (800x800mm) and curled perimeter rim must be 100% gone; PCA-aligned extents match ~120x45x38mm!
    ext_sorted = np.sort(reloaded.extents)[::-1]
    assert 108.0 <= ext_sorted[0] <= 132.0
    assert 36.0 <= ext_sorted[1] <= 56.0
    assert 26.0 <= ext_sorted[2] <= 46.0


def test_close_mesh_watertight_earclip_and_level_set_fallback() -> None:
    """close_mesh_watertight handles both planar open-bottom shells and curved open shells."""
    # Case 1: Clean open-bottom box closes via exact planar ear-clipping with zero distortion
    open_box = _make_open_bottom_box((80.0, 40.0, 25.0), z_base=5.0)
    assert open_box.is_watertight is False
    closed_box, info_box = close_mesh_watertight(open_box, taubin_iterations=0)
    assert info_box["is_watertight"] is True
    assert info_box["closure_method"] in ("planar_earclip_cap", "trimesh_fill_holes", "manifold_level_set_solid")
    assert abs(float(closed_box.bounds[0][2])) < 1e-4
    assert np.allclose(np.sort(closed_box.extents)[::-1], [80.0, 40.0, 25.0], atol=2.5)

    # Case 2: Curved open hemisphere shell (non-planar / open rim) closes into float32-safe watertight STL
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=30.0)
    hemi_faces = sphere.faces[sphere.triangles_center[:, 2] > -2.0]
    u_v, inv = np.unique(hemi_faces.reshape(-1), return_inverse=True)
    open_shell = trimesh.Trimesh(vertices=sphere.vertices[u_v], faces=inv.reshape(-1, 3), process=True)
    # Remove a side patch so simple planar capping won't close it
    side_keep = open_shell.triangles_center[:, 0] < 22.0
    open_shell = open_shell.submesh([side_keep], append=True)
    assert open_shell.is_watertight is False

    closed_shell, info_shell = close_mesh_watertight(open_shell, taubin_iterations=2, max_grid_dim=96)
    assert info_shell["is_watertight"] is True
    v32 = np.asarray(closed_shell.vertices, dtype=np.float32).astype(np.float64)
    reloaded = trimesh.Trimesh(vertices=v32, faces=closed_shell.faces, process=True)
    assert reloaded.is_watertight is True


def test_isolated_handheld_object_not_destroyed_by_plane_removal(tmp_path: Path) -> None:
    """An already-isolated mesh (no carpet/table plane) must NOT lose its own flat wall."""
    box = trimesh.creation.box(extents=(0.100, 0.050, 0.030))
    obj_dir = tmp_path / "isolated"
    obj_dir.mkdir(parents=True, exist_ok=True)
    box.export(obj_dir / "part.obj")

    out_dir = tmp_path / "out_iso"
    rep = calibrate_and_export_mesh(obj_dir, out_dir)
    assert rep["handheld_extraction"]["support_plane_removed"] is False
    assert rep["is_watertight"] is True
    ext_sorted = sorted(rep["dimensions_mm"].values(), reverse=True)
    assert ext_sorted[0] == pytest.approx(100.0, abs=3.0)
    assert ext_sorted[1] == pytest.approx(50.0, abs=3.0)
    assert ext_sorted[2] == pytest.approx(30.0, abs=3.0)


def test_rescale_session_endpoint_and_honest_handheld_coaching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """POST /api/sessions/{sid}/rescale validates bounds, updates STL & metrology, and updates coaching."""
    monkeypatch.setattr(server_mod, "SCANS_DIR", tmp_path / "scans")
    (tmp_path / "scans").mkdir(parents=True, exist_ok=True)

    client = TestClient(server_mod.app)
    resp = client.post("/api/sessions", json={"name": "Handheld Test"})
    assert resp.status_code == 200
    sid = resp.json()["id"]

    # Seed an uncalibrated handheld STL (100 x 50 x 25 mm) in session output
    sdir = server_mod.SCANS_DIR / sid
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=(100.0, 50.0, 25.0))
    mesh.apply_translation([0.0, 0.0, 12.5])
    mesh.export(out_dir / "calibrated_part_mm.stl")

    meta_path = sdir / "session.json"
    sdata = json.loads(meta_path.read_text())
    sdata["metrology"] = {
        "calibrated": False,
        "calibration_method": "uncalibrated_handheld_foreground_extract",
        "scale_factor_applied": 1000.0,
        "dimensions_mm": {"x": 100.0, "y": 50.0, "z": 25.0},
        "is_watertight": True,
    }
    meta_path.write_text(json.dumps(sdata, indent=2))
    (out_dir / "metrology_report.json").write_text(json.dumps(sdata["metrology"], indent=2))

    # 1. Verify honest uncalibrated coaching before rescale
    get_before = client.get(f"/api/sessions/{sid}")
    assert get_before.status_code == 200
    coaching_before = get_before.json()["coaching"]
    assert "Known Dimension" in coaching_before["headline"]
    assert "Calibrated Millimeter" not in coaching_before["headline"]

    # 2. Invalid payloads rejected with HTTP 400
    for bad_payload in (
        {},
        {"known_dimension_mm": 0},
        {"known_dimension_mm": -25.0},
        {"known_dimension_mm": True},
        {"known_dimension_mm": "not-a-number"},
        {"known_dimension_mm": 100.0, "axis": "diagonal"},
        {"known_dimension_mm": 100.0, "measured_mm": -5.0},
        {"known_dimension_mm": 999999.0},
    ):
        r_bad = client.post(f"/api/sessions/{sid}/rescale", json=bad_payload)
        assert r_bad.status_code == 400, f"Expected 400 for {bad_payload}, got {r_bad.status_code}"

    # 3. Valid 1-click rescale on longest axis (100 -> 250 mm, 2.5x)
    r_ok = client.post(
        f"/api/sessions/{sid}/rescale",
        json={"known_dimension_mm": 250.0, "axis": "longest"},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert body["scale_factor"] == pytest.approx(2.5, rel=1e-3)
    assert body["dimensions_mm"]["x"] == pytest.approx(250.0, abs=0.2)
    assert body["dimensions_mm"]["y"] == pytest.approx(125.0, abs=0.2)
    assert body["dimensions_mm"]["z"] == pytest.approx(62.5, abs=0.2)
    assert body["metrology"]["calibrated"] is True
    assert body["metrology"]["calibration_method"] == "handheld_known_dimension"
    assert body["metrology"]["is_watertight"] is True

    # Reload STL on disk to verify physical rescale + Z=0 seating + watertightness
    reloaded = trimesh.load(str(out_dir / "calibrated_part_mm.stl"), force="mesh")
    assert reloaded.is_watertight is True
    assert float(reloaded.extents[0]) == pytest.approx(250.0, abs=0.2)
    assert abs(float(reloaded.bounds[0][2])) < 0.05

    # Coaching now honestly reflects Calibrated Millimeter state!
    get_after = client.get(f"/api/sessions/{sid}")
    assert get_after.status_code == 200
    assert get_after.json()["metrology"]["calibrated"] is True
    assert "Calibrated Millimeter" in get_after.json()["coaching"]["headline"]

    # 4. Caliper mode (explicit measured_mm)
    r_cal = client.post(
        f"/api/sessions/{sid}/rescale",
        json={"known_dimension_mm": 100.0, "measured_mm": 200.0},
    )
    assert r_cal.status_code == 200
    assert r_cal.json()["scale_factor"] == pytest.approx(0.5, rel=1e-3)
    assert r_cal.json()["dimensions_mm"]["x"] == pytest.approx(125.0, abs=0.2)

    # 5. Direct unit call rejects NaN/Inf cleanly
    with pytest.raises(ValueError):
        rescale_session_mesh(out_dir, known_dimension_mm=float("nan"))
    with pytest.raises(ValueError):
        rescale_session_mesh(out_dir, known_dimension_mm=float("inf"))


def test_recon_cpu_mode_wrapping_and_no_silent_raw_upgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Handheld builds must honor requested detail (never silently upgrade full -> raw)
    and apply OS CPU throttling (taskpolicy/nice) according to cpu_mode."""
    import sys

    from fastapi.testclient import TestClient
    import backend.server as srv

    assert srv._normalize_recon_cpu_mode("eco") == "eco"
    assert srv._normalize_recon_cpu_mode("balanced") == "balanced"
    assert srv._normalize_recon_cpu_mode("max") == "max"
    assert srv._normalize_recon_cpu_mode("unknown-mode") == "balanced"
    assert srv._resolve_recon_max_image_dim("preview") == 1600
    assert srv._resolve_recon_max_image_dim("medium") == 2048
    assert srv._resolve_recon_max_image_dim("full") == 2048
    assert srv._resolve_recon_max_image_dim("raw") == 0

    base_cmd = ["/usr/bin/true", "--detail", "full"]
    assert srv._wrap_recon_subprocess_cmd(base_cmd, "max") == base_cmd
    eco_cmd = srv._wrap_recon_subprocess_cmd(base_cmd, "eco")
    bal_cmd = srv._wrap_recon_subprocess_cmd(base_cmd, "balanced")
    if sys.platform == "darwin":
        assert "-b" in eco_cmd
        assert "-c" not in bal_cmd and "utility" not in bal_cmd
        assert "10" in bal_cmd
    assert eco_cmd[-len(base_cmd):] == base_cmd
    assert bal_cmd[-len(base_cmd):] == base_cmd

    # Verify start_reconstruction in handheld mode keeps detail='full' (no silent 'raw')
    # and defaults export_usdz=False, cpu_mode='eco'.
    monkeypatch.setattr(srv, "SCANS_DIR", tmp_path)
    fake_engine = tmp_path / "orbitscan-engine"
    fake_engine.write_text("#!/bin/sh\nexit 0\n")
    fake_engine.chmod(0o755)
    monkeypatch.setattr(srv, "SWIFT_ENGINE_BIN", fake_engine)

    captured: dict = {}

    async def _fake_pipeline(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(srv, "_run_reconstruction_pipeline", _fake_pipeline)

    client = TestClient(srv.app)
    sid = client.post("/api/sessions", json={"name": "Handheld Detail Guard", "preset": "standard"}).json()["id"]
    sdir = tmp_path / sid
    sdata = json.loads((sdir / "session.json").read_text())
    sdata["frames"] = [
        {"id": f"f{i}", "filename": f"shot_{i:03d}.jpg", "analysis": {"verdict": "ok", "pose": {"detected_markers": 0}}}
        for i in range(8)
    ]
    (sdir / "session.json").write_text(json.dumps(sdata))

    r = client.post(f"/api/sessions/{sid}/reconstruct", json={"detail": "full"})
    assert r.status_code == 200
    body = r.json()
    assert body["detail"] == "full"
    assert body["cpu_mode"] == "balanced"
    assert body["max_image_dim"] == 2048
    assert captured["detail"] == "full"
    assert captured["cpu_mode"] == "balanced"
    assert captured["max_image_dim"] == 2048
    assert captured["object_masking"] is True
    assert captured["ordering"] == "sequential"
    assert captured["detect_aruco_mat"] is False
    assert captured["export_usdz"] is False


def test_rasterize_ortho_handles_texture_larger_than_opencv_shrt_max() -> None:
    """Multi-tile concatenated OBJ atlases (>32767px) must downscale cleanly instead of crashing cv2.remap."""
    from backend.mesh_metrology import rasterize_ortho_mat_texture

    # 34000 x 16 strip exceeds OpenCV SHRT_MAX (32767)
    huge_albedo = np.full((16, 34000, 3), 180, dtype=np.uint8)
    verts = np.array([
        [-10.0, -10.0, 0.0],
        [10.0, -10.0, 0.0],
        [10.0, 10.0, 0.0],
        [-10.0, 10.0, 0.0],
    ], dtype=np.float64)
    faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64)
    uv = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64)

    ortho, info = rasterize_ortho_mat_texture(verts, faces, uv, huge_albedo, resolution=256)
    assert ortho.shape == (256, 256, 3)
    assert info["resolution"] == 256
    # Center pixel should sample the 180-gray texture rather than background 245
    assert int(ortho[128, 128, 0]) == 180


def test_masked_realitykit_tall_y_up_mesh_stays_upright(tmp_path: Path) -> None:
    """Masked RealityKit Y-up tall parts must convert cleanly to CAD Z-up without tipping onto a sidewall."""
    # Tall upright Y-up prism: X=0.25m, Y=0.54m (height!), Z=0.24m with large flat vertical sidewalls
    tall = trimesh.creation.box(extents=(0.25, 0.54, 0.24))
    tall.apply_translation([0.0, 0.27, 0.0])  # Seated at Y = 0 like RealityKit masked output
    obj_dir = tmp_path / "masked_obj"
    obj_dir.mkdir()
    tall.export(obj_dir / "model.obj")

    out_dir = tmp_path / "out"
    rep = calibrate_and_export_mesh(
        obj_dir,
        out_dir,
        detect_aruco_mat=False,
        preserve_y_up=True,
    )
    # Height along Z must remain ~540 mm (standing upright, NOT rotated onto its side!)
    assert rep["dimensions_mm"]["z"] == pytest.approx(540.0, abs=5.0)
    assert rep["dimensions_mm"]["x"] < 300.0
    assert rep["dimensions_mm"]["y"] < 300.0
    assert rep["is_watertight"] is True


def _write_sideways_photo(path: Path, seed: int = 0) -> None:
    """A phone photo held upright: landscape pixels plus EXIF orientation 6."""
    rng = np.random.default_rng(seed)
    im = Image.fromarray(rng.integers(0, 255, (60, 80, 3), dtype=np.uint8)).resize((1280, 960))
    exif = im.getexif()
    exif[274] = 6
    im.save(path, quality=90, exif=exif)


def _write_depth(photo: Path) -> None:
    np.full((96, 128), 0.5, dtype="<f4").tofile(photo.with_name(f"{photo.stem}_depth.bin"))
    photo.with_name(f"{photo.stem}_depth.json").write_text('{"width": 128, "height": 96, "gravity": [0, -1, 0]}')


def test_depth_sidecar_keeps_photo_orientation_when_studio_turns_the_photo(tmp_path: Path) -> None:
    frames, stage = tmp_path / "frames", tmp_path / "stage"
    frames.mkdir()
    stage.mkdir()
    src = frames / "shot_001.jpg"
    _write_sideways_photo(src)
    assert server_mod._stage_depth_sidecar(src, stage, turned_upright=False) is False
    _write_depth(src)
    original = (frames / "shot_001_depth.json").read_text()

    assert server_mod._stage_depth_sidecar(src, stage, turned_upright=False) is True
    assert "orientation" not in json.loads((stage / "shot_001_depth.json").read_text())
    # Same file name, but the staged pixels are upright now: the engine needs the original orientation
    assert server_mod._stage_depth_sidecar(src, stage, turned_upright=True) is True
    assert json.loads((stage / "shot_001_depth.json").read_text())["orientation"] == 6
    assert (frames / "shot_001_depth.json").read_text() == original


def test_engine_accepts_sideways_lidar_depth(tmp_path: Path) -> None:
    """RealityKit rejected every photo (code -28) when the depth map was not turned with the photo."""
    engine = server_mod.SWIFT_ENGINE_BIN
    if sys.platform != "darwin" or not engine.exists():
        pytest.skip("needs the RealityKit engine")
    engine_src = Path(__file__).resolve().parents[1] / "swift-engine" / "Sources" / "OrbitScanEngine" / "main.swift"
    if engine_src.exists():
        assert engine_src.stat().st_mtime <= engine.stat().st_mtime, (
            "Stale swift-engine binary — rebuild with: (cd swift-engine && swift build -c release)"
        )
    if subprocess.run([str(engine), "--check"], capture_output=True, timeout=60).returncode != 0:
        pytest.skip("RealityKit photogrammetry is not supported here")
    frames = tmp_path / "in"
    frames.mkdir()
    for i in range(10):
        photo = frames / f"shot_{i:03d}.jpg"
        _write_sideways_photo(photo, seed=i)
        _write_depth(photo)
    # Random noise cannot become a model, so only the photo check matters here
    out = subprocess.run(
        [str(engine), "--input-dir", str(frames), "--output-dir", str(tmp_path / "out"), "--detail", "preview", "--use-depth-sidecars"],
        capture_output=True, text=True, timeout=240,
    ).stdout
    assert '"depth_sidecar_count":10' in out
    assert "invalid_sample\"" not in out
    assert "did not match the photo" not in out
