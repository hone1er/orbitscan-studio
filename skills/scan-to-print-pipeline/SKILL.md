---
name: scan-to-print-pipeline
description: Master end-to-end orchestrator for turning raw 3D scans, reference photos/markups, sketches, or notes into verified, watertight, FDM-printable parts, editable CAD, and verified print/storefront deliverable bundles for any scanned part. Enforces 1-call workspace prep, low-touch intake, a validated part spec, the one-command `finish` runner, independent review, bundle verification, store staging (`shop_stage`), and handoff.
---

# Scan-to-Print-to-Store Pipeline

References: intake `references/intake-interview-checklist.md`, spec schema `references/part-spec.md`, replica & engineering rules `references/vintage-plastic-replicas.md`, stage gates `references/pipeline-stages.md`.

All tools: `./bin/meshkit list` (61 `meshkit` tools; identical in `meshkit` MCP). Gate tools taking `--run-dir` record their own SHA-256 file evidence and verdict in the ledger; typed claims cannot override tool results.

## Photo-First Trust Hierarchy (Non-Negotiable)
- **Photos = primary truth** for **surface class** (flat planar vs. ruled vs. curved), **crease sharpness**, **topology**, and **small features** (twin-bar bridges, ribs, bosses, clips, slots). Keep `work/photos_sheet.png` for initial triage, and save **4–6 full-res orthogonal & 3/4 key views** in `work/key_photos/` for detail inspection and calibrated reprojection.
- **Scan mesh = 1:1 mm metric truth** for **global dimensions**, **3D hole centers**, and **axes**.
- **Confidence-gated deviation:** Run `./bin/meshkit scan_confidence` and **NEVER chase `< 1 mm` scan deviation** in dark, glossy, deep concave interior, occluded, or putty/fixture-contaminated zones.
- **Active Vision close-ups (encouraged when armed):** Use `capture_active_closeup` (`purpose="cad_inspect"`, optical zoom, and `torch: true` for dark cavities) plus `overlay_cad_on_closeup` proactively for tough-to-see shapes, holes, mounts, cavities, undercuts, and dark/low-confidence zones.

## Runbook
1. **Prep, primitive decomposition & confidence masking first (zero modeling):**
   - Uploaded/inbox part folder: `./bin/meshkit inbox_prepare <part_dir>` (sorts scans + `.mtl`/textures, converts standalone `.usdz`, deduplicates `.heic`/`.jpg` photos, parses `notes.txt`, runs `scan_triage`, writes `work/photos_sheet.png`, and stages full-res key views in `work/key_photos/`) + `./bin/meshkit print_log`.
   - Ad-hoc files: `./bin/meshkit scan_triage <scan>`, `./bin/meshkit photo_sheet <photos...> --out-png work/photos_sheet.png` (+ copy 4–6 full-res orthogonal/3/4 views to `work/key_photos/`), `./bin/meshkit print_log`.
   - Multiple scans (e.g. top + underside): clean each with `scan_clean` and register onto one shared frame with `scan_align_icp`.
   - **Decompose & mask BEFORE slicing:** Run `./bin/meshkit scan_primitives <scan>` (RANSAC planes, cylinders, cones, symmetry plane, sharp normal-discontinuity ridges & intersections) and `./bin/meshkit scan_confidence <scan>` (platter contact, colored putty/fixture blobs, occluded dark concave interiors) BEFORE placing targeted `cross_sections` (no mandatory 5–10 mm dense slicing across prismatic parts).
2. **Low-touch intake & `spec.json` (`references/part-spec.md`):**
   - Confirm `scale.status = "confirmed"` from **any** physical measurement in `notes.txt`, a caliper/ruler/tape photo (`photo_measure`), or known standard hardware (measure `scan_mm` in 3D between contact points, never a 2D axis projection). When calibrated solely from an ArUco mat without physical caliper verification, record `scale.status = "aruco_only"` (non-blocking in `open_questions` / `verify_bundle`, while honestly distinguishing ArUco scale from caliper-confirmed scale).
   - For `"you decide"` or blank non-critical fields, pick safe defaults and record them — **do not ask**.
   - Initialize: `./bin/meshkit ledger_init runs/<part> --part-name "<part>" --source-files <scan> --spec-path spec.json --builder <you>` (use `prefix` in `spec.json`, never `output_prefix`; if `run/ledger.jsonl` is already pre-initialized, do not re-run `ledger_init` unless modifying `spec.json` with `--update`).
   - If `ask_user_before_building` is empty, proceed straight through to finished deliverables without pausing. Otherwise ask **one** short numbered list (defaults in brackets). For Left/Right pairs sold as separate SKUs, use one parameterized build script (`--side left|right`) and one `spec_<side>.json` + `runs/<part>_<side>` per SKU.
3. **Build (primitive & hybrid B-Rep default) & close design intent via `photo_reproject`:**
   - Default to **feature-based primitive & SolidCraft v0.59.0 hybrid B-Rep** (parametric primitives + 2–3 station ruled/filleted lofts + Boolean plane cuts + `0.4–0.8 mm` molded edge-break fillets + native `solid.shell` + primitive collars/ears/bosses; `40k–80k` tri chord target), reserving `mesh.section_stack` → `surface.loft` strictly for organic freeform zones without planar facets.
   - Write a deterministic build script producing `<prefix>.3mf` (plus `.sc`/`.step` when using SolidCraft — always pass `--run-dir runs/<part>` on `./bin/meshkit sc_run`, `qa_preflight`, `step_export`, and `render_sheet` so `verify_bundle` traces provenance cleanly). Wrap heavy custom scripts in `tools/meshkit/scripts/rss_watchdog.py --limit-gb 8 --exclusive -- ...`.
   - **Primary Visual Gate before `finish`:** Run **`./bin/meshkit photo_reproject`** (CAD silhouette + `>28°` crease wireframe over calibrated `work/key_photos/` + 2D silhouette IoU & contour px error) alongside confidence-masked `deviation_audit` and `render_compare`/`photo_compare`, excluding non-part hardware and restoring broken features.
   - **Streamlined compliance:** Defer full multi-agent ledger/review rounds until `photo_reproject` + the primitive feature checklist visually close!
4. **Finish (fast final gate — 1 command per SKU):**
   `./bin/meshkit finish runs/<part> --spec-path spec.json --builder <you> --ops "what changed"` builds, gates (`qa_preflight`, `qa_fit`), fences (`support_fence`), simplifies (`_light` + `<=100k`-tri `preview.stl` / `<prefix> - preview.stl` for `verify_bundle`), exports STEP, slices (`bambu_slice` + `--bare` weight slice), renders sheets/studio/white-bg shop previews, generates `product info.txt` + `cost.json`, and logs the iteration. Stops at the first blocker; skips unchanged steps by hash.
5. **Iterate cleanly:** If `escalate_fresh_rebuild` triggers (`stacked_depth >= 3` or `consecutive_qa_failures >= 2`), stop patching derived meshes and rebuild from clean sources.
6. **Independent review (after design closure — photo-intent first):**
   Run `./bin/meshkit review_packet runs/<part> <out_dir> --out-json runs/<part>/review.json --out-md runs/<part>/review.md` **only after** `photo_reproject` + primitive feature checklist visually close, then delegate to a **fresh** reviewer (never a builder of this run). **Reviewer MCP access:** explicitly tell the fresh reviewer it IS allowed to use OrbitScan MCP (`./bin/orbitscan-mcp` / `orbitscan-mesh` and `./bin/meshkit` / `orbitscan-meshkit`) for read-only verification and, when Active Vision is armed (`active_vision_status`), `capture_active_closeup` (`purpose="cad_inspect"` ONLY) + `overlay_cad_on_closeup` — and encouraged to capture high-detail zoomed/torch close-ups when verifying tough-to-see shapes, holes, mounts, pockets, or suspected discrepancies (save review overlays under `work/review_*.png`; never call `execute_nbv_infill`, `submit_cad_result`, or `claim_cad_job`, and never edit deliverables or `spec.json`). **Reviewer priority:** judge **design-intent match against calibrated photos (`photo_reproject` + `work/key_photos/`) first** (surface class, crease sharpness, feature topology) before checking watertightness and confidence-masked scan deviation, then record `./bin/meshkit review_record runs/<part>/review.json --reviewer <name> --verdict pass|changes --findings-json '[...]'`. Any later file or spec edit voids the review. After 3 rounds without `pass`, report to the user.
7. **Bundle gate, store staging & handoff:**
   - `./bin/meshkit verify_bundle <out_dir> --run-dir runs/<part>` must pass.
   - When a product/storefront bundle is requested (`product_info` deliverable), stage via `./bin/meshkit shop_stage <out_dir> --run-dir runs/<part>` (copies `info.txt`, white-bg previews, and web-safe `preview.stl`) or hand off to an OrbitScan Storefront Extension.
   - Always write `./bin/meshkit handoff runs/<part> --out-md runs/<part>/handoff.md` before ending a turn or hitting a usage limit.
8. **Post-print learning:** Log physical print outcomes with `print_log_add --part ... --result worked|partly|failed --what-happened ... --plate-path ...`.

## High-Leverage Engineering Rules
- **Pose & overhangs:** Choose print roll by downward-facing area (`< 25°` from straight down) per surface class (cosmetic outer face vs. side walls vs. hidden interior), not total area alone. Grooves and raised lettering attract tree-support tips.
- **Support truth:** Distinguish support landings on the part from branches passing beside at XY clearance; never claim "support-free" from interface filament counts alone.
- **Large parts (> 300 mm):** Dual-nozzle shared width on Bambu H2C is 300 mm; longer parts print on edge diagonally using the left nozzle alone (325 × 320 mm): `slice.nozzle: "left"`, `slice.placement: "diagonal"`.
- **Variable layer heights:** Bambu CLI ignores `layer_heights_profile.txt`; set `slice.layer_ranges` (writes `layer_config_ranges.xml`) and confirm Z steps via `gcode_audit`.
- **Load-bearing parts:** Verify wall/rib stiffness (≥3.0 mm walls or ribs) before finalizing structural brackets, racks, or footpegs.
- **Test coupons:** Propose `qa_coupon` only when a critical mating fit is `< 0.3 mm` clearance, rests on an unverified estimate, or uses an unprinted material/support pairing.

## NAS Inbox Protocol (`tools/inbox/`)
1. Run `./bin/meshkit inbox_prepare <part_dir>` first. Read `<part_dir>/inbox.json` for `<nas_folder>` and `workflow_thread_*`.
2. Record every filled-in `notes.txt` answer (`measured` or `confirmed_by_user`). Decide all `"you decide"` and blank non-critical items yourself.
3. **Zero open questions → finish autonomously:** Run the complete chain through `verify_bundle`, `shop_stage` (if `shop listing` is `yes`/`draft`), copy deliverables to `<nas_folder>/out/`, and update `<nas_folder>/pipeline.json` (`status: "handoff"`, preserving `workflow_thread_*`).
4. **Open critical questions → ask once & build draft:** Post one numbered list with defaults in brackets (send a push notification if available), set `pipeline.json` `status: "need_help"`, and immediately build a parameterized draft + renders + `qa_preflight` (`--limit-gb 8 --exclusive` on `rss_watchdog.py`) so the user's reply only updates parameters.
