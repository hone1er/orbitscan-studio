# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast vectorized calibrated Visual Hull / Space Carving preview & coverage-gap detector.

Takes foreground binary masks + calibrated camera poses ``(K, R, t)`` where
``p_cam = R @ p_world + t``, carves a 3D occupancy grid using active-voxel
pruning (typically ``< 0.3 s`` at ``grid_res=96..128`` on Apple Silicon),
extracts a closed triangle mesh via ``skimage.measure.marching_cubes``, packs
OrbitScan's 36-byte ``OSMB`` binary viewport mesh format (matching
``backend/mesh_preview.py`` verbatim), and computes an angular coverage-gap /
blind-spot report ready for Clean-Up Scan active fill.
"""

from __future__ import annotations

from dataclasses import dataclass
import gzip
import math
import struct
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from skimage.measure import marching_cubes

OSMB_MAGIC = b"OSMB"
OSMB_HEADER_STRUCT = struct.Struct("<4sII6f")


@dataclass(frozen=True)
class VisualHullCameraView:
    """Single calibrated view for visual hull carving.

    Camera extrinsics follow standard OpenCV world-to-camera convention:
    ``p_cam = R @ p_world + t`` with optical axis along ``+Z_cam``.
    """

    mask: np.ndarray
    K: np.ndarray
    R: np.ndarray
    t: np.ndarray
    view_id: str = ""

    def optical_center_world(self) -> np.ndarray:
        """Return the camera optical center in world millimeters: ``C = -R^T @ t``."""
        r_mat = np.asarray(self.R, dtype=np.float64).reshape(3, 3)
        t_vec = np.asarray(self.t, dtype=np.float64).reshape(3)
        return -(r_mat.T @ t_vec)


@dataclass(frozen=True)
class CoverageGapBin:
    """Single angular bin in the camera coverage radar."""

    azimuth_deg: float
    elevation_deg: float
    azimuth_range_deg: Tuple[float, float]
    elevation_range_deg: Tuple[float, float]
    view_count: int
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "azimuth_deg": self.azimuth_deg,
            "elevation_deg": self.elevation_deg,
            "azimuth_range_deg": [self.azimuth_range_deg[0], self.azimuth_range_deg[1]],
            "elevation_range_deg": [self.elevation_range_deg[0], self.elevation_range_deg[1]],
            "view_count": self.view_count,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class VisualHullResult:
    """Output of calibrated Visual Hull space carving."""

    vertices: np.ndarray
    faces: np.ndarray
    bounds_mm: np.ndarray
    osmb_bytes: bytes
    voxel_size_mm: float
    grid_res: int
    occupied_voxels: int
    views_used: int
    elapsed_ms: float
    coverage_report: Dict[str, Any]


def pack_osmb(vertices: np.ndarray, faces: np.ndarray, bounds_mm: np.ndarray) -> bytes:
    """Pack indexed triangle mesh into OrbitScan's 36-byte ``OSMB`` binary format.

    Matches ``backend/mesh_preview.py`` verbatim:
    - bytes ``[0..4)``   : magic ``b"OSMB"``
    - bytes ``[4..8)``   : ``uint32`` ``vertex_count``
    - bytes ``[8..12)``  : ``uint32`` ``face_count``
    - bytes ``[12..36)`` : ``float32[6]`` ``[minX, minY, minZ, maxX, maxY, maxZ]``
    - followed by ``float32[3*V]`` vertices and ``uint32[3*F]`` triangle indices.
    """
    verts_f32 = np.ascontiguousarray(vertices, dtype="<f4").reshape(-1, 3)
    faces_u32 = np.ascontiguousarray(faces, dtype="<u4").reshape(-1, 3)
    b = np.asarray(bounds_mm, dtype=np.float64).reshape(2, 3)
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


def unpack_osmb(data: bytes) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Decode OrbitScan ``OSMB`` binary mesh bytes back to ``(vertices_f32, faces_u32, bounds_f32)``."""
    if len(data) < OSMB_HEADER_STRUCT.size:
        raise ValueError("OSMB buffer shorter than 36-byte header")
    magic, v_count, f_count, min_x, min_y, min_z, max_x, max_y, max_z = OSMB_HEADER_STRUCT.unpack_from(data, 0)
    if magic != OSMB_MAGIC:
        raise ValueError(f"Invalid OSMB magic: {magic!r}")
    expected_len = OSMB_HEADER_STRUCT.size + (v_count * 12) + (f_count * 12)
    if len(data) != expected_len:
        raise ValueError(f"OSMB byte length mismatch: expected {expected_len}, got {len(data)}")
    v_start = OSMB_HEADER_STRUCT.size
    v_end = v_start + v_count * 12
    vertices = np.frombuffer(data, dtype="<f4", count=v_count * 3, offset=v_start).reshape(v_count, 3).copy()
    faces = np.frombuffer(data, dtype="<u4", count=f_count * 3, offset=v_end).reshape(f_count, 3).copy()
    if f_count > 0 and (v_count == 0 or int(faces.max()) >= v_count):
        raise ValueError(f"OSMB face index out of range for vertex_count={v_count}")
    bounds = np.array([[min_x, min_y, min_z], [max_x, max_y, max_z]], dtype=np.float32)
    return vertices, faces, bounds


def _decimate_hull_mesh(
    vertices: np.ndarray,
    faces: np.ndarray,
    max_faces: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """Optionally decimate extracted hull mesh to at most ``max_faces`` triangles."""
    if max_faces <= 0 or len(faces) <= max_faces or max_faces < 4:
        return vertices, faces
    try:
        import fast_simplification

        dv, df = fast_simplification.simplify(
            np.asarray(vertices, dtype=np.float64),
            np.asarray(faces, dtype=np.int32),
            target_count=int(max_faces),
            agg=5,
            preserve_border=True,
        )
        if len(dv) >= 3 and 1 <= len(df) < len(faces):
            return np.ascontiguousarray(dv, dtype="<f4"), np.ascontiguousarray(df, dtype="<u4")
    except Exception:
        pass
    return vertices, faces


def _carve_active_points_for_view(
    active_pts: np.ndarray,
    mask_bool: np.ndarray,
    K: np.ndarray,
    R: np.ndarray,
    t: np.ndarray,
) -> np.ndarray:
    """Project ``active_pts`` (M, 3) float32 into a single camera via fused ``P = K @ R`` and return keep mask."""
    h, w = mask_bool.shape
    k32 = np.asarray(K, dtype=np.float32).reshape(3, 3)
    r32 = np.asarray(R, dtype=np.float32).reshape(3, 3)
    t32 = np.asarray(t, dtype=np.float32).reshape(3)

    # Single fused BLAS sgemm: proj[:, 0] = u*z, proj[:, 1] = v*z, proj[:, 2] = z (since K[2] = [0, 0, 1])
    P = k32 @ r32
    kt = k32 @ t32
    proj = active_pts @ P.T
    proj += kt

    z = proj[:, 2]
    valid = z > np.float32(1e-3)
    keep = np.zeros(active_pts.shape[0], dtype=bool)
    if not np.any(valid):
        return keep

    inv_z = np.float32(1.0) / z[valid]
    u = proj[valid, 0] * inv_z
    v = proj[valid, 1] * inv_z
    ui = np.rint(u).astype(np.int32)
    vi = np.rint(v).astype(np.int32)
    in_bounds = (ui >= 0) & (ui < w) & (vi >= 0) & (vi < h)

    inside_mask = np.zeros(ui.size, dtype=bool)
    if np.any(in_bounds):
        inside_mask[in_bounds] = mask_bool[vi[in_bounds], ui[in_bounds]]
    keep[valid] = inside_mask
    return keep


class IncrementalVisualHullSession:
    """Streaming O(active voxels) Visual Hull carver for live capture previews (<15 ms/frame).

    Never stores raw 2D masks or re-carves prior views, keeping memory strictly bounded
    for 16 GB RackMac deployments.
    """

    def __init__(
        self,
        bounds_mm: Sequence[Sequence[float]],
        grid_res: int = 96,
        min_views: int = 1,
        *,
        missed_view_tolerance: int = 0,
        azimuth_bins: int = 12,
        elevation_bands_deg: Sequence[Tuple[float, float]] = ((0.0, 30.0), (30.0, 60.0), (60.0, 90.0)),
    ) -> None:
        res = int(grid_res)
        if res < 16 or res > 192:
            raise ValueError("grid_res must be between 16 and 192 for bounded incremental carving")
        b = np.asarray(bounds_mm, dtype=np.float64).reshape(2, 3)
        if not np.all(np.isfinite(b)) or np.any(b[1] <= b[0]):
            raise ValueError("bounds_mm must be finite [[minX, minY, minZ], [maxX, maxY, maxZ]] with max > min")

        self._bounds = b
        self._grid_res = res
        self._min_views = max(1, int(min_views))
        self._tol = max(0, int(missed_view_tolerance))
        self._azimuth_bins = max(4, int(azimuth_bins))
        self._elevation_bands = tuple(
            (float(lo), float(hi)) for lo, hi in elevation_bands_deg if float(hi) > float(lo)
        ) or ((0.0, 30.0), (30.0, 60.0), (60.0, 90.0))

        extents = b[1] - b[0]
        self._voxel_size_mm = float(np.max(extents) / float(res))
        self._nx = max(8, int(round(extents[0] / self._voxel_size_mm)))
        self._ny = max(8, int(round(extents[1] / self._voxel_size_mm)))
        self._nz = max(8, int(round(extents[2] / self._voxel_size_mm)))
        self._dx = float(extents[0] / self._nx)
        self._dy = float(extents[1] / self._ny)
        self._dz = float(extents[2] / self._nz)

        xs = np.linspace(b[0, 0] + 0.5 * self._dx, b[1, 0] - 0.5 * self._dx, self._nx, dtype=np.float32)
        ys = np.linspace(b[0, 1] + 0.5 * self._dy, b[1, 1] - 0.5 * self._dy, self._ny, dtype=np.float32)
        zs = np.linspace(b[0, 2] + 0.5 * self._dz, b[1, 2] - 0.5 * self._dz, self._nz, dtype=np.float32)

        gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
        self._active_pts = np.stack((gx.ravel(), gy.ravel(), gz.ravel()), axis=1)
        del gx, gy, gz
        self._active_idx = np.arange(self._active_pts.shape[0], dtype=np.int32)
        self._miss_counts: Optional[np.ndarray] = (
            np.zeros(self._active_pts.shape[0], dtype=np.uint16) if self._tol > 0 else None
        )

        self._views_applied = 0
        self._views_ignored = 0
        self._view_centers: List[Tuple[str, np.ndarray, Optional[float], Optional[float]]] = []
        self._per_view_ms: List[float] = []

    @property
    def views_applied(self) -> int:
        return self._views_applied

    @property
    def occupied_voxels(self) -> int:
        return int(self._active_idx.size)

    @property
    def grid_res(self) -> int:
        return self._grid_res

    @property
    def voxel_size_mm(self) -> float:
        return round(self._voxel_size_mm, 4)

    def add_view(
        self,
        mask: np.ndarray,
        K: np.ndarray,
        R_world_to_cam: np.ndarray,
        t_world_to_cam_mm: np.ndarray,
        *,
        arm_deg: Optional[float] = None,
        turntable_deg: Optional[float] = None,
        view_id: str = "",
    ) -> Dict[str, Any]:
        """Incrementally carve active voxels using a single calibrated mask (<15 ms/frame).

        Gracefully ignores empty or all-foreground degenerate masks without wiping the hull.
        """
        t0 = time.perf_counter()
        mask_arr = np.asarray(mask)
        if mask_arr.ndim != 2 or mask_arr.size == 0:
            self._views_ignored += 1
            return {
                "accepted": False,
                "ignored": True,
                "reason": "invalid_mask_shape",
                "views_applied": self._views_applied,
                "occupied_voxels": self.occupied_voxels,
                "pruned_voxels": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "ready": self._views_applied >= self._min_views and self.occupied_voxels > 0,
            }

        mask_bool = mask_arr > 0
        fg_count = int(np.count_nonzero(mask_bool))
        if fg_count == 0:
            self._views_ignored += 1
            return {
                "accepted": False,
                "ignored": True,
                "reason": "empty_mask",
                "views_applied": self._views_applied,
                "occupied_voxels": self.occupied_voxels,
                "pruned_voxels": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "ready": self._views_applied >= self._min_views and self.occupied_voxels > 0,
            }
        if fg_count >= mask_bool.size:
            self._views_ignored += 1
            return {
                "accepted": False,
                "ignored": True,
                "reason": "degenerate_full_mask",
                "views_applied": self._views_applied,
                "occupied_voxels": self.occupied_voxels,
                "pruned_voxels": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "ready": self._views_applied >= self._min_views and self.occupied_voxels > 0,
            }

        k_mat = np.asarray(K, dtype=np.float64).reshape(3, 3)
        r_mat = np.asarray(R_world_to_cam, dtype=np.float64).reshape(3, 3)
        t_vec = np.asarray(t_world_to_cam_mm, dtype=np.float64).reshape(3)
        if not (np.all(np.isfinite(k_mat)) and np.all(np.isfinite(r_mat)) and np.all(np.isfinite(t_vec))):
            self._views_ignored += 1
            return {
                "accepted": False,
                "ignored": True,
                "reason": "non_finite_camera",
                "views_applied": self._views_applied,
                "occupied_voxels": self.occupied_voxels,
                "pruned_voxels": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "ready": self._views_applied >= self._min_views and self.occupied_voxels > 0,
            }

        prev_count = int(self._active_idx.size)
        if prev_count > 0:
            keep = _carve_active_points_for_view(self._active_pts, mask_bool, k_mat, r_mat, t_vec)
            if self._tol == 0:
                new_count = int(np.count_nonzero(keep))
                # Protect against a corrupt/misaligned mask completely annihilating an established hull
                if new_count == 0 and self._views_applied >= 1 and (fg_count / float(mask_bool.size)) < 0.001:
                    self._views_ignored += 1
                    return {
                        "accepted": False,
                        "ignored": True,
                        "reason": "degenerate_tiny_mask",
                        "views_applied": self._views_applied,
                        "occupied_voxels": prev_count,
                        "pruned_voxels": 0,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                        "ready": self._views_applied >= self._min_views and prev_count > 0,
                    }
                if self._views_applied >= 4 and prev_count >= 250 and new_count < max(32, int(0.08 * prev_count)):
                    self._views_ignored += 1
                    return {
                        "accepted": False,
                        "ignored": True,
                        "reason": "outlier_carve_rejected",
                        "views_applied": self._views_applied,
                        "occupied_voxels": prev_count,
                        "pruned_voxels": 0,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                        "ready": self._views_applied >= self._min_views and prev_count > 0,
                    }
                self._active_idx = self._active_idx[keep]
                self._active_pts = self._active_pts[keep]
            else:
                assert self._miss_counts is not None
                self._miss_counts[~keep] += 1
                survive = self._miss_counts <= self._tol
                self._active_idx = self._active_idx[survive]
                self._active_pts = self._active_pts[survive]
                self._miss_counts = self._miss_counts[survive]

        self._views_applied += 1
        c_world = -(r_mat.T @ t_vec)
        vid = view_id or f"view_{self._views_applied - 1:03d}"
        self._view_centers.append((vid, c_world, arm_deg, turntable_deg))

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        self._per_view_ms.append(elapsed_ms)
        cur_count = int(self._active_idx.size)
        return {
            "accepted": True,
            "ignored": False,
            "reason": None,
            "view_index": self._views_applied - 1,
            "views_applied": self._views_applied,
            "occupied_voxels": cur_count,
            "pruned_voxels": max(0, prev_count - cur_count),
            "elapsed_ms": elapsed_ms,
            "ready": self._views_applied >= self._min_views and cur_count > 0,
        }

    def _extract_mesh_arrays(self, max_faces: int = 40000) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        if self._views_applied < self._min_views or self._active_idx.size == 0:
            return (
                np.zeros((0, 3), dtype="<f4"),
                np.zeros((0, 3), dtype="<u4"),
                self._bounds.astype(np.float32),
            )
        vol = np.zeros((self._nx, self._ny, self._nz), dtype=np.uint8)
        vol.ravel()[self._active_idx] = 1
        vol_padded = np.pad(vol, 1, mode="constant", constant_values=0)
        verts_mc, faces_mc, _, _ = marching_cubes(
            vol_padded.astype(np.float32),
            level=0.5,
            spacing=(self._dx, self._dy, self._dz),
        )
        origin = np.array(
            [
                self._bounds[0, 0] - 0.5 * self._dx,
                self._bounds[0, 1] - 0.5 * self._dy,
                self._bounds[0, 2] - 0.5 * self._dz,
            ],
            dtype=np.float32,
        )
        vertices = np.ascontiguousarray(verts_mc.astype(np.float32) + origin[None, :], dtype="<f4")
        faces = np.ascontiguousarray(faces_mc[:, ::-1], dtype="<u4")
        mesh_bounds = np.array([vertices.min(axis=0), vertices.max(axis=0)], dtype=np.float32)
        if max_faces > 0 and len(faces) > max_faces:
            vertices, faces = _decimate_hull_mesh(vertices, faces, max_faces)
        return vertices, faces, mesh_bounds

    def extract_osmb(self, max_faces: int = 40000) -> bytes:
        """Extract current visual hull as OrbitScan 36-byte-header ``OSMB`` binary mesh bytes."""
        vertices, faces, mesh_bounds = self._extract_mesh_arrays(max_faces=max_faces)
        return pack_osmb(vertices, faces, mesh_bounds)

    def extract_osmb_gzip(self, max_faces: int = 40000, compresslevel: int = 1) -> bytes:
        """Extract current visual hull as gzip-compressed ``OSMB`` binary mesh bytes."""
        raw = self.extract_osmb(max_faces=max_faces)
        lvl = max(1, min(9, int(compresslevel)))
        return gzip.compress(raw, compresslevel=lvl)

    def coverage_gaps(self, *, min_views_per_bin: int = 1) -> Dict[str, Any]:
        """Return unobserved azimuth/elevation bins for Clean-Up Scan / active fill."""
        az_n = self._azimuth_bins
        bands = list(self._elevation_bands)
        counts = np.zeros((len(bands), az_n), dtype=np.int32)
        az_step = 360.0 / float(az_n)

        if self._active_pts.size > 0:
            center = np.mean(self._active_pts, axis=0).astype(np.float64)
        else:
            center = 0.5 * (self._bounds[0] + self._bounds[1])

        view_angles: List[Dict[str, Any]] = []
        for vid, c_pos, arm_deg, tt_deg in self._view_centers:
            if arm_deg is not None and tt_deg is not None:
                az_deg = float(tt_deg) % 360.0
                el_deg = float(arm_deg)
            else:
                vec = c_pos - center
                r = float(np.linalg.norm(vec))
                if r < 1e-6:
                    continue
                az_deg = math.degrees(math.atan2(float(vec[1]), float(vec[0]))) % 360.0
                el_deg = math.degrees(math.asin(max(-1.0, min(1.0, float(vec[2]) / r))))

            az_bin = min(az_n - 1, int(((az_deg + 1e-6) % 360.0) // az_step))
            for b_idx, (el_lo, el_hi) in enumerate(bands):
                is_last = b_idx == len(bands) - 1
                if (el_lo - 1e-6 <= el_deg < el_hi - 1e-6) or (is_last and el_lo - 1e-6 <= el_deg <= el_hi + 1e-6):
                    counts[b_idx, az_bin] += 1
                    break
            view_angles.append({
                "view_id": vid,
                "azimuth_deg": round(az_deg, 2),
                "elevation_deg": round(el_deg, 2),
            })

        blind_spots: List[CoverageGapBin] = []
        observed_bins = 0
        total_bins = len(bands) * az_n
        req_views = max(1, int(min_views_per_bin))

        for b_idx, (el_lo, el_hi) in enumerate(bands):
            el_mid = round(0.5 * (el_lo + el_hi), 1)
            for a_idx in range(az_n):
                cnt = int(counts[b_idx, a_idx])
                if cnt >= req_views:
                    observed_bins += 1
                else:
                    az_lo = round(a_idx * az_step, 1)
                    az_hi = round((a_idx + 1) * az_step, 1)
                    az_mid = round(0.5 * (az_lo + az_hi), 1)
                    reason = "unobserved_sector" if cnt == 0 else "under_observed_sector"
                    blind_spots.append(
                        CoverageGapBin(
                            azimuth_deg=az_mid,
                            elevation_deg=el_mid,
                            azimuth_range_deg=(az_lo, az_hi),
                            elevation_range_deg=(el_lo, el_hi),
                            view_count=cnt,
                            reason=reason,
                        )
                    )

        coverage_pct = round((100.0 * observed_bins / max(1, total_bins)), 2)
        recommended_cleanup_targets = [
            {
                "turntable_deg": gap.azimuth_deg,
                "arm_deg": max(15.0, min(85.0, gap.elevation_deg)),
                "reason": gap.reason,
            }
            for gap in blind_spots[:24]
        ]

        return {
            "total_bins": total_bins,
            "observed_bins": observed_bins,
            "blind_spot_count": len(blind_spots),
            "coverage_pct": coverage_pct,
            "azimuth_bins": az_n,
            "elevation_bands_deg": [[lo, hi] for lo, hi in bands],
            "blind_spots": [g.to_dict() for g in blind_spots],
            "recommended_cleanup_targets": recommended_cleanup_targets,
            "view_angles": view_angles,
        }


def _estimate_volume_bounds_mm(views: Sequence[VisualHullCameraView]) -> np.ndarray:
    """Estimate a conservative cubic world bounding box around camera optical-axis convergence."""
    centers = np.stack([v.optical_center_world() for v in views], axis=0)
    # Closest point to all camera rays (least-squares ray intersection)
    A = np.zeros((3, 3), dtype=np.float64)
    b = np.zeros(3, dtype=np.float64)
    eye3 = np.eye(3, dtype=np.float64)
    for v, c in zip(views, centers, strict=True):
        r_mat = np.asarray(v.R, dtype=np.float64).reshape(3, 3)
        # Camera +Z axis in world coordinates
        d = r_mat[2, :]
        d_norm = float(np.linalg.norm(d))
        if d_norm < 1e-8:
            continue
        d = d / d_norm
        proj = eye3 - np.outer(d, d)
        A += proj
        b += proj @ c

    if abs(float(np.linalg.det(A))) > 1e-6:
        target = np.linalg.solve(A, b)
    else:
        target = np.mean(centers, axis=0)

    dists = np.linalg.norm(centers - target[None, :], axis=1)
    med_dist = float(np.median(dists)) if len(dists) > 0 else 200.0
    # Bound extent from median camera distance and widest mask angular span
    half_extent = max(25.0, min(med_dist * 0.65, 300.0))
    return np.array(
        [
            [target[0] - half_extent, target[1] - half_extent, target[2] - half_extent],
            [target[0] + half_extent, target[1] + half_extent, target[2] + half_extent],
        ],
        dtype=np.float64,
    )


def compute_coverage_gaps(
    views: Sequence[VisualHullCameraView],
    *,
    object_center_mm: Optional[np.ndarray] = None,
    azimuth_bins: int = 12,
    elevation_bands_deg: Sequence[Tuple[float, float]] = ((0.0, 30.0), (30.0, 60.0), (60.0, 90.0)),
    min_views_per_bin: int = 1,
) -> Dict[str, Any]:
    """Compute angular camera coverage and blind-spot recommendations for Clean-Up Scan active fill."""
    az_n = max(4, int(azimuth_bins))
    bands = [(float(lo), float(hi)) for lo, hi in elevation_bands_deg if float(hi) > float(lo)]
    if not bands:
        bands = [(0.0, 30.0), (30.0, 60.0), (60.0, 90.0)]

    centers = (
        np.stack([v.optical_center_world() for v in views], axis=0)
        if views
        else np.zeros((0, 3), dtype=np.float64)
    )
    if object_center_mm is not None:
        center = np.asarray(object_center_mm, dtype=np.float64).reshape(3)
    elif len(views) >= 2:
        bounds = _estimate_volume_bounds_mm(views)
        center = 0.5 * (bounds[0] + bounds[1])
    else:
        center = np.zeros(3, dtype=np.float64)

    counts = np.zeros((len(bands), az_n), dtype=np.int32)
    az_step = 360.0 / float(az_n)

    view_angles: List[Dict[str, Any]] = []
    for idx, (view, c_pos) in enumerate(zip(views, centers, strict=True)):
        vec = c_pos - center
        r = float(np.linalg.norm(vec))
        if r < 1e-6:
            continue
        az_deg = math.degrees(math.atan2(float(vec[1]), float(vec[0]))) % 360.0
        el_deg = math.degrees(math.asin(max(-1.0, min(1.0, float(vec[2]) / r))))
        az_bin = min(az_n - 1, int(((az_deg + 1e-6) % 360.0) // az_step))
        for b_idx, (el_lo, el_hi) in enumerate(bands):
            is_last = b_idx == len(bands) - 1
            if (el_lo - 1e-6 <= el_deg < el_hi - 1e-6) or (is_last and el_lo - 1e-6 <= el_deg <= el_hi + 1e-6):
                counts[b_idx, az_bin] += 1
                break
        view_angles.append({
            "view_id": view.view_id or f"view_{idx:03d}",
            "azimuth_deg": round(az_deg, 2),
            "elevation_deg": round(el_deg, 2),
        })

    blind_spots: List[CoverageGapBin] = []
    observed_bins = 0
    total_bins = len(bands) * az_n
    req_views = max(1, int(min_views_per_bin))

    for b_idx, (el_lo, el_hi) in enumerate(bands):
        el_mid = round(0.5 * (el_lo + el_hi), 1)
        for a_idx in range(az_n):
            cnt = int(counts[b_idx, a_idx])
            if cnt >= req_views:
                observed_bins += 1
            else:
                az_lo = round(a_idx * az_step, 1)
                az_hi = round((a_idx + 1) * az_step, 1)
                az_mid = round(0.5 * (az_lo + az_hi), 1)
                reason = "unobserved_sector" if cnt == 0 else "under_observed_sector"
                blind_spots.append(
                    CoverageGapBin(
                        azimuth_deg=az_mid,
                        elevation_deg=el_mid,
                        azimuth_range_deg=(az_lo, az_hi),
                        elevation_range_deg=(el_lo, el_hi),
                        view_count=cnt,
                        reason=reason,
                    )
                )

    coverage_pct = round((100.0 * observed_bins / max(1, total_bins)), 2)
    recommended_cleanup_targets = [
        {
            "turntable_deg": gap.azimuth_deg,
            "arm_deg": max(15.0, min(85.0, gap.elevation_deg)),
            "reason": gap.reason,
        }
        for gap in blind_spots[:24]
    ]

    return {
        "total_bins": total_bins,
        "observed_bins": observed_bins,
        "blind_spot_count": len(blind_spots),
        "coverage_pct": coverage_pct,
        "azimuth_bins": az_n,
        "elevation_bands_deg": [[lo, hi] for lo, hi in bands],
        "blind_spots": [g.to_dict() for g in blind_spots],
        "recommended_cleanup_targets": recommended_cleanup_targets,
        "view_angles": view_angles,
    }


def build_visual_hull_preview(
    views: Sequence[VisualHullCameraView],
    *,
    grid_res: int = 96,
    bounds_mm: Optional[Sequence[Sequence[float]]] = None,
    missed_view_tolerance: int = 0,
    azimuth_bins: int = 12,
    elevation_bands_deg: Sequence[Tuple[float, float]] = ((0.0, 30.0), (30.0, 60.0), (60.0, 90.0)),
) -> VisualHullResult:
    """Carve a calibrated 3D Visual Hull preview mesh and compute angular blind spots.

    Uses active-voxel pruning in float32 so only surviving voxels are projected into
    subsequent cameras (typically <0.3 s at ``grid_res=96..128`` on Apple Silicon).
    """
    t0 = time.perf_counter()
    if len(views) < 2:
        raise ValueError("Visual Hull preview requires at least 2 calibrated camera views")

    res = int(grid_res)
    if res < 16 or res > 256:
        raise ValueError("grid_res must be between 16 and 256")

    tol = max(0, int(missed_view_tolerance))

    if bounds_mm is not None:
        b = np.asarray(bounds_mm, dtype=np.float64).reshape(2, 3)
        if not np.all(np.isfinite(b)) or np.any(b[1] <= b[0]):
            raise ValueError("bounds_mm must be finite [[minX, minY, minZ], [maxX, maxY, maxZ]] with max > min")
    else:
        b = _estimate_volume_bounds_mm(views)

    extents = b[1] - b[0]
    voxel_size_mm = float(np.max(extents) / float(res))
    nx = max(8, int(round(extents[0] / voxel_size_mm)))
    ny = max(8, int(round(extents[1] / voxel_size_mm)))
    nz = max(8, int(round(extents[2] / voxel_size_mm)))

    xs = np.linspace(b[0, 0] + 0.5 * (extents[0] / nx), b[1, 0] - 0.5 * (extents[0] / nx), nx, dtype=np.float32)
    ys = np.linspace(b[0, 1] + 0.5 * (extents[1] / ny), b[1, 1] - 0.5 * (extents[1] / ny), ny, dtype=np.float32)
    zs = np.linspace(b[0, 2] + 0.5 * (extents[2] / nz), b[1, 2] - 0.5 * (extents[2] / nz), nz, dtype=np.float32)

    dx = float(extents[0] / nx)
    dy = float(extents[1] / ny)
    dz = float(extents[2] / nz)

    # Order views to maximize early pruning (pick well-separated azimuths first)
    centers = np.stack([v.optical_center_world() for v in views], axis=0)
    center_mid = 0.5 * (b[0] + b[1])
    # Greedy farthest-point view ordering (O(N^2) for N<=150 takes <0.2 ms, maximizes early carving!)
    order: List[int] = [0]
    used = np.zeros(len(views), dtype=bool)
    used[0] = True
    dirs = centers - center_mid[None, :]
    dir_norms = np.maximum(np.linalg.norm(dirs, axis=1, keepdims=True), 1e-6)
    dirs = dirs / dir_norms
    min_sim = np.abs(dirs @ dirs[0])
    for _ in range(1, len(views)):
        min_sim[used] = 2.0
        nxt = int(np.argmin(min_sim))
        order.append(nxt)
        used[nxt] = True
        sim_n = np.abs(dirs @ dirs[nxt])
        min_sim = np.minimum(min_sim, sim_n)

    # Build active voxel coordinates lazily in float32; prune aggressively after each view
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    active_pts = np.stack((gx.ravel(), gy.ravel(), gz.ravel()), axis=1)  # (M, 3) float32
    del gx, gy, gz
    active_idx = np.arange(active_pts.shape[0], dtype=np.int32)
    miss_counts = np.zeros(active_pts.shape[0], dtype=np.uint16) if tol > 0 else None

    for v_idx in order:
        if active_idx.size == 0:
            break
        view = views[v_idx]
        mask_arr = np.asarray(view.mask)
        if mask_arr.ndim != 2:
            raise ValueError(f"View '{view.view_id or v_idx}' mask must be 2D (H, W)")
        mask_bool = mask_arr > 0
        keep = _carve_active_points_for_view(active_pts, mask_bool, view.K, view.R, view.t)

        if tol == 0:
            active_idx = active_idx[keep]
            active_pts = active_pts[keep]
        else:
            assert miss_counts is not None
            miss_counts[~keep] += 1
            survive = miss_counts <= tol
            active_idx = active_idx[survive]
            active_pts = active_pts[survive]
            miss_counts = miss_counts[survive]

    vol = np.zeros((nx, ny, nz), dtype=np.uint8)
    if active_idx.size > 0:
        vol.ravel()[active_idx] = 1
    occupied = int(active_idx.size)

    if occupied > 0:
        # 1-voxel zero border guarantees closed, watertight marching-cubes isosurface
        vol_padded = np.pad(vol, 1, mode="constant", constant_values=0)
        verts_mc, faces_mc, _, _ = marching_cubes(
            vol_padded.astype(np.float32),
            level=0.5,
            spacing=(dx, dy, dz),
        )
        # Convert padded index coordinates back to world millimeters
        origin = np.array(
            [
                b[0, 0] - 0.5 * dx,
                b[0, 1] - 0.5 * dy,
                b[0, 2] - 0.5 * dz,
            ],
            dtype=np.float32,
        )
        vertices = np.ascontiguousarray(verts_mc.astype(np.float32) + origin[None, :], dtype="<f4")
        # Ensure consistent outward winding for skimage marching_cubes on positive interior
        faces = np.ascontiguousarray(faces_mc[:, ::-1], dtype="<u4")
        mesh_bounds = np.array(
            [vertices.min(axis=0), vertices.max(axis=0)],
            dtype=np.float32,
        )
        obj_center = 0.5 * (mesh_bounds[0].astype(np.float64) + mesh_bounds[1].astype(np.float64))
    else:
        vertices = np.zeros((0, 3), dtype="<f4")
        faces = np.zeros((0, 3), dtype="<u4")
        mesh_bounds = b.astype(np.float32)
        obj_center = center_mid

    osmb_bytes = pack_osmb(vertices, faces, mesh_bounds)
    coverage_report = compute_coverage_gaps(
        views,
        object_center_mm=obj_center,
        azimuth_bins=azimuth_bins,
        elevation_bands_deg=elevation_bands_deg,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return VisualHullResult(
        vertices=vertices,
        faces=faces,
        bounds_mm=mesh_bounds,
        osmb_bytes=osmb_bytes,
        voxel_size_mm=round(voxel_size_mm, 4),
        grid_res=res,
        occupied_voxels=occupied,
        views_used=len(views),
        elapsed_ms=elapsed_ms,
        coverage_report=coverage_report,
    )


__all__ = [
    "CoverageGapBin",
    "IncrementalVisualHullSession",
    "OSMB_HEADER_STRUCT",
    "OSMB_MAGIC",
    "VisualHullCameraView",
    "VisualHullResult",
    "build_visual_hull_preview",
    "compute_coverage_gaps",
    "pack_osmb",
    "unpack_osmb",
]
