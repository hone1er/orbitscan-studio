// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import {
  escHtml,
  urlOrigin,
  clearTypedKeyEl,
  guardKeyElForBaseUrl,
  formatBytes,
  el,
} from "../../frontend/assets/js/dom.js";

import {
  formatModelLabel,
  normalizeModelItems,
  modelChipPicks,
  filterModelChoices,
  typedCloudKey,
  guardKeyForBaseUrl,
  describeModelDiscovery,
} from "../../frontend/assets/js/model_picker.js";

function createFakeDocument() {
  let innerHtmlWrites = 0;

  class FakeClassList {
    constructor(elRef) {
      this._el = elRef;
      this._set = new Set();
    }
    _syncFromClassName(str) {
      this._set = new Set(String(str || "").split(/\s+/).filter(Boolean));
    }
    add(...cls) {
      cls.forEach((c) => c && this._set.add(c));
    }
    remove(...cls) {
      cls.forEach((c) => this._set.delete(c));
    }
    contains(c) {
      return this._set.has(c);
    }
    toggle(c, force) {
      if (force === undefined) {
        if (this._set.has(c)) this._set.delete(c);
        else this._set.add(c);
      } else if (force) {
        this._set.add(c);
      } else {
        this._set.delete(c);
      }
      return this._set.has(c);
    }
  }

  class FakeTextNode {
    constructor(text) {
      this.nodeType = 3;
      this.textContent = String(text ?? "");
      this.parentNode = null;
    }
  }

  class FakeElement {
    constructor(tag) {
      this.nodeType = 1;
      this.tagName = String(tag).toUpperCase();
      this.attributes = Object.create(null);
      this.dataset = {};
      this.style = { cssText: "" };
      this.children = [];
      this.childNodes = [];
      this._textContent = "";
      this._className = "";
      this.classList = new FakeClassList(this);
      this._listeners = new Map();
      this.parentNode = null;
    }
    get innerHTML() {
      throw new Error("innerHTML access is forbidden in safe DOM tests");
    }
    set innerHTML(_val) {
      innerHtmlWrites += 1;
      throw new Error("innerHTML assignment is forbidden in safe DOM tests");
    }
    get className() {
      return this._className;
    }
    set className(val) {
      this._className = String(val ?? "");
      this.classList._syncFromClassName(this._className);
    }
    get textContent() {
      if (this.childNodes.length) {
        return this.childNodes.map((n) => n.textContent).join("");
      }
      return this._textContent;
    }
    set textContent(val) {
      this.childNodes = [];
      this.children = [];
      this._textContent = String(val ?? "");
    }
    setAttribute(k, v) {
      this.attributes[k] = String(v);
    }
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null;
    }
    appendChild(child) {
      if (!child) return child;
      child.parentNode = this;
      this.childNodes.push(child);
      if (child.nodeType === 1) this.children.push(child);
      return child;
    }
    replaceChildren(...nodes) {
      this.childNodes = [];
      this.children = [];
      this._textContent = "";
      for (const n of nodes) this.appendChild(n);
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    dispatchEvent(type, event = {}) {
      const list = this._listeners.get(type) || [];
      for (const fn of list) fn({ type, currentTarget: this, target: this, ...event });
    }
  }

  return {
    get innerHtmlWrites() {
      return innerHtmlWrites;
    },
    createElement(tag) {
      return new FakeElement(tag);
    },
    createTextNode(text) {
      return new FakeTextNode(text);
    },
  };
}

describe("dom.js", () => {
  let prevDocument;

  beforeEach(() => {
    prevDocument = globalThis.document;
    globalThis.document = createFakeDocument();
  });

  afterEach(() => {
    if (prevDocument === undefined) delete globalThis.document;
    else globalThis.document = prevDocument;
  });

  it("escHtml escapes all HTML metacharacters safely", () => {
    assert.equal(escHtml(null), "");
    assert.equal(escHtml(undefined), "");
    assert.equal(
      escHtml(`<img src=x onerror="alert('xss')">&`),
      "&lt;img src=x onerror=&quot;alert(&#39;xss&#39;)&quot;&gt;&amp;"
    );
    assert.equal(escHtml(42), "42");
  });

  it("urlOrigin returns URL origin or lowercased trimmed fallback", () => {
    assert.equal(urlOrigin("https://api.example.com/v1/models"), "https://api.example.com");
    assert.equal(urlOrigin("  https://api.example.com:8443/chat  "), "https://api.example.com:8443");
    assert.equal(urlOrigin("  NOT-A-URL/Path  "), "not-a-url/path");
  });

  it("clearTypedKeyEl wipes value and dataset.origin safely", () => {
    assert.doesNotThrow(() => clearTypedKeyEl(null));
    const keyEl = { value: "sk-test-secret", dataset: { origin: "https://api.example.com", other: "keep" } };
    clearTypedKeyEl(keyEl);
    assert.equal(keyEl.value, "");
    assert.equal(keyEl.dataset.origin, undefined);
    assert.equal(keyEl.dataset.other, "keep");
  });

  it("guardKeyElForBaseUrl keeps key on matching origin and clears on origin change", () => {
    const emptyEl = { value: "", dataset: { origin: "https://api.example.com" } };
    assert.equal(guardKeyElForBaseUrl(emptyEl, "https://other.example.com"), false);

    const keyEl = { value: "sk-test-secret", dataset: { origin: "https://api.example.com" } };
    assert.equal(guardKeyElForBaseUrl(keyEl, "https://api.example.com/v2/models"), false);
    assert.equal(keyEl.value, "sk-test-secret");

    assert.equal(guardKeyElForBaseUrl(keyEl, "https://attacker.example.com/v1"), true);
    assert.equal(keyEl.value, "");
    assert.equal(keyEl.dataset.origin, undefined);
  });

  it("formatBytes formats zero, B, KB, and MB accurately", () => {
    assert.equal(formatBytes(0), "0 B");
    assert.equal(formatBytes(null), "0 B");
    assert.equal(formatBytes(512), "512 B");
    assert.equal(formatBytes(2048), "2.0 KB");
    assert.equal(formatBytes(1536), "1.5 KB");
    assert.equal(formatBytes(1024 * 1024), "1.00 MB");
    assert.equal(formatBytes(2.5 * 1024 * 1024), "2.50 MB");
  });

  it("el keeps XSS payloads as literal text and never touches innerHTML", () => {
    const xss = "<img src=x onerror=alert(1)>";
    let clicks = 0;
    const node = el(
      "div",
      {
        className: "card",
        dataset: { testId: "safe-node", skipped: null },
        style: { color: "red" },
        on: { click: () => (clicks += 1) },
        "aria-label": xss,
        disabled: true,
        hidden: false,
      },
      el("span", { text: xss }),
      xss,
      null,
      false,
      7
    );

    assert.equal(node.tagName, "DIV");
    assert.equal(node.className, "card");
    assert.equal(node.dataset.testId, "safe-node");
    assert.equal("skipped" in node.dataset, false);
    assert.equal(node.style.color, "red");
    assert.equal(node.disabled, true);
    assert.equal(node.hidden, undefined);
    assert.equal(node.getAttribute("aria-label"), xss);
    assert.equal(node.children.length, 1);
    assert.equal(node.children[0].tagName, "SPAN");
    assert.equal(node.children[0].textContent, xss);
    assert.equal(node.childNodes[1].nodeType, 3);
    assert.equal(node.childNodes[1].textContent, xss);
    assert.equal(node.childNodes[2].textContent, "7");
    assert.equal(node.textContent, `${xss}${xss}7`);
    assert.equal(globalThis.document.innerHtmlWrites, 0);

    node.dispatchEvent("click");
    assert.equal(clicks, 1);
  });
});

describe("model_picker.js", () => {
  it("formatModelLabel formats aliases, harness prefixes, vendor prefixes, and Ollama tags", () => {
    assert.equal(formatModelLabel(""), "");
    assert.equal(formatModelLabel("sonnet"), "Sonnet (Always Latest)");
    assert.equal(formatModelLabel("opus"), "Opus (Always Latest)");
    assert.equal(formatModelLabel("t3:default"), "T3 Project Default (Auto)");

    assert.equal(formatModelLabel("claudeAgent:claude-opus-5-6"), "Claude Code · Claude Opus 5.6");
    assert.equal(formatModelLabel("codex:gpt-6-luna"), "Codex · GPT-6 Luna");
    assert.equal(formatModelLabel("antigravity:gemini-4-neon"), "Antigravity · Gemini 4 Neon");
    assert.equal(formatModelLabel("openai/gpt-4o"), "OpenAI · GPT-4o");
    assert.equal(formatModelLabel("qwen2.5:14b"), "Qwen2.5 · 14B");
    assert.equal(formatModelLabel("qwen2.5-coder:7b"), "Qwen2.5 Coder · 7B");

    // Prefixes harness onto metaLabel when missing
    assert.equal(formatModelLabel("codex:gpt-6-luna", "GPT-6 Luna"), "Codex · GPT-6 Luna");
    assert.equal(formatModelLabel("codex:gpt-6-luna", "Codex Custom"), "Codex Custom");
  });

  it("normalizeModelItems deduplicates ids and upgrades fallback source and missing labels", () => {
    const out = normalizeModelItems(
      ["", "  ", { id: "openai/gpt-4o" }],
      [
        { id: "openai/gpt-4o", label: "GPT-4o Live", source: "live", group: "cloud", created: 100 },
        { id: "qwen2.5:14b", source: "recent" },
        { id: "qwen2.5:14b", label: "Ignored overwrite", source: "fallback" },
      ]
    );

    assert.equal(out.length, 2);
    assert.deepEqual(out[0], {
      id: "openai/gpt-4o",
      label: "GPT-4o Live",
      source: "live",
      group: "",
      created: 0,
    });
    assert.deepEqual(out[1], {
      id: "qwen2.5:14b",
      label: "Ignored overwrite",
      source: "recent",
      group: "",
      created: 0,
    });
  });

  it("modelChipPicks prioritizes current, then recent, then live, capped at 8", () => {
    const choices = Array.from({ length: 10 }, (_, i) => ({
      id: `model-${i}`,
      label: `Model ${i}`,
      source: i >= 5 ? "live" : "fallback",
    }));
    const picks = modelChipPicks("openai", "model-2", choices, ["model-4", "model-0"]);
    assert.equal(picks.length, 8);
    assert.deepEqual(
      picks.map((p) => p.id),
      ["model-2", "model-4", "model-0", "model-5", "model-6", "model-7", "model-8", "model-9"]
    );
    assert.equal(picks[0].label, "Model 2");
  });

  it("filterModelChoices matches against both raw id and formatted label case-insensitively", () => {
    const choices = [
      { id: "claudeAgent:claude-opus-5-6", label: "" },
      { id: "codex:gpt-6-luna", label: "" },
      { id: "antigravity:gemini-4-neon", label: "" },
    ];
    assert.equal(filterModelChoices(choices, "").length, 3);
    assert.equal(filterModelChoices(choices, "   ").length, 3);

    const byLabel = filterModelChoices(choices, "claude code");
    assert.deepEqual(
      byLabel.map((c) => c.id),
      ["claudeAgent:claude-opus-5-6"]
    );

    const byId = filterModelChoices(choices, "NEON");
    assert.deepEqual(
      byId.map((c) => c.id),
      ["antigravity:gemini-4-neon"]
    );

    assert.deepEqual(filterModelChoices(choices, "nonexistent"), []);
  });

  it("typedCloudKey returns empty for non-cloud providers and trims cloud keys", () => {
    const input = { value: "  sk-cloud-123  " };
    assert.equal(typedCloudKey(input, "openai"), "sk-cloud-123");
    assert.equal(typedCloudKey(input, "anthropic"), "sk-cloud-123");
    assert.equal(typedCloudKey(input, "google_gemini"), "sk-cloud-123");
    assert.equal(typedCloudKey(input, "openrouter"), "sk-cloud-123");
    assert.equal(typedCloudKey(input, "custom_openai"), "sk-cloud-123");

    assert.equal(typedCloudKey(input, "ollama"), "");
    assert.equal(typedCloudKey(input, "lmstudio"), "");
    assert.equal(typedCloudKey(input, "claude_code"), "");
    assert.equal(typedCloudKey(input, "t3_code"), "");
    assert.equal(typedCloudKey(input, "opencode"), "");
    assert.equal(typedCloudKey(null, "openai"), "");
  });

  it("guardKeyForBaseUrl delegates to origin check and clears key on origin change", () => {
    const keyEl = { value: "sk-abc", dataset: { origin: "https://api.example.com" } };
    assert.equal(guardKeyForBaseUrl(keyEl, "https://api.example.com/v1"), false);
    assert.equal(keyEl.value, "sk-abc");

    assert.equal(guardKeyForBaseUrl(keyEl, "https://other.example.com/v1"), true);
    assert.equal(keyEl.value, "");
    assert.equal(keyEl.dataset.origin, undefined);
  });

  it("describeModelDiscovery describes unsupported, missing key, live, cached, fallback, note, and warning", () => {
    assert.equal(describeModelDiscovery("openai", null, "", { supportsDiscovery: false }), "");
    assert.match(describeModelDiscovery("openai", null, "", { needsKey: true }), /Enter API key & click Refresh Models/);
    assert.equal(describeModelDiscovery("ollama", null, "", { needsKey: false }), "");

    const live = describeModelDiscovery("openai", { live: true, cached: false, items: [{ id: "a" }] }, "sk");
    assert.equal(live, "Live · 1 model from OpenAI API");

    const cached = describeModelDiscovery(
      "openrouter",
      {
        live: true,
        cached: true,
        items: [{ id: "a" }, { id: "b" }],
        note: "auto-refreshed",
        warning: "partial list",
      },
      "sk"
    );
    assert.equal(cached, "Cached · 2 models from OpenRouter · auto-refreshed · ⚠ partial list");

    const needKey = describeModelDiscovery("anthropic", { live: false, needsApiKey: true, items: [] }, "");
    assert.match(needKey, /Enter API key & click Refresh Models/);

    const fallback = describeModelDiscovery("ollama", { live: false, needsApiKey: false, items: [] }, "");
    assert.match(fallback, /Fallback defaults/);
  });
});
