// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * CAD context form helpers, continuation guard, per-face accuracy strip,
 * WS `cad_job_updated` handler (matching Priya's contract), slow disconnected fallback poll,
 * and dirty-form guards so background updates never wipe typed prompts/notes/models.
 */

import { isCadUsageLimitPaused, isUnstartedCadJob } from "./cad_cards.js";

export const CAD_GOAL_HINTS = {
  exact_replica: "Reproduces outer contour, recesses, and fine cosmetic details as closely as possible.",
  functional_replacement: "Prioritizes mounting holes, mating faces, and print strength over cosmetic surface details.",
  fit_dummy: "Fast outer-envelope block for clearance checks — skips fine cosmetic features.",
};

export const CAD_FEATURE_FLAG_LABELS = {
  keep_vents_louvers: "Keep vents / louvers",
  keep_buttons_recesses: "Keep buttons / recesses",
  ignore_movable_clips_hooks: "Ignore movable clips / hooks",
  ignore_logos_text: "Ignore logos / text",
  flat_base_for_printing: "Flat base for printing",
  symmetric_lr: "Symmetric L ↔ R",
};

export const CAD_MAX_MEASUREMENTS = 12;

export const CAD_FACE_SPECS = [
  ["top", "Top"],
  ["bottom", "Bottom"],
  ["front", "Front"],
  ["back", "Back"],
  ["left", "Left"],
  ["right", "Right"],
];

export const CAD_DISCONNECTED_FALLBACK_POLL_MS = 10000;

/**
 * True when any user-editable CAD context, connector, or resume form currently has unsaved edits.
 * Background WS/poll updates MUST respect this guard and never wipe user inputs.
 */
export function isFormDirty(flags = {}) {
  return Boolean(
    flags.cadContextDirty ||
      flags.cadConnectorFormDirty ||
      flags.resumeUserEdited ||
      flags.failedResumeUserEdited ||
      flags.activeElementIsInput
  );
}

/**
 * Decide whether an HTTP poll tick should be skipped because the Studio WebSocket is live
 * and pushing `cad_job_updated` events directly. When WS is disconnected, falls back to a slow poll.
 */
export function shouldSkipPoll({
  wsConnected = false,
  status = "",
  nowMs = Date.now(),
  lastPollMs = 0,
  fallbackIntervalMs = CAD_DISCONNECTED_FALLBACK_POLL_MS,
} = {}) {
  const st = String(status || "").toLowerCase();
  if (!["queued", "running", "waiting_input", "handoff_ready", "waiting_for_agent"].includes(st)) {
    return true;
  }
  if (wsConnected) return true;
  return Number(nowMs) - Number(lastPollMs || 0) < Number(fallbackIntervalMs);
}

/**
 * Handle Priya's WS push contract:
 * `{ type: "cad_job_updated", scan_id, job_id, status, stage, queue_position,
 *    process_alive, elapsed_seconds, last_activity_age_seconds, updated_at }`
 *
 * Updates live telemetry cleanly without touching dirty form inputs, and triggers a targeted
 * job refresh when the event matches the open scan or active job.
 */
export function handleCadJobUpdatedEvent(msg, ctx = {}) {
  if (!msg || typeof msg !== "object" || msg.type !== "cad_job_updated") {
    return { handled: false, shouldRefresh: false, reason: "wrong_type" };
  }
  const jobId = typeof msg.job_id === "string" ? msg.job_id.trim() : "";
  const scanId = typeof msg.scan_id === "string" ? msg.scan_id.trim() : "";
  if (!jobId) {
    return { handled: false, shouldRefresh: false, reason: "missing_job_id" };
  }
  const matchesScan = !ctx.currentSessionId || !scanId || scanId === ctx.currentSessionId;
  const matchesJob = !ctx.activeCadJobId || jobId === ctx.activeCadJobId;
  if (!matchesScan && !matchesJob) {
    return { handled: false, shouldRefresh: false, reason: "other_session" };
  }

  const patch = {
    id: jobId,
    scan_id: scanId || ctx.currentSessionId || undefined,
    status: typeof msg.status === "string" ? msg.status : undefined,
    stage: typeof msg.stage === "string" ? msg.stage : undefined,
    queue_position: Number.isFinite(Number(msg.queue_position)) ? Number(msg.queue_position) : null,
    process_alive: typeof msg.process_alive === "boolean" ? msg.process_alive : undefined,
    elapsed_seconds: Number.isFinite(Number(msg.elapsed_seconds)) ? Number(msg.elapsed_seconds) : undefined,
    last_activity_age_seconds: Number.isFinite(Number(msg.last_activity_age_seconds))
      ? Number(msg.last_activity_age_seconds)
      : undefined,
    updated_at: typeof msg.updated_at === "string" ? msg.updated_at : undefined,
  };

  const dirty = isFormDirty(ctx.dirtyFlags || {});
  if (typeof ctx.onTelemetryPatch === "function") {
    ctx.onTelemetryPatch(patch, { preserveForms: true, formDirty: dirty });
  }
  const shouldRefresh = Boolean(matchesJob || !ctx.activeCadJobId);
  if (shouldRefresh && typeof ctx.onRefreshJob === "function") {
    ctx.onRefreshJob(jobId, patch);
  }
  return { handled: true, shouldRefresh, formDirty: dirty, patch };
}

export function isCadJobRevisable(job) {
  if (!job || !job.id) return false;
  const st = String(job.status || "").toLowerCase();
  if (st === "failed" || st === "error" || st === "cancelled" || st === "running" || st === "queued") return false;
  const arts = Array.isArray(job.artifacts) ? job.artifacts : [];
  return (
    arts.some((a) => String(a?.name || "").toLowerCase().endsWith(".png")) ||
    Boolean(job.analysis?.comparison_png_url)
  );
}

export function buildMissedFacePrompt(faces) {
  const list = Array.isArray(faces) ? faces.filter((f) => f && typeof f.mm === "number" && Number.isFinite(f.mm)) : [];
  if (list.length === 1) {
    const f = list[0];
    return `Focus on the ${f.label} face (${f.mm.toFixed(2)} mm off scan): match its exact contour and small details to the scan.`;
  }
  if (list.length > 1) {
    const summary = list.map((f) => `${f.label} ${f.mm.toFixed(2)} mm`).join(", ");
    return `Refine the worst-matching faces (${summary}) so they closely match the scan.`;
  }
  return "Tighten overall surface fit and small feature details to match the scan comparison views.";
}

export function canOverrideCadQaGate(job, { hasDraftStl = false } = {}) {
  if (!job || typeof job !== "object") return false;
  const st = String(job.status || "").toLowerCase();
  if (["queued", "running", "waiting_input"].includes(st)) return false;
  if (job.qa_overridden === true) return false;
  const arts = Array.isArray(job.artifacts) ? job.artifacts : [];
  const hasStl =
    Boolean(hasDraftStl) ||
    Boolean(job.rebuilt_stl_url) ||
    arts.some((a) => /rebuilt_cad_mm\.stl$/i.test(String(a?.name || ""))) ||
    Boolean(job.deviation);
  if (!hasStl) return false;
  const gradeUpper = String(job.deviation?.grade || "").trim().toUpperCase();
  return (
    job.promoted === false ||
    (st === "failed" && Boolean(job.deviation)) ||
    gradeUpper === "FAIL"
  );
}

const _DOMINANT_ISSUE_META = {
  aligned: {
    tag: "Close fit",
    text: "Matches the raw scan closely on surfaces facing this side.",
  },
  scan_occlusion_likely: {
    tag: "Likely scan blind spot",
    text: "The raw scan had an open or occluded underside here — large gaps are often missing scan data, not a bad CAD base.",
  },
  cad_proud: {
    tag: "CAD sticks out",
    text: "CAD extends further out than the raw scan here (could be extra material, a missing recess, or a filled hollow zone).",
  },
  cad_missing: {
    tag: "Missing vs scan",
    text: "The raw scan shows geometry not matched by the CAD here (could be a missed boss/tab or raw scan noise/supports).",
  },
  mixed: {
    tag: "Mixed drift",
    text: "Both proud and recessed spots appear on this side. Open the 3D Heatmap to separate real shape drift from curved-scan noise.",
  },
};

/**
 * Translate raw per-face P95 deviations and optional directional details into plain-English guidance
 * suitable for complex, curved, hollow, or partially scanned parts.
 */
export function summarizePerFaceAccuracy(job) {
  const dev = job?.deviation && typeof job.deviation === "object" ? job.deviation : {};
  const perFace = dev.per_face_mm && typeof dev.per_face_mm === "object" ? dev.per_face_mm : {};
  const details = dev.per_face_details && typeof dev.per_face_details === "object"
    ? dev.per_face_details
    : (job?.per_face_details && typeof job.per_face_details === "object" ? job.per_face_details : {});

  const toNum = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const openBottom = Boolean(dev.open_bottom_scan_detected);
  const singleSided = Boolean(dev.single_sided_scan_detected);

  const faces = CAD_FACE_SPECS.map(([key, label]) => {
    const det = details[key] && typeof details[key] === "object" ? details[key] : null;
    const p95Mm = toNum(perFace[key]) ?? (det ? toNum(det.p95_mm) : null);
    const medianMm = det ? toNum(det.median_mm) : null;
    const within1mmPct = det ? toNum(det.within_1mm_pct) : null;
    const missingP95Mm = det ? toNum(det.missing_p95_mm) : null;
    const excessP95Mm = det ? toNum(det.excess_p95_mm) : null;
    const direction = typeof det?.direction === "string" ? det.direction : "";

    let severity = "unmeasured";
    if (p95Mm !== null) {
      if (p95Mm <= 0.50) severity = "pass";
      else if (p95Mm <= 1.50) severity = "warn";
      else severity = "fail";
    }

    let dominantIssue = typeof det?.dominant_issue === "string" && _DOMINANT_ISSUE_META[det.dominant_issue]
      ? det.dominant_issue
      : "";
    if (!dominantIssue) {
      if (p95Mm === null) dominantIssue = "";
      else if (p95Mm <= 0.50) dominantIssue = "aligned";
      else if (key === "bottom" && openBottom) dominantIssue = "scan_occlusion_likely";
      else dominantIssue = "mixed";
    }

    const meta = _DOMINANT_ISSUE_META[dominantIssue] || {
      tag: p95Mm === null ? "Not measured" : "Review in 3D",
      text: p95Mm === null
        ? "Not enough scan points faced this direction."
        : "Click View to inspect this side in the 3D Heatmap.",
    };
    const likelyScanNoise = dominantIssue === "scan_occlusion_likely" || (key === "bottom" && openBottom && p95Mm !== null && p95Mm > 1.0);

    return {
      key,
      label,
      direction,
      p95Mm,
      medianMm,
      within1mmPct,
      missingP95Mm,
      excessP95Mm,
      dominantIssue,
      issueTag: meta.tag,
      guidanceText: meta.text,
      severity,
      likelyScanNoise,
    };
  });

  const missed = faces.filter((f) => f.p95Mm !== null && f.p95Mm > 0.50).sort((a, b) => b.p95Mm - a.p95Mm);
  const failCount = faces.filter((f) => f.p95Mm !== null && f.p95Mm > 1.50).length;
  const worstFaceKey = missed.length ? missed[0].key : null;

  const metricParts = [];
  const overallMed = toNum(dev.cad_to_scan_median_mm) ?? toNum(dev.median_mm);
  const within100 = toNum(dev.within_100mm_pct);
  const overallP95 = toNum(dev.p95_mm);
  if (overallMed !== null) metricParts.push(`Typical fit (median): ${overallMed.toFixed(2)} mm`);
  if (within100 !== null) metricParts.push(`${within100.toFixed(0)}% of surface ≤ 1.0 mm`);
  if (overallP95 !== null) metricParts.push(`Overall P95: ${overallP95.toFixed(2)} mm`);

  let complexShapeNote = "";
  if (job?.qa_overridden === true) {
    complexShapeNote = "Accepted by user QA override — raw scan comparison numbers are preserved below for reference.";
  } else if (failCount >= 4 || openBottom || singleSided) {
    const reasons = [];
    if (openBottom) reasons.push("an unscanned underside");
    if (singleSided) reasons.push("a hollow / single-sided scan");
    if (failCount >= 4) reasons.push("broad curved-surface differences across most sides");
    complexShapeNote =
      `On complex shapes with ${reasons.join(" and ")}, P95 numbers get inflated by scan noise, deep cavities, or blind spots even when the CAD looks right. `
      + "Inspect the 3D Heatmap (green = close fit, red = CAD sticks out, blue = CAD recessed) to tell real drift from scan noise, or click Override QA & Pass if it looks right.";
  } else if (missed.length > 0) {
    const topList = missed.slice(0, 3).map((f) => `${f.label} (${f.issueTag.toLowerCase()})`).join(", ");
    complexShapeNote = `Focus inspection on ${topList}. Click a face button or View to snap the 3D Heatmap straight to that side.`;
  } else {
    complexShapeNote = "All measured faces match the raw scan closely.";
  }

  return {
    legendText: "Each number is the worst 5% (P95) gap between the CAD model and raw scan on surfaces facing that side.",
    summaryMetricsText: metricParts.join(" · "),
    complexShapeNote,
    worstFaceKey,
    faces,
  };
}

export function getCadContinuationTarget(sessionArg, jobArg, opts = {}) {
  const sess = sessionArg ?? null;
  const job = jobArg ?? null;
  const unstarted = isUnstartedCadJob(job, opts);
  const usagePaused = isCadUsageLimitPaused(job);
  if (job && job.id && (!sess?.id || !job.scan_id || job.scan_id === sess.id) && usagePaused) {
    return null;
  }
  if (job && job.id && (!sess?.id || !job.scan_id || job.scan_id === sess.id) && !unstarted) {
    return {
      jobId: String(job.id),
      status: String(job.status || ""),
      grade: String(job.deviation?.grade || ""),
      revisionCount: Number(job.revision_count || 0),
      attemptCount: Number(job.attempt_count ?? job.attempts ?? job.deviation?.attempt ?? 0),
    };
  }
  if (sess?.cad_rebuild?.job_id) {
    return {
      jobId: String(sess.cad_rebuild.job_id),
      status: sess.cad_rebuild.promoted === false ? "draft" : "completed",
      grade: String(sess.cad_rebuild.deviation?.grade || ""),
      revisionCount: Number(sess.cad_rebuild.revision_count || 0),
      attemptCount: Number(sess.cad_rebuild.attempt_count ?? sess.cad_rebuild.attempts ?? 0),
    };
  }
  return null;
}

/** Validate raw measurement rows [{ feature, mm }] dropping blank rows and rejecting half-filled / out-of-range rows. */
export function validateMeasurementRows(rawRows) {
  const rows = Array.isArray(rawRows) ? rawRows : [];
  const measurements = [];
  for (let i = 0; i < rows.length; i++) {
    const feat = String(rows[i]?.feature ?? "").trim();
    const mmRaw = String(rows[i]?.mm ?? "").trim();
    if (!feat && !mmRaw) continue;
    if (!feat || !mmRaw) {
      return {
        ok: false,
        index: i,
        field: !feat ? "feature" : "mm",
        error: "Fill both the feature name and millimeter value, or remove the incomplete row.",
      };
    }
    const mmVal = Number(mmRaw);
    if (!Number.isFinite(mmVal) || mmVal < 0.1 || mmVal > 5000.0) {
      return {
        ok: false,
        index: i,
        field: "mm",
        error: "Caliper dimensions must be between 0.1 and 5000 mm.",
      };
    }
    if (measurements.length < CAD_MAX_MEASUREMENTS) {
      measurements.push({ feature: feat.slice(0, 80), mm: Math.round(mmVal * 1000) / 1000 });
    }
  }
  return { ok: true, measurements };
}
