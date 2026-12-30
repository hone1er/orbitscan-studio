// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Main stage layout for OrbitScan Studio: the phone live view, swapping it with the 3D view, and Maximize.
 *
 * The two viewports, the pins and the live phone frame are single elements. This module only moves them between
 * the main stage and the floating window, so nothing is drawn twice and no state is lost.
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

const clampInt = (v, lo, hi) => Math.max(lo, Math.min(hi, Math.round(Number(v) || 0)));
const STAGE_HEIGHT_STORAGE_KEY = "orbitscan_stage_height_px";
const DEFAULT_STAGE_HEIGHT_PX = 336;

/** Clamp custom 3D viewport height in pixels to a safe usable range for the browser window. */
export function clampStageHeightPx(rawPx, viewportHeightPx = 900) {
  const minH = 200;
  const maxH = Math.max(420, Math.min(920, Math.round((Number(viewportHeightPx) || 900) * 0.82)));
  return clampInt(rawPx, minH, maxH);
}

export function createStageView({
  doc = typeof document !== "undefined" ? document : null,
  win = typeof window !== "undefined" ? window : null,
  scanViewport = null,
  cadViewport = null,
  pinManager = null,
  setLiveViewEnabled = () => {},
  onChange = () => {},
} = {}) {
  let pipOpen = false;
  let swapped = false;
  let maximized = false;
  let crosshair = false;
  let liveEnabled = false;
  let drag = null;
  let resizeDrag = null;
  let customStageHeightPx = null;

  const $ = (id) => doc?.getElementById(id) || null;

  /** Fit both viewports and the pins to the space they have now, and once more after the browser laid it out. */
  function refit() {
    const fit = () => {
      scanViewport?.resize?.();
      cadViewport?.resize?.();
      pinManager?.updateProjectedPositions?.();
    };
    fit();
    win?.requestAnimationFrame?.(fit);
  }

  /** Gather the live canvas, its focus ring, note and focus bar into the one movable phone frame. */
  function mount() {
    const frame = $("studioLiveFrame");
    if (!frame) return;
    for (const id of ["liveViewCanvas", "liveViewFocusRing", "liveViewNote"]) {
      const el = $(id);
      if (el) frame.insertBefore(el, frame.firstChild);
    }
    const bar = $("liveViewFocusBar");
    if (bar) $("studioPhoneControls")?.appendChild(bar);
  }

  function place() {
    const stage = $("studioStageViewportSlot");
    const phoneSlot = $("studioStagePhoneSlot");
    const frame = $("studioLiveFrame");
    const controls = $("studioPhoneControls");
    const pip = $("studioPhonePip");
    const pipStage = $("studioPhonePipStage");
    if (!stage || !phoneSlot || !frame || !pip || !pipStage) return;
    if (swapped) {
      $("studioStagePhoneFrameHost")?.appendChild(frame);
      if (controls) $("studioStagePhoneControls")?.appendChild(controls);
      pipStage.appendChild(stage);
    } else {
      pip.parentElement?.insertBefore(stage, pip.parentElement.firstChild);
      pipStage.appendChild(frame);
      if (controls) pip.appendChild(controls);
    }
    phoneSlot.hidden = !swapped;
    pip.classList.toggle("is-swapped", swapped);
    const title = $("studioPhonePipTitle");
    if (title) title.textContent = swapped ? "3D View" : "iPhone Live View";
    for (const id of ["btnPipSwapView", "btnStageSwapView"]) {
      $(id)?.setAttribute("aria-pressed", String(swapped));
      $(id)?.classList.toggle("active", swapped);
    }
    $("studioStageHost")?.classList.toggle("is-swapped", swapped);
  }

  function syncLiveAndButtons() {
    const phoneActive = pipOpen || swapped;
    const btn = $("btnStagePhonePip");
    btn?.setAttribute("aria-pressed", String(phoneActive));
    btn?.classList.toggle("active", phoneActive);
    const closeBtn = $("btnClosePhonePip");
    if (closeBtn) closeBtn.setAttribute("aria-label", swapped ? "Close 3D View window" : "Close Phone Live View");
    if (phoneActive !== liveEnabled) {
      liveEnabled = phoneActive;
      setLiveViewEnabled(liveEnabled);
    }
  }

  function setPipOpen(open) {
    const next = Boolean(open);
    const wasOpen = pipOpen;
    pipOpen = next;
    const pip = $("studioPhonePip");
    if (pip) pip.hidden = !pipOpen;
    syncLiveAndButtons();
    if (pipOpen && !wasOpen && swapped) refit();
    onChange();
  }

  /** Phone view on the main stage and the 3D view in the floating window, or the other way round. */
  function setSwapped(on) {
    const next = Boolean(on);
    if (next && !pipOpen) {
      pipOpen = true;
      const pip = $("studioPhonePip");
      if (pip) pip.hidden = false;
    }
    if (next === swapped) {
      syncLiveAndButtons();
      onChange();
      return;
    }
    swapped = next;
    pinManager?.closePopover?.();
    place();
    syncLiveAndButtons();
    refit();
    onChange();
  }

  function setMaximized(on) {
    const next = Boolean(on);
    if (next === maximized) return;
    maximized = next;
    doc?.body?.classList.toggle("stage-maximized", maximized);
    const btn = $("btnStageMaximize");
    if (btn) {
      btn.textContent = maximized ? "⤡ Restore" : "⤢ Maximize";
      btn.title = maximized ? "Show the rest of the workspace again (Esc)" : "Fill the workspace with this view (Esc restores)";
      btn.setAttribute("aria-pressed", String(maximized));
      btn.classList.toggle("active", maximized);
    }
    if (maximized) win?.scrollTo?.(0, 0);
    keepPipInside();
    refit();
    onChange();
  }

  function setCrosshair(on) {
    crosshair = Boolean(on);
    const reticle = $("studioPlatterReticle");
    if (reticle) reticle.hidden = !crosshair;
    $("btnPipCrosshair")?.setAttribute("aria-pressed", String(crosshair));
    $("btnPipCrosshair")?.classList.toggle("active", crosshair);
  }

  /** After the stage got smaller, a dragged window must not be left outside it. */
  function keepPipInside() {
    const pip = $("studioPhonePip");
    if (!pip?.style.left) return;
    pip.style.left = "";
    pip.style.top = "";
    pip.style.right = "";
  }

  function bindDrag() {
    const pip = $("studioPhonePip");
    const head = $("studioPhonePipHead");
    const host = $("studioStageHost");
    if (!pip || !head || !host) return;
    head.addEventListener("pointerdown", (ev) => {
      if (ev.target?.closest?.("button")) return;
      const p = pip.getBoundingClientRect();
      const s = host.getBoundingClientRect();
      drag = { dx: ev.clientX - p.left, dy: ev.clientY - p.top, left: s.left, top: s.top, w: s.width - p.width, h: s.height - p.height };
      head.setPointerCapture?.(ev.pointerId);
    });
    head.addEventListener("pointermove", (ev) => {
      if (!drag) return;
      pip.style.left = `${clampInt(ev.clientX - drag.left - drag.dx, 8, Math.max(8, drag.w - 8))}px`;
      pip.style.top = `${clampInt(ev.clientY - drag.top - drag.dy, 8, Math.max(8, drag.h - 8))}px`;
      pip.style.right = "auto";
    });
    for (const type of ["pointerup", "pointercancel"]) head.addEventListener(type, () => { drag = null; });
  }

  function saveStageHeight(px) {
    try {
      if (px === null) win?.localStorage?.removeItem?.(STAGE_HEIGHT_STORAGE_KEY);
      else win?.localStorage?.setItem?.(STAGE_HEIGHT_STORAGE_KEY, String(px));
    } catch {
      // Ignore storage quota or private-browsing restrictions.
    }
  }

  function applyStageHeight(px, { persist = false } = {}) {
    const host = $("studioStageHost");
    const num = Number(px);
    if (!Number.isFinite(num) || num <= 0) return null;
    const h = clampStageHeightPx(num, win?.innerHeight);
    customStageHeightPx = h;
    if (host?.style?.setProperty) {
      host.style.setProperty("--stage-h", `${h}px`);
      host.style.setProperty("--pip-h", `${clampInt(h * 0.36, 96, 220)}px`);
    }
    if (persist) saveStageHeight(h);
    keepPipInside();
    refit();
    return h;
  }

  function resetStageHeight() {
    const host = $("studioStageHost");
    customStageHeightPx = null;
    if (host?.style?.removeProperty) {
      host.style.removeProperty("--stage-h");
      host.style.removeProperty("--pip-h");
    }
    saveStageHeight(null);
    keepPipInside();
    refit();
  }

  function restoreSavedStageHeight() {
    try {
      const raw = win?.localStorage?.getItem?.(STAGE_HEIGHT_STORAGE_KEY);
      if (!raw) return;
      const num = Number(raw);
      if (Number.isFinite(num) && num > 0) applyStageHeight(num, { persist: false });
    } catch {
      // Ignore storage access errors.
    }
  }

  function bindResize() {
    const handle = $("studioStageResizeHandle");
    if (!handle) return;
    handle.addEventListener("pointerdown", (ev) => {
      if (maximized) return;
      const activeSlot = swapped ? $("studioStagePhoneSlot") : $("studioStageViewportSlot");
      const slotH = activeSlot?.getBoundingClientRect?.()?.height;
      const startH = Number.isFinite(slotH) && slotH > 0 ? slotH : (customStageHeightPx ?? DEFAULT_STAGE_HEIGHT_PX);
      resizeDrag = { startY: ev.clientY, startH };
      handle.classList?.add("is-resizing");
      if (doc?.body?.style) doc.body.style.userSelect = "none";
      handle.setPointerCapture?.(ev.pointerId);
      ev.preventDefault?.();
    });
    handle.addEventListener("pointermove", (ev) => {
      if (!resizeDrag) return;
      applyStageHeight(resizeDrag.startH + (ev.clientY - resizeDrag.startY), { persist: false });
    });
    const endResize = () => {
      if (!resizeDrag) return;
      resizeDrag = null;
      handle.classList?.remove("is-resizing");
      if (doc?.body?.style) doc.body.style.userSelect = "";
      if (customStageHeightPx !== null) saveStageHeight(customStageHeightPx);
    };
    for (const type of ["pointerup", "pointercancel"]) handle.addEventListener(type, endResize);
    handle.addEventListener("dblclick", () => {
      if (!maximized) resetStageHeight();
    });
    handle.addEventListener("keydown", (ev) => {
      if (maximized) return;
      const activeSlot = swapped ? $("studioStagePhoneSlot") : $("studioStageViewportSlot");
      const curH = customStageHeightPx ?? (activeSlot?.getBoundingClientRect?.()?.height || DEFAULT_STAGE_HEIGHT_PX);
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        applyStageHeight(curH + 24, { persist: true });
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        applyStageHeight(curH - 24, { persist: true });
      } else if (ev.key === "Home" || ev.key === "Enter") {
        ev.preventDefault();
        resetStageHeight();
      }
    });
  }

  function bind() {
    restoreSavedStageHeight();
    $("btnStagePhonePip")?.addEventListener("click", () => {
      if (swapped) {
        swapped = false;
        pipOpen = false;
        const pip = $("studioPhonePip");
        if (pip) pip.hidden = true;
        pinManager?.closePopover?.();
        place();
        syncLiveAndButtons();
        refit();
        onChange();
      } else {
        setPipOpen(!pipOpen);
      }
    });
    $("btnClosePhonePip")?.addEventListener("click", () => setPipOpen(false));
    $("btnPipSwapView")?.addEventListener("click", () => setSwapped(!swapped));
    $("btnStageSwapView")?.addEventListener("click", () => setSwapped(!swapped));
    $("btnStageMaximize")?.addEventListener("click", () => setMaximized(!maximized));
    $("btnPipCrosshair")?.addEventListener("click", () => setCrosshair(!crosshair));
    bindDrag();
    bindResize();
  }

  return {
    mount,
    bind,
    refit,
    setPipOpen,
    setSwapped,
    setMaximized,
    setCrosshair,
    setStageHeight: (px) => applyStageHeight(px, { persist: true }),
    resetStageHeight,
    getStageHeight: () => customStageHeightPx,
    isPipOpen: () => pipOpen,
    isSwapped: () => swapped,
    isMaximized: () => maximized,
  };
}
