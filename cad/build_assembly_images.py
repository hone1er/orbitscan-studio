#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Draw the assembly pictures for the manual XL guide, one for every numbered step.

Parts and pins come from `kit_simulation.assemble_xl`, which places the shipped print files where they belong. A part
that is being fitted is drawn in color and pulled back along the way it really goes in. The fitted ones are grey.

    .venv/bin/python cad/build_assembly_images.py               # all pictures
    .venv/bin/python cad/build_assembly_images.py --step 4-3    # only one

Then run `cad/build_print_plates.py`, which copies the pictures next to each `PRINT_GUIDE.md`.
"""

from __future__ import annotations

import argparse
import math
import sys
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import manifold3d as m3d
import numpy as np

CAD_DIR = Path(__file__).resolve().parent
if str(CAD_DIR.parent) not in sys.path:
    sys.path.insert(0, str(CAD_DIR.parent))

from cad import kit_simulation as ks  # noqa: E402
from cad.kit_simulation import Pin, cg, xg  # noqa: E402
from cad.line_render import Arrow, Guide, Item, Label, Panel, draw_figure  # noqa: E402

OUT_DIR = CAD_DIR / "assembly_guides" / "images" / "xl_manual"
W = 1400

DONE, NEW, NEW2, PIN = "#E1E5EA", "#5AA2E0", "#8CCB9B", "#F5952F"
PHONE, MARKER, WHITE = "#59616D", "#20242B", "#F4F4F2"
UPSIDE_DOWN = ks.axis_rot("x", 180.0)  # a turn, not a mirror: left and right parts stay left and right
PEDESTAL = ["pedestal"]
INNER, OUTER = ["rail in-", "rail in+"], ["rail out-", "rail out+"]
PODS, TOWERS = ["pod --", "pod -+", "pod +-", "pod ++"], ["tower-", "tower+"]
FRAME = PEDESTAL + INNER + OUTER + PODS + TOWERS
WEDGES, KEYS = [f"wedge {i}" for i in range(1, 9)], [f"key {i}" for i in range(1, 9)]
ROLLERS = [f"roller {i}" for i in range(1, 7)]
ARM_L, ARM_R = ["arm hub-", "arm mid-", "arm tip-"], ["arm hub+", "arm mid+", "arm tip+"]
CROSSBAR = ["crossbar end-", "crossbar mid", "crossbar end+"]
CLIPS = [f"phone clip {i}" for i in range(1, 5)]

Offset = Sequence[float]
Figure = Tuple[List[List[Panel]], int]


@lru_cache(maxsize=1)
def kit() -> ks.Assembly:
    asm = ks.assemble_xl("xl_manual_zero_hw")
    if asm.unplaced:
        raise RuntimeError(f"Parts without a place: {asm.unplaced}")
    return asm


# ─────────────────────────────────────────────────────────────────────────────
# Building blocks
# ─────────────────────────────────────────────────────────────────────────────


def parts(names: Iterable[str], color: str = DONE, off: Offset = (0.0, 0.0, 0.0)) -> List[Item]:
    return [Item(n, kit().parts[n].translate(list(off)), color) for n in names]


def pins(*joints: str, where: Optional[Callable[[Pin], bool]] = None) -> List[Pin]:
    found = [p for p in kit().pins if p.joint in joints and (where is None or where(p))]
    if not found:
        raise ValueError(f"No pins for {joints}")
    return found


def fitted(which: Iterable[Pin]) -> List[Item]:
    return [Item("fitted pin", p.solid, DONE) for p in which]


def pulled(which: Iterable[Pin], back: float, off: Offset = (0.0, 0.0, 0.0), name: str = "pin") -> Tuple[List[Item], List[Guide]]:
    """Pins waiting in front of their holes, with a dashed line to where the head ends up."""
    items, guides = [], []
    for p in which:
        away = -p.direction * back
        items.append(Item(name, p.solid.translate(list(away + np.asarray(off))), PIN))
        tip = p.head + p.direction * _length(p) + away + off
        guides.append(Guide(tuple(tip), tuple(p.head + np.asarray(off))))
    return items, guides


def _length(p: Pin) -> float:
    pts = np.asarray(p.solid.to_mesh().vert_properties)[:, :3] @ p.direction
    return float(np.ptp(pts))


def angle(p: Sequence[float]) -> float:
    return math.degrees(math.atan2(p[1], p[0])) % 360.0


def turn_arrow(radius: float, z: float, start: float, stop: float) -> Arrow:
    return Arrow([(radius * math.cos(math.radians(a)), radius * math.sin(math.radians(a)), z) for a in np.linspace(start, stop, 40)])


# ─────────────────────────────────────────────────────────────────────────────
# 1. Fit test
# ─────────────────────────────────────────────────────────────────────────────


def _fit_bodies() -> Dict[str, m3d.Manifold]:
    """The pieces of the fit-test print file, each found by its shape and turned the way it is used."""
    X = xg.XL_PARAMS
    lower, upper, snap, socket, spindle, bushing = cg.fit_test_bodies()
    bot, lap, top = X["platter_deck_bot_z"], X["platter_lap_z"], X["platter_top_z"]
    block = cg.rounded_rect_prism
    solid, cut = xg._roller_fork()
    fork = ((solid + block(22.0, 22.0, 18.0, r=3.0)) - cut) ^ m3d.Manifold.cube([40.0, 40.0, 30.0], center=True).translate([0.0, 0.0, 28.0])
    r_lock = X["tilt_lock_hole_r"]
    wanted = {
        "lower": lower, "upper": upper, "snap": snap, "socket": socket, "spindle": spindle, "bushing": bushing,
        "deck lower": block(22.0, 22.0, lap - bot, r=3.0, z0=bot) - cg.union_all(xg._m4_flush_stack_cuts(0.0, 0.0, upper=False)),
        "deck upper": block(22.0, 22.0, top - lap, r=3.0, z0=lap) - cg.union_all(xg._m4_flush_stack_cuts(0.0, 0.0, upper=True)),
        "deck pin": xg._xl_fasteners()["deck_flush"],
        "fork": fork, "roller": xg.build_xl_roller_wheel(22.0), "axle": xg.build_xl_roller_axle(),
        "lock block": block(18.0, 18.0, 10.0, r=3.0) - m3d.Manifold.cylinder(14.0, r_lock, r_lock, quality=36).translate([0.0, 0.0, -1.0]),
        "lock pin": cg.make_grip_pin(7.90, 16.0, head_w=18.0, head_len=14.0),
    }
    printed = ks.load_bodies(CAD_DIR / "autorig_xl" / "stl" / "00_xl_fit_test.stl")
    out = {}
    for name, target in wanted.items():
        found = next((m for m in (ks.place(b, target) for b in printed) if m is not None), None)
        if found is None:
            raise RuntimeError(f"Fit test piece not found in the print file: {name}")
        out[name] = found
    return out


def step_1() -> Figure:
    b, X = _fit_bodies(), xg.XL_PARAMS
    down = [("y", 90.0)]
    snap = ks._pin("m4_14", b["snap"], 4.0, down, (0.0, 0.0, 6.2), "", 0)
    deck = ks._pin("deck_flush", b["deck pin"], 4.0, down, (0.0, 0.0, X["platter_top_z"]), "", 0)
    lock = ks._pin("lock_pin", b["lock pin"], 7.9, down, (0.0, 0.0, 10.0), "", 0)
    flip = [180.0, 0.0, 0.0]
    az, el = 35.0, 32.0

    def one(title: str, items: List[Item], arrow: Sequence[Offset], labels: Sequence[Label] = ()) -> Panel:
        return Panel(items, az, el, title, arrows=[Arrow(arrow)], labels=list(labels), margin=0.10)

    axle_z = X["roller_axle_z"]
    wheel = b["roller"].translate([0.0, 0.0, -4.5]).rotate([90.0, 0.0, 0.0]).translate([0.0, 0.0, axle_z - 0.38])
    axle = ks._pin("roller axle", b["axle"], X["roller_axle_dia"], [("z", 270.0)], (0.0, 11.2, axle_z - 0.11), "", 0)
    top = X["platter_top_z"]
    row1 = [
        one("1  Snap pin, recess side up", [
            Item("upper", b["upper"].rotate(flip).translate([0.0, 0.0, 0.0]), DONE),
            Item("lower", b["lower"].rotate(flip).translate([0.0, 0.0, 10.0]), DONE),
            Item("pin", snap.solid.translate([0.0, 0.0, 36.0]), PIN),
        ], [(0.0, 0.0, 27.0), (0.0, 0.0, 11.0)]),
        one("2  Flat-head pin", [
            Item("a", b["deck lower"], DONE), Item("b", b["deck upper"], DONE), Item("pin", deck.solid.translate([0.0, 0.0, 28.0]), PIN),
        ], [(0.0, 0.0, top + 15.0), (0.0, 0.0, top + 1.0)]),
        one("3  Bushing in the socket", [
            Item("socket", b["socket"], DONE), Item("bushing", b["bushing"].translate([0.0, 0.0, 26.0]), NEW),
        ], [(0.0, 0.0, 25.0), (0.0, 0.0, 8.0)]),
    ]
    row2 = [
        one("4  Bushing on the spindle", [
            Item("spindle", b["spindle"], DONE), Item("bushing", b["bushing"].translate([0.0, 0.0, 28.0]), NEW),
        ], [(0.0, 0.0, 27.0), (0.0, 0.0, 12.5)]),
        one("5  Axle through fork and roller", [
            Item("fork", b["fork"], DONE), Item("roller", wheel.translate([0.0, 0.0, 25.0]), NEW), Item("axle", axle.solid.translate([0.0, 32.0, 0.0]), PIN),
        ], [(0.0, 27.0, axle_z), (0.0, 13.0, axle_z)]),
        one("6  Lock pin, in and out", [
            Item("block", b["lock block"], DONE), Item("pin", lock.solid.translate([0.0, 0.0, 34.0]), PIN),
        ], [(0.0, 0.0, 26.0), (0.0, 0.0, 10.5)]),
    ]
    return [row1, row2], 860


# ─────────────────────────────────────────────────────────────────────────────
# 2. Frame, upside down
# ─────────────────────────────────────────────────────────────────────────────

TABLE_AZ, TABLE_EL = 215.0, 38.0


def step_2_1() -> Figure:
    p, g = pulled(pins("pedestal-rail"), 45.0)
    items = parts(PEDESTAL) + parts(["rail in-"], NEW, (0.0, -60.0, 0.0)) + parts(["rail in+"], NEW, (0.0, 60.0, 0.0)) + p
    return [[Panel(items, TABLE_AZ, TABLE_EL, "Upside down", guides=g, turn=UPSIDE_DOWN, labels=[
        Label("01", "pedestal", (0.44, 0.88)), Label("04a1", "rail in-", (0.08, 0.40)), Label("04a1", "rail in+", (0.92, 0.94)),
        Label("m4_14\n4 per side", "pin", (0.45, 0.11)),
    ], arrows=[Arrow([(0.0, -235.0, -20.0), (0.0, -195.0, -20.0)]), Arrow([(0.0, 235.0, -20.0), (0.0, 195.0, -20.0)])])]], 700


def step_2_2() -> Figure:
    p, g = pulled(pins("rail lap"), 45.0)
    items = parts(PEDESTAL + INNER) + fitted(pins("pedestal-rail")) + parts(["rail out-"], NEW, (0.0, -70.0, 0.0)) + parts(["rail out+"], NEW, (0.0, 70.0, 0.0)) + p
    return [[Panel(items, TABLE_AZ, TABLE_EL, "Upside down", guides=g, turn=UPSIDE_DOWN, labels=[
        Label("04a2", "rail out-", (0.10, 0.42)), Label("04a2", "rail out+", (0.76, 0.92)), Label("m4_14\n4 per side", "pin", (0.42, 0.12)),
    ], arrows=[Arrow([(0.0, s * 330.0, 0.0), (0.0, s * 290.0, 0.0)]) for s in (-1.0, 1.0)])]], 700


def step_2_3() -> Figure:
    p, g = pulled(pins("rail-pod"), 45.0)
    items = parts(PEDESTAL + INNER + OUTER) + fitted(pins("pedestal-rail", "rail lap")) + p
    labels = [Label("m4_14\n4 per pod", "pin", (0.30, 0.13))]
    spots = {"pod --": (0.13, 0.62), "pod -+": (0.33, 0.90), "pod +-": (0.70, 0.12), "pod ++": (0.90, 0.36)}
    for name in PODS:
        sx, sy = (-1.0 if c == "-" else 1.0 for c in name[-2:])
        items += parts([name], NEW if sx * sy > 0 else NEW2, (sx * 60.0, 0.0, 0.0))
        labels.append(Label("04d right" if sx * sy > 0 else "04d left", name, spots[name]))
    return [[Panel(items, TABLE_AZ, TABLE_EL, "Upside down", guides=g, turn=UPSIDE_DOWN, labels=labels)]], 760


def step_2_4() -> Figure:
    p, g = pulled(pins("rail-tower"), 50.0)
    rest = PEDESTAL + INNER + OUTER + PODS
    done = fitted(pins("pedestal-rail", "rail lap", "rail-pod"))
    left = Panel(parts(rest) + done + parts(["tower-"], NEW) + parts(["tower+"], NEW2) + p, TABLE_AZ, 30.0, "Upside down: pin the towers", guides=g, turn=UPSIDE_DOWN, width=1.1, labels=[
        Label("m4_23 pins or\nM4×35 bolts, 4 per tower", "pin", (0.36, 0.15)), Label("04b", "tower-", (0.08, 0.72)), Label("04c", "tower+", (0.74, 0.84)),
    ])
    right = Panel(parts(rest) + parts(["tower-"], NEW) + parts(["tower+"], NEW2), 180.0, 38.0, "Right way up: check the sides", labels=[
        Label("04c on\nthe left", "tower+", (0.13, 0.22)), Label("04b on the right\n(motor screw holes)", "tower-", (0.81, 0.22)),
        Label("motor bay\nfacing away", (110.0, 0.0, 39.0), (0.45, 0.22)),
    ])
    return [[left, right]], 640


def foot_spots() -> List[Tuple[float, float]]:
    X = xg.XL_PARAMS
    a = math.radians(X["pod_roller_deg"])
    quarter = [(44.0, 44.0), (18.0, 134.0), (32.0, 306.0), (X["roller_r"] * math.cos(a) - 6.0, X["roller_r"] * math.sin(a))]
    spots = [(sx * x, sy * y) for x, y in quarter for sx in (-1.0, 1.0) for sy in (-1.0, 1.0)]
    # The ring that marks each foot must really be there
    frame = kit().union(FRAME)
    ring = m3d.Manifold.cylinder(0.2, 6.3, 6.3) - m3d.Manifold.cylinder(0.2, 5.7, 5.7)
    if any(ks.overlap(ring.translate([x, y, 0.0]), frame) > 0.01 for x, y in spots):
        raise RuntimeError("A rubber foot is not on its ring")
    return spots


def step_2_5() -> Figure:
    feet = [Item("foot", m3d.Manifold.cylinder(3.0, 5.5, 5.0, quality=32).translate([x, y, -3.0]), PIN) for x, y in foot_spots()]
    done = parts(FRAME) + fitted(pins("pedestal-rail", "rail lap", "rail-pod", "rail-tower"))
    left = Panel(done + feet, TABLE_AZ, 48.0, "Stick on 16 feet (optional)", turn=UPSIDE_DOWN, labels=[Label("one on\neach ring", "foot", (0.16, 0.86))])
    right = Panel(done, TABLE_AZ, 30.0, "Turn the frame over", arrows=[
        Arrow([(0.0, 250.0 * math.cos(math.radians(a)), 150.0 + 110.0 * math.sin(math.radians(a))) for a in np.linspace(150.0, 30.0, 30)]),
    ])
    return [[left, right]], 620


# ─────────────────────────────────────────────────────────────────────────────
# 3. Bearings
# ─────────────────────────────────────────────────────────────────────────────

FRONT = 215.0  # from the phone side, a little to the right


def step_3_1() -> Figure:
    items = parts(FRAME) + parts(["glide ring"], NEW, (0.0, 0.0, 70.0))
    return [[Panel(items, FRONT, 38.0, focus=[-125, -125, 0, 125, 125, 112], labels=[
        Label("15", "glide ring", (0.36, 0.20)), Label("01", "pedestal", (0.42, 0.92)),
    ], arrows=[Arrow([(-66.0, 0.0, 98.0), (-66.0, 0.0, 46.0)]), Arrow([(66.0, 0.0, 98.0), (66.0, 0.0, 46.0)])])]], 640


def step_3_2() -> Figure:
    items = parts(FRAME + ["glide ring"]) + parts(["bushing platter"], NEW, (0.0, 0.0, 45.0))
    return [[Panel(items, FRONT, 38.0, focus=[-62, -62, 20, 62, 62, 80], labels=[
        Label("16", "bushing platter", (0.62, 0.12)), Label("centre spindle", (0.0, 0.0, 39.0), (0.24, 0.40)),
    ], arrows=[Arrow([(0.0, 0.0, 74.0), (0.0, 0.0, 44.0)])])]], 600


def _roller_sizes() -> List[Item]:
    """One roller of each size from the print file, face up, side by side."""
    bodies = ks.load_bodies(CAD_DIR / "autorig_xl" / "stl" / "04e_xl_roller_set.stl")
    out = []
    for i, dia in enumerate(xg.XL_PARAMS["roller_wheel_dias"]):
        body = next(b for b in bodies if abs(b.bounding_box()[3] - b.bounding_box()[0] - dia) < 0.05 and b.bounding_box()[5] > 8.9)
        bb = body.bounding_box()
        out.append(Item(f"size {i + 1}", body.translate([-(bb[0] + bb[3]) / 2, -(bb[1] + bb[4]) / 2 + 32.0 * (1 - i), 0.0]), NEW if i == 1 else DONE))
    return out


def step_3_3() -> Figure:
    axles = pins("roller axle")
    overview = Panel(parts(FRAME + ["glide ring", "bushing platter"]) + parts(ROLLERS, NEW) + [Item("axle", p.solid, PIN) for p in axles], FRONT, 48.0, "Six rollers", labels=[
        Label("one in each\nouter rail", "roller 5", (0.86, 0.84)), Label("one in\neach pod", "roller 4", (0.40, 0.92)),
    ], width=1.25)
    near = min(axles, key=lambda p: abs(angle(p.head) - 210.0))
    p, g = pulled([near], 30.0)
    detail = Panel(parts(FRAME) + parts(["roller 4"], NEW, (0.0, 0.0, 34.0)) + p, 238.0, 28.0, "Roller in, then the axle", guides=g, focus=[-222, -150, 8, -170, -84, 76], labels=[
        Label("04e", "roller 4", (0.78, 0.22)), Label("axle", "pin", (0.16, 0.50)),
    ], arrows=[Arrow([(-186.0, -107.5, 50.0), (-186.0, -107.5, 36.0)])])
    sizes = Panel(_roller_sizes(), 180.0, 52.0, "Use two notches", labels=[
        Label("1 notch\n21.6 mm", None, (0.18, 0.80)), Label("2 notches\n22.0 mm", None, (0.50, 0.80)), Label("3 notches\n22.4 mm", None, (0.82, 0.80)),
    ], margin=0.06)
    return [[overview, detail, sizes]], 560


# ─────────────────────────────────────────────────────────────────────────────
# 4. Platter
# ─────────────────────────────────────────────────────────────────────────────

BASE = FRAME + ["glide ring", "bushing platter"] + ROLLERS


def base() -> List[Item]:
    return parts(BASE) + fitted(pins("roller axle"))


def step_4_1() -> Figure:
    items = base() + parts(["hub"], NEW, (0.0, 0.0, 95.0))
    return [[Panel(items, FRONT, 32.0, focus=[-215, -235, 0, 215, 235, 145], labels=[
        Label("02a\nteeth down", "hub", (0.68, 0.14)), Label("glide ring 15", "glide ring", (0.40, 0.86)),
    ], arrows=[Arrow([(0.0, 0.0, 120.0), (0.0, 0.0, 52.0)])])]], 640


def joint_pins(wedge: int, key: int) -> List[Pin]:
    """The two pins that hold a key under a wedge (both numbered from 1)."""
    mid = 45.0 * (wedge - 1)
    key_at = 45.0 * (key - 1) + 22.5
    out = [p for p in pins("wedge-key") if abs((angle(p.head) - key_at + 180.0) % 360.0 - 180.0) < 12.0 and abs((angle(p.head) - mid + 180.0) % 360.0 - 180.0) < 22.5]
    if len(out) != 2:
        raise RuntimeError(f"Wedge {wedge}, key {key}: {len(out)} pins")
    return out


def step_4_2() -> Figure:
    """Every wedge is turned to face the same way, as seen from the centre of the platter looking out."""
    specs = [("Wedge 1: both sides", 1, (1, 8)), ("Wedges 2 to 7: left side only", 2, (2,)), ("Wedge 8: no key", 8, ())]
    row = []
    for title, wedge, keys in specs:
        home = np.linalg.inv(ks.axis_rot("z", 45.0 * (wedge - 1)))
        items, guides = parts([f"wedge {wedge}"], NEW), []
        for key in keys:
            items += parts([f"key {key}"], NEW2, (0.0, 0.0, -42.0))
            p, g = pulled(joint_pins(wedge, key), 34.0)
            items, guides = items + p, guides + g
        labels = [Label("02b", f"wedge {wedge}", (0.50, 0.62))]
        if keys:
            labels += [Label("02d", f"key {keys[0]}", (0.14, 0.86)), Label("deck_flush\n2 per key", "pin", (0.50, 0.20))]
        row.append(Panel(items, 180.0, 40.0, title, labels=labels, guides=guides, turn=home, margin=0.09 if keys else 0.16))
    return [row], 560


def _wedge_with_keys(i: int) -> List[str]:
    return [f"wedge {i}"] + ([f"key {i}"] if i < 8 else []) + (["key 8"] if i == 1 else [])


def step_4_3() -> Figure:
    names = [n for i in (1, 2) for n in _wedge_with_keys(i)]
    up = (0.0, 0.0, 135.0)
    a = math.radians(90.0)
    items = base() + parts(["hub"]) + parts([n for n in names if n != "key 2"]) + parts(["key 2"], NEW2) + parts(["wedge 3"], NEW, up) + parts(["key 3"], NEW2, up)
    left = Panel(items, FRONT + 25.0, 34.0, "Straight down, onto the key before it", width=1.15, labels=[
        Label("wedge 1", "wedge 1", (0.80, 0.60)), Label("wedge 2", "wedge 2", (0.86, 0.36)), Label("wedge 3", "wedge 3", (0.64, 0.14)), Label("key on wedge 2", "key 2", (0.20, 0.93)),
    ], arrows=[Arrow([(185.0 * math.cos(a), 185.0 * math.sin(a), 165.0), (185.0 * math.cos(a), 185.0 * math.sin(a), 58.0)]), turn_arrow(170.0, 54.0, 5.0, 62.0)])
    top = parts(["hub"]) + [it for i in range(1, 9) for it in parts([f"wedge {i}"], NEW if i == 1 else DONE)]
    labels = []
    for i in range(1, 9):
        t = math.radians(45.0 * (i - 1))
        labels.append(Label(str(i), None, (0.5 - 0.34 * math.sin(t) * 0.98, 0.53 - 0.34 * math.cos(t))))
    right = Panel(top, 180.0, 90.0, "From above: fit them in this order", labels=labels, arrows=[turn_arrow(122.0, 60.0, 10.0, 325.0)], margin=0.04)
    return [[left, right]], 640


def step_4_3_markers() -> Figure:
    """The two-color wedges, with the markers and dots that Studio prints into them."""
    from backend.calibration_mat import XL_PLATTER_WEDGE_COUNT, _build_xl_wedge_inlay_manifolds

    top = xg.XL_PARAMS["platter_top_z"]
    blank, _ = xg.build_xl_platter_rim_wedge(include_aruco_ring_vgroove=False)
    items, labels = parts(["hub"]), []
    for dots in range(1, XL_PLATTER_WEDGE_COUNT + 1):
        black, cut = _build_xl_wedge_inlay_manifolds(dots, z_top=top)
        at = -45.0 * (dots - 1)  # the dots count up clockwise
        items += [Item(f"wedge {dots}", (blank - cut).rotate([0.0, 0.0, at]), WHITE), Item(f"marks {dots}", black.rotate([0.0, 0.0, at]), MARKER)]
        order = 1 if dots == 1 else 10 - dots
        t = math.radians(at)
        word = "dot" if dots == 1 else "dots"
        labels.append(Label(f"{dots} {word}", None, (0.5 - 0.245 * math.sin(t), 0.5 - 0.245 * math.cos(t))))
        labels.append(Label(_ordinal(order), None, (0.5 - 0.455 * math.sin(t), 0.5 - 0.455 * math.cos(t)), bold=False))
    whole = Panel(items, 180.0, 90.0, "", labels=labels, arrows=[turn_arrow(292.0, top, 12.0, 30.0)], margin=0.09, width=1.25)
    dots5 = [it for it in items if it.name in ("hub", "wedge 1", "marks 1", "wedge 8", "marks 8")]
    close = Panel(dots5, 180.0, 62.0, "The dots are near the inner edge", focus=[40, -20, 45, 110, 90, 53], labels=[
        Label("1 dot: fit this\nwedge first", (68.0, 0.0, top), (0.74, 0.22)),
        Label("8 dots: fit this\nwedge second", (68.0 * math.cos(math.pi / 4), 68.0 * math.sin(math.pi / 4), top), (0.26, 0.84)),
    ])
    return [[whole, close]], 760


def _ordinal(n: int) -> str:
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n, 'th') }".replace(" ", "")


def deck_done() -> List[Item]:
    return base() + parts(["hub"] + WEDGES + KEYS)


def step_4_4() -> Figure:
    early = [p for i in range(1, 9) for k in ([i] if i < 8 else []) + ([8] if i == 1 else []) for p in joint_pins(i, k)]
    rest = pins("wedge-hub") + [p for p in pins("wedge-key") if not any(p is q for q in early)]
    if len(rest) != 32:
        raise RuntimeError(f"{len(rest)} pins left for the platter, not 32")
    p, g = pulled(rest, 55.0)
    left = Panel(deck_done() + fitted(early) + p, FRONT, 40.0, "All the way round", guides=g, width=1.2, labels=[Label("deck_flush × 32", "pin", (0.80, 0.14))])
    near = [q for q in rest if abs(angle(q.head) - 180.0) < 30.0]
    hub_pins, hub_guides = pulled([q for q in near if q.joint == "wedge-hub" and abs(angle(q.head) - 180.0) < 22.5], 30.0, name="hub pin")
    key_pins, key_guides = pulled([q for q in near if q.joint == "wedge-key"], 30.0, name="key pin")
    p, g = hub_pins + key_pins, hub_guides + key_guides
    right = Panel(deck_done() + fitted(early) + p, 180.0, 52.0, "At each wedge", guides=g, focus=[-268, -112, 40, -60, 112, 80], labels=[
        Label("2 into the hub", "hub pin", (0.22, 0.42)), Label("2 into each key", "key pin", (0.50, 0.92)),
    ])
    return [[left, right]], 620


def step_4_5() -> Figure:
    p, g = pulled(pins("cap-hub"), 75.0)
    items = deck_done() + fitted(pins("wedge-hub", "wedge-key")) + parts(["cap"], NEW, (0.0, 0.0, 34.0)) + p
    return [[Panel(items, FRONT, 40.0, guides=g, focus=[-105, -105, 40, 105, 105, 140], labels=[
        Label("02c", "cap", (0.74, 0.56)), Label("deck_flush × 4", "pin", (0.72, 0.12)), Label("leave the centre\nhole empty", (0.0, 0.0, 86.0), (0.18, 0.30)),
    ])]], 600


PLATTER_PINS = ("wedge-hub", "wedge-key", "cap-hub")


def step_4_6() -> Figure:
    whole = deck_done() + parts(["cap"]) + fitted(pins(*PLATTER_PINS))
    spin = Panel(whole, FRONT, 34.0, "Turn it by hand", arrows=[turn_arrow(215.0, 56.0, 150.0, 235.0)], width=1.25)
    near = min(pins("roller axle"), key=lambda p: abs(angle(p.head) - 210.0))
    out = Item("axle", near.solid.translate(list(-near.direction * 30.0)), PIN)
    tip = near.head + near.direction * _length(near)
    swap = Panel(parts(FRAME) + parts(["roller 4"], NEW) + [out], 238.0, 28.0, "Platter off: push the axle out", focus=[-232, -156, 0, -158, -80, 66], labels=[
        Label("axle", "axle", (0.16, 0.50)), Label("squeeze the split\ntip on this side", tuple(tip), (0.62, 0.20)),
    ], arrows=[Arrow([tuple(near.head - near.direction * 1.0 + np.array([0, 0, 12.0])), tuple(near.head - near.direction * 26.0 + np.array([0, 0, 12.0]))])])
    sizes = Panel(_roller_sizes(), 180.0, 52.0, "Swap it for another size", labels=[
        Label("It drags:\n1 notch", None, (0.20, 0.80)), Label("It dips:\n3 notches", None, (0.80, 0.80)),
    ], margin=0.06)
    return [[spin, swap, sizes]], 560


def step_4_7() -> Figure:
    p, g = pulled(pins("platter hold-down"), 70.0)
    items = deck_done() + parts(["cap"]) + fitted(pins(*PLATTER_PINS)) + p
    return [[Panel(items, FRONT, 36.0, guides=g, focus=[-110, -110, 40, 110, 110, 140], labels=[Label("center_pin", "pin", (0.66, 0.14))], arrows=[
        Arrow([(0.0, 22.0, 118.0), (0.0, 22.0, 66.0)]),
    ])]], 600


# ─────────────────────────────────────────────────────────────────────────────
# 5. Arm, on the table
# ─────────────────────────────────────────────────────────────────────────────


def step_5_1() -> Figure:
    rows = []
    for names, sign, title, hub in ((ARM_L, -1.0, "Arm for tower 04b", "05a"), (ARM_R, 1.0, "Arm for tower 04c", "05a2")):
        hub_name, mid_name, tip_name = names
        items = parts([hub_name], NEW, (40.0, 0.0, 0.0)) + parts([mid_name], DONE) + parts([tip_name], NEW2, (-40.0, 0.0, 0.0))
        mine = pins("arm lap", where=lambda p, s=sign: p.head[1] * s > 0)
        p, g = pulled(mine, 42.0)
        items += p
        side = 1.0 if sign < 0 else -1.0  # the hub end is on the right from outside 04b, on the left from outside 04c
        mirror = (lambda f: f) if side > 0 else (lambda f: 1.0 - f)
        rows.append([Panel(items, 270.0 + 18.0 if sign < 0 else 90.0 - 18.0, 24.0, title, guides=g, labels=[
            Label(hub, hub_name, (mirror(0.90), 0.86)), Label("05b", mid_name, (mirror(0.44), 0.90)), Label("05c", tip_name, (mirror(0.12), 0.90)),
            Label("lap_flush or M4 bolt, 4 per joint", "pin", (mirror(0.64), 0.90)),
        ], margin=0.06)])
    return rows, 860


def step_5_2() -> Figure:
    p, g = pulled(pins("crossbar lap"), 45.0)
    items = parts(["crossbar mid"], DONE) + parts(["crossbar end-"], NEW, (0.0, -45.0, 0.0)) + parts(["crossbar end+"], NEW, (0.0, 45.0, 0.0)) + p
    return [[Panel(items, 25.0, 26.0, guides=g, labels=[
        Label("05g", "crossbar mid", (0.50, 0.90)), Label("05h", "crossbar end-", (0.10, 0.40)), Label("05h", "crossbar end+", (0.90, 0.88)),
        Label("lap_flush, 4 per joint", "pin", (0.28, 0.74)),
    ])]], 560


def step_5_3() -> Figure:
    p, g = pulled(pins("arm-crossbar"), 60.0, (-50.0, 0.0, 0.0))
    items = parts(ARM_L + ARM_R) + parts(CROSSBAR, NEW, (-50.0, 0.0, 0.0)) + fitted(pins("arm lap")) + p
    items += [Item("fitted pin", q.solid.translate([-50.0, 0.0, 0.0]), NEW) for q in pins("crossbar lap")]
    return [[Panel(items, FRONT, 34.0, guides=g, labels=[
        Label("crossbar", "crossbar mid", (0.30, 0.90)), Label("05c", "arm tip-", (0.72, 0.84)), Label("05c", "arm tip+", (0.14, 0.26)),
        Label("05a", "arm hub-", (0.92, 0.30)), Label("05a2", "arm hub+", (0.56, 0.10)), Label("m4_23 or M4 bolt\n2 per side", "pin", (0.44, 0.93)),
    ], arrows=[Arrow([(-470.0, -60.0, 135.0), (-432.0, -60.0, 135.0)])])]], 680


AIM_STUDS, AIM_KNOBS = [f"aim stud {i}" for i in range(1, 5)], [f"aim knob {i}" for i in range(1, 5)]
AIM_SCREWS = AIM_STUDS + AIM_KNOBS
BEHIND = {"az": 212.0, "el": 24.0}


def arm_done(move: Callable[[m3d.Manifold], m3d.Manifold] = lambda m: m, color: str = DONE, cradle: bool = True) -> List[Item]:
    names = ARM_L + ARM_R + CROSSBAR + (["aim plate", "cradle", *AIM_SCREWS] if cradle else [])
    joints = ("arm lap", "crossbar lap", "arm-crossbar") + (("plate-crossbar",) if cradle else ())
    return [Item(n, move(kit().parts[n]), color) for n in names] + [Item("fitted pin", move(p.solid), color) for p in pins(*joints)]


def step_5_4() -> Figure:
    p, g = pulled(pins("plate-crossbar"), 60.0)
    items = arm_done(cradle=False) + parts(["aim plate"], NEW, (26.0, 0.0, 0.0)) + p
    return [[Panel(items, 32.0, 28.0, guides=g, focus=[-430, -120, 80, -330, 120, 190], labels=[
        Label("22, dome\ntowards you", "aim plate", (0.30, 0.14)), Label("m4_14 × 4", "pin", (0.20, 0.86)), Label("crossbar 05g", "crossbar mid", (0.84, 0.12)),
    ])]], 620


def step_5_5() -> Figure:
    """Studs through the cradle from the phone side, cradle onto the dome, knobs on from behind."""
    base = arm_done(cradle=False) + parts(["aim plate"]) + fitted(pins("plate-crossbar"))
    asm = kit()
    guides = []
    for s, k in zip(AIM_STUDS, AIM_KNOBS, strict=True):
        bs, bk = asm.parts[s].bounding_box(), asm.parts[k].bounding_box()
        y, z = (bs[1] + bs[4]) / 2.0, (bs[2] + bs[5]) / 2.0
        guides.append(Guide((bs[0] + 105.0, y, z), (bs[0] + 42.0, y, z)))
        guides.append(Guide((bk[3] - 46.0, y, z), (bk[3], y, z)))
    left = Panel(base + parts(["cradle"], NEW, (42.0, 0.0, 0.0)) + parts(AIM_STUDS, PIN, (105.0, 0.0, 0.0)), 32.0, 26.0, "Studs in, cradle onto the dome", guides=guides[::2], focus=[-430, -100, 70, -290, 100, 200], labels=[
        Label("23 studs × 4", "aim stud 1", (0.20, 0.88)), Label("06", "cradle", (0.22, 0.14)), Label("22", "aim plate", (0.80, 0.16)),
    ])
    right = Panel(base + parts(["cradle"]) + parts(AIM_STUDS, PIN) + parts(AIM_KNOBS, NEW, (-46.0, 0.0, 0.0)), **BEHIND, title="From behind: knobs, round side first", guides=guides[1::2], focus=[-480, -80, 70, -390, 80, 200], labels=[
        Label("23 knobs × 4", "aim knob 4", (0.22, 0.12)), Label("crossbar 05g", "crossbar mid", (0.82, 0.88)),
    ])
    return [[left, right]], 620


# ─────────────────────────────────────────────────────────────────────────────
# 6. Hang the arm
# ─────────────────────────────────────────────────────────────────────────────


def machine() -> List[Item]:
    """Everything up to the end of section 4."""
    return deck_done() + parts(["cap"]) + fitted(pins(*PLATTER_PINS, "platter hold-down"))


def step_6_1() -> Figure:
    """04b takes its bushing from the outside, 04c from the platter side."""
    z = xg.XL_PARAMS["pivot_z"]
    lift = 48.0
    for tower, bushing, out in (("tower-", "bushing tilt-", -1.0), ("tower+", "bushing tilt+", -1.0)):
        path = max(ks.overlap(kit().parts[bushing].translate([0.0, out * d, 0.0]), kit().parts[tower]) for d in range(0, 31, 2))
        if path > ks.CONTACT_TOL:
            raise RuntimeError(f"{bushing} cannot go into {tower} this way")
    left = Panel(machine() + parts(["bushing tilt-"], NEW, (0.0, -lift, 0.0)), 238.0, 22.0, "Tower 04b: from the outside", focus=[-70, -375, 60, 70, -262, 195], labels=[
        Label("16", "bushing tilt-", (0.74, 0.40)), Label("04b", "tower-", (0.12, 0.62)),
    ], arrows=[Arrow([(0.0, -340.0, z), (0.0, -311.0, z)])])
    right = Panel(machine() + parts(["bushing tilt+"], NEW, (0.0, -lift, 0.0)), 238.0, 22.0, "Tower 04c: from the platter side", focus=[-70, 230, 60, 70, 320, 195], labels=[
        Label("16", "bushing tilt+", (0.74, 0.40)), Label("04c", "tower+", (0.12, 0.44)),
    ], arrows=[Arrow([(0.0, 258.0, z), (0.0, 297.0, z)])])
    return [[left, right]], 620


def step_6_2() -> Figure:
    bushings = parts(["bushing tilt-", "bushing tilt+"])
    items = machine() + bushings + arm_done(lambda m: m.translate([0.0, 0.0, 130.0]), NEW)
    return [[Panel(items, FRONT, 28.0, labels=[
        Label("05a at 04b", "arm hub-", (0.90, 0.10)), Label("04b", "tower-", (0.94, 0.60)), Label("04c", "tower+", (0.46, 0.14)), Label("05a2", "arm hub+", (0.22, 0.08)),
    ], arrows=[Arrow([(-70.0, s * 282.0, 225.0), (-70.0, s * 282.0, 160.0)]) for s in (-1.0, 1.0)])]], 720


def step_6_3() -> Figure:
    bushings = parts(["bushing tilt-", "bushing tilt+"])
    row = []
    for joint, washer, out, az, title, focus in (
        ("tilt pivot -Y", "pivot washer-", -1.0, 238.0, "Tower 04b: thick washer, spigot in", [-75, -420, 60, 75, -262, 195]),
        ("tilt pivot +Y", "pivot washer+", 1.0, 122.0, "Tower 04c: thin washer", [-75, 262, 60, 75, 420, 195]),
    ):
        p, g = pulled(pins(joint), 80.0)
        left_side = az > 180.0
        row.append(Panel(machine() + bushings + arm_done() + parts([washer], NEW, (0.0, out * 32.0, 0.0)) + p, az, 22.0, title, guides=g, focus=focus, labels=[
            Label("pivot_pin", "pin", (0.84 if left_side else 0.16, 0.72)), Label("21 washer", washer, (0.84 if left_side else 0.16, 0.36)),
            Label("arm", "arm hub-" if left_side else "arm hub+", (0.16 if left_side else 0.84, 0.26)),
        ]))
    return [row], 620


LOCK_DEG = 45.0


def tilted(deg: float = LOCK_DEG) -> Callable[[m3d.Manifold], m3d.Manifold]:
    return lambda m: ks.tilt(m, deg, kit().pivot_z)


def step_6_4() -> Figure:
    asm, X = kit(), xg.XL_PARAMS
    locks = ks.lock_pins(asm, LOCK_DEG)
    pivots = fitted(pins("tilt pivot -Y", "tilt pivot +Y"))
    still = machine() + parts(["bushing tilt-", "bushing tilt+", "pivot washer-", "pivot washer+"]) + pivots
    back = [Item("lock", m.translate([0.0, s * 45.0, 0.0]), PIN) for m, s in zip(locks, (-1.0, 1.0), strict=True)]
    r = X["tilt_lock_r"]
    in_hole = {d: (-r * math.cos(math.radians(d)), -X["stepper_tower_outer_y"], asm.pivot_z + r * math.sin(math.radians(d))) for d in X["tilt_lock_degs"]}
    guides = [Guide((in_hole[LOCK_DEG][0], s * 330.0, in_hole[LOCK_DEG][2]), (in_hole[LOCK_DEG][0], s * 312.0, in_hole[LOCK_DEG][2])) for s in (-1.0, 1.0)]
    left = Panel(still + arm_done(tilted()) + back, FRONT, 24.0, "Swing the arm up, lock both sides", guides=guides, width=1.2, labels=[
        Label("lock_pin", "lock", (0.90, 0.16)),
    ], arrows=[Arrow([(-330.0 * math.cos(math.radians(a)), -330.0, asm.pivot_z + 330.0 * math.sin(math.radians(a))) for a in np.linspace(4.0, 40.0, 24)])])
    spots = {15.0: (0.12, 0.62), 30.0: (0.12, 0.45), 45.0: (0.14, 0.27), 60.0: (0.30, 0.16)}
    right = Panel(still + arm_done(tilted()), 270.0, 0.0, "Tower 04b from the outside", focus=[-75, -312, 70, 62, -300, 200], labels=[
        Label(f"{d:.0f}°", in_hole[d], spots[d]) for d in spots
    ])
    return [[left, right]], 620


# ─────────────────────────────────────────────────────────────────────────────
# 7. Phone
# ─────────────────────────────────────────────────────────────────────────────


def phone(off: Offset = (0.0, 0.0, 0.0), move: Callable[[m3d.Manifold], m3d.Manifold] = lambda m: m) -> List[Item]:
    """The cased phone of the simulation, with the camera bump on the platter side."""
    b = kit().phone.bounding_box()
    size = [b[i + 3] - b[i] for i in range(3)]
    stand = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    body = ks.moved(cg.rounded_rect_prism(size[1], size[2], size[0], r=11.0), stand, (b[0], (b[1] + b[4]) / 2, (b[2] + b[5]) / 2))
    bump = ks.moved(cg.rounded_rect_prism(40.0, 72.0, 3.5, r=10.0), stand, (b[3], b[4] - 26.0, kit().pivot_z))
    lenses = [ks.moved(m3d.Manifold.cylinder(2.5, 7.5, 7.5, quality=48), stand, (b[3] + 3.5, b[4] - 26.0 + dy, kit().pivot_z + dz)) for dy, dz in ((8.0, 18.0), (8.0, -18.0), (-9.0, 0.0))]
    shift = list(off)
    return [
        Item("phone", move(body.translate(shift)), PHONE), Item("bump", move(bump.translate(shift)), "#7A8391"),
        *(Item("lens", move(m.translate(shift)), MARKER) for m in lenses),
    ]


PHONE_VIEW = {"az": 32.0, "el": 26.0}


def step_7_1() -> Figure:
    return [[Panel(arm_done() + phone((85.0, 0.0, 0.0)), **PHONE_VIEW, focus=[-430, -150, 70, -300, 150, 200], labels=[
        Label("cradle 06", "cradle", (0.12, 0.30)), Label("camera faces\nthe platter", "lens", (0.86, 0.88)),
    ], arrows=[Arrow([(-325.0, -30.0, 135.0), (-388.0, -30.0, 135.0)])])]], 640


def step_7_2() -> Figure:
    items, arrows = arm_done() + phone(), []
    for n in CLIPS:
        b = kit().parts[n].bounding_box()
        s = 1.0 if (b[2] + b[5]) / 2 > kit().pivot_z else -1.0
        items += parts([n], PIN, (0.0, 0.0, s * 34.0))
        y, z = (b[1] + b[4]) / 2, b[5] if s > 0 else b[2]
        arrows.append(Arrow([(b[3] + 1.0, y, z + s * 30.0), (b[3] + 1.0, y, z + s * 4.0)], width=4.0))
    return [[Panel(items, **PHONE_VIEW, focus=[-430, -140, 45, -380, 140, 226], arrows=arrows, labels=[
        Label("19 × 4", CLIPS[1], (0.12, 0.14)), Label("keep clear\nof the camera", "bump", (0.90, 0.50)),
    ])]], 660


def step_7_3() -> Figure:
    """The camera turns towards the knobs you tighten."""
    row = []
    for up, side, title, hot in (
        (4.0, 0.0, "Up: tighten the two upper knobs", [2, 4]),
        (0.0, 4.0, "Sideways: tighten the two on that side", [3, 4]),
    ):
        ride = lambda m, u=up, s=side: xg.xl_aim_world(m, u, s)  # noqa: E731
        items = arm_done(cradle=False) + parts(["aim plate"]) + fitted(pins("plate-crossbar"))
        items += [Item("cradle", ride(kit().parts["cradle"]), DONE)] + phone(move=ride) + [Item(n, ride(kit().parts[n]), DONE) for n in CLIPS]
        for i, (stud, knob) in enumerate(xg.xl_aim_screws(up, side), start=1):
            items += [Item("stud", stud, PIN), Item("tighten" if i in hot else "loosen", knob, NEW if i in hot else "#B8C0CC")]
        row.append(Panel(items, **BEHIND, title=title, focus=[-450, -95, 75, -390, 95, 195], labels=[
            Label("tighten", "tighten", (0.16, 0.12) if up else (0.14, 0.16)), Label("loosen first", "loosen", (0.20, 0.92) if up else (0.86, 0.90)),
        ]))
    return [row], 620


def step_cables() -> Figure:
    """Only when electronics go on: one cable bundle on the -Y side, held by the clips and rail saddles of part 20."""
    saddles, cable = xg.xl_cable_route_standin()
    on_frame, on_arm = xg.xl_cable_clip_spots()
    still = machine() + parts(["bushing tilt-", "bushing tilt+", "pivot washer-", "pivot washer+"]) + fitted(pins("tilt pivot -Y", "tilt pivot +Y"))
    under = [Item("saddle", saddles, PIN), Item("cable", cable, MARKER)] + [Item(n, m, PIN) for n, m in on_frame.items()]
    left = Panel(parts(FRAME) + fitted(pins("rail-tower")) + under, 60.0, 30.0, "Under the platter and up tower 04b", focus=[-70, -330, 0, 70, -80, 215], labels=[
        Label("20 rail saddles", "saddle", (0.70, 0.84)), Label("20 clip in\nthe window", "clip 04b window", (0.86, 0.40)),
        Label("20 clip over\nthe arch", "clip 04b arch", (0.52, 0.18)),
    ])
    move = tilted(30.0)
    on_yoke = [Item(n, move(m), PIN) for n, m in on_arm.items()]
    right = Panel(still + arm_done(move) + on_yoke, 300.0, 30.0, "Along the -Y arm and the crossbar", labels=[
        Label("20 clips on the top edge\nof the arm", "clip arm 2", (0.66, 0.10)), Label("20 clips under\nthe crossbar", "clip crossbar 1", (0.18, 0.12)),
    ])
    return [[left, right]], 640


def step_spring() -> Figure:
    """Optional: a steel spring on the +Y side takes part of the arm's weight. Its arm bolt replaces one lap pin."""
    z = kit().pivot_z
    px, pz = xg.XL_PARAMS["spring_peg_xz"]

    def replaced(pin: ks.Pin) -> bool:
        b = pin.solid.bounding_box()
        return b[1] > 0.0 and abs((b[0] + b[3]) / 2.0 - px) < 3.0 and abs((b[2] + b[5]) / 2.0 - z - pz) < 3.0

    lap_pins = [q for q in pins("arm lap") if q.solid.bounding_box()[1] > 0.0]
    kept = [q for q in lap_pins if not replaced(q)]
    if len(kept) != len(lap_pins) - 1:
        raise RuntimeError("the spring bolt must replace exactly one arm pin")
    still = parts(FRAME) + parts(["bushing tilt+", "pivot washer+"]) + fitted(pins("rail-tower", "tilt pivot +Y"))
    still = [i for i in still if i.name != "tower-"]
    X, deg = xg.XL_PARAMS, 30.0
    y_out, hook = X["tower_outer_y"], X["spring_hook_xz"]
    left = Panel(still, 90.0, 0.0, "Tower 04c from the outside", focus=[-75, 300, 65, 75, 318, 205], labels=[
        Label(f"4.3 mm hole: {hook[1]:.0f} mm up and\n{hook[0]:.0f} mm back from the pivot", (hook[0], y_out, z + hook[1]), (0.27, 0.15)),
        Label("pivot", "pivot washer+", (0.86, 0.40)),
    ])
    move, (hook_bolt, peg_bolt, _) = tilted(deg), xg.xl_spring_parts(deg)
    peg = xg.xl_spring_state(deg)["peg"]
    p0, p1 = np.array([hook[0], X["tower_inner_y"] - 9.8, z + hook[1]]), np.array([peg[0], X["arm_y_outer"] + 13.8, z + peg[1]])
    length = float(np.linalg.norm(p1 - p0))
    coil = [m3d.Manifold.cylinder(length, 0.8, 0.8, quality=12)]
    coil += [m3d.Manifold.cylinder(1.7, 4.8, 4.8, quality=32).translate([0.0, 0.0, float(t)]) for t in np.arange(9.0, length - 10.0, 2.6)]
    coil += [m3d.Manifold.cylinder(length - 19.0, 4.0, 4.0, quality=32).translate([0.0, 0.0, 9.0])]
    d = (p1 - p0) / length
    side = np.cross([0.0, 1.0, 0.0], d)
    side /= np.linalg.norm(side)
    basis = np.column_stack([side, np.cross(d, side), d])
    spring = cg.union_all(coil).transform(np.column_stack([basis, p0]))
    arm = [Item(n, move(kit().parts[n]), DONE) for n in ARM_R] + [Item("fitted pin", move(q.solid), DONE) for q in kept]
    bolts = [Item("hook bolt", hook_bolt, PIN), Item("peg bolt", peg_bolt, PIN), Item("spring", spring, NEW)]
    right = Panel(still + arm + bolts, 208.0, 48.0, "Arm at 30°, from above", focus=[-165, 262, 120, 25, 318, 235], labels=[
        Label("tower 04c", "tower+", (0.84, 0.90)), Label("M4 × 30\nin the tower", "hook bolt", (0.14, 0.14)),
        Label("M4 × 30\nin the arm", "peg bolt", (0.14, 0.46)), Label("spring", "spring", (0.56, 0.10)),
    ])
    row = [left, right]
    return [row], 620


def step_finished() -> Figure:
    move = tilted()
    items = machine() + parts(["bushing tilt-", "bushing tilt+", "pivot washer-", "pivot washer+"]) + fitted(pins("tilt pivot -Y", "tilt pivot +Y"))
    items += [Item("lock", m, PIN) for m in ks.lock_pins(kit(), LOCK_DEG)]
    items += arm_done(move) + phone(move=move) + [Item(n, move(kit().parts[n]), PIN) for n in CLIPS]
    return [[Panel(items, 318.0, 26.0, arrows=[turn_arrow(235.0, 56.0, 285.0, 355.0)], margin=0.04)]], 760


STEPS: Dict[str, Callable[[], Figure]] = {
    "1": step_1,
    "2-1": step_2_1, "2-2": step_2_2, "2-3": step_2_3, "2-4": step_2_4, "2-5": step_2_5,
    "3-1": step_3_1, "3-2": step_3_2, "3-3": step_3_3,
    "4-1": step_4_1, "4-2": step_4_2, "4-3": step_4_3, "4-3-markers": step_4_3_markers, "4-4": step_4_4, "4-5": step_4_5, "4-6": step_4_6, "4-7": step_4_7,
    "5-1": step_5_1, "5-2": step_5_2, "5-3": step_5_3, "5-4": step_5_4, "5-5": step_5_5,
    "6-1": step_6_1, "6-2": step_6_2, "6-3": step_6_3, "6-4": step_6_4,
    "7-1": step_7_1, "7-2": step_7_2, "7-3": step_7_3, "cables": step_cables, "spring": step_spring,
    "finished": step_finished,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Draw the assembly pictures for the manual XL guide.")
    parser.add_argument("--step", action="append", choices=list(STEPS), help="Draw only this picture (can be repeated).")
    parser.add_argument("--out", default=str(OUT_DIR), help="Folder for the pictures.")
    args = parser.parse_args()
    for name in args.step or STEPS:
        rows, height = STEPS[name]()
        path = Path(args.out) / f"{name}.png"
        draw_figure(rows, path, (W, height))
        print(f"[OK] {name:12s} {path.stat().st_size / 1024:5.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
