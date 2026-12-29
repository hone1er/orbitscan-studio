# SPDX-License-Identifier: AGPL-3.0-or-later
"""The part spec: one validated JSON file per part that every check, the slicer, the review and the bundle read.

`SPEC_FIELDS` is the reference for the format; `.agents/skills/scan-to-print-pipeline/references/part-spec.md`
explains it with an example. Unknown keys are errors, because a misspelled key would silently switch a check off.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping

MODES = ("replica", "new_design")
TAGS = ("measured", "estimated", "default")
SUPPORT_STRATEGIES = ("all_petg", "petg_body_pla_interface", "all_pla", "same_as_part", "none")
DELIVERABLES = ("mesh", "light", "step", "sc", "renders", "plate", "preview_png", "preview_stl", "product_info")

FENCE_SIZES = ("pitch_mm", "neck_mm", "embed_mm", "gap_mm", "clearance_mm", "lift_mm", "flange_mm")

SPEC_FIELDS: dict[str, str] = {
    "part_name": "name of the part (required)",
    "prefix": "file name prefix of the deliverables (default: part_name)",
    "mode": "'replica' (from a scan or original part) or 'new_design' (no scan) (required)",
    "units": "must be 'mm' (default)",
    "sources": "scans, photos or CAD the part is built from; a replica needs at least one",
    "scale": "replica only: {status: 'confirmed', feature, real_mm, scan_mm, source}, {status: 'aruco_only', source, ...}, or {status: 'unconfirmed', reason}",
    "dimensions": "list of {name, value_mm, tag: measured|estimated|default, source, critical, extent_axis, tolerance_mm, confirmed_by_user: {value, said}}",
    "min_wall_mm": "general minimum wall (default 2.0)",
    "thin_features": "list of {name, region: [xmin,ymin,zmin,xmax,ymax,zmax], min_mm, reason}",
    "expected_bodies": "number of separate bodies in the mesh (default 1)",
    "bodies_reason": "required when expected_bodies is not 1",
    "small_bodies": "{count, reason, region}: bodies under 1 % of the volume that are meant to be there (otherwise they block as chips); with region: [6], only small bodies inside it count",
    "fit_checks": "list of named checks: type 'pass_through' or 'mating'; a size that is not measured needs confirmed_by_user: {value, said}",
    "smooth_surfaces": "{max_step_deg, blocking, regions} for the banding check",
    "material": "{part, color}; part is a material with an H2C profile, e.g. PETG, ASA, PPS-CF",
    "support": "{strategy: " + "|".join(SUPPORT_STRATEGIES) + ", reason}",
    "slice": "{layer_height_mm, rotate_deg: [x,y,z], nozzle: both|left, placement: auto|diagonal|as_is, brim_mm, layer_ranges, process_overrides}",
    "accepted_warnings": "list of {tool, match, reason}; match is text from the one warning you accept",
    "deliverables": "list of " + ", ".join(DELIVERABLES),
    "build": "{command, inputs, output} used by `finish`; output is <prefix>.3mf or .stl; the command runs in the spec's folder; inputs lists every file it reads that is not beside its script",
    "fence": "sacrificial support fence: {regions: [{name, region: [6], facing: [x,y,z]}] (hidden surfaces the teeth may touch), pitch_mm, neck_mm, embed_mm, gap_mm, clearance_mm, lift_mm, flange_mm}",
    "shop": "{title, sku, description, compatibility, product_type, vendor, tags, filament_usd_per_kg: {material: price}, price_usd, price_multiplier, round_to_usd, status: ACTIVE|DRAFT, inventory, store_folder}",
    "notes": "free text: settled decisions, things not to reopen",
}


class SpecError(ValueError):
    """All problems of a spec at once, so it can be fixed in one edit."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("Spec is invalid:\n- " + "\n- ".join(errors))


class _Checker:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def err(self, where: str, msg: str) -> None:
        self.errors.append(f"{where}: {msg}")

    def keys(self, obj: Any, where: str, allowed: tuple[str, ...], required: tuple[str, ...] = ()) -> bool:
        if not isinstance(obj, Mapping):
            self.err(where, f"must be an object, got {type(obj).__name__}")
            return False
        for k in obj:
            if k not in allowed:
                close = difflib.get_close_matches(str(k), allowed, n=1)
                self.err(f"{where}.{k}" if where else str(k), f"unknown key{f' (did you mean {close[0]!r}?)' if close else ''}")
        for k in required:
            if k not in obj or obj[k] in (None, "", []):
                self.err(f"{where}.{k}" if where else k, "is required")
        return True

    def number(self, obj: Mapping[str, Any], key: str, where: str, positive: bool = True, minimum: float | None = None) -> None:
        if key not in obj:
            return
        v = obj[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            self.err(f"{where}.{key}".lstrip("."), f"must be a number, got {v!r}")
        elif positive and v <= 0:
            self.err(f"{where}.{key}".lstrip("."), f"must be above 0, got {v}")
        elif minimum is not None and v < minimum:
            self.err(f"{where}.{key}".lstrip("."), f"must be at least {minimum}, got {v}")

    def choice(self, obj: Mapping[str, Any], key: str, where: str, options: tuple[str, ...]) -> None:
        if key in obj and obj[key] not in options:
            self.err(f"{where}.{key}".lstrip("."), f"must be one of {', '.join(options)}; got {obj[key]!r}")

    def vector(self, obj: Mapping[str, Any], key: str, where: str, n: int | tuple[int, ...]) -> list[float] | None:
        sizes = (n,) if isinstance(n, int) else n
        v = obj.get(key)
        if v is None:
            return None
        ok = isinstance(v, (list, tuple)) and len(v) in sizes
        if not ok or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in v):
            self.err(f"{where}.{key}", f"must be {' or '.join(map(str, sizes))} numbers, got {v!r}")
            return None
        return [float(x) for x in v]

    def region(self, obj: Mapping[str, Any], key: str, where: str) -> None:
        r = self.vector(obj, key, where, 6)
        if r is not None and any(r[i] >= r[i + 3] for i in range(3)):
            self.err(f"{where}.{key}", f"needs min below max on every axis, got {r}")


def _confirmation(c: _Checker, obj: Mapping[str, Any], where: str, field: str) -> None:
    """confirmed_by_user records the user's answer: the value they confirmed (it must be the one in the spec) and their words."""
    conf = obj.get("confirmed_by_user")
    if conf is None or not c.keys(conf, f"{where}.confirmed_by_user", ("value", "said"), ("value", "said")):
        return
    if "value" in conf and conf["value"] != obj.get(field):
        c.err(f"{where}.confirmed_by_user.value", f"is {conf['value']!r} but {field} is {obj.get(field)!r}; record the value the user confirmed")


def _answered(item: Mapping[str, Any]) -> bool:
    return item.get("tag") == "measured" or bool(item.get("confirmed_by_user"))


def validate_spec(spec: Any) -> dict[str, Any]:
    """Check a spec and return a copy with defaults filled in; raises SpecError listing every problem."""
    c = _Checker()
    if not c.keys(spec, "", tuple(SPEC_FIELDS), ("part_name", "mode")):
        raise SpecError(c.errors)
    s = json.loads(json.dumps(spec))
    c.choice(s, "mode", "", MODES)
    if s.get("units", "mm") != "mm":
        c.err("units", "must be 'mm'; scale the source to millimetres first (scan_clean, scan_normalize_units)")

    if s.get("mode") == "replica":
        if not s.get("sources"):
            c.err("sources", "a replica needs at least one scan, photo or CAD source (use mode 'new_design' when there is none)")
        if "scale" not in s:
            c.err("scale", "a replica needs a scale reference: {status: 'confirmed', feature, real_mm, scan_mm, source} from one real "
                  "measurement, {status: 'aruco_only', source} from ArUco calibration, or {status: 'unconfirmed', reason}")
    scale = s.get("scale")
    if scale is not None and c.keys(
        scale,
        "scale",
        ("status", "feature", "real_mm", "scan_mm", "source", "reason", "rms_mm"),
        ("status",),
    ):
        c.choice(scale, "status", "scale", ("confirmed", "aruco_only", "unconfirmed"))
        scale_status = scale.get("status")
        if scale_status == "confirmed":
            need: tuple[str, ...] = ("feature", "real_mm", "scan_mm", "source")
        elif scale_status == "aruco_only":
            need = ("source",)
        else:
            need = ("reason",)
        c.keys(scale, "scale", tuple(scale), need)
        c.number(scale, "real_mm", "scale")
        c.number(scale, "scan_mm", "scale")
        c.number(scale, "rms_mm", "scale", positive=False, minimum=0.0)

    names: set[str] = set()
    for i, d in enumerate(_items(s, "dimensions", c)):
        w = f"dimensions[{i}]"
        if not c.keys(d, w, ("name", "value_mm", "tag", "source", "critical", "extent_axis", "tolerance_mm", "confirmed_by_user"), ("name", "value_mm", "tag", "source")):
            continue
        _confirmation(c, d, w, "value_mm")
        c.number(d, "value_mm", w, positive=False)
        c.number(d, "tolerance_mm", w)
        c.choice(d, "tag", w, TAGS)
        c.choice(d, "extent_axis", w, ("x", "y", "z"))
        _unique(c, w, d.get("name"), names)

    c.number(s, "min_wall_mm", "")
    names = set()
    for i, f in enumerate(_items(s, "thin_features", c)):
        w = f"thin_features[{i}]"
        if not c.keys(f, w, ("name", "region", "min_mm", "reason"), ("name", "region", "min_mm", "reason")):
            continue
        c.number(f, "min_mm", w)
        c.region(f, "region", w)
        _unique(c, w, f.get("name"), names)
        if isinstance(f.get("min_mm"), (int, float)) and f["min_mm"] >= float(s.get("min_wall_mm") or 2.0):
            c.err(f"{w}.min_mm", "must be below min_wall_mm, otherwise the entry does nothing")

    bodies = s.get("expected_bodies", 1)
    if isinstance(bodies, bool) or not isinstance(bodies, int) or bodies < 1:
        c.err("expected_bodies", f"must be a whole number of at least 1, got {bodies!r}")
    elif bodies != 1 and not s.get("bodies_reason"):
        c.err("bodies_reason", f"say why the mesh has {bodies} separate bodies")
    small = s.get("small_bodies")
    if small is not None and c.keys(small, "small_bodies", ("count", "reason", "region"), ("count", "reason")):
        if "region" in small:
            c.region(small, "region", "small_bodies")
        n = small.get("count")
        if isinstance(n, bool) or not isinstance(n, int) or n < 1 or (isinstance(bodies, int) and n >= bodies):
            c.err("small_bodies.count", f"must be a whole number from 1 to expected_bodies - 1, got {n!r}")

    names = set()
    for i, f in enumerate(_items(s, "fit_checks", c)):
        w = f"fit_checks[{i}]"
        if not isinstance(f, Mapping):
            c.err(w, "must be an object")
            continue
        kind = f.get("type")
        if kind == "pass_through":
            c.keys(f, w, ("name", "type", "shape", "size_mm", "center", "axis", "width_dir", "length_mm", "clearance_mm", "source", "tag", "confirmed_by_user"),
                   ("name", "shape", "size_mm", "center", "axis", "length_mm", "source", "tag"))
            _confirmation(c, f, w, "size_mm")
            c.choice(f, "shape", w, ("box", "cylinder"))
            size = c.vector(f, "size_mm", w, 2 if f.get("shape") == "box" else 1)
            if size and min(size) <= 0:
                c.err(f"{w}.size_mm", "must be above 0")
            c.vector(f, "center", w, 3)
            axis = c.vector(f, "axis", w, 3)
            if axis and not any(axis):
                c.err(f"{w}.axis", "must not be zero")
            if f.get("shape") == "box":
                wd = c.vector(f, "width_dir", w, 3)
                if "width_dir" not in f:
                    c.err(f"{w}.width_dir", "is required for a box: the direction of size_mm[0]")
                elif wd and axis and _parallel(wd, axis):
                    c.err(f"{w}.width_dir", "must not be parallel to axis")
            c.number(f, "length_mm", w)
            c.number(f, "clearance_mm", w, positive=False, minimum=0.0)
        elif kind == "mating":
            c.keys(f, w, ("name", "type", "other", "min_clearance_mm", "zone", "source", "tag", "confirmed_by_user"), ("name", "other", "min_clearance_mm", "source", "tag"))
            _confirmation(c, f, w, "min_clearance_mm")
            c.number(f, "min_clearance_mm", w, positive=False, minimum=0.0)
            if "zone" in f:
                c.region(f, "zone", w)
        else:
            c.err(f"{w}.type", f"must be 'pass_through' or 'mating', got {kind!r}")
        c.choice(f, "tag", w, TAGS)
        _unique(c, w, f.get("name"), names)

    smooth = s.get("smooth_surfaces")
    if smooth is not None and c.keys(smooth, "smooth_surfaces", ("max_step_deg", "blocking", "regions")):
        c.number(smooth, "max_step_deg", "smooth_surfaces")
        if not isinstance(smooth.get("blocking", False), bool):
            c.err("smooth_surfaces.blocking", "must be true or false")
        for i, r in enumerate(smooth.get("regions") or []):
            c.region({"region": r}, "region", f"smooth_surfaces.regions[{i}]")

    mat = s.get("material")
    if mat is not None:
        c.keys(mat, "material", ("part", "color"), ("part",))
    sup = s.get("support")
    if sup is not None and c.keys(sup, "support", ("strategy", "reason"), ("strategy", "reason")):
        c.choice(sup, "strategy", "support", SUPPORT_STRATEGIES)
    sl = s.get("slice")
    if sl is not None and c.keys(
        sl, "slice", ("layer_height_mm", "rotate_deg", "nozzle", "placement", "brim_mm", "layer_ranges", "process_overrides")
    ):
        c.number(sl, "layer_height_mm", "slice")
        c.number(sl, "brim_mm", "slice", positive=False, minimum=0.0)
        c.vector(sl, "rotate_deg", "slice", 3)
        c.choice(sl, "nozzle", "slice", ("both", "left"))
        c.choice(sl, "placement", "slice", ("auto", "diagonal", "as_is"))
        for i, r in enumerate(_items(sl, "layer_ranges", c, "slice.")):
            w = f"slice.layer_ranges[{i}]"
            if c.keys(r, w, ("min_z", "max_z", "layer_height_mm"), ("max_z", "layer_height_mm")) and not (
                isinstance(r.get("min_z"), (int, float)) and isinstance(r.get("max_z"), (int, float)) and r["min_z"] < r["max_z"]
            ):
                c.err(w, "needs numbers with min_z below max_z")
    fence = s.get("fence")
    if fence is not None and c.keys(fence, "fence", ("regions", *FENCE_SIZES), ("regions",)):
        for key in FENCE_SIZES:
            c.number(fence, key, "fence")
        for i, r in enumerate(_items(fence, "regions", c, "fence.")):
            w = f"fence.regions[{i}]"
            if c.keys(r, w, ("name", "region", "facing"), ("name", "region", "facing")):
                c.region(r, "region", w)
                if c.vector(r, "facing", w, 3) is not None and not any(r["facing"]):
                    c.err(f"{w}.facing", "must not be zero")
    for i, a in enumerate(_items(s, "accepted_warnings", c)):
        w = f"accepted_warnings[{i}]"
        if c.keys(a, w, ("tool", "match", "reason"), ("tool", "match", "reason")) and len(str(a.get("match") or "").strip()) < 8:
            c.err(f"{w}.match", "must quote enough of the warning to identify it (8 characters or more)")

    for d in _items(s, "deliverables", c):
        if d not in DELIVERABLES:
            c.err("deliverables", f"unknown entry {d!r}; choose from {', '.join(DELIVERABLES)}")
    if {"plate", "product_info"} & {d for d in s.get("deliverables") or [] if isinstance(d, str)}:
        if not mat:
            c.err("material", "is required when the part is sliced (plate, product_info)")
        if not sup:
            c.err("support", "is required when the part is sliced (plate, product_info): choose a strategy, there is no default")
    if s.get("build") is not None:
        c.keys(s["build"], "build", ("command", "inputs", "output"), ("output",))
        cmd = s["build"].get("command")
        if cmd is not None and not (isinstance(cmd, list) and cmd and all(isinstance(a, str) and a for a in cmd)):
            c.err("build.command", "must be a list of arguments, e.g. [\"python\", \"build.py\"]; 'python' is the toolkit's own")
        if not isinstance(s["build"].get("inputs", []), list):
            c.err("build.inputs", "must be a list of files")
        prefix = s.get("prefix") or s.get("part_name")
        if Path(str(s["build"].get("output"))).name not in (f"{prefix}.3mf", f"{prefix}.stl"):
            c.err("build.output", f"must be named '{prefix}.3mf' or '{prefix}.stl', like the mesh deliverable")
    if s.get("shop") is not None:
        sh = s["shop"]
        c.keys(
            sh,
            "shop",
            (
                "title",
                "sku",
                "compatibility",
                "description",
                "tags",
                "filament_usd_per_kg",
                "product_type",
                "vendor",
                "price_usd",
                "price_multiplier",
                "round_to_usd",
                "status",
                "inventory",
                "store_folder",
            ),
            ("title", "sku", "description"),
        )
        prices = sh.get("filament_usd_per_kg")
        if prices is not None and not (isinstance(prices, Mapping) and all(isinstance(v, (int, float)) and v > 0 for v in prices.values())):
            c.err("shop.filament_usd_per_kg", "must map material names to prices, e.g. {\"PETG\": 20}")
        c.number(sh, "price_usd", "shop")
        c.number(sh, "price_multiplier", "shop")
        c.number(sh, "round_to_usd", "shop")
        c.choice(sh, "status", "shop", ("ACTIVE", "DRAFT"))
        if "inventory" in sh and (isinstance(sh["inventory"], bool) or not isinstance(sh["inventory"], int) or sh["inventory"] < 0):
            c.err("shop.inventory", f"must be a whole number of at least 0, got {sh['inventory']!r}")
        if "tags" in sh and not (isinstance(sh["tags"], list) and all(isinstance(t, str) and t.strip() for t in sh["tags"])):
            c.err("shop.tags", "must be a list of non-empty strings")
    elif "product_info" in (s.get("deliverables") or []):
        c.err("shop", "is required when product_info is a deliverable")

    if c.errors:
        raise SpecError(c.errors)

    s.setdefault("prefix", s["part_name"])
    s.setdefault("units", "mm")
    s.setdefault("min_wall_mm", 2.0)
    s.setdefault("expected_bodies", 1)
    s.setdefault("deliverables", ["mesh"])
    for key in ("sources", "dimensions", "thin_features", "fit_checks", "accepted_warnings"):
        s.setdefault(key, [])
    return s


def _items(obj: Mapping[str, Any], key: str, c: _Checker, prefix: str = "") -> list[Any]:
    v = obj.get(key) or []
    if not isinstance(v, list):
        c.err(prefix + key, "must be a list")
        return []
    return v


def _unique(c: _Checker, where: str, name: Any, seen: set[str]) -> None:
    if name in seen:
        c.err(f"{where}.name", f"{name!r} is used twice")
    seen.add(name)


def _parallel(a: list[float], b: list[float]) -> bool:
    cross = (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    return math.hypot(*cross) < 1e-6 * math.hypot(*a) * math.hypot(*b)


def load_spec(source: str | Path | Mapping[str, Any]) -> dict[str, Any]:
    """Load and validate a spec file (or dict). Relative paths in a file are relative to that file."""
    if isinstance(source, Mapping):
        return validate_spec({k: v for k, v in source.items() if not k.startswith("_")})
    p = Path(source).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Spec file not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpecError([f"{p.name} is not valid JSON: {exc}"]) from exc
    spec = validate_spec(raw)

    def absolute(v: str) -> str:
        q = Path(v).expanduser()
        return str(q if q.is_absolute() else (p.parent / q).resolve())

    spec["sources"] = [absolute(v) for v in spec["sources"]]
    for f in spec["fit_checks"]:
        if f["type"] == "mating":
            f["other"] = absolute(f["other"])
    if spec.get("build"):
        spec["build"]["output"] = absolute(spec["build"]["output"])
        if "inputs" in spec["build"]:  # left out means "not stated", so finish always runs the build
            spec["build"]["inputs"] = [absolute(v) for v in spec["build"]["inputs"]]
    return spec


# Which spec fields decide the outcome of which check. A recorded pass stays valid only while these are unchanged.
CHECK_FIELDS: dict[str, tuple[str, ...]] = {
    "qa_preflight": ("min_wall_mm", "thin_features", "expected_bodies", "small_bodies", "dimensions", "smooth_surfaces"),
    "qa_fit": ("fit_checks",),
    "bambu_slice": ("material", "support", "slice", "accepted_warnings"),
    "shop_deliverables": ("shop", "material"),
    "support_fence": ("fence", "slice", "expected_bodies"),
}


def spec_key(spec: Mapping[str, Any] | None, tool: str) -> str:
    """Short hash of the spec fields a tool depends on ('' for tools that read none)."""
    fields = CHECK_FIELDS.get(tool)
    if spec is None or not fields:
        return ""
    body = json.dumps({f: spec.get(f) for f in fields}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def open_questions(spec: Mapping[str, Any]) -> list[str]:
    """What the user must answer before building: unconfirmed scale and critical values nobody measured or confirmed.

    A question stays open until the spec records the answer: tag `measured`, or `confirmed_by_user: {value, said}`.
    """
    out = []
    scale = spec.get("scale")
    if scale and scale["status"] not in ("confirmed", "aruco_only"):
        out.append(f"Scale is unconfirmed: {scale['reason']}. Ask for one real measurement.")
    for d in spec.get("dimensions", []):
        if d.get("critical") and not _answered(d):
            out.append(f"Critical dimension '{d['name']}' = {d['value_mm']} mm is {d['tag']} ({d['source']}). Confirm it with the user.")
    for f in spec.get("fit_checks", []):
        if not _answered(f):
            size = f" {f['size_mm']} mm" if "size_mm" in f else ""
            out.append(f"Fit check '{f['name']}'{size} rests on a size that is {f['tag']} ({f['source']}). Confirm it with the user.")
    if spec.get("mode") == "new_design" and not any(_answered(d) for d in spec.get("dimensions", [])):
        out.append("New design with no measured dimension: ask for the sizes of whatever it mounts to or holds.")
    return out
