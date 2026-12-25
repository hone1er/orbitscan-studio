# SPDX-License-Identifier: AGPL-3.0-or-later
"""Standalone Apple Silicon CoreML FP16 latency & peak-RSS micro-benchmark harness.

Usage:
    python -m tools.hypermesh_ml.benchmark_coreml --model xfeat
    python -m tools.hypermesh_ml.benchmark_coreml --model dsine --iterations 20

Gracefully reports ``skipped_missing_runtime`` or ``skipped_missing_artifact``
when ``coremltools`` or the local ``.mlpackage`` is absent so CI and lean installs
never break (zero auto-download, zero PyTorch dependency).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import platform
import resource
import sys
import time
from typing import Any, Dict, Optional, Tuple

import numpy as np

from tools.hypermesh_ml.model_registry import (
    get_model_spec,
    resolve_model_cache_path,
    verify_model_artifact_sha256,
)


def _peak_rss_mb() -> float:
    """Return current process peak RSS in MiB (macOS reports bytes; Linux reports KiB)."""
    raw = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if sys.platform == "darwin":
        return round(raw / (1024.0 * 1024.0), 2)
    return round(raw / 1024.0, 2)


@dataclass(frozen=True)
class CoreMLBenchmarkResult:
    model_id: str
    license_spdx: str
    status: str
    message: str
    platform: str
    input_hw: Tuple[int, int]
    iterations: int
    p50_ms: Optional[float] = None
    p95_ms: Optional[float] = None
    mean_ms: Optional[float] = None
    fps: Optional[float] = None
    peak_rss_mb: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_id": self.model_id,
            "license_spdx": self.license_spdx,
            "status": self.status,
            "message": self.message,
            "platform": self.platform,
            "input_hw": [self.input_hw[0], self.input_hw[1]],
            "iterations": self.iterations,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "mean_ms": self.mean_ms,
            "fps": self.fps,
            "peak_rss_mb": self.peak_rss_mb,
        }


def benchmark_coreml_model(
    model_id: str,
    *,
    models_dir: Optional[Path] = None,
    iterations: int = 20,
    warmup: int = 5,
    input_hw: Optional[Tuple[int, int]] = None,
    require_pinned_sha256: bool = True,
) -> CoreMLBenchmarkResult:
    """Benchmark a local CoreML FP16 ``.mlpackage`` on Apple Silicon ANE/GPU.

    Enforces ``model_registry`` license & symlink checks before touching disk.
    Returns a graceful skipped result when ``coremltools`` or the local artifact
    is not installed.
    """
    spec = get_model_spec(model_id)
    eff_hw = input_hw or spec.default_input_hw
    eff_iters = max(1, int(iterations))
    eff_warmup = max(0, int(warmup))
    plat_str = f"{platform.system()} {platform.machine()}"

    artifact_path = resolve_model_cache_path(spec.model_id, models_dir=models_dir)
    if not artifact_path.exists():
        return CoreMLBenchmarkResult(
            model_id=spec.model_id,
            license_spdx=spec.license_spdx,
            status="skipped_missing_artifact",
            message=(
                f"Local CoreML package '{spec.artifact_filename}' not found in model cache "
                "(zero auto-download). Place a verified FP16 .mlpackage in $ORBITSCAN_MODELS_DIR to benchmark."
            ),
            platform=plat_str,
            input_hw=eff_hw,
            iterations=eff_iters,
            peak_rss_mb=_peak_rss_mb(),
        )

    if require_pinned_sha256:
        verify_model_artifact_sha256(artifact_path, spec.sha256, model_id=spec.model_id)

    try:
        import coremltools as ct  # type: ignore[import-not-found]
    except ImportError:
        return CoreMLBenchmarkResult(
            model_id=spec.model_id,
            license_spdx=spec.license_spdx,
            status="skipped_missing_runtime",
            message=(
                "Optional 'coremltools' package is not installed in this Python environment. "
                "Install coremltools locally on macOS to run CoreML FP16 benchmarks."
            ),
            platform=plat_str,
            input_hw=eff_hw,
            iterations=eff_iters,
            peak_rss_mb=_peak_rss_mb(),
        )

    mlmodel = ct.models.MLModel(str(artifact_path), compute_units=ct.ComputeUnit.ALL)
    model_spec = mlmodel.get_spec()
    inputs_desc = model_spec.description.input
    if not inputs_desc:
        return CoreMLBenchmarkResult(
            model_id=spec.model_id,
            license_spdx=spec.license_spdx,
            status="error_no_inputs",
            message=f"CoreML model '{spec.model_id}' declared no inputs.",
            platform=plat_str,
            input_hw=eff_hw,
            iterations=eff_iters,
            peak_rss_mb=_peak_rss_mb(),
        )

    rng = np.random.default_rng(42)
    sample_inputs: Dict[str, Any] = {}
    for inp in inputs_desc:
        arr_type = inp.type.multiArrayType
        shape = [int(d) if int(d) > 0 else 1 for d in arr_type.shape] if arr_type.shape else [1, 3, eff_hw[0], eff_hw[1]]
        sample_inputs[inp.name] = rng.random(shape, dtype=np.float32)

    for _ in range(eff_warmup):
        mlmodel.predict(sample_inputs)

    timings_ms = []
    for _ in range(eff_iters):
        t0 = time.perf_counter()
        mlmodel.predict(sample_inputs)
        timings_ms.append((time.perf_counter() - t0) * 1000.0)

    arr_ms = np.asarray(timings_ms, dtype=np.float64)
    mean_ms = float(np.mean(arr_ms))
    p50_ms = float(np.percentile(arr_ms, 50))
    p95_ms = float(np.percentile(arr_ms, 95))
    fps = round(1000.0 / max(mean_ms, 1e-6), 2)

    return CoreMLBenchmarkResult(
        model_id=spec.model_id,
        license_spdx=spec.license_spdx,
        status="ok",
        message=f"Completed {eff_iters} CoreML FP16 runs on {plat_str}.",
        platform=plat_str,
        input_hw=eff_hw,
        iterations=eff_iters,
        p50_ms=round(p50_ms, 2),
        p95_ms=round(p95_ms, 2),
        mean_ms=round(mean_ms, 2),
        fps=fps,
        peak_rss_mb=_peak_rss_mb(),
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="OrbitScan Project HyperMesh — Apple Silicon CoreML FP16 micro-benchmark harness"
    )
    parser.add_argument(
        "--model",
        required=True,
        help="Registered AGPL-safe model id (xfeat, lightglue, dsine, birefnet-lite)",
    )
    parser.add_argument("--models-dir", type=Path, default=None, help="Optional local model cache root")
    parser.add_argument("--iterations", type=int, default=20, help="Timed inference iterations")
    parser.add_argument("--warmup", type=int, default=5, help="Warmup iterations")
    args = parser.parse_args(argv)

    result = benchmark_coreml_model(
        args.model,
        models_dir=args.models_dir,
        iterations=args.iterations,
        warmup=args.warmup,
    )
    print(json.dumps(result.to_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
