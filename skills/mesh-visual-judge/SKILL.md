---
name: mesh-visual-judge
description: Multi-view 3D inspection contact sheets, 3-column model-vs-reference comparison overlays, studio product renders, local feature closeups, and isolated VLM judge packets via scripts/render_sheet.py and meshkit.render_judge (supporting headless Blender Workbench MatCap+Cavity and pure-Python raycast backends).
---

# Mesh Visual Judge

**Review sheets:** `./bin/meshkit render_sheet part.3mf --out-png sheet.png --views corners --flat` shows all eight
corners and six sides, flat-shaded. Always use flat shading for engineering review so coarse facet banding or triangulation streaks are never masked by smooth shading. Every sheet (also `render_compare`, `render_studio`, close-ups) is saved with
`sheet.png.camera.json`; a circle the user draws on the sheet, or on a screenshot of it at any zoom or crop, maps to a
model point, normal and panel with `./bin/meshkit photo_markups marked.png --sheet-png sheet.png`.
Shop previews (`render_shop_preview`) are square, 1400 x 1400, on pure white.

Use this skill to render crisp, deterministic visual evidence for any 3D mesh (`.3mf`, `.stl`, `.obj`, `.ply`) and to package that visual evidence + deterministic QA metrics into a structured packet for an **independent VLM visual QA judge**.

Full visual defect criteria, severity definitions, and pass/revise/fail thresholds live in `references/vlm-judge-rubric.md`.

## CLI Quick Reference (`scripts/render_sheet.py`)

Let `RS=.agents/skills/mesh-visual-judge/scripts/render_sheet.py`. The script automatically re-execs `tools/meshkit/.venv/bin/python` when invoked directly.

### 1. Single-Part Inspection Contact Sheet (`sheet`)
Renders `standard7` (`front`, `back`, `top`, `bottom`, `right`, `iso_outer`, `iso_inner` + `SUMMARY` metadata card) or custom views using headless Blender Workbench MatCap + Cavity + EdgeSplit (`--backend auto` / `blender`) or pure-Python raycast (`--backend raycast`):
```bash
$RS sheet work/part.3mf \
  --out work/part_sheet.png \
  --views standard7 \
  --backend auto \
  --crease-deg 35 \
  --json
```

### 2. Three-Column Model vs. Reference/Scan Comparison (`compare`)
Shifts both meshes by the exact same shared bounding-box midpoint (preserving true relative offsets) and renders `Model (blue) | Scan/Ref (green) | Overlay` across every requested view:
```bash
$RS compare work/model.3mf work/scan_aligned.obj \
  --out work/part_compare.png \
  --model-label "Model v2" --ref-label "Aligned Scan" \
  --views standard7 --backend auto --json
```

### 3. Studio Hero + Shop White-Background Preview (`studio` / `render_shop_preview`)
Auto-frames a 3/4 hero shot (`<prefix>_hero.png`) and a 2x2 studio sheet (`<prefix>_views.png`):
```bash
$RS studio work/part.3mf --out-prefix deliverables/part --json
# Pure #FFFFFF white-background Cycles studio product preview (auto-cropped for shop product cards):
./bin/meshkit render_shop_preview work/part.3mf --out-png "deliverables/part - preview.png" --views hero,side
```

**Anti-spinning rule:** If a user mentions a visual defect that isn't clearly localized in their screenshot, immediately render a labeled `sheet` and ask the user to circle it (then run `photo_markups`) instead of spending multiple turns guessing coordinates.

### 4. Local Feature Closeups (`closeup`)
Renders zoomed orthographic closeups framed tightly on named 3D feature bounding boxes (`NAME=xmin,ymin,zmin,xmax,ymax,zmax`):
```bash
$RS closeup work/part.3mf \
  --box "Boss_L=-45,-15,0,-25,15,20" \
  --box "Clip_Tab=-10,40,5,10,55,25" \
  --out work/part_closeups.png \
  --backend raycast --json
```

### 5. Independent VLM Judge Packet (`judge-packet`)
Bundles QA metrics, verified image dimensions/paths, targeted yes/no inspection questions (automatically adding alignment, non-watertight, and deviation hotspot questions when applicable), and the strict isolation protocol + verdict JSON schema:
```bash
$RS judge-packet \
  --part-name "Side Cover Right" \
  --qa-json work/qa_report.json \
  --image sheet=work/part_sheet.png \
  --image compare=work/part_compare.png \
  --image closeup=work/part_closeups.png \
  --user-intent "Watertight replacement cover matching aligned scan within 0.5 mm" \
  --reference-notes "Top crown smoothed over scan hole; mating skirt untouched." \
  --out-json work/judge_packet.json \
  --out-md work/judge_packet.md \
  --json
```

## Critical Rendering Guarantees

- **Raw Z-up CAD preservation:** Headless Blender imports temporary `.obj` files with `bpy.ops.wm.obj_import(filepath=..., forward_axis="Y", up_axis="Z")` so CAD coordinates never suffer Blender's default Y-up 90° rotation.
- **Z-aligned top/bottom camera safety:** Both the Blender camera matrix and pure-Python `_camera_basis()` switch `world_up` to `[0, 1, 0]` when `|dot(forward, [0, 0, 1])| > 0.99`, preventing gimbal singularities on straight top/bottom orthographic views.
- **Graceful backend fallback:** If Blender is missing or fails, `render_blender_views()` falls back cleanly to pure-Python raycasting (`backend_used="raycast_fallback"`) with `fallback_reason` recorded.

## Python Library API (`meshkit.render_judge`)

- `render_raycast_tile(mesh, eye, target, fov_deg=35.0, width=800, height=600, ss=2, color=..., crease_deg=32.0, floor_z=None, ortho_scale=None) -> np.ndarray`
- `render_product_studio(mesh_path, out_prefix, color=..., crease_deg=32.0) -> dict`
- `render_blender_views(mesh_specs, views, out_dir, resolution=(900, 650), crease_deg=35.0, blender_bin=DEFAULT_BLENDER_BIN) -> dict`
- `render_inspection_sheet(mesh_path, out_png, views="standard7", backend="auto", crease_deg=35.0, tile_size=(450, 325), color=..., blender_bin=...) -> dict`
- `render_comparison_sheet(model_path, ref_path, out_png, model_label="Model", ref_label="Scan/Ref", views="standard7", backend="auto", tile_size=(450, 325), model_color=..., ref_color=..., crease_deg=35.0, blender_bin=...) -> dict`
- `render_closeup_sheet(mesh_path, focus_boxes_named, out_png, backend="raycast", tile_size=(520, 400), color=..., crease_deg=35.0, blender_bin=...) -> dict`
- `build_visual_judge_packet(part_name, qa_metrics, image_paths, user_intent="", reference_notes="", out_json=None, out_md=None) -> dict`
