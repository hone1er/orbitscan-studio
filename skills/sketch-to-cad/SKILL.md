---
name: sketch-to-cad
description: Reconstructs a dimensioned parametric CAD model from a hand sketch, photo, screenshot, drawing scan, or video frames — extracts features and dimensions, infers missing ones from scale references, and records confidence for every dimension. Use when the user uploads an image or video of a part or product and wants a CAD model, reverse engineering, or a measured drawing.
---

# Sketch / Photo / Video → CAD

In this workspace, pairs with **`photo-reference-analysis`** (contact sheets, px→mm ruler calibration, silhouette extraction, markup crops, photo-vs-render comparisons) and **`solidcraft-cad`** (primary parametric B-Rep CAD engine replacing Fusion 360: builds editable `.sc` + analytic `.step` + fine-chord `.3mf`/`.stl`, with native `canvas.insert` / `canvas.calibrate` tracing). Fall back to `watertight-mesh-cad` only for direct organic mesh/SDF warps.

## Workflow
1. **Ingest (token-efficient).**
   - Multiple images: pack them into **1** labeled contact sheet first (`./bin/meshkit photo_sheet ... --out-png work/photos_sheet.png`) instead of opening every full-res photo individually. If the user marked up an image with red/yellow/cyan circles, run `photo_markups`.
   - Video: pull frames at viewpoint changes: `ffmpeg -i in.mp4 -vf "select='gt(scene,0.25)'" -vsync vfr frames/f_%03d.png`, pack into `photo_sheet`, and keep 6–12 key views.
   - Classify each view: front, side, top, isometric, or oblique. Check EXIF focal length from `photo_sheet` for perspective distortion.
2. **Establish scale.** Use, in order of preference: a 3D scan if supplied (`scan_triage`), a dimension written on the sketch, a tape/ruler or known-size object in frame (`references/scale_refs.md` + `photo_measure` or SolidCraft `canvas.calibrate`), a standard fastener/feature, or a user-supplied overall size. Don't guess absolute scale.
3. **Feature decomposition.** List features in build order: base shell/prism/loft → fillets → shell/thicken → bosses/lips/ribs (`plastic.boss`, `plastic.lip`, `solid.rib`) → pockets and holes → patterns. Explicitly exclude scanned/photographed non-plastic hardware (bolts, grommets, metal straps) and identify symmetry planes.
4. **Dimension table.** For every parameter, record: value, unit, source (`scan` / `annotated` / `photo_measure px→mm` / `standard part` / `assumed`), and confidence (high / medium / low). Use `photo_profile` to extract 2D silhouette curves from clean orthographic views.
5. **Build** with **`solidcraft-cad`** (MCP `batch` or headless `./bin/meshkit sc_run` JSON command script), declaring every key dimension with `parameters.add` and checking `measure {}` after each stage.
6. **Verify by overlay.** Render matching views (`sc_snapshot` / `render_sheet`) and compare side-by-side against the reference photos with **`photo_compare`**. Fix mismatches via `parameters.change` / `timeline.edit` and re-gate the exported `.3mf` with `qa_preflight`.
7. **Deliver**: SolidCraft `.sc`, analytic `.step`, printable `.3mf`/`.stl` (+ `_light`), build script, dimension table with confidence, and a "please confirm" list of the 3–5 low-confidence dimensions that matter most.

## Multi-part products
Break the product into an assembly tree first: a subassembly → part list with interfaces. Model the interfaces (mating faces, shafts, fastener patterns) at high confidence before cosmetic surfaces. For vehicles and products filmed in motion, use rotating or turntable segments for proportions and close-ups for details.
