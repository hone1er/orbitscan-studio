# Print and assembly guide: Motor Upgrade for the Manual Lazy Susan, XL (520 mm)

- **Printer bed:** 220×220 mm Bed (220 × 220 mm)
- **Plates:** 3 · **Pieces:** 11 · **Filament:** about 431 g ($7.76 at $18/kg)
- **Slicer settings:** 0.20 mm layers · 4 walls · 20-25% gyroid · no supports · PETG for parts next to motors, PLA+ or PETG elsewhere. Use the slicer corrections you found with the manual kit's fit test.

> **Not yet tested on real hardware.** The motorized builds are checked in simulation only. Check voltages with a meter and test the tilt direction without a phone first.

## Print

1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.
2. Choose your filament and the settings above. Leave supports off.
3. Print **every** plate, 1 to 3. Each file is one plate, not the whole kit.

| Plate | Pieces | Filament | Height | Parts |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 57 g | 54 mm | `11_xl_optical_led_ring_mount.stl` (optional light ring) |
| `plate_02.3mf` | 4 | 275 g | 74 mm | `09_nema17_riser_feet.stl` (NEMA 17 motor only), `07_electronics_pod.stl`, `12_electronics_pod_lid.stl`, `14_xl_nema17_rear_collar.stl` |
| `plate_03.3mf` | 6 | 100 g | 22 mm | `07b_xl_pod_extension_arm.stl`, `01b_stepper_bridge_plate.stl`, `13_pinion_gear_shroud.stl`, `01c_nema17_drop_spacer.stl` (NEMA 17 motor only), `03a_pinion_16t_28byj48.stl` (28BYJ-48 motor only), `03b_pinion_16t_nema17.stl` (NEMA 17 motor only) |

## What this kit is

Only the extra parts that turn a finished **manual XL** turntable into the motorized one. It is not a complete turntable. If you have not printed the manual kit, print the full XL kit instead.

Every printed part of the manual XL stays in use.

## What to buy

Every part you need to print is in the kit. You buy the motors, their screws and the electronics.

| Part | Amount | Where |
| :--- | :---: | :--- |
| NEMA 17 with 20:1 planetary gearbox, 8 mm shaft (STEPPERONLINE 17HS19-1684S-MG20), with TMC2209 | 1 | tilt. Tower `04b` fits the MG series only. Before you buy, check the drawing on the shop page: four M4 holes on a 35 mm circle and a 25 mm round step |
| Turntable motor: NEMA 17 (1.8°, 5 mm D-shaft) with TMC2209, recommended. 28BYJ-48 parts are also in the kit. | 1 | turntable |
| KW11-3Z microswitch | 1 | tilt home position |
| M3 × 20 socket head | 4 | shroud `13` and plate `01b` into the pedestal |
| M3 × 16 flat head | 4 | NEMA 17 through `01b` and `01c` |
| M3 × 10 flat head + nut | 2 | only for a 28BYJ-48 |
| M4 × 12 socket head | 4 | gearbox face to tower `04b`. Longer screws hit the bottom of the holes. |
| M4 × 20 + washer + nut | 4 | motor collar `14` to tower `04b` |
| M2 × 16 | 2 | microswitch. They cut their own thread, so no nuts. |
| M4 × 30 + nut | 1 | clamp in arm `05a` |
| M4 × 12 set screw + nut | 1 | shaft lock in arm `05a` |
| M4 × 20 + nut | 4 | pod arm `07b` and electronics pod `07` |
| M3 × 8 | 4 | pod lid `12` |
| M4 × 60 + washer + nut | 4 | light ring `11` (optional) |

## Before you print

**Look at tower `04b` first.** The gearbox needs four holes in a cross around the pivot, opposite holes 35 mm apart. Earlier towers have them in a square instead, and the motor does not fit. If yours is one of those, reprint `04b`.

Keep the spare pins from your manual kit. You need a `center_pin` and a `pivot_pin`, and the kit came with one spare of each. If you have lost them, print `18_xl_fastener_kit.stl` again. The cable clips `20` are part of the manual kit. If yours came without them, print `20_xl_cable_clip_set.stl`.

## Take the manual turntable apart

To take a snap pin out, squeeze its split tip with pliers and push it back. Cut the tip off if you cannot reach it properly, and use a spare.

1. Take the phone out. Have someone hold the arm, then pull both `lock_pin`s.
2. Take out the two `pivot_pin`s and lift the arm away in one piece. Leave the bushing in tower `04c`, and push the one in `04b` out from the platter side: the gearbox carries its own shaft. Keep the thin washer from `04c`; the thick one from `04b` is not used with the motor.
3. Take out `center_pin` and lift the platter off in one piece, straight up. Two people make this easier.

The frame, platter and rollers stay as they are.

## Add the motors

1. Put the turntable motor together.
   - NEMA 17: put spacer `01c` between the motor and plate `01b`, screw it on, then fit pinion `03b` and tighten its set screw on the flat of the shaft.
   - 28BYJ-48: screw it under plate `01b`, then push pinion `03a` onto the shaft.
2. Set plate `01b` in the motor bay, put shroud `13` on top, and fix both with the 4 M3 × 20 screws.
3. Screw pod arm `07b` to the frame and the electronics pod `07` to its end.
4. With a NEMA 17 turntable motor, peel off any rubber feet and press a riser `09` into every foot ring (19 in all, 2 of them under the electronics pod). That motor is taller than the frame.
5. Lower the platter back on while turning it a little, so the teeth mesh with the pinion. Turn it by hand: it should move freely, and the motor turns with it. Push a `center_pin` down through the cap.
6. Take the small steel key out of the gearbox shaft. Put the shaft through tower `04b` from the outside and fix the gearbox with the 4 M4 × 12 screws, from the platter side.
7. Lay the motor wires back along the motor and slide collar `14` over them, with the wires in one of its four channels. Fix it with the 4 M4 × 20 screws from the platter side. Slide a washer and a nut into each side slot of the collar; the slot stops the nut turning.
8. Screw in the microswitch with the 2 M2 × 16 screws.
9. Fit the light ring `11` to the arm if you want it. It needs the phone cradle `06` with the aiming plate `22`; if your manual kit came without that plate, print `06`, `22` and `23` too. With the ring on, check the live picture after you aim the phone: turned towards its camera end, the ring can show in the corners. Press an M4 nut into the pocket in arm `05a`.

## Hang the arm

1. Lift the arm between the towers and slide `05a` onto the gearbox shaft, with the empty keyway of the shaft facing the set screw.
2. Put the thin pivot washer `21` on a `pivot_pin` and push the pin through the bushing in tower `04c` into the arm, from the outside. It clicks. The thick washer is only for the manual build.
3. Tighten the clamp screw, then the set screw.

Close the pod lid `12` after wiring.

**Take both tilt lock pins out before you power the motors.** They are only for holding the arm by hand.

## Cables

The clips and saddles of `20` hold one cable bundle, up to 9 mm thick, on the `04b` side. Push each cable into a clip through its open mouth.

1. Run the cables from the electronics pod round the pedestal on the desk, then along the top of the `04b` side rails, held by the 4 saddles. Keep them flat on the rail near the centre: the platter's gear is only 10 mm above it.
2. Lead them over the foot of `04b`, between the bolts, and out through the window, held by the clip on the window edge.
3. Take the motor and switch cables from there. Run the rest up the outside of the tower and over the top of the arch, through the clip there.
4. From the arch, leave a loose loop of about 100 mm to the first clip on the top edge of the arm. Swing the arm from 15 to 60° and check that the loop never pulls tight and does not drop between the arm and the tower.
5. Clip the cables along the top edge of the arm and under the crossbar to the light ring and the phone.

## Wire and test

Follow `ASSEMBLY_AND_WIRING_GUIDE.md`. Do not skip the `PDN_UART` wire on the tilt driver: without it the arm can drop when the motor stops. It is in the `docs` folder of the kit download, and in `docs/wiring/` in the repository. Check every voltage with a meter before you connect the controller. Take the phone out for the first tilt test: the motor can start in the wrong direction and is strong enough to break the arm.

## Other printer sizes

OrbitScan Studio packs this kit for your printer under **Print Rig**. From the command line:

```bash
.venv/bin/python cad/build_print_plates.py --variant xl_upgrade --bed 325x320 --out /tmp/xl_upgrade
```
