<div align="center">

# OrbitScan Studio v0.3.0

**Give AI live visual eyes and physical rig control to turn real-world parts into verified, watertight parametric CAD — automatically.**

*An open-source, local-first motorized 3D scanner &amp; Active Vision MCP workstation powered by a single iPhone. Press Start and let your AI aim the rig, shoot targeted close-ups, fill blind spots, rebuild editable CAD, and ping you only when the part is ready — with full manual control whenever you want it.*

[![Software License: AGPL v3](https://img.shields.io/badge/Software_License-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Hardware License: CERN-OHL-S v2](https://img.shields.io/badge/Hardware_License-CERN--OHL--S_v2-teal.svg)](HARDWARE_LICENSE)
[![iOS App License: MPL-2.0](https://img.shields.io/badge/iOS_Companion-MPL--2.0-purple.svg)](https://github.com/hone1er/orbitscan-ios)
[![CI](https://github.com/hone1er/orbitscan-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/hone1er/orbitscan-studio/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Sponsor](https://img.shields.io/badge/%E2%99%A5_Sponsor-ea4aaa.svg)](https://github.com/sponsors/hone1er)

<p>
  <a href="#why-ai-first">Why AI-First</a> ·
  <a href="#ai-rig-control--active-vision-mcp">AI Rig Control (MCP)</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="#pick-your-workflow--rig">Pick Your Workflow</a> ·
  <a href="#5-minute-quick-start">5-Min Quick Start</a> ·
  <a href="#hardware-readiness--print-kits">Hardware &amp; Print Kits</a> ·
  <a href="#extensions--multi-step-pipelines">Extensions</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#api--security">API &amp; Security</a>
</p>

<img src="docs/images/orbitscan_workflow_hero.svg" alt="OrbitScan Studio 4-Stage Scan-to-CAD-to-Print &amp; Closed-Loop Active Vision Pipeline" width="100%" />

</div>

> [!WARNING]
> **Hardware Status — Ready, Bench-Tested Prototype &amp; WIP:**
> - **Ready Today:** **Handheld (No-Mat)** scanning and **Manual Lazy Susan** turntables.
> - **Bench-Tested Early Prototype:** **AutoRig XL (motorized dual-stepper build, minus the optional 4-LED photometric stereo ring)** has been physically built and bench-tested (v2 mechanical refinements for stability, keyway engagement, and direct-drive turntable are in progress).
> - **Not Yet Physically Bench-Tested:** **AutoRig Compact (202 mm)** and the **optional 4-LED photometric stereo ring** remain CAD &amp; simulation-verified only.
> Always verify buck converter voltages and TMC2209 `Vref` with a multimeter before powering on, and run the `-2°` elevation direction probe with **no phone mounted** before first homing.

---

## Why AI-First?

Most 3D scanners hand an AI a noisy, half-occluded mesh and ask it to guess what the real part looks like. **OrbitScan is built the other way around: AI is the operator, and the motorized rig + iPhone are its live visual eyes.**

| Blind Mesh-to-CAD | OrbitScan AI-First Active Vision |
|---|---|
| Static mesh only — shiny plastics, deep pockets, lettering, and shadowed seams get guessed | **Live rig + optics control via MCP** — AI moves the turntable &amp; arm (`15°–65°`), zooms (`0.5×–4×`), toggles torch / 4-LED, sets focus &amp; EV, and inspects the real part directly |
| Occlusions discovered only after teardown | **Autonomous Next-Best-View (NBV) infill** detects blind spots, shoots extra views automatically, and rebuilds the mesh |
| Manual slice-and-fix loops across disconnected tools | **Zero-Touch Autopilot** chains scan → reconstruction → calibration → infill → cleanup → parametric CAD → independent review → single final ping |
| One agent grades its own homework | **Independent reviewer agent** (also authorized to use OrbitScan MCP &amp; `cad_inspect` close-ups) checks silhouette overlays, tolerances, and hashes before notifying you |

1. **One-Button Zero-Touch Autopilot:** Press Start (in Studio or the physical `GPIO 27` button) → 360° multi-ring scan → Blur-BG reconstruction → ArUco true-mm calibration → NBV gap infill → mesh cleanup → AI parametric CAD → independent review → single final notification.
2. **Live Visual Eyes on the Real Part:** Instead of guessing from photogrammetry artifacts alone, the AI captures targeted close-ups of fine creases, bosses, lettering, and deep cavities, then reprojects candidate CAD wireframes and millimeter grids directly onto those calibrated photos.
3. **Autonomous Verification Before You Look:** Confidence-masked, false-floor-aware deviation checks plus a fresh independent reviewer agent sign off the deliverables before Studio pings you that the part is ready for inspection.
4. **Full Manual Mode Anytime:** Handheld no-mat scans, manual Lazy Susan turntables, manual rig jogging, direct 3D mesh editing, caliper measurements, and direct `.3mf` slicer export all work standalone without enabling AI rig control.

---

## How It Works

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/anim_ai_rig_control.svg" alt="Animated simulation of AI controlling AutoRig XL and iPhone optics via Active Vision MCP" width="100%" />
    </td>
    <td width="50%">
      <img src="docs/images/anim_xl_scanning.svg" alt="Animated simulation of OrbitScan AutoRig XL scanning an object on a rotating Ø520 mm ArUco platter" width="100%" />
    </td>
  </tr>
  <tr>
    <td colspan="2">
      <img src="docs/images/anim_cad_creation.svg" alt="Animated simulation of a raw 3D scan being reconstructed into a watertight parametric CAD solid" width="100%" />
    </td>
  </tr>
</table>

### Hardware Renders &amp; Wiring Gallery

<table>
  <tr>
    <td align="center" width="50%">
      <img src="cad/autorig_xl/autorig_xl_studio_front.png" alt="OrbitScan AutoRig XL (450 mm Large-Part Edition) — Front Studio Render" width="100%" />
      <br />
      <sub><strong>AutoRig XL (450 mm · Bench-Tested Prototype; 4-LED Ring Untested)</strong><br />Ø520 mm 8-wedge platter on six printed rollers, planetary NEMA 17 tilt + 15° home switch (all parts ≤ 212 mm)</sub>
    </td>
    <td align="center" width="50%">
      <img src="cad/motorized_rig/autorig_v3_studio_front.png" alt="OrbitScan AutoRig Compact (202 mm Desktop Edition) — Front Studio Render" width="100%" />
      <br />
      <sub><strong>AutoRig Compact (202 mm · WIP Untested)</strong><br />100% support-free STLs (934 g manual / 1202 g motorized), Ø12 mm Start-Scan button &amp; coaxial 4-LED halo</sub>
    </td>
  </tr>
</table>

<details>
<summary><strong>Visual Gallery: $0 Manual XL, Two-Color ArUco Platters, Rear Views &amp; Smoke-Free Wiring (click to expand)</strong></summary>

<table>
  <tr>
    <td align="center" width="33%">
      <img src="cad/assembly_guides/images/xl_manual/finished.png" alt="$0 Printed Manual XL Turntable" width="100%" />
      <br />
      <sub><strong>$0 Printed Manual XL</strong> — upgradeable later with zero wasted parts</sub>
    </td>
    <td align="center" width="33%">
      <img src="cad/assembly_guides/images/xl_manual/4-3-markers.png" alt="Built-In Two-Color ArUco 8-Wedge Platter" width="100%" />
      <br />
      <sub><strong>Two-Color ArUco Platter</strong> — markers printed straight into all 8 wedges</sub>
    </td>
    <td align="center" width="33%">
      <img src="cad/autorig_xl/autorig_xl_studio_rear.png" alt="AutoRig XL Rear &amp; Landscape Cradle View" width="100%" />
      <br />
      <sub><strong>AutoRig XL Rear</strong> — dual-stepper frame &amp; landscape phone cradle</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="33%">
      <img src="cad/motorized_rig/autorig_v3_studio_rear.png" alt="AutoRig Compact Rear View" width="100%" />
      <br />
      <sub><strong>AutoRig Compact Rear</strong> — compact cradle &amp; electronics bay</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/wiring/beginner_wiring_xl_dual_stepper.png" alt="Color-Coded XL Dual-Stepper Wiring Diagram" width="100%" />
      <br />
      <sub><strong>XL Dual-Stepper Wiring</strong> — color-coded ESP32 + 2× TMC2209 guide</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/wiring/visual_bench_bringup_steps.png" alt="6-Step Smoke-Free Bench Bring-Up Flowchart" width="100%" />
      <br />
      <sub><strong>6-Step Bench Bring-Up</strong> — safe smoke-free power &amp; Vref checks</sub>
    </td>
  </tr>
</table>

</details>

---

## AI Rig Control &amp; Active Vision MCP

<img src="docs/images/orbitscan_active_vision_loop.svg" alt="OrbitScan Studio Closed-Loop AI Active Vision &amp; Safety Interlocks" width="100%" />

> **Safety defaults:** **Off by default** (UI toggle or `ORBITSCAN_ALLOW_AI_RIG_CONTROL=1`; `=0` hard-locks it off) · **Per-session Arm AI Rig Control** required · **Homed arm clamped to `15°–65°`** with auto optics reset &amp; `/stop` e-stop · **Loopback-only MCP** (`127.0.0.1` / `localhost` / `[::1]`) with **separate `cad_inspect` and `mesh_nbv` shot budgets** adjustable up to **`100`** anytime — authorized for both the **CAD builder** and **fresh independent reviewer agents** (`purpose="cad_inspect"` only, overlays under `work/review_*.png`).

<details>
<summary><strong>Explore All 20 OrbitScan MCP Tools (plus 61-tool <code>meshkit</code> MCP) &amp; Try a Read-Only CLI Check (click to expand)</strong></summary>

| Category | Tool | Mode | Purpose |
|---|---|---|---|
| **Active Vision (5)** | `active_vision_status` | Read-Only | Check opt-in consent, arm state, split shot budgets, homing &amp; phone readiness |
| | `plan_nbv_views` | Read-Only | Rank occluded/low-coverage mesh regions and propose safe NBV poses |
| | `capture_active_closeup` | Motion *(Armed)* | Aim turntable + arm (`15°–65°`), set zoom/light/focus/EV &amp; return ready `.jpg` + `camera_pose` |
| | `execute_nbv_infill` | Motion *(Armed)* | Run sequential NBV infill sweep (`mesh_nbv`) without spending CAD close-up quota |
| | `overlay_cad_on_closeup` | Read-Only | Reproject candidate CAD wireframe onto a close-up photo for visual fit |
| **Metrology, Frame &amp; Photo-Grid (10)** | `inspect_scan_mesh` | Read-Only | Measure extents (mm), volume, watertightness, scale sanity &amp; components |
| | `slice_cross_sections` | Read-Only | Slice calibrated contour cross-sections along X, Y, or Z stations |
| | `raycast_surface_profile` | Read-Only | Sample surface profile elevations and wall thickness via BVH rays |
| | `detect_primitive_features` | Read-Only | Extract dominant planes, circular holes/bosses &amp; symmetry axes |
| | `scan_part_frame` | Read-Only | Recover confidence-masked upright `+Z` &amp; `X=0` bilateral symmetry frame |
| | `project_3d_grid` | Read-Only | Render a labeled mm coordinate grid &amp; named 3D probe points onto calibrated photos |
| | `triangulate_photo_feature` | Read-Only | Triangulate a 3D feature point from `≥2` calibrated photos via DLT + LM refinement |
| | `compare_cad_to_scan` | Read-Only | Confidence-masked, false-floor-aware ICP deviation, signed hotspots &amp; scale-aware grade |
| | `qa_printability` | Read-Only | Audit manifoldness, overhangs, walls, stability-ranked orientations &amp; 14-printer fit |
| | `render_comparison_views` | Read-Only | Render multi-angle comparison PNGs of scan vs candidate CAD |
| **CAD Job Queue (5)** | `heartbeat_mcp_agent` | Queue | Keep an external MCP CAD agent registered as online |
| | `list_pending_cad_jobs` | Queue | List queued Mesh-to-CAD jobs awaiting claim |
| | `claim_cad_job` | Queue | Claim a job and receive its workspace paths &amp; spec |
| | `report_cad_progress` | Queue | Stream stage, progress % &amp; status log updates back to Studio UI |
| | `submit_cad_result` | Queue | Return rebuilt `.stl`/`.step`/source deliverables for automated QA |

```bash
# Quick read-only check against your running local Studio (loopback-only):
./bin/orbitscan-mcp --cli active_vision_status --args '{"session_id":"<id>"}'
```

Paired with the **61-tool `meshkit` MCP/CLI server** (`./bin/meshkit-mcp` / `./bin/meshkit list`) for `photo_reproject`, `scan_remove_plane`, `qa_preflight`, `review_packet`, `verify_bundle`, and SolidCraft automation. Full tool schemas &amp; adapter setup: [`skills/mesh-to-cad/TOOLS.md`](skills/mesh-to-cad/TOOLS.md) · [`skills/mesh-to-cad/CAD_ADAPTERS.md`](skills/mesh-to-cad/CAD_ADAPTERS.md)

</details>

---

## Pick Your Workflow &amp; Rig

OrbitScan is **AI-first by design** — arm your rig and let the AI run the full physical-to-CAD loop — while keeping every **manual** capture, calibration, editing, and slicing tool ready standalone whenever you want hands-on control.

| Path | Hardware Cost | Best For | Status | Start Here |
|---|---:|---|---|---|
| **Zero-Touch AI Autopilot + Live Rig Control** | **`~$41–85`** | **1 button press (`GPIO 27` or UI Start) → Scan → NBV Infill → Clean → AI CAD → Review → Final Ping** | **Flagship · Opt-in + Armed** | [`#ai-rig-control--active-vision-mcp`](#ai-rig-control--active-vision-mcp) |
| **Motorized AutoRig (Guided / Manual)** | **`~$41–85`** | Automated 360° rings + tilt arm (`202 mm` Compact or `520 mm` XL, ESP32 + TMC2209) | **XL Prototype · Compact WIP** | [`ASSEMBLY_AND_WIRING_GUIDE.md`](docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md) |
| **`$0` Printed Manual Rig** | **`$0`** | Support-free Lazy Susan (`164 g`), Standard (`934 g`), or XL (`2.9 kg`) — upgradable later | **Ready / Printable** | [`cad/print_plates/README.md`](cad/print_plates/README.md) |
| **Handheld (No-Mat) Manual Mode** | **`$0`** | Fast scans with just an iPhone (scale from 1 known mm dimension, print or AI-CAD later) | **Ready Now** | [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md) |

### Core Capabilities

<table>
  <tr>
    <td valign="top" width="33%">
      <strong>🤖 AI Rig Control &amp; Live Visual Eyes</strong><br /><br />
      Opt-in AI moves the rig (<code>15°–65°</code>), controls iPhone zoom (<code>0.5×–4×</code>), torch / 4-LED, focus &amp; EV for NBV infill sweeps and targeted CAD close-ups with wireframe overlays, returning ready <code>.jpg</code> + exact <code>camera_pose</code>. Separate <code>cad_inspect</code> &amp; <code>mesh_nbv</code> budgets adjust up to <strong>100 shots</strong> anytime.
    </td>
    <td valign="top" width="33%">
      <strong>🧠 Zero-Touch Autopilot &amp; Parametric CAD</strong><br /><br />
      Choose AI provider/model upfront in <strong>New Project Setup</strong>. Chains scan → Blur-BG rebuild → NBV infill → cleanup → <strong>SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d</strong>, or Custom MCP/CLI, with auto-staged reprojection JSON, independent MCP-enabled review, QA guidance &amp; manual pass override (<a href="skills/mesh-to-cad/SKILL.md">Skill</a>).
    </td>
    <td valign="top" width="33%">
      <strong>📐 Photo-First Metrology &amp; 3D Triangulation</strong><br /><br />
      True-mm ArUco mats / 2-color <code>.3mf</code> platters, <code>aruco_only</code> vs caliper-confirmed scale tracking, confidence-masked &amp; false-floor-aware deviation audits, signed hotspots, <code>scan_part_frame</code>, <code>project_3d_grid</code>, multi-view <code>triangulate_photo_feature</code> &amp; same-project flip stitching (<a href="docs/CALIBRATION_AND_CAPTURE_GUIDE.md">Capture Guide</a>).
    </td>
  </tr>
  <tr>
    <td valign="top" width="33%">
      <strong>⚡ Apple Silicon GPU &amp; Flexible Capture</strong><br /><br />
      Native <strong>RealityKit + Metal</strong> (<code>swift-engine</code> ABI v2) &amp; cross-platform COLMAP. Connect via <strong>USB-C Direct</strong> (<code>usbmuxd</code>) or <strong>Wi-Fi</strong> using Safari (<code>/phone</code>), MPL-2.0 <a href="docs/IOS_COMPANION.md"><code>orbitscan-ios</code></a> (48 MP, manual focus/EV, LiDAR), or AirDrop import — with live iPhone battery level &amp; 1-click project ZIP export.
    </td>
    <td valign="top" width="33%">
      <strong>🛠️ Full Manual Mode &amp; Direct Editing</strong><br /><br />
      Run everything hands-on anytime: handheld no-mat capture, manual Lazy Susan turntables, manual rig jogging, 3D caliper measurements, circle-to-edit mesh cleanup, crease-split 3D viewport inspection, and live flat/<code>45°</code> bed-fit badges for 14 printers.
    </td>
    <td valign="top" width="33%">
      <strong>🔌 Local Privacy, Multi-Provider &amp; 6 Extensions</strong><br /><br />
      Direct <strong>Claude Code</strong>, <strong>OpenCode</strong>, <strong>T3 Code Harness</strong>, <strong>Gemini API</strong>, <strong>Anthropic</strong>, <strong>OpenAI</strong>, <strong>OpenRouter</strong>, local <strong>Ollama / LM Studio / llama.cpp</strong>, or <code>mcp.json</code>. Camera photos stay private unless opted in. 1-click <code>.3mf</code> plates + 6 manufacturing pipeline extensions.
    </td>
  </tr>
</table>

---

## 5-Minute Quick Start

```bash
# 1. Clone & install (Python 3.11+)
git clone https://github.com/hone1er/orbitscan-studio.git
cd orbitscan-studio
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

# 2. Launch OrbitScan Studio → open https://localhost:8443
chmod +x start_orbitscan.sh
./start_orbitscan.sh
```

*Apple Silicon macOS compiles the native RealityKit GPU engine automatically on first launch; Linux / Intel macOS runs the full server, capture hub, metrology, AI Mesh-to-CAD, MCP, print plates, extensions &amp; tests.*

<details>
<summary><strong>Guided Walkthrough: New Project Setup, Capture Modes &amp; Background Builds (click to expand)</strong></summary>

1. **Create a project &amp; open `https://localhost:8443`:** Each scanned part is its own project (**+ New** in the header). Select your scan mode, printer profile, material, **AI provider/model**, and optional **Zero-Touch Autopilot** right when creating the project. Studio and your iPhone always follow the same open project.
2. **Connect your iPhone (Step 3 of Onboarding):** Tether via **Apple USB-C Direct** (`usbmuxd` auto-detected) or **Local Wi-Fi** (QR code / `.local`), using Mobile Safari (`/phone`), [`orbitscan-ios`](docs/IOS_COMPANION.md), or **+ Import 48MP Photos** via AirDrop.
3. **Choose capture mode:**
   - **Handheld (No-Mat):** Walk around the part, then enter **1 Known Dimension (mm)** in the 3D Viewport to lock true-mm scale.
   - **Calibrated ArUco Mat (`macro` / `standard` / `xl_450`):** Print at 100% scale on matte cardstock (or toggle **Built-In Multi-Color ArUco Platter** in **Print Rig**).
4. **Build in the background &amp; verify:** Click **Build Calibrated Millimeter STL** — processing continues safely on your Mac if you lock your phone, with optional browser/macOS/`ntfy.sh` completion pings. Check with the **3D Caliper (mm)** and **Print-Bed Fit Badge**, flip-and-rescan in the same project if prompted, then choose **Print this scan**, **Mesh → CAD**, or **Extensions &amp; Pipelines**.

More setup &amp; troubleshooting tips (USB-C tether, Firewall, Safari TLS): [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md)

</details>

---

## Hardware Readiness &amp; Print Kits

| Rig / Capture Option | Status | Purchased Hardware | Printed Parts (Support-Free) | `.3mf` Plates (`220×220` / `H2D`) | Guides &amp; Interactive Sim |
|---|---|---|---|---|---|
| **Handheld (No-Mat)** | **Ready Now** | `$0` *(iPhone only)* | None | — | [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md) |
| **Manual Lazy Susan (`$0` / 608ZZ)** | **Ready Now** | `$0` *(or 1× 608ZZ + BBs)* | 4–5 pcs (`164–170 g`) | `3` / `2` | [`lazy_susan_zero_hw`](cad/print_plates/lazy_susan_zero_hw/PRINT_GUIDE.md) · [`lazy_susan_bearing`](cad/print_plates/lazy_susan_bearing/PRINT_GUIDE.md) |
| **Manual Standard (`202 mm`)**, upgradable | **Printable** *(sim-verified)* | `$0` | 19 pcs (`934 g`) | `8` / `4` | [Guide](cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) · [Upgrade Kit](cad/print_plates/compact_upgrade/PRINT_GUIDE.md) (`280 g`) |
| **Manual XL (`520 mm`)**, upgradable | **Printable** *(sim-verified)* | `$0` | 50 pcs (`2920 g`) | `22` / `10` | [Guide](cad/print_plates/xl_manual_zero_hw/PRINT_GUIDE.md) · [Upgrade Kit](cad/print_plates/xl_upgrade/PRINT_GUIDE.md) (`390 g`) |
| **Motorized Compact (`202 mm`)** | **WIP · Untested HW** | `~$41` / `~$57` | 28 pcs (`1202 g`) | `9` / `5` | [Guide](cad/print_plates/compact_motorized/PRINT_GUIDE.md) · [BOM &amp; Wiring](cad/motorized_rig/BOM_AND_WIRING.md) · [WebGL Sim](cad/motorized_rig/autorig_animation.html) |
| **Motorized XL (`520 mm`)** | **Prototype · Bench-Tested** *(no 4-LED)* | `~$74` / `~$85` | 61 pcs (`3310 g`) | `24` / `11` | [Guide](cad/print_plates/xl_motorized/PRINT_GUIDE.md) · [BOM &amp; Wiring](cad/autorig_xl/BOM_AND_WIRING.md) · [WebGL Sim](cad/autorig_xl/autorig_xl_animation.html) |

<details>
<summary><strong>Build Guides, Calibration Mats &amp; Safety-First ESP32 Firmware Details (click to expand)</strong></summary>

<table>
  <tr>
    <td align="center" width="240">
      <img src="assets/calibration_mats/orbitscan_mat_standard.png" alt="Standard DICT_5X5_250 ArUco Calibration Mat" width="220" />
      <br />
      <sub><code>DICT_5X5_250</code> Standard Mat (also <code>macro</code> &amp; 3×3 tiled <code>xl_450</code>)</sub>
    </td>
    <td valign="top">
      <ul>
        <li><strong>Parts &amp; Bring-Up:</strong> <a href="HIGH_PRECISION_BUILD_PARTS.md">Master Shopping List</a> · <a href="BENCH_QUICKSTART.md">Bench 1-Page Card</a> · <a href="docs/BENCH_COMMISSIONING.md">Bench Commissioning Checklist</a></li>
        <li><strong>Capture &amp; Optics:</strong> <a href="docs/CALIBRATION_AND_CAPTURE_GUIDE.md">Calibration &amp; Capture Guide</a> · <a href="docs/PHOTOMETRIC_4LED_GUIDE.md">4-LED Photometric Stereo Guide</a> <em>(WIP / not yet physically bench-tested)</em></li>
        <li><strong>Wiring &amp; Assembly:</strong> <a href="docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md">10-Diagram Assembly &amp; Wiring Guide</a> · <a href="docs/wiring/wiring_viewer.html">Interactive Wiring Viewer</a> <em>(also browsable in-app via <code>/api/guides</code>)</em></li>
        <li><strong>ESP32-WROOM-32 Firmware (<code>firmware/esp32_orbitscan_rig/</code>):</strong> Drives turntable <code>EN</code> (<code>GPIO 23</code>) &amp; XL elevation <code>EN</code> (<code>GPIO 13</code>) <code>HIGH</code> at boot, defaults LEDs <code>OFF</code>, enforces <code>HTTP 409</code> unhomed stepper lock, <code>confirm_hardware: true</code>, pre-home <code>arm_probe_deg</code> (<code>-2°</code>), optional <code>1602A</code> I²C LCD or <a href="https://github.com/hone1er/orbitscan-screens">color screen</a> with a menu, physical Start-Scan button (<code>GPIO 27</code>), unauthenticated <code>/stop</code> e-stop (holding <code>ELEV_EN</code>), and signed ECDSA P-256 LAN OTA (<a href="firmware/esp32_orbitscan_rig/OTA_FLASHING.md"><code>OTA_FLASHING.md</code></a>).</li>
      </ul>
    </td>
  </tr>
</table>

</details>

---

## Extensions &amp; Multi-Step Pipelines

Chain post-export HTTP extensions sequentially with trigger gates (`prev_completed`, `prev_artifact_ready`, `prev_any_finished`), artifact forwarding, and pause/resume (`/api/pipelines`). Launch all 6 first-party extensions via `extensions/run_all.py`:

| Extension | What It Does | Docs |
|---|---|---|
| **DFM &amp; Printability Inspector** | Automated wall-thickness, overhang &amp; manufacturability check | [`extensions/dfm_inspector/`](extensions/dfm_inspector/README.md) |
| **Cost &amp; Margin Estimator** | Filament, machine-time &amp; pricing calculator | [`extensions/cost_estimator/`](extensions/cost_estimator/README.md) |
| **CNC Stock &amp; 2D DXF/SVG Prep** | Stock bounding boxes and 2D CAM projection exports | [`extensions/cnc_cam_prep/`](extensions/cnc_cam_prep/README.md) |
| **Production Batch Nesting** | Multi-part `.3mf` plate nesting &amp; traveler sheets | [`extensions/production_batch/`](extensions/production_batch/README.md) |
| **Bambu Studio / Slicer** | Direct slicer handoff and slicing automation | [`extensions/bambu_studio/`](extensions/bambu_studio/README.md) |
| **Webhook (Example)** | Outbound custom HTTP integration template | [`extensions/webhook_example/`](extensions/webhook_example/README.md) |

Also supports the standalone **Shopify** storefront extension ([`orbitscan-shopify-extension`](https://github.com/hone1er/orbitscan-shopify-extension)) — full architecture in [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md).

---

## Architecture

```mermaid
flowchart LR
    subgraph Capture["Capture & Hardware"]
        IPH["iPhone: Safari (/phone) · orbitscan-ios (MPL-2.0) · 48MP AirDrop"]
        LINK["Apple USB-C Direct (usbmuxd) or Local Wi-Fi (LAN IP / .local)"]
        RIG["Optional: Manual / $0 Test Unit / ESP32 AutoRig Compact & XL"]
        IPH --> LINK
        RIG -.->|"Button + Motion Webhook"| API
    end

    subgraph Studio["OrbitScan Studio (FastAPI + Leaf TLS)"]
        API["REST + WebSocket + SSE (/api/*)"]
        RECON["RealityKit GPU / COLMAP → ArUco Metrology → CAD Cleanup"]
        CAD["AI Mesh-to-CAD + Active Vision / NBV + bin/orbitscan-mcp"]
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

<details>
<summary><strong>Sequence Diagram: Zero-Touch Autopilot &amp; Active Vision Closed Loop (click to expand)</strong></summary>

```mermaid
sequenceDiagram
    actor User
    participant Rig as "AutoRig + iPhone"
    participant Studio as "OrbitScan Studio"
    participant Recon as "RealityKit / COLMAP"
    participant Builder as "AI CAD Builder (MCP)"
    participant Review as "Independent Reviewer (MCP)"

    User->>Studio: "Press Start (or GPIO 27 Button)"
    Studio->>Rig: "360° Multi-Ring Auto-Scan"
    Rig-->>Studio: "96 Calibrated Frames"
    Studio->>Recon: "Blur-BG Reconstruction + ArUco Scale"
    Recon-->>Studio: "Initial Mesh (mm)"
    opt "AI Rig Control Armed & Enabled"
        Studio->>Rig: "Single-Pass NBV Infill Sweep"
        Rig-->>Studio: "Extra Occlusion Frames"
        Studio->>Recon: "Rebuild + Clean Watertight Mesh"
    end
    Studio->>Builder: "Dispatch Mesh-to-CAD Job + mcp.json"
    loop "Targeted Verification (cad_inspect)"
        Builder->>Rig: "capture_active_closeup + wireframe overlay"
        Rig-->>Builder: "Calibrated Close-Up Photo"
    end
    Builder->>Review: "review_packet (review.md / review.json)"
    Review-->>Rig: "Optional Read-Only / cad_inspect Verify"
    Review-->>Studio: "review_record (pass) + verify_bundle"
    Studio-->>User: "Single Final Notification (Ready for Inspection)"
```

</details>

<details>
<summary><strong>Project Directory Map (click to expand)</strong></summary>

```text
orbitscan-studio/
├── backend/                     # FastAPI server, photogrammetry, metrology, AI CAD, Active Vision, pipelines
│   ├── server.py                # Main REST + WebSocket + SSE app & session lifecycle
│   ├── vision_pipeline.py       # RealityKit / COLMAP orchestration & quality gating
│   ├── mesh_metrology.py        # ArUco Umeyama SVD true-mm scaling & 3D metrics
│   ├── cad_cleanup.py           # Taubin smoothing, plane snap & optional M2–M8 hole re-bore
│   ├── cad_agent/               # Modular AI Mesh-to-CAD package, prompts, runners, routes & schemas
│   ├── cad_vision.py            # Scan renders, measured cuts & error overlays for the AI
│   ├── cad_adapters.py          # SolidCraft, Fusion 360, FreeCAD, OpenSCAD, Build123d, Custom
│   ├── cad_sandbox.py           # Isolated subprocess sandbox for CAD scripts & adapters
│   ├── mcp_mesh_tools.py        # 20 MCP tools: 10 metrology/frame/photo-grid + 5 CAD job + 5 Active Vision / rig tools
│   ├── active_vision.py         # 3D feature aim solver, NBV planner & CAD wireframe photo overlay
│   ├── active_vision_routes.py  # Fail-closed Active Vision routes, arming, budgets & optics reset
│   ├── guides.py                # Allowlisted Build, Wiring, Print-Kit & Setup Guides Hub API
│   ├── auth_matrix.py           # Declarative route auth tiers & per-device allow_cad_exec guard
│   ├── extensions.py            # Generic HTTP extension host & secure artifact proxy
│   ├── pipelines.py             # Multi-step extension pipeline choreography & resume
│   ├── print_kits.py            # 1-click .3mf plate serving, custom-bed packing & slicer launch
│   ├── printer_profiles.py      # 14 curated 3D printers + flat/45° diagonal fit solver
│   ├── rig_controller.py        # ESP32 AutoRig Compact/XL discovery, telemetry & safety guards
│   └── security.py              # Cookie/token auth, host allowlist, SSRF & path-confinement guards
├── frontend/                    # Zero-build native ES-module web apps (vendored three.js + strict CSP)
├── swift-engine/                # Native Apple Silicon RealityKit Photogrammetry CLI (SwiftPM)
├── bin/                         # orbitscan-mcp, meshkit, meshkit-mcp, solidcraft
├── skills/                      # 11 agent skills (scan-to-print-pipeline, mesh-to-cad, solidcraft-cad, ...)
├── extensions/                  # 6 first-party extensions + run_all.py
├── cad/                         # Parametric CAD generators, STLs, assembly guides & .3mf print plates
├── firmware/esp32_orbitscan_rig/# PlatformIO ESP32-WROOM-32 v0.3.0 firmware
├── assets/calibration_mats/     # macro, standard & 3×3 xl_450 ArUco PDFs + two-color .3mf plates
├── docs/                        # Guides, wiring schematics & SVG diagrams (docs/images/)
├── tools/                       # 61-tool meshkit CLI/MCP, hypermesh_benchmark, swift_engine_build, sign_firmware, deploy
└── tests/                       # Full pytest suite (E2E, metrology, AI/MCP, pipelines, OSS hygiene)
```

</details>

---

## API &amp; Security

- **Local-only TLS &amp; strict CSP** — leaf-only TLS (`ca=False`, `0600` key), `TrustedHostMiddleware`, vendored offline `three.js` with zero `'unsafe-inline'` `script-src`.
- **Fail-closed AI execution &amp; rig control** — `ORBITSCAN_ALLOW_CAD_CODE_EXEC` and `ORBITSCAN_ALLOW_AI_RIG_CONTROL` both stay **off** until explicitly enabled (`=0` hard-locks off); per-session arming + loopback-only MCP.
- **Zero secret or PII exposure** — declarative `backend/auth_matrix.py`, optional `ORBITSCAN_API_TOKEN` cookie/header auth, `usbmuxd` zero-UDID privacy, scoped `ORBITSCAN_RIG_TOKEN`.
- **Full docs:** [`SECURITY.md`](SECURITY.md) · [`.env.example`](.env.example)

<details>
<summary><strong>Full REST, WebSocket &amp; SSE API Reference (10 Areas — click to expand)</strong></summary>

| Area | Key Endpoints | Purpose |
|---|---|---|
| **Health, Ops &amp; Auth** | `GET /api/health`, `GET /api/ops/drain-status`, `GET /api/network/diagnostics`, `GET /api/config/public`, `POST /api/auth/session`, `PATCH /api/pairing/devices/{id}/capabilities` | Health, loopback/master drain check, Apple USB-C / LAN discovery, cookie auth &amp; per-device `allow_cad_exec` toggle |
| **Guides Hub** | `GET /api/guides`, `GET /api/guides/{id}`, `GET /guides/interactive/{slug}`, `GET /guides/media/{filename}` | Allowlisted in-app build, wiring, print-kit &amp; setup guides with sandboxed SVG/HTML viewers |
| **Projects** | `GET /api/projects/current`, `POST /api/projects/new`, `POST /api/projects/{id}/open` | Single open project shared across Studio and every paired phone |
| **Sessions &amp; Metrology** | `POST /api/sessions`, `POST .../upload`, `POST .../import-batch`, `POST .../reconstruct`, `POST .../cad-cleanup`, `POST .../open-in-slicer`, `GET .../export-zip`, `WS /ws/{id}` | Capture, RealityKit/COLMAP rebuild, flip ICP stitch, cleanup, slicer launch &amp; project ZIP download |
| **Printers &amp; `.3mf` Kits** | `GET /api/printers`, `POST /api/printers/check-fit`, `GET /api/printers/kits`, `POST .../open-in-slicer`, `GET .../download` | 14 printer profiles, bed-fit solver, slicer launch &amp; `.zip` kit download (`multicolor_platter=true`) |
| **Calibration Mats** | `GET /api/calibration-mat?preset=…&amp;paper=…`, `GET /api/calibration-mat/3mf?preset=…&amp;plate=…`, `POST /api/calibration-mat/open-in-slicer` | Paper PDFs and two-color `.3mf` platters / drop-in plates |
| **AI Mesh → CAD &amp; MCP** | `GET/POST /api/cad-agent/status\|config`, `GET /api/cad-agent/local-models`, `POST .../test-connection`, `GET .../mcp-config`, `POST .../run`, `POST .../execution-consent` | Multi-provider AI connectors, CAD adapters &amp; universal `mcp.json` |
| **Active Vision &amp; Rig Control** | `GET .../active-vision/status`, `POST .../arm`, `POST .../budget`, `POST .../plan-nbv`, `POST .../capture`, `POST .../execute-nbv` | Fail-closed AI rig control status, arming, anytime shot-budget updates, NBV &amp; close-ups |
| **Extensions &amp; Pipelines** | `GET /api/extensions`, `GET /api/extensions/store`, `POST .../run`, `GET/POST /api/pipelines`, `POST /api/pipelines/{id}/run`, `POST .../resume` | Generic HTTP extension host &amp; chained pipeline choreography |
| **Motorized Rig &amp; Button** | `GET/POST /api/rig/discover`, `GET /api/rig/status`, `POST /api/rig/config\|jog\|leds`, `GET /api/rig/events` *(SSE)* | AutoRig Compact/XL control, `arm_probe_deg`, homing interlocks &amp; GPIO 27 button events |

</details>

<details>
<summary><strong>Detailed Security Architecture (click to expand)</strong></summary>

Leaf-only local TLS (`ca=False`, `0600` key) with `TrustedHostMiddleware`, vendored offline `three.js` with zero-`'unsafe-inline'` `script-src` CSP, declarative `backend/auth_matrix.py` tiers (default-OFF per-device `allow_cad_exec` on paired phones), optional `ORBITSCAN_API_TOKEN` cookie/header auth (raw tokens never in query strings; remote slicer handoffs use 120 s single-`.3mf` HMAC links), loopback/master gate on `/api/ops/drain-status` and host-admin routes, official Google Gemini API host pinning, zero executable paths over HTTP, local code and agent runs that stay off until you allow them (`ORBITSCAN_ALLOW_CAD_CODE_EXEC=0` blocks CAD jobs from running local code or agents) and run in stripped-env subprocesses, fail-closed AI rig control (`ORBITSCAN_ALLOW_AI_RIG_CONTROL` off by default / `=0` hard lock, per-session arming, bounded shot caps up to 100, homed-arm check, optics auto-reset, and loopback-only MCP control), `usbmuxd` zero-UDID privacy, scoped `ORBITSCAN_RIG_TOKEN`, and strict path-traversal / SSRF / sandbox defenses.

</details>

---

## Contributing, License &amp; Support

```bash
pip install -e ".[dev]"
.venv/bin/ruff check backend tests cad tools extensions docs/wiring bin
.venv/bin/pytest -v
```

- **Community:** [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) · [`SECURITY.md`](SECURITY.md) · [`CHANGELOG.md`](CHANGELOG.md)

| Scope | License | Details |
|---|---|---|
| **Studio Software, Web UI, MCP, Extensions, Swift Engine &amp; ESP32 Firmware** | **GNU AGPL-3.0-or-later** | [`LICENSE`](LICENSE) — modified versions (incl. SaaS) stay open source under AGPLv3 |
| **3D-Printable CAD, STLs, `.3mf` Plates, Calibration Mats &amp; Wiring Diagrams** | **CERN-OHL-S v2.0** | [`HARDWARE_LICENSE`](HARDWARE_LICENSE) — modified hardware designs share sources |
| **Native iOS Companion App** ([`hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios)) | **Mozilla Public License 2.0** | [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md) — open source &amp; App Store compatible |

**Support OrbitScan (100% Free &amp; Open Source):** [Sponsor on GitHub](https://github.com/sponsors/hone1er) ([`.github/FUNDING.yml`](.github/FUNDING.yml)), set `ORBITSCAN_DONATION_URL` in `.env` for self-hosted footer links, star the repo, or share print/bench feedback and PRs!
