# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded capture-time frame pre-staging and debounced session persistence for streaming scans."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import threading
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from PIL import Image

from backend.lens_calibration import is_lens_profile_physically_valid, preprocess_frame_single_pass
from backend.security import ensure_within_dir

logger = logging.getLogger(__name__)


def _reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}")


def _link_or_copy_file(src: Path, dst: Path) -> str:
    """Zero-cost APFS hardlink with safe copy fallback; never creates symlinks."""
    _reject_symlink(src, src.name)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


def _read_exif_orientation(photo_path: Path) -> int:
    try:
        with Image.open(photo_path) as img:
            return int(img.getexif().get(274, 1) or 1)
    except Exception:
        return 1


def _stage_depth_sidecars_safe(src_photo: Path, dst_photo: Path, *, turned_upright: bool) -> bool:
    """Stage optional `{stem}_depth.{bin,json}` sidecars alongside `dst_photo`."""
    depth_bin = src_photo.with_name(f"{src_photo.stem}_depth.bin")
    depth_json = src_photo.with_name(f"{src_photo.stem}_depth.json")
    if not depth_bin.is_file() or depth_bin.is_symlink():
        return False

    dst_bin = ensure_within_dir(dst_photo.parent, dst_photo.with_name(f"{dst_photo.stem}_depth.bin"))
    _link_or_copy_file(depth_bin, dst_bin)

    if depth_json.is_file() and not depth_json.is_symlink():
        dst_json = ensure_within_dir(dst_photo.parent, dst_photo.with_name(f"{dst_photo.stem}_depth.json"))
        orient = _read_exif_orientation(src_photo) if turned_upright else 1
        if orient != 1:
            try:
                meta = json.loads(depth_json.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and not meta.get("orientation"):
                    meta["orientation"] = orient
                    dst_json.write_text(json.dumps(meta), encoding="utf-8")
                    return True
            except Exception:
                pass
        _link_or_copy_file(depth_json, dst_json)
    return True


def stage_frame_for_recon(
    src_path: Path,
    stage_dir: Path,
    *,
    lens_profile: Optional[Dict[str, Any]] = None,
    max_dim: int = 0,
    enhance_low_light: bool = False,
    enhance_shadows: bool = False,
    strip_apple_makernote: bool = False,
    frame_maybe_dim: bool = False,
    stage_depth_sidecars: bool = True,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Stage one capture frame into `stage_dir` using a fused single-pass or zero-cost hardlink.

    Eliminates triple file open & double JPEG encode when lens undistortion, downscaling,
    low-light CLAHE enhancement, and shadow-only cavity lift are combined.
    """
    _reject_symlink(src_path, "source frame")
    if not src_path.is_file():
        raise FileNotFoundError(f"Frame not found: {src_path.name}")
    _reject_symlink(stage_dir, "recon_input directory")
    stage_dir.mkdir(parents=True, exist_ok=True)

    valid_lens_profile = lens_profile if is_lens_profile_physically_valid(lens_profile) else None
    stage_sig: Dict[str, Any] = {
        "max_dim": max(0, int(max_dim or 0)),
        "has_lens": bool(valid_lens_profile),
        "enhance_low_light": bool(enhance_low_light),
        "enhance_shadows": bool(enhance_shadows),
    }
    if strip_apple_makernote:
        stage_sig["strip_apple_makernote"] = True
    raw_sig = stage_dir / ".stage_sig.json"
    if raw_sig.is_symlink():
        raw_sig.unlink(missing_ok=True)
        overwrite = True
    sig_path = ensure_within_dir(stage_dir, raw_sig)
    if not overwrite and sig_path.is_file():
        try:
            existing_sig = json.loads(sig_path.read_text(encoding="utf-8"))
        except Exception:
            existing_sig = None
        if existing_sig != stage_sig:
            overwrite = True
    elif not sig_path.is_file():
        overwrite = True

    if overwrite:
        tmp_sig = stage_dir / f".stage_sig.{os.getpid()}.{threading.get_ident()}.tmp"
        if not tmp_sig.is_symlink():
            tmp_sig.write_text(json.dumps(stage_sig, sort_keys=True), encoding="utf-8")
            os.replace(tmp_sig, sig_path)

    needs_clean_heic_strip = bool(strip_apple_makernote and src_path.suffix.lower() in (".heic", ".heif"))
    needs_fused_pixel_pass = (
        bool(valid_lens_profile)
        or bool(enhance_low_light and frame_maybe_dim)
        or bool(enhance_shadows)
        or needs_clean_heic_strip
    )
    dst_name = f"{src_path.stem}.jpg" if needs_fused_pixel_pass else src_path.name
    dst_path = ensure_within_dir(stage_dir, stage_dir / dst_name)

    if not overwrite and dst_path.is_file() and not dst_path.is_symlink():
        try:
            if dst_path.stat().st_mtime_ns >= src_path.stat().st_mtime_ns:
                depth_ok = False
                if stage_depth_sidecars:
                    depth_ok = _stage_depth_sidecars_safe(src_path, dst_path, turned_upright=needs_fused_pixel_pass)
                return {
                    "staged_path": dst_path,
                    "method": "cached",
                    "turned_upright": needs_fused_pixel_pass,
                    "depth_staged": depth_ok,
                    "skipped_already_staged": True,
                }
        except OSError:
            pass

    turned_upright = False
    if needs_fused_pixel_pass:
        info = preprocess_frame_single_pass(
            src_path,
            dst_path,
            lens_profile=valid_lens_profile,
            max_dim=max(0, int(max_dim or 0)),
            enhance_low_light=bool(enhance_low_light and frame_maybe_dim),
            enhance_shadows=bool(enhance_shadows),
            force_clean_jpeg=needs_clean_heic_strip,
        )
        if info.get("written") is False:
            orig_dst = ensure_within_dir(stage_dir, stage_dir / src_path.name)
            if dst_path != orig_dst and (dst_path.is_symlink() or dst_path.exists()):
                dst_path.unlink(missing_ok=True)
            dst_path = orig_dst
            method = _link_or_copy_file(src_path, orig_dst)
            turned_upright = False
        else:
            method = str(info.get("method") or "single_pass_fused")
            turned_upright = True
    else:
        method = _link_or_copy_file(src_path, dst_path)

    depth_staged = False
    if stage_depth_sidecars:
        depth_staged = _stage_depth_sidecars_safe(src_path, dst_path, turned_upright=turned_upright)

    return {
        "staged_path": dst_path,
        "method": method,
        "turned_upright": turned_upright,
        "depth_staged": depth_staged,
        "skipped_already_staged": False,
    }


_MIN_PRESTAGE_AVAILABLE_RAM_GB = 3.0


_DARWIN_LIBC: Any = None


def _get_darwin_libc() -> Any:
    """Load macOS libc once with explicit Mach ctypes signatures to prevent port send-right leaks."""
    global _DARWIN_LIBC
    if _DARWIN_LIBC is not None:
        return _DARWIN_LIBC
    libc_name = ctypes.util.find_library("c")
    if not libc_name:
        return None
    libc = ctypes.CDLL(libc_name)
    libc.mach_host_self.argtypes = []
    libc.mach_host_self.restype = ctypes.c_uint32
    libc.mach_task_self.argtypes = []
    libc.mach_task_self.restype = ctypes.c_uint32
    libc.mach_port_deallocate.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    libc.mach_port_deallocate.restype = ctypes.c_int
    libc.host_statistics64.argtypes = [
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    libc.host_statistics64.restype = ctypes.c_int
    _DARWIN_LIBC = libc
    return _DARWIN_LIBC


def _read_darwin_memory_bytes() -> tuple[int, int]:
    """Read (total_bytes, available_bytes) on macOS via mach host_statistics64 with ZERO subprocesses."""
    page_size = int(os.sysconf("SC_PAGE_SIZE"))
    total_bytes = page_size * int(os.sysconf("SC_PHYS_PAGES"))
    libc = _get_darwin_libc()
    if libc is None:
        return total_bytes, 0

    class _VMStat64(ctypes.Structure):
        _fields_ = [
            ("free_count", ctypes.c_uint32),
            ("active_count", ctypes.c_uint32),
            ("inactive_count", ctypes.c_uint32),
            ("wire_count", ctypes.c_uint32),
            ("zero_fill_count", ctypes.c_uint64),
            ("reactivations", ctypes.c_uint64),
            ("pageins", ctypes.c_uint64),
            ("pageouts", ctypes.c_uint64),
            ("faults", ctypes.c_uint64),
            ("cow_faults", ctypes.c_uint64),
            ("lookups", ctypes.c_uint64),
            ("hits", ctypes.c_uint64),
            ("purges", ctypes.c_uint64),
            ("purgeable_count", ctypes.c_uint32),
            ("speculative_count", ctypes.c_uint32),
            ("decompressions", ctypes.c_uint64),
            ("compressions", ctypes.c_uint64),
            ("swapins", ctypes.c_uint64),
            ("swapouts", ctypes.c_uint64),
            ("compressor_page_count", ctypes.c_uint32),
            ("throttled_count", ctypes.c_uint32),
            ("external_page_count", ctypes.c_uint32),
            ("internal_page_count", ctypes.c_uint32),
            ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
        ]

    host_port = int(libc.mach_host_self())
    try:
        vm = _VMStat64()
        count = ctypes.c_uint32(ctypes.sizeof(_VMStat64) // 4)
        # HOST_VM_INFO64 = 4
        rc = libc.host_statistics64(host_port, 4, ctypes.byref(vm), ctypes.byref(count))
        if rc != 0:
            return total_bytes, 0
        avail_pages = int(vm.free_count) + int(vm.inactive_count) + int(vm.speculative_count) + int(vm.purgeable_count)
        avail_bytes = min(total_bytes, max(0, avail_pages * page_size))
        return total_bytes, avail_bytes
    finally:
        if host_port:
            libc.mach_port_deallocate(libc.mach_task_self(), host_port)


def _read_linux_memory_bytes() -> tuple[int, int]:
    """Read (total_bytes, available_bytes) on Linux from /proc/meminfo with ZERO subprocesses."""
    total_kb = 0
    avail_kb = 0
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2:
                    total_kb = int(parts[1])
            elif line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2:
                    avail_kb = int(parts[1])
    return total_kb * 1024, avail_kb * 1024


def get_host_resources() -> Dict[str, Any]:
    """Return lightweight CPU load avg (1/5/15m) and RAM stats (MB) with ZERO subprocess spawns."""
    try:
        l1, l5, l15 = os.getloadavg()
    except (AttributeError, OSError):
        l1, l5, l15 = 0.0, 0.0, 0.0

    total_b = 0
    avail_b = 0
    try:
        if sys.platform == "darwin":
            total_b, avail_b = _read_darwin_memory_bytes()
        elif sys.platform.startswith("linux"):
            total_b, avail_b = _read_linux_memory_bytes()
    except Exception:
        total_b, avail_b = 0, 0

    if total_b <= 0:
        try:
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            phys_pages = int(os.sysconf("SC_PHYS_PAGES"))
            if page_size > 0 and phys_pages > 0:
                total_b = page_size * phys_pages
        except (AttributeError, OSError, ValueError):
            pass

    mb = float(1024 * 1024)
    total_mb = round(total_b / mb, 1) if total_b > 0 else 0.0
    avail_mb = round(avail_b / mb, 1) if avail_b > 0 else 0.0
    used_mb = round(max(0.0, total_mb - avail_mb), 1) if total_mb > 0 and avail_b > 0 else 0.0
    used_pct = round((used_mb / total_mb) * 100.0, 1) if total_mb > 0 and used_mb > 0 else 0.0

    return {
        "load_avg_1m": round(float(l1), 2),
        "load_avg_5m": round(float(l5), 2),
        "load_avg_15m": round(float(l15), 2),
        "ram_total_mb": total_mb,
        "ram_available_mb": avail_mb,
        "ram_used_mb": used_mb,
        "ram_used_pct": used_pct,
    }


def recommended_prestage_workers(host_ram_gb: Optional[float] = None) -> int:
    """Cap capture-time pre-staging workers dynamically for unified-RAM hosts.

    - <= 16 GB RAM (e.g. 16 GB M1 Pro RackMac): <= 2 workers
    - >= 24 GB RAM (e.g. 24 GB M4 Pro): <= 4 workers
    """
    ram_gb = host_ram_gb
    if ram_gb is None:
        res = get_host_resources()
        total_mb = float(res.get("ram_total_mb") or 0.0)
        ram_gb = (total_mb / 1024.0) if total_mb > 0 else 16.0
    cpus = os.cpu_count() or 4
    if ram_gb <= 16.5:
        return max(1, min(2, cpus))
    if ram_gb >= 23.5:
        return max(1, min(4, cpus))
    return max(1, min(3, cpus))


def recommended_live_hull_grid_res(host_ram_gb: Optional[float] = None) -> int:
    """Select bounded Visual Hull voxel grid resolution for host unified RAM.

    - <= 16 GB RAM (e.g. 16 GB M1 Pro RackMac): 96^3
    - >= 24 GB RAM (e.g. 24 GB M4 Pro): 128^3
    """
    ram_gb = host_ram_gb
    if ram_gb is None:
        res = get_host_resources()
        total_mb = float(res.get("ram_total_mb") or 0.0)
        ram_gb = (total_mb / 1024.0) if total_mb > 0 else 16.0
    if ram_gb >= 23.5:
        return 128
    return 96


class CapturePrestageManager:
    """Bounded async capture-time pre-stager so frames land in `recon_input/` during Auto-Scan.

    Automatically defers background pre-staging whenever available host RAM drops below
    `min_available_ram_gb` (default 3.0 GB) to preserve safe server headroom.
    """

    def __init__(
        self,
        *,
        max_workers: Optional[int] = None,
        max_pending_per_session: int = 64,
        host_ram_gb: Optional[float] = None,
        min_available_ram_gb: float = _MIN_PRESTAGE_AVAILABLE_RAM_GB,
        ram_probe_fn: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        eff_workers = int(max_workers) if max_workers is not None else recommended_prestage_workers(host_ram_gb)
        self.max_workers = max(1, eff_workers)
        self.min_available_ram_gb = max(0.0, float(min_available_ram_gb))
        self._ram_probe_fn = ram_probe_fn or get_host_resources
        self._sem = asyncio.Semaphore(self.max_workers)
        self._max_pending = max(4, int(max_pending_per_session))
        self._tasks: Dict[str, set[asyncio.Task[Any]]] = {}
        self.deferred_low_ram_count: int = 0

    def _has_sufficient_ram(self) -> bool:
        if self.min_available_ram_gb <= 0:
            return True
        try:
            info = self._ram_probe_fn() or {}
            avail_mb = float(info.get("ram_available_mb") or 0.0)
            total_mb = float(info.get("ram_total_mb") or 0.0)
            # Only defer when we have a real available-RAM reading below the threshold
            if total_mb > 0 and avail_mb > 0 and avail_mb < (self.min_available_ram_gb * 1024.0):
                return False
        except Exception:
            pass
        return True

    def schedule_frame(
        self,
        session_id: str,
        src_path: Path,
        stage_dir: Path,
        *,
        lens_profile: Optional[Dict[str, Any]] = None,
        max_dim: int = 0,
        enhance_low_light: bool = False,
        enhance_shadows: bool = False,
        frame_maybe_dim: bool = False,
    ) -> Optional[asyncio.Task[Any]]:
        """Enqueue a bounded background pre-stage task without blocking HTTP upload ACK."""
        if not self._has_sufficient_ram():
            self.deferred_low_ram_count += 1
            logger.debug(
                "Deferring capture pre-stage for %s/%s (available RAM < %.1f GB)",
                session_id,
                src_path.name,
                self.min_available_ram_gb,
            )
            return None
        pending = self._tasks.setdefault(session_id, set())
        if len(pending) >= self._max_pending:
            return None

        async def _worker() -> None:
            async with self._sem:
                try:
                    await asyncio.to_thread(
                        stage_frame_for_recon,
                        src_path,
                        stage_dir,
                        lens_profile=lens_profile,
                        max_dim=max_dim,
                        enhance_low_light=enhance_low_light,
                        enhance_shadows=enhance_shadows,
                        frame_maybe_dim=frame_maybe_dim,
                    )
                except Exception as exc:
                    logger.debug("Capture pre-stage skipped for %s/%s: %s", session_id, src_path.name, exc)

        task = asyncio.create_task(_worker())
        pending.add(task)
        task.add_done_callback(lambda t: pending.discard(t))
        return task

    async def drain(self, session_id: str, *, timeout: float = 5.0) -> int:
        """Wait for any in-flight capture pre-stage tasks for `session_id` before recon starts."""
        pending = list(self._tasks.get(session_id) or ())
        if not pending:
            return 0
        try:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=timeout)
        except asyncio.TimeoutError:
            logger.debug("Capture pre-stage drain timed out after %.1fs for %s", timeout, session_id)
        return len(pending)


class DebouncedSessionWriter:
    """Coalesce bursty per-frame `session.json` + coverage radar writes with explicit immediate flush."""

    def __init__(self, *, debounce_s: float = 0.25) -> None:
        self._debounce_s = max(0.0, float(debounce_s))
        self._pending_callbacks: Dict[str, Callable[[], Awaitable[None]]] = {}
        self._timers: Dict[str, asyncio.Task[Any]] = {}
        self._last_flush_ts: Dict[str, float] = {}

    def schedule(self, session_id: str, flush_cb: Callable[[], Awaitable[None]]) -> None:
        """Schedule a coalesced flush for `session_id`."""
        self._pending_callbacks[session_id] = flush_cb
        existing = self._timers.get(session_id)
        if existing is not None and not existing.done():
            return

        async def _delayed() -> None:
            try:
                if self._debounce_s > 0:
                    await asyncio.sleep(self._debounce_s)
                await self.flush(session_id)
            except asyncio.CancelledError:
                pass

        self._timers[session_id] = asyncio.create_task(_delayed())

    async def flush(self, session_id: str) -> bool:
        """Immediately execute any pending coalesced write for `session_id`."""
        timer = self._timers.pop(session_id, None)
        if timer is not None and not timer.done() and timer is not asyncio.current_task():
            timer.cancel()
        cb = self._pending_callbacks.pop(session_id, None)
        if cb is None:
            return False
        await cb()
        self._last_flush_ts[session_id] = time.monotonic()
        return True
