---
name: photo-reference-analysis
description: Token-efficient analysis of uploaded reference photos, close-ups, tape-measure/caliper shots, and user-drawn red/yellow/cyan markup screenshots alongside or instead of a 3D scan. Packs many high-res photos into 1 labeled contact sheet, calibrates pixel-to-mm measurements, extracts 2D silhouettes/profiles, locates circled defect callouts with zoomed crops, and builds side-by-side photo-vs-render verification sheets. Use whenever the user uploads photos or marked-up screenshots of a physical part.
---

# Photo Reference & Markup Analysis

Use this skill whenever the user supplies photos of a physical part (phone shots, close-ups, tape-measure/caliper photos, or red-circled markup screenshots) alongside or instead of a 3D scan.

## Photo-First Trust Hierarchy & Key-View Strategy

- **Photos are the primary truth for design intent:** Use photos — NOT noisy photogrammetry — to decide **surface class** (flat planar vs. ruled vs. compound-curved), **crease sharpness**, **topology**, and **small features** (twin-bar bridges, ribs, bosses, clips, slots, embossed text). The 3D scan provides **1:1 mm metric truth** for global dimensions, 3D hole centers, and axes; **never chase `< 1 mm` scan deviation** in dark, glossy, deep concave interior, or putty/fixture-contaminated zones (`./bin/meshkit scan_confidence`).
- **Triage with `photo_sheet`, inspect & gate with 4–6 full-res key views (`work/key_photos/`):**
  - Pack large photo batches (5–15+ images) into **one** EXIF-oriented, labeled contact sheet (`photo_sheet`, 640 px tiles) for fast initial triage.
  - Select **4–6 sharp full-resolution orthogonal and 3/4 key views** (front, rear/interior, left/right side, top, and 3/4 oblique) into **`work/key_photos/`** so surface class, creases, twin-bar bridges, ribs, and bosses are always verified at full resolution — never from contact-sheet thumbnails alone.
- **Run deterministic Python measurements (`photo_measure`, `photo_profile`) and calibrated reprojection (`photo_reproject`)** instead of eyeballing pixel ratios.

## CLI & MCP Entry Points

All 6 tools are exposed via the unified CLI (`./bin/meshkit <tool>`), the `meshkit` MCP server (`./bin/meshkit-mcp`), and `scripts/photo_ref.py`:

| Task | Unified CLI / MCP tool | When to use |
| --- | --- | --- |
| Pack many photos into 1 sheet | `photo_sheet` (`photo_ref.py sheet`) | Initial triage when ≥2 reference photos are uploaded. Auto-applies EXIF orientation and logs focal length / dimensions. |
| Calibrated CAD-over-photo overlay | `photo_reproject` | **Primary visual gate** for both builder iteration and independent review: projects CAD silhouette + `>28°` crease wireframe onto calibrated `work/key_photos/` and scores **2D silhouette IoU** and **contour px error**. |
| Calibrate ruler & measure mm | `photo_measure` (`photo_ref.py measure`) | When a tape measure, ruler, caliper, or known scan dimension appears in the same plane as target features. |
| Extract 2D silhouette & profile | `photo_profile` (`photo_ref.py profile`) | Orthographic side/top/front photos against a contrasting background -> aspect ratio, principal angle, top/bottom profile envelope curves. |
| Find circled defect markups | `photo_markups` (`photo_ref.py markups`) | When the user draws red, yellow, or cyan circles/arrows on a photo or render -> numbered bounding boxes + zoomed crops so no callout is missed. |
| Side-by-side photo vs render | `photo_compare` (`photo_ref.py compare`) | Companion 2-column `(Reference Photo | Model Render)` sheet alongside `photo_reproject` for review and handoff. |

## Quick Commands

```bash
# 1. Pack phone photos into one contact sheet for triage, and stage 4-6 full-res views in work/key_photos/
./bin/meshkit photo_sheet img1.jpg img2.jpg img3.jpg img4.jpg --out-png work/photos_sheet.png --cols 2

# 2. Primary visual gate: project CAD silhouette + >28 deg crease wireframe onto calibrated key photos (2D silhouette IoU + contour px error)
./bin/meshkit photo_reproject out/part.3mf work/key_photos/front.jpg --out-png work/reproject_front.png

# 3. Measure features from a tape-measure photo (pixel coords origin = top-left)
./bin/meshkit photo_measure side.jpg --ref-p1 120,400 --ref-p2 620,400 --ref-mm 100 \
  --segments-json '{"overall_len":[85,220,790,220],"slot_w":[310,300,360,300]}' \
  --out-png work/side_measured.png

# 4. Extract 2D profile envelope from a contrasting orthographic photo
./bin/meshkit photo_profile side.jpg --out-png work/side_profile.png --out-json work/side_profile.json

# 5. Detect red/yellow/cyan user markups & write zoomed crops
./bin/meshkit photo_markups user_markup.png --out-png work/markups_indexed.png --crop-dir work/markup_crops
# circled on (a screenshot of) one of our review sheets: each callout also gets its model point, normal and panel
./bin/meshkit photo_markups screenshot.png --sheet-png work/sheet.png

# 6. Pair reference photos with matching model renders alongside photo_reproject
./bin/meshkit photo_compare --photo-paths work/key_photos/side.jpg,work/key_photos/rear.jpg \
  --render-paths work/side_r.png,work/rear_r.png --labels "Side,Rear" --out-png work/photo_vs_model.png
```

## Physical Part Cross-Check (Photos + Scan)

See `references/photo-calibration-guide.md` for full guidance. Before modeling, cross-check the photo contact sheet against the 3D scan to answer:

1. **Hardware vs. printed-part boundary:** Identify metal brackets, rivets, rubber grommets, bolts, washers, straps, or foam that the 3D scanner fused onto the part. **Exclude non-printed hardware** — model only the mounting hole, boss, or recess it seats into.
2. **Broken / warped / missing regions:** Use photos of intact geometry (or an opposite-side counterpart) to identify cracks, chipped tabs, heat-warped flanges, and missing clips to restore cleanly rather than copying scan damage.
3. **Interior features missing from the scan:** Photogrammetry/LiDAR often misses deep pockets, underside ribs, and snap tabs. Use rear/interior photos + `photo_measure` to dimension hidden ribs, bosses, and channels.
4. **Surface finish vs. scan noise:** Smooth glossy/satin surfaces scan as bumpy triangulation. Confirm from photos whether the true exterior is smooth, textured/grained, or ribbed — then fit clean smooth surfaces instead of printing scanner noise.
