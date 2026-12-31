# OrbitScan Calibration & Capture Mode Guide

This guide covers printing and calibrating **two-color ArUco calibration plates**, running the **30-second rig calibration wizard**, choosing the right capture mode for **smooth single-color plastic parts**, and staying inside the **16 GB RackMac** memory envelope.

---

## 1. Dual-Color ArUco Plates & 30-Second Rig Calibration (`rig_cal_wizard.js`)

### Printing Your Two-Color Calibration Plate or Platter
- **Drop-in 2 mm plates (`standard` 110 mm / `macro` 60 mm):** Download from Studio under **Calibration Mat & Accuracy Tips** (`GET /api/calibration-mat/3mf?preset=standard` or `macro`).
- **Built-in multi-color turntable platters:** In **Print Rig**, enable **Built-In Multi-Color ArUco Platter** to swap the plain standard platter or all 8 plain XL rim wedges for pre-colored two-material `.3mf` plates.
- **Filament tip:** Print with **matte white** and **matte black** PLA (avoid glossy silk/PETG on the marker face so glare never breaks ArUco corner detection). Verify the printed reference scale bar with digital calipers and enter any measured printer XY shrinkage in Studio.

### Running the 30-Second Global Rig Calibration Wizard
1. Place the dual-color plate (or printed paper mat) centered and flat on the turntable with **no part on the platter**.
2. Open **Calibrate Rig** in Studio (`rig_cal_wizard.js`). The wizard enforces safety interlocks automatically — it blocks calibration if the rig is busy or unhomed and halts immediately on E-Stop (`POST /stop` or long-press `GPIO 27`).
3. Over ~30 seconds, Studio steps through known azimuth angles, detects `DICT_5X5_250` marker rings, solves the turntable axis and true-millimeter Umeyama scale, and saves the calibration for subsequent scans on that rig.

---

## 2. Choosing the Right Capture Mode

Smooth, single-color plastic parts (for example matte yellow, white, or black 3D-printed PLA housings and bezels) are the hardest target for standard RGB photogrammetry because flat cheeks lack visual texture. Pick the capture mode that matches your part and hardware:

| Capture Mode | Sensor / Hardware | Best For | Key Tips & Trade-Offs |
|---|---|---|---|
| **`standard_rear_1x`** | Rear 1× wide camera + optional LiDAR depth (`orbitscan-ios` or `/phone`) | General-purpose textured, weathered, or lightly speckled parts | Fastest baseline workflow; works handheld or on a turntable. For glossy or featureless PLA, add a light mist of washable dry shampoo / vanishing scan spray or use one of the modes below. |
| **`front_truedepth_ir`** | iPhone Front TrueDepth **30k-dot IR structured light** (`orbitscan-ios`) | **Smooth single-color PLA / resin parts** with flat cheeks, bosses, and screw holes | Active IR dot pattern measures geometry directly without needing paint or spray. Hold or position the iPhone at **`20 – 40 cm`** working distance (closer clips near-plane; farther drops dot density). |
| **`two_pass_lidar_macro`** | Pass 1: Rear 1× + LiDAR depth · Pass 2: Rear 1.5×/2× 48 MP detail pass | Medium parts needing both reliable global proportions and crisp holes/bevels/tabs | Combines coarse global metric structure from Pass 1 with high-resolution optical detail from Pass 2; lock AE/AF/WB on both passes. |
| **`photometric_4led`** *(WIP HW)* | 4-LED directional ring on ESP32 `GPIO 16/17/19/21` ([`PHOTOMETRIC_4LED_GUIDE.md`](PHOTOMETRIC_4LED_GUIDE.md)) | Smooth monochrome surfaces with fine embossings, panel lines, or shallow ribs | Requires a **dim ambient room** and `20°–35°` oblique LED ring (one-hot `popcount <= 1`). Hardware circuit is WIP / not yet physically bench-tested. |

> **Practical Rule of Thumb for Smooth Yellow / White / Black PLA:**
> 1. Always use a **calibrated ArUco plate/mat** so final dimensions are locked in true millimeters instead of uncalibrated arbitrary scale.
> 2. If you do not want to spray the part, start with **`front_truedepth_ir`** at **`20–40 cm`** (or **`two_pass_lidar_macro`** with crisp side-lighting).
> 3. For embossed logos or fine surface steps on smooth parts, add the **`photometric_4led`** pass once your 4-LED ring is commissioned.

### Putting Something Under the Part

A black part on a black platter, a part that wobbles, or one that should stand higher can lie on paper, cardboard, a block, a roll or a few dots of putty. This works with a marker mat or platter, not for handheld scans without markers and not with HyperMesh.

- **Pick a color that clearly differs from the part.** Studio tells both apart by color and shape. Cardboard under a black part is ideal, a gray block under a gray part is not.
- **Make it clearly smaller than the part, or a sheet that is larger.** With the same outline it looks like a part in two colors.
- **Plain cases are left out right away.** The card under the 3D view shows what Studio removed. When it isn't sure, everything stays in the model and the card asks.
- **Nothing is lost.** Studio keeps the part with and without it, and one click exchanges both. Your answer also counts for the next build of the project.
- **The side that lay on it can't be seen**, so Studio closes it flat. For its real shape, turn the part over and scan that side too (**Dual-pass flip**).

---

## 3. Honest 16 GB Apple Silicon (RackMac) Performance & Memory Notes

OrbitScan Studio is tested on a **16 GB Apple M1 Pro (RackMac)** as well as 24 GB+ Macs:

- **16 GB RAM Gate Budget (`rackmac_m1_pro_16gb`):** Target peak RSS `≤ 4,608 MiB` (`4.5 GiB`), hard ceiling `≤ 5,632 MiB` (`5.5 GiB`).
- **Automatic `3024 px` Dense-Scan Cap:** On 16 GB hosts, high-frame-count reconstructions automatically cap staged image resolution at **`3024 px`** (preserving EXIF orientation) so RealityKit + Metal TSDF stay within memory headroom without swapping or triggering macOS jetsam.
- **Avoid Unguarded `detail=raw` (`max_dim=0`) on 16 GB Hosts:** Running `detail=raw` at full 48 MP across `100+` photos can exceed `8 min` and push RSS past the `5.5 GiB` ceiling on 16 GB laptops. Use `detail=full` (or `medium` for rapid previews) unless running on a 24 GB+ host (`m4_pro_24gb` profile: `6,656 MiB` target / `8,192 MiB` hard ceiling).
- **Smooth-Part Frame Retention:** Studio's smooth-part rescue (`audit_real_scan_session_retention`) retains crisp low-texture frames instead of discarding them as blurry, while rejecting genuinely motion-blurred shots.
- **Read-Only Post-Deploy QA on RackMac:** When deploying updates to RackMac, run:
  ```bash
  tools/service/deploy_rackmac.sh --qa --qa-session scans/<session_id>/session.json
  ```
  to check live server RAM headroom against `rackmac_m1_pro_16gb` and run a strictly read-only frame-retention audit without mutating `scans/`.

---

## Related Guides

- **4-LED Photometric Stereo Ring Wiring:** [`docs/PHOTOMETRIC_4LED_GUIDE.md`](PHOTOMETRIC_4LED_GUIDE.md)
- **Motorized Rig Bench Commissioning:** [`docs/BENCH_COMMISSIONING.md`](BENCH_COMMISSIONING.md)
- **Setup & Connection Guide:** [`docs/SETUP_GUIDE.md`](SETUP_GUIDE.md)
- **Native iOS Companion App (`orbitscan-ios`):** [`docs/IOS_COMPANION.md`](IOS_COMPANION.md)
