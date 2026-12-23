// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * CAD job action cards: unified createResumeSwitcher() (reusable across usage-limit and failure cards),
 * usage-limit detection, handoff reasons, 10-category failure guidance, and safe DOM builders.
 * Strictly zero innerHTML for untrusted/dynamic job fields.
 */

import { escHtml, showToast } from "./dom.js";
import { formatModelLabel } from "./model_picker.js";

export const LOCAL_AGENT_PROVIDERS = new Set(["claude_code", "opencode", "t3_code"]);
export const CAD_AGENT_NAMES = {
  claude_code: "Claude Code",
  t3_code: "T3 Code",
  opencode: "OpenCode",
  external_agent: "External MCP Agent",
};
export const CAD_HANDOFF_REASONS = {
  exec_consent_required: { badge: "NOT STARTED (CONSENT NEEDED)", cls: "b-warn" },
  external_mcp: { badge: "WAITING FOR MCP AGENT", cls: "b-a" },
  no_stl_output: { badge: "NO STL GENERATED", cls: "b-reject" },
  missing_api_key: { badge: "API KEY REQUIRED", cls: "b-warn" },
  adapter_requires_mcp: { badge: "MCP ADAPTER REQUIRED", cls: "b-warn" },
};
export const CAD_ACTIVE_STATUSES = new Set(["queued", "running", "waiting_input"]);
export const CAD_STILL_RUNNING_AFTER_S = 20;
export const CAD_USAGE_LIMIT_RE =
  /rate[\s_-]*limit|usage[\s_-]*limit|hit your limit|quota exceeded|insufficient_quota|429|(?:5[- ]?hour|weekly|daily|monthly|session)\s+limit|out of (?:extra )?usage|resets\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?/i;

export const CAD_RESUME_FALLBACK_PROVIDERS = [
  { id: "claude_code", name: "Claude Code CLI (Direct)" },
  { id: "opencode", name: "OpenCode CLI (Direct)" },
  { id: "t3_code", name: "T3 Code Harness" },
  { id: "ollama", name: "Ollama (Local)" },
  { id: "lmstudio", name: "LM Studio (Local)" },
  { id: "llamacpp_vllm", name: "llama.cpp / vLLM (Local)" },
  { id: "openai", name: "OpenAI" },
  { id: "anthropic", name: "Anthropic Claude" },
  { id: "google_gemini", name: "Google Gemini" },
  { id: "openrouter", name: "OpenRouter" },
  { id: "custom_openai", name: "Custom OpenAI-Compatible (HTTPS)" },
];

export const CAD_FAIL_FACE_LABELS = [
  ["top", "Top"],
  ["bottom", "Bottom"],
  ["front", "Front"],
  ["back", "Back"],
  ["left", "Left"],
  ["right", "Right"],
];

export function extStatusBadgeClass(status) {
  const s = String(status || "").toLowerCase();
  if (["done", "complete", "completed", "success", "ready"].includes(s)) return "b-pass";
  if (["need_help", "needs_input", "waiting", "waiting_input", "waiting_for_agent", "handoff_ready", "handoff", "paused"].includes(s)) {
    return "b-warn";
  }
  if (["error", "failed", "aborted", "cancelled"].includes(s)) return "b-reject";
  return "b-a";
}

export function isCadUsageLimitPaused(job) {
  if (!job || typeof job !== "object") return false;
  const st = String(job.status || "").toLowerCase();
  const reason = String(job.pause_reason || "").toLowerCase();
  if (st === "paused" && reason === "usage_limit") return true;
  if (st === "failed") {
    if (job.usage_limit && typeof job.usage_limit === "object") return true;
    if (CAD_USAGE_LIMIT_RE.test(String(job.error || ""))) return true;
  }
  return false;
}

export function cadHandoffReason(job, { codeExecEnabled = false } = {}) {
  if (isCadUsageLimitPaused(job)) return "";
  const st = String(job?.status || "").toLowerCase();
  if (st !== "handoff_ready" && st !== "waiting_for_agent") return "";
  const told = String(job.handoff_reason || "");
  if (CAD_HANDOFF_REASONS[told]) return told;
  if (st === "handoff_ready" && LOCAL_AGENT_PROVIDERS.has(job.ai_provider) && !codeExecEnabled && !job.thread_id) {
    return "exec_consent_required";
  }
  return "external_mcp";
}

export function isUnstartedCadJob(job, { codeExecEnabled = false, stlUrl = null } = {}) {
  if (!job) return false;
  if (cadHandoffReason(job, { codeExecEnabled }) === "exec_consent_required") return true;
  return (
    String(job.status || "").toLowerCase() === "handoff_ready" &&
    !job.deviation &&
    !job.printability &&
    !stlUrl
  );
}

export function isCadJobLive(job) {
  if (isCadUsageLimitPaused(job)) return false;
  const st = String(job?.status || "").toLowerCase();
  return st === "running" || (job?.process_alive === true && CAD_ACTIVE_STATUSES.has(st));
}

/** Rank alternate models for resuming after a usage limit or failure, never pre-picking the exhausted model. */
export function rankResumeAlternateModels(provId, rawChoices, exhaustedProvider, exhaustedModel) {
  const pid = String(provId || "").toLowerCase();
  const exProv = String(exhaustedProvider || "").toLowerCase();
  const exModel = String(exhaustedModel || "").trim().toLowerCase();
  const seen = new Set();
  const items = [];
  (Array.isArray(rawChoices) ? rawChoices : []).forEach((raw) => {
    const obj = typeof raw === "string" ? { id: raw, label: "" } : (raw && typeof raw === "object" ? raw : null);
    const id = String(obj?.id || "").trim();
    if (!id) return;
    const lower = id.toLowerCase();
    if (seen.has(lower)) return;
    if (exProv && pid === exProv && exModel && lower === exModel) return;
    seen.add(lower);
    items.push({ id, label: typeof obj.label === "string" ? obj.label : "" });
  });

  if (pid === "claude_code" && /opus/i.test(exModel)) {
    ["sonnet", "haiku"].forEach((alias) => {
      if (!seen.has(alias) && alias !== exModel) {
        seen.add(alias);
        items.push({ id: alias, label: "" });
      }
    });
  }

  const t3ClaudeLimit = pid === "t3_code" && (exModel.startsWith("claudeagent:") || /claude/i.test(exModel));
  const opusLimit = (pid === "claude_code" || pid === "anthropic") && /opus/i.test(exModel);

  const priorityOf = (item) => {
    const idl = item.id.toLowerCase();
    if (t3ClaudeLimit) {
      const isClaude = idl.startsWith("claudeagent:") || /claude/i.test(idl);
      if (!isClaude) {
        if (idl.startsWith("codex:") || idl.startsWith("antigravity:")) return 0;
        if (idl.startsWith("opencode:")) return 1;
        return 2;
      }
      return 10;
    }
    if (opusLimit) {
      if (/sonnet/i.test(idl)) return 0;
      if (/haiku/i.test(idl)) return 1;
      return 2;
    }
    return 5;
  };

  return items
    .map((item, idx) => ({ item, idx, prio: priorityOf(item) }))
    .sort((a, b) => a.prio - b.prio || a.idx - b.idx)
    .map((x) => x.item);
}

export function extractWorstFacesFromJob(job) {
  const pf = job?.deviation?.per_face_mm;
  if (!pf || typeof pf !== "object") return [];
  const found = [];
  CAD_FAIL_FACE_LABELS.forEach(([face, label]) => {
    const v = Number(pf[face]);
    if (Number.isFinite(v) && v > 0.5) found.push({ face, label, mm: Math.round(v * 100) / 100 });
  });
  found.sort((a, b) => b.mm - a.mm);
  return found.slice(0, 3);
}

/** Resolve backend failure_guidance or synthesize deterministic 10-category guidance for a failed job. */
export function resolveCadFailureGuidance(job, { hasDraftStl = false } = {}) {
  const raw = job?.failure_guidance;
  if (
    raw &&
    typeof raw === "object" &&
    typeof raw.headline === "string" &&
    raw.headline.trim() &&
    typeof raw.explanation === "string" &&
    raw.explanation.trim() &&
    Array.isArray(raw.steps) &&
    raw.steps.length
  ) {
    const steps = raw.steps.map((s) => String(s || "").trim()).filter(Boolean);
    const worstFaces = Array.isArray(raw.worst_faces)
      ? raw.worst_faces
          .filter((f) => f && typeof f === "object" && Number.isFinite(Number(f.mm)))
          .map((f) => ({ face: String(f.face || ""), label: String(f.label || f.face || ""), mm: Number(f.mm) }))
      : extractWorstFacesFromJob(job);
    if (steps.length) {
      return {
        category: String(raw.category || "generic_error"),
        badge: String(
          raw.badge ||
            (raw.can_iterate_cad ? "NEEDS ITERATION" : raw.needs_setup ? "NEEDS SETUP" : "STOPPED — CAN CONTINUE")
        ),
        headline: raw.headline.trim(),
        explanation: raw.explanation.trim().slice(0, 420),
        steps,
        can_iterate_cad: Boolean(raw.can_iterate_cad),
        can_resume_workspace: raw.can_resume_workspace !== false,
        needs_setup: Boolean(raw.needs_setup),
        has_draft_cad: Boolean(raw.has_draft_cad ?? raw.can_iterate_cad),
        recommended_action: String(
          raw.recommended_action || (raw.can_iterate_cad ? "annotate_and_refine" : "resume_workspace")
        ),
        prefill_note: typeof raw.prefill_note === "string" ? raw.prefill_note.trim() : "",
        worst_faces: worstFaces,
        workspace_file_count: Number.isFinite(Number(raw.workspace_file_count)) ? Number(raw.workspace_file_count) : 0,
      };
    }
  }

  const err = String(job?.error || "").replace(/\s+/g, " ").trim();
  const dev = job?.deviation && typeof job.deviation === "object" ? job.deviation : null;
  const qa = job?.printability && typeof job.printability === "object" ? job.printability : null;
  const worstFaces = extractWorstFacesFromJob(job);
  const arts = Array.isArray(job?.artifacts) ? job.artifacts : [];
  const hasDraft =
    Boolean(hasDraftStl) ||
    Boolean(job?.rebuilt_stl_url) ||
    arts.some((a) => /rebuilt_cad_mm\.stl$/i.test(String(a?.name || ""))) ||
    Boolean(dev);
  const p95 = dev && Number.isFinite(Number(dev.p95_mm)) ? Number(dev.p95_mm) : null;
  const faceListTxt = worstFaces.map((f) => `${f.label} (${f.mm.toFixed(2)} mm)`).join(", ");
  const facePrefill = worstFaces.length
    ? `Refine the draft CAD to tighten fit on ${worstFaces.map((f) => `${f.label} (${f.mm.toFixed(2)} mm off)`).join(", ")} while keeping the other faces aligned to the scan.`
    : "Tighten the draft CAD contour and feature alignment so it closely matches the scan comparison views.";

  if (
    (dev && String(dev.grade || "").toUpperCase() === "FAIL") ||
    (dev && /deviation|p95|didn't match|mismatch.*scan|tolerance/i.test(err))
  ) {
    const detailBits = [];
    if (p95 !== null) detailBits.push(`95% surface deviation is ${p95.toFixed(2)} mm`);
    if (faceListTxt) detailBits.push(`largest gaps on ${faceListTxt}`);
    return {
      category: "qa_deviation",
      badge: "NEEDS ITERATION",
      headline: "Draft CAD built — needs one more pass to match the scan",
      explanation: detailBits.length
        ? `The AI built a draft CAD model, but Studio held it back because ${detailBits.join(" with ")}. Your draft and workspace are saved so you can guide the next pass.`
        : "The AI built a draft CAD model, but parts of it are still too far from the scan to auto-promote. Your draft and workspace are saved for a quick refinement pass.",
      steps: [
        "Open Annotate & Fix on Render to mark the missed contours directly on the scan-vs-CAD views.",
        "Or choose Refine with Notes to give specific dimensions or feature priorities and continue from this draft.",
        "If this model struggles with the shape, switch to another model and continue without starting over.",
      ],
      can_iterate_cad: true,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: true,
      recommended_action: "annotate_and_refine",
      prefill_note: facePrefill,
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if ((qa && qa.watertight === false) || /not watertight|non-manifold|open mesh|open edges/i.test(err)) {
    return {
      category: "qa_not_watertight",
      badge: "NEEDS ITERATION",
      headline: "Draft CAD has open edges — needs a watertight solid pass",
      explanation:
        "The generated CAD mesh is not watertight (open or non-manifold edges), so slicers may drop walls or fail to slice cleanly. A quick refinement pass usually fixes this.",
      steps: [
        "Click Refine with Notes to instruct the AI to use overlapping solid unions and verify watertightness.",
        "Or switch models and continue from the saved CAD script in your workspace.",
      ],
      can_iterate_cad: hasDraft,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: hasDraft,
      recommended_action: hasDraft ? "refine_with_notes" : "resume_workspace",
      prefill_note: "Repair open/non-manifold edges so the exported CAD solid is strictly watertight and manifold.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if (
    (qa && (qa.fits_bed === false || qa.printable === false)) ||
    /unprintable|thin wall|overhang|exceeds build|bed fit/i.test(err)
  ) {
    return {
      category: "qa_unprintable",
      badge: "NEEDS ITERATION",
      headline: "Draft CAD failed FDM printability checks",
      explanation:
        "The draft CAD model was built, but printability QA flagged geometry that won't print reliably (such as walls too thin, unsupported overhangs, or build-volume limits).",
      steps: [
        "Click Refine with Notes to thicken thin walls, add chamfers/fillets, or adjust print orientation.",
        "Confirm your target filament and build dimensions, then continue from the saved draft.",
      ],
      can_iterate_cad: hasDraft,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: hasDraft,
      recommended_action: hasDraft ? "refine_with_notes" : "resume_workspace",
      prefill_note: "Adjust thin walls, overhangs, and orientation so the CAD passes FDM printability checks cleanly.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if (/openscad.*mismatch|source.*mismatch|did not match.*stl|re-render.*mismatch/i.test(err)) {
    return {
      category: "openscad_source_mismatch",
      badge: "NEEDS ITERATION",
      headline: "Editable CAD source didn't match the exported STL",
      explanation:
        "The exported STL did not match a fresh re-render of the editable CAD script, so Studio paused promotion to keep your CAD file and STL in sync.",
      steps: [
        "Continue from the saved workspace so the AI re-exports the STL directly from the editable CAD source.",
        "Or switch to another model to clean up and re-verify the CAD script.",
      ],
      can_iterate_cad: hasDraft,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: hasDraft,
      recommended_action: "resume_workspace",
      prefill_note: "Re-export rebuilt_cad_mm.stl cleanly from the editable CAD source so both match 1:1.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if (
    /api key|unauthorized|401|403|forbidden|not configured|invalid key|missing.*key|consent|orbitscan_allow_cad_code_exec|not installed|executable not found/i.test(
      err
    )
  ) {
    return {
      category: "auth_or_config",
      badge: "NEEDS SETUP",
      headline: "AI provider needs setup before continuing",
      explanation:
        "The CAD rebuild could not authenticate or launch the selected AI/CAD tool. Your scan and workspace are intact — once configured (or switched to another provider), you can continue right away.",
      steps: [
        "Click Open Connect AI & CAD to verify your API key, local execution consent, or provider selection.",
        "Or click Switch Model & Continue to finish this job with another already-configured provider.",
      ],
      can_iterate_cad: false,
      can_resume_workspace: true,
      needs_setup: true,
      has_draft_cad: hasDraft,
      recommended_action: "open_settings",
      prefill_note: "Continue building the CAD model from the prepared workspace.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if (
    /connection refused|econnrefused|network error|dns|unreachable|socket|connect.*failed|502|503|504|ollama.*not running/i.test(
      err
    )
  ) {
    return {
      category: "connection_error",
      badge: "STOPPED — CAN CONTINUE",
      headline: "Lost connection to the AI provider — workspace saved",
      explanation:
        "Studio couldn't reach the selected AI service (network drop or local server not running). Nothing was lost — resume once it's reachable or switch providers.",
      steps: [
        "Check that your internet connection or local model server (Ollama / LM Studio) is running.",
        "Click Continue from Saved Workspace to retry, or Switch Model & Continue to pick another provider.",
      ],
      can_iterate_cad: false,
      can_resume_workspace: true,
      needs_setup: true,
      has_draft_cad: hasDraft,
      recommended_action: "switch_model",
      prefill_note: "Continue building the CAD model from the saved workspace.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if (/timed? ?out|timeout|idle|stalled|deadline|exceeded.*time/i.test(err)) {
    return {
      category: "timeout_or_idle",
      badge: "STOPPED — CAN CONTINUE",
      headline: "The AI timed out before finishing — progress is saved",
      explanation:
        "The rebuild took longer than the step timeout and stopped mid-way. Intermediate files in your job workspace are preserved so you can pick up where it left off.",
      steps: [
        "Click Continue from Saved Workspace to let the AI finish from the existing files.",
        "Or switch to a faster model (or add brief focus notes) to finish the remaining details.",
      ],
      can_iterate_cad: hasDraft,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: hasDraft,
      recommended_action: "resume_workspace",
      prefill_note:
        "Continue from the partial CAD files in the workspace and finish exporting and verifying the STL.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if (/no stl|did not produce|missing.*stl|without.*stl|empty.*stl/i.test(err)) {
    return {
      category: "no_stl_produced",
      badge: "STOPPED — CAN CONTINUE",
      headline: "The AI stopped before exporting an STL file",
      explanation:
        "The agent finished or exited without writing rebuilt_cad_mm.stl to the job workspace. You can resume from the prepared workspace or switch to a stronger CAD model.",
      steps: [
        "Click Continue from Saved Workspace to tell the AI to complete and export rebuilt_cad_mm.stl.",
        "Or click Switch Model & Continue to hand the prepared workspace to another model.",
      ],
      can_iterate_cad: false,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: false,
      recommended_action: "resume_workspace",
      prefill_note:
        "Complete the parametric CAD script and export a watertight rebuilt_cad_mm.stl to the job workspace.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  if (
    /syntax ?error|openscad.*error|compile|traceback|exception|truncated|max_tokens|cut off|script.*failed|freecad.*error|solidcraft.*error/i.test(
      err
    )
  ) {
    return {
      category: "compiler_or_script_error",
      badge: "STOPPED — CAN CONTINUE",
      headline: "The generated CAD script hit a build error",
      explanation:
        "The AI's CAD script had a syntax, geometry, or truncation error while compiling. Your workspace and logs are saved so the AI can fix the script on the next pass.",
      steps: [
        "Click Continue from Saved Workspace so the AI can inspect the error and repair the script.",
        "Or switch to another model to rewrite the failing feature cleanly.",
      ],
      can_iterate_cad: hasDraft,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: hasDraft,
      recommended_action: "resume_workspace",
      prefill_note: "Fix the script/compiler error in the workspace and export a valid watertight STL.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }

  return {
    category: "generic_error",
    badge: hasDraft ? "NEEDS ITERATION" : "STOPPED — CAN CONTINUE",
    headline: hasDraft
      ? "Draft CAD needs another pass before export"
      : "CAD rebuild stopped — your workspace is saved",
    explanation: err
      ? `The rebuild stopped before finishing (${err.slice(0, 220)}). Your scan and job workspace are intact so you can adjust notes, switch models, and continue.`
      : "The rebuild stopped before finishing. Your scan and job workspace are intact so you can add guidance, switch models, and continue.",
    steps: [
      "Review the details above and choose Continue from Saved Workspace or Switch Model & Continue.",
      "Add brief notes or caliper dimensions in CAD Context if specific features need extra clarity.",
    ],
    can_iterate_cad: hasDraft,
    can_resume_workspace: true,
    needs_setup: false,
    has_draft_cad: hasDraft,
    recommended_action: hasDraft ? "refine_with_notes" : "resume_workspace",
    prefill_note: facePrefill,
    worst_faces: worstFaces,
    workspace_file_count: 0,
  };
}

export function cadJobBadge(job, ctx = {}) {
  const st = String(job?.status || "running").toLowerCase();
  if (isCadUsageLimitPaused(job)) return { cls: "b-warn", text: "USAGE LIMIT — PAUSED" };
  if (st === "paused") return { cls: "b-warn", text: "PAUSED" };
  const reason = cadHandoffReason(job, ctx);
  if (reason) return { cls: CAD_HANDOFF_REASONS[reason].cls, text: CAD_HANDOFF_REASONS[reason].badge };
  if (st === "completed" && job.promoted === false) return { cls: "b-reject", text: "QA HELD (FAIL)" };
  if (st === "failed") {
    const guidance = resolveCadFailureGuidance(job);
    return { cls: "b-warn", text: guidance.badge || "STOPPED — CAN CONTINUE" };
  }
  if (isCadJobLive(job)) return { cls: "b-pass", text: "RUNNING LIVE" };
  return { cls: extStatusBadgeClass(job?.status), text: String(job?.status || "running").toUpperCase() };
}

/** Build safe escaped summary fragments for #cadAnalysisSummary. */
export function buildAnalysisSummaryParts(job, { cadDimsText = "", scanDimsText = "", fitTxt = "" } = {}) {
  const parts = [];
  const stLower = String(job?.status || "running").toLowerCase();
  const dev = job?.deviation;
  const qa = job?.printability || job?.analysis?.printability;
  if (cadDimsText) {
    parts.push(`CAD Extents: <b>${escHtml(cadDimsText)} mm</b>`);
  } else if (scanDimsText) {
    parts.push(`Scan Extents: <b>${escHtml(scanDimsText)} mm</b>`);
  }
  if (qa) {
    parts.push(`Printability: <b>${qa.watertight ? "Watertight ✓" : "Open mesh"}</b> · ${escHtml(fitTxt)}`);
  }
  if (dev && dev.p95_mm != null) {
    const medTxt =
      dev.cad_to_scan_median_mm != null ? `CAD→Scan med ${Number(dev.cad_to_scan_median_mm).toFixed(2)} mm · ` : "";
    parts.push(`Deviation: <b>${medTxt}P95 ${Number(dev.p95_mm).toFixed(2)} mm</b> (${escHtml(dev.grade || "checked")})`);
  }
  if (job?.review_verdict && job?.review_passed === false) {
    const revDetail =
      String(job.review_verdict).toLowerCase() === "stale"
        ? "stale (review covers different/older files)"
        : String(job.review_verdict);
    parts.push(`<span style="color:#fbbf24;">Review: <b>${escHtml(revDetail)}</b></span>`);
  }
  const blockingReasons = Array.isArray(job?.bundle_blocking) ? job.bundle_blocking.filter(Boolean) : [];
  if (blockingReasons.length && !job?.verified_export) {
    parts.push(`<span style="color:#fca5a5;">Export blocked: ${escHtml(blockingReasons.slice(0, 3).join(" · "))}</span>`);
  }
  const resumeCount = Number(job?.resume_count || 0);
  if (resumeCount > 0) {
    const hist = Array.isArray(job?.model_history) ? job.model_history : [];
    const prevModel = hist.length && hist[hist.length - 1]?.model ? ` · prev ${hist[hist.length - 1].model}` : "";
    parts.push(`<b>Resumed (${escHtml(String(resumeCount))}×)</b>${escHtml(prevModel)}`);
  }
  if (job?.error && !isCadUsageLimitPaused(job) && stLower !== "failed") {
    parts.push(`<span style="color:#fca5a5;">Error: ${escHtml(job.error)}</span>`);
  }
  return parts;
}

/**
 * Reusable resume/model switcher controller shared by #cadUsageLimitCard and #cadFailedBox.
 * Strictly posts { ai_provider, model, notes? } (never api_key/base_url), enforces local exec consent,
 * and renders chips/options/errors strictly with createElement + textContent / replaceChildren.
 */
export function createResumeSwitcher({
  providerId,
  modelId,
  chipsId,
  noteId,
  execNoteId,
  errorId,
  submitBtnId,
  getProviders,
  getAgentStatus,
  getAgentName,
  providerNeedsKeyFn = () => false,
  modelChoicesForFn = () => [],
  fetchProviderModelsFn = null,
  fetcher = (...args) => fetch(...args),
  onForbidden = () => false,
  onResumed = () => {},
  toastFn = showToast,
  withButtonBusyFn = null,
}) {
  const state = {
    jobId: null,
    job: null,
    exhaustedProvider: "",
    exhaustedModel: "",
    switchModel: true,
    userEdited: false,
    submitting: false,
    seq: 0,
  };

  const getEl = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);

  function clearError() {
    const errEl = getEl(errorId);
    if (errEl) {
      errEl.textContent = "";
      errEl.hidden = true;
    }
  }

  function syncChipSelection() {
    const chipsEl = getEl(chipsId);
    const cur = (getEl(modelId)?.value || "").trim().toLowerCase();
    if (!chipsEl) return;
    const children = Array.isArray(chipsEl.children) ? chipsEl.children : Array.from(chipsEl.children || []);
    children.forEach((btn) => {
      const active = Boolean(cur) && String(btn.dataset?.modelId || "").toLowerCase() === cur;
      if (btn.classList) {
        if (active) btn.classList.add("active");
        else btn.classList.remove("active");
      }
      if (typeof btn.setAttribute === "function") btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function syncButtonState() {
    const btn = getEl(submitBtnId);
    const noteEl = getEl(execNoteId);
    const provId = getEl(providerId)?.value || "";
    const status = getAgentStatus?.() || null;
    const locked = status?.code_exec_source === "env_disabled";
    const isLocalCli = LOCAL_AGENT_PROVIDERS.has(provId);
    const execBlocked = isLocalCli && (!status?.code_exec_enabled || locked);
    const needsKey = Boolean(providerNeedsKeyFn(provId, ""));
    const agentName = getAgentName ? getAgentName(provId) : CAD_AGENT_NAMES[provId] || provId || "AI Agent";

    if (btn) btn.disabled = state.submitting || execBlocked;
    if (noteEl) {
      if (execBlocked) {
        noteEl.textContent = locked
          ? `${agentName} cannot be launched automatically while ORBITSCAN_ALLOW_CAD_CODE_EXEC=0 is set. Switch to a cloud or local HTTP provider, or ask your Studio admin to unlock local runs.`
          : `Local agent runs are off by default. Enable "Allow Local Agent Runs" above, or switch to a cloud/local API provider to continue.`;
        noteEl.hidden = false;
      } else if (needsKey) {
        noteEl.textContent =
          "This cloud provider has no saved API key yet — add one in Connect AI & CAD, or pick another provider.";
        noteEl.hidden = false;
      } else {
        noteEl.textContent = "";
        noteEl.hidden = true;
      }
    }
    return { execBlocked, locked, needsKey };
  }

  function renderChips(items) {
    const chipsEl = getEl(chipsId);
    if (!chipsEl) return;
    const cur = (getEl(modelId)?.value || "").trim().toLowerCase();
    const buttons = (Array.isArray(items) ? items : []).slice(0, 8).map((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cad-resume-chip";
      btn.dataset.modelId = item.id;
      btn.textContent = formatModelLabel(item.id, item.label) || item.label || item.id;
      const active = Boolean(cur) && item.id.toLowerCase() === cur;
      if (active) btn.classList?.add?.("active");
      if (typeof btn.setAttribute === "function") btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.addEventListener("click", () => {
        const inp = getEl(modelId);
        if (inp) inp.value = item.id;
        state.userEdited = true;
        clearError();
        syncChipSelection();
        syncButtonState();
      });
      return btn;
    });
    chipsEl.replaceChildren(...buttons);
  }

  function buildChoicesForMode(provId, rawChoices) {
    if (state.switchModel) {
      return rankResumeAlternateModels(provId, rawChoices, state.exhaustedProvider, state.exhaustedModel);
    }
    const merged = [];
    const seen = new Set();
    const add = (raw) => {
      const obj = typeof raw === "string" ? { id: raw, label: "" } : (raw && typeof raw === "object" ? raw : null);
      const id = String(obj?.id || "").trim();
      if (!id || seen.has(id.toLowerCase())) return;
      seen.add(id.toLowerCase());
      merged.push({ id, label: typeof obj.label === "string" ? obj.label : "" });
    };
    if (
      String(provId || "").toLowerCase() === String(state.exhaustedProvider || "").toLowerCase() &&
      state.exhaustedModel
    ) {
      add({ id: state.exhaustedModel, label: "" });
    }
    (Array.isArray(rawChoices) ? rawChoices : []).forEach(add);
    return merged;
  }

  function loadModels(provId, { preserveInput = false } = {}) {
    const seq = ++state.seq;
    const baseChoices = modelChoicesForFn(provId) || [];
    const apply = (choices, fromAsync) => {
      const ranked = buildChoicesForMode(provId, choices);
      const inp = getEl(modelId);
      if (inp && (!fromAsync || !state.userEdited)) {
        const cur = (inp.value || "").trim();
        const curIsExhausted =
          state.switchModel &&
          String(provId || "").toLowerCase() === String(state.exhaustedProvider || "").toLowerCase() &&
          Boolean(state.exhaustedModel) &&
          cur.toLowerCase() === String(state.exhaustedModel).trim().toLowerCase();
        if (!preserveInput || !cur || curIsExhausted) {
          inp.value = ranked[0]?.id || (state.switchModel ? "" : state.exhaustedModel);
        }
      }
      renderChips(ranked);
      syncButtonState();
    };
    apply(baseChoices, false);
    if (typeof fetchProviderModelsFn === "function") {
      Promise.resolve(fetchProviderModelsFn(provId))
        .then((entry) => {
          if (seq !== state.seq || !state.jobId) return;
          if ((getEl(providerId)?.value || "") !== provId) return;
          const merged = modelChoicesForFn(provId) || (Array.isArray(entry?.items) ? entry.items : baseChoices);
          apply(merged, true);
        })
        .catch(() => {});
    }
  }

  function configure(job, { exhaustedProvider = "", exhaustedModel = "", switchModel = true, prefillNote = "" } = {}) {
    if (!job) {
      reset();
      return;
    }
    const sameJob = state.jobId === job.id;
    const keepEdits = sameJob && state.userEdited;
    state.jobId = job.id;
    state.job = job;
    state.exhaustedProvider = String(exhaustedProvider || job.ai_provider || "").trim();
    state.exhaustedModel = String(exhaustedModel || job.model || "").trim();
    state.switchModel = Boolean(switchModel);
    state.userEdited = keepEdits;

    const providers = (getProviders ? getProviders() : CAD_RESUME_FALLBACK_PROVIDERS).filter(
      (p) => p && p.id && p.id !== "external_agent"
    );
    const provSel = getEl(providerId);
    const prevSelected = keepEdits ? provSel?.value || "" : "";
    const defaultProv =
      state.exhaustedProvider && providers.some((p) => p.id === state.exhaustedProvider)
        ? state.exhaustedProvider
        : providers[0]?.id || "";
    const chosenProv = prevSelected && providers.some((p) => p.id === prevSelected) ? prevSelected : defaultProv;

    if (provSel) {
      const opts = providers.map((p) => {
        const opt = document.createElement("option");
        opt.value = p.id;
        const missingKey = Boolean(providerNeedsKeyFn(p.id, ""));
        opt.textContent = missingKey ? `${p.name} (needs API key in Settings)` : p.name;
        return opt;
      });
      provSel.replaceChildren(...opts);
      provSel.value = chosenProv;
    }

    if (!sameJob) {
      clearError();
      const noteInp = getEl(noteId);
      if (noteInp) noteInp.value = prefillNote || "";
    } else if (prefillNote) {
      const noteInp = getEl(noteId);
      if (noteInp && !noteInp.value.trim()) noteInp.value = prefillNote;
    }

    loadModels(chosenProv, { preserveInput: keepEdits });
  }

  function reset() {
    state.jobId = null;
    state.job = null;
    state.exhaustedProvider = "";
    state.exhaustedModel = "";
    state.userEdited = false;
    state.submitting = false;
    state.seq += 1;
    getEl(chipsId)?.replaceChildren();
    clearError();
    const noteInp = getEl(noteId);
    if (noteInp) noteInp.value = "";
  }

  async function submit() {
    const job = state.job;
    if (!job || !job.id) return { ok: false };
    const provId = (getEl(providerId)?.value || "").trim();
    const model = (getEl(modelId)?.value || "").trim();
    const note = (getEl(noteId)?.value || "").trim();
    const errEl = getEl(errorId);

    if (!provId) {
      if (errEl) {
        errEl.textContent = "Choose a provider to continue.";
        errEl.hidden = false;
      }
      return { ok: false };
    }
    const { execBlocked } = syncButtonState();
    if (execBlocked) return { ok: false };

    clearError();
    state.submitting = true;
    syncButtonState();
    try {
      // Strictly { ai_provider, model, notes? } — NEVER api_key, base_url, or executable paths
      const body = { ai_provider: provId, model };
      if (note) body.notes = note;
      const res = await fetcher(`/api/cad-agent/jobs/${encodeURIComponent(job.id)}/resume`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (onForbidden(res)) return { ok: false };
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText || `HTTP ${res.status}` }));
        const msg = String(err?.detail || err?.error || res.statusText || `HTTP ${res.status}`);
        if (errEl) {
          errEl.textContent = msg;
          errEl.hidden = false;
        }
        toastFn("Could not continue rebuild", msg, "error");
        return { ok: false, error: msg };
      }
      const out = await res.json();
      clearError();
      const noteInp = getEl(noteId);
      if (noteInp) noteInp.value = "";
      state.userEdited = false;
      onResumed(out, { provId, model, job });
      const agentName = getAgentName ? getAgentName(out.ai_provider || provId) : out.ai_provider || provId;
      const switchedModel = out.model || model;
      toastFn(
        "Continuing CAD Rebuild",
        `Switched to ${agentName}${switchedModel ? ` (${switchedModel})` : ""} from your saved workspace.`,
        "ok"
      );
      return { ok: true, out };
    } catch (err) {
      const msg = String(err?.message || "Network error while resuming job.");
      if (errEl) {
        errEl.textContent = msg;
        errEl.hidden = false;
      }
      toastFn("Could not continue rebuild", msg, "error");
      return { ok: false, error: msg };
    } finally {
      state.submitting = false;
      syncButtonState();
    }
  }

  function bindEvents() {
    getEl(providerId)?.addEventListener("change", () => {
      const provId = getEl(providerId)?.value || "";
      state.userEdited = true;
      clearError();
      loadModels(provId, { preserveInput: false });
    });
    getEl(modelId)?.addEventListener("input", () => {
      state.userEdited = true;
      clearError();
      syncChipSelection();
      syncButtonState();
    });
    getEl(submitBtnId)?.addEventListener("click", (e) => {
      const target = e?.currentTarget;
      if (typeof withButtonBusyFn === "function" && target) {
        return withButtonBusyFn(target, "Continuing…", () => submit());
      }
      return submit();
    });
  }

  return {
    state,
    configure,
    reset,
    submit,
    syncButtonState,
    syncChipSelection,
    clearError,
    bindEvents,
  };
}
