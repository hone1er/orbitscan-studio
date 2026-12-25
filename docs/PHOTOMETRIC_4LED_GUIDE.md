# OrbitScan 4-LED Photometric Stereo Ring — Hardware & Wiring Guide

> [!WARNING]
> **Hardware Status — Active WIP (Not Yet Physically Bench-Tested):** ESP32 4-LED GPIO control (`GPIO 16/17/19/21`), LED sequence scheduling, and the Metal / Python photometric stereo solvers are implemented and unit-tested in software, **but the physical 4-LED ring circuit has not yet been bench-tested on real hardware.** Verify rail voltages, transistor/MOSFET polarity, and resistor wattage with a multimeter before powering on.

Photometric stereo recovers fine surface normals, embossed text, shallow bevels, and micro-relief on **smooth single-color plastic parts** (such as matte/satin PLA or resin) by photographing the part from a fixed viewpoint under **four oblique directional light sources** illuminated one at a time.

---

## 1. ESP32 GPIO Pinout (`WROOM-32` Only!)

Firmware (`firmware/esp32_orbitscan_rig/src/config.h`) drives four active-HIGH digital outputs (`PIN_LEDS[4] = {16, 17, 19, 21}`), defaulting strictly to **`0x00` (all OFF)** at boot:

| Channel | Bitmask | ESP32 GPIO | Ring Position | Azimuth (Overhead View) |
|---|---|---|---|---|
| `LED_TOP` | `0x01` (bit 0) | **`GPIO 16`** | Top (12 o'clock) | `0°` |
| `LED_RIGHT` | `0x02` (bit 1) | **`GPIO 17`** | Right (3 o'clock) | `90°` |
| `LED_BOT` | `0x04` (bit 2) | **`GPIO 19`** | Bottom (6 o'clock) | `180°` |
| `LED_LEFT` | `0x08` (bit 3) | **`GPIO 21`** | Left (9 o'clock) | `270°` |

> [!CAUTION]
> **Use ESP32-WROOM-32 — NOT ESP32-WROVER:** ESP32-WROVER modules reserve `GPIO 16` and `GPIO 17` internally for onboard PSRAM. Connecting LED drivers to `GPIO 16`/`17` on a WROVER board will crash the MCU or cause unstable boot behavior.

---

## 2. Driver Circuit Options (Never Drive LEDs Directly from GPIO!)

ESP32 GPIOs are `3.3 V` logic outputs rated for `≤ 12 mA` continuous. Always use a low-side transistor or logic-level MOSFET switch per channel, sharing a common star ground (`GND`) with the ESP32:

### Option A — Low-Current `5 mm` High-CRI White LEDs (`20–60 mA` per channel)
- **Switch:** General-purpose NPN BJT (**`2N2222A`** or **`S8050`**), emitter → `GND`, collector → LED cathode + series resistor, base ← ESP32 GPIO via a **`1 kΩ` base resistor** (plus optional `100 kΩ` base-to-`GND` pull-down).
- **Series Current-Limiting Resistor (`5 V` rail):**
  $$R = \frac{V_{\text{supply}} - V_f - V_{CE(\text{sat})}}{I_f}$$
  - Example for a `3.2 V`, `20 mA` white `5 mm` LED on `5.0 V`: `R ≈ (5.0 - 3.2 - 0.2) / 0.020 = 80 Ω` → use **`82 Ω` or `100 Ω` (`1/4 W`)**.
  - For 2–3 `5 mm` LEDs in parallel per quadrant, give **each** LED its own individual series resistor so current stays balanced.

### Option B — High-Output `1 W – 3 W` White Star LEDs or `5 V / 12 V` Strip Segments
- **Switch:** Logic-level N-channel MOSFET (**`AO3400`** SOT-23 or **`IRLB8721`** TO-220 — low `R_DS(on)` at `3.3 V` gate drive; avoid high-threshold MOSFETs like `IRF540` that barely turn on at `3.3 V`!).
- **Gate Network (Mandatory):**
  - **`220 Ω`** series resistor from ESP32 `GPIO` → MOSFET `Gate` (limits switching rush current).
  - **`100 kΩ`** pull-down resistor from MOSFET `Gate` → **`GND`** (keeps LEDs guaranteed OFF during ESP32 reset / high-impedance boot).
- **Power & Current Limiting:**
  - **`5 V` / `12 V` LED Strip Segments:** Cuttable strips already include onboard SMD resistors; power `12 V` strip segments directly from the **`12 V` DC input rail** (never the ESP32 `5 V` buck!).
  - **`1 W` Star LED (`V_f ≈ 3.3 V`, `I_f ≈ 300–350 mA`):** Prefer a small constant-current LED driver module (PWM/EN input) or a **`5.6 Ω`–`6.8 Ω` (`2 W`+)** wirewound resistor on `5 V` with an aluminum heatsink. For `3 W` (`700 mA`), **always** use a dedicated constant-current driver powered from `12 V` and heatsink the star PCB.

---

## 3. One-Hot `popcount <= 1` 5 V-Rail Brownout Safety

- Photometric stereo illuminates **only one quadrant at a time** (`mask ∈ {0x01, 0x02, 0x04, 0x08}`, i.e. **`popcount(mask) <= 1`**), returning to `0x00` between views.
- Enforcing `popcount <= 1` keeps peak current draw bounded to a **single channel** so powering low/mid-current LEDs off the `5 V` rail will not droop or brown out the ESP32-WROOM-32.
- If you install `1 W–3 W` star LEDs or `12 V` LED strips, feed LED anode power from the **`12 V` main supply** (or a separate dedicated `5 V` buck) rather than sharing the ESP32's `MP1584EN` logic rail.

---

## 4. Optical Mounting & Room Setup

1. **`20° – 35°` Oblique Grazing Elevation:** Mount the four LEDs symmetrically at `90°` azimuth intervals (`TOP`/`RIGHT`/`BOT`/`LEFT`) aimed down at the turntable center at **`20°–35°` elevation** above the platter plane. Too steep (`> 50°`) flattens micro-relief; too shallow (`< 15°`) casts harsh occluded shadows across the part.
2. **Diffuse, Consistent Color Temperature:** Use matched high-CRI (`90+`) neutral white (`4000 K – 5000 K`) LEDs. Lightly frosted diffuser caps soften harsh specular dots on glossy PLA.
3. **Dim Ambient Room (Critical!):** Photometric stereo assumes each frame is lit predominantly by its single active quadrant. Close blinds and switch off bright overhead lamps or ring lights during the 4-LED capture pass so ambient room light does not wash out directional shading.
4. **Lock Phone Exposure & White Balance:** Use manual ISO/shutter/WB lock in `orbitscan-ios` so all 4 directional shots at a given viewpoint share identical exposure.

---

## 5. Bench Bring-Up & Verification (No Phone Mounted)

1. Complete the power-rail checks in [`docs/BENCH_COMMISSIONING.md`](BENCH_COMMISSIONING.md) first (ESP32 USB-C unplugged while `12 V` DC is connected).
2. Confirm all 4 LEDs stay **OFF** (`0x00`) immediately after power-on and reset.
3. Toggle one channel at a time via the rig API (verifying physical quadrant matches bit order and measuring `5.00 V` rail stability under load):
   ```bash
   # Cycle TOP (1) -> RIGHT (2) -> BOT (4) -> LEFT (8) -> OFF (0)
   curl -X POST http://<rig-ip>/leds -H "Content-Type: application/json" -d '{"mask": 1}'
   curl -X POST http://<rig-ip>/leds -H "Content-Type: application/json" -d '{"mask": 2}'
   curl -X POST http://<rig-ip>/leds -H "Content-Type: application/json" -d '{"mask": 4}'
   curl -X POST http://<rig-ip>/leds -H "Content-Type: application/json" -d '{"mask": 8}'
   curl -X POST http://<rig-ip>/leds -H "Content-Type: application/json" -d '{"mask": 0}'
   ```
4. Check `GET http://<rig-ip>/status` reports `"led_mask": 0` when idle, then run a 4-LED pass from Studio (`POST /api/sessions/{id}/photometric-stereo`).

---

## Related Guides

- **Capture Modes & Dual-Color Plate Calibration:** [`docs/CALIBRATION_AND_CAPTURE_GUIDE.md`](CALIBRATION_AND_CAPTURE_GUIDE.md)
- **Full Bench Commissioning Checklist:** [`docs/BENCH_COMMISSIONING.md`](BENCH_COMMISSIONING.md)
- **Wiring Schematics & Pinout Diagrams:** [`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`](wiring/ASSEMBLY_AND_WIRING_GUIDE.md)
