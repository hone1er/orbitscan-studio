# Print Guide — AutoRig Compact (202 mm · Standard 28BYJ-48 + Servo)

> **Target Bed:** 220×220 mm Bed (`220 × 220 mm`)  
> **Total Plates:** `7` · **Total Printed Pieces:** `21` · **Est. Filament:** `974.3 g` (`~$17.54` @ $18/kg)  
> **Recommended Slicer Settings:** 0.20 mm layer height · 3–4 walls · 20% gyroid infill · 0 supports · PLA+ or PETG (PETG recommended for motor mounts).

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
| `plate_01.3mf` | 1 | 316.5 g | 38.6 mm | `01_pedestal_base.stl` |
| `plate_02.3mf` | 1 | 103.0 g | 16.0 mm | `02_geared_platter.stl` |
| `plate_03.3mf` | 3 | 71.3 g | 30.0 mm | `11_optical_led_ring_mount.stl`, `05a_yoke_arm_servo.stl`, `10_mat_edge_clips_x4.stl` |
| `plate_04.3mf` | 5 | 101.8 g | 34.3 mm | `06_iphone_cradle_magsafe.stl`, `05b_yoke_arm_idler.stl`, `05c_yoke_crossbar_half_x2.stl`, `14_servo_rear_cap.stl`, `05d_idler_spacer_8mm.stl` |
| `plate_05.3mf` | 5 | 41.9 g | 12.4 mm | `08_ball_cage_6mm_x16.stl`, `05c_yoke_crossbar_half_x2.stl`, `01b_stepper_bridge_plate.stl`, `13_pinion_gear_shroud.stl`, `03a_pinion_16t_28byj48.stl` |
| `plate_06.3mf` | 2 | 181.0 g | 18.0 mm | `04a_outrigger_rail_left.stl`, `04a_outrigger_rail_right.stl` |
| `plate_07.3mf` | 4 | 158.8 g | 34.0 mm | `04b_tower_servo.stl`, `04c_tower_idler.stl`, `07_electronics_pod.stl`, `12_electronics_pod_lid.stl` |

## Re-Packing for a Larger Build Plate (e.g., Bambu H2D 325×320 mm or P1S/X1C 256×256 mm)

Want even fewer plates for a larger bed? Download a custom-packed `.zip` directly from OrbitScan Studio (**Connections → Target 3D Printer → Print-Ready Kits**) or run:

```bash
.venv/bin/python cad/build_print_plates.py --variant compact_standard --bed 325x320 --out /tmp/compact_standard_h2d
```
