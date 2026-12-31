# SPDX-License-Identifier: AGPL-3.0-or-later
"""Finding and taking out what a part was standing on during a scan (backend/part_support.py)."""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pytest

from backend.mesh_metrology import _close_part, _cut_out_part
from backend.part_support import UnderPart, find_under_part, leave_out
from tests import under_part_scenes as scenes
from tests.under_part_scenes import PART, PLATTER, SLOPE, UNDER, Scan, block, housing, make_scan, roll


def _find(scan: Scan, notes: Optional[Dict[str, Any]] = None, radius: float = 222.0) -> Optional[UnderPart]:
    return find_under_part(
        scan.verts, scan.faces, scan.lab, part_radius_mm=radius, platter_lab=scan.lab_of(PLATTER), notes=notes
    )


def _share(scan: Scan, found: UnderPart, owner: int, *, above: float = 0.0) -> float:
    """How much of something is marked as lying under the part."""
    tri = scan.verts[scan.faces]
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    mine = (scan.owner == owner) & (tri[:, :, 2].mean(axis=1) > above)
    return float(area[mine & found.faces].sum() / area[mine].sum())


def _finished(scan: Scan, found: UnderPart) -> Any:
    return _close_part(_cut_out_part(*leave_out(scan.verts, scan.faces, found)))[0]


BRACKET = block(110, 70, 8, at=20) + block(12, 70, 30, at=20, dx=-49)


@pytest.mark.parametrize(
    ("scan", "starts_at", "part"),
    [
        pytest.param(make_scan(roll(40, 32), housing(32)), 32.0, housing(0), id="roll"),
        pytest.param(make_scan(block(36, 30, 20), BRACKET, part_rgb=scenes.YELLOW), 20.0, BRACKET, id="block"),
        pytest.param(
            make_scan(roll(44, 30), housing(30), slope=scenes.slope_under(roll(44, 30), housing(30), 30, 9)),
            30.0, housing(0), id="roll-with-a-made-up-slope",
        ),
        pytest.param(
            make_scan(roll(36, 30), housing(30), slope=scenes.slope_under(roll(36, 30), housing(30), 30, 6), slope_rgb=scenes.CARDBOARD),
            30.0, housing(0), id="roll-with-a-made-up-slope-in-its-color",
        ),
    ],
)
def test_a_plain_support_is_found_and_taken_out(scan: Scan, starts_at: float, part: Any) -> None:
    found = _find(scan)
    assert found is not None and found.kind == "stand" and found.sure
    assert found.cut_z == pytest.approx(starts_at, abs=0.25)
    assert _share(scan, found, UNDER, above=1.0) > 0.95
    assert _share(scan, found, PART) < 0.01
    if (scan.owner == SLOPE).any():
        assert _share(scan, found, SLOPE) > 0.95
    assert found.info["height_mm"] == pytest.approx(starts_at, abs=2.0)

    alone = _finished(scan, found)
    assert alone.is_watertight
    low, high = np.array(part.bounding_box()).reshape(2, 3)
    assert alone.extents == pytest.approx(high - low, abs=0.6)
    assert alone.volume == pytest.approx(part.volume(), rel=0.03)


@pytest.mark.parametrize("edge", [scenes.EDGE_MM, 0.7])
def test_a_scan_with_far_more_triangles_gives_the_same_answer(edge: float) -> None:
    """The colors of a scan run past the fold where two things touch. Tiny triangles next to the border then don't show it."""
    scan = make_scan(roll(40, 32), housing(32), edge_mm=edge)
    center = scan.verts[scan.faces].mean(axis=1)
    beside = (scan.owner == PART) & (np.hypot(center[:, 0], center[:, 1]) < 21.5) & (np.abs(center[:, 2] - 32.0) < 0.5)
    scan.color_of[beside] = scan.color_of[scan.owner == UNDER][0]

    found = _find(scan, radius=100.0)
    assert found is not None and found.sure and found.info["clues"]["crease"] > 0.9
    assert found.cut_z == pytest.approx(32.0, abs=0.25)
    assert found.info["size_mm"] == pytest.approx([41, 41], abs=2.0)
    assert len(found.faces) == len(found.part) == len(scan.faces)
    assert _share(scan, found, UNDER, above=1.0) > 0.95 and _share(scan, found, PART) < 0.01
    assert not (found.faces & found.part).any()


@pytest.mark.parametrize(("thick", "color", "sure"), [(0.3, scenes.PAPER, True), (3.5, scenes.CARDBOARD, False)])
def test_a_sheet_is_found_and_only_paper_goes_without_a_question(thick: float, color: Any, sure: bool) -> None:
    scan = make_scan(block(150, 110, thick), housing(thick), under_rgb=color)
    found = _find(scan)
    assert found is not None and found.kind == "sheet" and found.sure is sure
    assert found.info["size_mm"] == pytest.approx([150, 110], abs=5.0)
    assert _share(scan, found, PART) < 0.01
    alone = _finished(scan, found)
    assert alone.extents == pytest.approx([90, 60, 24], abs=0.7)
    assert alone.is_watertight


def test_three_dots_of_putty_need_an_answer() -> None:
    dots = roll(16, 9, dx=-26, dy=-16) + roll(16, 9, dx=26, dy=-16) + roll(16, 9, dx=0, dy=18)
    scan = make_scan(dots, housing(9), under_rgb=scenes.PUTTY, part_rgb=scenes.YELLOW)
    found = _find(scan)
    assert found is not None and found.kind == "stand" and not found.sure
    assert _share(scan, found, UNDER, above=1.0) > 0.95
    # This scan shows the lower side of the part between the dots, so it stays as it is.
    alone = _finished(scan, found)
    assert alone.is_watertight
    assert alone.extents == pytest.approx([90, 60, 24], abs=0.6)
    assert alone.volume == pytest.approx(housing(0).volume(), rel=0.03)


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(make_scan(None, housing(0)), id="nothing"),
        pytest.param(
            make_scan(None, block(80, 60, 40), part_rgb=scenes.YELLOW, painted_below=(12, scenes.PUTTY)), id="part-in-two-colors"
        ),
        pytest.param(make_scan(roll(40, 32), housing(32), under_rgb=scenes.BLACK), id="support-in-the-color-of-the-part"),
        pytest.param(make_scan(None, block(80, 60, 40), platter_rgb=scenes.YELLOW), id="black-part-on-a-yellow-platter"),
    ],
)
def test_nothing_is_taken_away_without_good_reason(scan: Scan) -> None:
    notes: Dict[str, Any] = {}
    assert _find(scan, notes) is None
    assert set(notes) == {"sheet", "stand"} and all(n["why"] for n in notes.values())


def test_the_center_of_the_platter_in_another_color_is_not_a_sheet() -> None:
    scan = make_scan(None, block(60, 40, 30), part_rgb=scenes.YELLOW, under_rgb=scenes.PAPER)
    center = scan.verts[scan.faces].mean(axis=1)
    middle = (scan.owner == PLATTER) & (np.hypot(center[:, 0], center[:, 1]) < 55)
    scan.color_of[middle] += (UNDER - PLATTER) * 3 * 7
    notes: Dict[str, Any] = {}
    assert _find(scan, notes) is None
    assert notes["sheet"]["why"] == "the center of the platter has another color"


def test_a_part_in_two_colors_on_a_roll_keeps_both_of_them() -> None:
    scan = make_scan(roll(40, 32), housing(32), part_rgb=scenes.YELLOW, painted_below=(41, scenes.PUTTY))
    found = _find(scan)
    if found is not None:  # it may also leave this one alone, but it must never take half of the part away
        assert _share(scan, found, PART) < 0.03


def test_without_colors_nothing_is_guessed() -> None:
    scan = make_scan(roll(40, 32), housing(32))
    assert find_under_part(scan.verts, scan.faces, None, part_radius_mm=222.0, platter_lab=scan.lab_of(PLATTER)) is None
    few = scan.faces[:50]
    assert find_under_part(scan.verts, few, scan.lab[:50], part_radius_mm=222.0, platter_lab=scan.lab_of(PLATTER)) is None
