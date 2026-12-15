# Scan & Photo → SolidCraft B-Rep Playbook

How to combine `meshkit` (scan triage/cleanup + photo analysis + print QA + Bambu H2C slicing) with **SolidCraft** (true parametric NURBS/B-Rep CAD) for clean reverse-engineered parts and new CAD designs.

## 1. Scan-to-B-Rep Surface Reconstruction
1. **Clean the raw scan first in `meshkit`** (faster and more repeatable than cleaning inside SolidCraft):
   ```bash
   ./bin/meshkit scan_triage raw_scan.obj
   ./bin/meshkit scan_clean raw_scan.obj --out-path work/scan_clean.stl
   ./bin/meshkit scan_level work/scan_clean.stl --out-path work/scan_leveled.stl
   ```
2. **Bring the cleaned scan into SolidCraft as a reference:**
   - Mesh scan: `file.insert_mesh {"path": "work/scan_leveled.stl", "units": "mm"}`
   - Point cloud (`.ply`/`.e57`/`.pcd`): `pointcloud.insert {"path": "...", "units": "mm"}`
   - Optional fine alignment: `scan.align` (by plane + direction + origin).
3. **Slice clean sections & loft smooth B-Rep surfaces (zero scan lumpiness, zero print streaking):**
   - Extract cross-sections along the part's spine/axis with `mesh.section_stack {"plane": "YZ", "spacing": "15 mm"}` (or fit smooth spline curves from `photo_profile` / `meshkit` cross-sections).
   - Build clean G2/smooth curves, loft with `surface.loft`, optionally smooth curvature with `surface.fair`, verify smoothness with `inspect.zebra` / `inspect.curvature_map`, and solidify to constant wall thickness (`2.5 mm`) with `surface.thicken`.
   - For simple prismatic/cylindrical scans, try `mesh.convert {"method": "reconstruct", "repair": true}` to fit planes, cylinders, cones, spheres, and tori directly.

## 2. Calibrating Reference Photos Inside SolidCraft
- Run `./bin/meshkit photo_sheet` first (token efficiency) and `./bin/meshkit photo_measure` for exact mm dimensions.
- When tracing an orthographic silhouette/logo/vent directly in SolidCraft:
  1. `canvas.insert {"path": "side.jpg", "plane": "XZ", "opacity": 0.5}`
  2. `canvas.calibrate {"canvas": "Canvas1", "a": [x1, y1], "b": [x2, y2], "distance": "100 mm"}`
  3. Trace constrained sketch geometry (`dof == 0`) or convert vector outlines via `canvas.to_sketch`.

## 3. Native Molded & Mechanical Features (1 Command Each)
| Molded Feature | SolidCraft Command | Key Params & FDM Tips |
| --- | --- | --- |
| M4/M5 heat-set insert boss | `plastic.boss` | `position`, `diameter` (`9 mm`), `height`, `hole_diameter` (`5.6 mm`), `hole_depth`, `fillet` (`1 mm`), `ribs` + `rib_thickness` |
| Mating overlap lip / groove | `plastic.lip` | `face` (rim point), `width`, `height`, `type: "lip"|"groove"`, `gap: "0.25 mm"` (FDM PETG slip-fit clearance!) |
| Snap-fit retention tab | `plastic.snap_fit` | `position`, `hook`, `length`, `thickness`, `width`, `catch_depth`, `catch_length` |
| Internal stiffening rib | `solid.rib` | Self-supporting draft/chamfer transitions |
| Louver / grille / vent grid | `solid.cell_grid` | Repeating sketch or geometric lattice with minimum `web` enforcement |
| Raised/recessed markings | `solid.emboss` | Emboss directly onto curved B-Rep faces without boolean artifacts |
| Constant-wall hollowing | `solid.shell` | Fillet exterior edges **before** `solid.shell`; round open-rim edges **after** shelling |

## 4. Built-in B-Rep Checks + Export + `meshkit` Handoff
1. **In SolidCraft:**
   - `inspect.overhang.report {"angle": 45}` (B-Rep overhang areas)
   - `inspect.interference` & `inspect.clearance` (multi-body mating fit)
   - `pointcloud.deviation` (if point-cloud scan loaded)
   - `body.print_face` → `file.export` (`.step` + `.3mf` with `quality: "fine"`, `lay_on_print_faces: true`) + `file.save` (`.sc`).
2. **In `meshkit` (independent triangle-mesh & slicer gates):**
   - `./bin/meshkit finish runs/<part> --spec-path spec.json --builder <you> --ops "..."` runs the checks, fit, slice, renders and shop files with the spec's limits (see `scan-to-print-pipeline`). By hand, the gate is `./bin/meshkit qa_preflight out/part.3mf --spec-path spec.json --run-dir runs/<part>`.
   - `./bin/meshkit deviation_audit out/part.3mf work/scan_leveled.stl`
   - `./bin/meshkit qa_mating_fit out/left.3mf out/right.3mf --min-clearance-mm 0.20` (if mating pair)
   - Then the independent review (`review_packet`, a fresh reviewer runs `review_record`) and `verify_bundle --run-dir runs/<part>`.

## 5. Built-in SolidCraft Skills Reference
SolidCraft ships 6 maintained guides inside the installed binary — read them on demand instead of guessing command schemas:
- `./bin/solidcraft skill solidcraft-modeling` & `solidcraft-modeling reference.md`
- `./bin/solidcraft skill solidcraft-editing`
- `./bin/solidcraft skill solidcraft-checking`
- `./bin/solidcraft skill solidcraft-mechanisms`
- `./bin/solidcraft skill solidcraft-sheetmetal`
- `./bin/solidcraft skill solidcraft-reporting`
