# OrbitScan AutoRig ESP32 — Signed LAN OTA & `min_spiffs.csv` Flashing Guide

> **License:** `AGPL-3.0-or-later` · **Hardware Status:** AutoRig XL (minus optional 4-LED ring) is physically bench-tested (early prototype); AutoRig Compact & 4-LED ring remain WIP (not yet physically bench-tested). Follow every electrical and motion interlock below before flashing.

---

## 1. Mandatory One-Time USB-C Flash (`min_spiffs.csv`)

`platformio.ini` uses **`board_build.partitions = min_spiffs.csv`**, providing **two `1.96 MB` (`0x1E0000`) OTA app slots** (`app0` and `app1`) instead of Arduino-ESP32's smaller `default.csv` (`1.31 MB`) slots.

> [!CAUTION]
> **Partition tables CANNOT be changed over OTA!** Every rig previously flashed with `default.csv` **must** receive **one USB-C serial flash** (`pio run -t upload`) with `min_spiffs.csv` before using signed LAN OTA.

### Hard Electrical & Mechanical Safety Rules
1. **NEVER plug USB-C while external `12V` / `6V` DC or `5V VIN` motor power is connected** to an ESP32 DevKitC clone (prevents USB-C + `5V VIN` back-feeding). Unplug the `DC-022` barrel jack and wait 5 seconds before plugging USB-C; unplug USB-C before re-applying DC power.
2. **Phone OFF cradle & elevation arm parked (`<= 22°`):** Always remove your phone and park the elevation arm before flashing over USB-C or triggering LAN OTA.
3. **Fail-Closed Default:** Stock builds ship **without** a compiled OTA public key, so `POST /ota` refuses requests with `HTTP 503` until you generate your own offline ECDSA P-256 keypair and compile your public key into the firmware.

---

## 2. Generate Offline ECDSA P-256 Keys (Never Commit Private Keys!)

Generate keys **outside** this git repository:

```bash
python3 tools/sign_firmware.py keygen --out-dir /path/outside/repo/orbitscan-ota-keys
```

This creates:
- `ota_private_key.pem` (`0600`) — keep strictly offline; **never commit or copy into the repo**.
- `ota_public_key.pem` — used with `tools/sign_firmware.py verify`.
- `ota_public_key.h` — copy **only** this public header to `firmware/esp32_orbitscan_rig/include/ota_public_key.h` (gitignored) before your one-time USB-C flash (`pio run -t upload`).

---

## 3. Sign a Firmware Release & Verify Locally

Bump `ORBITSCAN_FW_VERSION_CODE` monotonically (must be strictly greater than the running `fw_version_code` for anti-rollback!) and build:

```bash
cd firmware/esp32_orbitscan_rig
pio run
python3 ../../tools/sign_firmware.py sign \
  --firmware .pio/build/esp32dev/firmware.bin \
  --private-key /path/outside/repo/orbitscan-ota-keys/ota_private_key.pem \
  --version 0.2.1 \
  --version-code 201 \
  --out-manifest /tmp/firmware_0.2.1.manifest.json

python3 ../../tools/sign_firmware.py verify \
  --firmware .pio/build/esp32dev/firmware.bin \
  --manifest /tmp/firmware_0.2.1.manifest.json \
  --public-key /path/outside/repo/orbitscan-ota-keys/ota_public_key.pem \
  --current-version-code 200
```

Canonical signing payload:
```text
orbitscan-ota-v1|<version_code>|<version>|<size_bytes>|<sha256_hex_lowercase>
```

---

## 4. `POST /ota` HTTP Contract & Dual-Slot Automatic Rollback

- **Endpoint:** `POST http://<rig>/ota` (`multipart/form-data`, file part `firmware`)
- **Required Headers:**
  - `X-OrbitScan-Token: <configured-rig-auth-token>` (open-LAN unauthenticated OTA is always refused with `401`)
  - `X-OrbitScan-Confirm-Hardware: true` (confirms USB-C unplugged, phone OFF cradle, arm parked)
  - `X-OrbitScan-OTA-Version-Code: <uint32>` (must be strictly `> current fw_version_code`)
  - `X-OrbitScan-OTA-Version: <semver>`
  - `X-OrbitScan-OTA-Size: <uint32 bytes>` (`1 .. 1,966,080`)
  - `X-OrbitScan-OTA-SHA256: <64 lowercase hex chars>`
  - `X-OrbitScan-OTA-Signature: <hex-encoded ASN.1 DER ECDSA P-256 signature>`
- **Pre-Flash & Post-Stream Gates:**
  - `503`: No compiled ECDSA P-256 public key (fail-closed)
  - `401`: Auth token not configured or invalid
  - `400`: Missing `confirm_hardware=true`, rollback `version_code <= current`, oversized/empty image, invalid ECDSA P-256 signature (checked **before** erasing flash!), or SHA-256 mismatch (aborts `Update.abort()` before activation; `ELEV_EN` remains held!)
  - `409`: Motors/homing active or elevation arm not parked (`> 22°`)
- **Dual-Slot Automatic Rollback:** After rebooting into the new slot, `main.cpp` calls `diagnosticsConfirmBootValid()` (`esp_ota_mark_app_valid_cancel_rollback()`) **only after** `GPIO 23`/`13` EN-high boot safety pins, NVS/I²C/Wi-Fi, Task Watchdog, and the HTTP server initialize cleanly. Any boot crash or watchdog reset before that point automatically rolls back to the previous working OTA slot.
