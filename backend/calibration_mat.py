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
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Literal, Tuple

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


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "assets" / "calibration_mats"
    for p in ("standard", "macro", "xl_450"):
        papers: Tuple[PaperName, ...] = ("letter", "a4", "poster") if p == "xl_450" else ("letter", "a4")
        for paper in papers:
            files = generate_calibration_mat_files(out, preset_name=p, paper=paper)
            print(f"Generated {p}/{paper}:", {k: str(v) for k, v in files.items()})
