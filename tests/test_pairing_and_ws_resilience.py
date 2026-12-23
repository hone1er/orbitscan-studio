# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for phone pairing, Bonjour advertisement, WebSocket resilience, and mid-scan recovery."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional
import urllib.parse

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from backend import bonjour as bonjour_mod
from backend.bonjour import BonjourAdvertiser
import backend.server as server
from backend.server import SCANS_DIR, app, hub
from backend.tls_certs import cert_public_key_sha256, ensure_tls_certificate


def _reset_pairing_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(server, "CERTS_DIR", tmp_path / "certs")
    with server._PAIR_CODES_LOCK:
        server._PAIR_CODES.clear()
    with server._PAIR_EXCHANGE_FAILS_LOCK:
        server._PAIR_EXCHANGE_FAILS.clear()
    with server._PAIRED_DEVICES_LOCK:
        server._PAIRED_DEVICES_CACHE = None


def _write_self_signed_cert(path: Path, private_key: Any) -> Path:
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OrbitScan Test")])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
    )
    if isinstance(private_key, ed25519.Ed25519PrivateKey):
        cert = builder.sign(private_key, None)
    else:
        cert = builder.sign(private_key, hashes.SHA256())
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return path


def _parse_qr_fragment(url: str) -> Dict[str, str]:
    parsed = urllib.parse.urlparse(url)
    out: Dict[str, str] = {}
    if not parsed.fragment:
        return out
    for part in parsed.fragment.split("&"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# 1. Certificate Public Key SHA-256 (RSA PKCS#1 & EC Uncompressed Point)
# ---------------------------------------------------------------------------


def test_cert_public_key_sha256_rsa_ec_and_edge_cases(tmp_path: Path) -> None:
    # RSA certificate (matches ensure_tls_certificate & Apple SecKeyCopyExternalRepresentation)
    cert_path, _key_path, _ip = ensure_tls_certificate(tmp_path / "rsa_certs", lan_ip="192.0.2.50")
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    pub_rsa = cert.public_key()
    assert isinstance(pub_rsa, rsa.RSAPublicKey)
    expected_rsa = hashlib.sha256(
        pub_rsa.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.PKCS1)
    ).hexdigest()
    got_rsa = cert_public_key_sha256(cert_path)
    assert got_rsa == expected_rsa
    assert got_rsa is not None and len(got_rsa) == 64

    # EC (P-256) certificate -> X9.62 uncompressed point
    ec_key = ec.generate_private_key(ec.SECP256R1())
    ec_cert_path = _write_self_signed_cert(tmp_path / "ec.crt", ec_key)
    expected_ec = hashlib.sha256(
        ec_key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    ).hexdigest()
    got_ec = cert_public_key_sha256(ec_cert_path)
    assert got_ec == expected_ec
    assert got_ec is not None and len(got_ec) == 64

    # Unsupported key type (Ed25519), missing file, corrupt file -> None
    ed_cert_path = _write_self_signed_cert(tmp_path / "ed25519.crt", ed25519.Ed25519PrivateKey.generate())
    assert cert_public_key_sha256(ed_cert_path) is None
    assert cert_public_key_sha256(tmp_path / "nonexistent.crt") is None
    bad_path = tmp_path / "corrupt.crt"
    bad_path.write_text("not-a-cert", encoding="utf-8")
    assert cert_public_key_sha256(bad_path) is None


# ---------------------------------------------------------------------------
# 2. QR Fragment (#pk, #alt, #pair) & Bench QR Isolation
# ---------------------------------------------------------------------------


def test_qr_fragments_pk_alt_pair_and_bench_qr_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_pairing_state(monkeypatch, tmp_path)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-secret-token-xyz")
    cert_path, _kp, _ip = ensure_tls_certificate(server.CERTS_DIR, lan_ip="192.0.2.25")
    expected_pk = cert_public_key_sha256(cert_path)
    assert expected_pk is not None

    monkeypatch.setattr(hub, "protocol", "https")
    monkeypatch.setattr(hub, "port", 8443)
    monkeypatch.setattr(hub, "lan_ip", "192.0.2.25")
    monkeypatch.setattr(hub, "usb_ip", "172.20.10.2")
    monkeypatch.setattr(hub, "all_local_ips", ["192.0.2.25", "172.20.10.2"])
    monkeypatch.setattr(hub, "_net_cache_at", time.monotonic())
    monkeypatch.setattr(server, "_mdns_hostname", lambda: "studio-test.local")

    captured: List[str] = []
    orig_render = server._render_qr_png

    def _capture_render(url: str) -> bytes:
        captured.append(url)
        return orig_render(url)

    monkeypatch.setattr(server, "_render_qr_png", _capture_render)

    headers = {"Authorization": "Bearer master-secret-token-xyz"}
    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "QR Frag Test"}, headers=headers).json()["id"]
        try:
            pc_res = client.post("/api/auth/pair-code", headers=headers)
            assert pc_res.status_code == 200
            pair_code = pc_res.json()["code"]
            assert pair_code and len(pair_code) >= 20

            # /api/qr?pair=1 mints an ephemeral single-use pair code server-side (never in query string!)
            r_qr = client.get(f"/api/qr?session_id={sid}&transport=wifi&pair=1&nonce=1", headers=headers)
            assert r_qr.status_code == 200
            assert r_qr.headers.get("cache-control") == "private, no-store"
            qr_url = captured[-1]
            assert qr_url.startswith(f"https://192.0.2.25:8443/phone?session={sid}#")
            frag = _parse_qr_fragment(qr_url)
            assert frag["pk"] == expected_pk
            assert "pair" in frag and len(frag["pair"]) >= 20
            assert server._has_active_pair_code(frag["pair"]) is True
            alts = [urllib.parse.unquote(a) for a in frag["alt"].split(",")]
            assert "https://172.16.0.2:8443" not in alts  # sanity
            assert "https://172.20.10.2:8443" in alts
            assert "https://studio-test.local:8443" in alts
            assert all("192.0.2.25" not in a for a in alts)
            assert len(alts) <= 4

            # /api/qr without pair=1 omits pair= cleanly
            r_plain_qr = client.get(f"/api/qr?session_id={sid}&transport=wifi", headers=headers)
            assert r_plain_qr.status_code == 200
            plain_frag = _parse_qr_fragment(captured[-1])
            assert plain_frag["pk"] == expected_pk
            assert "pair" not in plain_frag

            # /api/bench-qr MUST NEVER embed pair= even if passed in query string
            r_bench = client.get(f"/api/bench-qr?transport=wifi&pair=1&pair_code={pair_code}", headers=headers)
            assert r_bench.status_code == 200
            bench_frag = _parse_qr_fragment(captured[-1])
            assert bench_frag["pk"] == expected_pk
            assert "pair" not in bench_frag
            assert "alt" in bench_frag

            # HTTP mode omits pk= cleanly
            monkeypatch.setattr(hub, "protocol", "http")
            r_http = client.get(f"/api/qr?session_id={sid}&transport=wifi", headers=headers)
            assert r_http.status_code == 200
            http_frag = _parse_qr_fragment(captured[-1])
            assert "pk" not in http_frag
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


# ---------------------------------------------------------------------------
# 3. Ephemeral Pair Code, Per-Device Tokens, Rate Limit, Revocation & Perms
# ---------------------------------------------------------------------------


def test_ephemeral_pair_code_exchange_auth_revocation_ttl_and_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_pairing_state(monkeypatch, tmp_path)

    # Open LAN mode -> auth_required False, code None
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    with TestClient(app) as open_client:
        res_open = open_client.post("/api/auth/pair-code")
        assert res_open.status_code == 200
        assert res_open.json() == {"auth_required": False, "code": None, "expires_in": 0}

    # Token-protected Studio mode
    master_token = "master-orbitscan-secret-999"
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", master_token)
    master_headers = {"Authorization": f"Bearer {master_token}"}

    with TestClient(app) as client:
        # Unauthenticated cannot mint pair-code
        assert client.post("/api/auth/pair-code").status_code == 401

        # Authenticated mints pair code; only SHA-256 digest stored in memory
        pc = client.post("/api/auth/pair-code", headers=master_headers)
        assert pc.status_code == 200
        pc_body = pc.json()
        assert pc_body["auth_required"] is True
        assert pc_body["expires_in"] == 120
        code = pc_body["code"]
        assert isinstance(code, str) and len(code) >= 24
        with server._PAIR_CODES_LOCK:
            assert code not in server._PAIR_CODES
            assert hashlib.sha256(code.encode("utf-8")).hexdigest() in server._PAIR_CODES

        # Public /api/auth/pair-exchange works without master token, consumes single-use code, sets cookie
        ex = client.post(
            "/api/auth/pair-exchange",
            json={"code": code, "device_name": "Bench iPhone 16 Pro"},
        )
        assert ex.status_code == 200, ex.text
        ex_body = ex.json()
        assert ex_body["ok"] is True
        device_id = ex_body["device_id"]
        device_token = ex_body["device_token"]
        assert device_id.startswith("dev_")
        assert device_token.startswith("osd_")
        assert ex_body["device_name"] == "Bench iPhone 16 Pro"
        assert master_token not in ex.text
        set_cookie = (ex.headers.get("set-cookie") or "").lower()
        assert "orbitscan_session=" in set_cookie
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie
        dev_cookie = client.cookies.get(server.SESSION_COOKIE_NAME)
        assert dev_cookie is not None
        assert dev_cookie != server.make_session_cookie_value(master_token)
        assert dev_cookie.startswith(f"dev.{device_id}.")

        # Paired devices file has strict 0o600 permissions and stores ONLY token_sha256
        pd_path = server.CERTS_DIR / "paired_devices.json"
        assert pd_path.is_file()
        assert stat.S_IMODE(os.stat(pd_path).st_mode) == 0o600
        raw_disk = pd_path.read_text(encoding="utf-8")
        assert device_token not in raw_disk
        assert master_token not in raw_disk
        assert hashlib.sha256(device_token.encode("utf-8")).hexdigest() in raw_disk

        # Single-use: second exchange with the exact same code fails with 401
        client.cookies.clear()
        ex_replay = client.post("/api/auth/pair-exchange", json={"code": code, "device_name": "Replay"})
        assert ex_replay.status_code == 401

        # Device token authenticates HTTP requests, WebSockets, and /api/auth/session
        dev_headers = {"Authorization": f"Bearer {device_token}"}
        sid = client.post("/api/sessions", json={"name": "Device Auth Test"}, headers=dev_headers).json()["id"]
        try:
            # H1: Device token CANNOT perform pairing administration (403)
            assert client.post("/api/auth/pair-code", headers=dev_headers).status_code == 403
            assert client.get("/api/auth/devices", headers=dev_headers).status_code == 403
            assert client.delete(f"/api/auth/devices/{device_id}", headers=dev_headers).status_code == 403
            # Track C2 Medium: Device token AND device cookie denied (403) on host-admin, execution-consent & secrets routes
            dev_cookie_headers = {"Cookie": f"{server.SESSION_COOKIE_NAME}={dev_cookie}"}
            admin_checks = [
                ("POST", "/api/cad-agent/execution-consent", {"enabled": True, "acknowledged_risk": True}),
                ("POST", "/api/cad-agent/config", {"ai_provider": "ollama"}),
                ("POST", "/api/cad-agent/test-connection", {}),
                ("GET", "/api/cad-agent/mcp-config", None),
                ("GET", "/api/notifications/config", None),
                ("POST", "/api/extensions/store/install", {"id": "demo"}),
                ("POST", f"/api/sessions/{sid}/open-in-slicer", {"version": "scan"}),
            ]
            for method, path, body in admin_checks:
                kwargs = {"json": body} if body is not None else {}
                assert client.request(method, path, headers=dev_headers, **kwargs).status_code == 403, f"token allowed {method} {path}"
                assert client.request(method, path, headers=dev_cookie_headers, **kwargs).status_code == 403, f"cookie allowed {method} {path}"
            # Master token is never blocked with 403 on those routes
            assert client.get("/api/notifications/config", headers=master_headers).status_code != 403
            assert client.get("/api/cad-agent/mcp-config", headers=master_headers).status_code != 403
            assert server._is_device_paired(device_id) is True
            assert client.get(f"/api/qr?session_id={sid}&pair=1", headers=dev_headers).status_code == 403

            assert client.get("/api/rig/status", headers={"X-OrbitScan-Token": device_token}).status_code == 200

            r_sess = client.post("/api/auth/session", json={"token": device_token})
            assert r_sess.status_code == 200
            assert r_sess.json()["ok"] is True
            sess_cookie = client.cookies.get(server.SESSION_COOKIE_NAME)
            assert sess_cookie is not None
            assert sess_cookie != server.make_session_cookie_value(master_token)
            assert sess_cookie.startswith(f"dev.{device_id}.")
            assert client.get("/api/rig/status").status_code == 200

            # GET /api/auth/devices exposes metadata only (never hashes/tokens)
            dev_list_res = client.get("/api/auth/devices", headers=master_headers)
            assert dev_list_res.status_code == 200
            devs = dev_list_res.json()["devices"]
            assert len(devs) == 1
            assert set(devs[0].keys()) == {"device_id", "device_name", "created_at", "allow_cad_exec"}
            assert devs[0]["device_id"] == device_id
            assert devs[0]["allow_cad_exec"] is False
            assert "token_sha256" not in dev_list_res.text
            assert device_token not in dev_list_res.text

            # H2: Keep a live WebSocket open using the device token while revoking
            with client.websocket_connect(f"/ws/{sid}?role=single", headers=dev_headers) as live_dev_ws:
                assert live_dev_ws.receive_json()["type"] == "devices_updated"

                # DELETE /api/auth/devices/{device_id} revokes token, cookie, AND live WebSocket immediately!
                r_del = client.delete(f"/api/auth/devices/{device_id}", headers=master_headers)
                assert r_del.status_code == 200
                assert r_del.json() == {"ok": True, "revoked": device_id}

                with pytest.raises(WebSocketDisconnect) as live_exc:
                    live_dev_ws.receive_json()
                assert live_exc.value.code == 1008
                assert live_exc.value.reason == "device_revoked"

            # B1: Revocation must reject requests even WITHOUT clearing cookies!
            assert client.get("/api/rig/status").status_code == 401  # cookie only
            assert client.get("/api/rig/status", headers=dev_headers).status_code == 401  # revoked header + cookie
            # Invalid header must fail closed even if a valid master cookie is present
            client.cookies.set(server.SESSION_COOKIE_NAME, server.make_session_cookie_value(master_token))
            assert client.get("/api/rig/status", headers=dev_headers).status_code == 401
            client.cookies.clear()

            assert client.delete(f"/api/auth/devices/{device_id}", headers=master_headers).status_code == 404
            assert client.get("/api/rig/status", headers=dev_headers).status_code == 401
            assert client.post("/api/auth/session", json={"token": device_token}).status_code == 401
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(f"/ws/{sid}?role=single", headers=dev_headers):
                    pass
            assert exc_info.value.code == 1008
        finally:
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)

        # TTL expiry: expired pair code cannot be exchanged
        expired_code, _ = server._create_pair_code(ttl_s=0.05)
        with server._PAIR_CODES_LOCK:
            exp_digest = hashlib.sha256(expired_code.encode("utf-8")).hexdigest()
            server._PAIR_CODES[exp_digest] = time.monotonic() - 1.0
        assert server._has_active_pair_code(expired_code) is False
        assert client.post("/api/auth/pair-exchange", json={"code": expired_code}).status_code == 401

        # Rate-limit: after 5 failed attempts in 60s (we already did 2 above: replay + expired),
        # remaining failures up to 5 return 401, and the 6th returns 429
        with server._PAIR_EXCHANGE_FAILS_LOCK:
            server._PAIR_EXCHANGE_FAILS.clear()
        for _ in range(5):
            r_fail = client.post("/api/auth/pair-exchange", json={"code": "wrong-code"})
            assert r_fail.status_code == 401
        r_limited = client.post("/api/auth/pair-exchange", json={"code": "wrong-code"})
        assert r_limited.status_code == 429


# ---------------------------------------------------------------------------
# 4. WebSocket Zombie Closure, send_lock Serialization, & Probe Throttling
# ---------------------------------------------------------------------------


def test_broadcast_closes_dead_sockets_and_serializes_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    sid = "ws_resilience_unit_test"
    orig_clients = dict(hub.clients)
    hub.clients.pop(sid, None)

    class _FakeWS:
        def __init__(self, *, fail_send: bool = False, delay_s: float = 0.0) -> None:
            self.fail_send = fail_send
            self.delay_s = delay_s
            self.sent_text: List[str] = []
            self.sent_bytes: List[bytes] = []
            self.closed_calls: List[tuple[int, str]] = []
            self.in_send = False
            self.overlap_detected = False
            self.was_in_clients_when_closed: Optional[bool] = None

        async def send_text(self, text: str) -> None:
            if self.in_send:
                self.overlap_detected = True
            self.in_send = True
            try:
                if self.delay_s > 0:
                    await asyncio.sleep(self.delay_s)
                if self.fail_send:
                    raise TimeoutError("simulated stalled socket")
                self.sent_text.append(text)
            finally:
                self.in_send = False

        async def send_bytes(self, data: bytes) -> None:
            self.sent_bytes.append(data)

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.was_in_clients_when_closed = self in hub.clients.get(sid, {})
            self.closed_calls.append((code, reason))

    async def _run() -> None:
        dead_phone = _FakeWS(fail_send=True)
        healthy_studio = _FakeWS(delay_s=0.02)
        hub.clients[sid] = {
            dead_phone: {
                "client_id": "p1",
                "role": "single",
                "device_name": "Stalled iPhone",
                "send_lock": asyncio.Lock(),
            },
            healthy_studio: {
                "client_id": "s1",
                "role": "studio",
                "device_name": "Mac Studio",
                "send_lock": asyncio.Lock(),
            },
        }

        # 1. Failing phone socket is actively closed (code=1011) BEFORE popping, and studio gets updated devices
        await hub.broadcast(sid, {"type": "fire_shutter", "pair_id": "auto_r1_001"})
        assert dead_phone not in hub.clients[sid]
        assert len(dead_phone.closed_calls) == 1
        assert dead_phone.closed_calls[0][0] == 1011
        assert dead_phone.was_in_clients_when_closed is True
        studio_msgs = [json.loads(t) for t in healthy_studio.sent_text]
        assert any(m["type"] == "fire_shutter" for m in studio_msgs)
        dev_updates = [m for m in studio_msgs if m["type"] == "devices_updated"]
        assert len(dev_updates) == 1
        assert dev_updates[0]["devices"] == []

        # 2. Concurrent broadcasts serialize cleanly via meta["send_lock"] (zero overlap)
        await asyncio.gather(
            hub.broadcast(sid, {"type": "ping_a"}),
            hub.broadcast(sid, {"type": "ping_b"}),
            hub.broadcast(sid, {"type": "ping_c"}),
        )
        assert healthy_studio.overlap_detected is False

        # 3. _send_live_frames skips immediately when send_lock is already held
        studio_meta = hub.clients[sid][healthy_studio]
        studio_meta["live_latest"] = b"\xff\xd8\xffframe"
        async with studio_meta["send_lock"]:
            await hub._send_live_frames(healthy_studio, studio_meta)
        assert healthy_studio.sent_bytes == []

        # 4. sync_live_view actively closes failed sockets as well
        dead_lv_phone = _FakeWS(fail_send=True)
        hub.clients[sid][dead_lv_phone] = {
            "client_id": "p2",
            "role": "single",
            "device_name": "LV Phone",
            "supports_live_view": True,
            "send_lock": asyncio.Lock(),
        }
        hub.live_view_sessions.add(sid)
        await hub.sync_live_view(sid)
        assert dead_lv_phone not in hub.clients[sid]
        assert len(dead_lv_phone.closed_calls) == 1
        assert dead_lv_phone.closed_calls[0][0] == 1011
        assert dead_lv_phone.was_in_clients_when_closed is True

    try:
        asyncio.run(_run())
    finally:
        hub.live_view_sessions.discard(sid)
        hub.clients.clear()
        hub.clients.update(orig_clients)


def test_clock_ping_skips_network_probe_during_active_autoscan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    refresh_calls: List[float] = []
    refresh_seen = threading.Event()
    orig_auto_scans = dict(hub.auto_scans)
    hub.auto_scans.clear()

    def _spy_refresh(max_age_s: float = 30.0) -> None:
        refresh_calls.append(max_age_s)
        refresh_seen.set()

    monkeypatch.setattr(hub, "refresh_network_soon", _spy_refresh)

    try:
        with TestClient(app) as client:
            sid = client.post("/api/sessions", json={"name": "Throttle Test"}).json()["id"]
            try:
                with client.websocket_connect(f"/ws/{sid}?role=single") as phone:
                    phone.send_json({"type": "hello"})
                    # Drain hello replies
                    for _ in range(4):
                        if phone.receive_json().get("type") == "studio_hello":
                            break

                    # While auto-scan is active, clock_ping MUST NOT invoke refresh_network_soon.
                    # Send two sequential pings so receiving the second pong proves the server
                    # finished executing the post-pong block of the first ping.
                    hub.auto_scans[sid] = {"status": "running"}
                    for t0 in (100.0, 101.0):
                        phone.send_json({"type": "clock_ping", "t0": t0})
                        for _ in range(4):
                            if phone.receive_json().get("type") == "clock_pong":
                                break
                    assert refresh_calls == []

                    # Once auto-scan finishes, clock_ping calls refresh_network_soon with 30.0s throttle
                    hub.auto_scans.pop(sid, None)
                    phone.send_json({"type": "clock_ping", "t0": 200.0})
                    for _ in range(4):
                        if phone.receive_json().get("type") == "clock_pong":
                            break
                    assert refresh_seen.wait(timeout=1.0)
                    assert refresh_calls == [30.0]
            finally:
                hub.auto_scans.pop(sid, None)
                shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)
    finally:
        hub.auto_scans.clear()
        hub.auto_scans.update(orig_auto_scans)


# ---------------------------------------------------------------------------
# 5. instance_id Validation & Duplicate Socket Eviction (code=4000, "replaced")
# ---------------------------------------------------------------------------


def test_instance_id_validation_and_duplicate_socket_eviction(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(app) as client:
        sid_a = client.post("/api/sessions", json={"name": "Instance A"}).json()["id"]
        sid_b = client.post("/api/sessions", json={"name": "Instance B"}).json()["id"]
        try:
            # Invalid instance_id query params rejected with 1008
            for bad in ("short", "has space here", "../etc/passwd", "x" * 65, "bad$char_1234"):
                with pytest.raises(WebSocketDisconnect) as exc_info:
                    with client.websocket_connect(f"/ws/{sid_a}?role=single&instance_id={urllib.parse.quote(bad)}"):
                        pass
                assert exc_info.value.code == 1008

            # Valid instance_id evicts older socket in same session AND across sessions with code 4000 ("replaced")
            iid = "iphone_inst_abcdef123456"
            with client.websocket_connect(f"/ws/{sid_a}?role=single&instance_id={iid}") as old_ws:
                assert old_ws.receive_json()["type"] == "devices_updated"
                assert len(hub.connected_devices(sid_a)) == 1

                # Reconnect on same session with same instance_id -> old_ws closed with 4000/"replaced"
                with client.websocket_connect(f"/ws/{sid_a}?role=single&instance_id={iid}") as mid_ws:
                    assert mid_ws.receive_json()["type"] == "devices_updated"
                    assert len(hub.connected_devices(sid_a)) == 1
                    with pytest.raises(WebSocketDisconnect) as old_disc:
                        old_ws.receive_json()
                    assert old_disc.value.code == 4000
                    assert old_disc.value.reason == "replaced"

                    # Connect on DIFFERENT session with same instance_id via hello -> mid_ws evicted with 4000
                    with client.websocket_connect(f"/ws/{sid_b}?role=single") as new_ws:
                        assert new_ws.receive_json()["type"] == "devices_updated"
                        new_ws.send_json({"type": "hello", "instance_id": iid})
                        for _ in range(4):
                            if new_ws.receive_json().get("type") == "studio_hello":
                                break
                        assert len(hub.connected_devices(sid_a)) == 0
                        assert len(hub.connected_devices(sid_b)) == 1
                        with pytest.raises(WebSocketDisconnect) as mid_disc:
                            mid_ws.receive_json()
                        assert mid_disc.value.code == 4000
                        assert mid_disc.value.reason == "replaced"
        finally:
            shutil.rmtree(SCANS_DIR / sid_a, ignore_errors=True)
            shutil.rmtree(SCANS_DIR / sid_b, ignore_errors=True)


# ---------------------------------------------------------------------------
# 6. Auto-Scan Mid-Scan Disconnect Grace Recovery, Timeout, Retry & E-Stop
# ---------------------------------------------------------------------------


def test_autoscan_disconnect_grace_recovery_timeout_retry_and_estop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(hub.rig, "_stop_requested", False)
    hub.clients.clear()
    hub.upload_waiters.clear()

    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "Grace Test"}).json()["id"]
    monkeypatch.setattr(hub.rig, "_stop_requested", False)

    class _DummyWS:
        def __init__(self, on_fire: Any = None) -> None:
            self.on_fire = on_fire
            self.messages: List[Dict[str, Any]] = []

        async def send_text(self, text: str) -> None:
            msg = json.loads(text)
            self.messages.append(msg)
            if msg.get("type") == "fire_shutter" and self.on_fire:
                self.on_fire(msg["pair_id"])

        async def close(self, code: int = 1000, reason: str = "") -> None:
            return None

    async def _run() -> None:
        # Case A: Phone disconnected at shot entry, reconnects within grace -> captures that angle seamlessly
        pushed_msgs: List[str] = []
        state_a: Dict[str, Any] = {"stop_requested": False, "captured_photos": 0, "message": ""}

        async def _push_a() -> None:
            pushed_msgs.append(str(state_a.get("message") or ""))

        def _complete_upload(pair_id: str) -> None:
            waiter = hub.upload_waiters.get((sid, pair_id))
            if waiter:
                ev, rec = waiter
                rec.append({"id": pair_id, "analysis": {"verdict": "pass"}})
                ev.set()

        async def _reconnect_soon() -> None:
            await asyncio.sleep(0.12)
            ws = _DummyWS(on_fire=_complete_upload)
            hub.clients[sid] = {
                ws: {"client_id": "p_rec", "role": "single", "device_name": "iPhone", "send_lock": asyncio.Lock()}
            }

        hub.clients[sid] = {}
        reconn_task = asyncio.create_task(_reconnect_soon())
        await server._trigger_and_capture_shot(
            session_id=sid,
            state=state_a,
            ring_num=1,
            target_angle=60.0,
            upload_timeout_s=1.0,
            push=_push_a,
            dry_run=False,
            reconnect_grace_s=2.0,
        )
        await reconn_task
        assert any("pausing turntable while waiting to reconnect" in m for m in pushed_msgs)
        assert state_a["captured_photos"] == 1

        # Case B: Phone stays disconnected beyond reconnect_grace_s -> raises RuntimeError cleanly
        hub.clients[sid] = {}
        state_b: Dict[str, Any] = {"stop_requested": False, "captured_photos": 0, "message": ""}

        async def _push_b() -> None:
            return None

        with pytest.raises(RuntimeError, match="did not reconnect"):
            await server._trigger_and_capture_shot(
                session_id=sid,
                state=state_b,
                ring_num=1,
                target_angle=80.0,
                upload_timeout_s=0.5,
                push=_push_b,
                dry_run=False,
                reconnect_grace_s=0.25,
            )

        # Case C: Phone drops mid-upload (upload timeout + 0 connected) -> waits for reconnect & retries angle once
        fire_count = {"n": 0}

        def _on_fire_drop_first(pair_id: str) -> None:
            fire_count["n"] += 1
            if fire_count["n"] == 1:
                # Simulate phone disconnecting immediately after fire_shutter without uploading
                hub.clients[sid] = {}

                async def _rejoin() -> None:
                    # Stay disconnected past upload_timeout_s (0.10s) so timeout sees 0 connected devices
                    await asyncio.sleep(0.25)
                    ws2 = _DummyWS(on_fire=_complete_upload)
                    hub.clients[sid] = {
                        ws2: {"client_id": "p_retry", "role": "single", "device_name": "iPhone", "send_lock": asyncio.Lock()}
                    }

                asyncio.create_task(_rejoin())

        ws_drop = _DummyWS(on_fire=_on_fire_drop_first)
        hub.clients[sid] = {
            ws_drop: {"client_id": "p_drop", "role": "single", "device_name": "iPhone", "send_lock": asyncio.Lock()}
        }
        state_c: Dict[str, Any] = {"stop_requested": False, "captured_photos": 0, "message": ""}
        await server._trigger_and_capture_shot(
            session_id=sid,
            state=state_c,
            ring_num=1,
            target_angle=100.0,
            upload_timeout_s=0.10,
            push=_push_b,
            dry_run=False,
            reconnect_grace_s=2.0,
        )
        assert fire_count["n"] == 1  # First socket saw 1 fire, second socket saw the retry and uploaded
        assert state_c["captured_photos"] == 1

        # Case C2 (L3): Phone drops mid-upload AND reconnects before timeout -> disconnect_seq triggers retry once
        fire_count_c2 = {"n": 0}

        def _on_fire_fast_drop(pair_id: str) -> None:
            fire_count_c2["n"] += 1
            if fire_count_c2["n"] == 1:
                hub.record_phone_disconnect(sid, {"role": "single"})
            else:
                _complete_upload(pair_id)

        ws_fast_drop = _DummyWS(on_fire=_on_fire_fast_drop)
        hub.clients[sid] = {
            ws_fast_drop: {"client_id": "p_fast", "role": "single", "device_name": "iPhone", "send_lock": asyncio.Lock()}
        }
        state_c2: Dict[str, Any] = {"stop_requested": False, "captured_photos": 0, "message": ""}
        await server._trigger_and_capture_shot(
            session_id=sid,
            state=state_c2,
            ring_num=1,
            target_angle=110.0,
            upload_timeout_s=0.10,
            push=_push_b,
            dry_run=False,
            reconnect_grace_s=2.0,
        )
        assert fire_count_c2["n"] == 2
        assert state_c2["captured_photos"] == 1

        # Case D: Immediate E-stop abort during reconnect grace exits promptly (<< reconnect_grace_s)
        hub.clients[sid] = {}
        state_d: Dict[str, Any] = {"stop_requested": False, "captured_photos": 0, "message": ""}

        async def _trigger_estop() -> None:
            await asyncio.sleep(0.1)
            hub.rig._stop_requested = True

        t0 = time.monotonic()
        estop_task = asyncio.create_task(_trigger_estop())
        await server._trigger_and_capture_shot(
            session_id=sid,
            state=state_d,
            ring_num=1,
            target_angle=120.0,
            upload_timeout_s=1.0,
            push=_push_b,
            dry_run=False,
            reconnect_grace_s=10.0,
        )
        await estop_task
        elapsed = time.monotonic() - t0
        assert state_d["stop_requested"] is True
        assert elapsed < 1.5

    try:
        asyncio.run(_run())
    finally:
        hub.rig._stop_requested = False
        hub.clients.clear()
        hub.upload_waiters.clear()


# ---------------------------------------------------------------------------
# 7. BonjourAdvertiser argv, shell=False & Safe No-Op Guards
# ---------------------------------------------------------------------------


def test_bonjour_advertiser_argv_and_safe_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    pk = "a" * 64
    argv = BonjourAdvertiser.build_argv(
        port=8443,
        protocol="https",
        version="0.2.0",
        auth_required=True,
        public_key_sha256=pk,
        hostname="rackmac.local",
        service_name="OrbitScan\nStudio\tPro!",
        dns_sd_bin="/usr/bin/dns-sd",
    )
    assert argv[:6] == ["/usr/bin/dns-sd", "-R", "OrbitScan Studio Pro", "_orbitscan._tcp", "local", "8443"]
    assert "ver=0.2.0" in argv
    assert "auth=1" in argv
    assert f"pk={pk}" in argv
    assert "host=rackmac.local" in argv
    assert "proto=https" in argv
    # Never contains secrets or newlines
    assert all("\n" not in arg and "\r" not in arg for arg in argv)

    # HTTP omits pk=
    argv_http = BonjourAdvertiser.build_argv(
        port=8080,
        protocol="http",
        version="0.2.0",
        auth_required=False,
        public_key_sha256=pk,
        hostname="rackmac.local",
    )
    assert "auth=0" in argv_http
    assert "proto=http" in argv_http
    assert not any(arg.startswith("pk=") for arg in argv_http)

    # Safe no-op under pytest (PYTEST_CURRENT_TEST is set)
    adv = BonjourAdvertiser()
    assert adv.start(port=8443) is False
    assert adv.is_running is False

    # Safe no-op when ORBITSCAN_DISABLE_BONJOUR=1 or dns-sd missing
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("ORBITSCAN_DISABLE_BONJOUR", "1")
    assert adv.start(port=8443) is False

    monkeypatch.delenv("ORBITSCAN_DISABLE_BONJOUR", raising=False)
    monkeypatch.setattr(bonjour_mod.shutil, "which", lambda _name: None)
    assert adv.start(port=8443) is False

    # When enabled & dns-sd available: spawns with shell=False and terminates cleanly on stop()
    spawned: Dict[str, Any] = {}

    class _FakeProc:
        def __init__(self) -> None:
            self.terminated = False
            self.alive = True

        def poll(self) -> Optional[int]:
            return None if self.alive else 0

        def terminate(self) -> None:
            self.terminated = True
            self.alive = False

        def wait(self, timeout: Optional[float] = None) -> int:
            return 0

        def kill(self) -> None:
            self.alive = False

    def _fake_popen(cmd: List[str], **kwargs: Any) -> _FakeProc:
        spawned["cmd"] = cmd
        spawned["kwargs"] = kwargs
        proc = _FakeProc()
        spawned["proc"] = proc
        return proc

    monkeypatch.setattr(bonjour_mod.shutil, "which", lambda _name: "/usr/bin/dns-sd")
    monkeypatch.setattr(bonjour_mod.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(bonjour_mod.atexit, "register", lambda _fn: None)

    assert adv.start(port=8443, protocol="https", auth_required=True, public_key_sha256=pk, hostname="rackmac.local") is True
    assert adv.is_running is True
    assert spawned["kwargs"]["shell"] is False
    assert spawned["cmd"][0] == "/usr/bin/dns-sd"
    adv.stop()
    assert spawned["proc"].terminated is True
    assert adv.is_running is False


# ---------------------------------------------------------------------------
# 8. Frontend QR Isolation & Phone Keepalive Verification
# ---------------------------------------------------------------------------


def test_frontend_phone_keepalive_and_bench_qr_never_attaches_pair_code() -> None:
    repo = Path(__file__).resolve().parent.parent
    phone_html = (repo / "frontend" / "phone.html").read_text(encoding="utf-8")
    index_html = (repo / "frontend" / "index.html").read_text(encoding="utf-8")
    js_files = sorted((repo / "frontend" / "assets" / "js").glob("*.js"))
    studio_src = index_html + "\n" + "\n".join(p.read_text(encoding="utf-8") for p in js_files)

    # phone.html has stable per-tab instance_id, 8s heartbeat, 24s silence watchdog, and visibility/pageshow/online probe
    assert "orbitscan_phone_instance_id" in phone_html
    assert "instance_id=${encodeURIComponent(wsInstanceId)}" in phone_html
    assert "WS_HEARTBEAT_MS = 8000" in phone_html
    assert "WS_SILENCE_TIMEOUT_MS = 24000" in phone_html
    assert "WS_LIVENESS_PROBE_MS = 4000" in phone_html
    assert 'window.addEventListener("pageshow"' in phone_html
    assert 'document.addEventListener("visibilitychange"' in phone_html
    assert 'window.addEventListener("online"' in phone_html
    assert "redeemPairCodeFromHash" in phone_html
    assert "history.replaceState" in phone_html
    assert "/api/auth/pair-exchange" in phone_html

    # Studio uses server-side /api/qr?pair=1 (never leaking pair_code in query string!) and never touches /api/bench-qr
    assert "pair=1&nonce=" in studio_src
    assert "pair_code=" not in studio_src
    assert "1-scan pairing active (2 min)" in studio_src
    assert "/api/bench-qr?transport=" in studio_src
    assert "bench-qr?" in studio_src and "bench-qr?transport=${encodeURIComponent(activeTransport)}`" in studio_src

    node = shutil.which("node")
    if node:
        for mod_path in js_files:
            res = subprocess.run([node, "--check", str(mod_path)], capture_output=True, text=True, check=False)
            assert res.returncode == 0, f"{mod_path.name} JS syntax error: {res.stderr}"
        for fname in ("frontend/phone.html", "frontend/index.html"):
            import json
            import re
            import tempfile

            text = (repo / fname).read_text(encoding="utf-8")
            scripts = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>(.*?)</script>", text, re.S | re.I)
            for attrs, src in scripts:
                if not src.strip():
                    continue
                if re.search(r'\btype\s*=\s*["\']?importmap\b', attrs, flags=re.I):
                    parsed_map = json.loads(src)
                    assert isinstance(parsed_map.get("imports"), dict)
                    continue
                is_module = bool(re.search(r'\btype\s*=\s*["\']?module\b', attrs, flags=re.I))
                suffix = ".mjs" if is_module else ".js"
                with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False) as tf:
                    tf.write(src)
                    tpath = tf.name
                try:
                    res = subprocess.run([node, "--check", tpath], capture_output=True, text=True, check=False)
                    assert res.returncode == 0, f"{fname} JS syntax error: {res.stderr}"
                finally:
                    Path(tpath).unlink(missing_ok=True)
