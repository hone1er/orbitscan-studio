# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless SolidCraft CLI bridge for parametric B-Rep CAD builds, evaluation, Metal GPU snapshots, and STL-to-STEP conversion."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Mapping, Sequence

from meshkit.evidence import staged_outputs
from meshkit.io_utils import load_trimesh, to_json_safe

__all__ = [
    "DEFAULT_SOLIDCRAFT_BIN",
    "solidcraft_run",
    "solidcraft_eval",
    "solidcraft_snapshot",
    "solidcraft_stl_to_step",
]

DEFAULT_SOLIDCRAFT_BIN = "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli"


def _require_bin(solidcraft_bin: str | Path = DEFAULT_SOLIDCRAFT_BIN) -> Path:
    p = Path(solidcraft_bin)
    if not p.is_file():
        raise FileNotFoundError(f"solidcraft-cli binary not found at: {p}")
    return p


def _parse_json_stdout(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Handle occasional non-JSON prefix lines by slicing from first '{' or '['
        idx_obj = text.find("{")
        idx_arr = text.find("[")
        starts = [i for i in (idx_obj, idx_arr) if i >= 0]
        if starts:
            return json.loads(text[min(starts) :])
        return {"raw_stdout": text[-2000:]}


def solidcraft_run(
    input_path: str | Path,
    in_design: str | Path | None = None,
    save_sc: str | Path | None = None,
    out_paths: Sequence[str | Path] | None = None,
    quality: str | None = "fine",
    chord_mm: float | None = None,
    params: Mapping[str, str] | None = None,
    allow_errors: bool = False,
    script_relative: bool = False,
    solidcraft_bin: str | Path = DEFAULT_SOLIDCRAFT_BIN,
) -> dict[str, Any]:
    """Run a SolidCraft command script (.json) or design (.sc/.step) headlessly and export outputs.

    Supports parametric overrides (`params={"L": "120 mm"}`), fine/finest or explicit `--chord`
    mesh export (`.3mf`/`.stl`/`.obj`), exact `.step` export, and saving editable `.sc` designs.
    """
    sc_bin = _require_bin(solidcraft_bin)
    src = Path(input_path)
    if not src.is_file():
        raise FileNotFoundError(f"SolidCraft input not found: {src}")

    cmd: list[str] = [str(sc_bin), "run", str(src)]
    if in_design is not None:
        cmd += ["--in", str(Path(in_design))]
    if chord_mm is not None:
        cmd += ["--chord", f"{float(chord_mm):g}"]
    elif quality is not None:
        cmd += ["--quality", str(quality)]
    if params:
        for k, v in params.items():
            cmd += ["--param", f"{k}={v}"]
    if allow_errors:
        cmd.append("--allow-errors")
    if script_relative:
        cmd.append("--script-relative")
    cmd += ["--results", "--timings"]

    targets = ([Path(save_sc)] if save_sc is not None else []) + [Path(p) for p in out_paths or []]
    with staged_outputs(targets) as staged:
        for i, t in enumerate(targets):
            cmd += ["--save" if save_sc is not None and i == 0 else "--out", str(staged.path(t))]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        parsed = _parse_json_stdout(proc.stdout)
        not_written = staged.missing()
        if proc.returncode == 0 and not not_written:
            staged.commit()

    error = parsed.get("error") if isinstance(parsed, dict) else None
    if not staged.committed and not error and not_written:
        error = f"SolidCraft did not write: {not_written}"
    return to_json_safe(
        {
            "input_path": str(src),
            "returncode": int(proc.returncode),
            "passed": staged.committed,
            "outputs": [{"path": str(t), "exists": t.is_file(), "size_bytes": os.path.getsize(t) if t.is_file() else 0} for t in targets],
            "total_ms": parsed.get("total_ms") if isinstance(parsed, dict) else None,
            "error": error,
            "stderr": proc.stderr.strip()[-1000:] if proc.stderr.strip() else None,
            **({"old_outputs_renamed": staged.stale} if staged.stale else {}),
        }
    )


def solidcraft_eval(
    path: str | Path,
    in_design: str | Path | None = None,
    params: Mapping[str, str] | None = None,
    allow_errors: bool = False,
    solidcraft_bin: str | Path = DEFAULT_SOLIDCRAFT_BIN,
) -> dict[str, Any]:
    """Evaluate a SolidCraft `.sc`, `.json` command script, or `.step` file and return exact B-Rep metrics."""
    sc_bin = _require_bin(solidcraft_bin)
    src = Path(path)
    if not src.is_file():
        raise FileNotFoundError(f"SolidCraft input not found: {src}")

    cmd: list[str] = [str(sc_bin), "eval", str(src)]
    if in_design is not None:
        cmd += ["--in", str(Path(in_design))]
    if params:
        for k, v in params.items():
            cmd += ["--param", f"{k}={v}"]
    if allow_errors:
        cmd.append("--allow-errors")

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    parsed = _parse_json_stdout(proc.stdout)

    bodies = parsed.get("bodies", []) if isinstance(parsed, dict) else []
    compact_bodies = []
    for b in bodies:
        compact_bodies.append(
            {
                "name": b.get("name"),
                "closed": b.get("closed"),
                "volume_mm3": b.get("volume_mm3"),
                "area_mm2": b.get("area_mm2"),
                "faces": b.get("faces"),
                "edges": b.get("edges"),
                "bbox": b.get("bbox"),
                "center_of_mass": b.get("center_of_mass"),
            }
        )
    all_closed = bool(compact_bodies) and all(bool(b.get("closed")) for b in compact_bodies)
    passed = bool(proc.returncode == 0 and all_closed)

    return to_json_safe(
        {
            "path": str(src),
            "returncode": int(proc.returncode),
            "body_count": len(compact_bodies),
            "bodies": compact_bodies,
            "all_closed": all_closed,
            "passed": passed,
            "stderr": proc.stderr.strip()[-1000:] if proc.stderr.strip() else None,
        }
    )


def solidcraft_snapshot(
    path: str | Path,
    out_png: str | Path,
    in_design: str | Path | None = None,
    view: str = "iso",
    width: int = 960,
    height: int = 720,
    section: str | None = None,
    transparent: bool = False,
    no_grid: bool = True,
    no_axes: bool = True,
    quality: str = "fine",
    params: Mapping[str, str] | None = None,
    solidcraft_bin: str | Path = DEFAULT_SOLIDCRAFT_BIN,
) -> dict[str, Any]:
    """Render a Metal-GPU-accelerated headless viewport snapshot of a `.sc`, `.json`, or `.step` model."""
    sc_bin = _require_bin(solidcraft_bin)
    src = Path(path)
    if not src.is_file():
        raise FileNotFoundError(f"SolidCraft input not found: {src}")
    out_p = Path(out_png)

    cmd: list[str] = [
        str(sc_bin),
        "snapshot",
        str(src),
        "--view",
        str(view),
        "--width",
        str(int(width)),
        "--height",
        str(int(height)),
        "--quality",
        str(quality),
    ]
    if in_design is not None:
        cmd += ["--in", str(Path(in_design))]
    if section:
        cmd += ["--section", str(section)]
    if transparent:
        cmd.append("--transparent")
    if no_grid:
        cmd.append("--no-grid")
    if no_axes:
        cmd.append("--no-axes")
    if params:
        for k, v in params.items():
            cmd += ["--param", f"{k}={v}"]

    with staged_outputs([out_p]) as staged:
        proc = subprocess.run([*cmd, "--out", str(staged.path(out_p))], capture_output=True, text=True, check=False)
        if proc.returncode == 0 and not staged.missing():
            staged.commit()
    return to_json_safe(
        {
            "path": str(src),
            "out_png": str(out_p),
            "view": str(view),
            "section": section,
            "size_bytes": os.path.getsize(out_p) if out_p.is_file() else 0,
            "returncode": int(proc.returncode),
            "ok": staged.committed,
            "stderr": proc.stderr.strip()[-1000:] if proc.stderr.strip() else None,
        }
    )


def solidcraft_stl_to_step(
    mesh_path: str | Path,
    out_step: str | Path,
    units: str = "mm",
    tolerance_mm: float = 0.05,
    solidcraft_bin: str | Path = DEFAULT_SOLIDCRAFT_BIN,
) -> dict[str, Any]:
    """Convert a triangle mesh (`.stl`/`.3mf`/`.obj`/`.ply`) to a verified analytic B-Rep STEP via SolidCraft."""
    sc_bin = _require_bin(solidcraft_bin)
    src = Path(mesh_path)
    if not src.is_file():
        raise FileNotFoundError(f"Input mesh not found: {src}")
    dst = Path(out_step).resolve()

    with tempfile.TemporaryDirectory(prefix="meshkit_sc_step_") as td, staged_outputs([dst]) as staged:
        tmp_step = staged.path(dst)
        if src.suffix.lower() == ".stl":
            stl_in = src.resolve()
        else:
            stl_in = Path(td) / f"{src.stem}.stl"
            m = load_trimesh(src, process=False, merge_vertices=True)
            m.export(str(stl_in), file_type="stl")

        payload = {
            "input": str(stl_in),
            "output": str(tmp_step),
            "units": str(units),
            "tolerance": f"{float(tolerance_mm):g} mm",
        }
        proc = subprocess.run(
            [str(sc_bin), "exec", "file.stl_to_step", json.dumps(payload)],
            capture_output=True,
            text=True,
            check=False,
        )
        parsed = _parse_json_stdout(proc.stdout)
        if proc.returncode != 0 or staged.missing():
            return to_json_safe(
                {
                    "mesh_path": str(src),
                    "step_path": str(dst),
                    "returncode": int(proc.returncode),
                    "verified": False,
                    "error": proc.stderr.strip()[-1000:] or str(parsed),
                }
            )

        ev = solidcraft_eval(tmp_step, solidcraft_bin=sc_bin)
        bodies = ev.get("bodies") or []
        total_vol_cm3 = round(sum(float(b.get("volume_mm3") or 0.0) for b in bodies) / 1000.0, 4)
        verified = bool(ev.get("passed") and len(bodies) >= 1 and total_vol_cm3 > 0.0)
        size = os.path.getsize(tmp_step)
        if verified:
            staged.commit()

    return to_json_safe(
        {
            "mesh_path": str(src),
            "step_path": str(dst),
            "size_bytes": size,
            "converted_bodies": parsed.get("converted_bodies") if isinstance(parsed, dict) else None,
            "body_count": len(bodies),
            "volume_cm3": total_vol_cm3,
            "bodies": bodies,
            "verified": verified,
            **({} if verified else {"error": "The converted STEP did not reload as closed bodies, so it was not kept."}),
        }
    )
