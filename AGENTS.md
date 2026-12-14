# OrbitScan Studio — Agent Guide (`AGENTS.md`)

This repository contains **OrbitScan Studio**, an open-source single-iPhone photogrammetry, ArUco metrology, motorized 3D scanner, and AI Mesh-to-CAD studio.

---

## Mesh-to-CAD Reverse-Engineering Skill

When asked to inspect a 3D scan, measure a mesh, rebuild a scanned plastic part in CAD, or audit printability, **read and follow [`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md)** first.

- **MCP & CLI Tool Server:** `./bin/orbitscan-mcp` (speaks JSON-RPC 2.0 MCP over stdio AND supports `--cli <tool> --args '<json>'`). See [`skills/mesh-to-cad/TOOLS.md`](skills/mesh-to-cad/TOOLS.md).
- **CAD Adapters:** CAD-agnostic across SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d/CadQuery, and Custom MCP/CLI. See [`skills/mesh-to-cad/CAD_ADAPTERS.md`](skills/mesh-to-cad/CAD_ADAPTERS.md).
- **Universal `mcp.json`:** Fetch `GET /api/cad-agent/mcp-config` from a running OrbitScan Studio server or copy from `skills/mesh-to-cad/CAD_ADAPTERS.md`.

---

## Repository Conventions & Safety Rules

- **Licensing & SPDX:**
  - Software, backend, frontend, extensions, tools, tests, firmware: **AGPL-3.0-or-later** (`LICENSE`) — add `SPDX-License-Identifier: AGPL-3.0-or-later` to new source files.
  - 3D hardware CAD (`cad/**`), calibration mats (`assets/calibration_mats/**`), wiring schematics (`docs/wiring/**`): **CERN-OHL-S-2.0** (`HARDWARE_LICENSE`) — add `SPDX-License-Identifier: CERN-OHL-S-2.0` to new CAD/wiring scripts.
  - Native iOS Companion App lives in a separate **MPL-2.0** repo (`https://github.com/hone1er/orbitscan-ios`) for Apple App Store compatibility — see [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md).
- **Zero PII / Zero Secrets:** Never commit personal absolute home paths, private hostnames, LAN IPs, Wi-Fi credentials, API keys, `.env`, `.certs/`, or `scans/`.
- **Quality Gates (run before finishing changes):**
  ```bash
  .venv/bin/ruff check backend tests cad tools extensions docs/wiring bin
  .venv/bin/pytest -v
  ```
- **Hardware Status:** Both motorized rigs (`cad/motorized_rig/` Compact and `cad/autorig_xl/` XL) are CAD-verified & simulated but **not yet physically bench-tested** — preserve all firmware safety interlocks (`GPIO 23` / `GPIO 13` EN high at boot, `HTTP 409` unhomed stepper lock, `confirm_hardware: true`, `arm_probe_deg` direction probe, and holding `ELEV_EN` on `/stop`).
