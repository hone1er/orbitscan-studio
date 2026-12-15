# SPDX-License-Identifier: AGPL-3.0-or-later
"""1-call part workspace preparation for NAS inbox drops and uploaded scan/photo folders.

Separates 3D scans (preserving per-scan `.mtl` and UV texture companions even across multi-zip drops),
auto-converts standalone `.usdz` scans via headless Blender when needed, deduplicates `.heic`/`.jpg` reference
photo pairs into `photos/`, parses `notes.txt` answers (distinguishing concrete answers, `"you decide"` choices,
and blank fields), runs `scan_triage` on each scan, and packs `work/photos_sheet.png`.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from meshkit.evidence import set_verdict
from meshkit.io_utils import to_json_safe

MESH_EXTS = {".obj", ".stl", ".ply", ".3mf", ".glb"}
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
HEIC_EXTS = {".heic", ".heif"}
NOTES_NAME_RE = re.compile(r"(?i)^notes(\.txt)*(\.rtf)?$")
TEMPLATE_SKIP = {"readme.txt", "notes-template.txt", "notes-example.txt"}
AGENT_DECIDES_RE = re.compile(
    r"(?i)\b(you\s+decide|up\s+to\s+you|your\s+call|your\s+choice|auto|agent\s+decides|whatever\s+works\s+best)\b"
)
MM_MEASUREMENT_RE = re.compile(r"(?i)(?<![a-z0-9])(\d+(?:\.\d+)?)\s*mm\b")

FIELD_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("part", ("part", "part name", "item", "product")),
    ("compatibility", ("what it fits", "fits", "compatibility", "vehicle", "machine")),
    ("material", ("material", "filament")),
    ("quantity", ("how many to print", "quantity", "qty", "count")),
    ("measurement_primary", ("one real measurement", "scale measurement", "known measurement", "real measurement")),
    ("measurements_other", ("other measurements", "measurements", "dimensions")),
    ("holes", ("holes", "mounting holes")),
    ("non_plastic_hardware", ("hardware in the scan", "hardware", "non-plastic hardware")),
    ("damage", ("damage to repair", "damage", "repairs")),
    ("mating_and_pass_through", ("what passes through", "mating", "pass-through", "clearance")),
    ("wall_and_inside", ("inside / wall thickness", "wall thickness", "inside", "wall")),
    ("logos_and_text", ("logos or text", "logos", "text", "markings")),
    ("supports", ("supports", "support", "support strategy")),
    ("test_piece", ("test piece first", "test piece", "coupon")),
    ("shop_listing", ("shop listing", "store listing", "storefront", "list in store")),
    ("store_status", ("store status", "listing status")),
    ("price", ("price", "retail price")),
    ("extra", ("anything else", "notes", "extra")),
    ("model", ("model",)),
)


def _canonical_field_key(raw_key: str) -> str:
    cleaned = re.sub(r"\([^)]*\)", "", raw_key).strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    for canonical, prefixes in FIELD_ALIASES:
        for pref in prefixes:
            if cleaned == pref or cleaned.startswith(pref):
                return canonical
    return re.sub(r"[^a-z0-9]+", "_", cleaned).strip("_") or "note"


def _read_notes_text(path: Path) -> str:
    if path.suffix.lower() == ".rtf":
        proc = subprocess.run(
            ["textutil", "-convert", "txt", "-stdout", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout[:30000]
    return path.read_text(encoding="utf-8", errors="replace")[:30000]


def parse_notes_text(text: str) -> dict[str, Any]:
    """Parse structured `key: value` lines and freeform measurements from `notes.txt`."""
    fields: dict[str, dict[str, str]] = {}
    freeform_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(("fill in what you know", "example only")):
            continue
        if ":" in line:
            k_part, v_part = line.split(":", 1)
            if len(k_part.strip()) <= 95 and not k_part.strip().startswith(("http", "//")):
                key = _canonical_field_key(k_part)
                val = v_part.strip()
                if not val:
                    status = "blank"
                elif AGENT_DECIDES_RE.search(val):
                    status = "agent_decides"
                else:
                    status = "provided"
                fields[key] = {"value": val, "status": status, "raw_line": line}
                continue
        freeform_lines.append(line)

    # Extract explicit millimeter mentions across measurement/hole/mating/freeform lines (excluding default wall thickness only if needed)
    mm_mentions: list[dict[str, Any]] = []
    for key, info in fields.items():
        if key in ("model", "price", "quantity"):
            continue
        val = info["value"]
        for m in MM_MEASUREMENT_RE.finditer(val):
            mm_mentions.append({"field": key, "mm": float(m.group(1)), "context": val})
    for line in freeform_lines:
        for m in MM_MEASUREMENT_RE.finditer(line):
            mm_mentions.append({"field": "freeform", "mm": float(m.group(1)), "context": line})

    scale_candidates = [
        x for x in mm_mentions if x["field"] in ("measurement_primary", "measurements_other", "holes", "mating_and_pass_through", "freeform")
    ]
    answered = [k for k, v in fields.items() if v["status"] in ("provided", "agent_decides") and k != "model"]
    blank = [k for k, v in fields.items() if v["status"] == "blank"]
    return {
        "fields": fields,
        "freeform_lines": freeform_lines,
        "answered_keys": answered,
        "blank_keys": blank,
        "extracted_measurements_mm": mm_mentions,
        "has_scale_measurement_in_notes": bool(scale_candidates),
    }


def _referenced_mtl_files_and_textures(obj_path: Path) -> set[Path]:
    """Find `.mtl` and texture image files sitting next to or referenced by `obj_path`."""
    companions: set[Path] = set()
    parent = obj_path.parent
    try:
        with obj_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for idx, line in enumerate(fh):
                if idx > 5000:
                    break
                s = line.strip()
                if s.lower().startswith("mtllib "):
                    rel = s[7:].strip()
                    cand = (parent / rel).resolve()
                    if cand.is_file():
                        companions.add(cand)
    except OSError:
        pass
    for mtl in parent.glob("*.mtl"):
        companions.add(mtl.resolve())
    for mtl in list(companions):
        if mtl.suffix.lower() != ".mtl":
            continue
        try:
            for line in mtl.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if s.lower().startswith(("map_", "bump ", "disp ", "decal ", "norm ")):
                    parts = s.split()
                    if len(parts) >= 2:
                        tex = (mtl.parent / parts[-1]).resolve()
                        if tex.is_file():
                            companions.add(tex)
        except OSError:
            pass
    # Also treat common scanner texture filenames in the exact same directory as an .obj/.mtl as scan textures
    for img in parent.iterdir():
        if img.is_file() and img.suffix.lower() in PHOTO_EXTS:
            low = img.name.lower()
            if low.startswith(("tex_", "texture", "baked", "material", "atlas")) or low == f"{obj_path.stem.lower()}.jpg" or low == f"{obj_path.stem.lower()}.png":
                companions.add(img.resolve())
    return companions


def _convert_usdz_to_obj(usdz_path: Path, out_obj: Path, blender_bin: str) -> tuple[bool, str]:
    if not Path(blender_bin).is_file():
        return False, f"Blender binary not found at {blender_bin}; cannot auto-convert {usdz_path.name}"
    out_obj.parent.mkdir(parents=True, exist_ok=True)
    expr = (
        "import bpy\n"
        "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
        f"bpy.ops.wm.usd_import(filepath={str(usdz_path)!r})\n"
        f"bpy.ops.wm.obj_export(filepath={str(out_obj)!r}, forward_axis='Y', up_axis='Z')\n"
    )
    proc = subprocess.run(
        [blender_bin, "--background", "--factory-startup", "--python-expr", expr],
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    if proc.returncode == 0 and out_obj.is_file() and out_obj.stat().st_size > 0:
        return True, ""
    return False, f"Blender USDZ conversion failed for {usdz_path.name}: {(proc.stderr or proc.stdout).strip()[-300:]}"


def prepare_part_workspace(
    part_dir: str | Path,
    triage_scans: bool = True,
    build_photo_sheet: bool = True,
    blender_bin: str = "/opt/homebrew/bin/blender",
) -> dict[str, Any]:
    """Sort `<part_dir>/source/` into `scans/` and `photos/`, parse `notes.txt`, triage scans, and build `work/photos_sheet.png`."""
    from meshkit.tools import photo_sheet, scan_triage

    root = Path(part_dir).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Part directory not found: {root}")

    src_root = root / "source" if (root / "source").is_dir() else root
    scans_dir = root / "scans"
    photos_dir = root / "photos"
    work_dir = root / "work"
    scans_dir.mkdir(parents=True, exist_ok=True)
    photos_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    warnings: list[str] = []

    # 1. Locate & parse notes.txt
    notes_path: Path | None = None
    for search_dir in ([src_root, root] if src_root != root else [root]):
        for cand in sorted(search_dir.iterdir()):
            if cand.is_file() and NOTES_NAME_RE.match(cand.name):
                notes_path = cand
                break
        if notes_path:
            break

    notes_parsed: dict[str, Any] | None = None
    if notes_path is not None:
        notes_parsed = parse_notes_text(_read_notes_text(notes_path))
        notes_parsed["notes_path"] = str(notes_path)

    # 2. Walk source files (excluding output/work/scans/photos when src_root == root)
    excluded_top = {"scans", "photos", "work", "out", "runs", "__MACOSX"}
    all_files: list[Path] = []
    for p in sorted(src_root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(src_root)
        if any(part.startswith(".") or ".sb-" in part or part == "__MACOSX" for part in rel.parts):
            continue
        if src_root == root and rel.parts and rel.parts[0] in excluded_top:
            continue
        if p.name.lower() in TEMPLATE_SKIP or p.name == "pipeline.json" or p.name == "inbox.json":
            continue
        all_files.append(p.resolve())

    mesh_sources = [p for p in all_files if p.suffix.lower() in MESH_EXTS]
    usdz_sources = [p for p in all_files if p.suffix.lower() == ".usdz"]

    # Collect texture/material companions of OBJ files so they aren't treated as reference photos
    scan_companions: set[Path] = set()
    for m in mesh_sources:
        if m.suffix.lower() == ".obj":
            scan_companions |= _referenced_mtl_files_and_textures(m)

    # 3. Copy scan meshes into scans/ (using s1_..., s2_... subfolders when multiple meshes exist so .mtl/textures never collide)
    staged_scans: list[str] = []
    use_subfolders = len(mesh_sources) > 1
    for idx, m in enumerate(mesh_sources, start=1):
        if m.parent.resolve() == scans_dir.resolve():
            staged_scans.append(str(m))
            continue
        if use_subfolders or m.suffix.lower() == ".obj":
            label = re.sub(r"[^a-zA-Z0-9._-]+", "_", m.parent.name if m.parent != src_root else m.stem).strip("_") or f"scan_{idx}"
            sub = scans_dir / (f"s{idx}_{label}" if use_subfolders else label)
            sub.mkdir(parents=True, exist_ok=True)
            dst_mesh = sub / m.name
            if not dst_mesh.is_file():
                shutil.copy2(m, dst_mesh)
            if m.suffix.lower() == ".obj":
                for comp in _referenced_mtl_files_and_textures(m):
                    try:
                        rel_comp = comp.relative_to(m.parent.resolve())
                        dst_comp = sub / rel_comp
                    except ValueError:
                        dst_comp = sub / comp.name
                    dst_comp.parent.mkdir(parents=True, exist_ok=True)
                    if not dst_comp.is_file():
                        shutil.copy2(comp, dst_comp)
            staged_scans.append(str(dst_mesh))
        else:
            dst_mesh = scans_dir / (f"s{idx}_{m.name}" if (scans_dir / m.name).exists() else m.name)
            shutil.copy2(m, dst_mesh)
            staged_scans.append(str(dst_mesh))

    # 4. Handle .usdz files (skip if sibling mesh exists; otherwise convert via Blender)
    skipped_usdz: list[str] = []
    converted_usdz: list[str] = []
    mesh_dirs = {m.parent.resolve() for m in mesh_sources}
    for idx, u in enumerate(usdz_sources, start=1):
        if u.parent.resolve() in mesh_dirs:
            skipped_usdz.append(str(u))
            continue
        out_obj = scans_dir / f"usdz_{idx}_{u.stem}" / f"{u.stem}.obj"
        ok, err = _convert_usdz_to_obj(u, out_obj, blender_bin=blender_bin)
        if ok:
            converted_usdz.append(str(out_obj))
            staged_scans.append(str(out_obj))
        else:
            warnings.append(err)

    # Also pick up any pre-existing meshes already in scans/ if src_root had none
    if not staged_scans:
        for existing in sorted(scans_dir.rglob("*")):
            if existing.is_file() and existing.suffix.lower() in MESH_EXTS:
                staged_scans.append(str(existing.resolve()))

    # 5. Copy reference photos into photos/, excluding scan UV textures and deduplicating HEIC/JPG pairs
    jpg_keys = {
        (p.parent.resolve(), p.stem.lower())
        for p in all_files
        if p.suffix.lower() in {".jpg", ".jpeg"} and p not in scan_companions
    }
    staged_photos: list[str] = []
    seen_photo_names: set[str] = set()
    for p in all_files:
        if p in scan_companions:
            continue
        ext = p.suffix.lower()
        if ext in HEIC_EXTS:
            if (p.parent.resolve(), p.stem.lower()) in jpg_keys:
                continue  # already converted to .jpg alongside .heic
            # Convert HEIC to JPG into photos/ via macOS sips
            out_jpg = photos_dir / f"{p.stem}.jpg"
            if shutil.which("sips"):
                proc = subprocess.run(
                    ["sips", "-s", "format", "jpeg", str(p), "--out", str(out_jpg)],
                    capture_output=True,
                    check=False,
                )
                if proc.returncode == 0 and out_jpg.is_file():
                    staged_photos.append(str(out_jpg))
                    seen_photo_names.add(out_jpg.name.lower())
                    continue
            warnings.append(f"Could not convert {p.name} to JPEG.")
            continue
        if ext not in PHOTO_EXTS:
            continue
        if p.parent.resolve() == photos_dir.resolve():
            staged_photos.append(str(p))
            seen_photo_names.add(p.name.lower())
            continue
        dst_name = p.name
        if dst_name.lower() in seen_photo_names:
            dst_name = f"{p.parent.name}_{p.name}"
        seen_photo_names.add(dst_name.lower())
        dst_photo = photos_dir / dst_name
        if not dst_photo.is_file():
            shutil.copy2(p, dst_photo)
        staged_photos.append(str(dst_photo))

    if not staged_photos:
        for existing in sorted(photos_dir.iterdir()):
            if existing.is_file() and existing.suffix.lower() in PHOTO_EXTS:
                staged_photos.append(str(existing.resolve()))

    # 6. Triage scans & build photo sheet
    scan_reports: list[dict[str, Any]] = []
    if triage_scans:
        for sp in staged_scans:
            try:
                rep = scan_triage(sp)
                scan_reports.append(
                    {
                        "path": sp,
                        "faces": rep.get("faces"),
                        "extents_mm": rep.get("normalized_extents_mm") or rep.get("extents"),
                        "suspected_units": rep.get("suspected_units"),
                        "connected_components": rep.get("connected_components"),
                        "debris_components": rep.get("debris_components"),
                        "has_floor_sheet": (rep.get("floor_artifacts") or {}).get("has_floor_sheet"),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"scan_triage failed on {Path(sp).name}: {exc}")

    photo_sheet_png: str | None = None
    if build_photo_sheet and staged_photos:
        sheet_out = work_dir / "photos_sheet.png"
        try:
            cols = 4 if len(staged_photos) >= 12 else (3 if len(staged_photos) >= 5 else 2)
            photo_sheet(staged_photos, out_png=str(sheet_out), cols=cols)
            photo_sheet_png = str(sheet_out)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"photo_sheet failed: {exc}")

    result = {
        "part_dir": str(root),
        "scans_dir": str(scans_dir),
        "photos_dir": str(photos_dir),
        "work_dir": str(work_dir),
        "scans": staged_scans,
        "scan_count": len(staged_scans),
        "scan_triage": scan_reports,
        "skipped_duplicate_usdz": skipped_usdz,
        "converted_usdz": converted_usdz,
        "excluded_scan_textures_count": len(scan_companions),
        "photos": staged_photos,
        "photo_count": len(staged_photos),
        "photo_sheet_png": photo_sheet_png,
        "notes": notes_parsed,
    }
    return to_json_safe(set_verdict(result, [], warnings))
