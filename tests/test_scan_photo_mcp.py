# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for always-on scan-photo access and on-demand list_scan_photos / fetch_scan_photo MCP tools."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import sys

from PIL import Image
import pytest

from backend import cad_agent, mcp_mesh_tools
from backend.cad_agent.prompts import _build_resume_handoff_prompt, _build_workspace_manifest


def _jpeg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (320, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


@pytest.fixture()
def photo_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path]:
    scans_dir = tmp_path / "scans"
    sid = "scan_photo_demo"
    sdir = scans_dir / sid
    (sdir / "frames").mkdir(parents=True)
    (sdir / "reference_photos").mkdir(parents=True)
    (sdir / "cad_job" / "active_closeups").mkdir(parents=True)

    # Seed 3 scan frames (frame #1 = underside at pass 2, frame #2 = front, frame #3 = high back)
    (sdir / "frames" / "f_001.jpg").write_bytes(_jpeg_bytes((220, 40, 40), (640, 480)))
    (sdir / "frames" / "f_002.jpg").write_bytes(_jpeg_bytes((40, 220, 40), (640, 480)))
    (sdir / "frames" / "f_003.jpg").write_bytes(_jpeg_bytes((40, 40, 220), (640, 480)))
    (sdir / "reference_photos" / "ref_caliper.jpg").write_bytes(_jpeg_bytes((220, 220, 40), (400, 300)))
    (sdir / "cad_job" / "active_closeups" / "cu_boss.jpg").write_bytes(_jpeg_bytes((180, 40, 220), (400, 300)))
    (sdir / "cad_job" / "active_closeups" / "cu_boss_meta.json").write_text(
        json.dumps({"purpose": "cad_inspect", "target_xyz_mm": [10.0, 2.0, 5.0], "zoom_factor": 2.0, "torch": True}),
        encoding="utf-8",
    )

    meta = {
        "id": sid,
        "frames": [
            {
                "id": "frame_first",
                "filename": "f_001.jpg",
                "scan_pass": 1,
                "rig_pose": {"ring": 1, "turntable_deg": 0.0, "arm_deg": 15.0},
                "analysis": {"verdict": "pass", "quality": {"sharpness_global": 180.5}, "pose": {"azimuth_deg": 0.0, "elevation_deg": 15.0, "detected_markers": 8}},
            },
            {
                "id": "frame_front",
                "filename": "f_002.jpg",
                "scan_pass": 1,
                "rig_pose": {"ring": 2, "turntable_deg": 90.0, "arm_deg": 35.0},
                "analysis": {"verdict": "warn", "quality": {"sharpness_global": 95.0}, "pose": {"azimuth_deg": 90.0, "elevation_deg": 35.0, "detected_markers": 5}},
            },
            {
                "id": "frame_pass2",
                "filename": "f_003.jpg",
                "scan_pass": 2,
                "rig_pose": {"ring": 1, "turntable_deg": 180.0, "arm_deg": 60.0},
                "analysis": {"verdict": "pass", "quality": {"sharpness_global": 210.0}, "pose": {"azimuth_deg": 180.0, "elevation_deg": 60.0, "detected_markers": 10}},
            },
        ],
    }
    (sdir / "session.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    monkeypatch.setenv("ORBITSCAN_SCANS_DIR", str(scans_dir))
    return sid, sdir


def test_list_scan_photos_all_sources_and_filters(photo_session: tuple[str, Path]) -> None:
    sid, _ = photo_session
    res_all = mcp_mesh_tools.list_scan_photos(sid)
    assert res_all["total_scan_frames"] == 3
    assert res_all["total_reference_photos"] == 1
    assert res_all["total_active_closeups"] == 1
    assert res_all["returned_count"] == 5

    res_p2 = mcp_mesh_tools.list_scan_photos(sid, source="scan_frames", scan_pass=2)
    assert res_p2["returned_count"] == 1
    assert res_p2["photos"][0]["frame_id"] == "frame_pass2"

    res_az = mcp_mesh_tools.list_scan_photos(sid, source="scan_frames", target_azimuth_deg=92.0, azimuth_tolerance_deg=15.0)
    assert res_az["returned_count"] == 1
    assert res_az["photos"][0]["filename"] == "f_002.jpg"

    res_el = mcp_mesh_tools.list_scan_photos(sid, source="scan_frames", max_elevation_deg=20.0, verdict="pass")
    assert res_el["returned_count"] == 1
    assert res_el["photos"][0]["photo_number"] == 1


def test_fetch_scan_photo_selectors_and_mcp_native_image_block(photo_session: tuple[str, Path]) -> None:
    sid, sdir = photo_session

    # 1. photo_number=1 fetches the first scan photo
    r1 = mcp_mesh_tools.fetch_scan_photo(sid, photo_number=1, max_dim=256)
    assert r1["orig_filename"] == "f_001.jpg"
    assert r1["photo"]["photo_number"] == 1
    assert Path(r1["saved_path"]).is_file()
    assert r1["width"] <= 256 and r1["height"] <= 256
    assert "_mcp_image_content" in r1

    # 2. photo_number=-1 fetches the last scan photo
    r_last = mcp_mesh_tools.fetch_scan_photo(sid, photo_number=-1)
    assert r_last["orig_filename"] == "f_003.jpg"

    # 3. By nearest azimuth/elevation
    r_pose = mcp_mesh_tools.fetch_scan_photo(sid, target_azimuth_deg=88.0, target_elevation_deg=34.0)
    assert r_pose["orig_filename"] == "f_002.jpg"

    # 4. Reference photos & active close-ups
    r_ref = mcp_mesh_tools.fetch_scan_photo(sid, source="reference_photos", photo_number=1)
    assert r_ref["orig_filename"] == "ref_caliper.jpg"
    r_cu = mcp_mesh_tools.fetch_scan_photo(sid, source="active_closeups", filename="cu_boss.jpg")
    assert r_cu["orig_filename"] == "cu_boss.jpg"

    # 5. JSON-RPC tools/call emits text metadata + native image block without bloating text JSON
    rpc = mcp_mesh_tools._handle_jsonrpc_message({
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": "fetch_scan_photo", "arguments": {"session_id": sid, "photo_number": 1}},
    })
    assert rpc is not None
    content = rpc["result"]["content"]
    assert len(content) == 2
    assert content[0]["type"] == "text"
    assert "_mcp_image_content" not in content[0]["text"]
    assert content[1]["type"] == "image"
    assert content[1]["mimeType"] == "image/jpeg"
    assert len(base64.b64decode(content[1]["data"])) > 100
    assert "_mcp_image_content" not in rpc["result"]["structuredContent"]

    # 6. CLI mode strips _mcp_image_content cleanly
    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        rc = mcp_mesh_tools.main(["--cli", "fetch_scan_photo", "--args", json.dumps({"session_id": sid, "photo_number": 1})])
    finally:
        sys.stdout = old_stdout
    assert rc == 0
    parsed = json.loads(buf.getvalue())
    assert "_mcp_image_content" not in parsed
    assert Path(parsed["saved_path"]).is_relative_to(sdir)


def test_fetch_scan_photo_blocks_symlinks_and_path_escape(photo_session: tuple[str, Path], tmp_path: Path) -> None:
    sid, sdir = photo_session
    outside = tmp_path / "secret.jpg"
    outside.write_bytes(_jpeg_bytes((1, 2, 3)))
    link_path = sdir / "frames" / "evil_link.jpg"
    link_path.symlink_to(outside)

    with pytest.raises((FileNotFoundError, ValueError)):
        mcp_mesh_tools.fetch_scan_photo(sid, filename="evil_link.jpg")

    with pytest.raises(ValueError):
        mcp_mesh_tools.fetch_scan_photo(sid, photo_number=1, out_path=str(tmp_path / "escape.jpg"))


def test_prompts_and_manifest_expose_scan_photo_mcp_by_default(tmp_path: Path) -> None:
    from backend.cad_agent.prompts import _build_direct_cad_system_prompt
    import asyncio

    job_dir = tmp_path / "job"
    job_dir.mkdir(parents=True)
    sheet = job_dir / "scan_photos_sheet.png"
    sheet.write_bytes(b"png")
    manifest = _build_workspace_manifest(job_dir)
    assert "opt-in" not in manifest.lower()
    assert "scan_photos_sheet.png" in manifest

    _, sys_prompt, _ = asyncio.run(_build_direct_cad_system_prompt("solidcraft"))
    assert "request_part_flip" in sys_prompt
    assert "prefer requesting a flip over guessing" in sys_prompt.lower()

    resume_prompt = _build_resume_handoff_prompt(
        scan_id="scan_abc",
        mesh_rel="scans/scan_abc/output/calibrated_part_mm.stl",
        job_dir=job_dir,
        out_dir=tmp_path / "out",
        part_name="Cover",
        material="PETG",
        cad_adapter="solidcraft",
        prev_provider="anthropic",
        prev_model="claude-sonnet-5-5",
        checkpoint={"files": []},
        require_review=True,
    )
    assert "list_scan_photos" in resume_prompt
    assert "fetch_scan_photo" in resume_prompt
    assert "request_part_flip" in resume_prompt
    assert "flipping over guessing" in resume_prompt.lower()

    # Resume consent defaults ON across cloud providers when omitted, but honors explicit False
    allow, consented = cad_agent._resolve_resume_scan_photo_consent(
        {"include_scan_photos": True, "scan_photos_consented_providers": ["ollama"]},
        prev_provider="ollama",
        new_provider="anthropic",
        raw_payload={},
    )
    assert allow is True and "anthropic" in consented

    allow_off, consented_off = cad_agent._resolve_resume_scan_photo_consent(
        {"include_scan_photos": True, "scan_photos_consented_providers": ["ollama"]},
        prev_provider="ollama",
        new_provider="anthropic",
        raw_payload={"include_scan_photos": False},
    )
    assert allow_off is False and consented_off == []
