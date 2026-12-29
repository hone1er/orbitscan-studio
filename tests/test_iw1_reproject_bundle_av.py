# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Track IW-1: photo reprojection, fit checks, bundle/review, and Active Vision quotas."""

from __future__ import annotations

import asyncio
import io
import json
import math
from pathlib import Path
import sys
import types
from typing import Any, Dict, Optional

import cv2
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
import trimesh

import backend.active_vision_routes as av_routes
import backend.server as server_mod
from meshkit.bundle import (
    DELIVERABLE_FILES,
    _discover_design_intent_evidence,
    _discover_verification_mcp_context,
    build_review_packet,
    verify_deliverables_bundle,
)
from meshkit.fit import run_fit_checks
from meshkit.ledger import _read_ledger_events, init_run
from meshkit.photo_reproject import (
    _resolve_photo_entries_from_session,
    _segment_photo_foreground_mask,
    reproject_cad_on_photos,
    resolve_canonical_transform_matrix,
)
from meshkit.tools import call_tool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _look_at_w2c(cam_pos: np.ndarray, target: np.ndarray) -> np.ndarray:
    up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    z_axis = np.asarray(target, dtype=np.float64) - np.asarray(cam_pos, dtype=np.float64)
    z_axis /= np.linalg.norm(z_axis)
    if abs(float(np.dot(z_axis, up))) > 0.99:
        up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    x_axis = np.cross(z_axis, up)
    x_axis /= np.linalg.norm(x_axis)
    y_axis = np.cross(z_axis, x_axis)
    y_axis /= np.linalg.norm(y_axis)
    R = np.vstack([x_axis, y_axis, z_axis])
    t = -(R @ np.asarray(cam_pos, dtype=np.float64))
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = R
    T[:3, 3] = t
    return T


def _make_k(width: int = 640, height: int = 480, focal: float = 750.0) -> np.ndarray:
    return np.array(
        [[focal, 0.0, width * 0.5], [0.0, focal, height * 0.5], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )


def _render_box_photo(
    mesh: trimesh.Trimesh,
    K: np.ndarray,
    T_w2c: np.ndarray,
    width: int = 640,
    height: int = 480,
    bg_rgb: tuple[int, int, int] = (232, 234, 238),
    fg_rgb: tuple[int, int, int] = (34, 42, 56),
) -> np.ndarray:
    img = np.empty((height, width, 3), dtype=np.uint8)
    img[:, :] = np.asarray(bg_rgb, dtype=np.uint8)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    verts_cam = (verts @ T_w2c[:3, :3].T) + T_w2c[:3, 3][None, :]
    z = np.maximum(verts_cam[:, 2:3], 1e-6)
    uv = np.hstack(
        [
            K[0, 0] * (verts_cam[:, 0:1] / z) + K[0, 2],
            K[1, 1] * (verts_cam[:, 1:2] / z) + K[1, 2],
        ]
    )
    mask = np.zeros((height, width), dtype=np.uint8)
    for tri in faces:
        if np.all(verts_cam[tri, 2] > 1.0):
            cv2.fillConvexPoly(mask, np.rint(uv[tri]).astype(np.int32), 255)
    img[mask > 0] = np.asarray(fg_rgb, dtype=np.uint8)
    return img


def _make_jpeg_bytes(size: tuple[int, int] = (128, 96), color: tuple[int, int, int] = (90, 120, 150)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_heif_bytes(size: tuple[int, int] = (128, 96), color: tuple[int, int, int] = (80, 140, 180)) -> bytes:
    import pillow_heif

    pillow_heif.register_heif_opener()
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="HEIF")
    return buf.getvalue()


def _make_valid_rig_calibration() -> Dict[str, Any]:
    return {
        "valid": True,
        "status": "green",
        "turntable": {
            "center_mm": [0.0, 0.0, 0.0],
            "axis_unit": [0.0, 0.0, 1.0],
            "rotation_sign": 1.0,
        },
        "elevation_arm": {
            "pivot_mm": [0.0, 0.0, 40.0],
            "axis_unit": [1.0, 0.0, 0.0],
            "rotation_sign": 1.0,
            "angle_scale": 1.0,
            "sag_cos_deg": 0.0,
        },
        "camera_to_arm_extrinsic": {
            "offset_mm": [0.0, -350.0, 0.0],
            "rotation_3x3": [
                [1.0, 0.0, 0.0],
                [0.0, 0.0, 1.0],
                [0.0, -1.0, 0.0],
            ],
        },
        "solved_intrinsics": {
            "K": [[3200.0, 0.0, 2016.0], [0.0, 3200.0, 1512.0], [0.0, 0.0, 1.0]],
            "dist_coeffs": [0.0, 0.0, 0.0, 0.0, 0.0],
            "image_size": [4032, 3024],
        },
        "device_fingerprint": {"zoom_factor": 1.0},
    }


def _reset_rig_state() -> None:
    rig = server_mod.hub.rig
    rig.connected = True
    rig.is_simulated = True
    rig.url = "mock://simulator"
    rig.arm_homed = True
    rig.arm_deg = 25.0
    rig.turntable_deg = 0.0
    rig.led_mask = 0
    rig.busy = False
    rig._stop_requested = False
    server_mod.hub.auto_scans.clear()
    server_mod.hub.auto_scan_tasks.clear()
    server_mod.hub.calibration_state = {"active": False, "phase": "idle"}
    server_mod.hub.active_vision_inspect_waiters.clear()
    server_mod.hub.upload_waiters.clear()
    server_mod.hub.shot_rig_poses.clear()
    av_routes._ACTIVE_VISION_BUSY_SESSION = None
    av_routes._ACTIVE_VISION_ACTIVITY = None


@pytest.fixture
def av_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod, "SCANS_DIR", tmp_path)
    _reset_rig_state()
    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        sid = client.post("/api/sessions", json={"name": "IW1ActiveVision"}).json()["id"]
        yield client, sid, tmp_path / sid
    server_mod.hub.rig.connected = False
    av_routes._ACTIVE_VISION_BUSY_SESSION = None
    av_routes._ACTIVE_VISION_ACTIVITY = None


def _install_upload_mock(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ext: str = ".jpg",
    payload_bytes: Optional[bytes] = None,
) -> None:
    async def fake_broadcast(session_id: str, payload: Dict[str, Any], roles: Optional[set] = None) -> None:
        if payload.get("type") == "fire_shutter":
            pair_id = str(payload["pair_id"])
            img_bytes = payload_bytes if payload_bytes is not None else _make_jpeg_bytes()

            class _FakeUpload:
                filename = f"{pair_id}{ext}"

                def __init__(self, data: bytes) -> None:
                    self._buf = io.BytesIO(data)

                async def read(self, size: int = -1) -> bytes:
                    return self._buf.read(size)

            async def _deliver() -> None:
                await asyncio.sleep(0.01)
                await server_mod._ingest_frame(
                    session_id=session_id,
                    file=_FakeUpload(img_bytes),  # type: ignore[arg-type]
                    pair_id=pair_id,
                    device_name="iPhone Sim",
                    capture_skew_ms=1.0,
                    depth_file=None,
                    depth_meta=None,
                )

            asyncio.create_task(_deliver())

    monkeypatch.setattr(server_mod.hub, "broadcast", fake_broadcast)


# ---------------------------------------------------------------------------
# 1. resolve_canonical_transform_matrix & tools.py wiring
# ---------------------------------------------------------------------------


def test_resolve_canonical_transform_matrix_variants_inversion_and_singular_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    theta = math.radians(30.0)
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = np.array(
        [
            [math.cos(theta), -math.sin(theta), 0.0],
            [math.sin(theta), math.cos(theta), 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    T[:3, 3] = np.array([12.5, -7.25, 4.0], dtype=np.float64)
    T_inv = np.linalg.inv(T)

    # Raw 4x4 list and ndarray
    assert np.allclose(resolve_canonical_transform_matrix(T.tolist()), T)
    assert np.allclose(resolve_canonical_transform_matrix(T), T)
    assert resolve_canonical_transform_matrix(None) is None

    # Forward dictionary keys
    for key in ("canonical_transform_4x4", "scan_raw_to_canonical_4x4", "transform_4x4", "matrix"):
        got = resolve_canonical_transform_matrix({key: T.tolist()})
        assert np.allclose(got, T), f"Failed for key {key}"

    # Inverse-only key automatically inverts canonical_to_scan_raw_4x4 -> scan_raw_to_canonical_4x4
    got_inv = resolve_canonical_transform_matrix({"canonical_to_scan_raw_4x4": T_inv.tolist()})
    assert np.allclose(got_inv, T, atol=1e-9)

    # Forward key takes precedence if both are present
    got_both = resolve_canonical_transform_matrix(
        {"scan_raw_to_canonical_4x4": T.tolist(), "canonical_to_scan_raw_4x4": np.eye(4).tolist()}
    )
    assert np.allclose(got_both, T)

    # Singular matrix rejection on inversion
    singular = np.zeros((4, 4), dtype=np.float64)
    with pytest.raises(ValueError, match="singular"):
        resolve_canonical_transform_matrix({"canonical_to_scan_raw_4x4": singular.tolist()})

    # Non-finite and bad shape rejection
    bad_nan = np.eye(4, dtype=np.float64)
    bad_nan[0, 3] = float("nan")
    with pytest.raises(ValueError, match="finite 4x4"):
        resolve_canonical_transform_matrix({"scan_raw_to_canonical_4x4": bad_nan.tolist()})
    with pytest.raises(ValueError, match="finite 4x4"):
        resolve_canonical_transform_matrix([[1.0, 0.0], [0.0, 1.0]])
    with pytest.raises(ValueError, match="Transform dict"):
        resolve_canonical_transform_matrix({"unrelated": 123})

    # tools.py:scan_confidence also accepts scan_raw_to_canonical_4x4 & canonical_to_scan_raw_4x4
    captured: dict[str, Any] = {}
    fake_prim = types.ModuleType("meshkit.primitive_decomp")

    def fake_mask_conf(path: str, *, canonical_transform_4x4=None, **_kw: Any) -> dict[str, Any]:
        captured["tf"] = canonical_transform_4x4
        return {"ok": True, "trusted_face_fraction": 0.9}

    fake_prim.mask_scan_confidence = fake_mask_conf  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "meshkit.primitive_decomp", fake_prim)

    dummy_stl = tmp_path / "dummy.stl"
    trimesh.creation.box(extents=[10.0, 10.0, 10.0]).export(str(dummy_stl))

    call_tool(
        "scan_confidence",
        path=str(dummy_stl),
        canonical_transform_json=json.dumps({"scan_raw_to_canonical_4x4": T.tolist()}),
    )
    assert np.allclose(captured["tf"], T)

    call_tool(
        "scan_confidence",
        path=str(dummy_stl),
        canonical_transform_json=json.dumps({"canonical_to_scan_raw_4x4": T_inv.tolist()}),
    )
    assert np.allclose(captured["tf"], T, atol=1e-9)


# ---------------------------------------------------------------------------
# 2. Session HEIC -> recon_input fallback, analysis.pose, and symlink guards
# ---------------------------------------------------------------------------


def test_session_heic_recon_input_fallback_analysis_pose_and_symlink_rejection(tmp_path: Path) -> None:
    sdir = tmp_path / "scan_heic"
    frames_dir = sdir / "frames"
    recon_dir = sdir / "recon_input"
    frames_dir.mkdir(parents=True)
    recon_dir.mkdir(parents=True)

    K = _make_k(640, 480, focal=760.0)
    T_w2c = _look_at_w2c(np.array([0.0, -220.0, 75.0]), np.array([0.0, 0.0, 10.0]))

    # Write a converted JPEG in recon_input/ for an iPhone .heic frame (even if frames/ has a placeholder .heic)
    (frames_dir / "shot_001.heic").write_bytes(b"placeholder-heic")
    Image.new("RGB", (640, 480), (180, 180, 180)).save(recon_dir / "shot_001.jpg", format="JPEG")

    # camera_pose lacks R/t and T_world_to_cam -> must fall back to frame["analysis"]["pose"]!
    session_payload = {
        "id": "scan_heic",
        "camera_calibration": {"K": K.tolist(), "width": 640, "height": 480},
        "frames": [
            {
                "filename": "shot_001.heic",
                "camera_pose": {"turntable_deg": 0.0, "arm_deg": 25.0},
                "analysis": {
                    "verdict": "ok",
                    "quality_score": 90.0,
                    "pose": {"T_mat_to_cam": T_w2c.tolist()},
                },
            }
        ],
    }
    (sdir / "session.json").write_text(json.dumps(session_payload), encoding="utf-8")

    entries = _resolve_photo_entries_from_session(sdir, np.array([0.0, 0.0, 10.0]), max_views=4)
    assert len(entries) == 1
    assert entries[0]["photo_path"] == recon_dir / "shot_001.jpg"
    assert entries[0]["pose_source"] == "session.analysis.pose"
    assert np.allclose(entries[0]["R"], T_w2c[:3, :3], atol=1e-6)
    assert np.allclose(entries[0]["t"], T_w2c[:3, 3], atol=1e-6)

    # Direct .heic support when recon_input has no sibling and pillow_heif is importable
    heic_sdir = tmp_path / "scan_direct_heic"
    (heic_sdir / "frames").mkdir(parents=True)
    (heic_sdir / "frames" / "direct_01.heic").write_bytes(_make_heif_bytes((160, 120)))
    (heic_sdir / "session.json").write_text(
        json.dumps(
            {
                "id": "scan_direct_heic",
                "camera_calibration": {"K": K.tolist(), "width": 160, "height": 120},
                "frames": [
                    {
                        "filename": "direct_01.heic",
                        "analysis": {"pose": {"T_world_to_cam": T_w2c.tolist()}},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    direct_entries = _resolve_photo_entries_from_session(heic_sdir, np.array([0.0, 0.0, 10.0]), max_views=4)
    assert len(direct_entries) == 1
    assert direct_entries[0]["photo_path"].name == "direct_01.heic"

    # Symlink rejection on recon_input directory and on recon_input/<stem>.jpg
    outside_jpg = tmp_path / "outside.jpg"
    Image.new("RGB", (64, 48), (10, 20, 30)).save(outside_jpg, format="JPEG")
    (recon_dir / "shot_001.jpg").unlink()
    (recon_dir / "shot_001.jpg").symlink_to(outside_jpg)
    with pytest.raises(ValueError, match="symlink"):
        _resolve_photo_entries_from_session(sdir, np.array([0.0, 0.0, 10.0]), max_views=4)

    (recon_dir / "shot_001.jpg").unlink()
    recon_dir.rmdir()
    outside_dir = tmp_path / "outside_recon"
    outside_dir.mkdir()
    recon_dir.symlink_to(outside_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        _resolve_photo_entries_from_session(sdir, np.array([0.0, 0.0, 10.0]), max_views=4)


# ---------------------------------------------------------------------------
# 3. Full-platter mask rejection vs explicit mask retention & GrabCut fallback
# ---------------------------------------------------------------------------


def test_platter_mask_ignored_on_auto_discovery_vs_explicit_retained_and_grabcut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mesh = trimesh.creation.box(extents=[50.0, 80.0, 20.0])
    mesh.apply_translation([0.0, 0.0, 10.0])
    cad_stl = tmp_path / "part.stl"
    mesh.export(str(cad_stl))

    shrunk = trimesh.creation.box(extents=[32.0, 52.0, 20.0])
    shrunk.apply_translation([0.0, 0.0, 10.0])
    shrunk_stl = tmp_path / "shrunk.stl"
    shrunk.export(str(shrunk_stl))

    w, h = 640, 480
    K = _make_k(w, h, focal=760.0)
    T_w2c = _look_at_w2c(np.array([0.0, -230.0, 85.0]), np.array([0.0, 0.0, 10.0]))
    photo_rgb = _render_box_photo(mesh, K, T_w2c, w, h)

    # Session with a full-platter auto-discovered mask (> 65% coverage)
    sdir = tmp_path / "sess_platter"
    (sdir / "frames").mkdir(parents=True)
    (sdir / "masks").mkdir(parents=True)
    Image.fromarray(photo_rgb, mode="RGB").save(sdir / "frames" / "view_01.png")

    platter_mask = np.full((h, w), 255, dtype=np.uint8)
    platter_mask[:10, :] = 0  # ~98% coverage
    Image.fromarray(platter_mask, mode="L").save(sdir / "masks" / "view_01.png")

    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": "sess_platter",
                "camera_calibration": {"K": K.tolist(), "width": w, "height": h},
                "frames": [{"filename": "view_01.png", "camera_pose": {"T_world_to_cam": T_w2c.tolist()}}],
            }
        ),
        encoding="utf-8",
    )

    rep_auto = reproject_cad_on_photos(cad_stl, tmp_path / "auto_out.png", session_dir=sdir, max_views=2)
    v0 = rep_auto["views"][0]
    assert v0["mask_rejected_reason"] == "platter_mask_ignored"
    assert v0["mask_source"] == "grabcut_chroma"
    assert v0["silhouette_iou"] is not None and v0["silhouette_iou"] >= 0.90
    assert rep_auto["verdict"] == "pass"

    # Shrunk CAD on the same photo must STILL fail (proving cad_mask is NOT seeded as sure-FG!)
    rep_shrunk = reproject_cad_on_photos(shrunk_stl, tmp_path / "shrunk_out.png", session_dir=sdir, max_views=2)
    assert rep_shrunk["views"][0]["mask_source"] == "grabcut_chroma"
    assert rep_shrunk["views"][0]["silhouette_iou"] is not None and rep_shrunk["views"][0]["silhouette_iou"] < 0.72
    assert rep_shrunk["verdict"] == "fail"

    # Border-touching mask (< 65% area, touching 3 borders, area > 2.2*cad_area, IoU < 0.45) is also ignored
    border_mask = np.zeros((h, w), dtype=np.uint8)
    border_mask[int(h * 0.42) :, :] = 255  # 58% of image, touches left, right, bottom borders
    border_mask_path = tmp_path / "border_platter.png"
    Image.fromarray(border_mask, mode="L").save(border_mask_path)

    # Build a small centered cad_mask (~10% of image)
    cad_mask = np.zeros((h, w), dtype=bool)
    cad_mask[160:310, 230:410] = True
    _, src_border, reason_border = _segment_photo_foreground_mask(
        photo_rgb,
        cad_mask,
        border_mask_path,
        None,
        auto_discovered_mask=True,
    )
    assert reason_border == "platter_mask_ignored"
    assert src_border == "grabcut_chroma"

    # Explicit mask passed in photo_entries MUST remain respected even with > 65% coverage
    rep_explicit = reproject_cad_on_photos(
        cad_stl,
        tmp_path / "explicit_out.png",
        photo_entries=[
            {
                "photo_path": str(sdir / "frames" / "view_01.png"),
                "K": K.tolist(),
                "T_world_to_cam": T_w2c.tolist(),
                "mask_path": str(sdir / "masks" / "view_01.png"),
            }
        ],
    )
    assert rep_explicit["views"][0]["mask_source"] == "provided"
    assert rep_explicit["views"][0]["mask_rejected_reason"] is None

    # Graceful fallback to auto_border_chroma if cv2.grabCut raises
    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise cv2.error("simulated grabcut failure")

    monkeypatch.setattr(cv2, "grabCut", _boom)
    fb_mask, fb_src, _ = _segment_photo_foreground_mask(
        photo_rgb,
        cad_mask,
        None,
        None,
        auto_discovered_mask=False,
    )
    assert fb_mask is not None
    assert fb_src == "auto_border_chroma"


# ---------------------------------------------------------------------------
# 4. fit.py: empty checks=[] returns clean passing skipped verdict
# ---------------------------------------------------------------------------


def test_run_fit_checks_empty_returns_clean_skipped_pass_and_records_pass_in_ledger(tmp_path: Path) -> None:
    stl = tmp_path / "part.stl"
    trimesh.creation.box(extents=[30.0, 30.0, 15.0]).export(str(stl))

    res = run_fit_checks(stl, [])
    assert res["passed"] is True
    assert res["ok"] is True
    assert res["skipped"] is True
    assert res["skip_reason"] == "No fit_checks declared in spec."
    assert res["blocking"] == []
    assert res["checks"] == []
    assert res["input_files"] == []
    assert res["path"] == str(stl)

    # Recorded qa_fit with empty spec fit_checks writes passed=True to ledger.jsonl (never passed=False!)
    run_dir = tmp_path / "run"
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "part_name": "Simple Block",
                "mode": "new_design",
                "prefix": "part",
                "min_wall_mm": 2.0,
                "expected_bodies": 1,
                "deliverables": ["mesh"],
                "dimensions": [{"name": "w", "value_mm": 30.0, "tag": "measured", "source": "caliper"}],
                "fit_checks": [],
            }
        ),
        encoding="utf-8",
    )
    init_run(run_dir, "Simple Block", [str(stl)], spec_path=str(spec_path), builder="builder-1")
    tool_res = call_tool("qa_fit", path=str(stl), spec_path=str(spec_path), run_dir=str(run_dir))
    assert tool_res["passed"] is True
    assert tool_res["ok"] is True
    assert tool_res["skipped"] is True

    events = _read_ledger_events(run_dir)
    fit_events = [e for e in events if e.get("event") == "check" and e.get("tool") == "qa_fit"]
    assert len(fit_events) == 1
    assert fit_events[0]["passed"] is True
    assert fit_events[0]["blocking"] == []


# ---------------------------------------------------------------------------
# 5. bundle.py: preview.stl, photo_reproject.png, auto sheets, cad_shots_used
# ---------------------------------------------------------------------------


def test_bundle_preview_stl_photo_reproject_sheets_and_cad_shots_preference(tmp_path: Path) -> None:
    assert DELIVERABLE_FILES["preview_stl"][0][0] == ("{p} - preview.stl", "preview.stl", "{p}_preview.stl")

    sdir = tmp_path / "scans" / "scan_bundle_iw1"
    cad_job_dir = sdir / "cad_job"
    out_dir = cad_job_dir / "cad_01"
    work_dir = out_dir / "work"
    run_dir = out_dir / "run"
    work_dir.mkdir(parents=True)
    run_dir.mkdir(parents=True)

    mesh = trimesh.creation.box(extents=[40.0, 40.0, 15.0])
    mesh.apply_translation([0.0, 0.0, 7.5])
    mesh_path = out_dir / "bracket.stl"
    mesh.export(str(mesh_path))
    # Plain preview.stl satisfies preview_stl deliverable
    preview_stl = out_dir / "preview.stl"
    mesh.export(str(preview_stl))

    spec_path = out_dir / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "part_name": "Bracket",
                "mode": "new_design",
                "prefix": "bracket",
                "min_wall_mm": 2.0,
                "expected_bodies": 1,
                "deliverables": ["mesh", "preview_stl"],
                "dimensions": [{"name": "w", "value_mm": 40.0, "tag": "measured", "source": "caliper"}],
                "fit_checks": [],
            }
        ),
        encoding="utf-8",
    )
    init_run(run_dir, "Bracket", [str(mesh_path)], spec_path=str(spec_path), builder="builder-1")
    assert call_tool("qa_preflight", path=str(mesh_path), spec_path=str(spec_path), run_dir=str(run_dir))["passed"]

    # verify_deliverables_bundle locates preview.stl cleanly (no "Missing deliverable" for preview_stl!)
    bundle = verify_deliverables_bundle(out_dir, run_dir=run_dir, require_review=False)
    assert bundle["found"]["preview_stl"] == str(preview_stl)
    assert not any("preview.stl" in m for m in bundle["missing"])

    # Standard review PNGs + photo_reproject.png + symlink & 0-byte guards
    reproj_png = work_dir / "photo_reproject.png"
    corners_png = work_dir / "bracket_corners.png"
    compare_png = out_dir / "bracket_compare.png"
    vs_scan_png = out_dir / "cad_vs_scan_views.png"
    hero_png = out_dir / "bracket_hero.png"
    for p in (reproj_png, corners_png, compare_png, vs_scan_png, hero_png):
        Image.new("RGB", (64, 48), (40, 80, 120)).save(p)

    # Zero-byte and symlinked PNGs must be ignored
    zero_png = work_dir / "empty_views.png"
    zero_png.write_bytes(b"")
    outside_png = tmp_path / "outside_secret.png"
    Image.new("RGB", (32, 32), (255, 0, 0)).save(outside_png)
    sym_png = out_dir / "sym_corners.png"
    sym_png.symlink_to(outside_png)

    di = _discover_design_intent_evidence(out_dir)
    assert str(reproj_png.resolve()) in di["photo_reproject_pngs"]

    # Session with split active_vision_cad_shots_used=0 while legacy active_vision_shots_used=15 (from NBV)
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": "scan_bundle_iw1",
                "active_vision_armed": True,
                "active_vision_shots_used": 15,
                "active_vision_cad_shots_used": 0,
                "active_vision_nbv_shots_used": 15,
                "active_vision_max_shots": 12,
            }
        ),
        encoding="utf-8",
    )
    vt = _discover_verification_mcp_context(out_dir)
    assert vt["shots_used"] == 0
    assert vt["shots_remaining"] == 12

    # Legacy session without active_vision_cad_shots_used falls back to active_vision_shots_used
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": "scan_bundle_iw1",
                "active_vision_armed": True,
                "active_vision_shots_used": 4,
                "active_vision_max_shots": 12,
            }
        ),
        encoding="utf-8",
    )
    vt_legacy = _discover_verification_mcp_context(out_dir)
    assert vt_legacy["shots_used"] == 4
    assert vt_legacy["shots_remaining"] == 8

    # build_review_packet auto-populates standard review sheets deduplicated, excluding 0-byte & symlinks
    pkt_json = run_dir / "review.json"
    build_review_packet(run_dir, out_dir, pkt_json)
    pkt = json.loads(pkt_json.read_text(encoding="utf-8"))
    sheets = pkt["sheets"]
    assert len(sheets) == len(set(sheets))
    for expected_p in (reproj_png, corners_png, compare_png, vs_scan_png, hero_png):
        assert str(expected_p.resolve()) in sheets
    assert str(zero_png.resolve()) not in sheets
    assert str(outside_png.resolve()) not in sheets


# ---------------------------------------------------------------------------
# 6. active_vision_routes.py: split quotas, legacy fallback, .jpg + camera_pose
# ---------------------------------------------------------------------------


def test_active_vision_split_quotas_nbv_does_not_consume_cad_budget(
    av_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, sid, sdir = av_client
    _install_upload_mock(monkeypatch, ext=".jpg")

    arm = client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True},
    )
    assert arm.status_code == 200, arm.text
    arm_body = arm.json()
    assert arm_body["cad_shots_used"] == 0
    assert arm_body["nbv_shots_used"] == 0
    assert arm_body["total_shots_used"] == 0
    assert arm_body["cad_shots_remaining"] == 12
    assert arm_body["nbv_shots_remaining"] == 24

    # Run 12 mesh_nbv shots via /execute-nbv (fills legacy 12-shot count completely!)
    views_12 = [{"turntable_deg": float(i * 30), "arm_deg": 35.0, "settle_ms": 0} for i in range(12)]
    nbv_resp = client.post(
        f"/api/sessions/{sid}/active-vision/execute-nbv",
        json={"views": views_12, "max_views": 12, "settle_ms": 0},
    )
    assert nbv_resp.status_code == 200, nbv_resp.text
    nbv_body = nbv_resp.json()
    assert nbv_body["captured_count"] == 12
    assert nbv_body["shots_used"] == 12
    assert nbv_body["nbv_shots_used"] == 12
    assert nbv_body["cad_shots_used"] == 0
    assert nbv_body["total_shots_used"] == 12
    assert nbv_body["cad_shots_remaining"] == 12
    assert nbv_body["nbv_shots_remaining"] == 12

    # cad_inspect MUST STILL SUCCEED (mesh_nbv NEVER consumed cad_inspect shots!)
    cad_resp = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 45.0, "arm_deg": 30.0, "purpose": "cad_inspect", "settle_ms": 0},
    )
    assert cad_resp.status_code == 200, cad_resp.text
    cad_body = cad_resp.json()
    assert cad_body["shots_used"] == 1
    assert cad_body["shots_remaining"] == 11
    assert cad_body["cad_shots_used"] == 1
    assert cad_body["nbv_shots_used"] == 12
    assert cad_body["total_shots_used"] == 13
    assert cad_body["cad_shots_remaining"] == 11
    assert cad_body["nbv_shots_remaining"] == 12

    # Verify /status exposes all split fields
    st = client.get(f"/api/sessions/{sid}/active-vision/status").json()
    assert st["cad_shots_used"] == 1
    assert st["nbv_shots_used"] == 12
    assert st["total_shots_used"] == 13
    assert st["cad_shots_remaining"] == 11
    assert st["nbv_shots_remaining"] == 12
    assert st["shots_used"] == 13

    # Verify /budget exposes all split fields and reset_counter clears BOTH split counters & legacy counter
    bud = client.post(
        f"/api/sessions/{sid}/active-vision/budget",
        json={"max_shots": 20, "reset_counter": True},
    )
    assert bud.status_code == 200, bud.text
    bud_body = bud.json()
    assert bud_body["shots_used"] == 0
    assert bud_body["cad_shots_used"] == 0
    assert bud_body["nbv_shots_used"] == 0
    assert bud_body["total_shots_used"] == 0
    assert bud_body["cad_shots_remaining"] == 20
    assert bud_body["nbv_shots_remaining"] == 20

    persisted = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert persisted["active_vision_shots_used"] == 0
    assert persisted["active_vision_cad_shots_used"] == 0
    assert persisted["active_vision_nbv_shots_used"] == 0

    # Legacy session fallback (only active_vision_shots_used set, no split keys)
    persisted.pop("active_vision_cad_shots_used", None)
    persisted.pop("active_vision_nbv_shots_used", None)
    persisted["active_vision_shots_used"] = 12
    persisted["active_vision_max_shots"] = 12
    persisted["active_vision_max_shots_explicit"] = False
    (sdir / "session.json").write_text(json.dumps(persisted, indent=2), encoding="utf-8")

    st_leg = client.get(f"/api/sessions/{sid}/active-vision/status").json()
    assert st_leg["cad_shots_used"] == 12
    assert st_leg["nbv_shots_used"] == 12
    assert st_leg["cad_shots_remaining"] == 0
    assert st_leg["nbv_shots_remaining"] == 12
    assert (
        client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 0.0, "arm_deg": 30.0, "purpose": "cad_inspect", "settle_ms": 0},
        ).status_code
        == 429
    )


def test_active_vision_cad_inspect_jpg_conversion_and_camera_pose_metadata(
    av_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, sid, sdir = av_client
    client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True},
    )

    # 1. Without rig calibration + JPEG upload: jpg_saved_path == saved_path, camera_pose is None
    _install_upload_mock(monkeypatch, ext=".jpg", payload_bytes=_make_jpeg_bytes((160, 120)))
    r_jpg = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 30.0, "arm_deg": 40.0, "zoom_factor": 2.0, "purpose": "cad_inspect", "settle_ms": 0},
    )
    assert r_jpg.status_code == 200, r_jpg.text
    b_jpg = r_jpg.json()
    assert b_jpg["jpg_filename"] == b_jpg["filename"]
    assert b_jpg["jpg_saved_path"] == b_jpg["saved_path"]
    assert b_jpg["camera_pose"] is None
    meta_jpg = json.loads((sdir / b_jpg["meta_path"]).read_text(encoding="utf-8"))
    assert meta_jpg["jpg_filename"] == b_jpg["filename"]
    assert meta_jpg["jpg_saved_path"] == b_jpg["saved_path"]
    assert meta_jpg["camera_pose"] is None

    # 2. With valid rig calibration + HEIC upload: converts sibling .jpg atomically and solves camera_pose!
    sess_path = sdir / "session.json"
    sess_doc = json.loads(sess_path.read_text(encoding="utf-8"))
    sess_doc["rig_calibration"] = _make_valid_rig_calibration()
    sess_path.write_text(json.dumps(sess_doc, indent=2), encoding="utf-8")

    _install_upload_mock(monkeypatch, ext=".heic", payload_bytes=_make_heif_bytes((200, 150)))
    r_heic = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 60.0, "arm_deg": 35.0, "zoom_factor": 2.0, "purpose": "cad_inspect", "settle_ms": 0},
    )
    assert r_heic.status_code == 200, r_heic.text
    b_heic = r_heic.json()
    assert b_heic["filename"].endswith(".heic")
    assert b_heic["jpg_filename"] == f"{Path(b_heic['filename']).stem}.jpg"
    assert b_heic["jpg_saved_path"] == f"cad_job/active_closeups/{b_heic['jpg_filename']}"
    jpg_on_disk = sdir / b_heic["jpg_saved_path"]
    assert jpg_on_disk.is_file() and not jpg_on_disk.is_symlink()
    with Image.open(jpg_on_disk) as im:
        assert im.format == "JPEG"
        assert im.size == (200, 150)

    cp = b_heic["camera_pose"]
    assert isinstance(cp, dict)
    assert np.asarray(cp["K"]).shape == (3, 3)
    assert np.asarray(cp["R"]).shape == (3, 3)
    assert np.asarray(cp["t"]).shape == (3,)
    assert np.asarray(cp["T_world_to_cam"]).shape == (4, 4)
    assert cp["zoom_factor"] == pytest.approx(2.0)
    assert cp["image_size"] == [200, 150]

    # Verify *_meta.json persists the exact same jpg_* and camera_pose fields
    meta_heic = json.loads((sdir / b_heic["meta_path"]).read_text(encoding="utf-8"))
    assert meta_heic["jpg_filename"] == b_heic["jpg_filename"]
    assert meta_heic["jpg_saved_path"] == b_heic["jpg_saved_path"]
    assert meta_heic["camera_pose"] == cp


def test_audit_hardening_ancestors_max_views_and_legacy_delta(tmp_path: Path) -> None:
    """Verify ancestor symlink rejection, max_views upper bound, and legacy-delta review packet shots."""
    from meshkit import bundle, photo_reproject, tools as mk_tools

    # 1. tools._load_json_arg rejects deeper symlinked ancestor directories
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    real_json = real_dir / "data.json"
    real_json.write_text("{}", encoding="utf-8")
    sym_parent = tmp_path / "sym_parent"
    sym_parent.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink ancestor"):
        mk_tools._load_json_arg(str(sym_parent / "data.json"), "photos_json")

    # 2. photo_reproject enforces max_views <= 24 and rejects deeper symlinked ancestors
    cad_stl = tmp_path / "cad.stl"
    trimesh.creation.box(extents=(20.0, 20.0, 20.0)).export(str(cad_stl), file_type="stl")
    photo_p = real_dir / "view.png"
    Image.new("RGB", (64, 64), (120, 120, 120)).save(photo_p)
    entry = {"photo_path": str(photo_p), "K": [[60, 0, 32], [0, 60, 32], [0, 0, 1]], "R": np.eye(3).tolist(), "t": [0, 0, 80]}

    with pytest.raises(ValueError, match="24"):
        photo_reproject.reproject_cad_on_photos(cad_stl, tmp_path / "out.png", photo_entries=[entry], max_views=25)

    with pytest.raises(ValueError, match="ancestor"):
        photo_reproject.reproject_cad_on_photos(cad_stl, sym_parent / "nested" / "out.png", photo_entries=[entry])

    bad_entry = {**entry, "photo_path": str(sym_parent / "view.png")}
    with pytest.raises(ValueError, match="ancestor"):
        photo_reproject.reproject_cad_on_photos(cad_stl, tmp_path / "ok_out.png", photo_entries=[bad_entry])

    # 3. bundle._discover_verification_mcp_context includes unattributed legacy delta
    sess_dir = tmp_path / "session_partial"
    job_dir = sess_dir / "cad_job" / "job_1"
    job_dir.mkdir(parents=True)
    (sess_dir / "session.json").write_text(
        json.dumps(
            {
                "id": "session_partial",
                "active_vision_armed": True,
                "active_vision_cad_shots_used": 2,
                "active_vision_nbv_shots_used": 1,
                "active_vision_shots_used": 5,
            }
        ),
        encoding="utf-8",
    )
    ctx = bundle._discover_verification_mcp_context(job_dir)
    assert ctx["shots_used"] == 4
