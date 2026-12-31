# Changelog

All notable changes to **OrbitScan Studio** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- **Color screen for the rig.** The rig can use the screen of a Creality Ender 3 V2 printer. It shows how the scan is going. Turning its knob moves a highlight, and pressing it selects what is highlighted: start or stop a scan, show the Wi-Fi details, or open a menu to set the number of photos, move the table and the arm, and change settings. The screens live in their own repository, [orbitscan-screens](https://github.com/hone1er/orbitscan-screens), so that more of them can be added. See [Optional Color Screen with a Knob](docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md#optional-color-screen-with-a-knob).
- **Pair a phone at the rig.** **Pair phone** in the menu of the color screen shows a QR code that opens Studio on the phone. The owner of Studio has to allow this once. [SECURITY.md](SECURITY.md) says how it works and who can get in this way.

### Changed
- **Displays on the rig hide the Wi-Fi name and the address.** On a `1602A`, press the button twice to see the address. You can turn this off in Studio, in the rig card.

### Fixed
- **The rig no longer drops off the network.** After a while some rigs stopped answering although their Wi-Fi was still connected.
- **Holding the button stops everything where it is.** The arm used to drive back to 20° afterwards.
- **A press right after the rig has restarted counts.** Studio could ignore it for up to two minutes.
- **The XL arm never looks further than 60° for its home switch.** Being told to go home a second time on the way used to start that limit again.

---

## [0.3.0] - 2026-12-29 — AI-First Active Vision, Agentic 4-Stage Studio UX & Hardened CAD Pipeline

> **Hardware Status:** **AutoRig XL (450 mm motorized dual-stepper build, minus the optional 4-LED photometric stereo ring)** has now been **physically built and bench-tested** as an early prototype (v2 stability/keyway/direct-drive refinements in progress). **AutoRig Compact (202 mm)** and the optional **4-LED photometric stereo ring** remain **CAD & simulation-verified, not yet physically bench-tested**. See [`docs/BENCH_COMMISSIONING.md`](docs/BENCH_COMMISSIONING.md), [`docs/PHOTOMETRIC_4LED_GUIDE.md`](docs/PHOTOMETRIC_4LED_GUIDE.md), and [`firmware/esp32_orbitscan_rig/OTA_FLASHING.md`](firmware/esp32_orbitscan_rig/OTA_FLASHING.md) before applying motor power or flashing OTA.

### Added (AI-First Active Vision, Zero-Touch Autopilot & Hardened CAD Pipeline)
- **Active Vision MCP & Closed-Loop Rig Control (20 OrbitScan MCP Tools + 61-tool `meshkit`):** Opt-in, fail-closed AI rig control (`ORBITSCAN_ALLOW_AI_RIG_CONTROL`, per-session Arm button, homed `15°–65°` arm clamp, automatic optics reset, `/stop` e-stop, loopback-only MCP) with split `cad_inspect` and `mesh_nbv` shot budgets so NBV sweeps never consume CAD close-up quota, flexible `0..100` shot allowance updates anytime, atomic `.heic` → sibling `.jpg` conversion (via `pillow_heif` or `process_launcher.run_cmd` `/usr/bin/sips`), and solved `camera_pose` (`K`, `R`, `t`, `T_world_to_cam`, `zoom_factor`) returned with every close-up.
- **Zero-Touch Autopilot & Independent MCP Reviewer Access:** Single-button pipeline (`GPIO 27` or UI Start) chaining scan → Blur-BG reconstruction → ArUco true-mm calibration → NBV gap infill → cleanup → AI parametric CAD → fresh independent reviewer agent (explicitly authorized to use `./bin/orbitscan-mcp` & `./bin/meshkit`, including read-only checks and `purpose="cad_inspect"` close-ups when armed) → final notification.
- **New Geometry, Part-Frame & Photo-Grid Tools (`IW-4`):** Added `scan_part_frame` (confidence-masked upright `+Z` & `X=0` bilateral symmetry solver), `scan_remove_plane` (arbitrary-orientation extremal plane artifact detector/trimmer with >10% area drop guard), `project_3d_grid` (labeled millimeter coordinate grid & named 3D probe overlay), `triangulate_photo_feature` (multi-view DLT + LM 3D triangulation), and zero-dependency `35°` crease-split normals in `viewport3d.js` (`<= 120_000` faces, `liveMeshLayer` untouched) + gentler preview decimation (`agg=4.5`) and `X-OrbitScan-Crease-Ready: 1`.
- **Confidence-Masked, False-Floor & Scale-Aware Deviation + Print Stability (`IW-2`):** Upgraded `compare_cad_to_scan` and `surface_deviation_audit` with `confidence_json_path` / `exclude_boxes` / `outer_skin_only`, automatic false-floor detection on watertight capped scans (preserving `raw_unmasked_metrics`), signed per-region summaries & top-5 proud/recessed hotspots, scale-aware bbox-normalized tolerances (`<= 200 mm` unchanged, `> 200 mm` scaled up to `2.0x`), and 6-orientation stability-ranked `qa_printability`.
- **Photo Reprojection, Bundle, Spec, Ledger & Prompt Upgrades (`IW-1`, `IW-3`):** Added `resolve_canonical_transform_matrix` (`scan_raw_to_canonical_4x4` + automatic inversion of `canonical_to_scan_raw_4x4`), `.heic` → `recon_input/*.jpg` fallback & `analysis.pose`, auto-discovered platter-mask rejection + independent border-chroma OpenCV GrabCut fallback, clean skipped-pass `qa_fit` on empty `fit_checks`, `preview.stl` bundle support + auto-populated review sheets, non-blocking `scale.status = "aruco_only"`, `parametric_rebuild` ledger threshold, privacy-gated auto-staged `work/reproject_photos.json` & `work/reproject_tf.json`, Pre-Staged Workspace Manifest, inline SolidCraft v0.59.0 crib sheet, and stale skill path cleanup.
- **AI-First `README.md` Redesign:** Emphasized OrbitScan's AI-first Active Vision & autonomous rig control approach, with animated SVG workflow simulations, 20-tool OrbitScan MCP & 61-tool `meshkit` tables, and standalone manual workflow coverage.

### Added (Cohesive 4-Stage Agentic Studio UX)
- **Cohesive 4-Stage Agentic Studio Workspace:** Consolidated setup, capture, CAD rebuild, review, and extensions into **4 clean stages** (`1. Scan & Mesh`, `2. AI → CAD`, `3. Review & Print`, `4. Extensions`) around a persistent orbitable 3D viewport, with **Studio controls strictly separated from a dedicated right-docked `Agent Chat`** panel (bounded scroll, `↓ Jump to latest`, collapsible tool-step summaries, visual artifact thumbnails, synced 3D pin chips, and routed composer).
- **Unified Pre-Flight & Zero Duplicate Settings:** Removed duplicate controls across stages and moved iPhone QR/USB-C/Wi-Fi pairing & ESP32 rig panels out of the Scan sidebar into a clean, non-overlapping **`Rig & Defaults` slide-over drawer** (`Hardware & Rig` tab). Added **Pre-Flight Scan Quality** (motorized 36/72/96-shot & manual-arm 12/18/24-shot recipes) and **Pre-Flight Agent Notes** persisted with the project and automatically forwarded to the agent + surfaced in Agent Chat when scan/mesh/CAD runs start.
- **Upgraded 3D Viewport, Live PIP Swap & Calibration Reticle:** Instant WebGL scene/buffer clear on new project creation across Scan & CAD viewports (with stale-fetch & cross-session CAD job guards), **`⤢ Maximize` / `⤡ Restore`** viewport toggle (`Esc` restores) with live Three.js resize, **`⇄ Swap View`** between **Phone Live View PIP** and **Main 3D Viewport** (remote Torch, `1×`/`1.5×`/`2×` zoom, Focus Platter, AE/AF lock, Capture), and **Live Phone Camera Preview + Platter Centering Reticle** inside `Calibrate Rig (30s)` (Steps 1 & 2).
- **Lifted 3D Surface Pins & Visual Review:** Exact 3D surface anchor dot + thin SVG leader line + lifted numbered pin badge + side-offset inline note popover (suppresses browser password autofill), single-pin delete & `Clear All` with Undo; plus 3-card `Review & Print` dock (clickable per-face deviation bars, 2-pt caliper, Independent Reviewer gate, one-click Bambu Studio / STEP / 3MF / STL export).
- **Stopped-Scan Recovery & Flexible AI Shot Budget:** Inline **Continue Scan** / **Discard Current Scan** recovery card when a scan stops (`POST /api/sessions/{id}/auto-scan/{resume,discard}` preserving all hardware safety interlocks), flexible `− [0..100] +` AI Shot Budget control (`POST /api/sessions/{id}/active-vision/budget` supporting exact `max_shots`, signed `delta_shots`, and `add_shots`), searchable **`Projects (N)`** slide-over library, full 12+ AI provider / unfiltered model / 6 CAD adapter parity, and `cad_cards.js` anti-flicker rendering during status polls.

### Added (HyperMesh Waves 1–3 & Quality Recovery)
- **Swift/Metal Engine Auto-Rebuild & Packaging (`tools/swift_engine_build.py`):** Deterministic SHA-256 tree hashing across `Package.swift` + all `Sources/**/*.{swift,metal,h,c,cpp}`, atomic `orbitscan-engine.build.json` sidecar + ABI v2 runtime verification (`verify_engine_binary`), CLT-safe `.metal` shader embedding with optional `xcrun metal` syntax pre-validation, LaunchAgent wrapper (`tools/service/launch_studio.sh`), `hypermesh-apple` optional extra in `pyproject.toml`, and path-filtered `macos-15` Swift + `g++` `esp32-native-tests` CI jobs.
- **Metal TSDF, Guided Polish & Pose/Metrology Pipeline:** Added Apple Silicon Metal TSDF/surface polish kernels (verified on synthetic CAD fixtures), streaming reconstruction pipeline, pose-prior/metrology tooling, global 30-second rig calibration wizard (`rig_cal_wizard.js`) with E-stop/busy interlocks, and `Auto` / `HyperMesh` reconstruction engine selection.
- **Quality Recovery & Real-Scan QA (`tools/hypermesh_benchmark/`):** Added smooth-part frame rescue (`audit_real_scan_session_retention`), EXIF orientation preservation, automatic `3024 px` dense-scan resolution cap on 16 GB hosts, named hardware gate profiles (`rackmac_m1_pro_16gb`: `4608/5632 MiB`, `m4_pro_24gb`: `6656/8192 MiB`), and strictly read-only `--qa` / `--qa-session` post-deploy checks + ABI v2/Metal/Vision smoke gates in `tools/service/deploy_rackmac.sh`.
- **Hardware & Capture Documentation:** Added [`docs/PHOTOMETRIC_4LED_GUIDE.md`](docs/PHOTOMETRIC_4LED_GUIDE.md) (`GPIO 16/17/19/21` NPN/MOSFET wiring, `popcount <= 1` brownout safety, oblique mounting — WIP/untested) and [`docs/CALIBRATION_AND_CAPTURE_GUIDE.md`](docs/CALIBRATION_AND_CAPTURE_GUIDE.md) (dual-color plates, 30 s calibration, `standard_rear_1x` / `front_truedepth_ir` / `two_pass_lidar_macro` / `photometric_4led` mode selection, and 16 GB RackMac guidelines).

### Added (Phase 2 — `v0.3.0-rc`)
- **Offline Vendored `three.js` & Strict CSP:** Bundled `three.js` locally under `frontend/assets/vendor/` with an importmap and enforced a strict zero-`'unsafe-inline'` `script-src` Content-Security-Policy on Studio pages.
- **Zero-Build Frontend ES Modules & Node ESM Tests:** Split `frontend/index.html` from 17,921 lines down to 4,122 lines across native ES modules under `frontend/assets/`, backed by zero-dependency `node --test tests/frontend_esm/*.test.mjs` suites in CI.
- **Modular `backend/cad_agent/` Package & Structured Schemas:** Refactored `backend/cad_agent.py` into an 8-module package (`backend/cad_agent/`) with typed `schemas.py` models, SolidCraft-first B-Rep reconstruction with DFAM gate checks, structured `job.ui_state` + 10-category `failure_guidance`, cost/token telemetry, usage-limit pause with cross-model `/resume`, and opt-in guarded auto-fallback.
- **Unified Process Launcher, Durable Heavy-Job Queue & Live WS Push:** Replaced 33 bare subprocess spawns with `backend/process_launcher.py`, added a durable heavy-job queue, and pushed live `cad_job_updated` WebSocket events.
- **Declarative Auth Matrix & Hardened Sandboxing:** Added `backend/auth_matrix.py` (122+ explicitly classified `/api/*` routes failing closed to `master`), default-OFF per-device `allow_cad_exec` capability (`PATCH /api/pairing/devices/{device_id}/capabilities`), hardened outbound `backend/http_client.py` (SSRF/CGNAT blocking, no redirects, Gemini pinning), and isolated `backend/cad_sandbox.py`.
- **ESP32 Modular Firmware & Signed ECDSA P-256 LAN OTA:** Split `firmware/esp32_orbitscan_rig/src/main.cpp` from 2,492 lines down to 108 lines, switched to `min_spiffs.csv` dual `1.96 MB` OTA slots, added offline ECDSA P-256 signing (`tools/sign_firmware.py`) with monotonic anti-rollback, pre-erase signature verification, hardware-park/auth gates, and dual-slot automatic rollback on boot failure.
- **Joint 2-Pass Reconstruction, Bounded Non-Rigid Stitch & Metrology APIs:** Added joint 2-pass top/bottom reconstruction, bounded non-rigid flip stitching with `seam_confidence` scoring, `Sim(3)` taillight angle sync, binary `Float32` signed deviation map API, and 2-point 3D caliper API.
- **Strictly Allowlisted Build & Wiring Guides Hub API (`backend/guides.py`):** Added `GET /api/guides`, `GET /api/guides/{guide_id}`, `GET /guides/interactive/{slug}`, and `GET /guides/media/{filename}` with static allowlists, rewritten markdown media links, SVG sandbox CSP, and `paired_device` auth classification.
- **Safe RackMac Deploy & Ops Tooling:** Added loopback/master-only `GET /api/ops/drain-status`, `tools/service/deploy_rackmac.sh` (drain check, `swift-engine` staleness rebuild, `launchctl` wait loop, health/Bonjour verification, automatic rollback), and `tools/check_version_parity.py` in CI.
- **CAD Mechanical Fix (`MG17-G20`):** Widened M4 socket clearance and extended XL rear collar `14` to `74 mm` for the `MG17-G20` planetary gearbox cradle.
- **Native iOS Companion (`orbitscan-ios` `8c7da7f`):** Added durable upload retry queue, manual AE/WB lock, `depth_meta.orientation` metadata for LiDAR frames, WebSocket close-reason logging, `PrivacyInfo.xcprivacy`, and `TESTFLIGHT_CHECKLIST.md`.
- **Earlier `[Unreleased]` Additions:**
- **The AI sees your scan.** CAD rebuilds send the AI model pictures of all six sides and measured cuts through the part, not just its size and name. Only drawings of the 3D model are sent, unless you turn on **Include Scan Photos**: then 4 to 16 of your photos, from different sides and heights, go along in one contact sheet to help with fine details.
- **The AI gets to correct its shape.** When the CAD doesn't match the scan, Studio sends back a side-by-side picture and the largest errors, up to 3 attempts in total. It stops early when a correction doesn't help, and keeps the closest attempt with its own STEP and source files. Each attempt is one request to your AI provider.
- **Print this scan.** After a build, Studio offers printing the scan and rebuilding it as CAD side by side and says what each is good for. Printing opens the model in Bambu Studio, OrcaSlicer or PrusaSlicer, or downloads it if none is installed. A scan without a real size asks for one dimension first.
- **Calibration markers printed into the platter.** With a two-color printer you can print the ArUco markers into the standard, XL or pocket turntable platter instead of using a paper mat. The files open in Bambu Studio with white and black already assigned. In **Print Rig**, one switch replaces the plain platter or rim wedges so nothing is printed twice. Checked in software, not yet test-printed.
- **Two-color drop-in calibration plates** (`standard` and `macro`), 2 mm thick, for any platter or desk.
- The 3D view can show a grid.
- **The CAD model has its own 3D view.** The Scan tab always shows your scan, and the Mesh → CAD tab shows the rebuilt part next to the conversion form, with its own measuring tool and a switch to compare it with the raw scan.
- **Open plates in Bambu Studio from another computer.** When Studio runs on a different machine, **Open in Bambu Studio** hands the plate to Bambu Studio on the computer you are using, through a signed link that works for 2 minutes. A `.3mf` download is one click away if Bambu Studio refuses Studio's self-signed certificate.
- **Edit a scan directly.** In the Scan tab's 3D view, choose **Edit**, then draw a circle around something to remove it, or tap a spot and give a hole size. Or say what you want, if you have an AI connected. Studio shows the result first, with what is taken away in red and what is added in green, and changes nothing until you press **Keep**. Every edit can be undone. Works with a mouse, a finger or Apple Pencil.
- **Phone web camera zoom.** `/phone` now offers `1×`, `1.5×`, and `2×` zoom controls when the camera supports zoom, defaulting tighter (`1.5×`) for standard and macro mat modes and `1×` for XL and handheld.
- **Firmer XL arm and pivots, and cable clips** (from the first real XL build). Checked in software, not yet test-printed. An earlier XL needs no reprints.
  - Any pinned joint that does not feel secure can take a steel M4 bolt instead, the tower feet included; the bolt list is in the XL guides. The manual kit still needs nothing bought.
  - New pivot washers `21` under the pivot pins, which are longer. The arm now pulls on the tower wall instead of pushing the `04b` bushing out through its seat.
  - Optional support spring: one hardware-store spring and two M4 × 30 bolts on the `04c` side carry about a sixth to a third of the arm's weight. Tower `04c` has a hole for it, which can also be drilled in an older tower.
  - New cable clip set `20`: clips for the arms, crossbar and towers and saddles for the rails, for one cable bundle on the `04b` side. The guides show the route.
- **The XL phone mount can be aimed.** Four knobs behind the crossbar turn the phone up to 4° up, down, left or right and lock it there, with the phone in place. Nothing to buy: the plate `22` and the studs and knobs `23` are printed, and they use the same four pin holes as the old cradle. The cradle `06` changed too, and the light ring `11` is taller and wider to clear a tilted phone (it now takes M4 × 60 bolts). Checked in software, not yet test-printed.

### Changed
- Removed the redundant second row of tabs inside the Scan page (Setup & Rig / Capture 360° Scan / AI Mesh → CAD); top-bar tabs and the next-step bar handle navigation cleanly.

### Fixed
- **Large previews on Linux:** Studio now shrinks big meshes for the 3D view on Linux too. It used to send every triangle, because the library it used needs a system OpenGL library that servers usually lack. Shrinking is also about ten times faster. Run `pip install -r requirements.txt` when you update.
- **The XL tilt motor now fits and is strong enough.** Checked in software and against drawings, not yet on a real motor.
  - Tower `04b` had a square hole pattern that the recommended gearbox does not have. It now has the gearbox's own four M4 holes and 25 mm recess. Reprint `04b` before you fit a motor.
  - The recommended motor is now the 20:1 `17HS19-1684S-MG20`. At the old driver setting the 10:1 one gives about 2.4–2.8 N·m and the arm needs 2.5, which leaves almost no reserve. The load check compared the arm with the gearbox's limit instead of the motor.
  - The wiring guide now connects `PDN_UART` on the tilt driver to 3.3 V. Without it the driver cuts the holding current each time the arm stops.
  - Studio, the phone page and the rig's setup page offer 20:1 and 19.2:1, and show an unlisted ratio as it is instead of as 10:1.
- **Mat slicer launch protected.** `POST /api/calibration-mat/open-in-slicer` now uses the same mutation/loopback/token gate as the kit and session slicer routes. Remote callers with a token still receive signed deep links; remote callers without a token receive `403` and fall back to downloading the `.3mf`.
- **Prusa MK4S plate packing crash fixed.** Each print plate now retains its own margin (`1 mm` tight-fit plates vs. `8 mm` default), preventing out-of-bounds assertion crashes across all 14 curated printer profiles in both platter modes.
- **Tracked calibration mats stay clean.** Downloading `standard` and `macro` multi-color `.3mf` plates now caches generated files under `scans/_print_plates/multicolor_aruco/` instead of overwriting git-tracked copies in `assets/calibration_mats/`.
- **XL multi-color platter README clarity.** Clarified inlaid pip layout (`1–8 clockwise`) vs. fitting order (`1, then 8, 7 … 2` for seam keys) and motorized/XL hardware verification status.
- **Dialog stacking, accessibility, and reply drafts.** All Studio dialogs now share one stack (topmost `Escape`, focus trap and return, `anyModalOpen()` covers every modal), half-typed extension replies survive 8 s background refreshes, and the Scan/CAD header stays readable at 1280–1700 px with `.recon-grid` collapsing cleanly at `≤1180 px`.
- **Annotate dialog usability.** The dialog body scrolls with a sticky **Send** footer, single clicks drop numbered target pins, old canvas state resets on open, unsaved marks ask before closing, and the notes field has an accessible label.
- **Phone web reliability & layout.** Failed uploads stay in a retryable queue (**Retry Failed (N)** with idempotent `upload_id` and reset on **Scan Another Part**), the iPhone Camera app fallback runs through to **Finish & Build**, failed camera starts no longer leave empty projects, inaccurate mat/48MP/handheld copy is corrected, fields use `16px` font size to avoid iOS zoom, `#tiltHud` is an accessible button, and HUD overlays avoid colliding in portrait and landscape.
- **Studio polish.** Onboarding Step 2 surfaces save failures and restores saved scan mode, Connections **Open in Slicer** no longer reads `#modalSlicerSelect` from another dialog, the Print Rig dialog explains when a kit does not fit a printer, missing `.b-fail`/`.seg-group` styles and toast tones are fixed, comparison previews no longer flicker on poll, and empty/failed project lists show explicit states.
- **Scans with LiDAR depth build again.** Depth maps from the iPhone were not turned the same way as the photos, so the 3D engine rejected every photo with "The sample is not supported" and the build failed at any detail level. A depth map that still doesn't fit is now left out instead of costing you the photo.
- `start_orbitscan.sh` rebuilds the 3D engine after an update. Before, it kept using the old one.
- A CAD rebuild that failed its checks no longer shows as "Rebuilt CAD Ready". Studio says the scan is still good and offers to print it.
- A change you asked for and accepted is now used for printing and extensions even when it differs from the scan on purpose.
- Scans sized from one measured dimension are no longer described to the AI as calibrated by the mat.
- An AI reply that is cut off or dropped is retried once, and a failed job always says why.
- Scans with the background removed keep the right way up.
- Sidebar cards and drawers no longer shrink, and they scroll properly.

### Documentation
- Brought the docs back in line with the code: supported versions, AI connections, how local agent runs are allowed, the iPhone app's features, the Shopify extension's port, part weights and environment variables.
- The XL assembly guide now gives the fitting order for the numbered two-color wedges.
- The manual XL assembly guide has a picture for every step, drawn from the print files. The pictures are included in the kit download.
- The guides now say to push the bushing into tower `04c` from the platter side. It does not fit from the outside, as they said before.

---

## [0.2.0] - 2026-12-16 — Pre-1.0 Re-Baseline, Projects, Reliable Capture & Performance

> **Version Re-Baseline:** OrbitScan Studio is pre-1.0 (`0.x.y`). Earlier pre-releases (`v3.0.0-alpha.1` and `v3.0.0-alpha.2`) have been re-baselined to `0.1.0` and `0.1.1` below so software, firmware, and documentation accurately reflect pre-1.0 SemVer.

### Added
- **Projects:** One scan is one project, and one project is open at a time. The header shows its name and is the only place to switch; every tab, the 3D view, CAD jobs, pipeline runs and extension jobs show that project only. **Projects** lists everything you have scanned, to reopen, rename or delete.
- **Every window and phone follows the open project.** Photos already taken stay with the project they were taken for.
- **Reliable Phone Capture & Wi-Fi Diagnostics:** Added macOS `/etc/pf.conf` custom-anchor detection, prioritized single-cause stall help (`pf` → macOS Firewall → guest/isolated Wi-Fi), automatic USB-C transport switching with "Back to Wi-Fi" and active-session guards, and 3-step Safari certificate visual guides beside every QR code.

### Changed
- **Re-baselined versioning to `0.2.0`** across `pyproject.toml`, backend API/MCP/rig controller, desktop & mobile UI, ESP32 firmware (`0.2.0`), wiring diagrams, and docs.
- **Performance Optimizations:** Faster JPEG draft thumbnail/sharpness analysis, single-pass Laplacian & cached CLAHE, vectorized 24-yaw dual-pass stitching, 4×–42× faster `cad_cleanup` ear-clipping & hole splicing, stat-validated session & mesh caches, and incremental keyed filmstrip DOM rendering.
- The separate scan dropdowns in the Scan, CAD, Extensions and Pipelines panels, and Part History, are gone.
- Importing a mesh starts its own project instead of adding to the open one.
- Switching projects is refused while a motorized scan is running.

---

## [0.1.1] - 2026-12-15 — Audited Alpha Release (Peer Sign-Off, formerly `3.0.0-alpha.2`)

### Added
- **Ground-Truth OpenSCAD Verification (`backend/cad_agent.py`):** OpenSCAD jobs now strictly isolate `--allowedTools` and prompts to OpenSCAD (no SolidCraft fallback) and re-compile `model.scad` at finalization to verify extents, volume, and surface geometry match `rebuilt_cad_mm.stl`.
- **1:1 mm Scale Confirmation Toggle (`frontend/index.html`, `backend/cad_agent.py`):** Users can now enter a caliper measurement OR tick `"Confirm mesh is already calibrated 1:1 mm"` directly in the Mesh → CAD form to clear the unconfirmed-scale export gate.
- **Live Shopify Storefront Publisher Catalog Alignment (`extensions/catalog.json`):** Extension Store now links straight to the standalone [orbitscan-shopify-extension](https://github.com/hone1er/orbitscan-shopify-extension) repo (`shopify-pipeline`, port `8560`) with zero placeholder entries.

### Fixed
- **Pipeline Deletion (`backend/pipelines.py`, `frontend/index.html`):** Deleting a saved pipeline now also prunes its stale completed runs, asks for confirmation, displays status/toast feedback, and hides the empty run card.
- **Honest Stage 4/5 & Review Feedback:** Completed jobs never leave Stages 4/5 looking active; `Export blocked` and `Review: stale (review covers different/older files)` explanations now appear directly in the summary; stale pre-revision reviews are rejected without false positives on verified bundles; `*.camera.json` files are excluded from editable sources.
- **Extension Store Offline Honesty:** Unreachable installed extensions show **`Added · Offline`** instead of `✓ Installed`.

---

## [0.1.0] - 2026-12-15 — First Public Alpha Release (formerly `3.0.0-alpha.1`)

> **Alpha Pre-Release:** OrbitScan Studio is in active early development. Motorized turntable hardware is CAD-simulated and verified in software, **not yet physically bench-tested**. Start with the printed Fit Test plate before printing a full rig.

### Added
- **Extension Store & Plugin Manager (`extensions/catalog.json`, `backend/extensions.py`, `frontend/index.html`):**
  - Browse Official (6 bundled manufacturing extensions) and Community companion plugins directly inside OrbitScan Studio, filter by tier/installed status, add or remove extensions in 1 click, or probe & connect any SSRF-validated custom HTTP extension endpoint.
- **Part History Library (`frontend/index.html`, `backend/server.py`):**
  - Visual searchable library of past scans and rebuilt CAD jobs with thumbnails, filter pills (`All`, `CAD Rebuilt`, `3D Mesh`, `Photos / Draft`), and 1-click load straight back into Scan, Mesh → CAD, or Extensions.
- **Interactive Visual Annotation & Direct Agent Revision Loop (`frontend/index.html`, `backend/cad_agent.py`):**
  - Draw red/yellow/cyan callout marks directly on 4-view renders, auto-map callouts to 3D coordinates, dispatch multimodal revision requests directly to connected AI/CLI agents, and automatically refresh comparison overlays & the 3D CAD viewport.
- **Six Turntable Print Kits (`cad/print_plates/`, `cad/assembly_guides/`, `backend/print_kits.py`):**
  - Manual, full motorized, and upgrade kits in both Compact (202 mm) and XL (520 mm), with a Fit Test plate in every kit, per-plate slicer buttons, standalone assembly guides, and full-kit motion/load simulation (`cad/kit_simulation.py`).

### Changed
- The frame, platter and arm are joined by printed pins instead of bolts, and the platters run on printed bushings. The XL platter runs on six printed rollers instead of four 608ZZ bearings.
- The print kits `compact_standard` and `compact_silent_pro` are now `compact_motorized`; `xl_standard` and `xl_dual_stepper` are now `xl_motorized`. Legacy names remain supported for downloads and scripts.

### Fixed
- Capped Uvicorn graceful shutdown timeout at 2 seconds so server restarts never hang on open browser SSE connections.
- Hardened mat-cropped noisy scan watertight capping with a 0.15 mm manifold skirt + smoothed CDT ring to preserve through-holes cleanly.
- Preserved reviewed `rebuilt_cad_mm_views.png` hashes by verifying deliverable bundles before writing preview renders.
- Fixed single-plate slicer dispatch, XL light-ring USB-C clearance, upper phone-clip camera bump clearance, and pinion cover screw-pocket wall thickness.

---

## [0.0.1] — Open-Source Foundation

### Added
- **Universal AI Mesh-to-CAD Studio, MCP Server & Agent Skills (`backend/mcp_mesh_tools.py`, `backend/cad_adapters.py`, `backend/cad_agent.py`, `bin/orbitscan-mcp`, `skills/mesh-to-cad/`):**
  - Added deterministic JSON-RPC 2.0 MCP server + direct CLI (`bin/orbitscan-mcp`) exposing 6 `trimesh`/`numpy`-backed reverse-engineering tools (`inspect_scan_mesh`, `slice_cross_sections`, `detect_primitive_features`, `compare_cad_to_scan`, `qa_printability`, `render_comparison_views`).
  - Added **CAD-Agnostic Adapter Registry** supporting **SolidCraft MCP**, **Autodesk Fusion 360**, **FreeCAD**, **OpenSCAD**, **Build123d / CadQuery**, and local-only **Custom MCP / CLI** tools, plus 1-click universal `mcp.json` generation (`GET /api/cad-agent/mcp-config`).
  - Added **Multi-Provider AI Model Connector** supporting Cloud (`OpenAI`, `Anthropic`, `Google Gemini`, `OpenRouter`, `Custom OpenAI`), Local (`Ollama`, `LM Studio`, `llama.cpp/vLLM` with live `127.0.0.1` model discovery), and `External Agent` handoff bundles (Claude Code, Codex, Gemini CLI, Cursor, Antigravity).
  - Hardened Mesh-to-CAD security: loopback/API-token `403` gate on mutating `/api/cad-agent/*` POSTs, `TrustedHostMiddleware` (`ORBITSCAN_ALLOWED_HOSTS`), zero executable paths over HTTP (`400`), opt-in `ORBITSCAN_ALLOW_CAD_CODE_EXEC=1` isolated subprocess execution (stripped env + timeout + POSIX RLIMITs), OpenSCAD `import`/`include`/`use` sanitization, and `0600` masked API key storage cleared on provider/`base_url` change.
  - Added universal agent skills bundle (`skills/mesh-to-cad/{SKILL,TOOLS,CAD_ADAPTERS}.md`, `AGENTS.md`, `CLAUDE.md`) and a 4-step **Guided Onboarding Wizard** + **3-Step Workflow Bar** + **Mesh → CAD** Studio panel.
- **Standalone MPL-2.0 Native iOS Companion Repository (`https://github.com/hone1er/orbitscan-ios` + `docs/IOS_COMPANION.md`):**
  - Extracted the native SwiftUI iOS Companion App (48 MP HEIF/ProRAW, manual ISO/shutter/focus/WB lock, optional LiDAR depth, `CMMotionManager` pitch/roll, Bonjour `_orbitscan._tcp` discovery, QR pairing) into its own **MPL-2.0** repository for full Apple App Store & TestFlight compatibility while keeping core OrbitScan Studio under AGPL-3.0-or-later and hardware under CERN-OHL-S v2.0.
- **Hardware WIP Transparency:** Added clear **Hardware Status — Active Work in Progress (Not Yet Physically Bench-Tested)** warnings across `README.md`, `HIGH_PRECISION_BUILD_PARTS.md`, `BENCH_QUICKSTART.md`, both `BOM_AND_WIRING.md` files, `docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`, and the web UI.
- **OrbitScan AutoRig XL (450 mm Large-Part Edition — Dual-Stepper Planetary NEMA 17, `cad/autorig_xl/`):**
  - Full large-format open-hardware scanner capable of scanning lightweight plastic parts up to **450 mm long** (motorcycle floorboards, fairings, trim panels, housings) with **28 modular support-free watertight STLs** (`max 209.5 × 208.0 mm`, `0.000 mm³` collisions — printable on any `220 × 220 mm+` 3D printer, validated via `--printer` CLI flag).
  - Features a **Ø520 mm interlocking platter** (1-piece 82T drive hub + 8× 45° dovetail rim wedges + 4× perimeter 608ZZ stabilizer rollers at `R = 215 mm`), **coaxial all-metal planetary-geared NEMA 17 (`PG10` 10:1 / `PG14` 14:1, 3.0+ N·m) + 2nd TMC2209 + `KW11-3Z` 15.0° home microswitch** (zero hobby servo, zero printed elevation gears, no 6 V buck needed — powered by ONE `12 V 5 A` PSU!), `R = 415 mm` 3-piece modular U-yoke arms with keyed Ø8 mm D-shaft clamp, rotatable **Landscape / Portrait iPhone cradle** (`622 mm` HFOV on 1× wide lens), dedicated Dual-Stepper wiring diagrams (`docs/wiring/schematic_xl_dual_stepper.{svg,png}` & `beginner_wiring_xl_dual_stepper.{svg,png}`), interactive WebGL viewer (`autorig_xl_animation.html`), Studio renders, and full BOM (`cad/autorig_xl/BOM_AND_WIRING.md`).
  - Added dual-mode ESP32 elevation firmware (`elev_mode`: `"servo"` Compact vs `"stepper"` AutoRig XL on `GPIO 18/22/13` + `GPIO 14` home switch w/ `≥ 5 ms` debounce & `100 nF` EMI cap, configurable `elevation_gear_ratio` `1.0..27.0` for PG5/PG10/PG14, mandatory `HTTP 409` homing interlock, bounded pre-home `arm_probe_deg` `±3°` direction probe at `3°/s`, gentle `3°/s` first-home seek, NVS `elev_dir_invert` toggle, `confirm_hardware: true` config interlock, holding `ELEV_EN` on `/stop`) and backend/UI controls (`POST /api/rig/config`, `POST /api/rig/jog`, `GET /api/rig/status`).
- **Multi-Printer Profile Registry & Live Print-Bed Fit Checking (`backend/printer_profiles.py`):**
  - Added **14 curated popular 3D printers** (Bambu Lab H2S / H2D / H2C / X1C / P1S / A1 / A1 Mini, Prusa MK4S / CORE One / XL, Creality Ender 3 / K1 Max / K2 Plus, Voron 2.4 350, Elegoo Neptune 4 Max, QIDI Plus4, Anycubic Kobra 3 Max) + **Custom** build volume persisted to `scans/_printer_config.json` (with `ORBITSCAN_DEFAULT_PRINTER` env var fallback).
  - Added `GET /api/printers`, `POST /api/printers/default`, `POST /api/printers/check-fit` (0°/90° flat + 45° XY-diagonal fit solver), Studio header/sidebar/modal printer selectors, and automatic **Print-Bed Fit Badges** on reconstructed STLs.
- **Large-Part `xl_450` Tiled Calibration Mats (`backend/calibration_mat.py`):**
  - Added `xl_450` preset (`Ø450 mm` clear scan zone, `24×` 26 mm ArUco markers on Ø484 mm ring, `200 mm` caliper bar) generating home-printable **3×3 Tiled US Letter & A4 PDFs** (9 overlap tiles with alignment crosshairs + Page 10 assembly map) plus single-sheet `540 × 540 mm` **Poster PDFs** via `GET /api/calibration-mat?preset=xl_450&paper=letter|a4|poster`.
- **Dual Strong-Copyleft Open-Source Licensing:**
  - Software & firmware licensed under **GNU AGPL-3.0-or-later** (`LICENSE`) so networked and modified forks remain open source, with SPDX headers across source files and a default AGPL §13 source link in the UI footer.
  - 3D-printable hardware CAD/STL files, CAD generators, calibration mats, and wiring schematics licensed under verbatim **CERN-OHL-S v2.0** (`HARDWARE_LICENSE`).
- **Generic Open-Source Extension Host (`backend/extensions.py` + `docs/EXTENSIONS.md`):**
  - Plug-in HTTP/manifest extension architecture configured via `ORBITSCAN_EXTENSION_URLS` or local `extensions/*/manifest.json` manifests (`GET /api/extensions`, `POST /api/extensions/{id}/run`, job polling, artifact download proxy, and interactive replies).
  - Ships with a runnable open-source reference example in `extensions/webhook_example/` so makers can connect slicers, print farms, or standalone companion integrations.
- **Physical Start-Scan Push Button on Motorized Lazy Susan (AutoRig Compact):**
  - Added Ø12.2 mm recessed chamfered panel-mount push-button bezel on `12_electronics_pod_lid.stl` (zero collisions, 100% support-free).
  - Wired momentary push button on **ESP32 GPIO 27** (`INPUT_PULLUP`, 50 ms debounce): short press (`< 1.2 s`) triggers automated 360° scan (`start_scan`), long press (`>= 1.5 s`) safely aborts and homes the rig (`abort_scan`), and holding during power-up (`>= 2 s`) enters WPA2 SoftAP setup mode.
  - Added real-time backend push & polling integration (`POST /api/rig/button-trigger`, `GET /api/rig/events` SSE stream, `POST /api/rig/simulate-button`) with automatic toast & WebAudio confirmation in both Desktop Studio and Bench Mobile views.
- **ESP32 Firmware, Dedicated TMC2209 EN Pin & Illustrated Wiring Schematics:**
  - Dedicated **`GPIO 23`** for TMC2209 `EN` (driven `HIGH`/disabled first thing in `setup()` + 10 kΩ pull-up to `3V3`), eliminating any GPIO 33 conflict with ULN2003; LEDs default OFF at boot.
  - Added **WPA2-protected SoftAP Captive-Portal Wi-Fi Setup Mode** (`OrbitScan-Rig-Setup` at `192.168.4.1`) saving SSID, password, motor type, and optional `X-OrbitScan-Token` to NVS `Preferences`, with JSON `Content-Type` CSRF enforcement and unauthenticated `/stop` e-stop.
  - Added 4 publication-grade wiring diagrams (`docs/wiring/schematic_*.{svg,png}` & `beginner_wiring_*.{svg,png}`), an interactive HTML viewer (`docs/wiring/wiring_viewer.html`), and a step-by-step illustrated assembly guide (`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`).
  - Added `GET /api/rig/discover` & `POST /api/rig/discover` smart LAN rig auto-discovery plus unified Connection Panel UI with auto-reconnect.
- **Security Hardening & CI Hygiene:**
  - `POST /api/auth/session` (`HttpOnly; SameSite=Strict` cookie auth, zero query-string tokens), WebSocket `Origin` validation, leaf-only TLS certs (`ca=False`, `serverAuth` EKU, `0600` key permissions), strict path-traversal guards, SSRF filtering, scoped `ORBITSCAN_RIG_TOKEN` (never sent on LAN sweeps), hardened HTTP headers, upload size/extension caps, and GitHub Actions CI (`pytest`, pinned `ruff`, Python 3.11/3.12 matrix, `node --check`, and automated PII/secret hygiene gate).

### Foundation Highlights
- **AutoRig Compact Studio Edition CAD (23 Watertight Support-Free STLs):** Enclosed louvered electronics pod, curved pinion safety shroud, sculpted servo rear cap, arched towers, tapered ribbed gimbal arms, coaxial 4-LED photometric stereo halo, and interactive WebGL assembly viewer.
- **High-Precision Metrology Pipeline:** Printable ArUco calibration mats (`Standard` & `Macro`), OpenCV lens calibration, 48 MP HEIC focus stacking, 4-LED photometric stereo normal extraction, 1-phone 2-pass upside-down ICP stitching, ortho-mesh ArUco SVD scaling, and Taubin + metric screw-hole (`M2–M8`) CAD cleanup.
- **Bench Mobile Mode:** Zero-install iPhone Safari capture (`/phone`), permanent bench QR card, always-on macOS LaunchAgent installer, and optional `ntfy.sh` push alerts.

### Changed
- **Streamlined Single-iPhone Multi-Angle Architecture:** Focused the full stack (backend, Studio UI, Bench Mobile `/phone`, and iOS Companion) exclusively on single-iPhone automated multi-angle scanning with a **3-Ring Multi-Elevation Coverage Radar** (`low_el` `<30°`, `mid_el` `30°–48°`, `high_el` `≥48°`), paired with **1-Phone 2-Pass Top + Bottom Flip ICP Stitching** for complete 360° solid geometry.
- **Decoupled Core from External Store Workflows:** Extracted downstream automation integrations out of core into the generic Extension Host API so OrbitScan Studio remains clean, general-purpose open source.
- Scrubbed all personal paths, hostnames, and private references across backend, frontend, CAD manifests, firmware, tests, and documentation; converted all references to portable repository-relative paths.
