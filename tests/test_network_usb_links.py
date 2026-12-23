# SPDX-License-Identifier: AGPL-3.0-or-later
"""Black-box acceptance tests for USB-C Direct Link, Multi-IP TLS SANs, Host Allowlist, and Diagnostics."""

from __future__ import annotations

import os
import plistlib
import shutil
import socket
import ssl
import stat
import struct
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from fastapi.testclient import TestClient

from backend import server as server_mod
from backend import tls_certs
from backend.server import SCANS_DIR, _is_trusted_host, _mdns_hostname, app, hub
from backend.tls_certs import (
    build_reloading_ssl_context,
    detect_all_local_ips,
    detect_network_interfaces,
    ensure_tls_certificate,
    read_cert_sans,
)

_NETWORKSETUP_MOCK = """\
Hardware Port: Wi-Fi
Device: en0
Ethernet Address: aa:bb:cc:dd:ee:ff

Hardware Port: iPhone USB
Device: en7
Ethernet Address: 11:22:33:44:55:66

Hardware Port: Thunderbolt Bridge
Device: bridge0
Ethernet Address: 99:88:77:66:55:44
"""

_IFCONFIG_STANZAS = {
    "lo0": (
        "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
        "\tinet 127.0.0.1 netmask 0xff000000\n"
    ),
    "en0": (
        "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tether aa:bb:cc:dd:ee:ff\n"
        "\tinet 192.0.2.25 netmask 0xffffff00 broadcast 192.0.2.255\n"
        "\tstatus: active\n"
    ),
    "en7": (
        "en7: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tether 11:22:33:44:55:66\n"
        "\tinet 172.20.10.2 netmask 0xfffffff0 broadcast 172.20.10.15\n"
        "\tstatus: active\n"
    ),
    "bridge0": (
        "bridge0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tether 99:88:77:66:55:44\n"
        "\tstatus: inactive\n"
    ),
}


def _make_usbmuxd_reply(device_list: List[Dict[str, Any]]) -> bytes:
    payload = plistlib.dumps({"MessageType": "Result", "DeviceList": device_list})
    header = struct.pack("<IIII", 16 + len(payload), 1, 8, 1)
    return header + payload


def _patch_network_detection(
    monkeypatch: pytest.MonkeyPatch,
    *,
    lan_ip: str = "192.0.2.25",
    usb_ip: str | None = "172.20.10.2",
    usb_device_connected: bool = True,
) -> None:
    all_ips = [ip for ip in (lan_ip, usb_ip) if ip]
    interfaces: List[Dict[str, str]] = [{"name": "Wi-Fi", "device": "en0", "ip": lan_ip, "kind": "wifi"}]
    if usb_ip:
        interfaces.append({"name": "iPhone USB", "device": "en7", "ip": usb_ip, "kind": "usb"})

    def _fake_detect() -> Dict[str, Any]:
        return {
            "lan_ip": lan_ip,
            "usb_ip": usb_ip,
            "usb_device_connected": usb_device_connected,
            "all_local_ips": list(all_ips),
            "interfaces": [dict(item) for item in interfaces],
        }

    monkeypatch.setattr(tls_certs, "detect_network_interfaces", _fake_detect)
    monkeypatch.setattr(server_mod, "detect_network_interfaces", _fake_detect, raising=False)
    monkeypatch.setattr(tls_certs, "detect_all_local_ips", lambda: list(all_ips))
    monkeypatch.setattr(server_mod, "detect_all_local_ips", lambda: list(all_ips), raising=False)


def test_detect_network_interfaces_parses_lan_usb_usbmuxd_without_pii(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tls_certs.sys, "platform", "darwin")
    monkeypatch.setattr(tls_certs, "detect_lan_ip", lambda: "192.0.2.25")

    usb_iface_active = {"enabled": True}

    def _fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        exe = os.path.basename(cmd[0])
        if exe == "networksetup":
            return subprocess.CompletedProcess(cmd, 0, stdout=_NETWORKSETUP_MOCK, stderr="")
        if exe == "ifconfig":
            stanzas = {
                k: v for k, v in _IFCONFIG_STANZAS.items() if k != "en7" or usb_iface_active["enabled"]
            }
            if len(cmd) > 1 and cmd[-1] in stanzas:
                return subprocess.CompletedProcess(cmd, 0, stdout=stanzas[cmd[-1]], stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="".join(stanzas.values()), stderr="")
        raise AssertionError(f"Unexpected command in detect_network_interfaces: {cmd}")

    monkeypatch.setattr(tls_certs.subprocess, "run", _fake_run)

    real_socket = socket.socket
    usbmuxd_devices: List[Dict[str, Any]] = [
        {
            "DeviceID": 7,
            "Properties": {
                "ConnectionType": "USB",
                "SerialNumber": "SECRET-UDID-DO-NOT-LEAK-0042",
                "UDID": "00008140-SECRET-UDID",
            },
        }
    ]
    usbmuxd_online = {"enabled": True}

    class _FakeUnixSocket:
        def __init__(self) -> None:
            self._buf = b""

        def settimeout(self, timeout: float | None) -> None:
            return None

        def connect(self, addr: Any) -> None:
            if not usbmuxd_online["enabled"]:
                raise FileNotFoundError("usbmuxd offline")
            if str(addr) != "/var/run/usbmuxd":
                raise ConnectionRefusedError(f"Unexpected unix socket {addr}")

        def sendall(self, data: bytes) -> None:
            self._buf = _make_usbmuxd_reply(usbmuxd_devices)

        def recv(self, n: int) -> bytes:
            chunk, self._buf = self._buf[:n], self._buf[n:]
            return chunk

        def close(self) -> None:
            return None

        def __enter__(self) -> "_FakeUnixSocket":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    def _fake_socket(family: int = socket.AF_INET, type: int = socket.SOCK_STREAM, *args: Any, **kwargs: Any) -> Any:
        if family == socket.AF_UNIX:
            return _FakeUnixSocket()
        return real_socket(family, type, *args, **kwargs)

    monkeypatch.setattr(tls_certs.socket, "socket", _fake_socket)

    info = detect_network_interfaces()
    assert info["lan_ip"] == "192.0.2.25"
    assert info["usb_ip"] == "172.20.10.2"
    assert info["usb_device_connected"] is True
    assert "192.0.2.25" in info["all_local_ips"]
    assert "172.20.10.2" in info["all_local_ips"]

    kinds = {item["device"]: item["kind"] for item in info["interfaces"]}
    assert kinds["en0"] == "wifi"
    assert kinds["en7"] == "usb"

    # Privacy rule: zero MAC addresses, UDIDs, or serial numbers anywhere in returned structure
    serialized = repr(info).lower()
    for forbidden in (
        "aa:bb:cc:dd:ee:ff",
        "11:22:33:44:55:66",
        "99:88:77:66:55:44",
        "secret-udid-do-not-leak-0042",
        "00008140-secret-udid",
    ):
        assert forbidden not in serialized

    assert set(detect_all_local_ips()) >= {"192.0.2.25", "172.20.10.2"}

    # Absent usbmuxd + no USB interface degrades gracefully to usb_device_connected=False
    usbmuxd_online["enabled"] = False
    usb_iface_active["enabled"] = False
    info_no_mux = detect_network_interfaces()
    assert info_no_mux["usb_ip"] is None
    assert info_no_mux["usb_device_connected"] is False


def test_ensure_tls_certificate_multi_ip_sans_and_regeneration(tmp_path: Path) -> None:
    cert_dir = tmp_path / "certs"
    cert_path, key_path, returned_ip = ensure_tls_certificate(
        cert_dir,
        lan_ip="192.0.2.25",
        extra_ips=["192.0.2.25", "172.20.10.2"],
    )
    assert returned_ip == "192.0.2.25"
    assert cert_path.is_file()
    assert key_path.is_file()
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    assert (cert_dir / "san_ips.txt").is_file()
    assert (cert_dir / "lan_ip.txt").is_file()

    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    ku_ext = cert.extensions.get_extension_for_class(x509.KeyUsage)
    assert ku_ext.critical is True
    assert ku_ext.value.digital_signature is True
    assert ku_ext.value.key_encipherment is True
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in list(eku)

    sans = read_cert_sans(cert_path)
    for expected in ("127.0.0.1", "192.0.2.25", "172.20.10.2", "localhost"):
        assert expected in sans
    assert any(entry.endswith(".local") for entry in sans)

    # Identical IP set reuses existing certificate without regenerating
    serial_before = cert.serial_number
    ensure_tls_certificate(cert_dir, lan_ip="192.0.2.25", extra_ips=["172.20.10.2", "192.0.2.25"])
    cert_same = x509.load_pem_x509_certificate(cert_path.read_bytes())
    assert cert_same.serial_number == serial_before

    # Changing extra_ips triggers automatic certificate regeneration + san_ips.txt update
    ensure_tls_certificate(cert_dir, lan_ip="192.0.2.25", extra_ips=["192.0.2.25", "172.20.10.2", "198.51.100.44"])
    cert_regen = x509.load_pem_x509_certificate(cert_path.read_bytes())
    assert cert_regen.serial_number != serial_before
    sans_after = read_cert_sans(cert_path)
    assert "198.51.100.44" in sans_after
    assert "198.51.100.44" in (cert_dir / "san_ips.txt").read_text(encoding="utf-8")
    assert read_cert_sans(cert_dir / "nonexistent.crt") == []


def test_trusted_host_allows_usb_ip_ipv6_zone_and_mdns_rejects_evil(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip="172.20.10.2", usb_device_connected=True)
    hub.refresh_network_state(force=True)

    mdns_host = _mdns_hostname()
    assert _is_trusted_host("172.20.10.2:8443") is True
    assert _is_trusted_host("192.0.2.25:8443") is True
    assert _is_trusted_host("[::1%lo0]:8443") is True
    assert _is_trusted_host("::1%lo0") is True
    assert _is_trusted_host(f"{mdns_host}:8443") is True
    assert _is_trusted_host("evil.example:8443") is False

    with TestClient(app) as client:
        assert client.get("/api/health", headers={"Host": "172.20.10.2:8443"}).status_code == 200
        assert client.get("/api/health", headers={"Host": "[::1%lo0]:8443"}).status_code == 200
        assert client.get("/api/health", headers={"Host": f"{mdns_host}:8443"}).status_code == 200
        assert client.get("/api/health", headers={"Host": "evil.example:8443"}).status_code == 400


def test_system_and_qr_transport_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(app) as client:
        # 1. USB-C Direct active -> /api/system exposes usb_ip + transports; all QR transports return PNG
        _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip="172.20.10.2", usb_device_connected=True)
        hub.refresh_network_state(force=True)

        r_sys = client.get("/api/system")
        assert r_sys.status_code == 200
        sys_data = r_sys.json()
        assert sys_data["usb_ip"] == "172.20.10.2"
        assert sys_data["usb_device_connected"] is True
        assert "172.20.10.2" in (sys_data.get("usb_phone_url") or "")
        assert (sys_data.get("usb_phone_url") or "").endswith("/phone")
        assert "172.20.10.2" in sys_data["all_local_ips"]
        assert "192.0.2.25" in sys_data["all_local_ips"]
        assert isinstance(sys_data["interfaces"], list) and len(sys_data["interfaces"]) >= 2

        transports = sys_data["transports"]
        assert transports["wifi"]["available"] is True
        assert transports["wifi"]["host"] == "192.0.2.25"
        assert transports["usb"]["available"] is True
        assert transports["usb"]["host"] == "172.20.10.2"
        assert transports["mdns"]["available"] is True
        assert transports["mdns"]["host"].endswith(".local")

        for tr in ("wifi", "usb", "mdns", "auto"):
            r_bqr = client.get(f"/api/bench-qr?transport={tr}")
            assert r_bqr.status_code == 200, f"bench-qr failed for transport={tr}: {r_bqr.text}"
            assert r_bqr.headers["content-type"].startswith("image/png")
            assert r_bqr.content[:8] == b"\x89PNG\r\n\x1a\n"

            r_sqr = client.get(f"/api/qr?session_id=demo_sess&transport={tr}")
            assert r_sqr.status_code == 200, f"qr failed for transport={tr}: {r_sqr.text}"
            assert r_sqr.headers["content-type"].startswith("image/png")
            assert r_sqr.content[:8] == b"\x89PNG\r\n\x1a\n"

        assert client.get("/api/bench-qr?transport=invalid_mode").status_code == 400
        assert client.get("/api/qr?session_id=demo_sess&transport=invalid_mode").status_code == 400

        # 2. USB-C plugged in without Hotspot IP -> usb_ip=None, transport=usb returns 400
        _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip=None, usb_device_connected=True)
        hub.refresh_network_state(force=True)

        r_sys_nousb = client.get("/api/system").json()
        assert r_sys_nousb["usb_ip"] is None
        assert r_sys_nousb["usb_phone_url"] is None
        assert r_sys_nousb["usb_device_connected"] is True
        assert r_sys_nousb["transports"]["usb"]["available"] is False
        assert r_sys_nousb["transports"]["usb"]["device_connected"] is True

        assert client.get("/api/bench-qr?transport=usb").status_code == 400
        assert client.get("/api/qr?session_id=demo_sess&transport=usb").status_code == 400


def test_network_diagnostics_probes_listeners_sans_firewall_and_recommendations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server_mod.sys, "platform", "darwin")
    _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip=None, usb_device_connected=True)

    cert_dir = tmp_path / "certs"
    ensure_tls_certificate(cert_dir, lan_ip="192.0.2.25", extra_ips=["192.0.2.25"])
    monkeypatch.setattr(server_mod, "CERTS_DIR", cert_dir, raising=False)

    orig_run = subprocess.run
    orig_path_exists = Path.exists

    def _fake_path_exists(self: Path) -> bool:
        if str(self) == "/usr/libexec/ApplicationFirewall/socketfilterfw":
            return True
        return orig_path_exists(self)

    def _fake_diag_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "socketfilterfw" in cmd[0]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="Firewall is enabled. (State = 1)\nStealth mode is enabled\n",
                stderr="",
            )
        return orig_run(cmd, **kwargs)

    monkeypatch.setattr(server_mod.Path, "exists", _fake_path_exists)
    monkeypatch.setattr(server_mod.subprocess, "run", _fake_diag_run)

    # Bind a real ephemeral loopback listener so listener reachability probe succeeds on 127.0.0.1
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    bound_port = listener.getsockname()[1]

    orig_port = hub.port
    orig_proto = hub.protocol
    hub.port = bound_port
    hub.protocol = "https"
    try:
        with TestClient(app) as client:
            r_diag = client.get("/api/network/diagnostics")
            assert r_diag.status_code == 200, r_diag.text
            diag = r_diag.json()

            assert diag["lan_ip"] == "192.0.2.25"
            assert diag["usb_ip"] is None
            assert diag["usb_device_connected"] is True
            assert isinstance(diag["usbmuxd_available"], bool)
            assert diag["all_local_ips"] == ["192.0.2.25"]
            assert isinstance(diag["interfaces"], list)
            assert diag["firewall_enabled"] is True
            assert diag["stealth_mode"] is True
            assert "127.0.0.1" in diag["cert_sans"]
            assert "192.0.2.25" in diag["cert_sans"]

            probes = diag.get("listener_probes") or diag.get("listeners") or diag.get("probes")
            assert isinstance(probes, dict) and probes.get("127.0.0.1") is True

            recs = diag["recommendations"]
            assert isinstance(recs, list) and len(recs) >= 3
            rec_ids = {r.get("id") for r in recs}
            assert "macos_local_network" not in rec_ids, "TN3179: macos_local_network should not be recommended"
            assert "no_wifi_phone_yet" in rec_ids
            rec_blob = " ".join(
                f"{r.get('id', '')} {r.get('title', '')} {r.get('detail', '')}".lower() for r in recs
            )
            assert "no phone has reached this mac over wi-fi" in rec_blob
            assert "firewall" in rec_blob or "stealth" in rec_blob
            assert "usb" in rec_blob
    finally:
        hub.port = orig_port
        hub.protocol = orig_proto
        listener.close()
        hub.refresh_network_state(force=True)


def test_wifi_hotspot_classification_remote_client_tracking_firewall_and_qr_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Wi-Fi Personal Hotspot (172.20.10.x on en0 / Wi-Fi) MUST classify as wifi, NOT usb!
    assert tls_certs._classify_interface_kind("Wi-Fi", "en0", "172.20.10.3") == "wifi"
    assert tls_certs._classify_interface_kind("", "en0", "172.20.10.3") == "wifi"
    assert tls_certs._classify_interface_kind("iPhone USB", "en7", "172.20.10.2") == "usb"

    # 2. Remote client tracking ignores loopback and Mac's own IPs, and records real remote Wi-Fi / USB clients
    orig_client = hub.last_remote_client
    orig_by_tr = dict(hub.last_remote_by_transport)
    _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip="169.254.209.42", usb_device_connected=True)
    hub.refresh_network_state(force=True)
    hub.last_remote_client = None
    hub.last_remote_by_transport = {}
    try:
        assert hub.record_remote_client("127.0.0.1", "/phone", persist_log=False) is None
        assert hub.record_remote_client("192.0.2.25", "/phone", persist_log=False) is None
        assert hub.record_remote_client("169.254.209.42", "/phone", persist_log=False) is None

        usb_rec = hub.record_remote_client("169.254.209.10", "/phone", persist_log=False)
        assert usb_rec is not None and usb_rec["transport"] == "usb"
        assert "wifi" not in hub.last_remote_by_transport

        wifi_rec = hub.record_remote_client("192.0.2.99", "/phone", persist_log=False)
        assert wifi_rec is not None and wifi_rec["transport"] == "wifi"
        assert hub.last_remote_by_transport["wifi"]["ip"] == "192.0.2.99"

        # 3. socketfilterfw --listapps parser matches enclosing macOS Python.app bundle
        sample_listapps = (
            "Total number of apps = 2\n"
            "1 : /opt/homebrew/Cellar/python@3.12/3.12.16/Frameworks/Python.framework/Versions/3.12/Resources/Python.app\n"
            "             (Allow incoming connections)\n"
            "2 : /usr/bin/blocked_bin\n"
            "             (Block incoming connections)\n"
        )
        assert (
            server_mod._parse_socketfilterfw_app_allowed(
                sample_listapps,
                ["/opt/homebrew/Cellar/python@3.12/3.12.16/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python"],
            )
            is True
        )
        assert server_mod._parse_socketfilterfw_app_allowed(sample_listapps, ["/usr/bin/blocked_bin"]) is False
        assert server_mod._parse_socketfilterfw_app_allowed(sample_listapps, ["/usr/bin/other_python"]) is None

        # 3b. Custom non-Apple /etc/pf.conf anchor detection (without exposing anchor names; handles unreadable file)
        monkeypatch.setattr(server_mod.sys, "platform", "darwin")
        default_pf = tmp_path / "pf_default.conf"
        default_pf.write_text('anchor "com.apple/*"\nload anchor "com.apple" from "/etc/pf.anchors/com.apple"\n', encoding="utf-8")
        assert server_mod._probe_macos_pf_custom_anchors(default_pf) is False
        custom_pf = tmp_path / "pf_custom.conf"
        custom_pf.write_text('anchor "com.apple/*"\nanchor "com.example.custom"\n', encoding="utf-8")
        assert server_mod._probe_macos_pf_custom_anchors(custom_pf) is True
        assert server_mod._probe_macos_pf_custom_anchors(tmp_path / "missing_pf.conf") is False

        # Verify /api/network/diagnostics emits generic example allow rule + "may block" wording when pf_custom_anchors=True
        monkeypatch.setattr(server_mod, "_probe_macos_pf_custom_anchors", lambda *a, **kw: True)
        with TestClient(app) as client:
            r_pf = client.get("/api/network/diagnostics")
            assert r_pf.status_code == 200
            pf_diag = r_pf.json()
            assert pf_diag["pf_custom_anchors"] is True
            pf_recs = [r for r in pf_diag["recommendations"] if r["id"] == "macos_pf_firewall"]
            assert len(pf_recs) == 1
            assert "may block port" in pf_recs[0]["detail"]
            assert "does not affect it" in pf_recs[0]["detail"]
            assert "pass in quick on en0 inet proto tcp" in pf_recs[0]["detail"]
            assert "com.example.custom" not in pf_recs[0]["detail"]

        # 4. /api/bench-qr and /api/qr both prefer LAN IP on transport=auto
        captured_urls: List[str] = []
        orig_render = server_mod._render_qr_png

        def _capture_qr(url: str) -> bytes:
            captured_urls.append(url)
            return orig_render(url)

        monkeypatch.setattr(server_mod, "_render_qr_png", _capture_qr)
        sdir = SCANS_DIR / "qr_auto_parity_test"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "session.json").write_text('{"id":"qr_auto_parity_test","name":"QR Test"}', encoding="utf-8")
        try:
            with TestClient(app) as client:
                assert client.get("/api/bench-qr").status_code == 200
                assert client.get("/api/qr?session_id=qr_auto_parity_test").status_code == 200
            assert len(captured_urls) == 2
            assert captured_urls[0].startswith("https://192.0.2.25:")
            assert captured_urls[1].startswith("https://192.0.2.25:")
        finally:
            shutil.rmtree(sdir, ignore_errors=True)
    finally:
        hub.last_remote_client = orig_client
        hub.last_remote_by_transport = orig_by_tr
        hub.refresh_network_state(force=True)


def test_apple_silicon_anri0_en8_link_local_usb_and_inactive_wifi_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(tls_certs.sys, "platform", "darwin")
    monkeypatch.setattr(tls_certs, "detect_lan_ip", lambda: "192.0.2.25")

    ns_anri = """\
Hardware Port: Wi-Fi
Device: en0
Ethernet Address: aa:bb:cc:dd:ee:01

Hardware Port: iPhone USB
Device: en8
Ethernet Address: aa:bb:cc:dd:ee:08
"""
    ifconfig_anri = """\
anri0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tstatus: active
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether aa:bb:cc:dd:ee:01
\tinet 192.0.2.25 netmask 0xffffff00 broadcast 192.0.2.255
\tstatus: active
en8: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether aa:bb:cc:dd:ee:08
\tinet 169.254.208.159 netmask 0xffff0000 broadcast 169.254.255.255
\tstatus: active
"""
    ns_inactive_wifi = """\
Hardware Port: Wi-Fi
Device: en0
Ethernet Address: aa:bb:cc:dd:ee:01
"""
    ifconfig_inactive_wifi = """\
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether aa:bb:cc:dd:ee:01
\tinet 169.254.11.22 netmask 0xffff0000 broadcast 169.254.255.255
\tstatus: inactive
"""

    state = {"mode": "anri"}

    def _fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        exe = os.path.basename(cmd[0])
        if exe == "networksetup":
            out = ns_anri if state["mode"] == "anri" else ns_inactive_wifi
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        if exe == "ifconfig":
            out = ifconfig_anri if state["mode"] == "anri" else ifconfig_inactive_wifi
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(tls_certs.subprocess, "run", _fake_run)
    monkeypatch.setattr(tls_certs, "probe_usbmuxd_status", lambda *a, **kw: (True, False))

    # 1. Active Apple Silicon anri0 + en8 (169.254.208.159) is detected as usb_ip
    info_anri = detect_network_interfaces()
    assert info_anri["lan_ip"] == "192.0.2.25"
    assert info_anri["usb_ip"] == "169.254.208.159"
    assert info_anri["usb_device_connected"] is True
    assert "169.254.208.159" in info_anri["all_local_ips"]

    # 2. Negative check: inactive Wi-Fi en0 with self-assigned 169.254.11.22 is NOT misclassified as usb_ip
    state["mode"] = "inactive_wifi"
    monkeypatch.setattr(tls_certs, "detect_lan_ip", lambda: "127.0.0.1")
    info_neg = detect_network_interfaces()
    assert info_neg["usb_ip"] is None
    assert info_neg["usb_device_connected"] is False

    # 3. TLS certificate SANs & _is_trusted_host accept 169.254.208.159
    cert_path, _key_path, _ = ensure_tls_certificate(
        tmp_path / "certs_anri",
        lan_ip="192.0.2.25",
        extra_ips=["192.0.2.25", "169.254.208.159"],
    )
    assert "169.254.208.159" in read_cert_sans(cert_path)

    _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip="169.254.208.159", usb_device_connected=True)
    hub.refresh_network_state(force=True)
    assert _is_trusted_host("169.254.208.159:8443") is True
    with TestClient(app) as client:
        assert client.get("/api/health", headers={"Host": "169.254.208.159:8443"}).status_code == 200


def test_build_reloading_ssl_context_hot_swaps_san_on_usb_ip_change(tmp_path: Path) -> None:
    cert_dir = tmp_path / "hot_certs"
    ip_state = {"extra": ["192.0.2.25"]}

    server_ctx = build_reloading_ssl_context(
        cert_dir,
        lambda: ("192.0.2.25", list(ip_state["extra"])),
        check_interval_s=0.0,
    )
    assert server_ctx.sni_callback is not None
    assert "169.254.208.159" not in read_cert_sans(cert_dir / "orbitscan.crt")

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = listener.getsockname()[1]

    def _serve_two() -> None:
        for _ in range(2):
            conn, _addr = listener.accept()
            with conn:
                with server_ctx.wrap_socket(conn, server_side=True) as tls_conn:
                    tls_conn.sendall(b"ok")

    srv_thread = threading.Thread(target=_serve_two, daemon=True)
    srv_thread.start()

    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE

    def _fetch_peer_sans() -> List[str]:
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as raw:
            with client_ctx.wrap_socket(raw, server_hostname="localhost") as tls_sock:
                der = tls_sock.getpeercert(binary_form=True)
                assert der is not None
                tls_sock.recv(2)
        cert = x509.load_der_x509_certificate(der)
        san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return [str(v) for v in san_ext.get_values_for_type(x509.IPAddress)] + list(
            san_ext.get_values_for_type(x509.DNSName)
        )

    try:
        sans_first = _fetch_peer_sans()
        assert "192.0.2.25" in sans_first
        assert "169.254.208.159" not in sans_first

        # Add USB-C IP dynamically; next TLS ClientHello must hot-swap to updated cert SANs
        ip_state["extra"] = ["192.0.2.25", "169.254.208.159"]
        sans_second = _fetch_peer_sans()
        assert "169.254.208.159" in sans_second
        assert "169.254.208.159" in read_cert_sans(cert_dir / "orbitscan.crt")
    finally:
        srv_thread.join(timeout=3.0)
        listener.close()


def test_reconstruct_cancel_idle_and_active_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    class _FakeRunningProc:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = -15

        async def wait(self) -> int:
            return -15

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"name": "Cancel Test Part"}).json()
        sid = sess["id"]
        try:
            # 1. Cancelling when no job is running returns idle cleanly
            r_idle = client.post(f"/api/sessions/{sid}/reconstruct/cancel")
            assert r_idle.status_code == 200, r_idle.text
            idle_data = r_idle.json()
            assert idle_data["status"] == "idle"
            assert idle_data["cancelled"] is False

            # 2. Cancelling an active job terminates its subprocess and marks cancelled
            fake_proc = _FakeRunningProc()
            hub.active_jobs[sid] = {
                "status": "running",
                "stage": "reconstructing",
                "progress": 0.4,
                "started_at": 100.0,
                "log": ["Running"],
            }
            hub.active_procs[sid] = fake_proc  # type: ignore[assignment]

            r_cancel = client.post(f"/api/sessions/{sid}/reconstruct/cancel")
            assert r_cancel.status_code == 200, r_cancel.text
            cancel_data = r_cancel.json()
            assert cancel_data["status"] == "cancelled"
            assert cancel_data["stage"] == "cancelled"
            assert cancel_data["cancelled"] is True
            assert fake_proc.terminated is True
        finally:
            hub.active_jobs.pop(sid, None)
            hub.active_procs.pop(sid, None)
            hub.active_tasks.pop(sid, None)
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)


def test_trusted_host_rejects_malformed_and_spoofed_bracketed_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip="169.254.236.5", usb_device_connected=True)
    hub.refresh_network_state(force=True)

    spoofed_hosts = [
        "[::1].evil.com",
        "[::1]:8443@evil.com",
        "127.0.0.1:8443@evil.com",
        "127.0.0.1:notaport",
        "127.0.0.1:8443\r\n",
    ]
    for hdr in spoofed_hosts:
        assert _is_trusted_host(hdr) is False, f"Host allowlist bypassed by {hdr!r}"

    with TestClient(app) as client:
        for hdr in ("[::1].evil.com", "[::1]:8443@evil.com", "127.0.0.1:8443@evil.com", "127.0.0.1:notaport"):
            resp = client.get("/api/health", headers={"Host": hdr})
            assert resp.status_code == 400, f"Expected 400 for Host={hdr!r}, got {resp.status_code}"


def test_wifi_cause_priority_ordering_and_diagnostics_primary_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify strict Wi-Fi stall cause priority: custom pf > macOS Firewall > guest/isolated Wi-Fi,
    tentative 'may' wording, and never advising disabling a firewall.
    """
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    _patch_network_detection(monkeypatch, lan_ip="192.0.2.25", usb_ip=None, usb_device_connected=False)
    hub.refresh_network_state(force=True)
    monkeypatch.setattr(server_mod, "_probe_tcp_listener", lambda host, port, timeout=0.35: True)

    # 1. Custom pf beats both macOS Firewall blocking and guest Wi-Fi
    c_pf = server_mod.select_likely_wifi_cause(
        pf_custom_anchors=True,
        firewall_enabled=True,
        stealth_mode=True,
        python_fw_allowed=False,
        port=8443,
    )
    assert c_pf["id"] == "macos_pf_firewall"
    assert "may" in c_pf["title"].lower() and "may" in c_pf["summary"].lower()
    assert "disable" not in c_pf["next_step"].lower()
    assert "turn off" not in c_pf["next_step"].lower()

    # 2. macOS Firewall blocking Python (or Stealth Mode on) beats guest Wi-Fi when pf is absent
    c_fw = server_mod.select_likely_wifi_cause(
        pf_custom_anchors=False,
        firewall_enabled=True,
        stealth_mode=False,
        python_fw_allowed=False,
        port=8443,
    )
    assert c_fw["id"] == "macos_firewall"
    assert "may" in c_fw["title"].lower() and "may" in c_fw["summary"].lower()
    assert "turn off the firewall" not in c_fw["next_step"].lower()
    assert "disable" not in c_fw["next_step"].lower()

    c_stealth = server_mod.select_likely_wifi_cause(
        pf_custom_anchors=False,
        firewall_enabled=True,
        stealth_mode=True,
        python_fw_allowed=True,
        port=8443,
    )
    assert c_stealth["id"] == "macos_firewall"

    # 3. Guest / isolated Wi-Fi when neither pf nor macOS Firewall needs attention
    c_wifi = server_mod.select_likely_wifi_cause(
        pf_custom_anchors=False,
        firewall_enabled=True,
        stealth_mode=False,
        python_fw_allowed=True,
        port=8443,
    )
    assert c_wifi["id"] == "wifi_client_isolation"
    assert "may" in c_wifi["title"].lower() and "may" in c_wifi["summary"].lower()

    # 4. /api/network/diagnostics places the primary cause FIRST in recommendations
    with TestClient(app) as client:
        monkeypatch.setattr(server_mod, "_probe_macos_firewall", lambda: (True, False, False))
        monkeypatch.setattr(server_mod, "_probe_macos_pf_custom_anchors", lambda *a, **kw: True)
        hub._fw_probe_cache = None
        d_pf = client.get("/api/network/diagnostics").json()
        assert d_pf["primary_recommendation_id"] == "macos_pf_firewall"
        assert d_pf["recommendations"][0]["id"] == "macos_pf_firewall"
        assert isinstance(d_pf["server_epoch"], float)

        monkeypatch.setattr(server_mod, "_probe_macos_pf_custom_anchors", lambda *a, **kw: False)
        hub._fw_probe_cache = None
        d_fw = client.get("/api/network/diagnostics").json()
        assert d_fw["primary_recommendation_id"] == "macos_firewall"
        assert d_fw["recommendations"][0]["id"] == "macos_firewall"

        monkeypatch.setattr(server_mod, "_probe_macos_firewall", lambda: (True, False, True))
        hub._fw_probe_cache = None
        d_iso = client.get("/api/network/diagnostics").json()
        assert d_iso["primary_recommendation_id"] == "wifi_client_isolation"
        assert d_iso["recommendations"][0]["id"] == "wifi_client_isolation"

        # /api/system exposes server_epoch, last_remote_by_transport, and likely_wifi_cause
        sys_data = client.get("/api/system").json()
        assert isinstance(sys_data["server_epoch"], float)
        assert isinstance(sys_data["last_remote_by_transport"], dict)
        assert sys_data["likely_wifi_cause"]["id"] == "wifi_client_isolation"


def test_frontend_phone_connect_logic_cause_order_stale_arrival_and_usb_switching() -> None:
    """Execute the production frontend/assets/phone_connect_logic.js module in Node to verify:
    - cause priority order & tentative 'may' wording
    - stale Wi-Fi arrival (seen_epoch < qrShownEpoch) still triggers stall help
    - fresh Wi-Fi arrival (seen_epoch >= qrShownEpoch) while offline says finish on phone
    - newly plugged USB-C overrides userPickedTransport unless a phone session is active
    - unplugging USB-C returns cleanly to Wi-Fi
    - diagnostics split into one primary recommendation + collapsed 'others'
    """
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    logic_path = (Path(__file__).resolve().parent.parent / "frontend" / "assets" / "phone_connect_logic.js").resolve()
    assert logic_path.is_file()

    js_test = r"""
const assert = require("assert");
const logic = require(process.argv[1]);

// 1. Cause priority ordering: pf > macOS Firewall > guest/isolated Wi-Fi
const c1 = logic.selectLikelyWifiCause({ pf_custom_anchors: true, firewall_enabled: true, stealth_mode: true, python_fw_allowed: false, port: 8443 });
assert.strictEqual(c1.id, "macos_pf_firewall");
assert.ok(/\bmay\b/i.test(c1.summary));

const c2 = logic.selectLikelyWifiCause({ pf_custom_anchors: false, firewall_enabled: true, stealth_mode: false, python_fw_allowed: false, port: 8443 });
assert.strictEqual(c2.id, "macos_firewall");
assert.ok(/\bmay\b/i.test(c2.summary));
assert.ok(!/turn off.*firewall|disable.*firewall/i.test(c2.next_step));

const c3 = logic.selectLikelyWifiCause({ pf_custom_anchors: false, firewall_enabled: true, stealth_mode: false, python_fw_allowed: true, port: 8443 });
assert.strictEqual(c3.id, "wifi_client_isolation");
assert.ok(/\bmay\b/i.test(c3.summary));

// 2. Stale-arrival case: phone connected 5 minutes ago (seen_epoch=1000), new QR shown at 1300
const stale = logic.evaluateWifiStallState({
  activeTransport: "wifi",
  phoneOnline: false,
  qrShownEpoch: 1300,
  wifiSeenEpoch: 1000,
  elapsedMs: 21000,
  probeInfo: { pf_custom_anchors: true, port: 8443 },
});
assert.strictEqual(stale.kind, "stalled_wifi");
assert.strictEqual(stale.arrivedSinceQr, false);
assert.strictEqual(stale.cause.id, "macos_pf_firewall");

// 3. Fresh arrival while offline -> "Your phone reached the Mac; finish on the phone" (no Wi-Fi troubleshooting)
const freshOffline = logic.evaluateWifiStallState({
  activeTransport: "wifi",
  phoneOnline: false,
  qrShownEpoch: 1300,
  wifiSeenEpoch: 1305,
  elapsedMs: 21000,
  probeInfo: { pf_custom_anchors: true, port: 8443 },
});
assert.strictEqual(freshOffline.kind, "finish_on_phone");
assert.strictEqual(freshOffline.arrivedSinceQr, true);
assert.strictEqual(freshOffline.headline, "Your phone reached the Mac; finish on the phone");

// 4. Phone online -> hidden
const online = logic.evaluateWifiStallState({
  activeTransport: "wifi",
  phoneOnline: true,
  qrShownEpoch: 1300,
  wifiSeenEpoch: 1305,
  elapsedMs: 25000,
});
assert.strictEqual(online.kind, "hidden");

// 5. Newly plugged-in USB-C overrides userPickedTransport=true when no phone is connected
const pluggedOverride = logic.decideTransportTransition({
  activeTransport: "wifi",
  userPickedTransport: true,
  prevUsbIp: null,
  usbIp: "169.254.12.34",
  phoneOnline: false,
  captureActive: false,
});
assert.deepStrictEqual(pluggedOverride, {
  nextTransport: "usb",
  changed: true,
  autoSwitchedToUsb: true,
  autoReturnedToWifi: false,
});

// 6. User clicks "Back to Wi-Fi" while cable remains plugged in -> stays on Wi-Fi
const backToWifiStays = logic.decideTransportTransition({
  activeTransport: "wifi",
  userPickedTransport: true,
  prevUsbIp: "169.254.12.34",
  usbIp: "169.254.12.34",
  phoneOnline: false,
  captureActive: false,
});
assert.strictEqual(backToWifiStays.changed, false);
assert.strictEqual(backToWifiStays.nextTransport, "wifi");

// 7. NEVER switch during an active phone session (phoneOnline OR captureActive)
const pluggedDuringSession = logic.decideTransportTransition({
  activeTransport: "wifi",
  userPickedTransport: false,
  prevUsbIp: null,
  usbIp: "169.254.12.34",
  phoneOnline: true,
  captureActive: false,
});
assert.strictEqual(pluggedDuringSession.changed, false);
assert.strictEqual(pluggedDuringSession.nextTransport, "wifi");

const unpluggedDuringCapture = logic.decideTransportTransition({
  activeTransport: "usb",
  userPickedTransport: false,
  prevUsbIp: "169.254.12.34",
  usbIp: null,
  phoneOnline: false,
  captureActive: true,
});
assert.strictEqual(unpluggedDuringCapture.changed, false);
assert.strictEqual(unpluggedDuringCapture.nextTransport, "usb");

// 8. Unplugging USB-C when idle returns cleanly to Wi-Fi (even if userPickedTransport was true)
const unpluggedIdle = logic.decideTransportTransition({
  activeTransport: "usb",
  userPickedTransport: true,
  prevUsbIp: "169.254.12.34",
  usbIp: null,
  phoneOnline: false,
  captureActive: false,
});
assert.deepStrictEqual(unpluggedIdle, {
  nextTransport: "wifi",
  changed: true,
  autoSwitchedToUsb: false,
  autoReturnedToWifi: true,
});

// 9. Diagnostics split puts primary cause first and remaining items in others
const split = logic.splitDiagnosticsRecommendations({
  primary_recommendation_id: "macos_pf_firewall",
  recommendations: [
    { id: "macos_firewall", title: "FW" },
    { id: "macos_pf_firewall", title: "PF" },
    { id: "wifi_client_isolation", title: "WiFi" },
  ],
});
assert.strictEqual(split.primary.id, "macos_pf_firewall");
assert.deepStrictEqual(split.others.map(x => x.id), ["macos_firewall", "wifi_client_isolation"]);
console.log("ALL_PHONE_CONNECT_JS_TESTS_PASSED");
"""
    proc = subprocess.run([node_bin, "-e", js_test, str(logic_path)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node logic tests failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "ALL_PHONE_CONNECT_JS_TESTS_PASSED" in proc.stdout


def test_frontend_cert_guide_assets_and_qr_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify safe /assets/ serving, traversal rejection, and Safari cert picture guides beside all 3 QRs."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
    html = (frontend_dir / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((frontend_dir / "assets" / "js").glob("*.js")))
    combined = f"{html}\n{js}"

    # All 3 phone QR panels (sidebar, Connections, Onboarding) include the Safari certificate picture guide
    assert html.count('aria-label="First-time Safari certificate guide"') == 3
    assert html.count("Safari will say this connection is not private. That's expected: your Mac made its own certificate.") == 3
    assert html.count('src="/assets/safari-cert-step1.svg"') == 3
    assert html.count('src="/assets/safari-cert-step2.svg"') == 3
    assert html.count('src="/assets/safari-cert-step3.svg"') == 3
    assert "Brave" in combined and "Show Details" in combined and "visit this website" in combined
    assert "Other things to check" in combined
    assert "Back to Wi-Fi" in combined

    with TestClient(app) as client:
        for fname, expected_ct in (
            ("phone_connect_logic.js", "application/javascript"),
            ("safari-cert-step1.svg", "image/svg+xml"),
            ("safari-cert-step2.svg", "image/svg+xml"),
            ("safari-cert-step3.svg", "image/svg+xml"),
        ):
            r = client.get(f"/assets/{fname}")
            assert r.status_code == 200, f"Asset {fname} failed: {r.status_code}"
            assert expected_ct in r.headers["content-type"]
            assert "192.168." not in r.text

        # Traversal & disallowed extensions rejected with 404
        assert client.get("/assets/..%2Findex.html").status_code == 404
        assert client.get("/assets/nonexistent.svg").status_code == 404
        assert client.get("/assets/secret.py").status_code == 404


