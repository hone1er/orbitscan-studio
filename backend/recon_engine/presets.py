# SPDX-License-Identifier: AGPL-3.0-or-later
"""Curated reconstruction & capture presets for Project HyperMesh."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.recon_engine.contracts import ReconPreset

DEFAULT_PRESET_ID = "cad_precision"

# NOTE: `--cad-fast` (RealityKit `.custom` CustomDetailSpecification) is intentionally
# gated OFF (`cad_fast=False`) on all curated presets due to an Apple RealityKit `.custom`
# high-genus topological noise regression observed in metrology benchmarks. Callers may
# still opt in explicitly via `payload["cad_fast"] = True`.
_PRESET_LIST: List[ReconPreset] = [
    ReconPreset(
        id="draft_15s",
        label="Draft (~15 s)",
        description="Rapid single-ring preview for quick framing, coverage, and fit checks.",
        detail="reduced",
        rings=[25.0],
        shots_per_ring=16,
        max_image_dim=1600,
        max_polys=50_000,
        cad_fast=False,
        dual_pass=False,
        default=False,
        est_seconds_hint="~15–25 s",
    ),
    ReconPreset(
        id="cad_precision",
        label="CAD Precision (Default)",
        description="Balanced 2-ring high-accuracy mesh tuned for fast parametric CAD reverse engineering.",
        detail="raw",
        rings=[20.0, 50.0],
        shots_per_ring=24,
        max_image_dim=4032,
        max_polys=150_000,
        cad_fast=False,
        dual_pass=False,
        default=True,
        est_seconds_hint="~30–60 s",
    ),
    ReconPreset(
        id="extreme_multi",
        label="Extreme Multi-Ring",
        description="Dense evenly spaced 4-ring capture (18°–65° firmware-safe) for deep vertical bores, blind pockets, and micro-features.",
        detail="raw",
        rings=[18.0, 34.0, 50.0, 65.0],
        shots_per_ring=24,
        max_image_dim=4032,
        max_polys=1_000_000,
        cad_fast=False,
        dual_pass=False,
        default=False,
        est_seconds_hint="~60–120 s",
    ),
    ReconPreset(
        id="dual_flip",
        label="Dual-Pass 360° Flip",
        description="Top + upside-down 2-pass capture preset for complete sealed 360° enclosures and underside detail.",
        detail="raw",
        rings=[20.0, 50.0],
        shots_per_ring=20,
        max_image_dim=4032,
        max_polys=500_000,
        cad_fast=False,
        dual_pass=True,
        default=False,
        est_seconds_hint="~45–90 s / pass",
    ),
    ReconPreset(
        id="macro_close_2x",
        label="Macro Close 2x (Focus-Stacked)",
        description=(
            "Close-framed 2x telephoto 3-ring capture with 3-plane focus stacking for "
            "high surface pixel density (~0.06–0.07 mm/px GSD) on small precision parts."
        ),
        detail="raw",
        rings=[18.0, 38.0, 58.0],
        shots_per_ring=24,
        max_image_dim=4032,
        max_polys=500_000,
        cad_fast=False,
        dual_pass=False,
        default=False,
        est_seconds_hint="~75–150 s",
        capture_profile="close_2x_telephoto",
        focus_bracket_count=3,
        zoom_factor=2.0,
    ),
]

RECON_PRESETS: Dict[str, ReconPreset] = {p.id: p for p in _PRESET_LIST}


def list_recon_presets() -> List[Dict[str, Any]]:
    """Return all curated presets as JSON-serializable dicts."""
    return [p.to_dict() for p in _PRESET_LIST]


def get_recon_preset(preset_id: Optional[str]) -> Optional[ReconPreset]:
    """Look up a curated preset by ID (case-insensitive), or return None."""
    if not preset_id:
        return None
    key = str(preset_id).strip().lower()
    return RECON_PRESETS.get(key)


def resolve_recon_preset(preset_id: Optional[str] = None) -> ReconPreset:
    """Resolve `preset_id` to a `ReconPreset`, falling back to `cad_precision`."""
    return get_recon_preset(preset_id) or RECON_PRESETS[DEFAULT_PRESET_ID]
