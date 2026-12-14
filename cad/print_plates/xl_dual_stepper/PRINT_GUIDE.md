# Print Guide — AutoRig XL (450 mm · Dual-TMC2209 NEMA 17 + Planetary Elev)

> **Target Bed:** 220×220 mm Bed (`220 × 220 mm`)  
> **Total Plates:** `19` · **Total Printed Pieces:** `42` · **Est. Filament:** `2375.2 g` (`~$42.75` @ $18/kg)  
> **Recommended Slicer Settings:** 0.20 mm layer height · 4 walls · 20–25% gyroid infill · 0 supports · PETG recommended for both NEMA 17 mounts & yoke hub.

> [!WARNING]
> **Hardware Work in Progress:** Motorized AutoRig hardware is CAD-verified and simulated, not yet physically bench-tested. Check wiring/voltages with a multimeter and test elevation direction without a phone mounted first.

## How to Print (1-Click Slicer Workflow)

1. Open **Bambu Studio**, **OrcaSlicer**, **PrusaSlicer**, or **Cura**.
2. Drag-and-drop **`plate_01.3mf`** onto your build plate — every part is already filtered to this exact variant, duplicated (`x2`/`x4`/`x8`), laid flat on `Z = 0`, and spaced with zero collisions.
3. Select your PLA / PETG filament profile (**0 supports needed**), click **Slice**, and print!
4. Repeat for each remaining `plate_XX.3mf` file.

## Plate-by-Plate Breakdown

| Plate File | Pieces | Est. PLA | Max Z | Parts Included |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 131.1 g | 19.2 mm | `02a_xl_platter_hub_82t.stl` |
| `plate_02.3mf` | 1 | 316.5 g | 38.6 mm | `01_pedestal_base.stl` |
| `plate_03.3mf` | 2 | 42.3 g | 38.0 mm | `11_xl_optical_led_ring_mount.stl`, `05d2_xl_spacer_idler_26mm.stl` |
| `plate_04.3mf` | 2 | 108.4 g | 34.0 mm | `02b_xl_platter_rim_wedge_x8.stl`, `05c_xl_arm_tip_x2.stl` |
| `plate_05.3mf` | 2 | 108.4 g | 34.0 mm | `02b_xl_platter_rim_wedge_x8.stl`, `05c_xl_arm_tip_x2.stl` |
| `plate_06.3mf` | 1 | 82.6 g | 7.0 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_07.3mf` | 1 | 82.6 g | 7.0 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_08.3mf` | 1 | 82.6 g | 7.0 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_09.3mf` | 1 | 82.6 g | 7.0 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_10.3mf` | 1 | 82.6 g | 7.0 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_11.3mf` | 1 | 82.6 g | 7.0 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_12.3mf` | 3 | 148.3 g | 36.8 mm | `06_xl_iphone_cradle_landscape.stl`, `05a_xl_yoke_arm_inner.stl`, `05h_xl_crossbar_end_x2.stl` |
| `plate_13.3mf` | 3 | 79.3 g | 22.0 mm | `08_ball_cage_6mm_x16.stl`, `05g_xl_crossbar_center.stl`, `07b_xl_pod_extension_arm.stl` |
| `plate_14.3mf` | 5 | 168.7 g | 44.0 mm | `04b_xl_tower_stepper_pg.stl`, `05a2_xl_arm_hub_idler.stl`, `07_electronics_pod.stl`, `01c_nema17_drop_spacer.stl`, `03b_pinion_16t_nema17.stl` |
| `plate_15.3mf` | 3 | 141.7 g | 48.0 mm | `04c_xl_tower_idler.stl`, `12_electronics_pod_lid.stl`, `05h_xl_crossbar_end_x2.stl` |
| `plate_16.3mf` | 4 | 188.7 g | 37.0 mm | `04a1_xl_rail_inner_x2.stl`, `05b_xl_arm_mid_x2.stl`, `04d_xl_perimeter_roller_pod_left_x2.stl` (**×2**) |
| `plate_17.3mf` | 4 | 188.7 g | 37.0 mm | `04a1_xl_rail_inner_x2.stl`, `05b_xl_arm_mid_x2.stl`, `04d_xl_perimeter_roller_pod_x4.stl` (**×2**) |
| `plate_18.3mf` | 5 | 166.5 g | 38.0 mm | `04a2_xl_rail_outer_x2.stl`, `09_nema17_riser_feet_x6.stl`, `14_xl_nema17_rear_collar.stl`, `01b_stepper_bridge_plate.stl`, `13_pinion_gear_shroud.stl` |
| `plate_19.3mf` | 1 | 91.0 g | 18.0 mm | `04a2_xl_rail_outer_x2.stl` |

## Re-Packing for a Larger Build Plate (e.g., Bambu H2D 325×320 mm or P1S/X1C 256×256 mm)

Want even fewer plates for a larger bed? Download a custom-packed `.zip` directly from OrbitScan Studio (**Connections → Target 3D Printer → Print-Ready Kits**) or run:

```bash
.venv/bin/python cad/build_print_plates.py --variant xl_dual_stepper --bed 325x320 --out /tmp/xl_dual_stepper_h2d
```
