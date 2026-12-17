# Print and assembly guide: Full Motorized Lazy Susan, Standard (202 mm)

- **Printer bed:** 220×220 mm Bed (220 × 220 mm)
- **Plates:** 9 · **Pieces:** 28 · **Filament:** about 1202 g ($21.63 at $18/kg)
- **Slicer settings:** 0.20 mm layers · 4 walls · 20-25% gyroid · no supports · PETG for parts next to motors, PLA+ or PETG elsewhere. Print plate 1 (fit test) first.

> **Not yet tested on real hardware.** The motorized builds are checked in simulation only. Check voltages with a meter and test the tilt direction without a phone first.

## Print

1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.
2. Choose your filament and the settings above. Leave supports off.
3. Print `plate_01.3mf` first and try the fits. Then print **every** other plate, 2 to 9. Each file is one plate, not the whole kit.

| Plate | Pieces | Filament | Height | Parts |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 13 g | 12 mm | `00_fit_test.stl` |
| `plate_02.3mf` | 1 | 244 g | 39 mm | `01_pedestal_base.stl` |
| `plate_03.3mf` | 1 | 167 g | 16 mm | `02_geared_platter.stl` |
| `plate_04.3mf` | 3 | 95 g | 32 mm | `11_optical_led_ring_mount.stl` (optional light ring), `05a_yoke_arm_servo.stl`, `10_mat_edge_clips_x4.stl` |
| `plate_05.3mf` | 5 | 154 g | 39 mm | `06_iphone_cradle_magsafe.stl`, `05b_yoke_arm_idler.stl`, `09_nema17_riser_feet.stl` (NEMA 17 motor only), `16_zero_hw_608_bushing_x2.stl`, `05d_idler_spacer_8mm.stl` |
| `plate_06.3mf` | 2 | 113 g | 18 mm | `18_manual_hardware_kit_zero_hw.stl`, `04a_outrigger_rail_left.stl` |
| `plate_07.3mf` | 5 | 130 g | 34 mm | `15_zero_hw_glide_ring_r64.stl`, `07_electronics_pod.stl`, `12_electronics_pod_lid.stl`, `01b_stepper_bridge_plate.stl`, `14_servo_rear_cap.stl` |
| `plate_08.3mf` | 3 | 187 g | 34 mm | `04a_outrigger_rail_right.stl`, `04c_tower_idler.stl`, `04b_tower_servo.stl` |
| `plate_09.3mf` | 7 | 98 g | 12 mm | `05c_yoke_crossbar_half_x2.stl` ×2, `13_pinion_gear_shroud.stl`, `19_phone_clips_x4.stl`, `01c_nema17_drop_spacer.stl` (NEMA 17 motor only), `03a_pinion_16t_28byj48.stl` (28BYJ-48 motor only), `03b_pinion_16t_nema17.stl` (NEMA 17 motor only) |

## What to buy

Every part you need to print is in the kit. You buy the motors, their screws and the electronics.

| Part | Amount | Where |
| :--- | :---: | :--- |
| DS3225 or DS3235 servo, 270°, with a round 25-tooth metal horn | 1 | tilt |
| Turntable motor: 28BYJ-48 with ULN2003 board, **or** NEMA 17 (1.8°, 5 mm D-shaft) with TMC2209 | 1 | turntable |
| M3 × 20 socket head | 4 | shroud `13` and plate `01b` into the pedestal |
| M3 × 10 flat head + nut | 2 | 28BYJ-48 to `01b` |
| M3 × 16 flat head | 4 | NEMA 17 through `01b` and `01c` |
| M3 × 25 + nut | 4 | servo and cap `14` to tower `04b` |
| M3 × 16 | 4 | servo horn to arm `05a` |
| M4 × 20 + nut | 2 | electronics pod `07` |
| M3 × 8 | 4 | pod lid `12` |
| M4 × 35 + nut | 4 | light ring `11` (optional) |

The controller, power supply, capacitors and wires are listed in `BOM_AND_WIRING.md`. It is in the `docs` folder of the kit download, and in `cad/motorized_rig/` in the repository.

Choose one turntable motor. You can leave out the parts marked for the other one.

## Assemble

1. **Fit test, frame and platter.** Print `00_fit_test.stl` first: the snap pin should click in by hand, and the bushing should drop into its socket and turn on the spindle. Then pin rails `04a` to the pedestal `01` from below (8 `m4_14`) and towers `04b` and `04c` to the rails (8 `m4_21`). Seen from the side away from the motor bay, `04b` is on the right.
2. **Turntable motor, before the platter.**
   - 28BYJ-48: screw it under plate `01b`, then push pinion `03a` onto the shaft.
   - NEMA 17: put spacer `01c` between the motor and plate `01b`, screw it on, then fit pinion `03b`. Press a riser `09` into every foot ring (10), because this motor is taller than the frame.
3. Set plate `01b` in the motor bay, put shroud `13` on top, and fix both with the 4 M3 × 20 screws.
4. Set glide ring `15` in its groove and a bushing `16` on the spindle. Lower platter `02` on while turning it a little, so the teeth mesh. Turn it by hand: it should move freely, and the motor turns with it. Push `center_pin` down through the middle.
5. Push the other bushing `16` into tower `04c`, from the platter side.
6. Slide the servo into tower `04b`, shaft towards the platter. Put cap `14` over its back and fix with the 4 M3 × 25 screws.
7. **Arm, on the table.** Join the halves of crossbar `05c` (4 `m4_lap`), then arms `05a` and `05b` (4 `m4_20`), then cradle `06` (4 `m4_18`). Add the light ring `11` if you want it. Screw the servo horn to `05a`.
8. Hang the arm: spacer `05d` goes between arm `05b` and the bushing. Push `m8_pin` through from the inside and add `m8_washer` behind the bushing. **Leave the horn off the servo shaft until the servo is powered and at its home angle.**
9. Screw on pod `07`, wire it, and close lid `12` last.
10. Fit the phone and the four clips `19`.

**Take the tilt lock pin out before you power the servo.** It is only for holding the arm by hand.

The fastener plate also holds the pins for the manual kit's pivot block (`m3_16`, `tilt_pivot`). This build does not use them.

## Wire and test

Follow `ASSEMBLY_AND_WIRING_GUIDE.md`. It is in the `docs` folder of the kit download, and in `docs/wiring/` in the repository. Check every voltage with a meter before you connect the controller. Run the first tilt test without a phone.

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
.venv/bin/python cad/build_print_plates.py --variant compact_motorized --bed 325x320 --out /tmp/compact_motorized
```
