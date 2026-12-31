# OrbitScan AutoRig XL (450 mm Large-Part Edition) — BOM, STL Table & Dual-Stepper Wiring

> [!WARNING]
> **Hardware Status — Physically Built & Bench-Tested (Minus Optional 4-LED Ring):** The **AutoRig XL (motorized dual-stepper build, minus the optional 4-LED photometric stereo ring)** has been **physically built & bench-tested** on real hardware as an early prototype — v2 refinements for anti-tip stability, arm keyway engagement, center-hub markings, and direct-drive turntable are in progress. The **optional 4-LED photometric stereo ring** is **not yet physically bench-tested.** Always verify all voltages and TMC2209 `Vref` settings with a multimeter before powering on, and always run the `-2°` elevation direction probe with **no phone mounted** before first homing.

> **Hardware License:** CERN Open Hardware Licence Version 2 — Strongly Reciprocal (`CERN-OHL-S v2`) · **Firmware:** ESP32 AutoRig `v0.2.0` (`elev_mode = "stepper"`, `elevation_gear_ratio = 20.0` MG20)

**OrbitScan AutoRig XL** is the industrial-durability large-part edition of OrbitScan Studio — engineered to scan lightweight plastic parts up to **450 mm long** (motorcycle floorboards, fairings, automotive trim panels, drone frames, enclosures) using a **coaxial factory All-Metal Planetary-Geared NEMA 17 (STEPPERONLINE `17HS19-1684S-MG20`, 20:1, about 4.7–5.1 N·m at the driver setting below) + 2nd TMC2209 silent driver + `KW11-3Z` 15.0° home microswitch** (ZERO hobby servo, ZERO 3D-printed elevation gears, ZERO 6 V buck converter!). Every part is under 212 × 212 mm, so the kit prints without supports on any 220 × 220 mm or larger printer. The part list, plates and assembly steps are in the [print guide](../print_plates/xl_motorized/PRINT_GUIDE.md).

![OrbitScan AutoRig XL — Studio Front Render (Coaxial Planetary NEMA 17 Elevation)](autorig_xl_studio_front.png)
![OrbitScan AutoRig XL — Studio Rear Render (Keyed Ø8 mm D-Shaft Hub & 15° Home Switch)](autorig_xl_studio_rear.png)

> **Interactive 3D CAD Simulator:** Open [`autorig_xl_animation.html`](autorig_xl_animation.html) in any browser to inspect the Ø520 mm modular platter, the platter rollers, coaxial planetary NEMA 17, Ø8 mm shaft clamping hub, and `KW11-3Z` 15° home switch in real time!

---

## Key Mechanical & Durability Upgrades Over AutoRig Compact (202 mm)

| Engineering Feature | AutoRig Compact (202 mm) | **AutoRig XL (450 mm Large-Part Edition)** |
|---|---|---|
| **Clear Part Scan Zone** | `184 × 184 mm` (parts up to ~150 mm) | **`Ø450 mm`** (parts up to **450 mm** long!) |
| **Platter Architecture** | 1-piece `202 × 202 mm` square platter | **`Ø520 mm`** modular interlocking platter (`02a` hub and eight `02b` wedges joined by printed keys and pins) on **six printed rollers** at `R = 215 mm` |
| **Elevation Arm & Framing** | `R = 195 mm`, Portrait cradle | **`R = 415 mm`** 3-piece half-lap arms + **Landscape iPhone 17 Pro Max cradle that aims 4° up, down, left and right** (about `600 mm` HFOV on 1× wide lens — zero ultra-wide distortion!) |
| **Elevation Drive & Homing** | 1:1 direct-drive DS3225/DS3235 hobby servo (`GPIO 18`) | **Coaxial All-Metal Planetary NEMA 17 (STEPPERONLINE `17HS19-1684S-MG20`, 20:1)** + **2nd TMC2209** (`GPIO 18/22/13`) + **`Ø8.0 mm` shaft clamping hub w/ captive M4 steel nut** + **`KW11-3Z` 15.0° home microswitch** (`GPIO 14`) — ZERO hobby servo, ZERO printed elevation gears! |
| **Power Architecture** | 6 V servo rail (`XL4015` + `2200 µF` cap) + 5 V ESP32 buck | **ONE `12 V 5 A (60 W)` PSU** → two TMC2209s (`C2`/`C3` `100 µF 25 V` VMOT caps) + **ONE `5 V MP1584EN` buck** → ESP32! Eliminates the 6 V buck & 2200 µF surge cap! |
| **Electronics Pod & Start Button** | Mounted directly behind motor bay | Mounted outboard at `X = 268 mm` via `07b_xl_pod_extension_arm.stl` so the **Ø12 mm physical Start Scan button** stays 100% open outside the `Ø520 mm` platter! |
| **Kit size** | 28 pieces, 1202 g | 61 pieces, 3332 g |

---

## Complete Hardware & Electronics BOM (Reconciled Totals)

| Component | Standard Turntable (`28BYJ-48`) + Planetary XL Elevation | **Dual-TMC2209 Silent Pro (`1.8° NEMA 17` + Planetary `MG20` — Recommended!)** | Est. Cost (Std / Pro) |
|---|---|---|---|
| **3D Printed Parts** | 61 pieces, about **3332 g** with the parts for both turntable motors. Leave out `01c`, `03b` and `09` for this build. | Same kit. Leave out `03a` for this build. | about $58 |
| **Microcontroller** | **ESP32-WROOM-32 DevKitC** (USB-C; do **not** use WROVER — reserves GPIO 16/17!) | Same | $5.00 |
| **Physical Start Scan Button** | **1× Ø12 mm Panel-Mount Momentary Push Button** (NO SPST, e.g. PBS-33B w/ M12 locknut, mounts in `12_electronics_pod_lid.stl`) | Same | $1.50 |
| **Turntable Stepper + Driver** | `28BYJ-48 (5V)` + `ULN2003` (`03a` pinion) | **`1.8°` NEMA 17** (200 steps/rev, 5 mm D-shaft; repurposed **Ender 3 / Creality `42-34`** also works — verify crossed 6-pin JST-PH coils with multimeter!) + **BIGTREETECH `TMC2209` V1.3 / v1.2** (1/16 StealthChop2) + **`R1` `10 kΩ`** pull-up (`EN GPIO 23 → 3V3`) + **`C2` `100 µF 25 V`** across `VMOT`/`GND_M` | $3.00 / $14.50 |
| **Elevation Planetary NEMA 17 + TMC2209 #2 + Home Switch** | **STEPPERONLINE `17HS19-1684S-MG20`** (`L=48 mm`, 1.68 A) or **`17HS15-1584S-MG20`** (`L=39 mm`, 1.58 A) — 20:1 all-metal planetary NEMA 17, Ø8 mm shaft. Tower `04b` fits the **MG series only**: four M4 holes on a Ø35 mm circle and a Ø25 mm pilot. The 10:1 `MG10` bolts on too but has almost no reserve with this arm + **BIGTREETECH `TMC2209` V1.3 / v1.2 #2** (`STEP=18, DIR=22, EN=13`, **`PDN_UART → 3V3`**) + **`R2` `10 kΩ`** pull-up (`EN GPIO 13 → 3V3`) + **`C3` `100 µF 25 V`** across `VMOT`/`GND_M` + **`KW11-3Z` / `SS-5GL`** microswitch (`COM→GND, NO→GPIO 14`) + **`C4` `100 nF`** ceramic EMI filter cap (marked `104`, `GPIO 14 → GND`) | Same | $45.00 |
| **Power Supply (Simplified!)** | **ONE `12 V 5 A (60 W)`** DC adapter + **ONE `5.0 V 2 A MP1584EN`** buck (adjustable or fixed-5V — **always verify `5.00 V ± 0.10 V` with multimeter BEFORE connecting ESP32 `VIN`!**) + `C1` `470 µF 16 V` + **`DC-022`** panel-mount `5.5×2.1 mm` jack (`Ø11.6 mm` pod bore) + `20 AWG` power / `22–26 AWG` signal wire *(ZERO 6 V buck, ZERO 2200 µF servo cap!)* | Same (**`12 V 5 A (60 W)`** cleanly powers both TMC2209 steppers + 5 V ESP32 buck with generous thermal margin!) | $13.50 |
| **Bearings, rollers and phone clips** | None to buy. The glide ring `15`, bushings `16`, rollers and axles `04e`, and phone clips `19` are printed. Optional: 19 adhesive rubber feet, 10–12 mm. | Same | $0 |
| **Screws** (the frame, platter and arm use printed pins, no glue) | 4× M3×20 socket head (shroud `13` and plate `01b`), 2× M3×10 flat head + nut (28BYJ-48), 4× M4×12 socket head (gearbox to `04b`; **longer screws hit the bottom of the holes**), 4× M4×20 + nut (collar `14`), 2× M2×16 (microswitch, no nuts), 1× M4×30 + nut and 1× M4×12 set screw + nut (arm `05a`), 4× M4×20 + nut (pod arm `07b` and pod `07`), 4× M3×8 (lid `12`). Optional light ring `11`: 4× M4×60 + washer + nut. Optional, for a stiffer arm: steel M4 bolts in place of the printed pins at the arm laps, crossbar laps, arm tips and tower feet (list in the manual XL guide, "Optional bolts for a stiffer frame"). | Same, but 4× M3×16 flat head (NEMA 17 through `01b` and `01c`) in place of the 2× M3×10 + nut | about $5 |
| **Total** | **~$74** without filament | **~$85** without filament | |
| **+ Optional 1602A I²C Status LCD** | **QAPASS `1602A` `16×2` LCD w/ `PCF8574A` (`0x3F`) or `PCF8574` (`0x27`) I²C backpack** + **4-ch `BSS138` 3.3V↔5V bi-directional I²C level shifter** *(REQUIRED: backpack `4.7 kΩ` pull-ups go to `5V VCC`!)* | Same (auto-detected at boot on `GPIO 4` SDA / `GPIO 5` SCL; zero I²C overhead if absent) | +$5.50 |
| **+ Optional Color Screen with a Knob** | Not possible: the `ULN2003` uses its pins | Screen of a **Creality Ender 3 V2** with its cable + 5× `1 kΩ` ¼W resistors ([wiring](../../docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md#optional-color-screen-with-a-knob)) | +$40, or $0 from an old printer |

---

## Printed parts (`cad/autorig_xl/stl/`)

Filament: 2920 g for the manual kit, 3332 g for the motorized kit. To rebuild the files and check them against your printer:

```bash
.venv/bin/python cad/autorig_xl/generate_autorig_xl.py --printer bambu_h2d_h2c
```

| STL | Print | Size (mm) | Filament | What it is |
| :--- | :---: | :---: | :---: | :--- |
| [`00_xl_fit_test.stl`](stl/00_xl_fit_test.stl) | 1× | 117 × 106 × 24 | 40 g | Fit test. Print this first (both kits) |
| [`01_pedestal_base.stl`](stl/01_pedestal_base.stl) | 1× | 210 × 204 × 39 | 244 g | Centre base with motor bay (both kits) |
| [`01b_stepper_bridge_plate.stl`](stl/01b_stepper_bridge_plate.stl) | 1× | 55 × 60 × 3 | 9 g | Turntable motor plate (motor only) |
| [`01c_nema17_drop_spacer.stl`](stl/01c_nema17_drop_spacer.stl) | 1× | 42 × 42 × 10 | 9 g | Spacer under the motor plate (motor only; NEMA 17 motor only) |
| [`02a_xl_platter_hub_82t.stl`](stl/02a_xl_platter_hub_82t.stl) | 1× | 208 × 208 × 19 | 178 g | Platter hub with gear (both kits) |
| [`02b_xl_platter_rim_wedge_x8.stl`](stl/02b_xl_platter_rim_wedge_x8.stl) | 8× | 212 × 199 × 12 | 975 g | Platter wedge (both kits) |
| [`02c_xl_platter_center_cap.stl`](stl/02c_xl_platter_center_cap.stl) | 1× | 110 × 110 × 5 | 33 g | Platter centre cap (both kits) |
| [`02d_xl_platter_seam_key_x8.stl`](stl/02d_xl_platter_seam_key_x8.stl) | 8× | 22 × 60 × 7 | 54 g | Key that joins two wedges (both kits) |
| [`03a_pinion_16t_28byj48.stl`](stl/03a_pinion_16t_28byj48.stl) | 1× | 36 × 36 × 10 | 6 g | Motor gear (motor only; 28BYJ-48 motor only) |
| [`03b_pinion_16t_nema17.stl`](stl/03b_pinion_16t_nema17.stl) | 1× | 36 × 36 × 10 | 6 g | Motor gear (motor only; NEMA 17 motor only) |
| [`04a1_xl_rail_inner_x2.stl`](stl/04a1_xl_rail_inner_x2.stl) | 2× | 176 × 124 × 18 | 149 g | Inner rail (both kits) |
| [`04a2_xl_rail_outer_x2.stl`](stl/04a2_xl_rail_outer_x2.stl) | 2× | 104 × 154 × 37 | 184 g | Outer rail with roller fork (both kits) |
| [`04b_xl_tower_stepper_pg.stl`](stl/04b_xl_tower_stepper_pg.stl) | 1× | 114 × 174 × 44 | 103 g | Tower for the tilt motor (both kits) |
| [`04c_xl_tower_idler.stl`](stl/04c_xl_tower_idler.stl) | 1× | 114 × 174 × 48 | 110 g | Tower with angle dial (both kits) |
| [`04d_xl_perimeter_roller_pod_left_x2.stl`](stl/04d_xl_perimeter_roller_pod_left_x2.stl) | 2× | 171 × 40 × 37 | 101 g | Roller pod, left-handed (both kits) |
| [`04d_xl_perimeter_roller_pod_right_x2.stl`](stl/04d_xl_perimeter_roller_pod_right_x2.stl) | 2× | 171 × 40 × 37 | 101 g | Roller pod, right-handed (both kits) |
| [`04e_xl_roller_set.stl`](stl/04e_xl_roller_set.stl) | 1× | 149 × 106 × 9 | 53 g | 18 rollers in three sizes and 7 axles (both kits) |
| [`05a2_xl_arm_hub_idler.stl`](stl/05a2_xl_arm_hub_idler.stl) | 1× | 185 × 46 × 37 | 46 g | Arm hub, dial side (both kits) |
| [`05a_xl_yoke_arm_inner.stl`](stl/05a_xl_yoke_arm_inner.stl) | 1× | 192 × 52 × 37 | 56 g | Arm hub, motor side (both kits) |
| [`05b_xl_arm_mid_x2.stl`](stl/05b_xl_arm_mid_x2.stl) | 2× | 194 × 34 × 10 | 60 g | Arm middle (both kits) |
| [`05c_xl_arm_tip_x2.stl`](stl/05c_xl_arm_tip_x2.stl) | 2× | 167 × 25 × 34 | 64 g | Arm tip (both kits) |
| [`05g_xl_crossbar_center.stl`](stl/05g_xl_crossbar_center.stl) | 1× | 210 × 54 × 10 | 40 g | Crossbar middle (both kits) |
| [`05h_xl_crossbar_end_x2.stl`](stl/05h_xl_crossbar_end_x2.stl) | 2× | 209 × 34 × 10 | 74 g | Crossbar end (both kits) |
| [`06_xl_iphone_cradle_landscape.stl`](stl/06_xl_iphone_cradle_landscape.stl) | 1× | 181 × 112 × 23 | 71 g | Phone cradle (both kits) |
| [`07_electronics_pod.stl`](stl/07_electronics_pod.stl) | 1× | 70 × 114 × 30 | 62 g | Electronics box (motor only) |
| [`07b_xl_pod_extension_arm.stl`](stl/07b_xl_pod_extension_arm.stl) | 1× | 133 × 52 × 22 | 53 g | Arm that holds the electronics box outside the platter (motor only) |
| [`09_nema17_riser_feet.stl`](stl/09_nema17_riser_feet.stl) | 1× | 122 × 97 × 39 | 122 g | Riser feet, one per foot ring (motor only; NEMA 17 motor only) |
| [`11_xl_optical_led_ring_mount.stl`](stl/11_xl_optical_led_ring_mount.stl) | 1× | 210 × 194 × 54 | 57 g | Light ring (motor only; optional light ring) |
| [`12_electronics_pod_lid.stl`](stl/12_electronics_pod_lid.stl) | 1× | 70 × 114 × 5 | 28 g | Electronics box lid (motor only) |
| [`13_pinion_gear_shroud.stl`](stl/13_pinion_gear_shroud.stl) | 1× | 54 × 60 × 12 | 16 g | Gear cover (motor only) |
| [`14_xl_nema17_rear_collar.stl`](stl/14_xl_nema17_rear_collar.stl) | 1× | 72 × 61 × 74 | 62 g | Vented box that supports the tail of the `MG17-G20` tilt motor (`L=48 mm` `17HS19` & `L=39 mm` `17HS15`), with wire channels and side slots for the nuts. Print in PETG: the motor gets warm (motor only) |
| [`15_zero_hw_glide_ring_r64.stl`](stl/15_zero_hw_glide_ring_r64.stl) | 1× | 134 × 134 × 6 | 12 g | Printed ring the platter turns on (both kits) |
| [`16_zero_hw_608_bushing_x2.stl`](stl/16_zero_hw_608_bushing_x2.stl) | 2× | 52 × 22 × 6 | 7 g | 2 printed bushings (both kits) |
| [`18_xl_fastener_kit.stl`](stl/18_xl_fastener_kit.stl) | 1× | 206 × 200 × 7 | 74 g | All printed pins, with spares (both kits) |
| [`19_phone_clips_x4.stl`](stl/19_phone_clips_x4.stl) | 1× | 50 × 61 × 14 | 12 g | 4 phone clips (both kits) |
| [`20_xl_cable_clip_set.stl`](stl/20_xl_cable_clip_set.stl) | 1× | 144 × 124 × 8 | 39 g | Cable clips for the arms, crossbar and towers, and 4 rail saddles (both kits) |
| [`21_xl_pivot_washers.stl`](stl/21_xl_pivot_washers.stl) | 1× | 75 × 35 × 10 | 9 g | Pivot washers, thick for `04b` and thin for `04c` (both kits) |
| [`22_xl_aim_plate.stl`](stl/22_xl_aim_plate.stl) | 1× | 59 × 95 × 16 | 17 g | Aiming plate between crossbar and phone cradle (both kits) |
| [`23_xl_aim_screw_set.stl`](stl/23_xl_aim_screw_set.stl) | 1× | 87 × 55 × 11 | 15 g | 4 studs and 4 knobs that aim and lock the cradle (both kits) |

---

## Dual-TMC2209 Wiring, `Vref` Calibration & ESP32 Firmware v0.2.0 Setup

> **Full Illustrated Schematics, Physical Bench Cards & Beginner Guides:**
> - **AutoRig XL Dual-Stepper Beginner Visual Guide:** [`docs/wiring/beginner_wiring_xl_dual_stepper.svg`](../../docs/wiring/beginner_wiring_xl_dual_stepper.svg) ([PNG](../../docs/wiring/beginner_wiring_xl_dual_stepper.png))
> - **AutoRig XL Dual-Stepper Engineering Schematic:** [`docs/wiring/schematic_xl_dual_stepper.svg`](../../docs/wiring/schematic_xl_dual_stepper.svg) ([PNG](../../docs/wiring/schematic_xl_dual_stepper.png))
> - **Physical Bench Reference Cards:** [ESP32 Pinout Map](../../docs/wiring/visual_esp32_pinout_map.png) · [TMC2209 V1.3/v1.2 `Vref` & Coils](../../docs/wiring/visual_tmc2209_vref_and_coils.png) · [Buck, Caps, `KW11-3Z` & `DC-022`](../../docs/wiring/visual_power_buck_and_switches.png) · [6-Step Safe Bring-Up](../../docs/wiring/visual_bench_bringup_steps.png)
> - **Interactive Pan/Zoom Viewer (10 Tabs) & Full Guide:** [`docs/wiring/wiring_viewer.html`](../../docs/wiring/wiring_viewer.html) & [**`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`**](../../docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md)

### AutoRig XL ESP32-WROOM-32 Pinout (Dual-Stepper Mode)

| Signal | ESP32 Pin | Connected Hardware & Safety Notes |
|---|---|---|
| **`+5.0V_LOGIC` Input** | `5V / VIN` | `MP1584EN` `OUT+` (`5.00 V ± 0.10 V` verified no-load first!) + `C1 470 µF 16 V` (`+`). **Never plug USB-C + VIN simultaneously!** |
| **`+3.3V_VIO` Logic Rail** | **`3V3`** | Both TMC2209 #1 & #2 `VIO` + `MS1` + `MS2` + `R1`/`R2` **+ TMC2209 #2 `PDN_UART`!** *(NEVER feed 5V to `VIO`!)* |
| **Common Star Ground** | `GND` | Wago 221-415 hub tying `DC-022 (−)`, `MP1584EN`, `C1−`, ESP32, TMC #1/#2 (`GND` & `GND_M`), `SW1`, `SW2` `COM`, `C4` |
| **Turntable `STEP` / `DIR` / `EN`** | `GPIO 26` / `25` / **`23`** | TMC2209 #1 (`VIO/MS1/MS2 → 3V3`, **`R1 10 kΩ`** pull-up `GPIO 23 → 3V3`, **`C2 100 µF 25 V`** on `VMOT–GND_M`) |
| **Elevation `STEP` / `DIR` / `EN`** | `GPIO 18` / **`22`** / **`13`** | TMC2209 #2 (`VIO/MS1/MS2/PDN_UART → 3V3`, **`R2 10 kΩ`** pull-up `GPIO 13 → 3V3`, **`C3 100 µF 25 V`** on `VMOT–GND_M`). Both `EN` pins are driven `HIGH` FIRST in `setup()`! |
| **Elevation `15.0°` Home Switch** | **`GPIO 14`** | `KW11-3Z` / `SS-5GL` wired **`COM → GND`**, **`NO → GPIO 14`** (`INPUT_PULLUP`, firmware 5 ms EMI debounce + **`C4 100 nF`** ceramic marked `104` across `GPIO 14 → GND`!) |
| **Physical Start Scan Button** | `GPIO 27` | Ø12 mm momentary push button → `GND` (`INPUT_PULLUP`; short `<1.2 s` start, long `≥1.5 s` abort, hold `≥2 s` at boot = SoftAP setup) |
| **4-LED Photometric Ring (Opt.)** | `GPIO 16, 17, 19, 21` | Via 4× 2N2222A / logic MOSFET drivers (defaults `0x00` OFF at boot) |
| **1602A `16×2` I²C LCD (Opt.)** | **`GPIO 4` (`SDA`) / `GPIO 5` (`SCL`)** | `PCF8574A` (`0x3F`) / `PCF8574` (`0x27`) auto-detected at boot; `VCC → +5.0V_LOGIC` (`MP1584EN`). **MUST use a `BSS138` 3.3V↔5V level shifter** (`LV=3V3, HV=5V`) because backpack `4.7 kΩ` (`472`) pull-ups tie to `5V VCC`! `GPIO 5` boot default is HIGH (matches I²C idle). |
| **Color Screen with a Knob (Opt.)** | `GPIO 33`, `32`, `27`, `4`, `5` | `DIN`, `DOUT`, `ENT`, `A`, `B`, each through `1 kΩ`. `A` and `B` take the place of the 1602A. [Wiring and menu](../../docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md#optional-color-screen-with-a-knob) |

### TMC2209 V1.3 / v1.2 `Vref` Calibration Procedure
0. Connect the **`PDN_UART`** pin (marked `PDN` or `UART`; pins 4 & 5 are factory-bridged on BIGTREETECH **V1.3**) of TMC2209 #2 to **`3V3`**, next to `VIO`. Left open, the driver cuts current whenever the motor stops, and the arm can drop while a photo is taken.
1. Verify **`MP1584EN`** output is **`5.00 V ± 0.10 V`** under no load (trim adjustable boards; confirm `5V` jumper on fixed boards), then power `12 V 5 A` and `3.3 V VIO` **with both steppers unplugged**.
2. Set a multimeter to DC Volts (`2 V` range): black probe on `GND`, red probe on the TMC2209 brass `Vref` trimpot screw (at the `EN`/`VM` end on BTT V1.3/v1.2).
3. For standard `0.11 Ω` sense-resistor TMC2209 (`I_rms ≈ Vref / 1.414 ≈ Vref × 0.71`):
   - **`17HS19-1684S-MG20`** (`L=48 mm`, `1.68 A` rated): set **`Vref = 1.35 V – 1.45 V`** (`I_rms ≈ 0.95 – 1.03 A`, ~60% rated → ~4.7–5.1 N·m at arm).
   - **`17HS15-1584S-MG20`** (`L=39 mm`, `1.58 A` rated): set **`Vref = 1.30 V – 1.35 V`** (`I_rms ≈ 0.92 – 0.96 A`, ~60% rated).
   Fit the aluminum heatsink on the driver (clear of pins & trimpot).
4. For **TMC2209 #1** (turntable NEMA 17), set **`Vref = 0.85 V – 1.00 V`** (`I_rms ≈ 0.60 – 0.71 A`), or **`0.80 V – 0.90 V`** for a repurposed **Ender 3 / Creality `42-34`** (`0.84–1.0 A`, always verify crossed 6-pin JST-PH coil pairs `1–4` & `3–6` in `Ω` mode!).
5. **Power OFF completely** (wait 5 s) before plugging in either 4-pin stepper motor cable (never hot-plug a stepper under 12 V!).

### Mechanical Indexing & First Power-On Safety Sequence
1. Fix the gearbox to the outside of `04b_xl_tower_stepper_pg.stl` with `4× M4×12 mm`, from the platter side. No bushing `16` goes in this tower: the gearbox carries its own shaft. Then fit `14_xl_nema17_rear_collar.stl` with `4× M4×20 mm` + washers & nuts (lay the motor wires back along the motor in one of the four channels and slide the collar over them; slide each washer and nut in from the side, where the slot stops the nut turning, and tighten the bolts from the platter side; fits both `L=48 mm` `17HS19-1684S-MG20` and `L=39 mm` `17HS15-1584S-MG20`), and screw in the `KW11-3Z` switch with `2× M2×16 mm` (they cut their own thread; `COM → GND`, `NO → GPIO 14`).
2. **Take out both printed tilt lock pins; they stay out whenever the motors have power.** Drop the **captive M4 hex nut** into `05a_xl_yoke_arm_inner.stl`, take the small steel **key out of the gearbox shaft** and slide `05a` onto the shaft so the **empty keyway faces the M4 set-screw bore**, and tighten the **M4 pinch-bolt clamp** and **M4×12 mm set-screw** firmly.
3. In the **`OrbitScan-Rig-Setup`** WPA2 SoftAP portal (`http://192.168.4.1`) or OrbitScan Studio's Connections modal, select **AutoRig XL** with **`MG20` 20:1**. The ratio must match your gearbox: with the wrong one the arm moves too far or not far enough, confirming hardware compatibility (`POST /config {"rig_profile": "xl_450", "elev_mode": "stepper", "elevation_gear_ratio": 20.0, "confirm_hardware": true}`).
4. **MANDATORY First-Home Direction Check (No Phone Mounted!):** Stepper coil-pair polarity is a 50/50 coin flip on first assembly, and a 5 N·m planetary motor driving upward instead of downward can snap printed yoke parts. **Before pressing Home:**
   - Remove your iPhone from the cradle and keep one hand near **Stop** (or the 12 V power plug).
   - Click **`Test -2° Probe`** inside the *Arm Home Required* banner (or send `POST /move {"arm_probe_deg": -2.0}` — strictly bounded to `±3°` at a gentle `3°/s`, does not mark the arm homed).
   - Verify the U-yoke tilts **DOWN toward the 15.0° `KW11-3Z` home microswitch**.
   - If the yoke tilts **UP** instead of DOWN: either **power OFF completely** and swap one stepper coil pair (`1A ↔ 1B`), **OR** toggle **`Invert Elevation Direction` (`elev_dir_invert: true`)** in Connections / SoftAP `/setup` (protected by `confirm_hardware: true`, persisted in NVS!), then repeat the `-2°` probe to confirm downward motion!
5. **Homing Safety Interlock:** On every power cycle or drive/direction config change, firmware sets `arm_homed = false` and **refuses `POST /move {"arm_deg": ...}` with HTTP `409 Conflict`** until you run **`Home`** (`POST /home`). The **first homing seek** after boot or config change runs gently at **`3°/s`** (60° safety timeout), backs off `3°`, fine-creeps to exact `15.0°`, sets software step limits `[15.0°, 65.0°]`, and parks at `20.0°`. On `POST /stop`, firmware keeps `PIN_ELEV_EN` energized so the 415 mm arm with iPhone 17 Pro Max never drops or back-drives!
6. Print the **3×3 Tiled `xl_450` ArUco Calibration Mat** (`GET /api/calibration-mat?preset=xl_450&paper=letter` or `a4` or `poster`) and align its outer ring to the `Ø492 mm` V-groove on your `Ø520 mm` platter! **Printed the two-color wedges instead?** Skip the paper mat. Those eight wedges carry their own markers (IDs `100–123`) and have to go in the right order: see step 5 of the [print guide](../print_plates/xl_motorized/PRINT_GUIDE.md).
