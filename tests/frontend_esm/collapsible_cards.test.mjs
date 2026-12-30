// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  COLLAPSED_CARDS_STORAGE_KEY,
  initCollapsibleCards,
} from "../../frontend/assets/js/collapsible_cards.js";

function createFakeStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(String(k), String(v)); },
    dump: () => Object.fromEntries(map.entries()),
  };
}

class FakeNode {
  constructor(tag, { id = "", classes = [], attrs = {}, text = "" } = {}) {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.children = [];
    this.parentElement = null;
    this.dataset = {};
    this.attributes = { ...attrs };
    this.hidden = false;
    this.textContent = text;
    this._listeners = new Map();
    const classSet = new Set(classes);
    this._classSet = classSet;
    this.classList = {
      add: (...names) => names.forEach((n) => classSet.add(n)),
      remove: (...names) => names.forEach((n) => classSet.delete(n)),
      toggle: (n, force) => {
        const next = force === undefined ? !classSet.has(n) : Boolean(force);
        if (next) classSet.add(n);
        else classSet.delete(n);
        return next;
      },
      contains: (n) => classSet.has(n),
    };
    if (attrs["data-collapsible-card"]) this.dataset.collapsibleCard = attrs["data-collapsible-card"];
    if (attrs["data-default-collapsed"]) this.dataset.defaultCollapsed = attrs["data-default-collapsed"];
  }
  get className() {
    return Array.from(this._classSet).join(" ");
  }
  set className(val) {
    this._classSet.clear();
    String(val || "").split(/\s+/).filter(Boolean).forEach((n) => this._classSet.add(n));
  }
  appendChild(child) {
    if (child.parentElement) {
      const idx = child.parentElement.children.indexOf(child);
      if (idx >= 0) child.parentElement.children.splice(idx, 1);
    }
    child.parentElement = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child, ref) {
    if (child.parentElement) {
      const idx = child.parentElement.children.indexOf(child);
      if (idx >= 0) child.parentElement.children.splice(idx, 1);
    }
    child.parentElement = this;
    if (!ref) {
      this.children.push(child);
      return child;
    }
    const rIdx = this.children.indexOf(ref);
    if (rIdx < 0) this.children.push(child);
    else this.children.splice(rIdx, 0, child);
    return child;
  }
  get firstChild() {
    return this.children[0] || null;
  }
  hasAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name);
  }
  setAttribute(name, val) {
    this.attributes[name] = String(val);
    if (name === "id") this.id = String(val);
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
  }
  querySelector(selector) {
    const tags = selector.split(",").map((s) => s.trim().toUpperCase());
    for (const c of this.children) {
      if (tags.includes(c.tagName)) return c;
      const found = c.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  click() {
    const list = this._listeners.get("click") || [];
    const ev = { stopPropagation() {} };
    list.forEach((fn) => fn(ev));
  }
}

function buildFakeDoc(cards) {
  return {
    createElement: (tag) => new FakeNode(tag),
    querySelectorAll: (sel) => (sel === "[data-collapsible-card]" ? cards : []),
  };
}

describe("collapsible_cards.js", () => {
  it("wraps title without nesting sibling buttons and toggles/persists collapsed state", () => {
    const card = new FakeNode("div", { id: "radarPanel", attrs: { "data-collapsible-card": "s1-radar" } });
    const header = new FakeNode("div", { classes: ["panel-title"] });
    const titleSpan = new FakeNode("span", { text: "Coverage Radar" });
    const actionBtn = new FakeNode("button", { text: "Clear" });
    header.appendChild(titleSpan);
    header.appendChild(actionBtn);
    const bodyContent = new FakeNode("div", { text: "Chart" });
    card.appendChild(header);
    card.appendChild(bodyContent);

    const storage = createFakeStorage();
    const doc = buildFakeDoc([card]);
    const api = initCollapsibleCards({ doc, storage });

    assert.equal(card.classList.contains("studio-collapsible-card"), true);
    assert.equal(api.isCollapsed("s1-radar"), false);

    const toggleBtn = header.children[0];
    assert.equal(toggleBtn.tagName, "BUTTON");
    assert.equal(toggleBtn.getAttribute("data-testid"), "card-collapse-toggle-s1-radar");
    assert.equal(toggleBtn.getAttribute("aria-expanded"), "true");
    // Title moved inside toggle button, sibling action button stayed OUTSIDE!
    assert.equal(toggleBtn.children[1], titleSpan);
    assert.equal(header.children[1], actionBtn);

    const body = card.children[1];
    assert.equal(body.classList.contains("studio-card-body"), true);
    assert.equal(body.children[0], bodyContent);
    assert.equal(body.hidden, false);

    // Click collapses & persists
    toggleBtn.click();
    assert.equal(api.isCollapsed("s1-radar"), true);
    assert.equal(card.classList.contains("is-collapsed"), true);
    assert.equal(body.hidden, true);
    assert.equal(toggleBtn.getAttribute("aria-expanded"), "false");
    assert.deepEqual(JSON.parse(storage.getItem(COLLAPSED_CARDS_STORAGE_KEY)), { "s1-radar": true });

    // Re-init on fresh card restores collapsed state
    const card2 = new FakeNode("div", { id: "radarPanel", attrs: { "data-collapsible-card": "s1-radar" } });
    const h2 = new FakeNode("div", { classes: ["panel-title"] });
    h2.appendChild(new FakeNode("span", { text: "Coverage Radar" }));
    card2.appendChild(h2);
    card2.appendChild(new FakeNode("div", { text: "Chart" }));
    const api2 = initCollapsibleCards({ doc: buildFakeDoc([card2]), storage });
    assert.equal(api2.isCollapsed("s1-radar"), true);
    assert.equal(card2.children[1].hidden, true);

    api2.setCollapsed("s1-radar", false);
    assert.equal(api2.isCollapsed("s1-radar"), false);
    assert.equal(card2.children[1].hidden, false);
    assert.deepEqual(JSON.parse(storage.getItem(COLLAPSED_CARDS_STORAGE_KEY)), {});
  });
});
