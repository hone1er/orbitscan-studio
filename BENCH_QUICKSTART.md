# OrbitScan Bench Quick-Start Card (Bench → 3D Model → Print)

> [!WARNING]
> **Hardware Status — AutoRig XL Bench-Tested (Minus 4-LED Ring); Compact & 4-LED Ring Pending:** **AutoRig XL (motorized dual-stepper build, minus the optional 4-LED ring)** has been **physically built and bench-tested** as an early prototype (v2 mechanical refinements in progress). **AutoRig Compact (202 mm)** and the **optional 4-LED photometric stereo ring** are CAD-verified (`0.000 mm³` collision) and simulated, **not yet physically bench-tested.** Always verify buck voltages/`Vref` with a multimeter and test elevation direction (`Test -2° Probe`) with **no phone mounted** before first homing.

> **Print & tape this card (and the permanent QR sticker from `https://<your-mac>.local:8443/api/bench-qr`) right beside the Lazy Susan.** Anyone at the workbench can scan a part end-to-end with just an iPhone and one press of the physical Start-Scan button.

---

## One-Time Setup (5 Minutes, Done Once)

1. **Start OrbitScan Studio on Your Mac**: Run `./start_orbitscan.sh` (or install the optional always-on macOS LaunchAgent via `tools/service/install_service.sh`) so your Mac stays ready on port `8443`. Pick your **Target 3D Printer** in the sidebar and click **★ Set Default** so every finished scan automatically checks flat & 45° diagonal print-bed fit.
2. **Connect Your iPhone (USB-C Direct or Wi-Fi Home Screen)**:
   - **Wi-Fi Bench Mode:** Scan the Studio QR code (direct LAN IP) or open `https://<your-mac>.local:8443/phone` in Safari → tap **Share → Add to Home Screen** (`OrbitScan`). *(Accept the local self-signed HTTPS warning once on first visit.)*
   - **Apple Silicon USB-C Direct Tether:** Plug your iPhone into your Mac via USB-C and use the auto-detected **USB-C Direct** link in OrbitScan Studio for zero-congestion transfers (see [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md)).
   - **No Motorized Rig Yet?** Start right away in **Handheld (No-Mat)** mode or print a **manual turntable kit** with nothing to buy: [standard](cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md) (934 g) or [XL](cad/print_plates/xl_manual_zero_hw/PRINT_GUIDE.md) (2.8 kg). Both have a phone arm that locks at 15°, 30°, 45° and 60°, and you can add motors later with an **upgrade kit** that has only the extra parts.
3. **Connect the Motorized Lazy Susan (Zero-Code Wi-Fi Setup)**:
   - Complete the pre-wiring multimeter voltage checks in [`docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md`](docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md) first!
   - On first boot (or anytime you **hold the physical Start-Scan button for `≥ 2 s` while powering on**), join the WPA2 **`OrbitScan-Rig-Setup`** Wi-Fi network from your phone (setup password printed on serial), open `http://192.168.4.1`, and enter your local Wi-Fi credentials, motor type (`28BYJ-48` or `NEMA17`), and elevation drive (**`Compact Servo 1:1`** or **`AutoRig XL Planetary NEMA 17 · MG20 20:1`**).
   - Thereafter, the rig automatically connects to Wi-Fi in ~4 seconds as `orbitscan-rig.local` (or click **Auto-Discover LAN Rigs** in the Connection Panel!).
4. **First-Home Elevation Direction Check (AutoRig XL — No Phone Mounted!):**
   - **Before your very first home (or after re-wiring the tilt stepper):** keep your iPhone **out of the cradle** and keep one hand near Stop / 12 V power.
   - In the **Arm Home Required** banner, tap **`Test -2° Probe`** *(or send `POST /api/rig/jog {"arm_probe_deg": -2.0}`)* and watch the yoke arm carefully: it should tilt **DOWN toward the `15.0°` `KW11-3Z` home microswitch**.
   - **Moves UP instead of DOWN?** Either power off and swap one motor coil pair, OR toggle **"Invert Elevation Direction"** (`elev_dir_invert`) in Connections / SoftAP `/setup` — then re-test `-2° Probe`.
   - Once `-2°` moves **DOWN**, tap **`Home Arm Now`** (the first seek after boot or any drive change runs gently at `3°/s`). Thereafter, Auto-Scan automatically homes against the 15° microswitch before sweeping!
5. **Optional iPhone Push Alerts**: Tap **Alerts** in OrbitScan Studio, enter a private `ntfy.sh` topic, and subscribe to that same topic in the free **ntfy** iOS app so your phone buzzes whenever a scan or connected extension finishes.

---

## Every New Part — 4 Simple Steps (Workbench, iPhone Only)

### Step 1 · Prep the Part (30 seconds)
- Place the plastic part in the **center of the printed ArUco calibration mat** on the Lazy Susan platter:
  - **AutoRig XL (up to 450 mm parts):** Tape the **3×3 Tiled Letter/A4 `xl_450` mat** (or `540×540 mm` Poster PDF) smoothly onto the Ø520 mm platter using the blue alignment crosshairs, and mount your iPhone in **Landscape** in the XL cradle.
  - **AutoRig Compact (up to 110 mm parts):** Clip the `standard` or `macro` mat flat onto the 202 mm platter.
  - **Printed the built-in multi-color platter?** Skip the paper mat. The markers are already in the platter.
- **Glossy, clear, or pitch-black plastic?** Give it a quick light mist of washable dry shampoo (or AESUB Blue vanishing spray) so reflections disappear.
- Stick the base down lightly with **blue painter's tape** or **Blu-Tack** so it never shifts while spinning.
- **Part hard to see or unsteady?** Put paper, cardboard, a block or a roll under it, in a color that clearly differs from the part. Studio leaves it out of the model, or asks when it isn't sure.
- Turn on the **cross-polarized LED ring light** (make sure the clip-on 52 mm CPL filter on your iPhone is rotated 90° so glossy glare vanishes).

### Step 2 · Open OrbitScan on Your iPhone (10 seconds)
- Tap the **OrbitScan** icon on your iPhone Home Screen *(or scan the permanent QR sticker taped to the Lazy Susan base)*.
- Enter a **Part Name** *(e.g. `Mounting Bracket v2`)*, pick the matching **Scan Mode / Mat Preset** (`Handheld`, `Standard Mat`, `XL Large Parts`, or `Macro Mat`), and tap **`Start Bench Scan`**.
- Confirm the Connection badge shows **`Btn Armed`** (auto-discovered over your LAN).

### Step 3 · Mount & Press the Physical Start-Scan Button (Hands-Free!)
- Slide your iPhone into the U-yoke cradle and loop the silicone retention bands over the corners.
- **Press the physical Start-Scan push button** right on top of the electronics pod *(or tap **Start Motorized 360° Scan** on screen)*!
  - **Short press (`< 1.2 s`)**: kicks off the automated multi-elevation 360° sweep with a confirmation chime & toast.
  - **Long press (`≥ 1.5 s`)**: emergency stop — immediately halts motion safely (on AutoRig XL planetary stepper, keeps holding torque energized so the 415 mm arm never drops!).
- The AutoRig automatically sweeps the **Low (`18°`), Mid (`38°`), and High (`58°`)** elevation rings `360°` (18 photos each), pauses to eliminate vibration, captures crisp shots, retries blurry frames, and parks when finished.
  - *(Using a manual turntable? Tap **Capture Photo** as you rotate across the Low, Mid, and High rings guided by the 3-Ring Radar, then tap **`Finish & Build →`**!)*

### Step 4 · Walk Away → Download Print-Ready STL!
- The moment capture completes, **Zero-Touch Autopilot** takes over on your Mac:
  1. **Apple Silicon GPU Photogrammetry + ArUco Metrology** builds a true-millimeter `calibrated_part_mm.stl` (target metrology accuracy `±0.1–0.3 mm` in synthetic benchmarks).
  2. **CAD Feature Cleanup** smooths noise and snaps flat mounting faces (`print_ready_cad_mm.stl`). It leaves screw holes as scanned.
  3. **Optional Extensions** *(if configured via `ORBITSCAN_EXTENSION_URLS` — see [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md))* can automatically hand off the cleaned STL + verified mm dimensions to your downstream slicer, print-farm, or custom automation workflow.
- Open the finished session on your Mac or phone, verify key dimensions with the **3D Measure (mm) Caliper Tool**, and download `print_ready_cad_mm.stl` directly into your slicer!
