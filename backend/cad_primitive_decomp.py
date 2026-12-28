# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backend re-export wrapper for Stage-1 RANSAC primitive decomposition and scan confidence masking."""

from __future__ import annotations

from pathlib import Path
import sys


def _ensure_meshkit_importable() -> None:
    try:
        import meshkit  # noqa: F401
    except ImportError:
        meshkit_src = Path(__file__).resolve().parent.parent / "tools" / "meshkit" / "src"
        if meshkit_src.is_dir() and str(meshkit_src) not in sys.path:
            sys.path.insert(0, str(meshkit_src))


_ensure_meshkit_importable()

from meshkit.primitive_decomp import (  # noqa: E402
    decompose_scan_primitives,
    mask_scan_confidence,
)

__all__ = [
    "decompose_scan_primitives",
    "mask_scan_confidence",
]
