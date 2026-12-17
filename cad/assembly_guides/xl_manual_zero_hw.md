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
