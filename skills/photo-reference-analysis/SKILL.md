---
name: photo-reference-analysis
description: Token-efficient analysis of uploaded reference photos, close-ups, tape-measure/caliper shots, and user-drawn red/yellow/cyan markup screenshots alongside or instead of a 3D scan. Packs many high-res photos into 1 labeled contact sheet, calibrates pixel-to-mm measurements, extracts 2D silhouettes/profiles, locates circled defect callouts with zoomed crops, and builds side-by-side photo-vs-render verification sheets. Use whenever the user uploads photos or marked-up screenshots of a physical part.
---

# Photo Reference & Markup Analysis

Use this skill whenever the user supplies photos of a physical part (phone shots, close-ups, tape-measure/caliper photos, or red-circled markup screenshots) alongside or instead of a 3D scan.

## Token efficiency

- **Never open 5–15 full-resolution phone photos one by one.** First pack them into **one** EXIF-oriented, labeled contact sheet (`photo_sheet`, 640 px tiles) and read only that single PNG. Open an individual full-res photo (or a zoomed crop from `photo_markups`) **only** when measuring fine details like clips, ribs, screw bosses, or embossed text.
- **Run deterministic Python measurements (`photo_measure`, `photo_profile`)** instead of eyeballing pixel ratios.

## CLI & MCP Entry Points

All 5 tools are exposed via the unified CLI (`./bin/meshkit <tool>`), the `meshkit` MCP server (`./bin/meshkit-mcp`), and `scripts/photo_ref.py`:

| Task | Unified CLI / MCP tool | When to use |
| --- | --- | --- |
| Pack many photos into 1 sheet | `photo_sheet` (`photo_ref.py sheet`) | Always first when ≥2 reference photos are uploaded. Auto-applies EXIF orientation and logs focal length / dimensions. |
| Calibrate ruler & measure mm | `photo_measure` (`photo_ref.py measure`) | When a tape measure, ruler, caliper, or known scan dimension appears in the same plane as target features. |
| Extract 2D silhouette & profile | `photo_profile` (`photo_ref.py profile`) | Orthographic side/top/front photos against a contrasting background -> aspect ratio, principal angle, top/bottom profile envelope curves. |
| Find circled defect markups | `photo_markups` (`photo_ref.py markups`) | When the user draws red, yellow, or cyan circles/arrows on a photo or render -> numbered bounding boxes + zoomed crops so no callout is missed. |
| Side-by-side photo vs render | `photo_compare` (`photo_ref.py compare`) | Before handoff or visual judging -> 2-column `(Reference Photo | Model Render)` sheet to check silhouette, bosses, ribs, and proportion fidelity. |

## Quick Commands

```bash
# 1. Pack 6 phone photos into one token-efficient contact sheet
./bin/meshkit photo_sheet img1.jpg img2.jpg img3.jpg img4.jpg --out-png work/photos_sheet.png --cols 2

# 2. Measure features from a tape-measure photo (pixel coords origin = top-left)
./bin/meshkit photo_measure side.jpg --ref-p1 120,400 --ref-p2 620,400 --ref-mm 100 \
  --segments-json '{"overall_len":[85,220,790,220],"slot_w":[310,300,360,300]}' \
  --out-png work/side_measured.png

# 3. Extract 2D profile envelope from a contrasting orthographic photo
./bin/meshkit photo_profile side.jpg --out-png work/side_profile.png --out-json work/side_profile.json

# 4. Detect red/yellow/cyan user markups & write zoomed crops
./bin/meshkit photo_markups user_markup.png --out-png work/markups_indexed.png --crop-dir work/markup_crops
# circled on (a screenshot of) one of our review sheets: each callout also gets its model point, normal and panel
./bin/meshkit photo_markups screenshot.png --sheet-png work/sheet.png

# 5. Pair reference photos with matching model renders for final review
./bin/meshkit photo_compare --photo-paths side.jpg,rear.jpg --render-paths work/side_r.png,work/rear_r.png \
  --labels "Side,Rear" --out-png work/photo_vs_model.png
```

## Physical Part Cross-Check (Photos + Scan)

See `references/photo-calibration-guide.md` for full guidance. Before modeling, cross-check the photo contact sheet against the 3D scan to answer:

1. **Hardware vs. printed-part boundary:** Identify metal brackets, rivets, rubber grommets, bolts, washers, straps, or foam that the 3D scanner fused onto the part. **Exclude non-printed hardware** — model only the mounting hole, boss, or recess it seats into.
2. **Broken / warped / missing regions:** Use photos of intact geometry (or an opposite-side counterpart) to identify cracks, chipped tabs, heat-warped flanges, and missing clips to restore cleanly rather than copying scan damage.
3. **Interior features missing from the scan:** Photogrammetry/LiDAR often misses deep pockets, underside ribs, and snap tabs. Use rear/interior photos + `photo_measure` to dimension hidden ribs, bosses, and channels.
4. **Surface finish vs. scan noise:** Smooth glossy/satin surfaces scan as bumpy triangulation. Confirm from photos whether the true exterior is smooth, textured/grained, or ribbed — then fit clean smooth surfaces instead of printing scanner noise.
