# Print Guide — Manual Lazy Susan (608ZZ Bearing + 6mm BBs)

> **Target Bed:** 220×220 mm Bed (`220 × 220 mm`)  
> **Total Plates:** `3` · **Total Printed Pieces:** `4` · **Est. Filament:** `163.6 g` (`~$2.94` @ $18/kg)  
> **Recommended Slicer Settings:** 0.20 mm layer height · 3 walls · 15–20% gyroid infill · 0 supports · PLA or PETG.

## How to Print (1-Click Slicer Workflow)

1. Open **Bambu Studio**, **OrcaSlicer**, **PrusaSlicer**, or **Cura**.
2. Drag-and-drop **`plate_01.3mf`** onto your build plate — every part is already filtered to this exact variant, duplicated (`x2`/`x4`/`x8`), laid flat on `Z = 0`, and spaced with zero collisions.
3. Select your PLA / PETG filament profile (**0 supports needed**), click **Slice**, and print!
4. Repeat for each remaining `plate_XX.3mf` file.

## Plate-by-Plate Breakdown

| Plate File | Pieces | Est. PLA | Max Z | Parts Included |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 105.7 g | 14.5 mm | `02_turntable_platter.stl` |
| `plate_02.3mf` | 2 | 56.4 g | 12.6 mm | `01_turntable_base.stl`, `05_mat_edge_clips_x4.stl` |
| `plate_03.3mf` | 1 | 1.5 g | 1.4 mm | `06_ball_cage_6mm_x16.stl` |

## Re-Packing for a Larger Build Plate (e.g., Bambu H2D 325×320 mm or P1S/X1C 256×256 mm)

Want even fewer plates for a larger bed? Download a custom-packed `.zip` directly from OrbitScan Studio (**Connections → Target 3D Printer → Print-Ready Kits**) or run:

```bash
.venv/bin/python cad/build_print_plates.py --variant lazy_susan_bearing --bed 325x320 --out /tmp/lazy_susan_bearing_h2d
```
