# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 4A Geometry & Metrology FastAPI routes for OrbitScan Studio.

Provides:
- `POST /api/sessions/{session_id}/joint-reconstruct`
- `GET  /api/sessions/{session_id}/cad-deviation-mesh`
- `GET  /api/sessions/{session_id}/cad-deviation-mesh/geometry`
- `GET  /api/sessions/{session_id}/cad-deviation-mesh/values`
- `POST /api/sessions/{session_id}/rescale-caliper`
- `POST /api/sessions/{session_id}/rescale-caliper/undo`
"""

from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request, Response

from backend import joint_recon
from backend.mcp_mesh_tools import _CAD_VIEW_ALIGNMENT_VERSION, compute_cad_deviation_mesh
from backend.mesh_metrology import rescale_session_mesh_caliper, undo_caliper_rescale
from backend.mesh_preview import etag_matches_request
from backend.printer_profiles import check_part_fit
from backend.security import ensure_within_dir

router = APIRouter()

_DEVIATION_CACHE_INDEX = "_cad_deviation_mesh_cache.json"

_CTX: Dict[str, Any] = {}


def bind(
    *,
    get_scans_dir: Callable[[], Path],
    get_swift_engine_bin: Callable[[], Path],
    session_dir: Callable[[str], Path],
    load_session: Callable[[str], Dict[str, Any]],
    save_session: Callable[[str, Dict[str, Any]], None],
    session_lock: Callable[[str], Any],
    broadcast: Callable[[str, Dict[str, Any]], Awaitable[None]],
    resolve_cad_paths: Callable[..., Tuple[Optional[Path], Optional[Path]]],
    on_scan_changed: Optional[Callable[[str], Awaitable[None]]] = None,
) -> None:
    """Bind server session/storage callbacks so this APIRouter stays decoupled from `server.py`."""
    _CTX.update({
        "get_scans_dir": get_scans_dir,
        "get_swift_engine_bin": get_swift_engine_bin,
        "session_dir": session_dir,
        "load_session": load_session,
        "save_session": save_session,
        "session_lock": session_lock,
        "broadcast": broadcast,
        "resolve_cad_paths": resolve_cad_paths,
        "on_scan_changed": on_scan_changed,
    })


def _require_ctx(key: str) -> Any:
    val = _CTX.get(key)
    if val is None:
        raise RuntimeError(f"geometry_routes not bound: missing '{key}'")
    return val


def _reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise HTTPException(status_code=400, detail=f"Refusing symlink for {label}")


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise HTTPException(status_code=400, detail=f"Refusing symlink for {path.name}")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if tmp.is_symlink():
        tmp.unlink()
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    _write_bytes_atomic(path, json.dumps(payload, indent=2).encode("utf-8"))


def _resolve_expected_scale(
    sdir: Path,
    session_data: Dict[str, Any],
    cad_job_id: Optional[str] = None,
) -> float:
    """Resolve the requested CAD output scale factor (default 1.0) for scale-aware deviation overlays."""
    raw_jid = str(cad_job_id or "").strip()
    if raw_jid and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", raw_jid):
        jstate = sdir / "cad_job" / raw_jid / "job_state.json"
        if jstate.is_file() and not jstate.is_symlink():
            try:
                jd = json.loads(jstate.read_text(encoding="utf-8"))
                val = float(jd.get("output_scale") or 1.0)
                if math.isfinite(val) and 0.05 <= val <= 20.0:
                    return round(val, 6)
            except (OSError, ValueError, TypeError):
                pass
    rb = session_data.get("cad_rebuild")
    if isinstance(rb, dict):
        try:
            val = float(rb.get("output_scale") or 1.0)
            if math.isfinite(val) and 0.05 <= val <= 20.0:
                return round(val, 6)
        except (ValueError, TypeError):
            pass
    return 1.0


async def _get_or_build_deviation_bundle(
    session_id: str,
    cad_job_id: Optional[str] = None,
    scan_file: Optional[str] = None,
) -> Optional[Tuple[Dict[str, Any], bytes, bytes]]:
    """Compute or load the cached indexed deviation mesh + Float32 signed mm values."""
    scans_dir = Path(_require_ctx("get_scans_dir")())
    data = _require_ctx("load_session")(session_id)
    sdir = _require_ctx("session_dir")(session_id)
    resolve_kw: Dict[str, Any] = {"cad_job_id": cad_job_id, "cad_file": None}
    if scan_file is not None and str(scan_file).strip():
        resolve_kw["scan_file"] = scan_file
    scan_path, cad_path = _require_ctx("resolve_cad_paths")(sdir, data, **resolve_kw)
    if scan_path is None or cad_path is None or not scan_path.is_file() or not cad_path.is_file():
        return None
    _reject_symlink(scan_path, "scan STL")
    _reject_symlink(cad_path, "CAD STL")

    out_dir_raw = sdir / "output"
    _reject_symlink(out_dir_raw, "output directory")
    out_dir = ensure_within_dir(scans_dir, out_dir_raw)
    out_dir.mkdir(parents=True, exist_ok=True)
    index_path = ensure_within_dir(out_dir, out_dir / _DEVIATION_CACHE_INDEX)

    expected_scale = _resolve_expected_scale(sdir, data, cad_job_id=cad_job_id)
    scan_st = scan_path.stat()
    cad_st = cad_path.stat()
    scan_rel = scan_path.relative_to(sdir).as_posix()
    cad_rel = cad_path.relative_to(sdir).as_posix()
    cache_key = (
        f"v{_CAD_VIEW_ALIGNMENT_VERSION}|"
        f"{scan_rel}|{scan_st.st_mtime_ns}|{scan_st.st_size}|"
        f"{cad_rel}|{cad_st.st_mtime_ns}|{cad_st.st_size}|{expected_scale:.6f}"
    )

    entries: Dict[str, Any] = {}
    if index_path.is_file() and not index_path.is_symlink():
        try:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
                entries = raw["entries"]
        except (OSError, ValueError):
            entries = {}

    cached_meta = entries.get(cache_key)
    if (
        isinstance(cached_meta, dict)
        and isinstance(cached_meta.get("mesh_hash"), str)
        and cached_meta.get("alignment_version") == _CAD_VIEW_ALIGNMENT_VERSION
    ):
        mhash = cached_meta["mesh_hash"]
        geom_p = ensure_within_dir(out_dir, out_dir / f"_cad_deviation_mesh_cache.{mhash}.geom.bin")
        vals_p = ensure_within_dir(out_dir, out_dir / f"_cad_deviation_mesh_cache.{mhash}.vals.bin")
        if geom_p.is_file() and not geom_p.is_symlink() and vals_p.is_file() and not vals_p.is_symlink():
            return cached_meta, geom_p.read_bytes(), vals_p.read_bytes()

    if abs(expected_scale - 1.0) > 1e-4:
        meta, geom_bytes, vals_bytes = await asyncio.to_thread(
            compute_cad_deviation_mesh, str(scan_path), str(cad_path), expected_scale=expected_scale
        )
    else:
        meta, geom_bytes, vals_bytes = await asyncio.to_thread(
            compute_cad_deviation_mesh, str(scan_path), str(cad_path)
        )
    mhash = str(meta["mesh_hash"])
    geom_p = ensure_within_dir(out_dir, out_dir / f"_cad_deviation_mesh_cache.{mhash}.geom.bin")
    vals_p = ensure_within_dir(out_dir, out_dir / f"_cad_deviation_mesh_cache.{mhash}.vals.bin")
    try:
        _write_bytes_atomic(geom_p, geom_bytes)
        _write_bytes_atomic(vals_p, vals_bytes)
        entries[cache_key] = meta
        if len(entries) > 8:
            for old_k in list(entries.keys())[:-8]:
                entries.pop(old_k, None)
        _write_json_atomic(index_path, {"entries": entries})
    except OSError:
        pass

    return meta, geom_bytes, vals_bytes


# ---------------------------------------------------------------------------
# 1. Joint 2-Pass Masked Reconstruction
# ---------------------------------------------------------------------------


@router.post("/api/sessions/{session_id}/joint-reconstruct")
async def start_joint_reconstruction(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Pool Pass A + Pass B frames into a joint masked reconstruction workspace and run via job_runner."""
    payload = payload or {}
    raw_pass_b = payload.get("pass_b_session_id")
    if not isinstance(raw_pass_b, str) or not raw_pass_b.strip():
        raise HTTPException(status_code=400, detail="pass_b_session_id is required")

    raw_mask = payload.get("mask_background", True)
    if not isinstance(raw_mask, bool):
        raise HTTPException(status_code=400, detail="mask_background must be a boolean")

    detail = str(payload.get("detail") or "medium").strip().lower()
    scans_dir = Path(_require_ctx("get_scans_dir")())
    engine_bin = Path(_require_ctx("get_swift_engine_bin")())

    try:
        result = await joint_recon.run_joint_reconstruction(
            scans_dir,
            session_id,
            raw_pass_b,
            mask_background=raw_mask,
            detail=detail,
            engine_bin=engine_bin,
        )
    except FileNotFoundError as exc:
        msg = str(exc)
        if "Native RealityKit engine" in msg:
            raise HTTPException(status_code=503, detail=msg) from exc
        raise HTTPException(status_code=404, detail=msg) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    async with _require_ctx("session_lock")(session_id):
        data = _require_ctx("load_session")(session_id)
        data["joint_recon"] = result["joint_recon"]
        _require_ctx("save_session")(session_id, data)
    await _require_ctx("broadcast")(session_id, {"type": "session_updated", "session": data})
    return result


# ---------------------------------------------------------------------------
# 2. Indexed Mesh + Binary Float32 Signed Deviation API
# ---------------------------------------------------------------------------


@router.get("/api/sessions/{session_id}/cad-deviation-mesh")
async def get_cad_deviation_mesh_meta(
    session_id: str,
    cad_job_id: Optional[str] = None,
    scan_file: Optional[str] = None,
) -> Dict[str, Any]:
    """Return metadata and binary wire layout for the per-vertex signed CAD deviation overlay."""
    bundle = await _get_or_build_deviation_bundle(session_id, cad_job_id=cad_job_id, scan_file=scan_file)
    if bundle is None:
        return {"ok": True, "available": False}
    meta, _, _ = bundle

    q_parts = []
    if cad_job_id and cad_job_id.strip():
        q_parts.append(f"cad_job_id={quote(cad_job_id.strip(), safe='')}")
    if scan_file and scan_file.strip():
        q_parts.append(f"scan_file={quote(scan_file.strip(), safe='')}")
    q_suffix = f"?{'&'.join(q_parts)}" if q_parts else ""
    sid_enc = quote(session_id, safe="")
    return {
        "ok": True,
        "available": True,
        **meta,
        "mesh_url": f"/api/sessions/{sid_enc}/cad-deviation-mesh/geometry{q_suffix}",
        "deviations_url": f"/api/sessions/{sid_enc}/cad-deviation-mesh/values{q_suffix}",
    }


@router.get("/api/sessions/{session_id}/cad-deviation-mesh/geometry")
async def get_cad_deviation_mesh_geometry(
    session_id: str,
    request: Request,
    cad_job_id: Optional[str] = None,
    scan_file: Optional[str] = None,
) -> Response:
    """Return packed little-endian indexed mesh binary (`uint32 V, uint32 F, float32[3V], uint32[3F]`)."""
    bundle = await _get_or_build_deviation_bundle(session_id, cad_job_id=cad_job_id, scan_file=scan_file)
    if bundle is None:
        raise HTTPException(status_code=404, detail="Scan or CAD STL not available for deviation mesh")
    meta, geom_bytes, _ = bundle
    mhash = str(meta["mesh_hash"])
    etag = f'"{mhash}-geom"'
    base_headers = {
        "X-OrbitScan-Mesh-Hash": mhash,
        "ETag": etag,
        "Cache-Control": "private, no-cache",
        "Vary": "Accept-Encoding",
    }
    if etag_matches_request(request, etag):
        return Response(status_code=304, headers=base_headers)
    if "gzip" in str(request.headers.get("accept-encoding") or "").lower():
        return Response(
            content=gzip.compress(geom_bytes, compresslevel=1),
            media_type="application/octet-stream",
            headers={**base_headers, "Content-Encoding": "gzip"},
        )
    return Response(content=geom_bytes, media_type="application/octet-stream", headers=base_headers)


@router.get("/api/sessions/{session_id}/cad-deviation-mesh/values")
async def get_cad_deviation_mesh_values(
    session_id: str,
    request: Request,
    cad_job_id: Optional[str] = None,
    scan_file: Optional[str] = None,
) -> Response:
    """Return packed little-endian `float32[V]` signed deviation values in mm (`+` proud, `-` recessed)."""
    bundle = await _get_or_build_deviation_bundle(session_id, cad_job_id=cad_job_id, scan_file=scan_file)
    if bundle is None:
        raise HTTPException(status_code=404, detail="Scan or CAD STL not available for deviation values")
    meta, _, vals_bytes = bundle
    mhash = str(meta["mesh_hash"])
    etag = f'"{mhash}-vals"'
    base_headers = {
        "X-OrbitScan-Mesh-Hash": mhash,
        "ETag": etag,
        "Cache-Control": "private, no-cache",
        "Vary": "Accept-Encoding",
    }
    if etag_matches_request(request, etag):
        return Response(status_code=304, headers=base_headers)
    if "gzip" in str(request.headers.get("accept-encoding") or "").lower():
        return Response(
            content=gzip.compress(vals_bytes, compresslevel=1),
            media_type="application/octet-stream",
            headers={**base_headers, "Content-Encoding": "gzip"},
        )
    return Response(content=vals_bytes, media_type="application/octet-stream", headers=base_headers)


# ---------------------------------------------------------------------------
# 3. Interactive 2-Point Caliper Scale API + Undo
# ---------------------------------------------------------------------------


@router.post("/api/sessions/{session_id}/rescale-caliper")
async def rescale_session_caliper(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Uniformly rescale the session's scan mesh using two 3D points and a physical caliper distance."""
    payload = payload or {}
    data = _require_ctx("load_session")(session_id)
    sdir = _require_ctx("session_dir")(session_id)
    out_dir = ensure_within_dir(Path(_require_ctx("get_scans_dir")()), sdir / "output")

    point_a = payload.get("point_a")
    point_b = payload.get("point_b")
    true_distance_mm = payload.get("true_distance_mm")
    if point_a is None or point_b is None or true_distance_mm is None:
        raise HTTPException(
            status_code=400,
            detail="point_a, point_b, and true_distance_mm are required",
        )

    prior_met = data.get("metrology") if isinstance(data.get("metrology"), dict) else None
    try:
        result = await asyncio.to_thread(
            rescale_session_mesh_caliper,
            out_dir,
            point_a=point_a,
            point_b=point_b,
            true_distance_mm=true_distance_mm,
            previous_session_metrology=prior_met,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    report = result["metrology"]
    if report.get("dimensions_mm"):
        try:
            report["printer_fit"] = check_part_fit(report["dimensions_mm"])
        except ValueError:
            pass

    async with _require_ctx("session_lock")(session_id):
        cur = _require_ctx("load_session")(session_id)
        cur["metrology"] = report
        if result["derived_outdated"]:
            cur["derived_outputs_outdated"] = True
            for derived_key in ("cad_cleanup", "dual_pass_stitch", "cad_rebuild"):
                if isinstance(cur.get(derived_key), dict):
                    cur[derived_key]["outdated"] = True
        _require_ctx("save_session")(session_id, cur)

    on_scan_changed = _CTX.get("on_scan_changed")
    if on_scan_changed is not None:
        await on_scan_changed(session_id)
    await _require_ctx("broadcast")(session_id, {"type": "metrology_updated", "metrology": report})
    await _require_ctx("broadcast")(session_id, {"type": "session_updated", "session": cur})
    return result


@router.post("/api/sessions/{session_id}/rescale-caliper/undo")
async def undo_session_caliper_rescale(session_id: str) -> Dict[str, Any]:
    """Restore the pre-caliper-rescale mesh and metrology metadata cleanly."""
    _require_ctx("load_session")(session_id)
    sdir = _require_ctx("session_dir")(session_id)
    out_dir = ensure_within_dir(Path(_require_ctx("get_scans_dir")()), sdir / "output")

    try:
        result = await asyncio.to_thread(undo_caliper_rescale, out_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async with _require_ctx("session_lock")(session_id):
        cur = _require_ctx("load_session")(session_id)
        if isinstance(result.get("metrology"), dict):
            cur["metrology"] = result["metrology"]
        else:
            cur.pop("metrology", None)
        cur.pop("derived_outputs_outdated", None)
        for derived_key in ("cad_cleanup", "dual_pass_stitch", "cad_rebuild"):
            if isinstance(cur.get(derived_key), dict):
                cur[derived_key].pop("outdated", None)
        _require_ctx("save_session")(session_id, cur)

    on_scan_changed = _CTX.get("on_scan_changed")
    if on_scan_changed is not None:
        await on_scan_changed(session_id)
    await _require_ctx("broadcast")(session_id, {"type": "session_updated", "session": cur})
    return result
