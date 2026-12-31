// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The card about something that lay under the part during the scan: paper, cardboard, a roll, putty.
 *
 * Studio finishes such a scan twice, with and without that thing. If it is plain to see, the model comes without it,
 * otherwise this card asks. Either way one click brings the other version.
 */

import { el } from "./dom.js";

/**
 * What the card has to say about this project. `null` hides it.
 *
 * @param {object|null|undefined} session
 * @returns {{
 *   asks: boolean, decided: boolean, leftOut: boolean, badge: string, title: string, text: string,
 *   picture: string|null, buttons: Array<{ label: string, leftOut: boolean, strong: boolean }>,
 * }|null}
 */
export function describeUnderPart(session) {
  const met = session?.metrology;
  const under = met?.under_part;
  if (!session?.id || !under?.other || Number(session.active_scan_pass || 1) === 2) return null;
  if (["queued", "running"].includes(session.reconstruction?.status)) return null;

  const leftOut = Boolean(under.left_out);
  const size = sizeText(under, met.scale_factor_applied);
  if (under.decided) {
    return {
      asks: false,
      decided: true,
      leftOut,
      badge: leftOut ? "Left out" : "Kept",
      title: leftOut ? "What lay under your part is not in the model" : "What lay under your part is in the model",
      text: `It was ${size}.`,
      picture: null,
      buttons: [{ label: leftOut ? "Put it back" : "Leave it out", leftOut: !leftOut, strong: false }],
    };
  }

  const name = met.triangle_count ?? "";
  const picture = under.picture
    ? `/api/sessions/${encodeURIComponent(session.id)}/artifacts/${encodeURIComponent(under.picture)}?v=${encodeURIComponent(name)}`
    : null;
  const marked = picture && under.marked_in ? `marked in ${under.marked_in}` : "";
  if (leftOut) {
    return {
      asks: false,
      decided: false,
      leftOut,
      badge: "Left out",
      title: "Studio left out what your part was standing on",
      text:
        `It has another color than your part${marked ? ` and is ${marked}` : ""}: ${size}. ` +
        "The side that lay on it can't be seen in a scan, so it is closed flat.",
      picture,
      buttons: [
        { label: "Looks right", leftOut: true, strong: true },
        { label: "It's part of my object, put it back", leftOut: false, strong: false },
      ],
    };
  }
  return {
    asks: true,
    decided: false,
    leftOut,
    badge: "Question",
    title: `Is ${marked ? `the area ${marked}` : "the thing at the bottom"} part of your object?`,
    text: `It has another color than the rest and stands on the platter: ${size}. It is still in the model.`,
    picture,
    buttons: [
      { label: "No, leave it out", leftOut: true, strong: true },
      { label: "Yes, keep it", leftOut: false, strong: false },
    ],
  };
}

/** The size grows with the model when the user corrects its scale. */
function sizeText(under, scaleNow) {
  const scale = Number(scaleNow) / Number(under.other.scale_factor);
  const grow = Number.isFinite(scale) && scale > 0 ? scale : 1;
  const mm = (v) => Math.round(Number(v) * grow);
  const [wide, deep] = under.size_mm || [];
  const high = Number(under.height_mm) * grow;
  const height = high < 1 ? "less than 1 mm high" : `${Math.round(high)} mm high`;
  return `about ${mm(wide)} × ${mm(deep)} mm, ${height}`;
}

/** One more sentence for the "your model is ready" message. Empty if there is nothing to look at. */
export function underPartNote(metrology) {
  const under = metrology?.under_part;
  if (!under?.other || under.decided) return "";
  return under.left_out
    ? "Studio left out what your part was standing on."
    : "Something in another color is under your part: Studio needs to know if it belongs to it.";
}

/** Is this another model than the one on screen? Then someone resized it or chose the other version. */
export function isOtherModel(shown, now) {
  const marks = (m) => JSON.stringify([m.dimensions_mm, m.triangle_count, Boolean(m.under_part?.left_out)]);
  return Boolean(shown && now) && marks(shown) !== marks(now);
}

/** What to tell the user after the model changed. */
export function describeUnderPartChange(result) {
  const met = result?.metrology || {};
  const d = met.dimensions_mm;
  const size = d ? `The model is now ${d.x} × ${d.y} × ${d.z} mm.` : "";
  const cad = result?.stopped_cad_jobs
    ? " A CAD job was still working with the old model, so it was stopped. Start it again when you're ready."
    : "";
  return {
    title: met.under_part?.left_out ? "Left out" : "Put back",
    text: `${size}${cad}`.trim(),
  };
}

/** Does choosing the other version throw away work that was made from this one? */
export function underPartChangeWarning(session, { cadJobRunning = false } = {}) {
  const lost = [];
  if (session?.cad_rebuild) lost.push("the CAD model");
  if (session?.cad_cleanup) lost.push("the cleaned-up version");
  if (session?.dual_pass_stitch) lost.push("the two-sided model");
  if (session?.pipeline_handoff?.best_stl?.source === "mesh_edit") lost.push("your edits");
  const lines = [];
  if (lost.length) lines.push(`This replaces the scan. It removes what was made from it: ${lost.join(", ")}.`);
  if (cadJobRunning) lines.push("The CAD job that is running uses the old model, so it will be stopped.");
  return lines.length ? `${lines.join("\n\n")}\n\nContinue?` : "";
}

/**
 * Draws the card into `root`. `choose(leftOut, button)` is called with the answer.
 *
 * @param {HTMLElement|null} root
 * @param {object|null|undefined} session
 * @param {(leftOut: boolean, button: HTMLElement) => void} choose
 */
export function renderUnderPartCard(root, session, choose) {
  if (!root) return;
  const view = describeUnderPart(session);
  const state = view ? JSON.stringify([session.id, view]) : "";
  if (root.dataset.state === state) return; // the project is drawn again every few seconds
  root.dataset.state = state;
  root.hidden = !view;
  root.classList.toggle("asks", Boolean(view?.asks));
  root.classList.toggle("small", Boolean(view?.decided));
  if (!view) {
    root.replaceChildren();
    return;
  }
  const picture = view.picture
    ? el("img", { className: "under-part-picture", src: view.picture, alt: "Your scan. What lay under the part is marked in color." })
    : null;
  picture?.addEventListener("error", () => picture.remove());
  const badge = el("span", { className: `badge ${view.asks ? "b-warn" : "b-a"}`, text: view.badge });
  const buttons = view.buttons.map((b) =>
    el("button", {
      type: "button",
      className: `${b.strong ? "primary" : "ghost"} sm`,
      text: b.label,
      dataset: { leftOut: String(b.leftOut) },
      on: { click: (e) => choose(b.leftOut, e.currentTarget) },
    }),
  );
  root.replaceChildren(
    ...[picture].filter(Boolean),
    el(
      "div",
      { className: "under-part-words" },
      el("div", { className: "row-auto under-part-title" }, badge, el("strong", { text: view.title })),
      el("div", { className: "under-part-text", text: view.text }),
      el("div", { className: "row-auto under-part-buttons" }, ...buttons),
    ),
  );
}
