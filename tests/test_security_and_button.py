# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security hardening, public config, rig auto-discovery, and physical button tests."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import notifier
from backend.rig_controller import RigController
from backend.security import ensure_within_dir, validate_outbound_url
from backend.server import SCANS_DIR, _scan_plan_for_photos, app, hub
from backend.tls_certs import ensure_tls_certificate

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_security_headers_present_on_responses() -> None:
    with TestClient(app) as client:
        for path in ("/", "/phone", "/api/config/public", "/api/rig/status"):
            res = client.get(path)
            assert res.status_code == 200
            assert res.headers.get("x-content-type-options") == "nosniff"
            assert res.headers.get("x-frame-options") == "SAMEORIGIN"
            assert res.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
            assert "camera=(self)" in (res.headers.get("permissions-policy") or "")


def test_public_config_endpoint_and_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORBITSCAN_REPO_URL", "https://github.com/example/orbitscan-studio")
    monkeypatch.setenv("ORBITSCAN_DONATION_URL", "https://ko-fi.com/example")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(app) as client:
        res = client.get("/api/config/public")
        assert res.status_code == 200
        cfg = res.json()
        assert cfg["project_name"] == "OrbitScan Studio"
        assert cfg["version"] == app.version
        assert app.version.startswith("0.")
        assert cfg["license"] == "AGPL-3.0-or-later"
        assert cfg["hardware_license"] == "CERN-OHL-S-v2"
        assert cfg["repo_url"] == "https://github.com/example/orbitscan-studio"
        assert cfg["donation_url"] == "https://ko-fi.com/example"
        assert cfg["auth_required"] is False
        assert cfg["hardware_button_supported"] is True


def test_optional_api_token_and_rig_token_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "super-secret-studio-token")
    monkeypatch.setenv("ORBITSCAN_RIG_TOKEN", "esp32-rig-shared-secret")

    with TestClient(app) as client:
        # Public routes stay accessible without token
        cfg_res = client.get("/api/config/public")
        assert cfg_res.status_code == 200
        assert cfg_res.json()["auth_required"] is True
        assert client.get("/").status_code == 200
        assert client.get("/phone").status_code == 200

        # Protected API routes reject missing or wrong token
        assert client.get("/api/sessions").status_code == 401
        assert client.get("/api/rig/status").status_code == 401
        assert client.get("/api/rig/status", headers={"X-OrbitScan-Token": "wrong"}).status_code == 401

        # Valid X-OrbitScan-Token and Authorization: Bearer succeed
        assert client.get("/api/rig/status", headers={"X-OrbitScan-Token": "super-secret-studio-token"}).status_code == 200
        assert client.get("/api/sessions", headers={"Authorization": "Bearer super-secret-studio-token"}).status_code == 200

        # Rig button webhook accepts ORBITSCAN_RIG_TOKEN (and rejects bad token)
        assert client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 9001}).status_code == 401
        ok_rig = client.post(
            "/api/rig/button-trigger",
            json={"action": "start_scan", "seq": 9001, "press_ms": 180},
            headers={"X-OrbitScan-Token": "esp32-rig-shared-secret"},
        )
        assert ok_rig.status_code == 200
        assert ok_rig.json()["ok"] is True

        # Query-string ?token= must NOT authenticate (prevents leaking tokens to access logs)
        assert client.get("/api/rig/status?token=super-secret-studio-token").status_code == 401

        # Non-ASCII token must cleanly return 401 (never 500 from hmac.compare_digest)
        assert client.post("/api/auth/session", json={"token": "tökén-🔒"}).status_code == 401

        # Valid POST /api/auth/session sets HttpOnly SameSite=Strict cookie allowing cookie-based access
        r_login = client.post("/api/auth/session", json={"token": "super-secret-studio-token"})
        assert r_login.status_code == 200
        assert r_login.json()["ok"] is True
        assert r_login.json()["auth_required"] is True
        set_cookie = r_login.headers.get("set-cookie") or ""
        assert "orbitscan_session=" in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "samesite=strict" in set_cookie.lower()
        assert client.get("/api/rig/status").status_code == 200

        # Logout clears cookie and revokes access
        r_logout = client.post("/api/auth/logout")
        assert r_logout.status_code == 200
        assert client.get("/api/rig/status").status_code == 401


def test_path_traversal_and_upload_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    # Unit check on ensure_within_dir
    base = tmp_path / "base"
    base.mkdir()
    with pytest.raises(ValueError):
        ensure_within_dir(base, base / ".." / "escape.txt")

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"name": "Security Path Test"}).json()
        sid = sess["id"]
        try:
            # Traversal vectors across frames/thumbs/artifacts must be rejected
            for endpoint in (
                f"/api/sessions/{sid}/artifacts/%2e%2e/session.json",
                f"/api/sessions/{sid}/frames/%2e%2e/session.json",
                f"/api/sessions/{sid}/thumbs/%2e%2e/session.json",
                "/api/sessions/%2e%2e/handoff",
            ):
                r = client.get(endpoint)
                assert r.status_code in (400, 403, 404), f"Expected rejection for {endpoint}, got {r.status_code}"
                assert r.status_code != 200

            # Disallowed file extension rejected with 400
            r_ext = client.post(
                f"/api/sessions/{sid}/upload",
                data={"camera_role": "single", "pair_id": "p01"},
                files={"file": ("malware.py", b"print('nope')", "text/plain")},
            )
            assert r_ext.status_code == 400

            # Oversize upload rejected with 413
            monkeypatch.setenv("ORBITSCAN_MAX_UPLOAD_MB", "1")
            r_big = client.post(
                f"/api/sessions/{sid}/upload",
                data={"camera_role": "single", "pair_id": "p02"},
                files={"file": ("huge.jpg", b"\xff\xd8" + b"\x00" * (1024 * 1024 + 64), "image/jpeg")},
            )
            assert r_big.status_code == 413
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_ssrf_blocking_on_rig_and_notifier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(notifier, "SCANS_DIR", tmp_path)

    blocked_urls = [
        "http://169.254.169.254/latest/meta-data/",
        "http://0xa9fea9fe/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://0.0.0.0:80/",
    ]
    for bad in blocked_urls:
        with pytest.raises(ValueError):
            validate_outbound_url(bad)

    with TestClient(app) as client:
        for bad in (
            "http://169.254.169.254/latest/meta-data/",
            "file:///etc/passwd",
            "http://metadata.google.internal/",
        ):
            assert client.post("/api/rig/connect", json={"url": bad}).status_code == 400
            assert client.post("/api/rig/auto-connect", json={"url": bad}).status_code == 400
            assert client.post("/api/notifications/config", json={"webhook_url": bad}).status_code == 400
            assert client.post("/api/notifications/config", json={"ntfy_server": bad}).status_code == 400

        # Outbound webhooks must also reject loopback targets
        assert client.post("/api/notifications/config", json={"webhook_url": "http://127.0.0.1:9999/hook"}).status_code == 400
        assert client.post("/api/notifications/config", json={"webhook_url": "http://localhost:9999/hook"}).status_code == 400

        # Unbounded extra_urls on /api/rig/discover must be rejected with 400
        too_many = [f"http://192.0.2.{i}" for i in range(1, 20)]
        assert client.post("/api/rig/discover", json={"extra_urls": too_many, "scan_lan": False}).status_code == 400


def test_rig_discover_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    async def _fake_discover(*, extra_urls=None, scan_lan=True, timeout_s=0.6):
        return {
            "scanned_count": 3,
            "elapsed_ms": 12,
            "rigs": [
                {
                    "url": "http://orbitscan-rig.local",
                    "hostname": "orbitscan-rig.local",
                    "ip": "192.0.2.42",
                    "fw_version": "0.2.0",
                    "motor_type": "28BYJ-48",
                    "rssi": -54,
                    "latency_ms": 8.4,
                    "button_ready": True,
                    "ap_mode": False,
                    "auth_required": False,
                }
            ],
        }

    monkeypatch.setattr(hub.rig, "discover_rigs", _fake_discover)

    with TestClient(app) as client:
        r_get = client.get("/api/rig/discover?scan_lan=false")
        assert r_get.status_code == 200
        d1 = r_get.json()
        assert d1["scanned_count"] == 3
        assert len(d1["rigs"]) == 1
        assert d1["rigs"][0]["fw_version"] == "0.2.0"
        assert d1["rigs"][0]["button_ready"] is True

        r_post = client.post("/api/rig/discover", json={"scan_lan": False, "extra_urls": ["http://orbitscan-rig.local"]})
        assert r_post.status_code == 200
        assert r_post.json()["rigs"][0]["hostname"] == "orbitscan-rig.local"


def test_physical_button_trigger_dedupe_status_and_sse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)

    next_seq = max(4201, hub.rig.button_trigger_seq + 10)

    with TestClient(app) as client:
        # 1. Push trigger from ESP32 GPIO 27 short press (start_scan)
        r1 = client.post(
            "/api/rig/button-trigger",
            json={
                "action": "start_scan",
                "seq": next_seq,
                "press_ms": 210,
                "hostname": "orbitscan-rig.local",
                "ip": "192.0.2.42",
                "fw_version": "0.2.0",
            },
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["ok"] is True
        assert b1["deduplicated"] is False
        assert b1["event"]["action"] == "start_scan"
        assert b1["event"]["seq"] == next_seq
        assert b1["event"]["source"] == "esp32_push"

        assert "photos" not in b1["event"] and "scan_plan" not in b1["event"]

        # 2. Duplicate seq is cleanly deduplicated
        r2 = client.post(
            "/api/rig/button-trigger",
            json={"action": "start_scan", "seq": next_seq, "press_ms": 210},
        )
        assert r2.status_code == 200
        assert r2.json()["deduplicated"] is True

        # 3. GET /api/rig/status exposes last_button_event & button_trigger_seq
        st = client.get("/api/rig/status").json()
        assert st["last_button_event"]["action"] == "start_scan"
        assert st["last_button_event"]["seq"] == next_seq
        assert st["button_trigger_seq"] >= next_seq

        # 4. Simulate button endpoint (abort_scan)
        r_sim = client.post("/api/rig/simulate-button", json={"action": "abort_scan", "press_ms": 1800})
        assert r_sim.status_code == 200
        sim_body = r_sim.json()
        assert sim_body["ok"] is True
        assert sim_body["event"]["action"] == "abort_scan"
        assert sim_body["event"]["source"] == "simulated"

        # 5. SSE /api/rig/events?once=true emits valid event: rig_status snapshot
        r_sse = client.get("/api/rig/events?once=true")
        assert r_sse.status_code == 200
        assert "text/event-stream" in (r_sse.headers.get("content-type") or "")
        assert "event: rig_status" in r_sse.text
        assert "abort_scan" in r_sse.text


def test_the_rig_says_how_many_photos_to_take(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)
    seq = max(5200, hub.rig.button_trigger_seq + 10)

    with TestClient(app) as client:

        def pressed(photos: Any) -> Dict[str, Any]:
            nonlocal seq
            seq += 1
            body = {"action": "start_scan", "seq": seq, "photos": photos}
            answer = client.post("/api/rig/button-trigger", json=body)
            assert answer.status_code == 200
            return answer.json()["event"]

        # Every number in the menu of the rig is one Studio has a recipe for
        menu = (REPO_ROOT / "firmware/esp32_orbitscan_rig/src/knob_ui.cpp").read_text(encoding="utf-8")
        numbers = [int(n) for n in re.findall(r'\{(\d+), "\1"\}', menu)]
        assert numbers == [36, 72, 96, 180]
        for photos in numbers:
            event = pressed(photos)
            plan = event["scan_plan"]
            assert event["photos"] == photos == len(plan["elevation_angles"]) * plan["shots_per_ring"]

        # Anything else leaves it to Studio
        for photos in (0, 50, -36, "36", True, 36.0, 36.5, None, [36]):
            assert "scan_plan" not in pressed(photos)

    # Whoever changes the plan of one scan does not change the next one
    _scan_plan_for_photos(36)["elevation_angles"].clear()
    assert len(_scan_plan_for_photos(36)["elevation_angles"]) == 2


def test_the_number_of_photos_also_arrives_by_asking_the_rig() -> None:
    class _Client:
        is_closed = False

        async def get(self, url: str, **_kw: Any) -> httpx.Response:
            status = {"button_trigger_seq": 7, "pending_action": "start_scan", "scan_photos": 72}
            return httpx.Response(200, json=status, request=httpx.Request("GET", url))

        async def post(self, url: str, **_kw: Any) -> httpx.Response:
            return httpx.Response(200, json={}, request=httpx.Request("POST", url))

    rig = RigController()
    rig.connected, rig.url, rig.is_simulated = True, "http://orbitscan-rig.local", False
    rig._client = _Client()  # type: ignore[assignment]
    event = asyncio.run(rig.poll_once())
    assert event is not None and (event["action"], event["photos"]) == ("start_scan", 72)


def test_rig_events_sse_streams_live_button_event(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify an active SSE subscriber receives live `event: rig_button` when triggered."""
    from backend.server import rig_events_sse

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)

    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    live_seq = hub.rig.button_trigger_seq + 50

    async def _run() -> Dict[str, Any]:
        resp = await rig_events_sse(_FakeRequest(), once=False)  # type: ignore[arg-type]
        aiter = resp.body_iterator
        chunks = []
        try:
            # 1. Initial rig_status snapshot
            first = await anext(aiter)
            chunks.append(first if isinstance(first, str) else first.decode("utf-8"))

            # 2. Fire a live physical button trigger while SSE stream is active
            deduped, ev = await hub.rig.handle_button_trigger(
                "start_scan",
                seq=live_seq,
                press_ms=195,
                source="esp32_push",
                hostname="orbitscan-rig.local",
                ip="192.0.2.42",
                fw_version="0.2.0",
            )
            assert deduped is False
            assert ev["seq"] == live_seq

            # 3. Read the pushed SSE event
            second = await anext(aiter)
            chunks.append(second if isinstance(second, str) else second.decode("utf-8"))
        finally:
            await aiter.aclose()
        return {"chunks": chunks}

    out = asyncio.run(asyncio.wait_for(_run(), timeout=5.0))
    c0, c1 = out["chunks"]
    assert c0.startswith("event: rig_status\ndata: ")
    assert c1.startswith("event: rig_button\ndata: ")
    payload = json.loads(c1.split("data: ", 1)[1].strip())
    assert payload["action"] == "start_scan"
    assert payload["seq"] == live_seq


def test_websocket_rejects_cross_site_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"name": "WS Origin Test"}).json()
        sid = sess["id"]
        try:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(
                    f"/ws/{sid}?role=studio",
                    headers={"Origin": "https://evil.example.com"},
                ):
                    pass
            assert exc_info.value.code == 1008
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_tls_cert_is_non_ca_leaf_with_0600_key(tmp_path: Path) -> None:
    cert_path, key_path, _ = ensure_tls_certificate(tmp_path, lan_ip="192.0.2.10")
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())

    bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert bc.ca is False

    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in list(eku)

    mode = stat.S_IMODE(os.stat(key_path).st_mode)
    assert mode == 0o600, f"Expected 0o600 private key mode, got {oct(mode)}"


def test_rig_discover_never_leaks_rig_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORBITSCAN_RIG_TOKEN", "do-not-broadcast-me")
    seen_headers: List[Dict[str, str]] = []

    class _SpyClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_SpyClient":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, headers: Dict[str, str] | None = None, **kwargs: Any) -> httpx.Response:
            seen_headers.append(dict(headers or {}))
            return httpx.Response(
                200,
                json={"online": True, "fw_version": "0.2.0", "hostname": "orbitscan-rig.local"},
                request=httpx.Request("GET", url),
            )

    from backend import rig_controller

    monkeypatch.setattr(rig_controller.httpx, "AsyncClient", _SpyClient)
    res = asyncio.run(hub.rig.discover_rigs(extra_urls=["http://192.0.2.55"], scan_lan=False))
    assert len(res["rigs"]) >= 1
    assert len(seen_headers) >= 1
    for hdrs in seen_headers:
        assert "X-OrbitScan-Token" not in hdrs
        assert "Authorization" not in hdrs


def test_connect_local_mdns_falls_back_to_lan_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend import rig_controller

    rig = rig_controller.RigController()
    seen_urls: list[str] = []

    async def _no_mdns(hostname: str, timeout_s: float = 0.8) -> str | None:
        return None

    async def _fake_discover(*, extra_urls=None, scan_lan=True, timeout_s=0.55, include_mdns=True):
        assert include_mdns is False
        assert scan_lan is True
        return {
            "scanned_count": 254,
            "elapsed_ms": 12,
            "rigs": [
                {
                    "url": "http://192.168.10.121",
                    "hostname": "orbitscan-rig.local",
                    "ip": "192.168.10.121",
                    "fw_version": "0.2.0",
                    "motor_type": "NEMA17",
                }
            ],
        }

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.host == "192.168.10.121":
            return httpx.Response(
                200,
                json={
                    "online": True,
                    "fw_version": "0.2.0",
                    "hostname": "orbitscan-rig.local",
                    "motor_type": "NEMA17",
                    "rig_profile": "xl_450",
                    "elev_mode": "stepper",
                    "elevation_gear_ratio": 20.0,
                    "ip": "192.168.10.121",
                },
            )
        raise httpx.ConnectError("mDNS failed", request=request)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(rig_controller, "_resolve_local_ipv4", _no_mdns)
    monkeypatch.setattr(rig, "discover_rigs", _fake_discover)
    monkeypatch.setattr(rig_controller.httpx, "AsyncClient", lambda *a, **kw: real_client(*a, transport=httpx.MockTransport(_handler), **kw))

    st = asyncio.run(rig.connect("http://orbitscan-rig.local"))
    assert rig.connected is True
    assert rig.url == "http://192.168.10.121"
    assert rig.hostname == "orbitscan-rig.local"
    assert st["rig_profile"] == "xl_450"
    assert seen_urls == ["http://192.168.10.121/status"]


def test_connect_local_mdns_uses_fast_ipv4_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend import rig_controller

    rig = rig_controller.RigController()
    seen_urls: list[str] = []

    async def _fast_mdns(hostname: str, timeout_s: float = 0.8) -> str | None:
        assert hostname == "orbitscan-rig.local"
        return "192.168.10.121"

    async def _fail_discover(**kwargs):
        raise AssertionError("discover_rigs must not be called when fast IPv4 resolve succeeds")

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "online": True,
                "fw_version": "0.2.0",
                "hostname": "orbitscan-rig.local",
                "rig_profile": "xl_450",
                "ip": "192.168.10.121",
            },
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(rig_controller, "_resolve_local_ipv4", _fast_mdns)
    monkeypatch.setattr(rig, "discover_rigs", _fail_discover)
    monkeypatch.setattr(rig_controller.httpx, "AsyncClient", lambda *a, **kw: real_client(*a, transport=httpx.MockTransport(_handler), **kw))

    asyncio.run(rig.connect("http://orbitscan-rig.local"))
    assert rig.connected is True
    assert rig.url == "http://192.168.10.121"
    assert seen_urls == ["http://192.168.10.121/status"]


def test_connect_local_mdns_fallback_rejects_mismatched_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend import rig_controller

    rig = rig_controller.RigController()

    async def _no_mdns(hostname: str, timeout_s: float = 0.8) -> str | None:
        return None

    async def _fake_discover(*, extra_urls=None, scan_lan=True, timeout_s=0.55, include_mdns=True):
        return {
            "scanned_count": 254,
            "elapsed_ms": 12,
            "rigs": [
                {
                    "url": "http://192.168.10.199",
                    "hostname": "other-rig.local",
                    "ip": "192.168.10.199",
                }
            ],
        }

    monkeypatch.setattr(rig_controller, "_resolve_local_ipv4", _no_mdns)
    monkeypatch.setattr(rig, "discover_rigs", _fake_discover)

    with pytest.raises(RuntimeError, match="orbitscan-rig.local"):
        asyncio.run(rig.connect("http://orbitscan-rig.local"))
    assert rig.connected is False
