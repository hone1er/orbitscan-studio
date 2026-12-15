# Part Spec (`spec.json`)

One validated JSON file per SKU, beside its build script. Every gate (`qa_preflight`, `qa_fit`, `bambu_slice`), `finish`, `review_packet`, `verify_bundle`, and `shop_stage` reads it. `meshkit.spec.SPEC_FIELDS` defines all allowed keys (unknown keys raise `SpecError` so typos never silently disable checks). Relative paths resolve from `spec.json`'s folder.

Tag every dimension and fit size `measured` (caliper, ruler/photo_measure, user measurement), `estimated` (scan, uncalibrated photo), or `default` (engineering default) with `source`. Any unconfirmed `scale`, critical non-`measured` dimension, or non-`measured` `fit_checks` entry is an open question in `ask_user_before_building` until tagged `measured` or confirmed via `"confirmed_by_user": {"value": 33.0, "said": "user's exact words"}`.

```json
{
  "part_name": "Enclosure side cover",
  "mode": "replica",
  "sources": ["../scans/side_cover_clean.stl", "../photos"],
  "scale": {"status": "confirmed", "feature": "mounting hole spacing", "real_mm": 142.0, "scan_mm": 141.6, "source": "notes.txt / caliper photo"},
  "dimensions": [
    {"name": "overall length", "value_mm": 310.0, "tag": "measured", "source": "user, tape", "critical": true, "extent_axis": "x", "tolerance_mm": 1.5},
    {"name": "mount hole diameter", "value_mm": 6.5, "tag": "measured", "source": "notes.txt"}
  ],
  "min_wall_mm": 2.5,
  "thin_features": [{"name": "vent vanes", "region": [-60, -40, 20, 60, 0, 45], "min_mm": 1.5, "reason": "designed 1.5 mm louver vanes"}],
  "expected_bodies": 1,
  "fit_checks": [
    {"name": "switch boss pass-through", "type": "pass_through", "shape": "box", "size_mm": [33, 9], "center": [120, -35, 30],
     "axis": [0, 0, 1], "width_dir": [1, 0, 0], "length_mm": 40, "clearance_mm": 0.5, "source": "user, caliper", "tag": "measured"},
    {"name": "clears mating frame", "type": "mating", "other": "../scans/frame_section.stl", "min_clearance_mm": 0.25, "source": "scan", "tag": "measured"}
  ],
  "smooth_surfaces": {"max_step_deg": 4, "blocking": false},
  "material": {"part": "PETG", "color": "black"},
  "support": {"strategy": "all_petg", "reason": "print log: all_petg supports give reliable tall-part support and clean release"},
  "slice": {"layer_height_mm": 0.16, "rotate_deg": [120, 2, 40], "nozzle": "both", "placement": "auto", "brim_mm": 5,
            "layer_ranges": [{"min_z": 60, "max_z": 90, "layer_height_mm": 0.08}]},
  "fence": {"regions": [{"name": "bottom rim", "region": [-128, -51, 0.5, 128, 0, 30], "facing": [0, 0, -1]}], "pitch_mm": 10},
  "accepted_warnings": [{"tool": "bambu_slice", "match": "floating cantilever", "reason": "supported by sacrificial fence teeth; verified in sheet"}],
  "deliverables": ["mesh", "light", "step", "renders", "plate", "preview_png", "preview_stl", "product_info"],
  "build": {"command": ["python", "build_cover.py"], "inputs": ["../scans/side_cover_clean.stl"], "output": "out/Enclosure side cover.3mf"},
  "shop": {
    "title": "Enclosure Side Cover",
    "sku": "PC-ENC-SIDE-L",
    "compatibility": "Model X",
    "product_type": "3D Printed Parts",
    "description": "3D printed black PETG replacement side cover.",
    "price_multiplier": 4.0,
    "round_to_usd": 5.0,
    "status": "ACTIVE",
    "inventory": 0
  },
  "notes": "Keep rim straight; both 6.5 mm mounting holes open."
}
```

## Key Field Rules
- **`mode: "new_design"`**: No scan required (`sources` and `scale` omitted), but include at least one `measured` mounting/envelope dimension.
- **Pairs / multi-SKU sets**: Use one parameterized build script (`["python", "build.py", "--side", "left"]`) with one `spec_left.json` (`runs/<part>_left`) and `spec_right.json` (`runs/<part>_right`). Use `expected_bodies > 1` (with `bodies_reason`) only when a single deliverable file intentionally contains multiple separate solids.
- **Exceptions (`thin_features`, `accepted_warnings`, `small_bodies`)**: Require tight bounding regions and explicit engineering reasons; all surface in `review_packet`.
- **`support.strategy`**: Required whenever slicing (`all_petg`, `petg_body_pla_interface`, `all_pla`, `same_as_part`, `none`).
- **`shop`**: Supports `title`, `sku`, `description`, optional `compatibility`, `product_type` (default `"3D Printed Parts"`), `vendor` (default `"OrbitScan Studio"`), `tags`, `filament_usd_per_kg`, fixed `price_usd` override, or `price_multiplier` (default `4.0`) + optional `round_to_usd` (e.g. `5.0`), `status` (`"ACTIVE"` or `"DRAFT"`), `inventory` (default `0`), and `store_folder`.
