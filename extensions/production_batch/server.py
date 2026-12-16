# SPDX-License-Identifier: AGPL-3.0-or-later
"""Production Batch Nesting (.3mf) & Shop-Floor Job Traveler Extension for OrbitScan Studio.

Automates print-farm batch preparation from any calibrated `.stl`, `.3mf`, or `.obj`:
- Computes optimal 2D grid nesting (evaluating 0° and 90° part orientations) for the selected
  printer bed with configurable edge margin and part-to-part spacing
- Exports genuine, slicer-ready multi-instance `.3mf` plates (`batch_plate_01.3mf`, …)
  using shared mesh instancing and right-handed `det=+1` XML transforms (ready to promote
  directly into `bambu-studio` in a multi-step pipeline!)
- Generates a serialized `JOB_TRAVELER.txt` with caliper QC target tolerances,
  `LOT_LABELS.csv`, and `batch_manifest.json`

Run locally:
  .venv/bin/python extensions/production_batch/server.py
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Tuple
import uuid
import xml.sax.saxutils as xml_escape
import zipfile

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
import numpy as np

EXTENSIONS_ROOT = Path(__file__).resolve().parent.parent
if str(EXTENSIONS_ROOT) not in sys.path:
    sys.path.insert(0, str(EXTENSIONS_ROOT))

from _common import (  # noqa: E402
    PRINTER_BEDS_MM,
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
JOBS_DIR = Path(os.environ.get("BATCH_EXT_JOBS_DIR", str(HERE / "_batch_jobs"))).resolve()
JOBS_DIR.mkdir(parents=True, exist_ok=True)

MAX_3MF_PLATES_WRITTEN = 10  # Cap physical plate files on disk for huge batches (remaining follow identical layout)

app = FastAPI(title="OrbitScan Production Batch Nesting & Traveler", version="0.2.0")
_JOBS: Dict[str, Dict[str, Any]] = {}


def compute_grid_nesting(
    part_xy_mm: Tuple[float, float],
    bed_xy_mm: Tuple[float, float],
    *,
    spacing_mm: float = 6.0,
    margin_mm: float = 8.0,
) -> Dict[str, Any]:
    """Compute the highest-yield 2D grid layout (0° vs 90°) centered on the build plate."""
    px, py = max(float(part_xy_mm[0]), 0.1), max(float(part_xy_mm[1]), 0.1)
    bx, by = float(bed_xy_mm[0]), float(bed_xy_mm[1])
    usable_x = max(0.0, bx - 2.0 * margin_mm)
    usable_y = max(0.0, by - 2.0 * margin_mm)

    best: Dict[str, Any] = {"capacity": 0, "cols": 0, "rows": 0, "rot_deg": 0, "w": px, "h": py}
    for rot_deg, (w, h) in ((0, (px, py)), (90, (py, px))):
        if w <= usable_x + 1e-6 and h <= usable_y + 1e-6:
            cols = max(1, int(math.floor((usable_x + spacing_mm) / (w + spacing_mm))))
            rows = max(1, int(math.floor((usable_y + spacing_mm) / (h + spacing_mm))))
            cap = cols * rows
            if cap > best["capacity"]:
                best = {"capacity": cap, "cols": cols, "rows": rows, "rot_deg": rot_deg, "w": w, "h": h}

    # Build centered slot coordinates (lower-left corner of each part footprint on bed)
    slots: List[Dict[str, float]] = []
    if best["capacity"] > 0:
        grid_w = best["cols"] * best["w"] + (best["cols"] - 1) * spacing_mm
        grid_h = best["rows"] * best["h"] + (best["rows"] - 1) * spacing_mm
        start_x = (bx - grid_w) / 2.0
        start_y = (by - grid_h) / 2.0
        for r in range(best["rows"]):
            for c in range(best["cols"]):
                slots.append({
                    "x_mm": round(start_x + c * (best["w"] + spacing_mm), 3),
                    "y_mm": round(start_y + r * (best["h"] + spacing_mm), 3),
                    "rot_deg": float(best["rot_deg"]),
                })
    best["slots"] = slots
    return best


def write_nested_3mf_plate(
    out_path: Path,
    mesh: Any,
    slots: List[Dict[str, float]],
    *,
    part_title: str,
) -> None:
    """Write a standards-compliant multi-instance `.3mf` archive with right-handed transforms."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    # Normalize mesh local frame so its min corner sits cleanly at (0, 0, 0)
    vmin = verts.min(axis=0)
    vmax = verts.max(axis=0)
    local_verts = verts - vmin
    part_x = float(vmax[0] - vmin[0])
    part_y = float(vmax[1] - vmin[1])

    v_lines = [f'          <vertex x="{v[0]:.4f}" y="{v[1]:.4f}" z="{v[2]:.4f}" />' for v in local_verts]
    t_lines = [f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}" />' for f in faces]

    item_lines: List[str] = []
    for slot in slots:
        rot = int(round(slot["rot_deg"])) % 360
        tx = float(slot["x_mm"])
        ty = float(slot["y_mm"])
        if rot == 90:
            # +90° CCW rotation around Z: (x, y) -> (-y, x), shift +part_y in X so min sits at (tx, ty)
            # 3MF transform matrix (row-major 4x3): m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32
            # det_xy = m00*m11 - m01*m10 = 0*0 - 1*(-1) = +1.0 (strictly right-handed!)
            transform = f"0 1 0 -1 0 0 0 0 1 {tx + part_y:.4f} {ty:.4f} 0.0000"
        else:
            transform = f"1 0 0 0 1 0 0 0 1 {tx:.4f} {ty:.4f} 0.0000"
        item_lines.append(f'    <item objectid="1" transform="{transform}" />')
    _ = part_x  # preserved for readability

    safe_title = xml_escape.escape(part_title)
    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        f'  <metadata name="Title">{safe_title}</metadata>\n'
        '  <metadata name="Application">OrbitScan Production Batch Extension</metadata>\n'
        '  <resources>\n'
        f'    <object id="1" type="model" name="{safe_title}">\n'
        '      <mesh>\n'
        '        <vertices>\n'
        + "\n".join(v_lines)
        + '\n        </vertices>\n'
        '        <triangles>\n'
        + "\n".join(t_lines)
        + '\n        </triangles>\n'
        '      </mesh>\n'
        '    </object>\n'
        '  </resources>\n'
        '  <build>\n'
        + "\n".join(item_lines)
        + '\n  </build>\n'
        '</model>\n'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml" />\n'
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml" />\n'
        '</Types>\n'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />\n'
        '</Relationships>\n'
    )

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("3D/3dmodel.model", model_xml)


@app.get("/", response_class=HTMLResponse)
async def home_page() -> HTMLResponse:
    port = int(os.environ.get("PORT", "8545"))
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>OrbitScan Production Batch</title></head>"
        f"<body style='font-family:system-ui;background:#0b1120;color:#e2e8f0;max-width:680px;margin:40px auto;padding:0 20px;'>"
        f"<h1>🏭 OrbitScan Production Batch Nesting &amp; Job Traveler</h1>"
        f"<p>Packs multi-copy <code>.3mf</code> print-farm plates and generates serialized shop-floor QC travelers.</p>"
        f"<p>Connect via <code>ORBITSCAN_EXTENSION_URLS=http://127.0.0.1:{port}</code></p>"
        f"</body></html>"
    )


@app.get("/manifest.json")
async def get_manifest() -> Dict[str, Any]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    port = int(os.environ.get("PORT", "8545"))
    data["url"] = f"http://127.0.0.1:{port}"
    data["standalone_url"] = f"http://127.0.0.1:{port}"
    return data


@app.get("/status")
async def get_status() -> Dict[str, Any]:
    return {"ok": True, "extension": "production-batch", "jobs_count": len(_JOBS)}


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"batch_{uuid.uuid4().hex[:10]}"
    job_dir = safe_within(JOBS_DIR, JOBS_DIR / job_id)
    job_dir.mkdir(parents=True, exist_ok=True)

    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    upstream = payload.get("upstream") if isinstance(payload.get("upstream"), dict) else {}
    up_out = upstream.get("outputs") if isinstance(upstream.get("outputs"), dict) else {}

    session_name = str(payload.get("session_name") or payload.get("session_id") or "Part").strip()
    batch_qty = max(1, min(500, int(float(fields.get("batch_qty") or 12))))
    printer_bed = str(fields.get("printer_bed") or "Bambu Lab H2D / H2C (325x320x320)")
    spacing_mm = max(2.0, min(40.0, float(fields.get("part_spacing_mm") if fields.get("part_spacing_mm") is not None else 6.0)))
    margin_mm = max(0.0, min(40.0, float(fields.get("bed_margin_mm") if fields.get("bed_margin_mm") is not None else 8.0)))
    qc_tol = max(0.02, min(5.0, float(fields.get("qc_tolerance_mm") or 0.2)))
    lot_prefix = "".join(ch for ch in str(fields.get("lot_prefix") or "LOT").upper() if ch.isalnum() or ch == "-")[:16] or "LOT"
    notes = str(fields.get("notes") or "").strip()

    fname, raw_bytes, upstream_names = extract_mesh_payload(payload)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Production Batch requires a calibrated .stl, .3mf, or .obj mesh")

    mesh = load_mesh_bytes(raw_bytes, fname or "part.stl")
    metrics = mesh_basic_metrics(mesh)
    dims = metrics["dimensions_mm"]
    bed_mm = PRINTER_BEDS_MM.get(printer_bed, (325.0, 320.0, 320.0))

    if dims["z"] > bed_mm[2] + 1e-6:
        raise HTTPException(
            status_code=400,
            detail=f"Part Z height ({dims['z']} mm) exceeds {printer_bed} Z capacity ({bed_mm[2]} mm)",
        )

    nesting = compute_grid_nesting(
        (dims["x"], dims["y"]),
        (bed_mm[0], bed_mm[1]),
        spacing_mm=spacing_mm,
        margin_mm=margin_mm,
    )
    if nesting["capacity"] <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"Part footprint ({dims['x']}×{dims['y']} mm) does not fit inside {printer_bed} usable area",
        )

    parts_per_plate = int(nesting["capacity"])
    plate_count = int(math.ceil(batch_qty / parts_per_plate))
    lot_id = f"{lot_prefix}-{uuid.uuid4().hex[:6].upper()}"

    plates_summary: List[Dict[str, Any]] = []
    remaining = batch_qty
    first_plate_name = "batch_plate_01.3mf"
    for p_idx in range(1, plate_count + 1):
        count_here = min(parts_per_plate, remaining)
        remaining -= count_here
        plate_slots = nesting["slots"][:count_here]
        plate_file = f"batch_plate_{p_idx:02d}.3mf"
        written = p_idx <= MAX_3MF_PLATES_WRITTEN
        if written:
            write_nested_3mf_plate(
                safe_within(job_dir, job_dir / plate_file),
                mesh,
                plate_slots,
                part_title=f"{session_name} ({lot_id} P{p_idx:02d} x{count_here})",
            )
        plates_summary.append({
            "plate_number": p_idx,
            "filename": plate_file if written else f"{plate_file} (reprint plate_01 layout)",
            "copies": count_here,
            "rotation_deg": nesting["rot_deg"],
            "file_written": written,
        })

    # Estimate total filament & print time (prefer upstream cost-estimator values if present!)
    est_part_g = float(up_out.get("mass_grams") or max(2.0, metrics["volume_cm3"] * 1.25 * 0.42))
    est_part_hr = float(up_out.get("cycle_time_hours") or max(0.18, (metrics["volume_cm3"] * 0.42) / 28.0))
    total_filament_g = round(est_part_g * batch_qty * 1.06, 1)
    spools_1kg = int(math.ceil(total_filament_g / 1000.0))
    total_hours = round(est_part_hr * batch_qty * 0.90, 2)

    # Serialized unit labels CSV
    csv_buf = io.StringIO()
    writer = csv.DictWriter(
        csv_buf,
        fieldnames=["serial_number", "lot_id", "part_name", "plate_number", "qc_x_mm", "qc_y_mm", "qc_z_mm", "qc_tol_mm", "qc_status"],
    )
    writer.writeheader()
    for unit_i in range(1, batch_qty + 1):
        p_num = ((unit_i - 1) // parts_per_plate) + 1
        writer.writerow({
            "serial_number": f"{lot_id}-{unit_i:03d}",
            "lot_id": lot_id,
            "part_name": session_name,
            "plate_number": p_num,
            "qc_x_mm": dims["x"],
            "qc_y_mm": dims["y"],
            "qc_z_mm": dims["z"],
            "qc_tol_mm": qc_tol,
            "qc_status": "PENDING",
        })
    safe_within(job_dir, job_dir / "LOT_LABELS.csv").write_text(csv_buf.getvalue(), encoding="utf-8")

    manifest_out = {
        "job_id": job_id,
        "lot_id": lot_id,
        "created_at": now_iso(),
        "session_id": payload.get("session_id"),
        "session_name": session_name,
        "source_model": fname,
        "upstream_artifacts": upstream_names,
        "printer_bed": printer_bed,
        "batch_qty": batch_qty,
        "parts_per_plate": parts_per_plate,
        "grid_cols": nesting["cols"],
        "grid_rows": nesting["rows"],
        "rotation_deg": nesting["rot_deg"],
        "plate_count": plate_count,
        "estimated_filament_g": total_filament_g,
        "spools_1kg_required": spools_1kg,
        "estimated_total_hours": total_hours,
        "qc_dimensions_mm": dims,
        "qc_tolerance_mm": qc_tol,
        "plates": plates_summary,
        "notes": notes,
    }
    safe_within(job_dir, job_dir / "batch_manifest.json").write_text(
        json.dumps(manifest_out, indent=2), encoding="utf-8"
    )

    traveler_lines = [
        "============================================================",
        f"  ORBITSCAN SHOP-FLOOR PRODUCTION TRAVELER — {lot_id}",
        "============================================================",
        f"Part Name     : {session_name} (Source: {fname})",
        f"Lot / Serials : {lot_id}-001 through {lot_id}-{batch_qty:03d} (Qty {batch_qty})",
        f"Printer Bed   : {printer_bed} ({nesting['cols']}×{nesting['rows']} grid @ {nesting['rot_deg']}° = {parts_per_plate}/plate)",
        f"Total Plates  : {plate_count} plate(s) · Primary File: {first_plate_name}",
        f"Est. Material : {total_filament_g} g (~{spools_1kg} × 1 kg spool) · Est. Farm Time: {total_hours} hr",
        "",
        f"Caliper First-Article QC Checkpoints (±{qc_tol} mm):",
        f"  [ ] X Length : {dims['x']:.2f} mm  (Accept: {dims['x'] - qc_tol:.2f} .. {dims['x'] + qc_tol:.2f} mm)",
        f"  [ ] Y Width  : {dims['y']:.2f} mm  (Accept: {dims['y'] - qc_tol:.2f} .. {dims['y'] + qc_tol:.2f} mm)",
        f"  [ ] Z Height : {dims['z']:.2f} mm  (Accept: {dims['z'] - qc_tol:.2f} .. {dims['z'] + qc_tol:.2f} mm)",
        "  [ ] Visual   : Zero layer shift, clean mating surfaces, holes clear",
    ]
    if up_out.get("unit_cost_usd") is not None:
        traveler_lines.append(f"  Upstream Quote: Cost ${up_out.get('unit_cost_usd')} / Suggested Retail ${up_out.get('suggested_price_usd')}")
    if notes:
        traveler_lines.extend(["", f"Shop Notes: {notes}"])
    safe_within(job_dir, job_dir / "JOB_TRAVELER.txt").write_text("\n".join(traveler_lines) + "\n", encoding="utf-8")

    batch_summary = (
        f"Lot {lot_id}: {batch_qty} pcs nested onto {plate_count} × .3mf plate(s) "
        f"({parts_per_plate}/plate on {printer_bed}) · ~{total_filament_g} g · ~{total_hours} hr"
    )
    outputs = {
        "lot_id": lot_id,
        "batch_qty": batch_qty,
        "parts_per_plate": parts_per_plate,
        "plate_count": plate_count,
        "first_plate_3mf": first_plate_name,
        "estimated_filament_g": total_filament_g,
        "batch_summary": batch_summary,
    }
    now = now_iso()
    _JOBS[job_id] = {
        "job_id": job_id,
        "title": f"Batch {lot_id}: {session_name} ×{batch_qty}",
        "status": "completed",
        "stage": f"{plate_count} plate(s) nested",
        "progress": 100,
        "created_at": now,
        "updated_at": now,
        "message": batch_summary,
        "needs_reply": False,
        "open_questions": [],
        "log": [
            f"[{now}] Nested {batch_qty} copies of {fname} ({dims['x']}×{dims['y']} mm) into {nesting['cols']}×{nesting['rows']} grid ({parts_per_plate}/plate).",
            f"[{now}] Generated {min(plate_count, MAX_3MF_PLATES_WRITTEN)} .3mf plate(s), JOB_TRAVELER.txt, and LOT_LABELS.csv.",
        ],
        "messages": [],
        "outputs": outputs,
        "job_dir": str(job_dir),
    }

    return {
        "ok": True,
        "job_id": job_id,
        "status": "completed",
        "message": batch_summary,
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
    port = int(os.environ.get("PORT", "8545"))
    uvicorn.run(app, host=host, port=port)
