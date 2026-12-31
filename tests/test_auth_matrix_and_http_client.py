# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for declarative auth matrix (100% route coverage), per-device allow_cad_exec capability,
paired_devices.json mtime caching, refresh=1 cooldown guard, hardened httpx factory,
and 100.64.0.0/10 outbound SSRF blocking.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.auth_matrix as auth_matrix
import backend.cad_agent as cad_agent
import backend.http_client as http_client
import backend.security as security
import backend.server as server


@pytest.fixture()
def isolated_auth_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "CERTS_DIR", certs_dir)
    monkeypatch.setattr(cad_agent, "_config_path", lambda: tmp_path / "cad_agent_config.json")
    monkeypatch.setattr(server, "_PAIRED_DEVICES_CACHE", None)
    server._MODEL_REFRESH_COOLDOWN.clear()
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-secret-token-p1-matrix")
    cad_agent._JOBS.clear()
    cad_agent._JOB_TASKS.clear()
    cad_agent._ACTIVE_JOB_TASK = None
    yield scans_dir
    server._MODEL_REFRESH_COOLDOWN.clear()
    cad_agent._JOBS.clear()
    cad_agent._JOB_TASKS.clear()
    cad_agent._ACTIVE_JOB_TASK = None


def _pair_device(client: TestClient, master_token: str, name: str = "Bench iPhone") -> tuple[str, str]:
    r_code = client.post(
        "/api/auth/pair-code",
        headers={"X-OrbitScan-Token": master_token},
        json={},
    )
    assert r_code.status_code == 200, r_code.text
    code = r_code.json()["code"]
    r_ex = client.post("/api/auth/pair-exchange", json={"code": code, "device_name": name})
    assert r_ex.status_code == 200, r_ex.text
    body = r_ex.json()
    return body["device_id"], body["device_token"]


# ---------------------------------------------------------------------------
# 1. Exhaustive declarative route-coverage test
# ---------------------------------------------------------------------------


def test_every_registered_api_route_has_explicit_auth_matrix_entry() -> None:
    """Fails immediately if ANY registered `/api/*` HTTP route is missing from `ROUTE_AUTH_MATRIX`."""
    total, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert total >= 120, f"Expected >=120 /api/* routes (including included sub-routers), saw {total}"
    assert missing == [], f"Unclassified /api/* routes missing from backend/auth_matrix.py: {missing}"
    assert orphans == [], f"Stale entries in backend/auth_matrix.py with no registered route: {orphans}"

    # Verify every policy entry uses a valid tier
    for p in auth_matrix.ROUTE_AUTH_MATRIX:
        assert p.tier in auth_matrix.AUTH_POLICY_TIERS

    # Unlisted /api/* routes fail closed to master
    assert auth_matrix.policy_tier_for_request("/api/nonexistent/future-route", "POST") == auth_matrix.TIER_MASTER


def test_who_may_choose_the_screen_of_the_rig_and_when(isolated_auth_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = []

    class _Rig:
        is_closed = False

        async def get(self, url: str, **_kw: Any) -> httpx.Response:
            return httpx.Response(200, json={"screen": "auto", "screens": []}, request=httpx.Request("GET", url))

        async def post(self, url: str, json: Any = None, **_kw: Any) -> httpx.Response:
            sent.append(json)
            return httpx.Response(200, json={}, request=httpx.Request("POST", url))

    rig = server.RigController()
    rig.connected, rig.url, rig._client = True, "http://orbitscan-rig.local", _Rig()  # type: ignore[assignment]
    rig._apply_remote_status({"display": {"detected": True, "type": "ender3-v2", "screen": "auto"}})
    monkeypatch.setattr(server.hub, "rig", rig)
    owner = "master-secret-token-p1-matrix"
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    _device_id, phone = _pair_device(client, owner)
    client.cookies.clear()

    for headers in ({}, {"X-OrbitScan-Token": "wrong"}):
        assert client.get("/api/rig/screens", headers=headers).status_code == 401
        assert client.post("/api/rig/screens", headers=headers, json={"screen": "off"}).status_code == 401
    assert sent == []

    for token in (owner, phone):
        headers = {"X-OrbitScan-Token": token}
        assert client.get("/api/rig/screens", headers=headers).json() == {"screen": "auto", "screens": []}
        assert client.post("/api/rig/screens", headers=headers, json={"privacy_mode": False}).status_code == 200
    assert sent == 2 * [{"privacy_mode": False}]

    def _refused(change: Any) -> int:
        return client.post("/api/rig/screens", headers=headers, json=change).status_code

    for wrong in ({}, {"privacy_mode": 1}, {"screen": 7}, {"screen": ["off"]}, {"screen": "../config"}, {"screen": "x" * 40}):
        assert _refused(wrong) == 400, wrong
    rig.busy = True
    assert _refused({"screen": "off"}) == 409
    rig.busy = False
    monkeypatch.setattr(server.hub, "active_autoscan_session", lambda: "a_scan")
    assert _refused({"screen": "off"}) == 409
    assert len(sent) == 2


# ---------------------------------------------------------------------------
# 2. Per-device allow_cad_exec (default OFF) + PATCH capabilities endpoint
# ---------------------------------------------------------------------------


def test_paired_device_cad_exec_default_off_and_toggleable_via_master_patch(isolated_auth_env: Path) -> None:
    master_tok = "master-secret-token-p1-matrix"
    master_hdr = {"X-OrbitScan-Token": master_tok}
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    dev_id, dev_tok = _pair_device(client, master_tok)
    dev_hdr = {"X-OrbitScan-Token": dev_tok}

    # Paired phone CAN still read sessions, list CAD models, check CAD status, and cancel jobs
    assert client.get("/api/sessions", headers=dev_hdr).status_code == 200
    assert client.get("/api/cad-agent/status", headers=dev_hdr).status_code == 200
    assert client.get("/api/cad-agent/models?provider=ollama", headers=dev_hdr).status_code == 200
    # Cancel returns 404 (not 403), proving paired phone is allowed past auth middleware
    assert client.post("/api/cad-agent/jobs/job_missing/cancel", headers=dev_hdr, json={}).status_code == 404

    # Paired phone is DENIED (403) on CAD execution routes by default
    for path, body in (
        ("/api/cad-agent/run", {"scan_id": "missing_scan"}),
        ("/api/cad-agent/jobs/job_missing/resume", {"ai_provider": "ollama"}),
        ("/api/cad-agent/jobs/job_missing/reply", {"message": "ok"}),
        ("/api/cad-agent/jobs/job_missing/request-changes", {"instructions": "thicker wall"}),
    ):
        r = client.post(path, headers=dev_hdr, json=body)
        assert r.status_code == 403, f"Expected 403 for {path}, got {r.status_code}: {r.text}"
        assert r.json()["detail"] == auth_matrix.PAIRED_DEVICE_CAD_EXEC_DENIED_DETAIL

    # Paired phone CANNOT modify its own capabilities (403 master-only)
    r_self = client.patch(
        f"/api/pairing/devices/{dev_id}/capabilities",
        headers=dev_hdr,
        json={"allow_cad_exec": True},
    )
    assert r_self.status_code == 403

    # Master PATCH validates strict booleans (400) and unknown device_id (404 / 400)
    for bad_val in ("true", 1, 0, None, "false"):
        r_bad = client.patch(
            f"/api/pairing/devices/{dev_id}/capabilities",
            headers=master_hdr,
            json={"allow_cad_exec": bad_val},
        )
        assert r_bad.status_code == 400
    assert (
        client.patch(
            "/api/pairing/devices/dev_0000000000000000/capabilities",
            headers=master_hdr,
            json={"allow_cad_exec": True},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            "/api/pairing/devices/not-valid-id/capabilities",
            headers=master_hdr,
            json={"allow_cad_exec": True},
        ).status_code
        == 400
    )

    # Master enables allow_cad_exec -> paired phone passes middleware (hits 404 on missing job/scan, not 403!)
    r_list_before = client.get("/api/auth/devices", headers=master_hdr)
    assert r_list_before.status_code == 200
    assert r_list_before.json()["devices"][0]["allow_cad_exec"] is False

    r_enable = client.patch(
        f"/api/pairing/devices/{dev_id}/capabilities",
        headers=master_hdr,
        json={"allow_cad_exec": True},
    )
    assert r_enable.status_code == 200, r_enable.text
    assert r_enable.json() == {"ok": True, "device_id": dev_id, "capabilities": {"allow_cad_exec": True}}

    r_list_after = client.get("/api/auth/devices", headers=master_hdr)
    assert r_list_after.status_code == 200
    assert r_list_after.json()["devices"][0]["allow_cad_exec"] is True

    for path, body in (
        ("/api/cad-agent/run", {"scan_id": "missing_scan"}),
        ("/api/cad-agent/jobs/job_missing/resume", {"ai_provider": "ollama"}),
        ("/api/cad-agent/jobs/job_missing/reply", {"message": "ok"}),
        ("/api/cad-agent/jobs/job_missing/request-changes", {"instructions": "thicker wall"}),
    ):
        r = client.post(path, headers=dev_hdr, json=body)
        assert r.status_code == 404, f"Expected 404 once allow_cad_exec=True for {path}, got {r.status_code}"

    # Master disables allow_cad_exec -> cache invalidated immediately, paired phone gets 403 again
    r_disable = client.patch(
        f"/api/pairing/devices/{dev_id}/capabilities",
        headers=master_hdr,
        json={"allow_cad_exec": False},
    )
    assert r_disable.status_code == 200
    assert client.post("/api/cad-agent/run", headers=dev_hdr, json={"scan_id": "missing_scan"}).status_code == 403


# ---------------------------------------------------------------------------
# 3. paired_devices.json mtime cache avoids repeated disk reads
# ---------------------------------------------------------------------------


def test_paired_devices_mtime_cache_skips_disk_reads_until_modified(
    isolated_auth_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_tok = "master-secret-token-p1-matrix"
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    dev_id, dev_tok = _pair_device(client, master_tok)

    orig_read_text = Path.read_text
    paired_reads = 0

    def _counting_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal paired_reads
        if self.name == "paired_devices.json":
            paired_reads += 1
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _counting_read_text)

    # Multiple device-authed requests should serve straight from memory cache (0 disk reads!)
    for _ in range(5):
        r = client.get("/api/sessions", headers={"X-OrbitScan-Token": dev_tok})
        assert r.status_code == 200
    assert paired_reads == 0

    # External edit to paired_devices.json changes mtime/size -> triggers exactly 1 re-read
    p = server._paired_devices_path()
    data = json.loads(orig_read_text(p, encoding="utf-8"))
    data["devices"][0]["allow_cad_exec"] = True
    p.write_text(json.dumps(data, indent=4), encoding="utf-8")
    assert server._device_allows_cad_exec(dev_id) is True
    assert paired_reads == 1
    assert server._device_allows_cad_exec(dev_id) is True
    assert paired_reads == 1


# ---------------------------------------------------------------------------
# 4. GET /api/cad-agent/models?refresh=1 cooldown guard
# ---------------------------------------------------------------------------


def test_models_refresh_cooldown_guard_throttles_rapid_refresh_per_provider(
    isolated_auth_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_hdr = {"X-OrbitScan-Token": "master-secret-token-p1-matrix"}

    async def _fake_discover(*_a: Any, **_k: Any) -> Dict[str, Any]:
        return {"ok": True, "provider": "ollama", "models": [], "model_ids": [], "live": False, "cached": False}

    monkeypatch.setattr(cad_agent, "_discover_provider_models", _fake_discover)
    client = TestClient(server.app, client=("127.0.0.1", 50000))

    # First refresh=1 succeeds; immediate repeat for same provider hits 429 with Retry-After
    r1 = client.get("/api/cad-agent/models?provider=ollama&refresh=1", headers=master_hdr)
    assert r1.status_code == 200
    r2 = client.get("/api/cad-agent/models?provider=ollama&refresh=1", headers=master_hdr)
    assert r2.status_code == 429
    assert int(r2.headers["Retry-After"]) >= 1

    # Cached read (refresh=0) and refresh=1 for a DIFFERENT provider are NOT blocked
    assert client.get("/api/cad-agent/models?provider=ollama&refresh=0", headers=master_hdr).status_code == 200
    assert client.get("/api/cad-agent/models?provider=lmstudio&refresh=1", headers=master_hdr).status_code == 200


# ---------------------------------------------------------------------------
# 5. Outbound 100.64.0.0/10 SSRF block & hardened httpx client factory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://100.64.0.1/v1/models",
        "http://100.100.100.100:8080/models",
        "https://100.127.255.254/api",
        "https://[::ffff:100.64.1.2]/v1/models",
        "https://[::ffff:100.127.0.1]:8443/v1/models",
        "http://1681915905/v1/models",  # decimal IPv4 for 100.64.0.1
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_validate_outbound_url_blocks_cgnat_100_64_and_ipv4_mapped(bad_url: str) -> None:
    with pytest.raises(ValueError, match="Blocked IP address"):
        security.validate_outbound_url(bad_url, allow_loopback=False)
    with pytest.raises(ValueError, match="Blocked IP address"):
        security.validate_outbound_url(bad_url, allow_loopback=True)


def test_validate_outbound_url_preserves_loopback_when_allowed() -> None:
    assert security.validate_outbound_url("http://127.0.0.1:11434/api/tags", allow_loopback=True).startswith("http://127.0.0.1")
    with pytest.raises(ValueError):
        security.validate_outbound_url("http://127.0.0.1:11434/api/tags", allow_loopback=False)


def test_http_client_factory_enforces_no_redirects_tls_verify_gemini_pin_and_bounded_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Cannot enable redirects or pass any verify value other than True
    with pytest.raises(ValueError, match="follow_redirects"):
        http_client.build_hardened_async_client(follow_redirects=True)
    for bad_verify in (False, None, "custom.pem", 0):
        with pytest.raises(ValueError, match="verify must remain True"):
            http_client.build_hardened_async_client(verify=bad_verify)

    # Strict Gemini pinning
    assert (
        http_client.validate_google_gemini_url("https://generativelanguage.googleapis.com/v1beta/")
        == "https://generativelanguage.googleapis.com/v1beta"
    )
    assert (
        http_client.validate_google_gemini_url("https://generativelanguage.googleapis.com/v1", allow_v1=True)
        == "https://generativelanguage.googleapis.com/v1"
    )
    for bad_gem in (
        "https://generativelanguage.googleapis.com/v1",  # default requires /v1beta
        "https://generativelanguage.googleapis.com/v1alpha",
        "https://generativelanguage.googleapis.com/v1beta/extra",
        "https://generativelanguage.googleapis.com:8443/v1beta",
        "https://generativelanguage.googleapis.com.evil.example/v1beta",
        "https://user:pass@generativelanguage.googleapis.com/v1beta",
        "https://generativelanguage.googleapis.com/v1beta?key=abc",
        "http://generativelanguage.googleapis.com/v1beta",
    ):
        with pytest.raises(ValueError):
            http_client.validate_google_gemini_url(bad_gem)

    # Hardened AsyncClient disables redirects and read_bounded_json enforces max_bytes
    async def _run() -> None:
        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"Location": "https://evil.example/steal"})
            if request.url.path == "/huge":
                return httpx.Response(200, content=b'{"x":"' + (b"a" * 2048) + b'"}')
            return httpx.Response(200, json={"ok": True, "items": [1, 2, 3]})

        transport = httpx.MockTransport(_handler)
        async with http_client.build_hardened_async_client(transport=transport) as client:
            assert client.follow_redirects is False

            # 302 is NOT followed
            status_r, data_r = await http_client.fetch_bounded_json(
                client, "https://api.example.com/redirect", require_https=True
            )
            assert status_r == 302
            assert data_r is None

            # Small JSON succeeds
            status_ok, data_ok = await http_client.fetch_bounded_json(
                client, "https://api.example.com/ok", max_bytes=1024, require_https=True
            )
            assert status_ok == 200
            assert data_ok == {"ok": True, "items": [1, 2, 3]}

            # Oversized JSON raises ResponseTooLargeError
            with pytest.raises(http_client.ResponseTooLargeError):
                await http_client.fetch_bounded_json(
                    client, "https://api.example.com/huge", max_bytes=512, require_https=True
                )

            # resolve_dns=True is forwarded to validate_outbound_url
            seen_resolve_dns: list[bool] = []
            orig_validate = http_client.validate_outbound_url

            def _spy_validate(raw_url: str, **kwargs: Any) -> str:
                seen_resolve_dns.append(bool(kwargs.get("resolve_dns", False)))
                return orig_validate(raw_url, **kwargs)

            monkeypatch.setattr(http_client, "validate_outbound_url", _spy_validate)
            st_dns, _ = await http_client.fetch_bounded_json(
                client, "https://api.example.com/ok", resolve_dns=True, require_https=True
            )
            assert st_dns == 200
            assert seen_resolve_dns == [True]

    asyncio.run(_run())
