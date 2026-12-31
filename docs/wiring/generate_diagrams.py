# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Generate engineering schematics, beginner visual wiring diagrams, and interactive viewer
for OrbitScan AutoRig (v0.2) — Studio Edition (CERN-OHL-S v2).

Outputs under docs/wiring/:
  - schematic_silent_pro_nema17.svg
  - schematic_standard_28byj48.svg
  - schematic_xl_dual_stepper.svg
  - beginner_wiring_silent_pro.svg
  - beginner_wiring_standard.svg
  - beginner_wiring_xl_dual_stepper.svg
  - visual_esp32_pinout_map.svg
  - visual_tmc2209_vref_and_coils.svg
  - visual_power_buck_and_switches.svg
  - visual_bench_bringup_steps.svg
  - wiring_viewer.html
"""

from __future__ import annotations

import html
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Tuple

OUT_DIR = Path(__file__).resolve().parent


def esc(text: str) -> str:
    return html.escape(str(text), quote=True)


# =============================================================================
# SHARED SVG PRIMITIVES
# =============================================================================

class SvgCanvas:
    def __init__(self, width: int = 1600, height: int = 1067, bg: str = "#FAFBFD") -> None:
        self.w = width
        self.h = height
        self.bg = bg
        self.defs: List[str] = []
        self.body: List[str] = []

    def add_def(self, snippet: str) -> None:
        self.defs.append(snippet)

    def add(self, snippet: str) -> None:
        self.body.append(snippet)

    def render(self) -> str:
        defs_str = "\n".join(self.defs)
        body_str = "\n".join(self.body)
        return (
            f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
            f'width="{self.w}" height="{self.h}" '
            f'font-family="-apple-system, BlinkMacSystemFont, \'Segoe UI\', Roboto, Helvetica, Arial, sans-serif">\n'
            f'<defs>\n{defs_str}\n</defs>\n'
            f'<rect x="0" y="0" width="{self.w}" height="{self.h}" fill="{self.bg}"/>\n'
            f'{body_str}\n'
            f'</svg>\n'
        )


def polyline_str(pts: List[Tuple[float, float]]) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)


# =============================================================================
# PART 1: ENGINEERING-GRADE SCHEMATICS (KiCad / IEEE Style)
# =============================================================================

def _add_eng_sheet_frame(svg: SvgCanvas, title: str, subtitle: str, sheet_id: str, motor_summary: str) -> None:
    svg.add_def(
        '<pattern id="engGrid" width="20" height="20" patternUnits="userSpaceOnUse">'
        '<circle cx="1" cy="1" r="0.8" fill="#CBD5E1" opacity="0.65"/>'
        '</pattern>'
    )
    # Grid inside drawing border
    svg.add('<rect x="34" y="34" width="1532" height="999" fill="url(#engGrid)"/>')
    # ISO double border
    svg.add('<rect x="14" y="14" width="1572" height="1039" fill="none" stroke="#334155" stroke-width="2"/>')
    svg.add('<rect x="34" y="34" width="1532" height="999" fill="none" stroke="#475569" stroke-width="1.2"/>')

    # Zone labels (1..6 top/bottom, A..D left/right)
    for idx in range(6):
        cx = 34 + (1532 / 6.0) * (idx + 0.5)
        tx = 34 + (1532 / 6.0) * (idx + 1)
        if idx < 5:
            svg.add(f'<line x1="{tx:.1f}" y1="14" x2="{tx:.1f}" y2="34" stroke="#64748B" stroke-width="1"/>')
            svg.add(f'<line x1="{tx:.1f}" y1="1033" x2="{tx:.1f}" y2="1053" stroke="#64748B" stroke-width="1"/>')
        svg.add(f'<text x="{cx:.1f}" y="28" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">{idx + 1}</text>')
        svg.add(f'<text x="{cx:.1f}" y="1047" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">{idx + 1}</text>')

    for idx, ch in enumerate(("A", "B", "C", "D")):
        cy = 34 + (999 / 4.0) * (idx + 0.5)
        ty = 34 + (999 / 4.0) * (idx + 1)
        if idx < 3:
            svg.add(f'<line x1="14" y1="{ty:.1f}" x2="34" y2="{ty:.1f}" stroke="#64748B" stroke-width="1"/>')
            svg.add(f'<line x1="1566" y1="{ty:.1f}" x2="1586" y2="{ty:.1f}" stroke="#64748B" stroke-width="1"/>')
        svg.add(f'<text x="24" y="{cy + 4:.1f}" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">{ch}</text>')
        svg.add(f'<text x="1576" y="{cy + 4:.1f}" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">{ch}</text>')

    # Formal Engineering Title Block (Bottom-Right: x=1066..1566, y=893..1033)
    bx, by, bw, bh = 1066, 893, 500, 140
    svg.add(f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" fill="#FFFFFF" stroke="#1E293B" stroke-width="1.8"/>')
    svg.add(f'<rect x="{bx}" y="{by}" width="{bw}" height="32" fill="#0F172A"/>')
    svg.add(f'<text x="{bx + 12}" y="{by + 21}" font-size="13" font-weight="700" fill="#F8FAFC" letter-spacing="0.4">{esc(title)}</text>')
    svg.add(f'<text x="{bx + bw - 12}" y="{by + 20}" text-anchor="end" font-size="11" font-weight="700" fill="#38BDF8">{esc(sheet_id)}</text>')

    svg.add(f'<line x1="{bx}" y1="{by + 62}" x2="{bx + bw}" y2="{by + 62}" stroke="#94A3B8" stroke-width="1"/>')
    svg.add(f'<line x1="{bx}" y1="{by + 98}" x2="{bx + bw}" y2="{by + 98}" stroke="#94A3B8" stroke-width="1"/>')
    svg.add(f'<line x1="{bx + 266}" y1="{by + 62}" x2="{bx + 266}" y2="{by + bh}" stroke="#94A3B8" stroke-width="1"/>')
    svg.add(f'<line x1="{bx + 394}" y1="{by + 98}" x2="{bx + 394}" y2="{by + bh}" stroke="#94A3B8" stroke-width="1"/>')

    svg.add(f'<text x="{bx + 12}" y="{by + 51}" font-size="10.8" font-weight="600" fill="#1E293B">{esc(subtitle)}</text>')
    svg.add(f'<text x="{bx + 12}" y="{by + 77}" font-size="9.5" font-weight="700" fill="#64748B">DRIVE CONFIGURATION</text>')
    svg.add(f'<text x="{bx + 12}" y="{by + 92}" font-size="10.4" font-weight="600" fill="#0F172A">{esc(motor_summary)}</text>')
    svg.add(f'<text x="{bx + 276}" y="{by + 77}" font-size="9.5" font-weight="700" fill="#64748B">PROJECT &amp; HARDWARE LICENSE</text>')
    svg.add(f'<text x="{bx + 276}" y="{by + 92}" font-size="10.5" font-weight="700" fill="#0E7490">OrbitScan AutoRig v0.2 · CERN-OHL-S v2</text>')

    svg.add(f'<text x="{bx + 12}" y="{by + 113}" font-size="9.5" font-weight="700" fill="#64748B">FIRMWARE TARGET</text>')
    svg.add(f'<text x="{bx + 12}" y="{by + 129}" font-size="10.8" font-weight="600" fill="#0F172A">ESP32 DevKitC · AutoRig FW v0.2.0</text>')
    svg.add(f'<text x="{bx + 276}" y="{by + 113}" font-size="9.5" font-weight="700" fill="#64748B">STANDARD</text>')
    svg.add(f'<text x="{bx + 276}" y="{by + 129}" font-size="10.8" font-weight="600" fill="#0F172A">IEEE / KiCad Ortho</text>')
    svg.add(f'<text x="{bx + 404}" y="{by + 113}" font-size="9.5" font-weight="700" fill="#64748B">REV / SHEET</text>')
    svg.add(f'<text x="{bx + 404}" y="{by + 129}" font-size="10.8" font-weight="700" fill="#0F172A">Rev 3.0 · 1/1</text>')


def _eng_wire(svg: SvgCanvas, pts: List[Tuple[float, float]], color: str = "#15803D", width: float = 2.2, dashed: bool = False) -> None:
    dash_attr = ' stroke-dasharray="6,4"' if dashed else ""
    svg.add(
        f'<polyline points="{polyline_str(pts)}" fill="none" stroke="{color}" '
        f'stroke-width="{width}" stroke-linejoin="miter" stroke-linecap="square"{dash_attr}/>'
    )


def _eng_junction(svg: SvgCanvas, x: float, y: float, color: str = "#15803D") -> None:
    svg.add(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.8" fill="{color}"/>')


def _eng_gnd_symbol(svg: SvgCanvas, x: float, y: float, label: str = "GND") -> None:
    svg.add(f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{x:.1f}" y2="{y + 10:.1f}" stroke="#0F172A" stroke-width="2"/>')
    svg.add(f'<line x1="{x - 10:.1f}" y1="{y + 10:.1f}" x2="{x + 10:.1f}" y2="{y + 10:.1f}" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add(f'<line x1="{x - 6.5:.1f}" y1="{y + 14.5:.1f}" x2="{x + 6.5:.1f}" y2="{y + 14.5:.1f}" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add(f'<line x1="{x - 3:.1f}" y1="{y + 19:.1f}" x2="{x + 3:.1f}" y2="{y + 19:.1f}" stroke="#0F172A" stroke-width="1.5"/>')
    if label:
        svg.add(f'<text x="{x:.1f}" y="{y + 31:.1f}" text-anchor="middle" font-size="9.5" font-weight="700" fill="#0F172A">{esc(label)}</text>')


def _eng_rail_flag(svg: SvgCanvas, x: float, y: float, label: str, color: str = "#B91C1C", up: bool = True) -> None:
    if up:
        svg.add(f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{x:.1f}" y2="{y - 12:.1f}" stroke="{color}" stroke-width="2.2"/>')
        svg.add(f'<line x1="{x - 9:.1f}" y1="{y - 12:.1f}" x2="{x + 9:.1f}" y2="{y - 12:.1f}" stroke="{color}" stroke-width="2.6"/>')
        svg.add(f'<text x="{x:.1f}" y="{y - 17:.1f}" text-anchor="middle" font-size="10.5" font-weight="700" fill="{color}">{esc(label)}</text>')
    else:
        svg.add(f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{x:.1f}" y2="{y + 12:.1f}" stroke="{color}" stroke-width="2.2"/>')
        svg.add(f'<line x1="{x - 9:.1f}" y1="{y + 12:.1f}" x2="{x + 9:.1f}" y2="{y + 12:.1f}" stroke="{color}" stroke-width="2.6"/>')
        svg.add(f'<text x="{x:.1f}" y="{y + 24:.1f}" text-anchor="middle" font-size="10.5" font-weight="700" fill="{color}">{esc(label)}</text>')


def _eng_net_tag(svg: SvgCanvas, x: float, y: float, label: str, side: str = "right", bg: str = "#EFF6FF", fg: str = "#1D4ED8", border: str = "#2563EB") -> None:
    """Pointed KiCad global net label attached at (x, y). side='right' extends to +X; side='left' extends to -X."""
    w = max(58, len(label) * 6.8 + 18)
    h = 18
    hh = h / 2.0
    if side == "right":
        pts = [(x, y), (x + 8, y - hh), (x + w, y - hh), (x + w, y + hh), (x + 8, y + hh)]
        tx = x + 12
        anchor = "start"
    else:
        pts = [(x, y), (x - 8, y - hh), (x - w, y - hh), (x - w, y + hh), (x - 8, y + hh)]
        tx = x - 12
        anchor = "end"
    svg.add(f'<polygon points="{polyline_str(pts)}" fill="{bg}" stroke="{border}" stroke-width="1.3"/>')
    svg.add(f'<text x="{tx:.1f}" y="{y + 3.8:.1f}" text-anchor="{anchor}" font-size="10" font-weight="700" font-family="ui-monospace, SFMono-Regular, Menlo, monospace" fill="{fg}">{esc(label)}</text>')


def _eng_gauge_badge(svg: SvgCanvas, x: float, y: float, text: str, bg: str = "#FEF3C7", fg: str = "#92400E") -> None:
    w = len(text) * 5.8 + 12
    svg.add(f'<rect x="{x - w/2:.1f}" y="{y - 8:.1f}" width="{w:.1f}" height="16" rx="3" fill="{bg}" stroke="{fg}" stroke-width="0.9"/>')
    svg.add(f'<text x="{x:.1f}" y="{y + 3.5:.1f}" text-anchor="middle" font-size="9.2" font-weight="700" fill="{fg}">{esc(text)}</text>')


def _eng_cap_polarized(svg: SvgCanvas, x: float, y: float, designator: str, value: str, rating: str) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """Vertical polarized electrolytic capacitor centered at (x, y). Returns (top_pin, bot_pin)."""
    top = (x, y - 24)
    bot = (x, y + 24)
    svg.add(f'<line x1="{x:.1f}" y1="{y - 24:.1f}" x2="{x:.1f}" y2="{y - 4:.1f}" stroke="#840000" stroke-width="2"/>')
    svg.add(f'<line x1="{x - 13:.1f}" y1="{y - 4:.1f}" x2="{x + 13:.1f}" y2="{y - 4:.1f}" stroke="#840000" stroke-width="2.6"/>')
    svg.add(f'<path d="M {x - 13:.1f} {y + 6:.1f} Q {x:.1f} {y + 0.5:.1f} {x + 13:.1f} {y + 6:.1f}" fill="none" stroke="#840000" stroke-width="2.6"/>')
    svg.add(f'<line x1="{x:.1f}" y1="{y + 4:.1f}" x2="{x:.1f}" y2="{y + 24:.1f}" stroke="#840000" stroke-width="2"/>')
    svg.add(f'<text x="{x - 12:.1f}" y="{y - 9:.1f}" font-size="12" font-weight="800" fill="#B91C1C">+</text>')
    svg.add(f'<text x="{x + 18:.1f}" y="{y - 6:.1f}" font-size="10.5" font-weight="700" fill="#0F172A">{esc(designator)}</text>')
    svg.add(f'<text x="{x + 18:.1f}" y="{y + 7:.1f}" font-size="10" font-weight="600" fill="#334155">{esc(value)}</text>')
    svg.add(f'<text x="{x + 18:.1f}" y="{y + 19:.1f}" font-size="9.2" fill="#64748B">{esc(rating)}</text>')
    return top, bot


def _eng_cap_ceramic(
    svg: SvgCanvas,
    x: float,
    y: float,
    designator: str,
    value: str,
    rating: str = "Ceramic EMI",
    label_side: str = "left",
) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """Vertical non-polarized ceramic capacitor centered at (x, y). Returns (top_pin, bot_pin)."""
    top = (x, y - 18)
    bot = (x, y + 18)
    svg.add(f'<line x1="{x:.1f}" y1="{y - 18:.1f}" x2="{x:.1f}" y2="{y - 3.5:.1f}" stroke="#840000" stroke-width="2"/>')
    svg.add(f'<line x1="{x - 11:.1f}" y1="{y - 3.5:.1f}" x2="{x + 11:.1f}" y2="{y - 3.5:.1f}" stroke="#840000" stroke-width="2.4"/>')
    svg.add(f'<line x1="{x - 11:.1f}" y1="{y + 3.5:.1f}" x2="{x + 11:.1f}" y2="{y + 3.5:.1f}" stroke="#840000" stroke-width="2.4"/>')
    svg.add(f'<line x1="{x:.1f}" y1="{y + 3.5:.1f}" x2="{x:.1f}" y2="{y + 18:.1f}" stroke="#840000" stroke-width="2"/>')
    if label_side == "left":
        lx = x - 15
        anchor = "end"
    else:
        lx = x + 15
        anchor = "start"
    svg.add(f'<text x="{lx:.1f}" y="{y - 4:.1f}" text-anchor="{anchor}" font-size="9.8" font-weight="800" fill="#0F172A">{esc(designator)} {esc(value)}</text>')
    svg.add(f'<text x="{lx:.1f}" y="{y + 8:.1f}" text-anchor="{anchor}" font-size="8.6" fill="#64748B">{esc(rating)}</text>')
    return top, bot


def _eng_ic_box(
    svg: SvgCanvas,
    x: float,
    y: float,
    w: float,
    h: float,
    designator: str,
    part_name: str,
    left_pins: List[Tuple[str, str, float]],
    right_pins: List[Tuple[str, str, float]],
    subtitle: str = "",
) -> dict:
    """Draw a KiCad-style IC box with pin stubs and return dict of pin_name -> (px, py) stub endpoints."""
    svg.add(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="3" fill="#FFFDF5" stroke="#840000" stroke-width="2"/>')
    svg.add(f'<text x="{x:.1f}" y="{y - 21:.1f}" font-size="12" font-weight="800" fill="#0E7490">{esc(designator)}</text>')
    svg.add(f'<text x="{x + 32:.1f}" y="{y - 21:.1f}" font-size="12" font-weight="700" fill="#0F172A">{esc(part_name)}</text>')
    if subtitle:
        svg.add(f'<text x="{x:.1f}" y="{y - 7:.1f}" font-size="10" fill="#475569">{esc(subtitle)}</text>')

    pin_coords = {}
    stub = 22.0
    for pin_num, pin_name, py_off in left_pins:
        py = y + py_off
        svg.add(f'<line x1="{x - stub:.1f}" y1="{py:.1f}" x2="{x:.1f}" y2="{py:.1f}" stroke="#840000" stroke-width="2"/>')
        svg.add(f'<circle cx="{x - stub:.1f}" cy="{py:.1f}" r="2.3" fill="#FFFFFF" stroke="#840000" stroke-width="1.4"/>')
        if pin_num:
            svg.add(f'<text x="{x - 4:.1f}" y="{py - 4:.1f}" text-anchor="end" font-size="8.8" fill="#64748B">{esc(pin_num)}</text>')
        svg.add(f'<text x="{x + 8:.1f}" y="{py + 3.8:.1f}" font-size="10.5" font-weight="700" font-family="ui-monospace, SFMono-Regular, Menlo, monospace" fill="#0F172A">{esc(pin_name)}</text>')
        pin_coords[f"L:{pin_name}"] = (x - stub, py)

    for pin_num, pin_name, py_off in right_pins:
        py = y + py_off
        svg.add(f'<line x1="{x + w:.1f}" y1="{py:.1f}" x2="{x + w + stub:.1f}" y2="{py:.1f}" stroke="#840000" stroke-width="2"/>')
        svg.add(f'<circle cx="{x + w + stub:.1f}" cy="{py:.1f}" r="2.3" fill="#FFFFFF" stroke="#840000" stroke-width="1.4"/>')
        if pin_num:
            svg.add(f'<text x="{x + w + 4:.1f}" y="{py - 4:.1f}" font-size="8.8" fill="#64748B">{esc(pin_num)}</text>')
        svg.add(f'<text x="{x + w - 8:.1f}" y="{py + 3.8:.1f}" text-anchor="end" font-size="10.5" font-weight="700" font-family="ui-monospace, SFMono-Regular, Menlo, monospace" fill="#0F172A">{esc(pin_name)}</text>')
        pin_coords[f"R:{pin_name}"] = (x + w + stub, py)

    return pin_coords


def _draw_optional_led_stage_eng(svg: SvgCanvas, x0: float = 54, y0: float = 708, resistor_start: int = 1) -> None:
    """Compact IEEE 4-channel NPN Photometric Stereo LED stage (Q1-Q4 2N2222A, R1-R8 / R3-R10, D1-D4)."""
    w, h = 986, 308
    svg.add(f'<rect x="{x0}" y="{y0}" width="{w}" height="{h}" rx="6" fill="#F8FAFC" stroke="#64748B" stroke-width="1.4" stroke-dasharray="7,5"/>')
    svg.add(f'<rect x="{x0 + 14}" y="{y0 - 11}" width="576" height="22" rx="4" fill="#E0F2FE" stroke="#0284C7" stroke-width="1.2"/>')
    svg.add(f'<text x="{x0 + 24}" y="{y0 + 4}" font-size="11" font-weight="800" fill="#0369A1">OPTIONAL SUB-CIRCUIT: 4-LED PHOTOMETRIC STEREO RING (11_optical_led_ring_mount)</text>')

    # Shared +5.0V_LED top bus and Star GND bottom bus across all 4 channels
    bus_top_y = y0 + 54
    bus_gnd_y = y0 + 266
    _eng_wire(svg, [(x0 + 185, bus_top_y), (x0 + 915, bus_top_y)], color="#DC2626", width=2.2)
    _eng_rail_flag(svg, x0 + 185, bus_top_y, "+5.0V_LED", color="#DC2626", up=True)
    _eng_gauge_badge(svg, x0 + 585, bus_top_y - 16, "26 AWG · 5mm LEDs (1W: sep. 5V rail + AO3400/IRLB8721 + 100kΩ pull-downs)", bg="#F1F5F9", fg="#334155")

    _eng_wire(svg, [(x0 + 185, bus_gnd_y), (x0 + 915, bus_gnd_y)], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, x0 + 185, bus_gnd_y, "STAR GND")

    r0 = resistor_start
    channels = [
        ("LED_TOP", "GPIO 16", f"R{r0}", f"R{r0 + 4}", "Q1", "D1 (Top)"),
        ("LED_RIGHT", "GPIO 17", f"R{r0 + 1}", f"R{r0 + 5}", "Q2", "D2 (Right)"),
        ("LED_BOT", "GPIO 19", f"R{r0 + 2}", f"R{r0 + 6}", "Q3", "D3 (Bot)"),
        ("LED_LEFT", "GPIO 21", f"R{r0 + 3}", f"R{r0 + 7}", "Q4", "D4 (Left)"),
    ]
    col_w = 236
    for i, (net, gpio, rb, rl, qname, dlabel) in enumerate(channels):
        cx = x0 + 128 + i * col_w
        # Vertical power drop: +5V -> RL (100R) -> LED -> Q collector -> Q emitter -> GND
        col_x = cx + 65
        if i > 0:
            _eng_junction(svg, col_x, bus_top_y, "#DC2626")
            _eng_junction(svg, col_x, bus_gnd_y, "#0F172A")
        else:
            _eng_junction(svg, col_x, bus_top_y, "#DC2626")
            _eng_junction(svg, col_x, bus_gnd_y, "#0F172A")

        # R5..R8 (100 Ohm) vertical resistor
        _eng_wire(svg, [(col_x, bus_top_y), (col_x, y0 + 78)], color="#DC2626", width=1.8)
        svg.add(f'<rect x="{col_x - 6}" y="{y0 + 78}" width="12" height="34" fill="#FFFDF5" stroke="#840000" stroke-width="1.6"/>')
        svg.add(f'<text x="{col_x + 11}" y="{y0 + 93}" font-size="9.5" font-weight="700" fill="#0F172A">{rl}</text>')
        svg.add(f'<text x="{col_x + 11}" y="{y0 + 105}" font-size="9" fill="#475569">100 Ω</text>')

        # LED diode symbol (downward triangle + cathode bar)
        _eng_wire(svg, [(col_x, y0 + 112), (col_x, y0 + 130)], color="#15803D", width=1.8)
        svg.add(f'<polygon points="{col_x - 8},{y0 + 130} {col_x + 8},{y0 + 130} {col_x},{y0 + 145}" fill="#FEF08A" stroke="#840000" stroke-width="1.5"/>')
        svg.add(f'<line x1="{col_x - 9}" y1="{y0 + 145}" x2="{col_x + 9}" y2="{y0 + 145}" stroke="#840000" stroke-width="2"/>')
        svg.add(f'<text x="{col_x + 12}" y="{y0 + 141}" font-size="9.2" font-weight="700" fill="#0F172A">{dlabel}</text>')
        svg.add(f'<text x="{col_x + 12}" y="{y0 + 153}" font-size="8.5" fill="#64748B">5mm CRI95</text>')

        # Wire to NPN collector
        qy = y0 + 212
        _eng_wire(svg, [(col_x, y0 + 145), (col_x, qy - 16)], color="#15803D", width=1.8)

        # NPN Transistor symbol (2N2222A)
        svg.add(f'<circle cx="{col_x - 6}" cy="{qy}" r="18" fill="#FFFDF5" stroke="#840000" stroke-width="1.5"/>')
        svg.add(f'<line x1="{col_x - 13}" y1="{qy - 10}" x2="{col_x - 13}" y2="{qy + 10}" stroke="#0F172A" stroke-width="2.4"/>')
        svg.add(f'<line x1="{col_x - 13}" y1="{qy - 5}" x2="{col_x}" y2="{qy - 16}" stroke="#0F172A" stroke-width="1.8"/>')
        svg.add(f'<line x1="{col_x - 13}" y1="{qy + 5}" x2="{col_x}" y2="{qy + 16}" stroke="#0F172A" stroke-width="1.8"/>')
        # Emitter arrow
        svg.add(f'<polygon points="{col_x - 1},{qy + 15} {col_x - 7},{qy + 13} {col_x - 4},{qy + 8}" fill="#0F172A"/>')
        svg.add(f'<text x="{col_x + 15}" y="{qy - 2}" font-size="9.8" font-weight="700" fill="#0F172A">{qname}</text>')
        svg.add(f'<text x="{col_x + 15}" y="{qy + 10}" font-size="8.8" fill="#475569">2N2222A</text>')

        # Emitter to GND
        _eng_wire(svg, [(col_x, qy + 16), (col_x, bus_gnd_y)], color="#0F172A", width=1.8)

        # Base resistor R1..R4 (1k) + Net Tag
        _eng_wire(svg, [(col_x - 30, qy), (col_x - 13, qy)], color="#15803D", width=1.8)
        svg.add(f'<rect x="{col_x - 62}" y="{qy - 6}" width="32" height="12" fill="#FFFDF5" stroke="#840000" stroke-width="1.6"/>')
        svg.add(f'<text x="{col_x - 46}" y="{qy - 11}" text-anchor="middle" font-size="9.2" font-weight="700" fill="#0F172A">{rb} 1kΩ</text>')
        _eng_wire(svg, [(col_x - 78, qy), (col_x - 62, qy)], color="#15803D", width=1.8)
        _eng_net_tag(svg, col_x - 78, qy, net, side="left", bg="#F0FDF4", fg="#166534", border="#16A34A")
        svg.add(f'<text x="{col_x - 108}" y="{qy + 21}" text-anchor="middle" font-size="8.8" fill="#64748B">({gpio})</text>')


def build_schematic_silent_pro() -> str:
    svg = SvgCanvas(1600, 1067, bg="#FAFBFD")
    _add_eng_sheet_frame(
        svg,
        title="ORBITSCAN AUTORIG v0.2 — SILENT PRO SCHEMATIC",
        subtitle="1.8° NEMA 17 (1/16) + TMC2209 (EN=IO23) + DS3225/35 + IO27 Button",
        sheet_id="SCH-PRO-3.0",
        motor_summary="1.8° NEMA 17 + TMC2209 (16,400 µsteps/rev)",
    )

    # -------------------------------------------------------------------------
    # ZONE 1: POWER DISTRIBUTION (Left: x=54..512, y=54..680)
    # -------------------------------------------------------------------------
    svg.add('<rect x="54" y="54" width="458" height="626" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="68" y="75" font-size="11.5" font-weight="800" fill="#0F172A" letter-spacing="0.4">1. TRIPLE-RAIL BROWNOUT-PROOF POWER DISTRIBUTION</text>')

    # J1 12V 3A DC-022 Panel-Mount Barrel Jack
    j1 = _eng_ic_box(
        svg, 70, 128, 102, 84,
        designator="J1", part_name="DC-022",
        subtitle="12V 3A (Ø11.6mm 5.5×2.1)",
        left_pins=[],
        right_pins=[("1", "+12V IN", 26), ("2", "GND", 60)],
    )
    p_12v = j1["R:+12V IN"]
    p_j1g = j1["R:GND"]

    # +12V_VMOT vertical spine at x=214
    _eng_wire(svg, [p_12v, (214, p_12v[1])], color="#DC2626", width=3.0)
    _eng_junction(svg, 214, p_12v[1], "#DC2626")
    _eng_rail_flag(svg, 214, 118, "+12V_VMOT", color="#DC2626", up=True)
    _eng_wire(svg, [(214, 118), (214, 412)], color="#DC2626", width=3.0)
    _eng_gauge_badge(svg, 214, 290, "22 AWG", bg="#FEE2E2", fg="#991B1B")

    # U3 XL4015 5A Buck #1 (12V -> 6.0V Servo)
    u3 = _eng_ic_box(
        svg, 254, 128, 118, 104,
        designator="U3", part_name="XL4015 5A #1",
        subtitle="Trim to 6.00V BEFORE load!",
        left_pins=[("IN+", "VIN", 26), ("IN-", "GND", 74)],
        right_pins=[("OUT+", "6.0V", 26), ("OUT-", "GND", 74)],
    )
    _eng_wire(svg, [(214, u3["L:VIN"][1]), u3["L:VIN"]], color="#DC2626", width=2.8)
    _eng_junction(svg, 214, u3["L:VIN"][1], "#DC2626")

    # +6.0V_SERVO output + C1 2200uF >=16V (25V pref) Low-ESR cap (6V rail ONLY!)
    _eng_wire(svg, [u3["R:6.0V"], (418, u3["R:6.0V"][1])], color="#EA580C", width=2.8)
    _eng_junction(svg, 418, u3["R:6.0V"][1], "#EA580C")
    _eng_rail_flag(svg, 418, u3["R:6.0V"][1], "+6.0V_SERVO", color="#EA580C", up=True)
    c1_top, c1_bot = _eng_cap_polarized(svg, 418, 232, "C1", "2200µF 25V", "≥16V 6V ONLY")
    _eng_wire(svg, [(418, u3["R:6.0V"][1]), c1_top], color="#EA580C", width=2.4)

    # U4 LM2596 / MP1584EN Buck #2 (12V -> 5.0V Logic)
    u4 = _eng_ic_box(
        svg, 254, 386, 118, 104,
        designator="U4", part_name="MP1584EN #2",
        subtitle="Trim to 5.00V BEFORE load!",
        left_pins=[("IN+", "VIN", 26), ("IN-", "GND", 74)],
        right_pins=[("OUT+", "5.0V", 26), ("OUT-", "GND", 74)],
    )
    _eng_wire(svg, [(214, u4["L:VIN"][1]), u4["L:VIN"]], color="#DC2626", width=2.8)
    _eng_wire(svg, [u4["R:5.0V"], (456, u4["R:5.0V"][1])], color="#B91C1C", width=2.8)
    _eng_rail_flag(svg, 456, u4["R:5.0V"][1], "+5.0V_LOGIC", color="#B91C1C", up=True)

    # Common Star Ground Bus at y=580
    gnd_y = 580
    _eng_wire(svg, [(196, gnd_y), (456, gnd_y)], color="#0F172A", width=3.2)
    _eng_wire(svg, [p_j1g, (196, p_j1g[1]), (196, gnd_y)], color="#0F172A", width=2.8)
    _eng_wire(svg, [u3["L:GND"], (232, u3["L:GND"][1]), (232, gnd_y)], color="#0F172A", width=2.2)
    _eng_junction(svg, 232, gnd_y, "#0F172A")
    _eng_wire(svg, [u3["R:GND"], (396, u3["R:GND"][1]), (396, 314), (418, 314)], color="#0F172A", width=2.2)
    _eng_wire(svg, [c1_bot, (418, 314), (418, gnd_y)], color="#0F172A", width=2.2)
    _eng_junction(svg, 418, 314, "#0F172A")
    _eng_junction(svg, 418, gnd_y, "#0F172A")
    _eng_wire(svg, [u4["L:GND"], (232, u4["L:GND"][1])], color="#0F172A", width=2.2)
    _eng_junction(svg, 232, u4["L:GND"][1], "#0F172A")
    _eng_wire(svg, [u4["R:GND"], (418, u4["R:GND"][1])], color="#0F172A", width=2.2)
    _eng_junction(svg, 418, u4["R:GND"][1], "#0F172A")
    _eng_gnd_symbol(svg, 326, gnd_y, "STAR GND (22 AWG)")
    _eng_junction(svg, 326, gnd_y, "#0F172A")

    # Safety note inside power box
    svg.add('<rect x="68" y="628" width="430" height="38" rx="4" fill="#FEF2F2" stroke="#DC2626" stroke-width="1.2"/>')
    svg.add('<text x="283" y="644" text-anchor="middle" font-size="9.5" font-weight="800" fill="#991B1B">PRE-POWER: Set U3=6.00V, U4=5.00V &amp; motor_type=NEMA17 BEFORE 12V!</text>')
    svg.add('<text x="283" y="658" text-anchor="middle" font-size="9.1" fill="#7F1D1D">Do not power USB + VIN together without VBUS diode. C1 on 6V rail ONLY.</text>')

    # -------------------------------------------------------------------------
    # ZONE 2: U1 ESP32-WROOM-32 DevKitC (Center: x=548..925, y=130..650)
    # -------------------------------------------------------------------------
    u1 = _eng_ic_box(
        svg, 636, 138, 198, 456,
        designator="U1", part_name="ESP32-WROOM-32",
        subtitle="Not WROVER (PSRAM IO16/17) · FW v0.2.0",
        left_pins=[
            ("VIN", "VIN (5V)", 50),
            ("3V3", "3V3 OUT", 110),
            ("GND", "GND", 390),
        ],
        right_pins=[
            ("IO26", "GPIO 26", 44),
            ("IO25", "GPIO 25", 82),
            ("IO23", "GPIO 23", 120),
            ("IO18", "GPIO 18", 184),
            ("IO27", "GPIO 27", 238),
            ("IO16", "GPIO 16", 310),
            ("IO17", "GPIO 17", 344),
            ("IO19", "GPIO 19", 378),
            ("IO21", "GPIO 21", 412),
        ],
    )
    # Power connections on left side of U1
    _eng_wire(svg, [(592, u1["L:VIN (5V)"][1]), u1["L:VIN (5V)"]], color="#B91C1C", width=2.4)
    _eng_rail_flag(svg, 592, u1["L:VIN (5V)"][1], "+5.0V_LOGIC", color="#B91C1C", up=True)

    _eng_wire(svg, [(592, u1["L:3V3 OUT"][1]), u1["L:3V3 OUT"]], color="#7C3AED", width=2.4)
    _eng_net_tag(svg, 592, u1["L:3V3 OUT"][1], "+3.3V_VIO", side="left", bg="#F5F3FF", fg="#6D28D9", border="#7C3AED")

    _eng_wire(svg, [(592, u1["L:GND"][1]), u1["L:GND"]], color="#0F172A", width=2.4)
    _eng_gnd_symbol(svg, 592, u1["L:GND"][1], "STAR GND")

    # Right-side signal net tags from U1
    _eng_wire(svg, [u1["R:GPIO 26"], (880, u1["R:GPIO 26"][1])], color="#15803D", width=2.0)
    _eng_net_tag(svg, 880, u1["R:GPIO 26"][1], "STEP", side="right", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")

    _eng_wire(svg, [u1["R:GPIO 25"], (880, u1["R:GPIO 25"][1])], color="#15803D", width=2.0)
    _eng_net_tag(svg, 880, u1["R:GPIO 25"][1], "DIR", side="right", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")

    _eng_wire(svg, [u1["R:GPIO 23"], (880, u1["R:GPIO 23"][1])], color="#15803D", width=2.0)
    _eng_net_tag(svg, 880, u1["R:GPIO 23"][1], "TMC_EN_N", side="right", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")

    _eng_wire(svg, [u1["R:GPIO 18"], (880, u1["R:GPIO 18"][1])], color="#9333EA", width=2.0)
    _eng_net_tag(svg, 880, u1["R:GPIO 18"][1], "SERVO_PWM", side="right", bg="#FAF5FF", fg="#7E22CE", border="#9333EA")

    _eng_wire(svg, [u1["R:GPIO 27"], (880, u1["R:GPIO 27"][1])], color="#0E7490", width=2.0)
    _eng_net_tag(svg, 880, u1["R:GPIO 27"][1], "START_BTN", side="right", bg="#ECFEFF", fg="#0E7490", border="#06B6D4")

    for gp, net in (("GPIO 16", "LED_TOP"), ("GPIO 17", "LED_RIGHT"), ("GPIO 19", "LED_BOT"), ("GPIO 21", "LED_LEFT")):
        pt = u1[f"R:{gp}"]
        _eng_wire(svg, [pt, (880, pt[1])], color="#15803D", width=1.8)
        _eng_net_tag(svg, 880, pt[1], net, side="right", bg="#F0FDF4", fg="#166534", border="#16A34A")

    _eng_gauge_badge(svg, 735, 622, "All GPIO Signals: 26 AWG · 3.3V Logic", bg="#F1F5F9", fg="#334155")

    # -------------------------------------------------------------------------
    # ZONE 3: U2 TMC2209 + M1 NEMA 17 + C2 100uF + MS1/MS2 Table (Right-Top)
    # -------------------------------------------------------------------------
    svg.add('<rect x="1008" y="54" width="540" height="398" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="1022" y="75" font-size="11.5" font-weight="800" fill="#0F172A" letter-spacing="0.4">2. TURNTABLE DRIVE: TMC2209 (STEALTHCHOP2) + NEMA 17</text>')

    u2 = _eng_ic_box(
        svg, 1118, 122, 148, 224,
        designator="U2", part_name="TMC2209 V1.3/v1.2",
        subtitle="1/16 µStep · Vref≈0.8V (Irms≈0.71×Vref)",
        left_pins=[
            ("EN", "EN", 26),
            ("STEP", "STEP", 56),
            ("DIR", "DIR", 86),
            ("MS1", "MS1", 122),
            ("MS2", "MS2", 150),
            ("VIO", "VIO", 178),
            ("GND", "GND", 206),
        ],
        right_pins=[
            ("VM", "VMOT", 26),
            ("GND", "GND_M", 58),
            ("1B", "1B", 114),
            ("1A", "1A", 142),
            ("2A", "2A", 174),
            ("2B", "2B", 202),
        ],
    )
    # Left net tags into TMC2209 + R9 10kOhm boot-safety pull-up EN -> +3.3V_VIO!
    _eng_net_tag(svg, u2["L:EN"][0], u2["L:EN"][1], "TMC_EN_N", side="left", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")
    en_x, en_y = u2["L:EN"]
    _eng_junction(svg, en_x + 4, en_y, "#7C3AED")
    _eng_wire(svg, [(en_x + 4, en_y), (en_x + 4, en_y - 10)], color="#7C3AED", width=1.6)
    svg.add(f'<rect x="{en_x - 1:.1f}" y="{en_y - 30:.1f}" width="10" height="20" fill="#FFFDF5" stroke="#7C3AED" stroke-width="1.4"/>')
    svg.add(f'<text x="{en_x - 6:.1f}" y="{en_y - 17:.1f}" text-anchor="end" font-size="8.6" font-weight="800" fill="#5B21B6">R9 10kΩ</text>')
    _eng_rail_flag(svg, en_x + 4, en_y - 30, "+3.3V", color="#7C3AED", up=True)

    _eng_net_tag(svg, u2["L:STEP"][0], u2["L:STEP"][1], "STEP", side="left", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")
    _eng_net_tag(svg, u2["L:DIR"][0], u2["L:DIR"][1], "DIR", side="left", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")

    # MS1, MS2, VIO adjacent pins cleanly tied to +3.3V_VIO on vertical bus at x=1092 (ZERO crossings!)
    _eng_wire(svg, [u2["L:MS1"], (1092, u2["L:MS1"][1]), (1092, u2["L:VIO"][1]), u2["L:VIO"]], color="#7C3AED", width=2.2)
    _eng_wire(svg, [u2["L:MS2"], (1092, u2["L:MS2"][1])], color="#7C3AED", width=2.2)
    _eng_junction(svg, 1092, u2["L:MS2"][1], "#7C3AED")
    _eng_junction(svg, 1092, u2["L:VIO"][1], "#7C3AED")
    _eng_net_tag(svg, 1092, u2["L:MS2"][1], "+3.3V_VIO", side="left", bg="#F5F3FF", fg="#6D28D9", border="#7C3AED")

    _eng_wire(svg, [u2["L:GND"], (1092, u2["L:GND"][1])], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, 1092, u2["L:GND"][1], "GND")

    # VMOT (+12V_VMOT) + C2 100uF 25V decoupling cap cleanly above M1!
    _eng_wire(svg, [u2["R:VMOT"], (1316, u2["R:VMOT"][1])], color="#DC2626", width=2.6)
    _eng_junction(svg, 1316, u2["R:VMOT"][1], "#DC2626")
    _eng_rail_flag(svg, 1316, u2["R:VMOT"][1], "+12V_VMOT", color="#DC2626", up=True)
    _eng_wire(svg, [u2["R:GND_M"], (1316, u2["R:GND_M"][1])], color="#0F172A", width=2.4)
    _eng_wire(svg, [(1316, u2["R:VMOT"][1]), (1388, u2["R:VMOT"][1])], color="#DC2626", width=2.2)
    _eng_wire(svg, [(1316, u2["R:GND_M"][1]), (1388, u2["R:GND_M"][1])], color="#0F172A", width=2.2)
    _eng_junction(svg, 1316, u2["R:GND_M"][1], "#0F172A")
    _eng_gnd_symbol(svg, 1316, u2["R:GND_M"][1], "")
    c2_top, c2_bot = _eng_cap_polarized(svg, 1388, 164, "C2", "100µF 25V", "Close to VMOT")
    _eng_wire(svg, [(1388, u2["R:VMOT"][1]), c2_top], color="#DC2626", width=2.0)
    _eng_wire(svg, [(1388, u2["R:GND_M"][1]), c2_bot], color="#0F172A", width=2.0)

    # M1 NEMA 17 Stepper Motor box + coils (generous spacing below C2!)
    m1 = _eng_ic_box(
        svg, 1378, 234, 146, 122,
        designator="M1", part_name="NEMA 17",
        subtitle="1.8° · 200 steps/rev",
        left_pins=[
            ("A-", "1B (Blu)", 18),
            ("A+", "1A (Red)", 46),
            ("B+", "2A (Grn)", 78),
            ("B-", "2B (Blk)", 106),
        ],
        right_pins=[],
    )
    # Connect TMC2209 1B/1A/2A/2B to M1 cleanly via stepped orthogonal bus
    coil_colors = ["#2563EB", "#DC2626", "#16A34A", "#0F172A"]
    for idx, (u2p, m1p) in enumerate((("1B", "1B (Blu)"), ("1A", "1A (Red)"), ("2A", "2A (Grn)"), ("2B", "2B (Blk)"))):
        p1 = u2[f"R:{u2p}"]
        p2 = m1[f"L:{m1p}"]
        mx = 1308 + idx * 10
        _eng_wire(svg, [p1, (mx, p1[1]), (mx, p2[1]), p2], color=coil_colors[idx], width=2.2)
    _eng_gauge_badge(svg, 1451, 370, "Coils: 22 AWG", bg="#FEE2E2", fg="#991B1B")

    # Critical VIO warning + MS1/MS2 Microstepping Truth Table inside Zone 3 bottom
    svg.add('<rect x="1020" y="384" width="252" height="58" rx="4" fill="#F5F3FF" stroke="#7C3AED" stroke-width="1.3"/>')
    svg.add('<text x="1030" y="401" font-size="10" font-weight="800" fill="#5B21B6">CRITICAL: VIO = 3.3V (NOT 5V!)</text>')
    svg.add('<text x="1030" y="416" font-size="9.2" fill="#4C1D95">TMC2209 VIO sets STEP/DIR/EN logic level.</text>')
    svg.add('<text x="1030" y="430" font-size="9.2" fill="#4C1D95">Tie VIO + MS1 + MS2 to ESP32 3V3 pin.</text>')

    # MS1/MS2 Microstepping Table
    tx, ty = 1284, 384
    svg.add(f'<rect x="{tx}" y="{ty}" width="252" height="58" rx="4" fill="#F8FAFC" stroke="#94A3B8" stroke-width="1.1"/>')
    svg.add(f'<rect x="{tx}" y="{ty}" width="252" height="17" rx="3" fill="#E2E8F0"/>')
    svg.add(f'<text x="{tx + 8}" y="{ty + 12}" font-size="9.2" font-weight="800" fill="#0F172A">TMC2209 MS1 / MS2 MICROSTEP TABLE</text>')
    svg.add(f'<text x="{tx + 8}" y="{ty + 30}" font-size="9" font-family="ui-monospace, monospace" fill="#475569">0/0=1/8   1/0=1/32   0/1=1/64</text>')
    svg.add(f'<text x="{tx + 8}" y="{ty + 46}" font-size="9.5" font-weight="800" font-family="ui-monospace, monospace" fill="#0E7490">1/1 (3V3/3V3) = 1/16 ★ AutoRig v0.2</text>')

    # -------------------------------------------------------------------------
    # ZONE 4: SV1 SERVO + SW1 PHYSICAL START BUTTON (Right-Middle)
    # -------------------------------------------------------------------------
    svg.add('<rect x="1008" y="466" width="540" height="214" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="1022" y="487" font-size="11.5" font-weight="800" fill="#0F172A" letter-spacing="0.4">3. ELEVATION SERVO (SV1) &amp; PHYSICAL START BUTTON (SW1)</text>')

    sv1 = _eng_ic_box(
        svg, 1118, 526, 152, 114,
        designator="SV1", part_name="DS3235 / DS3225",
        subtitle="270° Digital · 6.0V High-Torque",
        left_pins=[
            ("1", "PWM (Org)", 26),
            ("2", "VCC (Red)", 60),
            ("3", "GND (Brn)", 94),
        ],
        right_pins=[],
    )
    _eng_net_tag(svg, sv1["L:PWM (Org)"][0], sv1["L:PWM (Org)"][1], "SERVO_PWM", side="left", bg="#FAF5FF", fg="#7E22CE", border="#9333EA")
    _eng_wire(svg, [(1078, sv1["L:VCC (Red)"][1]), sv1["L:VCC (Red)"]], color="#EA580C", width=2.4)
    _eng_net_tag(svg, 1078, sv1["L:VCC (Red)"][1], "+6.0V_SERVO", side="left", bg="#FFF7ED", fg="#C2410C", border="#EA580C")
    _eng_wire(svg, [(1082, sv1["L:GND (Brn)"][1]), sv1["L:GND (Brn)"]], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, 1082, sv1["L:GND (Brn)"][1], "GND")

    # SW1 Momentary Push Button (IEEE tactile switch symbol — clean vertical spacing, zero overlap!)
    swx, swy = 1408, 550
    svg.add(f'<rect x="{swx - 90}" y="504" width="218" height="162" rx="5" fill="#F0FDFA" stroke="#0D9488" stroke-width="1.3"/>')
    svg.add(f'<text x="{swx - 80}" y="522" font-size="11" font-weight="800" fill="#0F766E">SW1 — Ø12mm Start Scan Button</text>')
    svg.add(f'<text x="{swx - 80}" y="536" font-size="9.2" fill="#115E59">Mounts in 12_electronics_pod_lid bezel</text>')
    _eng_wire(svg, [(swx - 10, swy + 18), (swx + 12, swy + 18)], color="#0E7490", width=2.2)
    _eng_net_tag(svg, swx - 10, swy + 18, "START_BTN", side="left", bg="#ECFEFF", fg="#0E7490", border="#06B6D4")
    svg.add(f'<circle cx="{swx + 15}" cy="{swy + 18}" r="3.2" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add(f'<circle cx="{swx + 51}" cy="{swy + 18}" r="3.2" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add(f'<line x1="{swx + 15}" y1="{swy + 8}" x2="{swx + 51}" y2="{swy + 8}" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add(f'<line x1="{swx + 33}" y1="{swy - 2}" x2="{swx + 33}" y2="{swy + 8}" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add(f'<line x1="{swx + 25}" y1="{swy - 2}" x2="{swx + 41}" y2="{swy - 2}" stroke="#0F172A" stroke-width="2.2"/>')
    _eng_wire(svg, [(swx + 54, swy + 18), (swx + 92, swy + 18), (swx + 92, swy + 28)], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, swx + 92, swy + 28, "GND")
    svg.add(f'<text x="{swx - 80}" y="628" font-size="9.2" font-weight="700" fill="#0F172A">INPUT_PULLUP (50ms debounce):</text>')
    svg.add(f'<text x="{swx - 80}" y="643" font-size="9" fill="#334155">• Short (&lt;1.2s): Start 360° Scan</text>')
    svg.add(f'<text x="{swx - 80}" y="657" font-size="9" fill="#334155">• Long (≥1.5s): Abort &amp; Home</text>')

    # -------------------------------------------------------------------------
    # ZONE 5: OPTIONAL 4-LED PHOTOMETRIC STEREO STAGE (Bottom-Left)
    # -------------------------------------------------------------------------
    _draw_optional_led_stage_eng(svg, x0=54, y0=708)

    # -------------------------------------------------------------------------
    # ZONE 6: WIRE GAUGE & ENGINEERING NOTES (Above Title Block)
    # -------------------------------------------------------------------------
    svg.add('<rect x="1066" y="708" width="500" height="172" rx="5" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1.3"/>')
    svg.add('<text x="1080" y="728" font-size="11" font-weight="800" fill="#0F172A">WIRE GAUGE, POLARITY &amp; SAFETY NOTES</text>')
    notes = [
        ("22 AWG Power:", "+12V_VMOT, +6.0V_SERVO (XL4015 5A), +5.0V_LOGIC, Star GND, NEMA 17"),
        ("26 AWG Signal:", "STEP(26), DIR(25), EN(23+R9 10k→3V3), SERVO(18), BTN(27), VIO(3V3)"),
        ("Star Ground:", "Tie J1, U3, U4, U1, U2 (GND & GND_M), SV1, SW1, Q1-Q4 to 1 bus"),
        ("Bulk Caps:", "C1 (2200µF ≥16V/25V) 6V rail ONLY; C2 (100µF 25V) at TMC2209 VMOT"),
        ("Boot Safety:", "Tune Vref≈0.8V & set motor_type=NEMA17 BEFORE applying 12V!"),
        ("LED / USB:", "LEDs boot OFF (0x00); separate 5V rail for 1W LEDs; no USB+VIN clash"),
    ]
    for idx, (k, v) in enumerate(notes):
        ny = 749 + idx * 21
        svg.add(f'<text x="1080" y="{ny}" font-size="9.8" font-weight="800" fill="#0E7490">{esc(k)}</text>')
        svg.add(f'<text x="1172" y="{ny}" font-size="9.6" fill="#334155">{esc(v)}</text>')

    return svg.render()


def build_schematic_standard() -> str:
    svg = SvgCanvas(1600, 1067, bg="#FAFBFD")
    _add_eng_sheet_frame(
        svg,
        title="ORBITSCAN AUTORIG v0.2 — STANDARD SCHEMATIC",
        subtitle="28BYJ-48 (5V) + ULN2003 + DS3225 Servo + GPIO 27 Button + 4-LED Ring",
        sheet_id="SCH-STD-3.0",
        motor_summary="28BYJ-48 + ULN2003 (20,888 steps/rev)",
    )

    # -------------------------------------------------------------------------
    # ZONE 1: POWER DISTRIBUTION (6.0V 5A -> Direct Servo + MP1584EN 5.0V Logic)
    # -------------------------------------------------------------------------
    svg.add('<rect x="54" y="54" width="446" height="626" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="68" y="75" font-size="11.5" font-weight="800" fill="#0F172A" letter-spacing="0.4">1. DUAL-RAIL BROWNOUT-PROOF POWER DISTRIBUTION</text>')

    j1 = _eng_ic_box(
        svg, 74, 152, 108, 86,
        designator="J1", part_name="DC-022",
        subtitle="6.0V 5A (Ø11.6mm 5.5×2.1)",
        left_pins=[],
        right_pins=[("1", "+6.0V IN", 26), ("2", "GND", 62)],
    )
    p_6v = j1["R:+6.0V IN"]
    p_j1g = j1["R:GND"]

    # +6.0V_SERVO bus at x=226
    _eng_wire(svg, [p_6v, (226, p_6v[1])], color="#EA580C", width=3.2)
    _eng_junction(svg, 226, p_6v[1], "#EA580C")
    _eng_rail_flag(svg, 226, 126, "+6.0V_SERVO", color="#EA580C", up=True)
    _eng_wire(svg, [(226, 126), (226, 404)], color="#EA580C", width=3.0)
    _eng_gauge_badge(svg, 226, 300, "22 AWG", bg="#FFEDD5", fg="#9A3412")

    # C1 2200uF >=16V (25V pref) Low-ESR bulk cap directly on +6.0V_SERVO
    _eng_wire(svg, [(226, 178), (342, 178)], color="#EA580C", width=2.8)
    _eng_junction(svg, 342, 178, "#EA580C")
    _eng_rail_flag(svg, 342, 178, "+6.0V_SERVO (TO SV1)", color="#EA580C", up=True)
    c1_top, c1_bot = _eng_cap_polarized(svg, 342, 240, "C1", "2200µF 25V", "≥16V 6V ONLY")
    _eng_wire(svg, [(342, 178), c1_top], color="#EA580C", width=2.4)

    # U3 MP1584EN 5.0V 2A Mini Buck Converter
    u3 = _eng_ic_box(
        svg, 254, 378, 124, 106,
        designator="U3", part_name="MP1584EN",
        subtitle="Trim to 5.00V BEFORE load!",
        left_pins=[("IN+", "VIN (6V)", 26), ("IN-", "GND", 78)],
        right_pins=[("OUT+", "5.0V 2A", 26), ("OUT-", "GND", 78)],
    )
    _eng_wire(svg, [(226, u3["L:VIN (6V)"][1]), u3["L:VIN (6V)"]], color="#EA580C", width=2.8)
    _eng_wire(svg, [u3["R:5.0V 2A"], (456, u3["R:5.0V 2A"][1])], color="#DC2626", width=2.8)
    _eng_rail_flag(svg, 456, u3["R:5.0V 2A"][1], "+5.0V_LOGIC", color="#DC2626", up=True)

    # Star Ground Bus at y=566
    gnd_y = 566
    _eng_wire(svg, [(204, gnd_y), (456, gnd_y)], color="#0F172A", width=3.2)
    _eng_wire(svg, [p_j1g, (204, p_j1g[1]), (204, gnd_y)], color="#0F172A", width=2.8)
    _eng_wire(svg, [c1_bot, (342, 314), (424, 314), (424, gnd_y)], color="#0F172A", width=2.2)
    _eng_junction(svg, 424, gnd_y, "#0F172A")
    _eng_wire(svg, [u3["L:GND"], (234, u3["L:GND"][1]), (234, gnd_y)], color="#0F172A", width=2.2)
    _eng_junction(svg, 234, gnd_y, "#0F172A")
    _eng_wire(svg, [u3["R:GND"], (424, u3["R:GND"][1])], color="#0F172A", width=2.2)
    _eng_junction(svg, 424, u3["R:GND"][1], "#0F172A")
    _eng_gnd_symbol(svg, 326, gnd_y, "STAR GND (22 AWG)")
    _eng_junction(svg, 326, gnd_y, "#0F172A")

    svg.add('<rect x="68" y="618" width="418" height="48" rx="4" fill="#FEF2F2" stroke="#DC2626" stroke-width="1.2"/>')
    svg.add('<text x="277" y="635" text-anchor="middle" font-size="9.6" font-weight="800" fill="#991B1B">PRE-POWER: Verify U3=5.00V BEFORE wiring ESP32/ULN2003!</text>')
    svg.add('<text x="277" y="650" text-anchor="middle" font-size="9.1" fill="#7F1D1D">Do not power USB + VIN together without VBUS diode. C1 on 6V rail ONLY.</text>')

    # -------------------------------------------------------------------------
    # ZONE 2: U1 ESP32-WROOM-32 DevKitC (Center)
    # -------------------------------------------------------------------------
    u1 = _eng_ic_box(
        svg, 636, 134, 198, 480,
        designator="U1", part_name="ESP32-WROOM-32",
        subtitle="Not WROVER (PSRAM IO16/17) · FW v0.2.0",
        left_pins=[
            ("VIN", "VIN (5V)", 54),
            ("GND", "GND", 412),
        ],
        right_pins=[
            ("IO26", "GPIO 26", 42),
            ("IO25", "GPIO 25", 76),
            ("IO33", "GPIO 33", 110),
            ("IO32", "GPIO 32", 144),
            ("IO18", "GPIO 18", 206),
            ("IO27", "GPIO 27", 258),
            ("IO16", "GPIO 16", 330),
            ("IO17", "GPIO 17", 364),
            ("IO19", "GPIO 19", 398),
            ("IO21", "GPIO 21", 432),
        ],
    )
    _eng_wire(svg, [(592, u1["L:VIN (5V)"][1]), u1["L:VIN (5V)"]], color="#DC2626", width=2.4)
    _eng_rail_flag(svg, 592, u1["L:VIN (5V)"][1], "+5.0V_LOGIC", color="#DC2626", up=True)
    _eng_wire(svg, [(592, u1["L:GND"][1]), u1["L:GND"]], color="#0F172A", width=2.4)
    _eng_gnd_symbol(svg, 592, u1["L:GND"][1], "STAR GND")

    for gp, net in (("GPIO 26", "IN1"), ("GPIO 25", "IN2"), ("GPIO 33", "IN3"), ("GPIO 32", "IN4")):
        pt = u1[f"R:{gp}"]
        _eng_wire(svg, [pt, (880, pt[1])], color="#15803D", width=2.0)
        _eng_net_tag(svg, 880, pt[1], net, side="right", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")

    _eng_wire(svg, [u1["R:GPIO 18"], (880, u1["R:GPIO 18"][1])], color="#9333EA", width=2.0)
    _eng_net_tag(svg, 880, u1["R:GPIO 18"][1], "SERVO_PWM", side="right", bg="#FAF5FF", fg="#7E22CE", border="#9333EA")

    _eng_wire(svg, [u1["R:GPIO 27"], (880, u1["R:GPIO 27"][1])], color="#0E7490", width=2.0)
    _eng_net_tag(svg, 880, u1["R:GPIO 27"][1], "START_BTN", side="right", bg="#ECFEFF", fg="#0E7490", border="#06B6D4")

    for gp, net in (("GPIO 16", "LED_TOP"), ("GPIO 17", "LED_RIGHT"), ("GPIO 19", "LED_BOT"), ("GPIO 21", "LED_LEFT")):
        pt = u1[f"R:{gp}"]
        _eng_wire(svg, [pt, (880, pt[1])], color="#15803D", width=1.8)
        _eng_net_tag(svg, 880, pt[1], net, side="right", bg="#F0FDF4", fg="#166534", border="#16A34A")

    _eng_gauge_badge(svg, 735, 642, "All GPIO Signals: 26 AWG · 3.3V Logic", bg="#F1F5F9", fg="#334155")

    # -------------------------------------------------------------------------
    # ZONE 3: U2 ULN2003 + M1 28BYJ-48 (Right-Top)
    # -------------------------------------------------------------------------
    svg.add('<rect x="1008" y="54" width="540" height="398" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="1022" y="75" font-size="11.5" font-weight="800" fill="#0F172A" letter-spacing="0.4">2. TURNTABLE DRIVE: ULN2003 DRIVER + 28BYJ-48 (5V)</text>')

    u2 = _eng_ic_box(
        svg, 1118, 130, 142, 212,
        designator="U2", part_name="ULN2003 Board",
        subtitle="5V Unipolar Darlington Driver",
        left_pins=[
            ("IN1", "IN1", 28),
            ("IN2", "IN2", 60),
            ("IN3", "IN3", 92),
            ("IN4", "IN4", 124),
            ("5V", "+5V", 160),
            ("GND", "GND", 190),
        ],
        right_pins=[
            ("1", "COM (+5V)", 34),
            ("2", "OUT1 (Blu)", 68),
            ("3", "OUT2 (Pnk)", 102),
            ("4", "OUT3 (Yel)", 136),
            ("5", "OUT4 (Org)", 170),
        ],
    )
    for net in ("IN1", "IN2", "IN3", "IN4"):
        _eng_net_tag(svg, u2[f"L:{net}"][0], u2[f"L:{net}"][1], net, side="left", bg="#EFF6FF", fg="#1D4ED8", border="#2563EB")

    _eng_wire(svg, [(1078, u2["L:+5V"][1]), u2["L:+5V"]], color="#DC2626", width=2.4)
    _eng_net_tag(svg, 1078, u2["L:+5V"][1], "+5.0V_LOGIC", side="left", bg="#FEF2F2", fg="#B91C1C", border="#DC2626")
    _eng_wire(svg, [(1086, u2["L:GND"][1]), u2["L:GND"]], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, 1086, u2["L:GND"][1], "GND")

    m1 = _eng_ic_box(
        svg, 1372, 130, 152, 212,
        designator="M1", part_name="28BYJ-48 (5V)",
        subtitle="63.68395:1 Gearbox · JST-XH 5P",
        left_pins=[
            ("5", "Red (+5V)", 34),
            ("4", "Blue (A)", 68),
            ("3", "Pink (B)", 102),
            ("2", "Yellow (C)", 136),
            ("1", "Orange (D)", 170),
        ],
        right_pins=[],
    )
    jst_colors = ["#DC2626", "#2563EB", "#EC4899", "#CA8A04", "#EA580C"]
    pairs = [
        ("COM (+5V)", "Red (+5V)"),
        ("OUT1 (Blu)", "Blue (A)"),
        ("OUT2 (Pnk)", "Pink (B)"),
        ("OUT3 (Yel)", "Yellow (C)"),
        ("OUT4 (Org)", "Orange (D)"),
    ]
    for idx, (p_a, p_b) in enumerate(pairs):
        _eng_wire(svg, [u2[f"R:{p_a}"], m1[f"L:{p_b}"]], color=jst_colors[idx], width=2.2)

    svg.add('<rect x="1024" y="378" width="508" height="60" rx="4" fill="#F0F9FF" stroke="#0284C7" stroke-width="1.2"/>')
    svg.add('<text x="1036" y="396" font-size="10.2" font-weight="800" fill="#0369A1">PLUG-AND-PLAY 5-PIN JST-XH HARNESS &amp; EXACT GEAR RATIO</text>')
    svg.add('<text x="1036" y="413" font-size="9.4" fill="#0C4A6E">• Keep the 5V-12V power jumper INSTALLED on the ULN2003 board; feed +5.0V_LOGIC (never 6V/12V).</text>')
    svg.add('<text x="1036" y="428" font-size="9.4" fill="#0C4A6E">• Firmware uses exact 4075.7728 half-steps/pinion × 5.125 (82T/16T) = 20,888.34 half-steps/rev.</text>')

    # -------------------------------------------------------------------------
    # ZONE 4: SV1 SERVO + SW1 START BUTTON (Right-Middle)
    # -------------------------------------------------------------------------
    svg.add('<rect x="1008" y="466" width="540" height="214" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="1022" y="487" font-size="11.5" font-weight="800" fill="#0F172A" letter-spacing="0.4">3. ELEVATION SERVO (SV1) &amp; PHYSICAL START BUTTON (SW1)</text>')

    sv1 = _eng_ic_box(
        svg, 1118, 526, 152, 114,
        designator="SV1", part_name="DS3225 / DS3218",
        subtitle="270° Digital · 6.0V Direct Rail",
        left_pins=[
            ("1", "PWM (Org)", 26),
            ("2", "VCC (Red)", 60),
            ("3", "GND (Brn)", 94),
        ],
        right_pins=[],
    )
    _eng_net_tag(svg, sv1["L:PWM (Org)"][0], sv1["L:PWM (Org)"][1], "SERVO_PWM", side="left", bg="#FAF5FF", fg="#7E22CE", border="#9333EA")
    _eng_wire(svg, [(1078, sv1["L:VCC (Red)"][1]), sv1["L:VCC (Red)"]], color="#EA580C", width=2.4)
    _eng_net_tag(svg, 1078, sv1["L:VCC (Red)"][1], "+6.0V_SERVO", side="left", bg="#FFF7ED", fg="#C2410C", border="#EA580C")
    _eng_wire(svg, [(1082, sv1["L:GND (Brn)"][1]), sv1["L:GND (Brn)"]], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, 1082, sv1["L:GND (Brn)"][1], "GND")

    swx, swy = 1408, 550
    svg.add(f'<rect x="{swx - 90}" y="504" width="218" height="162" rx="5" fill="#F0FDFA" stroke="#0D9488" stroke-width="1.3"/>')
    svg.add(f'<text x="{swx - 80}" y="522" font-size="11" font-weight="800" fill="#0F766E">SW1 — Ø12mm Start Scan Button</text>')
    svg.add(f'<text x="{swx - 80}" y="536" font-size="9.2" fill="#115E59">Mounts in 12_electronics_pod_lid bezel</text>')
    _eng_wire(svg, [(swx - 10, swy + 18), (swx + 12, swy + 18)], color="#0E7490", width=2.2)
    _eng_net_tag(svg, swx - 10, swy + 18, "START_BTN", side="left", bg="#ECFEFF", fg="#0E7490", border="#06B6D4")
    svg.add(f'<circle cx="{swx + 15}" cy="{swy + 18}" r="3.2" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add(f'<circle cx="{swx + 51}" cy="{swy + 18}" r="3.2" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add(f'<line x1="{swx + 15}" y1="{swy + 8}" x2="{swx + 51}" y2="{swy + 8}" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add(f'<line x1="{swx + 33}" y1="{swy - 2}" x2="{swx + 33}" y2="{swy + 8}" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add(f'<line x1="{swx + 25}" y1="{swy - 2}" x2="{swx + 41}" y2="{swy - 2}" stroke="#0F172A" stroke-width="2.2"/>')
    _eng_wire(svg, [(swx + 54, swy + 18), (swx + 92, swy + 18), (swx + 92, swy + 28)], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, swx + 92, swy + 28, "GND")
    svg.add(f'<text x="{swx - 80}" y="628" font-size="9.2" font-weight="700" fill="#0F172A">INPUT_PULLUP (50ms debounce):</text>')
    svg.add(f'<text x="{swx - 80}" y="643" font-size="9" fill="#334155">• Short (&lt;1.2s): Start 360° Scan</text>')
    svg.add(f'<text x="{swx - 80}" y="657" font-size="9" fill="#334155">• Long (≥1.5s): Abort &amp; Home</text>')

    # -------------------------------------------------------------------------
    # ZONE 5: OPTIONAL 4-LED PHOTOMETRIC STEREO STAGE
    # -------------------------------------------------------------------------
    _draw_optional_led_stage_eng(svg, x0=54, y0=708)

    # -------------------------------------------------------------------------
    # ZONE 6: WIRE GAUGE & ENGINEERING NOTES
    # -------------------------------------------------------------------------
    svg.add('<rect x="1066" y="708" width="500" height="172" rx="5" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1.3"/>')
    svg.add('<text x="1080" y="728" font-size="11" font-weight="800" fill="#0F172A">WIRE GAUGE, POLARITY &amp; SAFETY NOTES</text>')
    notes = [
        ("22 AWG Power:", "+6.0V_SERVO (J1→SV1/U3), +5.0V_LOGIC (U3→U1/U2), Star GND"),
        ("26 AWG Signal:", "IN1–IN4 (GPIO 26/25/33/32), SERVO_PWM (18), START_BTN (27)"),
        ("Star Ground:", "Tie J1, C1-, U3, U1, U2, SV1, SW1, Q1-Q4 emitters together"),
        ("Bulk Cap C1:", "2200µF ≥16V (25V pref) on +6.0V servo rail ONLY"),
        ("LED / USB:", "LEDs boot OFF (0x00); separate 5V rail for 1W LEDs; no USB+VIN clash"),
        ("Setup Portal:", "Hold GPIO 27 ≥2s at boot to enter WPA2 OrbitScan-Rig-Setup AP"),
    ]
    for idx, (k, v) in enumerate(notes):
        ny = 749 + idx * 21
        svg.add(f'<text x="1080" y="{ny}" font-size="9.8" font-weight="800" fill="#0E7490">{esc(k)}</text>')
        svg.add(f'<text x="1172" y="{ny}" font-size="9.6" fill="#334155">{esc(v)}</text>')

    return svg.render()


def build_schematic_xl_dual_stepper() -> str:
    svg = SvgCanvas(1600, 1067, bg="#FAFBFD")
    _add_eng_sheet_frame(
        svg,
        title="ORBITSCAN AUTORIG XL — DUAL-STEPPER SCHEMATIC",
        subtitle="2× TMC2209 (TT + MG20 Elev) + KW11-3Z Home (IO14) + IO27 Btn",
        sheet_id="SCH-XL-3.0",
        motor_summary="2× TMC2209 (1/16) · NEMA 17 + MG20 20:1",
    )

    # -------------------------------------------------------------------------
    # ZONE 1: DUAL-RAIL POWER DISTRIBUTION (12V 5A PSU + SINGLE 5V BUCK + C1)
    # -------------------------------------------------------------------------
    svg.add('<rect x="54" y="54" width="452" height="392" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="68" y="74" font-size="11.2" font-weight="800" fill="#0F172A" letter-spacing="0.4">1. DUAL-RAIL POWER (12V 5A PSU + 5V BUCK · NO 6V SERVO RAIL)</text>')

    j1 = _eng_ic_box(
        svg, 68, 128, 102, 84,
        designator="J1", part_name="DC-022",
        subtitle="12V 5A · Ø11.6mm 5.5×2.1",
        left_pins=[],
        right_pins=[("1", "+12V IN", 24), ("2", "GND", 60)],
    )
    p_12v = j1["R:+12V IN"]
    p_j1g = j1["R:GND"]

    # +12V_VMOT vertical spine at x=218 (cleanly separated from J1 title & GND wire at x=196)
    _eng_wire(svg, [p_12v, (218, p_12v[1])], color="#DC2626", width=3.0)
    _eng_junction(svg, 218, p_12v[1], "#DC2626")
    _eng_rail_flag(svg, 218, 118, "+12V_VMOT", color="#DC2626", up=True)
    _eng_wire(svg, [(218, 118), (218, 232)], color="#DC2626", width=3.0)
    _eng_gauge_badge(svg, 250, 148, "20 AWG", bg="#FEE2E2", fg="#991B1B")

    # U4 MP1584EN Single 5.0V Buck Converter (12V -> 5.00V)
    u4 = _eng_ic_box(
        svg, 258, 206, 116, 100,
        designator="U4", part_name="MP1584EN",
        subtitle="Set 5.00V BEFORE ESP32!",
        left_pins=[("IN+", "VIN", 26), ("IN-", "GND", 74)],
        right_pins=[("OUT+", "5.0V", 26), ("OUT-", "GND", 74)],
    )
    _eng_wire(svg, [(218, u4["L:VIN"][1]), u4["L:VIN"]], color="#DC2626", width=2.8)

    # +5.0V_LOGIC output + C1 470uF 16V filter cap
    _eng_wire(svg, [u4["R:5.0V"], (418, u4["R:5.0V"][1])], color="#B91C1C", width=2.8)
    _eng_junction(svg, 418, u4["R:5.0V"][1], "#B91C1C")
    _eng_rail_flag(svg, 418, u4["R:5.0V"][1], "+5.0V_LOGIC", color="#B91C1C", up=True)
    c1_top, c1_bot = _eng_cap_polarized(svg, 418, 286, "C1", "470µF 16V", "5V Decoup.")
    _eng_wire(svg, [(418, u4["R:5.0V"][1]), c1_top], color="#B91C1C", width=2.2)

    # Star Ground Bus at y=346
    gnd_y = 346
    _eng_wire(svg, [(196, gnd_y), (434, gnd_y)], color="#0F172A", width=3.2)
    _eng_wire(svg, [p_j1g, (196, p_j1g[1]), (196, gnd_y)], color="#0F172A", width=2.8)
    _eng_wire(svg, [u4["L:GND"], (236, u4["L:GND"][1]), (236, gnd_y)], color="#0F172A", width=2.2)
    _eng_junction(svg, 236, gnd_y, "#0F172A")
    _eng_wire(svg, [u4["R:GND"], (400, u4["R:GND"][1]), (400, gnd_y)], color="#0F172A", width=2.2)
    _eng_junction(svg, 400, gnd_y, "#0F172A")
    _eng_wire(svg, [c1_bot, (418, gnd_y)], color="#0F172A", width=2.2)
    _eng_junction(svg, 418, gnd_y, "#0F172A")
    _eng_gnd_symbol(svg, 314, gnd_y, "STAR GND (20–22 AWG)")
    _eng_junction(svg, 314, gnd_y, "#0F172A")

    # Safety note inside power box
    svg.add('<rect x="68" y="396" width="424" height="38" rx="4" fill="#FEF2F2" stroke="#DC2626" stroke-width="1.2"/>')
    svg.add('<text x="280" y="412" text-anchor="middle" font-size="9.4" font-weight="800" fill="#991B1B">PRE-POWER: Set U4=5.00V, Vref1≈0.9V, Vref2≈1.4V BEFORE 12V load!</text>')
    svg.add('<text x="280" y="426" text-anchor="middle" font-size="9.0" fill="#7F1D1D">ZERO 6V buck / hobby servo / 2200µF cap. Never power USB + VIN together.</text>')

    # -------------------------------------------------------------------------
    # ZONE 4 (Left-Middle): KW11-3Z 15.0° ELEVATION HOME SWITCH (SW2) + START BTN (SW1)
    # -------------------------------------------------------------------------
    svg.add('<rect x="54" y="460" width="452" height="226" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
    svg.add('<text x="68" y="480" font-size="11.2" font-weight="800" fill="#0F172A" letter-spacing="0.4">4. ELEVATION HOME MICROSWITCH (SW2) &amp; START BUTTON (SW1)</text>')

    # SW2: KW11-3Z 15.0° Elevation Home Microswitch + C4 100nF EMI Filter Cap
    svg.add('<rect x="66" y="492" width="226" height="182" rx="5" fill="#FFFBEB" stroke="#D97706" stroke-width="1.3"/>')
    svg.add('<text x="76" y="510" font-size="10.6" font-weight="800" fill="#92400E">SW2 — KW11-3Z 15.0° Home Switch</text>')
    svg.add('<text x="76" y="524" font-size="8.9" fill="#78350F">NO → GPIO 14 · COM → GND (INPUT_PULLUP)</text>')
    _eng_net_tag(svg, 150, 560, "ELEV_HOME", side="left", bg="#FEF3C7", fg="#92400E", border="#D97706")
    _eng_wire(svg, [(150, 560), (188, 560)], color="#D97706", width=2.2)
    _eng_junction(svg, 170, 560, "#D97706")
    # C4 100nF ceramic EMI cap from GPIO 14 to GND
    c4_top, c4_bot = _eng_cap_ceramic(svg, 170, 594, "C4", "100nF", "EMI Filter", label_side="left")
    _eng_wire(svg, [(170, 560), c4_top], color="#D97706", width=1.8)
    # Microswitch contacts (NO -> lever -> COM) — labels cleanly above lever!
    svg.add('<circle cx="191" cy="560" r="3.1" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add('<circle cx="233" cy="560" r="3.1" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add('<line x1="193" y1="558" x2="231" y2="549" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add('<text x="191" y="542" text-anchor="middle" font-size="8.6" font-weight="800" fill="#92400E">NO</text>')
    svg.add('<text x="233" y="542" text-anchor="middle" font-size="8.6" font-weight="800" fill="#0F172A">COM</text>')
    # Common GND for COM + C4 bottom
    _eng_wire(svg, [(236, 560), (266, 560), (266, 614), (170, 614), c4_bot], color="#0F172A", width=2.0)
    _eng_junction(svg, 266, 614, "#0F172A")
    _eng_gnd_symbol(svg, 266, 614, "GND")
    svg.add('<text x="76" y="654" font-size="8.9" font-weight="700" fill="#0F172A">• C4 100nF ceramic (GPIO 14 → GND)</text>')
    svg.add('<text x="76" y="667" font-size="8.9" fill="#334155">• Active-LOW home at 15.0° elevation</text>')

    # SW1: Ø12mm Physical Start Scan Push Button
    svg.add('<rect x="302" y="492" width="192" height="182" rx="5" fill="#F0FDFA" stroke="#0D9488" stroke-width="1.3"/>')
    svg.add('<text x="312" y="510" font-size="10.6" font-weight="800" fill="#0F766E">SW1 — Ø12mm Start Button</text>')
    svg.add('<text x="312" y="524" font-size="8.9" fill="#115E59">Mounts in pod lid bezel</text>')
    _eng_net_tag(svg, 384, 566, "START_BTN", side="left", bg="#ECFEFF", fg="#0E7490", border="#06B6D4")
    _eng_wire(svg, [(384, 566), (400, 566)], color="#0E7490", width=2.2)
    svg.add('<circle cx="403" cy="566" r="3.1" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add('<circle cx="435" cy="566" r="3.1" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add('<line x1="403" y1="556" x2="435" y2="556" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add('<line x1="419" y1="546" x2="419" y2="556" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add('<line x1="411" y1="546" x2="427" y2="546" stroke="#0F172A" stroke-width="2.2"/>')
    _eng_wire(svg, [(438, 566), (466, 566), (466, 582)], color="#0F172A", width=2.2)
    _eng_gnd_symbol(svg, 466, 582, "GND")
    svg.add('<text x="312" y="634" font-size="8.9" font-weight="700" fill="#0F172A">INPUT_PULLUP (active-LOW):</text>')
    svg.add('<text x="312" y="649" font-size="8.8" fill="#334155">• Short (&lt;1.2s): Start 360° Scan</text>')
    svg.add('<text x="312" y="663" font-size="8.8" fill="#334155">• Long (≥1.5s): Abort &amp; Home</text>')

    # -------------------------------------------------------------------------
    # ZONE 2 (Center): U1 ESP32-WROOM-32 DevKitC
    # -------------------------------------------------------------------------
    u1 = _eng_ic_box(
        svg, 618, 108, 186, 536,
        designator="U1", part_name="ESP32-WROOM-32",
        subtitle="Not WROVER · AutoRig XL FW",
        left_pins=[
            ("VIN", "VIN (5V)", 48),
            ("3V3", "3V3 OUT", 108),
            ("GND", "GND", 460),
        ],
        right_pins=[
            ("IO26", "GPIO 26", 36),
            ("IO25", "GPIO 25", 70),
            ("IO23", "GPIO 23", 104),
            ("IO18", "GPIO 18", 152),
            ("IO22", "GPIO 22", 186),
            ("IO13", "GPIO 13", 220),
            ("IO14", "GPIO 14", 268),
            ("IO27", "GPIO 27", 302),
            ("IO16", "GPIO 16", 362),
            ("IO17", "GPIO 17", 396),
            ("IO19", "GPIO 19", 430),
            ("IO21", "GPIO 21", 464),
        ],
    )
    _eng_wire(svg, [(568, u1["L:VIN (5V)"][1]), u1["L:VIN (5V)"]], color="#B91C1C", width=2.4)
    _eng_rail_flag(svg, 568, u1["L:VIN (5V)"][1], "+5.0V_LOGIC", color="#B91C1C", up=True)
    _eng_wire(svg, [(588, u1["L:3V3 OUT"][1]), u1["L:3V3 OUT"]], color="#7C3AED", width=2.4)
    _eng_net_tag(svg, 588, u1["L:3V3 OUT"][1], "+3.3V_VIO", side="left", bg="#F5F3FF", fg="#6D28D9", border="#7C3AED")
    _eng_wire(svg, [(568, u1["L:GND"][1]), u1["L:GND"]], color="#0F172A", width=2.4)
    _eng_gnd_symbol(svg, 568, u1["L:GND"][1], "STAR GND")

    right_signals = [
        ("GPIO 26", "TT_STEP", "#2563EB", "#EFF6FF", "#1D4ED8", "#2563EB"),
        ("GPIO 25", "TT_DIR", "#2563EB", "#EFF6FF", "#1D4ED8", "#2563EB"),
        ("GPIO 23", "TT_EN_N", "#2563EB", "#EFF6FF", "#1D4ED8", "#2563EB"),
        ("GPIO 18", "EL_STEP", "#6366F1", "#EEF2FF", "#4338CA", "#4F46E5"),
        ("GPIO 22", "EL_DIR", "#6366F1", "#EEF2FF", "#4338CA", "#4F46E5"),
        ("GPIO 13", "EL_EN_N", "#6366F1", "#EEF2FF", "#4338CA", "#4F46E5"),
        ("GPIO 14", "ELEV_HOME", "#D97706", "#FEF3C7", "#92400E", "#D97706"),
        ("GPIO 27", "START_BTN", "#0E7490", "#ECFEFF", "#0E7490", "#06B6D4"),
        ("GPIO 16", "LED_TOP", "#15803D", "#F0FDF4", "#166534", "#16A34A"),
        ("GPIO 17", "LED_RIGHT", "#15803D", "#F0FDF4", "#166534", "#16A34A"),
        ("GPIO 19", "LED_BOT", "#15803D", "#F0FDF4", "#166534", "#16A34A"),
        ("GPIO 21", "LED_LEFT", "#15803D", "#F0FDF4", "#166534", "#16A34A"),
    ]
    for gp, net, wcol, bg, fg, bd in right_signals:
        pt = u1[f"R:{gp}"]
        _eng_wire(svg, [pt, (852, pt[1])], color=wcol, width=1.9)
        _eng_net_tag(svg, 852, pt[1], net, side="right", bg=bg, fg=fg, border=bd)

    _eng_gauge_badge(svg, 711, 668, "All GPIO Signals: 26 AWG · 3.3V Logic", bg="#F1F5F9", fg="#334155")

    # -------------------------------------------------------------------------
    # ZONES 2 & 3 (Right): DUAL TMC2209 DRIVERS (TURNTABLE #1 + ELEVATION #2)
    # -------------------------------------------------------------------------
    def _draw_tmc_zone(
        y0: float,
        zone_title: str,
        u_des: str,
        u_name: str,
        u_sub: str,
        r_pullup: str,
        c_des: str,
        m_des: str,
        m_name: str,
        m_sub: str,
        nets: Tuple[str, str, str],
        net_colors: Tuple[str, str, str],
        footer_note: str,
        include_pdn_3v3: bool = False,
    ) -> None:
        en_net, step_net, dir_net = nets
        n_bg, n_fg, n_bd = net_colors
        svg.add(f'<rect x="964" y="{y0}" width="584" height="308" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>')
        svg.add(f'<text x="978" y="{y0 + 19}" font-size="11.2" font-weight="800" fill="#0F172A" letter-spacing="0.4">{esc(zone_title)}</text>')

        if include_pdn_3v3:
            left_pins = [
                ("EN", "EN", 18),
                ("STEP", "STEP", 42),
                ("DIR", "DIR", 66),
                ("MS1", "MS1", 92),
                ("MS2", "MS2", 114),
                ("PDN", "PDN_UART", 136),
                ("VIO", "VIO", 158),
                ("GND", "GND", 180),
            ]
        else:
            left_pins = [
                ("EN", "EN", 20),
                ("STEP", "STEP", 46),
                ("DIR", "DIR", 72),
                ("MS1", "MS1", 100),
                ("MS2", "MS2", 124),
                ("VIO", "VIO", 148),
                ("GND", "GND", 174),
            ]

        u = _eng_ic_box(
            svg, 1100, y0 + 60, 138, 194,
            designator=u_des, part_name=u_name,
            subtitle=u_sub,
            left_pins=left_pins,
            right_pins=[
                ("VM", "VMOT", 14),
                ("GND", "GND_M", 62),
                ("1B", "1B", 104),
                ("1A", "1A", 128),
                ("2A", "2A", 152),
                ("2B", "2B", 176),
            ],
        )
        # EN net + 10kOhm boot-safety pull-up to +3.3V
        en_x, en_y = u["L:EN"]
        _eng_wire(svg, [(1056, en_y), (en_x, en_y)], color=n_bd, width=1.8)
        _eng_net_tag(svg, 1056, en_y, en_net, side="left", bg=n_bg, fg=n_fg, border=n_bd)
        _eng_junction(svg, 1068, en_y, "#7C3AED")
        _eng_wire(svg, [(1068, en_y), (1068, en_y - 10)], color="#7C3AED", width=1.6)
        svg.add(f'<rect x="1063" y="{en_y - 28:.1f}" width="10" height="18" fill="#FFFDF5" stroke="#7C3AED" stroke-width="1.4"/>')
        svg.add(f'<text x="1058" y="{en_y - 16:.1f}" text-anchor="end" font-size="8.6" font-weight="800" fill="#5B21B6">{esc(r_pullup)}</text>')
        _eng_rail_flag(svg, 1068, en_y - 28, "+3.3V", color="#7C3AED", up=True)

        _eng_net_tag(svg, u["L:STEP"][0], u["L:STEP"][1], step_net, side="left", bg=n_bg, fg=n_fg, border=n_bd)
        _eng_net_tag(svg, u["L:DIR"][0], u["L:DIR"][1], dir_net, side="left", bg=n_bg, fg=n_fg, border=n_bd)

        # MS1 + MS2 (+ PDN_UART on #2) + VIO -> +3.3V_VIO (1/16 microstep)
        _eng_wire(svg, [u["L:MS1"], (1064, u["L:MS1"][1]), (1064, u["L:VIO"][1]), u["L:VIO"]], color="#7C3AED", width=2.0)
        _eng_wire(svg, [u["L:MS2"], (1064, u["L:MS2"][1])], color="#7C3AED", width=2.0)
        _eng_junction(svg, 1064, u["L:MS2"][1], "#7C3AED")
        if include_pdn_3v3:
            _eng_wire(svg, [u["L:PDN_UART"], (1064, u["L:PDN_UART"][1])], color="#7C3AED", width=2.2)
            _eng_junction(svg, 1064, u["L:PDN_UART"][1], "#7C3AED")
        _eng_junction(svg, 1064, u["L:VIO"][1], "#7C3AED")
        _eng_net_tag(svg, 1064, u["L:MS2"][1], "+3.3V_VIO", side="left", bg="#F5F3FF", fg="#6D28D9", border="#7C3AED")

        _eng_wire(svg, [u["L:GND"], (1068, u["L:GND"][1])], color="#0F172A", width=2.0)
        _eng_gnd_symbol(svg, 1068, u["L:GND"][1], "GND")

        # VMOT (+12V_VMOT) + C2/C3 100uF 25V decoupling cap
        vm_y = u["R:VMOT"][1]
        gm_y = u["R:GND_M"][1]
        _eng_wire(svg, [u["R:VMOT"], (1374, vm_y)], color="#DC2626", width=2.4)
        _eng_junction(svg, 1320, vm_y, "#DC2626")
        _eng_rail_flag(svg, 1320, vm_y, "+12V_VMOT", color="#DC2626", up=True)
        _eng_wire(svg, [u["R:GND_M"], (1374, gm_y)], color="#0F172A", width=2.2)
        _eng_junction(svg, 1320, gm_y, "#0F172A")
        _eng_gnd_symbol(svg, 1320, gm_y, "")
        c_top, c_bot = _eng_cap_polarized(svg, 1374, (vm_y + gm_y) / 2.0, c_des, "100µF 25V", "At VMOT")
        _eng_wire(svg, [(1374, vm_y), c_top], color="#DC2626", width=2.0)
        _eng_wire(svg, [(1374, gm_y), c_bot], color="#0F172A", width=2.0)

        # Motor Box
        m = _eng_ic_box(
            svg, 1394, y0 + 164, 140, 96,
            designator=m_des, part_name=m_name,
            subtitle=m_sub,
            left_pins=[
                ("A-", "1B (Blu)", 14),
                ("A+", "1A (Red)", 37),
                ("B+", "2A (Grn)", 60),
                ("B-", "2B (Blk)", 83),
            ],
            right_pins=[],
        )
        coil_colors = ["#2563EB", "#DC2626", "#16A34A", "#0F172A"]
        for idx, (up, mp) in enumerate((("1B", "1B (Blu)"), ("1A", "1A (Red)"), ("2A", "2A (Grn)"), ("2B", "2B (Blk)"))):
            p1 = u[f"R:{up}"]
            p2 = m[f"L:{mp}"]
            mx = 1296 + idx * 12
            _eng_wire(svg, [p1, (mx, p1[1]), (mx, p2[1]), p2], color=coil_colors[idx], width=2.1)

        # Bottom summary note strip
        svg.add(f'<rect x="976" y="{y0 + 274}" width="560" height="24" rx="4" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1"/>')
        svg.add(f'<text x="986" y="{y0 + 290}" font-size="9.2" font-weight="700" fill="#334155">{esc(footer_note)}</text>')

    _draw_tmc_zone(
        y0=54,
        zone_title="2. TURNTABLE DRIVE: TMC2209 #1 (U2) + 1.8° NEMA 17 (M1)",
        u_des="U2",
        u_name="TMC2209 #1",
        u_sub="1/16 · Vref 0.85–1.0V (0.6–0.7A)",
        r_pullup="R1 10kΩ",
        c_des="C2",
        m_des="M1",
        m_name="NEMA 17 (TT)",
        m_sub="1.8° · 200 steps/rev",
        nets=("TT_EN_N", "TT_STEP", "TT_DIR"),
        net_colors=("#EFF6FF", "#1D4ED8", "#2563EB"),
        footer_note="VIO=MS1=MS2=3.3V (1/16 µstep · NOT 5V!) · R1 10kΩ EN pull-up · C2 100µF 25V at VMOT · 22 AWG coils",
    )

    _draw_tmc_zone(
        y0=376,
        zone_title="3. ELEVATION DRIVE: TMC2209 #2 (U3) + PLANETARY NEMA 17 (M2)",
        u_des="U3",
        u_name="TMC2209 #2",
        u_sub="V1.3/v1.2 · 1.30–1.45V + PDN→3V3",
        r_pullup="R2 10kΩ",
        c_des="C3",
        m_des="M2",
        m_name="MG20 NEMA17",
        m_sub="17HS19 (1.68A) / 17HS15 (1.58A)",
        nets=("EL_EN_N", "EL_STEP", "EL_DIR"),
        net_colors=("#EEF2FF", "#4338CA", "#4F46E5"),
        footer_note="PDN_UART → 3V3 (holds arm at rest!) · 17HS19: 1.35–1.45V / 17HS15: 1.30–1.35V · R2 10kΩ · C3 100µF 25V",
        include_pdn_3v3=True,
    )

    # -------------------------------------------------------------------------
    # ZONE 5: OPTIONAL 4-LED PHOTOMETRIC STEREO STAGE (R3-R10 so R1/R2 stay unique)
    # -------------------------------------------------------------------------
    _draw_optional_led_stage_eng(svg, x0=54, y0=708, resistor_start=3)

    # -------------------------------------------------------------------------
    # ZONE 6: WIRE GAUGE, CALIBRATION & SAFETY NOTES (Above Title Block)
    # -------------------------------------------------------------------------
    svg.add('<rect x="1066" y="708" width="500" height="172" rx="5" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1.3"/>')
    svg.add('<text x="1080" y="728" font-size="11" font-weight="800" fill="#0F172A">AUTORIG XL WIRE GAUGE, VREF &amp; SAFETY NOTES</text>')
    notes = [
        ("20–22 AWG Pwr:", "+12V_VMOT (5A/60W PSU → U2/U3/U4), +5.0V_LOGIC, Star GND, coils"),
        ("26 AWG Signal:", "TT(26/25/23), EL(18/22/13), HOME(14+C4 100nF), BTN(27), VIO(3V3)"),
        ("Decoupling Caps:", "C1 470µF 16V (5V); C2 & C3 100µF 25V (VMOT); C4 100nF (IO14 EMI)"),
        ("Vref (0.11Ω):", "#1: 0.85–1.0V (42-34: 0.8–0.9V); #2: 1.35–1.45V (17HS15: 1.30–1.35V) + PDN→3V3"),
        ("No Servo Rail:", "ZERO 6V buck, ZERO hobby servo, ZERO 2200µF cap on AutoRig XL!"),
        ("Boot & Safety:", "R1/R2 10kΩ EN→3V3; LEDs boot OFF; never unplug coils w/ 12V ON!"),
    ]
    for idx, (k, v) in enumerate(notes):
        ny = 749 + idx * 21
        svg.add(f'<text x="1080" y="{ny}" font-size="9.5" font-weight="800" fill="#0E7490">{esc(k)}</text>')
        svg.add(f'<text x="1182" y="{ny}" font-size="8.9" fill="#334155">{esc(v)}</text>')

    return svg.render()


# =============================================================================
# PART 2: BEGINNER-FRIENDLY VISUAL WIRING GUIDES (Prusa / Bambu / Fritzing Style)
# =============================================================================

def _beg_defs(svg: SvgCanvas) -> None:
    svg.add_def(
        '<filter id="cardShadow" x="-4%" y="-4%" width="108%" height="112%">'
        '<feDropShadow dx="0" dy="4" stdDeviation="6" flood-color="#0F172A" flood-opacity="0.10"/>'
        '</filter>'
    )


def _beg_header(svg: SvgCanvas, title: str, subtitle: str, badge: str) -> None:
    svg.add('<rect x="0" y="0" width="1600" height="86" fill="#0F172A"/>')
    svg.add('<rect x="0" y="82" width="1600" height="4" fill="#0EA5B7"/>')
    svg.add(f'<text x="34" y="39" font-size="25" font-weight="800" fill="#F8FAFC">{esc(title)}</text>')
    svg.add(f'<text x="34" y="65" font-size="13.5" font-weight="500" fill="#94A3B8">{esc(subtitle)}</text>')
    svg.add('<rect x="1310" y="21" width="256" height="42" rx="21" fill="#1E293B" stroke="#0EA5B7" stroke-width="1.8"/>')
    svg.add(f'<text x="1438" y="47" text-anchor="middle" font-size="13.5" font-weight="800" fill="#38BDF8">{esc(badge)}</text>')


def _beg_step_badge(svg: SvgCanvas, cx: float, cy: float, num: str, bg: str = "#0EA5B7") -> None:
    svg.add(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="16" fill="{bg}" stroke="#FFFFFF" stroke-width="2.5"/>')
    svg.add(f'<text x="{cx:.1f}" y="{cy + 5.5:.1f}" text-anchor="middle" font-size="15" font-weight="900" fill="#FFFFFF">{esc(num)}</text>')


def _beg_wire(svg: SvgCanvas, pts: List[Tuple[float, float]], color: str, width: float = 5.0, dashed: bool = False) -> None:
    pstr = polyline_str(pts)
    dash_attr = ' stroke-dasharray="10,7"' if dashed else ""
    # Crisp white halo behind thick colored wire so crossings look clean and readable!
    svg.add(f'<polyline points="{pstr}" fill="none" stroke="#F8FAFC" stroke-width="{width + 3.4:.1f}" stroke-linejoin="round" stroke-linecap="round"/>')
    svg.add(f'<polyline points="{pstr}" fill="none" stroke="{color}" stroke-width="{width:.1f}" stroke-linejoin="round" stroke-linecap="round"{dash_attr}/>')


def _beg_dot(svg: SvgCanvas, x: float, y: float, color: str) -> None:
    svg.add(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5.5" fill="{color}" stroke="#FFFFFF" stroke-width="2"/>')


def _beg_pin_chip(svg: SvgCanvas, x: float, y: float, text: str, bg: str, fg: str = "#FFFFFF", align: str = "center", w: float = 74) -> Tuple[float, float]:
    rx = x if align == "left" else (x - w if align == "right" else x - w / 2)
    svg.add(f'<rect x="{rx:.1f}" y="{y - 11:.1f}" width="{w:.1f}" height="22" rx="5" fill="{bg}"/>')
    svg.add(f'<text x="{rx + w/2:.1f}" y="{y + 4:.1f}" text-anchor="middle" font-size="11" font-weight="800" font-family="ui-monospace, Menlo, monospace" fill="{fg}">{esc(text)}</text>')
    return (rx + (w if align == "left" else (0 if align == "right" else w / 2)), y)


def _beg_cap_visual(svg: SvgCanvas, x: float, y: float, label1: str, label2: str) -> None:
    """Glossy electrolytic cylinder icon with white negative stripe."""
    svg.add(f'<rect x="{x}" y="{y}" width="38" height="58" rx="7" fill="#1E293B" stroke="#0F172A" stroke-width="2"/>')
    svg.add(f'<rect x="{x + 24}" y="{y + 2}" width="11" height="54" rx="3" fill="#E2E8F0"/>')
    svg.add(f'<text x="{x + 29.5}" y="{y + 22}" text-anchor="middle" font-size="14" font-weight="900" fill="#0F172A">−</text>')
    svg.add(f'<text x="{x + 29.5}" y="{y + 44}" text-anchor="middle" font-size="14" font-weight="900" fill="#0F172A">−</text>')
    svg.add(f'<text x="{x + 12}" y="{y + 34}" text-anchor="middle" font-size="15" font-weight="900" fill="#F87171">+</text>')
    svg.add(f'<text x="{x + 46}" y="{y + 23}" font-size="11.5" font-weight="800" fill="#0F172A">{esc(label1)}</text>')
    svg.add(f'<text x="{x + 46}" y="{y + 39}" font-size="10.5" fill="#475569">{esc(label2)}</text>')
    svg.add(f'<text x="{x + 46}" y="{y + 53}" font-size="9.5" font-weight="700" fill="#DC2626">White stripe = GND (−)</text>')


def _beg_esp32_board(svg: SvgCanvas, x: float, y: float, is_pro: bool) -> dict:
    """Visual ESP32 DevKitC illustration with USB-C port, metal RF shield & color-coded GPIO callouts."""
    w, h = 264, 444
    svg.add('<g filter="url(#cardShadow)">')
    svg.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="#1E293B" stroke="#0F172A" stroke-width="2.5"/>')
    svg.add('</g>')
    # Metal ESP-WROOM-32 RF shield
    svg.add(f'<rect x="{x + 68}" y="{y + 22}" width="128" height="84" rx="6" fill="#CBD5E1" stroke="#64748B" stroke-width="1.5"/>')
    svg.add(f'<text x="{x + 132}" y="{y + 58}" text-anchor="middle" font-size="12.5" font-weight="900" fill="#1E293B">ESP32-WROOM-32</text>')
    svg.add(f'<text x="{x + 132}" y="{y + 76}" text-anchor="middle" font-size="10" font-weight="700" fill="#475569">DevKitC (Not WROVER)</text>')
    # USB-C port at bottom
    svg.add(f'<rect x="{x + 102}" y="{y + h - 22}" width="60" height="24" rx="5" fill="#94A3B8" stroke="#475569" stroke-width="1.5"/>')
    svg.add(f'<text x="{x + 132}" y="{y + h - 6}" text-anchor="middle" font-size="9.5" font-weight="800" fill="#0F172A">USB-C</text>')

    # Pin rows (generous 28px central gap between left power chips and right GPIO chips!)
    pins = {}
    left_spec = [("VIN (5V)", "#DC2626", 142)]
    if is_pro:
        left_spec.append(("3V3 (VIO)", "#7C3AED", 192))
    left_spec.append(("GND", "#0F172A", 374))

    for lbl, col, py_off in left_spec:
        py = y + py_off
        svg.add(f'<circle cx="{x + 10}" cy="{py}" r="5" fill="#FACC15" stroke="#0F172A" stroke-width="1.5"/>')
        _beg_pin_chip(svg, x + 22, py, lbl, col, "#FFFFFF", align="left", w=80)
        pins[f"L:{lbl}"] = (x, py)

    if is_pro:
        right_spec = [
            ("GPIO 26 · STEP", "#2563EB", 142),
            ("GPIO 25 · DIR", "#16A34A", 184),
            ("GPIO 23 · EN", "#0284C7", 226),
            ("GPIO 18 · SERVO", "#9333EA", 282),
            ("GPIO 27 · BTN", "#0EA5B7", 332),
            ("IO 16/17/19/21", "#64748B", 384),
        ]
    else:
        right_spec = [
            ("GPIO 26 · IN1", "#2563EB", 136),
            ("GPIO 25 · IN2", "#16A34A", 174),
            ("GPIO 33 · IN3", "#0284C7", 212),
            ("GPIO 32 · IN4", "#CA8A04", 250),
            ("GPIO 18 · SERVO", "#9333EA", 302),
            ("GPIO 27 · BTN", "#0EA5B7", 346),
            ("IO 16/17/19/21", "#64748B", 390),
        ]

    for lbl, col, py_off in right_spec:
        py = y + py_off
        svg.add(f'<circle cx="{x + w - 10}" cy="{py}" r="5" fill="#FACC15" stroke="#0F172A" stroke-width="1.5"/>')
        _beg_pin_chip(svg, x + w - 22, py, lbl, col, "#FFFFFF", align="right", w=116)
        pins[f"R:{lbl}"] = (x + w, py)

    return pins


def _beg_footer_legend(svg: SvgCanvas, items: List[Tuple[str, str]]) -> None:
    y = 994
    svg.add(f'<rect x="28" y="{y}" width="1544" height="54" rx="10" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.5"/>')
    svg.add(f'<text x="48" y="{y + 32}" font-size="12.5" font-weight="900" fill="#0F172A">WIRE COLOR KEY:</text>')
    cx = 192
    step = (1544 - 180) / max(1, len(items))
    for col, lbl in items:
        svg.add(f'<line x1="{cx:.1f}" y1="{y + 27}" x2="{cx + 28:.1f}" y2="{y + 27}" stroke="{col}" stroke-width="6" stroke-linecap="round"/>')
        svg.add(f'<text x="{cx + 36:.1f}" y="{y + 32}" font-size="12" font-weight="700" fill="#334155">{esc(lbl)}</text>')
        cx += step


def build_beginner_silent_pro() -> str:
    svg = SvgCanvas(1600, 1067, bg="#F8FAFC")
    _beg_defs(svg)
    _beg_header(
        svg,
        title="Beginner Visual Wiring Guide — Silent Pro Build (NEMA 17 + TMC2209)",
        subtitle="Follow Steps 1 → 6 in order. Match the wire colors & pin labels — zero electronics degree required!",
        badge="AUTORIG v0.2 · SILENT PRO",
    )

    # 3 Giant Safety Banners across the top (y=102..166)
    banners = [
        (28, 520, "#FEF2F2", "#DC2626", "#991B1B",
         "⚠ STEP 2 FIRST: SET BUCKS & MOTOR TYPE BEFORE 12V!",
         "Dial XL4015=6.00V, MP1584=5.00V, Vref≈0.8V & pick NEMA17 via USB first!"),
        (564, 496, "#F5F3FF", "#7C3AED", "#5B21B6",
         "⚡ CRITICAL: VIO → 3V3 (NOT 5V!) & EN → GPIO 23!",
         "Tie TMC2209 VIO+MS1+MS2 to 3V3 + add 10kΩ pull-up EN→3V3."),
        (1076, 496, "#F1F5F9", "#0F172A", "#0F172A",
         "⚫ CONNECT ALL BLACK GROUNDS TOGETHER!",
         "Never plug USB + VIN together without a VBUS diode. C1 on 6V rail ONLY!"),
    ]
    for bx, bw, bg, bd, fg, h1, h2 in banners:
        svg.add(f'<rect x="{bx}" y="102" width="{bw}" height="62" rx="10" fill="{bg}" stroke="{bd}" stroke-width="2.2"/>')
        svg.add(f'<text x="{bx + 16}" y="128" font-size="13.5" font-weight="900" fill="{fg}">{esc(h1)}</text>')
        svg.add(f'<text x="{bx + 16}" y="150" font-size="11.8" font-weight="600" fill="#334155">{esc(h2)}</text>')

    # -------------------------------------------------------------------------
    # COLUMN 1: POWER (x=34..438)
    # -------------------------------------------------------------------------
    # 12V 3A Wall Adapter
    svg.add('<g filter="url(#cardShadow)"><rect x="34" y="208" width="160" height="106" rx="12" fill="#0F172A" stroke="#334155" stroke-width="2"/></g>')
    svg.add('<text x="114" y="238" text-anchor="middle" font-size="14" font-weight="900" fill="#F8FAFC">12V 3A Power</text>')
    svg.add('<text x="114" y="256" text-anchor="middle" font-size="11" fill="#94A3B8">DC-022 Jack (Ø11.6mm)</text>')
    _beg_pin_chip(svg, 184, 276, "+12V Red", "#DC2626", align="right", w=82)
    _beg_pin_chip(svg, 184, 300, "GND Blk", "#334155", align="right", w=82)
    _beg_step_badge(svg, 42, 208, "1", "#DC2626")

    # Buck #1 (XL4015 5A -> 6.0V Servo)
    svg.add('<g filter="url(#cardShadow)"><rect x="252" y="200" width="194" height="130" rx="12" fill="#1D4ED8" stroke="#1E3A8A" stroke-width="2"/></g>')
    svg.add('<text x="349" y="226" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">XL4015 5A Buck #1</text>')
    svg.add('<text x="349" y="244" text-anchor="middle" font-size="11.5" font-weight="800" fill="#FDE047">DIAL TO 6.00V!</text>')
    # Brass trimmer pot illustration
    svg.add('<rect x="331" y="254" width="36" height="22" rx="3" fill="#2563EB" stroke="#93C5FD" stroke-width="1.2"/>')
    svg.add('<circle cx="349" cy="265" r="7" fill="#EAB308" stroke="#854D0E" stroke-width="1.5"/>')
    svg.add('<line x1="345" y1="265" x2="353" y2="265" stroke="#854D0E" stroke-width="2"/>')
    _beg_pin_chip(svg, 260, 274, "IN+", "#DC2626", align="left", w=46)
    _beg_pin_chip(svg, 260, 306, "IN−", "#0F172A", align="left", w=46)
    _beg_pin_chip(svg, 438, 274, "6.0V", "#EA580C", align="right", w=54)
    _beg_pin_chip(svg, 438, 306, "GND", "#0F172A", align="right", w=54)
    _beg_step_badge(svg, 260, 200, "2", "#EA580C")

    # Buck #2 (MP1584EN -> 5.0V ESP32)
    svg.add('<g filter="url(#cardShadow)"><rect x="252" y="388" width="194" height="126" rx="12" fill="#0F766E" stroke="#115E59" stroke-width="2"/></g>')
    svg.add('<text x="349" y="414" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">MP1584 Buck #2</text>')
    svg.add('<text x="349" y="432" text-anchor="middle" font-size="11.5" font-weight="800" fill="#FEF08A">DIAL TO 5.00V!</text>')
    svg.add('<circle cx="349" cy="456" r="7" fill="#EAB308" stroke="#854D0E" stroke-width="1.5"/>')
    svg.add('<line x1="345" y1="456" x2="353" y2="456" stroke="#854D0E" stroke-width="2"/>')
    _beg_pin_chip(svg, 260, 464, "IN+", "#DC2626", align="left", w=46)
    _beg_pin_chip(svg, 260, 494, "IN−", "#0F172A", align="left", w=46)
    _beg_pin_chip(svg, 438, 464, "5.0V", "#DC2626", align="right", w=54)
    _beg_pin_chip(svg, 438, 494, "GND", "#0F172A", align="right", w=54)

    # Common Ground Hub Bar (placed directly under Buck #2 so black GND wires drop straight in with ZERO crossings!)
    svg.add('<g filter="url(#cardShadow)"><rect x="34" y="556" width="412" height="72" rx="12" fill="#1E293B" stroke="#0F172A" stroke-width="2.2"/></g>')
    svg.add('<text x="240" y="584" text-anchor="middle" font-size="14" font-weight="900" fill="#FFFFFF">COMMON BLACK GROUND HUB (Wago 5-Way Nut)</text>')
    svg.add('<text x="240" y="608" text-anchor="middle" font-size="11.5" fill="#CBD5E1">12V (−) + Buck #1 + Buck #2 + ESP32 + TMC2209 + Servo + Button</text>')

    # C1 2200uF >=16V (25V pref) Cap card cleanly BELOW the Ground Hub (zero wires crossing it!)
    svg.add('<rect x="34" y="656" width="412" height="92" rx="12" fill="#FFFFFF" stroke="#EA580C" stroke-width="2.0"/>')
    _beg_cap_visual(svg, 50, 668, "2200µF 25V Bulk Cap (C1 · ≥16V)", "Wire across Buck #1 6.0V (+) & GND (−) ONLY!")
    svg.add('<text x="96" y="738" font-size="10.2" font-weight="700" fill="#0F172A">Stops voltage dips when DS3225/35 lifts an iPhone!</text>')

    # -------------------------------------------------------------------------
    # COLUMN 2: ESP32 DevKitC (x=532..796, y=224..668)
    # -------------------------------------------------------------------------
    esp = _beg_esp32_board(svg, 532, 224, is_pro=True)
    _beg_step_badge(svg, 542, 224, "3", "#7C3AED")

    # -------------------------------------------------------------------------
    # COLUMN 3: TMC2209 + NEMA 17 (Top-Right) & Servo + Button (Bottom-Right)
    # -------------------------------------------------------------------------
    # TMC2209 Driver Board
    svg.add('<g filter="url(#cardShadow)"><rect x="920" y="206" width="224" height="262" rx="12" fill="#581C87" stroke="#3B0764" stroke-width="2.2"/></g>')
    svg.add('<text x="1032" y="232" text-anchor="middle" font-size="14" font-weight="900" fill="#FFFFFF">TMC2209 Stepper Driver</text>')
    svg.add('<text x="1032" y="250" text-anchor="middle" font-size="10.5" font-weight="700" fill="#E9D5FF">Silent 1/16 Mode (MS1+MS2→3V3)</text>')
    # Blue aluminum heatsink icon
    svg.add('<rect x="1004" y="264" width="56" height="54" rx="5" fill="#0EA5E9" stroke="#0369A1" stroke-width="1.5"/>')
    for hx in range(1012, 1058, 9):
        svg.add(f'<line x1="{hx}" y1="266" x2="{hx}" y2="316" stroke="#E0F2FE" stroke-width="2"/>')
    _beg_step_badge(svg, 930, 206, "4", "#2563EB")

    # TMC2209 Left pins
    tmc_l = {
        "STEP": (920, 290),
        "DIR":  (920, 326),
        "EN":   (920, 362),
        "VIO":  (920, 404),
        "GND":  (920, 444),
    }
    _beg_pin_chip(svg, 926, 290, "STEP", "#2563EB", align="left", w=60)
    _beg_pin_chip(svg, 926, 326, "DIR", "#16A34A", align="left", w=60)
    _beg_pin_chip(svg, 926, 362, "EN+10k→3V3", "#0284C7", align="left", w=86)
    _beg_pin_chip(svg, 926, 404, "VIO+MS1/2", "#7C3AED", align="left", w=82)
    _beg_pin_chip(svg, 926, 444, "GND", "#0F172A", align="left", w=60)

    # TMC2209 Right pins
    _beg_pin_chip(svg, 1138, 282, "VMOT 12V", "#DC2626", align="right", w=74)
    _beg_pin_chip(svg, 1138, 314, "GND_M", "#0F172A", align="right", w=64)
    _beg_pin_chip(svg, 1138, 356, "1B/1A", "#1E40AF", align="right", w=60)
    _beg_pin_chip(svg, 1138, 396, "2A/2B", "#15803D", align="right", w=60)

    # C2 100uF Cap badge right under TMC2209 VMOT
    svg.add('<rect x="1220" y="206" width="346" height="82" rx="10" fill="#FFFFFF" stroke="#DC2626" stroke-width="1.8"/>')
    _beg_cap_visual(svg, 1234, 218, "100µF 25V Motor Cap (C2)", "Plug right onto TMC2209 VMOT & GND_M!")

    # NEMA 17 Motor visual
    svg.add('<g filter="url(#cardShadow)"><rect x="1256" y="314" width="310" height="154" rx="14" fill="#1E293B" stroke="#0F172A" stroke-width="2.2"/></g>')
    svg.add('<circle cx="1334" cy="391" r="46" fill="#94A3B8" stroke="#475569" stroke-width="2"/>')
    svg.add('<circle cx="1334" cy="391" r="14" fill="#E2E8F0" stroke="#0F172A" stroke-width="2"/>')
    svg.add('<text x="1474" y="352" text-anchor="middle" font-size="15.5" font-weight="900" fill="#FFFFFF">1.8° NEMA 17 Stepper</text>')
    svg.add('<text x="1474" y="374" text-anchor="middle" font-size="11.5" fill="#94A3B8">200 Steps/Rev · Vref ≈ 0.8V</text>')
    svg.add('<text x="1474" y="402" text-anchor="middle" font-size="11" font-weight="700" fill="#60A5FA">Coil A → 1A / 1B</text>')
    svg.add('<text x="1474" y="422" text-anchor="middle" font-size="11" font-weight="700" fill="#4ADE80">Coil B → 2A / 2B</text>')
    svg.add('<text x="1474" y="448" text-anchor="middle" font-size="10" font-weight="700" fill="#FCA5A5">Never unplug with 12V ON!</text>')

    # DS3235 Servo visual (Step 5)
    svg.add('<g filter="url(#cardShadow)"><rect x="920" y="514" width="316" height="162" rx="12" fill="#0F172A" stroke="#334155" stroke-width="2.2"/></g>')
    svg.add('<rect x="932" y="556" width="292" height="32" rx="4" fill="#1D4ED8"/>')
    svg.add('<text x="1078" y="542" text-anchor="middle" font-size="14.5" font-weight="900" fill="#FFFFFF">DS3235 / DS3225 Elevation Servo</text>')
    svg.add('<text x="1078" y="577" text-anchor="middle" font-size="11.5" font-weight="800" fill="#DBEAFE">270° Digital · Runs on 6.0V Rail</text>')
    _beg_pin_chip(svg, 928, 608, "Orange → GPIO 18", "#9333EA", align="left", w=138)
    _beg_pin_chip(svg, 928, 636, "Red → 6.0V Buck #1", "#EA580C", align="left", w=138)
    _beg_pin_chip(svg, 928, 662, "Brown → Black GND", "#334155", align="left", w=138)
    _beg_step_badge(svg, 930, 514, "5", "#9333EA")

    # Physical Start Scan Button visual (Step 6)
    svg.add('<g filter="url(#cardShadow)"><rect x="1266" y="514" width="300" height="162" rx="12" fill="#ECFEFF" stroke="#0EA5B7" stroke-width="2.4"/></g>')
    svg.add('<circle cx="1334" cy="592" r="34" fill="#CBD5E1" stroke="#475569" stroke-width="2.5"/>')
    svg.add('<circle cx="1334" cy="592" r="24" fill="#0EA5B7" stroke="#0E7490" stroke-width="2"/>')
    svg.add('<text x="1334" y="596" text-anchor="middle" font-size="10.5" font-weight="900" fill="#FFFFFF">START</text>')
    svg.add('<text x="1464" y="544" text-anchor="middle" font-size="14" font-weight="900" fill="#0F172A">Ø12mm Start Button</text>')
    svg.add('<text x="1464" y="564" text-anchor="middle" font-size="11" fill="#0E7490">Snaps into Pod Lid Bezel</text>')
    svg.add('<text x="1384" y="594" font-size="11.5" font-weight="800" fill="#0E7490">Pin 1 → ESP32 GPIO 27</text>')
    svg.add('<text x="1384" y="615" font-size="11.5" font-weight="800" fill="#0F172A">Pin 2 → Black GND</text>')
    svg.add('<text x="1384" y="640" font-size="10.2" fill="#334155">Short tap: Start 360° Scan</text>')
    svg.add('<text x="1384" y="657" font-size="10.2" fill="#334155">Hold 1.5s: Abort &amp; Home</text>')
    _beg_step_badge(svg, 1276, 514, "6", "#0EA5B7")

    # Optional 4-LED Ring Note Card (Bottom-Center/Right: y=732..972)
    svg.add('<rect x="532" y="732" width="1034" height="238" rx="14" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1.8" stroke-dasharray="8,5"/>')
    svg.add('<text x="556" y="764" font-size="15" font-weight="900" fill="#0369A1">OPTIONAL ADD-ON: 4-LED Photometric Stereo Halo (Skip if using natural/studio room lighting)</text>')
    svg.add('<text x="556" y="788" font-size="11.8" fill="#334155">5mm LEDs use 2N2222A + 1kΩ/100Ω on 5V (for 1W LEDs use AO3400/IRLB8721 + 100kΩ gate pull-downs + separate 5V rail; LEDs boot OFF):</text>')
    led_cards = [
        ("Top LED", "GPIO 16", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
        ("Right LED", "GPIO 17", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
        ("Bottom LED", "GPIO 19", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
        ("Left LED", "GPIO 21", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
    ]
    for idx, (nm, gp, s1, s2) in enumerate(led_cards):
        lx = 556 + idx * 250
        svg.add(f'<rect x="{lx}" y="806" width="234" height="106" rx="10" fill="#F0F9FF" stroke="#38BDF8" stroke-width="1.5"/>')
        svg.add(f'<text x="{lx + 14}" y="830" font-size="13" font-weight="900" fill="#0F172A">{nm}</text>')
        svg.add(f'<text x="{lx + 220}" y="830" text-anchor="end" font-size="12" font-weight="800" fill="#0284C7">{gp}</text>')
        svg.add(f'<text x="{lx + 14}" y="856" font-size="11.2" fill="#334155">• {s1}</text>')
        svg.add(f'<text x="{lx + 14}" y="876" font-size="11.2" fill="#334155">• {s2}</text>')
        svg.add(f'<text x="{lx + 14}" y="896" font-size="11.2" fill="#334155">• Emitter → Black GND</text>')
    svg.add('<text x="556" y="944" font-size="11.5" font-weight="700" fill="#0F766E">✓ Setup Order: Power ESP32 via USB FIRST, join WPA2 "OrbitScan-Rig-Setup" (password on Serial), pick NEMA 17, unplug USB, THEN plug 12V!</text>')

    # -------------------------------------------------------------------------
    # CLEAN NON-CROSSING THICK COLORED WIRES
    # -------------------------------------------------------------------------
    # 12V Red bus: J1 -> Buck #1 IN+, Buck #2 IN+, and routed along top corridor y=184 -> TMC2209 VMOT!
    _beg_wire(svg, [(194, 276), (224, 276), (224, 464), (252, 464)], "#DC2626", 5.2)
    _beg_wire(svg, [(224, 274), (252, 274)], "#DC2626", 5.2)
    _beg_wire(svg, [(224, 274), (224, 184), (1180, 184), (1180, 282), (1144, 282)], "#DC2626", 5.2)
    _beg_dot(svg, 224, 274, "#DC2626")

    # 6.0V Orange bus: Buck #1 OUT -> routed cleanly down x=474 -> y=686 -> Servo Red (y=636)
    _beg_wire(svg, [(446, 274), (474, 274), (474, 686), (886, 686), (886, 636), (920, 636)], "#EA580C", 5.0)
    # Branch from 6.0V Orange bus cleanly to C1 card right edge!
    _beg_wire(svg, [(474, 686), (446, 686)], "#EA580C", 4.4)
    _beg_dot(svg, 474, 686, "#EA580C")

    # 5.0V Red bus: Buck #2 OUT -> ESP32 VIN (y=366)
    _beg_wire(svg, [(446, 464), (496, 464), (496, 366), (532, 366)], "#DC2626", 5.0)

    # 3.3V VIO Purple wire: ESP32 3V3 (left y=416) -> over top of ESP32 at y=202 -> down x=826 -> TMC2209 VIO+MS1/2!
    _beg_wire(svg, [(532, 416), (512, 416), (512, 202), (826, 202), (826, 404), (920, 404)], "#7C3AED", 4.8)

    # Black GND lines straight into Wago Hub at y=556 (ZERO card crossings!)
    _beg_wire(svg, [(194, 300), (208, 300), (208, 556)], "#0F172A", 5.0)
    _beg_wire(svg, [(252, 306), (236, 306), (236, 556)], "#0F172A", 4.2)
    _beg_wire(svg, [(252, 494), (236, 494)], "#0F172A", 4.2)
    _beg_dot(svg, 236, 494, "#0F172A")
    _beg_wire(svg, [(532, 598), (446, 598)], "#0F172A", 4.8)
    _beg_wire(svg, [(240, 628), (240, 656)], "#0F172A", 4.2)

    # TMC2209 GND_M + logic GND + Servo Brown GND + Start Button GND -> Wago Hub
    _beg_wire(svg, [(1144, 314), (1198, 314), (1198, 492), (904, 492)], "#0F172A", 4.2)
    _beg_wire(svg, [(920, 444), (904, 444), (904, 492)], "#0F172A", 4.2)
    _beg_dot(svg, 904, 492, "#0F172A")
    _beg_wire(svg, [(904, 492), (904, 662), (920, 662)], "#0F172A", 4.2)
    _beg_dot(svg, 904, 662, "#0F172A")
    _beg_wire(svg, [(904, 662), (904, 718), (496, 718), (496, 598)], "#0F172A", 4.4)
    _beg_dot(svg, 496, 598, "#0F172A")
    _beg_wire(svg, [(904, 718), (1384, 718), (1384, 676)], "#0F172A", 4.2)
    _beg_dot(svg, 904, 718, "#0F172A")

    # ESP32 -> TMC2209 signal wires (clean parallel staircase in x=852..896)
    _beg_wire(svg, [esp["R:GPIO 26 · STEP"], (856, 366), (856, 290), tmc_l["STEP"]], "#2563EB", 4.2)
    _beg_wire(svg, [esp["R:GPIO 25 · DIR"], (872, 408), (872, 326), tmc_l["DIR"]], "#16A34A", 4.2)
    _beg_wire(svg, [esp["R:GPIO 23 · EN"], (888, 450), (888, 362), tmc_l["EN"]], "#0284C7", 4.2)

    # TMC2209 -> NEMA 17 4-wire cable
    _beg_wire(svg, [(1144, 356), (1256, 356)], "#1E40AF", 4.6)
    _beg_wire(svg, [(1144, 396), (1256, 396)], "#15803D", 4.6)

    # ESP32 GPIO 18 -> Servo Orange Signal
    _beg_wire(svg, [esp["R:GPIO 18 · SERVO"], (856, 506), (856, 608), (920, 608)], "#9333EA", 4.4)

    # ESP32 GPIO 27 -> Start Button (routed cleanly at y=704 -> Button bottom!)
    _beg_wire(svg, [esp["R:GPIO 27 · BTN"], (832, 556), (832, 704), (1334, 704), (1334, 676)], "#0EA5B7", 4.6)

    _beg_footer_legend(svg, [
        ("#DC2626", "+12V / +5.0V Power"),
        ("#EA580C", "+6.0V Servo Power"),
        ("#0F172A", "GND (Common Black)"),
        ("#7C3AED", "3.3V VIO (NOT 5V!)"),
        ("#2563EB", "Stepper Signals"),
        ("#9333EA", "Servo PWM (IO 18)"),
        ("#0EA5B7", "Start Button (IO 27)"),
    ])
    return svg.render()


def build_beginner_standard() -> str:
    svg = SvgCanvas(1600, 1067, bg="#F8FAFC")
    _beg_defs(svg)
    _beg_header(
        svg,
        title="Beginner Visual Wiring Guide — Standard Build (28BYJ-48 + ULN2003)",
        subtitle="Budget-friendly 6.0V build — follow Steps 1 → 6 in order, match the wire colors & pin labels!",
        badge="AUTORIG v0.2 · STANDARD",
    )

    banners = [
        (28, 520, "#FEF2F2", "#DC2626", "#991B1B",
         "⚠ STEP 2 FIRST: SET BUCK TO 5.00V WITH MULTIMETER!",
         "Dial MP1584EN buck to 5.00V BEFORE wiring! Never plug USB + VIN together."),
        (564, 496, "#FFF7ED", "#EA580C", "#9A3412",
         "⚡ SERVO GETS 6.0V DIRECT + 2200µF ≥16V CAP!",
         "DS3225/DS3235 gets 6.0V + 2200µF 25V (≥16V) cap on 6V rail ONLY."),
        (1076, 496, "#F1F5F9", "#0F172A", "#0F172A",
         "⚫ CONNECT ALL BLACK GROUNDS TOGETHER!",
         "6V (−), Buck GND, Cap (−), ESP32, ULN2003, Servo & Button share GND."),
    ]
    for bx, bw, bg, bd, fg, h1, h2 in banners:
        svg.add(f'<rect x="{bx}" y="102" width="{bw}" height="62" rx="10" fill="{bg}" stroke="{bd}" stroke-width="2.2"/>')
        svg.add(f'<text x="{bx + 16}" y="128" font-size="13.5" font-weight="900" fill="{fg}">{esc(h1)}</text>')
        svg.add(f'<text x="{bx + 16}" y="150" font-size="11.8" font-weight="600" fill="#334155">{esc(h2)}</text>')

    # -------------------------------------------------------------------------
    # COLUMN 1: 6.0V 5A POWER + MP1584EN 5.0V BUCK + C1 2200uF CAP + GND HUB
    # -------------------------------------------------------------------------
    svg.add('<g filter="url(#cardShadow)"><rect x="34" y="214" width="166" height="110" rx="12" fill="#0F172A" stroke="#334155" stroke-width="2"/></g>')
    svg.add('<text x="117" y="244" text-anchor="middle" font-size="14" font-weight="900" fill="#F8FAFC">6.0V 5A Power</text>')
    svg.add('<text x="117" y="262" text-anchor="middle" font-size="11" fill="#94A3B8">DC-022 Jack (Ø11.6mm)</text>')
    _beg_pin_chip(svg, 190, 282, "+6.0V Org", "#EA580C", align="right", w=86)
    _beg_pin_chip(svg, 190, 308, "GND Blk", "#334155", align="right", w=86)
    _beg_step_badge(svg, 42, 214, "1", "#EA580C")

    # MP1584EN 5.0V 2A Mini Buck
    svg.add('<g filter="url(#cardShadow)"><rect x="256" y="344" width="194" height="132" rx="12" fill="#0F766E" stroke="#115E59" stroke-width="2"/></g>')
    svg.add('<text x="353" y="370" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">MP1584EN 5V Buck</text>')
    svg.add('<text x="353" y="388" text-anchor="middle" font-size="11.5" font-weight="800" fill="#FEF08A">DIAL TO 5.00V FIRST!</text>')
    svg.add('<circle cx="353" cy="414" r="7" fill="#EAB308" stroke="#854D0E" stroke-width="1.5"/>')
    svg.add('<line x1="349" y1="414" x2="357" y2="414" stroke="#854D0E" stroke-width="2"/>')
    _beg_pin_chip(svg, 264, 424, "IN+", "#EA580C", align="left", w=46)
    _beg_pin_chip(svg, 264, 456, "IN−", "#0F172A", align="left", w=46)
    _beg_pin_chip(svg, 442, 424, "5.0V", "#DC2626", align="right", w=54)
    _beg_pin_chip(svg, 442, 456, "GND", "#0F172A", align="right", w=54)
    _beg_step_badge(svg, 264, 344, "2", "#DC2626")

    # Common Ground Hub (placed directly below MP1584EN Buck so black GND wires drop straight in with ZERO crossings!)
    svg.add('<g filter="url(#cardShadow)"><rect x="34" y="546" width="416" height="74" rx="12" fill="#1E293B" stroke="#0F172A" stroke-width="2.2"/></g>')
    svg.add('<text x="242" y="576" text-anchor="middle" font-size="14" font-weight="900" fill="#FFFFFF">COMMON BLACK GROUND HUB (Wago 5-Way Nut)</text>')
    svg.add('<text x="242" y="600" text-anchor="middle" font-size="11.5" fill="#CBD5E1">6V (−) + Buck GND + Cap (−) + ESP32 + ULN2003 + Servo + Button</text>')

    # C1 2200uF >=16V (25V pref) Cap Card cleanly BELOW Ground Hub (zero wires crossing text!)
    svg.add('<rect x="34" y="652" width="416" height="92" rx="12" fill="#FFFFFF" stroke="#EA580C" stroke-width="2.0"/>')
    _beg_cap_visual(svg, 50, 666, "2200µF 25V Bulk Cap (C1 · ≥16V)", "Wire across +6.0V (+) & Black GND (−) ONLY!")
    svg.add('<text x="96" y="734" font-size="10.2" font-weight="700" fill="#0F172A">Absorbs servo startup spikes so ESP32 never reboots!</text>')

    # -------------------------------------------------------------------------
    # COLUMN 2: ESP32 DevKitC (x=532..796, y=224..668)
    # -------------------------------------------------------------------------
    esp = _beg_esp32_board(svg, 532, 224, is_pro=False)
    _beg_step_badge(svg, 542, 224, "3", "#16A34A")

    # -------------------------------------------------------------------------
    # COLUMN 3: ULN2003 + 28BYJ-48 (Top-Right) & Servo + Start Button (Middle-Right)
    # -------------------------------------------------------------------------
    svg.add('<g filter="url(#cardShadow)"><rect x="920" y="206" width="234" height="266" rx="12" fill="#15803D" stroke="#14532D" stroke-width="2.2"/></g>')
    svg.add('<text x="1037" y="232" text-anchor="middle" font-size="14.5" font-weight="900" fill="#FFFFFF">ULN2003 Driver Board</text>')
    svg.add('<text x="1037" y="250" text-anchor="middle" font-size="10.5" font-weight="700" fill="#BBF7D0">Keep 5V Jumper ON! (Feed 5.0V)</text>')
    # ULN2003 black DIP chip + 4 red indicator LEDs
    svg.add('<rect x="1014" y="274" width="46" height="86" rx="4" fill="#0F172A" stroke="#334155" stroke-width="1.4"/>')
    for ly in (286, 306, 326, 346):
        svg.add(f'<circle cx="1078" cy="{ly}" r="4.5" fill="#EF4444" stroke="#7F1D1D" stroke-width="1"/>')
    # White 5-pin JST socket on right
    svg.add('<rect x="1100" y="280" width="44" height="104" rx="5" fill="#F8FAFC" stroke="#94A3B8" stroke-width="1.6"/>')
    svg.add('<text x="1122" y="336" text-anchor="middle" font-size="10.5" font-weight="900" fill="#0F172A" transform="rotate(-90 1122 336)">5-PIN PLUG</text>')
    _beg_step_badge(svg, 930, 206, "4", "#2563EB")

    uln_l = {
        "IN1": (920, 282),
        "IN2": (920, 316),
        "IN3": (920, 350),
        "IN4": (920, 384),
        "5V":  (920, 420),
        "GND": (920, 452),
    }
    _beg_pin_chip(svg, 926, 282, "IN1", "#2563EB", align="left", w=54)
    _beg_pin_chip(svg, 926, 316, "IN2", "#16A34A", align="left", w=54)
    _beg_pin_chip(svg, 926, 350, "IN3", "#0284C7", align="left", w=54)
    _beg_pin_chip(svg, 926, 384, "IN4", "#CA8A04", align="left", w=54)
    _beg_pin_chip(svg, 926, 420, "+5V", "#DC2626", align="left", w=54)
    _beg_pin_chip(svg, 926, 452, "GND", "#0F172A", align="left", w=54)

    # 28BYJ-48 Motor visual
    svg.add('<g filter="url(#cardShadow)"><rect x="1256" y="236" width="310" height="196" rx="14" fill="#334155" stroke="#0F172A" stroke-width="2.2"/></g>')
    svg.add('<circle cx="1334" cy="334" r="46" fill="#CBD5E1" stroke="#475569" stroke-width="2.2"/>')
    svg.add('<circle cx="1334" cy="318" r="12" fill="#EAB308" stroke="#854D0E" stroke-width="2"/>')
    svg.add('<rect x="1312" y="376" width="44" height="22" rx="4" fill="#2563EB"/>')
    svg.add('<text x="1474" y="294" text-anchor="middle" font-size="16" font-weight="900" fill="#FFFFFF">28BYJ-48 (5V)</text>')
    svg.add('<text x="1474" y="316" text-anchor="middle" font-size="11.5" fill="#CBD5E1">Geared Turntable Stepper</text>')
    svg.add('<text x="1474" y="348" text-anchor="middle" font-size="11.5" font-weight="800" fill="#86EFAC">Snap white 5-pin plug</text>')
    svg.add('<text x="1474" y="366" text-anchor="middle" font-size="11.5" font-weight="800" fill="#86EFAC">straight into ULN2003!</text>')
    svg.add('<text x="1474" y="396" text-anchor="middle" font-size="10.2" fill="#94A3B8">No polarity guessing — keyed plug</text>')

    # DS3235 / DS3225 Servo (Step 5)
    svg.add('<g filter="url(#cardShadow)"><rect x="920" y="514" width="316" height="162" rx="12" fill="#0F172A" stroke="#334155" stroke-width="2.2"/></g>')
    svg.add('<rect x="932" y="556" width="292" height="32" rx="4" fill="#1D4ED8"/>')
    svg.add('<text x="1078" y="542" text-anchor="middle" font-size="14.5" font-weight="900" fill="#FFFFFF">DS3225 / DS3218 Elevation Servo</text>')
    svg.add('<text x="1078" y="577" text-anchor="middle" font-size="11.5" font-weight="800" fill="#DBEAFE">270° Digital · Direct 6.0V Rail</text>')
    _beg_pin_chip(svg, 928, 608, "Orange → GPIO 18", "#9333EA", align="left", w=138)
    _beg_pin_chip(svg, 928, 636, "Red → 6.0V Power", "#EA580C", align="left", w=138)
    _beg_pin_chip(svg, 928, 662, "Brown → Black GND", "#334155", align="left", w=138)
    _beg_step_badge(svg, 930, 514, "5", "#9333EA")

    # Physical Start Scan Button (Step 6)
    svg.add('<g filter="url(#cardShadow)"><rect x="1266" y="514" width="300" height="162" rx="12" fill="#ECFEFF" stroke="#0EA5B7" stroke-width="2.4"/></g>')
    svg.add('<circle cx="1334" cy="592" r="34" fill="#CBD5E1" stroke="#475569" stroke-width="2.5"/>')
    svg.add('<circle cx="1334" cy="592" r="24" fill="#0EA5B7" stroke="#0E7490" stroke-width="2"/>')
    svg.add('<text x="1334" y="596" text-anchor="middle" font-size="10.5" font-weight="900" fill="#FFFFFF">START</text>')
    svg.add('<text x="1464" y="544" text-anchor="middle" font-size="14" font-weight="900" fill="#0F172A">Ø12mm Start Button</text>')
    svg.add('<text x="1464" y="564" text-anchor="middle" font-size="11" fill="#0E7490">Snaps into Pod Lid Bezel</text>')
    svg.add('<text x="1384" y="594" font-size="11.5" font-weight="800" fill="#0E7490">Pin 1 → ESP32 GPIO 27</text>')
    svg.add('<text x="1384" y="615" font-size="11.5" font-weight="800" fill="#0F172A">Pin 2 → Black GND</text>')
    svg.add('<text x="1384" y="640" font-size="10.2" fill="#334155">Short tap: Start 360° Scan</text>')
    svg.add('<text x="1384" y="657" font-size="10.2" fill="#334155">Hold 1.5s: Abort &amp; Home</text>')
    _beg_step_badge(svg, 1276, 514, "6", "#0EA5B7")

    # Optional 4-LED Card
    svg.add('<rect x="532" y="732" width="1034" height="238" rx="14" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1.8" stroke-dasharray="8,5"/>')
    svg.add('<text x="556" y="764" font-size="15" font-weight="900" fill="#0369A1">OPTIONAL ADD-ON: 4-LED Photometric Stereo Halo (Same wiring as Silent Pro!)</text>')
    svg.add('<text x="556" y="788" font-size="11.8" fill="#334155">5mm LEDs use 2N2222A + 1kΩ/100Ω on 5V (for 1W LEDs use AO3400/IRLB8721 + 100kΩ gate pull-downs + separate 5V rail; LEDs boot OFF):</text>')
    led_cards = [
        ("Top LED", "GPIO 16", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
        ("Right LED", "GPIO 17", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
        ("Bottom LED", "GPIO 19", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
        ("Left LED", "GPIO 21", "1kΩ → 2N2222A Base", "100Ω → +5.0V"),
    ]
    for idx, (nm, gp, s1, s2) in enumerate(led_cards):
        lx = 556 + idx * 250
        svg.add(f'<rect x="{lx}" y="806" width="234" height="106" rx="10" fill="#F0F9FF" stroke="#38BDF8" stroke-width="1.5"/>')
        svg.add(f'<text x="{lx + 14}" y="830" font-size="13" font-weight="900" fill="#0F172A">{nm}</text>')
        svg.add(f'<text x="{lx + 220}" y="830" text-anchor="end" font-size="12" font-weight="800" fill="#0284C7">{gp}</text>')
        svg.add(f'<text x="{lx + 14}" y="856" font-size="11.2" fill="#334155">• {s1}</text>')
        svg.add(f'<text x="{lx + 14}" y="876" font-size="11.2" fill="#334155">• {s2}</text>')
        svg.add(f'<text x="{lx + 14}" y="896" font-size="11.2" fill="#334155">• Emitter → Black GND</text>')
    svg.add('<text x="556" y="944" font-size="11.5" font-weight="700" fill="#0F766E">✓ First-Boot Wi-Fi Tip: Join WPA2 "OrbitScan-Rig-Setup" (password on Serial), open 192.168.4.1; hold GPIO 27 ≥2s at boot to re-enter!</text>')

    # -------------------------------------------------------------------------
    # CLEAN NON-CROSSING THICK COLORED WIRES
    # -------------------------------------------------------------------------
    # 6.0V Orange rail: J1 -> Buck IN+ AND down x=474 -> y=686 -> Servo Red
    _beg_wire(svg, [(200, 282), (232, 282), (232, 424), (256, 424)], "#EA580C", 5.2)
    _beg_wire(svg, [(232, 282), (474, 282), (474, 686), (886, 686), (886, 636), (920, 636)], "#EA580C", 5.2)
    _beg_dot(svg, 232, 282, "#EA580C")
    _beg_wire(svg, [(474, 686), (450, 686)], "#EA580C", 4.4)
    _beg_dot(svg, 474, 686, "#EA580C")

    # 5.0V Red rail: Buck OUT (y=424) -> ESP32 VIN (y=366) AND routed over top y=194 -> ULN2003 +5V (y=420)
    _beg_wire(svg, [(450, 424), (498, 424), (498, 366), (532, 366)], "#DC2626", 5.0)
    _beg_wire(svg, [(498, 366), (498, 194), (826, 194), (826, 420), (920, 420)], "#DC2626", 5.0)
    _beg_dot(svg, 498, 366, "#DC2626")

    # Black GND lines straight into Common Ground Hub at y=546 (ZERO card crossings!)
    _beg_wire(svg, [(200, 308), (214, 308), (214, 546)], "#0F172A", 5.0)
    _beg_wire(svg, [(256, 456), (236, 456), (236, 546)], "#0F172A", 4.2)
    _beg_wire(svg, [(532, 598), (450, 598)], "#0F172A", 4.8)
    _beg_wire(svg, [(242, 620), (242, 652)], "#0F172A", 4.2)

    # ESP32 -> ULN2003 4 signal wires (clean parallel staircase)
    _beg_wire(svg, [esp["R:GPIO 26 · IN1"], (856, 360), (856, 282), uln_l["IN1"]], "#2563EB", 4.2)
    _beg_wire(svg, [esp["R:GPIO 25 · IN2"], (870, 398), (870, 316), uln_l["IN2"]], "#16A34A", 4.2)
    _beg_wire(svg, [esp["R:GPIO 33 · IN3"], (884, 436), (884, 350), uln_l["IN3"]], "#0284C7", 4.2)
    _beg_wire(svg, [esp["R:GPIO 32 · IN4"], (898, 474), (898, 384), uln_l["IN4"]], "#CA8A04", 4.2)

    # ULN2003 5-pin plug -> 28BYJ-48 harness
    for idx, col in enumerate(("#DC2626", "#2563EB", "#EC4899", "#EAB308", "#EA580C")):
        wy = 304 + idx * 14
        _beg_wire(svg, [(1154, wy), (1256, wy)], col, 3.6)

    # ESP32 GPIO 18 -> Servo Orange
    _beg_wire(svg, [esp["R:GPIO 18 · SERVO"], (856, 526), (856, 608), (920, 608)], "#9333EA", 4.4)

    # ESP32 GPIO 27 -> Start Button
    _beg_wire(svg, [esp["R:GPIO 27 · BTN"], (832, 570), (832, 706), (1334, 706), (1334, 676)], "#0EA5B7", 4.6)

    _beg_footer_legend(svg, [
        ("#EA580C", "+6.0V Servo Power"),
        ("#DC2626", "+5.0V Logic Power"),
        ("#0F172A", "GND (Common Black)"),
        ("#2563EB", "IN1–IN4 (IO 26/25/33/32)"),
        ("#9333EA", "Servo PWM (IO 18)"),
        ("#0EA5B7", "Start Button (IO 27)"),
    ])
    return svg.render()


def _beg_esp32_board_xl(svg: SvgCanvas, x: float, y: float) -> dict:
    """Visual ESP32-WROOM-32 illustration sized for AutoRig XL dual-TMC2209 + home switch."""
    w, h = 266, 566
    svg.add('<g filter="url(#cardShadow)">')
    svg.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="#1E293B" stroke="#0F172A" stroke-width="2.5"/>')
    svg.add('</g>')
    svg.add(f'<rect x="{x + 55}" y="{y + 18}" width="156" height="76" rx="6" fill="#CBD5E1" stroke="#64748B" stroke-width="1.5"/>')
    svg.add(f'<text x="{x + 133}" y="{y + 51}" text-anchor="middle" font-size="12.5" font-weight="900" fill="#1E293B">ESP32-WROOM-32</text>')
    svg.add(f'<text x="{x + 133}" y="{y + 69}" text-anchor="middle" font-size="10" font-weight="700" fill="#475569">AutoRig XL Dual-Stepper</text>')
    svg.add(f'<rect x="{x + 103}" y="{y + h - 22}" width="60" height="24" rx="5" fill="#94A3B8" stroke="#475569" stroke-width="1.5"/>')
    svg.add(f'<text x="{x + 133}" y="{y + h - 6}" text-anchor="middle" font-size="9.5" font-weight="800" fill="#0F172A">USB-C</text>')

    pins = {}
    left_spec = [
        ("VIN (5V)", "#DC2626", 136),
        ("GND", "#0F172A", 180),
        ("3V3 (VIO)", "#7C3AED", 232),
    ]
    for lbl, col, py_off in left_spec:
        py = y + py_off
        svg.add(f'<circle cx="{x + 10}" cy="{py}" r="5" fill="#FACC15" stroke="#0F172A" stroke-width="1.5"/>')
        _beg_pin_chip(svg, x + 22, py, lbl, col, "#FFFFFF", align="left", w=82)
        pins[f"L:{lbl}"] = (x, py)

    right_spec = [
        ("IO 26 · TT STEP", "#2563EB", 122),
        ("IO 25 · TT DIR", "#16A34A", 162),
        ("IO 23 · TT EN", "#0284C7", 202),
        ("IO 18 · EL STEP", "#4F46E5", 254),
        ("IO 22 · EL DIR", "#9333EA", 294),
        ("IO 13 · EL EN", "#6366F1", 334),
        ("IO 14 · HOME SW", "#D97706", 392),
        ("IO 27 · BTN", "#0EA5B7", 442),
        ("IO 16/17/19/21", "#64748B", 498),
    ]
    for lbl, col, py_off in right_spec:
        py = y + py_off
        svg.add(f'<circle cx="{x + w - 10}" cy="{py}" r="5" fill="#FACC15" stroke="#0F172A" stroke-width="1.5"/>')
        _beg_pin_chip(svg, x + w - 22, py, lbl, col, "#FFFFFF", align="right", w=122)
        pins[f"R:{lbl}"] = (x + w, py)

    return pins


def build_beginner_xl_dual_stepper() -> str:
    svg = SvgCanvas(1600, 1067, bg="#F8FAFC")
    _beg_defs(svg)
    _beg_header(
        svg,
        title="Beginner Visual Wiring Guide — AutoRig XL Dual-Stepper (2× TMC2209)",
        subtitle="NO 6V buck, NO hobby servo! Follow Steps 1 → 6 in order — match wire colors & pin labels!",
        badge="AUTORIG XL · DUAL NEMA 17",
    )

    # 3 Giant Safety Banners across the top (y=102..164)
    banners = [
        (28, 520, "#FEF2F2", "#DC2626", "#991B1B",
         "⚠ STEP 2 FIRST: DIAL 5V BUCK & BOTH VREFS BEFORE LOAD!",
         "Set MP1584=5.00V, TMC #1 Vref≈0.9V, TMC #2 Vref≈1.4V BEFORE 12V!"),
        (564, 496, "#F5F3FF", "#7C3AED", "#5B21B6",
         "⚡ CRITICAL: VIO + MS1 + MS2 → 3V3 ON BOTH TMC2209s!",
         "Never feed 5V to VIO! Add R1 & R2 10kΩ EN pull-ups to 3V3."),
        (1076, 496, "#F1F5F9", "#0F172A", "#0F172A",
         "⚫ ONE COMMON BLACK GROUND · ZERO SERVO / 6V RAIL!",
         "Never plug USB + VIN together. Never unplug motors with 12V ON!"),
    ]
    for bx, bw, bg, bd, fg, h1, h2 in banners:
        svg.add(f'<rect x="{bx}" y="102" width="{bw}" height="62" rx="10" fill="{bg}" stroke="{bd}" stroke-width="2.2"/>')
        svg.add(f'<text x="{bx + 16}" y="128" font-size="13.2" font-weight="900" fill="{fg}">{esc(h1)}</text>')
        svg.add(f'<text x="{bx + 16}" y="150" font-size="11.5" font-weight="600" fill="#334155">{esc(h2)}</text>')

    # -------------------------------------------------------------------------
    # COLUMN 1: 12V 5A PSU + SINGLE 5V BUCK + C1 470uF + STAR GND + VREF GUIDE
    # -------------------------------------------------------------------------
    # Step 1: 12V 5A (60W) Power Supply
    svg.add('<g filter="url(#cardShadow)"><rect x="30" y="206" width="156" height="106" rx="12" fill="#0F172A" stroke="#334155" stroke-width="2"/></g>')
    svg.add('<text x="108" y="236" text-anchor="middle" font-size="13.8" font-weight="900" fill="#F8FAFC">12V 5A (60W)</text>')
    svg.add('<text x="108" y="254" text-anchor="middle" font-size="10.8" fill="#94A3B8">DC-022 Jack (Ø11.6mm)</text>')
    _beg_pin_chip(svg, 178, 274, "+12V Red", "#DC2626", align="right", w=82)
    _beg_pin_chip(svg, 178, 300, "GND Blk", "#334155", align="right", w=82)
    _beg_step_badge(svg, 38, 206, "1", "#DC2626")

    # Step 2: Single MP1584EN 5.0V Buck Converter
    svg.add('<g filter="url(#cardShadow)"><rect x="236" y="206" width="194" height="126" rx="12" fill="#0F766E" stroke="#115E59" stroke-width="2"/></g>')
    svg.add('<text x="333" y="232" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">MP1584EN 5V Buck</text>')
    svg.add('<text x="333" y="250" text-anchor="middle" font-size="11.3" font-weight="800" fill="#FEF08A">DIAL TO 5.00V FIRST!</text>')
    svg.add('<circle cx="333" cy="274" r="7" fill="#EAB308" stroke="#854D0E" stroke-width="1.5"/>')
    svg.add('<line x1="329" y1="274" x2="337" y2="274" stroke="#854D0E" stroke-width="2"/>')
    _beg_pin_chip(svg, 244, 280, "IN+", "#DC2626", align="left", w=46)
    _beg_pin_chip(svg, 244, 312, "IN−", "#0F172A", align="left", w=46)
    _beg_pin_chip(svg, 422, 280, "5.0V", "#DC2626", align="right", w=54)
    _beg_pin_chip(svg, 422, 312, "GND", "#0F172A", align="right", w=54)
    _beg_step_badge(svg, 244, 206, "2", "#0F766E")

    # Common Black Ground Hub placed DIRECTLY below Power & 5V Buck (ZERO card crossings!)
    svg.add('<g filter="url(#cardShadow)"><rect x="30" y="352" width="400" height="72" rx="12" fill="#1E293B" stroke="#0F172A" stroke-width="2.2"/></g>')
    svg.add('<text x="230" y="380" text-anchor="middle" font-size="13.8" font-weight="900" fill="#FFFFFF">COMMON BLACK GROUND HUB (Wago Nut)</text>')
    svg.add('<text x="230" y="404" text-anchor="middle" font-size="11" fill="#CBD5E1">12V (−) + 5V Buck + C1 + ESP32 + TMC #1 &amp; #2 + SW1/SW2</text>')

    # C1 470uF 16V 5V Filter Cap Card cleanly BELOW Ground Hub (ZERO wires over text!)
    svg.add('<rect x="30" y="442" width="400" height="86" rx="12" fill="#FFFFFF" stroke="#DC2626" stroke-width="2.0"/>')
    _beg_cap_visual(svg, 46, 455, "470µF 16V 5V Filter Cap (C1)", "Wire across MP1584 5.0V (+) & GND (−)")

    # Multimeter Vref & XL Quick Calibration Card (y=548..798)
    svg.add('<rect x="30" y="548" width="400" height="250" rx="12" fill="#FFFFFF" stroke="#4F46E5" stroke-width="2.0"/>')
    svg.add('<rect x="30" y="548" width="400" height="36" rx="10" fill="#312E81"/>')
    svg.add('<text x="230" y="571" text-anchor="middle" font-size="13" font-weight="900" fill="#FFFFFF">MULTIMETER VREF QUICK GUIDE (Rsense = 0.11Ω)</text>')
    vref_lines = [
        ("Formula (BTT V1.3/v1.2):", "Irms ≈ Vref / 1.414 ≈ Vref × 0.71 (probe pot vs GND)", "#0F172A"),
        ("TMC2209 #1 (Turntable):", "0.85–1.00 V (Ender 3 42-34: 0.80–0.90 V; ohm coils!)", "#1D4ED8"),
        ("TMC2209 #2 (MG20 Elev):", "17HS19: 1.35–1.45 V · 17HS15: 1.30–1.35 V", "#4338CA"),
        ("TMC #2 PDN_UART → 3V3:", "REQUIRED! Keeps arm holding torque between photos.", "#B91C1C"),
        ("NO 6V Rail / NO Servo:", "ZERO 6V buck, ZERO DS3235, ZERO 2200µF cap!", "#B91C1C"),
        ("Safe Bring-Up Order:", "1) 5.00V Buck  2) USB Flash  3) Vrefs  4) Plug Coils", "#334155"),
    ]
    for idx, (k, v, col) in enumerate(vref_lines):
        vy = 608 + idx * 31
        svg.add(f'<text x="46" y="{vy}" font-size="11.2" font-weight="800" fill="{col}">{esc(k)}</text>')
        svg.add(f'<text x="46" y="{vy + 14}" font-size="10.4" fill="#475569">{esc(v)}</text>')

    # -------------------------------------------------------------------------
    # COLUMN 2: ESP32-WROOM-32 DevKitC (x=496..762, y=210..776)
    # -------------------------------------------------------------------------
    esp = _beg_esp32_board_xl(svg, 496, 210)
    _beg_step_badge(svg, 506, 210, "3", "#7C3AED")

    # -------------------------------------------------------------------------
    # COLUMN 3: TMC2209 #1 (TOP), TMC2209 #2 (MIDDLE), KW11-3Z + START BTN (LOWER)
    # -------------------------------------------------------------------------
    # Step 4: TMC2209 #1 (Turntable) + C2 + 1.8° NEMA 17
    svg.add('<g filter="url(#cardShadow)"><rect x="894" y="198" width="214" height="214" rx="12" fill="#581C87" stroke="#3B0764" stroke-width="2.2"/></g>')
    svg.add('<text x="1001" y="220" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">TMC2209 #1 (Turntable)</text>')
    svg.add('<text x="1001" y="236" text-anchor="middle" font-size="10" font-weight="700" fill="#E9D5FF">1/16 Mode · Vref 0.85–1.0V</text>')
    # Blue heatsink
    svg.add('<rect x="980" y="246" width="44" height="40" rx="4" fill="#0EA5E9" stroke="#0369A1" stroke-width="1.4"/>')
    for hx in range(987, 1020, 8):
        svg.add(f'<line x1="{hx}" y1="248" x2="{hx}" y2="284" stroke="#E0F2FE" stroke-width="1.8"/>')
    _beg_step_badge(svg, 904, 198, "4", "#2563EB")

    tmc1_l = {"STEP": (894, 266), "DIR": (894, 296), "EN": (894, 326), "VIO": (894, 356), "GND": (894, 388)}
    _beg_pin_chip(svg, 900, 266, "STEP", "#2563EB", align="left", w=58)
    _beg_pin_chip(svg, 900, 296, "DIR", "#16A34A", align="left", w=58)
    _beg_pin_chip(svg, 900, 326, "EN+R1 10k", "#0284C7", align="left", w=78)
    _beg_pin_chip(svg, 900, 356, "VIO+MS1/2", "#7C3AED", align="left", w=78)
    _beg_pin_chip(svg, 900, 388, "GND", "#0F172A", align="left", w=58)
    _beg_pin_chip(svg, 1102, 264, "VMOT 12V", "#DC2626", align="right", w=70)
    _beg_pin_chip(svg, 1102, 296, "GND_M", "#0F172A", align="right", w=60)
    _beg_pin_chip(svg, 1102, 334, "1B/1A", "#1E40AF", align="right", w=58)
    _beg_pin_chip(svg, 1102, 368, "2A/2B", "#15803D", align="right", w=58)

    # C2 100uF 25V badge
    svg.add('<rect x="1188" y="198" width="382" height="68" rx="10" fill="#FFFFFF" stroke="#DC2626" stroke-width="1.8"/>')
    svg.add('<rect x="1202" y="208" width="30" height="48" rx="5" fill="#1E293B" stroke="#0F172A" stroke-width="1.6"/>')
    svg.add('<rect x="1220" y="210" width="9" height="44" rx="2" fill="#E2E8F0"/>')
    svg.add('<text x="1211" y="237" text-anchor="middle" font-size="13" font-weight="900" fill="#F87171">+</text>')
    svg.add('<text x="1224.5" y="237" text-anchor="middle" font-size="13" font-weight="900" fill="#0F172A">−</text>')
    svg.add('<text x="1244" y="226" font-size="11.5" font-weight="900" fill="#0F172A">C2: 100µF 25V Cap (TMC #1 VMOT)</text>')
    svg.add('<text x="1244" y="244" font-size="10.2" fill="#475569">Right across VMOT (+) &amp; GND_M (−) · White stripe = GND</text>')

    # M1 Turntable NEMA 17
    svg.add('<g filter="url(#cardShadow)"><rect x="1216" y="278" width="354" height="134" rx="14" fill="#1E293B" stroke="#0F172A" stroke-width="2.2"/></g>')
    svg.add('<circle cx="1282" cy="345" r="40" fill="#94A3B8" stroke="#475569" stroke-width="2"/>')
    svg.add('<circle cx="1282" cy="345" r="12" fill="#E2E8F0" stroke="#0F172A" stroke-width="2"/>')
    svg.add('<text x="1444" y="310" text-anchor="middle" font-size="14.5" font-weight="900" fill="#FFFFFF">M1: 1.8° NEMA 17 Turntable</text>')
    svg.add('<text x="1444" y="330" text-anchor="middle" font-size="11" fill="#94A3B8">200 Steps/Rev · Vref ≈ 0.85–1.0V</text>')
    svg.add('<text x="1444" y="355" text-anchor="middle" font-size="10.8" font-weight="700" fill="#60A5FA">Coil A → 1A/1B  ·  Coil B → 2A/2B</text>')
    svg.add('<text x="1444" y="376" text-anchor="middle" font-size="10.2" font-weight="700" fill="#86EFAC">~0.6–0.7A RMS · Silent StealthChop2</text>')
    svg.add('<text x="1444" y="396" text-anchor="middle" font-size="9.8" font-weight="700" fill="#FCA5A5">Never unplug coils with 12V ON!</text>')

    # Step 5: TMC2209 #2 (Elevation) + C3 + Planetary MG20 NEMA 17
    svg.add('<g filter="url(#cardShadow)"><rect x="894" y="430" width="214" height="214" rx="12" fill="#3730A3" stroke="#1E1B4B" stroke-width="2.2"/></g>')
    svg.add('<text x="1001" y="452" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">TMC2209 #2 (Elevation)</text>')
    svg.add('<text x="1001" y="468" text-anchor="middle" font-size="10" font-weight="700" fill="#C7D2FE">V1.3/v1.2 · 1.30–1.45V + PDN</text>')
    svg.add('<rect x="980" y="478" width="44" height="40" rx="4" fill="#38BDF8" stroke="#0369A1" stroke-width="1.4"/>')
    for hx in range(987, 1020, 8):
        svg.add(f'<line x1="{hx}" y1="480" x2="{hx}" y2="516" stroke="#E0F2FE" stroke-width="1.8"/>')
    _beg_step_badge(svg, 904, 430, "5", "#4F46E5")

    tmc2_l = {"STEP": (894, 498), "DIR": (894, 528), "EN": (894, 558), "VIO": (894, 588), "GND": (894, 620)}
    _beg_pin_chip(svg, 900, 498, "STEP", "#4F46E5", align="left", w=58)
    _beg_pin_chip(svg, 900, 528, "DIR", "#9333EA", align="left", w=58)
    _beg_pin_chip(svg, 900, 558, "EN+R2 10k", "#6366F1", align="left", w=78)
    _beg_pin_chip(svg, 900, 588, "VIO+MS+PDN", "#7C3AED", align="left", w=86)
    _beg_pin_chip(svg, 900, 620, "GND", "#0F172A", align="left", w=58)
    _beg_pin_chip(svg, 1102, 496, "VMOT 12V", "#DC2626", align="right", w=70)
    _beg_pin_chip(svg, 1102, 528, "GND_M", "#0F172A", align="right", w=60)
    _beg_pin_chip(svg, 1102, 566, "1B/1A", "#1E40AF", align="right", w=58)
    _beg_pin_chip(svg, 1102, 600, "2A/2B", "#15803D", align="right", w=58)

    # C3 100uF 25V badge
    svg.add('<rect x="1188" y="430" width="382" height="68" rx="10" fill="#FFFFFF" stroke="#DC2626" stroke-width="1.8"/>')
    svg.add('<rect x="1202" y="440" width="30" height="48" rx="5" fill="#1E293B" stroke="#0F172A" stroke-width="1.6"/>')
    svg.add('<rect x="1220" y="442" width="9" height="44" rx="2" fill="#E2E8F0"/>')
    svg.add('<text x="1211" y="469" text-anchor="middle" font-size="13" font-weight="900" fill="#F87171">+</text>')
    svg.add('<text x="1224.5" y="469" text-anchor="middle" font-size="13" font-weight="900" fill="#0F172A">−</text>')
    svg.add('<text x="1244" y="458" font-size="11.5" font-weight="900" fill="#0F172A">C3: 100µF 25V Cap (TMC #2 VMOT)</text>')
    svg.add('<text x="1244" y="476" font-size="10.2" fill="#475569">Right across VMOT (+) &amp; GND_M (−) · White stripe = GND</text>')

    # M2 Planetary Elevation NEMA 17
    svg.add('<g filter="url(#cardShadow)"><rect x="1216" y="510" width="354" height="134" rx="14" fill="#1E1B4B" stroke="#0F172A" stroke-width="2.2"/></g>')
    svg.add('<circle cx="1282" cy="577" r="40" fill="#A5B4FC" stroke="#4338CA" stroke-width="2"/>')
    svg.add('<circle cx="1282" cy="577" r="14" fill="#E0E7FF" stroke="#1E1B4B" stroke-width="2"/>')
    svg.add('<text x="1444" y="542" text-anchor="middle" font-size="14.2" font-weight="900" fill="#FFFFFF">M2: MG20 Planetary NEMA 17</text>')
    svg.add('<text x="1444" y="562" text-anchor="middle" font-size="10.4" fill="#C7D2FE">17HS19 (1.68A) / 17HS15 (1.58A)</text>')
    svg.add('<text x="1444" y="586" text-anchor="middle" font-size="10.8" font-weight="700" fill="#60A5FA">Coil A → 1A/1B  ·  Coil B → 2A/2B</text>')
    svg.add('<text x="1444" y="608" text-anchor="middle" font-size="10.0" font-weight="700" fill="#86EFAC">1.35–1.45V (17HS15: 1.30–1.35V)</text>')
    svg.add('<text x="1444" y="628" text-anchor="middle" font-size="9.8" font-weight="700" fill="#FCA5A5">Wire PDN_UART → 3V3 to hold the arm</text>')

    # Step 6a: KW11-3Z 15.0° Elevation Home Microswitch (x=894..1244, y=664..798)
    svg.add('<g filter="url(#cardShadow)"><rect x="894" y="664" width="350" height="134" rx="12" fill="#FFFBEB" stroke="#D97706" stroke-width="2.4"/></g>')
    # Microswitch body & lever icon
    svg.add('<rect x="916" y="718" width="52" height="34" rx="4" fill="#1E293B" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add('<line x1="922" y1="714" x2="972" y2="698" stroke="#94A3B8" stroke-width="3.5" stroke-linecap="round"/>')
    svg.add('<circle cx="972" cy="698" r="5" fill="#F59E0B" stroke="#92400E" stroke-width="1.5"/>')
    svg.add('<text x="942" y="739" text-anchor="middle" font-size="8.5" font-weight="900" fill="#F8FAFC">KW11-3Z</text>')
    svg.add('<text x="1110" y="690" text-anchor="middle" font-size="13.5" font-weight="900" fill="#92400E">KW11-3Z 15.0° Home Switch</text>')
    svg.add('<text x="988" y="716" font-size="11.2" font-weight="800" fill="#D97706">NO Pin → ESP32 GPIO 14</text>')
    svg.add('<text x="988" y="736" font-size="11.2" font-weight="800" fill="#0F172A">COM Pin → Black GND</text>')
    svg.add('<text x="988" y="758" font-size="10.2" font-weight="700" fill="#92400E">+ C4 100nF ceramic cap (IO14 → GND)</text>')
    svg.add('<text x="988" y="778" font-size="9.8" fill="#78350F">INPUT_PULLUP · Active-LOW EMI filtered</text>')
    _beg_step_badge(svg, 904, 664, "6", "#D97706")

    # Step 6b: Ø12mm Physical Start Scan Button (x=1262..1570, y=664..798)
    svg.add('<g filter="url(#cardShadow)"><rect x="1262" y="664" width="308" height="134" rx="12" fill="#ECFEFF" stroke="#0EA5B7" stroke-width="2.4"/></g>')
    svg.add('<circle cx="1322" cy="734" r="31" fill="#CBD5E1" stroke="#475569" stroke-width="2.2"/>')
    svg.add('<circle cx="1322" cy="734" r="22" fill="#0EA5B7" stroke="#0E7490" stroke-width="2"/>')
    svg.add('<text x="1322" y="738" text-anchor="middle" font-size="10" font-weight="900" fill="#FFFFFF">START</text>')
    svg.add('<text x="1464" y="690" text-anchor="middle" font-size="13.5" font-weight="900" fill="#0F172A">Ø12mm Start Button</text>')
    svg.add('<text x="1370" y="716" font-size="11.2" font-weight="800" fill="#0E7490">Pin 1 → ESP32 GPIO 27</text>')
    svg.add('<text x="1370" y="736" font-size="11.2" font-weight="800" fill="#0F172A">Pin 2 → Black GND</text>')
    svg.add('<text x="1370" y="758" font-size="10.0" fill="#334155">Short tap: Start 360° Scan</text>')
    svg.add('<text x="1370" y="776" font-size="10.0" fill="#334155">Hold 1.5s: Abort &amp; Home</text>')

    # -------------------------------------------------------------------------
    # OPTIONAL 4-LED PHOTOMETRIC STEREO HALO STRIP (Bottom: y=828..978)
    # -------------------------------------------------------------------------
    svg.add('<rect x="30" y="828" width="1540" height="148" rx="14" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1.8" stroke-dasharray="8,5"/>')
    svg.add('<text x="52" y="856" font-size="14" font-weight="900" fill="#0369A1">OPTIONAL ADD-ON: 4-LED Photometric Stereo Halo (Default OFF at boot — same 2N2222A / MOSFET wiring as Silent Pro!)</text>')
    led_cards = [
        ("Top LED", "GPIO 16", "1kΩ → 2N2222A Base", "100Ω → +5.0V · Emitter → GND"),
        ("Right LED", "GPIO 17", "1kΩ → 2N2222A Base", "100Ω → +5.0V · Emitter → GND"),
        ("Bottom LED", "GPIO 19", "1kΩ → 2N2222A Base", "100Ω → +5.0V · Emitter → GND"),
        ("Left LED", "GPIO 21", "1kΩ → 2N2222A Base", "100Ω → +5.0V · Emitter → GND"),
    ]
    for idx, (nm, gp, s1, s2) in enumerate(led_cards):
        lx = 52 + idx * 380
        svg.add(f'<rect x="{lx}" y="872" width="360" height="86" rx="10" fill="#F0F9FF" stroke="#38BDF8" stroke-width="1.5"/>')
        svg.add(f'<text x="{lx + 14}" y="896" font-size="13" font-weight="900" fill="#0F172A">{nm}</text>')
        svg.add(f'<text x="{lx + 346}" y="896" text-anchor="end" font-size="12" font-weight="800" fill="#0284C7">{gp}</text>')
        svg.add(f'<text x="{lx + 14}" y="920" font-size="11" fill="#334155">• {s1} (1W: AO3400/IRLB8721 + 100kΩ)</text>')
        svg.add(f'<text x="{lx + 14}" y="940" font-size="11" fill="#334155">• {s2}</text>')

    # -------------------------------------------------------------------------
    # CLEAN THICK COLORED WIRES (ZERO TEXT OVERLAPS!)
    # -------------------------------------------------------------------------
    # 12V Red bus: J1 -> MP1584 IN+ AND along top corridor y=180 -> x=1148 -> BOTH TMC #1 & #2 VMOT!
    _beg_wire(svg, [(186, 274), (212, 274), (212, 280), (236, 280)], "#DC2626", 5.2)
    _beg_wire(svg, [(212, 274), (212, 180), (1148, 180), (1148, 496), (1108, 496)], "#DC2626", 5.0)
    _beg_wire(svg, [(1148, 264), (1108, 264)], "#DC2626", 5.0)
    _beg_dot(svg, 212, 274, "#DC2626")
    _beg_dot(svg, 1148, 264, "#DC2626")

    # 5.0V Red bus: MP1584 OUT (y=280) -> ESP32 VIN (y=346) + clean branch to C1 right edge (y=486)
    _beg_wire(svg, [(430, 280), (458, 280), (458, 346), (496, 346)], "#DC2626", 5.0)
    _beg_wire(svg, [(458, 346), (458, 486), (430, 486)], "#DC2626", 4.4)
    _beg_dot(svg, 458, 346, "#DC2626")

    # 3.3V VIO Purple wire: ESP32 3V3 (left y=442) -> over top of ESP32 y=194 -> down x=786 -> TMC #1 & #2 VIO+MS1/2!
    _beg_wire(svg, [(496, 442), (476, 442), (476, 194), (786, 194), (786, 588), (894, 588)], "#7C3AED", 4.6)
    _beg_wire(svg, [(786, 356), (894, 356)], "#7C3AED", 4.6)
    _beg_dot(svg, 786, 356, "#7C3AED")

    # Black GND wires -> Common Ground Hub (y=352..424) — ZERO card/text crossings!
    _beg_wire(svg, [(186, 300), (204, 300), (204, 352)], "#0F172A", 5.0)
    _beg_wire(svg, [(236, 312), (222, 312), (222, 352)], "#0F172A", 4.2)
    _beg_wire(svg, [(430, 312), (442, 312), (442, 370), (430, 370)], "#0F172A", 4.0)
    _beg_wire(svg, [(496, 390), (430, 390)], "#0F172A", 4.8)
    _beg_wire(svg, [(230, 424), (230, 442)], "#0F172A", 4.2)

    # TMC2209 #1 & #2 GND_M + logic GND + KW11-3Z COM + Start Button Pin 2 -> Common Ground Hub
    _beg_wire(svg, [(1108, 296), (1168, 296), (1168, 654), (886, 654)], "#0F172A", 4.2)
    _beg_wire(svg, [(1108, 528), (1168, 528)], "#0F172A", 4.2)
    _beg_dot(svg, 1168, 528, "#0F172A")
    _beg_wire(svg, [(894, 388), (886, 388), (886, 421), (1168, 421)], "#0F172A", 4.2)
    _beg_dot(svg, 1168, 421, "#0F172A")
    _beg_wire(svg, [(894, 620), (886, 620), (886, 654)], "#0F172A", 4.2)
    _beg_dot(svg, 886, 654, "#0F172A")
    _beg_wire(svg, [(886, 654), (886, 818), (444, 818), (444, 410), (430, 410)], "#0F172A", 4.4)
    _beg_wire(svg, [(886, 818), (1340, 818), (1340, 798)], "#0F172A", 4.2)
    _beg_dot(svg, 886, 818, "#0F172A")
    _beg_wire(svg, [(1050, 818), (1050, 798)], "#0F172A", 4.2)
    _beg_dot(svg, 1050, 818, "#0F172A")

    # ESP32 -> TMC2209 #1 (Turntable) wires in x=812..838
    _beg_wire(svg, [esp["R:IO 26 · TT STEP"], (812, 332), (812, 266), tmc1_l["STEP"]], "#2563EB", 4.0)
    _beg_wire(svg, [esp["R:IO 25 · TT DIR"], (826, 372), (826, 296), tmc1_l["DIR"]], "#16A34A", 4.0)
    _beg_wire(svg, [esp["R:IO 23 · TT EN"], (840, 412), (840, 326), tmc1_l["EN"]], "#0284C7", 4.0)

    # ESP32 -> TMC2209 #2 (Elevation) wires in x=854..880
    _beg_wire(svg, [esp["R:IO 18 · EL STEP"], (854, 464), (854, 498), tmc2_l["STEP"]], "#4F46E5", 4.0)
    _beg_wire(svg, [esp["R:IO 22 · EL DIR"], (868, 504), (868, 528), tmc2_l["DIR"]], "#9333EA", 4.0)
    _beg_wire(svg, [esp["R:IO 13 · EL EN"], (880, 544), (880, 558), tmc2_l["EN"]], "#6366F1", 4.0)

    # TMC #1 & #2 -> NEMA 17 Motor coil harnesses
    _beg_wire(svg, [(1108, 334), (1216, 334)], "#1E40AF", 4.4)
    _beg_wire(svg, [(1108, 368), (1216, 368)], "#15803D", 4.4)
    _beg_wire(svg, [(1108, 566), (1216, 566)], "#1E40AF", 4.4)
    _beg_wire(svg, [(1108, 600), (1216, 600)], "#15803D", 4.4)

    # ESP32 GPIO 14 -> KW11-3Z 15.0° Home Switch (clean drop down x=826 -> y=732)
    _beg_wire(svg, [esp["R:IO 14 · HOME SW"], (826, 602), (826, 732), (894, 732)], "#D97706", 4.4)

    # ESP32 GPIO 27 -> Ø12mm Start Button (clean drop down x=804 -> corridor y=806 -> button bottom!)
    _beg_wire(svg, [esp["R:IO 27 · BTN"], (804, 652), (804, 806), (1416, 806), (1416, 798)], "#0EA5B7", 4.4)

    _beg_footer_legend(svg, [
        ("#DC2626", "+12V / +5.0V Power"),
        ("#0F172A", "GND (Common Black)"),
        ("#7C3AED", "3.3V VIO/MS1/MS2"),
        ("#2563EB", "Turntable TMC #1"),
        ("#4F46E5", "Elevation TMC #2"),
        ("#D97706", "KW11-3Z Home (IO14)"),
        ("#0EA5B7", "Start Button (IO27)"),
    ])
    return svg.render()


# =============================================================================
# PART 2B: PHYSICAL BENCH VISUAL AIDS (4 HIGH-CLARITY HARDWARE REFERENCE CARDS)
# =============================================================================


def build_visual_esp32_pinout_map() -> str:
    svg = SvgCanvas(1600, 1067, bg="#F8FAFC")
    _beg_defs(svg)
    _beg_header(
        svg,
        title="Physical ESP32-WROOM-32 DevKitC Pinout Map (XL & Compact)",
        subtitle="Hold your board with USB-C at BOTTOM and Wi-Fi antenna at TOP — count pins directly along each header!",
        badge="PHYSICAL PINOUT · ESP32",
    )

    # Top 3 warning banners (y=96..148)
    banners = [
        (28, 505, "#FEF2F2", "#DC2626", "#991B1B",
         "DO NOT USE ESP32-WROVER!",
         "WROVER reserves GPIO 16 & 17 for PSRAM — use ESP32-WROOM-32."),
        (548, 505, "#FFFBEB", "#D97706", "#92400E",
         "NEVER PLUG USB-C + 5V VIN TOGETHER!",
         "Unplug DC jack before USB flash; unplug USB-C before 12V/6V."),
        (1068, 504, "#EEF2FF", "#4F46E5", "#3730A3",
         "30-PIN vs 38-PIN DEVKIT BOARDS",
         "30-pin omits the 6 red SPI Flash pins (D0–D3/CMD/CLK) & moves 3V3/GND."),
    ]
    for bx, bw, bg, bd, fg, h1, h2 in banners:
        svg.add(f'<rect x="{bx}" y="96" width="{bw}" height="52" rx="9" fill="{bg}" stroke="{bd}" stroke-width="2"/>')
        svg.add(f'<text x="{bx + 14}" y="117" font-size="12.5" font-weight="900" fill="{fg}">{esc(h1)}</text>')
        svg.add(f'<text x="{bx + 14}" y="136" font-size="10.8" font-weight="600" fill="#334155">{esc(h2)}</text>')

    # Center Physical ESP32-WROOM-32 DevKitC PCB (x=634..966, w=332, y=164..956, h=792)
    px, py, pw, ph = 634, 164, 332, 792
    svg.add('<g filter="url(#cardShadow)">')
    svg.add(f'<rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="14" fill="#0F172A" stroke="#334155" stroke-width="2.5"/>')
    svg.add('</g>')

    # Corner mounting holes
    for mx, my in ((px + 18, py + 16), (px + pw - 18, py + 16), (px + 18, py + ph - 16), (px + pw - 18, py + ph - 16)):
        svg.add(f'<circle cx="{mx}" cy="{my}" r="6.5" fill="#F8FAFC" stroke="#CA8A04" stroke-width="2.2"/>')

    # PCB Meander Wi-Fi Antenna graphic at top
    svg.add(f'<rect x="{px + 90}" y="{py + 10}" width="152" height="34" rx="4" fill="#1E293B" stroke="#475569" stroke-width="1"/>')
    ant_pts = [
        (px + 106, py + 38), (px + 106, py + 18), (px + 122, py + 18), (px + 122, py + 34),
        (px + 138, py + 34), (px + 138, py + 18), (px + 154, py + 18), (px + 154, py + 34),
        (px + 170, py + 34), (px + 170, py + 18), (px + 186, py + 18), (px + 186, py + 34),
        (px + 202, py + 34), (px + 202, py + 18), (px + 224, py + 18), (px + 224, py + 38),
    ]
    svg.add(f'<polyline points="{polyline_str(ant_pts)}" fill="none" stroke="#EAB308" stroke-width="2.4" stroke-linecap="square"/>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 56}" text-anchor="middle" font-size="9.2" font-weight="800" fill="#94A3B8">WI-FI ANTENNA (TOP)</text>')

    # Brushed metal ESP-WROOM-32 RF shield
    svg.add(f'<rect x="{px + 86}" y="{py + 64}" width="160" height="122" rx="7" fill="#CBD5E1" stroke="#64748B" stroke-width="2"/>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 104}" text-anchor="middle" font-size="13.5" font-weight="900" fill="#0F172A">ESP-WROOM-32</text>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 124}" text-anchor="middle" font-size="10.5" font-weight="700" fill="#334155">DevKitC V4 (38-Pin)</text>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 144}" text-anchor="middle" font-size="9.5" font-weight="700" fill="#0E7490">19 Left · 19 Right</text>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 164}" text-anchor="middle" font-size="9" font-weight="800" fill="#B91C1C">NOT WROVER!</text>')

    # Center PCB details: CP2102 USB bridge, AMS1117, EN/BOOT buttons, Blue LED
    svg.add(f'<rect x="{px + 132}" y="{py + 444}" width="68" height="44" rx="4" fill="#1E293B" stroke="#475569" stroke-width="1.4"/>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 470}" text-anchor="middle" font-size="9" font-weight="700" fill="#94A3B8">AMS1117 3V3</text>')

    svg.add(f'<rect x="{px + 132}" y="{py + 560}" width="68" height="58" rx="4" fill="#1E293B" stroke="#475569" stroke-width="1.4"/>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 586}" text-anchor="middle" font-size="8.8" font-weight="700" fill="#94A3B8">CP2102 /</text>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + 600}" text-anchor="middle" font-size="8.8" font-weight="700" fill="#94A3B8">CH340 USB</text>')

    # EN & BOOT tactile buttons
    for bx_off, blbl in ((102, "EN"), (198, "BOOT")):
        svg.add(f'<rect x="{px + bx_off}" y="{py + 688}" width="32" height="36" rx="4" fill="#CBD5E1" stroke="#64748B" stroke-width="1.4"/>')
        svg.add(f'<circle cx="{px + bx_off + 16}" cy="{py + 706}" r="7.5" fill="#1E293B"/>')
        svg.add(f'<text x="{px + bx_off + 16}" y="{py + 738}" text-anchor="middle" font-size="8.8" font-weight="800" fill="#CBD5E1">{blbl}</text>')

    # Onboard blue LED
    svg.add(f'<circle cx="{px + 184}" cy="{py + 654}" r="6" fill="#3B82F6" stroke="#93C5FD" stroke-width="2"/>')
    svg.add(f'<text x="{px + 166}" y="{py + 658}" text-anchor="end" font-size="8.5" font-weight="700" fill="#93C5FD">LED (IO2)</text>')

    # USB-C metal connector protruding at bottom center
    svg.add(f'<rect x="{px + 126}" y="{py + ph - 26}" width="80" height="34" rx="6" fill="#94A3B8" stroke="#475569" stroke-width="2"/>')
    svg.add(f'<rect x="{px + 140}" y="{py + ph - 14}" width="52" height="12" rx="4" fill="#1E293B"/>')
    svg.add(f'<text x="{px + pw / 2}" y="{py + ph - 32}" text-anchor="middle" font-size="9.5" font-weight="900" fill="#E2E8F0">USB-C PORT (BOTTOM)</text>')

    # Left 19 physical pins (top -> bottom)
    # Format: (pin_num, silkscreen, role_text, bg_color, fg_color, border_color, active)
    left_pins = [
        (1, "3V3", "+3.3V_VIO · TMC #1/#2 VIO+MS1+MS2, R1/R2, #2 PDN_UART", "#F5F3FF", "#5B21B6", "#7C3AED", True),
        (2, "EN", "Chip Reset (leave unconnected)", "#F1F5F9", "#64748B", "#CBD5E1", False),
        (3, "VP", "GPIO 36 · Input-only (unused)", "#F1F5F9", "#64748B", "#CBD5E1", False),
        (4, "VN", "GPIO 39 · Input-only (unused)", "#F1F5F9", "#64748B", "#CBD5E1", False),
        (5, "IO34", "Input-only (unused)", "#F1F5F9", "#64748B", "#CBD5E1", False),
        (6, "IO35", "Input-only (unused)", "#F1F5F9", "#64748B", "#CBD5E1", False),
        (7, "IO32", "Opt. color screen DOUT via 1kΩ  (or ULN2003 IN4, Compact Std)", "#FEFCE8", "#854D0E", "#CA8A04", True),
        (8, "IO33", "Opt. color screen DIN via 1kΩ  (or ULN2003 IN3, Compact Std)", "#F0F9FF", "#0369A1", "#0284C7", True),
        (9, "IO25", "TT_DIR · TMC #1 DIR  (or ULN2003 IN2)", "#F0FDF4", "#166534", "#16A34A", True),
        (10, "IO26", "TT_STEP · TMC #1 STEP  (or ULN2003 IN1)", "#EFF6FF", "#1D4ED8", "#2563EB", True),
        (11, "IO27", "START_BTN · SW1 Ø12mm Push Button (Pin 2 → GND), knob ENT via 1kΩ", "#ECFEFF", "#0E7490", "#0EA5B7", True),
        (12, "IO14", "XL: ELEV_HOME · KW11-3Z NO + C4 100nF (104) → GND", "#FFFBEB", "#92400E", "#D97706", True),
        (13, "IO12", "DO NOT USE — Boot Strapping Pin (Flash Voltage!)", "#FEF2F2", "#991B1B", "#DC2626", False),
        (14, "GND", "STAR GND · Tie to Wago 221-415 Common Ground", "#1E293B", "#F8FAFC", "#0F172A", True),
        (15, "IO13", "XL: EL_EN_N · TMC #2 EN + R2 10kΩ → 3V3 (Held /stop)", "#EEF2FF", "#3730A3", "#4F46E5", True),
        (16, "D2", "DO NOT USE — Internal SPI Flash (IO9 · 38-pin only)", "#FEE2E2", "#7F1D1D", "#991B1B", False),
        (17, "D3", "DO NOT USE — Internal SPI Flash (IO10 · 38-pin only)", "#FEE2E2", "#7F1D1D", "#991B1B", False),
        (18, "CMD", "DO NOT USE — Internal SPI Flash (IO11 · 38-pin only)", "#FEE2E2", "#7F1D1D", "#991B1B", False),
        (19, "5V", "+5.0V_LOGIC · MP1584EN OUT+ (5.00V · NO USB-C!)", "#FEF2F2", "#991B1B", "#DC2626", True),
    ]

    right_pins = [
        (1, "GND", "STAR GND · Common Ground (38-pin top-right)", "#1E293B", "#F8FAFC", "#0F172A", True),
        (2, "IO23", "TT_EN_N · TMC #1 EN + R1/R9 10kΩ → 3V3 (Boot HIGH)", "#E0F2FE", "#075985", "#0284C7", True),
        (3, "IO22", "XL: EL_DIR · TMC #2 Elevation DIR", "#FAF5FF", "#6B21A8", "#9333EA", True),
        (4, "TX0", "GPIO 1 · USB Serial TX (keep free for monitor)", "#F1F5F9", "#64748B", "#CBD5E1", False),
        (5, "RX0", "GPIO 3 · USB Serial RX (keep free for monitor)", "#F1F5F9", "#64748B", "#CBD5E1", False),
        (6, "IO21", "Optional LED Ring: LED_LEFT (boots OFF 0x00)", "#F0FDF4", "#166534", "#15803D", True),
        (7, "GND", "STAR GND · Common Ground", "#1E293B", "#F8FAFC", "#0F172A", True),
        (8, "IO19", "Optional LED Ring: LED_BOT (boots OFF 0x00)", "#F0FDF4", "#166534", "#15803D", True),
        (9, "IO18", "XL: EL_STEP (TMC #2) · Compact: Servo PWM", "#EEF2FF", "#3730A3", "#4338CA", True),
        (10, "IO5", "Opt. 1602 LCD SCL via BSS138 (NO 5V!)  or color screen knob B via 1kΩ", "#ECFEFF", "#155E75", "#0891B2", True),
        (11, "IO17", "Optional LED Ring: LED_RIGHT (NO WROVER!)", "#F0FDF4", "#166534", "#15803D", True),
        (12, "IO16", "Optional LED Ring: LED_TOP (NO WROVER!)", "#F0FDF4", "#166534", "#15803D", True),
        (13, "IO4", "Opt. 1602 LCD SDA via BSS138 (NO 5V!)  or color screen knob A via 1kΩ", "#ECFEFF", "#155E75", "#0891B2", True),
        (14, "IO0", "DO NOT USE — BOOT Mode Strapping Pin", "#FEF2F2", "#991B1B", "#DC2626", False),
        (15, "IO2", "DO NOT WIRE — Onboard Blue Status LED + Strapping", "#FEF2F2", "#991B1B", "#DC2626", False),
        (16, "IO15", "Strapping Pin — leave unused", "#FEF2F2", "#991B1B", "#DC2626", False),
        (17, "D1", "DO NOT USE — Internal SPI Flash (IO8 · 38-pin only)", "#FEE2E2", "#7F1D1D", "#991B1B", False),
        (18, "D0", "DO NOT USE — Internal SPI Flash (IO7 · 38-pin only)", "#FEE2E2", "#7F1D1D", "#991B1B", False),
        (19, "CLK", "DO NOT USE — Internal SPI Flash (IO6 · 38-pin only)", "#FEE2E2", "#7F1D1D", "#991B1B", False),
    ]

    y_start = 204
    y_step = 38.5
    for idx, (num, silk, role, bg, fg, bd, active) in enumerate(left_pins):
        cy = y_start + idx * y_step
        pad_x = px + 18
        # Gold through-hole pad
        svg.add(f'<circle cx="{pad_x}" cy="{cy:.1f}" r="6.5" fill="#FACC15" stroke="#92400E" stroke-width="1.8"/>')
        svg.add(f'<circle cx="{pad_x}" cy="{cy:.1f}" r="2.2" fill="#0F172A"/>')
        # Silkscreen label inside PCB
        svg.add(f'<text x="{pad_x + 12}" y="{cy + 3.8:.1f}" font-size="10.2" font-weight="800" font-family="ui-monospace, Menlo, monospace" fill="{"#F8FAFC" if active else "#94A3B8"}">{esc(silk)}</text>')
        # Connecting line to left callout pill
        line_w = 2.4 if active else 1.3
        svg.add(f'<line x1="600" y1="{cy:.1f}" x2="{pad_x - 6.5}" y2="{cy:.1f}" stroke="{bd}" stroke-width="{line_w}"/>')
        # Left callout pill (x=28..600, w=572, h=30)
        sw = 2.0 if active else 1.2
        svg.add(f'<rect x="28" y="{cy - 15:.1f}" width="572" height="30" rx="6" fill="{bg}" stroke="{bd}" stroke-width="{sw}"/>')
        # Pin index circle on right end of pill
        svg.add(f'<circle cx="582" cy="{cy:.1f}" r="10.5" fill="{bd}"/>')
        svg.add(f'<text x="582" y="{cy + 3.6:.1f}" text-anchor="middle" font-size="9.5" font-weight="900" fill="#FFFFFF">{num}</text>')
        # Silkscreen mini badge
        svg.add(f'<rect x="518" y="{cy - 10.5:.1f}" width="48" height="21" rx="4" fill="{bd}" opacity="0.18"/>')
        svg.add(f'<text x="542" y="{cy + 3.8:.1f}" text-anchor="middle" font-size="9.8" font-weight="900" font-family="ui-monospace, Menlo, monospace" fill="{fg}">{esc(silk)}</text>')
        # Role description
        svg.add(f'<text x="510" y="{cy + 3.8:.1f}" text-anchor="end" font-size="10.8" font-weight="{"800" if active else "600"}" fill="{fg}">{esc(role)}</text>')

    for idx, (num, silk, role, bg, fg, bd, active) in enumerate(right_pins):
        cy = y_start + idx * y_step
        pad_x = px + pw - 18
        svg.add(f'<circle cx="{pad_x}" cy="{cy:.1f}" r="6.5" fill="#FACC15" stroke="#92400E" stroke-width="1.8"/>')
        svg.add(f'<circle cx="{pad_x}" cy="{cy:.1f}" r="2.2" fill="#0F172A"/>')
        svg.add(f'<text x="{pad_x - 12}" y="{cy + 3.8:.1f}" text-anchor="end" font-size="10.2" font-weight="800" font-family="ui-monospace, Menlo, monospace" fill="{"#F8FAFC" if active else "#94A3B8"}">{esc(silk)}</text>')
        line_w = 2.4 if active else 1.3
        svg.add(f'<line x1="{pad_x + 6.5}" y1="{cy:.1f}" x2="1000" y2="{cy:.1f}" stroke="{bd}" stroke-width="{line_w}"/>')
        sw = 2.0 if active else 1.2
        svg.add(f'<rect x="1000" y="{cy - 15:.1f}" width="572" height="30" rx="6" fill="{bg}" stroke="{bd}" stroke-width="{sw}"/>')
        svg.add(f'<circle cx="1018" cy="{cy:.1f}" r="10.5" fill="{bd}"/>')
        svg.add(f'<text x="1018" y="{cy + 3.6:.1f}" text-anchor="middle" font-size="9.5" font-weight="900" fill="#FFFFFF">{num}</text>')
        svg.add(f'<rect x="1034" y="{cy - 10.5:.1f}" width="48" height="21" rx="4" fill="{bd}" opacity="0.18"/>')
        svg.add(f'<text x="1058" y="{cy + 3.8:.1f}" text-anchor="middle" font-size="9.8" font-weight="900" font-family="ui-monospace, Menlo, monospace" fill="{fg}">{esc(silk)}</text>')
        svg.add(f'<text x="1090" y="{cy + 3.8:.1f}" text-anchor="start" font-size="10.8" font-weight="{"800" if active else "600"}" fill="{fg}">{esc(role)}</text>')

    # Bottom 30-pin vs 38-pin & color key bar (y=978..1048)
    svg.add('<rect x="28" y="978" width="1544" height="68" rx="10" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.6"/>')
    svg.add('<text x="48" y="1003" font-size="11.8" font-weight="900" fill="#0F172A">30-PIN BOARD NOTE:</text>')
    svg.add('<text x="196" y="1003" font-size="11.4" font-weight="600" fill="#334155">Common 30-pin ESP32-WROOM-32 boards omit the 6 red SPI Flash pins (D0–D3/CMD/CLK) &amp; IO0, and place 3V3/GND/VIN near the USB-C end.</text>')
    svg.add('<text x="48" y="1028" font-size="11.4" font-weight="800" fill="#0E7490">RULE OF THUMB:</text>')
    svg.add('<text x="166" y="1028" font-size="11.2" font-weight="600" fill="#334155">All OrbitScan GPIOs (4, 5, 13, 14, 16–19, 21–23, 25–27, 32, 33) match silkscreen on 30-pin &amp; 38-pin (use BSS138 3.3V↔5V shifter for 1602 LCD)!</text>')

    return svg.render()


def build_visual_tmc2209_vref_and_coils() -> str:
    svg = SvgCanvas(1600, 1067, bg="#F8FAFC")
    _beg_defs(svg)
    _beg_header(
        svg,
        title="BIGTREETECH TMC2209 V1.3 / v1.2 Pinout, Vref & Stepper Coil ID",
        subtitle="Left: Physical top-down pinout, PDN_UART hold wire & multimeter Vref probing  ·  Right: Stepper coil-pair Ω test",
        badge="BENCH CARD · TMC2209 & COILS",
    )

    # =========================================================================
    # LEFT PANEL: TMC2209 V1.3 / v1.2 TOP-DOWN PINOUT & VREF (x=28..892, y=102..978)
    # =========================================================================
    svg.add('<g filter="url(#cardShadow)"><rect x="28" y="102" width="864" height="876" rx="14" fill="#FFFFFF" stroke="#4F46E5" stroke-width="2.2"/></g>')
    svg.add('<rect x="28" y="102" width="864" height="40" rx="12" fill="#312E81"/>')
    svg.add('<text x="460" y="128" text-anchor="middle" font-size="14" font-weight="900" fill="#FFFFFF">1. BIGTREETECH TMC2209 V1.3 / v1.2 — TOP-DOWN PINOUT &amp; VREF PROBE</text>')

    # Orientation landmark banner
    svg.add('<rect x="46" y="152" width="828" height="32" rx="6" fill="#FEF3C7" stroke="#D97706" stroke-width="1.4"/>')
    svg.add('<text x="460" y="173" text-anchor="middle" font-size="11.2" font-weight="800" fill="#92400E">ORIENTATION LANDMARK: Brass Vref trimpot is at the EN / VM (TOP) end on BTT V1.3 &amp; v1.2 — verify PCB underside silkscreen!</text>')

    # Physical TMC2209 Carrier PCB (x=366..554, w=188, y=196..534, h=338)
    cx, cy, cw, ch = 366, 196, 188, 338
    svg.add('<g filter="url(#cardShadow)">')
    svg.add(f'<rect x="{cx}" y="{cy}" width="{cw}" height="{ch}" rx="10" fill="#1E1B4B" stroke="#0F172A" stroke-width="2.4"/>')
    svg.add('</g>')

    # Brass Vref trimpot at TOP-CENTER (EN/VM end!)
    pot_x, pot_y = cx + 94, cy + 26
    svg.add(f'<rect x="{pot_x - 20}" y="{pot_y - 16}" width="40" height="32" rx="4" fill="#CBD5E1" stroke="#475569" stroke-width="1.6"/>')
    svg.add(f'<circle cx="{pot_x}" cy="{pot_y}" r="12" fill="#EAB308" stroke="#854D0E" stroke-width="2"/>')
    svg.add(f'<line x1="{pot_x - 7}" y1="{pot_y}" x2="{pot_x + 7}" y2="{pot_y}" stroke="#713F12" stroke-width="2.4"/>')
    svg.add(f'<line x1="{pot_x}" y1="{pot_y - 7}" x2="{pot_x}" y2="{pot_y + 7}" stroke="#713F12" stroke-width="2.4"/>')
    svg.add(f'<text x="{pot_x}" y="{pot_y + 28}" text-anchor="middle" font-size="8.4" font-weight="900" fill="#FDE047">VREF POT</text>')

    # Two R110 (0.11 Ohm) sense resistors
    for rx in (cx + 58, cx + 110):
        svg.add(f'<rect x="{rx}" y="{cy + 66}" width="20" height="12" rx="2" fill="#0F172A" stroke="#94A3B8" stroke-width="1"/>')
        svg.add(f'<text x="{rx + 10}" y="{cy + 75}" text-anchor="middle" font-size="6.8" font-weight="800" fill="#E2E8F0">R110</text>')

    # Heatsink placement zone cleanly centered between left & right silkscreen columns
    svg.add(f'<rect x="{cx + 60}" y="{cy + 94}" width="68" height="134" rx="6" fill="#0EA5E9" fill-opacity="0.22" stroke="#38BDF8" stroke-width="1.8" stroke-dasharray="5,4"/>')
    for hx in range(cx + 68, cx + 124, 12):
        svg.add(f'<line x1="{hx}" y1="{cy + 102}" x2="{hx}" y2="{cy + 220}" stroke="#38BDF8" stroke-width="2" opacity="0.5"/>')
    svg.add(f'<text x="{cx + 94}" y="{cy + 148}" text-anchor="middle" font-size="9" font-weight="900" fill="#E0F2FE">HEATSINK</text>')
    svg.add(f'<text x="{cx + 94}" y="{cy + 161}" text-anchor="middle" font-size="8.2" font-weight="700" fill="#BAE6FD">ZONE</text>')
    svg.add(f'<text x="{cx + 94}" y="{cy + 178}" text-anchor="middle" font-size="7.2" fill="#E0F2FE">Keep clear</text>')
    svg.add(f'<text x="{cx + 94}" y="{cy + 189}" text-anchor="middle" font-size="7.2" fill="#E0F2FE">of pins/pot!</text>')

    # Bottom BTT extra pins (DIAG / INDEX) cleanly below DIR/GND row
    svg.add(f'<text x="{cx + 94}" y="{cy + ch - 21}" text-anchor="middle" font-size="7.6" font-weight="700" fill="#94A3B8">DIAG / INDEX (open)</text>')
    svg.add(f'<circle cx="{cx + 76}" cy="{cy + ch - 10}" r="4.2" fill="#94A3B8" stroke="#475569" stroke-width="1.2"/>')
    svg.add(f'<circle cx="{cx + 112}" cy="{cy + ch - 10}" r="4.2" fill="#94A3B8" stroke="#475569" stroke-width="1.2"/>')

    # 8 Left Pins (Logic & Control) — y = 232 + i*37 -> 232..491
    tmc_left = [
        ("EN", "EN + R1/R2 10kΩ → 3V3 (TT: IO23 · EL: IO13)", "#E0F2FE", "#075985", "#0284C7"),
        ("MS1", "MS1 → 3V3  (1/16 microstepping)", "#F5F3FF", "#5B21B6", "#7C3AED"),
        ("MS2", "MS2 → 3V3  (1/16 microstepping)", "#F5F3FF", "#5B21B6", "#7C3AED"),
        ("PDN", "TMC #2 ONLY: PDN_UART → 3V3 (holds arm!)", "#FEF2F2", "#991B1B", "#DC2626"),
        ("UART", "BTT V1.3: pins 4–5 factory-bridged (v1.2: pin 4)", "#FFF1F2", "#9F1239", "#E11D48"),
        ("CLK", "CLK (leave unconnected — internal osc)", "#F1F5F9", "#64748B", "#94A3B8"),
        ("STEP", "STEP  (TT #1: IO26 · EL #2: IO18)", "#EFF6FF", "#1D4ED8", "#2563EB"),
        ("DIR", "DIR   (TT #1: IO25 · EL #2: IO22)", "#F0FDF4", "#166534", "#16A34A"),
    ]
    # 8 Right Pins (Power & Motor Coils)
    tmc_right = [
        ("VM", "+12V_VMOT + C2/C3 100µF 25V (+)", "#FEF2F2", "#991B1B", "#DC2626"),
        ("GND", "GND_M → Star GND + C2/C3 (− stripe!)", "#1E293B", "#F8FAFC", "#0F172A"),
        ("2B", "Motor Coil B (−)  [22 AWG]", "#F0FDF4", "#166534", "#16A34A"),
        ("2A", "Motor Coil B (+)  [22 AWG]", "#F0FDF4", "#166534", "#16A34A"),
        ("1A", "Motor Coil A (+)  [22 AWG]", "#EFF6FF", "#1D4ED8", "#2563EB"),
        ("1B", "Motor Coil A (−)  [22 AWG]", "#EFF6FF", "#1D4ED8", "#2563EB"),
        ("VIO", "+3.3V Logic (NEVER 5V!)", "#F5F3FF", "#5B21B6", "#7C3AED"),
        ("GND", "Logic GND → Star GND", "#1E293B", "#F8FAFC", "#0F172A"),
    ]

    for i, (pin, desc, bg, fg, bd) in enumerate(tmc_left):
        py_i = 230 + i * 37
        pad_x = cx + 14
        svg.add(f'<circle cx="{pad_x}" cy="{py_i}" r="5.5" fill="#FACC15" stroke="#92400E" stroke-width="1.6"/>')
        svg.add(f'<text x="{pad_x + 10}" y="{py_i + 3.5}" font-size="8.6" font-weight="800" font-family="ui-monospace, Menlo, monospace" fill="#F8FAFC">{esc(pin)}</text>')
        svg.add(f'<line x1="348" y1="{py_i}" x2="{pad_x - 5.5}" y2="{py_i}" stroke="{bd}" stroke-width="2.2"/>')
        svg.add(f'<rect x="46" y="{py_i - 14}" width="302" height="28" rx="6" fill="{bg}" stroke="{bd}" stroke-width="1.6"/>')
        svg.add(f'<text x="55" y="{py_i + 4}" font-size="10.0" font-weight="800" fill="{fg}">{esc(desc)}</text>')

    for i, (pin, desc, bg, fg, bd) in enumerate(tmc_right):
        py_i = 230 + i * 37
        pad_x = cx + cw - 14
        svg.add(f'<circle cx="{pad_x}" cy="{py_i}" r="5.5" fill="#FACC15" stroke="#92400E" stroke-width="1.6"/>')
        svg.add(f'<text x="{pad_x - 10}" y="{py_i + 3.5}" text-anchor="end" font-size="8.6" font-weight="800" font-family="ui-monospace, Menlo, monospace" fill="#F8FAFC">{esc(pin)}</text>')
        svg.add(f'<line x1="{pad_x + 5.5}" y1="{py_i}" x2="572" y2="{py_i}" stroke="{bd}" stroke-width="2.2"/>')
        svg.add(f'<rect x="572" y="{py_i - 14}" width="302" height="28" rx="6" fill="{bg}" stroke="{bd}" stroke-width="1.6"/>')
        svg.add(f'<text x="582" y="{py_i + 4}" font-size="10.0" font-weight="800" fill="{fg}">{esc(desc)}</text>')

    # Multimeter Vref Probing Card (x=46..874, y=544..676)
    svg.add('<rect x="46" y="544" width="828" height="132" rx="10" fill="#F8FAFC" stroke="#0F172A" stroke-width="1.8"/>')
    # Stylized multimeter icon on left
    svg.add('<rect x="64" y="558" width="96" height="104" rx="8" fill="#EAB308" stroke="#854D0E" stroke-width="2"/>')
    svg.add('<rect x="74" y="568" width="76" height="30" rx="3" fill="#DCFCE7" stroke="#166534" stroke-width="1.4"/>')
    svg.add('<text x="112" y="589" text-anchor="middle" font-size="13.5" font-weight="900" font-family="ui-monospace, Menlo, monospace" fill="#0F172A">1.35 V</text>')
    svg.add('<circle cx="112" cy="626" r="18" fill="#1E293B" stroke="#0F172A" stroke-width="1.5"/>')
    svg.add('<line x1="112" y1="626" x2="100" y2="616" stroke="#F8FAFC" stroke-width="2.5" stroke-linecap="round"/>')
    svg.add('<text x="112" y="656" text-anchor="middle" font-size="8.2" font-weight="900" fill="#713F12">2V DC MODE</text>')

    svg.add('<text x="178" y="572" font-size="12.5" font-weight="900" fill="#0F172A">HOW TO MEASURE &amp; SET VREF (Rsense = 0.11 Ω  →  Irms ≈ Vref / 1.414 ≈ Vref × 0.71)</text>')
    svg.add('<text x="178" y="596" font-size="11.2" font-weight="800" fill="#DC2626">• RED Probe (+): Touch brass Vref trimpot screw (or VREF via) using a ceramic/insulated screwdriver.</text>')
    svg.add('<text x="178" y="618" font-size="11.2" font-weight="800" fill="#0F172A">• BLACK Probe (−): Clip solidly to Star GND (or ESP32 / TMC2209 GND pin).</text>')
    svg.add('<text x="178" y="640" font-size="10.8" font-weight="700" fill="#334155">• Turn gently: on BTT V1.3/v1.2, CW decreases Vref &amp; CCW increases Vref (watch live reading!).</text>')
    svg.add('<text x="178" y="662" font-size="10.8" font-weight="900" fill="#B91C1C">• SAFETY: Keep ALL stepper motors UNPLUGGED while setting Vref! Power OFF &amp; wait 5 s before plugging coils.</text>')

    # Target Vref Table (x=46..874, y=692..958)
    svg.add('<rect x="46" y="692" width="828" height="266" rx="10" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.6"/>')
    svg.add('<rect x="46" y="692" width="828" height="34" rx="8" fill="#1E293B"/>')
    svg.add('<text x="62" y="714" font-size="11.2" font-weight="900" fill="#F8FAFC">MOTOR MODEL &amp; AXIS</text>')
    svg.add('<text x="366" y="714" font-size="11.2" font-weight="900" fill="#F8FAFC">BODY / RATED</text>')
    svg.add('<text x="504" y="714" font-size="11.2" font-weight="900" fill="#FDE047">TARGET VREF</text>')
    svg.add('<text x="640" y="714" font-size="11.2" font-weight="900" fill="#F8FAFC">IRMS &amp; NOTES</text>')

    vref_rows = [
        ("XL Elev #2: 17HS19-1684S-MG20", "L=48mm · 1.68A", "1.35 – 1.45 V", "~0.95–1.03 A · PDN→3V3 + heatsink", "#EEF2FF", "#3730A3"),
        ("XL Elev #2: 17HS15-1584S-MG20", "L=39mm · 1.58A", "1.30 – 1.35 V", "~0.92–0.96 A · PDN→3V3 + heatsink", "#F5F3FF", "#5B21B6"),
        ("TT #1: Standard 1.8° NEMA 17", "L=40–48mm · 1.5A", "0.85 – 1.00 V", "~0.60–0.71 A · Silent StealthChop2", "#EFF6FF", "#1D4ED8"),
        ("TT #1: Ender 3 / Creality 42-34", "L=34mm · 0.84–1A", "0.80 – 0.90 V", "~0.57–0.64 A · Check crossed cable!", "#FFFBEB", "#92400E"),
    ]
    for idx, (m, spec, vr, note, rbg, rfg) in enumerate(vref_rows):
        ry = 732 + idx * 54
        svg.add(f'<rect x="54" y="{ry}" width="812" height="46" rx="7" fill="{rbg}" stroke="#E2E8F0" stroke-width="1"/>')
        svg.add(f'<text x="66" y="{ry + 27}" font-size="11.5" font-weight="900" fill="{rfg}">{esc(m)}</text>')
        svg.add(f'<text x="366" y="{ry + 27}" font-size="10.8" font-weight="700" fill="#334155">{esc(spec)}</text>')
        svg.add(f'<rect x="498" y="{ry + 9}" width="122" height="28" rx="6" fill="{rfg}"/>')
        svg.add(f'<text x="559" y="{ry + 27}" text-anchor="middle" font-size="12" font-weight="900" fill="#FFFFFF">{esc(vr)}</text>')
        svg.add(f'<text x="636" y="{ry + 27}" font-size="10.5" font-weight="700" fill="#1E293B">{esc(note)}</text>')

    # =========================================================================
    # RIGHT PANEL: STEPPER COIL PAIR IDENTIFICATION (x=912..1572, y=102..978)
    # =========================================================================
    svg.add('<g filter="url(#cardShadow)"><rect x="912" y="102" width="660" height="876" rx="14" fill="#FFFFFF" stroke="#2563EB" stroke-width="2.2"/></g>')
    svg.add('<rect x="912" y="102" width="660" height="40" rx="12" fill="#1D4ED8"/>')
    svg.add('<text x="1242" y="128" text-anchor="middle" font-size="14" font-weight="900" fill="#FFFFFF">2. STEPPER COIL PAIR IDENTIFICATION (MULTIMETER Ω TEST)</text>')

    # Sub-card A: Multimeter Ohms test (y=156..420)
    svg.add('<rect x="932" y="156" width="620" height="258" rx="10" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1.6"/>')
    svg.add('<text x="950" y="182" font-size="12.5" font-weight="900" fill="#0F172A">STEP A: MEASURE RESISTANCE (Ω MODE · MOTOR UNPLUGGED!)</text>')

    # Green PASS box (left)
    svg.add('<rect x="950" y="198" width="282" height="156" rx="10" fill="#F0FDF4" stroke="#16A34A" stroke-width="2"/>')
    svg.add('<rect x="1024" y="212" width="134" height="42" rx="6" fill="#DCFCE7" stroke="#166534" stroke-width="1.8"/>')
    svg.add('<text x="1091" y="240" text-anchor="middle" font-size="20" font-weight="900" font-family="ui-monospace, Menlo, monospace" fill="#14532D">2.4 Ω</text>')
    svg.add('<text x="1091" y="276" text-anchor="middle" font-size="12.5" font-weight="900" fill="#166534">~1 – 5 Ω = SAME COIL PAIR!</text>')
    svg.add('<text x="1091" y="298" text-anchor="middle" font-size="10.8" font-weight="700" fill="#15803D">Wire this pair to 1A &amp; 1B</text>')
    svg.add('<text x="1091" y="318" text-anchor="middle" font-size="10.5" fill="#334155">Wire the remaining pair (~1–5 Ω)</text>')
    svg.add('<text x="1091" y="336" text-anchor="middle" font-size="10.5" fill="#334155">to 2A &amp; 2B on the TMC2209.</text>')

    # Red OPEN box (right)
    svg.add('<rect x="1250" y="198" width="282" height="156" rx="10" fill="#FEF2F2" stroke="#DC2626" stroke-width="2"/>')
    svg.add('<rect x="1324" y="212" width="134" height="42" rx="6" fill="#FEE2E2" stroke="#991B1B" stroke-width="1.8"/>')
    svg.add('<text x="1391" y="240" text-anchor="middle" font-size="20" font-weight="900" font-family="ui-monospace, Menlo, monospace" fill="#7F1D1D">O.L</text>')
    svg.add('<text x="1391" y="276" text-anchor="middle" font-size="12.5" font-weight="900" fill="#991B1B">OL (OPEN) = DIFFERENT COILS</text>')
    svg.add('<text x="1391" y="298" text-anchor="middle" font-size="10.8" font-weight="700" fill="#B91C1C">Do NOT pair these two wires!</text>')
    svg.add('<text x="1391" y="318" text-anchor="middle" font-size="10.5" fill="#334155">Keep one probe fixed and test the</text>')
    svg.add('<text x="1391" y="336" text-anchor="middle" font-size="10.5" fill="#334155">other 3 leads until meter reads ~1–5 Ω.</text>')

    svg.add('<rect x="950" y="366" width="582" height="36" rx="7" fill="#EFF6FF" stroke="#93C5FD" stroke-width="1.2"/>')
    svg.add('<text x="1241" y="388" text-anchor="middle" font-size="10.6" font-weight="700" fill="#1E40AF">NO-METER BACKUP: Touch 2 leads together &amp; spin shaft by hand — stiff/coggy = SAME coil pair!</text>')

    # Sub-card B: STEPPERONLINE 4-Wire Standard Mapping (y=430..644)
    svg.add('<rect x="932" y="430" width="620" height="212" rx="10" fill="#FFFFFF" stroke="#0284C7" stroke-width="1.8"/>')
    svg.add('<text x="950" y="456" font-size="12.5" font-weight="900" fill="#0369A1">STEP B: STEPPERONLINE 4-WIRE COLOR KEY (17HS19 &amp; 17HS15)</text>')

    # Mini NEMA 17 motor body on left
    svg.add('<rect x="952" y="474" width="112" height="112" rx="12" fill="#1E293B" stroke="#0F172A" stroke-width="2"/>')
    svg.add('<circle cx="1008" cy="530" r="34" fill="#94A3B8" stroke="#475569" stroke-width="2"/>')
    svg.add('<circle cx="1008" cy="530" r="11" fill="#E2E8F0" stroke="#0F172A" stroke-width="2"/>')
    svg.add('<text x="1008" y="606" text-anchor="middle" font-size="9.5" font-weight="800" fill="#475569">4-Wire Bipolar</text>')

    # 4 colored leads exiting motor cleanly
    wire_rows = [
        (488, "#0F172A", "BLACK", "1A  (Coil A+)", "#EFF6FF", "#1D4ED8"),
        (518, "#16A34A", "GREEN", "1B  (Coil A−)", "#EFF6FF", "#1D4ED8"),
        (552, "#DC2626", "RED", "2A  (Coil B+)", "#F0FDF4", "#166534"),
        (582, "#2563EB", "BLUE", "2B  (Coil B−)", "#F0FDF4", "#166534"),
    ]
    for wy, wcol, cname, tmc_pin, pbg, pfg in wire_rows:
        svg.add(f'<line x1="1064" y1="{wy}" x2="1156" y2="{wy}" stroke="{wcol}" stroke-width="6" stroke-linecap="round"/>')
        svg.add(f'<rect x="1164" y="{wy - 12}" width="94" height="24" rx="5" fill="{wcol}"/>')
        svg.add(f'<text x="1211" y="{wy + 4}" text-anchor="middle" font-size="10.5" font-weight="900" fill="#FFFFFF">{cname}</text>')
        svg.add(f'<line x1="1258" y1="{wy}" x2="1296" y2="{wy}" stroke="{pfg}" stroke-width="2.4"/>')
        svg.add(f'<rect x="1296" y="{wy - 12}" width="234" height="24" rx="5" fill="{pbg}" stroke="{pfg}" stroke-width="1.4"/>')
        svg.add(f'<text x="1413" y="{wy + 4}" text-anchor="middle" font-size="10.8" font-weight="800" fill="{pfg}">TMC2209 → {esc(tmc_pin)}</text>')

    svg.add('<text x="950" y="628" font-size="10.2" font-weight="700" fill="#334155">Swapping 1A ↔ 1B (with 12V OFF!) simply reverses spin direction — or toggle elev_dir_invert in software.</text>')

    # Sub-card C: Creality / Ender 3 6-Pin JST-PH Warning (y=658..958)
    svg.add('<rect x="932" y="658" width="620" height="300" rx="10" fill="#FEF2F2" stroke="#DC2626" stroke-width="2.4"/>')
    svg.add('<rect x="932" y="658" width="620" height="36" rx="8" fill="#B91C1C"/>')
    svg.add('<text x="1242" y="681" text-anchor="middle" font-size="12.5" font-weight="900" fill="#FFFFFF">WARNING: REPURPOSED ENDER 3 / CREALITY 42-34 6-PIN JST-PH CABLE!</text>')

    svg.add('<text x="950" y="716" font-size="11.2" font-weight="800" fill="#7F1D1D">Creality / Ender 3 steppers use a 6-pin JST-PH plug with CROSSED middle coil pairs:</text>')

    # Physical 6-pin JST-PH housing graphic (centered x=1022..1462, y=734..800)
    jx0, jy0 = 1032, 744
    svg.add(f'<rect x="{jx0}" y="{jy0}" width="420" height="58" rx="8" fill="#FFFFFF" stroke="#475569" stroke-width="2.2"/>')
    pin_info = [
        (1, "1A", "#2563EB", True),
        (2, "NC", "#94A3B8", False),
        (3, "2A", "#16A34A", True),
        (4, "1B", "#2563EB", True),
        (5, "NC", "#94A3B8", False),
        (6, "2B", "#16A34A", True),
    ]
    pin_xs = {}
    for idx, (pnum, plbl, pcol, used) in enumerate(pin_info):
        px_i = jx0 + 38 + idx * 69
        pin_xs[pnum] = px_i
        svg.add(f'<rect x="{px_i - 18}" y="{jy0 + 8}" width="36" height="42" rx="5" fill="{pcol if used else "#E2E8F0"}" stroke="#0F172A" stroke-width="1.4"/>')
        svg.add(f'<text x="{px_i}" y="{jy0 + 25}" text-anchor="middle" font-size="9.5" font-weight="900" fill="{"#FFFFFF" if used else "#64748B"}">Pin {pnum}</text>')
        svg.add(f'<text x="{px_i}" y="{jy0 + 42}" text-anchor="middle" font-size="10.5" font-weight="900" fill="{"#FFFFFF" if used else "#64748B"}">{plbl}</text>')

    # Crossing coil arcs below the JST-PH connector (draw both wire paths first, then labels cleanly on top!)
    svg.add(f'<path d="M {pin_xs[3]} {jy0 + 58} L {pin_xs[3]} {jy0 + 130} L {pin_xs[6]} {jy0 + 130} L {pin_xs[6]} {jy0 + 58}" fill="none" stroke="#16A34A" stroke-width="4" stroke-linejoin="round"/>')
    svg.add(f'<path d="M {pin_xs[1]} {jy0 + 58} L {pin_xs[1]} {jy0 + 94} L {pin_xs[4]} {jy0 + 94} L {pin_xs[4]} {jy0 + 58}" fill="none" stroke="#FEF2F2" stroke-width="8" stroke-linejoin="round"/>')
    svg.add(f'<path d="M {pin_xs[1]} {jy0 + 58} L {pin_xs[1]} {jy0 + 94} L {pin_xs[4]} {jy0 + 94} L {pin_xs[4]} {jy0 + 58}" fill="none" stroke="#2563EB" stroke-width="4" stroke-linejoin="round"/>')
    svg.add(f'<rect x="{(pin_xs[1] + pin_xs[4]) / 2 - 78:.1f}" y="{jy0 + 82}" width="156" height="24" rx="5" fill="#2563EB" stroke="#FFFFFF" stroke-width="1.5"/>')
    svg.add(f'<text x="{(pin_xs[1] + pin_xs[4]) / 2:.1f}" y="{jy0 + 98}" text-anchor="middle" font-size="10.5" font-weight="900" fill="#FFFFFF">COIL A: Pins 1 &amp; 4</text>')
    svg.add(f'<rect x="{(pin_xs[3] + pin_xs[6]) / 2 - 78:.1f}" y="{jy0 + 118}" width="156" height="24" rx="5" fill="#16A34A" stroke="#FFFFFF" stroke-width="1.5"/>')
    svg.add(f'<text x="{(pin_xs[3] + pin_xs[6]) / 2:.1f}" y="{jy0 + 134}" text-anchor="middle" font-size="10.5" font-weight="900" fill="#FFFFFF">COIL B: Pins 3 &amp; 6</text>')

    svg.add('<rect x="950" y="902" width="584" height="42" rx="7" fill="#FFFFFF" stroke="#DC2626" stroke-width="1.6"/>')
    svg.add('<text x="1242" y="920" text-anchor="middle" font-size="10.6" font-weight="900" fill="#991B1B">NEVER trust wire order/colors on repurposed printer harnesses!</text>')
    svg.add('<text x="1242" y="936" text-anchor="middle" font-size="10.2" font-weight="700" fill="#7F1D1D">Verify ~1–5 Ω pairs at the 4-pin DuPont end before plugging into TMC2209 1A/1B &amp; 2A/2B.</text>')

    _beg_footer_legend(svg, [
        ("#DC2626", "+12V_VMOT / PDN Warn"),
        ("#7C3AED", "3.3V VIO/MS1/MS2/PDN"),
        ("#0F172A", "Star GND (Black)"),
        ("#2563EB", "Coil A (1A / 1B)"),
        ("#16A34A", "Coil B (2A / 2B)"),
        ("#EAB308", "Vref Pot (EN/VM End)"),
    ])
    return svg.render()


def build_visual_power_buck_and_switches() -> str:
    svg = SvgCanvas(1600, 1067, bg="#F8FAFC")
    _beg_defs(svg)
    _beg_header(
        svg,
        title="Physical Component Guide — MP1584EN Buck, Caps, Switches & DC-022",
        subtitle="Exact polarity markings, multimeter checks, pin order, and star-ground wiring before energizing 12V!",
        badge="BENCH CARD · POWER & SWITCHES",
    )

    # =========================================================================
    # QUADRANT 1 (Top-Left: x=28..792, y=102..532, w=764, h=430): MP1584EN BUCK
    # =========================================================================
    svg.add('<g filter="url(#cardShadow)"><rect x="28" y="102" width="764" height="430" rx="14" fill="#FFFFFF" stroke="#0F766E" stroke-width="2.2"/></g>')
    svg.add('<rect x="28" y="102" width="764" height="38" rx="12" fill="#0F766E"/>')
    svg.add('<text x="410" y="126" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">1. MP1584EN 5.0V BUCK CONVERTER (ADJUSTABLE vs FIXED-5V BOARDS)</text>')

    # Realistic green MP1584EN PCB graphic (x=58..330, y=160..336)
    svg.add('<rect x="58" y="160" width="272" height="176" rx="10" fill="#15803D" stroke="#14532D" stroke-width="2.4"/>')
    svg.add('<text x="194" y="180" text-anchor="middle" font-size="10.2" font-weight="900" fill="#DCFCE7">MP1584EN (22 × 17 mm)</text>')
    # Corner solder pads: IN+, IN-, OUT+, OUT-
    pads = [
        (82, 204, "IN+", "#DC2626"),
        (82, 310, "IN−", "#0F172A"),
        (306, 204, "OUT+", "#DC2626"),
        (306, 310, "OUT−", "#0F172A"),
    ]
    for px_i, py_i, lbl, col in pads:
        svg.add(f'<circle cx="{px_i}" cy="{py_i}" r="10.5" fill="#FACC15" stroke="#854D0E" stroke-width="2"/>')
        svg.add(f'<circle cx="{px_i}" cy="{py_i}" r="4.2" fill="#F8FAFC"/>')
        _beg_pin_chip(svg, px_i + (19 if px_i < 200 else -19), py_i, lbl, col, "#FFFFFF",
                      align=("left" if px_i < 200 else "right"), w=48)
    # 4R7 Inductor + MP1584 IC + Brass Trimpot
    svg.add('<rect x="130" y="226" width="52" height="52" rx="6" fill="#334155" stroke="#0F172A" stroke-width="1.8"/>')
    svg.add('<text x="156" y="257" text-anchor="middle" font-size="12" font-weight="900" fill="#E2E8F0">4R7</text>')
    svg.add('<rect x="196" y="236" width="38" height="32" rx="3" fill="#0F172A" stroke="#64748B" stroke-width="1.2"/>')
    svg.add('<text x="215" y="255" text-anchor="middle" font-size="7.5" font-weight="800" fill="#CBD5E1">MP1584</text>')
    svg.add('<circle cx="264" cy="252" r="14" fill="#EAB308" stroke="#854D0E" stroke-width="2"/>')
    svg.add('<line x1="256" y1="252" x2="272" y2="252" stroke="#713F12" stroke-width="2.5"/>')
    svg.add('<text x="264" y="280" text-anchor="middle" font-size="8.4" font-weight="900" fill="#FEF08A">ADJ POT</text>')

    # Multimeter probing OUT+ / OUT- (x=358..770, y=164..332)
    svg.add('<rect x="358" y="164" width="412" height="168" rx="10" fill="#F0FDFA" stroke="#0D9488" stroke-width="1.8"/>')
    svg.add('<rect x="374" y="178" width="128" height="46" rx="6" fill="#DCFCE7" stroke="#166534" stroke-width="2"/>')
    svg.add('<text x="438" y="208" text-anchor="middle" font-size="22" font-weight="900" font-family="ui-monospace, Menlo, monospace" fill="#14532D">5.00 V</text>')
    svg.add('<text x="516" y="196" font-size="11.5" font-weight="900" fill="#0F766E">NO-LOAD METER CHECK</text>')
    svg.add('<text x="516" y="214" font-size="10.4" font-weight="700" fill="#115E59">Acceptable: 5.00 V ± 0.10 V</text>')
    svg.add('<text x="374" y="246" font-size="10.8" font-weight="800" fill="#DC2626">• RED Probe → OUT+   ·   BLACK Probe → OUT−</text>')
    svg.add('<text x="374" y="268" font-size="10.5" font-weight="700" fill="#334155">• Adjustable board: Trim pot (often CCW to lower)</text>')
    svg.add('<text x="374" y="285" font-size="10.5" font-weight="700" fill="#334155">  until meter reads exact 5.00 V with NO ESP32 wired.</text>')
    svg.add('<text x="374" y="308" font-size="10.5" font-weight="700" fill="#334155">• Fixed-5V / jumper board: Verify 5V solder bridge</text>')
    svg.add('<text x="374" y="324" font-size="10.5" font-weight="800" fill="#0F766E">  AND still confirm 5.00 V ± 0.10 V on multimeter!</text>')

    # Bottom warning strip inside Quadrant 1
    svg.add('<rect x="58" y="352" width="712" height="162" rx="10" fill="#FEF2F2" stroke="#DC2626" stroke-width="1.8"/>')
    svg.add('<text x="76" y="378" font-size="12" font-weight="900" fill="#991B1B">CRITICAL BUCK SAFETY CHECKS BEFORE CONNECTING ESP32:</text>')
    buck_notes = [
        "1. NEVER connect a fresh adjustable MP1584EN straight to ESP32 — factory output is often 9–12 V (instant death)!",
        "2. Wire MP1584EN OUT+ (5.00 V) ONLY to ESP32 5V / VIN (NEVER to ESP32 3V3 pin!).",
        "3. NEVER plug USB-C and external 5.0V VIN simultaneously unless VBUS protection diode is verified.",
        "4. Compact Silent Pro ONLY: Also trim XL4015 5A buck to 6.00 V no-load for the DS3225/35 servo.",
        "5. Unplug DC power completely after verifying 5.00 V before soldering/wiring the ESP32!",
    ]
    for i, line in enumerate(buck_notes):
        svg.add(f'<text x="76" y="{402 + i * 22}" font-size="10.6" font-weight="700" fill="#7F1D1D">{esc(line)}</text>')

    # =========================================================================
    # QUADRANT 2 (Top-Right: x=808..1572, y=102..532, w=764, h=430): CAPACITORS
    # =========================================================================
    svg.add('<g filter="url(#cardShadow)"><rect x="808" y="102" width="764" height="430" rx="14" fill="#FFFFFF" stroke="#DC2626" stroke-width="2.2"/></g>')
    svg.add('<rect x="808" y="102" width="764" height="38" rx="12" fill="#B91C1C"/>')
    svg.add('<text x="1190" y="126" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">2. POLARIZED ELECTROLYTIC vs NON-POLARIZED CERAMIC (104) CAPS</text>')

    # Left sub-card: Polarized Electrolytic (x=828..1224, y=158..514)
    svg.add('<rect x="828" y="158" width="396" height="356" rx="10" fill="#FFF7ED" stroke="#EA580C" stroke-width="1.8"/>')
    svg.add('<text x="1026" y="182" text-anchor="middle" font-size="12" font-weight="900" fill="#9A3412">POLARIZED ELECTROLYTIC (C1, C2, C3)</text>')

    # Large realistic electrolytic cylinder with white stripe + unequal legs
    ex, ey = 964, 200
    svg.add(f'<rect x="{ex}" y="{ey}" width="84" height="114" rx="12" fill="#1E293B" stroke="#0F172A" stroke-width="2.4"/>')
    svg.add(f'<rect x="{ex + 54}" y="{ey + 3}" width="24" height="108" rx="4" fill="#E2E8F0"/>')
    for sy in (ey + 28, ey + 60, ey + 92):
        svg.add(f'<text x="{ex + 66}" y="{sy}" text-anchor="middle" font-size="20" font-weight="900" fill="#0F172A">−</text>')
    svg.add(f'<text x="{ex + 26}" y="{ey + 64}" text-anchor="middle" font-size="24" font-weight="900" fill="#F87171">+</text>')
    # Legs: Left leg LONGER (+), Right leg SHORTER (-)
    svg.add(f'<line x1="{ex + 24}" y1="{ey + 114}" x2="{ex + 24}" y2="{ey + 174}" stroke="#94A3B8" stroke-width="4.5" stroke-linecap="round"/>')
    svg.add(f'<line x1="{ex + 60}" y1="{ey + 114}" x2="{ex + 60}" y2="{ey + 152}" stroke="#64748B" stroke-width="4.5" stroke-linecap="round"/>')
    # Callouts pointing to legs
    svg.add(f'<text x="{ex - 6}" y="{ey + 150}" text-anchor="end" font-size="11" font-weight="900" fill="#DC2626">LONGER LEG</text>')
    svg.add(f'<text x="{ex - 6}" y="{ey + 166}" text-anchor="end" font-size="10.2" font-weight="800" fill="#991B1B">(+) Positive Rail</text>')
    svg.add(f'<text x="{ex + 92}" y="{ey + 56}" font-size="11" font-weight="900" fill="#0F172A">WHITE STRIPE</text>')
    svg.add(f'<text x="{ex + 92}" y="{ey + 72}" font-size="10.2" font-weight="800" fill="#334155">= Negative (−)</text>')
    svg.add(f'<text x="{ex + 92}" y="{ey + 142}" font-size="11" font-weight="900" fill="#0F172A">SHORTER LEG</text>')
    svg.add(f'<text x="{ex + 92}" y="{ey + 158}" font-size="10.2" font-weight="800" fill="#334155">(−) Black GND</text>')

    svg.add('<rect x="844" y="390" width="364" height="110" rx="8" fill="#FFFFFF" stroke="#DC2626" stroke-width="1.5"/>')
    svg.add('<text x="856" y="410" font-size="10.5" font-weight="900" fill="#B91C1C">REVERSING POLARITY CAN POP / VENT THE CAP!</text>')
    svg.add('<text x="856" y="432" font-size="10.2" font-weight="700" fill="#0F172A">• C1 (XL): 470 µF 16V → +5.0V_LOGIC (+) / GND (−)</text>')
    svg.add('<text x="856" y="452" font-size="10.2" font-weight="700" fill="#0F172A">• C2 &amp; C3: 100 µF 25V → TMC VMOT (+) / GND_M (−)</text>')
    svg.add('<text x="856" y="472" font-size="10.2" font-weight="700" fill="#0F172A">• C1 (Compact): 2200 µF ≥16V → 6.0V Servo ONLY</text>')
    svg.add('<text x="856" y="492" font-size="9.8" fill="#64748B">Higher voltage rating (e.g. 25V or 35V) is always safe.</text>')

    # Right sub-card: Non-Polarized Ceramic 100nF (104) (x=1240..1552, y=158..514)
    svg.add('<rect x="1240" y="158" width="312" height="356" rx="10" fill="#F0FDF4" stroke="#16A34A" stroke-width="1.8"/>')
    svg.add('<text x="1396" y="182" text-anchor="middle" font-size="12" font-weight="900" fill="#166534">NON-POLARIZED CERAMIC (C4)</text>')

    # Ceramic disc capacitor marked "104"
    dx, dy = 1396, 258
    svg.add(f'<line x1="{dx - 16}" y1="{dy + 34}" x2="{dx - 16}" y2="{dy + 102}" stroke="#64748B" stroke-width="4" stroke-linecap="round"/>')
    svg.add(f'<line x1="{dx + 16}" y1="{dy + 34}" x2="{dx + 16}" y2="{dy + 102}" stroke="#64748B" stroke-width="4" stroke-linecap="round"/>')
    svg.add(f'<ellipse cx="{dx}" cy="{dy}" rx="44" ry="40" fill="#F59E0B" stroke="#B45309" stroke-width="2.5"/>')
    svg.add(f'<text x="{dx}" y="{dy + 8}" text-anchor="middle" font-size="24" font-weight="900" font-family="ui-monospace, Menlo, monospace" fill="#451A03">104</text>')
    svg.add(f'<text x="{dx}" y="{dy + 124}" text-anchor="middle" font-size="11.2" font-weight="900" fill="#166534">100 nF = 0.1 µF (Code "104")</text>')

    svg.add('<rect x="1256" y="396" width="280" height="104" rx="8" fill="#FFFFFF" stroke="#16A34A" stroke-width="1.5"/>')
    svg.add('<text x="1396" y="418" text-anchor="middle" font-size="10.8" font-weight="900" fill="#166534">NO POLARITY — EITHER WAY WORKS!</text>')
    svg.add('<text x="1268" y="440" font-size="10.1" font-weight="700" fill="#334155">• Wire directly across GPIO 14 ↔ GND</text>')
    svg.add('<text x="1268" y="458" font-size="10.1" font-weight="700" fill="#334155">  right at the ESP32 header pins.</text>')
    svg.add('<text x="1268" y="478" font-size="10.1" font-weight="700" fill="#334155">• Blocks stepper PWM EMI from false-</text>')
    svg.add('<text x="1268" y="494" font-size="10.1" font-weight="700" fill="#334155">  triggering the KW11-3Z home switch.</text>')

    # =========================================================================
    # QUADRANT 3 (Bottom-Left: x=28..792, y=548..978, w=764, h=430): SWITCHES
    # =========================================================================
    svg.add('<g filter="url(#cardShadow)"><rect x="28" y="548" width="764" height="430" rx="14" fill="#FFFFFF" stroke="#D97706" stroke-width="2.2"/></g>')
    svg.add('<rect x="28" y="548" width="764" height="38" rx="12" fill="#B45309"/>')
    svg.add('<text x="410" y="572" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">3. KW11-3Z 15.0° HOME MICROSWITCH (SW2) &amp; Ø12mm START BUTTON (SW1)</text>')

    # Left sub-card: KW11-3Z (x=46..478, y=602..960)
    svg.add('<rect x="46" y="602" width="432" height="358" rx="10" fill="#FFFBEB" stroke="#D97706" stroke-width="1.8"/>')
    svg.add('<text x="262" y="626" text-anchor="middle" font-size="12" font-weight="900" fill="#92400E">KW11-3Z LEVER MICROSWITCH (XL HOME)</text>')

    # Realistic KW11-3Z body (hinge on LEFT, lever sloping up-right, 3 pins pointing down)
    kx, ky = 148, 686
    # Metal lever hinged at left
    svg.add(f'<line x1="{kx + 18}" y1="{ky - 4}" x2="{kx + 210}" y2="{ky - 40}" stroke="#94A3B8" stroke-width="5" stroke-linecap="round"/>')
    svg.add(f'<circle cx="{kx + 18}" cy="{ky - 4}" r="5.5" fill="#475569"/>')
    svg.add(f'<circle cx="{kx + 210}" cy="{ky - 40}" r="8" fill="#F59E0B" stroke="#92400E" stroke-width="2"/>')
    svg.add(f'<text x="{kx + 18}" y="{ky - 18}" font-size="9.5" font-weight="800" fill="#78350F">HINGE (LEFT)</text>')
    # Red plunger button
    svg.add(f'<rect x="{kx + 126}" y="{ky - 16}" width="16" height="16" rx="3" fill="#DC2626"/>')
    # Black body (20 x 10.6 mm scaled)
    svg.add(f'<rect x="{kx}" y="{ky}" width="196" height="84" rx="6" fill="#1E293B" stroke="#0F172A" stroke-width="2.2"/>')
    # 2x M2 mount holes
    svg.add(f'<circle cx="{kx + 48}" cy="{ky + 42}" r="9" fill="#FFFBEB" stroke="#64748B" stroke-width="2"/>')
    svg.add(f'<circle cx="{kx + 148}" cy="{ky + 42}" r="9" fill="#FFFBEB" stroke="#64748B" stroke-width="2"/>')
    svg.add(f'<text x="{kx + 98}" y="{ky + 26}" text-anchor="middle" font-size="10.5" font-weight="900" fill="#F8FAFC">KW11-3Z</text>')
    svg.add(f'<text x="{kx + 98}" y="{ky + 68}" text-anchor="middle" font-size="8.5" font-weight="700" fill="#94A3B8">2× M2×16 (9.5mm)</text>')

    # 3 silver solder tabs pointing down: COM (left), NO (middle), NC (right)
    tabs = [
        (kx + 32, kx + 10, "COM", "→ Black", "Star GND", "#0F172A", True),
        (kx + 98, kx + 98, "NO", "→ GPIO 14", "+ C4 (104)", "#D97706", True),
        (kx + 164, kx + 186, "NC", "Leave", "OPEN", "#94A3B8", False),
    ]
    for tx, lx_lbl, tlbl, tdst1, tdst2, tcol, tused in tabs:
        svg.add(f'<rect x="{tx - 7}" y="{ky + 84}" width="14" height="30" rx="2" fill="#CBD5E1" stroke="#475569" stroke-width="1.5"/>')
        svg.add(f'<circle cx="{tx}" cy="{ky + 105}" r="3" fill="#FFFBEB"/>')
        svg.add(f'<rect x="{lx_lbl - 26}" y="{ky + 118}" width="52" height="21" rx="5" fill="{tcol}"/>')
        svg.add(f'<text x="{lx_lbl}" y="{ky + 132.5}" text-anchor="middle" font-size="10.2" font-weight="900" fill="#FFFFFF">{tlbl}</text>')
        svg.add(f'<text x="{lx_lbl}" y="{ky + 153}" text-anchor="middle" font-size="9.5" font-weight="{"900" if tused else "700"}" fill="{tcol}">{esc(tdst1)}</text>')
        svg.add(f'<text x="{lx_lbl}" y="{ky + 166}" text-anchor="middle" font-size="9.2" font-weight="{"800" if tused else "600"}" fill="{tcol}">{esc(tdst2)}</text>')

    # Continuity check box
    svg.add('<rect x="62" y="870" width="400" height="76" rx="8" fill="#FFFFFF" stroke="#D97706" stroke-width="1.5"/>')
    svg.add('<text x="74" y="891" font-size="10.8" font-weight="900" fill="#92400E">MULTIMETER CONTINUITY CHECK (COM ↔ NO):</text>')
    svg.add('<text x="74" y="912" font-size="10.4" font-weight="700" fill="#166534">• Lever RELAXED: OPEN (OL / no beep)</text>')
    svg.add('<text x="74" y="932" font-size="10.2" font-weight="700" fill="#1D4ED8">• Lever PRESSED: SHORT (&lt; 1 Ω / beep) · Check body text!</text>')

    # Right sub-card: SW1 Ø12mm Start Button (x=494..774, y=602..960)
    svg.add('<rect x="494" y="602" width="280" height="358" rx="10" fill="#ECFEFF" stroke="#0EA5B7" stroke-width="1.8"/>')
    svg.add('<text x="634" y="626" text-anchor="middle" font-size="12" font-weight="900" fill="#0E7490">SW1 — Ø12mm START BUTTON</text>')
    # Button icon
    svg.add('<circle cx="634" cy="704" r="46" fill="#CBD5E1" stroke="#475569" stroke-width="2.5"/>')
    svg.add('<circle cx="634" cy="704" r="32" fill="#0EA5B7" stroke="#0E7490" stroke-width="2"/>')
    svg.add('<text x="634" y="709" text-anchor="middle" font-size="13" font-weight="900" fill="#FFFFFF">START</text>')
    # Two bottom lugs (non-polarized)
    svg.add('<rect x="606" y="750" width="10" height="24" rx="2" fill="#CBD5E1" stroke="#475569" stroke-width="1.4"/>')
    svg.add('<rect x="652" y="750" width="10" height="24" rx="2" fill="#CBD5E1" stroke="#475569" stroke-width="1.4"/>')
    svg.add('<text x="598" y="794" text-anchor="middle" font-size="10.5" font-weight="900" fill="#0E7490">Pin 1 → IO 27</text>')
    svg.add('<text x="676" y="794" text-anchor="middle" font-size="10.5" font-weight="900" fill="#0F172A">Pin 2 → GND</text>')

    svg.add('<rect x="510" y="814" width="248" height="132" rx="8" fill="#FFFFFF" stroke="#0EA5B7" stroke-width="1.4"/>')
    svg.add('<text x="522" y="836" font-size="10.4" font-weight="800" fill="#0F172A">Mounts in Pod Lid (Ø12.2mm):</text>')
    svg.add('<text x="522" y="858" font-size="10.2" font-weight="700" fill="#334155">• Non-polarized (NO SPST)</text>')
    svg.add('<text x="522" y="878" font-size="10.2" font-weight="700" fill="#334155">• Short (&lt;1.2s): Start Scan</text>')
    svg.add('<text x="522" y="898" font-size="10.2" font-weight="700" fill="#334155">• Long (≥1.5s): Abort &amp; Stop</text>')
    svg.add('<text x="522" y="918" font-size="10.2" font-weight="700" fill="#334155">• Hold ≥2s at boot: Wi-Fi AP</text>')
    svg.add('<text x="522" y="938" font-size="9.8" font-weight="700" fill="#0E7490">Continuity: OPEN → SHORT</text>')

    # =========================================================================
    # QUADRANT 4 (Bottom-Right: x=808..1572, y=548..978, w=764, h=430): DC-022 & WAGO
    # =========================================================================
    svg.add('<g filter="url(#cardShadow)"><rect x="808" y="548" width="764" height="430" rx="14" fill="#FFFFFF" stroke="#1E293B" stroke-width="2.2"/></g>')
    svg.add('<rect x="808" y="548" width="764" height="38" rx="12" fill="#1E293B"/>')
    svg.add('<text x="1190" y="572" text-anchor="middle" font-size="13.5" font-weight="900" fill="#FFFFFF">4. DC-022 PANEL-MOUNT JACK (Ø11.6 mm) &amp; WAGO 221-415 STAR GROUND</text>')

    # Left sub-card: DC-022 Barrel Jack (x=828..1186, y=602..960)
    svg.add('<rect x="828" y="602" width="358" height="358" rx="10" fill="#F8FAFC" stroke="#475569" stroke-width="1.8"/>')
    svg.add('<text x="1007" y="626" text-anchor="middle" font-size="12" font-weight="900" fill="#0F172A">DC-022 BARREL JACK (5.5 × 2.1 mm)</text>')

    # Front concentric barrel polarity graphic
    svg.add('<circle cx="916" cy="706" r="42" fill="#1E293B" stroke="#0F172A" stroke-width="2.2"/>')
    svg.add('<circle cx="916" cy="706" r="28" fill="#CBD5E1" stroke="#64748B" stroke-width="2"/>')
    svg.add('<circle cx="916" cy="706" r="19" fill="#0F172A"/>')
    svg.add('<circle cx="916" cy="706" r="8" fill="#FACC15" stroke="#DC2626" stroke-width="2.2"/>')
    svg.add('<text x="916" y="768" text-anchor="middle" font-size="9.8" font-weight="800" fill="#475569">Fits Ø11.6 mm Pod Bore</text>')

    # Rear solder lugs diagram
    svg.add('<rect x="1014" y="660" width="152" height="106" rx="8" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1.4"/>')
    svg.add('<text x="1090" y="680" text-anchor="middle" font-size="10.2" font-weight="900" fill="#0F172A">POLARITY (CENTER +)</text>')
    svg.add('<circle cx="1032" cy="704" r="6" fill="#DC2626"/>')
    svg.add('<text x="1044" y="708" font-size="10.6" font-weight="900" fill="#DC2626">Center Pin = +12V</text>')
    svg.add('<text x="1044" y="724" font-size="9.5" fill="#475569">(Red 20 AWG → Bus)</text>')
    svg.add('<circle cx="1032" cy="744" r="6" fill="#0F172A"/>')
    svg.add('<text x="1044" y="748" font-size="10.6" font-weight="900" fill="#0F172A">Outer Sleeve = GND</text>')
    svg.add('<text x="1044" y="762" font-size="9.5" fill="#475569">(Black 20 AWG → Wago)</text>')

    svg.add('<rect x="844" y="786" width="326" height="158" rx="8" fill="#FEF2F2" stroke="#DC2626" stroke-width="1.5"/>')
    svg.add('<text x="856" y="808" font-size="10.8" font-weight="900" fill="#991B1B">VERIFY LUGS WITH MULTIMETER FIRST!</text>')
    svg.add('<text x="856" y="830" font-size="10.2" font-weight="700" fill="#7F1D1D">• Plug in your 12V PSU with nothing else</text>')
    svg.add('<text x="856" y="846" font-size="10.2" font-weight="700" fill="#7F1D1D">  wired &amp; probe lugs in DC Volts mode:</text>')
    svg.add('<text x="856" y="868" font-size="10.2" font-weight="800" fill="#166534">  +12.0 V = Red on (+), Black on (−)!</text>')
    svg.add('<text x="856" y="888" font-size="10.2" font-weight="800" fill="#B91C1C">  −12.0 V = SWAPPED! Reverse leads.</text>')
    svg.add('<text x="856" y="910" font-size="9.8" fill="#334155">• Nut installs inside pod 18mm recess</text>')
    svg.add('<text x="856" y="926" font-size="9.8" fill="#334155">  (2.5 mm wall thickness — zero clash).</text>')

    # Right sub-card: Wago 221-415 Star Ground (x=1202..1552, y=602..960)
    svg.add('<rect x="1202" y="602" width="350" height="358" rx="10" fill="#F1F5F9" stroke="#334155" stroke-width="1.8"/>')
    svg.add('<text x="1377" y="626" text-anchor="middle" font-size="12" font-weight="900" fill="#0F172A">WAGO 221-415 STAR GROUND HUB</text>')

    # Realistic 5-way Wago lever nut drawing
    wx, wy = 1244, 650
    svg.add(f'<rect x="{wx}" y="{wy}" width="266" height="96" rx="10" fill="#E2E8F0" stroke="#475569" stroke-width="2.2"/>')
    svg.add(f'<rect x="{wx + 12}" y="{wy + 54}" width="242" height="14" rx="3" fill="#B45309"/>')
    for i in range(5):
        lx = wx + 22 + i * 50
        svg.add(f'<rect x="{lx}" y="{wy + 10}" width="32" height="40" rx="5" fill="#F97316" stroke="#C2410C" stroke-width="1.8"/>')
        svg.add(f'<line x1="{lx + 16}" y1="{wy + 96}" x2="{lx + 16}" y2="{wy + 132}" stroke="#0F172A" stroke-width="5" stroke-linecap="round"/>')
    svg.add(f'<text x="{wx + 133}" y="{wy + 86}" text-anchor="middle" font-size="9.5" font-weight="900" fill="#0F172A">INTERNAL COPPER BUS (ALL 5 PORTS TIED)</text>')

    svg.add('<rect x="1218" y="796" width="318" height="148" rx="8" fill="#FFFFFF" stroke="#334155" stroke-width="1.5"/>')
    svg.add('<text x="1230" y="818" font-size="10.6" font-weight="900" fill="#0F172A">ALL BLACK GROUNDS MEET HERE:</text>')
    svg.add('<text x="1230" y="840" font-size="10.1" font-weight="700" fill="#334155">• Port 1: DC-022 (−) PSU Return (20 AWG)</text>')
    svg.add('<text x="1230" y="858" font-size="10.1" font-weight="700" fill="#334155">• Port 2: MP1584EN IN− / OUT− + C1 (−)</text>')
    svg.add('<text x="1230" y="876" font-size="10.1" font-weight="700" fill="#334155">• Port 3: ESP32 GND + C4 (104) + SW1/SW2</text>')
    svg.add('<text x="1230" y="894" font-size="10.1" font-weight="700" fill="#334155">• Port 4: TMC2209 #1 GND &amp; GND_M + C2 (−)</text>')
    svg.add('<text x="1230" y="912" font-size="10.1" font-weight="700" fill="#334155">• Port 5: TMC2209 #2 GND &amp; GND_M + C3 (−)</text>')
    svg.add('<text x="1230" y="934" font-size="9.6" font-weight="800" fill="#0E7490">Wire: 20 AWG power · 22–26 AWG logic/coils</text>')

    _beg_footer_legend(svg, [
        ("#0F766E", "MP1584EN = 5.00V ±0.10V"),
        ("#DC2626", "Center (+) / Longer Leg (+)"),
        ("#0F172A", "White Stripe (−) / Star GND"),
        ("#16A34A", "Ceramic 104 = Non-Polarized"),
        ("#D97706", "KW11-3Z: COM→GND, NO→IO14"),
    ])
    return svg.render()


def build_visual_bench_bringup_steps() -> str:
    svg = SvgCanvas(1600, 1067, bg="#F8FAFC")
    _beg_defs(svg)
    _beg_header(
        svg,
        title="6-Step Safe Bench Bring-Up Flowchart (Smoke-Free Bring-Up Order)",
        subtitle="Execute Steps 1 → 6 strictly in order. Never pass a red STOP & CHECK gate until every item is verified!",
        badge="SAFETY FLOWCHART · BRING-UP",
    )

    # Top Hard Safety Banner (y=98..148)
    svg.add('<rect x="28" y="98" width="1544" height="50" rx="10" fill="#7F1D1D" stroke="#DC2626" stroke-width="2.2"/>')
    svg.add('<text x="800" y="128" text-anchor="middle" font-size="13.2" font-weight="900" fill="#FEF2F2">HARD RULES:   (1) NEVER plug USB-C + 5V VIN together    ·    (2) NEVER hot-plug stepper coils w/ 12V ON (wait 5 s!)    ·    (3) NO PHONE for -2° probe!</text>')

    def _draw_step_card(
        x: float,
        y: float,
        w: float,
        h: float,
        num: str,
        title: str,
        stage_tag: str,
        stage_bg: str,
        stage_fg: str,
        accent: str,
        bullets: List[str],
        gate_text: str,
        gate_is_pass: bool = False,
    ) -> None:
        svg.add(f'<g filter="url(#cardShadow)"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="#FFFFFF" stroke="{accent}" stroke-width="2.4"/></g>')
        svg.add(f'<rect x="{x}" y="{y}" width="{w}" height="48" rx="12" fill="{accent}"/>')
        svg.add(f'<circle cx="{x + 28}" cy="{y + 24}" r="16" fill="#FFFFFF"/>')
        svg.add(f'<text x="{x + 28}" y="{y + 30}" text-anchor="middle" font-size="16" font-weight="900" fill="{accent}">{esc(num)}</text>')
        svg.add(f'<text x="{x + 54}" y="{y + 30}" font-size="14.2" font-weight="900" fill="#FFFFFF">{esc(title)}</text>')

        # Stage status pill
        svg.add(f'<rect x="{x + 16}" y="{y + 60}" width="{w - 32}" height="28" rx="6" fill="{stage_bg}" stroke="{stage_fg}" stroke-width="1.3"/>')
        svg.add(f'<text x="{x + w / 2}" y="{y + 78}" text-anchor="middle" font-size="10.8" font-weight="900" fill="{stage_fg}">{esc(stage_tag)}</text>')

        # Bullet items
        for idx, line in enumerate(bullets):
            by = y + 114 + idx * 36
            svg.add(f'<circle cx="{x + 24}" cy="{by - 4}" r="3.5" fill="{accent}"/>')
            svg.add(f'<text x="{x + 36}" y="{by}" font-size="11.2" font-weight="700" fill="#1E293B">{esc(line)}</text>')

        # Bottom STOP / PASS Gate box
        g_bg = "#DCFCE7" if gate_is_pass else "#FEF2F2"
        g_bd = "#16A34A" if gate_is_pass else "#DC2626"
        g_fg = "#14532D" if gate_is_pass else "#991B1B"
        svg.add(f'<rect x="{x + 14}" y="{y + h - 54}" width="{w - 28}" height="40" rx="8" fill="{g_bg}" stroke="{g_bd}" stroke-width="2"/>')
        svg.add(f'<text x="{x + w / 2}" y="{y + h - 29}" text-anchor="middle" font-size="11.2" font-weight="900" fill="{g_fg}">{esc(gate_text)}</text>')

    def _draw_flow_arrow(x1: float, y: float, x2: float) -> None:
        svg.add(f'<line x1="{x1}" y1="{y}" x2="{x2 - 14}" y2="{y}" stroke="#DC2626" stroke-width="5" stroke-linecap="round"/>')
        svg.add(f'<polygon points="{x2},{y} {x2 - 18},{y - 11} {x2 - 18},{y + 11}" fill="#DC2626"/>')
        svg.add(f'<rect x="{(x1 + x2) / 2 - 22:.1f}" y="{y - 26}" width="44" height="18" rx="4" fill="#DC2626"/>')
        svg.add(f'<text x="{(x1 + x2) / 2:.1f}" y="{y - 13.5}" text-anchor="middle" font-size="9" font-weight="900" fill="#FFFFFF">GATE</text>')

    # Row 1: Steps 1 -> 2 -> 3 (y=168..524, h=356; cards w=468 at x=28, 566, 1104)
    _draw_step_card(
        28, 168, 468, 356, "1", "Trim / Verify Buck 5.00 V",
        "SAFE TODAY (With Any 12V Bench Source · NO LOAD!)", "#ECFDF5", "#047857", "#0F766E",
        [
            "Connect ONLY 12V DC to MP1584EN IN+ / IN−.",
            "Keep ESP32 & all loads completely DISCONNECTED.",
            "Probe OUT+ / OUT−: exact 5.00 V ± 0.10 V on meter.",
            "Adjustable: trim pot · Fixed-5V: verify 5V bridge.",
            "Compact Silent Pro: also trim XL4015 to 6.00 V.",
        ],
        "STOP & CHECK: Unplug 12V DC before Step 2!",
    )
    _draw_flow_arrow(500, 346, 562)

    _draw_step_card(
        566, 168, 468, 356, "2", "Bare USB-C Flash & XL Config",
        "SAFE TODAY (DC UNPLUGGED — USB-C ONLY!)", "#EFF6FF", "#1D4ED8", "#2563EB",
        [
            "Plug bare ESP32-WROOM-32 via USB-C (no VIN!).",
            "Flash firmware/esp32_orbitscan_rig (pio upload).",
            "Join WPA2 OrbitScan-Rig-Setup (192.168.4.1).",
            "Pick AutoRig XL (MG20 20:1) or Silent Pro NEMA17.",
            "Confirm saved in NVS (confirm_hardware: true).",
        ],
        "STOP & CHECK: Unplug USB-C before wiring VIN!",
    )
    _draw_flow_arrow(1038, 346, 1100)

    _draw_step_card(
        1104, 168, 468, 356, "3", "Power Bus & Polarity Check",
        "POWER OFF! (Wait for Caps, R1/R2 & DC-022)", "#FFFBEB", "#B45309", "#D97706",
        [
            "Wire DC-022, Wago Star GND, C1 (470µF), C2/C3 (100µF).",
            "Wire R1/R2 10kΩ (EN→3V3) & C4 100nF (104) on IO14.",
            "Check EVERY electrolytic white stripe (−) → GND.",
            "Ohm-check +12V↔GND & +5V↔GND: NO shorts!",
            "Confirm VIO=MS1=MS2=3V3 + TMC #2 PDN_UART→3V3.",
        ],
        "STOP & CHECK: Fix any short/reversed cap first!",
    )

    # Row transition bar (y=538..576)
    svg.add('<rect x="28" y="538" width="1544" height="38" rx="9" fill="#FEE2E2" stroke="#DC2626" stroke-width="1.8"/>')
    svg.add('<text x="800" y="562" text-anchor="middle" font-size="12" font-weight="900" fill="#991B1B">ALL GATES 1–3 VERIFIED?  ⬇  PROCEED TO LIVE CALIBRATION &amp; MOTOR CONNECTION (STEPS 4 → 6)  ⬇</text>')

    # Row 2: Steps 4 -> 5 -> 6 (y=590..978, h=388)
    _draw_step_card(
        28, 590, 468, 388, "4", "TMC2209 Logic & Vref Tune",
        "LIVE 12V — MOTORS MUST BE UNPLUGGED!", "#F5F3FF", "#6D28D9", "#7C3AED",
        [
            "Confirm USB-C out, heatsinks clear, motors UNPLUGGED.",
            "Plug 12V 5A PSU (DC-022): check nothing gets hot.",
            "Verify 3.3V on VIO, MS1, MS2 & TMC #2 PDN_UART.",
            "Probe Vref (Black→GND, Red→brass pot screw):",
            "• TT #1: 0.85–1.00V (42-34: 0.80–0.90V)",
            "• EL #2: 1.35–1.45V (17HS15: 1.30–1.35V)",
        ],
        "STOP & CHECK: Unplug 12V & WAIT 5 SECONDS!",
    )
    _draw_flow_arrow(500, 784, 562)

    _draw_step_card(
        566, 590, 468, 388, "5", "Plug Coils & Switches",
        "POWER OFF! (Confirm Caps Discharged < 0.5V)", "#E0F2FE", "#0369A1", "#0284C7",
        [
            "Confirm 12V PSU is UNPLUGGED for at least 5 seconds.",
            "Ohm-verify motor coil pairs (~1–5 Ω = same coil).",
            "Watch Ender 3 6-pin JST-PH crossed pins (1-4 & 3-6)!",
            "Plug Coil A → 1A/1B and Coil B → 2A/2B firmly.",
            "Wire KW11-3Z (COM→GND, NO→IO14) & SW1 (IO27).",
            "Remove printed tilt lock pins from XL towers!",
        ],
        "STOP & CHECK: NO PHONE on cradle & USB-C out!",
    )
    _draw_flow_arrow(1038, 784, 1100)

    _draw_step_card(
        1104, 590, 468, 388, "6", "Smoke Test, Switch & -2° Probe",
        "FINAL CHECK — KEEP PHONE OFF CRADLE!", "#F0FDF4", "#15803D", "#16A34A",
        [
            "Power 12V: IO23/IO13 boot HIGH (motors cool & silent).",
            "Tap SW1 Start Button → blue LED double-blinks.",
            "Check /api/status: press KW11-3Z → home flips true.",
            "Run Test -2° Probe (bounded ±3° @ 3°/s, NO phone!):",
            "• Moves DOWN to KW11-3Z → Click Home Arm Now!",
            "• Moves UP → Toggle elev_dir_invert & re-probe!",
        ],
        "PASS: Homed at 15° (park 20°) · Safe to mount phone!",
        gate_is_pass=True,
    )

    # Bottom Firmware Interlocks Strip (y=994..1048)
    svg.add('<rect x="28" y="994" width="1544" height="54" rx="10" fill="#0F172A" stroke="#334155" stroke-width="1.6"/>')
    svg.add('<text x="800" y="1017" text-anchor="middle" font-size="11.8" font-weight="900" fill="#38BDF8">FIRMWARE SAFETY INTERLOCKS (main.cpp v0.2.0)</text>')
    svg.add('<text x="800" y="1037" text-anchor="middle" font-size="11" font-weight="600" fill="#E2E8F0">GPIO 23 &amp; 13 EN driven HIGH first in setup()  ·  HTTP 409 unhomed stepper lock  ·  confirm_hardware: true  ·  ±3° probe  ·  ELEV_EN held on /stop</text>')

    return svg.render()


# =============================================================================
# PART 3: INTERACTIVE SELF-CONTAINED HTML VIEWER (wiring_viewer.html)
# =============================================================================

def build_wiring_viewer_html(svgs: dict[str, str]) -> str:
    def strip_xml_decl(s: str) -> str:
        if s.startswith("<?xml"):
            return s.split("\n", 1)[1]
        return s

    panels = [
        ("beg-xl", "AutoRig XL Beginner Guide", "beginner_wiring_xl_dual_stepper.svg", strip_xml_decl(svgs["beginner_wiring_xl_dual_stepper.svg"])),
        ("vis-bringup", "6-Step Safe Bring-Up", "visual_bench_bringup_steps.svg", strip_xml_decl(svgs["visual_bench_bringup_steps.svg"])),
        ("vis-esp32", "ESP32 Physical Pinout", "visual_esp32_pinout_map.svg", strip_xml_decl(svgs["visual_esp32_pinout_map.svg"])),
        ("vis-tmc", "TMC2209 Vref & Coils", "visual_tmc2209_vref_and_coils.svg", strip_xml_decl(svgs["visual_tmc2209_vref_and_coils.svg"])),
        ("vis-pwr", "Buck, Caps, Switches & DC-022", "visual_power_buck_and_switches.svg", strip_xml_decl(svgs["visual_power_buck_and_switches.svg"])),
        ("eng-xl", "AutoRig XL Schematic", "schematic_xl_dual_stepper.svg", strip_xml_decl(svgs["schematic_xl_dual_stepper.svg"])),
        ("beg-pro", "Compact: Silent Pro", "beginner_wiring_silent_pro.svg", strip_xml_decl(svgs["beginner_wiring_silent_pro.svg"])),
        ("beg-std", "Compact: Standard", "beginner_wiring_standard.svg", strip_xml_decl(svgs["beginner_wiring_standard.svg"])),
        ("eng-pro", "Schematic: Silent Pro", "schematic_silent_pro_nema17.svg", strip_xml_decl(svgs["schematic_silent_pro_nema17.svg"])),
        ("eng-std", "Schematic: Standard", "schematic_standard_28byj48.svg", strip_xml_decl(svgs["schematic_standard_28byj48.svg"])),
    ]

    tab_btns = []
    panel_divs = []
    for idx, (pid, label, fname, content) in enumerate(panels):
        active = " active" if idx == 0 else ""
        selected = "true" if idx == 0 else "false"
        tab_btns.append(
            f'<button class="tab-btn{active}" role="tab" aria-selected="{selected}" '
            f'data-target="{pid}" onclick="selectTab(\'{pid}\')">{esc(label)}</button>'
        )
        panel_divs.append(
            f'<section id="panel-{pid}" class="diagram-panel{active}" role="tabpanel" data-file="{esc(fname)}">'
            f'<div class="svg-stage">{content}</div>'
            f'</section>'
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>OrbitScan AutoRig v0.2 — Interactive Wiring &amp; Schematic Viewer</title>
  <style>
    :root {{
      --bg: #0f172a;
      --surface: #1e293b;
      --border: rgba(148, 163, 184, 0.25);
      --fg: #f8fafc;
      --muted: #94a3b8;
      --accent: #0ea5b7;
      --accent-soft: rgba(14, 165, 183, 0.16);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: transparent;
      color: var(--fg);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, system-ui, sans-serif;
      display: flex;
      flex-direction: column;
    }}
    header {{
      padding: 16px 24px;
      border-bottom: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      background: rgba(15, 23, 42, 0.96);
    }}
    .brand h1 {{
      margin: 0;
      font-size: 18px;
      font-weight: 800;
      letter-spacing: -0.01em;
    }}
    .brand p {{
      margin: 3px 0 0;
      font-size: 12.5px;
      color: var(--muted);
    }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }}
    .tabs {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      padding: 12px 24px;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
    }}
    .tab-btn {{
      appearance: none;
      border: 1px solid var(--border);
      background: rgba(15, 23, 42, 0.6);
      color: #cbd5e1;
      padding: 9px 14px;
      border-radius: 10px;
      font-size: 13px;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.15s ease;
    }}
    .tab-btn:hover {{ border-color: var(--accent); color: #ffffff; }}
    .tab-btn.active {{
      background: var(--accent);
      border-color: var(--accent);
      color: #082f49;
    }}
    .ctrl-btn {{
      appearance: none;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--fg);
      padding: 7px 12px;
      border-radius: 8px;
      font-size: 12.5px;
      font-weight: 700;
      cursor: pointer;
    }}
    .ctrl-btn:hover {{ border-color: var(--accent); }}
    main {{
      flex: 1;
      padding: 18px 24px 28px;
      overflow: auto;
    }}
    .diagram-panel {{ display: none; }}
    .diagram-panel.active {{ display: block; }}
    .svg-stage {{
      background: #ffffff;
      border-radius: 14px;
      border: 1px solid var(--border);
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.35);
      overflow: auto;
      padding: 8px;
    }}
    .svg-stage svg {{
      display: block;
      width: 100%;
      height: auto;
      transform-origin: top left;
      transition: width 0.15s ease;
    }}
    footer {{
      padding: 12px 24px;
      border-top: 1px solid var(--border);
      font-size: 12px;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }}
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <h1>OrbitScan AutoRig v0.2 — Wiring &amp; Schematic Viewer</h1>
      <p>Switch between Beginner Illustrated Guides and Engineering KiCad/IEEE Schematics · ESP32 Firmware v0.2.0</p>
    </div>
    <div class="toolbar">
      <button class="ctrl-btn" onclick="adjustZoom(-20)" aria-label="Zoom out">− Zoom</button>
      <button class="ctrl-btn" id="zoomReadout" onclick="resetZoom()" aria-label="Reset zoom">100%</button>
      <button class="ctrl-btn" onclick="adjustZoom(20)" aria-label="Zoom in">+ Zoom</button>
    </div>
  </header>
  <nav class="tabs" role="tablist" aria-label="Wiring diagram selector">
    {"".join(tab_btns)}
  </nav>
  <main>
    {"".join(panel_divs)}
  </main>
  <footer>
    <span>OrbitScan AutoRig v0.2 · Studio &amp; XL Dual-Stepper · Hardware License: CERN-OHL-S v2</span>
    <span>Safety: Always dial buck converters &amp; TMC2209 Vref with a multimeter before connecting ESP32 or motors.</span>
  </footer>
  <script>
    let currentZoom = 100;
    function applyZoom() {{
      document.querySelectorAll('.svg-stage svg').forEach((el) => {{
        el.style.width = currentZoom + '%';
      }});
      const rd = document.getElementById('zoomReadout');
      if (rd) rd.textContent = currentZoom + '%';
    }}
    function adjustZoom(delta) {{
      currentZoom = Math.max(60, Math.min(240, currentZoom + delta));
      applyZoom();
    }}
    function resetZoom() {{
      currentZoom = 100;
      applyZoom();
    }}
    function selectTab(id) {{
      document.querySelectorAll('.tab-btn').forEach((btn) => {{
        const active = btn.getAttribute('data-target') === id;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
      }});
      document.querySelectorAll('.diagram-panel').forEach((panel) => {{
        panel.classList.toggle('active', panel.id === 'panel-' + id);
      }});
    }}
  </script>
</body>
</html>
"""


def main() -> None:
    svgs = {
        "schematic_silent_pro_nema17.svg": build_schematic_silent_pro(),
        "schematic_standard_28byj48.svg": build_schematic_standard(),
        "schematic_xl_dual_stepper.svg": build_schematic_xl_dual_stepper(),
        "beginner_wiring_silent_pro.svg": build_beginner_silent_pro(),
        "beginner_wiring_standard.svg": build_beginner_standard(),
        "beginner_wiring_xl_dual_stepper.svg": build_beginner_xl_dual_stepper(),
        "visual_esp32_pinout_map.svg": build_visual_esp32_pinout_map(),
        "visual_tmc2209_vref_and_coils.svg": build_visual_tmc2209_vref_and_coils(),
        "visual_power_buck_and_switches.svg": build_visual_power_buck_and_switches(),
        "visual_bench_bringup_steps.svg": build_visual_bench_bringup_steps(),
    }
    for name, content in svgs.items():
        ET.fromstring(content)  # Strict XML validation before saving!
        (OUT_DIR / name).write_text(content, encoding="utf-8")
        print(f"Wrote {OUT_DIR / name} ({len(content):,} bytes) [XML OK]")

    viewer = build_wiring_viewer_html(svgs)
    (OUT_DIR / "wiring_viewer.html").write_text(viewer, encoding="utf-8")
    print(f"Wrote {OUT_DIR / 'wiring_viewer.html'} ({len(viewer):,} bytes)")


if __name__ == "__main__":
    main()
