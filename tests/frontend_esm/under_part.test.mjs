// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  describeUnderPart,
  describeUnderPartChange,
  isOtherModel,
  underPartChangeWarning,
  underPartNote,
} from "../../frontend/assets/js/under_part.js";

function project(under = {}, rest = {}) {
  return {
    id: "scan 1",
    reconstruction: { status: "completed" },
    metrology: {
      dimensions_mm: { x: 90.25, y: 60.33, z: 24.27 },
      triangle_count: 5000,
      scale_factor_applied: 0.5,
      under_part: {
        kind: "stand",
        sure: true,
        left_out: true,
        decided: false,
        size_mm: [41.4, 40.6],
        height_mm: 30.7,
        picture: "under_part.png",
        marked_in: "orange",
        other: { file: "part_with_support_mm.stl", scale_factor: 0.5 },
        ...under,
      },
    },
    ...rest,
  };
}

const labels = (view) => view.buttons.map((b) => [b.label, b.leftOut]);

describe("the card about something under the part", () => {
  it("says what was left out and offers to put it back", () => {
    const view = describeUnderPart(project());
    assert.equal(view.asks, false);
    assert.equal(view.title, "Studio left out what your part was standing on");
    assert.match(view.text, /marked in orange: about 41 × 41 mm, 31 mm high\./);
    assert.equal(view.picture, "/api/sessions/scan%201/artifacts/under_part.png?v=5000");
    assert.deepEqual(labels(view), [["Looks right", true], ["It's part of my object, put it back", false]]);
  });

  it("asks when it is unclear, while the thing is still in the model", () => {
    const view = describeUnderPart(project({ sure: false, left_out: false }));
    assert.equal(view.asks, true);
    assert.equal(view.title, "Is the area marked in orange part of your object?");
    assert.match(view.text, /still in the model/);
    assert.deepEqual(labels(view), [["No, leave it out", true], ["Yes, keep it", false]]);
  });

  it("keeps the way back open after an answer", () => {
    const out = describeUnderPart(project({ decided: true }));
    assert.deepEqual([out.badge, out.picture, labels(out)], ["Left out", null, [["Put it back", false]]]);
    const kept = describeUnderPart(project({ decided: true, left_out: false }));
    assert.deepEqual([kept.badge, kept.asks, labels(kept)], ["Kept", false, [["Leave it out", true]]]);
  });

  it("never points to a picture that does not exist", () => {
    const view = describeUnderPart(project({ picture: null, left_out: false }));
    assert.equal(view.picture, null);
    assert.equal(view.title, "Is the thing at the bottom part of your object?");
    assert.doesNotMatch(JSON.stringify(view), /marked in/);
  });

  it("grows with a corrected scale", () => {
    const s = project();
    s.metrology.scale_factor_applied = 1.0;
    assert.match(describeUnderPart(s).text, /about 83 × 81 mm, 61 mm high/);
    assert.match(describeUnderPart(project({ height_mm: 0.3 })).text, /less than 1 mm high/);
  });

  it("stays away when there is nothing to choose", () => {
    assert.equal(describeUnderPart(null), null);
    assert.equal(describeUnderPart({ id: "a", metrology: null }), null);
    assert.equal(describeUnderPart({ id: "a", metrology: { under_part: null } }), null);
    assert.equal(describeUnderPart(project({ other: null })), null);
    assert.equal(describeUnderPart(project({}, { active_scan_pass: 2 })), null);
    assert.equal(describeUnderPart(project({}, { reconstruction: { status: "running" } })), null);
  });
});

describe("messages around it", () => {
  it("adds a sentence to the ready message only while the answer is open", () => {
    assert.match(underPartNote(project().metrology), /left out what your part was standing on/);
    assert.match(underPartNote(project({ left_out: false }).metrology), /needs to know if it belongs to it/);
    assert.equal(underPartNote(project({ decided: true }).metrology), "");
    assert.equal(underPartNote(project({ other: null }).metrology), "");
    assert.equal(underPartNote(null), "");
  });

  it("warns only when the exchange removes something", () => {
    assert.equal(underPartChangeWarning(project()), "");
    const s = project({}, { cad_rebuild: {}, cad_cleanup: {}, pipeline_handoff: { best_stl: { source: "mesh_edit" } } });
    assert.match(underPartChangeWarning(s), /made from it: the CAD model, the cleaned-up version, your edits\./);
    assert.match(underPartChangeWarning(project(), { cadJobRunning: true }), /CAD job that is running .* will be stopped/);
  });

  it("tells the new size and that a CAD job was stopped", () => {
    const { metrology } = project({ left_out: false, decided: true });
    assert.deepEqual(describeUnderPartChange({ metrology, stopped_cad_jobs: 0 }), {
      title: "Put back",
      text: "The model is now 90.25 × 60.33 × 24.27 mm.",
    });
    assert.match(describeUnderPartChange({ metrology, stopped_cad_jobs: 1 }).text, /it was stopped\. Start it again/);
    assert.equal(describeUnderPartChange({ metrology: project().metrology }).title, "Left out");
  });

  it("notices another model in a second window", () => {
    const shown = project().metrology;
    assert.equal(isOtherModel(shown, project({ decided: true }).metrology), false);
    assert.equal(isOtherModel(shown, project({ left_out: false }).metrology), true);
    assert.equal(isOtherModel(shown, { ...shown, dimensions_mm: { x: 99, y: 66, z: 26 } }), true);
    assert.equal(isOtherModel(null, shown), false);
    assert.equal(isOtherModel(shown, null), false);
  });
});
