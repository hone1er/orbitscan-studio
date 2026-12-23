# SPDX-License-Identifier: AGPL-3.0-or-later
"""XL frame changes after the first real build: bolts in place of pins, pivot washers, cable clips and the support spring.

Checked on the CAD builders directly, so they run without writing any print files.
"""

from __future__ import annotations

import sys
from pathlib import Path

import manifold3d as m3d
import numpy as np
import pytest
import trimesh

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT / "cad" / "autorig_xl", REPO_ROOT / "cad" / "motorized_rig"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_autorig_xl as xg  # noqa: E402

X = xg.XL_PARAMS
Z_PIV = X["pivot_z"]


def _vol(a: m3d.Manifold, b: m3d.Manifold) -> float:
    return float((a ^ b).volume())


@pytest.fixture(scope="module")
def yoke():
    return xg.build_xl_yoke_arm_segments()[0], xg.build_xl_crossbar_3piece()[0]


def test_arm_parts_fit_the_first_printed_rigs(yoke) -> None:
    """People have these parts in plastic: 10 mm arms, 4.3 mm holes for pins or M4 bolts, no brace."""
    arms, _ = yoke
    assert X["arm_y_outer"] - X["arm_y_inner"] == pytest.approx(10.0)
    beyond = m3d.Manifold.cube([300.0, 5.0, 40.0], center=True).translate([-250.0, -(X["arm_y_outer"] + 2.6), Z_PIV])
    inside = m3d.Manifold.cube([200.0, 5.0, 40.0], center=True).translate([-280.0, -(X["arm_y_inner"] - 2.6), Z_PIV])
    assert _vol(beyond + inside, arms) < 0.01
    for x in X["arm_lap_bolt_xs"]:
        for dz in (-9.0, 9.0):
            bolt = m3d.Manifold.cylinder(30.0, 2.0, 2.0, quality=24).rotate([-90.0, 0.0, 0.0]).translate([x, X["arm_y_inner"] - 10.0, Z_PIV + dz])
            assert _vol(bolt, arms) < 0.01, f"M4 bolt is blocked at {x}, {dz}"


def test_support_spring_clears_tower_and_arm_over_the_whole_swing(yoke) -> None:
    """From level, below the lowest lock position, to past the firmware's 65° limit."""
    arms, crossbar = yoke
    tower = xg.build_xl_tower_idler()[0]
    for deg in range(0, 76, 3):
        hook, peg, spring = xg.xl_spring_parts(float(deg))
        turned = (arms + crossbar).translate([0.0, 0.0, -Z_PIV]).rotate([0.0, float(deg), 0.0]).translate([0.0, 0.0, Z_PIV])
        assert _vol(hook, tower + turned) < 0.05 and _vol(peg, tower + turned) < 0.05, deg
        assert spring.min_gap(tower + turned, 10.0) > 2.0, f"spring comes too close at {deg}°"
        # Both bolts go through their own part: shifted 3 mm they must hit plastic
        assert _vol(hook.translate([3.0, 0.0, 0.0]), tower) > 20.0 and _vol(peg.translate([3.0, 0.0, 0.0]), turned) > 20.0, deg
        st = xg.xl_spring_state(float(deg))
        assert 0.0 < st["stretch"] < xg.XL_SPRING["max_stretch"], deg
        assert st["torque"][0] > 0.0, "the spring must lift the arm, not push it down"


def test_support_spring_pulls_less_as_the_arm_gets_lighter() -> None:
    """The arm's pull on the motor falls with the cosine of its angle, so the spring's must fall too."""
    torque = [xg.xl_spring_state(d)["torque"][1] for d in (15.0, 30.0, 45.0, 60.0)]
    assert torque == sorted(torque, reverse=True) and torque[-1] < 0.75 * torque[0]


def test_socket_reaches_tower_foot_nuts() -> None:
    """Bolted feet: a 7 mm socket (11 mm across) must fit over each nut on top of the foot."""
    top = 18.2 + X["tower_foot_t"]
    for tower, sy in ((xg.build_xl_tower_stepper_pg()[0], -1.0), (xg.build_xl_tower_idler()[0], 1.0)):
        for bx in X["tower_foot_xs"]:
            for by in X["tower_foot_ys"]:
                socket = m3d.Manifold.cylinder(40.0, 5.5, 5.5, quality=32).translate([bx, sy * by, top + 0.1])
                assert _vol(socket, tower) < 0.05


def test_tilt_gearmotor_bolts_to_its_tower() -> None:
    """MG-series output face: Ø25 pilot and 4x M4 on a Ø35 circle. The tower once had a 31 x 31 mm pattern the motor lacks."""
    tower, gm = xg.build_xl_tower_stepper_pg()[0], xg.xl_tilt_gearmotor()
    for name, part in gm.items():
        assert _vol(part, tower) < 0.05, name
    # The heads bear on the wall, and an M4 x 12 goes 6.2 mm into holes that are 8 mm deep
    assert _vol(gm["screws"].translate([0.0, -0.3, 0.0]), tower) > 4.0
    # Turned 45 degrees, the screws must hit plastic: the holes are where the drawing puts them, not just anywhere
    turned = gm["screws"].translate([0.0, 0.0, -Z_PIV]).rotate([0.0, 45.0, 0.0]).translate([0.0, 0.0, Z_PIV])
    assert _vol(turned, tower) > 100.0


def test_tilt_motor_torque_is_what_the_motor_gives_not_the_gearbox_limit() -> None:
    lo, hi = xg.TILT_MOTOR["vref"]
    assert 4.6 < xg.tilt_motor_torque_nm(lo) < xg.tilt_motor_torque_nm(hi) < xg.TILT_MOTOR["gearbox_limit_nm"]
    assert xg.tilt_motor_torque_nm(2.5) <= 0.52 * 20.0 * 0.80 + 1e-9


def test_pivot_washers_carry_the_pin_on_the_tower_wall() -> None:
    f = xg._xl_fasteners()
    y_w = X["pivot_washer_out_y"]
    c8 = 3.95 * 0.9238795
    cases = (
        ("04b", xg.build_xl_tower_stepper_pg()[0], -1.0, f["pivot_washer_04b"].rotate([-90.0, 0.0, 0.0])),
        ("04c", xg.build_xl_tower_idler()[0], 1.0, f["pivot_washer_04c"].rotate([90.0, 0.0, 0.0])),
    )
    for name, tower, sy, washer in cases:
        w = washer.translate([0.0, sy * y_w, Z_PIV])
        pin = f["pivot_pin"].translate([0.0, 0.0, -c8]).rotate([0.0, 0.0, -sy * 90.0]).translate([0.0, sy * y_w, Z_PIV])
        assert _vol(w, tower) < 0.05 and _vol(pin, tower + w) < 0.05, name
        assert _vol(w.translate([0.0, -sy * 0.5, 0.0]), tower) > 50.0, f"{name} washer does not bear on the tower"
        assert _vol(pin.translate([0.0, -sy * 0.5, 0.0]), w) > 5.0, f"{name} pin head does not bear on the washer"
    # One pin length fits both towers
    assert y_w - X["stepper_tower_outer_y"] == 8.0 and y_w - X["tower_outer_y"] == 4.0


@pytest.mark.parametrize("t", [10.0, 14.0])
def test_cable_clip_springs_onto_its_plate(t: float) -> None:
    plate = m3d.Manifold.cube([t, 30.0, 40.0]).translate([-t / 2.0, -30.0, -10.0])
    assert _vol(xg.build_xl_cable_clip(t, fit=0.0), plate) < 0.01
    grip = _vol(xg.build_xl_cable_clip(t), plate)
    assert 1.0 < grip < 40.0, f"clip for {t} mm should press lightly on the plate, overlap {grip:.1f} mm³"


def test_cable_route_and_clips_clear_the_platter() -> None:
    saddles, cable = xg.xl_cable_route_standin()
    assert (saddles + cable).bounding_box()[5] < X["platter_deck_bot_z"] - 2.0
    on_frame, on_arm = xg.xl_cable_clip_spots()
    assert set(on_frame) == {"clip 04b window", "clip 04b arch"} and len(on_arm) == 5


def _hex_nut(height: float, af: float = 7.0) -> m3d.Manifold:
    return m3d.Manifold.cylinder(height, af / 3**0.5, af / 3**0.5, 6)


@pytest.fixture(scope="module")
def collar():
    return xg.build_xl_nema17_rear_collar()


@pytest.mark.parametrize("motor_len, gearbox_len", [(38.0, 50.0), (39.0, 51.0), (40.0, 52.0), (47.0, 50.0), (49.0, 52.0)])
def test_rear_collar_fits_the_measured_gearmotor(collar, motor_len: float, gearbox_len: float) -> None:
    """Both motors at both ends of their length tolerance, turned any of four ways, with plugs, grommet and wires."""
    for turn in (0.0, 90.0, 180.0, 270.0):
        for name, part in xg.xl_tilt_motor_shape(motor_len, gearbox_len).items():
            assert _vol(collar[1], part.rotate([0.0, 0.0, turn])) == pytest.approx(0.0, abs=1e-6), f"{name} at {turn}°"
    # The wires come out behind the collar
    wires_z = xg.xl_tilt_motor_shape(motor_len, gearbox_len)["grommet"].bounding_box()[2]
    assert wires_z - collar[1].bounding_box()[5] >= 4.5


def test_rear_collar_slides_on_from_either_end(collar) -> None:
    """From the shaft end before the motor is on the tower, or over the motor and its wires afterwards."""
    for turn in (0.0, 90.0):
        for name, part in xg.xl_tilt_motor_shape().items():
            part = part.rotate([0.0, 0.0, turn])
            for d in range(0, 100, 3):
                assert _vol(collar[1].translate([0.0, 0.0, float(d)]), part) < 1e-6, f"{name} blocks it from the wire end"
                if name not in ("grommet", "wires"):
                    assert _vol(collar[1].translate([0.0, 0.0, -float(d)]), part) < 1e-6, f"{name} blocks it from the shaft end"


def test_rear_collar_holds_the_motor_snugly(collar) -> None:
    for side, fits in ((42.3, True), (42.8, False)):
        seat = m3d.Manifold.cube([side, side, 22.0], center=True).translate([0.0, 0.0, 62.0])
        seat = seat ^ m3d.Manifold.cylinder(80.0, 27.0, 27.0, quality=72)
        assert (_vol(seat, collar[1]) < 1e-6) is fits


def test_rear_collar_nuts_slide_in_and_cannot_turn(collar) -> None:
    """Washer and nut (plain or locking) go in from the side; the bolt comes through 04b from the platter side."""
    cx, cz = X["collar_bolt_x"], X["collar_bolt_dz"]
    for sx in (-1.0, 1.0):
        for y in (-cz, cz):
            for d in np.arange(0.0, 14.1, 0.5):
                at = [sx * (cx + float(d)), y, 7.02]
                assert _vol(m3d.Manifold.cylinder(0.8, 4.5, 4.5, quality=36).translate(at), collar[1]) < 1e-6
                for h in (3.2, 5.0):
                    for z in (7.02, 7.82):  # without and with a washer
                        assert _vol(_hex_nut(h).translate([at[0], y, z]), collar[1]) < 1e-6
            bolt = m3d.Manifold.cylinder(25.0, 2.0, 2.0, quality=24).translate([sx * cx, y, -6.0])
            assert _vol(bolt, collar[1]) < 1e-6
            assert _vol(_hex_nut(3.2, 6.8).rotate([0.0, 0.0, 30.0]).translate([sx * cx, y, 7.82]), collar[1]) > 0.5
            seat = m3d.Manifold.cylinder(0.2, 4.5, 4.5, quality=36).translate([sx * cx, y, 6.7])
            assert _vol(seat, collar[1]) > 0.75 * seat.volume()


def test_rear_collar_vents_open_onto_the_gearbox_and_the_motor(collar) -> None:
    """Air can reach the metal through every face, and the vents leave the strips that hold the motor alone."""
    for turn in (0.0, 90.0, 180.0, 270.0):
        for z in (37.2, 59.4) + ((17.3,) if turn in (90.0, 270.0) else ()):
            air = m3d.Manifold.cylinder(15.0, 4.0, 4.0, quality=24).rotate([0.0, 90.0, 0.0]).translate([20.0, 0.0, z])
            assert _vol(air.rotate([0.0, 0.0, turn]), collar[1]) < 1e-6, f"Vent blocked at {turn}°, Z = {z}"
        for side in (-1.0, 1.0):
            strip = m3d.Manifold.cube([3.0, 6.0, 20.0], center=True).translate([23.0, side * 12.8, 62.0]).rotate([0.0, 0.0, turn])
            assert _vol(strip, collar[1]) == pytest.approx(strip.volume(), rel=1e-3)


def test_rear_collar_is_a_closed_box_on_the_unchanged_tower(collar) -> None:
    asm, printed = collar
    for z in (26.0, 48.3, 72.0):  # an unbroken ring below, between and above the vents: an outer outline and one hole
        assert len(printed.slice(z).to_polygons()) == 2
    # People have tower 04b in plastic: same holes, no contact with it
    assert (X["collar_bolt_x"], X["collar_bolt_dz"]) == (28.0, 18.0)
    assert _vol(asm, xg.build_xl_tower_stepper_pg()[0]) == pytest.approx(0.0, abs=1e-6)
    for name, part in xg.xl_tilt_gearmotor().items():
        assert _vol(asm, part) == pytest.approx(0.0, abs=1e-6), f"Collar hits gearmotor {name}"

    mm = printed.to_mesh()
    tm = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=True,
    )
    assert tm.is_watertight is True
    assert len(tm.split(only_watertight=False)) == 1
    bad_overhang = (tm.triangles_center[:, 2] > 0.25) & (tm.face_normals[:, 2] < -0.75)
    assert float(np.sum(tm.area_faces[bad_overhang])) == pytest.approx(0.0, abs=1e-6)
