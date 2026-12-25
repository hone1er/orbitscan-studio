# SPDX-License-Identifier: AGPL-3.0-or-later
"""4-LED Directional Photometric Stereo Normal Map & Micro-Relief Solver.

Uses 4 ESP32-controlled directional LEDs (Top, Right, Bottom, Left) around the
AutoRig U-yoke to recover per-pixel 3D surface normals (nx, ny, nz), a glare-free
diffuse albedo image, and an integrable Frankot-Chellappa micro-relief heightfield
capturing embossed text, mold parting lines, and crisp sub-0.1mm chamfers.
"""

from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from backend.vision_pipeline import load_image_rgb_and_exif


def default_led_light_matrix(n_lights: int = 4, ring_angle_deg: float = 38.0) -> np.ndarray:
    """Return (N, 3) unit light direction matrix evenly spaced clockwise from Top in camera tangent frame."""
    if n_lights < 3:
        raise ValueError("Photometric stereo requires at least 3 directional LEDs")
    th = math.radians(ring_angle_deg)
    s, c = math.sin(th), math.cos(th)
    dirs = []
    for k in range(n_lights):
        az = math.pi / 2.0 - (2.0 * math.pi * k) / float(n_lights)
        dirs.append([s * math.cos(az), s * math.sin(az), c])
    return np.asarray(dirs, dtype=np.float32)


def default_4led_light_matrix(ring_angle_deg: float = 38.0) -> np.ndarray:
    """Return 4x3 unit light direction matrix [Top, Right, Bottom, Left] in camera tangent frame."""
    th = math.radians(ring_angle_deg)
    s, c = math.sin(th), math.cos(th)
    return np.array([
        [0.0, s, c],    # LED 0: Top
        [s, 0.0, c],    # LED 1: Right
        [0.0, -s, c],   # LED 2: Bottom
        [-s, 0.0, c],   # LED 3: Left
    ], dtype=np.float64)


# Precomputed 256-entry sRGB->Linear LUT (50x faster than per-pixel np.power!)
_SRGB_U8_X = np.arange(256, dtype=np.float64) / 255.0
_SRGB_TO_LIN_F32 = np.where(
    _SRGB_U8_X <= 0.04045,
    _SRGB_U8_X / 12.92,
    np.power((_SRGB_U8_X + 0.055) / 1.055, 2.4),
).astype(np.float32)


def srgb_to_linear(img_u8: np.ndarray) -> np.ndarray:
    """Convert 8-bit sRGB image to linear light [0..1] via precomputed 256-entry LUT."""
    if img_u8.dtype == np.uint8:
        return _SRGB_TO_LIN_F32[img_u8]
    x = img_u8.astype(np.float32) / np.float32(255.0)
    return np.where(x <= 0.04045, x / 12.92, np.power((x + 0.055) / 1.055, 2.4)).astype(np.float32)


def solve_photometric_stereo(
    images_rgb: List[np.ndarray],
    light_dirs: Optional[np.ndarray] = None,
    ring_angle_deg: float = 38.0,
    max_dim: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, Dict]:
    """Solve per-pixel surface normals, diffuse albedo, and micro-relief heightfield.

    Args:
        images_rgb: List of >= 3 aligned RGB images (default 4: Top, Right, Bottom, Left).
        light_dirs: Optional (N, 3) unit light direction vectors.
        ring_angle_deg: Off-axis angle of the 4-LED ring if light_dirs is None.
        max_dim: Optional maximum width/height cap to bound peak memory usage.

    Returns:
        (normal_map_xyz, albedo_rgb_u8, height_rel, stats)
    """
    n_imgs = len(images_rgb)
    if n_imgs < 3:
        raise ValueError("Photometric stereo requires at least 3 directional LED images")

    L = (
        np.asarray(light_dirs, dtype=np.float32)
        if light_dirs is not None
        else default_led_light_matrix(n_imgs, ring_angle_deg)
    )
    if L.shape[0] != n_imgs or L.ndim != 2 or L.shape[1] != 3:
        raise ValueError(f"Expected ({n_imgs}, 3) light_dirs matching images, got {L.shape}")
    L_norms = np.linalg.norm(L, axis=1, keepdims=True)
    if not np.all(np.isfinite(L_norms)) or np.any(L_norms <= np.float32(1e-8)):
        raise ValueError("light_dirs must contain finite non-zero direction vectors")
    L = L / L_norms

    h, w = images_rgb[0].shape[:2]
    if max_dim is not None and max_dim > 0 and max(h, w) > int(max_dim):
        scale = float(max_dim) / float(max(h, w))
        w = max(1, int(round(w * scale)))
        h = max(1, int(round(h * scale)))

    matched_imgs = [
        im if im.shape[:2] == (h, w) else cv2.resize(im, (w, h), interpolation=cv2.INTER_AREA)
        for im in images_rgb
    ]
    lin_rgb = np.stack([srgb_to_linear(im) for im in matched_imgs], axis=0)  # (N, H, W, 3) float32
    del matched_imgs
    # Luminance for normal solving
    lum = (
        np.float32(0.2126) * lin_rgb[:, :, :, 0]
        + np.float32(0.7152) * lin_rgb[:, :, :, 1]
        + np.float32(0.0722) * lin_rgb[:, :, :, 2]
    )  # (N, H, W) float32

    # Initial vectorized least-squares solution: g = L^+ @ lum
    L_pinv = np.linalg.pinv(L.astype(np.float64)).astype(np.float32)  # (3, N)
    I_flat = lum.reshape(n_imgs, -1)  # (N, P)
    G = L_pinv @ I_flat  # (3, P)

    # 1-pass robust specular/shadow rejection when >= 4 lights:
    # If any single light is severely saturated (>0.96) or in cast shadow (<0.025), drop the worst outlier light!
    if n_imgs >= 4:
        pred = np.clip(L @ G, 0.0, 2.0)
        resid = np.abs(I_flat - pred)
        del pred
        bad_mask = (I_flat > 0.96) | (I_flat < 0.025)
        has_outlier = np.any(bad_mask, axis=0) & (np.sum(~bad_mask, axis=0) >= 3)
        outlier_idx = np.flatnonzero(has_outlier)
        if len(outlier_idx) > 0:
            # Drop the single worst light per outlier pixel and re-solve with remaining lights
            worst_k = np.argmax(resid[:, outlier_idx] + bad_mask[:, outlier_idx].astype(np.float32), axis=0)
            for k in range(n_imgs):
                sub = outlier_idx[worst_k == k]
                if len(sub) == 0:
                    continue
                keep = [j for j in range(n_imgs) if j != k]
                Lk_pinv = np.linalg.pinv(L[keep].astype(np.float64)).astype(np.float32)
                G[:, sub] = Lk_pinv @ I_flat[keep][:, sub]
        del resid, bad_mask, has_outlier, outlier_idx

    rho = np.linalg.norm(G, axis=0)  # Albedo magnitude (P,)
    safe_rho = np.maximum(rho, np.float32(1e-5))
    N = (G / safe_rho).T.reshape(h, w, 3)  # (H, W, 3) float32
    del G, safe_rho, I_flat
    # Enforce outward-facing hemisphere (+Z >= 0.05)
    N[:, :, 2] = np.clip(N[:, :, 2], 0.05, 1.0)
    N /= np.linalg.norm(N, axis=2, keepdims=True)

    # Glare-free diffuse RGB albedo: solve per-channel albedo via median of (I_c / max(L.n, 0.15))
    L_dot_N = np.einsum("ij,hwj->ihw", L, N)  # (N, H, W) float32
    denom = np.maximum(L_dot_N, np.float32(0.15))[:, :, :, None]
    lin_rgb /= denom
    del denom
    albedo_est = np.median(lin_rgb, axis=0)
    del lin_rgb
    albedo_srgb = np.power(np.clip(albedo_est, 0.0, 1.0), np.float32(1.0 / 2.2))
    del albedo_est
    albedo_u8 = np.clip(albedo_srgb * np.float32(255.0), 0, 255).astype(np.uint8)
    del albedo_srgb

    # Mean photometric residual computed BEFORE FFT so lum/L_dot_N/rho are freed before rfft2!
    recon_I = np.clip(L_dot_N * rho.reshape(1, h, w), 0.0, 1.5)
    mean_resid = float(np.mean(np.abs(lum - recon_I)))
    del recon_I, L_dot_N, rho, lum

    # Frankot-Chellappa integrable heightfield reconstruction in real FFT frequency domain!
    height_rel = solve_frankot_chellappa_height(N)

    stats = {
        "lights_used": n_imgs,
        "width": w,
        "height": h,
        "mean_lambertian_residual": round(mean_resid, 4),
        "relief_range_px": round(float(height_rel.max() - height_rel.min()), 2),
    }
    return N, albedo_u8, height_rel, stats


def solve_frankot_chellappa_height(normals_xyz: np.ndarray) -> np.ndarray:
    """Integrate surface gradients (p, q) = (-nx/nz, -ny/nz) into a smooth micro-relief heightmap.

    Uses real-input rfft2/irfft2 in float32/complex64 (~3x less peak RAM than complex128 fft2).
    """
    h, w = normals_xyz.shape[:2]
    nz = np.maximum(normals_xyz[:, :, 2].astype(np.float32, copy=False), np.float32(0.15))
    p = (-normals_xyz[:, :, 0] / nz).astype(np.float32, copy=False)  # dZ/dx
    q = (normals_xyz[:, :, 1] / nz).astype(np.float32, copy=False)   # dZ/dy (image +Y down vs tangent +Y up!)

    # Mirror-pad to eliminate periodic FFT boundary ringing
    p_pad = np.pad(p, ((0, h), (0, w)), mode="reflect")
    H2, W2 = p_pad.shape
    P_f = np.fft.rfft2(p_pad).astype(np.complex64, copy=False)
    del p_pad

    q_pad = np.pad(q, ((0, h), (0, w)), mode="reflect")
    Q_f = np.fft.rfft2(q_pad).astype(np.complex64, copy=False)
    del q_pad

    wx = (np.fft.rfftfreq(W2) * (2.0 * np.pi)).astype(np.float32)  # (W2//2 + 1,)
    wy = (np.fft.fftfreq(H2) * (2.0 * np.pi)).astype(np.float32)   # (H2,)

    denom = wy[:, None] ** 2 + wx[None, :] ** 2
    denom[0, 0] = np.float32(1.0)
    neg_i = np.complex64(-1j)
    Z_f = (neg_i * wx[None, :] * P_f + neg_i * wy[:, None] * Q_f) / denom
    del P_f, Q_f, denom
    Z_f[0, 0] = np.complex64(0.0)

    z_full = np.fft.irfft2(Z_f, s=(H2, W2))
    del Z_f
    return np.ascontiguousarray(z_full[:h, :w], dtype=np.float32)


def normal_map_to_rgb_u8(normals_xyz: np.ndarray) -> np.ndarray:
    """Convert unit normals [-1..1] to standard tangent-space RGB normal map [0..255]."""
    return np.clip((normals_xyz * 0.5 + 0.5) * 255.0, 0, 255).astype(np.uint8)


def process_photometric_stereo_files(
    image_paths: List[Path],
    output_dir: Path,
    stem: str = "ps_shot",
    ring_angle_deg: float = 38.0,
    max_dim: int = 2048,
) -> Dict:
    """Load 4 directional LED photos, export tangent normal map, glare-free albedo, and relief PNG."""
    output_dir.mkdir(parents=True, exist_ok=True)
    cap = int(max_dim) if (max_dim is not None and int(max_dim) > 0) else None
    imgs: List[np.ndarray] = []
    for p in image_paths:
        rgb = load_image_rgb_and_exif(p, max_decode_dim=cap)[0]
        if cap is not None and max(rgb.shape[:2]) > cap:
            h, w = rgb.shape[:2]
            scale = float(cap) / float(max(h, w))
            rgb = cv2.resize(
                rgb,
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        imgs.append(rgb)
    normals, albedo_u8, height_rel, stats = solve_photometric_stereo(imgs, ring_angle_deg=ring_angle_deg, max_dim=cap)
    del imgs

    raw_stem = str(stem or "ps_shot").replace("\\", "/").split("/")[-1]
    safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", raw_stem).strip("._") or "ps_shot"
    albedo_path = output_dir / f"{safe_stem}_albedo.jpg"
    normal_path = output_dir / f"{safe_stem}_normals.png"
    relief_path = output_dir / f"{safe_stem}_relief.png"

    Image.fromarray(albedo_u8).save(albedo_path, quality=96)
    Image.fromarray(normal_map_to_rgb_u8(normals)).save(normal_path)

    h_norm = height_rel - height_rel.min()
    if h_norm.max() > 1e-6:
        h_norm = h_norm / h_norm.max()
    Image.fromarray(np.clip(h_norm * 255.0, 0, 255).astype(np.uint8)).save(relief_path)

    stats["outputs"] = {
        "albedo": str(albedo_path),
        "normals": str(normal_path),
        "relief": str(relief_path),
    }
    return stats
