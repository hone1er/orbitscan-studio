# OrbitScan AutoRig XL (450 mm Large-Part Edition) — BOM, STL Table & Dual-Stepper Wiring

> [!WARNING]
> **Hardware Status — Active Work in Progress (Not Yet Physically Bench-Tested):** All 29 XL STLs pass automated watertightness, independent disk-STL assembly/motion simulation (`19/19 PASS`), and `0.000 mm³` kinematic collision audits, firmware compiles cleanly with dual-stepper safety interlocks, and simulations pass — **however, the physical AutoRig XL hardware and electronics have not yet been physically assembled or bench-tested on real hardware.** Treat this build as an early open-hardware prototype: verify all voltages and TMC2209 `Vref` settings with a multimeter before powering on, and always run the `-2°` elevation direction probe with **no phone mounted** before first homing.

> **Hardware License:** CERN Open Hardware Licence Version 2 — Strongly Reciprocal (`CERN-OHL-S v2`) · **Firmware:** ESP32 AutoRig `v3.0.0` (`elev_mode = "stepper"`, `elevation_gear_ratio = 10.0` MG10)

**OrbitScan AutoRig XL** is the industrial-durability large-part edition of OrbitScan Studio — engineered to scan lightweight plastic parts up to **450 mm long** (motorcycle floorboards, fairings, automotive trim panels, drone frames, enclosures) using a **coaxial factory All-Metal Planetary-Geared NEMA 17 (STEPPERONLINE `17HS19-1684S-MG10` 10:1 — 5.0 N·m continuous / 10.0 N·m peak, or `PG14` 13.73:1) + 2nd TMC2209 silent driver + `KW11-3Z` 15.0° home microswitch** (ZERO hobby servo, ZERO 3D-printed elevation gears, ZERO 6 V buck converter!). Every single STL (**29 files**, including explicit Right & Left perimeter roller pods so you never need to mirror in your slicer!) fits **≤ 210.0 × 208.0 mm** so the entire machine prints **100% support-free on any standard 220 × 220 mm+ 3D printer** (Bambu Lab H2S/H2D/X1C/P1S/A1, Prusa MK4S/CORE One/XL, Creality Ender 3 V3/K1 Max/K2 Plus, Voron 2.4 350, Elegoo Neptune 4 Max, QIDI Plus4, Anycubic Kobra 3 Max)!

![OrbitScan AutoRig XL — Studio Front Render (Coaxial Planetary NEMA 17 Elevation)](autorig_xl_studio_front.png)
![OrbitScan AutoRig XL — Studio Rear Render (Keyed Ø8 mm D-Shaft Hub & 15° Home Switch)](autorig_xl_studio_rear.png)

> **Interactive 3D CAD Simulator:** Open [`autorig_xl_animation.html`](autorig_xl_animation.html) in any browser to inspect the Ø520 mm modular platter, 4× perimeter rollers, coaxial planetary NEMA 17, keyed Ø8 mm D-shaft clamping hub, and `KW11-3Z` 15° home switch in real time!

---

## Key Mechanical & Durability Upgrades Over AutoRig Compact (202 mm)

| Engineering Feature | AutoRig Compact (202 mm) | **AutoRig XL (450 mm Large-Part Edition)** |
|---|---|---|
| **Clear Part Scan Zone** | `184 × 184 mm` (parts up to ~150 mm) | **`Ø450 mm`** (parts up to **450 mm** long!) |
| **Platter Architecture** | 1-piece `202 × 202 mm` square platter | **`Ø520 mm`** modular interlocking platter (`02a` 82T hub + `8× 02b` 45° dovetail wedges) + **`4× 608ZZ` perimeter stabilizer rollers** at `R = 215 mm` (zero wobble!) |
| **Elevation Arm & Framing** | `R = 195 mm`, Portrait cradle | **`R = 415 mm`** 3-piece half-lap arms + **Rotatable Landscape/Portrait iPhone 17 Pro Max cradle** (`622 mm` HFOV on 1× wide lens — zero ultra-wide distortion!) |
| **Elevation Drive & Homing** | 1:1 direct-drive DS3225/DS3235 hobby servo (`GPIO 18`) | **Coaxial All-Metal Planetary NEMA 17 (STEPPERONLINE `17HS19-1684S-MG10` 10:1, `5.0 N·m` continuous / `10.0 N·m` peak; or `PG14` 13.73:1)** + **2nd TMC2209** (`GPIO 18/22/13`) + **coaxial `608ZZ` radial bearing** + **keyed `Ø8.0 mm` D-shaft clamping hub w/ captive M4 steel nut** + **`KW11-3Z` 15.0° home microswitch** (`GPIO 14`) — ZERO hobby servo, ZERO printed elevation gears! |
| **Power Architecture** | 6 V servo rail (`XL4015` + `2200 µF` cap) + 5 V ESP32 buck | **ONE `12 V 5 A (60 W)` PSU** → two TMC2209s (`C2`/`C3` `100 µF 25 V` VMOT caps) + **ONE `5 V MP1584EN` buck** → ESP32! Eliminates the 6 V buck & 2200 µF surge cap! |
| **Electronics Pod & Start Button** | Mounted directly behind motor bay | Mounted outboard at `X = 268 mm` via `07b_xl_pod_extension_arm.stl` so the **Ø12 mm physical Start Scan button** stays 100% open outside the `Ø520 mm` platter! |
| **Max STL Footprint** | `209.5 × 204.0 mm` (23 STLs, `974.3 g`) | **`210.0 × 208.0 mm`** (29 STLs, **`2,320.8 g`** Std / **`2,378.8 g`** Dual-TMC2209 Pro — fits all 220×220+ beds!) |

---

## Complete Hardware & Electronics BOM (Reconciled Totals)

| Component | Standard Turntable (`28BYJ-48`) + Planetary XL Elevation | **Dual-TMC2209 Silent Pro (`1.8° NEMA 17` + Planetary `MG10` — Recommended!)** | Est. Cost (Std / Pro) |
|---|---|---|---|
| **3D Printed Parts** | **2,320.8 g** Matte PLA (40 pieces across 26 STLs, 0% supports — ~2.3 spools) | + `01c` (6.8 g) + `03b` (3.8 g) + `09` 8× risers (47.3 g) = **2,378.8 g** (29 STLs) | $41.77 / $42.82 |
| **Microcontroller** | **ESP32-WROOM-32 DevKitC** (USB-C; do **not** use WROVER — reserves GPIO 16/17!) | Same | $5.00 |
| **Physical Start Scan Button** | **1× Ø12 mm Panel-Mount Momentary Push Button** (NO SPST, e.g. PBS-33B w/ M12 locknut, mounts in `12_electronics_pod_lid.stl`) | Same | $1.50 |
| **Turntable Stepper + Driver** | `28BYJ-48 (5V)` + `ULN2003` (`03a` pinion) | **`1.8°` NEMA 17** (200 steps/rev, 5 mm D-shaft) + **`TMC2209 #1`** (1/16 StealthChop2) + **`R1` `10 kΩ`** pull-up (`EN GPIO 23 → 3V3`) + **`C2` `100 µF 25 V`** across `VMOT`/`GND` | $3.00 / $14.50 |
| **Elevation Planetary NEMA 17 + TMC2209 #2 + Home Switch** | **STEPPERONLINE `17HS19-1684S-MG10`** (10:1 all-metal planetary NEMA 17, 1.68 A, Ø8 mm keyed shaft, **5.0 N·m continuous / 10.0 N·m peak**; or `PG14` 13.73:1) + **`TMC2209 #2`** (`STEP=18, DIR=22, EN=13`) + **`R2` `10 kΩ`** pull-up (`EN GPIO 13 → 3V3`) + **`C3` `100 µF 25 V`** across `VMOT`/`GND` + **`KW11-3Z` / `SS-5GL`** microswitch (`COM→GND, NO→GPIO 14`) + **`C4` `100 nF`** ceramic EMI filter cap (`GPIO 14 → GND`) | Same | $39.50 |
| **Power Supply (Simplified!)** | **ONE `12 V 5 A (60 W)`** DC adapter + **ONE `5.0 V 2 A MP1584EN`** buck (for ESP32 `VIN`) + `C1` `470 µF 16 V` + DC-022 jack (`Ø11.6 mm` panel mount) + 20/22/26 AWG wire *(ZERO 6 V buck, ZERO 2200 µF servo cap!)* | Same (**`12 V 5 A (60 W)`** cleanly powers both TMC2209 steppers + 5 V ESP32 buck with generous thermal margin!) | $13.50 |
| **Bearings, Rollers & Pads** | **`7× 608ZZ` bearings** (1× central platter hub, 2× coaxial gantry towers — `-Y` takes radial shaft load!, 4× perimeter stabilizer rollers), `16× 6 mm` Airsoft BBs, **`19×`** 10–12 mm silicone feet, `2×` silicone cradle bands | Same | $5.50 |
| **Fasteners & Adhesive** | `1× M8×60 mm` + locknut (`+Y` idler pivot), `4× M8×30 mm` + locknuts (608ZZ roller axles), `24× M4×25 mm` + locknuts (rails, vertical roller pod flanges, `05a` pinch clamp), `30× M4×30 mm` + locknuts (20 mm stacks: 3-piece arms & crossbar, cradle, `14_xl` rear collar), `1× M4×12 mm` socket set-screw + **1× captive M4 hex nut** (`05a` shaft lock — threads into steel nut, never strips PLA!), **`16× M4×6 mm` flat-head countersunk + recessed M4 nuts** (`02a`/`02b` 7.0 mm platter deck — 100% flush underside!), `12× M4×35 mm` + locknuts (towers & optical halo `11_xl`), **`4× M4×20 mm`** + nuts (12 mm stacks on `07b` pod extension arm), `4× M3×16 mm` (planetary NEMA 17 face bolts into `04b` inner counterbores), `4× M3×8 mm` (30 mm pod lid `12`), `4× M3×10 mm` flat-head countersunk (`01b` bridge plate), **`4× M3×20 mm`** socket-head (countersunk 4.2 mm deep inside pinion shroud `13`), **`2× M2×16 mm` + M2 nuts** (`KW11-3Z` switch — Ø2.0 mm holes!), medium CA glue / 5-min epoxy for wedge dovetail seams | + `4× M3×16 mm` flat-head countersunk (turntable NEMA 17 through `01b`+`01c`) + **`8× M4×65 mm`** + locknuts (8× `09` risers) | $12.50 / $14.10 |
| **Core AutoRig XL Total** | **~$122** *(~$80 excluding ~2.32 kg PLA)* | **~$136** *(~$94 excluding ~2.38 kg PLA)* | |

---

## Complete 29-STL Print Manifest (`cad/autorig_xl/stl/`)

Every STL is verified **watertight on binary reload**, **100% support-free (`< 80 mm²` overhang)**, **100% single-body / exact component count**, **`0.000 mm³` collision** (including virtual `42.3×42.3×88 mm` STEPPERONLINE MG10 planetary NEMA 17 + Ø8 mm shaft + coaxial 608ZZ + `KW11-3Z` 15° switch + Ø520 mm platter + 15°–65° U-yoke + cased Landscape Pro Max + USB-C plug), and **≤ 210.0 × 208.0 mm** (fits all 220 × 220 mm+ printers). Re-validate for your exact printer anytime via:
```bash
.venv/bin/python cad/autorig_xl/generate_autorig_xl.py --printer bambu_h2d_h2c
```

| # | STL File | Qty | Build | Footprint (mm) | Est. PLA | Role |
|---|---|---:|---|---|---:|---|
| 1 | [`01_pedestal_base.stl`](stl/01_pedestal_base.stl) | 1 | Both | 209.5 × 204.0 × 38.6 | 317.7 g | Shared central pedestal base & motor bay |
| 2 | [`01b_stepper_bridge_plate.stl`](stl/01b_stepper_bridge_plate.stl) | 1 | Both | 55.0 × 60.0 × 3.0 | 4.4 g | 3 mm turntable stepper bridge plate |
| 3 | [`01c_nema17_drop_spacer.stl`](stl/01c_nema17_drop_spacer.stl) | 1 | Pro | 42.0 × 42.0 × 10.0 | 6.8 g | Optional 10 mm turntable NEMA 17 drop spacer |
| 4 | [`02a_xl_platter_hub_82t.stl`](stl/02a_xl_platter_hub_82t.stl) | 1 | Both | 208.0 × 208.0 × 18.2 | 115.9 g | Ø208 mm 82T central geared hub w/ 16× M4 countersinks |
| 5 | [`02b_xl_platter_rim_wedge_x8.stl`](stl/02b_xl_platter_rim_wedge_x8.stl) | 8 | Both | 176.4 × 198.3 × 6.0 | 566.7 g | 8× interlocking 45° dovetail wedges → Ø520 mm platter |
| 6 | [`03a_pinion_16t_28byj48.stl`](stl/03a_pinion_16t_28byj48.stl) | 1 | Std | 35.6 × 35.6 × 10.0 | 3.9 g | 16T Mod 2.0 turntable pinion (28BYJ-48) |
| 7 | [`03b_pinion_16t_nema17.stl`](stl/03b_pinion_16t_nema17.stl) | 1 | Pro | 35.6 × 35.6 × 10.0 | 3.8 g | 16T Mod 2.0 turntable pinion (1.8° NEMA 17) |
| 8 | [`04a1_xl_rail_inner_x2.stl`](stl/04a1_xl_rail_inner_x2.stl) | 2 | Both | 66.0 × 140.4 × 18.0 | 128.0 g | Inner half-lap outrigger rails + roller pod mounts |
| 9 | [`04a2_xl_rail_outer_x2.stl`](stl/04a2_xl_rail_outer_x2.stl) | 2 | Both | 104.0 × 138.0 × 18.0 | 183.1 g | Outer half-lap outrigger rails (`Y = ±300 mm` inner tower face) |
| 10 | [`04b_xl_tower_stepper_pg.stl`](stl/04b_xl_tower_stepper_pg.stl) | 1 | Both | 104.0 × 156.8 × 44.0 | 82.5 g | `-Y` coaxial Planetary NEMA 17 tower (`31×31` M3 + Ø22.4 pilot + `608ZZ` seat + `KW11-3Z` 15° home pocket) |
| 11 | [`04c_xl_tower_idler.stl`](stl/04c_xl_tower_idler.stl) | 1 | Both | 104.0 × 152.8 × 48.0 | 91.4 g | `+Y` 608ZZ coaxial idler tower + 0°–60° elevation dial |
| 12 | [`04d_xl_perimeter_roller_pod_x4.stl`](stl/04d_xl_perimeter_roller_pod_x4.stl) | 2 | Both | 137.0 × 44.0 × 38.2 | 94.0 g | 2× Right-hand diagonal 608ZZ perimeter stabilizer roller pods (`Q1/Q3`, vertical M4 rail flanges) |
| 12b | [`04d_xl_perimeter_roller_pod_left_x2.stl`](stl/04d_xl_perimeter_roller_pod_left_x2.stl) | 2 | Both | 137.0 × 44.0 × 38.2 | 94.0 g | 2× Left-hand chiral 608ZZ perimeter stabilizer roller pods (`Q2/Q4`, zero slicer mirroring!) |
| 13 | [`05a_xl_yoke_arm_inner.stl`](stl/05a_xl_yoke_arm_inner.stl) | 1 | Both | 192.0 × 52.4 × 36.8 | 49.0 g | `-Y` 415 mm U-yoke drive hub (Ø8.18 mm clamp, M4 pinch-bolt, captive M4 steel nut set-screw & 15.0° home cam) |
| 14 | [`05a2_xl_arm_hub_idler.stl`](stl/05a2_xl_arm_hub_idler.stl) | 1 | Both | 185.0 × 46.0 × 10.0 | 30.1 g | `+Y` 415 mm U-yoke idler hub (M8 coaxial pivot on `+Y` 608ZZ) |
| 15 | [`05b_xl_arm_mid_x2.stl`](stl/05b_xl_arm_mid_x2.stl) | 2 | Both | 174.0 × 34.0 × 10.0 | 46.0 g | 415 mm U-yoke middle half-lap segment |
| 16 | [`05c_xl_arm_tip_x2.stl`](stl/05c_xl_arm_tip_x2.stl) | 2 | Both | 147.0 × 25.0 × 34.0 | 51.6 g | 415 mm U-yoke outer tip segment (prints on side edge for 3× L-bend strength) |
| 17 | [`05d2_xl_spacer_idler_26mm.stl`](stl/05d2_xl_spacer_idler_26mm.stl) | 1 | Both | 11.6 × 11.6 × 26.0 | 0.9 g | 26.0 mm `+Y` 608ZZ inner-race idler pivot spacer (zero shield rub!) |
| 18 | [`05g_xl_crossbar_center.stl`](stl/05g_xl_crossbar_center.stl) | 1 | Both | 181.9 × 54.0 × 10.0 | 32.0 g | Crossbar center w/ 34×34 mm rotatable cradle hub (`+0.25 mm` butt gap to `05h`) |
| 19 | [`05h_xl_crossbar_end_x2.stl`](stl/05h_xl_crossbar_end_x2.stl) | 2 | Both | 209.2 × 34.0 × 10.0 | 66.0 g | Crossbar half-lap end beams (`±98 mm` optical halo bosses, `15 mm` clear of `±83` lap bolts!) |
| 20 | [`06_xl_iphone_cradle_landscape.stl`](stl/06_xl_iphone_cradle_landscape.stl) | 1 | Both | 181.0 × 102.0 × 23.0 | 64.0 g | Rotatable Landscape/Portrait cased iPhone 17 Pro Max cradle (`171×86×15.5` pocket, dual 42 mm USB-C slots, recessed M4 heads) |
| 21 | [`07_electronics_pod.stl`](stl/07_electronics_pod.stl) | 1 | Both | 70.0 × 114.0 × 30.0 | 48.0 g | Outboard 30 mm-tall electronics enclosure (`X = 268 mm`, open-top DC-022 & USB-C cutouts) |
| 22 | [`07b_xl_pod_extension_arm.stl`](stl/07b_xl_pod_extension_arm.stl) | 1 | Both | 133.1 × 52.0 × 22.0 | 51.4 g | Wire-channel pod extension arm w/ open-top M4 nut pockets (clears Ø520 mm platter!) |
| 23 | [`08_ball_cage_6mm_x16.stl`](stl/08_ball_cage_6mm_x16.stl) | 1 | Both | 137.4 × 137.4 × 0.8 | 1.4 g | 1-piece continuous 16-ball central thrust separator cage |
| 24 | [`09_nema17_riser_feet_x6.stl`](stl/09_nema17_riser_feet_x6.stl) | 1 | Pro | 98.0 × 48.0 × 38.0 | 47.3 g | Optional 8× 38 mm turntable NEMA 17 riser feet (incl. 2 rear stability feet) |
| 25 | [`11_xl_optical_led_ring_mount.stl`](stl/11_xl_optical_led_ring_mount.stl) | 1 | Both | 210.0 × 182.0 × 44.0 | 55.0 g | Wide-stance coaxial 4-LED halo (`r_in=78 mm`, bosses `±98 mm`, 38 mm standoffs — zero camera vignetting!) |
| 26 | [`12_electronics_pod_lid.stl`](stl/12_electronics_pod_lid.stl) | 1 | Both | 70.0 × 114.0 × 4.6 | 16.8 g | Louvered pod lid w/ Ø12.2 mm Start Scan button bezel |
| 27 | [`13_pinion_gear_shroud.stl`](stl/13_pinion_gear_shroud.stl) | 1 | Both | 54.0 × 60.0 × 12.4 | 10.4 g | Curved turntable pinion safety cowling (4.2 mm deep M3×20 counterbores, zero platter contact!) |
| 28 | [`14_xl_nema17_rear_collar.stl`](stl/14_xl_nema17_rear_collar.stl) | 1 | Both | 72.0 × 52.4 × 38.0 | 13.9 g | Bolted ventilated rear support cradle & trim collar for Planetary NEMA 17 (`4× M4×30`) |

---

## Dual-TMC2209 Wiring, `Vref` Calibration & ESP32 Firmware v3.0.0 Setup

> **Full Illustrated Schematics & Beginner Guides:**
> - **AutoRig XL Dual-Stepper Engineering Schematic:** [`docs/wiring/schematic_xl_dual_stepper.svg`](../../docs/wiring/schematic_xl_dual_stepper.svg) ([PNG](../../docs/wiring/schematic_xl_dual_stepper.png))
> - **AutoRig XL Dual-Stepper Beginner Visual Guide:** [`docs/wiring/beginner_wiring_xl_dual_stepper.svg`](../../docs/wiring/beginner_wiring_xl_dual_stepper.svg) ([PNG](../../docs/wiring/beginner_wiring_xl_dual_stepper.png))
> - **Interactive Pan/Zoom Viewer & Full Guide:** [`docs/wiring/wiring_viewer.html`](../../docs/wiring/wiring_viewer.html) & [**`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`**](../../docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md)

### AutoRig XL ESP32-WROOM-32 Pinout (Dual-Stepper Mode)

| Signal | ESP32 GPIO | Connected Hardware & Safety Notes |
|---|---|---|
| **Turntable `STEP` / `DIR` / `EN`** | `GPIO 26` / `25` / **`23`** | TMC2209 #1 (`VIO/MS1/MS2 → 3V3`, **`R1 10 kΩ`** pull-up `GPIO 23 → 3V3`, **`C2 100 µF 25 V`** on `VMOT–GND`) |
| **Elevation `STEP` / `DIR` / `EN`** | `GPIO 18` / **`22`** / **`13`** | TMC2209 #2 (`VIO/MS1/MS2 → 3V3`, **`R2 10 kΩ`** pull-up `GPIO 13 → 3V3`, **`C3 100 µF 25 V`** on `VMOT–GND`). Both `EN` pins are driven `HIGH` FIRST in `setup()`! |
| **Elevation `15.0°` Home Switch** | **`GPIO 14`** | `KW11-3Z` / `SS-5GL` wired **`COM → GND`**, **`NO → GPIO 14`** (`INPUT_PULLUP`, firmware 5 ms EMI debounce + **`C4 100 nF`** ceramic capacitor `GPIO 14 → GND`!) |
| **Physical Start Scan Button** | `GPIO 27` | Ø12 mm momentary push button → `GND` (`INPUT_PULLUP`; short `<1.2 s` start, long `≥1.5 s` abort, hold `≥2 s` at boot = SoftAP setup) |
| **4-LED Photometric Ring (Opt.)** | `GPIO 16, 17, 19, 21` | Via 4× 2N2222A / logic MOSFET drivers (defaults `0x00` OFF at boot) |

### TMC2209 #2 (`17HS19-1684S-PG10`) `Vref` Calibration Procedure
1. Power the `12 V 5 A` rail and `3.3 V VIO` **with the planetary NEMA 17 unplugged**.
2. Set a multimeter to DC Volts (`2 V` range): black probe on `GND`, red probe on the TMC2209 #2 `Vref` trimpot screw.
3. For a standard `0.11 Ω` sense-resistor TMC2209 (`I_rms ≈ Vref / 1.414`) driving a **`1.68 A`-rated `17HS19-1684S-PG10` / `PG14`**, set **`Vref = 1.20 V – 1.40 V`** (`I_rms ≈ 0.85 – 1.00 A`, ~55% of rated current — delivers **2.5–3.0+ N·m** continuous holding & lifting torque while keeping the driver and motor cool!).
4. For **TMC2209 #1** (turntable NEMA 17), set **`Vref = 0.85 V – 1.00 V`** (`I_rms ≈ 0.60 – 0.70 A`).
5. **Power OFF completely** before plugging in either 4-pin stepper motor cable (never hot-plug a stepper under 12 V!).

### Mechanical Indexing & First Power-On Safety Sequence
1. Seat the **`608ZZ`** radial bearing into `04b_xl_tower_stepper_pg.stl`, bolt the planetary NEMA 17 (`4× M3×16 mm` into inner counterbores) + `14_xl_nema17_rear_collar.stl` (`4× M4×30 mm`), and mount the `KW11-3Z` switch (`2× M2×16 mm` + M2 nuts, `COM → GND`, `NO → GPIO 14`).
2. Drop the **captive M4 hex nut** into `05a_xl_yoke_arm_inner.stl`, slide `05a` onto the hardened Ø8.0 mm planetary shaft so the **key/D-flat aligns with the top `+Z` M4 set-screw bore**, and tighten the **M4 pinch-bolt clamp** and **M4×12 mm set-screw** firmly.
3. In the **`OrbitScan-Rig-Setup`** WPA2 SoftAP portal (`http://192.168.4.1`) or OrbitScan Studio's Connections modal, select **`AutoRig XL (Planetary NEMA 17 · PG10 10:1)`** (or `PG5 5.18:1` / `PG14 13.73:1` / `PG19 19.2:1`), confirming hardware compatibility (`POST /config {"rig_profile": "xl_450", "elev_mode": "stepper", "elevation_gear_ratio": 10.0, "confirm_hardware": true}`).
4. **MANDATORY First-Home Direction Check (No Phone Mounted!):** Stepper coil-pair polarity is a 50/50 coin flip on first assembly, and a 3+ N·m planetary motor driving upward instead of downward can snap printed yoke parts. **Before pressing Home:**
   - Remove your iPhone from the cradle and keep one hand near **Stop** (or the 12 V power plug).
   - Click **`Test -2° Probe`** inside the *Arm Home Required* banner (or send `POST /move {"arm_probe_deg": -2.0}` — strictly bounded to `±3°` at a gentle `3°/s`, does not mark the arm homed).
   - Verify the U-yoke tilts **DOWN toward the 15.0° `KW11-3Z` home microswitch**.
   - If the yoke tilts **UP** instead of DOWN: either **power OFF completely** and swap one stepper coil pair (`1A ↔ 1B`), **OR** toggle **`Invert Elevation Direction` (`elev_dir_invert: true`)** in Connections / SoftAP `/setup` (protected by `confirm_hardware: true`, persisted in NVS!), then repeat the `-2°` probe to confirm downward motion!
5. **Homing Safety Interlock:** On every power cycle or drive/direction config change, firmware sets `arm_homed = false` and **refuses `POST /move {"arm_deg": ...}` with HTTP `409 Conflict`** until you run **`Home`** (`POST /home`). The **first homing seek** after boot or config change runs gently at **`3°/s`** (60° safety timeout), backs off `3°`, fine-creeps to exact `15.0°`, sets software step limits `[15.0°, 65.0°]`, and parks at `20.0°`. On `POST /stop`, firmware keeps `PIN_ELEV_EN` energized so the 415 mm arm with iPhone 17 Pro Max never drops or back-drives!
6. Print the **3×3 Tiled `xl_450` ArUco Calibration Mat** (`GET /api/calibration-mat?preset=xl_450&paper=letter` or `a4` or `poster`) and align its outer ring to the `Ø492 mm` V-groove on your `Ø520 mm` platter!
