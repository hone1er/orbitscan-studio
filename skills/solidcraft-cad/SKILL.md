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
   - **Rule:** Before your first build command in an MCP session, call `skill_reference {"skill":"solidcraft-modeling"}` (and `inspect_design {"measure":false,"sketches":false}`) so you follow v0.59.0 command schemas and avoid known traps without dumping the 100 KB command list.
2. **Headless CLI (`./bin/solidcraft` & `./bin/meshkit sc_*`):**
   - **Always use headless CLI (not MCP)** inside parallel subagents or reproducible repo build scripts (`{"commands": [...]}` JSON scripts), because MCP shares one design session.
   - Quick commands:
     ```bash
     ./bin/solidcraft skill solidcraft-modeling reference.md   # read built-in command shapes & traps
     ./bin/solidcraft commands --id plastic.boss              # exact JSON schema for one command
     ./bin/meshkit sc_run build.json --save-sc part.sc --out-paths part.step,part.3mf --quality fine --run-dir runs/part
     ./bin/meshkit sc_eval part.sc                            # exact B-Rep volume/bbox/closed check
     ./bin/meshkit sc_snapshot part.sc --out-png check.png --view iso --section z=15
     ./bin/meshkit sc_stl_to_step part.3mf --out-path part.step --run-dir runs/part
     ./bin/meshkit review_record review.json --reviewer <name> --verdict pass --findings-json '[]'
     ```
     *(Always pass `--run-dir runs/<part>` on `sc_run` so `verify_bundle` traces `.step`/`.3mf`/`.stl` output hashes cleanly. In `spec.json`, use `prefix` — never `output_prefix` — and use `scale.status = "aruco_only"` when calibrated solely from an ArUco mat without physical caliper verification.)*

## SolidCraft v0.59.0 Geometry Routing Rule & Scan-to-Surface Recipes

Confirm **surface class (flat vs. curved) and crease sharpness from full-res reference photos (`work/key_photos/`)** and decompose the scan with `./bin/meshkit scan_primitives` + `./bin/meshkit scan_confidence` **before** writing the first sketch:

- **Tier 1 (Default) — Feature-Based Primitive & Hybrid B-Rep** *(all prismatic, faceted, stepped, beveled, tapered-shell, and mechanical parts: bezels, buckets, brackets, enclosures, chargers, adapters, flanges, mounts, housings)*:
  - Build from **parametric primitives + 2-profile ruled/faceted lofts + Boolean plane cuts + selective edge fillets + native `solid.shell`** (`solid.extrude`, `solid.revolve`, `solid.fillet`, `solid.shell`, `plastic.*`, `solid.rib`, `solid.emboss`, `solid.cell_grid`).
  - **Hybrid B-Rep Pattern (v0.59.0):** For tapered or subtly curved shells with mechanical interfaces, combine a clean **2–3 station ruled/filleted loft + `solid.shell`** for the body with analytic **primitive collars, mounting ears, bosses, and twin-bar bridges**, finishing outer corners with **`0.4–0.8 mm` molded edge-break fillets** (`0.2–0.5 mm` on tight junctions) and exporting at **`40k–80k` tris** (`--quality fine` or `--chord-mm`, never both). Also write `preview.stl` (`<=100k` tris; plus `<prefix> - preview.stl` when `preview_stl` is in `spec.json` deliverables).
  - **Why Tier 1 is mandatory for faceted/mechanical parts:** Multi-station periodic spline lofts (`mesh.section_stack` → `surface.loft`) bake photogrammetry waviness into the B-Rep, melt crisp primitive plane/cylinder intersections into soft blobs, and routinely break `solid.shell` and selective `solid.fillet` operations.
- **Tier 2 (Organic / Freeform Exception Only) — Compound-Curved Freeform Shells** *(strictly for genuinely organic freeform surfaces without planar facets: sculpted grips, doubly curved aero fairings, organic lenses)*:
  - Use **Recipe A** (section-stack lofted NURBS shell) for smooth, zero-streaking constant-thickness freeform shells, or **Recipe B** (reduced mesh-to-analytic B-Rep reconstruction) for direct analytic surface fitting (`planes`, `cylinders`, `cones`, `spheres`, `tori`).
  - Even on hybrid parts, model planar mounting flanges, bosses, twin-bar bridges, ribs, and cutouts with **Tier 1 primitives** and Boolean-join them to the organic surface!

### Recipe A — Section-Stack Lofted NURBS Shell (`v0.59.0` Live-Verified)
`file.insert_mesh` → `mesh.section_stack` → `surface.loft` → `surface.fair` → `surface.thicken` → `solid.remove`

```json
{
  "commands": [
    {"command": "file.insert_mesh", "params": {"path": "work/scan_canonical.stl", "units": "mm", "name": "RefScan"}},
    {"command": "mesh.section_stack", "params": {"body": "RefScan", "plane": "YZ", "spacing": "15 mm"}},
    {"command": "surface.loft", "params": {"sections": [4, 5, 6, 7], "body_name": "ShellSurf"}},
    {"command": "surface.fair", "params": {"body": "ShellSurf", "iterations": 3, "strength": 0.3}},
    {"command": "surface.thicken", "params": {"bodies": ["ShellSurf"], "thickness": "2.5 mm", "body_name": "PartBody"}},
    {"command": "solid.remove", "params": {"bodies": ["RefScan", "ShellSurf"]}}
  ]
}
```

### Recipe B — Reduced Direct Mesh-to-B-Rep Conversion (`v0.59.0` Live-Verified)
`file.insert_mesh` → `mesh.reduce` → `mesh.convert` → `solid.remove` (for any leftover helper bodies)

```json
{
  "commands": [
    {"command": "file.insert_mesh", "params": {"path": "work/scan_canonical.stl", "units": "mm", "name": "RefScan"}},
    {"command": "mesh.reduce", "params": {"body": "RefScan", "triangle_count": 4000}},
    {"command": "mesh.convert", "params": {"body": "RefScan", "method": "reconstruct", "repair": true}},
    {"command": "solid.remove", "params": {"bodies": ["RefScan"]}}
  ]
}
```
*(Note: when `mesh.convert` replaces `"RefScan"` in-place with the reconstructed B-Rep body, only pass leftover reference/helper bodies to `solid.remove` so you do not delete the converted solid itself.)*

### 4 Live-Verified SolidCraft v0.59.0 Gotchas
1. **Explicit Reference Body Name:** Always pass `"name": "RefScan"` on `file.insert_mesh` and `"body": "RefScan"` on every downstream `mesh.*` command (`mesh.section_stack`, `mesh.reduce`, `mesh.convert`) so headless batches never rely on implicit selection.
2. **Deterministic Section Naming & IDs:** `mesh.section_stack` names generated sketches `"Sec 1 of N (<offset>)"` and returns deterministic integer IDs `sketches: [4, 5, ...]` — inspect the dry-run `--results` output and pass those exact integer IDs into `surface.loft.sections`.
3. **Mandatory Reference & Helper Removal Before Export:** Always run `solid.remove` on `"RefScan"` and intermediate surface bodies like `"ShellSurf"` before exporting `.stl`/`.3mf`/`.step`, otherwise the raw scan mesh or open sheet gets exported into the printable solid.
4. **In-Place `mesh.convert` & Mutually Exclusive Mesh Flags:** `mesh.convert` replaces the target mesh body in-place (always pair it with `mesh.reduce` first on dense scans to keep conversion fast and clean). On the headless CLI, `--quality fine` and `--chord <mm>` are **mutually exclusive** — never pass both in the same `run` invocation (`solidcraft-cli` omits `--cli`, whereas `SolidCraft` requires `--cli`).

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
   - Export `.3mf`/`.stl` with `--quality fine` **or** `--chord 0.02` (never both — `--quality` and `--chord` are mutually exclusive in v0.59.0+) and `lay_on_print_faces: true`, plus `.step` and `.sc`.
   - **Verify design intent via `./bin/meshkit photo_reproject` first** (silhouette + `>28°` crease wireframe over calibrated `work/key_photos/`), then gate the exported `.3mf` through `./bin/meshkit qa_preflight`, check high-confidence scan fidelity with `deviation_audit` (never chasing `< 1 mm` deviation in dark/glossy/concave/putty zones flagged by `scan_confidence`), record independent reviews with `./bin/meshkit review_record <review.json> --reviewer <name> --verdict pass --findings-json '[...]'`, and slice/audit for the H2C via `bambu_slice` + `gcode_audit`.

## Verified SolidCraft 0.59.0 Fine-Detail Command Schemas

Use these verified schemas (checked against `solidcraft-cli 0.59.0` — never guess field names):

- **`sketch.text`** — linked text outlines in a sketch:
  `{sketch?, text | text_expression, at: Point2, height?, angle?, font?, bold?, italic?, align?, letter_spacing?, line_spacing?, path?, reverse?}`
  - Required: `at` (`[x, y]` numbers/expressions or `{x, y}`) and either `text` (`\n` for line breaks) or `text_expression`.
  - Defaults: `height: 5` mm, `angle: 0` deg, `font`: built-in font (or installed family name / `.ttf`/`.otf` path), `align: "left"`.
  - **Built-in font limitation (verified on `solidcraft-cli 0.59.0`):** Omit `bold` and `italic` when using the built-in font — it has no bold/italic face and rejects `bold: true` unless an installed font family or font file path is supplied.
- **`sketch.edit_text`** — modify existing linked text without rebuilding sketches:
  `{link | entity | edits, sketch?, text?, text_expression?, at?, height?, angle?, font?, bold?, italic?, align?, letter_spacing?, line_spacing?, path?, reverse?, live?}`
  - Requires one of `link` (text link id), `entity` (one of its curves), or `edits` (batch array of `{link | entity, ...}`); omitted properties are preserved.
- **`solid.emboss`** — raise or recess profiles/text onto planar, tangent cylinder, or curved walls:
  `{sketch?, depth: LengthExpr, mode?: "emboss" | "deboss", face?: Point3, profiles?: "all" | {type: "text_regions", links: str[]} | ..., targets?, body_name?, body_names?, offset_x?, offset_y?, angle?, name?}`
  - Required: `depth`. `face` is a world `[x, y, z]` point on the target face (supports planar faces, tangent cylinder walls — including profiles extending onto adjacent tangent planar rectangles — and curved faces).
  - **Pairing `sketch.text` + `solid.emboss`:** Create a sketch on the target face plane, place text with `sketch.text` (keep the returned link id if the sketch holds other geometry), then run `solid.emboss` with `mode: "emboss"` (raised) or `"deboss"` (recessed), `depth` (typically `0.4`–`0.6 mm` for FDM legibility), `face: [x, y, z]`, and either `profiles: {"type": "text_regions", "links": ["<link_id>"]}` or a dedicated text sketch with `profiles: "all"` (or omitted).
  - **Face-fit rule (verified on `solidcraft-cli 0.59.0`):** Every text glyph/profile must lie strictly inside the selected target face; reduce text `height` or adjust `at` on narrow or sloped panels so no profile extends past a face edge.
  - **Fillet tip:** On tight multi-feature junctions, keep `solid.fillet` radii small (`0.2`–`0.5 mm`) or omit blends that would collide with adjacent feature faces/bands.
- **`sketch.slot.overall`** — oblong slot by outer overall endpoints:
  `{p0: Point2, p1: Point2, width: LengthExpr, sketch?, connect?}`
  - Use for AC prong slots, USB-C/USB-A cutouts, and oblong vents measured edge-to-edge.
- **`sketch.slot.center_point`** — oblong slot by center and one arc center:
  `{center: Point2, end: Point2, width: LengthExpr, sketch?, connect?}`
  - Use for symmetric/centered AC prong slots, USB cutouts, and oblong vents.
- **`solid.cell_grid`** — cut or raised louver/vent/grip grids (up to 1,000 cells in one feature):
  `{web: LengthExpr, size?: LengthExpr, depth?: LengthExpr, through_all?: bool, shape?: "hexagon"|"square"|"triangle"|"circle"|"polygon"|"voronoi"|"sketch", mode?: "cut"|"raised", direction?: "positive"|"negative"|"symmetric", sketch?, profiles?, targets?, angle?, anchor?, clip?: "whole"|"snap"|"free", margin?, name?}`
  - Required: `web` (wall thickness between cells), plus `depth` or `through_all: true` (`mode: "raised"` requires `depth`, not `through_all`). `size` is the cell's inscribed diameter (omit `size` when `shape: "sketch"`, which instead uses `cell_sketch`, `pitch_x`, `pitch_y`).

## Complex-Part Iteration Rule (6–8+ Passes)

Do not treat a multi-feature housing, charger, adapter, or enclosure as a 2-pass job:

1. **Passes 1–2 — Base Envelope & Orientation:** Lock canonical build-frame orientation, outer dimensions, primary slanted/tapered walls, and major outer fillets/chamfers.
2. **Passes 3–4 — Major Structural Features:** Build primary bosses, pockets, stepped decks, battery/port bays, mounting tabs, and shelling/wall thickness.
3. **Passes 5–6 — Fine Surface Details:** Inspect `face_relief_sheet.png`, two-tier relief outputs (`fine_recess` / `fine_emboss`), and reference photos to model every visible fine feature: AC prong slots (`sketch.slot.overall` / `sketch.slot.center_point`), USB cutouts, button bezels, raised ribs, vent/louver grids (`solid.cell_grid`), and embossed/debossed text (`sketch.text` + `solid.emboss`).
4. **Passes 7–8+ — Per-Face Deviation Closure & QA:** Use per-face P95 metrics, worst missing/excess boxes, and 6×3 signed-error renders to close remaining face-level errors and pass watertight/FDM QA.
5. **Never stop at `WARN` when visible features remain missing.** If `face_relief_sheet.png`, reference views/photos, or per-face deviation still show unmodeled slots, cutouts, bezels, ribs, vents, or text, continue iterating until every visible feature is modeled cleanly.
