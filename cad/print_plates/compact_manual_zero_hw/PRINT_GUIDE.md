# Print and assembly guide: Manual Upgradable Lazy Susan, Standard (202 mm)

- **Printer bed:** 220×220 mm Bed (220 × 220 mm)
- **Plates:** 8 · **Pieces:** 19 · **Filament:** about 934 g ($16.81 at $18/kg)
- **Slicer settings:** 0.20 mm layers · 4 walls · 20% gyroid · no supports · PLA+ or PETG. Print plate 1 (fit test) first.

## Print

1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.
2. Choose your filament and the settings above. Leave supports off.
3. Print `plate_01.3mf` first and try the fits. Then print **every** other plate, 2 to 8. Each file is one plate, not the whole kit.

| Plate | Pieces | Filament | Height | Parts |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 13 g | 12 mm | `00_fit_test.stl` |
| `plate_02.3mf` | 1 | 244 g | 39 mm | `01_pedestal_base.stl` |
| `plate_03.3mf` | 1 | 167 g | 16 mm | `02_geared_platter.stl` |
| `plate_04.3mf` | 7 | 131 g | 23 mm | `06_iphone_cradle_magsafe.stl`, `05a_yoke_arm_servo.stl`, `05c_yoke_crossbar_half_x2.stl`, `17_manual_servo_bay_adapter.stl`, `16_zero_hw_608_bushing_x2.stl`, `10_mat_edge_clips_x4.stl`, `05d_idler_spacer_8mm.stl` |
| `plate_05.3mf` | 2 | 113 g | 18 mm | `18_manual_hardware_kit_zero_hw.stl`, `04a_outrigger_rail_left.stl` |
| `plate_06.3mf` | 3 | 51 g | 22 mm | `15_zero_hw_glide_ring_r64.stl`, `05b_yoke_arm_idler.stl`, `19_phone_clips_x4.stl` |
| `plate_07.3mf` | 3 | 187 g | 34 mm | `04a_outrigger_rail_right.stl`, `04c_tower_idler.stl`, `04b_tower_servo.stl` |
| `plate_08.3mf` | 1 | 27 g | 10 mm | `05c_yoke_crossbar_half_x2.stl` |

## What to buy

Nothing. Every pin and bearing is printed. You need a small pair of flat-nose pliers.

Optional: stick-on rubber feet, 10 to 12 mm across, for the rings under the frame.

## 1. Try the fits first

Print `00_fit_test.stl` with the same filament and settings you will use for the rest. It takes about half an hour.

| Try this | It should | If it does not |
| :--- | :--- | :--- |
| Snap pin through the two small blocks, from the side with the recess | Push in by hand, click, and hold the blocks together | Too tight: trim the flare off the first layer, then lower the flow by 2% |
| Printed bushing into the round socket | Drop in with a light push | Too tight: set the slicer's X-Y hole compensation to +0.05 mm |
| Bushing on the spindle | Turn freely | Same as above |

Print the large parts only when all three work.

## 2. Build the frame (upside down)

Every pin here goes in from the underside.

1. Join rails `04a` left and right to the pedestal `01`: 4 `m4_14` pins per side.
2. Fix a tower to each rail, with 4 `m4_21` pins each. With the frame the right way up and the pedestal's open motor bay facing away from you, `04b` (the one with the open servo bay) is on the right and `04c` is on the left.
3. Stick on the rubber feet if you have them, then turn the frame the right way up.

## 3. Fit the platter

1. Set the glide ring `15` in its groove on the pedestal.
2. Push one bushing `16` onto the centre spindle.
3. Lower the platter `02` onto it, teeth down, and turn it by hand.
4. Push `center_pin` down through the middle. This stops the platter tipping or lifting off.

## 4. Fit the tower bearings

1. Push the other bushing `16` into the round seat of tower `04c`, from the **platter side**.
2. Slide the pivot block `17` into the servo bay of tower `04b` and fix it with 4 `m3_16` pins.

## 5. Build the arm on the table

1. Join the two crossbar halves `05c` with 4 `m4_lap` pins.
2. Join arms `05a` and `05b` to the ends with 2 `m4_20` pins each.
3. Pin the cradle `06` to the crossbar with 4 `m4_18` pins.

## 6. Hang the arm

1. Lift the arm between the towers, with `05a` at the pivot block. Put the spacer `05d` between arm `05b` and the bushing.
2. Push `tilt_pivot` through the pivot block into arm `05a`.
3. Push `m8_pin` from the inner side through arm `05b`, the spacer and the bushing. Slip `m8_washer` over its tip, on the outer side of the bushing, just before it clicks.
4. Swing the arm to 15, 30, 45 or 60° on the dial and slide `lock_pin` through tower `04c` into the arm.

Hold the arm whenever you pull the lock pin. Nothing else holds it up.

## 7. Fit the phone

1. Stand the phone in the cradle, camera facing the platter. It fits a cased iPhone 17 Pro Max (168 × 83 × 13 mm).
2. Slide the four clips `19` over the cradle edge into their grooves, clear of the camera. The phone cannot fall out once they are on.

The four mat clips `10` hold a calibration mat at the platter edge.

## Use it

Lock the arm at one angle, turn the platter one full turn, then move to the next angle.

## Add motors later

The frame, platter and arm stay. The servo takes the place of the pivot block `17`. Print the **Upgrade, standard** kit: it has only the extra parts, and its guide starts from this finished turntable. Keep your spare pins for it.

To take a snap pin out, squeeze its split tip with pliers and push it back. Cut the tip off if you cannot reach it properly, and use a spare.

## Which pin goes where

Lengths run from end to end, head included.

| Pin | Length | Needed | Spare | Where |
| :--- | :---: | :---: | :---: | :--- |
| `m4_14` | 21 mm | 8 | 2 | pedestal 01 to rails 04a, pushed up from below |
| `m4_21` | 28 mm | 8 | 2 | rails 04a to towers 04b / 04c, pushed up from below |
| `m4_lap` | 11 mm | 4 | 1 | crossbar half-lap 05c, flush head on the phone side |
| `m4_18` | 24 mm | 4 | 1 | cradle 06 to crossbar 05c |
| `m4_20` | 26 mm | 4 | 1 | arms 05a / 05b to crossbar 05c |
| `m3_16` | 22 mm | 4 | 1 | pivot block 17 to tower 04b |
| `center_pin` | 23 mm | 1 | 1 | platter hold-down, down through the platter centre and the spindle |
| `tilt_pivot` | 42 mm | 1 | 1 | through 17 into arm 05a |
| `m8_pin` | 38 mm | 1 | 1 | through arm 05b, spacer 05d and bushing 16 in tower 04c |
| `m8_washer` | 17 mm | 1 | 0 | behind the bushing, under the barb of the 8 mm pivot pin |
| `lock_pin` | 47 mm | 1 | 1 | tilt lock, through tower 04c into arm 05b |

## Other printer sizes

OrbitScan Studio packs this kit for your printer under **Print Rig**. From the command line:

```bash
.venv/bin/python cad/build_print_plates.py --variant compact_manual_zero_hw --bed 325x320 --out /tmp/compact_manual_zero_hw
```
