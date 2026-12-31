# OrbitScan Studio — Full High-Precision Build Parts List (Master BOM)

> [!WARNING]
> **Hardware Status — AutoRig XL Bench-Tested (Minus 4-LED Ring); Compact & 4-LED Ring Pending:** The **AutoRig XL (motorized dual-stepper build, minus the optional 4-LED photometric stereo ring)** has been **physically built and bench-tested** as an early prototype (v2 mechanical refinements in progress). **AutoRig Compact (202 mm)** and the **optional 4-LED photometric stereo ring** are CAD & simulation-verified (`0.000 mm³`), **not yet physically bench-tested.** Always verify buck voltages and TMC2209 `Vref` values with a multimeter before connecting components, and always run initial homing/direction checks without a phone mounted.

Complete itemized shopping list, 3D-printed STL manifest, wiring diagram, and optical kit required to build the **Single-iPhone Automated Multi-Angle Plastic-Part Scanning Station** paired with OrbitScan Studio's full software stack (Focus Stacking, Lens Calibration, Cross-Polarized Optics, 4-LED Photometric Stereo, 1-Phone 2-Pass Top+Bottom Flip ICP Stitching, Physical Start-Scan Button, and Scan-to-Print CAD Cleanup).

> **Hardware License:** All 3D-printable CAD models, STL files, CAD generator scripts, calibration mats, and wiring schematics in this guide are open hardware licensed under **CERN-OHL-S v2.0** — see [HARDWARE_LICENSE](HARDWARE_LICENSE).

---

## Quick Cost Summary (Reconciled with `BOM_AND_WIRING.md` & `README.md`)

OrbitScan offers two open-hardware rigs that share the **same ESP32-WROOM-32 electronics pod, Ø12 mm Start-Scan push button, stepper drive, and wiring schematics**:

| Build | Motors, electronics and screws | Filament | Optional optics and prep kit *(Sections 3–5)* |
|---|---:|---:|---:|
| **Manual, standard or XL** | **$0** | about $17 / $51 | ~$60 *(~$48 if you own calipers)* |
| **Motorized, standard** *(28BYJ-48 turntable + servo)* | **~$41** | about $22 | ~$60 *(~$48 if you own calipers)* |
| **Motorized, standard** *(NEMA 17 turntable + servo)* | **~$57** | about $22 | ~$60 *(~$48 if you own calipers)* |
| **Motorized, XL** *(28BYJ-48 turntable + planetary NEMA 17)* | **~$68** | about $58 | ~$60 *(~$48 if you own calipers)* |
| **Motorized, XL** *(NEMA 17 turntable + planetary NEMA 17, recommended)* | **~$79** | about $58 | ~$60 *(~$48 if you own calipers)* |

### 1-Click Ready-to-Print `.3mf` Plate Bundles ([`cad/print_plates/`](cad/print_plates/README.md))

Instead of importing individual STLs and duplicating `×2`/`×4`/`×8` parts by hand, open the pre-packed **`.3mf` plates** below in **Bambu Studio, OrcaSlicer, PrusaSlicer, or Cura** (every part is pre-filtered to its exact version, duplicated, dropped flat on `Z=0`, spaced with zero collisions, and requires **0 supports**):

| Kit | Plates at `220×220` | `256×256` (P1S/X1C/A1) | `325×320` (H2D/H2C) | Pieces | Filament | Folder and guide |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Manual Upgradable, standard (202 mm)** | 8 | 6 | 4 | 19 | 934 g | [`compact_manual_zero_hw`](cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) |
| **Manual Upgradable, XL (520 mm)** | 22 | 18 | 10 | 50 | 2920 g | [`xl_manual_zero_hw`](cad/print_plates/xl_manual_zero_hw/PRINT_GUIDE.md) |
| **Full Motorized, standard (202 mm)** | 9 | 7 | 5 | 28 | 1202 g | [`compact_motorized`](cad/print_plates/compact_motorized/PRINT_GUIDE.md) |
| **Full Motorized, XL (520 mm)** | 24 | 19 | 11 | 61 | 3310 g | [`xl_motorized`](cad/print_plates/xl_motorized/PRINT_GUIDE.md) |
| **Upgrade, standard** (extra parts for a finished manual standard) | 2 | 2 | 1 | 10 | 280 g | [`compact_upgrade`](cad/print_plates/compact_upgrade/PRINT_GUIDE.md) |
| **Upgrade, XL** (extra parts for a finished manual XL) | 3 | 2 | 2 | 11 | 390 g | [`xl_upgrade`](cad/print_plates/xl_upgrade/PRINT_GUIDE.md) |
| **Pocket turntable only** (no phone arm, printed bearing) | `3` | `3` | `2` | `5` | 170 g | [`lazy_susan_zero_hw`](cad/print_plates/lazy_susan_zero_hw/PRINT_GUIDE.md) |
| **Pocket turntable only** (no phone arm, 608ZZ bearing) | `3` | `3` | `2` | `4` | 164 g | [`lazy_susan_bearing`](cad/print_plates/lazy_susan_bearing/PRINT_GUIDE.md) |

> **Auto-pack for YOUR exact printer bed:** Open OrbitScan Studio → **Print Rig**, or **Connections → Target 3D Printer → 1-Click Print-Ready `.3mf` Kits → Download whole kit** (bundles your custom-packed `.3mf` plates + exact variant STLs + `PRINT_GUIDE.md` + calibration mat PDFs), or run `.venv/bin/python cad/build_print_plates.py --variant <id> --bed <WxD>`.

> **Two-color printer?** The four complete kits can have the ArUco markers printed into the platter instead of using a paper mat. Turn on **Built-In Multi-Color ArUco Platter** above the kit's plates (or add `multicolor_platter=true` to the download). The standard kit swaps in 1 two-color plate and the XL kit 8, one per rim wedge, so a kit can take a few more plates on a large bed. The weight stays about the same. Not yet test-printed.

---

## 0. AutoRig XL (450 mm Large-Part Edition) — Dual-Stepper Planetary NEMA 17 Summary

Scanning large lightweight plastic parts up to **450 mm long** (motorcycle floorboards, fairings, trim panels, housings)? Build **AutoRig XL** — every single part prints **100% support-free** on any standard **220 × 220 mm+** 3D printer (Bambu Lab, Prusa, Creality, Voron, Elegoo, QIDI, Anycubic):

- **Printed parts:** 61 pieces, all under 212 × 212 mm, in [`cad/autorig_xl/stl/`](cad/autorig_xl/stl/). The part, motor and screw tables are in [**`cad/autorig_xl/BOM_AND_WIRING.md`**](cad/autorig_xl/BOM_AND_WIRING.md), and the assembly steps are in the [kit guide](cad/print_plates/xl_motorized/PRINT_GUIDE.md). The [manual XL kit](cad/print_plates/xl_manual_zero_hw/PRINT_GUIDE.md) is the same rig without motors.
- **CNC-Grade All-Metal Planetary Elevation Drive (Zero Servo, Zero Printed Elevation Gears!):** Coaxial **`17HS19-1684S-MG20`** (20:1) all-metal planetary-geared NEMA 17 (`Ø8 mm` steel shaft, about **4.7–5.1 N·m** at the driver setting in the guide) mounted directly on `04b_xl_tower_stepper_pg.stl` with 4× M4×12 + a bolted rear cradle (`14_xl_nema17_rear_collar.stl`) and a Ø8 mm shaft clamping hub (`05a_xl_yoke_arm_inner.stl`). Driven by a **2nd TMC2209** (`STEP = GPIO 18`, `DIR = GPIO 22`, `EN = GPIO 13` + `R2 10 kΩ` pull-up to `3V3`, `C3 100 µF 25 V` across `VMOT`/`GND`, `Vref ≈ 1.35–1.45 V`, `PDN_UART → 3V3` so the holding current stays on).
- **Simpler Single-PSU Wiring (No 6 V Buck, No 2200 µF Servo Cap!):** Runs cleanly on **ONE `12 V 5 A (60 W)` DC PSU** feeding both TMC2209 drivers (`C2` & `C3` `100 µF 25 V` VMOT caps) + **ONE `5 V MP1584EN` buck** (`C1 470 µF 16 V`) → ESP32-WROOM-32 `VIN`. See the dedicated XL Dual-Stepper diagrams: [**Beginner Guide (PNG)**](docs/wiring/beginner_wiring_xl_dual_stepper.png) · [**Engineering Schematic (PNG)**](docs/wiring/schematic_xl_dual_stepper.png) · [**Interactive Viewer**](docs/wiring/wiring_viewer.html).
- **`KW11-3Z` 15.0° Home Microswitch & First-Home Direction Check:** Snaps into the integral pocket on `04b_xl_tower_stepper_pg.stl` (`COM → GND`, `NO → GPIO 14` + **`C4 100 nF`** ceramic EMI filter cap `GPIO 14 → GND`). Firmware enforces mandatory homing (`HTTP 409` on unhomed stepper arm moves), `≥ 5 ms` switch debounce, 60° seek cap, holds `ELEV_EN` energized on `POST /stop` so the 415 mm arm never drops, and includes a pre-home **`Test -2° Probe`** (`arm_probe_deg`, `±3°` at `3°/s`) + software **`elev_dir_invert`** toggle (remove phone first and verify `-2°` tilts **DOWN** toward the 15° switch before first homing; first seek runs gently at `3°/s`)!
- **Ø520 mm platter on six rollers:** a one-piece 82-tooth hub and eight identical wedges, joined by printed keys and pins, running on **six printed rollers** at 215 mm radius. The rollers come in three sizes so you can level the platter.
- **3×3 Tiled Home-Printable `xl_450` ArUco Mat:** Print [`orbitscan_mat_xl_450_letter.pdf`](assets/calibration_mats/orbitscan_mat_xl_450_letter.pdf) (or `a4` / `poster` via Studio UI) — 9 overlap tiles with alignment crosshairs + Page 10 assembly map & `200 mm` caliper bar (`24×` 26 mm markers on a Ø484 mm ring).
- **XL filament:** about **3310 g** for the motorized kit and **2920 g** for the manual kit. *(In the SoftAP form or the Studio Connections modal, select **AutoRig XL** with **`MG20` 20:1** and confirm the hardware.)*

> **Tip on Studio CMF Filament (AutoRig Compact):** Print the Compact chassis in **Matte Obsidian Charcoal / Matte Black PLA** (`01`, `04a`, `04b`, `04c`, `05c`, `06`, `07`), gimbal arms & beauty covers in **Satin Titanium / Space Gray PLA** (`05a`, `05b`, `12`, `13`, `14`), platter in **Matte White** (`02`), and subtle accents in **Teal** (`05d`, `10`, `11`) — or print everything in Matte Charcoal to eliminate stray reflections.

---

## 1. 3D-Printed Parts — Audit-Verified AutoRig Compact Studio Edition STLs

All files are in [`cad/motorized_rig/stl/`](cad/motorized_rig/stl/) and fit a 220 × 220 mm bed without supports. Assembly, joints, motion and loads are checked by [`cad/kit_simulation.py`](cad/kit_simulation.py).

**Slicer settings:** 0.20 mm layers, 4 walls, 20% gyroid, no supports.

| STL | Print | Size (mm) | Filament | What it is |
| :--- | :---: | :---: | :---: | :--- |
| [`00_fit_test.stl`](cad/motorized_rig/stl/00_fit_test.stl) | 1× | 95 × 53 × 12 | 13 g | Fit test. Print this first (both kits) |
| [`01_pedestal_base.stl`](cad/motorized_rig/stl/01_pedestal_base.stl) | 1× | 210 × 204 × 39 | 244 g | Centre base with motor bay (both kits) |
| [`01b_stepper_bridge_plate.stl`](cad/motorized_rig/stl/01b_stepper_bridge_plate.stl) | 1× | 55 × 60 × 3 | 9 g | Turntable motor plate (motor only) |
| [`01c_nema17_drop_spacer.stl`](cad/motorized_rig/stl/01c_nema17_drop_spacer.stl) | 1× | 42 × 42 × 10 | 9 g | Spacer under the motor plate (motor only; NEMA 17 motor only) |
| [`02_geared_platter.stl`](cad/motorized_rig/stl/02_geared_platter.stl) | 1× | 202 × 202 × 16 | 167 g | Platter with gear (both kits) |
| [`03a_pinion_16t_28byj48.stl`](cad/motorized_rig/stl/03a_pinion_16t_28byj48.stl) | 1× | 36 × 36 × 10 | 6 g | Motor gear (motor only; 28BYJ-48 motor only) |
| [`03b_pinion_16t_nema17.stl`](cad/motorized_rig/stl/03b_pinion_16t_nema17.stl) | 1× | 36 × 36 × 10 | 6 g | Motor gear (motor only; NEMA 17 motor only) |
| [`04a_outrigger_rail_left.stl`](cad/motorized_rig/stl/04a_outrigger_rail_left.stl) | 1× | 191 × 90 × 18 | 81 g | Left rail (both kits) |
| [`04a_outrigger_rail_right.stl`](cad/motorized_rig/stl/04a_outrigger_rail_right.stl) | 1× | 191 × 90 × 18 | 81 g | Right rail (both kits) |
| [`04b_tower_servo.stl`](cad/motorized_rig/stl/04b_tower_servo.stl) | 1× | 92 × 96 × 26 | 40 g | Tower with servo bay (both kits) |
| [`04c_tower_idler.stl`](cad/motorized_rig/stl/04c_tower_idler.stl) | 1× | 92 × 108 × 34 | 66 g | Tower with angle dial (both kits) |
| [`05a_yoke_arm_servo.stl`](cad/motorized_rig/stl/05a_yoke_arm_servo.stl) | 1× | 212 × 34 × 22 | 32 g | Arm, servo side (both kits) |
| [`05b_yoke_arm_idler.stl`](cad/motorized_rig/stl/05b_yoke_arm_idler.stl) | 1× | 212 × 34 × 22 | 31 g | Arm, dial side (both kits) |
| [`05c_yoke_crossbar_half_x2.stl`](cad/motorized_rig/stl/05c_yoke_crossbar_half_x2.stl) | 2× | 150 × 34 × 10 | 53 g | Half of the crossbar (both kits) |
| [`05d_idler_spacer_8mm.stl`](cad/motorized_rig/stl/05d_idler_spacer_8mm.stl) | 1× | 12 × 12 × 8 | 1 g | Arm spacer (both kits) |
| [`06_iphone_cradle_magsafe.stl`](cad/motorized_rig/stl/06_iphone_cradle_magsafe.stl) | 1× | 138 × 152 × 21 | 54 g | Phone cradle (both kits) |
| [`07_electronics_pod.stl`](cad/motorized_rig/stl/07_electronics_pod.stl) | 1× | 70 × 114 × 30 | 62 g | Electronics box (motor only) |
| [`09_nema17_riser_feet.stl`](cad/motorized_rig/stl/09_nema17_riser_feet.stl) | 1× | 122 × 47 × 39 | 64 g | Riser feet, one per foot ring (motor only; NEMA 17 motor only) |
| [`10_mat_edge_clips_x4.stl`](cad/motorized_rig/stl/10_mat_edge_clips_x4.stl) | 1× | 44 × 7 × 10 | 2 g | 4 mat clips (both kits) |
| [`11_optical_led_ring_mount.stl`](cad/motorized_rig/stl/11_optical_led_ring_mount.stl) | 1× | 196 × 164 × 32 | 61 g | Light ring (motor only; optional light ring) |
| [`12_electronics_pod_lid.stl`](cad/motorized_rig/stl/12_electronics_pod_lid.stl) | 1× | 70 × 114 × 5 | 28 g | Electronics box lid (motor only) |
| [`13_pinion_gear_shroud.stl`](cad/motorized_rig/stl/13_pinion_gear_shroud.stl) | 1× | 54 × 60 × 12 | 16 g | Gear cover (motor only) |
| [`14_servo_rear_cap.stl`](cad/motorized_rig/stl/14_servo_rear_cap.stl) | 1× | 72 × 28 × 34 | 19 g | Servo clamp and cover (motor only) |
| [`15_zero_hw_glide_ring_r64.stl`](cad/motorized_rig/stl/15_zero_hw_glide_ring_r64.stl) | 1× | 134 × 134 × 6 | 12 g | Printed ring the platter turns on (both kits) |
| [`16_zero_hw_608_bushing_x2.stl`](cad/motorized_rig/stl/16_zero_hw_608_bushing_x2.stl) | 1× | 52 × 22 × 6 | 4 g | 2 printed bushings (both kits) |
| [`17_manual_servo_bay_adapter.stl`](cad/motorized_rig/stl/17_manual_servo_bay_adapter.stl) | 1× | 58 × 26 × 23 | 12 g | Pivot block in place of the servo (manual only) |
| [`18_manual_hardware_kit_zero_hw.stl`](cad/motorized_rig/stl/18_manual_hardware_kit_zero_hw.stl) | 1× | 185 × 103 × 7 | 32 g | All printed pins, with spares (both kits) |
| [`19_phone_clips_x4.stl`](cad/motorized_rig/stl/19_phone_clips_x4.stl) | 1× | 50 × 57 × 9 | 8 g | 4 phone clips (both kits) |

**Filament:** 934 g for the manual kit, 1202 g for the full motorized kit with the parts for both turntable motors, 280 g for the upgrade kit (the parts marked "motor only").

---

## 2. Electronics, Motion, Start-Scan Button & Brownout-Proof Power

| Item | Exact Spec / Search Keywords | Qty | Est. Cost | Notes |
|---|---|---:|---:|---|
| **ESP32 Dev Board** | **ESP32-WROOM-32** DevKitC (30-pin or 38-pin, USB-C) | 1 | $5.00 | **Must be WROOM-32** (do NOT use WROVER — WROVER uses GPIO 16/17 for PSRAM!). Runs [`firmware/esp32_orbitscan_rig/src/main.cpp`](firmware/esp32_orbitscan_rig/src/main.cpp) (**v0.2.0**) |
| **Start-Scan Push Button** | **Ø12 mm momentary SPST panel-mount push button** (normally-open, PBS-33B / stainless or matte black cap, threaded nut, shallow body ≤ 20 mm) | 1 | $1.00 | Mounts in Ø12.2 mm chamfered bezel on `12_electronics_pod_lid.stl`; wire between **GPIO 27** & **GND** (internal `INPUT_PULLUP`). Short press (`< 1.2 s`) starts 360° scan; long press (`≥ 1.5 s`) stops the motors; hold `≥ 2 s` during power-up to enter WPA2 Wi-Fi setup |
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

Connects directly to ESP32 firmware v0.2.0 (`POST /leds` on safe non-strapping GPIOs **16, 17, 19, 21** — all LEDs default **OFF** at boot). Works alongside OrbitScan Studio's [`backend/photometric_stereo.py`](backend/photometric_stereo.py) solver.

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

## 6. Screws

The frame, platter and arm are joined by printed pins that come with every kit, and the bearings, rollers and phone clips are printed too. **The manual kits need nothing from this section.** The motorized kits need screws only for the motors, the electronics box and the optional light ring.

| Screw | Standard | XL | Where it goes |
|---|---:|---:|---|
| **M3 × 20** socket head | 4 | 4 | Shroud `13` and plate `01b` into the pedestal |
| **M3 × 10** flat head + nut | 2 | 2 | 28BYJ-48 to plate `01b` (only for that motor) |
| **M3 × 16** flat head | 4 | 4 | NEMA 17 through `01b` and `01c` (only for that motor) |
| **M3 × 25** + nut | 4 | — | Servo and cap `14` to tower `04b` |
| **M3 × 16** | 4 | — | Servo horn to arm `05a` |
| **M4 × 12** socket head | — | 4 | Gearbox to tower `04b`. Longer screws hit the bottom of the holes. |
| **M4 × 20** + nut | 2 | 8 | Electronics box `07`. On the XL also pod arm `07b` (4 with `07`) and motor collar `14` (4). |
| **M2 × 16** | — | 2 | Home switch. They cut their own thread. |
| **M4 × 30** + nut | — | 1 | Clamp in arm `05a` |
| **M4 × 12** set screw + nut | — | 1 | Shaft lock in arm `05a` |
| **M3 × 8** | 4 | 4 | Electronics box lid `12` |
| **M4 × 35** + nut | 4 | — | Light ring `11` (optional) |
| **M4 × 60** + washer + nut | — | 4 | Light ring `11` (optional) |

Optional for any kit: adhesive rubber feet, 10–12 mm, 8 (manual) or 10 (motorized) for the standard size, 16 or 19 for the XL. They fit the rings under the frame.

---

## 7. Complete ESP32 Firmware v0.2.0 Wiring Map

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

  PHYSICAL START-SCAN PUSH BUTTON (Active-LOW, Internal INPUT_PULLUP):
  ESP32 GPIO 27         ----> Ø12 mm Momentary Push Button Pin 1 (Pin 2 to Star GND)
                              * Short press (< 1.2 s): Start 360° Auto-Scan
                              * Long press (>= 1.5 s): Emergency stop, table and arm stay where they are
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
2. **One-Time Lens Calibration:** Take 8–12 varied-angle photos of the calibration mat with your iPhone, then click **Calibrate Lens (ArUco Mat)** in the Pro Tools section. OrbitScan Studio automatically undistorts every photo before reconstruction.
3. **Cross-Polarize & Velvet Void:** Place the matte black velvet behind the rig, snap on the 52 mm CPL filter, and rotate it 90° against the polarized ring light until glossy plastic glare disappears.
4. **One-Press Automated 360° Scan (Optional 3× 48MP Focus Stack):** Tape the part to the platter, dock your iPhone, and **press the physical Start-Scan button on the electronics pod** (or tap **Start Motorized 360° Scan** in the UI). Hold the button for `1.5 s` anytime to stop the scan and the motors.
5. **Optional 2-Pass Flip for Full Bottom Geometry:** Flip the part upside-down in a second session, run a second auto-scan, then click **Stitch 360°** in Pro Tools to merge Top + Bottom via Trimmed SVD ICP + watertight CSG union.
6. **Scan-to-Print CAD Cleanup:** Click **Run CAD Cleanup** to apply volume-preserving Taubin denoising and snap flat mounting faces to exact planes (re-boring screw holes to metric `M2–M8` sizes is available through the API only: `"rebore_metric_holes": true`), then download `print_ready_cad_mm.stl` directly into your slicer (or dispatch it to a connected plugin in **Extensions & Pipelines**)!
