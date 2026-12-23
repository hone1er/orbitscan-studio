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

from backend.calibration_mat import (
    XL_PLATTER_MARKER_ID_BASE,
    XL_PLATTER_MARKERS_PER_WEDGE,
    XL_PLATTER_WEDGE_COUNT,
    build_multicolor_calibration_mat_3mf,
)
from backend import process_launcher
from backend.printer_profiles import get_printer_by_id, load_printer_config
from backend.security import ensure_within_dir
from cad.build_print_plates import (
    DEFAULT_MARGIN_MM,
    DEFAULT_SPACING_MM,
    VARIANT_ORDER,
    VARIANTS,
    build_plate_3mf_bytes,
    guide_images,
    load_variant_parts,
    pack_variant_plates,
    render_print_guide_markdown,
    resolve_variant,
)

ROOT = Path(__file__).resolve().parent.parent

# Kits whose single-color platter / rim wedges can be swapped 1-for-1 with built-in multi-color ArUco platters
_MULTICOLOR_PLATTER_SPECS: Dict[str, Dict[str, Any]] = {
    "compact_manual_zero_hw": {
        "replace_stl": "02_geared_platter.stl",
        "preset": "compact_platter",
        "count": 1,
        "dims_mm": [202.0, 202.0, 16.0],
        "grams_each": 167.0,
    },
    "compact_motorized": {
        "replace_stl": "02_geared_platter.stl",
        "preset": "compact_platter",
        "count": 1,
        "dims_mm": [202.0, 202.0, 16.0],
        "grams_each": 167.0,
    },
    "xl_manual_zero_hw": {
        "replace_stl": "02b_xl_platter_rim_wedge_x8.stl",
        "preset": "xl_platter",
        "count": XL_PLATTER_WEDGE_COUNT,
        "dims_mm": [211.9, 198.7, 12.0],
        "grams_each": 122.0,
    },
    "xl_motorized": {
        "replace_stl": "02b_xl_platter_rim_wedge_x8.stl",
        "preset": "xl_platter",
        "count": XL_PLATTER_WEDGE_COUNT,
        "dims_mm": [211.9, 198.7, 12.0],
        "grams_each": 122.0,
    },
}

_XL_WEDGE_CLOCK = ("12 o'clock", "1:30", "3 o'clock", "4:30", "6 o'clock", "7:30", "9 o'clock", "10:30")


def _multicolor_spec_for(variant_id: str, multicolor_platter: bool) -> Optional[Dict[str, Any]]:
    if not multicolor_platter:
        return None
    return _MULTICOLOR_PLATTER_SPECS.get(resolve_variant(variant_id))


def _multicolor_plate_entries(
    variant_id: str,
    spec: Dict[str, Any],
    start_plate_num: int,
    printer_id: str,
) -> List[Dict[str, Any]]:
    """Build plate summary dicts for the pre-colored multi-color ArUco platter plate(s)."""
    preset = str(spec["preset"])
    count = int(spec["count"])
    dims = list(spec["dims_mm"])
    grams = float(spec["grams_each"])
    entries: List[Dict[str, Any]] = []
    for idx in range(1, count + 1):
        plate_num = start_plate_num + idx - 1
        if preset == "xl_platter":
            id_lo = XL_PLATTER_MARKER_ID_BASE + (idx - 1) * XL_PLATTER_MARKERS_PER_WEDGE
            id_hi = id_lo + XL_PLATTER_MARKERS_PER_WEDGE - 1
            clock = _XL_WEDGE_CLOCK[idx - 1]
            dots = "1 dot" if idx == 1 else f"{idx} dots"
            part_label = f"XL Multi-Color ArUco Wedge {idx}/8 ({clock} · IDs {id_lo}–{id_hi} · {dots})"
            fname = f"plate_{plate_num:02d}_xl_multicolor_wedge_{idx}_of_8.3mf"
        else:
            part_label = "Compact Built-In Multi-Color ArUco Platter (202×202 mm · White + Black)"
            fname = f"plate_{plate_num:02d}_compact_multicolor_platter.3mf"
        entries.append({
            "plate": plate_num,
            "filename": fname,
            "piece_count": 1,
            "est_pla_grams": round(grams, 1),
            "max_z_mm": round(dims[2], 1),
            "multicolor": True,
            "multicolor_preset": preset,
            "multicolor_wedge": idx if preset == "xl_platter" else 1,
            "multicolor_badge": "2-Color · White + Black Pre-Set",
            "parts": [
                {
                    "filename": part_label,
                    "qty_on_plate": 1,
                    "grams_each": round(grams, 1),
                    "dims_mm": dims,
                    "description": "Prints top-face-down (zero supports, 3 swaps at bottom 0.6 mm). Slot 1: Matte White PLA, Slot 2: Matte Black PLA.",
                }
            ],
            "download_url": f"/api/printers/kits/{variant_id}/plate/{plate_num}.3mf?printer_id={printer_id}&multicolor_platter=true",
        })
    return entries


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
    multicolor_platter: bool = False,
) -> Dict[str, Any]:
    """Compute live plate layouts for all six kits for the selected printer."""
    pid, pname, bx, by, bz = _resolve_bed(printer_id, bed_x_mm, bed_y_mm, bed_z_mm)
    kits: List[Dict[str, Any]] = []

    for vid in VARIANT_ORDER:
        meta = VARIANTS[vid]
        supports_mc = vid in _MULTICOLOR_PLATTER_SPECS
        mc_spec = _multicolor_spec_for(vid, multicolor_platter)
        extra_exclude = {str(mc_spec["replace_stl"])} if mc_spec else None

        parts = load_variant_parts(vid, extra_exclude_files=extra_exclude)
        total_pieces = sum(p.qty for p in parts) + (int(mc_spec["count"]) if mc_spec else 0)
        total_grams = round(
            sum(p.grams_each * p.qty for p in parts)
            + (float(mc_spec["grams_each"]) * int(mc_spec["count"]) if mc_spec else 0.0),
            1,
        )
        est_cost = round(total_grams / 1000.0 * 18.0, 2)
        all_x = [p.dims_mm[0] for p in parts] + ([float(mc_spec["dims_mm"][0])] if mc_spec else [])
        all_y = [p.dims_mm[1] for p in parts] + ([float(mc_spec["dims_mm"][1])] if mc_spec else [])
        max_part_xy = [round(max(all_x), 1), round(max(all_y), 1)]
        mc_qs = "&multicolor_platter=true" if mc_spec else ""

        try:
            plates = pack_variant_plates(
                vid,
                bed_x_mm=bx,
                bed_y_mm=by,
                bed_z_mm=bz,
                spacing_mm=DEFAULT_SPACING_MM,
                margin_mm=DEFAULT_MARGIN_MM,
                extra_exclude_files=extra_exclude,
            )
            if mc_spec:
                mc_w, mc_d, mc_z = (float(v) for v in mc_spec["dims_mm"])
                if mc_z > bz + 1e-6 or not (
                    (mc_w <= bx - 2.0 and mc_d <= by - 2.0) or (mc_d <= bx - 2.0 and mc_w <= by - 2.0)
                ):
                    raise ValueError(
                        f"Multi-color platter ({mc_w:.1f}×{mc_d:.1f} mm) does not fit on {bx:.0f}×{by:.0f} mm bed"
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
                    "multicolor": False,
                    "parts": p.part_summary,
                    "download_url": f"/api/printers/kits/{vid}/plate/{p.plate_number}.3mf?printer_id={pid}{mc_qs}",
                }
                for p in plates
            ]
            if mc_spec:
                plate_list.extend(
                    _multicolor_plate_entries(vid, mc_spec, start_plate_num=len(plate_list) + 1, printer_id=pid)
                )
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
            "supports_multicolor_platter": supports_mc,
            "multicolor_platter": bool(mc_spec),
            "fits_printer": fits,
            "fit_error": fit_error,
            "plate_count": len(plate_list),
            "unique_stls": len(parts) + (1 if mc_spec else 0),
            "total_pieces": total_pieces,
            "total_est_pla_grams": total_grams,
            "est_filament_cost_usd": est_cost,
            "max_part_xy_mm": max_part_xy,
            "plates": plate_list,
            "zip_download_url": f"/api/printers/kits/{vid}/download?printer_id={pid}{mc_qs}",
        })

    return {
        "printer": {
            "id": pid,
            "name": pname,
            "build_volume_mm": [bx, by, bz],
        },
        "multicolor_platter": bool(multicolor_platter),
        "kits": kits,
    }


def generate_single_plate_3mf(
    variant_id: str,
    plate_num: int,
    printer_id: Optional[str] = None,
    bed_x_mm: Optional[float] = None,
    bed_y_mm: Optional[float] = None,
    bed_z_mm: Optional[float] = None,
    multicolor_platter: bool = False,
) -> Tuple[str, bytes]:
    """Generate a single `.3mf` plate file in memory for the given variant & printer."""
    variant_id = resolve_variant(variant_id)
    if variant_id not in VARIANTS:
        raise KeyError(f"Unknown hardware variant: {variant_id}")
    _, _, bx, by, bz = _resolve_bed(printer_id, bed_x_mm, bed_y_mm, bed_z_mm)
    mc_spec = _multicolor_spec_for(variant_id, multicolor_platter)
    extra_exclude = {str(mc_spec["replace_stl"])} if mc_spec else None
    plates = pack_variant_plates(
        variant_id, bed_x_mm=bx, bed_y_mm=by, bed_z_mm=bz, extra_exclude_files=extra_exclude
    )
    mc_count = int(mc_spec["count"]) if mc_spec else 0
    total_plates = len(plates) + mc_count
    if plate_num < 1 or plate_num > total_plates:
        raise IndexError(f"Plate {plate_num} out of range (1..{total_plates})")
    bed_tag = f"{int(round(bx))}x{int(round(by))}"
    if mc_spec and plate_num > len(plates):
        mc_idx = plate_num - len(plates)
        preset = str(mc_spec["preset"])
        raw = build_multicolor_calibration_mat_3mf(preset, plate=mc_idx)
        if preset == "xl_platter":
            filename = f"orbitscan_{variant_id}_{bed_tag}_plate_{plate_num:02d}_xl_multicolor_wedge_{mc_idx}_of_{mc_count}.3mf"
        else:
            filename = f"orbitscan_{variant_id}_{bed_tag}_plate_{plate_num:02d}_compact_multicolor_platter.3mf"
        return filename, raw
    plate = plates[plate_num - 1]
    raw = build_plate_3mf_bytes(plate, VARIANTS[variant_id]["name"])
    filename = f"orbitscan_{variant_id}_{bed_tag}_plate_{plate_num:02d}_of_{total_plates:02d}.3mf"
    return filename, raw


def generate_print_kit_zip(
    variant_id: str,
    printer_id: Optional[str] = None,
    bed_x_mm: Optional[float] = None,
    bed_y_mm: Optional[float] = None,
    bed_z_mm: Optional[float] = None,
    include_stls: bool = True,
    include_mat: bool = True,
    multicolor_platter: bool = False,
) -> Tuple[str, bytes]:
    """Build a complete ready-to-print `.zip` kit tailored to the selected printer."""
    variant_id = resolve_variant(variant_id)
    if variant_id not in VARIANTS:
        raise KeyError(f"Unknown hardware variant: {variant_id}")
    meta = VARIANTS[variant_id]
    _, pname, bx, by, bz = _resolve_bed(printer_id, bed_x_mm, bed_y_mm, bed_z_mm)
    mc_spec = _multicolor_spec_for(variant_id, multicolor_platter)
    extra_exclude = {str(mc_spec["replace_stl"])} if mc_spec else None
    plates = pack_variant_plates(
        variant_id, bed_x_mm=bx, bed_y_mm=by, bed_z_mm=bz, extra_exclude_files=extra_exclude
    )
    parts = load_variant_parts(variant_id, extra_exclude_files=extra_exclude)
    bed_tag = f"{int(round(bx))}x{int(round(by))}"
    mc_tag = "_multicolor" if mc_spec else ""
    folder = f"orbitscan_{variant_id}_{bed_tag}{mc_tag}"

    cache: Dict[Path, trimesh.Trimesh] = {}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        # 1. Pre-packed, pre-duplicated .3mf build plates (single-color parts)
        for plate in plates:
            raw_3mf = build_plate_3mf_bytes(plate, meta["name"], mesh_cache=cache)
            zf.writestr(f"{folder}/plates/plate_{plate.plate_number:02d}.3mf", raw_3mf)

        # 1b. Pre-colored multi-color ArUco platter plate(s) replacing the single-color platter/wedges
        mc_notes: List[str] = []
        if mc_spec:
            preset = str(mc_spec["preset"])
            mc_count = int(mc_spec["count"])
            for idx in range(1, mc_count + 1):
                pnum = len(plates) + idx
                raw_mc = build_multicolor_calibration_mat_3mf(preset, plate=idx)
                if preset == "xl_platter":
                    fname = f"plate_{pnum:02d}_xl_multicolor_wedge_{idx}_of_{mc_count}.3mf"
                    id_lo = XL_PLATTER_MARKER_ID_BASE + (idx - 1) * XL_PLATTER_MARKERS_PER_WEDGE
                    mc_notes.append(f"- `{fname}` — XL Multi-Color ArUco Wedge {idx}/8 (IDs {id_lo}–{id_lo + 2}, {idx} inner-hub dot(s))")
                else:
                    fname = f"plate_{pnum:02d}_compact_multicolor_platter.3mf"
                    mc_notes.append(f"- `{fname}` — Built-In Multi-Color ArUco Platter (202×202 mm)")
                zf.writestr(f"{folder}/plates/{fname}", raw_mc)

        # 2. Human-readable PRINT_GUIDE.md
        guide_md = render_print_guide_markdown(
            variant_id, plates, bx, by, printer_name=pname
        )
        if mc_notes:
            guide_md += (
                "\n\n## Built-In Multi-Color ArUco Platter Plates (Pre-Colored Bambu Studio `.3mf`)\n\n"
                "The single-color platter / rim wedges were removed from the plates above and replaced with these "
                "pre-colored plates (**Slot 1: Matte White PLA `#F4F4F2`**, **Slot 2: Matte Black PLA `#141414`**, "
                "prints top-face-down with zero supports and only 3 swaps in the bottom 0.6 mm):\n\n"
                + "\n".join(mc_notes)
                + "\n"
            )
        zf.writestr(f"{folder}/PRINT_GUIDE.md", guide_md.encode("utf-8"))
        for rel, source in guide_images(guide_md).items():
            zf.writestr(f"{folder}/{rel}", source.read_bytes())

        # 3. Exact variant individual STLs (omitting the replaced single-color platter/wedges when multi-color is ON)
        if include_stls:
            for sp in parts:
                stem = sp.filename[:-4] if sp.filename.lower().endswith(".stl") else sp.filename
                out_name = f"{stem}__PRINT_x{sp.qty}.stl" if sp.qty > 1 else sp.filename
                zf.writestr(f"{folder}/individual_stls/{out_name}", sp.stl_path.read_bytes())

        # 4. Matching ArUco calibration mat PDFs (only when single-color platter is chosen, or always as backup)
        if include_mat and not mc_spec:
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
    """Open an already-staged local `.3mf` or `.stl` file in an allowlisted local slicer."""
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
            "message": "No local Bambu Studio / OrcaSlicer / PrusaSlicer found — download the file instead.",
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
        process_launcher.popen_cmd(
            ["/usr/bin/open", "-a", slicer_path, str(file_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        process_launcher.popen_cmd(
            [slicer_path, str(file_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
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
    multicolor_platter: bool = False,
) -> Dict[str, Any]:
    """Generate a `.3mf` plate inside `scans/_print_plates/` and open it in an allowlisted local slicer."""
    filename, raw = generate_single_plate_3mf(
        variant_id,
        plate_num,
        printer_id=printer_id,
        bed_x_mm=bed_x_mm,
        bed_y_mm=bed_y_mm,
        bed_z_mm=bed_z_mm,
        multicolor_platter=multicolor_platter,
    )
    base_dir = (scans_dir or (ROOT / "scans")) / "_print_plates"
    base_dir.mkdir(parents=True, exist_ok=True)
    out_path = ensure_within_dir(base_dir, base_dir / Path(filename).name)
    out_path.write_bytes(raw)
    return launch_3mf_in_slicer(out_path, slicer_id=slicer_id)
