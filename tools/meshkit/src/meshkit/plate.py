# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read what a Bambu Studio 3MF really contains: settings, materials, nozzle, grams and time.

Works on plates sliced by the toolkit and on projects saved by hand in the app, which may hold no G-code; what a
file does not say is reported as None, never filled in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from meshkit.evidence import file_sha256

SETTING_KEYS = (
    "printer_model", "print_settings_id", "layer_height", "wall_loops", "sparse_infill_density", "brim_type", "brim_width", "curr_bed_type",
    "enable_support", "support_type", "support_style", "support_threshold_angle", "support_on_build_plate_only", "support_top_z_distance",
    "support_bottom_z_distance", "support_object_xy_distance", "support_interface_spacing", "support_bottom_interface_spacing",
    "support_interface_top_layers", "support_interface_bottom_layers", "support_interface_pattern", "support_base_pattern_spacing",
)  # fmt: skip


def _scalar(v: Any) -> Any:
    if isinstance(v, list):
        return v[0] if len(v) == 1 else v
    try:
        return float(v) if "." in v else int(v)
    except (TypeError, ValueError):
        return v


def _materials(cfg: dict[str, Any], object_slots: list[int]) -> dict[str, Any]:
    """Which material prints the part, the support body and the support interface. Slot 0 means the part's own filament."""
    types = cfg.get("filament_type") or []

    def slot_type(slot: Any) -> str | None:
        n = int(slot)
        return types[n - 1] if 1 <= n <= len(types) else None

    parts = sorted({t for t in (slot_type(s) for s in object_slots) if t})
    part = parts[0] if len(parts) == 1 else (parts or None)
    out: dict[str, Any] = {"part": part, "support_body": None, "support_interface": None, "support_strategy": None}
    if "enable_support" not in cfg:
        return out
    if str(cfg["enable_support"]) not in ("1", "true"):
        return {**out, "support_strategy": "none"}
    body, face = cfg.get("support_filament"), cfg.get("support_interface_filament")
    if body is None or face is None or part is None:
        return out
    out["support_body"] = part if int(body) == 0 else slot_type(body)
    out["support_interface"] = out["support_body"] if int(face) == 0 and int(body) != 0 else (part if int(face) == 0 else slot_type(face))
    pair = (out["support_body"], out["support_interface"])
    out["support_strategy"] = {("PETG", "PETG"): "all_petg", ("PETG", "PLA"): "petg_body_pla_interface", ("PLA", "PLA"): "all_pla"}.get(
        pair, "same_as_part" if pair == (part, part) else "other"
    )
    return out


def read_plate(path: str | Path) -> dict[str, Any]:
    """Settings, materials and slicing result of a Bambu 3MF."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Plate not found: {p}")
    if not zipfile.is_zipfile(p):
        raise ValueError(f"{p.name} is not a 3MF archive.")
    with zipfile.ZipFile(p) as zf:
        names = zf.namelist()
        if "Metadata/project_settings.config" not in names:
            raise ValueError(f"{p.name} holds no Bambu Studio settings (Metadata/project_settings.config); it is a plain mesh 3MF.")
        cfg = json.loads(zf.read("Metadata/project_settings.config"))
        model = ET.fromstring(zf.read("Metadata/model_settings.config")) if "Metadata/model_settings.config" in names else None
        info = ET.fromstring(zf.read("Metadata/slice_info.config")) if "Metadata/slice_info.config" in names else None
        ranges = ET.fromstring(zf.read("Metadata/layer_config_ranges.xml")) if "Metadata/layer_config_ranges.xml" in names else None
        sliced = any(n.endswith(".gcode") for n in names)

    slots: set[int] = set()
    object_overrides: dict[str, str] = {}
    for obj in model.iter("object") if model is not None else ():
        meta = {m.get("key"): m.get("value") for m in obj.findall("metadata")}
        own = [int(m.get("value")) for part in obj.iter("part") for m in part.findall("metadata") if m.get("key") == "extruder"]
        slots.update(own or [int(meta.get("extruder") or 1)])
        object_overrides.update({k: v for k, v in meta.items() if k and ("support" in k or k in ("layer_height", "wall_loops"))})

    out: dict[str, Any] = {
        "path": str(p),
        "sha256": file_sha256(p),
        "sliced": sliced,
        "filaments": [
            {"slot": i + 1, "type": t, "profile": (cfg.get("filament_settings_id") or [None] * 99)[i]} for i, t in enumerate(cfg.get("filament_type") or [])
        ],
        "materials": _materials({**cfg, **object_overrides}, sorted(slots) or [1]),
        "settings": {k: _scalar(cfg[k]) if k in cfg else None for k in SETTING_KEYS},
        "object_overrides": object_overrides,
        "layer_ranges": [
            [float(r.get("min_z")), float(r.get("max_z")), float(o.text)]
            for r in (ranges.iter("range") if ranges is not None else ())
            for o in r.findall("option")
            if o.get("opt_key") == "layer_height"
        ],
        "hours": None,
        "support_used": None,
        "nozzles_used": None,
        "used": [],
        "slicer_warnings": [],
    }
    plates = info.findall("plate") if info is not None else []
    if sliced and plates:
        meta = [{m.get("key"): m.get("value") for m in pl.findall("metadata")} for pl in plates]
        out["hours"] = round(sum(float(m.get("prediction") or 0) for m in meta) / 3600.0, 4)
        out["support_used"] = any(m.get("support_used") == "true" for m in meta)
        out["used"] = [
            {"slot": int(f.get("id")), "type": f.get("type"), "grams": float(f.get("used_g")), "for_support": f.get("used_for_support") == "true",
             "for_part": f.get("used_for_object") == "true"}
            for pl in plates for f in pl.findall("filament")
        ]  # fmt: skip
        out["nozzles_used"] = sorted({{"1": "left", "2": "right"}.get(n.get("extruder_id"), n.get("extruder_id")) for pl in plates for n in pl.findall("nozzle")})
        out["slicer_warnings"] = [w.get("msg") or w.get("message") or "" for pl in plates for w in pl.findall("warning")]
    return out
