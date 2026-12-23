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
