// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pure polygon-budget normalization and host-RAM-aware speed/resource impact copy
 * for Apple RealityKit custom detail reconstruction.
 */

export const POLY_BUDGET_MIN = 25_000;
export const POLY_BUDGET_MAX = 10_000_000;

export const POLY_BUDGET_PRESETS = Object.freeze([
  Object.freeze({ value: 0, label: "Auto (Follow Mesh Detail · ~250K on Full)" }),
  Object.freeze({ value: 350_000, label: "350K tris — Crisp CAD Baseline" }),
  Object.freeze({ value: 500_000, label: "500K tris — Fine Detail" }),
  Object.freeze({ value: 1_000_000, label: "1.0M tris — High Density" }),
  Object.freeze({ value: 2_000_000, label: "2.0M tris — Ultra Dense" }),
  Object.freeze({ value: 3_500_000, label: "3.5M tris — Extreme" }),
  Object.freeze({ value: 5_000_000, label: "5.0M tris — Experimental Max" }),
]);

const POLY_FOOTNOTE =
  "3D viewport stays smooth (80K-tri preview cache) while your saved STL keeps the full polygon budget. "
  + "Custom budgets keep diffuse color for ArUco calibration and skip PBR maps for speed.";

/**
 * Normalize a polygon budget value.
 * Returns `0` for empty/auto/zero/negative/non-finite inputs; otherwise clamps to [25K, 10M].
 */
export function normalizePolyBudget(raw) {
  if (raw === null || raw === undefined || raw === "" || typeof raw === "boolean") return 0;
  const num = Number(raw);
  if (!Number.isFinite(num) || num <= 0) return 0;
  return Math.max(POLY_BUDGET_MIN, Math.min(POLY_BUDGET_MAX, Math.round(num)));
}

/**
 * Format a triangle count compactly (e.g., 250K, 1.0M, 2.5M, 10M).
 */
export function formatPolyCount(n) {
  const num = Number(n);
  if (!Number.isFinite(num) || num <= 0) return "Auto";
  if (num >= 1_000_000) {
    const m = num / 1_000_000;
    return Number.isInteger(m) || num >= 10_000_000 ? `${m.toFixed(0)}M` : `${m.toFixed(1).replace(/\.0$/, "")}M`;
  }
  return `${Math.round(num / 1000)}K`;
}

/**
 * Describe expected build speed, RAM pressure, and STL size for a detail + polygon budget choice.
 */
export function describePolyBudgetImpact({
  detail = "full",
  maxPolys = 0,
  hostRamGb = 16,
  photoCount = 0,
} = {}) {
  const d = String(detail || "full").trim().toLowerCase();
  const mp = normalizePolyBudget(maxPolys);
  const ram = Number.isFinite(Number(hostRamGb)) && Number(hostRamGb) > 0 ? Number(hostRamGb) : 16;
  const photos = Number.isFinite(Number(photoCount)) && Number(photoCount) > 0 ? Math.round(Number(photoCount)) : 0;
  const lowRamHost = ram <= 16.5;
  const photoNote = photos >= 120 ? ` With ${photos} photos, RAM and build time scale further.` : "";
  const footnote = `${POLY_FOOTNOTE}${photoNote}`;

  if (d === "raw") {
    return {
      tone: lowRamHost ? "danger" : "caution",
      badge: lowRamHost ? "Heavy · Swap Risk" : "Heavy · Uncapped",
      headline: "Raw MVS ignores any polygon cap — un-decimated output (1M–15M+ tris).",
      speedNote: "Slowest · ~3–10 min depending on photo count.",
      resourceNote: lowRamHost
        ? `Heavy RAM/swap risk on this ${Math.round(ram)} GB Mac · STL ~150–600+ MB.`
        : `High RAM usage on this ${Math.round(ram)} GB Mac · STL ~150–600+ MB.`,
      footnote,
      effectiveMode: "raw",
    };
  }

  if (mp === 0) {
    const presetMeta = d === "preview"
      ? { badge: "Fast Preset", head: "Preview preset (~25K tris baseline).", speed: "~15–30 s", res: "Low RAM · STL ~1–3 MB." }
      : d === "medium" || d === "reduced"
        ? { badge: "Balanced Preset", head: "Medium/Balanced preset (~100K tris baseline).", speed: "~30–60 s", res: "Low-to-moderate RAM · STL ~5–10 MB." }
        : { badge: "Baseline Preset", head: "Full preset (~250K tris baseline).", speed: "~1–2 min", res: "Low-to-moderate RAM · STL ~12–20 MB." };
    return {
      tone: "info",
      badge: presetMeta.badge,
      headline: presetMeta.head,
      speedNote: `Baseline speed · ${presetMeta.speed}.`,
      resourceNote: presetMeta.res,
      footnote,
      effectiveMode: "preset",
    };
  }

  const label = formatPolyCount(mp);
  if (mp <= 500_000) {
    return {
      tone: "info",
      badge: `${label} · Fast`,
      headline: `Custom cap at ${label} tris (diffuse-only texture).`,
      speedNote: "Fast · +0–30% time vs Full preset.",
      resourceNote: "Low-to-moderate RAM (~3–5 GB) · STL ~18–26 MB.",
      footnote,
      effectiveMode: "custom",
    };
  }

  if (mp <= 1_500_000) {
    return {
      tone: "caution",
      badge: `${label} · High Detail`,
      headline: `Custom cap at ${label} tris — sharper edges and micro-surface detail.`,
      speedNote: "High Detail · ~1.5–2× build time vs Full preset.",
      resourceNote: "Moderate-to-high RAM (~5–8 GB) · STL ~50–80 MB.",
      footnote,
      effectiveMode: "custom",
    };
  }

  if (mp <= 3_500_000) {
    return {
      tone: lowRamHost ? "danger" : "caution",
      badge: `${label} · Ultra Dense`,
      headline: `Custom cap at ${label} tris — step up gradually (500K → 1M → 2M → 3.5M).`,
      speedNote: "Ultra Dense · ~2–4× slower than Full preset.",
      resourceNote: lowRamHost
        ? `Expect 8–12+ GB RAM and possible macOS swap on this ${Math.round(ram)} GB Mac · STL ~100–180 MB.`
        : `High RAM (~8–12+ GB) · STL ~100–180 MB.`,
      footnote,
      effectiveMode: "custom",
    };
  }

  return {
    tone: "danger",
    badge: `${label} · Experimental`,
    headline: `Experimental Extreme cap at ${label} tris — slower CAD-agent & slicer loads.`,
    speedNote: "Experimental Extreme · ~3–8× slower than Full preset.",
    resourceNote: lowRamHost
      ? `Heavy RAM/swap risk on this ${Math.round(ram)} GB Mac · STL ~200–500 MB.`
      : `Very heavy RAM/CPU usage on this ${Math.round(ram)} GB Mac · STL ~200–500 MB.`,
    footnote,
    effectiveMode: "custom",
  };
}
