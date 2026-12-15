# Scan Alignment & Comparison Pitfalls

Hard-won failure modes encountered when aligning real photogrammetry / LiDAR / structured-light scans against CAD references, and how `meshkit.align_compare` mitigates them.

## 1. Floor, Table, and Carpet Sheet Hijacking

**Failure mode:** Handheld phone/LiDAR scans almost always capture a wide planar sheet of the table or carpet at `z_min`. If you run naive ICP or bounding-box centering on the raw scan:
- The floor sheet drags the bounding-box centroid downward and laterally.
- Horizontal floor faces overwhelm point-to-point ICP correspondences, tilting the aligned part or locking the part's bottom face onto the floor plane instead of the true mounting flange.

**Mitigation:**
1. Always inspect with `detect_scan_floor_artifacts()` first. It flags floor sheets using four independent signals:
   - `has_xy_overhang` (`xy_overhang_ratio > 1.05` vs upper body),
   - upward-facing (`+Z`) planar area near `z_min` (`upward_floor_area_fraction >= 0.03`),
   - dominant bottom area (`>= 0.50`, or `>= 0.15` on open scans),
   - UV texture RGB contrast (`color_delta_rgb >= 45.0` between bottom band and upper body).
2. During ICP, pass `max_abs_normal_z=0.4` (and `z_range` above `recommended_trim_z_mm` if needed) so ICP ignores horizontal floor and crown surfaces and registers purely on steep side walls.
3. Combine with `trim_quantile=0.75..0.85` and `normal_cos_min=0.65` so modified regions, holes, or scan blobs are rejected as outliers instead of pulling the rigid transform.

## 2. Meter vs. Millimeter Scale Traps

**Failure mode:** Photogrammetry apps (Polycam, Scaniverse, RealityCapture, ARKit) frequently export `.obj`/`.glb` meshes in **meters** (`extents ~ 0.08–0.40`), whereas FDM slicers and CAD solids expect **millimeters**. Feeding an unscaled meter scan into `z_band_mm=8.0` or `f1_tau_mm=1.0` causes the entire part to fit inside the bottom band and yields bogus 100% F1 scores.

**Mitigation:**
- Run `normalize_scan_units(mesh, auto=True)` (built into `scan_align.py inspect` and `level`). Meshes with `0.02 < max_extent < 2.0` automatically scale by `1000.0` (`reason="auto_m_to_mm"`).
- Always cross-check `normalized_extents_mm` against a known physical dimension (e.g., bolt spacing, overall length, or reference CAD bounds) before trusting alignment. For inch exports (`scale=25.4`), pass `--scale 25.4` explicitly.

## 3. Steep Initial Tilt & Base-Plane Leveling

**Failure mode:** A single-pass plane fit on faces with `normal.z < -0.9` misses the real base if the scan was captured tilted by >25 degrees, or gets skewed by a single noisy overhang lip.

**Mitigation:**
- `level_and_orient_scan()` runs **3 iterative area-weighted SVD plane fits**, relaxing the cosine threshold (`0.9 -> 0.75 -> 0.55 -> 0.35`) if initial tilt is steep, and trimming the top 10% plane-distance outliers on iterations 2 and 3.
- After leveling, check `residual_p95_mm` in the report: a clean flat flange typically has `residual_p95_mm < 0.5 mm`. Large residuals indicate a curved base or unremoved floor blobs.

## 4. 90-Degree Symmetry Ambiguity in Bilateral Yaw Alignment

**Failure mode:** Parts that are nearly square in plan view (or doubly symmetric) have two orthogonal planes with equally low reflection error. A naive global minimum over `[-90°, 90°)` can unexpectedly spin the part by 90 degrees.

**Mitigation:**
- `_estimate_bilateral_yaw_and_x_center()` checks candidates within a tie tolerance of the minimum reflection error and selects the angle closest to `0°`, removing only residual yaw while preserving coarse heading.
- For asymmetric parts, pass `--no-symmetry-x` (`align_symmetry_x=False`) to disable bilateral yaw optimization.

## 5. Unintended Drift Outside Edit Zones

**Failure mode:** Global median/RMSE deviation metrics can look healthy (`< 0.3 mm`) even when a localized CAD edit accidentally shifted an untouched mating flange or boss by `1.5 mm`.

**Mitigation:**
- Always pass `--edit-zone xmin,ymin,zmin,xmax,ymax,zmax` to `surface_deviation_audit()` covering every intentionally modified region.
- Verify `outside_edit_zones_p99_mm` and `outside_edit_zones_max_mm` stay near zero (bounded only by sampling discretization, typically `< 0.3–0.5 mm` at 100k samples).

## 6. Boundary Roll-Off & Hole Spikes in Polynomial Surface Fitting

**Failure mode:** Raycasting a scanned top surface without eroding the perimeter captures beveled edges, vertical drop-offs, and mounting holes, which introduce severe Runge-like oscillations in a degree-4 2D polynomial fit.

**Mitigation:**
- Always pass `erode_mm=4.0..8.0` to `raycast_surface_and_fit_poly()` to erode the valid raycast support inward from all silhouettes.
- Explicitly mask mounting bosses, recessed holes, or scan tears with `exclude_circles=[(cu, cv, radius), ...]` and filter drop-offs with `z_min_valid`.
- Use the `RdBu_r` residual diagnostic plot (`--out-plot`) to visually confirm residuals are spatially random (`rmse_mm < 0.3 mm`) rather than structured ripples.
- Evaluate fitted surfaces solely through `eval_poly_2d(u, v, poly_result)` so the normalized `center_uv` and `scale_uv` coordinates match the fitted basis exactly.
