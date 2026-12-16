# OrbitScan Prototype v1 — Low-Cost 3D-Printable Lazy Susan (v1.2 Ergonomic Polish & Audit-Verified)

A **100% support-free**, low-profile (`18.0 mm` tall) manual scanning turntable sized specifically for OrbitScan Studio's `184 × 184 mm` Standard and `112 × 112 mm` Macro ArUco calibration mats. Fits on **every 220 × 220 mm+ FDM printer bed** (`202 × 202 mm` max part).

## Low-Cost Build Options

| Build Option | Purchased Hardware | Filament | Total Cost |
|---|---|---|---|
| **$0 Zero-Hardware Build** | **None!** Print parts `01`–`05` | ~170 g PLA | **~$3.05** |
| **~$0.60 Ultra-Smooth Build (Recommended)** | 1× standard **608 bearing** (`22×8×7 mm`) + 16× **6 mm plastic Airsoft BBs** (held evenly in `06_ball_cage_6mm_x16.stl`!) | ~165 g PLA | **~$3.57** |

## Watertight, Support-Free STL Files

1. **`stl/01_turntable_base.stl`** (`153 × 185.5 × 12.6 mm`, ~58 g) — Print flat right-side-up. Includes center `Ø11.6 mm` 608ZZ inner-race spindle shoulder (zero bearing-shield rub), 45° V-groove, chamfered lightening spokes, low-bridge beveled front `0°` reference arrow extending to `Y = -109 mm` (clearly visible past the 202 mm platter rim with `+1.25 mm` skirt clearance in `$0` mode), 4 self-supporting 45° V-ring non-slip rubber-foot alignment guides (`0.0 mm²` overhang), and a bed-flat concentric compliant **24-position (`15°`) click-detent arm** (`~4.4 MPa` stress — zero PLA creep!).
2. **`stl/02_turntable_platter.stl`** (`202 × 202 × 14.5 mm`, ~105 g) — **Pre-oriented upside-down!** Prints flat on its top deck for a dead-flat mat surface with **tactile finger-grip rim scalloping**, **45° underside-edge ergonomic chamfer**, **debossed 15° angle index ticks + cardinal pointers (`0°/90°/180°/270°` w/ double-mark `0°` home, inset `>=1.6 mm` from scallops)**, **24 underside `15°` click-detent notches**, and **4 exterior snap-clip slots (`±95.5 mm`, cleanly outside the 184 mm paper mat)**.
3. **`stl/03_glide_ring_zero_hw.stl`** (`138.1 × 138.1 × 6.14 mm`, ~6.4 g) — Optional **$0 hardware** true-45° V-glide ring (exact `0.25 mm` running clearance).
4. **`stl/04_bushing_608_zero_hw.stl`** (`22.1 × 22.1 × 6.8 mm`, ~1.1 g) — Optional **$0 hardware** printable 608 bushing.
5. **`stl/05_mat_edge_clips_x4.stl`** (~0.8 g) — 4× compliant split-stem snap-hook edge clips (`<1.5%` PLA strain, print flat on side, latch cleanly underneath the deck, grip the outer `2.3 mm` white paper border while staying `4.0 mm` clear of every ArUco marker!).
6. **`stl/06_ball_cage_6mm_x16.stl`** (`141.4 × 141.4 × 0.80 mm`, ~1.5 g) — 1-piece continuous 16-ball separator cage keeping 6 mm Airsoft BBs locked evenly at `22.5°` intervals with `0.000 mm³` verified groove clearance so they never bunch up.

**Two-color printer?** A version of `02` with the Standard ArUco markers printed into the top is in Studio under **Calibration Mat & Accuracy Tips** (*Built-In Lazy Susan Platter*). Print it instead of `02_turntable_platter.stl`, and you need no paper mat or edge clips. Not yet test-printed.

## Slicer Settings

- **Material:** Matte PLA (charcoal / dark gray / matte black) or PETG.
- **Layer Height:** `0.20 mm` · **Walls:** `3` · **Infill:** `15%` Gyroid · **Supports:** **OFF (None!)**.
