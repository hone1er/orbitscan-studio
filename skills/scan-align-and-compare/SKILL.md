---
name: scan-align-and-compare
description: Deterministic 3D scan unit normalization (m -> mm), floor/table artifact detection, iterative SVD base leveling, bilateral yaw alignment, multi-stage trimmed ICP registration, bidirectional surface/symmetry deviation audits, multi-panel cross-sections, and raycast 2D polynomial surface fitting via scripts/scan_align.py and meshkit.align_compare.
---

# Scan Align & Compare

Use this skill whenever ingesting a raw 3D scan (`.obj`, `.stl`, `.3mf`, `.ply`, `.glb`), aligning a scan to a reference CAD mesh, measuring bidirectional surface or symmetry deviations, plotting cross-sections, or fitting a smooth polynomial elevation surface to noisy scan data.

Detailed failure modes (floor-sheet ICP hijacking, UV-seam non-watertightness, meter-vs-mm scaling, and erosion boundary spikes) are documented in `references/alignment-pitfalls.md`.

## CLI Quick Reference (`scripts/scan_align.py`)

Let `SA=.agents/skills/scan-align-and-compare/scripts/scan_align.py`. The script automatically re-execs `tools/meshkit/.venv/bin/python` when invoked directly.

### 1. Triage, Clean Debris, Primitive Decomposition & Confidence Masking (BEFORE Slicing)
For the fastest intake on any raw scan (units, floating photogrammetry debris components, floor sheet, primitive decomposition, and unreliable scan-zone masking), use the unified CLI **before** taking targeted cross-sections:
```bash
./bin/meshkit scan_triage /abs/path/to/raw_scan.obj
./bin/meshkit scan_clean /abs/path/to/raw_scan.obj --out-path work/scan_clean.stl   # strips debris + m->mm (+ optional --z-trim-mm)
./bin/meshkit scan_primitives work/scan_clean.stl                                   # RANSAC planes, cylinders, cones, symmetry plane & sharp normal-discontinuity ridges/intersections
./bin/meshkit scan_confidence work/scan_clean.stl                                   # masks platter contact, colored putty/fixture blobs & occluded dark concave interiors
```
- **`scan_primitives`** extracts exact analytic planes, cylinders, cones, symmetry plane, and sharp normal-discontinuity ridges/intersections so you build clean feature-based primitive B-Rep geometry instead of blindly slicing every 5–10 mm into multi-station spline lofts.
- **`scan_confidence`** flags unreliable scan zones (platter contact skirts, colored putty/fixture blobs, dark/glossy/occluded concave interiors). **Never chase `< 1 mm` scan deviation inside low-confidence regions** — trust calibrated full-res photos (`work/key_photos/` + `photo_reproject`) for surface class, crease sharpness, and interior topology.
- Textured OBJs are welded by position on load, so UV seams no longer look like separate pieces. `scan_clean` refuses to drop more than 10 % of the surface unless you pass the override it names. The `m -> mm` guess is not a scale check: confirm scale with one real measurement (spec `scale`).
- Or run `$SA inspect /abs/path/to/raw_scan.obj --json` for detailed floor diagnostics (`unit_normalization.applied_scale`, `floor_artifacts.has_floor_sheet`, `recommended_trim_z_mm`, `color_delta_rgb`).

### 2. Level Base Plane, Remove Bilateral Yaw & Zero Z
Runs 3 iterative area-weighted SVD base-plane fits (with 90th-percentile outlier trimming on passes 2–3), estimates bilateral X-symmetry yaw and X-center, and translates the leveled base plane to `Z = 0`:
```bash
$SA level /abs/path/to/raw_scan.obj --out work/scan_leveled.obj --json
```
Useful flags: `--scale`, `--no-auto-scale`, `--bottom-band-mm 30.0`, `--bottom-normal-cos 0.9`, `--no-symmetry-x`, `--no-z-zero`.

The base fit uses only the **lowest** downward-facing plane in the band, so ledges or stepped undersides parallel to the base no longer bias the tilt.

**Symmetry yaw only applies to bilaterally symmetric parts** (racks, centered brackets, symmetric housings). It rotates the part so its *most mirror-symmetric* plane lands on `X=0`. For asymmetric or handed parts (e.g. a left-only or right-only cover/floorboard), that plane is arbitrary — pass `--no-symmetry-x` and let `icp` or explicit feature datums set yaw. Check symmetry first with `deviation --symmetry-axis x` (a `p95` of several mm confirms the part is asymmetric).

### 3. Multi-Stage Trimmed SVD ICP Alignment
Aligns `source` onto `target` with bounds-center pre-alignment, optional normal/Z filtering (with automatic `<100` point fallback), correspondence normal gating (`--normal-cos-min`), and coarse-to-fine trimmed Kabsch/Umeyama updates:
```bash
$SA icp work/scan_leveled.obj work/reference.3mf \
  --max-abs-normal-z 0.4 \
  --trim-quantile 0.80 \
  --normal-cos-min 0.65 \
  --out work/scan_aligned.obj \
  --json
```
**Critical tip:** When a scan includes a floor sheet or modified top crown, pass `--max-abs-normal-z 0.4` (and optionally `--z-range Z_LO Z_HI`) so ICP locks strictly onto vertical side walls instead of drifting onto horizontal artifacts. Add `--allow-scale` only if isotropic scale calibration is needed.

### 4. Surface & Symmetry Deviation Audits
Measures bidirectional exact point-to-surface distances (`a_to_b`, `b_to_a`; libigl AABB tree, so identical surfaces score ~0 regardless of sample density), symmetric Chamfer distance, F1 score at `f1_tau_mm`, and strict invariants outside intentionally edited 3D bounding boxes:
```bash
$SA deviation work/model.3mf work/scan_aligned.obj \
  --edit-zone -25,-10,5,25,10,30 \
  --f1-tau-mm 1.0 \
  --symmetry-axis x --symmetry-plane 0.0 \
  --json
```
Pass only `mesh_a` (omitting `mesh_b`) to run a standalone bilateral symmetry audit.

### 5. Targeted 2D Cross-Sections (After `scan_primitives` + `scan_confidence`)
Place targeted cross-sections at feature stations identified by `scan_primitives` and full-res key photos rather than blindly running dense 5–10 mm slices across planar/prismatic faces:
```bash
$SA sections Model=work/model.3mf Scan=work/scan_aligned.obj \
  --axis x --positions -40,-20,0,20,40 \
  --out-png work/sections_x.png --out-json work/sections_x.json --json
```
Pass `--n-slices N` only when surveying a genuinely organic curved zone without planar facets.

### 6. Raycast Elevation Surface & 2D Polynomial Fit
Raycasts a clean elevation field along `axis` (`-1` top-down or `+1` bottom-up), masks circles and erodes perimeter edges (`--erode-mm`), and fits a normalized 2D polynomial of total `--degree`:
```bash
$SA fit-surface work/scan_aligned.obj \
  --ref work/reference.3mf \
  --axis z --direction -1 --degree 4 \
  --erode-mm 5.0 --exclude-circle 0,0,12 \
  --grid-step-mm 1.0 \
  --out-plot work/surface_fit.png --out-json work/surface_fit.json --json
```

## Python Library API (`meshkit.align_compare`)

Import directly inside build or analysis scripts running under `tools/meshkit/.venv/bin/python`:
- `normalize_scan_units(mesh, scale=None, auto=True) -> (mesh, applied_scale, reason)`
- `detect_scan_floor_artifacts(obj_path_or_mesh, z_band_mm=8.0, normal_z_min=0.85) -> dict`
- `level_and_orient_scan(mesh, bottom_band_mm=30.0, bottom_normal_cos=0.9, align_symmetry_x=True, set_z_zero=True) -> (mesh, T_4x4, report)`
- `align_trimmed_icp(source_mesh, target_mesh, trim_quantile=0.80, max_abs_normal_z=None, z_range=None, normal_cos_min=0.65, allow_scale=False, samples=50000, max_iter=80, seed=42) -> dict` (includes live `aligned_mesh`)
- `surface_deviation_audit(mesh_a, mesh_b, edit_zones=None, samples=100000, f1_tau_mm=1.0, seed=42) -> dict`
- `symmetry_deviation_audit(mesh, axis="x", plane=0.0, samples=50000, seed=42) -> dict`
- `plot_cross_sections(meshes_labeled, axis="x", positions=None, n_slices=9, out_png="sections.png", out_json=None) -> dict`
- `raycast_surface_and_fit_poly(scan_mesh, ref_mesh=None, axis="z", direction=-1, degree=4, erode_mm=5.0, exclude_circles=(), z_min_valid=None, grid_step_mm=1.0, out_plot_png=None) -> dict`
- `eval_poly_2d(u, v, poly_result) -> np.ndarray`
