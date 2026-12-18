# OrbitScan AutoRig (v0.2) — Illustrated Assembly & Wiring Guide

> [!WARNING]
> **Hardware Status — Active Work in Progress (Not Yet Physically Bench-Tested):** While CAD geometry is watertight and collision-verified (`0.000 mm³`), firmware compiles cleanly with safety interlocks, and simulations pass, **the physical motorized rigs (Compact and XL) and electronics have not yet been physically assembled or bench-tested on real hardware.** Treat the motorized hardware as an early prototype WIP: verify every rail voltage and TMC2209 `Vref` with a multimeter before connecting motors/ESP32, and always run first-home direction tests with **no phone mounted**.

> **Hardware License:** CERN Open Hardware Licence Version 2 — Strongly Reciprocal (`CERN-OHL-S v2`) · **Firmware:** ESP32 AutoRig `v0.2.0`

This plain-English, step-by-step guide walks you from freshly printed 3D parts to a fully wired, Wi-Fi-connected **OrbitScan AutoRig Compact** motorized 3D scanner — even if you have never built an electronics project before.

---

## Visual Wiring Diagrams & Interactive Viewer

Open **[`wiring_viewer.html`](wiring_viewer.html)** in any browser for an interactive, zoomable tab switcher across all 6 diagrams, or view the high-resolution sheets directly below:

| Build Variant | Beginner Visual Wiring Guide | Engineering Schematic (KiCad / IEEE) |
|---|---|---|
| **AutoRig XL Dual-Stepper** (2× TMC2209 + MG20 Elev + 12V 5A) | [PNG](beginner_wiring_xl_dual_stepper.png) · [SVG](beginner_wiring_xl_dual_stepper.svg) | [PNG](schematic_xl_dual_stepper.png) · [SVG](schematic_xl_dual_stepper.svg) |
| **Silent Pro** (1.8° NEMA 17 + TMC2209 + 12V) | [PNG](beginner_wiring_silent_pro.png) · [SVG](beginner_wiring_silent_pro.svg) | [PNG](schematic_silent_pro_nema17.png) · [SVG](schematic_silent_pro_nema17.svg) |
| **Standard** (28BYJ-48 + ULN2003 + 6.0V) | [PNG](beginner_wiring_standard.png) · [SVG](beginner_wiring_standard.svg) | [PNG](schematic_standard_28byj48.png) · [SVG](schematic_standard_28byj48.svg) |

### Beginner Visual Wiring — AutoRig XL Dual-Stepper (2× TMC2209 Planetary NEMA 17)
![Beginner Visual Wiring Guide — AutoRig XL Dual-Stepper](beginner_wiring_xl_dual_stepper.png)

### Beginner Visual Wiring — Silent Pro (1.8° NEMA 17 + TMC2209)
![Beginner Visual Wiring Guide — Silent Pro](beginner_wiring_silent_pro.png)

### Beginner Visual Wiring — Standard (28BYJ-48 + ULN2003)
![Beginner Visual Wiring Guide — Standard](beginner_wiring_standard.png)

<details>
<summary><strong>Expand Engineering-Grade Schematics (KiCad / IEEE Orthogonal)</strong></summary>

#### AutoRig XL Dual-Stepper Schematic (2× TMC2209 + MG20 Elevation + KW11-3Z Home)
![Engineering Schematic — AutoRig XL Dual-Stepper](schematic_xl_dual_stepper.png)

#### Silent Pro Schematic (1.8° NEMA 17 + TMC2209)
![Engineering Schematic — Silent Pro](schematic_silent_pro_nema17.png)

#### Standard Schematic (28BYJ-48 + ULN2003)
![Engineering Schematic — Standard](schematic_standard_28byj48.png)

</details>

---

## Phase 1 — Part Prep & 3D Print Checklist

The parts are in [`cad/motorized_rig/stl/`](../../cad/motorized_rig/stl/) (standard, 1202 g) and [`cad/autorig_xl/stl/`](../../cad/autorig_xl/stl/) (XL, 3310 g). The shopping lists are in [the standard BOM](../../cad/motorized_rig/BOM_AND_WIRING.md) and [the XL BOM](../../cad/autorig_xl/BOM_AND_WIRING.md). Every part fits a **220 × 220 mm** bed and prints without supports.

- **Slicer settings:** PLA or PETG · `0.20 mm` layers · `4` walls · `20%` gyroid infill · supports off.
- **Pre-Printed Orientations:** Leave every STL in its exported orientation (`02_geared_platter.stl` and `12_electronics_pod_lid.stl` are intentionally pre-flipped upside-down for a glass-flat top finish and zero overhangs).
- **Quick Cleanup:** Trim any tiny elephant's-foot brim from the 82T/16T gear teeth and the glide ring groove so the platter turns freely.

### Hardware & Tools on Your Bench
- **Microcontroller:** **ESP32-WROOM-32 DevKitC** (do **NOT** use an ESP32-WROVER module — WROVER reserves GPIO 16 & 17 for onboard PSRAM).
- **Motor & Servo Specs:** Standard uses `28BYJ-48 (5V) + ULN2003`; Silent Pro uses a standard **`1.8°` (200 steps/rev) NEMA 17 + TMC2209** (do **not** use a 0.9° motor without editing `STEPS_PER_REV_NEMA17`) + **`10 kΩ` pull-up resistor** (`EN → 3.3V VIO`) + **`C2` `100 µF 25V` decoupling cap** across TMC2209 `VMOT`/`GND`. Elevation arm uses **DS3225-270** or **DS3235-270** (match `SERVO_TRAVEL_DEG = 270.0f` in firmware!).
- **Power & Capacitors:**
  - **Standard:** `6.0V 5A` DC adapter + `MP1584EN` 5.0V 2A buck + **`C1` `2200 µF ≥16V` (25V preferred)** low-ESR cap on the **6.0V servo rail ONLY**.
  - **Silent Pro:** `12V 3A` DC adapter + **`XL4015` 5A buck** (set to `6.00V` — do not use a 3A LM2596 against DS3225/35 stall current!) + `MP1584EN` 5.0V 2A buck + **`C1` `2200 µF ≥16V` (25V preferred)** on the **6.0V servo rail ONLY** + **`C2` `100 µF 25V`** right at TMC2209 `VMOT`/`GND`.
- **Tools:** 2.5 mm & 3.0 mm hex keys (M3/M4), small flathead screwdriver (buck converter trim pots & TMC2209 Vref), **digital multimeter** (required!), wire strippers, and optional Wago 221-415 5-way lever nuts.
- **Wire Gauges:** `22 AWG` stranded silicone wire for power rails (`+12V`, `+6.0V`, `+5.0V`, `GND`, NEMA 17 coils) and `26 AWG` DuPont jumper wires for ESP32 logic signals.

---

## Phase 2 — Mechanical assembly

Build the rig with the print guide for your kit. It lists every printed part, pin and screw, and the order to fit them:

- **Standard (202 mm):** [`compact_motorized/PRINT_GUIDE.md`](../../cad/print_plates/compact_motorized/PRINT_GUIDE.md), or [`compact_upgrade/PRINT_GUIDE.md`](../../cad/print_plates/compact_upgrade/PRINT_GUIDE.md) if you already built the manual kit
- **XL (520 mm):** [`xl_motorized/PRINT_GUIDE.md`](../../cad/print_plates/xl_motorized/PRINT_GUIDE.md), or [`xl_upgrade/PRINT_GUIDE.md`](../../cad/print_plates/xl_upgrade/PRINT_GUIDE.md) if you already built the manual kit

In a kit download, it is `PRINT_GUIDE.md` at the top of the folder. Four points matter for the wiring:

1. **Fit the turntable motor before the platter.** The platter covers its screws.
2. **Standard kit: leave the servo horn off the servo shaft** until the servo has power and sits at `20°` (Phase 6).
3. **Take the printed tilt lock pins out before you power the motors.** They are only for holding the arm by hand.
4. Put the Ø12 mm start button (`SW1`) in lid `12_electronics_pod_lid.stl`, but **leave the lid off** until Phases 3 to 5 are done. It closes with `4× M3×8 mm`.

---

## Phase 3 — Pre-Wiring Multimeter, Vref & Firmware Prep (DO THIS FIRST!)

> **CRITICAL SAFETY RULES:**
> 1. **NEVER connect an unadjusted buck converter directly to your ESP32 or servo!**
> 2. **NEVER plug USB-C and external `5.0V VIN` into an ESP32 DevKitC clone at the same time** unless you have verified an onboard VBUS protection Schottky diode — always unplug DC power before flashing over USB-C, and unplug USB-C before plugging in the DC barrel jack!

### 3A. Dial Buck Converter Output Voltages (No Load Attached!)
1. Connect **ONLY** your DC power supply (`12V 3A` for Silent Pro, or `6.0V 5A` for Standard) to the `IN+` and `IN−` terminals of each buck converter (nothing connected to `OUT+`/`OUT−` yet).
2. Set your multimeter to **DC Volts (`20 V` range)** and probe `OUT+` (red) and `OUT−` (black).
3. Turn the tiny brass potentiometer screw (often 5–15 full turns counter-clockwise) until you read:
   - **Silent Pro Buck #1 (`XL4015` 5A → Servo):** exact **`6.00 V`** (acceptable: `5.95–6.05 V`)
   - **Silent Pro Buck #2 (`MP1584EN` → ESP32 Logic):** exact **`5.00 V`** (acceptable: `4.95–5.05 V`)
   - **Standard Buck (`MP1584EN` → ESP32 + ULN2003):** exact **`5.00 V`** (acceptable: `4.95–5.05 V`)
4. **Unplug the DC wall adapter!**

### 3B. Flash ESP32 & Configure `motor_type` Over USB BEFORE Applying 12V!
1. With main DC power **UNPLUGGED**, connect the bare **ESP32-WROOM-32** to your computer via USB-C and flash `firmware/esp32_orbitscan_rig` (`pio run -t upload`).
2. Open the Serial Monitor (`115200 baud`). On first boot (no saved Wi-Fi SSID), the ESP32 starts its WPA2-protected **`OrbitScan-Rig-Setup`** Wi-Fi portal and prints the per-device WPA2 password (`OrbitScan-XXXXXX`).
3. Join **`OrbitScan-Rig-Setup`** from your phone, open **`http://192.168.4.1`**, enter your Wi-Fi credentials, and — **for Silent Pro builds** — select **`NEMA 17 (1.8°) + TMC2209`** now so `motor_type = NEMA17` is already saved in flash BEFORE 12V motor power is ever applied!
4. Unplug USB-C before wiring the ESP32 into the pod.

### 3C. Silent Pro Only: Tune TMC2209 `Vref` (~0.80 V)
On standard BigTreeTech / generic TMC2209 v1.2 stepsticks (`Rsense = 0.11 Ω`), RMS motor current follows **`Irms ≈ Vref × 0.71`**:
1. Power the TMC2209 `VIO` (`3.3V` + `GND`) with the NEMA 17 motor **unplugged** and `VMOT` (`12V`) off (or apply `12V` only after checking `C2` polarity with motor disconnected).
2. Place your multimeter black probe on `GND` and carefully touch the red probe to the **Vref brass potentiometer** (or `VREF` test pad) using a ceramic/insulated screwdriver.
3. Adjust **`Vref` to `~0.80 V`** (`Irms ≈ 0.57 A` — cool, whisper-quiet, and plenty of torque through the 5.125:1 gear reduction!). Never exceed `1.1 V` without active cooling.
4. Power off completely, then plug in the NEMA 17 4-wire cable (never unplug or plug NEMA 17 coils while `12V VMOT` is live!).

---

## Phase 4 — Color-Coded Wiring Checklist

Follow the exact ESP32-WROOM-32 v0.2.0 GPIO pin map below (matches `firmware/esp32_orbitscan_rig/src/main.cpp` 100%):

| ESP32-WROOM-32 Pin | Function | Silent Pro Target | Standard Target | Wire Color |
|---|---|---|---|---|
| `VIN` | 5.0 V Regulated Input | Buck #2 `+5.0V` | MP1584EN `+5.0V` | Red (`22 AWG`) |
| `3V3` | 3.3 V Logic Reference | TMC2209 `VIO` + `MS1` + `MS2` + `R9 10kΩ` (**NOT 5V!**) | *(unused)* | Purple / Yellow (`26 AWG`) |
| `GND` | Common Star Ground | Wago Star GND Hub | Wago Star GND Hub | Black (`22 AWG`) |
| `GPIO 26` | Stepper Ch 1 | TMC2209 `STEP` | ULN2003 `IN1` | Blue (`26 AWG`) |
| `GPIO 25` | Stepper Ch 2 | TMC2209 `DIR` | ULN2003 `IN2` | Green (`26 AWG`) |
| `GPIO 23` | **Dedicated TMC2209 EN** | TMC2209 `EN` (+ `R9 10kΩ` pull-up to `3V3`) | *(unused — held HIGH)* | Cyan (`26 AWG`) |
| `GPIO 33` | ULN2003 Ch 3 | *(unused)* | ULN2003 `IN3` | Cyan (`26 AWG`) |
| `GPIO 32` | ULN2003 Ch 4 | *(unused)* | ULN2003 `IN4` | Yellow (`26 AWG`) |
| `GPIO 18` | Elevation Servo PWM | DS3235/DS3225 Signal (Orange) | DS3235/DS3225 Signal (Orange) | Purple (`26 AWG`) |
| `GPIO 27` | **Start Scan Button** | `SW1` Pin 1 (`Pin 2 → GND`) | `SW1` Pin 1 (`Pin 2 → GND`) | Teal (`26 AWG`) |
| `GPIO 16/17/19/21` | Optional 4-LED Ring *(boots OFF)* | 5mm LEDs: `1kΩ → 2N2222A`; 1W LEDs: `AO3400/IRLB8721` + `100kΩ` gate pull-downs + separate 5V rail | Same | Green (`26 AWG`) |

### Final Double-Check Before Power-On
- [ ] **All Black Grounds Connected:** Power supply `−`, Buck `GND`, Capacitor `−` (white stripe!), ESP32 `GND`, Driver `GND` (both `GND` & `GND_M` on TMC2209), Servo Brown `GND`, and Start Button `Pin 2` all meet at your Star Ground hub.
- [ ] **Capacitor Polarity & Voltage Rating Verified:** `C1` (`2200 µF ≥16V`, 25V preferred) is wired across the **6.0V servo rail ONLY** (white stripe `−` → Black GND). On Silent Pro, `C2` (`100 µF 25V`) is wired right at TMC2209 `VMOT`/`GND_M`.
- [ ] **Silent Pro Safety Check:** TMC2209 `EN` goes to **GPIO 23** with `R9 10 kΩ` pull-up to `3V3`; `VIO`, `MS1`, and `MS2` go to **`3V3`** (NEVER `5V`!); `Vref ≈ 0.80 V`; `motor_type = NEMA17` already saved; NEMA 17 motor cable firmly plugged in.
- [ ] **Standard ULN2003 Check:** 5V jumper on ULN2003 is installed, and board is powered from **`5.0V`** (not `6.0V`).
- [ ] **USB-C Unplugged:** Confirm USB-C cable is disconnected from ESP32 before plugging in the DC barrel jack!

---

## Phase 5 — First Power-On Smoke Test

1. Make sure the elevation arm is free to move and **USB-C is unplugged**, then plug in the DC wall adapter (`12V 3A` Silent Pro or `6.0V 5A` Standard).
2. **Pass criteria:**
   - Nothing gets hot, no buzzing, no smell.
   - Photometric 4-LED ring stays **OFF** (`led_mask = 0x00`) at boot so startup current stays minimal.
   - TMC2209 `EN` (GPIO 23) is driven **HIGH** (disabled) as the very first hardware pin operation in `setup()`, so the NEMA 17 stays completely silent and cool at idle.
   - The elevation servo stays calm (firmware waits until first commanded move to attach!).
3. Tap the **physical Ø12 mm Start Scan button** on the pod lid — the ESP32 onboard blue LED should double-blink immediately!

---

## Phase 6 — Connect in OrbitScan Studio & First 360° Scan

1. Your rig connects automatically to the Wi-Fi network you configured in Phase 3B (if you ever need to reconfigure Wi-Fi or motor type later, **hold the physical GPIO 27 Start Button for ≥ 2 seconds while powering on** to re-enter the WPA2-protected `OrbitScan-Rig-Setup` portal — transient router outages will never drop the rig into an open AP!).
2. Open **OrbitScan Studio** → **Connections** → click **`Auto-Discover LAN Rigs`**.
3. Your rig appears automatically as **`http://orbitscan-rig.local`** (`FW v0.2.0 · Physical Button Armed`).
4. Click **Home**, bolt the 25T horn onto the servo with the cradle arm at `20°`, screw on `12_electronics_pod_lid.stl` (`4× M3×8 mm`), and tap your physical **Start Scan** button to run your first hands-free 360° scan!

---

## AutoRig XL — Dual-TMC2209 Planetary NEMA 17 Wiring & Vref Guide

The **AutoRig XL Dual-Stepper** edition replaces the hobby elevation servo with a geared **MG20 Planetary NEMA 17** (`17HS19-1684S-MG20`, 20:1, 1.68 A rated) driven by a second silent **TMC2209** stepstick and homed cleanly against a **KW11-3Z 15.0° elevation microswitch**.

> **KEY ELECTRICAL DIFFERENCE (SIMPLER POWER TREE!):**
> AutoRig XL has **ZERO 6V buck converter**, **ZERO hobby servo**, and **ZERO `2200 µF` servo surge capacitor**. Everything runs off **ONE `12V 5A (60W)` DC power supply** (`DC-005` barrel jack `J1`) plus **ONE `5.0V` `MP1584EN` buck converter** (`U4`) for the ESP32 logic rail.

### XL Power Distribution, Capacitors & Pull-Up Resistors

| Component | Value / Spec | Placement & Purpose |
|---|---|---|
| **`J1` PSU Input** | `12V 5A (60W)` DC-005 (`5.5×2.1 mm`) | Feeds `+12V_VMOT` to TMC2209 #1 (`U2`), TMC2209 #2 (`U3`), and `U4` buck `IN+` (`20–22 AWG`) |
| **`U4` 5V Buck** | `MP1584EN` (`12V → 5.00V`) | **Trim to exact `5.00 V` with multimeter BEFORE connecting ESP32 `VIN`!** |
| **`C1`** | `470 µF 16V` electrolytic | Across `U4` `+5.0V_LOGIC` (`+`) and Star `GND` (`−`, white stripe) |
| **`C2`** | `100 µF 25V` electrolytic | Directly across **TMC2209 #1** (`U2`) `VMOT` (`+`) and `GND_M` (`−`) |
| **`C3`** | `100 µF 25V` electrolytic | Directly across **TMC2209 #2** (`U3`) `VMOT` (`+`) and `GND_M` (`−`) |
| **`C4`** | **`100 nF` (`0.1 µF`) ceramic** | Across **`GPIO 14 → GND`** right at the ESP32 header — hardware EMI filter for the KW11-3Z home switch! |
| **`R1` & `R2`** | `2× 10 kΩ` ¼W resistors | Boot-safety pull-ups: `R1` from TMC #1 `EN` (`GPIO 23`) → `3V3`; `R2` from TMC #2 `EN` (`GPIO 13`) → `3V3` |
| **Star `GND` Rail** | Wago 221-415 / common bus (`20–22 AWG`) | Ties `J1 (−)`, `U4` `IN−`/`OUT−`, `C1−`, ESP32 `GND`, TMC #1 & #2 (`GND` & `GND_M`), `SW1`, `SW2` `COM`, `C4`, and LED emitters |

### AutoRig XL Exact GPIO Pin Map (`ESP32-WROOM-32`, Not WROVER)

| ESP32-WROOM-32 Pin | Net Name | Target Component & Pin | Notes / Wire Gauge |
|---|---|---|---|
| `VIN` | `+5.0V_LOGIC` | `U4` `MP1584EN` `OUT+` (`5.00 V`) + `C1+` | `22 AWG` Red · **Never plug USB-C + VIN simultaneously!** |
| `3V3` | `+3.3V_VIO` | Both TMC2209 #1 & #2 `VIO` + `MS1` + `MS2` + `R1`/`R2` | `26 AWG` Purple · **1/16 microstep (`MS1=MS2=3V3`); NEVER feed 5V to `VIO`!** |
| `GND` | `STAR GND` | Common Star Ground Bus | `20–22 AWG` Black |
| `GPIO 26` | `TT_STEP` | **TMC2209 #1** (Turntable) `STEP` | `26 AWG` Blue |
| `GPIO 25` | `TT_DIR` | **TMC2209 #1** (Turntable) `DIR` | `26 AWG` Green |
| `GPIO 23` | `TT_EN_N` | **TMC2209 #1** (Turntable) `EN` (+ `R1 10 kΩ → 3V3`) | `26 AWG` Cyan · Active-LOW, driven HIGH at boot |
| **`GPIO 18`** | **`EL_STEP`** | **TMC2209 #2** (Elevation MG20) `STEP` | `26 AWG` Indigo |
| **`GPIO 22`** | **`EL_DIR`** | **TMC2209 #2** (Elevation MG20) `DIR` | `26 AWG` Purple |
| **`GPIO 13`** | **`EL_EN_N`** | **TMC2209 #2** (Elevation MG20) `EN` (+ `R2 10 kΩ → 3V3`) | `26 AWG` Violet · Active-LOW, driven HIGH at boot |
| **`GPIO 14`** | **`ELEV_HOME`** | **KW11-3Z 15.0° Home Microswitch `NO`** + **`C4 100 nF → GND`** | `26 AWG` Amber · `COM → GND`; internal `INPUT_PULLUP` (active-LOW) |
| `GPIO 27` | `START_BTN` | **Ø12 mm Start Scan Push Button** `Pin 1` (`Pin 2 → GND`) | `26 AWG` Teal · `INPUT_PULLUP` (short: Start, long ≥1.5s: Abort/Home) |
| `GPIO 16/17/19/21` | `LED_TOP/RIGHT/BOT/LEFT` | Optional 4-LED Photometric Stereo Ring (`2N2222A` / MOSFET) | `26 AWG` Green · Default **OFF (`0x00`)** at boot |

### KW11-3Z 15.0° Elevation Home Microswitch (`SW2`) Wiring
1. Identify the three solder tabs on your **KW11-3Z** microswitch: **`COM`** (Common), **`NO`** (Normally Open), and **`NC`** (Normally Closed — leave unconnected).
2. Wire **`COM` → Black Star `GND`**.
3. Wire **`NO` → ESP32 `GPIO 14`** (`INPUT_PULLUP` enabled in firmware — reads `HIGH` when open and snaps `LOW` cleanly when the elevation arm reaches the `15.0°` home stop).
4. Solder or bridge **`C4` (`100 nF` / `0.1 µF` ceramic capacitor)** directly between **`GPIO 14`** and **`GND`** as close to the ESP32 header as possible to suppress stepper PWM / EMI false triggers on the homing line.
5. Verify with a multimeter in continuity mode before power-on: `COM ↔ NO` should read **OPEN** when the lever is relaxed and **SHORT (`< 1 Ω`)** when depressed.

### Step-by-Step TMC2209 #2 (`17HS19-1684S-MG20`) & #1 `Vref` Calibration Procedure

Standard BigTreeTech / generic TMC2209 v1.2 stepsticks use **`Rsense = 0.11 Ω`** sense resistors, where RMS motor phase current is:

```text
Irms ≈ Vref × 0.71      (equivalently, Vref ≈ Irms / 0.71)
```

> **SAFETY WARNING:** Always set `Vref` with the **NEMA 17 motor cables UNPLUGGED**, and **NEVER plug or unplug stepper motor coils while `12V VMOT` is live** (instant TMC2209 driver damage!).

1. **Disconnect both NEMA 17 4-pin harnesses** from TMC2209 #1 and TMC2209 #2, and confirm `U4` (`MP1584EN`) is already trimmed to **`5.00 V`**.
2. **Power logic (`3V3 VIO` + `GND`)** (and `12V VMOT` only after double-checking `C2` & `C3` polarity — white negative stripe to `GND_M`!). Ensure the aluminum heatsinks are firmly adhered to both TMC2209 ICs (avoiding pins).
3. Set your digital multimeter to **DC Volts (`2 V` or `20 V` range)** and clip the **black probe** solidly to Star **`GND`**.
4. **Calibrate TMC2209 #1 (Turntable 1.8° NEMA 17):**
   - Touch the **red probe** to the tiny brass **Vref potentiometer** (or `VREF` test pad) on **TMC2209 #1 (`U2`)**.
   - Turn gently with an insulated/ceramic screwdriver until you read **`0.85–1.00 V`** (`Irms ≈ 0.60–0.71 A` — cool, whisper-quiet StealthChop2).
5. **Calibrate TMC2209 #2 (Elevation Planetary `17HS19-1684S-MG20`, 1.68 A rated):**
   - Move the **red probe** to the brass **Vref potentiometer** on **TMC2209 #2 (`U3`)**.
   - Adjust slowly until you read **`1.35–1.45 V`** (`Irms ≈ 0.95–1.03 A`, about 60% of the `1.68 A` motor rating).
   - That gives about **4.7–5.1 N·m** at the arm, worked out from the vendor's figures. The arm needs 2.5 N·m, and the rest is reserve, so do not go lower. Fit the heatsink on the driver.
   - Connect the **`PDN_UART`** pin (marked `PDN` or `UART`) of TMC2209 #2 to **`3V3`**, next to `VIO`. Left open, the driver cuts the current whenever the motor stops, and the arm can drop while a photo is taken.
6. **Power OFF completely** (unplug the `12V 5A` PSU and wait 5 seconds for `C1`/`C2`/`C3` to discharge).
7. Plug in both NEMA 17 motor harnesses (`Coil A → 1A/1B`, `Coil B → 2A/2B`), confirm **`VIO = MS1 = MS2 = 3.3V`** on both drivers, confirm **USB-C is unplugged**, and power on!

### MANDATORY First-Home Direction Check (No Phone Mounted!)

> **CRITICAL SAFETY CHECK:** NEMA 17 coil-pair polarity is a 50/50 coin flip across wire harnesses. A 5 N·m planetary gearbox seeking in the wrong direction will drive UP past 65° and damage printed yoke parts instead of stalling like a hobby servo. **Always run this 5-second direction check before your very first Home!**

1. **Remove your iPhone** from the cradle and keep one hand near **Stop** (or the 12 V DC barrel plug).
2. In OrbitScan Studio's *Arm Home Required* banner (or Connections modal), click **`Test -2° Probe`** (which sends `POST /api/rig/jog {"arm_probe_deg": -2.0}` → firmware `POST /move {"arm_probe_deg": -2.0}`, strictly bounded to `±3°` at a gentle `3°/s`).
3. Watch the XL U-yoke carefully:
   - **Moves DOWN toward the 15.0° `KW11-3Z` switch:** Direction is **CORRECT!** Click **`Home Arm Now`** (the very first homing seek after boot or config change runs gently at `3°/s` for extra safety).
   - **Moves UP away from the switch:** Direction is **REVERSED!** Fix it in one of two ways:
     1. **Software (zero rewiring):** Toggle **`Invert Elevation Direction` (`elev_dir_invert`)** in OrbitScan Studio Connections (or check *Invert Elevation Stepper Direction* in SoftAP `/setup` — saved in NVS), then re-run **`Test -2° Probe`** to verify downward travel!
     2. **Hardware:** Unplug the `12V 5A` PSU completely (wait 5 s), swap one motor coil pair (`1A ↔ 1B` on TMC2209 #2), power back on, and re-run **`Test -2° Probe`**.
