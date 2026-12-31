# OrbitScan AutoRig (v0.2) — Illustrated Assembly & Wiring Guide

> [!WARNING]
> **Hardware Status — AutoRig XL Bench-Tested (Minus 4-LED Ring); Compact & 4-LED Ring Pending:** The **AutoRig XL (motorized dual-stepper build, minus the optional 4-LED photometric stereo ring)** has been **physically built & bench-tested** on real hardware as an early prototype (v2 mechanical refinements in progress). **AutoRig Compact (202 mm)** and the **optional 4-LED photometric stereo ring** remain CAD-verified (`0.000 mm³`) & simulated, **not yet physically bench-tested.** Verify every rail voltage and TMC2209 `Vref` with a multimeter before connecting motors/ESP32, and always run first-home direction tests with **no phone mounted**.

> **Hardware License:** CERN Open Hardware Licence Version 2 — Strongly Reciprocal (`CERN-OHL-S v2`) · **Firmware:** ESP32 AutoRig `v0.2.0`

This plain-English, step-by-step wiring and bench bring-up guide covers **all three OrbitScan AutoRig motorized builds** — **AutoRig XL Dual-Stepper** (450 mm parts), **Compact Silent Pro** (NEMA 17 + TMC2209), and **Compact Standard** (28BYJ-48 + ULN2003) — with physical PCB pinouts, multimeter checks, and safety gates at every step.

---

## Choose Your Build Variant

| Build Variant | Motors & Drivers | Power Tree | Quick Jump |
|---|---|---|---|
| **AutoRig XL Dual-Stepper** *(Recommended for 450 mm parts)* | `1.8°` NEMA 17 (or Ender 3 `42-34`) + **TMC2209 #1** (TT) · Planetary **MG20 20:1** (`17HS19-1684S-MG20` or `17HS15-1584S-MG20`) + **TMC2209 #2** (Elev) · **`KW11-3Z`** 15° home switch | **1× `12V 5A (60W)`** (`DC-022` jack) + **1× `MP1584EN` `5.00V`** buck *(ZERO 6V buck, ZERO servo, ZERO 2200 µF cap)* | [Jump to AutoRig XL Guide](#autorig-xl--dual-tmc2209-planetary-nema-17-wiring--vref-guide) · [XL BOM](../../cad/autorig_xl/BOM_AND_WIRING.md) |
| **Compact Silent Pro** *(202 mm platter, whisper-quiet)* | `1.8°` NEMA 17 (or Ender 3 `42-34`) + **TMC2209** (TT) · **DS3225-270 / DS3235-270** 6V servo (Elev) | **`12V 3A`** (`DC-022` jack) + **`XL4015` `6.00V`** buck (`2200 µF ≥16V` cap) + **`MP1584EN` `5.00V`** buck | [Jump to Compact Guide](#phase-1--part-prep--3d-print-checklist) · [Compact BOM](../../cad/motorized_rig/BOM_AND_WIRING.md) |
| **Compact Standard** *(202 mm platter, lowest cost)* | `28BYJ-48 (5V)` + **ULN2003** (TT) · **DS3225-270 / DS3235-270** 6V servo (Elev) | **`6.0V 5A`** (`DC-022` jack) + **`2200 µF ≥16V`** servo cap + **`MP1584EN` `5.00V`** buck | [Jump to Compact Guide](#phase-1--part-prep--3d-print-checklist) · [Compact BOM](../../cad/motorized_rig/BOM_AND_WIRING.md) |

---

## Bench Staging Guide: What You Can Wire & Test Today vs. Wait for Missing Parts

If some passive parts (`100 µF` / `470 µF` caps, `10 kΩ` pull-ups, `DC-022` barrel jack, or `12V 5A` PSU) are still in transit, use this staging checklist to build safely today without risking your ESP32 or TMC2209 drivers:

| Stage | Status | Exact Tasks |
|---|---|---|
| **Safe Today (No 12V Rig Power Needed)** | **GO** | • Flash bare **ESP32-WROOM-32** over USB-C (`pio run -t upload`), join WPA2 `OrbitScan-Rig-Setup`, configure Wi-Fi + **AutoRig XL (`MG20` 20:1)** / **Silent Pro** motor type (`confirm_hardware: true`).<br>• Trim or verify your **`MP1584EN`** buck to **`5.00 V ± 0.10 V`** under no load (if you have any 12V bench source — **not** connected to ESP32 yet!).<br>• Identify stepper coil pairs with a multimeter in **`Ω` mode** (`~1–5 Ω` = same coil pair, `OL` = different coils) — mandatory for repurposed **Creality / Ender 3 `42-34`** cables!<br>• Continuity-test your **`KW11-3Z`** microswitch (`COM ↔ NO`: OPEN relaxed, `< 1 Ω` pressed) and **`SW1` Ø12 mm Start Button**.<br>• Prep mechanical hardware: install any optional bench brass heat-set inserts, mount motors/switches in printed parts, and dry-cut / strip / tin / crimp **`20 AWG`** power leads and **`22–26 AWG`** signal & stepper harnesses. |
| **WAIT — Do NOT Apply 12V Power Yet** | **HOLD** | Wait until **all** of the following are wired and polarity-checked before energizing `12V`:<br>• **`2× 100 µF 25V`** electrolytic decoupling caps (`C2`, `C3`) directly across TMC2209 `VMOT`/`GND_M` (white stripe `−` → `GND_M`).<br>• **`1× 470 µF 16V`** electrolytic cap (`C1`) across the `+5.0V_LOGIC` rail (or `2200 µF ≥16V` on Compact `6.0V` servo rail).<br>• **`2× 10 kΩ`** pull-up resistors (`R1`/`R2` on XL, or `R9` on Silent Pro) from TMC2209 `EN` → `3V3` so motors never twitch during ESP32 boot.<br>• **`12V 5A (60W)` PSU** + panel-mount **`DC-022`** (`5.5×2.1 mm`, `Ø11.6 mm` pod bore) jack with center `+12V` / sleeve `GND` verified. |
| **Hard Safety Rules (Always Active)** | **NEVER** | 1. **NEVER plug USB-C and external `5.0V VIN` into an ESP32 DevKitC clone simultaneously** (unless you have verified an onboard VBUS protection Schottky diode).<br>2. **NEVER plug or unplug stepper motor coils while `12V VMOT` is live** — always unplug DC power and wait **5 seconds** for capacitors to discharge.<br>3. **ALWAYS keep your phone OFF the cradle** during the initial `-2°` elevation direction probe and first homing seek! |

![6-Step Safe Bench Bring-Up Flowchart](visual_bench_bringup_steps.png)

---

## Visual Wiring Diagrams, Physical Reference Cards & Interactive Viewer

Open **[`wiring_viewer.html`](wiring_viewer.html)** in any browser for an interactive, zoomable tab switcher across **all 10 sheets** (6 wiring/schematic sheets + 4 physical bench reference cards), or open any high-resolution sheet directly:

### Physical Hardware Reference Cards (Print or Keep Open at the Bench!)

| Physical Bench Visual Aid | What It Shows | Files |
|---|---|---|
| **ESP32-WROOM-32 Physical Pinout Map** | Exact left & right DevKitC PCB pin order (USB-C at bottom, 30-pin vs 38-pin callout, color-coded XL & Compact pins, red Flash/Strapping/WROVER warnings) | [PNG](visual_esp32_pinout_map.png) · [SVG](visual_esp32_pinout_map.svg) |
| **TMC2209 V1.3/V1.2 Pinout, `Vref` & Coil Pairs** | Top-down 16-pin BIGTREETECH TMC2209 V1.3/V1.2 layout (oriented by brass `Vref` pot), `PDN_UART → 3V3`, `10 kΩ` pull-ups, multimeter probe points, `17HS15`/`17HS19`/`42-34` `Vref` table, and `Ω`-mode coil ID + Ender 3 JST-PH crossover warning | [PNG](visual_tmc2209_vref_and_coils.png) · [SVG](visual_tmc2209_vref_and_coils.svg) |
| **Power Buck, Caps, `KW11-3Z`, `SW1` & `DC-022`** | Adjustable vs fixed-5V `MP1584EN` probing, electrolytic (`470 µF`/`100 µF`) vs ceramic `100 nF` (`104`) polarity, `KW11-3Z` `COM/NO/NC` physical order, `SW1`, `DC-022` polarity, and Wago 221-415 star ground | [PNG](visual_power_buck_and_switches.png) · [SVG](visual_power_buck_and_switches.svg) |
| **6-Step Safe Bench Bring-Up Flowchart** | Ordered 6-step smoke-free bring-up sequence with explicit red **STOP & CHECK** gates between every stage | [PNG](visual_bench_bringup_steps.png) · [SVG](visual_bench_bringup_steps.svg) |

### Full-System Wiring Guides & Engineering Schematics

| Build Variant | Beginner Visual Wiring Guide | Engineering Schematic (KiCad / IEEE) |
|---|---|---|
| **AutoRig XL Dual-Stepper** (`2× TMC2209` + MG20 Elev + `12V 5A`) | [PNG](beginner_wiring_xl_dual_stepper.png) · [SVG](beginner_wiring_xl_dual_stepper.svg) | [PNG](schematic_xl_dual_stepper.png) · [SVG](schematic_xl_dual_stepper.svg) |
| **Compact Silent Pro** (`1.8°` NEMA 17 + TMC2209 + `12V 3A`) | [PNG](beginner_wiring_silent_pro.png) · [SVG](beginner_wiring_silent_pro.svg) | [PNG](schematic_silent_pro_nema17.png) · [SVG](schematic_silent_pro_nema17.svg) |
| **Compact Standard** (`28BYJ-48` + ULN2003 + `6.0V 5A`) | [PNG](beginner_wiring_standard.png) · [SVG](beginner_wiring_standard.svg) | [PNG](schematic_standard_28byj48.png) · [SVG](schematic_standard_28byj48.svg) |

### Beginner Visual Wiring — AutoRig XL Dual-Stepper (2× TMC2209 Planetary NEMA 17)
![Beginner Visual Wiring Guide — AutoRig XL Dual-Stepper](beginner_wiring_xl_dual_stepper.png)

<details>
<summary><strong>Expand Compact Beginner Visual Guides (Silent Pro &amp; Standard)</strong></summary>

#### Beginner Visual Wiring — Compact Silent Pro (1.8° NEMA 17 + TMC2209)
![Beginner Visual Wiring Guide — Silent Pro](beginner_wiring_silent_pro.png)

#### Beginner Visual Wiring — Compact Standard (28BYJ-48 + ULN2003)
![Beginner Visual Wiring Guide — Standard](beginner_wiring_standard.png)

</details>

<details>
<summary><strong>Expand Engineering-Grade Schematics (KiCad / IEEE Orthogonal)</strong></summary>

#### AutoRig XL Dual-Stepper Schematic (2× TMC2209 + MG20 Elevation + KW11-3Z Home)
![Engineering Schematic — AutoRig XL Dual-Stepper](schematic_xl_dual_stepper.png)

#### Compact Silent Pro Schematic (1.8° NEMA 17 + TMC2209)
![Engineering Schematic — Silent Pro](schematic_silent_pro_nema17.png)

#### Compact Standard Schematic (28BYJ-48 + ULN2003)
![Engineering Schematic — Standard](schematic_standard_28byj48.png)

</details>

---

## Physical ESP32-WROOM-32 Pinout Reference (Shared by XL & Compact)

Use the physical left/right board map below to count pins directly on your **ESP32-WROOM-32 DevKitC** (USB-C port facing **down**, antenna at **top**). Do **NOT** use an **ESP32-WROVER** module (WROVER reserves `GPIO 16` and `GPIO 17` for onboard PSRAM), and avoid SPI flash (`IO6–IO11`) and boot-strapping pins (`IO0`, `IO2`, `IO12`, `IO15`). *(Optional 1602 I²C LCD uses `GPIO 4` SDA and `GPIO 5` SCL **only through a `BSS138` 3.3V↔5V level shifter** — `GPIO 5`'s boot-strapping default is HIGH, matching I²C idle HIGH. The [color screen](#optional-color-screen-with-a-knob) is the other choice.)*

![Physical ESP32-WROOM-32 DevKitC Pinout Map](visual_esp32_pinout_map.png)

---

## AutoRig XL — Dual-TMC2209 Planetary NEMA 17 Wiring & Vref Guide

The **AutoRig XL Dual-Stepper** edition replaces the hobby elevation servo with a geared **MG20 Planetary NEMA 17** (**`17HS19-1684S-MG20`** `L=48 mm, 1.68 A` or **`17HS15-1584S-MG20`** `L=39 mm, 1.58 A`, both 20:1 MG20 faceplate) driven by a second silent **BIGTREETECH TMC2209 V1.3 / v1.2** stepstick and homed cleanly against a **`KW11-3Z` 15.0° elevation microswitch**.

> **KEY ELECTRICAL DIFFERENCE (SIMPLER POWER TREE!):**
> AutoRig XL has **ZERO 6V buck converter**, **ZERO hobby servo**, and **ZERO `2200 µF` servo surge capacitor**. Everything runs off **ONE `12V 5A (60W)` DC power supply** (`DC-022` panel-mount barrel jack `J1`, `Ø11.6 mm` pod bore) plus **ONE `5.0V` `MP1584EN` buck converter** (`U4`) for the ESP32 logic rail.

### XL Power Distribution, Capacitors, Switches & Pull-Up Resistors

![Physical Component Close-Up: MP1584EN Buck, Capacitors, KW11-3Z, Start Button & DC-022](visual_power_buck_and_switches.png)

| Component | Value / Spec | Placement & Purpose |
|---|---|---|
| **`J1` PSU Input** | `12V 5A (60W)` **`DC-022`** panel-mount (`5.5×2.1 mm`, fits `Ø11.6 mm` pod bore) | Feeds `+12V_VMOT` (center pin) to TMC2209 #1 (`U2`), TMC2209 #2 (`U3`), and `U4` buck `IN+` (`20 AWG` stranded power bus, `20–22 AWG` ok) |
| **`U4` 5V Buck** | **`MP1584EN`** (`12V → 5.00V`, adjustable **or** fixed-5V / jumper-selectable board) | **Adjustable:** trim to exact `5.00 V` no-load. **Fixed-5V / jumper-selectable:** verify bridge/jumper is on `5V` and measure **`5.00 V ± 0.10 V`** with multimeter **BEFORE** connecting ESP32 `5V/VIN`! |
| **`C1`** | `470 µF 16V` electrolytic *(polarized)* | Across `U4` `+5.0V_LOGIC` (`+`, longer leg) and Star `GND` (`−`, white stripe & shorter leg) |
| **`C2`** | `100 µF 25V` electrolytic *(polarized)* | Directly across **TMC2209 #1** (`U2`) `VMOT` (`+`) and `GND_M` (`−`, white stripe) |
| **`C3`** | `100 µF 25V` electrolytic *(polarized)* | Directly across **TMC2209 #2** (`U3`) `VMOT` (`+`) and `GND_M` (`−`, white stripe) |
| **`C4`** | **`100 nF` (`0.1 µF`) ceramic** *(non-polarized, body marked **`104`**)* | Across **`GPIO 14 → GND`** right at the ESP32 header — hardware EMI filter for the `KW11-3Z` home switch! |
| **`R1` & `R2`** | `2× 10 kΩ` ¼W resistors | Boot-safety pull-ups: `R1` from TMC #1 `EN` (`GPIO 23`) → `3V3`; `R2` from TMC #2 `EN` (`GPIO 13`) → `3V3` |
| **Star `GND` Rail** | Wago 221-415 5-way lever nut / common bus (`20 AWG` trunk, `22–26 AWG` branches) | Ties `J1 (−)` sleeve, `U4` `IN−`/`OUT−`, `C1−`, ESP32 `GND`, TMC #1 & #2 (`GND` & `GND_M`), `SW1`, `SW2` `COM`, `C4`, and optional LED emitters |

### AutoRig XL Exact GPIO Pin Map (`ESP32-WROOM-32`, Not WROVER)

| ESP32-WROOM-32 Pin | Net Name | Target Component & Pin | Notes / Wire Gauge |
|---|---|---|---|
| `5V / VIN` | `+5.0V_LOGIC` | `U4` `MP1584EN` `OUT+` (`5.00 V`) + `C1+` | `20–22 AWG` Red · **Never plug USB-C + VIN simultaneously!** |
| **`3V3`** | **`+3.3V_VIO`** | Both TMC2209 #1 & #2 `VIO` + `MS1` + `MS2` + `R1`/`R2` **+ TMC2209 #2 `PDN_UART`!** | `22–26 AWG` Violet · **1/16 microstep (`MS1=MS2=3V3`); `TMC #2 PDN_UART → 3V3` keeps elevation holding current active; NEVER feed 5V to `VIO`!** |
| `GND` | `STAR GND` | Common Star Ground Bus (Wago 221-415) | `20 AWG` trunk / `22 AWG` branches · Black |
| `GPIO 26` | `TT_STEP` | **TMC2209 #1** (Turntable) `STEP` | `22–26 AWG` Blue |
| `GPIO 25` | `TT_DIR` | **TMC2209 #1** (Turntable) `DIR` | `22–26 AWG` Green |
| `GPIO 23` | `TT_EN_N` | **TMC2209 #1** (Turntable) `EN` (+ `R1 10 kΩ → 3V3`) | `22–26 AWG` Cyan · Active-LOW, driven HIGH first in `setup()` |
| **`GPIO 18`** | **`EL_STEP`** | **TMC2209 #2** (Elevation MG20) `STEP` | `22–26 AWG` Indigo |
| **`GPIO 22`** | **`EL_DIR`** | **TMC2209 #2** (Elevation MG20) `DIR` | `22–26 AWG` Magenta |
| **`GPIO 13`** | **`EL_EN_N`** | **TMC2209 #2** (Elevation MG20) `EN` (+ `R2 10 kΩ → 3V3`) | `22–26 AWG` Slate/Pink · Active-LOW, driven HIGH first in `setup()`, held LOW on `/stop` |
| **`GPIO 14`** | **`ELEV_HOME`** | **`KW11-3Z` 15.0° Home Microswitch `NO`** + **`C4 100 nF (104) → GND`** | `22–26 AWG` Amber · `COM → GND`; internal `INPUT_PULLUP` (active-LOW) |
| `GPIO 27` | `START_BTN` | **Ø12 mm Start Scan Push Button** `Pin 1` (`Pin 2 → GND`) | `22–26 AWG` Teal · `INPUT_PULLUP` (short `<1.2s`: Start, long `≥1.5s`: Abort, hold `≥2s` at boot: SoftAP). The knob of the color screen can be connected here too |
| `GPIO 16/17/19/21` | `LED_TOP/RIGHT/BOT/LEFT` | Optional 4-LED Photometric Stereo Ring (`2N2222A` / MOSFET) | `26 AWG` Green · Default **OFF (`0x00`)** at boot |
| `GPIO 4` / `GPIO 5` | `LCD_SDA` / `LCD_SCL` | Optional **1602A `16×2` I²C LCD** (`PCF8574A` `0x3F` / `PCF8574` `0x27`) **via `BSS138` 3.3V↔5V level shifter** | `26 AWG` Cyan · **NEVER wire 5V pull-ups straight to ESP32!** Auto-detected at boot; zero overhead if absent |
| `GPIO 33` / `GPIO 32` | `SCREEN_TX` / `SCREEN_RX` | Optional [color screen](#optional-color-screen-with-a-knob) `DIN` / `DOUT` | `26 AWG` · Each through `1 kΩ` |
| `GPIO 4` / `GPIO 5` | `KNOB_A` / `KNOB_B` | Knob of the color screen `A` / `B`, **instead of a `1602A`** | `26 AWG` · Each through `1 kΩ` |

### Optional `1602A` (`16×2`) I²C Character LCD (`PCF8574A` `0x3F` / `PCF8574` `0x27`)

Want a live bench readout (IP address, Wi-Fi/SoftAP status, homing/probe progress, scan ring status, and E-Stop banner) right on your electronics pod? Firmware `v0.2.0` includes a built-in HD44780 4-bit I²C driver that **auto-detects `0x3F` (`PCF8574A`, e.g., QAPASS `1602A` black backpack with `A0/A1/A2` open) and `0x27` (`PCF8574`)** at boot with **zero I²C traffic** when no screen is attached (and pauses I²C writes during active stepper pulses so motion stays jitter-free).

> [!CAUTION]
> **REQUIRED `BSS138` 3.3V↔5V Bi-Directional I²C Level Shifter:** Standard `1602A` I²C backpacks have onboard **`472` (`4.7 kΩ`) SMD pull-up resistors tied to `5V VCC`**. **NEVER wire a 5V-powered `1602` backpack's `SDA`/`SCL` directly to ESP32 `GPIO 4`/`GPIO 5`** — feeding 5V pull-ups into 3.3V ESP32 GPIOs stresses or damages the ESP32! Always route `SDA`/`SCL` through a 4-channel **`BSS138` bi-directional I²C level shifter**.

| Signal | ESP32 Side (`3.3V` LV) | `BSS138` Level Shifter | `1602A` Backpack Side (`5.0V` HV) | Notes |
|---|---|---|---|---|
| **Logic Reference** | `3V3` | `LV` | *(LV side only)* | 3.3V reference for ESP32 I²C lines |
| **LCD Power** | `+5.0V_LOGIC` (`MP1584EN` `OUT+`) | `HV` | **`VCC`** | Do NOT power 1602 LCD backlight from ESP32 `3V3` pin |
| **Ground** | Star `GND` | `GND` (both sides) | **`GND`** | Common Star Ground |
| **I²C Data (`SDA`)** | **`GPIO 4`** | `LV1 ↔ HV1` | **`SDA`** | Auto-probes `0x3F` then `0x27` @ `100 kHz` (`20 ms` timeout) |
| **I²C Clock (`SCL`)** | **`GPIO 5`** | `LV2 ↔ HV2` | **`SCL`** | `GPIO 5` boot strapping default is HIGH, matching I²C idle HIGH |

- **Bench Setup Tips:** Keep the black **`LED` backlight jumper** installed on the backpack header. If the screen lights up blank or shows solid top-row blocks on first boot, slowly turn the **blue `3362` contrast trimpot** on the back until text snaps into sharp focus.
- **Status & Remote API:** Detected screens appear in `GET /status` under `"display"` (`detected`, `type: "lcd1602_i2c"`, `address: "0x3f"` or `"0x27"`, `sda_pin: 4`, `scl_pin: 5`), and OrbitScan Studio can push custom 2-line ASCII messages via authenticated `POST /display` (`{"line1", "line2", "backlight", "ttl_s"}`).
- **Privacy:** The address of the rig stays hidden until you press the Start button twice. You can turn this off in Studio, in the rig card under **Screen on the rig**.

### Optional Color Screen with a Knob

The rig can also use the color screen of a **Creality Ender 3 V2**. It shows how the scan is going, and you can use the rig with its knob. The page [Ender 3 V2](https://github.com/hone1er/orbitscan-screens/tree/main/screens/ender3-v2) has pictures and help if something does not work. It is part of [orbitscan-screens](https://github.com/hone1er/orbitscan-screens), where more screens can be added.

| Screen | ESP32 | Notes |
|---|---|---|
| `5V` | `+5.0V_LOGIC` | |
| `GND` | Star `GND` | |
| `DIN` | `GPIO 33` | Through `1 kΩ` |
| `DOUT` | `GPIO 32` | Through `1 kΩ` |
| `ENT` (pressing the knob) | `GPIO 27` | Through `1 kΩ`. Same pin as the Start button. You can connect both, and then both do the same |
| `A` and `B` (turning the knob) | `GPIO 4` and `GPIO 5` | Each through `1 kΩ`. Without them you can only start and stop a scan |

> [!CAUTION]
> Connect only `5V` and `GND` first, and measure `DOUT`, `ENT`, `A` and `B` against `GND`. If one of them shows 5 V, do not connect it: it would damage the ESP32.

- **Only with a NEMA 17 turntable.** On Compact Standard the ULN2003 needs `GPIO 32` and `GPIO 33`.
- **The menu or a `1602A`.** Both use `GPIO 4` and `GPIO 5`, so a rig has one or the other.
- **Knob:** turning it moves the highlight, and pressing it selects what is highlighted. Holding it always stops the motors.
- **Main page:** choose **Start scan**, **Menu** or the box with the Wi-Fi. While the rig moves or scans, there is only **Stop**.
- **Menu:** set the number of photos, move the table and the arm, switch the light ring, pair a phone, and change the settings of the screen and the rig.
- **Pair phone:** shows a QR code. Point the camera of a phone at it, and Studio opens there. The code works once and for two minutes. The rig can only show one if you allow it in Studio, in the rig card under **Screen on the rig**. For the first rig that you connect, this is already switched on. [SECURITY.md](../../SECURITY.md) says who can get in this way.
- **Setting up the Wi-Fi:** when the rig has its own Wi-Fi, choose **Show code** to join it with a phone.
- **Number of photos:** counts for scans you start at the rig. When you move the arm by hand, Studio's own setting counts.
- **Privacy:** the Wi-Fi name, the address and the setup password stay hidden. Choose the box with the Wi-Fi to see them for 20 seconds. You can turn this off in the menu or in Studio, next to the choice of the screen.
- **Remote API:** `GET /status` shows the screen under `"display"` (`type`, `answered`, `privacy_mode`, `knob_counts`), the number of photos as `"scan_photos"` (`0` means as set in Studio) and the key for sealing pairing codes as `"pairing_key"`. Studio sends a sealed code with `POST /pairing-code`.

### KW11-3Z 15.0° Elevation Home Microswitch (`SW2`) Wiring
1. Hold the **`KW11-3Z`** microswitch with the **lever hinge on the left** and solder tabs pointing down: the three tabs from left to right are **`COM`** (Common), **`NO`** (Normally Open — center tab), and **`NC`** (Normally Closed — leave unconnected). Always confirm against the tiny letters molded on the switch body.
2. Wire **`COM` → Black Star `GND`**.
3. Wire **`NO` → ESP32 `GPIO 14`** (`INPUT_PULLUP` enabled in firmware — reads `HIGH` when open and snaps `LOW` cleanly when the elevation arm reaches the `15.0°` home stop).
4. Solder or bridge **`C4` (`100 nF` / `0.1 µF` ceramic disc marked `104`, non-polarized)** directly between **`GPIO 14`** and **`GND`** as close to the ESP32 header as possible to suppress stepper PWM / EMI false triggers on the homing line.
5. Verify with a multimeter in continuity mode before power-on: `COM ↔ NO` should read **OPEN (`OL`)** when the lever is relaxed and **SHORT (`< 1 Ω`)** when depressed.

### Step-by-Step BIGTREETECH TMC2209 (V1.3 & v1.2) `Vref` Calibration & Stepper Coil ID

![BIGTREETECH TMC2209 V1.3/V1.2 Pinout, Vref Probe Points & Stepper Coil Pair Identification](visual_tmc2209_vref_and_coils.png)

Both **BIGTREETECH TMC2209 V1.3** and **v1.2** stepsticks use **`Rsense = 0.11 Ω`** (`R110`) sense resistors, where RMS motor phase current in standalone mode is:

```text
Irms ≈ Vref / 1.414 ≈ Vref × 0.71      (equivalently, Vref ≈ Irms × 1.414)
```

> **HARDWARE REVISION & PINOUT NOTES:**
> - **Physical Orientation:** On BIGTREETECH TMC2209 V1.3 and v1.2 looking top-down at the component side, the tiny **brass `Vref` trimpot is at the `EN` / `VM` end** (opposite `DIR` / logic `GND`). Always double-check the white silkscreen printed on the underside of your carrier before inserting or powering 12V!
> - **BTT V1.3 vs v1.2 `PDN_UART` Pin (Elevation Driver #2 ONLY):** On **BTT TMC2209 V1.3**, pins 4 and 5 are factory-bridged together as `PDN/UART` (either pin 4 or pin 5 works; verify continuity if unsure). On **v1.2**, pin 4 is `PDN_UART` (pin 5 may be bridged via bottom pad). Wiring **`TMC2209 #2 PDN_UART → 3V3`** disables automatic standstill current drop so the heavy MG20 elevation arm holds full torque between photos and never sags.
> - **Heatsink Clearance:** Stick the aluminum heatsink squarely on the black IC package (or top thermal pad on V1.3) — ensure it never touches the metal pin headers or `Vref` trimpot!
> - **SAFETY WARNING:** Always set `Vref` with the **NEMA 17 motor cables UNPLUGGED**, and **NEVER plug or unplug stepper motor coils while `12V VMOT` is live** (instant TMC2209 driver damage!).

#### Exact `Vref` Targets by Motor Model (`Rsense = 0.11 Ω`)

| Axis & Motor Model | Body Length / Rated Current | Target `Vref` | Resulting `Irms` | Notes |
|---|---|---|---|---|
| **Elevation #2 — `17HS19-1684S-MG20`** (20:1) | `L = 48 mm` · `1.68 A` | **`1.35–1.45 V`** | `~0.95–1.03 A` | ~60% rated (~4.7–5.1 N·m at arm). Wire **`PDN_UART → 3V3`** + fit heatsink! |
| **Elevation #2 — `17HS15-1584S-MG20`** (20:1) | `L = 39 mm` · `1.58 A` | **`1.30–1.35 V`** | `~0.92–0.96 A` | Same MG20 20:1 faceplate (`Ø25 mm` pilot, `4× M4` on `Ø35 mm`). Wire **`PDN_UART → 3V3`** + fit heatsink! |
| **Turntable #1 — Standard `1.8°` NEMA 17** | `L = 40–48 mm` · `1.2–1.7 A` | **`0.85–1.00 V`** | `~0.60–0.71 A` | Cool, whisper-quiet StealthChop2 through `5.125:1` gear ratio. |
| **Turntable #1 — Repurposed Ender 3 / Creality `42-34`** | `L = 34 mm` · `0.84–1.0 A` | **`0.80–0.90 V`** | `~0.57–0.64 A` | **WARNING:** Creality 6-pin JST-PH cables cross the middle pair (**pins `1–4` = Coil A, `3–6` = Coil B**). Always verify pairs with a multimeter in `Ω` mode! |

#### Calibration Procedure
1. **Disconnect both NEMA 17 4-pin harnesses** from TMC2209 #1 and TMC2209 #2, and confirm `U4` (`MP1584EN`) already measures **`5.00 V ± 0.10 V`** under no load.
2. **Power logic (`3V3 VIO` + `GND`)** (and `12V VMOT` only after verifying `C2` & `C3` polarity — white negative stripe to `GND_M`!). Ensure heatsinks are firmly adhered to both TMC2209s with clean pin clearance.
3. Set your digital multimeter to **DC Volts (`2 V` or `20 V` range)** and clip the **black probe** solidly to Star **`GND`**.
4. **Calibrate TMC2209 #1 (Turntable):** Touch the **red probe** to the brass `Vref` trimpot screw (or `VREF` via) on `U2`. Adjust gently with a ceramic/insulated screwdriver to **`0.85–1.00 V`** (or **`0.80–0.90 V`** for a repurposed **Ender 3 / Creality `42-34`**).
5. **Calibrate TMC2209 #2 (Elevation MG20):** Move the **red probe** to the brass `Vref` trimpot screw on `U3`. Adjust slowly to **`1.35–1.45 V`** (`17HS19-1684S-MG20`) or **`1.30–1.35 V`** (`17HS15-1584S-MG20`). Confirm **`PDN_UART → 3V3`** is wired on TMC2209 #2.
6. **Verify Motor Coil Pairs (`Ω` Mode, Motor Unplugged):** Probe any two motor leads — **`~1–5 Ω`** = one coil pair (wire to **`1A/1B`**); **`OL`** = different coils. The remaining two leads (`~1–5 Ω`) wire to **`2A/2B`**. (Typical STEPPERONLINE 4-wire colors: `Black + Green` = Coil A, `Red + Blue` = Coil B — always confirm with multimeter, especially on repurposed Creality/Ender 3 6-pin JST-PH harnesses!)
7. **Power OFF completely** (unplug the `12V 5A` PSU and wait **5 seconds** for `C1`/`C2`/`C3` to discharge).
8. Plug in both NEMA 17 motor harnesses (`Coil A → 1A/1B`, `Coil B → 2A/2B`), confirm **`VIO = MS1 = MS2 = 3.3V`** on both drivers + **`PDN_UART = 3.3V`** on TMC #2, confirm **USB-C is unplugged**, and power on!

### MANDATORY First-Home Direction Check (No Phone Mounted!)

> **CRITICAL SAFETY CHECK:** NEMA 17 coil-pair polarity is a 50/50 coin flip across wire harnesses. A 5 N·m planetary gearbox seeking in the wrong direction will drive UP past 65° and damage printed yoke parts instead of stalling like a hobby servo. **Always run this 5-second direction check before your very first Home!**

1. **Remove your iPhone** from the cradle and keep one hand near **Stop** (or the `12V` `DC-022` barrel plug).
2. Confirm `/api/status` reports `home_switch` flipping cleanly when you gently press the `KW11-3Z` lever by hand before commanding any motion.
3. In OrbitScan Studio's *Arm Home Required* banner (or Connections modal), click **`Test -2° Probe`** (sends `POST /api/rig/jog {"arm_probe_deg": -2.0}` → firmware `POST /move {"arm_probe_deg": -2.0}`, strictly bounded to `±3°` per call and `±6°` net at `3°/s`, never marks the arm homed). Note that regular `POST /move {"arm_deg": ...}` is locked with **`HTTP 409 Conflict`** until homed, and `POST /stop` holds `ELEV_EN` (`GPIO 13`) energized so the arm never drops!
4. Watch the XL U-yoke carefully:
   - **Moves DOWN toward the 15.0° `KW11-3Z` switch:** Direction is **CORRECT!** Click **`Home Arm Now`** (the very first homing seek after boot or config change runs gently at `3°/s` for extra safety).
   - **Moves UP away from the switch:** Direction is **REVERSED!** Fix it in one of two ways:
     1. **Software (zero rewiring):** Toggle **`Invert Elevation Direction` (`elev_dir_invert`)** in OrbitScan Studio Connections (or check *Invert Elevation Stepper Direction* in SoftAP `/setup` — guarded by `confirm_hardware: true` and saved in NVS), then re-run **`Test -2° Probe`** to verify downward travel!
     2. **Hardware:** Unplug the `12V 5A` PSU completely (wait 5 s), swap one motor coil pair (`1A ↔ 1B` on TMC2209 #2), power back on, and re-run **`Test -2° Probe`**.

---

## Phase 1 — Part Prep & 3D Print Checklist

The parts are in [`cad/motorized_rig/stl/`](../../cad/motorized_rig/stl/) (Compact, 1202 g) and [`cad/autorig_xl/stl/`](../../cad/autorig_xl/stl/) (XL, 3310 g). The shopping lists are in [the Compact BOM](../../cad/motorized_rig/BOM_AND_WIRING.md) and [the XL BOM](../../cad/autorig_xl/BOM_AND_WIRING.md). Every part fits a **220 × 220 mm** bed and prints without supports.

- **Slicer settings:** PLA or PETG · `0.20 mm` layers · `4` walls · `20%` gyroid infill · supports off.
- **Pre-Printed Orientations:** Leave every STL in its exported orientation (`02_geared_platter.stl` and `12_electronics_pod_lid.stl` are intentionally pre-flipped upside-down for a glass-flat top finish and zero overhangs).
- **Quick Cleanup:** Trim any tiny elephant's-foot brim from the 82T/16T gear teeth and the glide ring groove so the platter turns freely.

### Hardware & Tools on Your Bench (Compact Builds)
- **Microcontroller:** **ESP32-WROOM-32 DevKitC** (do **NOT** use an ESP32-WROVER module — WROVER reserves `GPIO 16` & `17` for onboard PSRAM).
- **Motor & Servo Specs:** Standard uses `28BYJ-48 (5V) + ULN2003`; Silent Pro uses a standard **`1.8°` (200 steps/rev) NEMA 17** (or repurposed **Creality / Ender 3 `42-34`**) + **BIGTREETECH TMC2209 V1.3 / v1.2** (do **not** use a `0.9°` motor without editing `STEPS_PER_REV_NEMA17`) + **`R9` `10 kΩ` pull-up resistor** (`EN → 3.3V VIO`) + **`C2` `100 µF 25V` decoupling cap** across TMC2209 `VMOT`/`GND_M`. Compact elevation arm uses **DS3225-270** or **DS3235-270** (match `SERVO_TRAVEL_DEG = 270.0f` in firmware!).
- **Power & Capacitors (Compact):**
  - **Compact Standard:** `6.0V 5A` DC adapter + **`DC-022`** panel-mount jack (`Ø11.6 mm` bore) + `MP1584EN` 5.0V 2A buck (adjustable or fixed-5V) + **`C1` `2200 µF ≥16V` (25V preferred)** low-ESR cap on the **6.0V servo rail ONLY**.
  - **Compact Silent Pro:** `12V 3A` DC adapter + **`DC-022`** panel-mount jack (`Ø11.6 mm` bore) + **`XL4015` 5A buck** (set to `6.00V` — do not use a 3A LM2596 against DS3225/35 stall current!) + `MP1584EN` 5.0V 2A buck + **`C1` `2200 µF ≥16V` (25V preferred)** on the **6.0V servo rail ONLY** + **`C2` `100 µF 25V`** right at TMC2209 `VMOT`/`GND_M`.
- **Tools:** 2.5 mm & 3.0 mm hex keys (M3/M4), small insulated/ceramic flathead screwdriver (buck converter trim pots & TMC2209 `Vref`), **digital multimeter** (required!), wire strippers, optional soldering iron (for `DC-022`/`KW11-3Z` tabs or optional brass heat-set inserts), and Wago 221-415 5-way lever nuts.
- **Wire Gauges:** **`20 AWG`** stranded silicone wire for main power bus (`+12V`, `+6.0V`, Star `GND`), **`22 AWG`** for `5V VIN` and stepper motor coils, and **`22–26 AWG`** DuPont / stranded hookup wire for ESP32 logic signals.

---

## Phase 2 — Mechanical Assembly

Build the rig with the print guide for your kit. It lists every printed part, pin and screw, and the order to fit them:

- **XL (520 mm):** [`xl_motorized/PRINT_GUIDE.md`](../../cad/print_plates/xl_motorized/PRINT_GUIDE.md), or [`xl_upgrade/PRINT_GUIDE.md`](../../cad/print_plates/xl_upgrade/PRINT_GUIDE.md) if you already built the manual kit
- **Compact (202 mm):** [`compact_motorized/PRINT_GUIDE.md`](../../cad/print_plates/compact_motorized/PRINT_GUIDE.md), or [`compact_upgrade/PRINT_GUIDE.md`](../../cad/print_plates/compact_upgrade/PRINT_GUIDE.md) if you already built the manual kit

In a kit download, it is `PRINT_GUIDE.md` at the top of the folder. Four points matter for the wiring:

1. **Fit the turntable motor before the platter.** The platter covers its screws.
2. **Compact kits: leave the servo horn off the servo shaft** until the servo has power and sits at `20°` (Phase 6).
3. **Take the printed tilt lock pins out before you power the motors.** They are only for holding the arm by hand.
4. Mount the **`DC-022` barrel jack** (`Ø11.6 mm` bore on pod `+X` wall) and snap the **Ø12 mm start button (`SW1`)** into lid `12_electronics_pod_lid.stl`, but **leave the lid off** until Phases 3 to 5 are done. It closes with `4× M3×8 mm`.

---

## Phase 3 — Pre-Wiring Multimeter, Vref & Firmware Prep (DO THIS FIRST!)

> **CRITICAL SAFETY RULES:**
> 1. **NEVER connect an unverified buck converter directly to your ESP32 or servo!**
> 2. **NEVER plug USB-C and external `5.0V VIN` into an ESP32 DevKitC clone at the same time** unless you have verified an onboard VBUS protection Schottky diode — always unplug DC power before flashing over USB-C, and unplug USB-C before plugging in the `DC-022` barrel jack!

### 3A. Verify / Trim Buck Converter Output Voltages (No Load Attached!)
1. Connect **ONLY** your DC power supply (`12V 5A` for XL, `12V 3A` for Silent Pro, or `6.0V 5A` for Standard) to the `IN+` and `IN−` terminals of each buck converter (nothing connected to `OUT+`/`OUT−` yet).
2. Set your multimeter to **DC Volts (`20 V` range)** and probe `OUT+` (red) and `OUT−` (black).
3. Adjust (or verify, for fixed-5V / jumper-selectable `MP1584EN` boards):
   - **Compact Silent Pro Buck #1 (`XL4015` 5A → Servo):** exact **`6.00 V`** (acceptable: `5.95–6.05 V`)
   - **All Builds (`MP1584EN` → ESP32 Logic):** exact **`5.00 V`** (acceptable: **`5.00 V ± 0.10 V`**, ideally `4.95–5.05 V`)
4. **Unplug the DC wall adapter!**

### 3B. Flash ESP32 & Configure Rig Variant Over USB BEFORE Applying 12V!
1. With main DC power **UNPLUGGED**, connect the bare **ESP32-WROOM-32** to your computer via USB-C and flash `firmware/esp32_orbitscan_rig` (`pio run -t upload`).
2. Open the Serial Monitor (`115200 baud`). On first boot (no saved Wi-Fi SSID), the ESP32 starts its WPA2-protected **`OrbitScan-Rig-Setup`** Wi-Fi portal and prints the per-device WPA2 password (`OrbitScan-XXXXXX`).
3. Join **`OrbitScan-Rig-Setup`** from your phone, open **`http://192.168.4.1`**, enter your Wi-Fi credentials, and select your exact hardware profile **now** so it is saved in flash BEFORE 12V motor power is ever applied:
   - **AutoRig XL Dual-Stepper:** select **`NEMA 17 (1.8°) + TMC2209`** + **`AutoRig XL (MG20 20:1)`** (`elev_mode = "stepper"`, `elevation_gear_ratio = 20.0`, `confirm_hardware: true`).
   - **Compact Silent Pro:** select **`NEMA 17 (1.8°) + TMC2209`** + **`Servo`**.
   - **Compact Standard:** keep **`28BYJ-48 + ULN2003`** + **`Servo`**.
4. Unplug USB-C before wiring the ESP32 into the pod.

### 3C. Compact Silent Pro: Tune TMC2209 `Vref` (~0.80–0.90 V)
On **BIGTREETECH TMC2209 V1.3 / v1.2** stepsticks (`Rsense = 0.11 Ω`), RMS motor current follows **`Irms ≈ Vref / 1.414 ≈ Vref × 0.71`**:
1. Power the TMC2209 `VIO` (`3.3V` + `GND`) with the NEMA 17 motor **unplugged** and `VMOT` (`12V`) off (or apply `12V` only after checking `C2` polarity with motor disconnected).
2. Place your multimeter black probe on `GND` and carefully touch the red probe to the **brass `Vref` potentiometer** (located at the `EN`/`VM` end of BTT V1.3/v1.2) using a ceramic/insulated screwdriver.
3. Adjust **`Vref` to `~0.80–0.90 V`** (`Irms ≈ 0.57–0.64 A` — cool, whisper-quiet, ideal for both standard `1.8°` NEMA 17 and repurposed **Ender 3 / Creality `42-34`** motors through the `5.125:1` gear reduction!). Never exceed `1.1 V` without active cooling.
4. Power off completely (wait 5 s), verify motor coil pairs with a multimeter in `Ω` mode, then plug in the NEMA 17 4-wire cable (never plug/unplug NEMA 17 coils while `12V VMOT` is live!).

---

## Phase 4 — Compact Color-Coded Wiring Checklist

*(Building AutoRig XL? Use the [AutoRig XL GPIO Pin Map](#autorig-xl-exact-gpio-pin-map-esp32-wroom-32-not-wrover) above instead!)*

Follow the exact ESP32-WROOM-32 v0.2.0 GPIO pin map below (matches `firmware/esp32_orbitscan_rig/src/main.cpp` 100%):

| ESP32-WROOM-32 Pin | Function | Compact Silent Pro Target | Compact Standard Target | Wire Color |
|---|---|---|---|---|
| `5V / VIN` | 5.0 V Regulated Input | Buck #2 `MP1584EN` `+5.0V` | `MP1584EN` `+5.0V` | Red (`20–22 AWG`) |
| `3V3` | 3.3 V Logic Reference | TMC2209 `VIO` + `MS1` + `MS2` + `R9 10kΩ` (**NOT 5V!**) | *(unused)* | Violet / Yellow (`22–26 AWG`) |
| `GND` | Common Star Ground | Wago 221-415 Star GND Hub | Wago 221-415 Star GND Hub | Black (`20–22 AWG`) |
| `GPIO 26` | Stepper Ch 1 | TMC2209 `STEP` | ULN2003 `IN1` | Blue (`22–26 AWG`) |
| `GPIO 25` | Stepper Ch 2 | TMC2209 `DIR` | ULN2003 `IN2` | Green (`22–26 AWG`) |
| `GPIO 23` | **Dedicated TMC2209 EN** | TMC2209 `EN` (+ `R9 10kΩ` pull-up to `3V3`) | *(unused — held HIGH)* | Cyan (`22–26 AWG`) |
| `GPIO 33` | ULN2003 Ch 3 | Optional [color screen](#optional-color-screen-with-a-knob) `DIN` | ULN2003 `IN3` | Cyan (`22–26 AWG`) |
| `GPIO 32` | ULN2003 Ch 4 | Optional color screen `DOUT` | ULN2003 `IN4` | Yellow (`22–26 AWG`) |
| `GPIO 18` | Elevation Servo PWM | DS3235/DS3225 Signal (Orange) | DS3235/DS3225 Signal (Orange) | Purple (`22–26 AWG`) |
| `GPIO 27` | **Start Scan Button** | `SW1` Pin 1 (`Pin 2 → GND`) | `SW1` Pin 1 (`Pin 2 → GND`) | Teal (`22–26 AWG`) |
| `GPIO 16/17/19/21` | Optional 4-LED Ring *(boots OFF)* | 5mm LEDs: `1kΩ → 2N2222A`; 1W LEDs: `AO3400/IRLB8721` + `100kΩ` gate pull-downs + separate 5V rail | Same | Green (`26 AWG`) |
| `GPIO 4` / `GPIO 5` | Optional **1602A I²C LCD** (`0x3F`/`0x27` auto) | `SDA`/`SCL` **via `BSS138` 3.3V↔5V level shifter** (`VCC → +5.0V`, never 5V pull-ups direct to ESP32!) | Same | Cyan (`26 AWG`) |

### Final Double-Check Before Power-On (All Builds)
- [ ] **All Black Grounds Connected:** Power supply `−` (`DC-022` sleeve), Buck `GND`, Capacitor `−` (white stripe!), ESP32 `GND`, Driver `GND` (both `GND` & `GND_M` on every TMC2209), Servo Brown `GND` (Compact) or `KW11-3Z` `COM` + `C4` (XL), and Start Button `Pin 2` all meet at your Wago 221-415 Star Ground hub.
- [ ] **Capacitor Polarity & Voltage Rating Verified:**
  - **AutoRig XL:** `C1` (`470 µF 16V`) on `+5.0V_LOGIC`, `C2` & `C3` (`100 µF 25V`) right at TMC2209 #1/#2 `VMOT`/`GND_M` (white stripe `−` → `GND`), `C4` (`100 nF` marked `104`) across `GPIO 14`/`GND`.
  - **Compact:** `C1` (`2200 µF ≥16V`, 25V preferred) across **6.0V servo rail ONLY** (white stripe `−` → Black GND); on Silent Pro, `C2` (`100 µF 25V`) right at TMC2209 `VMOT`/`GND_M`.
- [ ] **TMC2209 Safety Check (XL & Silent Pro):** `EN` goes to **`GPIO 23`** (`R1`/`R9 10 kΩ → 3V3`) and on XL TMC #2 `EN` goes to **`GPIO 13`** (`R2 10 kΩ → 3V3`); `VIO`, `MS1`, and `MS2` go to **`3V3`** (NEVER `5V`!); on XL TMC #2, **`PDN_UART → 3V3`** is wired; `Vref` verified; motor coil pairs verified in `Ω` mode and firmly plugged in.
- [ ] **Compact Standard ULN2003 Check:** 5V jumper on ULN2003 is installed, and board is powered from **`5.0V`** (not `6.0V`).
- [ ] **USB-C Unplugged:** Confirm USB-C cable is disconnected from ESP32 before plugging in the `DC-022` barrel jack!

---

## Phase 5 — First Power-On Smoke Test

1. Make sure the elevation arm is free to move, **no phone is mounted**, and **USB-C is unplugged**, then plug in the DC wall adapter (`12V 5A` XL, `12V 3A` Silent Pro, or `6.0V 5A` Standard).
2. **Pass criteria:**
   - Nothing gets hot, no buzzing, no smell.
   - Photometric 4-LED ring stays **OFF** (`led_mask = 0x00`) at boot so startup current stays minimal.
   - Both TMC2209 `EN` pins (`GPIO 23` & `GPIO 13`) are driven **HIGH** (disabled) as the very first hardware pin operation in `setup()`, so steppers stay completely silent and cool at idle.
   - On Compact, the elevation servo stays calm (firmware waits until first commanded move to attach!).
3. Tap the **physical Ø12 mm Start Scan button** on the pod lid — the ESP32 onboard blue LED (`GPIO 2`) should double-blink immediately!

---

## Phase 6 — Connect in OrbitScan Studio & First 360° Scan

1. Your rig connects automatically to the Wi-Fi network you configured in Phase 3B (if you ever need to reconfigure Wi-Fi or motor type later, **hold the physical `GPIO 27` Start Button for ≥ 2 seconds while powering on** to re-enter the WPA2-protected `OrbitScan-Rig-Setup` portal — transient router outages will never drop the rig into an open AP!).
2. Open **OrbitScan Studio** → **Connections** → click **`Auto-Discover LAN Rigs`**.
3. Your rig appears automatically as **`http://orbitscan-rig.local`** (`FW v0.2.0 · Physical Button Armed`).
4. **AutoRig XL:** Complete the [MANDATORY First-Home Direction Check](#mandatory-first-home-direction-check-no-phone-mounted) (`Test -2° Probe` with **no phone mounted**), then click **Home Arm Now**.
   **Compact:** Click **Home**, bolt the 25T horn onto the servo with the cradle arm at `20°`.
5. Screw on `12_electronics_pod_lid.stl` (`4× M3×8 mm`), mount your iPhone, and tap your physical **Start Scan** button to run your first hands-free 360° scan!
