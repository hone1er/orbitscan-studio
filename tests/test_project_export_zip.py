# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for GET /api/sessions/{session_id}/export-zip project archive download."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
import trimesh

from backend import auth_matrix
import backend.server as server


def _seed_export_session(scans_dir: Path, sid: str, *, name: str = "Hobbit Bucket", with_files: bool = True) -> Path:
    sdir = scans_dir / sid
    sdir.mkdir(parents=True, exist_ok=True)
    if with_files:
        (sdir / "frames").mkdir()
        (sdir / "frames" / "f001.jpg").write_bytes(b"\xff\xd8\xff\xd9")
        (sdir / "frames" / "f001_depth.bin").write_bytes(b"\x00" * 16)
        (sdir / "frames" / "f001_depth.json").write_text("{}", encoding="utf-8")
        (sdir / "cad_job" / "active_closeups").mkdir(parents=True)
        (sdir / "cad_job" / "active_closeups" / "av_cad_01.heic").write_bytes(b"heicdata")
        (sdir / "ref_photos").mkdir()
        (sdir / "ref_photos" / "ref_01.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (sdir / "output").mkdir()
        trimesh.creation.box((20, 20, 20)).export(sdir / "output" / "calibrated_part_mm.stl")
        (sdir / "output" / "preview_viewport_123.stl.osmb").write_bytes(b"osmb")
        (sdir / "output" / "temp_file.tmp").write_bytes(b"tmp")
    (sdir / "session.json").write_text(
        json.dumps({"id": sid, "name": name, "frames": []}),
        encoding="utf-8",
    )
    return sdir


def test_export_project_zip_contents_compression_headers_and_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    outside_dir = tmp_path / "outside"
    scans_dir.mkdir()
    outside_dir.mkdir()
    secret_file = outside_dir / "secret.jpg"
    secret_file.write_bytes(b"secret")

    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    sid = "scan_zip_01"
    sdir = _seed_export_session(scans_dir, sid, name='../evil"name\r\n! ')

    # Plant symlinks (file + dir) — both MUST be silently skipped
    (sdir / "frames" / "evil_link.jpg").symlink_to(secret_file)
    outside_ref = outside_dir / "refs"
    outside_ref.mkdir()
    (outside_ref / "leak.png").write_bytes(b"leak")
    (sdir / "ref_photos" / "leak_dir").mkdir()
    (sdir / "ref_photos" / "leak_link.png").symlink_to(outside_ref / "leak.png")

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        res = client.get(f"/api/sessions/{sid}/export-zip")
        assert res.status_code == 200, res.text
        assert res.headers["content-type"] == "application/zip"
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["cache-control"] == "no-store"
        cd = res.headers["content-disposition"]
        assert "evil_name_project.zip" in cd
        assert "\r" not in cd and "\n" not in cd and ".." not in cd

        with zipfile.ZipFile(io.BytesIO(res.content), "r") as zf:
            names = set(zf.namelist())
            assert names == {
                "images/scan/f001.jpg",
                "images/closeups/av_cad_01.heic",
                "images/reference/ref_01.png",
                "mesh/evil_name_calibrated_part_mm.stl",
                "manifest.json",
            }
            assert zf.getinfo("images/scan/f001.jpg").compress_type == zipfile.ZIP_STORED
            assert zf.getinfo("images/closeups/av_cad_01.heic").compress_type == zipfile.ZIP_STORED
            assert zf.getinfo("mesh/evil_name_calibrated_part_mm.stl").compress_type == zipfile.ZIP_DEFLATED
            assert zf.getinfo("manifest.json").compress_type == zipfile.ZIP_DEFLATED

            manifest_raw = zf.read("manifest.json").decode("utf-8")
            assert str(tmp_path) not in manifest_raw
            manifest = json.loads(manifest_raw)
            assert manifest["session_id"] == sid
            assert manifest["counts"] == {"scan": 1, "closeups": 1, "reference": 1, "mesh": 1}

        # include_images=false / include_mesh=false
        res_mesh_only = client.get(f"/api/sessions/{sid}/export-zip?include_images=false")
        assert res_mesh_only.status_code == 200
        with zipfile.ZipFile(io.BytesIO(res_mesh_only.content), "r") as zf:
            assert set(zf.namelist()) == {"mesh/evil_name_calibrated_part_mm.stl", "manifest.json"}

        res_img_only = client.get(f"/api/sessions/{sid}/export-zip?include_mesh=false")
        assert res_img_only.status_code == 200
        with zipfile.ZipFile(io.BytesIO(res_img_only.content), "r") as zf:
            assert "mesh/evil_name_calibrated_part_mm.stl" not in zf.namelist()
            assert "images/scan/f001.jpg" in zf.namelist()


def test_export_project_zip_empty_404_raw_fallback_and_auth_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)

    _seed_export_session(scans_dir, "scan_empty", with_files=False)
    raw_sdir = _seed_export_session(scans_dir, "scan_raw_fb", with_files=False)
    (raw_sdir / "recon_raw").mkdir()
    trimesh.creation.box((10, 10, 10)).export(raw_sdir / "recon_raw" / "raw_model.obj")

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/sessions/scan_empty/export-zip").status_code == 404
        assert client.get("/api/sessions/scan_missing/export-zip").status_code == 404

        res_fb = client.get("/api/sessions/scan_raw_fb/export-zip")
        assert res_fb.status_code == 200
        with zipfile.ZipFile(io.BytesIO(res_fb.content), "r") as zf:
            assert set(zf.namelist()) == {"mesh/Hobbit_Bucket_raw_model.obj", "manifest.json"}

    assert (
        auth_matrix.policy_tier_for_request("/api/sessions/scan_demo/export-zip", "GET")
        == auth_matrix.TIER_PAIRED_DEVICE
    )
    total, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert total >= 120
    assert missing == []
    assert orphans == []
