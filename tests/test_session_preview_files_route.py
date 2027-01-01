# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security and functional tests for GET /api/sessions/{session_id}/files/{rel_path:path}."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.cad_agent.runners as cad_runners
import backend.server as server

_PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png-bytes"
_JPG_BYTES = b"\xff\xd8\xff\xe0fake-jpg-bytes"


def _seed_session(scans_dir: Path, sid: str = "scan_preview_01") -> Path:
    sdir = scans_dir / sid
    (sdir / "cad_job" / "active_closeups").mkdir(parents=True, exist_ok=True)
    (sdir / "cad_job" / "job_1" / "work").mkdir(parents=True, exist_ok=True)
    (sdir / "recon_raw").mkdir(parents=True, exist_ok=True)
    (sdir / "session.json").write_text(json.dumps({"id": sid, "name": "Preview Test"}), encoding="utf-8")
    (sdir / "cad_job" / "active_closeups" / "av_test.jpg").write_bytes(_JPG_BYTES)
    (sdir / "cad_job" / "active_closeups" / "av test #1.jpg").write_bytes(_JPG_BYTES)
    (sdir / "cad_job" / "active_closeups" / "av_meta.json").write_text("{}", encoding="utf-8")
    (sdir / "cad_job" / "job_1" / "work" / "inspect.png").write_bytes(_PNG_BYTES)
    (sdir / "cad_job" / "job_1" / "evil.svg").write_text("<svg/>", encoding="utf-8")
    (sdir / "cad_job" / "job_1" / "page.html").write_text("<script/>", encoding="utf-8")
    (sdir / "cad_job" / ".hidden.png").write_bytes(_PNG_BYTES)
    (sdir / "recon_raw" / "foo.png").write_bytes(_PNG_BYTES)
    return sdir


def test_session_preview_file_serves_allowlisted_images_with_safe_headers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    _seed_session(scans_dir)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        r_jpg = client.get("/api/sessions/scan_preview_01/files/cad_job/active_closeups/av_test.jpg")
        assert r_jpg.status_code == 200
        assert r_jpg.headers["content-type"] == "image/jpeg"
        assert r_jpg.headers["x-content-type-options"] == "nosniff"
        assert r_jpg.headers["content-security-policy"] == "sandbox"
        assert r_jpg.headers["content-disposition"].startswith("inline;")
        assert r_jpg.content == _JPG_BYTES

        r_png = client.get("/api/sessions/scan_preview_01/files/cad_job/job_1/work/inspect.png")
        assert r_png.status_code == 200
        assert r_png.headers["content-type"] == "image/png"
        assert r_png.headers["x-content-type-options"] == "nosniff"
        assert r_png.headers["content-security-policy"] == "sandbox"
        assert r_png.headers["content-disposition"].startswith("inline;")
        assert r_png.content == _PNG_BYTES


@pytest.mark.parametrize(
    "bad_path",
    [
        "cad_job/active_closeups/../../session.json",
        "cad_job/active_closeups/%2e%2e/%2e%2e/session.json",
        "session.json",
        "recon_raw/foo.png",
        "cad_job/active_closeups/av_meta.json",
        "cad_job/job_1/evil.svg",
        "cad_job/job_1/page.html",
        "cad_job/.hidden.png",
    ],
)
def test_session_preview_file_refuses_traversal_non_images_dotfiles_and_disallowed_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_path: str,
) -> None:
    scans_dir = tmp_path / "scans"
    _seed_session(scans_dir)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        res = client.get(f"/api/sessions/scan_preview_01/files/{bad_path}")
        assert res.status_code in (400, 404), f"{bad_path} returned {res.status_code}"


def test_session_preview_file_refuses_symlinks_and_parent_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    sdir = _seed_session(scans_dir)
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_png = outside / "secret.png"
    secret_png.write_bytes(_PNG_BYTES)

    os.symlink(secret_png, sdir / "cad_job" / "active_closeups" / "sym.png")
    os.symlink(outside, sdir / "cad_job" / "sym_dir")
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/sessions/scan_preview_01/files/cad_job/active_closeups/sym.png").status_code == 404
        assert client.get("/api/sessions/scan_preview_01/files/cad_job/sym_dir/secret.png").status_code == 404


def test_consume_mcp_trace_url_encodes_thumbnail_and_resolves_200(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    sdir = _seed_session(scans_dir)
    trace_p = sdir / "cad_job" / "_mcp_trace.jsonl"
    rec_ok = {
        "id": "tr_1",
        "ts": time.time(),
        "server": "OrbitScan MCP",
        "tool": "capture_active_closeup",
        "ok": True,
        "thumbnail_rel": "cad_job/active_closeups/av test #1.jpg",
    }
    rec_bad = {
        "id": "tr_2",
        "ts": time.time(),
        "server": "OrbitScan MCP",
        "tool": "overlay_cad_on_closeup",
        "ok": True,
        "thumbnail_rel": "cad_job/active_closeups/av_meta.json",
    }
    trace_p.write_text(json.dumps(rec_ok) + "\n" + json.dumps(rec_bad) + "\n", encoding="utf-8")

    job: dict = {"scan_id": "scan_preview_01", "chat_events": []}
    _, added = cad_runners._consume_mcp_trace_for_job(job, sdir, 0)
    assert added == 2
    ok_url = job["chat_events"][0]["thumbnail_url"]
    assert ok_url == "/api/sessions/scan_preview_01/files/cad_job/active_closeups/av%20test%20%231.jpg"
    assert job["chat_events"][1]["thumbnail_url"] is None

    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        res = client.get(ok_url)
        assert res.status_code == 200
        assert res.headers["content-type"] == "image/jpeg"
        assert res.content == _JPG_BYTES
