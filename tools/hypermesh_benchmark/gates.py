# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 1 & Wave 2 release verification gates and RackMac reference baselines.

Measured RackMac reference baseline (Apple M1 Pro, 8 cores, 16 GB RAM, macOS 27.2.1, Swift 6.4.4):
  - 96f `full` (`cpu=balanced`, `max_dim=4032`): `201.6 s`, `211.0 s` -> **`206.3 s` median baseline**
  - 114f `full`: `179.1 s`
  - 141f `full`: `256.7 s`
  - 222f `raw` (`max_dim=0`): `492.2 s` (8.2 min)

Dual host peak-RAM budgets (protecting 16 GB RackMac laptop headroom):
  - `<= 16 GB` host RAM (e.g. RackMac): target `<= 4.5 GB` (`4608 MiB`), hard ceiling `<= 5.5 GB` (`5632 MiB`)
  - `>= 24 GB` host RAM:                target `<= 6.5 GB` (`6656 MiB`), hard ceiling `<= 8.0 GB` (`8192 MiB`)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple


RACKMAC_REFERENCE_BASELINE: Dict[str, Any] = {
    "hardware": "Apple M1 Pro, 8 cores, 16 GB RAM, macOS 27.2.1, Swift 6.4.4",
    "reference_profile": "96f_full_balanced_4032",
    "post_capture_to_stl_s": 206.3,
    "offline_batch_s": 206.3,
    "recorded_points_s": {
        "96f_full_run1": 201.6,
        "96f_full_run2": 211.0,
        "96f_full_median": 206.3,
        "114f_full": 179.1,
        "141f_full": 256.7,
        "222f_raw_maxdim0": 492.2,
    },
}

# Dual host RAM budgets (MiB)
RAM_BUDGET_16GB_TARGET_MB = 4.5 * 1024.0   # 4608 MiB
RAM_BUDGET_16GB_HARD_MB = 5.5 * 1024.0     # 5632 MiB
RAM_BUDGET_24GB_TARGET_MB = 6.5 * 1024.0   # 6656 MiB
RAM_BUDGET_24GB_HARD_MB = 8.0 * 1024.0     # 8192 MiB


@dataclass(frozen=True)
class HardwareGateProfile:
    """Named hardware resource & baseline profile for HyperMesh release gates."""

    name: str
    hardware: str
    host_ram_gb: float
    target_rss_mb: float
    hard_rss_mb: float
    baseline_post_capture_s: float
    baseline_offline_batch_s: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "hardware": self.hardware,
            "host_ram_gb": self.host_ram_gb,
            "target_rss_mb": self.target_rss_mb,
            "hard_rss_mb": self.hard_rss_mb,
            "ram_target_mb": self.target_rss_mb,
            "ram_hard_ceiling_mb": self.hard_rss_mb,
            "baseline_post_capture_s": self.baseline_post_capture_s,
            "baseline_offline_batch_s": self.baseline_offline_batch_s,
        }


GATE_PROFILES: Dict[str, HardwareGateProfile] = {
    "rackmac_m1_pro_16gb": HardwareGateProfile(
        name="rackmac_m1_pro_16gb",
        hardware=str(RACKMAC_REFERENCE_BASELINE["hardware"]),
        host_ram_gb=16.0,
        target_rss_mb=4608.0,
        hard_rss_mb=5632.0,
        baseline_post_capture_s=206.3,
        baseline_offline_batch_s=206.3,
    ),
    "m4_pro_24gb": HardwareGateProfile(
        name="m4_pro_24gb",
        hardware="Apple M4 Pro, 24 GB RAM",
        host_ram_gb=24.0,
        target_rss_mb=RAM_BUDGET_24GB_TARGET_MB,
        hard_rss_mb=RAM_BUDGET_24GB_HARD_MB,
        baseline_post_capture_s=206.3,
        baseline_offline_batch_s=206.3,
    ),
}

_GATE_PROFILE_ALIASES: Dict[str, str] = {
    "rackmac": "rackmac_m1_pro_16gb",
    "m1_pro_16gb": "rackmac_m1_pro_16gb",
    "16gb": "rackmac_m1_pro_16gb",
    "m4_pro": "m4_pro_24gb",
    "24gb": "m4_pro_24gb",
}


def resolve_gate_profile(
    profile_name: Optional[str] = None,
    *,
    host_ram_gb: Optional[float] = None,
) -> HardwareGateProfile:
    """Resolve a named hardware gate profile (or auto-select from host RAM if omitted/'auto')."""
    if profile_name is None or not str(profile_name).strip() or str(profile_name).strip().lower() == "auto":
        gb = detect_host_ram_gb() if host_ram_gb is None else float(host_ram_gb)
        return GATE_PROFILES["m4_pro_24gb"] if gb >= 24.0 else GATE_PROFILES["rackmac_m1_pro_16gb"]
    norm = str(profile_name).strip().lower().replace("-", "_")
    canonical = _GATE_PROFILE_ALIASES.get(norm, norm)
    if canonical not in GATE_PROFILES:
        raise ValueError(
            f"Unknown gate profile '{profile_name}'. Expected one of: {', '.join(sorted(GATE_PROFILES))}"
        )
    return GATE_PROFILES[canonical]


def detect_host_ram_gb() -> float:
    """Return physical host memory in GiB (defaults safely to 16.0 if unavailable)."""
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        page_count = os.sysconf("SC_PHYS_PAGES")
        if page_size > 0 and page_count > 0:
            return round((page_size * page_count) / (1024.0**3), 2)
    except (AttributeError, OSError, ValueError):
        pass
    return 16.0


def detect_thermal_state() -> str:
    """Best-effort non-privileged host thermal state (`nominal`|`fair`|`serious`|`critical`|`unknown`)."""
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["sysctl", "-n", "machdep.xcpm.cpu_thermal_level"],
                capture_output=True,
                text=True,
                timeout=1.5,
                shell=False,
                check=False,
            )
            if proc.returncode == 0:
                raw = proc.stdout.strip()
                if raw.isdigit():
                    lvl = int(raw)
                    if lvl == 0:
                        return "nominal"
                    if lvl < 50:
                        return "fair"
                    if lvl < 80:
                        return "serious"
                    return "critical"
        except Exception:
            pass
    return "unknown"


def collect_host_resource_headroom(
    *,
    host_ram_gb: Optional[float] = None,
    thermal_state: Optional[str] = None,
) -> Dict[str, Any]:
    """Capture host RAM tier, CPU load average headroom, and thermal state for benchmark reports."""
    ram_gb = detect_host_ram_gb() if host_ram_gb is None else float(host_ram_gb)
    cpu_count = max(1, int(os.cpu_count() or 1))
    load_1m: Optional[float] = None
    load_5m: Optional[float] = None
    load_15m: Optional[float] = None
    headroom_pct: Optional[float] = None
    try:
        l1, l5, l15 = os.getloadavg()
        load_1m, load_5m, load_15m = round(float(l1), 2), round(float(l5), 2), round(float(l15), 2)
        headroom_pct = round(max(0.0, (1.0 - float(l1) / float(cpu_count)) * 100.0), 1)
    except (AttributeError, OSError):
        pass
    therm = str(thermal_state).strip().lower() if thermal_state else detect_thermal_state()
    target_mb, hard_mb = ram_budget_for_host_mb(ram_gb)
    return {
        "host_ram_gb": round(ram_gb, 2),
        "ram_target_mb": target_mb,
        "ram_hard_ceiling_mb": hard_mb,
        "cpu_count": cpu_count,
        "load_avg_1m": load_1m,
        "load_avg_5m": load_5m,
        "load_avg_15m": load_15m,
        "cpu_load_headroom_pct": headroom_pct,
        "thermal_state": therm,
    }


def ram_budget_for_host_mb(host_ram_gb: Optional[float] = None) -> Tuple[float, float]:
    """Return `(target_ram_mb, hard_ceiling_ram_mb)` for the given host RAM tier."""
    gb = detect_host_ram_gb() if host_ram_gb is None else float(host_ram_gb)
    if gb >= 24.0:
        return RAM_BUDGET_24GB_TARGET_MB, RAM_BUDGET_24GB_HARD_MB
    return RAM_BUDGET_16GB_TARGET_MB, RAM_BUDGET_16GB_HARD_MB


@dataclass(frozen=True)
class GateThresholds:
    wave: str
    min_post_capture_speedup_x: float
    max_streaming_post_capture_s: Optional[float]
    min_offline_batch_speedup_x: Optional[float]
    max_median_mm: float
    max_p95_mm: float
    max_abs_signed_bias_mm: float
    max_scale_drift_pct: float
    max_bbox_axis_err_mm: float
    max_hole_diameter_err_mm: float
    max_sharp_edge_p95_mm: float
    max_normal_angle_p95_deg: float = 18.0
    max_local_dimple_rms_mm: float = 0.08
    min_micro_feature_retention_pct: float = 85.0
    max_strict_scale_err_pct: float = 0.50
    hard_max_scale_drift_pct: float = 1.0
    max_regression_pct: float = 10.0


WAVE1_THRESHOLDS = GateThresholds(
    wave="wave1",
    min_post_capture_speedup_x=3.0,
    max_streaming_post_capture_s=None,
    min_offline_batch_speedup_x=None,
    max_median_mm=0.30,
    max_p95_mm=0.80,
    max_abs_signed_bias_mm=0.12,
    max_scale_drift_pct=0.50,
    max_bbox_axis_err_mm=0.50,
    max_hole_diameter_err_mm=0.40,
    max_sharp_edge_p95_mm=0.60,
    max_normal_angle_p95_deg=18.0,
    max_local_dimple_rms_mm=0.08,
    min_micro_feature_retention_pct=85.0,
    max_strict_scale_err_pct=0.50,
)

WAVE2_THRESHOLDS = GateThresholds(
    wave="wave2",
    min_post_capture_speedup_x=20.0,
    max_streaming_post_capture_s=4.5,
    min_offline_batch_speedup_x=10.0,
    max_median_mm=0.15,
    max_p95_mm=0.40,
    max_abs_signed_bias_mm=0.05,
    max_scale_drift_pct=0.20,
    max_bbox_axis_err_mm=0.25,
    max_hole_diameter_err_mm=0.20,
    max_sharp_edge_p95_mm=0.30,
    max_normal_angle_p95_deg=12.0,
    max_local_dimple_rms_mm=0.05,
    min_micro_feature_retention_pct=92.0,
    max_strict_scale_err_pct=0.50,
)

GATE_PRESETS: Dict[str, GateThresholds] = {
    "wave1": WAVE1_THRESHOLDS,
    "wave2": WAVE2_THRESHOLDS,
}


@dataclass(frozen=True)
class GateVerdict:
    passed: bool
    wave: str
    hard_failures: List[str] = field(default_factory=list)
    gate_failures: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    metrics_summary: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "wave": self.wave,
            "hard_failures": list(self.hard_failures),
            "gate_failures": list(self.gate_failures),
            "warnings": list(self.warnings),
            "metrics_summary": dict(self.metrics_summary),
        }


def evaluate_release_gate(
    eval_report: Dict[str, Any],
    *,
    wave: str = "wave1",
    post_capture_to_stl_s: Optional[float] = None,
    offline_batch_s: Optional[float] = None,
    streaming_mode: bool = False,
    peak_rss_mb: Optional[float] = None,
    host_ram_gb: Optional[float] = None,
    thermal_state: Optional[str] = None,
    baseline: Optional[Dict[str, Any]] = None,
    prior_report: Optional[Dict[str, Any]] = None,
    profile: Optional[str] = None,
) -> GateVerdict:
    """Evaluate an evaluation report + speed/RAM telemetry against Wave 1 or Wave 2 release gates."""
    key = str(wave or "wave1").strip().lower()
    if key not in GATE_PRESETS:
        raise ValueError(f"Unknown wave '{wave}'. Expected one of: {', '.join(sorted(GATE_PRESETS))}")
    thresh = GATE_PRESETS[key]
    resolved_profile = resolve_gate_profile(profile, host_ram_gb=host_ram_gb) if profile is not None else None
    if baseline is not None:
        ref_base = baseline
    elif resolved_profile is not None:
        ref_base = {
            **RACKMAC_REFERENCE_BASELINE,
            "hardware": resolved_profile.hardware,
            "post_capture_to_stl_s": resolved_profile.baseline_post_capture_s,
            "offline_batch_s": resolved_profile.baseline_offline_batch_s,
        }
    else:
        ref_base = RACKMAC_REFERENCE_BASELINE

    hard_failures: List[str] = []
    gate_failures: List[str] = []
    warnings: List[str] = []

    surf = eval_report.get("surface") or {}
    bbox = eval_report.get("bbox") or {}
    holes = eval_report.get("holes") or {}
    edges = eval_report.get("sharp_edges") or {}
    topo = eval_report.get("topology") or {}
    expected_genus = eval_report.get("expected_genus")

    # --- 1. Hard Blockers (Always Fail Regardless of Wave) ---
    if not topo.get("watertight", False):
        hard_failures.append("Mesh is not watertight.")
    if not topo.get("winding_consistent", False):
        hard_failures.append("Mesh winding is not consistent.")
    if int(topo.get("non_manifold_edges") or 0) > 0:
        hard_failures.append(f"Mesh has {topo['non_manifold_edges']} non-manifold edge(s).")
    if int(topo.get("component_count") or 0) != 1:
        hard_failures.append(f"Expected 1 connected component, got {topo.get('component_count')}.")
    if expected_genus is not None and topo.get("euler_genus") != expected_genus:
        hard_failures.append(
            f"Euler genus mismatch: expected {expected_genus}, got {topo.get('euler_genus')} (possible plugged hole or tear)."
        )

    scale_drift = float(surf.get("scale_drift_pct", 0.0))
    if scale_drift > thresh.hard_max_scale_drift_pct:
        hard_failures.append(
            f"Scale drift {scale_drift:.3f}% exceeds hard ceiling {thresh.hard_max_scale_drift_pct:.2f}%."
        )

    # Dual host peak-RAM budget & thermal/CPU headroom telemetry
    effective_host_ram_gb = (
        host_ram_gb
        if host_ram_gb is not None
        else (resolved_profile.host_ram_gb if resolved_profile is not None else None)
    )
    host_headroom = collect_host_resource_headroom(host_ram_gb=effective_host_ram_gb, thermal_state=thermal_state)
    target_ram_mb = (
        float(resolved_profile.target_rss_mb)
        if resolved_profile is not None
        else float(host_headroom["ram_target_mb"])
    )
    hard_ram_mb = (
        float(resolved_profile.hard_rss_mb)
        if resolved_profile is not None
        else float(host_headroom["ram_hard_ceiling_mb"])
    )
    if peak_rss_mb is not None:
        rss = float(peak_rss_mb)
        if rss > hard_ram_mb:
            hard_failures.append(
                f"Peak RSS {rss:.1f} MiB exceeds hard host RAM ceiling {hard_ram_mb:.1f} MiB."
            )
        elif rss > target_ram_mb:
            warnings.append(
                f"Peak RSS {rss:.1f} MiB exceeds target budget {target_ram_mb:.1f} MiB (within hard ceiling {hard_ram_mb:.1f} MiB)."
            )
    if host_headroom["thermal_state"] in ("serious", "critical"):
        warnings.append(
            f"Host thermal state is '{host_headroom['thermal_state']}' (timings may reflect thermal throttling)."
        )

    # --- 2. Speed Gates (Post-Capture Speedup + Offline Batch Speedup) ---
    base_post_s = float(ref_base.get("post_capture_to_stl_s") or RACKMAC_REFERENCE_BASELINE["post_capture_to_stl_s"])
    base_offline_s = float(ref_base.get("offline_batch_s") or base_post_s)
    post_speedup_x: Optional[float] = None
    offline_speedup_x: Optional[float] = None

    if post_capture_to_stl_s is not None:
        if post_capture_to_stl_s <= 0.0:
            hard_failures.append("post_capture_to_stl_s must be positive.")
        else:
            post_speedup_x = round(base_post_s / float(post_capture_to_stl_s), 2)
            streaming_ok = (
                streaming_mode
                and thresh.max_streaming_post_capture_s is not None
                and float(post_capture_to_stl_s) <= thresh.max_streaming_post_capture_s
            )
            if post_speedup_x < thresh.min_post_capture_speedup_x and not streaming_ok:
                stream_note = (
                    f" (or <= {thresh.max_streaming_post_capture_s:.1f} s in streaming mode)"
                    if thresh.max_streaming_post_capture_s is not None
                    else ""
                )
                gate_failures.append(
                    f"Post-capture speedup {post_speedup_x:.2f}x ({post_capture_to_stl_s:.2f} s vs {base_post_s:.1f} s baseline) "
                    f"is below {thresh.wave} gate >= {thresh.min_post_capture_speedup_x:.1f}x{stream_note}."
                )

    if offline_batch_s is not None:
        if offline_batch_s <= 0.0:
            hard_failures.append("offline_batch_s must be positive.")
        else:
            offline_speedup_x = round(base_offline_s / float(offline_batch_s), 2)
            if (
                thresh.min_offline_batch_speedup_x is not None
                and offline_speedup_x < thresh.min_offline_batch_speedup_x
            ):
                gate_failures.append(
                    f"Offline batch speedup {offline_speedup_x:.2f}x ({offline_batch_s:.2f} s vs {base_offline_s:.1f} s baseline) "
                    f"is below {thresh.wave} gate >= {thresh.min_offline_batch_speedup_x:.1f}x."
                )

    # --- 3. Surface, Feature & Sharp-Edge Accuracy Gates ---
    med_mm = float(surf.get("median_mm", 0.0))
    p95_mm = float(surf.get("p95_mm", 0.0))
    bias_mm = float(surf.get("signed_mean_bias_mm", 0.0))
    if med_mm > thresh.max_median_mm:
        gate_failures.append(f"Median error {med_mm:.4f} mm > {thresh.wave} limit {thresh.max_median_mm:.2f} mm.")
    if p95_mm > thresh.max_p95_mm:
        gate_failures.append(f"P95 error {p95_mm:.4f} mm > {thresh.wave} limit {thresh.max_p95_mm:.2f} mm.")
    if abs(bias_mm) > thresh.max_abs_signed_bias_mm:
        gate_failures.append(
            f"|signed_mean_bias_mm| = {abs(bias_mm):.4f} mm (bias={bias_mm:+.4f}) > {thresh.wave} limit {thresh.max_abs_signed_bias_mm:.2f} mm."
        )
    if scale_drift > thresh.max_scale_drift_pct:
        gate_failures.append(
            f"Scale drift {scale_drift:.3f}% > {thresh.wave} limit {thresh.max_scale_drift_pct:.2f}%."
        )

    bbox_max_err = float(bbox.get("bbox_max_axis_err_mm", 0.0))
    if bbox_max_err > thresh.max_bbox_axis_err_mm:
        gate_failures.append(
            f"BBox max axis error {bbox_max_err:.4f} mm > {thresh.wave} limit {thresh.max_bbox_axis_err_mm:.2f} mm."
        )

    holes_expected = int(holes.get("holes_expected") or 0)
    holes_detected = int(holes.get("holes_detected") or 0)
    max_hole_err = holes.get("max_hole_diameter_err_mm")
    if holes_expected > 0:
        if holes_detected < holes_expected:
            gate_failures.append(f"Detected only {holes_detected}/{holes_expected} expected through-holes.")
        elif max_hole_err is not None and float(max_hole_err) > thresh.max_hole_diameter_err_mm:
            gate_failures.append(
                f"Max through-hole diameter error {float(max_hole_err):.4f} mm > {thresh.wave} limit {thresh.max_hole_diameter_err_mm:.2f} mm."
            )

    sharp_p95 = edges.get("sharp_edge_p95_mm")
    if sharp_p95 is not None and float(sharp_p95) > thresh.max_sharp_edge_p95_mm:
        gate_failures.append(
            f"Sharp-edge P95 error {float(sharp_p95):.4f} mm > {thresh.wave} limit {thresh.max_sharp_edge_p95_mm:.2f} mm."
        )

    # --- 3b. Wave 3 Anti-Dimple & CAD-Fidelity Gates (when metrics present) ---
    fidelity = eval_report.get("fidelity") or {}
    norm_p95 = fidelity.get("normal_angle_p95_deg", surf.get("normal_angle_p95_deg"))
    dimple_rms = fidelity.get("local_dimple_rms_mm", surf.get("local_dimple_rms_mm"))
    micro_ret = fidelity.get("micro_feature_retention_pct", surf.get("micro_feature_retention_pct"))
    strict_scale = fidelity.get("strict_scale_err_pct", surf.get("strict_scale_err_pct"))

    if norm_p95 is not None and float(norm_p95) > thresh.max_normal_angle_p95_deg:
        gate_failures.append(
            f"normal_angle_p95_deg {float(norm_p95):.2f} deg > {thresh.wave} limit {thresh.max_normal_angle_p95_deg:.1f} deg."
        )
    if dimple_rms is not None and float(dimple_rms) > thresh.max_local_dimple_rms_mm:
        gate_failures.append(
            f"local_dimple_rms_mm {float(dimple_rms):.4f} mm > {thresh.wave} limit {thresh.max_local_dimple_rms_mm:.3f} mm."
        )
    if micro_ret is not None and float(micro_ret) < thresh.min_micro_feature_retention_pct:
        gate_failures.append(
            f"micro_feature_retention_pct {float(micro_ret):.2f}% < {thresh.wave} limit {thresh.min_micro_feature_retention_pct:.1f}%."
        )
    if strict_scale is not None and float(strict_scale) > thresh.max_strict_scale_err_pct:
        gate_failures.append(
            f"strict_scale_err_pct {float(strict_scale):.3f}% > {thresh.wave} calibrated limit {thresh.max_strict_scale_err_pct:.2f}%."
        )

    # --- 4. >10% Regression Blocker vs Prior Tagged Report ---
    if prior_report is not None:
        max_reg = 1.0 + (thresh.max_regression_pct / 100.0)
        prior_post = prior_report.get("post_capture_to_stl_s")
        if prior_post is not None and post_capture_to_stl_s is not None and float(prior_post) > 0.0:
            if float(post_capture_to_stl_s) > float(prior_post) * max_reg:
                hard_failures.append(
                    f"Speed regression > {thresh.max_regression_pct:.0f}%: {post_capture_to_stl_s:.2f} s vs prior {float(prior_post):.2f} s."
                )
        prior_med = (prior_report.get("surface") or {}).get("median_mm")
        if prior_med is not None and float(prior_med) >= 0.02:
            if med_mm > float(prior_med) * max_reg:
                hard_failures.append(
                    f"Median accuracy regression > {thresh.max_regression_pct:.0f}%: {med_mm:.4f} mm vs prior {float(prior_med):.4f} mm."
                )

    passed = len(hard_failures) == 0 and len(gate_failures) == 0
    return GateVerdict(
        passed=passed,
        wave=thresh.wave,
        hard_failures=hard_failures,
        gate_failures=gate_failures,
        warnings=warnings,
        metrics_summary={
            "median_mm": med_mm,
            "p95_mm": p95_mm,
            "signed_mean_bias_mm": bias_mm,
            "scale_drift_pct": scale_drift,
            "bbox_max_axis_err_mm": bbox_max_err,
            "max_hole_diameter_err_mm": max_hole_err,
            "sharp_edge_p95_mm": sharp_p95,
            "normal_angle_p95_deg": norm_p95,
            "local_dimple_rms_mm": dimple_rms,
            "micro_feature_retention_pct": micro_ret,
            "strict_scale_err_pct": strict_scale,
            "euler_genus": topo.get("euler_genus"),
            "watertight": topo.get("watertight"),
            "post_capture_to_stl_s": post_capture_to_stl_s,
            "post_capture_speedup_x": post_speedup_x,
            "offline_batch_s": offline_batch_s,
            "offline_batch_speedup_x": offline_speedup_x,
            "peak_rss_mb": peak_rss_mb,
            "host_ram_gb": host_headroom["host_ram_gb"],
            "ram_target_mb": target_ram_mb,
            "ram_hard_ceiling_mb": hard_ram_mb,
            "thermal_state": host_headroom["thermal_state"],
            "cpu_count": host_headroom["cpu_count"],
            "load_avg_1m": host_headroom["load_avg_1m"],
            "cpu_load_headroom_pct": host_headroom["cpu_load_headroom_pct"],
            "reference_baseline_s": base_post_s,
            "gate_profile": resolved_profile.name if resolved_profile is not None else None,
        },
    )
