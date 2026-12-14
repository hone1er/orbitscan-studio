# SPDX-License-Identifier: AGPL-3.0-or-later
"""CNC Stock, 2D DXF/SVG Profile & CAM Setup Prep Extension for OrbitScan Studio.

Prepares calibrated 3D meshes for subtractive manufacturing (3-axis CNC milling, router,
laser cutting, or waterjet):
- Computes minimum & standard-size raw billet / plate stock dimensions
- Extracts true millimeter 2D cross-section profile contours using pure-NumPy
  triangle-plane intersection (zero optional geometry dependencies)
- Exports valid CAD-importable ASCII DXF R12 (`profile_2d.dxf`) with separate
  `PROFILE_2D` and `STOCK_OUTLINE` layers
- Exports a dimensioned millimeter SVG technical blueprint (`blueprint_2d.svg`)
- Generates material-specific speeds & feeds and a machinist `CAM_SETUP_SHEET.txt`

Run locally:
  .venv/bin/python extensions/cnc_cam_prep/server.py
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Tuple
import uuid
import xml.sax.saxutils as xml_escape

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
import numpy as np

EXTENSIONS_ROOT = Path(__file__).resolve().parent.parent
if str(EXTENSIONS_ROOT) not in sys.path:
    sys.path.insert(0, str(EXTENSIONS_ROOT))

from _common import (  # noqa: E402
    extract_mesh_payload,
    list_job_artifacts,
    load_mesh_bytes,
    mesh_basic_metrics,
    now_iso,
    safe_filename,
    safe_within,
)

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "manifest.json"
JOBS_DIR = Path(os.environ.get("CAM_EXT_JOBS_DIR", str(HERE / "_cam_jobs"))).resolve()
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="OrbitScan CNC Stock, DXF/SVG & CAM Prep", version="1.0.0")
_JOBS: Dict[str, Dict[str, Any]] = {}

# Standard metric plate/bar thicknesses (mm) for realistic stock rounding
STANDARD_THICKNESS_MM = [
    3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 15.0, 16.0, 20.0, 25.0, 30.0, 32.0, 40.0, 50.0, 60.0, 75.0, 100.0, 125.0, 150.0
]

SPEEDS_FEEDS_DB: Dict[str, Dict[str, Any]] = {
    "6061-T6 Aluminum": {
        "rough_tool": "6 mm 3-Flute Carbide Flat Endmill (ZrN)",
        "finish_tool": "4 mm 3-Flute Carbide Flat Endmill",
        "rpm": 12000,
        "feed_mm_min": 1400,
        "plunge_mm_min": 300,
        "stepdown_mm": 1.5,
        "stepover_mm": 2.4,
        "coolant": "Mist / Air Blast + Alcohol",
    },
    "Delrin / POM": {
        "rough_tool": "6 mm 2-Flute O-Flute Carbide Endmill",
        "finish_tool": "4 mm 2-Flute Carbide Endmill",
        "rpm": 14000,
        "feed_mm_min": 2200,
        "plunge_mm_min": 500,
        "stepdown_mm": 3.0,
        "stepover_mm": 3.0,
        "coolant": "Dry Air Blast",
    },
    "Cast Acrylic": {
        "rough_tool": "6 mm Single-Flute O-Flute Upcut Carbide",
        "finish_tool": "3 mm Single-Flute O-Flute Carbide",
        "rpm": 16000,
        "feed_mm_min": 1800,
        "plunge_mm_min": 400,
        "stepdown_mm": 2.0,
        "stepover_mm": 2.4,
        "coolant": "Dry Air Blast (chip evacuation)",
    },
    "Birch Plywood / MDF": {
        "rough_tool": "6 mm 2-Flute Compression Carbide Endmill",
        "finish_tool": "3 mm 2-Flute Downcut Carbide",
        "rpm": 18000,
        "feed_mm_min": 3200,
        "plunge_mm_min": 800,
        "stepdown_mm": 4.0,
        "stepover_mm": 3.0,
        "coolant": "Dust Collection Only",
    },
    "1018 Mild Steel": {
        "rough_tool": "6 mm 4-Flute AlTiN Carbide Endmill",
        "finish_tool": "4 mm 4-Flute AlTiN Carbide Endmill",
        "rpm": 5200,
        "feed_mm_min": 420,
        "plunge_mm_min": 90,
        "stepdown_mm": 0.5,
        "stepover_mm": 1.2,
        "coolant": "Flood Coolant / MQL",
    },
}


def _round_standard_stock(val_mm: float, step_mm: float = 5.0) -> float:
    for std in STANDARD_THICKNESS_MM:
        if std >= val_mm - 1e-6:
            return std
    return float(math.ceil(val_mm / step_mm) * step_mm)


def slice_mesh_z_segments(mesh: Any, z_plane: float) -> List[Tuple[Tuple[float, float], Tuple[float, float]]]:
    """Extract 2D (x, y) line segments intersecting horizontal plane `Z = z_plane`.

    Pure NumPy implementation: handles outer boundaries and internal holes cleanly
    with zero optional geometry libraries required.
    """
    tris = np.asarray(mesh.triangles, dtype=np.float64)  # (N, 3, 3)
    if len(tris) == 0:
        return []
    dz = tris[:, :, 2] - z_plane
    # Avoid exact coplanar vertex ambiguity by nudging exact zeros slightly
    dz = np.where(np.abs(dz) < 1e-9, 1e-9, dz)

    above = dz > 0.0
    n_above = above.sum(axis=1)
    crossing_mask = (n_above == 1) | (n_above == 2)
    crossing_tris = tris[crossing_mask]
    crossing_dz = dz[crossing_mask]

    segments: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
    for tri, d in zip(crossing_tris, crossing_dz, strict=True):
        pts: List[Tuple[float, float]] = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            if (d[i] > 0.0) != (d[j] > 0.0):
                t = d[i] / (d[i] - d[j])
                x = float(tri[i, 0] + t * (tri[j, 0] - tri[i, 0]))
                y = float(tri[i, 1] + t * (tri[j, 1] - tri[i, 1]))
                pts.append((x, y))
        if len(pts) == 2:
            dx = pts[1][0] - pts[0][0]
            dy = pts[1][1] - pts[0][1]
            if dx * dx + dy * dy > 1e-8:
                segments.append((pts[0], pts[1]))
    return segments


def build_dxf_r12(
    segments: List[Tuple[Tuple[float, float], Tuple[float, float]]],
    stock_x: float,
    stock_y: float,
    origin_xy: Tuple[float, float],
) -> str:
    """Build a valid ASCII DXF R12 file (in millimeters) with PROFILE_2D & STOCK_OUTLINE layers."""
    ox, oy = origin_xy
    hx, hy = stock_x / 2.0, stock_y / 2.0
    stock_rect = [
        ((-hx, -hy), (hx, -hy)),
        ((hx, -hy), (hx, hy)),
        ((hx, hy), (-hx, hy)),
        ((-hx, hy), (-hx, -hy)),
    ]
    lines: List[str] = [
        "0", "SECTION",
        "2", "HEADER",
        "9", "$ACADVER", "1", "AC1009",
        "9", "$INSUNITS", "70", "4",  # 4 = millimeters
        "0", "ENDSEC",
        "0", "SECTION",
        "2", "TABLES",
        "0", "TABLE",
        "2", "LAYER",
        "70", "2",
        "0", "LAYER", "2", "PROFILE_2D", "70", "0", "62", "4", "6", "CONTINUOUS",
        "0", "LAYER", "2", "STOCK_OUTLINE", "70", "0", "62", "2", "6", "CONTINUOUS",
        "0", "ENDTAB",
        "0", "ENDSEC",
        "0", "SECTION",
        "2", "ENTITIES",
    ]
    for (x1, y1), (x2, y2) in segments:
        lines.extend([
            "0", "LINE",
            "8", "PROFILE_2D",
            "10", f"{x1 - ox:.4f}",
            "20", f"{y1 - oy:.4f}",
            "30", "0.0000",
            "11", f"{x2 - ox:.4f}",
            "21", f"{y2 - oy:.4f}",
            "31", "0.0000",
        ])
    for (x1, y1), (x2, y2) in stock_rect:
        lines.extend([
            "0", "LINE",
            "8", "STOCK_OUTLINE",
            "10", f"{x1:.4f}",
            "20", f"{y1:.4f}",
            "30", "0.0000",
            "11", f"{x2:.4f}",
            "21", f"{y2:.4f}",
            "31", "0.0000",
        ])
    lines.extend(["0", "ENDSEC", "0", "EOF"])
    return "\n".join(lines) + "\n"


def build_blueprint_svg(
    segments: List[Tuple[Tuple[float, float], Tuple[float, float]]],
    stock_x: float,
    stock_y: float,
    origin_xy: Tuple[float, float],
    title: str,
) -> str:
    """Build a crisp, scaled millimeter SVG technical drawing."""
    ox, oy = origin_xy
    pad = max(12.0, max(stock_x, stock_y) * 0.14)
    w = stock_x + 2.0 * pad
    h = stock_y + 2.0 * pad
    hx, hy = stock_x / 2.0, stock_y / 2.0
    sw = max(0.25, max(stock_x, stock_y) * 0.004)
    font_sz = max(3.2, max(stock_x, stock_y) * 0.032)

    seg_xml = []
    for (x1, y1), (x2, y2) in segments:
        # SVG Y points down -> negate Y relative to center
        seg_xml.append(
            f'<line x1="{x1 - ox:.3f}" y1="{-(y1 - oy):.3f}" x2="{x2 - ox:.3f}" y2="{-(y2 - oy):.3f}" />'
        )
    safe_title = xml_escape.escape(title)
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.2f}mm" height="{h:.2f}mm" '
        f'viewBox="{-w / 2.0:.2f} {-h / 2.0:.2f} {w:.2f} {h:.2f}">\n'
        f'  <rect x="{-w / 2.0:.2f}" y="{-h / 2.0:.2f}" width="{w:.2f}" height="{h:.2f}" fill="#0b1120" />\n'
        f'  <rect x="{-hx:.2f}" y="{-hy:.2f}" width="{stock_x:.2f}" height="{stock_y:.2f}" '
        f'fill="none" stroke="#f59e0b" stroke-width="{sw:.3f}" stroke-dasharray="{sw * 4:.2f},{sw * 3:.2f}" />\n'
        f'  <g stroke="#22d3ee" stroke-width="{sw * 1.4:.3f}" stroke-linecap="round">\n'
        f'    ' + "\n    ".join(seg_xml) + "\n"
        f'  </g>\n'
        f'  <g stroke="#34d399" stroke-width="{sw:.3f}">\n'
        f'    <line x1="{-sw * 8:.2f}" y1="0" x2="{sw * 8:.2f}" y2="0" />\n'
        f'    <line x1="0" y1="{-sw * 8:.2f}" x2="0" y2="{sw * 8:.2f}" />\n'
        f'  </g>\n'
        f'  <text x="{-hx:.2f}" y="{-hy - font_sz * 0.55:.2f}" fill="#e2e8f0" font-family="monospace" font-size="{font_sz:.2f}">'
        f'{safe_title} · Stock {stock_x:.1f} x {stock_y:.1f} mm (Units: mm)</text>\n'
        f'</svg>\n'
    )


@app.get("/", response_class=HTMLResponse)
async def home_page() -> HTMLResponse:
    port = int(os.environ.get("PORT", "8540"))
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>OrbitScan CNC &amp; DXF Prep</title></head>"
        f"<body style='font-family:system-ui;background:#0b1120;color:#e2e8f0;max-width:680px;margin:40px auto;padding:0 20px;'>"
        f"<h1>🛠️ OrbitScan CNC Stock, 2D DXF/SVG &amp; CAM Prep</h1>"
        f"<p>Extracts raw stock dimensions, millimeter 2D DXF/SVG cut profiles, and G54 setup sheets.</p>"
        f"<p>Connect via <code>ORBITSCAN_EXTENSION_URLS=http://127.0.0.1:{port}</code></p>"
        f"</body></html>"
    )


@app.get("/manifest.json")
async def get_manifest() -> Dict[str, Any]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    port = int(os.environ.get("PORT", "8540"))
    data["url"] = f"http://127.0.0.1:{port}"
    data["standalone_url"] = f"http://127.0.0.1:{port}"
    return data


@app.get("/status")
async def get_status() -> Dict[str, Any]:
    return {"ok": True, "extension": "cnc-cam-prep", "jobs_count": len(_JOBS)}


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"cam_{uuid.uuid4().hex[:10]}"
    job_dir = safe_within(JOBS_DIR, JOBS_DIR / job_id)
    job_dir.mkdir(parents=True, exist_ok=True)

    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    session_name = str(payload.get("session_name") or payload.get("session_id") or "Part").strip()
    stock_material = str(fields.get("stock_material") or "6061-T6 Aluminum")
    workholding = str(fields.get("workholding") or "Kurt / Precision Vise (+6 mm Z grip)")
    xy_allow = max(0.0, float(fields.get("xy_allowance_mm") if fields.get("xy_allowance_mm") is not None else 3.0))
    z_face = max(0.0, float(fields.get("z_facing_mm") if fields.get("z_facing_mm") is not None else 1.5))
    slice_pct = max(5.0, min(95.0, float(fields.get("slice_height_pct") or 50.0)))
    g54_origin = str(fields.get("g54_origin") or "Top-Center of Stock")
    notes = str(fields.get("notes") or "").strip()

    fname, raw_bytes, upstream_names = extract_mesh_payload(payload)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="CNC CAM Prep requires a calibrated .stl, .3mf, or .obj mesh")

    mesh = load_mesh_bytes(raw_bytes, fname or "part.stl")
    metrics = mesh_basic_metrics(mesh)
    dims = metrics["dimensions_mm"]
    bmin = metrics["bounds_min_mm"]
    bmax = metrics["bounds_max_mm"]

    z_grip = 6.0 if "Vise" in workholding else (4.0 if "Soft Jaws" in workholding else 0.0)
    min_stock_x = dims["x"] + 2.0 * xy_allow
    min_stock_y = dims["y"] + 2.0 * xy_allow
    min_stock_z = dims["z"] + z_face + z_grip

    std_stock_x = _round_standard_stock(min_stock_x, step_mm=5.0)
    std_stock_y = _round_standard_stock(min_stock_y, step_mm=5.0)
    std_stock_z = _round_standard_stock(min_stock_z, step_mm=2.0)

    z_plane = bmin[2] + (slice_pct / 100.0) * max(dims["z"], 0.1)
    segments = slice_mesh_z_segments(mesh, z_plane)
    if not segments:
        # Fallback to 25% / 75% slice height if mid-plane sits in a hollow cutout
        for alt in (0.25, 0.75, 0.10):
            segments = slice_mesh_z_segments(mesh, bmin[2] + alt * max(dims["z"], 0.1))
            if segments:
                z_plane = bmin[2] + alt * max(dims["z"], 0.1)
                break

    origin_xy = ((bmin[0] + bmax[0]) / 2.0, (bmin[1] + bmax[1]) / 2.0)
    dxf_text = build_dxf_r12(segments, std_stock_x, std_stock_y, origin_xy)
    svg_text = build_blueprint_svg(segments, std_stock_x, std_stock_y, origin_xy, session_name)

    staged_model = safe_filename(fname or "part.stl", "part.stl")
    safe_within(job_dir, job_dir / staged_model).write_bytes(raw_bytes)
    safe_within(job_dir, job_dir / "profile_2d.dxf").write_text(dxf_text, encoding="utf-8")
    safe_within(job_dir, job_dir / "blueprint_2d.svg").write_text(svg_text, encoding="utf-8")

    sf = SPEEDS_FEEDS_DB.get(stock_material, SPEEDS_FEEDS_DB["6061-T6 Aluminum"])
    stock_str = f"{std_stock_x:.1f} x {std_stock_y:.1f} x {std_stock_z:.1f} mm"
    cam_plan = {
        "job_id": job_id,
        "created_at": now_iso(),
        "session_id": payload.get("session_id"),
        "session_name": session_name,
        "source_model": fname,
        "upstream_artifacts": upstream_names,
        "part_dimensions_mm": dims,
        "min_stock_mm": [round(min_stock_x, 2), round(min_stock_y, 2), round(min_stock_z, 2)],
        "recommended_stock_mm": [std_stock_x, std_stock_y, std_stock_z],
        "stock_material": stock_material,
        "workholding": workholding,
        "g54_origin": g54_origin,
        "slice_plane_z_mm": round(z_plane, 3),
        "contour_segments": len(segments),
        "speeds_and_feeds": sf,
        "notes": notes,
    }
    safe_within(job_dir, job_dir / "cam_plan.json").write_text(json.dumps(cam_plan, indent=2), encoding="utf-8")

    setup_lines = [
        f"OrbitScan CNC / Laser / Waterjet Setup Sheet — {session_name}",
        f"Material: {stock_material} | Workholding: {workholding}",
        f"Part Envelope: {dims['x']} x {dims['y']} x {dims['z']} mm (Vol {metrics['volume_cm3']} cm³)",
        f"Min Billet/Plate: {min_stock_x:.1f} x {min_stock_y:.1f} x {min_stock_z:.1f} mm",
        f"Recommended Standard Stock: {stock_str}",
        f"G54 Work Origin: {g54_origin} (Z0 = Top of Stock, Facing = {z_face} mm, Vise Grip = {z_grip} mm)",
        f"2D Profile Slice: Z = {z_plane:.2f} mm ({len(segments)} contour segments exported to profile_2d.dxf & blueprint_2d.svg)",
        "",
        "Recommended Tooling & Starting Speeds/Feeds:",
        f"  Roughing Tool : {sf['rough_tool']}",
        f"  Finishing Tool: {sf['finish_tool']}",
        f"  Spindle / Feed: {sf['rpm']} RPM · {sf['feed_mm_min']} mm/min (Plunge {sf['plunge_mm_min']} mm/min)",
        f"  Stepdown/Over : DOC {sf['stepdown_mm']} mm · WOC {sf['stepover_mm']} mm",
        f"  Coolant       : {sf['coolant']}",
    ]
    if notes:
        setup_lines.extend(["", f"Notes: {notes}"])
    safe_within(job_dir, job_dir / "CAM_SETUP_SHEET.txt").write_text("\n".join(setup_lines) + "\n", encoding="utf-8")

    cam_summary = (
        f"CAM Ready ({stock_material}): Stock {stock_str} · {len(segments)} DXF segments · "
        f"{sf['rpm']} RPM @ {sf['feed_mm_min']} mm/min"
    )
    outputs = {
        "recommended_stock_mm": stock_str,
        "dxf_file": "profile_2d.dxf",
        "svg_file": "blueprint_2d.svg",
        "contour_segments": len(segments),
        "cam_summary": cam_summary,
        "staged_model": staged_model,
    }
    now = now_iso()
    _JOBS[job_id] = {
        "job_id": job_id,
        "title": f"CAM Prep: {session_name} ({stock_material})",
        "status": "completed",
        "stage": "DXF & Setup Sheet ready",
        "progress": 100,
        "created_at": now,
        "updated_at": now,
        "message": cam_summary,
        "needs_reply": False,
        "open_questions": [],
        "log": [
            f"[{now}] Sized stock for {fname}: {stock_str}.",
            f"[{now}] Sliced {len(segments)} 2D millimeter contour segments at Z={z_plane:.2f} mm -> profile_2d.dxf + blueprint_2d.svg.",
        ],
        "messages": [],
        "outputs": outputs,
        "job_dir": str(job_dir),
    }

    return {
        "ok": True,
        "job_id": job_id,
        "status": "completed",
        "message": cam_summary,
        "outputs": outputs,
        "artifacts": list_job_artifacts(job_dir),
    }


@app.get("/jobs")
async def list_jobs() -> Dict[str, Any]:
    rows = [
        {
            "job_id": j["job_id"],
            "title": j["title"],
            "status": j["status"],
            "stage": j["stage"],
            "progress": j["progress"],
            "created_at": j["created_at"],
            "updated_at": j["updated_at"],
            "message": j["message"],
            "needs_reply": False,
            "open_questions": [],
        }
        for j in sorted(_JOBS.values(), key=lambda x: x["created_at"], reverse=True)
    ]
    return {"jobs": rows}


@app.get("/jobs/{job_id}")
async def job_detail(job_id: str) -> Dict[str, Any]:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return {
        **{k: v for k, v in job.items() if k != "job_dir"},
        "artifacts": list_job_artifacts(Path(job["job_dir"])),
    }


@app.get("/jobs/{job_id}/artifacts/{name}")
async def get_artifact(job_id: str, name: str) -> FileResponse:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    clean = safe_filename(name, "")
    if not clean or clean != name:
        raise HTTPException(status_code=400, detail="Invalid artifact filename")
    try:
        fpath = safe_within(Path(job["job_dir"]), Path(job["job_dir"]) / clean)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid artifact path") from exc
    if not fpath.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return FileResponse(fpath, filename=fpath.name)


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8540"))
    uvicorn.run(app, host=host, port=port)
