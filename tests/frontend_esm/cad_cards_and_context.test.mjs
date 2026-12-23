// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import {
  isCadUsageLimitPaused,
  cadHandoffReason,
  isUnstartedCadJob,
  cadJobBadge,
  rankResumeAlternateModels,
  resolveCadFailureGuidance,
  createResumeSwitcher,
} from "../../frontend/assets/js/cad_cards.js";

import {
  isFormDirty,
  shouldSkipPoll,
  handleCadJobUpdatedEvent,
  getCadContinuationTarget,
  validateMeasurementRows,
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
      this.value = "";
      this.textContent = "";
      this.hidden = false;
      this.disabled = false;
      this.dataset = {};
      this.attributes = Object.create(null);
      this.children = [];
      this.classList = new FakeClassList();
      this._listeners = new Map();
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
    replaceChildren(...nodes) {
      this.children = [...nodes];
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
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
  it("isCadUsageLimitPaused detects paused+usage_limit, failed+429/5-hour limit, and ignores non-limits", () => {
    assert.equal(isCadUsageLimitPaused(null), false);
    assert.equal(isCadUsageLimitPaused({ status: "paused", pause_reason: "usage_limit" }), true);
    assert.equal(isCadUsageLimitPaused({ status: "paused", pause_reason: "user" }), false);
    assert.equal(isCadUsageLimitPaused({ status: "failed", usage_limit: { window: "5h" } }), true);
    assert.equal(isCadUsageLimitPaused({ status: "failed", error: "HTTP 429 rate limit exceeded" }), true);
    assert.equal(isCadUsageLimitPaused({ status: "failed", error: "You hit your 5-hour limit; resets 4:30 pm" }), true);
    assert.equal(isCadUsageLimitPaused({ status: "failed", error: "syntax error in OpenSCAD script" }), false);
    assert.equal(isCadUsageLimitPaused({ status: "running", error: "429" }), false);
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
      cadJobBadge({ status: "failed", error: "401 Unauthorized: invalid API key" }),
      { cls: "b-warn", text: "NEEDS SETUP" }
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
    assert.match(qaDev.explanation, /2\.15 mm/);
    assert.match(qaDev.explanation, /Front \(2\.40 mm\)/);

    const openMesh = resolveCadFailureGuidance({ printability: { watertight: false }, error: "open edges" });
    assert.equal(openMesh.category, "qa_not_watertight");

    const authCfg = resolveCadFailureGuidance({ error: "403 Forbidden: API key not configured" });
    assert.equal(authCfg.category, "auth_or_config");
    assert.equal(authCfg.badge, "NEEDS SETUP");
    assert.equal(authCfg.needs_setup, true);

    const timeout = resolveCadFailureGuidance({ error: "Agent timed out after 300s idle" });
    assert.equal(timeout.category, "timeout_or_idle");

    const noStl = resolveCadFailureGuidance({ error: "Process exited cleanly without producing an STL file" });
    assert.equal(noStl.category, "no_stl_produced");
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
});
