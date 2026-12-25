# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless Blender synthetic AutoRig multi-ring trajectory renderer.

Renders calibrated RGB frames + exact camera intrinsics/extrinsics (`rig_poses.json`) +
optional synthetic float32 LiDAR depth sidecars (`<stem>_depth.bin` + `<stem>_depth.json`)
for any ground-truth STL fixture under matte or glossy clear-coat PBR shaders.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np


class BlenderUnavailableError(RuntimeError):
    """Raised when headless Blender is required but not installed on the host."""


def find_blender_bin() -> Optional[str]:
    """Locate Blender binary via env override, PATH, or standard macOS Homebrew path."""
    env_bin = os.environ.get("ORBITSCAN_BLENDER_BIN", "").strip()
    if env_bin and Path(env_bin).is_file() and os.access(env_bin, os.X_OK):
        return env_bin
    on_path = shutil.which("blender")
    if on_path:
        return on_path
    brew_bin = Path("/opt/homebrew/bin/blender")
    if brew_bin.is_file() and os.access(str(brew_bin), os.X_OK):
        return str(brew_bin)
    return None


def _look_at_world_to_cam_cv(eye_mm: np.ndarray, target_mm: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Compute OpenCV-convention world-to-camera (R, t_mm): +Z forward, +X right, +Y down."""
    fwd = target_mm - eye_mm
    fwd = fwd / max(float(np.linalg.norm(fwd)), 1e-12)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if abs(float(np.dot(fwd, world_up))) > 0.995:
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    right = np.cross(fwd, world_up)
    right = right / max(float(np.linalg.norm(right)), 1e-12)
    down = np.cross(fwd, right)
    down = down / max(float(np.linalg.norm(down)), 1e-12)
    r_cw = np.vstack([right, down, fwd])
    t_cw = -(r_cw @ eye_mm)
    return r_cw, t_cw


def generate_rig_trajectory(
    *,
    rings: int = 4,
    views_per_ring: int = 24,
    elevations_deg: Optional[Sequence[float]] = None,
    radius_mm: float = 240.0,
    target_z_mm: float = 14.0,
    image_width: int = 1280,
    image_height: int = 960,
    focal_length_mm: float = 26.0,
    sensor_width_mm: float = 36.0,
    pose_noise_deg: float = 0.0,
    seed: int = 42,
) -> Dict[str, Any]:
    """Deterministically generate calibrated multi-ring rig camera poses and intrinsics `K`.

    Returns a JSON-serializable `rig_poses.json` dict containing:
      - `intrinsics`: pinhole `K` (3x3), `width`, `height`, `fx`, `fy`, `cx`, `cy`
      - `frames`: list of views with `filename`, `ring_index`, `azimuth_deg`, `elevation_deg`,
        `eye_mm`, `R_cw` (3x3 OpenCV world->cam), `t_cw_mm` (3), and `T_wc_gl` (4x4 Blender/OpenGL cam->world).
    """
    if rings < 1 or views_per_ring < 4:
        raise ValueError("rings must be >= 1 and views_per_ring >= 4")
    if elevations_deg is None:
        if rings == 4:
            elev_list = [15.0, 30.0, 45.0, 65.0]
        else:
            elev_list = np.linspace(15.0, 65.0, rings).tolist()
    else:
        elev_list = [float(e) for e in elevations_deg]
        if len(elev_list) != rings:
            raise ValueError(f"elevations_deg length ({len(elev_list)}) must match rings ({rings})")

    fx = float(image_width) * float(focal_length_mm) / float(sensor_width_mm)
    fy = fx
    cx = float(image_width) * 0.5
    cy = float(image_height) * 0.5
    k_mat = [
        [round(fx, 4), 0.0, round(cx, 4)],
        [0.0, round(fy, 4), round(cy, 4)],
        [0.0, 0.0, 1.0],
    ]

    rng = np.random.default_rng(seed)
    target = np.array([0.0, 0.0, float(target_z_mm)], dtype=np.float64)
    cv_to_gl = np.diag([1.0, -1.0, -1.0])

    frames: List[Dict[str, Any]] = []
    idx = 0
    for r_idx, elev_nom in enumerate(elev_list):
        # Half-step azimuth stagger between adjacent rings improves stereo baseline overlap
        stagger = (180.0 / views_per_ring) if (r_idx % 2 == 1) else 0.0
        for v_idx in range(views_per_ring):
            az_nom = (360.0 * v_idx / views_per_ring + stagger) % 360.0
            d_az = float(rng.normal(0.0, pose_noise_deg)) if pose_noise_deg > 0.0 else 0.0
            d_el = float(rng.normal(0.0, pose_noise_deg)) if pose_noise_deg > 0.0 else 0.0
            az_true = az_nom + d_az
            el_true = max(5.0, min(85.0, elev_nom + d_el))

            az_rad = math.radians(az_true)
            el_rad = math.radians(el_true)
            eye = np.array(
                [
                    radius_mm * math.cos(el_rad) * math.cos(az_rad),
                    radius_mm * math.cos(el_rad) * math.sin(az_rad),
                    target_z_mm + radius_mm * math.sin(el_rad),
                ],
                dtype=np.float64,
            )
            r_cw, t_cw = _look_at_world_to_cam_cv(eye, target)
            r_wc_gl = r_cw.T @ cv_to_gl
            t_wc_gl = np.eye(4, dtype=np.float64)
            t_wc_gl[:3, :3] = r_wc_gl
            t_wc_gl[:3, 3] = eye

            frames.append(
                {
                    "frame_index": idx,
                    "filename": f"shot_{idx:03d}.png",
                    "ring_index": r_idx,
                    "azimuth_deg": round(az_nom, 3),
                    "elevation_deg": round(elev_nom, 3),
                    "true_azimuth_deg": round(az_true, 4),
                    "true_elevation_deg": round(el_true, 4),
                    "eye_mm": [round(float(v), 4) for v in eye],
                    "R_cw": [[round(float(x), 7) for x in row] for row in r_cw],
                    "t_cw_mm": [round(float(v), 5) for v in t_cw],
                    "T_wc_gl": [[round(float(x), 7) for x in row] for row in t_wc_gl],
                }
            )
            idx += 1

    return {
        "schema_version": 1,
        "units": "mm",
        "rings": int(rings),
        "views_per_ring": int(views_per_ring),
        "radius_mm": float(radius_mm),
        "target_z_mm": float(target_z_mm),
        "pose_noise_deg": float(pose_noise_deg),
        "seed": int(seed),
        "intrinsics": {
            "width": int(image_width),
            "height": int(image_height),
            "focal_length_mm": float(focal_length_mm),
            "sensor_width_mm": float(sensor_width_mm),
            "fx": round(fx, 4),
            "fy": round(fy, 4),
            "cx": round(cx, 4),
            "cy": round(cy, 4),
            "K": k_mat,
        },
        "frames": frames,
    }


_BLENDER_DRIVER_SCRIPT = r'''
import json, math, os, sys
from pathlib import Path
import bpy
import mathutils
import numpy as np

argv = sys.argv[sys.argv.index("--") + 1 :]
cfg = json.loads(Path(argv[0]).read_text(encoding="utf-8"))

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
avail_engines = {e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items}
for cand_eng in (cfg.get("render_engine", ""), "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES"):
    if cand_eng and cand_eng in avail_engines:
        scene.render.engine = cand_eng
        break

scene.render.resolution_x = int(cfg["intrinsics"]["width"])
scene.render.resolution_y = int(cfg["intrinsics"]["height"])
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"

# Import STL (1 Blender unit = 1 mm so poses apply directly in mm)
stl_path = str(cfg["stl_path"])
if hasattr(bpy.ops.wm, "stl_import"):
    bpy.ops.wm.stl_import(filepath=stl_path)
else:
    bpy.ops.import_mesh.stl(filepath=stl_path)
part_obj = bpy.context.selected_objects[0]

# PBR material: matte micro-textured industrial plastic OR glossy clear-coat
mat = bpy.data.materials.new(name="HyperMeshFixtureMat")
mat.use_nodes = True
nodes = mat.node_tree.nodes
links = mat.node_tree.links
bsdf = nodes.get("Principled BSDF")
if cfg["material"] == "glossy_clearcoat":
    bsdf.inputs["Base Color"].default_value = (0.08, 0.03, 0.03, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.12
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = 0.9
else:
    noise = nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 0.35
    noise.inputs["Detail"].default_value = 8.0
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (0.28, 0.31, 0.35, 1.0)
    ramp.color_ramp.elements[1].color = (0.62, 0.65, 0.70, 1.0)
    links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.65
part_obj.data.materials.append(mat)

# Neutral turntable floor plane at Z = 0
bpy.ops.mesh.primitive_plane_add(size=400.0, location=(0.0, 0.0, -0.05))
floor = bpy.context.active_object
fmat = bpy.data.materials.new(name="FloorMat")
fmat.use_nodes = True
fmat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.78, 0.80, 0.82, 1.0)
fmat.node_tree.nodes["Principled BSDF"].inputs["Roughness"].default_value = 0.85
floor.data.materials.append(fmat)

# Three-point studio lighting (+ specular highlight lamp when glossy)
lights = [
    ("Key", "AREA", (220.0, -180.0, 260.0), 180000.0, 180.0),
    ("Fill", "AREA", (-240.0, 160.0, 200.0), 90000.0, 220.0),
    ("Rim", "AREA", (0.0, 260.0, 190.0), 80000.0, 160.0),
]
if cfg["material"] == "glossy_clearcoat":
    lights.append(("Glare", "POINT", (140.0, 90.0, 160.0), 65000.0, 15.0))
for lname, ltype, loc, energy, size in lights:
    ldata = bpy.data.lights.new(name=lname, type=ltype)
    ldata.energy = energy
    if ltype == "AREA":
        ldata.size = size
    lobj = bpy.data.objects.new(name=lname, object_data=ldata)
    scene.collection.objects.link(lobj)
    lobj.location = loc
    direction = mathutils.Vector((0.0, 0.0, 14.0)) - lobj.location
    lobj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

# Camera setup
cam_data = bpy.data.cameras.new(name="RigCam")
cam_data.lens = float(cfg["intrinsics"]["focal_length_mm"])
cam_data.sensor_width = float(cfg["intrinsics"]["sensor_width_mm"])
cam_data.clip_start = 1.0
cam_data.clip_end = 5000.0
cam_obj = bpy.data.objects.new(name="RigCam", object_data=cam_data)
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

frames_dir = Path(cfg["frames_dir"])
frames_dir.mkdir(parents=True, exist_ok=True)
emit_depth = bool(cfg.get("emit_depth", False))
depth_w = int(cfg.get("depth_width", 256))
depth_h = int(cfg.get("depth_height", 192))
depth_noise_mm = float(cfg.get("depth_noise_mm", 1.5))
depth_dropout = float(cfg.get("depth_dropout_frac", 0.02))
rng = np.random.default_rng(int(cfg.get("seed", 42)))

depsgraph = bpy.context.evaluated_depsgraph_get()

for fr in cfg["frames"]:
    mat4 = mathutils.Matrix(fr["T_wc_gl"])
    cam_obj.matrix_world = mat4
    out_img = frames_dir / fr["filename"]
    scene.render.filepath = str(out_img)
    bpy.ops.render.render(write_still=True)

    if emit_depth:
        # Synthetic metric float32 LiDAR depth map (meters) via scene raycast from exact camera intrinsics
        fx = float(cfg["intrinsics"]["fx"]) * (depth_w / float(cfg["intrinsics"]["width"]))
        fy = float(cfg["intrinsics"]["fy"]) * (depth_h / float(cfg["intrinsics"]["height"]))
        cx = depth_w * 0.5
        cy = depth_h * 0.5
        r_cw = np.asarray(fr["R_cw"], dtype=np.float64)
        origin = mathutils.Vector(fr["eye_mm"])
        depth_m = np.zeros((depth_h, depth_w), dtype=np.float32)
        r_wc = r_cw.T
        for v in range(depth_h):
            dy = (v + 0.5 - cy) / fy
            for u in range(depth_w):
                dx = (u + 0.5 - cx) / fx
                ray_cam = np.array([dx, dy, 1.0], dtype=np.float64)
                ray_cam /= np.linalg.norm(ray_cam)
                ray_world = r_wc @ ray_cam
                hit, loc, _norm, _fidx, _obj, _m = scene.ray_cast(
                    depsgraph, origin, mathutils.Vector(ray_world.tolist()), distance=2000.0
                )
                if hit:
                    z_mm = float(np.dot(np.asarray(loc, dtype=np.float64) - np.asarray(fr["eye_mm"]), r_cw[2]))
                    if z_mm > 1.0:
                        depth_m[v, u] = np.float32(z_mm / 1000.0)
        if depth_noise_mm > 0.0:
            valid = depth_m > 0.0
            noise_m = rng.normal(0.0, depth_noise_mm / 1000.0, size=depth_m.shape).astype(np.float32)
            depth_m[valid] = np.maximum(0.001, depth_m[valid] + noise_m[valid])
        if depth_dropout > 0.0:
            drop = rng.random(depth_m.shape) < depth_dropout
            depth_m[drop] = 0.0
        stem = Path(fr["filename"]).stem
        depth_m.astype("<f4").tofile(frames_dir / f"{stem}_depth.bin")
        (frames_dir / f"{stem}_depth.json").write_text(
            json.dumps({"width": depth_w, "height": depth_h, "units": "meters", "gravity": [0.0, 0.0, -1.0]}),
            encoding="utf-8",
        )
'''


def render_synthetic_rig_dataset(
    stl_path: Path,
    out_dir: Path,
    *,
    rings: int = 4,
    views_per_ring: int = 24,
    elevations_deg: Optional[Sequence[float]] = None,
    radius_mm: float = 240.0,
    material: str = "matte",
    emit_depth: bool = False,
    depth_noise_mm: float = 1.5,
    pose_noise_deg: float = 0.0,
    image_width: int = 1280,
    image_height: int = 960,
    seed: int = 42,
    timeout_s: float = 300.0,
) -> Dict[str, Any]:
    """Render a synthetic multi-ring dataset with headless Blender and write `rig_poses.json`."""
    blender_bin = find_blender_bin()
    if blender_bin is None:
        raise BlenderUnavailableError("Headless Blender not found (set ORBITSCAN_BLENDER_BIN or install blender).")

    out = Path(out_dir).resolve()
    frames_dir = out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    traj = generate_rig_trajectory(
        rings=rings,
        views_per_ring=views_per_ring,
        elevations_deg=elevations_deg,
        radius_mm=radius_mm,
        image_width=image_width,
        image_height=image_height,
        pose_noise_deg=pose_noise_deg,
        seed=seed,
    )
    poses_path = out / "rig_poses.json"
    poses_path.write_text(json.dumps(traj, indent=2), encoding="utf-8")

    cfg = {
        **traj,
        "stl_path": str(Path(stl_path).resolve()),
        "frames_dir": str(frames_dir),
        "material": str(material),
        "emit_depth": bool(emit_depth),
        "depth_noise_mm": float(depth_noise_mm),
    }

    with tempfile.TemporaryDirectory(prefix="orbitscan-blender-") as tmp_str:
        tmp = Path(tmp_str)
        cfg_path = tmp / "render_cfg.json"
        script_path = tmp / "driver.py"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        script_path.write_text(_BLENDER_DRIVER_SCRIPT, encoding="utf-8")

        proc = subprocess.run(
            [
                blender_bin,
                "--background",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python",
                str(script_path),
                "--",
                str(cfg_path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            shell=False,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Blender synthetic render failed ({proc.returncode}): {proc.stderr[-800:]}")

    return {
        "out_dir": str(out),
        "frames_dir": str(frames_dir),
        "rig_poses_path": str(poses_path),
        "frame_count": len(traj["frames"]),
        "material": material,
        "emit_depth": emit_depth,
    }
