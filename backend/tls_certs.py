# SPDX-License-Identifier: AGPL-3.0-or-later
"""Self-signed local HTTPS certificate & multi-interface network helper for iOS Safari capture."""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import os
from pathlib import Path
import plistlib
import re
import shutil
import socket
import ssl
import struct
import subprocess  # noqa: F401 - exposed for unit-test monkeypatching
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import uuid

from backend import process_launcher

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_USBMUXD_SOCKET_PATH = "/var/run/usbmuxd"
_IPV4_RE = re.compile(r"^\s+inet\s+(\d+\.\d+\.\d+\.\d+)\b")
_STATUS_RE = re.compile(r"^\s+status:\s*(\S+)", re.IGNORECASE)
_IFACE_HEADER_RE = re.compile(r"^([A-Za-z0-9_.:-]+):\s+flags=")
_IP_ADDR_LINE_RE = re.compile(r"^\d+:\s+([A-Za-z0-9_.:@-]+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+")
_EXCLUDED_LINK_LOCAL_PREFIXES = ("bridge", "awdl", "llw", "utun", "lo", "ap", "anpi", "nan")


def detect_lan_ip() -> str:
    """Return the primary LAN IPv4 address reachable by iPhones on the same Wi-Fi."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        hostname_ip = socket.gethostbyname(socket.gethostname())
        if hostname_ip and not hostname_ip.startswith("127."):
            return hostname_ip
    except OSError:
        pass
    return "127.0.0.1"


def _is_routable_local_ipv4(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.IPv4Address(ip_str.strip())
    except ValueError:
        return False
    if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
        return False
    return True


def _is_link_local_ipv4(ip_str: str) -> bool:
    try:
        return ipaddress.IPv4Address(ip_str.strip()).is_link_local
    except ValueError:
        return False


def _is_usb_link_local_candidate(
    device: str,
    port_name: str,
    status: str,
    *,
    anri_active: bool,
    usbmuxd_connected: bool,
    require_active_status: bool = True,
) -> bool:
    dev_low = (device or "").strip().lower()
    port_low = (port_name or "").strip().lower()
    st_low = (status or "").strip().lower()

    if require_active_status:
        if st_low != "active":
            return False
    elif st_low == "inactive":
        return False

    if dev_low == "en0" or port_low in ("wi-fi", "wifi", "airport"):
        return False
    if dev_low.startswith(_EXCLUDED_LINK_LOCAL_PREFIXES):
        return False

    has_usb_port_hint = any(tok in port_low for tok in ("iphone usb", "ipad usb", "usb"))
    return bool(has_usb_port_hint or anri_active or usbmuxd_connected)


def _classify_interface_kind(port_name: str, device: str, ip_str: str) -> str:
    pname = (port_name or "").strip().lower()
    dev = (device or "").strip().lower()
    if "iphone usb" in pname or "ipad usb" in pname or "usb" in pname or dev.startswith(("usb", "rndis")):
        return "usb"
    # Wi-Fi (including iPhone Personal Hotspot over Wi-Fi on en0 with 172.20.10.x) MUST NOT be misclassified as USB!
    if "wi-fi" in pname or "wifi" in pname or "airport" in pname or dev.startswith(("wl", "wlan")) or dev == "en0":
        return "wifi"
    if ip_str.startswith("172.20.10."):
        return "usb"
    if "ethernet" in pname or "thunderbolt" in pname or "bridge" in pname or dev.startswith(("eth", "en")):
        return "ethernet"
    return "other"


def probe_usbmuxd_status(socket_path: str = _USBMUXD_SOCKET_PATH, timeout_s: float = 0.4) -> Tuple[bool, bool]:
    """Probe macOS/Linux usbmuxd over Unix socket (`ListDevices`).

    Returns `(usbmuxd_available, usb_device_connected)` without ever exposing
    device UDIDs or serial numbers.
    """
    if not hasattr(socket, "AF_UNIX"):
        return False, False
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError:
        return False, False

    try:
        sock.settimeout(max(0.1, min(2.0, float(timeout_s))))
        sock.connect(socket_path)
        payload = plistlib.dumps(
            {
                "MessageType": "ListDevices",
                "ClientVersionString": "orbitscan-studio",
                "ProgName": "orbitscan-studio",
            }
        )
        header = struct.pack("<IIII", 16 + len(payload), 1, 8, 1)
        sock.sendall(header + payload)

        resp_hdr = bytearray()
        while len(resp_hdr) < 16:
            chunk = sock.recv(16 - len(resp_hdr))
            if not chunk:
                return True, False
            resp_hdr.extend(chunk)
        total_len, _ver, _msg_type, _tag = struct.unpack("<IIII", bytes(resp_hdr))
        body_len = total_len - 16
        if body_len <= 0 or body_len > 262144:
            return True, False

        body = bytearray()
        while len(body) < body_len:
            chunk = sock.recv(body_len - len(body))
            if not chunk:
                break
            body.extend(chunk)
        if len(body) < body_len:
            return True, False

        parsed = plistlib.loads(bytes(body))
        devices = parsed.get("DeviceList") if isinstance(parsed, dict) else None
        if not isinstance(devices, list):
            return True, False
        usb_connected = any(
            isinstance(d, dict)
            and str((d.get("Properties") or {}).get("ConnectionType", "USB")).upper() == "USB"
            for d in devices
        )
        return True, usb_connected
    except OSError:
        return False, False
    except Exception:
        return False, False
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _parse_darwin_hardware_ports(output: str) -> Dict[str, str]:
    """Parse `networksetup -listallhardwareports` into `{device: port_name}` (discarding MACs)."""
    mapping: Dict[str, str] = {}
    current_port: Optional[str] = None
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if line.startswith("Hardware Port:"):
            current_port = line.split(":", 1)[1].strip()
        elif line.startswith("Device:") and current_port:
            dev = line.split(":", 1)[1].strip()
            if dev:
                mapping[dev] = current_port
        elif not line:
            current_port = None
    return mapping


def _parse_darwin_ifconfig(
    output: str,
    port_map: Dict[str, str],
    *,
    usbmuxd_connected: bool = False,
) -> List[Dict[str, str]]:
    """Parse `ifconfig` output into sanitized `{name, device, ip, kind}` dicts."""
    blocks: List[Dict[str, Any]] = []
    cur_block: Optional[Dict[str, Any]] = None
    for raw_line in (output or "").splitlines():
        hdr = _IFACE_HEADER_RE.match(raw_line)
        if hdr:
            cur_block = {"device": hdr.group(1).strip(), "status": "", "ips": []}
            blocks.append(cur_block)
            continue
        if cur_block is None:
            continue
        st_m = _STATUS_RE.match(raw_line)
        if st_m:
            cur_block["status"] = st_m.group(1).strip().lower()
            continue
        ip_m = _IPV4_RE.match(raw_line)
        if ip_m:
            cur_block["ips"].append(ip_m.group(1).strip())

    anri_active = any(
        b["device"].lower().startswith("anri") and b["status"] == "active"
        for b in blocks
    )

    interfaces: List[Dict[str, str]] = []
    seen: set[Tuple[str, str]] = set()
    for b in blocks:
        dev = b["device"]
        status = b["status"]
        port_name = port_map.get(dev) or ""
        for ip_str in b["ips"]:
            if (dev, ip_str) in seen:
                continue
            if _is_routable_local_ipv4(ip_str):
                if status == "inactive":
                    continue
                seen.add((dev, ip_str))
                kind = _classify_interface_kind(port_name, dev, ip_str)
                interfaces.append({
                    "name": port_name or ("iPhone USB" if kind == "usb" else dev),
                    "device": dev,
                    "ip": ip_str,
                    "kind": kind,
                })
            elif _is_link_local_ipv4(ip_str) and _is_usb_link_local_candidate(
                dev,
                port_name,
                status,
                anri_active=anri_active,
                usbmuxd_connected=usbmuxd_connected,
                require_active_status=True,
            ):
                seen.add((dev, ip_str))
                interfaces.append({
                    "name": port_name or "iPhone USB-C (Direct Link)",
                    "device": dev,
                    "ip": ip_str,
                    "kind": "usb",
                })
    return interfaces


def _parse_linux_ip_addr(output: str, *, usbmuxd_connected: bool = False) -> List[Dict[str, str]]:
    interfaces: List[Dict[str, str]] = []
    seen: set[Tuple[str, str]] = set()
    for raw_line in (output or "").splitlines():
        m = _IP_ADDR_LINE_RE.match(raw_line.strip())
        if not m:
            continue
        dev = m.group(1).split("@", 1)[0].strip()
        ip_str = m.group(2).strip()
        if (dev, ip_str) in seen:
            continue
        if _is_routable_local_ipv4(ip_str):
            seen.add((dev, ip_str))
            kind = _classify_interface_kind(dev, dev, ip_str)
            interfaces.append({
                "name": "iPhone USB" if kind == "usb" else dev,
                "device": dev,
                "ip": ip_str,
                "kind": kind,
            })
        elif _is_link_local_ipv4(ip_str) and _is_usb_link_local_candidate(
            dev,
            dev,
            "",
            anri_active=False,
            usbmuxd_connected=usbmuxd_connected,
            require_active_status=False,
        ):
            kind = _classify_interface_kind(dev, dev, ip_str)
            if kind == "usb" or usbmuxd_connected:
                seen.add((dev, ip_str))
                interfaces.append({
                    "name": "iPhone USB-C (Direct Link)",
                    "device": dev,
                    "ip": ip_str,
                    "kind": "usb",
                })
    return interfaces


def detect_network_interfaces() -> Dict[str, Any]:
    """Enumerate active local IPv4 interfaces, USB-C iPhone tether IP, and usbmuxd status.

    Never exposes MAC addresses, UDIDs, or device serial numbers.
    """
    _mux_avail, mux_usb_connected = probe_usbmuxd_status()

    interfaces: List[Dict[str, str]] = []
    if sys.platform == "darwin":
        port_map: Dict[str, str] = {}
        try:
            ns_res = process_launcher.run_cmd(
                ["networksetup", "-listallhardwareports"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if ns_res.returncode == 0:
                port_map = _parse_darwin_hardware_ports(ns_res.stdout)
        except Exception:
            pass
        try:
            if_res = process_launcher.run_cmd(
                ["ifconfig"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if if_res.returncode == 0:
                interfaces = _parse_darwin_ifconfig(
                    if_res.stdout,
                    port_map,
                    usbmuxd_connected=mux_usb_connected,
                )
        except Exception:
            pass
    else:
        ip_bin = shutil.which("ip")
        if ip_bin:
            try:
                ip_res = process_launcher.run_cmd(
                    [ip_bin, "-4", "-o", "addr", "show"],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                )
                if ip_res.returncode == 0:
                    interfaces = _parse_linux_ip_addr(
                        ip_res.stdout,
                        usbmuxd_connected=mux_usb_connected,
                    )
            except Exception:
                pass

    primary_ip = detect_lan_ip()
    if not interfaces and _is_routable_local_ipv4(primary_ip):
        kind = _classify_interface_kind("", "", primary_ip)
        interfaces.append({
            "name": "iPhone USB" if kind == "usb" else "Primary LAN",
            "device": "default",
            "ip": primary_ip,
            "kind": kind,
        })

    usb_candidates = [iface for iface in interfaces if iface["kind"] == "usb"]
    usb_ip: Optional[str] = None
    if usb_candidates:
        pref_usb = next(
            (i for i in usb_candidates if i["ip"].startswith("172.20.10.")),
            next(
                (i for i in usb_candidates if not _is_link_local_ipv4(i["ip"])),
                usb_candidates[0],
            ),
        )
        usb_ip = pref_usb["ip"]

    non_usb = [iface for iface in interfaces if iface["kind"] != "usb" and _is_routable_local_ipv4(iface["ip"])]
    non_usb_ips = [iface["ip"] for iface in non_usb]
    if non_usb:
        if _is_routable_local_ipv4(primary_ip) and primary_ip in non_usb_ips:
            lan_ip = primary_ip
        else:
            wifi_iface = next((i for i in non_usb if i["kind"] == "wifi"), None)
            eth_iface = next((i for i in non_usb if i["kind"] == "ethernet"), None)
            lan_ip = (wifi_iface or eth_iface or non_usb[0])["ip"]
    else:
        lan_ip = primary_ip if _is_routable_local_ipv4(primary_ip) else (usb_ip or "127.0.0.1")

    usb_device_connected = bool(mux_usb_connected or usb_ip is not None)

    all_ips: List[str] = []
    seen_ips: set[str] = set()
    iface_ip_set = {i["ip"] for i in interfaces}
    for cand in ([lan_ip, usb_ip] + [i["ip"] for i in interfaces]):
        if not cand or cand in seen_ips:
            continue
        if _is_routable_local_ipv4(cand) or cand == usb_ip or cand in iface_ip_set:
            seen_ips.add(cand)
            all_ips.append(cand)

    return {
        "lan_ip": lan_ip,
        "usb_ip": usb_ip,
        "usb_device_connected": usb_device_connected,
        "all_local_ips": all_ips,
        "interfaces": interfaces,
    }


def detect_all_local_ips() -> List[str]:
    """Return deduplicated active non-loopback local IPv4 addresses."""
    return list(detect_network_interfaces().get("all_local_ips") or [])


def _collect_san_ips(ip: str, extra_ips: Optional[Sequence[str]] = None) -> List[str]:
    candidates: List[str] = ["127.0.0.1"]
    if ip:
        candidates.append(ip)
    if extra_ips is not None:
        candidates.extend(str(x or "").strip() for x in extra_ips)
    else:
        candidates.extend(detect_all_local_ips())

    san_set: set[str] = set()
    for raw in candidates:
        clean = raw.split("%", 1)[0].strip()
        if not clean:
            continue
        try:
            san_set.add(str(ipaddress.ip_address(clean)))
        except ValueError:
            continue
    return sorted(san_set)


def read_cert_sans(cert_path: Path) -> List[str]:
    """Parse X.509 SubjectAlternativeName DNS and IP entries from a PEM certificate."""
    if not cert_path.is_file():
        return []
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        out: List[str] = []
        for entry in san_ext:
            if isinstance(entry, x509.DNSName):
                out.append(entry.value)
            elif isinstance(entry, x509.IPAddress):
                out.append(str(entry.value))
        return out
    except Exception:
        return []


def cert_public_key_sha256(cert_path: Path) -> Optional[str]:
    """Return lowercase SHA-256 hex digest of a PEM cert's raw public key bytes.

    Matches Apple's `SecKeyCopyExternalRepresentation` byte-for-byte:
    - RSA public keys -> DER PKCS#1 (`RSAPublicKey`)
    - EC public keys  -> X9.62 uncompressed point (`04 || X || Y`)
    Returns `None` for missing/unreadable certs or unsupported key types.
    """
    if not cert_path:
        return None
    path = Path(cert_path)
    if not path.is_file():
        return None
    try:
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        pub = cert.public_key()
        if isinstance(pub, rsa.RSAPublicKey):
            raw = pub.public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.PKCS1,
            )
            return hashlib.sha256(raw).hexdigest()
        if isinstance(pub, ec.EllipticCurvePublicKey):
            raw = pub.public_bytes(
                encoding=serialization.Encoding.X962,
                format=serialization.PublicFormat.UncompressedPoint,
            )
            return hashlib.sha256(raw).hexdigest()
    except Exception:
        return None
    return None


def _load_reusable_key(key_path: Path) -> Optional[rsa.RSAPrivateKey]:
    """Load this Studio's existing key. Keeping it across renewals lets paired phones recognise the same Mac."""
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        return None
    return key if isinstance(key, rsa.RSAPrivateKey) and key.key_size >= 2048 else None


def _cert_is_current(cert_path: Path, key_path: Path) -> bool:
    """True when the cert belongs to the key on disk and has at least 30 days left."""
    key = _load_reusable_key(key_path)
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except (OSError, ValueError):
        return False
    soon = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30)
    return key is not None and cert.public_key() == key.public_key() and cert.not_valid_after_utc > soon


def ensure_tls_certificate(
    cert_dir: Path,
    lan_ip: str | None = None,
    extra_ips: Sequence[str] | None = None,
) -> Tuple[Path, Path, str]:
    """Create (or reuse) a self-signed TLS cert with SANs for localhost and all local IPs.

    When local IPs change the certificate is reissued with the same private key, so phones that trust
    this Studio's key stay paired when USB-C is plugged in or the Wi-Fi address changes.
    """
    cert_dir.mkdir(parents=True, exist_ok=True)
    ip = lan_ip or detect_lan_ip()
    san_ips = _collect_san_ips(ip, extra_ips=extra_ips)
    san_ips_text = "\n".join(san_ips)

    cert_path = cert_dir / "orbitscan.crt"
    key_path = cert_dir / "orbitscan.key"
    meta_path = cert_dir / "lan_ip.txt"
    san_meta_path = cert_dir / "san_ips.txt"

    if cert_path.exists() and key_path.exists() and meta_path.exists() and san_meta_path.exists():
        if meta_path.read_text(encoding="utf-8").strip() == ip and san_meta_path.read_text(encoding="utf-8").strip() == san_ips_text and _cert_is_current(cert_path, key_path):
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
            return cert_path, key_path, ip

    key = _load_reusable_key(key_path) or rsa.generate_private_key(public_exponent=65537, key_size=2048)
    hostname = socket.gethostname()
    local_mdns = hostname if hostname.endswith(".local") else f"{hostname}.local"

    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, f"OrbitScan Studio ({ip})"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "OrbitScan Studio Local"),
    ])

    san_entries: List[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.DNSName(hostname),
        x509.DNSName(local_mdns),
    ]
    for sip in san_ips:
        san_entries.append(x509.IPAddress(ipaddress.ip_address(sip)))

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    key_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    tmp_key = cert_dir / f".orbitscan.{uuid.uuid4().hex[:8]}.key.tmp"
    fd = os.open(str(tmp_key), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        kf = os.fdopen(fd, "wb")
    except Exception:
        os.close(fd)
        raise
    with kf:
        kf.write(key_bytes)
    tmp_crt = cert_dir / f".orbitscan.{uuid.uuid4().hex[:8]}.crt.tmp"
    tmp_crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    tmp_key.replace(key_path)
    tmp_crt.replace(cert_path)
    meta_path.write_text(ip, encoding="utf-8")
    san_meta_path.write_text(san_ips_text, encoding="utf-8")
    return cert_path, key_path, ip


def build_reloading_ssl_context(
    cert_dir: Path,
    get_ips_fn: Callable[[], Tuple[str, List[str]]],
    *,
    base_context_factory: Optional[Callable[[], ssl.SSLContext]] = None,
    check_interval_s: float = 2.0,
) -> ssl.SSLContext:
    """Build an `ssl.SSLContext` that hot-swaps certs on TLS ClientHello when local/USB-C IPs change."""
    lan_ip, extra_ips = get_ips_fn()
    cert_path, key_path, _ = ensure_tls_certificate(
        cert_dir,
        lan_ip=lan_ip,
        extra_ips=extra_ips,
    )

    def _make_ctx(cpath: Path, kpath: Path) -> ssl.SSLContext:
        if base_context_factory is not None:
            ctx = base_context_factory()
            ctx.load_cert_chain(certfile=str(cpath), keyfile=str(kpath))
            return ctx
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cpath), keyfile=str(kpath))
        return ctx

    initial_ctx = _make_ctx(cert_path, key_path)
    state: Dict[str, Any] = {
        "ctx": initial_ctx,
        "san_ips": set(_collect_san_ips(lan_ip, extra_ips=extra_ips)),
        "last_check": time.monotonic(),
    }
    lock = threading.Lock()

    def _sni_callback(
        ssl_sock: ssl.SSLSocket,
        _server_name: Optional[str],
        _orig_ctx: ssl.SSLContext,
    ) -> None:
        try:
            with lock:
                now = time.monotonic()
                if (now - float(state["last_check"])) >= float(check_interval_s):
                    state["last_check"] = now
                    cur_lan, cur_extra = get_ips_fn()
                    desired_sans = set(_collect_san_ips(cur_lan, extra_ips=cur_extra))
                    if not desired_sans.issubset(state["san_ips"]):
                        new_cert, new_key, _ = ensure_tls_certificate(
                            cert_dir,
                            lan_ip=cur_lan,
                            extra_ips=cur_extra,
                        )
                        new_ctx = _make_ctx(new_cert, new_key)
                        new_ctx.sni_callback = _sni_callback
                        state["ctx"] = new_ctx
                        state["san_ips"] = desired_sans
                if ssl_sock.context is not state["ctx"]:
                    ssl_sock.context = state["ctx"]
        except Exception:
            pass

    initial_ctx.sni_callback = _sni_callback
    return initial_ctx
