# SPDX-License-Identifier: AGPL-3.0-or-later
"""Self-signed local HTTPS certificate helper for iOS Safari camera access over LAN."""

from __future__ import annotations

import datetime
import ipaddress
import os
import socket
from pathlib import Path
from typing import Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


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


def ensure_tls_certificate(cert_dir: Path, lan_ip: str | None = None) -> Tuple[Path, Path, str]:
    """Create (or reuse) a self-signed TLS cert with SANs for localhost and LAN IP."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    ip = lan_ip or detect_lan_ip()
    cert_path = cert_dir / "orbitscan.crt"
    key_path = cert_dir / "orbitscan.key"
    meta_path = cert_dir / "lan_ip.txt"

    if cert_path.exists() and key_path.exists() and meta_path.exists():
        if meta_path.read_text().strip() == ip:
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
            return cert_path, key_path, ip

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    hostname = socket.gethostname()
    local_mdns = hostname if hostname.endswith(".local") else f"{hostname}.local"

    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, f"OrbitScan Studio ({ip})"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "OrbitScan Studio Local"),
    ])

    san_entries = [
        x509.DNSName("localhost"),
        x509.DNSName(hostname),
        x509.DNSName(local_mdns),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    try:
        san_entries.append(x509.IPAddress(ipaddress.ip_address(ip)))
    except ValueError:
        pass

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
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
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
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    meta_path.write_text(ip)
    return cert_path, key_path, ip
