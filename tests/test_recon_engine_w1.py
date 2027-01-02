# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Project HyperMesh Wave 1 (Track 1D: recon_engine, streaming, live-mesh, ABI v2)."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import types
from typing import Any, Dict, List

import numpy as np
from PIL import Image
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import server
from backend.auth_matrix import TIER_PAIRED_DEVICE, audit_app_route_coverage, resolve_route_policy
from backend.lens_calibration import preprocess_frame_single_pass
from backend.mesh_preview import OSMB_HEADER_STRUCT, OSMB_MAGIC
from backend.recon_engine import (
    DEFAULT_PRESET_ID,
    CapturePrestageManager,
    EngineCapabilities,
    LiveMeshBroadcaster,
    LiveMeshMeta,
    get_host_resources,
    list_recon_presets,
    parse_engine_capabilities,
    recommended_prestage_workers,
    resolve_recon_preset,
    stage_frame_for_recon,
    write_live_mesh_osmb,
)
from backend.vision_pipeline import detect_mat_pose


def test_curated_presets_and_api_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    presets = list_recon_presets()
    ids = [p["id"] for p in presets]
    assert ids == ["draft_15s", "cad_precision", "extreme_multi", "dual_flip", "macro_close_2x"]
    assert DEFAULT_PRESET_ID == "cad_precision"
    assert resolve_recon_preset(None).id == "cad_precision"
    assert resolve_recon_preset("unknown").id == "cad_precision"
    assert resolve_recon_preset("draft_15s").max_polys == 50_000
    assert all(p["cad_fast"] is False for p in presets)
    assert resolve_recon_preset("cad_precision").cad_fast is False
    assert resolve_recon_preset("dual_flip").dual_pass is True

    with TestClient(server.app) as client:
        r = client.get("/api/recon/presets")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["default"] == "cad_precision"
        assert [p["id"] for p in body["presets"]] == ids


def test_auth_matrix_100_percent_coverage_with_new_routes() -> None:
    total, missing, orphans = audit_app_route_coverage(server.app)
    assert total >= 120
    assert missing == [], f"Missing auth_matrix entries: {missing}"
    assert orphans == [], f"Orphan auth_matrix entries: {orphans}"

    for method, path in (
        ("GET", "/api/sessions/scan_123/live-mesh"),
        ("POST", "/api/rig/calibrate"),
        ("GET", "/api/recon/presets"),
    ):
        pol = resolve_route_policy(path, method)
        assert pol is not None, f"Unmatched route {method} {path}"
        assert pol.tier == TIER_PAIRED_DEVICE


def test_cpu_mode_balanced_default_nice_wrapping_ram_guards_and_host_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_RECON_CPU_MODE", raising=False)
    monkeypatch.delenv("ORBITSCAN_RECON_MAX_IMAGE_DIM", raising=False)

    # Default cpu_mode stays "balanced" to protect 16 GB RackMac server
    assert server._normalize_recon_cpu_mode(None) == "balanced"
    assert server._normalize_recon_cpu_mode("unknown-mode") == "balanced"
    assert server._normalize_recon_cpu_mode("eco") == "eco"
    assert server._normalize_recon_cpu_mode("max") == "max"

    # Env override still wins when explicit arg is None
    monkeypatch.setenv("ORBITSCAN_RECON_CPU_MODE", "eco")
    assert server._normalize_recon_cpu_mode(None) == "eco"
    assert server._normalize_recon_cpu_mode("max") == "max"
    monkeypatch.delenv("ORBITSCAN_RECON_CPU_MODE", raising=False)

    # Subprocess wrapping: balanced -> nice -n 10 (no taskpolicy -c utility choke), eco -> taskpolicy -b + nice -n 15, max -> unwrapped
    base_cmd = ["/bin/echo", "hi"]
    bal_wrapped = server._wrap_recon_subprocess_cmd(base_cmd, cpu_mode="balanced")
    assert "-c" not in bal_wrapped and "utility" not in bal_wrapped
    assert any("nice" in part for part in bal_wrapped) and "10" in bal_wrapped
    eco_wrapped = server._wrap_recon_subprocess_cmd(base_cmd, cpu_mode="eco")
    assert "15" in eco_wrapped
    if sys.platform == "darwin":
        assert "-b" in eco_wrapped
    assert server._wrap_recon_subprocess_cmd(base_cmd, cpu_mode="max") == base_cmd

    # Restored RealityKit _RECON_DEFAULT_MAX_IMAGE_DIM (4032/3024) + env override
    assert server._resolve_recon_max_image_dim("preview") == 1600
    assert server._resolve_recon_max_image_dim("reduced") == 3024
    assert server._resolve_recon_max_image_dim("medium") == 3024
    assert server._resolve_recon_max_image_dim("full") == 4032
    assert server._resolve_recon_max_image_dim("raw") == 0
    assert server._resolve_recon_max_image_dim("unknown_detail") == 4032

    monkeypatch.setenv("ORBITSCAN_RECON_MAX_IMAGE_DIM", "1024")
    assert server._resolve_recon_max_image_dim("full") == 1024

    # RAM-aware pre-staging worker caps (<= 2 on <= 16 GB RackMac, <= 4 on >= 24 GB)
    assert recommended_prestage_workers(host_ram_gb=16.0) <= 2
    assert recommended_prestage_workers(host_ram_gb=8.0) <= 2
    assert recommended_prestage_workers(host_ram_gb=24.0) <= 4

    # Low-RAM deferral guard: skips background pre-staging when available RAM < 3.0 GB
    mgr = CapturePrestageManager(
        max_workers=2,
        min_available_ram_gb=3.0,
        ram_probe_fn=lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 2048.0},
    )
    dummy_img = tmp_path / "f1.jpg"
    dummy_img.write_bytes(b"x")
    assert mgr.schedule_frame("s1", dummy_img, tmp_path / "recon_input") is None
    assert mgr.deferred_low_ram_count == 1

    # Zero-subprocess host_resources helper + /api/system exposure
    res_local = get_host_resources()
    for key in ("load_avg_1m", "load_avg_5m", "load_avg_15m", "ram_total_mb", "ram_available_mb", "ram_used_mb"):
        assert key in res_local
    with TestClient(server.app) as client:
        sys_resp = client.get("/api/system")
        assert sys_resp.status_code == 200
        hr = sys_resp.json().get("host_resources")
        assert isinstance(hr, dict)
        assert hr["ram_total_mb"] > 0
        assert "load_avg_1m" in hr and "ram_available_mb" in hr and "ram_used_mb" in hr


def test_single_pass_undistort_resize_clahe_and_skip_clahe_aruco_fallback(tmp_path: Path) -> None:
    # Create a dim 800x600 test image
    src = tmp_path / "shot_001.jpg"
    arr = np.full((600, 800, 3), 38, dtype=np.uint8)
    arr[150:450, 200:600, :] = 62
    Image.fromarray(arr).save(src, format="JPEG", quality=92)

    # Fake depth sidecar to confirm sidecar staging + EXIF orientation handling
    (tmp_path / "shot_001_depth.bin").write_bytes(b"\x00" * 16)
    (tmp_path / "shot_001_depth.json").write_text(json.dumps({"width": 4, "height": 1}), encoding="utf-8")

    # Identity lens profile matching 800x600
    profile = {
        "image_width": 800,
        "image_height": 600,
        "K": [[600.0, 0.0, 400.0], [0.0, 600.0, 300.0], [0.0, 0.0, 1.0]],
        "dist_coeffs": [0.0, 0.0, 0.0, 0.0, 0.0],
    }
    out_single = tmp_path / "fused.jpg"
    info = preprocess_frame_single_pass(
        src,
        out_single,
        lens_profile=profile,
        max_dim=400,
        enhance_low_light=True,
    )
    assert info["did_undistort"] is True
    assert info["did_resize"] is True
    assert info["did_enhance"] is True
    assert info["width"] == 400
    assert info["height"] == 300
    assert out_single.is_file()

    # stage_frame_for_recon runs once and caches on second call
    stage_dir = tmp_path / "recon_input"
    st1 = stage_frame_for_recon(
        src,
        stage_dir,
        lens_profile=profile,
        max_dim=400,
        enhance_low_light=True,
        frame_maybe_dim=True,
    )
    assert st1["skipped_already_staged"] is False
    assert st1["depth_staged"] is True
    assert (stage_dir / "shot_001_depth.bin").is_file()
    st2 = stage_frame_for_recon(
        src,
        stage_dir,
        lens_profile=profile,
        max_dim=400,
        enhance_low_light=True,
        frame_maybe_dim=True,
    )
    assert st2["skipped_already_staged"] is True

    # Verify enable_clahe_fallback=False avoids calling CLAHE on blank/no-mat image
    K = np.array([[600.0, 0.0, 400.0], [0.0, 600.0, 300.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    pose = detect_mat_pose(arr, K, enable_clahe_fallback=False)
    assert pose["detected_markers"] == 0
    assert pose["pose_valid"] is False


def test_live_mesh_route_etag_gzip_404_symlink_and_coalesced_broadcaster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Live Mesh Test"}).json()["id"]

        # 404 before any live mesh is written
        r404 = client.get(f"/api/sessions/{sid}/live-mesh")
        assert r404.status_code == 404

        # Write atomic OSMB live mesh
        verts = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]], dtype=np.float32)
        faces = np.array([[0, 1, 2]], dtype=np.uint32)
        meta = write_live_mesh_osmb(
            tmp_path / sid,
            verts,
            faces,
            session_id=sid,
            seq=7,
            stage="carving",
            coverage_pct=62.5,
            frames_integrated=24,
        )
        assert meta.seq == 7
        assert meta.vertex_count == 3
        assert meta.face_count == 1

        # Request with gzip
        r_gz = client.get(f"/api/sessions/{sid}/live-mesh?seq=7", headers={"Accept-Encoding": "gzip"})
        assert r_gz.status_code == 200
        assert r_gz.headers["x-orbitscan-live-seq"] == "7"
        assert r_gz.headers["x-orbitscan-stage"] == "carving"
        assert r_gz.headers["x-orbitscan-coverage-pct"] == "62.5"
        etag = r_gz.headers["etag"]
        assert etag == f'"{meta.etag}"'
        raw = r_gz.content
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        magic, v_cnt, f_cnt, *_bounds = OSMB_HEADER_STRUCT.unpack_from(raw, 0)
        assert magic == OSMB_MAGIC
        assert v_cnt == 3
        assert f_cnt == 1

        # Conditional GET with matching ETag -> 304 Not Modified
        r304 = client.get(f"/api/sessions/{sid}/live-mesh", headers={"If-None-Match": etag})
        assert r304.status_code == 304

        # Non-gzip identity request -> raw OSMB binary
        r_raw = client.get(f"/api/sessions/{sid}/live-mesh", headers={"Accept-Encoding": "identity"})
        assert r_raw.status_code == 200
        assert "content-encoding" not in r_raw.headers
        assert r_raw.content[:4] == OSMB_MAGIC
        assert struct.unpack_from("<II", r_raw.content, 4) == (3, 1)

        # Symlink rejection -> 400
        gz_path = tmp_path / sid / "output" / ".live_mesh.osmb.gz"
        outside = tmp_path / "outside_secret.bin"
        outside.write_bytes(b"secret")
        gz_path.unlink()
        gz_path.symlink_to(outside)
        r_sym = client.get(f"/api/sessions/{sid}/live-mesh")
        assert r_sym.status_code == 400

    # Verify LiveMeshBroadcaster coalesces rapid emits to latest seq
    async def _check_coalesce() -> None:
        sent: List[Dict[str, Any]] = []

        async def _fake_broadcast(session_id: str, payload: Dict[str, Any]) -> None:
            sent.append(payload)

        bc = LiveMeshBroadcaster(_fake_broadcast, min_interval_s=0.02)
        for s_num in (1, 2, 3):
            bc.emit(
                LiveMeshMeta(
                    session_id="scan_a",
                    seq=s_num,
                    etag=f"e{s_num}",
                    vertex_count=10,
                    face_count=5,
                )
            )
        await bc.flush("scan_a")
        assert sent[-1]["seq"] == 3
        assert sent[-1]["type"] == "live_mesh_updated"
        assert sent[-1]["url"] == "/api/sessions/scan_a/live-mesh?seq=3"
        assert len(sent) <= 2

    asyncio.run(_check_coalesce())


def test_swift_binary_integrity_gate_soren_q3(tmp_path: Path) -> None:
    fake_root = tmp_path / "repo"
    bin_dir = fake_root / "swift-engine" / ".build" / "release"
    bin_dir.mkdir(parents=True)
    good_bin = bin_dir / "orbitscan-engine"
    good_bin.write_bytes(b"#!/bin/sh\nexit 0\n")

    # 1. No sidecar, non-symlink inside root -> allowed gracefully (tests/mock compat)
    assert server.verify_swift_engine_binary(good_bin, fake_root) == good_bin

    # 2. Matching sidecar SHA-256 -> allowed
    digest = hashlib.sha256(good_bin.read_bytes()).hexdigest()
    sidecar = bin_dir / "orbitscan-engine.build.json"
    sidecar.write_text(json.dumps({"binary_sha256": digest}), encoding="utf-8")
    assert server.verify_swift_engine_binary(good_bin, fake_root) == good_bin

    # 3. Mismatched SHA-256 -> hard-refused HTTP 503 with rebuild hint
    sidecar.write_text(json.dumps({"binary_sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(HTTPException) as exc_mismatch:
        server.verify_swift_engine_binary(good_bin, fake_root)
    assert exc_mismatch.value.status_code == 503
    assert "swift_engine_build.py --ensure" in exc_mismatch.value.detail

    # 4. Symlink binary -> hard-refused HTTP 503
    sym_bin = bin_dir / "sym-engine"
    sym_bin.symlink_to(good_bin)
    with pytest.raises(HTTPException) as exc_sym:
        server.verify_swift_engine_binary(sym_bin, fake_root)
    assert exc_sym.value.status_code == 503

    # 5. Binary outside ROOT_DIR -> hard-refused HTTP 503
    outside_bin = tmp_path / "evil-engine"
    outside_bin.write_bytes(b"#!/bin/sh\nexit 0\n")
    with pytest.raises(HTTPException) as exc_out:
        server.verify_swift_engine_binary(outside_bin, fake_root)
    assert exc_out.value.status_code == 503


def test_abi_v2_flag_gating_timings_and_metrology_pose_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    # Capabilities parser unit check
    caps_v1 = parse_engine_capabilities({"ready": True}, ready_fallback=True)
    assert caps_v1.abi == 1 and caps_v1.custom_detail_supported is False
    caps_v2 = parse_engine_capabilities({"ready": True, "abi": 2, "custom_detail_supported": True}, ready_fallback=True)
    assert caps_v2.abi == 2 and caps_v2.cad_fast_supported is True and caps_v2.export_poses_supported is True

    # Create a session with 6 dummy sharp frames + ArUco pose metadata
    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "ABI v2 Pipeline"}).json()["id"]
    sdir = tmp_path / sid
    frames_dir = sdir / "frames"
    frames = []
    for i in range(6):
        fp = frames_dir / f"f_{i:02d}.jpg"
        Image.fromarray(np.full((120, 160, 3), 140, dtype=np.uint8)).save(fp, format="JPEG")
        frames.append(
            {
                "id": f"f_{i:02d}",
                "filename": fp.name,
                "analysis": {
                    "verdict": "pass",
                    "quality": {"mean_luma": 140.0},
                    "pose": {"pose_valid": True, "detected_markers": 4, "T_mat_to_cam": np.eye(4).tolist()},
                },
            }
        )
    data = server._load_session(sid)
    data["frames"] = frames
    server._save_session(sid, data)

    # Fake executable engine script that echoes ABI v2 args & NDJSON timings, and creates obj/ + rk_poses.json
    args_log = tmp_path / "engine_args.json"
    fake_engine = tmp_path / "orbitscan-engine"
    fake_engine.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
if "--check" in args:
    print(json.dumps({{"ready": True, "abi": 2, "custom_detail_supported": True, "vision_masking": True}}))
    sys.exit(0)
pathlib.Path({str(args_log)!r}).write_text(json.dumps(args), encoding="utf-8")
out_dir = pathlib.Path(args[args.index("--output-dir") + 1])
(out_dir / "obj").mkdir(parents=True, exist_ok=True)
(out_dir / "obj" / "model.obj").write_text("v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n", encoding="utf-8")
if "--export-poses" in args:
    pathlib.Path(args[args.index("--export-poses") + 1]).write_text(json.dumps({{"poses": {{}}}}), encoding="utf-8")
print(json.dumps({{"event": "progress", "fraction": 0.5}}), flush=True)
print(json.dumps({{"event": "completed", "stage_timings_ms": {{"sfm": 120.5, "mesh": 240.0}}}}), flush=True)
""",
        encoding="utf-8",
    )
    os.chmod(fake_engine, 0o755)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_engine)
    server.hub._swift_caps_cache = None

    captured_cal: Dict[str, Any] = {}

    def _fake_calibrate(
        obj_dir: Path,
        out_dir: Path,
        *,
        preset_name: str = "standard",
        printer_scale_factor: float = 1.0,
        z_crop_mm: float = 0.45,
        detect_aruco_mat: bool = True,
        preserve_y_up: bool = False,
        rk_poses_path: Any = None,
        frame_aruco_poses: Any = None,
    ) -> Dict[str, Any]:
        captured_cal["rk_poses_path"] = rk_poses_path
        captured_cal["frame_aruco_poses"] = frame_aruco_poses
        out_dir.mkdir(parents=True, exist_ok=True)
        stl_fp = out_dir / "calibrated_model_mm.stl"
        stl_fp.write_bytes(b"solid m\nendsolid m\n")
        return {
            "calibrated": True,
            "dimensions_mm": {"x": 50.0, "y": 40.0, "z": 30.0},
            "outputs": {"stl": str(stl_fp)},
        }

    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_calibrate)

    async def _run_v2_then_v1() -> None:
        # 1. ABI v2 run passes --cad-fast, --max-polys, --checkpoint-dir, --export-poses + records timings
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="full",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=2048,
            detect_aruco_mat=True,
            cad_fast=True,
            max_polys=150_000,
            engine_capabilities=caps_v2,
        )
        seen_v2 = json.loads(args_log.read_text(encoding="utf-8"))
        assert "--cad-fast" in seen_v2
        assert "--max-polys" in seen_v2 and "150000" in seen_v2
        assert "--checkpoint-dir" in seen_v2
        assert "--export-poses" in seen_v2
        assert captured_cal["rk_poses_path"] is not None
        assert len(captured_cal["frame_aruco_poses"]) == 6

        saved = server._load_session(sid)
        timings = saved["reconstruction"]["timings"]
        assert set(timings.keys()) == {
            "t_stage_s",
            "t_recon_s",
            "t_post_s",
            "t_total_s",
            "engine_stage_timings_ms",
            "peak_rss_mb",
        }
        assert timings["engine_stage_timings_ms"]["sfm"] == 120.5
        assert timings["engine_stage_timings_ms"]["mesh"] == 240.0
        assert timings["t_total_s"] >= 0.0

        # 2. ABI v1 run MUST NOT pass any ABI v2 flags
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="full",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=2048,
            detect_aruco_mat=True,
            cad_fast=True,
            max_polys=150_000,
            engine_capabilities=EngineCapabilities(ready=True, abi=1),
        )
        seen_v1 = json.loads(args_log.read_text(encoding="utf-8"))
        assert "--cad-fast" not in seen_v1
        assert "--max-polys" not in seen_v1
        assert "--checkpoint-dir" not in seen_v1
        assert "--export-poses" not in seen_v1

    asyncio.run(_run_v2_then_v1())


def test_rig_calibrate_endpoint_501_and_success_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Rig Cal Session"}).json()["id"]

        # 1. Gracefully returns 501 when backend.rig_kinematics is not yet merged
        monkeypatch.setitem(sys.modules, "backend.rig_kinematics", None)
        r501 = client.post("/api/rig/calibrate", json={"session_id": sid})
        assert r501.status_code == 501

        # 2. Runs solver & persists rig_calibration when backend.rig_kinematics is available
        fake_mod = types.ModuleType("backend.rig_kinematics")
        fake_mod.solve_rig_kinematics = lambda frames: {  # type: ignore[attr-defined]
            "calibrated": True,
            "frames_used": len(frames),
            "rms_deg": 0.12,
        }
        monkeypatch.setitem(sys.modules, "backend.rig_kinematics", fake_mod)
        r200 = client.post("/api/rig/calibrate", json={"session_id": sid})
        assert r200.status_code == 200
        body = r200.json()
        assert body["ok"] is True
        assert body["rig_calibration"]["calibrated"] is True
        assert body["rig_calibration"]["rms_deg"] == 0.12
        assert server._load_session(sid)["rig_calibration"]["rms_deg"] == 0.12


def test_probe_swift_engine_capabilities_refuses_tampered_binary_without_executing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Soren audit [MEDIUM] #1: probe_swift_engine_capabilities must verify binary before running --check."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    marker = tmp_path / "executed.marker"
    fake_bin = tmp_path / "orbitscan-engine"
    fake_bin.write_text(
        f"#!/bin/sh\necho executed > {marker}\necho '{{\"abi\": 2}}'\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    # Tampered sidecar SHA-256 mismatch
    (tmp_path / "orbitscan-engine.build.json").write_text(
        json.dumps({"binary_sha256": "0" * 64}),
        encoding="utf-8",
    )
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_bin)
    server.hub._swift_caps_cache = None

    caps = asyncio.run(server.hub.probe_swift_engine_capabilities())
    assert caps.ready is False
    assert not marker.exists(), "Tampered binary must NEVER be executed by --check probe"


def test_live_mesh_transport_caps_gzip_bomb_validates_osmb_and_pins_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Soren audit [MEDIUM] #2: cap compressed/decompressed sizes, validate OSMB magic+36B header, pin session_id."""
    import gzip

    from backend.recon_engine.stream_transport import (
        LIVE_MESH_GZ_NAME,
        LIVE_MESH_META_NAME,
        _decompress_and_validate_osmb,
        load_live_mesh_osmb,
        write_live_mesh_osmb,
    )

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Hardened Live Mesh"}).json()["id"]
        sdir = tmp_path / sid

        # 1. Valid write + spoofed session_id in .live_mesh.json must be pinned to session_dir.name
        verts = np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0]], dtype=np.float32)
        faces = np.array([[0, 1, 2]], dtype=np.uint32)
        write_live_mesh_osmb(sdir, verts, faces, session_id=sid, seq=1, stage="hull")

        meta_path = sdir / "output" / LIVE_MESH_META_NAME
        meta_doc = json.loads(meta_path.read_text(encoding="utf-8"))
        meta_doc["session_id"] = "spoofed-other-session"
        meta_path.write_text(json.dumps(meta_doc), encoding="utf-8")

        loaded = load_live_mesh_osmb(sdir)
        assert loaded is not None
        meta, _gz = loaded
        assert meta.session_id == sid

        # 2. Bad magic / non-OSMB payload rejected with ValueError -> HTTP 400
        gz_path = sdir / "output" / LIVE_MESH_GZ_NAME
        gz_path.write_bytes(gzip.compress(b"NOT_OSMB_AT_ALL_" + b"\x00" * 40))
        with pytest.raises(ValueError, match="OSMB"):
            load_live_mesh_osmb(sdir)
        r400 = client.get(f"/api/sessions/{sid}/live-mesh")
        assert r400.status_code == 400

        # 3. Gzip bomb / decompressed size cap enforced via bounded GzipFile.read(max + 1)
        bomb_gz = gzip.compress(b"\x00" * 4096)
        with pytest.raises(ValueError, match="decompressed payload exceeds limit"):
            _decompress_and_validate_osmb(bomb_gz, max_gz_bytes=4096, max_raw_bytes=1024)

        # 4. Compressed size cap enforced before decompression
        with pytest.raises(ValueError, match="compressed payload exceeds limit"):
            _decompress_and_validate_osmb(b"x" * 200, max_gz_bytes=100, max_raw_bytes=1024)


def test_read_darwin_memory_bytes_deallocates_mach_port_and_sets_ctypes_signatures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Soren audit [MEDIUM] #3: explicit ctypes signatures and Mach port deallocation in finally."""
    from backend.recon_engine import ingest_pipeline

    if sys.platform == "darwin":
        libc = ingest_pipeline._get_darwin_libc()
        assert libc is not None
        assert libc.mach_host_self.argtypes == []
        assert libc.mach_task_self.argtypes == []
        assert len(libc.mach_port_deallocate.argtypes) == 2
        assert len(libc.host_statistics64.argtypes) == 4

    calls: list[tuple[str, Any]] = []

    class _FakeLibc:
        def __init__(self, fail_stats: bool = False) -> None:
            self.fail_stats = fail_stats

        def mach_host_self(self) -> int:
            calls.append(("mach_host_self", 777))
            return 777

        def mach_task_self(self) -> int:
            calls.append(("mach_task_self", 555))
            return 555

        def host_statistics64(self, host_port: int, flavor: int, _vm: Any, _cnt: Any) -> int:
            calls.append(("host_statistics64", (host_port, flavor)))
            return 5 if self.fail_stats else 0

        def mach_port_deallocate(self, task_port: int, port: int) -> int:
            calls.append(("mach_port_deallocate", (task_port, port)))
            return 0

    # Success path deallocates host_port
    monkeypatch.setattr(ingest_pipeline, "_get_darwin_libc", lambda: _FakeLibc(fail_stats=False))
    total_b, _avail_b = ingest_pipeline._read_darwin_memory_bytes()
    assert total_b > 0
    assert ("mach_port_deallocate", (555, 777)) in calls

    # Error path also deallocates host_port in finally
    calls.clear()
    monkeypatch.setattr(ingest_pipeline, "_get_darwin_libc", lambda: _FakeLibc(fail_stats=True))
    total_b2, avail_b2 = ingest_pipeline._read_darwin_memory_bytes()
    assert total_b2 > 0
    assert avail_b2 == 0
    assert ("mach_port_deallocate", (555, 777)) in calls


def test_rig_calibrate_frame_to_observation_adapter_and_passthrough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Soren audit [Integration] #4: adapt nested session frames into flat observations and pass through flat dicts."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    nested_frames = [
        {
            "id": "f1",
            "rig_pose": {"turntable_deg": 0.0, "arm_deg": 20.0},
            "analysis": {
                "pose": {
                    "pose_valid": True,
                    "detected_markers": 8,
                    "rvec": [0.1, 0.2, 0.3],
                    "tvec_mm": [10.0, 20.0, 220.0],
                }
            },
        },
        {
            "id": "f2_tvec_alias",
            "rig_pose": {"turntable_deg": 90.0, "arm_deg": 35.0},
            "analysis": {
                "pose": {
                    "pose_valid": True,
                    "detected_markers": 6,
                    "rvec": [0.0, 0.1, 0.2],
                    "tvec": [-12.0, 15.0, 215.0],
                }
            },
        },
        {
            "id": "f3_invalid_pose",
            "rig_pose": {"turntable_deg": 180.0, "arm_deg": 20.0},
            "analysis": {"pose": {"pose_valid": False, "rvec": [0, 0, 0], "tvec_mm": [0, 0, 0]}},
        },
        {
            "id": "f4_no_rig_pose",
            "analysis": {"pose": {"pose_valid": True, "rvec": [0, 0, 0], "tvec_mm": [0, 0, 200]}},
        },
    ]

    adapted = server.adapt_frames_to_rig_observations(nested_frames)
    assert len(adapted) == 2
    assert adapted[0]["turntable_deg"] == 0.0
    assert adapted[0]["arm_deg"] == 20.0
    assert adapted[0]["rvec"] == [0.1, 0.2, 0.3]
    assert adapted[0]["tvec_mm"] == [10.0, 20.0, 220.0]
    assert adapted[0]["detected_markers"] == 8
    assert adapted[0]["frame_id"] == "f1"
    assert adapted[1]["tvec_mm"] == [-12.0, 15.0, 215.0]

    # Pre-flattened observation pass-through
    flat_in = [{"turntable_deg": 45.0, "arm_deg": 25.0, "camera_center_mm": [100.0, 0.0, 150.0]}]
    assert server.adapt_frames_to_rig_observations(flat_in) == flat_in

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Adapted Cal"}).json()["id"]
        sess = server._load_session(sid)
        sess["frames"] = nested_frames
        server._save_session(sid, sess)

        captured: Dict[str, Any] = {}

        def _fake_solve(observations: Any, *, device_fingerprint: Any = None) -> Dict[str, Any]:
            captured["observations"] = observations
            captured["device_fingerprint"] = device_fingerprint
            return {"status": "green", "reprojection_rms_mm": 0.14, "pose_count": len(observations)}

        fake_mod = types.ModuleType("backend.rig_kinematics")
        fake_mod.solve_rig_kinematics = _fake_solve  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "backend.rig_kinematics", fake_mod)

        # Nested session frames adapted automatically + device_fingerprint forwarded
        r = client.post(
            "/api/rig/calibrate",
            json={"session_id": sid, "phone_model": "iPhone 16 Pro", "rig_profile": "compact"},
        )
        assert r.status_code == 200
        assert len(captured["observations"]) == 2
        assert captured["observations"][0]["turntable_deg"] == 0.0
        assert captured["device_fingerprint"]["phone_model"] == "iPhone 16 Pro"

        # Pre-flattened payload observations passed through directly
        r2 = client.post(
            "/api/rig/calibrate",
            json={"session_id": sid, "observations": flat_in},
        )
        assert r2.status_code == 200
        assert captured["observations"] == flat_in


def test_verify_swift_engine_binary_allows_swiftpm_release_alias_only_inside_dot_build(tmp_path: Path) -> None:
    import hashlib
    from fastapi import HTTPException

    repo = tmp_path / "repo"
    real_release = repo / "swift-engine" / ".build" / "out" / "Products" / "Release"
    real_release.mkdir(parents=True)
    release_alias = repo / "swift-engine" / ".build" / "release"
    release_alias.symlink_to("out/Products/Release")

    real_bin = real_release / "orbitscan-engine"
    real_bin.write_bytes(b"fake-bin")
    real_bin.chmod(0o755)
    real_sc = real_release / "orbitscan-engine.build.json"
    real_sc.write_text(
        json.dumps({"binary_sha256": hashlib.sha256(b"fake-bin").hexdigest(), "abi": 2}),
        encoding="utf-8",
    )

    alias_bin = release_alias / "orbitscan-engine"
    assert server.verify_swift_engine_binary(alias_bin, repo) == alias_bin

    # Leaf symlink inside out/Products/Release is rejected
    other = real_release / "other-bin"
    other.write_bytes(b"fake-bin")
    real_bin.unlink()
    real_bin.symlink_to(other)
    with pytest.raises(HTTPException) as exc_leaf:
        server.verify_swift_engine_binary(alias_bin, repo)
    assert exc_leaf.value.status_code == 503

    # .build/release pointing outside .build/ is rejected
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "orbitscan-engine").write_bytes(b"fake-bin")
    release_alias.unlink()
    release_alias.symlink_to(evil)
    with pytest.raises(HTTPException) as exc_esc:
        server.verify_swift_engine_binary(alias_bin, repo)
    assert exc_esc.value.status_code == 503


def test_poly_budget_normalization_routing_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit max_polys routes to custom detail up to 10M without forcing --cad-fast; 0 keeps preset full."""
    assert server._normalize_poly_budget(None) == 0
    assert server._normalize_poly_budget("") == 0
    assert server._normalize_poly_budget(0) == 0
    assert server._normalize_poly_budget(False) == 0
    assert server._normalize_poly_budget(500) == 25_000
    assert server._normalize_poly_budget(2_000_000) == 2_000_000
    assert server._normalize_poly_budget(99_000_000) == 10_000_000

    assert resolve_recon_preset("extreme_multi").max_polys == 1_000_000
    assert resolve_recon_preset("dual_flip").max_polys == 500_000

    ap = server._normalize_auto_pipeline({"recon_max_polys": 8_000_000})
    assert ap["recon_max_polys"] == 8_000_000
    assert server._normalize_auto_pipeline({})["recon_max_polys"] == 0

    p_with_mp = server._build_autoscan_recon_payload(
        {"detail": "full", "max_polys": 2_000_000, "preset": "cad_precision"},
        recon_detail="full",
    )
    assert p_with_mp["max_polys"] == 2_000_000
    p_zero_mp = server._build_autoscan_recon_payload(
        {"detail": "full", "max_polys": 0, "preset": "cad_precision"},
        recon_detail="full",
    )
    assert "max_polys" not in p_zero_mp

    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *a, **kw: None)
    monkeypatch.setattr(
        server,
        "get_host_resources",
        lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 10240.0},
    )

    async def _caps() -> server.EngineCapabilities:
        return server.EngineCapabilities(
            ready=True,
            abi=2,
            custom_detail_supported=True,
            cad_fast_supported=True,
            checkpoint_supported=False,
            export_poses_supported=False,
            vision_masking=False,
        )

    monkeypatch.setattr(server.hub, "probe_swift_engine_capabilities", _caps)
    captured_kwargs: list[dict[str, Any]] = []

    async def _fake_run_recon(*args: Any, **kwargs: Any) -> None:
        captured_kwargs.append(kwargs)

    monkeypatch.setattr(server, "_run_reconstruction_pipeline", _fake_run_recon)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Poly Budget Test"}).json()["id"]
        # Seed minimal frame list so _launch_reconstruction_job proceeds
        frames_dir = tmp_path / sid / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        sess_path = tmp_path / sid / "session.json"
        sess = json.loads(sess_path.read_text(encoding="utf-8"))
        sess["frames"] = [
            {"id": f"f{i}", "filename": f"f{i}.jpg", "path": str(frames_dir / f"f{i}.jpg"), "analysis": {"verdict": "pass"}}
            for i in range(8)
        ]
        sess_path.write_text(json.dumps(sess), encoding="utf-8")

        # 1. Explicit 2M (> 250k RealityKit .custom clamp) -> single-pass undecimated detail='raw', max_polys=2_000_000, cad_fast=False
        r1 = client.post(f"/api/sessions/{sid}/reconstruct", json={"engine": "realitykit", "detail": "full", "max_polys": 2_000_000})
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["detail"] == "raw"
        assert b1["high_poly_raw_requested"] is True
        assert b1["boxed_raw_requested"] is False
        assert b1["max_polys"] == 2_000_000
        assert b1["cad_fast"] is False
        assert 3024 <= b1["max_image_dim"] <= 3600

        server.hub.active_jobs.pop(sid, None)
        # 2. Explicit 15M -> clamped to 10M, routes to single-pass undecimated detail='raw'
        r2 = client.post(f"/api/sessions/{sid}/reconstruct", json={"engine": "realitykit", "detail": "full", "max_polys": 15_000_000})
        assert r2.status_code == 200
        assert r2.json()["detail"] == "raw"
        assert r2.json()["high_poly_raw_requested"] is True
        assert r2.json()["boxed_raw_requested"] is False
        assert r2.json()["max_polys"] == 10_000_000

        server.hub.active_jobs.pop(sid, None)
        # 2b. Explicit 150k (<= 250k) -> stays on detail='custom'
        r2b = client.post(f"/api/sessions/{sid}/reconstruct", json={"engine": "realitykit", "detail": "full", "max_polys": 150_000})
        assert r2b.status_code == 200
        assert r2b.json()["detail"] == "custom"
        assert r2b.json()["boxed_raw_requested"] is False
        assert r2b.json()["max_polys"] == 150_000

        server.hub.active_jobs.pop(sid, None)
        # 3. Omitted / 0 -> stays detail='full'
        r3 = client.post(f"/api/sessions/{sid}/reconstruct", json={"engine": "realitykit", "detail": "full", "max_polys": 0})
        assert r3.status_code == 200
        assert r3.json()["detail"] == "full"
        assert r3.json()["max_polys"] == 0
