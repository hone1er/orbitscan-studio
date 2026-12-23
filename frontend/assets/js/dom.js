// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Safe DOM builders, modal stack, toast notifications, and URL/key hygiene utilities.
 * Strictly uses createElement + textContent / replaceChildren (zero innerHTML with untrusted data).
 */

export function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * Create a DOM element safely without innerHTML.
 * `attrs` supports `className`, `text`, `dataset`, `style` (object or string), `on` (event map),
 * boolean props (`disabled`, `hidden`, `checked`, `open`), or standard attributes.
 */
export function el(tag, attrs = null, ...children) {
  const node = document.createElement(tag);
  if (attrs && typeof attrs === "object") {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "className" || k === "class") {
        node.className = String(v);
      } else if (k === "text" || k === "textContent") {
        node.textContent = String(v);
      } else if (k === "dataset" && typeof v === "object") {
        for (const [dk, dv] of Object.entries(v)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
      } else if (k === "style") {
        if (typeof v === "string") node.style.cssText = v;
        else if (typeof v === "object") Object.assign(node.style, v);
      } else if (k === "on" && typeof v === "object") {
        for (const [evName, fn] of Object.entries(v)) {
          if (typeof fn === "function") node.addEventListener(evName, fn);
        }
      } else if (k === "disabled" || k === "hidden" || k === "checked" || k === "open" || k === "readOnly") {
        node[k] = Boolean(v);
      } else if (k === "value" || k === "type" || k === "id" || k === "name" || k === "placeholder" || k === "href" || k === "target" || k === "rel" || k === "title" || k === "tabIndex") {
        node[k] = v;
      } else {
        node.setAttribute(k, v === true ? "" : String(v));
      }
    }
  }
  const flat = children.flat();
  for (const child of flat) {
    if (child === null || child === undefined || child === false) continue;
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

export function setText(target, text) {
  const node = typeof target === "string" ? document.getElementById(target) : target;
  if (node) node.textContent = String(text ?? "");
  return node;
}

export function clearNode(target) {
  const node = typeof target === "string" ? document.getElementById(target) : target;
  if (node) {
    if (typeof node.replaceChildren === "function") node.replaceChildren();
    else while (node.firstChild) node.removeChild(node.firstChild);
  }
  return node;
}

export function urlOrigin(raw) {
  const text = String(raw ?? "").trim();
  try {
    return new URL(text).origin;
  } catch (_) {
    return text.toLowerCase();
  }
}

export function clearTypedKeyEl(keyEl) {
  if (!keyEl) return;
  keyEl.value = "";
  if (keyEl.dataset) delete keyEl.dataset.origin;
}

export function guardKeyElForBaseUrl(keyEl, baseUrlValue) {
  if (!keyEl?.value) return false;
  if (urlOrigin(baseUrlValue) === keyEl.dataset?.origin) return false;
  clearTypedKeyEl(keyEl);
  return true;
}

export function cacheBustUrl(url) {
  const origin = typeof location !== "undefined" && location?.origin ? location.origin : "http://127.0.0.1";
  const u = new URL(url, origin);
  u.searchParams.set("t", String(Date.now()));
  return u.pathname + u.search;
}

export function formatBytes(n) {
  if (!n) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export const TOAST_TONES = { success: "ok", pass: "ok", bad: "error", failed: "error" };

export function showToast(title, body = "", tone = "info", durationMs = 4500, action = null) {
  const stack = typeof document !== "undefined" ? document.getElementById("toastStack") : null;
  if (!stack) return;
  // Deduplicate by title & cap stack to 3 visible toasts so forms stay unobstructed
  Array.from(stack.children || []).forEach((existing) => {
    if (existing.dataset?.toastTitle === String(title)) existing.remove();
  });
  while ((stack.children || []).length >= 3) {
    stack.firstElementChild?.remove();
  }
  const item = document.createElement("div");
  item.className = `toast-item ${TOAST_TONES[tone] || tone}`;
  item.dataset.toastTitle = String(title);

  const head = document.createElement("div");
  head.className = "toast-head";
  const titleEl = document.createElement("div");
  titleEl.className = "t-title";
  titleEl.textContent = String(title ?? "");
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.setAttribute("aria-label", "Dismiss notification");
  closeBtn.textContent = "×";
  closeBtn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    item.remove();
  });
  head.appendChild(titleEl);
  head.appendChild(closeBtn);
  item.appendChild(head);

  if (body) {
    const bodyEl = document.createElement("div");
    bodyEl.className = "t-body";
    bodyEl.textContent = String(body);
    item.appendChild(bodyEl);
  }
  if (action && typeof action === "object" && typeof action.label === "string" && typeof action.onClick === "function") {
    const actRow = document.createElement("div");
    actRow.className = "toast-actions";
    const actBtn = document.createElement("button");
    actBtn.type = "button";
    actBtn.className = "sm ghost toast-action-btn";
    actBtn.textContent = action.label;
    actBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      item.remove();
      action.onClick();
    });
    actRow.appendChild(actBtn);
    item.appendChild(actRow);
  }
  item.addEventListener("click", () => item.remove());
  stack.appendChild(item);
  setTimeout(() => {
    if (item.parentNode) item.remove();
  }, durationMs);
}

export const modalStack = [];

export function anyModalOpen() {
  return Boolean(typeof document !== "undefined" && document.querySelector(".modal-backdrop.show"));
}

/** Show a dialog above any other. `onEscape` closes it, and may ask the user first. */
export function openModal(modal, onEscape) {
  if (!modal) return;
  const at = modalStack.findIndex((m) => m.modal === modal);
  const opener = at >= 0 ? modalStack.splice(at, 1)[0].opener : document.activeElement;
  const below = modalStack.at(-1);
  modal.style.zIndex = below ? String(Number(below.modal.style.zIndex) + 1) : "100";
  modalStack.push({ modal, opener, onEscape });
  modal.classList.add("show");
  modal.tabIndex = -1;
  modal.focus({ preventScroll: true });
}

/** Hide a dialog. Focus returns to what opened it, unless another dialog is still above it. */
export function closeModal(modal) {
  if (!modal) return;
  const at = modalStack.findIndex((m) => m.modal === modal);
  if (at < 0) {
    modal.classList.remove("show");
    modal.style.zIndex = "";
    return;
  }
  const [{ opener }] = modalStack.splice(at, 1);
  modal.classList.remove("show");
  modal.style.zIndex = "";
  if (at < modalStack.length) return;
  const below = modalStack.at(-1)?.modal;
  if (opener?.isConnected && (!below || below.contains(opener))) opener.focus({ preventScroll: true });
  else below?.focus({ preventScroll: true });
}

export function focusableIn(modal) {
  return Array.from(
    modal.querySelectorAll('a[href], button, input, select, textarea, summary, [tabindex]:not([tabindex="-1"])')
  ).filter(
    (node) =>
      !node.disabled &&
      node.tabIndex >= 0 &&
      (node.checkVisibility ? node.checkVisibility({ visibilityProperty: true }) : node.getClientRects().length > 0)
  );
}

/** Escape closes only the topmost dialog, and Tab stays inside it. */
export function handleModalKeydown(e) {
  const top = modalStack.at(-1);
  if (!top || e.isComposing) return;
  if (e.key === "Escape") {
    e.preventDefault();
    top.onEscape();
  } else if (e.key === "Tab") {
    const items = focusableIn(top.modal);
    const from = document.activeElement;
    const leaving = from === top.modal || !top.modal.contains(from) || from === (e.shiftKey ? items[0] : items.at(-1));
    if (!leaving) return;
    e.preventDefault();
    (e.shiftKey ? items.at(-1) : items[0])?.focus();
  }
}

export async function copyTextToClipboard(text, okTitle, okBody = "", toastFn = showToast) {
  try {
    if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
    await navigator.clipboard.writeText(String(text));
    toastFn(okTitle, okBody, "ok");
    return true;
  } catch (_) {
    toastFn("Couldn't copy", "The browser blocked the clipboard. Select the text and copy it yourself.", "warn");
    return false;
  }
}

export function clickHiddenLink(href, downloadName = null) {
  const a = document.createElement("a");
  a.href = href;
  if (downloadName !== null) a.download = downloadName;
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
