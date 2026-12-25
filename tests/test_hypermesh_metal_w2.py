# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end live Metal tests for HyperMesh Wave 2A known-pose reconstruction engine."""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pytest
import trimesh
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ENGINE_BIN = ROOT / "swift-engine" / ".build" / "release" / "orbitscan-engine"
SWIFT_SRC_DIR = ROOT / "swift-engine" / "Sources" / "OrbitScanEngine"
SHADERS_DIR = SWIFT_SRC_DIR / "Shaders"
OSMB_HEADER = struct.Struct("<4sII6f")


def _require_hypermesh_engine() -> Path:
    if sys.platform != "darwin" or not ENGINE_BIN.exists():
        pytest.skip("requires built macOS orbitscan-engine release binary")
    chk = subprocess.run([str(ENGINE_BIN), "--check"], capture_output=True, text=True, timeout=60)
    if chk.returncode != 0:
        pytest.skip("orbitscan-engine --check failed on this host")
    events = _parse_json_lines(chk.stdout)
    if not events or not events[-1].get("hypermesh_metal_supported"):
        pytest.skip("Metal HyperMesh engine is not supported on this host")
    return ENGINE_BIN


def _parse_json_lines(stdout: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                events.append(obj)
        except json.JSONDecodeError:
            continue
    return events


def _opencv_look_at_z_up(
    cam_pos: np.ndarray,
    target: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """Return OpenCV (R_world_to_cam, t_world_to_cam_mm) with +Z_cam forward, +X_cam right, +Y_cam down."""
    forward = target - cam_pos
    forward = forward / np.linalg.norm(forward)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    right = np.cross(forward, world_up)
    if np.linalg.norm(right) < 1e-6:
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        right = np.cross(forward, world_up)
    right = right / np.linalg.norm(right)
    down = np.cross(forward, right)
    down = down / np.linalg.norm(down)
    # Rows of R_world_to_cam are [right; down; forward] so X_cam = R @ X_w + t
    R = np.stack([right, down, forward], axis=0)
    t = -(R @ cam_pos)
    return R, t


def _make_face_textures(seed: int = 11, tex_n: int = 192) -> List[np.ndarray]:
    rng = np.random.default_rng(seed)
    textures: List[np.ndarray] = []
    for f_idx in range(6):
        im = Image.new("L", (tex_n, tex_n), int(120 + (f_idx % 3) * 20))
        draw = ImageDraw.Draw(im)
        for _ in range(110):
            x0 = int(rng.integers(0, tex_n - 18))
            y0 = int(rng.integers(0, tex_n - 18))
            sz = int(rng.integers(6, 26))
            col = int(rng.integers(20, 240))
            if rng.random() > 0.45:
                draw.rectangle([x0, y0, x0 + sz, y0 + sz], fill=col, outline=25)
            else:
                draw.ellipse([x0, y0, x0 + sz, y0 + sz], fill=col, outline=235)
        textures.append(np.asarray(im.filter(ImageFilter.GaussianBlur(0.5)), dtype=np.uint8))
    return textures


def _render_box_dataset(
    in_dir: Path,
    box_min: np.ndarray,
    box_max: np.ndarray,
    *,
    width: int = 320,
    height: int = 240,
    n_views: int = 24,
    include_depth: bool = False,
) -> Path:
    """Synthesize a calibrated Z-up OpenCV multi-view dataset of an axis-aligned textured box."""
    masks_dir = in_dir / "masks"
    masks_dir.mkdir(parents=True, exist_ok=True)
    depths_dir = in_dir / "depth"
    if include_depth:
        depths_dir.mkdir(parents=True, exist_ok=True)

    textures = _make_face_textures(seed=17)
    tex_n = textures[0].shape[0]
    fx = fy = float(width) * 1.25
    cx, cy = width * 0.5, height * 0.5
    K = [[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]]

    ys, xs = np.mgrid[0:height, 0:width].astype(np.float64)
    # Unit-Z camera rays so ray parameter t == z_cam directly
    ray_cam = np.stack([(xs - cx) / fx, (ys - cy) / fy, np.ones_like(xs)], axis=-1)

    target = 0.5 * (box_min + box_max)
    span = box_max - box_min
    views: List[Dict[str, Any]] = []
    per_ring = n_views // 3
    ring_elevs = (-42.0, 0.0, 42.0)

    for i in range(n_views):
        ring = min(i // per_ring, 2)
        az = 2.0 * math.pi * (i % per_ring) / float(per_ring) + 0.15 * ring
        el = math.radians(ring_elevs[ring])
        dist = 155.0
        cam_pos = target + np.array(
            [
                dist * math.cos(el) * math.cos(az),
                dist * math.cos(el) * math.sin(az),
                dist * math.sin(el),
            ],
            dtype=np.float64,
        )
        R, t = _opencv_look_at_z_up(cam_pos, target)
        # ray_dir_world = R^T @ ray_cam (so P_w(z) = cam_pos + z * ray_dir_world has Z_cam == z)
        ray_dir = ray_cam @ R

        safe_d = np.where(np.abs(ray_dir) > 1e-8, ray_dir, 1.0)
        inv_d = np.where(np.abs(ray_dir) > 1e-8, 1.0 / safe_d, 1e12)
        t0 = (box_min - cam_pos) * inv_d
        t1 = (box_max - cam_pos) * inv_d
        t_enter = np.max(np.minimum(t0, t1), axis=-1)
        t_exit = np.min(np.maximum(t0, t1), axis=-1)
        hit = (t_exit >= np.maximum(t_enter, 1.0)) & (t_enter > 1.0)

        img = np.full((height, width), 20, dtype=np.uint8)
        mask = np.zeros((height, width), dtype=np.uint8)
        mask[hit] = 255

        pts = cam_pos + ray_dir[hit] * t_enter[hit, None]
        norm_pts = (pts - box_min) / span  # in [0, 1]
        d_to_face = np.minimum(norm_pts, 1.0 - norm_pts)
        axis = np.argmin(d_to_face, axis=-1)
        sign = np.where(norm_pts[np.arange(len(pts)), axis] > 0.5, 1, 0)
        fid = axis * 2 + sign

        u = np.zeros(len(pts), dtype=np.float64)
        v = np.zeros(len(pts), dtype=np.float64)
        m0 = axis == 0
        u[m0], v[m0] = norm_pts[m0, 1], norm_pts[m0, 2]
        m1 = axis == 1
        u[m1], v[m1] = norm_pts[m1, 0], norm_pts[m1, 2]
        m2 = axis == 2
        u[m2], v[m2] = norm_pts[m2, 0], norm_pts[m2, 1]
        ui = np.clip((u * (tex_n - 1)).astype(np.int32), 0, tex_n - 1)
        vi = np.clip((v * (tex_n - 1)).astype(np.int32), 0, tex_n - 1)

        gray = np.empty(len(pts), dtype=np.uint8)
        for f in range(6):
            fm = fid == f
            if np.any(fm):
                gray[fm] = textures[f][vi[fm], ui[fm]]
        img[hit] = gray

        img_rel = f"view_{i:03d}.png"
        mask_rel = f"masks/view_{i:03d}.png"
        Image.fromarray(img, mode="L").save(in_dir / img_rel)
        Image.fromarray(mask, mode="L").save(in_dir / mask_rel)

        depth_rel: Optional[str] = None
        if include_depth:
            depth = np.zeros((height, width), dtype=np.float32)
            depth[hit] = t_enter[hit].astype(np.float32)
            depth_rel = f"depth/view_{i:03d}.bin"
            (in_dir / depth_rel).write_bytes(depth.tobytes())

        views.append(
            {
                "id": i,
                "image_path": img_rel,
                "mask_path": mask_rel,
                "depth_bin_path": depth_rel,
                "depth_width": width if include_depth else None,
                "depth_height": height if include_depth else None,
                "width": width,
                "height": height,
                "K": K,
                "R_world_to_cam": R.tolist(),
                "t_world_to_cam_mm": t.tolist(),
                "led_dir_cam": None,
            }
        )

    manifest = {
        "schema_version": 1,
        "units": "mm",
        "world_frame": "z_up",
        "bounds_mm": {
            "min": (box_min - 8.0).tolist(),
            "max": (box_max + 8.0).tolist(),
        },
        "voxel_size_mm": 0.5,
        "views": views,
    }
    poses_path = in_dir / "rig_poses.json"
    poses_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return poses_path


def _render_cylinder_with_depth_and_ps_dataset(
    in_dir: Path,
    radius_mm: float = 15.0,
    height_mm: float = 28.0,
    width: int = 240,
    height: int = 180,
) -> Path:
    """Synthesize a calibrated Z-up cylinder with meter-scale LiDAR depth priors + 4-LED PS burst."""
    masks_dir = in_dir / "masks"
    depths_dir = in_dir / "depth"
    masks_dir.mkdir(parents=True, exist_ok=True)
    depths_dir.mkdir(parents=True, exist_ok=True)

    fx = fy = float(width) * 1.3
    cx, cy = width * 0.5, height * 0.5
    K = [[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]]
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float64)
    ray_cam = np.stack([(xs - cx) / fx, (ys - cy) / fy, np.ones_like(xs)], axis=-1)

    target = np.array([0.0, 0.0, height_mm * 0.5], dtype=np.float64)
    views: List[Dict[str, Any]] = []
    view_id = 0

    def trace_cylinder(cam_pos: np.ndarray, R: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        ray_dir = ray_cam @ R  # P_w(t) = cam_pos + t * ray_dir
        ox, oy, oz = cam_pos
        dx, dy, dz = ray_dir[..., 0], ray_dir[..., 1], ray_dir[..., 2]

        # Infinite cylinder x^2 + y^2 = r^2
        a = dx * dx + dy * dy
        b = 2.0 * (ox * dx + oy * dy)
        c = ox * ox + oy * oy - radius_mm * radius_mm
        disc = b * b - 4.0 * a * c
        valid_side = (a > 1e-10) & (disc >= 0.0)
        sqrt_disc = np.sqrt(np.maximum(disc, 0.0))
        t_side = np.where(valid_side, (-b - sqrt_disc) / np.where(valid_side, 2.0 * a, 1.0), 1e12)
        z_side = oz + t_side * dz
        valid_side &= (t_side > 1.0) & (z_side >= 0.0) & (z_side <= height_mm)
        t_side = np.where(valid_side, t_side, 1e12)

        # Caps z = 0 and z = height_mm
        safe_dz = np.where(np.abs(dz) > 1e-8, dz, 1.0)
        t_top = np.where(np.abs(dz) > 1e-8, (height_mm - oz) / safe_dz, 1e12)
        px_top = ox + t_top * dx
        py_top = oy + t_top * dy
        valid_top = (t_top > 1.0) & (px_top * px_top + py_top * py_top <= radius_mm * radius_mm)
        t_top = np.where(valid_top, t_top, 1e12)

        t_bot = np.where(np.abs(dz) > 1e-8, (0.0 - oz) / safe_dz, 1e12)
        px_bot = ox + t_bot * dx
        py_bot = oy + t_bot * dy
        valid_bot = (t_bot > 1.0) & (px_bot * px_bot + py_bot * py_bot <= radius_mm * radius_mm)
        t_bot = np.where(valid_bot, t_bot, 1e12)

        t_best = np.minimum(t_side, np.minimum(t_top, t_bot))
        hit = t_best < 1e11

        normals_w = np.zeros((height, width, 3), dtype=np.float64)
        is_side = hit & (t_best == t_side)
        is_top = hit & (t_best == t_top) & (~is_side)
        is_bot = hit & (~is_side) & (~is_top)

        px_s = ox + t_best[is_side] * dx[is_side]
        py_s = oy + t_best[is_side] * dy[is_side]
        normals_w[is_side, 0] = px_s / radius_mm
        normals_w[is_side, 1] = py_s / radius_mm
        normals_w[is_top, 2] = 1.0
        normals_w[is_bot, 2] = -1.0
        return hit, t_best, normals_w

    # 24 orbit views across 3 elevation rings (-42, 0, +42 deg, 8/ring) with meter-unit LiDAR depth priors
    cyl_elevs = (-42.0, 0.0, 42.0)
    for i in range(24):
        ring = i // 8
        az = 2.0 * math.pi * (i % 8) / 8.0 + 0.2 * ring
        el = math.radians(cyl_elevs[ring])
        dist = 140.0
        cam_pos = target + np.array(
            [dist * math.cos(el) * math.cos(az), dist * math.cos(el) * math.sin(az), dist * math.sin(el)],
            dtype=np.float64,
        )
        R, t = _opencv_look_at_z_up(cam_pos, target)
        hit, t_best, normals_w = trace_cylinder(cam_pos, R)

        # Lambertian shading from camera direction + subtle procedural pattern
        n_cam = normals_w @ R.T
        shade = np.clip(-n_cam[..., 2], 0.15, 1.0)
        img = np.full((height, width), 16, dtype=np.uint8)
        img[hit] = np.clip(shade[hit] * 210.0, 20, 240).astype(np.uint8)
        mask = np.where(hit, 255, 0).astype(np.uint8)
        depth_m = np.where(hit, t_best / 1000.0, 0.0).astype(np.float32)

        img_rel = f"cyl_{view_id:03d}.png"
        mask_rel = f"masks/cyl_{view_id:03d}.png"
        depth_rel = f"depth/cyl_{view_id:03d}.bin"
        Image.fromarray(img, mode="L").save(in_dir / img_rel)
        Image.fromarray(mask, mode="L").save(in_dir / mask_rel)
        (in_dir / depth_rel).write_bytes(depth_m.tobytes())

        views.append(
            {
                "id": view_id,
                "image_path": img_rel,
                "mask_path": mask_rel,
                "depth_bin_path": depth_rel,
                "depth_width": width,
                "depth_height": height,
                "width": width,
                "height": height,
                "K": K,
                "R_world_to_cam": R.tolist(),
                "t_world_to_cam_mm": t.tolist(),
                "led_dir_cam": None,
            }
        )
        view_id += 1

    # Add 4-LED Photometric Stereo burst from a single viewpoint
    ps_cam_pos = target + np.array([135.0, 0.0, 48.0], dtype=np.float64)
    ps_R, ps_t = _opencv_look_at_z_up(ps_cam_pos, target)
    hit, t_best, normals_w = trace_cylinder(ps_cam_pos, ps_R)
    n_cam = normals_w @ ps_R.T
    led_dirs = [
        np.array([0.0, -0.55, -0.835]),
        np.array([0.55, 0.0, -0.835]),
        np.array([0.0, 0.55, -0.835]),
        np.array([-0.55, 0.0, -0.835]),
    ]
    mask = np.where(hit, 255, 0).astype(np.uint8)
    depth_m = np.where(hit, t_best / 1000.0, 0.0).astype(np.float32)
    for k, ldir in enumerate(led_dirs):
        ldir = ldir / np.linalg.norm(ldir)
        # Surface faces -Z_cam, light direction points toward light (-Z_cam hemisphere)
        ndotl = np.clip(np.sum(n_cam * ldir[None, None, :], axis=-1), 0.0, 1.0)
        # sRGB encode linear Lambertian intensity
        srgb = np.where(ndotl <= 0.0031308, 12.92 * ndotl, 1.055 * np.power(np.maximum(ndotl, 1e-6), 1.0 / 2.4) - 0.055)
        img = np.full((height, width), 12, dtype=np.uint8)
        img[hit] = np.clip(srgb[hit] * 225.0, 15, 245).astype(np.uint8)

        img_rel = f"ps_{k}.png"
        mask_rel = f"masks/ps_{k}.png"
        depth_rel = f"depth/ps_{k}.bin"
        Image.fromarray(img, mode="L").save(in_dir / img_rel)
        Image.fromarray(mask, mode="L").save(in_dir / mask_rel)
        (in_dir / depth_rel).write_bytes(depth_m.tobytes())
        views.append(
            {
                "id": view_id,
                "image_path": img_rel,
                "mask_path": mask_rel,
                "depth_bin_path": depth_rel,
                "depth_width": width,
                "depth_height": height,
                "width": width,
                "height": height,
                "K": K,
                "R_world_to_cam": ps_R.tolist(),
                "t_world_to_cam_mm": ps_t.tolist(),
                "led_dir_cam": ldir.tolist(),
            }
        )
        view_id += 1

    manifest = {
        "schema_version": 1,
        "units": "mm",
        "world_frame": "z_up",
        "bounds_mm": {"min": [-22.0, -22.0, -6.0], "max": [22.0, 22.0, height_mm + 6.0]},
        "voxel_size_mm": 0.4,
        "views": views,
    }
    poses_path = in_dir / "rig_poses.json"
    poses_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return poses_path


def _point_to_box_surface_distance(pts: np.ndarray, bmin: np.ndarray, bmax: np.ndarray) -> np.ndarray:
    """Exact unsigned Euclidean distance from points to the boundary of axis-aligned box [bmin, bmax]."""
    clamped = np.clip(pts, bmin, bmax)
    outside_dist = np.linalg.norm(pts - clamped, axis=-1)
    inside = np.all((pts >= bmin) & (pts <= bmax), axis=-1)
    dist_to_faces = np.minimum(pts - bmin, bmax - pts)
    inside_dist = np.min(dist_to_faces, axis=-1)
    return np.where(inside, inside_dist, outside_dist)


def test_hypermesh_shader_files_and_spdx_headers() -> None:
    expected_shaders = [
        "VisualHull.metal",
        "PatchMatchMVS.metal",
        "SparseTSDF.metal",
        "PhotometricStereo.metal",
    ]
    for name in expected_shaders:
        p = SHADERS_DIR / name
        assert p.is_file(), f"Missing Metal shader: {p}"
        assert p.read_text(encoding="utf-8").splitlines()[0].strip() == "// SPDX-License-Identifier: AGPL-3.0-or-later"

    for swift_name in ("DualContouring.swift", "HyperMeshPipeline.swift", "ShaderSources.generated.swift"):
        p = SWIFT_SRC_DIR / swift_name
        assert p.is_file(), f"Missing Swift source: {p}"
        assert p.read_text(encoding="utf-8").splitlines()[0].strip() == "// SPDX-License-Identifier: AGPL-3.0-or-later"


def test_check_reports_hypermesh_metal_supported() -> None:
    engine = _require_hypermesh_engine()
    proc = subprocess.run([str(engine), "--check"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0
    ev = _parse_json_lines(proc.stdout)[0]
    assert ev["event"] == "check"
    assert ev["ok"] is True
    assert ev["abi"] == 2
    assert ev["metal_supported"] is True
    assert ev["hypermesh_metal_supported"] is True
    assert isinstance(ev["metal_device"], str) and len(ev["metal_device"]) > 0


def test_hypermesh_box_end_to_end_accuracy_and_osmb(tmp_path: Path) -> None:
    """Live Metal end-to-end reconstruction of a 40x30x24 mm textured box (pure MVS + Visual Hull, no depth)."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "box_scene"
    out_dir = tmp_path / "out"
    live_osmb = tmp_path / "live_preview.osmb"
    in_dir.mkdir()

    box_min = np.array([-20.0, -15.0, 0.0], dtype=np.float64)
    box_max = np.array([20.0, 15.0, 24.0], dtype=np.float64)
    poses_path = _render_box_dataset(in_dir, box_min, box_max, width=480, height=360, n_views=30, include_depth=False)

    proc = subprocess.run(
        [
            str(engine),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--poses-json", str(poses_path),
            "--voxel-size-mm", "0.35",
            "--live-mesh-out", str(live_osmb),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"HyperMesh failed:\n{proc.stdout}\n{proc.stderr}"
    events = _parse_json_lines(proc.stdout)
    completed = [e for e in events if e.get("event") == "completed"]
    assert completed, f"Missing completed event: {proc.stdout}"
    done = completed[-1]

    assert done["engine"] == "hypermesh"
    assert done["triangle_count"] > 500
    assert done["peak_rss_mb"] > 0 and done["peak_rss_mb"] < 2048.0
    assert done["thermal_state"] in ("nominal", "fair", "serious", "critical")
    timings = done["stage_timings_ms"]
    for key in ("load", "visual_hull", "patchmatch_mvs", "sparse_tsdf", "dual_contouring", "total"):
        assert key in timings and timings[key] >= 0.0
    assert timings["total"] < 10_000.0, f"Expected < 10 s total runtime, got {timings['total']} ms"

    # Verify binary STL is watertight, outward-wound, and sub-mm accurate
    stl_path = Path(done["stl_path"])
    assert stl_path.is_file() and stl_path.name == "hypermesh_mm.stl"
    mesh = trimesh.load(str(stl_path), force="mesh", process=True)
    assert isinstance(mesh, trimesh.Trimesh)
    assert mesh.is_watertight, "Expected watertight binary STL from Dual Contouring"
    assert mesh.is_winding_consistent, "Expected consistent outward triangle winding"
    assert mesh.volume > 0.0

    extents = mesh.bounds[1] - mesh.bounds[0]
    target_extents = box_max - box_min
    bbox_err_mm = np.abs(extents - target_extents)
    surf_dists = _point_to_box_surface_distance(np.asarray(mesh.vertices, dtype=np.float64), box_min, box_max)
    median_err_mm = float(np.median(surf_dists))
    p95_err_mm = float(np.percentile(surf_dists, 95))

    print(
        f"\n[HyperMesh Box Metrics] timings={timings} peak_rss_mb={done['peak_rss_mb']} "
        f"tris={len(mesh.faces)} extents={np.round(extents, 3).tolist()} "
        f"bbox_err_mm={np.round(bbox_err_mm, 3).tolist()} "
        f"median_err_mm={median_err_mm:.4f} p95_err_mm={p95_err_mm:.4f}"
    )

    assert len(mesh.split()) == 1, f"Expected single clean watertight shell, got {len(mesh.split())} components"
    p1_99_ext = np.percentile(mesh.vertices, 99, axis=0) - np.percentile(mesh.vertices, 1, axis=0)
    p1_99_err = np.abs(p1_99_ext - target_extents)
    print(f"[HyperMesh Box Robust BBox] p1_99_ext={np.round(p1_99_ext, 3).tolist()} p1_99_err_mm={np.round(p1_99_err, 3).tolist()}")
    assert np.all(p1_99_err < 1.15), f"Robust bounding box error too high: {p1_99_err} mm"
    assert np.all(bbox_err_mm < 2.25), f"Raw extreme bounding box error too high: {bbox_err_mm} mm"
    assert median_err_mm < 0.15, f"Median surface error too high: {median_err_mm:.4f} mm"
    assert p95_err_mm < 0.50, f"P95 surface error too high: {p95_err_mm:.4f} mm"

    # Verify atomic OSMB v1 preview format (<4sII6f + float32[3V] + uint32[3F])
    assert live_osmb.is_file()
    raw = live_osmb.read_bytes()
    assert len(raw) >= OSMB_HEADER.size
    magic, v_cnt, f_cnt, minx, miny, minz, maxx, maxy, maxz = OSMB_HEADER.unpack_from(raw, 0)
    assert magic == b"OSMB"
    assert v_cnt > 100 and f_cnt > 100
    assert len(raw) == OSMB_HEADER.size + v_cnt * 12 + f_cnt * 12
    assert maxx > minx and maxy > miny and maxz > minz


def test_hypermesh_cylinder_with_depth_and_4led_ps(tmp_path: Path) -> None:
    """Live Metal reconstruction fusing meter-unit LiDAR depth priors + 4-LED Photometric Stereo normals."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "cyl_scene"
    out_dir = tmp_path / "out"
    in_dir.mkdir()

    radius_mm = 15.0
    height_mm = 28.0
    poses_path = _render_cylinder_with_depth_and_ps_dataset(in_dir, radius_mm=radius_mm, height_mm=height_mm)

    proc = subprocess.run(
        [
            str(engine),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--poses-json", str(poses_path),
            "--voxel-size-mm", "0.4",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"HyperMesh cylinder failed:\n{proc.stdout}\n{proc.stderr}"
    events = _parse_json_lines(proc.stdout)
    done = [e for e in events if e.get("event") == "completed"][-1]
    assert done["ps_groups"] >= 1
    assert done["used_prior_depth"] is True
    assert done["peak_rss_mb"] < 2048.0
    assert done["stage_timings_ms"]["total"] < 10_000.0

    mesh = trimesh.load(done["stl_path"], force="mesh", process=True)
    assert isinstance(mesh, trimesh.Trimesh)
    assert mesh.is_watertight
    assert mesh.is_winding_consistent
    assert mesh.volume > 0.0

    # Measure radial accuracy on side band (4 <= z <= 24 mm)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    side_mask = (verts[:, 2] >= 4.0) & (verts[:, 2] <= height_mm - 4.0)
    radii = np.hypot(verts[side_mask, 0], verts[side_mask, 1])
    med_radial_err = float(np.median(np.abs(radii - radius_mm)))
    z_extent = float(mesh.bounds[1, 2] - mesh.bounds[0, 2])
    height_err = abs(z_extent - height_mm)

    print(
        f"\n[HyperMesh Cylinder+Depth+4LED-PS] timings={done['stage_timings_ms']} "
        f"peak_rss_mb={done['peak_rss_mb']} tris={len(mesh.faces)} "
        f"med_radial_err_mm={med_radial_err:.4f} height_err_mm={height_err:.4f}"
    )

    assert med_radial_err < 0.30, f"Median radial error too high: {med_radial_err:.4f} mm"
    assert height_err < 0.80, f"Height error too high: {height_err:.4f} mm"


def test_hypermesh_security_symlink_and_path_traversal_rejected(tmp_path: Path) -> None:
    """Verify symlinked --poses-json, --live-mesh-out, and traversal/absolute/symlinked view paths fail closed."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    outside = tmp_path / "outside"
    in_dir.mkdir()
    outside.mkdir()

    # Valid minimal image outside and inside
    outside_img = outside / "secret.png"
    Image.fromarray(np.full((32, 32), 128, dtype=np.uint8), mode="L").save(outside_img)
    inside_img = in_dir / "ok.png"
    Image.fromarray(np.full((32, 32), 128, dtype=np.uint8), mode="L").save(inside_img)

    def make_manifest(img_path: str, mask_path: Optional[str] = None) -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "units": "mm",
            "world_frame": "z_up",
            "bounds_mm": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 10.0]},
            "voxel_size_mm": 0.5,
            "views": [
                {
                    "id": 0,
                    "image_path": img_path,
                    "mask_path": mask_path,
                    "depth_bin_path": None,
                    "depth_width": None,
                    "depth_height": None,
                    "width": 32,
                    "height": 32,
                    "K": [[40.0, 0.0, 16.0], [0.0, 40.0, 16.0], [0.0, 0.0, 1.0]],
                    "R_world_to_cam": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                    "t_world_to_cam_mm": [0.0, 0.0, 100.0],
                    "led_dir_cam": None,
                }
            ],
        }

    # 1. Symlinked --poses-json
    real_poses = outside / "real_poses.json"
    real_poses.write_text(json.dumps(make_manifest("ok.png")), encoding="utf-8")
    link_poses = tmp_path / "poses_link.json"
    link_poses.symlink_to(real_poses)
    p1 = subprocess.run(
        [str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--poses-json", str(link_poses)],
        capture_output=True, text=True, timeout=30,
    )
    assert p1.returncode == 1
    assert "symlink" in p1.stdout.lower()

    # 2. Symlinked --live-mesh-out target & parent dir
    good_poses = in_dir / "rig_poses.json"
    good_poses.write_text(json.dumps(make_manifest("ok.png")), encoding="utf-8")
    live_link = tmp_path / "live_link.osmb"
    live_link.symlink_to(outside / "escape.osmb")
    p2 = subprocess.run(
        [
            str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(out_dir),
            "--poses-json", str(good_poses), "--live-mesh-out", str(live_link),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert p2.returncode == 1
    assert "symlink" in p2.stdout.lower()

    live_dir_link = tmp_path / "live_dir_link"
    live_dir_link.symlink_to(outside)
    p2b = subprocess.run(
        [
            str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(out_dir),
            "--poses-json", str(good_poses), "--live-mesh-out", str(live_dir_link / "preview.osmb"),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert p2b.returncode == 1
    assert "symlink" in p2b.stdout.lower()

    # 3. Relative path traversal (../outside/secret.png)
    trav_poses = in_dir / "trav_poses.json"
    trav_poses.write_text(json.dumps(make_manifest("../outside/secret.png")), encoding="utf-8")
    p3 = subprocess.run(
        [str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--poses-json", str(trav_poses)],
        capture_output=True, text=True, timeout=30,
    )
    assert p3.returncode == 1
    assert "unsafe" in p3.stdout.lower() or "forbidden" in p3.stdout.lower()

    # 4. Absolute image_path
    abs_poses = in_dir / "abs_poses.json"
    abs_poses.write_text(json.dumps(make_manifest(str(outside_img))), encoding="utf-8")
    p4 = subprocess.run(
        [str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--poses-json", str(abs_poses)],
        capture_output=True, text=True, timeout=30,
    )
    assert p4.returncode == 1
    assert "relative" in p4.stdout.lower()

    # 5. Symlinked image_path inside input_dir
    (in_dir / "sym_img.png").symlink_to(outside_img)
    sym_poses = in_dir / "sym_poses.json"
    sym_poses.write_text(json.dumps(make_manifest("sym_img.png")), encoding="utf-8")
    p5 = subprocess.run(
        [str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--poses-json", str(sym_poses)],
        capture_output=True, text=True, timeout=30,
    )
    assert p5.returncode == 1
    assert "symlink" in p5.stdout.lower()


def test_hypermesh_input_bounds_and_nonfinite_poses_rejected(tmp_path: Path) -> None:
    """Verify non-finite R/t, oversized depth_width/depth_height, and views > 512 fail closed with exit 1."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    Image.fromarray(np.full((32, 32), 128, dtype=np.uint8), mode="L").save(in_dir / "ok.png")

    def base_view(vid: int = 0) -> Dict[str, Any]:
        return {
            "id": vid,
            "image_path": "ok.png",
            "mask_path": None,
            "depth_bin_path": None,
            "depth_width": None,
            "depth_height": None,
            "width": 32,
            "height": 32,
            "K": [[40.0, 0.0, 16.0], [0.0, 40.0, 16.0], [0.0, 0.0, 1.0]],
            "R_world_to_cam": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            "t_world_to_cam_mm": [0.0, 0.0, 100.0],
            "led_dir_cam": None,
        }

    def run_manifest(manifest_obj: Dict[str, Any], name: str) -> subprocess.CompletedProcess[str]:
        p = in_dir / name
        p.write_text(json.dumps(manifest_obj), encoding="utf-8")
        return subprocess.run(
            [str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--poses-json", str(p)],
            capture_output=True,
            text=True,
            timeout=30,
        )

    # 1. Non-finite R_world_to_cam (1e40 overflows Float32 to +inf)
    v_bad_r = base_view()
    v_bad_r["R_world_to_cam"][0][0] = 1e40
    res_r = run_manifest(
        {
            "schema_version": 1, "units": "mm", "world_frame": "z_up",
            "bounds_mm": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 10.0]},
            "voxel_size_mm": 0.5, "views": [v_bad_r],
        },
        "bad_r.json",
    )
    assert res_r.returncode == 1
    assert "non-finite" in res_r.stdout.lower()

    # 2. Non-finite t_world_to_cam_mm (1e40 overflows Float32 to +inf)
    v_bad_t = base_view()
    v_bad_t["t_world_to_cam_mm"][2] = 1e40
    res_t = run_manifest(
        {
            "schema_version": 1, "units": "mm", "world_frame": "z_up",
            "bounds_mm": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 10.0]},
            "voxel_size_mm": 0.5, "views": [v_bad_t],
        },
        "bad_t.json",
    )
    assert res_t.returncode == 1
    assert "non-finite" in res_t.stdout.lower()

    # 3. Oversized depth_width / depth_height (> 4096)
    v_bad_depth = base_view()
    v_bad_depth["depth_width"] = 8192
    v_bad_depth["depth_height"] = 8192
    res_d = run_manifest(
        {
            "schema_version": 1, "units": "mm", "world_frame": "z_up",
            "bounds_mm": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 10.0]},
            "voxel_size_mm": 0.5, "views": [v_bad_depth],
        },
        "bad_depth.json",
    )
    assert res_d.returncode == 1
    assert "depth_width" in res_d.stdout.lower() or "range" in res_d.stdout.lower()

    # 4. Oversized view width (> 16384)
    v_bad_dim = base_view()
    v_bad_dim["width"] = 32768
    res_dim = run_manifest(
        {
            "schema_version": 1, "units": "mm", "world_frame": "z_up",
            "bounds_mm": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 10.0]},
            "voxel_size_mm": 0.5, "views": [v_bad_dim],
        },
        "bad_dim.json",
    )
    assert res_dim.returncode == 1

    # 5. views.count > 512
    res_many = run_manifest(
        {
            "schema_version": 1, "units": "mm", "world_frame": "z_up",
            "bounds_mm": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 10.0]},
            "voxel_size_mm": 0.5, "views": [base_view(i) for i in range(513)],
        },
        "too_many_views.json",
    )
    assert res_many.returncode == 1
    assert "512" in res_many.stdout or "range" in res_many.stdout.lower()


def _render_holed_block_dataset(
    in_dir: Path,
    box_min: np.ndarray,
    box_max: np.ndarray,
    hole_radius_mm: float = 5.0,
    *,
    width: int = 480,
    height: int = 360,
    include_noisy_depth: bool = True,
    depth_noise_sigma_mm: float = 1.5,
    low_contrast_matte: bool = False,
) -> Path:
    """Synthesize a flat-topped block with a vertical Ø10 through-hole, max elevation 62 deg (NO overhead 90 deg).

    Mirrors the real turntable visual-hull Z-cone-cap + noisy 256x192 depth failure mode.
    """
    masks_dir = in_dir / "masks"
    masks_dir.mkdir(parents=True, exist_ok=True)
    depths_dir = in_dir / "depth"
    if include_noisy_depth:
        depths_dir.mkdir(parents=True, exist_ok=True)

    rng = np.random.default_rng(77)
    textures = _make_face_textures(seed=31)
    if low_contrast_matte:
        # Subtle matte plastic micro-grain (std ~ 6-10 gray levels, flat center with edge shading)
        matte_textures = []
        for f_idx, tex in enumerate(textures):
            base_val = 148.0 + (f_idx % 3) * 8.0
            subtle = np.clip(base_val + (tex.astype(np.float64) - 128.0) * 0.14, 90, 210).astype(np.uint8)
            matte_textures.append(subtle)
        textures = matte_textures
    tex_n = textures[0].shape[0]

    fx = fy = float(width) * 1.25
    cx, cy = width * 0.5, height * 0.5
    K = [[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]]
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float64)
    ray_cam = np.stack([(xs - cx) / fx, (ys - cy) / fy, np.ones_like(xs)], axis=-1)

    target = 0.5 * (box_min + box_max)
    span = box_max - box_min
    views: List[Dict[str, Any]] = []
    # Max ring is 62 deg (no overhead 90 deg -> visual hull forms a +7..10 mm Z cone cap above box_max[2])
    ring_elevs = (15.0, 38.0, 62.0)
    per_ring = 10
    dw, dh = 256, 192
    dys, dxs = np.mgrid[0:dh, 0:dw].astype(np.float64)
    d_fx = fx * (dw / float(width))
    d_fy = fy * (dh / float(height))
    d_cx = cx * (dw / float(width))
    d_cy = cy * (dh / float(height))
    d_ray_cam = np.stack([(dxs - d_cx) / d_fx, (dys - d_cy) / d_fy, np.ones_like(dxs)], axis=-1)

    def trace_holed_box(cam_pos: np.ndarray, R: np.ndarray, r_cam: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        ray_dir = r_cam @ R
        safe_d = np.where(np.abs(ray_dir) > 1e-8, ray_dir, 1.0)
        inv_d = np.where(np.abs(ray_dir) > 1e-8, 1.0 / safe_d, 1e12)
        t0 = (box_min - cam_pos) * inv_d
        t1 = (box_max - cam_pos) * inv_d
        t_enter = np.max(np.minimum(t0, t1), axis=-1)
        t_exit = np.min(np.maximum(t0, t1), axis=-1)
        box_hit = (t_exit > np.maximum(t_enter, 1.0)) & (t_enter > 1.0)

        # Vertical cylinder hole x^2 + y^2 < r^2
        ox, oy = float(cam_pos[0]), float(cam_pos[1])
        dx, dy = ray_dir[..., 0], ray_dir[..., 1]
        a = dx * dx + dy * dy
        b = 2.0 * (ox * dx + oy * dy)
        c = ox * ox + oy * oy - hole_radius_mm * hole_radius_mm
        disc = b * b - 4.0 * a * c
        cyl_valid = (a > 1e-10) & (disc > 0.0)
        sqrt_disc = np.sqrt(np.maximum(disc, 0.0))
        safe_2a = np.where(cyl_valid, 2.0 * a, 1.0)
        tc1 = np.where(cyl_valid, (-b + sqrt_disc) / safe_2a, -1e12)

        # CSG difference: box interval [t_enter, t_exit] minus cylinder interval (tc0, tc1)
        t_best = np.full(t_enter.shape, 1e12, dtype=np.float64)
        is_inner_cyl = np.zeros(t_enter.shape, dtype=bool)
        # First entry survives if outside cylinder at t_enter
        enter_pt_xy = (ox + t_enter * dx) ** 2 + (oy + t_enter * dy) ** 2
        enter_ok = box_hit & (enter_pt_xy >= hole_radius_mm * hole_radius_mm)
        t_best = np.where(enter_ok, t_enter, t_best)
        # Otherwise ray entered inside the vertical hole: hits inner cylinder wall at tc1 if tc1 in (t_enter, t_exit)
        inner_hit = box_hit & (~enter_ok) & cyl_valid & (tc1 > t_enter) & (tc1 < t_exit) & (tc1 > 1.0)
        t_best = np.where(inner_hit, tc1, t_best)
        is_inner_cyl = inner_hit
        hit = t_best < 1e11
        return hit, t_best, is_inner_cyl

    for i in range(len(ring_elevs) * per_ring):
        ring = i // per_ring
        az = 2.0 * math.pi * (i % per_ring) / float(per_ring) + 0.18 * ring
        el = math.radians(ring_elevs[ring])
        dist = 165.0
        cam_pos = target + np.array(
            [dist * math.cos(el) * math.cos(az), dist * math.cos(el) * math.sin(az), dist * math.sin(el)],
            dtype=np.float64,
        )
        R, t = _opencv_look_at_z_up(cam_pos, target)
        hit, t_best, is_inner_cyl = trace_holed_box(cam_pos, R, ray_cam)

        img = np.full((height, width), 18, dtype=np.uint8)
        mask = np.where(hit, 255, 0).astype(np.uint8)
        ray_dir = ray_cam @ R
        pts = cam_pos + ray_dir[hit] * t_best[hit, None]
        norm_pts = np.clip((pts - box_min) / span, 0.0, 1.0)
        d_to_face = np.minimum(norm_pts, 1.0 - norm_pts)
        axis = np.argmin(d_to_face, axis=-1)
        sign = np.where(norm_pts[np.arange(len(pts)), axis] > 0.5, 1, 0)
        fid = axis * 2 + sign

        u = np.zeros(len(pts), dtype=np.float64)
        v = np.zeros(len(pts), dtype=np.float64)
        m0 = axis == 0
        u[m0], v[m0] = norm_pts[m0, 1], norm_pts[m0, 2]
        m1 = axis == 1
        u[m1], v[m1] = norm_pts[m1, 0], norm_pts[m1, 2]
        m2 = axis == 2
        u[m2], v[m2] = norm_pts[m2, 0], norm_pts[m2, 1]
        ui = np.clip((u * (tex_n - 1)).astype(np.int32), 0, tex_n - 1)
        vi = np.clip((v * (tex_n - 1)).astype(np.int32), 0, tex_n - 1)

        gray = np.empty(len(pts), dtype=np.uint8)
        for f in range(6):
            fm = fid == f
            if np.any(fm):
                gray[fm] = textures[f][vi[fm], ui[fm]]
        # Darken inner hole wall slightly for realistic occlusion shading
        inner_hit_flat = is_inner_cyl[hit]
        gray[inner_hit_flat] = np.clip(gray[inner_hit_flat].astype(np.float64) * 0.65, 25, 220).astype(np.uint8)
        img[hit] = gray

        img_rel = f"hb_{i:03d}.png"
        mask_rel = f"masks/hb_{i:03d}.png"
        Image.fromarray(img, mode="L").save(in_dir / img_rel)
        Image.fromarray(mask, mode="L").save(in_dir / mask_rel)

        depth_rel: Optional[str] = None
        if include_noisy_depth:
            dhit, dt_best, _ = trace_holed_box(cam_pos, R, d_ray_cam)
            noisy = dt_best + rng.normal(0.0, depth_noise_sigma_mm, size=dt_best.shape)
            depth_arr = np.where(dhit & (noisy > 5.0), noisy, 0.0).astype(np.float32)
            depth_rel = f"depth/hb_{i:03d}.bin"
            (in_dir / depth_rel).write_bytes(depth_arr.tobytes())

        views.append(
            {
                "id": i,
                "image_path": img_rel,
                "mask_path": mask_rel,
                "depth_bin_path": depth_rel,
                "depth_width": dw if include_noisy_depth else None,
                "depth_height": dh if include_noisy_depth else None,
                "width": width,
                "height": height,
                "K": K,
                "R_world_to_cam": R.tolist(),
                "t_world_to_cam_mm": t.tolist(),
                "led_dir_cam": None,
            }
        )

    manifest = {
        "schema_version": 1,
        "units": "mm",
        "world_frame": "z_up",
        "bounds_mm": {
            "min": [float(box_min[0] - 6.0), float(box_min[1] - 6.0), float(box_min[2])],
            "max": (box_max + 12.0).tolist(),
        },
        "voxel_size_mm": 0.35,
        "views": views,
    }
    poses_path = in_dir / "rig_poses.json"
    poses_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return poses_path


def test_hypermesh_no_z_cone_cap_and_clean_genus_with_noisy_depth(tmp_path: Path) -> None:
    """Verify zero Z-cone cap bloat, single positive-volume solid, and clean genus under 1.5 mm noisy depth + pure MVS."""
    engine = _require_hypermesh_engine()
    # 44x32x12 mm flange block with Ø12 mm through-hole (12 mm < 12*tan(62°)=22.6 mm so 62° ring sees through hole,
    # while lack of 90° overhead view produces a +7..10 mm Visual-Hull Z-cone cap above z=12 mm).
    box_min = np.array([-22.0, -16.0, 0.0], dtype=np.float64)
    box_max = np.array([22.0, 16.0, 12.0], dtype=np.float64)
    hole_r = 6.0

    for mode_name, use_depth, low_contrast, max_genus in (
        ("noisy_256x192_depth", True, False, 1),
        ("pure_mvs_matte_top", False, True, 16),
    ):
        in_dir = tmp_path / f"in_{mode_name}"
        out_dir = tmp_path / f"out_{mode_name}"
        in_dir.mkdir()
        poses_path = _render_holed_block_dataset(
            in_dir,
            box_min,
            box_max,
            hole_radius_mm=hole_r,
            include_noisy_depth=use_depth,
            depth_noise_sigma_mm=1.5,
            low_contrast_matte=low_contrast,
        )
        proc = subprocess.run(
            [
                str(engine),
                "--engine", "hypermesh",
                "--input-dir", str(in_dir),
                "--output-dir", str(out_dir),
                "--poses-json", str(poses_path),
                "--voxel-size-mm", "0.35",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, f"{mode_name} failed:\n{proc.stdout}\n{proc.stderr}"
        done = [e for e in _parse_json_lines(proc.stdout) if e.get("event") == "completed"][-1]
        stl_path = Path(done["stl_path"])
        stl_mb = stl_path.stat().st_size / (1024.0 * 1024.0)
        mesh = trimesh.load(str(stl_path), force="mesh", process=True)
        assert isinstance(mesh, trimesh.Trimesh)
        assert mesh.is_watertight, f"{mode_name}: expected watertight mesh"
        assert mesh.is_winding_consistent, f"{mode_name}: expected consistent outward winding"
        assert mesh.volume > 0.0

        comps = mesh.split()
        euler = int(mesh.euler_number)
        genus = (2 - euler) // 2
        z_top_err = float(mesh.bounds[1, 2] - box_max[2])

        # Exact surface distance to holed block (minimum of outer box distance and inner cylinder distance)
        verts = np.asarray(mesh.vertices, dtype=np.float64)
        d_box = _point_to_box_surface_distance(verts, box_min, box_max)
        r_xy = np.hypot(verts[:, 0], verts[:, 1])
        d_cyl = np.abs(r_xy - hole_r)
        # Only count cylinder surface for points within z in [0, 12]
        z_clamped_err = np.maximum(0.0, np.maximum(box_min[2] - verts[:, 2], verts[:, 2] - box_max[2]))
        d_hole_surf = np.hypot(d_cyl, z_clamped_err)
        surf_err = np.minimum(d_box, d_hole_surf)
        med_err = float(np.median(surf_err))

        print(
            f"\n[HyperMesh {mode_name}] timings={done['stage_timings_ms']} "
            f"stl_mb={stl_mb:.2f} tris={len(mesh.faces)} comps={len(comps)} "
            f"genus={genus} z_top_err_mm={z_top_err:+.3f} med_err_mm={med_err:.4f}"
        )

        assert len(comps) == 1, f"{mode_name}: expected 1 positive-volume solid shell, got {len(comps)}"
        assert 1 <= genus <= max_genus, f"{mode_name}: expected genus in 1..{max_genus}, got genus={genus}"
        assert abs(z_top_err) < 0.50, f"{mode_name}: Z-cone cap not carved (z_top_err={z_top_err:+.3f} mm)"
        assert med_err < 0.20, f"{mode_name}: median surface error too high ({med_err:.4f} mm)"
        assert stl_mb < 15.0, f"{mode_name}: STL unexpectedly bloated ({stl_mb:.2f} MB)"


def test_hypermesh_turntable_z0_clamp_and_negative_z_preservation(tmp_path: Path) -> None:
    """Verify turntable scans with bounds_mm.min.z = -5.0 clamp to Z >= 0 while below-platter scans keep Z < 0."""
    engine = _require_hypermesh_engine()

    # Case A: Single-pass turntable scan (all cameras z > 0) with legacy bounds_mm.min.z = -5.0
    in_tt = tmp_path / "in_turntable"
    out_tt = tmp_path / "out_turntable"
    in_tt.mkdir()
    hb_min = np.array([-22.0, -16.0, 0.0], dtype=np.float64)
    hb_max = np.array([22.0, 16.0, 12.0], dtype=np.float64)
    poses_tt = _render_holed_block_dataset(
        in_tt, hb_min, hb_max, hole_radius_mm=6.0, include_noisy_depth=True, depth_noise_sigma_mm=2.0
    )
    # Explicitly inject legacy -5.0 mm Z lower bound (mirrors pre-2A.6 blender_render.py / hypermesh_poses.py)
    manifest = json.loads(poses_tt.read_text(encoding="utf-8"))
    manifest["bounds_mm"]["min"][2] = -5.0
    poses_tt.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    proc_tt = subprocess.run(
        [
            str(engine), "--engine", "hypermesh",
            "--input-dir", str(in_tt), "--output-dir", str(out_tt),
            "--poses-json", str(poses_tt), "--voxel-size-mm", "0.35",
        ],
        capture_output=True, text=True, timeout=60,
    )
    assert proc_tt.returncode == 0, f"Turntable Z>=0 test failed:\n{proc_tt.stdout}\n{proc_tt.stderr}"
    events_tt = _parse_json_lines(proc_tt.stdout)
    notices_tt = [e.get("message", "") for e in events_tt if e.get("event") == "notice"]
    assert any("clamping bounds_mm.min.z" in msg for msg in notices_tt), f"Expected Z>=0 clamp notice: {notices_tt}"

    done_tt = [e for e in events_tt if e.get("event") == "completed"][-1]
    mesh_tt = trimesh.load(done_tt["stl_path"], force="mesh", process=True)
    assert isinstance(mesh_tt, trimesh.Trimesh)
    assert mesh_tt.is_watertight and mesh_tt.is_winding_consistent
    assert len(mesh_tt.split()) == 1
    genus_tt = (2 - int(mesh_tt.euler_number)) // 2
    z_min_tt = float(mesh_tt.bounds[0, 2])
    z_max_tt = float(mesh_tt.bounds[1, 2])
    print(
        f"\n[HyperMesh Turntable Z>=0 Clamp + 2.0mm Noisy Despike] "
        f"z=[{z_min_tt:.3f}, {z_max_tt:.3f}] genus={genus_tt} tris={len(mesh_tt.faces)} "
        f"timings={done_tt['stage_timings_ms']}"
    )
    # No -5.0 mm underground pedestal slab!
    assert z_min_tt >= -0.45, f"Underground slab below Z=0 was not clamped: z_min={z_min_tt:.3f} mm"
    assert abs(z_max_tt - 12.0) < 0.50, f"Top Z error too high: {z_max_tt:.3f} mm"
    assert genus_tt == 1, f"Expected exact genus=1 after flood-fill + 1-voxel despike under 2.0mm noise, got {genus_tt}"

    # Case B: Dual-pass / below-platter scan (cameras include z < 0) spanning z = -8..+8 mm
    in_neg = tmp_path / "in_below_platter"
    out_neg = tmp_path / "out_below_platter"
    in_neg.mkdir()
    neg_min = np.array([-16.0, -12.0, -8.0], dtype=np.float64)
    neg_max = np.array([16.0, 12.0, 8.0], dtype=np.float64)
    poses_neg = _render_box_dataset(in_neg, neg_min, neg_max, width=320, height=240, n_views=24, include_depth=True)

    proc_neg = subprocess.run(
        [
            str(engine), "--engine", "hypermesh",
            "--input-dir", str(in_neg), "--output-dir", str(out_neg),
            "--poses-json", str(poses_neg), "--voxel-size-mm", "0.45",
        ],
        capture_output=True, text=True, timeout=60,
    )
    assert proc_neg.returncode == 0, f"Below-platter test failed:\n{proc_neg.stdout}\n{proc_neg.stderr}"
    events_neg = _parse_json_lines(proc_neg.stdout)
    notices_neg = [e.get("message", "") for e in events_neg if e.get("event") == "notice"]
    assert not any("clamping bounds_mm.min.z" in msg for msg in notices_neg), (
        f"Unexpected Z>=0 clamp when cameras look from z < 0: {notices_neg}"
    )
    done_neg = [e for e in events_neg if e.get("event") == "completed"][-1]
    mesh_neg = trimesh.load(done_neg["stl_path"], force="mesh", process=True)
    assert isinstance(mesh_neg, trimesh.Trimesh)
    assert mesh_neg.is_watertight and mesh_neg.is_winding_consistent
    assert float(mesh_neg.bounds[0, 2]) <= -7.2, (
        f"Negative Z geometry was truncated for below-platter scan: z_min={mesh_neg.bounds[0, 2]:.3f} mm"
    )
    assert (2 - int(mesh_neg.euler_number)) // 2 == 0


def test_hypermesh_vision_mask_without_mask_path(tmp_path: Path) -> None:
    """Verify --vision-mask true runs in-Swift ANE foreground masking cleanly when mask_path is null."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "vision_scene"
    out_dir = tmp_path / "out"
    in_dir.mkdir()

    box_min = np.array([-18.0, -14.0, 0.0], dtype=np.float64)
    box_max = np.array([18.0, 14.0, 22.0], dtype=np.float64)
    poses_path = _render_box_dataset(in_dir, box_min, box_max, width=320, height=240, n_views=18, include_depth=True)

    # Strip all precomputed mask_path entries so HyperMesh must generate masks via ANE Vision
    manifest = json.loads(poses_path.read_text(encoding="utf-8"))
    for v in manifest["views"]:
        v["mask_path"] = None
    poses_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    proc = subprocess.run(
        [
            str(engine),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--poses-json", str(poses_path),
            "--voxel-size-mm", "0.45",
            "--vision-mask", "true",
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"Vision-masked HyperMesh failed:\n{proc.stdout}\n{proc.stderr}"
    events = _parse_json_lines(proc.stdout)
    notices = [e.get("message", "") for e in events if e.get("event") == "notice"]
    assert any("ANE Vision masking" in m for m in notices), f"Expected ANE Vision masking notice: {notices}"

    done = [e for e in events if e.get("event") == "completed"][-1]
    total_v = len(manifest["views"])
    applied = int(done.get("vision_masks_applied", 0))
    fallback = int(done.get("vision_masks_fallback", 0))
    assert applied + fallback == total_v

    mesh = trimesh.load(done["stl_path"], force="mesh", process=True)
    assert isinstance(mesh, trimesh.Trimesh)
    assert mesh.is_watertight and mesh.is_winding_consistent
    assert mesh.volume > 0.0
    surf_err = _point_to_box_surface_distance(np.asarray(mesh.vertices, dtype=np.float64), box_min, box_max)
    med_err = float(np.median(surf_err))
    print(
        f"\n[HyperMesh Vision Mask] applied={applied}/{total_v} fallback={fallback} "
        f"med_err_mm={med_err:.4f} timings={done['stage_timings_ms']}"
    )
    assert med_err < 0.25, f"Median surface error too high under Vision masking: {med_err:.4f} mm"


def test_hypermesh_portrait_exif6_depth_rotation(tmp_path: Path) -> None:
    """Verify landscape sensor float32 depth + EXIF orientation=6 sidecar rotates cleanly to portrait photos."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "portrait_scene"
    out_dir = tmp_path / "out"
    in_dir.mkdir()

    # Asymmetric off-center tall box: wrong/unrotated landscape depth would wildly distort the top/side geometry
    box_min = np.array([-9.0, -7.0, 0.0], dtype=np.float64)
    box_max = np.array([15.0, 7.0, 30.0], dtype=np.float64)
    portrait_w, portrait_h = 240, 320
    poses_path = _render_box_dataset(
        in_dir, box_min, box_max, width=portrait_w, height=portrait_h, n_views=24, include_depth=True
    )

    manifest = json.loads(poses_path.read_text(encoding="utf-8"))
    for v in manifest["views"]:
        depth_rel = v["depth_bin_path"]
        assert depth_rel is not None
        d_path = in_dir / depth_rel
        upright = np.frombuffer(d_path.read_bytes(), dtype=np.float32).reshape((portrait_h, portrait_w))
        # Inverse of EXIF 6 (90° CW): rotate 90° CCW so applying EXIF 6 restores exact upright (portrait_h, portrait_w)
        # Note: np.rot90(..., k=1) is 90° CCW, giving shape (portrait_w=240, portrait_h=320) -> width=320, height=240
        sensor_landscape = np.ascontiguousarray(np.rot90(upright, k=1), dtype=np.float32)
        assert sensor_landscape.shape == (portrait_w, portrait_h)
        d_path.write_bytes(sensor_landscape.tobytes())
        v["depth_width"] = portrait_h   # 320 (landscape sensor width)
        v["depth_height"] = portrait_w  # 240 (landscape sensor height)
        sidecar = d_path.with_suffix(".json")
        sidecar.write_text(
            json.dumps({"width": portrait_h, "height": portrait_w, "orientation": 6}),
            encoding="utf-8",
        )
    poses_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    proc = subprocess.run(
        [
            str(engine),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--poses-json", str(poses_path),
            "--voxel-size-mm", "0.45",
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"Portrait EXIF-6 depth test failed:\n{proc.stdout}\n{proc.stderr}"
    events = _parse_json_lines(proc.stdout)
    done = [e for e in events if e.get("event") == "completed"][-1]
    assert int(done.get("depth_maps_rotated", 0)) == len(manifest["views"]), (
        f"Expected all {len(manifest['views'])} depth maps rotated, got {done.get('depth_maps_rotated')}"
    )

    mesh = trimesh.load(done["stl_path"], force="mesh", process=True)
    assert isinstance(mesh, trimesh.Trimesh)
    assert mesh.is_watertight and mesh.is_winding_consistent
    assert len(mesh.split()) == 1
    assert (2 - int(mesh.euler_number)) // 2 == 0

    extents = mesh.bounds[1] - mesh.bounds[0]
    target_extents = box_max - box_min
    ext_err = np.abs(extents - target_extents)
    surf_err = _point_to_box_surface_distance(np.asarray(mesh.vertices, dtype=np.float64), box_min, box_max)
    med_err = float(np.median(surf_err))
    print(
        f"\n[HyperMesh Portrait EXIF-6 Depth] rotated={done['depth_maps_rotated']} "
        f"extents={np.round(extents, 3).tolist()} ext_err={np.round(ext_err, 3).tolist()} "
        f"med_err_mm={med_err:.4f}"
    )
    assert np.all(ext_err < 1.25), f"Rotated depth extents error too high: {ext_err}"
    assert med_err < 0.25, f"Rotated depth median surface error too high: {med_err:.4f} mm"


def test_hypermesh_bridge_sever_preserves_thin_wall_and_holes(tmp_path: Path) -> None:
    """Directly verify cleanSparseTSDFTopology severs 1-voxel surface bridges without eroding a 1.6 mm thin wall or genus=1 hole."""
    swiftc = subprocess.run(["which", "swiftc"], capture_output=True, text=True)
    if sys.platform != "darwin" or swiftc.returncode != 0:
        pytest.skip("requires macOS swiftc")

    # Compile DualContouring.swift + minimal stub harness to unit-test cleanSparseTSDFTopology directly on exact voxels
    harness_swift = r"""
import Foundation
import simd

func isSymlink(_ url: URL) -> Bool { false }

func runTest() {
    let voxel: Float = 0.40  // 1.6 mm thin wall = 4.0 voxels thick
    let bxCount = 6, byCount = 6, bzCount = 6  // 48^3 grid = 19.2 mm cube
    let nx = bxCount * 8, ny = byCount * 8, nz = bzCount * 8
    let totalBlocks = bxCount * byCount * bzCount

    var blockTable = [UInt32](repeating: SparseTSDFVolume.emptyExterior, count: totalBlocks)
    var activeBlocks: [SIMD3<Int>] = []
    for bz in 0..<bzCount {
        for by in 0..<byCount {
            for bx in 0..<bxCount {
                let flat = (bz * byCount + by) * bxCount + bx
                blockTable[flat] = UInt32(activeBlocks.count)
                activeBlocks.append(SIMD3<Int>(bx, by, bz))
            }
        }
    }

    let activeVoxels = activeBlocks.count * 512
    var tsdf = [Float](repeating: 1.0, count: activeVoxels)
    var scratch = [Float](repeating: 1.0, count: activeVoxels)
    var weights = [Float](repeating: 10.0, count: activeVoxels)
    var normals = [SIMD4<Float>](repeating: SIMD4<Float>(0, 0, 0, 0), count: 1)

    func idxOf(_ x: Int, _ y: Int, _ z: Int) -> Int {
        let bFlat = ((z >> 3) * byCount + (y >> 3)) * bxCount + (x >> 3)
        let bId = Int(blockTable[bFlat])
        return (bId << 9) | ((z & 7) << 6) | ((y & 7) << 3) | (x & 7)
    }

    // Build a 1.6 mm (4-voxel) thin-walled flat plate with a Ø4.8 mm (radius 6 voxels) through-hole -> exact genus = 1
    // x in 8..39, y in 8..39, z in 16..19 (4 voxels = 1.6 mm thick)
    let cx: Float = 23.5, cy: Float = 23.5, holeR: Float = 6.0
    for z in 16...19 {
        for y in 8...39 {
            for x in 8...39 {
                let r = hypot(Float(x) - cx, Float(y) - cy)
                if r >= holeR {
                    tsdf[idxOf(x, y, z)] = -0.8
                }
            }
        }
    }

    // Inject a 1-voxel exterior-to-exterior surface arch/bridge above the plate (creating an artificial genus +1 handle!)
    // Bridge rises at (12, 12, 20..21), spans across (12..18, 12, 21), drops back at (18, 12, 20..21)
    tsdf[idxOf(12, 12, 20)] = -0.6
    tsdf[idxOf(18, 12, 20)] = -0.6
    for x in 12...18 {
        tsdf[idxOf(x, 12, 21)] = -0.6
    }

    // Also inject an enclosed 2x2x2 internal air micro-cavity inside the solid region? (plate is 4 thick, put 1-voxel cavity at z=17,18)
    tsdf[idxOf(32, 32, 17)] = 0.5
    tsdf[idxOf(32, 32, 18)] = 0.5

    tsdf.withUnsafeMutableBufferPointer { tPtr in
        scratch.withUnsafeMutableBufferPointer { sPtr in
            cleanSparseTSDFTopology(
                tsdfValues: tPtr,
                scratchValues: sPtr,
                blockTable: blockTable,
                activeBlocks: activeBlocks,
                bxCount: bxCount,
                byCount: byCount,
                bzCount: bzCount
            )
        }
    }

    // Verify 1-voxel bridge arch center is severed (> 0)
    assert(tsdf[idxOf(15, 12, 21)] > 0.0, "1-voxel surface bridge was NOT severed!")
    // Verify 1.6 mm thin wall remains 100% intact across all 4 thickness layers (z=16..19)
    for z in 16...19 {
        assert(tsdf[idxOf(10, 24, z)] < 0.0, "1.6 mm thin wall eroded at z=\(z)!")
        assert(tsdf[idxOf(8, 8, z)] < 0.0, "Sharp 90-deg thin-wall corner eroded at z=\(z)!")
    }
    // Verify through-hole remains open (> 0)
    assert(tsdf[idxOf(23, 23, 17)] > 0.0, "Through-hole was wrongly closed!")
    // Verify enclosed micro-cavity was sealed (< 0)
    assert(tsdf[idxOf(32, 32, 17)] < 0.0 && tsdf[idxOf(32, 32, 18)] < 0.0, "Enclosed cavity not sealed!")

    // Extract mesh and emit STL so Python verifies exact watertightness + genus == 1!
    let outPath = CommandLine.arguments[1]
    tsdf.withUnsafeBufferPointer { tBuf in
        weights.withUnsafeBufferPointer { wBuf in
            normals.withUnsafeBufferPointer { nBuf in
                let vol = SparseTSDFVolume(
                    originMm: SIMD3<Float>(0, 0, 0),
                    voxelSizeMm: voxel,
                    nx: nx, ny: ny, nz: nz,
                    bxCount: bxCount, byCount: byCount, bzCount: bzCount,
                    blockTable: blockTable,
                    activeBlocks: activeBlocks,
                    tsdfValues: tBuf,
                    tsdfWeights: wBuf,
                    tsdfNormals: nBuf,
                    hasPSNormals: false
                )
                let mesh = extractDualContouringMesh(volume: vol)
                try! writeBinarySTL(mesh: mesh, to: URL(fileURLWithPath: outPath))
            }
        }
    }
    print("OK")
}

runTest()
"""
    harness_path = tmp_path / "main.swift"
    bin_path = tmp_path / "bridge_test_bin"
    stl_out = tmp_path / "bridge_cleaned.stl"
    harness_path.write_text(harness_swift, encoding="utf-8")

    comp = subprocess.run(
        ["swiftc", "-O", str(SWIFT_SRC_DIR / "DualContouring.swift"), str(harness_path), "-o", str(bin_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert comp.returncode == 0, f"swiftc bridge harness failed:\n{comp.stderr}"

    run = subprocess.run([str(bin_path), str(stl_out)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0 and "OK" in run.stdout, f"Bridge harness failed:\n{run.stdout}\n{run.stderr}"

    mesh = trimesh.load(str(stl_out), force="mesh", process=True)
    assert isinstance(mesh, trimesh.Trimesh)
    assert mesh.is_watertight and mesh.is_winding_consistent
    assert len(mesh.split()) == 1
    genus = (2 - int(mesh.euler_number)) // 2
    z_thick = float(mesh.bounds[1, 2] - mesh.bounds[0, 2])
    print(f"\n[Bridge-Sever Thin-Wall Check] genus={genus} z_thick_mm={z_thick:.3f} tris={len(mesh.faces)}")
    assert genus == 1, f"Expected exact genus=1 after severing 1-voxel surface bridge, got genus={genus}"
    assert abs(z_thick - 1.6) < 0.35, f"1.6 mm thin wall thickness distorted: {z_thick:.3f} mm"


def test_hypermesh_vision_hull_trimmed_voting_survives_bad_masks(tmp_path: Path) -> None:
    """Verify trimmed Vision-mask visual hull survives 2 bad/empty masks out of 30 while carving exterior background."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "trimmed_vh_scene"
    out_dir = tmp_path / "out_vision"
    in_dir.mkdir()

    box_min = np.array([-18.0, -14.0, 0.0], dtype=np.float64)
    box_max = np.array([18.0, 14.0, 22.0], dtype=np.float64)
    poses_path = _render_box_dataset(in_dir, box_min, box_max, width=320, height=240, n_views=30, include_depth=True)

    # Widen bounds_mm well beyond the object so exterior carving is unambiguously measurable
    manifest = json.loads(poses_path.read_text(encoding="utf-8"))
    manifest["bounds_mm"] = {"min": [-34.0, -30.0, 0.0], "max": [34.0, 30.0, 34.0]}

    # Create 2 completely empty (all-zero) bad masks
    bad_mask_rel = "masks/bad_empty_mask.png"
    Image.fromarray(np.zeros((240, 320), dtype=np.uint8), mode="L").save(in_dir / bad_mask_rel)

    # Vision-mask mode: 28 views have mask_path=None (ANE Vision masks -> anyVisionMask=true) + 2 bad empty masks
    vision_manifest = json.loads(json.dumps(manifest))
    for i, v in enumerate(vision_manifest["views"]):
        v["mask_path"] = bad_mask_rel if i in (3, 17) else None
    vision_poses = in_dir / "rig_poses_vision_trimmed.json"
    vision_poses.write_text(json.dumps(vision_manifest, indent=2), encoding="utf-8")

    live_osmb = out_dir / "vh_preview.osmb"
    proc = subprocess.run(
        [
            str(engine),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--poses-json", str(vision_poses),
            "--voxel-size-mm", "0.45",
            "--vision-mask", "true",
            "--live-mesh-out", str(live_osmb),
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"Trimmed Vision-mask HyperMesh failed:\n{proc.stdout}\n{proc.stderr}"
    events = _parse_json_lines(proc.stdout)
    done = [e for e in events if e.get("event") == "completed"][-1]

    mesh = trimesh.load(done["stl_path"], force="mesh", process=True)
    assert isinstance(mesh, trimesh.Trimesh)
    assert mesh.is_watertight and mesh.is_winding_consistent
    assert len(mesh.split()) == 1
    assert (2 - int(mesh.euler_number)) // 2 == 0

    target_ext = box_max - box_min
    got_ext = mesh.bounds[1] - mesh.bounds[0]
    ext_err = np.abs(got_ext - target_ext)
    surf_err = _point_to_box_surface_distance(np.asarray(mesh.vertices, dtype=np.float64), box_min, box_max)
    med_err = float(np.median(surf_err))
    assert np.all(ext_err < 1.25), f"2 bad masks clipped object extents: got={got_ext} target={target_ext}"
    assert med_err < 0.25, f"Median surface error too high under 2 bad masks: {med_err:.4f} mm"

    # Confirm the raw Visual Hull OSMB preview carved exterior background (tighter than widened 68x60 mm bounds)
    assert live_osmb.exists() and live_osmb.stat().st_size > 36
    magic, vc, tc, bmin_x, bmin_y, bmin_z, bmax_x, bmax_y, bmax_z = struct.unpack(
        "<4sII6f", live_osmb.read_bytes()[:36]
    )
    assert magic == b"OSMB" and vc > 0 and tc > 0
    vh_span_x = bmax_x - bmin_x
    vh_span_y = bmax_y - bmin_y
    print(
        f"\n[Trimmed Vision VH] 2/30 bad masks -> med_err={med_err:.4f} mm "
        f"ext={np.round(got_ext, 2).tolist()} vh_xy=({vh_span_x:.1f}, {vh_span_y:.1f}) mm"
    )
    assert vh_span_x < 56.0 and vh_span_y < 48.0, (
        f"Exterior background was NOT carved in Visual Hull: vh_xy=({vh_span_x:.1f}, {vh_span_y:.1f}) mm vs bounds 68x60"
    )

    # Contrast: strict exact-mask mode (all 30 views have mask_path, 2 empty -> anyVisionMask=false)
    # should carve everything to empty hull (preserving strict 1-vote exact-mask parity).
    strict_manifest = json.loads(json.dumps(manifest))
    for i, v in enumerate(strict_manifest["views"]):
        if i in (3, 17):
            v["mask_path"] = bad_mask_rel
    strict_poses = in_dir / "rig_poses_strict.json"
    strict_poses.write_text(json.dumps(strict_manifest, indent=2), encoding="utf-8")
    out_strict = tmp_path / "out_strict"
    proc_strict = subprocess.run(
        [
            str(engine),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_strict),
            "--poses-json", str(strict_poses),
            "--voxel-size-mm", "0.45",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    # Strict 1-vote mode carves all voxels when 2 precomputed masks are completely empty
    assert proc_strict.returncode == 1 or "empty" in proc_strict.stdout.lower()


def test_hypermesh_bridge_sever_genus1_to_0_and_thin_wall_shell_corner(tmp_path: Path) -> None:
    """Verify single-pass solidNbrs<=2 bridge-sever turns a 1-voxel bridge from genus 1 -> 0 and preserves a 1.6 mm thin-wall shell corner/rim with 0 wall perforation."""
    swiftc = subprocess.run(["which", "swiftc"], capture_output=True, text=True)
    if sys.platform != "darwin" or swiftc.returncode != 0:
        pytest.skip("requires macOS swiftc")

    harness_swift = r"""
import Foundation
import simd

func isSymlink(_ url: URL) -> Bool { false }

func makeGrid(_ bxCount: Int, _ byCount: Int, _ bzCount: Int) -> ([UInt32], [SIMD3<Int>], [Float], [Float]) {
    let totalBlocks = bxCount * byCount * bzCount
    var blockTable = [UInt32](repeating: SparseTSDFVolume.emptyExterior, count: totalBlocks)
    var activeBlocks: [SIMD3<Int>] = []
    for bz in 0..<bzCount {
        for by in 0..<byCount {
            for bx in 0..<bxCount {
                let flat = (bz * byCount + by) * bxCount + bx
                blockTable[flat] = UInt32(activeBlocks.count)
                activeBlocks.append(SIMD3<Int>(bx, by, bz))
            }
        }
    }
    let activeVoxels = activeBlocks.count * 512
    return (blockTable, activeBlocks, [Float](repeating: 1.0, count: activeVoxels), [Float](repeating: 1.0, count: activeVoxels))
}

func emitSTL(tsdf: [Float], blockTable: [UInt32], activeBlocks: [SIMD3<Int>], bx: Int, by: Int, bz: Int, voxel: Float, path: String) {
    let weights = [Float](repeating: 10.0, count: tsdf.count)
    let normals = [SIMD4<Float>](repeating: SIMD4<Float>(0, 0, 0, 0), count: 1)
    tsdf.withUnsafeBufferPointer { tBuf in
        weights.withUnsafeBufferPointer { wBuf in
            normals.withUnsafeBufferPointer { nBuf in
                let vol = SparseTSDFVolume(
                    originMm: SIMD3<Float>(0, 0, 0),
                    voxelSizeMm: voxel,
                    nx: bx * 8, ny: by * 8, nz: bz * 8,
                    bxCount: bx, byCount: by, bzCount: bz,
                    blockTable: blockTable,
                    activeBlocks: activeBlocks,
                    tsdfValues: tBuf,
                    tsdfWeights: wBuf,
                    tsdfNormals: nBuf,
                    hasPSNormals: false
                )
                let mesh = extractDualContouringMesh(volume: vol)
                try! writeBinarySTL(mesh: mesh, to: URL(fileURLWithPath: path))
            }
        }
    }
}

func runTests() {
    let voxel: Float = 0.40  // 1.6 mm thin wall = 4 voxels
    let bx = 6, by = 6, bz = 6

    // Case A: Solid block with a 1-voxel exterior bridge arch -> genus 1 before clean, genus 0 after clean
    do {
        let grid = makeGrid(bx, by, bz)
        let blockTable = grid.0, activeBlocks = grid.1
        var tsdf = grid.2, scratch = grid.3
        func idxOf(_ x: Int, _ y: Int, _ z: Int) -> Int {
            let bId = Int(blockTable[((z >> 3) * by + (y >> 3)) * bx + (x >> 3)])
            return (bId << 9) | ((z & 7) << 6) | ((y & 7) << 3) | (x & 7)
        }
        for z in 12...27 {
            for y in 12...35 {
                for x in 12...35 {
                    tsdf[idxOf(x, y, z)] = -0.8
                }
            }
        }
        // Add 1-voxel arch above top face (z=28..29, spanning x=16..26 at y=24) -> creates genus=1 handle
        tsdf[idxOf(16, 24, 28)] = -0.6
        tsdf[idxOf(26, 24, 28)] = -0.6
        for x in 16...26 {
            tsdf[idxOf(x, 24, 29)] = -0.6
        }
        emitSTL(tsdf: tsdf, blockTable: blockTable, activeBlocks: activeBlocks, bx: bx, by: by, bz: bz, voxel: voxel, path: CommandLine.arguments[1])

        tsdf.withUnsafeMutableBufferPointer { tPtr in
            scratch.withUnsafeMutableBufferPointer { sPtr in
                cleanSparseTSDFTopology(
                    tsdfValues: tPtr,
                    scratchValues: sPtr,
                    blockTable: blockTable,
                    activeBlocks: activeBlocks,
                    bxCount: bx, byCount: by, bzCount: bz
                )
            }
        }
        assert(tsdf[idxOf(21, 24, 29)] > 0.0, "1-voxel solid bridge arch was NOT severed!")
        emitSTL(tsdf: tsdf, blockTable: blockTable, activeBlocks: activeBlocks, bx: bx, by: by, bz: bz, voxel: voxel, path: CommandLine.arguments[2])
    }

    // Case B: Open-top hollow thin-walled box shell (1.6 mm = 4 voxels thick walls, sharp 90-deg corners & top rim)
    do {
        let grid = makeGrid(bx, by, bz)
        let blockTable = grid.0, activeBlocks = grid.1
        var tsdf = grid.2, scratch = grid.3
        func idxOf(_ x: Int, _ y: Int, _ z: Int) -> Int {
            let bId = Int(blockTable[((z >> 3) * by + (y >> 3)) * bx + (x >> 3)])
            return (bId << 9) | ((z & 7) << 6) | ((y & 7) << 3) | (x & 7)
        }
        // Outer box x in 8..39, y in 8..39, z in 8..31; hollow interior x in 12..35, y in 12..35, z in 12..31
        for z in 8...31 {
            for y in 8...39 {
                for x in 8...39 {
                    let inCavity = (x >= 12 && x <= 35 && y >= 12 && y <= 35 && z >= 12)
                    if !inCavity {
                        tsdf[idxOf(x, y, z)] = -0.8
                    }
                }
            }
        }

        tsdf.withUnsafeMutableBufferPointer { tPtr in
            scratch.withUnsafeMutableBufferPointer { sPtr in
                cleanSparseTSDFTopology(
                    tsdfValues: tPtr,
                    scratchValues: sPtr,
                    blockTable: blockTable,
                    activeBlocks: activeBlocks,
                    bxCount: bx, byCount: by, bzCount: bz
                )
            }
        }

        // Verify 0 wall perforation across EVERY single voxel of the 1.6 mm shell walls, 90-deg corners, and top rims!
        for z in 8...31 {
            for y in 8...39 {
                for x in 8...39 {
                    let inCavity = (x >= 12 && x <= 35 && y >= 12 && y <= 35 && z >= 12)
                    if !inCavity {
                        assert(tsdf[idxOf(x, y, z)] < 0.0, "1.6 mm thin-wall shell voxel eroded at (\(x),\(y),\(z))!")
                    }
                }
            }
        }
        emitSTL(tsdf: tsdf, blockTable: blockTable, activeBlocks: activeBlocks, bx: bx, by: by, bz: bz, voxel: voxel, path: CommandLine.arguments[3])
    }
    print("OK")
}

runTests()
"""
    harness_path = tmp_path / "main.swift"
    bin_path = tmp_path / "bridge_shell_bin"
    stl_before = tmp_path / "bridge_before.stl"
    stl_after = tmp_path / "bridge_after.stl"
    stl_shell = tmp_path / "thin_shell.stl"
    harness_path.write_text(harness_swift, encoding="utf-8")

    comp = subprocess.run(
        ["swiftc", "-O", str(SWIFT_SRC_DIR / "DualContouring.swift"), str(harness_path), "-o", str(bin_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert comp.returncode == 0, f"swiftc harness failed:\n{comp.stderr}"

    run = subprocess.run(
        [str(bin_path), str(stl_before), str(stl_after), str(stl_shell)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert run.returncode == 0 and "OK" in run.stdout, f"Bridge/shell harness failed:\n{run.stdout}\n{run.stderr}"

    m_before = trimesh.load(str(stl_before), force="mesh", process=True)
    m_after = trimesh.load(str(stl_after), force="mesh", process=True)
    m_shell = trimesh.load(str(stl_shell), force="mesh", process=True)
    assert isinstance(m_before, trimesh.Trimesh) and isinstance(m_after, trimesh.Trimesh) and isinstance(m_shell, trimesh.Trimesh)

    g_before = (2 - int(m_before.euler_number)) // 2
    g_after = (2 - int(m_after.euler_number)) // 2
    g_shell = (2 - int(m_shell.euler_number)) // 2
    print(f"\n[Bridge-Sever 1->0 & 1.6mm Shell] bridge genus: {g_before} -> {g_after}, shell genus={g_shell} watertight={m_shell.is_watertight}")
    assert g_before == 1, f"Expected pre-clean bridge mesh to have genus=1, got {g_before}"
    assert m_after.is_watertight and m_after.is_winding_consistent and len(m_after.split()) == 1
    assert g_after == 0, f"Expected post-clean bridge mesh to have genus=0, got {g_after}"
    assert m_shell.is_watertight and m_shell.is_winding_consistent and len(m_shell.split()) == 1
    assert g_shell == 0, f"1.6 mm thin-wall shell perforated (expected genus=0, got {g_shell})"


def test_hypermesh_w3_ps_group_id_truedepth_clamp_and_normal_sidecar(tmp_path: Path) -> None:
    """Verify Contract W3-C/W3-D: explicit ps_group_id, TrueDepth [120,900] mm clamp, and lstat-safe normal_bin_path."""
    engine = _require_hypermesh_engine()
    in_dir = tmp_path / "w3_scene"
    out_dir = tmp_path / "w3_out"
    in_dir.mkdir()

    box_min = np.array([-16.0, -12.0, 0.0], dtype=np.float64)
    box_max = np.array([16.0, 12.0, 20.0], dtype=np.float64)
    poses_path = _render_box_dataset(in_dir, box_min, box_max, width=256, height=192, n_views=18, include_depth=True)
    manifest = json.loads(poses_path.read_text(encoding="utf-8"))

    # 1. Mark depth views as depth_source="truedepth" and inject out-of-range [120, 900] mm outliers (60 mm & 1500 mm)
    #    on border pixels to prove the [120, 900] mm TrueDepth clamp drops them cleanly.
    normals_dir = in_dir / "normals"
    normals_dir.mkdir(exist_ok=True)
    for idx, v in enumerate(manifest["views"]):
        v["depth_source"] = "truedepth"
        d_path = in_dir / v["depth_bin_path"]
        arr = np.frombuffer(d_path.read_bytes(), dtype=np.float32).reshape((v["depth_height"], v["depth_width"])).copy()
        arr[0:6, 0:6] = 60.0      # below 120 mm -> clamped to 0
        arr[-6:, -6:] = 1500.0    # above 900 mm -> clamped to 0
        d_path.write_bytes(arr.tobytes())

        # Attach explicit HxWx3 float32 normal sidecar to view 0
        if idx == 0:
            n_map = np.zeros((v["height"], v["width"], 3), dtype=np.float32)
            n_map[..., 2] = 1.0  # +Z unit normal
            n_rel = "normals/v0_normals.bin"
            (in_dir / n_rel).write_bytes(n_map.tobytes())
            v["normal_bin_path"] = n_rel

    # 2. Add an explicit 4-LED ps_group_id burst duplicating view 1 with 4 distinct one-hot LED masks & directions
    base_v = json.loads(json.dumps(manifest["views"][1]))
    led_dirs = [
        [0.45, 0.0, -0.893],
        [-0.45, 0.0, -0.893],
        [0.0, 0.45, -0.893],
        [0.0, -0.45, -0.893],
    ]
    for k, ld in enumerate(led_dirs):
        ps_v = json.loads(json.dumps(base_v))
        ps_v["id"] = 100 + k
        ps_v["ps_group_id"] = "ring0_pose01"
        ps_v["led_mask"] = 1 << k
        ps_v["led_dir_cam"] = ld
        ps_v["normal_bin_path"] = None
        manifest["views"].append(ps_v)

    poses_w3 = in_dir / "rig_poses_w3.json"
    poses_w3.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    proc = subprocess.run(
        [
            str(engine),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--poses-json", str(poses_w3),
            "--voxel-size-mm", "0.45",
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"W3 HyperMesh run failed:\n{proc.stdout}\n{proc.stderr}"
    events = _parse_json_lines(proc.stdout)
    done = [e for e in events if e.get("event") == "completed"][-1]
    mesh = trimesh.load(done["stl_path"], force="mesh", process=True)
    assert isinstance(mesh, trimesh.Trimesh)
    assert mesh.is_watertight and mesh.is_winding_consistent
    assert len(mesh.split()) == 1
    assert (2 - int(mesh.euler_number)) // 2 == 0
    surf_err = _point_to_box_surface_distance(np.asarray(mesh.vertices, dtype=np.float64), box_min, box_max)
    assert float(np.median(surf_err)) < 0.25

    # 3. Security: wrong byte-size normal_bin_path and symlinked normal_bin_path MUST fail closed with exit 1
    bad_size_rel = "normals/truncated.bin"
    (in_dir / bad_size_rel).write_bytes(b"\x00" * 128)
    m_bad_size = json.loads(json.dumps(manifest))
    m_bad_size["views"][0]["normal_bin_path"] = bad_size_rel
    p_bad_size = in_dir / "rig_poses_bad_norm_size.json"
    p_bad_size.write_text(json.dumps(m_bad_size), encoding="utf-8")
    r_bad = subprocess.run(
        [str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(tmp_path / "out_bad"), "--poses-json", str(p_bad_size)],
        capture_output=True, text=True, timeout=30,
    )
    assert r_bad.returncode == 1 and "mismatch" in r_bad.stdout.lower()

    outside = tmp_path / "outside_norm.bin"
    outside.write_bytes(b"\x00" * (256 * 192 * 3 * 4))
    sym_rel = "normals/sym_norm.bin"
    (in_dir / sym_rel).symlink_to(outside)
    m_sym = json.loads(json.dumps(manifest))
    m_sym["views"][0]["normal_bin_path"] = sym_rel
    p_sym = in_dir / "rig_poses_sym_norm.json"
    p_sym.write_text(json.dumps(m_sym), encoding="utf-8")
    r_sym = subprocess.run(
        [str(engine), "--engine", "hypermesh", "--input-dir", str(in_dir), "--output-dir", str(tmp_path / "out_sym"), "--poses-json", str(p_sym)],
        capture_output=True, text=True, timeout=30,
    )
    assert r_sym.returncode == 1 and "symlink" in r_sym.stdout.lower()


def test_hypermesh_w3_hermite_qef_refinement_preserves_genus_and_clamps_displacement(tmp_path: Path) -> None:
    """Verify Contract W3-D Hermite normal-guided QEF refinement preserves genus=1, clamps disp <= 0.45*voxel, and improves normal alignment."""
    swiftc = subprocess.run(["which", "swiftc"], capture_output=True, text=True)
    if sys.platform != "darwin" or swiftc.returncode != 0:
        pytest.skip("requires macOS swiftc")

    harness_swift = r"""
import Foundation
import simd

func isSymlink(_ url: URL) -> Bool { false }

func runQEFTest() {
    let voxel: Float = 0.40
    let bx = 6, by = 6, bz = 6
    let nx = bx * 8, ny = by * 8, nz = bz * 8
    let totalBlocks = bx * by * bz

    var blockTable = [UInt32](repeating: SparseTSDFVolume.emptyExterior, count: totalBlocks)
    var activeBlocks: [SIMD3<Int>] = []
    for k in 0..<bz {
        for j in 0..<by {
            for i in 0..<bx {
                blockTable[(k * by + j) * bx + i] = UInt32(activeBlocks.count)
                activeBlocks.append(SIMD3<Int>(i, j, k))
            }
        }
    }
    let activeVoxels = activeBlocks.count * 512
    var tsdf = [Float](repeating: 1.0, count: activeVoxels)
    let weights = [Float](repeating: 10.0, count: activeVoxels)
    var normals = [SIMD4<Float>](repeating: SIMD4<Float>(0, 0, 0, 0), count: activeVoxels)

    func idxOf(_ x: Int, _ y: Int, _ z: Int) -> Int {
        let bId = Int(blockTable[((z >> 3) * by + (y >> 3)) * bx + (x >> 3)])
        return (bId << 9) | ((z & 7) << 6) | ((y & 7) << 3) | (x & 7)
    }

    // Holed plate (genus = 1) with slight staircase ripple on top/bottom TSDF values and crisp planar target normals
    let cx: Float = 23.5, cy: Float = 23.5, holeR: Float = 6.0
    for z in 0..<nz {
        for y in 0..<ny {
            for x in 0..<nx {
                let r = hypot(Float(x) - cx, Float(y) - cy)
                let dxBox = max(8.0 - Float(x), Float(x) - 39.0)
                let dyBox = max(8.0 - Float(y), Float(y) - 39.0)
                // Add tiny alternating +/-0.18 voxel quantization ripple on the top z=23.5 face
                let ripple: Float = ((x + y) % 2 == 0) ? 0.18 : -0.18
                let dzBox = max(14.5 - Float(z), Float(z) - (23.5 + ripple))
                let dHole = holeR - r
                let sdfVox = max(max(dxBox, dyBox), max(dzBox, dHole))
                let idx = idxOf(x, y, z)
                tsdf[idx] = max(-1.0, min(1.0, sdfVox / 2.5))

                // Analytic flat top normal (0, 0, 1) with strong weight w = 2.0 (> 0.25) near top face
                if z >= 21 && z <= 26 && x >= 9 && x <= 38 && y >= 9 && y <= 38 && r >= holeR + 1.0 {
                    normals[idx] = SIMD4<Float>(0.0, 0.0, 1.0, 2.0)
                }
            }
        }
    }

    var meshBase: IndexedMesh!
    var meshQEF: IndexedMesh!
    tsdf.withUnsafeBufferPointer { tBuf in
        weights.withUnsafeBufferPointer { wBuf in
            normals.withUnsafeBufferPointer { nBuf in
                let volNoPS = SparseTSDFVolume(
                    originMm: SIMD3<Float>(0, 0, 0), voxelSizeMm: voxel,
                    nx: nx, ny: ny, nz: nz, bxCount: bx, byCount: by, bzCount: bz,
                    blockTable: blockTable, activeBlocks: activeBlocks,
                    tsdfValues: tBuf, tsdfWeights: wBuf, tsdfNormals: nBuf,
                    hasPSNormals: false
                )
                let volPS = SparseTSDFVolume(
                    originMm: SIMD3<Float>(0, 0, 0), voxelSizeMm: voxel,
                    nx: nx, ny: ny, nz: nz, bxCount: bx, byCount: by, bzCount: bz,
                    blockTable: blockTable, activeBlocks: activeBlocks,
                    tsdfValues: tBuf, tsdfWeights: wBuf, tsdfNormals: nBuf,
                    hasPSNormals: true
                )
                meshBase = extractDualContouringMesh(volume: volNoPS, qefLambda: 0.08)
                meshQEF = extractDualContouringMesh(volume: volPS, qefLambda: 0.08)
            }
        }
    }

    assert(meshBase.vertices.count == meshQEF.vertices.count, "Connectivity must remain identical!")
    assert(meshBase.triangles.count == meshQEF.triangles.count, "Triangle count must remain identical!")
    var maxDisp: Float = 0.0
    for i in 0..<meshBase.vertices.count {
        let d = simd_length(meshQEF.vertices[i] - meshBase.vertices[i])
        if d > maxDisp { maxDisp = d }
    }
    let limit = voxel * 0.45 + 1e-4
    assert(maxDisp > 1e-4, "Expected non-zero Hermite QEF refinement displacement!")
    assert(maxDisp <= limit, "Displacement \(maxDisp) exceeded 0.45*voxel limit \(limit)!")
    print(String(format: "MAX_DISP=%.6f", maxDisp))

    try! writeBinarySTL(mesh: meshBase, to: URL(fileURLWithPath: CommandLine.arguments[1]))
    try! writeBinarySTL(mesh: meshQEF, to: URL(fileURLWithPath: CommandLine.arguments[2]))
}

runQEFTest()
"""
    harness_path = tmp_path / "main.swift"
    bin_path = tmp_path / "qef_bin"
    stl_base = tmp_path / "base.stl"
    stl_qef = tmp_path / "qef.stl"
    harness_path.write_text(harness_swift, encoding="utf-8")

    comp = subprocess.run(
        ["swiftc", "-O", str(SWIFT_SRC_DIR / "DualContouring.swift"), str(harness_path), "-o", str(bin_path)],
        capture_output=True, text=True, timeout=60,
    )
    assert comp.returncode == 0, f"swiftc QEF harness failed:\n{comp.stderr}"
    run = subprocess.run([str(bin_path), str(stl_base), str(stl_qef)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0 and "MAX_DISP=" in run.stdout, f"QEF harness failed:\n{run.stdout}\n{run.stderr}"

    m_base = trimesh.load(str(stl_base), force="mesh", process=True)
    m_qef = trimesh.load(str(stl_qef), force="mesh", process=True)
    assert isinstance(m_base, trimesh.Trimesh) and isinstance(m_qef, trimesh.Trimesh)
    assert m_qef.is_watertight and m_qef.is_winding_consistent
    assert len(m_qef.split()) == 1
    assert (2 - int(m_qef.euler_number)) // 2 == 1

    # Measure mean top-face normal deviation from +Z (should drop noticeably after Hermite QEF refinement!)
    def top_face_normal_err(m: trimesh.Trimesh) -> float:
        ctrs = m.triangles_center
        # Top interior face region: z > 9.0 mm (22.5 * 0.4), away from outer boundary & hole
        r = np.hypot(ctrs[:, 0] - 23.5 * 0.4, ctrs[:, 1] - 23.5 * 0.4)
        mask = (ctrs[:, 2] > 8.8) & (ctrs[:, 0] > 4.2) & (ctrs[:, 0] < 14.8) & (ctrs[:, 1] > 4.2) & (ctrs[:, 1] < 14.8) & (r > 3.2)
        fn = m.face_normals[mask]
        assert len(fn) > 20
        return float(np.mean(1.0 - np.clip(fn[:, 2], -1.0, 1.0)))

    err_base = top_face_normal_err(m_base)
    err_qef = top_face_normal_err(m_qef)
    print(f"\n[Hermite QEF] {run.stdout.strip()} top_normal_err: {err_base:.5f} -> {err_qef:.5f} genus=1")
    assert err_qef < err_base * 0.85, f"Hermite QEF did not meaningfully improve top normal alignment: {err_base:.5f} -> {err_qef:.5f}"
