# OrbitScan Native iOS Companion App (`orbitscan-ios`)

OrbitScan Studio works with your iPhone in **two complementary ways** — choose whichever fits your workflow:

| Capture Mode | Install Required? | License | Key Capabilities |
|---|---|---|---|
| **Native iOS Companion App** ([`hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios)) | Xcode / TestFlight | **MPL-2.0** *(App Store compatible)* | Full **48 MP HEIF** capture (with ProRAW-paired HEIC upload), manual **ISO / shutter / focus / white-balance lock**, optional **LiDAR depth maps** (`AVDepthData`), **`CMMotionManager` gravity/pitch/roll metadata**, QR & `.local`/LAN IP/USB-C pairing (plus Bonjour browser), and WebSocket AutoRig shutter sync |
| **Instant Mobile Safari (`/phone`)** *(built into OrbitScan Studio)* | **Zero install!** | **AGPL-3.0-or-later** | Open `https://<lan-ip-or-usb-ip>:8443/phone` (or `.local`) on any iPhone, add to Home Screen, Handheld or 3-Ring Tilt HUD, live AutoRig XL/Compact connection, and 1-press physical Start-Scan button sync |

> Need help pairing over **Apple Silicon USB-C Direct Tether** or local Wi-Fi? See [**`docs/SETUP_GUIDE.md`**](SETUP_GUIDE.md).

---

## Why `orbitscan-ios` Lives in a Separate MPL-2.0 Repository

Apple's App Store Terms of Service are incompatible with strong copyleft licenses like GNU AGPLv3. To keep **100% of the Swift source code genuinely open source** while enabling clean **TestFlight and Apple App Store distribution**, the native SwiftUI companion app lives in its own dedicated repository:

- **Repository:** [**`https://github.com/hone1er/orbitscan-ios`**](https://github.com/hone1er/orbitscan-ios)
- **License:** **Mozilla Public License 2.0 (`MPL-2.0`)** — file-level weak copyleft that ensures modifications to any `.swift` source file remain open source while staying 100% compatible with Apple's App Store distribution model.

---

## Key Features of `orbitscan-ios`

1. **48 MP HEIF (and ProRAW-Paired HEIC) Precision Capture:** Uses `AVCapturePhotoOutput` with manual hardware lock & sliders over **ISO, shutter speed, lens focus position, and white balance**, plus **3× macro focus bracketing** and remote torch control so exposure never flickers across a 360° turntable rotation. *(When ProRAW is toggled on, the app uploads the Studio-compatible paired 48 MP HEIC cleanly.)*
2. **Optional LiDAR Depth Maps:** Captures `AVCaptureDepthDataOutput` / `AVDepthData` alongside RGB frames on Pro iPhones (gracefully optional on non-LiDAR devices).
3. **Device Orientation Telemetry (`CMMotionManager`):** Attaches gravity, pitch, and roll metadata to each uploaded frame to improve camera-pose initialization and elevation-ring tracking.
4. **Zero-Friction LAN Pairing & Discovery:**
   - **QR Code Pairing & `.local` / LAN IP Entry (Ready Immediately):** Scan the OrbitScan Studio QR code directly inside the app (or enter `https://<your-mac>.local:8443` / your LAN IP) to pair immediately over HTTPS on your local network.
   - **Bonjour / mDNS Browser (`NWBrowser`):** Includes a built-in Bonjour browser listening for `_orbitscan._tcp` and `_https._tcp` services, ready for mDNS-advertised OrbitScan servers on your LAN.
   - **Safe Local TLS Trust:** Uses `NSAllowsLocalNetworking` (never `NSAllowsArbitraryLoads`), enforces `https://` on verified local LAN/mDNS hosts only, and requires explicit **SHA-256 leaf certificate pinning** or **interactive user-confirmed Trust-On-First-Use (TOFU)** (with fingerprint-change warnings) — never blind trust.
5. **Full AutoRig & Auth Compatibility:** Speaks OrbitScan Studio's `/api/auth/session` cookie/token auth, session frame upload endpoints, and WebSocket remote shutter triggers seamlessly across Manual Lazy Susan, AutoRig Compact, and AutoRig XL.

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
