<div align="center">

# OrbitScan Studio v0.2.0

### Open-Source Single-iPhone 3D Scanning, Open-Hardware Turntables (Up to **450 mm**), Multi-Extension Pipelines & CAD-Agnostic AI Mesh-to-CAD Studio

*Turn a single iPhone into a **local-first, true-millimeter 3D scanning & reverse-engineering workstation** — start right now with **zero hardware (Handheld No-Mat)**, print our **`$0` Upgradeable Manual Test Unit**, or prototype our **AutoRig Compact (202 mm)** and **AutoRig XL (450 mm)** motorized scanners — with zero cloud lock-in.*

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
      <sub><strong>AutoRig XL (450 mm · WIP Untested)</strong> — Ø520 mm 8-wedge platter on six printed rollers, coaxial planetary NEMA 17 (MG20 20:1) + 15° home switch &amp; Landscape cradle (all parts ≤ 212 mm)</sub>
    </td>
    <td align="center" width="50%">
      <img src="cad/motorized_rig/autorig_v3_studio_front.png" alt="OrbitScan AutoRig Compact (202 mm Desktop Edition) — Front Studio Render" width="100%" />
      <br />
      <sub><strong>AutoRig Compact (202 mm · WIP Untested)</strong> — 100% support-free STLs (934 g manual / 1202 g motorized), Ø12 mm Start-Scan button &amp; coaxial 4-LED halo</sub>
    </td>
  </tr>
</table>

</div>

> [!WARNING]
> **Hardware Status — AutoRig XL Bench-Tested (Minus 4-LED Ring); Compact & 4-LED Ring Pending:** **Handheld (No-Mat)** scanning and **Manual Lazy Susan** turntables are ready to use today. The **AutoRig XL (motorized dual-stepper build, minus the optional 4-LED photometric stereo ring)** has now been **physically built and bench-tested** as an early prototype (mechanical v2 refinements for stability, keyway engagement, and direct-drive turntable are in progress). **AutoRig Compact (202 mm)** and the **optional 4-LED photometric stereo ring** remain CAD & simulation-verified, **not yet physically bench-tested.** Always verify every buck converter voltage and TMC2209 `Vref` with a multimeter before powering on, and always run the `-2°` elevation direction probe with **no phone mounted** before first homing.

---

## Key Capabilities

- **Handheld (No-Mat), Calibrated ArUco & Multi-Sensor Capture:** Start scanning immediately with **just your iPhone** in **Handheld (No-Mat)** mode, or place plastic parts on printable `DICT_5X5_250` ArUco calibration mats or two-color printed plates (`macro` 60 mm, `standard` 110 mm, or `xl_450` 450 mm) with a guided 30-second rig calibration wizard, smooth-part frame rescue, 16 GB dense-scan memory caps, and mode guidance for rear LiDAR, front TrueDepth IR structured light, two-pass macro, and optional 4-LED photometric stereo (WIP) ([`docs/CALIBRATION_AND_CAPTURE_GUIDE.md`](docs/CALIBRATION_AND_CAPTURE_GUIDE.md)).
- **Apple Silicon HyperMesh & RealityKit/Metal Engine:** Powered by native **Apple Silicon RealityKit GPU + Metal** (`swift-engine`, ABI v2 with hash-based auto-rebuild via `tools/swift_engine_build.py`, plus cross-platform COLMAP support). Connect your iPhone over **Apple USB-C Direct Tether** (`usbmuxd` / link-local auto-detected via `GET /api/network/diagnostics`) or **Local Wi-Fi** (direct LAN IP QR + `.local` mDNS) using zero-install **Mobile Safari (`/phone`)**, our standalone App-Store-compatible **MPL-2.0 iOS Companion** ([`orbitscan-ios`](docs/IOS_COMPANION.md) — 48 MP HEIF/ProRAW, manual exposure/focus lock, optional LiDAR depth, live view on your Mac), or **48 MP AirDrop batch import**.
- **Six printable turntable kits:** manual, full motorized and motor upgrade, each in standard (202 mm) and XL (520 mm). The manual kits are complete and fully printed, down to the pins and rollers, with **nothing to buy** and a phone arm that locks at 15°, 30°, 45° and 60°. Start with [manual standard](cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) (934 g) or [manual XL](cad/print_plates/xl_manual_zero_hw/PRINT_GUIDE.md) (2.9 kg, for parts up to 450 mm). To add motors later, print the [standard upgrade](cad/print_plates/compact_upgrade/PRINT_GUIDE.md) (280 g) or [XL upgrade](cad/print_plates/xl_upgrade/PRINT_GUIDE.md) (390 g): only the extra parts, and you keep the frame, platter and arm.
- **Built-in two-color ArUco platters:** for a multi-material printer, the calibration markers can be printed into the platter itself instead of on paper. Turn on **Built-In Multi-Color ArUco Platter** in **Print Rig** and the plain platter (standard) or all eight plain rim wedges (XL) are swapped for ready-colored white and black `.3mf` plates. The pocket turntable platter and 2 mm drop-in plates (`standard`, `macro`) are under **Calibration Mat & Accuracy Tips**. *(Checked in software, not yet printed.)*
- **1-Click `.3mf` Print Plates & 14 Printer Profiles:** Open pre-packed, support-free **`.3mf` plates** directly in **Bambu Studio, OrcaSlicer, PrusaSlicer, or Cura** from the Studio UI (`GET /api/printers/kits`), download custom-bed `.zip` bundles for your exact printer (14 curated Bambu Lab, Prusa, Creality, Voron, Elegoo, QIDI, Anycubic profiles + Custom), and see live flat (`0°/90°`) and `45°` diagonal print-bed fit badges on every scan.
- **The AI sees your scan and corrects its own CAD:** direct AI models get rendered views and measured cuts of the scan, and up to 3 attempts to match it. Your camera photos are never sent unless you opt in: the optional **Include Scan Photos (4–16 angles)** toggle packs photos from the front, sides and back, at different heights, into one contact sheet, so the AI can do a better job on fine details. After a build, Studio also offers **Print this scan**, which is the better choice for sculpted shapes.
- **Universal AI Mesh-to-CAD MCP Server (`bin/orbitscan-mcp`):** 17 MCP tools — **7 deterministic, zero-GPU mesh analysis & QA tools** (`inspect_scan_mesh`, `slice_cross_sections`, `raycast_surface_profile`, `detect_primitive_features`, `compare_cad_to_scan`, `qa_printability`, `render_comparison_views`), **5 CAD job queue tools** (`heartbeat_mcp_agent`, `list_pending_cad_jobs`, `claim_cad_job`, `report_cad_progress`, `submit_cad_result`), and **5 Active Vision & AI rig control tools** (`active_vision_status`, `plan_nbv_views`, `capture_active_closeup`, `execute_nbv_infill`, `overlay_cad_on_closeup`) — pairing cleanly with **SolidCraft MCP, Autodesk Fusion 360, FreeCAD, OpenSCAD, Build123d / CadQuery**, or local-only **Custom MCP/CLI** adapters ([`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md) · [`TOOLS.md`](skills/mesh-to-cad/TOOLS.md)).
- **AI Rig Control (Active Vision / NBV) & Zero-Touch Autopilot:** Direct CAD agents and external MCP clients can move the turntable and elevation arm (`15°–65°`), adjust iPhone zoom (`0.5×–4.0×`), coaxial torch / 4-LED lighting, manual focus, and exposure bias, capture targeted close-ups with candidate CAD wireframe overlays (`overlay_cad_on_closeup`), and run Next-Best-View (`execute_nbv_infill`) infill sweeps to close occluded mesh regions. **Zero-Touch Autopilot** chains UI **Start** (or the headless physical `GPIO 27` rig button) → 360° Auto-Scan → Mesh Build → optional single-pass AI NBV infill & rebuild → Mesh Cleanup → AI Mesh → CAD → a single final inspection notification (`quiet_until_final`). Hardware control is **fail-closed and off by default**, requiring explicit UI consent or `ORBITSCAN_ALLOW_AI_RIG_CONTROL=1`, per-session **Arm AI Rig Control**, a homed arm, bounded shot budgets, automatic optics reset, and loopback-only MCP transport.
- **Multi-Provider AI & Coding Agent Connectors:** Connect **Claude Code** or **OpenCode** directly, **T3 Code Harness** (`t3_code` for Antigravity / Claude / Codex), **official Google Gemini API** (`generativelanguage.googleapis.com/v1beta`), **Anthropic Claude**, **OpenAI**, **OpenRouter**, **Local Private AI** (**Ollama**, **LM Studio**, **llama.cpp / vLLM** with live `127.0.0.1` model discovery), or **External Coding Agents** (`Codex`, `Gemini CLI`, `Cursor`, `Antigravity` and others via 1-click `mcp.json`).
- **Customizable Multi-Extension Manufacturing Pipelines:** Chain post-export HTTP extensions sequentially with trigger gates (`prev_completed`, `prev_artifact_ready`, `prev_any_finished`), upstream mesh/artifact forwarding, and interactive pause/resume (`/api/pipelines`). Ships with 6 first-party manufacturing extensions — **DFM & Printability Inspector** ([`extensions/dfm_inspector/`](extensions/dfm_inspector/README.md)), **Cost & Margin Estimator** ([`extensions/cost_estimator/`](extensions/cost_estimator/README.md)), **CNC Stock & 2D DXF/SVG Prep** ([`extensions/cnc_cam_prep/`](extensions/cnc_cam_prep/README.md)), **Production Batch `.3mf` Nesting & Traveler** ([`extensions/production_batch/`](extensions/production_batch/README.md)), **Bambu Studio / Slicer** ([`extensions/bambu_studio/`](extensions/bambu_studio/README.md)), and **Webhook** ([`extensions/webhook_example/`](extensions/webhook_example/README.md)) (launch all via `extensions/run_all.py`) — plus separate **Shopify** ([`orbitscan-shopify-extension`](https://github.com/hone1er/orbitscan-shopify-extension)) support ([`docs/EXTENSIONS.md`](docs/EXTENSIONS.md)).

---

## 5-Minute Quick Start

> For USB-C tether setup, macOS Firewall / Safari TLS tips, and troubleshooting, see [**`docs/SETUP_GUIDE.md`**](docs/SETUP_GUIDE.md).

### 1. Clone & Install

```bash
git clone https://github.com/hone1er/orbitscan-studio.git
cd orbitscan-studio

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

*Requires **Python 3.11+**. **macOS Apple Silicon** compiles the native RealityKit GPU engine automatically on first launch; **Linux / Intel macOS** runs the full server, capture hub, metrology, AI Mesh-to-CAD, MCP, print plates, extensions, and tests.*

### 2. Launch OrbitScan Studio

```bash
chmod +x start_orbitscan.sh
./start_orbitscan.sh
```

### 3. Pick Mode → Scan → Build Watertight STL → CAD / Extensions

Each part you scan is its own **project**. Click **+ New** in the header for the next part, or the project name to reopen an older one. Studio and your phone always show the same open project.

1. **Open `https://localhost:8443`** — the **3-Step Onboarding Wizard** configures your Scan Mode & Default 3D Printer (Step 1), optional AI & CAD Connector (Step 2), and **Connect iPhone Last** (Step 3: **USB-C Direct** or **Local Wi-Fi**) right when you're ready to shoot.
2. **Choose your capture mode:**
   - **Handheld (No-Mat):** Just walk around your part with iPhone Safari (`/phone`), `orbitscan-ios`, or drop 48 MP AirDrop photos (`+ Import 48MP Photos`) — then enter **1 Known Dimension (mm)** in the 3D Viewport to lock true-millimeter scale.
   - **Calibrated ArUco Mat (`macro` / `standard` / `xl_450`):** Print a mat at 100% scale on matte cardstock (or use a built-in two-color platter) and shoot on a manual turntable or motorized rig.
3. **Build & Verify (Runs Safely in the Background):** Click **Build Calibrated Millimeter STL** — reconstruction continues on your Mac even if you switch tabs or lock your phone, with optional browser/macOS/`ntfy.sh` **Completion Notifications** and mutable audio chimes. Verify with the **3D Caliper (mm)** and **Print-Bed Fit Badge**, then run **CAD Cleanup** to export a watertight `print_ready_cad_mm.stl`.
4. **Go Further:** Choose **Print this scan** to open the model in your slicer, open **Mesh → CAD** to rebuild it as an editable parametric `.STEP`/`.STL` solid, or open **Extensions & Pipelines** to send straight to Bambu Studio, Shopify, or your custom webhook!

---

## AI Rig Control & Active Vision MCP

OrbitScan Studio's Active Vision MCP tools close the loop between your AI agent, your iPhone camera, and your motorized rig — both for **mesh reconstruction** (filling occluded gaps with Next-Best-View sweeps) and **AI Mesh → CAD** (taking targeted feature close-ups and overlaying candidate CAD wireframes onto real calibrated photos).

| MCP Tool | Mode | Purpose |
|---|---|---|
| `active_vision_status` | Read-Only | Inspect opt-in consent, per-session arm state, remaining shot budgets, rig homing, and camera readiness |
| `plan_nbv_views` | Read-Only | Rank occluded or low-coverage mesh regions and propose safe Next-Best-View camera poses |
| `capture_active_closeup` | Hardware Motion *(Armed)* | Aim turntable + arm (`15°–65°`), set zoom (`0.5×–4.0×`), torch/4-LED light, focus, and EV bias, and capture a single inspection close-up (`cad_inspect` / `mesh_nbv`) |
| `execute_nbv_infill` | Hardware Motion *(Armed)* | Run a sequential Next-Best-View infill capture sweep (`mesh_nbv`) to close missing mesh coverage before rebuilding |
| `overlay_cad_on_closeup` | Read-Only | Reproject a candidate CAD mesh wireframe onto a captured close-up photo for visual fit checking |

### Opt-In & Safety Interlocks

1. **Off by default:** Enable **Allow AI Rig Control** in **Mesh → CAD → Settings** (or set `ORBITSCAN_ALLOW_AI_RIG_CONTROL=1`; setting `=0` hard-locks it off).
2. **Per-session arming:** Click **Arm AI Rig Control** on the active scan session (`POST /api/sessions/{id}/active-vision/arm`). Arming requires a connected, homed rig and a connected iPhone.
3. **Bounded budgets & auto-reset:** Hard caps of **`12` close-ups (`cad_inspect`)** and **`24` infill views (`mesh_nbv`)** per session, arm tilt clamped to **`15°–65°`**, a single active capture session lock, automatic camera optics restore (`zoom`, `torch`, `focus`, `EV`) after each capture, and instant `/stop` e-stop preemption.
4. **Loopback-only MCP transport:** Copy the generated `mcp.json` from `GET /api/cad-agent/mcp-config` (or test read-only with `./bin/orbitscan-mcp --cli active_vision_status --args '{"session_id":"<id>"}'`). Rig-control HTTP calls are strictly limited to `127.0.0.1`, `localhost`, or `[::1]` with redirects and proxies disabled.

---

## Hardware Readiness Matrix

| Rig / Capture Option | Status | Purchased Hardware | 3D-Printed Parts (Support-Free) | 1-Click `.3mf` Plates (`220×220` / `H2D`) | Guides & Files |
|---|---|---|---|---|---|
| **Handheld (No-Mat)** | **Ready Now** | `$0` *(iPhone only)* | None | — | [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md) |
| **Manual Lazy Susan (`$0` / 608ZZ)** | **Ready Now** | `$0` *(or 1× 608ZZ + 16× 6 mm BBs)* | 4–5 pcs (`164–170 g` PLA) | `3` / `2` | [`lazy_susan_zero_hw`](cad/print_plates/lazy_susan_zero_hw/PRINT_GUIDE.md) · [`lazy_susan_bearing`](cad/print_plates/lazy_susan_bearing/PRINT_GUIDE.md) |
| **Manual, standard (202 mm)**, upgradable | **Printable** *(checked in simulation, not yet built)* | `$0` | 19 pcs (934 g) | `8` / `4` | [Guide](cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) |
| **Manual, XL (520 mm)**, upgradable | **Printable** *(checked in simulation, not yet built)* | `$0` | 50 pcs (2920 g) | `22` / `10` | [Guide](cad/print_plates/xl_manual_zero_hw/PRINT_GUIDE.md) |
| **Motorized, standard (202 mm)**: 28BYJ-48 or NEMA 17, plus servo | **WIP · Untested HW** | `~$41` / `~$57` *(excl. PLA)* | 28 pcs (1202 g) | `9` / `5` | [Guide](cad/print_plates/compact_motorized/PRINT_GUIDE.md) · [BOM & Wiring](cad/motorized_rig/BOM_AND_WIRING.md) · [WebGL Sim](cad/motorized_rig/autorig_animation.html) |
| **Motorized, XL (520 mm)**: planetary NEMA 17 tilt, one 12 V 5 A supply | **WIP · Untested HW** | `~$74` / `~$85` *(excl. PLA)* | 61 pcs (3310 g) | `24` / `11` | [Guide](cad/print_plates/xl_motorized/PRINT_GUIDE.md) · [BOM & Wiring](cad/autorig_xl/BOM_AND_WIRING.md) · [WebGL Sim](cad/autorig_xl/autorig_xl_animation.html) |

- **Master Shopping List & Optics Kit:** [`HIGH_PRECISION_BUILD_PARTS.md`](HIGH_PRECISION_BUILD_PARTS.md) · **Bench 1-Page Card:** [`BENCH_QUICKSTART.md`](BENCH_QUICKSTART.md) · **Bench Commissioning Checklist:** [`docs/BENCH_COMMISSIONING.md`](docs/BENCH_COMMISSIONING.md)
- **Calibration, Capture Modes & 4-LED Photometric Stereo:** [`docs/CALIBRATION_AND_CAPTURE_GUIDE.md`](docs/CALIBRATION_AND_CAPTURE_GUIDE.md) · [`docs/PHOTOMETRIC_4LED_GUIDE.md`](docs/PHOTOMETRIC_4LED_GUIDE.md) *(4-LED ring WIP / not yet physically bench-tested)*
- **Illustrated Assembly & 10-Diagram Wiring Guide:** [`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`](docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md) *(interactive viewer: [`docs/wiring/wiring_viewer.html`](docs/wiring/wiring_viewer.html); also browsable in-app via `/api/guides`)*
- **Safety-First Modular ESP32-WROOM-32 Firmware (`firmware/esp32_orbitscan_rig/`):** Drives turntable `EN` (`GPIO 23`) and XL elevation `EN` (`GPIO 13`) `HIGH` at boot, defaults LEDs `OFF`, enforces `HTTP 409` unhomed stepper lock, `confirm_hardware: true` drive-config guard, pre-home `Test -2° Probe` (`arm_probe_deg`) + `elev_dir_invert`, optional `1602A` I²C LCD (via `BSS138`), physical Start-Scan button (`GPIO 27`), unauthenticated `/stop` e-stop (holding `ELEV_EN` in XL mode), and signed ECDSA P-256 LAN OTA with dual-slot rollback ([`firmware/esp32_orbitscan_rig/OTA_FLASHING.md`](firmware/esp32_orbitscan_rig/OTA_FLASHING.md)).

---

## Project Structure & Architecture

```text
orbitscan-studio/
├── backend/                     # FastAPI server, photogrammetry, metrology, AI CAD, pipelines
│   ├── server.py                # Main REST + WebSocket + SSE app & session lifecycle
│   ├── vision_pipeline.py       # RealityKit / COLMAP orchestration & quality gating
│   ├── mesh_metrology.py        # ArUco Umeyama SVD true-mm scaling & 3D metrics
│   ├── cad_cleanup.py           # Taubin smoothing, plane snap & optional M2–M8 hole re-bore (API only)
│   ├── cad_agent/               # Modular 8-file AI Mesh-to-CAD package, schemas, DFAM & cost telemetry
│   ├── cad_vision.py            # Scan pictures, measured cuts & error views for the AI
│   ├── cad_adapters.py          # SolidCraft, Fusion 360, FreeCAD, OpenSCAD, Build123d, Custom
│   ├── cad_sandbox.py           # Isolated subprocess sandbox for CAD scripts & adapters
│   ├── guides.py                # Strictly allowlisted Build, Wiring, Print-Kit & Setup Guides Hub API
│   ├── auth_matrix.py           # Declarative 122+ route auth tiers & per-device allow_cad_exec guard
│   ├── process_launcher.py      # Unified subprocess launcher & durable heavy-job queue
│   ├── http_client.py           # Hardened outbound HTTP client (SSRF/CGNAT block, no redirects)
│   ├── mcp_mesh_tools.py        # 17 MCP tools: 7 mesh/QA + 5 CAD job + 5 Active Vision / AI rig control tools
│   ├── active_vision.py         # 3D feature aim solver, NBV mesh visibility planner & CAD wireframe photo overlay
│   ├── active_vision_routes.py  # Fail-closed Active Vision HTTP routes, session arming, shot budgets & optics reset
│   ├── calibration_mat.py       # ArUco mat PDFs & two-color platter / drop-in `.3mf` plates
│   ├── lens_calibration.py      # Lens calibration from mat photos
│   ├── focus_stack.py           # Macro focus stacking
│   ├── photometric_stereo.py    # 4-LED surface-relief solver
│   ├── dual_pass_stitch.py      # Top + bottom flip stitching
│   ├── extensions.py            # Generic HTTP extension host & secure artifact proxy
│   ├── pipelines.py             # Multi-step extension pipeline choreography & resume
│   ├── print_kits.py            # 1-click `.3mf` plate serving, custom-bed packing & slicer launch
│   ├── printer_profiles.py      # 14 curated 3D printers + flat/45° diagonal fit solver
│   ├── notifier.py              # Browser, macOS & ntfy.sh alerts
│   ├── tls_certs.py             # Leaf TLS cert manager, LAN/USB-C interface & usbmuxd detection
│   ├── rig_controller.py        # ESP32 AutoRig Compact/XL discovery, telemetry & safety guards
│   └── security.py              # Cookie/token auth, host allowlist, SSRF & path-confinement guards
├── frontend/                    # Zero-build native ES-module web apps (vendored offline three.js + strict CSP)
│   ├── index.html               # Desktop Studio UI shell + ES modules under `frontend/assets/`
│   └── phone.html               # Zero-install Mobile Safari bench capture UI (`/phone`)
├── swift-engine/                # Native Apple Silicon RealityKit Photogrammetry CLI (SwiftPM)
├── bin/                         # `orbitscan-mcp` (MCP server & CLI), `meshkit` / `meshkit-mcp`, `solidcraft`
├── skills/                      # 11 agent skills, starting with `mesh-to-cad/` and `scan-to-print-pipeline/`
├── extensions/                  # First-party manufacturing extensions (`dfm_inspector/`, `cost_estimator/`, `cnc_cam_prep/`, `production_batch/`, `bambu_studio/`, `webhook_example/`, `run_all.py`)
├── cad/                         # Parametric Python CAD generators, STLs & 1-click `.3mf` plates
│   ├── lazy_susan/              # Manual Lazy Susan (`$0` & 608ZZ) — 6 STLs
│   ├── motorized_rig/           # Standard 202 mm kits: manual, full and upgrade
│   ├── autorig_xl/              # XL 520 mm kits: manual, full and upgrade
│   ├── assembly_guides/         # Assembly steps and pictures that go into each kit's PRINT_GUIDE.md
│   ├── build_assembly_images.py # Draws the pictures for the manual XL guide
│   ├── kit_simulation.py        # Assembly, motion, fit and load checks for the manual and motorized builds
│   ├── build_print_plates.py    # Packs the kits into `.3mf` plates
│   └── print_plates/            # Pre-packed universal `220×220` `.3mf` bundles
├── firmware/esp32_orbitscan_rig/# PlatformIO ESP32-WROOM-32 v0.2.0 firmware
├── assets/calibration_mats/     # `macro`, `standard` & 3×3 tiled `xl_450` ArUco PDFs, two-color `.3mf` plates
├── docs/                        # `SETUP_GUIDE.md`, `BENCH_COMMISSIONING.md`, `CALIBRATION_AND_CAPTURE_GUIDE.md`, `PHOTOMETRIC_4LED_GUIDE.md`, `EXTENSIONS.md`, `IOS_COMPANION.md`, `IOS_TELEMETRY_CONTRACT.md`, `wiring/`
├── tools/                       # `meshkit`, `hypermesh_benchmark/`, `swift_engine_build.py`, `sign_firmware.py`, `check_version_parity.py` & `service/deploy_rackmac.sh`
└── tests/                       # Full pytest suite (E2E, metrology, AI/MCP, pipelines, USB-C, OSS hygiene)
```

```mermaid
flowchart LR
    subgraph Capture["Capture & Hardware"]
        IPH["iPhone: Safari (/phone) · orbitscan-ios (MPL-2.0) · 48MP AirDrop"]
        LINK["Apple USB-C Direct (usbmuxd) or Local Wi-Fi (LAN IP / .local)"]
        RIG["Optional: Manual / $0 Test Unit / ESP32 AutoRig Compact & XL (WIP)"]
        IPH --> LINK
        RIG -.->|"Button + Motion Webhook"| API
    end

    subgraph Studio["OrbitScan Studio (FastAPI + Leaf TLS)"]
        API["REST + WebSocket + SSE (/api/*)"]
        RECON["RealityKit GPU / COLMAP → ArUco Metrology → CAD Cleanup"]
        CAD["AI Mesh-to-CAD + Active Vision / NBV + bin/orbitscan-mcp (Claude Code, OpenCode, T3 Code, Gemini, Claude, OpenAI, Ollama)"]
        PIPE["Multi-Step Extension Pipelines (/api/pipelines)"]
        KITS["1-Click .3mf Print Kits & 14 Printer Profiles"]
        API --> RECON
        RECON --> CAD
        RECON --> PIPE
        API --- KITS
    end

    LINK <-->|"HTTPS / WSS"| API
    CAD -.->|"Active Vision / NBV (Opt-in + Armed)"| RIG
    CAD -.->|"SolidCraft / Fusion / FreeCAD / OpenSCAD / Build123d"| STEP["Parametric .STEP + .STL"]
    PIPE -.->|"Bambu Studio · Shopify · Webhooks"| AUTO["Sliced Plates, Store & Custom Workflows"]
```

---

## API & Security Overview

All environment variables are optional and documented in [`.env.example`](.env.example).

| Area | Key Endpoints | Purpose |
|---|---|---|
| **Health, Ops & Auth** | `GET /api/health`, `GET /api/ops/drain-status`, `GET /api/network/diagnostics`, `GET /api/config/public`, `POST /api/auth/session`, `PATCH /api/pairing/devices/{id}/capabilities` | Health, loopback/master drain check for safe deploys (`tools/service/deploy_rackmac.sh`), Apple USB-C / LAN discovery, cookie auth & per-device `allow_cad_exec` toggle |
| **Guides Hub** | `GET /api/guides`, `GET /api/guides/{id}`, `GET /guides/interactive/{slug}`, `GET /guides/media/{filename}` | Strictly allowlisted in-app build, wiring, print-kit, and setup guides with sandboxed SVG/HTML viewers |
| **Projects** | `GET /api/projects/current`, `POST /api/projects/new`, `POST /api/projects/{id}/open` | The one open project that Studio and every phone follow |
| **Sessions & Metrology** | `POST /api/sessions`, `POST /api/sessions/{id}/upload`, `POST /api/sessions/{id}/import-batch`, `POST /api/sessions/{id}/reconstruct`, `POST /api/sessions/{id}/cad-cleanup`, `POST /api/sessions/{id}/open-in-slicer`, `WS /ws/{id}` | Handheld & calibrated capture, RealityKit/COLMAP rebuild (with cancel & stall watchdog), flip ICP stitch, CAD cleanup & printing the scan |
| **Printers & `.3mf` Kits** | `GET /api/printers`, `POST /api/printers/check-fit`, `GET /api/printers/kits`, `POST /api/printers/kits/{variant}/open-in-slicer`, `GET /api/printers/kits/{variant}/download` | 14 printer profiles, bed-fit solver, direct slicer launch & custom-bed `.zip` kit download (add `multicolor_platter=true` for the built-in ArUco platter) |
| **Calibration Mats** | `GET /api/calibration-mat?preset=…&paper=…`, `GET /api/calibration-mat/3mf?preset=…&plate=…`, `POST /api/calibration-mat/open-in-slicer` | Paper PDFs, and two-color `.3mf` platters and drop-in plates (`standard`, `macro`, `compact_platter`, `lazy_susan_platter`, `xl_platter`) |
| **AI Mesh → CAD & MCP** | `GET/POST /api/cad-agent/status\|config`, `GET /api/cad-agent/local-models`, `POST /api/cad-agent/test-connection`, `GET /api/cad-agent/mcp-config`, `POST /api/cad-agent/run`, `POST /api/cad-agent/execution-consent` | Multi-provider AI connectors (Claude Code, OpenCode, T3 Code, official Gemini API, Claude, OpenAI, Ollama), CAD adapters & universal `mcp.json` |
| **Active Vision & AI Rig Control** | `GET /api/sessions/{id}/active-vision/status`, `POST .../active-vision/arm`, `POST .../active-vision/plan-nbv`, `POST .../active-vision/capture`, `POST .../active-vision/execute-nbv` | Fail-closed AI rig control status, per-session arming, NBV planning, targeted close-ups & mesh infill (`zoom`/`torch`/`focus`/`EV`) |
| **Extensions & Pipelines** | `GET /api/extensions`, `GET /api/extensions/store`, `POST /api/extensions/{id}/run`, `GET/POST /api/pipelines`, `POST /api/pipelines/{id}/run`, `POST /api/pipelines/runs/{run_id}/resume` | Generic HTTP extension host & multi-step chained pipeline choreography |
| **Motorized Rig & Button** | `GET/POST /api/rig/discover`, `GET /api/rig/status`, `POST /api/rig/config\|jog\|leds`, `GET /api/rig/events` *(SSE)* | AutoRig Compact/XL control, `arm_probe_deg` direction test, homing interlocks & GPIO 27 button events (including headless Zero-Touch Autopilot launch) |

**Security by Design ([`SECURITY.md`](SECURITY.md)):** Leaf-only local TLS (`ca=False`, `0600` key) with `TrustedHostMiddleware`, vendored offline `three.js` with zero-`'unsafe-inline'` `script-src` CSP, declarative `backend/auth_matrix.py` tiers (default-OFF per-device `allow_cad_exec` on paired phones), optional `ORBITSCAN_API_TOKEN` cookie/header auth (raw tokens never in query strings; remote slicer handoffs use 120 s single-`.3mf` HMAC links), loopback/master gate on `/api/ops/drain-status` and host-admin routes, official Google Gemini API host pinning, zero executable paths over HTTP, local code and agent runs that stay off until you allow them (`ORBITSCAN_ALLOW_CAD_CODE_EXEC=0` blocks CAD jobs from running local code or agents) and run in stripped-env subprocesses, fail-closed AI rig control (`ORBITSCAN_ALLOW_AI_RIG_CONTROL` off by default / `=0` hard lock, per-session arming, bounded shot caps, homed-arm check, optics auto-reset, and loopback-only MCP control), `usbmuxd` zero-UDID privacy, scoped `ORBITSCAN_RIG_TOKEN`, and strict path-traversal / SSRF / sandbox defenses.

---

## Contributing & Testing

Contributions across photogrammetry, metrology, AI/MCP tooling, FastAPI, extensions, mobile UI, ESP32 firmware, and parametric 3D-printable CAD are warmly welcomed!

```bash
# Install dev/test dependencies (once)
pip install -e ".[dev]"

# Run linter & full test suite (includes OSS hygiene, relative links & SPDX gates)
.venv/bin/ruff check backend tests cad tools extensions docs/wiring bin
.venv/bin/pytest -v
```

- Read [**`CONTRIBUTING.md`**](CONTRIBUTING.md) for branching, peer-review expectations, frontend `node --check` validation, CAD verification commands, and SPDX headers.
- Review our [**Code of Conduct**](CODE_OF_CONDUCT.md), [**Security Policy**](SECURITY.md), and [**Changelog**](CHANGELOG.md).

---

## License (Tri-License Open-Source Model)

OrbitScan pairs strong reciprocal open-source licenses for Studio software and hardware with **MPL-2.0** for the standalone native iOS Companion App so it stays 100% open source *and* Apple App Store / TestFlight compatible:

| Scope | License | Details |
|---|---|---|
| **OrbitScan Studio Software, Web UI, MCP Server, Extensions, Swift Engine & ESP32 Firmware** (`backend/`, `frontend/`, `bin/`, `extensions/`, `swift-engine/`, `firmware/`, `tools/`, `tests/`) | **GNU AGPL-3.0-or-later** | See [LICENSE](LICENSE). Modified versions—including network/SaaS deployments—must remain open source under AGPLv3. |
| **3D-Printable CAD, Generators, STLs, `.3mf` Plates, Calibration Mats & Wiring Schematics** (`cad/`, `docs/wiring/`, `assets/calibration_mats/`, `HIGH_PRECISION_BUILD_PARTS.md`) | **CERN-OHL-S v2.0** *(Strongly Reciprocal)* | See [HARDWARE_LICENSE](HARDWARE_LICENSE). Hardware remixes and manufactured derivatives must share their modified design sources under CERN-OHL-S v2. |
| **OrbitScan Native iOS Companion App** ([`https://github.com/hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios)) | **Mozilla Public License 2.0 (`MPL-2.0`)** | See [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md). File-level copyleft keeps modified Swift files open source while staying App Store compatible. |

---

## Support & Donate

OrbitScan Studio, our 3D-printable manual & motorized rigs, and `orbitscan-ios` are **100% free and open source** — with no paywalled "Pro" metrology tier, no cloud credits, and no vendor lock-in.

- **Sponsor on GitHub:** [**github.com/sponsors/hone1er**](https://github.com/sponsors/hone1er) *(wired into the repository Sponsor button via [`.github/FUNDING.yml`](.github/FUNDING.yml))*
- **Self-Hosted Web UI Footer:** Set `ORBITSCAN_DONATION_URL` in `.env` ([`.env.example`](.env.example)) to display your own **`♥ Sponsor / Donate`** link in the Studio & Bench Mobile footer.
- **Free Ways to Help:** Star the repo, share physical print/bench-test feedback on the `$0` Upgradeable Manual Test Unit, AutoRig Compact, or AutoRig XL in Issues, or contribute a printer profile, CAD adapter, extension, or PR!
