# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end tests & synthetic accuracy benchmarks for OrbitScan Studio."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

from backend.calibration_mat import generate_calibration_mat_files, render_mat_png
from backend.mesh_metrology import calibrate_and_export_mesh
from backend.server import SWIFT_ENGINE_BIN, app
from backend.vision_pipeline import analyze_frame, compute_coverage_radar, compute_coverage_summary


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Without "with", every WebSocket runs in an event loop of its own, and one can miss what the other makes the server
    send. Then the test waits forever."""
    with TestClient(app) as c:
        yield c


def _render_synthetic_camera_view(
    mat_rgb: np.ndarray,
    border_mm: float,
    cam_pos_mm: np.ndarray,
    look_at_mm: np.ndarray,
    img_w: int = 1280,
    img_h: int = 960,
    f_px: float | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Project the calibration mat plane (Z=0) into a pinhole camera at cam_pos_mm."""
    if f_px is None:
        # Match iPhone 24mm-equivalent wide lens
        f_px = (24.0 / 43.2666) * math.hypot(img_w, img_h)
    K = np.array([[f_px, 0.0, img_w / 2.0], [0.0, f_px, img_h / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    # Camera coordinate frame: +Z forward, +X right, +Y down
    z_axis = look_at_mm - cam_pos_mm
    z_axis /= np.linalg.norm(z_axis)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    x_axis = np.cross(z_axis, world_up)
    if np.linalg.norm(x_axis) < 1e-6:
        x_axis = np.array([1.0, 0.0, 0.0])
    x_axis /= np.linalg.norm(x_axis)
    y_axis = np.cross(z_axis, x_axis)
    y_axis /= np.linalg.norm(y_axis)

    R_mat_to_cam = np.vstack([x_axis, y_axis, z_axis])
    t_mat_to_cam = -R_mat_to_cam @ cam_pos_mm

    # Map mat image pixels (u_m, v_m) -> mat 3D mm (X, Y, 0)
    mh, mw = mat_rgb.shape[:2]
    src_px = np.array([[0, 0], [mw - 1, 0], [mw - 1, mh - 1], [0, mh - 1]], dtype=np.float64)
    half = border_mm / 2.0
    world_corners = np.array([
        [-half, half, 0.0],
        [half, half, 0.0],
        [half, -half, 0.0],
        [-half, -half, 0.0],
    ], dtype=np.float64)

    rvec, _ = cv2.Rodrigues(R_mat_to_cam)
    proj, _ = cv2.projectPoints(world_corners, rvec, t_mat_to_cam, K, np.zeros(4))
    dst_px = proj.reshape(4, 2)

    H, _ = cv2.findHomography(src_px, dst_px)
    warped = cv2.warpPerspective(
        mat_rgb, H, (img_w, img_h),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(40, 44, 52),
    )

    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = R_mat_to_cam
    T[:3, 3] = t_mat_to_cam
    return warped, K, T


def test_calibration_mat_generation_and_detection(tmp_path: Path):
    for preset in ("standard", "macro"):
        files = generate_calibration_mat_files(tmp_path, preset_name=preset, paper="letter")
        assert files["pdf"].exists() and files["pdf"].stat().st_size > 10_000
        assert files["png"].exists()
        assert files["json"].exists()

        img = cv2.imread(str(files["png"]))
        d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
        det = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters())
        _, ids, _ = det.detectMarkers(img)
        assert ids is not None and len(ids) == 20


def test_single_phone_three_ring_multi_elevation_coverage(tmp_path: Path):
    """Verify 1-Phone 4-Ring Multi-Elevation Coverage Radar (low <22.5°, mid-low 22.5–38°, mid-high 38–54°, high >=54°)."""
    mat_rgb, layout = render_mat_png("standard", dpi=220)
    border_mm = layout["outer_border_mm"]
    look_at = np.array([0.0, 0.0, 0.0], dtype=np.float64)
    r_mm = 360.0

    def pos_for(az_deg: float, el_deg: float) -> np.ndarray:
        az = math.radians(az_deg)
        el = math.radians(el_deg)
        horiz = r_mm * math.cos(el)
        return np.array([horiz * math.cos(az), horiz * math.sin(az), r_mm * math.sin(el)], dtype=np.float64)

    ring_specs = [
        ("low", 15.0, [0, 60, 120, 180, 240, 300]),       # 6/12 bins = 50.0%
        ("mid_low", 30.0, [0, 90, 180, 270]),             # 4/12 bins = 33.3%
        ("mid_high", 46.0, [30, 150, 270]),               # 3/12 bins = 25.0%
        ("high", 62.0, [0, 120, 240]),                    # 3/12 bins = 25.0%
    ]

    frames = []
    shot_idx = 0
    for tag, el_deg, azimuths in ring_specs:
        for az in azimuths:
            shot_idx += 1
            shot_id = f"shot_{shot_idx:03d}"
            img_rgb, _, _ = _render_synthetic_camera_view(
                mat_rgb, border_mm, pos_for(az, el_deg), look_at
            )
            fpath = tmp_path / f"{shot_id}_{tag}.jpg"
            Image.fromarray(img_rgb).save(fpath, quality=95)
            analysis = analyze_frame(fpath, preset_name="standard")
            assert analysis["pose"]["pose_valid"], f"Pose failed on {shot_id} ({tag}, az={az})"
            assert analysis["pose"]["detected_markers"] >= 14
            frames.append({
                "id": shot_id,
                "camera_role": "single",
                "pair_id": shot_id,
                "analysis": analysis,
            })

    cov = compute_coverage_radar(frames, bins=12)
    assert cov == compute_coverage_summary(frames, bins=12)
    assert cov["ring_count"] == 4
    assert set(cov["rings"].keys()) >= {"low_el", "mid_low_el", "mid_high_el", "high_el", "mid_el", "all"}
    assert cov["coverage_pct_low_el"] == 50.0
    assert abs(cov["coverage_pct_mid_low_el"] - (4 / 12 * 100.0)) < 0.2
    assert cov["coverage_pct_mid_high_el"] == 25.0
    assert cov["coverage_pct_high_el"] == 25.0
    assert cov["coverage_pct_mid_el"] == 50.0  # 6 unique bins across mid_low (0,90,180,270) + mid_high (30,150,270)
    assert cov["overall_coverage_pct"] > 30.0
    assert cov["mean_elevation_low_el"] is not None and cov["mean_elevation_low_el"] < 22.5
    assert cov["mean_elevation_mid_low_el"] is not None and 22.5 <= cov["mean_elevation_mid_low_el"] < 38.0
    assert cov["mean_elevation_mid_high_el"] is not None and 38.0 <= cov["mean_elevation_mid_high_el"] < 54.0
    assert cov["mean_elevation_high_el"] is not None and cov["mean_elevation_high_el"] >= 54.0
    assert cov["mean_elevation_mid_el"] is not None and 22.5 <= cov["mean_elevation_mid_el"] < 54.0
    assert len(cov["missing_bins"]["low_el"]) == 6
    assert len(cov["missing_bins"]["mid_low_el"]) == 8
    assert len(cov["missing_bins"]["mid_high_el"]) == 9
    assert len(cov["missing_bins"]["high_el"]) == 9
    assert len(cov["missing_bins"]["mid_el"]) == 6
    assert cov["next_ring"] in ("low_el", "mid_low_el", "mid_high_el", "high_el", "complete")
    assert isinstance(cov["guidance"], str) and len(cov["guidance"]) > 5


def test_ortho_mesh_aruco_metrology_recovers_exact_mm_part(tmp_path: Path):
    """Build a synthetic textured mat + exact 42.5 x 28.0 x 16.4 mm plastic block,
    scramble it with arbitrary unknown photogrammetry scale & 3D rotation, and prove
    calibrate_and_export_mesh recovers true millimeter dimensions within ±0.5 mm!
    """
    mat_rgb, layout = render_mat_png("standard", dpi=220)
    border_mm = layout["outer_border_mm"]
    half = border_mm / 2.0

    # 1. Subdivided textured mat plane at Z=0
    grid_n = 12
    xs = np.linspace(-half, half, grid_n)
    ys = np.linspace(-half, half, grid_n)
    mat_verts = []
    mat_uvs = []
    for _j, y in enumerate(ys):
        for _i, x in enumerate(xs):
            mat_verts.append([x, y, 0.0])
            u = (x + half) / border_mm
            v = (y + half) / border_mm  # OpenGL UV: v=1 is top (+Y), v=0 is bottom (-Y)
            mat_uvs.append([u, v])
    mat_faces = []
    for j in range(grid_n - 1):
        for i in range(grid_n - 1):
            idx0 = j * grid_n + i
            idx1 = idx0 + 1
            idx2 = idx0 + grid_n
            idx3 = idx2 + 1
            mat_faces.append([idx0, idx1, idx3])
            mat_faces.append([idx0, idx3, idx2])

    # 2. Exact plastic part box sitting on Z=0: 42.5 mm (X) x 28.0 mm (Y) x 16.4 mm (Z)
    true_dims = np.array([42.5, 28.0, 16.4], dtype=np.float64)
    part_box = trimesh.creation.box(extents=true_dims)
    part_box.vertices[:, 2] += true_dims[2] / 2.0  # Sit cleanly on Z = 0
    part_uvs = np.full((len(part_box.vertices), 2), 0.5, dtype=np.float64)

    all_verts = np.vstack([np.asarray(mat_verts, dtype=np.float64), np.asarray(part_box.vertices, dtype=np.float64)])
    all_uvs = np.vstack([np.asarray(mat_uvs, dtype=np.float64), part_uvs])
    all_faces = np.vstack([np.asarray(mat_faces, dtype=np.int64), np.asarray(part_box.faces, dtype=np.int64) + len(mat_verts)])

    # 3. Scramble mesh with unknown arbitrary photogrammetry scale (0.004137), 3D tilt, and offset
    unknown_scale = 0.004137
    euler_rad = [math.radians(19.0), math.radians(-27.0), math.radians(63.0)]
    R_rand = trimesh.transformations.euler_matrix(*euler_rad)[:3, :3]
    t_rand = np.array([1.8, -0.9, 3.4], dtype=np.float64)
    scrambled_verts = (all_verts * unknown_scale) @ R_rand.T + t_rand

    tex_img = Image.fromarray(mat_rgb)
    material = trimesh.visual.material.SimpleMaterial(image=tex_img)
    vis = trimesh.visual.TextureVisuals(uv=all_uvs, material=material)
    raw_mesh = trimesh.Trimesh(vertices=scrambled_verts, faces=all_faces, visual=vis, process=False)

    raw_dir = tmp_path / "raw_obj"
    raw_dir.mkdir()
    raw_obj_path = raw_dir / "baked_mesh.obj"
    raw_mesh.export(raw_obj_path)

    out_dir = tmp_path / "calibrated_out"
    report = calibrate_and_export_mesh(
        raw_mesh_path=raw_dir,
        output_dir=out_dir,
        preset_name="standard",
        printer_scale_factor=1.0,
        z_crop_mm=0.45,
    )

    assert report["calibrated"] is True
    assert report["markers_detected_on_mesh"] >= 18
    assert report["rms_error_mm"] is not None and report["rms_error_mm"] < 0.35

    # Verify recovered true millimeter dimensions!
    got = report["dimensions_mm"]
    # Note: X/Y orientation matches mat axes; Z is exact part height!
    assert abs(got["x"] - 42.5) < 0.6, f"X mismatch: {got}"
    assert abs(got["y"] - 28.0) < 0.6, f"Y mismatch: {got}"
    assert abs(got["z"] - 16.4) < 0.6, f"Z mismatch: {got}"

    stl_path = Path(report["outputs"]["stl"])
    assert stl_path.exists()
    reloaded = trimesh.load(stl_path)
    assert len(reloaded.faces) >= 10
    assert Path(report["outputs"]["ortho_debug_png"]).exists()


def test_fastapi_hub_single_phone_qr_ws_shutter_and_upload(client: TestClient, tmp_path: Path):
    import shutil
    from backend.server import SCANS_DIR

    sys_resp = client.get("/api/system")
    assert sys_resp.status_code == 200
    sys_data = sys_resp.json()
    if sys.platform == "darwin" and SWIFT_ENGINE_BIN.exists():
        assert sys_data["swift_engine_ready"] is True
    else:
        assert isinstance(sys_data["swift_engine_ready"], bool)
    assert "/Users/" not in str(sys_data.get("swift_engine_path") or "")

    # Create session (always single-phone workflow by default)
    sess = client.post("/api/sessions", json={"name": "Test ABS Clip", "mat_preset": "standard"}).json()
    sid = sess["id"]
    assert sess["capture_mode"] == "single"

    try:
        # Caliper scale calibration endpoint
        updated = client.post(f"/api/sessions/{sid}/settings", json={"measured_caliper_mm": 99.6}).json()
        assert abs(updated["printer_scale_factor"] - 0.996) < 1e-5

        # Calibration mat PDF & single-phone QR endpoints (plus graceful legacy role query)
        pdf_resp = client.get("/api/calibration-mat/standard/letter")
        assert pdf_resp.status_code == 200 and pdf_resp.content[:4] == b"%PDF"
        qr_resp = client.get(f"/api/qr?session_id={sid}")
        assert qr_resp.status_code == 200 and qr_resp.content[:8] == b"\x89PNG\r\n\x1a\n"
        qr_legacy = client.get(f"/api/qr?session_id={sid}&role=single")
        assert qr_legacy.status_code == 200 and qr_legacy.content[:8] == b"\x89PNG\r\n\x1a\n"

        # WebSocket single-phone clock sync + remote shutter broadcast
        with client.websocket_connect(f"/ws/{sid}?role=studio") as ws_studio:
            ws_studio.receive_json()  # initial devices_updated
            with client.websocket_connect(f"/ws/{sid}?role=single&device_name=iPhonePro") as ws_phone:
                ws_studio.receive_json()
                ws_phone.receive_json()

                ws_phone.send_json({"type": "clock_ping", "t0": 1000.0})
                pong = ws_phone.receive_json()
                assert pong["type"] == "clock_pong" and pong["t0"] == 1000.0 and "server_time_ms" in pong

                # Studio fires low-latency single-phone shutter
                ws_studio.send_json({"type": "trigger_capture"})
                fire_studio = ws_studio.receive_json()
                fire_phone = ws_phone.receive_json()
                assert fire_studio["type"] == fire_phone["type"] == "fire_shutter"
                assert fire_phone["capture_mode"] == "single"
                assert fire_phone["pair_id"] == "shot_001"
                assert fire_studio["fire_at_server_ms"] == fire_phone["fire_at_server_ms"]

        # Upload a synthetic mat frame and verify server analysis + role normalization
        mat_rgb, layout = render_mat_png("standard", dpi=180)
        img_rgb, _, _ = _render_synthetic_camera_view(
            mat_rgb, layout["outer_border_mm"],
            np.array([280.0, 0.0, 180.0]), np.array([0.0, 0.0, 0.0]),
        )
        img_path = tmp_path / "shot.jpg"
        Image.fromarray(img_rgb).save(img_path, quality=92)
        with img_path.open("rb") as f:
            up = client.post(
                f"/api/sessions/{sid}/upload",
                files={"file": ("shot_001.jpg", f, "image/jpeg")},
                data={"camera_role": "single", "pair_id": "shot_001", "device_name": "iPhone Pro", "capture_skew_ms": "1.2"},
            )
        assert up.status_code == 200
        rec = up.json()
        assert rec["camera_role"] == "single"
        assert rec["analysis"]["pose"]["pose_valid"] is True
        assert rec["analysis"]["pose"]["detected_markers"] >= 14
    finally:
        shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_single_phone_three_ring_workflow_and_ws_capture(client: TestClient, tmp_path: Path):
    """Verify 1-phone 3-ring mode works end-to-end: single QR, 1-phone WS capture,
    low+mid+high elevation radar tracking, quality score, and live coaching guidance.
    """
    import shutil
    from backend.server import SCANS_DIR

    sess = client.post(
        "/api/sessions",
        json={"name": "Single Phone Bracket", "mat_preset": "standard"},
    ).json()
    sid = sess["id"]

    try:
        # QR code for single-phone mode works
        qr_resp = client.get(f"/api/qr?session_id={sid}")
        assert qr_resp.status_code == 200 and qr_resp.content[:8] == b"\x89PNG\r\n\x1a\n"

        # Connect 1 phone + studio and trigger capture
        with client.websocket_connect(f"/ws/{sid}?role=studio") as ws_studio:
            ws_studio.receive_json()
            with client.websocket_connect(f"/ws/{sid}?role=single&device_name=iPhonePro") as ws_phone:
                ws_studio.receive_json()
                ws_phone.receive_json()

                ws_studio.send_json({"type": "trigger_capture"})
                fire_s = ws_studio.receive_json()
                fire_p = ws_phone.receive_json()
                assert fire_s["type"] == fire_p["type"] == "fire_shutter"
                assert fire_p["capture_mode"] == "single"
                assert fire_p["pair_id"] == "shot_001"

        # Upload low (~22°), mid (~40°), and high (~56°) elevation shots using 1 phone
        mat_rgb, layout = render_mat_png("standard", dpi=180)
        shots = [
            ("shot_001", np.array([330.0, 0.0, 135.0])),  # ~22 deg -> low_el ring
            ("shot_002", np.array([275.0, 0.0, 230.0])),  # ~40 deg -> mid_el ring
            ("shot_003", np.array([195.0, 0.0, 290.0])),  # ~56 deg -> high_el ring
        ]
        for shot_id, cam_pos in shots:
            img_rgb, _, _ = _render_synthetic_camera_view(
                mat_rgb, layout["outer_border_mm"], cam_pos, np.array([0.0, 0.0, 0.0])
            )
            p = tmp_path / f"{shot_id}.jpg"
            Image.fromarray(img_rgb).save(p, quality=92)
            with p.open("rb") as f:
                up = client.post(
                    f"/api/sessions/{sid}/upload",
                    files={"file": (f"{shot_id}.jpg", f, "image/jpeg")},
                    data={"camera_role": "single", "pair_id": shot_id, "device_name": "iPhone Pro"},
                )
            assert up.status_code == 200
            rec = up.json()
            assert rec["analysis"]["pose"]["pose_valid"] is True
            assert rec["analysis"]["quality_score"] >= 50

        state = client.get(f"/api/sessions/{sid}").json()
        assert state["capture_mode"] == "single"
        assert "rig_calibration" not in state
        assert state["coverage"]["coverage_pct_low_el"] > 0.0
        assert state["coverage"]["coverage_pct_mid_el"] > 0.0
        assert state["coverage"]["coverage_pct_high_el"] > 0.0
        assert state["coverage"]["overall_coverage_pct"] > 0.0
        assert state["coaching"]["step"] == 2
    finally:
        shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_dense_mesh_fast_ortho_metrology_performance(tmp_path: Path):
    """Benchmark our vectorized ortho rasterizer on a dense 30,000+ triangle mesh."""
    import time

    mat_rgb, layout = render_mat_png("standard", dpi=200)
    border_mm = layout["outer_border_mm"]
    half = border_mm / 2.0

    # 125x125 grid => ~30,752 triangles on the mat plane (realistic RealityKit density!)
    grid_n = 125
    xs = np.linspace(-half, half, grid_n)
    ys = np.linspace(-half, half, grid_n)
    gx, gy = np.meshgrid(xs, ys)
    mat_verts = np.column_stack([gx.ravel(), gy.ravel(), np.zeros(grid_n * grid_n)])
    mat_uvs = np.column_stack([(gx.ravel() + half) / border_mm, (gy.ravel() + half) / border_mm])

    idx_grid = np.arange(grid_n * grid_n).reshape(grid_n, grid_n)
    v0 = idx_grid[:-1, :-1].ravel()
    v1 = idx_grid[:-1, 1:].ravel()
    v2 = idx_grid[1:, :-1].ravel()
    v3 = idx_grid[1:, 1:].ravel()
    mat_faces = np.vstack([
        np.column_stack([v0, v1, v3]),
        np.column_stack([v0, v3, v2]),
    ])

    part_box = trimesh.creation.box(extents=[35.0, 24.0, 14.0])
    part_box.vertices[:, 2] += 7.0
    part_uvs = np.full((len(part_box.vertices), 2), 0.5)

    all_verts = np.vstack([mat_verts, part_box.vertices]) * 0.0052
    all_uvs = np.vstack([mat_uvs, part_uvs])
    all_faces = np.vstack([mat_faces, part_box.faces + len(mat_verts)])

    vis = trimesh.visual.TextureVisuals(uv=all_uvs, material=trimesh.visual.material.SimpleMaterial(image=Image.fromarray(mat_rgb)))
    raw_dir = tmp_path / "dense_obj"
    raw_dir.mkdir()
    trimesh.Trimesh(vertices=all_verts, faces=all_faces, visual=vis, process=False).export(raw_dir / "baked_mesh.obj")

    t0 = time.perf_counter()
    report = calibrate_and_export_mesh(raw_dir, tmp_path / "dense_out", preset_name="standard")
    elapsed = time.perf_counter() - t0

    assert report["calibrated"] is True
    assert report["markers_detected_on_mesh"] >= 18
    assert report["rms_error_mm"] < 0.35
    assert abs(report["dimensions_mm"]["x"] - 35.0) < 0.6
    assert abs(report["dimensions_mm"]["z"] - 14.0) < 0.6
    assert elapsed < 3.0, f"Dense 30k-triangle metrology too slow: {elapsed:.2f}s"


def test_esp32_motorized_rig_autoscan_360_state_machine():
    """Verify ESP32 rig connection, jogging, and multi-ring automated 360° scan orchestration."""
    import shutil
    import time
    from backend.server import SCANS_DIR

    with TestClient(app) as client:
        sess = client.post(
            "/api/sessions",
            json={"name": "AutoRig Part", "mat_preset": "standard", "capture_mode": "single"},
        ).json()
        sid = sess["id"]

        try:
            # Connect built-in ESP32 simulator
            r_conn = client.post("/api/rig/connect", json={"url": "mock://simulator"})
            assert r_conn.status_code == 200
            assert r_conn.json()["connected"] is True

            # Manual jog turntable & elevation arm
            r_jog = client.post("/api/rig/jog", json={"turntable_deg": 45.0, "arm_deg": 35.0})
            assert r_jog.status_code == 200
            assert r_jog.json()["turntable_deg"] == 45.0
            assert r_jog.json()["arm_deg"] == 35.0

            # Launch a fast 2-ring x 6-shot automated 360° dry-run scan
            r_start = client.post(
                f"/api/sessions/{sid}/auto-scan/start",
                json={
                    "elevation_angles": [20, 50],
                    "shots_per_ring": 6,
                    "settle_ms": 10,
                    "auto_reconstruct": False,
                    "dry_run": True,
                },
            )
            assert r_start.status_code == 200
            assert r_start.json()["total_shots"] == 12

            # Poll session until simulated 12-position multi-angle scan finishes cleanly
            final_auto = None
            for _ in range(40):
                st = client.get(f"/api/sessions/{sid}").json()
                final_auto = st.get("auto_scan")
                if final_auto and final_auto["status"] in ("completed", "failed"):
                    break
                time.sleep(0.1)

            assert final_auto is not None
            assert final_auto["status"] == "completed"
            assert final_auto["completed_shots"] == 12
            assert final_auto["ring_index"] == 2
            # Verify rig homed cleanly after finishing
            rig_st = client.get("/api/rig/status").json()
            assert rig_st["turntable_deg"] == 0.0
            assert rig_st["arm_deg"] == 20.0
        finally:
            client.post("/api/rig/disconnect")
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_concurrent_uploads_sanitization_cleanup_and_handoff(tmp_path: Path):
    """Verify per-session lock prevents lost concurrent 1-phone burst/focus-stack uploads,
    legacy role values normalize to single, pair_id traversal is sanitized, frame delete cleans
    thumb+depth, duplicate reconstruct returns 409, and pipeline_handoff exposes best STL + sharpest photos.
    """
    import asyncio
    import io
    import shutil
    import httpx
    from backend.mesh_metrology import _find_obj_in_dir
    from backend.server import SCANS_DIR, hub

    # 1. Verify _find_obj_in_dir finds COLMAP .ply outputs as well as .obj
    ply_dir = tmp_path / "colmap_out"
    ply_dir.mkdir()
    (ply_dir / "colmap_mesh.ply").write_text("ply\n")
    assert _find_obj_in_dir(ply_dir) == ply_dir / "colmap_mesh.ply"

    img = np.full((120, 160, 3), 128, dtype=np.uint8)
    img[::8, :] = 220
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, format="JPEG", quality=90)
    jpg_bytes = buf.getvalue()

    async def _run_concurrent_uploads(sid: str):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            async def _one(idx: int):
                pid = f"../../bad_shot_{idx}" if idx == 0 else f"shot_{idx:03d}"
                # Also verify legacy role strings normalize cleanly to "single"
                role = "single" if idx % 2 == 0 else "legacy_role"
                files = {"file": (f"shot_{idx}.jpg", jpg_bytes, "image/jpeg")}
                data = {"camera_role": role, "pair_id": pid, "device_name": "iPhone Pro"}
                if idx == 0:
                    files["depth_file"] = ("d.bin", b"\x00" * 16, "application/octet-stream")
                    data["depth_meta"] = '{"width": 2, "height": 2}'
                return await ac.post(f"/api/sessions/{sid}/upload", files=files, data=data)

            return await asyncio.gather(*(_one(i) for i in range(6)))

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"name": "Concurrency Test Part", "mat_preset": "standard"}).json()
        sid = sess["id"]

        try:
            # 2. Fire 6 concurrent async uploads on one event loop (simulating rapid 1-phone burst)
            responses = asyncio.run(_run_concurrent_uploads(sid))
            assert all(r.status_code == 200 for r in responses)
            state = client.get(f"/api/sessions/{sid}").json()
            assert len(state["frames"]) == 6, f"Expected 6 persisted frames, got {len(state['frames'])}"
            assert all(f["camera_role"] == "single" for f in state["frames"])

            # Sanitized pair_id must not contain path traversal characters
            f0 = next(f for f in state["frames"] if f["has_native_depth"])
            assert ".." not in f0["filename"] and "/" not in f0["filename"]
            assert f0["pair_id"] == "bad_shot_0"

            # 3. Deleting a frame removes frame file, thumbnail, and depth sidecars cleanly
            stem0 = Path(f0["filename"]).stem
            assert (SCANS_DIR / sid / "thumbs" / f"{stem0}.jpg").exists()
            assert (SCANS_DIR / sid / "frames" / f"{stem0}_depth.bin").exists()
            assert (SCANS_DIR / sid / "frames" / f"{stem0}_depth.json").exists()

            del_res = client.delete(f"/api/sessions/{sid}/frames/{f0['id']}")
            assert del_res.status_code == 200 and del_res.json()["remaining"] == 5
            assert not (SCANS_DIR / sid / "frames" / f0["filename"]).exists()
            assert not (SCANS_DIR / sid / "thumbs" / f"{stem0}.jpg").exists()
            assert not (SCANS_DIR / sid / "frames" / f"{stem0}_depth.bin").exists()
            assert not (SCANS_DIR / sid / "frames" / f"{stem0}_depth.json").exists()

            # 4. Duplicate reconstruct while a job is running returns HTTP 409
            hub.active_jobs[sid] = {"status": "running", "stage": "photogrammetry", "progress": 0.5, "log": []}
            try:
                r_dup = client.post(f"/api/sessions/{sid}/reconstruct", json={"detail": "preview"})
                assert r_dup.status_code == 409
            finally:
                hub.active_jobs.pop(sid, None)

            # 5. Pipeline handoff exposes best STL priority + sharpest reference photos
            out_dir = SCANS_DIR / sid / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "calibrated_part_mm.stl").write_bytes(b"solid test\nendsolid test\n")
            h1 = client.get(f"/api/sessions/{sid}/handoff").json()
            assert h1["ready"] is True
            assert h1["best_stl"]["filename"] == "calibrated_part_mm.stl"
            assert h1["reference_photo_count"] == 5

            (out_dir / "print_ready_cad_mm.stl").write_bytes(b"solid cad\nendsolid cad\n")
            h2 = client.get(f"/api/sessions/{sid}/handoff").json()
            assert h2["best_stl"]["filename"] == "print_ready_cad_mm.stl"
            assert h2["best_stl"]["source"] == "cad_cleanup"

            # 6. Mounted /api/extensions router responds cleanly on main FastAPI app
            ext_res = client.get("/api/extensions")
            assert ext_res.status_code == 200
            ext_data = ext_res.json()
            assert "extensions" in ext_data
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def _parse_bambu_multicolor_3mf(raw_3mf: bytes) -> tuple[dict[str, trimesh.Trimesh], dict, str]:
    """Parse a Bambu Studio Production Extension multi-color `.3mf` into meshes + project/model metadata."""
    import io
    import json
    import xml.etree.ElementTree as ET
    import zipfile

    with zipfile.ZipFile(io.BytesIO(raw_3mf), "r") as zf:
        names = set(zf.namelist())
        assert {
            "[Content_Types].xml",
            "_rels/.rels",
            "3D/3dmodel.model",
            "3D/_rels/3dmodel.model.rels",
            "3D/Objects/object_1.model",
            "Metadata/model_settings.config",
            "Metadata/project_settings.config",
        } <= names
        obj_xml = zf.read("3D/Objects/object_1.model")
        settings_xml = zf.read("Metadata/model_settings.config").decode("utf-8")
        proj_cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))

    # Verify Bambu Studio Slot 1 (Matte White #F4F4F2) + Slot 2 (Matte Black #141414) pre-set colors & extruders
    assert proj_cfg["filament_colour"] == ["#F4F4F2", "#141414"]
    assert proj_cfg["filament_type"] == ["PLA", "PLA"]
    assert 'key="extruder" value="1"' in settings_xml
    assert 'key="extruder" value="2"' in settings_xml

    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    root = ET.fromstring(obj_xml)
    meshes: dict[str, trimesh.Trimesh] = {}
    for obj in root.findall(".//m:resources/m:object", ns):
        mesh_el = obj.find("m:mesh", ns)
        if mesh_el is None:
            continue
        verts = np.array(
            [
                [float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])]
                for v in mesh_el.findall("m:vertices/m:vertex", ns)
            ],
            dtype=np.float64,
        )
        faces = np.array(
            [
                [int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"])]
                for t in mesh_el.findall("m:triangles/m:triangle", ns)
            ],
            dtype=np.int64,
        )
        meshes[obj.attrib["name"]] = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    return meshes, proj_cfg, settings_xml


def test_multicolor_aruco_calibration_mat_3mf_watertight_and_aruco_verified(tmp_path: Path, monkeypatch):
    """Multi-color .3mf calibration plate must have disjoint watertight White+Black bodies,
    pre-set Bambu Studio colors + extruder metadata, and detect all 20/20 un-mirrored ArUco markers when flipped face-up."""
    import pytest

    from backend import server as server_mod
    from backend.calibration_mat import (
        build_multicolor_calibration_mat_3mf,
        compute_mat_layout,
        get_aruco_dictionary,
    )

    monkeypatch.setattr(
        server_mod,
        "launch_3mf_in_slicer",
        lambda path, slicer_id="auto": {"ok": True, "launched": False, "slicer": "Bambu Studio", "filename": Path(path).name},
    )

    raw_3mf = build_multicolor_calibration_mat_3mf("standard")
    assert len(raw_3mf) > 10_000
    meshes, _, _ = _parse_bambu_multicolor_3mf(raw_3mf)

    assert "Matte_White_Base" in meshes and "Matte_Black_ArUco_Inlay" in meshes
    white_m = meshes["Matte_White_Base"]
    black_m = meshes["Matte_Black_ArUco_Inlay"]
    assert white_m.is_watertight is True
    assert black_m.is_watertight is True
    assert white_m.extents[0] == pytest.approx(184.0, abs=0.2)
    assert white_m.extents[1] == pytest.approx(184.0, abs=0.2)
    assert white_m.extents[2] == pytest.approx(2.0, abs=0.05)
    assert black_m.bounds[0][2] == pytest.approx(0.0, abs=0.02)
    assert black_m.bounds[1][2] == pytest.approx(0.6, abs=0.02)

    # Flip printed face-down Black inlay 180° around X (exactly as user lays it face-up on platter)
    # and rasterize its Z=0 scanning surface to verify all 20/20 ArUco IDs + millimeter coordinates!
    outer_mm = 184.0
    pad_mm = 10.0
    span_mm = outer_mm + 2.0 * pad_mm
    res = 1200
    img = np.full((res, res), 245, dtype=np.uint8)
    f_verts = black_m.vertices[black_m.faces]
    bottom_mask = np.max(np.abs(f_verts[:, :, 2]), axis=1) < 0.05
    bot_tris = f_verts[bottom_mask]
    assert len(bot_tris) > 100
    for tri in bot_tris:
        x_up = tri[:, 0]
        y_up = -tri[:, 1]
        px = np.round((x_up + span_mm / 2.0) / span_mm * (res - 1)).astype(np.int32)
        py = np.round((span_mm / 2.0 - y_up) / span_mm * (res - 1)).astype(np.int32)
        cv2.fillConvexPoly(img, np.stack([px, py], axis=-1), 15)

    layout = compute_mat_layout("standard", printer_scale_factor=1.0)
    detector = cv2.aruco.ArucoDetector(get_aruco_dictionary(layout["dictionary"]), cv2.aruco.DetectorParameters())
    corners, ids, _ = detector.detectMarkers(img)
    assert ids is not None and len(ids) == 20
    detected_ids = {int(i) for i in ids.reshape(-1)}
    assert detected_ids == set(range(20))

    max_err_mm = 0.0
    for c_arr, mid_val in zip(corners, ids.reshape(-1), strict=True):
        expected = np.asarray(layout["markers"][str(int(mid_val))]["corners_mm"], dtype=np.float64)[:, :2]
        c2d = c_arr.reshape(4, 2)
        got_x = -span_mm / 2.0 + (c2d[:, 0] / (res - 1)) * span_mm
        got_y = span_mm / 2.0 - (c2d[:, 1] / (res - 1)) * span_mm
        got = np.column_stack([got_x, got_y])
        err = float(np.max(np.linalg.norm(got - expected, axis=1)))
        max_err_mm = max(max_err_mm, err)
    assert max_err_mm < 0.35, f"Multi-color .3mf ArUco corner error too high: {max_err_mm:.3f} mm"

    # Verify REST API endpoints (download standard/macro, reject xl_450, open-in-slicer)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        r_std = client.get("/api/calibration-mat/3mf?preset=standard")
        assert r_std.status_code == 200
        assert r_std.headers["content-type"].startswith("model/3mf")
        assert len(r_std.content) > 10_000

        r_mac = client.get("/api/calibration-mat/3mf?preset=macro")
        assert r_mac.status_code == 200

        r_xl_bad = client.get("/api/calibration-mat/3mf?preset=xl_450")
        assert r_xl_bad.status_code == 400

        r_open = client.post("/api/calibration-mat/open-in-slicer", json={"preset": "standard"})
        assert r_open.status_code == 200
        assert r_open.json()["ok"] is True
        assert r_open.json()["filename"] == "orbitscan_mat_standard_multicolor.3mf"


def test_builtin_multicolor_aruco_platters_xl_compact_and_lazy_susan(monkeypatch):
    """Built-in multi-color ArUco platters (XL Wedges 1..8, Compact 202mm, Lazy Susan 202mm)
    must be watertight, pre-colored for Bambu Studio, detect all ArUco markers at exact mm corners,
    auto-recognize XL IDs 100..123 without breaking paper mats, and serve via REST API."""
    import io
    import zipfile

    from backend import server as server_mod
    from backend.calibration_mat import (
        _build_xl_wedge_inlay_manifolds,
        _manifold_to_verts_faces,
        build_multicolor_calibration_mat_3mf,
        compute_mat_layout,
        compute_xl_platter_layout,
        get_aruco_dictionary,
        select_matching_layout,
    )
    from cad.autorig_xl.generate_autorig_xl import XL_PARAMS, build_xl_platter_rim_wedge

    monkeypatch.setattr(
        server_mod,
        "launch_3mf_in_slicer",
        lambda path, slicer_id="auto": {"ok": True, "launched": False, "slicer": "Bambu Studio", "filename": Path(path).name},
    )

    # 1. Compact & Lazy Susan built-in 202mm platters: watertight + Bambu colors + 20/20 ArUco
    std_layout = compute_mat_layout("standard")
    det = cv2.aruco.ArucoDetector(get_aruco_dictionary("DICT_5X5_250"), cv2.aruco.DetectorParameters())
    for preset in ("compact_platter", "lazy_susan_platter"):
        meshes, _, _ = _parse_bambu_multicolor_3mf(build_multicolor_calibration_mat_3mf(preset))
        assert meshes["Matte_White_Base"].is_watertight is True
        assert meshes["Matte_Black_ArUco_Inlay"].is_watertight is True
        b_m = meshes["Matte_Black_ArUco_Inlay"]
        f_verts = b_m.vertices[b_m.faces]
        bot_tris = f_verts[np.max(np.abs(f_verts[:, :, 2]), axis=1) < 0.05]
        img = np.full((1200, 1200), 245, dtype=np.uint8)
        span_mm = 220.0
        for tri in bot_tris:
            px = np.round((tri[:, 0] + span_mm / 2.0) / span_mm * 1199).astype(np.int32)
            py = np.round((span_mm / 2.0 + tri[:, 1]) / span_mm * 1199).astype(np.int32)
            cv2.fillConvexPoly(img, np.stack([px, py], axis=-1), 15)
        _, ids, _ = det.detectMarkers(img)
        assert ids is not None and {int(i) for i in ids.reshape(-1)} == set(range(20)), preset

    # 2. XL Platter Wedge 1 & 8 `.3mf` watertight + Bambu pre-colored + full 8-wedge assembled 24/24 ArUco (IDs 100..123)
    for w_check in (1, 8):
        meshes, _, _ = _parse_bambu_multicolor_3mf(build_multicolor_calibration_mat_3mf("xl_platter", plate=w_check))
        assert meshes["Matte_White_Base"].is_watertight is True
        assert meshes["Matte_Black_ArUco_Inlay"].is_watertight is True

    wedge_asm, _ = build_xl_platter_rim_wedge(include_aruco_ring_vgroove=False)
    z_top = float(XL_PARAMS["platter_top_z"])
    res = 2000
    half_mm = 270.0
    xl_img = np.full((res, res), 245, dtype=np.uint8)
    for w in range(1, 9):
        black_raw, _ = _build_xl_wedge_inlay_manifolds(w, z_top=z_top, inlay_depth=0.6)
        black_asm = (black_raw ^ wedge_asm).rotate([0.0, 0.0, 90.0 - (w - 1) * 45.0])
        verts, faces = _manifold_to_verts_faces(black_asm)
        top_f = faces[np.all(verts[faces, 2] >= z_top - 0.05, axis=1)]
        for tri in top_f:
            pts = verts[tri, :2]
            px = np.round((pts[:, 0] + half_mm) / (2 * half_mm) * (res - 1)).astype(np.int32)
            py = np.round((half_mm - pts[:, 1]) / (2 * half_mm) * (res - 1)).astype(np.int32)
            cv2.fillConvexPoly(xl_img, np.stack([px, py], axis=1), 15)
    corners, ids, _ = det.detectMarkers(xl_img)
    assert ids is not None and {int(i) for i in ids.reshape(-1)} == set(range(100, 124))
    xl_layout = compute_xl_platter_layout()
    max_xl_err = 0.0
    for c_arr, mid_val in zip(corners, ids.reshape(-1), strict=True):
        expected = np.asarray(xl_layout["markers"][str(int(mid_val))]["corners_mm"], dtype=np.float64)[:, :2]
        c2d = c_arr.reshape(4, 2)
        got = np.column_stack([
            -half_mm + (c2d[:, 0] / (res - 1)) * 2 * half_mm,
            half_mm - (c2d[:, 1] / (res - 1)) * 2 * half_mm,
        ])
        max_xl_err = max(max_xl_err, float(np.max(np.linalg.norm(got - expected, axis=1))))
    assert max_xl_err < 0.35, f"XL platter ArUco corner error too high: {max_xl_err:.3f} mm"

    # 3. Layout auto-selection keeps paper xl_450 (IDs 0..23) intact AND switches cleanly on XL platter (IDs 100..123)
    paper_xl = compute_mat_layout("xl_450")
    assert select_matching_layout(paper_xl, [0, 1, 2, 3])["preset"]["name"] == "xl_450"
    assert select_matching_layout(paper_xl, [100, 101, 102, 103])["preset"]["name"] == "xl_450_platter"
    assert select_matching_layout(std_layout, [100, 105, 110])["preset"]["name"] == "xl_450_platter"

    # 4. REST API endpoints for built-in platters + XL wedge zip + slicer launch
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        r_cmp = client.get("/api/calibration-mat/3mf?preset=compact_platter")
        assert r_cmp.status_code == 200 and r_cmp.headers["content-type"].startswith("model/3mf")
        r_ls = client.get("/api/calibration-mat/3mf?preset=lazy_susan_platter")
        assert r_ls.status_code == 200 and r_ls.headers["content-type"].startswith("model/3mf")
        r_xl1 = client.get("/api/calibration-mat/3mf?preset=xl_platter&plate=1")
        assert r_xl1.status_code == 200 and r_xl1.headers["content-type"].startswith("model/3mf")
        r_xl_bad_plate = client.get("/api/calibration-mat/3mf?preset=xl_platter&plate=9")
        assert r_xl_bad_plate.status_code == 400
        r_xl_zip = client.get("/api/calibration-mat/3mf?preset=xl_platter&plate=all")
        assert r_xl_zip.status_code == 200 and r_xl_zip.headers["content-type"].startswith("application/zip")
        with zipfile.ZipFile(io.BytesIO(r_xl_zip.content), "r") as zf:
            znames = set(zf.namelist())
            assert "XL_MULTICOLOR_PLATTER_README.md" in znames
            for w in range(1, 9):
                assert f"orbitscan_xl_platter_wedge_{w}_multicolor.3mf" in znames
        r_open_xl = client.post("/api/calibration-mat/open-in-slicer", json={"preset": "xl_platter", "plate": 3})
        assert r_open_xl.status_code == 200
        assert r_open_xl.json()["filename"] == "orbitscan_xl_platter_wedge_3_multicolor.3mf"


def test_print_kit_multicolor_platter_toggle_replaces_single_color_platters_without_duplicates(monkeypatch):
    """Toggling multicolor_platter=true must remove single-color platter/wedges from kit plates & zip
    and replace them 1-for-1 with pre-colored Bambu Studio .3mf plates so users never print duplicates."""
    import io
    import zipfile

    from backend import print_kits as pk_mod

    monkeypatch.setattr(
        pk_mod,
        "launch_3mf_in_slicer",
        lambda path, slicer_id="auto": {"ok": True, "launched": False, "slicer": "Bambu Studio", "filename": Path(path).name},
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        off_data = client.get("/api/printers/kits?printer_id=bambu_h2d_h2c&multicolor_platter=false").json()
        off_by_id = {k["id"]: k for k in off_data["kits"]}
        xl_off_parts = [pt["filename"] for pl in off_by_id["xl_manual_zero_hw"]["plates"] for pt in pl["parts"]]
        cmp_off_parts = [pt["filename"] for pl in off_by_id["compact_manual_zero_hw"]["plates"] for pt in pl["parts"]]
        assert "02b_xl_platter_rim_wedge_x8.stl" in xl_off_parts
        assert "02_geared_platter.stl" in cmp_off_parts
        assert not any(pl.get("multicolor") for pl in off_by_id["xl_manual_zero_hw"]["plates"])
        assert not any(pl.get("multicolor") for pl in off_by_id["compact_manual_zero_hw"]["plates"])

        # 2. Multi-color toggle (ON): single-color platters/wedges GONE, pre-colored plates swapped in 1-for-1
        on_data = client.get("/api/printers/kits?printer_id=bambu_h2d_h2c&multicolor_platter=true").json()
        on_by_id = {k["id"]: k for k in on_data["kits"]}

        xl_on = on_by_id["xl_manual_zero_hw"]
        xl_on_parts = [pt["filename"] for pl in xl_on["plates"] for pt in pl["parts"]]
        assert "02b_xl_platter_rim_wedge_x8.stl" not in xl_on_parts
        assert "02a_xl_platter_hub_82t.stl" in xl_on_parts  # hub stays!
        xl_mc_plates = [pl for pl in xl_on["plates"] if pl.get("multicolor")]
        assert len(xl_mc_plates) == 8

        cmp_on = on_by_id["compact_manual_zero_hw"]
        cmp_on_parts = [pt["filename"] for pl in cmp_on["plates"] for pt in pl["parts"]]
        assert "02_geared_platter.stl" not in cmp_on_parts
        cmp_mc_plates = [pl for pl in cmp_on["plates"] if pl.get("multicolor")]
        assert len(cmp_mc_plates) == 1

        # Upgrade kits have no platters and stay unaffected
        assert on_by_id["xl_upgrade"]["supports_multicolor_platter"] is False
        assert on_by_id["compact_upgrade"]["supports_multicolor_platter"] is False

        # 3. Downloading a swapped multi-color kit plate returns valid pre-colored Bambu .3mf
        r_xl_mc = client.get(
            f"/api/printers/kits/xl_manual_zero_hw/plate/{xl_mc_plates[0]['plate']}.3mf?printer_id=bambu_h2d_h2c&multicolor_platter=true"
        )
        assert r_xl_mc.status_code == 200
        meshes, _, _ = _parse_bambu_multicolor_3mf(r_xl_mc.content)
        assert meshes["Matte_White_Base"].is_watertight and meshes["Matte_Black_ArUco_Inlay"].is_watertight

        r_cmp_mc = client.get(
            f"/api/printers/kits/compact_manual_zero_hw/plate/{cmp_mc_plates[0]['plate']}.3mf?printer_id=bambu_h2d_h2c&multicolor_platter=true"
        )
        assert r_cmp_mc.status_code == 200
        meshes_c, _, _ = _parse_bambu_multicolor_3mf(r_cmp_mc.content)
        assert meshes_c["Matte_White_Base"].is_watertight and meshes_c["Matte_Black_ArUco_Inlay"].is_watertight

        # 4. Whole-kit .zip with multicolor_platter=true omits replaced single-color STL and includes multi-color plate .3mf
        r_zip = client.get("/api/printers/kits/compact_manual_zero_hw/download?printer_id=bambu_h2d_h2c&multicolor_platter=true")
        assert r_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            znames = zf.namelist()
            assert not any("02_geared_platter.stl" in n for n in znames)
            assert any("compact_multicolor_platter.3mf" in n for n in znames)

        # 5. Open-in-slicer passes multicolor_platter=true cleanly
        r_open = client.post(
            "/api/printers/kits/xl_manual_zero_hw/open-in-slicer",
            json={"plate": xl_mc_plates[0]["plate"], "printer_id": "bambu_h2d_h2c", "multicolor_platter": True},
        )
        assert r_open.status_code == 200
        assert "xl_multicolor_wedge_1_of_8.3mf" in r_open.json()["filename"]




