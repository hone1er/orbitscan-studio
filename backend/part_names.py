# SPDX-License-Identifier: AGPL-3.0-or-later
"""Put the part's name on every file that leaves Studio.

Inside a project the files keep fixed names (`calibrated_part_mm.stl`, `rebuilt_cad_mm.step`), because the
scan and CAD steps find them by those names. Downloads, project ZIPs, and files sent to extensions, slicers
and printers get the name here: "Horn cover" turns `rebuilt_cad_mm.step` into `Horn_cover_rebuilt_cad_mm.step`.
"""

from __future__ import annotations

import json
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any

# An `.obj` points to its `.mtl` by name, and programs look for `mcp.json` by name.
_KEEP_NAME = (".mtl", "mcp.json")
_MAX_SLUG_CHARS = 60


def part_slug(part_name: Any) -> str:
    """The part's name for use in a file name: spaces and symbols become `_`, accents are dropped."""
    plain = unicodedata.normalize("NFKD", str(part_name or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9-]+", "_", plain).strip("_-")[:_MAX_SLUG_CHARS].rstrip("_-")


def project_name(session_dir: Path) -> str:
    """The name the user gave the project in this folder, or "" when it has none."""
    try:
        return str(json.loads((session_dir / "session.json").read_text(encoding="utf-8")).get("name") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def with_part_name(filename: str, part_name: Any) -> str:
    """Put the part's name in front, unless the file already carries it or must keep its own name."""
    slug = part_slug(part_name)
    if not slug or not filename or filename.lower().endswith(_KEEP_NAME) or filename.lower().startswith(slug.lower()):
        return filename
    return f"{slug}_{filename}"


def copy_named_after_part(model: Path, folder: Path, part_name: Any) -> Path:
    """Copy a model under the part's name, for a slicer's title bar or a printer's screen."""
    named = with_part_name(model.name, part_name)
    if named == model.name:
        return model
    folder.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(model, folder / named))
