---
name: mesh-to-cad
description: Reverse-engineer a 3D scan mesh (.stl/.obj/.ply) into a watertight, parametric, print-ready CAD solid (.step + .stl + .3mf) using OrbitScan's deterministic mesh analysis tools and any user-selected CAD adapter (SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d, or Custom MCP/CLI).
---

# OrbitScan Universal Mesh-to-CAD Reverse-Engineering Skill

Use this skill whenever converting a 3D scan into a clean, print-ready parametric CAD part. It works identically across **T3 Code Harness, Claude Code, OpenCode, Codex, Gemini CLI, Antigravity, Cursor, and OrbitScan's built-in Cloud/Local AI loop (Ollama, LM Studio, OpenAI, Anthropic, Gemini, OpenRouter)**.

---

## Core Engineering Rules (Non-Negotiable)

1. **Never Over-Ask the Human:**
   - Do **not** interrupt the user with questionnaires when the geometry is readable from the scan, reference photos, or notes.
   - Ask a single concise question **only** if a critical functional constraint is physically ambiguous (e.g., hidden internal bore tolerance or missing mating clearance) OR real-world scale is completely absent.
   - Accept **any** valid scale source without re-asking: OrbitScan ArUco calibration metadata (`calibrated_part_mm.stl` / `print_ready_cad_mm.stl`), auto-converted meter-to-millimeter phone scans (`RealityKit / Polycam / Scaniverse` exports in meters `× 1000`), an explicit millimeter dimension in notes, or a caliper/ruler visible in reference photos.
   - Treat blank optional fields or *"you decide"* as full agent discretion — choose sensible engineering defaults (e.g. `M3–M8` standard clearance bores, `2.4–3.2 mm` structural plastic walls, `0.20 mm` mating clearance, fillets matched to scan curvature, 45° self-supporting printability geometry) and document any inferred clearances cleanly in your final summary.

2. **Measure True 3D Contact Distances & Align to a Canonical Design Frame First:**
   - Raw phone scans are frequently tilted in camera space and may include an attached flat **table/floor skirt** or background plane.
   - Before extracting dimensions:
     1. Verify units: if `max_dimension < 2.5` (meters), convert `× 1000` into millimeters before measuring.
     2. Strip stray flat table/floor background planes (RANSAC plane removal / boundary trim / connected-component isolation) so only the real part remains.
     3. Align the part into a **canonical design frame**: primary flat deck or mounting face level on `Z = 0` (`+Z` up), longest axis along `+X`, primary outer wall on `Y = 0` (`+Y` inward).
   - Always compute **true 3D Euclidean point-to-point contact distances** (`||p_b - p_a||`) and plane-to-plane perpendicular offsets — **never** rely on skewed 2D axis-aligned bounding-box projections.
   - Verify bolt-hole pitch circles, counterbores, slot dimensions, rib spacing, and flange/hook offsets directly from dense cross-section slices aligned to the part's canonical frame.

3. **Build Clean, Parametric, Watertight Solids — Never Just Decimate the Scan:**
   - Reconstruct clean primitives, sketches, extrusions, lofts, sweeps, revolves, fillets, chamfers, and Boolean cuts in the user's chosen CAD tool so faces are crisp, walls are uniform, holes are true cylinders/slots, and dimensions remain editable.
   - **Curved / Bent Parts Carrying Surface Features:** When a part has a continuous bend or sweep (e.g., an upturned toe/flange carrying ribs, grooves, recesses, tread grain, or raised logos/emblems) and the active CAD kernel lacks a native 3D bend operator:
     - Parameterize the part cleanly in arc-length coordinates `(s, Y, Z)` with an explicit least-squares bend fit `(X0, R_bend, theta)` to the scan's deck profile.
     - Build the straight parametric solid cleanly (using SolidCraft MCP / FreeCAD / Build123d / OpenSCAD or `manifold3d` exact CSG), bend/warp with controlled edge refinement (`refine_to_length` + micron sliver `simplify`), and join bent sub-bodies cleanly so every seam is watertight with zero folds!
     - Export **both** a smooth editable **`.step`** (via SolidCraft, FreeCAD OpenCASCADE, or Build123d) AND a production watertight **`.stl`** + **`.3mf`**!

4. **Design for Real-World FDM Printability (No Unnecessary Supports or Knife Edges):**
   - Structural plastic parts (`PETG`, `PETG-CF`, `ASA`, `PLA`): keep structural walls `>= 2.4 mm` (`min_wall_mm >= 1.6 mm` minimum).
   - Use **45° self-supporting teardrops / keels** under overhanging bosses, and **60° relief chamfers** where acute interior cavity roofs meet outer walls (eliminates knife-edge slivers & non-manifold folds).
   - Keep fine raised text/logos/emblems printable on a `0.4 mm` nozzle (`>= 0.50–0.60 mm` stroke width, `>= 0.40 mm` minimum gap between adjacent raised islands).
   - Choose a smart print orientation (flat on primary mounting face OR lying on a crisp outer wall / diagonal on bed for long parts) and verify bed fit against the user's selected printer profile.

5. **Visual Self-Critique & Complex-Part Iteration Rule (6–8+ Passes):**
   - Never ship an uninspected first draft, and **never stop at `WARN` when visible features remain missing**!
   - Inspect **multi-angle shaded renders**, **`face_relief_sheet.png`** (6-face signed-relief heatmap), **two-tier relief features** (`pocket`/`boss` + `fine_recess`/`fine_emboss`), **6×3 signed-error overlays**, and **per-face deviation metrics** (P95 + worst missing/excess boxes).
   - For simple brackets, 2–3 passes suffice; for **complex parts** (housings, chargers, enclosures, adapters with slots/ports/bezels/text), run **6–8+ structured passes**:
     1. **Passes 1–2 (Base Envelope & Orientation):** Confirm canonical orientation, overall dimensions, slanted/tapered walls, and outer fillets.
     2. **Passes 3–4 (Major Structural Features):** Model primary bosses, pockets, stepped profiles, bays, and wall shells.
     3. **Passes 5–6 (Fine Surface Details):** Add AC prong slots, USB cutouts, button bezels, raised ribs, vent/louver grids, and embossed/debossed text guided by `face_relief_sheet.png` and per-face deviation metrics.
     4. **Passes 7–8+ (Per-Face Deviation Closure & Printability QA):** Close remaining per-face missing/excess regions, verify watertightness, and confirm FDM printability.
   - **SolidCraft v0.59.0 Geometry Routing Rule & Surfacing Recipes:**
     - **Prismatic / mechanical parts** (brackets, chargers, adapters, housings, flanges): build from constrained sketches + `solid.extrude` / `solid.revolve` / `solid.fillet` / `solid.shell` / `plastic.*` / `solid.emboss` / `solid.cell_grid`.
     - **Compound-curved / organic shells** (automotive trim, fairings, contoured covers):
       - **Recipe A (NURBS lofted shell):** `file.insert_mesh` (`"name": "RefScan"`) → `mesh.section_stack` (`"body": "RefScan"`, names sketches `"Sec 1 of N (<offset>)"` and returns deterministic integer IDs `sketches: [4, 5, ...]`) → `surface.loft` (`"body_name": "ShellSurf"`) → `surface.fair` → `surface.thicken` → `solid.remove` (`"RefScan"` and `"ShellSurf"`).
       - **Recipe B (reduced direct B-Rep convert):** `file.insert_mesh` (`"name": "RefScan"`) → `mesh.reduce` (`"body": "RefScan"`) → `mesh.convert` (`"body": "RefScan"`, replaces in-place; always pair with `mesh.reduce` on dense scans) → `solid.remove` on any remaining helper bodies.
     - **v0.59.0 CLI & Export Gotchas:** Always remove `"RefScan"` and `"ShellSurf"` via `solid.remove` before export; pass `--script-relative --param-check warn --quality fine` (never pass `--chord` alongside `--quality` — they are mutually exclusive); omit `--cli` when invoking `solidcraft-cli`.
   - When using **SolidCraft 0.59.0** for fine details, use these verified schemas (full details in [`skills/solidcraft-cad/SKILL.md`](../solidcraft-cad/SKILL.md)):
     - `sketch.text`: `{sketch?, text | text_expression, at: Point2, height?, angle?, font?, bold?, italic?, align?, letter_spacing?, line_spacing?, path?, reverse?}`
     - `sketch.edit_text`: `{link | entity | edits, ...}`
     - `solid.emboss`: `{sketch?, depth: LengthExpr, mode?: "emboss" | "deboss", face?: Point3, profiles?: "all" | {type: "text_regions", links: str[]} | ..., targets?, body_name?, name?}` (supports planar faces and tangent cylinder walls; pair `sketch.text` on a face plane with `solid.emboss` via `mode: "emboss"|"deboss"` and `profiles: {"type": "text_regions", "links": [...]}` or a dedicated text sketch)
     - `sketch.slot.overall` (`{p0, p1, width, sketch?}`) & `sketch.slot.center_point` (`{center, end, width, sketch?}`) for AC prong slots, USB cutouts, and oblong vents
     - `solid.cell_grid` (`{web, size?, depth?, through_all?, shape?: "hexagon"|"square"|"triangle"|"circle"|"polygon"|"voronoi"|"sketch", mode?: "cut"|"raised", sketch?, profiles?, ...}`) for louver/vent grids

---

## 6-Stage Deterministic Workflow

All 6 measurement & QA tools are exposed via **`./bin/orbitscan-mcp`** (both JSON-RPC 2.0 MCP over stdio and direct CLI — see [`TOOLS.md`](TOOLS.md)).

### Stage 1 — Inspect, Verify Units & Align Design Frame (`inspect_scan_mesh`)
- Run `inspect_scan_mesh(mesh_path)`.
- Record extents (`X/Y/Z mm`), volume, centroid, principal axes, watertightness, and scale sanity check.
- If the scan came from OrbitScan Studio's ArUco metrology pipeline (`*_mm.stl`) or auto-scaled meter import, scale is already in millimeters.
- If the scan includes a stray flat table/floor skirt or arbitrary camera tilt, isolate the part and compute the canonical design-frame transform (`R, t`) before extracting cross-sections.

### Stage 2 — Dense Cross-Sections & Feature Extraction (`slice_cross_sections` + `detect_primitive_features`)
- Run `slice_cross_sections(mesh_path, axis="z", num_slices=7)` and along `x` / `y` (plus dense Python `trimesh` cross-sections every `5–10 mm` along the main axis on complex parts) to extract:
  - Longitudinal profile & bend geometry (straight run, bend start `X0`, bend radius `RB`, bend angle `TH`, thickness taper)
  - Cross-section deck profile (outer wall, recessed panel depth/bounds, steps, grooves, raised inner bead/lip)
  - Circular bores, counterbores, bosses, and slotted mounting holes (exact 3D center-to-center pitch!)
  - Underside internal structure (open rib channels, transverse rib positions, underside clip/hook pockets & walls)
  - Surface texture / recessed tread / raised emblems (if visible in scan geometry or reference notes)
- Run `detect_primitive_features(mesh_path)` to verify dominant planes, wall thickness, circular holes/bosses, and symmetry.
- Snap noisy scanned bolt holes to clean metric dimensions when consistent with the part's function.

### Stage 3 — Parametric CAD Rebuild (User's Selected CAD Adapter)
- Use whichever CAD adapter the user selected (see [`CAD_ADAPTERS.md`](CAD_ADAPTERS.md)):
  - **SolidCraft MCP** (first-class MCP parametric B-Rep CAD — when its desktop window is open, the user watches the model appear live!)
  - **Autodesk Fusion 360** (MCP bridge / API add-in)
  - **FreeCAD** (`/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd` or `freecadcmd` headless OpenCASCADE → `.step` + `.stl`)
  - **OpenSCAD** (`openscad` CLI → `.stl`)
  - **Build123d / CadQuery** (Python parametric `.step` + `.stl`)
  - **Manifold3d + FreeCAD/SolidCraft Hybrid** (for complex curved/bent parts with surface relief, ribs, or grain that must stay 100% watertight)
  - **Custom MCP / CLI CAD tool**
- Keep all dimensions cleanly parameterized at the top of the source script (or in SolidCraft parameters) so every key feature can be tuned in seconds.

### Stage 4 — Quantitative Deviation Audit & Refinement (`compare_cad_to_scan`)
- Run `compare_cad_to_scan(scan_path, cad_path, align_icp=True, sample_count=15000)`.
- **Target Accuracy:**
  - Rigid matte calibrated parts: `median <= 0.35 mm`, `P95 <= 0.50 mm` (`>= 90%` within `0.50 mm`).
  - Raw handheld/single-sided phone scans (especially scans with an attached table skirt or unscanned hidden cavities): evaluate **both** `cad_to_scan` (part-surface fit, target `median <= 0.60 mm`, `P95 <= 1.50 mm`) and cleaned part-only Scan-to-CAD deviation; iterate bend angle/radius, width, thickness, and hook/boss positions until deviation is minimized!
- Do **not** stop on the first pass when deviation shows systematic offset (e.g., toe sitting 2 mm high or wall 1.5 mm narrow), and **never stop at `WARN` when visible features remain missing** — follow the **Complex-Part Iteration Rule (6–8+ passes)** guided by `face_relief_sheet.png` and per-face deviation metrics until base envelope, major bosses/pockets, and fine details (AC slots, USB cutouts, button bezels, raised ribs, louver grids, embossed/debossed text) are all cleanly captured.

### Stage 5 — Printability & Printer-Bed QA (`qa_printability`)
- Run `qa_printability(mesh_path=cad_stl_path, printer_id=..., min_wall_mm=1.6)`.
- Confirm:
  - `watertight == true` and `non_manifold_edges == 0`
  - Zero self-intersections, degenerate sliver folds, or floating disconnected shells (`expected_bodies == 1`)
  - Structural walls meet `min_wall_mm` (`>= 2.0–2.5 mm` preferred for functional PETG/PETG-CF/ASA parts)
  - Printer bed fit (`fits_flat` or `fits_diagonal` 45° — note optimal print pose & support strategy)

### Stage 6 — Visual Self-Review & Complete Deliverables (`render_comparison_views`)
- Run `render_comparison_views(scan_path, cad_path=cad_stl_path, out_png=...)` AND inspect the rendered comparison PNG (plus a multi-corner inspection render / cross-section overlay if available) to catch any inverted cuts, missing ribs/hooks, shifted holes, or surface flaws.
- Export **all** clean deliverables into the active CAD job output directory (`job_dir`):
  1. **`rebuilt_cad_mm.stl`** — production watertight millimeter STL (primary deliverable auto-audited by OrbitScan Studio!)
  2. **Editable parametric `.step`** (`rebuilt_cad_mm.step`) — smooth CAD solid whenever supported by SolidCraft, FreeCAD, Fusion 360, or Build123d
  3. **Print-ready `.3mf`** (`rebuilt_cad_mm.3mf`) + mirrored opposite-hand variant if the part is handed/asymmetric (e.g., left/right bracket or floorboard)
  4. **Editable source script / design file** (`rebuild_part.py` / `.sc` / `.scad`) with all measured parameters documented
  5. **Visual inspection PNG(s)** (`cad_vs_scan_views.png` / multi-angle inspection sheet)
  6. **Concise engineering summary** (`dimensions_mm`, `median` / `P95` deviation, print-bed fit, print orientation, material & support notes, and any inferred hidden clearances)
- When finalizing a `meshkit` pipeline bundle, set `prefix` (not `output_prefix`) in `spec.json` and record independent reviews with:
  ```bash
  ./bin/meshkit review_record <review.json> --reviewer <name> --verdict pass --findings-json '[...]'
  ```
