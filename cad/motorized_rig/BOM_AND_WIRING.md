# OrbitScan AutoRig v3.0 — Studio Edition Motorized ESP32 Scanner BOM & Wiring

> [!WARNING]
> **Hardware Status — Active Work in Progress (Not Yet Physically Bench-Tested):** All CAD parts pass automated watertightness and `0.000 mm³` kinematic collision audits, firmware compiles cleanly with hardware safety interlocks, and simulations pass — **however, the physical motorized rig and electronics have not yet been physically assembled or bench-tested on real hardware.** Treat this hardware build as an early open-hardware prototype: verify every buck converter voltage and TMC2209 `Vref` with a multimeter before connecting components, double-check wiring polarity, and test all motion without a phone mounted first.

Fully audit-verified **Studio Edition** commercial desktop scanner chassis: **enclosed louvered electronics pod (`07` + `12`) with recessed Ø12.2 mm Start Scan button bezel** + **curved pinion & motor-bay safety shroud (`13`)** + **rear servo beauty cap (`14` with stepped 3.0 mm mounting-ear recess)** + **sculpted arch-topped coaxial gantry towers (`04b` / `04c` with 0°–60° elevation dial)** + **tapered ribbed U-yoke arms (`05a` / `05b`)** + **rounded-corner platter (`02` with 45° mat reveal V-groove)** + **bolt-on coaxial 4-LED Photometric Stereo & Ring-Light halo (`11`)**. Every STL (**23 files**) fits a **220 × 220 mm** bed, passes strict binary-STL reload watertightness, prints **100% support-free**, and has **`0.000 mm³` verified interference** across static fits, motors, DS3225/DS3235 Y-stackup & 2.5 mm ears + rear cap, Ø12 mm Start Scan button + M12 locknut + ESP32/driver PCBs, ball cage, cased iPhone 17 Pro Max, optical LED halo, and `0°–360° × 15°–65°` dynamic sweeps.

> **Suggested Studio CMF Print Palette:** Matte Obsidian Charcoal (`01`, `04a`, `04b`, `04c`, `05c`, `06`, `07`), Satin Titanium Gray (`05a`, `05b`, `12`, `13`, `14`), Matte Ceramic Off-White (`02`), and Anodized Teal accent (`05d`, `10`, `11`) — or all Matte Charcoal PLA for zero stray reflections!

## Complete Hardware & Electronics BOM (Reconciled Totals)

| Component | Standard Build (28BYJ-48 + DS3225/35) | Silent Pro Build (1.8° NEMA 17 + TMC2209 + DS3225/35) | Est. Cost (Std / Pro) |
|---|---|---|---|
| **3D Printed Parts** | **974.3 g** Matte PLA (`01`–`08`, `10`–`14`, 0% supports — fits 1 kg spool!) | + `01c` (6.8 g) + `03b` (3.8 g) + `09` 8× risers (47.3 g) = **1,028.3 g** total | $17.54 / $18.51 |
| **Microcontroller** | **ESP32-WROOM-32 DevKitC** (USB-C; do **not** use WROVER — reserves GPIO 16/17 for PSRAM!) | Same | $5.00 |
| **Physical Start Scan Button** | **1× Ø12 mm Panel-Mount Momentary Push Button** (NO SPST, e.g., PBS-33B w/ M12 locknut, mounts into `12_electronics_pod_lid.stl` 45° bezel) | Same | $1.50 |
| **Turntable Stepper + Driver** | `28BYJ-48` (5V) + `ULN2003` (`03a` double-D pinion) | **`1.8°` NEMA 17** (200 steps/rev, 5 mm D-shaft — do not use 0.9°) + **`TMC2209`** (1/16 StealthChop2) + **`10 kΩ`** pull-up (`EN → 3V3`) + **`C2` `100 µF 25V`** decoupling cap across `VMOT`/`GND` | $3.00 / $14.50 |
| **Elevation Servo** | **DS3225-270 (25 kg)** or **DS3235-270 (35 kg)** @ **6.0 V** + 25T aluminum round disc horn | Same (DS3225-270 / DS3235-270 @ **6.0 V**) | $14.00 |
| **Power Supply & Caps (Brownout-Proof)** | **6.0 V 5 A** DC adapter + **5.0 V 2 A `MP1584EN` buck** (feeds ESP32 `VIN` + ULN2003 at 5.00 V) + **`C1` `2200 µF ≥16 V` (25 V preferred)** low-ESR cap on **6.0 V servo rail ONLY** + DC barrel jack + 22 AWG/26 AWG wire | **12 V 3 A** DC adapter + **`XL4015` 5 A buck** (6.00 V servo rail — not 3 A LM2596!) + **5.0 V 2 A `MP1584EN` buck** (ESP32) + **`C1` `2200 µF ≥16 V` (25 V preferred, 6.0 V rail ONLY)** + DC barrel jack + wire | $13.50 / $18.00 |
| **Bearings, Balls, Pads & Straps** | **2× 608ZZ bearings** (turntable + `+Y` idler), 16× 6 mm Airsoft BBs (in `08_ball_cage`), 2× silicone retaining bands (cradle), 10× 10–12 mm adhesive silicone rubber feet | Same | $2.75 |
| **Fasteners (Verified Stackups)** | 1× **M8×45 mm** bolt + M8 locknut (`+Y` idler w/ `05d` Ø11.6 mm inner-race spacer), 4× **M4×25 mm** bolts + locknuts (base↔rails), 16× **M4×30 mm** bolts + locknuts (20 mm stacks: arms↔crossbar, lap, raised `06` cradle), 12× **M4×35 mm** bolts + locknuts (8× rails↔towers + 4× optical halo `11`), 2× **M4×20 mm** bolts + nuts (12 mm stack: `07` electronics pod — zero motor-bay protrusion), 4× **M3×10 mm** flat-head countersunk screws (`01b` stepper bridge plate — 100% flush under gears & shroud), 4× **M3×8 mm** screws (30 mm-tall pod lid `12`), 4× **M3×12 mm** screws (25T horn), **4× M3×20 mm** socket-head screws (countersunk 4.2 mm deep inside pinion shroud `13` → pedestal, zero platter contact!), **4× M3×25 mm** bolts + M3 locknuts (DS3225/DS3235 servo + rear cap `14` on `04b` w/ rear hex wrench pockets) | + **4× M3×16 mm** flat-head countersunk screws (NEMA 17 through `01b`+`01c` 13 mm stack) + **8× M4×65 mm** bolts + locknuts (8× 38 mm risers `09` incl. 2 rear stability feet) | $6.00 / $7.60 |
| **Core Motorized AutoRig v3.0 Total** | **~$63** *(~$46 excluding 1 kg PLA spool)* | **~$80** *(~$62 excluding 1 kg PLA spool)* | |
| **+ Optional Optics & Studio Prep Kit** | Cross-polarized ring light + 52 mm CPL ($28), 4-LED photometric kit ($4.50), matte black velvet + washable scan spray + cardstock + calipers + putty ($27) | Same | +$60 *(+$48 if you own calipers)* |
| **Complete High-Precision Station** | **~$123** *(~$106 excl. PLA)* | **~$140** *(~$122 excl. PLA)* | |

## Brownout-Proof Power Rails & ESP32-WROOM-32 Wiring (FW v3.0.0)

> **Illustrated Step-by-Step Build & Wiring Diagrams:**
> - **[Complete Assembly & Wiring Walkthrough (`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`)](../../docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md)** — plain-English mechanical assembly order, multimeter buck check, TMC2209 `Vref` tuning, smoke test & phone Wi-Fi setup.
> - **[Interactive Diagram Viewer (`docs/wiring/wiring_viewer.html`)](../../docs/wiring/wiring_viewer.html)** — zoomable tab switcher across all 6 guides (AutoRig XL Dual-Stepper, Compact Silent Pro, and Compact Standard).
> - **Want a `$0` Hardware Manual Test Build First?** `cad/motorized_rig/stl/` also includes 4 zero-hardware upgradeable manual parts (`15_zero_hw_glide_ring_r64.stl`, `16_zero_hw_608_bushing_x2.stl`, `17_manual_servo_bay_adapter.stl`, `18_manual_hardware_kit_zero_hw.stl` — 49 printable pins/clips incl. spare M8 snap pin at `<1.0%` PLA strain!) pre-packed in [`cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md`](../print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) (`882.0 g` PLA, 15°/30°/45°/60° locking phone arm, `+14.5 mm` USB-C desk clearance at 15°) that upgrade directly into this motorized rig later!
> - **Beginner Visual Guides:** [Silent Pro 1.8° NEMA 17 (`PNG`)](../../docs/wiring/beginner_wiring_silent_pro.png) · [Standard 28BYJ-48 (`PNG`)](../../docs/wiring/beginner_wiring_standard.png)
> - **Engineering Schematics (KiCad / IEEE):** [Silent Pro 1.8° NEMA 17 (`SVG` / `PNG`)](../../docs/wiring/schematic_silent_pro_nema17.png) · [Standard 28BYJ-48 (`SVG` / `PNG`)](../../docs/wiring/schematic_standard_28byj48.png)

> **Safety Notes:**
> - **Multimeter First:** Always trim `XL4015` to `6.00 V` and `MP1584EN` to `5.00 V` under no load before connecting boards.
> - **No Simultaneous USB + VIN:** Unplug DC power before connecting USB-C to an ESP32 DevKitC clone (unless verified to have an onboard VBUS protection diode), and unplug USB-C before powering the DC jack.
> - **Capacitors:** Wire `C1` (`2200 µF ≥16 V`, 25 V preferred) across the **6.0 V servo rail ONLY**; on Silent Pro, wire `C2` (`100 µF 25 V`) right across TMC2209 `VMOT`/`GND`.
> - **1W Photometric LEDs:** Firmware boots with all 4 LEDs **OFF (`0x00`)**. For 5 mm LEDs use `2N2222A` + `1 kΩ`/`100 Ω`; for high-power **1W LEDs**, use a **separate 5 V rail** and logic-level N-MOSFETs (`AO3400` or `IRLB8721`) with **`100 kΩ` gate-to-GND pull-down resistors** so floating boot GPIOs never turn LEDs on.

```text
  [Standard Power: 6.0V 5A DC Jack]
  6.0V 5A (+) --+---[C1: 2200µF >=16V/25V, 6V rail ONLY]---> DS3225/DS3235 Servo VCC (Red)
                +---> [MP1584EN 5.0V 2A Buck] -------------> ESP32 VIN (5.0V) + ULN2003 5V

  [Silent Pro Power: 12V 3A DC Jack]
  12V 3A (+) ---+---[C2: 100µF 25V at VMOT]----------------> TMC2209 VMOT (12V)
                +---> [XL4015 5A Buck @ 6.00V] --[C1 2200µF >=16V/25V]--> DS3225/35 Servo VCC
                +---> [MP1584EN 5.0V 2A Buck @ 5.00V] -----> ESP32 VIN (5.0V)

  DC Jack (-) --+---> Common Star GND (22 AWG) ------------> All Bucks / Caps(-) / ESP32 / Driver / Servo / Button

  [Shared Control GPIOs (ESP32-WROOM-32, not WROVER)]
  ESP32 GPIO 18         ----> DS3225 / DS3235 Servo PWM Signal (Orange/Yellow)
  ESP32 GPIO 27         ----> Start Scan Momentary Push Button Pin 1 (Pin 2 -> GND; INPUT_PULLUP)
  ESP32 GPIO 16/17/19/21 ---> Optional 4-LED Ring (Top/Right/Bottom/Left; boots OFF 0x00)

  [Option A: 28BYJ-48 + ULN2003 (MOTOR_TYPE 0)]
  ESP32 GPIO 26/25/33/32 ---> ULN2003 IN1 / IN2 / IN3 / IN4

  [Option B: 1.8° NEMA 17 + TMC2209 (MOTOR_TYPE 1 — tune Vref ≈ 0.80V & set NEMA17 via USB BEFORE 12V!)]
  ESP32 GPIO 26 / 25 / 23 --> TMC2209 STEP / DIR / EN (dedicated GPIO 23 + R9 10kΩ pull-up EN -> 3V3!)
  ESP32 3V3             ----> TMC2209 VIO + MS1 + MS2 (3.3V logic & 1/16 microstepping — NEVER 5V!)
```

## Physical Start Scan Button & Safe WPA2 SoftAP Setup (Firmware v3.0.0)

- **Short Press (`< 1.2 s`)**: Increments `button_trigger_seq`, sets `pending_action = "start_scan"`, double-blinks the onboard LED, and pushes a non-blocking HTTP(S) POST to OrbitScan Studio (`/api/rig/button-trigger`).
- **Long Press (`>= 1.5 s`)**: Immediately cuts stepper coils, drives `GPIO 23` HIGH, safely parks/homes the elevation servo, and emits `pending_action = "abort_scan"`.
- **Safe WPA2 Captive Portal (`OrbitScan-Rig-Setup` at `http://192.168.4.1`)**: Launches **only** on first boot (no SSID in NVS) OR when **holding the physical GPIO 27 button for ≥ 2 seconds during power-on** (never drops into an open AP on transient Wi-Fi router outages — retries STA with backoff instead). Protected by a per-device WPA2 password (`OrbitScan-XXXXXX`, logged on USB Serial at 115200 baud). Submitting a blank token never clears an existing `X-OrbitScan-Token`. Once on Wi-Fi, the rig advertises `http://orbitscan-rig.local` via mDNS for 1-click Auto-Discovery in OrbitScan Studio.
