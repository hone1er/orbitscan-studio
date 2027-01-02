# OrbitScan Studio — Agent Guide (`AGENTS.md`)

This repository contains **OrbitScan Studio**, an open-source single-iPhone photogrammetry (handheld no-mat & ArUco-calibrated), USB-C / Wi-Fi capture, open-hardware 3D scanning, generic Scan-to-CAD-to-Print engineering pipeline, multi-extension choreography, and AI Mesh-to-CAD studio.

---

## Generic Scan-to-CAD-to-Print Pipeline & Skills

When asked to inspect a 3D scan, measure a mesh, rebuild a scanned plastic part in CAD, audit printability, or run the full verification workflow, **read and follow [`skills/scan-to-print-pipeline/SKILL.md`](skills/scan-to-print-pipeline/SKILL.md) and [`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md)** first.

- **Unified 50+ Tool Geometry, QA, Render & Ledger Suite:** `./bin/meshkit list` (CLI) and `./bin/meshkit-mcp` (MCP stdio) — includes `scan_triage`, `scan_clean`, `scan_level`, `scan_align_icp`, `deviation_audit`, `cross_sections`, `qa_preflight`, `qa_audit`, `qa_thickness`, `qa_fit`, `qa_dfam`, `qa_orientations`, `qa_repair`, `qa_simplify`, `step_export`, `sc_run`/`sc_eval`/`sc_snapshot`/`sc_stl_to_step`, `render_sheet`, `render_compare`, `render_studio`, `photo_sheet`, `photo_measure`, `photo_compare`, `ledger_init`, `ledger_log`, `finish`, `review_packet`, `review_record`, `verify_bundle`, and `handoff`.
- **OrbitScan Core MCP & CLI Server:** `./bin/orbitscan-mcp` — 6 mesh tools plus 5 tools for claiming and returning Studio's CAD jobs (speaks JSON-RPC 2.0 MCP over stdio AND supports `--cli <tool> --args '<json>'`). See [`skills/mesh-to-cad/TOOLS.md`](skills/mesh-to-cad/TOOLS.md).
- **11 Specialized Skills (`skills/`, symlinked at `.agents/skills/` and `.claude/skills/`):**
  - `scan-to-print-pipeline` — End-to-end orchestrator (low-touch intake, `spec.json`, `ledger`, `finish`, independent review, `verify_bundle`, `handoff`).
  - `mesh-to-cad` — Universal CAD-agnostic 6-stage reverse-engineering playbook.
  - `scan-align-and-compare` — Triage, unit normalization, floor/table detection, leveling, ICP alignment, deviation & cross-section audits.
  - `solidcraft-cad` — Primary B-Rep CAD via SolidCraft MCP & `./bin/solidcraft` (`.sc`/`.step`/`.3mf`/`.stl`, GPU snapshots).
  - `watertight-mesh-cad` — Exact `manifold3d` CSG, smooth bends/warps, SDF blends, PCHIP cutters, outward-wound mirroring.
  - `fdm-printability-qa` — `qa_preflight`, `qa_thickness`, `qa_dfam`, `qa_orientations`, `qa_simplify`, `step_export`.
  - `mesh-visual-judge` — Blender flat-shaded 8-corner + 6-ortho inspection sheets, scan overlays, studio renders, and visual judge packets.
  - `photo-reference-analysis`, `sketch-to-cad`, `dfm-review`, `agentscad-fdm-dfam`.
- **CAD Adapters:** CAD-agnostic across SolidCraft MCP/CLI, Fusion 360, FreeCAD, OpenSCAD, Build123d/CadQuery, and local-only Custom MCP/CLI. See [`skills/mesh-to-cad/CAD_ADAPTERS.md`](skills/mesh-to-cad/CAD_ADAPTERS.md).
- **AI Providers & Harnesses:** Supports **Claude Code** (`claude_code`) and **OpenCode** (`opencode`) directly, **T3 Code Harness** (`t3_code`), **official Google Gemini API** (`generativelanguage.googleapis.com/v1beta`), **Anthropic Claude**, **OpenAI**, **OpenRouter**, **Local Ollama / LM Studio / llama.cpp**, and **External Agents** via universal `mcp.json` (`GET /api/cad-agent/mcp-config`).

---

## Key Architecture & Docs Map

- **Setup & Connection Guide:** [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md) (Apple Silicon USB-C direct tether via `usbmuxd`, LAN IP / `.local` Wi-Fi, Safari TLS, RealityKit vs COLMAP)
- **Extensions & Multi-Step Pipelines:** [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md) (`backend/extensions.py`, `backend/pipelines.py`, `extensions/dfm_inspector/`, `extensions/cost_estimator/`, `extensions/cnc_cam_prep/`, `extensions/production_batch/`, `extensions/bambu_studio/`, `extensions/webhook_example/`)
- **1-Click `.3mf` Print Plates:** [`cad/print_plates/README.md`](cad/print_plates/README.md) (`backend/print_kits.py`, `cad/build_print_plates.py`). That README and the `PRINT_GUIDE.md` files are generated, except the two `lazy_susan_*` guides, which are edited by hand: for the rest, edit `cad/assembly_guides/` or the packer, then rebuild
- **Native iOS Companion App (`MPL-2.0`):** [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md) ([`hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios))

---

## Repository Conventions & Safety Rules

- **Licensing & SPDX:**
  - Software, backend, frontend, extensions, tools, tests, firmware: **AGPL-3.0-or-later** (`LICENSE`) — add `SPDX-License-Identifier: AGPL-3.0-or-later` to every new source file (MIT-licensed third-party skills retain attribution in `skills/THIRD_PARTY_NOTICES.md`).
  - 3D hardware CAD (`cad/**`), calibration mats (`assets/calibration_mats/**`), wiring schematics (`docs/wiring/**`): **CERN-OHL-S-2.0** (`HARDWARE_LICENSE`) — add `SPDX-License-Identifier: CERN-OHL-S-2.0` to every new CAD/wiring script.
- **Zero PII / Zero Secrets:** Never commit personal absolute home paths, private hostnames, LAN IPs, Wi-Fi credentials, API keys, `.env`, `.certs/`, or `scans/`.
- **Quality Gates (run before finishing changes):**
  ```bash
  .venv/bin/ruff check backend tests cad tools extensions docs/wiring bin
  .venv/bin/pytest -v
  ```
- **Hardware Status:** **AutoRig XL (`cad/autorig_xl/`, minus the optional 4-LED photometric stereo ring)** has been physically built & bench-tested as an early prototype (v2 refinements in progress). **AutoRig Compact (`cad/motorized_rig/`)** and the **optional 4-LED ring** remain CAD-verified & simulated, **not yet physically bench-tested** — preserve all firmware safety interlocks (`GPIO 23` / `GPIO 13` EN high at boot, `HTTP 409` unhomed stepper lock, `confirm_hardware: true`, `arm_probe_deg` direction probe, and holding `ELEV_EN` on `/stop`).
- **AI / Code-Exec Safety:** Keep local code and agent execution off by default (`ORBITSCAN_ALLOW_CAD_CODE_EXEC=0` blocks CAD jobs from running local code or agents; unset, it stays off until the user consents in the UI), keep Google Gemini strictly pinned to `https://generativelanguage.googleapis.com/v1beta`, never accept executable paths over HTTP, and never expose UDIDs/serials from `usbmuxd`.
- **AI / MCP Feature Mandate (No Deterministic Substitutes):** Whenever the user asks for an AI-powered or MCP-driven feature, the decision-making loop **must** actually be driven by an AI agent/model (via the configured AI provider/harness and/or MCP tools) — **never** silently replace it with a deterministic-only script, heuristic, or OpenCV/math-only state machine while labeling it "AI". Deterministic helpers (CV metrics, geometry checks, hardware controls, safety interlocks) may be built **as tools the AI agent can call** when it needs measurements or actuation, never as a silent substitute for the AI itself. If an AI/MCP execution path cannot be wired directly, stop and tell the user before building a deterministic fallback.
- **AI Feature Observability & Interactivity Mandate:** Whenever an AI-powered or agent-driven feature is implemented or changed (pre-scan setup, CAD rebuild, active-vision/NBV, mesh edit, extension/pipeline agent, etc.), live insight into agent activity and two-way user interaction in **Agent Chat** (`frontend/assets/js/agent_chat_panel.js`) are mandatory requirements — never an afterthought. Every AI feature must: (1) stream structured `chat_events` (`milestone`, `assistant` reasoning/messages, `mcp_call`/`tool_call` cards with args/results, durations, and clickable image thumbnails via allowlisted `/api/sessions/{sid}/files/...`) over WebSocket and persist them on session/job state so reloads preserve the timeline; (2) reflect live hardware/camera actuation (such as AI zoom, focus, or torch changes) visibly in the UI in real time; (3) let the user send live messages/steering/replies and trigger gate actions directly from Agent Chat (e.g. `t3 thread send` for live T3 threads, queued steering injected on the next VLM round / CLI step, and inline action buttons); and (4) never ship as a black-box spinner/toast with zero agent visibility or interaction.
