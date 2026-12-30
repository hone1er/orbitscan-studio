# SPDX-License-Identifier: AGPL-3.0-or-later
"""The end of a run: the deliverables gate, the independent review, and the handoff to another agent.

All three rest on the same evidence: file hashes recorded by the tools in the run's ledger. A deliverable counts
only if it traces back to the current mesh through recorded tool results, and the mesh only if its checks passed
with the current spec.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable
import zipfile

from PIL import Image

from meshkit.evidence import file_record, file_sha256, set_verdict
from meshkit.io_utils import load_trimesh, to_json_safe
from meshkit.ledger import _read_ledger_events, _read_meta, append_event, builders, get_ledger_status, run_spec
from meshkit.spec import open_questions, spec_key

REVIEW_ROUNDS_BEFORE_USER = 3

DESIGN_INTENT_CHECKLIST: tuple[str, ...] = (
    "Planar vs curved surface class: verify against calibrated photo reprojection and primitive_decomposition.json that truly flat faces (e.g., flat backs, mounting flanges) stay planar at full true extents instead of shrinking or doming, and curved faces match real photo curvature.",
    "Sharp creases & feature edges: inspect projected sharp dihedral creases (> 28 deg) against visible seams, steps, bosses, and edges across Front/Side/Rear-3/4/Top/Low photos rather than checking watertightness alone.",
    "2D silhouette IoU & contour fit: verify CAD-over-photo silhouette overlay alignment (target mean_silhouette_iou >= 0.85, median_contour_px <= 10.0 px); flag if cad_photo_reproject.png is missing when calibrated session photos exist.",
    "Excluded putty/fixture & occluded scan zones: check scan_confidence.json and source photos to confirm putty, tape, turntable artifacts, and occluded undersides are excluded BEFORE chasing noisy scan deviation in occluded regions.",
)


_MAX_EVIDENCE_JSON_BYTES = 16 * 1024 * 1024
_MAX_MCP_JSON_BYTES = 256 * 1024
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_MCP_SERVER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_CLOSEUP_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic"})
_REVIEWER_MESHKIT_TOOLS: tuple[str, ...] = (
    "qa_preflight",
    "qa_fit",
    "deviation_audit",
    "photo_reproject",
    "render_sheet",
    "render_compare",
    "scan_primitives",
    "scan_confidence",
    "gcode_audit",
)
_REVIEWER_ORBITSCAN_MCP_TOOLS: tuple[str, ...] = (
    "inspect_scan_mesh",
    "slice_cross_sections",
    "detect_primitive_features",
    "raycast_surface_profile",
    "compare_cad_to_scan",
    "qa_printability",
    "render_comparison_views",
)
_REVIEWER_ACTIVE_VISION_TOOLS: tuple[str, ...] = (
    "active_vision_status",
    "capture_active_closeup",
    "overlay_cad_on_closeup",
)
_REVIEWER_DISALLOWED_TOOLS: tuple[str, ...] = (
    "execute_nbv_infill",
    "submit_cad_result",
    "claim_cad_job",
)


def _safe_read_json_file(path: Path, max_bytes: int = _MAX_EVIDENCE_JSON_BYTES) -> dict[str, Any] | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        if path.stat().st_size > max_bytes:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _discover_verification_mcp_context(output_dir: Path) -> dict[str, Any]:
    """Discover safe, non-secret MCP & Active Vision metadata available to an independent reviewer."""
    mcp_servers: list[str] = []
    if not output_dir.is_symlink() and output_dir.is_dir():
        mcp_data = _safe_read_json_file(output_dir / "mcp.json", max_bytes=_MAX_MCP_JSON_BYTES)
        raw_servers = mcp_data.get("mcpServers") if isinstance(mcp_data, dict) else None
        if isinstance(raw_servers, dict):
            # Keep server names ONLY — never copy env, tokens, URLs, headers, or args.
            mcp_servers = sorted(
                s for s in raw_servers if isinstance(s, str) and _SAFE_MCP_SERVER_RE.fullmatch(s)
            )

    session_id: str | None = None
    active_vision_armed = False
    shots_used = 0
    max_shots = 12
    closeup_count = 0
    closeup_files: list[str] = []

    cad_job_dir = output_dir.parent
    if not output_dir.is_symlink() and not cad_job_dir.is_symlink() and cad_job_dir.name == "cad_job":
        session_dir = cad_job_dir.parent
        if not session_dir.is_symlink() and session_dir.is_dir():
            sess_data = _safe_read_json_file(session_dir / "session.json", max_bytes=_MAX_EVIDENCE_JSON_BYTES)
            if sess_data is not None:
                raw_sid = str(sess_data.get("id") or session_dir.name).strip()
                if _SAFE_SESSION_ID_RE.fullmatch(raw_sid):
                    session_id = raw_sid
                active_vision_armed = sess_data.get("active_vision_armed") is True
                raw_cad = sess_data.get("active_vision_cad_shots_used")
                raw_nbv = sess_data.get("active_vision_nbv_shots_used")
                raw_legacy = sess_data.get("active_vision_shots_used")
                cad_ok = raw_cad if isinstance(raw_cad, int) and not isinstance(raw_cad, bool) and raw_cad >= 0 else None
                nbv_ok = raw_nbv if isinstance(raw_nbv, int) and not isinstance(raw_nbv, bool) and raw_nbv >= 0 else None
                leg_ok = (
                    raw_legacy
                    if isinstance(raw_legacy, int) and not isinstance(raw_legacy, bool) and raw_legacy >= 0
                    else None
                )
                if cad_ok is not None or nbv_ok is not None:
                    cad_base = cad_ok or 0
                    nbv_base = nbv_ok or 0
                    legacy_extra = max(0, (leg_ok or 0) - (cad_base + nbv_base))
                    shots_used = cad_base + legacy_extra
                elif leg_ok is not None:
                    shots_used = leg_ok
                raw_max = sess_data.get("active_vision_max_shots")
                explicit = bool(sess_data.get("active_vision_max_shots_explicit", False))
                if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max >= 1:
                    if explicit:
                        max_shots = min(100, raw_max)
                    elif raw_max != 12:
                        max_shots = min(12, raw_max)

        closeups_dir = cad_job_dir / "active_closeups"
        if not closeups_dir.is_symlink() and closeups_dir.is_dir():
            try:
                imgs = sorted(
                    p.name
                    for p in closeups_dir.iterdir()
                    if not p.is_symlink() and p.is_file() and p.suffix.lower() in _CLOSEUP_EXTS
                )
                closeup_count = len(imgs)
                closeup_files = imgs[:12]
            except OSError:
                pass

    return {
        "meshkit_cli": "./bin/meshkit",
        "meshkit_tools": list(_REVIEWER_MESHKIT_TOOLS),
        "orbitscan_mcp_cli": "./bin/orbitscan-mcp",
        "orbitscan_mcp_tools": list(_REVIEWER_ORBITSCAN_MCP_TOOLS),
        "active_vision_tools": list(_REVIEWER_ACTIVE_VISION_TOOLS),
        "disallowed_for_reviewer": list(_REVIEWER_DISALLOWED_TOOLS),
        "mcp_servers": mcp_servers,
        "session_id": session_id,
        "active_vision_armed": active_vision_armed,
        "shots_used": shots_used,
        "max_shots": max_shots,
        "shots_remaining": max(0, max_shots - shots_used),
        "closeup_count": closeup_count,
        "closeup_files": closeup_files,
    }


def _summarize_reproject_report(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "path": str(path.resolve()),
        "verdict": data.get("verdict"),
        "ok": data.get("ok"),
        "views_rendered": data.get("views_rendered"),
        "mean_silhouette_iou": data.get("mean_silhouette_iou"),
        "median_contour_px": data.get("median_contour_px"),
        "p90_contour_px": data.get("p90_contour_px"),
    }


def _summarize_primitive_decomp(data: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in (
        "ok",
        "verdict",
        "primitive_coverage_fraction",
        "recommended_strategy",
        "symmetry_plane",
        "summary",
    ):
        if key in data:
            summary[key] = data[key]
    if "planes" in data:
        planes = data["planes"]
        summary["plane_count"] = len(planes) if isinstance(planes, list) else planes
    if "cylinders_and_cones" in data:
        cyls = data["cylinders_and_cones"]
        summary["cylinders_and_cones_count"] = len(cyls) if isinstance(cyls, list) else cyls
    if "sharp_creases" in data:
        creases = data["sharp_creases"]
        summary["sharp_creases"] = len(creases) if isinstance(creases, list) else creases
    return summary or {"keys": sorted(data.keys())[:12]}


def _summarize_scan_confidence(data: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in (
        "ok",
        "verdict",
        "trusted_face_fraction",
        "wall_thickness_readable",
        "untrusted_zones",
        "fixture_detected",
        "occluded_cavity_detected",
        "summary",
    ):
        if key in data:
            summary[key] = data[key]
    return summary or {"keys": sorted(data.keys())[:12]}


def _discover_design_intent_evidence(output_dir: Path) -> dict[str, Any]:
    """Auto-detect optional photo-reprojection, primitive-decomposition, and scan-confidence evidence."""
    search_dirs: list[Path] = []
    for d in (output_dir, output_dir / "work"):
        if not d.is_symlink() and d.is_dir():
            search_dirs.append(d)

    reproject_pngs: list[str] = []
    seen_pngs: set[str] = set()
    reproject_reports: list[dict[str, Any]] = []
    seen_jsons: set[str] = set()

    primitive_json_path: str | None = None
    primitive_summary: dict[str, Any] | None = None
    confidence_json_path: str | None = None
    confidence_summary: dict[str, Any] | None = None

    for d in search_dirs:
        # Prefer canonical cad_photo_reproject.png, then photo_reproject.png, then any *_photo_reproject.png
        png_candidates = [
            d / "cad_photo_reproject.png",
            d / "photo_reproject.png",
            *sorted(d.glob("*_photo_reproject.png")),
        ]
        for p in png_candidates:
            if p.is_symlink() or not p.is_file() or p.stat().st_size == 0:
                continue
            rp = str(p.resolve())
            if rp not in seen_pngs:
                seen_pngs.add(rp)
                reproject_pngs.append(rp)

        json_candidates = [
            d / "cad_photo_reproject.json",
            d / "photo_reproject.json",
            *sorted(d.glob("*_photo_reproject.json")),
        ]
        for jp in json_candidates:
            if jp.is_symlink() or not jp.is_file():
                continue
            rjp = str(jp.resolve())
            if rjp in seen_jsons:
                continue
            data = _safe_read_json_file(jp)
            if data is not None:
                seen_jsons.add(rjp)
                reproject_reports.append(_summarize_reproject_report(jp, data))

        if primitive_json_path is None:
            cand = d / "primitive_decomposition.json"
            data = _safe_read_json_file(cand)
            if data is not None:
                primitive_json_path = str(cand.resolve())
                primitive_summary = _summarize_primitive_decomp(data)

        if confidence_json_path is None:
            cand = d / "scan_confidence.json"
            data = _safe_read_json_file(cand)
            if data is not None:
                confidence_json_path = str(cand.resolve())
                confidence_summary = _summarize_scan_confidence(data)

    return {
        "photo_reproject_pngs": reproject_pngs,
        "photo_reproject_reports": reproject_reports,
        "primitive_decomposition_json": primitive_json_path,
        "primitive_decomposition_summary": primitive_summary,
        "scan_confidence_json": confidence_json_path,
        "scan_confidence_summary": confidence_summary,
    }

# Deliverable -> file names that satisfy it, most wanted first, and what kind of file it must be.
DELIVERABLE_FILES: dict[str, list[tuple[tuple[str, ...], str]]] = {
    "mesh": [(("{p}.3mf", "{p}.stl"), "mesh")],
    "light": [(("{p}_light.3mf", "{p}_light.stl"), "mesh")],
    "step": [(("{p}.step",), "step")],
    "sc": [(("{p}.sc",), "file")],
    "renders": [(("{p}_hero.png",), "image"), (("{p}_views.png", "{p}_sheet.png"), "image")],
    "plate": [(("{p}_h2c_plate.3mf",), "plate")],
    "preview_png": [(("{p} - preview.png",), "image")],
    "preview_stl": [(("{p} - preview.stl", "preview.stl", "{p}_preview.stl"), "mesh")],
    "product_info": [(("{p} - product info.txt",), "product_info")],
}  # fmt: skip


def deliverable_path(out_dir: str | Path, prefix: str, kind: str, index: int = 0) -> Path:
    """The preferred file name of a deliverable."""
    return Path(out_dir) / DELIVERABLE_FILES[kind][index][0][0].format(p=prefix)


def _content_problem(path: Path, kind: str) -> str | None:
    """Open the file as what it claims to be; text saved as `.3mf` is not a mesh."""
    try:
        if kind == "mesh":
            if len(load_trimesh(path, process=False, merge_vertices=True).faces) == 0:
                return "contains no triangles"
        elif kind == "step":
            with path.open("rb") as fh:
                head = fh.read(256)
                fh.seek(max(0, path.stat().st_size - 256))
                tail = fh.read()
            if b"ISO-10303-21" not in head or b"END-ISO-10303-21" not in tail:
                return "is not a complete STEP file"
        elif kind == "image":
            with Image.open(path) as im:
                im.verify()
        elif kind == "plate":
            with zipfile.ZipFile(path) as zf:
                if zf.testzip() or not any(n.endswith(".gcode") for n in zf.namelist()):
                    return "holds no sliced G-code"
        elif kind == "product_info":
            text = path.read_text(encoding="utf-8")
            absent = [f for f in ("Title", "Price", "SKU", "Weight", "Status", "Inventory") if not re.search(rf"^{f}: \S", text, re.M)]
            if absent:
                return f"has no {', '.join(absent)} line"
    except Exception as exc:
        return f"cannot be read as a {kind} ({type(exc).__name__}: {exc})"[:200]
    return None


def _checks(events: Iterable[dict[str, Any]], tool: str | None = None) -> list[dict[str, Any]]:
    return [e for e in events if e.get("event") == "check" and (tool is None or e["tool"] == tool)]


def _hashes(records: Iterable[dict[str, Any]]) -> set[str]:
    return {r["sha256"] for r in records if r.get("sha256")}


def latest_result(events: list[dict[str, Any]], tool: str, sha: str, key: str) -> dict[str, Any] | None:
    """The newest result of a tool on exactly this file with exactly this part of the spec."""
    found = [e for e in _checks(events, tool) if sha in _hashes(e["inputs"]) and e["spec_key"] == key]
    return found[-1] if found else None


def producer(events: list[dict[str, Any]], sha: str) -> dict[str, Any] | None:
    """The newest recorded step that wrote this exact file."""
    found = [e for e in _checks(events) if sha in _hashes(e["outputs"])]
    return found[-1] if found else None


def _trace(events: list[dict[str, Any]], spec: dict[str, Any], sha: str, mesh_sha: str, seen: frozenset[str] = frozenset()) -> str | None:
    """Why a file does not trace back to the current mesh, or None when it does."""
    if sha == mesh_sha:
        return None
    if sha in seen:
        return "has a circular history"
    made = producer(events, sha)
    if made is None:
        return "was not written by a recorded tool run, or was changed afterwards"
    if not made["passed"]:
        return f"comes from a {made['tool']} run that failed: {made['blocking'][0]}"
    if made["spec_key"] != spec_key(spec, made["tool"]):
        return f"was made by {made['tool']} with a different spec"
    if mesh_sha in _hashes(made["outputs"]):
        return None  # written together with the mesh
    sources = _hashes(made["inputs"])
    reasons = [_trace(events, spec, s, mesh_sha, seen | {sha}) for s in sources]
    if any(r is None for r in reasons):
        return None
    return f"was made by {made['tool']} from another version of the mesh"


def verify_deliverables_bundle(
    output_dir: str | Path,
    prefix: str | None = None,
    require_step: bool = False,
    require_light: bool = False,
    require_renders: bool = False,
    run_dir: str | Path | None = None,
    require_review: bool = True,
) -> dict[str, Any]:
    """Final gate: every deliverable in the spec opens, traces to the current mesh, and was checked and reviewed.

    The `require_*` flags can only add to the deliverables the spec names. `require_review=False` is for the
    reviewer's packet, which is built before the review exists; the public tool always requires it.
    """
    out = Path(output_dir)
    blocking: list[str] = []
    warnings: list[str] = []
    missing: list[str] = []
    found: dict[str, str] = {}
    evidence: dict[str, Any] = {}
    files: dict[str, str] = {}

    spec = None
    events: list[dict[str, Any]] = []
    if run_dir is None:
        blocking.append("No run_dir given, so there is no record of any check.")
    else:
        try:
            spec = run_spec(run_dir)
            events = _read_ledger_events(Path(run_dir))
            if spec is None:
                blocking.append("The run has no part spec, so what it must satisfy is unknown. Add one with ledger_init (spec_path, update=true).")
            else:
                blocking += [f"Not answered in the spec: {q}" for q in open_questions(spec)]
        except (FileNotFoundError, ValueError) as exc:
            blocking.append(f"The run cannot be read: {exc}")

    prefix = prefix or (spec["prefix"] if spec else None)
    if not prefix:
        raise ValueError("prefix is required when the run has no spec.")
    wanted = dict.fromkeys(["mesh", *(spec["deliverables"] if spec else [])])
    wanted.update({k: None for k, on in (("step", require_step), ("light", require_light), ("renders", require_renders)) if on})

    hashes: dict[str, str] = {}
    for kind in wanted:
        for names, content in DELIVERABLE_FILES[kind]:
            names = tuple(n.format(p=prefix) for n in names)
            path = next((out / n for n in names if (out / n).is_file() and (out / n).stat().st_size > 0), None)
            label = kind if len(DELIVERABLE_FILES[kind]) == 1 else names[0].removeprefix(prefix).strip("_").split(".")[0]
            if path is None:
                missing.append(" or ".join(names))
                continue
            found[label] = str(path)
            problem = _content_problem(path, content)
            if problem:
                blocking.append(f"{path.name} {problem}.")
                continue
            hashes[label] = files[str(path.resolve())] = file_sha256(path)
            # When both `{p}.3mf` and `{p}.stl` exist, include the sibling primary STL in the bundle & review packet too.
            if kind == "mesh" and len(names) > 1:
                for alt_name in names:
                    alt_path = out / alt_name
                    if alt_path == path or not alt_path.is_file() or alt_path.stat().st_size == 0:
                        continue
                    alt_problem = _content_problem(alt_path, content)
                    if alt_problem:
                        blocking.append(f"{alt_path.name} {alt_problem}.")
                        continue
                    alt_key = f"mesh_{alt_path.suffix.lstrip('.').lower()}"
                    found[alt_key] = str(alt_path)
                    files[str(alt_path.resolve())] = file_sha256(alt_path)
    blocking += [f"Missing deliverable: {m}." for m in missing]

    qa_ok: bool | None = None
    mesh_sha = hashes.get("mesh")
    if spec is not None and mesh_sha is not None:
        checks = ["qa_preflight"] + (["qa_fit"] if spec["fit_checks"] else [])
        qa_ok = True
        for tool in checks:
            e = latest_result(events, tool, mesh_sha, spec_key(spec, tool))
            problem = None
            if e is None:
                on_mesh = [x for x in _checks(events, tool) if mesh_sha in _hashes(x["inputs"])]
                problem = "with the current spec" if on_mesh else ("on this version of the mesh; it changed after its check" if _checks(events, tool) else "on the mesh")
                problem = f"{tool} has not been run {problem}."
            elif not e["passed"]:
                problem = f"{tool} failed on the mesh: {e['blocking'][0]}"
            else:
                changed = [r["path"] for r in e["inputs"] if not Path(r["path"]).is_file() or file_sha256(r["path"]) != r["sha256"]]
                if changed:
                    problem = f"{tool} used files that have changed since: {', '.join(Path(c).name for c in changed)}."
                warnings += [f"{tool}: {w}" for w in e["warnings"]]
                evidence[tool] = e["timestamp"]
            if problem:
                qa_ok = False
                blocking.append(problem)
        if "product_info" in hashes and "plate" in wanted:
            made = producer(events, hashes["product_info"])
            if made is not None and hashes.get("plate") not in _hashes(made["inputs"]):
                blocking.append(f"{Path(found['product_info']).name} was calculated from a different slice than the current plate.")
        for label, sha in hashes.items():
            if label == "mesh":
                continue
            problem = _trace(events, spec, sha, mesh_sha)
            if problem:
                blocking.append(f"{Path(found[label]).name} {problem}.")
            else:
                e = producer(events, sha)
                evidence[label] = e["tool"] if e else "same file as the mesh"
                if e and label == "plate" and (e["tool"] != "bambu_slice" or e["params"].get("bare")):
                    blocking.append(f"{Path(found[label]).name} is not a plate for printing: it was sliced without supports to weigh the part.")
                if e and label == "plate":
                    warnings += [f"{e['tool']}: {w}" for w in e["warnings"]]

    if require_review and spec is not None:
        problem = review_problem(events, spec_fingerprint(run_dir), files)
        if problem:
            blocking.append(problem)
        else:
            last = [e for e in events if e.get("event") == "review"][-1]
            evidence["review"] = f"{last['reviewer']}, {last['timestamp']}"

    rep = {
        "ok": False,
        "output_dir": str(out),
        "prefix": prefix,
        "missing": missing,
        "found": found,
        "qa_ok": qa_ok,
        "evidence": evidence,
        "file_hashes": files,
    }
    return to_json_safe(set_verdict(rep, blocking, list(dict.fromkeys(warnings))))


# ---------------------------------------------------------------------------
# Independent review
# ---------------------------------------------------------------------------


def spec_fingerprint(run_dir: str | Path | None) -> str | None:
    """Hash of the whole spec as loaded, so reformatting the file does not matter but any changed value does."""
    import hashlib

    spec = run_spec(run_dir) if run_dir is not None else None
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest() if spec is not None else None


def review_problem(events: list[dict[str, Any]], spec_sha: str | None, files: dict[str, str]) -> str | None:
    """Why the latest review does not cover the files as they are now; None when it does and it passed."""
    reviews = [e for e in events if e.get("event") == "review"]
    if not reviews:
        return "No independent review is recorded. Build one with review_packet, give it to a fresh reviewer, and record it with review_record."
    last = reviews[-1]
    if last["verdict"] != "pass":
        return f"The last review by {last['reviewer']} asks for changes: {'; '.join(f['summary'] for f in last['findings'][:3])}"
    if last["spec_sha"] != spec_sha:
        return "The spec changed after the review."
    reviewed = last["files"]
    changed = [Path(p).name for p, sha in files.items() if reviewed.get(p) != sha]
    if changed:
        return f"Changed or added after the review: {', '.join(changed)}."
    if last["reviewer"].casefold() in {b.casefold() for b in builders(events)}:
        return f"The reviewer {last['reviewer']!r} is recorded as a builder of this part."
    return None


_STANDARD_REVIEW_SHEET_NAMES: tuple[str, ...] = (
    "cad_photo_reproject.png",
    "photo_reproject.png",
    "cad_vs_scan_views.png",
)
_STANDARD_REVIEW_SHEET_GLOBS: tuple[str, ...] = (
    "*_photo_reproject.png",
    "*_corners.png",
    "*_compare.png",
    "*_views.png",
    "*_hero.png",
)


def _discover_standard_review_sheets(output_dir: Path) -> list[str]:
    """Auto-discover non-symlink, non-empty standard review PNGs in `output_dir` and `output_dir / 'work'`."""
    discovered: list[str] = []
    seen: set[str] = set()
    for d in (output_dir, output_dir / "work"):
        if d.is_symlink() or not d.is_dir():
            continue
        candidates: list[Path] = [d / name for name in _STANDARD_REVIEW_SHEET_NAMES]
        for pattern in _STANDARD_REVIEW_SHEET_GLOBS:
            candidates.extend(sorted(d.glob(pattern)))
        for p in candidates:
            if p.is_symlink() or not p.is_file():
                continue
            try:
                if p.stat().st_size == 0:
                    continue
            except OSError:
                continue
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                discovered.append(rp)
    return discovered


def build_review_packet(run_dir: str | Path, output_dir: str | Path, out_json: str | Path, out_md: str | Path | None = None) -> dict[str, Any]:
    """Write what an independent reviewer needs: claims, checks with warnings, declared exceptions, sheets and hashes."""
    status = get_ledger_status(run_dir)
    events = _read_ledger_events(Path(run_dir))
    spec = run_spec(run_dir)
    if spec is None:
        raise ValueError("The run has no part spec; a reviewer would have nothing to check against.")
    if not builders(events):
        raise ValueError("No builder is recorded, so reviewer and builder cannot be compared. Run ledger_init again with builder=<your name or thread>.")
    bundle = verify_deliverables_bundle(output_dir, run_dir=run_dir, require_review=False)
    current = set(bundle["file_hashes"].values())
    checks = [
        {k: e[k] for k in ("tool", "passed", "blocking", "warnings", "exceptions", "params", "timestamp")}
        | {"file": Path(e["inputs"][0]["path"]).name if e["inputs"] else ""}
        for e in _checks(events)
        if (_hashes(e["inputs"]) | _hashes(e["outputs"])) & current
    ]
    latest = status["latest_iteration"] or {}
    out_dir_path = Path(output_dir)
    design_intent = _discover_design_intent_evidence(out_dir_path)
    verification_tools = _discover_verification_mcp_context(out_dir_path)
    discovered_sheets = _discover_standard_review_sheets(out_dir_path)
    sheets = [
        *design_intent["photo_reproject_pngs"],
        *discovered_sheets,
        *(p for p in bundle["file_hashes"] if p.endswith(".png")),
    ]
    for e in _checks(events):  # review sheets kept in the run folder, as long as they show the current mesh
        if _hashes(e["inputs"]) & current and (e["tool"].startswith("render_") or e["tool"] == "qa_preflight"):
            sheets += [r["path"] for r in e["outputs"] if r["path"].endswith(".png") and file_record(r["path"]) == r]
    packet = {
        "part_name": spec["part_name"],
        "run_dir": str(Path(run_dir).resolve()),
        "output_dir": str(Path(output_dir).resolve()),
        "builders": builders(events),
        "claims": {
            "version": latest.get("version_tag"),
            "what_was_done": latest.get("operations_summary"),
            "qa_passed": latest.get("qa_passed"),
            "qa_source": latest.get("qa_source"),
            "notes": latest.get("notes"),
        },
        "spec": spec,
        "open_questions": open_questions(spec),
        "bundle_blocking": bundle["blocking"],
        "bundle_warnings": bundle["warnings"],
        "checks": checks,
        "design_intent_evidence": design_intent,
        "design_intent_checklist": list(DESIGN_INTENT_CHECKLIST),
        "verification_tools": verification_tools,
        "sheets": list(dict.fromkeys(sheets)),
        "files": bundle["file_hashes"],
        "spec_sha": spec_fingerprint(run_dir),
        "previous_findings": [f for e in events if e.get("event") == "review" for f in e["findings"]],
        "reviewer_instructions": [
            "You must not have built or logged this part. Do not edit its files; report findings.",
            "OrbitScan MCP & verification tools are AUTHORIZED for this independent review: you may use ./bin/orbitscan-mcp (MCP server 'orbitscan-mesh') and ./bin/meshkit (MCP server 'orbitscan-meshkit') for read-only metrology/QA checks. When Active Vision is armed (check active_vision_status first), you are encouraged to call capture_active_closeup (purpose=\"cad_inspect\" ONLY — using optical zoom and torch=true as needed) and overlay_cad_on_closeup to verify tough-to-see shapes, holes, mounts, bosses, deep pockets, undercuts, or any suspected mismatch directly against the real part, saving any new review overlays strictly under work/review_*.png. Never call execute_nbv_infill, submit_cad_result, or claim_cad_job, and never edit deliverables or spec.json.",
            "Foreground calibrated photo-reprojection & primitive design-intent checks FIRST (planar vs curved class, sharp creases, 2D silhouette IoU/contour fit, and excluded putty/fixture zones) before chasing noisy scan deviation in occluded regions.",
            "Repeat at least one check yourself on the file itself (qa_preflight, qa_fit, gcode_audit, or photo_reproject) instead of trusting the list.",
            "Memory rules for your own Python scripts: run ONE heavy script at a time. If a command times out or moves to the background, wait for it or stop it before you start another. Cast rays with meshkit.io_utils.raycast_first_hit(mesh, origins, directions), never mesh.ray.* with more than a few thousand rays. Try photo_reproject before writing your own photo overlay. Exit code 143 or 137 means the script used too much memory (see work/memory_guard.jsonl): do not rerun it unchanged.",
            "Look at every sheet and compare it with the source photos. The corner sheet is flat-shaded: stripes on it are real facets. Judge each warning and each declared exception: is its reason true?",
            "Check the spec against what the user said. A critical size that nobody measured is a finding.",
            "Finish with review_record. verdict 'pass' means you would print and sell this part as it is.",
        ],
    }
    packet = to_json_safe(packet)
    out_json = Path(out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(packet, indent=1) + "\n", encoding="utf-8")
    if out_md is not None:
        Path(out_md).write_text(_packet_markdown(packet, out_json), encoding="utf-8")
    return {
        "out_json": str(out_json),
        "out_md": str(out_md) if out_md is not None else None,
        "files": len(packet["files"]),
        "bundle_blocking": bundle["blocking"],
        "next_step": "Start a fresh reviewer (not you) with this packet. It records its verdict with review_record.",
    }


def _packet_markdown(p: dict[str, Any], out_json: Path) -> str:
    def bullets(items: Iterable[Any]) -> str:
        return "\n".join(f"- {i}" for i in items) or "- none"

    def checklist(items: Iterable[Any]) -> str:
        return "\n".join(f"- [ ] {i}" for i in items) or "- none"

    di = p.get("design_intent_evidence") or {}
    di_lines: list[str] = []
    for png in di.get("photo_reproject_pngs") or []:
        di_lines.append(f"photo_reproject overlay: `{png}`")
    for rep in di.get("photo_reproject_reports") or []:
        di_lines.append(
            f"photo_reproject metrics (`{Path(rep['path']).name}`): verdict={rep.get('verdict')}, "
            f"mean_silhouette_iou={rep.get('mean_silhouette_iou')}, "
            f"median_contour_px={rep.get('median_contour_px')}, p90_contour_px={rep.get('p90_contour_px')} "
            f"({rep.get('views_rendered')} views)"
        )
    if di.get("primitive_decomposition_json"):
        di_lines.append(
            f"primitive_decomposition: `{di['primitive_decomposition_json']}` "
            f"({json.dumps(di.get('primitive_decomposition_summary') or {}, sort_keys=True)})"
        )
    if di.get("scan_confidence_json"):
        di_lines.append(
            f"scan_confidence: `{di['scan_confidence_json']}` "
            f"({json.dumps(di.get('scan_confidence_summary') or {}, sort_keys=True)})"
        )

    vt = p.get("verification_tools") or {}
    vt_lines: list[str] = [
        f"Read-only MeshKit CLI / MCP (`{vt.get('meshkit_cli', './bin/meshkit')}`): {', '.join(f'`{t}`' for t in (vt.get('meshkit_tools') or _REVIEWER_MESHKIT_TOOLS))}",
        f"Read-only OrbitScan MCP CLI (`{vt.get('orbitscan_mcp_cli', './bin/orbitscan-mcp')}`): {', '.join(f'`{t}`' for t in (vt.get('orbitscan_mcp_tools') or _REVIEWER_ORBITSCAN_MCP_TOOLS))}",
    ]
    if vt.get("mcp_servers"):
        vt_lines.append(f"Configured `mcp.json` servers: {', '.join(f'`{s}`' for s in vt['mcp_servers'])}")
    if vt.get("active_vision_armed") and vt.get("session_id"):
        sid = vt["session_id"]
        out_dir_path = Path(p.get("output_dir") or ".")
        used = vt.get("shots_used", 0)
        cap = vt.get("max_shots", 12)
        rem = vt.get("shots_remaining", max(0, cap - used))
        status_args = json.dumps({"session_id": sid})
        cap_args = json.dumps({
            "session_id": sid,
            "target_xyz_mm": [0.0, 0.0, 0.0],
            "normal_xyz": [0.0, 0.0, 1.0],
            "feature_span_mm": 35.0,
            "zoom_factor": 2.0,
            "torch": True,
            "purpose": "cad_inspect",
        })
        ov_args = json.dumps({
            "cad_mesh_path": str(out_dir_path / "rebuilt_cad_mm.stl"),
            "photo_path": "<returned jpg_saved_path or saved_path>",
            "out_png_path": str(out_dir_path / "work" / "review_overlay_01.png"),
            "turntable_deg": 0.0,
            "arm_deg": 35.0,
            "zoom_factor": 2.0,
            "rig_calibration_path": "scans/_rig_calibration.json",
        })
        vt_lines.append(
            f"Active Vision live rig: **ARMED** for `{sid}` (`{used}/{cap}` shots used, `{rem}` remaining; user can increase the photo allowance anytime in Studio)."
        )
        vt_lines.append(
            "Active Vision guidance: proactively take high-detail zoomed/torch close-ups on tough-to-see shapes, holes, mounting ears/bosses, pockets, undercuts, or shadowed/low-confidence areas instead of guessing from blurry scan mesh triangles."
        )
        if vt.get("closeup_count"):
            names = ", ".join(f"`{n}`" for n in (vt.get("closeup_files") or []))
            vt_lines.append(f"Existing `active_closeups/` images ({vt['closeup_count']}): {names}")
        vt_lines.append(f"Check readiness: `./bin/orbitscan-mcp --cli active_vision_status --args '{status_args}'`")
        vt_lines.append(f"Targeted close-up (`purpose=\"cad_inspect\"` ONLY): `./bin/orbitscan-mcp --cli capture_active_closeup --args '{cap_args}'`")
        vt_lines.append(f"Wireframe overlay (under `work/review_*.png`): `./bin/orbitscan-mcp --cli overlay_cad_on_closeup --args '{ov_args}'`")
    else:
        vt_lines.append(
            "Active Vision live rig: not currently armed for this run. `active_vision_status`, `capture_active_closeup` (`purpose=\"cad_inspect\"`), and `overlay_cad_on_closeup` become available automatically when AI Rig Control is armed in Studio."
        )
    vt_lines.append(
        "Boundaries: save any new review overlays under `work/review_*.png`; never call "
        + ", ".join(f"`{t}`" for t in (vt.get("disallowed_for_reviewer") or _REVIEWER_DISALLOWED_TOOLS))
        + "; never edit deliverables or `spec.json`."
    )

    exceptions = {json.dumps(x, sort_keys=True) for c in p["checks"] for x in c["exceptions"]}
    return (
        f"# Review packet: {p['part_name']}\n\nBuilt by: {', '.join(p['builders'])}. Packet: `{out_json}`\n\n"
        f"## Your task\n{bullets(p['reviewer_instructions'])}\n\n"
        f"## Verification Tools & MCP (Available to Reviewer)\n{bullets(vt_lines)}\n\n"
        f"## Design-Intent Photo-Reprojection Checklist\n{checklist(p.get('design_intent_checklist') or DESIGN_INTENT_CHECKLIST)}\n\n"
        f"## Design-Intent Evidence\n{bullets(di_lines)}\n\n"
        f"## Claims\n{bullets(f'{k}: {v}' for k, v in p['claims'].items())}\n\n"
        f"## Not yet satisfied\n{bullets(p['bundle_blocking'])}\n\n## Open questions for the user\n{bullets(p['open_questions'])}\n\n"
        f"## Checks\n{bullets(f'''{c['tool']} on {c['file']}: {'pass' if c['passed'] else 'FAIL ' + str(c['blocking'])}''' for c in p['checks'])}\n\n"
        f"## Warnings\n{bullets(p['bundle_warnings'])}\n\n## Declared exceptions\n{bullets(sorted(exceptions))}\n\n"
        f"## Sheets\n{bullets(p['sheets'])}\n\n## Files under review\n{bullets(f'`{Path(f).name}` {h}' for f, h in p['files'].items())}\n\n"
        f"## Earlier findings\n{bullets(f['severity'] + ': ' + f['summary'] for f in p['previous_findings'])}\n"
    )


def record_review(packet_json: str | Path, reviewer: str, verdict: str, findings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Record a reviewer's verdict on exactly the files in the packet."""
    packet = json.loads(Path(packet_json).read_text(encoding="utf-8"))
    run_dir = packet["run_dir"]
    events = _read_ledger_events(Path(run_dir))
    reviewer = str(reviewer or "").strip()
    findings = list(findings or [])
    built_by = builders(events)
    if not reviewer:
        raise ValueError("reviewer is required: say who you are.")
    if not built_by:
        raise ValueError("No builder is recorded for this run, so independence cannot be checked.")
    if reviewer.casefold() in {b.casefold() for b in built_by}:
        raise ValueError(f"{reviewer!r} is recorded as a builder of this part. The review must come from someone else.")
    if verdict not in ("pass", "changes"):
        raise ValueError("verdict must be 'pass' or 'changes'.")
    for f in findings:
        if not isinstance(f, dict) or f.get("severity") not in ("blocking", "minor") or not str(f.get("summary") or "").strip():
            raise ValueError("Each finding needs severity 'blocking' or 'minor' and a summary.")
    blockers = [f for f in findings if f["severity"] == "blocking"]
    if verdict == "pass" and blockers:
        raise ValueError("A review with blocking findings cannot pass.")
    if verdict == "changes" and not findings:
        raise ValueError("Say what must change: findings_json is empty.")
    changed = [p for p, sha in packet["files"].items() if not Path(p).is_file() or file_sha256(p) != sha]
    if changed or packet["spec_sha"] != spec_fingerprint(run_dir):
        raise ValueError(f"The files changed after the packet was built ({', '.join(Path(c).name for c in changed) or 'the spec'}). Build a new packet.")
    if verdict == "pass":
        bundle = verify_deliverables_bundle(packet["output_dir"], run_dir=run_dir, require_review=False)
        if not bundle["passed"]:
            raise ValueError("Cannot pass a part whose own checks are not satisfied: " + " ".join(bundle["blocking"]))
    append_event(
        run_dir,
        {"event": "review", "reviewer": reviewer, "verdict": verdict, "findings": findings, "files": packet["files"], "spec_sha": packet["spec_sha"]},
    )
    rounds = _open_review_rounds(_read_ledger_events(Path(run_dir)))
    rep: dict[str, Any] = {"reviewer": reviewer, "verdict": verdict, "findings": len(findings), "rounds_without_pass": rounds}
    if verdict == "pass":
        rep["next_step"] = "Run verify_bundle. Any later file change makes this review void."
    elif rounds >= REVIEW_ROUNDS_BEFORE_USER:
        rep["next_step"] = f"{rounds} reviews in a row asked for changes. Stop and tell the user what keeps coming back."
    else:
        rep["next_step"] = "Send the findings to the builder, who fixes them and builds a new packet."
    return rep


def _open_review_rounds(events: list[dict[str, Any]]) -> int:
    n = 0
    for e in reversed([e for e in events if e.get("event") == "review"]):
        if e["verdict"] == "pass":
            break
        n += 1
    return n


# ---------------------------------------------------------------------------
# Handoff
# ---------------------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def build_handoff(run_dir: str | Path, output_dir: str | Path | None = None, out_md: str | Path | None = None) -> dict[str, Any]:
    """Everything a new agent needs to continue this part: decisions, what still holds, what is open, and the next step."""
    from meshkit.print_log import relevant_prints

    run = Path(run_dir)
    meta = _read_meta(run)
    status = get_ledger_status(run)
    events = _read_ledger_events(run)
    spec = run_spec(run)
    if output_dir is None and spec and spec.get("build"):
        output_dir = Path(spec["build"]["output"]).parent
    bundle = verify_deliverables_bundle(output_dir, run_dir=run) if output_dir is not None and spec else None

    if spec is None:
        next_step = "This run has no part spec. Write one (references/part-spec.md) and attach it with ledger_init spec_path, update=true."
    elif status["escalate_fresh_rebuild"]:
        next_step = "Stop patching: " + status["escalation_reason"]
    elif _open_review_rounds(events) >= REVIEW_ROUNDS_BEFORE_USER:
        next_step = "The review is not converging. Tell the user what keeps coming back."
    elif bundle is None:
        next_step = "Build the part, then run the checks with run_dir."
    elif bundle["passed"]:
        next_step = "Everything is verified. Hand the files to the user, and log the print with print_log_add when they print it."
    else:
        next_step = f"Fix first: {bundle['blocking'][0]}"

    root = Path(meta.get("spec_path") or run).resolve().parent
    git = {"branch": _git(root, "branch", "--show-current"), "last_commits": _git(root, "log", "--oneline", "-5").splitlines(),
           "uncommitted": _git(root, "status", "--short").splitlines()[:15]}  # fmt: skip
    reviews = [e for e in events if e.get("event") == "review"]
    rep = to_json_safe(
        {
            "part_name": status["part_name"],
            "run_dir": str(run.resolve()),
            "output_dir": str(output_dir) if output_dir is not None else None,
            "next_step": next_step,
            "spec_path": meta.get("spec_path"),
            "decisions": (spec or {}).get("notes"),
            "ask_user": open_questions(spec) if spec else [],
            "blocking": bundle["blocking"] if bundle else None,
            "warnings": bundle["warnings"] if bundle else None,
            "iterations": [{k: i.get(k) for k in ("version_tag", "operations_summary", "qa_passed", "qa_source", "notes")} for i in status["iterations"][-5:]],
            "latest_checks": status["latest_checks"],
            "review": {"verdict": reviews[-1]["verdict"], "reviewer": reviews[-1]["reviewer"], "findings": reviews[-1]["findings"]} if reviews else None,
            "prints": relevant_prints(spec or {}, status["part_name"]),
            "git": git,
        }
    )
    if out_md is not None:
        Path(out_md).parent.mkdir(parents=True, exist_ok=True)
        Path(out_md).write_text(_handoff_markdown(rep), encoding="utf-8")
        rep["out_md"] = str(out_md)
    return rep


def _handoff_markdown(r: dict[str, Any]) -> str:
    def bullets(items: Iterable[Any] | None) -> str:
        return "\n".join(f"- {i}" for i in items or []) or "- none"

    return (
        f"# Handoff: {r['part_name']}\n\n**Next step:** {r['next_step']}\n\n- Spec: `{r['spec_path']}`\n- Run: `{r['run_dir']}`\n- Files: `{r['output_dir']}`\n\n"
        f"## Settled decisions\n{r['decisions'] or 'See the spec.'}\n\n## Ask the user\n{bullets(r['ask_user'])}\n\n"
        f"## Not satisfied yet\n{bullets(r['blocking'])}\n\n## Warnings\n{bullets(r['warnings'])}\n\n"
        f"## Last iterations\n{bullets(f'''{i['version_tag']}: {i['operations_summary']} (QA {'passed' if i['qa_passed'] else 'failed'}, {i['qa_source'] or 'claimed'}) {i['notes'] or ''}''' for i in r['iterations'])}\n\n"
        f"## Latest tool results\n{bullets(f'''{c['tool']} on {c['file']}: {'pass' if c['passed'] else 'FAIL: ' + '; '.join(c['blocking'])}''' for c in r['latest_checks'])}\n\n"
        f"## Last review\n{json.dumps(r['review']) if r['review'] else 'none'}\n\n"
        "Fresh independent reviewers are encouraged to use OrbitScan MCP (`./bin/orbitscan-mcp` & `./bin/meshkit`) for read-only verification and, when AI Rig Control is armed, Active Vision close-ups (`purpose=\"cad_inspect\"`, overlays under `work/review_*.png`) whenever verifying tough-to-see shapes, holes, mounts, pockets, or fine details.\n\n"
        f"## Prints to learn from\n{bullets(f'''{p['part']} ({p['date']}): {p['result']}. Rule: {p.get('rule') or 'none yet'}''' for p in r['prints'])}\n\n"
        f"## Git\nBranch `{r['git']['branch']}`\n{bullets(r['git']['last_commits'])}\n\nUncommitted:\n{bullets(r['git']['uncommitted'])}\n"
    )
