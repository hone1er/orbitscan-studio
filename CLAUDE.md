# OrbitScan Studio — Claude Code Instructions (`CLAUDE.md`)

See [`AGENTS.md`](AGENTS.md) for the complete repository agent guide.

## Quick Pointers for Claude Code

- **Mesh-to-CAD Reverse-Engineering Skill:** Always read [`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md) before converting a 3D scan into parametric CAD.
- **Deterministic Mesh Analysis Tools (MCP & CLI):** Use `./bin/orbitscan-mcp` (`inspect_scan_mesh`, `slice_cross_sections`, `detect_primitive_features`, `compare_cad_to_scan`, `qa_printability`, `render_comparison_views`) — documented in [`skills/mesh-to-cad/TOOLS.md`](skills/mesh-to-cad/TOOLS.md).
- **CAD Adapters & AI Connectors:** Follow [`skills/mesh-to-cad/CAD_ADAPTERS.md`](skills/mesh-to-cad/CAD_ADAPTERS.md) for SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d, Custom MCP/CLI, T3 Code Harness, official Google Gemini API, Anthropic Claude, OpenAI, and Ollama.
- **Setup & Extensions Reference:** See [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md) and [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md).
- **Verification Commands:**
  ```bash
  .venv/bin/ruff check backend tests cad tools extensions docs/wiring bin
  .venv/bin/pytest -v
  ```
- **Hygiene & Security:** Never commit personal paths, secrets, `.env`, `.certs/`, or `scans/`. Preserve `SPDX-License-Identifier` headers (`AGPL-3.0-or-later` for software/firmware; `CERN-OHL-S-2.0` for `cad/` & `docs/wiring/`).
- **AI / MCP Feature Mandate:** Never implement a requested AI-powered or MCP-driven feature as a deterministic-only heuristic/state machine. The AI agent/model must make the decisions (calling deterministic CV/geometry/hardware helpers only as tools it chooses to invoke); never silently substitute deterministic logic for the AI loop.
- **AI Feature Observability & Interactivity Mandate:** Every AI/agent feature must stream its live reasoning, MCP/tool calls (with clickable thumbnails where applicable), live hardware/camera state changes (e.g. zoom/focus/torch), and gate prompts into **Agent Chat** (`chat_events` persisted + WebSocket-broadcast) and support two-way user messaging/steering from the Agent Chat composer before the feature is considered complete.
