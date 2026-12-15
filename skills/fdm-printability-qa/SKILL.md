---
name: fdm-printability-qa
description: Deterministic FDM print-readiness gate for triangle meshes (.3mf/.stl/.obj/.ply) - strict watertight/winding/component audit with multi-threshold vertex-weld sweeps, self-intersection and knife-fold detection, inward-raycast wall thickness, bed contact/overhang DFAM, orientation ranking, print-defect repair, slicer simplification with a deviation budget, and FreeCAD STEP export with reload verification. Use before handing over ANY printable mesh, after every geometry edit, and whenever a slicer or user reports holes, slivers, seams, or "non-manifold" errors.
---

# FDM Printability QA

Printed parts reproduce every mesh defect: tiny slivers, steps, seams, knife-edge folds and self-intersections show up in the plastic. This skill is the **objective gate** a mesh must pass before it is called print-ready. It wraps `meshkit.qa_dfam` (`tools/meshkit/src/meshkit/qa_dfam.py`).

Thresholds, defect definitions and repair-vs-rebuild guidance: `references/fdm-dfam-and-weld-rules.md`.

## CLI (`scripts/print_qa.py`)

Let `PQ=.agents/skills/fdm-printability-qa/scripts/print_qa.py`. It re-execs into `tools/meshkit/.venv/bin/python` automatically and works from any working directory. Add `--json` for full machine-readable output. **Exit code 1 means the gate failed**, so commands can be chained in scripts.

| Command | Gate (exit 0 when) | What it answers |
| --- | --- | --- |
| `./bin/meshkit qa_preflight part.3mf --spec-path spec.json` | `passed` (no `blocking` reason) | **The gate.** Topology at every weld level (the coarse default weld only warns), body count, wall thickness (an edge of a full wall is excused; bars, ribs, lips, beads, a mid-wall thinning, and fins or edges that stay thinner than the wall for more than one wall depth (sharper than about 44 deg, so a 45 deg chamfer that came out at 44.8 still passes) block; a knife edge of about 44 to 53 deg warns as `Sharp edge:`; a hairline slit under 0.01 mm warns as `Hairline slit:` and the wall is measured across it), declared thin features, banding, defect xyz (`--closeup-png`). Limits come from the spec only. |
| `./bin/meshkit qa_fit part.3mf --spec-path spec.json` | every fit check passes | Pass-through envelopes and mating clearances from the spec, computed on the mesh. |
| `./bin/meshkit qa_coupon part.3mf --out-path c.3mf --region x0,y0,z0,x1,y1,z1` | coupon is clean | Small test piece of a risky fit or support (optionally the mating part too, `--other-path`). |
| `./bin/meshkit support_fence part.3mf --out-path f.3mf --spec-path spec.json` | no loose piece, teeth only on allowed surfaces, clearance kept | Sacrificial fence in print pose; slice it with `--no-pose-from-spec`. |
| `$PQ audit part.3mf` (diagnostic, not the gate) | `ready_to_print` | Watertight? consistent winding? 1 component? 0 boundary / non-manifold edges after weld 1e-4, 1e-3 and pymeshlab default (~0.01% bbox diag)? 0 self-intersections? 0 knife folds > 150 deg? |
| `$PQ thickness part.3mf --min-mm 2.0` (diagnostic, not the gate) | no samples below `--min-mm` | p0.1/p1/p5/p50 wall thickness and clustered thin regions (centroids + min per cluster). |
| `$PQ dfam part.3mf` | (report) | Bed contact area & flatness, XY footprint, height, stability ratio, unsupported overhang area + clusters - in the **current** pose. |
| `$PQ orientations part.3mf --top 3` | (report) | 6 axis poses + up to 4 largest-flat-face poses ranked stable-first (`stability_ratio <= --max-stability-ratio`, default 5), then by `(overhang area, -bed contact, height)`, with exact 4x4 transforms. |
| `$PQ repair part.3mf --out part_fixed.3mf` | repaired mesh `ready_to_print` | Collapses needles/caps, unfolds knife folds, strips non-manifold fins, closes holes / self-intersections; reports before/after QA. |
| `./bin/meshkit qa_local_repair part.3mf --out-path part_fixed.3mf` | repaired mesh `ready_to_print` | **Memory-safe local defect repair** for dense meshes (200k–1.5M faces): local smoothing around defect seeds, link-condition-safe short-edge collapse, and source-surface reprojection. |
| `$PQ simplify part.3mf --out part_light.3mf --max-dev-mm 0.08` | QA passes **and** Hausdorff <= budget | Decimated `_light` mesh via `manifold3d.simplify` with **automatic error-bounded PyMeshLab quadric fallback** if deviation exceeds budget. |
| `$PQ step-export part.stl --out part.step` | 1 valid, closed solid on reload | Mesh -> FreeCAD B-Rep solid -> STEP, then reloaded and checked (`solids==1`, `isValid`, `isClosed`, volume, bbox). |
| `./bin/meshkit qa_mating_fit a.3mf b.3mf --min-clearance-mm 0.20` | `interference_mm3 == 0` **and** `clearance_ok` | Exact `manifold3d` 3D boolean interference volume + near-zone surface clearance between mating parts, hardware gauges, or sacrificial supports. |
| `./bin/meshkit bambu_slice part.3mf --out-3mf plate.3mf --spec-path spec.json` | slice, safe bed and G-code audit pass, and every slicer warning is accepted in the spec with a reason | Material and support strategy are required (no PETG fallback); bundled H2C profiles; left nozzle, diagonal placement, layer ranges; `--bare` weighs the part without supports. |
| `./bin/meshkit gcode_audit plate.3mf` | `moves_in_exclusion == 0` **and** probes pass | Verifies zero exclusion-zone moves, observed layer heights (including variable-layer ranges), tool move counts, and optional `T0` PETG extrusion at critical necks/text. |

## Standard gate (run on the exported file, not the in-memory mesh)

Always check the file **after export and reload**: 3MF/STL writers can weld, split, or reorder geometry. The gate is
`qa_preflight` with the part's spec and run folder, so the limits come from the spec and the result is recorded for
`ledger_log`, `verify_bundle` and the review. `finish` (scan-to-print-pipeline) runs this whole chain.

```bash
./bin/meshkit qa_preflight out/part.3mf --spec-path spec.json --run-dir runs/part --closeup-png runs/part/defects.png
./bin/meshkit qa_fit out/part.3mf --spec-path spec.json --run-dir runs/part      # when the spec has fit checks
PQ=.agents/skills/fdm-printability-qa/scripts/print_qa.py
$PQ orientations out/part.3mf --top 3 --json            # pick a pose, then:
$PQ dfam out/part_oriented.3mf --json                   # verify the chosen pose
```

`$PQ audit` and `$PQ thickness` are diagnostics only: they take no spec, record nothing, and `verify_bundle` does not
accept them as the gate.

## Interpreting results

- **`passed: false` is a blocker** (`ready_to_print` is the same value). Read `blocking`; `warnings` do not fail the gate. A thin area that is meant to be thin goes into the spec's `thin_features` with a reason, never into a lower global limit. Warnings such as degenerate faces often travel with knife folds.
- **Knife edges / self-intersections clustered in a few spots** usually come from boolean seams or patch stitching. Try `repair` once. If it does not reach `ready_to_print`, or the same defect reappears after the next edit, **stop patching and rebuild from clean sources** (see the ledger's fresh-rebuild escalation) - stacking repairs onto a derived mesh is how defects multiply.
- **Weld sweep disagreement** (clean at `none` but non-manifold at `1e-3` / `default`) means near-coincident vertices or sub-0.03 mm slivers: geometry finer than any printer can lay down, and a sign of a fragile seam.
- **Thin wall regions** block. If one is meant to be thin, ask the user, then declare it in the spec's `thin_features` with a tight box, its own `min_mm` and a reason that gives the design and the measured value; never lower the global wall. 0.8 mm (two 0.4 mm lines) is the floor: a declaration that allows less, or whose box covers more than 10 % of the surface, warns.
- **Orientation stability.** Poses with `stability_ratio` (height / narrowest footprint width) above `--max-stability-ratio` (5) rank after every stable pose; `stable_candidate_count: 0` means no pose is self-supporting, so plan a brim, support fence, or sacrificial base. Between ~3 and 5 the part may still wobble on fast printers.
- **Simplifying a part yourself:** coarse tolerances (`1e-3` relative) can collapse thin internal ribs into non-manifold fins; use `3e-4` or smaller (or `qa_simplify` with its automatic error-bounded fallback) and verify the result.
- **`within_budget: false`** on `simplify`: lower `--tolerance-mm` or raise `--target-faces`; never ship a `_light` mesh that fails QA.

## Python API

```python
from meshkit.qa_dfam import (strict_mesh_qa, audit_wall_thickness, analyze_fdm_dfam,
    rank_print_orientations, repair_mesh_print_defects, simplify_for_slicer, export_and_verify_step)
```

All accept a path or a `trimesh.Trimesh` and return JSON-safe dicts. They are also exposed by the unified `meshkit` CLI and the `meshkit-mcp` server (see `tools/meshkit/README.md`).

## Related skills

- `watertight-mesh-cad` - build/rebuild geometry that passes this gate.
- `agentscad-fdm-dfam` - B-Rep (`.step`) DFAM; use this skill for triangle meshes.
- `mesh-visual-judge` - visual evidence; a mesh can pass this gate and still look wrong.
- `scan-to-print-pipeline` - where this gate sits in the end-to-end flow.
