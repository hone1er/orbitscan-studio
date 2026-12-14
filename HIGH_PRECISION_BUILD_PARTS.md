# OrbitScan Studio — Full High-Precision Build Parts List (Master BOM)

> [!WARNING]
> **Hardware Status — Active Work in Progress (Not Yet Physically Bench-Tested):** All AutoRig Compact and AutoRig XL CAD STLs are watertight and collision-verified (`0.000 mm³`), ESP32 firmware compiles cleanly with safety interlocks, and kinematic simulations pass — **however, the physical motorized rigs and electronics have not yet been physically assembled or bench-tested on real hardware.** Treat the motorized builds as early open-hardware prototypes: verify all buck voltages and TMC2209 `Vref` values with a multimeter before connecting components, and always run initial homing/direction checks without a phone mounted.

Complete itemized shopping list, 3D-printed STL manifest, wiring diagram, and optical kit required to build the **Single-iPhone Automated Multi-Angle Plastic-Part Scanning Station** paired with OrbitScan Studio's full software stack (Focus Stacking, Lens Calibration, Cross-Polarized Optics, 4-LED Photometric Stereo, 1-Phone 2-Pass Top+Bottom Flip ICP Stitching, Physical Start-Scan Button, and Scan-to-Print CAD Cleanup).

> **Hardware License:** All 3D-printable CAD models, STL files, CAD generator scripts, calibration mats, and wiring schematics in this guide are open hardware licensed under **CERN-OHL-S v2.0** — see [HARDWARE_LICENSE](HARDWARE_LICENSE).

---

## Quick Cost Summary (Reconciled with `BOM_AND_WIRING.md` & `README.md`)

OrbitScan offers two open-hardware rigs that share the **same ESP32-WROOM-32 electronics pod, Ø12 mm Start-Scan push button, stepper drive, and wiring schematics**:

| Build Tier | Core Motorized Rig *(incl. PLA)* | Optional Optics & Studio Prep Kit *(Sections 3–5)* | Complete High-Precision Station *(incl. PLA)* |
|---|---:|---:|---:|
| **AutoRig XL (450 mm) — Dual-TMC2209 Silent Pro** *(1.8° NEMA 17 + PG10 Planetary NEMA 17 + 12 V 5 A PSU · Recommended for XL)* | **~$134** *(~$94 excl. 2.24 kg PLA)* | **~$60** *(~$48 if you own calipers)* | **~$194** *(~$154 excl. PLA)* |
| **AutoRig XL (450 mm) — Standard Turntable + Planetary** *(28BYJ-48 + PG10 Planetary NEMA 17)* | **~$120** *(~$80 excl. 2.19 kg PLA)* | **~$60** *(~$48 if you own calipers)* | **~$180** *(~$140 excl. PLA)* |
| **AutoRig Compact (202 mm) — Standard** *(28BYJ-48 + ULN2003 + 1:1 DS3235/DS3225)* | **~$63** *(~$46 excl. 0.96 kg PLA)* | **~$60** *(~$48 if you own calipers)* | **~$123** *(~$106 excl. PLA)* |
| **AutoRig Compact (202 mm) — Silent Pro** *(1.8° NEMA 17 + TMC2209 + 1:1 DS3235/DS3225)* | **~$80** *(~$62 excl. 1.01 kg PLA)* | **~$60** *(~$48 if you own calipers)* | **~$140** *(~$122 excl. PLA)* |

### 1-Click Ready-to-Print `.3mf` Plate Bundles ([`cad/print_plates/`](cad/print_plates/README.md))

Instead of importing individual STLs and duplicating `×2`/`×4`/`×8` parts by hand, open the pre-packed **`.3mf` plates** below in **Bambu Studio, OrcaSlicer, PrusaSlicer, or Cura** (every part is pre-filtered to its exact version, duplicated, dropped flat on `Z=0`, spaced with zero collisions, and requires **0 supports**):

| Version | Universal `220×220` Plates | `256×256` (P1S/X1C/A1) | `325×320` (H2D/H2C) | Pieces | Ready-to-Print Folder |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **★ AutoRig Compact — $0 HW Manual Test Unit (w/ Locking Phone Arm · Upgradeable!)** | `7` | `5` | `3` | `17` | [`cad/print_plates/compact_manual_zero_hw/`](cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) |
| **Manual Lazy Susan ($0 Hardware · Pocket Turntable Only)** | `3` | `3` | `2` | `5` | [`cad/print_plates/lazy_susan_zero_hw/`](cad/print_plates/lazy_susan_zero_hw/PRINT_GUIDE.md) |
| **Manual Lazy Susan (608ZZ Bearing · Pocket Turntable Only)** | `3` | `3` | `2` | `4` | [`cad/print_plates/lazy_susan_bearing/`](cad/print_plates/lazy_susan_bearing/PRINT_GUIDE.md) |
| **AutoRig Compact — Standard** | `7` | `6` | `4` | `21` | [`cad/print_plates/compact_standard/`](cad/print_plates/compact_standard/PRINT_GUIDE.md) |
| **AutoRig Compact — Silent Pro** | `7` | `6` | `4` | `23` | [`cad/print_plates/compact_silent_pro/`](cad/print_plates/compact_silent_pro/PRINT_GUIDE.md) |
| **AutoRig XL — Standard Turntable** | `18` | `14` | `11` | `40` | [`cad/print_plates/xl_standard/`](cad/print_plates/xl_standard/PRINT_GUIDE.md) |
| **AutoRig XL — Dual-Stepper Pro** | `18` | `14` | `11` | `42` | [`cad/print_plates/xl_dual_stepper/`](cad/print_plates/xl_dual_stepper/PRINT_GUIDE.md) |

> **Auto-pack for YOUR exact printer bed:** Open OrbitScan Studio → **Connections → Target 3D Printer → 1-Click Print-Ready `.3mf` Kits → Download Kit (.zip)** (bundles your custom-packed `.3mf` plates + exact variant STLs + `PRINT_GUIDE.md` + calibration mat PDFs), or run `.venv/bin/python cad/build_print_plates.py --variant <id> --bed <WxD>`.

---

## 0. AutoRig XL (450 mm Large-Part Edition) — Dual-Stepper Planetary NEMA 17 Summary

Scanning large lightweight plastic parts up to **450 mm long** (motorcycle floorboards, fairings, trim panels, housings)? Build **AutoRig XL** — every single part prints **100% support-free** on any standard **220 × 220 mm+** 3D printer (Bambu Lab, Prusa, Creality, Voron, Elegoo, QIDI, Anycubic):

- **28 Modular Watertight STLs** (`40` printed pieces Standard, max footprint **`209.5 × 208.0 × 48.0 mm`**, `0.000 mm³` collisions): live in [`cad/autorig_xl/stl/`](cad/autorig_xl/stl/) · full itemized XL STL, motor & fastener table in [**`cad/autorig_xl/BOM_AND_WIRING.md`**](cad/autorig_xl/BOM_AND_WIRING.md) · interactive 3D assembly viewer in [`cad/autorig_xl/autorig_xl_animation.html`](cad/autorig_xl/autorig_xl_animation.html).
- **CNC-Grade All-Metal Planetary Elevation Drive (Zero Servo, Zero Printed Elevation Gears!):** Coaxial **`17HS19-1684S-PG10`** (10:1) or **`PG14`** (14:1) all-metal planetary-geared NEMA 17 (`Ø8 mm` hardened steel D-shaft, **3.0+ N·m** continuous / 6.0 N·m peak) mounted directly on `04b_xl_tower_stepper_pg.stl` with a coaxial 608ZZ radial bearing + bolted rear cradle (`14_xl_nema17_rear_collar.stl`) and a heavy-duty keyed Ø8 mm D-shaft clamping hub (`05a_xl_yoke_arm_inner.stl`). Driven by a **2nd TMC2209** (`STEP = GPIO 18`, `DIR = GPIO 22`, `EN = GPIO 13` + `R2 10 kΩ` pull-up to `3V3`, `C3 100 µF 25 V` across `VMOT`/`GND`, `Vref ≈ 1.20–1.40 V` for 1.68 A PG10).
- **Simpler Single-PSU Wiring (No 6 V Buck, No 2200 µF Servo Cap!):** Runs cleanly on **ONE `12 V 5 A (60 W)` DC PSU** feeding both TMC2209 drivers (`C2` & `C3` `100 µF 25 V` VMOT caps) + **ONE `5 V MP1584EN` buck** (`C1 470 µF 16 V`) → ESP32-WROOM-32 `VIN`. See the dedicated XL Dual-Stepper diagrams: [**Beginner Guide (PNG)**](docs/wiring/beginner_wiring_xl_dual_stepper.png) · [**Engineering Schematic (PNG)**](docs/wiring/schematic_xl_dual_stepper.png) · [**Interactive Viewer**](docs/wiring/wiring_viewer.html).
- **`KW11-3Z` 15.0° Home Microswitch & First-Home Direction Check:** Snaps into the integral pocket on `04b_xl_tower_stepper_pg.stl` (`COM → GND`, `NO → GPIO 14` + **`C4 100 nF`** ceramic EMI filter cap `GPIO 14 → GND`). Firmware enforces mandatory homing (`HTTP 409` on unhomed stepper arm moves), `≥ 5 ms` switch debounce, 60° seek cap, holds `ELEV_EN` energized on `POST /stop` so the 415 mm arm never drops, and includes a pre-home **`Test -2° Probe`** (`arm_probe_deg`, `±3°` at `3°/s`) + software **`elev_dir_invert`** toggle (remove phone first and verify `-2°` tilts **DOWN** toward the 15° switch before first homing; first seek runs gently at `3°/s`)!
- **Ø520 mm Interlocking Platter + Zero-Wobble Rollers:** 1-piece Mod 2.0 82T center drive hub + **8× identical 45° dovetail rim wedges** supported underneath by **4× perimeter 608ZZ stabilizer roller pods** at `R = 215 mm`, paired with the rotatable **Landscape / Portrait iPhone cradle** (`622 mm` HFOV on 1× wide lens!).
- **3×3 Tiled Home-Printable `xl_450` ArUco Mat:** Print [`orbitscan_mat_xl_450_letter.pdf`](assets/calibration_mats/orbitscan_mat_xl_450_letter.pdf) (or `a4` / `poster` via Studio UI) — 9 overlap tiles with alignment crosshairs + Page 10 assembly map & `200 mm` caliper bar (`24×` 26 mm markers on a Ø484 mm ring).
- **XL Filament Totals:** **`2,193.2 g`** Standard Turntable PLA (~$39.48) · **`2,239.3 g`** Dual-TMC2209 Silent Pro PLA (~$40.31). *(Select **`AutoRig XL (Planetary NEMA 17 · 10:1)`** / `PG5` / `PG14` in the SoftAP setup form or Studio Connections modal with hardware confirmation!)*

> **Tip on Studio CMF Filament (AutoRig Compact):** Print the Compact chassis in **Matte Obsidian Charcoal / Matte Black PLA** (`01`, `04a`, `04b`, `04c`, `05c`, `06`, `07`), gimbal arms & beauty covers in **Satin Titanium / Space Gray PLA** (`05a`, `05b`, `12`, `13`, `14`), platter in **Matte White** (`02`), and subtle accents in **Teal** (`05d`, `10`, `11`) — or print everything in Matte Charcoal (**962.3 g** Standard — fits on a single 1 kg spool!) to eliminate stray reflections.

---

## 1. 3D-Printed Parts — Audit-Verified AutoRig v3.0 Studio Edition STLs

All **23 files** live in [`cad/motorized_rig/stl/`](cad/motorized_rig/stl/), fit a standard **220 × 220 mm** printer bed, print **100% support-free**, pass strict binary-STL reload watertightness, and are verified to **`0.000 mm³` collision** across `0°–360°` platter/pinion/shroud and `15°–65°` U-yoke + coaxial LED halo sweeps.

**Recommended Slicer Settings:** 0.20 mm layer height (0.16 mm for gears `02`, `03a`/`03b`), 4 perimeters (1.6 mm walls), 20–25% gyroid infill, 0% supports.

| # | STL File | Print Qty | Build | Footprint (mm) | Est. PLA | Purpose |
|---|---|---|---|---|---|---|
| 1 | [`01_pedestal_base.stl`](cad/motorized_rig/stl/01_pedestal_base.stl) | 1 | Both | 209.5 × 204.0 × 38.6 | 317.7 g | Studio pedestal base (shadow-line collar, rounded ears, 4× rubber-foot rings, 53.5 mm motor bay) |
| 2 | [`01b_stepper_bridge_plate.stl`](cad/motorized_rig/stl/01b_stepper_bridge_plate.stl) | 1 | Both | 55.0 × 60.0 × 3.0 | 4.4 g | Universal rounded bolt-on stepper mount (28BYJ-48 & NEMA 17) |
| 3 | [`01c_nema17_drop_spacer.stl`](cad/motorized_rig/stl/01c_nema17_drop_spacer.stl) | 1 | Silent Pro | 42.0 × 42.0 × 10.0 | 6.8 g | 10 mm rounded spacer keeping NEMA 17 shaft 2.2 mm below platter deck |
| 4 | [`02_geared_platter.stl`](cad/motorized_rig/stl/02_geared_platter.stl) | 1 | Both | 202.0 × 202.0 × 16.0 | 103.1 g | Studio platter (R=14 mm rounded corners, 45° mat reveal V-groove, 45° rim bevel, 0° chevron, 82T involute gear) |
| 5 | [`03a_pinion_16t_28byj48.stl`](cad/motorized_rig/stl/03a_pinion_16t_28byj48.stl) | 1 | Standard | 35.6 × 35.6 × 10.0 | 3.9 g | 16T 20° involute pinion (5.125:1) w/ 28BYJ-48 double-D bore |
| 6 | [`03b_pinion_16t_nema17.stl`](cad/motorized_rig/stl/03b_pinion_16t_nema17.stl) | 1 | Silent Pro | 35.6 × 35.6 × 10.0 | 3.8 g | 16T 20° involute pinion (5.125:1) w/ NEMA 17 D-bore + M3 set-screw |
| 7 | [`04a_outrigger_rail_left.stl`](cad/motorized_rig/stl/04a_outrigger_rail_left.stl) | 1 | Both | 191.0 × 89.5 × 18.0 | 91.0 g | `-Y` sculpted outrigger rail (R=11 mm swept nose, underside wire channel, 2× rubber-foot rings) |
| 8 | [`04a_outrigger_rail_right.stl`](cad/motorized_rig/stl/04a_outrigger_rail_right.stl) | 1 | Both | 191.0 × 89.5 × 18.0 | 91.0 g | `+Y` sculpted outrigger rail (R=11 mm swept nose, underside wire channel, 2× rubber-foot rings) |
| 9 | [`04b_tower_servo.stl`](cad/motorized_rig/stl/04b_tower_servo.stl) | 1 | Both | 92.0 × 96.0 × 34.0 | 36.4 g | `-Y` sculpted arch-topped DS3235/DS3225 servo tower (arched A-frame, wire channel + 2× zip-tie notches) |
| 10 | [`04c_tower_idler.stl`](cad/motorized_rig/stl/04c_tower_idler.stl) | 1 | Both | 92.0 × 96.0 × 34.0 | 62.1 g | `+Y` sculpted arch-topped 608 idler tower (debossed 0°–60° elevation dial, beveled bearing hub, open M4 bolts) |
| 11 | [`05a_yoke_arm_servo.stl`](cad/motorized_rig/stl/05a_yoke_arm_servo.stl) | 1 | Both | 211.5 × 34.0 × 22.0 | 26.3 g | `-Y` tapered sculpted U-yoke arm (R=16.5 mm hub, 25T horn mount, 3× zip-tie slots & top wire channel) |
| 12 | [`05b_yoke_arm_idler.stl`](cad/motorized_rig/stl/05b_yoke_arm_idler.stl) | 1 | Both | 211.5 × 34.0 × 22.0 | 26.1 g | `+Y` tapered sculpted U-yoke arm (R=16.5 mm hub, 3× recessed truss pockets + outer V-flutes, M8 bore) |
| 13 | [`05c_yoke_crossbar_half_x2.stl`](cad/motorized_rig/stl/05c_yoke_crossbar_half_x2.stl) | **2** | Both | 150.0 × 34.0 × 10.0 | 44.9 g | Rounded half-lap yoke crossbar w/ M4 optical halo bosses (`±88 mm`) & cable slots (**print 2×**) |
| 14 | [`05d_idler_spacer_8mm.stl`](cad/motorized_rig/stl/05d_idler_spacer_8mm.stl) | 1 | Both | 12.4 × 12.4 × 8.0 | 0.3 g | 8.0 mm M8 shoulder spacer bridging `+Y` arm to 608 inner race |
| 15 | [`06_iphone_cradle_magsafe.stl`](cad/motorized_rig/stl/06_iphone_cradle_magsafe.stl) | 1 | Both | 134.0 × 154.0 × 18.0 | 36.0 g | Rounded open-screen, open-camera cradle (fits cased iPhone Pro / Pro Max) |
| 16 | [`07_electronics_pod.stl`](cad/motorized_rig/stl/07_electronics_pod.stl) | 1 | Both | 70.0 × 114.0 × 22.0 | 39.1 g | Rounded R=8 mm electronics enclosure w/ 4× corner M3 lid bosses, Ø18 mm button bay, `-Y` harness slot & rubber-foot rings |
| 17 | [`08_ball_cage_6mm_x16.stl`](cad/motorized_rig/stl/08_ball_cage_6mm_x16.stl) | 1 | Both | 134.1 × 134.1 × 1.4 | 1.4 g | 16-ball separator cage for 6 mm Airsoft BB thrust raceway |
| 18 | [`09_nema17_riser_feet_x6.stl`](cad/motorized_rig/stl/09_nema17_riser_feet_x6.stl) | 1 set (6 pcs) | Silent Pro | 74.0 × 48.0 × 38.0 | 35.5 g | 6× 38 mm tapered pedestal/outrigger riser feet clearing NEMA 17 body |
| 19 | [`10_mat_edge_clips_x4.stl`](cad/motorized_rig/stl/10_mat_edge_clips_x4.stl) | 1 set (4 pcs) | Both | 43.4 × 6.3 × 9.8 | 0.4 g | 4× snap-hook clips pinning the printed ArUco mat flat to platter |
| 20 | [`11_optical_led_ring_mount.stl`](cad/motorized_rig/stl/11_optical_led_ring_mount.stl) | 1 | Both | 196.0 × 164.0 × 26.5 | 42.4 g | Sculpted coaxial 4-LED Photometric Stereo & Ring-Light halo w/ tangentially faired standoff bosses |
| 21 | [`12_electronics_pod_lid.stl`](cad/motorized_rig/stl/12_electronics_pod_lid.stl) | 1 | Both | 70.0 × 114.0 × 4.6 | 16.8 g | **v3.0** Flush chamfered louvered electronics pod lid w/ **Ø12.2 mm chamfered Start-Scan push-button bezel**, status-LED viewport & 4× countersunk M3 mounts |
| 22 | [`13_pinion_gear_shroud.stl`](cad/motorized_rig/stl/13_pinion_gear_shroud.stl) | 1 | Both | 54.0 × 60.0 × 12.4 | 10.4 g | **v3.0** Curved pinion & motor-bay safety cowling (bolts over `01b`, clears 82T gear +1.0 mm & deck +0.8 mm) |
| 23 | [`14_servo_rear_cap.stl`](cad/motorized_rig/stl/14_servo_rear_cap.stl) | 1 | Both | 66.0 × 28.0 × 34.3 | 9.8 g | **v3.0** Sculpted rear beauty cap enclosing DS3235/DS3225 servo backplate w/ `56.0×21.2×3.0 mm` ear-clearance pocket & bottom wire-exit arch |

*Filament Total (from [`cad/motorized_rig/build_manifest.json`](cad/motorized_rig/build_manifest.json)):* **962.3 g** Standard (~$17.32 @ $18/kg — fits 1 spool!) · **1008.4 g** Silent Pro (~$18.15).

---

## 2. Electronics, Motion, Start-Scan Button & Brownout-Proof Power

| Item | Exact Spec / Search Keywords | Qty | Est. Cost | Notes |
|---|---|---:|---:|---|
| **ESP32 Dev Board** | **ESP32-WROOM-32** DevKitC (30-pin or 38-pin, USB-C) | 1 | $5.00 | **Must be WROOM-32** (do NOT use WROVER — WROVER uses GPIO 16/17 for PSRAM!). Runs [`firmware/esp32_orbitscan_rig/src/main.cpp`](firmware/esp32_orbitscan_rig/src/main.cpp) (**v3.0.0**) |
| **Start-Scan Push Button** *(NEW v3.0)* | **Ø12 mm momentary SPST panel-mount push button** (normally-open, PBS-33B / stainless or matte black cap, threaded nut, shallow body ≤ 20 mm) | 1 | $1.00 | Mounts in Ø12.2 mm chamfered bezel on `12_electronics_pod_lid.stl`; wire between **GPIO 27** & **GND** (internal `INPUT_PULLUP`). Short press (`< 1.2 s`) starts 360° scan; long press (`≥ 1.5 s`) aborts & homes; hold `≥ 2 s` during power-up to enter WPA2 Wi-Fi setup |
| **Elevation Arm Servo** | **DS3235-270** (35 kg·cm, 270°) or **DS3225-270** (25 kg·cm, 270°) metal-gear digital servo + **25T aluminum round disc horn** | 1 | $14.00 | Holds cased iPhone Pro Max at 15° w/ >3× stall margin; match firmware `SERVO_TRAVEL_DEG` (`270.0f` or `180.0f`) to your servo |
| **Turntable Motor (Standard)** | **28BYJ-48 (5V)** stepper motor + **ULN2003** driver board | 1 | $3.00 | Default `28BYJ-48` mode (`GPIO 26/25/33/32`); `20,888.3` half-steps/rev w/ 5.125:1 printed gear |
| **Turntable Motor (Silent Pro)** | **1.8° NEMA 17** (42×42×34–40 mm, **1.8° / 200 steps/rev ONLY**, 5 mm D-shaft) + **TMC2209** silent stepper driver (1/16 microstepping) + **10 kΩ 1/4W pull-up resistor** (`EN → 3V3`) | 1 *(opt)* | $14.00 *(instead of $3)* | Firmware uses 3200 microsteps/rev (`16,400` microsteps/platter rev — do not substitute a 0.9° motor). Tune TMC2209 **Vref ≈ 0.8 V** (`Irms ≈ Vref × 0.71`) and configure `NEMA17` via USB/SoftAP **before** applying 12 V! |
| **Main DC Power Supply (Standard)** | **6.0 V 5 A** (or 6.0 V 4 A) regulated DC wall adapter, 5.5 × 2.1 mm center-positive barrel plug | 1 | $8.50 | Feeds DS3235/DS3225 directly at 6.0 V for full torque |
| **Main DC Power Supply (Silent Pro)** | **12 V 3 A** DC adapter + **5 A adjustable buck converter (`XL4015` / `XL4016`)** set to **6.0 V** | 1 *(opt)* | $11.50 *(instead of $8.50)* | 12 V drives TMC2209 `VMOT`; **use a 5 A XL4015** (NOT a 3 A LM2596) for the 6.0 V servo rail, and verify `6.00 V` on a multimeter before connecting the servo! |
| **ESP32 5 V Buck Converter** | Mini DC-DC 5.0 V 2 A fixed buck module (`MP1584EN` / `Mini360`) | 1 | $1.50 | Feeds ESP32 `VIN` at 5.0 V (note: unplug external DC before connecting USB on clone ESP32 boards lacking a VBUS protection diode!) |
| **DC Panel Barrel Jack** | 5.5 × 2.1 mm DC power jack socket (screw-terminal or panel-mount) | 1 | $1.00 | Mounts inside `07_electronics_pod.stl` |
| **Servo Surge Capacitor (`C1`)** | **2200 µF ≥ 16 V** (**25 V preferred**) radial low-ESR electrolytic capacitor | 1 | $0.50 | Solder across the **6.0 V servo rail and GND ONLY** (never across 12 V!) to suppress servo torque voltage sag |
| **TMC2209 Motor Bus Capacitor (`C2`)** | **100 µF 25 V** (or 35 V) radial electrolytic capacitor | 1 *(Silent Pro)* | $0.25 | **Required for Silent Pro:** wire right across TMC2209 `VMOT` and `GND` to absorb stepper inductive spikes |
| **Hookup Wire & Jumpers** | 22 AWG silicone wire (Red/Black for power rails) + 26 AWG / 10–15 cm Dupont F-F jumpers | 1 pack | $2.50 | Use 22 AWG (not thin Dupont) for 6 V / 12 V power rails + Star GND |

---

## 3. Cross-Polarized Optics Kit *(Optional — Biggest Single Accuracy Upgrade for Plastic Parts)*

Cross-polarization dramatically reduces glossy specular highlights on shiny ABS, injection-molded nylon, polycarbonate, and glossy black/white plastics—turning reflective surfaces matte to the iPhone sensor with less or no spray needed for many parts.

| Item | Exact Spec / Search Keywords | Qty | Est. Cost | Notes |
|---|---|---:|---:|---|
| **USB LED Ring Light (CRI ≥ 95)** | 6" (150–160 mm) or 4.5" 5V USB ring light, 5000K–5600K neutral daylight, high CRI 95+ | 1 | $10.00 | Mount coaxial to `11_optical_led_ring_mount.stl` around the iPhone lens |
| **Linear Polarizing Film Sheet** | 100 × 100 mm (or 200 × 200 mm) optical linear polarizer film (adhesive or non-adhesive, >99% extinction) | 1–2 sheets | $6.00 | Cut into a ring and tape flush over the LED ring diffuser |
| **Clip-On 52 mm CPL Filter for iPhone** | 52 mm Circular Polarizer (CPL) clip-on smartphone lens filter (fits iPhone Pro / Pro Max rear camera bump) | 1 | $12.00 | Rotate CPL ring 90° until glossy plastic glare visibly vanishes on live preview |

---

## 4. 4-LED Photometric Stereo Kit *(Optional — Micro-Relief, Embossed Text & Parting Lines)*

Connects directly to ESP32 firmware v3.0.0 (`POST /leds` on safe non-strapping GPIOs **16, 17, 19, 21** — all LEDs default **OFF** at boot). Works alongside OrbitScan Studio's [`backend/photometric_stereo.py`](backend/photometric_stereo.py) solver.

> **Power Budget Note:** Standard 5 mm 20 mA LEDs draw only ~80 mA total and safely share the 5 V logic rail. If you upgrade to **four 1 W (300 mA) LEDs** (~1.3 A total), power them from a **dedicated 5 V 2 A supply/buck rail** (shared Star GND) so you do not overload the ESP32 `MP1584EN` buck!

| Item | Exact Spec / Search Keywords | Qty | Est. Cost | Notes |
|---|---|---:|---:|---|
| **High-CRI White Directional LEDs** | 5 mm straw-hat / wide-angle neutral white LEDs (5000K, 20 mA) OR 1 W star-MCPCB neutral white LEDs | 4 | $2.50 | Mount at **Top (0°), Right (90°), Bottom (180°), Left (270°)** on `11_optical_led_ring_mount.stl` |
| **Switching Transistors / MOSFETs** | **2N2222A** NPN transistors (for 20–100 mA LEDs) OR **AO3400 / IRLB8721** true 3.3 V logic-level N-MOSFETs (for 1 W LEDs) | 4 | $1.00 | ESP32 GPIOs max out at 12 mA — avoid marginal IRLZ44N at 3.3 V |
| **Base / Gate & Pull-Down Resistors** | **1 kΩ** 1/4W series resistors (4×) + **100 kΩ** 1/4W gate pull-down resistors (4×, required for MOSFET option) | 8 | $0.50 | 100 kΩ pull-downs (`Gate → GND`) keep MOSFETs cleanly OFF while ESP32 GPIOs float during reset |
| **LED Current-Limiting Resistors** | **100 Ω** 1/4W (for 5 mm 20 mA LEDs @ 5 V) OR **5.6 Ω 1 W** (for 1 W 300 mA LEDs @ dedicated 5 V rail) | 4 | $0.50 | One in series with each LED anode |

---

## 5. Studio Prep, Metrology & Surface Treatment *(Optional)*

| Item | Exact Spec / Search Keywords | Qty | Est. Cost | Notes |
|---|---|---:|---:|---|
| **Matte Black Velvet Void Cloth** | 1 m × 1 m light-absorbing black flocking / velvet photography backdrop cloth | 1 | $7.00 | Drape behind the rig so the background is pure black void—eliminates floating background noise |
| **Washable Matte Scan Spray** | **Batiste / generic dry shampoo** (~$5, wipes off with damp cloth) OR **AESUB Blue** vanishing 3D scanning spray (~$35, sublimates in 2–4 hrs) | 1 can | $5.00 *(or $35 AESUB)* | Essential for **clear/translucent** or **pitch-black** plastic parts even with cross-polarization |
| **Heavy Matte Cardstock** | 65–110 lb matte white US Letter or A4 cardstock (non-glossy!) | 2–10 sheets | $1.00 | Print [`xl_450` (3×3 tiled)](assets/calibration_mats/orbitscan_mat_xl_450_letter.pdf), [`standard`](assets/calibration_mats/orbitscan_mat_standard_letter.pdf), or [`macro`](assets/calibration_mats/orbitscan_mat_macro_letter.pdf) at **100% Actual Size** (or download Letter/A4/Poster PDF directly from Studio UI) |
| **Digital Calipers** | 150 mm stainless digital vernier caliper (±0.02 mm resolution) | 1 | $12.00 *(if not owned)* | Measure the printed 100 mm bar on the mat once & enter into Studio to zero out printer stretch |
| **Low-Tack Mounting Tape / Putty** | Blue painter's tape or Museum Putty / Blu-Tack | 1 roll | $2.00 | Holds plastic parts dead-still on the mat during 360° rotation and Pass-B upside-down flip |

---

## 6. Bearings, Balls, Straps & Exact Verified Fasteners

Every bolt length below has been **3D-clearance-verified** against the AutoRig v3.0 Studio Edition CAD stackups (full thread engagement, zero motor-bay protrusion, no bottoming out in NEMA 17 blind holes).

| Item | Exact Spec | Qty (Standard) | Extra (Silent Pro) | Est. Cost | Where It Goes |
|---|---|---:|---:|---:|---|
| **608ZZ Ball Bearings** | 8 mm ID × 22 mm OD × 7 mm W (standard skateboard bearings) | 2 | — | $1.00 | 1× central platter hub, 1× `+Y` idler tower (`04c`) |
| **6 mm Airsoft BBs** | Standard 6.00 mm smooth ABS/ceramic BBs (0.20 g–0.25 g) | 16 | — | $0.25 | Drop into `08_ball_cage_6mm_x16.stl` thrust raceway |
| **Silicone Phone Bands** | 2× heavy silicone rubber bands / bike phone straps | 2 | — | $0.50 | Loops into `06_iphone_cradle_magsafe.stl` retention hooks |
| **Adhesive Silicone Rubber Feet** | 10–12 mm round non-slip silicone bumper pads (vibration isolation) | 10 | — | $1.00 | Seats cleanly in co-planar rings under `01` (4×), `04a` rails (4×), `07` pod (2×) |
| **M8 × 45 mm Hex Bolt + M8 Locknut** | ISO M8, 45 mm length + nylon-insert locknut | 1 set | — | $0.50 | `+Y` yoke idler pivot through `05b` → `05d` (8 mm spacer) → 608 bearing in `04c` |
| **M4 × 25 mm SHCS Bolts + M4 Locknuts** | ISO M4, 25 mm length + nylon-insert locknuts | 20 sets | — | $2.00 | Base↔outrigger rails, yoke arms↔crossbar, crossbar half-lap, cradle mount |
| **M4 × 35 mm SHCS Bolts + M4 Locknuts** | ISO M4, 35 mm length + nylon-insert locknuts | 12 sets | — | $1.50 | 8× outrigger rails↔towers + 4× coaxial LED halo (`11`)↔crossbar `±88 mm` (26 mm stack) |
| **M4 × 16 mm Bolts + M4 Nuts** | ISO M4, 16 mm length (exact length—does NOT protrude into motor bay) | 2 sets | — | $0.30 | Bolts `07_electronics_pod.stl` onto pedestal base |
| **M3 × 8 mm Countersunk / Pan Screws** | ISO M3, 8 mm length | 4 | — | $0.30 | Fastens flush louvered lid (`12_electronics_pod_lid.stl`) onto `07_electronics_pod.stl` |
| **M3 × 12 mm Screws** | ISO M3, 12 mm pan/socket head | 6 | — | $0.50 | 28BYJ-48 stepper ears + 25T aluminum servo horn |
| **M3 × 25 mm Screws** | ISO M3, 25 mm socket head | 4 | — | $0.50 | Clamps curved pinion shroud (`13`, 12.4 mm) + bridge plate (`01b`, 3 mm) deeply (~9.6 mm) into pedestal legs |
| **M3 × 25 mm Bolts + M3 Locknuts** | ISO M3, 25 mm socket head + nylon-insert locknuts | 4 sets | — | $0.65 | Clamps DS3235/DS3225 servo ears + `-Y` tower wall + sculpted rear beauty cap (`14`) w/ full nyloc engagement |
| **M3 × 16 mm Screws** | ISO M3, 16 mm socket head (3 mm engagement into NEMA 17 blind holes — will not bottom out!) | — | +4 | $0.40 | NEMA 17 through `01b` (3 mm) + `01c` (10 mm) 13 mm stack |
| **M4 × 65 mm Bolts + M4 Locknuts** | ISO M4, 65 mm length + locknuts | — | +6 sets | $1.20 | Clamps 6× 38 mm NEMA 17 riser feet (`09`) through 56 mm total stack |

---

## 7. Complete ESP32 Firmware v3.0.0 Wiring Map

> **Illustrated Assembly & Wiring Diagrams:** Prefer full color-coded visual wiring diagrams or KiCad/IEEE engineering schematics? Open [**docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md**](docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md) or the interactive 6-tab viewer [`docs/wiring/wiring_viewer.html`](docs/wiring/wiring_viewer.html) (covers **AutoRig XL Dual-TMC2209 Planetary NEMA 17**, **Compact Silent Pro NEMA 17 + Servo**, and **Compact Standard 28BYJ-48 + Servo**).

Firmware source: [`firmware/esp32_orbitscan_rig/src/main.cpp`](firmware/esp32_orbitscan_rig/src/main.cpp) · Credentials template: [`firmware/esp32_orbitscan_rig/include/secrets.h.example`](firmware/esp32_orbitscan_rig/include/secrets.h.example)

> **CRITICAL SILENT PRO SAFETY CHECK:** Before applying 12 V power: (1) set the `XL4015` buck to **6.00 V** and `MP1584EN` buck to **5.00 V** with a multimeter, (2) set TMC2209 **Vref ≈ 0.8 V** (`Irms ≈ Vref × 0.71`), (3) wire the **10 kΩ pull-up resistor** from TMC2209 `EN` to `3V3 (VIO)` and **`C2` (100 µF 25 V)** across `VMOT`/`GND`, and (4) power ESP32 via USB first to select `motor_type = NEMA17` in the WPA2 `OrbitScan-Rig-Setup` portal!

```text
  POWER RAILS — STANDARD BUILD (6.0 V 5 A PSU):
  [6.0V 5A DC Jack +] --+---[C1: 2200µF ≥16V/25V +]---> DS3235/DS3225 Servo VCC (6V rail ONLY!)
                        +---> [MP1584EN 5.0V 2A Buck] -> ESP32-WROOM-32 VIN (5.0V) + ULN2003 5V + 5mm LEDs

  POWER RAILS — SILENT PRO BUILD (12 V 3 A PSU):
  [12V 3A DC Jack +] ---+---[C2: 100µF 25V +]---------> TMC2209 VMOT
                        +---> [XL4015 5A Buck -> 6.0V] -[C1: 2200µF 25V +]-> DS3235/DS3225 Servo VCC
                        +---> [MP1584EN 2A Buck-> 5.0V] -> ESP32-WROOM-32 VIN (5.0V)
  [TMC2209 VIO / MS1 / MS2] <--- ESP32 3V3 (3.3V ONLY — NEVER 5V!)
  [TMC2209 EN] ---[10kΩ Pull-Up]---> ESP32 3V3 (keeps driver disabled safely during reset!)

  COMMON STAR GROUND (All Builds):
  [DC Jack -] ----------> Star GND ---> Servo GND / Buck GNDs / Driver GND / ESP32 GND
                                   +--> 4× Transistor/MOSFET Emitters/Sources / Start Button Pin 2

  PHYSICAL START-SCAN PUSH BUTTON (v3.0 — Active-LOW, Internal INPUT_PULLUP):
  ESP32 GPIO 27         ----> Ø12 mm Momentary Push Button Pin 1 (Pin 2 to Star GND)
                              * Short press (< 1.2 s): Start 360° Auto-Scan
                              * Long press (>= 1.5 s): Emergency stop & safe home
                              * Hold >= 2 s at boot:   Enter WPA2 OrbitScan-Rig-Setup AP mode

  MOTION CONTROL GPIOs:
  ESP32 GPIO 18         ----> Compact: DS3235/DS3225 Elevation Servo PWM (Orange/Yellow)
                              AutoRig XL: Elevation TMC2209 #2 STEP
  ESP32 GPIO 22 / 13    ----> AutoRig XL: Elevation TMC2209 #2 DIR / EN (ded., +10kΩ pull-up to 3V3)
  ESP32 GPIO 14         ----> AutoRig XL: KW11-3Z 15.0° Home Switch NO (COM->GND, +100nF cap to GND)
  ESP32 GPIO 26/25/33/32 ---> Standard Turntable: ULN2003 IN1/IN2/IN3/IN4         (28BYJ-48)
  ESP32 GPIO 26 / 25 / 23 --> Silent Pro / XL Turntable: TMC2209 #1 STEP/DIR/EN   (1.8° NEMA 17)

  4-LED PHOTOMETRIC STEREO RING GPIOs (Safe Non-Strapping Pins, Active-HIGH, Default OFF at Boot):
  ESP32 GPIO 16 --[1kΩ]--> Q0 (2N2222A or AO3400/IRLB8721 + 100kΩ pull-down) ---> LED 0 (Top,    0°)
  ESP32 GPIO 17 --[1kΩ]--> Q1 (2N2222A or AO3400/IRLB8721 + 100kΩ pull-down) ---> LED 1 (Right, 90°)
  ESP32 GPIO 19 --[1kΩ]--> Q2 (2N2222A or AO3400/IRLB8721 + 100kΩ pull-down) ---> LED 2 (Bottom,180°)
  ESP32 GPIO 21 --[1kΩ]--> Q3 (2N2222A or AO3400/IRLB8721 + 100kΩ pull-down) ---> LED 3 (Left,  270°)
```

---

## 8. High-Precision Software Workflow Checklist

1. **Print & Caliper-Calibrate Mat:** Print the ArUco mat at 100% scale, measure the 100 mm bar with digital calipers, and enter the exact value in OrbitScan Studio (Section 1).
2. **One-Time Lens Calibration:** Take 8–12 varied-angle photos of the calibration mat with your iPhone, then click **Calibrate Lens (ArUco Mat)** in Section 4 (*High-Precision Pro Tools*). OrbitScan Studio automatically undistorts every photo before reconstruction.
3. **Cross-Polarize & Velvet Void:** Place the matte black velvet behind the rig, snap on the 52 mm CPL filter, and rotate it 90° against the polarized ring light until glossy plastic glare disappears.
4. **One-Press Automated 360° Scan (Optional 3× 48MP Focus Stack):** Tape the part to the platter, dock your iPhone, and **press the physical Start-Scan button on the electronics pod** (or tap **Start Motorized 360° Scan** in the UI). Hold the button for `1.5 s` anytime to immediately abort & home.
5. **Optional 2-Pass Flip for Full Bottom Geometry:** Flip the part upside-down in a second session, run a second auto-scan, then click **Stitch 360°** in Pro Tools to merge Top + Bottom via Trimmed SVD ICP + watertight CSG union.
6. **Scan-to-Print CAD Cleanup:** Click **Run CAD Cleanup** to apply volume-preserving Taubin denoising, snap flat mounting faces to exact planes, and re-bore jagged screw holes to crisp metric clearance diameters (`M2–M8`), then download `print_ready_cad_mm.stl` directly into your slicer (or dispatch it to a connected plugin in **Extensions & Pipelines**)!
