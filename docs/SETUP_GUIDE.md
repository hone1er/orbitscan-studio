# OrbitScan Studio — Setup & Connection Guide

This guide walks you from a fresh clone to your first calibrated millimeter 3D scan, AI Mesh-to-CAD rebuild, and automated extension pipeline in under 5 minutes.

---

## 1. Prerequisites

| Platform | Photogrammetry Engine | Supported Features |
|---|---|---|
| **macOS (Apple Silicon — M1/M2/M3/M4+)** *(recommended)* | Native **RealityKit GPU** (`swift-engine`, built automatically by `./start_orbitscan.sh`) | Everything: GPU photogrammetry, Apple USB-C Direct Tether (`usbmuxd`), Wi-Fi capture, ArUco metrology, CAD cleanup, AI Mesh-to-CAD, 1-click `.3mf` plates, extensions & pipelines |
| **Linux / Intel macOS** | **COLMAP** (optional local install) or external mesh import | FastAPI server, iPhone Wi-Fi capture hub, ArUco metrology, CAD cleanup, AI Mesh-to-CAD + MCP (`bin/orbitscan-mcp`), 1-click `.3mf` plates, extensions, CAD generation & full test suite |

- **Python 3.11+** (tested on Python 3.11 & 3.12)
- **1 iPhone** (iPhone Safari `/phone` requires zero app install, or use the separate MPL-2.0 native app [`orbitscan-ios`](IOS_COMPANION.md))

---

## 2. Install & Launch

```bash
git clone https://github.com/hone1er/orbitscan-studio.git
cd orbitscan-studio

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
chmod +x start_orbitscan.sh
./start_orbitscan.sh
```

Open **`https://localhost:8443`** in your desktop browser. The built-in **3-Step Onboarding Wizard** walks you through **Step 1: Scan Mode & Target 3D Printer** → **Step 2: AI & CAD (Optional)** → **Step 3: Connect iPhone & Scan** (connecting your iPhone last, right when you are ready to shoot, with clear `On Your Mac` vs `On Your iPhone` cues).

> **Background Rebuilds & Completion Alerts:** Photogrammetry runs locally on your Mac even if you switch browser tabs or lock your iPhone. Enable optional browser push notifications, macOS Notification Center alerts, mutable completion chimes, or `ntfy.sh` alerts in the **Alerts** modal so you know the moment your mesh finishes.

> **Always-on macOS LaunchAgent & Safe Deploy (optional):** Run `bash tools/service/install_service.sh` so OrbitScan Studio stays available in the background on port `8443` (remove anytime via `bash tools/service/uninstall_service.sh`). For repeatable updates on a dedicated host (e.g. a closet Mac / RackMac), run `tools/service/deploy_rackmac.sh` — it checks loopback/master-only `GET /api/ops/drain-status` so restarts never interrupt active scans or CAD jobs, syncs Python deps, rebuilds `swift-engine` if stale, verifies `/api/health`, and rolls back automatically on failure.

> **Offline 3D Viewer & Strict CSP:** Studio vendors `three.js` locally under `frontend/assets/vendor/` with a zero-`'unsafe-inline'` `script-src` Content-Security-Policy, so the 3D viewport works completely offline on isolated studio LANs.

---

## 3. Connect Your iPhone (USB-C Direct or Wi-Fi)

OrbitScan Studio automatically detects every usable local network interface (exposed via `GET /api/network/diagnostics`) and embeds your LAN and USB-C IPs into its self-signed leaf TLS certificate:

### Option A — Apple Silicon USB-C Direct Tether *(Fastest, Zero Wi-Fi Lag)*
1. Plug your iPhone directly into your Mac with a USB-C (or Lightning-to-USB-C) cable and tap **Trust This Computer** if prompted.
2. Enable **Personal Hotspot → Allow Others to Join** (or USB networking) if your Mac does not already assign an iPhone USB link-local address (`169.254.x.x`).
3. Open the **Connect iPhone** panel in OrbitScan Studio — when `usbmuxd` and the Apple USB-C interface are detected, Studio shows your **USB-C Direct** badge and QR code for high-speed photo transfers with zero Wi-Fi congestion.

### Option B — Local Wi-Fi (Direct LAN IP or `.local` mDNS)
1. Ensure your Mac/Linux host and iPhone are on the same local Wi-Fi network.
2. Scan the QR code shown in OrbitScan Studio (defaults to your **Direct LAN IP** for instant reliability, with `.local` mDNS also shown).
3. On your first visit in iPhone Safari, accept the local self-signed HTTPS warning (**Show Details → visit this website**) — iOS requires HTTPS for live camera access on non-localhost origins.
4. Tip: Tap **Share → Add to Home Screen** on `/phone` to pin Bench Mode like a native app, or install the separate **MPL-2.0** SwiftUI companion app ([`docs/IOS_COMPANION.md`](IOS_COMPANION.md)) for 48 MP HEIF/ProRAW, manual ISO/shutter/focus lock, optional LiDAR depth, and a live view on your Mac.

### Option C — 48 MP AirDrop / Batch Import *(No Live Connection Needed)*
Shoot 36–80 sharp photos around your part using the native iPhone Camera app (1× wide lens, tap-and-hold **AE/AF Lock**), AirDrop them to your Mac, and click **`+ Import 48MP Photos`** on the filmstrip.

---

> **One project at a time:** each part you scan is its own project. Click **+ New** in the header for the next part, or the project name to reopen an older one. Your phone follows the project that is open in Studio.

---

## 4. Choose Your Capture Mode

| Mode | Hardware Needed | Best For |
|---|---|---|
| **Handheld (No-Mat)** | **Just your iPhone** (`$0`) | Quick scans of larger objects, field capture, or trying OrbitScan Studio in 2 minutes (lock true-mm scale afterward with 1-Click **Set 1 Known Dimension (mm)** in the 3D Viewport) |
| **Calibrated ArUco Mat + Manual Turntable** | Printed paper mat (`macro` 60 mm / `standard` 110 mm / `xl_450` 450 mm) + optional `$0` 3D-printed Lazy Susan or `$0` Upgradeable Manual Test Unit | Repeatable true-millimeter plastic-part scans (`target ±0.1–0.3 mm` in synthetic benchmarks) with 3-ring coverage radar & 2-pass top/bottom flip stitching |
| **Motorized AutoRig Compact / XL *(WIP · Untested HW)*** | 3D-printed rig + ESP32-WROOM-32 + motors ([`HIGH_PRECISION_BUILD_PARTS.md`](../HIGH_PRECISION_BUILD_PARTS.md)) | Hands-free 1-button multi-elevation sweeps *(see [`docs/BENCH_COMMISSIONING.md`](BENCH_COMMISSIONING.md), [`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`](wiring/ASSEMBLY_AND_WIRING_GUIDE.md), and [`firmware/esp32_orbitscan_rig/OTA_FLASHING.md`](../firmware/esp32_orbitscan_rig/OTA_FLASHING.md) before wiring or flashing)* |

**Two-color printer? Print the markers into the platter.** Instead of a paper mat, Studio can make `.3mf` files with the white and black parts already assigned to two filament slots:

- **Standard or XL turntable kit:** in **Print Rig**, turn on **Built-In Multi-Color ArUco Platter**. The plain platter or the eight plain rim wedges are replaced, so you don't print them twice.
- **Pocket turntable platter, or a 2 mm plate for any platter:** use **Calibration Mat & Accuracy Tips** in the Scan tab.

Scan with the matching mat preset (`standard`, `macro` or `xl_450`). Studio recognises the XL platter's markers by itself. These files are checked in software but have not been test-printed yet.

---

## 5. Connect AI Mesh-to-CAD & CAD Software (Optional)

Open the **Mesh → CAD** tab in OrbitScan Studio to reverse-engineer any scan into an editable parametric `.STEP` / `.STL` solid:

- **AI Providers & Harnesses:**
  - **Claude Code (`claude_code`) and OpenCode (`opencode`):** Studio runs the CLI installed on your Mac. Click **Allow Local Agent Runs** once to permit it.
  - **T3 Code Harness (`t3_code`):** Local `t3` CLI handoff (`antigravity:gemini-4-neon`, `antigravity:gemini-4-carbon`, `claudeAgent:claude-opus-5-5`, `claudeAgent:claude-sonnet-5-5`).
  - **Cloud APIs:** Official **Google Gemini API** (`https://generativelanguage.googleapis.com/v1beta` + `x-goog-api-key`), **Anthropic Claude**, **OpenAI**, **OpenRouter**, or **Custom OpenAI-compatible** (`https://`).
  - **Local Private AI:** **Ollama** (`127.0.0.1:11434`), **LM Studio** (`127.0.0.1:1234/v1`), or **llama.cpp / vLLM** with live local model discovery.
  - **External AI Coding Agents:** Click **Copy Universal `mcp.json`** (`GET /api/cad-agent/mcp-config`) to connect `./bin/orbitscan-mcp` directly into **Codex, Gemini CLI, Cursor, Antigravity, or any other MCP agent**.
- **CAD Adapters:** SolidCraft MCP, Autodesk Fusion 360, FreeCAD, OpenSCAD, Build123d / CadQuery, or local-only Custom MCP/CLI (see [`skills/mesh-to-cad/CAD_ADAPTERS.md`](../skills/mesh-to-cad/CAD_ADAPTERS.md)).
- **Paired Phone CAD Execution Toggle (`allow_cad_exec`):** When `ORBITSCAN_API_TOKEN` is enabled, paired iPhones/iPads can capture, reconstruct, and inspect CAD jobs, but triggering or resuming CAD execution from a paired device is **OFF by default** (`403`). Enable it per device from Studio on your Mac (**Paired Devices**, `PATCH /api/pairing/devices/{device_id}/capabilities`).

---

## 6. Connect Extensions & Multi-Step Pipelines (Optional)

Automate slicing, store staging, QA reports, or webhooks after a scan finishes:

- **All six bundled extensions at once:** Run `.venv/bin/python extensions/run_all.py` (DFM inspector, cost estimator, CNC prep, batch nesting, slicer and webhook).
- **Bambu Studio / OrcaSlicer / PrusaSlicer Connector:** Run `.venv/bin/python extensions/bambu_studio/server.py` (port `8520`).
- **Webhook Reference Connector:** Run `.venv/bin/python extensions/webhook_example/server.py` (port `8510`).
- **Shopify Print-to-Store Pipeline:** Separate repo [`hone1er/orbitscan-shopify-extension`](https://github.com/hone1er/orbitscan-shopify-extension) (port `8560`).
- Point OrbitScan Studio to any combination in the **Extension Store** or via `ORBITSCAN_EXTENSION_URLS` in `.env`, then chain them with trigger gates and artifact forwarding in the **Extensions & Pipelines** tab — see [`docs/EXTENSIONS.md`](EXTENSIONS.md).

---

## 7. Quick Troubleshooting

- **Port `8443` already in use:** Run `ORBITSCAN_PORT=8444 ./start_orbitscan.sh`, or stop an installed LaunchAgent with `bash tools/service/uninstall_service.sh`.
- **iPhone Safari cannot reach the Mac on Wi-Fi:**
  - Confirm both devices are on the same Wi-Fi subnet (disable Guest Wi-Fi / AP client isolation if enabled).
  - On macOS, open **System Settings → Network → Firewall → Options** and allow incoming connections for `python3` / Terminal (or switch to **USB-C Direct Tether**).
  - **Custom macOS packet-filter (`pf`) rules:** If your Mac loads custom non-Apple anchors in `/etc/pf.conf`, turning off the macOS Application Firewall does **not** affect `pf` — it may still drop inbound TCP connections on port `8443`. Add a scoped allow rule to your `pf` policy (for example: `pass in quick on en0 inet proto tcp from <phone-ip> to (en0) port 8443 flags S/SA keep state`) and reload `pf`, or use **USB-C Direct Tether**.
- **RealityKit reconstruction appears stalled:** Check the live progress log; you can adjust the watchdog timeout via `ORBITSCAN_RECON_STALL_TIMEOUT_S` in `.env` (default `300` seconds) or cancel cleanly from the UI (`POST /api/sessions/{id}/reconstruct/cancel`).
- **Self-signed certificate warning on iPhone:** Expected for local LAN/USB-C HTTPS. OrbitScan generates a leaf-only (`ca=False`) certificate locally in `.certs/` and never uploads keys anywhere. See [`SECURITY.md`](../SECURITY.md).
