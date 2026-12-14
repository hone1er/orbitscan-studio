---
name: mesh-to-cad
description: Reverse-engineer a 3D scan mesh (.stl/.obj/.ply) into a watertight, parametric, print-ready CAD solid (.step + .stl) using OrbitScan's deterministic mesh analysis tools and any user-selected CAD adapter (SolidCraft MCP, Fusion 360, FreeCAD, OpenSCAD, Build123d, or Custom MCP/CLI).
---

# OrbitScan Universal Mesh-to-CAD Reverse-Engineering Skill

Use this skill whenever converting a 3D scan into a clean, print-ready parametric CAD part. It works identically across **Claude Code, Codex, Gemini CLI, Antigravity, Cursor, and OrbitScan's built-in Cloud/Local AI loop (Ollama, LM Studio, OpenAI, Anthropic, Gemini, OpenRouter)**.

---

## Core Engineering Rules (Non-Negotiable)

1. **Never Over-Ask the Human:**
   - Do **not** interrupt the user with questionnaires when the geometry is readable from the scan, reference photos, or notes.
   - Ask a single concise question **only** if a critical functional constraint is physically ambiguous (e.g., hidden internal bore tolerance or missing mating clearance) OR real-world scale is completely absent.
   - Accept **any** valid scale source without re-asking: OrbitScan ArUco calibration metadata (`calibrated_part_mm.stl` / `print_ready_cad_mm.stl`), an explicit millimeter dimension in notes, or a caliper/ruler visible in reference photos.
   - Treat blank optional fields or *"you decide"* as full agent discretion — choose sensible engineering defaults (e.g. `M3–M8` standard clearance bores, `2.0–2.4 mm` plastic walls, `0.20 mm` mating clearance, fillets matched to scan curvature).

2. **Measure True 3D Contact Distances Only:**
   - On angled brackets, floorboards, or tilted ribs, always compute **true 3D Euclidean point-to-point contact distances** (`||p_b - p_a||`) and plane-to-plane perpendicular offsets — **never** rely on skewed 2D axis-aligned bounding-box projections.
   - Verify bolt-hole pitch circles, slot lengths, and flange offsets directly from cross-section slices aligned to the part's local mounting plane.

3. **Build Parametric Solids — Never Just Decimate the Scan:**
   - Reconstruct clean primitives, sketches, extrusions, lofts, revolves, fillets, chamfers, and Boolean cuts in the user's chosen CAD tool so faces are dead-flat, holes are true cylinders, and dimensions remain editable.

4. **Visual Self-Critique Before Declaring Done:**
   - Never ship an uninspected CAD export. Always run `render_comparison_views` and visually inspect all 4 orthographic + isometric views to catch inverted cuts, missing ribs, shifted holes, or floating bodies.

---

## 6-Stage Deterministic Workflow

All 6 measurement & QA tools are exposed via **`bin/orbitscan-mcp`** (both JSON-RPC 2.0 MCP over stdio and direct CLI — see [`TOOLS.md`](TOOLS.md)).

### Stage 1 — Inspect & Verify Scale (`inspect_scan_mesh`)
- Run `inspect_scan_mesh(mesh_path)`.
- Record extents (`X/Y/Z mm`), volume, centroid, principal axes, watertightness, and scale sanity check.
- If the part came from OrbitScan Studio's ArUco metrology pipeline (`*_mm.stl`), scale is already in millimeters; if a raw uncalibrated scan is provided without scale, check reference photos/notes or ask for **one** known reference dimension (mm).

### Stage 2 — Slice & Extract Features (`slice_cross_sections` + `detect_primitive_features`)
- Run `slice_cross_sections(mesh_path, axis="z", num_slices=5)` (and along `x` / `y` for tall or angled profiles) to capture 2D outer contours, ribs, wall offsets, and circular bore/boss centers + diameters.
- Run `detect_primitive_features(mesh_path)` to extract dominant planar faces/normals, wall-thickness estimates, circular holes/bosses, and X/Y symmetry scores.
- Snap noisy scanned holes to the nearest standard metric clearance/tap size (`M2–M10`) when within `±0.25 mm` and consistent with the part's function.

### Stage 3 — Parametric CAD Rebuild (User's Selected CAD Adapter)
- Use whichever CAD adapter the user selected (see [`CAD_ADAPTERS.md`](CAD_ADAPTERS.md)):
  - **SolidCraft MCP** (first-class MCP parametric CAD)
  - **Autodesk Fusion 360** (MCP bridge / API add-in)
  - **FreeCAD** (`freecadcmd` headless Python or FreeCAD MCP)
  - **OpenSCAD** (`openscad` CLI → `.stl`)
  - **Build123d / CadQuery** (Python parametric `.step` + `.stl`)
  - **Custom MCP / CLI CAD tool**
- Anchor the model cleanly on `Z = 0` with the primary flat mounting face resting on the print bed (`+Z` up) unless another print orientation clearly eliminates supports.

### Stage 4 — Quantitative Deviation Audit (`compare_cad_to_scan`)
- Run `compare_cad_to_scan(scan_path, cad_path, align_icp=True, sample_count=15000)`.
- **Target Accuracy:** `P95 <= 0.50 mm` (ideal `<= 0.35 mm` on rigid matte parts; `>= 90%` of surface samples within `0.50 mm`).
- **Single-Sided / Open-Back Scans:** When the scan only captured the exterior shell (no backside flip pass), evaluate deviation against the scanned **outward surfaces** rather than penalizing reconstructed solid wall thickness on the unscanned interior.
- If `P95 > 0.50 mm`, inspect where deviation peaks, adjust parametric dimensions/fillets/draft angles in Stage 3, and re-verify (up to 3 refinement passes).

### Stage 5 — Printability & Printer-Bed QA (`qa_printability`)
- Run `qa_printability(mesh_path=cad_stl_path, printer_id=..., min_wall_mm=1.6)`.
- Confirm:
  - `watertight == true` and zero non-manifold edges
  - Walls meet `min_wall_mm` (default `1.6 mm` for structural PETG/ASA/PLA)
  - Printer bed fit (`fits_flat` or `fits_diagonal` 45° — if part exceeds the user's default printer bed, note recommended split-plane/dovetail options)
  - Overhang area `> 45°` minimized via smart print orientation

### Stage 6 — Visual Self-Review & Deliverables (`render_comparison_views`)
- Run `render_comparison_views(scan_path, cad_path=cad_stl_path, out_png=...)` and inspect the 4-view orthographic + isometric comparison PNG.
- Export clean deliverables into the job output directory:
  1. **Production watertight `.stl`** (millimeter scale, high tessellation for slicing)
  2. **Editable parametric `.step`** *(whenever supported by the active CAD adapter — SolidCraft, Fusion 360, FreeCAD, Build123d)* + source script (`.scad` / `.py`)
  3. **Lightweight preview `.stl`** (`< 100k` triangles for instant browser viewing)
  4. **Summary metrics** (`dimensions_mm`, `P95` deviation, print-bed fit, print orientation & material notes)
