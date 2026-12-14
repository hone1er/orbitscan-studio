# SPDX-License-Identifier: AGPL-3.0-or-later
"""Curated 3D printer build-volume registry, default-printer persistence, and 3D fit solver.

Supports all popular consumer/prosumer 3D printers plus custom build volumes,
evaluates flat (0°/90°) and diagonal (rotated XY) print-bed fit, and reports
whether each printer can print AutoRig Compact (202 mm) or modular AutoRig XL (<=212 mm) STLs.
"""

from __future__ import annotations

import json
import math
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

ROOT_DIR = Path(__file__).resolve().parent.parent
SCANS_DIR = ROOT_DIR / "scans"

DEFAULT_PRINTER_FALLBACK = "bambu_h2d_h2c"
DEFAULT_CUSTOM_VOLUME: Tuple[float, float, float] = (250.0, 250.0, 250.0)


@dataclass(frozen=True)
class PrinterProfile:
    id: str
    name: str
    brand: str
    build_volume_mm: Tuple[float, float, float]
    notes: str = ""


CURATED_PRINTERS: Tuple[PrinterProfile, ...] = (
    PrinterProfile(
        id="bambu_h2s",
        name="Bambu Lab H2S",
        brand="Bambu Lab",
        build_volume_mm=(340.0, 320.0, 340.0),
        notes="Large single-extruder enclosed CoreXY bed; fits AutoRig Compact & XL STLs effortlessly.",
    ),
    PrinterProfile(
        id="bambu_h2d_h2c",
        name="Bambu Lab H2D / H2C",
        brand="Bambu Lab",
        build_volume_mm=(325.0, 320.0, 320.0),
        notes="Dual-nozzle enclosed CoreXY flagship; ideal for multi-material PETG/ASA parts.",
    ),
    PrinterProfile(
        id="bambu_x1c_p1s_a1",
        name="Bambu Lab X1C / P1S / P1P / A1",
        brand="Bambu Lab",
        build_volume_mm=(256.0, 256.0, 256.0),
        notes="Popular 256 mm cube bed; prints all Compact and modular AutoRig XL STLs.",
    ),
    PrinterProfile(
        id="bambu_a1_mini",
        name="Bambu Lab A1 Mini",
        brand="Bambu Lab",
        build_volume_mm=(180.0, 180.0, 180.0),
        notes="Compact 180 mm bed; great for macro brackets/clips (split larger rig plates).",
    ),
    PrinterProfile(
        id="prusa_mk4s",
        name="Prusa MK4 / MK4S / MK3S+",
        brand="Prusa",
        build_volume_mm=(250.0, 210.0, 220.0),
        notes="Classic 250×210 mm bedslinger; prints AutoRig Compact STLs natively.",
    ),
    PrinterProfile(
        id="prusa_core_one",
        name="Prusa CORE One",
        brand="Prusa",
        build_volume_mm=(250.0, 220.0, 270.0),
        notes="Enclosed 250×220 mm CoreXY; prints both Compact and modular AutoRig XL STLs.",
    ),
    PrinterProfile(
        id="prusa_xl",
        name="Original Prusa XL",
        brand="Prusa",
        build_volume_mm=(360.0, 360.0, 360.0),
        notes="Large 360 mm multi-toolhead bed; fits big automotive/motorcycle parts in one piece.",
    ),
    PrinterProfile(
        id="creality_ender3_v3",
        name="Creality Ender 3 / V3 / KE",
        brand="Creality",
        build_volume_mm=(220.0, 220.0, 250.0),
        notes="Standard 220×220 mm bed; prints all Compact and modular AutoRig XL STLs (<=212 mm).",
    ),
    PrinterProfile(
        id="creality_k1_max",
        name="Creality K1 Max",
        brand="Creality",
        build_volume_mm=(300.0, 300.0, 300.0),
        notes="High-speed 300 mm enclosed CoreXY.",
    ),
    PrinterProfile(
        id="creality_k2_plus",
        name="Creality K2 Plus",
        brand="Creality",
        build_volume_mm=(350.0, 350.0, 350.0),
        notes="350 mm enclosed multicolor CoreXY; handles large fairings and floorboards.",
    ),
    PrinterProfile(
        id="voron_24_350",
        name="Voron 2.4 / Trident 350",
        brand="Voron",
        build_volume_mm=(350.0, 350.0, 350.0),
        notes="Open-source 350 mm CoreXY workhorse for high-temp ABS/ASA engineering parts.",
    ),
    PrinterProfile(
        id="elegoo_neptune4_max",
        name="Elegoo Neptune 4 Max",
        brand="Elegoo",
        build_volume_mm=(420.0, 420.0, 480.0),
        notes="Extra-large 420×420 mm bed; fits up to ~450 mm diagonal parts in a single print.",
    ),
    PrinterProfile(
        id="qidi_plus4",
        name="QIDI Plus4",
        brand="QIDI",
        build_volume_mm=(305.0, 305.0, 280.0),
        notes="Actively heated 305 mm chamber for warp-free PA-CF, ABS, and ASA.",
    ),
    PrinterProfile(
        id="anycubic_kobra3_max",
        name="Anycubic Kobra 3 Max",
        brand="Anycubic",
        build_volume_mm=(420.0, 420.0, 500.0),
        notes="Extra-large 420×420×500 mm bed; ideal for full-length XL scanned panels.",
    ),
)

PRINTER_BY_ID: Dict[str, PrinterProfile] = {p.id: p for p in CURATED_PRINTERS}


def _config_path() -> Path:
    return SCANS_DIR / "_printer_config.json"


def _normalize_volume(raw: Any) -> Tuple[float, float, float]:
    if isinstance(raw, dict):
        vals = [raw.get("x_mm", raw.get("x")), raw.get("y_mm", raw.get("y")), raw.get("z_mm", raw.get("z"))]
    elif isinstance(raw, (list, tuple)) and len(raw) == 3:
        vals = list(raw)
    else:
        raise ValueError("build_volume_mm / custom_volume_mm must be [x, y, z] or {x, y, z}")

    out: List[float] = []
    for v in vals:
        try:
            f = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError("Printer volume dimensions must be finite numbers") from exc
        if not math.isfinite(f) or f < 50.0 or f > 2000.0:
            raise ValueError("Printer volume dimensions must be between 50 mm and 2000 mm")
        out.append(round(f, 1))
    return (out[0], out[1], out[2])


def _normalize_part_dims(raw: Union[Sequence[float], Dict[str, Any]]) -> Tuple[float, float, float]:
    if isinstance(raw, dict):
        vals = [raw.get("x"), raw.get("y"), raw.get("z")]
    elif isinstance(raw, (list, tuple)) and len(raw) == 3:
        vals = list(raw)
    else:
        raise ValueError("dimensions_mm must be [x, y, z] or {x, y, z}")

    out: List[float] = []
    for v in vals:
        try:
            f = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError("Part dimensions must be finite positive numbers") from exc
        if not math.isfinite(f) or f <= 0.0 or f > 5000.0:
            raise ValueError("Part dimensions must be between 0 and 5000 mm")
        out.append(round(f, 2))
    return (out[0], out[1], out[2])


def _printer_to_dict(
    pid: str,
    name: str,
    brand: str,
    vol: Tuple[float, float, float],
    notes: str,
) -> Dict[str, Any]:
    bx, by, bz = vol
    return {
        "id": pid,
        "name": name,
        "brand": brand,
        "build_volume_mm": [bx, by, bz],
        "can_print_compact_rig": bool(bx >= 210.0 and by >= 210.0 and bz >= 140.0),
        "can_print_xl_rig_modular": bool(bx >= 212.0 and by >= 212.0 and bz >= 140.0),
        "notes": notes,
    }


def _env_default_printer_id() -> str:
    env_id = os.environ.get("ORBITSCAN_DEFAULT_PRINTER", "").strip().lower()
    if env_id in PRINTER_BY_ID or env_id == "custom":
        return env_id
    return DEFAULT_PRINTER_FALLBACK


def load_printer_config() -> Dict[str, Any]:
    """Load persisted default printer selection (or env/default fallback)."""
    default_id = _env_default_printer_id()
    custom_vol = list(DEFAULT_CUSTOM_VOLUME)
    cfg_path = _config_path()
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                saved_id = str(raw.get("default_printer_id") or "").strip().lower()
                if saved_id in PRINTER_BY_ID or saved_id == "custom":
                    default_id = saved_id
                if "custom_volume_mm" in raw:
                    custom_vol = list(_normalize_volume(raw["custom_volume_mm"]))
        except Exception:
            pass
    return {
        "default_printer_id": default_id,
        "custom_volume_mm": custom_vol,
    }


def save_default_printer(
    printer_id: str,
    custom_volume_mm: Optional[Any] = None,
) -> Dict[str, Any]:
    """Validate and atomically persist default printer configuration."""
    clean_id = str(printer_id or "").strip().lower()
    if clean_id not in PRINTER_BY_ID and clean_id != "custom":
        raise ValueError(f"Unknown printer_id '{printer_id}'")

    cur = load_printer_config()
    vol_tuple = tuple(cur["custom_volume_mm"])
    if custom_volume_mm is not None:
        vol_tuple = _normalize_volume(custom_volume_mm)

    cfg = {
        "default_printer_id": clean_id,
        "custom_volume_mm": [vol_tuple[0], vol_tuple[1], vol_tuple[2]],
    }
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    cfg_path = _config_path()
    tmp = cfg_path.with_name(f"_printer_config.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(cfg_path)
    return list_printers_payload()


def get_printer_by_id(
    printer_id: Optional[str] = None,
    custom_volume_mm: Optional[Any] = None,
) -> Dict[str, Any]:
    """Resolve a printer profile dict by ID (falling back to current default printer)."""
    cfg = load_printer_config()
    pid = str(printer_id or cfg["default_printer_id"]).strip().lower()
    if pid == "custom":
        vol = _normalize_volume(custom_volume_mm) if custom_volume_mm is not None else _normalize_volume(cfg["custom_volume_mm"])
        return _printer_to_dict(
            "custom",
            f"Custom Printer ({int(vol[0])}×{int(vol[1])}×{int(vol[2])} mm)",
            "Custom",
            vol,
            "User-defined custom build volume.",
        )
    prof = PRINTER_BY_ID.get(pid)
    if prof is None:
        raise ValueError(f"Unknown printer_id '{printer_id}'")
    return _printer_to_dict(prof.id, prof.name, prof.brand, prof.build_volume_mm, prof.notes)


def list_printers_payload() -> Dict[str, Any]:
    """Return full payload for GET /api/printers and POST /api/printers/default."""
    cfg = load_printer_config()
    custom_vol = _normalize_volume(cfg["custom_volume_mm"])
    printers = [
        _printer_to_dict(p.id, p.name, p.brand, p.build_volume_mm, p.notes)
        for p in CURATED_PRINTERS
    ]
    printers.append(
        _printer_to_dict(
            "custom",
            f"Custom Printer ({int(custom_vol[0])}×{int(custom_vol[1])}×{int(custom_vol[2])} mm)",
            "Custom",
            custom_vol,
            "User-defined custom build volume.",
        )
    )
    default_printer = get_printer_by_id(cfg["default_printer_id"], custom_vol)
    return {
        "default_printer_id": cfg["default_printer_id"],
        "default_printer": default_printer,
        "custom_volume_mm": [custom_vol[0], custom_vol[1], custom_vol[2]],
        "printers": printers,
    }


def check_part_fit(
    dimensions_mm: Union[Sequence[float], Dict[str, Any]],
    printer_id: Optional[str] = None,
    custom_volume_mm: Optional[Any] = None,
) -> Dict[str, Any]:
    """Check whether a scanned part fits flat (0°/90°) or diagonally (rotated in XY) on a target printer."""
    px, py, pz = _normalize_part_dims(dimensions_mm)
    printer = get_printer_by_id(printer_id, custom_volume_mm)
    bx, by, bz = (float(printer["build_volume_mm"][0]), float(printer["build_volume_mm"][1]), float(printer["build_volume_mm"][2]))

    z_margin = bz - pz

    # 1. Check flat axis-aligned orientations (0° and 90°)
    margin_0 = min(bx - px, by - py, z_margin)
    margin_90 = min(bx - py, by - px, z_margin)
    fits_0 = margin_0 >= 0.0
    fits_90 = margin_90 >= 0.0
    fits_flat = fits_0 or fits_90

    # 2. Check XY rotated orientations (including exact 45° diagonal)
    best_diag_deg = 45
    best_diag_margin = -1e9
    margin_45 = -1e9
    for deg in range(1, 90):
        rad = math.radians(deg)
        c, s = math.cos(rad), math.sin(rad)
        span_x = px * c + py * s
        span_y = px * s + py * c
        m = min(bx - span_x, by - span_y, z_margin)
        if deg == 45:
            margin_45 = m
        if m > best_diag_margin:
            best_diag_margin = m
            best_diag_deg = deg

    fits_diagonal = (not fits_flat) and (best_diag_margin >= 0.0)
    fits = fits_flat or fits_diagonal

    if fits_flat:
        if margin_0 >= margin_90:
            rec_deg = 0
            margin_mm = round(margin_0, 1)
        else:
            rec_deg = 90
            margin_mm = round(margin_90, 1)
        overflow_mm = 0.0
        rot_note = " (rotate 90° on bed)" if rec_deg == 90 else ""
        recommendation = (
            f"Fits flat on {printer['name']} ({int(bx)}×{int(by)}×{int(bz)} mm){rot_note} "
            f"with {margin_mm:.1f} mm margin."
        )
    elif fits_diagonal:
        # Prefer clean 45° when 45° fits with at least 0 mm margin and is close to optimal
        if margin_45 >= 0.0 and (best_diag_margin - margin_45) <= 3.0:
            rec_deg = 45
            margin_mm = round(margin_45, 1)
        else:
            rec_deg = int(best_diag_deg)
            margin_mm = round(best_diag_margin, 1)
        overflow_mm = 0.0
        recommendation = (
            f"Fits diagonally on {printer['name']} ({int(bx)}×{int(by)}×{int(bz)} mm) "
            f"at {rec_deg}° XY rotation with {margin_mm:.1f} mm margin."
        )
    else:
        best_overall_margin = max(margin_0, margin_90, best_diag_margin)
        rec_deg = 45 if best_diag_margin > max(margin_0, margin_90) else (0 if margin_0 >= margin_90 else 90)
        margin_mm = round(best_overall_margin, 1)
        overflow_mm = round(abs(best_overall_margin), 1)
        if z_margin < 0.0 and min(bx - px, by - py) >= 0.0:
            recommendation = (
                f"Height ({pz:.1f} mm) exceeds {printer['name']} Z-axis ({int(bz)} mm) by {abs(z_margin):.1f} mm — "
                "lay part flat or split in your slicer."
            )
        else:
            recommendation = (
                f"Exceeds {printer['name']} ({int(bx)}×{int(by)}×{int(bz)} mm) by {overflow_mm:.1f} mm "
                "even when rotated diagonally — split into keyed sections with dowel pins in your slicer "
                "or select a larger printer (e.g., Elegoo Neptune 4 Max / Anycubic Kobra 3 Max)."
            )

    return {
        "printer_id": printer["id"],
        "printer_name": printer["name"],
        "brand": printer["brand"],
        "build_volume_mm": printer["build_volume_mm"],
        "dimensions_mm": [px, py, pz],
        "fits": fits,
        "fits_flat": fits_flat,
        "fits_diagonal": fits_diagonal,
        "recommended_rotation_deg": rec_deg,
        "margin_mm": margin_mm,
        "overflow_mm": overflow_mm,
        "recommendation": recommendation,
    }
