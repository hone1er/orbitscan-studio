#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Makes the pictures and tables for the rig's color screen (Ender 3 V2 type).

    python tools/generate_screen_art.py header
        writes firmware/esp32_orbitscan_rig/src/dwin_art.h: the OrbitScan lettering and the points of the scanned
        part, for the start animation

    python tools/generate_screen_art.py card --font UbuntuMono-Regular.ttf
        writes firmware/esp32_orbitscan_rig/screen_card/: the start picture and the font for a DACAI screen, which
        reads both from a memory card. Needs `pip install fonttools`.
"""

from __future__ import annotations

import argparse
import math
import re
from collections.abc import Iterable
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import LineString, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware" / "esp32_orbitscan_rig"
Point = tuple[float, float]
Rect = tuple[int, int, int, int]  # x, y, width, height
Piece = tuple[int, Rect]  # shade 1..3, and where

LETTER_HEIGHT = 27
STROKE = 4.0
CORNER = 7.0
LETTER_GAP = 6

SCREEN_W, SCREEN_H = 272, 480


# --- Lettering -------------------------------------------------------------------------------------------------------


def _rounded(points: list[Point], radius: float) -> list[Point]:
    """A line through the points, with every corner rounded."""
    out = [points[0]]
    for a, b, c in zip(points, points[1:], points[2:], strict=False):
        to_a, to_c = (a[0] - b[0], a[1] - b[1]), (c[0] - b[0], c[1] - b[1])
        long_a, long_c = math.hypot(*to_a), math.hypot(*to_c)
        d = min(radius, long_a * 0.999, long_c * 0.999)
        p = (b[0] + to_a[0] / long_a * d, b[1] + to_a[1] / long_a * d)
        q = (b[0] + to_c[0] / long_c * d, b[1] + to_c[1] / long_c * d)
        for k in range(11):
            t = k / 10
            out.append(tuple((1 - t) ** 2 * p[i] + 2 * t * (1 - t) * b[i] + t * t * q[i] for i in range(2)))
    return [*out, points[-1]]


def _stroke(points: list[Point], radius: float = CORNER) -> BaseGeometry:
    return LineString(_rounded(points, radius)).buffer(STROKE / 2, cap_style="flat", join_style="round")


def letter(char: str) -> tuple[BaseGeometry, float]:
    """Shape and width of a letter; the origin is its top left corner and y grows downwards."""
    h, s, k = float(LETTER_HEIGHT), STROKE, STROKE / 2
    top, bottom, left = k, h - k, k
    if char == "O":
        w = 26.0
        right = w - k
        ring = [(w / 2, top), (right, top), (right, bottom), (left, bottom), (left, top), (w / 2, top)]
        return _stroke(ring), w
    if char == "R":
        w, middle = 23.0, 16.0
        right = w - k
        bowl = _stroke([(left, top), (right, top), (right, middle), (left, middle)], CORNER * 0.8)
        leg = Polygon([(9.5, middle), (14.8, middle), (w, h), (w - 5.4, h)])
        return unary_union([bowl, box(0, 0, s, h), box(0, 0, w / 2, s), leg]), w
    if char == "B":
        w, middle = 23.0, 13.0
        right = w - k
        upper = _stroke([(left, top), (right - 1, top), (right - 1, middle), (left, middle)], CORNER * 0.72)
        lower = _stroke([(left, middle), (right, middle), (right, bottom), (left, bottom)], CORNER * 0.72)
        return unary_union([upper, lower, box(0, 0, s, h)]), w
    if char == "I":
        return box(0, 0, s, h), s
    if char == "T":
        w = 22.0
        return unary_union([box(0, 0, w, s), box(w / 2 - k, 0, w / 2 + k, h)]), w
    if char == "S":
        w, middle = 22.0, 13.0
        right = w - k
        snake = [(w, top), (left, top), (left, middle), (right, middle), (right, bottom), (0.0, bottom)]
        return _stroke(snake, CORNER * 0.8), w
    if char == "C":
        w = 22.0
        return _stroke([(w, top), (left, top), (left, bottom), (w, bottom)]), w
    if char == "A":
        w = 24.0
        right = w - k
        arch = _stroke([(left, h), (left, top), (right, top), (right, h)], CORNER * 1.25)
        return unary_union([arch, box(left, 15.0, right, 19.0)]), w
    if char == "N":
        w = 23.0
        right = w - k
        arch = _stroke([(left, h), (left, top), (right, top), (right, h)], CORNER * 1.1)
        return unary_union([arch, box(0, 0, s, h), box(0, 0, w / 2, s)]), w
    raise KeyError(char)


def _coverage(shape: BaseGeometry, width: int, height: int) -> np.ndarray:
    """How much of every pixel the shape covers, 0..1."""
    fine = 8
    image = Image.new("L", (width * fine, height * fine), 0)
    draw = ImageDraw.Draw(image)
    for part in getattr(shape, "geoms", [shape]):
        draw.polygon([(x * fine, y * fine) for x, y in part.exterior.coords], fill=255)
        for hole in part.interiors:
            draw.polygon([(x * fine, y * fine) for x, y in hole.coords], fill=0)
    return np.asarray(image.resize((width, height), Image.Resampling.BOX), float) / 255


def _runs(mask: np.ndarray) -> list[Rect]:
    """Covers the mask with straight runs, one pixel wide and up to 15 long. The longest come first."""
    todo, out = mask.copy(), []
    height, width = todo.shape
    while todo.any():
        best: Rect | None = None
        for y, x in zip(*np.nonzero(todo), strict=True):
            a, b = x, y
            while a + 1 < width and todo[y, a + 1] and a - x + 1 < 15:
                a += 1
            while b + 1 < height and todo[b + 1, x] and b - y + 1 < 15:
                b += 1
            for w, h in ((int(a - x + 1), 1), (1, int(b - y + 1))):
                if best is None or w * h > best[2] * best[3]:
                    best = (int(x), int(y), w, h)
        assert best is not None
        x, y, w, h = best
        out.append(best)
        todo[y : y + h, x : x + w] = False
    return out


def _rects(mask: np.ndarray) -> list[Rect]:
    """Covers the mask with large rectangles. They may overlap, because they all have the same color."""
    todo, out = mask.copy(), []
    height, width = mask.shape
    while todo.any():
        most, best = 0, (0, 0, 0, 0)
        column = np.zeros(width, int)
        for y in range(height):
            column = np.where(mask[y], column + 1, 0)
            for x in range(width):
                high = int(column[x])
                for x2 in range(x, width):
                    high = min(high, int(column[x2]))
                    if high == 0:
                        break
                    gain = int(todo[y - high + 1 : y + 1, x : x2 + 1].sum())
                    if gain > most:
                        most, best = gain, (x, y - high + 1, x2 - x + 1, high)
        x, y, w, h = best
        out.append(best)
        todo[y : y + h, x : x + w] = False
    return out


def _pieces(shape: BaseGeometry, width: int) -> list[Piece]:
    """A letter as solid rectangles plus soft edges in two shades, sorted so that equal ones share a command."""
    covered = _coverage(shape, width + 1, LETTER_HEIGHT + 1)
    solid = covered > 0.84
    pieces = [(3, r) for r in _rects(solid)]
    pieces += [(2, r) for r in _runs((covered > 0.5) & ~solid)]
    pieces += [(1, r) for r in _runs((covered > 0.17) & (covered <= 0.5))]
    return sorted(pieces, key=lambda p: (-p[0], -(max(p[1][2:]) > 15), p[1][2], p[1][3], p[1][1], p[1][0]))


def lettering(text: str = "ORBITSCAN") -> tuple[list[tuple[str, int, int, list[Piece]]], int]:
    """(letter, x, width, pieces) for every letter, and the width of the word."""
    x, out = 0.0, []
    for char in text:
        shape, width = letter(char)
        out.append((char, round(x), int(width), _pieces(shape, int(width))))
        x += width + LETTER_GAP
    return out, round(x - LETTER_GAP)


# --- The scanned part ------------------------------------------------------------------------------------------------

NUT_RADIUS, NUT_HOLE, NUT_HEIGHT = 52.0, 25.0, 40.0


def nut_points(count: int = 100) -> tuple[np.ndarray, np.ndarray]:
    """Evenly spread points on a hex nut, and the side each one is on (256 = a full turn)."""
    rng = np.random.default_rng(11)
    side = math.pi / 3
    candidates: list[tuple[float, float, float]] = []
    while len(candidates) < 9000:
        if rng.random() < 0.42:  # The top
            a = rng.uniform(0, 2 * math.pi)
            r = math.sqrt(rng.uniform(NUT_HOLE**2, NUT_RADIUS**2))
            if r <= NUT_RADIUS * math.cos(side / 2) / math.cos(a % side - side / 2) - 0.5:
                candidates.append((r * math.cos(a), r * math.sin(a), NUT_HEIGHT))
            continue
        k = int(rng.uniform(0, 2 * math.pi) // side)
        t = rng.random()
        p, q = ((NUT_RADIUS * math.cos(j * side), NUT_RADIUS * math.sin(j * side)) for j in (k, k + 1))
        z = rng.uniform(0, NUT_HEIGHT - 2)
        candidates.append((p[0] * (1 - t) + q[0] * t, p[1] * (1 - t) + q[1] * t, z))
    cloud = np.array(candidates)
    picked, distance = [0], np.linalg.norm(cloud - cloud[0], axis=1)
    for _ in range(count - 1):  # Always the point that is farthest from all others
        farthest = int(distance.argmax())
        picked.append(farthest)
        distance = np.minimum(distance, np.linalg.norm(cloud - cloud[farthest], axis=1))
    points = cloud[picked]
    turn = (np.arctan2(points[:, 1], points[:, 0]) / (2 * math.pi)) % 1.0
    direction = np.floor(turn * 256 + rng.uniform(-6, 6, count)).astype(int) % 256
    order = np.argsort(direction)
    return np.rint(points[order]).astype(int), direction[order]


# --- dwin_art.h ------------------------------------------------------------------------------------------------------

HEADER = """// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Tables for the start animation of the color screen: the OrbitScan lettering and the points of the scanned part.
 *
 * Made by tools/generate_screen_art.py; change that script and run it again instead of editing the numbers.
 */

#pragma once

#include <stdint.h>

namespace orbitscan {

// One piece of a letter. shade 3 is the full color, 2 and 1 are softer edge pixels.
struct ArtPiece {
  uint8_t shade;
  uint8_t x;
  uint8_t y;
  uint8_t w;
  uint8_t h;
};

struct ArtLetter {
  uint8_t x;      // From the left edge of the word
  uint8_t width;
  uint16_t first;  // Index of its first piece
  uint16_t count;
};

"""


def _table(rows: Iterable[Iterable[int]]) -> list[str]:
    lines, line = [], "   "
    for row in rows:
        item = f" {{{', '.join(str(int(v)) for v in row)}}},"
        if len(line) + len(item) > 116:
            lines.append(line)
            line = "   "
        line += item
    return [*lines, line]


def header() -> str:
    letters, width = lettering()
    points, direction = nut_points()
    pieces: list[list[int]] = []
    index = []
    for char, x, letter_width, parts in letters:
        index.append(f"    {{{x}, {letter_width}, {len(pieces)}, {len(parts)}}},  // {char}")
        pieces += [[shade, *where] for shade, where in parts]
    return HEADER + "\n".join(
        [
            f"static constexpr int ART_WORD_WIDTH = {width};",
            f"static constexpr int ART_WORD_HEIGHT = {LETTER_HEIGHT};",
            f"static constexpr int ART_LETTER_COUNT = {len(letters)};",
            "",
            "static const ArtLetter ART_LETTERS[ART_LETTER_COUNT] = {",
            *index,
            "};",
            "",
            "// Pieces of the same size and shade stand next to each other, so they can share one command",
            f"static const ArtPiece ART_PIECES[{len(pieces)}] = {{",
            *_table(pieces),
            "};",
            "",
            "// A point on the surface of a hex nut, in pixels, and the side it is on (256 = one full turn)",
            "struct ArtPoint {",
            "  int8_t x;",
            "  int8_t y;",
            "  int8_t z;",
            "  uint8_t direction;",
            "};",
            "",
            f"static constexpr float ART_NUT_RADIUS = {NUT_RADIUS:.1f}f;",
            f"static constexpr float ART_NUT_HOLE = {NUT_HOLE:.1f}f;",
            f"static constexpr float ART_NUT_HEIGHT = {NUT_HEIGHT:.1f}f;",
            f"static constexpr int ART_POINT_COUNT = {len(points)};",
            "static const ArtPoint ART_POINTS[ART_POINT_COUNT] = {",
            *_table([*p, d] for p, d in zip(points, direction, strict=True)),
            "};",
            "",
            "}  // namespace orbitscan",
            "",
        ]
    )


# --- Files for the memory card of a DACAI screen ---------------------------------------------------------------------

FONT_NAME = "Ubuntu Mono derivative OrbitScan"  # The font licence asks for a name like this
FONT_ASCENT = 812  # Of 1000. Keeps the tails of g, p and y inside the box of every size the screen has.


def screen_font(source: Path, target: Path) -> None:
    """Ubuntu Mono with ASCII only. Its fitting instructions stay, because the screen draws without smoothing."""
    from fontTools import subset
    from fontTools.ttLib.tables._c_m_a_p import cmap_format_6

    options = subset.Options(hinting=True, layout_features=[], name_IDs=["*"], notdef_outline=True, legacy_cmap=True)
    options.drop_tables += ["GSUB", "GPOS", "GDEF", "kern", "hdmx", "VDMX", "LTSH", "FFTM"]
    font = subset.load_font(str(source), options)
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=range(0x20, 0x7F))
    subsetter.subset(font)

    lines, os2 = font["hhea"], font["OS/2"]
    lines.ascent, lines.descent, lines.lineGap = FONT_ASCENT, FONT_ASCENT - 1000, 0
    os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap = FONT_ASCENT, FONT_ASCENT - 1000, 0
    os2.usWinAscent, os2.usWinDescent = FONT_ASCENT, 1000 - FONT_ASCENT
    names = {1: FONT_NAME, 3: f"{FONT_NAME} {font['name'].getDebugName(5)}", 4: FONT_NAME, 16: FONT_NAME, 18: FONT_NAME}
    names[6] = FONT_NAME.replace(" ", "-")
    for record in font["name"].names:
        record.string = names.get(record.nameID, record.string)

    # The same three character tables as in the original font, in case the screen picks one by its position
    table = font["cmap"]
    mac = cmap_format_6(6)
    mac.platformID, mac.platEncID, mac.language, mac.cmap = 1, 0, 0, dict(table.getBestCmap())
    table.tables = [table.getcmap(0, 3), mac, table.getcmap(3, 1)]
    font.save(str(target))


def _c_numbers(source: str, name: str) -> list[int]:
    body = source[source.index("{", source.index(name)) :]
    body = re.sub(r"//.*", "", body[: body.index("};")])
    return [int(v) for v in re.findall(r"-?\d+", body)]


def _rgb565(red: int, green: int, blue: int) -> tuple[int, int, int]:
    """The color the screen really shows."""
    return (red >> 3) * 255 // 31, (green >> 2) * 255 // 63, (blue >> 3) * 255 // 31


def start_picture(font: Path) -> Image.Image:
    """The first scene of the start animation, before anything moves. Upright, 272 x 480."""
    splash = (FIRMWARE / "src" / "dwin_splash.cpp").read_text(encoding="utf-8")
    page = (FIRMWARE / "src" / "dwin_page.h").read_text(encoding="utf-8")

    def color(source: str, name: str) -> tuple[int, int, int]:
        found = re.search(rf"\b{name} = screenRgb\((\d+), (\d+), (\d+)\)", source)
        assert found is not None, name
        return _rgb565(*(int(v) for v in found.groups()))

    def number(source: str, name: str) -> float:
        found = re.search(rf"\b{name} = ([\d.]+)f?;", source)
        assert found is not None, name
        return float(found.group(1))

    background, dim = color(page, "SCREEN_COLOR_PAGE"), color(splash, "DIM")
    faint, muted = color(splash, "FAINT"), color(splash, "MUTED")
    image = Image.new("RGB", (SCREEN_W, SCREEN_H), background)
    draw = ImageDraw.Draw(image)
    draw.fontmode = "1"  # Hard edges, like the text of the screen itself

    def dot(x: float, y: float, shade: tuple[int, int, int]) -> None:
        left, top = math.floor(x + 0.5) - 1, math.floor(y + 0.5) - 1
        draw.rectangle((left, top, left + 1, top + 1), fill=shade)

    stars = _c_numbers(splash, "STARS[STAR_COUNT]")
    on_stage = int(number(splash, "STARS_ON_STAGE"))
    brighter = (len(stars) // 2 - on_stage) // 3
    for i in range(len(stars) // 2):
        dot(stars[2 * i], stars[2 * i + 1], dim if on_stage <= i < on_stage + brighter else faint)

    middle_x, middle_y = number(page, "GAUGE_X"), number(page, "GAUGE_Y")
    radius, dots, flat = number(page, "GAUGE_RADIUS"), int(number(page, "GAUGE_DOTS")), number(splash, "SIDE_VIEW")
    for i in range(dots):
        a = 2 * math.pi * i / dots
        dot(middle_x + radius * math.sin(a), middle_y - radius * flat * math.cos(a), dim)

    letters, width = lettering()
    word_y = int(number(splash, "WORD_Y"))
    amount = {1: 88 / 255, 2: 170 / 255, 3: 1.0}  # As in ScreenSplash::drawLetter()
    for _, letter_x, _, pieces in letters:
        for shade, (x, y, w, h) in pieces:
            left, top = (SCREEN_W - width) // 2 + letter_x + x, word_y + y
            mixed = tuple(round(b + (d - b) * amount[shade]) for b, d in zip(background, dim, strict=True))
            draw.rectangle((left, top, left + w - 1, top + h - 1), fill=mixed)

    text = "Waiting for the rig"
    face = ImageFont.truetype(str(font), 16)
    baseline = int(number(splash, "STATUS_Y")) + math.ceil(FONT_ASCENT * 16 / 1000)
    for i, char in enumerate(text):
        draw.text(((SCREEN_W - 8 * len(text)) // 2 + 8 * i, baseline), char, font=face, fill=muted, anchor="ls")
    return image


def card(font_source: Path) -> None:
    folder = FIRMWARE / "screen_card"
    (folder / "image").mkdir(parents=True, exist_ok=True)
    (folder / "truefont").mkdir(exist_ok=True)
    screen_font(font_source, folder / "truefont" / "font.ttf")
    # The screen stores pictures lying on their side, and its decoder only takes plain JPEG files with half color
    # resolution
    picture = start_picture(folder / "truefont" / "font.ttf").rotate(90, expand=True)
    picture.save(folder / "image" / "0.jpg", quality=96, subsampling="4:2:0", progressive=False, optimize=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("header")
    commands.add_parser("card").add_argument("--font", type=Path, required=True, help="UbuntuMono-Regular.ttf")
    args = parser.parse_args()
    if args.command == "header":
        (FIRMWARE / "src" / "dwin_art.h").write_text(header(), encoding="utf-8")
    else:
        card(args.font)


if __name__ == "__main__":
    main()
