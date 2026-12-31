// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Connected LAN 3D Printers & All-Gates Auto-Dispatch UI Controller.
 *
 * Security invariant: strictly uses createElement / textContent via dom.js helpers — zero raw HTML injection.
 * Write-only secrets (Bambu access code/serial, API keys, passwords) are never echoed back from the server
 * and are wiped via guardKeyElForBaseUrl() if the target host changes.
 */

import { clearNode, el, guardKeyElForBaseUrl, urlOrigin } from "./dom.js";

export const PROTOCOL_DEFAULTS = Object.freeze({
  bambu_lan: Object.freeze({
    label: "Bambu Lab LAN (FTPS + MQTT TLS)",
    port: 990,
    mqttPort: 8883,
    useTls: true,
    verifyTls: false,
    hint: "Requires LAN-Only Mode on the printer. On newer Bambu H2D/H2C/X1C firmware, enable Developer Mode for direct LAN print-start.",
  }),
  moonraker: Object.freeze({
    label: "Klipper / Moonraker",
    port: 7125,
    mqttPort: 8883,
    useTls: false,
    verifyTls: true,
    hint: "Connects to Moonraker HTTP API (default port 7125). API key optional unless auth is enabled.",
  }),
  octoprint: Object.freeze({
    label: "OctoPrint",
    port: 80,
    mqttPort: 8883,
    useTls: false,
    verifyTls: true,
    hint: "Requires an OctoPrint Application/API Key with file upload & print permissions.",
  }),
  prusalink: Object.freeze({
    label: "PrusaLink",
    port: 80,
    mqttPort: 8883,
    useTls: false,
    verifyTls: true,
    hint: "Use your PrusaLink API Key (or username/password Digest Auth).",
  }),
});

export const MATERIAL_OVERRIDE_OPTIONS = Object.freeze([
  ["match_project", "Match project material"],
  ["pla", "pla"],
  ["petg", "petg"],
  ["asa", "asa"],
  ["abs", "abs"],
  ["tpu", "tpu"],
]);

const GATE_LABELS = Object.freeze({
  cad_completed: "CAD",
  qa_preflight_passed: "QA",
  independent_review_passed: "Review",
  bundle_verified: "Bundle",
  fits_build_plate: "Fits Bed",
  scale_confirmed: "Scale",
  model_file_ready: "File",
  bed_clear_armed: "Bed Armed",
  overhang_safe: "Overhangs",
  sliced_ready: "Sliced",
  printer_idle_verified: "Printer Idle",
});

export function defaultPortForProtocol(protocol) {
  return (PROTOCOL_DEFAULTS[String(protocol || "").toLowerCase()] || PROTOCOL_DEFAULTS.bambu_lan).port;
}

export function formatPrinterStatusPill(status) {
  if (!status || typeof status !== "object") {
    return { text: "Untested", cls: "b-muted" };
  }
  if (!status.connected) {
    return { text: status.state === "missing_credentials" ? "Needs Auth" : "Offline", cls: "b-warn" };
  }
  const st = String(status.state || "online").toUpperCase();
  if (status.printer_idle) {
    const temps = Number.isFinite(Number(status.bed_temp_c)) ? ` · ${Math.round(Number(status.bed_temp_c))}°C bed` : "";
    return { text: `Idle (${st})${temps}`, cls: "b-pass" };
  }
  const pct = Number.isFinite(Number(status.progress_pct)) ? ` ${Math.round(Number(status.progress_pct))}%` : "";
  return { text: `${st}${pct}`, cls: "b-a" };
}

export function summarizeGateChecklist(gatesObj) {
  const g = gatesObj && typeof gatesObj === "object" ? gatesObj : {};
  return Object.entries(GATE_LABELS)
    .filter(([key]) => key in g)
    .map(([key, label]) => ({ key, label, passed: Boolean(g[key]) }));
}

export function buildConnectionPayload(fields = {}) {
  const protocol = String(fields.protocol || "bambu_lan").toLowerCase();
  const def = PROTOCOL_DEFAULTS[protocol] || PROTOCOL_DEFAULTS.bambu_lan;
  const out = {
    name: String(fields.name || "").trim(),
    protocol,
    host: String(fields.host || "").trim(),
    port: Number(fields.port) || def.port,
    mqtt_port: Number(fields.mqtt_port) || def.mqttPort,
    use_tls: fields.use_tls !== undefined ? Boolean(fields.use_tls) : def.useTls,
    verify_tls: fields.verify_tls !== undefined ? Boolean(fields.verify_tls) : def.verifyTls,
    profile_id: String(fields.profile_id || "bambu_h2d_h2c"),
    slicer_id: String(fields.slicer_id || "auto"),
    layer_height_mm: String(fields.layer_height_mm || "0.20"),
    material_override: String(fields.material_override || "match_project").toLowerCase(),
    allow_auto_supports: Boolean(fields.allow_auto_supports),
    auto_dispatch_mode: String(fields.auto_dispatch_mode || "off"),
    fallback_when_no_slicer: String(fields.fallback_when_no_slicer || "open_in_slicer"),
    use_ams: Boolean(fields.use_ams),
    ams_slot: Number.isFinite(Number(fields.ams_slot)) ? Math.max(0, Math.min(15, Math.round(Number(fields.ams_slot)))) : 0,
    bed_leveling: fields.bed_leveling !== false,
    enabled: fields.enabled !== false,
    set_default: fields.set_default === true,
  };
  if (fields.id) out.id = String(fields.id).trim();
  for (const sec of ["serial", "access_code", "api_key", "username", "password"]) {
    const val = String(fields[sec] || "").trim();
    if (val) out[sec] = val;
  }
  return out;
}

export function createPrinterConnectController({
  drawerHostEl = null,
  stage3HostEl = null,
  stage1ArmHostEl = null,
  apiFetch = (url, opts) => fetch(url, opts),
  showToastFn = () => {},
  getCurrentSessionId = () => "",
  getActivePrinterProfileId = () => "bambu_h2d_h2c",
  onOpenPrintersDrawer = () => {},
} = {}) {
  let connections = [];
  let defaultConnectionId = "";
  let detectedSlicers = [];
  let editingId = "";
  let lastTestById = new Map();
  let dispatchState = null;
  let printConfirmOpen = false;
  let busy = false;

  let formRefs = null;

  function activeConnection() {
    if (defaultConnectionId) {
      const m = connections.find((c) => c.id === defaultConnectionId);
      if (m) return m;
    }
    return connections[0] || null;
  }

  function makeSelect(options, selected, testId, ariaLabel) {
    const sel = el("select", { "data-testid": testId, "aria-label": ariaLabel });
    for (const [val, label] of options) {
      const opt = el("option", { value: val }, label);
      if (String(val) === String(selected)) opt.selected = true;
      sel.appendChild(opt);
    }
    return sel;
  }

  function renderDrawer() {
    if (!drawerHostEl) return;
    clearNode(drawerHostEl);

    const wrap = el("div", { class: "panel", style: "margin-top:10px;display:flex;flex-direction:column;gap:10px;" });
    const titleRow = el("div", { class: "panel-title" }, [
      el("span", {}, "Connected LAN Printers"),
      el("span", { class: `badge ${connections.length ? "b-pass" : "b-muted"}` }, connections.length ? `${connections.length} Saved` : "None"),
    ]);
    wrap.appendChild(titleRow);

    // Saved printer chips
    if (connections.length > 0) {
      const list = el("div", { style: "display:flex;flex-direction:column;gap:6px;" });
      for (const c of connections) {
        const pill = formatPrinterStatusPill(lastTestById.get(c.id));
        const isSel = c.id === editingId;
        const row = el("div", {
          style: `display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 9px;border-radius:8px;border:1px solid ${isSel ? "var(--cyan)" : "var(--border)"};background:rgba(15,23,42,0.55);`,
          "data-testid": `printer-conn-row-${c.id}`,
        }, [
          el("button", {
            type: "button",
            class: "ghost sm",
            style: "text-align:left;flex:1;justify-content:flex-start;",
            on: {
              click: () => {
                editingId = c.id;
                renderDrawer();
              },
            },
          }, `${c.name} · ${c.host}:${c.port}`),
          c.id === defaultConnectionId ? el("span", { class: "badge b-a" }, "Default") : null,
          el("span", { class: `badge ${pill.cls}`, "data-testid": `printer-conn-pill-${c.id}` }, pill.text),
        ]);
        list.appendChild(row);
      }
      wrap.appendChild(list);
    }

    const editing = connections.find((c) => c.id === editingId) || null;
    const protoInit = editing?.protocol || "bambu_lan";
    const protoMeta = PROTOCOL_DEFAULTS[protoInit] || PROTOCOL_DEFAULTS.bambu_lan;

    const nameIn = el("input", {
      type: "text",
      placeholder: "e.g. Workshop H2D",
      value: editing?.name || "",
      "data-testid": "printer-conn-name",
      "aria-label": "Connected printer name",
    });
    const protoSel = makeSelect(
      Object.entries(PROTOCOL_DEFAULTS).map(([k, v]) => [k, v.label]),
      protoInit,
      "printer-conn-protocol",
      "Printer protocol"
    );
    const hostIn = el("input", {
      type: "text",
      placeholder: "e.g. 192.168.1.50 or printer.local",
      value: editing?.host || "",
      "data-testid": "printer-conn-host",
      "aria-label": "Printer LAN host or IP",
    });
    const portIn = el("input", {
      type: "number",
      min: "1",
      max: "65535",
      value: String(editing?.port || protoMeta.port),
      "data-testid": "printer-conn-port",
      "aria-label": "Printer port",
    });
    const hintBox = el("div", {
      style: "font-size:11px;color:var(--muted);line-height:1.4;",
      "data-testid": "printer-conn-hint",
    }, protoMeta.hint);

    const serialIn = el("input", {
      type: "password",
      autocomplete: "new-password",
      placeholder: editing?.has_serial ? `Saved (${editing.serial_masked}) — leave blank to keep` : "Printer serial number",
      "data-testid": "printer-conn-serial",
      "aria-label": "Bambu printer serial number",
    });
    const codeIn = el("input", {
      type: "password",
      autocomplete: "new-password",
      placeholder: editing?.has_access_code ? "Saved — leave blank to keep" : "LAN Access Code",
      "data-testid": "printer-conn-access-code",
      "aria-label": "Bambu LAN access code",
    });
    const apiKeyIn = el("input", {
      type: "password",
      autocomplete: "new-password",
      placeholder: editing?.has_api_key ? "Saved — leave blank to keep" : "API Key (optional if auth off)",
      "data-testid": "printer-conn-api-key",
      "aria-label": "Printer API key",
    });
    const userIn = el("input", {
      type: "text",
      autocomplete: "off",
      placeholder: editing?.has_username ? "Saved — leave blank to keep" : "Username (Digest Auth)",
      "data-testid": "printer-conn-username",
      "aria-label": "PrusaLink username",
    });
    const passIn = el("input", {
      type: "password",
      autocomplete: "new-password",
      placeholder: editing?.has_password ? "Saved — leave blank to keep" : "Password (Digest Auth)",
      "data-testid": "printer-conn-password",
      "aria-label": "PrusaLink password",
    });

    const bambuFields = el("div", { style: "display:flex;flex-direction:column;gap:6px;" }, [
      el("label", { style: "font-size:11px;color:var(--muted);" }, "Bambu Serial & LAN Access Code (write-only)"),
      serialIn,
      codeIn,
    ]);
    const apiFields = el("div", { style: "display:flex;flex-direction:column;gap:6px;" }, [
      el("label", { style: "font-size:11px;color:var(--muted);" }, "API Key (write-only)"),
      apiKeyIn,
    ]);
    const digestFields = el("div", { style: "display:flex;flex-direction:column;gap:6px;" }, [
      el("label", { style: "font-size:11px;color:var(--muted);" }, "Optional Digest Auth (write-only)"),
      userIn,
      passIn,
    ]);

    const slicerOptions = [["auto", "Auto-detect local slicer CLI"]];
    for (const s of detectedSlicers) {
      slicerOptions.push([s.id, `${s.name}${s.installed ? " (Detected)" : " (Not installed)"}`]);
    }
    slicerOptions.push(["none", "None (no headless slicing)"]);

    const slicerSel = makeSelect(slicerOptions, editing?.slicer_id || "auto", "printer-conn-slicer", "Local slicer CLI");
    const layerSel = makeSelect(
      [["0.12", "0.12 mm"], ["0.16", "0.16 mm"], ["0.20", "0.20 mm"], ["0.24", "0.24 mm"]],
      editing?.layer_height_mm || "0.20",
      "printer-conn-layer",
      "Layer height"
    );
    const matSel = makeSelect(
      MATERIAL_OVERRIDE_OPTIONS,
      editing?.material_override || "match_project",
      "printer-conn-material",
      "Slicer material override"
    );
    const autoModeSel = makeSelect(
      [
        ["off", "Manual only (no auto-dispatch)"],
        ["open_in_slicer", "Auto-open in local slicer on CAD pass"],
        ["upload_only", "Auto-slice & upload to printer (safe default)"],
        ["upload_and_print", "Auto-slice & print (requires per-run Bed Clear arm)"],
      ],
      editing?.auto_dispatch_mode || "off",
      "printer-conn-auto-mode",
      "Auto-dispatch mode on CAD complete"
    );
    const fallbackSel = makeSelect(
      [
        ["open_in_slicer", "Open in local slicer"],
        ["stage_only", "Stage file locally only"],
        ["upload_raw_3mf", "Upload raw .3mf (never auto-print)"],
      ],
      editing?.fallback_when_no_slicer || "open_in_slicer",
      "printer-conn-fallback",
      "Fallback if slicer CLI unavailable"
    );
    const supportsChk = el("input", {
      type: "checkbox",
      "data-testid": "printer-conn-allow-supports",
      "aria-label": "Allow auto-supports for high-overhang prints",
    });
    supportsChk.checked = Boolean(editing?.allow_auto_supports);

    function syncProtocolVisibility() {
      const p = protoSel.value;
      const meta = PROTOCOL_DEFAULTS[p] || PROTOCOL_DEFAULTS.bambu_lan;
      hintBox.textContent = meta.hint;
      bambuFields.hidden = p !== "bambu_lan";
      apiFields.hidden = p === "bambu_lan";
      digestFields.hidden = p !== "prusalink";
    }
    protoSel.addEventListener("change", () => {
      portIn.value = String(defaultPortForProtocol(protoSel.value));
      syncProtocolVisibility();
    });
    hostIn.addEventListener("change", () => {
      const base = `http://${hostIn.value.trim()}`;
      [serialIn, codeIn, apiKeyIn, passIn].forEach((inp) => guardKeyElForBaseUrl(inp, base));
    });
    [serialIn, codeIn, apiKeyIn, passIn].forEach((inp) => {
      inp.addEventListener("input", () => {
        const hostVal = hostIn.value.trim();
        if (inp.value && hostVal) {
          inp.dataset.origin = urlOrigin(`http://${hostVal}`);
        } else if (!inp.value && inp.dataset) {
          delete inp.dataset.origin;
        }
      });
    });
    syncProtocolVisibility();

    const saveBtn = el("button", {
      type: "button",
      class: "primary sm",
      "data-testid": "printer-conn-save-btn",
      on: { click: async () => {
        if (busy) return;
        const payload = buildConnectionPayload({
          id: editing?.id || "",
          name: nameIn.value,
          protocol: protoSel.value,
          host: hostIn.value,
          port: portIn.value,
          profile_id: getActivePrinterProfileId() || "bambu_h2d_h2c",
          slicer_id: slicerSel.value,
          layer_height_mm: layerSel.value,
          material_override: matSel.value,
          auto_dispatch_mode: autoModeSel.value,
          fallback_when_no_slicer: fallbackSel.value,
          allow_auto_supports: supportsChk.checked,
          set_default: !editing || editing.id === defaultConnectionId,
          serial: serialIn.value,
          access_code: codeIn.value,
          api_key: apiKeyIn.value,
          username: userIn.value,
          password: passIn.value,
        });
        busy = true;
        try {
          const res = await apiFetch("/api/printers/connections", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showToastFn("Could not save printer", data.detail || `HTTP ${res.status}`, "error");
            return;
          }
          connections = Array.isArray(data.connections) ? data.connections : [];
          defaultConnectionId = data.default_connection_id || "";
          detectedSlicers = Array.isArray(data.detected_slicers) ? data.detected_slicers : detectedSlicers;
          editingId = data.connection?.id || "";
          showToastFn("Printer saved", `${payload.name} stored securely (0600).`, "ok");
          renderDrawer();
          await refreshDispatchStatus();
        } finally {
          busy = false;
        }
      } },
    }, editing ? "Save Changes" : "Save Printer");

    const testBtn = el("button", {
      type: "button",
      class: "sm",
      "data-testid": "printer-conn-test-btn",
      disabled: !editing,
      on: { click: async () => {
        if (!editing || busy) return;
        busy = true;
        try {
          const res = await apiFetch(`/api/printers/connections/${encodeURIComponent(editing.id)}/test`, {
            method: "POST",
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showToastFn("Printer test failed", data.detail || `HTTP ${res.status}`, "error");
            return;
          }
          lastTestById.set(editing.id, data.status || {});
          const pill = formatPrinterStatusPill(data.status);
          showToastFn(
            data.ok ? "Printer reachable" : "Printer offline / check settings",
            data.status?.error || pill.text,
            data.ok ? "ok" : "warn"
          );
          renderDrawer();
        } finally {
          busy = false;
        }
      } },
    }, "Test Connection");

    const newBtn = editing ? el("button", {
      type: "button",
      class: "ghost sm",
      on: { click: () => {
        editingId = "";
        renderDrawer();
      } },
    }, "+ Add New") : null;

    const delBtn = editing ? el("button", {
      type: "button",
      class: "danger sm",
      "data-testid": "printer-conn-delete-btn",
      on: { click: async () => {
        if (busy) return;
        busy = true;
        try {
          const res = await apiFetch(`/api/printers/connections/${encodeURIComponent(editing.id)}`, { method: "DELETE" });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showToastFn("Could not delete printer", data.detail || `HTTP ${res.status}`, "error");
            return;
          }
          connections = Array.isArray(data.connections) ? data.connections : [];
          defaultConnectionId = data.default_connection_id || "";
          lastTestById.delete(editing.id);
          editingId = connections[0]?.id || "";
          showToastFn("Printer removed", editing.name, "ok");
          renderDrawer();
          await refreshDispatchStatus();
        } finally {
          busy = false;
        }
      } },
    }, "Delete") : null;

    const form = el("div", { style: "display:flex;flex-direction:column;gap:8px;border-top:1px solid var(--border);padding-top:10px;" }, [
      el("div", { style: "font-size:12px;font-weight:700;color:var(--text);" }, editing ? `Edit: ${editing.name}` : "Add LAN 3D Printer"),
      nameIn,
      protoSel,
      el("div", { style: "display:grid;grid-template-columns:1fr 90px;gap:6px;" }, [hostIn, portIn]),
      hintBox,
      bambuFields,
      apiFields,
      digestFields,
      el("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:6px;" }, [slicerSel, layerSel]),
      matSel,
      el("label", { class: "check-pill", style: "font-size:11.5px;" }, [supportsChk, el("span", {}, "Allow auto-supports when overhang > 15%")]),
      el("label", { style: "font-size:11px;color:var(--muted);" }, "When CAD completes & passes all gates:"),
      autoModeSel,
      el("label", { style: "font-size:11px;color:var(--muted);" }, "If no local slicer CLI is available:"),
      fallbackSel,
      el("div", { style: "display:flex;gap:6px;flex-wrap:wrap;" }, [saveBtn, testBtn, newBtn, delBtn]),
    ]);
    wrap.appendChild(form);
    drawerHostEl.appendChild(wrap);
    formRefs = { protoSel, hostIn, portIn, nameIn, serialIn, codeIn, apiKeyIn, passIn };
  }

  async function toggleArm(nextArmed) {
    const sid = getCurrentSessionId();
    const conn = activeConnection();
    if (!sid || !conn || busy) return;
    busy = true;
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sid)}/printer/arm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          armed: Boolean(nextArmed),
          connection_id: conn.id,
          mode: conn.auto_dispatch_mode === "upload_only" ? "upload_only" : "upload_and_print",
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToastFn("Could not update auto-print arm", data.detail || `HTTP ${res.status}`, "error");
        return;
      }
      showToastFn(
        nextArmed ? "Bed Clear armed for this run" : "Auto-print disarmed",
        nextArmed ? `Will auto-dispatch to ${conn.name} once all CAD gates pass.` : "Manual confirmation required before printing.",
        nextArmed ? "ok" : "info"
      );
      await refreshDispatchStatus();
    } finally {
      busy = false;
    }
  }

  async function manualDispatch(startPrint, confirmBedClear = false) {
    const sid = getCurrentSessionId();
    const conn = activeConnection();
    if (!sid || !conn || busy) return;
    busy = true;
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sid)}/printer/dispatch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          connection_id: conn.id,
          start_print: Boolean(startPrint),
          confirm_bed_clear: Boolean(confirmBedClear),
          version: "best",
        }),
      });
      const data = await res.json().catch(() => ({}));
      printConfirmOpen = false;
      if (!res.ok) {
        showToastFn("Printer dispatch failed", data.detail || `HTTP ${res.status}`, "error");
      } else {
        showToastFn(
          data.ok ? (data.print_started ? "Print started" : "Sent to printer") : "Dispatch fell back",
          data.message || data.status || "Done",
          data.ok ? "ok" : "warn"
        );
      }
      await refreshDispatchStatus();
    } finally {
      busy = false;
    }
  }

  function renderStage3AndStage1() {
    const conn = dispatchState?.connection || activeConnection();
    const arm = dispatchState?.auto_print_arm || { armed: false };
    const gates = summarizeGateChecklist(dispatchState?.gates);
    const lastDisp = dispatchState?.last_printer_dispatch || null;

    if (stage3HostEl) {
      clearNode(stage3HostEl);
      const card = el("div", {
        style: "display:flex;flex-direction:column;gap:7px;padding:9px 10px;border-radius:9px;border:1px solid var(--border);background:rgba(15,23,42,0.5);",
      });
      if (!conn) {
        card.appendChild(el("div", {
          style: "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;",
        }, [
          el("span", { style: "font-size:11.5px;color:var(--muted);" }, "No LAN 3D printer connected yet."),
          el("button", {
            type: "button",
            class: "sm ghost",
            "data-testid": "s4-connect-printer-btn",
            on: { click: () => onOpenPrintersDrawer() },
          }, "Connect Printer"),
        ]));
      } else {
        const pill = formatPrinterStatusPill(lastTestById.get(conn.id));
        card.appendChild(el("div", {
          style: "display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;",
        }, [
          el("span", { style: "font-size:12px;font-weight:700;color:var(--text);" }, conn.name),
          el("span", { class: `badge ${pill.cls}` }, pill.text),
          el("button", {
            type: "button",
            class: "ghost sm",
            "data-testid": "s4-configure-printer-btn",
            on: { click: () => onOpenPrintersDrawer() },
          }, "Settings"),
        ]));

        if (gates.length > 0) {
          const gateRow = el("div", { style: "display:flex;gap:4px;flex-wrap:wrap;" });
          for (const g of gates.slice(0, 7)) {
            gateRow.appendChild(el("span", {
              class: `badge ${g.passed ? "b-pass" : "b-muted"}`,
              "data-testid": `s4-gate-${g.key}`,
            }, `${g.passed ? "✓" : "○"} ${g.label}`));
          }
          card.appendChild(gateRow);
        }

        const armChk = el("input", {
          type: "checkbox",
          "data-testid": "s4-bed-clear-arm-chk",
          "aria-label": "Bed Clear — Arm Auto-Print for this run",
        });
        armChk.checked = Boolean(arm?.armed && arm?.connection_id === conn.id);
        armChk.addEventListener("change", () => toggleArm(armChk.checked));
        card.appendChild(el("label", { class: "check-pill", style: "font-size:11.5px;" }, [
          armChk,
          el("span", {}, "Bed Clear — Arm Auto-Print (one-shot for this run)"),
        ]));

        const sendBtn = el("button", {
          type: "button",
          class: "sm primary",
          style: "flex:1;",
          "data-testid": "s4-send-printer-btn",
          on: { click: () => manualDispatch(false, false) },
        }, "Slice & Send to Printer");
        const printBtn = el("button", {
          type: "button",
          class: "sm amber",
          style: "flex:1;",
          "data-testid": "s4-print-printer-btn",
          on: { click: () => {
            printConfirmOpen = true;
            renderStage3AndStage1();
          } },
        }, "Slice & Print");
        card.appendChild(el("div", { style: "display:flex;gap:6px;" }, [sendBtn, printBtn]));

        if (printConfirmOpen) {
          card.appendChild(el("div", {
            style: "display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;padding:6px 8px;border-radius:7px;background:rgba(245,158,11,0.12);border:1px solid rgba(245,158,11,0.4);",
            "data-testid": "s4-print-confirm-row",
          }, [
            el("span", { style: "font-size:11.5px;color:#fcd34d;" }, "Confirm bed is clear before heating"),
            el("div", { style: "display:flex;gap:6px;" }, [
              el("button", {
                type: "button",
                class: "sm ghost",
                on: { click: () => {
                  printConfirmOpen = false;
                  renderStage3AndStage1();
                } },
              }, "Cancel"),
              el("button", {
                type: "button",
                class: "sm danger",
                "data-testid": "s4-confirm-print-btn",
                on: { click: () => manualDispatch(true, true) },
              }, "Confirm Print"),
            ]),
          ]));
        }

        if (lastDisp && typeof lastDisp === "object") {
          const okCls = lastDisp.ok ? "b-pass" : "b-warn";
          card.appendChild(el("div", {
            style: "display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:11px;color:#cbd5e1;",
            "data-testid": "s4-last-dispatch",
          }, [
            el("span", { class: `badge ${okCls}` }, String(lastDisp.status || "status")),
            el("span", {}, String(lastDisp.message || "")),
          ]));
        }
      }
      stage3HostEl.appendChild(card);
    }

    if (stage1ArmHostEl) {
      clearNode(stage1ArmHostEl);
      const showStage1 = Boolean(conn && (conn.auto_dispatch_mode === "upload_only" || conn.auto_dispatch_mode === "upload_and_print"));
      stage1ArmHostEl.hidden = !showStage1;
      if (showStage1 && conn) {
        if (conn.auto_dispatch_mode === "upload_and_print") {
          const s1Chk = el("input", {
            type: "checkbox",
            "data-testid": "s1-bed-clear-arm-chk",
            "aria-label": "Bed Clear — Arm Auto-Print",
          });
          s1Chk.checked = Boolean(arm?.armed && arm?.connection_id === conn.id);
          s1Chk.addEventListener("change", () => toggleArm(s1Chk.checked));
          stage1ArmHostEl.appendChild(el("label", { class: "check-pill", style: "font-size:11.5px;margin-top:4px;" }, [
            s1Chk,
            el("span", {}, `Bed Clear — Arm Auto-Print on ${conn.name}`),
          ]));
        } else {
          stage1ArmHostEl.appendChild(el("span", { class: "badge b-a", style: "margin-top:4px;" }, `Auto-send on CAD pass → ${conn.name}`));
        }
      }
    }
  }

  async function refreshConnections() {
    try {
      const res = await apiFetch("/api/printers/connections");
      if (!res.ok) return;
      const data = await res.json();
      connections = Array.isArray(data.connections) ? data.connections : [];
      defaultConnectionId = data.default_connection_id || "";
      detectedSlicers = Array.isArray(data.detected_slicers) ? data.detected_slicers : [];
      if (!editingId && connections.length > 0) editingId = defaultConnectionId || connections[0].id;
      renderDrawer();
      renderStage3AndStage1();
    } catch (_) {}
  }

  async function refreshDispatchStatus() {
    const sid = getCurrentSessionId();
    if (!sid) {
      dispatchState = null;
      renderStage3AndStage1();
      return;
    }
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sid)}/printer/dispatch-status`);
      if (!res.ok) return;
      dispatchState = await res.json();
      renderStage3AndStage1();
    } catch (_) {}
  }

  function handleDispatchEvent(dispatch) {
    if (!dispatch || typeof dispatch !== "object") return;
    if (!dispatchState) dispatchState = {};
    dispatchState.last_printer_dispatch = dispatch;
    renderStage3AndStage1();
  }

  return {
    refreshConnections,
    refreshDispatchStatus,
    handleDispatchEvent,
    getState: () => ({ connections, defaultConnectionId, dispatchState, hasForm: Boolean(formRefs) }),
  };
}
