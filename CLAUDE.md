# OrbitScan Studio — Claude Code Instructions (`CLAUDE.md`)

See [`AGENTS.md`](AGENTS.md) for the complete repository agent guide.

## Quick Pointers for Claude Code

- **Mesh-to-CAD Reverse-Engineering Skill:** Always read [`skills/mesh-to-cad/SKILL.md`](skills/mesh-to-cad/SKILL.md) before converting a 3D scan into parametric CAD.
- **Deterministic Mesh Analysis Tools (MCP & CLI):** Use `./bin/orbitscan-mcp` (`inspect_scan_mesh`, `slice_cross_sections`, `detect_primitive_features`, `compare_cad_to_scan`, `qa_printability`, `render_comparison_views`) — documented in [`skills/mesh-to-cad/TOOLS.md`](skills/mesh-to-cad/TOOLS.md).
- **CAD Adapters:** Follow [`skills/mesh-to-cad/CAD_ADAPTERS.md`](skills/mesh-to-cad/CAD_ADAPTERS.md) to work with the user's chosen CAD program (SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d, or Custom MCP/CLI).
- **Verification Commands:**
  ```bash
  .venv/bin/ruff check backend tests cad tools extensions docs/wiring bin
  .venv/bin/pytest -v
  ```
- **Hygiene & Security:** Never commit personal paths, secrets, `.env`, `.certs/`, or `scans/`. Preserve `SPDX-License-Identifier` headers (`AGPL-3.0-or-later` for software/firmware; `CERN-OHL-S-2.0` for CAD/hardware).
