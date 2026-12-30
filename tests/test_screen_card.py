# SPDX-License-Identifier: AGPL-3.0-or-later
"""The start picture and the font for the rig's color screen."""

import string
from pathlib import Path

import pytest
from PIL import Image, ImageFont

CARD = Path(__file__).resolve().parents[1] / "firmware" / "esp32_orbitscan_rig" / "screen_card"
LETTER_WIDTHS = (6, 8, 10, 12, 14, 16, 20, 24, 28, 32)  # What the screen can draw. Letters are twice as high.


def test_start_picture_has_the_size_and_kind_the_screen_can_read() -> None:
    with Image.open(CARD / "image" / "0.jpg") as picture:
        assert picture.format == "JPEG"
        assert picture.size == (480, 272)
        assert picture.mode == "RGB"
        assert "progressive" not in picture.info


@pytest.mark.parametrize("width", LETTER_WIDTHS)
def test_every_letter_stays_in_its_box(width: int) -> None:
    """The rig wipes the box of a letter and one row below it. Anything outside would stay on the screen."""
    font = ImageFont.truetype(str(CARD / "truefont" / "font.ttf"), 2 * width)
    for letter in string.printable[:95]:
        assert font.getlength(letter) == width, letter
        left, top, right, bottom = font.getbbox(letter)
        assert left >= 0 and right <= width and top >= 0 and bottom <= 2 * width + 1, letter


def test_the_font_keeps_its_licence_and_has_its_own_name() -> None:
    licence = (CARD / "truefont" / "LICENCE.txt").read_text(encoding="utf-8")
    assert "UBUNTU FONT LICENCE Version 1.0" in licence
    name = ImageFont.truetype(str(CARD / "truefont" / "font.ttf"), 20).getname()[0]
    assert name.startswith("Ubuntu Mono derivative ")
