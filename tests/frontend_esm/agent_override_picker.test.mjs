// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import {
  buildOverrideModelMenuItems,
  buildOverrideProviderOptions,
  mountAgentOverrideModelPicker,
  resolveEffectiveOverrideProvider,
} from "../../frontend/assets/js/agent_override_picker.js";

function makeFakeElement(tag) {
  const attrs = new Map();
  const listeners = new Map();
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    id: "",
    className: "",
    textContent: "",
    placeholder: "",
    title: "",
    type: "",
    value: "",
    hidden: false,
    style: {},
    children: [],
    parentElement: null,
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.get(k); },
    removeAttribute(k) { attrs.delete(k); },
    appendChild(child) {
      if (child) {
        child.parentElement = this;
        this.children.push(child);
      }
      return child;
    },
    replaceChildren(...nodes) {
      this.children = [];
      nodes.forEach((n) => this.appendChild(n));
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatch(type, evt = {}) {
      const list = [...(listeners.get(type) || [])];
      list.forEach((fn) => fn({ preventDefault: () => {}, target: this, ...evt }));
    },
    getBoundingClientRect() {
      return { left: 40, top: 80, right: 280, bottom: 112, width: 240, height: 32 };
    },
    focus() {},
  };
  return el;
}

describe("agent_override_picker.js", () => {
  it("builds complete deduplicated provider options with readiness labels", () => {
    const studioAgent = {
      ai_provider: "t3_code",
      provider_name: "T3 Code Harness",
      model: "claudeAgent:claude-opus-5-6",
      local_exec_enabled: false,
      available_providers: [
        { id: "t3_code", name: "T3 Code Harness", kind: "harness", ready: true, needs_local_exec: true },
        { id: "google_gemini", name: "Google Gemini", kind: "cloud", ready: false },
        { id: "custom_openai", name: "Custom OpenAI-Compatible", kind: "cloud", ready: true },
      ],
    };
    const manifestOptions = [
      { value: "", label: "Same as Studio" },
      { value: "google_gemini", label: "Google Gemini (Cloud)" },
      { value: "ollama", label: "Ollama (Local)" },
    ];
    const cadProviders = [
      { id: "external_agent", name: "External", kind: "external" },
      { id: "llamacpp_vllm", name: "llama.cpp / vLLM", kind: "local" },
    ];

    const opts = buildOverrideProviderOptions(manifestOptions, studioAgent, cadProviders);
    assert.equal(opts[0].value, "");
    assert.equal(opts[0].label, "Same as Studio (T3 Code Harness · claudeAgent:claude-opus-5-6)");
    const byId = Object.fromEntries(opts.map((o) => [o.value, o]));
    assert.ok(byId.custom_openai);
    assert.ok(byId.ollama);
    assert.ok(byId.llamacpp_vllm);
    assert.equal("external_agent" in byId, false);
    assert.match(byId.t3_code.label, /\(local exec off\)/);
    assert.match(byId.google_gemini.label, /\(not configured\)/);
    assert.equal(opts.filter((o) => o.value === "google_gemini").length, 1);
  });

  it("resolves effective provider and builds filterable model menu items", () => {
    assert.equal(resolveEffectiveOverrideProvider("Google_Gemini", { ai_provider: "t3_code" }), "google_gemini");
    assert.equal(resolveEffectiveOverrideProvider("", { ai_provider: "t3_code" }), "t3_code");

    const rows = buildOverrideModelMenuItems({
      choices: [
        { id: "gemini-2.5-pro", label: "Gemini 2.5 Pro", source: "live" },
        { id: "gemini-2.5-flash", label: "Gemini 2.5 Flash", source: "" },
      ],
      recentModels: ["gemini-2.5-flash"],
      filter: "gemini",
      typedValue: "gemini-custom-exp",
    });
    assert.equal(rows[0].tag, "Live");
    assert.equal(rows[1].tag, "Recent");
    assert.equal(rows[2].custom, true);
    assert.equal(rows[2].id, "gemini-custom-exp");
  });

  it("mounts interactive combobox with refresh, selection, provider switching, and cleanup", async () => {
    const doc = { createElement: makeFakeElement };
    const winListeners = new Map();
    const win = {
      innerHeight: 900,
      innerWidth: 1280,
      addEventListener(type, fn) { winListeners.set(type, fn); },
      removeEventListener(type) { winListeners.delete(type); },
    };
    const wrapEl = makeFakeElement("div");
    const labelEl = makeFakeElement("label");
    const inputEl = makeFakeElement("input");
    inputEl.id = "extOverrideModel";

    let prov = "google_gemini";
    let fetchCalls = [];
    let lastVal = null;

    const picker = mountAgentOverrideModelPicker({
      doc,
      win,
      wrapEl,
      labelEl,
      inputEl,
      getProviderId: () => prov,
      getChoices: (p) => p === "openai"
        ? [{ id: "gpt-4.1", label: "GPT-4.1", source: "live" }]
        : [{ id: "gemini-2.5-pro", label: "Gemini 2.5 Pro", source: "live" }],
      getDefaultModel: (p) => (p === "openai" ? "gpt-4.1" : "gemini-2.5-pro"),
      supportsDiscovery: () => true,
      needsKey: () => false,
      fetchModels: async (p, opts) => {
        fetchCalls.push({ p, force: Boolean(opts?.force) });
        return null;
      },
      onValueChange: (val) => { lastVal = val; },
    });

    assert.match(inputEl.placeholder, /gemini-2\.5-pro/);
    const refreshBtn = labelEl.children[0];
    refreshBtn.dispatch("click");
    assert.deepEqual(fetchCalls[0], { p: "google_gemini", force: true });

    // Open menu via focus and choose first row via mousedown
    inputEl.dispatch("focus");
    const menu = wrapEl.children[1];
    assert.equal(menu.hidden, false);
    assert.equal(menu.children[0].children[0].textContent, "Gemini 2.5 Pro");
    menu.children[0].dispatch("mousedown");
    assert.equal(inputEl.value, "gemini-2.5-pro");
    assert.equal(lastVal, "gemini-2.5-pro");
    assert.equal(menu.hidden, true);

    // Switch provider clears stale model from previous provider and fetches new models
    prov = "openai";
    picker.syncForProvider({ clearStaleModel: true });
    assert.equal(inputEl.value, "");
    assert.match(inputEl.placeholder, /gpt-4\.1/);
    assert.equal(fetchCalls[fetchCalls.length - 1].p, "openai");

    picker.destroy();
    assert.equal(winListeners.size, 0);
  });

  it("contains zero innerHTML usage and carries SPDX header", () => {
    const src = fs.readFileSync(path.resolve("frontend/assets/js/agent_override_picker.js"), "utf8");
    assert.match(src, /SPDX-License-Identifier:\s*AGPL-3\.0-or-later/);
    assert.equal(/innerHTML/i.test(src), false);
  });
});
