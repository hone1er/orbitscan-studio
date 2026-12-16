# Print and assembly guide: Motor Upgrade for the Manual Lazy Susan, Standard (202 mm)

- **Printer bed:** 220×220 mm Bed (220 × 220 mm)
- **Plates:** 2 · **Pieces:** 10 · **Filament:** about 280 g ($5.04 at $18/kg)
- **Slicer settings:** 0.20 mm layers · 4 walls · 20-25% gyroid · no supports · PETG for parts next to motors, PLA+ or PETG elsewhere. Use the slicer corrections you found with the manual kit's fit test.

> **Not yet tested on real hardware.** The motorized builds are checked in simulation only. Check voltages with a meter and test the tilt direction without a phone first.

## Print

1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.
2. Choose your filament and the settings above. Leave supports off.
3. Print **every** plate, 1 to 2. Each file is one plate, not the whole kit.

| Plate | Pieces | Filament | Height | Parts |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 5 | 101 g | 34 mm | `11_optical_led_ring_mount.stl` (optional light ring), `14_servo_rear_cap.stl`, `01c_nema17_drop_spacer.stl` (NEMA 17 motor only), `03a_pinion_16t_28byj48.stl` (28BYJ-48 motor only), `03b_pinion_16t_nema17.stl` (NEMA 17 motor only) |
| `plate_02.3mf` | 5 | 179 g | 39 mm | `07_electronics_pod.stl`, `12_electronics_pod_lid.stl`, `09_nema17_riser_feet.stl` (NEMA 17 motor only), `01b_stepper_bridge_plate.stl`, `13_pinion_gear_shroud.stl` |

## What this kit is

Only the extra parts that turn a finished **manual standard** turntable into the motorized one. It is not a complete turntable. If you have not printed the manual kit, print the full standard kit instead.

You keep the frame, platter, bearings, arm, cradle and clips. The pivot block `17` is the only printed part you stop using.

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

## Before you print

Keep the spare pins from your manual kit. You need a `center_pin` and an `m8_pin`, and the kit came with one spare of each. If you have lost them, print `18_manual_hardware_kit_zero_hw.stl` again.

## Take the manual turntable apart

To take a snap pin out, squeeze its split tip with pliers and push it back. Cut the tip off if you cannot reach it properly, and use a spare.

1. Take the phone out. Hold the arm and pull `lock_pin`.
2. Take out `m8_pin` at tower `04c`, and keep the washer, the spacer `05d` and the bushing.
3. Take out `tilt_pivot` at tower `04b` and lift the arm away in one piece.
4. Take out the 4 `m3_16` pins and slide the pivot block `17` out of tower `04b`.
5. Take out `center_pin` and lift the platter off. Leave the glide ring and the bushing where they are.

The frame stays in one piece.

## Add the motors

1. **Turntable motor.**
   - 28BYJ-48: screw it under plate `01b`, then push pinion `03a` onto the shaft.
   - NEMA 17: put spacer `01c` between the motor and plate `01b`, screw it on, then fit pinion `03b`. Peel off any rubber feet and press a riser `09` into every foot ring (10 with the electronics pod), because this motor is taller than the frame.
2. Set plate `01b` in the motor bay, put shroud `13` on top, and fix both with the 4 M3 × 20 screws.
3. Lower the platter back on while turning it a little, so the teeth mesh. Turn it by hand: it should move freely, and the motor turns with it. Push a `center_pin` down through the middle.
4. Slide the servo into tower `04b`, shaft towards the platter. Put cap `14` over its back and fix with the 4 M3 × 25 screws.
5. Screw the servo horn to arm `05a`. Add the light ring `11` if you want it.
6. Hang the arm: spacer `05d` goes between arm `05b` and the bushing. Push an `m8_pin` through from the inside and add `m8_washer` behind the bushing. **Leave the horn off the servo shaft until the servo is powered and at its home angle.**
7. Screw on pod `07`, wire it, and close lid `12` last.

**Take the tilt lock pin out before you power the servo.** It is only for holding the arm by hand.

## Wire and test

Follow `ASSEMBLY_AND_WIRING_GUIDE.md`. It is in the `docs` folder of the kit download, and in `docs/wiring/` in the repository. Check every voltage with a meter before you connect the controller. Run the first tilt test without a phone.

## Other printer sizes

OrbitScan Studio packs this kit for your printer under **Print Rig**. From the command line:

```bash
.venv/bin/python cad/build_print_plates.py --variant compact_upgrade --bed 325x320 --out /tmp/compact_upgrade
```
