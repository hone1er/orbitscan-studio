# OrbitScan DFM & Printability Inspector (`dfm-inspector`)

Automated **Design-for-Manufacturing (DFM)** quality gate for OrbitScan Studio (`AGPL-3.0-or-later`). Audits every calibrated `.stl`, `.3mf`, or `.obj` mesh before slicing, quoting, or machining.

## What It Checks

- **Manifold & Watertightness:** Verifies closed solid topology and flags disconnected floating shells.
- **Build-Volume Fit:** Checks flat (`0°/90°`) and `45°` diagonal fit against Bambu Lab H2D/H2C, X1C/P1S/A1, A1 Mini, Prusa MK4S, Generic 220×220, and 350×350 beds.
- **Overhangs & Undercuts:** Measures true downward-facing overhang area (`> overhang_limit_deg`) and flat-bridge area; recommends supports for FDM/SLA or multi-setup flipping for 3-axis CNC.
- **Bed Adhesion Stability:** Measures bottom contact area (`Z ≈ Z_min`) and Z/XY aspect ratio to recommend brims automatically.
- **Interactive Engineer Sign-Off:** Enable **Pause Pipeline for Engineer Sign-Off on Warnings** to pause multi-step pipelines (`waiting_input`) until an operator replies `approve` or `reject`.

## Quick Start

```bash
.venv/bin/python extensions/dfm_inspector/server.py
```

Then add `http://127.0.0.1:8530` to `ORBITSCAN_EXTENSION_URLS` in `.env` (or launch all manufacturing extensions together via `.venv/bin/python extensions/run_all.py`).
