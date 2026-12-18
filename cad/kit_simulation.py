#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Assembly, motion and completeness simulation for the four OrbitScan print kits.

The parts are read from the shipped print files, not from the generators. Each one is moved to its place in the
assembly by a rigid motion only, so a part that could only fit if it were mirrored or rescaled fails here.

What is checked for every kit:
  - contents: the `.3mf` plates hold every printed part and at least the number of pins the joints need
  - placement: every print file is a rigid copy of a part in the assembly
  - fits: no two parts overlap, and nothing that must slide together is tighter than 0.10 mm
  - pins: each pin sits free in its joint, its head stops on one side and its barb on the other, and there is room to push it in
  - assembly: the platter, every wedge and every roller can be moved into place along a straight path
  - motion: the platter over 360° and the arm over its range, with the platter and arm pushed to the limit of their play
  - locks: the tilt lock goes in at 15/30/45/60° and stops the arm both ways
  - loads: arm torque, stress in the lock pin, tipping of the rig, tipping of the platter

This is geometry and hand-calculation, not a physical test. It cannot see layer adhesion, warping or printer calibration.

    .venv/bin/python cad/kit_simulation.py                # all four kits
    .venv/bin/python cad/kit_simulation.py --kit xl_manual_zero_hw --step 1
"""

from __future__ import annotations

import argparse
import itertools
import math
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import manifold3d as m3d
import numpy as np
import trimesh

CAD_DIR = Path(__file__).resolve().parent
REPO_ROOT = CAD_DIR.parent
for _p in (REPO_ROOT, CAD_DIR / "motorized_rig", CAD_DIR / "autorig_xl"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_autorig_xl as xg  # noqa: E402
import generate_motorized_rig as cg  # noqa: E402

from cad.build_print_plates import DEFAULT_OUT_DIR, load_variant_parts  # noqa: E402

KITS = ("compact_manual_zero_hw", "xl_manual_zero_hw", "compact_motorized", "xl_motorized")
PLA_G_PER_MM3 = 1.24e-3
FILL = 0.50          # share of the solid volume that is plastic at 4 walls / 20 % infill
G = 9.81
CONTACT_TOL = 0.02   # mm³ of overlap that counts as touching, from mesh rounding


@dataclass
class Check:
    name: str
    passed: bool
    measured: str
    requirement: str


@dataclass
class KitReport:
    kit_id: str
    checks: List[Check] = field(default_factory=list)

    def add(self, name: str, passed: bool, measured: str, requirement: str) -> None:
        self.checks.append(Check(name, bool(passed), measured, requirement))

    @property
    def failures(self) -> List[Check]:
        return [c for c in self.checks if not c.passed]


@dataclass
class Pin:
    kind: str
    solid: m3d.Manifold
    direction: np.ndarray     # the way it is pushed in
    head: np.ndarray          # centre of the head's outer face
    joint: str
    stage: int                # assembly stage in which it goes in
    barbed: bool = True


# ─────────────────────────────────────────────────────────────────────────────
# Geometry helpers
# ─────────────────────────────────────────────────────────────────────────────


def _rotations() -> List[np.ndarray]:
    """The 24 right-handed axis rotations."""
    out = []
    for perm in itertools.permutations(range(3)):
        for signs in itertools.product((1.0, -1.0), repeat=3):
            r = np.zeros((3, 3))
            for i, (p, s) in enumerate(zip(perm, signs, strict=True)):
                r[i, p] = s
            if np.linalg.det(r) > 0:
                out.append(r)
    return out


ROTATIONS = _rotations()


def moved(mf: m3d.Manifold, r: np.ndarray, t: Sequence[float] = (0.0, 0.0, 0.0)) -> m3d.Manifold:
    return mf.transform(np.hstack([r, np.asarray(t, dtype=float).reshape(3, 1)]))


def axis_rot(axis: str, deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array(
        {"x": [[1, 0, 0], [0, c, -s], [0, s, c]], "y": [[c, 0, s], [0, 1, 0], [-s, 0, c]], "z": [[c, -s, 0], [s, c, 0], [0, 0, 1]]}[axis],
        dtype=float,
    )


def overlap(a: m3d.Manifold, b: m3d.Manifold) -> float:
    ba, bb = a.bounding_box(), b.bounding_box()
    if any(ba[i + 3] <= bb[i] or bb[i + 3] <= ba[i] for i in range(3)):
        return 0.0
    return float((a ^ b).volume())


@lru_cache(maxsize=None)
def load_bodies(path: Path) -> Tuple[m3d.Manifold, ...]:
    """Every separate body in one print file, sorted by size."""
    tm = trimesh.load(str(path), force="mesh")
    whole = m3d.Manifold(m3d.Mesh(vert_properties=np.asarray(tm.vertices, np.float32), tri_verts=np.asarray(tm.faces, np.uint32)))
    return tuple(sorted(whole.decompose(), key=lambda b: -b.volume()))


def place(print_body: m3d.Manifold, target: m3d.Manifold) -> Optional[m3d.Manifold]:
    """Move a print body onto its place in the assembly with a rotation and a shift, or return None if it cannot fit."""
    tb = np.array(target.bounding_box())
    vol = target.volume()
    if abs(print_body.volume() - vol) > 0.002 * vol + 0.5:
        return None
    for r in ROTATIONS:
        m = moved(print_body, r)
        mb = np.array(m.bounding_box())
        if np.max(np.abs((mb[3:] - mb[:3]) - (tb[3:] - tb[:3]))) > 0.03:
            continue
        m = m.translate(list((tb[:3] + tb[3:] - mb[:3] - mb[3:]) / 2.0))
        if (m ^ target).volume() > 0.998 * vol:
            return m
    return None


def swept(mf: m3d.Manifold, others: m3d.Manifold, direction: np.ndarray, distance: float, step: float) -> float:
    """Largest overlap while a part is drawn straight out of the assembly."""
    worst = 0.0
    for s in np.arange(0.0, distance + 1e-6, step):
        worst = max(worst, overlap(mf.translate(list(direction * s)), others))
    return worst


def tilt(mf: m3d.Manifold, deg: float, pivot_z: float, dy: float = 0.0) -> m3d.Manifold:
    return mf.translate([0.0, dy, -pivot_z]).rotate([0.0, deg, 0.0]).translate([0.0, 0.0, pivot_z])


def mass_props(mf: m3d.Manifold) -> Tuple[float, np.ndarray]:
    tm = cg.manifold_to_trimesh(mf)
    return float(mf.volume()) * PLA_G_PER_MM3 * FILL, np.asarray(tm.center_mass)


# ─────────────────────────────────────────────────────────────────────────────
# Assemblies: part targets, then the print files placed onto them
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Assembly:
    kit_id: str
    parts: Dict[str, m3d.Manifold]        # placed from the print files
    stage: Dict[str, int]                 # assembly stage of each part
    pins: List[Pin]
    platter: List[str]                    # part names that turn
    arm: List[str]                        # part names that tilt
    pivot_z: float
    arm_r: float
    phone: m3d.Manifold
    unplaced: List[str]

    def union(self, names: Sequence[str]) -> m3d.Manifold:
        return cg.union_all([self.parts[n] for n in names])

    @property
    def fixed(self) -> List[str]:
        return [n for n in self.parts if n not in self.platter and n not in self.arm]


def _pin(kind: str, body: m3d.Manifold, dia: float, rots: Sequence[Tuple[str, float]], at: Sequence[float], joint: str, stage: int, barbed: bool = True) -> Pin:
    """Pins are modelled lying on Z=0 with the head seat at X=0 and the tip towards +X."""
    r = np.eye(3)
    for ax, deg in rots:
        r = axis_rot(ax, deg) @ r
    centred = body.translate([0.0, 0.0, -(dia / 2.0) * math.cos(math.radians(22.5))])
    head_x = centred.bounding_box()[0]
    return Pin(kind, moved(centred, r, at), r @ np.array([1.0, 0.0, 0.0]), r @ np.array([head_x, 0.0, 0.0]) + np.asarray(at, float), joint, stage, barbed)


def _clip_targets(rail_h: float, spots, along_x: bool, at: Sequence[float], length: float = 14.0) -> Dict[str, Tuple[str, m3d.Manifold]]:
    """Phone clips in the cradle's own frame, then moved with the cradle into the assembly."""
    clip = cg.build_phone_clip(rail_h, length).rotate([90.0, 0.0, 0.0]).translate([0.0, length / 2.0, 0.0])  # rail height up, rail along Y
    out = {}
    for i, (side, dist) in enumerate(spots):
        m = clip.translate([43.0, 0.0, 0.0])
        m = m.rotate([0.0, 0.0, 180.0]) if side < 0 else m
        m = m.rotate([0.0, 0.0, 90.0]).translate([dist, 0.0, 0.0]) if along_x else m.translate([0.0, dist, 0.0])
        out[f"phone clip {i + 1}"] = ("19_phone_clips_x4.stl", m.rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate(list(at)))
    return out


def _kit_files(kit_id: str) -> Dict[str, Any]:
    return {p.filename: p for p in load_variant_parts(kit_id)}


def _place_all(kit_id: str, targets: Dict[str, Tuple[str, m3d.Manifold]]) -> Tuple[Dict[str, m3d.Manifold], List[str]]:
    files = _kit_files(kit_id)
    out: Dict[str, m3d.Manifold] = {}
    missing: List[str] = []
    used: Counter = Counter()
    for name, (fname, target) in targets.items():
        spec = files.get(fname)
        placed = None
        if spec is not None:
            for body in load_bodies(spec.stl_path):
                placed = place(body, target)
                if placed is not None:
                    break
        if placed is None:
            missing.append(f"{name} <- {fname}")
        else:
            out[name] = placed
            used[fname] += 1
    for fname, n in used.items():
        have = files[fname].qty * len(load_bodies(files[fname].stl_path))
        if n > have:
            missing.append(f"{fname}: {n} needed, {have} printed")
    return out, missing


def _bodies(mf: m3d.Manifold, key) -> List[m3d.Manifold]:
    """Split an assembled group into its parts in a fixed order."""
    return sorted(mf.decompose(), key=lambda b: key(np.array(b.bounding_box())))


def assemble_compact(kit_id: str) -> Assembly:
    P = cg.PARAMS
    z_piv, y_out = P["pivot_z"], P["servo_tower_outer_y"]
    motor = kit_id == "compact_motorized"
    bush, _ = cg.build_zero_hw_608_bushings()
    rail_r, _, rail_l, _ = cg.build_outrigger_rails()
    xb = _bodies(cg.build_yoke_crossbar_halves()[0], lambda b: b[1])
    T: Dict[str, Tuple[str, m3d.Manifold]] = {
        "pedestal": ("01_pedestal_base.stl", cg.build_pedestal_base()),
        "rail+": ("04a_outrigger_rail_right.stl", rail_r),
        "rail-": ("04a_outrigger_rail_left.stl", rail_l),
        "tower-": ("04b_tower_servo.stl", cg.build_tower_servo()[0]),
        "tower+": ("04c_tower_idler.stl", cg.build_tower_idler()[0]),
        "glide ring": ("15_zero_hw_glide_ring_r64.stl", cg.build_zero_hw_glide_ring_r64().translate([0.0, 0.0, P["ball_center_z"] - 3.18])),
        "bushing platter": ("16_zero_hw_608_bushing_x2.stl", bush.translate([0.0, 0.0, P["bearing_shoulder_z"] + 0.05])),
        "bushing tilt": ("16_zero_hw_608_bushing_x2.stl", bush.rotate([-90.0, 0.0, 0.0]).translate([0.0, 146.1, z_piv])),
        "platter": ("02_geared_platter.stl", cg.build_geared_platter()[0]),
        "arm-": ("05a_yoke_arm_servo.stl", cg.build_yoke_arm_servo()[0]),
        "arm+": ("05b_yoke_arm_idler.stl", cg.build_yoke_arm_idler()[0]),
        "spacer": ("05d_idler_spacer_8mm.stl", cg.build_idler_spacer_8mm()[0]),
        "crossbar a": ("05c_yoke_crossbar_half_x2.stl", xb[0]),
        "crossbar b": ("05c_yoke_crossbar_half_x2.stl", xb[1]),
        "cradle": ("06_iphone_cradle_magsafe.stl", cg.build_iphone_cradle()[0]),
        **_clip_targets(21.0, cg.PHONE_CLIP_SPOTS, False, (-P["arm_radius_mm"], 0.0, z_piv), cg.PHONE_CLIP_LENGTH),
    }
    stage = {"glide ring": 2, "bushing platter": 2, "platter": 3, "bushing tilt": 4, "arm-": 5, "arm+": 5, "spacer": 5, "crossbar a": 5, "crossbar b": 5, "cradle": 6}
    if motor:
        T.update({
            "bridge": ("01b_stepper_bridge_plate.stl", cg.build_stepper_bridge_plate()[0]),
            "shroud": ("13_pinion_gear_shroud.stl", cg.build_pinion_gear_shroud()[0]),
            "servo cap": ("14_servo_rear_cap.stl", cg.build_servo_rear_cap()[0]),
            "pod": ("07_electronics_pod.stl", cg.build_electronics_pod()[0]),
            "pod lid": ("12_electronics_pod_lid.stl", cg.build_electronics_pod_lid()[0]),
            "halo": ("11_optical_led_ring_mount.stl", cg.build_optical_led_ring_mount()[0]),
        })
        stage["halo"] = 6
    else:
        T["pivot block"] = ("17_manual_servo_bay_adapter.stl", cg.build_manual_servo_bay_adapter()[0])
        stage["pivot block"] = 4
    parts, missing = _place_all(kit_id, T)

    sp = cg._build_manual_tilt_subparts()
    pins: List[Pin] = []
    up = [("y", -90.0)]
    for sy in (-1.0, 1.0):
        for bx in P["pedestal_ear_xs"]:
            for by in P["pedestal_ear_ys"]:
                pins.append(_pin("m4_14", sp["m4_14"], 4.0, up, (bx, sy * by, 3.9), "pedestal-rail", 1))
        for bx in P["tower_foot_xs"]:
            for by in P["tower_foot_ys"]:
                pins.append(_pin("m4_21", sp["m4_21"], 4.0, up, (bx, sy * by, 4.8), "rail-tower", 1))
    pins.append(_pin("center_pin", sp["center_pin"], 4.0, [("y", 90.0)], (0.0, 0.0, P["platter_top_z"]), "platter hold-down", 3))
    xf, zo, r = P["arm_radius_mm"], P["crossbar_bolt_z_off"], [("z", 180.0)]
    for dz in (-zo, zo):
        for y in (-12.0, 12.0):
            pins.append(_pin("m4_lap", sp["m4_lap"], 4.0, r, (-xf, y, z_piv + dz), "crossbar lap", 5))
    pins.extend(_compact_yoke_pins(sp, z_piv))
    pins.append(_pin("m8_pin", sp["m8_pin"], 7.9, [("z", 90.0)], (0.0, 128.0, z_piv), "tilt pivot +Y", 7))
    if not motor:
        y_rear = y_out - 6.0
        for bx in (-14.75, 34.75):
            for dz in (-5.0, 5.0):
                pins.append(_pin("m3_16", sp["m3_16"], 3.02, [("z", 90.0)], (bx, y_rear, z_piv + dz), "pivot block-tower", 4))
        pins.append(_pin("tilt_pivot", sp["tilt_pivot"], 6.1, [("z", 90.0)], (0.0, y_rear, z_piv), "tilt pivot -Y", 7))
    parts_w = sp["m8_washer"].rotate([-90.0, 0.0, 0.0]).translate([0.0, 152.6, z_piv])
    parts["m8 washer"], stage["m8 washer"] = parts_w, 5
    phone = m3d.Manifold.cube([83.0, 168.0, 13.0], center=True).translate([0.0, -7.5, 12.2]).rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate([-xf, 0.0, z_piv])
    arm = [n for n in ("arm-", "arm+", "spacer", "crossbar a", "crossbar b", "cradle", "halo", *(f"phone clip {i}" for i in range(1, 5))) if n in parts]
    stage.update({n: 8 for n in parts if n.startswith("phone clip")})
    return Assembly(kit_id, parts, {n: stage.get(n, 1) for n in parts}, pins, ["platter"], arm, z_piv, xf, phone, missing)


def _compact_yoke_pins(sp: Dict[str, m3d.Manifold], z_piv: float) -> List[Pin]:
    """Cradle and arm pins go in from the phone side; the joints are stacked along X."""
    xf, zo = cg.PARAMS["arm_radius_mm"], cg.PARAMS["crossbar_bolt_z_off"]
    out = []
    for sy in (-1.0, 1.0):
        for dz in (-zo, zo):
            out.append(_pin("m4_18", sp["m4_18"], 4.0, [("z", 180.0)], (-xf + CRADLE_SEAT, sy * 58.0, z_piv + dz), "cradle-crossbar", 6))
            out.append(_pin("m4_20", sp["m4_20"], 4.0, [], (-xf - 10.0, sy * 122.0, z_piv + dz), "arm-crossbar", 5))
    return out


CRADLE_SEAT = 8.0  # thickness of the cradle ears


def assemble_xl(kit_id: str) -> Assembly:
    X, P = xg.XL_PARAMS, cg.PARAMS
    z_piv, arm_r = X["pivot_z"], X["arm_radius_mm"]
    y_w = X["pivot_washer_out_y"]          # outer face of both pivot washers
    y_arm = X["arm_y_outer"]  # outer face of the arms, where the lap pin heads sit
    motor = kit_id == "xl_motorized"
    bush, _ = cg.build_zero_hw_608_bushings()
    rails_in, _, rails_out, _ = xg.build_xl_outrigger_rails()
    ri, ro = _bodies(rails_in, lambda b: b[1]), _bodies(rails_out, lambda b: b[1])
    pods = _bodies(xg.build_xl_perimeter_roller_pods()[0], lambda b: (b[0] > 0, b[1] > 0))
    arms = _bodies(xg.build_xl_yoke_arm_segments()[0], lambda b: (b[1] > 0, -b[3]))
    xb = _bodies(xg.build_xl_crossbar_3piece()[0], lambda b: b[1])
    wedge, key = xg.build_xl_platter_rim_wedge()[0], xg.build_xl_platter_seam_key()[0]
    T: Dict[str, Tuple[str, m3d.Manifold]] = {
        "pedestal": ("01_pedestal_base.stl", cg.build_pedestal_base()),
        "rail in-": ("04a1_xl_rail_inner_x2.stl", ri[0]),
        "rail in+": ("04a1_xl_rail_inner_x2.stl", ri[1]),
        "rail out-": ("04a2_xl_rail_outer_x2.stl", ro[0]),
        "rail out+": ("04a2_xl_rail_outer_x2.stl", ro[1]),
        "tower-": ("04b_xl_tower_stepper_pg.stl", xg.build_xl_tower_stepper_pg()[0]),
        "tower+": ("04c_xl_tower_idler.stl", xg.build_xl_tower_idler()[0]),
        "glide ring": ("15_zero_hw_glide_ring_r64.stl", cg.build_zero_hw_glide_ring_r64().translate([0.0, 0.0, P["ball_center_z"] - 3.18])),
        "bushing platter": ("16_zero_hw_608_bushing_x2.stl", bush.translate([0.0, 0.0, P["bearing_shoulder_z"] + 0.05])),
        "bushing tilt+": ("16_zero_hw_608_bushing_x2.stl", bush.rotate([-90.0, 0.0, 0.0]).translate([0.0, 300.5, z_piv])),
        "hub": ("02a_xl_platter_hub_82t.stl", xg.build_xl_platter_hub_82t()[0]),
        "cap": ("02c_xl_platter_center_cap.stl", xg.build_xl_platter_center_cap()[0]),
        "arm hub-": ("05a_xl_yoke_arm_inner.stl", arms[0]), "arm mid-": ("05b_xl_arm_mid_x2.stl", arms[1]), "arm tip-": ("05c_xl_arm_tip_x2.stl", arms[2]),
        "arm hub+": ("05a2_xl_arm_hub_idler.stl", arms[3]), "arm mid+": ("05b_xl_arm_mid_x2.stl", arms[4]), "arm tip+": ("05c_xl_arm_tip_x2.stl", arms[5]),
        "crossbar end-": ("05h_xl_crossbar_end_x2.stl", xb[0]), "crossbar mid": ("05g_xl_crossbar_center.stl", xb[1]), "crossbar end+": ("05h_xl_crossbar_end_x2.stl", xb[2]),
        "aim plate": ("22_xl_aim_plate.stl", xg.build_xl_aim_plate()[0]),
        "cradle": ("06_xl_iphone_cradle_landscape.stl", xg.build_xl_iphone_cradle_landscape()[0]),
        **{f"aim {kind} {i + 1}": ("23_xl_aim_screw_set.stl", pair[k]) for i, pair in enumerate(xg.xl_aim_screws()) for k, kind in enumerate(("stud", "knob"))},
        **_clip_targets(23.0, xg.XL_PHONE_CLIP_SPOTS, True, (xg.xl_cradle_back_x(), 0.0, z_piv)),
        "pivot washer+": ("21_xl_pivot_washers.stl", xg.build_xl_pivot_washer("04c").rotate([90.0, 0.0, 0.0]).translate([0.0, y_w, z_piv])),
    }
    if not motor:  # the gearbox takes this side in the motor build
        T["bushing tilt-"] = ("16_zero_hw_608_bushing_x2.stl", bush.rotate([90.0, 0.0, 0.0]).translate([0.0, -301.1, z_piv]))
        T["pivot washer-"] = ("21_xl_pivot_washers.stl", xg.build_xl_pivot_washer("04b").rotate([-90.0, 0.0, 0.0]).translate([0.0, -y_w, z_piv]))
    stage = {"glide ring": 2, "bushing platter": 2, "hub": 3, "cap": 4, "bushing tilt-": 5, "bushing tilt+": 5, "pivot washer-": 8, "pivot washer+": 8}
    for n, body in zip(("pod --", "pod -+", "pod +-", "pod ++"), pods, strict=True):
        right = place(load_bodies(CAD_DIR / "autorig_xl/stl/04d_xl_perimeter_roller_pod_right_x2.stl")[0], body)
        T[n] = (f"04d_xl_perimeter_roller_pod_{'right' if right is not None else 'left'}_x2.stl", body)
    if motor:
        pod_print, lid_print = cg.build_electronics_pod()[1], cg.build_electronics_pod_lid()[1]
        T.update({
            "bridge": ("01b_stepper_bridge_plate.stl", cg.build_stepper_bridge_plate()[0]),
            "shroud": ("13_pinion_gear_shroud.stl", cg.build_pinion_gear_shroud()[0]),
            "pod arm": ("07b_xl_pod_extension_arm.stl", xg.build_xl_pod_extension_arm()[0]),
            "pod": ("07_electronics_pod.stl", pod_print.translate([X["pod_world_x"], 0.0, 0.0])),
            "pod lid": ("12_electronics_pod_lid.stl", lid_print.translate([0.0, 0.0, -4.6]).rotate([180.0, 0.0, 0.0]).translate([X["pod_world_x"] + 35.0, 0.0, P["pod_height_mm"] + 0.1])),
            "motor collar": ("14_xl_nema17_rear_collar.stl", xg.build_xl_nema17_rear_collar()[0]),
            "halo": ("11_xl_optical_led_ring_mount.stl", xg.build_xl_optical_led_ring_mount()[0]),
        })
        stage["halo"] = 6
    parts, missing = _place_all(kit_id, T)

    # Eight wedges and keys: the print file is checked against the part at 0°, then turned to its station
    files = _kit_files(kit_id)
    for label, fname, target, n_stage in (("wedge", "02b_xl_platter_rim_wedge_x8.stl", wedge, 3), ("key", "02d_xl_platter_seam_key_x8.stl", key.rotate([0.0, 0.0, -22.5]), 3)):
        body = place(load_bodies(files[fname].stl_path)[0], target) if fname in files else None
        if body is None or files[fname].qty < 8:
            missing.append(f"{label} <- {fname}")
            continue
        for i in range(8):
            parts[f"{label} {i + 1}"] = body.rotate([0.0, 0.0, 45.0 * i + (22.5 if label == "key" else 0.0)])
            stage[f"{label} {i + 1}"] = n_stage
    # Six rollers at the middle size, resting on their axles the way they sit under load
    rollers = load_bodies(files["04e_xl_roller_set.stl"].stl_path) if "04e_xl_roller_set.stl" in files else ()
    wheel = next((b for w in (xg.build_xl_roller_wheel(22.0),) for b in (place(r, w) for r in rollers) if b is not None), None)
    axle = next((b for w in (xg.build_xl_roller_axle(),) for b in (place(r, w) for r in rollers) if b is not None), None)
    if wheel is None or axle is None:
        missing.append("rollers <- 04e_xl_roller_set.stl")
    else:
        for i, (x, y, d) in enumerate(xg.roller_stations()):
            parts[f"roller {i + 1}"] = wheel.translate([0.0, 0.0, -4.5]).rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, d - 90.0]).translate([x, y, X["roller_axle_z"] - 0.38])
            stage[f"roller {i + 1}"] = 2

    f = xg._xl_fasteners()
    pins: List[Pin] = []
    up, down = [("y", -90.0)], [("y", 90.0)]
    for sx, sy in itertools.product((-1.0, 1.0), repeat=2):
        for by in P["pedestal_ear_ys"]:
            pins.append(_pin("m4_14", f["m4_14"], 4.0, up, (sx * 24.0, sy * by, 3.97), "pedestal-rail", 1))
        for by in X["rail_lap_bolt_ys"]:
            pins.append(_pin("m4_14", f["m4_14"], 4.0, up, (sx * 25.0, sy * by, 3.97), "rail lap", 1))
        for hx, by in itertools.product((44.0, 78.0), (97.5, 117.5)):
            pins.append(_pin("m4_14", f["m4_14"], 4.0, up, (sx * hx, sy * by, 3.97), "rail-pod", 1))
        for by in X["tower_foot_ys"]:
            pins.append(_pin("m4_23", f["m4_23"], 4.0, up, (sx * 32.0, sy * by, 4.57), "rail-tower", 1))
    axle_pin = xg.build_xl_roller_axle()
    for _x, _y, d in xg.roller_stations():
        r_head = X["roller_r"] + 11.2
        at = (r_head * math.cos(math.radians(d)), r_head * math.sin(math.radians(d)), X["roller_axle_z"] - 0.11)  # resting in the fork
        pins.append(_pin("roller axle", axle_pin, X["roller_axle_dia"], [("z", d + 180.0)], at, "roller axle", 2))
    zt = X["platter_top_z"]
    for i in range(8):
        for off in (-11.25, 11.25):
            a = math.radians(i * 45.0 + off)
            pins.append(_pin("deck_flush", f["deck_flush"], 4.0, down, (97.0 * math.cos(a), 97.0 * math.sin(a), zt), "wedge-hub", 4))
        for (r, so), sg in itertools.product(X["seam_key_pins"], (-1.0, 1.0)):
            a = math.radians(22.5 + 45.0 * i)
            pins.append(_pin("deck_flush", f["deck_flush"], 4.0, down, (r * math.cos(a) - sg * so * math.sin(a), r * math.sin(a) + sg * so * math.cos(a), zt), "wedge-key", 4))
    for i in range(4):
        pins.append(_pin("deck_flush", f["deck_flush"], 4.0, down, (40.0 * math.cos(i * math.pi / 2), 40.0 * math.sin(i * math.pi / 2), zt), "cap-hub", 4))
    pins.append(_pin("center_pin", f["center_pin"], 4.0, down, (0.0, 0.0, zt), "platter hold-down", 4))
    for sy in (-1.0, 1.0):
        for x, dz in itertools.product(X["arm_lap_bolt_xs"], (-9.0, 9.0)):
            pins.append(_pin("lap_flush", f["lap_flush"], 4.0, [("z", -sy * 90.0)], (x, sy * y_arm, z_piv + dz), "arm lap", 6))
        for y, dz in itertools.product((68.0, 88.0), (-10.0, 10.0)):
            pins.append(_pin("lap_flush", f["lap_flush"], 4.0, [("z", 180.0)], (-415.2, sy * y, z_piv + dz), "crossbar lap", 6))
        for dz in (-10.0, 10.0):
            pins.append(_pin("m4_23", f["m4_23"], 4.0, [], (-425.2, sy * 256.0, z_piv + dz), "arm-crossbar", 6))
        for dz in (-17.0, 17.0):
            at = (xg.xl_cradle_back_x() - xg.XL_AIM["gap"] + xg.XL_AIM["web"], sy * 17.0, z_piv + dz)
            pins.append(_pin("m4_14", f["m4_14"], 4.0, [("z", 180.0)], at, "plate-crossbar", 7))
    pins.append(_pin("pivot_pin", f["pivot_pin"], 7.9, [("z", -90.0)], (0.0, y_w, z_piv), "tilt pivot +Y", 8))
    if not motor:  # the gearbox shaft takes its place in the motor build
        pins.append(_pin("pivot_pin", f["pivot_pin"], 7.9, [("z", 90.0)], (0.0, -y_w, z_piv), "tilt pivot -Y", 8))

    phone = xg.xl_mount_to_world(m3d.Manifold.cube([168.0, 83.0, 13.0], center=True).translate([0.0, 0.0, 14.2]))
    turns = [n for n in parts if n in ("hub", "cap") or n.startswith(("wedge", "key"))]
    tilts = [n for n in parts if n.startswith(("arm ", "crossbar", "phone clip", "aim ")) or n in ("cradle", "halo")]
    for n in tilts:
        # Plate 22 is pinned on first; the cradle, its studs and knobs and the light ring follow
        stage[n] = 9 if n.startswith("phone clip") else 7 if n == "aim plate" else 8 if n.startswith("aim ") or n in ("halo", "cradle") else 6
    return Assembly(kit_id, parts, {n: stage.get(n, 1) for n in parts}, pins, turns, tilts, z_piv, arm_r, phone, missing)


# ─────────────────────────────────────────────────────────────────────────────
# Checks
# ─────────────────────────────────────────────────────────────────────────────


def pin_library(kit_id: str) -> Tuple[str, Dict[str, m3d.Manifold], Dict[str, Tuple[int, int, str]]]:
    if kit_id.startswith("xl"):
        return "18_xl_fastener_kit.stl", xg._xl_fasteners(), xg.XL_PIN_SCHEDULE
    return "18_manual_hardware_kit_zero_hw.stl", cg._build_manual_tilt_subparts(), cg.COMPACT_PIN_SCHEDULE


def count_pins(kit_id: str) -> Counter:
    """Identify every loose body in the fastener print file by shape."""
    fname, lib, _ = pin_library(kit_id)
    spec = _kit_files(kit_id).get(fname)
    found: Counter = Counter()
    if spec is None:
        return found
    for body in load_bodies(spec.stl_path):
        found[next((k for k, ref in lib.items() if place(body, ref) is not None), "unknown")] += spec.qty
    return found


def plate_contents(kit_id: str, plates_dir: Path = DEFAULT_OUT_DIR) -> Counter:
    """Count the copies of every part that are really on the shipped `.3mf` plates."""
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    out: Counter = Counter()
    for plate in sorted((plates_dir / kit_id).glob("plate_*.3mf")):
        with zipfile.ZipFile(plate) as zf:
            root = ET.fromstring(zf.read("3D/3dmodel.model"))
        names = {o.get("id"): o.get("name") for o in root.findall("m:resources/m:object", ns)}
        for item in root.findall("m:build/m:item", ns):
            out[f"{names[item.get('objectid')]}.stl"] += 1
    return out


def check_contents(rep: KitReport, asm: Assembly) -> None:
    files = _kit_files(asm.kit_id)
    on_plates = plate_contents(asm.kit_id)
    wrong = [f"{n}: {on_plates.get(n, 0)} on plates, {p.qty} needed" for n, p in files.items() if on_plates.get(n, 0) != p.qty]
    wrong += [f"{n}: not part of this kit" for n in on_plates if n not in files]
    rep.add("Every part is on the print plates", not wrong, "; ".join(wrong[:5]) or f"{sum(on_plates.values())} pieces, {len(files)} different files", "plates match the parts list")
    rep.add("Every printed part fits its place without mirroring", not asm.unplaced, "; ".join(asm.unplaced[:5]) or f"{len(asm.parts)} parts placed", "a rotation and a shift only")
    have, need = count_pins(asm.kit_id), Counter(p.kind for p in asm.pins if p.kind != "roller axle")
    need["lock_pin"] = 2 if asm.kit_id.startswith("xl") else 1
    short = [f"{k}: {have.get(k, 0)} printed, {n} used" for k, n in need.items() if have.get(k, 0) < n]
    if have.get("unknown"):
        short.append(f"{have['unknown']} unknown bodies")
    rep.add("Fastener plate covers every joint", not short, "; ".join(short) or f"{sum(need.values())} used, {sum(have.values())} printed", "at least one pin per hole")


def joined_pairs(asm: Assembly) -> Dict[Tuple[str, str], int]:
    """Parts held together by a pin, with the pin's axis (0, 1 or 2)."""
    out: Dict[Tuple[str, str], int] = {}
    for p in asm.pins:
        ax = int(np.argmax(np.abs(p.direction)))
        side = np.eye(3)[(ax + 1) % 3]
        hit = [n for n, m in asm.parts.items() if overlap(p.solid.translate(list(side * 0.7)), m) > 0.5]
        out.update({pair: ax for pair in itertools.combinations(hit, 2)})
    return out


def travel(a: m3d.Manifold, b: m3d.Manifold, d: np.ndarray, limit: float = 0.5) -> float:
    """How far `b` can move along `d` before it runs into `a`."""
    if overlap(a, b.translate(list(d * limit))) <= CONTACT_TOL:
        return limit
    lo, hi = 0.0, limit
    for _ in range(7):
        mid = (lo + hi) / 2.0
        if overlap(a, b.translate(list(d * mid))) > CONTACT_TOL:
            hi = mid
        else:
            lo = mid
    return lo


# Parts of the XL phone mount that the knobs pull into cone seats
AIM_SEATS = ({"aim plate", "cradle"}, {"aim stud", "cradle"}, {"aim knob", "aim plate"})


def check_fits(rep: KitReport, asm: Assembly, min_play: float = 0.20, min_butt: float = 0.15) -> None:
    names = list(asm.parts)
    clashes, tight, seen = [], [], []
    pinned = joined_pairs(asm)
    for a, b in itertools.combinations(names, 2):
        A, B = asm.parts[a], asm.parts[b]
        ov = overlap(A, B)
        if ov > CONTACT_TOL:
            clashes.append(f"{a} / {b}: {ov:.2f} mm³")
            continue
        if A.min_gap(B, 0.5) >= 0.5:
            continue
        for ax in range(3):
            d = np.eye(3)[ax]
            if "glide ring" in (a, b):
                continue  # rides in a V groove, so it centres itself
            if {a.rstrip(" 1234"), b.rstrip(" 1234")} in AIM_SEATS:
                continue  # round faces pulled into cones by the knobs, so they centre themselves too
            fwd, back = travel(A, B, d), travel(A, B, -d)
            if fwd < 0.5 and back < 0.5:
                seen.append((fwd + back, f"{a} / {b}"))      # one part sits inside the other: total play
                if fwd + back < min_play - 0.01:
                    tight.append(f"{a} / {b}: {fwd + back:.2f} mm of play")
            elif pinned.get((a, b), ax) != ax and min(fwd, back) < min_butt - 0.01:
                tight.append(f"{a} / {b}: {min(fwd, back):.2f} mm between butted ends")  # pins fix the position, so ends must not touch
    rep.add("No two parts overlap", not clashes, "; ".join(clashes[:6]) or f"{len(names)} parts, all pairs clear", "0 mm³")
    seen.sort()
    rep.add("Every joint slides together", not tight, "; ".join(tight[:6]) or "tightest: " + ", ".join(f"{n} {g:.2f} mm" for g, n in seen[:3]), f">= {min_play:.2f} mm of play, >= {min_butt:.2f} mm between pinned ends")


def check_phone_aim(rep: KitReport, asm: Assembly, step: float) -> None:
    """Aim the phone to every limit and corner, with the printed parts, through the whole arm tilt."""
    lim = xg.XL_AIM["max_deg"]
    b = np.array(asm.phone.bounding_box())
    x_mid, y_mid = (b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0
    load = asm.phone + m3d.Manifold.cube([4.5, 46.0, 78.0], center=True).translate([b[3] + 2.25, b[4] - 26.0, asm.pivot_z])
    load = load + m3d.Manifold.cube([10.0, 32.0, 14.0], center=True).translate([x_mid, y_mid - 100.0, asm.pivot_z])
    clips = [n for n in asm.parts if n.startswith("phone clip")]
    rides = asm.parts["cradle"] + asm.union(clips) + load
    pins = cg.union_all([p.solid for p in asm.pins if p.joint == "plate-crossbar"])
    still = asm.union([n for n in asm.arm if n != "cradle" and n not in clips and not n.startswith(("aim stud", "aim knob"))]) + pins
    machine = asm.union([n for n in asm.fixed if not n.startswith("bushing tilt")]) + asm.union(asm.platter)
    worst, where, low = 0.0, "", 999.0
    for up, side in itertools.product((-lim, 0.0, lim), repeat=2):
        aimed = xg.xl_aim_world(rides, up, side)
        screws = cg.union_all([m for pair in xg.xl_aim_screws(up, side) for m in pair])
        hits = [overlap(aimed, still), overlap(screws, still + aimed)]
        for deg in np.arange(15.0, 65.0 + 1e-6 if asm.kit_id.endswith("motorized") else 60.0 + 1e-6, max(step, 5.0)):
            at = tilt(aimed + screws, float(deg), asm.pivot_z)
            hits.append(overlap(at, machine))
            low = min(low, at.bounding_box()[2])
        if max(hits) > worst:
            worst, where = max(hits), f" at {up:+.0f}° up, {side:+.0f}° sideways"
    rep.add("Phone aims 4° up, down, left and right", worst <= 0.05 and low >= 2.0, f"{worst:.3f} mm³{where}, lowest point {low:.1f} mm up", "0 mm³ in every corner with phone, clips and cable, >= 2 mm off the desk")


def radial_play(a: m3d.Manifold, b: m3d.Manifold) -> float:
    """Half the sideways play between a shaft and the part round it."""
    return (travel(a, b, np.array([1.0, 0.0, 0.0])) + travel(a, b, np.array([-1.0, 0.0, 0.0]))) / 2.0


def check_pins(rep: KitReport, asm: Assembly) -> None:
    clash, loose, blocked = [], [], []
    whole = cg.union_all(list(asm.parts.values()))
    for i, p in enumerate(asm.pins):
        tag = f"{p.joint} at ({p.head[0]:.0f}, {p.head[1]:.0f}, {p.head[2]:.0f})"
        near = whole ^ _around(p.solid, 12.0)
        if overlap(p.solid, near) > CONTACT_TOL:
            clash.append(f"{tag}: {overlap(p.solid, near):.2f} mm³")
        for j in range(i):
            if overlap(p.solid, asm.pins[j].solid) > CONTACT_TOL:
                clash.append(f"{tag} hits {asm.pins[j].joint}")
        # The head must stop it going further and the barb must stop it coming back
        head = overlap(p.solid.translate(list(p.direction * 1.5)), near)
        barb = overlap(p.solid.translate(list(-p.direction * 1.5)), near) if p.barbed else 1.0
        if head < 0.3 or barb < 0.3:
            loose.append(f"{tag}: head {head:.2f}, barb {barb:.2f} mm³")
        # Room for the pin and a fingertip or pusher behind it, with only the parts fitted so far
        fitted = cg.union_all([m for n, m in asm.parts.items() if asm.stage[n] <= p.stage])
        reach = np.ptp(np.array(p.solid.bounding_box()).reshape(2, 3) @ np.abs(p.direction)) + 4.0
        if swept(_shank(p), fitted, -p.direction, reach, 4.0) > CONTACT_TOL:
            blocked.append(tag)
    n = len(asm.pins)
    rep.add("Pins sit free in their joints", not clash, "; ".join(clash[:5]) or f"{n} pins", "0 mm³ overlap")
    rep.add("Pins are held at both ends", not loose, "; ".join(loose[:5]) or f"{n} pins stopped by head and barb", "cannot move 1.5 mm either way")
    rep.add("Pins can be reached and pushed in", not blocked, "; ".join(blocked[:5]) or f"{n} pins with a clear path", "clear path behind the hole at that step")


def _around(mf: m3d.Manifold, margin: float) -> m3d.Manifold:
    b = np.array(mf.bounding_box())
    size = b[3:] - b[:3] + 2 * margin
    return m3d.Manifold.cube(list(size), center=True).translate(list((b[:3] + b[3:]) / 2.0))


def _shank(p: Pin) -> m3d.Manifold:
    """The head end of the pin. It has to travel back along the pin's own line."""
    half = np.abs(p.direction) * 1.0 + 12.0 * (1.0 - np.abs(p.direction))
    return p.solid ^ m3d.Manifold.cube(list(2 * half), center=True).translate(list(p.head))


def check_assembly_path(rep: KitReport, asm: Assembly) -> None:
    bad = []
    up = np.array([0.0, 0.0, 1.0])
    if "wedge 1" in asm.parts:
        for i in range(8):
            rest = asm.union([n for n in asm.parts if asm.stage[n] <= 3 and n != f"wedge {i + 1}"])
            v = swept(asm.parts[f"wedge {i + 1}"], rest, up, 20.0, 0.5)
            if v > CONTACT_TOL:
                bad.append(f"wedge {i + 1}: {v:.2f} mm³")
        for i in range(6):
            rest = asm.union([n for n in asm.parts if asm.stage[n] <= 2 and n != f"roller {i + 1}"])
            v = swept(asm.parts[f"roller {i + 1}"].translate([0.0, 0.0, 0.38]), rest, up, 24.0, 1.0)
            if v > CONTACT_TOL:
                bad.append(f"roller {i + 1}: {v:.2f} mm³")
    turn = asm.union(asm.platter)
    below = asm.union([n for n in asm.parts if n not in asm.platter and asm.stage[n] <= 4])
    v = swept(turn, below, up, 24.0, 0.5)
    if v > CONTACT_TOL:
        bad.append(f"platter: {v:.2f} mm³")
    rep.add("Platter, wedges and rollers drop straight in", not bad, "; ".join(bad) or "clear along the whole path", "0 mm³ on the way in")


def platter_play(asm: Assembly) -> float:
    """Largest sideways movement of the platter that its centre bushing allows."""
    core = asm.parts["pedestal"]
    b = asm.parts["bushing platter"]
    turn = asm.parts.get("hub", asm.parts.get("platter"))
    return radial_play(core, b) + radial_play(b, turn)


def check_platter_motion(rep: KitReport, asm: Assembly, step: float) -> None:
    turn = asm.union(asm.platter) + cg.union_all([p.solid for p in asm.pins if p.joint in ("wedge-hub", "wedge-key", "cap-hub")] or [m3d.Manifold()])
    bearing = {"glide ring", "bushing platter"} | {n for n in asm.parts if n.startswith("roller")}
    fixed = asm.union([n for n in asm.fixed if n not in bearing])
    bear = asm.union(sorted(bearing & set(asm.parts)))
    play = platter_play(asm)
    # Rocking: down to the rollers on the XL (0.40 mm gap with the smallest ones), 0.3 mm at the race on the standard size
    rock = math.degrees(0.40 / 215.0 if asm.kit_id.startswith("xl") else 0.30 / 64.0)
    zc = cg.PARAMS["ball_center_z"]
    worst, where = 0.0, ""
    for deg in np.arange(0.0, 360.0, step):
        t = turn.rotate([0.0, 0.0, float(deg)])
        a = math.radians(deg * 7.0)  # the push direction goes round seven times as the platter turns once
        pushed = t.translate([0.0, 0.0, -zc]).rotate([rock * math.cos(a), rock * math.sin(a), 0.0]).translate([play * math.cos(a), play * math.sin(a), zc - 0.10])
        # The platter rests on the glide ring; 0.01 mm of lift ignores the mesh facets of that contact surface
        for mf, other, name in ((pushed, fixed, "fixed parts"), (t.translate([0.0, 0.0, 0.01]), bear, "bearing")):
            v = overlap(mf, other)
            if v > worst:
                worst, where = v, f" at {deg:.0f}° against {name}"
    rep.add("Platter turns 360° freely", worst <= 0.05, f"{worst:.3f} mm³{where}, {int(360 / step)} positions, pushed {play:.2f} mm off centre and rocked {rock:.2f}°", "0 mm³")
    gap = min(asm.parts[n].min_gap(turn, 10.0) for n in asm.fixed if n not in bearing and n != "pedestal")
    rep.add("Space round the turning platter", gap >= 0.5, f"{gap:.2f} mm to the nearest part outside the bearing", ">= 0.5 mm")
    cp = next(p for p in asm.pins if p.kind == "center_pin")
    lift = next((z for z in np.arange(0.1, 3.0, 0.1) if overlap(cp.solid.translate([0.0, 0.0, float(z)]), asm.parts["pedestal"]) > 0.05), 9.0)
    rep.add("Centre pin holds the platter down", lift <= 1.5, f"stops after {lift:.1f} mm of lift", "<= 1.5 mm")


def check_arm_motion(rep: KitReport, asm: Assembly, step: float) -> None:
    arm_pins = [p.solid for p in asm.pins if p.joint in ("arm lap", "crossbar lap", "arm-crossbar", "cradle-crossbar", "plate-crossbar")]
    arm = asm.union(asm.arm) + cg.union_all(arm_pins)
    plug = m3d.Manifold.cube([10.0, 14.0, 32.0], center=True)
    b = np.array(asm.phone.bounding_box())
    if asm.kit_id.startswith("xl"):
        cable = plug.rotate([90.0, 0.0, 0.0]).translate([(b[0] + b[3]) / 2, b[1] - 16.0, asm.pivot_z])
        bump = m3d.Manifold.cube([4.5, 46.0, 78.0], center=True).translate([b[3] + 2.25, b[4] - 26.0, asm.pivot_z])
    else:
        cable = plug.translate([(b[0] + b[3]) / 2, 0.0, b[2] - 16.0])
        bump = m3d.Manifold.cube([4.5, 78.0, 46.0], center=True).translate([b[3] + 2.25, 0.0, b[5] - 26.0])
    load = asm.phone + bump + cable
    fixed = asm.union([n for n in asm.fixed if not n.startswith("bushing tilt") and n != "m8 washer"]) + asm.union(asm.platter)
    worst, where, low = 0.0, "", 999.0
    for deg in np.arange(15.0, 60.0 + 1e-6, step):
        for dy in (-0.25, 0.0, 0.25):
            v = overlap(tilt(arm + load, float(deg), asm.pivot_z, dy), fixed)
            if v > worst:
                worst, where = v, f" at {deg:.0f}°, {dy:+.2f} mm sideways"
        low = min(low, tilt(arm + load, float(deg), asm.pivot_z).bounding_box()[2])
    rep.add("Arm tilts 15-60° freely with a phone and cable", worst <= 0.05, f"{worst:.3f} mm³{where}", "0 mm³, 0.25 mm of side play")
    rep.add("Phone cable stays off the desk", low >= 2.0, f"lowest point {low:.1f} mm up", ">= 2 mm")
    clash = overlap(load, arm)
    clips = asm.union([n for n in asm.parts if n.startswith("phone clip")])
    play = next((x for x in np.arange(0.0, 15.0, 0.25) if overlap(asm.phone.translate([float(x), 0.0, 0.0]), clips) > 1.0), 99.0)
    rep.add("Phone cannot fall out of the cradle", play <= 3.0, f"clips stop it after {play:.2f} mm", "<= 3 mm towards the platter")
    rep.add("Cased iPhone 17 Pro Max fits the cradle", clash <= 0.05, f"{clash:.2f} mm³", "0 mm³ for a 168 x 83 x 13 mm case with camera bump and USB-C plug")


def lock_pins(asm: Assembly, deg: float) -> List[m3d.Manifold]:
    r = math.radians(deg)
    if asm.kit_id.startswith("xl"):
        rl, body = xg.XL_PARAMS["tilt_lock_r"], xg._xl_fasteners()["lock_pin"]
        at = [(-xg.XL_PARAMS["stepper_tower_outer_y"], 90.0), (xg.XL_PARAMS["tower_outer_y"], -90.0)]
        dia = 7.9
    else:
        rl, body = cg.PARAMS["tilt_lock_r"], cg._build_manual_tilt_subparts()["lock_pin"]
        at, dia = [(164.0, -90.0)], 5.9
    return [_pin("lock_pin", body, dia, [("z", rz)], (-rl * math.cos(r), y, asm.pivot_z + rl * math.sin(r)), "tilt lock", 8, False).solid for y, rz in at]


def check_lock(rep: KitReport, asm: Assembly) -> None:
    arm = asm.union([n for n in asm.arm if n.startswith("arm")])
    towers = asm.parts["tower-"] + asm.parts["tower+"]
    pivots = cg.union_all([p.solid for p in asm.pins if p.joint.startswith("tilt pivot")])
    bad, slack = [], 0.0
    for deg in (15.0, 30.0, 45.0, 60.0):
        for pin in lock_pins(asm, deg):
            if overlap(pin, towers + tilt(arm, deg, asm.pivot_z) + pivots) > CONTACT_TOL:
                bad.append(f"pin blocked at {deg:.0f}°")
            for sign in (-1.0, 1.0):
                free = next((o for o in np.arange(0.1, 3.0, 0.1) if overlap(pin, tilt(arm, deg + sign * o, asm.pivot_z)) > 0.5), 3.0)
                slack = max(slack, free)
    rep.add("Tilt lock works at 15, 30, 45 and 60°", not bad and slack <= 1.0, "; ".join(bad) or f"arm can move {slack:.1f}° against the pin", "pin goes in, <= 1.0° of slack")


def check_loads(rep: KitReport, asm: Assembly) -> None:
    xl = asm.kit_id.startswith("xl")
    arm_m, arm_c = mass_props(asm.union(asm.arm))
    b = np.array(asm.phone.bounding_box())
    phone_m, phone_c = 290.0, (b[:3] + b[3:]) / 2.0  # cased iPhone 17 Pro Max
    m = arm_m + phone_m
    xc = (arm_m * arm_c[0] + phone_m * phone_c[0]) / m
    torque = m * 1e-3 * G * abs(xc) * 1e-3  # N·m with the arm level
    if asm.kit_id.endswith("motorized"):
        vref = xg.TILT_MOTOR["vref"][0]  # what the motor gives at the lowest driver setting in the guide, not the gearbox's limit
        xl_cap = xg.tilt_motor_torque_nm(vref)
        cap, what = (xl_cap, f"MG20 gearmotor gives {xl_cap:.2f} N·m at Vref {vref:.2f} V") if xl else (2.45, "DS3225 servo 2.45 N·m")
        rep.add("Motor can hold the arm", torque * 1.5 <= cap, f"{torque:.2f} N·m needed, {what}", "1.5 times the load or more")
    r_lock = xg.XL_PARAMS["tilt_lock_r"] if xl else cg.PARAMS["tilt_lock_r"]
    r_pin = (7.9 if xl else 5.9) / 2.0
    shear = 4.0 / 3.0 * (torque * 1e3 / r_lock) / (2.0 * math.sqrt(2.0) * r_pin**2)
    rep.add("Tilt lock pin strength", shear <= 5.0, f"{shear:.1f} MPa in one pin carrying everything", "<= 5 MPa (printed PLA shears at about 25-30)")

    if xl:
        # Share of the arm's weight the optional support spring carries, with a phone and with the cradle empty.
        # Near 100% the arm would float instead of resting on its lock pins or the motor.
        shares: Dict[float, List[float]] = {}
        for p_m in (phone_m, 0.0):
            t_m = arm_m + p_m
            cx = (arm_m * arm_c[0] + p_m * phone_c[0]) / t_m
            cz = (arm_m * arm_c[2] + p_m * phone_c[2]) / t_m - asm.pivot_z
            shares[p_m] = []
            for deg in np.arange(15.0, 65.1, 5.0):
                a = math.radians(float(deg))
                load = t_m * 1e-3 * G * abs(cx * math.cos(a) + cz * math.sin(a)) * 1e-3
                shares[p_m] += [t / load for t in xg.xl_spring_state(float(deg))["torque"]]
        full, empty = shares[phone_m], shares[0.0]
        stretch = xg.xl_spring_state(0.0)["stretch"]
        ok = min(full) >= 0.15 and max(full + empty) <= 0.7 and stretch <= xg.XL_SPRING["max_stretch"]
        found = f"carries {min(full):.0%} to {max(full):.0%} of the arm with a phone, {max(empty):.0%} at most without, stretched {stretch:.0f} mm at most"
        rep.add("Optional support spring helps but never lifts the arm", ok, found, f"15 to 70%, <= {xg.XL_SPRING['max_stretch']:.0f} mm")

    base_m, base_c = mass_props(asm.union([n for n in asm.parts if n not in asm.arm]))
    feet_x = min(asm.parts[n].bounding_box()[0] for n in asm.fixed if asm.parts[n].bounding_box()[2] < 0.5)
    tip_at = math.cos(math.radians(15.0))
    push = ((base_m * (base_c[0] - feet_x) + m * (xc * tip_at - feet_x)) * 1e-3 * G) / (asm.arm_r * tip_at + feet_x)
    rep.add("Rig does not tip under the phone", push >= 4.0, f"{push:.0f} N pressed on the phone before it tips", ">= 4 N with the arm at 15°")

    turn_m, _ = mass_props(asm.union(asm.platter))
    if xl:
        rim, support = 260.0, 215.0 * math.cos(math.radians(30.0))
    else:
        rim, support = 101.0 * math.sqrt(2.0) - 5.8, 64.0
    free = turn_m * 1e-3 * G * support / (rim - support)
    pin_holds = 30.0 * support / (rim - support)  # 30 N is a light pull for a Ø4 printed pin (about 2.7 MPa)
    rep.add("Platter does not tip when the rim is pressed", free + pin_holds >= 10.0, f"{free:.0f} N by weight alone, {free + pin_holds:.0f} N with the centre pin", ">= 10 N at the worst point of the rim")


def check_risers(rep: KitReport, asm: Assembly) -> None:
    """Motor builds on the NEMA 17 need a riser under every foot ring."""
    files = _kit_files(asm.kit_id)
    rings = []
    for n in asm.fixed:
        mf = asm.parts[n]
        if mf.bounding_box()[2] > 0.3:
            continue
        for poly in mf.slice(0.4).to_polygons():
            pts = np.asarray(poly)
            size = np.ptp(pts, axis=0)  # the island inside the V groove of a foot ring
            if np.all(np.abs(size - 11.2) < 0.35):
                rings.append(((pts.max(axis=0) + pts.min(axis=0)) / 2.0, n))
    if asm.kit_id.endswith("motorized"):
        bodies = load_bodies(files["09_nema17_riser_feet.stl"].stl_path)
        riser = bodies[0]
        bb = np.array(riser.bounding_box())
        fixed = asm.union(asm.fixed)
        clash = 0.0
        for c, _n in rings:
            placed = riser.translate([c[0] - (bb[0] + bb[3]) / 2.0, c[1] - (bb[1] + bb[4]) / 2.0, -38.0])
            clash = max(clash, overlap(placed, fixed))
        rep.add("A riser for every foot", len(bodies) >= len(rings) and clash <= CONTACT_TOL, f"{len(bodies)} risers, {len(rings)} foot rings, {clash:.2f} mm³", "one each, seated in the ring")
    else:
        rep.add("Foot rings for rubber feet", len(rings) >= 8, f"{len(rings)} rings", ">= 8")


def check_gears(rep: KitReport, asm: Assembly, step: float) -> None:
    if not asm.kit_id.endswith("motorized"):
        return
    files = _kit_files(asm.kit_id)
    turn = asm.parts.get("hub", asm.parts.get("platter"))
    cx, play = cg.PARAMS["gear_center_dist"], platter_play(asm)
    for fname, label in (("03a_pinion_16t_28byj48.stl", "28BYJ-48"), ("03b_pinion_16t_nema17.stl", "NEMA 17")):
        pin = load_bodies(files[fname].stl_path)[0]
        bind, mesh = 0.0, 1e9
        for deg in np.arange(0.0, 45.0, step):
            t = turn.rotate([0.0, 0.0, -float(deg) / 5.125])
            p = pin.rotate([0.0, 0.0, float(deg) + 11.25]).translate([cx, 0.0, 27.6])
            bind = max(bind, overlap(p, t), overlap(p, asm.parts["shroud"]))
            # Pulled away by the bushing play, a tooth must still catch when the pinion turns
            far = t.translate([-play, 0.0, 0.0])
            q = pin.rotate([0.0, 0.0, float(deg) + 11.25 + 4.0]).translate([cx, 0.0, 27.6])
            mesh = min(mesh, overlap(q, far))
        rep.add(f"Gears run with the {label} pinion", bind <= 0.05 and mesh > 1.0, f"{bind:.3f} mm³ binding, still meshed with {play:.2f} mm of play", "no binding, teeth always engaged")


def simulate(kit_id: str, step: float = 1.0) -> Tuple[KitReport, Assembly]:
    rep = KitReport(kit_id)
    asm = assemble_xl(kit_id) if kit_id.startswith("xl") else assemble_compact(kit_id)
    check_contents(rep, asm)
    if asm.unplaced:
        return rep, asm
    check_fits(rep, asm)
    check_pins(rep, asm)
    check_assembly_path(rep, asm)
    check_platter_motion(rep, asm, step)
    check_arm_motion(rep, asm, step)
    if kit_id.startswith("xl"):
        check_phone_aim(rep, asm, step)
    check_lock(rep, asm)
    check_gears(rep, asm, max(step, 1.0))
    check_risers(rep, asm)
    check_loads(rep, asm)
    return rep, asm


def main() -> int:
    ap = argparse.ArgumentParser(description="Simulate assembly, motion and completeness of the print kits.")
    ap.add_argument("--kit", choices=KITS)
    ap.add_argument("--step", type=float, default=1.0, help="Degrees between motion positions")
    args = ap.parse_args()
    failed = 0
    for kit in [args.kit] if args.kit else KITS:
        rep, _ = simulate(kit, args.step)
        failed += len(rep.failures)
        print(f"\n{kit}: {len(rep.checks) - len(rep.failures)}/{len(rep.checks)} checks pass")
        for c in rep.checks:
            print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: {c.measured}  (needs {c.requirement})")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
