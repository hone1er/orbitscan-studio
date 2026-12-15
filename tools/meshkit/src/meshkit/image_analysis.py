# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic image analysis utilities for 3D scan-to-print reverse engineering.

Designed for workflows where users upload phone photos of vintage plastic parts,
tape-measure reference shots, or red-circled markup screenshots alongside a 3D scan:
- `photo_contact_sheet`: packs many high-res photos into 1 token-efficient labeled sheet + EXIF summary
- `photo_measure`: pixel-to-mm ruler calibration and annotated dimension/angle extraction
- `photo_extract_profile`: background-segmented 2D silhouette & top/bottom profile extraction
- `photo_detect_markups`: detects user-drawn red/yellow/cyan callout circles/lines and writes zoomed crops
- `photo_compare_render`: pairs reference photos side-by-side with matching-angle model renders
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from PIL import ExifTags, Image, ImageDraw, ImageOps
from scipy import ndimage

from meshkit.io_utils import to_json_safe


def _import_plt():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    return plt

_EXIF_NAME_MAP = {tag_id: name for tag_id, name in ExifTags.TAGS.items()}


def _load_rgb_image(path: str | Path, auto_orient: bool = True) -> tuple[Image.Image, dict[str, Any]]:
    """Load an image as RGB, applying EXIF transpose when requested, and extract useful EXIF tags."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Image file not found: {p}")
    with Image.open(p) as raw:
        exif_info: dict[str, Any] = {}
        try:
            raw_exif = raw.getexif()
            if raw_exif:
                for tag_id in (271, 272, 274, 37386, 41989):  # Make, Model, Orientation, FocalLength, 35mmFocal
                    if tag_id in raw_exif:
                        val = raw_exif[tag_id]
                        name = _EXIF_NAME_MAP.get(tag_id, str(tag_id))
                        if hasattr(val, "numerator") and hasattr(val, "denominator"):
                            exif_info[name] = round(float(val.numerator) / float(val.denominator), 3) if val.denominator else None
                        else:
                            exif_info[name] = val if isinstance(val, (int, float, str)) else str(val)
        except Exception:
            pass
        img = ImageOps.exif_transpose(raw) if auto_orient else raw.copy()
        rgb = img.convert("RGB")
    return rgb, exif_info


def _fit_tile(img: Image.Image, tile_w: int, tile_h: int, bg: tuple[int, int, int] = (242, 242, 244)) -> Image.Image:
    """Letterbox-resize an image into (tile_w, tile_h) without distorting aspect ratio."""
    canvas = Image.new("RGB", (tile_w, tile_h), bg)
    w, h = img.size
    if w <= 0 or h <= 0:
        return canvas
    scale = min(tile_w / w, tile_h / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas.paste(resized, ((tile_w - nw) // 2, (tile_h - nh) // 2))
    return canvas


def _draw_banner(draw: ImageDraw.ImageDraw, x: int, y: int, width: int, text: str, height: int = 24) -> None:
    draw.rectangle([x, y, x + width, y + height], fill=(22, 24, 28))
    draw.text((x + 8, y + 5), text[:90], fill=(248, 248, 250))


# ---------------------------------------------------------------------------
# 1. Token-efficient photo contact sheet + EXIF metadata
# ---------------------------------------------------------------------------


def photo_contact_sheet(
    image_paths: Sequence[str | Path],
    out_png: str | Path,
    max_tile_px: int = 640,
    cols: int = 3,
    auto_orient: bool = True,
    labels: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Pack multiple reference photos into one EXIF-oriented, labeled contact sheet PNG.

    Dramatically lowers vision token usage compared to inspecting many full-resolution photos
    individually, while surfacing camera focal-length / resolution metadata.
    """
    paths = [Path(p) for p in image_paths]
    if not paths:
        raise ValueError("image_paths must contain at least one image path.")
    if labels is not None and len(labels) != len(paths):
        raise ValueError("labels must match image_paths one-to-one.")

    n = len(paths)
    n_cols = max(1, min(int(cols), n))
    n_rows = int(math.ceil(n / n_cols))
    tile_w = max(160, int(max_tile_px))
    tile_h = max(120, int(round(tile_w * 0.75)))
    banner_h = 26
    pad = 8

    sheet_w = n_cols * tile_w + (n_cols + 1) * pad
    sheet_h = n_rows * (tile_h + banner_h) + (n_rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)

    items_meta: list[dict[str, Any]] = []
    for idx, p in enumerate(paths):
        rgb, exif = _load_rgb_image(p, auto_orient=auto_orient)
        orig_w, orig_h = rgb.size
        tile = _fit_tile(rgb, tile_w, tile_h)
        r, c = divmod(idx, n_cols)
        x0 = pad + c * (tile_w + pad)
        y0 = pad + r * (tile_h + banner_h + pad)
        lbl = labels[idx] if labels is not None else p.name
        _draw_banner(draw, x0, y0, tile_w, f"[{idx + 1}] {lbl} ({orig_w}x{orig_h})", height=banner_h)
        sheet.paste(tile, (x0, y0 + banner_h))
        items_meta.append(
            {
                "index": idx + 1,
                "label": lbl,
                "path": str(p),
                "width_px": orig_w,
                "height_px": orig_h,
                "aspect": round(orig_w / orig_h, 3) if orig_h else None,
                "exif": exif,
            }
        )

    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, optimize=True)
    return to_json_safe(
        {
            "out_png": str(out_path),
            "sheet_size_px": [sheet_w, sheet_h],
            "grid": [n_rows, n_cols],
            "photo_count": n,
            "photos": items_meta,
        }
    )


# ---------------------------------------------------------------------------
# 2. Calibrated pixel-to-mm photo measurement
# ---------------------------------------------------------------------------


def photo_measure(
    image_path: str | Path,
    ref_p1: Sequence[float],
    ref_p2: Sequence[float],
    ref_mm: float,
    segments: Mapping[str, Sequence[float]] | None = None,
    angle_pairs: Sequence[tuple[str, str]] | None = None,
    out_png: str | Path | None = None,
    auto_orient: bool = True,
) -> dict[str, Any]:
    """Calibrate pixel scale from a known-length reference segment and measure target features in mm.

    `segments`: mapping `name -> [x1, y1, x2, y2]` in pixel coordinates (origin top-left).
    `angle_pairs`: optional list of `(seg_name_a, seg_name_b)` pairs to report acute/interior angle (deg).
    """
    if float(ref_mm) <= 0:
        raise ValueError("ref_mm must be positive.")
    rgb, _ = _load_rgb_image(image_path, auto_orient=auto_orient)
    w, h = rgb.size

    p1 = np.asarray(ref_p1, dtype=np.float64)
    p2 = np.asarray(ref_p2, dtype=np.float64)
    ref_px = float(np.linalg.norm(p2 - p1))
    if ref_px < 1e-6:
        raise ValueError("Reference points ref_p1 and ref_p2 are identical.")
    mm_per_px = float(ref_mm) / ref_px
    ref_angle = float(math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0])))

    measured: dict[str, dict[str, Any]] = {}
    seg_vecs: dict[str, np.ndarray] = {"__ref__": p2 - p1}
    if segments:
        for name, coords in segments.items():
            if len(coords) != 4:
                raise ValueError(f"Segment '{name}' must have 4 numbers [x1, y1, x2, y2], got {coords}")
            a = np.array([coords[0], coords[1]], dtype=np.float64)
            b = np.array([coords[2], coords[3]], dtype=np.float64)
            vec = b - a
            px_len = float(np.linalg.norm(vec))
            mm_len = px_len * mm_per_px
            ang = float(math.degrees(math.atan2(vec[1], vec[0])))
            # ±1 px endpoint picking uncertainty
            uncert_mm = math.sqrt(2.0) * mm_per_px
            measured[name] = {
                "p1": [round(float(a[0]), 2), round(float(a[1]), 2)],
                "p2": [round(float(b[0]), 2), round(float(b[1]), 2)],
                "length_px": round(px_len, 2),
                "length_mm": round(mm_len, 3),
                "pick_uncertainty_mm": round(uncert_mm, 3),
                "angle_deg": round(ang, 2),
                "angle_vs_ref_deg": round(((ang - ref_angle + 180.0) % 360.0) - 180.0, 2),
            }
            seg_vecs[name] = vec

    angles_out: list[dict[str, Any]] = []
    if angle_pairs:
        for na, nb in angle_pairs:
            if na not in seg_vecs or nb not in seg_vecs:
                raise KeyError(f"Angle pair ({na!r}, {nb!r}) references unknown segment.")
            va, vb = seg_vecs[na], seg_vecs[nb]
            la, lb = float(np.linalg.norm(va)), float(np.linalg.norm(vb))
            if la < 1e-9 or lb < 1e-9:
                ang_deg = 0.0
            else:
                cos_v = float(np.clip(np.dot(va, vb) / (la * lb), -1.0, 1.0))
                ang_deg = float(math.degrees(math.acos(cos_v)))
            angles_out.append({"a": na, "b": nb, "angle_deg": round(ang_deg, 2), "acute_deg": round(min(ang_deg, 180.0 - ang_deg), 2)})

    out_path_str = None
    if out_png is not None:
        plt = _import_plt()
        out_path = Path(out_png)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig, ax = plt.subplots(figsize=(max(6.0, min(12.0, w / 120.0)), max(4.5, min(9.0, h / 120.0))), dpi=130)
        ax.imshow(rgb)
        ax.plot([p1[0], p2[0]], [p1[1], p2[1]], color="#00d4ff", lw=2.5, marker="o", markersize=5, label=f"Ref = {ref_mm:g} mm")
        mid_r = 0.5 * (p1 + p2)
        ax.text(mid_r[0], mid_r[1] - 8, f"REF {ref_mm:g} mm", color="#00d4ff", fontsize=9, fontweight="bold", bbox=dict(facecolor="black", alpha=0.65, pad=2))
        palette = ["#ffd60a", "#ff595e", "#8ac926", "#ff924c", "#c77dff"]
        for i, (name, info) in enumerate(measured.items()):
            col = palette[i % len(palette)]
            ax.plot([info["p1"][0], info["p2"][0]], [info["p1"][1], info["p2"][1]], color=col, lw=2.2, marker="o", markersize=4)
            mx = 0.5 * (info["p1"][0] + info["p2"][0])
            my = 0.5 * (info["p1"][1] + info["p2"][1])
            ax.text(mx, my - 8, f"{name}: {info['length_mm']:.1f} mm", color=col, fontsize=8.5, fontweight="bold", bbox=dict(facecolor="black", alpha=0.65, pad=2))
        ax.set_title(f"{Path(image_path).name} | scale = {mm_per_px:.4f} mm/px ({ref_px:.1f} px = {ref_mm:g} mm)")
        ax.set_xlim(0, w)
        ax.set_ylim(h, 0)
        plt.tight_layout()
        plt.savefig(out_path, dpi=130)
        plt.close(fig)
        out_path_str = str(out_path)

    return to_json_safe(
        {
            "image_path": str(Path(image_path)),
            "image_size_px": [w, h],
            "ref_length_px": round(ref_px, 2),
            "ref_length_mm": float(ref_mm),
            "mm_per_px": round(mm_per_px, 6),
            "px_per_mm": round(1.0 / mm_per_px, 4),
            "segments": measured,
            "angles": angles_out,
            "out_png": out_path_str,
        }
    )


# ---------------------------------------------------------------------------
# 3. 2D silhouette & top/bottom profile extraction
# ---------------------------------------------------------------------------


def photo_extract_profile(
    image_path: str | Path,
    out_png: str | Path | None = None,
    out_json: str | Path | None = None,
    ref_mm_per_px: float | None = None,
    bg_border_frac: float = 0.05,
    smooth_sigma: float = 1.5,
    n_profile_bins: int = 80,
    auto_orient: bool = True,
) -> dict[str, Any]:
    """Segment a part from a contrasting background and extract its 2D silhouette & profile curves.

    Useful for checking side-profile beak angles, scoop curves, and aspect ratios of vintage plastic parts
    against CAD cross-sections.
    """
    from skimage import filters, measure, morphology

    rgb, _ = _load_rgb_image(image_path, auto_orient=auto_orient)
    orig_w, orig_h = rgb.size

    # Downsample very large photos for fast deterministic segmentation, preserving coordinate mapping
    max_side = 1000
    scale_work = min(1.0, max_side / max(orig_w, orig_h))
    work_w = max(16, int(round(orig_w * scale_work)))
    work_h = max(16, int(round(orig_h * scale_work)))
    work_rgb = rgb.resize((work_w, work_h), Image.Resampling.LANCZOS) if scale_work < 1.0 else rgb
    arr = np.asarray(work_rgb, dtype=np.float32)

    if smooth_sigma > 0:
        arr_s = np.stack([ndimage.gaussian_filter(arr[:, :, c], sigma=smooth_sigma) for c in range(3)], axis=-1)
    else:
        arr_s = arr

    bw = max(2, int(round(min(work_w, work_h) * float(bg_border_frac))))
    border_px = np.concatenate(
        [
            arr_s[:bw, :, :].reshape(-1, 3),
            arr_s[-bw:, :, :].reshape(-1, 3),
            arr_s[:, :bw, :].reshape(-1, 3),
            arr_s[:, -bw:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_med = np.median(border_px, axis=0)
    bg_mad = np.maximum(np.median(np.abs(border_px - bg_med), axis=0), 6.0)
    dist_map = np.linalg.norm((arr_s - bg_med) / bg_mad, axis=-1)

    try:
        thr = float(filters.threshold_otsu(dist_map))
    except Exception:
        thr = float(np.percentile(dist_map, 75))
    mask = dist_map > max(thr, 1.5)

    # Clean mask: fill interior holes, drop tiny specks, keep largest foreground component
    mask = ndimage.binary_fill_holes(mask)
    mask = morphology.opening(mask, morphology.disk(2))
    mask = morphology.closing(mask, morphology.disk(3))
    mask = ndimage.binary_fill_holes(mask)

    labeled, num_comp = ndimage.label(mask)
    if num_comp == 0:
        raise ValueError("No foreground object detected against the border background.")

    # Prefer the largest component that is not just the entire frame
    counts = np.bincount(labeled.ravel())
    counts[0] = 0
    best_label = int(np.argmax(counts))
    fg = labeled == best_label

    ys, xs = np.nonzero(fg)
    x_min, x_max = int(xs.min()), int(xs.max())
    y_min, y_max = int(ys.min()), int(ys.max())
    bbox_w_work = max(1, x_max - x_min)
    bbox_h_work = max(1, y_max - y_min)

    # Principal orientation angle via 2D covariance
    pts_xy = np.column_stack([xs.astype(np.float64), ys.astype(np.float64)])
    cov = np.cov(pts_xy, rowvar=False)
    eigvals, eigvecs = np.linalg.eigh(cov)
    major = eigvecs[:, int(np.argmax(eigvals))]
    principal_angle_deg = float(math.degrees(math.atan2(major[1], major[0])))

    # Extract top & bottom silhouette envelopes across n_profile_bins along X
    n_bins = max(8, int(n_profile_bins))
    x_edges = np.linspace(x_min, x_max, n_bins + 1)
    prof_u: list[float] = []
    prof_top_y: list[float] = []
    prof_bot_y: list[float] = []
    prof_h: list[float] = []
    inv_s = 1.0 / scale_work
    for bi in range(n_bins):
        col_mask = (xs >= x_edges[bi]) & (xs <= x_edges[bi + 1])
        if not np.any(col_mask):
            continue
        cy = ys[col_mask]
        cx = 0.5 * (x_edges[bi] + x_edges[bi + 1])
        top_px = float(cy.min()) * inv_s
        bot_px = float(cy.max()) * inv_s
        prof_u.append(round(float((cx - x_min) / bbox_w_work), 4))
        prof_top_y.append(round(top_px, 2))
        prof_bot_y.append(round(bot_px, 2))
        prof_h.append(round(bot_px - top_px, 2))

    # Largest contour for overlay
    contours = measure.find_contours(fg.astype(np.float32), 0.5)
    main_contour = max(contours, key=len) if contours else np.empty((0, 2))

    bbox_px = [
        round(x_min * inv_s, 1),
        round(y_min * inv_s, 1),
        round(x_max * inv_s, 1),
        round(y_max * inv_s, 1),
    ]
    width_px = round(bbox_w_work * inv_s, 2)
    height_px = round(bbox_h_work * inv_s, 2)
    area_frac = round(float(fg.sum()) / float(work_w * work_h), 4)

    result: dict[str, Any] = {
        "image_path": str(Path(image_path)),
        "image_size_px": [orig_w, orig_h],
        "foreground_area_fraction": area_frac,
        "bbox_px_xyxy": bbox_px,
        "width_px": width_px,
        "height_px": height_px,
        "aspect_w_over_h": round(width_px / height_px, 4) if height_px > 0 else None,
        "principal_angle_deg": round(principal_angle_deg, 2),
        "profile_samples": len(prof_u),
        "profile": {
            "u_norm": prof_u,
            "top_y_px": prof_top_y,
            "bottom_y_px": prof_bot_y,
            "height_px": prof_h,
        },
        "out_png": None,
        "out_json": None,
    }
    if ref_mm_per_px is not None and float(ref_mm_per_px) > 0:
        s_mm = float(ref_mm_per_px)
        result["mm_per_px"] = s_mm
        result["width_mm"] = round(width_px * s_mm, 2)
        result["height_mm"] = round(height_px * s_mm, 2)
        result["profile"]["height_mm"] = [round(v * s_mm, 2) for v in prof_h]

    if out_png is not None:
        plt = _import_plt()
        out_p = Path(out_png)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        fig, axes = plt.subplots(1, 2, figsize=(12, 5), dpi=130)
        axes[0].imshow(work_rgb)
        if len(main_contour):
            axes[0].plot(main_contour[:, 1], main_contour[:, 0], color="#00f5d4", lw=2.0)
        axes[0].set_title(f"Detected Silhouette ({width_px:.0f}x{height_px:.0f} px, aspect={result['aspect_w_over_h']})")
        axes[0].axis("off")

        if prof_u:
            # Invert Y so top of part plots upward
            u_arr = np.array(prof_u)
            top_up = (bbox_px[3] - np.array(prof_top_y))
            bot_up = (bbox_px[3] - np.array(prof_bot_y))
            scale_y = float(ref_mm_per_px) if ref_mm_per_px else 1.0
            unit_lbl = "mm" if ref_mm_per_px else "px"
            axes[1].fill_between(u_arr, bot_up * scale_y, top_up * scale_y, alpha=0.25, color="#3a86ff")
            axes[1].plot(u_arr, top_up * scale_y, color="#3a86ff", lw=2.0, label="Top envelope")
            axes[1].plot(u_arr, bot_up * scale_y, color="#ff006e", lw=2.0, label="Bottom envelope")
            axes[1].set_xlabel("Normalized X (0=left, 1=right)")
            axes[1].set_ylabel(f"Vertical profile ({unit_lbl})")
            axes[1].set_title("Extracted 2D Profile Envelope")
            axes[1].grid(True, alpha=0.3)
            axes[1].legend(fontsize=8)
        plt.tight_layout()
        plt.savefig(out_p, dpi=130)
        plt.close(fig)
        result["out_png"] = str(out_p)

    if out_json is not None:
        jp = Path(out_json)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(to_json_safe(result), indent=2), encoding="utf-8")
        result["out_json"] = str(jp)

    return to_json_safe(result)


# ---------------------------------------------------------------------------
# 4. User markup (red/yellow/cyan circles & arrows) detector
# ---------------------------------------------------------------------------


def photo_detect_markups(
    image_path: str | Path,
    out_png: str | Path | None = None,
    crop_dir: str | Path | None = None,
    min_area_px: int = 120,
    pad_px: int = 40,
    auto_orient: bool = True,
    base_image_path: str | Path | None = None,
) -> dict[str, Any]:
    """Detect bright user-drawn markup circles/lines (red/magenta/yellow/cyan) on photos or renders.

    Groups strokes into numbered callout bounding boxes and optionally saves an indexed overview PNG
    and zoomed-in crops so agents never overlook a circled defect.
    When `base_image_path` is provided with identical dimensions, restricts detection to pixels that
    actually changed relative to the clean base render (eliminating false positives from cyan/amber CAD shading).
    """
    rgb, _ = _load_rgb_image(image_path, auto_orient=auto_orient)
    w, h = rgb.size
    hsv = np.asarray(rgb.convert("HSV"), dtype=np.uint8)
    hue = hsv[:, :, 0].astype(np.float32) * (360.0 / 255.0)
    sat = hsv[:, :, 1].astype(np.float32) / 255.0
    val = hsv[:, :, 2].astype(np.float32) / 255.0

    # High-saturation bright annotation ink: red/magenta, yellow/orange, or neon cyan
    red_ink = ((hue <= 18.0) | (hue >= 330.0)) & (sat >= 0.62) & (val >= 0.45)
    yellow_ink = (hue >= 42.0) & (hue <= 68.0) & (sat >= 0.68) & (val >= 0.65)
    cyan_ink = (hue >= 168.0) & (hue <= 198.0) & (sat >= 0.85) & (val >= 0.80)
    ink_mask = red_ink | yellow_ink | cyan_ink

    if base_image_path is not None and Path(base_image_path).is_file():
        try:
            base_rgb, _ = _load_rgb_image(base_image_path, auto_orient=auto_orient)
            if base_rgb.size == (w, h):
                diff = np.abs(
                    np.asarray(rgb, dtype=np.int16) - np.asarray(base_rgb, dtype=np.int16)
                ).max(axis=-1)
                changed = diff >= 25
                red_ink = red_ink & changed
                yellow_ink = yellow_ink & changed
                cyan_ink = cyan_ink & changed
                ink_mask = ink_mask & changed
        except Exception:
            pass

    # Dilate slightly so broken hand-drawn strokes forming one circle merge into one region
    dil_rad = max(3, int(round(min(w, h) * 0.008)))
    yy, xx = np.ogrid[-dil_rad : dil_rad + 1, -dil_rad : dil_rad + 1]
    disk_struct = (xx * xx + yy * yy) <= (dil_rad * dil_rad)
    grouped = ndimage.binary_dilation(ink_mask, structure=disk_struct)
    labeled, n_comp = ndimage.label(grouped)

    callouts: list[dict[str, Any]] = []
    if n_comp > 0:
        slices = ndimage.find_objects(labeled)
        for comp_id, sl in enumerate(slices, start=1):
            if sl is None:
                continue
            sub_ink = ink_mask[sl] & (labeled[sl] == comp_id)
            ink_px = int(sub_ink.sum())
            if ink_px < int(min_area_px):
                continue
            y0, y1 = int(sl[0].start), int(sl[0].stop)
            x0, x1 = int(sl[1].start), int(sl[1].stop)
            # Determine dominant color class
            r_cnt = int((red_ink[sl] & (labeled[sl] == comp_id)).sum())
            y_cnt = int((yellow_ink[sl] & (labeled[sl] == comp_id)).sum())
            c_cnt = int((cyan_ink[sl] & (labeled[sl] == comp_id)).sum())
            color_cls = max([("red", r_cnt), ("yellow", y_cnt), ("cyan", c_cnt)], key=lambda kv: kv[1])[0]
            callouts.append(
                {
                    "bbox_xyxy": [x0, y0, x1, y1],
                    "center_px": [round(0.5 * (x0 + x1), 1), round(0.5 * (y0 + y1), 1)],
                    "center_norm": [round(0.5 * (x0 + x1) / w, 4), round(0.5 * (y0 + y1) / h, 4)],
                    "size_px": [x1 - x0, y1 - y0],
                    "ink_pixels": ink_px,
                    "color": color_cls,
                }
            )

    # Sort left-to-right, top-to-bottom for deterministic numbering
    callouts.sort(key=lambda c: (round(c["center_norm"][1] * 4), c["center_norm"][0]))
    for idx, c in enumerate(callouts, start=1):
        c["callout_id"] = idx

    crops_written: list[str] = []
    if crop_dir is not None and callouts:
        cdir = Path(crop_dir)
        cdir.mkdir(parents=True, exist_ok=True)
        for c in callouts:
            x0, y0, x1, y1 = c["bbox_xyxy"]
            cx0 = max(0, x0 - int(pad_px))
            cy0 = max(0, y0 - int(pad_px))
            cx1 = min(w, x1 + int(pad_px))
            cy1 = min(h, y1 + int(pad_px))
            cp = cdir / f"callout_{c['callout_id']}.png"
            rgb.crop((cx0, cy0, cx1, cy1)).save(cp, optimize=True)
            c["crop_path"] = str(cp)
            crops_written.append(str(cp))

    out_path_str = None
    if out_png is not None:
        out_p = Path(out_png)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        annotated = rgb.copy()
        draw = ImageDraw.Draw(annotated)
        for c in callouts:
            x0, y0, x1, y1 = c["bbox_xyxy"]
            draw.rectangle([x0, y0, x1, y1], outline=(0, 255, 180), width=3)
            draw.rectangle([x0, max(0, y0 - 22), x0 + 54, max(22, y0)], fill=(16, 18, 22))
            draw.text((x0 + 6, max(4, y0 - 18)), f"#{c['callout_id']} {c['color']}", fill=(0, 255, 180))
        annotated.save(out_p, optimize=True)
        out_path_str = str(out_p)

    return to_json_safe(
        {
            "image_path": str(Path(image_path)),
            "image_size_px": [w, h],
            "callout_count": len(callouts),
            "callouts": callouts,
            "out_png": out_path_str,
            "crops": crops_written,
        }
    )


# ---------------------------------------------------------------------------
# 5. Side-by-side Reference Photo vs Model Render comparison sheet
# ---------------------------------------------------------------------------


def photo_compare_render(
    photo_paths: Sequence[str | Path],
    render_paths: Sequence[str | Path],
    out_png: str | Path,
    labels: Sequence[str] | None = None,
    tile_width: int = 640,
    auto_orient: bool = True,
) -> dict[str, Any]:
    """Compose paired (Reference Photo | Model Render) rows into one labeled verification PNG."""
    p_list = [Path(p) for p in photo_paths]
    r_list = [Path(r) for r in render_paths]
    if not p_list or len(p_list) != len(r_list):
        raise ValueError("photo_paths and render_paths must be non-empty and equal length.")
    if labels is not None and len(labels) != len(p_list):
        raise ValueError("labels must match photo_paths length.")

    n = len(p_list)
    tw = max(200, int(tile_width))
    th = max(150, int(round(tw * 0.72)))
    banner_h = 26
    pad = 10

    sheet_w = 2 * tw + 3 * pad
    sheet_h = n * (th + banner_h) + (n + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)

    pairs_meta: list[dict[str, Any]] = []
    for idx, (pp, rp) in enumerate(zip(p_list, r_list, strict=False)):
        p_img, _ = _load_rgb_image(pp, auto_orient=auto_orient)
        r_img, _ = _load_rgb_image(rp, auto_orient=False)
        p_tile = _fit_tile(p_img, tw, th)
        r_tile = _fit_tile(r_img, tw, th)

        y0 = pad + idx * (th + banner_h + pad)
        lbl = labels[idx] if labels is not None else f"View {idx + 1}"
        _draw_banner(draw, pad, y0, tw, f"{lbl} | PHOTO ({pp.name})", height=banner_h)
        _draw_banner(draw, 2 * pad + tw, y0, tw, f"{lbl} | MODEL ({rp.name})", height=banner_h)
        sheet.paste(p_tile, (pad, y0 + banner_h))
        sheet.paste(r_tile, (2 * pad + tw, y0 + banner_h))
        pairs_meta.append({"index": idx + 1, "label": lbl, "photo": str(pp), "render": str(rp)})

    out_p = Path(out_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_p, optimize=True)
    return to_json_safe(
        {
            "out_png": str(out_p),
            "sheet_size_px": [sheet_w, sheet_h],
            "pair_count": n,
            "pairs": pairs_meta,
        }
    )
