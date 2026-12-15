# Photo Calibration & Vintage Plastic Reference Guide

## 1. Minimizing Perspective Error in `photo_measure`
- **Coplanar rule:** The calibration reference (`ref_p1 -> ref_p2`) and every measured feature must lie in approximately the **same plane** parallel to the camera sensor. A feature 40 mm closer to a phone lens (26 mm eq.) photographed from 400 mm away will read **~10% too large**.
- **Check EXIF focal length** reported by `photo_sheet`:
  - `>= 50 mm` (35 mm equiv., telephoto / 2x–3x phone lens): low perspective error (~1–2%). Good for silhouette extraction (`photo_profile`) and measurements.
  - `24–28 mm` (main phone wide lens): moderate foreshortening near edges; trust center-of-frame ratios or cross-check against the 3D scan (`scan_triage`).
  - `13–16 mm` (ultra-wide): heavy barrel distortion — use for qualitative feature presence only, not precision dimensions.
- **Cross-validate against the 3D scan:** When both a scan and photos exist, take **overall envelope and compound curvature** from the scan (which has 3D geometry without perspective foreshortening), and use photos to resolve **sharp edges, hardware vs. plastic boundaries, hole locations, text/ribs, and broken tabs**.

## 2. Separating Non-Plastic Hardware from the Molded Part
Old motorcycle, automotive, and appliance plastic parts are frequently scanned still attached to:
- Rubber vibration grommets, weatherstripping, or straps
- Steel mounting brackets, speed clips, washers, bolts, or pop rivets
- Foam gaskets or adhesive pads

In a raw 3D scan, these fuse into the triangle mesh as indistinguishable lumps. Always inspect the `photo_sheet` first and list explicitly:
- **Keep & model as plastic:** main shell, stiffening ribs, alignment pins, screw bosses, mounting flanges, snap tabs.
- **Exclude from solid (model mating clearance instead):** bolts/screws -> clearance hole + heat-set insert or counterbore; rubber grommet -> nominal sheet hole diameter + lip clearance; metal strap/clip -> recessed slot or boss pad.

## 3. Reading User-Marked-Up Screenshots (`photo_markups`)
When the user circles defects on a photo or render:
1. Run `photo_markups <img.png> --out-png work/markups.png --crop-dir work/crops`.
2. Inspect `work/markups.png` once to map each `#callout_id` to its location on the part.
3. Read individual zoomed crops (`callout_01_*.png`, ...) only for callouts that are small or ambiguous.
4. Address **every numbered callout** explicitly in your geometry edit plan and verify each one in the final `photo_compare` or `render_compare` sheet.

## 4. Token-Budget Discipline for Visual Inspection
- 1 contact sheet (`photo_sheet`, 2x3 grid at 640 px tiles) costs roughly the same tokens as **1** full-res photo instead of **6**.
- Pass `--out-json` to `photo_profile` so raw 60-bin curve arrays stay on disk (readable by your Python build script) rather than printing 250 numbers into chat context.
