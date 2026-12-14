<div align="center">

# OrbitScan Studio v3.0

### Open-Source Single-iPhone 3D Scanning, Motorized ESP32 Rigs (Up to **450 mm**) & CAD-Agnostic AI Mesh-to-CAD Studio

*Turn a single iPhone + a 3D-printable motorized turntable (**AutoRig XL 450 mm** or **AutoRig Compact 202 mm**) into a **true-millimeter reverse-engineering & AI Mesh-to-CAD workstation** (synthetic benchmark / target metrology accuracy: **±0.1–0.3 mm**) for lightweight plastic parts — from tiny brackets up to **450 mm motorcycle floorboards, fairings, trim panels, and housings**.*

[![Software License: AGPL v3](https://img.shields.io/badge/Software_License-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Hardware License: CERN-OHL-S v2](https://img.shields.io/badge/Hardware_License-CERN--OHL--S_v2-teal.svg)](HARDWARE_LICENSE)
[![iOS App License: MPL-2.0](https://img.shields.io/badge/iOS_Companion-MPL--2.0-purple.svg)](https://github.com/hone1er/orbitscan-ios)
[![CI](https://github.com/hone1er/orbitscan-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/hone1er/orbitscan-studio/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Sponsor](https://img.shields.io/badge/%E2%99%A5_Sponsor-ea4aaa.svg)](https://github.com/sponsors/hone1er)

<br />

<table>
  <tr>
    <td align="center" width="50%">
      <img src="cad/autorig_xl/autorig_xl_studio_front.png" alt="OrbitScan AutoRig XL (450 mm Large-Part Edition) — Front Studio Render" width="100%" />
      <br />
      <sub><strong>AutoRig XL — 450 mm Large-Part Edition</strong> — Ø520 mm modular 8-wedge platter, 4× perimeter 608ZZ rollers, coaxial All-Metal Planetary NEMA 17 (PG10 10:1, 3.0+ N·m) + 2nd TMC2209 + 15° home switch &amp; Landscape iPhone cradle (28 STLs, all ≤ 210 mm!)</sub>
    </td>
    <td align="center" width="50%">
      <img src="cad/motorized_rig/autorig_v3_studio_front.png" alt="OrbitScan AutoRig Compact v3.0 (202 mm Desktop Edition) — Front Studio Render" width="100%" />
      <br />
      <sub><strong>AutoRig Compact — 202 mm Desktop Edition</strong> — 23 support-free STLs (~962 g PLA, fits 1 spool), recessed Ø12 mm Start-Scan button &amp; coaxial 4-LED halo</sub>
    </td>
  </tr>
</table>

</div>

> [!WARNING]
> **Hardware Status — Active Work in Progress (Not Yet Physically Bench-Tested):** All AutoRig Compact (23 STLs) and AutoRig XL (28 STLs) CAD parts pass automated watertightness and `0.000 mm³` kinematic collision audits, ESP32 firmware compiles cleanly with hardware safety interlocks, and simulations pass — **however, the physical motorized rigs and electronics have not yet been physically assembled or bench-tested on real hardware.** Treat the motorized hardware as an early open-hardware prototype: verify every buck converter voltage and TMC2209 `Vref` with a multimeter before powering on, and always run the `-2°` elevation direction probe with **no phone mounted** before first homing.

---

## Why OrbitScan Studio?

Standard iPhone LiDAR apps upsample ~576 sparse laser dots into a 256×192 depth map (~5–15 mm error), melting away screw bosses, snap tabs, ribs, and chamfers on smooth plastic parts — while commercial large-format desktop scanners and scan-to-CAD suites cost thousands. **OrbitScan Studio** gives you the complete open-source pipeline locally with **zero cloud lock-in**:

- **Large-Part Scanning Up to 450 mm (AutoRig XL) on Standard 220×220+ Printers:** Scan long lightweight plastic parts (motorcycle floorboards, fairings, dashboard trim, housings up to **Ø450 mm**) using **28 modular support-free STLs** (`max 209.5 × 208.0 mm`) driven by a **coaxial all-metal planetary-geared NEMA 17 (`PG10` 10:1, 3.0+ N·m) + 2nd TMC2209 + `15°` home microswitch** (zero hobby servo, zero printed elevation gears, no 6 V buck needed!) — paired with a **3×3 tiled US Letter / A4 `xl_450` ArUco calibration mat** you can print at home!
- **CAD-Agnostic AI Mesh-to-CAD Studio & Universal MCP Server (`bin/orbitscan-mcp`):** Connect **Cloud AI** (`OpenAI`, `Anthropic Claude`, `Google Gemini`, `OpenRouter`, `Custom OpenAI`), **Local AI** (`Ollama`, `LM Studio`, `llama.cpp / vLLM` with live local model discovery), or **External AI Coding Agents** (`Claude Code`, `Codex`, `Gemini CLI`, `Cursor`, `Antigravity` via [`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md) + 1-click `mcp.json`) to reverse-engineer scans into parametric solids using **SolidCraft MCP, Autodesk Fusion 360, FreeCAD, OpenSCAD, Build123d / CadQuery, or any Custom MCP/CLI CAD tool**!
- **Multi-Printer Profile Registry & Live Print-Bed Fit Checking:** Select from **14 curated popular 3D printers** (Bambu Lab H2S / H2D / H2C / X1C / P1S / A1 / A1 Mini, Prusa MK4S / CORE One / XL, Creality Ender 3 / K1 Max / K2 Plus, Voron 2.4 350, Elegoo Neptune 4 Max, QIDI Plus4, Anycubic Kobra 3 Max) or **Custom** build dimensions, save your **Default Printer**, and see flat (`0°/90°`), `45°` diagonal, or split-to-print fit badges on every scan and CAD rebuild.
- **Native iOS Companion App (`orbitscan-ios`, MPL-2.0) OR Zero-Install Mobile Safari (`/phone`):** Shoot with our separate App-Store-compatible SwiftUI app ([`hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios) — 48 MP HEIF / ProRAW-paired HEIC, manual exposure/focus lock, LiDAR depth, `CMMotionManager` pitch/roll, QR & `.local`/LAN IP pairing + Bonjour browser) **or** scan instantly from iPhone Safari with zero app install!
- **True-Millimeter ArUco Metrology *(target ±0.1–0.3 mm in synthetic benchmarks)*:** Printable perimeter `DICT_5X5_250` calibration mats (`macro` 60 mm, `standard` 110 mm, `xl_450` 450 mm) + caliper-verified reference bars solve exact millimeter scale directly on the reconstructed 3D mesh via Umeyama SVD. *(Real-world accuracy depends on part finish, optics, and mat calibration.)*
- **Guided First-Run Onboarding & 3-Step Workflow:** Built-in 4-step **Onboarding Wizard** (`Hardware & Printer` → `Connect iPhone` → `AI Model & CAD Software` → `Ready to Scan`) and clean 3-step workspace bar (`1. Setup & Rig` → `2. Capture 360° Scan` → `3. AI Mesh → CAD`).

---

## AI Mesh-to-CAD Studio & Universal Agent Skills

OrbitScan Studio ships with a **deterministic, zero-GPU mesh analysis MCP server & CLI** ([`bin/orbitscan-mcp`](bin/orbitscan-mcp) / `backend/mcp_mesh_tools.py`) and a **universal reverse-engineering skills bundle** ([`skills/mesh-to-cad/`](skills/mesh-to-cad/)):

- **6 Deterministic Mesh Analysis & QA Tools** (see [`skills/mesh-to-cad/TOOLS.md`](skills/mesh-to-cad/TOOLS.md)):
  1. `inspect_scan_mesh` — watertightness, extents (mm), volume, centroid, principal axes, scale check
  2. `slice_cross_sections` — X/Y/Z planar slices with 2D contours & circular bore/boss detection
  3. `detect_primitive_features` — dominant planar faces/normals, wall-thickness estimate, holes/bosses, symmetry
  4. `compare_cad_to_scan` — ICP alignment & deviation audit (`mean`, `median`, `P95`, `P99`, `% within 0.25/0.50/1.00 mm`)
  5. `qa_printability` — watertightness, non-manifold edges, wall check, overhang %, and printer bed fit
  6. `render_comparison_views` — 4-view orthographic + isometric comparison PNG for visual self-critique
- **Use with ANY AI Model or External Coding Agent:**
  - Inside the **Mesh → CAD** tab: connect **Ollama / LM Studio (Local)**, **OpenAI / Anthropic / Gemini / OpenRouter (Cloud)**, or click **Copy Universal `mcp.json`** (`GET /api/cad-agent/mcp-config`) to drop OrbitScan's mesh tools + your CAD MCP server directly into **Claude Code, Codex, Gemini CLI, Cursor, or Antigravity** (see [`AGENTS.md`](AGENTS.md), [`CLAUDE.md`](CLAUDE.md), [`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md), and [`skills/mesh-to-cad/CAD_ADAPTERS.md`](skills/mesh-to-cad/CAD_ADAPTERS.md)).
- **Security by Design:** Mutating `/api/cad-agent/*` POST endpoints require loopback or `ORBITSCAN_API_TOKEN` (`HTTP 403` otherwise); executable paths are never accepted over HTTP; LLM-generated Python CAD execution is **OFF by default** (opt-in via `ORBITSCAN_ALLOW_CAD_CODE_EXEC=1` in an isolated stripped-env subprocess with timeout & POSIX RLIMITs); API keys are stored atomically (`0600`), never returned in `GET`, and cleared on provider/`base_url` change.

---

## Choose Your Hardware Rig: AutoRig XL (450 mm) vs. AutoRig Compact (202 mm)

Both rigs share the **exact same ESP32-WROOM-32 electronics pod, physical Start-Scan push button (GPIO 27), Mod 2.0 82T/16T turntable drive, stepper bridge, pinion shroud, and firmware v3.0.0** — just select **`AutoRig XL (Planetary NEMA 17 · 10:1)`** or **`Compact (Servo 1:1)`** in the Studio Connections modal or SoftAP setup form!

| Feature | **AutoRig XL (450 mm Large-Part Edition)** | **AutoRig Compact (202 mm Desktop Edition)** |
|---|---|---|
| **Clear Part Scan Zone** | **Ø450 mm** (floorboards, fairings, trim, housings) | **Ø110 mm** (`standard`) / **Ø60 mm** (`macro`) |
| **Platter Diameter & Support** | **Ø520 mm** (82T hub + 8× 45° dovetail wedges + **4× perimeter 608ZZ stabilizer rollers**) | **202 × 202 mm** (1-piece geared platter + 16-ball thrust cage) |
| **Elevation Drive & Durability** | **Coaxial All-Metal Planetary NEMA 17 (`PG10` 10:1 / `PG14` 14:1, 3.0+ N·m) + 2nd TMC2209 + `KW11-3Z` 15° home microswitch** *(zero hobby servo, zero printed elevation gears!)* | **1.0:1 direct-drive** DS3235 / DS3225-270 servo + 608ZZ idler tower |
| **Power Architecture** | **Simpler Single-Rail:** ONE `12 V 5 A (60 W)` PSU → 2× TMC2209 + ONE `5 V MP1584EN` buck *(NO 6 V buck, NO 2200 µF servo surge cap!)* | `6 V 5 A` PSU (Standard) or `12 V 3 A` + `XL4015` 6 V buck (Silent Pro) + `5 V` buck |
| **Camera Arm Radius & Cradle** | **`R = 415 mm`** 3-piece arms (keyed Ø8 mm D-shaft clamp) · **Landscape iPhone cradle** (`622 mm` HFOV on 1× wide; rotatable 90° Portrait) | **`R = 211 mm`** tapered ribbed arms · Portrait iPhone cradle |
| **Calibration Mat Preset** | **`xl_450`** (`24×` 26 mm ArUco markers, **3×3 Tiled Letter/A4 PDF** or `540×540 mm` Poster PDF) | **`standard`** or **`macro`** (single US Letter / A4 sheet) |
| **3D-Printable STLs & Bed Fit** | **28 STLs** (`40` pcs Standard; max `209.5 × 208.0 mm`, 0% supports — **fits all 220×220+ beds!**) | **23 STLs** (max `211.5 × 204.0 mm`, 0% supports — **fits all 220×220+ beds!**) |
| **Filament Weight (PLA)** | **`2,193.2 g`** Standard · **`2,239.3 g`** Dual-TMC2209 Silent Pro *(recommended)* | **`962.3 g`** Standard *(1 spool!)* · **`1,008.4 g`** Silent Pro |
| **Est. Core Rig Cost (incl. PLA)** | **~$120** Standard (`~$80` excl. PLA) · **~$134** Dual-TMC2209 Silent Pro (`~$94` excl. PLA) | **~$63** Standard (`~$46` excl. PLA) · **~$80** Silent Pro (`~$62` excl. PLA) |
| **Files & Interactive 3D View** | [`cad/autorig_xl/`](cad/autorig_xl/) · [BOM & Wiring](cad/autorig_xl/BOM_AND_WIRING.md) · [3D WebGL Sim](cad/autorig_xl/autorig_xl_animation.html) | [`cad/motorized_rig/`](cad/motorized_rig/) · [BOM & Wiring](cad/motorized_rig/BOM_AND_WIRING.md) · [3D WebGL Sim](cad/motorized_rig/autorig_animation.html) |
| **1-Click `.3mf` Print Plates** | [`xl_dual_stepper/`](cad/print_plates/xl_dual_stepper/PRINT_GUIDE.md) (`18` plates @ 220 mm · `11` @ H2D) · [`xl_standard/`](cad/print_plates/xl_standard/PRINT_GUIDE.md) | [`compact_silent_pro/`](cad/print_plates/compact_silent_pro/PRINT_GUIDE.md) (`7` plates @ 220 mm · `4` @ H2D) · [`compact_standard/`](cad/print_plates/compact_standard/PRINT_GUIDE.md) |

> **Easy Printing for Every Version ([`cad/print_plates/`](cad/print_plates/README.md)):** No need to hunt through individual STLs or manually duplicate `×2`/`×4`/`×8` parts! Every edition (`lazy_susan_bearing`, `lazy_susan_zero_hw`, `compact_standard`, `compact_silent_pro`, `xl_standard`, `xl_dual_stepper`) comes with **pre-arranged, support-free `.3mf` build plates** ready to drop into **Bambu Studio, OrcaSlicer, PrusaSlicer, or Cura**. Have a larger printer (e.g., Bambu H2D `325×320 mm` or P1S/X1C `256×256 mm`)? Click **Connections → Target 3D Printer → Download Kit (.zip)** in the OrbitScan Studio UI—or run `.venv/bin/python cad/build_print_plates.py --variant xl_dual_stepper --bed 325x320`—to auto-pack everything into the minimum plates for your exact bed!

---

## System Architecture

```mermaid
flowchart LR
    subgraph Rig["AutoRig XL (450 mm) / Compact (202 mm) Hardware (CERN-OHL-S v2 · WIP)"]
        BTN["Physical Start-Scan Button (GPIO 27)"]
        ESP["ESP32-WROOM-32 Firmware v3.0 (WPA2 SoftAP + mDNS + Servo / Planetary Stepper)"]
        MOT["Turntable Stepper + XL Planetary NEMA 17 (GPIO 18/22/13 + 15° Switch GPIO 14) or Compact Servo"]
        BTN -->|"Short: start_scan / Long: abort_scan"| ESP
        ESP --> MOT
    end

    subgraph Capture["Single-iPhone Capture Clients"]
        IOS["Native iOS App (orbitscan-ios · MPL-2.0 · 48MP + LiDAR)"]
        PWA["Instant Bench Mobile Safari (/phone · Zero Install)"]
    end

    subgraph Server["OrbitScan Studio Backend (FastAPI + Leaf TLS)"]
        API["REST + WebSocket + SSE (/api/rig/events)"]
        PRNT["Multi-Printer Registry & 3D/45° Fit Solver (/api/printers)"]
        AGENT["AI Mesh-to-CAD Studio (/api/cad-agent) + MCP (bin/orbitscan-mcp)"]
        SEC["Cookie/Token Auth + Loopback Gate + TrustedHost + SSRF Guards"]
        EXT["Generic Extension Host (/api/extensions)"]
        API --- PRNT
        API --- AGENT
        API --- SEC
        API --- EXT
    end

    subgraph Engine["Local Metrology & CAD Pipeline"]
        RECON["Apple Silicon RealityKit GPU / COLMAP"]
        METRO["Ortho-Mesh ArUco SVD Scaling (macro / standard / xl_450)"]
        CLEAN["CAD Cleanup (Taubin + Plane Snap + Metric Holes)"]
        RECON --> METRO --> CLEAN
    end

    ESP <-->|"HTTP + Webhook + Scoped Token"| API
    Capture <-->|"HTTPS / WSS on LAN"| API
    API --> Engine
    CLEAN --> OUT["1:1 mm Exports: STL / OBJ / PLY / USDZ + Print-Bed Fit"]
    AGENT -.->|"Cloud / Local AI + SolidCraft / Fusion / FreeCAD / OpenSCAD / Build123d"| CADOUT["Parametric CAD (.STEP + .STL) & Deviation Audit"]
```

---

## 5-Minute Quick Start

### Prerequisites
- **macOS (Apple Silicon recommended)** for native RealityKit GPU photogrammetry (`swift-engine`), or **Linux / macOS** for the FastAPI server, metrology tools, AI Mesh-to-CAD studio, MCP server, multi-printer fit checker, extensions, CAD generation, and test suite.
- **Python 3.11+** (CI tests Python 3.11 & 3.12)
- **1 iPhone** on the same local Wi-Fi network (use either the separate MPL-2.0 native app [`orbitscan-ios`](https://github.com/hone1er/orbitscan-ios) or zero-install Safari!).

### 1. Clone & Install

```bash
git clone https://github.com/hone1er/orbitscan-studio.git
cd orbitscan-studio

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
```

### 2. Launch OrbitScan Studio

```bash
chmod +x start_orbitscan.sh
./start_orbitscan.sh
```

1. Open **`https://localhost:8443`** — the **4-Step Guided Onboarding Wizard** walks you through choosing your Rig & Default 3D Printer, connecting your iPhone, and optionally wiring an AI Model (Local Ollama/LM Studio or Cloud) + CAD Software.
2. Download & print your ArUco Calibration Mat at **100% Actual Size** on matte cardstock:
   - **`xl_450` (parts up to 450 mm):** Download the **3×3 Tiled US Letter / A4 PDF** (9 overlap tiles with alignment crosshairs + Page 10 assembly map & `200 mm` caliper bar) or the single-sheet `540×540 mm` **Poster PDF**.
   - **`standard` (up to 110 mm) / `macro` (up to 60 mm):** Single US Letter or A4 sheet with `100 mm` caliper bar.
3. Capture your part:
   - **Native iOS Companion App (`orbitscan-ios`, MPL-2.0):** See [**`docs/IOS_COMPANION.md`**](docs/IOS_COMPANION.md) for 48 MP HEIF / ProRAW-paired capture, manual ISO/shutter/focus/WB lock, LiDAR depth, and QR / `.local` / Bonjour LAN pairing.
   - **Zero-Install Mobile Safari (`/phone`):** Open `https://<your-mac>.local:8443/phone` on your iPhone (or scan the QR code), connect to your ESP32 rig via **Auto-Discover LAN Rigs**, mount the phone, and press the **physical Start-Scan button** (or use the 3-Ring Radar on a manual turntable).
   - **48 MP AirDrop Batch Import:** Drag & drop native 48 MP HEIC/RAW photos directly onto the filmstrip (`+ Import 48MP Photos`).
4. Click **Build Calibrated Millimeter 3D Model**, check the live **Print-Bed Fit Badge** & **3D Caliper Tool**, run **CAD Cleanup**, and either slice `print_ready_cad_mm.stl` directly or open the **Mesh → CAD** tab to rebuild a parametric `.STEP`/`.STL` solid!

---

## Hardware Build Overview & Safety-First Firmware

- **All STLs Verified for Popular 220×220+ Printers:** Both **AutoRig XL (28 STLs, max `209.5 × 208.0 mm`)** and **AutoRig Compact (23 STLs, max `211.5 × 204.0 mm`)** print **100% support-free**, pass binary-STL reload watertightness, and pass **`0.000 mm³` static & dynamic collision audits**. Validate any printer bed directly via CLI:
  ```bash
  python cad/autorig_xl/generate_autorig_xl.py --printer creality_ender3_v3
  ```
- **Why AutoRig XL Uses an All-Metal Planetary NEMA 17 Instead of a Hobby Servo:** Swinging a cased iPhone Pro Max on a 415 mm arm demands real CNC-grade stiffness and repeatability. AutoRig XL bolts a factory **all-metal planetary-geared NEMA 17 (`PG10` 10:1 or `PG14` 14:1, e.g. `17HS19-1684S-PG10`, Ø8 mm hardened steel D-shaft, 3.0+ N·m continuous)** directly coaxial to the `-Y` tower with a **2nd TMC2209 silent driver** and a **`KW11-3Z` `15.0°` home microswitch** (`COM → GND`, `NO → GPIO 14` + `100 nF` EMI cap). That eliminates hobby-servo gear play, 3D-printed elevation gears, the 6 V buck converter, and the 2200 µF surge cap — powering the entire XL rig from **one `12 V 5 A (60 W)` PSU**!
- **Physical Start-Scan Push Button (GPIO 27):**
  - Mounted in a recessed Ø12.2 mm chamfered bezel on the electronics pod lid (`INPUT_PULLUP`, 50 ms debounce).
  - **Short press (`< 1.2 s`):** Triggers `start_scan` via non-blocking HTTP push (`POST /api/rig/button-trigger`) + atomic poll fallback (`button_trigger_seq`).
  - **Long press (`≥ 1.5 s`):** Immediately stops motion safely (holding `ELEV_EN` energized in XL stepper mode so the 415 mm arm never drops) and broadcasts `abort_scan`.
  - **Hold during power-up (`≥ 2 s`):** Enters WPA2-protected Wi-Fi setup mode safely on demand.
- **Safety-First ESP32-WROOM-32 Firmware (`firmware/esp32_orbitscan_rig/`):**
  - Dedicated active-LOW enable pins (**`GPIO 23`** turntable TMC2209 `EN` and **`GPIO 13`** XL elevation TMC2209 `EN`) are driven **`HIGH` (disabled) first thing in `setup()`** with external `10 kΩ` pull-ups to `3V3`, LEDs default **OFF** at boot, and `POST /stop` stays open as an unauthenticated e-stop.
  - **Dual-Mode Elevation Interlocks & Safe First-Home Probe:** Supports `elev_mode = "servo"` (Compact, `GPIO 18`) and `elev_mode = "stepper"` (AutoRig XL, `STEP=18`, `DIR=22`, `EN=13`, `HOME=14`, configurable `elevation_gear_ratio` `1.0..27.0` for PG5/PG10/PG14). Refuses stepper arm moves (`HTTP 409`) until homed against the `15.0°` switch (`≥ 5 ms` debounce, 60° seek cap), provides a bounded pre-home **`Test -2° Probe`** (`arm_probe_deg` clamped `±3°` at `3°/s`, net unhomed offset capped `±6°`) + software **`elev_dir_invert`** toggle so reversed stepper wiring can never crash the arm (first seek after boot or config change runs gently at `3°/s`), and requires `confirm_hardware: true` to change `elev_mode`/gear ratio/`elev_dir_invert` (clearing `arm_homed` and disabling outputs until re-homed)!

### Illustrated Assembly & Wiring Guides

Follow the complete plain-English step-by-step build walkthrough and color-coded wiring diagrams in [**docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md**](docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md) *(or launch the interactive 6-tab switcher [`docs/wiring/wiring_viewer.html`](docs/wiring/wiring_viewer.html) locally in any browser)*:

| Build Variant | Beginner Color-Coded Visual Guide | Engineering Schematic (KiCad / IEEE Style) |
|---|---|---|
| **AutoRig XL — Dual-TMC2209 Planetary NEMA 17 *(Single 12 V 5 A PSU, No 6 V Buck)*** | [PNG](docs/wiring/beginner_wiring_xl_dual_stepper.png) · [SVG](docs/wiring/beginner_wiring_xl_dual_stepper.svg) | [PNG](docs/wiring/schematic_xl_dual_stepper.png) · [SVG](docs/wiring/schematic_xl_dual_stepper.svg) |
| **AutoRig Compact — Silent Pro (`1.8° NEMA 17 + TMC2209 + Servo`)** | [PNG](docs/wiring/beginner_wiring_silent_pro.png) · [SVG](docs/wiring/beginner_wiring_silent_pro.svg) | [PNG](docs/wiring/schematic_silent_pro_nema17.png) · [SVG](docs/wiring/schematic_silent_pro_nema17.svg) |
| **AutoRig Compact — Standard (`28BYJ-48 + ULN2003 + Servo`)** | [PNG](docs/wiring/beginner_wiring_standard.png) · [SVG](docs/wiring/beginner_wiring_standard.svg) | [PNG](docs/wiring/schematic_standard_28byj48.png) · [SVG](docs/wiring/schematic_standard_28byj48.svg) |

> **Complete Shopping Lists, STL Manifests & Verified Fasteners:** See [**HIGH_PRECISION_BUILD_PARTS.md**](HIGH_PRECISION_BUILD_PARTS.md) (Master BOM for both rigs + Optics Kit), [`cad/autorig_xl/BOM_AND_WIRING.md`](cad/autorig_xl/BOM_AND_WIRING.md) (AutoRig XL 450 mm), and [`cad/motorized_rig/BOM_AND_WIRING.md`](cad/motorized_rig/BOM_AND_WIRING.md) (AutoRig Compact 202 mm).

---

## Bench Mobile Mode (`/phone`) & Native iOS Companion

- **Instant Safari Bench Mode (`/phone`):** Add `https://<your-mac>.local:8443/phone` to your iPhone Home Screen (or print `/api/bench-qr` and tape it beside the Lazy Susan). See [**BENCH_QUICKSTART.md**](BENCH_QUICKSTART.md) for the printable 1-page card!
- **Native SwiftUI iOS Companion (`orbitscan-ios`, MPL-2.0):** Need full 48 MP HEIF / ProRAW-paired capture, manual ISO/shutter/focus/WB lock, LiDAR depth maps, and QR / `.local` / Bonjour LAN pairing? See [**docs/IOS_COMPANION.md**](docs/IOS_COMPANION.md) and [`https://github.com/hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios).

---

## API, AI Mesh-to-CAD, Extensions & Configuration Overview

All environment variables are optional and documented in [`.env.example`](.env.example).

| Area | Key Endpoints | Description |
|---|---|---|
| **Public Config, Health & Auth** | `GET /api/health`, `GET /api/config/public`, `POST /api/auth/session`, `POST /api/auth/logout` | Health check, safe UI metadata & `HttpOnly; SameSite=Strict` cookie auth |
| **AI Mesh → CAD & MCP** | `GET/POST /api/cad-agent/status\|config`, `GET /api/cad-agent/local-models`, `POST /api/cad-agent/test-connection`, `GET /api/cad-agent/mcp-config`, `POST /api/cad-agent/analyze/{scan_id}`, `POST /api/cad-agent/run`, `GET /api/cad-agent/jobs` | Multi-provider Cloud/Local AI connector, CAD-agnostic adapters, universal `mcp.json`, and deterministic mesh analysis ([`skills/mesh-to-cad/`](skills/mesh-to-cad/)) |
| **3D Printers & Bed Fit** | `GET /api/printers`, `POST /api/printers/default`, `POST /api/printers/check-fit` | 14 curated 3D printers + Custom volume, persistent default printer & flat/45°-diagonal fit solver |
| **Motorized Rig & XL Drive** | `GET/POST /api/rig/discover`, `GET /api/rig/status`, `POST /api/rig/connect`, `POST /api/rig/config`, `POST /api/rig/jog`, `POST /api/rig/leds` | Smart LAN rig discovery, `elev_mode` (`servo`/`stepper`), `elevation_gear_ratio` (`1.0..27.0`), `elev_dir_invert`, `arm_probe_deg`, `arm_homed` + `409` safety guard |
| **Physical Button & Events** | `GET /api/rig/events` *(SSE)*, `POST /api/rig/button-trigger`, `POST /api/rig/simulate-button` | Real-time physical GPIO 27 button push/poll stream + UI test trigger |
| **Sessions & Capture** | `GET/POST /api/sessions`, `POST /api/sessions/{id}/upload`, `POST /api/sessions/{id}/import-batch`, `WS /ws/{id}` | Single-iPhone live capture, 3-ring coverage radar telemetry, WebSocket shutter sync & parallel 48 MP HEIC batch import |
| **Metrology & Pro Tools** | `GET /api/calibration-mat?preset=xl_450&paper=letter\|a4\|poster`, `POST /api/sessions/{id}/calibrate-lens`, `POST /api/sessions/{id}/upload-focus-bracket`, `POST /api/sessions/{id}/photometric-stereo`, `POST /api/sessions/{id}/stitch-flip`, `POST /api/sessions/{id}/cad-cleanup`, `POST /api/sessions/{id}/reconstruct` | Printable ArUco mats (incl. 3×3 tiled `xl_450`), lens calibration, focus stacking, photometric stereo, 2-pass flip ICP & CAD cleanup |
| **Extensions & Pipelines** | `GET /api/extensions`, `POST /api/extensions/{id}/run`, `GET /api/extensions/{id}/jobs`, `POST /api/extensions/{id}/jobs/{job_id}/reply` | Vendor-neutral HTTP extension host ([`docs/EXTENSIONS.md`](docs/EXTENSIONS.md) & [`extensions/webhook_example/`](extensions/webhook_example/)) |

---

## Security Model

OrbitScan Studio is local-first and hardened for trusted LAN bench deployments:

- **Local HTTPS (Leaf TLS) & Host Allowlist:** Auto-generates a local self-signed leaf TLS server certificate (`ca=False`, `serverAuth` EKU, atomic `0600` private key permissions in `.certs/`). `TrustedHostMiddleware` restricts `Host` headers (`ORBITSCAN_ALLOWED_HOSTS`) to prevent DNS rebinding.
- **Optional LAN API Token (`ORBITSCAN_API_TOKEN`):** Open on local LAN when unset; when set, browsers authenticate via `POST /api/auth/session` (`HttpOnly; SameSite=Strict` cookie) and API clients send `X-OrbitScan-Token` or `Authorization: Bearer <token>` — **never** in query strings.
- **AI CAD-Agent Security Boundaries:** Mutating `/api/cad-agent/*` POSTs require loopback or `ORBITSCAN_API_TOKEN` (`HTTP 403`); custom CLI/MCP executables are local-only (never accepted over HTTP); model-written Python CAD execution is **OFF by default** (`ORBITSCAN_ALLOW_CAD_CODE_EXEC=1` opt-in runs in an isolated stripped-env subprocess with timeout & POSIX RLIMITs); API keys are saved `0600`, never returned in `GET`, and cleared if `base_url`/provider changes.
- **Scoped ESP32 Rig Auth & Hardened Firmware (`ORBITSCAN_RIG_TOKEN`):** Token is sent only to the verified `ORBITSCAN_RIG_HOST` rig. Firmware uses a hardware-random NVS WPA2 SoftAP password, boot-button AP entry, JSON `Content-Type` CSRF checks, hardware confirmation interlocks, and an unauthenticated `/stop` e-stop.

See [**SECURITY.md**](SECURITY.md) for deployment recommendations and vulnerability reporting.

---

## Contributing

Contributions across Python metrology, AI/MCP tooling, FastAPI, extensions, mobile UI, ESP32 firmware, and parametric 3D-printable CAD are warmly welcomed!

- Read [**CONTRIBUTING.md**](CONTRIBUTING.md) for local setup, `pytest` / `ruff` commands, SPDX headers, CAD verification, and PR hygiene checks.
- Please review our [**Code of Conduct**](CODE_OF_CONDUCT.md) and [**Changelog**](CHANGELOG.md).

---

## License (Tri-License Open-Source Model)

OrbitScan uses strong reciprocal open-source licenses for Studio software and hardware, paired with **MPL-2.0** for the separate native iOS Companion App so it remains open source *and* 100% Apple App Store / TestFlight compatible:

| Scope | License | Details |
|---|---|---|
| **OrbitScan Studio Software, Web UI, MCP Server, Extensions, Swift Engine & ESP32 Firmware** (`backend/`, `frontend/`, `bin/`, `extensions/`, `swift-engine/`, `firmware/`, `tools/`, `tests/`) | **GNU AGPL-3.0-or-later** | See [LICENSE](LICENSE). Modified versions—including network/SaaS deployments—must remain open source under AGPLv3. |
| **3D-Printable CAD, Generators, STLs, Calibration Mats & Wiring Schematics** (`cad/`, `cad/**/*.py`, `docs/wiring/**`, `assets/calibration_mats/**`, `HIGH_PRECISION_BUILD_PARTS.md`) | **CERN-OHL-S v2.0** *(Strongly Reciprocal)* | See [HARDWARE_LICENSE](HARDWARE_LICENSE). Hardware remixes and manufactured derivatives must share their modified design sources under CERN-OHL-S v2. |
| **OrbitScan Native iOS Companion App** ([`https://github.com/hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios)) | **Mozilla Public License 2.0 (`MPL-2.0`)** | See [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md). File-level copyleft keeps modified Swift files open source while staying App Store compatible. |

---

## Support & Donate

OrbitScan Studio, AutoRig XL (450 mm), AutoRig Compact (202 mm), and `orbitscan-ios` are **100% free and open source**—with no paywalled "Pro" metrology tier, no cloud credits, and no vendor lock-in.

If OrbitScan Studio saved you hours of reverse-engineering with calipers or replaced an expensive commercial 3D scanner on your bench, you can support ongoing hardware prototyping, bench testing, optics testing, and firmware maintenance:

- **Sponsor on GitHub:** [**github.com/sponsors/hone1er**](https://github.com/sponsors/hone1er) *(also wired into the repository Sponsor button via [`.github/FUNDING.yml`](.github/FUNDING.yml))*
- **Self-Hosted Web UI Footer:** Set `ORBITSCAN_DONATION_URL` in `.env` (see [`.env.example`](.env.example)) to display your own **`♥ Sponsor / Donate`** link in the Studio & Bench Mobile footer.
- **Free Ways to Help:** Star the repository, share physical test-build feedback on AutoRig XL / Compact in Issues/Discussions, or contribute a printer profile, CAD adapter, extension, or PR!
