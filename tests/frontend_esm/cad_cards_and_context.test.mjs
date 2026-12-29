// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import * as cadCardsNs from "../../frontend/assets/js/cad_cards.js";
import {
  CAD_UI_STATES,
  isCadUsageLimitPaused,
  cadHandoffReason,
  isUnstartedCadJob,
  cadJobBadge,
  resolveJobUiState,
  rankResumeAlternateModels,
  resolveCadFailureGuidance,
  formatUsageTelemetryPill,
  buildNextActionCardSpec,
  renderCadNextActionCard,
  normalizeAutoFallbackConfig,
  filterConfiguredFallbackCandidates,
  reorderFallbackAllowlist,
  createResumeSwitcher,
} from "../../frontend/assets/js/cad_cards.js";

import {
  isFormDirty,
  shouldSkipPoll,
  handleCadJobUpdatedEvent,
  getCadContinuationTarget,
  validateMeasurementRows,
  canOverrideCadQaGate,
  summarizePerFaceAccuracy,
  CAD_DISCONNECTED_FALLBACK_POLL_MS,
} from "../../frontend/assets/js/cad_context.js";

function createMinimalDom(ids = []) {
  const byId = new Map();
  class FakeClassList {
    constructor() {
      this._set = new Set();
    }
    add(...c) {
      c.forEach((x) => x && this._set.add(x));
    }
    remove(...c) {
      c.forEach((x) => this._set.delete(x));
    }
    contains(x) {
      return this._set.has(x);
    }
  }
  class FakeEl {
    constructor(tag, id = "") {
      this.tagName = String(tag).toUpperCase();
      this.id = id;
      this.className = "";
      this.type = "";
      this.value = "";
      this.hidden = false;
      this.disabled = false;
      this.dataset = {};
      this.style = {};
      this.attributes = Object.create(null);
      this.children = [];
      this._textContent = "";
      this.classList = new FakeClassList();
      this._listeners = new Map();
    }
    get textContent() {
      if (this.children.length) return this.children.map((c) => c.textContent).join("");
      return this._textContent;
    }
    set textContent(v) {
      this.children = [];
      this._textContent = String(v ?? "");
    }
    set innerHTML(_v) {
      throw new Error("innerHTML assignment forbidden");
    }
    setAttribute(k, v) {
      this.attributes[k] = String(v);
    }
    getAttribute(k) {
      return this.attributes[k] ?? null;
    }
    get firstElementChild() {
      return this.children[0] || null;
    }
    appendChild(child) {
      this.children.push(child);
      return child;
    }
    replaceChildren(...nodes) {
      this.children = [...nodes];
      this._textContent = "";
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    click() {
      const list = this._listeners.get("click") || [];
      for (const fn of list) fn({ type: "click", currentTarget: this, target: this });
    }
    querySelectorAll(pred) {
      const out = [];
      const walk = (node) => {
        if (pred(node)) out.push(node);
        for (const c of node.children || []) walk(c);
      };
      walk(this);
      return out;
    }
  }

  for (const id of ids) {
    byId.set(id, new FakeEl("div", id));
  }

  return {
    byId,
    document: {
      getElementById: (id) => byId.get(id) || null,
      createElement: (tag) => new FakeEl(tag),
    },
  };
}

describe("cad_cards.js", () => {
  it("Slice 3 cleanup: legacy CAD_USAGE_LIMIT_RE is removed and detection is strictly structured", () => {
    assert.equal("CAD_USAGE_LIMIT_RE" in cadCardsNs, false);

    // Non-structured error text must NOT be guessed by client regex heuristics
    assert.equal(isCadUsageLimitPaused(null), false);
    assert.equal(isCadUsageLimitPaused({ status: "paused", pause_reason: "user" }), false);
    assert.equal(isCadUsageLimitPaused({ status: "failed", error: "HTTP 429" }), false);
    assert.equal(isCadUsageLimitPaused({ status: "failed", error: "HTTP 429 rate limit exceeded" }), false);
    assert.equal(
      isCadUsageLimitPaused({ status: "failed", error: "You hit your 5-hour limit; resets 4:30 pm" }),
      false
    );
    assert.equal(isCadUsageLimitPaused({ status: "failed", error: "syntax error in OpenSCAD script" }), false);
    assert.equal(isCadUsageLimitPaused({ status: "running", error: "429" }), false);

    // Structured fields ARE detected cleanly
    assert.equal(isCadUsageLimitPaused({ ui_state: "usage_limit_paused" }), true);
    assert.equal(isCadUsageLimitPaused({ status: "paused", pause_reason: "usage_limit" }), true);
    assert.equal(isCadUsageLimitPaused({ status: "failed", usage_limit: { window: "5h" } }), true);
    assert.equal(isCadUsageLimitPaused({ status: "paused", usage_limit: { provider: "openai" } }), true);
  });

  it("cadHandoffReason distinguishes consent-needed, external MCP, explicit reason, and usage limit", () => {
    assert.equal(cadHandoffReason({ status: "paused", pause_reason: "usage_limit" }), "");
    assert.equal(cadHandoffReason({ status: "running" }), "");
    assert.equal(
      cadHandoffReason({ status: "handoff_ready", handoff_reason: "no_stl_output" }),
      "no_stl_output"
    );
    assert.equal(
      cadHandoffReason({ status: "handoff_ready", ai_provider: "claude_code" }, { codeExecEnabled: false }),
      "exec_consent_required"
    );
    assert.equal(
      cadHandoffReason({ status: "handoff_ready", ai_provider: "claude_code" }, { codeExecEnabled: true }),
      "external_mcp"
    );
    assert.equal(
      cadHandoffReason({ status: "waiting_for_agent", ai_provider: "external_agent" }),
      "external_mcp"
    );
  });

  it("isUnstartedCadJob detects unstarted consent-gated and empty handoff_ready jobs", () => {
    assert.equal(isUnstartedCadJob(null), false);
    assert.equal(
      isUnstartedCadJob({ status: "handoff_ready", ai_provider: "t3_code" }, { codeExecEnabled: false }),
      true
    );
    assert.equal(isUnstartedCadJob({ status: "handoff_ready" }), true);
    assert.equal(
      isUnstartedCadJob({ status: "handoff_ready", deviation: { p95_mm: 0.4 } }),
      false
    );
    assert.equal(
      isUnstartedCadJob({ status: "handoff_ready" }, { stlUrl: "/api/stl/1" }),
      false
    );
    assert.equal(isUnstartedCadJob({ status: "completed" }), false);
  });

  it("cadJobBadge returns expected labels for usage-limit, QA held, qa_deviation, auth_or_config", () => {
    assert.deepEqual(cadJobBadge({ status: "paused", pause_reason: "usage_limit" }), {
      cls: "b-warn",
      text: "USAGE LIMIT — PAUSED",
    });
    assert.deepEqual(cadJobBadge({ status: "completed", promoted: false }), {
      cls: "b-reject",
      text: "QA HELD (FAIL)",
    });
    assert.deepEqual(
      cadJobBadge({ status: "failed", deviation: { grade: "FAIL", p95_mm: 2.3 } }),
      { cls: "b-warn", text: "NEEDS ITERATION" }
    );
    assert.deepEqual(
      cadJobBadge({
        status: "failed",
        failure_guidance: {
          category: "auth_or_config",
          badge: "NEEDS SETUP",
          headline: "API key missing",
          explanation: "Add your API key in settings.",
          needs_setup: true,
        },
      }),
      { cls: "b-warn", text: "NEEDS SETUP" }
    );
    // Unstructured auth text is NOT regex-guessed in Slice 3
    assert.deepEqual(
      cadJobBadge({ status: "failed", error: "401 Unauthorized: invalid API key" }),
      { cls: "b-warn", text: "STOPPED — CAN CONTINUE" }
    );
    assert.deepEqual(cadJobBadge({ status: "running" }), {
      cls: "b-pass",
      text: "RUNNING LIVE",
    });
  });

  it("rankResumeAlternateModels excludes exhausted model and prioritizes smart alternates", () => {
    const t3Ranked = rankResumeAlternateModels(
      "t3_code",
      [
        "claudeAgent:claude-opus-5-6",
        "claudeAgent:claude-sonnet-4-6",
        "opencode:default",
        "codex:gpt-6-luna",
        "antigravity:gemini-4-neon",
      ],
      "t3_code",
      "claudeAgent:claude-opus-5-6"
    );
    assert.equal(
      t3Ranked.some((m) => m.id === "claudeAgent:claude-opus-5-6"),
      false
    );
    assert.deepEqual(
      t3Ranked.map((m) => m.id).slice(0, 2),
      ["codex:gpt-6-luna", "antigravity:gemini-4-neon"]
    );
    assert.equal(t3Ranked[t3Ranked.length - 1].id, "claudeAgent:claude-sonnet-4-6");

    const claudeRanked = rankResumeAlternateModels(
      "claude_code",
      ["opus", "default"],
      "claude_code",
      "opus"
    );
    assert.equal(
      claudeRanked.some((m) => m.id === "opus"),
      false
    );
    assert.equal(claudeRanked[0].id, "sonnet");
    assert.equal(claudeRanked[1].id, "haiku");
  });

  it("resolveCadFailureGuidance passes through valid backend guidance and handles client fallback categories", () => {
    const backendOut = resolveCadFailureGuidance({
      failure_guidance: {
        category: "custom_cat",
        badge: "CUSTOM BADGE",
        headline: "Custom Headline",
        explanation: "Custom explanation text.",
        steps: ["Step 1", "Step 2"],
        can_iterate_cad: true,
        worst_faces: [{ face: "front", label: "Front", mm: 1.8 }],
      },
    });
    assert.equal(backendOut.category, "custom_cat");
    assert.equal(backendOut.badge, "CUSTOM BADGE");
    assert.equal(backendOut.headline, "Custom Headline");
    assert.deepEqual(backendOut.steps, ["Step 1", "Step 2"]);
    assert.deepEqual(backendOut.worst_faces, [{ face: "front", label: "Front", mm: 1.8 }]);

    const qaDev = resolveCadFailureGuidance({
      deviation: { grade: "FAIL", p95_mm: 2.15, per_face_mm: { top: 0.2, front: 2.4, left: 1.3 } },
      error: "Deviation exceeded tolerance",
    });
    assert.equal(qaDev.category, "qa_deviation");
    assert.equal(qaDev.badge, "NEEDS ITERATION");
    assert.deepEqual(
      qaDev.worst_faces.map((f) => f.face),
      ["front", "left"]
    );
    assert.match(qaDev.explanation, /drifted from the scan/i);

    const openMesh = resolveCadFailureGuidance({ printability: { watertight: false }, error: "open edges" });
    assert.equal(openMesh.category, "qa_not_watertight");

    const authCfg = resolveCadFailureGuidance({ ui_state: "failed_setup" });
    assert.equal(authCfg.category, "auth_or_config");
    assert.equal(authCfg.badge, "NEEDS SETUP");
    assert.equal(authCfg.needs_setup, true);

    // Unstructured error text does NOT trigger regex categories in Slice 3
    const unstructured403 = resolveCadFailureGuidance({ error: "403 Forbidden: API key not configured" });
    assert.equal(unstructured403.category, "generic_error");
    assert.equal(unstructured403.needs_setup, false);

    const unstructuredTimeout = resolveCadFailureGuidance({ error: "Agent timed out after 300s idle" });
    assert.equal(unstructuredTimeout.category, "generic_error");

    const unstructuredNoStl = resolveCadFailureGuidance({ error: "Process exited cleanly without producing an STL file" });
    assert.equal(unstructuredNoStl.category, "generic_error");
  });

  it("buildNextActionCardSpec and renderCadNextActionCard cover all 8 canonical ui_states plus unknown fallback", () => {
    const dom = createMinimalDom(["card", "resumeSlot"]);
    const cardEl = dom.byId.get("card");
    const resumeSlotEl = dom.byId.get("resumeSlot");
    const clickedActions = [];

    const expectedStates = [
      "queued",
      "running",
      "handoff_exec_consent",
      "usage_limit_paused",
      "failed_iteratable",
      "failed_stopped",
      "failed_setup",
      "completed",
    ];
    assert.deepEqual(CAD_UI_STATES, expectedStates);

    const cases = [
      {
        job: { id: "j-q", ui_state: "queued", queue_position: 2 },
        badge: "Queued",
        titleMatch: /queue/i,
        primaryAction: "cancel",
        secondaryAction: null,
        showProgress: false,
        showResume: false,
      },
      {
        job: {
          id: "j-r",
          ui_state: "running",
          stage: "rebuild",
          elapsed_seconds: 95,
          progress: 62,
          latest_activity: "Extruding mounting boss",
        },
        badge: "Running",
        titleMatch: /CAD Rebuild \(1m 35s\)/,
        primaryAction: "stop",
        secondaryAction: null,
        showProgress: true,
        showResume: false,
        hasTelemetryPill: true,
        telemetryMatch: /^1m 35s$/,
      },
      {
        job: {
          id: "j-c",
          ui_state: "handoff_exec_consent",
          capabilities: { exec_consent_env_disabled: true },
        },
        badge: "Approval Needed",
        titleMatch: /Allow local CAD script execution/i,
        primaryAction: "allow_exec",
        secondaryAction: "run_mcp",
        showProgress: false,
        showResume: false,
        primaryDisabled: true,
      },
      {
        job: {
          id: "j-u",
          ui_state: "usage_limit_paused",
          ai_provider: "openai",
          usage_limit: { provider: "openai" },
        },
        badge: "Paused · Limit",
        titleMatch: /OpenAI hit its usage limit/,
        primaryAction: null,
        secondaryAction: "retry_later",
        showProgress: false,
        showResume: true,
      },
      {
        job: {
          id: "j-fi",
          ui_state: "failed_iteratable",
          deviation: { p95_mm: 1.84 },
          failure_guidance: { summary: "Front flange drifted outward." },
          capabilities: { has_raw_scan: true },
        },
        badge: "Needs Refinement",
        titleMatch: /1\.84 mm p95/,
        primaryAction: "refine_missed",
        secondaryAction: "print_raw_scan",
        showProgress: false,
        showResume: false,
      },
      {
        job: { id: "j-fs", ui_state: "failed_stopped" },
        badge: "Stopped",
        titleMatch: /stopped/i,
        primaryAction: "start_new",
        secondaryAction: null,
        showProgress: false,
        showResume: false,
      },
      {
        job: {
          id: "j-fe",
          ui_state: "failed_setup",
          failure_guidance: { title: "Missing API key", summary: "Configure OpenAI key in Settings." },
        },
        badge: "Setup Issue",
        titleMatch: /Missing API key/,
        primaryAction: "open_setup",
        secondaryAction: "retry",
        showProgress: false,
        showResume: false,
      },
      {
        job: {
          id: "j-ok",
          ui_state: "completed",
          deviation: { p95_mm: 0.31 },
          capabilities: { can_open_slicer: true, can_annotate: true },
          usage_telemetry: { total_tokens: 1500, elapsed_seconds: 40, cost_source: "estimated_usd", cost_usd: 0.09 },
        },
        badge: "Ready",
        titleMatch: /0\.31 mm p95/,
        primaryAction: "open_slicer",
        secondaryAction: "request_changes",
        showProgress: false,
        showResume: false,
        hasTelemetryPill: true,
        telemetryMatch: /1\.5k tok.*40 s.*~\$0\.09/,
      },
      {
        job: { id: "j-x", ui_state: "future_state_xyz", error: "<script>alert(1)</script>" },
        badge: "future_state_xyz",
        titleMatch: /future_state_xyz/,
        primaryAction: "refresh",
        secondaryAction: null,
        showProgress: false,
        showResume: false,
      },
    ];

    for (const tc of cases) {
      const spec = buildNextActionCardSpec(tc.job, { extentsText: "80 × 40 × 20 mm" });
      assert.equal(spec.uiState, tc.job.ui_state);
      assert.equal(spec.badgeText, tc.badge);
      assert.match(spec.title, tc.titleMatch);
      assert.equal(spec.primaryCta?.id ?? null, tc.primaryAction);
      assert.equal(spec.secondaryCta?.id ?? null, tc.secondaryAction);
      assert.equal(spec.showProgress, tc.showProgress);
      assert.equal(spec.showResumeSwitcher, tc.showResume);

      const rendered = renderCadNextActionCard(cardEl, tc.job, {
        resumeSlotEl,
        doc: dom.document,
        onAction: (id) => clickedActions.push(`${tc.job.id}:${id}`),
      });
      assert.equal(rendered.uiState, tc.job.ui_state);
      assert.equal(cardEl.hidden, false);
      assert.equal(cardEl.dataset.uiState, tc.job.ui_state);
      assert.equal(resumeSlotEl.hidden, !tc.showResume);

      const pills = cardEl.querySelectorAll((n) => n.id === "cadCostSummaryPill");
      assert.equal(pills.length, tc.hasTelemetryPill ? 1 : 0);
      if (tc.hasTelemetryPill && tc.telemetryMatch) {
        assert.match(pills[0].textContent, tc.telemetryMatch);
      }

      const detailsEls = cardEl.querySelectorAll((n) => n.tagName === "DETAILS");
      assert.equal(detailsEls.length, 1);

      const buttons = cardEl.querySelectorAll((n) => n.tagName === "BUTTON");
      if (tc.primaryAction) {
        const primaryBtn = buttons.find((b) => b.dataset.action === tc.primaryAction);
        assert.ok(primaryBtn, `missing primary button ${tc.primaryAction} for ${tc.job.ui_state}`);
        if (tc.primaryDisabled) {
          assert.equal(primaryBtn.disabled, true);
        } else {
          primaryBtn.click();
          assert.equal(clickedActions.includes(`${tc.job.id}:${tc.primaryAction}`), true);
        }
      }
      if (tc.secondaryAction) {
        const secBtn = buttons.find((b) => b.dataset.action === tc.secondaryAction);
        assert.ok(secBtn, `missing secondary button ${tc.secondaryAction} for ${tc.job.ui_state}`);
        secBtn.click();
        assert.equal(clickedActions.includes(`${tc.job.id}:${tc.secondaryAction}`), true);
      }

      if (tc.job.ui_state === "future_state_xyz") {
        const errPres = cardEl.querySelectorAll((n) => n.className === "cad-tech-error");
        assert.equal(errPres.length, 1);
        assert.equal(errPres[0].textContent, "<script>alert(1)</script>");
      }
    }

    // Completed without slicer capability switches primary CTA to Download STEP/3MF
    const dlSpec = buildNextActionCardSpec({
      id: "j-dl",
      ui_state: "completed",
      capabilities: { can_open_slicer: false },
    });
    assert.equal(dlSpec.primaryCta?.id, "download_step");
    assert.equal(dlSpec.primaryCta?.label, "Download STEP/3MF");
  });

  it("renderCadNextActionCard keeps its buttons in place when nothing visible changed, and acts on the newest job", () => {
    const dom = createMinimalDom(["card"]);
    const cardEl = dom.byId.get("card");
    const seen = [];
    const draw = (job) =>
      renderCadNextActionCard(cardEl, job, { doc: dom.document, onAction: (id, j) => seen.push([id, j]) });
    const button = () => cardEl.querySelectorAll((n) => n.tagName === "BUTTON")[0];

    draw({ id: "j1", ui_state: "queued", queue_position: 2 });
    const first = button();
    const newest = { id: "j1", ui_state: "queued", queue_position: 2 };
    draw(newest);
    assert.equal(button(), first);
    first.click();
    assert.equal(seen.length, 1);
    assert.equal(seen[0][1], newest);

    // Hiding the card for "no job" and showing the same job again still works
    draw(null);
    assert.equal(cardEl.hidden, true);
    draw(newest);
    assert.equal(cardEl.hidden, false);
    assert.equal(button(), first);

    // A visible change, or another job, rebuilds it
    draw({ id: "j1", ui_state: "running", stage: "rebuild" });
    assert.notEqual(button(), first);
    const other = { id: "j2", ui_state: "queued", queue_position: 2 };
    draw(other);
    button().click();
    assert.equal(seen.at(-1)[1], other);
  });

  it("formatUsageTelemetryPill formats cloud estimated_usd, local_free, and never fabricates $", () => {
    assert.equal(formatUsageTelemetryPill(null), "");

    const cloud = formatUsageTelemetryPill({
      usage_telemetry: {
        total_tokens: 2400,
        elapsed_seconds: 12,
        cost_source: "estimated_usd",
        cost_usd: 0.09,
      },
    });
    assert.match(cloud, /2\.4k tok/);
    assert.match(cloud, /12 s/);
    assert.match(cloud, /~\$0\.09/);

    const local = formatUsageTelemetryPill({
      usage_telemetry: {
        total_tokens: 500,
        elapsed_seconds: 65,
        cost_source: "local_free",
        cost_usd: 0,
      },
    });
    assert.match(local, /500 tok/);
    assert.match(local, /1m 05s/);
    assert.match(local, /Local \(\$0\)/);

    const unavailable = formatUsageTelemetryPill({
      usage_telemetry: {
        total_tokens: 1800,
        elapsed_seconds: 30,
        cost_source: "unavailable",
        cost_usd: 9.99,
      },
    });
    assert.match(unavailable, /1\.8k tok/);
    assert.equal(unavailable.includes("$"), false);

    const missingSource = formatUsageTelemetryPill({
      usage_telemetry: {
        total_tokens: 900,
        elapsed_seconds: 10,
      },
    });
    assert.equal(missingSource.includes("$"), false);

    const missingAmount = formatUsageTelemetryPill({
      usage_telemetry: {
        cost_source: "estimated_usd",
        cost_usd: null,
      },
    });
    assert.equal(missingAmount.includes("$"), false);

    const noTelemetry = formatUsageTelemetryPill({ elapsed_seconds: 25 });
    assert.equal(noTelemetry, "25 s");
    assert.equal(noTelemetry.includes("$"), false);

    assert.equal(resolveJobUiState({ status: "queued" }), "queued");
  });

  it("opt-in auto-fallback helpers default OFF, filter configured candidates, and reorder safely", () => {
    assert.deepEqual(normalizeAutoFallbackConfig(undefined), {
      allow_auto_fallback: false,
      auto_fallback_allowlist: [],
      auto_fallback_max_usd: 1.0,
    });
    assert.deepEqual(
      normalizeAutoFallbackConfig({
        allow_auto_fallback: "yes",
        auto_fallback_allowlist: [
          { provider: "openai", model: "gpt-4o" },
          { provider: "", model: "invalid" },
          null,
        ],
        auto_fallback_max_usd: -5,
      }),
      {
        allow_auto_fallback: false,
        auto_fallback_allowlist: [{ provider: "openai", model: "gpt-4o" }],
        auto_fallback_max_usd: 1.0,
      }
    );
    assert.equal(normalizeAutoFallbackConfig({ allow_auto_fallback: true }).allow_auto_fallback, true);

    const candidates = filterConfiguredFallbackCandidates(
      [
        { id: "external_agent", name: "External" },
        { id: "openai", name: "OpenAI", requires_api_key: true, api_key_configured: true, default_model: "gpt-4o" },
        { id: "anthropic", name: "Anthropic", requires_api_key: true, api_key_configured: false, models: ["claude"] },
        { id: "google_gemini", name: "Gemini", requires_api_key: true, api_key_configured: false },
        { id: "claude_code", name: "Claude Code", available: true, default_model: "sonnet" },
        { id: "ollama", name: "Ollama", available: true, default_model: "qwen" },
        { id: "lmstudio", name: "LM Studio", available: false },
      ],
      { ai_provider: "google_gemini", api_key_configured: true, code_exec_enabled: false }
    );
    assert.deepEqual(
      candidates.map((c) => c.provider),
      ["openai", "google_gemini", "ollama"]
    );

    const list = [{ provider: "a" }, { provider: "b" }, { provider: "c" }];
    assert.deepEqual(
      reorderFallbackAllowlist(list, 1, -1).map((x) => x.provider),
      ["b", "a", "c"]
    );
    assert.deepEqual(
      reorderFallbackAllowlist(list, 0, 1).map((x) => x.provider),
      ["b", "a", "c"]
    );
    // Out-of-bounds is a safe no-op returning a shallow copy
    assert.deepEqual(
      reorderFallbackAllowlist(list, 0, -1).map((x) => x.provider),
      ["a", "b", "c"]
    );
    assert.deepEqual(
      reorderFallbackAllowlist(list, 2, 1).map((x) => x.provider),
      ["a", "b", "c"]
    );
    // Original array is untouched
    assert.deepEqual(list.map((x) => x.provider), ["a", "b", "c"]);
  });

  describe("createResumeSwitcher", () => {
    let prevDoc;
    let fakeDom;

    beforeEach(() => {
      prevDoc = globalThis.document;
      fakeDom = createMinimalDom([
        "prov",
        "model",
        "chips",
        "note",
        "execNote",
        "err",
        "submitBtn",
      ]);
      globalThis.document = fakeDom.document;
    });

    afterEach(() => {
      if (prevDoc === undefined) delete globalThis.document;
      else globalThis.document = prevDoc;
    });

    it("submits strictly { ai_provider, model, notes? } without api_key or base_url", async () => {
      const calls = [];
      const toasts = [];
      let resumedOut = null;

      const switcher = createResumeSwitcher({
        providerId: "prov",
        modelId: "model",
        chipsId: "chips",
        noteId: "note",
        execNoteId: "execNote",
        errorId: "err",
        submitBtnId: "submitBtn",
        getProviders: () => [{ id: "openai", name: "OpenAI" }],
        getAgentStatus: () => ({ code_exec_enabled: false }),
        modelChoicesForFn: () => [{ id: "gpt-4o", label: "GPT-4o" }],
        fetcher: async (url, init) => {
          calls.push({ url, init });
          return {
            ok: true,
            status: 200,
            json: async () => ({ id: "job-1", ai_provider: "openai", model: "gpt-4o" }),
          };
        },
        onResumed: (out) => {
          resumedOut = out;
        },
        toastFn: (...args) => toasts.push(args),
      });

      switcher.configure({
        id: "job-1",
        ai_provider: "openai",
        model: "gpt-old",
        api_key: "sk-must-not-leak",
        base_url: "https://api.example.com",
      });
      fakeDom.byId.get("note").value = "  Tighten front fillet  ";

      const result = await switcher.submit();
      assert.equal(result.ok, true);
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, "/api/cad-agent/jobs/job-1/resume");
      const sentBody = JSON.parse(calls[0].init.body);
      assert.deepEqual(sentBody, {
        ai_provider: "openai",
        model: "gpt-4o",
        notes: "Tighten front fillet",
      });
      assert.equal("api_key" in sentBody, false);
      assert.equal("base_url" in sentBody, false);
      assert.equal(resumedOut.model, "gpt-4o");
      assert.equal(toasts.length, 1);
    });

    it("blocks local CLI providers when code_exec_enabled is false", async () => {
      let fetched = false;
      const switcher = createResumeSwitcher({
        providerId: "prov",
        modelId: "model",
        chipsId: "chips",
        noteId: "note",
        execNoteId: "execNote",
        errorId: "err",
        submitBtnId: "submitBtn",
        getProviders: () => [{ id: "claude_code", name: "Claude Code" }],
        getAgentStatus: () => ({ code_exec_enabled: false }),
        modelChoicesForFn: () => [{ id: "sonnet", label: "Sonnet" }],
        fetcher: async () => {
          fetched = true;
          throw new Error("should not call fetch");
        },
        toastFn: () => {},
      });

      switcher.configure({ id: "job-2", ai_provider: "claude_code", model: "opus" });
      assert.equal(fakeDom.byId.get("submitBtn").disabled, true);
      assert.equal(fakeDom.byId.get("execNote").hidden, false);

      const res = await switcher.submit();
      assert.equal(res.ok, false);
      assert.equal(fetched, false);
    });

    it("surfaces HTTP 409 error inline without throwing", async () => {
      const toasts = [];
      const switcher = createResumeSwitcher({
        providerId: "prov",
        modelId: "model",
        chipsId: "chips",
        noteId: "note",
        execNoteId: "execNote",
        errorId: "err",
        submitBtnId: "submitBtn",
        getProviders: () => [{ id: "openai", name: "OpenAI" }],
        getAgentStatus: () => ({ code_exec_enabled: true }),
        modelChoicesForFn: () => [{ id: "gpt-4o", label: "GPT-4o" }],
        fetcher: async () => ({
          ok: false,
          status: 409,
          statusText: "Conflict",
          json: async () => ({ detail: "Job is already running." }),
        }),
        toastFn: (...args) => toasts.push(args),
      });

      switcher.configure({ id: "job-3", ai_provider: "openai", model: "gpt-old" });
      const res = await switcher.submit();
      assert.equal(res.ok, false);
      assert.equal(res.error, "Job is already running.");
      assert.equal(fakeDom.byId.get("err").hidden, false);
      assert.equal(fakeDom.byId.get("err").textContent, "Job is already running.");
      assert.equal(toasts.length, 1);
      assert.equal(toasts[0][2], "error");
    });
  });
});

describe("cad_context.js", () => {
  it("isFormDirty returns true when any dirty flag is set", () => {
    assert.equal(isFormDirty(), false);
    assert.equal(isFormDirty({}), false);
    assert.equal(isFormDirty({ cadContextDirty: true }), true);
    assert.equal(isFormDirty({ cadConnectorFormDirty: true }), true);
    assert.equal(isFormDirty({ resumeUserEdited: true }), true);
    assert.equal(isFormDirty({ failedResumeUserEdited: true }), true);
    assert.equal(isFormDirty({ activeElementIsInput: true }), true);
  });

  it("shouldSkipPoll skips when WS connected, skips non-active statuses, runs after fallback interval", () => {
    assert.equal(shouldSkipPoll({ wsConnected: true, status: "running", nowMs: 50000, lastPollMs: 0 }), true);
    assert.equal(shouldSkipPoll({ wsConnected: false, status: "paused", nowMs: 50000, lastPollMs: 0 }), true);
    assert.equal(shouldSkipPoll({ wsConnected: false, status: "completed", nowMs: 50000, lastPollMs: 0 }), true);
    assert.equal(shouldSkipPoll({ wsConnected: false, status: "failed", nowMs: 50000, lastPollMs: 0 }), true);

    assert.equal(
      shouldSkipPoll({
        wsConnected: false,
        status: "running",
        nowMs: CAD_DISCONNECTED_FALLBACK_POLL_MS - 1,
        lastPollMs: 0,
      }),
      true
    );
    assert.equal(
      shouldSkipPoll({
        wsConnected: false,
        status: "running",
        nowMs: CAD_DISCONNECTED_FALLBACK_POLL_MS,
        lastPollMs: 0,
      }),
      false
    );
  });

  it("handleCadJobUpdatedEvent enforces contract, ignores wrong/other session, patches telemetry, preserves formDirty", () => {
    const ignoredType = handleCadJobUpdatedEvent({ type: "other_event", job_id: "j1" });
    assert.deepEqual(ignoredType, { handled: false, shouldRefresh: false, reason: "wrong_type" });

    const ignoredOther = handleCadJobUpdatedEvent(
      { type: "cad_job_updated", scan_id: "scan-other", job_id: "job-other", status: "running" },
      { currentSessionId: "scan-1", activeCadJobId: "job-1" }
    );
    assert.deepEqual(ignoredOther, { handled: false, shouldRefresh: false, reason: "other_session" });

    let telemetry = null;
    let telemetryMeta = null;
    let refreshedJobId = null;

    const payload = {
      type: "cad_job_updated",
      scan_id: "scan-1",
      job_id: "job-1",
      status: "running",
      stage: "building_brep",
      queue_position: 0,
      process_alive: true,
      elapsed_seconds: 42.5,
      last_activity_age_seconds: 1.2,
      updated_at: "2026-12-23T01:00:00Z",
    };
    const out = handleCadJobUpdatedEvent(payload, {
      currentSessionId: "scan-1",
      activeCadJobId: "job-1",
      dirtyFlags: { cadContextDirty: true },
      onTelemetryPatch: (patch, meta) => {
        telemetry = patch;
        telemetryMeta = meta;
      },
      onRefreshJob: (jid) => {
        refreshedJobId = jid;
      },
    });

    assert.equal(out.handled, true);
    assert.equal(out.shouldRefresh, true);
    assert.equal(out.formDirty, true);
    assert.equal(telemetryMeta.preserveForms, true);
    assert.equal(telemetryMeta.formDirty, true);
    assert.equal(refreshedJobId, "job-1");
    assert.equal(telemetry.stage, "building_brep");
    assert.equal(telemetry.queue_position, 0);
    assert.equal(telemetry.process_alive, true);
    assert.equal(telemetry.elapsed_seconds, 42.5);
    assert.equal(telemetry.last_activity_age_seconds, 1.2);
    assert.equal(telemetry.updated_at, "2026-12-23T01:00:00Z");
  });

  it("getCadContinuationTarget never hijacks a usage-limit paused job", () => {
    const sess = { id: "s1", cad_rebuild: { job_id: "old-job" } };
    const pausedJob = { id: "j-paused", scan_id: "s1", status: "paused", pause_reason: "usage_limit" };
    assert.equal(getCadContinuationTarget(sess, pausedJob), null);

    const activeJob = { id: "j-ok", scan_id: "s1", status: "completed", deviation: { grade: "PASS" }, revision_count: 2 };
    assert.deepEqual(getCadContinuationTarget(sess, activeJob), {
      jobId: "j-ok",
      status: "completed",
      grade: "PASS",
      revisionCount: 2,
      attemptCount: 0,
    });
  });

  it("validateMeasurementRows drops blank rows and rejects half-filled or out-of-range values", () => {
    const ok = validateMeasurementRows([
      { feature: "  ", mm: "" },
      { feature: "Outer width", mm: "42.1256" },
      { feature: "Wall", mm: "2.5" },
    ]);
    assert.equal(ok.ok, true);
    assert.deepEqual(ok.measurements, [
      { feature: "Outer width", mm: 42.126 },
      { feature: "Wall", mm: 2.5 },
    ]);

    const halfFilled = validateMeasurementRows([{ feature: "Bolt hole", mm: "" }]);
    assert.equal(halfFilled.ok, false);
    assert.equal(halfFilled.field, "mm");

    const tooSmall = validateMeasurementRows([{ feature: "Tiny gap", mm: "0.05" }]);
    assert.equal(tooSmall.ok, false);
    assert.equal(tooSmall.field, "mm");

    const tooLarge = validateMeasurementRows([{ feature: "Huge span", mm: "6000" }]);
    assert.equal(tooLarge.ok, false);
    assert.equal(tooLarge.field, "mm");
  });

  it("canOverrideCadQaGate enforces terminal QA-failed state and draft STL availability", () => {
    assert.equal(canOverrideCadQaGate(null), false);
    assert.equal(canOverrideCadQaGate({ status: "running", promoted: false, deviation: { grade: "FAIL" } }), false);
    assert.equal(canOverrideCadQaGate({ status: "queued", promoted: false, deviation: { grade: "FAIL" } }), false);
    assert.equal(canOverrideCadQaGate({ status: "failed", promoted: false }), false); // no STL/deviation
    assert.equal(
      canOverrideCadQaGate({ status: "completed", promoted: false, qa_overridden: true, deviation: { grade: "FAIL" } }),
      false
    );
    assert.equal(
      canOverrideCadQaGate({ status: "failed", promoted: false, deviation: { grade: "FAIL", p95_mm: 6.8 } }),
      true
    );
    assert.equal(
      canOverrideCadQaGate({ status: "completed", promoted: false, deviation: { grade: "FAIL", p95_mm: 4.1 } }),
      true
    );
    assert.equal(
      canOverrideCadQaGate({ status: "failed", rebuilt_stl_url: "/stl", deviation: { grade: "WARN" } }),
      true
    );
  });

  it("summarizePerFaceAccuracy handles legacy all-red complex parts, rich directional details, and QA override", () => {
    // 1. Legacy per_face_mm-only complex part where all 6 faces exceed 1.5 mm
    const legacy = summarizePerFaceAccuracy({
      id: "j-legacy",
      status: "failed",
      deviation: {
        grade: "FAIL",
        p95_mm: 10.5,
        median_mm: 1.42,
        within_100mm_pct: 54.0,
        per_face_mm: { top: 5.59, bottom: 12.2, front: 6.02, back: 11.7, left: 9.21, right: 6.84 },
      },
    });
    assert.equal(legacy.worstFaceKey, "bottom");
    assert.match(legacy.legendText, /worst 5% \(P95\)/i);
    assert.match(legacy.summaryMetricsText, /1\.42 mm/);
    assert.match(legacy.summaryMetricsText, /54%/);
    assert.match(legacy.complexShapeNote, /Override QA & Pass/i);
    assert.equal(legacy.faces.length, 6);

    // 2. Rich per_face_details with directional labels & scan occlusion
    const rich = summarizePerFaceAccuracy({
      id: "j-rich",
      status: "failed",
      deviation: {
        grade: "FAIL",
        open_bottom_scan_detected: true,
        per_face_mm: { top: 0.25, bottom: 9.5, front: 0.3, back: 3.1, left: 0.4, right: 2.2 },
        per_face_details: {
          bottom: { direction: "-Z", p95_mm: 9.5, median_mm: 1.8, dominant_issue: "scan_occlusion_likely" },
          back: { direction: "+Y", p95_mm: 3.1, median_mm: 1.1, dominant_issue: "cad_missing" },
          right: { direction: "+X", p95_mm: 2.2, median_mm: 0.9, dominant_issue: "cad_proud" },
          top: { direction: "+Z", p95_mm: 0.25, median_mm: 0.1, dominant_issue: "aligned" },
        },
      },
    });
    const byKey = Object.fromEntries(rich.faces.map((f) => [f.key, f]));
    assert.equal(byKey.bottom.issueTag, "Likely scan blind spot");
    assert.equal(byKey.bottom.likelyScanNoise, true);
    assert.equal(byKey.back.issueTag, "Missing vs scan");
    assert.equal(byKey.right.issueTag, "CAD sticks out");
    assert.equal(byKey.top.issueTag, "Close fit");

    // 3. Overridden job keeps raw metrics honest and notes override
    const overridden = summarizePerFaceAccuracy({
      id: "j-ov",
      status: "completed",
      qa_overridden: true,
      deviation: {
        grade: "FAIL",
        p95_mm: 6.8,
        per_face_mm: { top: 5.5, bottom: 6.8, front: 2.0, back: 3.0, left: 4.0, right: 2.5 },
      },
    });
    assert.match(overridden.complexShapeNote, /Accepted by user QA override/i);
    assert.deepEqual(cadJobBadge({ status: "completed", qa_overridden: true }), {
      cls: "b-pass",
      text: "PASS (QA OVERRIDE)",
    });
    const ovSpec = buildNextActionCardSpec({
      id: "j-ov",
      ui_state: "completed",
      qa_overridden: true,
      deviation: { grade: "FAIL", p95_mm: 6.8 },
    });
    assert.equal(ovSpec.badgeText, "Ready · QA Override");
    assert.match(ovSpec.title, /QA override/i);
    assert.match(ovSpec.body, /6\.80 mm p95/);
  });
});
