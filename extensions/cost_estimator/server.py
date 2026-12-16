# SPDX-License-Identifier: AGPL-3.0-or-later
"""Manufacturing Cost, Material & Margin Estimator Extension for OrbitScan Studio.

Computes transparent, physics-based part mass, cycle time, unit cost, volume price breaks
(Qty 1, 5, 10, 25, 100), and target-margin retail pricing across FDM, SLA, SLS/MJF, and
3-Axis CNC Milling from calibrated STL/3MF/OBJ geometry.

Run locally:
  .venv/bin/python extensions/cost_estimator/server.py
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict
import uuid

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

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
JOBS_DIR = Path(os.environ.get("COST_EXT_JOBS_DIR", str(HERE / "_cost_jobs"))).resolve()
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="OrbitScan Manufacturing Cost & Margin Estimator", version="0.2.0")
_JOBS: Dict[str, Dict[str, Any]] = {}

# Realistic material properties: density (g/cm³), raw cost ($/kg), flow_mm3_s or CNC MRR (cm³/min)
MATERIAL_DB: Dict[str, Dict[str, float]] = {
    "PETG": {"density": 1.27, "cost_per_kg": 22.0, "flow_mm3_s": 14.0, "cnc_mrr": 18.0},
    "PLA+": {"density": 1.24, "cost_per_kg": 20.0, "flow_mm3_s": 18.0, "cnc_mrr": 20.0},
    "PETG-CF": {"density": 1.30, "cost_per_kg": 38.0, "flow_mm3_s": 11.0, "cnc_mrr": 14.0},
    "ASA": {"density": 1.07, "cost_per_kg": 28.0, "flow_mm3_s": 13.0, "cnc_mrr": 16.0},
    "PA-CF (Nylon Carbon)": {"density": 1.18, "cost_per_kg": 72.0, "flow_mm3_s": 9.0, "cnc_mrr": 12.0},
    "TPU 95A": {"density": 1.21, "cost_per_kg": 34.0, "flow_mm3_s": 5.5, "cnc_mrr": 8.0},
    "Tough SLA Resin": {"density": 1.18, "cost_per_kg": 58.0, "flow_mm3_s": 8.0, "cnc_mrr": 12.0},
    "PA12 Nylon (SLS/MJF)": {"density": 1.01, "cost_per_kg": 85.0, "flow_mm3_s": 12.0, "cnc_mrr": 15.0},
    "6061-T6 Aluminum (CNC)": {"density": 2.70, "cost_per_kg": 11.5, "flow_mm3_s": 10.0, "cnc_mrr": 14.0},
    "Delrin / POM (CNC)": {"density": 1.41, "cost_per_kg": 18.0, "flow_mm3_s": 12.0, "cnc_mrr": 24.0},
    "304 Stainless Steel (CNC)": {"density": 8.00, "cost_per_kg": 14.0, "flow_mm3_s": 5.0, "cnc_mrr": 3.2},
}


def compute_manufacturing_quote(
    metrics: Dict[str, Any],
    *,
    process: str,
    material: str,
    batch_qty: int,
    infill_pct: float,
    wall_loops: int,
    machine_rate_usd_hr: float,
    labor_rate_usd_hr: float,
    target_margin_pct: float,
    supports_needed: bool = False,
) -> Dict[str, Any]:
    """Calculate physics-grounded part mass, cycle time, unit cost, and volume tiers."""
    mat = MATERIAL_DB.get(material, MATERIAL_DB["PETG"])
    density = mat["density"]
    cost_per_kg = mat["cost_per_kg"]
    vol_cm3 = max(float(metrics["volume_cm3"]), 0.05)
    area_cm2 = max(float(metrics["surface_area_cm2"]), 0.2)
    dims = metrics["dimensions_mm"]
    qty = max(1, min(10000, int(batch_qty)))
    margin_frac = max(0.0, min(0.90, float(target_margin_pct) / 100.0))

    if process == "3-Axis CNC Milling":
        # Raw billet includes +10 mm XY and +12 mm Z vise grip / facing stock
        billet_cm3 = ((dims["x"] + 10.0) * (dims["y"] + 10.0) * (dims["z"] + 12.0)) / 1000.0
        billet_cm3 = max(billet_cm3, vol_cm3 * 1.15)
        part_mass_g = vol_cm3 * density
        raw_stock_mass_g = billet_cm3 * density
        material_cost_unit = (raw_stock_mass_g / 1000.0) * cost_per_kg * 1.15  # saw-cut waste
        removed_cm3 = max(billet_cm3 - vol_cm3, 1.0)
        rough_min = removed_cm3 / max(mat["cnc_mrr"], 1.0)
        finish_min = area_cm2 / 14.0  # surface finishing passes
        cycle_hours = max(0.12, (rough_min + finish_min + 3.0) / 60.0)
        effective_machine_rate = max(machine_rate_usd_hr, 28.0)  # CNC spindle rate floor if user left FDM default
        setup_hours_batch = 0.75  # CAM + vise + tool zeroing amortized across batch
        post_proc_min_unit = 4.0  # deburr & inspect
        scrap_factor = 1.04
    elif process == "SLA Resin":
        waste_mult = 1.28 if supports_needed else 1.15
        part_mass_g = vol_cm3 * density
        material_cost_unit = ((part_mass_g * waste_mult) / 1000.0) * cost_per_kg
        layers = max(20.0, dims["z"] / 0.05)
        cycle_hours = max(0.25, (layers * 6.5) / 3600.0)
        effective_machine_rate = max(machine_rate_usd_hr, 3.0)
        setup_hours_batch = 0.20
        post_proc_min_unit = 5.0  # IPA wash, support removal, UV cure
        scrap_factor = 1.08
    elif process == "SLS / MJF Nylon":
        part_mass_g = vol_cm3 * density
        material_cost_unit = ((part_mass_g * 1.30) / 1000.0) * cost_per_kg  # 30% refresh powder overhead
        bbox_cm3 = max((dims["x"] * dims["y"] * dims["z"]) / 1000.0, vol_cm3)
        cycle_hours = max(0.20, (bbox_cm3 * 0.015) + 0.15)
        effective_machine_rate = max(machine_rate_usd_hr, 12.0)
        setup_hours_batch = 0.35
        post_proc_min_unit = 3.0  # media blast depowder
        scrap_factor = 1.03
    else:
        # FDM 3D Printing: shell volume + infill volume (real geometry physics!)
        wall_t_cm = max(1, int(wall_loops)) * 0.042  # 0.42 mm extrusion width per loop
        shell_cm3 = min(vol_cm3, area_cm2 * wall_t_cm * 0.85)
        interior_cm3 = max(0.0, vol_cm3 - shell_cm3)
        infill_frac = max(0.0, min(1.0, float(infill_pct) / 100.0))
        extruded_cm3 = shell_cm3 + interior_cm3 * infill_frac
        waste_mult = 1.24 if supports_needed else 1.08  # purge line + optional supports
        part_mass_g = extruded_cm3 * density
        consumed_mass_g = part_mass_g * waste_mult
        material_cost_unit = (consumed_mass_g / 1000.0) * cost_per_kg
        flow_mm3_s = max(3.0, mat["flow_mm3_s"] * 0.65)  # average incl. travel/retraction/accels
        cycle_hours = max(0.15, ((extruded_cm3 * waste_mult * 1000.0) / flow_mm3_s) / 3600.0)
        effective_machine_rate = max(0.0, float(machine_rate_usd_hr))
        setup_hours_batch = 0.15
        post_proc_min_unit = 3.5 if supports_needed else 1.5
        scrap_factor = 1.06

    def _quote_for_qty(q: int) -> Dict[str, Any]:
        setup_unit = (setup_hours_batch * labor_rate_usd_hr) / q
        post_unit = (post_proc_min_unit / 60.0) * labor_rate_usd_hr
        # Batch nesting / multi-part bed efficiency discount for larger additive runs
        efficiency = 1.0 if q <= 1 else (0.94 if q < 10 else (0.88 if q < 25 else 0.82))
        machine_unit = cycle_hours * effective_machine_rate * efficiency
        subtotal = (material_cost_unit + machine_unit + setup_unit + post_unit) * scrap_factor
        suggested_retail = subtotal / (1.0 - margin_frac) if margin_frac > 0.0 else subtotal
        wholesale = subtotal / (1.0 - max(0.0, margin_frac * 0.55)) if margin_frac > 0.0 else subtotal
        return {
            "qty": q,
            "material_usd": round(material_cost_unit, 2),
            "machine_usd": round(machine_unit, 2),
            "setup_labor_usd": round(setup_unit, 2),
            "post_labor_usd": round(post_unit, 2),
            "unit_cost_usd": round(subtotal, 2),
            "batch_cost_usd": round(subtotal * q, 2),
            "suggested_retail_usd": round(suggested_retail, 2),
            "wholesale_usd": round(wholesale, 2),
        }

    tier_qtys = sorted(set([1, 5, 10, 25, 100, qty]))
    tiers = [_quote_for_qty(q) for q in tier_qtys]
    selected = next(t for t in tiers if t["qty"] == qty)

    summary = (
        f"{process} ({material}, Qty {qty}): {part_mass_g:.1f} g · {cycle_hours:.2f} hr/ea · "
        f"Cost ${selected['unit_cost_usd']:.2f}/ea · Suggested Price ${selected['suggested_retail_usd']:.2f}/ea "
        f"({target_margin_pct:.0f}% margin)"
    )
    return {
        "process": process,
        "material": material,
        "batch_qty": qty,
        "infill_pct": round(float(infill_pct), 1),
        "supports_assumed": supports_needed,
        "mass_grams": round(part_mass_g, 2),
        "cycle_time_hours": round(cycle_hours, 2),
        "target_margin_pct": round(float(target_margin_pct), 1),
        "selected_tier": selected,
        "price_breaks": tiers,
        "quote_summary": summary,
    }


@app.get("/", response_class=HTMLResponse)
async def home_page() -> HTMLResponse:
    port = int(os.environ.get("PORT", "8535"))
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>OrbitScan Cost Estimator</title></head>"
        f"<body style='font-family:system-ui;background:#0b1120;color:#e2e8f0;max-width:680px;margin:40px auto;padding:0 20px;'>"
        f"<h1>💰 OrbitScan Manufacturing Cost &amp; Margin Estimator</h1>"
        f"<p>Physics-based mass, cycle-time, batch price-break, and margin calculator for FDM, SLA, SLS, and CNC.</p>"
        f"<p>Connect via <code>ORBITSCAN_EXTENSION_URLS=http://127.0.0.1:{port}</code></p>"
        f"</body></html>"
    )


@app.get("/manifest.json")
async def get_manifest() -> Dict[str, Any]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    port = int(os.environ.get("PORT", "8535"))
    data["url"] = f"http://127.0.0.1:{port}"
    data["standalone_url"] = f"http://127.0.0.1:{port}"
    return data


@app.get("/status")
async def get_status() -> Dict[str, Any]:
    return {"ok": True, "extension": "cost-estimator", "jobs_count": len(_JOBS)}


@app.post("/run")
async def run_job(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    job_id = f"quote_{uuid.uuid4().hex[:10]}"
    job_dir = safe_within(JOBS_DIR, JOBS_DIR / job_id)
    job_dir.mkdir(parents=True, exist_ok=True)

    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    upstream = payload.get("upstream") if isinstance(payload.get("upstream"), dict) else {}
    up_out = upstream.get("outputs") if isinstance(upstream.get("outputs"), dict) else {}

    def _num_field(key: str, default: float) -> float:
        raw = fields.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    session_name = str(payload.get("session_name") or payload.get("session_id") or "Part").strip()
    process = str(fields.get("process") or "FDM 3D Printing")
    material = str(fields.get("material") or "PETG")
    batch_qty = int(_num_field("batch_qty", 10))
    infill_pct = _num_field("infill_pct", 20.0)
    wall_loops = int(_num_field("wall_loops", 4))
    machine_rate = _num_field("machine_rate_usd_hr", 2.5)
    labor_rate = _num_field("labor_rate_usd_hr", 28.0)
    target_margin = _num_field("target_margin_pct", 60.0)
    notes = str(fields.get("notes") or "").strip()
    supports_needed = bool(up_out.get("supports_recommended", False))

    fname, raw_bytes, upstream_names = extract_mesh_payload(payload)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Cost Estimator requires a calibrated .stl, .3mf, or .obj mesh")

    mesh = load_mesh_bytes(raw_bytes, fname or "part.stl")
    metrics = mesh_basic_metrics(mesh)
    quote = compute_manufacturing_quote(
        metrics,
        process=process,
        material=material,
        batch_qty=batch_qty,
        infill_pct=infill_pct,
        wall_loops=wall_loops,
        machine_rate_usd_hr=machine_rate,
        labor_rate_usd_hr=labor_rate,
        target_margin_pct=target_margin,
        supports_needed=supports_needed,
    )

    quoted_model = safe_filename(fname or "part.stl", "part.stl")
    safe_within(job_dir, job_dir / quoted_model).write_bytes(raw_bytes)

    full_json = {
        "job_id": job_id,
        "created_at": now_iso(),
        "session_id": payload.get("session_id"),
        "session_name": session_name,
        "source_model": fname,
        "upstream_artifacts": upstream_names,
        "notes": notes,
        "mesh_metrics": metrics,
        **quote,
    }
    safe_within(job_dir, job_dir / "manufacturing_quote.json").write_text(
        json.dumps(full_json, indent=2), encoding="utf-8"
    )

    # Spreadsheet-ready CSV price breaks
    csv_buf = io.StringIO()
    writer = csv.DictWriter(
        csv_buf,
        fieldnames=[
            "qty",
            "material_usd",
            "machine_usd",
            "setup_labor_usd",
            "post_labor_usd",
            "unit_cost_usd",
            "batch_cost_usd",
            "wholesale_usd",
            "suggested_retail_usd",
        ],
    )
    writer.writeheader()
    for row in quote["price_breaks"]:
        writer.writerow(row)
    safe_within(job_dir, job_dir / "QUOTE_BREAKDOWN.csv").write_text(csv_buf.getvalue(), encoding="utf-8")

    txt_lines = [
        f"OrbitScan Manufacturing Quote — {session_name}",
        f"Process: {process} | Material: {material} | Supports Assumed: {'YES' if supports_needed else 'NO'}",
        f"Part Size: {metrics['dimensions_mm']['x']} x {metrics['dimensions_mm']['y']} x {metrics['dimensions_mm']['z']} mm",
        f"Solid Volume: {metrics['volume_cm3']} cm³ | Surface Area: {metrics['surface_area_cm2']} cm²",
        f"Est. Part Mass: {quote['mass_grams']} g | Est. Cycle Time: {quote['cycle_time_hours']} hr/part",
        "",
        "Volume Price Breaks (USD):",
    ]
    for row in quote["price_breaks"]:
        marker = "  <-- SELECTED" if row["qty"] == quote["batch_qty"] else ""
        txt_lines.append(
            f"  Qty {row['qty']:>4d}: Unit Cost ${row['unit_cost_usd']:>7.2f} | "
            f"Wholesale ${row['wholesale_usd']:>7.2f} | Retail ${row['suggested_retail_usd']:>7.2f} "
            f"(Batch ${row['batch_cost_usd']:>.2f}){marker}"
        )
    if notes:
        txt_lines.extend(["", f"Notes: {notes}"])
    safe_within(job_dir, job_dir / "QUOTE_SUMMARY.txt").write_text("\n".join(txt_lines) + "\n", encoding="utf-8")

    outputs = {
        "unit_cost_usd": quote["selected_tier"]["unit_cost_usd"],
        "suggested_price_usd": quote["selected_tier"]["suggested_retail_usd"],
        "mass_grams": quote["mass_grams"],
        "cycle_time_hours": quote["cycle_time_hours"],
        "material": material,
        "quote_summary": quote["quote_summary"],
        "quoted_model": quoted_model,
    }
    now = now_iso()
    _JOBS[job_id] = {
        "job_id": job_id,
        "title": f"Quote: {session_name} ({material} ×{quote['batch_qty']})",
        "status": "completed",
        "stage": "Quote ready",
        "progress": 100,
        "created_at": now,
        "updated_at": now,
        "message": quote["quote_summary"],
        "needs_reply": False,
        "open_questions": [],
        "log": [
            f"[{now}] Analyzed {fname}: {metrics['volume_cm3']} cm³, {metrics['surface_area_cm2']} cm².",
            f"[{now}] {quote['quote_summary']}",
        ],
        "messages": [],
        "outputs": outputs,
        "job_dir": str(job_dir),
    }

    return {
        "ok": True,
        "job_id": job_id,
        "status": "completed",
        "message": quote["quote_summary"],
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
    port = int(os.environ.get("PORT", "8535"))
    uvicorn.run(app, host=host, port=port)
