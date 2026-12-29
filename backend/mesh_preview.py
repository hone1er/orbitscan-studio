# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast indexed binary viewport mesh cache (`OSMB`) with optional decimation, gzip, and ETag support.

Wire format (`OSMB`, little-endian, 36-byte header):
- bytes `[0..4)`   : magic `b"OSMB"`
- bytes `[4..8)`   : `uint32` `vertex_count` (`V`)
- bytes `[8..12)`  : `uint32` `face_count` (`F`)
- bytes `[12..36)` : `float32[6]` original STL bounding box `[minX, minY, minZ, maxX, maxY, maxZ]`
- bytes `[36 .. 36 + 12*V)` : `float32[3*V]` vertices in STL millimeters
- bytes `[36 + 12*V .. 36 + 12*V + 12*F)` : `uint32[3*F]` triangle indices
"""

from __future__ import annotations

from dataclasses import dataclass
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import struct
from typing import Optional

from fastapi import Request, Response
import numpy as np
import trimesh

logger = logging.getLogger(__name__)

OSMB_MAGIC = b"OSMB"
OSMB_HEADER_STRUCT = struct.Struct("<4sII6f")
OSMB_FORMAT_VERSION = "v2"  # raise it to rebuild cached previews
DEFAULT_PREVIEW_MAX_FACES = 80_000
MAX_CACHE_ENTRIES_PER_DIR = 16


@dataclass(frozen=True)
class ViewportMeshResult:
    etag: str
    orig_faces: int
    preview_faces: int
    vertex_count: int
    gz_bytes: bytes
    raw_size: int
    gz_size: int
    decimated: bool
    cache_hit: bool


def _reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}")


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {path.name}")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if tmp.is_symlink():
        tmp.unlink()
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _prune_cache_dir(cache_dir: Path, keep: int = MAX_CACHE_ENTRIES_PER_DIR) -> None:
    try:
        gz_files = sorted(
            (p for p in cache_dir.glob(".preview_cache_*.osmb.gz") if p.is_file() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        for stale in gz_files[keep:]:
            meta = stale.with_name(stale.name[:-len(".osmb.gz")] + ".json")
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                if meta.is_file() and not meta.is_symlink():
                    meta.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def compute_stl_etag(stl_path: Path, max_faces: int = DEFAULT_PREVIEW_MAX_FACES) -> str:
    """Compute a deterministic strong ETag token tied to file identity, mtime, size, and preview cap."""
    st = stl_path.stat()
    raw = f"{stl_path.name}|{st.st_mtime_ns}|{st.st_size}|{int(max_faces)}|{OSMB_FORMAT_VERSION}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _pack_osmb(vertices: np.ndarray, faces: np.ndarray, orig_bounds: np.ndarray) -> bytes:
    verts_f32 = np.ascontiguousarray(vertices, dtype="<f4")
    faces_u32 = np.ascontiguousarray(faces, dtype="<u4")
    b = np.asarray(orig_bounds, dtype=np.float64).reshape(2, 3)
    header = OSMB_HEADER_STRUCT.pack(
        OSMB_MAGIC,
        int(verts_f32.shape[0]),
        int(faces_u32.shape[0]),
        float(b[0, 0]),
        float(b[0, 1]),
        float(b[0, 2]),
        float(b[1, 0]),
        float(b[1, 1]),
        float(b[1, 2]),
    )
    return header + verts_f32.tobytes() + faces_u32.tobytes()


def _decimate_indexed_mesh(
    vertices: np.ndarray,
    faces: np.ndarray,
    target_faces: int,
) -> tuple[np.ndarray, np.ndarray, bool]:
    """Reduce a large mesh to about `target_faces` for display, keeping its open edges.

    Uses `fast_simplification`, not `pymeshlab`: on Linux, pymeshlab's decimation needs a system OpenGL library that
    servers usually lack, and its C++ code can take the whole server down (see `dual_pass_stitch`).
    """
    if len(faces) <= target_faces or target_faces < 4:
        return vertices, faces, False
    try:
        import fast_simplification

        # agg=4.5 stops earlier and preserves sharp mechanical creases better than the default of 7
        dv, df = fast_simplification.simplify(
            np.asarray(vertices, dtype=np.float64),
            np.asarray(faces, dtype=np.int32),
            target_count=int(target_faces),
            agg=4.5,
            preserve_border=True,
        )
        if len(dv) >= 3 and 1 <= len(df) < len(faces):
            return np.asarray(dv, dtype=np.float64), np.asarray(df, dtype=np.int64), True
    except Exception as exc:
        logger.warning("Could not reduce a %d-triangle mesh for display, sending all of it: %s", len(faces), exc)
    return vertices, faces, False


def _is_readable_nonempty_stl(path: Path) -> bool:
    """Quick, safe check that `path` is a readable non-empty binary or ASCII STL file."""
    try:
        st = path.stat()
        if st.st_size <= 0:
            return False
        with path.open("rb") as fh:
            head = fh.read(512)
        if not head:
            return False
        # Binary STL: 80-byte header + uint32 triangle count (> 0)
        if st.st_size >= 84 and len(head) >= 84:
            tri_count = struct.unpack_from("<I", head, 80)[0]
            if tri_count > 0 and st.st_size == 84 + 50 * tri_count:
                return True
        # ASCII STL fallback: starts with `solid` and contains `facet`
        if head.lstrip().lower().startswith(b"solid"):
            if b"facet" in head.lower():
                return True
            if st.st_size <= 65_536:
                return b"facet" in path.read_bytes().lower()
            with path.open("rb") as fh:
                return b"facet" in fh.read(8192).lower()
    except OSError:
        return False
    return False


def resolve_preferred_preview_stl(
    stl_path: Path | str,
    max_faces: int = DEFAULT_PREVIEW_MAX_FACES,
) -> Path:
    """Safely prefer a fresher non-symlink sibling `preview.stl` for `rebuilt_cad_mm.stl`."""
    _ = int(max_faces)
    src = Path(stl_path)
    _reject_symlink(src, "source STL")
    if src.name != "rebuilt_cad_mm.stl" or not src.is_file():
        return src

    cand = src.parent / "preview.stl"
    if cand.is_symlink() or not cand.is_file():
        return src
    try:
        if cand.resolve().parent != src.resolve().parent:
            return src
        src_st = src.stat()
        cand_st = cand.stat()
        if cand_st.st_mtime_ns < src_st.st_mtime_ns:
            return src
    except OSError:
        return src

    if not _is_readable_nonempty_stl(cand):
        return src
    return cand


def build_or_load_viewport_mesh(
    stl_path: Path,
    cache_dir: Path,
    *,
    max_faces: int = DEFAULT_PREVIEW_MAX_FACES,
) -> ViewportMeshResult:
    """Load a cached gzipped `OSMB` indexed preview mesh, building it atomically on cache miss."""
    _reject_symlink(stl_path, "source STL")
    if stl_path.suffix.lower() != ".stl":
        raise ValueError("Only .stl files support fast viewport mesh conversion")
    if not stl_path.is_file():
        raise FileNotFoundError(f"STL not found: {stl_path.name}")
    _reject_symlink(cache_dir, "preview cache directory")

    cap = max(100, int(max_faces))
    etag = compute_stl_etag(stl_path, max_faces=cap)
    gz_path = cache_dir / f".preview_cache_{etag}.osmb.gz"
    meta_path = cache_dir / f".preview_cache_{etag}.json"

    if (
        gz_path.is_file()
        and not gz_path.is_symlink()
        and meta_path.is_file()
        and not meta_path.is_symlink()
    ):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            gz_bytes = gz_path.read_bytes()
            if (
                isinstance(meta, dict)
                and meta.get("etag") == etag
                and int(meta.get("gz_size") or -1) == len(gz_bytes)
            ):
                return ViewportMeshResult(
                    etag=etag,
                    orig_faces=int(meta.get("orig_faces") or 0),
                    preview_faces=int(meta.get("preview_faces") or 0),
                    vertex_count=int(meta.get("vertex_count") or 0),
                    gz_bytes=gz_bytes,
                    raw_size=int(meta.get("raw_size") or 0),
                    gz_size=len(gz_bytes),
                    decimated=bool(meta.get("decimated")),
                    cache_hit=True,
                )
        except (OSError, ValueError, TypeError):
            pass

    loaded = trimesh.load(str(stl_path), force="mesh", process=True)
    if isinstance(loaded, trimesh.Scene):
        geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0]
        if not geoms:
            raise ValueError(f"STL '{stl_path.name}' contains no triangle faces")
        loaded = trimesh.util.concatenate(geoms)
    if not isinstance(loaded, trimesh.Trimesh) or len(loaded.faces) == 0 or len(loaded.vertices) == 0:
        raise ValueError(f"STL '{stl_path.name}' contains no triangle faces")

    orig_bounds = np.asarray(loaded.bounds, dtype=np.float64)
    orig_faces = int(len(loaded.faces))
    verts = np.asarray(loaded.vertices, dtype=np.float64)
    faces = np.asarray(loaded.faces, dtype=np.int64)

    out_verts, out_faces, decimated = _decimate_indexed_mesh(verts, faces, cap)
    raw_bytes = _pack_osmb(out_verts, out_faces, orig_bounds)
    gz_bytes = gzip.compress(raw_bytes, compresslevel=1)

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        _write_bytes_atomic(gz_path, gz_bytes)
        meta_obj = {
            "etag": etag,
            "orig_faces": orig_faces,
            "preview_faces": int(len(out_faces)),
            "vertex_count": int(len(out_verts)),
            "raw_size": len(raw_bytes),
            "gz_size": len(gz_bytes),
            "decimated": decimated,
        }
        _write_bytes_atomic(meta_path, json.dumps(meta_obj).encode("utf-8"))
        _prune_cache_dir(cache_dir)
    except OSError as exc:
        logger.debug("Could not persist preview cache for %s: %s", stl_path.name, exc)

    return ViewportMeshResult(
        etag=etag,
        orig_faces=orig_faces,
        preview_faces=int(len(out_faces)),
        vertex_count=int(len(out_verts)),
        gz_bytes=gz_bytes,
        raw_size=len(raw_bytes),
        gz_size=len(gz_bytes),
        decimated=decimated,
        cache_hit=False,
    )


def prewarm_viewport_mesh_safe(
    stl_path: Path,
    cache_dir: Optional[Path] = None,
    *,
    max_faces: int = DEFAULT_PREVIEW_MAX_FACES,
) -> None:
    """Best-effort cache pre-warmer called in a background thread after mesh creation/updates."""
    try:
        if not stl_path.is_file() or stl_path.is_symlink() or stl_path.suffix.lower() != ".stl":
            return
        build_or_load_viewport_mesh(stl_path, cache_dir or stl_path.parent, max_faces=max_faces)
    except Exception as exc:
        logger.debug("Prewarm viewport mesh failed for %s: %s", stl_path.name, exc)


def etag_matches_request(request: Request, etag_token: str) -> bool:
    """Check whether `If-None-Match` matches the quoted or weak ETag token."""
    inm = str(request.headers.get("if-none-match") or "").strip()
    if not inm:
        return False
    target = etag_token.strip().strip('"')
    for part in inm.split(","):
        tok = part.strip()
        if tok == "*":
            return True
        if tok.startswith("W/"):
            tok = tok[2:].strip()
        if tok.strip('"') == target:
            return True
    return False


def build_viewport_mesh_response(result: ViewportMeshResult, request: Request) -> Response:
    """Build an HTTP response honoring ETag/304 and pre-compressed gzip bytes."""
    quoted_etag = f'"{result.etag}"'
    base_headers = {
        "ETag": quoted_etag,
        "Cache-Control": "private, no-cache",
        "X-Content-Type-Options": "nosniff",
        "X-OrbitScan-Orig-Faces": str(result.orig_faces),
        "X-OrbitScan-Preview-Faces": str(result.preview_faces),
        "X-OrbitScan-Decimated": "1" if result.decimated else "0",
        "X-OrbitScan-Crease-Ready": "1",
        "Vary": "Accept-Encoding",
    }
    if etag_matches_request(request, quoted_etag):
        return Response(status_code=304, headers=base_headers)

    accept_enc = str(request.headers.get("accept-encoding") or "").lower()
    if "gzip" in accept_enc:
        return Response(
            content=result.gz_bytes,
            media_type="application/octet-stream",
            headers={**base_headers, "Content-Encoding": "gzip"},
        )
    return Response(
        content=gzip.decompress(result.gz_bytes),
        media_type="application/octet-stream",
        headers=base_headers,
    )
