// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pure-DOM pipeline live-progress summary, percentage calculation, trigger formatting,
 * and one-shot auto-navigation helpers (strictly zero innerHTML, offline-only).
 */

export function formatTriggerLabel(triggerEvent) {
  const key = String(triggerEvent || "").trim().toLowerCase();
  if (key === "on_cad_complete") return "Triggered on CAD complete";
  if (key === "on_scan_complete") return "Triggered on scan complete";
  if (key === "manual" || !key) return "Manual run";
  return `Triggered by ${key}`;
}

export function computePipelineProgress(run) {
  const steps = Array.isArray(run?.step_results) ? run.step_results : [];
  const totalSteps = steps.length;
  const runStatus = String(run?.status || "").trim().toLowerCase();

  let completedSteps = 0;
  let failedSteps = 0;
  let activeStepIndex = -1;
  let unitsDone = 0;

  for (let i = 0; i < totalSteps; i += 1) {
    const st = String(steps[i]?.status || "").trim().toLowerCase();
    if (st === "completed" || st === "skipped") {
      completedSteps += 1;
      unitsDone += 1;
    } else if (st === "failed" || st === "error") {
      failedSteps += 1;
      if (activeStepIndex < 0) activeStepIndex = i;
    } else if (st === "running" || st === "queued" || st === "waiting_input") {
      if (activeStepIndex < 0) activeStepIndex = i;
      unitsDone += 0.5;
    }
  }

  if (activeStepIndex < 0 && totalSteps > 0) {
    if (runStatus === "waiting_input" && Number.isInteger(run?.paused_step_index)) {
      activeStepIndex = Math.max(0, Math.min(totalSteps - 1, run.paused_step_index));
    } else if (runStatus === "running" && Number.isInteger(run?.current_step_index)) {
      activeStepIndex = Math.max(0, Math.min(totalSteps - 1, run.current_step_index));
    }
  }

  const activeStep = activeStepIndex >= 0 ? steps[activeStepIndex] : null;
  const isRunning = runStatus === "running" || runStatus === "queued";
  const isPaused = runStatus === "waiting_input";
  const isTerminal = runStatus === "completed" || runStatus === "failed" || runStatus === "error";

  let pct = 0;
  if (runStatus === "completed") {
    pct = 100;
  } else if (totalSteps > 0) {
    const rawPct = Math.round((unitsDone / totalSteps) * 100);
    if (isRunning) pct = Math.max(5, Math.min(95, rawPct));
    else pct = Math.max(0, Math.min(100, rawPct));
  } else if (isRunning) {
    pct = 10;
  }

  let elapsedSeconds = null;
  if (run?.created_at) {
    const startMs = Date.parse(String(run.created_at));
    const endMs = run?.finished_at ? Date.parse(String(run.finished_at)) : Date.now();
    if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs >= startMs) {
      elapsedSeconds = Math.floor((endMs - startMs) / 1000);
    }
  }

  let summaryText = "Pipeline idle";
  if (runStatus === "completed") {
    summaryText = `Completed ${completedSteps} of ${totalSteps} step${totalSteps === 1 ? "" : "s"}`;
  } else if (runStatus === "failed" || runStatus === "error") {
    const ext = activeStep?.extension_id || activeStep?.step_id || "step";
    summaryText = totalSteps > 0
      ? `Failed on Step ${activeStepIndex + 1} of ${totalSteps} · ${ext}`
      : "Pipeline failed";
  } else if (isPaused) {
    const ext = activeStep?.extension_id || activeStep?.step_id || "step";
    summaryText = totalSteps > 0
      ? `Paused on Step ${activeStepIndex + 1} of ${totalSteps} · ${ext}`
      : "Paused waiting for input";
  } else if (isRunning) {
    const ext = activeStep?.extension_id || activeStep?.step_id || "pipeline";
    const stageTxt = activeStep?.stage ? ` · ${activeStep.stage}` : "";
    summaryText = totalSteps > 0
      ? `Step ${activeStepIndex + 1} of ${totalSteps} · ${ext}${stageTxt}`
      : `Starting ${ext}${stageTxt}`;
  }

  return {
    totalSteps,
    completedSteps,
    failedSteps,
    activeStepIndex,
    activeStep,
    pct,
    summaryText,
    isRunning,
    isPaused,
    isTerminal,
    elapsedSeconds,
  };
}

export function shouldAutoNavigateToPipeline(run, { seenAutoNavIds = null, eventKind = "" } = {}) {
  const runId = String(run?.run_id || "").trim();
  if (!runId) return false;
  const ev = String(eventKind || "").trim().toLowerCase();
  const status = String(run?.status || "").trim().toLowerCase();
  const seen = seenAutoNavIds instanceof Set ? seenAutoNavIds : new Set();

  if ((ev === "started" || ev === "triggered") && (status === "running" || status === "queued")) {
    return !seen.has(runId);
  }
  if (ev === "waiting_input" && status === "waiting_input") {
    const waitKey = `${runId}:waiting:${run?.paused_step_index ?? 0}`;
    return !seen.has(waitKey);
  }
  return false;
}

export function renderPipelineProgressSummary(containerEl, run, { doc = globalThis.document } = {}) {
  if (!containerEl || !doc) return null;
  if (!run) {
    containerEl.replaceChildren();
    return null;
  }
  const prog = computePipelineProgress(run);
  const runStatus = String(run.status || "running").trim().toLowerCase();

  const headerRow = doc.createElement("div");
  headerRow.className = "pipe-progress-head";
  headerRow.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;";

  const left = doc.createElement("div");
  left.style.cssText = "display:flex;align-items:center;gap:7px;flex-wrap:wrap;";

  const trigPill = doc.createElement("span");
  trigPill.className = "badge b-muted";
  trigPill.dataset.testid = "pipe-trigger-pill";
  trigPill.textContent = formatTriggerLabel(run.trigger_event);
  left.appendChild(trigPill);

  const summaryEl = doc.createElement("span");
  summaryEl.style.cssText = "font-weight:700;color:var(--text);";
  summaryEl.dataset.testid = "pipe-progress-summary";
  summaryEl.textContent = prog.summaryText;
  left.appendChild(summaryEl);

  if (prog.isRunning && prog.activeStep?.stage) {
    const stagePill = doc.createElement("span");
    stagePill.className = "pipe-stage-pill";
    stagePill.textContent = String(prog.activeStep.stage);
    left.appendChild(stagePill);
  }

  const right = doc.createElement("span");
  right.style.cssText = "font-size:11.5px;color:var(--muted);font-variant-numeric:tabular-nums;";
  right.textContent = prog.elapsedSeconds !== null ? `${prog.pct}% · ${prog.elapsedSeconds}s` : `${prog.pct}%`;

  headerRow.appendChild(left);
  headerRow.appendChild(right);

  const track = doc.createElement("div");
  track.className = "pipe-progress-track";
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", "100");
  track.setAttribute("aria-valuenow", String(prog.pct));

  const fill = doc.createElement("div");
  const mod = runStatus === "completed"
    ? "is-completed"
    : runStatus === "waiting_input"
      ? "is-waiting"
      : (runStatus === "failed" || runStatus === "error")
        ? "is-failed"
        : "is-running";
  fill.className = `pipe-progress-fill ${mod}`;
  fill.style.width = `${prog.pct}%`;
  track.appendChild(fill);

  containerEl.replaceChildren(headerRow, track);
  return prog;
}
