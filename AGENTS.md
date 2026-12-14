# OrbitScan Studio — Agent Guide (`AGENTS.md`)

This repository contains **OrbitScan Studio**, an open-source single-iPhone photogrammetry (handheld no-mat & ArUco-calibrated), USB-C / Wi-Fi capture, open-hardware 3D scanning, multi-extension pipeline, and AI Mesh-to-CAD studio.

---

## Mesh-to-CAD Reverse-Engineering Skill

When asked to inspect a 3D scan, measure a mesh, rebuild a scanned plastic part in CAD, or audit printability, **read and follow [`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md)** first.

- **MCP & CLI Tool Server:** `./bin/orbitscan-mcp` (speaks JSON-RPC 2.0 MCP over stdio AND supports `--cli <tool> --args '<json>'`). See [`skills/mesh-to-cad/TOOLS.md`](skills/mesh-to-cad/TOOLS.md).
- **CAD Adapters:** CAD-agnostic across SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d/CadQuery, and local-only Custom MCP/CLI. See [`skills/mesh-to-cad/CAD_ADAPTERS.md`](skills/mesh-to-cad/CAD_ADAPTERS.md).
- **AI Providers & Harnesses:** Supports **T3 Code Harness** (`t3_code`), **official Google Gemini API** (`generativelanguage.googleapis.com/v1beta`), **Anthropic Claude**, **OpenAI**, **OpenRouter**, **Local Ollama / LM Studio / llama.cpp**, and **External Agents** via universal `mcp.json` (`GET /api/cad-agent/mcp-config`).

---

## Key Architecture & Docs Map

- **Setup & Connection Guide:** [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md) (Apple Silicon USB-C direct tether via `usbmuxd`, LAN IP / `.local` Wi-Fi, Safari TLS, RealityKit vs COLMAP)
- **Extensions & Multi-Step Pipelines:** [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md) (`backend/extensions.py`, `backend/pipelines.py`, `extensions/bambu_studio/`, `extensions/webhook_example/`)
- **1-Click `.3mf` Print Plates:** [`cad/print_plates/README.md`](cad/print_plates/README.md) (`backend/print_kits.py`, `cad/build_print_plates.py`)
- **Native iOS Companion App (`MPL-2.0`):** [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md) ([`hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios))

---

## Repository Conventions & Safety Rules

- **Licensing & SPDX:**
  - Software, backend, frontend, extensions, tools, tests, firmware: **AGPL-3.0-or-later** (`LICENSE`) — add `SPDX-License-Identifier: AGPL-3.0-or-later` to every new source file.
  - 3D hardware CAD (`cad/**`), calibration mats (`assets/calibration_mats/**`), wiring schematics (`docs/wiring/**`): **CERN-OHL-S-2.0** (`HARDWARE_LICENSE`) — add `SPDX-License-Identifier: CERN-OHL-S-2.0` to every new CAD/wiring script.
- **Zero PII / Zero Secrets:** Never commit personal absolute home paths, private hostnames, LAN IPs, Wi-Fi credentials, API keys, `.env`, `.certs/`, or `scans/`.
- **Quality Gates (run before finishing changes):**
  ```bash
  .venv/bin/ruff check backend tests cad tools extensions docs/wiring bin
  .venv/bin/pytest -v
  ```
- **Hardware Status:** Motorized rigs (`cad/motorized_rig/` Compact and `cad/autorig_xl/` XL) are CAD-verified & simulated but **not yet physically bench-tested** — preserve all firmware safety interlocks (`GPIO 23` / `GPIO 13` EN high at boot, `HTTP 409` unhomed stepper lock, `confirm_hardware: true`, `arm_probe_deg` direction probe, and holding `ELEV_EN` on `/stop`).
- **AI / Code-Exec Safety:** Keep `ORBITSCAN_ALLOW_CAD_CODE_EXEC=0` by default, keep Google Gemini strictly pinned to `https://generativelanguage.googleapis.com/v1beta`, never accept executable paths over HTTP, and never expose UDIDs/serials from `usbmuxd`.
