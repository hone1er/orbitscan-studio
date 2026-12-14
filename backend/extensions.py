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
import json
import os
from pathlib import Path
import urllib.parse
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import Response
import httpx

from backend.security import ensure_within_dir, validate_outbound_url

ROOT_DIR = Path(__file__).resolve().parent.parent
SCANS_DIR = ROOT_DIR / "scans"
EXTENSIONS_DIR = ROOT_DIR / "extensions"

MAX_EXTENSIONS = 16
MAX_REF_PHOTOS = 4
MAX_STL_EMBED_BYTES = 80 * 1024 * 1024
SAFE_ARTIFACT_CONTENT_TYPES = frozenset({
    "model/stl",
    "application/octet-stream",
    "image/png",
    "image/jpeg",
    "application/pdf",
    "text/plain",
    "application/json",
})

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
    return {
        "id": ext_id,
        "name": str(raw.get("name") or ext_id),
        "version": str(raw.get("version") or "1.0.0"),
        "description": str(raw.get("description") or ""),
        "icon": str(raw.get("icon") or "🔌"),
        "url": url,
        "connected": connected,
        "standalone_url": str(raw.get("standalone_url") or url or "") or None,
        "supports_reply": bool(raw.get("supports_reply", False)),
        "fields": fields,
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
    """Discover all live HTTP extensions from ORBITSCAN_EXTENSION_URLS + local manifests."""
    configured_urls = _configured_extension_urls()
    by_id: Dict[str, Dict[str, Any]] = {}

    async with httpx.AsyncClient(timeout=3.0) as client:
        if configured_urls:
            live_results = await asyncio.gather(*(_probe_extension_url(client, u) for u in configured_urls))
            for url, info in zip(configured_urls, live_results, strict=True):
                if info is not None:
                    by_id[info["id"]] = info
                else:
                    # Report configured-but-offline extension cleanly so UI shows status
                    slug = "".join(ch for ch in url.split("://")[-1] if ch.isalnum() or ch in ("-", "_"))[:32] or "ext"
                    by_id[f"offline_{slug}"] = _normalize_manifest(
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

        # Merge local manifests from extensions/*/manifest.json (probe optional default url if not already connected)
        for loc in _load_local_manifests():
            ext_id = str(loc["id"]).strip().lower()
            if ext_id in by_id:
                continue
            loc_url = str(loc.get("url") or "").strip().rstrip("/") or None
            connected = False
            if loc_url:
                try:
                    valid_loc = validate_outbound_url(loc_url, allow_loopback=True).rstrip("/")
                    probed = await _probe_extension_url(client, valid_loc)
                    if probed is not None:
                        by_id[probed["id"]] = probed
                        continue
                except ValueError:
                    loc_url = None
            by_id[ext_id] = _normalize_manifest(loc, url=loc_url, connected=connected)

    return list(by_id.values())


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


def _collect_session_payload(session_id: str, *, include_photos: bool = True) -> Dict[str, Any]:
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
    stl_path: Optional[Path] = None
    stl_source: Optional[str] = None
    for fname, src in (
        ("print_ready_cad_mm.stl", "cad_cleanup"),
        ("stitched_full_360_mm.stl", "dual_pass_stitch"),
        ("calibrated_part_mm.stl", "metrology"),
    ):
        cand = out_dir / fname
        if cand.is_file():
            stl_path = ensure_within_dir(out_dir, cand)
            stl_source = src
            break

    if stl_path is None:
        raise HTTPException(
            status_code=400,
            detail="Session does not have an exported millimeter STL yet. Build a 3D model first.",
        )

    size = stl_path.stat().st_size
    if size > MAX_STL_EMBED_BYTES:
        raise HTTPException(status_code=413, detail="Exported STL exceeds extension payload limit (80 MB).")

    dims = None
    if stl_source and isinstance(data.get(stl_source), dict):
        dims = data[stl_source].get("dimensions_mm")
    if dims is None and isinstance(data.get("metrology"), dict):
        dims = data["metrology"].get("dimensions_mm")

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

    return {
        "session_id": safe_sid,
        "session_name": data.get("name") or safe_sid,
        "stl_filename": stl_path.name,
        "stl_base64": base64.b64encode(stl_path.read_bytes()).decode("ascii"),
        "dimensions_mm": dims,
        "calibrated": bool((data.get("metrology") or {}).get("calibrated", False)),
        "reference_photos": photos,
    }


@router.get("")
async def api_list_extensions() -> Dict[str, Any]:
    return {"extensions": await discover_extensions()}


@router.post("/{ext_id}/run")
async def api_run_extension(ext_id: str, payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    payload = payload or {}
    ext = await _resolve_live_extension(ext_id)
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    include_photos = bool(payload.get("include_photos", True))

    outbound: Dict[str, Any] = {"fields": fields}
    session_id = str(payload.get("session_id") or "").strip()
    if session_id:
        session_bundle = await asyncio.to_thread(
            _collect_session_payload,
            session_id,
            include_photos=include_photos,
        )
        outbound.update(session_bundle)

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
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
        raise HTTPException(status_code=502, detail=f"Extension request failed: {exc}") from exc

    return {
        "ok": bool(res.get("ok", True)),
        "extension_id": ext["id"],
        "job_id": res.get("job_id"),
        "status": res.get("status") or "queued",
        "message": res.get("message") or "",
        "result": res,
    }


@router.get("/{ext_id}/jobs")
async def api_extension_jobs(ext_id: str) -> Dict[str, Any]:
    ext = await _resolve_live_extension(ext_id)
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(f"{ext['url']}/jobs")
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Extension jobs fetch failed: {exc}") from exc
    jobs = data.get("jobs", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    return {"extension_id": ext["id"], "jobs": jobs}


@router.get("/{ext_id}/jobs/{job_id}")
async def api_extension_job_detail(ext_id: str, job_id: str) -> Dict[str, Any]:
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
        raise HTTPException(status_code=502, detail=f"Extension job detail failed: {exc}") from exc

    artifacts = []
    for art in detail.get("artifacts") or []:
        if not isinstance(art, dict):
            continue
        rel = str(art.get("relpath") or art.get("name") or "").strip()
        if not rel:
            continue
        artifacts.append({
            **art,
            "proxy_url": f"/api/extensions/{ext['id']}/jobs/{clean_job}/artifacts/{urllib.parse.quote(rel, safe='/')}",
        })
    detail["extension_id"] = ext["id"]
    detail["artifacts"] = artifacts
    return detail


@router.post("/{ext_id}/jobs/{job_id}/reply")
async def api_extension_job_reply(
    ext_id: str,
    job_id: str,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    ext = await _resolve_live_extension(ext_id)
    clean_job = _safe_id(job_id, "job_id")
    message = str(payload.get("message") or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="message must not be empty")
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                f"{ext['url']}/jobs/{urllib.parse.quote(clean_job)}/reply",
                json={"message": message},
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
        raise HTTPException(status_code=502, detail=f"Extension reply error: {exc}") from exc

    return {
        "ok": True,
        "extension_id": ext["id"],
        "job_id": clean_job,
        "message_sent": message,
        "result": res,
    }


@router.get("/{ext_id}/jobs/{job_id}/artifacts/{name:path}")
async def api_extension_job_artifact(ext_id: str, job_id: str, name: str) -> Response:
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
            raw_ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            safe_ct = raw_ct if raw_ct in SAFE_ARTIFACT_CONTENT_TYPES else "application/octet-stream"
            safe_name = "".join(
                ch for ch in Path(safe_rel).name if ch.isalnum() or ch in ("-", "_", ".")
            ).lstrip(".") or "artifact.bin"
            return Response(
                content=resp.content,
                media_type=safe_ct,
                headers={
                    "Content-Disposition": f'attachment; filename="{safe_name}"',
                    "Content-Security-Policy": "sandbox",
                    "X-Content-Type-Options": "nosniff",
                },
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Extension artifact fetch failed: {exc}") from exc
