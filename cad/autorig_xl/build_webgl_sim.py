# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Build a self-contained WebGL1 3D Studio Scan Simulator using the EXACT AutoRig XL (450 mm) CAD meshes.

Imports the exact assembled Manifold3D geometry from `generate_autorig_xl.py` (guaranteeing true-to-CAD
Ø520 mm modular platter, 4× perimeter 608ZZ rollers, dual-608ZZ coaxial towers, All-Metal Planetary
NEMA 17 PG10 elevation drive + KW11-3Z 15° home switch, 415 mm 3-piece U-yoke arms with keyed Ø8 mm
D-shaft clamping hub, Landscape iPhone 17 Pro cradle, outboard Start Scan button pod, and a 438 mm
large plastic part inside the Ø450 mm scan zone), packs the meshes as gzipped 0.05 mm-quantized binary
buffers, and writes `cad/autorig_xl/autorig_xl_animation.html`.
"""

from __future__ import annotations

import base64
import gzip
import json
import math
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import manifold3d as m3d
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPACT_DIR = REPO_ROOT / "cad" / "motorized_rig"
XL_DIR = Path(__file__).resolve().parent
for _p in (str(COMPACT_DIR), str(XL_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_webgl_sim as compact_sim  # noqa: E402
import generate_autorig_xl as xl  # noqa: E402
import generate_motorized_rig as compact  # noqa: E402

OUT_HTML = XL_DIR / "autorig_xl_animation.html"

# Group IDs:
#   0 = static chassis (world)
#   1 = toggleable beauty covers (pod lid, pinion shroud, planetary rear collar, Start Scan button)
#   2 = rotating Ø520mm platter + xl_450 ArUco ring (rotZ around 0,0)
#   3 = rotating 16T turntable pinion (rotZ around 98.35, 0 at -5.125x)
#   4 = swinging 415mm U-yoke + Ø8mm clamping hub + crossbar + Landscape iPhone + optical halo (rotY around 0, Y, 135)
#   5 = 438mm large plastic test part on platter (rotZ around 0,0)
#   6..9 = 4 cardinal Photometric Stereo LEDs on XL optical halo (rotY around 0, Y, 135)


def _box(sx: float, sy: float, sz: float, cx: float, cy: float, cz: float) -> m3d.Manifold:
    return m3d.Manifold.cube([sx, sy, sz], center=True).translate([cx, cy, cz])


def build_xl_scene_meshes() -> List[Tuple[str, int, List[float], m3d.Manifold]]:
    z_piv = xl.XL_PARAMS["pivot_z"]         # 135.0
    cx_m = compact.PARAMS["gear_center_dist"]
    arm_r = xl.XL_PARAMS["arm_radius_mm"]   # 415.0
    z_pl = xl.XL_PARAMS["platter_top_z"]    # 46.2
    pod_x = xl.XL_PARAMS["pod_world_x"]     # 268.0

    c_charcoal = [0.22, 0.25, 0.31]
    c_slate = [0.30, 0.35, 0.43]
    c_titanium = [0.56, 0.61, 0.70]
    c_platter = [0.91, 0.93, 0.96]
    c_teal = [0.08, 0.72, 0.80]
    c_brass = [0.86, 0.66, 0.26]
    c_alu = [0.76, 0.80, 0.85]
    c_servo = [0.16, 0.20, 0.27]
    c_phone = [0.14, 0.16, 0.21]
    c_screen = [0.07, 0.10, 0.16]
    c_lens = [0.06, 0.12, 0.18]
    c_ink = [0.08, 0.10, 0.14]
    c_part = [0.38, 0.43, 0.52]
    c_led = [0.98, 0.96, 0.84]

    # Exact CAD parts from generate_autorig_xl.py & generate_motorized_rig.py
    pedestal = compact.build_pedestal_base()
    bridge_asm, _ = compact.build_stepper_bridge_plate()
    pinion_asm = compact.build_pinion_28byj48().translate([cx_m, 0.0, 27.6])
    shroud_asm, _ = compact.build_pinion_gear_shroud()
    _, pod_print = compact.build_electronics_pod()
    _, lid_print = compact.build_electronics_pod_lid()
    pod_asm = pod_print.translate([pod_x, 0.0, 0.0])
    lid_asm = lid_print.translate([0.0, 0.0, -4.6]).rotate([180.0, 0.0, 0.0]).translate([pod_x + 35.0, 0.0, 30.1])
    pod_ext_asm, _ = xl.build_xl_pod_extension_arm()

    hub_asm, _ = xl.build_xl_platter_hub_82t()
    wedge_asm, _ = xl.build_xl_platter_rim_wedge()
    wedges_even = compact.union_all([wedge_asm.rotate([0.0, 0.0, i * 90.0]) for i in range(4)])
    wedges_odd = compact.union_all([wedge_asm.rotate([0.0, 0.0, i * 90.0 + 45.0]) for i in range(4)])

    rails_in_asm, _, rails_out_asm, _ = xl.build_xl_outrigger_rails()
    rollers_asm, _, _ = xl.build_xl_perimeter_roller_pods()
    tower_pg_asm, _ = xl.build_xl_tower_stepper_pg()
    tower_i_asm, _ = xl.build_xl_tower_idler()
    rear_collar_asm, _ = xl.build_xl_nema17_rear_collar()
    sp_pos_asm, _ = xl.build_xl_pivot_spacer_idler()
    arms_asm, _, _, _, _ = xl.build_xl_yoke_arm_segments()
    crossbar_asm, _, _ = xl.build_xl_crossbar_3piece()
    cradle_asm, _ = xl.build_xl_iphone_cradle_landscape()
    halo_asm, _ = xl.build_xl_optical_led_ring_mount()

    # Physical Start Scan button on outboard pod lid (30mm pod -> lid top Z=33.4)
    btn_lx, btn_ly = compact.PARAMS["start_button_local_xy"]
    btn_wx, btn_wy = pod_x + btn_lx, btn_ly
    m_btn_collar = m3d.Manifold.cylinder(1.7, 6.0, 7.4, quality=24).translate([btn_wx, btn_wy, 33.4])
    m_btn_cap = (
        m3d.Manifold.cylinder(2.0, 5.3, 5.3, quality=24).translate([btn_wx, btn_wy, 35.0])
        + m3d.Manifold.cylinder(0.7, 5.3, 4.5, quality=24).translate([btn_wx, btn_wy, 37.0])
    )

    # 4x Chrome 608ZZ perimeter rollers + Coaxial Planetary NEMA 17 (PG10) + KW11-3Z home switch
    rx, ry, z_ax = xl.XL_PARAMS["roller_xy"], xl.XL_PARAMS["roller_xy"], xl.XL_PARAMS["roller_axle_z"]
    r_one = (
        m3d.Manifold.cylinder(7.0, 11.0, 11.0, quality=28)
        .rotate([90.0, 0.0, 0.0])
        .translate([0.0, 3.5, z_ax])
        .rotate([0.0, 0.0, -45.0])
        .translate([rx, ry, 0.0])
    )
    m_rollers = compact.union_all([
        r_one, r_one.mirror([1.0, 0.0, 0.0]), r_one.rotate([0.0, 0.0, 180.0]),
        r_one.mirror([1.0, 0.0, 0.0]).rotate([0.0, 0.0, 180.0]),
    ])
    y_out_pg = -xl.XL_PARAMS["stepper_tower_outer_y"]
    m_pg_gearbox = _box(42.0, 30.0, 42.0, 0.0, y_out_pg - 15.0, z_piv) + _box(41.6, 12.0, 41.6, 0.0, y_out_pg - 72.0, z_piv)
    m_pg_stator = _box(42.0, 36.0, 42.0, 0.0, y_out_pg - 48.0, z_piv)
    m_pg_shaft = m3d.Manifold.cylinder(22.0, 4.0, 4.0, quality=24).rotate([-90.0, 0.0, 0.0]).translate([0.0, y_out_pg, z_piv])
    sw_x, sw_z = xl.XL_PARAMS["elev_home_sw_xz"]
    m_kw11_body = _box(20.0, 6.5, 10.6, sw_x, -286.7, sw_z)
    m_kw11_lever = _box(14.0, 3.6, 1.0, sw_x - 3.0, -286.7, sw_z + 6.4)

    # 24x xl_450 Perimeter ArUco markers around R=238mm ring on Ø520mm platter (Group 2)
    aruco_list = []
    for k in range(24):
        a = math.radians(k * 15.0)
        mx, my = 236.0 * math.cos(a), 236.0 * math.sin(a)
        sq = _box(20.0, 20.0, 0.4, 0.0, 0.0, z_pl + 0.3).rotate([0.0, 0.0, k * 15.0]).translate([mx, my, 0.0])
        aruco_list.append(sq)
    aruco_ring = compact.union_all(aruco_list)

    # 438 mm Large Plastic Motorcycle Floorboard / Fairing Panel inside Ø450 mm scan zone (Group 5)
    fb_base = compact.rounded_rect_prism(438.0, 126.0, 14.0, r=24.0, z0=z_pl + 0.5, segs=8)
    fb_ribs = compact.union_all([
        _box(10.0, 96.0, 6.0, rx_p, 0.0, z_pl + 17.0) for rx_p in (-150.0, -75.0, 0.0, 75.0, 150.0)
    ])
    fb_holes = compact.union_all([
        m3d.Manifold.cylinder(24.0, 5.5, 5.5, quality=16).translate([hx, hy, z_pl - 2.0])
        for hx in (-185.0, 185.0) for hy in (-30.0, 30.0)
    ])
    test_part = ((fb_base + fb_ribs) - fb_holes).rotate([0.0, 0.0, 22.0])

    # Landscape Cased iPhone 17 Pro Max seated inside XL cradle (Group 4)
    ph_x = -(arm_r - 0.2) + 12.2
    phone_body = (
        compact.rounded_rect_prism(166.0, 81.0, 11.2, r=10.0, z0=0.0, segs=6)
        .rotate([90.0, 0.0, 0.0])
        .rotate([0.0, 0.0, 90.0])
        .translate([ph_x - 5.6, 0.0, z_piv])
    )
    phone_screen = _box(1.0, 156.0, 73.0, ph_x - 5.8, 0.0, z_piv)
    cam_bump = _box(2.6, 34.0, 34.0, ph_x + 6.2, 56.0, z_piv + 14.0)
    cam_lenses = compact.union_all([
        m3d.Manifold.cylinder(2.2, 6.2, 6.2, quality=20).rotate([0.0, 90.0, 0.0]).translate([ph_x + 7.4, 64.0, z_piv + 22.0]),
        m3d.Manifold.cylinder(2.2, 6.2, 6.2, quality=20).rotate([0.0, 90.0, 0.0]).translate([ph_x + 7.4, 64.0, z_piv + 6.0]),
        m3d.Manifold.cylinder(2.2, 6.2, 6.2, quality=20).rotate([0.0, 90.0, 0.0]).translate([ph_x + 7.4, 48.0, z_piv + 14.0]),
    ])

    # 4 Cardinal Photometric Stereo LEDs on XL optical halo (R=84.5mm, 38mm standoff, Groups 6..9)
    led_meshes = []
    for idx, deg in enumerate((0.0, 90.0, 180.0, 270.0)):
        rad = math.radians(deg)
        ly = 84.5 * math.sin(rad)
        lz = z_piv + 84.5 * math.cos(rad)
        dome = m3d.Manifold.cylinder(4.5, 4.2, 3.2, quality=14).rotate([0.0, 90.0, 0.0]).translate([-(arm_r - 44.2), ly, lz])
        led_meshes.append((f"led_{idx}", 6 + idx, c_led, dome))

    scene: List[Tuple[str, int, List[float], m3d.Manifold]] = [
        # Group 0: Static Chassis
        ("01_pedestal", 0, c_charcoal, pedestal),
        ("01b_bridge", 0, c_slate, bridge_asm),
        ("04a1_rails_in", 0, c_charcoal, rails_in_asm),
        ("04a2_rails_out", 0, c_charcoal, rails_out_asm),
        ("04d_rollers", 0, c_slate, rollers_asm),
        ("hw_608_rollers", 0, c_alu, m_rollers),
        ("04b_tower_stepper_pg", 0, c_slate, tower_pg_asm),
        ("04c_tower_idler", 0, c_slate, tower_i_asm),
        ("07b_pod_ext", 0, c_slate, pod_ext_asm),
        ("07_pod", 0, c_charcoal, pod_asm),
        ("hw_pg10_gearbox", 0, c_alu, m_pg_gearbox + m_pg_shaft),
        ("hw_pg10_stator", 0, c_servo, m_pg_stator),
        ("hw_kw11_body", 0, c_servo, m_kw11_body),
        ("hw_kw11_lever", 0, c_teal, m_kw11_lever),

        # Group 1: Toggleable Beauty Covers + Physical Start Button
        ("12_pod_lid", 1, c_titanium, lid_asm),
        ("hw_btn_collar", 1, c_alu, m_btn_collar),
        ("hw_btn_cap", 1, c_teal, m_btn_cap),
        ("13_pinion_shroud", 1, c_titanium, shroud_asm),
        ("14_xl_rear_collar", 1, c_titanium, rear_collar_asm),

        # Group 2: Rotating Ø520mm Modular Interlocking Platter + xl_450 ArUco Ring
        ("02a_xl_hub", 2, c_platter, hub_asm),
        ("02b_wedges_even", 2, c_platter, wedges_even),
        ("02b_wedges_odd", 2, [0.87, 0.89, 0.93], wedges_odd),
        ("xl_450_aruco", 2, c_ink, aruco_ring),

        # Group 5: 438mm Large Plastic Part being Scanned
        ("test_part_438mm", 5, c_part, test_part),

        # Group 3: Rotating 16T Turntable Drive Pinion
        ("03a_pinion", 3, c_brass, pinion_asm),

        # Group 4: Swinging 415mm Coaxial Planetary-Driven U-Yoke + Landscape iPhone + Optical Halo
        ("05d2_spacer_idler", 4, c_teal, sp_pos_asm),
        ("05abc_xl_arms", 4, c_titanium, arms_asm),
        ("05gh_xl_crossbar", 4, c_slate, crossbar_asm),
        ("06_xl_cradle", 4, c_charcoal, cradle_asm),
        ("11_xl_halo", 4, c_teal, halo_asm),
        ("iphone_body", 4, c_phone, phone_body),
        ("iphone_screen", 4, c_screen, phone_screen),
        ("iphone_cam_bump", 4, c_slate, cam_bump),
        ("iphone_lenses", 4, c_lens, cam_lenses),
    ]
    scene.extend(led_meshes)
    return scene


def pack_scene_b64(scene: List[Tuple[str, int, List[float], m3d.Manifold]]) -> Tuple[str, Dict]:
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
        meta.append({"n": name, "g": gid, "c": [round(x, 3) for x in color], "nv": int(len(vq)), "nt": int(len(tq))})
        buf.extend(vq.tobytes())
        buf.extend(tq.tobytes())
        tot_v += len(vq)
        tot_t += len(tq)

    gz = gzip.compress(bytes(buf), compresslevel=9)
    b64 = base64.b64encode(gz).decode("ascii")
    return b64, {
        "meta": meta,
        "stats": {
            "meshes": len(meta),
            "vertices": tot_v,
            "triangles": tot_t,
            "raw_kb": round(len(buf) / 1024.0, 1),
            "gz_kb": round(len(gz) / 1024.0, 1),
            "b64_kb": round(len(b64) / 1024.0, 1),
        },
    }


def main() -> None:
    scene = build_xl_scene_meshes()
    b64, info = pack_scene_b64(scene)

    # Adapt Compact's battle-tested WebGL1 template cleanly for XL's exact geometry, 3:1 elevation gear,
    # Ø520mm platter, R=415mm arm arc, Z_piv=135mm, and wider studio camera distance!
    html = compact_sim.HTML_TEMPLATE
    replacements = [
        ("OrbitScan AutoRig v3.0 Studio Edition — Real-CAD 3D WebGL Scan Simulation",
         "OrbitScan AutoRig XL (450 mm) — Real-CAD 3D WebGL Scan Simulation"),
        ("AutoRig v3.0 Studio Edition", "AutoRig XL · 450 mm Edition"),
        ("184×184mm Mat", "Ø520mm XL Platter · Ø450mm Zone"),
        ("let camDist = 660;", "let camDist = 1480;"),
        ("let camTarget = [12, 0, 82];", "let camTarget = [0, 0, 138];"),
        ("camDist = 660; camTarget = [12, 0, 82];", "camDist = 1480; camTarget = [0, 0, 138];"),
        ("camDist = Math.max(320, Math.min(1250, camDist", "camDist = Math.max(650, Math.min(2600, camDist"),
        ("for (let v = -280; v <= 280; v += 40)", "for (let v = -480; v <= 480; v += 60)"),
        ("gVerts.push(v, -280, -0.3,  v, 280, -0.3);", "gVerts.push(v, -480, -0.3,  v, 480, -0.3);"),
        ("gVerts.push(-280, v, -0.3,  280, v, -0.3);", "gVerts.push(-480, v, -0.3,  480, v, -0.3);"),
        ("aVerts.push(-195*Math.cos(r0), 0, 88 + 195*Math.sin(r0));",
         "aVerts.push(-415*Math.cos(r0), 0, 135 + 415*Math.sin(r0));"),
        ("aVerts.push(-195*Math.cos(r1), 0, 88 + 195*Math.sin(r1));",
         "aVerts.push(-415*Math.cos(r1), 0, 135 + 415*Math.sin(r1));"),
        ("const mYoke = mat4Mul(mat4Translate(0, 0, 88.0), mat4Mul(mat4RotY(elevRad), mat4Translate(0, 0, -88.0)));",
         "const mYoke = mat4Mul(mat4Translate(0, 0, 135.0), mat4Mul(mat4RotY(elevRad), mat4Translate(0, 0, -135.0)));"),
        ("const lx0 = -178.0, ly0 = 16.0, lz0 = 0.0;", "const lx0 = -402.0, ly0 = 54.0, lz0 = 16.0;"),
        ("const lensW = [lx0 * cE + lz0 * sE, ly0, 88.0 - lx0 * sE + lz0 * cE];",
         "const lensW = [lx0 * cE + lz0 * sE, ly0, 135.0 - lx0 * sE + lz0 * cE];"),
        ("const tPts = [[-64,-64],[64,-64],[64,64],[-64,64]].map(([px, py]) => [",
         "const tPts = [[-190,-190],[190,-190],[190,190],[-190,190]].map(([px, py]) => ["),
        ("const proj = mat4Perspective(34 * Math.PI / 180, aspect, 10, 3500);",
         "const proj = mat4Perspective(34 * Math.PI / 180, aspect, 20, 6500);"),
    ]
    for old, new in replacements:
        html = html.replace(old, new)

    html = html.replace("__MESH_META_JSON__", json.dumps(info["meta"], separators=(",", ":")))
    html = html.replace("__MESH_B64__", b64)
    OUT_HTML.write_text(html, encoding="utf-8")
    print(json.dumps({
        "html_path": OUT_HTML.relative_to(REPO_ROOT).as_posix(),
        "html_kb": round(OUT_HTML.stat().st_size / 1024.0, 1),
        **info["stats"],
    }, indent=2))


if __name__ == "__main__":
    main()
