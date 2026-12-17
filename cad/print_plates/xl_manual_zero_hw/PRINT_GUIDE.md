# Print and assembly guide: Manual Upgradable Lazy Susan, XL (520 mm)

- **Printer bed:** 220×220 mm Bed (220 × 220 mm)
- **Plates:** 21 · **Pieces:** 46 · **Filament:** about 2837 g ($51.07 at $18/kg)
- **Slicer settings:** 0.20 mm layers · 4 walls · 20% gyroid · no supports · PLA+ or PETG. Print plate 1 (fit test) first.

## Print

1. Open the plate files in Bambu Studio, OrcaSlicer, PrusaSlicer or Cura. The parts are already laid out and turned the right way up.
2. Choose your filament and the settings above. Leave supports off.
3. Print `plate_01.3mf` first and try the fits. Then print **every** other plate, 2 to 21. Each file is one plate, not the whole kit.

| Plate | Pieces | Filament | Height | Parts |
| :--- | :---: | :---: | :---: | :--- |
| `plate_01.3mf` | 1 | 32 g | 24 mm | `00_xl_fit_test.stl` |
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
| `plate_12.3mf` | 1 | 72 g | 7 mm | `18_xl_fastener_kit.stl` |
| `plate_13.3mf` | 4 | 128 g | 18 mm | `04a1_xl_rail_inner_x2.stl`, `05g_xl_crossbar_center.stl`, `02d_xl_platter_seam_key_x8.stl` ×2 |
| `plate_14.3mf` | 7 | 164 g | 37 mm | `04a1_xl_rail_inner_x2.stl`, `05a_xl_yoke_arm_inner.stl`, `02d_xl_platter_seam_key_x8.stl` ×5 |
| `plate_15.3mf` | 5 | 171 g | 37 mm | `06_xl_iphone_cradle_landscape.stl`, `05a2_xl_arm_hub_idler.stl`, `05h_xl_crossbar_end_x2.stl`, `02d_xl_platter_seam_key_x8.stl`, `16_zero_hw_608_bushing_x2.stl` |
| `plate_16.3mf` | 4 | 194 g | 44 mm | `04b_xl_tower_stepper_pg.stl`, `05h_xl_crossbar_end_x2.stl`, `04d_xl_perimeter_roller_pod_left_x2.stl`, `16_zero_hw_608_bushing_x2.stl` |
| `plate_17.3mf` | 4 | 243 g | 48 mm | `04c_xl_tower_idler.stl`, `04d_xl_perimeter_roller_pod_left_x2.stl`, `04d_xl_perimeter_roller_pod_right_x2.stl`, `05c_xl_arm_tip_x2.stl` |
| `plate_18.3mf` | 4 | 124 g | 37 mm | `15_zero_hw_glide_ring_r64.stl`, `04d_xl_perimeter_roller_pod_right_x2.stl`, `05b_xl_arm_mid_x2.stl`, `05c_xl_arm_tip_x2.stl` |
| `plate_19.3mf` | 3 | 214 g | 37 mm | `04a2_xl_rail_outer_x2.stl` ×2, `05b_xl_arm_mid_x2.stl` |
| `plate_20.3mf` | 2 | 65 g | 14 mm | `04e_xl_roller_set.stl`, `19_phone_clips_x4.stl` |
| `plate_21.3mf` | 1 | 33 g | 5 mm | `02c_xl_platter_center_cap.stl` |

## What to buy

Nothing. Every pin, roller and bearing is printed. You need a small pair of flat-nose pliers and, if the first layer flares out, a craft knife.

Optional: 16 stick-on rubber feet, 10 to 12 mm across, for the rings under the frame.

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

Change one setting, print the fit test again, and print the large parts only when all six work.

## 2. Build the frame (upside down)

Lay the parts upside down on a towel. Every pin here goes in from the underside.

1. Join an inner rail `04a1` to each side of the pedestal `01`: 4 `m4_14` pins per side.
2. Join an outer rail `04a2` to the end of each inner rail: 4 `m4_14` pins per side.
3. Fit the four roller pods `04d`, one at each corner, with its roller fork at the outer end and pointing down at the towel: 4 `m4_14` pins each. Two are left-handed and two are right-handed, so a pod only lines up in its own corners.
4. Fix a tower to the end of each side, with 4 `m4_23` pins each. With the frame the right way up and the pedestal's open motor bay facing away from you, `04b` (the one with the motor screw holes) is on the right and `04c` is on the left.
5. Stick on the rubber feet if you have them, then turn the frame the right way up.

## 3. Fit the bearings

1. Set the glide ring `15` in its groove on the pedestal.
2. Push one bushing `16` onto the centre spindle.
3. Take six rollers with **two notches** and clip them into the forks with their axles: one in each pod and one in each outer rail. Check that each one spins.

The roller plate has 18 rollers in three sizes, so you can match the height of your own print. One notch is 21.6 mm, two is 22.0 mm and three is 22.4 mm.

## 4. Build the platter in place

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

## 5. Build the arm on the table

1. Make the two side arms. `05a` (with the thick hub) and `05a2` are the pivot ends. To each, join a middle `05b` and then a tip `05c`, with 4 `lap_flush` pins per joint.
2. Make the crossbar: `05g` in the middle and a `05h` at each end, 4 `lap_flush` pins per joint.
3. Join the crossbar to the two arm tips with 2 `m4_23` pins per side.
4. Pin the phone cradle `06` to the middle of the crossbar with 4 `m4_14` pins. Use landscape.

## 6. Hang the arm

1. Push a bushing `16` into the round seat of each tower. At `04b` it goes in from the **outside**, at `04c` from the **platter side**.
2. Lift the arm between the towers, with `05a` at tower `04b`. Spread the arms by about half a millimetre so the hubs slip in.
3. Push a `pivot_pin` through each bushing into the arm, from the outside. It clicks. At `04b` the pin head also keeps the bushing in, at `04c` the arm does.
4. Swing the arm to 15, 30, 45 or 60° on the dial and slide a `lock_pin` through **each** tower into the arm. Use both, so the arm does not twist.

Hold the arm whenever you pull the lock pins. Nothing else holds it up.

## 7. Fit the phone

1. Lay the phone in the cradle, camera facing the platter. It fits a cased iPhone 17 Pro Max (168 × 83 × 13 mm).
2. Slide the four clips `19` over the cradle edge into their grooves. Keep them clear of the camera. The phone cannot fall out once they are on.

## Use it

- Put a calibration mat on the platter, with your part in the middle.
- Lock the arm at one angle, turn the platter one full turn, then move to the next angle.
- Keep parts under 2 kg. In the strength simulation that load at the edge of the scan area bends the platter by 0.8 mm.
- Do not lean on the rim.

## Add motors later

The frame, platter, arm and rollers stay. Print the **Upgrade, XL** kit: it has only the extra parts, and its guide starts from this finished turntable. Keep your spare pins for it.

To take a snap pin out, squeeze its split tip with pliers and push it back. Cut the tip off if you cannot reach it properly, and use a spare.

## Which pin goes where

Lengths run from end to end, head included.

| Pin | Length | Needed | Spare | Where |
| :--- | :---: | :---: | :---: | :--- |
| `deck_flush` | 12 mm | 52 | 6 | platter: 16 wedge to hub, 32 wedge to seam key, 4 centre cap |
| `lap_flush` | 13 mm | 24 | 4 | 16 arm laps (05a/05a2 to 05b to 05c), 8 crossbar laps (05g to 05h) |
| `m4_14` | 21 mm | 36 | 4 | 8 pedestal to inner rail, 8 inner to outer rail, 16 roller pods, 4 cradle |
| `m4_23` | 30 mm | 12 | 3 | 8 tower feet, 4 arm tips to crossbar |
| `center_pin` | 31 mm | 1 | 1 | platter hold-down, down through the centre cap, hub and spindle |
| `pivot_pin` | 54 mm | 2 | 1 | one through each tower bushing into the arm hub |
| `lock_pin` | 48 mm | 2 | 1 | tilt lock, one through each tower into the arm lug |

## Other printer sizes

OrbitScan Studio packs this kit for your printer under **Print Rig**. From the command line:

```bash
.venv/bin/python cad/build_print_plates.py --variant xl_manual_zero_hw --bed 325x320 --out /tmp/xl_manual_zero_hw
```
