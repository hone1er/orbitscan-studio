# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Project HyperMesh Wave 2A (Track 2D).

Covers:
- LiveVisualHullManager graceful no-op, RAM-aware grid/worker caps, 3-frame carving publish, eviction
- RAM-pressure deferral (< 3.0 GB free)
- HyperMesh / auto engine routing, pose manifest write, ABI v2 flags, already_calibrated_mm handoff,
  and automatic Turbo RealityKit fallback on non-zero exit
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
from typing import Any, Dict, List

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

    # auto + Metal + rig_calibration -> hypermesh
    eff, note = server.resolve_effective_recon_engine(
        "auto",
        engine_caps=caps_hm,
        session_data=cal_session,
        selected_frames=uncal_frames,
    )
    assert eff == "hypermesh"
    assert "HyperMesh" in note

    # auto + Metal + >= 6 calibrated rig_pose frames -> hypermesh
    eff_rig, _ = server.resolve_effective_recon_engine(
        "auto",
        engine_caps=caps_hm,
        session_data=uncal_session,
        selected_frames=rig_frames,
    )
    assert eff_rig == "hypermesh"

    # auto + no Metal -> realitykit
    eff_no_metal, _ = server.resolve_effective_recon_engine(
        "auto",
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
        # 1. Happy path: engine="auto" with Metal + rig_calibration selects hypermesh
        server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="auto",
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

        # 2. Non-zero exit fallback: engine="hypermesh" exits 1 -> falls back cleanly to Turbo RealityKit (--cad-fast)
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
        assert "--cad-fast" in fb_invocations[1]
        assert "--engine" not in fb_invocations[1]
        assert captured_cal_calls[-1]["already_calibrated_mm"] is False

        job_log = "\n".join(server.hub.active_jobs[sid]["log"])
        assert "falling back" in job_log.lower()
        assert "realitykit" in job_log.lower()
        assert server.hub.active_jobs[sid]["status"] == "completed"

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
