# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Project HyperMesh Wave 2A (Track 2D).

Covers:
- LiveVisualHullManager graceful no-op, RAM-aware grid/worker caps, 3-frame carving publish, eviction
- RAM-pressure deferral (< 3.0 GB free)
- HyperMesh / auto engine routing, pose manifest write, ABI v2 flags, already_calibrated_mm handoff,
  and automatic RealityKit (standard geometry preset) fallback on non-zero exit
- auth_matrix 100% route coverage
- #hostResourcePill markup, textContent-only update, and Node ESM formatHostResourcePill contract
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import types
from typing import Any, Dict, List, Optional

import numpy as np
from PIL import Image
import pytest
from fastapi.testclient import TestClient

from backend import server
from backend.auth_matrix import audit_app_route_coverage
from backend.mesh_preview import OSMB_HEADER_STRUCT, OSMB_MAGIC
from backend.recon_engine import (
    EngineCapabilities,
    LiveMeshBroadcaster,
    LiveVisualHullManager,
    load_live_mesh_osmb,
    parse_engine_capabilities,
    recommended_live_hull_grid_res,
)
from backend.recon_engine.live_hull import _extract_live_foreground_mask

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_calibrated_frame(idx: int) -> Dict[str, Any]:
    return {
        "id": f"f_{idx:02d}",
        "filename": f"f_{idx:02d}.jpg",
        "analysis": {
            "verdict": "pass",
            "quality": {"mean_luma": 135.0},
            "pose": {
                "pose_valid": True,
                "detected_markers": 6,
                "rvec": [0.0, 0.05 * idx, 0.0],
                "tvec_mm": [10.0 * idx, 0.0, 220.0],
                "image_width": 64,
                "image_height": 64,
            },
        },
    }


def _make_dummy_mask() -> np.ndarray:
    mask = np.zeros((64, 64), dtype=np.uint8)
    mask[16:48, 16:48] = 255
    return mask


def test_live_visual_hull_noop_caps_publish_and_evict(tmp_path: Path) -> None:
    # 1. Dynamic grid resolution & worker caps
    assert recommended_live_hull_grid_res(16.0) == 96
    assert recommended_live_hull_grid_res(24.0) == 128
    assert LiveVisualHullManager(host_ram_gb=16.0).max_workers <= 2

    # 2. Graceful no-op when IncrementalVisualHullSession is unavailable
    async def _check_noop() -> None:
        events: List[Dict[str, Any]] = []

        async def _broadcast(_sid: str, payload: Dict[str, Any]) -> None:
            events.append(payload)

        bc = LiveMeshBroadcaster(_broadcast, min_interval_s=0.0)
        noop_mgr = LiveVisualHullManager(
            host_ram_gb=16.0,
            hull_cls_loader=lambda: None,
        )
        frame = _make_calibrated_frame(0)
        mask = _make_dummy_mask()
        assert noop_mgr.schedule_frame("s_noop", tmp_path / "s_noop", frame, explicit_mask=mask, broadcaster=bc) is None
        res = await noop_mgr.ingest_frame_now("s_noop", tmp_path / "s_noop", frame, explicit_mask=mask, broadcaster=bc)
        assert res is None
        await bc.flush("s_noop")
        assert noop_mgr.active_session_ids() == []
        assert events == []

    asyncio.run(_check_noop())

    # 3. Mock IncrementalVisualHullSession: grid_res=96, publish on frame 3, evict cleanly
    created_instances: List[Any] = []

    class _FakeHullSession:
        def __init__(self, *, grid_res: int = 96) -> None:
            self.grid_res = grid_res
            self.views: List[str] = []
            self.closed = False
            created_instances.append(self)

        def add_view(
            self,
            *,
            mask: np.ndarray,
            K: np.ndarray,
            R: np.ndarray,
            t: np.ndarray,
            view_id: str = "",
        ) -> None:
            assert mask.shape == (64, 64)
            assert K.shape == (3, 3) and R.shape == (3, 3) and t.shape == (3,)
            self.views.append(view_id)

        def extract_mesh(self) -> Dict[str, Any]:
            verts = np.array(
                [[0.0, 0.0, 0.0], [20.0, 0.0, 0.0], [0.0, 20.0, 0.0], [0.0, 0.0, 20.0]],
                dtype=np.float32,
            )
            faces = np.array([[0, 1, 2], [0, 1, 3]], dtype=np.uint32)
            return {"vertices": verts, "faces": faces}

        def close(self) -> None:
            self.closed = True

    async def _check_streaming() -> None:
        sid = "scan_hull_1"
        sdir = tmp_path / sid
        sdir.mkdir(parents=True, exist_ok=True)
        events: List[Dict[str, Any]] = []

        async def _broadcast(_sid: str, payload: Dict[str, Any]) -> None:
            events.append(payload)

        bc = LiveMeshBroadcaster(_broadcast, min_interval_s=0.0)
        mgr = LiveVisualHullManager(
            publish_every_n=3,
            host_ram_gb=16.0,
            ram_probe_fn=lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9216.0},
            hull_cls_loader=lambda: _FakeHullSession,
        )
        assert mgr.max_workers <= 2
        mask = _make_dummy_mask()

        meta1 = await mgr.ingest_frame_now(sid, sdir, _make_calibrated_frame(1), explicit_mask=mask, broadcaster=bc)
        meta2 = await mgr.ingest_frame_now(sid, sdir, _make_calibrated_frame(2), explicit_mask=mask, broadcaster=bc)
        await bc.flush(sid)
        assert meta1 is None and meta2 is None
        assert events == []
        assert created_instances and created_instances[0].grid_res == 96

        meta3 = await mgr.ingest_frame_now(
            sid,
            sdir,
            _make_calibrated_frame(3),
            explicit_mask=mask,
            coverage_pct=42.5,
            broadcaster=bc,
        )
        await bc.flush(sid)
        assert meta3 is not None
        assert meta3.stage == "hull"
        assert meta3.frames_integrated == 3
        assert meta3.seq == 1

        # Verify gzipped OSMB artifact written via stream_transport
        loaded = load_live_mesh_osmb(sdir)
        assert loaded is not None
        loaded_meta, gz_bytes = loaded
        assert loaded_meta.stage == "hull"
        assert loaded_meta.seq == 1
        assert loaded_meta.frames_integrated == 3
        raw_osmb = gzip.decompress(gz_bytes)
        magic, v_cnt, f_cnt, *_bounds = OSMB_HEADER_STRUCT.unpack_from(raw_osmb, 0)
        assert magic == OSMB_MAGIC
        assert v_cnt == 4 and f_cnt == 2

        # Verify live_mesh_updated event payload
        assert len(events) == 1
        ev = events[0]
        assert ev["type"] == "live_mesh_updated"
        assert ev["stage"] == "hull"
        assert ev["frames_integrated"] == 3
        assert ev["seq"] == 1
        assert ev["url"] == f"/api/sessions/{sid}/live-mesh?seq=1"

        # Evict removes session cleanly and closes hull handle
        assert sid in mgr.active_session_ids()
        assert mgr.evict(sid) is True
        assert mgr.active_session_ids() == []
        assert created_instances[0].closed is True
        assert mgr.evict(sid) is False

    asyncio.run(_check_streaming())


def test_live_visual_hull_ram_pressure_deferral(tmp_path: Path) -> None:
    class _NeverInstantiateHull:
        def __init__(self, *, grid_res: int = 96) -> None:
            raise AssertionError("Hull session must not be allocated under low RAM pressure")

    async def _check_deferral() -> None:
        sid = "scan_low_ram"
        sdir = tmp_path / sid
        sdir.mkdir(parents=True, exist_ok=True)
        events: List[Dict[str, Any]] = []

        async def _broadcast(_sid: str, payload: Dict[str, Any]) -> None:
            events.append(payload)

        bc = LiveMeshBroadcaster(_broadcast, min_interval_s=0.0)
        mgr = LiveVisualHullManager(
            publish_every_n=1,
            min_available_ram_gb=3.0,
            ram_probe_fn=lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 2048.0},
            hull_cls_loader=lambda: _NeverInstantiateHull,
        )
        frame = _make_calibrated_frame(1)
        mask = _make_dummy_mask()

        task = mgr.schedule_frame(sid, sdir, frame, explicit_mask=mask, broadcaster=bc)
        assert task is None
        assert mgr.deferred_low_ram_count == 1
        assert mgr.active_session_ids() == []

        res = await mgr.ingest_frame_now(sid, sdir, frame, explicit_mask=mask, broadcaster=bc)
        await bc.flush(sid)
        assert res is None
        assert mgr.deferred_low_ram_count == 2
        assert mgr.active_session_ids() == []
        assert events == []

    asyncio.run(_check_deferral())


def test_hypermesh_capabilities_and_routing_rules() -> None:
    caps_hm = parse_engine_capabilities({"abi": 2, "ready": True, "hypermesh_metal_supported": True})
    assert caps_hm.abi == 2
    assert caps_hm.hypermesh_metal_supported is True

    caps_no_hm = parse_engine_capabilities({"abi": 2, "ready": True, "hypermesh_metal_supported": False})
    assert caps_no_hm.hypermesh_metal_supported is False

    cal_session: Dict[str, Any] = {"rig_calibration": {"calibrated": True, "rms_deg": 0.1}}
    uncal_session: Dict[str, Any] = {}
    uncal_frames = [_make_calibrated_frame(i) for i in range(6)]
    rig_frames = [
        {
            **_make_calibrated_frame(i),
            "rig_pose": {"turntable_deg": float(i * 30), "arm_deg": 25.0},
        }
        for i in range(6)
    ]

    # auto ALWAYS selects realitykit (default accuracy engine)
    eff, note = server.resolve_effective_recon_engine(
        "auto",
        engine_caps=caps_hm,
        session_data=cal_session,
        selected_frames=uncal_frames,
    )
    assert eff == "realitykit"
    assert "RealityKit" in note

    # explicit hypermesh + Metal + rig_calibration -> hypermesh
    eff_hm_cal, hm_note = server.resolve_effective_recon_engine(
        "hypermesh",
        engine_caps=caps_hm,
        session_data=cal_session,
        selected_frames=uncal_frames,
    )
    assert eff_hm_cal == "hypermesh"
    assert "HyperMesh" in hm_note

    # explicit hypermesh + Metal + >= 6 calibrated rig_pose frames -> hypermesh
    eff_rig, _ = server.resolve_effective_recon_engine(
        "hypermesh",
        engine_caps=caps_hm,
        session_data=uncal_session,
        selected_frames=rig_frames,
    )
    assert eff_rig == "hypermesh"

    # explicit hypermesh + no Metal -> realitykit
    eff_no_metal, _ = server.resolve_effective_recon_engine(
        "hypermesh",
        engine_caps=caps_no_hm,
        session_data=cal_session,
        selected_frames=rig_frames,
    )
    assert eff_no_metal == "realitykit"

    # auto + Metal + uncalibrated -> realitykit
    eff_uncal, _ = server.resolve_effective_recon_engine(
        "auto",
        engine_caps=caps_hm,
        session_data=uncal_session,
        selected_frames=uncal_frames,
    )
    assert eff_uncal == "realitykit"

    # hypermesh + uncalibrated -> realitykit with clear fallback note
    eff_hm_fb, fb_note = server.resolve_effective_recon_engine(
        "hypermesh",
        engine_caps=caps_hm,
        session_data=uncal_session,
        selected_frames=uncal_frames,
    )
    assert eff_hm_fb == "realitykit"
    assert "falling back" in fb_note.lower()


def test_run_reconstruction_pipeline_hypermesh_happy_path_and_rk_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "HyperMesh E2E"}).json()["id"]

    sdir = tmp_path / sid
    frames_dir = sdir / "frames"
    frames: List[Dict[str, Any]] = []
    for i in range(6):
        fp = frames_dir / f"f_{i:02d}.jpg"
        Image.fromarray(np.full((96, 128, 3), 135, dtype=np.uint8)).save(fp, format="JPEG")
        frames.append(_make_calibrated_frame(i))

    sess = server._load_session(sid)
    sess["frames"] = frames
    sess["rig_calibration"] = {"calibrated": True, "rms_deg": 0.11}
    server._save_session(sid, sess)

    # Mock backend.hypermesh_poses.build_hypermesh_poses_manifest
    manifest_calls: List[Dict[str, Any]] = []
    fake_poses_mod = types.ModuleType("backend.hypermesh_poses")

    def _fake_build_manifest(
        *,
        session_data: Dict[str, Any],
        frames: List[Dict[str, Any]],
        staged_names: Dict[str, str],
    ) -> Dict[str, Any]:
        manifest_calls.append({"count": len(frames), "has_cal": bool(session_data.get("rig_calibration"))})
        return {"schema": "hypermesh_poses_v1", "views": [{"name": staged_names[f["id"]]} for f in frames]}

    fake_poses_mod.build_hypermesh_poses_manifest = _fake_build_manifest  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.hypermesh_poses", fake_poses_mod)

    # Mock executable orbitscan-engine supporting both hypermesh (happy/fail modes) and RealityKit fallback
    invocations_log = tmp_path / "engine_invocations.jsonl"
    fail_hm_flag = tmp_path / "fail_hm.flag"
    fake_engine = tmp_path / "orbitscan-engine"
    fake_engine.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
if "--check" in args:
    print(json.dumps({{"ready": True, "abi": 2, "custom_detail_supported": True, "hypermesh_metal_supported": True}}))
    sys.exit(0)
with open({str(invocations_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
if "--engine" in args and args[args.index("--engine") + 1] == "hypermesh":
    if pathlib.Path({str(fail_hm_flag)!r}).exists():
        sys.stderr.write("Metal device busy\\n")
        sys.exit(1)
    out_dir = pathlib.Path(args[args.index("--output-dir") + 1])
    (out_dir / "obj").mkdir(parents=True, exist_ok=True)
    (out_dir / "obj" / "hypermesh.obj").write_text("v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n", encoding="utf-8")
    print(json.dumps({{"event": "progress", "fraction": 0.5}}), flush=True)
    print(json.dumps({{"event": "completed", "stage_timings_ms": {{"tsdf": 88.2}}}}), flush=True)
    sys.exit(0)
out_dir = pathlib.Path(args[args.index("--output-dir") + 1])
(out_dir / "obj").mkdir(parents=True, exist_ok=True)
(out_dir / "obj" / "model.obj").write_text("v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n", encoding="utf-8")
print(json.dumps({{"event": "progress", "fraction": 0.6}}), flush=True)
print(json.dumps({{"event": "completed", "stage_timings_ms": {{"sfm": 55.0}}}}), flush=True)
""",
        encoding="utf-8",
    )
    os.chmod(fake_engine, 0o755)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_engine)
    server.hub._swift_caps_cache = None

    captured_cal_calls: List[Dict[str, Any]] = []

    def _fake_calibrate(
        obj_dir: Path,
        out_dir: Path,
        *,
        preset_name: str = "standard",
        printer_scale_factor: float = 1.0,
        z_crop_mm: float = 0.45,
        detect_aruco_mat: bool = True,
        preserve_y_up: bool = False,
        already_calibrated_mm: bool = False,
    ) -> Dict[str, Any]:
        captured_cal_calls.append({"already_calibrated_mm": already_calibrated_mm, "obj_dir": str(obj_dir)})
        out_dir.mkdir(parents=True, exist_ok=True)
        stl_fp = out_dir / "calibrated_model_mm.stl"
        stl_fp.write_bytes(b"solid m\nendsolid m\n")
        return {
            "calibrated": True,
            "dimensions_mm": {"x": 40.0, "y": 30.0, "z": 20.0},
            "outputs": {"stl": str(stl_fp)},
        }

    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_calibrate)

    caps_v2_hm = EngineCapabilities(
        ready=True,
        abi=2,
        custom_detail_supported=True,
        cad_fast_supported=True,
        export_poses_supported=True,
        checkpoint_supported=True,
        hypermesh_metal_supported=True,
    )

    async def _run_both() -> None:
        # 1. Happy path: explicit engine="hypermesh" with Metal + rig_calibration runs hypermesh
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="hypermesh",
            detail="full",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=1024,
            detect_aruco_mat=True,
            cad_fast=True,
            max_polys=120_000,
            engine_capabilities=caps_v2_hm,
        )
        poses_json = sdir / "recon_input" / "rig_poses.json"
        assert poses_json.is_file()
        assert json.loads(poses_json.read_text(encoding="utf-8"))["schema"] == "hypermesh_poses_v1"
        assert len(manifest_calls) == 1 and manifest_calls[0]["has_cal"] is True

        invocations = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines() if line]
        assert len(invocations) == 1
        hm_args = invocations[0]
        assert hm_args[hm_args.index("--engine") + 1] == "hypermesh"
        assert Path(hm_args[hm_args.index("--poses-json") + 1]) == poses_json
        assert "--voxel-size-mm" in hm_args
        assert "--live-mesh-out" in hm_args
        assert captured_cal_calls[-1]["already_calibrated_mm"] is True

        # 2. Non-zero exit fallback: engine="hypermesh" exits 1 -> falls back cleanly to RealityKit (standard geometry preset)
        invocations_log.unlink()
        fail_hm_flag.write_text("fail", encoding="utf-8")
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="hypermesh",
            detail="full",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=1024,
            detect_aruco_mat=True,
            cad_fast=False,
            max_polys=120_000,
            engine_capabilities=caps_v2_hm,
        )
        fb_invocations = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines() if line]
        assert len(fb_invocations) == 2
        assert fb_invocations[0][fb_invocations[0].index("--engine") + 1] == "hypermesh"
        assert "--cad-fast" not in fb_invocations[1]
        assert "--engine" not in fb_invocations[1]
        assert captured_cal_calls[-1]["already_calibrated_mm"] is False

        job_log = "\n".join(server.hub.active_jobs[sid]["log"])
        assert "falling back" in job_log.lower()
        assert "realitykit (standard geometry preset)" in job_log.lower()
        assert server.hub.active_jobs[sid]["status"] == "completed"

        # 3. HyperMesh unavailable (no Metal support) fallback also preserves cad_fast=False (does not inject --cad-fast)
        invocations_log.unlink()
        fail_hm_flag.unlink(missing_ok=True)
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="hypermesh",
            detail="full",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=1024,
            detect_aruco_mat=True,
            cad_fast=False,
            max_polys=120_000,
            engine_capabilities=EngineCapabilities(
                ready=True,
                abi=2,
                custom_detail_supported=True,
                cad_fast_supported=True,
                export_poses_supported=True,
                checkpoint_supported=True,
                hypermesh_metal_supported=False,
            ),
        )
        unavail_invocations = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines() if line]
        assert len(unavail_invocations) == 1
        assert "--cad-fast" not in unavail_invocations[0]
        assert "--engine" not in unavail_invocations[0]
        unavail_log = "\n".join(server.hub.active_jobs[sid]["log"])
        assert "realitykit (standard geometry preset)" in unavail_log.lower()

    asyncio.run(_run_both())


def test_auth_matrix_100_percent_route_coverage() -> None:
    total, missing, orphans = audit_app_route_coverage(server.app)
    assert total >= 120
    assert missing == [], f"Missing auth_matrix entries: {missing}"
    assert orphans == [], f"Orphan auth_matrix entries: {orphans}"


def test_host_resource_pill_markup_and_node_esm_formatter() -> None:
    index_html = (_REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    pill_match = re.search(r"<span[^>]*id=\"hostResourcePill\"[^>]*>", index_html)
    assert pill_match is not None, "#hostResourcePill span missing in frontend/index.html"
    pill_tag = pill_match.group(0)
    assert 'data-testid="host-resource-pill"' in pill_tag
    assert re.search(r"\bhidden\b", pill_tag) is not None

    app_js = (_REPO_ROOT / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
    fn_match = re.search(r"function renderHostResourcePill\([^)]*\)\s*\{([^}]*)\}", app_js)
    assert fn_match is not None, "renderHostResourcePill missing in frontend/assets/js/app.js"
    fn_body = fn_match.group(1)
    assert "textContent" in fn_body
    assert "innerHTML" not in fn_body

    node_bin = shutil.which("node")
    assert node_bin is not None, "node binary required to verify formatHostResourcePill ESM contract"
    viewport_url = (_REPO_ROOT / "frontend" / "assets" / "js" / "viewport3d.js").resolve().as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{ formatHostResourcePill }} from {json.dumps(viewport_url)};

const normal = formatHostResourcePill({{
  load_avg_1m: 1.24,
  ram_total_mb: 16384,
  ram_available_mb: 9625.6,
  hostname: "secret-mac.local",
  lan_ip: "192.0.2.99",
}});
assert.equal(normal.visible, true);
assert.equal(normal.text, "CPU 1.2 · RAM 9.4 GB free");
assert.equal(normal.lowRam, false);
assert.equal(/\\bwarn\\b/.test(normal.cls), false);
assert.equal(normal.text.includes("secret-mac.local"), false);
assert.equal(normal.text.includes("192.0.2.99"), false);

const low = formatHostResourcePill({{
  load_avg_1m: 4.5,
  ram_total_mb: 16384,
  ram_available_mb: 2560,
  hostname: "secret-mac.local",
  lan_ip: "192.0.2.99",
}});
assert.equal(low.visible, true);
assert.equal(low.text, "CPU 4.5 · RAM 2.5 GB free");
assert.equal(low.lowRam, true);
assert.equal(/\\bwarn\\b/.test(low.cls), true);
assert.equal(low.text.includes("secret-mac.local"), false);
assert.equal(low.text.includes("192.0.2.99"), false);

assert.equal(formatHostResourcePill(null).visible, false);
assert.equal(formatHostResourcePill({{}}).visible, false);
console.log("OK");
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node ESM check failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "OK" in proc.stdout


def test_load_foreground_mask_rejects_symlinks_and_outside_session_dir(tmp_path: Path) -> None:
    """Soren audit [MEDIUM] #1: _load_foreground_mask enforces pre-resolve symlink check + ensure_within_dir."""
    import cv2

    from backend.recon_engine.live_hull import _load_foreground_mask

    session_dir = tmp_path / "sess_mask_safe"
    frames_dir = session_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    mask_img = np.full((32, 32), 255, dtype=np.uint8)
    outside_mask = tmp_path / "outside_mask.png"
    cv2.imwrite(str(outside_mask), mask_img)

    valid_mask = frames_dir / "f1_mask.png"
    cv2.imwrite(str(valid_mask), mask_img)

    # 1. Outside-session absolute path rejected
    res_outside = _load_foreground_mask(
        {"foreground_mask_path": str(outside_mask)},
        session_dir=session_dir,
    )
    assert res_outside is None

    # 2. Pre-resolve symlink inside session_dir pointing to another in-session file rejected
    in_session_link = frames_dir / "symlink_mask.png"
    in_session_link.symlink_to(valid_mask)
    res_symlink = _load_foreground_mask(
        {"foreground_mask_path": str(in_session_link)},
        session_dir=session_dir,
    )
    assert res_symlink is None

    # 3. Symlink sidecar *_mask.png rejected
    dummy_frame = frames_dir / "f2.jpg"
    dummy_frame.write_bytes(b"jpg")
    sidecar_link = frames_dir / "f2_mask.png"
    sidecar_link.symlink_to(valid_mask)
    res_sidecar_link = _load_foreground_mask({}, session_dir=session_dir, frame_path=dummy_frame)
    assert res_sidecar_link is None

    # 4. Contained non-symlink mask inside session_dir succeeds
    res_ok = _load_foreground_mask(
        {"foreground_mask_path": "frames/f1_mask.png"},
        session_dir=session_dir,
    )
    assert res_ok is not None
    assert res_ok.shape == (32, 32)
    assert int(res_ok.max()) == 1


def test_hypermesh_poses_manifest_and_live_mesh_out_reject_pre_resolve_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Soren audit [MEDIUM] #2: pre-resolve .is_symlink() check BEFORE ensure_within_dir on rig_poses.json & hypermesh_live.osmb."""
    stage_dir = tmp_path / "recon_input"
    stage_dir.mkdir(parents=True, exist_ok=True)
    target = stage_dir / "real_target.json"
    target.write_text("{}", encoding="utf-8")
    # Symlink points INSIDE stage_dir so ensure_within_dir().is_symlink() would have missed it!
    (stage_dir / "rig_poses.json").symlink_to(target)

    fake_mod = types.ModuleType("backend.hypermesh_poses")
    fake_mod.build_hypermesh_poses_manifest = lambda frames: {"version": 1, "views": []}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.hypermesh_poses", fake_mod)

    with pytest.raises(ValueError, match="Refusing symlink for rig_poses.json"):
        server._build_and_write_hypermesh_poses_manifest(
            stage_dir=stage_dir,
            session_data={},
            selected_frames=[],
            staged_names={},
        )

    # Verify raw_out / "hypermesh_live.osmb" pre-resolve check exists before ensure_within_dir in server.py
    srv_src = (Path(__file__).resolve().parents[1] / "backend" / "server.py").read_text(encoding="utf-8")
    raw_chk_idx = srv_src.find("raw_live_mesh_out.is_symlink()")
    ensure_idx = srv_src.find("ensure_within_dir(raw_out, raw_live_mesh_out)")
    assert raw_chk_idx > 0 and ensure_idx > raw_chk_idx


def test_live_hull_2c_contract_required_bounds_mm_and_raw_osmb_bytes(tmp_path: Path) -> None:
    """Soren audit [Integration 2C <-> 2D]: required bounds_mm ctor arg, 2C add_view signature, and raw OSMB bytes from extract_osmb()."""
    from backend.mesh_preview import _pack_osmb
    from backend.recon_engine import LiveMeshBroadcaster, LiveVisualHullManager, load_live_mesh_osmb

    session_dir = tmp_path / "sess_2c_contract"
    session_dir.mkdir(parents=True, exist_ok=True)
    created: Dict[str, Any] = {}
    views_seen: List[Dict[str, Any]] = []

    class _Track2CHullSession:
        def __init__(self, bounds_mm: Any, grid_res: int = 96, min_views: int = 1) -> None:
            created["bounds_mm"] = bounds_mm
            created["grid_res"] = grid_res
            created["min_views"] = min_views

        def add_view(
            self,
            mask: np.ndarray,
            K: np.ndarray,
            R_world_to_cam: np.ndarray,
            t_world_to_cam_mm: np.ndarray,
            *,
            arm_deg: Optional[float] = None,
            turntable_deg: Optional[float] = None,
            view_id: str = "",
        ) -> Dict[str, Any]:
            views_seen.append(
                {
                    "shape": mask.shape,
                    "arm_deg": arm_deg,
                    "turntable_deg": turntable_deg,
                    "view_id": view_id,
                }
            )
            return {"accepted": True}

        def extract_osmb(self) -> bytes:
            verts = np.array([[0.0, 0.0, 0.0], [20.0, 0.0, 0.0], [0.0, 20.0, 10.0]], dtype=np.float32)
            faces = np.array([[0, 1, 2]], dtype=np.uint32)
            bounds = np.vstack([verts.min(axis=0), verts.max(axis=0)])
            return _pack_osmb(verts, faces, bounds)

    events: List[Dict[str, Any]] = []

    async def _bc(_sid: str, ev: Dict[str, Any]) -> None:
        events.append(ev)

    async def _run() -> None:
        broadcaster = LiveMeshBroadcaster(_bc, min_interval_s=0.0)
        mgr = LiveVisualHullManager(
            publish_every_n=3,
            host_ram_gb=16.0,
            ram_probe_fn=lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9000.0},
            hull_cls_loader=lambda: _Track2CHullSession,
        )
        mask = np.ones((24, 24), dtype=np.uint8)
        for i in range(3):
            frame = {
                "id": f"v{i}",
                "rig_pose": {"turntable_deg": float(i * 60), "arm_deg": 25.0},
                "analysis": {
                    "pose": {
                        "pose_valid": True,
                        "rvec": [0.1, 0.2, 0.3],
                        "tvec_mm": [0.0, 0.0, 220.0],
                    }
                },
            }
            await mgr.ingest_frame_now(
                session_dir.name,
                session_dir,
                frame,
                explicit_mask=mask,
                coverage_pct=42.5,
                broadcaster=broadcaster,
            )
        await broadcaster.flush(session_dir.name)

    asyncio.run(_run())
    assert created["grid_res"] == 96
    assert created["bounds_mm"] == ((-160.0, -160.0, 0.0), (160.0, 160.0, 260.0))
    assert len(views_seen) == 3
    assert views_seen[1]["turntable_deg"] == 60.0
    assert views_seen[1]["arm_deg"] == 25.0
    assert views_seen[1]["view_id"] == "v1"
    assert len(events) == 1
    assert events[0]["stage"] == "hull"
    assert events[0]["frames_integrated"] == 3
    loaded = load_live_mesh_osmb(session_dir)
    assert loaded is not None
    meta, _gz = loaded
    assert meta.vertex_count == 3
    assert meta.face_count == 1
    assert meta.session_id == session_dir.name


def test_hypermesh_poses_manifest_2b_contract_input_dir_output_path_and_staged_filenames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Soren audit [Integration 2B <-> 2D]: pass input_dir, output_path, voxel_size_mm, lens_profile, and mapped staged image_path."""
    stage_dir = tmp_path / "recon_input"
    stage_dir.mkdir(parents=True, exist_ok=True)
    (stage_dir / "shot_01_undist.jpg").write_bytes(b"img")

    captured: Dict[str, Any] = {}

    def _track2b_builder(
        frames: Any,
        input_dir: Path,
        output_path: Path,
        *,
        rig_calibration: Optional[Dict[str, Any]] = None,
        lens_profile: Optional[Dict[str, Any]] = None,
        voxel_size_mm: float = 0.25,
    ) -> Dict[str, Any]:
        captured["frames"] = frames
        captured["input_dir"] = input_dir
        captured["output_path"] = output_path
        captured["rig_calibration"] = rig_calibration
        captured["lens_profile"] = lens_profile
        captured["voxel_size_mm"] = voxel_size_mm
        doc = {"schema_version": 1, "written_by_2b": True, "views": len(frames)}
        output_path.write_text(json.dumps(doc), encoding="utf-8")
        return doc

    fake_mod = types.ModuleType("backend.hypermesh_poses")
    fake_mod.build_hypermesh_poses_manifest = _track2b_builder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.hypermesh_poses", fake_mod)

    orig_frames = [{"id": "f1", "filename": "shot_01.heic"}]
    out = server._build_and_write_hypermesh_poses_manifest(
        stage_dir=stage_dir,
        session_data={"rig_calibration": {"rms_mm": 0.14}},
        selected_frames=orig_frames,
        staged_names={"f1": "shot_01_undist.jpg"},
        voxel_size_mm=0.35,
        lens_profile={"profile_name": "iphone_24mm"},
    )
    assert out == (stage_dir / "rig_poses.json").resolve()
    assert captured["input_dir"] == stage_dir
    assert captured["output_path"] == out
    assert captured["voxel_size_mm"] == 0.35
    assert captured["rig_calibration"] == {"rms_mm": 0.14}
    assert captured["lens_profile"] == {"profile_name": "iphone_24mm"}
    assert captured["frames"][0]["image_path"] == "shot_01_undist.jpg"
    assert captured["frames"][0]["filename"] == "shot_01_undist.jpg"
    # Caller's original frame dict must not be mutated
    assert orig_frames[0]["filename"] == "shot_01.heic"
    assert "image_path" not in orig_frames[0]
    assert json.loads(out.read_text(encoding="utf-8"))["written_by_2b"] is True


def test_global_rig_calibration_save_load_symlink_rejection_and_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Global rig calibration persists atomically, exposes on /api/rig/status & /api/system, and rejects symlinks."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    assert server._load_global_rig_calibration() is None
    cal = {"status": "green", "reprojection_rms_mm": 0.13, "pose_count": 12}
    saved_path = server._save_global_rig_calibration(cal)
    assert saved_path == (tmp_path / "_rig_calibration.json").resolve()
    assert server._load_global_rig_calibration() == cal

    with TestClient(server.app) as client:
        r_rig = client.get("/api/rig/status")
        assert r_rig.status_code == 200
        assert r_rig.json()["rig_calibration"] == cal

        r_sys = client.get("/api/system")
        assert r_sys.status_code == 200
        assert r_sys.json()["rig_calibration"] == cal

    # Symlink rejection on both load and save
    saved_path.unlink()
    outside = tmp_path / "other.json"
    outside.write_text(json.dumps(cal), encoding="utf-8")
    (tmp_path / "_rig_calibration.json").symlink_to(outside)
    assert server._load_global_rig_calibration() is None
    with pytest.raises(ValueError, match="Refusing symlink"):
        server._save_global_rig_calibration(cal)


def test_global_rig_cal_never_applies_to_non_rig_handheld_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Global rig calibration applies ONLY when >= 6 frames have rig_pose.turntable_deg (never handheld)."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server._save_global_rig_calibration({"status": "green", "reprojection_rms_mm": 0.15})

    caps_hm = parse_engine_capabilities({"abi": 2, "ready": True, "hypermesh_metal_supported": True})

    # 1. Handheld session (no rig_pose on frames) must NOT pick up global rig calibration
    handheld_frames = [{"id": f"h{i}", "analysis": {"pose": {"pose_valid": True}}} for i in range(12)]
    eff_hh, _ = server.resolve_effective_recon_engine(
        "hypermesh",
        engine_caps=caps_hm,
        session_data={},
        selected_frames=handheld_frames,
    )
    assert eff_hh == "realitykit"

    # 2. Motorized rig session (>= 6 frames with rig_pose.turntable_deg) picks up global rig calibration for explicit hypermesh
    rig_frames = [
        {"id": f"r{i}", "rig_pose": {"turntable_deg": float(i * 60), "arm_deg": 20.0}, "analysis": {"pose": {}}}
        for i in range(6)
    ]
    eff_rig, _ = server.resolve_effective_recon_engine(
        "hypermesh",
        engine_caps=caps_hm,
        session_data={},
        selected_frames=rig_frames,
    )
    assert eff_rig == "hypermesh"

    # 3. auto ALWAYS routes to realitykit even with valid global rig calibration
    eff_auto, _ = server.resolve_effective_recon_engine(
        "auto",
        engine_caps=caps_hm,
        session_data={},
        selected_frames=rig_frames,
    )
    assert eff_auto == "realitykit"

    # 4. Invalid (valid=False) global rig calibration is ignored
    server._save_global_rig_calibration({"status": "fail", "valid": False, "rms_mm": 2.4})
    assert server._load_global_rig_calibration() is None
    assert server._load_global_rig_calibration(allow_invalid=True)["valid"] is False
    eff_inv, _ = server.resolve_effective_recon_engine(
        "hypermesh",
        engine_caps=caps_hm,
        session_data={},
        selected_frames=rig_frames,
    )
    assert eff_inv == "realitykit"


def test_hypermesh_depth_mask_sidecars_vision_mask_flag_and_ui_dropdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Manifest auto-wires non-symlink depth/mask sidecars, uses global rig cal fallback, and UI defaults to auto."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    global_cal = {"status": "green", "reprojection_rms_mm": 0.12}
    server._save_global_rig_calibration(global_cal)

    stage_dir = tmp_path / "recon_input"
    (stage_dir / "masks").mkdir(parents=True, exist_ok=True)
    (stage_dir / "shot_01_undist.jpg").write_bytes(b"img1")
    (stage_dir / "shot_01_undist_depth.bin").write_bytes(b"\x00" * 16)
    (stage_dir / "masks" / "shot_01_undist.png").write_bytes(b"png1")

    (stage_dir / "shot_02_undist.jpg").write_bytes(b"img2")
    real_mask = stage_dir / "real_mask.png"
    real_mask.write_bytes(b"png2")
    (stage_dir / "shot_02_undist_mask.png").symlink_to(real_mask)

    captured: Dict[str, Any] = {}

    def _fake_builder(
        frames: Any,
        input_dir: Path,
        output_path: Path,
        *,
        rig_calibration: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        captured["frames"] = frames
        captured["rig_calibration"] = rig_calibration
        doc = {"schema_version": 1, "views": len(frames)}
        output_path.write_text(json.dumps(doc), encoding="utf-8")
        return doc

    fake_mod = types.ModuleType("backend.hypermesh_poses")
    fake_mod.build_hypermesh_poses_manifest = _fake_builder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.hypermesh_poses", fake_mod)

    server._build_and_write_hypermesh_poses_manifest(
        stage_dir=stage_dir,
        session_data={},
        selected_frames=[
            {"id": "f1", "filename": "shot_01.heic"},
            {"id": "f2", "filename": "shot_02.heic"},
        ],
        staged_names={"f1": "shot_01_undist.jpg", "f2": "shot_02_undist.jpg"},
    )
    assert captured["rig_calibration"] == global_cal
    assert captured["frames"][0]["depth_bin_path"] == "shot_01_undist_depth.bin"
    assert captured["frames"][0]["mask_path"] == "masks/shot_01_undist.png"
    assert "mask_path" not in captured["frames"][1], "Symlinked mask sidecar must be skipped"

    # Verify --vision-mask true in server.py hm_cmd and #reconEngine default options in index.html
    repo_root = Path(__file__).resolve().parents[1]
    srv_src = (repo_root / "backend" / "server.py").read_text(encoding="utf-8")
    assert '"--vision-mask", "true"' in srv_src

    html_src = (repo_root / "frontend" / "index.html").read_text(encoding="utf-8")
    assert '<option value="auto" selected>Auto (HyperMesh Metal → RealityKit)</option>' in html_src
    assert '<option value="hypermesh">HyperMesh Metal GPU (Calibrated Rig)</option>' in html_src
    assert '<option value="realitykit" selected>' not in html_src


def test_rig_calibrate_auto_capture_interlocks_409_unhomed_and_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/rig/calibrate auto-capture enforces HTTP 409 when arm is unhomed or Auto-Scan is busy."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    fake_mod = types.ModuleType("backend.rig_kinematics")
    fake_mod.solve_rig_kinematics = lambda obs: {"reprojection_rms_mm": 0.14}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.rig_kinematics", fake_mod)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Cal Interlock"}).json()["id"]

        # Simulate connected rig + connected phone
        monkeypatch.setattr(server.hub.rig, "connected", True)
        monkeypatch.setattr(server.hub, "connected_devices", lambda _sid: [{"role": "single", "name": "iPhone"}])

        # 1. Unhomed arm -> HTTP 409
        monkeypatch.setattr(server.hub.rig, "arm_homed", False)
        monkeypatch.setattr(server.hub, "active_autoscan_session", lambda: None)
        r_unhomed = client.post("/api/rig/calibrate", json={"session_id": sid})
        assert r_unhomed.status_code == 409
        assert "homed" in r_unhomed.json()["detail"].lower()

        # 2. Active Auto-Scan -> HTTP 409
        monkeypatch.setattr(server.hub.rig, "arm_homed", True)
        monkeypatch.setattr(server.hub, "active_autoscan_session", lambda: "other_active_session")
        r_busy = client.post("/api/rig/calibrate", json={"session_id": sid})
        assert r_busy.status_code == 409
        assert "auto-scan" in r_busy.json()["detail"].lower()


def test_rig_calibrate_registers_busy_lock_and_emergency_stops_on_move_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Soren [HIGH] safety: auto-capture registers hub.auto_scans[sid], rejects concurrent 409,
    calls hub.emergency_stop_rig() on mid-calibration move failure, and cleans up in finally.
    """
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    fake_mod = types.ModuleType("backend.rig_kinematics")
    fake_mod.solve_rig_kinematics = lambda obs: {"reprojection_rms_mm": 0.14}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.rig_kinematics", fake_mod)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Cal Safety"}).json()["id"]

    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub, "connected_devices", lambda _sid: [{"role": "single", "name": "iPhone"}])

    estop_calls: List[Optional[str]] = []
    concurrent_409_status: List[int] = []
    move_entered = asyncio.Event()

    async def _fake_estop(*, attempts: int = 3, session_id: Optional[str] = None) -> Dict[str, Any]:
        estop_calls.append(session_id)
        return {"ok": True}

    async def _failing_move(*, turntable_deg: float, arm_deg: float) -> Dict[str, Any]:
        # While rig is moving, hub.auto_scans[sid] MUST be registered so concurrent calls get HTTP 409
        assert sid in server.hub.auto_scans
        assert server.hub.active_autoscan_session() == sid
        move_entered.set()
        try:
            await server.calibrate_rig_kinematics({"session_id": sid})
        except server.HTTPException as exc:
            concurrent_409_status.append(exc.status_code)
        raise RuntimeError("stepper stall mid-calibration")

    monkeypatch.setattr(server.hub, "emergency_stop_rig", _fake_estop)
    monkeypatch.setattr(server.hub.rig, "move", _failing_move)

    async def _run() -> None:
        with pytest.raises(RuntimeError, match="stepper stall mid-calibration"):
            await server.calibrate_rig_kinematics({"session_id": sid})

    asyncio.run(_run())
    assert move_entered.is_set()
    assert concurrent_409_status == [409]
    assert estop_calls == [sid]
    assert sid not in server.hub.auto_scans


def _look_at_world_to_cam(cam_pos: np.ndarray, target: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Build OpenCV world-to-camera (R, t) looking from cam_pos toward target with +Z world up."""
    z_axis = target - cam_pos
    z_axis = z_axis / np.linalg.norm(z_axis)
    up_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    x_axis = np.cross(z_axis, up_world)
    x_axis = x_axis / np.linalg.norm(x_axis)
    y_axis = np.cross(z_axis, x_axis)
    r_mat = np.vstack([x_axis, y_axis, z_axis])
    t_vec = -(r_mat @ cam_pos)
    return r_mat, t_vec


def test_live_visual_hull_auto_masks_captured_frames_without_sidecar(tmp_path: Path) -> None:
    """Auto-masks real thumbnails (GrabCut, zero *_mask.png) and depth sidecars into a valid live OSMB hull."""
    import cv2
    import math

    def _render_synthetic_view(
        w: int,
        h: int,
        k_full: np.ndarray,
        r_mat: np.ndarray,
        t_vec: np.ndarray,
        *,
        box_half_xy: float = 28.0,
        box_h: float = 55.0,
        platter_r: float = 95.0,
        bg_gray: int = 220,
        platter_gray: int = 128,
        obj_gray: int = 25,
    ) -> tuple[np.ndarray, np.ndarray]:
        img = np.full((h, w, 3), bg_gray, dtype=np.uint8)
        depth_m = np.full((h, w), 2.5, dtype=np.float32)

        # Render turntable platter disk at Z = 0
        angles = np.linspace(0.0, 2.0 * math.pi, 64, endpoint=False)
        ring = np.stack([platter_r * np.cos(angles), platter_r * np.sin(angles), np.zeros_like(angles)], axis=1)
        p_c = (ring @ r_mat.T) + t_vec[None, :]
        uv_p = (p_c @ k_full.T)
        uv_p = np.rint(uv_p[:, :2] / uv_p[:, 2:3]).astype(np.int32)
        cv2.fillConvexPoly(img, uv_p, (platter_gray, platter_gray, platter_gray))

        # Project 3D box corners to draw dark object + compute rough depth plane
        corners = np.array(
            [
                [sx * box_half_xy, sy * box_half_xy, sz * box_h]
                for sx in (-1.0, 1.0)
                for sy in (-1.0, 1.0)
                for sz in (0.0, 1.0)
            ],
            dtype=np.float64,
        )
        c_cam = (corners @ r_mat.T) + t_vec[None, :]
        uv_c = c_cam @ k_full.T
        uv_c = np.rint(uv_c[:, :2] / uv_c[:, 2:3]).astype(np.int32)
        hull = cv2.convexHull(uv_c.reshape(-1, 1, 2))
        cv2.fillConvexPoly(img, hull, (obj_gray, obj_gray, obj_gray))

        # Ray-intersect platter plane for realistic depth sidecar
        k_inv = np.linalg.inv(k_full)
        uu, vv = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
        rays = np.stack((uu, vv, np.ones_like(uu)), axis=-1).reshape(-1, 3)
        d_w = (rays @ k_inv.T) @ r_mat
        cam_c = -(r_mat.T @ t_vec)
        dz = d_w[:, 2]
        valid_p = dz < -1e-4
        s_plane = np.where(valid_p, -cam_c[2] / np.where(valid_p, dz, -1.0), 2500.0)
        depth_m = np.where(valid_p & (s_plane > 50.0) & (s_plane < 2500.0), s_plane / 1000.0, 2.5).reshape(h, w).astype(np.float32)
        obj_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(obj_mask, hull, 255)
        obj_depth_m = float(np.mean(c_cam[:, 2]) - 15.0) / 1000.0
        depth_m[obj_mask > 0] = obj_depth_m
        return img, depth_m

    async def _run_cases() -> None:
        # Case 1: Standard & XL presets using ONLY thumbnails (no *_mask.png sidecars!)
        for preset, radius, obj_half, obj_h in (("standard", 240.0, 28.0, 55.0), ("xl_450", 480.0, 55.0, 90.0)):
            sid = f"scan_auto_{preset}"
            sdir = tmp_path / sid
            frames_dir = sdir / "frames"
            thumbs_dir = sdir / "thumbs"
            frames_dir.mkdir(parents=True, exist_ok=True)
            thumbs_dir.mkdir(parents=True, exist_ok=True)

            events: List[Dict[str, Any]] = []

            async def _bc(_sid: str, payload: Dict[str, Any], _ev: List[Dict[str, Any]] = events) -> None:
                _ev.append(payload)

            bc = LiveMeshBroadcaster(_bc, min_interval_s=0.0)
            mgr = LiveVisualHullManager(
                publish_every_n=2,
                host_ram_gb=16.0,
                ram_probe_fn=lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9216.0},
            )
            full_w, full_h = 1280, 960
            k_full = np.array([[980.0, 0.0, full_w * 0.5], [0.0, 980.0, full_h * 0.5], [0.0, 0.0, 1.0]], dtype=np.float64)
            thumb_w, thumb_h = 320, 240
            k_thumb = k_full.copy()
            k_thumb[0, :] *= thumb_w / full_w
            k_thumb[1, :] *= thumb_h / full_h

            platter_r = 190.0 if preset == "xl_450" else 80.0
            for idx, az_deg in enumerate((0.0, 60.0, 120.0, 180.0)):
                az = math.radians(az_deg)
                el = math.radians(32.0)
                cam = np.array([radius * math.cos(el) * math.cos(az), radius * math.cos(el) * math.sin(az), radius * math.sin(el)])
                r_mat, t_vec = _look_at_world_to_cam(cam, np.array([0.0, 0.0, 20.0]))
                thumb_img, _ = _render_synthetic_view(
                    thumb_w, thumb_h, k_thumb, r_mat, t_vec,
                    box_half_xy=obj_half, box_h=obj_h, platter_r=platter_r,
                )
                thumb_p = thumbs_dir / f"f_{idx:02d}.jpg"
                cv2.imwrite(str(thumb_p), thumb_img)
                frame_rec = {
                    "id": f"f_{idx:02d}",
                    "filename": f"f_{idx:02d}.jpg",
                    "analysis": {
                        "width": full_w,
                        "height": full_h,
                        "verdict": "pass",
                        "pose": {
                            "pose_valid": True,
                            "image_size": [full_w, full_h],
                            "K": k_full.tolist(),
                            "T_mat_to_cam": np.vstack([np.hstack([r_mat, t_vec[:, None]]), [0.0, 0.0, 0.0, 1.0]]).tolist(),
                        },
                    },
                    "rig_pose": {"turntable_deg": az_deg, "arm_deg": 32.0},
                }
                await mgr.ingest_frame_now(
                    sid, sdir, frame_rec, thumb_path=thumb_p, mat_preset=preset,
                    coverage_pct=25.0 * (idx + 1), broadcaster=bc,
                )
            await bc.flush(sid)
            loaded = load_live_mesh_osmb(sdir)
            assert loaded is not None, f"Expected live hull OSMB for {preset}"
            meta, gz_bytes = loaded
            assert meta.stage == "hull"
            assert meta.frames_integrated == 4
            raw = gzip.decompress(gz_bytes)
            magic, v_cnt, f_cnt, *_ = OSMB_HEADER_STRUCT.unpack_from(raw, 0)
            assert magic == OSMB_MAGIC and v_cnt >= 8 and f_cnt >= 12
            assert any(e["type"] == "live_mesh_updated" and e["stage"] == "hull" for e in events)

        # Case 2: Tier 1 native depth sidecar separates a black-on-black object above Z=0 platter
        sid_d = "scan_depth_auto"
        sdir_d = tmp_path / sid_d
        frames_d = sdir_d / "frames"
        frames_d.mkdir(parents=True, exist_ok=True)
        events_d: List[Dict[str, Any]] = []

        async def _bcd(_sid: str, payload: Dict[str, Any]) -> None:
            events_d.append(payload)

        bc_d = LiveMeshBroadcaster(_bcd, min_interval_s=0.0)
        mgr_d = LiveVisualHullManager(
            publish_every_n=2,
            host_ram_gb=16.0,
            ram_probe_fn=lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9216.0},
        )
        dw, dh = 160, 120
        k_d = np.array([[120.0, 0.0, dw * 0.5], [0.0, 120.0, dh * 0.5], [0.0, 0.0, 1.0]], dtype=np.float64)
        for idx, az_deg in enumerate((0.0, 90.0)):
            az = math.radians(az_deg)
            el = math.radians(35.0)
            cam = np.array([240.0 * math.cos(el) * math.cos(az), 240.0 * math.cos(el) * math.sin(az), 240.0 * math.sin(el)])
            r_mat, t_vec = _look_at_world_to_cam(cam, np.array([0.0, 0.0, 20.0]))
            # Black object on black platter (RGB has zero contrast; only depth separates them!)
            img_d, depth_m = _render_synthetic_view(
                dw, dh, k_d, r_mat, t_vec, bg_gray=25, platter_gray=25, obj_gray=25
            )
            fp = frames_d / f"d_{idx:02d}.jpg"
            cv2.imwrite(str(fp), img_d)
            depth_m.astype("<f4").tofile(str(frames_d / f"d_{idx:02d}_depth.bin"))
            (frames_d / f"d_{idx:02d}_depth.json").write_text(json.dumps({"width": dw, "height": dh}), encoding="utf-8")
            frame_rec = {
                "id": f"d_{idx:02d}",
                "filename": f"d_{idx:02d}.jpg",
                "analysis": {
                    "width": dw,
                    "height": dh,
                    "verdict": "pass",
                    "pose": {
                        "pose_valid": True,
                        "image_size": [dw, dh],
                        "K": k_d.tolist(),
                        "T_mat_to_cam": np.vstack([np.hstack([r_mat, t_vec[:, None]]), [0.0, 0.0, 0.0, 1.0]]).tolist(),
                    },
                },
            }
            await mgr_d.ingest_frame_now(sid_d, sdir_d, frame_rec, frame_path=fp, mat_preset="standard", broadcaster=bc_d)
        await bc_d.flush(sid_d)
        loaded_d = load_live_mesh_osmb(sdir_d)
        assert loaded_d is not None
        meta_d, gz_d = loaded_d
        assert meta_d.stage == "hull" and meta_d.frames_integrated == 2
        magic, v_cnt, f_cnt, *_ = OSMB_HEADER_STRUCT.unpack_from(gzip.decompress(gz_d), 0)
        assert magic == OSMB_MAGIC and v_cnt >= 8 and f_cnt >= 12

    asyncio.run(_run_cases())


@pytest.mark.parametrize(("part_gray", "platter_gray", "room_gray"), [(25, 128, 220), (150, 40, 70)])
def test_live_auto_mask_keeps_a_tall_part_that_covers_the_far_edge_of_the_platter(
    tmp_path: Path, part_gray: int, platter_gray: int, room_gray: int
) -> None:
    """Without depth data, the live hull used to lose every bit of the part seen in front of the platter's outer edge."""
    import cv2

    w, h = 320, 240
    k_mat = np.array([[320.0, 0.0, w / 2], [0.0, 320.0, h / 2], [0.0, 0.0, 1.0]])
    angles = np.linspace(0.0, 2.0 * np.pi, 64, endpoint=False)
    ring = np.stack([np.cos(angles), np.sin(angles), np.zeros_like(angles)], axis=1)
    for arm_deg in (20.0, 40.0, 60.0):
        el = np.radians(arm_deg)
        cam = 400.0 * np.array([np.cos(el), 0.0, np.sin(el)])
        r_mat, t_vec = _look_at_world_to_cam(cam, np.array([0.0, 0.0, 28.0]))

        def project(pts: np.ndarray, r: np.ndarray = r_mat, t: np.ndarray = t_vec) -> np.ndarray:
            uvw = (pts @ r.T + t) @ k_mat.T
            return np.rint(uvw[:, :2] / uvw[:, 2:]).astype(np.int32)

        img = np.full((h, w, 3), room_gray, dtype=np.uint8)
        cv2.fillConvexPoly(img, project(ring * 100.0), (platter_gray,) * 3)
        column = np.vstack([ring * 25.0, ring * 25.0 + [0.0, 0.0, 80.0]])
        outline = cv2.convexHull(project(column))
        cv2.fillConvexPoly(img, outline, (part_gray,) * 3)
        part = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(part, outline, 1)

        thumb = tmp_path / "tall.jpg"
        cv2.imwrite(str(thumb), img)
        pose = np.vstack([np.hstack([r_mat, t_vec[:, None]]), [0.0, 0.0, 0.0, 1.0]])
        record = {
            "analysis": {
                "pose": {"pose_valid": True, "image_size": [w, h], "K": k_mat.tolist(), "T_mat_to_cam": pose.tolist()}
            }
        }
        mask = _extract_live_foreground_mask(record, session_dir=tmp_path, thumb_path=thumb, mat_preset="standard")
        assert mask is not None
        kept = np.count_nonzero(mask[part > 0]) / np.count_nonzero(part)
        assert kept > 0.95, f"arm {arm_deg}: kept only {kept:.0%} of the part"
        assert np.count_nonzero(mask) < 0.5 * mask.size, "the mask must still leave out most of the photo"
