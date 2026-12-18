# SPDX-License-Identifier: AGPL-3.0-or-later
"""XL phone mount: aims 4° up, down, left and right on the old cradle's pin holes, and locks there without play."""

from __future__ import annotations

import itertools
import math
import sys
from pathlib import Path

import manifold3d as m3d
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT / "cad" / "autorig_xl", REPO_ROOT / "cad" / "motorized_rig"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_autorig_xl as xg  # noqa: E402

A, X = xg.XL_AIM, xg.XL_PARAMS
LIM = A["max_deg"]
CORNERS = list(itertools.product((-LIM, 0.0, LIM), repeat=2))


def _vol(a: m3d.Manifold, b: m3d.Manifold) -> float:
    return float((a ^ b).volume())


@pytest.fixture(scope="module")
def rig():
    return {
        "plate": xg.build_xl_aim_plate()[0],
        "cradle": xg.build_xl_iphone_cradle_landscape()[1],
        "crossbar": xg.build_xl_crossbar_3piece()[0],
        "phone": m3d.Manifold.cube([168.0, 83.0, 13.0], center=True).translate([0.0, 0.0, 14.2]),
    }


def test_plate_uses_the_four_pin_holes_the_cradle_had(rig) -> None:
    for y, dz in itertools.product((-17.0, 17.0), repeat=2):
        rod = m3d.Manifold.cylinder(40.0, 1.9, 1.9, quality=24).rotate([0.0, 90.0, 0.0]).translate([-430.0, y, X["pivot_z"] + dz])
        assert _vol(rod, rig["plate"] + rig["crossbar"]) < 0.01
        assert _vol(rod.translate([0.0, 0.0, 3.0]), rig["plate"]) > 1.0
    # Same pin, with the slack the fit test proves; the old cradle joint had 0.45 mm
    assert (14.1 + 0.25) - (A["web"] + 10.0) == pytest.approx(0.25, abs=0.01)


def test_plate_takes_steel_bolts_too(rig) -> None:
    """M4 socket head (Ø7 × 4) in each pin recess, under the cradle at every aim."""
    heads = [m3d.Manifold.cylinder(4.0, 3.5, 3.5, quality=32).translate([x, y, A["web"] + 0.02]) for x, y in itertools.product((-17.0, 17.0), repeat=2)]
    bolts = xg.xl_mount_to_world(sum(heads[1:], heads[0]), cradle=False)
    assert _vol(bolts, rig["plate"]) < 0.01
    for up, side in CORNERS:
        assert _vol(bolts, xg.xl_mount_to_world(rig["cradle"], up, side)) < 0.01


@pytest.mark.parametrize(("up", "side"), CORNERS)
def test_joint_runs_free_and_stays_seated_at_every_aim(rig, up: float, side: float) -> None:
    cradle, phone = xg.xl_mount_to_world(rig["cradle"], up, side), xg.xl_mount_to_world(rig["phone"], up, side)
    still = rig["plate"] + rig["crossbar"]
    assert _vol(cradle + phone, still) < 0.05
    # The cup stays on the dome: 0.3 mm closer and they press into each other
    assert _vol(cradle.translate([-0.3, 0.0, 0.0]), rig["plate"]) > 1.0
    for stud, knob in xg.xl_aim_screws(up, side):
        assert _vol(stud, cradle + phone + still) < 0.05 and _vol(knob, cradle + still) < 0.05 and _vol(stud, knob) < 0.05
        # Pulling the stud tight bears on the cradle, and the knob bears on the plate
        assert _vol(stud.translate([-0.4, 0.0, 0.0]), cradle) > 0.5
        assert _vol(knob.translate([0.4, 0.0, 0.0]), rig["plate"]) > 0.5
        assert stud.bounding_box()[0] < knob.bounding_box()[0], "the knob has run off the thread"


def test_camera_turns_towards_the_tightened_knobs() -> None:
    def reach(up: float, side: float):
        return [a.bounding_box()[3] - b.bounding_box()[0] for a, b in xg.xl_aim_screws(up, side)]

    level = reach(0.0, 0.0)
    for (y, z), up, side, now in zip(xg.XL_AIM_STUDS, reach(LIM, 0.0), reach(0.0, LIM), level, strict=True):
        assert (up < now) == (z > 0.0), "aiming up shortens the upper studs"
        assert (side < now) == (y > 0.0), "aiming to +Y shortens the studs on that side"


def test_guide_figures_for_a_quarter_turn() -> None:
    quarter = A["thread_pitch"] / 4.0
    assert math.degrees(math.atan(quarter / A["stud_y"])) == pytest.approx(1.1, abs=0.1)
    assert math.degrees(math.atan(quarter / A["stud_x"])) == pytest.approx(2.1, abs=0.1)


def _finger_pull(mu: float, torque_nmm: float = 300.0) -> float:
    """Pull in a stud for 0.3 N·m on its knob, a modest finger grip on Ø19 mm, with friction in the thread and the 45° seat."""
    r_mean = A["thread_r"] - A["thread_depth"] / 2.0
    lead, f = A["thread_pitch"] / (2.0 * math.pi * r_mean), mu / math.cos(math.radians(45.0))
    r_seat = A["ball_r"] * math.sin(math.radians(45.0))
    return torque_nmm / (r_mean * (lead + f) / (1.0 - lead * f) + mu * r_seat / math.sin(math.radians(45.0)))


def test_thread_does_not_unwind() -> None:
    r_mean = A["thread_r"] - A["thread_depth"] / 2.0
    assert A["thread_pitch"] / (2.0 * math.pi * r_mean) < 0.2 / math.cos(math.radians(45.0))  # PLA on PLA: 0.2 at the least


def test_finger_tight_knobs_hold_the_phone() -> None:
    # A 10 N push on the end of the phone: the two studs on one side gain pull and the two on the other side lose as much.
    # Nothing moves until the losing pair goes slack
    change = 10.0 * 84.0 / (4.0 * A["stud_x"])
    assert _finger_pull(mu=0.4) > 3.0 * change
    # The ears must not creep at the largest pull (slippery plastic): under 10 MPa where they leave the core of plate 22
    arm = A["stud_y"] - A["core"] / 2.0
    thick = A["core_h"] + (A["ear_h"] - A["core_h"]) * 0.2
    stress = _finger_pull(mu=0.2) * arm / (2.0 * A["ear_r"] * thick**2 / 6.0)
    assert stress < 10.0


def test_screw_set_is_four_studs_and_four_knobs() -> None:
    bodies = xg.build_xl_aim_screw_set().decompose()
    assert len(bodies) == 8
    assert all(abs(b.bounding_box()[2]) < 1e-3 for b in bodies), "every piece lies on the bed"
