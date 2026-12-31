# SPDX-License-Identifier: AGPL-3.0-or-later
"""Atomic `OSMB` live preview mesh storage, HTTP response builder, and single-slot coalesced broadcaster."""

from __future__ import annotations

import asyncio
from datetime import datetime
import gzip
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import struct
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from fastapi import Request, Response
import numpy as np

from backend.mesh_preview import _pack_osmb, etag_matches_request
from backend.recon_engine.contracts import LiveMeshMeta
from backend.security import ensure_within_dir

logger = logging.getLogger(__name__)

LIVE_MESH_GZ_NAME = ".live_mesh.osmb.gz"
LIVE_MESH_META_NAME = ".live_mesh.json"
LIVE_MESH_MAX_GZ_BYTES = 32 * 1024 * 1024  # 32 MiB compressed cap
LIVE_MESH_MAX_RAW_BYTES = 64 * 1024 * 1024  # 64 MiB decompressed cap
LIVE_MESH_MAX_META_BYTES = 1 * 1024 * 1024  # 1 MiB JSON metadata cap
OSMB_MAGIC = b"OSMB"
OSMB_HEADER_BYTES = 36


def _decompress_and_validate_osmb(
    gz_bytes: bytes,
    *,
    max_gz_bytes: int = LIVE_MESH_MAX_GZ_BYTES,
    max_raw_bytes: int = LIVE_MESH_MAX_RAW_BYTES,
) -> bytes:
    """Bounded gzip decompression and strict `OSMB` 36-byte header + length validation."""
    if len(gz_bytes) > max_gz_bytes:
        raise ValueError(f"Live mesh compressed payload exceeds limit ({len(gz_bytes)} > {max_gz_bytes} bytes)")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(gz_bytes), mode="rb") as gzf:
            raw = gzf.read(max_raw_bytes + 1)
    except (OSError, EOFError, ValueError) as exc:
        raise ValueError(f"Invalid gzip live mesh payload: {exc}") from exc
    if len(raw) > max_raw_bytes:
        raise ValueError(f"Live mesh decompressed payload exceeds limit (> {max_raw_bytes} bytes)")
    if len(raw) < OSMB_HEADER_BYTES or raw[:4] != OSMB_MAGIC:
        raise ValueError("Invalid OSMB live mesh magic or truncated 36-byte header")
    vertex_count, face_count = struct.unpack_from("<II", raw, 4)
    expected_len = OSMB_HEADER_BYTES + (vertex_count * 12) + (face_count * 12)
    if len(raw) != expected_len:
        raise ValueError(f"OSMB live mesh length mismatch (got {len(raw)}, expected {expected_len})")
    return raw


def _reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}")


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    _reject_symlink(path, path.name)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    _reject_symlink(tmp, tmp.name)
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _live_mesh_paths(session_dir: Path) -> Tuple[Path, Path]:
    _reject_symlink(session_dir, "session directory")
    out_raw = session_dir / "output"
    _reject_symlink(out_raw, "output directory")
    out_dir = ensure_within_dir(session_dir, out_raw)
    gz_path = ensure_within_dir(out_dir, out_dir / LIVE_MESH_GZ_NAME)
    meta_path = ensure_within_dir(out_dir, out_dir / LIVE_MESH_META_NAME)
    return gz_path, meta_path


def write_live_mesh_osmb(
    session_dir: Path,
    vertices: np.ndarray,
    faces: np.ndarray,
    orig_bounds: Optional[np.ndarray] = None,
    *,
    session_id: str,
    seq: int,
    stage: str = "carving",
    coverage_pct: float = 0.0,
    frames_integrated: int = 0,
) -> LiveMeshMeta:
    """Pack vertices + faces into `OSMB`, gzip-compress, and persist atomically inside `output/`."""
    verts_arr = np.asarray(vertices, dtype=np.float32).reshape(-1, 3)
    faces_arr = np.asarray(faces, dtype=np.uint32).reshape(-1, 3)
    if len(verts_arr) < 3 or len(faces_arr) < 1:
        raise ValueError("Live mesh requires at least 3 vertices and 1 triangle face")

    if orig_bounds is None:
        orig_bounds = np.vstack([verts_arr.min(axis=0), verts_arr.max(axis=0)])

    raw_bytes = _pack_osmb(verts_arr, faces_arr, orig_bounds)
    gz_bytes = gzip.compress(raw_bytes, compresslevel=1)
    etag = hashlib.sha256(f"{seq}|{len(raw_bytes)}|".encode("utf-8") + raw_bytes[:64] + gz_bytes[-64:]).hexdigest()[:16]

    gz_path, meta_path = _live_mesh_paths(session_dir)
    gz_path.parent.mkdir(parents=True, exist_ok=True)

    meta = LiveMeshMeta(
        session_id=session_id,
        seq=max(1, int(seq)),
        etag=etag,
        vertex_count=int(verts_arr.shape[0]),
        face_count=int(faces_arr.shape[0]),
        stage=str(stage or "carving"),
        coverage_pct=round(max(0.0, min(100.0, float(coverage_pct))), 1),
        frames_integrated=max(0, int(frames_integrated)),
        raw_size=len(raw_bytes),
        gz_size=len(gz_bytes),
        updated_at=datetime.now().isoformat(timespec="seconds"),
    )
    _write_bytes_atomic(gz_path, gz_bytes)
    _write_bytes_atomic(meta_path, json.dumps(meta.to_dict(), indent=2).encode("utf-8"))
    return meta


def write_live_mesh_osmb_bytes(
    session_dir: Path,
    raw_osmb_bytes: bytes,
    *,
    session_id: str,
    seq: int,
    stage: str = "hull",
    coverage_pct: float = 0.0,
    frames_integrated: int = 0,
) -> LiveMeshMeta:
    """Validate raw `OSMB` bytes (36-byte header + payload), gzip-compress, and persist atomically."""
    raw = bytes(raw_osmb_bytes)
    if len(raw) > LIVE_MESH_MAX_RAW_BYTES:
        raise ValueError(f"Live mesh raw payload exceeds limit ({len(raw)} > {LIVE_MESH_MAX_RAW_BYTES} bytes)")
    if len(raw) < OSMB_HEADER_BYTES or raw[:4] != OSMB_MAGIC:
        raise ValueError("Invalid OSMB live mesh magic or truncated 36-byte header")
    vertex_count, face_count = struct.unpack_from("<II", raw, 4)
    expected_len = OSMB_HEADER_BYTES + (vertex_count * 12) + (face_count * 12)
    if len(raw) != expected_len:
        raise ValueError(f"OSMB live mesh length mismatch (got {len(raw)}, expected {expected_len})")
    if vertex_count < 3 or face_count < 1:
        raise ValueError("Live mesh requires at least 3 vertices and 1 triangle face")

    gz_bytes = gzip.compress(raw, compresslevel=1)
    if len(gz_bytes) > LIVE_MESH_MAX_GZ_BYTES:
        raise ValueError(f"Live mesh compressed payload exceeds limit ({len(gz_bytes)} > {LIVE_MESH_MAX_GZ_BYTES} bytes)")
    etag = hashlib.sha256(f"{seq}|{len(raw)}|".encode("utf-8") + raw[:64] + gz_bytes[-64:]).hexdigest()[:16]

    gz_path, meta_path = _live_mesh_paths(session_dir)
    gz_path.parent.mkdir(parents=True, exist_ok=True)

    meta = LiveMeshMeta(
        session_id=session_dir.name if session_dir.name else session_id,
        seq=max(1, int(seq)),
        etag=etag,
        vertex_count=int(vertex_count),
        face_count=int(face_count),
        stage=str(stage or "hull"),
        coverage_pct=round(max(0.0, min(100.0, float(coverage_pct))), 1),
        frames_integrated=max(0, int(frames_integrated)),
        raw_size=len(raw),
        gz_size=len(gz_bytes),
        updated_at=datetime.now().isoformat(timespec="seconds"),
    )
    _write_bytes_atomic(gz_path, gz_bytes)
    _write_bytes_atomic(meta_path, json.dumps(meta.to_dict(), indent=2).encode("utf-8"))
    return meta


def load_live_mesh_osmb(session_dir: Path) -> Optional[Tuple[LiveMeshMeta, bytes]]:
    """Safely load the persisted live `OSMB` preview mesh and metadata, rejecting symlinks and oversized/malformed payloads."""
    gz_path, meta_path = _live_mesh_paths(session_dir)
    _reject_symlink(gz_path, "live mesh binary")
    _reject_symlink(meta_path, "live mesh metadata")
    if not gz_path.is_file() or not meta_path.is_file():
        return None
    gz_size = gz_path.stat().st_size
    if gz_size > LIVE_MESH_MAX_GZ_BYTES:
        raise ValueError(f"Live mesh compressed file exceeds limit ({gz_size} > {LIVE_MESH_MAX_GZ_BYTES} bytes)")
    meta_size = meta_path.stat().st_size
    if meta_size > LIVE_MESH_MAX_META_BYTES:
        raise ValueError(f"Live mesh metadata exceeds limit ({meta_size} > {LIVE_MESH_MAX_META_BYTES} bytes)")
    gz_bytes = gz_path.read_bytes()
    raw_bytes = _decompress_and_validate_osmb(gz_bytes)
    try:
        raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(raw_meta, dict) or not raw_meta.get("etag"):
            return None
        meta = LiveMeshMeta(
            session_id=session_dir.name,
            seq=int(raw_meta.get("seq") or 1),
            etag=str(raw_meta["etag"]),
            vertex_count=int(raw_meta.get("vertex_count") or 0),
            face_count=int(raw_meta.get("face_count") or 0),
            stage=str(raw_meta.get("stage") or "carving"),
            coverage_pct=float(raw_meta.get("coverage_pct") or 0.0),
            frames_integrated=int(raw_meta.get("frames_integrated") or 0),
            raw_size=len(raw_bytes),
            gz_size=len(gz_bytes),
            updated_at=str(raw_meta.get("updated_at") or ""),
        )
        return meta, gz_bytes
    except (OSError, ValueError, TypeError, KeyError):
        return None


def clear_live_mesh_osmb(session_dir: Path) -> bool:
    """Remove persisted live preview mesh artifacts safely, rejecting symlinks."""
    gz_path, meta_path = _live_mesh_paths(session_dir)
    _reject_symlink(gz_path, "live mesh binary")
    _reject_symlink(meta_path, "live mesh metadata")
    removed = False
    for path in (gz_path, meta_path):
        try:
            if path.exists():
                path.unlink(missing_ok=True)
                removed = True
        except OSError:
            pass
    return removed


def build_live_mesh_response(meta: LiveMeshMeta, gz_bytes: bytes, request: Request) -> Response:
    """Build an HTTP response for `GET /api/sessions/{sid}/live-mesh` with ETag/304 & gzip."""
    quoted_etag = f'"{meta.etag}"'
    headers = {
        "ETag": quoted_etag,
        "Cache-Control": "private, no-cache",
        "X-Content-Type-Options": "nosniff",
        "Vary": "Accept-Encoding",
        "X-OrbitScan-Live-Seq": str(meta.seq),
        "X-OrbitScan-Stage": meta.stage,
        "X-OrbitScan-Coverage-Pct": f"{meta.coverage_pct:.1f}",
        "X-OrbitScan-Vertex-Count": str(meta.vertex_count),
        "X-OrbitScan-Face-Count": str(meta.face_count),
    }
    if etag_matches_request(request, quoted_etag):
        return Response(status_code=304, headers=headers)

    accept_enc = str(request.headers.get("accept-encoding") or "").lower()
    if "gzip" in accept_enc:
        return Response(
            content=gz_bytes,
            media_type="application/octet-stream",
            headers={**headers, "Content-Encoding": "gzip"},
        )
    raw_bytes = _decompress_and_validate_osmb(gz_bytes)
    return Response(
        content=raw_bytes,
        media_type="application/octet-stream",
        headers=headers,
    )


class LiveMeshBroadcaster:
    """Single-slot coalesced `live_mesh_updated` WS broadcaster (never queues stale frames)."""

    def __init__(
        self,
        broadcast_fn: Callable[[str, Dict[str, Any]], Awaitable[None]],
        *,
        min_interval_s: float = 0.4,
    ) -> None:
        self._broadcast_fn = broadcast_fn
        self._min_interval_s = max(0.0, float(min_interval_s))
        self._latest_meta: Dict[str, LiveMeshMeta] = {}
        self._in_flight: Dict[str, asyncio.Task[Any]] = {}
        self._last_sent_ts: Dict[str, float] = {}

    def build_event(self, meta: LiveMeshMeta) -> Dict[str, Any]:
        return {
            "type": "live_mesh_updated",
            "session_id": meta.session_id,
            "seq": meta.seq,
            "etag": meta.etag,
            "stage": meta.stage,
            "coverage_pct": meta.coverage_pct,
            "frames_integrated": meta.frames_integrated,
            "vertex_count": meta.vertex_count,
            "face_count": meta.face_count,
            "url": f"/api/sessions/{meta.session_id}/live-mesh?seq={meta.seq}",
        }

    def emit(self, meta: LiveMeshMeta) -> None:
        """Queue/coalesce a `live_mesh_updated` notification; overwrites any un-sent older seq."""
        sid = meta.session_id
        prev = self._latest_meta.get(sid)
        if prev is not None and meta.seq < prev.seq:
            return
        self._latest_meta[sid] = meta
        existing = self._in_flight.get(sid)
        if existing is not None and not existing.done():
            return

        async def _pump() -> None:
            while True:
                cur = self._latest_meta.pop(sid, None)
                if cur is None:
                    break
                elapsed = time.monotonic() - self._last_sent_ts.get(sid, 0.0)
                if elapsed < self._min_interval_s:
                    await asyncio.sleep(self._min_interval_s - elapsed)
                    newer = self._latest_meta.pop(sid, None)
                    if newer is not None and newer.seq >= cur.seq:
                        cur = newer
                try:
                    await self._broadcast_fn(sid, self.build_event(cur))
                except Exception as exc:
                    logger.debug("live_mesh_updated broadcast failed for %s: %s", sid, exc)
                self._last_sent_ts[sid] = time.monotonic()

        self._in_flight[sid] = asyncio.create_task(_pump())

    async def flush(self, session_id: str) -> None:
        """Await any active coalesced broadcast pump for `session_id`."""
        task = self._in_flight.get(session_id)
        if task is not None and not task.done():
            await task
