// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import test from "node:test";

import {
  computePipelineProgress,
  formatTriggerLabel,
  renderPipelineProgressSummary,
  shouldAutoNavigateToPipeline,
} from "../../frontend/assets/js/pipeline_progress.js";

function makeFakeElement(tag) {
  const attrs = new Map();
  const children = [];
  return {
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    dataset: {},
    style: {},
    setAttribute(k, v) {
      attrs.set(k, String(v));
    },
    getAttribute(k) {
      return attrs.get(k);
    },
    appendChild(child) {
      children.push(child);
      return child;
    },
    replaceChildren(...nodes) {
      children.length = 0;
      children.push(...nodes);
    },
    get children() {
      return children;
    },
    get innerHTML() {
      throw new Error("innerHTML must never be accessed in pipeline_progress.js");
    },
    set innerHTML(_v) {
      throw new Error("innerHTML must never be set in pipeline_progress.js");
    },
  };
}

const fakeDoc = {
  createElement: (tag) => makeFakeElement(tag),
};

test("formatTriggerLabel produces human-readable trigger descriptions", () => {
  assert.equal(formatTriggerLabel("on_cad_complete"), "Triggered on CAD complete");
  assert.equal(formatTriggerLabel("on_scan_complete"), "Triggered on scan complete");
  assert.equal(formatTriggerLabel("manual"), "Manual run");
  assert.equal(formatTriggerLabel(""), "Manual run");
});

test("computePipelineProgress handles running, paused, completed, and failed runs", () => {
  const running = computePipelineProgress({
    status: "running",
    created_at: "2026-12-31T17:00:00",
    step_results: [
      { step_id: "s1", extension_id: "print-prep", status: "running", stage: "Consulting AI advisor" },
      { step_id: "s2", extension_id: "bambu-studio", status: "pending", stage: null },
    ],
  });
  assert.equal(running.totalSteps, 2);
  assert.equal(running.activeStepIndex, 0);
  assert.equal(running.pct, 25);
  assert.equal(running.isRunning, true);
  assert.match(running.summaryText, /Step 1 of 2 · print-prep · Consulting AI advisor/);

  const paused = computePipelineProgress({
    status: "waiting_input",
    paused_step_index: 0,
    step_results: [
      { step_id: "s1", extension_id: "print-prep", status: "waiting_input" },
      { step_id: "s2", extension_id: "bambu-studio", status: "pending" },
    ],
  });
  assert.equal(paused.isPaused, true);
  assert.match(paused.summaryText, /Paused on Step 1 of 2 · print-prep/);

  const done = computePipelineProgress({
    status: "completed",
    step_results: [
      { step_id: "s1", extension_id: "print-prep", status: "completed" },
      { step_id: "s2", extension_id: "bambu-studio", status: "completed" },
    ],
  });
  assert.equal(done.pct, 100);
  assert.equal(done.summaryText, "Completed 2 of 2 steps");

  const failed = computePipelineProgress({
    status: "failed",
    step_results: [
      { step_id: "s1", extension_id: "print-prep", status: "failed" },
      { step_id: "s2", extension_id: "bambu-studio", status: "skipped" },
    ],
  });
  assert.equal(failed.isTerminal, true);
  assert.match(failed.summaryText, /Failed on Step 1 of 2 · print-prep/);
});

test("shouldAutoNavigateToPipeline triggers once on start/trigger and on waiting_input, never on step_progress", () => {
  const seen = new Set();
  const runStart = { run_id: "prun_1", status: "running", trigger_event: "on_cad_complete" };
  assert.equal(shouldAutoNavigateToPipeline(runStart, { seenAutoNavIds: seen, eventKind: "started" }), true);
  seen.add("prun_1");
  assert.equal(shouldAutoNavigateToPipeline(runStart, { seenAutoNavIds: seen, eventKind: "triggered" }), false);
  assert.equal(shouldAutoNavigateToPipeline(runStart, { seenAutoNavIds: seen, eventKind: "step_progress" }), false);

  const runWait = { run_id: "prun_1", status: "waiting_input", paused_step_index: 0 };
  assert.equal(shouldAutoNavigateToPipeline(runWait, { seenAutoNavIds: seen, eventKind: "waiting_input" }), true);
  seen.add("prun_1:waiting:0");
  assert.equal(shouldAutoNavigateToPipeline(runWait, { seenAutoNavIds: seen, eventKind: "waiting_input" }), false);
});

test("renderPipelineProgressSummary renders pure DOM progress bar without innerHTML", () => {
  const container = makeFakeElement("div");
  const run = {
    run_id: "prun_dom",
    status: "running",
    trigger_event: "on_cad_complete",
    step_results: [
      { step_id: "s1", extension_id: "print-prep", status: "completed" },
      { step_id: "s2", extension_id: "bambu-studio", status: "running", stage: "Slicing" },
    ],
  };
  const prog = renderPipelineProgressSummary(container, run, { doc: fakeDoc });
  assert.equal(prog.pct, 75);
  assert.equal(container.children.length, 2);
  const track = container.children[1];
  assert.equal(track.getAttribute("role"), "progressbar");
  assert.equal(track.getAttribute("aria-valuenow"), "75");
  assert.equal(track.children[0].className, "pipe-progress-fill is-running");
  assert.equal(track.children[0].style.width, "75%");
});
