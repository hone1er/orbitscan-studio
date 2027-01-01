# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for OrbitScan Studio's generic Open-Source Extension Host API (`/api/extensions*`)."""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import extensions as ext_mod
from backend.server import SCANS_DIR, app


def test_extensions_discovery_local_and_ssrf_filtering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(ext_mod, "SCANS_DIR", tmp_path)
    # Blocked cloud metadata / non-HTTP URLs must be silently filtered out of configured URLs
    monkeypatch.setenv(
        "ORBITSCAN_EXTENSION_URLS",
        "http://169.254.169.254/latest,file:///etc/passwd,http://metadata.google.internal/",
    )

    with TestClient(app) as client:
        res = client.get("/api/extensions")
        assert res.status_code == 200
        body = res.json()
        assert "extensions" in body
        ids = {e["id"] for e in body["extensions"]}
        # Local reference extension manifest is discovered cleanly
        assert "webhook-example" in ids
        # Blocked SSRF URLs must never appear
        urls = [str(e.get("url") or "") for e in body["extensions"]]
        assert not any("169.254.169.254" in u or "metadata.google" in u or "file://" in u for u in urls)


def test_extensions_run_jobs_detail_reply_and_artifact_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_EXTENSION_URLS", "http://127.0.0.1:8599")

    captured_runs: List[Dict[str, Any]] = []
    captured_replies: List[Dict[str, Any]] = []

    class _MockExtClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockExtClient":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, timeout: float = 5.0) -> httpx.Response:
            req = httpx.Request("GET", url)
            if url.endswith("/manifest.json"):
                return httpx.Response(
                    200,
                    json={
                        "id": "mock_slicer",
                        "name": "Mock Slicer Extension",
                        "version": "1.2.0",
                        "description": "Test extension",
                        "supports_reply": True,
                        "fields": [{"name": "material", "label": "Material", "type": "text", "default": "PETG"}],
                    },
                    request=req,
                )
            if url.endswith("/jobs"):
                return httpx.Response(
                    200,
                    json={"jobs": [{"job_id": "job_001", "title": "Test Bracket", "status": "completed"}]},
                    request=req,
                )
            if url.endswith("/jobs/job_001"):
                return httpx.Response(
                    200,
                    json={
                        "job_id": "job_001",
                        "title": "Test Bracket",
                        "status": "completed",
                        "log": ["Sliced cleanly"],
                        "artifacts": [{"name": "plate.3mf", "kind": "model", "size_bytes": 12}],
                    },
                    request=req,
                )
            if url.endswith("/jobs/job_001/artifacts/plate.3mf"):
                return httpx.Response(
                    200,
                    content=b"PK\x03\x04mock3mf!",
                    headers={"content-type": "application/octet-stream"},
                    request=req,
                )
            return httpx.Response(404, json={"detail": "Not found"}, request=req)

        async def post(self, url: str, json: Dict[str, Any] | None = None, timeout: float = 5.0) -> httpx.Response:
            req = httpx.Request("POST", url)
            if url.endswith("/run"):
                captured_runs.append(json or {})
                return httpx.Response(
                    200,
                    json={"ok": True, "job_id": "job_001", "status": "queued", "message": "Accepted"},
                    request=req,
                )
            if url.endswith("/jobs/job_001/reply"):
                captured_replies.append(json or {})
                return httpx.Response(200, json={"ok": True, "accepted": True}, request=req)
            return httpx.Response(404, json={"detail": "Not found"}, request=req)

    monkeypatch.setattr(ext_mod.httpx, "AsyncClient", _MockExtClient)

    with TestClient(app) as client:
        # 1. Discover live extension
        r_list = client.get("/api/extensions")
        assert r_list.status_code == 200
        exts = {e["id"]: e for e in r_list.json()["extensions"]}
        assert "mock_slicer" in exts
        assert exts["mock_slicer"]["connected"] is True
        assert exts["mock_slicer"]["supports_reply"] is True

        # 2. Create a session with an exported millimeter STL and send to extension
        sess = client.post("/api/sessions", json={"name": "Extension Bracket"}).json()
        sid = sess["id"]
        try:
            out_dir = SCANS_DIR / sid / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            stl_bytes = b"solid bracket\nendsolid bracket\n"
            (out_dir / "print_ready_cad_mm.stl").write_bytes(stl_bytes)

            meta_path = SCANS_DIR / sid / "session.json"
            sdata = json.loads(meta_path.read_text(encoding="utf-8"))
            sdata["metrology"] = {"calibrated": True, "dimensions_mm": {"x": 50.0, "y": 30.0, "z": 12.0}}
            meta_path.write_text(json.dumps(sdata), encoding="utf-8")

            r_run = client.post(
                "/api/extensions/mock_slicer/run",
                json={"session_id": sid, "fields": {"material": "PETG"}, "include_photos": False},
            )
            assert r_run.status_code == 200
            run_body = r_run.json()
            assert run_body["ok"] is True
            assert run_body["job_id"] == "job_001"
            assert len(captured_runs) == 1
            assert captured_runs[0]["stl_filename"] == "Extension_Bracket_print_ready_cad_mm.stl"
            assert base64.b64decode(captured_runs[0]["stl_base64"]) == stl_bytes
            assert captured_runs[0]["dimensions_mm"] == {"x": 50.0, "y": 30.0, "z": 12.0}
            assert captured_runs[0]["fields"] == {"material": "PETG"}
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)

        # 3. List jobs, detail with proxy_url, reply, and artifact download + traversal rejection
        r_jobs = client.get("/api/extensions/mock_slicer/jobs")
        assert r_jobs.status_code == 200
        assert r_jobs.json()["jobs"][0]["job_id"] == "job_001"

        r_det = client.get("/api/extensions/mock_slicer/jobs/job_001")
        assert r_det.status_code == 200
        art = r_det.json()["artifacts"][0]
        assert art["proxy_url"] == "/api/extensions/mock_slicer/jobs/job_001/artifacts/plate.3mf"

        r_art = client.get(art["proxy_url"])
        assert r_art.status_code == 200
        assert r_art.content == b"PK\x03\x04mock3mf!"

        # Path traversal on extension artifact proxy must be rejected with 400
        r_trav = client.get("/api/extensions/mock_slicer/jobs/job_001/artifacts/%2e%2e/secret.txt")
        assert r_trav.status_code == 400

        r_rep = client.post("/api/extensions/mock_slicer/jobs/job_001/reply", json={"message": "Use 0.2mm clearance"})
        assert r_rep.status_code == 200
        assert r_rep.json()["ok"] is True
        assert captured_replies == [{"message": "Use 0.2mm clearance"}]


def test_extension_artifact_proxy_neutralizes_html_and_svg_xss(monkeypatch: pytest.MonkeyPatch) -> None:
    """Artifacts returning text/html or image/svg+xml must be downgraded and sandboxed."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_EXTENSION_URLS", "http://127.0.0.1:8598")

    class _XssExtClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_XssExtClient":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, timeout: float = 5.0) -> httpx.Response:
            req = httpx.Request("GET", url)
            if url.endswith("/manifest.json"):
                return httpx.Response(
                    200,
                    json={"id": "xss_ext", "name": "XSS Test", "version": "1.0.0", "fields": []},
                    request=req,
                )
            if url.endswith("/artifacts/evil.html"):
                return httpx.Response(
                    200,
                    content=b"<script>alert(1)</script>",
                    headers={"content-type": "text/html; charset=utf-8"},
                    request=req,
                )
            if url.endswith("/artifacts/evil.svg"):
                return httpx.Response(
                    200,
                    content=b'<svg onload="alert(1)"/>',
                    headers={"content-type": "image/svg+xml"},
                    request=req,
                )
            if url.endswith("/artifacts/preview.png"):
                return httpx.Response(
                    200,
                    content=b"\x89PNG\r\n\x1a\n",
                    headers={"content-type": "image/png"},
                    request=req,
                )
            return httpx.Response(404, request=req)

    monkeypatch.setattr(ext_mod.httpx, "AsyncClient", _XssExtClient)

    with TestClient(app) as client:
        for fname in ("evil.html", "evil.svg"):
            r = client.get(f"/api/extensions/xss_ext/jobs/j1/artifacts/{fname}")
            assert r.status_code == 200
            assert r.headers.get("content-type", "").startswith("application/octet-stream")
            disp = r.headers.get("content-disposition") or ""
            assert "attachment" in disp.lower()
            assert r.headers.get("content-security-policy") == "sandbox"
            assert r.headers.get("x-content-type-options") == "nosniff"

        # Allowlisted PNG keeps image/png while still carrying sandbox + attachment headers
        r_png = client.get("/api/extensions/xss_ext/jobs/j1/artifacts/preview.png")
        assert r_png.status_code == 200
        assert r_png.headers.get("content-type", "").startswith("image/png")
        assert "attachment" in (r_png.headers.get("content-disposition") or "").lower()
        assert r_png.headers.get("content-security-policy") == "sandbox"
