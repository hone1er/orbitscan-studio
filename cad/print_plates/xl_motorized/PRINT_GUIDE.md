# Print and assembly guide: Full Motorized Lazy Susan, XL (520 mm)

- **Printer bed:** 220×220 mm Bed (220 × 220 mm)
- **Plates:** 24 · **Pieces:** 61 · **Filament:** about 3351 g ($60.32 at $18/kg)
- **Slicer settings:** 0.20 mm layers · 4 walls · 20-25% gyroid · no supports · PETG for parts next to motors, PLA+ or PETG elsewhere. Print plate 1 (fit test) first.

> **Not yet tested on real hardware.** The motorized builds are checked in simulation only. Check voltages with a meter and test the tilt direction without a phone first.

## Print

1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.
2. Choose your filament and the settings above. Leave supports off.
3. Print `plate_01.3mf` first and try the fits. Then print **every** other plate, 2 to 24. Each file is one plate, not the whole kit.

| Plate | Pieces | Filament | Height | Parts |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 40 g | 24 mm | `00_xl_fit_test.stl` |
| `plate_02.3mf` | 1 | 178 g | 19 mm | `02a_xl_platter_hub_82t.stl` |
| `plate_03.3mf` | 1 | 244 g | 39 mm | `01_pedestal_base.stl` |
| `plate_04.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_05.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_06.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_07.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_08.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_09.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_10.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_11.3mf` | 1 | 122 g | 12 mm | `02b_xl_platter_rim_wedge_x8.stl` |
| `plate_12.3mf` | 1 | 74 g | 7 mm | `18_xl_fastener_kit.stl` |
| `plate_13.3mf` | 1 | 57 g | 54 mm | `11_xl_optical_led_ring_mount.stl` (optional light ring) |
| `plate_14.3mf` | 4 | 128 g | 18 mm | `04a1_xl_rail_inner_x2.stl`, `05g_xl_crossbar_center.stl`, `02d_xl_platter_seam_key_x8.stl` ×2 |
| `plate_15.3mf` | 7 | 164 g | 37 mm | `04a1_xl_rail_inner_x2.stl`, `05a_xl_yoke_arm_inner.stl`, `02d_xl_platter_seam_key_x8.stl` ×5 |
| `plate_16.3mf` | 5 | 164 g | 37 mm | `06_xl_iphone_cradle_landscape.stl`, `05a2_xl_arm_hub_idler.stl`, `05h_xl_crossbar_end_x2.stl`, `02d_xl_platter_seam_key_x8.stl`, `16_zero_hw_608_bushing_x2.stl` |
| `plate_17.3mf` | 4 | 211 g | 44 mm | `04b_xl_tower_stepper_pg.stl`, `07_electronics_pod.stl`, `23_xl_aim_screw_set.stl`, `05c_xl_arm_tip_x2.stl` |
| `plate_18.3mf` | 4 | 232 g | 74 mm | `04c_xl_tower_idler.stl`, `12_electronics_pod_lid.stl`, `14_xl_nema17_rear_collar.stl`, `05c_xl_arm_tip_x2.stl` |
| `plate_19.3mf` | 4 | 106 g | 22 mm | `15_zero_hw_glide_ring_r64.stl`, `05h_xl_crossbar_end_x2.stl`, `07b_xl_pod_extension_arm.stl`, `16_zero_hw_608_bushing_x2.stl` |
| `plate_20.3mf` | 5 | 138 g | 37 mm | `20_xl_cable_clip_set.stl`, `04d_xl_perimeter_roller_pod_left_x2.stl`, `05b_xl_arm_mid_x2.stl`, `21_xl_pivot_washers.stl`, `01c_nema17_drop_spacer.stl` (NEMA 17 motor only) |
| `plate_21.3mf` | 3 | 234 g | 37 mm | `04a2_xl_rail_outer_x2.stl` ×2, `04d_xl_perimeter_roller_pod_left_x2.stl` |
| `plate_22.3mf` | 3 | 226 g | 39 mm | `04e_xl_roller_set.stl`, `09_nema17_riser_feet.stl` (NEMA 17 motor only), `04d_xl_perimeter_roller_pod_right_x2.stl` |
| `plate_23.3mf` | 7 | 155 g | 37 mm | `02c_xl_platter_center_cap.stl`, `04d_xl_perimeter_roller_pod_right_x2.stl`, `05b_xl_arm_mid_x2.stl`, `22_xl_aim_plate.stl`, `19_phone_clips_x4.stl`, `03a_pinion_16t_28byj48.stl` (28BYJ-48 motor only), `03b_pinion_16t_nema17.stl` (NEMA 17 motor only) |
| `plate_24.3mf` | 2 | 25 g | 12 mm | `01b_stepper_bridge_plate.stl`, `13_pinion_gear_shroud.stl` |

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

If a joint does not feel secure, put a steel bolt in place of its printed pin. The printed pins have a little play, and a tight bolt takes it out. You can do this one joint at a time, and the rig can stay together. Start with the tower feet and the arm joints.

| Bolt | Amount | Where, in place of |
| :--- | :---: | :--- |
| M4 × 35 socket head + washer + nylon lock nut | 8 | tower feet, in place of `m4_23`. Push the bolt up from under the rail so its head sits in the round recess, then put the washer and nut on top of the foot. Hold the head with a 3 mm hex key and turn the nut with a 7 mm socket |
| M4 × 20 countersunk + washer + nylon lock nut | 24 | 16 arm joints and 8 crossbar joints, in place of `lap_flush` |
| M4 × 35 + 2 washers + nylon lock nut | 4 | arm tips to the crossbar, in place of `m4_23` |
| M4 × 25 socket head + washer + nylon lock nut | 4 | aiming plate `22` to the crossbar, in place of `m4_14`. The heads sit in the recesses, so fit them before the cradle. This is the joint that carries the phone |
| M8 × 70 + 2 washers + nylon lock nut | 2 | tilt pivots, in place of `pivot_pin`. Keep the printed washers `21` under the bolt heads. Tighten until the arm still swings by hand |

Every hole for an M4 bolt is already 4.3 mm wide. M3 bolts of the same length also work with a washer under both the head and the nut. They are loose in the hole, so line the parts up and tighten them well. Use M4 at the tower feet and at plate `22`.

The controller, power supply, capacitors and wires are listed in `BOM_AND_WIRING.md`. It is in the `docs` folder of the kit download, and in `cad/autorig_xl/` in the repository.

## 1. Try the fits first

Print `00_xl_fit_test.stl` with the same filament and settings you will use for the rest. It takes about an hour and has a sample of every joint.

| Try this | It should | If it does not |
| :--- | :--- | :--- |
| Snap pin through the two small blocks, from the side with the recess | Push in by hand, click, and hold the blocks together | Too tight: trim the flare off the first layer, then lower the flow by 2% |
| Flat-head pin through the thin pair | Click, with the head level with or just under the surface | Same as above |
| Printed bushing into the round socket | Drop in with a light push | Too tight: set the slicer's X-Y hole compensation to +0.05 mm |
| Bushing on the spindle | Turn freely | Same as above |
| Axle through the fork, with the roller on it | Click in, and the roller spins when you flick it | Roller sticks: turn it by hand twenty times, then check its bore for strings |
| Thick lock pin through the small block | Slide in and out by hand | Same as for the bushing |
| Knob on the threaded stud | Screw on by hand along the whole thread, without wobbling much | Too tight: run it on and off a few times, then set X-Y hole compensation to +0.05 mm |
| Cable clip over the thinnest step of the stepped block | Snap on and stay put; it should not slide off under its own weight | Too loose: scale the clip set `20` to 98% across its width. Too tight: 102% |

Change one setting, print the fit test again, and print the large parts only when all of them work.

## 2. Build the frame (upside down)

Lay the parts upside down on a towel. Every pin here goes in from the underside.

1. Join an inner rail `04a1` to each side of the pedestal `01`: 4 `m4_14` pins per side.
2. Join an outer rail `04a2` to the end of each inner rail: 4 `m4_14` pins per side.
3. Fit the four roller pods `04d`, one at each corner, each with its roller fork at the outer end and pointing down at the towel: 4 `m4_14` pins each. Two are left-handed and two are right-handed, so a pod only lines up in its own corners.
4. Fix a tower to the end of each side, with 4 `m4_23` pins (or M4 × 35 bolts) each. With the frame the right way up and the pedestal's open motor bay facing away from you, `04b` (the one with the motor screw holes) is on the right and `04c` is on the left.
5. Stick on the rubber feet if you have them, then turn the frame the right way up.

If you use a NEMA 17 turntable motor, press a riser `09` into every foot ring (19 in all, 2 of them under the electronics pod). That motor is taller than the frame.

## 3. Fit the turntable motor, before the platter

1. Put the motor together.
   - NEMA 17: put spacer `01c` between the motor and plate `01b`, screw it on, then fit pinion `03b` and tighten its set screw on the flat of the shaft.
   - 28BYJ-48: screw it under plate `01b`, then push pinion `03a` onto the shaft.
2. Set plate `01b` in the motor bay, put shroud `13` on top, and fix both with the 4 M3 × 20 screws.
3. Screw pod arm `07b` to the frame and the electronics pod `07` to its end.

## 4. Fit the bearings

1. Set the glide ring `15` in its groove on the pedestal.
2. Push one bushing `16` onto the centre spindle.
3. Take six rollers with **two notches** and clip them into the forks with their axles: one in each pod and one in each outer rail. Check that each one spins.

The roller plate has 18 rollers in three sizes, so you can match the height of your own print. One notch is 21.6 mm, two is 22.0 mm and three is 22.4 mm.

## 5. Build the platter in place

Turn the hub a little as you lower it, so its teeth mesh with the pinion.

1. Lower the hub `02a` onto the spindle, teeth down. It should turn freely on the glide ring.
2. On a table, pin the seam keys `02d` to the wedges `02b` with `deck_flush` pins, two per joint. Wedge 1 gets a key on **both** sides. Wedges 2 to 7 get a key on the **left** side only, seen from the centre looking out. Wedge 8 gets none.
3. Drop wedge 1 straight down onto the hub. Work round to the left with wedges 2 to 8, always straight down. Each one lands on the key of the wedge before it, and wedge 8 closes the ring.
   - **Two-color ArUco wedges:** these are not all the same. Each has 1 to 8 dots near its inner edge, and the dots must count up **clockwise** seen from above, which is the opposite of the order you fit them in. Start with the 1-dot wedge, then work round to the left with 8, 7, 6, 5, 4, 3 and 2. The 1-dot wedge gets the two keys and the 2-dot wedge gets none. In any other order, the scan will be measured wrongly.
4. Press in the rest of the `deck_flush` pins: 2 through each wedge into the hub, and 2 into each key.
5. Press the centre cap `02c` in with 4 `deck_flush` pins. Leave the centre hole empty for now.
6. Turn the platter by hand.
   - It drags on one roller: change that roller for one with fewer notches.
   - The rim dips when you press above a roller: change that roller for one with more notches.
   - To change a roller, lift the platter off, squeeze the split tip of the axle and push it out.
7. When it turns smoothly, push `center_pin` down through the cap. This stops the platter lifting off.

## 6. Fit the tilt motor

1. Push a bushing `16` into the round seat of tower `04c`, from the **platter side**. Tower `04b` gets no bushing, because the gearbox carries its own shaft.
2. Take the small steel key out of the gearbox shaft. Put the shaft through tower `04b` from the outside and fix the gearbox with the 4 M4 × 12 screws, from the platter side.
3. Lay the motor wires back along the motor and slide collar `14` over them, with the wires in one of its four channels. Fix it with the 4 M4 × 20 screws from the platter side. Slide a washer and a nut into each side slot of the collar; the slot stops the nut turning.
4. Screw in the microswitch with the 2 M2 × 16 screws.

## 7. Build the arm on the table

1. Make the two side arms. `05a` (with the thick hub) and `05a2` are the pivot ends. To each, join a middle `05b` and then a tip `05c`, with 4 `lap_flush` pins (or M4 × 20 countersunk bolts) per joint. The pins go in from the outside, through the countersinks in `05b`.
2. Make the crossbar: `05g` in the middle and a `05h` at each end, 4 `lap_flush` pins per joint.
3. Join the crossbar to the two arm tips with 2 `m4_23` pins (or M4 × 35 bolts) per side, pushed in from the back of the crossbar.
4. Pin the aiming plate `22` to the middle of the crossbar with 4 `m4_14` pins, dome towards the platter side, ears up and down.
5. Screw each knob of `23` on and off its stud once, to clear the threads. Push the 4 studs through the phone cradle `06` from the phone side, flat heads into their slots. Set the cradle on the dome with the studs through the ears of `22`, and screw on the 4 knobs from behind, round side first. Tighten them a little at a time, going round, until the cradle sits square and firm.
6. Fit the light ring `11` if you want it. The slots in its posts leave room for the charging cable. With the ring on, check the live picture after you aim the phone (step 9): turned towards its camera end, the ring can show in the corners.
7. Press an M4 nut into the pocket in arm `05a`.

## 8. Hang the arm

1. Lift the arm between the towers and slide `05a` onto the gearbox shaft, with the empty keyway of the shaft facing the set screw.
2. Put the thin pivot washer `21` on a `pivot_pin` and push the pin through the bushing in tower `04c` into the arm, from the outside. It clicks. The thick washer is only for the manual build.
3. Tighten the clamp screw, then the set screw.

## 9. Fit the phone

1. Lay the phone in the cradle, camera facing the platter. It fits a cased iPhone 17 Pro Max (168 × 83 × 13 mm).
2. Slide the four clips `19` over the cradle edge into their grooves: two in the middle, two at the end away from the camera. The phone cannot fall out once they are on.
3. Aim the camera if it does not look at the middle of the platter. The phone turns up to 4° up, down, left or right, and you can do this from behind with the phone in place. **The camera turns towards the knobs you tighten.**

   - Loosen the two knobs on the opposite side a little first, then tighten the two on the side you want.
   - A quarter turn is about 1° up or down, and about 2° sideways.
   - To finish, tighten all four firmly by hand. No pliers: the threads are plastic. The phone should not move when you push on its corners.
   - Aim before a scan, not during one. Check the knobs again after a day, because plastic settles a little.

Close the pod lid `12` after wiring.

**Take both tilt lock pins out before you power the motors.** They are only for holding the arm by hand.

## Cables

The clips and saddles of `20` hold one cable bundle, up to 9 mm thick, on the `04b` side. Push each cable into a clip through its open mouth.

1. Run the cables from the electronics pod round the pedestal on the desk, then along the top of the `04b` side rails, held by the 4 saddles. Keep them flat on the rail near the centre: the platter's gear is only 10 mm above it.
2. Lead them over the foot of `04b`, between the bolts, and out through the window, held by the clip on the window edge.
3. Take the motor and switch cables from there. Run the rest up the outside of the tower and over the top of the arch, through the clip there.
4. From the arch, leave a loose loop of about 100 mm to the first clip on the top edge of the arm. Swing the arm from 15 to 60° and check that the loop never pulls tight and does not drop between the arm and the tower.
5. Clip the cables along the top edge of the arm and under the crossbar to the light ring and the phone.

## Optional: a spring that helps the motor

A steel spring on the `04c` side, the side without a motor, carries about a sixth to a third of the arm's weight. The arm swings up more easily and pulls less on the lock pins, or on the motor if you add one. The spring clears the arm and the tower over the whole swing.

Use **one** spring, on this side only. Two can lift the arm by themselves when the phone is out.

| Part | Amount | Notes |
| :--- | :---: | :--- |
| Extension spring, 3/8 in wide, 3-3/8 in long, 0.041 in wire, open loops | 1 | Prime-Line SP 9670, sold by hardware stores in a pack of 2 |
| M4 × 30 socket head | 2 | one in the tower, one in the arm |
| M4 nylon lock nut | 4 | two per bolt |
| M4 washer, 12 mm wide | 6 | three per bolt. The spring slips over a bare nut, so do not leave out the one at the tip |

Another spring works if it is about 85 mm long over its loops, pulls about 0.3 N more for every millimetre of stretch, and may be stretched by at least 60 mm. A weaker one is fine. A stronger one is not.

- **Tower:** use the 4.3 mm hole above the pivot of `04c`. If your tower was printed without it, drill it: from the centre of the pivot, 35 mm straight up and 20 mm to the side **away** from the four lock holes. Measure well, because a hole higher up or closer to the lock holes makes the spring too strong or lets it rub. Push a bolt with a washer in from the outside. Fix it with a washer and nut on the inside.
- **Arm:** at the joint of `05a2` and `05b`, take out the upper pin nearest the pivot. Push the other bolt through that hole from the inside, with its head towards the platter. Fix it with a washer and nut on the tower side.
- **Spring:** lock the arm at 60° with both pins, where the spring pulls least. Hook the spring on the tower bolt, then on the arm bolt. Put a washer and nut on the tip of each bolt, so the spring cannot slip off.
- **Check, with the phone out:** hold the arm, take out both lock pins and lower it slowly from 60° to 15°. It must still want to sink at every angle. If it rises or floats, take the spring off.

A stretched spring can snap back. Wear safety glasses when you hook it on, and keep your face away from it. Take it off before you take the arm or its pivots apart. Rubber bands work for a test, but they go brittle and break.

Do the check with the motor power off and both screws in the clamp of `05a` loose, so the arm swings freely. Then tighten them again. Use the 20:1 motor with or without the spring, so the arm stays up if the spring comes off.

## Wire and test

Follow `ASSEMBLY_AND_WIRING_GUIDE.md`. Do not skip the `PDN_UART` wire on the tilt driver: without it the arm can drop when the motor stops. It is in the `docs` folder of the kit download, and in `docs/wiring/` in the repository. Check every voltage with a meter before you connect the controller. Take the phone out for the first tilt test: the motor can start in the wrong direction and is strong enough to break the arm.

## Which pin goes where

Lengths run from end to end, head included.

| Pin | Length | Needed | Spare | Where |
| :--- | :---: | :---: | :---: | :--- |
| `deck_flush` | 12 mm | 52 | 6 | platter: 16 wedge to hub, 32 wedge to seam key, 4 centre cap |
| `lap_flush` | 13 mm | 24 | 4 | 16 arm laps (05a/05a2 to 05b to 05c), 8 crossbar laps (05g to 05h) |
| `m4_14` | 21 mm | 36 | 4 | 8 pedestal to inner rail, 8 inner to outer rail, 16 roller pods, 4 phone aiming plate 22 |
| `m4_23` | 30 mm | 12 | 3 | 8 tower feet, 4 arm tips to crossbar |
| `center_pin` | 31 mm | 1 | 1 | platter hold-down, down through the centre cap, hub and spindle |
| `pivot_pin` | 64 mm | 2 | 1 | through each pivot washer and tower bushing into the arm hub |
| `lock_pin` | 48 mm | 2 | 1 | tilt lock, one through each tower into the arm lug |

## Other printer sizes

OrbitScan Studio packs this kit for your printer under **Print Rig**. From the command line:

```bash
.venv/bin/python cad/build_print_plates.py --variant xl_motorized --bed 325x320 --out /tmp/xl_motorized
```
