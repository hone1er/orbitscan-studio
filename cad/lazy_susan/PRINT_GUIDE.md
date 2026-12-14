# OrbitScan Prototype v1 — Low-Cost 3D-Printable Lazy Susan (v1.2 Ergonomic Polish & Audit-Verified)

A **100% support-free**, low-profile (`18.0 mm` tall) manual scanning turntable sized specifically for OrbitScan Studio's `184 × 184 mm` Standard and `112 × 112 mm` Macro ArUco calibration mats. Fits on **every 220 × 220 mm+ FDM printer bed** (`202 × 202 mm` max part).

## Low-Cost Build Options

| Build Option | Purchased Hardware | Filament | Total Cost |
|---|---|---|---|
| **$0 Zero-Hardware Build** | **None!** Print parts `01`–`05` | ~170 g PLA | **~$3.05** |
| **~$0.60 Ultra-Smooth Build (Recommended)** | 1× standard **608 bearing** (`22×8×7 mm`) + 16× **6 mm plastic Airsoft BBs** (held evenly in `06_ball_cage_6mm_x16.stl`!) | ~165 g PLA | **~$3.57** |

## Watertight, Support-Free STL Files

1. **`stl/01_turntable_base.stl`** (`153 × 169.9 × 12.6 mm`, ~56.0 g) — Print flat right-side-up. Includes center 608 spindle, 45° V-groove, chamfered lightening spokes, beveled front `0°` reference arrow, 4 chamfered Ø12.4 mm non-slip rubber-foot recesses, and a bed-flat concentric compliant `90.0°` click-detent arm (`~4.4 MPa` stress — zero PLA creep!).
2. **`stl/02_turntable_platter.stl`** (`202 × 202 × 14.5 mm`, ~105.6 g) — **Pre-oriented upside-down!** Prints flat on its top deck for a dead-flat mat surface with **tactile finger-grip rim scalloping**, **45° underside-edge ergonomic chamfer**, **debossed 15° angle index ticks + cardinal pointers (`0°/90°/180°/270°` w/ double-mark `0°` home)**, and **4 exterior snap-clip slots (`±95.5 mm`, cleanly outside the 184 mm paper mat)**.
3. **`stl/03_glide_ring_zero_hw.stl`** (`138.1 × 138.1 × 6.14 mm`, ~6.4 g) — Optional **$0 hardware** true-45° V-glide ring (exact `0.25 mm` running clearance).
4. **`stl/04_bushing_608_zero_hw.stl`** (`22 × 22 × 6.8 mm`, ~1.1 g) — Optional **$0 hardware** printable 608 bushing.
5. **`stl/05_mat_edge_clips_x4.stl`** (~0.4 g) — 4× compliant snap-hook edge clips (print flat on side, latch underneath the deck, grip the outer `2.3 mm` white paper border while staying `4.0 mm` clear of every ArUco marker!).
6. **`stl/06_ball_cage_6mm_x16.stl`** (`138.05 × 138.05 × 1.40 mm`, ~1.5 g) — 16-ball separator cage keeping 6 mm Airsoft BBs locked evenly at `22.5°` intervals with `0.000 mm³` verified groove clearance so they never bunch up.

## Slicer Settings

- **Material:** Matte PLA (charcoal / dark gray / matte black) or PETG.
- **Layer Height:** `0.20 mm` · **Walls:** `3` · **Infill:** `15%` Gyroid · **Supports:** **OFF (None!)**.
