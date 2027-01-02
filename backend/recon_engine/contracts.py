# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typed data contracts for OrbitScan Studio's modular reconstruction engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass(frozen=True)
class ReconPreset:
    """Curated capture + reconstruction preset."""

    id: str
    label: str
    description: str
    detail: str
    rings: List[float]
    shots_per_ring: int
    max_image_dim: int
    max_polys: int
    cad_fast: bool
    dual_pass: bool = False
    default: bool = False
    est_seconds_hint: str = ""
    capture_profile: str = "standard_rear_1x"
    focus_bracket_count: int = 1
    zoom_factor: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "detail": self.detail,
            "rings": list(self.rings),
            "shots_per_ring": int(self.shots_per_ring),
            "max_image_dim": int(self.max_image_dim),
            "max_polys": int(self.max_polys),
            "cad_fast": bool(self.cad_fast),
            "dual_pass": bool(self.dual_pass),
            "default": bool(self.default),
            "est_seconds_hint": self.est_seconds_hint,
            "capture_profile": str(self.capture_profile),
            "focus_bracket_count": int(self.focus_bracket_count),
            "zoom_factor": round(float(self.zoom_factor), 2),
        }


@dataclass(frozen=True)
class EngineCapabilities:
    """Capabilities reported by `orbitscan-engine --check` (ABI v1 & v2 compatible)."""

    ready: bool = False
    abi: int = 1
    custom_detail_supported: bool = False
    vision_masking: bool = False
    cad_fast_supported: bool = False
    export_poses_supported: bool = False
    checkpoint_supported: bool = False
    hypermesh_metal_supported: bool = False
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ready": bool(self.ready),
            "abi": int(self.abi),
            "custom_detail_supported": bool(self.custom_detail_supported),
            "vision_masking": bool(self.vision_masking),
            "cad_fast_supported": bool(self.cad_fast_supported),
            "export_poses_supported": bool(self.export_poses_supported),
            "checkpoint_supported": bool(self.checkpoint_supported),
            "hypermesh_metal_supported": bool(self.hypermesh_metal_supported),
        }


def parse_engine_capabilities(payload: Any, *, ready_fallback: bool = False) -> EngineCapabilities:
    """Normalize `--check` JSON output from ABI v1 or ABI v2 `orbitscan-engine` binaries."""
    if not isinstance(payload, dict):
        return EngineCapabilities(ready=bool(ready_fallback))
    raw_abi = payload.get("abi") if payload.get("abi") is not None else payload.get("abi_version")
    try:
        abi = max(1, int(raw_abi)) if raw_abi is not None else 1
    except (TypeError, ValueError):
        abi = 1
    custom_detail = bool(payload.get("custom_detail_supported") or abi >= 2)
    vision_masking = bool(
        payload.get("vision_masking")
        or payload.get("vision_masking_supported")
        or payload.get("vision_foreground_masking")
        or payload.get("supports_vision_masking")
    )
    ready = bool(
        payload.get("ready")
        if payload.get("ready") is not None
        else (payload.get("supported") if payload.get("supported") is not None else ready_fallback)
    )
    return EngineCapabilities(
        ready=ready,
        abi=abi,
        custom_detail_supported=custom_detail,
        vision_masking=vision_masking,
        cad_fast_supported=bool(payload.get("cad_fast_supported") or custom_detail or abi >= 2),
        export_poses_supported=bool(payload.get("export_poses_supported") or abi >= 2),
        checkpoint_supported=bool(payload.get("checkpoint_supported") or abi >= 2),
        hypermesh_metal_supported=bool(
            payload.get("hypermesh_metal_supported") or payload.get("hypermesh_supported")
        ),
        raw=dict(payload),
    )


@dataclass(frozen=True)
class LiveMeshMeta:
    """Metadata header for a streamed progressive `OSMB` live preview mesh."""

    session_id: str
    seq: int
    etag: str
    vertex_count: int
    face_count: int
    stage: str = "carving"
    coverage_pct: float = 0.0
    frames_integrated: int = 0
    raw_size: int = 0
    gz_size: int = 0
    updated_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "seq": int(self.seq),
            "etag": self.etag,
            "vertex_count": int(self.vertex_count),
            "face_count": int(self.face_count),
            "stage": self.stage,
            "coverage_pct": round(float(self.coverage_pct), 1),
            "frames_integrated": int(self.frames_integrated),
            "raw_size": int(self.raw_size),
            "gz_size": int(self.gz_size),
            "updated_at": self.updated_at,
        }


@dataclass
class ReconTimings:
    """Structured per-stage timing & memory telemetry persisted on every reconstruction job."""

    t_stage_s: float = 0.0
    t_recon_s: float = 0.0
    t_post_s: float = 0.0
    t_total_s: float = 0.0
    engine_stage_timings_ms: Dict[str, float] = field(default_factory=dict)
    peak_rss_mb: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        clean_ms: Dict[str, float] = {}
        for k, v in (self.engine_stage_timings_ms or {}).items():
            try:
                clean_ms[str(k)] = round(float(v), 2)
            except (TypeError, ValueError):
                continue
        return {
            "t_stage_s": round(max(0.0, float(self.t_stage_s)), 3),
            "t_recon_s": round(max(0.0, float(self.t_recon_s)), 3),
            "t_post_s": round(max(0.0, float(self.t_post_s)), 3),
            "t_total_s": round(max(0.0, float(self.t_total_s)), 3),
            "engine_stage_timings_ms": clean_ms,
            "peak_rss_mb": round(max(0.0, float(self.peak_rss_mb)), 2),
        }
