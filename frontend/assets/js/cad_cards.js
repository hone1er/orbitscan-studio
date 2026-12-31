// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Unified Calm Next-Action Card driven purely by canonical `job.ui_state`, `job.capabilities`,
 * and `job.usage_telemetry`, plus reusable `createResumeSwitcher()` and Opt-In Auto-Fallback helpers.
 * Slice 3 cleanup: zero legacy client error-string regex heuristics; strictly zero innerHTML.
 */

import { escHtml, showToast } from "./dom.js";
import { formatModelLabel } from "./model_picker.js";

export const LOCAL_AGENT_PROVIDERS = new Set(["claude_code", "opencode", "t3_code"]);
export const LOCAL_HTTP_PROVIDERS = new Set(["ollama", "lmstudio", "llamacpp_vllm"]);
export const CAD_AGENT_NAMES = {
  claude_code: "Claude Code",
  t3_code: "T3 Code",
  opencode: "OpenCode",
  external_agent: "External MCP Agent",
  openai: "OpenAI",
  anthropic: "Anthropic Claude",
  google_gemini: "Google Gemini",
  openrouter: "OpenRouter",
  ollama: "Ollama",
  lmstudio: "LM Studio",
  llamacpp_vllm: "Local Server",
  custom_openai: "Custom Endpoint",
};

export const CAD_STAGE_LABELS = {
  queued: "Queued",
  inspect: "Triage & Spec",
  triage: "Triage & Spec",
  rebuild: "CAD Rebuild",
  audit: "QA & Deviation",
  review: "Independent Review",
  export: "Verified Export",
};

export const CAD_UI_STATES = [
  "queued",
  "running",
  "handoff_exec_consent",
  "usage_limit_paused",
  "failed_iteratable",
  "failed_stopped",
  "failed_setup",
  "completed",
];

export const CAD_HANDOFF_REASONS = {
  exec_consent_required: { badge: "NOT STARTED (CONSENT NEEDED)", cls: "b-warn" },
  external_mcp: { badge: "WAITING FOR MCP AGENT", cls: "b-a" },
  no_stl_output: { badge: "NO STL GENERATED", cls: "b-reject" },
  missing_api_key: { badge: "API KEY REQUIRED", cls: "b-warn" },
  adapter_requires_mcp: { badge: "MCP ADAPTER REQUIRED", cls: "b-warn" },
};

export const CAD_ACTIVE_STATUSES = new Set(["queued", "running", "waiting_input"]);
export const CAD_STILL_RUNNING_AFTER_S = 20;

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

export const AUTO_FALLBACK_PRIVACY_NOTICE =
  "Automatic fallback is OFF by default. If enabled, a rate-limited job may automatically send your scan renders and photos to the next configured provider on your allowlist without asking first, and may incur API charges on that provider.";

export function extStatusBadgeClass(status) {
  const s = String(status || "").toLowerCase();
  if (["done", "complete", "completed", "success", "ready"].includes(s)) return "b-pass";
  if (
    ["need_help", "needs_input", "waiting", "waiting_input", "waiting_for_agent", "handoff_ready", "handoff", "paused"].includes(
      s
    )
  ) {
    return "b-warn";
  }
  if (["error", "failed", "aborted", "cancelled"].includes(s)) return "b-reject";
  return "b-a";
}

/** Structured-only usage-limit pause detection (zero client error-string regexes). */
export function isCadUsageLimitPaused(job) {
  if (!job || typeof job !== "object") return false;
  const uiState = String(job.ui_state || "").trim().toLowerCase();
  if (uiState === "usage_limit_paused") return true;
  const st = String(job.status || "").toLowerCase();
  const reason = String(job.pause_reason || "").toLowerCase();
  if (st === "paused" && reason === "usage_limit") return true;
  if ((st === "paused" || st === "failed") && job.usage_limit && typeof job.usage_limit === "object") {
    return true;
  }
  return false;
}

export function cadHandoffReason(job, { codeExecEnabled = false } = {}) {
  if (isCadUsageLimitPaused(job)) return "";
  const uiState = String(job?.ui_state || "").trim().toLowerCase();
  if (uiState === "handoff_exec_consent") return "exec_consent_required";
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
  const uiState = String(job?.ui_state || "").trim().toLowerCase();
  if (uiState === "running" || uiState === "queued") return true;
  const st = String(job?.status || "").toLowerCase();
  return st === "running" || (job?.process_alive === true && CAD_ACTIVE_STATUSES.has(st));
}

/** Resolve canonical `job.ui_state` directly from backend or structured fields (never error regexes). */
export function resolveJobUiState(job, { codeExecEnabled = false } = {}) {
  if (!job || typeof job !== "object") return "unknown";
  if (typeof job.ui_state === "string" && job.ui_state.trim()) {
    return job.ui_state.trim();
  }
  if (isCadUsageLimitPaused(job)) return "usage_limit_paused";
  const st = String(job.status || "").toLowerCase();
  if (st === "queued") return "queued";
  if (st === "running" || st === "waiting_input") return "running";
  if (st === "handoff_ready" || st === "waiting_for_agent") {
    return cadHandoffReason(job, { codeExecEnabled }) === "exec_consent_required"
      ? "handoff_exec_consent"
      : "handoff_exec_consent";
  }
  if (st === "completed") {
    if (job.promoted === false) return "failed_iteratable";
    return "completed";
  }
  if (st === "cancelled" || st === "aborted" || st === "stopped") return "failed_stopped";
  if (st === "failed") {
    const fg = job.failure_guidance && typeof job.failure_guidance === "object" ? job.failure_guidance : null;
    if (fg?.needs_setup || fg?.category === "auth_or_config") return "failed_setup";
    if (
      fg?.can_iterate_cad ||
      fg?.category === "qa_deviation" ||
      fg?.category === "qa_not_watertight" ||
      fg?.category === "qa_unprintable" ||
      job.deviation
    ) {
      return "failed_iteratable";
    }
    return "failed_stopped";
  }
  return st || "unknown";
}

/** Merge backend `job.capabilities` with safe structured defaults. */
export function resolveJobCapabilities(
  job,
  { codeExecEnabled = false, codeExecSource = "", hasRawScan = false, hasStep = false } = {}
) {
  const cap = job?.capabilities && typeof job.capabilities === "object" ? job.capabilities : {};
  const uiState = resolveJobUiState(job, { codeExecEnabled });
  const envDisabled =
    cap.exec_consent_env_disabled != null
      ? Boolean(cap.exec_consent_env_disabled)
      : codeExecSource === "env_disabled";
  return {
    can_resume:
      cap.can_resume != null
        ? Boolean(cap.can_resume)
        : uiState === "usage_limit_paused" || Boolean(job?.can_resume),
    can_annotate:
      cap.can_annotate != null
        ? Boolean(cap.can_annotate)
        : uiState === "failed_iteratable" || uiState === "completed",
    can_open_slicer: cap.can_open_slicer != null ? Boolean(cap.can_open_slicer) : uiState === "completed",
    can_download_step:
      cap.can_download_step != null
        ? Boolean(cap.can_download_step)
        : Boolean(hasStep || (Array.isArray(job?.artifacts) && job.artifacts.some((a) => /\.step$/i.test(String(a?.name || ""))))),
    can_allow_exec: cap.can_allow_exec != null ? Boolean(cap.can_allow_exec) : !envDisabled,
    exec_consent_env_disabled: envDisabled,
    has_raw_scan: cap.has_raw_scan != null ? Boolean(cap.has_raw_scan) : Boolean(hasRawScan),
  };
}

export function formatElapsedCompact(seconds) {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s < 0) return "";
  const total = Math.round(s);
  if (total < 60) return `${total} s`;
  const mins = Math.floor(total / 60);
  const rem = total % 60;
  return `${mins}m ${String(rem).padStart(2, "0")}s`;
}

export function formatTokensCompact(tokens) {
  const n = Number(tokens);
  if (!Number.isFinite(n) || n <= 0) return "";
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k tok`;
  return `${Math.round(n)} tok`;
}

/**
 * Format compact token / latency / cost pill text from `job.usage_telemetry`.
 * STRICT RULE: Never fabricates `$` estimates when `cost_source` is unavailable or `cost_usd` is missing.
 */
export function formatUsageTelemetryPill(job) {
  if (!job || typeof job !== "object") return "";
  const tel = job.usage_telemetry && typeof job.usage_telemetry === "object" ? job.usage_telemetry : null;
  const parts = [];

  const totalTokens = tel
    ? Number(tel.total_tokens ?? (Number(tel.input_tokens || 0) + Number(tel.output_tokens || 0)))
    : 0;
  const tokStr = formatTokensCompact(totalTokens);
  if (tokStr) parts.push(tokStr);

  const elapsed = tel && tel.elapsed_seconds != null ? tel.elapsed_seconds : job.elapsed_seconds;
  const elapsedStr = formatElapsedCompact(elapsed);
  if (elapsedStr) parts.push(elapsedStr);

  const costSource = String(tel?.cost_source || "").toLowerCase();
  if (costSource === "estimated_usd" && tel && tel.cost_usd != null && Number.isFinite(Number(tel.cost_usd))) {
    parts.push(`~$${Number(tel.cost_usd).toFixed(2)}`);
  } else if (costSource === "local_free") {
    parts.push("Local ($0)");
  }
  // When cost_source is "unavailable" or absent: NEVER fabricate a "$" amount!
  return parts.join(" · ");
}

/** Rank alternate models for resuming after a usage limit or failure, never pre-picking the exhausted model. */
export function rankResumeAlternateModels(provId, rawChoices, exhaustedProvider, exhaustedModel) {
  const pid = String(provId || "").toLowerCase();
  const exProv = String(exhaustedProvider || "").toLowerCase();
  const exModel = String(exhaustedModel || "").trim().toLowerCase();
  const seen = new Set();
  const items = [];
  (Array.isArray(rawChoices) ? rawChoices : []).forEach((raw) => {
    const obj = typeof raw === "string" ? { id: raw, label: "" } : raw && typeof raw === "object" ? raw : null;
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

/**
 * Resolve backend `failure_guidance` verbatim, or derive structured fallback solely from
 * canonical fields (`job.ui_state`, `job.deviation`, `job.printability`) — zero error-string regexes.
 */
export function resolveCadFailureGuidance(job, { hasDraftStl = false } = {}) {
  const raw = job?.failure_guidance;
  if (
    raw &&
    typeof raw === "object" &&
    typeof raw.headline === "string" &&
    raw.headline.trim() &&
    typeof raw.explanation === "string" &&
    raw.explanation.trim()
  ) {
    const steps = Array.isArray(raw.steps) ? raw.steps.map((s) => String(s || "").trim()).filter(Boolean) : [];
    const worstFaces = Array.isArray(raw.worst_faces)
      ? raw.worst_faces
          .filter((f) => f && typeof f === "object" && Number.isFinite(Number(f.mm)))
          .map((f) => ({ face: String(f.face || ""), label: String(f.label || f.face || ""), mm: Number(f.mm) }))
      : extractWorstFacesFromJob(job);
    return {
      category: String(raw.category || "generic_error"),
      badge: String(
        raw.badge ||
          (raw.can_iterate_cad ? "NEEDS ITERATION" : raw.needs_setup ? "NEEDS SETUP" : "STOPPED — CAN CONTINUE")
      ),
      headline: raw.headline.trim(),
      summary: String(raw.summary || raw.explanation).trim().slice(0, 420),
      explanation: raw.explanation.trim().slice(0, 420),
      steps: steps.length
        ? steps
        : ["Review the details below and choose an action to continue from your saved workspace."],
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

  const dev = job?.deviation && typeof job.deviation === "object" ? job.deviation : null;
  const qa = job?.printability && typeof job.printability === "object" ? job.printability : null;
  const worstFaces = extractWorstFacesFromJob(job);
  const arts = Array.isArray(job?.artifacts) ? job.artifacts : [];
  const hasDraft =
    Boolean(hasDraftStl) ||
    Boolean(job?.rebuilt_stl_url) ||
    arts.some((a) => /rebuilt_cad_mm\.stl$/i.test(String(a?.name || ""))) ||
    Boolean(dev);
  const facePrefill = worstFaces.length
    ? `Refine the draft CAD to tighten fit on ${worstFaces
        .map((f) => `${f.label} (${f.mm.toFixed(2)} mm off)`)
        .join(", ")} while keeping the other faces aligned to the scan.`
    : "Tighten the draft CAD contour and feature alignment so it closely matches the scan comparison views.";

  const uiState = resolveJobUiState(job);
  if (uiState === "failed_setup") {
    return {
      category: "auth_or_config",
      badge: "NEEDS SETUP",
      headline: "AI or CAD tool could not start",
      summary: "Check your AI provider key, local execution consent, or CAD adapter in Connect AI & CAD.",
      explanation: "Check your AI provider key, local execution consent, or CAD adapter in Connect AI & CAD.",
      steps: ["Open AI & CAD Setup to verify your provider configuration.", "Retry once configured."],
      can_iterate_cad: false,
      can_resume_workspace: true,
      needs_setup: true,
      has_draft_cad: hasDraft,
      recommended_action: "open_settings",
      prefill_note: "",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }
  if (qa && qa.watertight === false) {
    return {
      category: "qa_not_watertight",
      badge: "NEEDS ITERATION",
      headline: "Draft CAD has open edges — needs a watertight solid pass",
      summary: "The draft mesh is not watertight yet. Request a refinement pass to close open edges.",
      explanation: "The draft mesh is not watertight yet. Request a refinement pass to close open edges.",
      steps: ["Refine missed areas or add notes to enforce watertight solid unions."],
      can_iterate_cad: hasDraft,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: hasDraft,
      recommended_action: "refine_with_notes",
      prefill_note: "Repair open/non-manifold edges so the exported CAD solid is strictly watertight.",
      worst_faces: worstFaces,
      workspace_file_count: 0,
    };
  }
  if (dev && String(dev.grade || "").toUpperCase() === "FAIL") {
    return {
      category: "qa_deviation",
      badge: "NEEDS ITERATION",
      headline: "Draft CAD built — needs one more pass to match the scan",
      summary: "Your draft CAD drifted from the scan on one or more faces. Mark the missed areas for a targeted pass.",
      explanation:
        "Your draft CAD drifted from the scan on one or more faces. Mark the missed areas for a targeted pass.",
      steps: ["Open Refine Missed Areas to mark drifted contours and continue from this draft."],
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

  return {
    category: "generic_error",
    badge: hasDraft ? "NEEDS ITERATION" : "STOPPED — CAN CONTINUE",
    headline: hasDraft
      ? "Draft CAD needs another pass before export"
      : "CAD rebuild stopped — your workspace is saved",
    summary: "Your scan and job workspace are intact. Review technical details or start a fresh pass.",
    explanation: "Your scan and job workspace are intact. Review technical details or start a fresh pass.",
    steps: ["Review Technical Details & Logs below or start a new rebuild."],
    can_iterate_cad: hasDraft,
    can_resume_workspace: true,
    needs_setup: false,
    has_draft_cad: hasDraft,
    recommended_action: hasDraft ? "refine_with_notes" : "retry_fresh",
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
  if (st === "completed" && job.qa_overridden === true) return { cls: "b-pass", text: "PASS (QA OVERRIDE)" };
  if (st === "completed" && job.promoted === false) return { cls: "b-reject", text: "QA HELD (FAIL)" };
  if (st === "failed") {
    const guidance = resolveCadFailureGuidance(job);
    return { cls: "b-warn", text: guidance.badge || "STOPPED — CAN CONTINUE" };
  }
  if (isCadJobLive(job)) return { cls: "b-pass", text: "RUNNING LIVE" };
  return { cls: extStatusBadgeClass(job?.status), text: String(job?.status || "running").toUpperCase() };
}

/**
 * Pure Calm Next-Action Card view-model matching wave5_ux_spec.md §3 verbatim for all 8
 * canonical `job.ui_state` values plus safe unknown-state fallback.
 */
export function buildNextActionCardSpec(job, ctx = {}) {
  const uiState = resolveJobUiState(job, ctx);
  const capabilities = resolveJobCapabilities(job, ctx);
  const telemetryText = formatUsageTelemetryPill(job);
  const fg = resolveCadFailureGuidance(job, ctx);
  const dev = job?.deviation && typeof job.deviation === "object" ? job.deviation : null;
  const p95Num = dev && dev.p95_mm != null && Number.isFinite(Number(dev.p95_mm)) ? Number(dev.p95_mm) : null;
  const p95Text = p95Num !== null ? p95Num.toFixed(2) : "";
  const extentsText = ctx.extentsText || "";
  const providerName =
    CAD_AGENT_NAMES[job?.usage_limit?.provider || job?.ai_provider] ||
    job?.usage_limit?.provider ||
    job?.ai_provider ||
    "AI provider";
  const stageRaw = String(job?.stage || "rebuild").toLowerCase();
  const stageLabel = CAD_STAGE_LABELS[stageRaw] || job?.stage || "CAD Rebuild";
  const elapsedLabel = formatElapsedCompact(job?.elapsed_seconds ?? job?.usage_telemetry?.elapsed_seconds) || "0 s";
  const pos = Number.isFinite(Number(job?.queue_position)) && Number(job.queue_position) > 0 ? Number(job.queue_position) : 1;

  const techDetails = {
    jobId: String(job?.id || ""),
    stage: String(job?.stage || ""),
    uiState,
    category: String(job?.failure_guidance?.category || fg.category || ""),
    revisionCount: Number(job?.revision_count ?? job?.resume_count ?? 0),
    error: String(job?.error || ""),
    log: Array.isArray(job?.log) ? job.log.join("\n") : String(job?.log || ""),
  };

  if (String(job?.status || "").toLowerCase() === "waiting_input" && job?.pending_question) {
    return {
      uiState,
      borderVar: "var(--amber)",
      badgeCls: "b-warn",
      badgeText: "Input Needed",
      title: "Agent needs your answer",
      body: String(job.pending_question),
      primaryCta: { id: "reply_in_chat", label: "Reply in Agent Chat →", cls: "sm primary" },
      secondaryCta: null,
      showProgress: false,
      showResumeSwitcher: false,
      telemetryText,
      capabilities,
      techDetails,
    };
  }

  switch (uiState) {
    case "queued":
      return {
        uiState,
        borderVar: "var(--cyan)",
        badgeCls: "b-a",
        badgeText: "Queued",
        title: "Waiting for heavy-job queue",
        body: `Position #${pos} behind another active build on your Mac.`,
        primaryCta: { id: "cancel", label: "Cancel", cls: "sm ghost" },
        secondaryCta: null,
        showProgress: false,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    case "running":
      return {
        uiState,
        borderVar: "var(--cyan)",
        badgeCls: "b-a",
        badgeText: "Running",
        title: `${stageLabel} (${elapsedLabel})`,
        body: String(job?.latest_activity || "Rebuilding parametric geometry…"),
        primaryCta: { id: "stop", label: "Stop Rebuild", cls: "sm ghost" },
        secondaryCta: null,
        showProgress: true,
        progressPct: Number.isFinite(Number(job?.progress)) ? Math.max(4, Math.min(100, Number(job.progress))) : 35,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    case "handoff_exec_consent":
      return {
        uiState,
        borderVar: "var(--amber)",
        badgeCls: "b-warn",
        badgeText: "Approval Needed",
        title: "Allow local CAD script execution?",
        body: "This step runs generated CAD code locally on your Mac (sandboxed, no network).",
        primaryCta: {
          id: "allow_exec",
          label: "Allow & Continue",
          cls: "sm primary",
          disabled: Boolean(capabilities.exec_consent_env_disabled),
        },
        secondaryCta: { id: "run_mcp", label: "Run Manually (MCP)", cls: "sm ghost" },
        showProgress: false,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    case "usage_limit_paused":
      return {
        uiState,
        borderVar: "var(--amber)",
        badgeCls: "b-warn",
        badgeText: "Paused · Limit",
        title: `${providerName} hit its usage limit`,
        body: "Your progress is saved. Switch to another model below to continue from the last checkpoint.",
        primaryCta: null, // Rendered via inline createResumeSwitcher() submit button (data-testid="cad-resume-submit")
        secondaryCta: { id: "retry_later", label: "Retry Later", cls: "sm ghost" },
        showProgress: false,
        showResumeSwitcher: true,
        telemetryText,
        capabilities,
        techDetails,
      };
    case "failed_iteratable": {
      const summary = String(job?.failure_guidance?.summary || job?.failure_guidance?.explanation || fg.summary || "");
      return {
        uiState,
        borderVar: "var(--amber)",
        badgeCls: "b-warn",
        badgeText: "Needs Refinement",
        title: p95Text ? `Shape drifted from scan (${p95Text} mm p95)` : "Shape drifted from scan",
        body: `${summary} Your raw scan is untouched and still printable.`.trim(),
        primaryCta: { id: "refine_missed", label: "✏️ Refine Missed Areas", cls: "sm amber" },
        secondaryCta: capabilities.has_raw_scan !== false
          ? { id: "print_raw_scan", label: "Print Raw Scan", cls: "sm emerald" }
          : null,
        showProgress: false,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    }
    case "failed_stopped": {
      const isFailed = String(job?.status || "").toLowerCase() === "failed";
      const title = isFailed && fg.headline ? fg.headline : "CAD rebuild stopped";
      const body = isFailed && fg.summary
        ? fg.summary
        : "Stopped before finishing. Your scan and previous accepted CAD (if any) are unchanged.";
      return {
        uiState,
        borderVar: "var(--muted)",
        badgeCls: "b-muted",
        badgeText: "Stopped",
        title,
        body,
        primaryCta: { id: "start_new", label: "↻ Restart Rebuild", cls: "sm primary" },
        secondaryCta: null,
        showProgress: false,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    }
    case "failed_setup": {
      const title = String(job?.failure_guidance?.title || job?.failure_guidance?.headline || "AI or CAD tool could not start");
      const summary = String(job?.failure_guidance?.summary || job?.failure_guidance?.explanation || fg.summary || "");
      return {
        uiState,
        borderVar: "var(--red)",
        badgeCls: "b-fail",
        badgeText: "Setup Issue",
        title,
        body: summary,
        primaryCta: { id: "open_setup", label: "Open AI & CAD Setup", cls: "sm primary" },
        secondaryCta: { id: "retry", label: "↻ Restart Rebuild", cls: "sm emerald" },
        showProgress: false,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    }
    case "completed": {
      const primary = capabilities.can_open_slicer
        ? { id: "open_slicer", label: "Open in Slicer", cls: "sm emerald" }
        : { id: "download_step", label: "Download STEP/3MF", cls: "sm emerald" };
      const isOverride = job?.qa_overridden === true;
      return {
        uiState,
        borderVar: "var(--green)",
        badgeCls: "b-pass",
        badgeText: isOverride ? "Ready · QA Override" : "Ready",
        title: isOverride
          ? "Rebuilt CAD accepted (QA override)"
          : (p95Text ? `Rebuilt CAD ready (${p95Text} mm p95)` : "Rebuilt CAD ready"),
        body: isOverride
          ? `Accepted by user override${p95Text ? ` (raw scan ${p95Text} mm p95)` : ""}${extentsText ? ` · ${extentsText}` : ""}. Review in 3D or send straight to your slicer.`
          : `Watertight solid verified${extentsText ? ` · ${extentsText}` : ""}. Review in 3D or send straight to your slicer.`,
        primaryCta: primary,
        secondaryCta: capabilities.can_annotate !== false
          ? { id: "request_changes", label: "✏️ Request Changes", cls: "sm ghost" }
          : null,
        showProgress: false,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    }
    default: {
      const rawStatus = String(job?.ui_state || job?.status || "unknown");
      return {
        uiState: rawStatus,
        borderVar: "var(--border-hi)",
        badgeCls: "b-muted",
        badgeText: rawStatus,
        title: `CAD job status: ${rawStatus}`,
        body: "Unrecognized state from Studio. Refresh or check technical details below.",
        primaryCta: { id: "refresh", label: "Refresh Status", cls: "sm ghost" },
        secondaryCta: null,
        showProgress: false,
        showResumeSwitcher: false,
        telemetryText,
        capabilities,
        techDetails,
      };
    }
  }
}

/** What each next-action card shows now: card element -> { key, head, job, spec, onAction }. */
const renderedNextActionCards = new WeakMap();

/**
 * Render the single mutually exclusive Calm Next-Action Card strictly with createElement + textContent.
 * Zero innerHTML. Preserves `resumeSlotEl` in-place when `showResumeSwitcher` is true.
 * Status polls call this often. When nothing visible changed, the same elements stay in place, so a
 * button is never swapped out under a finger and an opened "Technical Details" stays open.
 */
export function renderCadNextActionCard(cardEl, job, { resumeSlotEl = null, onAction = null, doc = document, ...ctx } = {}) {
  if (!cardEl) return null;
  if (!job) {
    cardEl.hidden = true;
    return null;
  }
  const spec = buildNextActionCardSpec(job, ctx);
  cardEl.hidden = false;
  cardEl.style.borderLeftColor = spec.borderVar;
  cardEl.dataset.uiState = spec.uiState;

  const key = JSON.stringify(spec);
  const shown = renderedNextActionCards.get(cardEl);
  const slotInPlace = !spec.showResumeSwitcher || !resumeSlotEl || resumeSlotEl.parentNode === cardEl;
  if (shown && shown.key === key && slotInPlace && cardEl.firstElementChild === shown.head) {
    Object.assign(shown, { job, spec, onAction });
    if (resumeSlotEl) resumeSlotEl.hidden = !spec.showResumeSwitcher;
    return spec;
  }

  const head = doc.createElement("div");
  head.className = "cad-next-head";
  // Buttons read the job from here, so a card that stays in place still acts on the newest one
  const current = { key, head, job, spec, onAction };

  const headLeft = doc.createElement("div");
  headLeft.className = "cad-next-head-left";
  const badge = doc.createElement("span");
  badge.className = `badge ${spec.badgeCls}`;
  badge.textContent = spec.badgeText;
  const titleEl = doc.createElement("div");
  titleEl.className = "cad-next-title";
  titleEl.textContent = spec.title;
  headLeft.appendChild(badge);
  headLeft.appendChild(titleEl);
  head.appendChild(headLeft);

  if (spec.telemetryText) {
    const costPill = doc.createElement("span");
    costPill.id = "cadCostSummaryPill";
    costPill.className = "badge b-muted cad-cost-pill";
    costPill.textContent = spec.telemetryText;
    head.appendChild(costPill);
  }

  const bodyEl = doc.createElement("div");
  bodyEl.className = "cad-next-body";
  bodyEl.textContent = spec.body;

  const children = [head, bodyEl];

  if (spec.showProgress) {
    const barWrap = doc.createElement("div");
    barWrap.className = "cad-next-progress";
    const fill = doc.createElement("div");
    fill.className = "cad-next-progress-fill";
    fill.style.width = `${spec.progressPct || 35}%`;
    barWrap.appendChild(fill);
    children.push(barWrap);
  }

  if (spec.showResumeSwitcher && resumeSlotEl) {
    resumeSlotEl.hidden = false;
    children.push(resumeSlotEl);
  } else if (resumeSlotEl) {
    resumeSlotEl.hidden = true;
  }

  if (spec.primaryCta || spec.secondaryCta) {
    const actionsRow = doc.createElement("div");
    actionsRow.className = "cad-next-actions";
    if (spec.primaryCta) {
      const btn = doc.createElement("button");
      btn.type = "button";
      btn.className = spec.primaryCta.cls;
      btn.textContent = spec.primaryCta.label;
      if (spec.primaryCta.disabled) btn.disabled = true;
      btn.dataset.action = spec.primaryCta.id;
      btn.addEventListener("click", () => current.onAction?.(current.spec.primaryCta.id, current.job, current.spec));
      actionsRow.appendChild(btn);
    }
    if (spec.secondaryCta) {
      const btn2 = doc.createElement("button");
      btn2.type = "button";
      btn2.className = spec.secondaryCta.cls;
      btn2.textContent = spec.secondaryCta.label;
      btn2.dataset.action = spec.secondaryCta.id;
      btn2.addEventListener("click", () => current.onAction?.(current.spec.secondaryCta.id, current.job, current.spec));
      actionsRow.appendChild(btn2);
    }
    children.push(actionsRow);
  }

  // Collapsible Technical Details & Logs (collapsed by default)
  const details = doc.createElement("details");
  details.className = "drawer subtle cad-next-tech";
  const summary = doc.createElement("summary");
  summary.textContent = "Technical Details & Logs";
  details.appendChild(summary);

  const techBody = doc.createElement("div");
  techBody.className = "cad-next-tech-body";
  const metaRows = [
    ["job_id", spec.techDetails.jobId],
    ["stage", spec.techDetails.stage],
    ["ui_state", spec.techDetails.uiState],
    ["category", spec.techDetails.category],
    ["revision_count", String(spec.techDetails.revisionCount)],
  ].filter(([, v]) => v);
  const metaLine = doc.createElement("div");
  metaLine.className = "cad-next-tech-meta";
  metaLine.textContent = metaRows.map(([k, v]) => `${k}=${v}`).join(" · ");
  techBody.appendChild(metaLine);

  if (spec.techDetails.error) {
    const errPre = doc.createElement("pre");
    errPre.className = "cad-tech-error";
    errPre.textContent = spec.techDetails.error;
    techBody.appendChild(errPre);
  }
  const logPre = doc.createElement("pre");
  logPre.className = "cad-tech-log";
  logPre.textContent = spec.techDetails.log || "No log lines yet.";
  techBody.appendChild(logPre);

  details.appendChild(techBody);
  children.push(details);

  cardEl.replaceChildren(...children);
  renderedNextActionCards.set(cardEl, current);
  return spec;
}

/** Opt-In Automatic Fallback Allowlist helpers (strictly OFF by default). */
export function normalizeAutoFallbackConfig(cfg) {
  const c = cfg && typeof cfg === "object" ? cfg : {};
  const list = Array.isArray(c.auto_fallback_allowlist)
    ? c.auto_fallback_allowlist
        .filter((x) => x && typeof x === "object" && String(x.provider || "").trim())
        .map((x) => ({
          provider: String(x.provider).trim(),
          model: String(x.model || "").trim(),
        }))
    : [];
  const maxUsd = Number(c.auto_fallback_max_usd);
  return {
    allow_auto_fallback: c.allow_auto_fallback === true,
    auto_fallback_allowlist: list,
    auto_fallback_max_usd: Number.isFinite(maxUsd) && maxUsd > 0 ? maxUsd : 1.0,
  };
}

/** Return ONLY configured providers eligible for opt-in fallback allowlist (never unconfigured providers). */
export function filterConfiguredFallbackCandidates(providers, config) {
  const list = Array.isArray(providers) ? providers : [];
  const cfg = config && typeof config === "object" ? config : {};
  return list
    .filter((p) => {
      if (!p || !p.id || p.id === "external_agent") return false;
      if (p.requires_api_key) {
        return Boolean(p.api_key_configured || (cfg.ai_provider === p.id && cfg.api_key_configured));
      }
      if (LOCAL_AGENT_PROVIDERS.has(p.id)) {
        return Boolean(p.available !== false && cfg.code_exec_enabled);
      }
      return p.available !== false;
    })
    .map((p) => ({
      provider: p.id,
      name: p.name || CAD_AGENT_NAMES[p.id] || p.id,
      model: p.default_model || (Array.isArray(p.models) && p.models[0]) || "",
    }));
}

export function reorderFallbackAllowlist(list, index, delta) {
  const arr = Array.isArray(list) ? list.slice() : [];
  const target = index + delta;
  if (index < 0 || index >= arr.length || target < 0 || target >= arr.length) return arr;
  const tmp = arr[index];
  arr[index] = arr[target];
  arr[target] = tmp;
  return arr;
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
  if (job?.qa_overridden === true) {
    parts.push(`<span style="color:#34d399;"><b>Approved (QA Override)</b></span>`);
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
 * Reusable resume/model switcher controller shared by #cadNextActionCard (usage_limit_paused),
 * #cadUsageLimitCard, and #cadFailedBox.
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
      const obj = typeof raw === "string" ? { id: raw, label: "" } : raw && typeof raw === "object" ? raw : null;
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
