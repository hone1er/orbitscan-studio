# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hardened outbound HTTP client factory and bounded JSON reader for OrbitScan Studio.

Centralizes:
- SSRF-validated outbound URLs (wrapping `backend.security.validate_outbound_url`, which blocks
  cloud metadata, link-local, RFC 6598 CGNAT/Tailscale `100.64.0.0/10`, and optionally loopback)
- Strict official Google Gemini Developer API endpoint pinning (`https://generativelanguage.googleapis.com/v1beta`)
- Non-redirecting `httpx.AsyncClient` construction (`follow_redirects=False`, TLS verification on, explicit timeouts)
- Streaming bounded byte/JSON readers (`read_bounded_bytes`, `read_bounded_json`, `fetch_bounded_json`)
  that prevent oversized responses from exhausting host RAM.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import urlparse

import httpx

from backend.security import validate_outbound_url as _security_validate_outbound_url

DEFAULT_CONNECT_TIMEOUT_S = 3.0
DEFAULT_READ_TIMEOUT_S = 10.0
DEFAULT_WRITE_TIMEOUT_S = 5.0
DEFAULT_POOL_TIMEOUT_S = 3.0
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024  # 4 MiB

GOOGLE_GEMINI_HOST = "generativelanguage.googleapis.com"
GOOGLE_GEMINI_DEFAULT_URL = "https://generativelanguage.googleapis.com/v1beta"
GOOGLE_GEMINI_ALLOWED_PATHS = frozenset({"/v1", "/v1beta"})


class ResponseTooLargeError(ValueError):
    """Raised when an upstream HTTP response exceeds the configured byte cap."""


def validate_outbound_url(
    raw_url: str,
    *,
    allow_mock: bool = False,
    allow_loopback: bool = False,
    resolve_dns: bool = False,
    require_https: bool = False,
) -> str:
    """Validate an outbound URL via `backend.security.validate_outbound_url`, optionally requiring HTTPS."""
    valid = _security_validate_outbound_url(
        raw_url,
        allow_mock=allow_mock,
        allow_loopback=allow_loopback,
        resolve_dns=resolve_dns,
    )
    if require_https and not (allow_mock and valid.startswith("mock://")):
        parsed = urlparse(valid)
        if (parsed.scheme or "").lower() != "https":
            raise ValueError("Outbound URL must use https://")
    return valid


def validate_google_gemini_url(raw_url: str, *, allow_v1: bool = False) -> str:
    """Strictly pin Google Gemini URLs to the official Gemini Developer API endpoint.

    By default enforces `https://generativelanguage.googleapis.com/v1beta` (pass `allow_v1=True`
    to also permit `/v1`). Rejects non-HTTPS, non-443 ports, userinfo, query strings, fragments,
    and lookalike hosts.
    """
    valid = validate_outbound_url(raw_url, allow_loopback=False, require_https=True).rstrip("/")
    parsed = urlparse(valid)
    host = (parsed.hostname or "").strip().lower()
    if host != GOOGLE_GEMINI_HOST:
        raise ValueError(
            "Google Gemini must strictly use the official Gemini Developer API host "
            f"'{GOOGLE_GEMINI_HOST}'."
        )
    if parsed.port not in (None, 443):
        raise ValueError("Google Gemini URL must not use a non-standard port")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Google Gemini URL must not contain userinfo credentials")
    if parsed.query or parsed.fragment or "?" in valid or "#" in valid:
        raise ValueError("Google Gemini URL must not contain query parameters or fragments")
    clean_path = parsed.path.rstrip("/")
    allowed_paths = GOOGLE_GEMINI_ALLOWED_PATHS if allow_v1 else frozenset({"/v1beta"})
    if clean_path not in allowed_paths:
        expected = "'/v1' or '/v1beta'" if allow_v1 else "'/v1beta'"
        raise ValueError(
            f"Google Gemini URL path must be {expected} (e.g. {GOOGLE_GEMINI_DEFAULT_URL})"
        )
    return valid


def build_hardened_async_client(
    *,
    timeout: Optional[httpx.Timeout] = None,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_S,
    read_timeout: float = DEFAULT_READ_TIMEOUT_S,
    write_timeout: float = DEFAULT_WRITE_TIMEOUT_S,
    pool_timeout: float = DEFAULT_POOL_TIMEOUT_S,
    headers: Optional[Mapping[str, str]] = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """Construct an `httpx.AsyncClient` with redirects disabled, TLS verification on, and explicit timeouts."""
    if kwargs.get("follow_redirects") is True:
        raise ValueError("follow_redirects=True is forbidden on hardened HTTP clients")
    if "verify" in kwargs and kwargs["verify"] is not True:
        raise ValueError("verify must remain True on hardened HTTP clients")
    kwargs["follow_redirects"] = False
    kwargs["verify"] = True
    eff_timeout = (
        timeout
        if timeout is not None
        else httpx.Timeout(
            connect=connect_timeout,
            read=read_timeout,
            write=write_timeout,
            pool=pool_timeout,
        )
    )
    return httpx.AsyncClient(timeout=eff_timeout, headers=headers, **kwargs)


async def read_bounded_bytes(
    resp: httpx.Response,
    *,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> bytes:
    """Read an `httpx.Response` body up to `max_bytes`, failing closed on Content-Length or streamed overflow."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    raw_cl = resp.headers.get("content-length") if getattr(resp, "headers", None) is not None else None
    if raw_cl is not None:
        try:
            cl_int = int(str(raw_cl).strip())
        except ValueError:
            cl_int = -1
        if cl_int > max_bytes:
            raise ResponseTooLargeError(f"Upstream response Content-Length exceeded {max_bytes} byte limit.")

    aiter_fn = getattr(resp, "aiter_bytes", None)
    if callable(aiter_fn):
        buf = bytearray()
        async for chunk in aiter_fn():
            if len(buf) + len(chunk) > max_bytes:
                raise ResponseTooLargeError(f"Upstream response exceeded {max_bytes} byte limit.")
            buf.extend(chunk)
        return bytes(buf)

    raw_content = getattr(resp, "content", b"")
    if len(raw_content) > max_bytes:
        raise ResponseTooLargeError(f"Upstream response exceeded {max_bytes} byte limit.")
    return bytes(raw_content)


async def read_bounded_json(
    resp: httpx.Response,
    *,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> Any:
    """Decode a JSON `httpx.Response` while enforcing a strict maximum byte limit."""
    raw = await read_bounded_bytes(resp, max_bytes=max_bytes)
    return json.loads(raw.decode("utf-8"))


async def fetch_bounded_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    allow_loopback: bool = False,
    resolve_dns: bool = False,
    require_https: bool = False,
) -> Tuple[int, Any]:
    """Validate `url` against SSRF, stream a GET request, and return `(status_code, json_or_none)`."""
    safe_url = validate_outbound_url(
        url,
        allow_loopback=allow_loopback,
        resolve_dns=resolve_dns,
        require_https=require_https,
    )
    stream_fn = getattr(client, "stream", None)
    if callable(stream_fn):
        async with stream_fn("GET", safe_url, params=params, headers=headers) as resp:
            status = int(resp.status_code)
            if status != 200:
                return status, None
            return status, await read_bounded_json(resp, max_bytes=max_bytes)

    req_kwargs: Dict[str, Any] = {}
    if params is not None:
        req_kwargs["params"] = params
    if headers is not None:
        req_kwargs["headers"] = headers
    resp = await client.get(safe_url, **req_kwargs)
    status = int(resp.status_code)
    if status != 200:
        return status, None
    return status, await read_bounded_json(resp, max_bytes=max_bytes)
