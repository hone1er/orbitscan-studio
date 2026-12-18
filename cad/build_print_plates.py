#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""
OrbitScan Studio — Automatic Multi-Plate .3mf Print Packer
==========================================================

Packs every required STL for a chosen OrbitScan hardware variant onto
non-overlapping, support-free 3D printer build plates (`.3mf` files)
compatible with Bambu Studio, OrcaSlicer, PrusaSlicer, SuperSlicer, and Cura.

Features:
- Manual and full (motorized) kits include every printed part of that build and nothing else. Full kits carry the
  parts for both turntable motors, marked as such in the guide.
- Upgrade kits hold only what a finished manual kit still needs: the full kit minus the manual kit.
- Automatically duplicates multi-copy parts (`x2`, `x4`, `x8` wedges, rails,
  roller pods, arm segments, crossbars) with clear object names.
- Automatically drops every mesh flat onto `Z = 0.00 mm` and packs parts using
  a deterministic 2D MaxRects bin packer with configurable part spacing and
  bed edge margins (testing 0° and 90° XY rotation).
- Nests large copies head to tail when two do not fit side by side.
- Verifies that no two parts touch and that every part lies inside the bed before writing each `.3mf`.
- Generates a human-readable `PRINT_GUIDE.md` per variant with exact plate
  contents, filament estimates, and slicer settings.

Usage:
    # Re-generate universal 220x220 mm plates for all six kits:
    .venv/bin/python cad/build_print_plates.py --variant all --bed 220x220

    # Pack the manual XL kit for a Bambu Lab H2D / H2C (325x320 mm):
    .venv/bin/python cad/build_print_plates.py --variant xl_manual_zero_hw --bed 325x320 --out /tmp/xl_h2d
"""

from __future__ import annotations

import argparse
import io
import json
import math
import re
import shutil
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

import manifold3d as m3d
import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parent.parent
CAD_DIR = ROOT / "cad"
DEFAULT_OUT_DIR = CAD_DIR / "print_plates"
GUIDES_DIR = CAD_DIR / "assembly_guides"
_GUIDE_IMAGE = r"!\[[^\]\n]*\]\(([^)\n]+)\)"

DEFAULT_BED_X_MM = 220.0
DEFAULT_BED_Y_MM = 220.0
DEFAULT_BED_Z_MM = 220.0
DEFAULT_SPACING_MM = 6.0
DEFAULT_MARGIN_MM = 4.0

# ─────────────────────────────────────────────────────────────────────────────
# Variant definitions — exact STL membership and print quantities per edition
# ─────────────────────────────────────────────────────────────────────────────

_STD_MATS = [
    "assets/calibration_mats/orbitscan_mat_standard_letter.pdf",
    "assets/calibration_mats/orbitscan_mat_standard_a4.pdf",
]
_XL_MATS = [
    "assets/calibration_mats/orbitscan_mat_xl_450_letter.pdf",
    "assets/calibration_mats/orbitscan_mat_xl_450_a4.pdf",
    "assets/calibration_mats/orbitscan_mat_xl_450_poster.pdf",
]
# Parts only the motors and electronics need. Everything else is shared, which is what makes the manual kits upgradable.
_MOTOR_ONLY = {
    "01b_stepper_bridge_plate.stl",
    "01c_nema17_drop_spacer.stl",
    "03a_pinion_16t_28byj48.stl",
    "03b_pinion_16t_nema17.stl",
    "07_electronics_pod.stl",
    "07b_xl_pod_extension_arm.stl",
    "08_ball_cage_6mm_x16.stl",
    "09_nema17_riser_feet.stl",
    "11_optical_led_ring_mount.stl",
    "11_xl_optical_led_ring_mount.stl",
    "12_electronics_pod_lid.stl",
    "13_pinion_gear_shroud.stl",
    "14_servo_rear_cap.stl",
    "14_xl_nema17_rear_collar.stl",
}

VARIANTS: Dict[str, Dict[str, Any]] = {
    "compact_manual_zero_hw": {
        "id": "compact_manual_zero_hw",
        "name": "Manual Upgradable Lazy Susan, Standard (202 mm)",
        "short_name": "Manual Upgradable, Standard (202 mm)",
        "cad_subdir": "motorized_rig",
        "manifest": "cad/motorized_rig/build_manifest.json",
        "mat_pdfs": _STD_MATS,
        "hardware_status": "simulated",
        "summary": "All parts for a hand-turned 202 mm turntable with a phone arm that locks at 15, 30, 45 and 60°. Everything is printed, including the pins: nothing to buy. Motors can be added later without reprinting the frame.",
        "exclude_files": _MOTOR_ONLY,
        "slicer_notes": "0.20 mm layers · 4 walls · 20% gyroid · no supports · PLA+ or PETG. Print plate 1 (fit test) first.",
    },
    "xl_manual_zero_hw": {
        "id": "xl_manual_zero_hw",
        "name": "Manual Upgradable Lazy Susan, XL (520 mm)",
        "short_name": "Manual Upgradable, XL (520 mm)",
        "cad_subdir": "autorig_xl",
        "manifest": "cad/autorig_xl/build_manifest.json",
        "mat_pdfs": _XL_MATS,
        "hardware_status": "simulated",
        "summary": "All parts for a hand-turned 520 mm turntable for parts up to 450 mm, on six printed rollers, with a phone arm that locks at 15, 30, 45 and 60°. Everything is printed, including the pins: nothing to buy. Steel M4 bolts can replace the pins for a stiffer arm. Motors can be added later without reprinting the frame.",
        "exclude_files": _MOTOR_ONLY,
        "slicer_notes": "0.20 mm layers · 4 walls · 20% gyroid · no supports · PLA+ or PETG. Print plate 1 (fit test) first.",
    },
    "lazy_susan_bearing": {
        "id": "lazy_susan_bearing",
        "name": "Manual Lazy Susan (608ZZ Bearing + 6mm BBs)",
        "short_name": "Manual Lazy Susan (Bearing)",
        "cad_subdir": "lazy_susan",
        "manifest": "cad/lazy_susan/build_manifest.json",
        "mat_pdfs": [
            "assets/calibration_mats/orbitscan_mat_standard_letter.pdf",
            "assets/calibration_mats/orbitscan_mat_standard_a4.pdf",
        ],
        "hardware_status": "ready",
        "summary": "Zero-electronics manual turntable with 608ZZ center bearing, 16× 6 mm steel balls/BBs, and 24-position (15°) click detents.",
        "exclude_files": {
            "03_glide_ring_zero_hw.stl",
            "04_bushing_608_zero_hw.stl",
        },
        "slicer_notes": "0.20 mm layer height · 3 walls · 15–20% gyroid infill · 0 supports · PLA or PETG.",
    },
    "lazy_susan_zero_hw": {
        "id": "lazy_susan_zero_hw",
        "name": "Manual Lazy Susan ($0 Hardware · 100% Printable)",
        "short_name": "Manual Lazy Susan ($0 HW)",
        "cad_subdir": "lazy_susan",
        "manifest": "cad/lazy_susan/build_manifest.json",
        "mat_pdfs": [
            "assets/calibration_mats/orbitscan_mat_standard_letter.pdf",
            "assets/calibration_mats/orbitscan_mat_standard_a4.pdf",
        ],
        "hardware_status": "ready",
        "summary": "100% 3D-printable manual turntable using a printable glide ring and 608 bushing (no metal hardware needed).",
        "exclude_files": {
            "06_ball_cage_6mm_x16.stl",
        },
        "slicer_notes": "0.20 mm layer height (0.16 mm recommended for glide ring & bushing) · 3 walls · 15–20% infill · 0 supports.",
    },
    "compact_motorized": {
        "id": "compact_motorized",
        "docs": ["cad/motorized_rig/BOM_AND_WIRING.md", "docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md"],
        "name": "Full Motorized Lazy Susan, Standard (202 mm)",
        "short_name": "Full Motorized, Standard (202 mm)",
        "cad_subdir": "motorized_rig",
        "manifest": "cad/motorized_rig/build_manifest.json",
        "mat_pdfs": _STD_MATS,
        "hardware_status": "wip_untested",
        "summary": "All parts for a 202 mm scanner that turns and tilts by itself: 28BYJ-48 or NEMA 17 turntable drive and a DS3225/DS3235 tilt servo. Includes the printed parts for both turntable motors, all pins and printed bearings.",
        "exclude_files": {"17_manual_servo_bay_adapter.stl", "08_ball_cage_6mm_x16.stl"},  # the printed glide ring replaces the balls
        "optional_files": {
            "03a_pinion_16t_28byj48.stl": "28BYJ-48 motor only",
            "01c_nema17_drop_spacer.stl": "NEMA 17 motor only",
            "03b_pinion_16t_nema17.stl": "NEMA 17 motor only",
            "09_nema17_riser_feet.stl": "NEMA 17 motor only",
            "11_optical_led_ring_mount.stl": "optional light ring",
        },
        "slicer_notes": "0.20 mm layers · 4 walls · 20-25% gyroid · no supports · PETG for parts next to motors, PLA+ or PETG elsewhere. Print plate 1 (fit test) first.",
    },
    "xl_motorized": {
        "id": "xl_motorized",
        "docs": ["cad/autorig_xl/BOM_AND_WIRING.md", "docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md"],
        "name": "Full Motorized Lazy Susan, XL (520 mm)",
        "short_name": "Full Motorized, XL (520 mm)",
        "cad_subdir": "autorig_xl",
        "manifest": "cad/autorig_xl/build_manifest.json",
        "mat_pdfs": _XL_MATS,
        "hardware_status": "wip_untested",
        "summary": "All parts for a 520 mm scanner, for objects up to 450 mm, that turns and tilts by itself: NEMA 17 turntable drive (recommended; 28BYJ-48 parts are included) and a geared NEMA 17 tilt drive. Includes all pins, rollers and printed bearings.",
        "exclude_files": {"08_ball_cage_6mm_x16.stl"},  # the printed glide ring replaces the balls
        "optional_files": {
            "03a_pinion_16t_28byj48.stl": "28BYJ-48 motor only",
            "01c_nema17_drop_spacer.stl": "NEMA 17 motor only",
            "03b_pinion_16t_nema17.stl": "NEMA 17 motor only",
            "09_nema17_riser_feet.stl": "NEMA 17 motor only",
            "11_xl_optical_led_ring_mount.stl": "optional light ring",
        },
        "slicer_notes": "0.20 mm layers · 4 walls · 20-25% gyroid · no supports · PETG for parts next to motors, PLA+ or PETG elsewhere. Print plate 1 (fit test) first.",
    },
}


def _upgrade(size: str, full: str, manual: str, summary: str) -> Dict[str, Any]:
    """An upgrade kit is the full kit minus the manual kit. load_variant_parts works out the list, so it cannot drift."""
    return {
        **VARIANTS[full],
        "id": f"{full.split('_')[0]}_upgrade",
        "name": f"Motor Upgrade for the Manual Lazy Susan, {size}",
        "short_name": f"Upgrade, {size}",
        "summary": summary,
        "upgrade_from": manual,
        "full_kit": full,
        "mat_pdfs": [],  # came with the manual kit
        "slicer_notes": "0.20 mm layers · 4 walls · 20-25% gyroid · no supports · PETG for parts next to motors, PLA+ or PETG elsewhere. Use the slicer corrections you found with the manual kit's fit test.",
    }


VARIANTS["compact_upgrade"] = _upgrade(
    "Standard (202 mm)", "compact_motorized", "compact_manual_zero_hw",
    "Add-on: only the extra parts that motorize a finished Manual Upgradable, Standard. Not a complete turntable. Has the parts for both turntable motors.",
)
VARIANTS["xl_upgrade"] = _upgrade(
    "XL (520 mm)", "xl_motorized", "xl_manual_zero_hw",
    "Add-on: only the extra parts that motorize a finished Manual Upgradable, XL. Not a complete turntable. Has the parts for both turntable motors.",
)

# The six kits shown in the app. The older standalone turntables have no phone arm, so they stay hidden.
VARIANT_ORDER = [
    "compact_manual_zero_hw",
    "xl_manual_zero_hw",
    "compact_motorized",
    "xl_motorized",
    "compact_upgrade",
    "xl_upgrade",
]

# Kit names from before the two motor options were merged into one kit per size
VARIANT_ALIASES = {
    "compact_standard": "compact_motorized",
    "compact_silent_pro": "compact_motorized",
    "xl_standard": "xl_motorized",
    "xl_dual_stepper": "xl_motorized",
}


def resolve_variant(variant_id: str) -> str:
    return VARIANT_ALIASES.get(variant_id, variant_id)


@dataclass
class PartSpec:
    filename: str
    stl_path: Path
    qty: int
    dims_mm: Tuple[float, float, float]
    grams_each: float
    description: str


@dataclass
class PlacedInstance:
    part: PartSpec
    copy_index: int  # 1-based
    instance_name: str
    x_mm: float  # lower-left corner on bed
    y_mm: float
    w_mm: float  # footprint along X after rotation
    h_mm: float  # footprint along Y after rotation
    z_mm: float
    rot_deg: float  # counter-clockwise about Z
    nest_id: int = 0  # parts of one nested pair share a number; their boxes overlap, their outlines do not


@dataclass
class PackedPlate:
    plate_number: int
    bed_x_mm: float
    bed_y_mm: float
    items: List[PlacedInstance] = field(default_factory=list)

    @property
    def total_grams(self) -> float:
        return round(sum(it.part.grams_each for it in self.items), 1)

    @property
    def max_z_mm(self) -> float:
        return round(max((it.z_mm for it in self.items), default=0.0), 1)

    @property
    def part_summary(self) -> List[Dict[str, Any]]:
        counts: Dict[str, Dict[str, Any]] = {}
        for it in self.items:
            fn = it.part.filename
            if fn not in counts:
                counts[fn] = {
                    "filename": fn,
                    "qty_on_plate": 0,
                    "grams_each": round(it.part.grams_each, 1),
                    "dims_mm": [round(v, 1) for v in it.part.dims_mm],
                    "description": it.part.description,
                }
            counts[fn]["qty_on_plate"] += 1
        return list(counts.values())


# ─────────────────────────────────────────────────────────────────────────────
# Manifest loading & variant part resolution
# ─────────────────────────────────────────────────────────────────────────────

def load_variant_parts(
    variant_id: str,
    *,
    extra_exclude_files: Optional[set[str]] = None,
) -> List[PartSpec]:
    variant_id = resolve_variant(variant_id)
    if variant_id not in VARIANTS:
        raise ValueError(f"Unknown variant '{variant_id}'. Valid: {', '.join(VARIANT_ORDER)}")
    meta = VARIANTS[variant_id]
    if "upgrade_from" in meta:
        have = {p.filename: p.qty for p in load_variant_parts(meta["upgrade_from"])}
        extra = [replace(p, qty=p.qty - have.get(p.filename, 0)) for p in load_variant_parts(meta["full_kit"])]
        out = [p for p in extra if p.qty > 0]
        if extra_exclude_files:
            out = [p for p in out if p.filename not in extra_exclude_files]
        return out
    manifest_path = ROOT / meta["manifest"]
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    exclude = set(meta.get("exclude_files", set()))
    if extra_exclude_files:
        exclude |= set(extra_exclude_files)
    specs: List[PartSpec] = []

    for entry in data.get("parts", []):
        fn = entry["filename"]
        if fn in exclude:
            continue
        stl_path = ROOT / entry["file"]
        if not stl_path.is_file():
            raise FileNotFoundError(f"STL listed in manifest not found: {stl_path}")
        qty = int(entry.get("qty", 1) or 1)
        dims = entry.get("dimensions_mm") or [0.0, 0.0, 0.0]
        # Fitted to Bambu Studio slices of the manual and full kits (4 walls, 20% gyroid, PLA): within 1% per kit
        mesh = _load_normalized_mesh(stl_path, {})
        grams_each = round(0.105 * mesh.area / 100.0 + 0.27 * mesh.volume / 1000.0, 2)
        specs.append(
            PartSpec(
                filename=fn,
                stl_path=stl_path,
                qty=qty,
                dims_mm=(float(dims[0]), float(dims[1]), float(dims[2])),
                grams_each=grams_each,
                description=str(entry.get("description", "")),
            )
        )
    return specs


# ─────────────────────────────────────────────────────────────────────────────
# Deterministic 2D MaxRects Bin Packer (0° / 90° XY rotation, strict clearance)
# ─────────────────────────────────────────────────────────────────────────────

class _MaxRectsBin:
    """Single 2D build-plate bin using Best-Short-Side-Fit MaxRects."""

    def __init__(self, width: float, height: float, spacing: float) -> None:
        self.width = float(width)
        self.height = float(height)
        self.spacing = float(spacing)
        # Free rectangles stored as (x, y, w, h)
        self.free_rects: List[Tuple[float, float, float, float]] = [(0.0, 0.0, self.width, self.height)]
        self.used_rects: List[Tuple[float, float, float, float]] = []

    def try_place(self, pw: float, ph: float) -> Optional[Tuple[float, float, float, float, int]]:
        best_score: Optional[Tuple[float, float, float, float]] = None
        best_choice: Optional[Tuple[float, float, float, float, int]] = None

        candidates = [(pw, ph, 0)]
        if abs(pw - ph) > 1e-3:
            candidates.append((ph, pw, 90))

        for cw, ch, rot in candidates:
            for fx, fy, fw, fh in self.free_rects:
                if cw <= fw + 1e-6 and ch <= fh + 1e-6:
                    leftover_x = fw - cw
                    leftover_y = fh - ch
                    short_side = min(leftover_x, leftover_y)
                    long_side = max(leftover_x, leftover_y)
                    score = (short_side, long_side, fy, fx)
                    if best_score is None or score < best_score:
                        best_score = score
                        best_choice = (fx, fy, cw, ch, rot)

        if best_choice is None:
            return None

        px, py, cw, ch, rot = best_choice
        # Reserve part footprint + spacing halo on right/top edges (also protect left/bottom via halo)
        reserved = (px, py, cw + self.spacing, ch + self.spacing)
        self._split_free_rects(reserved)
        self._prune_free_rects()
        self.used_rects.append((px, py, cw, ch))
        return best_choice

    def _split_free_rects(self, used: Tuple[float, float, float, float]) -> None:
        ux, uy, uw, uh = used
        ux2, uy2 = ux + uw, uy + uh
        new_free: List[Tuple[float, float, float, float]] = []
        eps = 1e-6
        for fx, fy, fw, fh in self.free_rects:
            fx2, fy2 = fx + fw, fy + fh
            if ux >= fx2 - eps or ux2 <= fx + eps or uy >= fy2 - eps or uy2 <= fy + eps:
                new_free.append((fx, fy, fw, fh))
                continue
            # Left strip
            if ux > fx + eps:
                new_free.append((fx, fy, ux - fx, fh))
            # Right strip
            if ux2 < fx2 - eps:
                new_free.append((ux2, fy, fx2 - ux2, fh))
            # Bottom strip
            if uy > fy + eps:
                new_free.append((fx, fy, fw, uy - fy))
            # Top strip
            if uy2 < fy2 - eps:
                new_free.append((fx, uy2, fw, fy2 - uy2))
        self.free_rects = new_free

    def _prune_free_rects(self) -> None:
        pruned: List[Tuple[float, float, float, float]] = []
        n = len(self.free_rects)
        eps = 1e-6
        for i in range(n):
            ax, ay, aw, ah = self.free_rects[i]
            if aw < 2.0 or ah < 2.0:
                continue
            contained = False
            for j in range(n):
                if i == j:
                    continue
                bx, by, bw, bh = self.free_rects[j]
                if (
                    ax >= bx - eps
                    and ay >= by - eps
                    and ax + aw <= bx + bw + eps
                    and ay + ah <= by + bh + eps
                ):
                    contained = True
                    break
            if not contained:
                pruned.append((ax, ay, aw, ah))
        self.free_rects = pruned


def _part_outline(stl_path: Path) -> m3d.CrossSection:
    mesh = _load_normalized_mesh(stl_path, {})
    return m3d.Manifold(m3d.Mesh(np.asarray(mesh.vertices, dtype=np.float32), np.asarray(mesh.faces, dtype=np.uint32))).project()


def _nest_pair(sp: PartSpec, spacing: float, bed_x: float, bed_y: float) -> Optional[Tuple[float, float, List[Tuple[float, float, float, float, float]]]]:
    """Two copies head to tail, turned to fit the bed: (width, depth, [(x, y, w, h, rotation), ...]), or None."""
    outline = _part_outline(sp.stl_path)
    grown = outline.offset(spacing, m3d.JoinType.Round)
    c = (sp.dims_mm[0] / 2.0, sp.dims_mm[1] / 2.0)
    turned = outline.translate([-c[0], -c[1]]).rotate(180.0).translate(c)
    best: Optional[Tuple[float, float, List[Tuple[float, float, float, float, float]]]] = None
    for deg in range(0, 360, 5):
        ux, uy = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        lo, hi = 0.0, 2.0 * max(sp.dims_mm[:2]) + spacing
        while hi - lo > 0.05:
            mid = (lo + hi) / 2.0
            if (grown ^ turned.translate([ux * mid, uy * mid])).area() > 0.0:
                lo = mid
            else:
                hi = mid
        second = turned.translate([ux * hi, uy * hi])
        for rot in range(0, 90, 3):
            boxes = [cs.rotate(float(rot)).bounds() for cs in (outline, second)]
            x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
            w, d = max(b[2] for b in boxes) - x0, max(b[3] for b in boxes) - y0
            if w <= bed_x and d <= bed_y and (best is None or w * d < best[0] * best[1]):
                best = (w, d, [(b[0] - x0, b[1] - y0, b[2] - b[0], b[3] - b[1], r) for b, r in zip(boxes, (float(rot), float(rot + 180)), strict=True)])
    return best


def _outline(it: PlacedInstance) -> m3d.CrossSection:
    cs = _part_outline(it.part.stl_path).rotate(float(it.rot_deg))
    b = cs.bounds()
    return cs.translate([it.x_mm - b[0], it.y_mm - b[1]])


def pack_variant_plates(
    variant_id: str,
    bed_x_mm: float = DEFAULT_BED_X_MM,
    bed_y_mm: float = DEFAULT_BED_Y_MM,
    bed_z_mm: float = DEFAULT_BED_Z_MM,
    spacing_mm: float = DEFAULT_SPACING_MM,
    margin_mm: float = DEFAULT_MARGIN_MM,
    extra_exclude_files: Optional[set[str]] = None,
) -> List[PackedPlate]:
    """Pack all required instances of `variant_id` into non-overlapping plates."""
    specs = load_variant_parts(variant_id, extra_exclude_files=extra_exclude_files)

    # Expand multi-copy parts into individual instances
    instances: List[Tuple[PartSpec, int, str]] = []
    for sp in specs:
        stem = sp.filename[:-4] if sp.filename.lower().endswith(".stl") else sp.filename
        for idx in range(1, sp.qty + 1):
            label = f"{stem}_{idx}of{sp.qty}" if sp.qty > 1 else stem
            instances.append((sp, idx, label))

    # The fit test goes first, alone on plate 1. The rest is sorted by footprint, largest first, to pack well.
    instances.sort(
        key=lambda item: (
            not item[0].filename.startswith("00_"),
            -(item[0].dims_mm[0] * item[0].dims_mm[1]),
            -max(item[0].dims_mm[0], item[0].dims_mm[1]),
            item[0].filename,
            item[1],
        )
    )

    usable_x = float(bed_x_mm) - 2.0 * float(margin_mm)
    usable_y = float(bed_y_mm) - 2.0 * float(margin_mm)
    if usable_x <= 10.0 or usable_y <= 10.0:
        raise ValueError(f"Bed dimensions {bed_x_mm}x{bed_y_mm} mm too small after {margin_mm} mm margin")

    bins: List[_MaxRectsBin] = []
    plates: List[PackedPlate] = []
    reserved = 0  # plates that take no more parts

    # Big parts that do not fit side by side may still fit head to tail (the XL platter wedges on a 300 mm bed)
    pairs: Dict[str, Tuple[float, float, List[Tuple[float, float, float, float, float]]]] = {}
    for sp in specs:
        w, d, _ = sp.dims_mm
        if sp.qty >= 2 and min(w, d) > 100.0 and 2.0 * min(w, d) + spacing_mm > max(usable_x, usable_y):
            nested = _nest_pair(sp, spacing_mm, usable_x, usable_y)
            if nested:
                pairs[sp.filename] = nested
    units: List[Tuple[PartSpec, List[Tuple[int, str]]]] = []
    for sp, copy_idx, label in instances:
        if sp.filename in pairs and units and units[-1][0] is sp and len(units[-1][1]) == 1:
            units[-1][1].append((copy_idx, label))
        else:
            units.append((sp, [(copy_idx, label)]))

    for nest_id, (sp, copies) in enumerate(units, start=1):
        pw, ph, pz = sp.dims_mm
        spots = [(0.0, 0.0, pw, ph, 0.0)]
        if len(copies) == 2:
            pw, ph, spots = pairs[sp.filename]
        if pz > bed_z_mm + 1e-6:
            raise ValueError(
                f"Part {sp.filename} height {pz:.1f} mm exceeds printer Z height {bed_z_mm:.1f} mm"
            )

        # Check if part fits within usable bed (or full bed with tighter margin for 209.5mm parts on 220mm beds)
        fits_usable = (pw <= usable_x + 1e-6 and ph <= usable_y + 1e-6) or (
            ph <= usable_x + 1e-6 and pw <= usable_y + 1e-6
        )
        fits_full = (pw <= bed_x_mm - 2.0 and ph <= bed_y_mm - 2.0) or (
            ph <= bed_x_mm - 2.0 and pw <= bed_y_mm - 2.0
        )
        if not fits_usable and not fits_full:
            raise ValueError(
                f"Part {sp.filename} ({pw:.1f}×{ph:.1f} mm) does not fit on {bed_x_mm:.0f}×{bed_y_mm:.0f} mm bed"
            )

        placed_result: Optional[Tuple[int, float, float, float, float, int]] = None
        if fits_usable:
            for b_idx, b in enumerate(bins):
                if b_idx < reserved:
                    continue
                res = b.try_place(pw, ph)
                if res is not None:
                    placed_result = (b_idx, *res)
                    break

        if placed_result is None:
            if fits_usable:
                new_bin = _MaxRectsBin(usable_x, usable_y, spacing_mm)
                res = new_bin.try_place(pw, ph)
                assert res is not None
                bins.append(new_bin)
                plate = PackedPlate(len(plates) + 1, bed_x_mm, bed_y_mm)
                plates.append(plate)
                placed_result = (len(plates) - 1, *res)
                eff_margin = margin_mm
            else:
                # Tight-fit single-part plate with 1 mm margin
                eff_margin = 1.0
                new_bin = _MaxRectsBin(bed_x_mm - 2.0, bed_y_mm - 2.0, spacing_mm)
                res = new_bin.try_place(pw, ph)
                assert res is not None
                bins.append(new_bin)
                plate = PackedPlate(len(plates) + 1, bed_x_mm, bed_y_mm)
                plates.append(plate)
                placed_result = (len(plates) - 1, *res)
        else:
            eff_margin = margin_mm

        p_idx, rx, ry, cw, ch, rot = placed_result
        for (copy_idx, label), (sx, sy, w, d, srot) in zip(copies, spots, strict=True):
            if rot == 90:  # turn the whole unit 90° counter-clockwise
                sx, sy, w, d = ph - sy - d, sx, d, w
            plates[p_idx].items.append(
                PlacedInstance(
                    part=sp,
                    copy_index=copy_idx,
                    instance_name=label,
                    x_mm=round(eff_margin + rx + sx, 3),
                    y_mm=round(eff_margin + ry + sy, 3),
                    w_mm=round(w, 3),
                    h_mm=round(d, 3),
                    z_mm=round(pz, 3),
                    rot_deg=(rot + srot) % 360,
                    nest_id=nest_id,
                )
            )
        if sp.filename.startswith("00_"):
            reserved = len(plates)

    # Center each plate's bounding box neatly on the build plate and verify zero overlaps
    for plate in plates:
        _center_and_verify_plate(plate)

    return plates


def _center_and_verify_plate(plate: PackedPlate) -> None:
    if not plate.items:
        return
    min_x = min(it.x_mm for it in plate.items)
    min_y = min(it.y_mm for it in plate.items)
    max_x = max(it.x_mm + it.w_mm for it in plate.items)
    max_y = max(it.y_mm + it.h_mm for it in plate.items)

    used_w = max_x - min_x
    used_h = max_y - min_y
    shift_x = (plate.bed_x_mm - used_w) / 2.0 - min_x
    shift_y = (plate.bed_y_mm - used_h) / 2.0 - min_y

    for it in plate.items:
        it.x_mm = round(it.x_mm + shift_x, 3)
        it.y_mm = round(it.y_mm + shift_y, 3)
        if it.x_mm < -0.1 or it.y_mm < -0.1:
            raise AssertionError(f"Plate {plate.plate_number} item {it.instance_name} out of min bounds")
        if it.x_mm + it.w_mm > plate.bed_x_mm + 0.1 or it.y_mm + it.h_mm > plate.bed_y_mm + 0.1:
            raise AssertionError(f"Plate {plate.plate_number} item {it.instance_name} out of max bounds")

    # Pairwise AABB overlap verification
    eps = 0.05
    for i in range(len(plate.items)):
        a = plate.items[i]
        for j in range(i + 1, len(plate.items)):
            b = plate.items[j]
            overlap_x = (a.x_mm + a.w_mm - eps) > b.x_mm and (b.x_mm + b.w_mm - eps) > a.x_mm
            overlap_y = (a.y_mm + a.h_mm - eps) > b.y_mm and (b.y_mm + b.h_mm - eps) > a.y_mm
            if overlap_x and overlap_y and a.nest_id == b.nest_id and a.nest_id and (_outline(a) ^ _outline(b)).area() < 0.01:
                continue
            if overlap_x and overlap_y:
                raise AssertionError(
                    f"Overlap detected on plate {plate.plate_number}: {a.instance_name} vs {b.instance_name}"
                )


# ─────────────────────────────────────────────────────────────────────────────
# Standards-Compliant Multi-Object .3mf Writer (Bambu / Orca / Prusa / Cura)
# ─────────────────────────────────────────────────────────────────────────────

_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>
"""

_RELS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""


def _load_normalized_mesh(stl_path: Path, cache: Dict[Path, trimesh.Trimesh]) -> trimesh.Trimesh:
    """Load an STL and normalize its origin so its bounding box sits at (0, 0, 0)."""
    if stl_path in cache:
        return cache[stl_path]
    loaded = trimesh.load(str(stl_path), force="mesh")
    if isinstance(loaded, trimesh.Scene):
        loaded = loaded.dump(concatenate=True)
    mesh = loaded.copy()
    bounds = mesh.bounds
    mesh.apply_translation([-float(bounds[0][0]), -float(bounds[0][1]), -float(bounds[0][2])])
    cache[stl_path] = mesh
    return mesh


def build_plate_3mf_bytes(
    plate: PackedPlate,
    variant_name: str,
    mesh_cache: Optional[Dict[Path, trimesh.Trimesh]] = None,
) -> bytes:
    """Build a valid multi-object `.3mf` archive in memory for one build plate."""
    cache = mesh_cache if mesh_cache is not None else {}

    # One geometry resource per STL and turn. Turns are baked into the mesh, so placement is a plain shift.
    unique: Dict[Tuple[Path, float], int] = {}
    for item in plate.items:
        unique.setdefault((item.part.stl_path, item.rot_deg), len(unique) + 1)

    lines: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        f'  <metadata name="Title">{escape(variant_name)} - Plate {plate.plate_number}</metadata>',
        '  <metadata name="Application">OrbitScan Studio Print Plate Packer</metadata>',
        '  <metadata name="License">CERN-OHL-S-2.0</metadata>',
        "  <resources>",
    ]

    for (stl_path, rot_deg), obj_id in unique.items():
        mesh = _load_normalized_mesh(stl_path, cache)
        verts = np.array(mesh.vertices, dtype=np.float64)
        cos_r, sin_r = (round(f(math.radians(rot_deg)), 9) for f in (math.cos, math.sin))
        verts[:, :2] = verts[:, :2] @ np.array([[cos_r, sin_r], [-sin_r, cos_r]])
        verts -= verts.min(axis=0)
        faces = np.asarray(mesh.faces, dtype=np.int64)
        obj_name = escape(stl_path.stem)

        lines.append(f'    <object id="{obj_id}" name="{obj_name}" type="model">')
        lines.append("      <mesh>")
        lines.append("        <vertices>")
        # Vectorized formatting for speed
        lines.extend(
            f'          <vertex x="{v[0]:.4f}" y="{v[1]:.4f}" z="{v[2]:.4f}"/>'
            for v in verts
        )
        lines.append("        </vertices>")
        lines.append("        <triangles>")
        lines.extend(
            f'          <triangle v1="{f[0]}" v2="{f[1]}" v3="{f[2]}"/>'
            for f in faces
        )
        lines.append("        </triangles>")
        lines.append("      </mesh>")
        lines.append("    </object>")

    lines.append("  </resources>")
    lines.append("  <build>")

    for item in plate.items:
        obj_id = unique[(item.part.stl_path, item.rot_deg)]
        transform = f"1 0 0 0 1 0 0 0 1 {item.x_mm:.4f} {item.y_mm:.4f} 0"
        lines.append(f'    <item objectid="{obj_id}" transform="{transform}"/>')

    lines.append("  </build>")
    lines.append("</model>")
    model_xml = "\n".join(lines).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _RELS_XML)
        zf.writestr("3D/3dmodel.model", model_xml)
    return buf.getvalue()


def _guide_text(variant_id: str) -> str:
    """Assembly steps. `{{kit_id: Heading}}` pulls that section in from another kit's guide, so shared steps are written once.

    Pictures are left out of a pulled-in section. They show the kit they were drawn for, not the one that borrows the text.
    """
    text = (GUIDES_DIR / f"{variant_id}.md").read_text(encoding="utf-8").strip() if (GUIDES_DIR / f"{variant_id}.md").is_file() else ""

    def section(match: "re.Match[str]") -> str:
        source = (GUIDES_DIR / f"{match[1]}.md").read_text(encoding="utf-8")
        found = re.search(rf"^## (?:\d+\. )?{re.escape(match[2])}\n+(.*?)(?=^## |\Z)", source, re.M | re.S)
        if not found:
            raise ValueError(f"Guide section not found: {match[0]}")
        return re.sub(rf"\n\n *{_GUIDE_IMAGE}(?=\n|\Z)", "", found[1].strip())

    return re.sub(r"\{\{(\w+): (.+?)\}\}", section, text)


def guide_images(guide_md: str) -> Dict[str, Path]:
    """Pictures a guide shows, as {path in the guide: source file}. They must travel with every copy of the guide."""
    return {rel: GUIDES_DIR / rel for rel in re.findall(_GUIDE_IMAGE, guide_md)}


def _fastener_table(variant_id: str) -> List[str]:
    """Pin map for the kit, taken from the CAD manifest so it cannot drift from the printed pins."""
    data = json.loads((ROOT / VARIANTS[variant_id]["manifest"]).read_text(encoding="utf-8"))
    fasteners = data.get("fasteners")
    if not fasteners:
        return []
    lines = ["## Which pin goes where", "", "Lengths run from end to end, head included.", "", "| Pin | Length | Needed | Spare | Where |", "| :--- | :---: | :---: | :---: | :--- |"]
    lines += [f"| `{k}` | {v['length_mm']:.0f} mm | {v['needed']} | {v['spare']} | {v['where']} |" for k, v in fasteners.items()]
    return [*lines, ""]


def render_print_guide_markdown(
    variant_id: str,
    plates: List[PackedPlate],
    bed_x_mm: float,
    bed_y_mm: float,
    printer_name: str = "Universal 220×220+ Bed",
) -> str:
    variant_id = resolve_variant(variant_id)
    meta = VARIANTS[variant_id]
    total_pieces = sum(len(p.items) for p in plates)
    total_grams = round(sum(p.total_grams for p in plates), 1)
    est_cost = round(total_grams / 1000.0 * 18.0, 2)
    optional = meta.get("optional_files", {})

    lines = [
        f"# Print and assembly guide: {meta['name']}",
        "",
        f"- **Printer bed:** {printer_name} ({bed_x_mm:.0f} × {bed_y_mm:.0f} mm)",
        f"- **Plates:** {len(plates)} · **Pieces:** {total_pieces} · **Filament:** about {total_grams:.0f} g (${est_cost:.2f} at $18/kg)",
        f"- **Slicer settings:** {meta['slicer_notes']}",
        "",
    ]
    if meta["hardware_status"] == "wip_untested":
        lines += [
            "> **Not yet tested on real hardware.** The motorized builds are checked in simulation only. Check voltages with a meter and test the tilt direction without a phone first.",
            "",
        ]
    lines += [
        "## Print",
        "",
        "1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.",
        "2. Choose your filament and the settings above. Leave supports off.",
        f"3. Print **every** plate, 1 to {len(plates)}. Each file is one plate, not the whole kit."
        if "upgrade_from" in meta
        else f"3. Print `plate_01.3mf` first and try the fits. Then print **every** other plate, 2 to {len(plates)}. Each file is one plate, not the whole kit.",
        "",
        "| Plate | Pieces | Filament | Height | Parts |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for p in plates:
        parts_str = ", ".join(
            f"`{it['filename']}`"
            + (f" ×{it['qty_on_plate']}" if it["qty_on_plate"] > 1 else "")
            + (f" ({optional[it['filename']]})" if it["filename"] in optional else "")
            for it in p.part_summary
        )
        lines.append(f"| `plate_{p.plate_number:02d}.3mf` | {len(p.items)} | {p.total_grams:.0f} g | {p.max_z_mm:.0f} mm | {parts_str} |")
    lines.append("")

    lines += [_guide_text(variant_id), ""]
    if "upgrade_from" not in meta:
        lines += _fastener_table(variant_id)
    lines += [
        "## Other printer sizes",
        "",
        "OrbitScan Studio packs this kit for your printer under **Print Rig**. From the command line:",
        "",
        "```bash",
        f".venv/bin/python cad/build_print_plates.py --variant {variant_id} --bed 325x320 --out /tmp/{variant_id}",
        "```",
        "",
    ]
    return "\n".join(lines)


def build_variant_plates_to_dir(
    variant_id: str,
    out_dir: Path,
    bed_x_mm: float = DEFAULT_BED_X_MM,
    bed_y_mm: float = DEFAULT_BED_Y_MM,
    bed_z_mm: float = DEFAULT_BED_Z_MM,
    spacing_mm: float = DEFAULT_SPACING_MM,
    margin_mm: float = DEFAULT_MARGIN_MM,
    printer_name: str = "Universal 220×220+ Bed",
) -> Dict[str, Any]:
    variant_id = resolve_variant(variant_id)
    plates = pack_variant_plates(
        variant_id,
        bed_x_mm=bed_x_mm,
        bed_y_mm=bed_y_mm,
        bed_z_mm=bed_z_mm,
        spacing_mm=spacing_mm,
        margin_mm=margin_mm,
    )
    variant_dir = out_dir / variant_id
    if variant_dir.exists():
        shutil.rmtree(variant_dir)
    variant_dir.mkdir(parents=True, exist_ok=True)

    cache: Dict[Path, trimesh.Trimesh] = {}
    plate_records: List[Dict[str, Any]] = []
    meta = VARIANTS[variant_id]

    for plate in plates:
        filename = f"plate_{plate.plate_number:02d}.3mf"
        raw = build_plate_3mf_bytes(plate, meta["name"], mesh_cache=cache)
        out_path = variant_dir / filename
        out_path.write_bytes(raw)
        plate_records.append({
            "plate": plate.plate_number,
            "file": str(out_path.relative_to(ROOT)) if out_path.is_relative_to(ROOT) else str(out_path),
            "filename": filename,
            "size_kb": round(len(raw) / 1024.0, 1),
            "piece_count": len(plate.items),
            "est_pla_grams": plate.total_grams,
            "max_z_mm": plate.max_z_mm,
            "parts": plate.part_summary,
        })

    guide_md = render_print_guide_markdown(
        variant_id, plates, bed_x_mm, bed_y_mm, printer_name=printer_name
    )
    (variant_dir / "PRINT_GUIDE.md").write_text(guide_md, encoding="utf-8")
    for rel, source in guide_images(guide_md).items():
        (variant_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, variant_dir / rel)

    summary = {
        "variant_id": variant_id,
        "name": meta["name"],
        "short_name": meta["short_name"],
        "hardware_status": meta["hardware_status"],
        "bed_mm": [bed_x_mm, bed_y_mm, bed_z_mm],
        "plate_count": len(plates),
        "total_pieces": sum(len(p.items) for p in plates),
        "total_est_pla_grams": round(sum(p.total_grams for p in plates), 1),
        "slicer_notes": meta["slicer_notes"],
        "plates": plate_records,
    }
    (variant_dir / "plates_manifest.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def write_master_index(out_dir: Path, summaries: List[Dict[str, Any]], bed_x: float, bed_y: float) -> None:
    lines = [
        "# Print kits",
        "",
        f"Six kits, packed as `.3mf` plates for a {bed_x:.0f} × {bed_y:.0f} mm bed. No supports. Each folder has a guide with print settings and assembly steps.",
        "",
        "| Kit | Status | Plates | Pieces | Filament | Guide |",
        "| :--- | :--- | :---: | :---: | :---: | :--- |",
    ]
    for s in summaries:
        status = {"ready": "Ready to print", "simulated": "Checked in simulation, not yet built"}.get(s["hardware_status"], "Motors not yet tested on real hardware")
        vid = s["variant_id"]
        lines.append(f"| **{s['name']}** | {status} | {s['plate_count']} | {s['total_pieces']} | {s['total_est_pla_grams']:.0f} g | [`{vid}/PRINT_GUIDE.md`]({vid}/PRINT_GUIDE.md) |")
    lines += [
        "",
        "- **Manual Upgradable:** a complete hand-turned build. Nothing to buy. You can add motors later.",
        "- **Full Motorized:** a complete motorized build from nothing. You also buy the motors and electronics.",
        "- **Upgrade:** only the extra printed parts that motorize a finished manual build of the same size.",
        "",
        "Each `.3mf` file is one plate. Print every plate in the folder to get the whole kit.",
        "",
        "## Two-color platter with built-in markers",
        "",
        "The plates here are single-color, for use with a paper calibration mat. With a multi-material printer you can print the ArUco markers into the platter instead: in OrbitScan Studio, open **Print Rig** and turn on **Built-In Multi-Color ArUco Platter**. It replaces `02_geared_platter.stl` (standard) or the eight `02b` rim wedges (XL) in the manual and full motorized kits. Not yet test-printed.",
        "",
        "## Other printer sizes",
        "",
        "OrbitScan Studio packs any kit for your printer under **Print Rig**. From the command line:",
        "",
        "```bash",
        ".venv/bin/python cad/build_print_plates.py --variant xl_manual_zero_hw --bed 325x320 --out /tmp/xl_manual",
        "```",
        "",
    ]
    (out_dir / "README.md").write_text("\n".join(lines), encoding="utf-8")


def _parse_bed(bed_str: str) -> Tuple[float, float]:
    parts = bed_str.lower().replace("mm", "").strip().split("x")
    if len(parts) != 2:
        raise ValueError(f"Invalid --bed format '{bed_str}'. Expected WxD like 220x220 or 325x320.")
    return float(parts[0]), float(parts[1])


def main() -> int:
    parser = argparse.ArgumentParser(description="Pack OrbitScan CAD variants into ready-to-print .3mf build plates.")
    parser.add_argument(
        "--variant",
        default="all",
        choices=["all", *VARIANTS, *VARIANT_ALIASES],
        help="Which hardware variant to pack (default: all).",
    )
    parser.add_argument(
        "--bed",
        default="220x220",
        help="Printer bed XxY in mm (e.g. 220x220, 256x256, 325x320).",
    )
    parser.add_argument("--bed-z", type=float, default=220.0, help="Printer max Z height in mm.")
    parser.add_argument("--spacing", type=float, default=DEFAULT_SPACING_MM, help="Part spacing in mm.")
    parser.add_argument("--margin", type=float, default=DEFAULT_MARGIN_MM, help="Bed edge margin in mm.")
    parser.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="Output directory for packed .3mf plates.")
    args = parser.parse_args()

    bed_x, bed_y = _parse_bed(args.bed)
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    targets = VARIANT_ORDER if args.variant == "all" else [resolve_variant(args.variant)]
    summaries: List[Dict[str, Any]] = []
    for vid in targets:
        s = build_variant_plates_to_dir(
            vid,
            out_dir,
            bed_x_mm=bed_x,
            bed_y_mm=bed_y,
            bed_z_mm=args.bed_z,
            spacing_mm=args.spacing,
            margin_mm=args.margin,
            printer_name=f"{bed_x:.0f}×{bed_y:.0f} mm Bed",
        )
        summaries.append(s)
        print(
            f"[OK] {vid:20s} -> {s['plate_count']:2d} plates ({s['total_pieces']:2d} pcs, {s['total_est_pla_grams']:6.1f} g) in {out_dir / vid}"
        )

    if args.variant == "all":
        write_master_index(out_dir, summaries, bed_x, bed_y)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
