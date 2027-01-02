# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generic Open-Source Extension Host for OrbitScan Studio.

Discovers HTTP extensions configured via `ORBITSCAN_EXTENSION_URLS` (comma-separated
URLs, SSRF-validated with `allow_loopback=True` so local companion services on
127.0.0.1 / localhost work cleanly while cloud metadata & non-HTTP schemes stay blocked)
plus local manifests in `extensions/*/manifest.json`.

Standard Extension HTTP Contract:
  - `GET  /manifest.json`
  - `POST /run`
  - `GET  /jobs`
  - `GET  /jobs/{job_id}`
  - `POST /jobs/{job_id}/reply`
  - `GET  /jobs/{job_id}/artifacts/{name}`
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
import urllib.parse
from typing import Any, Dict, List, Optional, Union

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, Response
import httpx

from backend import extensions_advisor
from backend.http_client import build_hardened_async_client, read_bounded_json, validate_outbound_url
from backend.part_models import model_dimensions, pick_part_model
from backend.part_names import project_name, with_part_name
from backend.security import ensure_within_dir

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent.parent
SCANS_DIR = ROOT_DIR / "scans"
EXTENSIONS_DIR = ROOT_DIR / "extensions"

MAX_EXTENSIONS = 16
MAX_REF_PHOTOS = 4
MAX_STL_EMBED_BYTES = 80 * 1024 * 1024
MAX_PIPELINE_ARTIFACTS_BYTES = 80 * 1024 * 1024
MAX_CATALOG_BYTES = 1 * 1024 * 1024

DEFAULT_REMOTE_REGISTRY_URL = (
    "https://raw.githubusercontent.com/hone1er/orbitscan-extensions-registry/main/catalog.json"
)
DEFAULT_REGISTRY_REPO_URL = "https://github.com/hone1er/orbitscan-extensions-registry"
TRUST_TIER_OFFICIAL = "official"
TRUST_TIER_VERIFIED_COMMUNITY = "verified_community"
TRUST_TIER_CUSTOM_UNVERIFIED = "custom_unverified"
ALLOWED_EXTENSION_CAPABILITIES = frozenset({
    "can_control_printer",
    "uses_ai_agent",
    "runs_local_slicer",
    "requires_network",
    "modifies_files",
    "controls_rig",
    "publishes_storefront",
})
_RESERVED_EXTENSION_IDS = frozenset({"store", "internal"})
_CATALOG_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
_PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-real-ip")
SAFE_ARTIFACT_CONTENT_TYPES = frozenset({
    "model/stl",
    "application/octet-stream",
    "image/png",
    "image/jpeg",
    "image/webp",
    "application/pdf",
    "text/plain",
    "application/json",
})
SAFE_INLINE_IMAGE_MIMES: Dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
SAFE_INLINE_PDF_MIMES: Dict[str, str] = {
    ".pdf": "application/pdf",
}
SAFE_INLINE_TEXT_EXTS = frozenset({
    ".html",
    ".htm",
    ".svg",
    ".xml",
    ".md",
    ".json",
    ".txt",
    ".log",
    ".py",
    ".scad",
    ".sc",
    ".step",
    ".stp",
    ".yaml",
    ".yml",
    ".csv",
    ".toml",
})
_ATTACHMENT_MEDIA_TYPES: Dict[str, str] = {
    **SAFE_INLINE_IMAGE_MIMES,
    **SAFE_INLINE_PDF_MIMES,
    ".stl": "model/stl",
    ".3mf": "model/3mf",
    ".step": "application/step",
    ".stp": "application/step",
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".scad": "text/plain; charset=utf-8",
    ".sc": "text/plain; charset=utf-8",
    ".csv": "text/plain; charset=utf-8",
    ".yaml": "text/plain; charset=utf-8",
    ".yml": "text/plain; charset=utf-8",
    ".toml": "text/plain; charset=utf-8",
}


def parse_inline_query_param(inline: Optional[str]) -> bool:
    """Return True only for explicit `?inline=1` or `?inline=true` query values."""
    return str(inline or "").strip().lower() in ("1", "true")


def sanitize_artifact_header_filename(raw_name: str, fallback: str = "artifact.bin") -> str:
    """Return an ASCII basename stripped of CR/LF/quotes/backslashes/control chars for Content-Disposition."""
    base = Path(str(raw_name or "").replace("\\", "/")).name
    cleaned = "".join(
        ch for ch in base if ch not in ('"', "\\", "\r", "\n", "\x00") and 32 <= ord(ch) < 127
    ).strip().lstrip(".")
    return cleaned or fallback


def _resolve_attachment_media_type(ext: str, default_media_type: Optional[str] = None) -> str:
    if ext in (".html", ".htm", ".svg", ".xml"):
        return "application/octet-stream"
    if default_media_type:
        raw = default_media_type.split(";", 1)[0].strip().lower()
        if raw in SAFE_ARTIFACT_CONTENT_TYPES:
            return raw
    return _ATTACHMENT_MEDIA_TYPES.get(ext, "application/octet-stream")


def safe_inline_artifact_response(
    source: Union[Path, bytes],
    safe_name: str,
    inline: bool = False,
    *,
    default_media_type: Optional[str] = None,
    part_name: str = "",
) -> Response:
    """Build a nosniff, sandboxed artifact response honoring an explicit safe inline allowlist.

    - Default (`inline=False`): `Content-Disposition: attachment`.
    - `inline=True`:
      - `.png`/`.jpg`/`.jpeg`/`.webp` -> safe image MIME + `inline`
      - `.pdf` -> `application/pdf` + `inline`
      - text/code/CAD/HTML/SVG/XML extensions -> forced `text/plain; charset=utf-8` + `inline` (zero executable HTML/SVG)
      - all other extensions (`.stl`, `.3mf`, `.obj`, `.zip`, binary) -> stay `attachment`
    """
    clean_name = sanitize_artifact_header_filename(safe_name)
    ext = Path(clean_name).suffix.lower()

    if inline:
        if ext in SAFE_INLINE_IMAGE_MIMES:
            media_type = SAFE_INLINE_IMAGE_MIMES[ext]
            disposition = "inline"
        elif ext in SAFE_INLINE_PDF_MIMES:
            media_type = SAFE_INLINE_PDF_MIMES[ext]
            disposition = "inline"
        elif ext in SAFE_INLINE_TEXT_EXTS:
            media_type = "text/plain; charset=utf-8"
            disposition = "inline"
        else:
            disposition = "attachment"
            media_type = _resolve_attachment_media_type(ext, default_media_type)
    else:
        disposition = "attachment"
        media_type = _resolve_attachment_media_type(ext, default_media_type)
    if disposition == "attachment":
        clean_name = sanitize_artifact_header_filename(with_part_name(clean_name, part_name))

    headers = {
        "Content-Disposition": f'{disposition}; filename="{clean_name}"',
        "Content-Security-Policy": "sandbox",
        "X-Content-Type-Options": "nosniff",
    }
    if isinstance(source, Path):
        return FileResponse(source, media_type=media_type, headers=headers)
    return Response(content=source, media_type=media_type, headers=headers)

router = APIRouter(prefix="/api/extensions", tags=["extensions"])


def _safe_id(raw: str, label: str = "id") -> str:
    clean = "".join(ch for ch in str(raw or "").strip() if ch.isalnum() or ch in ("-", "_"))
    if not clean or clean != str(raw or "").strip():
        raise HTTPException(status_code=400, detail=f"Invalid {label}")
    return clean


def _safe_artifact_relpath(raw: str) -> str:
    val = str(raw or "").strip()
    if not val or ".." in val or "\\" in val or "\x00" in val or val.startswith("/"):
        raise HTTPException(status_code=400, detail="Invalid artifact path")
    parts = [p for p in val.split("/") if p]
    if not parts or any(p in (".", "..") or p.startswith(".") for p in parts):
        raise HTTPException(status_code=400, detail="Invalid artifact path")
    return "/".join(parts)


def _configured_extension_urls() -> List[str]:
    raw = os.environ.get("ORBITSCAN_EXTENSION_URLS", "").strip()
    if not raw:
        return []
    urls: List[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        cand = part.strip().rstrip("/")
        if not cand:
            continue
        try:
            valid = validate_outbound_url(cand, allow_loopback=True).rstrip("/")
        except ValueError:
            continue
        if valid not in seen:
            seen.add(valid)
            urls.append(valid)
        if len(urls) >= MAX_EXTENSIONS:
            break
    return urls


def _registry_path() -> Path:
    return SCANS_DIR / "_extensions_registry.json"


def _catalog_cache_path() -> Path:
    return SCANS_DIR / "_extensions_catalog_cache.json"


def _sanitize_capabilities(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in raw:
        cap = str(item or "").strip().lower()
        if cap in ALLOWED_EXTENSION_CAPABILITIES and cap not in seen:
            seen.add(cap)
            out.append(cap)
    return out


def _resolve_remote_registry_url() -> Optional[str]:
    raw = os.environ.get("ORBITSCAN_EXTENSION_REGISTRY_URL", "").strip()
    if raw.lower() in ("off", "disabled", "none", "0"):
        return None
    target = raw or DEFAULT_REMOTE_REGISTRY_URL
    valid = validate_outbound_url(target, allow_loopback=False, require_https=True)
    return valid


def _load_registry() -> Dict[str, Any]:
    path = _registry_path()
    default: Dict[str, Any] = {
        "disabled_bundled": [],
        "custom_extensions": [],
        "remote_registry_enabled": False,
    }
    if not path.is_file() or path.is_symlink():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default
        disabled = [
            str(x).strip().lower()
            for x in (data.get("disabled_bundled") or [])
            if str(x).strip()
        ]
        custom = [
            item
            for item in (data.get("custom_extensions") or [])
            if isinstance(item, dict) and item.get("id") and item.get("url")
        ]
        return {
            "disabled_bundled": list(dict.fromkeys(disabled)),
            "custom_extensions": custom,
            "remote_registry_enabled": bool(data.get("remote_registry_enabled", False)),
        }
    except Exception:
        return default


def _save_registry(reg: Dict[str, Any]) -> None:
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    path = _registry_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)


def _validate_catalog_entry(raw: Any, *, bundled_ids: set[str]) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    eid = str(raw.get("id") or "").strip().lower()
    if not eid or eid in _RESERVED_EXTENSION_IDS or not _CATALOG_ID_RE.match(eid):
        return None
    raw_tier = str(raw.get("tier") or "community").strip().lower()
    if raw_tier not in ("official", "community"):
        return None
    is_bundled = eid in bundled_ids

    default_url_raw = str(raw.get("default_url") or raw.get("url") or "").strip().rstrip("/")
    valid_default_url: Optional[str] = None
    if default_url_raw:
        try:
            valid_default_url = validate_outbound_url(default_url_raw, allow_loopback=True).rstrip("/")
        except ValueError:
            return None
    elif not is_bundled:
        return None

    repo_url_raw = str(raw.get("repo_url") or "").strip()
    valid_repo_url: Optional[str] = None
    if repo_url_raw:
        try:
            valid_repo_url = validate_outbound_url(repo_url_raw, allow_loopback=False, require_https=True)
        except ValueError:
            return None
        if not is_bundled and "docs/EXTENSIONS.md" in valid_repo_url:
            return None
    elif not is_bundled:
        return None

    caps = _sanitize_capabilities(raw.get("capabilities"))
    tags = [str(t).strip()[:32] for t in (raw.get("tags") or []) if str(t).strip()][:10]
    trust_tier = TRUST_TIER_OFFICIAL if raw_tier == "official" else TRUST_TIER_VERIFIED_COMMUNITY
    return {
        "id": eid,
        "name": str(raw.get("name") or eid).strip()[:100],
        "version": str(raw.get("version") or "1.0.0").strip()[:32],
        "tier": raw_tier,
        "trust_tier": trust_tier,
        "verified": True,
        "bundled": is_bundled,
        "author": str(raw.get("author") or ("OrbitScan Studio" if raw_tier == "official" else "OrbitScan Community")).strip()[:80],
        "license": str(raw.get("license") or "AGPL-3.0-or-later").strip()[:48],
        "category": str(raw.get("category") or "general").strip()[:32],
        "icon": str(raw.get("icon") or "🔌").strip()[:8],
        "default_url": valid_default_url,
        "description": str(raw.get("description") or "").strip()[:500],
        "tags": tags,
        "capabilities": caps,
        "pinned_ref": str(raw.get("pinned_ref") or "main").strip()[:64],
        "min_studio_version": str(raw.get("min_studio_version") or "0.3.0").strip()[:32],
        "repo_url": valid_repo_url,
        "launch_cmd": str(raw.get("launch_cmd") or "").strip()[:240] or None,
    }


def _load_remote_catalog_cache() -> Optional[Dict[str, Any]]:
    path = _catalog_cache_path()
    if not path.is_file() or path.is_symlink():
        return None
    try:
        if path.stat().st_size > MAX_CATALOG_BYTES + 65536:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("extensions"), list):
            return data
    except Exception:
        return None
    return None


def _write_remote_catalog_cache(data: Dict[str, Any]) -> None:
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    path = _catalog_cache_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)


def _load_store_catalog() -> Dict[str, Any]:
    cat_path = EXTENSIONS_DIR / "catalog.json"
    baseline: Dict[str, Any] = {
        "schema_version": 2,
        "catalog_name": "OrbitScan Official Extension Store",
        "registry_repo": DEFAULT_REGISTRY_REPO_URL,
        "submit_url": f"{DEFAULT_REGISTRY_REPO_URL}#submitting-an-extension",
        "extensions": [],
    }
    if cat_path.is_file() and not cat_path.is_symlink():
        try:
            data = json.loads(cat_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("extensions"), list):
                baseline = data
        except Exception:
            pass

    reg = _load_registry()
    remote_enabled = bool(reg.get("remote_registry_enabled", False))
    try:
        remote_url = _resolve_remote_registry_url()
    except ValueError:
        remote_url = None
    registry_meta: Dict[str, Any] = {
        "source": "bundled",
        "remote_enabled": remote_enabled,
        "remote_url": remote_url,
        "registry_repo": str(baseline.get("registry_repo") or DEFAULT_REGISTRY_REPO_URL),
        "synced_at": None,
    }

    if not remote_enabled:
        return {**baseline, "_registry_meta": registry_meta}

    cached = _load_remote_catalog_cache()
    if cached is None:
        return {**baseline, "_registry_meta": registry_meta}

    bundled_ids = {str(m.get("id") or "").strip().lower() for m in _load_local_manifests()}
    merged_by_id: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for raw_b in baseline.get("extensions") or []:
        if isinstance(raw_b, dict) and raw_b.get("id"):
            eid = str(raw_b["id"]).strip().lower()
            merged_by_id[eid] = raw_b
            order.append(eid)

    remote_applied = 0
    for raw_r in cached.get("extensions") or []:
        validated = _validate_catalog_entry(raw_r, bundled_ids=bundled_ids)
        if validated is None:
            continue
        eid = validated["id"]
        if eid in bundled_ids:
            # Preserve local bundled manifests/URLs; allow remote catalog to enrich tags/capabilities only.
            continue
        if eid not in merged_by_id:
            order.append(eid)
        merged_by_id[eid] = validated
        remote_applied += 1

    if remote_applied > 0:
        registry_meta["source"] = "remote_cached"
        registry_meta["synced_at"] = cached.get("synced_at") or cached.get("checked_at")
        if isinstance(cached.get("registry_repo"), str) and cached["registry_repo"].startswith("https://"):
            registry_meta["registry_repo"] = cached["registry_repo"]

    return {
        **baseline,
        "submit_url": str(cached.get("submit_url") or baseline.get("submit_url") or f"{DEFAULT_REGISTRY_REPO_URL}#submitting-an-extension"),
        "extensions": [merged_by_id[eid] for eid in order if eid in merged_by_id],
        "_registry_meta": registry_meta,
    }


async def sync_remote_store_catalog() -> Dict[str, Any]:
    """Fetch, validate, and cache the curated remote Extension Store catalog (HTTPS-only, bounded)."""
    try:
        target_url = _resolve_remote_registry_url()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid ORBITSCAN_EXTENSION_REGISTRY_URL: {exc}") from exc
    if not target_url:
        raise HTTPException(status_code=400, detail="Remote Extension Store registry is disabled by environment configuration.")

    cached = _load_remote_catalog_cache()
    headers: Dict[str, str] = {"Accept": "application/json"}
    if cached and isinstance(cached.get("etag"), str) and cached["etag"].strip() and cached.get("url") == target_url:
        headers["If-None-Match"] = cached["etag"].strip()

    try:
        async with build_hardened_async_client(connect_timeout=4.0, read_timeout=10.0) as client:
            async with client.stream("GET", target_url, headers=headers) as resp:
                if resp.status_code == 304 and cached is not None:
                    now_iso = datetime.now().isoformat(timespec="seconds")
                    cached["checked_at"] = now_iso
                    _write_remote_catalog_cache(cached)
                    reg = _load_registry()
                    reg["remote_registry_enabled"] = True
                    _save_registry(reg)
                    return {
                        "ok": True,
                        "not_modified": True,
                        "synced_at": cached.get("synced_at") or now_iso,
                        "entry_count": len(cached.get("extensions") or []),
                        "store": await build_store_catalog_payload(),
                    }
                if resp.status_code != 200:
                    raise HTTPException(
                        status_code=502,
                        detail=f"Remote registry returned HTTP {resp.status_code}.",
                    )
                payload = await read_bounded_json(resp, max_bytes=MAX_CATALOG_BYTES)
                etag = (resp.headers.get("etag") or "").strip() or None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to sync remote extension registry: {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("extensions"), list):
        raise HTTPException(status_code=502, detail="Remote registry JSON must contain an 'extensions' list.")
    schema_ver = payload.get("schema_version")
    if schema_ver not in (1, 2):
        raise HTTPException(status_code=502, detail=f"Unsupported remote registry schema_version: {schema_ver!r}")

    bundled_ids = {str(m.get("id") or "").strip().lower() for m in _load_local_manifests()}
    valid_entries: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_entry in payload["extensions"]:
        validated = _validate_catalog_entry(raw_entry, bundled_ids=bundled_ids)
        if validated is None or validated["id"] in seen_ids:
            continue
        seen_ids.add(validated["id"])
        valid_entries.append(validated)

    if not valid_entries:
        raise HTTPException(status_code=502, detail="Remote registry contained zero valid extension entries.")

    now_iso = datetime.now().isoformat(timespec="seconds")
    cache_doc: Dict[str, Any] = {
        "schema_version": int(schema_ver),
        "url": target_url,
        "etag": etag,
        "synced_at": now_iso,
        "checked_at": now_iso,
        "catalog_name": str(payload.get("catalog_name") or "OrbitScan Official Extension Store")[:100],
        "registry_repo": str(payload.get("registry_repo") or DEFAULT_REGISTRY_REPO_URL)[:200],
        "submit_url": str(payload.get("submit_url") or f"{DEFAULT_REGISTRY_REPO_URL}#submitting-an-extension")[:240],
        "extensions": valid_entries,
    }
    _write_remote_catalog_cache(cache_doc)

    reg = _load_registry()
    reg["remote_registry_enabled"] = True
    _save_registry(reg)
    return {
        "ok": True,
        "not_modified": False,
        "synced_at": now_iso,
        "entry_count": len(valid_entries),
        "store": await build_store_catalog_payload(),
    }


async def update_store_settings(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Update Extension Store registry settings (e.g. opt-in remote registry sync)."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Store settings payload must be a JSON object.")
    reg = _load_registry()
    if "remote_registry_enabled" in payload:
        reg["remote_registry_enabled"] = bool(payload["remote_registry_enabled"])
    _save_registry(reg)
    return {
        "ok": True,
        "remote_registry_enabled": bool(reg["remote_registry_enabled"]),
        "store": await build_store_catalog_payload(),
    }


def _load_local_manifests() -> List[Dict[str, Any]]:
    if not EXTENSIONS_DIR.is_dir():
        return []
    manifests: List[Dict[str, Any]] = []
    for p in sorted(EXTENSIONS_DIR.glob("*/manifest.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("id"):
                manifests.append(data)
        except Exception:
            continue
    return manifests


def _normalize_manifest(raw: Dict[str, Any], *, url: Optional[str], connected: bool) -> Dict[str, Any]:
    ext_id = "".join(
        ch for ch in str(raw.get("id") or "extension").strip().lower() if ch.isalnum() or ch in ("-", "_")
    ) or "extension"
    fields = raw.get("fields") if isinstance(raw.get("fields"), list) else []
    inputs = raw.get("inputs") if isinstance(raw.get("inputs"), list) else []
    outputs = raw.get("outputs") if isinstance(raw.get("outputs"), list) else []
    raw_events = raw.get("events")
    events = (
        [str(e).strip() for e in raw_events if str(e).strip()]
        if isinstance(raw_events, list)
        else ["job.completed", "job.failed"]
    )
    category = str(raw.get("category") or "general").strip() or "general"
    return {
        "id": ext_id,
        "name": str(raw.get("name") or ext_id),
        "version": str(raw.get("version") or "1.0.0"),
        "description": str(raw.get("description") or ""),
        "icon": str(raw.get("icon") or "🔌"),
        "category": category,
        "url": url,
        "connected": connected,
        "standalone_url": str(raw.get("standalone_url") or url or "") or None,
        "supports_reply": bool(raw.get("supports_reply", False)),
        "fields": fields,
        "inputs": inputs,
        "outputs": outputs,
        "events": events,
        "capabilities": _sanitize_capabilities(raw.get("capabilities")),
    }


async def _probe_extension_url(client: httpx.AsyncClient, base_url: str) -> Optional[Dict[str, Any]]:
    try:
        resp = await client.get(f"{base_url}/manifest.json", timeout=2.5)
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, dict) or not data.get("id"):
            return None
        return _normalize_manifest(data, url=base_url, connected=True)
    except Exception:
        return None


async def discover_extensions() -> List[Dict[str, Any]]:
    """Discover all active HTTP extensions from ORBITSCAN_EXTENSION_URLS, Store registry, and local manifests."""
    configured_urls = _configured_extension_urls()
    reg = _load_registry()
    disabled_bundled = set(reg.get("disabled_bundled") or [])
    custom_entries: List[Dict[str, Any]] = list(reg.get("custom_extensions") or [])
    by_id: Dict[str, Dict[str, Any]] = {}

    async with httpx.AsyncClient(timeout=3.0) as client:
        if configured_urls:
            live_results = await asyncio.gather(*(_probe_extension_url(client, u) for u in configured_urls))
            for url, info in zip(configured_urls, live_results, strict=True):
                if info is not None:
                    info["source"] = "env"
                    info["removable"] = False
                    by_id[info["id"]] = info
                else:
                    # Report configured-but-offline extension cleanly so UI shows status
                    slug = "".join(ch for ch in url.split("://")[-1] if ch.isalnum() or ch in ("-", "_"))[:32] or "ext"
                    entry = _normalize_manifest(
                        {
                            "id": f"offline_{slug}",
                            "name": f"Extension ({url})",
                            "version": "—",
                            "description": f"Configured at {url} (currently offline)",
                            "icon": "⚠️",
                            "fields": [],
                        },
                        url=url,
                        connected=False,
                    )
                    entry["source"] = "env"
                    entry["removable"] = False
                    by_id[entry["id"]] = entry

        # Merge user-installed community / custom HTTP extensions from Store registry (probed in parallel)
        valid_customs: List[tuple[Dict[str, Any], str]] = []
        for centry in custom_entries:
            cid = str(centry.get("id") or "").strip().lower()
            curl = str(centry.get("url") or "").strip().rstrip("/")
            if not cid or not curl or cid in by_id:
                continue
            try:
                valid_url = validate_outbound_url(curl, allow_loopback=True).rstrip("/")
            except ValueError:
                continue
            valid_customs.append((centry, valid_url))

        if valid_customs:
            custom_probes = await asyncio.gather(*(_probe_extension_url(client, u) for _, u in valid_customs))
            for (centry, valid_url), probed in zip(valid_customs, custom_probes, strict=True):
                if probed is not None:
                    probed["source"] = str(centry.get("tier") or "custom")
                    probed["removable"] = True
                    if centry.get("repo_url"):
                        probed["repo_url"] = centry["repo_url"]
                    by_id[probed["id"]] = probed
                else:
                    norm = _normalize_manifest(centry, url=valid_url, connected=False)
                    norm["source"] = str(centry.get("tier") or "custom")
                    norm["removable"] = True
                    if centry.get("repo_url"):
                        norm["repo_url"] = centry["repo_url"]
                    by_id[norm["id"]] = norm

        # Merge local bundled manifests from extensions/*/manifest.json (respecting user removals, probed in parallel)
        local_candidates: List[tuple[Dict[str, Any], str, Optional[str]]] = []
        for loc in _load_local_manifests():
            ext_id = str(loc["id"]).strip().lower()
            if ext_id in by_id or ext_id in disabled_bundled:
                continue
            loc_url = str(loc.get("url") or "").strip().rstrip("/") or None
            valid_loc: Optional[str] = None
            if loc_url:
                try:
                    valid_loc = validate_outbound_url(loc_url, allow_loopback=True).rstrip("/")
                except ValueError:
                    valid_loc = None
            local_candidates.append((loc, ext_id, valid_loc))

        if local_candidates:
            async def _maybe_probe(u: Optional[str]) -> Optional[Dict[str, Any]]:
                return await _probe_extension_url(client, u) if u else None

            loc_probes = await asyncio.gather(*(_maybe_probe(u) for _, _, u in local_candidates))
            for (loc, ext_id, valid_loc), probed in zip(local_candidates, loc_probes, strict=True):
                if probed is not None:
                    probed["source"] = "official"
                    probed["bundled"] = True
                    probed["removable"] = True
                    by_id[probed["id"]] = probed
                else:
                    norm = _normalize_manifest(loc, url=valid_loc, connected=False)
                    norm["source"] = "official"
                    norm["bundled"] = True
                    norm["removable"] = True
                    by_id[ext_id] = norm

    return list(by_id.values())


async def build_store_catalog_payload() -> Dict[str, Any]:
    """Return Official + Community catalog items merged with live installed/connected state."""
    catalog = _load_store_catalog()
    reg = _load_registry()
    disabled_bundled = set(reg.get("disabled_bundled") or [])
    custom_by_id = {
        str(c.get("id") or "").strip().lower(): c
        for c in (reg.get("custom_extensions") or [])
    }
    bundled_ids = {str(m.get("id") or "").strip().lower() for m in _load_local_manifests()}
    active_list = await discover_extensions()
    active_by_id = {e["id"]: e for e in active_list}

    items: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw in catalog.get("extensions") or []:
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        eid = str(raw["id"]).strip().lower()
        seen.add(eid)
        is_bundled = bool(raw.get("bundled")) or (eid in bundled_ids)
        custom_rec = custom_by_id.get(eid)
        active_rec = active_by_id.get(eid)
        installed = (is_bundled and eid not in disabled_bundled) or (custom_rec is not None) or (active_rec is not None)
        connected = bool(active_rec and active_rec.get("connected"))
        eff_url = (
            (active_rec.get("url") if active_rec else None)
            or (custom_rec.get("url") if custom_rec else None)
            or raw.get("default_url")
        )
        raw_tier = "official" if is_bundled else str(raw.get("tier") or "community").strip().lower()
        if raw_tier not in ("official", "community"):
            raw_tier = "community"
        trust_tier = (
            TRUST_TIER_OFFICIAL
            if raw_tier == "official"
            else TRUST_TIER_VERIFIED_COMMUNITY
        )
        caps = _sanitize_capabilities(
            list(raw.get("capabilities") or [])
            + list((active_rec or {}).get("capabilities") or [])
        )
        items.append({
            "id": eid,
            "name": str(raw.get("name") or eid),
            "version": str((active_rec or raw).get("version") or "1.0.0"),
            "tier": raw_tier,
            "trust_tier": trust_tier,
            "verified": True,
            "bundled": is_bundled,
            "author": str(raw.get("author") or ("OrbitScan Studio" if raw_tier == "official" else "OrbitScan Community")),
            "license": str(raw.get("license") or "AGPL-3.0-or-later"),
            "category": str(raw.get("category") or "general"),
            "icon": str(raw.get("icon") or "🔌"),
            "description": str(raw.get("description") or ""),
            "tags": list(raw.get("tags") or []),
            "capabilities": caps,
            "pinned_ref": str(raw.get("pinned_ref") or "main"),
            "min_studio_version": str(raw.get("min_studio_version") or "0.3.0"),
            "url": eff_url,
            "default_url": raw.get("default_url"),
            "repo_url": raw.get("repo_url"),
            "launch_cmd": raw.get("launch_cmd"),
            "installed": installed,
            "connected": connected,
            "removable": bool(active_rec.get("removable", True)) if active_rec else True,
            "source": (active_rec.get("source") if active_rec else ("official" if raw_tier == "official" else "community")),
        })

    # Include any user-added custom HTTP extensions not listed in catalog.json
    for cid, c in custom_by_id.items():
        if cid in seen:
            continue
        active_rec = active_by_id.get(cid)
        caps = _sanitize_capabilities(
            list(c.get("capabilities") or [])
            + list((active_rec or {}).get("capabilities") or [])
        )
        items.append({
            "id": cid,
            "name": str((active_rec or c).get("name") or cid),
            "version": str((active_rec or c).get("version") or "1.0.0"),
            "tier": "custom",
            "trust_tier": TRUST_TIER_CUSTOM_UNVERIFIED,
            "verified": False,
            "bundled": False,
            "author": "Custom Endpoint",
            "license": "External",
            "category": str((active_rec or c).get("category") or "custom"),
            "icon": str((active_rec or c).get("icon") or "🔌"),
            "description": str((active_rec or c).get("description") or f"Custom extension connected at {c.get('url')}"),
            "tags": ["custom", "http"],
            "capabilities": caps,
            "pinned_ref": None,
            "min_studio_version": None,
            "url": c.get("url"),
            "default_url": c.get("url"),
            "repo_url": c.get("repo_url"),
            "launch_cmd": f"HTTP endpoint: {c.get('url')}",
            "installed": True,
            "connected": bool(active_rec and active_rec.get("connected")),
            "removable": True,
            "source": "custom",
        })

    return {
        "schema_version": int(catalog.get("schema_version") or 2),
        "catalog_name": catalog.get("catalog_name", "OrbitScan Official Extension Store"),
        "submit_url": catalog.get("submit_url"),
        "registry": catalog.get("_registry_meta") or {
            "source": "bundled",
            "remote_enabled": bool(reg.get("remote_registry_enabled", False)),
            "remote_url": DEFAULT_REMOTE_REGISTRY_URL,
            "registry_repo": DEFAULT_REGISTRY_REPO_URL,
            "synced_at": None,
        },
        "extensions": items,
        "installed_count": sum(1 for x in items if x["installed"]),
        "connected_count": sum(1 for x in items if x["connected"]),
    }


async def install_store_extension(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Install/enable an Official bundled extension, a Community catalog extension, or a custom HTTP URL."""
    raw_id = str(payload.get("id") or "").strip().lower()
    raw_url = str(payload.get("url") or "").strip().rstrip("/")
    reg = _load_registry()
    bundled_ids = {str(m.get("id") or "").strip().lower() for m in _load_local_manifests()}
    catalog_by_id = {
        str(e.get("id") or "").strip().lower(): e
        for e in (_load_store_catalog().get("extensions") or [])
        if isinstance(e, dict) and e.get("id")
    }

    # Case 1: Re-enabling a bundled official extension
    if raw_id and raw_id in bundled_ids:
        reg["disabled_bundled"] = [x for x in reg["disabled_bundled"] if x != raw_id]
        _save_registry(reg)
        return {
            "ok": True,
            "action": "enabled_bundled",
            "id": raw_id,
            "store": await build_store_catalog_payload(),
            "extensions": await discover_extensions(),
        }

    # Case 2: Installing a Community catalog item or Custom HTTP URL extension
    cat_rec = catalog_by_id.get(raw_id) if raw_id else None
    target_url = raw_url or str((cat_rec or {}).get("default_url") or "").strip().rstrip("/")
    if not target_url:
        raise HTTPException(status_code=400, detail="Provide an extension id or valid http(s):// extension URL.")
    try:
        valid_url = validate_outbound_url(target_url, allow_loopback=True).rstrip("/")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid extension URL: {exc}") from exc

    # Probe live manifest if extension server is already running
    probed: Optional[Dict[str, Any]] = None
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            probed = await _probe_extension_url(client, valid_url)
    except Exception:
        probed = None

    if probed is not None:
        ext_id = probed["id"]
    elif raw_id:
        ext_id = _safe_id(raw_id, "extension id").lower()
    else:
        parsed = urllib.parse.urlparse(valid_url)
        host_slug = "".join(ch for ch in (parsed.hostname or "custom") if ch.isalnum() or ch in ("-", "_"))[:20]
        port_slug = f"_{parsed.port}" if parsed.port else ""
        ext_id = f"custom_{host_slug}{port_slug}".lower()

    if ext_id in _RESERVED_EXTENSION_IDS:
        raise HTTPException(status_code=400, detail=f"Extension id '{ext_id}' is reserved.")

    if ext_id in bundled_ids:
        reg["disabled_bundled"] = [x for x in reg["disabled_bundled"] if x != ext_id]
        _save_registry(reg)
        return {
            "ok": True,
            "action": "enabled_bundled",
            "id": ext_id,
            "connected": bool(probed),
            "store": await build_store_catalog_payload(),
            "extensions": await discover_extensions(),
        }

    existing = [c for c in reg["custom_extensions"] if str(c.get("id") or "").lower() != ext_id]
    if len(existing) >= MAX_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Maximum {MAX_EXTENSIONS} custom extensions reached.")

    if cat_rec is not None:
        cat_tier = "official" if str(cat_rec.get("tier") or "").strip().lower() == "official" else "community"
        cat_trust = TRUST_TIER_OFFICIAL if cat_tier == "official" else TRUST_TIER_VERIFIED_COMMUNITY
        verified = True
        unverified_warning = None
    else:
        cat_tier = "custom"
        cat_trust = TRUST_TIER_CUSTOM_UNVERIFIED
        verified = False
        unverified_warning = (
            "Sideloaded custom extension is not in the curated OrbitScan registry; "
            "only connect endpoints you trust."
        )

    merged_caps = _sanitize_capabilities(
        list((cat_rec or {}).get("capabilities") or [])
        + list((probed or {}).get("capabilities") or [])
    )
    new_rec = {
        "id": ext_id,
        "url": valid_url,
        "name": str((probed or cat_rec or {}).get("name") or payload.get("name") or f"Custom Extension ({ext_id})"),
        "version": str((probed or cat_rec or {}).get("version") or "1.0.0"),
        "description": str(
            (probed or cat_rec or {}).get("description")
            or payload.get("description")
            or f"Connected HTTP extension at {valid_url}"
        ),
        "icon": str((probed or cat_rec or {}).get("icon") or "🔌"),
        "category": str((probed or cat_rec or {}).get("category") or "custom"),
        "tier": cat_tier,
        "trust_tier": cat_trust,
        "verified": verified,
        "capabilities": merged_caps,
        "repo_url": (cat_rec or {}).get("repo_url"),
        "added_at": datetime.now().isoformat(timespec="seconds"),
    }
    existing.append(new_rec)
    reg["custom_extensions"] = existing
    _save_registry(reg)
    res_body: Dict[str, Any] = {
        "ok": True,
        "action": "installed_custom",
        "id": ext_id,
        "url": valid_url,
        "tier": cat_tier,
        "trust_tier": cat_trust,
        "verified": verified,
        "connected": bool(probed),
        "store": await build_store_catalog_payload(),
        "extensions": await discover_extensions(),
    }
    if unverified_warning:
        res_body["unverified_warning"] = unverified_warning
    return res_body


async def remove_store_extension(ext_id: str) -> Dict[str, Any]:
    """Remove a custom/community extension or hide an official bundled extension from the workspace."""
    clean_id = _safe_id(ext_id, "ext_id").lower()
    reg = _load_registry()
    bundled_ids = {str(m.get("id") or "").strip().lower() for m in _load_local_manifests()}

    before_custom = len(reg["custom_extensions"])
    reg["custom_extensions"] = [
        c for c in reg["custom_extensions"] if str(c.get("id") or "").strip().lower() != clean_id
    ]
    removed_custom = len(reg["custom_extensions"]) < before_custom

    if clean_id in bundled_ids:
        if clean_id not in reg["disabled_bundled"]:
            reg["disabled_bundled"].append(clean_id)
        _save_registry(reg)
        return {
            "ok": True,
            "action": "disabled_bundled",
            "id": clean_id,
            "store": await build_store_catalog_payload(),
            "extensions": await discover_extensions(),
        }

    if removed_custom:
        _save_registry(reg)
        return {
            "ok": True,
            "action": "removed_custom",
            "id": clean_id,
            "store": await build_store_catalog_payload(),
            "extensions": await discover_extensions(),
        }

    raise HTTPException(status_code=404, detail=f"Extension '{clean_id}' is not installed in the Store registry.")


async def _resolve_live_extension(ext_id: str) -> Dict[str, Any]:
    clean_id = _safe_id(ext_id, "ext_id")
    exts = await discover_extensions()
    match = next((e for e in exts if e["id"] == clean_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail=f"Extension '{clean_id}' not found")
    if not match.get("connected") or not match.get("url"):
        raise HTTPException(status_code=503, detail=f"Extension '{clean_id}' is not currently running")
    try:
        validate_outbound_url(str(match["url"]), allow_loopback=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return match


_PRINTER_AWARE_EXTENSIONS = frozenset({"print-prep"})
_PRINTER_REFRESH_TIMEOUT_S = 8.0


def _build_printer_context() -> Dict[str, Any]:
    """Describe the active printer's cached spools and nozzles without any connection secrets."""
    try:
        from backend import printer_bridge

        cached = printer_bridge.list_synced_filaments_payload()
    except Exception:
        cached = {}
    return {
        "has_connection": bool(cached.get("has_connection")),
        "printer_name": str(cached.get("connection_name") or ""),
        "protocol": str(cached.get("protocol") or ""),
        "selected_filament_slot": str(cached.get("selected_filament_slot") or ""),
        "filaments_synced_at": str(cached.get("synced_at") or ""),
        "synced_filaments": list(cached.get("filaments") or []),
        "synced_nozzles": list(cached.get("synced_nozzles") or []),
        "unidentified_slots": list(cached.get("unidentified_slots") or []),
    }


async def _refresh_printer_cache() -> None:
    """Best-effort live read, so spool and nozzle questions reflect the printer as it is now."""
    try:
        from backend import printer_bridge

        await asyncio.wait_for(
            printer_bridge.sync_printer_filaments(timeout_s=_PRINTER_REFRESH_TIMEOUT_S - 2.0),
            timeout=_PRINTER_REFRESH_TIMEOUT_S,
        )
    except Exception as exc:
        logger.info("Printer refresh skipped; using cached spool data (%s).", type(exc).__name__)


def _collect_session_payload(
    session_id: str,
    *,
    include_photos: bool = True,
    require_stl: bool = True,
    mesh_source: str = "auto",
) -> Dict[str, Any]:
    safe_sid = _safe_id(session_id, "session_id")
    try:
        sdir = ensure_within_dir(SCANS_DIR, SCANS_DIR / safe_sid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid session_id") from exc

    meta_path = sdir / "session.json"
    if not meta_path.is_file():
        raise HTTPException(status_code=404, detail="Session not found")

    data = json.loads(meta_path.read_text(encoding="utf-8"))
    out_dir = sdir / "output"
    cad_rb = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else {}
    cad_rb_failed = (
        not cad_rb["promoted"]
        if "promoted" in cad_rb
        else str((cad_rb.get("deviation") or {}).get("grade") or cad_rb.get("grade") or "").upper() == "FAIL"
    )
    scan_only = str(mesh_source or "auto").strip().lower() == "scan"
    model = pick_part_model(out_dir, include_cad=not scan_only and not cad_rb_failed)
    stl_path = ensure_within_dir(out_dir, model.path) if model else None

    stl_filename: Optional[str] = None
    stl_base64: Optional[str] = None
    if stl_path is None:
        if require_stl:
            raise HTTPException(
                status_code=400,
                detail="Session does not have an exported millimeter STL yet. Build a 3D model first.",
            )
    else:
        size = stl_path.stat().st_size
        if size > MAX_STL_EMBED_BYTES:
            raise HTTPException(status_code=413, detail="Exported STL exceeds extension payload limit (80 MB).")
        stl_filename = stl_path.name
        stl_base64 = base64.b64encode(stl_path.read_bytes()).decode("ascii")

    dims = model_dimensions(sdir, model.source if model else None, data)

    photos: List[Dict[str, str]] = []
    if include_photos:
        frames = [f for f in data.get("frames", []) if f.get("analysis", {}).get("verdict") != "reject"]
        ranked = sorted(
            frames,
            key=lambda f: (
                int(f.get("analysis", {}).get("quality_score", 0)),
                float(f.get("analysis", {}).get("quality", {}).get("sharpness_global", 0.0)),
            ),
            reverse=True,
        )[:MAX_REF_PHOTOS]
        thumbs_dir = sdir / "thumbs"
        for f in ranked:
            stem = Path(str(f.get("filename") or "")).stem
            tpath = thumbs_dir / f"{stem}.jpg"
            if tpath.is_file():
                try:
                    safe_t = ensure_within_dir(thumbs_dir, tpath)
                    photos.append({
                        "filename": safe_t.name,
                        "base64": base64.b64encode(safe_t.read_bytes()).decode("ascii"),
                    })
                except Exception:
                    continue

        # Also include any explicitly uploaded CAD reference photos
        ref_dir = sdir / "ref_photos"
        if ref_dir.is_dir() and len(photos) < MAX_REF_PHOTOS:
            for rpath in sorted(ref_dir.iterdir()):
                if len(photos) >= MAX_REF_PHOTOS:
                    break
                if rpath.is_file() and not rpath.is_symlink() and rpath.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                    try:
                        safe_r = ensure_within_dir(ref_dir, rpath)
                        if safe_r.stat().st_size <= 8 * 1024 * 1024:
                            photos.append({
                                "filename": safe_r.name,
                                "base64": base64.b64encode(safe_r.read_bytes()).decode("ascii"),
                            })
                    except Exception:
                        continue

    ap = data.get("auto_pipeline") if isinstance(data.get("auto_pipeline"), dict) else {}
    part_material = str(ap.get("material") or "PETG").strip() or "PETG"
    part_slot = str(ap.get("filament_slot") or "").strip()
    part_filament: Dict[str, Any] = {
        "material": part_material,
        "filament_slot": part_slot,
    }
    multi_material = ap.get("multi_material") if isinstance(ap.get("multi_material"), dict) else {}
    printer_context = _build_printer_context()
    if part_slot:
        try:
            from backend import printer_bridge

            matched_tray = next(
                (
                    t for t in printer_context["synced_filaments"]
                    if isinstance(t, dict) and str(t.get("slot_key") or "") == part_slot
                ),
                None,
            )
            if matched_tray is not None:
                part_filament.update({
                    "filament_name": str(matched_tray.get("filament_name") or part_material),
                    "filament_id": str(matched_tray.get("filament_id") or ""),
                    "color_hex": str(matched_tray.get("color_hex") or ""),
                    "color_name": str(matched_tray.get("color_name") or ""),
                    "slot_label": str(matched_tray.get("slot_label") or ""),
                    "label": printer_bridge.format_filament_label(matched_tray),
                })
        except Exception:
            pass

    return {
        "session_id": safe_sid,
        "session_name": data.get("name") or safe_sid,
        "stl_filename": stl_filename,
        "stl_source": model.source if model else None,
        "stl_base64": stl_base64,
        "dimensions_mm": dims,
        "calibrated": bool((data.get("metrology") or {}).get("calibrated", False)),
        "material": part_material,
        "filament_slot": part_slot,
        "part_filament": part_filament,
        "multi_material": {"support": str(multi_material.get("support") or "off")},
        "printer_context": printer_context,
        "reference_photos": photos,
    }


def _sanitize_artifacts_in(raw_items: List[Any]) -> List[Dict[str, Any]]:
    sanitized: List[Dict[str, Any]] = []
    total_bytes = 0
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_rel = str(item.get("relpath") or item.get("name") or "").strip()
        if not raw_rel:
            continue
        safe_rel = _safe_artifact_relpath(raw_rel)
        safe_name = Path(safe_rel).name
        b64_val = item.get("base64")
        decoded_len = 0
        if b64_val is not None:
            if not isinstance(b64_val, str):
                raise HTTPException(status_code=400, detail="Artifact base64 payload must be a string")
            try:
                decoded = base64.b64decode(b64_val, validate=True)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid base64 artifact '{safe_name}'") from exc
            decoded_len = len(decoded)
            total_bytes += decoded_len
            if total_bytes > MAX_PIPELINE_ARTIFACTS_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Forwarded pipeline artifacts exceed 80 MB payload limit.",
                )
        entry: Dict[str, Any] = {
            "name": safe_name,
            "relpath": safe_rel,
            "kind": str(item.get("kind") or "artifact"),
            "size_bytes": int(item.get("size_bytes") or decoded_len),
        }
        if b64_val is not None:
            entry["base64"] = b64_val
        if item.get("source_step_id"):
            entry["source_step_id"] = str(item["source_step_id"])
        if item.get("source_extension_id"):
            entry["source_extension_id"] = str(item["source_extension_id"])
        sanitized.append(entry)
    return sanitized


_PROJECT_JOBS_LOCK = threading.Lock()


def _project_jobs_path(session_id: str) -> Path:
    return ensure_within_dir(SCANS_DIR, SCANS_DIR / _safe_id(session_id, "session_id")) / "extension_jobs.json"


def _project_job_ids(session_id: str, ext_id: str) -> List[str]:
    """Extensions keep their own job lists; Studio records which jobs each project started."""
    try:
        ids = json.loads(_project_jobs_path(session_id).read_text(encoding="utf-8")).get(ext_id)
    except (OSError, ValueError, AttributeError):
        return []
    return [str(x) for x in ids] if isinstance(ids, list) else []


def _session_id_for_job(ext_id: str, job_id: str) -> str:
    """Return the session_id that started this extension job, or empty string."""
    for path in SCANS_DIR.glob("*/extension_jobs.json"):
        if job_id in _project_job_ids(path.parent.name, ext_id):
            return path.parent.name
    return ""


def _project_name_for_job(ext_id: str, job_id: str) -> str:
    """Name of the project that started this extension job."""
    sid = _session_id_for_job(ext_id, job_id)
    return project_name(SCANS_DIR / sid) if sid else ""


_SESSION_EXT_JOBS: Dict[str, List[Dict[str, Any]]] = {}
_EXT_PAUSED_STATUSES = frozenset({"waiting_input", "awaiting_input", "needs_input"})
_EXT_FAILED_STATUSES = frozenset({"failed", "error", "cancelled", "timeout"})


def get_session_extension_jobs(session_id: str) -> List[Dict[str, Any]]:
    """Return tracked standalone extension jobs for `session_id` (non-blocking in-memory snapshot)."""
    return [dict(item) for item in _SESSION_EXT_JOBS.get(str(session_id or ""), ())]


def _track_extension_job_state(
    session_id: str,
    ext_id: str,
    job_id: str,
    *,
    status: str,
    message: str = "",
    extension_name: Optional[str] = None,
) -> None:
    if not session_id or not ext_id or not job_id:
        return
    bucket = _SESSION_EXT_JOBS.setdefault(session_id, [])
    rec = {
        "extension_id": ext_id,
        "extension_name": extension_name or ext_id,
        "job_id": job_id,
        "status": str(status or "queued").strip().lower(),
        "message": str(message or "")[:400],
    }
    for idx, existing in enumerate(bucket):
        if existing.get("extension_id") == ext_id and existing.get("job_id") == job_id:
            bucket[idx] = rec
            return
    bucket.append(rec)
    if len(bucket) > 30:
        del bucket[:-30]


async def _emit_extension_blackboard_event(
    session_id: str,
    *,
    ext_id: str,
    ext_name: str,
    job_id: str,
    status: str,
    message: str = "",
    open_questions: Optional[List[str]] = None,
    artifacts: Optional[List[Dict[str, Any]]] = None,
) -> None:
    if not session_id or not job_id:
        return
    st_low = str(status or "queued").strip().lower()
    _track_extension_job_state(
        session_id,
        ext_id,
        job_id,
        status=st_low,
        message=message,
        extension_name=ext_name,
    )
    try:
        from backend import chat_stream
    except Exception:
        return

    if st_low in _EXT_PAUSED_STATUSES:
        q_detail = message or ("; ".join(open_questions or []) if open_questions else f"{ext_name} needs your input.")
        gate_id = f"ext:{ext_id}:{job_id}"
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"gate:{gate_id}",
                "source": "extension",
                "run_id": job_id,
                "sender": ext_name,
                "type": "gate",
                "stage": "waiting_input",
                "status": "pending",
                "text": q_detail,
                "tone": "warn",
                "gate": {
                    "gate_id": gate_id,
                    "gate_kind": "extension_gate",
                    "status": "pending",
                    "blocking": True,
                    "title": f"{ext_name} needs your input",
                    "detail": q_detail,
                    "inspect_target": None,
                    "actions": [
                        {"id": "approve", "label": "Approve", "cls": "emerald"},
                        {"id": "reject", "label": "Reject", "cls": "ghost"},
                    ],
                    "meta": {"extension_id": ext_id, "job_id": job_id},
                },
            },
            broadcast=True,
        )
        return

    is_fail = st_low in _EXT_FAILED_STATUSES
    is_done = st_low in ("completed", "done", "succeeded", "ok")
    await chat_stream.record_session_chat_event(
        session_id,
        {
            "id": f"ext_job:{ext_id}:{job_id}",
            "source": "extension",
            "run_id": job_id,
            "sender": ext_name,
            "type": "tool_call",
            "stage": st_low,
            "status": "error" if is_fail else ("ok" if is_done else "running"),
            "ok": False if is_fail else (True if is_done else None),
            "tool": ext_id,
            "args_summary": ext_name,
            "result_summary": message or f"Status: {st_low}",
            "artifacts": artifacts or [],
            "text": message or f"{ext_name}: {st_low}",
            "tone": "error" if is_fail else ("ok" if is_done else "info"),
        },
        broadcast=True,
    )


def _remember_project_job(session_id: str, ext_id: str, job_id: str) -> None:
    path = _project_jobs_path(session_id)
    with _PROJECT_JOBS_LOCK:
        if not path.parent.is_dir():
            return
        try:
            jobs = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            jobs = {}
        jobs[ext_id] = [*(x for x in jobs.get(ext_id, []) if x != job_id), job_id][-200:]
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(jobs), encoding="utf-8")
        tmp.replace(path)


async def dispatch_extension_run(ext_id: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Dispatch a run payload to a live extension (shared by REST route & multi-step pipelines)."""
    payload = payload or {}
    ext = await _resolve_live_extension(ext_id)
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    include_photos = bool(payload.get("include_photos", True))
    include_session_stl = bool(payload.get("include_session_stl", True))

    promoted_b64 = payload.get("stl_base64") or payload.get("model_base64")
    promoted_name_raw = str(payload.get("stl_filename") or payload.get("filename") or "").strip()
    has_promoted_mesh = bool(promoted_b64)

    outbound: Dict[str, Any] = {"fields": dict(fields)}
    session_id = str(payload.get("session_id") or "").strip()
    mesh_source = str(payload.get("mesh_source") or "auto").strip().lower()
    if session_id:
        from backend.checkpoints import (
            CHECKPOINT_SPEC_BY_ID,
            CheckpointRequiredError,
            build_checkpoint_blocked_payload,
            has_stage_output,
            is_checkpoint_blocking,
        )

        sdir_chk = ensure_within_dir(SCANS_DIR, SCANS_DIR / _safe_id(session_id, "session_id"))
        meta_chk = ensure_within_dir(sdir_chk, sdir_chk / "session.json")
        if meta_chk.is_file() and not meta_chk.is_symlink():
            sdata_chk = json.loads(meta_chk.read_text(encoding="utf-8"))
            gate_to_block: Optional[str] = None
            if is_checkpoint_blocking(sdata_chk, "cad_approval"):
                gate_to_block = "cad_approval"
            elif not has_stage_output(sdata_chk, "cad_approval") and is_checkpoint_blocking(
                sdata_chk, "mesh_approval"
            ):
                gate_to_block = "mesh_approval"
            if gate_to_block is not None:
                from backend import server as _server

                reason = CHECKPOINT_SPEC_BY_ID[gate_to_block]["default_block_reason"]
                await _server._pause_at_checkpoint(
                    session_id,
                    gate_to_block,
                    reason=reason,
                    pending_action={
                        "kind": "extension_run",
                        "extension_id": ext["id"],
                        "payload": dict(payload),
                        "label": f"Run extension: {ext.get('name') or ext['id']}",
                    },
                    notify=False,
                )
                raise CheckpointRequiredError(
                    build_checkpoint_blocked_payload(sdata_chk, gate_to_block, reason=reason)
                )

        if ext["id"] in _PRINTER_AWARE_EXTENSIONS:
            await _refresh_printer_cache()
        session_bundle = await asyncio.to_thread(
            _collect_session_payload,
            session_id,
            include_photos=include_photos,
            require_stl=(include_session_stl and not has_promoted_mesh),
            mesh_source=mesh_source,
        )
        if not include_session_stl and not has_promoted_mesh:
            session_bundle["stl_filename"] = None
            session_bundle["stl_base64"] = None
        outbound.update(session_bundle)
        if outbound.get("stl_filename"):
            outbound["stl_filename"] = with_part_name(str(outbound["stl_filename"]), outbound.get("session_name"))

        # Inherit the part's single global filament selector into extension fields
        # unless the caller or an upstream mapping supplied an explicit override.
        pf = session_bundle.get("part_filament") if isinstance(session_bundle.get("part_filament"), dict) else {}
        part_mat = str(pf.get("material") or "").strip()
        part_slot = str(pf.get("filament_slot") or "").strip()
        out_fields = outbound["fields"]
        cur_mat = out_fields.get("material")
        if part_mat and (cur_mat is None or str(cur_mat).strip() in ("", "inherit_part")):
            out_fields["material"] = part_mat
        cur_slot = str(out_fields.get("filament_slot") or "").strip()
        if part_slot and cur_slot in ("", "inherit_part", "printer_default", "auto_match"):
            out_fields["filament_slot"] = part_slot
        # Likewise the pre-flight support material when there is one, unless this run names its own.
        support = session_bundle["multi_material"]["support"]
        if support != "off" and str(out_fields.get("support_material") or "").strip() in ("", "inherit_part"):
            out_fields["support_material"] = support

    if has_promoted_mesh:
        if not isinstance(promoted_b64, str):
            raise HTTPException(status_code=400, detail="Promoted mesh payload must be a base64 string")
        try:
            decoded_mesh = base64.b64decode(promoted_b64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 promoted mesh payload") from exc
        if len(decoded_mesh) > MAX_STL_EMBED_BYTES:
            raise HTTPException(status_code=413, detail="Promoted mesh exceeds extension payload limit (80 MB).")
        safe_mesh_name = (
            _safe_artifact_relpath(Path(promoted_name_raw).name) if promoted_name_raw else "upstream_model.stl"
        )
        outbound["stl_filename"] = Path(safe_mesh_name).name
        outbound["stl_base64"] = promoted_b64
        outbound["model_base64"] = promoted_b64

    if isinstance(payload.get("upstream"), dict) and payload["upstream"]:
        outbound["upstream"] = payload["upstream"]

    if isinstance(payload.get("artifacts_in"), list) and payload["artifacts_in"]:
        outbound["artifacts_in"] = _sanitize_artifacts_in(payload["artifacts_in"])

    if payload.get("dimensions_mm") is not None and outbound.get("dimensions_mm") is None:
        outbound["dimensions_mm"] = payload.get("dimensions_mm")

    # Studio-hosted AI Advisor Proxy: mint scoped loopback-only token (never leak raw API keys)
    raw_agent_mode = str(fields.get("agent_mode") or "").strip().lower()
    if not raw_agent_mode and fields.get("use_agent") is True:
        raw_agent_mode = "inherit_studio"
    if (
        raw_agent_mode in ("inherit_studio", "custom_override")
        and extensions_advisor.is_loopback_url(str(ext["url"]))
    ):
        grant = extensions_advisor.mint_advisor_token(
            ext_id=ext["id"],
            agent_mode=raw_agent_mode,
            provider_override=str(fields.get("ai_provider") or "").strip(),
            model_override=str(fields.get("ai_model") or "").strip(),
        )
        if grant is not None:
            outbound["studio_advisor"] = grant

    # Studio-hosted Printer Dispatch Relay: avoids macOS NECP blocking bare LaunchAgent Python on LAN sockets
    if ext["id"] == "bambu-studio" and extensions_advisor.is_loopback_url(str(ext["url"])):
        outbound["studio_printer_bridge"] = extensions_advisor.mint_printer_dispatch_token(
            ext["id"], session_id=session_id
        )

    def _format_exc(exc: Exception) -> str:
        msg = str(exc).strip()
        return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{ext['url']}/run", json=outbound)
            if resp.status_code >= 400:
                raise HTTPException(
                    status_code=502,
                    detail=f"Extension returned HTTP {resp.status_code}: {resp.text[:240]}",
                )
            res = resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Extension request failed ({_format_exc(exc)})") from exc

    if session_id and res.get("job_id"):
        await asyncio.to_thread(_remember_project_job, session_id, ext["id"], str(res["job_id"]))
        if not payload.get("upstream") and not payload.get("_from_pipeline"):
            await _emit_extension_blackboard_event(
                session_id,
                ext_id=ext["id"],
                ext_name=str(ext.get("name") or ext["id"]),
                job_id=str(res["job_id"]),
                status=str(res.get("status") or "queued"),
                message=str(res.get("message") or f"Started {ext.get('name') or ext['id']}"),
                open_questions=res.get("open_questions") if isinstance(res.get("open_questions"), list) else None,
            )

    return {
        "ok": bool(res.get("ok", True)),
        "extension_id": ext["id"],
        "job_id": res.get("job_id"),
        "status": res.get("status") or "queued",
        "message": res.get("message") or "",
        "result": res,
    }


async def fetch_extension_job_detail(ext_id: str, job_id: str) -> Dict[str, Any]:
    """Fetch and normalize job details + artifact proxy URLs from a live extension."""
    ext = await _resolve_live_extension(ext_id)
    clean_job = _safe_id(job_id, "job_id")
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(f"{ext['url']}/jobs/{urllib.parse.quote(clean_job)}")
            if resp.status_code == 404:
                raise HTTPException(status_code=404, detail="Extension job not found")
            resp.raise_for_status()
            detail = resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        msg = str(exc).strip()
        err_desc = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
        raise HTTPException(status_code=502, detail=f"Extension job detail failed ({err_desc})") from exc

    artifacts = []
    for art in detail.get("artifacts") or []:
        if not isinstance(art, dict):
            continue
        rel = str(art.get("relpath") or art.get("name") or "").strip()
        if not rel:
            continue
        try:
            safe_rel = _safe_artifact_relpath(rel)
        except HTTPException:
            continue
        artifacts.append({
            **art,
            "relpath": safe_rel,
            "proxy_url": f"/api/extensions/{ext['id']}/jobs/{clean_job}/artifacts/{urllib.parse.quote(safe_rel, safe='/')}",
        })
    detail["extension_id"] = ext["id"]
    detail["artifacts"] = artifacts
    job_sid = await asyncio.to_thread(_session_id_for_job, ext["id"], clean_job)
    if job_sid:
        await _emit_extension_blackboard_event(
            job_sid,
            ext_id=ext["id"],
            ext_name=str(ext.get("name") or ext["id"]),
            job_id=clean_job,
            status=str(detail.get("status") or "running"),
            message=str(detail.get("message") or detail.get("error") or ""),
            open_questions=detail.get("open_questions") if isinstance(detail.get("open_questions"), list) else None,
            artifacts=artifacts,
        )
    return detail


async def fetch_extension_job_artifact(
    ext_id: str,
    job_id: str,
    name: str,
    *,
    max_bytes: int = MAX_PIPELINE_ARTIFACTS_BYTES,
) -> tuple[bytes, str, str]:
    """Fetch artifact bytes, safe content-type, and safe filename from a live extension."""
    ext = await _resolve_live_extension(ext_id)
    clean_job = _safe_id(job_id, "job_id")
    safe_rel = _safe_artifact_relpath(name)
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{ext['url']}/jobs/{urllib.parse.quote(clean_job)}/artifacts/{urllib.parse.quote(safe_rel, safe='/')}"
            )
            if resp.status_code == 404:
                raise HTTPException(status_code=404, detail="Artifact not found")
            resp.raise_for_status()
            if len(resp.content) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="Extension artifact exceeds 80 MB pipeline payload limit.",
                )
            raw_ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            safe_ct = raw_ct if raw_ct in SAFE_ARTIFACT_CONTENT_TYPES else "application/octet-stream"
            safe_name = "".join(
                ch for ch in Path(safe_rel).name if ch.isalnum() or ch in ("-", "_", ".")
            ).lstrip(".") or "artifact.bin"
            return resp.content, safe_ct, safe_name
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Extension artifact fetch failed: {exc}") from exc


async def reply_extension_job(
    ext_id: str,
    job_id: str,
    message: str = "",
    *,
    decision: Optional[str] = None,
) -> Dict[str, Any]:
    """Send a reply message or structured decision ('approve'|'reject') to an interactive extension job."""
    ext = await _resolve_live_extension(ext_id)
    clean_job = _safe_id(job_id, "job_id")
    clean_msg = str(message or "").strip()
    clean_dec = str(decision or "").strip().lower() or None
    if clean_dec and clean_dec not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="decision must be 'approve' or 'reject'")
    if not clean_msg and not clean_dec:
        raise HTTPException(status_code=400, detail="message or decision must not be empty")
    body: Dict[str, Any] = {}
    if clean_msg:
        body["message"] = clean_msg
    if clean_dec:
        body["decision"] = clean_dec
    if extensions_advisor.is_loopback_url(str(ext["url"])):
        if ext["id"] == "bambu-studio":
            job_sid = await asyncio.to_thread(_session_id_for_job, ext["id"], clean_job)
            body["studio_printer_bridge"] = extensions_advisor.mint_printer_dispatch_token(
                ext["id"], session_id=job_sid
            )
        elif clean_msg and ext["id"] in _PRINTER_AWARE_EXTENSIONS:
            await _refresh_printer_cache()
            body["printer_context"] = await asyncio.to_thread(_build_printer_context)
            try:
                adv_grant = extensions_advisor.mint_advisor_token(
                    ext_id=ext["id"],
                    agent_mode="inherit_studio",
                )
                if adv_grant is not None:
                    body["studio_advisor"] = adv_grant
            except Exception:
                pass
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                f"{ext['url']}/jobs/{urllib.parse.quote(clean_job)}/reply",
                json=body,
            )
            if resp.status_code >= 400:
                raise HTTPException(
                    status_code=502,
                    detail=f"Extension reply failed ({resp.status_code}): {resp.text[:200]}",
                )
            res = resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        msg = str(exc).strip()
        err_desc = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
        raise HTTPException(status_code=502, detail=f"Extension reply error ({err_desc})") from exc

    job_sid = await asyncio.to_thread(_session_id_for_job, ext["id"], clean_job)
    if job_sid:
        try:
            from backend import chat_stream

            await chat_stream.resolve_session_gate(
                job_sid,
                f"ext:{ext['id']}:{clean_job}",
                action_id=clean_dec or "reply",
                resolved_label=(
                    "Approved" if clean_dec == "approve" else ("Rejected" if clean_dec == "reject" else "Replied")
                ),
            )
            _track_extension_job_state(
                job_sid,
                ext["id"],
                clean_job,
                status=str(res.get("status") or "running"),
                message=str(res.get("message") or clean_msg),
                extension_name=str(ext.get("name") or ext["id"]),
            )
        except Exception:
            pass

    return {
        "ok": True,
        "extension_id": ext["id"],
        "job_id": clean_job,
        "message_sent": clean_msg,
        "result": res,
    }


@router.get("")
async def api_list_extensions() -> Dict[str, Any]:
    return {
        "extensions": await discover_extensions(),
        "studio_agent": extensions_advisor.get_studio_agent_summary(),
    }


@router.get("/store")
async def api_extension_store_catalog() -> Dict[str, Any]:
    return await build_store_catalog_payload()


@router.post("/store/install")
async def api_extension_store_install(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    return await install_store_extension(payload)


@router.post("/store/sync")
async def api_extension_store_sync() -> Dict[str, Any]:
    return await sync_remote_store_catalog()


@router.post("/store/settings")
async def api_extension_store_settings(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    return await update_store_settings(payload)


@router.post("/internal/agent-advise")
async def api_extension_internal_agent_advise(
    request: Request,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost") or any(
        h in request.headers for h in _PROXY_HEADERS
    ):
        raise HTTPException(
            status_code=403,
            detail="Extension advisor proxy accepts direct loopback requests only.",
        )
    tok = request.headers.get(extensions_advisor.ADVISOR_TOKEN_HEADER) or ""
    grant = extensions_advisor.consume_advisor_token(tok)
    return await extensions_advisor.run_extension_advisor_prompt(grant, payload)


@router.post("/internal/printer-dispatch")
async def api_extension_internal_printer_dispatch(
    request: Request,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Execute LAN printer status probe, slice, and upload inside TCC-authorized Studio."""
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost") or any(
        h in request.headers for h in _PROXY_HEADERS
    ):
        raise HTTPException(
            status_code=403,
            detail="Extension printer-dispatch relay accepts direct loopback requests only.",
        )
    tok = request.headers.get(extensions_advisor.PRINTER_TOKEN_HEADER) or ""
    grant = extensions_advisor.consume_printer_dispatch_token(tok)
    grant_sid = str(grant.get("session_id") or "").strip()

    raw_b64 = str(payload.get("model_base64") or "").strip()
    if not raw_b64:
        raise HTTPException(status_code=400, detail="model_base64 is required.")
    if len(raw_b64) > 4 * (MAX_STL_EMBED_BYTES // 3 + 2):
        raise HTTPException(status_code=413, detail="Model exceeds extension payload limit (80 MB).")
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 model payload.") from exc
    if len(raw_bytes) > MAX_STL_EMBED_BYTES:
        raise HTTPException(status_code=413, detail="Model exceeds extension payload limit (80 MB).")

    raw_name = Path(str(payload.get("model_filename") or "part.stl").replace("\\", "/")).name
    safe_name = "".join(ch for ch in raw_name if ch.isalnum() or ch in ("-", "_", ".")).lstrip(".") or "part.stl"
    if not safe_name.lower().endswith((".stl", ".3mf")):
        raise HTTPException(status_code=400, detail="model_filename must end with .stl or .3mf.")

    profile = payload.get("profile") if isinstance(payload.get("profile"), dict) else {}
    start_print = bool(payload.get("start_print", False))

    from backend import printer_bridge as pb

    conn = pb.get_active_connection_raw()
    if conn is None:
        return {
            "ok": False,
            "waiting_input": True,
            "uploaded": False,
            "print_started": False,
            "printer_name": None,
            "message": "No connected LAN printer configured in Rig & Defaults → Printers. Add your printer, then reply 'approve'.",
        }

    printer_name = str(conn.get("name") or conn.get("id") or "LAN Printer")
    if grant_sid:
        from backend.checkpoints import is_checkpoint_blocking as _is_chk_blocking

        try:
            sdir_chk = ensure_within_dir(SCANS_DIR, SCANS_DIR / _safe_id(grant_sid, "session_id"))
            meta_chk = ensure_within_dir(sdir_chk, sdir_chk / "session.json")
            if meta_chk.is_file() and not meta_chk.is_symlink():
                sdata_chk = json.loads(meta_chk.read_text(encoding="utf-8"))
                if _is_chk_blocking(sdata_chk, "print_approval"):
                    from backend import server as _server

                    await _server._pause_at_checkpoint(
                        grant_sid,
                        "print_approval",
                        reason="Human approval for Print Dispatch is required before sending to the 3D printer.",
                        notify=True,
                    )
                    return {
                        "ok": False,
                        "waiting_input": True,
                        "checkpoint_required": True,
                        "checkpoint": "print_approval",
                        "uploaded": False,
                        "print_started": False,
                        "printer_name": printer_name,
                        "message": (
                            "Human approval for Print Dispatch is required. "
                            "Approve the Print Dispatch checkpoint in OrbitScan Studio, then reply 'approve'."
                        ),
                    }
        except HTTPException:
            pass
    planned_material = str(profile.get("material") or "PETG")
    req_slot = str(profile.get("filament_slot") or "printer_default").strip() or "printer_default"
    fil_sel = pb.resolve_filament_selection(conn, slot_key=req_slot, material=planned_material)

    if start_print and fil_sel.get("material_mismatch") and not profile.get("ignore_filament_mismatch"):
        sel_lbl = str(fil_sel.get("label") or fil_sel.get("slot_key") or "selected spool")
        tray_mat = str(fil_sel.get("material") or "unknown")
        return {
            "ok": False,
            "waiting_input": True,
            "uploaded": False,
            "print_started": False,
            "printer_name": printer_name,
            "filament_slot": fil_sel.get("slot_key") or req_slot,
            "selected_filament": sel_lbl,
            "ams_slot": fil_sel.get("ams_slot"),
            "filament_id": fil_sel.get("filament_id") or "",
            "message": (
                f"Selected spool '{sel_lbl}' ({tray_mat}) does not match planned material '{planned_material}'. "
                "Switch slots or reply 'approve' to print anyway."
            ),
        }

    if start_print and req_slot == "auto_match" and fil_sel.get("auto_match_missed") and not profile.get("ignore_filament_mismatch"):
        return {
            "ok": False,
            "waiting_input": True,
            "uploaded": False,
            "print_started": False,
            "printer_name": printer_name,
            "filament_slot": "auto_match",
            "selected_filament": "",
            "ams_slot": fil_sel.get("ams_slot"),
            "filament_id": "",
            "message": (
                f"No synced loaded spool matched '{planned_material}' on '{printer_name}'. "
                "Sync filaments or load a matching spool, or reply 'approve' to use the printer default slot."
            ),
        }

    eff_conn = dict(conn)
    eff_conn["use_ams"] = bool(fil_sel["use_ams"])
    eff_conn["ams_slot"] = int(fil_sel["ams_slot"])
    eff_conn["_resolved_filament"] = fil_sel
    if profile.get("layer_height_mm"):
        eff_conn["layer_height_mm"] = str(profile["layer_height_mm"])
    if profile.get("nozzle_mm") not in (None, ""):
        eff_conn["nozzle_mm"] = str(profile["nozzle_mm"])
    eff_material = planned_material
    if fil_sel.get("matched") and fil_sel.get("material"):
        eff_conn["material_override"] = "match_project"
        eff_material = str(fil_sel["material"])
    elif profile.get("material"):
        eff_conn["material_override"] = str(profile["material"]).lower()

    if start_print:
        status = await pb.probe_printer_status(eff_conn, timeout_s=8.0)
        if not status.get("connected") or not status.get("printer_idle"):
            state_lbl = status.get("state") or "offline/busy"
            err_detail = str(status.get("error") or "").strip()
            err_suffix = f": {err_detail}" if err_detail else ""
            return {
                "ok": False,
                "waiting_input": True,
                "uploaded": False,
                "print_started": False,
                "printer_name": printer_name,
                "filament_slot": fil_sel.get("slot_key") or req_slot,
                "selected_filament": fil_sel.get("label") or "",
                "ams_slot": fil_sel.get("ams_slot"),
                "filament_id": fil_sel.get("filament_id") or "",
                "message": (
                    f"Printer '{printer_name}' is not verified idle ({state_lbl}{err_suffix}). "
                    "Clear/ready the printer, then reply 'approve'."
                ),
            }

    with tempfile.TemporaryDirectory(prefix="orbitscan_ext_print_") as td:
        work_dir = Path(td)
        model_path = work_dir / safe_name
        model_path.write_bytes(raw_bytes)
        file_to_send = model_path
        slice_summary: Dict[str, Any] = {}
        if not safe_name.lower().endswith(".gcode.3mf"):
            slice_res = await pb.slice_model_for_printer(
                model_path,
                work_dir / "_sliced",
                eff_conn,
                session_material=eff_material,
            )
            if isinstance(slice_res.get("slice_summary"), dict):
                slice_summary = dict(slice_res["slice_summary"])
            if slice_res.get("sliced") and slice_res.get("output_path"):
                file_to_send = Path(str(slice_res["output_path"]))
            elif start_print:
                reason = str(slice_res.get("fallback_reason") or "Local slicer CLI unavailable.")
                return {
                    "ok": False,
                    "waiting_input": True,
                    "uploaded": False,
                    "print_started": False,
                    "printer_name": printer_name,
                    "filament_slot": fil_sel.get("slot_key") or req_slot,
                    "selected_filament": fil_sel.get("label") or "",
                    "ams_slot": fil_sel.get("ams_slot"),
                    "filament_id": fil_sel.get("filament_id") or "",
                    "message": (
                        f"Cannot auto-print unsliced mesh ({reason}). "
                        "Slice manually or reply 'approve' to retry."
                    ),
                }
        upload_res = await pb.upload_to_printer(eff_conn, file_to_send, start_print=start_print)
        out_resp: Dict[str, Any] = {
            "ok": True,
            "waiting_input": False,
            "uploaded": True,
            "print_started": bool(upload_res.get("print_started", False)),
            "printer_name": printer_name,
            "remote_filename": upload_res.get("remote_filename"),
            "filament_slot": fil_sel.get("slot_key") or req_slot,
            "selected_filament": fil_sel.get("label") or "",
            "ams_slot": fil_sel.get("ams_slot"),
            "filament_id": fil_sel.get("filament_id") or "",
            "message": str(upload_res.get("message") or f"Dispatched to {printer_name}."),
        }
        if upload_res.get("start_blocked_reason"):
            out_resp["start_blocked_reason"] = str(upload_res["start_blocked_reason"])
        if slice_summary:
            out_resp["slice_summary"] = slice_summary
        return out_resp


@router.delete("/store/{ext_id}")
async def api_extension_store_remove(ext_id: str) -> Dict[str, Any]:
    return await remove_store_extension(ext_id)


@router.post("/{ext_id}/run")
async def api_run_extension(ext_id: str, payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    return await dispatch_extension_run(ext_id, payload)


@router.get("/{ext_id}/jobs")
async def api_extension_jobs(ext_id: str, session_id: Optional[str] = None) -> Dict[str, Any]:
    """`session_id` limits the list to jobs started from one project."""
    ext = await _resolve_live_extension(ext_id)
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(f"{ext['url']}/jobs")
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Extension jobs fetch failed: {exc}") from exc
    jobs = data.get("jobs", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if session_id is not None:
        mine = set(_project_job_ids(session_id, ext["id"]))
        jobs = [j for j in jobs if isinstance(j, dict) and str(j.get("job_id") or "") in mine]
    return {"extension_id": ext["id"], "jobs": jobs}


@router.get("/{ext_id}/jobs/{job_id}")
async def api_extension_job_detail(ext_id: str, job_id: str) -> Dict[str, Any]:
    return await fetch_extension_job_detail(ext_id, job_id)


@router.post("/{ext_id}/jobs/{job_id}/reply")
async def api_extension_job_reply(
    ext_id: str,
    job_id: str,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    return await reply_extension_job(
        ext_id,
        job_id,
        str(payload.get("message") or ""),
        decision=str(payload.get("decision") or "").strip() or None,
    )


@router.get("/{ext_id}/jobs/{job_id}/artifacts/{name:path}")
async def api_extension_job_artifact(
    ext_id: str,
    job_id: str,
    name: str,
    inline: Optional[str] = None,
) -> Response:
    content, safe_ct, safe_name = await fetch_extension_job_artifact(ext_id, job_id, name)
    want_inline = parse_inline_query_param(inline)
    return safe_inline_artifact_response(
        content,
        safe_name,
        inline=want_inline,
        default_media_type=safe_ct,
        part_name="" if want_inline else await asyncio.to_thread(_project_name_for_job, ext_id, job_id),
    )
