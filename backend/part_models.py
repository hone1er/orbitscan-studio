# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which of a project's STL files is the current part.

Printing, extensions and the CAD agent all ask here, so they can never disagree.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, NamedTuple, Optional

CAD_STL = "rebuilt_cad_mm.stl"
EDITED_STL = "edited_part_mm.stl"
CLEANED_STL = "print_ready_cad_mm.stl"
STITCHED_STL = "stitched_full_360_mm.stl"
CALIBRATED_STL = "calibrated_part_mm.stl"

MESH_EDIT_DIR = "mesh_edit"
MESH_EDIT_STATE = "state.json"


class PartModel(NamedTuple):
    path: Path
    source: str


def _mtime_ns(path: Path) -> int:
    """Modification time, or 0 when there is no such file."""
    try:
        return path.stat().st_mtime_ns if path.is_file() else 0
    except OSError:
        return 0


def pick_part_model(
    out_dir: Path,
    *,
    include_cad: bool,
    include_edit: bool = True,
    include_cleaned: bool = True,
) -> Optional[PartModel]:
    """Return the best current model in a project's output folder, or None when nothing is built yet.

    A file made from the scan is skipped once the scan it came from is newer (rescaled, rebuilt or stitched).
    Between rebuilt CAD and an edited scan, the newer one is what the user last asked for.
    Set `include_cleaned=False` to skip post-rebored `print_ready_cad_mm.stl` when feeding a raw scan into CAD rebuild.
    """
    age = {name: _mtime_ns(out_dir / name) for name in (CAD_STL, EDITED_STL, CLEANED_STL, STITCHED_STL, CALIBRATED_STL)}
    scan = age[CALIBRATED_STL]
    scan_or_stitch = max(scan, age[STITCHED_STL])
    cad_ok = include_cad and age[CAD_STL] > 0 and age[CAD_STL] >= scan
    edit_ok = include_edit and age[EDITED_STL] > 0 and age[EDITED_STL] >= scan_or_stitch
    if cad_ok and edit_ok:
        cad_ok = age[CAD_STL] >= age[EDITED_STL]

    for usable, name, source in (
        (cad_ok, CAD_STL, "cad_rebuild"),
        (edit_ok, EDITED_STL, "mesh_edit"),
        (include_cleaned and age[CLEANED_STL] > 0 and age[CLEANED_STL] >= scan_or_stitch, CLEANED_STL, "cad_cleanup"),
        (age[STITCHED_STL] > 0 and age[STITCHED_STL] >= scan, STITCHED_STL, "dual_pass_stitch"),
        (scan > 0, CALIBRATED_STL, "metrology"),
    ):
        if usable:
            return PartModel(out_dir / name, source)
    return None


def model_dimensions(session_dir: Path, source: Optional[str], session: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """Return the saved size of the model picked above, falling back to the size of the scan."""
    report: Any = session.get(source) if source else None
    if source == "mesh_edit":
        try:
            state = json.loads((session_dir / MESH_EDIT_DIR / MESH_EDIT_STATE).read_text(encoding="utf-8"))
            report = state["edits"][-1]
        except (OSError, ValueError, LookupError, TypeError):
            report = None
    dims = report.get("dimensions_mm") if isinstance(report, dict) else None
    return dims if dims is not None else (session.get("metrology") or {}).get("dimensions_mm")


def has_real_size(session: Dict[str, Any]) -> bool:
    """False for a scan whose millimeters are still a guess."""
    metrology = session.get("metrology") or {}
    return bool(
        not metrology
        or metrology.get("calibrated")
        or metrology.get("calibration_method") == "imported_mesh_native_units"
    )
