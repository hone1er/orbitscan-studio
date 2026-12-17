# Contributing to OrbitScan Studio

Thank you for helping make **OrbitScan Studio** (handheld & calibrated photogrammetry, AI Mesh-to-CAD, multi-step extension pipelines, and our open-hardware manual/motorized scanning rigs) better for makers, engineers, and reverse-engineering hobbyists everywhere!

---

## Code of Conduct

All participants are expected to uphold our [Code of Conduct](CODE_OF_CONDUCT.md).

---

## Tri-License Open-Source Structure & SPDX Headers

OrbitScan uses strong reciprocal copyleft for Studio software and hardware, plus file-level copyleft (`MPL-2.0`) for the standalone native iOS companion app so it stays 100% open source *and* Apple App Store compatible:

- **Studio Software, Extensions, MCP Tools & ESP32 Firmware** (`backend/`, `frontend/`, `extensions/`, `bin/`, `swift-engine/`, `firmware/`, `tools/`, `tests/`): licensed under **GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)** — see [LICENSE](LICENSE). Include `# SPDX-License-Identifier: AGPL-3.0-or-later` (or `// SPDX-License-Identifier: AGPL-3.0-or-later`) at the top of every new source file.
- **Hardware CAD, STLs, `.3mf` Plates, Calibration Mats & Wiring Schematics** (`cad/`, `docs/wiring/`, `assets/calibration_mats/`, `HIGH_PRECISION_BUILD_PARTS.md`): licensed under **CERN Open Hardware Licence Version 2 — Strongly Reciprocal (`CERN-OHL-S-2.0`)** — see [HARDWARE_LICENSE](HARDWARE_LICENSE). Include `# SPDX-License-Identifier: CERN-OHL-S-2.0` at the top of every new CAD/wiring script.
- **Native iOS Companion App** ([`https://github.com/hone1er/orbitscan-ios`](https://github.com/hone1er/orbitscan-ios)): maintained in a separate repository under **Mozilla Public License 2.0 (`MPL-2.0`)** — see [`docs/IOS_COMPANION.md`](docs/IOS_COMPANION.md).

By submitting a pull request to this repository, you agree that your contributions are licensed under the corresponding license above.

---

## Development Setup

### Prerequisites
- **macOS (Apple Silicon recommended)** for native `RealityKit.PhotogrammetrySession` reconstruction (`swift-engine`) and USB-C iPhone tether (`usbmuxd`), or **Linux / macOS** for the FastAPI backend, metrology tools, AI Mesh-to-CAD Studio, MCP server, extensions, CAD generators, and test suite.
- **Python 3.11+** (CI tests Python 3.11 & 3.12)
- **Node.js 18+** (for syntax-checking inline frontend & viewer JavaScript)
- **PlatformIO CLI** *(optional)* — for compiling ESP32 firmware in `firmware/esp32_orbitscan_rig/`
- **OpenSCAD** *(optional)* — for re-rendering CAD previews

### Quick Dev Environment

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install "pytest>=8.3.0" "pytest-asyncio>=0.24.0" "ruff==0.17.7"
cp .env.example .env
```

Launch the local server (see [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md) for USB-C & LAN pairing details):

```bash
./start_orbitscan.sh
```

---

## Branching, Review & Quality Gates

All changes land via focused feature or bugfix branches off `main` with peer review and automated CI checks:

1. Create a descriptive branch from `main` (e.g., `feat/my-adapter`, `fix/aruco-scale-edge-case`, `docs/setup-clarity`).
2. Add or update unit/integration tests in `tests/` for every behavior change or bug fix.
3. Run the required local quality gates before opening or updating a PR:

```bash
# 1. Lint Python across backend, tests, CAD, tools, extensions, wiring & MCP CLI
ruff check backend tests cad tools extensions docs/wiring bin

# 2. Run the full test suite (includes OSS hygiene, link checks, SPDX & security gates)
pytest -v
```

4. If you edited any HTML/JS file, validate all inline JavaScript blocks (matches `.github/workflows/ci.yml`):

```bash
python3 - <<'PY'
import re, subprocess, tempfile
from pathlib import Path
for page in (
    "frontend/index.html",
    "frontend/phone.html",
    "docs/wiring/wiring_viewer.html",
    "cad/motorized_rig/autorig_animation.html",
    "cad/autorig_xl/autorig_xl_animation.html",
):
    p = Path(page)
    if not p.exists():
        continue
    html = p.read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
    for src in scripts:
        if not src.strip():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(src)
            path = f.name
        subprocess.run(["node", "--check", path], check=True)
print("All inline HTML JS blocks OK")
PY
```

---

## Building Extensions & Multi-Step Pipelines (`docs/EXTENSIONS.md`)

Want to integrate OrbitScan with a slicer, print farm, CAD script, PDM system, or e-commerce workflow? Keep core OrbitScan vendor-neutral and implement the open HTTP Extension Contract in [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md):

- Study [`extensions/bambu_studio/`](extensions/bambu_studio/) (first-party slicer connector) and [`extensions/webhook_example/`](extensions/webhook_example/) (minimal pipeline-capable reference).
- Declare `category`, `inputs`, `outputs`, and `events` in `manifest.json` so your extension plugs cleanly into OrbitScan Studio's multi-step pipeline builder (`/api/pipelines`).

---

## Hardware & CAD Contributions (`cad/`, `docs/wiring/`)

OrbitScan maintains three parametric Python CAD suites and a 1-click `.3mf` plate packer:

- **Manual Lazy Susan (`$0` & 608ZZ):** `python cad/lazy_susan/generate_lazy_susan.py`
- **AutoRig Compact (202 mm) & `$0` Upgradeable Manual Test Unit:** `python cad/motorized_rig/generate_motorized_rig.py`
- **AutoRig XL (450 mm Large-Part Edition):** `python cad/autorig_xl/generate_autorig_xl.py`
- **1-Click `.3mf` Print Plates:** `python cad/build_print_plates.py` (also writes each kit's `PRINT_GUIDE.md` from `cad/assembly_guides/`, so edit the source there; the two `lazy_susan_*` guides are edited by hand)
- **Assembly pictures (manual XL):** `python cad/build_assembly_images.py` draws one picture per step from the print files. Run it after changing an XL part or a step, look at the result, then run `build_print_plates.py`

When modifying any CAD generator:
1. Regenerate STLs and `.3mf` print plates and verify the automated geometry audit reports `"status": "PASS"`, `0.000 mm³` kinematic collisions, binary-STL watertightness on reload, and every part within `212 × 212 mm` (fits all `220 × 220 mm+` beds).
2. Ensure `build_manifest.json` files contain **only portable relative paths** (never personal absolute paths).
3. Keep all parts **100% support-free** for standard FDM printing.
4. Update the matching `BOM_AND_WIRING.md`, `HIGH_PRECISION_BUILD_PARTS.md`, and `docs/wiring/` if fasteners, filament weights, or GPIO assignments change.

---

## ESP32 Firmware Contributions (`firmware/`)

- **Never commit Wi-Fi credentials or tokens.** Keep `firmware/esp32_orbitscan_rig/include/secrets.h` untracked (in `.gitignore`) and update `secrets.h.example` instead.
- **Preserve all hardware safety interlocks** (motorized rigs are WIP and not yet physically bench-tested):
  - Drive turntable TMC2209 `EN` (`GPIO 23`) and XL elevation TMC2209 `EN` (`GPIO 13`) `HIGH` (disabled) first thing in `setup()`, and default LEDs `OFF`.
  - Keep `HTTP 409` refusal for unhomed stepper arm moves, `confirm_hardware: true` on hardware mode/direction changes, bounded `arm_probe_deg` (`±3°` at `3°/s`) pre-home direction probing, and gentle `3°/s` first-home seek.
  - Keep `POST /stop` open as an unauthenticated e-stop that holds `ELEV_EN` energized in XL stepper mode so the 415 mm arm never drops.
  - Preserve boot-button (`GPIO 27` held `≥ 2 s`) WPA2 SoftAP provisioning (`OrbitScan-Rig-Setup`).

---

## Privacy, PII & Secret Hygiene

CI and `tests/test_oss_hygiene.py` automatically reject pull requests containing personal absolute home paths, private hostnames, hardcoded LAN IPs, Wi-Fi credentials, API keys, TLS private keys, missing SPDX headers, or broken relative Markdown links. Always use relative paths and `ORBITSCAN_*` environment variables (documented in [`.env.example`](.env.example)).

---

## Pull Request Checklist

1. Branch from `main` with focused, well-scoped commits.
2. Add or update unit tests in `tests/` covering your change.
3. Run `ruff check backend tests cad tools extensions docs/wiring bin` and `pytest -v`.
4. Confirm zero PII, personal paths, or secrets appear in `git diff`.
5. Complete [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md) clearly (attach screenshots or STL renders for UI/CAD changes).
