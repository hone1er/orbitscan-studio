# Bambu Studio & 3D Printer Slicer Connector

First-party open-source OrbitScan Studio extension that bridges calibrated millimeter scans, parametric CAD outputs, and pre-packed AutoRig `.3mf` plates directly to **Bambu Studio**, **OrcaSlicer**, or **PrusaSlicer**.

## Quick Start

1. Start the local connector (binds strictly to `127.0.0.1:8520`):
   ```bash
   .venv/bin/python extensions/bambu_studio/server.py
   ```
2. Connect it to **OrbitScan Studio**:
   - Either add `http://127.0.0.1:8520` inside the **Extensions** tab, **or**
   - Launch OrbitScan Studio with:
     ```bash
     export ORBITSCAN_EXTENSION_URLS="http://127.0.0.1:8520"
     ```
3. In OrbitScan Studio's **Extensions** tab, pick your printer preset (`Bambu Lab H2D / H2C`, `X1C / P1S`, `A1`, `A1 Mini`, or `Generic 220×220`), filament (`PETG`, `PLA`, `PETG-CF`, `ASA`, `TPU`), layer height, walls, and gyroid infill, then click **Run** to stage and open the model straight in Bambu Studio!

## Supported Slicers (Auto-Detected)

| Slicer | macOS Detection | Linux / PATH Detection |
| --- | --- | --- |
| **Bambu Studio** | `/Applications/BambuStudio.app` | `bambu-studio` / `BambuStudio` |
| **OrcaSlicer** | `/Applications/OrcaSlicer.app` | `orca-slicer` / `OrcaSlicer` |
| **PrusaSlicer** | `/Applications/PrusaSlicer.app` | `prusa-slicer` / `PrusaSlicer` |

## Optional Bambu LAN-Mode Configuration

If you configure your Bambu printer in LAN-Only Mode, set credentials strictly via local environment variables (never committed to git and never accepted over HTTP):

```bash
export BAMBU_LAN_HOST="192.168.1.50"        # Your printer's local IP
export BAMBU_LAN_SERIAL="01P00A000000000"   # Printer serial number
export BAMBU_LAN_ACCESS_CODE="12345678"     # 8-digit LAN access code
```

Check `/status` to verify detected slicers and whether LAN-mode env vars are set (access codes are never echoed).

## Security

- Binds strictly to `127.0.0.1` by default.
- Launches only allowlisted, locally installed slicer apps using `subprocess.Popen(..., shell=False)` (never arbitrary user-supplied commands).
- Enforces path confinement inside `_slicer_jobs/`, a 120 MB upload cap, and `Content-Disposition: attachment` + `X-Content-Type-Options: nosniff` on served artifacts.

## License

GNU Affero General Public License v3.0 (`AGPL-3.0-or-later`).
