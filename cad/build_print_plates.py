#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""
OrbitScan Studio — Automatic Multi-Plate .3mf Print Packer
==========================================================

Packs every required STL for a chosen OrbitScan hardware variant onto
non-overlapping, support-free 3D printer build plates (`.3mf` files)
compatible with Bambu Studio, OrcaSlicer, PrusaSlicer, SuperSlicer, and Cura.

Features:
- Automatically filters to ONLY the STLs required for the chosen variant
  (no ambiguity between 28BYJ-48 vs NEMA 17 pinions, risers, or spacers).
- Automatically duplicates multi-copy parts (`x2`, `x4`, `x8` wedges, rails,
  roller pods, arm segments, crossbars) with clear object names.
- Automatically drops every mesh flat onto `Z = 0.00 mm` and packs parts using
  a deterministic 2D MaxRects bin packer with configurable part spacing and
  bed edge margins (testing 0° and 90° XY rotation).
- Verifies ZERO XY bounding-box collisions and full bed-boundary containment
  for every single placed instance before writing each `.3mf`.
- Generates a human-readable `PRINT_GUIDE.md` per variant with exact plate
  contents, filament estimates, and slicer settings.

Usage:
    # Re-generate universal 220x220 mm plates for all 6 variants:
    .venv/bin/python cad/build_print_plates.py --variant all --bed 220x220

    # Pack AutoRig XL Dual-Stepper for a Bambu Lab H2D / H2C (325x320 mm):
    .venv/bin/python cad/build_print_plates.py --variant xl_dual_stepper --bed 325x320 --out /tmp/xl_h2d
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parent.parent
CAD_DIR = ROOT / "cad"
DEFAULT_OUT_DIR = CAD_DIR / "print_plates"

DEFAULT_BED_X_MM = 220.0
DEFAULT_BED_Y_MM = 220.0
DEFAULT_BED_Z_MM = 220.0
DEFAULT_SPACING_MM = 6.0
DEFAULT_MARGIN_MM = 4.0

# ─────────────────────────────────────────────────────────────────────────────
# Variant definitions — exact STL membership and print quantities per edition
# ─────────────────────────────────────────────────────────────────────────────

VARIANTS: Dict[str, Dict[str, Any]] = {
    "compact_manual_zero_hw": {
        "id": "compact_manual_zero_hw",
        "name": "Manual Upgradeable Lazy Susan ($0 HW · Spin by Hand → Motorized Compact)",
        "short_name": "Manual Upgradeable Lazy Susan ($0 HW ★)",
        "cad_subdir": "motorized_rig",
        "manifest": "cad/motorized_rig/build_manifest.json",
        "mat_pdfs": [
            "assets/calibration_mats/orbitscan_mat_standard_letter.pdf",
            "assets/calibration_mats/orbitscan_mat_standard_a4.pdf",
        ],
        "hardware_status": "ready",
        "summary": "RECOMMENDED FIRST BUILD: 100% 3D-printable hand-spin turntable (Ø202 mm geared finger-grip rim, R64 glide ring & printed 608 bushings, 0.00 mm³ rub across 360°) + built-in 15°/30°/45°/60° locking iPhone U-yoke mount. Upgrade to Motorized AutoRig Compact later keeping ~95% of your printed plastic!",
        "exclude_files": {
            "01b_stepper_bridge_plate.stl",
            "01c_nema17_drop_spacer.stl",
            "03a_pinion_16t_28byj48.stl",
            "03b_pinion_16t_nema17.stl",
            "07_electronics_pod.stl",
            "08_ball_cage_6mm_x16.stl",
            "09_nema17_riser_feet_x6.stl",
            "11_optical_led_ring_mount.stl",
            "12_electronics_pod_lid.stl",
            "13_pinion_gear_shroud.stl",
            "14_servo_rear_cap.stl",
        },
        "slicer_notes": "0.20 mm layer height · 3–4 walls · 20% gyroid infill · 0 supports · PLA+ or PETG (0.16 mm recommended for the plate with glide ring, 608 bushings & snap pins). Spins smoothly 360° by hand immediately — later swap out the 3 manual parts to add motors + ESP32!",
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
    "compact_standard": {
        "id": "compact_standard",
        "name": "AutoRig Compact (202 mm · Standard 28BYJ-48 + Servo)",
        "short_name": "AutoRig Compact (Standard)",
        "cad_subdir": "motorized_rig",
        "manifest": "cad/motorized_rig/build_manifest.json",
        "mat_pdfs": [
            "assets/calibration_mats/orbitscan_mat_standard_letter.pdf",
            "assets/calibration_mats/orbitscan_mat_standard_a4.pdf",
        ],
        "hardware_status": "wip_untested",
        "summary": "202 mm automated 2-axis scanner with budget 28BYJ-48 turntable stepper and DS3225/DS3235 elevation servo.",
        "exclude_files": {
            "01c_nema17_drop_spacer.stl",
            "03b_pinion_16t_nema17.stl",
            "09_nema17_riser_feet_x6.stl",
            "15_zero_hw_glide_ring_r64.stl",
            "16_zero_hw_608_bushing_x2.stl",
            "17_manual_servo_bay_adapter.stl",
            "18_manual_hardware_kit_zero_hw.stl",
        },
        "slicer_notes": "0.20 mm layer height · 3–4 walls · 20% gyroid infill · 0 supports · PLA+ or PETG (PETG recommended for motor mounts).",
    },
    "compact_silent_pro": {
        "id": "compact_silent_pro",
        "name": "AutoRig Compact (202 mm · Silent Pro NEMA 17 + TMC2209)",
        "short_name": "AutoRig Compact (Silent Pro)",
        "cad_subdir": "motorized_rig",
        "manifest": "cad/motorized_rig/build_manifest.json",
        "mat_pdfs": [
            "assets/calibration_mats/orbitscan_mat_standard_letter.pdf",
            "assets/calibration_mats/orbitscan_mat_standard_a4.pdf",
        ],
        "hardware_status": "wip_untested",
        "summary": "202 mm automated 2-axis scanner upgraded with silent 1.8° NEMA 17 + TMC2209 turntable drive and DS3225/DS3235 servo.",
        "exclude_files": {
            "03a_pinion_16t_28byj48.stl",
            "15_zero_hw_glide_ring_r64.stl",
            "16_zero_hw_608_bushing_x2.stl",
            "17_manual_servo_bay_adapter.stl",
            "18_manual_hardware_kit_zero_hw.stl",
        },
        "slicer_notes": "0.20 mm layer height · 3–4 walls · 20–25% gyroid infill · 0 supports · PETG recommended for NEMA 17 bridge & spacer.",
    },
    "xl_standard": {
        "id": "xl_standard",
        "name": "AutoRig XL (450 mm · 28BYJ-48 Turntable + Planetary NEMA 17 Elev)",
        "short_name": "AutoRig XL (Standard TT)",
        "cad_subdir": "autorig_xl",
        "manifest": "cad/autorig_xl/build_manifest.json",
        "mat_pdfs": [
            "assets/calibration_mats/orbitscan_mat_xl_450_letter.pdf",
            "assets/calibration_mats/orbitscan_mat_xl_450_a4.pdf",
            "assets/calibration_mats/orbitscan_mat_xl_450_poster.pdf",
        ],
        "hardware_status": "wip_untested",
        "summary": "Ø520 mm large-part scanner (up to 450 mm plastic parts) with 28BYJ-48 turntable + coaxial PG10/PG14 planetary NEMA 17 elevation.",
        "exclude_files": {
            "01c_nema17_drop_spacer.stl",
            "03b_pinion_16t_nema17.stl",
            "09_nema17_riser_feet_x6.stl",
            "15_zero_hw_glide_ring_r64.stl",
            "16_zero_hw_608_bushing_x2.stl",
            "17_manual_servo_bay_adapter.stl",
            "18_manual_hardware_kit_zero_hw.stl",
        },
        "slicer_notes": "0.20 mm layer height · 4 walls · 20–25% gyroid infill · 0 supports · PETG or PLA+ recommended for yoke arms & stepper tower.",
    },
    "xl_dual_stepper": {
        "id": "xl_dual_stepper",
        "name": "AutoRig XL (450 mm · Dual-TMC2209 NEMA 17 + Planetary Elev)",
        "short_name": "AutoRig XL (Dual-Stepper Pro)",
        "cad_subdir": "autorig_xl",
        "manifest": "cad/autorig_xl/build_manifest.json",
        "mat_pdfs": [
            "assets/calibration_mats/orbitscan_mat_xl_450_letter.pdf",
            "assets/calibration_mats/orbitscan_mat_xl_450_a4.pdf",
            "assets/calibration_mats/orbitscan_mat_xl_450_poster.pdf",
        ],
        "hardware_status": "wip_untested",
        "summary": "Flagship Ø520 mm large-part scanner with Dual-TMC2209 silent NEMA 17 turntable + coaxial PG10/PG14 planetary NEMA 17 elevation.",
        "exclude_files": {
            "03a_pinion_16t_28byj48.stl",
            "15_zero_hw_glide_ring_r64.stl",
            "16_zero_hw_608_bushing_x2.stl",
            "17_manual_servo_bay_adapter.stl",
            "18_manual_hardware_kit_zero_hw.stl",
        },
        "slicer_notes": "0.20 mm layer height · 4 walls · 20–25% gyroid infill · 0 supports · PETG recommended for both NEMA 17 mounts & yoke hub.",
    },
}

# Only expose complete, self-contained scanner builds (platter + iPhone mount) in the UI & Print Kits API.
# Standalone turntables without a phone mount (`lazy_susan_zero_hw`, `lazy_susan_bearing`) are hidden.
VARIANT_ORDER = [
    "compact_manual_zero_hw",
    "compact_standard",
    "compact_silent_pro",
    "xl_standard",
    "xl_dual_stepper",
]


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
    rot_deg: int  # 0 or 90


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

def load_variant_parts(variant_id: str) -> List[PartSpec]:
    if variant_id not in VARIANTS:
        raise ValueError(f"Unknown variant '{variant_id}'. Valid: {', '.join(VARIANT_ORDER)}")
    meta = VARIANTS[variant_id]
    manifest_path = ROOT / meta["manifest"]
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    exclude = set(meta.get("exclude_files", set()))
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
        total_g = float(entry.get("est_pla_grams") or entry.get("est_pla_grams_15pct_infill") or 0.0)
        # Note: in autorig_xl and motorized_rig manifests, est_pla_grams is already multiplied by qty!
        grams_each = round(total_g / max(qty, 1), 2)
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


def pack_variant_plates(
    variant_id: str,
    bed_x_mm: float = DEFAULT_BED_X_MM,
    bed_y_mm: float = DEFAULT_BED_Y_MM,
    bed_z_mm: float = DEFAULT_BED_Z_MM,
    spacing_mm: float = DEFAULT_SPACING_MM,
    margin_mm: float = DEFAULT_MARGIN_MM,
) -> List[PackedPlate]:
    """Pack all required instances of `variant_id` into non-overlapping plates."""
    specs = load_variant_parts(variant_id)

    # Expand multi-copy parts into individual instances
    instances: List[Tuple[PartSpec, int, str]] = []
    for sp in specs:
        stem = sp.filename[:-4] if sp.filename.lower().endswith(".stl") else sp.filename
        for idx in range(1, sp.qty + 1):
            label = f"{stem}_{idx}of{sp.qty}" if sp.qty > 1 else stem
            instances.append((sp, idx, label))

    # Sort largest footprint first (area desc, max side desc, filename asc) for optimal packing
    instances.sort(
        key=lambda item: (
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

    for sp, copy_idx, label in instances:
        pw, ph, pz = sp.dims_mm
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
        plates[p_idx].items.append(
            PlacedInstance(
                part=sp,
                copy_index=copy_idx,
                instance_name=label,
                x_mm=round(eff_margin + rx, 3),
                y_mm=round(eff_margin + ry, 3),
                w_mm=round(cw, 3),
                h_mm=round(ch, 3),
                z_mm=round(pz, 3),
                rot_deg=rot,
            )
        )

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

    # Deduplicate geometry resources per unique STL file on this plate
    unique_paths: List[Path] = []
    path_to_obj_id: Dict[Path, int] = {}
    for item in plate.items:
        if item.part.stl_path not in path_to_obj_id:
            obj_id = len(unique_paths) + 1
            unique_paths.append(item.part.stl_path)
            path_to_obj_id[item.part.stl_path] = obj_id

    lines: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        f'  <metadata name="Title">{escape(variant_name)} - Plate {plate.plate_number}</metadata>',
        '  <metadata name="Application">OrbitScan Studio Print Plate Packer</metadata>',
        '  <metadata name="License">CERN-OHL-S-2.0</metadata>',
        "  <resources>",
    ]

    for stl_path in unique_paths:
        obj_id = path_to_obj_id[stl_path]
        mesh = _load_normalized_mesh(stl_path, cache)
        verts = np.asarray(mesh.vertices, dtype=np.float64)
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
        obj_id = path_to_obj_id[item.part.stl_path]
        mesh = _load_normalized_mesh(item.part.stl_path, cache)
        ext = mesh.extents  # [dx, dy, dz]
        # 3MF affine transform matrix (row-major 4x3: m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32)
        # Vertex p' = [x, y, z, 1] * M
        if item.rot_deg == 90:
            # 90° CCW around Z: x' = -y, y' = x; shift x by +ext[1] so bbox sits at [item.x_mm, item.y_mm]
            tx = item.x_mm + float(ext[1])
            ty = item.y_mm
            transform = f"0 1 0 -1 0 0 0 0 1 {tx:.4f} {ty:.4f} 0"
        else:
            tx = item.x_mm
            ty = item.y_mm
            transform = f"1 0 0 0 1 0 0 0 1 {tx:.4f} {ty:.4f} 0"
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


def render_print_guide_markdown(
    variant_id: str,
    plates: List[PackedPlate],
    bed_x_mm: float,
    bed_y_mm: float,
    printer_name: str = "Universal 220×220+ Bed",
) -> str:
    meta = VARIANTS[variant_id]
    total_pieces = sum(len(p.items) for p in plates)
    total_grams = round(sum(p.total_grams for p in plates), 1)
    est_cost = round(total_grams / 1000.0 * 18.0, 2)

    lines = [
        f"# Print Guide — {meta['name']}",
        "",
        f"> **Target Bed:** {printer_name} (`{bed_x_mm:.0f} × {bed_y_mm:.0f} mm`)  ",
        f"> **Total Plates:** `{len(plates)}` · **Total Printed Pieces:** `{total_pieces}` · **Est. Filament:** `{total_grams:.1f} g` (`~${est_cost:.2f}` @ $18/kg)  ",
        f"> **Recommended Slicer Settings:** {meta['slicer_notes']}",
        "",
    ]

    if meta["hardware_status"] == "wip_untested":
        lines.extend([
            "> [!WARNING]",
            "> **Hardware Work in Progress:** Motorized AutoRig hardware is CAD-verified and simulated, not yet physically bench-tested. Check wiring/voltages with a multimeter and test elevation direction without a phone mounted first.",
            "",
        ])

    lines.extend([
        "## How to Print (1-Click Slicer Workflow)",
        "",
        "1. Open **Bambu Studio**, **OrcaSlicer**, **PrusaSlicer**, or **Cura**.",
        "2. Drag-and-drop **`plate_01.3mf`** onto your build plate — every part is already filtered to this exact variant, duplicated (`x2`/`x4`/`x8`), laid flat on `Z = 0`, and spaced with zero collisions.",
        "3. Select your PLA / PETG filament profile (**0 supports needed**), click **Slice**, and print!",
        "4. Repeat for each remaining `plate_XX.3mf` file.",
        "",
        "## Plate-by-Plate Breakdown",
        "",
        "| Plate File | Pieces | Est. PLA | Max Z | Parts Included |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ])

    for p in plates:
        parts_str = ", ".join(
            f"`{item['filename']}`" + (f" (**×{item['qty_on_plate']}**)" if item["qty_on_plate"] > 1 else "")
            for item in p.part_summary
        )
        lines.append(
            f"| `plate_{p.plate_number:02d}.3mf` | {len(p.items)} | {p.total_grams:.1f} g | {p.max_z_mm:.1f} mm | {parts_str} |"
        )

    lines.extend([
        "",
        "## Re-Packing for a Larger Build Plate (e.g., Bambu H2D 325×320 mm or P1S/X1C 256×256 mm)",
        "",
        "Want even fewer plates for a larger bed? Download a custom-packed `.zip` directly from OrbitScan Studio (**Connections → Target 3D Printer → Print-Ready Kits**) or run:",
        "",
        "```bash",
        f".venv/bin/python cad/build_print_plates.py --variant {variant_id} --bed 325x320 --out /tmp/{variant_id}_h2d",
        "```",
        "",
    ])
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
        "# OrbitScan Studio — Ready-to-Print Multi-Plate `.3mf` Bundles",
        "",
        f"Every folder below contains pre-filtered, pre-duplicated (`×2`/`×4`/`×8`), support-free **`.3mf` build plates** packed for a universal **`{bed_x:.0f} × {bed_y:.0f} mm`** bed (fits Ender-3, Prusa MK4/Core One, Bambu A1/P1S/X1C/H2D/H2C, Voron, and more).",
        "",
        "**How to print:** Pick your version below → open `plate_01.3mf`, `plate_02.3mf`, … in **Bambu Studio, OrcaSlicer, PrusaSlicer, or Cura** → click **Slice & Print** (zero supports needed).",
        "",
        "| Version | Status | Plates (`220×220`) | Pieces | Est. PLA | Open Folder |",
        "| :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    for s in summaries:
        badge = "Ready Now" if s["hardware_status"] == "ready" else "WIP · Untested HW"
        vid = s["variant_id"]
        lines.append(
            f"| **{s['name']}** | {badge} | `{s['plate_count']}` | `{s['total_pieces']}` | `{s['total_est_pla_grams']:.1f} g` | [`{vid}/PRINT_GUIDE.md`]({vid}/PRINT_GUIDE.md) |"
        )

    lines.extend([
        "",
        "## Have a Larger Printer Bed? (Fewer Plates!)",
        "",
        "Pack any version specifically for your printer's bed size (e.g., **Bambu Lab H2D / H2C `325×320 mm`** or **P1S / X1C `256×256 mm`**) directly from the OrbitScan Studio UI (**Connections → Target 3D Printer → 1-Click Print Kits**) or via CLI:",
        "",
        "```bash",
        "# Example: pack AutoRig XL Dual-Stepper for a Bambu H2D/H2C (325x320 mm)",
        ".venv/bin/python cad/build_print_plates.py --variant xl_dual_stepper --bed 325x320 --out /tmp/xl_h2d_plates",
        "```",
        "",
    ])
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
        choices=["all", *VARIANT_ORDER],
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

    targets = VARIANT_ORDER if args.variant == "all" else [args.variant]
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
