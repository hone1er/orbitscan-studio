---
name: watertight-mesh-cad
description: Exact manifold3d CSG booleans, C1/C2 smooth SDF blending and localized patch replacement, concave-safe filleted polygon lofting, PCHIP profile cutters, C2 smooth mesh warping, and clean outward-wound mirroring via scripts/mesh_ops.py and meshkit.cad_ops.
---

# Watertight Mesh CAD

Use this skill whenever building or modifying 3D-printable triangle meshes that must remain **strictly watertight, outward-wound, and manifold (`manifold3d.Error.NoError`)** across booleans, organic fillets/blends, localized SDF patches, lofts, extruded spline cutters, and smooth deformations.

Core mathematical recipes and anti-z-fighting patterns live in `references/sdf-and-manifold-patterns.md`.

Sacrificial support fences are not hand-built here: use `./bin/meshkit support_fence` (see the fdm-printability-qa skill), which also checks gaps, contacts and loose pieces on the real solids.

## CLI Quick Reference (`scripts/mesh_ops.py`)

Let `MO=.agents/skills/watertight-mesh-cad/scripts/mesh_ops.py`. The script automatically re-execs `tools/meshkit/.venv/bin/python` when invoked directly.

### 1. Clean Mirroring (Inverts Winding & Verifies Watertightness)
Mirrors across `axis == plane` (e.g., generating a matching Left cover from a Right cover), automatically flipping triangle winding, fixing normals, and asserting positive volume:
```bash
$MO mirror work/right_cover.3mf --axis x --plane 0.0 --out work/left_cover.3mf --json
```

### 2. Exact `manifold3d` Booleans
Runs guaranteed-manifold CSG (`union`, `difference`, `intersection`) across 2 or more `.3mf`/`.stl`/`.obj`/`.ply` meshes:
```bash
$MO boolean work/base.3mf work/cutter_a.stl work/cutter_b.stl \
  --op difference --out work/trimmed.3mf --json
```

### 3. Edge-Length Refinement
Subdivides a manifold mesh so no edge exceeds `--max-edge-mm` (critical before smooth vertex warping or localized curvature edits):
```bash
$MO refine work/base.3mf --max-edge-mm 2.0 --out work/base_refined.3mf --json
```

### 4. Cross-Section Polygon Inspection (`slice-info`)
Slices a mesh along `x`, `y`, or `z` and prints closed Shapely polygon counts, areas, perimeters, bounds, centroids, and hole counts (sorted largest-area-first):
```bash
$MO slice-info work/part.3mf --axis z --positions 0.5,5.0,15.0 --json
```

## Python Library API (`meshkit.cad_ops`)

For parametric build scripts, import directly from `meshkit.cad_ops` under `tools/meshkit/.venv/bin/python`:

### 1. Exact `manifold3d` <-> `trimesh` Conversions & CSG
- `to_manifold(mesh_or_path, weld=True) -> manifold3d.Manifold` — Welds vertices, removes degenerate faces, fixes outward winding, retries with `merge()` and `Mesh64` if float32 quantization collapses near-coincident vertices, and asserts `Error.NoError`.
- `to_trimesh(mf_obj, process=False) -> trimesh.Trimesh` — Extracts float64 vertices/faces cleanly via `to_mesh64()`.
- `box_manifold(lo, hi) -> manifold3d.Manifold` — Axis-aligned watertight box spanning `[lo, hi]`.
- `boolean_op(items, op="union") -> manifold3d.Manifold` — Batch exact CSG (`"union"`, `"difference"`, `"intersection"`).

### 2. Smooth Implicit & SDF Blending Primitives
All accept scalars or broadcasted NumPy arrays:
- `smoothstep3(a, b, t)` / `smoothstep5(a, b, t)` — C1 cubic and C2 quintic Hermite ramps with safe `a == b` guard.
- `smin(a, b, k)` / `smax(a, b, k)` — Quadratic polynomial smooth min (fillet union) and smooth max (fillet intersect/subtract).
- `rounded_intersect(a, b, r)` — Exact circular-arc filleted intersection of radius `r`.
- `chamfer_45(a, b, size)` — 45-degree chamfered intersection with leg `size` (FDM-printable overhang relief).
- `radial_keepout_mask(x, y, cx, cy, r_keepout, transition_width)` — C2 radial mask (`0` inside `r_keepout`, rising smoothly to `1` at `r_keepout + transition_width`) to keep mating holes/bosses untouched during smooth edits.

### 3. Localized SDF Grid & Seamless Mirrored Patch Replacement
- `make_sdf_grid(lo, hi, spacing, irrational_offset=0.0137) -> (axes, (gx, gy, gz))` — Uniform 3D grid with subtle irrational phase offset to prevent marching-cubes grid-plane snapping on integer CAD coordinates.
- `eval_sdf(mesh_or_path, grid_axes_or_G, backend="auto") -> np.ndarray` — Signed distance (`< 0` inside, `> 0` outside) via fast libigl winding numbers with automatic trimesh fallback.
- `sdf_to_patch_mesh(sdf_volume, axes, spacing) -> trimesh.Trimesh` — Padded marching-cubes extraction (`level=0.0`) producing a closed, outward-wound mesh.
- `replace_box_with_patch(base_mf, patch_mesh, lo, hi, inset=0.4, mirror_x=False) -> manifold3d.Manifold` — Clips patch to `[lo, hi]`, subtracts strictly inset box `[lo + inset, hi - inset]` from `base_mf` to prevent coplanar boolean z-fighting, and unions the patch back in (optionally mirrored across `X = 0`).

### 4. Parametric Slicing, Lofting, PCHIP Cutters, Warping & Mirroring
- `slice_polygons(mesh_or_path, axis="z", pos=0.0) -> list[Polygon]` — Returns valid closed Shapely Polygons sorted largest-area-first (`z -> (x,y)`, `y -> (x,z)`, `x -> (y,z)`).
- `loft_buffered_polygon(base_poly, z_offset_pairs, n_pts=320) -> manifold3d.Manifold` — Watertight multi-layer inward-offset loft using dense `cKDTree` cyclic-monotonic projection and concave-safe `manifold3d.triangulate` end caps.
- `extrude_pchip_cutter(ctrl_u, ctrl_w, w_floor, span_min, span_max, plane="xz", extrude_axis="y", n_samples=200) -> manifold3d.Manifold` — Shape-preserving PCHIP spline cutter extruded cleanly for any right/left-handed `(plane, extrude_axis)` permutation.
- `warp_mesh_smooth(mesh_or_mf, warp_fn, max_edge_mm=2.4) -> trimesh.Trimesh` — Refines edges via `refine_to_length` and applies a vectorized `warp_batch` deformation with watertight verification.
- `mirror_mesh_clean(mesh_or_path, axis="z", plane_coord=0.0) -> trimesh.Trimesh` — Reflects coordinates, flips triangle winding, fixes normals, and asserts positive volume and watertightness.
