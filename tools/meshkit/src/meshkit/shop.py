# SPDX-License-Identifier: AGPL-3.0-or-later
"""Product files & storefront staging: price, weight, `product info.txt`, `cost.json`, and verified export folder staging."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Mapping, Sequence

from meshkit.evidence import file_sha256, read_sources, set_verdict
from meshkit.io_utils import load_trimesh, to_json_safe
from meshkit.plate import read_plate

# Default filament costs (USD/kg) when not overridden in shop.filament_usd_per_kg.
KNOWN_USD_PER_KG = {"PETG": 20.0, "PLA": 20.0}
DEFAULT_PRODUCTS_DIR = Path("exports/store")
WEB_PREVIEW_MAX_FACES = 150_000


def _require_current(plate_path: str | Path, meshes: Sequence[str | Path]) -> None:
    sources = read_sources(plate_path)
    if not sources:
        raise ValueError(
            f"{Path(plate_path).name} was not sliced by bambu_slice, so it cannot be matched to the mesh. "
            "Slice the current mesh with bambu_slice."
        )
    if not any(file_sha256(m) in sources for m in meshes):
        raise ValueError(
            f"{Path(plate_path).name} is stale: it was sliced from another version of "
            f"{', '.join(Path(m).name for m in meshes)}. Slice again."
        )


def _default_tags(compatibility: str) -> list[str]:
    comp = (compatibility or "").strip()
    if comp and comp.lower() != "none":
        return [comp.lower(), "3d printed"]
    return ["3d printed"]


def generate_shop_deliverables(
    part_title: str,
    sku: str,
    compatibility: str = "",
    description: str = "",
    mesh_paths: Sequence[str | Path] = (),
    plate_paths: Sequence[str | Path] = (),
    bare_paths: Sequence[str | Path] = (),
    filament_usd_per_kg: Mapping[str, float] | None = None,
    power_kw: float = 0.25,
    electricity_usd_per_kwh: float = 0.30,
    price_multiplier: float = 4.0,
    price_usd: float | None = None,
    round_to_usd: float | None = None,
    vendor: str = "OrbitScan Studio",
    product_type: str = "3D Printed Parts",
    tags: Sequence[str] | None = None,
    status: str = "ACTIVE",
    inventory: int = 0,
    out_txt: str | Path | None = None,
    out_cost_json: str | Path | None = None,
) -> dict[str, Any]:
    """Print cost per material, retail price, part weight, `product info.txt` and `cost.json` for one listing.

    Every plate must have been sliced from one of `mesh_paths` as it is now. When a plate has supports, the part's
    own weight comes from `bare_paths`: the same mesh sliced without them (`bambu_slice --bare`). By default listings
    are ACTIVE with inventory 0 (or DRAFT when requested).
    """
    if not plate_paths:
        raise ValueError("At least one sliced plate is needed.")
    status_norm = str(status or "ACTIVE").strip().upper()
    if status_norm not in ("ACTIVE", "DRAFT"):
        raise ValueError(f"status must be 'ACTIVE' or 'DRAFT', got {status!r}")
    inv = int(inventory)
    if inv < 0:
        raise ValueError(f"inventory must be >= 0, got {inventory!r}")

    plates = []
    for p in [*plate_paths, *bare_paths]:
        _require_current(p, mesh_paths)
        plates.append(read_plate(p))
        if not plates[-1]["sliced"]:
            raise ValueError(f"{Path(p).name} holds no G-code.")
    full, bare = plates[: len(plate_paths)], plates[len(plate_paths) :]

    grams: dict[str, float] = {}
    for pl in full:
        for u in pl["used"]:
            grams[u["type"]] = grams.get(u["type"], 0.0) + u["grams"]
    hours = sum(pl["hours"] for pl in full)
    if any(pl["support_used"] for pl in full) and not bare:
        raise ValueError(
            "The plate has supports, so the part's own weight is unknown. "
            "Slice it with bambu_slice --bare and pass it as bare_paths."
        )
    if any(pl["support_used"] for pl in bare):
        raise ValueError("A bare plate contains supports, so it does not give the weight of the part alone.")
    weight = sum(u["grams"] for pl in (bare or full) for u in pl["used"])

    prices = {**KNOWN_USD_PER_KG, **{k.upper(): float(v) for k, v in (filament_usd_per_kg or {}).items()}}
    unknown = sorted(t for t in grams if t.upper() not in prices)
    per_material = {
        t: {
            "grams": round(g, 2),
            "usd_per_kg": prices.get(t.upper()),
            "usd": None if t.upper() not in prices else round(g * prices[t.upper()] / 1000.0, 4),
        }
        for t, g in sorted(grams.items())
    }
    elec_usd = hours * float(power_kw) * float(electricity_usd_per_kwh)
    cost = price = None
    if not unknown:
        cost = sum(m["usd"] for m in per_material.values()) + elec_usd
        if price_usd is not None:
            price = round(float(price_usd), 2)
        else:
            raw_price = float(price_multiplier) * cost
            if round_to_usd is not None and float(round_to_usd) > 0:
                step = float(round_to_usd)
                price = round(max(step, round(raw_price / step + 1e-9) * step), 2)
            else:
                price = round(raw_price + 1e-9, 2)
    blocking = [
        f"The price of {t} per kg is unknown, so cost and price are not calculated. Ask the user and set shop.filament_usd_per_kg."
        for t in unknown
    ]

    comp = (compatibility or "").strip()
    tag_list = list(tags) if tags else _default_tags(comp)
    if out_txt is not None:
        tp = Path(out_txt)
        tp.parent.mkdir(parents=True, exist_ok=True)
        price_text = f"{price:.2f}" if price is not None else f"UNKNOWN (no price per kg for {', '.join(unknown)})"
        comp_line = f"Compatibility: {comp}\n" if comp else ""
        tp.write_text(
            f"Title: {part_title}\n"
            f"Price: {price_text}\n"
            f"SKU: {sku}\n"
            f"Vendor: {vendor}\n"
            f"Product Type: {product_type}\n"
            f"Weight: {int(round(weight))}g\n"
            f"{comp_line}"
            f"Tags: {', '.join(tag_list)}\n"
            f"Status: {status_norm}\n"
            f"Inventory: {inv}\n\n"
            f"Description:\n{description.strip()}\n",
            encoding="utf-8",
        )
    rep = {
        "title": part_title,
        "sku": sku,
        "vendor": vendor,
        "product_type": product_type,
        "compatibility": comp,
        "tags": tag_list,
        "materials": per_material,
        "total_g": round(sum(grams.values()), 2),
        "hours": round(hours, 3),
        "electricity_usd": round(elec_usd, 4),
        "print_cost_usd": None if cost is None else round(cost, 4),
        "price_multiplier": float(price_multiplier),
        "price_override_usd": None if price_usd is None else round(float(price_usd), 2),
        "round_to_usd": None if round_to_usd is None else float(round_to_usd),
        "price_usd": price,
        "part_only_g": round(weight, 2),
        "weight_g": int(round(weight)),
        "status": status_norm,
        "inventory": inv,
        "plates": [{"path": pl["path"], "sha256": pl["sha256"]} for pl in full],
        "out_txt": str(out_txt) if out_txt is not None else None,
        "out_cost_json": str(out_cost_json) if out_cost_json is not None else None,
    }
    rep = to_json_safe(set_verdict(rep, blocking))
    if out_cost_json is not None:
        Path(out_cost_json).parent.mkdir(parents=True, exist_ok=True)
        Path(out_cost_json).write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
    return rep


def _safe_store_folder_name(raw: str) -> str:
    cleaned = re.sub(r"[\\/:\0]+", " ", str(raw or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if not cleaned:
        raise ValueError("Store folder name cannot be empty.")
    return cleaned[:80]


def stage_shop_folder(
    output_dir: str | Path,
    run_dir: str | Path | None = None,
    products_dir: str | Path | None = None,
    folder_name: str | None = None,
    max_preview_faces: int = WEB_PREVIEW_MAX_FACES,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Stage a verified, reviewed deliverable bundle into the configured export/storefront `<folder>/` directory.

    Refuses unverified or unreviewed parts (`verify_deliverables_bundle` must pass first) and enforces a web-safe
    triangle budget on `<prefix> - preview.stl` so high-poly print `.3mf` files never break web/storefront 3D viewers.
    Preserves existing sync metadata files on re-staging.
    """
    from meshkit.bundle import deliverable_path, spec_fingerprint, verify_deliverables_bundle
    from meshkit.ledger import run_spec

    out = Path(output_dir).expanduser().resolve()
    if not run_dir:
        return to_json_safe(
            set_verdict(
                {"output_dir": str(out), "run_dir": None, "staged_folder": None, "dry_run": dry_run},
                ["run_dir is required so bundle checks and independent review can be verified before store staging."],
            )
        )
    run = Path(run_dir).expanduser().resolve()
    bundle = verify_deliverables_bundle(out, run_dir=run)
    if not bundle["passed"]:
        return to_json_safe(
            set_verdict(
                {"output_dir": str(out), "run_dir": str(run), "staged_folder": None, "dry_run": dry_run},
                [f"Bundle verification failed; fix before staging to store: {b}" for b in bundle["blocking"]],
                bundle.get("warnings") or [],
            )
        )

    spec = run_spec(run) or {}
    prefix = spec.get("prefix") or spec.get("part_name") or bundle.get("prefix")
    shop_cfg = spec.get("shop") or {}

    info_src = deliverable_path(out, prefix, "product_info")
    preview_png = deliverable_path(out, prefix, "preview_png")
    preview_stl = deliverable_path(out, prefix, "preview_stl")
    hero_png = out / f"{prefix}_hero.png"

    blocking: list[str] = []
    warnings: list[str] = list(bundle.get("warnings") or [])
    for label, p in (("product_info", info_src), ("preview_png", preview_png), ("preview_stl", preview_stl)):
        if not p.is_file() or p.stat().st_size == 0:
            blocking.append(
                f"Missing required store deliverable '{p.name}' ({label}). "
                "Add 'product_info', 'preview_png', and 'preview_stl' to spec.deliverables and run finish + review."
            )

    preview_faces = 0
    if preview_stl.is_file() and preview_stl.stat().st_size > 0:
        try:
            pm = load_trimesh(preview_stl, process=False, merge_vertices=True)
            preview_faces = int(len(pm.faces))
            if preview_faces == 0:
                blocking.append(f"{preview_stl.name} has 0 triangles.")
            elif preview_faces > int(max_preview_faces):
                blocking.append(
                    f"{preview_stl.name} has {preview_faces:,} triangles (limit {int(max_preview_faces):,} for reliable "
                    "web GLB/USDZ 3D viewer budget). Re-simplify preview_stl before staging."
                )
        except Exception as exc:  # noqa: BLE001
            blocking.append(f"Cannot read {preview_stl.name}: {exc}")

    root_dir = Path(
        products_dir
        or os.environ.get("ORBITSCAN_EXPORT_DIR")
        or DEFAULT_PRODUCTS_DIR
    ).expanduser().resolve()
    chosen_name = _safe_store_folder_name(folder_name or shop_cfg.get("store_folder") or prefix)
    dest = root_dir / chosen_name

    if blocking:
        return to_json_safe(
            set_verdict(
                {
                    "output_dir": str(out),
                    "run_dir": str(run),
                    "products_dir": str(root_dir),
                    "staged_folder": str(dest),
                    "preview_faces": preview_faces,
                    "dry_run": dry_run,
                },
                blocking,
                warnings,
            )
        )

    planned_files = {
        "info.txt": str(info_src),
        f"01 - {prefix} - preview.png": str(preview_png),
        f"{prefix} - preview.stl": str(preview_stl),
    }
    if hero_png.is_file() and hero_png.stat().st_size > 0 and file_sha256(hero_png) != file_sha256(preview_png):
        planned_files[f"02 - {prefix}_hero.png"] = str(hero_png)

    existing_sync_receipt = any(dest.glob(".*sync*.json"))
    removed_stale: list[str] = []

    if not dry_run:
        dest.mkdir(parents=True, exist_ok=True)
        keep_names = set(planned_files.keys())
        for child in sorted(dest.iterdir()):
            if child.name.startswith((".", "_")):
                continue
            if child.is_file() and child.name not in keep_names:
                child.unlink()
                removed_stale.append(child.name)
        for dst_name, src_str in planned_files.items():
            tmp_dst = dest / f".tmp_{dst_name}"
            shutil.copy2(src_str, tmp_dst)
            os.replace(tmp_dst, dest / dst_name)
        receipt = {
            "staged_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "part_name": spec.get("part_name", prefix),
            "prefix": prefix,
            "run_dir": str(run),
            "output_dir": str(out),
            "spec_sha": spec_fingerprint(run),
            "preview_faces": preview_faces,
            "files": {name: file_sha256(dest / name) for name in planned_files},
        }
        (dest / "_pipeline_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    rep = {
        "part_name": spec.get("part_name", prefix),
        "products_dir": str(root_dir),
        "folder_name": chosen_name,
        "staged_folder": str(dest),
        "dry_run": dry_run,
        "resync_existing_product": existing_sync_receipt,
        "preview_faces": preview_faces,
        "staged_files": list(planned_files.keys()),
        "removed_stale_files": removed_stale,
    }
    return to_json_safe(set_verdict(rep, [], warnings))
