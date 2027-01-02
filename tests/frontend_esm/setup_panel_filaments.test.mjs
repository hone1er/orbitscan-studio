// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import {
  STANDARD_FILAMENT_OPTIONS,
  createSetupPanel,
  filamentColorDotEmoji,
  formatStage1FilamentOption,
  mapTrayMaterialToStudioMaterial,
  resolveStage1FilamentChoice,
} from "../../frontend/assets/js/setup_panel.js";

describe("setup_panel.js synced printer filaments", () => {
  it("formats synced filament options concisely to avoid select chevron clipping", () => {
    const opt = formatStage1FilamentOption({
      slot_key: "ams:0:1",
      unit_label: "AMS 1",
      slot_label: "Slot 2",
      filament_name: "Bambu PETG HF",
      color_name: "Jet Black",
      color_hex: "#1a1a1a",
      remain_pct: 85,
      is_active: true,
    });
    assert.equal(opt, "⚫ AMS 1·2 · PETG HF (Jet Black) ★");

    const badHex = formatStage1FilamentOption({
      slot_key: "ext:254",
      slot_label: "Ext",
      filament_name: "TPU 95A",
      color_name: "Orange",
      color_hex: "red;url(bad)",
      remain_pct: null,
      is_active: false,
    });
    assert.equal(badHex, "🟠 Ext · TPU 95A (Orange)");
    assert.equal(filamentColorDotEmoji("Navy"), "🔵");
    assert.equal(filamentColorDotEmoji("UnknownColor"), "🔘");
  });

  it("startNew() from a populated project does not throw ReferenceError", () => {
    const elements = new Map();
    const mk = (id, tag = "DIV") => {
      const el = {
        id,
        tagName: tag,
        value: "",
        checked: false,
        disabled: false,
        hidden: false,
        placeholder: "",
        textContent: "",
        dataset: {},
        options: [],
        classList: { toggle() {}, add() {}, remove() {} },
        setAttribute() {},
        replaceChildren() {},
        focus() {},
        addEventListener() {},
      };
      elements.set(id, el);
      return el;
    };
    [
      "stage1Panel", "s1PartName", "s1AgentNotes", "s1ScaleSelect", "s1SurfaceSelect",
      "s1FilamentSelect", "s1SupportMaterial", "s1ScanQuality", "s1DualPass",
      "s1SetupTitle", "btnS1ToggleSetup", "s1SetupBody", "btnS1CancelNew",
      "btnS1CreateAndScan", "s1SetupChips",
    ].forEach((id) => mk(id));
    const doc = {
      getElementById: (id) => elements.get(id) || null,
      querySelectorAll: () => [],
      querySelector: () => null,
      createElement: (tag) => mk("", tag.toUpperCase()),
      activeElement: null,
    };
    const panel = createSetupPanel({
      doc,
      getState: () => ({
        session: { id: "s_pop", name: "Existing Bracket", has_model: true },
        studioDefaults: { default_material: "PETG" },
      }),
    });
    assert.doesNotThrow(() => panel.startNew());
    assert.equal(elements.get("s1PartName").value, "");
    assert.equal(panel.isDrafting(), true);
  });

  it("maps tray materials to Studio base materials and resolves synced vs standard choices", () => {
    assert.equal(mapTrayMaterialToStudioMaterial("PETG-CF"), "PETG-CF");
    assert.equal(mapTrayMaterialToStudioMaterial("PETG HF"), "PETG");
    assert.equal(mapTrayMaterialToStudioMaterial("PLA Basic"), "PLA");
    assert.equal(mapTrayMaterialToStudioMaterial("Bambu ASA"), "ASA");
    assert.equal(mapTrayMaterialToStudioMaterial("TPU 95A"), "TPU");
    assert.equal(mapTrayMaterialToStudioMaterial("PA6-CF"), "PETG");

    const trays = [
      {
        slot_key: "ams:0:0",
        slot_label: "A1",
        material: "PLA",
        filament_name: "Bambu PLA Basic",
        color_name: "White",
        color_hex: "#FFFFFF",
      },
    ];
    const synced = resolveStage1FilamentChoice("ams:0:0", trays);
    assert.equal(synced.material, "PLA");
    assert.equal(synced.filamentSlot, "ams:0:0");
    assert.equal(synced.summaryLabel, "A1 · Bambu PLA Basic (White)");
    assert.ok(synced.tray);

    const std = resolveStage1FilamentChoice("ASA", trays);
    assert.equal(std.material, "ASA");
    assert.equal(std.filamentSlot, "");
    assert.equal(std.tray, null);
    assert.equal(std.summaryLabel, "ASA");
    assert.deepEqual([...STANDARD_FILAMENT_OPTIONS], ["PETG", "PETG-CF", "ASA", "PLA", "TPU"]);
  });

  it("contains zero innerHTML usage and carries SPDX header", () => {
    const src = fs.readFileSync(path.resolve("frontend/assets/js/setup_panel.js"), "utf8");
    assert.match(src, /SPDX-License-Identifier:\s*AGPL-3\.0-or-later/);
    assert.equal(/innerHTML/i.test(src), false);
  });
});
