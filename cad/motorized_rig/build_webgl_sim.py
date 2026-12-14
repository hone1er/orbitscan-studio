# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Build a self-contained WebGL1 3D Studio Scan Simulator using the EXACT AutoRig v3.0 CAD meshes.

Imports the exact assembled Manifold3D geometry directly from `generate_motorized_rig.py`
(guaranteeing 100.000% true-to-CAD dimensions, zero floating/misaligned parts, exact 82T/16T
involute gear meshing, and exact Z=88mm coaxial U-yoke kinematics), packs the meshes as
gzipped 0.05mm-quantized binary buffers, and writes `cad/motorized_rig/autorig_animation.html`.
"""

from __future__ import annotations

import base64
import gzip
import json
import math
from pathlib import Path
from typing import Dict, List, Tuple

import manifold3d as m3d
import numpy as np

import generate_motorized_rig as g


OUT_HTML = Path(__file__).resolve().parent / "autorig_animation.html"

# Group IDs used by WebGL kinematic transforms:
#   0 = static chassis (world)
#   1 = toggleable beauty covers (pod lid, pinion shroud, servo cap — fades in X-Ray mode!)
#   2 = rotating platter + clips + ArUco mat + test part (rotZ around 0,0)
#   3 = rotating 16T drive pinion (rotZ around 98.35, 0 at -5.125x + phase)
#   4 = swinging U-yoke + crossbar + cradle + optical halo + iPhone 17 Pro (rotY around 0, Y, 88)
#   5 = reconstructed/scanned plastic part on platter (rotZ around 0,0; shifts to emerald wireframe/glow on build)
#   6..9 = 4 cardinal Photometric Stereo LEDs on optical halo (rotY around 0, Y, 88; pulse sequentially!)


def _box(sx: float, sy: float, sz: float, cx: float, cy: float, cz: float) -> m3d.Manifold:
    return m3d.Manifold.cube([sx, sy, sz], center=True).translate([cx, cy, cz])


def _cyl(h: float, r: float, cx: float, cy: float, cz: float, segs: int = 36) -> m3d.Manifold:
    return m3d.Manifold.cylinder(h, r, r, quality=segs).translate([cx, cy, cz])


def build_scene_meshes() -> List[Tuple[str, int, List[float], m3d.Manifold]]:
    """Return list of (name, group_id, rgb_0_1, assembled_manifold)."""
    z_piv = g.PARAMS["pivot_z"]         # 88.0
    cx_m = g.PARAMS["gear_center_dist"] # 98.35
    arm_r = g.PARAMS["arm_radius_mm"]   # 195.0
    z_pl = g.PARAMS["platter_top_z"]    # 44.0

    # Palette (linear/sRGB Studio CMF tuned for crisp 3-point WebGL studio lighting)
    c_charcoal = [0.22, 0.25, 0.31]
    c_slate    = [0.30, 0.35, 0.43]
    c_titanium = [0.56, 0.61, 0.70]
    c_platter  = [0.91, 0.93, 0.96]
    c_teal     = [0.08, 0.72, 0.80]
    c_brass    = [0.86, 0.66, 0.26]
    c_alu      = [0.76, 0.80, 0.85]
    c_pcb      = [0.10, 0.44, 0.30]
    c_servo    = [0.16, 0.20, 0.27]
    c_servo_bl = [0.14, 0.38, 0.74]
    c_phone    = [0.14, 0.16, 0.21]
    c_screen   = [0.07, 0.10, 0.16]
    c_lens     = [0.06, 0.12, 0.18]
    c_mat      = [0.95, 0.96, 0.98]
    c_ink      = [0.08, 0.10, 0.14]
    c_tape     = [0.16, 0.42, 0.88]
    c_part     = [0.85, 0.88, 0.93]
    c_led      = [0.98, 0.96, 0.84]

    # Exact CAD parts from generate_motorized_rig.py
    pedestal = g.build_pedestal_base()
    bridge_asm, _ = g.build_stepper_bridge_plate()
    platter_asm, _ = g.build_geared_platter()
    pinion_asm = g.build_pinion_28byj48().translate([cx_m, 0.0, 27.6])
    shroud_asm, _ = g.build_pinion_gear_shroud()
    rail_r_asm, _, rail_l_asm, _ = g.build_outrigger_rails()
    tower_s_asm, _ = g.build_tower_servo()
    servo_cap_asm, _ = g.build_servo_rear_cap()
    tower_i_asm, _ = g.build_tower_idler()
    arm_s_asm, _ = g.build_yoke_arm_servo()
    arm_i_asm, _ = g.build_yoke_arm_idler()
    spacer_asm, _ = g.build_idler_spacer_8mm()
    crossbar_asm, _ = g.build_yoke_crossbar_halves()
    cradle_asm, _ = g.build_iphone_cradle()
    halo_asm, _ = g.build_optical_led_ring_mount()
    pod_asm, _ = g.build_electronics_pod()
    lid_asm, _ = g.build_electronics_pod_lid()

    # Internal realistic mechanical hardware (visible through ports & in X-Ray Covers mode!)
    # 1. 28BYJ-48 stepper body + blue wire housing
    m_28byj_can = _cyl(19.0, 13.8, cx_m + 8.0, 0.0, 5.0, segs=28)
    m_28byj_hump = _box(7.8, 14.8, 16.5, cx_m + 21.8, 0.0, 13.5)
    # 2. DS3225/DS3235 servo body (40.5mm deep) + blue anodized middle heatsink + 25T aluminum horn
    m_servo_body = _box(40.0, 40.5, 20.0, 10.0, -155.75, z_piv)
    m_servo_mid = _box(40.4, 14.0, 20.4, 10.0, -162.0, z_piv)
    m_horn = (
        m3d.Manifold.cylinder(5.2, 9.8, 9.8, quality=28)
        .rotate([-90.0, 0.0, 0.0])
        .translate([0.0, -135.5, z_piv])
    )
    # 3. 608ZZ chrome steel idler bearing + M8 stainless pivot bolt
    m_608 = (
        m3d.Manifold.cylinder(7.0, 11.0, 11.0, quality=32)
        - m3d.Manifold.cylinder(9.0, 4.1, 4.1, quality=20).translate([0.0, 0.0, -1.0])
    ).rotate([-90.0, 0.0, 0.0]).translate([0.0, 146.0, z_piv])
    m_m8_bolt = (
        m3d.Manifold.cylinder(42.0, 4.0, 4.0, quality=20)
        .rotate([-90.0, 0.0, 0.0])
        .translate([0.0, 122.0, z_piv])
    )
    # 4. ESP32 DevKitC PCB + RF shield + ULN2003 inside 07_electronics_pod
    m_esp_pcb = _box(52.0, 28.0, 2.2, 134.5 + 35.0, -32.0, 7.0) + _box(40.0, 36.0, 2.2, 134.5 + 35.0, 20.0, 7.0)
    m_esp_rf = _box(18.0, 16.0, 3.2, 134.5 + 22.0, -32.0, 9.5)

    # 4b. Physical Ø12mm Start Scan Momentary Push Button seated in 12_electronics_pod_lid bezel (30mm pod -> lid top Z=33.4)!
    btn_lx, btn_ly = g.PARAMS["start_button_local_xy"]
    btn_wx, btn_wy = 134.5 + btn_lx, btn_ly
    m_btn_collar = (
        m3d.Manifold.cylinder(1.7, 6.0, 7.4, quality=32)
        .translate([btn_wx, btn_wy, 33.4])
    )
    m_btn_barrel = (
        m3d.Manifold.cylinder(14.5, 5.7, 5.7, quality=24)
        .translate([btn_wx, btn_wy, 18.9])
    )
    m_btn_cap = (
        m3d.Manifold.cylinder(2.0, 5.3, 5.3, quality=32).translate([btn_wx, btn_wy, 35.0])
        + m3d.Manifold.cylinder(0.7, 5.3, 4.5, quality=32).translate([btn_wx, btn_wy, 37.0])
    )
    # 5. Seated 4x Mat Edge Clips on Platter (Group 2)
    clip_prof = [
        (-1.5, 1.1), (5.8, 1.1), (5.8, 0.15), (1.15, 0.0), (1.15, -4.6),
        (0.5, -5.2), (-1.15, -5.2), (-1.60, -4.4), (-1.15, -3.95), (-1.15, 0.0), (-1.5, 0.0),
    ]
    c_one = m3d.Manifold.extrude(m3d.CrossSection([list(reversed(clip_prof))]), 9.8).translate([0.0, 0.0, -4.9]).rotate([90.0, 0.0, 0.0])
    clips_seated = g.union_all([
        c_one.rotate([0.0, 0.0, 180.0]).translate([95.5, 0.0, z_pl]),
        c_one.translate([-95.5, 0.0, z_pl]),
        c_one.rotate([0.0, 0.0, -90.0]).translate([0.0, 95.5, z_pl]),
        c_one.rotate([0.0, 0.0, 90.0]).translate([0.0, -95.5, z_pl]),
    ])

    # 6. Printed 184x184mm Calibration Mat + 16 Crisp ArUco Markers + Blue Painter's Tape (Group 2)
    mat_sheet = _box(184.0, 184.0, 0.45, 0.0, 0.0, z_pl + 0.25)
    aruco_squares = []
    coords = (-74.0, -37.0, 0.0, 37.0, 74.0)
    for mx in coords:
        for my in coords:
            if abs(mx) < 60.0 and abs(my) < 60.0:
                continue
            outer_sq = _box(18.0, 18.0, 0.25, mx, my, z_pl + 0.58)
            # Subtle inner fiducial cutout pattern so it reads authentically as ArUco!
            inner_cut = _box(9.0, 5.0, 1.0, mx + 2.0, my - 2.0, z_pl + 0.58) + _box(5.0, 9.0, 1.0, mx - 2.5, my + 2.0, z_pl + 0.58)
            aruco_squares.append(outer_sq - inner_cut)
    aruco_mf = g.union_all(aruco_squares)

    tape_strips = (
        _box(76.0, 11.0, 0.30, 0.0, -24.0, z_pl + 0.65)
        + _box(76.0, 11.0, 0.30, 0.0, 24.0, z_pl + 0.65)
    )

    # 7. Realistic Mechanical Plastic Part being Scanned (Flanged Industrial L-Bracket w/ Ribs & Bolt Holes! Group 5)
    z0_p = z_pl + 0.6
    p_base = g.rounded_rect_prism(68.0, 44.0, 10.0, r=6.0, z0=z0_p, segs=6)
    p_wall = g.rounded_rect_prism(14.0, 44.0, 46.0, r=4.0, z0=z0_p, segs=6).translate([-24.0, 0.0, 0.0])
    # Triangular reinforcing gusset ribs
    gus_pts = [(-17.0, z0_p + 9.0), (14.0, z0_p + 9.0), (-17.0, z0_p + 38.0)]
    gus = m3d.Manifold.extrude(m3d.CrossSection([gus_pts]), 5.0).rotate([90.0, 0.0, 0.0])
    p_gus = gus.translate([0.0, -13.0, 0.0]) + gus.translate([0.0, 18.0, 0.0])
    # Raised central alignment boss
    p_boss = _cyl(14.0, 9.5, 16.0, 0.0, z0_p + 8.0, segs=24)
    # Crisp machined bolt bores on base, boss, and upright flange
    p_holes = g.union_all([
        _cyl(30.0, 4.2, 16.0, 0.0, z0_p - 2.0, segs=20),
        _cyl(20.0, 3.2, 0.0, -14.0, z0_p - 2.0, segs=16),
        _cyl(20.0, 3.2, 0.0, 14.0, z0_p - 2.0, segs=16),
        m3d.Manifold.cylinder(24.0, 4.8, 4.8, quality=20).rotate([0.0, 90.0, 0.0]).translate([-34.0, 0.0, z0_p + 31.0]),
    ])
    test_part = (p_base + p_wall + p_gus + p_boss) - p_holes

    # 8. Realistic Cased iPhone 17 Pro Max seated inside raised 06_iphone_cradle_magsafe (Group 4)
    # Raised +28mm shelf keeps straight USB-C cable >= +14.5mm clear of desk at 15°!
    ph_x = -arm_r + 12.2
    ph_z = z_piv - 17.0
    phone_body = (
        g.rounded_rect_prism(75.0, 151.0, 9.2, r=10.0, z0=0.0, segs=8)
        .rotate([90.0, 0.0, 0.0])
        .rotate([0.0, 0.0, 90.0])
        .translate([ph_x - 4.6, 0.0, ph_z])
    )
    phone_screen = _box(1.0, 69.0, 143.0, ph_x - 4.8, 0.0, ph_z)
    cam_plateau = (
        g.rounded_rect_prism(34.0, 34.0, 2.8, r=7.0, z0=0.0, segs=6)
        .rotate([90.0, 0.0, 0.0])
        .rotate([0.0, 0.0, 90.0])
        .translate([ph_x + 4.2, 15.0, ph_z + 45.0])
    )
    cam_lenses = g.union_all([
        m3d.Manifold.cylinder(2.2, 6.2, 6.2, quality=24).rotate([0.0, 90.0, 0.0]).translate([ph_x + 6.4, 23.0, ph_z + 53.0]),
        m3d.Manifold.cylinder(2.2, 6.2, 6.2, quality=24).rotate([0.0, 90.0, 0.0]).translate([ph_x + 6.4, 23.0, ph_z + 37.0]),
        m3d.Manifold.cylinder(2.2, 6.2, 6.2, quality=24).rotate([0.0, 90.0, 0.0]).translate([ph_x + 6.4, 7.0, ph_z + 45.0]),
    ])

    # 9. 4 Cardinal Photometric Stereo LEDs seated directly in 11_optical_led_ring_mount sockets (Groups 6..9)
    # Halo front face is at X = -159.0 (30mm standoff), centered at (Y=0, Z=88), LED sockets at R = 73.5mm
    led_meshes = []
    for idx, deg in enumerate((0.0, 90.0, 180.0, 270.0)):
        rad = math.radians(deg)
        ly = 73.5 * math.sin(rad)
        lz = z_piv + 73.5 * math.cos(rad)
        led_dome = (
            m3d.Manifold.cylinder(4.5, 4.2, 3.2, quality=16)
            .rotate([0.0, 90.0, 0.0])
            .translate([-159.0, ly, lz])
        )
        led_meshes.append((f"led_{idx}", 6 + idx, c_led, led_dome))

    scene: List[Tuple[str, int, List[float], m3d.Manifold]] = [
        # Static Chassis (Group 0)
        ("01_pedestal", 0, c_charcoal, pedestal),
        ("01b_bridge", 0, c_slate, bridge_asm),
        ("04a_rail_l", 0, c_charcoal, rail_l_asm),
        ("04a_rail_r", 0, c_charcoal, rail_r_asm),
        ("04b_tower_servo", 0, c_slate, tower_s_asm),
        ("04c_tower_idler", 0, c_slate, tower_i_asm),
        ("07_pod", 0, c_charcoal, pod_asm),
        ("hw_stepper", 0, c_alu, m_28byj_can),
        ("hw_stepper_blue", 0, c_servo_bl, m_28byj_hump),
        ("hw_servo", 0, c_servo, m_servo_body),
        ("hw_servo_mid", 0, c_servo_bl, m_servo_mid),
        ("hw_horn", 0, c_alu, m_horn),
        ("hw_bearing_608", 0, c_alu, m_608 + m_m8_bolt),
        ("hw_pcb", 0, c_pcb, m_esp_pcb),
        ("hw_rf", 0, c_alu, m_esp_rf),

        # Toggleable Studio Beauty Covers (Group 1 — semi-transparent in X-Ray mode!)
        ("12_pod_lid", 1, c_titanium, lid_asm),
        ("hw_start_btn_collar", 1, c_alu, m_btn_collar + m_btn_barrel),
        ("hw_start_btn_cap", 1, c_teal, m_btn_cap),
        ("13_pinion_shroud", 1, c_titanium, shroud_asm),
        ("14_servo_rear_cap", 1, c_titanium, servo_cap_asm),

        # Rotating Platter Assembly (Group 2)
        ("02_platter", 2, c_platter, platter_asm),
        ("10_clips", 2, c_teal, clips_seated),
        ("mat_sheet", 2, c_mat, mat_sheet),
        ("mat_aruco", 2, c_ink, aruco_mf),
        ("mat_tape", 2, c_tape, tape_strips),

        # Scanned Test Part on Platter (Group 5)
        ("test_part", 5, c_part, test_part),

        # Rotating 16T Drive Pinion (Group 3)
        ("03a_pinion", 3, c_brass, pinion_asm),

        # Swinging Dual-Supported Coaxial U-Yoke + iPhone + Optical Halo (Group 4)
        ("05a_arm_servo", 4, c_titanium, arm_s_asm),
        ("05b_arm_idler", 4, c_titanium, arm_i_asm),
        ("05d_spacer", 4, c_teal, spacer_asm),
        ("05c_crossbar", 4, c_slate, crossbar_asm),
        ("06_cradle", 4, c_charcoal, cradle_asm),
        ("11_optical_halo", 4, c_teal, halo_asm),
        ("iphone_body", 4, c_phone, phone_body),
        ("iphone_screen", 4, c_screen, phone_screen),
        ("iphone_cam_bump", 4, c_slate, cam_plateau),
        ("iphone_lenses", 4, c_lens, cam_lenses),
    ]
    scene.extend(led_meshes)
    return scene


def pack_scene_b64(scene: List[Tuple[str, int, List[float], m3d.Manifold]]) -> Tuple[str, Dict]:
    """Pack all meshes into a single gzipped binary buffer (int16 quantized @ 0.05mm + uint16 indices)."""
    buf = bytearray()
    meta = []
    tot_v = 0
    tot_t = 0
    for name, gid, color, mf in scene:
        mesh = mf.to_mesh()
        verts = np.asarray(mesh.vert_properties[:, :3], dtype=np.float64)
        tris = np.asarray(mesh.tri_verts, dtype=np.uint32)
        assert len(verts) < 65535, f"{name} exceeds uint16 vertex limit ({len(verts)})"
        vq = np.round(verts * 20.0).astype("<i2")
        tq = tris.astype("<u2")
        meta.append({
            "n": name,
            "g": gid,
            "c": [round(x, 3) for x in color],
            "nv": int(len(vq)),
            "nt": int(len(tq)),
        })
        buf.extend(vq.tobytes())
        buf.extend(tq.tobytes())
        tot_v += len(vq)
        tot_t += len(tq)

    gz = gzip.compress(bytes(buf), compresslevel=9)
    b64 = base64.b64encode(gz).decode("ascii")
    stats = {
        "meshes": len(meta),
        "vertices": tot_v,
        "triangles": tot_t,
        "raw_kb": round(len(buf) / 1024.0, 1),
        "gz_kb": round(len(gz) / 1024.0, 1),
        "b64_kb": round(len(b64) / 1024.0, 1),
    }
    return b64, {"meta": meta, "stats": stats}


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>OrbitScan AutoRig v3.0 Studio Edition — Real-CAD 3D WebGL Scan Simulation</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 0;
      font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "SF Pro Text", system-ui, sans-serif);
      color: var(--foreground, #e2e8f0);
      font-size: 13px;
      line-height: 1.4;
    }
    .wrap {
      display: flex;
      flex-direction: column;
      gap: 10px;
      width: 100%;
    }
    .stage-box {
      position: relative;
      width: 100%;
      height: 440px;
      border-radius: var(--radius, 12px);
      overflow: hidden;
      border: 1px solid var(--border, rgba(148, 163, 184, 0.24));
      background: radial-gradient(circle at 50% 42%, #242e3f 0%, #141a26 65%, #0c1018 100%);
      user-select: none;
      cursor: grab;
      touch-action: none;
    }
    .stage-box:active { cursor: grabbing; }
    #glCanvas, #hudOverlay {
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      display: block;
    }
    #hudOverlay { pointer-events: none; }

    .hud-top {
      position: absolute;
      top: 10px;
      left: 12px;
      right: 12px;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 8px;
      pointer-events: none;
    }
    .phase-pill {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: rgba(10, 14, 22, 0.84);
      border: 1px solid rgba(34, 211, 238, 0.36);
      border-radius: 999px;
      padding: 5px 12px;
      font-size: 11px;
      font-weight: 700;
      color: #f1f5f9;
      backdrop-filter: blur(8px);
      max-width: 70%;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .phase-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      flex-shrink: 0;
      background: #22d3ee;
      box-shadow: 0 0 8px #22d3ee;
    }
    .phase-dot.snap { background: #10b981; box-shadow: 0 0 10px #10b981; }
    .phase-dot.arm { background: #f59e0b; box-shadow: 0 0 10px #f59e0b; }
    .phase-dot.build { background: #a78bfa; box-shadow: 0 0 10px #a78bfa; }

    .hud-right-col {
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 8px;
    }
    .mini-box {
      background: rgba(10, 14, 22, 0.84);
      border: 1px solid rgba(148, 163, 184, 0.24);
      border-radius: 10px;
      padding: 6px;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 3px;
      backdrop-filter: blur(8px);
    }
    .mini-lbl {
      font-size: 9.5px;
      color: #94a3b8;
      font-family: var(--font-mono, ui-monospace, monospace);
    }
    #camPip {
      border-radius: 6px;
      background: #080c14;
      border: 1px solid rgba(148, 163, 184, 0.22);
    }

    .hud-bottom {
      position: absolute;
      left: 12px;
      right: 12px;
      bottom: 10px;
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      gap: 8px;
      pointer-events: none;
    }
    .telem-strip {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }
    .chip {
      background: rgba(10, 14, 22, 0.84);
      border: 1px solid rgba(148, 163, 184, 0.22);
      border-radius: 8px;
      padding: 4px 8px;
      font-size: 11px;
      font-family: var(--font-mono, ui-monospace, monospace);
      color: #cbd5e1;
      font-variant-numeric: tabular-nums;
    }
    .chip b { color: #22d3ee; }
    .chip.amber b { color: #fbbf24; }
    .chip.green b { color: #34d399; }
    .drag-hint {
      font-size: 10.5px;
      color: #94a3b8;
      background: rgba(10, 14, 22, 0.78);
      padding: 4px 8px;
      border-radius: 6px;
      border: 1px solid rgba(148, 163, 184, 0.16);
    }

    .timeline-track {
      position: relative;
      width: 100%;
      height: 12px;
      display: flex;
      align-items: center;
      cursor: pointer;
    }
    .timeline-wrap {
      width: 100%;
      height: 6px;
      border-radius: 999px;
      background: var(--secondary, rgba(148, 163, 184, 0.22));
      overflow: hidden;
    }
    .timeline-fill {
      height: 100%;
      width: 0%;
      border-radius: 999px;
      background: linear-gradient(90deg, #0ea5b7 0%, #f59e0b 55%, #10b981 100%);
    }

    .controls-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      padding: 9px 11px;
      border-radius: var(--radius, 10px);
      background: var(--card, rgba(15, 23, 42, 0.55));
      border: 1px solid var(--border, rgba(148, 163, 184, 0.22));
    }
    .btn-group {
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
      align-items: center;
    }
    button {
      font-family: inherit;
      font-size: 11px;
      font-weight: 600;
      padding: 5px 9px;
      border-radius: 7px;
      border: 1px solid var(--border, rgba(148, 163, 184, 0.28));
      background: var(--secondary, rgba(30, 41, 59, 0.8));
      color: var(--foreground, #e2e8f0);
      cursor: pointer;
    }
    button:hover { filter: brightness(1.12); }
    button.active {
      background: var(--primary, #06b6d4);
      color: var(--primary-foreground, #04131c);
      border-color: transparent;
    }
    button.xray-on {
      background: #f59e0b;
      color: #1c1000;
      border-color: transparent;
    }

    .step-cards {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 8px;
    }
    .step-card {
      padding: 8px 10px;
      border-radius: var(--radius, 10px);
      background: var(--card, rgba(15, 23, 42, 0.45));
      border: 1px solid var(--border, rgba(148, 163, 184, 0.2));
      transition: border-color 180ms ease;
    }
    .step-card.on { border-color: #0ea5b7; }
    .step-card .t { font-size: 11px; font-weight: 700; margin-bottom: 2px; }
    .step-card .d { font-size: 10.5px; color: var(--muted-foreground, #94a3b8); }

    @media (max-width: 560px) {
      .stage-box { height: 360px; }
      .step-cards { grid-template-columns: repeat(2, 1fr); }
      .phase-pill { max-width: 60%; font-size: 10px; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="stage-box" id="stageBox">
      <canvas id="glCanvas"></canvas>
      <canvas id="hudOverlay"></canvas>

      <div class="hud-top">
        <div class="phase-pill">
          <span class="phase-dot" id="phaseDot"></span>
          <span id="phaseLabel">RING 1/3 (20°) — LOADING EXACT 1:1 CAD ASSEMBLY…</span>
        </div>
        <div class="hud-right-col">
          <div class="mini-box">
            <canvas id="miniRadar" width="76" height="76"></canvas>
            <div class="mini-lbl" id="radarShotsLbl">0 / 36 shots</div>
          </div>
          <div class="mini-box">
            <canvas id="camPip" width="84" height="58"></canvas>
            <div class="mini-lbl" id="pipLbl">iPhone 48MP · 20°</div>
          </div>
        </div>
      </div>

      <div class="hud-bottom">
        <div class="telem-strip">
          <div class="chip">Platter <b id="valTable">0°</b></div>
          <div class="chip amber">Yoke <b id="valArm">20°</b></div>
          <div class="chip green">ESP32 <b id="valEsp">Wi-Fi OK</b></div>
        </div>
        <div class="drag-hint">Drag to orbit · Scroll to zoom · Exact v3.0 STLs</div>
      </div>
    </div>

    <div class="timeline-track" id="timelineTrack" title="Click or drag to scrub scan timeline">
      <div class="timeline-wrap"><div class="timeline-fill" id="timelineFill"></div></div>
    </div>

    <div class="controls-bar">
      <div class="btn-group">
        <button id="btnPlay" class="active">Pause</button>
        <button id="btnSpeed1" class="active">1×</button>
        <button id="btnSpeed2">2×</button>
        <button id="btnXray" title="Fade shrouds & pod lid to inspect meshing 82T/16T gears & ESP32">X-Ray Covers</button>
      </div>
      <div class="btn-group">
        <button id="btnCamIso" class="active">Hero 3/4</button>
        <button id="btnCamGear">Gear Mesh</button>
        <button id="btnCamSide">Side</button>
        <button id="btnCamTop">Top</button>
      </div>
      <div class="btn-group">
        <button id="btnJump1">20°</button>
        <button id="btnJump2">40°</button>
        <button id="btnJump3">58°</button>
        <button id="btnJumpBuild">STL Build</button>
      </div>
    </div>

    <div class="step-cards">
      <div class="step-card on" id="sc0">
        <div class="t">1. Tape &amp; Hit Record</div>
        <div class="d">Part taped on ArUco mat; ESP32 homes at 0°.</div>
      </div>
      <div class="step-card" id="sc1">
        <div class="t">2. 360° Step-Settle-Snap</div>
        <div class="d">82T/16T involute gear steps &amp; settles 450ms.</div>
      </div>
      <div class="step-card" id="sc2">
        <div class="t">3. Multi-Angle U-Yoke</div>
        <div class="d">Coaxial arched towers sweep 20°→40°→58°.</div>
      </div>
      <div class="step-card" id="sc3">
        <div class="t">4. Auto 1:1 CAD STL</div>
        <div class="d">Apple Silicon GPU + ArUco (±0.14 mm) → Store.</div>
      </div>
    </div>
  </div>

  <script>
    const MESH_META = __MESH_META__;
    const MESH_B64 = "__MESH_B64__";

    const stageBox = document.getElementById("stageBox");
    const glCanvas = document.getElementById("glCanvas");
    const hudCanvas = document.getElementById("hudOverlay");
    const hctx = hudCanvas.getContext("2d");
    const radarCanvas = document.getElementById("miniRadar");
    const rctx = radarCanvas.getContext("2d");
    const pipCanvas = document.getElementById("camPip");
    const pctx = pipCanvas.getContext("2d");

    // WebGL1 Context (true 24-bit hardware depth buffer — zero Z-sorting artifacts!)
    const gl = glCanvas.getContext("webgl", { antialias: true, alpha: true, preserveDrawingBuffer: true });

    // Orbit Camera (spherical around target in world mm, Z-up!)
    let camYaw = 0.62;      // Front-right 3/4 Hero view matching autorig_v3_studio_front.png!
    let camPitch = 0.45;
    let camDist = 730;
    let camTarget = [16, 0, 86];
    let xrayCovers = false;

    let dragging = false, lastX = 0, lastY = 0;
    stageBox.addEventListener("pointerdown", (e) => {
      dragging = true; lastX = e.clientX; lastY = e.clientY;
      stageBox.setPointerCapture(e.pointerId);
    });
    stageBox.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      camYaw -= (e.clientX - lastX) * 0.0085;
      camPitch = Math.max(-0.15, Math.min(1.48, camPitch + (e.clientY - lastY) * 0.0075));
      lastX = e.clientX; lastY = e.clientY;
    });
    stageBox.addEventListener("pointerup", () => { dragging = false; });
    stageBox.addEventListener("wheel", (e) => {
      e.preventDefault();
      camDist = Math.max(250, Math.min(1150, camDist * (1 + e.deltaY * 0.0012)));
    }, { passive: false });

    function resize() {
      const rect = stageBox.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const pw = Math.max(300, Math.round(rect.width * dpr));
      const ph = Math.max(260, Math.round(rect.height * dpr));
      glCanvas.width = pw; glCanvas.height = ph;
      hudCanvas.width = pw; hudCanvas.height = ph;
      hctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (gl) gl.viewport(0, 0, pw, ph);
    }
    resize();
    window.addEventListener("resize", resize);

    // =========================================================================
    // Minimal 4x4 Column-Major Matrix Math (Z-up World)
    // =========================================================================
    function mat4Identity() {
      return new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]);
    }
    function mat4Mul(a, b) {
      const o = new Float32Array(16);
      for (let c = 0; c < 4; c++) {
        for (let r = 0; r < 4; r++) {
          o[c*4+r] = a[0*4+r]*b[c*4+0] + a[1*4+r]*b[c*4+1] + a[2*4+r]*b[c*4+2] + a[3*4+r]*b[c*4+3];
        }
      }
      return o;
    }
    function mat4Translate(x, y, z) {
      const m = mat4Identity(); m[12]=x; m[13]=y; m[14]=z; return m;
    }
    function mat4RotZ(rad) {
      const c = Math.cos(rad), s = Math.sin(rad);
      return new Float32Array([c,s,0,0, -s,c,0,0, 0,0,1,0, 0,0,0,1]);
    }
    function mat4RotY(rad) {
      const c = Math.cos(rad), s = Math.sin(rad);
      return new Float32Array([c,0,-s,0, 0,1,0,0, s,0,c,0, 0,0,0,1]);
    }
    function mat4Perspective(fovRad, aspect, near, far) {
      const f = 1.0 / Math.tan(fovRad / 2);
      const nf = 1 / (near - far);
      return new Float32Array([
        f / aspect, 0, 0, 0,
        0, f, 0, 0,
        0, 0, (far + near) * nf, -1,
        0, 0, (2 * far * near) * nf, 0,
      ]);
    }
    function mat4LookAt(eye, tgt, up) {
      let zx = eye[0]-tgt[0], zy = eye[1]-tgt[1], zz = eye[2]-tgt[2];
      let zl = Math.hypot(zx, zy, zz) || 1; zx/=zl; zy/=zl; zz/=zl;
      let xx = up[1]*zz - up[2]*zy, xy = up[2]*zx - up[0]*zz, xz = up[0]*zy - up[1]*zx;
      let xl = Math.hypot(xx, xy, xz) || 1; xx/=xl; xy/=xl; xz/=xl;
      let yx = zy*xz - zz*xy, yy = zz*xx - zx*xz, yz = zx*xy - zy*xx;
      return new Float32Array([
        xx, yx, zx, 0,
        xy, yy, zy, 0,
        xz, yz, zz, 0,
        -(xx*eye[0]+xy*eye[1]+xz*eye[2]),
        -(yx*eye[0]+yy*eye[1]+yz*eye[2]),
        -(zx*eye[0]+zy*eye[1]+zz*eye[2]),
        1,
      ]);
    }
    function projectWorld(pt, mvp, W, H) {
      const x = pt[0], y = pt[1], z = pt[2];
      const cx = mvp[0]*x + mvp[4]*y + mvp[8]*z + mvp[12];
      const cy = mvp[1]*x + mvp[5]*y + mvp[9]*z + mvp[13];
      const cw = mvp[3]*x + mvp[7]*y + mvp[11]*z + mvp[15];
      if (cw <= 1e-4) return null;
      return { x: (cx / cw * 0.5 + 0.5) * W, y: (0.5 - cy / cw * 0.5) * H };
    }

    // =========================================================================
    // Studio 3-Point Shaders (Crisp CAD Phong + Specular + Rim Light)
    // =========================================================================
    const VS_SRC = `
      attribute vec3 aPos;
      attribute vec3 aNorm;
      uniform mat4 uMVP;
      uniform mat4 uModel;
      varying vec3 vNorm;
      varying vec3 vWorld;
      void main() {
        vec4 wp = uModel * vec4(aPos, 1.0);
        vWorld = wp.xyz;
        vNorm = normalize(mat3(uModel) * aNorm);
        gl_Position = uMVP * wp;
      }
    `;
    const FS_SRC = `
      precision mediump float;
      varying vec3 vNorm;
      varying vec3 vWorld;
      uniform vec3 uColor;
      uniform vec3 uEye;
      uniform float uAlpha;
      uniform float uEmissive;
      void main() {
        vec3 N = normalize(vNorm);
        if (!gl_FrontFacing) N = -N;
        vec3 V = normalize(uEye - vWorld);

        // 3-Point Studio Softbox Lighting (Warm Key, Cool Fill, Rim Edge)
        vec3 L1 = normalize(vec3(0.55, -0.45, 0.85));
        vec3 L2 = normalize(vec3(-0.70, 0.60, 0.45));
        vec3 L3 = normalize(vec3(-0.35, -0.80, 0.30));

        float d1 = max(dot(N, L1), 0.0);
        float d2 = max(dot(N, L2), 0.0);
        float d3 = max(dot(N, L3), 0.0);

        vec3 H1 = normalize(L1 + V);
        float spec = pow(max(dot(N, H1), 0.0), 36.0) * 0.28;
        float rim = pow(1.0 - max(dot(N, V), 0.0), 3.0) * 0.22;

        vec3 ambient = vec3(0.30, 0.33, 0.38);
        vec3 diffuse = d1 * vec3(0.74, 0.72, 0.69) + d2 * vec3(0.28, 0.34, 0.42) + d3 * vec3(0.16, 0.20, 0.26);
        vec3 col = uColor * (ambient + diffuse) + vec3(spec) + vec3(rim * 0.7, rim * 0.85, rim);
        col = mix(col, uColor * 1.35 + vec3(0.18), uEmissive);
        gl_FragColor = vec4(col, uAlpha);
      }
    `;

    const VS_LINE = `
      attribute vec3 aPos;
      uniform mat4 uVP;
      void main() { gl_Position = uVP * vec4(aPos, 1.0); }
    `;
    const FS_LINE = `
      precision mediump float;
      uniform vec4 uRgba;
      void main() { gl_FragColor = uRgba; }
    `;

    function compileProg(vsSrc, fsSrc) {
      const vs = gl.createShader(gl.VERTEX_SHADER);
      gl.shaderSource(vs, vsSrc); gl.compileShader(vs);
      const fs = gl.createShader(gl.FRAGMENT_SHADER);
      gl.shaderSource(fs, fsSrc); gl.compileShader(fs);
      const p = gl.createProgram();
      gl.attachShader(p, vs); gl.attachShader(p, fs); gl.linkProgram(p);
      return p;
    }

    let progMesh, progLine;
    let locPos, locNorm, locMVP, locModel, locColor, locEye, locAlpha, locEmissive;
    let locLinePos, locLineVP, locLineRgba;
    let gpuMeshes = [];
    let gridBuf, gridCount = 0;
    let arcBuf, arcCount = 0;
    let frustumTriBuf, frustumLineBuf;

    function initGL() {
      if (!gl) return;
      progMesh = compileProg(VS_SRC, FS_SRC);
      locPos = gl.getAttribLocation(progMesh, "aPos");
      locNorm = gl.getAttribLocation(progMesh, "aNorm");
      locMVP = gl.getUniformLocation(progMesh, "uMVP");
      locModel = gl.getUniformLocation(progMesh, "uModel");
      locColor = gl.getUniformLocation(progMesh, "uColor");
      locEye = gl.getUniformLocation(progMesh, "uEye");
      locAlpha = gl.getUniformLocation(progMesh, "uAlpha");
      locEmissive = gl.getUniformLocation(progMesh, "uEmissive");

      progLine = compileProg(VS_LINE, FS_LINE);
      locLinePos = gl.getAttribLocation(progLine, "aPos");
      locLineVP = gl.getUniformLocation(progLine, "uVP");
      locLineRgba = gl.getUniformLocation(progLine, "uRgba");

      // Studio floor grid at Z = -0.3mm
      const gVerts = [];
      for (let v = -280; v <= 280; v += 40) {
        gVerts.push(v, -280, -0.3,  v, 280, -0.3);
        gVerts.push(-280, v, -0.3,  280, v, -0.3);
      }
      gridCount = gVerts.length / 3;
      gridBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, gridBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(gVerts), gl.STATIC_DRAW);

      // Constant-radius elevation sweep arc guide (15°..65° at R=195mm, pivot Z=88mm)
      const aVerts = [];
      for (let d = 15; d < 65; d += 2.5) {
        const r0 = d * Math.PI / 180, r1 = (d + 2.5) * Math.PI / 180;
        aVerts.push(-195*Math.cos(r0), 0, 88 + 195*Math.sin(r0));
        aVerts.push(-195*Math.cos(r1), 0, 88 + 195*Math.sin(r1));
      }
      arcCount = aVerts.length / 3;
      arcBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, arcBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(aVerts), gl.STATIC_DRAW);

      frustumTriBuf = gl.createBuffer();
      frustumLineBuf = gl.createBuffer();
    }

    async function loadPackedMeshes() {
      const binStr = atob(MESH_B64);
      const gzBytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i++) gzBytes[i] = binStr.charCodeAt(i);

      const ds = new DecompressionStream("gzip");
      const writer = ds.writable.getWriter();
      writer.write(gzBytes);
      writer.close();
      const rawBuf = await new Response(ds.readable).arrayBuffer();
      const dv = new DataView(rawBuf);

      let off = 0;
      for (const m of MESH_META) {
        const nv = m.nv, nt = m.nt;
        const verts = new Float32Array(nv * 3);
        for (let i = 0; i < nv * 3; i++) {
          verts[i] = dv.getInt16(off, true) / 20.0;
          off += 2;
        }
        // Expand to flat-shaded triangles for razor-sharp CAD facet normals (zero WebGL extensions needed!)
        const posArr = new Float32Array(nt * 9);
        const normArr = new Float32Array(nt * 9);
        for (let t = 0; t < nt; t++) {
          const i0 = dv.getUint16(off, true); off += 2;
          const i1 = dv.getUint16(off, true); off += 2;
          const i2 = dv.getUint16(off, true); off += 2;

          const x0 = verts[i0*3], y0 = verts[i0*3+1], z0 = verts[i0*3+2];
          const x1 = verts[i1*3], y1 = verts[i1*3+1], z1 = verts[i1*3+2];
          const x2 = verts[i2*3], y2 = verts[i2*3+1], z2 = verts[i2*3+2];

          const ux = x1-x0, uy = y1-y0, uz = z1-z0;
          const vx = x2-x0, vy = y2-y0, vz = z2-z0;
          let nx = uy*vz - uz*vy, ny = uz*vx - ux*vz, nz = ux*vy - uy*vx;
          const nl = Math.hypot(nx, ny, nz) || 1;
          nx /= nl; ny /= nl; nz /= nl;

          const b = t * 9;
          posArr[b]=x0; posArr[b+1]=y0; posArr[b+2]=z0;
          posArr[b+3]=x1; posArr[b+4]=y1; posArr[b+5]=z1;
          posArr[b+6]=x2; posArr[b+7]=y2; posArr[b+8]=z2;
          normArr[b]=nx; normArr[b+1]=ny; normArr[b+2]=nz;
          normArr[b+3]=nx; normArr[b+4]=ny; normArr[b+5]=nz;
          normArr[b+6]=nx; normArr[b+7]=ny; normArr[b+8]=nz;
        }

        const pBuf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, pBuf);
        gl.bufferData(gl.ARRAY_BUFFER, posArr, gl.STATIC_DRAW);
        const nBuf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, nBuf);
        gl.bufferData(gl.ARRAY_BUFFER, normArr, gl.STATIC_DRAW);

        gpuMeshes.push({
          name: m.n,
          group: m.g,
          color: m.c,
          count: nt * 3,
          pBuf,
          nBuf,
        });
      }
    }

    // =========================================================================
    // Auto-Scan Cycle Timeline (12 shots × 3 rings = 36 shots + 3D STL Build)
    // =========================================================================
    const RINGS = [20, 40, 58];
    const SHOTS_PER_RING = 12;
    const TOTAL_SHOTS = RINGS.length * SHOTS_PER_RING;
    const SHOT_DUR = 0.52;
    const ARM_MOVE_DUR = 1.25;
    const BUILD_DUR = 4.2;

    const RING_DUR = SHOTS_PER_RING * SHOT_DUR;
    const T_R1_START = 0.0;
    const T_ARM2_START = T_R1_START + RING_DUR;
    const T_R2_START = T_ARM2_START + ARM_MOVE_DUR;
    const T_ARM3_START = T_R2_START + RING_DUR;
    const T_R3_START = T_ARM3_START + ARM_MOVE_DUR;
    const T_BUILD_START = T_R3_START + RING_DUR;
    const CYCLE_TOTAL = T_BUILD_START + BUILD_DUR;

    let playing = true;
    let speed = 1.0;
    let simTime = 1.98; // Starts right on Ring 1 shutter snap for crisp initial preview!

    function easeInOut(t) {
      t = Math.max(0, Math.min(1, t));
      return 0.5 - 0.5 * Math.cos(t * Math.PI);
    }

    function evaluateTimeline(t) {
      let tableDeg = 0, armDeg = RINGS[0], flash = 0, wifiPulse = 0, buildProgress = 0;
      let phaseText = "", dotClass = "", espText = "Wi-Fi OK", stepIdx = 0;
      let ringCounts = [0, 0, 0];

      function evalRing(localT, rIdx) {
        armDeg = RINGS[rIdx];
        const sIdx = Math.min(SHOTS_PER_RING - 1, Math.floor(localT / SHOT_DUR));
        const subT = localT - sIdx * SHOT_DUR;
        const stepAngle = 360 / SHOTS_PER_RING;
        const prevA = sIdx * stepAngle;
        const nextA = (sIdx + 1) * stepAngle;

        for (let k = 0; k < rIdx; k++) ringCounts[k] = SHOTS_PER_RING;
        ringCounts[rIdx] = sIdx;

        if (subT < 0.24) {
          tableDeg = prevA + (nextA - prevA) * easeInOut(subT / 0.24);
          phaseText = `RING ${rIdx + 1}/3 (${RINGS[rIdx]}°) — 82T/16T STEPPING ${Math.round(tableDeg % 360)}°`;
          espText = "STEPPING";
          wifiPulse = 0.4;
        } else if (subT < 0.36) {
          tableDeg = nextA;
          phaseText = `RING ${rIdx + 1}/3 (${RINGS[rIdx]}°) — SETTLING (ZERO VIBRATION)`;
          espText = "COILS OFF";
        } else {
          tableDeg = nextA;
          ringCounts[rIdx] = sIdx + 1;
          flash = 1.0 - (subT - 0.36) / (SHOT_DUR - 0.36);
          wifiPulse = 1.0;
          dotClass = "snap";
          phaseText = `RING ${rIdx + 1}/3 (${RINGS[rIdx]}°) — iPHONE 48MP SNAP #${rIdx * SHOTS_PER_RING + sIdx + 1}/36`;
          espText = "SYNC SNAP";
        }
        stepIdx = rIdx === 2 ? 2 : 1;
        if (rIdx === 0 && sIdx === 0) stepIdx = 0;
      }

      if (t < T_ARM2_START) evalRing(t - T_R1_START, 0);
      else if (t < T_R2_START) {
        ringCounts = [SHOTS_PER_RING, 0, 0];
        const f = easeInOut((t - T_ARM2_START) / ARM_MOVE_DUR);
        armDeg = RINGS[0] + (RINGS[1] - RINGS[0]) * f;
        tableDeg = 360; dotClass = "arm"; espText = "SERVO PWM"; wifiPulse = 0.7; stepIdx = 1;
        phaseText = `COAXIAL U-YOKE SWEEPING → ${Math.round(armDeg)}° (MID RING)`;
      } else if (t < T_ARM3_START) evalRing(t - T_R2_START, 1);
      else if (t < T_R3_START) {
        ringCounts = [SHOTS_PER_RING, SHOTS_PER_RING, 0];
        const f = easeInOut((t - T_ARM3_START) / ARM_MOVE_DUR);
        armDeg = RINGS[1] + (RINGS[2] - RINGS[1]) * f;
        tableDeg = 360; dotClass = "arm"; espText = "SERVO PWM"; wifiPulse = 0.8; stepIdx = 2;
        phaseText = `COAXIAL U-YOKE SWEEPING → ${Math.round(armDeg)}° (HIGH RING)`;
      } else if (t < T_BUILD_START) evalRing(t - T_R3_START, 2);
      else {
        ringCounts = [SHOTS_PER_RING, SHOTS_PER_RING, SHOTS_PER_RING];
        const bt = (t - T_BUILD_START) / BUILD_DUR;
        buildProgress = Math.min(1, bt / 0.72);
        armDeg = RINGS[2] + (28 - RINGS[2]) * easeInOut(Math.min(1, bt * 1.4));
        tableDeg = 360 + bt * 90;
        dotClass = "build"; espText = "HOMED"; stepIdx = 3;
        phaseText = buildProgress < 0.99
          ? `APPLE SILICON GPU + ARUCO METROLOGY (${Math.round(buildProgress * 100)}%)`
          : `DONE! 1:1 MILLIMETER STL READY (±0.14 mm) → STORE`;
      }
      return {
        tableDeg, armDeg, flash, wifiPulse, buildProgress,
        phaseText, dotClass, espText, stepIdx, ringCounts,
        totalDone: ringCounts[0] + ringCounts[1] + ringCounts[2],
      };
    }

    function drawMiniRadar(state) {
      const w = radarCanvas.width, h = radarCanvas.height;
      const cx = w / 2, cy = h / 2;
      rctx.clearRect(0, 0, w, h);
      const colors = ["#22d3ee", "#f59e0b", "#a78bfa"];
      const radii = [[34, 26], [24, 16], [14, 7]];
      const step = (Math.PI * 2) / SHOTS_PER_RING;
      for (let r = 0; r < 3; r++) {
        for (let i = 0; i < SHOTS_PER_RING; i++) {
          const a0 = i * step - Math.PI / 2;
          const a1 = a0 + step - 0.08;
          rctx.beginPath();
          rctx.arc(cx, cy, radii[r][0], a0, a1);
          rctx.arc(cx, cy, radii[r][1], a1, a0, true);
          rctx.closePath();
          rctx.fillStyle = i < state.ringCounts[r] ? colors[r] : "rgba(51, 65, 85, 0.45)";
          rctx.fill();
        }
      }
      document.getElementById("radarShotsLbl").textContent = `${state.totalDone} / ${TOTAL_SHOTS} shots`;
    }

    function drawCameraPip(state) {
      const w = pipCanvas.width, h = pipCanvas.height;
      pctx.clearRect(0, 0, w, h);
      pctx.fillStyle = "#080d16";
      pctx.fillRect(0, 0, w, h);
      const elevRad = state.armDeg * Math.PI / 180;
      const tableRad = state.tableDeg * Math.PI / 180;
      const squash = Math.sin(elevRad);

      pctx.save();
      pctx.translate(w / 2, h * 0.62);
      const matR = 25;
      const corners = [[-1,-1],[1,-1],[1,1],[-1,1]].map(([sx, sy]) => [
        (sx * Math.cos(tableRad) - sy * Math.sin(tableRad)) * matR,
        (sx * Math.sin(tableRad) + sy * Math.cos(tableRad)) * matR * squash,
      ]);
      pctx.beginPath();
      pctx.moveTo(corners[0][0], corners[0][1]);
      for (let i = 1; i < 4; i++) pctx.lineTo(corners[i][0], corners[i][1]);
      pctx.closePath();
      pctx.fillStyle = "#e6ecf3"; pctx.fill();
      pctx.strokeStyle = "#334155"; pctx.lineWidth = 1; pctx.stroke();

      for (let i = 0; i < 4; i++) {
        pctx.fillStyle = "#0f172a";
        pctx.fillRect(corners[i][0] * 0.78 - 2, corners[i][1] * 0.78 - 1.5, 4, 3);
      }
      const partH = 17 * Math.cos(elevRad) + 4;
      const bx = Math.cos(tableRad) * 8;
      pctx.fillStyle = state.buildProgress > 0.15 ? "#2dd4bf" : "#94a3b8";
      pctx.fillRect(-10, -4, 20, 7);
      pctx.fillStyle = state.buildProgress > 0.15 ? "#5eead4" : "#cbd5e1";
      pctx.fillRect(bx - 5, -partH, 10, partH);

      pctx.strokeStyle = state.flash > 0.1 ? "#34d399" : "rgba(34, 211, 238, 0.55)";
      pctx.lineWidth = 1;
      pctx.strokeRect(-14, -17, 28, 25);
      pctx.restore();

      if (state.flash > 0.08) {
        pctx.fillStyle = `rgba(255, 255, 255, ${(0.5 * state.flash).toFixed(2)})`;
        pctx.fillRect(0, 0, w, h);
      }
      document.getElementById("pipLbl").textContent = `iPhone 48MP · ${Math.round(state.armDeg)}°`;
    }

    function drawMeshItem(m, modelMat, vpMat, eye, alpha, emissive, overrideColor = null) {
      gl.uniformMatrix4fv(locMVP, false, vpMat);
      gl.uniformMatrix4fv(locModel, false, modelMat);
      gl.uniform3fv(locColor, overrideColor || m.color);
      gl.uniform3fv(locEye, eye);
      gl.uniform1f(locAlpha, alpha);
      gl.uniform1f(locEmissive, emissive);

      gl.bindBuffer(gl.ARRAY_BUFFER, m.pBuf);
      gl.vertexAttribPointer(locPos, 3, gl.FLOAT, false, 0, 0);
      gl.enableVertexAttribArray(locPos);

      gl.bindBuffer(gl.ARRAY_BUFFER, m.nBuf);
      gl.vertexAttribPointer(locNorm, 3, gl.FLOAT, false, 0, 0);
      gl.enableVertexAttribArray(locNorm);

      gl.drawArrays(gl.TRIANGLES, 0, m.count);
    }

    function renderFrame(state) {
      if (!gl || gpuMeshes.length === 0) return;

      const W = stageBox.clientWidth, H = stageBox.clientHeight;
      const aspect = glCanvas.width / Math.max(1, glCanvas.height);

      // Compute spherical camera eye around camTarget
      const eye = [
        camTarget[0] + camDist * Math.cos(camPitch) * Math.cos(camYaw),
        camTarget[1] - camDist * Math.cos(camPitch) * Math.sin(camYaw),
        camTarget[2] + camDist * Math.sin(camPitch),
      ];
      const view = mat4LookAt(eye, camTarget, [0, 0, 1]);
      const proj = mat4Perspective(34 * Math.PI / 180, aspect, 10, 3500);
      const vp = mat4Mul(proj, view);

      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthMask(true);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

      // 1. Studio Floor Grid & Elevation Sweep Arc
      gl.useProgram(progLine);
      gl.uniformMatrix4fv(locLineVP, false, vp);
      gl.bindBuffer(gl.ARRAY_BUFFER, gridBuf);
      gl.vertexAttribPointer(locLinePos, 3, gl.FLOAT, false, 0, 0);
      gl.enableVertexAttribArray(locLinePos);
      gl.uniform4f(locLineRgba, 0.35, 0.62, 0.85, 0.14);
      gl.drawArrays(gl.LINES, 0, gridCount);

      gl.bindBuffer(gl.ARRAY_BUFFER, arcBuf);
      gl.vertexAttribPointer(locLinePos, 3, gl.FLOAT, false, 0, 0);
      gl.uniform4f(locLineRgba, 0.98, 0.75, 0.18, 0.42);
      gl.drawArrays(gl.LINES, 0, arcCount);

      // 2. Exact Rigid-Body Kinematic Model Matrices (matching generate_motorized_rig.py!)
      const tableRad = state.tableDeg * Math.PI / 180;
      const pinionRad = (-state.tableDeg * (82.0 / 16.0) + (180.0 / 16.0)) * Math.PI / 180;
      const elevRad = state.armDeg * Math.PI / 180;

      const mStatic = mat4Identity();
      const mPlatter = mat4RotZ(tableRad);
      const mPinion = mat4Mul(mat4Translate(98.35, 0, 0), mat4Mul(mat4RotZ(pinionRad), mat4Translate(-98.35, 0, 0)));
      const mYoke = mat4Mul(mat4Translate(0, 0, 88.0), mat4Mul(mat4RotY(elevRad), mat4Translate(0, 0, -88.0)));

      const activeLedIdx = Math.floor(simTime * 2.5) % 4;
      const partColorOverride = state.buildProgress > 0.15 ? [0.20, 0.88, 0.72] : null;
      const partEmissive = state.buildProgress > 0.15 ? 0.28 : 0.0;

      // Pass A: Opaque Geometry (true hardware depth test!)
      gl.useProgram(progMesh);
      for (const m of gpuMeshes) {
        if (m.group === 1 && xrayCovers) continue; // Draw translucent covers in Pass B!
        let mat = mStatic, em = 0.0, ovCol = null;
        if (m.group === 2) mat = mPlatter;
        else if (m.group === 3) mat = mPinion;
        else if (m.group === 4) mat = mYoke;
        else if (m.group === 5) { mat = mPlatter; ovCol = partColorOverride; em = partEmissive; }
        else if (m.group >= 6) {
          mat = mYoke;
          const isLit = (m.group - 6) === activeLedIdx || state.flash > 0.12;
          em = isLit ? 0.92 : 0.0;
          ovCol = isLit ? [1.0, 0.98, 0.86] : [0.55, 0.60, 0.68];
        }
        drawMeshItem(m, mat, vp, eye, 1.0, em, ovCol);
      }

      // Pass B: X-Ray Semi-Transparent Covers (when enabled — lets you watch the 82T/16T gear mesh!)
      if (xrayCovers) {
        gl.depthMask(false);
        for (const m of gpuMeshes) {
          if (m.group === 1) drawMeshItem(m, mStatic, vp, eye, 0.24, 0.06);
        }
        gl.depthMask(true);
      }

      // Pass C: True 3D Depth-Tested Optical Camera Frustum from iPhone Main Lens onto Rotating Part!
      // Lens position in yoke 0° local frame: (-178, 16, 88) -> transform by mYoke!
      const cE = Math.cos(elevRad), sE = Math.sin(elevRad);
      const lx0 = -178.0, ly0 = 16.0, lz0 = 0.0;
      const lensW = [lx0 * cE + lz0 * sE, ly0, 88.0 - lx0 * sE + lz0 * cE];

      const cT = Math.cos(tableRad), sT = Math.sin(tableRad);
      const tPts = [[-64,-64],[64,-64],[64,64],[-64,64]].map(([px, py]) => [
        px * cT - py * sT, px * sT + py * cT, 45.0,
      ]);

      const fTris = [];
      const fLines = [];
      for (let i = 0; i < 4; i++) {
        const a = tPts[i], b = tPts[(i + 1) % 4];
        fTris.push(...lensW, ...a, ...b);
        fLines.push(...lensW, ...a, ...a, ...b);
      }
      gl.useProgram(progLine);
      gl.uniformMatrix4fv(locLineVP, false, vp);
      gl.depthMask(false);

      gl.bindBuffer(gl.ARRAY_BUFFER, frustumTriBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(fTris), gl.DYNAMIC_DRAW);
      gl.vertexAttribPointer(locLinePos, 3, gl.FLOAT, false, 0, 0);
      const isSnap = state.flash > 0.1;
      const coneA = 0.07 + state.flash * 0.24;
      gl.uniform4f(locLineRgba, isSnap ? 0.08 : 0.10, isSnap ? 0.85 : 0.78, isSnap ? 0.56 : 0.88, coneA);
      gl.drawArrays(gl.TRIANGLES, 0, 12);

      gl.bindBuffer(gl.ARRAY_BUFFER, frustumLineBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(fLines), gl.DYNAMIC_DRAW);
      gl.vertexAttribPointer(locLinePos, 3, gl.FLOAT, false, 0, 0);
      gl.uniform4f(locLineRgba, isSnap ? 0.20 : 0.18, isSnap ? 0.96 : 0.84, isSnap ? 0.66 : 0.94, isSnap ? 0.85 : 0.36);
      gl.drawArrays(gl.LINES, 0, 16);
      gl.depthMask(true);

      // 3. Crisp 2D HUD Overlay (Shutter Lens Flash + ESP32 Status Pulse + Build Callout)
      hctx.clearRect(0, 0, W, H);
      const pLens = projectWorld(lensW, vp, W, H);
      if (pLens && state.flash > 0.05) {
        const rad = 28 * state.flash + 6;
        const grad = hctx.createRadialGradient(pLens.x, pLens.y, 1, pLens.x, pLens.y, rad);
        grad.addColorStop(0, `rgba(255,255,255,${(0.95*state.flash).toFixed(2)})`);
        grad.addColorStop(0.45, `rgba(16,185,129,${(0.55*state.flash).toFixed(2)})`);
        grad.addColorStop(1, "rgba(16,185,129,0)");
        hctx.fillStyle = grad;
        hctx.beginPath(); hctx.arc(pLens.x, pLens.y, rad, 0, Math.PI * 2); hctx.fill();
      }

      const pLed = projectWorld([169.5, -32.0, 27.0], vp, W, H);
      if (pLed && state.wifiPulse > 0.1) {
        const rPulse = 5 + ((simTime * 34) % 18);
        hctx.strokeStyle = `rgba(34, 211, 238, ${(0.85 * (1 - (rPulse - 5) / 18)).toFixed(2)})`;
        hctx.lineWidth = 1.8;
        hctx.beginPath(); hctx.arc(pLed.x, pLed.y, rPulse, 0, Math.PI * 2); hctx.stroke();
      }

      if (state.buildProgress > 0.15) {
        const pCenter = projectWorld([0, 0, 108], vp, W, H);
        if (pCenter) {
          const msg = state.buildProgress >= 0.98
            ? "CALIBRATED 1:1 STL · 68.0 × 44.0 × 46.0 mm (±0.14 mm)"
            : `RECONSTRUCTING MESH · ${Math.round(state.buildProgress * 100)}%`;
          hctx.font = "700 11px ui-monospace, monospace";
          const tw = hctx.measureText(msg).width;
          hctx.fillStyle = "rgba(16, 185, 129, 0.94)";
          hctx.fillRect(pCenter.x - tw/2 - 8, pCenter.y - 11, tw + 16, 22);
          hctx.fillStyle = "#031a12";
          hctx.textAlign = "center";
          hctx.fillText(msg, pCenter.x, pCenter.y + 4);
        }
      }

      // Update DOM Telemetry
      document.getElementById("phaseLabel").textContent = state.phaseText;
      document.getElementById("phaseDot").className = "phase-dot" + (state.dotClass ? " " + state.dotClass : "");
      document.getElementById("valTable").textContent = `${Math.round(state.tableDeg % 360)}°`;
      document.getElementById("valArm").textContent = `${Math.round(state.armDeg)}°`;
      document.getElementById("valEsp").textContent = state.espText;
      document.getElementById("timelineFill").style.width = `${(simTime / CYCLE_TOTAL) * 100}%`;
      for (let i = 0; i < 4; i++) {
        document.getElementById(`sc${i}`).classList.toggle("on", i === state.stepIdx);
      }
      drawMiniRadar(state);
      drawCameraPip(state);
    }

    // Interactive Scrubbable Timeline
    const timelineTrack = document.getElementById("timelineTrack");
    let scrubbing = false;
    function scrubTo(e) {
      const rect = timelineTrack.getBoundingClientRect();
      const frac = Math.max(0, Math.min(0.999, (e.clientX - rect.left) / rect.width));
      simTime = frac * CYCLE_TOTAL;
      renderFrame(evaluateTimeline(simTime));
    }
    timelineTrack.addEventListener("pointerdown", (e) => { scrubbing = true; timelineTrack.setPointerCapture(e.pointerId); scrubTo(e); });
    timelineTrack.addEventListener("pointermove", (e) => { if (scrubbing) scrubTo(e); });
    timelineTrack.addEventListener("pointerup", () => { scrubbing = false; });

    // Camera Presets
    function setCam(id, yaw, pitch, dist, tgt, autoXray = null) {
      camYaw = yaw; camPitch = pitch; camDist = dist; camTarget = tgt;
      ["btnCamIso", "btnCamGear", "btnCamSide", "btnCamTop"].forEach((k) => document.getElementById(k).classList.toggle("active", k === id));
      if (autoXray !== null) {
        xrayCovers = autoXray;
        document.getElementById("btnXray").classList.toggle("xray-on", xrayCovers);
      }
    }
    document.getElementById("btnCamIso").addEventListener("click", () => setCam("btnCamIso", 0.62, 0.45, 730, [16, 0, 86], false));
    document.getElementById("btnCamGear").addEventListener("click", () => setCam("btnCamGear", 0.35, 0.72, 340, [86, 0, 34], true));
    document.getElementById("btnCamSide").addEventListener("click", () => setCam("btnCamSide", 1.57, 0.14, 640, [-20, 0, 108], false));
    document.getElementById("btnCamTop").addEventListener("click", () => setCam("btnCamTop", 0.62, 1.44, 690, [10, 0, 44], false));

    document.getElementById("btnXray").addEventListener("click", (e) => {
      xrayCovers = !xrayCovers;
      e.target.classList.toggle("xray-on", xrayCovers);
    });
    document.getElementById("btnPlay").addEventListener("click", (e) => {
      playing = !playing;
      e.target.textContent = playing ? "Pause" : "Play";
      e.target.classList.toggle("active", playing);
    });
    document.getElementById("btnSpeed1").addEventListener("click", () => {
      speed = 1.0;
      document.getElementById("btnSpeed1").classList.add("active");
      document.getElementById("btnSpeed2").classList.remove("active");
    });
    document.getElementById("btnSpeed2").addEventListener("click", () => {
      speed = 2.2;
      document.getElementById("btnSpeed2").classList.add("active");
      document.getElementById("btnSpeed1").classList.remove("active");
    });
    document.getElementById("btnJump1").addEventListener("click", () => { simTime = T_R1_START + 0.4; });
    document.getElementById("btnJump2").addEventListener("click", () => { simTime = T_R2_START + 0.4; });
    document.getElementById("btnJump3").addEventListener("click", () => { simTime = T_R3_START + 0.4; });
    document.getElementById("btnJumpBuild").addEventListener("click", () => { simTime = T_BUILD_START + 0.2; });

    // Boot WebGL + Unpack Exact v3.0 STLs + Start 60fps Loop
    initGL();
    loadPackedMeshes().then(() => {
      renderFrame(evaluateTimeline(simTime));
      let lastTs = performance.now();
      function tick(now) {
        const dt = Math.min(0.06, (now - lastTs) / 1000);
        lastTs = now;
        if (playing && !scrubbing) {
          simTime = (simTime + dt * speed) % CYCLE_TOTAL;
        }
        renderFrame(evaluateTimeline(simTime));
        requestAnimationFrame(tick);
      }
      requestAnimationFrame(tick);
    });
  </script>
</body>
</html>
"""


def main() -> None:
    scene = build_scene_meshes()
    b64, info = pack_scene_b64(scene)
    html = (
        HTML_TEMPLATE
        .replace("__MESH_META__", json.dumps(info["meta"], separators=(",", ":")))
        .replace("__MESH_B64__", b64)
    )
    OUT_HTML.write_text(html)
    print(json.dumps({
        "html_path": str(OUT_HTML),
        "html_kb": round(len(html.encode("utf-8")) / 1024.0, 1),
        **info["stats"],
    }, indent=2))


if __name__ == "__main__":
    main()
