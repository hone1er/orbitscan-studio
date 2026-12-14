# Contributing to OrbitScan Studio

Thank you for helping make **OrbitScan Studio** and the **AutoRig v3.0 Studio Edition** motorized scanner better for makers, engineers, and reverse-engineering hobbyists everywhere!

---

## Code of Conduct

All participants are expected to uphold our [Code of Conduct](CODE_OF_CONDUCT.md).

---

## Tri-License Open-Source Structure & SPDX Headers

OrbitScan uses strong reciprocal copyleft for Studio software and hardware, plus file-level copyleft (`MPL-2.0`) for the standalone native iOS companion app so it stays 100% open source *and* Apple App Store compatible:

- **Studio Software, Extensions, MCP Tools & ESP32 Firmware** (`backend/`, `frontend/`, `extensions/`, `bin/`, `swift-engine/`, `firmware/`, `tools/`, `tests/`): licensed under **GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)** — see [LICENSE](LICENSE). Include `# SPDX-License-Identifier: AGPL-3.0-or-later` (or `// SPDX-License-Identifier: AGPL-3.0-or-later`) at the top of new source files.
- **Hardware CAD, STLs, Calibration Mats & Wiring Schematics** (`cad/`, `docs/wiring/`, `assets/calibration_mats/`, `HIGH_PRECISION_BUILD_PARTS.md`): licensed under **CERN Open Hardware Licence Version 2 — Strongly Reciprocal (`CERN-OHL-S-2.0`)** — see [HARDWARE_LICENSE](HARDWARE_LICENSE). Include `# SPDX-License-Identifier: CERN-OHL-S-2.0` at the top of new CAD/wiring generator scripts.
- **Native iOS Companion App** ([`https://github.com/hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios)): maintained in a separate repository under **Mozilla Public License 2.0 (`MPL-2.0`)** — see [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md).

By submitting a pull request to this repository, you agree that your contributions are licensed under the corresponding license above.

---

## Development Setup

### Prerequisites
- **macOS (Apple Silicon recommended)** for native `RealityKit.PhotogrammetrySession` reconstruction (`swift-engine`), or **Linux / macOS** for backend API, metrology, extensions, CAD generation, and test suite work.
- **Python 3.11+** (CI tests Python 3.11 & 3.12)
- **Node.js 18+** (optional, for syntax-checking inline frontend JS)
- **PlatformIO CLI** (optional, for compiling ESP32 firmware in `firmware/esp32_orbitscan_rig/`)
- **OpenSCAD** (optional, for re-rendering CAD studio previews)

### Quick Dev Environment

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install pytest ruff==0.17.7
cp .env.example .env
```

Run the backend server locally:

```bash
./start_orbitscan.sh
```

Run the test suite and linter:

```bash
pytest -v
ruff check backend tests cad tools extensions docs/wiring bin
```

Validate inline frontend JavaScript (requires Node.js):

```bash
python3 - <<'PY'
import re, subprocess, tempfile
for page in ("frontend/index.html", "frontend/phone.html", "docs/wiring/wiring_viewer.html"):
    html = open(page, encoding="utf-8").read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
    for idx, src in enumerate(scripts):
        if not src.strip():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(src)
            path = f.name
        subprocess.run(["node", "--check", path], check=True)
print("Frontend inline JS OK")
PY
```

---

## Building Extensions (`docs/EXTENSIONS.md`)

Want to integrate OrbitScan with a slicer, print farm, CAD script, or e-commerce workflow? Keep core OrbitScan vendor-neutral and build an HTTP extension using the open contract in [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md) (see [`extensions/webhook_example/`](extensions/webhook_example/) for a working starter).

---

## Hardware & CAD Contributions (`cad/`, `docs/wiring/`)

If you modify `cad/motorized_rig/generate_motorized_rig.py`:

1. Regenerate all STLs and verify the automated geometry audit passes with `"status": "PASS"`, `0.000 mm³` kinematic collisions, and every part within `212 × 212 mm` (standard 220 mm bed):
   ```bash
   python cad/motorized_rig/generate_motorized_rig.py
   ```
2. Ensure `cad/motorized_rig/build_manifest.json` contains **only relative repository paths** (never absolute local home paths).
3. Update `cad/motorized_rig/BOM_AND_WIRING.md`, `HIGH_PRECISION_BUILD_PARTS.md`, and `docs/wiring/` if fasteners, filament weights, or GPIO assignments change.
4. Keep all parts **100% support-free** for standard FDM printing.

---

## ESP32 Firmware Contributions (`firmware/`)

- **Never commit Wi-Fi credentials or tokens.** Always keep `firmware/esp32_orbitscan_rig/include/secrets.h` untracked (it is in `.gitignore`) and update `secrets.h.example` instead.
- Preserve safety invariants: keep TMC2209 `EN` on dedicated `GPIO 23` driven `HIGH` first in `setup()`, default LEDs `OFF` at boot, keep `POST /stop` open as an e-stop, and preserve WPA2 boot-button `OrbitScan-Rig-Setup` provisioning.

---

## Privacy, PII & Secret Hygiene

CI automatically rejects pull requests containing personal absolute home-directory paths, private hostnames, hardcoded LAN IPs, Wi-Fi credentials, or TLS private keys. Always use relative paths and `ORBITSCAN_*` environment variables (documented in `.env.example`).

---

## Pull Request Checklist

1. Fork the repository and create a focused feature/fix branch from `main`.
2. Add or update unit tests in `tests/` covering your change.
3. Run `pytest -v` and `ruff check backend tests cad tools extensions docs/wiring bin`.
4. Confirm zero PII, personal paths, or secrets appear in `git diff`.
5. Fill out `.github/PULL_REQUEST_TEMPLATE.md` clearly (attach screenshots or STL renders for UI/CAD changes).
