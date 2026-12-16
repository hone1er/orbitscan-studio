# SPDX-License-Identifier: AGPL-3.0-or-later
"""
OrbitScan Studio — Dynamic Per-Printer 3D Print Kit Builder
===========================================================

Wraps `cad/build_print_plates.py` to expose live, printer-aware print-plate
summaries, single `.3mf` plate downloads, and all-in-one `.zip` Print Kits
tailored to whichever 3D printer profile the user selected.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import trimesh

from backend.printer_profiles import get_printer_by_id, load_printer_config
from backend.security import ensure_within_dir
from cad.build_print_plates import (
    DEFAULT_MARGIN_MM,
    DEFAULT_SPACING_MM,
    VARIANT_ORDER,
    VARIANTS,
    build_plate_3mf_bytes,
    load_variant_parts,
    pack_variant_plates,
    render_print_guide_markdown,
    resolve_variant,
)

ROOT = Path(__file__).resolve().parent.parent


def _resolve_bed(
    printer_id: Optional[str] = None,
    bed_x_mm: Optional[float] = None,
    bed_y_mm: Optional[float] = None,
    bed_z_mm: Optional[float] = None,
) -> Tuple[str, str, float, float, float]:
    """Resolve printer profile (id, name, x, y, z)."""
    if bed_x_mm is not None and bed_y_mm is not None:
        bx = max(100.0, min(1000.0, float(bed_x_mm)))
        by = max(100.0, min(1000.0, float(bed_y_mm)))
        bz = max(100.0, min(1000.0, float(bed_z_mm or 250.0)))
        return ("custom", f"Custom ({bx:.0f}×{by:.0f}×{bz:.0f} mm)", bx, by, bz)

    cfg = load_printer_config()
    custom_vol = cfg.get("custom_volume_mm")
    target_id = printer_id or str(cfg.get("default_printer_id") or "bambu_h2d_h2c")
    prof = get_printer_by_id(target_id, custom_volume_mm=custom_vol)
    if prof is None:
        prof = get_printer_by_id("bambu_h2d_h2c", custom_volume_mm=custom_vol)
    assert prof is not None
    vol = prof.get("build_volume_mm") or [220.0, 220.0, 220.0]
    return (
        str(prof["id"]),
        str(prof["name"]),
        float(vol[0]),
        float(vol[1]),
        float(vol[2]),
    )


def list_print_kits(
    printer_id: Optional[str] = None,
    bed_x_mm: Optional[float] = None,
    bed_y_mm: Optional[float] = None,
    bed_z_mm: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute live plate layouts for all six kits for the selected printer."""
    pid, pname, bx, by, bz = _resolve_bed(printer_id, bed_x_mm, bed_y_mm, bed_z_mm)
    kits: List[Dict[str, Any]] = []

    for vid in VARIANT_ORDER:
        meta = VARIANTS[vid]
        parts = load_variant_parts(vid)
        total_pieces = sum(p.qty for p in parts)
        total_grams = round(sum(p.grams_each * p.qty for p in parts), 1)
        est_cost = round(total_grams / 1000.0 * 18.0, 2)
        max_part_xy = [
            round(max(p.dims_mm[0] for p in parts), 1),
            round(max(p.dims_mm[1] for p in parts), 1),
        ]

        try:
            plates = pack_variant_plates(
                vid,
                bed_x_mm=bx,
                bed_y_mm=by,
                bed_z_mm=bz,
                spacing_mm=DEFAULT_SPACING_MM,
                margin_mm=DEFAULT_MARGIN_MM,
            )
            fits = True
            fit_error = None
            plate_list = [
                {
                    "plate": p.plate_number,
                    "filename": f"plate_{p.plate_number:02d}.3mf",
                    "piece_count": len(p.items),
                    "est_pla_grams": p.total_grams,
                    "max_z_mm": p.max_z_mm,
                    "parts": p.part_summary,
                    "download_url": f"/api/printers/kits/{vid}/plate/{p.plate_number}.3mf?printer_id={pid}",
                }
                for p in plates
            ]
        except ValueError as exc:
            fits = False
            fit_error = str(exc)
            plate_list = []

        kits.append({
            "id": vid,
            "name": meta["name"],
            "short_name": meta["short_name"],
            "summary": meta["summary"],
            "upgrade_from": meta.get("upgrade_from"),
            "hardware_status": meta["hardware_status"],
            "slicer_notes": meta["slicer_notes"],
            "fits_printer": fits,
            "fit_error": fit_error,
            "plate_count": len(plate_list),
            "unique_stls": len(parts),
            "total_pieces": total_pieces,
            "total_est_pla_grams": total_grams,
            "est_filament_cost_usd": est_cost,
            "max_part_xy_mm": max_part_xy,
            "plates": plate_list,
            "zip_download_url": f"/api/printers/kits/{vid}/download?printer_id={pid}",
        })

    return {
        "printer": {
            "id": pid,
            "name": pname,
            "build_volume_mm": [bx, by, bz],
        },
        "kits": kits,
    }


def generate_single_plate_3mf(
    variant_id: str,
    plate_num: int,
    printer_id: Optional[str] = None,
    bed_x_mm: Optional[float] = None,
    bed_y_mm: Optional[float] = None,
    bed_z_mm: Optional[float] = None,
) -> Tuple[str, bytes]:
    """Generate a single `.3mf` plate file in memory for the given variant & printer."""
    variant_id = resolve_variant(variant_id)
    if variant_id not in VARIANTS:
        raise KeyError(f"Unknown hardware variant: {variant_id}")
    _, _, bx, by, bz = _resolve_bed(printer_id, bed_x_mm, bed_y_mm, bed_z_mm)
    plates = pack_variant_plates(variant_id, bed_x_mm=bx, bed_y_mm=by, bed_z_mm=bz)
    if plate_num < 1 or plate_num > len(plates):
        raise IndexError(f"Plate {plate_num} out of range (1..{len(plates)})")
    plate = plates[plate_num - 1]
    raw = build_plate_3mf_bytes(plate, VARIANTS[variant_id]["name"])
    bed_tag = f"{int(round(bx))}x{int(round(by))}"
    filename = f"orbitscan_{variant_id}_{bed_tag}_plate_{plate_num:02d}_of_{len(plates):02d}.3mf"
    return filename, raw


def generate_print_kit_zip(
    variant_id: str,
    printer_id: Optional[str] = None,
    bed_x_mm: Optional[float] = None,
    bed_y_mm: Optional[float] = None,
    bed_z_mm: Optional[float] = None,
    include_stls: bool = True,
    include_mat: bool = True,
) -> Tuple[str, bytes]:
    """Build a complete ready-to-print `.zip` kit tailored to the selected printer."""
    variant_id = resolve_variant(variant_id)
    if variant_id not in VARIANTS:
        raise KeyError(f"Unknown hardware variant: {variant_id}")
    meta = VARIANTS[variant_id]
    _, pname, bx, by, bz = _resolve_bed(printer_id, bed_x_mm, bed_y_mm, bed_z_mm)
    plates = pack_variant_plates(variant_id, bed_x_mm=bx, bed_y_mm=by, bed_z_mm=bz)
    parts = load_variant_parts(variant_id)
    bed_tag = f"{int(round(bx))}x{int(round(by))}"
    folder = f"orbitscan_{variant_id}_{bed_tag}"

    cache: Dict[Path, trimesh.Trimesh] = {}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        # 1. Pre-packed, pre-duplicated .3mf build plates
        for plate in plates:
            raw_3mf = build_plate_3mf_bytes(plate, meta["name"], mesh_cache=cache)
            zf.writestr(f"{folder}/plates/plate_{plate.plate_number:02d}.3mf", raw_3mf)

        # 2. Human-readable PRINT_GUIDE.md
        guide_md = render_print_guide_markdown(
            variant_id, plates, bx, by, printer_name=pname
        )
        zf.writestr(f"{folder}/PRINT_GUIDE.md", guide_md.encode("utf-8"))

        # 3. Exact variant individual STLs (clearly labeled with quantity when > 1)
        if include_stls:
            for sp in parts:
                stem = sp.filename[:-4] if sp.filename.lower().endswith(".stl") else sp.filename
                out_name = f"{stem}__PRINT_x{sp.qty}.stl" if sp.qty > 1 else sp.filename
                zf.writestr(f"{folder}/individual_stls/{out_name}", sp.stl_path.read_bytes())

        # 4. Matching ArUco calibration mat PDFs
        if include_mat:
            for rel_pdf in meta.get("mat_pdfs", []):
                pdf_path = ROOT / rel_pdf
                if pdf_path.is_file():
                    zf.writestr(f"{folder}/calibration_mats/{pdf_path.name}", pdf_path.read_bytes())

        # 5. Wiring and electronics docs for the motorized and upgrade kits
        for rel_doc in meta.get("docs", []):
            doc = ROOT / rel_doc
            zf.writestr(f"{folder}/docs/{doc.name}", doc.read_bytes())

    return f"{folder}_print_kit.zip", buf.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
# Safe Allowlisted Local Slicer Detection & 1-Click Open (Bambu / Orca / Prusa)
# ─────────────────────────────────────────────────────────────────────────────

_LOCAL_SLICERS: List[Dict[str, Any]] = [
    {
        "id": "bambu_studio",
        "name": "Bambu Studio",
        "mac_paths": ["/Applications/BambuStudio.app", "/Applications/Bambu Studio.app"],
        "cli_bins": ["bambu-studio", "BambuStudio"],
    },
    {
        "id": "orca_slicer",
        "name": "OrcaSlicer",
        "mac_paths": ["/Applications/OrcaSlicer.app"],
        "cli_bins": ["orca-slicer", "OrcaSlicer"],
    },
    {
        "id": "prusa_slicer",
        "name": "PrusaSlicer",
        "mac_paths": [
            "/Applications/PrusaSlicer.app",
            "/Applications/Original Prusa Drivers/PrusaSlicer.app",
        ],
        "cli_bins": ["prusa-slicer", "PrusaSlicer"],
    },
]


def detect_local_slicers() -> List[Dict[str, Any]]:
    """Return strictly allowlisted local slicers and whether each is installed."""
    out: List[Dict[str, Any]] = []
    for entry in _LOCAL_SLICERS:
        found: Optional[str] = None
        if sys.platform == "darwin":
            for mp in entry["mac_paths"]:
                if Path(mp).exists():
                    found = mp
                    break
        if found is None:
            for b in entry["cli_bins"]:
                w = shutil.which(b)
                if w:
                    found = w
                    break
        out.append({
            "id": entry["id"],
            "name": entry["name"],
            "installed": found is not None,
            "path": found,
        })
    return out


def launch_3mf_in_slicer(
    file_path: Path,
    *,
    slicer_id: str = "auto",
) -> Dict[str, Any]:
    """Open an already-staged local `.3mf` file in an allowlisted local slicer."""
    filename = file_path.name
    installed = [s for s in detect_local_slicers() if s["installed"]]
    chosen: Optional[Dict[str, Any]] = None
    req = (slicer_id or "auto").strip().lower()
    if req in ("", "auto"):
        chosen = installed[0] if installed else None
    else:
        for s in installed:
            if s["id"].lower() == req or s["name"].lower() == req:
                chosen = s
                break

    if chosen is None:
        return {
            "ok": True,
            "launched": False,
            "slicer": None,
            "filename": filename,
            "message": "No local Bambu Studio / OrcaSlicer / PrusaSlicer found — download the .3mf file directly instead.",
        }

    if os.environ.get("ORBITSCAN_SKIP_SLICER_LAUNCH") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
        return {
            "ok": True,
            "launched": False,
            "simulated": True,
            "slicer": chosen["name"],
            "filename": filename,
            "message": f"Staged {filename} (dry-run verified for {chosen['name']}).",
        }

    slicer_path = str(chosen["path"])
    if sys.platform == "darwin" and slicer_path.endswith(".app"):
        subprocess.Popen(
            ["/usr/bin/open", "-a", slicer_path, str(file_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
        )
    else:
        subprocess.Popen(
            [slicer_path, str(file_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
        )
    return {
        "ok": True,
        "launched": True,
        "slicer": chosen["name"],
        "filename": filename,
        "message": f"Opened {filename} directly in {chosen['name']}!",
    }


def open_plate_in_local_slicer(
    variant_id: str,
    plate_num: int,
    *,
    slicer_id: str = "auto",
    printer_id: Optional[str] = None,
    bed_x_mm: Optional[float] = None,
    bed_y_mm: Optional[float] = None,
    bed_z_mm: Optional[float] = None,
    scans_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generate a `.3mf` plate inside `scans/_print_plates/` and open it in an allowlisted local slicer."""
    filename, raw = generate_single_plate_3mf(
        variant_id,
        plate_num,
        printer_id=printer_id,
        bed_x_mm=bed_x_mm,
        bed_y_mm=bed_y_mm,
        bed_z_mm=bed_z_mm,
    )
    base_dir = (scans_dir or (ROOT / "scans")) / "_print_plates"
    base_dir.mkdir(parents=True, exist_ok=True)
    out_path = ensure_within_dir(base_dir, base_dir / Path(filename).name)
    out_path.write_bytes(raw)
    return launch_3mf_in_slicer(out_path, slicer_id=slicer_id)
