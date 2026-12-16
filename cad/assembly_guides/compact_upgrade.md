## What this kit is

Only the extra parts that turn a finished **manual standard** turntable into the motorized one. It is not a complete turntable. If you have not printed the manual kit, print the full standard kit instead.

You keep the frame, platter, bearings, arm, cradle and clips. The pivot block `17` is the only printed part you stop using.

## What to buy

{{compact_motorized: What to buy}}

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

{{compact_motorized: Wire and test}}
