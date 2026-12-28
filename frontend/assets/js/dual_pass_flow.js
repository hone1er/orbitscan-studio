// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Guided Dual-Pass Flip-Stitch Flow (Wave 5 UX §4).
 *
 * Pure helpers + zero-build ES module controller for `#flipStitchStepper`:
 * - Decides whether Joint 2-Pass Masked Reconstruction is allowed vs Legacy Mesh Stitch.
 * - Builds the POST request payload for either backend endpoint.
 * - Classifies alignment quality for the Step 4 `#stitchVerifyPanel`.
 * - Formats concise Pass 1 summaries.
 * - Strictly uses DOM text/property APIs (no HTML string injection).
 */

const JOINT_RECON_METHOD = "joint_recon";
const MESH_STITCH_METHOD = "mesh_stitch";

const JOINT_DISABLED_REASON = "Requires photos from both passes";

const NO_PHOTOS_ERROR_RE =
  /\b(no|missing|without|needs?|requires?)\b[^.\n]{0,40}\b(frames?|photos?|images?)\b|\b(frames?|photos?|images?)\b[^.\n]{0,40}\b(not found|missing|empty|required|unavailable)\b/i;

/**
 * Return true when a session has at least one captured photo/frame.
 * @param {object|null|undefined} session
 * @returns {boolean}
 */
export function hasPassPhotos(session) {
  return (
    Number(session?.frame_count || 0) > 0 ||
    (Array.isArray(session?.frames) && session.frames.length > 0)
  );
}

/**
 * Return true only when both Pass A and Pass B have captured photos.
 * @param {object|null|undefined} passA
 * @param {object|null|undefined} passB
 * @returns {boolean}
 */
export function canRunJointRecon(passA, passB) {
  return Boolean(hasPassPhotos(passA) && hasPassPhotos(passB));
}

/**
 * Resolve the default dual-pass combine method based on available photo frames.
 * When Pass B has not been selected yet, Joint Recon remains allowed as long as
 * Pass A has photos.
 *
 * @param {object|null|undefined} passA
 * @param {object|null|undefined} passB
 * @returns {{ method: "joint_recon" | "mesh_stitch", jointAllowed: boolean, disabledReason: string }}
 */
export function resolveDefaultDualPassMethod(passA, passB) {
  const passASelected = passA !== null && passA !== undefined;
  const passBSelected = passB !== null && passB !== undefined;

  if (!passASelected || !hasPassPhotos(passA)) {
    return {
      method: MESH_STITCH_METHOD,
      jointAllowed: false,
      disabledReason: JOINT_DISABLED_REASON,
    };
  }
  if (passBSelected && !hasPassPhotos(passB)) {
    return {
      method: MESH_STITCH_METHOD,
      jointAllowed: false,
      disabledReason: JOINT_DISABLED_REASON,
    };
  }
  return {
    method: JOINT_RECON_METHOD,
    jointAllowed: true,
    disabledReason: "",
  };
}

/**
 * Build the backend request descriptor for either Joint 2-Pass Masked
 * Reconstruction or Legacy Mesh Stitch.
 *
 * @param {string} sessionId
 * @param {string} passBId
 * @param {object} [opts]
 * @param {"joint_recon"|"mesh_stitch"} [opts.method="joint_recon"]
 * @param {string} [opts.mergeMode="auto"]
 * @param {string} [opts.detail="medium"]
 * @param {boolean} [opts.maskBackground=true]
 * @returns {{ url: string, body: object, label: string }}
 */
export function buildDualPassRequest(
  sessionId,
  passBId,
  {
    method = JOINT_RECON_METHOD,
    mergeMode = "auto",
    detail = "medium",
    maskBackground = true,
  } = {},
) {
  const encodedId = encodeURIComponent(sessionId);
  if (method === JOINT_RECON_METHOD) {
    return {
      url: `/api/sessions/${encodedId}/joint-reconstruct`,
      body: {
        pass_b_session_id: passBId,
        mask_background: Boolean(maskBackground),
        detail: detail || "medium",
      },
      label: "Joint 2-Pass Masked Reconstruction",
    };
  }
  return {
    url: `/api/sessions/${encodedId}/stitch-flip`,
    body: {
      flip_session_id: passBId,
      merge_mode: mergeMode || "auto",
    },
    label: "Legacy Mesh Stitch",
  };
}

function parseOptionalFiniteNumber(value) {
  if (value === null || value === undefined || value === "") return NaN;
  const num = Number(value);
  return Number.isFinite(num) ? num : NaN;
}

/**
 * Classify a stitch or joint-reconstruction completion result for Step 4
 * `#stitchVerifyPanel`.
 *
 * @param {object|null|undefined} st
 * @returns {{ level: "pass" | "warn" | "fail", badgeCls: string, badgeText: string, summary: string }}
 */
export function classifyStitchAlignment(st) {
  const rms = parseOptionalFiniteNumber(st?.icp_rms_mm);
  const fitQuality = String(st?.fit_quality || "").toLowerCase();
  const fitWarning = Boolean(st?.fit_warning);

  if (fitQuality === "poor" || fitQuality === "fail" || (Number.isFinite(rms) && rms > 3.0)) {
    return {
      level: "fail",
      badgeCls: "b-fail",
      badgeText: Number.isFinite(rms)
        ? `Alignment Mismatch (${rms.toFixed(2)} mm RMS)`
        : "Alignment Mismatch",
      summary: "Halves did not lock cleanly. Undo to restore Pass 1 safely.",
    };
  }
  if (fitQuality === "warn" || fitWarning || (Number.isFinite(rms) && rms > 1.0)) {
    return {
      level: "warn",
      badgeCls: "b-warn",
      badgeText: Number.isFinite(rms)
        ? `Slight Seam Drift (${rms.toFixed(2)} mm RMS)`
        : "Slight Seam Drift",
      summary:
        "Usable for rough enclosures or fit checks; for tighter seams, undo and re-shoot Pass 2 with more side overlap.",
    };
  }
  return {
    level: "pass",
    badgeCls: "b-pass",
    badgeText: "Clean Alignment",
    summary: Number.isFinite(rms)
      ? `Measured seam error: ${rms.toFixed(2)} mm RMS. Inspect the seam line in 3D, then keep or undo.`
      : "Joint 2-pass reconstruction finished. Inspect the seam line in 3D, then keep or undo.",
  };
}

function extractDimensionsMm(session) {
  const raw =
    session?.metrology?.dimensions_mm ||
    session?.reconstruction?.metrology?.dimensions_mm ||
    session?.dimensions_mm;
  if (!raw) return null;

  let x = NaN;
  let y = NaN;
  let z = NaN;
  if (Array.isArray(raw) && raw.length >= 3) {
    x = Number(raw[0]);
    y = Number(raw[1]);
    z = Number(raw[2]);
  } else if (typeof raw === "object") {
    x = Number(raw.x);
    y = Number(raw.y);
    z = Number(raw.z);
  }
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) return null;
  if (x <= 0 || y <= 0 || z <= 0) return null;
  return `${Math.round(x)} × ${Math.round(y)} × ${Math.round(z)} mm`;
}

function getPhotoCount(session) {
  const direct = Number(session?.frame_count || 0);
  if (Number.isFinite(direct) && direct > 0) return Math.round(direct);
  if (Array.isArray(session?.frames) && session.frames.length > 0) {
    return session.frames.length;
  }
  return 0;
}

/**
 * Format a concise single-line summary for Pass 1 (e.g.
 * `"42 photos · 112 × 64 × 28 mm"`, `"42 photos"`, or
 * `"Imported mesh · 112 × 64 × 28 mm"`).
 *
 * @param {object|null|undefined} session
 * @returns {string}
 */
export function formatPass1Summary(session) {
  if (!session) return "No project selected";
  const count = getPhotoCount(session);
  const head =
    count > 0 ? `${count} photo${count === 1 ? "" : "s"}` : "Imported mesh";
  const dims = extractDimensionsMm(session);
  return dims ? `${head} · ${dims}` : head;
}

/**
 * Decide whether the flip-rescan advisory banner should be displayed for the active session.
 * Pure helper with zero DOM side effects.
 *
 * @param {object|null|undefined} session
 * @param {object} [opts]
 * @param {string|null} [opts.dismissedKey=null]
 * @returns {{ show: boolean, key: string, rec: object|null }}
 */
export function shouldShowFlipRecommendation(session, { dismissedKey = null } = {}) {
  const rec = session?.metrology?.flip_recommendation;
  if (!session?.id || !rec || rec.recommended !== true) {
    return { show: false, key: "", rec: null };
  }
  if (session.dual_pass_stitch) {
    return { show: false, key: "", rec };
  }
  if (Number(session.active_scan_pass || 1) === 2) {
    return { show: false, key: "", rec };
  }
  const key = `${session.id}:${rec.severity || "recommended"}:${rec.score ?? ""}:${session.metrology?.triangle_count ?? ""}`;
  if (dismissedKey && dismissedKey === key) {
    return { show: false, key, rec };
  }
  return { show: true, key, rec };
}

/**
 * Build a concise state descriptor for the same-project Side 2 flip-pass banner.
 * Pure helper with zero DOM side effects.
 *
 * @param {object|null|undefined} session
 * @returns {{
 *   visible: boolean,
 *   status: string,
 *   pass1Count: number,
 *   pass2Count: number,
 *   pass2Usable: number,
 *   canBuildPass2: boolean,
 *   canStitchNow: boolean,
 *   headline: string,
 *   detail: string,
 * }}
 */
export function formatFlipPassBannerState(session) {
  const fp = session?.flip_pass;
  const activePass = Number(session?.active_scan_pass || 1);
  const frames = Array.isArray(session?.frames) ? session.frames : [];
  const p1Frames = frames.filter((f) => Number(f?.scan_pass || 1) !== 2);
  const p2Frames = frames.filter((f) => Number(f?.scan_pass || 1) === 2);
  const p2UsableComputed = p2Frames.filter((f) => f?.analysis?.verdict !== "reject").length;

  const pass1Count = Number.isFinite(Number(fp?.pass1_frame_count))
    ? Number(fp.pass1_frame_count)
    : p1Frames.length;
  const pass2Count = Number.isFinite(Number(fp?.pass2_frame_count))
    ? Number(fp.pass2_frame_count)
    : p2Frames.length;
  const pass2Usable = Number.isFinite(Number(fp?.pass2_usable_count))
    ? Number(fp.pass2_usable_count)
    : p2UsableComputed;

  const hasPass2Stl = Boolean(fp?.pass2_stl);
  const status = String(fp?.status || (activePass === 2 ? "ready_to_capture" : "idle"));
  const visible = Boolean(
    session?.id &&
      (activePass === 2 ||
        (fp && ["ready_to_capture", "capturing", "reconstructing", "stitching", "ready_to_stitch", "paused", "failed"].includes(status))),
  );

  const canBuildPass2 =
    pass2Usable >= 6 && status !== "reconstructing" && status !== "stitching";
  const canStitchNow =
    hasPass2Stl && status !== "reconstructing" && status !== "stitching";

  let headline = "Side 2 (Flipped Pass) Ready";
  let detail =
    "Flip the part 180° upside down on the mat, then capture Side 2 photos inside this same project. Side 1 stays safely saved.";
  if (status === "capturing") {
    headline = `Capturing Side 2 (${pass2Usable} usable / ${pass2Count} shot${pass2Count === 1 ? "" : "s"})`;
    detail =
      pass2Usable >= 6
        ? "Side 2 has enough photos to build and auto-stitch with Side 1 into a full 360° mesh."
        : `Capture at least ${Math.max(1, 6 - pass2Usable)} more sharp photo${6 - pass2Usable === 1 ? "" : "s"} of the flipped side, or start Auto-Scan.`;
  } else if (status === "reconstructing") {
    headline = "Building Side 2 3D Model…";
    detail = fp?.auto_stitch
      ? "Side 2 will automatically stitch onto Side 1 as soon as reconstruction finishes."
      : "Reconstructing the flipped underside without touching Side 1.";
  } else if (status === "stitching") {
    headline = "Stitching Side 1 + Side 2 (360°)…";
    detail = "Aligning both passes into a single watertight millimeter STL.";
  } else if (status === "ready_to_stitch") {
    headline = "Side 2 Model Ready to Stitch";
    detail = "Both Side 1 and Side 2 STLs are saved in this project. Click Stitch to merge them into a 360° model.";
  } else if (status === "failed") {
    headline = hasPass2Stl ? "Side 2 Saved — Stitch Needs Retry" : "Side 2 Build Needs Attention";
    detail = fp?.error
      ? String(fp.error)
      : (hasPass2Stl
          ? "Pass 2 STL is safely preserved. Retry stitching or rescan Side 2 with more overlap."
          : "Check capture sharpness/overlap and rebuild or rescan Side 2.");
  } else if (status === "paused") {
    headline = "Side 2 Paused (Viewing Side 1)";
    detail = "Resume Side 2 capture whenever you are ready, or discard Side 2 to keep only Side 1.";
  }

  return {
    visible,
    status,
    pass1Count,
    pass2Count,
    pass2Usable,
    canBuildPass2,
    canStitchNow,
    headline,
    detail,
  };
}

function byId(id) {
  return typeof document !== "undefined" ? document.getElementById(id) : null;
}

function setText(el, text) {
  if (el) el.textContent = text;
}

function createTextSpan(text, className) {
  const el = document.createElement("span");
  if (className) el.className = className;
  el.textContent = text;
  return el;
}

async function readErrorDetail(res) {
  try {
    const contentType = res.headers?.get?.("content-type") || "";
    if (contentType.includes("json")) {
      const payload = await res.json();
      if (typeof payload?.detail === "string") return payload.detail;
      if (typeof payload?.message === "string") return payload.message;
      if (typeof payload?.error === "string") return payload.error;
      return JSON.stringify(payload);
    }
    const payload = await res.json();
    if (typeof payload?.detail === "string") return payload.detail;
    if (typeof payload?.message === "string") return payload.message;
    if (typeof payload?.error === "string") return payload.error;
  } catch {
    try {
      const txt = await res.text();
      if (txt) return txt;
    } catch {
      // Ignore secondary body-read errors.
    }
  }
  return res?.statusText || `HTTP ${res?.status ?? "error"}`;
}

function isNoPhotosFallbackError(status, detail) {
  return status === 400 && NO_PHOTOS_ERROR_RE.test(String(detail || ""));
}

/**
 * Create the DOM controller for the Guided Dual-Pass Flip-Stitch stepper.
 *
 * @param {object} options
 * @param {() => (object|null|undefined)} [options.getSession]
 * @param {() => (object|null|undefined)} [options.getFlipSession]
 * @param {() => void} [options.onSelectNewFlipProject]
 * @param {(result: object, method: "joint_recon"|"mesh_stitch") => (void|Promise<void>)} [options.onRunComplete]
 * @param {(result: object) => (void|Promise<void>)} [options.onUndoComplete]
 * @param {(session: object|null|undefined) => (void|Promise<void>)} [options.onKeep]
 * @param {typeof fetch} [options.fetcher=fetch]
 * @param {(title: string, detail?: string, tone?: string, durationMs?: number) => void} [options.toastFn]
 * @param {(btn: HTMLElement|null, busyText: string, fn: () => Promise<any>) => Promise<any>} [options.withButtonBusyFn]
 */
export function createDualPassFlowController({
  getSession,
  getFlipSession,
  onSelectNewFlipProject,
  onRunComplete,
  onUndoComplete,
  onKeep,
  fetcher = fetch,
  toastFn,
  withButtonBusyFn,
} = {}) {
  let selectedMethod = JOINT_RECON_METHOD;
  let userPickedMethod = false;
  let bound = false;
  let lastSessionId = null;
  let dismissedVerifySessionId = null;

  function toast(title, detail = "", tone = "info", durationMs) {
    if (typeof toastFn === "function") {
      toastFn(title, detail, tone, durationMs);
    }
  }

  function runWithBusy(btn, busyLabel, fn) {
    if (typeof withButtonBusyFn === "function" && btn) {
      return withButtonBusyFn(btn, busyLabel, fn);
    }
    return fn();
  }

  function getElements() {
    return {
      pass1Name: byId("flipPass1Name"),
      pass1Meta: byId("flipPass1Meta"),
      pass1Badge: byId("flipPass1Badge"),
      btnChooseFlip: byId("btnChooseFlip"),
      btnNewFlipProject: byId("btnNewFlipProject"),
      methodJoint: byId("flipMethodJoint"),
      methodJointReason: byId("flipMethodJointReason"),
      methodLegacy: byId("flipMethodLegacy"),
      mergeMode: byId("stitchMergeMode"),
      jointDetail: byId("flipJointDetail"),
      btnStitchFlip: byId("btnStitchFlip"),
      verifyPanel: byId("stitchVerifyPanel"),
      verifyBadge: byId("stitchVerifyBadge"),
      verifyText: byId("stitchVerifyText"),
      btnKeepStitched: byId("btnKeepStitched"),
      btnUndoStitch: byId("btnUndoStitch"),
      dlStitchedStl: byId("dlStitchedStl"),
    };
  }

  function applyMethodToDom(els, method, jointAllowed, hasBoth) {
    if (els.methodJoint) {
      els.methodJoint.disabled = !jointAllowed;
      els.methodJoint.checked = method === JOINT_RECON_METHOD;
    }
    if (els.methodLegacy) {
      els.methodLegacy.checked = method === MESH_STITCH_METHOD;
    }
    if (els.mergeMode) {
      els.mergeMode.disabled = method !== MESH_STITCH_METHOD;
    }
    if (els.jointDetail) {
      els.jointDetail.disabled = method !== JOINT_RECON_METHOD;
    }
    if (els.btnStitchFlip) {
      els.btnStitchFlip.textContent =
        method === JOINT_RECON_METHOD
          ? "Run Joint 2-Pass Recon"
          : "Stitch Meshes 360°";
      els.btnStitchFlip.disabled = !hasBoth;
    }
  }

  function getSelectedMethod() {
    const els = getElements();
    if (els.methodLegacy?.checked && !els.methodLegacy.disabled) {
      return MESH_STITCH_METHOD;
    }
    if (els.methodJoint?.checked && !els.methodJoint.disabled) {
      return JOINT_RECON_METHOD;
    }
    return selectedMethod;
  }

  function setSelectedMethod(method, { fromUser = false } = {}) {
    const normalized =
      method === MESH_STITCH_METHOD ? MESH_STITCH_METHOD : JOINT_RECON_METHOD;
    const session = getSession?.();
    const flipSession = getFlipSession?.();
    const resolved = resolveDefaultDualPassMethod(session, flipSession);

    const effective =
      normalized === JOINT_RECON_METHOD && !resolved.jointAllowed
        ? MESH_STITCH_METHOD
        : normalized;

    selectedMethod = effective;
    if (fromUser) userPickedMethod = true;

    const els = getElements();
    if (els.methodJointReason) {
      setText(els.methodJointReason, resolved.disabledReason);
      els.methodJointReason.hidden = !resolved.disabledReason;
    }
    applyMethodToDom(
      els,
      selectedMethod,
      resolved.jointAllowed,
      Boolean(session?.id && flipSession?.id && session.id !== flipSession.id),
    );
    return selectedMethod;
  }

  function showVerifyPanel(result, downloadUrl) {
    const els = getElements();
    const verdict = classifyStitchAlignment(result);

    if (els.verifyBadge) {
      els.verifyBadge.className = `badge ${verdict.badgeCls}`;
      els.verifyBadge.textContent = verdict.badgeText;
    }
    if (els.verifyText) {
      els.verifyText.textContent = verdict.summary;
    }
    if (els.dlStitchedStl) {
      const href = downloadUrl || result?.download_url || "";
      if (href) {
        els.dlStitchedStl.href = href;
        els.dlStitchedStl.hidden = false;
        els.dlStitchedStl.style.display = "";
      } else {
        els.dlStitchedStl.removeAttribute?.("href");
        els.dlStitchedStl.hidden = true;
        els.dlStitchedStl.style.display = "none";
      }
    }
    if (els.verifyPanel) {
      els.verifyPanel.hidden = false;
      els.verifyPanel.style.display = "";
      els.verifyPanel.dataset.alignmentLevel = verdict.level;
    }
    return verdict;
  }

  function hideVerifyPanel() {
    const els = getElements();
    if (els.verifyPanel) {
      els.verifyPanel.hidden = true;
      els.verifyPanel.style.display = "none";
      delete els.verifyPanel.dataset.alignmentLevel;
    }
  }

  function syncFromSession(session, flipSession) {
    const els = getElements();
    const sessionId = session?.id ?? null;

    if (sessionId !== lastSessionId) {
      lastSessionId = sessionId;
      userPickedMethod = false;
      dismissedVerifySessionId = null;
      hideVerifyPanel();
    }

    if (els.pass1Name) {
      setText(els.pass1Name, session?.name || session?.id || "No project selected");
    }
    if (els.pass1Meta) {
      if (typeof document !== "undefined" && typeof els.pass1Meta.replaceChildren === "function") {
        els.pass1Meta.replaceChildren(createTextSpan(formatPass1Summary(session)));
      } else {
        setText(els.pass1Meta, formatPass1Summary(session));
      }
    }
    if (els.pass1Badge) {
      const photosOk = hasPassPhotos(session);
      if (!session) {
        els.pass1Badge.className = "badge b-muted";
        els.pass1Badge.textContent = "None";
      } else if (photosOk) {
        els.pass1Badge.className = "badge b-pass";
        els.pass1Badge.textContent = "Photos Ready";
      } else {
        els.pass1Badge.className = "badge b-warn";
        els.pass1Badge.textContent = "Mesh Only";
      }
    }

    if (els.btnChooseFlip) {
      els.btnChooseFlip.disabled = !session;
      els.btnChooseFlip.setAttribute("aria-pressed", flipSession ? "true" : "false");
    }
    if (els.btnNewFlipProject) {
      els.btnNewFlipProject.disabled = !session;
    }

    const resolved = resolveDefaultDualPassMethod(session, flipSession);
    if (els.methodJointReason) {
      setText(els.methodJointReason, resolved.disabledReason);
      els.methodJointReason.hidden = !resolved.disabledReason;
    }

    if (!resolved.jointAllowed) {
      selectedMethod = MESH_STITCH_METHOD;
    } else if (!userPickedMethod) {
      selectedMethod = resolved.method;
    }

    const hasBoth = Boolean(
      session?.id && flipSession?.id && session.id !== flipSession.id,
    );
    applyMethodToDom(els, selectedMethod, resolved.jointAllowed, hasBoth);

    if (session && sessionId !== dismissedVerifySessionId) {
      if (session.dual_pass_stitch) {
        const defaultUrl = `/api/sessions/${encodeURIComponent(session.id)}/artifacts/stitched_full_360_mm.stl`;
        showVerifyPanel(
          session.dual_pass_stitch,
          session.dual_pass_stitch.download_url || defaultUrl,
        );
      } else if (session.joint_recon?.status === "completed") {
        showVerifyPanel(
          session.joint_recon,
          session.joint_recon.download_url || "",
        );
      }
    }

    return { method: selectedMethod, ...resolved };
  }

  async function postRequest(req) {
    return fetcher(req.url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(req.body),
    });
  }

  async function run() {
    const session = getSession?.();
    const flipSession = getFlipSession?.();
    if (!session?.id) {
      toast("No active project", "Open Pass 1 before combining two scans.", "warn");
      return null;
    }
    if (!flipSession?.id) {
      toast(
        "Choose the flipped scan first",
        "Pick the project that holds the scan of the part upside-down.",
        "warn",
      );
      return null;
    }
    if (session.id === flipSession.id) {
      toast(
        "Choose a different project",
        "Pass 2 must be a separate scan of the flipped side.",
        "warn",
      );
      return null;
    }

    const els = getElements();
    const mergeMode = els.mergeMode?.value || "auto";
    const detail = els.jointDetail?.value || "medium";

    let method = getSelectedMethod();
    if (method === JOINT_RECON_METHOD && !canRunJointRecon(session, flipSession)) {
      method = MESH_STITCH_METHOD;
      setSelectedMethod(MESH_STITCH_METHOD);
    }

    let req = buildDualPassRequest(session.id, flipSession.id, {
      method,
      mergeMode,
      detail,
      maskBackground: true,
    });

    let res;
    try {
      res = await postRequest(req);
    } catch (err) {
      toast(`${req.label} failed`, String(err?.message || err), "error");
      return null;
    }

    if (!res.ok && method === JOINT_RECON_METHOD) {
      const errDetail = await readErrorDetail(res);
      if (isNoPhotosFallbackError(res.status, errDetail)) {
        toast(
          "Switching to Legacy Mesh Stitch",
          "One or both passes had no photo frames for joint reconstruction.",
          "warn",
        );
        method = MESH_STITCH_METHOD;
        selectedMethod = MESH_STITCH_METHOD;
        applyMethodToDom(els, method, false, true);
        if (els.methodJointReason) {
          setText(els.methodJointReason, JOINT_DISABLED_REASON);
          els.methodJointReason.hidden = false;
        }
        req = buildDualPassRequest(session.id, flipSession.id, {
          method,
          mergeMode,
          detail,
          maskBackground: true,
        });
        try {
          res = await postRequest(req);
        } catch (err) {
          toast(`${req.label} failed`, String(err?.message || err), "error");
          return null;
        }
      } else {
        toast(`${req.label} failed`, errDetail, "error");
        return null;
      }
    }

    if (!res.ok) {
      const errDetail = await readErrorDetail(res);
      toast(`${req.label} failed`, errDetail, "error");
      return null;
    }

    const out = await res.json();
    const downloadUrl =
      out?.download_url ||
      (method === MESH_STITCH_METHOD
        ? `/api/sessions/${encodeURIComponent(session.id)}/artifacts/stitched_full_360_mm.stl`
        : "");

    dismissedVerifySessionId = null;
    showVerifyPanel(out, downloadUrl);

    if (typeof onRunComplete === "function") {
      await onRunComplete(out, method);
    }
    return out;
  }

  async function undoStitch() {
    const session = getSession?.();
    if (!session?.id) return null;
    const confirmed =
      typeof window === "undefined" || typeof window.confirm !== "function"
        ? true
        : window.confirm(
            "Remove the stitched 360° model and revert to your original single scan? Both source scans are kept.",
          );
    if (!confirmed) return null;

    let res;
    try {
      res = await fetcher(
        `/api/sessions/${encodeURIComponent(session.id)}/stitch-flip`,
        { method: "DELETE" },
      );
    } catch (err) {
      toast("Couldn't undo the stitch", String(err?.message || err), "error");
      return null;
    }

    if (!res.ok) {
      const errDetail = await readErrorDetail(res);
      toast("Couldn't undo the stitch", errDetail, "error");
      return null;
    }

    const out = await res.json().catch(() => ({ ok: true, reverted: true }));
    dismissedVerifySessionId = session.id;
    hideVerifyPanel();
    toast("Reverted to single scan", "", "ok");

    if (typeof onUndoComplete === "function") {
      await onUndoComplete(out);
    }
    return out;
  }

  function bindEvents() {
    if (bound) return;
    bound = true;
    const els = getElements();

    els.methodJoint?.addEventListener("change", () => {
      if (els.methodJoint.checked) {
        setSelectedMethod(JOINT_RECON_METHOD, { fromUser: true });
      }
    });
    els.methodLegacy?.addEventListener("change", () => {
      if (els.methodLegacy.checked) {
        setSelectedMethod(MESH_STITCH_METHOD, { fromUser: true });
      }
    });
    els.btnNewFlipProject?.addEventListener("click", () => {
      if (typeof onSelectNewFlipProject === "function") {
        onSelectNewFlipProject();
      }
    });
    els.btnStitchFlip?.addEventListener("click", (e) => {
      const method = getSelectedMethod();
      const busyLabel =
        method === JOINT_RECON_METHOD ? "Reconstructing…" : "Stitching…";
      return runWithBusy(e?.currentTarget || els.btnStitchFlip, busyLabel, () =>
        run(),
      );
    });
    els.btnKeepStitched?.addEventListener("click", async () => {
      const session = getSession?.();
      dismissedVerifySessionId = session?.id ?? null;
      hideVerifyPanel();
      if (typeof onKeep === "function") {
        await onKeep(session);
      }
    });
    els.btnUndoStitch?.addEventListener("click", (e) => {
      return runWithBusy(e?.currentTarget || els.btnUndoStitch, "Undoing…", () =>
        undoStitch(),
      );
    });
  }

  return {
    syncFromSession,
    getSelectedMethod,
    setSelectedMethod,
    showVerifyPanel,
    hideVerifyPanel,
    run,
    bindEvents,
  };
}
