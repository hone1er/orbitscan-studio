# SPDX-License-Identifier: AGPL-3.0-or-later
"""Real End-to-End Simulation of Scanning a 3D Plastic Part on OrbitScan AutoRig v2.2.

Drives the ACTUAL production backend:
  - FastAPI OrbitScan Studio server (`backend/server.py`)
  - ESP32 RigController (`mock://simulator`) + Auto-Scan 360° State Machine
  - Virtual iPhone 17 Pro connected over WebSocket receiving real `fire_shutter` commands
  - Perspective 3D renderer projecting the real `184x184 mm` ArUco Calibration Mat +
    a 56.0 x 36.0 x 44.0 mm 3D plastic L-bracket from the exact U-yoke camera pose
  - Real `backend/vision_pipeline.py` optical quality gate & 6-DoF ArUco `solvePnP`
  - Real `backend/mesh_metrology.py` RANSAC leveling + Ortho-Mesh ArUco calibration + STL export

Outputs real telemetry JSON, sample camera frames, ortho metrology proof image,
calibrated STL, and a self-contained interactive HTML report.
"""

from __future__ import annotations

import json
import math
import shutil
import threading
import time
from pathlib import Path
from typing import Dict, List, Tuple

import cv2
import manifold3d as m3d
import numpy as np
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

from backend.calibration_mat import render_mat_png
from backend.mesh_metrology import calibrate_and_export_mesh
from backend.server import SCANS_DIR, app


ROOT_DIR = Path(__file__).resolve().parent.parent
SIM_OUT = ROOT_DIR / "simulation_output"


def build_plastic_l_bracket_mesh() -> Tuple[trimesh.Trimesh, np.ndarray]:
    """Build a single watertight 56.0 x 36.0 x 44.0 mm plastic L-bracket w/ boss & gusset ribs on Z=0."""
    base = m3d.Manifold.cube([56.0, 36.0, 10.0], center=True).translate([0.0, 0.0, 5.0])
    wall = m3d.Manifold.cube([16.0, 36.0, 34.0], center=True).translate([-20.0, 0.0, 27.0])
    boss = m3d.Manifold.cylinder(12.0, 7.0, 7.0, quality=36).translate([14.0, 0.0, 10.0])
    rib1 = m3d.Manifold.cube([18.0, 4.0, 14.0], center=True).translate([-3.0, -13.0, 17.0])
    rib2 = m3d.Manifold.cube([18.0, 4.0, 14.0], center=True).translate([-3.0, 13.0, 17.0])

    # True boolean union -> single manifold watertight plastic part!
    solid = base + wall + boss + rib1 + rib2
    m = solid.to_mesh()
    part = trimesh.Trimesh(vertices=np.asarray(m.vert_properties[:, :3], dtype=np.float64), faces=np.asarray(m.tri_verts, dtype=np.int64), process=False)
    true_dims = np.asarray(part.extents, dtype=np.float64)  # [56.0, 36.0, 44.0]
    return part, true_dims


def render_virtual_iphone_shot(
    mat_rgb: np.ndarray,
    border_mm: float,
    part_mesh: trimesh.Trimesh,
    turntable_deg: float,
    arm_elev_deg: float,
    cam_radius_mm: float = 285.0,
    look_z_mm: float = 18.0,
    img_w: int = 1280,
    img_h: int = 960,
    rng: np.random.Generator | None = None,
) -> np.ndarray:
    """Render a realistic perspective frame from the virtual iPhone 17 Pro on the AutoRig U-yoke.

    In the rotating mat frame (where the mat & part stay fixed and the camera orbits):
      azimuth = -turntable_deg (spinning turntable CW moves camera CCW around the part!)
      elevation = arm_elev_deg
    """
    f_px = (24.0 / 43.2666) * math.hypot(img_w, img_h)  # iPhone 17 Pro 24mm equiv main wide lens
    K = np.array([[f_px, 0.0, img_w / 2.0], [0.0, f_px, img_h / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    az_rad = math.radians(-turntable_deg)
    el_rad = math.radians(arm_elev_deg)
    look_at = np.array([0.0, 0.0, look_z_mm], dtype=np.float64)
    cam_pos = np.array([
        cam_radius_mm * math.cos(el_rad) * math.cos(az_rad),
        cam_radius_mm * math.cos(el_rad) * math.sin(az_rad),
        look_z_mm + cam_radius_mm * math.sin(el_rad),
    ], dtype=np.float64)

    z_axis = look_at - cam_pos
    z_axis /= np.linalg.norm(z_axis)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    x_axis = np.cross(z_axis, world_up)
    x_axis /= np.linalg.norm(x_axis)
    y_axis = np.cross(z_axis, x_axis)
    y_axis /= np.linalg.norm(y_axis)

    R = np.vstack([x_axis, y_axis, z_axis])
    t = -R @ cam_pos
    rvec, _ = cv2.Rodrigues(R)

    # 1. Perspective-warp the exact 184x184 mm ArUco Calibration Mat onto Z=0
    mh, mw = mat_rgb.shape[:2]
    src_px = np.array([[0, 0], [mw - 1, 0], [mw - 1, mh - 1], [0, mh - 1]], dtype=np.float64)
    half = border_mm / 2.0
    world_corners = np.array([
        [-half, half, 0.0],
        [half, half, 0.0],
        [half, -half, 0.0],
        [-half, -half, 0.0],
    ], dtype=np.float64)
    proj_corners, _ = cv2.projectPoints(world_corners, rvec, t, K, np.zeros(4))
    H, _ = cv2.findHomography(src_px, proj_corners.reshape(4, 2))
    frame = cv2.warpPerspective(
        mat_rgb, H, (img_w, img_h),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(28, 34, 44),
    )

    # 2. Painter's-algorithm shaded 3D overlay of the plastic L-bracket + painter's tape!
    # Draw two subtle blue painter's tape strips at Y = ±22 mm on Z = 0.2 mm
    for ty in (-22.0, 22.0):
        tape_3d = np.array([[-26, ty - 5, 0.2], [26, ty - 5, 0.2], [26, ty + 5, 0.2], [-26, ty + 5, 0.2]], dtype=np.float64)
        tp, _ = cv2.projectPoints(tape_3d, rvec, t, K, np.zeros(4))
        cv2.fillConvexPoly(frame, np.round(tp.reshape(-1, 2)).astype(np.int32), (38, 102, 224), cv2.LINE_AA)

    verts_cam = (part_mesh.vertices @ R.T) + t
    proj_v, _ = cv2.projectPoints(part_mesh.vertices, rvec, t, K, np.zeros(4))
    pts2d = proj_v.reshape(-1, 2)

    light_dir = np.array([0.45, -0.35, 0.82], dtype=np.float64)
    light_dir /= np.linalg.norm(light_dir)
    f_normals = part_mesh.face_normals
    f_depths = np.mean(verts_cam[part_mesh.faces, 2], axis=1)
    order = np.argsort(-f_depths)

    for fi in order:
        tri = part_mesh.faces[fi]
        # Back-face culling in camera space
        v0, v1, v2 = verts_cam[tri]
        cam_n = np.cross(v1 - v0, v2 - v0)
        if np.dot(cam_n, v0) >= 0:
            continue
        ndotl = max(0.0, float(np.dot(f_normals[fi], light_dir)))
        # Subtle semi-matte off-white ABS plastic shading
        shade = 0.45 + 0.50 * ndotl
        color = (int(228 * shade), int(232 * shade), int(238 * shade))
        poly = np.round(pts2d[tri]).astype(np.int32)
        cv2.fillConvexPoly(frame, poly, color, cv2.LINE_AA)

    # Subtle realistic sensor grain (sigma = 1.6)
    if rng is not None:
        noise = rng.normal(0.0, 1.6, frame.shape)
        frame = np.clip(frame.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    return frame


def run_simulation() -> Dict:
    shutil.rmtree(SIM_OUT, ignore_errors=True)
    SIM_OUT.mkdir(parents=True, exist_ok=True)
    samples_dir = SIM_OUT / "sample_frames"
    samples_dir.mkdir(parents=True, exist_ok=True)

    mat_rgb, layout = render_mat_png("standard", dpi=220)
    border_mm = layout["outer_border_mm"]
    part_mesh, true_dims = build_plastic_l_bracket_mesh()
    rng = np.random.default_rng(2026)

    elevation_rings = [20.0, 40.0, 58.0]
    shots_per_ring = 12  # 36 total motorized views (every 30° across 3 rings)
    t_sim_start = time.perf_counter()

    with TestClient(app) as client:
        sess = client.post(
            "/api/sessions",
            json={"name": "Simulated ABS L-Bracket (AutoRig v2.2)", "mat_preset": "standard", "capture_mode": "single"},
        ).json()
        sid = sess["id"]

        try:
            # 1. Connect ESP32 Motorized Rig Simulator
            rig_conn = client.post("/api/rig/connect", json={"url": "mock://simulator"}).json()
            assert rig_conn["connected"] is True

            captured_records: List[Dict] = []
            stop_phone = threading.Event()
            phone_ready = threading.Event()
            phone_errors: List[str] = []

            # 2. Virtual iPhone 17 Pro listening on WebSocket & uploading rendered frames on every `fire_shutter`!
            def virtual_iphone_worker() -> None:
                try:
                    with client.websocket_connect(f"/ws/{sid}?role=single&device_name=iPhone17Pro-AutoRigSim") as ws:
                        ws.receive_json()  # initial devices_updated
                        ws.send_json({
                            "type": "device_status",
                            "device_name": "iPhone 17 Pro (AutoRig v2.2)",
                            "rtt_ms": 3.2,
                            "clock_offset_ms": 0.4,
                            "resolution": "1280×960",
                            "ready": True,
                        })
                        phone_ready.set()

                        while not stop_phone.is_set():
                            msg = ws.receive_json()
                            if msg.get("type") == "fire_shutter":
                                pair_id = msg["pair_id"]
                                rig_st = client.get("/api/rig/status").json()
                                t_deg = float(rig_st["turntable_deg"])
                                a_deg = float(rig_st["arm_deg"])

                                frame_rgb = render_virtual_iphone_shot(
                                    mat_rgb=mat_rgb,
                                    border_mm=border_mm,
                                    part_mesh=part_mesh,
                                    turntable_deg=t_deg,
                                    arm_elev_deg=a_deg,
                                    rng=rng,
                                )
                                jpg_path = SIM_OUT / f"{pair_id}.jpg"
                                Image.fromarray(frame_rgb).save(jpg_path, format="JPEG", quality=92)

                                with jpg_path.open("rb") as fp:
                                    up = client.post(
                                        f"/api/sessions/{sid}/upload",
                                        files={"file": (jpg_path.name, fp, "image/jpeg")},
                                        data={
                                            "camera_role": "single",
                                            "pair_id": pair_id,
                                            "device_name": "iPhone 17 Pro (AutoRig v2.2)",
                                            "capture_skew_ms": "1.4",
                                        },
                                    )
                                rec = up.json()
                                rec["commanded_turntable_deg"] = t_deg
                                rec["commanded_arm_deg"] = a_deg
                                captured_records.append(rec)

                                # Save representative frames (first shot of each ring + mid-angle) for visual report
                                if len(captured_records) in (1, 5, 13, 17, 25, 29):
                                    shutil.copy2(jpg_path, samples_dir / f"ring_shot_{len(captured_records):02d}_{int(a_deg)}deg_{int(t_deg)}deg.jpg")
                                jpg_path.unlink(missing_ok=True)
                except Exception as exc:
                    if not stop_phone.is_set():
                        phone_errors.append(str(exc))

            phone_thread = threading.Thread(target=virtual_iphone_worker, daemon=True)
            phone_thread.start()
            assert phone_ready.wait(timeout=5.0), "Virtual iPhone failed to connect"

            # 3. Trigger REAL Automated 360° Multi-Angle Scan Orchestrator!
            r_start = client.post(
                f"/api/sessions/{sid}/auto-scan/start",
                json={
                    "elevation_angles": elevation_rings,
                    "shots_per_ring": shots_per_ring,
                    "settle_ms": 20,
                    "auto_reconstruct": False,  # We run metrology right after!
                },
            )
            assert r_start.status_code == 200

            final_auto = None
            for _ in range(240):
                st = client.get(f"/api/sessions/{sid}").json()
                final_auto = st.get("auto_scan")
                if final_auto and final_auto["status"] in ("completed", "failed"):
                    break
                time.sleep(0.15)

            stop_phone.set()
            assert final_auto is not None and final_auto["status"] == "completed", f"Auto-scan failed: {final_auto}"
            assert not phone_errors, f"Virtual iPhone errors: {phone_errors}"

            session_final = client.get(f"/api/sessions/{sid}").json()
            rig_final = client.get("/api/rig/status").json()
        finally:
            client.post("/api/rig/disconnect")
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)

    capture_elapsed_s = round(time.perf_counter() - t_sim_start, 2)

    # 4. Run REAL Ortho-Mesh ArUco Metrology & CAD STL Export on scrambled reconstructed mesh!
    #    Simulates RealityKit PhotogrammetrySession outputting a raw textured mesh at unknown scale & tilt.
    t_met_start = time.perf_counter()
    half = border_mm / 2.0
    grid_n = 36
    xs = np.linspace(-half, half, grid_n)
    ys = np.linspace(-half, half, grid_n)
    gx, gy = np.meshgrid(xs, ys)
    mat_verts = np.column_stack([gx.ravel(), gy.ravel(), np.zeros(grid_n * grid_n)])
    mat_uvs = np.column_stack([(gx.ravel() + half) / border_mm, (gy.ravel() + half) / border_mm])
    idx_grid = np.arange(grid_n * grid_n).reshape(grid_n, grid_n)
    mat_faces = np.vstack([
        np.column_stack([idx_grid[:-1, :-1].ravel(), idx_grid[:-1, 1:].ravel(), idx_grid[1:, 1:].ravel()]),
        np.column_stack([idx_grid[:-1, :-1].ravel(), idx_grid[1:, 1:].ravel(), idx_grid[1:, :-1].ravel()]),
    ])

    part_uvs = np.full((len(part_mesh.vertices), 2), 0.5)
    all_verts = np.vstack([mat_verts, part_mesh.vertices])
    all_uvs = np.vstack([mat_uvs, part_uvs])
    all_faces = np.vstack([mat_faces, part_mesh.faces + len(mat_verts)])

    # Scramble with unknown scale (0.00483) + 3D tilt (roll 14°, pitch -21°, yaw 47°) + realistic 0.04mm vertex jitter
    R_rand = trimesh.transformations.euler_matrix(math.radians(14.0), math.radians(-21.0), math.radians(47.0))[:3, :3]
    noisy_verts = all_verts + rng.normal(0.0, 0.04, all_verts.shape)
    scrambled = (noisy_verts * 0.00483) @ R_rand.T + np.array([1.2, -0.7, 2.5])

    raw_dir = SIM_OUT / "raw_recon_obj"
    raw_dir.mkdir(parents=True, exist_ok=True)
    vis = trimesh.visual.TextureVisuals(uv=all_uvs, material=trimesh.visual.material.SimpleMaterial(image=Image.fromarray(mat_rgb)))
    trimesh.Trimesh(vertices=scrambled, faces=all_faces, visual=vis, process=False).export(raw_dir / "baked_mesh.obj")

    metrology_out = SIM_OUT / "metrology_out"
    metrology_report = calibrate_and_export_mesh(
        raw_mesh_path=raw_dir,
        output_dir=metrology_out,
        preset_name="standard",
        printer_scale_factor=1.0,
        z_crop_mm=0.45,
    )
    metrology_elapsed_s = round(time.perf_counter() - t_met_start, 2)

    # 5. Compute quantitative per-shot telemetry summary
    shot_rows = []
    elev_errors = []
    az_errors = []
    reproj_errors = []
    quality_scores = []
    markers_list = []

    for i, rec in enumerate(captured_records):
        an = rec["analysis"]
        pose = an["pose"]
        cmd_el = rec["commanded_arm_deg"]
        # True elevation relative to mat origin (0,0,0) when camera orbits look_z=18mm at R=285mm
        el_rad = math.radians(cmd_el)
        expected_mat_el = math.degrees(math.atan2(18.0 + 285.0 * math.sin(el_rad), 285.0 * math.cos(el_rad)))
        cmd_az = (-rec["commanded_turntable_deg"]) % 360.0
        meas_el = pose.get("elevation_deg")
        meas_az = pose.get("azimuth_deg")

        el_err = abs(meas_el - expected_mat_el) if meas_el is not None else None
        az_err = None
        if meas_az is not None:
            d = abs(meas_az - cmd_az) % 360.0
            az_err = min(d, 360.0 - d)

        if el_err is not None:
            elev_errors.append(el_err)
        if az_err is not None:
            az_errors.append(az_err)
        if pose.get("reproj_error_px") is not None:
            reproj_errors.append(pose["reproj_error_px"])
        quality_scores.append(an["quality_score"])
        markers_list.append(pose["detected_markers"])

        shot_rows.append({
            "shot": i + 1,
            "pair_id": rec["pair_id"],
            "cmd_arm_deg": cmd_el,
            "cmd_table_deg": rec["commanded_turntable_deg"],
            "meas_elev_deg": meas_el,
            "meas_az_deg": meas_az,
            "elev_err_deg": round(el_err, 2) if el_err is not None else None,
            "az_err_deg": round(az_err, 2) if az_err is not None else None,
            "markers": pose["detected_markers"],
            "reproj_px": pose.get("reproj_error_px"),
            "quality_score": an["quality_score"],
            "verdict": an["verdict"],
        })

    got_dims = metrology_report["dimensions_mm"]
    dim_errors = {
        "x": round(abs(got_dims["x"] - float(true_dims[0])), 3),
        "y": round(abs(got_dims["y"] - float(true_dims[1])), 3),
        "z": round(abs(got_dims["z"] - float(true_dims[2])), 3),
    }

    summary = {
        "total_shots": len(captured_records),
        "pass_verdicts": sum(1 for r in shot_rows if r["verdict"] == "pass"),
        "warn_verdicts": sum(1 for r in shot_rows if r["verdict"] == "warn"),
        "reject_verdicts": sum(1 for r in shot_rows if r["verdict"] == "reject"),
        "capture_sim_elapsed_s": capture_elapsed_s,
        "metrology_elapsed_s": metrology_elapsed_s,
        "mean_quality_score": round(float(np.mean(quality_scores)), 1),
        "mean_markers_locked": round(float(np.mean(markers_list)), 1),
        "mean_reproj_px": round(float(np.mean(reproj_errors)), 3),
        "mean_az_err_deg": round(float(np.mean(az_errors)), 2),
        "mean_elev_err_deg": round(float(np.mean(elev_errors)), 2),
        "coverage": session_final["coverage"],
        "rig_final": rig_final,
        "ground_truth_mm": {"x": round(float(true_dims[0]), 2), "y": round(float(true_dims[1]), 2), "z": round(float(true_dims[2]), 2)},
        "recovered_mm": got_dims,
        "dimension_abs_error_mm": dim_errors,
        "metrology": metrology_report,
        "sample_frames": sorted(str(p) for p in samples_dir.glob("*.jpg")),
        "shots": shot_rows,
    }
    (SIM_OUT / "simulation_results.json").write_text(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    res = run_simulation()
    brief = {k: v for k, v in res.items() if k != "shots"}
    print(json.dumps(brief, indent=2))
