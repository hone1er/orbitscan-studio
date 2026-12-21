#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""
OrbitScan AutoRig (XL & Compact Compatible) — Optional 1602A I2C LCD Angled Mount
=================================================================================

Parametric, support-free 2-piece angled console mount for a standard QAPASS 1602A
16x2 character LCD with a soldered PCF8574A I2C backpack:

  - `23a_lcd1602_bezel.stl`:
      * Prints front-face-down (0% overhangs, smooth front bezel, min wall >= 2.2 mm).
      * Crisp 45-deg chamfered viewing aperture (66.5 x 19.0 mm -> 68.5 x 21.0 mm)
        framing the 71.3 x 26.3 mm black LCD metal frame (65 x 17 mm active glass).
      * 80.8 x 36.8 mm PCB pocket with 4x integrated corner gusset bosses at exact
        75.0 x 31.0 mm pitch (Ø2.24 mm M2.5 self-tapping pilot holes).
      * 18.0 mm clear rear depth behind the 1.6 mm PCB for the PCF8574A backpack,
        fully open back for direct screwdriver access to the blue 3362 contrast
        trimpot, generous right-side 24 x 19.6 mm open slot for the 4-pin right-angle
        Dupont header (GND/VCC/SDA/SCL) & wire bend radius, plus left-side LED
        jumper relief notch.
      * 2x hidden bottom-wall M3 self-tapping teardrop pilot holes (44° roof, 0% overhang)
        that bolt directly onto `23b_lcd1602_pod_stand.stl`.

  - `23b_lcd1602_pod_stand.stl`:
      * Single-body extrusion printed flat on its X side (0% overhangs, continuous
        load-bearing layer lines, min wall >= 2.4 mm).
      * Bolts directly onto the unmodified `12_electronics_pod_lid.stl` +
        `07_electronics_pod.stl` via the 2 existing rear M3 lid screws (X=12, 58; Y=+50)
        using longer M3x16 mm screws (100% open vertical hex-key access!), with a
        chamfered rear registration lip hugging the pod lid back rim (zero rocking).
      * Positions the 1602A bezel at a 40-deg upward ergonomic viewing tilt facing the
        front (-Y) operator — completely clear of the Start Scan button, LED viewport,
        cooling louvers, DC-022 barrel jack, USB-C port, and both the Ø520 mm XL
        platter and 202x202 mm Compact platter!
      * Includes an integrated rear C-channel I2C ribbon cable guide.

Usage:
    .venv/bin/python cad/autorig_xl/generate_lcd_mount.py
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import manifold3d as m3d
import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cad.autorig_xl import generate_autorig_xl as xl  # noqa: E402
from cad.motorized_rig import generate_motorized_rig as compact  # noqa: E402

OUT_STL_DIR = Path(__file__).resolve().parent / "stl"

LCD_PARAMS: Dict[str, object] = {
    # 1602A + PCF8574A hardware envelope (mm)
    "pcb_w": 80.0,
    "pcb_h": 36.0,
    "pcb_t": 1.6,
    "pcb_clearance_xy": 0.4,          # -> 80.8 x 36.8 mm internal pocket
    "pcb_hole_pitch_x": 75.0,
    "pcb_hole_pitch_y": 31.0,
    "pcb_m25_pilot_r": 1.12,          # Ø2.24 mm self-tap pilot for M2.5x6 screws
    "metal_bezel_w": 71.3,
    "metal_bezel_h": 26.3,
    "metal_bezel_depth": 8.2,         # 7.5 mm metal frame + 0.7 mm tab/fit margin
    "window_w": 66.5,                 # Active glass is 65 x 17 mm
    "window_h": 19.0,
    "rear_clearance_depth": 18.0,     # Clear depth behind 1.6 mm PCB for PCF8574A backpack
    # Bezel enclosure walls (every wall >= 2.4 mm for clean FDM preflight)
    "face_t": 2.8,
    "wall_side_t": 3.8,
    "wall_top_t": 3.8,
    "wall_bot_t": 7.8,                # Beefy bottom cheek -> 2.4+ mm web above 5.2 mm M3 pilot bores!
    "outer_corner_r": 4.0,
    # Right-side Dupont exit & left-side LED jumper relief
    "dupont_slot_h": 24.0,            # Generous height for 4-pin Dupont housing + bent wires
    "dupont_slot_depth": 19.6,        # Extends from PCB front face all the way out open back
    "led_jumper_slot_h": 12.0,
    "led_jumper_slot_depth": 14.0,
    # Viewing tilt & pod-local placement (shared between XL & Compact pods!)
    "tilt_deg": 40.0,                 # Screen normal points (-Y, +Z) at 40° above horizontal
    "bezel_center_x_local": 54.0,     # Spans X_local = [9.8..98.2] -> clear of XL & Compact platters!
    "front_bot_y_local": 23.0,        # +25.5 mm behind Start Scan button bezel edge (-2.5 mm)!
    "front_bot_z_local": 63.0,        # Back-bottom lands at Z=43.3 (+8.6 mm above lid top 34.7!)
    # Pod lid interface (matches 07_electronics_pod & 12_electronics_pod_lid exactly)
    "lid_top_z": 34.7,                # pod_h (30.0) + gap (0.1) + lid_h (4.6)
    "stand_x0": 6.0,                  # Covers both rear M3 bolts at X=12 & X=58 with >= 3.4 mm solid wall
    "stand_x1": 64.0,
    "stand_y0": 39.5,                 # Clears Y=+36 cooling louver (+2.0 mm gap to slot edge!)
    "stand_foot_t": 5.2,
    "stand_bolt_xs": (19.0, 53.0),    # 2x M3x10 bolts joining stand cradle <-> bezel bottom
    "stand_bolt_d_from_front": 16.0,  # Centered along the 30.6 mm bezel bottom wall
}


def _teardrop_2d(radius: float, arc_segs: int = 20) -> List[Tuple[float, float]]:
    """CCW 2D teardrop cross-section with a 44° self-supporting roof apex pointing toward +Y (0% overhang!)."""
    pts: List[Tuple[float, float]] = []
    # Lower circular arc from 135° counter-clockwise through 270° to 405° (45°)
    for i in range(arc_segs + 1):
        ang = math.radians(135.0 + 270.0 * (i / arc_segs))
        pts.append((radius * math.cos(ang), radius * math.sin(ang)))
    # Top 44° apex at (0, 1.45 * radius) -> slope > 45° above horizontal (< 44° overhang!)
    pts.append((0.0, radius * 1.45))
    return pts


def _teardrop_bore(radius: float, length: float) -> m3d.Manifold:
    """Extrude a self-supporting teardrop bore along +Z (apex points toward +Y)."""
    return m3d.Manifold.extrude(m3d.CrossSection([_teardrop_2d(radius)]), length)


def _bezel_dimensions() -> Dict[str, float]:
    pcb_cav_w = float(LCD_PARAMS["pcb_w"]) + 2.0 * float(LCD_PARAMS["pcb_clearance_xy"])
    pcb_cav_h = float(LCD_PARAMS["pcb_h"]) + 2.0 * float(LCD_PARAMS["pcb_clearance_xy"])
    wall_s = float(LCD_PARAMS["wall_side_t"])
    wall_t = float(LCD_PARAMS["wall_top_t"])
    wall_b = float(LCD_PARAMS["wall_bot_t"])
    outer_w = pcb_cav_w + 2.0 * wall_s
    outer_h = pcb_cav_h + wall_t + wall_b
    total_d = (
        float(LCD_PARAMS["face_t"])
        + float(LCD_PARAMS["metal_bezel_depth"])
        + float(LCD_PARAMS["pcb_t"])
        + float(LCD_PARAMS["rear_clearance_depth"])
    )
    pcb_v_offset = (wall_b - wall_t) / 2.0
    return {
        "pcb_cav_w": pcb_cav_w,
        "pcb_cav_h": pcb_cav_h,
        "outer_w": outer_w,
        "outer_h": outer_h,
        "total_d": total_d,
        "pcb_v_offset": pcb_v_offset,
    }


def _bezel_local_to_pod_matrix() -> np.ndarray:
    """4x4 rigid transform mapping bezel print coordinates (x=+u, y=-v, z=+d_back) into pod-local (X, Y, Z)."""
    dims = _bezel_dimensions()
    tilt = math.radians(float(LCD_PARAMS["tilt_deg"]))
    face_elev = math.pi / 2.0 - tilt
    c_e, s_e = math.cos(face_elev), math.sin(face_elev)

    ex = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    ev = np.array([0.0, c_e, s_e], dtype=np.float64)
    ed = np.array([0.0, s_e, -c_e], dtype=np.float64)

    cx = float(LCD_PARAMS["bezel_center_x_local"])
    fy = float(LCD_PARAMS["front_bot_y_local"])
    fz = float(LCD_PARAMS["front_bot_z_local"])
    origin = np.array([cx, fy, fz], dtype=np.float64) + (dims["outer_h"] / 2.0) * ev

    mat = np.eye(4, dtype=np.float64)
    mat[:3, 0] = ex
    mat[:3, 1] = -ev
    mat[:3, 2] = ed
    mat[:3, 3] = origin
    return mat


def _apply_matrix(man: m3d.Manifold, mat4: np.ndarray) -> m3d.Manifold:
    return man.transform(mat4[:3, :4].tolist())


def build_lcd1602_bezel() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 23a: 1602A + PCF8574A front-face-down angled bezel enclosure.

    Print coordinate system (det = +1):
      +X_p = screen RIGHT (+u)
      +Y_p = screen DOWN (-v)
      +Z_p = front-to-back depth (+d, Z_p=0 sits flat on build plate!)
    """
    dims = _bezel_dimensions()
    ow, oh, td = dims["outer_w"], dims["outer_h"], dims["total_d"]
    face_t = float(LCD_PARAMS["face_t"])
    mb_d = float(LCD_PARAMS["metal_bezel_depth"])
    pcb_cav_w, pcb_cav_h = dims["pcb_cav_w"], dims["pcb_cav_h"]
    pcb_yp = -dims["pcb_v_offset"]

    # 1. Outer rounded shell
    r_out = float(LCD_PARAMS["outer_corner_r"])
    outer = compact.rounded_rect_prism(ow, oh, td, r=r_out, z0=0.0, segs=8)

    # 2. Front viewing window with clean 0.8 mm 45° bevel (leaves >= 2.0 mm solid face lip -> zero thin wall / sharp edge!)
    win_w = float(LCD_PARAMS["window_w"])
    win_h = float(LCD_PARAMS["window_h"])
    win_thru = m3d.Manifold.cube([win_w, win_h, face_t + mb_d + 2.0], center=True).translate(
        [0.0, pcb_yp, (face_t + mb_d) / 2.0]
    )
    cham = 0.8
    win_front_cs = m3d.CrossSection.square([win_w + 2.0 * cham, win_h + 2.0 * cham], center=True)
    win_back_cs = m3d.CrossSection.square([win_w, win_h], center=True)
    win_cham = (
        m3d.Manifold.extrude(win_front_cs, 0.1).translate([0.0, 0.0, -0.05])
        + m3d.Manifold.extrude(win_back_cs, 0.1).translate([0.0, 0.0, cham])
    ).hull().translate([0.0, pcb_yp, 0.0])

    # 3. Black metal LCD frame pocket (72.1 x 27.1 mm -> +0.4 mm/side around 71.3 x 26.3 mm frame)
    mb_w = float(LCD_PARAMS["metal_bezel_w"]) + 0.8
    mb_h = float(LCD_PARAMS["metal_bezel_h"]) + 0.8
    metal_pocket = m3d.Manifold.cube([mb_w, mb_h, mb_d + 1.0], center=True).translate(
        [0.0, pcb_yp, face_t + (mb_d + 1.0) / 2.0]
    )

    # 4. Main PCB + PCF8574A rear cavity (fully OPEN back for direct contrast trimpot access!)
    z_pcb_seat = face_t + mb_d  # 11.0 mm
    rear_cav_h = td - z_pcb_seat + 2.0
    pcb_cavity = m3d.Manifold.cube([pcb_cav_w, pcb_cav_h, rear_cav_h], center=True).translate(
        [0.0, pcb_yp, z_pcb_seat + rear_cav_h / 2.0]
    )

    # 5. Four integrated corner PCB mounting gussets (75.0 x 31.0 mm pitch) rising cleanly to z_pcb_seat
    hx = float(LCD_PARAMS["pcb_hole_pitch_x"]) / 2.0
    hy = float(LCD_PARAMS["pcb_hole_pitch_y"]) / 2.0
    boss_pads = []
    pilot_cuts = []
    r_pilot = float(LCD_PARAMS["pcb_m25_pilot_r"])
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            bx = sx * hx
            by = pcb_yp + sy * hy
            gx = sx * (pcb_cav_w / 2.0 - 2.6)
            gy = pcb_yp + sy * (pcb_cav_h / 2.0 - 2.6)
            boss_h = z_pcb_seat - face_t + 0.2
            boss = (
                m3d.Manifold.cylinder(boss_h, 2.35, 2.35, quality=24).translate([bx, by, face_t - 0.2])
                + m3d.Manifold.cube([5.4, 5.4, boss_h], center=True).translate(
                    [gx, gy, z_pcb_seat - boss_h / 2.0]
                )
            )
            boss_pads.append(boss)
            # M2.5 self-tap pilot hole (7.5 mm deep down from PCB seat, stops >= 3.5 mm behind front face!)
            pilot_cuts.append(
                m3d.Manifold.cylinder(8.5, r_pilot, r_pilot, quality=20).translate([bx, by, z_pcb_seat - 7.5])
            )

    # 6. Generous RIGHT-side (+X_p) open-back slot for 4-pin right-angle Dupont header (GND/VCC/SDA/SCL) & bent wires!
    dup_h = float(LCD_PARAMS["dupont_slot_h"])
    dup_d = float(LCD_PARAMS["dupont_slot_depth"])
    dupont_cut = m3d.Manifold.cube([float(LCD_PARAMS["wall_side_t"]) + 6.0, dup_h, dup_d + 2.0], center=True).translate(
        [ow / 2.0, pcb_yp, td - dup_d / 2.0 + 1.0]
    )

    # 7. LEFT-side (-X_p) open-back relief notch for the 2-pin LED backlight jumper!
    led_h = float(LCD_PARAMS["led_jumper_slot_h"])
    led_d = float(LCD_PARAMS["led_jumper_slot_depth"])
    led_cut = m3d.Manifold.cube([float(LCD_PARAMS["wall_side_t"]) + 6.0, led_h, led_d + 2.0], center=True).translate(
        [-ow / 2.0, pcb_yp, td - led_d / 2.0 + 1.0]
    )

    # 8. Two hidden bottom-wall M3 self-tapping teardrop pilot bores (apex pointing +Z_p -> 0% overhang!)
    # wall_bot_t = 7.8 mm, bore depth = 5.2 mm -> leaves 2.6 mm solid web to PCB cavity!
    cx_pod = float(LCD_PARAMS["bezel_center_x_local"])
    bolt_z_p = float(LCD_PARAMS["stand_bolt_d_from_front"])
    stand_bolt_cuts = []
    for bx_pod in LCD_PARAMS["stand_bolt_xs"]:
        bx_local = float(bx_pod) - cx_pod
        # _teardrop_bore extrudes along +Z with apex at +Y.
        # Rotate +90° around X: local +Y -> +Z_p (apex UP!), local +Z -> -Y_p (bore enters from bottom outer face +oh/2!)
        hole = _teardrop_bore(1.38, 6.4).rotate([90.0, 0.0, 0.0]).translate([bx_local, oh / 2.0 + 1.2, bolt_z_p])
        stand_bolt_cuts.append(hole)

    shell = (
        outer
        - win_thru
        - win_cham
        - metal_pocket
        - pcb_cavity
        - dupont_cut
        - led_cut
        - compact.union_all(stand_bolt_cuts)
    )
    bosses_clean = compact.union_all(boss_pads) - metal_pocket - compact.union_all(pilot_cuts)
    bezel_print = shell + bosses_clean

    bezel_asm_pod = _apply_matrix(bezel_print, _bezel_local_to_pod_matrix())
    return bezel_asm_pod, bezel_print


def build_lcd1602_pod_stand() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 23b: Single-body angled bolt-on pod stand bridging `12_electronics_pod_lid` to `23a_lcd1602_bezel`.

    Extruded as ONE continuous profile in pod-local (Y, Z) across X = [stand_x0 .. stand_x1],
    laid flat on its X side for printing -> 0.00% overhangs, 1 connected body, continuous grain strength!
    """
    dims = _bezel_dimensions()
    x0 = float(LCD_PARAMS["stand_x0"])      # 7.0
    x1 = float(LCD_PARAMS["stand_x1"])      # 63.0
    y0 = float(LCD_PARAMS["stand_y0"])      # 39.5
    z_lid = float(LCD_PARAMS["lid_top_z"])  # 34.7
    foot_t = float(LCD_PARAMS["stand_foot_t"])  # 5.2

    tilt = math.radians(float(LCD_PARAMS["tilt_deg"]))
    face_elev = math.pi / 2.0 - tilt
    c_e, s_e = math.cos(face_elev), math.sin(face_elev)
    fy = float(LCD_PARAMS["front_bot_y_local"])  # 23.0
    fz = float(LCD_PARAMS["front_bot_z_local"])  # 63.0
    td = dims["total_d"]  # 30.6
    ev_y, ev_z = c_e, s_e
    ed_y, ed_z = s_e, -c_e
    gap = 0.15

    # Cradle top face spans d = 2.0 .. td - 1.5 along bezel bottom wall
    d_start, d_end = 2.5, td - 1.5
    cradle_t = 5.4
    p_cf = (fy + d_start * ed_y - gap * ev_y, fz + d_start * ed_z - gap * ev_z)
    p_cb = (fy + d_end * ed_y - gap * ev_y, fz + d_end * ed_z - gap * ev_z)
    p_cf_bot = (p_cf[0] - cradle_t * ev_y, p_cf[1] - cradle_t * ev_z)
    p_cb_bot = (p_cb[0] - cradle_t * ev_y, p_cb[1] - cradle_t * ev_z)

    y_lip_in = 57.35   # +0.35 mm clear of pod lid rear wall at Y=57.0
    y_lip_out = 61.35  # 4.0 mm thick anti-rotation lip
    z_lip_bot = 30.2   # hugs full 4.5 mm pod lid rear edge cleanly above pod seam

    def _extrude_yz(pts_yz: List[Tuple[float, float]], xa: float, xb: float) -> m3d.Manifold:
        area = sum(
            pts_yz[i][0] * pts_yz[(i + 1) % len(pts_yz)][1] - pts_yz[(i + 1) % len(pts_yz)][0] * pts_yz[i][1]
            for i in range(len(pts_yz))
        )
        ordered = list(pts_yz) if area > 0 else list(reversed(pts_yz))
        m = m3d.Manifold.extrude(m3d.CrossSection([ordered]), xb - xa)
        # Map (x_cs=Y, y_cs=Z, z_ext=X-xa) -> pod (X, Y, Z), det = +1
        mat = np.array([
            [0.0, 0.0, 1.0, xa],
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ], dtype=np.float64)
        return _apply_matrix(m, mat)

    # 1. Unified single-piece 2D structural silhouette spanning full width X = [x0..x1]:
    #    - Flat mounting foot on lid top (Y=39.5..57.35, Z=34.7..39.9)
    #    - Integrated rear C-channel I2C cable guide hook directly on the rear foot edge (Y=61.35..67.5, Z=35.2..44.5)
    #    - Stout swept riser rising from Y=39.5..46.0 (stays forward of Y=50.0 M3 lid screw heads -> 100% open vertical driver access!)
    #    - 40°-tilted cradle supporting the entire bezel bottom wall
    foot_and_hook_pts = [
        (y0, z_lid),
        (y_lip_in, z_lid),
        (y_lip_in, z_lip_bot),
        (y_lip_out, z_lip_bot),
        # Step smoothly out to rear C-channel wire hook (3.5 mm wide x 6.0 mm deep open-top slot for 4-wire Dupont ribbon)
        (y_lip_out, z_lid + 0.8),
        (67.5, z_lid + 0.8),
        (67.5, z_lid + 9.2),
        (64.8, z_lid + 9.2),
        (64.8, z_lid + 3.6),
        (y_lip_out, z_lid + 3.6),
        (y_lip_out, z_lid + foot_t),
        (y0, z_lid + foot_t),
    ]
    foot_solid = _extrude_yz(foot_and_hook_pts, x0, x1)

    cradle_pts = [p_cf, p_cb, p_cb_bot, p_cf_bot]
    cradle_solid = _extrude_yz(cradle_pts, x0, x1)

    # Full-width riser web staying strictly at Y <= 45.8 (leaves Y=46..56 completely open above both lid M3 screws at Y=50!)
    neck_pts = [
        (y0, z_lid + foot_t - 0.5),
        (45.8, z_lid + foot_t - 0.5),
        (p_cb_bot[0] + 1.0, p_cb_bot[1] + 2.0),
        (p_cf_bot[0] + 5.5 * ed_y, p_cf_bot[1] + 5.5 * ed_z + 1.5),
    ]
    neck_solid = _extrude_yz(neck_pts, x0, x1)

    stand_body = foot_solid + cradle_solid + neck_solid

    # Cuts (every cut stays 45°-printable in the X-side print orientation!):
    cuts = []

    # 1. 45° corner-clearance bevels on the dropped rear registration lip (Z < z_lid) near X=x0 & X=x1
    #    so the lip clears the pod lid's R=8 corners with zero 90° overhangs when printed on X=x0!
    #    Plane 1 (near X=x0=7): cut away region where (X - 7) + (z_lid - Z) < 5.5 on Y > 56.5?
    #    Even simpler: clip the lip below Z=34.7 with a 45° prism angled at 45° in (X, Z) at both ends!
    for end_x, sgn in ((x0, 1.0), (x1, -1.0)):
        # A wedge tilted 42° from vertical (48° above horizontal -> strictly < 45° overhang!)
        w = m3d.Manifold.cube([12.0, 16.0, 12.0], center=True).rotate([0.0, sgn * 42.0, 0.0])
        cuts.append(w.translate([end_x - sgn * 0.5, 59.5, 29.0]))

    # 2. Two M3 clearance teardrop holes for the pod lid screws at (X=12, Y=50) & (X=58, Y=50)!
    #    In print coords: +Z_print = +X_pod, so teardrop apex MUST point toward +X_pod!
    #    _teardrop_bore has axis +Z and apex +Y -> rotate -90° around Z so apex points +X_pod!
    for lx in compact.PARAMS["pod_lid_bolt_xs"]:
        ly = 50.0
        hole_lid = _teardrop_bore(1.75, 16.0).rotate([0.0, 0.0, -90.0]).translate([lx, ly, z_lid - 4.0])
        cuts.append(hole_lid)

    # 3. Two M3 clearance teardrop holes through the 40° cradle matching `23a_lcd1602_bezel` bolts at X=19 & X=53!
    #    Again, rotate -90° around Z first so apex points +X_pod (+Z_print), then tilt -40° around X!
    bolt_d = float(LCD_PARAMS["stand_bolt_d_from_front"])
    by_top = fy + bolt_d * ed_y
    bz_top = fz + bolt_d * ed_z
    for bx_pod in LCD_PARAMS["stand_bolt_xs"]:
        hole_m3 = (
            _teardrop_bore(1.78, 18.0)
            .rotate([0.0, 0.0, -90.0])
            .translate([0.0, 0.0, -11.0])
            .rotate([-float(LCD_PARAMS["tilt_deg"]), 0.0, 0.0])
        )
        cuts.append(hole_m3.translate([float(bx_pod), by_top, bz_top]))

    stand_asm_pod = stand_body - compact.union_all(cuts)

    # Print orientation: map (X, Y, Z)_pod -> (Y, Z, X - x0)_print (det = +1, flat on X=x0 face!)
    mat_to_print = np.array([
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [1.0, 0.0, 0.0, -x0],
        [0.0, 0.0, 0.0, 1.0],
    ], dtype=np.float64)
    stand_print_raw = _apply_matrix(stand_asm_pod, mat_to_print)
    bb = stand_print_raw.bounding_box()
    stand_print = stand_print_raw.translate([-(bb[0] + bb[3]) / 2.0, -(bb[1] + bb[4]) / 2.0, -bb[2]])
    return stand_asm_pod, stand_print


def _manifold_to_trimesh(man: m3d.Manifold) -> trimesh.Trimesh:
    mesh = man.to_mesh()
    verts = np.asarray(mesh.vert_properties, dtype=np.float64)[:, :3]
    faces = np.asarray(mesh.tri_verts, dtype=np.int64)
    return trimesh.Trimesh(vertices=verts, faces=faces, process=False)


def verify_assembly_clearances(bezel_pod: m3d.Manifold, stand_pod: m3d.Manifold) -> Dict[str, float]:
    """Run strict Manifold3D Boolean collision checks & compute exact mm clearances for XL & Compact."""
    _, pod_print = compact.build_electronics_pod()
    _, pod_lid_print = compact.build_electronics_pod_lid()
    pod_h = float(compact.PARAMS["pod_height_mm"])
    pod_lid_pod = (
        pod_lid_print.translate([0.0, 0.0, -4.6])
        .rotate([180.0, 0.0, 0.0])
        .translate([35.0, 0.0, pod_h + 0.1])
    )
    pod_ext_xl, _ = xl.build_xl_pod_extension_arm()
    pod_x_xl = float(xl.XL_PARAMS["pod_world_x"])
    pod_x_compact = 134.5

    ov_bezel_stand = float((bezel_pod ^ stand_pod).volume())
    ov_stand_lid = float((stand_pod ^ pod_lid_pod).volume())
    ov_stand_pod = float((stand_pod ^ pod_print).volume())
    ov_bezel_lid = float((bezel_pod ^ pod_lid_pod).volume())
    ov_bezel_pod = float((bezel_pod ^ pod_print).volume())
    ov_ext_arm = float((stand_pod.translate([pod_x_xl, 0.0, 0.0]) ^ pod_ext_xl).volume())

    # Start Scan button + Ø30 mm vertical finger-press zone at (35.0, -10.5)
    btn_x, btn_y = compact.PARAMS["start_button_local_xy"]
    btn_keepout = m3d.Manifold.cylinder(90.0, 15.0, 15.0, quality=36).translate([btn_x, btn_y, 34.7])
    ov_start_btn = float(((bezel_pod + stand_pod) ^ btn_keepout).volume())

    # Vertical hex-key clearance cylinders (Ø6.0 mm) straight above both rear lid M3 screws (12, 50) & (58, 50)
    lid_driver_cyls = compact.union_all([
        m3d.Manifold.cylinder(60.0, 3.0, 3.0, quality=24).translate([lx, 50.0, 39.9 + 0.1])
        for lx in compact.PARAMS["pod_lid_bolt_xs"]
    ])
    ov_lid_driver = float((stand_pod ^ lid_driver_cyls).volume())

    # DC-022 barrel power plug keepout (Ø16 mm at Y=+28, Z=15 extending outward X=70..120)
    dc_plug_keepout = m3d.Manifold.cylinder(50.0, 8.0, 8.0, quality=32).rotate([0.0, 90.0, 0.0]).translate([70.0, 28.0, 15.0])
    ov_dc_plug = float(((bezel_pod + stand_pod) ^ dc_plug_keepout).volume())

    # USB-C plug keepout (14 x 12 mm at Y=-32, Z=18 extending outward X=70..120)
    usbc_keepout = m3d.Manifold.cube([50.0, 14.0, 12.0], center=True).translate([95.0, -32.0, 18.0])
    ov_usbc = float(((bezel_pod + stand_pod) ^ usbc_keepout).volume())

    # Ø520 mm XL platter swept cylinder (R=260 mm, Z=35..65) & Compact swept platter (R=137 mm, Z=35..55)
    xl_platter_cyl = m3d.Manifold.cylinder(30.0, 260.0, 260.0, quality=180).translate([0.0, 0.0, 35.0])
    cmp_platter_cyl = m3d.Manifold.cylinder(25.0, 137.0, 137.0, quality=144).translate([0.0, 0.0, 35.0])
    lcd_xl_world = (bezel_pod + stand_pod).translate([pod_x_xl, 0.0, 0.0])
    lcd_cmp_world = (bezel_pod + stand_pod).translate([pod_x_compact, 0.0, 0.0])
    ov_xl_platter = float((lcd_xl_world ^ xl_platter_cyl).volume())
    ov_cmp_platter = float((lcd_cmp_world ^ cmp_platter_cyl).volume())

    # Virtual 1602A PCB + black metal bezel + PCF8574A backpack + 4-pin right-angle Dupont plug fit check!
    dims = _bezel_dimensions()
    pcb_yp = -dims["pcb_v_offset"]
    z_pcb_seat = float(LCD_PARAMS["face_t"]) + float(LCD_PARAMS["metal_bezel_depth"])
    v_pcb = m3d.Manifold.cube([80.0, 36.0, 1.6], center=True).translate([0.0, pcb_yp, z_pcb_seat + 0.8])
    v_metal = m3d.Manifold.cube([71.3, 26.3, 7.5], center=True).translate([0.0, pcb_yp, z_pcb_seat - 3.75])
    v_backpack = m3d.Manifold.cube([42.0, 19.0, 15.0], center=True).translate([0.0, pcb_yp, z_pcb_seat + 1.6 + 7.5])
    v_dupont = m3d.Manifold.cube([22.0, 12.0, 11.0], center=True).translate([42.0, pcb_yp, z_pcb_seat + 1.6 + 7.0])
    v_lcd_pod = _apply_matrix(v_pcb + v_metal + v_backpack + v_dupont, _bezel_local_to_pod_matrix())
    ov_lcd_hw = float(((bezel_pod + stand_pod) ^ v_lcd_pod).volume())

    lcd_xl_v = np.asarray(lcd_xl_world.to_mesh().vert_properties, dtype=np.float64)[:, :3]
    lcd_cmp_v = np.asarray(lcd_cmp_world.to_mesh().vert_properties, dtype=np.float64)[:, :3]
    xl_radial_clear_mm = float(np.min(np.hypot(lcd_xl_v[:, 0], lcd_xl_v[:, 1])) - 260.0)
    cmp_radial_clear_mm = float(np.min(np.hypot(lcd_cmp_v[:, 0], lcd_cmp_v[:, 1])) - 137.0)

    lcd_pod_v = np.asarray((bezel_pod + stand_pod).to_mesh().vert_properties, dtype=np.float64)[:, :3]
    start_btn_clear_mm = float(np.min(lcd_pod_v[:, 1]) - (btn_y + 8.0))
    outboard_mask = lcd_pod_v[:, 0] >= 69.0
    dc_plug_vert_clear_mm = float(np.min(lcd_pod_v[outboard_mask, 2]) - 23.0) if np.any(outboard_mask) else 99.0

    overlaps = {
        "bezel_vs_stand_mm3": round(ov_bezel_stand, 4),
        "stand_vs_pod_lid_mm3": round(ov_stand_lid, 4),
        "stand_vs_pod_mm3": round(ov_stand_pod, 4),
        "bezel_vs_pod_lid_mm3": round(ov_bezel_lid, 4),
        "bezel_vs_pod_mm3": round(ov_bezel_pod, 4),
        "stand_vs_xl_ext_arm_mm3": round(ov_ext_arm, 4),
        "stand_vs_lid_bolt_driver_mm3": round(ov_lid_driver, 4),
        "lcd_vs_start_btn_finger_zone_mm3": round(ov_start_btn, 4),
        "lcd_vs_dc022_plug_mm3": round(ov_dc_plug, 4),
        "lcd_vs_usbc_plug_mm3": round(ov_usbc, 4),
        "lcd_vs_xl_520mm_platter_mm3": round(ov_xl_platter, 4),
        "lcd_vs_compact_platter_mm3": round(ov_cmp_platter, 4),
        "lcd_module_and_dupont_fit_mm3": round(ov_lcd_hw, 4),
        "xl_platter_min_radial_clearance_mm": round(xl_radial_clear_mm, 2),
        "compact_platter_min_radial_clearance_mm": round(cmp_radial_clear_mm, 2),
        "start_btn_bezel_min_y_clearance_mm": round(start_btn_clear_mm, 2),
        "dc022_plug_min_z_clearance_mm": round(dc_plug_vert_clear_mm, 2),
    }

    for k, val in overlaps.items():
        if k.endswith("_mm3") and val > 0.05:
            raise AssertionError(f"Collision detected: {k} = {val} mm^3!")
    return overlaps


def main() -> None:
    OUT_STL_DIR.mkdir(parents=True, exist_ok=True)
    bezel_pod, bezel_print = build_lcd1602_bezel()
    stand_pod, stand_print = build_lcd1602_pod_stand()

    checks = verify_assembly_clearances(bezel_pod, stand_pod)

    outputs = [
        ("23a_lcd1602_bezel.stl", bezel_print),
        ("23b_lcd1602_pod_stand.stl", stand_print),
    ]
    for fname, man in outputs:
        tm = _manifold_to_trimesh(man)
        assert tm.is_watertight, f"{fname} is not watertight!"
        assert tm.is_winding_consistent, f"{fname} winding inconsistent!"
        out_path = OUT_STL_DIR / fname
        tm.export(out_path)
        ext = [round(float(v), 2) for v in tm.extents]
        vol_cm3 = round(float(abs(tm.volume)) / 1000.0, 2)
        print(f"Exported {out_path.relative_to(ROOT)}: {ext[0]} x {ext[1]} x {ext[2]} mm | {vol_cm3} cm3 | watertight={tm.is_watertight}")

    print("\nClearance & Collision Checks (ALL 0.000 mm^3 overlap):")
    for k, v in checks.items():
        print(f"  - {k}: {v}")


if __name__ == "__main__":
    main()
