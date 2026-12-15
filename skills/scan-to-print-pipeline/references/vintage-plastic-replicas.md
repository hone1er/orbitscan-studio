# Replica & Reverse-Engineering Playbook

General engineering rules distilled from reverse-engineering scanned physical parts (curved shells, structural brackets/footrests, enclosures, textured panels, and left/right pairs) into production FDM prints and store listings.

## 1. Raw Scan Triage, Multi-Scan Registration & Scale (`scan_triage` -> `scan_clean`)
- **Triage & clean first:** `./bin/meshkit scan_triage raw.obj` checks units (`m -> mm`), floating debris, and floor/table sheets; `./bin/meshkit scan_clean raw.obj --out-path work/scan_clean.stl` strips debris safely (refusing to drop >10% area without explicit override).
- **Multi-scan drops (`s1` + `s2`):** When a part is scanned in multiple poses (e.g. outer face + flipped underside), clean each scan and register `s2` onto `s1` with `./bin/meshkit scan_align_icp` so wall thickness, deep channels, and underside pockets are measured in one frame.
- **Scale accuracy:** Measure `scan_mm` in 3D between the exact two points touched by calipers or tape — never a 2D projected axis distance on an angled surface.
- **Never trust raw scan interiors:** Scanners web over slots, blind holes, and deep ribs. Reconstruct clean constant-thickness shells + explicit ribs/bosses from exterior surfaces and interior photos (`photo_measure`).

## 2. Hardware Exclusion, Damage Repair & Left/Right Pairs
- **Exclude non-printed hardware:** Bolts, rivets, steel straps, metal inserts, rubber grommets, and foam fused into scans are never modeled as solid plastic — model the clean mounting hole, heat-set insert boss, recess, or printed cap.
- **Restore damage:** Straighten warped rims and rebuild cracked/missing ears using intact opposite-side features (`symmetry_audit` / `cad_mirror`) or reference photos.
- **Pairs & asymmetric cutouts:** Before mirroring a Left/Right pair, check photos and notes for side-specific features (e.g. cable bumps, petcock/exhaust cutouts, or asymmetrical logos) so each hand gets its exact geometry.

## 3. Smooth Surfaces, Grain/Emblems & Fit Clearances
- **Smooth B-Rep surfacing (`solidcraft-cad`):** Slice cleaned scans with `mesh.section_stack`, loft smooth curves via `surface.loft` + `surface.fair`, solidify with `surface.thicken`, and add `plastic.boss`, `plastic.lip` (`gap: "0.25 mm"`), `plastic.snap_fit`, `solid.rib`, and `solid.emboss`. Export with `--quality fine` (or `--chord 0.02`) for facet-free outer shells plus editable `.sc` and `.step`. Never approximate curved shells with crude flat plates.
- **Textured panels & bent geometry (`watertight-mesh-cad`):** When adding surface grain or raised emblems to a bent part, bend the base body and hooks/mounts cleanly (or build grain in the bent frame) and keep ≥0.4–0.5 mm spacing between raised emblem strokes/leaves so a 0.4 mm nozzle resolves them without fusing or creating knife-fold slivers.
- **Outward-surface deviation check:** When comparing a solid shell against a single-sided outer scan via `deviation_audit`, evaluate outward-facing surfaces separately from inner offset walls (which sit ~1 wall thickness away from an outer-only scan).
- **FDM clearances:** Use `+0.25 mm` radial slip-fit clearance on mating lips (`qa_mating_fit`, `interference_mm3 == 0.0`) and `>= 0.5 mm` per-side clearance on pass-through openings (`qa_fit`).

## 4. Printability, Supports, Slicing & Store 3D Limits
- **Walls & stiffness:** ≥2.0–2.5 mm walls on covers/housings; ≥3.0 mm + underside ribs and deflection verification on load-bearing parts. Use 45° chamfers and 45° conical blind-bore roofs to eliminate internal supports.
- **Supports & sacrificial fences:** Pick `support.strategy` from `print_log` (never add blanket support blockers). Use `support_fence` on hidden edges of tall/narrow parts so breakaway teeth stabilize the print without scarring cosmetic faces.
- **G-code audit (`bambu_slice` / `gcode_audit`):** Verify `moves_in_exclusion == 0` (H2C exclusion box `X=145..251, Y=310..330`), observed variable layer heights, and `T0` extrusion continuity at fine necks/emblems.
- **Web 3D preview budget (`shop_stage`):** High-poly textured print meshes (>300k triangles) fail lightweight web GLB/USDZ viewers. `finish` automatically builds `<prefix> - preview.stl` (`<= 100,000` triangles via `qa_simplify`), and `shop_stage` stages only that web-safe `preview.stl` alongside `info.txt` and white-background PNGs.
