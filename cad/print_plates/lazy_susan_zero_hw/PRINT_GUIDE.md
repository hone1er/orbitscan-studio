# Print Guide — Manual Lazy Susan ($0 Hardware · 100% Printable)

> **Target Bed:** 220×220 mm Bed (`220 × 220 mm`)  
> **Total Plates:** `3` · **Total Printed Pieces:** `5` · **Est. Filament:** `169.6 g` (`~$3.05` @ $18/kg)  
> **Recommended Slicer Settings:** 0.20 mm layer height (0.16 mm recommended for glide ring & bushing) · 3 walls · 15–20% infill · 0 supports.

## How to Print (1-Click Slicer Workflow)

1. Open **Bambu Studio**, **OrcaSlicer**, **PrusaSlicer**, or **Cura**.
2. Drag-and-drop **`plate_01.3mf`** onto your build plate — every part is already filtered to this exact variant, duplicated (`x2`/`x4`/`x8`), laid flat on `Z = 0`, and spaced with zero collisions.
3. Select your PLA / PETG filament profile (**0 supports needed**), click **Slice**, and print!
4. Repeat for each remaining `plate_XX.3mf` file.

## Plate-by-Plate Breakdown

| Plate File | Pieces | Est. PLA | Max Z | Parts Included |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 105.7 g | 14.5 mm | `02_turntable_platter.stl` |
| `plate_02.3mf` | 3 | 57.5 g | 12.6 mm | `01_turntable_base.stl`, `04_bushing_608_zero_hw.stl`, `05_mat_edge_clips_x4.stl` |
| `plate_03.3mf` | 1 | 6.4 g | 6.1 mm | `03_glide_ring_zero_hw.stl` |

## Re-Packing for a Larger Build Plate (e.g., Bambu H2D 325×320 mm or P1S/X1C 256×256 mm)

Want even fewer plates for a larger bed? Download a custom-packed `.zip` directly from OrbitScan Studio (**Connections → Target 3D Printer → Print-Ready Kits**) or run:

```bash
.venv/bin/python cad/build_print_plates.py --variant lazy_susan_zero_hw --bed 325x320 --out /tmp/lazy_susan_zero_hw_h2d
```
