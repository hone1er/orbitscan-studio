# OrbitScan Optical Multipliers — Cross-Polarization, 2x Close-Framing & Focus Stacking Guide

> [!NOTE]
> **Hardware Status (Per Repository Policy):**
> - **AutoRig XL** (`cad/autorig_xl/`, minus the optional 4-LED photometric stereo ring) has been **physically built and bench-tested as an early prototype** (v2 refinements in progress).
> - **AutoRig Compact** (`cad/motorized_rig/`) and the **optional 4-LED photometric stereo ring** remain **CAD-verified and simulated — not yet physically bench-tested.** Verify electrical wiring, rail voltages, and mechanical clearances before powering unbuilt hardware.

Mesh accuracy in photogrammetry is bounded first by **optical signal quality** before reconstruction ever runs: specular glare corrupts stereo matching, under-filled framing wastes sensor megapixels on empty background, and shallow depth of field softens edges on close-framed parts.

This guide covers three high-leverage optical multipliers supported directly by OrbitScan Studio:

1. **Cross-Polarized Lighting (~$15 DIY upgrade)** — strips specular reflections off glossy/satin plastics and machined parts without spraying powder.
2. **2x Close-Framing (`close_2x_telephoto`) + Pre-Scan Metric Scale** — raises part frame fill from ~20% to ~60%, tightening ground sample distance (GSD) from ~0.14 mm/px to **~0.06–0.07 mm/px**.
3. **3-Plane Auto-Scan Focus Stacking (`focus_bracket_count=3`)** — keeps front, center, and rear part surfaces simultaneously tack-sharp at close working distances.

---

## 1. Cross-Polarized Lighting (~$15 BOM & Alignment)

### Why Cross-Polarization Works

When unpolarized light hits a smooth dielectric surface (injection-molded ABS, PLA, PETG, resin, painted metal), the reflected light splits into two components:

- **Specular reflection (glare):** bounces directly off the surface boundary and **preserves** the incoming light's polarization state.
- **Diffuse reflection (surface geometry & micro-texture):** penetrates slightly, scatters internally, and emerges **depolarized**.

Placing a **linear polarizing film** over the illumination source and a second **linear polarizer oriented at 90° (orthogonal)** in front of the camera lens blocks nearly all specular glare while transmitting the depolarized diffuse shading needed for dense correspondence matching.

### ~$15 Clean-Room Bill of Materials

| Item | Specification | Approx. Cost (USD) | Notes |
|---|---|---|---|
| Linear polarizing film sheet (2-pack) | Neutral gray, 0.2 mm TAC/PVA film, ~150 × 200 mm, ≥99% polarization efficiency | $7 – $9 | Cut small patches to cover the AutoRig LED diffuser(s) or desk fill lamp(s) |
| Clip-on phone CPL / linear polarizer | 37 mm or 52 mm universal spring-clip phone lens filter (rotatable ring) | $6 – $9 | Confirm clip clears the iPhone main/2x lens barrel without vignetting |
| Kapton / matte black gaffer tape | High-temp thin tape (optional, from shop stock) | ~$0 – $2 | Secures cut polarizer film over LED diffuser; avoid direct contact with hot bare LED dies |
| **Total** | | **~$13 – $18** | |

> [!CAUTION]
> **Thermal Clearance:** Standard PVA/TAC polarizing film begins to warp or discolor above ~70 °C. Always mount the film on the **outside of a frosted acrylic/polycarbonate diffuser** or maintain at least **8–12 mm air gap** in front of high-output LEDs (`1 W+`). Never stick film directly onto a bare star LED lens.

### Installing & Crossing the Polarizers

1. **Mask ALL active light sources:** Cut linear polarizer pieces with the **same polarization axis orientation** and affix them over every LED / ring light illuminating the platter.
2. **Kill stray unpolarized ambient light:** Dim overhead room fixtures and close blinds. Unpolarized ambient light bypasses the source polarizer and re-introduces glare.
3. **Disable the phone's built-in torch (`auto_torch: false`):** An unpolarized camera flash creates direct on-axis specular hot spots. The `close_2x_telephoto` Auto-Scan profile leaves `auto_torch` off by default for this reason.
4. **Mount and rotate the lens polarizer to extinction:**
   - Place a glossy dark plastic test part (or an acrylic/glass phone back) on the turntable under the polarized AutoRig lights.
   - Open the OrbitScan iPhone preview and slowly rotate the clip-on polarizer ring until the bright white specular highlight **visibly extinguishes** and the plastic looks uniformly matte.
   - Mark the ring position with a small paint dot or piece of tape so you can repeat alignment quickly.
5. **Lock exposure headroom:** Cross-polarization absorbs ~1.5–2.5 stops of light. Because the motorized turntable pauses cleanly during `stop_and_go` Auto-Scan, prefer a slightly longer shutter (with `settle_ms >= 200`) and low ISO rather than boosting ISO noise.

> [!TIP]
> **Circular Polarizer (CPL) Orientation Rule:** Most clip-on phone filters are CPLs (linear polarizer on the front + quarter-wave retarder on the camera side). A CPL works great **on the phone lens** (front face toward the subject), but **do not** cut up a CPL for the LED side unless you verify the linear-polarizer side faces outward toward the part. Plain linear film sheets are cheaper and symmetric for the LEDs.

---

## 2. 2x Close-Framing Workflow (`close_2x_telephoto`)

### Optical Resolution Gain (Part Fill & GSD)

At a typical AutoRig XL working distance (~220–260 mm on a 1x 24 mm-equivalent lens), a 50–80 mm mechanical bracket occupies only **~20% of frame width**, yielding an effective ground sample distance (GSD) of roughly **~0.14 mm/px** on the part surface.

Switching to the native **2x (48 mm-equivalent) telephoto / 12 MP sensor-crop mode** via `capture_profile="close_2x_telephoto"`:

- Doubles pixels across the part linearly (**4× pixel area** on the target geometry), lifting typical frame fill from **~20% → ~55–65%**.
- Tightens effective GSD from **~0.14 mm/px → ~0.06–0.07 mm/px**, resolving fine chamfers, embossed markings, screw threads, and sharp parting lines.
- Keeps the camera at the same physical rig arm radius so you do not need to rebuild the arm geometry.

### Using `close_2x_telephoto` in Auto-Scan

Start Auto-Scan with `capture_profile="close_2x_telephoto"` or select the curated **`macro_close_2x`** reconstruction preset:

```json
POST /api/sessions/{session_id}/auto-scan/start
{
  "preset": "macro_close_2x",
  "elevation_angles": [18.0, 38.0, 58.0],
  "shots_per_ring": 24,
  "settle_ms": 250
}
```

When `capture_profile="close_2x_telephoto"` is active:

- Auto-Scan broadcasts a `set_capture_profile` WebSocket command containing `"profile": "close_2x_telephoto"` and `"zoom_factor": 2.0` to connected iPhone/web camera clients.
- Each per-pose `capture_photo` trigger carries `"capture_profile": "close_2x_telephoto"` and `"zoom_factor": 2.0`, and stamps `sensor_mode` and `zoom_factor` onto ingested frames.
- `auto_torch` defaults to `false` to preserve cross-polarized glare suppression (you may still opt in explicitly with `"auto_torch": true`).

---

## 3. Pre-Scan Metric Scale Calibration (When the Mat Is Cropped Out)

Close-framed 2x shots intentionally fill the frame with the part, which often crops out the perimeter ArUco calibration mat markers. Without scale metadata, pure photogrammetry produces an arbitrary-scale mesh.

OrbitScan Studio solves this by letting you **carry forward metric scale from a quick 1x mat pre-scan or rig kinematics calibration** onto the session and Auto-Scan state:

1. **Quick Pre-Scan Reference (Optional 10-second step):**
   - Before zooming to 2x, place the part on the ArUco mat and capture 1–4 wide (`1x`) reference frames (or load a verified rig kinematics calibration).
   - Record the solved scale factor (`calibration_scale_mm_per_unit`, e.g. `1000.0` for calibrated RealityKit meters → mm, or the refined mat-solved factor) and provenance block in `prescan_scale_reference`.
2. **Pass Scale Metadata into Close-Framed Auto-Scan:**
   ```json
   POST /api/sessions/{session_id}/auto-scan/start
   {
     "preset": "macro_close_2x",
     "prescan_scale_reference": {
       "source": "aruco_mat_prescan",
       "scale_mm_per_unit": 1001.25,
       "mat_preset": "standard",
       "detected_markers": 14,
       "rms_error_mm": 0.18,
       "distance_mm": 240.0
     }
   }
   ```
3. **Persistence Across Stop/Resume & Subsequent Rings:**
   - OrbitScan persists `prescan_scale_reference` and `calibration_scale_mm_per_unit` to `session.json` and attaches them to Auto-Scan state (including stop/resume context).
   - If you run a second ring or restart Auto-Scan on the same session without re-sending the fields, Studio automatically carries forward the session's stored pre-scan scale reference.

---

## 4. 3-Plane Auto-Scan Focus Stacking (`focus_bracket_count=3`)

### Why Focus Stacking Matters at 2x Close Distance

At 2x effective focal length (~48 mm equiv.) and ~200–250 mm working distance on an f/1.8 smartphone lens, total depth of field narrows to roughly **15–25 mm**. A 60 mm-deep bracket will have sharp foreground ribs while its rear flange goes soft, degrading multi-view stereo triangulation.

### How OrbitScan Auto-Scan Focus Bracketing Works

1. **Configure `focus_bracket_count` (`1`–`5`, default `1`; `3` on `macro_close_2x`):**
   - Pass `"focus_bracket_count": 3` (or `"preset": "macro_close_2x"`) to `POST /api/sessions/{session_id}/auto-scan/start`.
   - Values above `5` are safely clamped to `5`; invalid values (`< 1`, non-numeric, boolean) return HTTP `400`.
   - If `capture_mode="continuous_sweep"` was requested alongside `focus_bracket_count > 1`, Auto-Scan automatically falls back to `stop_and_go` so the turntable stays stationary across all focus planes.
2. **Platter-Centered Focus Planes:**
   - When `auto_focus_platter=true` locks onto the platter/part before Ring 1 (e.g. lens position `0.45`), Auto-Scan automatically centers the normalized focus bracket around that locked lens position (e.g. `[0.31, 0.45, 0.59]` for near / center / far). You may also supply explicit `"focus_bracket_positions": [0.30, 0.46, 0.62]`.
3. **Per-Stop Broadcast & Server-Side Laplacian Pyramid Fusion:**
   - At each turntable stop, Auto-Scan broadcasts `capture_photo` with `"capture_mode": "focus_bracket"`, `"focus_bracket_count"`, `"focus_bracket_positions"`, and `"upload_endpoint": "/api/sessions/{session_id}/upload-focus-bracket"`.
   - When the client uploads the bracket planes to `/api/sessions/{session_id}/upload-focus-bracket` with the matching `pair_id`, `backend/focus_stack.py` compensates for focus breathing via ECC affine alignment and fuses the planes via streaming Burt-Adelson Laplacian pyramid blending into a single halo-free, all-in-focus frame (`is_focus_stacked: true`), preserving `rig_pose`, `sensor_mode`, and `zoom_factor`.
4. **Graceful Single-Frame Fallback:**
   - If a connected phone or Safari browser client does not yet implement multi-plane focus bracketing and uploads a standard single frame to `/api/sessions/{session_id}/upload` with the matching `pair_id`, Auto-Scan cleanly ingests it, increments `single_frame_fallback_photos`, and continues the scan without stalling or failing.

---

## Quick Verification Checklist Before Scanning

- [ ] Linear polarizer film installed on LED diffuser(s) with safe thermal air gap (all LEDs aligned to the same axis).
- [ ] Clip-on lens polarizer rotated on a glossy test part until specular glare vanishes.
- [ ] Ambient room light dimmed; phone torch left OFF (`auto_torch: false`).
- [ ] Quick 1x mat pre-scan (or rig kinematics calibration) recorded if the 2x crop hides the ArUco mat.
- [ ] `macro_close_2x` preset selected (`close_2x_telephoto`, `zoom_factor: 2.0`, `focus_bracket_count: 3`, `stop_and_go`).

---

## Related Guides

- **Calibration & Capture Modes:** [`docs/CALIBRATION_AND_CAPTURE_GUIDE.md`](CALIBRATION_AND_CAPTURE_GUIDE.md)
- **4-LED Photometric Stereo Hardware Guide:** [`docs/PHOTOMETRIC_4LED_GUIDE.md`](PHOTOMETRIC_4LED_GUIDE.md)
- **Bench Commissioning & Safety Interlocks:** [`docs/BENCH_COMMISSIONING.md`](BENCH_COMMISSIONING.md)
