# OrbitScan AutoRig Compact (v0.2) — Motorized ESP32 Scanner BOM & Wiring

> [!WARNING]
> **Hardware Status — Active Work in Progress (Not Yet Physically Bench-Tested):** All CAD parts pass automated watertightness and `0.000 mm³` kinematic collision audits, firmware compiles cleanly with hardware safety interlocks, and simulations pass — **however, the physical motorized rig and electronics have not yet been physically assembled or bench-tested on real hardware.** Treat this hardware build as an early open-hardware prototype: verify every buck converter voltage and TMC2209 `Vref` with a multimeter before connecting components, double-check wiring polarity, and test all motion without a phone mounted first.

The standard motorized kit is 28 printed pieces. Every file fits a **220 × 220 mm** bed and prints without supports. The frame, platter and arm are joined by printed pins that are in the kit. Only the motors, their screws and the electronics are bought. The part list, plates and assembly steps are in the [print guide](../print_plates/compact_motorized/PRINT_GUIDE.md).

> **Suggested Studio CMF Print Palette:** Matte Obsidian Charcoal (`01`, `04a`, `04b`, `04c`, `05c`, `06`, `07`), Satin Titanium Gray (`05a`, `05b`, `12`, `13`, `14`), Matte Ceramic Off-White (`02`), and Anodized Teal accent (`05d`, `10`, `11`) — or all Matte Charcoal PLA for zero stray reflections!

## Complete Hardware & Electronics BOM (Reconciled Totals)

| Component | Standard Build (28BYJ-48 + DS3225/35) | Silent Pro Build (1.8° NEMA 17 + TMC2209 + DS3225/35) | Est. Cost (Std / Pro) |
|---|---|---|---|
| **3D Printed Parts** | 28 pieces, about **1202 g** with the parts for both turntable motors. Leave out `01c`, `03b` and `09` for this build. | Same kit. Leave out `03a` for this build. | about $22 |
| **Microcontroller** | **ESP32-WROOM-32 DevKitC** (USB-C; do **not** use WROVER — reserves GPIO 16/17 for PSRAM!) | Same | $5.00 |
| **Physical Start Scan Button** | **1× Ø12 mm Panel-Mount Momentary Push Button** (NO SPST, e.g., PBS-33B w/ M12 locknut, mounts into `12_electronics_pod_lid.stl` 45° bezel) | Same | $1.50 |
| **Turntable Stepper + Driver** | `28BYJ-48` (5V) + `ULN2003` (`03a` double-D pinion) | **`1.8°` NEMA 17** (200 steps/rev, 5 mm D-shaft — do not use 0.9°; repurposed **Ender 3 / Creality `42-34`** works at `Vref 0.80–0.90 V` — verify crossed 6-pin JST-PH coil pairs in `Ω` mode!) + **BIGTREETECH `TMC2209` V1.3 / v1.2** (1/16 StealthChop2, `Rsense = 0.11 Ω`) + **`R9` `10 kΩ`** pull-up (`EN → 3V3`) + **`C2` `100 µF 25V`** decoupling cap across `VMOT`/`GND_M` | $3.00 / $14.50 |
| **Elevation Servo** | **DS3225-270 (25 kg)** or **DS3235-270 (35 kg)** @ **6.0 V** + 25T aluminum round disc horn | Same (DS3225-270 / DS3235-270 @ **6.0 V**) | $14.00 |
| **Power Supply & Caps (Brownout-Proof)** | **6.0 V 5 A** DC adapter + **5.0 V 2 A `MP1584EN` buck** (adjustable or fixed-5V — verify `5.00 V ± 0.10 V` no-load!) + **`C1` `2200 µF ≥16 V` (25 V preferred)** low-ESR cap on **6.0 V servo rail ONLY** + **`DC-022`** panel-mount `5.5×2.1 mm` jack (`Ø11.6 mm` pod bore) + `20–22 AWG` power / `22–26 AWG` signal wire | **12 V 3 A** DC adapter + **`XL4015` 5 A buck** (6.00 V servo rail — not 3 A LM2596!) + **5.0 V 2 A `MP1584EN` buck** (ESP32, `5.00 V ± 0.10 V`) + **`C1` `2200 µF ≥16 V` (25 V preferred, 6.0 V rail ONLY)** + **`DC-022`** panel-mount `5.5×2.1 mm` jack (`Ø11.6 mm` pod bore) + wire | $13.50 / $18.00 |
| **Bearings and phone clips** | None to buy. The glide ring `15`, bushings `16` and phone clips `19` are printed. Optional: 10 adhesive rubber feet, 10–12 mm. | Same | $0 |
| **Screws** (the frame uses printed pins) | 4× M3×20 socket head (shroud `13` and plate `01b`), 2× M3×10 flat head + nut (28BYJ-48), 4× M3×25 + nut (servo and cap `14`), 4× M3×16 (servo horn), 2× M4×20 + nut (pod `07`), 4× M3×8 (lid `12`). Optional light ring `11`: 4× M4×35 + nut. | Same, but 4× M3×16 flat head (NEMA 17 through `01b` and `01c`) in place of the M3×10 | about $4 |
| **Total** | **~$41** without filament | **~$57** without filament | |
| **+ Optional Optics & Studio Prep Kit** | Cross-polarized ring light + 52 mm CPL ($28), 4-LED photometric kit ($4.50), matte black velvet + washable scan spray + cardstock + calipers + putty ($27) | Same | +$60 *(+$48 if you own calipers)* |
| **+ Optional 1602A I²C Status LCD** | `1602A` `16×2` LCD w/ `PCF8574A` (`0x3F`) / `PCF8574` (`0x27`) backpack + **`BSS138` 3.3V↔5V I²C level shifter** (`GPIO 4` SDA / `GPIO 5` SCL; auto-detected at boot) | Same | +$5.50 |
| **+ Optional Color Screen with a Knob** | Not possible: the `ULN2003` uses its pins | Screen of a **Creality Ender 3 V2** with its cable + 5× `1 kΩ` ¼W resistors ([wiring](../../docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md#optional-color-screen-with-a-knob)) | +$40, or $0 from an old printer |
| **Total with the optics kit** | **~$101** without filament | **~$117** without filament | |

## Brownout-Proof Power Rails & ESP32-WROOM-32 Wiring (FW v0.2.0)

> **Illustrated Step-by-Step Build & Wiring Diagrams:**
> - **[Complete Assembly & Wiring Walkthrough (`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`)](../../docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md)** — plain-English mechanical assembly order, multimeter buck check, TMC2209 `Vref` tuning, smoke test & phone Wi-Fi setup.
> - **[Interactive Diagram Viewer (`docs/wiring/wiring_viewer.html`)](../../docs/wiring/wiring_viewer.html)** — zoomable tab switcher across all 10 sheets (AutoRig XL, Compact Silent Pro, Compact Standard, plus 4 physical bench reference cards).
> - **Physical Bench Reference Cards:** [ESP32 Pinout Map](../../docs/wiring/visual_esp32_pinout_map.png) · [TMC2209 V1.3/v1.2 `Vref` & Coils](../../docs/wiring/visual_tmc2209_vref_and_coils.png) · [Buck, Caps, Switches & `DC-022`](../../docs/wiring/visual_power_buck_and_switches.png) · [6-Step Safe Bring-Up](../../docs/wiring/visual_bench_bringup_steps.png)
> - **Want to start without motors?** Print the [manual standard kit](../print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) (934 g). It needs nothing bought, and its frame, platter and arm are the same parts as in this kit.
> - **Beginner Visual Guides:** [Silent Pro 1.8° NEMA 17 (`PNG`)](../../docs/wiring/beginner_wiring_silent_pro.png) · [Standard 28BYJ-48 (`PNG`)](../../docs/wiring/beginner_wiring_standard.png)
> - **Engineering Schematics (KiCad / IEEE):** [Silent Pro 1.8° NEMA 17 (`SVG` / `PNG`)](../../docs/wiring/schematic_silent_pro_nema17.png) · [Standard 28BYJ-48 (`SVG` / `PNG`)](../../docs/wiring/schematic_standard_28byj48.png)

> **Safety Notes:**
> - **Multimeter First:** Always trim `XL4015` to `6.00 V` and verify/trim `MP1584EN` (adjustable or fixed-5V) to **`5.00 V ± 0.10 V`** under no load before connecting boards.
> - **No Simultaneous USB + VIN:** Unplug DC power before connecting USB-C to an ESP32 DevKitC clone (unless verified to have an onboard VBUS protection diode), and unplug USB-C before powering the DC jack.
> - **Capacitors:** Wire `C1` (`2200 µF ≥16 V`, 25 V preferred) across the **6.0 V servo rail ONLY**; on Silent Pro, wire `C2` (`100 µF 25 V`) right across TMC2209 `VMOT`/`GND`.
> - **1W Photometric LEDs:** Firmware boots with all 4 LEDs **OFF (`0x00`)**. For 5 mm LEDs use `2N2222A` + `1 kΩ`/`100 Ω`; for high-power **1W LEDs**, use a **separate 5 V rail** and logic-level N-MOSFETs (`AO3400` or `IRLB8721`) with **`100 kΩ` gate-to-GND pull-down resistors** so floating boot GPIOs never turn LEDs on.
> - **Optional 1602A I²C LCD (`GPIO 4` SDA / `GPIO 5` SCL):** Auto-detects `0x3F` (`PCF8574A`) and `0x27` (`PCF8574`) at boot (zero I²C writes if absent). Because the backpack's `4.7 kΩ` (`472`) pull-up resistors are tied to **`5V VCC`**, **ALWAYS wire `SDA`/`SCL` through a `BSS138` 3.3V↔5V bi-directional I²C level shifter** (`LV=3V3`, `HV=5V`) — never connect 5V pull-ups straight to ESP32 3.3V GPIOs!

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
  ESP32 GPIO 4 / 5 ---------> [BSS138 3.3V<->5V Shifter] ---> Opt. 1602A I2C LCD SDA/SCL (5V VCC; 0x3F/0x27 auto)

  [Option A: 28BYJ-48 + ULN2003 (MOTOR_TYPE 0)]
  ESP32 GPIO 26/25/33/32 ---> ULN2003 IN1 / IN2 / IN3 / IN4

  [Option B: 1.8° NEMA 17 + TMC2209 V1.3/v1.2 (MOTOR_TYPE 1 — tune Vref ≈ 0.80–0.90V & set NEMA17 via USB BEFORE 12V!)]
  ESP32 GPIO 26 / 25 / 23 --> TMC2209 STEP / DIR / EN (dedicated GPIO 23 + R9 10kΩ pull-up EN -> 3V3!)
  ESP32 3V3             ----> TMC2209 VIO + MS1 + MS2 (3.3V logic & 1/16 microstepping — NEVER 5V!)
```

## Physical Start Scan Button & Safe WPA2 SoftAP Setup (Firmware v0.2.0)

- **Short Press (`< 1.2 s`)**: Increments `button_trigger_seq`, sets `pending_action = "start_scan"`, double-blinks the onboard LED, and pushes a non-blocking HTTP(S) POST to OrbitScan Studio (`/api/rig/button-trigger`).
- **Long Press (`>= 1.5 s`)**: Immediately cuts turntable stepper coils (drives `GPIO 23` HIGH on Silent Pro / zeroes ULN2003 coils on Standard), safely parks/homes the elevation servo, and emits `pending_action = "abort_scan"`.
- **Safe WPA2 Captive Portal (`OrbitScan-Rig-Setup` at `http://192.168.4.1`)**: Launches **only** on first boot (no SSID in NVS) OR when **holding the physical GPIO 27 button for ≥ 2 seconds during power-on** (never drops into an open AP on transient Wi-Fi router outages — retries STA with backoff instead). Protected by a per-device WPA2 password (`OrbitScan-XXXXXX`, logged on USB Serial at 115200 baud). Submitting a blank token never clears an existing `X-OrbitScan-Token`. Once on Wi-Fi, the rig advertises `http://orbitscan-rig.local` via mDNS for 1-click Auto-Discovery in OrbitScan Studio.
