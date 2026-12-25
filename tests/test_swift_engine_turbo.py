# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for HyperMesh Wave 1B Swift Turbo RealityKit engine (`orbitscan-engine`)."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ENGINE_BIN = ROOT / "swift-engine" / ".build" / "release" / "orbitscan-engine"
SWIFT_SRC_DIR = ROOT / "swift-engine" / "Sources" / "OrbitScanEngine"


def _require_engine() -> Path:
    if sys.platform != "darwin" or not ENGINE_BIN.exists():
        pytest.skip("requires built macOS orbitscan-engine release binary")
    for src in SWIFT_SRC_DIR.glob("*.swift"):
        assert src.stat().st_mtime <= ENGINE_BIN.stat().st_mtime, (
            f"Stale swift-engine binary relative to {src.name} — rebuild with: (cd swift-engine && swift build -c release)"
        )
    chk = subprocess.run([str(ENGINE_BIN), "--check"], capture_output=True, text=True, timeout=60)
    if chk.returncode != 0:
        pytest.skip("RealityKit PhotogrammetrySession is not supported on this host")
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


def _write_textured_frame(path: Path, seed: int, size: tuple[int, int] = (640, 480), orientation: int = 1) -> None:
    rng = np.random.default_rng(seed)
    w, h = size
    arr = np.full((h, w, 3), 24, dtype=np.uint8)
    # Centered foreground box with deterministic high-contrast texture
    x0, x1 = w // 4, 3 * w // 4
    y0, y1 = h // 4, 3 * h // 4
    arr[y0:y1, x0:x1] = rng.integers(80, 240, size=(y1 - y0, x1 - x0, 3), dtype=np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    exif = img.getexif()
    exif[0x0112] = orientation
    img.save(path, format="JPEG", quality=92, exif=exif)


def _write_depth_sidecar(photo: Path, width: int = 256, height: int = 192, orientation: int = 1) -> None:
    depth = np.full((height, width), 0.55, dtype=np.float32)
    photo.with_name(f"{photo.stem}_depth.bin").write_bytes(depth.tobytes())
    meta = {
        "width": width,
        "height": height,
        "orientation": orientation,
        "gravity": [0.0, -0.98, -0.2],
    }
    photo.with_name(f"{photo.stem}_depth.json").write_text(json.dumps(meta))


def _render_textured_cube_orbit(out_dir: Path, n_views: int = 32, img_size: tuple[int, int] = (800, 600)) -> None:
    """Render a multi-view pinhole orbit around a richly textured 3D cube + platter for RealityKit SfM."""
    rng = np.random.default_rng(7)
    tex_n = 256
    face_textures: List[np.ndarray] = []
    for f_idx in range(6):
        im = Image.new("RGB", (tex_n, tex_n), (180 - f_idx * 12, 140 + f_idx * 10, 120 + f_idx * 15))
        draw = ImageDraw.Draw(im)
        for _ in range(90):
            x0 = int(rng.integers(0, tex_n - 24))
            y0 = int(rng.integers(0, tex_n - 24))
            sz = int(rng.integers(8, 36))
            col = tuple(int(c) for c in rng.integers(15, 245, size=3))
            if rng.random() > 0.5:
                draw.rectangle([x0, y0, x0 + sz, y0 + sz], fill=col, outline=(20, 20, 20))
            else:
                draw.ellipse([x0, y0, x0 + sz, y0 + sz], fill=col, outline=(240, 240, 240))
        face_textures.append(np.asarray(im.filter(ImageFilter.GaussianBlur(0.6)), dtype=np.uint8))

    gim = Image.new("RGB", (512, 512), (210, 205, 195))
    gd = ImageDraw.Draw(gim)
    for _ in range(300):
        x0 = int(rng.integers(0, 480))
        y0 = int(rng.integers(0, 480))
        sz = int(rng.integers(6, 28))
        col = tuple(int(c) for c in rng.integers(30, 220, size=3))
        gd.rectangle([x0, y0, x0 + sz, y0 + sz], fill=col)
    gtex = np.asarray(gim.filter(ImageFilter.GaussianBlur(0.5)), dtype=np.uint8)

    w, h = img_size
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    focal = (50.0 / 36.0) * float(w)
    ray_cam = np.stack([(xs - w * 0.5) / focal, -(ys - h * 0.5) / focal, -np.ones_like(xs)], axis=-1)
    ray_cam /= np.linalg.norm(ray_cam, axis=-1, keepdims=True)

    per_ring = n_views // 2
    for i in range(n_views):
        ring = 0 if i < per_ring else 1
        az = 2.0 * math.pi * (i % per_ring) / float(per_ring) + 0.1 * ring
        el = math.radians(22.0 if ring == 0 else 44.0)
        dist = 2.8
        cam_pos = np.array(
            [
                dist * math.cos(el) * math.cos(az),
                dist * math.sin(el),
                dist * math.cos(el) * math.sin(az),
            ],
            dtype=np.float32,
        )
        forward = -cam_pos / np.linalg.norm(cam_pos)
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float32)
        right = np.cross(forward, world_up)
        right /= np.linalg.norm(right)
        up = np.cross(right, forward)

        rot = np.stack([right, up, -forward], axis=1)
        ray_dir = ray_cam @ rot.T

        img = np.full((h, w, 3), 230, dtype=np.uint8)
        down_mask = ray_dir[..., 1] < -1e-4
        safe_dy = np.where(down_mask, ray_dir[..., 1], -1.0)
        t_plane = np.where(down_mask, (-0.5 - cam_pos[1]) / safe_dy, 1e9)
        p_hit = (t_plane > 0.0) & (t_plane < 20.0)
        px = cam_pos[0] + ray_dir[..., 0] * t_plane
        pz = cam_pos[2] + ray_dir[..., 2] * t_plane
        p_hit &= (np.abs(px) < 1.8) & (np.abs(pz) < 1.8)
        g_u = np.clip(((px[p_hit] + 1.8) / 3.6 * 511.0).astype(np.int32), 0, 511)
        g_v = np.clip(((pz[p_hit] + 1.8) / 3.6 * 511.0).astype(np.int32), 0, 511)
        img[p_hit] = gtex[g_v, g_u]

        inv_d = np.where(np.abs(ray_dir) > 1e-6, 1.0 / np.where(np.abs(ray_dir) > 1e-6, ray_dir, 1.0), 1e9)
        t0 = (-0.5 - cam_pos) * inv_d
        t1 = (0.5 - cam_pos) * inv_d
        t_enter = np.max(np.minimum(t0, t1), axis=-1)
        t_exit = np.min(np.maximum(t0, t1), axis=-1)
        hit = (t_exit >= np.maximum(t_enter, 0.0)) & (t_enter > 0.0) & (t_enter < t_plane)

        hit_pts = cam_pos + ray_dir[hit] * t_enter[hit, None]
        axis = np.argmax(np.abs(hit_pts), axis=-1)
        sign = np.where(hit_pts[np.arange(len(hit_pts)), axis] > 0, 1, 0)
        face_id = axis * 2 + sign

        u = np.zeros(len(hit_pts), dtype=np.float32)
        v = np.zeros(len(hit_pts), dtype=np.float32)
        m0 = axis == 0
        u[m0], v[m0] = hit_pts[m0, 2] + 0.5, hit_pts[m0, 1] + 0.5
        m1 = axis == 1
        u[m1], v[m1] = hit_pts[m1, 0] + 0.5, hit_pts[m1, 2] + 0.5
        m2 = axis == 2
        u[m2], v[m2] = hit_pts[m2, 0] + 0.5, hit_pts[m2, 1] + 0.5

        ui = np.clip((u * (tex_n - 1)).astype(np.int32), 0, tex_n - 1)
        vi = np.clip((v * (tex_n - 1)).astype(np.int32), 0, tex_n - 1)
        colors = np.empty((len(hit_pts), 3), dtype=np.uint8)
        for fid in range(6):
            fm = face_id == fid
            if np.any(fm):
                colors[fm] = face_textures[fid][vi[fm], ui[fm]]
        img[hit] = colors

        pil = Image.fromarray(img, mode="RGB")
        exif = pil.getexif()
        exif[0x0112] = 1
        exif[0xA405] = 50
        pil.save(out_dir / f"cube_{i:03d}.jpg", format="JPEG", quality=94, exif=exif)


def test_swift_sources_have_spdx_and_ram_scaling() -> None:
    """Verify SPDX headers, dynamic 16 GB/24 GB worker scaling, autoreleasepool, and CustomDetailSpecification."""
    swift_files = sorted(SWIFT_SRC_DIR.glob("*.swift"))
    assert len(swift_files) >= 2
    combined = ""
    for sf in swift_files:
        text = sf.read_text(encoding="utf-8")
        assert text.splitlines()[0].strip() == "// SPDX-License-Identifier: AGPL-3.0-or-later"
        combined += "\n" + text

    assert "ProcessInfo.processInfo.physicalMemory" in combined
    assert "ProcessInfo.processInfo.thermalState" in combined
    assert "return physicalMemoryBytes >= threshold24GiB ? 4 : 3" in combined
    assert "autoreleasepool" in combined
    assert "CustomDetailSpecification" in combined
    assert "outputTextureMaps = []" in combined
    assert "vImageRotate90_PlanarF" in combined
    assert "vImageTableLookUp_Planar8" in combined
    assert "getrusage" in combined


def test_check_abi_v2_json() -> None:
    engine = _require_engine()
    proc = subprocess.run([str(engine), "--check"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0
    events = _parse_json_lines(proc.stdout)
    assert len(events) == 1
    ev = events[0]
    assert ev["event"] == "check"
    assert ev["ok"] is True
    assert ev["supported"] is True
    assert ev["vision_masking_supported"] is True
    assert ev["custom_detail_supported"] is True
    assert ev["metal_supported"] is True
    assert isinstance(ev["metal_device"], str) and len(ev["metal_device"]) > 0
    assert ev["abi"] == 2
    assert ev["recommended_workers"] in (1, 3, 4)
    assert ev["thermal_state"] in ("nominal", "fair", "serious", "critical")


def test_usage_error_mentions_new_flags() -> None:
    engine = _require_engine()
    proc = subprocess.run([str(engine)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 2
    events = _parse_json_lines(proc.stdout)
    assert events and events[0]["event"] == "error"
    msg = events[0]["message"]
    for flag in ("--cad-fast", "--no-textures", "--max-polys", "--checkpoint-dir", "--export-poses", "--precomputed-masks-dir"):
        assert flag in msg


def test_precomputed_masks_and_turbo_flags(tmp_path: Path) -> None:
    """Verify --precomputed-masks-dir loads both <stem>_mask.png and <stem>.png and skips Vision."""
    engine = _require_engine()
    in_dir = tmp_path / "frames"
    masks_dir = tmp_path / "masks"
    ckpt_dir = tmp_path / "ckpt"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    masks_dir.mkdir()

    for i in range(8):
        photo = in_dir / f"shot_{i:03d}.jpg"
        _write_textured_frame(photo, seed=100 + i, size=(640, 480))
        mask_arr = np.zeros((240, 320), dtype=np.uint8)
        mask_arr[60:180, 80:240] = 255
        mask_name = f"shot_{i:03d}_mask.png" if i % 2 == 0 else f"shot_{i:03d}.png"
        Image.fromarray(mask_arr, mode="L").save(masks_dir / mask_name)

    proc = subprocess.run(
        [
            str(engine),
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--cad-fast",
            "--max-polys", "120000",
            "--ordering", "sequential",
            "--checkpoint-dir", str(ckpt_dir),
            "--precomputed-masks-dir", str(masks_dir),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    events = _parse_json_lines(proc.stdout)
    started = [e for e in events if e.get("event") == "started"]
    assert started, f"Missing started event: {proc.stdout}"
    assert started[0]["mode"] == "precomputed_masked_sequence"
    assert started[0]["cad_fast"] is True
    assert started[0]["max_polys"] == 120000
    assert started[0]["precomputed_masks"] is True
    assert started[0]["workers"] in (1, 3, 4)
    assert started[0]["max_in_flight"] >= started[0]["workers"]
    assert ckpt_dir.exists()

    notices = [e.get("message", "") for e in events if e.get("event") == "notice"]
    assert any("precomputed: 8, vision: 0" in m for m in notices), f"Unexpected notices: {notices}"
    assert not any(e.get("event") == "invalid_sample" for e in events)

    terminal = [e for e in events if e.get("event") in ("completed", "failed")]
    assert terminal, f"Missing terminal event: {proc.stdout}"
    timings = terminal[-1].get("stage_timings_ms", {})
    for key in ("decode", "mask", "session", "total"):
        assert key in timings and isinstance(timings[key], (int, float))
    assert terminal[-1].get("peak_rss_mb", 0) > 0
    assert terminal[-1].get("thermal_state") in ("nominal", "fair", "serious", "critical")


def test_concurrent_vision_mask_and_sidecar_depth(tmp_path: Path) -> None:
    """Verify bounded concurrent TaskGroup + 512px Vision mask + vImage EXIF depth rotation."""
    engine = _require_engine()
    in_dir = tmp_path / "frames"
    out_dir = tmp_path / "out"
    in_dir.mkdir()

    # Mix upright (1), 180 (3), 90 CW (6), and 90 CCW (8) orientations
    orientations = [1, 3, 6, 8, 6, 8, 1, 3]
    for i, orient in enumerate(orientations):
        photo = in_dir / f"shot_{i:03d}.jpg"
        # Sideways orientations swap W/H when decoded upright, so keep matching landscape sensor layout
        _write_textured_frame(photo, seed=200 + i, size=(640, 480), orientation=orient)
        _write_depth_sidecar(photo, width=256, height=192, orientation=orient)

    proc = subprocess.run(
        [
            str(engine),
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--detail", "preview",
            "--vision-mask", "true",
            "--use-depth-sidecars",
            "--max-image-dim", "512",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    events = _parse_json_lines(proc.stdout)
    started = [e for e in events if e.get("event") == "started"]
    assert started and started[0]["mode"] == "vision_masked_depth_sequence"
    assert started[0]["depth_sidecar_count"] == len(orientations)
    assert not any(e.get("event") == "invalid_sample" for e in events)
    assert not any("did not match the photo" in e.get("message", "") for e in events if e.get("event") == "notice")


def test_cad_fast_no_textures_and_export_poses_end_to_end(tmp_path: Path) -> None:
    """End-to-end RealityKit reconstruction using --no-textures, --max-polys, and --export-poses."""
    engine = _require_engine()
    in_dir = tmp_path / "cube_orbit"
    out_dir = tmp_path / "out"
    poses_json = tmp_path / "poses" / "camera_poses.json"
    in_dir.mkdir()

    _render_textured_cube_orbit(in_dir, n_views=32, img_size=(800, 600))

    proc = subprocess.run(
        [
            str(engine),
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--no-textures",
            "--max-polys", "50000",
            "--ordering", "sequential",
            "--sensitivity", "high",
            "--export-poses", str(poses_json),
        ],
        capture_output=True,
        text=True,
        timeout=240,
    )
    events = _parse_json_lines(proc.stdout)
    completed = [e for e in events if e.get("event") == "completed"]
    assert proc.returncode == 0, f"Engine failed:\n{proc.stdout}\n{proc.stderr}"
    assert completed, f"Expected completed event: {proc.stdout}"
    done = completed[-1]
    assert done["cad_fast"] is True
    assert done["peak_rss_mb"] > 0
    assert done["thermal_state"] in ("nominal", "fair", "serious", "critical")
    timings = done["stage_timings_ms"]
    for key in ("decode", "mask", "session", "total"):
        assert key in timings and timings[key] >= 0.0

    # Verify geometry OBJ was written WITHOUT baked PBR texture images
    obj_dir = Path(done["obj_dir"])
    assert obj_dir.exists()
    obj_files = list(obj_dir.glob("*.obj"))
    assert obj_files, f"No OBJ emitted in {obj_dir}"
    tex_files = list(obj_dir.glob("*.png")) + list(obj_dir.glob("*.jpg")) + list(obj_dir.glob("*.jpeg"))
    assert len(tex_files) == 0, f"Expected no textures in --no-textures mode, found: {tex_files}"

    # Verify exported camera poses JSON matches required schema
    assert poses_json.exists(), "Expected --export-poses JSON file to be created"
    poses_data = json.loads(poses_json.read_text(encoding="utf-8"))
    assert "poses" in poses_data and isinstance(poses_data["poses"], list)
    assert len(poses_data["poses"]) >= 12
    first = poses_data["poses"][0]
    assert isinstance(first["id"], int)
    assert isinstance(first["filename"], str) and first["filename"].endswith(".jpg")
    assert isinstance(first["position"], list) and len(first["position"]) == 3
    assert isinstance(first["rotation_quat_xyzw"], list) and len(first["rotation_quat_xyzw"]) == 4
    q_norm = math.sqrt(sum(c * c for c in first["rotation_quat_xyzw"]))
    assert abs(q_norm - 1.0) < 1e-3


def test_symlinked_cli_paths_rejected_and_mask_symlinks_skipped(tmp_path: Path) -> None:
    """Verify symlinked --checkpoint-dir, --precomputed-masks-dir, and --export-poses fail closed with exit 1."""
    engine = _require_engine()
    in_dir = tmp_path / "frames"
    out_dir = tmp_path / "out"
    real_dir = tmp_path / "real_target"
    in_dir.mkdir()
    real_dir.mkdir()
    _write_textured_frame(in_dir / "shot_000.jpg", seed=1, size=(320, 240))

    # 1. Symlinked --checkpoint-dir
    ckpt_link = tmp_path / "ckpt_link"
    ckpt_link.symlink_to(real_dir)
    proc_ckpt = subprocess.run(
        [str(engine), "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--checkpoint-dir", str(ckpt_link)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_ckpt.returncode == 1
    ev_ckpt = _parse_json_lines(proc_ckpt.stdout)
    assert ev_ckpt and ev_ckpt[0]["event"] == "error" and "symlink" in ev_ckpt[0]["message"].lower()

    # 2. Symlinked --precomputed-masks-dir
    masks_link = tmp_path / "masks_link"
    masks_link.symlink_to(real_dir)
    proc_masks = subprocess.run(
        [str(engine), "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--precomputed-masks-dir", str(masks_link)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_masks.returncode == 1
    ev_masks = _parse_json_lines(proc_masks.stdout)
    assert ev_masks and ev_masks[0]["event"] == "error" and "symlink" in ev_masks[0]["message"].lower()

    # 3. Symlinked --export-poses target file (including dangling symlink) and symlinked parent dir
    poses_target_link = tmp_path / "poses_link.json"
    poses_target_link.symlink_to(real_dir / "escape.json")
    proc_poses = subprocess.run(
        [str(engine), "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--export-poses", str(poses_target_link)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_poses.returncode == 1
    ev_poses = _parse_json_lines(proc_poses.stdout)
    assert ev_poses and ev_poses[0]["event"] == "error" and "symlink" in ev_poses[0]["message"].lower()

    poses_parent_link = tmp_path / "poses_parent_link"
    poses_parent_link.symlink_to(real_dir)
    proc_poses_parent = subprocess.run(
        [
            str(engine),
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--export-poses", str(poses_parent_link / "camera_poses.json"),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_poses_parent.returncode == 1
    ev_parent = _parse_json_lines(proc_poses_parent.stdout)
    assert ev_parent and ev_parent[0]["event"] == "error" and "symlink" in ev_parent[0]["message"].lower()

    # 4. Symlinked --input-dir and --output-dir
    in_link = tmp_path / "in_link"
    in_link.symlink_to(in_dir)
    proc_in = subprocess.run(
        [str(engine), "--input-dir", str(in_link), "--output-dir", str(out_dir)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_in.returncode == 1

    out_link = tmp_path / "out_link"
    out_link.symlink_to(real_dir)
    proc_out = subprocess.run(
        [str(engine), "--input-dir", str(in_dir), "--output-dir", str(out_link)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_out.returncode == 1

    # 5. Symlinked mask PNG inside a real --precomputed-masks-dir is skipped cleanly
    real_masks = tmp_path / "real_masks"
    real_masks.mkdir()
    outside_mask = real_dir / "outside_mask.png"
    mask_arr = np.zeros((240, 320), dtype=np.uint8)
    mask_arr[40:200, 60:260] = 255
    Image.fromarray(mask_arr, mode="L").save(outside_mask)
    (real_masks / "shot_000_mask.png").symlink_to(outside_mask)

    proc_skip = subprocess.run(
        [
            str(engine),
            "--input-dir", str(in_dir),
            "--output-dir", str(tmp_path / "out_skip"),
            "--detail", "preview",
            "--precomputed-masks-dir", str(real_masks),
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    skip_events = _parse_json_lines(proc_skip.stdout)
    skip_notices = [e.get("message", "") for e in skip_events if e.get("event") == "notice"]
    assert any("precomputed: 0, vision: 0" in m for m in skip_notices), f"Expected symlinked mask skipped: {skip_notices}"
