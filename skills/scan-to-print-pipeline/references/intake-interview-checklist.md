# Low-Touch Intake Checklist

Run prep/triage first, adopt safe engineering defaults for everything non-critical or marked `"you decide"`, and ask **zero questions** when scale and functional intent are already clear from the scan, photos, and notes. When something critical is genuinely unresolvable, ask **one** concise numbered list with defaults in brackets, record the answers in `spec.json`, and never reopen settled items.

```bash
./bin/meshkit inbox_prepare <part_dir>                     # if uploaded/inbox folder (sorts scans/photos, parses notes, triages, builds sheet)
./bin/meshkit scan_triage <raw_scan>                       # units, debris, floor; 1 component expected after cleanup
./bin/meshkit photo_sheet <photos...> --out-png work/photos_sheet.png
./bin/meshkit print_log                                    # proven material & support rules from real prints
```

## What Can Be Settled Without Asking
- **Scale (`scale.status: "confirmed"`):** Any user-supplied dimension in `notes.txt`, a caliper/tape/ruler photo (`photo_measure`), or known standard mating hardware (e.g. M6/M8 hole spacing matching scan features). Measure `scan_mm` in 3D between the exact contact points (never a 2D projection on a tilted face). Only ask for 1 real measurement when **no** measurement, ruler photo, or standard reference exists anywhere.
- **Wall thickness:** Default `2.5 mm` for enclosures/covers (`3.0 mm` + ribs for load-bearing parts) when unspecified.
- **Supports & slice:** Choose `support.strategy` from `print_log` (e.g. `all_petg` for tall PETG parts, `none` for flat self-supporting parts; never add blanket support blockers). Use `support_fence` on hidden rims of tall/thin parts.
- **Pricing & store status:** Default `4.0x` print cost (`round_to_usd` if requested, or `price_usd` if fixed), `status: "ACTIVE"` with `inventory: 0` (or `"DRAFT"` when `shop listing: draft`), generic `product_type` matching the part category (default `"3D Printed Parts"`).

## Only Ask What Remains Unresolvable
### Replica (from scan and/or physical part photos)
1. **Scale** — *only* if no measurement, caliper/ruler photo, or standard hardware size exists. [default: build parameterized at scan scale]
2. **Ambiguous hardware / holes** — non-printed hardware fused into the scan (bolts, straps, grommets, brackets) whose mating hole/boss/cap treatment isn't clear from photos or notes.
3. **Missing / broken geometry** — broken mounts, snapped tabs, or left-vs-right pair differences not visible on an intact opposite side or reference photo.
4. **Unmeasured tight mating/pass-through clearances** — anything passing through or seating tightly against the part whose size cannot be read from the scan or photos (`fit_checks`).

### New design (no scan)
1. **Mounting & mating dimensions** — hole spacing, shaft/tube diameters, lip sizes, and clearances.
2. **Loads & environment** — load magnitude/direction (stiffness requirements) and heat/UV/flex material needs.
3. **Envelope & look** — bounding space constraints and any sketch/reference images (`sketch-to-cad`).

## Localizing an Ambiguous Visual Defect
Never guess 3D coordinates across turns. Render `./bin/meshkit render_sheet <part.3mf> --out-png work/sheet.png --views corners --flat`, ask the user to circle the spot, and run `./bin/meshkit photo_markups <marked.png> --sheet-png work/sheet.png` to map each circle to an exact 3D point, normal, and view panel.
