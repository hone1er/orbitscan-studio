// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import {
  MATERIAL_OVERRIDE_OPTIONS,
  buildConnectionPayload,
  defaultPortForProtocol,
  formatFilamentSlotOption,
  formatPrinterStatusPill,
  isValidAmsSlot,
  sanitizeHexColor,
  summarizeGateChecklist,
} from "../../frontend/assets/js/printer_connect.js";

describe("printer_connect.js", () => {
  it("resolves protocol default ports and status pills", () => {
    assert.equal(defaultPortForProtocol("bambu_lan"), 990);
    assert.equal(defaultPortForProtocol("moonraker"), 7125);
    assert.equal(defaultPortForProtocol("octoprint"), 80);
    assert.equal(defaultPortForProtocol("prusalink"), 80);

    assert.equal(formatPrinterStatusPill(null).text, "Untested");
    assert.equal(formatPrinterStatusPill({ connected: false, state: "offline" }).cls, "b-warn");
    assert.match(formatPrinterStatusPill({ connected: true, printer_idle: true, state: "idle", bed_temp_c: 25 }).text, /Idle/);
  });

  it("uses lowercase material overrides to avoid single-home filament selector collision", () => {
    for (const [val] of MATERIAL_OVERRIDE_OPTIONS) {
      assert.equal(val, val.toLowerCase());
    }
  });

  it("builds payloads omitting blank secrets and summarizes gate badges", () => {
    const p = buildConnectionPayload({
      name: "Workshop H2D",
      protocol: "bambu_lan",
      host: "192.168.1.50",
      access_code: "",
      serial: "ABC123",
    });
    assert.equal(p.port, 990);
    assert.equal(p.serial, "ABC123");
    assert.equal("access_code" in p, false);

    const gates = summarizeGateChecklist({ cad_completed: true, qa_preflight_passed: false });
    assert.equal(gates.length, 2);
    assert.equal(gates[0].passed, true);
    assert.equal(gates[1].passed, false);
  });

  it("formats synced filament options, validates AMS HT/external slots and hex colors", () => {
    const label = formatFilamentSlotOption({
      unit_label: "AMS 1",
      slot_label: "A2",
      filament_name: "Bambu PETG HF",
      color_name: "Green",
      remain_pct: 85,
      is_active: true,
    });
    assert.equal(label, "AMS 1 · A2 — Bambu PETG HF (Green, 85%) [Active]");

    assert.equal(isValidAmsSlot(0), true);
    assert.equal(isValidAmsSlot(15), true);
    assert.equal(isValidAmsSlot(128), true);
    assert.equal(isValidAmsSlot(254), true);
    assert.equal(isValidAmsSlot(42), false);

    assert.equal(sanitizeHexColor("#00ae42"), "#00AE42");
    assert.equal(sanitizeHexColor("red;background:url(x)"), "");

    const pHt = buildConnectionPayload({
      name: "Workshop H2C",
      protocol: "bambu_lan",
      host: "192.168.1.50",
      ams_slot: 128,
      use_ams: true,
      selected_filament_slot: "ams:128:0",
    });
    assert.equal(pHt.ams_slot, 128);
    assert.equal(pHt.selected_filament_slot, "ams:128:0");
  });

  it("contains zero innerHTML usage and carries SPDX header", () => {
    const src = fs.readFileSync(path.resolve("frontend/assets/js/printer_connect.js"), "utf8");
    assert.match(src, /SPDX-License-Identifier:\s*AGPL-3\.0-or-later/);
    assert.equal(/innerHTML/i.test(src), false);
  });
});
