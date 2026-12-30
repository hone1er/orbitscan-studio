---
name: mesh-to-cad
description: Reverse-engineer a 3D scan mesh (.stl/.obj/.ply) into a watertight, parametric, print-ready CAD solid (.step + .stl + .3mf) using OrbitScan's deterministic mesh analysis tools and any user-selected CAD adapter (SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d, or Custom MCP/CLI).
---

# OrbitScan Universal Mesh-to-CAD Reverse-Engineering Skill

Use this skill whenever converting a 3D scan into a clean, print-ready parametric CAD part. It works identically across **T3 Code Harness, Claude Code, OpenCode, Codex, Gemini CLI, Antigravity, Cursor, and OrbitScan's built-in Cloud/Local AI loop (Ollama, LM Studio, OpenAI, Anthropic, Gemini, OpenRouter)**.

---

## Core Engineering Rules (Non-Negotiable)

1. **Photo-First Trust Hierarchy (Photos = Shape & Topology; Scan = Metric Truth):**
   - **Reference photos (`work/key_photos/` + `photo_sheet`) are the PRIMARY truth** for **surface class** (flat planar vs. ruled vs. compound-curved), **crease sharpness**, **topology**, and **small/fine features** (twin-bar bridges, ribs, bosses, clips, slots, embossed text).
   - **The 3D scan mesh is the 1:1 mm metric truth** for **global dimensions**, **3D hole centers**, **bolt-circle pitches**, and **feature axes** — NOT for whether a flat panel looks bumpy in photogrammetry.
   - **NEVER chase `< 1 mm` scan deviation in dark, glossy, deep concave interior, occluded, or putty/fixture-contaminated zones** flagged by `./bin/meshkit scan_confidence`. Chasing scanner artifacts melts crisp faces and breaks downstream shelling/fillets.
   - **Active Vision Close-Ups (Encouraged When Armed):** When `active_vision_status` reports the rig armed, proactively capture high-detail close-ups (`capture_active_closeup` with `purpose="cad_inspect"`, optical zoom `zoom_factor` 1.5–4.0, and `torch: true` for dark holes/cavities) and check alignment with `overlay_cad_on_closeup` for tough-to-see shapes, holes, counterbores, mounts/bosses/tabs, deep pockets, undercuts, ribs, embossed text, and dark/glossy/low-confidence scan areas. The user can raise the photo allowance live anytime in Studio.

2. **Never Over-Ask the Human:**
   - Do **not** interrupt the user with questionnaires when the geometry is readable from the scan, reference photos, or notes.
   - Ask a single concise question **only** if a critical functional constraint is physically ambiguous (e.g., hidden internal bore tolerance or missing mating clearance) OR real-world scale is completely absent.
   - Accept **any** valid scale source without re-asking: OrbitScan ArUco calibration metadata (`calibrated_part_mm.stl` / `print_ready_cad_mm.stl` — record `scale.status = "aruco_only"` in `spec.json` until caliper-confirmed, which is non-blocking for `verify_bundle`), auto-converted meter-to-millimeter phone scans (`RealityKit / Polycam / Scaniverse` exports in meters `× 1000`), an explicit millimeter dimension in notes (`scale.status = "confirmed"`), or a caliper/ruler visible in reference photos.
   - Treat blank optional fields or *"you decide"* as full agent discretion — choose sensible engineering defaults (e.g. `M3–M8` standard clearance bores, `2.4–3.2 mm` structural plastic walls, `0.20 mm` mating clearance, fillets matched to scan curvature, 45° self-supporting printability geometry) and document any inferred clearances cleanly in your final summary.

3. **Decompose Primitives, Mask Low-Confidence Regions & Align to a Canonical Design Frame First:**
   - Raw phone scans are frequently tilted in camera space and may include an attached flat **table/floor skirt**, platter contact, or colored mounting putty/fixtures.
   - Before extracting dimensions or slicing:
     1. Verify units: if `max_dimension < 2.5` (meters), convert `× 1000` into millimeters before measuring.
     2. Strip stray flat table/floor background planes (RANSAC plane removal / boundary trim / connected-component isolation) so only the real part remains.
     3. Run **`./bin/meshkit scan_primitives`** (RANSAC planes, cylinders, cones, symmetry plane, sharp normal-discontinuity ridges & intersections) and **`./bin/meshkit scan_confidence`** (masking platter contact, colored putty/fixture blobs, and occluded dark concave interiors) BEFORE placing targeted cross-sections.
     4. Align the part into a **canonical design frame**: primary flat deck or mounting face level on `Z = 0` (`+Z` up), longest axis along `+X`, primary outer wall on `Y = 0` (`+Y` inward).
   - Always compute **true 3D Euclidean point-to-point contact distances** (`||p_b - p_a||`) and plane-to-plane perpendicular offsets — **never** rely on skewed 2D axis-aligned bounding-box projections.
   - Verify bolt-hole pitch circles, counterbores, slot dimensions, rib spacing, and flange/hook offsets using targeted cross-section slices placed at the exact feature stations identified by `scan_primitives` and full-res key photos (`work/key_photos/`).

4. **Feature-Based Primitive B-Rep Default — Never Just Decimate or Blindly Multi-Loft the Scan:**
   - **Tier 1 (Default):** Reconstruct clean **parametric primitives + 2-profile ruled/faceted lofts + Boolean plane cuts + selective edge fillets + native `solid.shell`** so planar faces stay dead-flat, intersections stay crisp, walls stay uniform, holes are true cylinders/slots, and dimensions remain editable.
   - Avoid multi-station periodic spline lofts on faceted/prismatic housings — they melt crisp primitive intersections, bake scan waviness into the B-Rep, and break `solid.shell` and edge fillets.
   - **Curved / Bent Parts Carrying Surface Features:** When a part has a continuous bend or sweep (e.g., an upturned toe/flange carrying ribs, grooves, recesses, tread grain, or raised logos/emblems) and the active CAD kernel lacks a native 3D bend operator:
     - Parameterize the part cleanly in arc-length coordinates `(s, Y, Z)` with an explicit least-squares bend fit `(X0, R_bend, theta)` to the scan's deck profile.
     - Build the straight parametric solid cleanly (using SolidCraft MCP / FreeCAD / Build123d / OpenSCAD or `manifold3d` exact CSG), bend/warp with controlled edge refinement (`refine_to_length` + micron sliver `simplify`), and join bent sub-bodies cleanly so every seam is watertight with zero folds!
     - Export **both** a smooth editable **`.step`** (via SolidCraft, FreeCAD OpenCASCADE, or Build123d) AND a production watertight **`.stl`** + **`.3mf`**!

5. **Design for Real-World FDM Printability (No Unnecessary Supports or Knife Edges):**
   - Structural plastic parts (`PETG`, `PETG-CF`, `ASA`, `PLA`): keep structural walls `>= 2.4 mm` (`min_wall_mm >= 1.6 mm` minimum).
   - Use **45° self-supporting teardrops / keels** under overhanging bosses, and **60° relief chamfers** where acute interior cavity roofs meet outer walls (eliminates knife-edge slivers & non-manifold folds).
   - Keep fine raised text/logos/emblems printable on a `0.4 mm` nozzle (`>= 0.50–0.60 mm` stroke width, `>= 0.40 mm` minimum gap between adjacent raised islands).
   - Choose a smart print orientation (flat on primary mounting face OR lying on a crisp outer wall / diagonal on bed for long parts) and verify bed fit against the user's selected printer profile.

6. **Calibrated `photo_reproject` Primary Visual Gate & Complex-Part Iteration Rule:**
   - Never ship an uninspected first draft, and **never stop at `WARN` when visible features remain missing**!
   - Keep `photo_sheet` for initial triage, select **4–6 full-res orthogonal & 3/4 key views** into `work/key_photos/`, and use **`./bin/meshkit photo_reproject`** (CAD silhouette + **`>28°` crease wireframe** overlaid on calibrated photos with **2D silhouette IoU** and **contour px error**) as the **primary visual gate** alongside confidence-masked scan deviation, **`face_relief_sheet.png`**, and 6×3 signed-error overlays.
   - Defer heavy multi-agent ledger/review rounds until **`photo_reproject` + the primitive feature checklist visually close**; then run fast final gates (`qa_preflight`, `verify_bundle`) and an independent review focused on **design-intent match against calibrated photos first** (not just watertightness and noisy scan deviation).
   - For simple brackets, 2–3 passes suffice; for **complex parts** (housings, chargers, enclosures, adapters with slots/ports/bezels/text), run **6–8+ structured passes**:
     1. **Passes 1–2 (Base Envelope & Primitive Decomposition):** Lock canonical orientation, overall dimensions, `scan_primitives` planes/cylinders/cones, `scan_confidence` mask, and primary slanted/tapered walls.
     2. **Passes 3–4 (Major Structural Features & Shelling):** Build 2-profile ruled/faceted lofts, Boolean plane cuts, selective edge fillets, native `solid.shell`, primary bosses, pockets, and mounting tabs.
     3. **Passes 5–6 (Fine Surface Details):** Verify against `work/key_photos/`, `photo_reproject`, and `face_relief_sheet.png` to model every visible fine feature (twin-bar bridges, AC prong slots, USB cutouts, button bezels, raised ribs, vent/louver grids, and embossed/debossed text).
     4. **Passes 7–8+ (Photo Reprojection Closure & Printability QA):** Close remaining `photo_reproject` contour/crease mismatches and high-confidence per-face deviations, verify watertightness, and confirm FDM printability.
   - **SolidCraft v0.59.0 Geometry Routing Rule & Hybrid B-Rep Recipes:**
     - **Tier 1 (Default — Feature-Based Primitive & Hybrid B-Rep):** Use **parametric primitives + 2-profile ruled/faceted lofts (or 2–3 station ruled/filleted hybrid loft + `solid.shell` + primitive collars/ears/bosses) + Boolean plane cuts + selective edge fillets (`0.4–0.8 mm` molded edge-breaks) + native `solid.shell`** (`solid.extrude`, `solid.revolve`, `solid.fillet`, `solid.shell`, `plastic.*`, `solid.rib`, `solid.emboss`, `solid.cell_grid`) for all prismatic, faceted, tapered-shell, and mechanical housings, bezels, brackets, chargers, adapters, and flanges. Multi-station periodic spline lofts melt crisp primitive intersections and break `solid.shell`. Target `40k–80k` tris via `--quality fine` or `--chord-mm` (never both).
     - **Tier 2 (Organic / Freeform Exception Only):** Reserve surfacing recipes strictly for genuinely organic freeform surfaces without planar facets:
       - **Recipe A (NURBS lofted shell):** `file.insert_mesh` (`"name": "RefScan"`) → `mesh.section_stack` (`"body": "RefScan"`, names sketches `"Sec 1 of N (<offset>)"` and returns deterministic integer IDs `sketches: [4, 5, ...]`) → `surface.loft` (`"body_name": "ShellSurf"`) → `surface.fair` → `surface.thicken` → `solid.remove` (`"RefScan"` and `"ShellSurf"`).
       - **Recipe B (reduced direct B-Rep convert):** `file.insert_mesh` (`"name": "RefScan"`) → `mesh.reduce` (`"body": "RefScan"`) → `mesh.convert` (`"body": "RefScan"`, replaces in-place; always pair with `mesh.reduce` on dense scans) → `solid.remove` on any remaining helper bodies.
     - **v0.59.0 CLI, Provenance & Export Gotchas:** Always remove `"RefScan"` and `"ShellSurf"` via `solid.remove` before export; pass `--run-dir <job_dir>/run` on `./bin/meshkit sc_run`, `qa_preflight`, `step_export`, and `render_sheet` so `verify_bundle` traces provenance cleanly; pass `--script-relative --param-check warn --quality fine` on raw `solidcraft-cli` (never pass `--chord` alongside `--quality` — they are mutually exclusive); omit `--cli` when invoking `solidcraft-cli`.
   - When using **SolidCraft 0.59.0** for fine details, use these verified schemas (full details in [`skills/solidcraft-cad/SKILL.md`](../solidcraft-cad/SKILL.md)):
     - `sketch.text`: `{sketch?, text | text_expression, at: Point2, height?, angle?, font?, bold?, italic?, align?, letter_spacing?, line_spacing?, path?, reverse?}`
     - `sketch.edit_text`: `{link | entity | edits, ...}`
     - `solid.emboss`: `{sketch?, depth: LengthExpr, mode?: "emboss" | "deboss", face?: Point3, profiles?: "all" | {type: "text_regions", links: str[]} | ..., targets?, body_name?, name?}` (supports planar faces and tangent cylinder walls; pair `sketch.text` on a face plane with `solid.emboss` via `mode: "emboss"|"deboss"` and `profiles: {"type": "text_regions", "links": [...]}` or a dedicated text sketch)
     - `sketch.slot.overall` (`{p0, p1, width, sketch?}`) & `sketch.slot.center_point` (`{center, end, width, sketch?}`) for AC prong slots, USB cutouts, and oblong vents
     - `solid.cell_grid` (`{web, size?, depth?, through_all?, shape?: "hexagon"|"square"|"triangle"|"circle"|"polygon"|"voronoi"|"sketch", mode?: "cut"|"raised", sketch?, profiles?, ...}`) for louver/vent grids

---

## 6-Stage Deterministic Workflow

All 6 measurement & QA tools are exposed via **`./bin/orbitscan-mcp`** (both JSON-RPC 2.0 MCP over stdio and direct CLI — see [`TOOLS.md`](TOOLS.md)).

### Stage 1 — Inspect, Decompose Primitives, Mask Confidence & Align Design Frame (`inspect_scan_mesh` + `scan_primitives` + `scan_confidence`)
- Inspect full-res key reference photos (`work/key_photos/`) alongside `photo_sheet` FIRST to classify surface types (flat vs. curved), sharp creases, and small features (twin-bar bridges, ribs, bosses).
- Run `inspect_scan_mesh(mesh_path)` to record extents (`X/Y/Z mm`), volume, centroid, principal axes, watertightness, and scale sanity check.
- Run `./bin/meshkit scan_primitives <scan>` to extract RANSAC planes, cylinders, cones, symmetry plane, and sharp normal-discontinuity ridges & intersections.
- Run `./bin/meshkit scan_confidence <scan>` to mask platter contact, colored putty/fixture blobs, and dark/glossy/occluded concave interiors so unreliable scan triangles never hijack dimensions or deviation scoring.
- If the scan came from OrbitScan Studio's ArUco metrology pipeline (`*_mm.stl`) or auto-scaled meter import, scale is already in millimeters.
- If the scan includes a stray flat table/floor skirt or arbitrary camera tilt, isolate the part and compute the canonical design-frame transform (`R, t`) before taking targeted cross-sections.

### Stage 2 — Targeted Cross-Sections & Feature Extraction (`slice_cross_sections` + `detect_primitive_features`)
- **Do NOT blindly run dense 5–10 mm section stacks across prismatic/faceted parts.** Instead, use `scan_primitives` + `work/key_photos/` to place **targeted** `slice_cross_sections` / `./bin/meshkit cross_sections` strictly at key feature stations (and reserve closely spaced section stacks only for genuinely organic freeform regions):
  - Primary primitive planes, cylinders, cones, sharp crease intersections, and longitudinal bend geometry (`X0`, `RB`, `TH`, taper)
  - Cross-section deck profile (outer wall, recessed panel depth/bounds, steps, grooves, raised inner bead/lip)
  - Circular bores, counterbores, bosses, and slotted mounting holes (exact 3D center-to-center pitch from the scan!)
  - Underside internal structure (open rib channels, transverse rib positions, twin-bar bridges, underside clip/hook pockets & walls confirmed from photos)
  - Surface texture / recessed tread / raised emblems (confirmed from `work/key_photos/` or reference notes)
- Run `detect_primitive_features(mesh_path)` alongside `scan_primitives` to verify dominant planes, wall thickness, circular holes/bosses, and symmetry.
- Snap noisy scanned bolt holes to clean metric dimensions when consistent with the part's function.
- When Active Vision is armed, shoot targeted `capture_active_closeup` views on tough-to-see holes, mounts, pockets, or fine details before locking feature dimensions.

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

### Stage 4 — Photo-Reprojection & Confidence-Masked Deviation Refinement (`photo_reproject` + `compare_cad_to_scan`)
- **Primary Visual Gate:** Run `./bin/meshkit photo_reproject` against calibrated full-res key views (`work/key_photos/`) to overlay the CAD silhouette and `>28°` crease wireframe onto the real photos, checking **2D silhouette IoU**, **contour pixel error**, crease alignment, and small-feature topology first.
- **Metric Gate:** Run `compare_cad_to_scan(scan_path, cad_path, align_icp=True, sample_count=15000)` on **high-confidence scan surfaces** (excluding low-confidence putty/platter/dark-interior zones from `scan_confidence`).
- **Target Accuracy (High-Confidence Surfaces Only):**
  - Rigid matte calibrated parts: `median <= 0.35 mm`, `P95 <= 0.50 mm` (`>= 90%` within `0.50 mm`) on high-confidence zones.
  - Raw handheld/single-sided phone scans (or parts with dark/glossy/concave interiors): evaluate **both** `cad_to_scan` (target `median <= 0.60 mm`, `P95 <= 1.50 mm` on high-confidence exterior faces) and `photo_reproject` silhouette/crease alignment. **Never chase `< 1 mm` scan deviation inside dark, glossy, occluded concave, or putty-contaminated regions.**
- Do **not** stop on the first pass when `photo_reproject` or high-confidence deviation shows systematic offset or missing features — iterate until the primitive feature checklist and `photo_reproject` overlays visually close, deferring heavy multi-agent compliance/review rounds until design intent is locked. When Active Vision is armed, pair this with `capture_active_closeup` + `overlay_cad_on_closeup` to verify tough-to-see holes, mounts, pockets, and fine details directly against the real part.

### Stage 5 — Printability & Printer-Bed QA (`qa_printability`)
- Run `qa_printability(mesh_path=cad_stl_path, printer_id=..., min_wall_mm=1.6)`.
- Confirm:
  - `watertight == true` and `non_manifold_edges == 0`
  - Zero self-intersections, degenerate sliver folds, or floating disconnected shells (`expected_bodies == 1`)
  - Structural walls meet `min_wall_mm` (`>= 2.0–2.5 mm` preferred for functional PETG/PETG-CF/ASA parts)
  - Printer bed fit (`fits_flat` or `fits_diagonal` 45° — note optimal print pose & support strategy)

### Stage 6 — Photo-Reprojection Review, Streamlined Final Gates & Deliverables (`photo_reproject` + `render_comparison_views`)
- Verify `./bin/meshkit photo_reproject` overlays on all 4–6 calibrated `work/key_photos/` AND run `render_comparison_views(scan_path, cad_path=cad_stl_path, out_png=...)` to catch any inverted cuts, melted creases, missing twin-bar bridges/ribs/hooks, shifted holes, or surface flaws.
- Export **all** clean deliverables into the active CAD job output directory (`job_dir`):
  1. **`rebuilt_cad_mm.stl`** — production watertight millimeter STL (primary deliverable auto-audited by OrbitScan Studio!)
  2. **Editable parametric `.step`** (`rebuilt_cad_mm.step`) — smooth CAD solid whenever supported by SolidCraft, FreeCAD, Fusion 360, or Build123d
  3. **Print-ready `.3mf`** (`rebuilt_cad_mm.3mf`) + lightweight `<=100k`-tri **`preview.stl`** (also save `rebuilt_cad_mm - preview.stl` when `preview_stl` is in `spec.json` deliverables so `verify_bundle` matches) + mirrored opposite-hand variant if the part is handed/asymmetric (e.g., left/right bracket or floorboard)
  4. **Editable source script / design file** (`rebuild_part.py` / `.sc` / `.scad`) with all measured parameters documented
  5. **Visual inspection PNG(s)** (`photo_reproject` overlays + `cad_vs_scan_views.png` / multi-angle inspection sheet)
  6. **Concise engineering summary** (`dimensions_mm`, `photo_reproject` silhouette IoU / contour px error, high-confidence `median` / `P95` deviation, print-bed fit, print orientation, material & support notes, and any inferred hidden clearances)
- Keep `qa_preflight` and `verify_bundle` as fast final gates, deferring independent review until `photo_reproject` + the primitive feature checklist visually close. Independent reviewers must judge **design-intent match against calibrated photos first** (surface class, crease sharpness, feature topology) before watertightness and scan deviation, and are **authorized to use OrbitScan MCP** (`./bin/orbitscan-mcp` / `orbitscan-mesh` and `./bin/meshkit` / `orbitscan-meshkit`) for read-only verification plus, when Active Vision is armed (`active_vision_status`), `capture_active_closeup` (`purpose="cad_inspect"` ONLY) and `overlay_cad_on_closeup` — and encouraged to capture high-detail zoomed/torch close-ups on tough-to-see shapes, holes, mounts, pockets, or suspected mismatches (saving review overlays under `work/review_*.png`; never call `execute_nbv_infill`, `submit_cad_result`, or `claim_cad_job`, and never edit deliverables or `spec.json`). When finalizing a `meshkit` pipeline bundle, set `prefix` (not `output_prefix`) in `spec.json` and record independent reviews with:
  ```bash
  ./bin/meshkit review_record <review.json> --reviewer <name> --verdict pass --findings-json '[...]'
  ```
