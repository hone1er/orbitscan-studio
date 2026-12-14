# OrbitScan CNC Stock, 2D DXF/SVG & CAM Prep (`cnc-cam-prep`)

Subtractive & 2D profile manufacturing preparation extension for OrbitScan Studio (`AGPL-3.0-or-later`).

## What It Generates

- **`profile_2d.dxf`** — CAD-importable ASCII DXF R12 (millimeters) with separate `PROFILE_2D` (sliced cross-section contours) and `STOCK_OUTLINE` layers, ready for Fusion 360, FreeCAD, LightBurn, Carbide Create, VCarve, or laser/waterjet quoting.
- **`blueprint_2d.svg`** — Dimensioned millimeter technical drawing with `G54` origin crosshairs and stock outline.
- **`CAM_SETUP_SHEET.txt` & `cam_plan.json`** — Standard billet/plate stock sizing (accounting for XY perimeter allowance, Z facing, and vise grip), G54 origin, tooling, and starting speeds & feeds for 6061 Aluminum, Delrin/POM, Cast Acrylic, Plywood/MDF, and 1018 Mild Steel.

## Quick Start

```bash
.venv/bin/python extensions/cnc_cam_prep/server.py
```
