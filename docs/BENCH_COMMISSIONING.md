# OrbitScan AutoRig — Bench Commissioning Guide (Compact & XL)

> [!WARNING]
> **Hardware Status — AutoRig XL Bench-Tested (Minus 4-LED Ring); Compact & 4-LED Ring Pending:** **AutoRig XL (motorized dual-stepper build, minus the optional 4-LED photometric stereo ring)** has been **physically built & bench-tested** as an early prototype (v2 refinements in progress). **AutoRig Compact (202 mm)** and the **optional 4-LED ring** pass watertight STL reload, `0.000 mm³` kinematic collision checks, firmware compilation, and software simulations, **not yet physically bench-tested.** Do not skip a single electrical or mechanical safety check below.

This commissioning checklist covers safe first bring-up for **AutoRig Compact (202 mm)** and **AutoRig XL (450 mm)**, from bare-board flashing through multimeter rail verification, switch/LCD checks, motion probes, and signed ECDSA P-256 LAN OTA setup.

---

## 1. Mandatory Pre-Power Gate (STOP Before Applying Power)

Confirm **both** conditions before touching USB-C or DC power:

1. **ESP32 USB-C Unplugged vs. External DC Power (Never Both Together):**
   - **NEVER** plug USB-C into an ESP32-WROOM-32 DevKitC while external `12 V` / `6 V` DC or `5 V VIN` power is connected (prevents back-feeding `5 V` between your Mac's USB-C port and the buck rail).
   - Unplug the `DC-022` barrel jack and wait **5 seconds** before plugging USB-C. Unplug USB-C completely before applying `12 V` / `6 V` DC power.
2. **iPhone OFF Cradle & Elevation Arm Parked (`≤ 22°`):**
   - Keep your iPhone **completely out of the cradle** for every power-on check, firmware flash, `-2°` direction probe, and first homing seek.
   - Rest or park the elevation arm at the low stop (`≤ 22°`) and remove both printed manual tilt lock pins before enabling motor power.

---

## 2. Mandatory One-Time USB-C Flash (`min_spiffs.csv`)

The modular ESP32 firmware uses `board_build.partitions = min_spiffs.csv` (two `1.96 MB` OTA slots). Because ESP32 partition tables cannot be changed over OTA, every board **must** receive **one USB-C serial flash** before using signed LAN OTA:

1. Disconnect the `DC-022` power jack (ESP32 powered **only** by USB-C, ideally before plugging into the carrier board).
2. *(Optional, required to enable LAN OTA)* Generate your offline ECDSA P-256 keypair outside the repo and copy **only** the public header (`ota_public_key.h`) into `firmware/esp32_orbitscan_rig/include/` — see Section 8 below and [`firmware/esp32_orbitscan_rig/OTA_FLASHING.md`](../firmware/esp32_orbitscan_rig/OTA_FLASHING.md).
3. Flash over USB-C:
   ```bash
   cd firmware/esp32_orbitscan_rig
   pio run -t upload
   ```
4. Verify boot safety pins in serial output (`GPIO 23` turntable `EN` and `GPIO 13` elevation `EN` driven `HIGH` at boot, LEDs `OFF`), then **unplug USB-C** before moving to DC power tests.

---

## 3. Power Rail & Buck Converter Multimeter Checks (Motors Unplugged!)

Perform all checks with **ESP32 unplugged**, **TMC2209 drivers/motors unplugged**, and **USB-C disconnected**:

1. **DC Input Polarity (`DC-022`):** Confirm center-positive `12.0 V` (`12 V 5 A` for XL Dual-Stepper or `12 V 3 A` for Compact Silent Pro; `6.0 V 5 A` for Compact Standard 28BYJ-48).
2. **ESP32 Logic Buck (`MP1584EN` → `5.00 V ± 0.10 V`):**
   - Power the `MP1584EN` buck from your `12 V` supply with **no load** attached.
   - Measure `VOUT` to `GND` with a digital multimeter and adjust the trimpot to **`5.00 V ± 0.10 V`** (verify `C1 470 µF ≥ 16 V` polarity before connecting).
   - **Never** connect `5 V` to TMC2209 `VIO` (logic supply must be `3.3 V` from ESP32 `3V3`).
3. **Compact Servo Buck Only (`XL4015` → `6.00 V ± 0.10 V`):**
   - AutoRig Compact builds only: trim the `XL4015` servo rail to **`6.00 V ± 0.10 V`** and verify `2200 µF ≥ 16 V` bulk cap polarity. *(AutoRig XL has NO 6 V buck and NO servo.)*
4. **TMC2209 `Vref` Calibration (Stepper Cables Unplugged!):**
   - With `12 V` VMOT (`C2`/`C3 100 µF 25 V`) and `3.3 V` `VIO` present and motors unplugged, measure DC volts between `GND` and the brass `Vref` trimpot:
     - **Turntable TMC2209 #1 (NEMA 17):** `Vref = 0.85 V – 1.00 V` (`I_rms ≈ 0.60 – 0.70 A`)
     - **XL Elevation TMC2209 #2 (`MG20 20:1`):** `Vref = 1.20 V – 1.40 V` (`I_rms ≈ 0.85 – 1.00 A`); confirm **`PDN_UART → 3V3`** so standstill holding current stays active and `R1`/`R2 10 kΩ` pull-ups hold `EN` high at boot.
   - **Power OFF completely** and wait 5 seconds before plugging in any 4-pin stepper cable (never hot-plug steppers under `12 V`).

---

## 4. Switches & Continuity Checks (`KW11-3Z` & Start Button)

Verify with a multimeter in continuity (`Ω`) mode before powering on, then confirm live readings via `GET /status`:

- **XL `15.0°` Elevation Home Microswitch (`KW11-3Z` on `GPIO 14`):**
  - Wire **tab `1` (`COM`) → `GND`**, **tab `3` (`NO`) → `GPIO 14`**, and leave **tab `2` (`NC`) unconnected** *(always confirm against the molded `COM`/`NO`/`NC` markings on your switch batch with a multimeter: `COM ↔ NO` must read **OPEN** relaxed and **`< 1 Ω`** pressed)*.
  - Fit ceramic EMI filter capacitor **`C4` (`100 nF` / `0.1 µF`, marked `104`)** directly between `GPIO 14` and `GND` near the ESP32 header.
- **Physical Start-Scan Push Button (`SW1` on `GPIO 27`):**
  - Wire momentary normally-open switch between **`GPIO 27`** and **`GND`** (`INPUT_PULLUP`).
  - Verify continuity `< 1 Ω` only while pressed. Behavior: short press `< 1.2 s` starts scan / next ring, long press `≥ 1.5 s` triggers E-Stop (keeping `ELEV_EN` held in XL mode), hold `≥ 2 s` at boot launches WPA2 `OrbitScan-Rig-Setup` SoftAP.

---

## 5. Optional `1602A` (`16×2`) I²C LCD (`0x3F` / `0x27`)

- **Mandatory `BSS138` 3.3 V ↔ 5 V Bi-Directional Level Shifter:** Standard `1602A` backpacks include `4.7 kΩ` (`472`) pull-ups tied to `5 V`. **Never** connect `5 V` `SDA`/`SCL` directly to ESP32 `GPIO 4` / `GPIO 5`.
- Route ESP32 `GPIO 4` (`SDA`) and `GPIO 5` (`SCL`) through `BSS138` `LV1/LV2` (`LV = 3V3`, `HV = 5V`, shared `GND`) to the backpack `HV1/HV2`.
- Firmware auto-detects `0x3F` (`PCF8574A`) or `0x27` (`PCF8574`) at boot with zero I²C overhead when absent. Confirm `"display": {"detected": true, ...}` in `GET /status` and adjust the blue contrast pot on the backpack until text is crisp.

**Color screen with a knob instead** ([wiring](wiring/ASSEMBLY_AND_WIRING_GUIDE.md#optional-color-screen-with-a-knob)):

- Connect only `5V` and `GND` first. `DOUT`, `ENT`, `A` and `B` must not show 5 V against `GND`. Then connect them through `1 kΩ` each.
- After power-up the screen must change from its own logo to OrbitScan, and `GET /status` must show `"display": {"answered": true, ...}`.
- Turn the knob: with every click the highlight moves by one, and nothing else happens. Press it: the rig does what is highlighted.
- In the menu, choose **Move**, then **Go to start**. The screen must show **Stop** before anything moves. Press the knob: the rig stops at once. Try the same again, but hold the knob this time.
- Turn the knob while the rig moves: nothing happens, and nothing has changed when the rig stops.
- In the menu, choose **Pair phone**, and point the camera of a phone at the code: Studio opens on the phone, and the rig shows **Phone Paired!**

---

## 6. First-Motion Direction Probe, `3°/s` Home & `+360°` Backlash Check

Keep **no phone mounted** and keep one hand near **Stop** / the `12 V` DC plug:

1. **Configure Rig Profile (`confirm_hardware: true`):**
   - Join SoftAP `OrbitScan-Rig-Setup` (`http://192.168.4.1`) or configure in OrbitScan Studio (**Connections → Motorized Rig**), selecting your exact motor type and drive ratio (`Compact Servo 1:1`, or `AutoRig XL Planetary NEMA 17 · MG20 20:1` / `PG10 10:1` / `PG14 13.73:1`).
2. **Pre-Home `-2°` Elevation Direction Probe (AutoRig XL — Mandatory!):**
   - Confirm unhomed moves are blocked (`HTTP 409 Conflict`).
   - Run **`Test -2° Probe`** (`POST /move {"arm_probe_deg": -2.0}`, bounded to `±3°` at `3°/s`).
   - Verify the U-yoke tilts **DOWN** toward the `15.0°` `KW11-3Z` microswitch.
   - If it tilts **UP**: either power OFF completely and swap one coil pair (`1A ↔ 1B`), **or** toggle **`Invert Elevation Direction` (`elev_dir_invert: true`)** with `confirm_hardware: true`, then repeat the `-2°` probe until downward motion is confirmed.
3. **First `3°/s` Homing Seek:**
   - Trigger **`Home`** (`POST /home`). The first seek after boot/config creeps gently at **`3°/s`** (capped at `60°`), triggers `KW11-3Z` with `≥ 5 ms` debounce, backs off `3°`, fine-creeps to exact `15.0°`, enforces `[15.0°, 65.0°]` software limits, and parks at `20.0°`.
   - Test `POST /stop` (or long-press `GPIO 27`) and verify the XL arm stays energized (`ELEV_EN` held) without sagging.
4. **`+360°` Turntable Rotation & Backlash Check:**
   - Place a piece of painter's tape with a pencil index mark across the platter rim and stationary chassis.
   - Command a full **`+360°`** turntable rotation (`POST /move {"turntable_deg": 360.0}`) and inspect smooth S-curve acceleration, gear mesh, and roller tracking.
   - Verify the platter mark returns to the chassis index mark cleanly, then command **`0°`** to observe reverse backlash and confirm there is no binding or skipped steps before mounting a phone.

---

## 7. Offline ECDSA P-256 Firmware Signing & LAN OTA Workflow

Once the one-time USB-C `min_spiffs.csv` flash (with your compiled `ota_public_key.h`) is complete, future firmware updates can be pushed over authenticated LAN OTA with automatic dual-slot rollback:

1. **Generate keys strictly outside the git repository** (never commit `ota_private_key.pem`!):
   ```bash
   python3 tools/sign_firmware.py keygen --out-dir /path/outside/repo/orbitscan-ota-keys
   ```
   Copy **only** `ota_public_key.h` to `firmware/esp32_orbitscan_rig/include/ota_public_key.h` (gitignored) before your one-time USB-C flash.
2. **Build, sign, and verify each release locally** (bumping `ORBITSCAN_FW_VERSION_CODE` monotonically):
   ```bash
   cd firmware/esp32_orbitscan_rig && pio run
   python3 ../../tools/sign_firmware.py sign \
     --firmware .pio/build/esp32dev/firmware.bin \
     --private-key /path/outside/repo/orbitscan-ota-keys/ota_private_key.pem \
     --version 0.3.0 \
     --version-code 300 \
     --out-manifest /tmp/firmware_0.3.0.manifest.json

   python3 ../../tools/sign_firmware.py verify \
     --firmware .pio/build/esp32dev/firmware.bin \
     --manifest /tmp/firmware_0.3.0.manifest.json \
     --public-key /path/outside/repo/orbitscan-ota-keys/ota_public_key.pem \
     --current-version-code 200
   ```
3. **Upload via `POST http://<rig>/ota`** with `X-OrbitScan-Token`, `X-OrbitScan-Confirm-Hardware: true`, and the manifest version/size/SHA-256/signature headers — ensuring USB-C is unplugged, phone is off the cradle, and arm is parked (`≤ 22°`). See [`firmware/esp32_orbitscan_rig/OTA_FLASHING.md`](../firmware/esp32_orbitscan_rig/OTA_FLASHING.md) for the complete HTTP header table and rollback behavior.

---

## Related Guides

- **Illustrated Wiring Diagrams & Interactive Viewer:** [`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`](wiring/ASSEMBLY_AND_WIRING_GUIDE.md) · [`docs/wiring/wiring_viewer.html`](wiring/wiring_viewer.html)
- **Signed OTA & `min_spiffs.csv` Reference:** [`firmware/esp32_orbitscan_rig/OTA_FLASHING.md`](../firmware/esp32_orbitscan_rig/OTA_FLASHING.md)
- **Hardware Parts Lists:** [`HIGH_PRECISION_BUILD_PARTS.md`](../HIGH_PRECISION_BUILD_PARTS.md) · [`cad/motorized_rig/BOM_AND_WIRING.md`](../cad/motorized_rig/BOM_AND_WIRING.md) · [`cad/autorig_xl/BOM_AND_WIRING.md`](../cad/autorig_xl/BOM_AND_WIRING.md)
