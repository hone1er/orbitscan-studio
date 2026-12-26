# SPDX-License-Identifier: AGPL-3.0-or-later
"""Precision perimeter ArUco calibration turntable mat generator.

Generates print-ready 100%-scale PDF, high-DPI PNG, and exact millimeter JSON
specifications for scanning parts on a motorized turntable or tabletop with an
iPhone. Every marker corner has a known (X_mm, Y_mm, 0) coordinate
in the right-handed mat frame (+X right, +Y up, +Z out of mat toward the part).

Presets:
- `standard`: Ø108 mm part zone, 20 × 22 mm markers on 172 mm square (US Letter / A4)
- `macro`:    Ø62 mm part zone, 20 × 13 mm markers on 103 mm square (US Letter / A4)
- `xl_450`:   Ø450 mm large-part scan zone, 24 × 26 mm markers on Ø484 mm (R=242 mm)
              ring inside 520 × 520 mm mat + 200 mm caliper bar.
              Outputs single-sheet 540 × 540 mm poster PDF AND 3×3 tiled Letter/A4 PDFs!
"""

from __future__ import annotations

import io
import json
import math
import uuid
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Literal, Optional, Tuple
from xml.sax.saxutils import escape

import cv2
import numpy as np
from PIL import Image
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


PresetName = Literal["standard", "macro", "xl_450"]
PaperName = Literal["letter", "a4", "poster"]


@dataclass(frozen=True)
class MatPreset:
    name: PresetName
    label: str
    description: str
    grid_count: int          # Markers per edge (square) or total markers (ring)
    pitch_mm: float          # Center-to-center spacing between adjacent markers
    marker_size_mm: float    # Physical width/height of black square marker in mm
    part_zone_diameter_mm: float
    outer_border_mm: float
    caliper_bar_mm: float
    dictionary_name: str = "DICT_5X5_250"
    layout_mode: Literal["square", "ring"] = "square"
    ring_radius_mm: float = 0.0


PRESETS: Dict[PresetName, MatPreset] = {
    "standard": MatPreset(
        name="standard",
        label="Standard Plastic Parts (up to 110 mm)",
        description="20 perimeter ArUco markers (22 mm) on a 172 mm square for everyday brackets, housings, enclosures, and mounts.",
        grid_count=6,
        pitch_mm=30.0,
        marker_size_mm=22.0,
        part_zone_diameter_mm=108.0,
        outer_border_mm=184.0,
        caliper_bar_mm=100.0,
        layout_mode="square",
    ),
    "macro": MatPreset(
        name="macro",
        label="Small / Macro Plastic Parts (up to 60 mm)",
        description="20 compact ArUco markers (13 mm) on a 103 mm square for gears, clips, connectors, and tiny molded parts.",
        grid_count=6,
        pitch_mm=18.0,
        marker_size_mm=13.0,
        part_zone_diameter_mm=62.0,
        outer_border_mm=112.0,
        caliper_bar_mm=80.0,
        layout_mode="square",
    ),
    "xl_450": MatPreset(
        name="xl_450",
        label="XL Large Parts (up to 450 mm)",
        description="24 perimeter ArUco markers (26 mm) on a Ø484 mm (R=242 mm) ring inside a 520 × 520 mm mat for motorcycle floorboards, fairings, trim panels, and large housings. Includes 3×3 tiled Letter/A4 and 540 × 540 mm poster PDFs.",
        grid_count=24,
        pitch_mm=63.17,
        marker_size_mm=26.0,
        part_zone_diameter_mm=450.0,
        outer_border_mm=520.0,
        caliper_bar_mm=200.0,
        layout_mode="ring",
        ring_radius_mm=242.0,
    ),
}


def get_aruco_dictionary(name: str = "DICT_5X5_250"):
    dict_id = getattr(cv2.aruco, name)
    return cv2.aruco.getPredefinedDictionary(dict_id)


def compute_mat_layout(
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
) -> Dict:
    """Compute exact 3D millimeter corner coordinates for all perimeter markers.

    OpenCV ArUco returns detected corners in order:
      0: top-left, 1: top-right, 2: bottom-right, 3: bottom-left (in image coords, +Y down).
    In our right-handed 3D mat frame (+X right, +Y up, +Z out of mat):
      0 (TL): (cx - h, cy + h, 0)
      1 (TR): (cx + h, cy + h, 0)
      2 (BR): (cx + h, cy - h, 0)
      3 (BL): (cx - h, cy - h, 0)
    """
    preset = PRESETS[preset_name]
    s = float(printer_scale_factor)
    size = preset.marker_size_mm * s
    half = size / 2.0

    markers: Dict[str, Dict] = {}

    if preset.layout_mode == "ring":
        count = preset.grid_count
        radius = preset.ring_radius_mm * s
        for marker_id in range(count):
            # Start at 12 o'clock (+Y) and step clockwise every 360/count degrees
            angle_deg = 90.0 - marker_id * (360.0 / float(count))
            rad = math.radians(angle_deg)
            cx = radius * math.cos(rad)
            cy = radius * math.sin(rad)
            corners_mm = [
                [round(cx - half, 4), round(cy + half, 4), 0.0],  # TL
                [round(cx + half, 4), round(cy + half, 4), 0.0],  # TR
                [round(cx + half, 4), round(cy - half, 4), 0.0],  # BR
                [round(cx - half, 4), round(cy - half, 4), 0.0],  # BL
            ]
            markers[str(marker_id)] = {
                "id": marker_id,
                "angle_deg": round((marker_id * 360.0) / float(count), 2),
                "center_mm": [round(cx, 4), round(cy, 4), 0.0],
                "size_mm": round(size, 4),
                "corners_mm": corners_mm,
            }
        outer_span_mm = round(2.0 * radius + size, 4)
    else:
        n = preset.grid_count
        pitch = preset.pitch_mm * s
        half_span = (n - 1) * pitch / 2.0

        # Perimeter grid indices (row 0 = top, row n-1 = bottom; col 0 = left, col n-1 = right)
        coords_rc: List[Tuple[int, int]] = []
        for c in range(n):
            coords_rc.append((0, c))
        for r in range(1, n - 1):
            coords_rc.append((r, n - 1))
        for c in range(n - 1, -1, -1):
            coords_rc.append((n - 1, c))
        for r in range(n - 2, 0, -1):
            coords_rc.append((r, 0))

        for marker_id, (r, c) in enumerate(coords_rc):
            cx = -half_span + c * pitch
            cy = half_span - r * pitch
            corners_mm = [
                [round(cx - half, 4), round(cy + half, 4), 0.0],  # TL
                [round(cx + half, 4), round(cy + half, 4), 0.0],  # TR
                [round(cx + half, 4), round(cy - half, 4), 0.0],  # BR
                [round(cx - half, 4), round(cy - half, 4), 0.0],  # BL
            ]
            markers[str(marker_id)] = {
                "id": marker_id,
                "row": r,
                "col": c,
                "center_mm": [round(cx, 4), round(cy, 4), 0.0],
                "size_mm": round(size, 4),
                "corners_mm": corners_mm,
            }
        outer_span_mm = round((n - 1) * pitch + size, 4)

    return {
        "preset": asdict(preset),
        "printer_scale_factor": s,
        "dictionary": preset.dictionary_name,
        "marker_count": len(markers),
        "outer_span_mm": outer_span_mm,
        "outer_border_mm": round(preset.outer_border_mm * s, 4),
        "part_zone_diameter_mm": round(preset.part_zone_diameter_mm * s, 4),
        "markers": markers,
    }


def render_mat_png(
    preset_name: PresetName = "standard",
    dpi: int = 300,
    include_part_guides: bool = True,
) -> Tuple[np.ndarray, Dict]:
    """Render the square calibration mat to an RGB numpy image at exact DPI."""
    layout = compute_mat_layout(preset_name, printer_scale_factor=1.0)
    border_mm = layout["outer_border_mm"]
    px_per_mm = dpi / 25.4
    img_px = int(round(border_mm * px_per_mm))
    # Matte off-white background (248) reduces glare under studio LEDs while keeping crisp contrast
    img = np.full((img_px, img_px, 3), 248, dtype=np.uint8)

    aruco_dict = get_aruco_dictionary(layout["dictionary"])

    def mm_to_px(x_mm: float, y_mm: float) -> Tuple[int, int]:
        u = int(round((x_mm + border_mm / 2.0) * px_per_mm))
        v = int(round((border_mm / 2.0 - y_mm) * px_per_mm))
        return u, v

    # Subtle outer cut border
    cv2.rectangle(img, (2, 2), (img_px - 3, img_px - 3), (185, 185, 185), max(1, int(round(0.25 * px_per_mm))))

    # Central part placement circle & gentle radial degree ticks (non-intrusive for masking)
    if include_part_guides:
        center_px = mm_to_px(0.0, 0.0)
        part_r_mm = layout["part_zone_diameter_mm"] / 2.0
        radius_px = int(round(part_r_mm * px_per_mm))
        cv2.circle(img, center_px, radius_px, (205, 210, 218), max(1, int(round(0.35 * px_per_mm))), cv2.LINE_AA)

        # For XL circular platter mat, also draw a subtle Ø520 mm outer circular trim guide
        if PRESETS[preset_name].layout_mode == "ring":
            outer_r_px = int(round((border_mm / 2.0 - 0.5) * px_per_mm))
            cv2.circle(img, center_px, outer_r_px, (185, 192, 202), max(1, int(round(0.3 * px_per_mm))), cv2.LINE_AA)

        # Small center cross
        cross = int(round((8.0 if preset_name == "xl_450" else 4.0) * px_per_mm))
        cv2.line(img, (center_px[0] - cross, center_px[1]), (center_px[0] + cross, center_px[1]), (195, 200, 208), max(1, int(round(0.25 * px_per_mm))))
        cv2.line(img, (center_px[0], center_px[1] - cross), (center_px[0], center_px[1] + cross), (195, 200, 208), max(1, int(round(0.25 * px_per_mm))))

        # 12 subtle radial tick marks every 30 deg for manual turntable rotation pacing
        for deg in range(0, 360, 30):
            rad = math.radians(deg)
            p1 = mm_to_px((part_r_mm - 2.5) * math.cos(rad), (part_r_mm - 2.5) * math.sin(rad))
            p2 = mm_to_px((part_r_mm + 2.5) * math.cos(rad), (part_r_mm + 2.5) * math.sin(rad))
            cv2.line(img, p1, p2, (165, 172, 182), max(1, int(round(0.3 * px_per_mm))), cv2.LINE_AA)

        # Orientation arrow pointing +Y ("FRONT / 0°")
        arrow_y = part_r_mm - (8.0 if preset_name == "xl_450" else -5.0)
        p_tip = mm_to_px(0.0, arrow_y + 4.0)
        p_l = mm_to_px(-2.6, arrow_y)
        p_r = mm_to_px(2.6, arrow_y)
        cv2.fillConvexPoly(img, np.array([p_tip, p_l, p_r], dtype=np.int32), (110, 120, 135))

    # Draw every ArUco marker at exact sub-millimeter position
    for m in layout["markers"].values():
        mid = m["id"]
        c_tl = m["corners_mm"][0]
        c_br = m["corners_mm"][2]
        x0, y0 = mm_to_px(c_tl[0], c_tl[1])
        x1, y1 = mm_to_px(c_br[0], c_br[1])
        side_px = max(16, min(x1 - x0, y1 - y0))
        marker_gray = cv2.aruco.generateImageMarker(aruco_dict, mid, side_px)
        marker_rgb = cv2.cvtColor(marker_gray, cv2.COLOR_GRAY2RGB)
        img[y0 : y0 + side_px, x0 : x0 + side_px] = marker_rgb

    return img, layout


def _draw_caliper_bar_horizontal(
    c: canvas.Canvas,
    center_x: float,
    bar_y: float,
    bar_mm: float,
    label: str,
) -> None:
    bar_pt = bar_mm * mm
    bar_x0 = center_x - bar_pt / 2.0
    c.setStrokeColorRGB(0.08, 0.08, 0.08)
    c.setLineWidth(0.9)
    c.line(bar_x0, bar_y, bar_x0 + bar_pt, bar_y)
    steps = int(bar_mm // 10)
    for i in range(steps + 1):
        tx = bar_x0 + (i * 10.0) * mm
        tick_h = 4.5 * mm if i in (0, steps) else (3.0 * mm if i * 10 == bar_mm / 2 else 1.8 * mm)
        c.line(tx, bar_y - tick_h / 2.0, tx, bar_y + tick_h / 2.0)
    c.setFillColorRGB(0.08, 0.08, 0.08)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString(center_x, bar_y - 6.0 * mm, label)


def _draw_caliper_bar_vertical(
    c: canvas.Canvas,
    bar_x: float,
    center_y: float,
    bar_mm: float,
) -> None:
    bar_pt = bar_mm * mm
    bar_y0 = center_y - bar_pt / 2.0
    c.setStrokeColorRGB(0.08, 0.08, 0.08)
    c.setLineWidth(1.0)
    c.line(bar_x, bar_y0, bar_x, bar_y0 + bar_pt)
    steps = int(bar_mm // 10)
    for i in range(steps + 1):
        ty = bar_y0 + (i * 10.0) * mm
        tick_w = 6.0 * mm if i in (0, steps) else (4.0 * mm if i * 10 == bar_mm / 2 else 2.2 * mm)
        c.line(bar_x - tick_w / 2.0, ty, bar_x + tick_w / 2.0, ty)
        if i in (0, steps // 2, steps):
            c.setFillColorRGB(0.1, 0.1, 0.1)
            c.setFont("Helvetica-Bold", 7.5)
            c.drawString(bar_x + 4.5 * mm, ty - 2.5, f"{i * 10} mm")


def _draw_crosshair(c: canvas.Canvas, cx: float, cy: float, arm_pt: float = 3.5 * mm) -> None:
    c.saveState()
    c.setStrokeColorRGB(0.12, 0.45, 0.85)
    c.setLineWidth(0.6)
    c.line(cx - arm_pt, cy, cx + arm_pt, cy)
    c.line(cx, cy - arm_pt, cx, cy + arm_pt)
    c.circle(cx, cy, 1.4 * mm, stroke=1, fill=0)
    c.restoreState()


def _write_tiled_xl_pdf(
    pdf_path: Path,
    mat_rgb: np.ndarray,
    layout: Dict,
    preset: MatPreset,
    paper: Literal["letter", "a4"],
) -> None:
    """Generate a 3×3 tiled 100%-scale Letter/A4 PDF with 12 mm overlap zones, alignment crosshairs, and Page 10 assembly map."""
    page_w, page_h = LETTER if paper == "letter" else A4
    c = canvas.Canvas(str(pdf_path), pagesize=(page_w, page_h))
    c.setTitle(f"OrbitScan Studio XL 450 mm Calibration Mat — 3x3 Tiled ({paper.upper()})")

    border_mm = float(layout["outer_border_mm"])
    img_h, img_w = mat_rgb.shape[:2]
    px_per_mm_x = img_w / border_mm
    px_per_mm_y = img_h / border_mm

    grid_n = 3
    step_mm = border_mm / float(grid_n)  # 173.3333 mm core tile
    half_overlap_mm = 6.0  # 6 mm per side = 12 mm total overlap between adjacent tiles!

    tile_num = 0
    for row in range(grid_n):
        for col in range(grid_n):
            tile_num += 1
            core_x0 = col * step_mm
            core_x1 = (col + 1) * step_mm
            core_y0 = row * step_mm
            core_y1 = (row + 1) * step_mm

            crop_x0 = max(0.0, core_x0 - half_overlap_mm)
            crop_x1 = min(border_mm, core_x1 + half_overlap_mm)
            crop_y0 = max(0.0, core_y0 - half_overlap_mm)
            crop_y1 = min(border_mm, core_y1 + half_overlap_mm)

            tile_w_mm = crop_x1 - crop_x0
            tile_h_mm = crop_y1 - crop_y0

            px_x0 = max(0, int(round(crop_x0 * px_per_mm_x)))
            px_x1 = min(img_w, int(round(crop_x1 * px_per_mm_x)))
            px_y0 = max(0, int(round(crop_y0 * px_per_mm_y)))
            px_y1 = min(img_h, int(round(crop_y1 * px_per_mm_y)))

            tile_arr = mat_rgb[px_y0:px_y1, px_x0:px_x1]
            buf = io.BytesIO()
            Image.fromarray(tile_arr).save(buf, format="PNG")
            buf.seek(0)

            # Header
            c.setFillColorRGB(0.06, 0.09, 0.16)
            c.setFont("Helvetica-Bold", 11.5)
            c.drawCentredString(
                page_w / 2.0,
                page_h - 13.5 * mm,
                f"OrbitScan Studio XL 450 mm Mat — Row {row + 1} Col {col + 1}  (Tile {tile_num}/9)",
            )
            c.setFont("Helvetica", 8.0)
            c.drawCentredString(
                page_w / 2.0,
                page_h - 18.5 * mm,
                "PRINT AT 100% / ACTUAL SIZE (DO NOT SCALE)  •  12 mm overlap band  •  Align blue + crosshairs and tape flat onto Ø520 mm platter",
            )

            # Center tile cleanly on page
            draw_w = tile_w_mm * mm
            draw_h = tile_h_mm * mm
            ox = (page_w - draw_w) / 2.0
            oy = (page_h - draw_h) / 2.0 + 4.0 * mm
            c.drawImage(ImageReader(buf), ox, oy, width=draw_w, height=draw_h)

            # Dashed seam lines + corner registration crosshairs at exact core tile boundaries
            seam_x0 = ox + (core_x0 - crop_x0) * mm
            seam_x1 = ox + (core_x1 - crop_x0) * mm
            # ReportLab Y grows upward while crop_y grows downward from top of mat!
            seam_y_top = oy + (crop_y1 - core_y0) * mm
            seam_y_bot = oy + (crop_y1 - core_y1) * mm

            c.saveState()
            c.setStrokeColorRGB(0.12, 0.45, 0.85)
            c.setLineWidth(0.55)
            c.setDash(3, 3)
            if col > 0:
                c.line(seam_x0, oy - 3 * mm, seam_x0, oy + draw_h + 3 * mm)
            if col < grid_n - 1:
                c.line(seam_x1, oy - 3 * mm, seam_x1, oy + draw_h + 3 * mm)
            if row > 0:
                c.line(ox - 3 * mm, seam_y_top, ox + draw_w + 3 * mm, seam_y_top)
            if row < grid_n - 1:
                c.line(ox - 3 * mm, seam_y_bot, ox + draw_w + 3 * mm, seam_y_bot)
            c.restoreState()

            for cx_pt in (seam_x0, seam_x1):
                for cy_pt in (seam_y_bot, seam_y_top):
                    _draw_crosshair(c, cx_pt, cy_pt)

            # Quick 150 mm tile scale verification bar + footer
            _draw_caliper_bar_horizontal(
                c,
                page_w / 2.0,
                21.0 * mm,
                150.0,
                "TILE SCALE CHECK: 150.0 mm  (Full 200.0 mm Caliper Bar on Page 10)",
            )
            c.setFillColorRGB(0.35, 0.38, 0.45)
            c.setFont("Helvetica", 7.2)
            c.drawCentredString(
                page_w / 2.0,
                10.5 * mm,
                f"Dict: {preset.dictionary_name}  |  24 × {preset.marker_size_mm:.0f} mm markers on Ø484 mm ring  |  Clear part zone: Ø450 mm  |  Page {tile_num}/10",
            )
            c.showPage()

    # Page 10: Assembly Map + Full 200.0 mm Vertical Caliper Verification Bar
    c.setFillColorRGB(0.06, 0.09, 0.16)
    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(page_w / 2.0, page_h - 18 * mm, "OrbitScan Studio — XL 450 mm Mat Assembly Guide & 200 mm Caliper Bar")
    c.setFont("Helvetica", 8.5)
    c.drawCentredString(
        page_w / 2.0,
        page_h - 24 * mm,
        "Verify the 200.0 mm bar on the right with digital calipers; enter any printer scaling offset in Studio Settings.",
    )

    # Draw 3x3 schematic grid on left half
    map_size = 96.0 * mm
    map_x = 24.0 * mm
    map_y = page_h / 2.0 - map_size / 2.0 + 18.0 * mm
    cell = map_size / 3.0
    c.setStrokeColorRGB(0.15, 0.25, 0.4)
    c.setLineWidth(0.9)
    for r in range(3):
        for col in range(3):
            rx = map_x + col * cell
            ry = map_y + (2 - r) * cell
            c.rect(rx, ry, cell, cell, stroke=1, fill=0)
            c.setFont("Helvetica-Bold", 9)
            c.drawCentredString(rx + cell / 2.0, ry + cell / 2.0 + 2 * mm, f"Row {r + 1} Col {col + 1}")
            c.setFont("Helvetica", 7.5)
            c.drawCentredString(rx + cell / 2.0, ry + cell / 2.0 - 4 * mm, f"Tile {r * 3 + col + 1}")

    # Assembly steps below map
    steps_y = map_y - 12 * mm
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(map_x, steps_y, "Quick Assembly (5 minutes):")
    c.setFont("Helvetica", 8.2)
    notes = [
        "1. Print Pages 1–9 at 100% / Actual Size on matte paper (never Fit to Page).",
        "2. Trim along one side of each blue dashed seam line (12 mm overlap zone).",
        "3. Overlay adjacent tiles until all blue + crosshairs align cleanly.",
        "4. Tape seams flat on the back, then trim along the outer Ø520 mm circle.",
        "5. Measure the 200.0 mm vertical bar on the right and enter into Studio if off.",
    ]
    for idx, line in enumerate(notes):
        c.drawString(map_x, steps_y - (idx + 1) * 5.5 * mm, line)

    # Full 200.0 mm vertical caliper bar on right side (zero margin clipping on Letter & A4!)
    bar_x = page_w - 42.0 * mm
    bar_cy = page_h / 2.0 - 4.0 * mm
    _draw_caliper_bar_vertical(c, bar_x, bar_cy, preset.caliper_bar_mm)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString(bar_x, bar_cy - (preset.caliper_bar_mm / 2.0) * mm - 8 * mm, f"EXACTLY {preset.caliper_bar_mm:.1f} mm")

    c.showPage()
    c.save()


def _write_poster_pdf(
    pdf_path: Path,
    png_path: Path,
    layout: Dict,
    preset: MatPreset,
) -> None:
    """Write a single-sheet 100%-scale poster PDF (540 × 540 mm for xl_450)."""
    border_mm = float(layout["outer_border_mm"])
    poster_mm = max(border_mm + 20.0, 540.0 if preset.name == "xl_450" else border_mm + 36.0)
    page_w = poster_mm * mm
    page_h = poster_mm * mm
    c = canvas.Canvas(str(pdf_path), pagesize=(page_w, page_h))
    c.setTitle(f"OrbitScan Studio Precision Calibration Mat ({preset.label} — Poster)")

    border_pt = border_mm * mm
    mat_x = (page_w - border_pt) / 2.0
    mat_y = (page_h - border_pt) / 2.0

    c.setFillColorRGB(0.06, 0.09, 0.16)
    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(
        page_w / 2.0,
        page_h - 6.5 * mm,
        f"OrbitScan Studio — Precision Turntable Mat ({preset.name.upper()})  •  PRINT AT 100% ACTUAL SIZE  •  {layout['marker_count']} × {preset.marker_size_mm:.0f} mm ArUco Markers",
    )

    c.drawImage(ImageReader(str(png_path)), mat_x, mat_y, width=border_pt, height=border_pt)

    # Draw 200 mm caliper verification bar cleanly inside bottom margin
    bar_pt = preset.caliper_bar_mm * mm
    bar_x0 = (page_w - bar_pt) / 2.0
    bar_y = 6.2 * mm
    c.setStrokeColorRGB(0.08, 0.08, 0.08)
    c.setLineWidth(0.9)
    c.line(bar_x0, bar_y, bar_x0 + bar_pt, bar_y)
    steps = int(preset.caliper_bar_mm // 10)
    for i in range(steps + 1):
        tx = bar_x0 + (i * 10.0) * mm
        tick_h = 3.2 * mm if i in (0, steps) else (2.2 * mm if i * 10 == preset.caliper_bar_mm / 2 else 1.3 * mm)
        c.line(tx, bar_y - tick_h / 2.0, tx, bar_y + tick_h / 2.0)
    c.setFont("Helvetica-Bold", 7.8)
    c.drawCentredString(page_w / 2.0, 1.8 * mm, f"CALIPER VERIFICATION BAR: EXACTLY {preset.caliper_bar_mm:.1f} mm")

    c.showPage()
    c.save()


def generate_calibration_mat_files(
    output_dir: Path,
    preset_name: PresetName = "standard",
    paper: PaperName = "letter",
) -> Dict[str, Path]:
    """Write print-ready PDF, high-DPI PNG, and JSON layout into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    preset = PRESETS[preset_name]
    render_dpi = 200 if preset_name == "xl_450" else 300
    mat_rgb, layout = render_mat_png(preset_name=preset_name, dpi=render_dpi)

    png_path = output_dir / f"orbitscan_mat_{preset_name}.png"
    json_path = output_dir / f"orbitscan_mat_{preset_name}.json"
    pdf_path = output_dir / f"orbitscan_mat_{preset_name}_{paper}.pdf"

    Image.fromarray(mat_rgb).save(png_path, dpi=(render_dpi, render_dpi))
    json_path.write_text(json.dumps(layout, indent=2), encoding="utf-8")

    if paper == "poster":
        _write_poster_pdf(pdf_path, png_path, layout, preset)
    elif preset_name == "xl_450":
        _write_tiled_xl_pdf(pdf_path, mat_rgb, layout, preset, paper)
    else:
        # Standard / Macro single-sheet Letter or A4 PDF at 100% scale
        page_w, page_h = LETTER if paper == "letter" else A4
        c = canvas.Canvas(str(pdf_path), pagesize=(page_w, page_h))
        c.setTitle(f"OrbitScan Studio Precision Calibration Mat ({preset.label})")

        border_pt = layout["outer_border_mm"] * mm
        mat_x = (page_w - border_pt) / 2.0
        mat_y = (page_h - border_pt) / 2.0 + 12 * mm

        c.setFont("Helvetica-Bold", 13)
        c.drawCentredString(page_w / 2.0, page_h - 16 * mm, f"OrbitScan Studio — Precision Turntable Mat ({preset.name.upper()})")
        c.setFont("Helvetica", 8.5)
        c.drawCentredString(
            page_w / 2.0,
            page_h - 21 * mm,
            "PRINT AT 100% / ACTUAL SIZE (DO NOT FIT TO PAGE)  •  Place plastic part inside center circle  •  Verify scale bar below with calipers",
        )

        c.drawImage(ImageReader(str(png_path)), mat_x, mat_y, width=border_pt, height=border_pt)

        _draw_caliper_bar_horizontal(
            c,
            page_w / 2.0,
            20.0 * mm,
            preset.caliper_bar_mm,
            f"CALIPER VERIFICATION BAR: EXACTLY {preset.caliper_bar_mm:.1f} mm",
        )
        c.setFont("Helvetica", 7.5)
        c.drawCentredString(
            page_w / 2.0,
            9.5 * mm,
            f"Dict: {preset.dictionary_name}  |  Markers: {layout['marker_count']} × {preset.marker_size_mm:.1f} mm  |  Outer Span: {layout['outer_span_mm']:.1f} mm  |  Matte paper recommended to avoid glare",
        )

        c.showPage()
        c.save()

    return {
        "pdf": pdf_path,
        "png": png_path,
        "json": json_path,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Multi-Color 3D-Printable ArUco Calibration Plates & Built-In Platters (.3mf)
# ─────────────────────────────────────────────────────────────────────────────

MULTICOLOR_3MF_PRESETS: Tuple[str, ...] = (
    "standard",
    "macro",
    "compact_platter",
    "lazy_susan_platter",
    "xl_platter",
    "center_puck",
)

XL_PLATTER_MARKER_ID_BASE = 100
XL_PLATTER_WEDGE_COUNT = 8
XL_PLATTER_MARKERS_PER_WEDGE = 3
XL_PLATTER_RING_RADIUS_MM = 241.0
XL_PLATTER_MARKER_SIZE_MM = 24.0
XL_PLATTER_LOCAL_ANGLES_DEG: Tuple[float, ...] = (10.0, 0.0, -10.0)

CENTER_PUCK_MARKER_ID_BASE = 140
CENTER_PUCK_OUTER_COUNT = 8
CENTER_PUCK_INNER_COUNT = 4
CENTER_PUCK_OUTER_RADIUS_MM = 42.0
CENTER_PUCK_INNER_RADIUS_MM = 19.0
CENTER_PUCK_MARKER_SIZE_MM = 14.0
CENTER_PUCK_DIAMETER_MM = 110.0
CENTER_PUCK_THICKNESS_MM = 2.4
CENTER_PUCK_CALIPER_BAR_MM = 80.0


def select_matching_layout(
    base_layout: Dict,
    detected_ids: Iterable[int],
    *,
    printer_scale_factor: float = 1.0,
) -> Dict:
    """Return the built-in platter or removable center-puck layout if detected IDs match it better than ``base_layout``."""
    id_set = {int(mid) for mid in detected_ids}
    if not id_set:
        return base_layout
    base_markers = base_layout.get("markers") or {}
    base_hits = sum(1 for mid in id_set if str(mid) in base_markers)
    xl_lo = XL_PLATTER_MARKER_ID_BASE
    xl_hi = xl_lo + XL_PLATTER_WEDGE_COUNT * XL_PLATTER_MARKERS_PER_WEDGE
    xl_hits = sum(1 for mid in id_set if xl_lo <= mid < xl_hi)
    puck_lo = CENTER_PUCK_MARKER_ID_BASE
    puck_hi = puck_lo + CENTER_PUCK_OUTER_COUNT + CENTER_PUCK_INNER_COUNT
    puck_hits = sum(1 for mid in id_set if puck_lo <= mid < puck_hi)
    if puck_hits > base_hits and puck_hits >= xl_hits:
        return compute_center_puck_layout(printer_scale_factor=printer_scale_factor)
    if xl_hits > base_hits:
        return compute_xl_platter_layout(printer_scale_factor=printer_scale_factor)
    return base_layout


def compute_center_puck_layout(printer_scale_factor: float = 1.0) -> Dict:
    """Compute exact 3D mm corners for the removable Ø110 mm center calibration puck/card.

    Uses dedicated DICT_5X5_250 IDs 140..151 (zero collision with paper mats 0..23 or
    XL platter rim markers 100..123):
      - Outer ring (IDs 140..147): 8 tangentially-aligned 14 mm markers at R = 42.0 mm
      - Inner ring (IDs 148..151): 4 tangentially-aligned 14 mm markers at R = 19.0 mm
    """
    s = float(printer_scale_factor)
    size = CENTER_PUCK_MARKER_SIZE_MM * s
    half = size / 2.0
    r_outer = CENTER_PUCK_OUTER_RADIUS_MM * s
    r_inner = CENTER_PUCK_INNER_RADIUS_MM * s
    markers: Dict[str, Dict] = {}

    def _add_ring(ring_name: str, id_start: int, count: int, radius: float) -> None:
        step_deg = 360.0 / float(count)
        for idx in range(count):
            mid = id_start + idx
            theta_deg = 90.0 - idx * step_deg
            rad = math.radians(theta_deg)
            ux_r, uy_r = math.cos(rad), math.sin(rad)       # Marker UP (outward radial)
            ux_t, uy_t = math.sin(rad), -math.cos(rad)      # Marker RIGHT (clockwise tangent)
            cx = radius * ux_r
            cy = radius * uy_r
            corners_mm = [
                [round(cx - half * ux_t + half * ux_r, 4), round(cy - half * uy_t + half * uy_r, 4), 0.0],  # TL
                [round(cx + half * ux_t + half * ux_r, 4), round(cy + half * uy_t + half * uy_r, 4), 0.0],  # TR
                [round(cx + half * ux_t - half * ux_r, 4), round(cy + half * uy_t - half * uy_r, 4), 0.0],  # BR
                [round(cx - half * ux_t - half * ux_r, 4), round(cy - half * uy_t - half * uy_r, 4), 0.0],  # BL
            ]
            markers[str(mid)] = {
                "id": mid,
                "ring": ring_name,
                "angle_deg": round(theta_deg, 2),
                "center_mm": [round(cx, 4), round(cy, 4), 0.0],
                "size_mm": round(size, 4),
                "corners_mm": corners_mm,
            }

    _add_ring("outer", CENTER_PUCK_MARKER_ID_BASE, CENTER_PUCK_OUTER_COUNT, r_outer)
    _add_ring("inner", CENTER_PUCK_MARKER_ID_BASE + CENTER_PUCK_OUTER_COUNT, CENTER_PUCK_INNER_COUNT, r_inner)

    return {
        "preset": {
            "name": "center_puck",
            "label": "Removable Center Calibration Puck/Card (Ø110 mm, 12 ArUco IDs 140–151)",
            "dictionary_name": "DICT_5X5_250",
            "marker_size_mm": round(size, 4),
            "part_zone_diameter_mm": round(CENTER_PUCK_DIAMETER_MM * s, 4),
            "outer_border_mm": round(CENTER_PUCK_DIAMETER_MM * s, 4),
            "caliper_bar_mm": round(CENTER_PUCK_CALIPER_BAR_MM * s, 4),
        },
        "label": "Removable Center Calibration Puck/Card (Ø110 mm, 12 ArUco IDs 140–151)",
        "dictionary": "DICT_5X5_250",
        "layout_mode": "dual_ring_rotated",
        "printer_scale_factor": s,
        "marker_count": len(markers),
        "marker_size_mm": round(size, 4),
        "outer_ring_radius_mm": round(r_outer, 4),
        "inner_ring_radius_mm": round(r_inner, 4),
        "part_zone_diameter_mm": round(CENTER_PUCK_DIAMETER_MM * s, 4),
        "outer_border_mm": round(CENTER_PUCK_DIAMETER_MM * s, 4),
        "outer_span_mm": round(2.0 * (r_outer + half), 4),
        "caliper_bar_mm": round(CENTER_PUCK_CALIPER_BAR_MM * s, 4),
        "markers": markers,
    }


def compute_xl_platter_layout(printer_scale_factor: float = 1.0) -> Dict:
    """Compute exact 3D mm corners for the 24 built-in multi-color XL platter ArUco markers.

    Uses dedicated DICT_5X5_250 IDs 100..123 (3 tangentially-aligned 24 mm markers per 45° wedge
    at R = 238 mm, cleanly between the seam pin holes at ±17°/±20.3° and inside the Ø517.6 mm
    top chamfer) so built-in XL platter markers never collide with paper xl_450 IDs 0..23.
    Wedge 1 sits at 12 o'clock (+Y, 90°), progressing clockwise in 45° steps (Wedge 1..8).
    """
    s = float(printer_scale_factor)
    r_ring = XL_PLATTER_RING_RADIUS_MM * s
    size = XL_PLATTER_MARKER_SIZE_MM * s
    half = size / 2.0

    markers: Dict[str, Dict] = {}
    for w_idx in range(XL_PLATTER_WEDGE_COUNT):
        wedge_deg = 90.0 - w_idx * 45.0
        for j_idx, local_deg in enumerate(XL_PLATTER_LOCAL_ANGLES_DEG):
            mid = XL_PLATTER_MARKER_ID_BASE + w_idx * XL_PLATTER_MARKERS_PER_WEDGE + j_idx
            theta_deg = wedge_deg + local_deg
            rad = math.radians(theta_deg)
            ux_r, uy_r = math.cos(rad), math.sin(rad)       # Marker UP (outward radial)
            ux_t, uy_t = math.sin(rad), -math.cos(rad)      # Marker RIGHT (clockwise tangent)
            cx = r_ring * ux_r
            cy = r_ring * uy_r
            corners_mm = [
                [round(cx - half * ux_t + half * ux_r, 4), round(cy - half * uy_t + half * uy_r, 4), 0.0],  # TL
                [round(cx + half * ux_t + half * ux_r, 4), round(cy + half * uy_t + half * uy_r, 4), 0.0],  # TR
                [round(cx + half * ux_t - half * ux_r, 4), round(cy + half * uy_t - half * uy_r, 4), 0.0],  # BR
                [round(cx - half * ux_t - half * ux_r, 4), round(cy - half * uy_t - half * uy_r, 4), 0.0],  # BL
            ]
            markers[str(mid)] = {
                "id": mid,
                "wedge": w_idx + 1,
                "slot_in_wedge": j_idx + 1,
                "angle_deg": round(theta_deg, 2),
                "center_mm": [round(cx, 4), round(cy, 4), 0.0],
                "size_mm": round(size, 4),
                "corners_mm": corners_mm,
            }

    return {
        "preset": {
            "name": "xl_450_platter",
            "label": "XL Built-In Multi-Color Platter (8 Interlocking Wedges, Ø520 mm)",
            "dictionary_name": "DICT_5X5_250",
            "marker_size_mm": round(size, 4),
            "part_zone_diameter_mm": round(450.0 * s, 4),
            "outer_border_mm": round(520.0 * s, 4),
            "caliper_bar_mm": round(200.0 * s, 4),
        },
        "label": "XL Built-In Multi-Color Platter (8 Interlocking Wedges, Ø520 mm)",
        "dictionary": "DICT_5X5_250",
        "layout_mode": "ring_rotated",
        "printer_scale_factor": s,
        "marker_count": len(markers),
        "marker_size_mm": round(size, 4),
        "ring_radius_mm": round(r_ring, 4),
        "part_zone_diameter_mm": round(450.0 * s, 4),
        "outer_border_mm": round(520.0 * s, 4),
        "outer_span_mm": round(2.0 * (r_ring + half), 4),
        "caliper_bar_mm": round(200.0 * s, 4),
        "markers": markers,
    }


_3MF_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
  <Default Extension="config" ContentType="application/xml"/>
</Types>
"""

_3MF_RELS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

_3MF_MODEL_RELS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

_BAMBU_H2C_PROFILE_DIR = Path(__file__).resolve().parent.parent / "tools" / "meshkit" / "src" / "meshkit" / "profiles" / "h2c"


def _build_bambu_project_settings_json() -> bytes:
    """Build a valid 2-filament Bambu Studio project_settings.config (Slot 1 Matte White, Slot 2 Matte Black)."""
    mach_p = _BAMBU_H2C_PROFILE_DIR / "mach.json"
    proc_p = _BAMBU_H2C_PROFILE_DIR / "proc_base.json"
    pla_p = _BAMBU_H2C_PROFILE_DIR / "pla.json"
    if not (mach_p.is_file() and proc_p.is_file() and pla_p.is_file()):
        # Minimal fallback if meshkit profiles are absent
        return json.dumps(
            {
                "from": "project",
                "version": "02.09.02.65",
                "filament_colour": ["#F4F4F2", "#141414"],
                "default_filament_colour": ["#F4F4F2", "#141414"],
                "filament_type": ["PLA", "PLA"],
                "filament_settings_id": ["Generic PLA", "Generic PLA"],
                "enable_prime_tower": "1",
                "prime_tower_width": "20",
            },
            indent=2,
        ).encode("utf-8")

    mach = json.loads(mach_p.read_text(encoding="utf-8"))
    proc = json.loads(proc_p.read_text(encoding="utf-8"))
    pla = json.loads(pla_p.read_text(encoding="utf-8"))

    skip_meta = {
        "type",
        "name",
        "from",
        "inherits",
        "instantiation",
        "setting_id",
        "compatible_printers",
        "compatible_printers_condition",
    }
    proj: Dict[str, object] = {}
    for src in (mach, proc):
        for k, v in src.items():
            if k not in skip_meta:
                proj[k] = v
    for k, v in pla.items():
        if k in skip_meta:
            continue
        if isinstance(v, list) and len(v) == 1:
            proj[k] = [v[0], v[0]]
        elif not isinstance(v, list):
            proj[k] = v

    proj["from"] = "project"
    proj["version"] = "02.09.02.65"
    proj["filament_colour"] = ["#F4F4F2", "#141414"]
    proj["default_filament_colour"] = ["#F4F4F2", "#141414"]
    proj["filament_type"] = ["PLA", "PLA"]
    proj["filament_settings_id"] = [pla.get("name", "Generic PLA"), pla.get("name", "Generic PLA")]
    proj["printer_settings_id"] = mach.get("name", "Bambu Lab H2C 0.4 nozzle")
    proj["print_settings_id"] = proc.get("name", "0.20mm Standard @BBL H2C")
    proj["enable_prime_tower"] = "1"
    proj["prime_tower_width"] = "20"
    proj["enable_support"] = "0"
    return json.dumps(proj, indent=2).encode("utf-8")


def _build_bambu_multicolor_3mf_bytes(
    white_verts: np.ndarray,
    white_faces: np.ndarray,
    black_verts: np.ndarray,
    black_faces: np.ndarray,
    *,
    assembly_name: str,
    title: str,
    description: str,
    bed_center_xy: Tuple[float, float] = (162.5, 160.0),
) -> bytes:
    """Package two disjoint watertight bodies into a Bambu Studio + standard 3MF multi-color project.

    Opens directly in Bambu Studio / OrcaSlicer with Slot 1 = Matte White PLA (#F4F4F2) and
    Slot 2 = Matte Black PLA (#141414) already configured and assigned to the two bodies,
    while remaining standards-compliant 3MF Production Extension for PrusaSlicer and other tools.
    """
    # Center the combined assembly around XY=(0, 0) with Z_min=0 in object space, then place on bed center
    all_v = np.vstack([white_verts, black_verts])
    lo = all_v.min(axis=0)
    hi = all_v.max(axis=0)
    cx = float((lo[0] + hi[0]) / 2.0)
    cy = float((lo[1] + hi[1]) / 2.0)
    z0 = float(lo[2])
    offset = np.array([cx, cy, z0], dtype=np.float64)
    wv = white_verts - offset
    bv = black_verts - offset

    def _mesh_xml_lines(obj_id: int, obj_name: str, pindex: int, verts: np.ndarray, faces: np.ndarray) -> List[str]:
        out_l = [
            f'    <object id="{obj_id}" name="{escape(obj_name)}" type="model" pid="10" pindex="{pindex}">',
            "      <mesh>",
            "        <vertices>",
        ]
        out_l.extend(f'          <vertex x="{v[0]:.4f}" y="{v[1]:.4f}" z="{v[2]:.4f}"/>' for v in verts)
        out_l.append("        </vertices>")
        out_l.append("        <triangles>")
        out_l.extend(f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}"/>' for f in faces)
        out_l.append("        </triangles>")
        out_l.append("      </mesh>")
        out_l.append("    </object>")
        return out_l

    obj_lines: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">',
        "  <resources>",
        '    <basematerials id="10">',
        '      <base name="Matte White PLA (Slot 1)" displaycolor="#F4F4F2FF"/>',
        '      <base name="Matte Black PLA (Slot 2)" displaycolor="#141414FF"/>',
        "    </basematerials>",
    ]
    obj_lines.extend(_mesh_xml_lines(1, "Matte_White_Base", 0, wv, white_faces))
    obj_lines.extend(_mesh_xml_lines(2, "Matte_Black_ArUco_Inlay", 1, bv, black_faces))
    obj_lines.extend(["  </resources>", "</model>"])
    object_model_xml = "\n".join(obj_lines).encode("utf-8")

    # Deterministic UUIDs per assembly so output is reproducible
    ns_uuid = uuid.uuid5(uuid.NAMESPACE_DNS, f"orbitscan-studio.3mf.{assembly_name}")
    u_asm = str(uuid.uuid5(ns_uuid, "asm"))
    u_w = str(uuid.uuid5(ns_uuid, "white"))
    u_b = str(uuid.uuid5(ns_uuid, "black"))
    u_build = str(uuid.uuid5(ns_uuid, "build"))
    u_item = str(uuid.uuid5(ns_uuid, "item"))

    bx, by = float(bed_center_xy[0]), float(bed_center_xy[1])
    root_model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
        'requiredextensions="p">\n'
        '  <metadata name="Application">BambuStudio-02.09.02.65</metadata>\n'
        '  <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
        f'  <metadata name="Title">{escape(title)}</metadata>\n'
        '  <metadata name="License">CERN-OHL-S-2.0</metadata>\n'
        f'  <metadata name="Description">{escape(description)}</metadata>\n'
        "  <resources>\n"
        f'    <object id="3" name="{escape(assembly_name)}" p:UUID="{u_asm}" type="model">\n'
        "      <components>\n"
        f'        <component p:path="/3D/Objects/object_1.model" objectid="1" p:UUID="{u_w}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        f'        <component p:path="/3D/Objects/object_1.model" objectid="2" p:UUID="{u_b}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        "      </components>\n"
        "    </object>\n"
        "  </resources>\n"
        f'  <build p:UUID="{u_build}">\n'
        f'    <item objectid="3" p:UUID="{u_item}" transform="1 0 0 0 1 0 0 0 1 {bx:.4f} {by:.4f} 0" printable="1"/>\n'
        "  </build>\n"
        "</model>\n"
    ).encode("utf-8")

    model_settings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        '  <object id="3">\n'
        f'    <metadata key="name" value="{escape(assembly_name)}"/>\n'
        '    <metadata key="extruder" value="1"/>\n'
        f'    <part id="1" subtype="normal_part" uuid="{u_w}">\n'
        '      <metadata key="name" value="Matte_White_Base"/>\n'
        '      <metadata key="extruder" value="1"/>\n'
        "    </part>\n"
        f'    <part id="2" subtype="normal_part" uuid="{u_b}">\n'
        '      <metadata key="name" value="Matte_Black_ArUco_Inlay"/>\n'
        '      <metadata key="extruder" value="2"/>\n'
        "    </part>\n"
        "  </object>\n"
        "</config>\n"
    ).encode("utf-8")

    project_settings_bytes = _build_bambu_project_settings_json()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("[Content_Types].xml", _3MF_CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _3MF_RELS_XML)
        zf.writestr("3D/3dmodel.model", root_model_xml)
        zf.writestr("3D/_rels/3dmodel.model.rels", _3MF_MODEL_RELS_XML)
        zf.writestr("3D/Objects/object_1.model", object_model_xml)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
        zf.writestr("Metadata/project_settings.config", project_settings_bytes)
    return buf.getvalue()


def _rounded_rect_polygon_2d(width: float, height: float, radius: float, segs_per_corner: int = 12) -> List[List[float]]:
    """Return CCW 2D polygon vertices for a centered rounded rectangle."""
    hw = width / 2.0
    hh = height / 2.0
    r = max(0.0, min(radius, hw - 0.1, hh - 0.1))
    if r <= 1e-4:
        return [[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]]
    corners = [
        (hw - r, -hh + r, -math.pi / 2.0, 0.0),
        (hw - r, hh - r, 0.0, math.pi / 2.0),
        (-hw + r, hh - r, math.pi / 2.0, math.pi),
        (-hw + r, -hh + r, math.pi, 1.5 * math.pi),
    ]
    pts: List[List[float]] = []
    for cx, cy, a0, a1 in corners:
        for k in range(segs_per_corner):
            ang = a0 + (a1 - a0) * (k / float(segs_per_corner))
            pts.append([cx + r * math.cos(ang), cy + r * math.sin(ang)])
    return pts


def _manifold_to_verts_faces(m) -> Tuple[np.ndarray, np.ndarray]:
    mesh = m.to_mesh()
    verts = np.asarray(mesh.vert_properties[:, :3], dtype=np.float64)
    faces = np.asarray(mesh.tri_verts, dtype=np.int64)
    return verts, faces


def _build_square_aruco_inlay_boxes(
    preset_name: Literal["standard", "macro"],
    *,
    z_top: float,
    inlay_depth: float = 0.6,
    include_crosshair: bool = True,
    xy_pad: float = 0.004,
):
    """Build manifold3d inlay & overshoot-cutter boxes in FACE-UP platter coordinates (z in [z_top-inlay_depth, z_top])."""
    import manifold3d

    preset = PRESETS[preset_name]
    layout = compute_mat_layout(preset_name=preset_name, printer_scale_factor=1.0)
    aruco_dict = get_aruco_dictionary(preset.dictionary_name)
    outer_mm = float(preset.outer_border_mm)

    z_in = z_top - inlay_depth
    z_cut_h = inlay_depth + 0.08  # Overshoot past z_top so subtraction never leaves coplanar slivers

    black_boxes = []
    cut_boxes = []

    def _add_rect(x0: float, x1: float, y0: float, y1: float) -> None:
        dx = (x1 - x0) + 2.0 * xy_pad
        dy = (y1 - y0) + 2.0 * xy_pad
        tx = x0 - xy_pad
        ty = y0 - xy_pad
        black_boxes.append(manifold3d.Manifold.cube([dx, dy, inlay_depth], center=False).translate([tx, ty, z_in]))
        cut_boxes.append(manifold3d.Manifold.cube([dx, dy, z_cut_h], center=False).translate([tx, ty, z_in]))

    for m in layout["markers"].values():
        mid = int(m["id"])
        cx = float(m["center_mm"][0])
        cy = float(m["center_mm"][1])
        size = float(m["size_mm"])
        half = size / 2.0
        cell = size / 7.0
        grid = cv2.aruco.generateImageMarker(aruco_dict, mid, 7)
        for r in range(7):
            y_top = cy + half - r * cell
            y_bot = y_top - cell
            c = 0
            while c < 7:
                if int(grid[r, c]) < 128:
                    c_end = c + 1
                    while c_end < 7 and int(grid[r, c_end]) < 128:
                        c_end += 1
                    _add_rect(cx - half + c * cell, cx - half + c_end * cell, y_bot, y_top)
                    c = c_end
                else:
                    c += 1

    # Caliper verification bar tucked in bottom quiet margin
    bar_len = float(preset.caliper_bar_mm)
    bar_h = 1.6 if preset_name == "standard" else 1.2
    bar_y = -(outer_mm / 2.0) + (3.0 if preset_name == "standard" else 2.2)
    _add_rect(-bar_len / 2.0, bar_len / 2.0, bar_y - bar_h / 2.0, bar_y + bar_h / 2.0)
    tick_w = 1.0
    tick_h = 3.2 if preset_name == "standard" else 2.4
    _add_rect(-bar_len / 2.0, -bar_len / 2.0 + tick_w, bar_y - tick_h / 2.0, bar_y + tick_h / 2.0)
    _add_rect(bar_len / 2.0 - tick_w, bar_len / 2.0, bar_y - tick_h / 2.0, bar_y + tick_h / 2.0)

    if include_crosshair:
        cross_arm = 6.0 if preset_name == "standard" else 4.0
        cross_w = 1.2
        _add_rect(-cross_arm, cross_arm, -cross_w / 2.0, cross_w / 2.0)
        _add_rect(-cross_w / 2.0, cross_w / 2.0, -cross_arm, cross_arm)

    return (
        manifold3d.Manifold.batch_boolean(black_boxes, manifold3d.OpType.Add),
        manifold3d.Manifold.batch_boolean(cut_boxes, manifold3d.OpType.Add),
    )


def _build_xl_wedge_inlay_manifolds(wedge_index: int, *, z_top: float, inlay_depth: float = 0.6, xy_pad: float = 0.004):
    """Build the 3 tangentially-aligned 24 mm ArUco markers + assembly pip dots for XL wedge `wedge_index` (1..8)
    in the wedge's local assembled coordinates (wedge centerline along +X, scan face at z = z_top)."""
    import manifold3d

    if wedge_index < 1 or wedge_index > XL_PLATTER_WEDGE_COUNT:
        raise ValueError(f"XL platter wedge index must be 1..{XL_PLATTER_WEDGE_COUNT}, got {wedge_index}")

    aruco_dict = get_aruco_dictionary("DICT_5X5_250")
    r_ring = XL_PLATTER_RING_RADIUS_MM
    size = XL_PLATTER_MARKER_SIZE_MM
    half = size / 2.0
    cell = size / 7.0
    z_in = z_top - inlay_depth
    z_cut_h = inlay_depth + 0.08

    black_boxes = []
    cut_boxes = []

    for j_idx, local_deg in enumerate(XL_PLATTER_LOCAL_ANGLES_DEG):
        mid = XL_PLATTER_MARKER_ID_BASE + (wedge_index - 1) * XL_PLATTER_MARKERS_PER_WEDGE + j_idx
        grid = cv2.aruco.generateImageMarker(aruco_dict, mid, 7)

        # Build marker centered at (0, 0) where +X = marker RIGHT (u_t) and +Y = marker UP (u_r),
        # then rotate by (local_deg - 90°) around Z so +Y maps to outward radial (cos local_deg, sin local_deg)
        # and +X maps to clockwise tangent (sin local_deg, -cos local_deg), and translate to R_ring along local_deg!
        rot_z_deg = local_deg - 90.0
        rad = math.radians(local_deg)
        cx = r_ring * math.cos(rad)
        cy = r_ring * math.sin(rad)

        for r in range(7):
            y_top = half - r * cell
            y_bot = y_top - cell
            c = 0
            while c < 7:
                if int(grid[r, c]) < 128:
                    c_end = c + 1
                    while c_end < 7 and int(grid[r, c_end]) < 128:
                        c_end += 1
                    x_left = -half + c * cell
                    x_right = -half + c_end * cell
                    dx = (x_right - x_left) + 2.0 * xy_pad
                    dy = (y_top - y_bot) + 2.0 * xy_pad
                    tx = x_left - xy_pad
                    ty = y_bot - xy_pad
                    b_box = (
                        manifold3d.Manifold.cube([dx, dy, inlay_depth], center=False)
                        .translate([tx, ty, z_in])
                        .rotate([0.0, 0.0, rot_z_deg])
                        .translate([cx, cy, 0.0])
                    )
                    c_box = (
                        manifold3d.Manifold.cube([dx, dy, z_cut_h], center=False)
                        .translate([tx, ty, z_in])
                        .rotate([0.0, 0.0, rot_z_deg])
                        .translate([cx, cy, 0.0])
                    )
                    black_boxes.append(b_box)
                    cut_boxes.append(c_box)
                    c = c_end
                else:
                    c += 1

    # Add 1..8 subtle tactile/visual black index pips on the inner hub lip (R = 68 mm)
    # so clockwise assembly order (Wedge 1 -> Wedge 8) is obvious at a glance!
    pip_r = 68.0
    pip_spacing = 3.2
    start_y = -0.5 * (wedge_index - 1) * pip_spacing
    for p_i in range(wedge_index):
        py = start_y + p_i * pip_spacing
        black_boxes.append(manifold3d.Manifold.cylinder(inlay_depth, 1.0, 1.0, quality=16).translate([pip_r, py, z_in]))
        cut_boxes.append(manifold3d.Manifold.cylinder(z_cut_h, 1.0, 1.0, quality=16).translate([pip_r, py, z_in]))

    return (
        manifold3d.Manifold.batch_boolean(black_boxes, manifold3d.OpType.Add),
        manifold3d.Manifold.batch_boolean(cut_boxes, manifold3d.OpType.Add),
    )


def _build_center_puck_inlay_manifolds(*, z_top: float, inlay_depth: float = 0.6, xy_pad: float = 0.004):
    """Build the 12 tangentially-aligned 14 mm ArUco markers (IDs 140..151), center crosshair,
    and 12 o'clock alignment triangle for the removable Ø110 mm center calibration puck."""
    import manifold3d

    layout = compute_center_puck_layout(printer_scale_factor=1.0)
    aruco_dict = get_aruco_dictionary("DICT_5X5_250")
    size = CENTER_PUCK_MARKER_SIZE_MM
    half = size / 2.0
    cell = size / 7.0
    z_in = z_top - inlay_depth
    z_cut_h = inlay_depth + 0.08

    black_boxes = []
    cut_boxes = []

    for m in layout["markers"].values():
        mid = int(m["id"])
        theta_deg = float(m["angle_deg"])
        cx = float(m["center_mm"][0])
        cy = float(m["center_mm"][1])
        rot_z_deg = theta_deg - 90.0
        grid = cv2.aruco.generateImageMarker(aruco_dict, mid, 7)

        for r in range(7):
            y_top = half - r * cell
            y_bot = y_top - cell
            c = 0
            while c < 7:
                if int(grid[r, c]) < 128:
                    c_end = c + 1
                    while c_end < 7 and int(grid[r, c_end]) < 128:
                        c_end += 1
                    x_left = -half + c * cell
                    x_right = -half + c_end * cell
                    dx = (x_right - x_left) + 2.0 * xy_pad
                    dy = (y_top - y_bot) + 2.0 * xy_pad
                    tx = x_left - xy_pad
                    ty = y_bot - xy_pad
                    black_boxes.append(
                        manifold3d.Manifold.cube([dx, dy, inlay_depth], center=False)
                        .translate([tx, ty, z_in])
                        .rotate([0.0, 0.0, rot_z_deg])
                        .translate([cx, cy, 0.0])
                    )
                    cut_boxes.append(
                        manifold3d.Manifold.cube([dx, dy, z_cut_h], center=False)
                        .translate([tx, ty, z_in])
                        .rotate([0.0, 0.0, rot_z_deg])
                        .translate([cx, cy, 0.0])
                    )
                    c = c_end
                else:
                    c += 1

    # Centered 6 × 6 mm alignment crosshair (1.0 mm wide) inside open Ø24 mm hub center
    black_boxes.append(manifold3d.Manifold.cube([6.0, 1.0, inlay_depth], center=False).translate([-3.0, -0.5, z_in]))
    cut_boxes.append(manifold3d.Manifold.cube([6.0, 1.0, z_cut_h], center=False).translate([-3.0, -0.5, z_in]))
    black_boxes.append(manifold3d.Manifold.cube([1.0, 6.0, inlay_depth], center=False).translate([-0.5, -3.0, z_in]))
    cut_boxes.append(manifold3d.Manifold.cube([1.0, 6.0, z_cut_h], center=False).translate([-0.5, -3.0, z_in]))

    # Crisp 12 o'clock (+Y) alignment triangle
    tri_cs = manifold3d.CrossSection([[[-2.5, 50.5], [2.5, 50.5], [0.0, 53.8]]])
    black_boxes.append(tri_cs.extrude(inlay_depth).translate([0.0, 0.0, z_in]))
    cut_boxes.append(tri_cs.extrude(z_cut_h).translate([0.0, 0.0, z_in]))

    return (
        manifold3d.Manifold.batch_boolean(black_boxes, manifold3d.OpType.Add),
        manifold3d.Manifold.batch_boolean(cut_boxes, manifold3d.OpType.Add),
    )


def render_center_puck_image(
    dpi: int = 300,
    printer_scale_factor: float = 1.0,
) -> Tuple[np.ndarray, Dict]:
    """Render a crisp 300 DPI printable PNG of the Ø110 mm removable center calibration puck/card."""
    layout = compute_center_puck_layout(printer_scale_factor=printer_scale_factor)
    aruco_dict = get_aruco_dictionary("DICT_5X5_250")
    s = float(printer_scale_factor)
    canvas_mm = 116.0 * s
    px_per_mm = dpi / 25.4
    side_px = int(round(canvas_mm * px_per_mm))
    img = np.full((side_px, side_px, 3), 255, dtype=np.uint8)

    def mm_to_px(x_mm: float, y_mm: float) -> Tuple[int, int]:
        px = int(round((x_mm + canvas_mm / 2.0) * px_per_mm))
        py = int(round((canvas_mm / 2.0 - y_mm) * px_per_mm))
        return px, py

    center_px = mm_to_px(0.0, 0.0)
    disc_r_px = int(round((CENTER_PUCK_DIAMETER_MM * s / 2.0) * px_per_mm))
    cv2.circle(img, center_px, disc_r_px, (165, 172, 182), max(1, int(round(0.35 * px_per_mm))), cv2.LINE_AA)

    # Center 6 × 6 mm crosshair
    cross_arm = 3.0 * s
    cross_w = max(1, int(round(1.0 * s * px_per_mm)))
    cv2.line(img, mm_to_px(-cross_arm, 0.0), mm_to_px(cross_arm, 0.0), (20, 20, 20), cross_w)
    cv2.line(img, mm_to_px(0.0, -cross_arm), mm_to_px(0.0, cross_arm), (20, 20, 20), cross_w)

    # 12 o'clock (+Y) alignment triangle
    tri_pts = np.array([mm_to_px(-2.5 * s, 50.5 * s), mm_to_px(2.5 * s, 50.5 * s), mm_to_px(0.0, 53.8 * s)], dtype=np.int32)
    cv2.fillConvexPoly(img, tri_pts, (20, 20, 20))

    # Draw all 12 rotated ArUco markers using run-length merged exact millimeter polygons
    size = float(layout["marker_size_mm"])
    half = size / 2.0
    cell = size / 7.0
    for m in layout["markers"].values():
        mid = int(m["id"])
        theta_deg = float(m["angle_deg"])
        rad = math.radians(theta_deg)
        ux_r, uy_r = math.cos(rad), math.sin(rad)
        ux_t, uy_t = math.sin(rad), -math.cos(rad)
        cx = float(m["center_mm"][0])
        cy = float(m["center_mm"][1])
        grid = cv2.aruco.generateImageMarker(aruco_dict, mid, 7)

        for r in range(7):
            y_top = half - r * cell
            y_bot = y_top - cell
            c_idx = 0
            while c_idx < 7:
                if int(grid[r, c_idx]) < 128:
                    c_end = c_idx + 1
                    while c_end < 7 and int(grid[r, c_end]) < 128:
                        c_end += 1
                    x_left = -half + c_idx * cell
                    x_right = -half + c_end * cell
                    poly_mm = [
                        (x_left, y_top),
                        (x_right, y_top),
                        (x_right, y_bot),
                        (x_left, y_bot),
                    ]
                    pts_px = []
                    for xl, yl in poly_mm:
                        wx = cx + xl * ux_t + yl * ux_r
                        wy = cy + xl * uy_t + yl * uy_r
                        pts_px.append(mm_to_px(wx, wy))
                    cv2.fillConvexPoly(img, np.array(pts_px, dtype=np.int32), (0, 0, 0))
                    c_idx = c_end
                else:
                    c_idx += 1

    return img, layout


def generate_center_puck_card_files(
    output_dir: Path,
    paper: Literal["letter", "a4"] = "letter",
    dpi: int = 300,
) -> Dict[str, Path]:
    """Generate 100%-scale vector PDF, 300 DPI PNG, and JSON spec for the Ø110 mm center calibration puck/card."""
    output_dir.mkdir(parents=True, exist_ok=True)
    img, layout = render_center_puck_image(dpi=dpi, printer_scale_factor=1.0)
    png_path = output_dir / "orbitscan_center_puck.png"
    json_path = output_dir / "orbitscan_center_puck.json"
    pdf_path = output_dir / f"orbitscan_center_puck_{paper}.pdf"

    Image.fromarray(img).save(png_path, dpi=(dpi, dpi))
    json_path.write_text(json.dumps(layout, indent=2), encoding="utf-8")

    page_w, page_h = LETTER if paper == "letter" else A4
    c = canvas.Canvas(str(pdf_path), pagesize=(page_w, page_h))
    c.setTitle(f"OrbitScan Studio Center Calibration Puck Card Ø110 mm ({paper.upper()})")

    cx_page = page_w / 2.0
    cy_page = page_h / 2.0 + 12.0 * mm

    # Header instructions
    c.setFillColorRGB(0.08, 0.08, 0.1)
    c.setFont("Helvetica-Bold", 14)
    c.drawCentredString(cx_page, page_h - 18.0 * mm, "OrbitScan Center Calibration Card (Ø110 mm)")
    c.setFont("Helvetica", 9.0)
    c.drawCentredString(
        cx_page,
        page_h - 24.5 * mm,
        "PRINT AT EXACT 100% / ACTUAL SIZE (DO NOT SCALE TO FIT)  ·  Matte paper or cardstock recommended",
    )
    c.setFont("Helvetica", 8.0)
    c.setFillColorRGB(0.28, 0.30, 0.35)
    c.drawCentredString(
        cx_page,
        page_h - 30.0 * mm,
        "Cut along the Ø110 mm dashed circle, center on the turntable hub for 1.5×/2×/3×/TrueDepth calibration, then remove to scan.",
    )

    # Dashed Ø110 mm cut circle
    c.saveState()
    c.setStrokeColorRGB(0.45, 0.48, 0.54)
    c.setLineWidth(0.75)
    c.setDash(4, 3)
    c.circle(cx_page, cy_page, (CENTER_PUCK_DIAMETER_MM / 2.0) * mm, stroke=1, fill=0)
    c.restoreState()

    # Center 6 × 6 mm alignment crosshair
    c.saveState()
    c.setStrokeColorRGB(0.06, 0.06, 0.06)
    c.setLineWidth(1.0 * mm)
    c.line(cx_page - 3.0 * mm, cy_page, cx_page + 3.0 * mm, cy_page)
    c.line(cx_page, cy_page - 3.0 * mm, cx_page, cy_page + 3.0 * mm)

    # 12 o'clock (+Y) alignment triangle
    c.setFillColorRGB(0.06, 0.06, 0.06)
    tri_path = c.beginPath()
    tri_path.moveTo(cx_page - 2.5 * mm, cy_page + 50.5 * mm)
    tri_path.lineTo(cx_page + 2.5 * mm, cy_page + 50.5 * mm)
    tri_path.lineTo(cx_page, cy_page + 53.8 * mm)
    tri_path.close()
    c.drawPath(tri_path, stroke=0, fill=1)
    c.restoreState()

    # Draw all 12 vector ArUco markers (DICT_5X5_250 IDs 140..151)
    aruco_dict = get_aruco_dictionary("DICT_5X5_250")
    size = CENTER_PUCK_MARKER_SIZE_MM
    half = size / 2.0
    cell = size / 7.0
    c.setFillColorRGB(0.0, 0.0, 0.0)
    for m in layout["markers"].values():
        mid = int(m["id"])
        theta_deg = float(m["angle_deg"])
        mx = float(m["center_mm"][0])
        my = float(m["center_mm"][1])
        grid = cv2.aruco.generateImageMarker(aruco_dict, mid, 7)

        c.saveState()
        c.translate(cx_page + mx * mm, cy_page + my * mm)
        c.rotate(theta_deg - 90.0)
        for r in range(7):
            y_bot = (half - (r + 1) * cell) * mm
            cell_h = cell * mm
            col = 0
            while col < 7:
                if int(grid[r, col]) < 128:
                    col_end = col + 1
                    while col_end < 7 and int(grid[r, col_end]) < 128:
                        col_end += 1
                    x_left = (-half + col * cell) * mm
                    rect_w = ((col_end - col) * cell) * mm
                    c.rect(x_left, y_bot, rect_w, cell_h, stroke=0, fill=1)
                    col = col_end
                else:
                    col += 1
        c.restoreState()

    # Horizontal 80 mm caliper verification bar below the disc
    _draw_caliper_bar_horizontal(
        c,
        cx_page,
        cy_page - (CENTER_PUCK_DIAMETER_MM / 2.0 + 18.0) * mm,
        CENTER_PUCK_CALIPER_BAR_MM,
        "CALIPER CHECK: EXACTLY 80.0 mm (End-to-End)",
    )

    c.setFillColorRGB(0.25, 0.27, 0.32)
    c.setFont("Helvetica", 7.8)
    c.drawCentredString(
        cx_page,
        14.0 * mm,
        "Dict: DICT_5X5_250  |  IDs: 140–151 (8 outer @ R=42 mm, 4 inner @ R=19 mm, 14.0 mm markers)  |  Auto-detected by OrbitScan Studio",
    )
    c.setFont("Helvetica", 7.2)
    c.drawCentredString(
        cx_page,
        9.5 * mm,
        "License: CERN-OHL-S-2.0  |  Pairs with 3D-printed orbitscan_center_puck_multicolor.3mf",
    )

    c.showPage()
    c.save()
    return {
        "pdf": pdf_path,
        "png": png_path,
        "json": json_path,
    }


def build_multicolor_calibration_mat_3mf(
    preset_name: str = "standard",
    *,
    plate: int = 1,
    thickness_mm: float = 2.0,
    inlay_depth_mm: float = 0.6,
    face_down: bool = True,
) -> bytes:
    """Build a watertight 2-color Bambu Studio `.3mf` calibration plate, puck, or built-in platter.

    All outputs include `Metadata/project_settings.config` + `Metadata/model_settings.config`
    so Bambu Studio / OrcaSlicer open with **Slot 1 = Matte White PLA (#F4F4F2)** and
    **Slot 2 = Matte Black PLA (#141414)** already configured and assigned!

    Supported ``preset_name`` values:
    - ``standard``:           184 × 184 × 2.0 mm drop-in multi-color calibration plate (IDs 0..19)
    - ``macro``:              112 × 112 × 2.0 mm drop-in multi-color macro plate (IDs 0..19)
    - ``compact_platter``:    Built-in 202 × 202 mm AutoRig Compact geared platter w/ ArUco IDs 0..19
    - ``lazy_susan_platter``: Built-in 202 × 202 mm Manual Lazy Susan platter w/ ArUco IDs 0..19
    - ``xl_platter``:         Built-in AutoRig XL 45° platter rim wedge (`plate=1..8`, IDs 100..123)
    - ``center_puck``:        Removable Ø110 × 2.4 mm center calibration puck w/ ArUco IDs 140..151
    """
    if preset_name not in MULTICOLOR_3MF_PRESETS:
        raise ValueError(
            f"Unsupported multi-color .3mf preset '{preset_name}'. "
            f"Choose one of: {', '.join(MULTICOLOR_3MF_PRESETS)}."
        )

    import manifold3d

    inlay_depth = max(0.2, min(1.2, float(inlay_depth_mm)))

    if preset_name in ("standard", "macro"):
        thickness = max(1.0, min(6.0, float(thickness_mm)))
        outer_mm = float(PRESETS[preset_name].outer_border_mm)
        corner_r = 6.0 if preset_name == "standard" else 4.0
        plate_poly = _rounded_rect_polygon_2d(outer_mm, outer_mm, corner_r)
        base_asm = manifold3d.CrossSection([plate_poly]).extrude(thickness)
        black_raw, cut_raw = _build_square_aruco_inlay_boxes(
            preset_name, z_top=thickness, inlay_depth=inlay_depth, include_crosshair=True
        )
        black_asm = black_raw ^ base_asm
        white_asm = base_asm - cut_raw
        if face_down:
            white_print = white_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, thickness])
            black_print = black_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, thickness])
        else:
            white_print, black_print = white_asm, black_asm
        w_verts, w_faces = _manifold_to_verts_faces(white_print)
        b_verts, b_faces = _manifold_to_verts_faces(black_print)
        return _build_bambu_multicolor_3mf_bytes(
            w_verts,
            w_faces,
            b_verts,
            b_faces,
            assembly_name=f"OrbitScan_ArUco_Mat_{preset_name}",
            title=f"OrbitScan ArUco Calibration Plate ({preset_name.upper()} {int(outer_mm)}x{int(outer_mm)}mm · Multi-Color)",
            description="Print face-down on smooth/matte plate. Slot 1: Matte White PLA. Slot 2: Matte Black PLA. Flip face-up onto platter after printing.",
        )

    if preset_name == "compact_platter":
        from cad.motorized_rig.generate_motorized_rig import PARAMS as COMPACT_PARAMS, build_geared_platter

        platter_asm, _ = build_geared_platter()
        z_top = float(COMPACT_PARAMS["platter_top_z"])
        black_raw, cut_raw = _build_square_aruco_inlay_boxes(
            "standard", z_top=z_top, inlay_depth=inlay_depth, include_crosshair=False
        )
        black_asm = black_raw ^ platter_asm
        white_asm = platter_asm - cut_raw
        white_print = white_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_top])
        black_print = black_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_top])
        w_verts, w_faces = _manifold_to_verts_faces(white_print)
        b_verts, b_faces = _manifold_to_verts_faces(black_print)
        return _build_bambu_multicolor_3mf_bytes(
            w_verts,
            w_faces,
            b_verts,
            b_faces,
            assembly_name="OrbitScan_Compact_Platter_ArUco",
            title="OrbitScan Compact 202mm Platter — Built-In Multi-Color ArUco Mat",
            description="Prints top-face-down with zero supports (3 swaps at bottom 0.6mm). Slot 1: Matte White PLA. Slot 2: Matte Black PLA. Direct drop-in for Compact Manual & Motorized kits.",
        )

    if preset_name == "lazy_susan_platter":
        from cad.lazy_susan.generate_lazy_susan import PARAMS as LS_PARAMS, build_platter

        platter_asm, _ = build_platter()
        z_top = float(LS_PARAMS["platter_top_z"])
        black_raw, cut_raw = _build_square_aruco_inlay_boxes(
            "standard", z_top=z_top, inlay_depth=inlay_depth, include_crosshair=True
        )
        black_asm = black_raw ^ platter_asm
        white_asm = platter_asm - cut_raw
        white_print = white_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_top])
        black_print = black_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_top])
        w_verts, w_faces = _manifold_to_verts_faces(white_print)
        b_verts, b_faces = _manifold_to_verts_faces(black_print)
        return _build_bambu_multicolor_3mf_bytes(
            w_verts,
            w_faces,
            b_verts,
            b_faces,
            assembly_name="OrbitScan_LazySusan_Platter_ArUco",
            title="OrbitScan Manual Lazy Susan 202mm Platter — Built-In Multi-Color ArUco Mat",
            description="Prints top-face-down with zero supports (3 swaps at bottom 0.6mm). Slot 1: Matte White PLA. Slot 2: Matte Black PLA.",
        )

    if preset_name == "center_puck":
        puck_t = max(1.4, min(5.0, float(thickness_mm) if thickness_mm != 2.0 else CENTER_PUCK_THICKNESS_MM))
        r_outer = CENTER_PUCK_DIAMETER_MM / 2.0
        profile = [[
            [0.0, 0.0],
            [r_outer - 0.5, 0.0],
            [r_outer, 0.5],
            [r_outer, puck_t],
            [0.0, puck_t],
        ]]
        base_asm = manifold3d.CrossSection(profile).revolve(180)
        black_raw, cut_raw = _build_center_puck_inlay_manifolds(z_top=puck_t, inlay_depth=inlay_depth)
        black_asm = black_raw ^ base_asm
        white_asm = base_asm - cut_raw
        if face_down:
            white_print = white_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, puck_t])
            black_print = black_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, puck_t])
        else:
            white_print, black_print = white_asm, black_asm
        w_verts, w_faces = _manifold_to_verts_faces(white_print)
        b_verts, b_faces = _manifold_to_verts_faces(black_print)
        return _build_bambu_multicolor_3mf_bytes(
            w_verts,
            w_faces,
            b_verts,
            b_faces,
            assembly_name="OrbitScan_Center_Calibration_Puck",
            title="OrbitScan Center Calibration Puck (Ø110 mm · 12 ArUco IDs 140–151 · Multi-Color)",
            description=(
                "Removable Ø110 × 2.4 mm center calibration puck (DICT_5X5_250 IDs 140–151). "
                "Prints face-down on smooth/matte plate with zero supports (3 swaps in bottom 0.6 mm). "
                "Slot 1: Matte White PLA. Slot 2: Matte Black PLA. Center on turntable hub to calibrate "
                "1.5×/2×/Telephoto/TrueDepth lenses, then lift off before scanning."
            ),
        )

    # preset_name == "xl_platter" (Wedge 1..8)
    from cad.autorig_xl.generate_autorig_xl import XL_PARAMS, build_xl_platter_rim_wedge

    wedge_idx = int(plate)
    if wedge_idx < 1 or wedge_idx > XL_PLATTER_WEDGE_COUNT:
        raise ValueError(f"XL platter plate must be 1..{XL_PLATTER_WEDGE_COUNT} (got {plate})")

    wedge_asm, _ = build_xl_platter_rim_wedge(include_aruco_ring_vgroove=False)
    z_top = float(XL_PARAMS["platter_top_z"])
    black_raw, cut_raw = _build_xl_wedge_inlay_manifolds(wedge_idx, z_top=z_top, inlay_depth=inlay_depth)
    black_asm = black_raw ^ wedge_asm
    white_asm = wedge_asm - cut_raw

    # Flip top-face-down so the ArUco face prints directly on the build plate (3 swaps total, zero supports!)
    white_print = white_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_top])
    black_print = black_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_top])
    w_verts, w_faces = _manifold_to_verts_faces(white_print)
    b_verts, b_faces = _manifold_to_verts_faces(black_print)
    id_lo = XL_PLATTER_MARKER_ID_BASE + (wedge_idx - 1) * XL_PLATTER_MARKERS_PER_WEDGE
    id_hi = id_lo + XL_PLATTER_MARKERS_PER_WEDGE - 1
    return _build_bambu_multicolor_3mf_bytes(
        w_verts,
        w_faces,
        b_verts,
        b_faces,
        assembly_name=f"OrbitScan_XL_Platter_Wedge_{wedge_idx}_ArUco",
        title=f"OrbitScan AutoRig XL Platter Wedge {wedge_idx}/8 — Built-In Multi-Color ArUco (IDs {id_lo}-{id_hi})",
        description=(
            f"XL Wedge {wedge_idx} of 8 (ArUco IDs {id_lo}-{id_hi}, {wedge_idx} inner-hub index pip(s)). "
            "Prints top-face-down with zero supports (3 swaps at bottom 0.6mm). Slot 1: Matte White PLA. Slot 2: Matte Black PLA. "
            "In the finished ring, Wedges 1 through 8 run clockwise starting at 12 o'clock."
        ),
    )


def generate_multicolor_mat_3mf_file(
    output_dir: Path,
    preset_name: str = "standard",
    *,
    plate: int = 1,
) -> Path:
    """Write a cached multi-color `.3mf` calibration plate or built-in platter into ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    if preset_name == "xl_platter":
        out_path = output_dir / f"orbitscan_xl_platter_wedge_{int(plate)}_multicolor.3mf"
    elif preset_name in ("compact_platter", "lazy_susan_platter", "center_puck"):
        out_path = output_dir / f"orbitscan_{preset_name}_multicolor.3mf"
    else:
        out_path = output_dir / f"orbitscan_mat_{preset_name}_multicolor.3mf"
    raw = build_multicolor_calibration_mat_3mf(preset_name=preset_name, plate=plate)
    out_path.write_bytes(raw)
    return out_path


def build_xl_multicolor_platter_zip(output_dir: Optional[Path] = None) -> bytes:
    """Build a .zip bundle containing all 8 unique multi-color XL platter wedge `.3mf` plates + assembly guide."""
    buf = io.BytesIO()
    guide_lines = [
        "# OrbitScan AutoRig XL — Built-In Multi-Color ArUco Platter (8 Wedges)",
        "",
        "Each wedge is a pre-colored Bambu Studio / OrcaSlicer `.3mf` file:",
        "- Slot 1: **Matte White PLA** (`#F4F4F2`)",
        "- Slot 2: **Matte Black PLA** (`#141414`)",
        "- Prints **top-face-down** (zero supports, only 3 filament swaps in the first 0.6 mm!).",
        "",
        "## Wedge Layout (Clockwise Looking Down at Top Scan Surface)",
        "- Each wedge has **1 to 8 black dots (pips)** inlaid near its inner hub lip.",
        "- Wedge 1 sits at 12 o'clock (+Y). The finished ring must read **Wedge 1 → 2 → 3 → … → 8 clockwise**.",
        "- **Follow the pips, not the numbers in the single-color steps of the XL guide.** Those wedges are all the "
        "same and are numbered counter-clockwise, in the order you fit them.",
        "- With the seam keys from the XL guide, fit Wedge 1 first (a key on both sides), then 8, 7, 6, 5, 4, 3 and 2 "
        "(no key on Wedge 2). The pips then count up clockwise.",
        "- Built-in markers use dedicated `DICT_5X5_250` **IDs 100–123** (24 × 24 mm markers at R = 241 mm) — "
        "OrbitScan Studio auto-recognizes them whenever you scan in `XL 450 mm` mode!",
        "",
        "## Hardware Status",
        "- The motorized AutoRig XL build (minus the optional 4-LED ring) and multi-color platter have been "
        "physically built and bench-tested as an early prototype (v2 refinements in progress; optional 4-LED "
        "ring is not yet physically bench-tested).",
        "",
    ]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("XL_MULTICOLOR_PLATTER_README.md", "\n".join(guide_lines))
        for w_idx in range(1, XL_PLATTER_WEDGE_COUNT + 1):
            fname = f"orbitscan_xl_platter_wedge_{w_idx}_multicolor.3mf"
            if output_dir is not None and (output_dir / fname).is_file():
                raw = (output_dir / fname).read_bytes()
            else:
                raw = build_multicolor_calibration_mat_3mf("xl_platter", plate=w_idx)
                if output_dir is not None:
                    output_dir.mkdir(parents=True, exist_ok=True)
                    (output_dir / fname).write_bytes(raw)
            zf.writestr(fname, raw)
    return buf.getvalue()


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "assets" / "calibration_mats"
    for p in ("standard", "macro", "xl_450"):
        papers: Tuple[PaperName, ...] = ("letter", "a4", "poster") if p == "xl_450" else ("letter", "a4")
        for paper in papers:
            files = generate_calibration_mat_files(out, preset_name=p, paper=paper)
            print(f"Generated {p}/{paper}:", {k: str(v) for k, v in files.items()})
