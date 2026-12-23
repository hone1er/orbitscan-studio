# OrbitScan Canonical iOS Telemetry Contract

> **License:** `AGPL-3.0-or-later` · **Reference Snapshots:** `orbitscan-ios` `main @ 8e3511a` · `orbitscan-studio` `main @ 13e3c52` (incl. `ae4e27d`)

This document specifies the **exact** on-the-wire telemetry, orientation, LiDAR depth, and azimuth conventions emitted by the native iOS companion app (`orbitscan-ios`) and consumed by OrbitScan Studio (`backend/server.py`, `backend/vision_pipeline.py`, and `swift-engine/Sources/OrbitScanEngine/main.swift`).

> **Backend Architecture Note:** Handheld photogrammetry ingestion, EXIF/depth sidecar staging, and IMU coverage radar live in `backend/server.py`, `backend/vision_pipeline.py`, and `swift-engine/Sources/OrbitScanEngine/main.swift` (verified by `tests/test_handheld_photogrammetry.py` and `tests/test_ios_telemetry_contract.py`). There is no standalone `backend/handheld_photogrammetry.py` module.

---

## 1. Multipart Upload Schema (`POST /api/sessions/{sessionId}/upload`)

Emitted by `orbitscan-ios/Sources/OrbitSyncManager.swift` & `Sources/UploadQueue.swift`:

| Field | Kind | Format / Example | Notes |
|---|---|---|---|
| `file` | File | `{shotId}.heic` (`image/heic`) or `{shotId}.dng` | Primary capture photo carrying camera EXIF orientation (tag `274`) |
| `depth_file` | File *(opt)* | `{shotId}_depth.bin` (`application/octet-stream`) | Tightly packed row-major IEEE 754 `<f4` (Float32 meters), native sensor dimensions |
| `upload_id` | Form | Lowercase UUID | Idempotency key injected by `UploadQueue.writeBody` |
| `camera_role` | Form | `"single"` | Single-iPhone capture role |
| `pair_id` | Form | `shotId` | Shot identifier linking photo + depth sidecar |
| `device_name` | Form | `"{UIDevice.name} (Native)"` | Display device label |
| `capture_skew_ms` | Form | `"%.2f"` | Capture-to-schedule skew in milliseconds |
| `motion_meta` | Form (JSON) | `MotionTelemetry` JSON object | Always present when CoreMotion is active |
| `camera_meta` | Form (JSON) | Camera exposure/lens JSON | `iso`, `shutter_s`, `focus_lens_position`, `sensor_mode`, `pro_raw`, `lidar_available`, `resolution`, `zoom_factor`, `lens` |
| `depth_meta` | Form (JSON, *opt*) | `width`, `height`, `is_filtered`, `accuracy` + `MotionTelemetry` keys | Written verbatim by Studio to `{stem}_depth.json` |

---

## 2. Gravity Vector, Attitude & Elevation Sign Conventions

Captured by `CMMotionManager` in `Sources/PrecisionCameraController.swift` using reference frame **`.xArbitraryZVertical`** at `0.06 s` cadence:

| Field | Formula / Range | Coordinate Frame & Sign Convention |
|---|---|---|
| `gravity` | `[round(g.x, 4), round(g.y, 4), round(g.z, 4)]` | Unit vector in **iOS device axes** pointing along gravity (`~1.0 g`): `+X` = right edge of portrait screen, `+Y` = top edge of portrait screen, `+Z` = out of screen toward user.<br>• **Portrait upright** (rear camera horizontal): `[0.0, -1.0, 0.0]`<br>• **Landscape-Left** (USB-C / home indicator on right): `[-1.0, 0.0, 0.0]`<br>• **Landscape-Right** (USB-C / home indicator on left): `[+1.0, 0.0, 0.0]`<br>• **Flat screen-up** (rear camera pointing straight down): `[0.0, 0.0, -1.0]` |
| `pitch_deg` | `round(dm.attitude.pitch * 180 / π, 2)` | Raw CoreMotion attitude around device `+X` axis (NOT horizon-adjusted) |
| `roll_deg` | `round(dm.attitude.roll * 180 / π, 2)` | Raw CoreMotion attitude around device `+Y` axis (NOT horizon-adjusted; `CameraFraming.Horizon.rollDeg` is UI-only and not sent) |
| `yaw_deg` | `round(dm.attitude.yaw * 180 / π, 2)` | Raw CoreMotion attitude around world `+Z` axis |
| `tilt_elevation_deg` | `Int(round(asin(clamp(|g.z|, 0, 1)) * 180 / π))` | Unsigned integer `[0, 90]`: `0°` = horizontal / level horizon, `90°` = pointing straight down (or straight up). Consumed by `backend/vision_pipeline.py:_phone_motion_elevation_deg` (clamped `[0, 90]`, fallback `abs(pitch_deg)`). |

---

## 3. EXIF Orientation Codes (Tag `274` / `kCGImagePropertyOrientation`)

`orbitscan-ios` sets `photoOutput.connection(with: .video)?.videoRotationAngle = coordinator.videoRotationAngleForHorizonLevelCapture` via `AVCaptureDevice.RotationCoordinator` (rather than legacy `UIDeviceOrientation` / `AVCaptureVideoOrientation`):

| Physical Hold | `videoRotationAngle` | EXIF Tag `274` | `CGImagePropertyOrientation` | Raw Sensor (`4:3`) | Upright Display (`4:3`) |
|---|---:|---:|---|---|---|
| **Portrait Upright** | `90°` | **`6`** | `.right` (90° CW) | `4032 × 3024` | `3024 × 4032` |
| **Landscape-Left** *(home/USB-C right)* | `0°` | **`1`** | `.up` (0°) | `4032 × 3024` | `4032 × 3024` |
| **Landscape-Right** *(home/USB-C left)* | `180°` | **`3`** | `.down` (180°) | `4032 × 3024` | `4032 × 3024` |
| **Portrait Upside-Down** | `270°` | **`8`** | `.left` (270° CW) | `4032 × 3024` | `3024 × 4032` |

- `backend/server.py:_photo_exif_orientation(path)` reads `im.info.get("original_orientation") or im.getexif().get(274) or 1` (handling `pillow-heif`, which auto-rotates HEIC pixels upright on open while preserving the camera's EXIF tag in `original_orientation`).

---

## 4. LiDAR Depth Map Dimensions & Rotation Convention (`ae4e27d`)

1. **iOS Capture (`PrecisionCameraController.extractFloat32Depth`):**
   - Converts `AVDepthData` to `kCVPixelFormatType_DepthFloat32` (`<f4`, little-endian meters, row-major tightly packed with `bytesPerRow` padding stripped).
   - `depthDataOutput` does **not** set `videoRotationAngle`; `depth_file` is always stored in **native unrotated landscape sensor dimensions** (e.g., `768 × 576` or `128 × 96`, where `width > height`).
   - `depth_meta` contains `width`, `height`, `is_filtered` (`bool`), `accuracy` (`"absolute"` | `"relative"`), plus all `MotionTelemetry` keys. It does **not** currently emit an `orientation` field.
2. **Studio Staging (`backend/server.py:_stage_depth_sidecar`, commit `ae4e27d`):**
   - When Studio passes the original photo through untouched (`turned_upright=False`), `{stem}_depth.bin` and `{stem}_depth.json` are hardlinked/copied directly.
   - When Studio transforms the photo into an upright pixel buffer (`turned_upright=True`, e.g., undistort or low-light enhance), the output JPEG loses the camera's original EXIF tag `274`. `_stage_depth_sidecar` writes a **new** staged `{stem}_depth.json` (never mutating the original via hardlink) with `"orientation": _photo_exif_orientation(src)` injected.
3. **RealityKit Engine (`swift-engine/Sources/OrbitScanEngine/main.swift:loadDepthFloat32PixelBuffer`):**
   - Loads upright photo pixels (`kCGImageSourceCreateThumbnailWithTransform: true`) and resolves `orientation = meta.orientation ?? exifOrientation`.
   - Checks aspect match `|((depthW / depthH) / (imgW / imgH)) - 1.0| < 0.02`.
   - If `orientation ∈ {5, 6, 7, 8}` and raw depth already matches the upright photo aspect (while swapped does not), forces `orientation = 1`.
   - Otherwise rotates/flips the Float32 depth buffer according to EXIF `2..8` (swapping `outW`/`outH` for `5..8`).
   - If aspect ratio still fails `< 2%` tolerance, drops depth for that frame and emits a non-fatal mismatch notice.

---

## 5. `camera_azimuth_deg` Zero-Point & Rotation Direction

Computed in `Sources/PrecisionCameraController.swift` from `dm.attitude.rotationMatrix`:

```swift
let sign = (activeLens == .front) ? 1.0 : -1.0
let camX = sign * r.m13
let camY = sign * r.m23
let az = hypot(camX, camY) >= 0.08
    ? (atan2(camY, camX) * 180.0 / .pi + 360.0).truncatingRemainder(dividingBy: 360.0)
    : previousCameraAzimuthDeg
```

- **Zero-point (`0°`):** Arbitrary `+X` axis of CoreMotion `.xArbitraryZVertical` initialized when motion updates start (**not** magnetic/true north).
- **Range & Direction:** `[0.0, 360.0)` increasing **counter-clockwise (CCW)** when viewed from above (`+Z` looking down). Holds the previous value within `~4.6°` of zenith/nadir (`hypot(camX, camY) < 0.08`).
- **Studio Coverage Radar (`backend/vision_pipeline.py:_extract_frame_radar_pose` & `compute_coverage_radar`):**
  - Anchors `base_yaw` to the first phone-sensor frame's `camera_azimuth_deg` (fallback `yaw_deg`).
  - Converts CCW CoreMotion azimuth to **clockwise (CW)** turntable-style sector angle via:
    ```python
    relative_azimuth_deg = (base_yaw - az_raw) % 360.0
    ```
  - Walking clockwise around a stationary part decreases `camera_azimuth_deg` (`base_yaw - az_raw` increases `0° → 90° → 180° → 270°`).

---

## 6. Shared Canonical Fixture JSON Schema (Cross-Repo)

Both `orbitscan-ios` and `orbitscan-studio` (`tests/test_ios_telemetry_contract.py`) share this canonical fixture format for validating orientation, depth sidecar staging, and radar azimuth math:

```json
{
  "fixture_version": 1,
  "cases": [
    {
      "name": "portrait_upright",
      "exif_orientation": 6,
      "video_rotation_angle": 90,
      "photo_sensor_size": [1280, 960],
      "photo_upright_size": [960, 1280],
      "depth_meta": {
        "width": 128,
        "height": 96,
        "is_filtered": true,
        "accuracy": "absolute",
        "gravity": [0.0, -0.866, -0.5],
        "pitch_deg": 60.0,
        "roll_deg": 0.0,
        "yaw_deg": 120.0,
        "camera_azimuth_deg": 120.0,
        "tilt_elevation_deg": 30
      },
      "expected_staged_orientation_when_turned_upright": 6,
      "expected_elevation_deg": 30.0
    },
    {
      "name": "landscape_left",
      "exif_orientation": 1,
      "video_rotation_angle": 0,
      "photo_sensor_size": [1280, 960],
      "photo_upright_size": [1280, 960],
      "depth_meta": {
        "width": 128,
        "height": 96,
        "is_filtered": true,
        "accuracy": "absolute",
        "gravity": [-0.866, 0.0, -0.5],
        "pitch_deg": 0.0,
        "roll_deg": -60.0,
        "yaw_deg": 30.0,
        "camera_azimuth_deg": 30.0,
        "tilt_elevation_deg": 30
      },
      "expected_staged_orientation_when_turned_upright": 1,
      "expected_elevation_deg": 30.0
    },
    {
      "name": "landscape_right",
      "exif_orientation": 3,
      "video_rotation_angle": 180,
      "photo_sensor_size": [1280, 960],
      "photo_upright_size": [1280, 960],
      "depth_meta": {
        "width": 128,
        "height": 96,
        "is_filtered": true,
        "accuracy": "absolute",
        "gravity": [0.866, 0.0, -0.5],
        "pitch_deg": 0.0,
        "roll_deg": 60.0,
        "yaw_deg": 300.0,
        "camera_azimuth_deg": 300.0,
        "tilt_elevation_deg": 30
      },
      "expected_staged_orientation_when_turned_upright": 3,
      "expected_elevation_deg": 30.0
    }
  ]
}
```

---

## 7. Known Cross-Repo Mismatches & Phase 2 Follow-Ups (Observed Read-Only)

1. **`gravity` list dropped by `_parse_frame_meta` (`backend/server.py`):** `orbitscan-ios` sends `"gravity": [gx, gy, gz]` inside `motion_meta`, but `_parse_frame_meta` only preserves scalar `bool` / `int` / `float` / `str` values and silently drops lists. Currently `gravity` survives **only** in `{stem}_depth.json` (written verbatim), so non-LiDAR sessions lose gravity telemetry.
2. **Missing explicit `orientation` in iOS `depth_meta`:** `extractFloat32Depth` omits `orientation` / `captureRotationAngle`. Studio/RealityKit infers rotation strictly from the photo's EXIF tag `274`. If any iOS codec delivers pre-rotated portrait pixels (`EXIF=1`, `w < h`) alongside unrotated landscape depth (`w > h`), RealityKit fails the 2% aspect check and drops depth for that frame.
3. **Unsigned `tilt_elevation_deg`:** `abs(g.z)` folds upward-looking (`g.z > 0`) and downward-looking (`g.z < 0`) views into `[0, 90]`, which works for overhead scans but loses underside hemisphere sign (recoverable once `gravity[2]` is preserved in `motion_meta`).
4. **Raw `pitch_deg`/`roll_deg` vs UI horizon:** `motion_meta.roll_deg` is raw CoreMotion device roll (e.g., `±60°..±90°` in landscape), whereas the iOS HUD displays horizon-adjusted `CameraFraming.Horizon.rollDeg`.
