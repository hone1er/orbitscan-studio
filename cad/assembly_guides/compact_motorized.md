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
