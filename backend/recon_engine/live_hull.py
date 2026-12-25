# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded capture-time incremental Visual Hull streaming manager (Project HyperMesh).

Lazily imports `tools.hypermesh_ml.visual_hull_preview.IncrementalVisualHullSession`
so Studio stays fully functional before or without the ML visual-hull module.
Protects 16 GB Apple Silicon hosts by capping grid resolution (`96` on `<= 16 GB`,
`128` on `>= 24 GB`), bounding worker concurrency (`<= 2` on `<= 16 GB`), evicting
idle/finished sessions, and deferring background carving whenever available RAM
drops below `3.0 GB`.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from pathlib import Path
import time
from typing import Any, Callable, Dict, Optional, Tuple

import cv2
import numpy as np

from backend.recon_engine.ingest_pipeline import (
    _MIN_PRESTAGE_AVAILABLE_RAM_GB,
    get_host_resources,
    recommended_live_hull_grid_res,
    recommended_prestage_workers,
)
from backend.recon_engine.stream_transport import (
    LiveMeshBroadcaster,
    write_live_mesh_osmb,
    write_live_mesh_osmb_bytes,
)
from backend.security import ensure_within_dir

logger = logging.getLogger(__name__)

DEFAULT_LIVE_HULL_BOUNDS_MM: Tuple[Tuple[float, float, float], Tuple[float, float, float]] = (
    (-160.0, -160.0, 0.0),
    (160.0, 160.0, 260.0),
)


def _load_incremental_hull_cls() -> Optional[Any]:
    """Lazy-import `IncrementalVisualHullSession`; return None gracefully if unavailable."""
    try:
        from tools.hypermesh_ml.visual_hull_preview import IncrementalVisualHullSession  # type: ignore[attr-defined]
        return IncrementalVisualHullSession
    except (ImportError, AttributeError):
        return None


def extract_calibrated_pose_for_hull(
    frame_record: Dict[str, Any],
    *,
    mask_shape: Optional[Tuple[int, int]] = None,
) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Extract world-to-camera `(K, R, t)` in millimeters from a frame's analysis/pose record."""
    if not isinstance(frame_record, dict):
        return None
    analysis = frame_record.get("analysis") if isinstance(frame_record.get("analysis"), dict) else {}
    pose = analysis.get("pose") if isinstance(analysis.get("pose"), dict) else {}
    if not pose or pose.get("pose_valid") is False:
        return None

    r_mat: Optional[np.ndarray] = None
    t_vec: Optional[np.ndarray] = None

    if pose.get("T_mat_to_cam") is not None:
        t_mat = np.asarray(pose["T_mat_to_cam"], dtype=np.float64)
        if t_mat.shape == (4, 4) and np.all(np.isfinite(t_mat)):
            r_mat = t_mat[:3, :3]
            t_vec = t_mat[:3, 3]
    elif pose.get("R") is not None and (pose.get("t") is not None or pose.get("tvec_mm") is not None):
        r_cand = np.asarray(pose["R"], dtype=np.float64).reshape(3, 3)
        t_cand = np.asarray(pose.get("t") if pose.get("t") is not None else pose["tvec_mm"], dtype=np.float64).reshape(3)
        if np.all(np.isfinite(r_cand)) and np.all(np.isfinite(t_cand)):
            r_mat = r_cand
            t_vec = t_cand
    elif pose.get("rvec") is not None and (pose.get("tvec_mm") is not None or pose.get("tvec") is not None):
        rvec = np.asarray(pose["rvec"], dtype=np.float64).reshape(3, 1)
        t_cand = np.asarray(
            pose["tvec_mm"] if pose.get("tvec_mm") is not None else pose["tvec"],
            dtype=np.float64,
        ).reshape(3)
        if np.all(np.isfinite(rvec)) and np.all(np.isfinite(t_cand)):
            r_mat, _ = cv2.Rodrigues(rvec)
            t_vec = t_cand

    if r_mat is None or t_vec is None:
        return None

    k_mat: Optional[np.ndarray] = None
    if pose.get("K") is not None:
        k_cand = np.asarray(pose["K"], dtype=np.float64)
        if k_cand.shape == (3, 3) and np.all(np.isfinite(k_cand)):
            k_mat = k_cand
    if k_mat is None:
        h, w = mask_shape if mask_shape is not None else (
            int(pose.get("image_height") or 1080),
            int(pose.get("image_width") or 1440),
        )
        h = max(16, int(h))
        w = max(16, int(w))
        fx = float(pose.get("fx") or max(w, h) * 0.85)
        fy = float(pose.get("fy") or fx)
        cx = float(pose.get("cx") if pose.get("cx") is not None else (w * 0.5))
        cy = float(pose.get("cy") if pose.get("cy") is not None else (h * 0.5))
        k_mat = np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=np.float64)

    return k_mat, r_mat, t_vec


def _safe_contained_mask_path(session_dir: Path, candidate: Path) -> Optional[Path]:
    """Reject symlinks BEFORE resolving and enforce strict containment inside `session_dir`."""
    if session_dir.is_symlink() or candidate.is_symlink():
        return None
    try:
        resolved = ensure_within_dir(session_dir, candidate)
    except ValueError:
        return None
    if resolved.is_symlink() or not resolved.is_file():
        return None
    return resolved


def _load_foreground_mask(
    frame_record: Dict[str, Any],
    *,
    session_dir: Path,
    frame_path: Optional[Path] = None,
    explicit_mask: Optional[np.ndarray] = None,
) -> Optional[np.ndarray]:
    """Load a binary foreground mask from an explicit array, contained frame metadata, or sidecar `*_mask.png`."""
    if explicit_mask is not None:
        arr = np.asarray(explicit_mask)
        if arr.ndim == 2 and arr.size > 0:
            return (arr > 0).astype(np.uint8)
        return None

    mask_path: Optional[Path] = None
    raw_mp = frame_record.get("foreground_mask_path") or (
        (frame_record.get("analysis") or {}).get("foreground_mask_path")
    )
    if isinstance(raw_mp, str) and raw_mp.strip():
        raw_path = Path(raw_mp)
        cand = raw_path if raw_path.is_absolute() else (session_dir / raw_path)
        mask_path = _safe_contained_mask_path(session_dir, cand)
    if mask_path is None and frame_path is not None:
        sidecar = frame_path.with_name(f"{frame_path.stem}_mask.png")
        mask_path = _safe_contained_mask_path(session_dir, sidecar)
    if mask_path is None:
        return None
    img = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
    if img is None or img.size == 0:
        return None
    return (img > 127).astype(np.uint8)


def _extract_mesh_tuple(raw_res: Any) -> Optional[Tuple[np.ndarray, np.ndarray, Optional[np.ndarray]]]:
    """Normalize mesh result from `IncrementalVisualHullSession` (`VisualHullResult`, dict, or tuple)."""
    if raw_res is None:
        return None
    if hasattr(raw_res, "vertices") and hasattr(raw_res, "faces"):
        verts = np.asarray(raw_res.vertices, dtype=np.float32)
        faces = np.asarray(raw_res.faces, dtype=np.uint32)
        bounds = getattr(raw_res, "bounds_mm", None)
        if bounds is not None:
            bounds = np.asarray(bounds, dtype=np.float32)
        return verts, faces, bounds
    if isinstance(raw_res, dict) and "vertices" in raw_res and "faces" in raw_res:
        verts = np.asarray(raw_res["vertices"], dtype=np.float32)
        faces = np.asarray(raw_res["faces"], dtype=np.uint32)
        bounds = raw_res.get("bounds_mm")
        return verts, faces, (np.asarray(bounds, dtype=np.float32) if bounds is not None else None)
    if isinstance(raw_res, tuple) and len(raw_res) >= 2:
        verts = np.asarray(raw_res[0], dtype=np.float32)
        faces = np.asarray(raw_res[1], dtype=np.uint32)
        bounds = np.asarray(raw_res[2], dtype=np.float32) if len(raw_res) >= 3 and raw_res[2] is not None else None
        return verts, faces, bounds
    return None


class LiveVisualHullManager:
    """Bounded per-session capture-time Visual Hull carver and live `OSMB` publisher.

    - Caps `grid_res=96` on `<= 16 GB` hosts, `128` on `>= 24 GB`.
    - Caps worker concurrency `<= 2` on `<= 16 GB` hosts.
    - Defers background carving when available RAM `< 3.0 GB`.
    - Publishes every `publish_every_n` valid views (default 3) via `stream_transport`
      (`stage="hull"`) so `#viewer3d` visibly materializes while the rig spins.
    - Evicts sessions on cancel, completion, clear-frames, or idle timeout.
    """

    def __init__(
        self,
        *,
        publish_every_n: int = 3,
        max_workers: Optional[int] = None,
        max_sessions: int = 4,
        idle_ttl_s: float = 600.0,
        host_ram_gb: Optional[float] = None,
        min_available_ram_gb: float = _MIN_PRESTAGE_AVAILABLE_RAM_GB,
        ram_probe_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        hull_cls_loader: Optional[Callable[[], Optional[Any]]] = None,
        default_bounds_mm: Tuple[Tuple[float, float, float], Tuple[float, float, float]] = DEFAULT_LIVE_HULL_BOUNDS_MM,
    ) -> None:
        self.publish_every_n = max(1, int(publish_every_n))
        self.host_ram_gb = host_ram_gb
        eff_workers = int(max_workers) if max_workers is not None else recommended_prestage_workers(host_ram_gb)
        self.max_workers = max(1, eff_workers)
        self.max_sessions = max(1, int(max_sessions))
        self.idle_ttl_s = max(10.0, float(idle_ttl_s))
        self.min_available_ram_gb = max(0.0, float(min_available_ram_gb))
        self.default_bounds_mm = default_bounds_mm
        self._ram_probe_fn = ram_probe_fn or get_host_resources
        self._hull_cls_loader = hull_cls_loader or _load_incremental_hull_cls
        self._sem = asyncio.Semaphore(self.max_workers)
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._tasks: Dict[str, set[asyncio.Task[Any]]] = {}
        self.deferred_low_ram_count: int = 0

    def grid_res_for_host(self) -> int:
        if self.host_ram_gb is not None:
            return recommended_live_hull_grid_res(self.host_ram_gb)
        try:
            info = self._ram_probe_fn() or {}
            total_mb = float(info.get("ram_total_mb") or 0.0)
            if total_mb > 0:
                return recommended_live_hull_grid_res(total_mb / 1024.0)
        except Exception:
            pass
        return recommended_live_hull_grid_res(None)

    def _has_sufficient_ram(self) -> bool:
        if self.min_available_ram_gb <= 0:
            return True
        try:
            info = self._ram_probe_fn() or {}
            avail_mb = float(info.get("ram_available_mb") or 0.0)
            total_mb = float(info.get("ram_total_mb") or 0.0)
            if total_mb > 0 and avail_mb > 0 and avail_mb < (self.min_available_ram_gb * 1024.0):
                return False
        except Exception:
            pass
        return True

    def evict_idle(self, now: Optional[float] = None) -> int:
        ts = time.monotonic() if now is None else float(now)
        stale = [
            sid
            for sid, st in list(self._sessions.items())
            if (ts - float(st.get("last_used") or 0.0)) > self.idle_ttl_s
        ]
        for sid in stale:
            self.evict(sid)
        return len(stale)

    def evict(self, session_id: str) -> bool:
        """Evict a session's in-memory visual hull grid and cancel queued carving tasks."""
        existed = session_id in self._sessions
        st = self._sessions.pop(session_id, None)
        if isinstance(st, dict):
            hull = st.get("hull")
            if hull is not None and hasattr(hull, "close"):
                try:
                    hull.close()
                except Exception:
                    pass
        tasks = self._tasks.pop(session_id, None)
        if tasks:
            for t in list(tasks):
                if not t.done():
                    t.cancel()
        return existed

    def active_session_ids(self) -> list[str]:
        return list(self._sessions.keys())

    def _get_or_create_session(self, session_id: str, hull_cls: Any) -> Dict[str, Any]:
        now = time.monotonic()
        self.evict_idle(now)
        existing = self._sessions.get(session_id)
        if existing is not None:
            existing["last_used"] = now
            return existing
        while len(self._sessions) >= self.max_sessions:
            oldest_sid = min(self._sessions.items(), key=lambda kv: float(kv[1].get("last_used") or 0.0))[0]
            self.evict(oldest_sid)

        grid_res = self.grid_res_for_host()
        try:
            sig = inspect.signature(hull_cls)
            init_kw: Dict[str, Any] = {}
            if "bounds_mm" in sig.parameters:
                init_kw["bounds_mm"] = self.default_bounds_mm
            if "grid_res" in sig.parameters:
                init_kw["grid_res"] = grid_res
            hull = hull_cls(**init_kw)
        except (TypeError, ValueError):
            hull = hull_cls(self.default_bounds_mm, grid_res=grid_res)

        entry = {
            "hull": hull,
            "grid_res": grid_res,
            "count": 0,
            "seq": 0,
            "last_used": now,
        }
        self._sessions[session_id] = entry
        return entry

    def _carve_and_maybe_publish_sync(
        self,
        session_id: str,
        session_dir: Path,
        frame_record: Dict[str, Any],
        *,
        frame_path: Optional[Path] = None,
        explicit_mask: Optional[np.ndarray] = None,
        coverage_pct: float = 0.0,
    ) -> Optional[Any]:
        hull_cls = self._hull_cls_loader()
        if hull_cls is None:
            return None
        if not self._has_sufficient_ram():
            self.deferred_low_ram_count += 1
            logger.debug(
                "Deferring live visual hull carving for %s (available RAM < %.1f GB)",
                session_id,
                self.min_available_ram_gb,
            )
            return None

        mask = _load_foreground_mask(
            frame_record,
            session_dir=session_dir,
            frame_path=frame_path,
            explicit_mask=explicit_mask,
        )
        if mask is None:
            return None
        pose = extract_calibrated_pose_for_hull(frame_record, mask_shape=mask.shape[:2])
        if pose is None:
            return None
        k_mat, r_mat, t_vec = pose
        view_id = str(frame_record.get("id") or "")
        rig_pose = frame_record.get("rig_pose") if isinstance(frame_record.get("rig_pose"), dict) else {}

        entry = self._get_or_create_session(session_id, hull_cls)
        hull = entry["hull"]
        add_fn = getattr(hull, "add_view", None) or getattr(hull, "integrate_view", None)
        if add_fn is None:
            return None

        try:
            sig = inspect.signature(add_fn)
            params = sig.parameters
            opt_kw: Dict[str, Any] = {}
            if "view_id" in params:
                opt_kw["view_id"] = view_id
            if "arm_deg" in params and rig_pose.get("arm_deg") is not None:
                opt_kw["arm_deg"] = float(rig_pose["arm_deg"])
            if "turntable_deg" in params and rig_pose.get("turntable_deg") is not None:
                opt_kw["turntable_deg"] = float(rig_pose["turntable_deg"])
            if {"mask", "K", "R", "t"}.issubset(params.keys()):
                add_fn(mask=mask, K=k_mat, R=r_mat, t=t_vec, **opt_kw)
            else:
                add_fn(mask, k_mat, r_mat, t_vec, **opt_kw)
        except Exception as exc:
            logger.debug("Live hull add_view skipped for %s/%s: %s", session_id, view_id, exc)
            return None

        entry["count"] = int(entry["count"]) + 1
        entry["last_used"] = time.monotonic()
        if (entry["count"] % self.publish_every_n) != 0:
            return None

        extract_fn = getattr(hull, "extract_mesh", None) or getattr(hull, "extract_osmb", None) or getattr(hull, "carve", None)
        if extract_fn is None:
            return None
        raw_res = extract_fn()
        if isinstance(raw_res, (bytes, bytearray)):
            try:
                next_seq = int(entry["seq"]) + 1
                meta = write_live_mesh_osmb_bytes(
                    session_dir,
                    bytes(raw_res),
                    session_id=session_id,
                    seq=next_seq,
                    stage="hull",
                    coverage_pct=coverage_pct,
                    frames_integrated=entry["count"],
                )
                entry["seq"] = next_seq
                return meta
            except ValueError as exc:
                logger.debug("Live hull OSMB bytes rejected for %s: %s", session_id, exc)
                return None

        mesh_tuple = _extract_mesh_tuple(raw_res)
        if mesh_tuple is None:
            return None
        verts, faces, bounds = mesh_tuple
        if len(verts) < 3 or len(faces) < 1:
            return None

        entry["seq"] = int(entry["seq"]) + 1
        meta = write_live_mesh_osmb(
            session_dir,
            verts,
            faces,
            orig_bounds=bounds,
            session_id=session_id,
            seq=entry["seq"],
            stage="hull",
            coverage_pct=coverage_pct,
            frames_integrated=entry["count"],
        )
        return meta

    async def ingest_frame_now(
        self,
        session_id: str,
        session_dir: Path,
        frame_record: Dict[str, Any],
        *,
        frame_path: Optional[Path] = None,
        explicit_mask: Optional[np.ndarray] = None,
        coverage_pct: float = 0.0,
        broadcaster: Optional[LiveMeshBroadcaster] = None,
    ) -> Optional[Any]:
        """Run bounded visual-hull update and emit `live_mesh_updated` (`stage='hull'`) when due."""
        async with self._sem:
            meta = await asyncio.to_thread(
                self._carve_and_maybe_publish_sync,
                session_id,
                session_dir,
                frame_record,
                frame_path=frame_path,
                explicit_mask=explicit_mask,
                coverage_pct=coverage_pct,
            )
        if meta is not None and broadcaster is not None:
            broadcaster.emit(meta)
        return meta

    def schedule_frame(
        self,
        session_id: str,
        session_dir: Path,
        frame_record: Dict[str, Any],
        *,
        frame_path: Optional[Path] = None,
        explicit_mask: Optional[np.ndarray] = None,
        coverage_pct: float = 0.0,
        broadcaster: Optional[LiveMeshBroadcaster] = None,
    ) -> Optional[asyncio.Task[Any]]:
        """Non-blocking capture-time live hull scheduling with RAM pressure deferral."""
        if self._hull_cls_loader() is None:
            return None
        if not self._has_sufficient_ram():
            self.deferred_low_ram_count += 1
            return None
        pending = self._tasks.setdefault(session_id, set())
        if len(pending) >= 16:
            return None

        async def _run() -> None:
            try:
                await self.ingest_frame_now(
                    session_id,
                    session_dir,
                    frame_record,
                    frame_path=frame_path,
                    explicit_mask=explicit_mask,
                    coverage_pct=coverage_pct,
                    broadcaster=broadcaster,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Live hull task skipped for %s: %s", session_id, exc)

        task = asyncio.create_task(_run())
        pending.add(task)
        task.add_done_callback(lambda t: pending.discard(t))
        return task

    async def drain(self, session_id: str, *, timeout: float = 5.0) -> int:
        pending = list(self._tasks.get(session_id) or ())
        if not pending:
            return 0
        try:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        return len(pending)
