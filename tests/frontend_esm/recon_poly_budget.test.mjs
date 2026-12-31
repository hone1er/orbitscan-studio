// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  POLY_BUDGET_MIN,
  POLY_BUDGET_MAX,
  POLY_BUDGET_PRESETS,
  normalizePolyBudget,
  formatPolyCount,
  describePolyBudgetImpact,
} from "../../frontend/assets/js/recon_poly_budget.js";

describe("recon_poly_budget.js", () => {
  it("normalizes empty, invalid, and out-of-range polygon budgets", () => {
    assert.equal(POLY_BUDGET_MIN, 25_000);
    assert.equal(POLY_BUDGET_MAX, 10_000_000);
    assert.ok(POLY_BUDGET_PRESETS.some((p) => p.value === 0));
    assert.ok(POLY_BUDGET_PRESETS.some((p) => p.value === 5_000_000));

    assert.equal(normalizePolyBudget(null), 0);
    assert.equal(normalizePolyBudget(""), 0);
    assert.equal(normalizePolyBudget(0), 0);
    assert.equal(normalizePolyBudget(-500), 0);
    assert.equal(normalizePolyBudget(false), 0);
    assert.equal(normalizePolyBudget("abc"), 0);
    assert.equal(normalizePolyBudget(NaN), 0);
    assert.equal(normalizePolyBudget(Infinity), 0);
    assert.equal(normalizePolyBudget(500), 25_000);
    assert.equal(normalizePolyBudget("1500000"), 1_500_000);
    assert.equal(normalizePolyBudget(99_000_000), 10_000_000);
  });

  it("formats compact triangle counts cleanly", () => {
    assert.equal(formatPolyCount(0), "Auto");
    assert.equal(formatPolyCount(250_000), "250K");
    assert.equal(formatPolyCount(350_000), "350K");
    assert.equal(formatPolyCount(1_000_000), "1M");
    assert.equal(formatPolyCount(1_500_000), "1.5M");
    assert.equal(formatPolyCount(10_000_000), "10M");
  });

  it("describes speed and host-RAM impact accurately across tiers", () => {
    const autoFull = describePolyBudgetImpact({ detail: "full", maxPolys: 0, hostRamGb: 16 });
    assert.equal(autoFull.effectiveMode, "preset");
    assert.equal(autoFull.tone, "info");
    assert.match(autoFull.footnote, /80K-tri preview cache/);

    const fast350 = describePolyBudgetImpact({ detail: "full", maxPolys: 350_000, hostRamGb: 16 });
    assert.equal(fast350.effectiveMode, "custom");
    assert.equal(fast350.tone, "info");

    const high1m = describePolyBudgetImpact({ detail: "full", maxPolys: 1_000_000, hostRamGb: 16 });
    assert.equal(high1m.effectiveMode, "custom");
    assert.equal(high1m.tone, "caution");
    assert.match(high1m.speedNote, /1\.5–2×/);

    const dense2mLow = describePolyBudgetImpact({ detail: "full", maxPolys: 2_000_000, hostRamGb: 16 });
    assert.equal(dense2mLow.tone, "danger");
    assert.match(dense2mLow.resourceNote, /swap/i);

    const dense2mHi = describePolyBudgetImpact({ detail: "full", maxPolys: 2_000_000, hostRamGb: 64 });
    assert.equal(dense2mHi.tone, "caution");

    const extreme5m = describePolyBudgetImpact({ detail: "full", maxPolys: 5_000_000, hostRamGb: 64 });
    assert.equal(extreme5m.tone, "danger");
    assert.match(extreme5m.headline, /Experimental/i);

    const extreme10m = describePolyBudgetImpact({ detail: "full", maxPolys: 10_000_000, hostRamGb: 16, photoCount: 180 });
    assert.equal(extreme10m.tone, "danger");
    assert.match(extreme10m.footnote, /180 photos/);

    const rawLow = describePolyBudgetImpact({ detail: "raw", maxPolys: 500_000, hostRamGb: 16 });
    assert.equal(rawLow.effectiveMode, "raw");
    assert.equal(rawLow.tone, "danger");
    assert.match(rawLow.headline, /ignores any polygon cap/i);

    const rawHi = describePolyBudgetImpact({ detail: "raw", maxPolys: 0, hostRamGb: 64 });
    assert.equal(rawHi.effectiveMode, "raw");
    assert.equal(rawHi.tone, "caution");
  });
});
