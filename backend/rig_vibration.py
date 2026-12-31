# SPDX-License-Identifier: AGPL-3.0-or-later
"""Arm Vibration Resonance Analyzer & Input Shaper Calibration Module.

Analyzes 6-axis IMU ring-down bursts (gyroscope deg/s + optional linear accel m/s^2)
recorded from the phone mounted on the AutoRig elevation arm right after motor stops.
Estimates dominant sway frequency `f0` (Hz), damping ratio `zeta`, empirical settle time,
recommended Klipper-style Input Shaper (`zvd` / `ei` / `zv`), and predicted attenuation.

Also provides deterministic synthetic ring-down generation for `mock://simulator` and
unit tests, plus atomic symlink-safe persistence to `SCANS_DIR/_rig_vibration.json`.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

import numpy as np
from scipy.signal import butter, hilbert, sosfiltfilt

SHAPER_TYPES = ("none", "zv", "zvd", "ei")
FREQ_MIN_HZ = 1.0
FREQ_MAX_HZ = 60.0
DAMPING_MIN = 0.01
DAMPING_MAX = 0.35
DEFAULT_DAMPING = 0.05
DEFAULT_STILL_GYRO_DEG_S = 0.25
DEFAULT_STILL_HOLD_MS = 150
VIBRATION_PROFILE_FILENAME = "_rig_vibration.json"
_MAX_PROFILE_BYTES = 128 * 1024
_MAX_GYRO_DEG_S = 2000.0
_MAX_ACCEL_MPS2 = 100.0


def _is_real_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float))


def sanitize_imu_samples(
    raw_samples: Any,
    *,
    max_samples: int = 120,
) -> List[Dict[str, float]]:
    """Validate and bound incoming IMU sample batches from WebSocket clients."""
    if not isinstance(raw_samples, list) or not raw_samples:
        return []
    limit = max(1, min(500, int(max_samples)))
    clean: List[Dict[str, float]] = []
    for item in raw_samples[:limit]:
        if not isinstance(item, dict):
            continue
        t_raw = item.get("t_ms")
        gx_raw, gy_raw, gz_raw = item.get("gx"), item.get("gy"), item.get("gz")
        if not (
            _is_real_num(t_raw)
            and _is_real_num(gx_raw)
            and _is_real_num(gy_raw)
            and _is_real_num(gz_raw)
        ):
            continue
        try:
            t_ms = float(t_raw)
            gx = float(gx_raw)
            gy = float(gy_raw)
            gz = float(gz_raw)
        except OverflowError:
            continue
        if not (
            math.isfinite(t_ms)
            and math.isfinite(gx)
            and math.isfinite(gy)
            and math.isfinite(gz)
        ):
            continue
        entry: Dict[str, float] = {
            "t_ms": round(t_ms, 2),
            "gx": round(max(-_MAX_GYRO_DEG_S, min(_MAX_GYRO_DEG_S, gx)), 4),
            "gy": round(max(-_MAX_GYRO_DEG_S, min(_MAX_GYRO_DEG_S, gy)), 4),
            "gz": round(max(-_MAX_GYRO_DEG_S, min(_MAX_GYRO_DEG_S, gz)), 4),
        }
        ax_r, ay_r, az_r = item.get("ax"), item.get("ay"), item.get("az")
        if _is_real_num(ax_r) and _is_real_num(ay_r) and _is_real_num(az_r):
            ax, ay, az = float(ax_r), float(ay_r), float(az_r)
            if math.isfinite(ax) and math.isfinite(ay) and math.isfinite(az):
                entry["ax"] = round(max(-_MAX_ACCEL_MPS2, min(_MAX_ACCEL_MPS2, ax)), 4)
                entry["ay"] = round(max(-_MAX_ACCEL_MPS2, min(_MAX_ACCEL_MPS2, ay)), 4)
                entry["az"] = round(max(-_MAX_ACCEL_MPS2, min(_MAX_ACCEL_MPS2, az)), 4)
        clean.append(entry)
    return clean


def compute_window_gyro_rms(
    samples: Sequence[Dict[str, Any]],
    *,
    window_ms: float = 150.0,
) -> Optional[float]:
    """Return 3-axis gyroscope RMS (deg/s) over the most recent `window_ms`."""
    if not samples:
        return None
    t_last = float(samples[-1]["t_ms"])
    cutoff = t_last - max(20.0, float(window_ms))
    mags_sq: List[float] = []
    for s in reversed(samples):
        if float(s["t_ms"]) < cutoff:
            break
        gx = float(s["gx"])
        gy = float(s["gy"])
        gz = float(s["gz"])
        mags_sq.append(gx * gx + gy * gy + gz * gz)
    if not mags_sq:
        return None
    return float(math.sqrt(sum(mags_sq) / len(mags_sq)))


def compute_shaper_kernel(
    shaper_type: str,
    freq_hz: float,
    damping: float = DEFAULT_DAMPING,
) -> Tuple[List[float], List[float]]:
    """Return `(amplitudes, delays_s)` matching firmware `input_shaper.cpp` exactly."""
    stype = str(shaper_type or "none").strip().lower()
    if stype in ("none", "off") or not math.isfinite(freq_hz) or freq_hz < FREQ_MIN_HZ:
        return [1.0], [0.0]

    f = max(FREQ_MIN_HZ, min(FREQ_MAX_HZ, float(freq_hz)))
    z = max(DAMPING_MIN, min(DAMPING_MAX, float(damping) if math.isfinite(damping) else DEFAULT_DAMPING))
    s = math.sqrt(1.0 - z * z)
    td = 1.0 / (f * s)
    k = math.exp((-z * math.pi) / s)

    if stype == "zv":
        denom = 1.0 + k
        return [1.0 / denom, k / denom], [0.0, 0.5 * td]
    if stype == "zvd":
        denom = (1.0 + k) ** 2
        return [1.0 / denom, (2.0 * k) / denom, (k * k) / denom], [0.0, 0.5 * td, td]
    if stype == "ei":
        v = 0.05
        z2 = z * z
        z3 = z2 * z
        v2 = v * v
        a1 = 0.24968 + 0.24962 * v + 0.80008 * z + 1.23328 * v * z + 0.49599 * z2 + 3.17316 * v * z2
        a3 = 0.25149 + 0.21474 * v - 0.83249 * z + 1.41498 * v * z + 0.85181 * z2 - 4.90094 * v * z2
        a2 = 1.0 - a1 - a3
        a1, a2, a3 = max(0.0, a1), max(0.0, a2), max(0.0, a3)
        total = a1 + a2 + a3
        if total <= 1e-6:
            return [1.0], [0.0]
        t2_fac = (
            0.49990
            + 0.46159 * v * z
            + 4.26169 * v * z2
            + 1.75601 * v * z3
            + 8.57843 * v2 * z
            - 108.644 * v2 * z2
            + 336.989 * v2 * z3
        )
        t2 = max(0.2, min(0.8, t2_fac)) * td
        return [a1 / total, a2 / total, a3 / total], [0.0, t2, td]
    return [1.0], [0.0]


def simulate_shaper_reduction_pct(
    freq_hz: float,
    damping: float,
    shaper_type: str,
    *,
    shaper_freq_hz: Optional[float] = None,
    shaper_damping: Optional[float] = None,
) -> float:
    """Compute theoretical % residual-vibration attenuation of a shaper on `(freq_hz, damping)`."""
    if str(shaper_type or "none").lower() in ("none", "off") or freq_hz < FREQ_MIN_HZ:
        return 0.0
    sf = float(freq_hz if shaper_freq_hz is None else shaper_freq_hz)
    sd = float(damping if shaper_damping is None else shaper_damping)
    amps, delays = compute_shaper_kernel(shaper_type, sf, sd)
    if len(amps) <= 1:
        return 0.0

    z = max(DAMPING_MIN, min(DAMPING_MAX, float(damping)))
    wn = 2.0 * math.pi * float(freq_hz)
    wd = wn * math.sqrt(1.0 - z * z)
    t_end = delays[-1]

    # Exact impulse-response phasor magnitude after final impulse (classic Singer-Seering V(wn, z))
    c_sum = 0.0
    s_sum = 0.0
    for a, ti in zip(amps, delays, strict=True):
        wt = wd * (t_end - ti)
        decay = math.exp(-z * wn * (t_end - ti))
        c_sum += a * decay * math.cos(wt)
        s_sum += a * decay * math.sin(wt)
    residual_ratio = math.hypot(c_sum, s_sum)
    reduction = (1.0 - min(1.0, max(0.0, residual_ratio))) * 100.0
    return round(reduction, 1)


def generate_synthetic_ringdown_samples(
    *,
    freq_hz: float = 4.1,
    damping: float = 0.05,
    peak_deg_s: float = 6.5,
    duration_s: float = 2.4,
    fs_hz: float = 100.0,
    t_start_ms: float = 0.0,
    shaper_type: str = "none",
    shaper_freq_hz: Optional[float] = None,
    shaper_damping: Optional[float] = None,
    seed: int = 42,
) -> List[Dict[str, float]]:
    """Generate a deterministic damped-sinusoid gyro/accel ring-down for simulator & tests."""
    rng = np.random.default_rng(seed)
    n = max(20, int(round(duration_s * fs_hz)))
    t = np.arange(n, dtype=np.float64) / fs_hz
    wn = 2.0 * math.pi * freq_hz
    wd = wn * math.sqrt(max(1e-4, 1.0 - damping * damping))

    sf = freq_hz if shaper_freq_hz is None else shaper_freq_hz
    sd = damping if shaper_damping is None else shaper_damping
    amps, delays = compute_shaper_kernel(shaper_type, sf, sd)

    # Evaluate post-stop free ring-down: all shaper impulses fire during deceleration before t_stop (t = 0).
    t_end = delays[-1] if delays else 0.0
    resp = np.zeros_like(t)
    for a, d_s in zip(amps, delays, strict=True):
        dt = t + (t_end - d_s)
        mask = dt >= 0.0
        resp[mask] += a * np.exp(-damping * wn * dt[mask]) * np.sin(wd * dt[mask])

    gx = 0.35 * peak_deg_s * resp + rng.normal(0.0, 0.05, size=n)
    gy = 0.85 * peak_deg_s * resp + rng.normal(0.0, 0.05, size=n)
    gz = 0.25 * peak_deg_s * resp + rng.normal(0.0, 0.04, size=n)
    ax = 0.08 * peak_deg_s * resp + rng.normal(0.0, 0.01, size=n)
    ay = 0.14 * peak_deg_s * resp + rng.normal(0.0, 0.01, size=n)
    az = rng.normal(0.0, 0.01, size=n)

    out: List[Dict[str, float]] = []
    for i in range(n):
        out.append({
            "t_ms": round(t_start_ms + t[i] * 1000.0, 2),
            "gx": round(float(gx[i]), 4),
            "gy": round(float(gy[i]), 4),
            "gz": round(float(gz[i]), 4),
            "ax": round(float(ax[i]), 4),
            "ay": round(float(ay[i]), 4),
            "az": round(float(az[i]), 4),
        })
    return out


def _resample_trial(
    samples: Sequence[Dict[str, float]],
    *,
    t_stop_ms: float,
    fs_hz: float = 100.0,
    window_start_ms: float = 20.0,
    window_end_ms: float = 2500.0,
) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Interpolate irregular WebSocket IMU samples onto a uniform 100 Hz grid after `t_stop_ms`."""
    if len(samples) < 12:
        return None
    ts = np.array([float(s["t_ms"]) - t_stop_ms for s in samples], dtype=np.float64)
    order = np.argsort(ts)
    ts = ts[order]
    # Keep strictly increasing timestamps
    keep = np.concatenate([[True], np.diff(ts) > 1e-3])
    ts = ts[keep]
    if len(ts) < 12:
        return None

    t_lo = max(float(ts[0]), window_start_ms)
    t_hi = min(float(ts[-1]), window_end_ms)
    if (t_hi - t_lo) < 600.0:
        return None

    dt_ms = 1000.0 / fs_hz
    t_grid = np.arange(t_lo, t_hi, dt_ms, dtype=np.float64)
    if len(t_grid) < 60:
        return None

    gyro_raw = np.column_stack([
        np.array([float(samples[int(i)]["gx"]) for i in order[keep]], dtype=np.float64),
        np.array([float(samples[int(i)]["gy"]) for i in order[keep]], dtype=np.float64),
        np.array([float(samples[int(i)]["gz"]) for i in order[keep]], dtype=np.float64),
    ])
    gyro = np.column_stack([np.interp(t_grid, ts, gyro_raw[:, c]) for c in range(3)])
    gyro -= np.mean(gyro, axis=0, keepdims=True)

    has_accel = all(("ax" in s and "ay" in s and "az" in s) for s in samples)
    if has_accel:
        acc_raw = np.column_stack([
            np.array([float(samples[int(i)]["ax"]) for i in order[keep]], dtype=np.float64),
            np.array([float(samples[int(i)]["ay"]) for i in order[keep]], dtype=np.float64),
            np.array([float(samples[int(i)]["az"]) for i in order[keep]], dtype=np.float64),
        ])
        accel = np.column_stack([np.interp(t_grid, ts, acc_raw[:, c]) for c in range(3)])
        accel -= np.mean(accel, axis=0, keepdims=True)
    else:
        accel = np.zeros_like(gyro)
    return t_grid, gyro, accel


def _estimate_damping_hilbert(
    t_s: np.ndarray,
    signal_1d: np.ndarray,
    freq_hz: float,
    fs_hz: float,
) -> float:
    """Estimate damping ratio `zeta` from log-envelope slope around `freq_hz`."""
    try:
        nyq = 0.5 * fs_hz
        lo = max(0.5, freq_hz * 0.65) / nyq
        hi = min(0.95, (freq_hz * 1.35) / nyq)
        if lo >= hi or len(signal_1d) < 40:
            return DEFAULT_DAMPING
        sos = butter(3, [lo, hi], btype="bandpass", output="sos")
        bp = sosfiltfilt(sos, signal_1d)
        env = np.abs(hilbert(bp))
    except Exception:
        return DEFAULT_DAMPING

    peak = float(np.max(env))
    if not math.isfinite(peak) or peak <= 1e-6:
        return DEFAULT_DAMPING

    # Trim edge effects and fit between 85% and 12% of peak envelope
    n = len(env)
    start_idx = int(np.argmax(env[: max(1, n // 2)]))
    mask = np.zeros(n, dtype=bool)
    mask[start_idx : max(start_idx + 1, int(0.92 * n))] = True
    mask &= (env >= 0.12 * peak) & (env <= 0.90 * peak)
    if int(np.sum(mask)) < 12:
        return DEFAULT_DAMPING

    t_fit = t_s[mask] - t_s[mask][0]
    if float(t_fit[-1]) < 0.15:
        return DEFAULT_DAMPING
    log_env = np.log(env[mask])
    slope, _intercept = np.polyfit(t_fit, log_env, 1)
    if not math.isfinite(slope) or slope >= -1e-4:
        return DEFAULT_DAMPING

    sigma = -float(slope)
    wn = 2.0 * math.pi * float(freq_hz)
    zeta = sigma / math.sqrt(wn * wn + sigma * sigma)
    return round(float(max(0.015, min(0.25, zeta))), 4)


def _compute_empirical_settle_ms(
    trials_resampled: Sequence[Tuple[np.ndarray, np.ndarray, np.ndarray]],
    baseline_rms: float,
    *,
    fs_hz: float = 100.0,
) -> int:
    """Find worst-case time after stop until 150 ms rolling gyro RMS stays still."""
    thr = max(DEFAULT_STILL_GYRO_DEG_S, 2.5 * max(0.0, baseline_rms))
    win_n = max(5, int(round(0.15 * fs_hz)))
    settle_candidates: List[float] = []
    for t_grid, gyro, _accel in trials_resampled:
        mag_sq = np.sum(gyro * gyro, axis=1)
        kernel = np.ones(win_n, dtype=np.float64) / float(win_n)
        roll_rms = np.sqrt(np.convolve(mag_sq, kernel, mode="valid"))
        t_roll = t_grid[win_n - 1 :]
        quiet = roll_rms < thr
        # First index from which `win_n` consecutive windows remain quiet (or tail stays quiet)
        found_ms: Optional[float] = None
        for i in range(len(quiet)):
            end_i = min(len(quiet), i + win_n)
            if np.all(quiet[i:end_i]):
                found_ms = float(t_roll[i])
                break
        if found_ms is None:
            found_ms = float(t_grid[-1])
        settle_candidates.append(found_ms)
    if not settle_candidates:
        return 1250
    return int(max(150, min(3000, round(max(settle_candidates)))))


def analyze_ringdown_trials(
    trials: Sequence[Dict[str, Any]],
    *,
    baseline_samples: Optional[Sequence[Dict[str, float]]] = None,
    min_freq_hz: float = 1.2,
    max_freq_hz: float = 25.0,
    fs_hz: float = 100.0,
) -> Dict[str, Any]:
    """Analyze one or more stop ring-down trials and recommend an Input Shaper config.

    Each item in `trials` is `{"samples": [...], "t_stop_ms": float}`.
    """
    baseline_rms = 0.05
    if baseline_samples:
        b_rms = compute_window_gyro_rms(baseline_samples, window_ms=1000.0)
        if b_rms is not None and math.isfinite(b_rms):
            baseline_rms = max(0.02, float(b_rms))

    resampled: List[Tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    peak_gyro = 0.0
    for tr in trials:
        samples = tr.get("samples") if isinstance(tr, dict) else None
        t_stop = float(tr.get("t_stop_ms", 0.0)) if isinstance(tr, dict) else 0.0
        if not samples:
            continue
        r = _resample_trial(samples, t_stop_ms=t_stop, fs_hz=fs_hz)
        if r is None:
            continue
        resampled.append(r)
        mags = np.linalg.norm(r[1], axis=1)
        if len(mags):
            peak_gyro = max(peak_gyro, float(np.max(mags)))

    if not resampled:
        raise ValueError("Not enough IMU samples collected during motor stop ring-down.")

    # Use gyroscope if it carries energy; otherwise fall back to linear accelerometer.
    use_accel = peak_gyro < 0.05
    n_fft = 1024  # ~0.098 Hz bin spacing at 100 Hz
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / fs_hz)
    power_accum = np.zeros_like(freqs)
    dom_signals: List[Tuple[np.ndarray, np.ndarray]] = []

    for t_grid, gyro, accel in resampled:
        sig = accel if use_accel else gyro
        win = np.hanning(len(sig))
        w_norm = max(float(np.sum(win)), 1e-9)
        for c in range(3):
            spec = np.fft.rfft(sig[:, c] * win, n=n_fft) / w_norm
            power_accum += np.abs(spec) ** 2
        best_c = int(np.argmax(np.var(sig, axis=0)))
        dom_signals.append((t_grid * 1e-3, sig[:, best_c]))

    power_avg = power_accum / float(len(resampled))
    band_mask = (freqs >= min_freq_hz) & (freqs <= min(max_freq_hz, 0.45 * fs_hz))
    if not np.any(band_mask):
        raise ValueError("Invalid frequency search band for resonance analysis.")

    band_indices = np.where(band_mask)[0]
    local_peak_pos = int(np.argmax(power_avg[band_indices]))
    peak_idx = int(band_indices[local_peak_pos])
    peak_power = float(power_avg[peak_idx])
    med_noise = float(np.median(power_avg[band_indices])) + 1e-12
    snr = float(peak_power / med_noise)

    # Sub-bin parabolic interpolation around peak power bin (log-power is well-behaved for damped peaks)
    freq_hz = float(freqs[peak_idx])
    if 0 < peak_idx < (len(freqs) - 1):
        p_l = math.log(max(float(power_avg[peak_idx - 1]), 1e-18))
        p_c = math.log(max(peak_power, 1e-18))
        p_r = math.log(max(float(power_avg[peak_idx + 1]), 1e-18))
        denom = p_l - 2.0 * p_c + p_r
        if abs(denom) > 1e-9:
            delta = max(-0.5, min(0.5, 0.5 * (p_l - p_r) / denom))
            df = float(freqs[1] - freqs[0])
            freq_hz = float(freqs[peak_idx]) + delta * df
    freq_hz = round(max(FREQ_MIN_HZ, min(FREQ_MAX_HZ, freq_hz)), 2)

    # Estimate damping from median Hilbert log-decrement across trials
    zetas = [_estimate_damping_hilbert(ts, sig1d, freq_hz, fs_hz) for ts, sig1d in dom_signals]
    damping = round(float(np.median(zetas)), 4) if zetas else DEFAULT_DAMPING

    # Check if peak is broad or has a secondary mode within 3 dB -> recommend EI for wider notch
    half_pow = 0.5 * peak_power
    above_half = power_avg[band_indices] >= half_pow
    f_above = freqs[band_indices][above_half]
    bw_hz = float(f_above[-1] - f_above[0]) if len(f_above) >= 2 else 0.0
    bw_ratio = (bw_hz / freq_hz) if freq_hz > 0 else 0.0
    # Secondary separate peak check (> 0.6 Hz away from main peak and >= 50% power)
    secondary_mode = False
    band_p = power_avg[band_indices]
    for j in range(1, len(band_p) - 1):
        idx_j = int(band_indices[j])
        if abs(float(freqs[idx_j]) - freq_hz) < 0.75:
            continue
        if band_p[j] >= half_pow and band_p[j] >= band_p[j - 1] and band_p[j] >= band_p[j + 1]:
            secondary_mode = True
            break

    recommended_shaper = "ei" if (secondary_mode or bw_ratio > 0.25) else "zvd"
    settle_ms = _compute_empirical_settle_ms(resampled, baseline_rms, fs_hz=fs_hz)
    pred_red = simulate_shaper_reduction_pct(freq_hz, damping, recommended_shaper)

    # Compact 0.5..20 Hz dB spectrum (<= 100 points) for offline inline SVG plotting
    spec_mask = (freqs >= 0.5) & (freqs <= 20.0)
    f_spec = freqs[spec_mask]
    p_spec = power_avg[spec_mask]
    if len(f_spec) > 100:
        step = max(1, int(math.ceil(len(f_spec) / 100.0)))
        f_spec = f_spec[::step]
        p_spec = p_spec[::step]
    ref_p = max(float(np.max(p_spec)) if len(p_spec) else 1e-12, 1e-12)
    p_db = [round(max(-40.0, 10.0 * math.log10(max(float(v), 1e-12) / ref_p)), 2) for v in p_spec]

    return {
        "freq_hz": freq_hz,
        "damping": damping,
        "peak_gyro_deg_s": round(peak_gyro, 3),
        "baseline_gyro_deg_s": round(baseline_rms, 3),
        "snr": round(snr, 1),
        "empirical_settle_ms": settle_ms,
        "bandwidth_ratio": round(bw_ratio, 3),
        "secondary_mode_detected": secondary_mode,
        "recommended_shaper": recommended_shaper,
        "predicted_reduction_pct": pred_red,
        "trial_count": len(resampled),
        "used_accel_fallback": use_accel,
        "spectrum": {
            "freqs_hz": [round(float(x), 2) for x in f_spec],
            "power_db": p_db,
        },
    }


def _profile_path(scans_dir: Path) -> Path:
    return Path(scans_dir) / VIBRATION_PROFILE_FILENAME


def load_rig_vibration_profile(scans_dir: Path) -> Optional[Dict[str, Any]]:
    """Safely load `SCANS_DIR/_rig_vibration.json` (refusing symlinks and oversized files)."""
    path = _profile_path(scans_dir)
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > _MAX_PROFILE_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def save_rig_vibration_profile(scans_dir: Path, profile: Dict[str, Any]) -> Path:
    """Atomically persist `SCANS_DIR/_rig_vibration.json` (refusing symlinks)."""
    base = Path(scans_dir)
    base.mkdir(parents=True, exist_ok=True)
    path = _profile_path(base)
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {VIBRATION_PROFILE_FILENAME}")
    tmp = base / f".rig_vibration.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(json.dumps(profile, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return path
