// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Reusable AI Provider / Model Override picker for Stage 4 Extensions and Pipelines.
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

const SOURCE_TAGS = Object.freeze({
  live: "Live",
  recent: "Recent",
  default: "Default",
  builtin: "Default",
});

export function resolveEffectiveOverrideProvider(selectedProvider, studioAgent = null, cadConfig = null) {
  return String(selectedProvider || studioAgent?.ai_provider || cadConfig?.ai_provider || "")
    .trim()
    .toLowerCase();
}

export function buildOverrideProviderOptions(manifestOptions = [], studioAgent = null, cadProviders = []) {
  const activeProv = String(studioAgent?.provider_name || studioAgent?.ai_provider || "").trim();
  const activeModel = String(studioAgent?.model || "").trim();
  const sameLabel = activeProv
    ? `Same as Studio (${activeProv}${activeModel ? ` · ${activeModel}` : ""})`
    : "Same as Studio";
  const localExecOff = studioAgent?.local_exec_enabled === false;

  const byId = new Map();
  const order = [];
  const upsert = (id, raw = {}) => {
    const cleanId = String(id || "").trim().toLowerCase();
    if (!cleanId || cleanId === "external_agent") return;
    if (!byId.has(cleanId)) {
      byId.set(cleanId, {
        value: cleanId,
        baseLabel: cleanId,
        ready: undefined,
        kind: "",
        needsLocalExec: false,
      });
      order.push(cleanId);
    }
    const rec = byId.get(cleanId);
    if (raw.label && (!rec.baseLabel || rec.baseLabel === cleanId)) {
      rec.baseLabel = String(raw.label).trim();
    }
    if (typeof raw.ready === "boolean") rec.ready = raw.ready;
    if (raw.kind) rec.kind = String(raw.kind).trim().toLowerCase();
    if (typeof raw.needsLocalExec === "boolean") rec.needsLocalExec = raw.needsLocalExec;
  };

  for (const p of Array.isArray(studioAgent?.available_providers) ? studioAgent.available_providers : []) {
    if (!p || !p.id) continue;
    upsert(p.id, {
      label: p.name || p.id,
      ready: typeof p.ready === "boolean" ? p.ready : undefined,
      kind: p.kind,
      needsLocalExec: typeof p.needs_local_exec === "boolean" ? p.needs_local_exec : p.kind === "harness",
    });
  }

  for (const p of Array.isArray(cadProviders) ? cadProviders : []) {
    if (!p || !p.id || p.kind === "external") continue;
    upsert(p.id, {
      label: p.name || p.id,
      kind: p.kind,
      needsLocalExec: p.kind === "harness",
    });
  }

  for (const opt of Array.isArray(manifestOptions) ? manifestOptions : []) {
    const val = opt && typeof opt === "object" ? opt.value : opt;
    const lbl = opt && typeof opt === "object" ? opt.label : opt;
    if (!String(val || "").trim()) continue;
    upsert(val, { label: lbl });
  }

  const out = [{ value: "", label: sameLabel, ready: true, kind: "", needsLocalExec: false }];
  for (const id of order) {
    const rec = byId.get(id);
    let label = rec.baseLabel || id;
    if (rec.needsLocalExec && localExecOff) {
      label += rec.ready === false ? " (not installed)" : " (local exec off)";
    } else if (rec.ready === false) {
      label += " (not configured)";
    }
    out.push({
      value: rec.value,
      label,
      ready: rec.ready,
      kind: rec.kind,
      needsLocalExec: rec.needsLocalExec,
    });
  }
  return out;
}

export function buildOverrideModelMenuItems({
  choices = [],
  recentModels = [],
  filter = "",
  typedValue = "",
  formatLabel = (id, label) => label || id,
} = {}) {
  const recentSet = new Set(
    (Array.isArray(recentModels) ? recentModels : []).map((m) => String(m || "").trim()).filter(Boolean)
  );
  const seen = new Set();
  const normalized = [];
  for (const raw of Array.isArray(choices) ? choices : []) {
    const obj = typeof raw === "string" ? { id: raw, label: "", source: "" } : (raw && typeof raw === "object" ? raw : null);
    const id = String(obj?.id || "").trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const label = String(formatLabel(id, obj?.label || "") || id);
    const src = String(obj?.source || "").trim().toLowerCase();
    const tag = SOURCE_TAGS[src] || (recentSet.has(id) ? "Recent" : "");
    normalized.push({ id, label, tag, custom: false });
  }
  const needle = String(filter || "").trim().toLowerCase();
  const rows = normalized.filter(
    (r) => !needle || r.id.toLowerCase().includes(needle) || r.label.toLowerCase().includes(needle)
  );
  const typed = String(typedValue || "").trim();
  if (typed && !seen.has(typed)) {
    rows.push({ id: typed, label: `Use custom model: ${typed}`, tag: "", custom: true });
  }
  return rows;
}

export function mountAgentOverrideModelPicker({
  doc = typeof document !== "undefined" ? document : null,
  win = typeof window !== "undefined" ? window : null,
  wrapEl,
  labelEl,
  inputEl,
  getProviderId = () => "",
  getChoices = () => [],
  getRecentModels = () => [],
  getDefaultModel = () => "",
  getStatusText = () => "",
  supportsDiscovery = () => true,
  needsKey = () => false,
  fetchModels = async () => null,
  formatLabel = (id, label) => label || id,
  onValueChange = () => {},
} = {}) {
  if (!doc || !wrapEl || !inputEl) {
    return { syncForProvider: () => {}, close: () => {}, destroy: () => {} };
  }

  let destroyed = false;
  let open = false;
  let filter = "";
  let activeIdx = -1;
  let menuItems = [];
  let lastProvider = String(getProviderId() || "").trim().toLowerCase();
  let lastKnownIds = new Set(
    (Array.isArray(getChoices(lastProvider)) ? getChoices(lastProvider) : [])
      .map((c) => String((typeof c === "string" ? c : c?.id) || "").trim())
      .filter(Boolean)
  );
  let fetchSeq = 0;

  // Refresh button inside the field label
  let refreshBtn = null;
  if (labelEl) {
    labelEl.style.display = "flex";
    labelEl.style.alignItems = "center";
    labelEl.style.justifyContent = "space-between";
    labelEl.style.gap = "6px";
    refreshBtn = doc.createElement("button");
    refreshBtn.type = "button";
    refreshBtn.className = "s3-refresh-link";
    refreshBtn.title = "Ask the provider for its live model list";
    refreshBtn.textContent = "↻ Refresh list";
    labelEl.appendChild(refreshBtn);
  }

  const combo = doc.createElement("div");
  combo.className = "model-combo";

  const menuId = `${inputEl.id || "overrideModel"}_menu`;
  inputEl.setAttribute("autocomplete", "off");
  inputEl.setAttribute("spellcheck", "false");
  inputEl.setAttribute("role", "combobox");
  inputEl.setAttribute("aria-autocomplete", "list");
  inputEl.setAttribute("aria-expanded", "false");
  inputEl.setAttribute("aria-controls", menuId);

  const toggleBtn = doc.createElement("button");
  toggleBtn.type = "button";
  toggleBtn.className = "model-combo-toggle";
  toggleBtn.setAttribute("tabindex", "-1");
  toggleBtn.setAttribute("aria-label", "Show all models");
  toggleBtn.setAttribute("aria-controls", menuId);
  toggleBtn.setAttribute("aria-expanded", "false");
  toggleBtn.textContent = "▾";

  const menu = doc.createElement("div");
  menu.id = menuId;
  menu.className = "model-menu";
  menu.setAttribute("role", "listbox");
  menu.setAttribute("aria-label", "Override models");
  menu.hidden = true;

  const statusEl = doc.createElement("div");
  statusEl.className = "s1-hint";
  statusEl.style.marginTop = "3px";

  combo.appendChild(inputEl);
  combo.appendChild(toggleBtn);
  wrapEl.appendChild(combo);
  wrapEl.appendChild(menu);
  wrapEl.appendChild(statusEl);

  function rememberKnownIds(provId) {
    const list = getChoices(provId) || [];
    lastKnownIds = new Set(
      list.map((c) => String((typeof c === "string" ? c : c?.id) || "").trim()).filter(Boolean)
    );
  }

  function updateChrome() {
    const provId = String(getProviderId() || "").trim().toLowerCase();
    const defModel = String(getDefaultModel(provId) || "").trim();
    inputEl.placeholder = defModel
      ? `Default: ${defModel} (or pick/type any model ID)`
      : "Pick a live model or type any model ID…";
    if (refreshBtn) {
      refreshBtn.hidden = !provId || !supportsDiscovery(provId);
    }
    statusEl.textContent = String(getStatusText(provId) || "");
  }

  function placeMenu() {
    if (!open || !win || typeof combo.getBoundingClientRect !== "function") return;
    const r = combo.getBoundingClientRect();
    if (r.bottom < 0 || r.top > (win.innerHeight || 900)) {
      closeMenu();
      return;
    }
    const vh = win.innerHeight || 900;
    const vw = win.innerWidth || 1280;
    const below = vh - r.bottom - 8;
    const above = r.top - 8;
    const up = below < 200 && above > below;
    const width = Math.max(r.width || 240, 260);
    menu.style.left = `${Math.max(8, Math.min(r.left || 8, vw - width - 8))}px`;
    menu.style.width = `${Math.min(width, vw - 16)}px`;
    menu.style.maxHeight = `${Math.max(120, Math.min(320, up ? above : below))}px`;
    menu.style.top = up ? "" : `${(r.bottom || 0) + 4}px`;
    menu.style.bottom = up ? `${vh - (r.top || 0) + 4}px` : "";
  }

  function chooseItem(id) {
    inputEl.value = id;
    onValueChange(id);
    closeMenu();
  }

  function renderMenu() {
    const provId = String(getProviderId() || "").trim().toLowerCase();
    menuItems = buildOverrideModelMenuItems({
      choices: getChoices(provId) || [],
      recentModels: getRecentModels(provId) || [],
      filter,
      typedValue: inputEl.value,
      formatLabel,
    });
    if (activeIdx >= menuItems.length) activeIdx = menuItems.length - 1;
    const cur = String(inputEl.value || "").trim();
    const rows = menuItems.map((item, i) => {
      const row = doc.createElement("div");
      row.id = `${menuId}-opt-${i}`;
      row.className = "model-menu-option" + (item.custom ? " custom" : "") + (i === activeIdx ? " active" : "");
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(item.id === cur));

      const lblSpan = doc.createElement("span");
      lblSpan.className = "model-menu-label";
      lblSpan.textContent = item.label;
      row.appendChild(lblSpan);

      if (!item.custom) {
        const idSpan = doc.createElement("span");
        idSpan.className = "model-menu-id";
        idSpan.textContent = item.id;
        row.appendChild(idSpan);
      }
      if (item.tag) {
        const tagSpan = doc.createElement("span");
        tagSpan.className = "model-menu-tag";
        tagSpan.textContent = item.tag;
        row.appendChild(tagSpan);
      }
      row.addEventListener("mousedown", (e) => {
        e.preventDefault();
        chooseItem(item.id);
      });
      return row;
    });
    if (!menuItems.length || (menuItems.length === 1 && menuItems[0].custom)) {
      const empty = doc.createElement("div");
      empty.className = "model-menu-empty";
      empty.textContent = filter ? "No listed model matches" : "No models listed yet · type any model ID";
      rows.unshift(empty);
    }
    menu.replaceChildren(...rows);
    if (activeIdx >= 0) {
      inputEl.setAttribute("aria-activedescendant", `${menuId}-opt-${activeIdx}`);
    } else {
      inputEl.removeAttribute("aria-activedescendant");
    }
  }

  function openMenu(nextFilter = "") {
    if (destroyed) return;
    open = true;
    filter = nextFilter;
    activeIdx = -1;
    menu.hidden = false;
    inputEl.setAttribute("aria-expanded", "true");
    toggleBtn.setAttribute("aria-expanded", "true");
    renderMenu();
    placeMenu();
  }

  function closeMenu() {
    if (!open) return;
    open = false;
    activeIdx = -1;
    menu.hidden = true;
    inputEl.setAttribute("aria-expanded", "false");
    toggleBtn.setAttribute("aria-expanded", "false");
    inputEl.removeAttribute("aria-activedescendant");
  }

  function triggerFetch(provId, { force = false } = {}) {
    if (!provId || !supportsDiscovery(provId) || needsKey(provId)) {
      updateChrome();
      return;
    }
    const seq = ++fetchSeq;
    statusEl.textContent = `Fetching models for ${provId}…`;
    Promise.resolve(fetchModels(provId, { force }))
      .then(() => {
        if (destroyed || seq !== fetchSeq) return;
        const curProv = String(getProviderId() || "").trim().toLowerCase();
        if (curProv !== provId) return;
        rememberKnownIds(provId);
        updateChrome();
        if (open) renderMenu();
      })
      .catch((err) => {
        if (destroyed || seq !== fetchSeq) return;
        statusEl.textContent = `Couldn't load models (${err?.message || "error"}) · Type any model ID`;
      });
  }

  function syncForProvider({ clearStaleModel = false } = {}) {
    if (destroyed) return;
    const provId = String(getProviderId() || "").trim().toLowerCase();
    const changed = provId !== lastProvider;
    if (clearStaleModel && changed) {
      const curVal = String(inputEl.value || "").trim();
      if (!curVal || lastKnownIds.has(curVal)) {
        inputEl.value = "";
        onValueChange("");
      }
    }
    lastProvider = provId;
    rememberKnownIds(provId);
    updateChrome();
    if (open) renderMenu();
    triggerFetch(provId, { force: false });
  }

  const onFocus = () => {
    openMenu("");
    const provId = String(getProviderId() || "").trim().toLowerCase();
    if (provId && supportsDiscovery(provId) && !needsKey(provId)) {
      triggerFetch(provId, { force: false });
    }
  };
  const onClick = () => {
    if (!open) openMenu("");
  };
  const onInput = () => {
    onValueChange(inputEl.value);
    if (!open) openMenu(inputEl.value);
    else {
      filter = inputEl.value;
      activeIdx = -1;
      renderMenu();
    }
  };
  const onKeyDown = (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) openMenu("");
      if (!menuItems.length) return;
      activeIdx = e.key === "ArrowDown"
        ? Math.min(activeIdx + 1, menuItems.length - 1)
        : Math.max(activeIdx - 1, 0);
      renderMenu();
    } else if (e.key === "Enter" && open) {
      e.preventDefault();
      if (activeIdx >= 0 && menuItems[activeIdx]) {
        chooseItem(menuItems[activeIdx].id);
      } else {
        closeMenu();
      }
    } else if (e.key === "Escape" && open) {
      e.preventDefault();
      closeMenu();
    }
  };
  const onBlur = () => {
    if (win?.setTimeout) win.setTimeout(() => closeMenu(), 80);
    else closeMenu();
  };
  const onToggleMouseDown = (e) => {
    e.preventDefault();
    if (open) closeMenu();
    else {
      inputEl.focus?.();
      openMenu("");
    }
  };
  const onRefreshClick = () => {
    const provId = String(getProviderId() || "").trim().toLowerCase();
    triggerFetch(provId, { force: true });
  };
  const onScrollOrResize = () => placeMenu();

  inputEl.addEventListener("focus", onFocus);
  inputEl.addEventListener("click", onClick);
  inputEl.addEventListener("input", onInput);
  inputEl.addEventListener("keydown", onKeyDown);
  inputEl.addEventListener("blur", onBlur);
  toggleBtn.addEventListener("mousedown", onToggleMouseDown);
  refreshBtn?.addEventListener("click", onRefreshClick);
  win?.addEventListener?.("scroll", onScrollOrResize, true);
  win?.addEventListener?.("resize", onScrollOrResize);

  updateChrome();

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    closeMenu();
    inputEl.removeEventListener("focus", onFocus);
    inputEl.removeEventListener("click", onClick);
    inputEl.removeEventListener("input", onInput);
    inputEl.removeEventListener("keydown", onKeyDown);
    inputEl.removeEventListener("blur", onBlur);
    toggleBtn.removeEventListener("mousedown", onToggleMouseDown);
    refreshBtn?.removeEventListener("click", onRefreshClick);
    win?.removeEventListener?.("scroll", onScrollOrResize, true);
    win?.removeEventListener?.("resize", onScrollOrResize);
  }

  return { syncForProvider, close: closeMenu, destroy };
}
