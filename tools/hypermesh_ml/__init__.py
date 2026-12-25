# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project HyperMesh Wave 1 local Apple Silicon ML & Visual Hull toolkit.

Strictly local-only (zero cloud uploads, zero PyTorch runtime requirement) and
AGPL-3.0-compatible (hard-blocks Non-Commercial / research-only weights).
"""

from __future__ import annotations

from tools.hypermesh_ml.benchmark_coreml import (
    CoreMLBenchmarkResult,
    benchmark_coreml_model,
)
from tools.hypermesh_ml.model_registry import (
    ALLOWED_LICENSES,
    BANNED_NON_COMMERCIAL_MODELS,
    DigestMismatchError,
    LicensePolicyError,
    ModelSpec,
    UnpinnedModelError,
    UnsafeCachePathError,
    compute_artifact_sha256,
    get_model_spec,
    list_registered_models,
    register_model_spec,
    resolve_cache_root,
    resolve_model_cache_path,
    validate_license_allowed,
    verify_model_artifact_sha256,
)
from tools.hypermesh_ml.neighbor_matcher import (
    VALID_MATCHER_BACKENDS,
    RigMatchView,
    build_rig_neighbor_pairs,
    match_rig_neighbors,
)
from tools.hypermesh_ml.visual_hull_preview import (
    OSMB_HEADER_STRUCT,
    OSMB_MAGIC,
    CoverageGapBin,
    IncrementalVisualHullSession,
    VisualHullCameraView,
    VisualHullResult,
    build_visual_hull_preview,
    compute_coverage_gaps,
    pack_osmb,
    unpack_osmb,
)

__all__ = [
    "ALLOWED_LICENSES",
    "BANNED_NON_COMMERCIAL_MODELS",
    "CoreMLBenchmarkResult",
    "CoverageGapBin",
    "DigestMismatchError",
    "IncrementalVisualHullSession",
    "LicensePolicyError",
    "ModelSpec",
    "OSMB_HEADER_STRUCT",
    "OSMB_MAGIC",
    "RigMatchView",
    "UnpinnedModelError",
    "UnsafeCachePathError",
    "VALID_MATCHER_BACKENDS",
    "VisualHullCameraView",
    "VisualHullResult",
    "benchmark_coreml_model",
    "build_rig_neighbor_pairs",
    "build_visual_hull_preview",
    "compute_artifact_sha256",
    "compute_coverage_gaps",
    "get_model_spec",
    "list_registered_models",
    "match_rig_neighbors",
    "pack_osmb",
    "register_model_spec",
    "resolve_cache_root",
    "resolve_model_cache_path",
    "unpack_osmb",
    "validate_license_allowed",
    "verify_model_artifact_sha256",
]
