# SDF & Manifold3D CAD Patterns

Proven geometric patterns for modifying high-detail meshes without breaking watertightness, creating coplanar boolean artifacts, or losing crisp CAD detail outside the edited region.

## 1. Localized SDF Patch Replacement (`replace_box_with_patch`)

**Problem:** Converting an entire high-detail mechanical part into a global voxel SDF destroys sharp threads, mounting holes, embossed ribs, and thin lips unless the voxel spacing is impossibly fine. Conversely, cutting a patch out of `base_mf` and pasting a replacement with the exact same box `[lo, hi]` causes coplanar faces that trigger boolean z-fighting or zero-thickness cracks.

**Pattern:**
1. Choose a tight local patch box `[lo, hi]` enclosing only the feature to be sculpted/blended, with `margin >= 3 * spacing` beyond the actual SDF modification zone so the modified SDF matches the base SDF identically along the box walls.
2. Build the grid with `axes, (X, Y, Z) = make_sdf_grid(lo, hi, spacing=0.35, irrational_offset=0.0137)`.
   - The `irrational_offset` shifts grid planes off exact integer CAD coordinates (`0.0`, `5.0`, `10.0`), eliminating marching-cubes degenerate coplanar ridges.
3. Evaluate `d_base = eval_sdf(base_mf, (X, Y, Z))` (negative inside, positive outside).
4. Compute your analytical feature SDF `d_feat` and blend locally using `smin`, `smax`, `rounded_intersect`, or `chamfer_45`, gated by a C2 `smoothstep5` or `radial_keepout_mask` so `d_new == d_base` smoothly before reaching `[lo, hi]`.
5. Extract a closed watertight patch via `patch = sdf_to_patch_mesh(d_new, axes, spacing)`.
   - `sdf_to_patch_mesh` pads the volume by 1 voxel of `+1.0` so marching cubes always closes the boundary shells cleanly.
6. Splice back into `base_mf` via `replace_box_with_patch(base_mf, patch, lo, hi, inset=0.4, mirror_x=...)`:
   - `patch` is intersected with `[lo, hi]`.
   - `base_mf` has the strictly smaller box `[lo + inset, hi - inset]` subtracted.
   - The overlap collar of width `inset` guarantees robust manifold3d union with zero coplanar seams.
   - Set `mirror_x=True` to apply the identical left/right edit symmetrically across `X = 0` in one batch boolean.

## 2. Smooth SDF Operators Quick Cheat Sheet

With standard CAD SDF sign convention (`d < 0` inside solid, `d > 0` outside):
- **Sharp union:** `np.minimum(a, b)`
- **Filleted union:** `smin(a, b, k)` (smoothly rounds concave junctions; blends over `|a - b| < k`)
- **Sharp intersection:** `np.maximum(a, b)`
- **Filleted intersection:** `smax(a, b, k)` or exact circular-arc `rounded_intersect(a, b, r)`
- **Filleted subtraction (`A \ B`):** `smax(a, -b, k)` or `rounded_intersect(a, -b, r)`
- **45-degree FDM-friendly chamfered edge:** `chamfer_45(a, b, size)` (avoids steep bottom-edge overhangs that droop on FFF printers when rounded with a tangent fillet)
- **Mating-feature keepout:** Multiply any displacement or blend weight by `radial_keepout_mask(X, Y, cx, cy, r_keepout, transition_width)` so screw bosses and dowel holes remain 100% unmodified (`mask == 0` inside `r_keepout`).

## 3. Concave-Safe Filleted Polygon Lofting (`loft_buffered_polygon`)

**Problem:** Naive vertex-index lofting between a Shapely polygon and its inward buffer (`poly.buffer(-offset)`) fails whenever the buffer changes vertex count or splits a concave notch—producing twisted bowtie faces and non-manifold edges.

**Pattern:**
- Extract the base contour via `slice_polygons(mesh, axis="z", pos=z0)[0]`.
- Define a monotonic schedule of `(z_val, inward_offset)` layers (e.g., a quarter-circle top fillet or 45° chamfer stack).
- `loft_buffered_polygon` resamples the base ring to `n_pts`, projects each point along its inward normal onto a dense `cKDTree` of the buffered contour, enforces **cyclic monotonicity** so concave corners never fold backward, deduplicates collapsed consecutive vertices per layer, and triangulates end caps with `manifold3d.triangulate(..., allow_convex=False)`.
- Guard against over-buffering: inward offset must remain strictly smaller than the local half-thickness of the polygon so `poly.buffer(-off)` does not collapse to empty area.

## 4. Shape-Preserving PCHIP Cutters (`extrude_pchip_cutter`)

**Problem:** Cubic splines (`CubicSpline`) overshoot between control points, accidentally gouging mating walls or creating unintended bumps when trimming a curved skirt or crown.

**Pattern:**
- Use `extrude_pchip_cutter(ctrl_u, ctrl_w, w_floor, span_min, span_max, plane="xz", extrude_axis="y")` which uses monotonic `scipy.interpolate.PchipInterpolator` (zero overshoot between monotone knots).
- Place `w_floor` strictly outside the part bounds (either below `min(w)` or above `max(w)`) and set `[span_min, span_max]` wider than the part along `extrude_axis` to avoid grazing coplanar boolean faces.
- The helper automatically corrects triangle winding for any `(plane, extrude_axis)` permutation (`det(perm) < 0` flips faces).

## 5. Pre-Refined C2 Smooth Warping (`warp_mesh_smooth`)

**Problem:** Warping a coarse CAD mesh (e.g., a flat lid with long diagonal triangles spanning 40 mm) produces jagged faceted creases and can invert triangles if the displacement gradient is too steep.

**Pattern:**
- `warp_mesh_smooth(mesh_or_mf, warp_fn, max_edge_mm=2.4)` first calls `mf.refine_to_length(max_edge_mm)` to ensure uniform triangle density, then runs `mf.warp_batch(...)` with your vectorized C2 warp (e.g., `smoothstep5` envelope * polynomial elevation delta), and asserts `tm.is_watertight`.
- Keep the Jacobian determinant of `warp_fn` strictly positive (`dz/dz > 0`, displacements smaller than local wall thickness) so opposing shell walls never pass through each other.

## 6. Clean Mirroring (`mirror_mesh_clean`)

**Problem:** Negating one coordinate (`verts[:, 0] *= -1`) reverses the determinant of the transform (`det = -1`), turning every triangle inside-out (`volume < 0`). Slicers and `manifold3d` reject inverted meshes or print them with inverted walls.

**Pattern:**
- Always use `mirror_mesh_clean(mesh, axis="x", plane_coord=0.0)` (or `mesh_ops.py mirror`), which reflects across `axis == plane_coord`, calls `invert()`, `fix_normals()`, `merge_vertices()`, and asserts `is_watertight` and `volume > 0`.
