# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project HyperMesh Golden Benchmark Harness & Release Verification Gates."""

from tools.hypermesh_benchmark.adapters import (
    ADAPTER_REGISTRY,
    BenchmarkEngineAdapter,
    ColmapEngineAdapter,
    EngineRunResult,
    HyperMeshMetalAdapter,
    RealityKitEngineAdapter,
    StageTimings,
    StaticMeshAdapter,
    TurboRealityKitAdapter,
    get_adapter,
    register_adapter,
)
from tools.hypermesh_benchmark.evaluator import (
    compute_euler_genus,
    evaluate_candidate_mesh,
    evaluate_mesh_files,
)
from tools.hypermesh_benchmark.fixtures import (
    FIXTURE_BUILDERS,
    build_fixture,
    build_fixture_hard_specular,
    build_fixture_metrology_bracket,
    build_fixture_thin_wall_shell,
    export_fixture,
)
from tools.hypermesh_benchmark.gates import (
    WAVE1_THRESHOLDS,
    WAVE2_THRESHOLDS,
    GateThresholds,
    GateVerdict,
    collect_host_resource_headroom,
    evaluate_release_gate,
)

__all__ = [
    "ADAPTER_REGISTRY",
    "BenchmarkEngineAdapter",
    "ColmapEngineAdapter",
    "EngineRunResult",
    "FIXTURE_BUILDERS",
    "GateThresholds",
    "GateVerdict",
    "HyperMeshMetalAdapter",
    "RealityKitEngineAdapter",
    "StageTimings",
    "StaticMeshAdapter",
    "TurboRealityKitAdapter",
    "WAVE1_THRESHOLDS",
    "WAVE2_THRESHOLDS",
    "build_fixture",
    "build_fixture_hard_specular",
    "build_fixture_metrology_bracket",
    "build_fixture_thin_wall_shell",
    "collect_host_resource_headroom",
    "compute_euler_genus",
    "evaluate_candidate_mesh",
    "evaluate_mesh_files",
    "evaluate_release_gate",
    "export_fixture",
    "get_adapter",
    "register_adapter",
]
