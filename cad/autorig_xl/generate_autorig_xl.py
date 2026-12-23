# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Parametric CAD generator for OrbitScan AutoRig XL (450 mm Large-Part Studio Edition).

Engineered for lightweight plastic parts up to 450 mm long (motorcycle floorboards, fairings,
trim panels, housings) while keeping EVERY single STL <= 212 x 212 mm so it prints 100%
support-free on popular 220 x 220 mm+ 3D printers (Bambu Lab, Prusa, Creality, Voron, Elegoo, QIDI):

  - Ø520 mm modular platter (clear Ø450 mm scan zone), assembled entirely from above:
      * `02a_xl_platter_hub_82t.stl`: central geared hub (Mod 2.0 82T gear, 608 hub, R64 V-race) with a 7 mm
        flat-topped flange. Reuses the Compact pedestal, motor bay, stepper bridge, pinions, shroud, pod & button.
      * `02b_xl_platter_rim_wedge_x8.stl`: 8 identical ribbed wedges whose 5 mm deck lies ON TOP of the hub flange
        (R=53..260 mm), so load on the rim presses the joint closed instead of pulling it apart.
      * `02d_xl_platter_seam_key_x8.stl`: 8 tie plates pinned under the seams, so neighbouring wedges share load
        and cannot step up or down where they cross a roller.
      * `02c_xl_platter_center_cap.stl`: bevelled centre cap that holds all eight inner tips down.
      * `04d_xl_perimeter_roller_pod_*.stl` and `04a2` outer rails: six rollers at R=215 mm, one every 60°. They are
        printed in three diameters, so the working gap can be set to suit the real print.
  - Coaxial Dual-Tower Gantry w/ Factory All-Metal Planetary-Geared NEMA 17 (STEPPERONLINE `MG20`, 20:1):
      * `04a1_xl_rail_inner_x2.stl` & `04a2_xl_rail_outer_x2.stl`: Modular half-lap outrigger rails
        positioning the dual arched towers at Y = ±300 mm inner face (+40 mm outside the Ø520 mm platter!).
      * `04b_xl_tower_stepper_pg.stl` & `04c_xl_tower_idler.stl`: Coaxial dual-608ZZ arched towers (pivot at
        X=0, Z=135 mm). `-Y` tower mounts a 42×42 mm MG-series Planetary NEMA 17 (`17HS19-1684S-MG20`)
        directly coaxial on the pivot axis (31×31 mm M3 pattern + Ø22.4 mm pilot bore + coaxial 608ZZ radial
        bearing seat) plus an integral `KW11-3Z` 15.0° home microswitch pocket!
      * `14_xl_nema17_rear_collar.stl`: Vented box that supports the tail of the planetary NEMA 17.
      * `05a_xl_yoke_arm_inner.stl` (keyed Ø8.0 mm D-shaft clamping hub w/ M4 pinch-bolt + M4 set-screw +
        8mm flange coupler option & 15° home trigger cam) + `05a2_xl_arm_hub_idler.stl` + 415 mm 3-piece
        U-yoke arms (`05b/05c`) + 544 mm 3-piece crossbar (`05g/05h`) + aimable landscape iPhone 17 Pro
        cradle (`06_xl_iphone_cradle_landscape.stl`) + outboard electronics pod extension arm (`07b`).
        ZERO hobby servo, ZERO printed elevation gears, ZERO 6V buck converter!
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import manifold3d as m3d
import trimesh

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPACT_DIR = REPO_ROOT / "cad" / "motorized_rig"
if str(COMPACT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPACT_DIR))

import generate_motorized_rig as compact  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent / "stl"
OUT_DIR.mkdir(parents=True, exist_ok=True)


PRINTER_VOLUMES_MM: Dict[str, Tuple[float, float, float]] = {
    "creality_ender3_v3": (220.0, 220.0, 250.0),
    "bambu_x1c_p1s_a1": (256.0, 256.0, 256.0),
    "bambu_h2d_h2c": (325.0, 320.0, 320.0),
    "bambu_h2s": (340.0, 320.0, 340.0),
    "prusa_mk4s": (250.0, 210.0, 220.0),
    "prusa_core_one": (250.0, 220.0, 270.0),
    "prusa_xl": (360.0, 360.0, 360.0),
    "creality_k1_max": (300.0, 300.0, 300.0),
    "creality_k2_plus": (350.0, 350.0, 350.0),
    "voron_24_350": (350.0, 350.0, 350.0),
    "elegoo_neptune4_max": (420.0, 420.0, 480.0),
    "qidi_plus4": (305.0, 305.0, 280.0),
    "anycubic_kobra3_max": (420.0, 420.0, 500.0),
}


XL_PARAMS = {
    # Ø520 mm Modular Interlocking Platter (Clear Ø450 mm Part Scan Zone)
    "platter_outer_r": 260.0,          # Ø520 mm outer platter diameter
    "scan_zone_r": 225.0,              # Ø450 mm inner large-part scan zone V-groove
    "aruco_ring_r": 246.0,             # Outer V-groove aligning the xl_450 ArUco ring
    "hub_lap_r": 104.0,                # Hub flange outer radius (Ø208 mm <= 212 mm)
    "wedge_bolt_r": 97.0,              # 16 pins / M4 joining 8 wedges to the hub flange
    "wedge_tip_r": 52.0,               # Inner tip of each wedge at the lap plane (45° bevel under the centre cap)
    "cap_pin_r": 40.0,                 # 4 pins / M4 holding the centre cap
    "platter_deck_bot_z": 40.2,        # Lowest plane of hub flange, ribs and roller track (+0.8 mm over the pinion shroud)
    "platter_lap_z": 47.2,             # Top of the 7.0 mm hub flange = underside of the 5.0 mm wedge deck
    "platter_top_z": 52.2,             # 12.0 mm stack takes a flush M4x12 countersunk screw or the printed flush pin
    "seam_key_r0": 227.5,              # Seam tie plate: between the roller track and the rim, where the load is
    "seam_key_r1": 250.0,
    "seam_key_w": 60.0,
    "seam_key_pins": ((239.0, 9.0), (239.0, 23.0)),  # (radius along the seam, offset either side of it)
    "track_r0": 204.5,                 # Roller track band (full depth, unbroken by any pocket)
    "track_r1": 226.0,
    # 6 perimeter rollers every 60°: one on each outer rail (90°, 270°) and four on the outrigger pods (±30°, ±150°).
    # With 4 rollers the platter tipped when pressed on the rim between two of them with about 21 N; with 6 it takes 40 N.
    "roller_r": 215.0,
    "pod_roller_deg": 30.0,
    # A loaded wheel drops 0.38 mm on its axle (axle in cheek hole + wheel on axle). 29.38 leaves a 0.20 mm gap under
    # the track with the nominal Ø22.0 wheel; the Ø21.6 / Ø22.4 wheels give 0.40 / 0.00 mm.
    "roller_axle_z": 29.38,
    "roller_axle_dia": 8.80,           # Printed octagonal axle, corner to corner
    "roller_wheel_bore_r": 4.65,
    "roller_wheel_dias": (21.6, 22.0, 22.4),

    # Outboard Electronics Pod Extension (keeps Start Scan button 100% clear outside Ø520 mm platter!)
    "pod_world_x": 268.0,              # Pod spans X=[268..338] (+8mm radial clearance outside R=260!)

    # Dual-Tower Coaxial Gantry w/ All-Metal Planetary-Geared NEMA 17 (STEPPERONLINE 17HS19-1684S-MG20)
    "tower_inner_y": 300.0,            # Inner face of ±Y towers (Y = ±300.0 mm)
    "tower_outer_y": 314.0,            # +Y idler tower outer face (14mm thick)
    "stepper_tower_outer_y": 310.0,    # -Y planetary stepper tower outer face (10mm thick: 2mm pilot + 7mm 608ZZ + 1mm retaining lip!)
    "tower_center_y": 307.0,
    "pivot_z": 135.0,                  # Coaxial planetary NEMA 17 + dual-608ZZ pivot axis (X=0, Z=135mm)
    "elev_gear_ratio": 20.0,           # STEPPERONLINE 17HS19-1684S-MG20
    "gearbox_pilot_r": 12.5,           # MG-series output face (drawing of the same gearbox, TQMG17-G20): Ø25 × 2 pilot,
    "gearbox_bolt_r": 17.5,            # 4× M4, 8 mm deep, on a Ø35 circle in line with the sides of the 42 mm body
    "gearbox_len": 51.0,
    "gearbox_motor_len": 48.0,
    "elev_home_sw_xz": (-34.0, 108.5), # KW11-3Z 15.0° home microswitch body center (20.0 x 10.6 x 6.5 mm, M2 mounts)
    "collar_bolt_x": 28.0,             # 4x M4 rear motor collar bolts at (X=±28, Z=135±18)
    "collar_bolt_dz": 18.0,

    # 415 mm 3-Piece Modular U-Yoke & 544 mm 3-Piece Crossbar
    "arm_radius_mm": 415.0,            # Back of the crossbar; about 600 mm landscape HFOV on the iPhone 1x lens
    "arm_y_outer": 273.6,              # ±Y U-yoke arm plane Y = ±[263.6 .. 273.6] (+3.6mm outside R=260 platter!)
    "arm_y_inner": 263.6,
    "crossbar_arm_bolt_y": 256.0,      # Arm tip flange M4 bolt Y coordinate
    "crossbar_bolt_z_off": 10.0,
    "cradle_sq_bolt_off": 17.0,        # 34x34 mm square M4 mount for the phone aiming plate 22
    "optical_bolt_z_off": 12.5,        # Halo bolts sit wider than the lap pins so the USB-C plug fits between them
    "ring_r_in": 84.0,                 # Light ring: clear of a phone aimed 4° any way
    "ring_standoff": 54.0,             # Front of the crossbar to the front of the light ring
    "optical_mount_y_off": 98.0,       # Wide-stance M4 optical halo bosses (shares the crossbar lap with the ±68 / ±88 pins)

    # Manual tilt lock / power-off lock: a Ø7.9 printed pin straight through the tower into a lug on the arm hub
    "tilt_lock_r": 48.0,
    "tilt_lock_hole_r": 4.15,
    "tilt_lock_degs": (15.0, 30.0, 45.0, 60.0),
    "tower_arch_r": 57.0,
    "arm_lap_bolt_xs": (-115.0, -155.0, -255.0, -295.0),  # 40 mm pin spacing per lap: a third of the old joint slop

    # Rail Mating Coordinates
    "rail_lap_y0": 164.0,
    "rail_lap_y1": 200.0,
    "rail_lap_bolt_ys": (174.0, 190.0),
    "tower_foot_xs": (-32.0, 32.0),
    "tower_foot_ys": (276.0, 292.0),
    "tower_foot_t": 10.0,              # An M4x35 bolt fits too: head in the recess under the rail, nut on top of the foot
    # Optional support spring on the +Y side: hook bolt in 04c at this X, Z from the pivot (away from the phone and up), peg
    # bolt in this arm lap hole (arm level). Higher up or further out along the arm, the spring would float an empty arm;
    # straight above the pivot, it would rub on the lock lug past 50 degrees.
    "spring_hook_xz": (20.0, 35.0),
    "spring_peg_xz": (-115.0, 9.0),
    # Printed pivot washers: the pin pulls on the tower wall, never on the bushing. Both outer faces end at |Y| = 318.
    "pivot_washer_r": 17.5,
    "pivot_washer_out_y": 318.0,
}


# What the tilt motor can do, from the vendor's figures for the 17HS19-1684S-MG20
TILT_MOTOR = {
    "holding_nm": 0.52,        # motor alone, at its rated current
    "rated_a": 1.68,
    "efficiency": 0.80,
    "gearbox_limit_nm": 10.0,
    "vref": (1.35, 1.45),      # driver setting in the wiring guide, 0.11 ohm TMC2209 module
}


def tilt_motor_torque_nm(vref: float) -> float:
    """Torque at the arm for a TMC2209 reference voltage: the gearbox's own limit is not what the motor delivers."""
    i_rms = vref / math.sqrt(2.0)
    motor = TILT_MOTOR["holding_nm"] * min(1.0, i_rms / TILT_MOTOR["rated_a"])
    return min(TILT_MOTOR["gearbox_limit_nm"], motor * XL_PARAMS["elev_gear_ratio"] * TILT_MOTOR["efficiency"])


# Outside of the tilt gearmotor, from STEPPERONLINE's drawings (17HS15-1584S-MG20, MG17-G20 and 17HS15-1584S; mm).
# z runs from the gearbox face to the rear of the motor. The 17HS19 is the same with a 48 mm motor.
XL_TILT_MOTOR_SHAPE = {
    "barrel_r": 21.0,          # Ø42 up to the square flange
    "flange_z0": 46.3,         # 42 mm square, 4.7 mm thick, corners on a Ø54 circle
    "flange_sq": 42.0,
    "motor_sq": 42.3,          # maximum
    "corner_r": 27.0,
    "plug_z": 44.45,           # rubber plugs over the shaft clamp screws, on two opposite faces
    "plug_off": 4.55,          # each one off centre, 0.8 to 8.3 mm
    "plug_dia": 7.5,
    "plug_reach": 21.6,
    "grommet_w": 8.1,          # wire grommet, in the middle of one face
    "grommet_reach": 22.4,
    "grommet_from_rear": (0.9, 9.1),
    "wires_w": 6.8,            # four wires side by side
    "wire_dia": 1.7,
    "length_tol": 1.0,         # gearbox 51 ±1, motor 39 ±1
}


def xl_tilt_motor_shape(motor_len: float = 39.0, gearbox_len: float = 51.0) -> Dict[str, m3d.Manifold]:
    """The measured gearmotor, gearbox face at Z = 0 and motor along +Z: plugs on ±X, wires on -Y, folded back along the motor."""
    q = XL_TILT_MOTOR_SHAPE
    rear = gearbox_len + motor_len

    def rod(r: float, z0: float, z1: float) -> m3d.Manifold:
        return m3d.Manifold.cylinder(z1 - z0, r, r, quality=72).translate([0.0, 0.0, z0])

    def square(side: float, z0: float, z1: float) -> m3d.Manifold:
        return m3d.Manifold.cube([side, side, z1 - z0], center=True).translate([0.0, 0.0, (z0 + z1) / 2.0]) ^ rod(q["corner_r"], z0, z1)

    plug = (
        m3d.Manifold.cylinder(q["plug_reach"], q["plug_dia"] / 2.0, q["plug_dia"] / 2.0, quality=40)
        .rotate([0.0, 90.0, 0.0])
        .translate([0.0, q["plug_off"], q["plug_z"] + gearbox_len - 51.0])
    )
    g_out, g_in = (rear - d for d in q["grommet_from_rear"])
    reach, w = q["grommet_reach"], q["wires_w"]
    return {
        "gearbox": rod(q["barrel_r"], 0.0, q["flange_z0"]) + square(q["flange_sq"], q["flange_z0"], gearbox_len),
        "plugs": plug + plug.rotate([0.0, 0.0, 180.0]),
        "motor": square(q["motor_sq"], gearbox_len, rear),
        "grommet": m3d.Manifold.cube([q["grommet_w"], reach - 20.0, g_out - g_in]).translate([-q["grommet_w"] / 2.0, -reach, g_in]),
        "wires": m3d.Manifold.cube([w, q["wire_dia"], 60.0]).translate([-w / 2.0, -reach - q["wire_dia"], g_in + 2.0]),
    }


def xl_tilt_gearmotor(motor_len: float = XL_PARAMS["gearbox_motor_len"]) -> Dict[str, m3d.Manifold]:
    """Stand-in for the MG17-G20 gearmotor on tower 04b, as measured on its drawing, and its four M4 × 12 screws.
    The key is left out: the clamp in 05a holds the bare shaft and its set screw sits in the keyway."""
    y0, z_piv = -XL_PARAMS["stepper_tower_outer_y"], XL_PARAMS["pivot_z"]
    shape = xl_tilt_motor_shape(motor_len, XL_PARAMS["gearbox_len"])
    body = compact.union_all([shape[k] for k in ("gearbox", "plugs", "motor", "grommet")])

    def cyl(r: float, y_a: float, y_b: float, x: float = 0.0, z: float = 0.0) -> m3d.Manifold:
        return m3d.Manifold.cylinder(y_b - y_a, r, r, quality=40).rotate([-90.0, 0.0, 0.0]).translate([x, y0 + y_a, z_piv + z])

    r_b = XL_PARAMS["gearbox_bolt_r"]
    spots = ((r_b, 0.0), (-r_b, 0.0), (0.0, r_b), (0.0, -r_b))
    seat = 5.8  # the screw heads sit 4.2 mm deep in the 10 mm wall
    return {
        "body": body.rotate([90.0, 0.0, 0.0]).translate([0.0, y0, z_piv]),
        "pilot": cyl(XL_PARAMS["gearbox_pilot_r"], 0.0, 2.0) + cyl(5.0, 0.0, 3.5),
        "shaft": cyl(4.0, 0.0, 21.5),
        "screws": compact.union_all([cyl(2.0, 0.05, seat, x, z) + cyl(3.5, seat, seat + 4.0, x, z) for x, z in spots]),
    }


def _m4_flush_stack_cuts(x: float, y: float, upper: bool) -> List[m3d.Manifold]:
    """Cuts for one 12 mm deck joint: countersink in the upper part, hex nut / barb pocket in the lower part."""
    z_bot, z_top = XL_PARAMS["platter_deck_bot_z"], XL_PARAMS["platter_top_z"]
    cuts = [m3d.Manifold.cylinder(16.0, 2.15, 2.15, quality=24).translate([x, y, z_bot - 2.0])]
    if upper:
        cuts.append(m3d.Manifold.cylinder(2.45, 2.15, 4.60, quality=32).translate([x, y, z_top - 2.25]))
    else:
        cuts.append(m3d.Manifold.cylinder(3.6, 4.15, 4.15, quality=6).translate([x, y, z_bot - 0.1]))
    return cuts


def build_xl_platter_hub_82t() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 02a: Ø208 mm geared drive hub (82T gear + 608 boss + R64 V-race) under a flat 7 mm flange.
    The wedges and centre cap lie on top of the flange. Prints upside-down on that flat face (no overhang).
    """
    z_lap = XL_PARAMS["platter_lap_z"]
    z_bot = XL_PARAMS["platter_deck_bot_z"]
    r_lap = XL_PARAMS["hub_lap_r"]
    r_bolt = XL_PARAMS["wedge_bolt_r"]

    flange = m3d.Manifold.cylinder(z_lap - z_bot, r_lap, r_lap, quality=180).translate([0.0, 0.0, z_bot])

    # Exact Compact 608ZZ central boss & 6mm ball V-groove raceway (100% compatible with 01_pedestal_base!)
    r_od = compact.PARAMS["bearing_od_pocket"] / 2.0
    boss_profile = [
        (r_od, 32.4), (14.4, 32.4), (15.0, 33.0), (15.0, z_bot + 0.2),
        (0.0, z_bot + 0.2), (0.0, 39.2), (r_od - 0.4, 39.2), (r_od, 38.8),
    ]
    boss = compact.revolve_profile(boss_profile, segments=96)

    r_race = compact.PARAMS["race_radius"]
    z_ball = compact.PARAMS["ball_center_z"]
    r_ball = compact.PARAMS["ball_dia"] / 2.0
    z_under = compact.PARAMS["platter_vring_bot_z"]
    z_apex = z_ball + r_ball * math.sqrt(2.0)
    z_gceil = z_apex - 0.55
    half_bot = z_apex - z_under
    half_ceil = z_apex - z_gceil

    vring_profile = [
        (r_race - half_bot - 3.5, z_bot + 0.2),
        (r_race - half_bot - 3.5, z_under + 0.8),
        (r_race - half_bot - 2.7, z_under),
        (r_race - half_bot, z_under),
        (r_race - half_ceil, z_gceil),
        (r_race + half_ceil, z_gceil),
        (r_race + half_bot, z_under),
        (r_race + half_bot + 2.7, z_under),
        (r_race + half_bot + 3.5, z_under + 0.8),
        (r_race + half_bot + 3.5, z_bot + 0.2),
    ]
    vring = compact.revolve_profile(vring_profile, segments=144)

    # Exact Mod 2.0 82T involute spur gear (Z = 28.0..40.4)
    gear_pts = compact.make_involute_gear_2d(
        teeth=compact.PARAMS["platter_teeth"],
        module=compact.PARAMS["gear_module"],
        pressure_angle_deg=compact.PARAMS["pressure_angle_deg"],
        backlash_mm=0.18,
        flank_steps=5,
    )
    gear_body = m3d.Manifold.extrude(m3d.CrossSection([gear_pts]), z_bot - 28.0 + 0.2).translate([0.0, 0.0, 28.0])
    r_gear_in = (compact.PARAMS["platter_teeth"] * compact.PARAMS["gear_module"]) / 2.0 - 5.2
    gear_ring = gear_body - m3d.Manifold.cylinder(15.0, r_gear_in, r_gear_in, quality=128).translate([0.0, 0.0, 27.0])

    cuts = []
    for i in range(8):
        for off in (-11.25, 11.25):
            ang = math.radians(i * 45.0 + off)
            cuts.extend(_m4_flush_stack_cuts(r_bolt * math.cos(ang), r_bolt * math.sin(ang), upper=False))
    for i in range(4):
        ang = math.radians(i * 90.0)
        r_c = XL_PARAMS["cap_pin_r"]
        cuts.extend(_m4_flush_stack_cuts(r_c * math.cos(ang), r_c * math.sin(ang), upper=False))

    cuts.append(m3d.Manifold.cylinder(20.0, 2.15, 2.15, quality=32).translate([0.0, 0.0, z_lap - 15.0]))  # hold-down pin
    hub_asm = (flange + boss + vring + gear_ring) - compact.union_all(cuts)
    hub_print = hub_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_lap])
    return hub_asm, hub_print


def build_xl_platter_center_cap() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 02c: centre cap. Its 45° bevel overlaps all eight wedge tips and holds them down on the hub."""
    z_lap, z_top, r_tip = XL_PARAMS["platter_lap_z"], XL_PARAMS["platter_top_z"], XL_PARAMS["wedge_tip_r"]
    # 0.25 mm horizontal gap to the wedge bevel on every face
    g = 0.25
    cap = compact.revolve_profile([
        (0.0, z_lap), (r_tip - g, z_lap), (r_tip - g, z_lap + 0.8), (r_tip + 3.4 - g, z_top - 0.8), (r_tip + 3.4 - g, z_top), (0.0, z_top),
    ], segments=180)
    cuts = []
    for i in range(4):
        ang = math.radians(i * 90.0)
        r_c = XL_PARAMS["cap_pin_r"]
        cuts.extend(_m4_flush_stack_cuts(r_c * math.cos(ang), r_c * math.sin(ang), upper=True))
    cuts.extend(_m4_flush_stack_cuts(0.0, 0.0, upper=True))  # centre hold-down pin
    # Centre cross for placing parts and the mat
    tri_g = [(-0.7, z_top + 0.15), (0.7, z_top + 0.15), (0.0, z_top - 0.7)]
    line = (
        m3d.Manifold.extrude(m3d.CrossSection([list(reversed(tri_g))]), 26.0)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, 13.0, 0.0])
    )
    cuts.extend([line, line.rotate([0.0, 0.0, 90.0])])
    cap_asm = cap - compact.union_all(cuts)
    return cap_asm, cap_asm.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_top])


def _wedge_sector_2d(r_in: float, r_out: float, half_deg: float = 22.5, arc_segs: int = 24) -> List[Tuple[float, float]]:
    """CCW 2D annular sector centered along +X spanning [-half_deg, +half_deg]."""
    pts: List[Tuple[float, float]] = []
    for k in range(arc_segs + 1):
        a = math.radians(-half_deg + (2.0 * half_deg) * (k / arc_segs))
        pts.append((r_out * math.cos(a), r_out * math.sin(a)))
    for k in range(arc_segs, -1, -1):
        a = math.radians(-half_deg + (2.0 * half_deg) * (k / arc_segs))
        pts.append((r_in * math.cos(a), r_in * math.sin(a)))
    return pts


def build_xl_platter_rim_wedge(*, include_aruco_ring_vgroove: bool = True) -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 02b (print 8): ribbed 45° platter wedge, R = 52..260 mm. Prints TOP-FACE-DOWN, so the scan surface
    takes the build plate's finish and every rib grows straight up (no overhang).

    The 5 mm deck lies on the hub flange. Outside the hub it is stiffened to the full 12 mm by radial ribs, a hub
    shoulder, the roller track and a rim band. Seam faces are parallel-sided with a constant 0.15 mm offset each.
    """
    z_bot, z_lap, z_top = XL_PARAMS["platter_deck_bot_z"], XL_PARAMS["platter_lap_z"], XL_PARAMS["platter_top_z"]
    r_lap, r_out, r_tip = XL_PARAMS["hub_lap_r"], XL_PARAMS["platter_outer_r"], XL_PARAMS["wedge_tip_r"]
    r_bolt = XL_PARAMS["wedge_bolt_r"]

    # Full ring profiles first, then one clean wedge-shaped trim
    deck = compact.revolve_profile([
        (r_tip, z_lap), (r_out, z_lap), (r_out, z_top - 1.2), (r_out - 1.2, z_top),
        (r_tip + 3.4, z_top), (r_tip + 3.4, z_top - 0.8), (r_tip, z_lap + 0.8),
    ], segments=240)

    def band(r0: float, r1: float) -> m3d.Manifold:
        return compact.revolve_profile([(r0, z_bot), (r1, z_bot), (r1, z_lap + 0.2), (r0, z_lap + 0.2)], segments=240)

    body = deck + band(r_lap + 0.4, r_lap + 8.0) + band(XL_PARAMS["track_r0"], XL_PARAMS["track_r1"]) + band(r_out - 8.0, r_out)
    for ang in (-11.25, 0.0, 11.25):
        rib = m3d.Manifold.cube([r_out - 4.0 - (r_lap + 2.0), 5.0, z_lap + 0.2 - z_bot])
        body = body + rib.translate([r_lap + 2.0, -2.5, z_bot]).rotate([0.0, 0.0, ang])
    # Short ribs along both seams, inboard and outboard of the seam key
    for sgn in (-1.0, 1.0):
        for r0, r1 in ((r_lap + 2.0, XL_PARAMS["seam_key_r0"] - 1.0), (XL_PARAMS["seam_key_r1"] + 0.5, r_out - 4.0)):
            rib = m3d.Manifold.cube([r1 - r0, 6.0, z_lap + 0.2 - z_bot]).translate([r0, 0.0 if sgn < 0 else -6.0, z_bot])
            body = body + rib.rotate([0.0, 0.0, sgn * 22.5])

    # Trim to the sector, then shave 0.15 mm off each seam face (constant 0.30 mm gap from hub to rim)
    big = m3d.Manifold.extrude(m3d.CrossSection([[(0.0, 0.0), (400.0 * math.cos(math.radians(22.5)), -400.0 * math.sin(math.radians(22.5))), (400.0 * math.cos(math.radians(22.5)), 400.0 * math.sin(math.radians(22.5)))]]), 40.0)
    sector = big.translate([0.15 / math.sin(math.radians(22.5)), 0.0, 30.0])
    body = body ^ sector

    cuts = []
    for off in (-11.25, 11.25):
        ang = math.radians(off)
        cuts.extend(_m4_flush_stack_cuts(r_bolt * math.cos(ang), r_bolt * math.sin(ang), upper=True))
    for sgn in (-1.0, 1.0):
        for r_p, o in XL_PARAMS["seam_key_pins"]:
            a = math.radians(sgn * 22.5)
            px = r_p * math.cos(a) + sgn * o * math.sin(a)
            py = r_p * math.sin(a) - sgn * o * math.cos(a)
            cuts.extend(_m4_flush_stack_cuts(px, py, upper=True))
    # Top-face 45° V-grooves: Ø450 mm scan zone and (for single-color paper-mat builds) Ø492 mm ArUco ring
    v_grooves = (XL_PARAMS["scan_zone_r"], XL_PARAMS["aruco_ring_r"]) if include_aruco_ring_vgroove else (XL_PARAMS["scan_zone_r"],)
    for r_vg in v_grooves:
        cuts.append(compact.revolve_profile([(r_vg - 0.9, z_top + 0.15), (r_vg + 0.9, z_top + 0.15), (r_vg, z_top - 0.9)], segments=180))

    wedge_asm = body - compact.union_all(cuts)
    flipped = wedge_asm.rotate([180.0, 0.0, 0.0])
    wb = flipped.bounding_box()
    wedge_print = flipped.translate([-(wb[0] + wb[3]) / 2.0, -(wb[1] + wb[4]) / 2.0, -wb[2]])
    return wedge_asm, wedge_print


def build_xl_platter_seam_key() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 02d (print 8): 7 mm tie plate pinned under each seam, two pins into each neighbouring wedge.
    Returns the key under the +22.5° seam of wedge 0, and the print-ready part.
    """
    z_bot, z_lap = XL_PARAMS["platter_deck_bot_z"], XL_PARAMS["platter_lap_z"]
    r0, r1 = XL_PARAMS["seam_key_r0"], XL_PARAMS["seam_key_r1"]
    plate = compact.rounded_rect_prism(r1 - r0, XL_PARAMS["seam_key_w"], z_lap - z_bot, r=4.0, z0=z_bot, segs=6).translate([(r0 + r1) / 2.0, 0.0, 0.0])
    cuts = []
    for r_p, off in XL_PARAMS["seam_key_pins"]:
        for sgn in (-1.0, 1.0):
            cuts.extend(_m4_flush_stack_cuts(r_p, sgn * off, upper=False))
    key = plate - compact.union_all(cuts)
    # Prints with the mating face down, so the hex pockets open upward
    return key.rotate([0.0, 0.0, 22.5]), key.rotate([180.0, 0.0, 0.0]).translate([-(r0 + r1) / 2.0, 0.0, z_lap])


def _roller_fork() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """(solid, cut) for one roller fork at the origin: axle along Y, wheel turning in the XZ plane."""
    z_ax = XL_PARAMS["roller_axle_z"]
    solid = compact.union_all([
        compact.rounded_rect_prism(22.0, 6.5, 37.0, r=3.0, z0=0.0, segs=8).translate([0.0, sy * 7.95, 0.0]) for sy in (-1.0, 1.0)
    ])
    # 8.35 mm across flats: takes the printed Ø8.8 octagonal axle (8.13 mm flats) or a steel M8 bolt. The old bore was
    # only 7.76 mm across flats, so an M8 bolt did not fit through it.
    r_ax = 8.35 / 2.0 / math.cos(math.radians(22.5))
    oct_pts = [(r_ax * math.cos(math.radians(a + 22.5)), r_ax * math.sin(math.radians(a + 22.5))) for a in range(0, 360, 45)]
    cut = (
        m3d.Manifold.extrude(m3d.CrossSection([oct_pts]), 40.0).rotate([90.0, 0.0, 0.0]).translate([0.0, 20.0, z_ax])
        + m3d.Manifold.cylinder(9.4, 12.2, 12.2, quality=48).rotate([90.0, 0.0, 0.0]).translate([0.0, 4.7, z_ax])
        + m3d.Manifold.cube([24.4, 9.4, 20.0], center=True).translate([0.0, 0.0, z_ax + 10.0])
    )
    return solid, cut


def roller_stations() -> List[Tuple[float, float, float]]:
    """(x, y, azimuth°) of all six rollers."""
    r, a = XL_PARAMS["roller_r"], XL_PARAMS["pod_roller_deg"]
    return [(r * math.cos(math.radians(d)), r * math.sin(math.radians(d)), d) for d in (a, 90.0, 180.0 - a, 180.0 + a, 270.0, 360.0 - a)]


def build_xl_outrigger_rails() -> Tuple[m3d.Manifold, m3d.Manifold, m3d.Manifold, m3d.Manifold]:
    """Parts 04a1 (inner rail ×2) & 04a2 (outer rail ×2): half-lapped outrigger rails. The inner rail carries the roller
    pods; the outer rail carries the 90° / 270° roller and the tower at Y = ±307 mm. Both print without support.
    """
    y0, y1 = XL_PARAMS["rail_lap_y0"], XL_PARAMS["rail_lap_y1"]
    pod_y = XL_PARAMS["roller_r"] * math.sin(math.radians(XL_PARAMS["pod_roller_deg"]))  # 107.5

    # --- 04a1 inner rail: Y = 75.6 .. 200, upper half of both laps (prints upside down, flat on Z = 18) ---
    inner_top = compact.rounded_rect_prism(66.0, 88.2, 7.9, r=8.0, z0=10.1, segs=8).translate([0.0, 119.7, 0.0])
    inner_lap = compact.rounded_rect_prism(66.0, 38.0, 8.9, r=6.0, z0=9.1, segs=8).translate([0.0, y1 - 19.0, 0.0])
    inner_leg = compact.rounded_rect_prism(66.0, y0 - 0.25 - 103.0, 10.2, r=8.0, z0=0.0, segs=8).translate([0.0, (y0 - 0.25 + 103.0) / 2.0, 0.0])
    # Upper half-lap for the roller pods: X = ±[32.6..88], clear of the pedestal ears. The pods keep the rig from tipping toward the phone, so the lap
    # is long, with 34 mm between pin rows (the old lap had a single row).
    ears = compact.union_all([
        compact.rounded_rect_prism(55.4, 40.0, 8.9, r=2.0, z0=9.1, segs=6).translate([sx * 60.3, pod_y, 0.0]) for sx in (-1.0, 1.0)
    ])
    inner_body = inner_top + inner_lap + inner_leg + ears
    in_holes = []
    hole = m3d.Manifold.cylinder(22.0, 2.15, 2.15, quality=24).translate([0.0, 0.0, -1.0])
    for bx in compact.PARAMS["pedestal_ear_xs"]:
        for by in compact.PARAMS["pedestal_ear_ys"]:
            in_holes.append(hole.translate([bx, by, 0.0]))
    for bx in (-25.0, 25.0):
        for by in XL_PARAMS["rail_lap_bolt_ys"]:
            in_holes.append(hole.translate([bx, by, 0.0]))
    for sx in (-1.0, 1.0):
        for hx in (44.0, 78.0):
            for dy in (-10.0, 10.0):
                in_holes.append(hole.translate([sx * hx, pod_y + dy, 0.0]))
    for sx in (-18.0, 18.0):
        in_holes.append(compact.rubber_foot_ring_cut().translate([sx, 134.0, 0.0]))
    inner_pos = inner_body - compact.union_all(in_holes)
    inner_print = inner_pos.translate([0.0, -(75.6 + y1) / 2.0, 0.0]).rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 18.0])

    # --- 04a2 outer rail: Y = 164 .. 318, lower half of the lap (prints right side up) ---
    outer_lap = compact.rounded_rect_prism(66.0, y1 + 12.0 - y0, 8.9, r=6.0, z0=0.0, segs=8).translate([0.0, (y0 + y1 + 12.0) / 2.0, 0.0])
    outer_neck = compact.rounded_rect_prism(66.0, 272.0 - (y1 + 0.25), 18.0, r=4.0, z0=0.0, segs=8).translate([0.0, (272.0 + y1 + 0.25) / 2.0, 0.0])
    outer_pad = compact.rounded_rect_prism(104.0, 56.0, 18.0, r=10.0, z0=0.0, segs=10).translate([0.0, 290.0, 0.0])
    fork, fork_cut = _roller_fork()
    fork, fork_cut = (m.translate([0.0, XL_PARAMS["roller_r"], 0.0]) for m in (fork, fork_cut))
    out_holes = [fork_cut]
    for bxs, bys, depth in (((-25.0, 25.0), XL_PARAMS["rail_lap_bolt_ys"], 3.8), (XL_PARAMS["tower_foot_xs"], XL_PARAMS["tower_foot_ys"], 4.4)):
        for bx in bxs:
            for by in bys:
                out_holes.append(m3d.Manifold.cylinder(22.0, 2.15, 2.15, quality=24).translate([bx, by, -1.0]))
                out_holes.append(m3d.Manifold.cylinder(depth + 0.2, 4.4, 4.4, quality=32).translate([bx, by, -0.2]))
                out_holes.append(m3d.Manifold.cylinder(2.25, 4.4, 2.15, quality=32).translate([bx, by, depth]))
    for sx in (-32.0, 32.0):
        out_holes.append(compact.rubber_foot_ring_cut().translate([sx, 306.0, 0.0]))
    outer_pos = (outer_lap + outer_neck + outer_pad + fork) - compact.union_all(out_holes)
    outer_print = outer_pos.translate([0.0, -(y0 + 318.0) / 2.0, 0.0])
    half = [0.0, 0.0, 180.0]
    return inner_pos + inner_pos.rotate(half), inner_print, outer_pos + outer_pos.rotate(half), outer_print


def build_xl_perimeter_roller_pods() -> Tuple[m3d.Manifold, m3d.Manifold, m3d.Manifold]:
    """Parts 04d (right ×2, left ×2): outrigger pods that carry the ±30° / ±150° rollers and the rig's outer feet.
    Pinned under the ears of 04a1. Returns (all four assembled, right print, left print).
    """
    a = XL_PARAMS["pod_roller_deg"]
    rx, ry = XL_PARAMS["roller_r"] * math.cos(math.radians(a)), XL_PARAMS["roller_r"] * math.sin(math.radians(a))

    x0, x1 = 88.7, rx + 18.0
    beam = compact.rounded_rect_prism(x1 - x0, 38.0, 18.0, r=7.0, z0=0.0, segs=8).translate([(x0 + x1) / 2.0, ry, 0.0])
    flange = compact.rounded_rect_prism(70.0, 40.0, 8.9, r=5.0, z0=0.0, segs=6).translate([68.4, ry, 0.0])
    fork, fork_cut = (m.rotate([0.0, 0.0, a - 90.0]).translate([rx, ry, 0.0]) for m in _roller_fork())
    cuts = [fork_cut, compact.rubber_foot_ring_cut().translate([rx - 6.0, ry, 0.0])]
    for hx in (44.0, 78.0):
        for dy in (-10.0, 10.0):
            cuts.append(m3d.Manifold.cylinder(24.0, 2.15, 2.15, quality=24).translate([hx, ry + dy, -1.0]))
            cuts.append(m3d.Manifold.cylinder(4.0, 4.4, 4.4, quality=32).translate([hx, ry + dy, -0.2]))
            cuts.append(m3d.Manifold.cylinder(2.25, 4.4, 2.15, quality=32).translate([hx, ry + dy, 3.8]))
    pod_q1 = (beam + flange + fork) - compact.union_all(cuts)
    pod_q2 = pod_q1.mirror([1.0, 0.0, 0.0])
    all_pods = compact.union_all([pod_q1, pod_q2, pod_q1.rotate([0.0, 0.0, 180.0]), pod_q2.rotate([0.0, 0.0, 180.0])])

    def _print(mf: m3d.Manifold) -> m3d.Manifold:
        bb = mf.bounding_box()
        return mf.translate([-(bb[0] + bb[3]) / 2.0, -(bb[1] + bb[4]) / 2.0, 0.0])

    return all_pods, _print(pod_q1), _print(pod_q2)


def build_xl_roller_wheel(dia: float) -> m3d.Manifold:
    """One printed roller, axle vertical: 9.0 mm wide in the 9.4 mm fork, chamfered so the first layer cannot ride high."""
    r, bore = dia / 2.0, XL_PARAMS["roller_wheel_bore_r"]
    return compact.revolve_profile([
        (bore + 0.6, 0.0), (r - 0.8, 0.0), (r, 0.8), (r, 8.2), (r - 0.8, 9.0), (bore + 0.6, 9.0), (bore, 8.4), (bore, 0.6),
    ], segments=144)


def build_xl_roller_set() -> m3d.Manifold:
    """Part 04e: 6 rollers in each of three diameters plus 7 axles (one spare).
    Size notches on the hub face: 1 = Ø21.6, 2 = Ø22.0, 3 = Ø22.4.
    """
    bodies: List[m3d.Manifold] = []
    for n, dia in enumerate(XL_PARAMS["roller_wheel_dias"], start=1):
        wheel = build_xl_roller_wheel(dia)
        for k in range(n):
            # V notch in the top face, clear of the tread
            notch = m3d.Manifold.cube([2.6, 1.3, 1.3], center=True).rotate([45.0, 0.0, 0.0]).translate([7.6, 0.0, 9.0])
            wheel = wheel - notch.rotate([0.0, 0.0, k * 40.0])
        bodies.extend([wheel] * 6)
    bodies.extend([build_xl_roller_axle()] * 7)
    return compact.layout_bodies(bodies, 160.0)


def build_xl_roller_axle() -> m3d.Manifold:
    """Printed snap-in axle: 22.4 mm across the fork cheeks."""
    return compact._make_oct_pin(
        XL_PARAMS["roller_axle_dia"], 22.4 + 0.35 + 3.8, 14.0, 4.0, split_barb=True, barb_extra=0.55, barb_back=3.8
    )


def build_xl_pod_extension_arm() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 07b: Outboard Electronics Pod Extension Arm bridging the pedestal rear wall (X=134.5)
    to X=268.0 (+8mm clear outside the Ø520mm platter!) with open-top M4 nut/wrench access pockets
    at BOTH ends (Y=±18, Z=10 -> 100% accessible from above, 0.0mm² overhang!).
    """
    x0 = 134.7
    x1 = XL_PARAMS["pod_world_x"] - 0.2  # 267.8 (+0.2mm clear of pedestal & pod -> 0.000mm³ overlap!)
    length = x1 - x0  # 133.1 mm
    xc = (x0 + x1) / 2.0

    body = compact.rounded_rect_prism(length, 52.0, 22.0, r=5.0, z0=0.0, segs=6).translate([xc, 0.0, 0.0])
    wire_trough = m3d.Manifold.cube([length - 12.0, 26.0, 18.0], center=True).translate([xc, 0.0, 15.0])
    end_notches = m3d.Manifold.cube([length + 4.0, 20.0, 10.0], center=True).translate([xc, 0.0, 19.0])
    # Open-top M4 nut & wrench access pockets right behind both 6mm end flanges (X=141..155 & X=248..262, Y=±18, Z=5..24)!
    nut_pockets = [
        m3d.Manifold.cube([14.0, 11.0, 20.0], center=True).translate([px, sy * 18.0, 15.0])
        for px in (x0 + 13.0, x1 - 13.0)
        for sy in (-1.0, 1.0)
    ]
    # 2x M4 thru-holes on each end (Y = ±18, Z = 10) using true 45°-roof rotated octagons!
    oct_m4_pts = [(2.38 * math.cos(math.radians(a + 22.5)), 2.38 * math.sin(math.radians(a + 22.5))) for a in range(0, 360, 45)]
    oct_m4_x = m3d.Manifold.extrude(m3d.CrossSection([oct_m4_pts]), 16.0).rotate([0.0, 90.0, 0.0])
    m4_holes = [
        oct_m4_x.translate([ex, ey, 10.0])
        for ex in (x0 - 4.0, x1 - 12.0)
        for ey in (-18.0, 18.0)
    ]
    foot = compact.rubber_foot_ring_cut().translate([xc, 0.0, 0.0])

    arm_asm = body - wire_trough - end_notches - compact.union_all(nut_pockets) - compact.union_all(m4_holes) - foot
    arm_print = arm_asm.translate([-xc, 0.0, 0.0])
    return arm_asm, arm_print


def _build_xl_arched_tower_blank(
    y_center: float, wall_t: float, outer_y_abs: float = 314.0, arch_r: float = XL_PARAMS["tower_arch_r"]
) -> m3d.Manifold:
    """Shared sculpted arched A-frame XL gantry tower blank (Z = 18.2..171/175mm, X = -52..+52mm).
    Foot outer edge sits DEAD FLUSH with outer tower face so the entire part prints
    100% flat on its outer face with 0.0mm² unsupported overhang!
    """
    z0 = 18.2  # +0.2mm clear of rail top Z=18.0 -> 0.000mm³ overlap!
    z_piv = XL_PARAMS["pivot_z"]  # 135.0
    sign = 1.0 if y_center > 0.0 else -1.0
    foot_depth = outer_y_abs - 266.0  # Inward edge always at Y = ±266.0 (clears Ø520 platter!)
    foot_yc = sign * (266.0 + foot_depth / 2.0)
    foot_t = XL_PARAMS["tower_foot_t"]
    foot = compact.rounded_rect_prism(104.0, foot_depth, foot_t, r=8.0, z0=z0, segs=8).translate([0.0, foot_yc, 0.0])

    # Tall arched upright plate (X = -46..+46, Z = z0..z_piv, topped by smooth arch around Z=135!)
    upright_rect = m3d.Manifold.cube([92.0, wall_t, z_piv - z0], center=True).translate([0.0, y_center, (z0 + z_piv) / 2.0])
    top_arch = (
        m3d.Manifold.cylinder(wall_t, arch_r, arch_r, quality=64)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, y_center + wall_t / 2.0, z_piv])
    )
    shoulder_pts = [(-46.0, z0), (46.0, z0), (46.0, 96.0), (arch_r - 0.2, z_piv), (-(arch_r - 0.2), z_piv), (-46.0, 96.0)]
    shoulder = (
        m3d.Manifold.extrude(m3d.CrossSection([shoulder_pts]), wall_t)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, y_center + wall_t / 2.0, 0.0])
    )
    # Tilt-lock holes at 15/30/45/60°, vertical when printed
    r_l, r_h = XL_PARAMS["tilt_lock_r"], XL_PARAMS["tilt_lock_hole_r"]
    locks = [
        m3d.Manifold.cylinder(wall_t + 4.0, r_h, r_h, quality=36)
        .rotate([90.0, 0.0, 0.0])
        .translate([-r_l * math.cos(math.radians(d)), y_center + wall_t / 2.0 + 2.0, z_piv + r_l * math.sin(math.radians(d))])
        for d in XL_PARAMS["tilt_lock_degs"]
    ]
    return foot + upright_rect + top_arch + shoulder - compact.union_all(locks)


def build_xl_tower_stepper_pg() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 04b (-Y XL Planetary NEMA 17 Coaxial Tower): Mounts a 42×42 mm MG-series
    Planetary-Geared NEMA 17 (`17HS19-1684S-MG20`) directly coaxial on (X=0, Z=135 mm) with 4× M4 on a
    Ø35 mm circle, a Ø25.5 mm pilot recess + a coaxial 608 bushing seat for the manual kit, 4× M4 rear support
    collar mounts, and an integral `KW11-3Z` 15.0° home microswitch pocket!
    Prints 100% flat on its outer face Y=-310.0 (0.0 mm² overhang!).
    """
    y_in = -XL_PARAMS["tower_inner_y"]          # -300.0
    y_out = -XL_PARAMS["stepper_tower_outer_y"] # -310.0
    wall_t = abs(y_out - y_in)                  # 10.0 mm (2.0mm NEMA pilot + 7.0mm 608ZZ + 1.0mm relief!)
    y_c = (y_in + y_out) / 2.0                  # -305.0
    z0 = 18.2
    z_piv = XL_PARAMS["pivot_z"]                # 135.0
    sw_x, sw_z = XL_PARAMS["elev_home_sw_xz"]   # (-34.0, 108.5)
    cb_x = XL_PARAMS["collar_bolt_x"]           # 28.0
    cb_dz = XL_PARAMS["collar_bolt_dz"]         # 18.0

    tower = _build_xl_arched_tower_blank(y_c, wall_t, outer_y_abs=XL_PARAMS["stepper_tower_outer_y"])

    # Integral KW11-3Z / SS-5GL 15.0° home microswitch mounting boss protruding INWARD from Y=-300.0 to -283.5!
    # Prints straight UP from tower inner face -> 0.0 mm² overhang!
    sw_boss = (
        compact.rounded_rect_prism(26.0, 16.0, 16.5, r=3.0, z0=0.0, segs=6)
        .rotate([-90.0, 0.0, 0.0])
        .translate([sw_x, y_in, sw_z])
    )
    # Twin vertical stiffening ribs on outer edges (stop cleanly below switch pocket on -X side!)
    rib_pos = (
        compact.rounded_rect_prism(7.0, 82.0, 7.5, r=2.5, z0=0.0, segs=6)
        .rotate([-90.0, 0.0, 0.0])
        .translate([41.5, y_in, 70.0])
    )
    rib_neg = (
        compact.rounded_rect_prism(7.0, 68.0, 7.5, r=2.5, z0=0.0, segs=6)
        .rotate([-90.0, 0.0, 0.0])
        .translate([-41.5, y_in, 63.0])
    )
    tower = tower + sw_boss + rib_pos + rib_neg

    cuts = []
    # Coaxial Ø22.25 mm 608ZZ radial bearing seat (Y=-310..-301) with self-supporting 45° inner retaining taper
    # (Y=-301..-300 tapers r=11.12 -> r=10.12 -> Ø20.24mm retains Ø22.0mm 608ZZ outer race w/ 0.0mm² flat overhang!)
    cuts.append(
        m3d.Manifold.cylinder(wall_t + 4.0, 10.12, 10.12, quality=48)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, y_in + 2.0, z_piv])
    )
    cuts.append(
        m3d.Manifold.cylinder(11.0, 11.12, 11.12, quality=56)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, y_in - 1.0, z_piv])
    )
    cuts.append(
        m3d.Manifold.cylinder(1.1, 10.12, 11.12, quality=56)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, y_in + 0.05, z_piv])
    )
    # Recess for the gearbox's Ø25 × 2 pilot, with a 45° ceiling down to the bushing seat (no flat overhang)
    r_rec = XL_PARAMS["gearbox_pilot_r"] + 0.25
    recess = m3d.Manifold.cylinder(2.7, r_rec, r_rec, quality=56) + m3d.Manifold.cylinder(
        r_rec - 11.1, r_rec, 11.1, quality=56).translate([0.0, 0.0, 2.69])
    cuts.append(recess.rotate([-90.0, 0.0, 0.0]).translate([0.0, y_out - 0.6, z_piv]))
    # 4× M4 into the gearbox face, heads 4.2 mm deep in the inner face (faces UP during print; clear of 05a)
    r_b = XL_PARAMS["gearbox_bolt_r"]
    for bx, dz in ((r_b, 0.0), (-r_b, 0.0), (0.0, r_b), (0.0, -r_b)):
        for length, r_h, y_top in ((wall_t + 6.0, 2.2, y_in + 3.0), (5.0, 3.9, y_in + 0.8)):
            cuts.append(
                m3d.Manifold.cylinder(length, r_h, r_h, quality=24)
                .rotate([90.0, 0.0, 0.0])
                .translate([bx, y_top, z_piv + dz])
            )
    # 4× M4 mounting thru-holes for 14_xl_nema17_rear_collar at (X=±28.0, Z=135.0 ± 18.0) WITH 4.2mm deep INNER counterbores!
    for bx in (-cb_x, cb_x):
        for bz in (z_piv - cb_dz, z_piv + cb_dz):
            cuts.append(
                m3d.Manifold.cylinder(wall_t + 6.0, 2.15, 2.15, quality=24)
                .rotate([90.0, 0.0, 0.0])
                .translate([bx, y_in + 3.0, bz])
            )
            cuts.append(
                m3d.Manifold.cylinder(5.0, 4.25, 4.25, quality=24)
                .rotate([90.0, 0.0, 0.0])
                .translate([bx, y_in + 0.8, bz])
            )
    # Precision KW11-3Z / SS-5GL switch pocket (20.4 × 11.0 × 6.8 mm, OPEN ON TOP Z>=113.5 so plunger/lever is 100% unobstructed!)
    # Plus lower wire exit notch (COM/NO leads) and 2× Ø1.75 pilots 9.5 mm apart: M2×16 screws cut their own thread (no nut)
    cuts.append(m3d.Manifold.cube([20.4, 7.2, 16.0], center=True).translate([sw_x, y_in + 13.3, sw_z + 2.5]))
    cuts.append(m3d.Manifold.cube([14.0, 7.2, 6.0], center=True).translate([sw_x, y_in + 13.3, sw_z - 6.0]))
    for dx_m2 in (-4.75, 4.75):
        cuts.append(
            m3d.Manifold.cylinder(wall_t + 20.0, 0.875, 0.875, quality=20)
            .rotate([90.0, 0.0, 0.0])
            .translate([sw_x + dx_m2, y_in + 18.0, sw_z - 2.2])
        )
    # Sleek arched lower lightening & cable-routing window (well below pivot & switch!)
    cuts.append(
        compact.rounded_rect_prism(42.0, 44.0, wall_t + 6.0, r=12.0, z0=0.0, segs=8)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, y_in + 3.0, 62.0])
    )
    # 4× self-supporting 45° teardrop M4 foot bolt thru-holes (apex points +Y = +Z_print -> 0.0mm² overhang!)
    r_td = 2.20
    td_pts = [(r_td * math.cos(math.radians(a)), r_td * math.sin(math.radians(a))) for a in range(135, 406, 15)] + [
        (0.0, r_td * math.sqrt(2.0))
    ]
    oct_m4 = m3d.Manifold.extrude(m3d.CrossSection([td_pts]), 16.0)
    for bx in XL_PARAMS["tower_foot_xs"]:
        for by in XL_PARAMS["tower_foot_ys"]:
            cuts.append(oct_m4.translate([bx, -by, z0 - 2.0]))

    tower_asm = tower - compact.union_all(cuts)
    tower_print = tower_asm.rotate([90.0, 0.0, 0.0])
    tb = tower_print.bounding_box()
    tower_print = tower_print.translate([-(tb[0] + tb[3]) / 2.0, -(tb[1] + tb[4]) / 2.0, -tb[2]])
    return tower_asm, tower_print


def build_xl_tower_idler() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 04c (+Y XL Idler Tower): Matching arched 608ZZ tower at Y = +300..+314 with debossed
    0°–60° elevation dial on outer face and open arched window. Prints flat on outer face (0.0mm² overhang!).
    """
    y_in = XL_PARAMS["tower_inner_y"]    # +300.0
    y_out = XL_PARAMS["tower_outer_y"]   # +314.0
    wall_t = abs(y_out - y_in)           # 14.0
    y_c = (y_in + y_out) / 2.0           # +307.0
    z0 = 18.2
    z_piv = XL_PARAMS["pivot_z"]         # 135.0

    tower = _build_xl_arched_tower_blank(y_c, wall_t, outer_y_abs=XL_PARAMS["tower_outer_y"])
    cuts = [
        # 608ZZ bearing pocket on INNER face (Y = +300 .. +307.2) + Ø19.5mm M8 locknut & 13mm socket bore (retains 608ZZ on 1.25mm lip!)
        m3d.Manifold.cylinder(8.2, 11.12, 11.12, quality=48).rotate([-90.0, 0.0, 0.0]).translate([0.0, y_in - 0.5, z_piv]),
        m3d.Manifold.cylinder(wall_t + 4.0, 9.75, 9.75, quality=40).rotate([-90.0, 0.0, 0.0]).translate([0.0, y_in - 2.0, z_piv]),
        # Arched lightening window below pivot
        compact.rounded_rect_prism(48.0, 56.0, wall_t + 6.0, r=14.0, z0=0.0, segs=8)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, y_out + 3.0, 72.0]),
    ]
    # 45° V-groove elevation scale ticks at 0°/15°/30°/45°/60° on outer +Y face
    tri_tick = [(-0.75, 0.15), (0.75, 0.15), (0.0, -0.75)]
    for deg in (0.0, 15.0, 30.0, 45.0, 60.0):
        t_len = 7.5 if int(deg) % 30 == 0 else 4.8
        t_world = (
            m3d.Manifold.extrude(m3d.CrossSection([list(reversed(tri_tick))]), t_len)
            .rotate([0.0, -90.0, 0.0])
            .translate([-18.0, 0.0, 0.0])
            .rotate([0.0, 0.0, deg])
            .rotate([-90.0, 0.0, 0.0])
            .translate([0.0, y_out, z_piv])
        )
        cuts.append(t_world)

    # M4 hole for the optional support-spring hook bolt
    cuts.append(
        m3d.Manifold.cylinder(wall_t + 4.0, 2.15, 2.15, quality=24).rotate([-90.0, 0.0, 0.0])
        .translate([XL_PARAMS["spring_hook_xz"][0], y_in - 2.0, z_piv + XL_PARAMS["spring_hook_xz"][1]])
    )
    # 4× self-supporting 45° teardrop M4 foot bolt thru-holes (apex points -Y = +Z_print on 04c -> 0.0mm² overhang!)
    r_td = 2.20
    td_pts = [(r_td * math.cos(math.radians(a)), r_td * math.sin(math.radians(a))) for a in range(-45, 226, 15)] + [
        (0.0, -r_td * math.sqrt(2.0))
    ]
    oct_m4 = m3d.Manifold.extrude(m3d.CrossSection([td_pts]), 16.0)
    for bx in XL_PARAMS["tower_foot_xs"]:
        for by in XL_PARAMS["tower_foot_ys"]:
            cuts.append(oct_m4.translate([bx, by, z0 - 2.0]))

    tower_asm = tower - compact.union_all(cuts)
    tower_print = tower_asm.rotate([-90.0, 0.0, 0.0])
    tb = tower_print.bounding_box()
    tower_print = tower_print.translate([-(tb[0] + tb[3]) / 2.0, -(tb[1] + tb[4]) / 2.0, -tb[2]])
    return tower_asm, tower_print


def build_xl_nema17_rear_collar() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 14_xl: vented box that supports the tail of the coaxial `MG17-G20` tilt gearmotor
    (`17HS15-1584S-MG20`, L=39 mm, or `17HS19-1684S-MG20`, L=48 mm) on `04b_xl_tower_stepper_pg`.

    Sized from STEPPERONLINE's own drawing (see `XL_TILT_MOTOR_SHAPE`), Z_p = distance from the gearbox face:
    - Gearbox 51 ±1 mm: Ø42 barrel, then a 42 mm square flange. The motor behind it is 42.3 mm at most, so it gets a
      42.6 mm square seat over the last 23 mm. All corners sit on a Ø54 circle, so the seat's corners are filled in.
    - Two plugs over the shaft clamp screws stand 0.6 mm proud, 0.8 to 8.3 mm off centre: ±9.3 mm wide relief.
    - The wire grommet stands 1.4 mm proud and is 8.1 mm wide: an 11 mm wide wire channel. Reliefs and channels run the
      full length on all four faces, so the collar slides on from either end, with the motor turned any way.
    - The wires leave the motor 79 mm or more from the gearbox face, behind the end of the collar (74 mm).

    Diamond vents down the middle of every face let air reach the gearbox and the motor: in at the bottom, round the barrel
    and out at the top. They stay between the seat's contact strips, and the wide spines frame them.

    The four M4 nuts slide in from the sides, each over a washer, and cannot turn. The bolt pattern is unchanged, so it
    fits towers that are already printed. Prints flat on its flange with no supports.
    """
    z_piv = XL_PARAMS["pivot_z"]
    y_mount = -XL_PARAMS["stepper_tower_outer_y"] - 0.2  # 0.2 mm clear of 04b's outer face
    cb_x, cb_dz = XL_PARAMS["collar_bolt_x"], XL_PARAMS["collar_bolt_dz"]

    depth = XL_PARAMS["gearbox_len"] + 23.0
    flange_t = 7.0
    r_gb, r_motor = 21.50, 21.30  # half widths: gearbox bore, motor seat
    r_corner = 27.8               # the motor's corners reach 27.0
    r_out, r_spine = 27.0, 30.5
    z_seat = 49.8                 # the gearbox is 50 to 52 mm long: the seat starts before the shortest one ends
    plug_hw, r_plug = 9.3, 22.6
    wire_hw, r_wire = 5.5, 25.0

    # 1. Flange, closed box and a full-height spine behind each wire channel, wide enough to frame the vents
    flange = compact.rounded_rect_prism(72.0, 52.0, flange_t, r=8.0, z0=0.0, segs=8)
    solids = [flange, compact.rounded_rect_prism(2.0 * r_out, 2.0 * r_out, depth, r=3.0, z0=0.0, segs=6)]
    spine = compact.rounded_rect_prism(2.0 * r_spine, 22.0, depth, r=2.0, z0=0.0, segs=6)
    solids += [spine, spine.rotate([0.0, 0.0, 90.0])]

    # 2. Gusset over each bolt, from the flange edge back to the box wall at 45° or steeper. It also holds the nut.
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            foot = m3d.Manifold.cube([10.0, 17.0, 0.1]).translate([24.0, 8.0, flange_t - 0.1])
            shoulder = m3d.Manifold.cube([10.0, 17.0, 0.1]).translate([24.0, 8.0, 14.0])
            top = m3d.Manifold.cube([2.5, 17.0, 0.1]).translate([24.0, 8.0, 24.0])
            gusset = m3d.Manifold.batch_hull([foot, shoulder, top]).scale([sx, sy, 1.0])
            solids.append(gusset ^ compact.rounded_rect_prism(72.0, 52.0, 30.0, r=8.0, z0=0.0, segs=8))
    body = compact.union_all(solids)

    # 3. Bore: gearbox, then a short 45° step into the motor seat
    def square(hw: float, z0: float, z1: float) -> m3d.Manifold:
        return m3d.Manifold.cube([2.0 * hw, 2.0 * hw, z1 - z0], center=True).translate([0.0, 0.0, (z0 + z1) / 2.0])

    step = m3d.Manifold.batch_hull([square(r_gb, z_seat - 0.02, z_seat), square(r_motor, z_seat + 0.2, z_seat + 0.22)])
    lead_in = m3d.Manifold.batch_hull([square(r_gb + 0.6, -0.02, 0.0), square(r_gb, 0.6, 0.62)])  # clears the first squashed layers
    bore = compact.union_all([square(r_gb, -1.0, z_seat), step, square(r_motor, z_seat, depth + 1.0), lead_in])
    cuts: List[m3d.Manifold] = [bore ^ m3d.Manifold.cylinder(depth + 4.0, r_corner, r_corner, quality=96).translate([0.0, 0.0, -2.0])]

    # 4. Plug reliefs and wire channels, full length on all four faces
    for hw, reach in ((plug_hw, r_plug), (wire_hw, r_wire)):
        slot = m3d.Manifold.cube([2.0 * reach, 2.0 * hw, depth + 2.0], center=True).translate([0.0, 0.0, depth / 2.0])
        cuts += [slot, slot.rotate([0.0, 0.0, 90.0])]

    # 5. M4 hole, washer pocket and a nut slot open to the side. The slot is 7.24 mm wide: a nut fits (7.0) but its corners (8.08) cannot turn.
    #    The steps between them slope at 45°, the roofs at 50°.
    z_w, r_w, r_n, z_top = flange_t + 1.0, 4.70, 3.62, 18.0
    side = [(-r_w, flange_t), (r_w, flange_t), (r_w, z_w), (r_n, z_w + (r_w - r_n)), (r_n, z_top), (0.0, z_top + 1.2 * r_n),
            (-r_n, z_top), (-r_n, z_w + (r_w - r_n)), (-r_w, z_w)]
    slot = m3d.Manifold.extrude(m3d.CrossSection([side]), 16.2).rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate([-2.2, 0.0, 0.0])
    r_in = 4.25  # clears the nut's corners at the closed end
    end = compact.union_all([
        m3d.Manifold.cylinder(z_w - flange_t, r_w, r_w, quality=40).translate([0.0, 0.0, flange_t]),
        m3d.Manifold.cylinder(r_w - r_in, r_w, r_in, quality=40).translate([0.0, 0.0, z_w]),
        m3d.Manifold.cylinder(z_top - z_w, r_in, r_in, quality=40).translate([0.0, 0.0, z_w]),
        m3d.Manifold.cylinder(1.2 * r_in, r_in, 0.02, quality=40).translate([0.0, 0.0, z_top]),
    ])
    # Round only past the nut's corners, so the slot walls still grip it
    end = end ^ m3d.Manifold.cube([3.9, 12.0, 40.0]).translate([-6.0, -6.0, 0.0])
    for sx in (-1.0, 1.0):
        for by in (-cb_dz, cb_dz):
            pocket = (slot + end).scale([sx, 1.0, 1.0]).translate([sx * cb_x, by, 0.0])
            cuts += [pocket, m3d.Manifold.cylinder(flange_t + 4.0, 2.20, 2.20, quality=24).translate([sx * cb_x, by, -1.0])]

    # 6. Vents (width, bottom, top), pointed at 50° so they print without supports. The low ones are only on the faces
    #    that end up at the top and bottom; the nut slots are in the way on the other two.
    for width, z0, z1, turns in (
        (17.0, 49.2, 69.6, (0.0, 90.0, 180.0, 270.0)),
        (17.0, 27.0, 47.4, (0.0, 90.0, 180.0, 270.0)),
        (13.0, 9.5, 25.1, (90.0, 270.0)),
    ):
        zc, hw = (z0 + z1) / 2.0, width / 2.0
        diamond = m3d.CrossSection([[(0.0, z0), (hw, zc), (0.0, z1), (-hw, zc)]])
        vent = m3d.Manifold.extrude(diamond, 20.0).rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate([15.0, 0.0, 0.0])
        cuts += [vent.rotate([0.0, 0.0, t]) for t in turns]

    collar_print = body - compact.union_all(cuts)
    # Assemble extending in -Y from Y = -310.2 to -384.2 centered at (X=0, Z=135.0)
    collar_asm = collar_print.rotate([90.0, 0.0, 0.0]).translate([0.0, y_mount, z_piv])
    return collar_asm, collar_print


def build_xl_yoke_arm_segments() -> Tuple[m3d.Manifold, m3d.Manifold, m3d.Manifold, m3d.Manifold, m3d.Manifold]:
    """Parts 05a (-Y Planetary Drive Hub ×1), 05a2 (+Y Idler Hub ×1), 05b (Mid ×2), 05c (Tip ×2):
    415 mm 3-piece bolted half-lap U-yoke arms!
    - `05a_xl_yoke_arm_inner.stl`: Heavy-duty keyed Ø8.0 mm D-shaft clamping hub (M4 pinch-bolt clamp
      + M4 set-screw onto D-flat + standard 8mm aluminum flange coupler 24mm BCD pattern + 15.0° KW11-3Z
      home trigger cam lug!). Locks directly onto the planetary NEMA 17 Ø8 mm steel output shaft!
    - Every segment <= 189 mm, 0.0 mm² unsupported overhang!
    Returns (all_both_arms_asm, seg_hub_drive_print, seg_hub_idler_print, seg_mid_print, seg_tip_print).
    """
    arm_r = XL_PARAMS["arm_radius_mm"]  # 415.0
    z_piv = XL_PARAMS["pivot_z"]        # 135.0
    y_in = XL_PARAMS["arm_y_inner"]     # 263.6

    # --- 1A. 05a_xl_yoke_arm_inner (-Y Planetary Ø8mm Clamping Hub + Captive M4 Nut + Exact 15° KW11-3Z Cam) ---
    # +0.25 mm butt gap at X_p = -107.5 against the 05b lap (-107.75)
    hub_base = m3d.Manifold.cylinder(10.0, 23.0, 23.0, quality=56)
    hub_main = compact.rounded_rect_prism(109.25, 34.0, 10.0, r=5.0, z0=0.0, segs=6).translate([-52.875, 0.0, 0.0])
    # Ends at X_p = -161.75: 0.25 mm butt gap to the full-depth core of 05b
    hub_lap = compact.rounded_rect_prism(61.75, 34.0, 4.9, r=4.0, z0=0.0, segs=6).translate([-130.875, 0.0, 0.0])
    # Tilt-lock lug: reaches to 0.6 mm from the tower so the Ø7.9 lock pin is loaded in pure shear, 48 mm from the pivot
    r_lock = XL_PARAMS["tilt_lock_r"]
    lock_lug = compact.rounded_rect_prism(19.0, 24.0, 35.8, r=5.0, z0=0.0, segs=8).translate([-r_lock, 0.0, 0.0])
    lock_bore = m3d.Manifold.cylinder(42.0, XL_PARAMS["tilt_lock_hole_r"], XL_PARAMS["tilt_lock_hole_r"], quality=36).translate([-r_lock, 0.0, -2.0])
    # Coaxial Ø38mm heavy clamping collar rising Z_p = 0..35.8 (Y_world = -263.6..-299.4, +0.6mm clear of tower!)
    clamp_cyl = m3d.Manifold.cylinder(35.8, 19.0, 19.0, quality=64)
    # Raised Ø11.8mm 608ZZ inner-race contact shoulder (Z_p = 35.8..36.8 -> Y_world = -299.4..-300.4, zero shield rub!)
    ir_lip = m3d.Manifold.cylinder(1.2, 5.9, 5.9, quality=40).translate([0.0, 0.0, 35.6])
    # Pinch-clamp ears on +X_p side (X_p = 12..30, Y_p = -10.5..+10.5, Z_p = 0..35.8 -> 0 overhang!)
    pinch_ears = compact.rounded_rect_prism(18.0, 21.0, 35.8, r=3.0, z0=0.0, segs=6).translate([21.0, 0.0, 0.0])
    # Exact 15.0° KW11-3Z Home Microswitch trigger cam lug: depresses plunger (-39, -286.7, 113.8..116.6)
    # cleanly by ~1.1mm at 15.0°, stays +1.6mm clear of switch body, and clears plunger completely by 18.0°!
    home_cam = compact.rounded_rect_prism(10.0, 13.0, 26.0, r=3.0, z0=0.0, segs=6).translate([-32.5, -22.1, 0.0])

    # Universal Ø8.18mm clamping bore (keyed Ø8mm shaft with its key taken out: the set screw sits in the keyway)
    d_bore = m3d.Manifold.cylinder(42.0, 4.09, 4.09, quality=48).translate([0.0, 0.0, -2.0])

    # Self-supporting octagonal M4 holes (vertex-up -> 0.0 mm² flat overhang!)
    oct_m4_pts = [(2.38 * math.cos(math.radians(a)), 2.38 * math.sin(math.radians(a))) for a in range(0, 360, 45)]
    oct_m4_y = (
        m3d.Manifold.extrude(m3d.CrossSection([oct_m4_pts]), 28.0)
        .rotate([90.0, 0.0, 0.0])
        .translate([23.5, 14.0, 29.5])
    )
    # Perpendicular M4 steel set-screw bore entering from +Y_p + CAPTIVE M4 HEX NUT POCKET (open-top Z_p=25..36 -> never strips PLA!)
    set_screw_bore = (
        m3d.Manifold.extrude(m3d.CrossSection([oct_m4_pts]), 22.0)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, 22.0, 29.5])
    )
    captive_m4_nut = m3d.Manifold.cube([7.4, 3.6, 12.0], center=True).translate([0.0, 10.5, 31.0])

    drive_cuts = [
        d_bore,
        # 2.2 mm pinch split slot across +X_p ears (Z_p = 12.0..38.0 -> leaves base Z_p=0..12 solid, flexes collar!)
        m3d.Manifold.cube([34.0, 2.2, 26.5], center=True).translate([17.0, 0.0, 25.0]),
        oct_m4_y,
        set_screw_bore,
        captive_m4_nut,
        lock_bore,
    ]
    # 4× M4 half-lap join holes (X_p = -115, -155; Y_p = ±9)
    lap_xs = XL_PARAMS["arm_lap_bolt_xs"]
    for bx in lap_xs[:2]:
        for by in (-9.0, 9.0):
            drive_cuts.append(m3d.Manifold.cylinder(14.0, 2.15, 2.15, quality=20).translate([bx, by, -1.0]))

    seg_hub_drive = (hub_base + hub_main + hub_lap + clamp_cyl + ir_lip + pinch_ears + home_cam + lock_lug) - compact.union_all(drive_cuts)

    # --- 1B. 05a2_xl_arm_hub_idler: plain 8 mm pivot with an integral 26 mm boss (no loose spacer) and the same lock lug.
    # The -Y side always uses 05a, so going from manual to motorized needs no new arm parts. ---
    pivot_boss = m3d.Manifold.cylinder(35.8, 15.0, 15.0, quality=64)
    idler_holes = [m3d.Manifold.cylinder(42.0, 4.10, 4.10, quality=36).translate([0.0, 0.0, -2.0]), lock_bore]
    for bx in lap_xs[:2]:
        for by in (-9.0, 9.0):
            idler_holes.append(m3d.Manifold.cylinder(14.0, 2.15, 2.15, quality=20).translate([bx, by, -1.0]))
    seg_hub_idler = (hub_base + hub_main + hub_lap + pivot_boss + ir_lip + lock_lug) - compact.union_all(idler_holes)

    # --- 2. 05b_xl_arm_mid_x2 (Middle Segment ×2, laps on OUTER half when assembled; flush heads on its outer face) ---
    mid_core = compact.rounded_rect_prism(86.0, 34.0, 10.0, r=4.0, z0=0.0, segs=6).translate([-205.0, 0.0, 0.0])
    mid_lap1 = compact.rounded_rect_prism(62.0, 34.0, 4.9, r=4.0, z0=0.0, segs=6).translate([-138.75, 0.0, 0.0])
    mid_lap2 = compact.rounded_rect_prism(62.0, 34.0, 4.9, r=4.0, z0=0.0, segs=6).translate([-271.25, 0.0, 0.0])
    mid_holes = []
    for bx in lap_xs:
        for by in (-9.0, 9.0):
            mid_holes.append(m3d.Manifold.cylinder(14.0, 2.15, 2.15, quality=24).translate([bx, by, -1.0]))
            mid_holes.append(m3d.Manifold.cylinder(2.45, 4.60, 2.15, quality=32).translate([bx, by, -0.20]))
    mid_holes.append(compact.rounded_rect_prism(56.0, 14.0, 4.0, r=6.5, z0=7.4, segs=6).translate([-205.0, 0.0, 0.0]))
    seg_mid_print = (mid_core + mid_lap1 + mid_lap2) - compact.union_all(mid_holes)
    seg_mid_local = seg_mid_print.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 10.0])

    # --- 3. 05c_xl_arm_tip_x2 (Tip Segment ×2, 147×25×34mm; prints on side edge Y_p=-17 -> 0.0mm² overhang & 3× L-bend strength!) ---
    # Local coords match seg_hub/seg_mid (Z_p=0 at INNER face ±263.6, Z_p=10 at OUTER face ±273.6;
    # tip_flange extends inward Z_p=-15.0..+10.0 -> Y_world=±248.6..±273.6, crossbar bolts at Z_p=-7.6 -> Y_world=±256.0!)
    tip_lap = m3d.Manifold.cube([62.0, 34.0, 4.9], center=True).translate([-279.25, 0.0, 2.45])
    tip_main = m3d.Manifold.cube([112.5, 34.0, 10.0], center=True).translate([-358.75, 0.0, 5.0])
    tip_flange = m3d.Manifold.cube([13.3, 34.0, 25.0], center=True).translate([-arm_r + 6.65, 0.0, -2.5])
    # Self-supporting octagonal M4 holes along Z_p (horizontal when printed on Y_p=-17!) & along X_p!
    oct_m4_z = m3d.Manifold.extrude(m3d.CrossSection([oct_m4_pts]), 14.0)
    oct_m4_x = m3d.Manifold.extrude(m3d.CrossSection([oct_m4_pts]), 18.0).rotate([0.0, 90.0, 0.0])
    tip_holes = []
    for bx in lap_xs[2:]:
        for by in (-9.0, 9.0):
            tip_holes.append(oct_m4_z.translate([bx, by, -2.0]))
    for by in (-XL_PARAMS["crossbar_bolt_z_off"], XL_PARAMS["crossbar_bolt_z_off"]):
        tip_holes.append(oct_m4_x.translate([-arm_r - 2.0, by, -7.6]))
    seg_tip_local = (tip_lap + tip_main + tip_flange) - compact.union_all(tip_holes)
    # Print on side edge Y_p = -17.0 flat on Z_print = 0 -> 0.0 mm² overhang!
    seg_tip_print_raw = seg_tip_local.rotate([-90.0, 0.0, 0.0])

    # Assemble -Y arm (rotate([+90,0,0]) at Y=-263.6: Z_p=0->-263.6, Z_p=10->-273.6, Z_p=36.8->-300.4, Y_p=+1->+Z!)
    arm_neg_asm = (seg_hub_drive + seg_mid_local + seg_tip_local).rotate([90.0, 0.0, 0.0]).translate([0.0, -y_in, z_piv])
    # Assemble +Y arm (rotate([-90,0,0]) at Y=+263.6: Z_p=0->+263.6, Z_p=10->+273.6, Z_p=-15->+248.6!)
    arm_pos_asm = (seg_hub_idler + seg_mid_local + seg_tip_local).rotate([-90.0, 0.0, 0.0]).translate([0.0, y_in, z_piv])

    def _center_xy(mf: m3d.Manifold) -> m3d.Manifold:
        bb = mf.bounding_box()
        return mf.translate([-(bb[0] + bb[3]) / 2.0, -(bb[1] + bb[4]) / 2.0, -bb[2]])

    return (
        arm_neg_asm + arm_pos_asm,
        _center_xy(seg_hub_drive),
        _center_xy(seg_hub_idler),
        _center_xy(seg_mid_print),
        _center_xy(seg_tip_print_raw),
    )


def build_xl_crossbar_3piece() -> Tuple[m3d.Manifold, m3d.Manifold, m3d.Manifold]:
    """Parts 05g (Crossbar Center ×1, 184 mm) & 05h (Crossbar End ×2, 209 mm):
    544 mm 3-piece bolted half-lap crossbar (100% single-body STLs, 0.000mm³ interpenetration!)
    with symmetric 34×34 mm square M4 hub, half-lap pins at ±68 & ±88 mm, and optical halo bolts at ±98 mm
    that pass through the same lap.
    """
    arm_r = XL_PARAMS["arm_radius_mm"]        # 415.0
    z_piv = XL_PARAMS["pivot_z"]              # 135.0
    sq = XL_PARAMS["cradle_sq_bolt_off"]      # 17.0
    opt_y = XL_PARAMS["optical_mount_y_off"]  # 98.0 mm

    # --- 05g Center Beam (X_p = [-105 .. +105], c_main = [-61.75..+61.75]) ---
    # 0.25 mm butt clearance to 05h's lap (starts at 62.0) and to its full-depth beam (starts at 105.25)
    c_hub = compact.rounded_rect_prism(54.0, 54.0, 10.0, r=8.0, z0=0.0, segs=8)
    c_main = compact.rounded_rect_prism(123.5, 34.0, 10.0, r=5.0, z0=0.0, segs=6)
    # Laps run to X_p = ±105.0, so the ±98 halo bolts also clamp the joint and the lap pins can sit 30 mm apart
    c_lap_l = compact.rounded_rect_prism(50.0, 34.0, 4.9, r=4.0, z0=0.0, segs=6).translate([-80.0, 0.0, 0.0])
    c_lap_r = compact.rounded_rect_prism(50.0, 34.0, 4.9, r=4.0, z0=0.0, segs=6).translate([80.0, 0.0, 0.0])
    c_holes = []
    # 4x symmetric 34x34mm square M4 holes for the phone aiming plate 22
    for sx in (-sq, sq):
        for sy in (-sq, sq):
            c_holes.append(m3d.Manifold.cylinder(14.0, 2.15, 2.15, quality=24).translate([sx, sy, -1.0]))
    # Half-lap holes on each end: pins at ±68 and ±88, halo bolts at ±98
    for sign in (-1.0, 1.0):
        for bx, z_off in ((68.0, XL_PARAMS["crossbar_bolt_z_off"]), (88.0, XL_PARAMS["crossbar_bolt_z_off"]), (opt_y, XL_PARAMS["optical_bolt_z_off"])):
            for by in (-z_off, z_off):
                c_holes.append(m3d.Manifold.cylinder(14.0, 2.15, 2.15, quality=24).translate([sign * bx, by, -1.0]))
    center_print = (c_hub + c_main + c_lap_l + c_lap_r) - compact.union_all(c_holes)

    # --- 05h End Beam (print ×2: X_p = [62.0 .. 271.2] = 209.2mm <= 212mm bed!) ---
    # e_lap [62..114] runs into e_main [105.25..271.2], so the print is one body
    e_lap = compact.rounded_rect_prism(52.0, 34.0, 4.9, r=4.0, z0=0.0, segs=6).translate([88.0, 0.0, 0.0])
    e_main = compact.rounded_rect_prism(165.95, 34.0, 10.0, r=6.0, z0=0.0, segs=8).translate([188.225, 0.0, 0.0])
    e_holes = []
    for bx in (68.0, 88.0, opt_y, XL_PARAMS["crossbar_arm_bolt_y"]):
        z_off = XL_PARAMS["optical_bolt_z_off"] if bx == opt_y else XL_PARAMS["crossbar_bolt_z_off"]
        for by in (-z_off, z_off):
            e_holes.append(m3d.Manifold.cylinder(14.0, 2.15, 2.15, quality=24).translate([bx, by, -1.0]))
            if bx < 90.0:  # flush heads on the phone side
                e_holes.append(m3d.Manifold.cylinder(2.45, 4.60, 2.15, quality=32).translate([bx, by, -0.20]))
    for zx in (140.0, 200.0):
        e_holes.append(m3d.Manifold.cube([7.0, 3.2, 14.0], center=True).translate([zx, 0.0, 5.0]))
    end_raw = (e_lap + e_main) - compact.union_all(e_holes)

    # Assemble: crossbar rear face at X = -(arm_r + 10.2), front face at X = -(arm_r + 0.2) (+0.2mm clear of arms!)
    def _to_world(mf: m3d.Manifold) -> m3d.Manifold:
        return mf.rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate([-(arm_r + 10.2), 0.0, z_piv])

    center_asm = _to_world(center_print)
    end_pos_local = end_raw.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 10.0])
    end_neg_local = end_pos_local.rotate([0.0, 0.0, 180.0])
    crossbar_asm = center_asm + _to_world(end_pos_local) + _to_world(end_neg_local)

    eb = end_raw.bounding_box()
    end_print = end_raw.translate([-(eb[0] + eb[3]) / 2.0, -(eb[1] + eb[4]) / 2.0, 0.0])
    return crossbar_asm, center_print, end_print


def build_xl_iphone_cradle_landscape() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 06_xl: Landscape iPhone 17 Pro Max Cradle
    (171.0 × 86.0 × 15.5 mm internal pocket fits thick-cased 168 × 83 × 13 mm Pro Max with +3.0 mm clearance,
    symmetric open 42 mm USB-C cutouts on BOTH ends, recessed M4 bolt counterbores protecting OLED screen,
    and dual side screen-viewing windows!). Prints flat on its back. A cup in the back sits on the dome of plate 22 and four
    studs pull it tight (XL_AIM). The 34 × 34 mm holes still take pins straight into the crossbar, without aiming.
    """
    sq = XL_PARAMS["cradle_sq_bolt_off"]  # 17.0

    # Landscape pocket: X_p = [-85.5 .. +85.5] (171.0mm length), Y_p = [-43.0 .. +43.0] (86.0mm height)
    # 7.5mm backplate accommodates 4.2mm deep M4 socket-head counterbores (>=1.0mm below phone surface!)
    back_center = compact.rounded_rect_prism(58.0, 96.0, 7.5, r=8.0, z0=0.0, segs=8)
    back_bridge_t = compact.rounded_rect_prism(181.0, 14.0, 7.5, r=4.0, z0=0.0, segs=6).translate([0.0, 44.0, 0.0])
    back_bridge_b = compact.rounded_rect_prism(181.0, 14.0, 7.5, r=4.0, z0=0.0, segs=6).translate([0.0, -44.0, 0.0])
    # Top & bottom retaining rails (outer ±51.0mm, inner ±43.0mm -> exact 86.0mm height!)
    rail_top = compact.rounded_rect_prism(181.0, 8.0, 23.0, r=3.5, z0=0.0, segs=6).translate([0.0, 47.0, 0.0])
    rail_bot = compact.rounded_rect_prism(181.0, 8.0, 23.0, r=3.5, z0=0.0, segs=6).translate([0.0, -47.0, 0.0])
    # Symmetric open-center end stops on BOTH -X_p and +X_p (42mm USB-C / port opening at Y_p = [-21..+21] on both ends!)
    end_stops = []
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            end_stops.append(
                compact.rounded_rect_prism(5.0, 30.0, 23.0, r=2.2, z0=0.0, segs=6).translate([sx * 88.0, sy * 36.0, 0.0])
            )
    # 4x silicone retaining band lugs along top & bottom rails
    lugs = [
        compact.rounded_rect_prism(10.0, 6.0, 14.0, r=2.0, z0=0.0, segs=6).translate([lx, sy * 53.0, 0.0])
        for lx in (-54.0, 54.0)
        for sy in (-1.0, 1.0)
    ]

    cradle_body = back_center + back_bridge_t + back_bridge_b + rail_top + rail_bot + compact.union_all(end_stops) + compact.union_all(lugs)
    # 4x symmetric 34×34mm square M4 mount holes + 4.2mm deep phone-side counterbores (faces UP during print -> 0mm² overhang!)
    holes = []
    for sx in (-sq, sq):
        for sy in (-sq, sq):
            holes.append(m3d.Manifold.cylinder(12.0, 2.15, 2.15, quality=24).translate([sx, sy, -1.0]))
            holes.append(m3d.Manifold.cylinder(5.0, 4.4, 4.4, quality=28).translate([sx, sy, 3.9]))
    holes.append(compact.phone_clip_grooves([(x, s * 47.0) for s in (-1.0, 1.0) for x in (-72.0, 0.0, 72.0)], along_x=True))
    # Lower rails between the clips: every gram here costs tilt-motor torque. They still reach the middle of the phone's edge
    holes.extend([m3d.Manifold.cube([48.0, 10.0, 20.0], center=True).translate([sx * 38.0, sy * 47.5, 24.0]) for sx in (-1.0, 1.0) for sy in (-1.0, 1.0)])
    holes.append(_aim_cradle_cuts())
    cradle_print = cradle_body - compact.union_all(holes)
    return xl_mount_to_world(cradle_print), cradle_print


# ─────────────────────────────────────────────────────────────────────────────
# Phone aiming: plate 22 pins to the crossbar, the cradle rocks on its dome, four studs and knobs (23) pull it tight
#
# "Mount frame": x = world Y, y = world Z, z = towards the phone, which is also how 06 and 22 lie on the print bed.
# ─────────────────────────────────────────────────────────────────────────────

XL_AIM: Dict[str, float] = {
    "max_deg": 4.0,          # up/down and left/right, both at once
    "gap": 11.5,             # back of plate 22 to back of cradle 06
    "seat_gap": 0.05,        # plate 22 to crossbar 05g
    "web": 4.1,             # under the pin heads: leaves an m4_14 pin the 0.25 mm of slack the fit test has (the old cradle joint had 0.45)
    "core": 46.0, "core_h": 7.2, "ear_r": 9.6, "ear_h": 5.4,
    "dome_r": 8.0, "cup_r": 7.6,
    "stud_x": 20.0, "stud_y": 38.0,
    "ball_r": 10.0,          # stud heads and knob noses are round, in 45° seats, so both ends can swivel
    "head_z": 11.8,          # centre of the stud head's curve, above the back of the cradle
    "head_top": 4.9,         # flat top of the head, below that centre: 0.6 mm under the phone
    "stud_hole_r": 5.9, "ear_hole_r": 6.4, "seat_r": 8.4,
    "stud_len": 36.5, "stud_t": 7.2,
    "thread_r": 5.0, "thread_depth": 1.2, "thread_pitch": 3.0, "thread_fit": 0.25,
    "knob_r": 9.5, "knob_grip": 6.0,
}
_R2 = math.sqrt(2.0)
XL_AIM_PIVOT_Z = XL_AIM["cup_r"] - XL_AIM["dome_r"] * _R2      # dome centre, measured from the back of the cradle
XL_AIM_NOSE_Z = XL_AIM["seat_r"] - XL_AIM["ball_r"] * _R2      # knob nose centre, measured from the back of plate 22
_AIM_STUD_REACH = XL_AIM["gap"] + XL_AIM["head_z"] - XL_AIM_NOSE_Z  # stud head centre to knob nose centre at zero aim
XL_AIM_STUDS = tuple((sx * XL_AIM["stud_x"], sy * XL_AIM["stud_y"]) for sx in (-1.0, 1.0) for sy in (-1.0, 1.0))


def xl_mount_to_world(mf: m3d.Manifold, up: float = 0.0, side: float = 0.0, cradle: bool = True) -> m3d.Manifold:
    """Place something drawn in the mount frame. cradle=True: z = 0 is the back of the cradle, aimed by `up` (camera
    towards the ceiling) and `side` (camera towards +Y) degrees about the dome. cradle=False: z = 0 is the back of plate 22.
    """
    if cradle:
        mf = mf.translate([0.0, 0.0, -XL_AIM_PIVOT_Z]).rotate([-up, side, 0.0]).translate([0.0, 0.0, XL_AIM_PIVOT_Z + XL_AIM["gap"]])
    x0 = -(XL_PARAMS["arm_radius_mm"] + 0.2) + XL_AIM["seat_gap"]
    return mf.rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate([x0, 0.0, XL_PARAMS["pivot_z"]])


def xl_cradle_back_x() -> float:
    """World X of the back of the cradle at zero aim, arm level."""
    return -(XL_PARAMS["arm_radius_mm"] + 0.2) + XL_AIM["seat_gap"] + XL_AIM["gap"]


def xl_aim_world(mf: m3d.Manifold, up: float, side: float) -> m3d.Manifold:
    """Aim something already in world coordinates: the cradle and whatever rides on it."""
    c = [xl_cradle_back_x() + XL_AIM_PIVOT_Z, 0.0, XL_PARAMS["pivot_z"]]
    back = [-v for v in c]
    # Mount x, y, z are world Y, Z, X
    return mf.translate(back).rotate([0.0, -up, 0.0]).rotate([0.0, 0.0, side]).translate(c)


def _aim_cradle_cuts() -> m3d.Manifold:
    """Cone cup for the dome in the middle, and four slotted seats that stop the studs turning."""
    A = XL_AIM
    cup_top = A["cup_r"] - 3.0
    cuts = [m3d.Manifold.cylinder(cup_top + 0.5, A["cup_r"] + 0.5, 3.0, quality=64).translate([0.0, 0.0, -0.5])]
    touch = A["ball_r"] / _R2
    z_touch, half = A["head_z"] - touch, 8.7
    z_at = lambda u: z_touch + (u - touch)  # noqa: E731
    w = A["stud_t"] + 1.0
    z0 = z_at(A["stud_hole_r"])
    cone = m3d.Manifold.cylinder(12.0, A["stud_hole_r"], A["stud_hole_r"] + 12.0, quality=96).translate([0.0, 0.0, z0])
    seat = cone ^ m3d.Manifold.cube([2.0 * half, w, 12.0]).translate([-half, -w / 2.0, 0.0])
    h = z_at(A["stud_hole_r"]) + 1.01
    hole = m3d.Manifold.cube([2.0 * A["stud_hole_r"], w, h]).translate([-A["stud_hole_r"], -w / 2.0, -1.0])  # as wide as the slot above it, so nothing overhangs
    cuts.extend([(seat + hole).translate([x, y, 0.0]) for x, y in XL_AIM_STUDS])
    return compact.union_all(cuts)


def _aim_thread(length: float, grow: float = 0.0) -> m3d.Manifold:
    """Single-start thread along +z with 45° flanks. The section is a cam; twisting it as it is extruded makes the helix."""
    A = XL_AIM
    pitch, depth, n = A["thread_pitch"], A["thread_depth"], 30
    flat = (pitch / 2.0 - depth) / 2.0
    pts = []
    for i in range(n):
        t = abs((i / n) * pitch - pitch / 2.0)  # 0 at the crest, pitch/2 at the root
        r = A["thread_r"] + grow - min(depth, max(0.0, t - flat))
        pts.append((r * math.cos(2.0 * math.pi * i / n), r * math.sin(2.0 * math.pi * i / n)))
    return m3d.Manifold.extrude(m3d.CrossSection([pts]), length, n_divisions=max(1, round(length / pitch * 18)), twist_degrees=360.0 * length / pitch)


def build_xl_aim_plate() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 22_xl: pins to the crossbar with the four m4_14 pins that used to hold the cradle. The dome carries the cradle;
    the four ears take the knobs, above and below the crossbar where fingers reach them from behind. Prints flat.
    """
    A, sq = XL_AIM, XL_PARAMS["cradle_sq_bolt_off"]
    body = compact.rounded_rect_prism(A["core"], A["core"], A["core_h"], r=4.0, z0=0.0, segs=8)
    for x, y in XL_AIM_STUDS:
        sy = math.copysign(1.0, y)
        tip = m3d.Manifold.cylinder(A["ear_h"], A["ear_r"], A["ear_r"], quality=64).translate([x, y, 0.0])
        root = m3d.Manifold.cube([2.0 * A["ear_r"], 4.0, A["core_h"]], center=True).translate([x - math.copysign(6.6, x), sy * (A["core"] / 2.0 - 2.0), A["core_h"] / 2.0])
        body += m3d.Manifold.batch_hull([tip, root])
    z_p = XL_AIM_PIVOT_Z + A["gap"]
    dome = m3d.Manifold.sphere(A["dome_r"], 96).translate([0.0, 0.0, z_p])
    body += dome ^ m3d.Manifold.cube([40.0, 40.0, 40.0], center=True).translate([0.0, 0.0, 20.0 + 1.0])
    cuts = []
    for x in (-sq, sq):
        for y in (-sq, sq):
            cuts.append(m3d.Manifold.cylinder(14.0, 2.15, 2.15, quality=24).translate([x, y, -1.0]))
            cuts.append(m3d.Manifold.cylinder(8.0, 4.4, 4.4, quality=32).translate([x, y, A["web"]]))
    z_hole = A["seat_r"] - A["ear_hole_r"]
    for x, y in XL_AIM_STUDS:
        cuts.append(m3d.Manifold.cylinder(z_hole + 1.0, A["seat_r"] + 1.0, A["ear_hole_r"], quality=64).translate([x, y, -1.0]))
        cuts.append(m3d.Manifold.cylinder(14.0, A["ear_hole_r"], A["ear_hole_r"], quality=64).translate([x, y, 0.0]))
    plate = body - compact.union_all(cuts)
    return xl_mount_to_world(plate, cradle=False), plate


def build_xl_aim_stud() -> m3d.Manifold:
    """Stud along +z with the centre of its head's curve at the origin. Flat on both sides: it prints lying down, so the
    layers run along it, and the flat head sits in a slot so it cannot turn.
    """
    A = XL_AIM
    r, ht, hw = A["ball_r"], A["head_top"], 8.3
    arc = [(u, math.sqrt(r * r - u * u)) for u in (hw, 7.8, 7.3, 6.8, 6.3, 5.8, 5.3, 4.6)]
    head = m3d.Manifold.revolve(m3d.CrossSection([[(0.0, ht), (hw - 0.5, ht), (hw, ht + 0.5)] + arc + [(0.0, arc[-1][1])]]), 96)
    z0, z1, neck = 8.0, A["stud_len"], 13.0  # plain where the cradle is, threaded where the knob can be
    shaft = _aim_thread(z1 - z0).translate([0.0, 0.0, z0]) ^ m3d.Manifold.cube([40.0, 40.0, 100.0], center=True).translate([0.0, 0.0, neck + 50.0])
    shaft += m3d.Manifold.cylinder(neck - z0 + 0.2, A["thread_r"], A["thread_r"], quality=48).translate([0.0, 0.0, z0])
    lead = m3d.Manifold.cylinder(z1 - z0, A["thread_r"] + z1 - z0 - 1.6, A["thread_r"] - 1.6, quality=64).translate([0.0, 0.0, z0])
    slab = m3d.Manifold.cube([40.0, A["stud_t"], 200.0], center=True)
    return ((head + (shaft ^ lead)) ^ slab).simplify(0.02)


def build_xl_aim_knob() -> m3d.Manifold:
    """Knob nut with the centre of its round nose at the origin, nose towards +z. Prints standing on its flat back."""
    A = XL_AIM
    r, kr = A["ball_r"], A["knob_r"]
    z_nose, z_side = math.sqrt(r * r - 6.0**2), math.sqrt(r * r - kr * kr)
    z_back = z_side - A["knob_grip"]
    n = 12
    us = [kr + (6.0 - kr) * i / n for i in range(n + 1)]
    prof = [(0.0, z_back), (kr - 0.6, z_back), (kr, z_back + 0.6)] + [(u, math.sqrt(r * r - u * u)) for u in us] + [(0.0, z_nose)]
    body = m3d.Manifold.revolve(m3d.CrossSection([prof]), 96)
    grips = [m3d.Manifold.cylinder(20.0, 1.6, 1.6, quality=24).translate([(kr + 0.6) * math.cos(a), (kr + 0.6) * math.sin(a), z_back - 0.5])
             for a in (2.0 * math.pi * i / 10 for i in range(10))]
    length = z_nose - z_back
    # The thread starts where a knob at zero aim stands square to the rig
    start = 360.0 * (_AIM_STUD_REACH - z_back - 8.0) / A["thread_pitch"]
    bore = _aim_thread(length + 2.0 * A["thread_pitch"], A["thread_fit"]).rotate([0.0, 0.0, -start]).translate([0.0, 0.0, z_back - A["thread_pitch"]])
    r_in = A["thread_r"] + A["thread_fit"]
    lead = m3d.Manifold.cylinder(1.4, r_in + 0.3, r_in - 1.1, quality=64)
    ends = lead.translate([0.0, 0.0, z_back - 0.01]) + lead.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_nose + 0.01])
    return (body - compact.union_all(grips) - bore - ends).simplify(0.02)


def _on_bed(mf: m3d.Manifold) -> m3d.Manifold:
    return mf.translate([0.0, 0.0, -mf.bounding_box()[2]])


def _aim_stud_print() -> m3d.Manifold:
    return _on_bed(build_xl_aim_stud().rotate([90.0, 0.0, 0.0]))


def build_xl_aim_screw_set() -> m3d.Manifold:
    """Part 23_xl: four studs lying on a flat side and four knobs standing on their backs."""
    return compact.layout_bodies([_aim_stud_print()] * 4 + [_on_bed(build_xl_aim_knob())] * 4, 90.0, gap=4.0)


def xl_aim_screws(up: float = 0.0, side: float = 0.0) -> List[Tuple[m3d.Manifold, m3d.Manifold]]:
    """(stud, knob) pairs as fitted, in world coordinates, for a given aim. Each stud runs straight from its seat in the
    cradle to its seat in plate 22, and the knob sits where that plate stops it.
    """
    stud, knob = build_xl_aim_stud(), build_xl_aim_knob()
    out = []
    for x, y in XL_AIM_STUDS:
        dot = m3d.Manifold.cube([0.02] * 3, center=True).translate([x, y, XL_AIM["head_z"]])
        dot = dot.translate([0.0, 0.0, -XL_AIM_PIVOT_Z]).rotate([-up, side, 0.0]).translate([0.0, 0.0, XL_AIM_PIVOT_Z + XL_AIM["gap"]])
        b = dot.bounding_box()
        head = [(b[i] + b[i + 3]) / 2.0 for i in range(3)]
        d = [x - head[0], y - head[1], XL_AIM_NOSE_Z - head[2]]
        dist = math.sqrt(sum(v * v for v in d))
        # Turn +z onto d: first about x, then about y
        ry = math.degrees(math.asin(max(-1.0, min(1.0, d[0] / dist))))
        rx = math.degrees(math.atan2(-d[1], d[2]))
        # The knob is drawn nose-first (+z towards the phone); its thread phase has to match the stud at this distance
        k = knob.rotate([180.0, 0.0, 0.0])
        place = lambda m: xl_mount_to_world(m.rotate([0.0, ry, 0.0]).rotate([rx, 0.0, 0.0]).translate(head), cradle=False)  # noqa: B023, E731
        phase = 360.0 * (dist - _AIM_STUD_REACH) / XL_AIM["thread_pitch"]
        out.append((place(stud), place(k.rotate([0.0, 0.0, phase]).translate([0.0, 0.0, dist + 0.03]))))
    return out


# (rail side, distance along the rail). The cradle has grooves at 0 and ±72, so the clips stay clear of the
# camera whichever way round the phone sits, and of the ears of plate 22 when it is aimed. These are the spots for a camera at +X (right-hand side from behind).
XL_PHONE_CLIP_SPOTS = ((-1.0, -72.0), (1.0, -72.0), (-1.0, 0.0), (1.0, 0.0))


def build_xl_optical_led_ring_mount() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """Part 11_xl: Wide-Aperture Coaxial 4-LED Photometric Stereo & Ring-Light Halo for AutoRig XL
    (clears the phone, its camera plateau and the cable with the phone aimed 4° any way; bosses at ±98 mm -> 210 mm wide).
    Turned towards the camera end, the ring comes closer to the picture: the guides say to check the live view.
    """
    r_in = XL_PARAMS["ring_r_in"]
    r_out = r_in + 13.0
    ring_h = 7.0
    standoff_h = XL_PARAMS["ring_standoff"]   # 23 mm cradle + 4.5 mm camera plateau, in front of plate 22 and tilted to its limit
    opt_y = XL_PARAMS["optical_mount_y_off"]  # 98.0 mm

    ring_profile = [
        (r_in, 0.0), (r_out, 0.0),
        (r_out, ring_h - 1.2), (r_out - 1.2, ring_h),
        (r_in + 1.0, ring_h), (r_in, ring_h - 1.0),
    ]
    halo = compact.revolve_profile(ring_profile, segments=144)

    flanges = []
    for sx in (-1.0, 1.0):
        boss = compact.rounded_rect_prism(14.0, 35.0, standoff_h, r=5.5, z0=0.0, segs=8).translate([sx * opt_y, 0.0, 0.0])
        web_pts = compact.rounded_rect_2d(14.0, 35.0, 5.5, segs=6)
        arc_pts = [
            (sx * r_out * math.cos(math.radians(a)), r_out * math.sin(math.radians(a)))
            for a in (-24.0, -14.0, -7.0, 0.0, 7.0, 14.0, 24.0)
        ]
        hull_pts = (
            [[sx * opt_y + x, y, 0.0] for x, y in web_pts]
            + [[sx * opt_y + x, y, ring_h] for x, y in web_pts]
            + [[x, y, 0.0] for x, y in arc_pts]
            + [[x, y, ring_h - 1.2] for x, y in arc_pts]
        )
        flanges.append(boss + m3d.Manifold.hull_points(hull_pts))
    body = halo + compact.union_all(flanges)

    cuts = []
    for sx in (-1.0, 1.0):
        # Open slot through each post for the USB-C plug, whichever way round the phone sits
        cuts.append(m3d.Manifold.cube([20.0, 18.4, 60.0], center=True).translate([sx * opt_y, 0.0, 12.6 + 30.0]))
        for yp in (-XL_PARAMS["optical_bolt_z_off"], XL_PARAMS["optical_bolt_z_off"]):
            bx = sx * opt_y
            cuts.append(m3d.Manifold.cylinder(standoff_h + 2.0, 2.15, 2.15, quality=24).translate([bx, yp, -1.0]))
            cuts.append(m3d.Manifold.cylinder(10.0, 4.2, 4.2, quality=28).translate([bx, yp, -0.5]))
            cuts.append(m3d.Manifold.cylinder(2.1, 4.2, 2.15, quality=28).translate([bx, yp, 9.5]))

    r_led = XL_PARAMS["ring_r_in"] + 6.5
    for deg in (0.0, 90.0, 180.0, 270.0):
        rad = math.radians(deg)
        lx, ly = r_led * math.cos(rad), r_led * math.sin(rad)
        cuts.append(m3d.Manifold.cylinder(14.0, 2.65, 2.65, quality=24).translate([lx, ly, -1.0]))  # into the cable slot where a post is behind
        tx, ty = -math.sin(rad), math.cos(rad)
        for sign_t in (-9.5, 9.5):
            cuts.append(
                m3d.Manifold.cylinder(ring_h + 2.0, 1.38, 1.38, quality=18)
                .translate([lx + sign_t * tx, ly + sign_t * ty, -1.0])
            )

    ring_print = body - compact.union_all(cuts)
    ring_asm = (
        ring_print.rotate([90.0, 0.0, 0.0])
        .rotate([0.0, 0.0, -90.0])
        .translate([-(XL_PARAMS["arm_radius_mm"] - standoff_h), 0.0, XL_PARAMS["pivot_z"]])
    )
    return ring_asm, ring_print


# Cable clips: (plate thickness, how many). 10 = arms, crossbar and tower 04b, 14 = tower 04c.
XL_CABLE_CLIPS: Tuple[Tuple[float, int], ...] = ((10.0, 14), (14.0, 2))
XL_RAIL_SADDLES = 4
XL_RAIL_W = 66.0         # Inner rail and outer rail neck, the stretch under the platter
XL_CABLE_R = 4.5         # Room for a Ø9 bundle: motor, home switch, LED and a phone cable
XL_CLIP_W = 8.0          # Clip width along the plate edge (print height)


def _cable_hook_2d(cx: float, cy: float) -> m3d.CrossSection:
    """Open ring for a cable, mouth facing +y. Push the cable in through the 3.6 mm mouth."""
    r_in, r_out, mouth = XL_CABLE_R, XL_CABLE_R + 2.0, 3.6
    ring = m3d.CrossSection.circle(r_out, 48) - m3d.CrossSection.circle(r_in, 48)
    ring = ring - m3d.CrossSection.square([mouth, r_out + 1.0]).translate([-mouth / 2.0, 0.0])
    return ring.translate([cx, cy])


def _edge_clip_2d(t: float, jaw: float, hook_x: float = 0.0, fit: float = 0.25) -> m3d.CrossSection:
    """C-clip over the edge of a plate t thick (plate edge face on y = 0, plate below), cable hook on its back.
    The jaws open at the root and close `fit` mm at the tips, so they spring onto the plate and hold by friction.
    """
    w, back = 2.4, 2.6
    g0, g1 = t / 2.0 + 0.05, t / 2.0 - fit / 2.0
    pts = [(-g0 - w, back), (-g0 - w, -jaw), (-g1 - 1.0, -jaw), (-g1, -jaw + 1.5), (-g0, 0.0),
           (g0, 0.0), (g1, -jaw + 1.5), (g1 + 1.0, -jaw), (g0 + w, -jaw), (g0 + w, back)]
    body = m3d.CrossSection([pts])
    hook_y = back + 1.0 + XL_CABLE_R
    neck = m3d.CrossSection.square([4.0, 2.0]).translate([hook_x - 2.0, back - 0.2])
    return body + neck + _cable_hook_2d(hook_x, hook_y)


def build_xl_cable_clip(t: float, fit: float = 0.25) -> m3d.Manifold:
    """Snap-on cable clip for the edge of a plate t mm thick (arms, crossbar, tower window and arch). Prints flat."""
    return m3d.Manifold.extrude(_edge_clip_2d(t, 9.0, fit=fit), XL_CLIP_W)


def build_xl_rail_cable_saddle(fit: float = 0.3) -> m3d.Manifold:
    """Saddle over a 66 mm rail, under the platter: the cable runs along the rail top near its +X edge.
    It stands no higher than Z = 18 + 15 = 33, clear of the platter underside at Z = 40.2. Prints flat.
    """
    return m3d.Manifold.extrude(_edge_clip_2d(XL_RAIL_W, 10.0, hook_x=XL_RAIL_W / 2.0 - 11.0, fit=fit), XL_CLIP_W)


def build_xl_cable_clip_set() -> m3d.Manifold:
    """Part 20_xl: cable clips and rail saddles for the motor, home switch, LED ring and phone cables."""
    bodies: List[m3d.Manifold] = []
    for t, n in XL_CABLE_CLIPS:
        bodies.extend([build_xl_cable_clip(t)] * n)
    bodies.extend([build_xl_rail_cable_saddle()] * XL_RAIL_SADDLES)
    return compact.layout_bodies(bodies, 150.0, gap=3.0)


def xl_cable_route_standin() -> Tuple[m3d.Manifold, m3d.Manifold]:
    """(saddles, cable) along the -Y rails, as fitted, for the platter clearance check."""
    rail_top = 18.0
    saddle = build_xl_rail_cable_saddle(fit=0.0).rotate([90.0, 0.0, 0.0])  # profile in XZ, width along Y
    saddles = compact.union_all([saddle.translate([0.0, -y + XL_CLIP_W / 2.0, rail_top]) for y in (140.0, 245.0)])
    hook_x, hook_z = XL_RAIL_W / 2.0 - 11.0, rail_top + 2.6 + 1.0 + XL_CABLE_R
    def run(y0: float, y1: float, z: float) -> m3d.Manifold:
        return m3d.Manifold.cylinder(y1 - y0, XL_CABLE_R, XL_CABLE_R, quality=24).rotate([90.0, 0.0, 0.0]).translate([hook_x, -y0, z])
    # Near the hub it lies flat on the rail (Z 18..27), under the 82T gear (Z 28); from r = 104 out it rides in the hooks
    cable = run(76.0, 106.0, rail_top + XL_CABLE_R) + run(100.0, 266.0, hook_z)
    return saddles, cable


# Support spring: Prime-Line SP 9670, a hardware-store extension spring (3/8 in OD, 0.041 in wire, 3-3/8 in long, open
# loops). Listed limits: 6.52 lb at 3.88 in of stretch. The seller gives no initial tension, so checks use a range.
XL_SPRING = {
    "od": 9.53,
    "wire": 1.04,
    "free_len": 85.7,  # over the loops
    "max_stretch": 98.6,
    "rate": 29.0 / 98.6,  # N/mm
    "initial_n": (0.0, 5.0),  # lowest and highest initial tension to expect
}


def xl_spring_state(deg: float) -> Dict[str, Any]:
    """Support spring with the arm at `deg`: peg position from the pivot, stretch (mm), pull range (N), torque range (N·m)."""
    hook = XL_PARAMS["spring_hook_xz"]
    px, pz = XL_PARAMS["spring_peg_xz"]
    a = math.radians(deg)
    peg = (px * math.cos(a) + pz * math.sin(a), -px * math.sin(a) + pz * math.cos(a))
    dist = math.hypot(peg[0] - hook[0], peg[1] - hook[1])
    # The loops bear on the far sides of two 4 mm bolts
    stretch = dist + 4.0 - (XL_SPRING["free_len"] - 2.0 * XL_SPRING["wire"])
    lever = (hook[0] * peg[1] - hook[1] * peg[0]) / dist  # positive: lifts the arm
    pull = tuple(i + XL_SPRING["rate"] * max(stretch, 0.0) for i in XL_SPRING["initial_n"])
    return {"hook": hook, "peg": peg, "dist": dist, "stretch": stretch, "pull": pull, "torque": tuple(f * lever * 1e-3 for f in pull)}


def xl_spring_parts(deg: float) -> Tuple[m3d.Manifold, m3d.Manifold, m3d.Manifold]:
    """Stand-ins (hook bolt, peg bolt, spring) with the arm at `deg`. Both are M4 × 30 socket heads with a washer under the
    head, a washer and nut at the tower or arm, and a washer and nut at the tip. The washers are 12 mm wide: the arm hole
    has an 8.8 mm countersink, and the spring's loop could slip over a bare nut.
    """
    st, z_piv = xl_spring_state(deg), XL_PARAMS["pivot_z"]

    def rod(r: float, y0: float, y1: float, at: Tuple[float, float]) -> m3d.Manifold:
        return m3d.Manifold.cylinder(y1 - y0, r, r, quality=24).rotate([-90.0, 0.0, 0.0]).translate([at[0], y0, z_piv + at[1]])

    y_t, y_a = XL_PARAMS["tower_inner_y"], XL_PARAMS["arm_y_outer"]

    def bolt(y0: float, wall: float, way: float, at: Tuple[float, float]) -> m3d.Manifold:
        """Seated on the far side of `wall`; `y0` is the face it sticks out of, `way` the direction."""
        tip = 30.0 - 1.0 - wall
        spans = ((2.0, 0.0 - wall, tip), (3.5, -wall - 5.0, -wall - 1.05), (6.0, -wall - 1.05, -wall - 0.05), (6.0, 0.05, 1.05), (4.1, 1.05, 4.2), (6.0, tip - 4.2, tip - 3.2), (4.1, tip - 3.2, tip))
        return compact.union_all([rod(r, min(y0 + way * u, y0 + way * v), max(y0 + way * u, y0 + way * v), at) for r, u, v in spans])

    hook_bolt = bolt(y_t, XL_PARAMS["tower_outer_y"] - y_t, -1.0, st["hook"])
    peg_bolt = bolt(y_a, y_a - XL_PARAMS["arm_y_inner"], 1.0, st["peg"])
    r_s = XL_SPRING["od"] / 2.0
    spring = m3d.Manifold.hull(
        rod(r_s, y_t - 9.8 - r_s, y_t - 9.8 + r_s, st["hook"]) + rod(r_s, y_a + 13.8 - r_s, y_a + 13.8 + r_s, st["peg"])
    )
    return hook_bolt, peg_bolt, spring


def _placed(mf: m3d.Manifold, cols: Tuple[Tuple[float, float, float], ...], at: Tuple[float, float, float]) -> m3d.Manifold:
    """Turn a flat-printed clip so its profile x, profile y and width go along the three given world axes."""
    r = [[cols[c][row] for c in range(3)] for row in range(3)]
    return mf.transform([r[0] + [at[0]], r[1] + [at[1]], r[2] + [at[2]]])


def xl_cable_clip_spots() -> Tuple[Dict[str, m3d.Manifold], Dict[str, m3d.Manifold]]:
    """Where the clips go on the -Y side, as fitted (no grip): (on the frame, on the arm with the arm level).
    Route: pod -> 07b trough -> round the pedestal on the desk -> saddles on the -Y rails -> over the 04b foot ->
    through the 04b window -> up the outside -> over the arch -> slack loop -> along the top edge of the -Y arm ->
    along the bottom edge of the crossbar to the light ring and the phone.
    """
    X, Y, Z, nZ = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0)
    z_piv, y_t = XL_PARAMS["pivot_z"], -XL_PARAMS["tower_inner_y"] - 5.0  # 04b plate centre
    y_arm = -(XL_PARAMS["arm_y_inner"] + XL_PARAMS["arm_y_outer"]) / 2.0
    c10 = build_xl_cable_clip(10.0, fit=0.0)
    w = XL_CLIP_W
    frame = {
        "clip 04b window": _placed(c10, (Y, X, nZ), (-21.0, y_t, 66.0)),
        "clip 04b arch": _placed(c10, (Y, Z, X), (-w / 2.0, y_t, z_piv + XL_PARAMS["tower_arch_r"])),
    }
    arm = {f"clip arm {i + 1}": _placed(c10, (Y, Z, X), (x, y_arm, z_piv + 17.0)) for i, x in enumerate((-84.0, -209.0, -384.0))}
    x_bar = -(XL_PARAMS["arm_radius_mm"] + 5.2)
    arm.update({f"clip crossbar {i + 1}": _placed(c10, (X, nZ, Y), (x_bar, y, z_piv - 17.0)) for i, y in enumerate((-154.0, -204.0))})
    return frame, arm


def build_xl_pivot_washer(tower: str) -> m3d.Manifold:
    """Printed Ø35 pivot washer, flat on the bed. The pivot pin head bears on it and it bears on the tower's outer face,
    so pulling the arm inward loads the tower wall and not the bushing (the 04b bushing used to push out through its
    1 mm lip). '04b': 8 mm thick, with a spigot that fills the gearbox recess and keeps the bushing in its seat.
    '04c': 4 mm thick. Both outer faces end at |Y| = 318, so one pivot pin length fits both towers.
    """
    r, out_y = XL_PARAMS["pivot_washer_r"], XL_PARAMS["pivot_washer_out_y"]
    t = out_y - (XL_PARAMS["stepper_tower_outer_y"] if tower == "04b" else XL_PARAMS["tower_outer_y"])
    prof = [(4.2, 0.0), (r - 0.6, 0.0), (r, 0.6), (r, t - 0.8), (r - 0.8, t), (4.2, t)]
    if tower == "04b":
        # Spigot: Ø25.0 in the Ø25.5 gearbox recess, 2.2 long, stops 0.2 mm short of the bushing
        prof = [(4.2, 0.0), (r - 0.6, 0.0), (r, 0.6), (r, t - 0.8), (r - 0.8, t), (12.5, t), (12.5, t + 1.8), (12.1, t + 2.2), (4.2, t + 2.2)]
    return compact.revolve_profile(prof, segments=96)


def _xl_fasteners() -> Dict[str, m3d.Manifold]:
    """Printed pins (and the two pivot washers) for every XL joint. Grip is measured from head seat to barb seat.
    Every M4 joint also takes a steel M4 bolt and nut instead (see the bolt list in BOM_AND_WIRING.md).
    """
    grip_pivot = XL_PARAMS["pivot_washer_out_y"] - XL_PARAMS["arm_y_inner"]  # 54.4: washer, tower, gap and arm hub
    return {
        "deck_flush": compact.make_snap_pin(4.00, 8.5, flush=True),    # 5 mm deck + 7 mm hub / key, less the 3.5 mm pocket
        "lap_flush": compact.make_snap_pin(4.00, 10.0, flush=True),    # arm and crossbar half-laps
        # Runs loose on purpose (0.5 mm): it is the axle of the platter hold-down, not a clamp
        "center_pin": compact.make_snap_pin(4.00, XL_PARAMS["platter_top_z"] - compact.PARAMS["holddown_seat_z"] + 0.45, flush=True),
        "m4_14": compact.make_snap_pin(4.00, 14.1),                    # rails, roller pods, phone aiming plate
        "m4_23": compact.make_snap_pin(4.00, 23.5),                    # tower feet, arm tips to the crossbar
        "pivot_pin": compact._make_oct_pin(7.90, grip_pivot + 0.35 + 3.8, 14.0, 5.5, split_barb=True, barb_extra=0.60, barb_back=3.8),
        "lock_pin": compact.make_grip_pin(7.90, 34.0, head_w=18.0, head_len=14.0),
        "pivot_washer_04b": build_xl_pivot_washer("04b"),
        "pivot_washer_04c": build_xl_pivot_washer("04c"),
    }


# key -> (needed, spares, where it goes)
XL_PIN_SCHEDULE: Dict[str, Tuple[int, int, str]] = {
    "deck_flush": (52, 6, "platter: 16 wedge to hub, 32 wedge to seam key, 4 centre cap"),
    "lap_flush": (24, 4, "16 arm laps (05a/05a2 to 05b to 05c), 8 crossbar laps (05g to 05h)"),
    "m4_14": (36, 4, "8 pedestal to inner rail, 8 inner to outer rail, 16 roller pods, 4 phone aiming plate 22"),
    "m4_23": (12, 3, "8 tower feet, 4 arm tips to crossbar"),
    "center_pin": (1, 1, "platter hold-down, down through the centre cap, hub and spindle"),
    "pivot_pin": (2, 1, "through each pivot washer and tower bushing into the arm hub"),
    "lock_pin": (2, 1, "tilt lock, one through each tower into the arm lug"),
}


def build_xl_pivot_washer_pair() -> m3d.Manifold:
    """Part 21_xl: the two pivot washers, 04b (8 mm, with spigot) and 04c (4 mm)."""
    return build_xl_pivot_washer("04b").translate([-20.0, 0.0, 0.0]) + build_xl_pivot_washer("04c").translate([20.0, 0.0, 0.0])


def build_xl_fastener_kit() -> m3d.Manifold:
    """Part 18_xl: every printed pin the XL rig needs, with spares."""
    pins = _xl_fasteners()
    bodies: List[m3d.Manifold] = []
    for key, (need, spare, _where) in XL_PIN_SCHEDULE.items():
        bodies.extend([pins[key]] * (need + spare))
    return compact.layout_bodies(bodies, 208.0, gap=2.3)


def build_xl_fit_test() -> m3d.Manifold:
    """Part 00_xl: small samples of every XL fit, to print before committing to the 2 kg of large parts."""
    z_bot, z_lap, z_top = XL_PARAMS["platter_deck_bot_z"], XL_PARAMS["platter_lap_z"], XL_PARAMS["platter_top_z"]
    hub_bit = compact.rounded_rect_prism(22.0, 22.0, z_lap - z_bot, r=3.0, z0=z_bot) - compact.union_all(_m4_flush_stack_cuts(0.0, 0.0, upper=False))
    deck_bit = compact.rounded_rect_prism(22.0, 22.0, z_top - z_lap, r=3.0, z0=z_lap) - compact.union_all(_m4_flush_stack_cuts(0.0, 0.0, upper=True))
    solid, cut = _roller_fork()
    fork = (solid + compact.rounded_rect_prism(22.0, 22.0, 18.0, r=3.0)) - cut
    fork = fork ^ m3d.Manifold.cube([40.0, 40.0, 30.0], center=True).translate([0.0, 0.0, 28.0])
    r_h = XL_PARAMS["tilt_lock_hole_r"]
    lock_bit = compact.rounded_rect_prism(18.0, 18.0, 10.0, r=3.0) - m3d.Manifold.cylinder(14.0, r_h, r_h, quality=36).translate([0.0, 0.0, -1.0])
    bodies = compact.fit_test_bodies() + [
        hub_bit.rotate([180.0, 0.0, 0.0]),
        deck_bit.rotate([180.0, 0.0, 0.0]),
        _xl_fasteners()["deck_flush"],
        fork,
        build_xl_roller_wheel(22.0),
        build_xl_roller_axle(),
        lock_bit,
        compact.make_grip_pin(7.90, 16.0, head_w=18.0, head_len=14.0),
        # Cable clip gauge: steps 10 / 14 mm thick (arms, crossbar and tower 04b; tower 04c) and a 10 mm clip
        compact.union_all([m3d.Manifold.cube([12.0, 14.0, t]).translate([12.0 * i, 0.0, 0.0]) for i, (t, _n) in enumerate(sorted(XL_CABLE_CLIPS))]),
        build_xl_cable_clip(10.0),
        # A stud and a knob of the phone aiming set: the only printed thread on the rig
        _aim_stud_print(),
        _on_bed(build_xl_aim_knob()),
    ]
    return compact.layout_bodies(bodies, 120.0)


def generate_all(printer_id: str = "creality_ender3_v3") -> Dict:
    if printer_id not in PRINTER_VOLUMES_MM:
        raise ValueError(f"Unknown printer '{printer_id}'. Valid options: {sorted(PRINTER_VOLUMES_MM)}")
    bed_x, bed_y, bed_z = PRINTER_VOLUMES_MM[printer_id]
    # Hard OSS portability cap: every STL MUST fit <= 212 x 212 mm (220x220 printers) AND selected printer!
    max_xy = min(212.0, min(bed_x, bed_y))

    # Reuse exact verified Compact pedestal, motor bridge, NEMA 17 spacer, pinions, shroud, pod, lid, cage, risers, halo
    pedestal_mf = compact.build_pedestal_base()
    bridge_asm, bridge_print = compact.build_stepper_bridge_plate()
    nema_spacer_mf = compact.build_nema17_drop_spacer()
    pinion_28_mf = compact.build_pinion_28byj48()
    pinion_n17_mf = compact.build_pinion_nema17()
    shroud_asm, shroud_print = compact.build_pinion_gear_shroud()
    cage_mf = compact.build_ball_cage_6mm()
    risers_mf = compact.build_nema17_riser_feet(19)
    _, pod_print = compact.build_electronics_pod()
    _, pod_lid_print = compact.build_electronics_pod_lid()

    # Outboard pod assembly at X = 268.0 (+8mm clear outside Ø520mm platter!)
    pod_x = XL_PARAMS["pod_world_x"]
    pod_h = compact.PARAMS["pod_height_mm"]
    pod_asm = pod_print.translate([pod_x, 0.0, 0.0])
    pod_lid_asm = (
        pod_lid_print.translate([0.0, 0.0, -4.6])
        .rotate([180.0, 0.0, 0.0])
        .translate([pod_x + 35.0, 0.0, pod_h + 0.1])
    )
    pod_ext_asm, pod_ext_print = build_xl_pod_extension_arm()

    # New AutoRig XL Modular Parts
    hub_asm, hub_print = build_xl_platter_hub_82t()
    wedge_asm, wedge_print = build_xl_platter_rim_wedge()
    wedges_8_asm = compact.union_all([wedge_asm.rotate([0.0, 0.0, i * 45.0]) for i in range(8)])
    cap_asm, cap_print = build_xl_platter_center_cap()
    key_asm, key_print = build_xl_platter_seam_key()
    keys_8_asm = compact.union_all([key_asm.rotate([0.0, 0.0, i * 45.0]) for i in range(8)])
    platter_full_asm = hub_asm + wedges_8_asm + cap_asm + keys_8_asm
    roller_set_mf = build_xl_roller_set()
    fastener_kit_mf = build_xl_fastener_kit()
    cable_clips_mf = build_xl_cable_clip_set()
    fit_test_mf = build_xl_fit_test()
    glide_mf = compact.build_zero_hw_glide_ring_r64()
    bushing_one_mf, bushings_pair_mf = compact.build_zero_hw_608_bushings()

    rails_in_asm, rail_in_print, rails_out_asm, rail_out_print = build_xl_outrigger_rails()
    rollers_asm, roller_right_print, roller_left_print = build_xl_perimeter_roller_pods()
    tower_pg_asm, tower_pg_print = build_xl_tower_stepper_pg()
    tower_idler_asm, tower_idler_print = build_xl_tower_idler()
    rear_collar_asm, rear_collar_print = build_xl_nema17_rear_collar()

    arms_asm, arm_drive_print, arm_idler_print, arm_mid_print, arm_tip_print = build_xl_yoke_arm_segments()
    crossbar_asm, crossbar_center_print, crossbar_end_print = build_xl_crossbar_3piece()
    cradle_asm, cradle_print = build_xl_iphone_cradle_landscape()
    aim_plate_asm, aim_plate_print = build_xl_aim_plate()
    optical_ring_asm, optical_ring_print = build_xl_optical_led_ring_mount()

    # =========================================================================
    # EXHAUSTIVE AUTOMATED ENGINEERING VERIFICATION (ZERO BLIND SPOTS!)
    # =========================================================================
    # 1. Pairwise static collisions between ALL assembled static parts
    static_named = [
        ("pedestal", pedestal_mf),
        ("bridge_plate", bridge_asm),
        ("pinion_shroud", shroud_asm),
        ("pod_ext_arm", pod_ext_asm),
        ("electronics_pod", pod_asm),
        ("electronics_pod_lid", pod_lid_asm),
        ("rails_inner", rails_in_asm),
        ("rails_outer", rails_out_asm),
        ("perimeter_rollers", rollers_asm),
        ("tower_stepper_pg", tower_pg_asm),
        ("nema17_rear_collar", rear_collar_asm),
        ("tower_idler", tower_idler_asm),
    ]
    for i in range(len(static_named)):
        for j in range(i + 1, len(static_named)):
            n1, m1 = static_named[i]
            n2, m2 = static_named[j]
            ov = float((m1 ^ m2).volume())
            assert ov < 0.05, f"STATIC COLLISION {n1} vs {n2}: {ov:.3f} mm³!"

    # 2. Interlocking Ø520mm platter hub vs wedges & wedge-vs-adjacent-wedge collision checks
    assert float((hub_asm ^ wedges_8_asm).volume()) < 0.05, "Platter hub collides with rim wedges!"
    assert float((cap_asm ^ (hub_asm + wedges_8_asm)).volume()) < 0.05, "Centre cap collides with hub or wedges!"
    assert float((keys_8_asm ^ (hub_asm + wedges_8_asm)).volume()) < 0.05, "Seam keys collide with hub or wedges!"
    # Lifting any one wedge 1 mm must run into its neighbours' keys or the cap: the platter is one locked plate
    lifted = wedge_asm.translate([0.0, 0.0, 1.0])
    assert float((lifted ^ cap_asm).volume()) > 1.0, "Centre cap does not hold the wedge tips down!"
    c4 = 2.0 * math.cos(math.radians(22.5))
    hold_pin = _xl_fasteners()["center_pin"].translate([0.0, 0.0, -c4]).rotate([0.0, 90.0, 0.0]).translate([0.0, 0.0, XL_PARAMS["platter_top_z"]])
    assert float((hold_pin ^ (hub_asm + cap_asm + pedestal_mf)).volume()) < 0.05, "Centre hold-down pin collides!"
    assert float((hold_pin.translate([0.0, 0.0, 1.5]) ^ pedestal_mf).volume()) > 0.5, "Centre pin does not hold the platter down!"
    dropped = wedge_asm.translate([0.0, 0.0, -1.0])
    assert float((dropped ^ (hub_asm + keys_8_asm)).volume()) > 100.0, "Wedge is not carried by the hub and seam keys!"
    assert float((wedge_asm ^ wedge_asm.rotate([0.0, 0.0, 45.0])).volume()) < 0.05, "Adjacent platter wedges collide!"

    # 3. Printed rollers, dropped on their axles as they sit under load, against forks and platter
    z_ax = XL_PARAMS["roller_axle_z"]
    loaded_drop = 0.38
    roller_gaps = {}
    for dia in XL_PARAMS["roller_wheel_dias"]:
        wheel = build_xl_roller_wheel(dia).translate([0.0, 0.0, -4.5]).rotate([90.0, 0.0, 0.0]).translate([0.0, 0.0, z_ax - loaded_drop])
        wheels = compact.union_all([wheel.rotate([0.0, 0.0, d - 90.0]).translate([x, y, 0.0]) for x, y, d in roller_stations()])
        assert float((wheels ^ rails_out_asm).volume()) < 0.05, f"Ø{dia} rollers collide with the outer rails!"
        assert float((wheels ^ rollers_asm).volume()) < 0.05, f"Ø{dia} rollers collide with roller pods!"
        assert float((wheels ^ platter_full_asm).volume()) < 0.05, f"Ø{dia} rollers collide with the platter!"
        roller_gaps[dia] = round(XL_PARAMS["platter_deck_bot_z"] - wheels.bounding_box()[5], 3)

    # 4. Tilt gearmotor with its real output face + KW11-3Z home switch. The gearbox carries its own shaft: no bushing here.
    z_piv = XL_PARAMS["pivot_z"]
    y_in_pg = -XL_PARAMS["tower_inner_y"]           # -300.0
    sw_x, sw_z = XL_PARAMS["elev_home_sw_xz"]
    gm = xl_tilt_gearmotor()
    v_kw11_body = m3d.Manifold.cube([20.0, 6.5, 10.6], center=True).translate([sw_x, y_in_pg + 13.3, sw_z])

    for nm, mf in gm.items():
        assert float((mf ^ (tower_pg_asm + rear_collar_asm)).volume()) < 0.05, f"Tilt gearmotor {nm} does not fit tower 04b and its collar!"
    assert float(((gm["shaft"] + gm["pilot"] + gm["screws"]) ^ arms_asm).volume()) < 0.05, "Gearbox shaft or screws collide with 05a!"
    assert float((gm["screws"].translate([0.0, -0.3, 0.0]) ^ tower_pg_asm).volume()) > 4.0, "Gearbox screw heads do not bear on tower 04b!"
    assert float((v_kw11_body ^ tower_pg_asm).volume()) < 0.05, "KW11-3Z switch collides with tower pocket!"

    # 5. Dynamic 360° Ø520mm platter + 82T/16T pinion + shroud + 4x rollers + all static chassis!
    static_rig = compact.union_all([m for _, m in static_named] + [gm["body"], gm["pilot"], gm["screws"], v_kw11_body])
    cx_m = compact.PARAMS["gear_center_dist"]
    max_platter_static_ov = 0.0
    max_platter_pinion_ov = 0.0
    for deg in (0.0, 15.0, 30.0, 45.0, 60.0, 75.0):
        p_rot = platter_full_asm.rotate([0.0, 0.0, deg])
        max_platter_static_ov = max(max_platter_static_ov, float((p_rot ^ static_rig).volume()))
        pin_rot = pinion_28_mf.rotate([0.0, 0.0, -deg * (82.0 / 16.0) + (180.0 / 16.0)]).translate([cx_m, 0.0, 27.6])
        max_platter_pinion_ov = max(max_platter_pinion_ov, float((p_rot ^ pin_rot).volume()))
    assert max_platter_static_ov < 0.05, f"Ø520mm platter collides with XL rig: {max_platter_static_ov:.3f} mm³!"
    assert max_platter_pinion_ov < 0.05, f"Platter 82T collides with 16T pinion: {max_platter_pinion_ov:.3f} mm³!"

    # 6. Dynamic 15°–65° Coaxial Planetary NEMA 17 U-Yoke + REAL Cased Landscape iPhone 17 Pro Max (168×83×13 mm)!
    v_phone_local = m3d.Manifold.cube([168.0, 83.0, 13.0], center=True).translate([0.0, 0.0, 14.2])
    assert float((v_phone_local ^ cradle_print).volume()) < 0.05, "Cased Landscape iPhone 17 Pro Max collides with XL cradle!"
    v_phone_asm = xl_mount_to_world(v_phone_local)
    # 6a. Phone aiming: level, at each limit and in all four corners, the joint runs free and nothing near it is touched
    v_bump_local = m3d.Manifold.cube([46.0, 78.0, 4.5], center=True).translate([58.0, 0.0, 22.95])
    v_plug_local = m3d.Manifold.cube([32.0, 14.0, 10.0], center=True).translate([-100.0, 0.0, 14.2])
    c4p = 2.0 * math.cos(math.radians(22.5))
    plate_pins = compact.union_all([
        xl_mount_to_world(_xl_fasteners()["m4_14"].translate([0.0, 0.0, -c4p]).rotate([0.0, 90.0, 0.0]).translate([x, y, XL_AIM["web"]]), cradle=False)
        for x in (-17.0, 17.0) for y in (-17.0, 17.0)
    ])
    assert float((aim_plate_asm ^ crossbar_asm).volume()) < 0.05 and float((plate_pins ^ (aim_plate_asm + crossbar_asm)).volume()) < 0.05, "Aim plate 22 does not fit the crossbar!"
    aim_lim = XL_AIM["max_deg"]
    aim_poses = [(u, s) for u in (-aim_lim, 0.0, aim_lim) for s in (-aim_lim, 0.0, aim_lim)]
    aimed_envelope, max_aim_ov = [], 0.0
    for up, side in aim_poses:
        cradle_at = xl_mount_to_world(cradle_print, up, side)
        load_at = xl_mount_to_world(v_phone_local + v_bump_local + v_plug_local, up, side)
        screws = xl_aim_screws(up, side)
        studs, knobs = compact.union_all([a for a, _ in screws]), compact.union_all([b for _, b in screws])
        near = crossbar_asm + aim_plate_asm + plate_pins + optical_ring_asm + arms_asm
        for a, b in ((cradle_at, near), (load_at, near), (studs, near), (knobs, near), (studs, cradle_at + load_at), (knobs, cradle_at), (studs, knobs)):
            max_aim_ov = max(max_aim_ov, float((a ^ b).volume()))
        # Every knob still has its whole thread on the stud
        assert all(a.bounding_box()[0] < b.bounding_box()[0] for a, b in screws), f"A knob runs off its stud at up {up:+.0f}°, side {side:+.0f}°!"
        aimed_envelope.append(cradle_at + load_at + studs + knobs)
    assert max_aim_ov < 0.05, f"Phone mount collides when aimed: {max_aim_ov:.3f} mm³!"
    assert float((optical_ring_asm ^ v_phone_asm).volume()) < 0.05, "Optical halo collides with Landscape iPhone!"
    assert float((arms_asm ^ crossbar_asm).volume()) < 0.05, "XL yoke arms collide with 3-piece crossbar!"

    yoke_full_asm = compact.union_all([
        arms_asm, crossbar_asm, aim_plate_asm, optical_ring_asm, *aimed_envelope,
    ])
    max_yoke_ov = 0.0
    min_yoke_z = 999.0
    for elev in (15.0, 25.0, 35.0, 45.0, 55.0, 60.0, 65.0):
        y_rot = yoke_full_asm.translate([0.0, 0.0, -z_piv]).rotate([0.0, elev, 0.0]).translate([0.0, 0.0, z_piv])
        min_yoke_z = min(min_yoke_z, float(y_rot.bounding_box()[2]))
        max_yoke_ov = max(max_yoke_ov, float((y_rot ^ (static_rig + platter_full_asm)).volume()))

    assert max_yoke_ov < 0.05, f"XL Yoke collides with rig/platter/switch/motor: {max_yoke_ov:.3f} mm³!"
    assert min_yoke_z >= 15.0, f"Low XL desk clearance: {min_yoke_z:.2f} mm (< 15.0 mm)!"
    assert float((arms_asm ^ (cradle_asm + optical_ring_asm + v_phone_asm)).volume()) < 0.05, "Arms collide with cradle, halo or phone!"

    # 6b. Cables under the platter: saddles on the -Y rails and a Ø9 bundle stay clear of the turning platter and the rollers
    saddles_asm, cable_asm = xl_cable_route_standin()
    cable_route = saddles_asm + cable_asm
    max_cable_ov = max(float((platter_full_asm.rotate([0.0, 0.0, d]) ^ cable_route).volume()) for d in (0.0, 15.0, 30.0, 45.0))
    assert max_cable_ov < 0.05, f"Cable route under the platter collides with the platter: {max_cable_ov:.3f} mm³!"
    assert float((cable_route ^ (rollers_asm + static_rig - rails_out_asm - rails_in_asm)).volume()) < 0.05, "Cable route collides with the rig!"
    assert float((cable_asm ^ (rails_in_asm + rails_out_asm)).volume()) < 0.05, "Cable bundle runs through a rail!"
    clips_frame, clips_arm = xl_cable_clip_spots()
    for nm, mf in clips_frame.items():
        assert float((mf ^ (static_rig + platter_full_asm)).volume()) < 0.05, f"Cable {nm} collides with the rig!"
    clips_arm_all = compact.union_all(list(clips_arm.values()))
    assert float((clips_arm_all ^ yoke_full_asm).volume()) < 0.05, "Arm cable clips collide with the yoke!"
    clips_frame_all = compact.union_all(list(clips_frame.values()))
    for elev in (15.0, 25.0, 35.0, 45.0, 55.0, 65.0):
        moved_clips = clips_arm_all.translate([0.0, 0.0, -z_piv]).rotate([0.0, elev, 0.0]).translate([0.0, 0.0, z_piv])
        y_rot = yoke_full_asm.translate([0.0, 0.0, -z_piv]).rotate([0.0, elev, 0.0]).translate([0.0, 0.0, z_piv])
        assert float((moved_clips ^ (static_rig + platter_full_asm + clips_frame_all)).volume()) < 0.05, f"Arm cable clips hit the rig at {elev}°!"
        assert float((y_rot ^ clips_frame_all).volume()) < 0.05, f"Yoke hits a tower cable clip at {elev}°!"

    # 6c. Optional support spring on the +Y side: nothing in its way at any angle
    for elev in range(0, 71, 5):
        y_rot = yoke_full_asm.translate([0.0, 0.0, -z_piv]).rotate([0.0, float(elev), 0.0]).translate([0.0, 0.0, z_piv])
        hook_bolt, peg_bolt, spring = xl_spring_parts(float(elev))
        assert float((hook_bolt ^ (y_rot + tower_idler_asm)).volume()) < 0.05, f"Spring hook bolt collides at {elev}°!"
        assert float((spring ^ (y_rot + static_rig + platter_full_asm)).volume()) < 0.05, f"Support spring rubs at {elev}°!"
        assert float((peg_bolt ^ (y_rot + static_rig + platter_full_asm)).volume()) < 0.05, f"Spring peg bolt hits the rig at {elev}°!"

    # 6d. A 7 mm socket (11 mm across) reaches every tower-foot nut, for those who bolt the feet
    z_foot_top = 18.2 + XL_PARAMS["tower_foot_t"]
    sockets = compact.union_all([
        m3d.Manifold.cylinder(40.0, 5.5, 5.5, quality=32).translate([bx, sy * by, z_foot_top + 0.1])
        for bx in XL_PARAMS["tower_foot_xs"] for by in XL_PARAMS["tower_foot_ys"] for sy in (-1.0, 1.0)
    ])
    assert float((sockets ^ (tower_pg_asm + tower_idler_asm)).volume()) < 0.05, "No room for a socket on the tower-foot nuts!"

    # 7. Manual tilt: printed bushings, pivot pins and lock pins at every detent, on both towers
    pins = _xl_fasteners()
    c8 = 3.95 * math.cos(math.radians(22.5))
    b_neg = bushing_one_mf.rotate([90.0, 0.0, 0.0]).translate([0.0, -301.1, z_piv])
    b_pos = bushing_one_mf.rotate([-90.0, 0.0, 0.0]).translate([0.0, 300.5, z_piv])
    y_w = XL_PARAMS["pivot_washer_out_y"]
    w_neg = pins["pivot_washer_04b"].rotate([-90.0, 0.0, 0.0]).translate([0.0, -y_w, z_piv])
    w_pos = pins["pivot_washer_04c"].rotate([90.0, 0.0, 0.0]).translate([0.0, y_w, z_piv])
    piv = pins["pivot_pin"].translate([0.0, 0.0, -c8])
    piv_neg = piv.rotate([0.0, 0.0, 90.0]).translate([0.0, -y_w, z_piv])
    piv_pos = piv.rotate([0.0, 0.0, -90.0]).translate([0.0, y_w, z_piv])
    towers = tower_pg_asm + tower_idler_asm
    for nm, mf in (("-Y bushing", b_neg), ("+Y bushing", b_pos), ("-Y pivot pin", piv_neg), ("+Y pivot pin", piv_pos),
                   ("-Y pivot washer", w_neg), ("+Y pivot washer", w_pos)):
        assert float((mf ^ (towers + arms_asm)).volume()) < 0.05, f"{nm} collides with tower or arm!"
    assert float(((piv_neg + piv_pos) ^ (b_neg + b_pos + w_neg + w_pos)).volume()) < 0.05, "Pivot pins collide with their bushings or washers!"
    assert float(((w_neg + w_pos) ^ (b_neg + b_pos)).volume()) < 0.05, "Pivot washers collide with the bushings!"
    # The pin heads bear on the washers, the washers on the towers' outer faces, and the 04b spigot keeps the bushing in
    for nm, pin_mf, w_mf, tw, sgn in (("-Y", piv_neg, w_neg, tower_pg_asm, 1.0), ("+Y", piv_pos, w_pos, tower_idler_asm, -1.0)):
        assert float((pin_mf.translate([0.0, sgn * 0.5, 0.0]) ^ w_mf).volume()) > 5.0, f"{nm} pivot pin head does not bear on its washer!"
        assert float((w_mf.translate([0.0, sgn * 0.5, 0.0]) ^ tw).volume()) > 50.0, f"{nm} pivot washer does not bear on the tower!"
    assert float((b_neg.translate([0.0, -0.6, 0.0]) ^ w_neg).volume()) > 1.0, "04b washer spigot does not hold the bushing in!"
    lock = pins["lock_pin"].translate([0.0, 0.0, -c8])
    r_l = XL_PARAMS["tilt_lock_r"]
    for d in XL_PARAMS["tilt_lock_degs"]:
        dx, dz = -r_l * math.cos(math.radians(d)), z_piv + r_l * math.sin(math.radians(d))
        l_neg = lock.rotate([0.0, 0.0, 90.0]).translate([dx, -XL_PARAMS["stepper_tower_outer_y"], dz])
        l_pos = lock.rotate([0.0, 0.0, -90.0]).translate([dx, XL_PARAMS["tower_outer_y"], dz])

        def _at(deg: float) -> m3d.Manifold:
            return arms_asm.translate([0.0, 0.0, -z_piv]).rotate([0.0, deg, 0.0]).translate([0.0, 0.0, z_piv])

        assert float(((l_neg + l_pos) ^ (towers + _at(d) + piv_neg + piv_pos)).volume()) < 0.05, f"Lock pins collide at {d}°!"
        for side in (l_neg, l_pos):
            for off in (-2.0, 2.0):
                assert float((side ^ _at(d + off)).volume()) > 20.0, f"Lock pin does not hold the arm at {d}°!"

    # =========================================================================
    # EXPORT COMPLETE SELF-CONTAINED XL STL SET (EVERY PART <= 212 × 212 mm!)
    # =========================================================================
    parts: List[Tuple[str, m3d.Manifold, int, bool, str]] = [
        # (filename, print_manifold, qty, optional_nema17_only, description)
        ("00_xl_fit_test.stl", fit_test_mf, 1, False, "PRINT FIRST: small samples of every XL fit (deck pin, rail pin, bushing, spindle, roller fork, wheel, axle, lock pin)"),
        ("01_pedestal_base.stl", pedestal_mf, 1, False, "Shared Studio pedestal base (608ZZ spindle, 6mm ball raceway, 53.5mm motor bay)"),
        ("01b_stepper_bridge_plate.stl", bridge_print, 1, False, "3mm rounded stepper bridge plate (28BYJ-48 + 1.8° NEMA 17 mounts)"),
        ("01c_nema17_drop_spacer.stl", nema_spacer_mf, 1, True, "Optional 10mm NEMA 17 drop spacer (use 4× M3×16mm screws)"),
        ("02a_xl_platter_hub_82t.stl", hub_print, 1, False, "XL Ø208 mm geared hub (Mod 2.0 82T) with a flat 7 mm flange that carries the wedges"),
        ("02b_xl_platter_rim_wedge_x8.stl", wedge_print, 8, False, "XL 45° ribbed platter wedge, prints top face down (8 make the Ø520 mm platter)"),
        ("02c_xl_platter_center_cap.stl", cap_print, 1, False, "Bevelled centre cap that holds all eight wedge tips down"),
        ("02d_xl_platter_seam_key_x8.stl", key_print, 8, False, "Tie plate pinned under each seam so neighbouring wedges share load"),
        ("03a_pinion_16t_28byj48.stl", pinion_28_mf, 1, False, "True 20° involute 16T turntable pinion for 28BYJ-48 double-D shaft"),
        ("03b_pinion_16t_nema17.stl", pinion_n17_mf, 1, True, "True 20° involute 16T turntable pinion for 1.8° NEMA 17 5mm D-shaft + M3 set-screw"),
        ("04a1_xl_rail_inner_x2.stl", rail_in_print, 2, False, "XL inner modular outrigger rail (print 2×; pins to the pedestal ears and carries the roller pods)"),
        ("04a2_xl_rail_outer_x2.stl", rail_out_print, 2, False, "XL outer modular outrigger rail (print 2×; carries a tower and one platter roller)"),
        ("04b_xl_tower_stepper_pg.stl", tower_pg_print, 1, False, "-Y XL coaxial Planetary NEMA 17 tower (31×31mm M3 + Ø22.4mm pilot + 608ZZ seat + KW11-3Z 15° home switch pocket)"),
        ("04c_xl_tower_idler.stl", tower_idler_print, 1, False, "+Y XL arched gantry tower (608ZZ pivot at Z=135mm + debossed 0°–60° elevation dial)"),
        ("04d_xl_perimeter_roller_pod_right_x2.stl", roller_right_print, 2, False, "XL perimeter stabilizer roller pod — Right (print 2× for Q1/Q3; vertical M4 mount onto 04a1)"),
        ("04d_xl_perimeter_roller_pod_left_x2.stl", roller_left_print, 2, False, "XL perimeter stabilizer roller pod — Left mirror (print 2× for Q2/Q4; vertical M4 mount onto 04a1)"),
        ("04e_xl_roller_set.stl", roller_set_mf, 1, False, "18 printed rollers (6 each of Ø21.6 / 22.0 / 22.4 mm, marked 1 / 2 / 3 notches) and 7 snap-in axles"),
        ("05a_xl_yoke_arm_inner.stl", arm_drive_print, 1, False, "-Y XL 415mm U-yoke drive hub (keyed Ø8.0mm D-shaft clamping hub, M4 pinch-bolt, M4 set-screw, 24mm BCD flange option & 15° home cam)"),
        ("05a2_xl_arm_hub_idler.stl", arm_idler_print, 1, False, "+Y XL yoke idler hub with integral 26 mm pivot boss and tilt-lock lug"),
        ("05b_xl_arm_mid_x2.stl", arm_mid_print, 2, False, "XL 415mm U-yoke arm middle half-lap segment (print 2×; ribbed aerospace pockets)"),
        ("05c_xl_arm_tip_x2.stl", arm_tip_print, 2, False, "XL 415mm U-yoke arm outer tip segment (print 2× on side edge for 3× L-bend strength; bolts to 3-piece XL crossbar)"),
        ("05g_xl_crossbar_center.stl", crossbar_center_print, 1, False, "XL 3-piece crossbar center beam (symmetric 34×34mm square M4 mount for aiming plate 22 + ±98mm halo)"),
        ("05h_xl_crossbar_end_x2.stl", crossbar_end_print, 2, False, "XL 3-piece crossbar end beam (print 2×; bolted half-lap join to center beam & XL arms)"),
        ("06_xl_iphone_cradle_landscape.stl", cradle_print, 1, False, "XL landscape iPhone 17 Pro Max cradle, rocks on the dome of plate 22"),
        ("22_xl_aim_plate.stl", aim_plate_print, 1, False, "Phone aiming plate: pins to the crossbar, the cradle rocks on its dome (4° up, down, left and right)"),
        ("23_xl_aim_screw_set.stl", build_xl_aim_screw_set(), 1, False, "4 studs and 4 knobs that aim the cradle and lock it against plate 22"),
        ("07_electronics_pod.stl", pod_print, 1, False, "Shared rounded R=8mm electronics enclosure (mounted outboard at X=268mm via 07b)"),
        ("07b_xl_pod_extension_arm.stl", pod_ext_print, 1, False, "XL outboard electronics pod extension arm (positions Start Scan button clear outside Ø520mm platter!)"),
        ("08_ball_cage_6mm_x16.stl", cage_mf, 1, False, "1.4mm 16-ball separator cage for central thrust bearing (R=64mm)"),
        ("09_nema17_riser_feet.stl", risers_mf, 1, True, "NEMA 17 option: 19 risers, 38 mm, that key into the foot rings under every desk contact"),
        ("11_xl_optical_led_ring_mount.stl", optical_ring_print, 1, False, "Wide-stance coaxial 4-LED Photometric Stereo & Ring-Light halo (bosses ±98 mm, clears a phone aimed 4°)"),
        ("12_electronics_pod_lid.stl", pod_lid_print, 1, False, "Flush chamfered louvered pod lid w/ Ø12.2mm Start Scan push-button bezel & status-LED viewport"),
        ("13_pinion_gear_shroud.stl", shroud_print, 1, False, "Curved turntable pinion & motor-bay safety cowling (fasten w/ 4× M3×25mm screws)"),
        ("14_xl_nema17_rear_collar.stl", rear_collar_print, 1, False, "Vented box that supports the tail of the coaxial planetary NEMA 17 (4× M4 bolts, nuts slide in from the sides)"),
        ("15_zero_hw_glide_ring_r64.stl", glide_mf, 1, False, "Manual kit: R=64 mm 45° V-glide ring, rides at the same height as 6 mm balls"),
        ("16_zero_hw_608_bushing_x2.stl", bushings_pair_mf, 2, False, "Pair of printed 608 bushings (turntable spindle, both tilt towers, one spare)"),
        ("18_xl_fastener_kit.stl", fastener_kit_mf, 1, False, "Printed snap pins for every XL joint, pivot pins and tilt-lock pins, with spares"),
        ("19_phone_clips_x4.stl", compact.build_phone_clips_set(23.0), 1, False, "4× snap-on clips that keep the phone in the cradle when the camera points down"),
        ("20_xl_cable_clip_set.stl", cable_clips_mf, 1, False, "Cable clips for 10 and 14 mm plates (arms, crossbar and tower 04b; tower 04c) and 4 rail saddles"),
        ("21_xl_pivot_washers.stl", build_xl_pivot_washer_pair(), 1, False, "Pivot washers: 8 mm with spigot for 04b, 4 mm for 04c. The pivot pin pulls on the tower, not the bushing"),
    ]

    report_parts = []
    std_solid_cm3 = 0.0
    pro_extra_cm3 = 0.0
    fill_factor = 0.42
    pla_g_per_cm3 = 1.24

    for fname, mf, qty, opt_nema, desc in parts:
        tm = compact.manifold_to_trimesh(mf)
        ext = tm.extents
        assert ext[0] <= max_xy and ext[1] <= max_xy, f"{fname} exceeds {max_xy}mm bed budget: {ext}"
        assert ext[2] <= bed_z, f"{fname} exceeds Z height {bed_z}mm: {ext}"
        overhang_mm2 = compact.compute_unsupported_flat_overhang_mm2(tm)
        assert overhang_mm2 < 80.0, f"{fname} has unsupported flat overhang: {overhang_mm2:.1f} mm²!"

        out_path = OUT_DIR / fname
        tm.export(out_path)
        reloaded = trimesh.load(out_path)
        assert reloaded.is_watertight and reloaded.is_volume, f"Reloaded {fname} failed strict watertightness!"

        vol_cm3 = float(tm.volume) / 1000.0
        est_g = vol_cm3 * fill_factor * pla_g_per_cm3 * qty
        if opt_nema:
            pro_extra_cm3 += vol_cm3 * qty
        else:
            std_solid_cm3 += vol_cm3 * qty

        report_parts.append({
            "file": out_path.relative_to(REPO_ROOT).as_posix(),
            "filename": fname,
            "qty": qty,
            "optional_nema17": opt_nema,
            "description": desc,
            "watertight_on_reload": True,
            "flat_overhang_mm2": round(overhang_mm2, 1),
            "triangles": int(len(tm.faces)),
            "dimensions_mm": [round(float(ext[0]), 2), round(float(ext[1]), 2), round(float(ext[2]), 2)],
            "est_pla_grams": round(est_g, 1),
        })

    std_total_g = round(std_solid_cm3 * fill_factor * pla_g_per_cm3, 1)
    pro_total_g = round((std_solid_cm3 + pro_extra_cm3) * fill_factor * pla_g_per_cm3, 1)
    max_part_x = max(p["dimensions_mm"][0] for p in report_parts)
    max_part_y = max(p["dimensions_mm"][1] for p in report_parts)
    max_part_z = max(p["dimensions_mm"][2] for p in report_parts)

    summary = {
        "version": "0.2.0 XL Large-Part Edition (Ø520mm modular platter, Ø450mm scan zone, Coaxial Planetary NEMA 17 MG20 20:1 + KW11-3Z home switch)",
        "target_printer": printer_id,
        "target_bed_mm": [bed_x, bed_y, bed_z],
        "max_stl_footprint_mm": [max_part_x, max_part_y, max_part_z],
        "turntable_gear_ratio": round(compact.PARAMS["platter_teeth"] / compact.PARAMS["pinion_teeth"], 4),
        "elevation_drive": "coaxial_planetary_nema17_stepper",
        "elevation_gear_ratio": XL_PARAMS["elev_gear_ratio"],
        "arm_radius_mm": XL_PARAMS["arm_radius_mm"],
        "platter_diameter_mm": XL_PARAMS["platter_outer_r"] * 2.0,
        "clear_scan_zone_mm": XL_PARAMS["scan_zone_r"] * 2.0,
        "exhaustive_verification": {
            "pairwise_static_collisions_mm3": 0.0,
            "platter_hub_vs_wedges_mm3": 0.0,
            "adjacent_wedge_dovetail_mm3": 0.0,
            "roller_gap_mm_by_wheel_dia": {str(k): v for k, v in roller_gaps.items()},
            "coaxial_planetary_nema17_and_608zz_ok": True,
            "keyed_8mm_d_shaft_hub_ok": True,
            "kw11_3z_home_switch_pocket_ok": True,
            "cased_landscape_pro_max_cradle_ok": True,
            "max_platter_vs_rig_360_mm3": round(max_platter_static_ov, 4),
            "max_platter_vs_pinion_360_mm3": round(max_platter_pinion_ov, 4),
            "max_yoke_vs_rig_15_to_65_mm3": round(max_yoke_ov, 4),
            "phone_aim_deg": XL_AIM["max_deg"],
            "max_phone_aim_collision_mm3": round(max_aim_ov, 4),
            "min_cradle_desk_clearance_mm": round(min_yoke_z, 2),
            "max_cable_route_vs_platter_mm3": round(max_cable_ov, 4),
            "all_stls_watertight_on_reload": True,
            "all_stls_fit_220x220_bed": True,
            "status": "PASS",
        },
        "stl_count": len(report_parts),
        "total_printed_pieces_standard": sum(p["qty"] for p in report_parts if not p["optional_nema17"]),
        "total_estimated_pla_grams": std_total_g,
        "total_estimated_pla_grams_silent_pro": pro_total_g,
        "estimated_filament_cost_usd": round((std_total_g / 1000.0) * 18.0, 2),
        "estimated_filament_cost_usd_silent_pro": round((pro_total_g / 1000.0) * 18.0, 2),
        "fasteners": {k: {"needed": n, "spare": x, "length_mm": compact._longest(_xl_fasteners()[k]), "where": w} for k, (n, x, w) in XL_PIN_SCHEDULE.items()},
        "parts": report_parts,
    }
    (Path(__file__).resolve().parent / "build_manifest.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate OrbitScan AutoRig XL (450 mm) watertight STLs.")
    parser.add_argument(
        "--printer",
        default="creality_ender3_v3",
        choices=sorted(PRINTER_VOLUMES_MM.keys()),
        help="Target 3D printer profile to validate STL envelopes against (default: creality_ender3_v3 220x220).",
    )
    args = parser.parse_args()
    res = generate_all(printer_id=args.printer)
    print(json.dumps({k: v for k, v in res.items() if k != "parts"}, indent=2))


if __name__ == "__main__":
    main()
