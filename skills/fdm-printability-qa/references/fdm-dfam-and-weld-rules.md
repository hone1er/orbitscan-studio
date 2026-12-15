# FDM DFAM & Weld-Audit Rules

Reference for `fdm-printability-qa`. Values are defaults for a 0.4 mm nozzle, 0.2 mm layers, PLA/PETG on a flat build plate; override from the part spec when it says otherwise.

## 1. Topology checks (part of `qa_preflight`; `print_qa.py audit` is the same check as a diagnostic)

| Check | Pass condition | Why it matters |
| --- | --- | --- |
| `is_watertight` | true | Open holes make slicers guess inside/outside; walls vanish or fill wrongly. |
| `is_winding_consistent` | true | Flipped faces invert local normals; slicers mis-classify regions. |
| `connected_components` | 1 (unless the spec is a multi-body plate) | Floating shells, internal duplicates, or stray scan fragments. |
| `boundary_edges` | 0 | Same as watertight, reported as a count. |
| `nonmanifold_edges` | 0 (edges shared by > 2 faces) | T-junction fins, touching bodies; break offsetting and booleans. |
| `volume_cm3` | > 0 | Negative = inside-out mesh. |
| `knife_edges` | 0 dihedrals > 150 deg (`--knife-angle-deg`) | Faces folded back onto their neighbour: zero-thickness creases, typically at boolean seams or stitched patches. Max dihedral near 180 deg is a fold, not a feature. |
| `degenerate_faces` | warning if area < 1e-6 mm^2 | Needles/caps; numerically unstable, often adjacent to knife folds. |
| Weld sweeps `none`, `1e-4`, `1e-3`, `default` | every sweep: 0 boundary, 0 non-2-manifold edges/vertices, 0 self-intersections | A mesh that is clean only before welding hides near-coincident vertices and sub-resolution slivers. pymeshlab `default` merges at 0.01% of the bbox diagonal (~0.03 mm on a 300 mm part). |
| `self_intersections` | 0 faces (pymeshlab per-face) | Interpenetrating surfaces print as blobs or voids and break STEP conversion. |

Always run the gate on the **exported file after reload**, not on the in-memory object.

## 2. Wall thickness (part of `qa_preflight`; `print_qa.py thickness` is a diagnostic without the spec)

- Method: sample surface points (at least one per mm^2, up to 500k) and cast a ray inward along `-face_normal`. Where it
  meets a face within ~32 deg of parallel, the ray length is the thickness. Where the faces meet at a steeper angle (a
  wedge, fin or corner), the thickness is the width across the wedge's bisector at the middle of the ray.
- Default minimum 2.0 mm, or the spec's `min_wall_mm`; thin samples cluster with single linkage at 5 mm.
- Practical floors (0.4 mm nozzle): **0.8 mm absolute minimum** (2 perimeters), **1.2 mm** for robust walls, **2.0+ mm** for structural/clip features, snap-fit roots >= 1.5x nominal wall.
- Rays beside edges: a short reading is excused only at an edge of a full wall, that is, the two faces are not
  parallel (more than 5 deg apart), an edge is within 1.03 required walls in the direction where they meet, and 1.25
  required walls the other way the solid is at least the required wall wide (`excused_at_edges` counts them). The
  edge-distance test makes about 44 deg the sharpest excused edge (44.0 passes, 43.5 fails), so a 45 deg chamfer that
  comes out at 44.5-44.9 deg passes (with a sharp-edge warning if it ends in a knife edge) and 43 deg fails. Everything else blocks with its location: parallel-sided bars, ribs, lips, grille webs and beads
  of any height, a wall that thins mid-wall at a bend, and a fin or edge that stays thinner than the wall for more than
  one wall depth from its tip (a blunt 45 deg fin with a 1 mm top is thin for only 1.2 mm and passes). Single samples at pointed corners (three faces
  meeting) can also read thin, because the direction where two faces meet does not point at the corner.
- Sharp edges warn, never block: an excused reading where the faces meet at under 53 deg in a knife edge (the solid is
  narrower than one 0.4 mm line 0.2 mm inside the tip) is listed in `sharp_edges` with location and angle. A chamfer,
  rounding or 60 deg edge is not a knife edge. The tip prints rounded and weak; add a land or a radius if it matters.
- Hairline slits warn, never block: two faces inside the solid that face each other less than 0.01 mm apart (a crack
  left by a boolean or an export) are listed in `slits`; the wall is measured across the slit, since the slicer fuses
  it. Close it in a rebuild.

## 3. DFAM in the current pose (`analyze_fdm_dfam`)

| Metric | Guidance |
| --- | --- |
| `bed_contact_area_mm2` | Larger = better adhesion. < ~2% of footprint on a tall part -> brim or reorient. |
| `bed_flatness_residual_mm` | p95 Z spread of bottom faces. > 0.3 mm means the "flat" base rocks; trim or add a raft/sacrificial base. |
| `overhang_area_mm2` / clusters | Downward faces steeper than `overhang_deg` (45 deg) from vertical and above the bed band. Each cluster needs supports, a chamfer/teardrop redesign, or a different pose. |
| `stability_ratio` | height / narrowest bed footprint width. > 3: wobble/tip risk; > 5: expect failures without brim/support fence. |

## 4. Orientation ranking (`rank_print_orientations`)

Candidates: +/-X, +/-Y, +/-Z up, plus up to 4 largest planar regions placed face-down. Sorted stable-first (`stability_ratio <= max_stability_ratio`, default 5), then by `(overhang_area, -bed_contact_area, height)`. The ranking does **not** consider surface finish on cosmetic faces, layer-line strength direction, or support-scar location, so choose a pose with the ranking as evidence, then state the trade-offs in the handoff (e.g. "outer cosmetic face up; supports only on the inner flange").

## 5. Repair vs rebuild

`repair_mesh_print_defects` is for **isolated** defects (a few degenerate faces, a handful of knife folds, a pinhole). Rebuild from the clean source instead when any of these hold:

1. `repair` does not reach `ready_to_print`.
2. Defects reappear after the next edit (seam keeps re-breaking).
3. The ledger reports `stacked_depth >= 3` or `consecutive_qa_failures >= 2` (automatic fresh-rebuild escalation).
4. Defects are spread along long seams (> ~10 clusters), which points to a construction method problem, not local noise.

Prefer one deterministic build script that goes from source scan/CAD to final mesh (SDF or manifold3d booleans) over successive patch layers.

## 6. Simplification budget (`simplify_for_slicer`)

- Default: manifold3d `simplify(0.02 mm)`, budget Hausdorff <= 0.08 mm vs the full-resolution mesh (half a layer height at 0.16-0.2 mm layers).
- The simplified mesh must pass the full topology gate itself; it is a separate deliverable (`<prefix>_light.*`).

## 7. STEP export (`export_and_verify_step`)

- FreeCAD: mesh -> `Part.Shape.makeShapeFromMesh(sew_tol)` -> shell -> solid -> STEP, then reload and require exactly 1 solid, `isValid()`, `isClosed()`, volume > 0.
- Meshes above `max_facets` (350k) are decimated first; tessellated STEP is large (1 B-Rep face per triangle). Run the topology gate first: a mesh with self-intersections will not become a valid solid.
