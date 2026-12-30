// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Consistent collapsible section cards for OrbitScan Studio across Stages 1-4.
 *
 * Strictly uses createElement / textContent — zero raw HTML string injection.
 */

export const COLLAPSED_CARDS_STORAGE_KEY = "orbitscan_collapsed_cards_v1";

function readCollapsedMap(storage, storageKey) {
  if (!storage || typeof storage.getItem !== "function") return {};
  try {
    const raw = storage.getItem(storageKey);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const clean = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (v === true && typeof k === "string" && k) clean[k] = true;
    }
    return clean;
  } catch (_) {
    return {};
  }
}

function writeCollapsedMap(storage, storageKey, map) {
  if (!storage || typeof storage.setItem !== "function") return;
  try {
    storage.setItem(storageKey, JSON.stringify(map));
  } catch (_) {
    // Ignore storage quota or private-mode errors
  }
}

function isInteractiveNode(node) {
  if (!node || node.nodeType !== 1) return false;
  const tag = String(node.tagName || "").toUpperCase();
  if (tag === "BUTTON" || tag === "A" || tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return true;
  if (typeof node.querySelector === "function") {
    return Boolean(node.querySelector("button, a, input, select, textarea"));
  }
  return false;
}

function findCardHeader(card) {
  const kids = Array.from(card.children || []);
  for (const el of kids) {
    if (el.hasAttribute?.("data-card-header") || el.classList?.contains("panel-title")) {
      return el;
    }
  }
  return null;
}

function findTitleCandidate(header) {
  const kids = Array.from(header.children || []);
  if (!kids.length) return null;
  for (const el of kids) {
    if (!isInteractiveNode(el)) return el;
  }
  return null;
}

export function initCollapsibleCards({
  doc = typeof document !== "undefined" ? document : null,
  storage = typeof window !== "undefined" ? window.localStorage : null,
  storageKey = COLLAPSED_CARDS_STORAGE_KEY,
} = {}) {
  if (!doc || typeof doc.querySelectorAll !== "function") {
    return { setCollapsed() {}, isCollapsed: () => false, sync() {} };
  }

  const savedMap = readCollapsedMap(storage, storageKey);
  const registry = new Map();

  function applyCardState(key, collapsed, { persist = false } = {}) {
    const entry = registry.get(key);
    if (!entry) return;
    const isCol = Boolean(collapsed);
    entry.card.classList.toggle("is-collapsed", isCol);
    entry.body.hidden = isCol;
    entry.toggleBtn.setAttribute("aria-expanded", String(!isCol));
    if (persist) {
      if (isCol) savedMap[key] = true;
      else delete savedMap[key];
      writeCollapsedMap(storage, storageKey, savedMap);
    }
  }

  function setupCard(card) {
    if (!card || card.dataset?.collapsibleInit === "1") return;
    const key = String(card.dataset?.collapsibleCard || "").trim();
    if (!key || registry.has(key)) return;
    const header = findCardHeader(card);
    if (!header) return;

    const bodyId = `cardBody-${key}`;
    const body = doc.createElement("div");
    body.className = "studio-card-body";
    body.id = bodyId;

    const toMove = Array.from(card.children || []).filter((el) => el !== header);
    for (const el of toMove) {
      body.appendChild(el);
    }
    card.appendChild(body);

    const toggleBtn = doc.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "studio-card-toggle";
    toggleBtn.setAttribute("data-testid", `card-collapse-toggle-${key}`);
    toggleBtn.setAttribute("aria-controls", bodyId);
    toggleBtn.setAttribute("aria-expanded", "true");

    const chev = doc.createElement("span");
    chev.className = "studio-card-chev";
    chev.setAttribute("aria-hidden", "true");
    chev.textContent = "▸";
    toggleBtn.appendChild(chev);

    const titleEl = findTitleCandidate(header);
    if (titleEl) {
      toggleBtn.appendChild(titleEl);
    } else {
      const fallback = doc.createElement("span");
      fallback.textContent = card.dataset?.cardTitle || card.getAttribute?.("aria-label") || "Section";
      toggleBtn.appendChild(fallback);
    }

    header.classList.add("studio-card-header");
    header.insertBefore(toggleBtn, header.firstChild || null);
    card.classList.add("studio-collapsible-card");
    card.dataset.collapsibleInit = "1";

    registry.set(key, { card, header, body, toggleBtn });

    const defaultCollapsed = card.dataset?.defaultCollapsed === "true";
    const initialCollapsed = Object.prototype.hasOwnProperty.call(savedMap, key)
      ? Boolean(savedMap[key])
      : defaultCollapsed;
    applyCardState(key, initialCollapsed, { persist: false });

    toggleBtn.addEventListener("click", (ev) => {
      ev.stopPropagation?.();
      const next = !card.classList.contains("is-collapsed");
      applyCardState(key, next, { persist: true });
    });
  }

  function sync() {
    doc.querySelectorAll("[data-collapsible-card]").forEach((card) => setupCard(card));
  }

  sync();

  return {
    setCollapsed(key, collapsed) {
      applyCardState(String(key || ""), Boolean(collapsed), { persist: true });
    },
    isCollapsed(key) {
      const entry = registry.get(String(key || ""));
      return Boolean(entry?.card?.classList?.contains("is-collapsed"));
    },
    sync,
  };
}
