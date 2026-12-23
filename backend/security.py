# SPDX-License-Identifier: AGPL-3.0-or-later
"""Centralized security primitives for OrbitScan Studio.

Provides:
- Strict path-traversal containment (`ensure_within_dir`)
- SSRF-hardened outbound URL validation (`validate_outbound_url`)
- Chunked upload size enforcement (`read_upload_limited`)
- Constant-time UTF-8 API token & HttpOnly session cookie verification (`ORBITSCAN_API_TOKEN`)
- Short-lived HMAC-signed download links that never contain the API token
- Safe CORS origin parsing (`ORBITSCAN_CORS_ORIGINS`)
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import re
import socket
import sys
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union
from urllib.parse import urlencode, urlparse

from fastapi import HTTPException, UploadFile

ROOT_DIR = Path(__file__).resolve().parent.parent
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def load_repo_dotenv(env_path: Optional[Path] = None, *, override: bool = False) -> Dict[str, str]:
    """Load simple KEY=VALUE entries from the repository `.env` file into `os.environ`.

    Explicit process environment variables always win unless `override=True`.
    When `env_path` is omitted, skips auto-loading under pytest so unit tests are
    never polluted by a developer's local `.env` file.
    """
    if env_path is None:
        if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules:
            return {}
        target = ROOT_DIR / ".env"
    else:
        target = Path(env_path)

    if not target.is_file():
        return {}

    loaded: Dict[str, str] = {}
    try:
        raw_text = target.read_text(encoding="utf-8")
    except OSError:
        return {}

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") and len(line) > 7:
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_RE.match(key):
            continue
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            quote = val[0]
            inner = val[1:-1]
            if quote == '"':
                inner = (
                    inner.replace("\\n", "\n")
                    .replace("\\r", "\r")
                    .replace("\\t", "\t")
                    .replace('\\"', '"')
                    .replace("\\\\", "\\")
                )
            val = inner
        else:
            # Strip inline unquoted comments (`KEY=val # comment`)
            if " #" in val:
                val = val.split(" #", 1)[0].rstrip()
        if override or key not in os.environ:
            os.environ[key] = val
            loaded[key] = val
    return loaded


# Auto-load repository `.env` once when backend modules are imported outside pytest
load_repo_dotenv()

SESSION_COOKIE_NAME = "orbitscan_session"

QueryItems = Union[Mapping[str, Any], Iterable[Tuple[str, Any]]]

_DOWNLOAD_SIGNATURE_KEYS = frozenset({"dl_exp", "dl_sig"})
_DOWNLOAD_TTL_MIN_S = 10
_DOWNLOAD_TTL_MAX_S = 600
_DOWNLOAD_CLOCK_SKEW_S = 60

BLOCKED_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
        "instance-data.ec2.internal",
    }
)


_CGNAT_IPV4_NET = ipaddress.IPv4Network("100.64.0.0/10")


def _is_blocked_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_loopback: bool = False,
) -> bool:
    """Reject cloud metadata, link-local (169.254.0.0/16, fe80::/10), RFC 6598 CGNAT/Tailscale (100.64.0.0/10),
    unspecified, multicast, and optionally loopback IPs.
    """
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if str(ip_obj) in ("169.254.169.254", "fd00:ec2::254"):
        return True
    if not allow_loopback and ip_obj.is_loopback:
        return True
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_IPV4_NET:
        return True
    if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
        return True
    return False


def validate_outbound_url(
    raw_url: str,
    *,
    allow_mock: bool = False,
    allow_loopback: bool = False,
    resolve_dns: bool = False,
) -> str:
    """Validate an outbound HTTP(S) URL against SSRF vectors (metadata IPs, link-local, loopback, non-HTTP schemes).

    Raises ValueError on any disallowed scheme, malformed host, or blocked IP/hostname.
    """
    url = str(raw_url or "").strip()
    if not url:
        raise ValueError("URL must not be empty")
    if allow_mock and url.startswith("mock://"):
        return url

    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{scheme or 'none'}': only http:// and https:// are allowed")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL must include a valid hostname")

    if host in BLOCKED_METADATA_HOSTS:
        raise ValueError(f"Blocked metadata host: {host}")

    if not allow_loopback and (host == "localhost" or host.endswith(".localhost")):
        raise ValueError(f"Blocked loopback host: {host}")

    # Direct IP literal check (also handles decimal/hex/octal IPv4 obfuscations via socket.inet_aton fallback)
    try:
        ip_obj = ipaddress.ip_address(host)
        if _is_blocked_ip(ip_obj, allow_loopback=allow_loopback):
            raise ValueError(f"Blocked IP address: {host}")
    except ValueError as exc:
        if "Blocked IP address" in str(exc):
            raise
        # Check legacy IPv4 forms like 2852039166 or 0xa9fea9fe
        try:
            packed = socket.inet_aton(host)
            ip_obj = ipaddress.IPv4Address(packed)
            if _is_blocked_ip(ip_obj, allow_loopback=allow_loopback):
                raise ValueError(f"Blocked IP address: {host}")
        except OSError:
            pass
        if resolve_dns and not host.endswith(".local"):
            try:
                infos = socket.getaddrinfo(
                    host,
                    parsed.port or (443 if scheme == "https" else 80),
                    type=socket.SOCK_STREAM,
                )
                for info in infos:
                    addr = info[4][0]
                    try:
                        if _is_blocked_ip(ipaddress.ip_address(addr), allow_loopback=allow_loopback):
                            raise ValueError(f"Hostname '{host}' resolves to blocked IP address {addr}")
                    except ValueError as ip_exc:
                        if "resolves to blocked" in str(ip_exc):
                            raise
            except OSError:
                pass

    return url


def ensure_within_dir(base_dir: Path, target: Path) -> Path:
    """Resolve `target` and guarantee it remains strictly inside `base_dir`."""
    resolved_base = base_dir.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise ValueError("Path escapes allowed directory")
    return resolved_target


def get_max_upload_bytes() -> int:
    raw = os.environ.get("ORBITSCAN_MAX_UPLOAD_MB", "120").strip()
    try:
        mb = int(raw)
    except ValueError:
        mb = 120
    mb = max(1, min(2048, mb))
    return mb * 1024 * 1024


async def read_upload_limited(upload: UploadFile, max_bytes: Optional[int] = None) -> bytes:
    """Read an UploadFile in chunks, enforcing a strict byte limit to prevent memory exhaustion."""
    limit = max_bytes if max_bytes is not None else get_max_upload_bytes()
    chunks: List[bytes] = []
    total = 0
    chunk_size = 1024 * 1024  # 1 MiB
    while True:
        chunk = await upload.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"Uploaded file exceeds maximum allowed size ({limit // (1024 * 1024)} MB).",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def get_api_token() -> str:
    return os.environ.get("ORBITSCAN_API_TOKEN", "").strip()


def get_rig_token() -> str:
    return os.environ.get("ORBITSCAN_RIG_TOKEN", "").strip()


def verify_token_match(provided: Optional[str], expected: str) -> bool:
    if not expected:
        return True
    if not provided:
        return False
    return hmac.compare_digest(provided.strip().encode("utf-8"), expected.encode("utf-8"))


def make_session_cookie_value(api_token: str) -> str:
    """Derive an HMAC-SHA256 session cookie token bound to ORBITSCAN_API_TOKEN."""
    return hmac.new(
        api_token.encode("utf-8"),
        b"orbitscan-studio-session-v1",
        hashlib.sha256,
    ).hexdigest()


def verify_session_cookie_value(cookie_val: Optional[str], api_token: str) -> bool:
    if not api_token:
        return True
    if not cookie_val:
        return False
    expected = make_session_cookie_value(api_token)
    return hmac.compare_digest(cookie_val.strip().encode("utf-8"), expected.encode("utf-8"))


def _query_pairs(query_items: QueryItems) -> List[Tuple[str, str]]:
    items = query_items.items() if isinstance(query_items, Mapping) else query_items
    return [(str(k), str(v)) for k, v in items]


def _canonical_download_query(query_items: QueryItems) -> str:
    """Encode every query item except the signature itself in a stable, order-independent form."""
    return urlencode(sorted(kv for kv in _query_pairs(query_items) if kv[0] not in _DOWNLOAD_SIGNATURE_KEYS))


def _sign_download(api_token: str, path: str, query_items: QueryItems, dl_exp: str) -> str:
    msg = f"orbitscan-dl-v1\n{path}\n{_canonical_download_query(query_items)}\n{dl_exp}".encode("utf-8")
    return hmac.new(api_token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def make_signed_download_params(
    api_token: str,
    path: str,
    query_items: QueryItems = (),
    *,
    ttl_seconds: int = 120,
    now: Optional[float] = None,
) -> Dict[str, str]:
    """Return `dl_exp`/`dl_sig` query params granting short-lived access to exactly this path and query.

    Returns an empty dict when no API token is configured, because downloads are then open anyway.
    """
    if not api_token:
        return {}
    now_ts = time.time() if now is None else now
    ttl = max(_DOWNLOAD_TTL_MIN_S, min(_DOWNLOAD_TTL_MAX_S, ttl_seconds))
    dl_exp = str(int(now_ts + ttl))
    return {"dl_exp": dl_exp, "dl_sig": _sign_download(api_token, path, query_items, dl_exp)}


def verify_signed_download_request(
    api_token: str,
    path: str,
    query_params: QueryItems,
    *,
    now: Optional[float] = None,
) -> bool:
    """Check an unexpired `dl_exp`/`dl_sig` signature over this exact path and query in constant time."""
    if not api_token:
        return True
    pairs = _query_pairs(query_params)
    exps = [v for k, v in pairs if k == "dl_exp"]
    sigs = [v for k, v in pairs if k == "dl_sig"]
    if len(exps) != 1 or len(sigs) != 1:
        return False
    dl_exp = exps[0]
    # The length cap also keeps int() away from attacker-sized numbers.
    if not (dl_exp.isascii() and dl_exp.isdigit() and len(dl_exp) <= 12):
        return False
    now_ts = time.time() if now is None else now
    if not now_ts <= int(dl_exp) <= now_ts + _DOWNLOAD_TTL_MAX_S + _DOWNLOAD_CLOCK_SKEW_S:
        return False
    expected = _sign_download(api_token, path, pairs, dl_exp)
    return hmac.compare_digest(sigs[0].encode("utf-8"), expected.encode("utf-8"))


def parse_cors_origins() -> List[str]:
    raw = os.environ.get("ORBITSCAN_CORS_ORIGINS", "").strip()
    if not raw:
        return []
    origins: List[str] = []
    for part in raw.split(","):
        origin = part.strip().rstrip("/")
        if not origin or origin == "*":
            continue
        parsed = urlparse(origin)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            origins.append(origin)
    return origins
