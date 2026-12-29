// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * 3D Surface Pin Manager for OrbitScan Studio.
 *
 * Lets users drop numbered pins directly on the 3D viewport (glued to 3D surface
 * coordinates via viewport3d.js screen projection on orbit), type/edit notes in an
 * inline Pin Note Popover beside the pin, delete a single pin or Clear All Pins (with undo),
 * sync removable pin chips across Stage 2/3 and Agent Chat, and format structured
 * revision payloads for POST /api/cad-agent/jobs/{id}/request-changes.
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);

/** Format a single pin's coordinate/deviation summary cleanly. */
export function formatPinSubtitle(pin) {
  const parts = [];
  if (pin?.faceLabel) parts.push(`${pin.faceLabel} face`);
  if (pin?.signedMm != null && Number.isFinite(Number(pin.signedMm))) {
    const d = Number(pin.signedMm);
    parts.push(`${d >= 0 ? "+" : ""}${d.toFixed(2)} mm`);
  }
  if (Array.isArray(pin?.stlPoint) && pin.stlPoint.length >= 3) {
    const coords = pin.stlPoint.map((n) => Number(n || 0).toFixed(1)).join(", ");
    parts.push(`[${coords}] mm`);
  }
  return parts.join(" · ") || "3D surface pin";
}

/**
 * Build revision instructions + structured pins payload for
 * POST /api/cad-agent/jobs/{id}/request-changes.
 */
export function formatPinsForRevision(pins, extraNotes = "") {
  const list = Array.isArray(pins) ? pins : [];
  const lines = [];
  const trimmed = String(extraNotes || "").trim();
  if (trimmed) lines.push(trimmed);
  if (list.length) {
    const pinLines = list.map((p) => {
      const loc = formatPinSubtitle(p);
      const note = String(p.note || "").trim();
      return note
        ? `Pin #${p.seq} (${loc}): ${note}`
        : `Pin #${p.seq} (${loc}): Inspect and match scan geometry at this location.`;
    });
    lines.push(pinLines.join("\n"));
  }
  return {
    instructions: lines.join("\n\n"),
    pins: list.map((p) => ({
      id: p.id,
      seq: p.seq,
      face: p.face || "front",
      face_label: p.faceLabel || "Front",
      stl_point_mm: Array.isArray(p.stlPoint) ? p.stlPoint.map((n) => Number(Number(n || 0).toFixed(3))) : null,
      signed_mm: p.signedMm != null && Number.isFinite(Number(p.signedMm)) ? Number(Number(p.signedMm).toFixed(3)) : null,
      note: String(p.note || "").trim(),
      layer: p.layer || "cad",
    })),
  };
}

/** Where the numbered badge sits relative to the surface point, so the geometry under the pin stays visible. */
export const PIN_LIFT_PX = 30;
export const PIN_LEAN_PX = 13;
const ANCHOR_RADIUS_PX = 7;
const BADGE_RADIUS_PX = 14;
const POPOVER_PAD_PX = 10;
const POPOVER_GAP_PX = 20;
const POPOVER_MIN_W_PX = 210;

/** Center of the lifted badge for a surface point: up and to the right, mirrored when the stage edge is too close. */
export function computePinBadgePosition(anchorX, anchorY, stageW, stageH) {
  const up = anchorY - PIN_LIFT_PX - BADGE_RADIUS_PX >= 2 || anchorY > stageH / 2;
  const right = anchorX + PIN_LEAN_PX + BADGE_RADIUS_PX + 2 <= stageW;
  return {
    x: anchorX + (right ? PIN_LEAN_PX : -PIN_LEAN_PX),
    y: anchorY + (up ? -PIN_LIFT_PX : PIN_LIFT_PX),
  };
}

/**
 * Place the note popover beside a pin. It never covers the surface point or the badge: it goes to the side with
 * room (and gets narrower if it must), and above or below them only on a stage too narrow for either side.
 */
export function computePinPopoverLayout({ anchorX, anchorY, badgeX, badgeY, stageW, stageH, popW = 300, popH = 190 }) {
  const pad = POPOVER_PAD_PX;
  const left = Math.min(anchorX - ANCHOR_RADIUS_PX, badgeX - BADGE_RADIUS_PX);
  const right = Math.max(anchorX + ANCHOR_RADIUS_PX, badgeX + BADGE_RADIUS_PX);
  const top = Math.min(anchorY - ANCHOR_RADIUS_PX, badgeY - BADGE_RADIUS_PX);
  const bottom = Math.max(anchorY + ANCHOR_RADIUS_PX, badgeY + BADGE_RADIUS_PX);
  const roomRight = stageW - pad - (right + POPOVER_GAP_PX);
  const roomLeft = left - POPOVER_GAP_PX - pad;
  const side = roomRight >= popW ? "right" : roomLeft >= popW ? "left" : roomRight >= roomLeft ? "right" : "left";
  const room = side === "right" ? roomRight : roomLeft;

  if (room >= Math.min(popW, POPOVER_MIN_W_PX)) {
    const width = Math.min(popW, room);
    const height = Math.min(popH, stageH - 2 * pad);
    const x = side === "right" ? right + POPOVER_GAP_PX : left - POPOVER_GAP_PX - width;
    const y = clamp(badgeY - 40, pad, Math.max(pad, stageH - height - pad));
    return {
      side,
      left: Math.round(x),
      top: Math.round(y),
      width: Math.floor(width),
      maxHeight: Math.floor(height),
      from: { x: side === "right" ? badgeX + BADGE_RADIUS_PX : badgeX - BADGE_RADIUS_PX, y: badgeY },
      to: { x: side === "right" ? Math.round(x) : Math.round(x + width), y: clamp(badgeY, y + 16, y + height - 16) },
    };
  }

  const roomBelow = stageH - pad - (bottom + POPOVER_GAP_PX);
  const roomAbove = top - POPOVER_GAP_PX - pad;
  const below = roomBelow >= roomAbove;
  const width = Math.min(popW, stageW - 2 * pad);
  const height = Math.min(popH, Math.max(60, below ? roomBelow : roomAbove));
  const x = clamp(anchorX - width / 2, pad, Math.max(pad, stageW - width - pad));
  const y = below ? bottom + POPOVER_GAP_PX : top - POPOVER_GAP_PX - height;
  return {
    side: below ? "below" : "above",
    left: Math.round(x),
    top: Math.round(y),
    width: Math.floor(width),
    maxHeight: Math.floor(height),
    from: { x: badgeX, y: below ? bottom : top },
    to: { x: clamp(badgeX, x + 16, x + width - 16), y: below ? Math.round(y) : Math.round(y + height) },
  };
}

/** Top-left corner for a popover beside a surface point, clamped to the stage. */
export function computePopoverPosition(anchorX, anchorY, stageW, stageH, popW = 300, popH = 190) {
  const badge = computePinBadgePosition(anchorX, anchorY, stageW, stageH);
  const { left, top } = computePinPopoverLayout({
    anchorX, anchorY, badgeX: badge.x, badgeY: badge.y, stageW, stageH, popW, popH,
  });
  return { left, top };
}

/** Mark a text box as a plain note, so password managers and browsers don't offer to fill it. */
export function markAsPlainNote(el) {
  el.setAttribute("autocomplete", "off");
  el.setAttribute("data-1p-ignore", "true");
  el.setAttribute("data-lpignore", "true");
  el.setAttribute("data-bwignore", "true");
  el.setAttribute("data-form-type", "other");
}

/**
 * Create the interactive 3D Pin Manager controller.
 */
export function createPinManager({
  stageEl,
  overlayEl,
  popoverEl,
  getActiveViewport,
  getActiveLayer = () => "cad",
  onChange = () => {},
  onSendPinToAgent = null,
  showToastFn = null,
  doc = typeof document !== "undefined" ? document : null,
} = {}) {
  let pins = [];
  let nextSeq = 1;
  let pinMode = false;
  let openPinId = null;
  let lastClearedBackup = null;
  let currentSessionId = null;
  const markerEls = new Map(); // pin id -> { badge, anchor, leader }
  let connectorEl = null; // from the open pin's badge to its popover

  function getPinById(id) {
    return pins.find((p) => p.id === id) || null;
  }

  function emitChange() {
    renderMarkers();
    renderPopover();
    updateProjectedPositions();
    onChange({
      pins: pins.slice(),
      pinMode,
      openPinId,
      count: pins.length,
    });
  }

  /** Follow the open project. `force` also empties the pins when the same project was started over. */
  function setSession(sessionId, { force = false } = {}) {
    if (!force && sessionId === currentSessionId) return;
    currentSessionId = sessionId || null;
    pins = [];
    nextSeq = 1;
    openPinId = null;
    lastClearedBackup = null;
    if (pinMode) {
      pinMode = false;
      stageEl?.classList?.toggle("pin-mode-active", false);
    }
    markerEls.clear();
    if (overlayEl) overlayEl.replaceChildren();
    if (popoverEl) {
      popoverEl.hidden = true;
      popoverEl.replaceChildren();
    }
    emitChange();
  }

  function setPinMode(on) {
    const next = Boolean(on);
    if (pinMode === next) return pinMode;
    pinMode = next;
    if (stageEl) {
      stageEl.classList.toggle("pin-mode-active", pinMode);
    }
    emitChange();
    return pinMode;
  }

  function togglePinMode() {
    return setPinMode(!pinMode);
  }

  function addPin({
    stlPoint = null,
    viewPoint = null,
    fallbackNorm = null,
    face = "front",
    faceLabel = "Front",
    signedMm = null,
    note = "",
    layer = null,
    openPopover = true,
  } = {}) {
    const seq = nextSeq++;
    const pin = {
      id: `pin_${Date.now()}_${seq}`,
      seq,
      stlPoint: Array.isArray(stlPoint) && stlPoint.length >= 3 ? stlPoint.slice(0, 3).map(Number) : null,
      viewPoint: Array.isArray(viewPoint) && viewPoint.length >= 3 ? viewPoint.slice(0, 3).map(Number) : null,
      fallbackNorm: Array.isArray(fallbackNorm) && fallbackNorm.length >= 2
        ? [clamp(Number(fallbackNorm[0]), 0.06, 0.94), clamp(Number(fallbackNorm[1]), 0.12, 0.88)]
        : [0.5, 0.48],
      face: String(face || "front"),
      faceLabel: String(faceLabel || "Front"),
      signedMm: signedMm != null && Number.isFinite(Number(signedMm)) ? Number(signedMm) : null,
      note: String(note || ""),
      status: "open",
      layer: layer || getActiveLayer() || "cad",
    };
    pins.push(pin);
    if (openPopover) openPinId = pin.id;
    emitChange();
    if (openPopover) focusPopoverInput();
    return pin;
  }

  function updatePinNote(pinId, note) {
    const pin = getPinById(pinId);
    if (!pin) return null;
    pin.note = String(note ?? "");
    // Update marker preview pill without tearing down focused textarea
    const marker = markerEls.get(pin.id)?.badge;
    if (marker) {
      const noteEl = marker.querySelector(".studio-pin-note-preview");
      if (noteEl) {
        const trimmed = pin.note.trim();
        noteEl.textContent = trimmed || `${pin.faceLabel}`;
      }
    }
    onChange({
      pins: pins.slice(),
      pinMode,
      openPinId,
      count: pins.length,
    });
    return pin;
  }

  function deletePin(pinId) {
    const idx = pins.findIndex((p) => p.id === pinId);
    if (idx < 0) return false;
    pins.splice(idx, 1);
    if (openPinId === pinId) openPinId = null;
    emitChange();
    return true;
  }

  function clearAllPins({ silent = false } = {}) {
    if (!pins.length) return 0;
    const count = pins.length;
    lastClearedBackup = pins.map((p) => ({
      ...p,
      stlPoint: p.stlPoint ? p.stlPoint.slice() : null,
      viewPoint: p.viewPoint ? p.viewPoint.slice() : null,
      fallbackNorm: p.fallbackNorm ? p.fallbackNorm.slice() : null,
    }));
    pins = [];
    openPinId = null;
    emitChange();
    if (!silent && typeof showToastFn === "function") {
      showToastFn(
        `Cleared ${count} pin${count === 1 ? "" : "s"}`,
        "You can restore them if that was accidental.",
        "info",
        6500,
        {
          label: "Undo Clear Pins",
          onClick: () => restoreClearedPins(),
        }
      );
    }
    return count;
  }

  function restoreClearedPins() {
    if (!lastClearedBackup || !lastClearedBackup.length) return false;
    pins = lastClearedBackup.map((p) => ({
      ...p,
      stlPoint: p.stlPoint ? p.stlPoint.slice() : null,
      viewPoint: p.viewPoint ? p.viewPoint.slice() : null,
      fallbackNorm: p.fallbackNorm ? p.fallbackNorm.slice() : null,
    }));
    const maxSeq = pins.reduce((m, p) => Math.max(m, Number(p.seq || 0)), 0);
    nextSeq = Math.max(nextSeq, maxSeq + 1);
    lastClearedBackup = null;
    emitChange();
    return true;
  }

  function openPin(pinId) {
    const pin = getPinById(pinId);
    if (!pin) return false;
    openPinId = pin.id;
    emitChange();
    focusPopoverInput();
    return true;
  }

  function closePopover() {
    if (!openPinId) return;
    openPinId = null;
    emitChange();
  }

  function focusPopoverInput() {
    if (!popoverEl) return;
    const ta = popoverEl.querySelector("textarea");
    if (ta && typeof ta.focus === "function") {
      setTimeout(() => {
        try {
          ta.focus();
          ta.setSelectionRange?.(ta.value.length, ta.value.length);
        } catch {
          // ignore
        }
      }, 0);
    }
  }

  function projectPinToStage(pin) {
    const stageRect = stageEl?.getBoundingClientRect?.() || { width: 720, height: 380 };
    const w = stageRect.width || 720;
    const h = stageRect.height || 380;
    const vp = typeof getActiveViewport === "function" ? getActiveViewport() : null;
    if (pin.stlPoint && vp && typeof vp.projectStlPoint === "function") {
      const proj = vp.projectStlPoint(pin.stlPoint);
      if (proj) {
        const inBounds = proj.visible && proj.x >= -24 && proj.x <= proj.width + 24 && proj.y >= -24 && proj.y <= proj.height + 24;
        return { x: proj.x, y: proj.y, visible: inBounds, stageW: proj.width || w, stageH: proj.height || h };
      }
    }
    const nx = pin.fallbackNorm?.[0] ?? 0.5;
    const ny = pin.fallbackNorm?.[1] ?? 0.48;
    return { x: nx * w, y: ny * h, visible: true, stageW: w, stageH: h };
  }

  function svgEl(tag, cls) {
    if (typeof doc?.createElementNS !== "function") return null;
    const el = doc.createElementNS("http://www.w3.org/2000/svg", tag);
    el.setAttribute("class", cls);
    return el;
  }

  function setLine(el, from, to) {
    if (!el) return;
    el.setAttribute("x1", from.x.toFixed(1));
    el.setAttribute("y1", from.y.toFixed(1));
    el.setAttribute("x2", to.x.toFixed(1));
    el.setAttribute("y2", to.y.toFixed(1));
  }

  function showLine(el, visible) {
    if (el) el.style.display = visible ? "" : "none";
  }

  function renderMarkers() {
    if (!overlayEl || !doc) return;
    markerEls.clear();
    connectorEl = null;
    if (!pins.length) {
      overlayEl.replaceChildren();
      return;
    }
    const frag = doc.createDocumentFragment();
    const svg = svgEl("svg", "studio-pin-leaders");
    if (svg) {
      svg.setAttribute("aria-hidden", "true");
      connectorEl = svgEl("line", "studio-pin-connector");
      connectorEl.setAttribute("data-testid", "pin-popover-connector");
      svg.appendChild(connectorEl);
      frag.appendChild(svg);
    }
    for (const pin of pins) {
      const btn = doc.createElement("button");
      btn.type = "button";
      const severity = pin.signedMm != null && Math.abs(pin.signedMm) > 1.0
        ? "bad"
        : pin.signedMm != null && Math.abs(pin.signedMm) > 0.5
          ? "warn"
          : "user";
      btn.className = `studio-3d-pin ${severity}${pin.id === openPinId ? " selected" : ""}`;
      btn.dataset.pinId = pin.id;
      btn.dataset.pinSeq = String(pin.seq);
      btn.setAttribute("data-testid", `surface-pin-${pin.seq}`);
      btn.setAttribute("aria-label", `Pin #${pin.seq}: ${pin.note.trim() || pin.faceLabel}`);

      const num = doc.createElement("span");
      num.className = "studio-pin-num";
      num.textContent = String(pin.seq);

      const noteEl = doc.createElement("span");
      noteEl.className = "studio-pin-note-preview";
      noteEl.textContent = pin.note.trim() || `${pin.faceLabel}`;

      btn.appendChild(num);
      btn.appendChild(noteEl);
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (openPinId === pin.id) closePopover();
        else openPin(pin.id);
      });

      const anchor = doc.createElement("span");
      anchor.className = `studio-pin-anchor ${severity}`;
      anchor.setAttribute("data-testid", `pin-anchor-${pin.seq}`);
      const leader = svg ? svgEl("line", `studio-pin-leader ${severity}`) : null;
      if (leader) {
        leader.setAttribute("data-testid", `pin-leader-${pin.seq}`);
        leader.setAttribute("stroke-width", "1.5");
        svg.appendChild(leader);
      }
      markerEls.set(pin.id, { badge: btn, anchor, leader });
      frag.appendChild(anchor);
      frag.appendChild(btn);
    }
    overlayEl.replaceChildren(frag);
  }

  function renderPopover() {
    if (!popoverEl || !doc) return;
    const pin = openPinId ? getPinById(openPinId) : null;
    if (!pin) {
      popoverEl.hidden = true;
      popoverEl.replaceChildren();
      return;
    }
    popoverEl.hidden = false;
    popoverEl.setAttribute("data-testid", "pin-note-popover");
    popoverEl.dataset.pinId = pin.id;

    const head = doc.createElement("div");
    head.className = "studio-pin-pop-head";

    const badge = doc.createElement("span");
    badge.className = "studio-pin-num";
    badge.textContent = `#${pin.seq}`;

    const titleWrap = doc.createElement("div");
    titleWrap.className = "studio-pin-pop-title";
    const title = doc.createElement("strong");
    title.textContent = `Pin #${pin.seq} · ${pin.faceLabel} face`;
    const sub = doc.createElement("small");
    sub.textContent = formatPinSubtitle(pin);
    titleWrap.appendChild(title);
    titleWrap.appendChild(sub);

    const closeBtn = doc.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "studio-icon-x";
    closeBtn.setAttribute("aria-label", "Close pin note popover");
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      closePopover();
    });

    head.appendChild(badge);
    head.appendChild(titleWrap);
    head.appendChild(closeBtn);

    const label = doc.createElement("div");
    label.className = "studio-pin-pop-label";
    label.textContent = "Change note attached to this 3D point";

    const textarea = doc.createElement("textarea");
    textarea.className = "studio-pin-pop-textarea";
    textarea.rows = 2;
    markAsPlainNote(textarea);
    textarea.placeholder = "e.g. Widen this M4 bore to 4.4 mm and add a 1 mm chamfer…";
    textarea.value = pin.note;
    textarea.setAttribute("data-testid", "pin-note-input");
    textarea.setAttribute("aria-label", `Note for Pin #${pin.seq}`);
    textarea.addEventListener("input", () => {
      updatePinNote(pin.id, textarea.value);
    });
    textarea.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        closePopover();
      } else if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") {
        ev.preventDefault();
        updatePinNote(pin.id, textarea.value);
        closePopover();
      }
    });

    const foot = doc.createElement("div");
    foot.className = "studio-pin-pop-foot";

    const delBtn = doc.createElement("button");
    delBtn.type = "button";
    delBtn.className = "sm danger";
    delBtn.setAttribute("data-testid", "pin-delete-btn");
    delBtn.textContent = "× Delete";
    delBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      deletePin(pin.id);
    });

    const rightBtns = doc.createElement("div");
    rightBtns.className = "studio-pin-pop-actions";

    const saveBtn = doc.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "sm ghost";
    saveBtn.setAttribute("data-testid", "pin-save-note-btn");
    saveBtn.textContent = "Save Note";
    saveBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      updatePinNote(pin.id, textarea.value);
      closePopover();
    });

    rightBtns.appendChild(saveBtn);

    if (typeof onSendPinToAgent === "function") {
      const sendBtn = doc.createElement("button");
      sendBtn.type = "button";
      sendBtn.className = "sm primary";
      sendBtn.setAttribute("data-testid", "pin-send-agent-btn");
      sendBtn.textContent = "✨ Send to Agent";
      sendBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        updatePinNote(pin.id, textarea.value);
        closePopover();
        onSendPinToAgent(pin);
      });
      rightBtns.appendChild(sendBtn);
    }

    foot.appendChild(delBtn);
    foot.appendChild(rightBtns);

    popoverEl.replaceChildren(head, label, textarea, foot);
  }

  function updateProjectedPositions() {
    let openSpot = null;
    for (const pin of pins) {
      const parts = markerEls.get(pin.id);
      const pos = projectPinToStage(pin);
      const badge = computePinBadgePosition(pos.x, pos.y, pos.stageW, pos.stageH);
      if (pin.id === openPinId) openSpot = { pos, badge };
      if (!parts) continue;
      parts.badge.hidden = !pos.visible;
      parts.anchor.hidden = !pos.visible;
      showLine(parts.leader, pos.visible);
      if (!pos.visible) continue;
      parts.anchor.style.transform = `translate(${(pos.x - 3).toFixed(1)}px, ${(pos.y - 3).toFixed(1)}px)`;
      parts.badge.style.transform = `translate(${badge.x.toFixed(1)}px, ${badge.y.toFixed(1)}px) translate(-13px, -50%)`;
      setLine(parts.leader, pos, badge);
    }
    positionPopover(openSpot);
  }

  function positionPopover(openSpot) {
    if (!popoverEl || popoverEl.hidden || !openSpot) {
      showLine(connectorEl, false);
      return;
    }
    const { pos, badge } = openSpot;
    popoverEl.style.width = "";
    popoverEl.style.maxHeight = "";
    const box = computePinPopoverLayout({
      anchorX: pos.x,
      anchorY: pos.y,
      badgeX: badge.x,
      badgeY: badge.y,
      stageW: pos.stageW,
      stageH: pos.stageH,
      popW: popoverEl.offsetWidth || 300,
      popH: popoverEl.offsetHeight || 190,
    });
    popoverEl.dataset.side = box.side;
    popoverEl.style.width = `${box.width}px`;
    popoverEl.style.maxHeight = `${box.maxHeight}px`;
    popoverEl.style.transform = `translate(${box.left}px, ${box.top}px)`;
    showLine(connectorEl, pos.visible);
    setLine(connectorEl, box.from, box.to);
  }

  /**
   * Handle a pointer click on the 3D stage surface when Pin mode is active.
   * Returns the created pin or null if not in pin mode.
   */
  function handleStageClick(ev) {
    if (!pinMode) return null;
    if (!stageEl) return null;
    const rect = stageEl.getBoundingClientRect();
    const nx = rect.width ? (ev.clientX - rect.left) / rect.width : 0.5;
    const ny = rect.height ? (ev.clientY - rect.top) / rect.height : 0.5;
    const vp = typeof getActiveViewport === "function" ? getActiveViewport() : null;
    const picked = vp && typeof vp.pickStlPoint === "function" ? vp.pickStlPoint(ev) : null;
    if (picked) {
      return addPin({
        stlPoint: picked.stlPoint,
        viewPoint: picked.viewPoint,
        fallbackNorm: [nx, ny],
        face: picked.face,
        faceLabel: picked.faceLabel,
        signedMm: picked.signedMm,
        layer: getActiveLayer(),
        openPopover: true,
      });
    }
    // Graceful fallback when clicking stage before mesh loads or in headless/synthetic views
    const fallbackFace = ny < 0.35 ? ["top", "Top"] : nx < 0.38 ? ["left", "Left"] : nx > 0.62 ? ["right", "Right"] : ["front", "Front"];
    return addPin({
      stlPoint: null,
      viewPoint: null,
      fallbackNorm: [nx, ny],
      face: fallbackFace[0],
      faceLabel: fallbackFace[1],
      signedMm: null,
      layer: getActiveLayer(),
      openPopover: true,
    });
  }

  /**
   * Render removable pin chips (`#1 · note [×]`) + `Clear All Pins` button into any tray container.
   */
  function renderPinChips(containerEl, { emptyText = "", showClearAll = true, onChipClick = null } = {}) {
    if (!containerEl || !doc) return;
    if (!pins.length) {
      if (emptyText) {
        const empty = doc.createElement("span");
        empty.className = "studio-pin-tray-empty";
        empty.textContent = emptyText;
        containerEl.replaceChildren(empty);
        containerEl.hidden = false;
      } else {
        containerEl.replaceChildren();
        containerEl.hidden = true;
      }
      return;
    }
    containerEl.hidden = false;
    const frag = doc.createDocumentFragment();
    for (const pin of pins) {
      const chip = doc.createElement("span");
      chip.className = `studio-pin-chip${pin.id === openPinId ? " active" : ""}`;
      chip.dataset.pinId = pin.id;
      chip.setAttribute("data-testid", `pin-chip-${pin.seq}`);

      const openBtn = doc.createElement("button");
      openBtn.type = "button";
      openBtn.className = "studio-pin-chip-open";
      const numB = doc.createElement("b");
      numB.textContent = `#${pin.seq}`;
      const txt = doc.createElement("span");
      txt.textContent = pin.note.trim() ? `${pin.faceLabel}: ${pin.note.trim()}` : `${pin.faceLabel} face (add note…)`;
      openBtn.appendChild(numB);
      openBtn.appendChild(txt);
      openBtn.addEventListener("click", () => {
        openPin(pin.id);
        onChipClick?.(pin);
      });

      const delBtn = doc.createElement("button");
      delBtn.type = "button";
      delBtn.className = "studio-pin-chip-del";
      delBtn.setAttribute("aria-label", `Delete Pin #${pin.seq}`);
      delBtn.setAttribute("data-testid", `pin-chip-delete-${pin.seq}`);
      delBtn.textContent = "×";
      delBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        deletePin(pin.id);
      });

      chip.appendChild(openBtn);
      chip.appendChild(delBtn);
      frag.appendChild(chip);
    }

    if (showClearAll) {
      const clearBtn = doc.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "studio-pin-clear-all";
      clearBtn.setAttribute("data-testid", "pin-clear-all-btn");
      clearBtn.textContent = `Clear All (${pins.length})`;
      clearBtn.addEventListener("click", () => clearAllPins());
      frag.appendChild(clearBtn);
    }
    containerEl.replaceChildren(frag);
  }

  return {
    setSession,
    setPinMode,
    togglePinMode,
    isPinMode: () => pinMode,
    getPins: () => pins.slice(),
    getOpenPinId: () => openPinId,
    addPin,
    updatePinNote,
    deletePin,
    clearAllPins,
    restoreClearedPins,
    openPin,
    closePopover,
    handleStageClick,
    updateProjectedPositions,
    renderPinChips,
    buildRevisionPayload: (extraNotes = "") => formatPinsForRevision(pins, extraNotes),
  };
}
