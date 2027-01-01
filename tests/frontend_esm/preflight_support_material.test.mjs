// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import fs from "node:fs";
import { it } from "node:test";

import {
  DEFAULT_STUDIO_PREFS,
  SUPPORT_MATERIAL_CHOICES,
  computeAutopilotReadiness,
  differsFromStudioDefaults,
  normalizeStudioDefaults,
  normalizeSupportMaterial,
} from "../../frontend/assets/js/preflight_modal.js";

it("keeps one material unless a known second one is chosen", () => {
  assert.equal(DEFAULT_STUDIO_PREFS.default_support_material, "off");
  assert.equal(normalizeSupportMaterial("wood"), "off");
  assert.equal(normalizeSupportMaterial(undefined), "off");
  assert.equal(normalizeStudioDefaults({ default_support_material: "PLA" }).default_support_material, "PLA");
  assert.equal(differsFromStudioDefaults({ supportMaterial: "PLA" }), true);
  assert.equal(differsFromStudioDefaults({ supportMaterial: "off" }), false);
});

it("shows the second material next to the filament", () => {
  const label = (supportMaterial) =>
    computeAutopilotReadiness({ material: "PETG", supportMaterial }).pills.find((p) => p.key === "material").label;
  assert.equal(label("off"), "PETG");
  assert.equal(label("PLA"), "PETG · PLA support contact");
});

it("offers the same choices in the setup panel and the pre-flight window", () => {
  const html = fs.readFileSync(new URL("../../frontend/index.html", import.meta.url), "utf8");
  const select = html.match(/<select id="s1SupportMaterial"[\s\S]*?<\/select>/)[0];
  const options = [...select.matchAll(/<option value="([^"]+)"[^>]*>([^<]+)</g)].map((m) => [m[1], m[2]]);
  assert.deepEqual(options, SUPPORT_MATERIAL_CHOICES);
});
