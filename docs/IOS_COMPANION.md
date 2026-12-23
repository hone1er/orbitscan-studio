# OrbitScan Native iOS Companion App (`orbitscan-ios`)

OrbitScan Studio works with your iPhone in **two complementary ways** — choose whichever fits your workflow:

| Capture Mode | Install Required? | License | Key Capabilities |
|---|---|---|---|
| **Native iOS Companion App** ([`hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios)) | Build with Xcode (TestFlight planned) | **MPL-2.0** *(App Store compatible)* | Full **48 MP HEIF** capture (with ProRAW-paired HEIC upload), manual **ISO / shutter / focus / white-balance lock**, photos kept on the phone until Studio has them, optional **live view** on your Mac, optional **LiDAR depth maps** (`AVDepthData`), a bubble level, QR & `.local`/LAN IP/USB-C pairing, and WebSocket AutoRig shutter sync |
| **Instant Mobile Safari (`/phone`)** *(built into OrbitScan Studio)* | **Zero install!** | **AGPL-3.0-or-later** | Open `https://<lan-ip-or-usb-ip>:8443/phone` (or `.local`) on any iPhone, add to Home Screen, Handheld or 3-Ring Tilt HUD, live AutoRig XL/Compact connection, and 1-press physical Start-Scan button sync |

> Need help pairing over **Apple Silicon USB-C Direct Tether** or local Wi-Fi? See [**`docs/SETUP_GUIDE.md`**](SETUP_GUIDE.md).

---

## Why `orbitscan-ios` Lives in a Separate MPL-2.0 Repository

Apple's App Store Terms of Service are incompatible with strong copyleft licenses like GNU AGPLv3. To keep **100% of the Swift source code genuinely open source** while enabling clean **TestFlight and Apple App Store distribution**, the native SwiftUI companion app lives in its own dedicated repository:

- **Repository:** [**`https://github.com/hone1er/orbitscan-ios`**](https://github.com/hone1er/orbitscan-ios)
- **License:** **Mozilla Public License 2.0 (`MPL-2.0`)** — file-level weak copyleft that ensures modifications to any `.swift` source file remain open source while staying 100% compatible with Apple's App Store distribution model.

---

## Key Features of `orbitscan-ios`

1. **48 MP HEIF (and ProRAW-Paired HEIC) Precision Capture:** Uses `AVCapturePhotoOutput` with manual hardware lock & sliders over **ISO, shutter speed, lens focus position, and AE/WB white-balance lock**, plus **3× macro focus bracketing** and remote torch control so exposure never flickers across a 360° turntable rotation. *(When ProRAW is toggled on, the app uploads the Studio-compatible paired 48 MP HEIC cleanly.)*
2. **Durable Upload Retry Queue (Photos Are Never Lost):** Every photo is saved on the iPhone first and deleted only after Studio confirms receipt. If the connection drops you can keep shooting; the retry queue reconnects automatically and uploads pending frames without duplicates, with structured WebSocket close-reason logging for diagnostics.
3. **Follows the Open Project:** Photos go to the project that is open in Studio. Photos already taken stay with the project they were taken for.
4. **Live View (Optional):** Turn it on in Studio or on the iPhone to see a small preview on your Mac while framing. Photos are still taken at full quality.
5. **Optional LiDAR Depth Maps (`depth_meta.orientation`):** Sends `AVDepthData` alongside `depth_meta.orientation` metadata on iPhones that support it so Studio rotates depth maps to match photo orientation. Off by default, because iOS limits photos to 12 MP while depth is attached.
6. **Bubble Level & Orientation Telemetry (`CMMotionManager`):** Shows tilt while you shoot and sends gravity, pitch, and roll metadata with each photo — see [`docs/IOS_TELEMETRY_CONTRACT.md`](IOS_TELEMETRY_CONTRACT.md) for the exact payload schema.
7. **Zero-Friction LAN Pairing & Discovery:**
   - **QR Code Pairing & `.local` / LAN IP Entry (Ready Immediately):** Scan the OrbitScan Studio QR code directly inside the app (or enter `https://<your-mac>.local:8443` / your LAN IP) to pair immediately over HTTPS on your local network. Paired devices use revocable device tokens with CAD execution (`allow_cad_exec`) **OFF by default** until enabled from Studio on your Mac.
   - **Bonjour / mDNS Discovery (`_orbitscan._tcp`):** OrbitScan Studio advertises `_orbitscan._tcp` on the local network and `orbitscan-ios` includes a built-in `NWBrowser` listener for one-tap LAN discovery alongside QR and direct IP entry.
   - **Safe Local TLS Trust:** Uses `NSAllowsLocalNetworking` (never `NSAllowsArbitraryLoads`), enforces `https://` on verified local LAN/mDNS hosts only, and requires explicit **SHA-256 leaf certificate pinning** or **interactive user-confirmed Trust-On-First-Use (TOFU)** (with fingerprint-change warnings) — never blind trust.
8. **TestFlight & App Store Readiness (`8c7da7f`):** Includes `PrivacyInfo.xcprivacy` and `TESTFLIGHT_CHECKLIST.md` in `orbitscan-ios` for clean TestFlight submission alongside full AutoRig Compact/XL and auth compatibility.

---

## Building from Source (Beta / WIP)

> [!NOTE]
> `orbitscan-ios` is currently in active open-source alpha/beta alongside OrbitScan Studio v0.2. Always test new builds on a workbench before relying on unattended motorized sweeps.

```bash
git clone https://github.com/hone1er/orbitscan-ios.git
cd orbitscan-ios
xcodegen generate   # generates the Xcode project from project.yml
open OrbitScanCompanion.xcodeproj
```

Select your Apple Developer signing team (`DEVELOPMENT_TEAM`), connect your iPhone, and run on-device (camera, LiDAR, and motion sensors require a physical iPhone).
