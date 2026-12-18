# Print and assembly guide: Manual Upgradable Lazy Susan, XL (520 mm)

- **Printer bed:** 220×220 mm Bed (220 × 220 mm)
- **Plates:** 22 · **Pieces:** 50 · **Filament:** about 2920 g ($52.55 at $18/kg)
- **Slicer settings:** 0.20 mm layers · 4 walls · 20% gyroid · no supports · PLA+ or PETG. Print plate 1 (fit test) first.

## Print

1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.
2. Choose your filament and the settings above. Leave supports off.
3. Print `plate_01.3mf` first and try the fits. Then print **every** other plate, 2 to 22. Each file is one plate, not the whole kit.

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
| `plate_13.3mf` | 4 | 128 g | 18 mm | `04a1_xl_rail_inner_x2.stl`, `05g_xl_crossbar_center.stl`, `02d_xl_platter_seam_key_x8.stl` ×2 |
| `plate_14.3mf` | 7 | 164 g | 37 mm | `04a1_xl_rail_inner_x2.stl`, `05a_xl_yoke_arm_inner.stl`, `02d_xl_platter_seam_key_x8.stl` ×5 |
| `plate_15.3mf` | 5 | 164 g | 37 mm | `06_xl_iphone_cradle_landscape.stl`, `05a2_xl_arm_hub_idler.stl`, `05h_xl_crossbar_end_x2.stl`, `02d_xl_platter_seam_key_x8.stl`, `16_zero_hw_608_bushing_x2.stl` |
| `plate_16.3mf` | 4 | 194 g | 44 mm | `04b_xl_tower_stepper_pg.stl`, `05h_xl_crossbar_end_x2.stl`, `04d_xl_perimeter_roller_pod_left_x2.stl`, `16_zero_hw_608_bushing_x2.stl` |
| `plate_17.3mf` | 4 | 243 g | 48 mm | `04c_xl_tower_idler.stl`, `04d_xl_perimeter_roller_pod_left_x2.stl`, `04d_xl_perimeter_roller_pod_right_x2.stl`, `05c_xl_arm_tip_x2.stl` |
| `plate_18.3mf` | 5 | 133 g | 37 mm | `15_zero_hw_glide_ring_r64.stl`, `04d_xl_perimeter_roller_pod_right_x2.stl`, `05b_xl_arm_mid_x2.stl`, `05c_xl_arm_tip_x2.stl`, `21_xl_pivot_washers.stl` |
| `plate_19.3mf` | 3 | 87 g | 16 mm | `20_xl_cable_clip_set.stl`, `05b_xl_arm_mid_x2.stl`, `22_xl_aim_plate.stl` |
| `plate_20.3mf` | 3 | 195 g | 37 mm | `04a2_xl_rail_outer_x2.stl` ×2, `19_phone_clips_x4.stl` |
| `plate_21.3mf` | 2 | 68 g | 11 mm | `04e_xl_roller_set.stl`, `23_xl_aim_screw_set.stl` |
| `plate_22.3mf` | 1 | 33 g | 5 mm | `02c_xl_platter_center_cap.stl` |

## What to buy

Nothing. Every pin, roller and bearing is printed. You need a small pair of flat-nose pliers and, if the first layer flares out, a craft knife.

Optional: 16 stick-on rubber feet, 10 to 12 mm across, for the rings under the frame.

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

![The six fit tests: snap pin, flat-head pin, bushing in the socket, bushing on the spindle, axle through fork and roller, lock pin](images/xl_manual/1.png)

Change one setting, print the fit test again, and print the large parts only when all of them work.

## 2. Build the frame (upside down)

Lay the parts upside down on a towel. Every pin here goes in from the underside.

1. Join an inner rail `04a1` to each side of the pedestal `01`: 4 `m4_14` pins per side.

   ![Frame upside down: an inner rail 04a1 slides up to each side of the pedestal 01, with four m4_14 pins above each joint](images/xl_manual/2-1.png)
2. Join an outer rail `04a2` to the end of each inner rail: 4 `m4_14` pins per side.

   ![An outer rail 04a2 slides onto the end of each inner rail, with four m4_14 pins per side](images/xl_manual/2-2.png)
3. Fit the four roller pods `04d`, one at each corner, each with its roller fork at the outer end and pointing down at the towel: 4 `m4_14` pins each. Two are left-handed and two are right-handed, so a pod only lines up in its own corners.

   ![The four roller pods 04d at the corners of the frame. The two left-handed pods sit diagonally across from each other, and so do the two right-handed ones](images/xl_manual/2-3.png)
4. Fix a tower to the end of each side, with 4 `m4_23` pins (or M4 × 35 bolts) each. With the frame the right way up and the pedestal's open motor bay facing away from you, `04b` (the one with the motor screw holes) is on the right and `04c` is on the left.

   ![The two towers are pinned from below with m4_23 pins. Right way up, with the motor bay facing away, 04b is on the right and 04c on the left](images/xl_manual/2-4.png)
5. Stick on the rubber feet if you have them, then turn the frame the right way up.

   ![Sixteen rubber feet on the rings under the frame, then the frame is turned over](images/xl_manual/2-5.png)

## 3. Fit the bearings

1. Set the glide ring `15` in its groove on the pedestal.

   ![The glide ring 15 goes down into the groove on the pedestal](images/xl_manual/3-1.png)
2. Push one bushing `16` onto the centre spindle.

   ![A bushing 16 goes down onto the centre spindle](images/xl_manual/3-2.png)
3. Take six rollers with **two notches** and clip them into the forks with their axles: one in each pod and one in each outer rail. Check that each one spins.

   ![Six rollers: one in each pod and one in each outer rail. The roller drops into the fork and the axle goes through. Use the rollers with two notches](images/xl_manual/3-3.png)

The roller plate has 18 rollers in three sizes, so you can match the height of your own print. One notch is 21.6 mm, two is 22.0 mm and three is 22.4 mm.

## 4. Build the platter in place

1. Lower the hub `02a` onto the spindle, teeth down. It should turn freely on the glide ring.

   ![The hub 02a goes down onto the spindle, teeth down](images/xl_manual/4-1.png)
2. On a table, pin the seam keys `02d` to the wedges `02b` with `deck_flush` pins, two per joint. Wedge 1 gets a key on **both** sides. Wedges 2 to 7 get a key on the **left** side only, seen from the centre looking out. Wedge 8 gets none.

   ![Wedge 1 has a seam key 02d on both sides, wedges 2 to 7 have one on the left side only, wedge 8 has none](images/xl_manual/4-2.png)
3. Drop wedge 1 straight down onto the hub. Work round to the left with wedges 2 to 8, always straight down. Each one lands on the key of the wedge before it, and wedge 8 closes the ring.

   ![Wedge 3 goes straight down onto the key of wedge 2. From above, the wedges are fitted counter-clockwise, 1 to 8](images/xl_manual/4-3.png)
   - **Two-color ArUco wedges:** these are not all the same. Each has 1 to 8 dots near its inner edge, and the dots must count up **clockwise** seen from above, which is the opposite of the order you fit them in. Start with the 1-dot wedge, then work round to the left with 8, 7, 6, 5, 4, 3 and 2. The 1-dot wedge gets the two keys and the 2-dot wedge gets none. In any other order, the scan will be measured wrongly.

     ![The two-color platter from above: the 1-dot wedge is fitted first, then 8, 7, 6, 5, 4, 3 and 2 dots to the left. The dots are near the inner edge](images/xl_manual/4-3-markers.png)
4. Press in the rest of the `deck_flush` pins: 2 through each wedge into the hub, and 2 into each key.

   ![The other 32 deck_flush pins: at each wedge, two go into the hub and two into each key](images/xl_manual/4-4.png)
5. Press the centre cap `02c` in with 4 `deck_flush` pins. Leave the centre hole empty for now.

   ![The centre cap 02c with its four deck_flush pins. The centre hole stays empty](images/xl_manual/4-5.png)
6. Turn the platter by hand.

   ![Turn the platter by hand. To change a roller, push the axle out with the platter off, then fit one with one notch if it drags or three if the rim dips](images/xl_manual/4-6.png)
   - It drags on one roller: change that roller for one with fewer notches.
   - The rim dips when you press above a roller: change that roller for one with more notches.
   - To change a roller, lift the platter off, squeeze the split tip of the axle and push it out.
7. When it turns smoothly, push `center_pin` down through the cap. This stops the platter lifting off.

   ![The center_pin goes down through the middle of the cap](images/xl_manual/4-7.png)

## 5. Build the arm on the table

1. Make the two side arms. `05a` (with the thick hub) and `05a2` are the pivot ends. To each, join a middle `05b` and then a tip `05c`, with 4 `lap_flush` pins (or M4 × 20 countersunk bolts) per joint. The pins go in from the outside, through the countersinks in `05b`.

   ![The two side arms: 05a, 05b and 05c for tower 04b, and 05a2, 05b and 05c for tower 04c, with four lap_flush pins per joint](images/xl_manual/5-1.png)
2. Make the crossbar: `05g` in the middle and a `05h` at each end, 4 `lap_flush` pins per joint.

   ![The crossbar: 05g in the middle and a 05h at each end, with four lap_flush pins per joint](images/xl_manual/5-2.png)
3. Join the crossbar to the two arm tips with 2 `m4_23` pins (or M4 × 35 bolts) per side, pushed in from the back of the crossbar.

   ![The crossbar goes onto the two arm tips 05c, with two m4_23 pins per side](images/xl_manual/5-3.png)
4. Pin the aiming plate `22` to the middle of the crossbar with 4 `m4_14` pins, dome towards the platter side, ears up and down.

   ![The aiming plate 22 on the platter side of the crossbar, dome outward, with four m4_14 pins](images/xl_manual/5-4.png)
5. Screw each knob of `23` on and off its stud once, to clear the threads. Push the 4 studs through the phone cradle `06` from the phone side, flat heads into their slots. Set the cradle on the dome with the studs through the ears of `22`, and screw on the 4 knobs from behind, round side first. Tighten them a little at a time, going round, until the cradle sits square and firm.

   ![Left: the four studs go through the cradle 06, and the cradle goes onto the dome of plate 22. Right: the four knobs go on from behind, round side first](images/xl_manual/5-5.png)

## 6. Hang the arm

1. Push a bushing `16` into the round seat of each tower. At `04b` it goes in from the **outside**, at `04c` from the **platter side**.

   ![A bushing 16 goes into tower 04b from the outside and into tower 04c from the platter side](images/xl_manual/6-1.png)
2. Lift the arm between the towers, with `05a` at tower `04b`. Spread the arms by about half a millimetre so the hubs slip in.

   ![The arm goes down between the towers, with 05a at tower 04b and 05a2 at tower 04c](images/xl_manual/6-2.png)
3. Put a pivot washer `21` on each `pivot_pin`, then push the pin through the bushing into the arm, from the outside. It clicks. The thick washer with the short spigot goes on `04b`, spigot first, so it keeps the bushing in. The thin one goes on `04c`. The washers take the pull of the arm on the tower wall, so the bushing cannot be pulled through.

   ![A pivot_pin with its washer 21 goes through the bushing of each tower into the arm, from the outside](images/xl_manual/6-3.png)
4. Swing the arm to 15, 30, 45 or 60° on the dial and slide a `lock_pin` through **each** tower into the arm. Use both, so the arm does not twist.

   ![The arm is swung up and a lock_pin goes through each tower. The holes in tower 04b are 15, 30, 45 and 60 degrees, from the bottom up](images/xl_manual/6-4.png)

Hold the arm whenever you pull the lock pins. Nothing else holds it up.

## 7. Fit the phone

1. Lay the phone in the cradle, camera facing the platter. It fits a cased iPhone 17 Pro Max (168 × 83 × 13 mm).

   ![The phone goes into the cradle 06 with its camera facing the platter](images/xl_manual/7-1.png)
2. Slide the four clips `19` over the cradle edge into their grooves: two in the middle, two at the end away from the camera. The phone cannot fall out once they are on.

   ![Four clips 19 slide over the cradle edges, two from above and two from below, clear of the camera](images/xl_manual/7-2.png)
3. Aim the camera if it does not look at the middle of the platter. The phone turns up to 4° up, down, left or right, and you can do this from behind with the phone in place. **The camera turns towards the knobs you tighten.**

   ![Seen from behind. Left: tightening the two upper knobs turns the camera up. Right: tightening the two knobs on one side turns the camera to that side](images/xl_manual/7-3.png)

   - Loosen the two knobs on the opposite side a little first, then tighten the two on the side you want.
   - A quarter turn is about 1° up or down, and about 2° sideways.
   - To finish, tighten all four firmly by hand. No pliers: the threads are plastic. The phone should not move when you push on its corners.
   - Aim before a scan, not during one. Check the knobs again after a day, because plastic settles a little.

## Cables (only when you add electronics)

The clips and saddles of `20` hold one cable bundle, up to 9 mm thick, on the `04b` side. Push each cable into a clip through its open mouth.

1. Run the cables from the electronics pod round the pedestal on the desk, then along the top of the `04b` side rails, held by the 4 saddles. Keep them flat on the rail near the centre: the platter's gear is only 10 mm above it.
2. Lead them over the foot of `04b`, between the bolts, and out through the window, held by the clip on the window edge.
3. Take the motor and switch cables from there. Run the rest up the outside of the tower and over the top of the arch, through the clip there.
4. From the arch, leave a loose loop of about 100 mm to the first clip on the top edge of the arm. Swing the arm from 15 to 60° and check that the loop never pulls tight and does not drop between the arm and the tower.
5. Clip the cables along the top edge of the arm and under the crossbar to the light ring and the phone.

![Cable clips: saddles on the rails under the platter, a clip in the window and one over the arch of tower 04b, then clips along the top edge of the arm and under the crossbar](images/xl_manual/cables.png)

## Optional: a spring that helps hold the arm

A steel spring on the `04c` side, the side without a motor, carries about a sixth to a third of the arm's weight. The arm swings up more easily and pulls less on the lock pins, or on the motor if you add one. The spring clears the arm and the tower over the whole swing.

Use **one** spring, on this side only. Two can lift the arm by themselves when the phone is out.

| Part | Amount | Notes |
| :--- | :---: | :--- |
| Extension spring, 3/8 in wide, 3-3/8 in long, 0.041 in wire, open loops | 1 | Prime-Line SP 9670, sold by hardware stores in a pack of 2 |
| M4 × 30 socket head | 2 | one in the tower, one in the arm |
| M4 nylon lock nut | 4 | two per bolt |
| M4 washer, 12 mm wide | 6 | three per bolt. The spring slips over a bare nut, so do not leave out the one at the tip |

Another spring works if it is about 85 mm long over its loops, pulls about 0.3 N more for every millimetre of stretch, and may be stretched by at least 60 mm. A weaker one is fine. A stronger one is not.

![Left: the 4.3 mm hole in tower 04c is 35 mm up and 20 mm back from the centre of the pivot, on the side away from the lock holes. Right: the spring runs between the arm and the tower, from the bolt in the arm to the bolt in the tower](images/xl_manual/spring.png)

- **Tower:** use the 4.3 mm hole above the pivot of `04c`. If your tower was printed without it, drill it: from the centre of the pivot, 35 mm straight up and 20 mm to the side **away** from the four lock holes. Measure well, because a hole higher up or closer to the lock holes makes the spring too strong or lets it rub. Push a bolt with a washer in from the outside. Fix it with a washer and nut on the inside.
- **Arm:** at the joint of `05a2` and `05b`, take out the upper pin nearest the pivot. Push the other bolt through that hole from the inside, with its head towards the platter. Fix it with a washer and nut on the tower side.
- **Spring:** lock the arm at 60° with both pins, where the spring pulls least. Hook the spring on the tower bolt, then on the arm bolt. Put a washer and nut on the tip of each bolt, so the spring cannot slip off.
- **Check, with the phone out:** hold the arm, take out both lock pins and lower it slowly from 60° to 15°. It must still want to sink at every angle. If it rises or floats, take the spring off.

A stretched spring can snap back. Wear safety glasses when you hook it on, and keep your face away from it. Take it off before you take the arm or its pivots apart. Rubber bands work for a test, but they go brittle and break.

## Use it

![The finished scanner with a phone in the cradle and the arm locked at 45 degrees. The platter is turned by hand](images/xl_manual/finished.png)

- Put a calibration mat on the platter, with your part in the middle.
- Lock the arm at one angle, turn the platter one full turn, then move to the next angle.
- Keep parts under 2 kg. In the strength simulation that load at the edge of the scan area bends the platter by 0.8 mm.
- Do not lean on the rim.

## If you built an earlier XL

You do not have to print anything again. The arm parts and the crossbar are the same as before. Put bolts in the joints that do not feel secure, as in the table near the top, with two differences:

- Tilt pivots: use M8 × 60 bolts, and a wide washer (M8 × 30 mm or larger) under each head so the bushing cannot pull through the tower.
- The spring for the arm needs one hole drilled in tower `04c`.

Some parts are better now, if you want to print them:

- Print `04b` again before you add a motor, because the old one does not fit the gearbox. For a manual rig it is the same.
- The pivot washers `21` and the longer pivot pins in `18` keep the bushing from pulling through the tower.
- The clips `20` hold cables.
- The cradle `06`, the plate `22` and the set `23` let you aim the phone. They go on the same four holes of `05g`, with the same 4 `m4_14` pins. If you have the light ring `11`, print that again too: the old one is too short.

## Add motors later

The frame, platter, arm and rollers stay. Print the **Upgrade, XL** kit: it has only the extra parts, and its guide starts from this finished turntable. Keep your spare pins for it.

To take a snap pin out, squeeze its split tip with pliers and push it back. Cut the tip off if you cannot reach it properly, and use a spare.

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
.venv/bin/python cad/build_print_plates.py --variant xl_manual_zero_hw --bed 325x320 --out /tmp/xl_manual_zero_hw
```
