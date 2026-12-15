---
name: solidcraft-cad
description: Parametric B-Rep CAD modeling, scan-to-surface reverse engineering, molded enclosure/bracket features (bosses, lips, snap-fits, ribs, louvers, embossing), STEP/3MF/STL export, and Metal GPU viewport snapshots using SolidCraft (MCP server + headless CLI), replacing Fusion 360. Use whenever building a clean parametric part, reconstructing a scanned shell or bracket as smooth B-Rep surfaces, editing .sc or .step CAD files, or converting STL meshes to analytic STEP solids.
---

# SolidCraft Parametric B-Rep CAD (Replaces Fusion 360)

**SolidCraft** (`/Applications/SolidCraft.app`, pure-Rust SMLib B-Rep kernel + Apple M4 Pro Metal GPU) is the primary parametric CAD engine in this workspace. It replaces Fusion 360 with native editable `.sc` design files, exact `.step` B-Rep solids, fine-chord `.3mf`/`.stl` exports (eliminating triangular print streaking), and 1,090 engine commands accessible through **both** the `solidcraft` MCP server and the `./bin/solidcraft` headless CLI.

Full reverse-engineering & plastic-replica command recipes live in `references/scan-to-solidcraft-playbook.md`.

## When to Use SolidCraft vs. `watertight-mesh-cad`

- **Use `solidcraft-cad` (Default for new & rebuilt parts):**
  - Any parametric part, bracket, housing, adapter, or scanned shell reconstructed cleanly from scan sections + photos.
  - Curved covers needing smooth NURBS/B-Rep shells (`mesh.section_stack` → `surface.loft` → `surface.fair` → `surface.thicken`) with zero triangular streaking.
  - Molded plastic features (`plastic.boss`, `plastic.lip`, `plastic.snap_fit`, `plastic.rest`, `solid.rib`, `solid.emboss`, `solid.shell`, `solid.cell_grid`, `solid.fillet`).
  - Editing existing `.sc` or `.step` CAD files, or converting a triangle mesh to an analytic B-Rep `.step` (`./bin/meshkit sc_stl_to_step`).
  - Whenever you want an editable `.sc` design the user can open directly in SolidCraft.
- **Use `watertight-mesh-cad` (`manifold3d` / SDF):**
  - Only when directly warping/patching an existing high-density `.3mf`/`.stl` mesh where B-Rep lofting is impractical (e.g. localized SDF face warp or a mesh-level edit; sacrificial support fences come from `./bin/meshkit support_fence`).

## Two Modes: MCP vs. Headless CLI

1. **SolidCraft MCP (`solidcraft` server, `--compact --allow-any-path`):**
   - Exposes 8 compact core tools: `find_commands`, `call_command`, `batch`, `measure`, `inspect_design`, `body_topology`, `pending`, `skill_reference`.
   - Auto-bridges to the open SolidCraft desktop window when running (so the user sees edits live) and runs headless automatically otherwise.
   - **Rule:** Before your first build command in an MCP session, call `skill_reference {"skill":"solidcraft-modeling"}` (and `inspect_design {"measure":false,"sketches":false}`) so you follow v0.57.0 command schemas and avoid known traps without dumping the 100 KB command list.
2. **Headless CLI (`./bin/solidcraft` & `./bin/meshkit sc_*`):**
   - **Always use headless CLI (not MCP)** inside parallel subagents or reproducible repo build scripts (`{"commands": [...]}` JSON scripts), because MCP shares one design session.
   - Quick commands:
     ```bash
     ./bin/solidcraft skill solidcraft-modeling reference.md   # read built-in command shapes & traps
     ./bin/solidcraft commands --id plastic.boss              # exact JSON schema for one command
     ./bin/meshkit sc_run build.json --save-sc part.sc --out-paths part.step,part.3mf --quality fine
     ./bin/meshkit sc_eval part.sc                            # exact B-Rep volume/bbox/closed check
     ./bin/meshkit sc_snapshot part.sc --out-png check.png --view iso --section z=15
     ./bin/meshkit sc_stl_to_step part.3mf --out-path part.step
     ```

## Core Token-Efficient Modeling Rules (From SolidCraft's Built-in Guides)

1. **Plan numbers first, build in 3–4 `batch` calls (`verbose: false`):**
   - Stage 1: `parameters.add` + base solid/surface (`solid.box` uses `length`, `width`, `height`; sketches must reach `dof == 0`).
   - Stage 2: outer `solid.fillet` (before shelling!), then `solid.shell` / `surface.thicken`.
   - Stage 3: interior `plastic.boss` / `plastic.lip` / `solid.rib` / `solid.emboss`, then holes & cuts through walls.
2. **Verify geometry, never trust `ok: true` alone:**
   - Call `measure {"summary": true}` after each stage and verify volume & bbox match expectations.
   - Check round holes/bosses with `body_topology {"body":"...", "faces":"cylinders"}` (avoid full `body_topology`, which costs 25–45 KB).
   - Run `inspect.overhang.report`, `inspect.interference`, and `inspect.clearance` inside SolidCraft before exporting.
3. **Export print-ready geometry cleanly:**
   - Mark the flat print face with `body.print_face` (check `body.print_faces` → `all_set: true`).
   - Export `.3mf`/`.stl` with `--quality fine` (or `--chord 0.02`) and `lay_on_print_faces: true`, plus `.step` and `.sc`.
   - **Always gate the exported `.3mf` through `./bin/meshkit qa_preflight`**, check scan fidelity with `deviation_audit`, and slice/audit for the H2C via `bambu_slice` + `gcode_audit`.
