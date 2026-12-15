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
MAX_PIPELINE_ARTIFACTS_BYTES = 80 * 1024 * 1024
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
    stl_path: Optional[Path] = None
    stl_source: Optional[str] = None
    candidates = (
        (
            ("print_ready_cad_mm.stl", "cad_cleanup"),
            ("stitched_full_360_mm.stl", "dual_pass_stitch"),
            ("calibrated_part_mm.stl", "metrology"),
        )
        if str(mesh_source or "auto").strip().lower() == "scan"
        else (
            ("rebuilt_cad_mm.stl", "cad_rebuild"),
            ("print_ready_cad_mm.stl", "cad_cleanup"),
            ("stitched_full_360_mm.stl", "dual_pass_stitch"),
            ("calibrated_part_mm.stl", "metrology"),
        )
    )
    base_cal = out_dir / "calibrated_part_mm.stl"
    base_mtime_ns = base_cal.stat().st_mtime_ns if base_cal.is_file() else 0
    stitch_p = out_dir / "stitched_full_360_mm.stl"
    stitch_mtime_ns = stitch_p.stat().st_mtime_ns if stitch_p.is_file() else 0
    cad_rb = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else {}
    cad_rb_failed = bool(
        cad_rb.get("promoted") is False
        or str((cad_rb.get("deviation") or {}).get("grade") or cad_rb.get("grade") or "").upper() == "FAIL"
    )
    for fname, src in candidates:
        if fname == "rebuilt_cad_mm.stl" and cad_rb_failed:
            continue
        cand = out_dir / fname
        if cand.is_file():
            if fname != "calibrated_part_mm.stl" and base_mtime_ns > 0 and cand.stat().st_mtime_ns < base_mtime_ns:
                continue
            if fname == "print_ready_cad_mm.stl" and stitch_mtime_ns > 0 and cand.stat().st_mtime_ns < stitch_mtime_ns:
                continue
            stl_path = ensure_within_dir(out_dir, cand)
            stl_source = src
            break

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

    return {
        "session_id": safe_sid,
        "session_name": data.get("name") or safe_sid,
        "stl_filename": stl_filename,
        "stl_source": stl_source,
        "stl_base64": stl_base64,
        "dimensions_mm": dims,
        "calibrated": bool((data.get("metrology") or {}).get("calibrated", False)),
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
        raise HTTPException(status_code=502, detail=f"Extension job detail failed: {exc}") from exc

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
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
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
        raise HTTPException(status_code=502, detail=f"Extension reply error: {exc}") from exc

    return {
        "ok": True,
        "extension_id": ext["id"],
        "job_id": clean_job,
        "message_sent": clean_msg,
        "result": res,
    }


@router.get("")
async def api_list_extensions() -> Dict[str, Any]:
    return {"extensions": await discover_extensions()}


@router.post("/{ext_id}/run")
async def api_run_extension(ext_id: str, payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    return await dispatch_extension_run(ext_id, payload)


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
async def api_extension_job_artifact(ext_id: str, job_id: str, name: str) -> Response:
    content, safe_ct, safe_name = await fetch_extension_job_artifact(ext_id, job_id, name)
    return Response(
        content=content,
        media_type=safe_ct,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )
