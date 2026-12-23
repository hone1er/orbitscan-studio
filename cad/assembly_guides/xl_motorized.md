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

## Optional bolts for a stiffer frame

{{xl_manual_zero_hw: Optional bolts for a stiffer frame}}

The controller, power supply, capacitors and wires are listed in `BOM_AND_WIRING.md`. It is in the `docs` folder of the kit download, and in `cad/autorig_xl/` in the repository.

## 1. Try the fits first

{{xl_manual_zero_hw: Try the fits first}}

## 2. Build the frame (upside down)

{{xl_manual_zero_hw: Build the frame (upside down)}}

If you use a NEMA 17 turntable motor, press a riser `09` into every foot ring (19 in all, 2 of them under the electronics pod). That motor is taller than the frame.

## 3. Fit the turntable motor, before the platter

1. Put the motor together.
   - NEMA 17: put spacer `01c` between the motor and plate `01b`, screw it on, then fit pinion `03b` and tighten its set screw on the flat of the shaft.
   - 28BYJ-48: screw it under plate `01b`, then push pinion `03a` onto the shaft.
2. Set plate `01b` in the motor bay, put shroud `13` on top, and fix both with the 4 M3 × 20 screws.
3. Screw pod arm `07b` to the frame and the electronics pod `07` to its end.

## 4. Fit the bearings

{{xl_manual_zero_hw: Fit the bearings}}

## 5. Build the platter in place

Turn the hub a little as you lower it, so its teeth mesh with the pinion.

{{xl_manual_zero_hw: Build the platter in place}}

## 6. Fit the tilt motor

1. Push a bushing `16` into the round seat of tower `04c`, from the **platter side**. Tower `04b` gets no bushing, because the gearbox carries its own shaft.
2. Take the small steel key out of the gearbox shaft. Put the shaft through tower `04b` from the outside and fix the gearbox with the 4 M4 × 12 screws, from the platter side.
3. Lay the motor wires back along the motor and slide collar `14` over them, with the wires in one of its four channels. Fix it with the 4 M4 × 20 screws from the platter side. Slide a washer and a nut into each side slot of the collar; the slot stops the nut turning.
4. Screw in the microswitch with the 2 M2 × 16 screws.

## 7. Build the arm on the table

{{xl_manual_zero_hw: Build the arm on the table}}
6. Fit the light ring `11` if you want it. The slots in its posts leave room for the charging cable. With the ring on, check the live picture after you aim the phone (step 9): turned towards its camera end, the ring can show in the corners.
7. Press an M4 nut into the pocket in arm `05a`.

## 8. Hang the arm

1. Lift the arm between the towers and slide `05a` onto the gearbox shaft, with the empty keyway of the shaft facing the set screw.
2. Put the thin pivot washer `21` on a `pivot_pin` and push the pin through the bushing in tower `04c` into the arm, from the outside. It clicks. The thick washer is only for the manual build.
3. Tighten the clamp screw, then the set screw.

## 9. Fit the phone

{{xl_manual_zero_hw: Fit the phone}}

Close the pod lid `12` after wiring.

**Take both tilt lock pins out before you power the motors.** They are only for holding the arm by hand.

## Cables

{{xl_manual_zero_hw: Cables (only when you add electronics)}}

## Optional: a spring that helps the motor

{{xl_manual_zero_hw: Optional: a spring that helps hold the arm}}

Do the check with the motor power off and both screws in the clamp of `05a` loose, so the arm swings freely. Then tighten them again. Use the 20:1 motor with or without the spring, so the arm stays up if the spring comes off.

## Wire and test

Follow `ASSEMBLY_AND_WIRING_GUIDE.md`. Do not skip the `PDN_UART` wire on the tilt driver: without it the arm can drop when the motor stops. It is in the `docs` folder of the kit download, and in `docs/wiring/` in the repository. Check every voltage with a meter before you connect the controller. Take the phone out for the first tilt test: the motor can start in the wrong direction and is strong enough to break the arm.
