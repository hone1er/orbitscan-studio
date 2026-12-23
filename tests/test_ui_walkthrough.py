# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static HTML/CSS/JS integrity and API parity checks for OrbitScan Studio Desktop & Mobile UI."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.server import app

ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "frontend" / "index.html"
PHONE_HTML = ROOT / "frontend" / "phone.html"
JS_DIR = ROOT / "frontend" / "assets" / "js"
APP_JS = JS_DIR / "app.js"
DOM_JS = JS_DIR / "dom.js"
VIEWPORT3D_JS = JS_DIR / "viewport3d.js"
MODEL_PICKER_JS = JS_DIR / "model_picker.js"
CAD_CARDS_JS = JS_DIR / "cad_cards.js"
CAD_CONTEXT_JS = JS_DIR / "cad_context.js"
RIG_PANEL_JS = JS_DIR / "rig_panel.js"
JS_MODULES = (DOM_JS, VIEWPORT3D_JS, MODEL_PICKER_JS, CAD_CARDS_JS, CAD_CONTEXT_JS, RIG_PANEL_JS, APP_JS)


def _all_js_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in JS_MODULES)


def _extract_select_block(html: str, select_id: str) -> str:
    m = re.search(rf'<select[^>]*\bid="{re.escape(select_id)}"[^>]*>(.*?)</select>', html, re.DOTALL)
    assert m is not None, f"Missing <select id='{select_id}'>"
    return m.group(1)


def _extract_js_function(source: str, fn_name: str, *, strip_export: bool = True) -> str:
    m = re.search(rf"(?:export\s+)?(?:async\s+)?function\s+{re.escape(fn_name)}\s*\([^)]*\)\s*\{{", source)
    assert m is not None, f"Missing JS function {fn_name}()"
    depth = 0
    for idx in range(m.end() - 1, len(source)):
        ch = source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                snippet = source[m.start() : idx + 1]
                if strip_export and snippet.startswith("export "):
                    snippet = snippet[len("export ") :]
                return snippet
    raise AssertionError(f"Unclosed JS function {fn_name}()")


def _extract_js_function_from_modules(fn_name: str, *, strip_export: bool = True) -> str:
    for mod in JS_MODULES:
        src = mod.read_text(encoding="utf-8")
        if re.search(rf"(?:export\s+)?(?:async\s+)?function\s+{re.escape(fn_name)}\s*\([^)]*\)\s*\{{", src):
            return _extract_js_function(src, fn_name, strip_export=strip_export)
    raise AssertionError(f"Missing JS function {fn_name}() across frontend/assets/js/*.js")


def _run_node_esm(js: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    res = subprocess.run([node, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr


def _find_undefined_css_vars(html: str) -> set[str]:
    defined = set(re.findall(r"(--[A-Za-z0-9_-]+)\s*:", html))
    used = set(re.findall(r"var\(\s*(--[A-Za-z0-9_-]+)\b", html))
    return used - defined


def test_desktop_index_html_integrity_and_controls() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")

    # 1. Zero undefined CSS custom properties (catches regressions like var(--accent))
    assert "var(--accent)" not in html
    undefined = _find_undefined_css_vars(html)
    assert not undefined, f"Undefined CSS var(--...) in frontend/index.html: {sorted(undefined)}"

    # 2. T3 Code provider present in both Mesh->CAD and Guided Onboarding selects
    for sel_id in ("cadAiProvider", "onboardAiProvider"):
        block = _extract_select_block(html, sel_id)
        assert 'value="t3_code"' in block, f"t3_code missing from #{sel_id}"

    # 3. Conditional MCP URL input wired cleanly
    assert 'id="cadMcpUrl"' in html
    assert "cadMcpUrl" in app_js
    assert "mcp_url" in app_js
    assert "cad_settings" in app_js

    # 4. Version-specific Print Rig filter pills & kit metadata
    assert 'id="printKitFilterBar"' in html
    assert "slicer_notes" in app_js

    # 5. Multi-step Extension Pipeline Builder & interactive resume controls
    for eid in ("extPipelinesPanel", "pipeSelect", "pipeRunCard", "pipeResumeBox"):
        assert f'id="{eid}"' in html, f"Missing pipeline control #{eid}"

    # 6. Transport switcher & Connection Diagnostics buttons
    for tr in ("wifi", "usb", "mdns"):
        assert f'data-transport="{tr}"' in html, f'Missing transport switcher button data-transport="{tr}"'
    assert 'id="btnOnboardDiagnostics"' in html
    assert 'id="btnConnDiagnostics"' in html
    assert 'id="btnSidebarConnHelp"' in html
    assert "userPickedTransport" in app_js
    assert "/api/network/diagnostics" in app_js

    # 7. Reconstruction cancel & balanced retry recovery controls
    for eid in ("btnCancelRecon", "reconRecoveryBox", "btnRetryBalancedRecon"):
        assert f'id="{eid}"' in html, f"Missing reconstruction control #{eid}"

    # 8. renderJob(job) parses job.elapsed_s and numeric job.started_at
    render_job_src = _extract_js_function(app_js, "renderJob")
    assert "elapsed_s" in render_job_src
    assert "started_at" in render_job_src
    assert any(tok in render_job_src for tok in ("typeof", "Number(", "isFinite", "* 1000"))


def _section(html: str, section_id: str) -> str:
    m = re.search(rf'<section id="{section_id}".*?</section>', html, re.DOTALL)
    assert m is not None, f"Missing <section id={section_id}>"
    return m.group(0)


def test_scan_and_cad_tabs_have_separate_3d_viewports() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    vp_js = VIEWPORT3D_JS.read_text(encoding="utf-8")
    scan_tab, cad_tab = _section(html, "viewScan"), _section(html, "viewCadAgent")

    scan_ids = ("viewportPanel", "viewer3d", "btnToggleGrid", "btnMeasureTool", "uncalibratedRescaleCard", "viewerFitHud")
    cad_ids = (
        "cadViewportPanel", "cadViewer3d", "viewerModelToggle", "btnViewCadModel", "btnViewScanModel",
        "viewportRevisingBadge", "btnCadToggleGrid", "btnCadMeasureTool", "cadViewerEmpty", "cadViewerFitHud",
    )
    for ids, home, other in ((scan_ids, scan_tab, cad_tab), (cad_ids, cad_tab, scan_tab)):
        for elem_id in ids:
            assert f'id="{elem_id}"' in home and f'id="{elem_id}"' not in other, elem_id
            assert html.count(f'id="{elem_id}"') == 1, elem_id
    assert cad_tab.index('class="cad-right-col"') < cad_tab.index('id="cadViewportPanel"') < cad_tab.index('id="cadStageTrack"')
    assert "Calibrated 3D Mesh Viewport (1 Grid = 10 mm)" in scan_tab
    assert "Calibrated 3D CAD Viewport (1 Grid = 10 mm)" in cad_tab

    # One factory, two instances; CAD measurements never reach the scan's rescale card
    assert app_js.count("= createOrbit3DViewport({") == 2
    cad_config = app_js.split("const cadViewport = createOrbit3DViewport({", 1)[1].split("});", 1)[0]
    assert "onCaliperMeasured: null" in cad_config
    assert "new ResizeObserver(" in _extract_js_function(vp_js, "createOrbit3DViewport")

    # The scan viewport never loads CAD; switching projects empties both viewports
    assert "cad_rebuild" not in _extract_js_function(app_js, "scanModel")
    assert "loadSTLIntoCadViewer(" in _extract_js_function(app_js, "syncCadViewportFromSession")
    switched = app_js.split("if (switchedSession) {", 1)[1].split("resetReconMonitor();", 1)[0]
    assert "clearStudioMesh();" in switched and "clearCadMesh();" in switched

    preview = app_js.split("👁 Preview Rebuilt CAD in 3D Viewport", 1)[1].split("quickBox.appendChild(viewBtn)", 1)[0]
    assert 'switchTab("scan")' not in preview
    assert 'switchTab("cad-agent")' in preview and "syncCadViewportFromSession(" in preview


def test_cad_viewport_model_choice() -> None:
    """Runs the functions that pick the CAD model, so polling never swaps or reloads it by accident."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    app_js = APP_JS.read_text(encoding="utf-8")
    consts = [re.search(rf"^    const {name} = .*;$", app_js, re.M) for name in ("acceptedCad", "dimsText")]
    assert all(consts)
    functions = [_extract_js_function(app_js, name) for name in ("cadJobStlUrl", "isCadJobBusy", "currentCadModel")]
    mesh_edit_js = str(INDEX_HTML.parent / "assets" / "mesh_edit_logic.js")
    vp_uri = VIEWPORT3D_JS.as_uri()
    js = "\n".join([
        'import { createRequire } from "module";',
        f'import {{ computeCadModelAlignment }} from {vp_uri!r};',
        'const require = createRequire(import.meta.url);',
        f"const {{ parseRigid4x4, invertRigid4x4, rowMajorToColMajor }} = require({mesh_edit_js!r});",
        "let lastDisplayedCadJob = null;",
        *(c.group(0) for c in consts),
        *functions,
    ])
    js += r"""
const assert = require("assert");
const dims = { x: 1, y: 2, z: 3 };
const pick = (s, job) => { lastDisplayedCadJob = job; return currentCadModel(s); };
const accepted = { id: "s", cad_rebuild: { stl_url: "/accepted.stl", promoted: true, job_id: "j1", revision_count: 2, dimensions_mm: dims } };
const job = { id: "j1", scan_id: "s", status: "completed", promoted: true, revision_count: 2, rebuilt_stl_url: "/job.stl", printability: { extents_mm: dims } };

assert.strictEqual(pick({ id: "s" }, null), null);
assert.deepStrictEqual(pick(accepted, null), {
  url: "/accepted.stl",
  key: "cad:j1:2",
  jobId: "j1",
  rev: 2,
  label: "CAD Rev #2: 1 × 2 × 3 mm",
  scanToCadColMajor: null,
  alignedPair: false,
  keepCamera: false,
  keepAngle: true,
  needsViewAlignmentFetch: true,
});
// The job that produced the accepted CAD is the same model, so showing it loads nothing new
assert.strictEqual(pick(accepted, job).key, "cad:j1:2");
// Its STL is moved away during a revision: keep the accepted one, or nothing if there is none
const busy = { ...job, status: "running", revision_count: 3 };
assert.strictEqual(pick(accepted, busy).key, "cad:j1:2");
assert.strictEqual(pick({ id: "s" }, busy), null);
// A result held by QA is shown for inspection, and says so
const held = pick(accepted, { ...job, promoted: false, status: "failed", revision_count: 3 });
assert.deepStrictEqual([held.url, held.key], ["/job.stl", "cad:j1:3"]);
assert.ok(held.label.endsWith("not the accepted CAD"));
// Unpromoted session fallback without a loaded job is also inspectable and extracts inverted rigid transform
const tf = [[0, -1, 0, 5], [1, 0, 0, -2], [0, 0, 1, 0], [0, 0, 0, 1]];
const unpromoted = { id: "s", cad_rebuild: { stl_url: "/unp.stl", promoted: false, job_id: "j2", revision_count: 0, dimensions_mm: dims, deviation: { cad_to_scan_transform: tf } } };
const pickedUnp = pick(unpromoted, null);
assert.deepStrictEqual([pickedUnp.url, pickedUnp.key], ["/unp.stl", "cad:j2:0"]);
assert.ok(pickedUnp.label.endsWith("not the accepted CAD"));
assert.strictEqual(pickedUnp.scanToCadColMajor.length, 16);
assert.deepStrictEqual(pickedUnp.scanToCadColMajor.slice(12, 16), [2, 5, 0, 1]);
// Another project's job is ignored
assert.strictEqual(pick({ id: "other" }, job), null);
"""
    _run_node_esm(js)


def test_taillight_cad_vs_scan_angle_sync_and_camera_reframe() -> None:
    """Verifies scale-invariant camera reframing, view_alignment precedence, caching, and viewport hooks."""
    app_js = APP_JS.read_text(encoding="utf-8")
    vp_js = VIEWPORT3D_JS.read_text(encoding="utf-8")

    # Static check on createOrbit3DViewport
    vp_src = _extract_js_function(vp_js, "createOrbit3DViewport")
    assert "shownSize" in vp_src
    assert "keepAngle" in vp_src
    assert "reframeCameraSameAngle(" in vp_src or "getReframe(" in vp_src
    assert "reframeCameraSameAngle(" in vp_js
    assert "stlToView = getStlToViewMatrix(" in vp_src or "stlToView = stlToViewMatrix(" in vp_src

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    consts = [re.search(rf"^    const {name} = .*;$", app_js, re.M) for name in ("acceptedCad", "dimsText")]
    assert all(consts)
    fn_names = (
        "cadJobStlUrl",
        "isCadJobBusy",
        "ensureCadViewAlignment",
        "currentCadModel",
    )
    functions = [_extract_js_function(app_js, name) for name in fn_names]
    mesh_edit_js = str(INDEX_HTML.parent / "assets" / "mesh_edit_logic.js")
    vp_uri = VIEWPORT3D_JS.as_uri()
    js = "\n".join([
        'import { createRequire } from "module";',
        f'import {{ cadViewAlignmentCache, cadViewAlignmentInflight, cadViewAlignmentCacheKey, cachedViewAlignmentFor, computeCadModelAlignment }} from {vp_uri!r};',
        'const require = createRequire(import.meta.url);',
        f"const {{ parseRigid4x4, invertRigid4x4, rowMajorToColMajor, reframeCameraSameAngle }} = require({mesh_edit_js!r});",
        "let lastDisplayedCadJob = null;",
        "let currentSession = null;",
        "const syncCalls = [];",
        "const syncCadViewportFromSession = (s) => syncCalls.push(s?.id || null);",
        "const fetchCalls = [];",
        "let fetchImpl = async () => ({ ok: false, status: 404 });",
        "const projectFetch = (url) => { fetchCalls.push(url); return fetchImpl(url); };",
        *(c.group(0) for c in consts),
        *functions,
    ])
    js += r"""
const assert = require("assert");

const near = (a, b, eps = 1e-9, msg = "") => {
  assert.ok(Math.abs(a - b) < eps, `${msg} expected ${a} ≈ ${b} (diff=${Math.abs(a - b)})`);
};
const vecNear = (a, b, eps = 1e-9, msg = "") => {
  assert.strictEqual(a.length, b.length, msg);
  for (let i = 0; i < a.length; i++) near(a[i], b[i], eps, `${msg}[${i}]`);
};
const unitDir = (pos, tgt) => {
  const vx = pos[0] - tgt[0], vy = pos[1] - tgt[1], vz = pos[2] - tgt[2];
  const d = Math.hypot(vx, vy, vz);
  return { dir: [vx / d, vy / d, vz / d], dist: d };
};

// 1. reframeCameraSameAngle across 2x scale jump
const cadSize = [260, 153, 195.5];
const scanSize = [522, 401, 311];
const initTarget = [0, cadSize[2] * 0.45, 0];
const initPos = [310, 240, 280];
const initView = unitDir(initPos, initTarget);

const toScan = reframeCameraSameAngle(initPos, initTarget, cadSize, scanSize);
const scanView = unitDir(toScan.position, toScan.target);
vecNear(scanView.dir, initView.dir, 1e-9, "unit viewing vector preserved");
vecNear(toScan.target, [0, 311 * 0.45, 0], 1e-9, "scan target");
near(scanView.dist / initView.dist, 522 / 260, 1e-9, "distance ratio");

// Round-trip back to CAD recovers original position and target
const backToCad = reframeCameraSameAngle(toScan.position, toScan.target, scanSize, cadSize);
vecNear(backToCad.target, initTarget, 1e-9, "round-trip target");
vecNear(backToCad.position, initPos, 1e-9, "round-trip position");

// Degenerate zero-distance input returns finite isometric fallback
const degen = reframeCameraSameAngle([10, 20, 30], [10, 20, 30], cadSize, scanSize);
assert.ok(degen.position.every(Number.isFinite), "fallback position finite");
assert.ok(degen.target.every(Number.isFinite), "fallback target finite");
vecNear(degen.position, [522 * 1.45, 522 * 1.15, 522 * 1.45], 1e-9, "fallback isometric position");
vecNear(degen.target, [0, 311 * 0.45, 0], 1e-9, "fallback target");

// 2. currentCadModel view_alignment & legacy fallback semantics
const dims = { x: 260, y: 153, z: 195.5 };
const rot90Z = [[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]];
const rigidTf = [[0, -1, 0, 5], [1, 0, 0, -2], [0, 0, 1, 3], [0, 0, 0, 1]];
const crookedLegacy = [[0, 1, 0, 12], [-1, 0, 0, -7], [0, 0, 1, 4], [0, 0, 0, 1]];

// 2a. view_alignment with same_scale: false and 90° Z rotation
const vaRotSession = {
  id: "s-va-rot",
  cad_rebuild: {
    stl_url: "/cad.stl",
    promoted: true,
    job_id: "j-rot",
    revision_count: 1,
    dimensions_mm: dims,
    deviation: {
      view_alignment: { same_scale: false, scan_to_cad_rotation: rot90Z },
    },
  },
};
const mRot = currentCadModel(vaRotSession);
assert.deepStrictEqual(mRot.scanToCadColMajor, rowMajorToColMajor(rot90Z));
assert.strictEqual(mRot.alignedPair, false);
assert.strictEqual(mRot.keepCamera, false);
assert.strictEqual(mRot.keepAngle, true);
assert.strictEqual(mRot.needsViewAlignmentFetch, false);

// 2b. view_alignment with same_scale: true and rigid scan_to_cad_rigid
const vaRigidSession = {
  id: "s-va-rigid",
  cad_rebuild: {
    stl_url: "/cad.stl",
    promoted: true,
    job_id: "j-rigid",
    revision_count: 2,
    dimensions_mm: dims,
    deviation: {
      view_alignment: { same_scale: true, scan_to_cad_rigid: rigidTf },
    },
  },
};
const mRigid = currentCadModel(vaRigidSession);
assert.deepStrictEqual(mRigid.scanToCadColMajor, rowMajorToColMajor(rigidTf));
assert.strictEqual(mRigid.alignedPair, true);
assert.strictEqual(mRigid.keepCamera, true);
assert.strictEqual(mRigid.keepAngle, false);
assert.strictEqual(mRigid.needsViewAlignmentFetch, false);

// 2c. Legacy deviation.grade === "FAIL" with crooked cad_to_scan_transform (no view_alignment)
const legacyFail = {
  id: "s-fail",
  cad_rebuild: {
    stl_url: "/cad.stl",
    promoted: true,
    job_id: "j-fail",
    revision_count: 1,
    dimensions_mm: dims,
    deviation: { grade: "FAIL", cad_to_scan_transform: crookedLegacy },
  },
};
const mFail = currentCadModel(legacyFail);
assert.strictEqual(mFail.scanToCadColMajor, null);
assert.strictEqual(mFail.alignedPair, false);
assert.strictEqual(mFail.keepCamera, false);
assert.strictEqual(mFail.keepAngle, true);
assert.strictEqual(mFail.needsViewAlignmentFetch, true);

// 2d. Legacy deviation.grade === "PASS" with cad_to_scan_transform (no view_alignment)
const legacyPass = {
  id: "s-pass",
  cad_rebuild: {
    stl_url: "/cad.stl",
    promoted: true,
    job_id: "j-pass",
    revision_count: 1,
    dimensions_mm: dims,
    deviation: { grade: "PASS", cad_to_scan_transform: rigidTf },
  },
};
const mPass = currentCadModel(legacyPass);
assert.deepStrictEqual(mPass.scanToCadColMajor, rowMajorToColMajor(invertRigid4x4(rigidTf)));
assert.strictEqual(mPass.alignedPair, true);
assert.strictEqual(mPass.keepCamera, true);
assert.strictEqual(mPass.keepAngle, false);

// 3. ensureCadViewAlignment fetch, dedupe, cache, sync trigger, and 404 silence
(async () => {
  const sCache = {
    id: "s-cache",
    cad_rebuild: {
      stl_url: "/cad.stl",
      promoted: true,
      job_id: "j-cache",
      revision_count: 3,
      dimensions_mm: dims,
    },
  };
  currentSession = sCache;
  const cadObj = currentCadModel(sCache);
  assert.strictEqual(cadObj.needsViewAlignmentFetch, true);

  let resolveFetch;
  fetchImpl = () => new Promise((resolve) => { resolveFetch = resolve; });
  ensureCadViewAlignment(sCache, cadObj, "scan:raw");
  ensureCadViewAlignment(sCache, cadObj, "scan:raw");
  assert.strictEqual(fetchCalls.length, 1, "concurrent calls deduped");
  assert.strictEqual(
    fetchCalls[0],
    "/api/sessions/s-cache/cad-view-alignment?cad_job_id=j-cache"
  );

  resolveFetch({
    ok: true,
    json: async () => ({
      available: true,
      view_alignment: { same_scale: false, scan_to_cad_rotation: rot90Z },
    }),
  });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.deepStrictEqual(syncCalls, ["s-cache"], "syncCadViewportFromSession called on cache fill");
  const afterCache = currentCadModel(sCache);
  assert.deepStrictEqual(afterCache.scanToCadColMajor, rowMajorToColMajor(rot90Z));
  assert.strictEqual(afterCache.alignedPair, false);
  assert.strictEqual(afterCache.keepCamera, false);
  assert.strictEqual(afterCache.keepAngle, true);
  assert.strictEqual(afterCache.needsViewAlignmentFetch, false);

  // 404 fails silently without throwing
  const s404 = {
    id: "s-404",
    cad_rebuild: {
      stl_url: "/cad.stl",
      promoted: true,
      job_id: "j-404",
      revision_count: 1,
      dimensions_mm: dims,
    },
  };
  currentSession = s404;
  fetchImpl = async () => ({ ok: false, status: 404 });
  ensureCadViewAlignment(s404, currentCadModel(s404), "scan:404");
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(cachedViewAlignmentFor("s-404", "cad:j-404:1", "scan:404"), null);
  assert.deepStrictEqual(syncCalls, ["s-cache"], "no sync on 404");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_node_esm(js)


def test_open_in_bambu_studio_from_a_remote_browser() -> None:
    """Static checks, then the link builder and the launch fallbacks in node."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    modal = html.split('id="printScannerModal"', 1)[1].split('id="cadAnnotateModal"', 1)[0]
    assert 'id="printModalRemoteHint"' in modal and 'id="printModalRemoteFallback"' in modal
    assert "bambustudioopen://" in app_js and "bambustudio://open?file=" in app_js
    render = _extract_js_function(app_js, "renderPrintKits")
    assert '"Open in Bambu Studio"' in render
    assert "if (installedSlicer)" not in render, "every plate row needs the button, also without a slicer on the server"
    assert 'launch_mode: slicerClientIsLocal ? "auto" : "deep_link"' in _extract_js_function(app_js, "openInSlicer")

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    names = ("slicerChoices", "buildBambuStudioDeepLink", "launchSlicerResponse")
    js = "\n".join(_extract_js_function(app_js, name) for name in names)
    js += r"""
const assert = require("assert");
const ORIGIN = "https://studio.local:8443";
globalThis.window = { location: { origin: ORIGIN } };
const signed = "/api/printers/kits/compact_manual_zero_hw/plate/1.3mf?printer_id=bambu_h2d_h2c&dl_exp=1800000000&dl_sig=abc123";

// Bambu Studio downloads what comes before "&name=", so that part must be the signed URL, unchanged
const mac = buildBambuStudioDeepLink(signed, "plate_1.3mf", "MacIntel");
assert.ok(mac.startsWith("bambustudioopen://"));
const payload = decodeURIComponent(mac.slice("bambustudioopen://".length));
assert.deepStrictEqual(payload.split("&name="), [ORIGIN + signed, "plate_1.3mf"]);
assert.ok(payload.indexOf("?") < payload.indexOf("&name="));

const win = buildBambuStudioDeepLink(signed, "plate_1.3mf", "Win32");
assert.ok(win.startsWith("bambustudio://open?file="));
assert.strictEqual(decodeURIComponent(win.slice("bambustudio://open?file=".length)), payload);
assert.strictEqual(
  decodeURIComponent(buildBambuStudioDeepLink("/a.3mf", "a.3mf", "MacIntel").slice("bambustudioopen://".length)),
  `${ORIGIN}/a.3mf?dl=1&name=a.3mf`
);

for (const url of ["https://evil.example/a.3mf", "//evil.example/a.3mf", "/\\evil.example/a.3mf", "a.3mf", "", null]) {
  assert.throws(() => buildBambuStudioDeepLink(url, "a.3mf", "MacIntel"), Error, String(url));
}
for (const name of ["a.stl", "../a.3mf", "a b.3mf", "a.3mf&name=b.3mf", "", undefined]) {
  assert.throws(() => buildBambuStudioDeepLink("/a.3mf", name, "MacIntel"), Error, String(name));
}

// A server's own slicers are offered only to a browser on that server
const deep = [{ id: "bambu_studio", name: "Bambu Studio" }];
const host = [{ id: "orca_slicer", name: "OrcaSlicer", installed: true }, { id: "prusa_slicer", name: "PrusaSlicer", installed: false }];
const values = (c) => c.options.map(o => o.value);
assert.deepStrictEqual(values(slicerChoices(true, host, deep)), ["auto", "orca_slicer", "prusa_slicer"]);
assert.strictEqual(slicerChoices(true, host, deep).badge.text, "OrcaSlicer Ready ✓");
for (const c of [slicerChoices(false, host, deep), slicerChoices(true, [host[1]], deep)]) {
  assert.deepStrictEqual(values(c), ["bambu_studio", "download"]);
  assert.ok(!JSON.stringify(c).includes("not found"));
}

// What happens after the server answered
let clicks = [], toasts = [], lastDeepLinkDownload = null;
const clickHiddenLink = (href) => clicks.push(href), triggerDownload = (href) => clicks.push("download " + href);
const syncRemoteSlicerHint = () => {}, showToast = (title) => toasts.push(title);
console.warn = () => {};
Object.defineProperty(globalThis, "navigator", { value: { platform: "MacIntel" }, configurable: true });
const run = (data) => { clicks = []; toasts = []; launchSlicerResponse(data, "/fallback.3mf"); return [clicks[0], toasts[0]]; };

const link = { launch_mode: "deep_link", signed_download_url: signed, download_url: "/plain.3mf", filename: "plate_1.3mf" };
assert.deepStrictEqual(run(link), [mac, "Opening in Bambu Studio…"]);
assert.deepStrictEqual(lastDeepLinkDownload, { url: "/plain.3mf", filename: "plate_1.3mf" });
assert.deepStrictEqual(run({ ...link, signed_download_url: "//evil.example/a.3mf" }), ["download /plain.3mf", "Downloaded plate_1.3mf"]);
assert.deepStrictEqual(run({ launch_mode: "local", launched: true, slicer: "OrcaSlicer" }), [undefined, "Opened in OrcaSlicer"]);
assert.deepStrictEqual(run({}), ["download /fallback.3mf", "Downloaded plate.3mf"]);
"""
    res = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr


def test_mobile_phone_html_integrity_transport_pill_and_responsive_layout() -> None:
    html = PHONE_HTML.read_text(encoding="utf-8")

    # 1. Zero undefined CSS custom properties
    undefined = _find_undefined_css_vars(html)
    assert not undefined, f"Undefined CSS var(--...) in frontend/phone.html: {sorted(undefined)}"

    # 2. Transport pills & detection for USB-C Direct (172.20.10. + 169.254.) + .local
    assert 'id="transportPill"' in html
    assert 'id="gateTransportPill"' in html
    assert r"172\.20\.10\." in html or "172.20.10." in html
    assert r"169\.254\." in html or "169.254." in html

    # 2b. Upload queue, ring coach pill, and reconstruction event controls
    assert 'id="uploadQueuePill"' in html
    assert 'id="ringCoachPill"' in html
    assert "waitForPendingUploads" in html
    assert "UPLOAD_CONCURRENCY" in html
    assert "handleReconstructionEvent" in html

    # 3. Responsive .rig-bar wrapping & #startGate / .start-gate safe top-scroll alignment
    rig_bar_match = re.search(r"\.rig-bar\s*\{([^}]*)\}", html, re.DOTALL)
    assert rig_bar_match is not None
    assert "flex-wrap" in html
    start_gate_match = re.search(r"(?:#startGate|\.start-gate)\s*\{([^}]*)\}", html, re.DOTALL)
    assert start_gate_match is not None
    assert (
        "justify-content: flex-start" in start_gate_match.group(1)
        or "justify-content:flex-start" in start_gate_match.group(1)
    )


def test_ui_api_parity_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/phone").status_code == 200

        r_sys = client.get("/api/system")
        assert r_sys.status_code == 200
        sys_data = r_sys.json()
        for key in (
            "usb_ip",
            "usb_phone_url",
            "usb_device_connected",
            "all_local_ips",
            "interfaces",
            "transports",
            "bench_phone_url",
            "mdns_url",
        ):
            assert key in sys_data

        r_diag = client.get("/api/network/diagnostics")
        assert r_diag.status_code == 200
        diag_data = r_diag.json()
        for key in ("listener_probes", "cert_sans", "usbmuxd_available", "recommendations", "lan_ip", "usb_ip"):
            assert key in diag_data

        r_cad = client.get("/api/cad-agent/status")
        assert r_cad.status_code == 200
        cad_data = r_cad.json()
        assert any(p.get("id") == "t3_code" for p in cad_data["providers"])
        assert "cad_adapters" in cad_data and "config" in cad_data

        r_kits = client.get("/api/printers/kits")
        assert r_kits.status_code == 200
        kits = r_kits.json()["kits"]
        assert len(kits) >= 1
        assert "summary" in kits[0] and "slicer_notes" in kits[0]

        r_pipes = client.get("/api/pipelines")
        assert r_pipes.status_code == 200
        pipes_data = r_pipes.json()
        assert "pipelines" in pipes_data and "runs" in pipes_data


def test_ui_ux_audit_fixes_regression() -> None:
    """Guard against regressions across mobile /phone, WCAG AA, grid overflow, CAD stages, and Extensions UX."""
    idx_html = INDEX_HTML.read_text(encoding="utf-8")
    ph_html = PHONE_HTML.read_text(encoding="utf-8")

    # 1. Mobile /phone pinch-zoom enabled (WCAG 1.4.4), controls hidden on gate/done, scrollable done overlay, Escape on rigSheet
    assert "user-scalable=no" not in ph_html
    assert ".app.gate-open .controls" in ph_html
    assert "overflow-y: auto" in ph_html
    assert 'id="syncPill"' in ph_html and '<button type="button" id="syncPill"' in ph_html
    assert 'aria-modal="true"' in ph_html
    assert "e.key === \"Escape\"" in ph_html or "e.key === 'Escape'" in ph_html

    # 2. Desktop semantic headings, WCAG focus-visible & dark AA primary gradient, minmax(0, 1fr) grid fix
    assert "<h1 " in idx_html
    assert ":focus-visible" in idx_html
    assert "minmax(0, 1fr) minmax(0, 1fr)" in idx_html
    assert "#0369a1" in idx_html and "#0369a1" in ph_html
    assert 'role="tabpanel"' in idx_html
    assert 'aria-modal="true"' in idx_html

    # 3. Extensions offline launcher references extensions/run_all.py (not dead port 8500)
    assert "extensions/run_all.py" in idx_html
    assert "ORBITSCAN_EXTENSION_URLS=http://127.0.0.1:8500" not in idx_html
    assert "btnCopyRunAllExt" in idx_html

    # 4. CAD stage track does not mark all 5 stages done on Analyze Mesh ("features", "done")
    stage_fn = _extract_js_function_from_modules("renderCadStageTrack")
    assert "isPartialDone" in stage_fn

    # 5. Toast stack capped to avoid covering right-side forms
    toast_fn = _extract_js_function_from_modules("showToast")
    assert "stack.children.length >= 3" in toast_fn or "(stack.children || []).length >= 3" in toast_fn


def _run_node(js: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    res = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr


def test_scan_page_has_one_set_of_tabs() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    for gone in ("workflow-bar", "wfStepSetup", "wfStepScan", "wfStepCad"):
        assert gone not in html
    for kept in ('id="tabBtnScan"', 'id="tabBtnCadAgent"', 'id="scanNextStepBar"'):
        assert html.count(kept) == 1


def test_dialogs_stack_and_escape_closes_only_the_top_one() -> None:
    """Runs the shared dialog helpers in node with a small fake DOM."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    dom_js = DOM_JS.read_text(encoding="utf-8")
    all_js = _all_js_text()
    names = ("anyModalOpen", "openModal", "closeModal", "focusableIn", "handleModalKeydown")
    js = r"""
const assert = require("assert");
const els = [];
const el = (name, items = []) => {
  const classes = new Set();
  const e = {
    name, items, style: {}, tabIndex: 0, isConnected: true,
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) },
    shown: () => classes.has("show"),
    contains: (x) => x === e || items.includes(x),
    querySelectorAll: () => items,
    checkVisibility: () => true,
    focus: () => { document.activeElement = e; },
  };
  els.push(e);
  return e;
};
const document = {
  activeElement: null,
  querySelector: (sel) => { assert.strictEqual(sel, ".modal-backdrop.show"); return els.find((e) => e.shown()) || null; },
};
const modalStack = [];
""" + "\n".join(_extract_js_function(dom_js, name) for name in names) + r"""
const key = (name, shiftKey = false) => {
  const e = { key: name, shiftKey, prevented: false, preventDefault() { this.prevented = true; } };
  handleModalKeydown(e);
  return e.prevented;
};
const guideButton = el("Setup Guide"), diagnose = el("diagnose"), next = el("next"), close = el("close");
const setup = el("setup", [diagnose, next]), connections = el("connections", [close]);
guideButton.focus();
assert.strictEqual(anyModalOpen(), false);
openModal(setup, () => closeModal(setup));
assert.strictEqual(document.activeElement, setup);

// Tab goes round inside the dialog in both directions
key("Tab"); assert.strictEqual(document.activeElement, diagnose);
assert.strictEqual(key("Tab"), false); // the browser moves it itself between two controls
next.focus(); key("Tab"); assert.strictEqual(document.activeElement, diagnose);
key("Tab", true); assert.strictEqual(document.activeElement, next);

// A dialog opened from a dialog goes on top, and Escape closes only that one
diagnose.focus();
openModal(connections, () => closeModal(connections));
assert(Number(connections.style.zIndex) > Number(setup.style.zIndex));
key("Escape");
assert.deepStrictEqual([connections.shown(), setup.shown(), document.activeElement.name], [false, true, "diagnose"]);
key("Escape");
assert.deepStrictEqual([anyModalOpen(), document.activeElement.name], [false, "Setup Guide"]);
"""
    _run_node(js)

    # Every dialog goes through the helpers, so none can be left out of the stack
    assert not re.search(r"""[mM]odal\w*\.classList\.(?:add|remove|toggle)\("show\"""", all_js.replace(
        _extract_js_function(dom_js, "openModal", strip_export=False), "").replace(
        _extract_js_function(dom_js, "closeModal", strip_export=False), ""))
    for modal_id in ("cadAnnotateModal", "extStoreModal"):
        tag = re.search(rf'<div\b[^>]*\bid="{modal_id}"[^>]*>', html)
        assert tag and "modal-backdrop" in tag.group(0), modal_id
    assert "openModal(modal, requestCloseCadAnnotate)" in all_js
    assert "openModal(extStoreModal, closeExtStoreModal)" in all_js


def test_extension_reply_draft_survives_a_refresh() -> None:
    app_js = APP_JS.read_text(encoding="utf-8")
    js = r"""
const assert = require("assert");
let input = null;
const detail = { set innerHTML(html) { input = html.includes("extReplyInput") ? makeInput() : null; } };
const makeInput = () => ({
  value: "", style: {}, on: {}, selectionStart: 0, selectionEnd: 0, selectionDirection: "none",
  addEventListener(type, fn) { this.on[type] = fn; },
  focus() { document.activeElement = this; },
  setSelectionRange(a, b, d) { Object.assign(this, { selectionStart: a, selectionEnd: b, selectionDirection: d }); },
});
const document = { activeElement: null, getElementById: (id) => (id === "extJobDetail" ? detail : input) };
const extReplyDrafts = new Map();
let extDetailShown = { jobId: null, html: "" };
""" + "\n".join(_extract_js_function(app_js, name) for name in ("setExtJobDetail", "clearExtReplyDraft")) + r"""
const page = (n) => `progress ${n} <textarea id="extReplyInput"></textarea>`;
setExtJobDetail(page(1), "a");
const first = input;
first.focus(); first.value = "make it taller"; first.on.input(); first.setSelectionRange(5, 7, "forward");
assert.strictEqual(setExtJobDetail(page(1), "a"), false); // nothing new, so nothing is replaced
assert.strictEqual(input, first);
setExtJobDetail(page(2), "a");
assert.notStrictEqual(input, first);
assert.strictEqual(document.activeElement, input);
assert.deepStrictEqual([input.value, input.selectionStart, input.selectionEnd], ["make it taller", 5, 7]);
setExtJobDetail(page(1), "b");
assert.strictEqual(input.value, ""); // another job has its own draft
setExtJobDetail(page(2), "a");
assert.strictEqual(input.value, "make it taller");
clearExtReplyDraft("a");
setExtJobDetail(page(3), "a");
assert.strictEqual(input.value, "");
"""
    _run_node(js)


def test_cad_annotation_dialog_keeps_send_visible_and_reads_taps_as_pins() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    assert re.search(r"\.cad-annotate-body \{[^}]*overflow-y: auto", html)
    assert '<label for="cadAnnotateNotes"' in html
    pin_ink = re.search(r"^    const CAD_PIN_INK = .*;$", app_js, re.M)
    scale_fn = re.search(r"^    const cadAnnotateScale = .*;$", app_js, re.M)
    assert pin_ink and scale_fn
    extracted = "\n".join([
        pin_ink.group(0),
        scale_fn.group(0),
        *(_extract_js_function(app_js, name) for name in ("isCadAnnotatePin", "drawCadAnnotatePin", "redrawCadAnnotateCanvas")),
    ])
    _run_node(r"""
const assert = require("assert");
const ops = [];
const ctx = {
  clearRect: (...a) => ops.push(["clearRect", ...a]),
  drawImage: (...a) => ops.push(["drawImage", ...a]),
  beginPath: () => ops.push(["beginPath"]),
  arc: (...a) => ops.push(["arc", ...a]),
  fill: () => ops.push(["fill"]),
  stroke: () => ops.push(["stroke"]),
  fillText: (...a) => ops.push(["fillText", ...a]),
  moveTo: (...a) => ops.push(["moveTo", ...a]),
  lineTo: (...a) => ops.push(["lineTo", ...a]),
};
const canvas = { width: 1200, height: 900, getContext: () => ctx };
const document = { getElementById: (id) => (id === "cadAnnotateCanvas" ? canvas : null) };
const cadAnnState = { baseImg: null, strokes: [] };
""" + extracted + r"""
const pin = (pts) => isCadAnnotatePin({ width: 10, pts });
assert.strictEqual(pin([[50, 50]]), true);
assert.strictEqual(pin([[50, 50], [54, 53]]), true); // a tap that slipped a little
assert.strictEqual(pin([[50, 50], [90, 50]]), false);

// Single-point tap renders a numbered circular pin (never an invisible 0-length polyline)
cadAnnState.strokes = [{ color: "#ef4444", width: 10, pts: [[120, 240]] }];
redrawCadAnnotateCanvas();
assert.ok(ops.some((o) => o[0] === "arc" && o[1] === 120 && o[2] === 240));
assert.ok(ops.some((o) => o[0] === "fillText" && o[1] === "1" && o[2] === 120 && o[3] === 240));
assert.ok(!ops.some((o) => o[0] === "moveTo" || o[0] === "lineTo"));

// Multi-point drag renders a polyline stroke
ops.length = 0;
cadAnnState.strokes = [{ color: "#22d3ee", width: 8, pts: [[10, 20], [180, 220]] }];
redrawCadAnnotateCanvas();
assert.ok(ops.some((o) => o[0] === "moveTo" && o[1] === 10 && o[2] === 20));
assert.ok(ops.some((o) => o[0] === "lineTo" && o[1] === 180 && o[2] === 220));
assert.ok(!ops.some((o) => o[0] === "arc"));
""")


def test_open_in_slicer_handles_403_with_download_and_token_toast() -> None:
    """Verifies remote unauthenticated mat slicer launch (HTTP 403) falls back cleanly to download."""
    app_js = APP_JS.read_text(encoding="utf-8")
    default_slicer = re.search(r"^    const defaultSlicerId = .*;$", app_js, re.M)
    assert default_slicer
    extracted = "\n".join([
        _extract_js_function(app_js, "slicerChoices"),
        default_slicer.group(0),
        _extract_js_function(app_js, "openInSlicer"),
        _extract_js_function(app_js, "openMultiColorMatInSlicer"),
    ])
    _run_node(r"""
const assert = require("assert");
const calls = [], downloads = [], toasts = [];
const slicerClientIsLocal = false;
const detectedLocalSlicers = [];
const remoteDeepLinkSlicers = [{ id: "bambu_studio", name: "Bambu Studio" }];
const withButtonBusy = async (_btn, _label, fn) => fn();
const launchSlicerResponse = () => { throw new Error("should not launch on 403"); };
const triggerDownload = (url) => downloads.push(url);
const showToast = (title, body, tone) => toasts.push({ title, body, tone });
globalThis.fetch = async (url, init) => {
  calls.push({ url, init: { ...init, body: JSON.parse(init.body) } });
  return { ok: false, status: 403, json: async () => ({ detail: "Forbidden" }) };
};
""" + extracted + r"""
(async () => {
  await openMultiColorMatInSlicer("standard", 1, {});
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].url, "/api/calibration-mat/open-in-slicer");
  assert.deepStrictEqual(calls[0].init.body, { preset: "standard", plate: 1, slicer: "bambu_studio", launch_mode: "deep_link" });
  assert.deepStrictEqual(downloads, ["/api/calibration-mat/3mf?preset=standard&plate=1"]);
  assert.strictEqual(toasts.length, 1);
  assert.strictEqual(toasts[0].title, "Downloaded the plate instead");
  assert.ok(toasts[0].body.includes("ORBITSCAN_API_TOKEN"));
  assert.strictEqual(toasts[0].tone, "warn");
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_phone_scan_another_part_resets_failed_queue_and_state() -> None:
    """Verifies /phone '+ Scan Another Part' confirms before discarding failed uploads and resets state."""
    html = PHONE_HTML.read_text(encoding="utf-8")
    handler = re.search(
        r'    document\.getElementById\("btnScanNextPart"\)\.addEventListener\("click", \(\) => \{.*?\n    \}\);',
        html,
        re.S,
    )
    assert handler, "missing btnScanNextPart click handler"
    consts = re.findall(r"^    const (?:MAX_INFLIGHT|MAX_PENDING|MAX_FAILED|UPLOAD)_\w+ = \d+;", html, re.M)
    fns = [
        _extract_js_function(html, name)
        for name in ("pendingPhotoCount", "isCaptureSaturated", "updateShutterButton", "updateFinishButton", "updateUploadQueueUI")
    ]
    _run_node(r"""
const assert = require("assert");
const makeEl = () => {
  const classes = new Set();
  return {
    style: {}, value: "", textContent: "", disabled: false, hidden: false,
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), has: (c) => classes.has(c) },
  };
};
const els = {};
const document = { getElementById: (id) => (els[id] ??= makeEl()) };
const doneOverlay = makeEl(), shotPill = makeEl(), benchQuickForm = makeEl();
const btnStart = makeEl(), startGate = makeEl(), btnTrigger = makeEl(), btnFinishBuild = makeEl();
let confirmResult = false, confirmMsgs = [], disconnected = 0, syncedTips = 0, hidBuild = 0;
const window = { confirm: (msg) => { confirmMsgs.push(msg); return confirmResult; } };
const hideBuildProgress = () => { hidBuild += 1; };
const syncPhoneScanModeTips = () => { syncedTips += 1; };
const disconnectWS = () => { disconnected += 1; };
const isAutoReconEnabled = () => true;
const uploadQueue = [], failedUploads = [{ uploadId: "u1", targetSessionId: "part_a" }];
let sessionId = "part_a", shotsTaken = 7, shotSequence = 8, lostPhotosCount = 2;
let inFlightEncodes = 0, activeUploadWorkers = 0, cameraStarted = true, autoScanActive = false, nativeMode = true;
""" + "\n".join(consts + fns + [handler.group(0)]) + r"""
document.getElementById("benchPartName").value = "Bracket A";
document.getElementById("phoneAppRoot").classList.add("native-mode");

// Canceling confirm preserves failed uploads and session state so the user can retry them
confirmResult = false;
els.btnScanNextPart.listeners.click();
assert.strictEqual(confirmMsgs.length, 1);
assert.deepStrictEqual([failedUploads.length, lostPhotosCount, sessionId, shotsTaken, disconnected], [1, 2, "part_a", 7, 0]);

// Confirming clears failed uploads, resets counters/flags, hides retry button, and disconnects WS
confirmResult = true;
els.btnScanNextPart.listeners.click();
assert.deepStrictEqual(
  [failedUploads.length, lostPhotosCount, sessionId, shotsTaken, shotSequence, nativeMode, disconnected, syncedTips, hidBuild],
  [0, 0, "", 0, 0, false, 1, 1, 2],
);
assert.strictEqual(els.benchPartName.value, "");
assert.strictEqual(els.btnRetryFailedUploads.hidden, true);
assert.strictEqual(els.phoneAppRoot.classList.has("native-mode"), false);
assert.strictEqual(els.phoneAppRoot.classList.has("gate-open"), true);
""")


def test_phone_zoom_choices_and_starting_zoom() -> None:
    html = PHONE_HTML.read_text(encoding="utf-8")
    clamp = re.search(r"^    const clampZoom = .*;$", html, re.M)
    assert clamp
    _run_node(clamp.group(0) + "\n" + "\n".join(
        _extract_js_function(html, name) for name in ("zoomChoices", "startingZoom")) + r"""
const assert = require("assert");
const lens = { min: 1, max: 10 };
assert.deepStrictEqual(zoomChoices(lens), [1, 1.5, 2]);
assert.deepStrictEqual(zoomChoices({ min: 1, max: 1.8 }), [1, 1.5, 1.8]);
assert.deepStrictEqual(zoomChoices({ min: 2, max: 8 }), [2]);
for (const none of [undefined, { min: 1, max: 1 }]) assert.deepStrictEqual(zoomChoices(none), []);
const start = (mode) => startingZoom(lens, mode, null);
assert.deepStrictEqual(["standard", "macro", "xl_450", "handheld"].map(start), [1.5, 1.5, 1, 1]);
assert.strictEqual(startingZoom(lens, "xl_450", 2), 2);
assert.strictEqual(startingZoom(lens, "standard", 1), 1);
assert.strictEqual(startingZoom({ min: 1, max: 1.2 }, "macro", null), 1.2);
""")
    # The mode values the test uses are the ones the page offers
    modes = re.findall(r'value="([^"]+)"', _extract_select_block(html, "benchMatPresetSelect"))
    assert sorted(modes) == ["handheld", "macro", "standard", "xl_450"]


def test_phone_text_fields_do_not_make_safari_zoom_in() -> None:
    html = PHONE_HTML.read_text(encoding="utf-8")
    css = html[: html.index("</style>")]
    sizes = {}  # a later rule for the same selector wins, as in the browser
    for selectors, size in re.findall(r"([^{};/]+)\{[^}]*font-size:\s*([\d.]+)px", css):
        sizes.update({s.strip(): float(size) for s in selectors.split(",")})
    fields = {s: px for s, px in sizes.items() if re.search(r"\b(?:input|select|textarea)$", s)}
    assert fields and min(fields.values()) >= 16, fields
    for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", html):
        inline = re.search(r"font-size:\s*([\d.]+)px", tag)
        assert inline is None or float(inline.group(1)) >= 16, tag


def test_scan_photos_are_opt_in_and_sent_with_the_cad_job() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    box = re.search(r'<input[^>]*id="cadIncludeScanPhotos"[^>]*>', html)
    assert box and "checked" not in box.group(0)
    assert "Include Scan Photos (4–16 angles)" in html
    assert re.search(r'<select id="cadScanPhotoCount" aria-label="Max scan photos to send"[^>]*\bdisabled>', html)
    options = re.findall(r"<option ([^>]*)>(\d+)</option>", _extract_select_block(html, "cadScanPhotoCount"))
    assert options == [('value="4"', "4"), ('value="8" selected', "8"), ('value="12"', "12"), ('value="16"', "16")]
    assert html.index('id="cadIncludeScanPhotos"') < html.index('id="cadRequireReview"')
    # Agreed to for one project only
    assert 'getElementById("cadIncludeScanPhotos").checked = false' in _extract_js_function(app_js, "clearProjectScreen")

    block = re.search(r'    function syncScanPhotoCount\(\) \{.*?btnRunCadAgent"\)\.addEventListener\(.*?\n    \}\)\);\n', app_js, re.S)
    assert block
    _run_node_esm(f"""
import {{ createRequire }} from "module";
import {{ getCadContinuationTarget as getCadContinuationTargetCore }} from {CAD_CONTEXT_JS.as_uri()!r};
const require = createRequire(import.meta.url);
""" + r"""
const assert = require("assert");
const els = {}, sent = [];
const document = { getElementById: (id) => (els[id] ??= {
  value: "", checked: false, on: {}, addEventListener(type, fn) { this.on[type] = fn; },
}) };
const withButtonBusy = (_btn, _label, fn) => fn();
const projectFetch = async (url, init) => {
  sent.push([url, JSON.parse(init.body)]);
  return { ok: true, json: async () => ({}) };
};
const handleCadAgentForbidden = () => false, fetchCadAgentStatus = async () => {}, showToast = () => {};
const currentSession = { id: "scan_a" }, selectedCadAdapter = "freecad";
const cadAgentStatus = { code_exec_enabled: false }, cadJobStlUrl = () => null;
""" + block.group(0) + r"""
(async () => {
  const box = els.cadIncludeScanPhotos, count = els.cadScanPhotoCount;
  const run = async () => { await els.btnRunCadAgent.on.click({}); return sent.at(-1); };
  count.value = "8";
  assert.strictEqual(count.disabled, true);
  let [url, body] = await run();
  assert.strictEqual(url, "/api/cad-agent/run");
  assert.deepStrictEqual([body.include_scan_photos, body.scan_photo_count], [false, 8]);

  box.checked = true; box.on.change();
  assert.strictEqual(count.disabled, false);
  count.value = "12";
  [url, body] = await run();
  assert.deepStrictEqual([body.include_scan_photos, body.scan_photo_count], [true, 12]);

  box.checked = false; box.on.change();
  assert.strictEqual(count.disabled, true);
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_studio_shows_and_controls_the_iphone_light_and_zoom() -> None:
    """Runs the Studio side in node: devices_updated in, set_torch and set_zoom out."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    assert "syncRemoteCamera(phone);" in _extract_js_function(app_js, "renderDevices")
    for element in ('id="btnRemoteTorch"', 'id="remoteZoomGroup"'):
        tag = re.search(rf"<[^>]*{element}[^>]*>", html)
        assert tag and tag.group(0).endswith(" hidden>")
    assert ".seg-group[hidden] { display: none; }" in html
    assert "innerHTML" not in _extract_js_function(app_js, "renderRemoteCamera")

    block = re.search(r'    function sendStudioCommand\(.*?btnRemoteTorch"\)\.addEventListener\(.*?\n    \}\);\n', app_js, re.S)
    assert block
    _run_node(r"""
const assert = require("assert");
const makeEl = () => ({
  hidden: true, dataset: {}, attrs: {}, on: {}, children: [], textContent: "",
  setAttribute(name, value) { this.attrs[name] = value; },
  addEventListener(type, fn) { this.on[type] = fn; },
  replaceChildren(...kids) { this.children = kids; },
});
const els = {}, sent = [], toasts = [];
const document = { getElementById: (id) => (els[id] ??= makeEl()), createElement: makeEl };
const WebSocket = { OPEN: 1 };
let studioWs = { readyState: 1, send: (raw) => sent.push(JSON.parse(raw)) };
const showToast = (title) => toasts.push(title);
""" + block.group(0) + r"""
const light = els.btnRemoteTorch, zoom = document.getElementById("remoteZoomGroup");
const pressed = () => zoom.children.filter((b) => b.attrs["aria-pressed"] === "true").map((b) => b.textContent);
const phone = { torch_available: true, torch_enabled: false, zoom_factor: 1.5, zoom_stops: [0.5, 1, 1.5, 2, 3] };

syncRemoteCamera(null);
assert.deepStrictEqual([light.hidden, zoom.hidden], [true, true]);

syncRemoteCamera(phone);
assert.deepStrictEqual([light.hidden, light.textContent, light.attrs["aria-pressed"]], [false, "🔦 Light: Off", "false"]);
assert.strictEqual(zoom.hidden, false);
assert.deepStrictEqual(zoom.children.map((b) => b.textContent), ["0.5×", "1×", "1.5×", "2×", "3×"]);
assert.deepStrictEqual(pressed(), ["1.5×"]);

// A click asks the phone; the button changes when the phone says it did it
light.on.click();
zoom.children[3].on.click();
assert.deepStrictEqual(sent, [{ type: "set_torch", enabled: true }, { type: "set_zoom", zoom: 2 }]);
assert.deepStrictEqual([light.textContent, pressed()], ["🔦 Light: Off", ["1.5×"]]);
const before = zoom.children;
syncRemoteCamera({ ...phone, torch_enabled: true, zoom_factor: 2.1 });
assert.deepStrictEqual([light.textContent, light.attrs["aria-pressed"], pressed()], ["🔦 Light: On", "true", ["2×"]]);
assert.strictEqual(zoom.children, before); // same buttons, so keyboard focus stays
light.on.click();
assert.deepStrictEqual(sent.at(-1), { type: "set_torch", enabled: false });

// No light, no zoom choice
syncRemoteCamera({ ...phone, torch_available: false, zoom_stops: [1] });
assert.deepStrictEqual([light.hidden, zoom.hidden], [true, true]);

// Values from the phone are numbers or they are dropped
syncRemoteCamera({ ...phone, zoom_stops: [2, "<b>3</b>", null, 1, 2, -1] });
assert.deepStrictEqual(zoom.children.map((b) => b.textContent), ["1×", "2×"]);

// Disconnecting hides both and forgets the state
syncRemoteCamera(null);
assert.deepStrictEqual([light.hidden, zoom.hidden, remoteTorchOn, remoteZoomFactor], [true, true, false, null]);

// A phone that reports nothing gets the usual stops and can still be switched off again
syncRemoteCamera({ torch_available: null, torch_enabled: null, zoom_factor: null, zoom_stops: null });
assert.deepStrictEqual([light.hidden, zoom.children.map((b) => b.textContent), pressed()], [false, ["1×", "1.5×", "2×"], []]);
light.on.click(); light.on.click(); zoom.children[1].on.click();
assert.deepStrictEqual(sent.slice(-3).map((m) => m.enabled ?? m.zoom), [true, false, 1.5]);
assert.deepStrictEqual(pressed(), ["1.5×"]);

// While Studio reconnects nothing is sent, and the user is told
const count = sent.length;
for (studioWs of [null, { readyState: 0 }]) { light.on.click(); zoom.children[0].on.click(); }
assert.deepStrictEqual([sent.length, toasts.length, toasts[0]], [count, 4, "Studio is reconnecting"]);
assert.deepStrictEqual(pressed(), ["1.5×"]);
""")


def test_phone_takes_zoom_and_light_from_studio_and_reports_back() -> None:
    html = PHONE_HTML.read_text(encoding="utf-8")
    assert "setZoomFromStudio(msg.zoom);" in _extract_js_function(html, "connectWS")
    consts = re.findall(r"^    const (?:clampZoom|cameraCapabilities) = .*;$", html, re.M)
    assert len(consts) == 2
    names = ("applyTrackSettings", "zoomChoices", "setZoom", "pickZoom", "setZoomFromStudio", "setTorch", "sendDeviceStatus")
    functions = [_extract_js_function(html, name) for name in names]
    _run_node(r"""
const assert = require("assert");
const sent = [], toasts = [], applied = [];
const btn = (zoom) => ({ dataset: { zoom: String(zoom) }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } });
const zoomBar = { children: [1, 1.5, 2].map(btn) }, btnTorch = { classList: { toggle() {} } };
const WebSocket = { OPEN: 1 }, ws = { readyState: 1, send: (raw) => sent.push(JSON.parse(raw)) };
const deviceName = "iPhone Web Scanner", rttMs = 1, clockOffsetMs = 0, resHud = { textContent: "3840×2160" };
const showToast = (title) => toasts.push(title), pendingPhotoCount = () => 0;
let caps = { zoom: { min: 1, max: 5 }, torch: true }, refuse = false, shotsTaken = 0;
const videoTrack = {
  getCapabilities: () => caps,
  applyConstraints: async (c) => { if (refuse) throw new Error("busy"); applied.push(c.advanced[0]); },
};
let stream = {}, trackSettings = {}, torchOn = false, pickedZoom = null;
const tick = () => new Promise((r) => setTimeout(r));
""" + "\n".join(consts + functions) + r"""
const report = () => {
  const { torch_enabled, torch_available, zoom_factor, zoom_stops } = sent.at(-1);
  return [torch_enabled, torch_available, zoom_factor, zoom_stops];
};
(async () => {
  setZoomFromStudio(2); await tick();
  assert.deepStrictEqual([applied.at(-1), pickedZoom], [{ zoom: 2 }, 2]);
  assert.strictEqual(zoomBar.children[2].attrs["aria-pressed"], "true");
  assert.deepStrictEqual(report(), [false, true, 2, [1, 1.5, 2]]);

  setZoomFromStudio(99); await tick();
  assert.deepStrictEqual([applied.at(-1).zoom, report()[2]], [5, 5]);
  const before = applied.length;
  for (const bad of [NaN, Infinity, "2", null, undefined, {}]) setZoomFromStudio(bad);
  await tick();
  assert.strictEqual(applied.length, before);

  // The server rounds to two decimals; the phone still lands on its own zoom level
  caps = { zoom: { min: 1, max: 1.234 }, torch: true };
  setZoomFromStudio(1.23); await tick();
  assert.strictEqual(applied.at(-1).zoom, 1.234);
  caps = { zoom: { min: 1, max: 5 }, torch: true };
  setZoomFromStudio(5); await tick();

  // The light keeps the zoom, and both are reported
  await setTorch(true);
  assert.deepStrictEqual([applied.at(-1), report().slice(0, 3)], [{ zoom: 5, torch: true }, [true, true, 5]]);

  // A refused change is reported as it really is
  refuse = true;
  setZoomFromStudio(1); await tick();
  await setTorch(false);
  assert.deepStrictEqual([report().slice(0, 3), toasts], [[true, true, 5], ["Zoom did not change", "Torch toggle failed"]]);
  refuse = false;

  shotsTaken = 3;
  setZoomFromStudio(1.5); await tick();
  assert.strictEqual(toasts.at(-1), "Zoom changed during a scan");

  // Without zoom, or without a live picture, Studio is told there is nothing to control
  caps = { torch: false };
  const count = applied.length;
  setZoomFromStudio(2); await tick();
  assert.deepStrictEqual([applied.length, report().slice(1, 2), report()[3]], [count, [false], []]);
  caps = { zoom: { min: 1, max: 5 }, torch: true }; stream = null;
  sendDeviceStatus(true);
  assert.deepStrictEqual([report()[1], report()[3], sent.at(-1).ready], [false, [], false]);
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_cleaned_model_can_be_reverted_to_the_scan() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    links = html.split('id="cadCleanLinks"', 1)[1].split("<!-- 2-Pass Flip", 1)[0]
    assert 'id="btnRevertCadClean"' in links, "the button must hide together with the cleaned model"
    handler = re.search(r'    document\.getElementById\("btnRevertCadClean"\)\.addEventListener\(.*?\n    \}\);\n', app_js, re.S)
    assert handler
    _run_node(r"""
const assert = require("assert");
const els = {}, calls = [], toasts = [], loaded = [], asked = [];
const document = { getElementById: (id) => (els[id] ??= { textContent: "", on: {}, addEventListener(type, fn) { this.on[type] = fn; } }) };
let answer = false, reply = { ok: true };
const window = { confirm: (text) => { asked.push(text); return answer; } };
let currentSession = { id: "scan_a", cad_cleanup: {} };
class ProjectChanged extends Error {}
const withButtonBusy = (_btn, _label, fn) => fn();
const projectFetch = async (url, opts) => {
  calls.push([opts.method, url]);
  if (reply instanceof Error) throw reply;
  return reply;
};
const refreshProject = async () => { calls.push(["refresh"]); currentSession = { id: "scan_a" }; };
const scanModel = (s) => ({ url: `/api/sessions/${s.id}/artifacts/calibrated_part_mm.stl` });
const loadSTLIntoViewer = (url) => loaded.push(url), showToast = (title, text, tone) => toasts.push([title, text, tone]);
const proStatusDefault = "Ready";
""" + handler.group(0) + r"""
const click = () => els.btnRevertCadClean.on.click({});
(async () => {
  await click(); // the user said no
  assert.deepStrictEqual([asked.length, calls.length], [1, 0]);
  assert.ok(asked[0].startsWith("Remove the cleaned version and revert to the original scan?"));

  answer = true;
  for (reply of [{ ok: false, status: 400, json: async () => ({ detail: "Invalid model file" }) }, new Error("offline")]) await click();
  assert.deepStrictEqual(toasts.map((t) => t.slice(1)), [["Invalid model file", "error"], ["offline", "error"]]);
  assert.deepStrictEqual([calls.some((c) => c[0] === "refresh"), loaded.length], [false, 0]);

  calls.length = 0;
  reply = { ok: true };
  await click();
  assert.deepStrictEqual(calls, [["DELETE", "/api/sessions/scan_a/cad-cleanup"], ["refresh"]]);
  assert.strictEqual(toasts.at(-1)[0], "Reverted to original scan");
  assert.deepStrictEqual(loaded, ["/api/sessions/scan_a/artifacts/calibrated_part_mm.stl"]);
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_print_version_picker() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    assert re.search(r'<select id="scanPrintVersion" aria-label="Model version to print" style="display:none;', html)
    assert "renderPrintChoice(s);" in _extract_js_function(app_js, "renderSession")
    # Keep and Undo change which model is the best one without sending the project again
    assert "if (before) refreshPrintChoice();" in _extract_js_function(app_js, "applyMeshEdit")
    accepted = re.search(r"^    const acceptedCad = .*;$", app_js, re.M)
    block = re.search(r"    const artifactUrl = .*?(?=    async function printCurrentModel\()", app_js, re.S)
    assert accepted and block and "innerHTML" not in block.group(0)
    extracted = "\n".join([accepted.group(0), block.group(0), _extract_js_function(app_js, "printCurrentModel")])
    _run_node(r"""
const assert = require("assert");
const makeEl = (id) => ({
  id, value: "", style: { display: "none" }, dataset: {}, children: [], textContent: "", on: {},
  addEventListener(type, fn) { this.on[type] = fn; },
  replaceChildren(...kids) { this.children = kids; },
});
const els = {}, sent = [], downloads = [], toasts = [];
const document = { getElementById: (id) => (els[id] ??= makeEl(id)), createElement: () => makeEl() };
class ProjectChanged extends Error {}
const needsRealSize = () => false, showRescaleCard = () => {};
const triggerDownload = (url) => downloads.push(url), showToast = (title) => toasts.push(title);
let currentSession = null, handoff = null, reply = { ok: true, status: 200, json: async () => ({ launched: true, slicer: "OrcaSlicer" }) };
const projectFetch = async (url, opts) => {
  if (url.endsWith("/handoff")) return { ok: true, json: async () => handoff };
  sent.push([url, JSON.parse(opts.body)]);
  return reply;
};
""" + extracted + r"""
const sel = document.getElementById("scanPrintVersion"), btn = document.getElementById("btnScanBarPrint");
const art = (name) => `/api/sessions/s1/artifacts/${name}`;
const best = (source, name) => ({ best_stl: { source, url: art(name) } });
const show = (s) => { currentSession = { id: "s1", metrology: {}, ...s }; renderPrintChoice(currentSession); };
const options = () => sel.children.map((o) => [o.value, o.textContent]);
const pick = (value) => { sel.value = value; sel.on.change({ target: sel }); };
const print = async (el = btn) => { await printCurrentModel({ currentTarget: el }); return sent.at(-1)[1]; };
const scan = best("metrology", "calibrated_part_mm.stl"), cleaned = best("cad_cleanup", "print_ready_cad_mm.stl");
(async () => {
  // One version: nothing to choose, and the server picks the best as before
  show({ pipeline_handoff: scan });
  assert.deepStrictEqual([sel.style.display, btn.textContent], ["none", "🖨 Print this scan"]);
  assert.deepStrictEqual(await print(), { slicer: "auto" });

  // Two: the best one is preselected, and the one shown is the one sent
  const two = { cad_cleanup: { download_url: art("print_ready_cad_mm.stl") }, pipeline_handoff: cleaned };
  show(two);
  assert.deepStrictEqual([sel.style.display, btn.textContent], ["", "🖨 Print this version"]);
  assert.deepStrictEqual(options(), [["scan", "Original Scan"], ["cleaned", "Cleaned"]]);
  assert.strictEqual((await print()).version, "cleaned");
  pick("scan");
  assert.deepStrictEqual(await print(), { slicer: "auto", version: "scan" });
  assert.strictEqual(sent.at(-1)[0], "/api/sessions/s1/open-in-slicer");

  // The choice survives a refresh, but not another project or the loss of that version
  const kept = sel.children;
  show(two);
  assert.deepStrictEqual([sel.value, sel.children === kept], ["scan", true]);
  show({ ...two, id: "s2" });
  assert.strictEqual(sel.value, "cleaned");
  show(two);
  pick("cleaned");
  show({ pipeline_handoff: scan });
  assert.strictEqual(sel.style.display, "none");
  show({ ...two, dual_pass_stitch: {}, pipeline_handoff: best("dual_pass_stitch", "stitched_full_360_mm.stl") });
  assert.strictEqual(sel.value, "stitched");

  // CAD is offered only once it is accepted
  const cad = { stl_url: art("rebuilt_cad_mm.stl") };
  show({ cad_rebuild: { ...cad, promoted: false }, pipeline_handoff: scan });
  assert.deepStrictEqual([sel.style.display, options()], ["none", [["scan", "Original Scan"]]]);
  show({ cad_rebuild: cad, pipeline_handoff: best("cad_rebuild", "rebuilt_cad_mm.stl") });
  assert.deepStrictEqual([options().at(-1), sel.value], [["cad", "Rebuilt CAD"], "cad"]);

  // A new edit becomes the best version without a full refresh, also when the scan was chosen before a revert
  show(two);
  pick("scan");
  show({ pipeline_handoff: scan });
  handoff = best("mesh_edit", "edited_part_mm.stl");
  await refreshPrintChoice();
  assert.deepStrictEqual([sel.style.display, options().at(-1), sel.value], ["", ["edited", "Edited"], "edited"]);

  // Without a slicer, or from another device, the chosen version is downloaded
  show(two);
  pick("scan");
  for (reply of [{ ok: false, status: 403, json: async () => ({}) }, { ok: true, status: 200, json: async () => ({ launched: false }) }]) await print();
  assert.deepStrictEqual(downloads, Array(2).fill(art("calibrated_part_mm.stl")));

  // The button shown after a failed CAD job has no picker, so it prints the best version
  assert.deepStrictEqual(await print({ id: "btnCadFailedPrint" }), { slicer: "auto" });
  assert.strictEqual(downloads.at(-1), art("print_ready_cad_mm.stl"));
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_modal_scroll_lock_css() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    css = html[: html.index("</style>")]
    assert "body:has(.modal-backdrop.show) { overflow: hidden; }" in css


def test_cad_annotation_pin_only_submission() -> None:
    app_js = APP_JS.read_text(encoding="utf-8")
    handler = re.search(
        r'    document\.getElementById\("btnSubmitCadAnnotation"\)\?\.addEventListener\(.*?\n    \}\)\);\n',
        app_js,
        re.S,
    )
    assert handler, "missing btnSubmitCadAnnotation click handler"
    _run_node(r"""
const assert = require("assert");
const els = {}, sent = [], toasts = [];
const makeEl = () => ({
  value: "", width: 1200, height: 900, textContent: "", style: {}, on: {},
  addEventListener(type, fn) { this.on[type] = fn; },
  toDataURL: () => "data:image/png;base64,abc",
  scrollIntoView: () => {},
});
const document = { getElementById: (id) => (els[id] ??= makeEl()) };
const cadAnnState = { job: { id: "j1" }, baseName: "render.png", strokes: [], lastPrompt: "", saved: false };
const activeCadJobObj = null;
const isCadAnnotatePin = (st) => st.pts && st.pts.length === 1;
const withButtonBusy = (_btn, _label, fn) => fn();
const projectFetch = async (url, init) => {
  sent.push([url, JSON.parse(init.body)]);
  return { ok: true, json: async () => ({ mode: "live_t3", revision: 1, change_prompt: "ok", markup_report: { callout_count: 1 } }) };
};
const handleCadAgentForbidden = () => false;
const renderCadJobDetail = () => {};
const closeCadAnnotateModal = () => {};
const selectCadAgentJob = async () => {};
const showToast = (title, body, tone) => toasts.push({ title, body, tone });
""" + handler.group(0) + r"""
(async () => {
  const notes = document.getElementById("cadAnnotateNotes");
  const submit = () => els.btnSubmitCadAnnotation.on.click({ currentTarget: {} });

  // Pin-only submission sends pin descriptions in instructions
  notes.value = "   ";
  cadAnnState.strokes = [{ color: "#ef4444", width: 10, pts: [[120.4, 240.6]] }];
  await submit();
  assert.strictEqual(sent.at(-1)[1].instructions, "Pin #1 on the picture is the dot at px [120, 241].");

  // Notes + pins joins with blank line
  notes.value = "Widen this hole";
  cadAnnState.strokes = [{ color: "#ef4444", width: 10, pts: [[50, 60]] }];
  await submit();
  assert.strictEqual(sent.at(-1)[1].instructions, "Widen this hole\n\nPin #1 on the picture is the dot at px [50, 60].");

  // Notes-only sends just notes
  notes.value = "Make it thicker";
  cadAnnState.strokes = [];
  await submit();
  assert.strictEqual(sent.at(-1)[1].instructions, "Make it thicker");
  assert.strictEqual(sent.at(-1)[1].annotated_png_base64, "");
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_fetch_print_kits_error_and_stale_response_handling() -> None:
    app_js = APP_JS.read_text(encoding="utf-8")
    fn = _extract_js_function(app_js, "fetchPrintKits")
    _run_node(r"""
const assert = require("assert");
const els = {
  printKitsList: { textContent: "Loading print-ready kits…" },
  printModalKitsList: { textContent: "Loading print-ready kits…" },
  printKitsPrinterBadge: { textContent: "" },
};
const document = { getElementById: (id) => els[id] || null };
let _printKitsReqSeq = 0, lastPrintKitsResponse = null, lastPrintKitsQuery = "", rendered = 0;
const printKitQuery = () => "printer_id=test";
const renderAllPrintKits = () => {
  rendered += 1;
  els.printKitsList.textContent = "rendered";
  els.printModalKitsList.textContent = "rendered";
};
let fetchImpl;
globalThis.fetch = (url) => fetchImpl(url);
""" + fn + r"""
(async () => {
  // Non-OK response shows error message instead of sticking on loading placeholder
  fetchImpl = async () => ({ ok: false, status: 500 });
  await fetchPrintKits();
  assert.strictEqual(els.printKitsList.textContent, "Could not load print kits.");
  assert.strictEqual(els.printModalKitsList.textContent, "Could not load print kits.");
  assert.strictEqual(rendered, 0);

  // Stale failed (non-OK) request must not overwrite a newer successful response
  let resolveStale;
  const stalePromise = new Promise((res) => { resolveStale = res; });
  let call = 0;
  fetchImpl = () => {
    call += 1;
    if (call === 1) return stalePromise;
    return Promise.resolve({
      ok: true,
      json: async () => ({ printer: { build_volume_mm: [256, 256, 256] }, kits: [] }),
    });
  };
  const p1 = fetchPrintKits();
  const p2 = fetchPrintKits();
  await p2;
  assert.strictEqual(rendered, 1);
  assert.strictEqual(els.printKitsPrinterBadge.textContent, "256×256 mm");
  assert.strictEqual(els.printKitsList.textContent, "rendered");
  resolveStale({ ok: false, status: 500 });
  await p1;
  assert.strictEqual(els.printKitsList.textContent, "rendered");
  assert.strictEqual(els.printModalKitsList.textContent, "rendered");
  assert.notStrictEqual(lastPrintKitsResponse, null);
  assert.strictEqual(rendered, 1);
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_phone_landscape_media_rules_after_base_and_side_by_side() -> None:
    html = PHONE_HTML.read_text(encoding="utf-8")
    css = html[: html.index("</style>")]

    base_conn = re.search(r"^\s*\.conn-banner\s*\{", css, re.M)
    base_autoscan = re.search(r"^\s*\.autoscan-hud\s*\{", css, re.M)
    mq_460 = re.search(r"@media\s*\(max-height:\s*460px\)\s*\{", css)
    mq_side = re.search(r"@media\s*\(max-height:\s*460px\)\s*and\s*\(min-width:\s*520px\)\s*\{", css)

    assert base_conn and base_autoscan and mq_460 and mq_side
    assert mq_460.start() > base_conn.start(), "max-height: 460px must follow base .conn-banner"
    assert mq_460.start() > base_autoscan.start(), "max-height: 460px must follow base .autoscan-hud"
    assert mq_side.start() > mq_460.start()

    side_block = css[mq_side.start() : css.find("\n    }", mq_side.start())]
    assert ".viewport:has(.conn-banner.show):has(.toast.show, .autoscan-hud.show) .hud-overlay" in side_block
    assert "right: calc(50% + 4px);" in side_block
    assert ".viewport:has(.conn-banner.show):has(.toast.show, .autoscan-hud.show) .hud-bottom" in side_block
    assert "left: calc(50% + 4px);" in side_block


def test_cad_context_ui_markup_and_xss_safety() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")

    # 1. #cadGoalGroup appears AFTER #cadPartName/#cadMaterial and BEFORE #cadMeasurementMm
    idx_part_name = html.index('id="cadPartName"')
    idx_material = html.index('id="cadMaterial"')
    idx_goal_group = html.index('id="cadGoalGroup"')
    idx_meas_mm = html.index('id="cadMeasurementMm"')
    assert max(idx_part_name, idx_material) < idx_goal_group < idx_meas_mm

    goal_tag = re.search(r'<div[^>]*\bid="cadGoalGroup"[^>]*>', html)
    assert goal_tag and 'role="radiogroup"' in goal_tag.group(0)
    goal_block = html[idx_goal_group : html.index('id="cadMeasurementMm"')]
    radios = re.findall(r'<button[^>]*role="radio"[^>]*>', goal_block)
    assert len(radios) == 3
    for goal in ("exact_replica", "functional_replacement", "fit_dummy"):
        assert any(f'data-goal="{goal}"' in r for r in radios), f"Missing radio {goal}"
    exact_radio = next(r for r in radios if 'data-goal="exact_replica"' in r)
    assert 'aria-checked="true"' in exact_radio
    assert 'id="cadGoalHint"' in goal_block

    # 2. <details id="cadContextDrawer" class="drawer subtle"> appears AFTER #cadNotes and BEFORE #btnAttachRefPhotos
    idx_notes = html.index('id="cadNotes"')
    drawer_match = re.search(r'<details id="cadContextDrawer" class="drawer subtle"[^>]*>', html)
    assert drawer_match is not None
    idx_drawer = drawer_match.start()
    idx_attach_photos = html.index('id="btnAttachRefPhotos"')
    assert idx_notes < idx_drawer < idx_attach_photos
    assert not re.search(r"\bopen\b", drawer_match.group(0)), "cadContextDrawer must be collapsed by default"

    drawer_block = html[idx_drawer : html.index("</details>", idx_drawer)]
    assert "Help the AI Nail Small Details (Optional)" in drawer_block
    badge_tag = re.search(r'<span[^>]*\bid="cadContextBadge"[^>]*>', drawer_block)
    assert badge_tag and re.search(r"\bhidden\b", badge_tag.group(0))
    purpose_tag = re.search(r'<input[^>]*\bid="cadPurpose"[^>]*>', drawer_block)
    assert purpose_tag and 'maxlength="400"' in purpose_tag.group(0)

    expected_flags = (
        "keep_vents_louvers",
        "keep_buttons_recesses",
        "ignore_movable_clips_hooks",
        "ignore_logos_text",
        "flat_base_for_printing",
        "symmetric_lr",
    )
    flag_chips = re.findall(r'<button[^>]*class="[^"]*cad-flag-chip[^"]*"[^>]*>', drawer_block)
    assert len(flag_chips) == 6
    for flag in expected_flags:
        assert any(f'data-flag="{flag}"' in c for c in flag_chips), f"Missing flag chip {flag}"

    for eid in ("btnAddCadMeasurement", "cadMeasurementsList", "cadMeasurementsError", "btnResetCadContext"):
        assert f'id="{eid}"' in drawer_block, f"Missing #{eid} in cadContextDrawer"

    # 3. #cadPerFaceBox appears AFTER #cadAnalysisSummary and BEFORE #cadComparisonBox
    idx_analysis = html.index('id="cadAnalysisSummary"')
    idx_per_face = html.index('id="cadPerFaceBox"')
    idx_comparison = html.index('id="cadComparisonBox"')
    assert idx_analysis < idx_per_face < idx_comparison
    per_face_block = html[idx_per_face:idx_comparison]
    for eid in ("cadPerFaceGrid", "cadPerFaceCaption", "btnRefineMissedAreas"):
        assert f'id="{eid}"' in per_face_block, f"Missing #{eid} in cadPerFaceBox"

    # 4. Zero .innerHTML usage inside new JS functions
    new_fns = (
        "setCadRebuildGoal",
        "syncCadFlagChip",
        "addCadMeasurementRow",
        "collectCadContext",
        "resetCadContextForm",
        "hydrateCadContextFromSession",
        "renderCadPerFaceAccuracy",
        "triggerRefineMissedFaces",
    )
    for fn_name in new_fns:
        src = _extract_js_function_from_modules(fn_name)
        assert ".innerHTML" not in src, f"Unexpected .innerHTML in {fn_name}()"


def test_cad_context_behavior_validation_hydration_and_submit() -> None:
    app_js = APP_JS.read_text(encoding="utf-8")
    assert "resetCadContextForm(" in _extract_js_function(app_js, "clearProjectScreen")

    block = re.search(
        r"    let cadContextGoal = .*?document\.getElementById\(\"btnRunCadAgent\"\)\.addEventListener\(.*?\n    \}\)\);\n",
        app_js,
        re.S,
    )
    assert block, "Could not locate CAD context block through btnRunCadAgent listener"

    ctx_uri = CAD_CONTEXT_JS.as_uri()
    _run_node_esm(f"""
import {{ createRequire }} from "module";
import {{ CAD_GOAL_HINTS, CAD_FEATURE_FLAG_LABELS, CAD_MAX_MEASUREMENTS, CAD_FACE_SPECS, isCadJobRevisable, buildMissedFacePrompt, getCadContinuationTarget as getCadContinuationTargetCore }} from {ctx_uri!r};
const require = createRequire(import.meta.url);
""" + r"""
const assert = require("assert");

function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach((c) => set.add(c)),
    remove: (...cs) => cs.forEach((c) => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains: (c) => set.has(c),
  };
}

let activeEl = null;
function makeEl(tag, id = "") {
  const el = {
    tagName: tag.toUpperCase(),
    id,
    className: "",
    type: "",
    value: "",
    textContent: "",
    placeholder: "",
    checked: false,
    disabled: false,
    hidden: false,
    open: false,
    tabIndex: 0,
    maxLength: 0,
    step: "",
    min: "",
    max: "",
    dataset: {},
    attrs: {},
    children: [],
    parentNode: null,
    listeners: {},
    classList: makeClassList(),
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    dispatch(type, ev = {}) {
      for (const fn of this.listeners[type] || []) fn({ target: this, currentTarget: this, preventDefault() {}, ...ev });
    },
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    replaceChildren(...kids) {
      this.children = [];
      for (const k of kids) this.appendChild(k);
    },
    remove() {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) this.parentNode.children.splice(idx, 1);
      this.parentNode = null;
    },
    focus() { activeEl = this; },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      const matches = (node) => {
        if (sel === 'button[role="radio"]') return node.tagName === "BUTTON" && node.attrs.role === "radio";
        if (sel === ".cad-flag-chip") return node.className.split(/\s+/).includes("cad-flag-chip");
        if (sel === ".cad-meas-row") return node.className.split(/\s+/).includes("cad-meas-row");
        if (sel === ".cad-meas-row.invalid") {
          return node.className.split(/\s+/).includes("cad-meas-row") && node.classList.contains("invalid");
        }
        if (sel === ".cad-meas-feature") return node.className.split(/\s+/).includes("cad-meas-feature");
        if (sel === ".cad-meas-mm") return node.className.split(/\s+/).includes("cad-meas-mm");
        if (sel === ".cad-meas-remove") return node.className.split(/\s+/).includes("cad-meas-remove");
        return false;
      };
      const walk = (n) => {
        for (const c of n.children || []) {
          if (matches(c)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
  };
  return el;
}

const els = {};
const reg = (id, tag = "div") => (els[id] = makeEl(tag, id));
reg("cadGoalGroup");
reg("cadGoalHint");
for (const [goal, checked] of [["exact_replica", "true"], ["functional_replacement", "false"], ["fit_dummy", "false"]]) {
  const b = makeEl("button");
  b.setAttribute("role", "radio");
  b.setAttribute("aria-checked", checked);
  b.dataset.goal = goal;
  if (checked === "true") b.classList.add("active");
  els.cadGoalGroup.appendChild(b);
}
reg("cadContextDrawer", "details").open = false;
reg("cadContextBadge", "span").hidden = true;
reg("cadPurpose", "input");
reg("cadFeatureFlagsGroup");
const flagSpecs = [
  ["keep_vents_louvers", "Keep vents / louvers"],
  ["keep_buttons_recesses", "Keep buttons / recesses"],
  ["ignore_movable_clips_hooks", "Ignore movable clips / hooks"],
  ["ignore_logos_text", "Ignore logos / text"],
  ["flat_base_for_printing", "Flat base for printing"],
  ["symmetric_lr", "Symmetric L ↔ R"],
];
for (const [flag, label] of flagSpecs) {
  const chip = makeEl("button");
  chip.className = "cad-flag-chip";
  chip.dataset.flag = flag;
  chip.dataset.label = label;
  chip.textContent = label;
  chip.setAttribute("aria-pressed", "false");
  els.cadFeatureFlagsGroup.appendChild(chip);
}
reg("btnAddCadMeasurement", "button");
reg("cadMeasurementsList");
reg("cadMeasurementsError").hidden = true;
reg("btnResetCadContext", "button");
reg("cadIncludeScanPhotos", "input");
reg("cadScanPhotoCount", "select").value = "8";
reg("cadMeasurementMm", "input");
reg("cadConfirmScale1to1", "input");
reg("cadPartName", "input");
reg("cadMaterial", "select").value = "PETG";
reg("cadNotes", "textarea");
reg("cadAiProvider", "select").value = "claude_code";
reg("cadAiModel", "input");
reg("cadRequireReview", "input").checked = true;
reg("btnRunCadAgent", "button");

const document = {
  getElementById: (id) => els[id] || null,
  createElement: (tag) => makeEl(tag),
};
const sent = [];
const currentSession = { id: "scan_1" };
const selectedCadAdapter = "solidcraft";
const cadAgentStatus = { code_exec_enabled: false };
const cadJobStlUrl = () => null;
const withButtonBusy = (_btn, _label, fn) => fn();
const projectFetch = async (url, init) => {
  sent.push([url, JSON.parse(init.body)]);
  return { ok: true, json: async () => ({ job_id: "j1" }) };
};
const handleCadAgentForbidden = () => false;
const renderCadJobDetail = () => {};
const fetchCadAgentStatus = async () => {};
const selectCadAgentJob = async () => {};
const showToast = () => {};
""" + block.group(0) + r"""
(async () => {
  const runSubmit = async () => { await els.btnRunCadAgent.dispatch("click"); };
  const goalBtns = els.cadGoalGroup.querySelectorAll('button[role="radio"]');
  const flagChips = els.cadFeatureFlagsGroup.querySelectorAll(".cad-flag-chip");

  // (a) Default/empty state omits cad_context completely from POST payload
  await runSubmit();
  assert.strictEqual(sent.length, 1);
  assert.strictEqual(sent[0][0], "/api/cad-agent/run");
  assert.strictEqual("cad_context" in sent[0][1], false);

  // (c) Toggling flag chip sets aria-pressed, prefixes "✓ ", and updates live badge count
  flagChips[0].dispatch("click");
  assert.strictEqual(flagChips[0].getAttribute("aria-pressed"), "true");
  assert.strictEqual(flagChips[0].textContent, "✓ Keep vents / louvers");
  assert.strictEqual(els.cadContextBadge.hidden, false);
  assert.strictEqual(els.cadContextBadge.textContent, "1 set");

  // (b) Switching goal (click + ArrowRight / ArrowLeft) updates aria-checked, hint, and preserves flags
  goalBtns[1].dispatch("click");
  assert.strictEqual(goalBtns[1].getAttribute("aria-checked"), "true");
  assert.strictEqual(goalBtns[0].getAttribute("aria-checked"), "false");
  assert.strictEqual(els.cadGoalHint.textContent, CAD_GOAL_HINTS.functional_replacement);
  assert.strictEqual(cadContextFlags.has("keep_vents_louvers"), true);

  let prevented = false;
  goalBtns[1].dispatch("keydown", { key: "ArrowRight", preventDefault() { prevented = true; } });
  assert.strictEqual(prevented, true);
  assert.strictEqual(goalBtns[2].getAttribute("aria-checked"), "true");
  assert.strictEqual(els.cadGoalHint.textContent, CAD_GOAL_HINTS.fit_dummy);
  assert.strictEqual(activeEl, goalBtns[2]);

  goalBtns[2].dispatch("keydown", { key: "ArrowLeft", preventDefault() {} });
  assert.strictEqual(goalBtns[1].getAttribute("aria-checked"), "true");
  assert.strictEqual(cadContextFlags.has("keep_vents_louvers"), true);

  // (d) + Add Caliper Dimension creates rows, auto-focuses feature input, disables at 12, re-enables on remove
  els.btnAddCadMeasurement.dispatch("click");
  let rows = els.cadMeasurementsList.querySelectorAll(".cad-meas-row");
  assert.strictEqual(rows.length, 1);
  assert.strictEqual(activeEl, rows[0].querySelector(".cad-meas-feature"));
  for (let i = 1; i < 12; i++) els.btnAddCadMeasurement.dispatch("click");
  rows = els.cadMeasurementsList.querySelectorAll(".cad-meas-row");
  assert.strictEqual(rows.length, 12);
  assert.strictEqual(els.btnAddCadMeasurement.disabled, true);
  rows[11].querySelector(".cad-meas-remove").dispatch("click");
  assert.strictEqual(els.cadMeasurementsList.querySelectorAll(".cad-meas-row").length, 11);
  assert.strictEqual(els.btnAddCadMeasurement.disabled, false);

  // (e) Blank rows dropped silently; half-filled & out-of-range block submit, open drawer, show error
  sent.length = 0;
  els.cadContextDrawer.open = false;
  await runSubmit(); // all 11 rows are blank -> allowed
  assert.strictEqual(sent.length, 1);
  assert.deepStrictEqual(sent[0][1].cad_context.critical_measurements, []);

  rows = els.cadMeasurementsList.querySelectorAll(".cad-meas-row");
  // feature without mm
  rows[0].querySelector(".cad-meas-feature").value = "Bore ID";
  rows[0].querySelector(".cad-meas-mm").value = "";
  sent.length = 0;
  els.cadContextDrawer.open = false;
  await runSubmit();
  assert.strictEqual(sent.length, 0);
  assert.strictEqual(els.cadContextDrawer.open, true);
  assert.strictEqual(els.cadMeasurementsError.hidden, false);
  assert.ok(els.cadMeasurementsError.textContent.length > 0);

  // mm without feature
  rows[0].querySelector(".cad-meas-feature").value = "";
  rows[0].querySelector(".cad-meas-mm").value = "12.5";
  els.cadContextDrawer.open = false;
  await runSubmit();
  assert.strictEqual(sent.length, 0);
  assert.strictEqual(els.cadContextDrawer.open, true);
  assert.strictEqual(els.cadMeasurementsError.hidden, false);

  // out-of-range low (0.05) and high (6000)
  for (const badMm of ["0.05", "6000"]) {
    rows[0].querySelector(".cad-meas-feature").value = "Slot width";
    rows[0].querySelector(".cad-meas-mm").value = badMm;
    els.cadContextDrawer.open = false;
    await runSubmit();
    assert.strictEqual(sent.length, 0);
    assert.strictEqual(els.cadContextDrawer.open, true);
    assert.strictEqual(els.cadMeasurementsError.hidden, false);
    assert.ok(els.cadMeasurementsError.textContent.includes("0.1"));
  }

  // (f) Valid populated context submits exact canonical cad_context shape
  rows[0].querySelector(".cad-meas-feature").value = "Bore ID";
  rows[0].querySelector(".cad-meas-mm").value = "12.5";
  els.cadPurpose.value = "Mounts on 22 mm bar";
  sent.length = 0;
  await runSubmit();
  assert.strictEqual(sent.length, 1);
  assert.deepStrictEqual(sent[0][1].cad_context, {
    rebuild_goal: "functional_replacement",
    feature_flags: ["keep_vents_louvers"],
    critical_measurements: [{ feature: "Bore ID", mm: 12.5 }],
    part_function: "Mounts on 22 mm bar",
  });

  // (g) hydrateCadContextFromSession hydrates when clean, does NOT clobber dirty edits; reset resets cleanly
  const savedCtx = {
    rebuild_goal: "fit_dummy",
    feature_flags: ["symmetric_lr", "flat_base_for_printing"],
    critical_measurements: [{ feature: "Overall width", mm: 44.2 }],
    part_function: "Clearance check",
  };
  cadContextDirty = true;
  hydrateCadContextFromSession({ last_cad_context: savedCtx });
  assert.strictEqual(els.cadPurpose.value, "Mounts on 22 mm bar");
  assert.strictEqual(cadContextGoal, "functional_replacement");

  resetCadContextForm({ includeGoal: true, collapseDrawer: true, markDirty: false });
  assert.strictEqual(cadContextGoal, "exact_replica");
  assert.strictEqual(cadContextFlags.size, 0);
  assert.strictEqual(els.cadPurpose.value, "");
  assert.strictEqual(els.cadMeasurementsList.querySelectorAll(".cad-meas-row").length, 0);
  assert.strictEqual(els.cadContextDrawer.open, false);
  assert.strictEqual(els.cadContextBadge.hidden, true);
  assert.strictEqual(cadContextDirty, false);
  assert.strictEqual(goalBtns[0].getAttribute("aria-checked"), "true");

  hydrateCadContextFromSession({ last_cad_context: savedCtx });
  assert.strictEqual(cadContextGoal, "fit_dummy");
  assert.strictEqual(els.cadPurpose.value, "Clearance check");
  assert.deepStrictEqual(Array.from(cadContextFlags).sort(), ["flat_base_for_printing", "symmetric_lr"]);
  assert.strictEqual(els.cadMeasurementsList.querySelectorAll(".cad-meas-row").length, 1);
  assert.strictEqual(els.cadMeasurementsList.querySelector(".cad-meas-feature").value, "Overall width");
  assert.strictEqual(els.cadMeasurementsList.querySelector(".cad-meas-mm").value, "44.2");
  assert.strictEqual(els.cadContextBadge.hidden, false);
  assert.strictEqual(els.cadContextBadge.textContent, "4 set");
  assert.strictEqual(cadContextDirty, false);
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_post_job_per_face_accuracy_and_refine_actions() -> None:
    ctx_js = CAD_CONTEXT_JS.read_text(encoding="utf-8")
    face_specs = re.search(r"export const CAD_FACE_SPECS = \[.*?\];", ctx_js, re.S)
    assert face_specs, "Missing CAD_FACE_SPECS"
    fns = [
        _extract_js_function_from_modules(name)
        for name in (
            "isCadJobRevisable",
            "buildMissedFacePrompt",
            "triggerRefineMissedFaces",
            "renderCadPerFaceAccuracy",
            "openCadAnnotateModal",
        )
    ]
    _run_node(r"""
const assert = require("assert");

function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach((c) => set.add(c)),
    remove: (...cs) => cs.forEach((c) => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains: (c) => set.has(c),
  };
}

function makeEl(tag, id = "") {
  const el = {
    tagName: tag.toUpperCase(),
    id,
    className: "",
    type: "",
    value: "",
    textContent: "",
    hidden: false,
    open: false,
    style: {},
    dataset: {},
    attrs: {},
    children: [],
    listeners: {},
    onclick: null,
    scrolled: 0,
    focused: 0,
    classList: makeClassList(),
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    dispatch(type, ev = {}) {
      for (const fn of this.listeners[type] || []) fn({ target: this, currentTarget: this, ...ev });
    },
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren(...kids) { this.children = [...kids]; },
    scrollIntoView() { this.scrolled += 1; },
    focus() { this.focused += 1; },
  };
  return el;
}

const els = {};
for (const id of [
  "cadPerFaceBox", "cadPerFaceGrid", "cadPerFaceCaption", "cadPerFaceActions",
  "btnRefineMissedAreas", "cadContextDrawer", "cadNotes", "cadGoalGroup",
  "cadAnnotateModal", "cadAnnotateImageSelect", "cadAnnotateJobBadge",
  "cadAnnotateNotes", "cadAnnotateResultBox", "btnCopyChangePrompt",
  "btnSubmitCadAnnotation", "cadAnnotateHint",
]) {
  els[id] = makeEl("div", id);
}
const document = {
  getElementById: (id) => els[id] || null,
  createElement: (tag) => makeEl(tag),
};
const activeCadJobObj = null;
const cadAnnState = { job: null, lastPrompt: "", saved: false };
let loadedRender = null;
const openModalCalls = [];
const resetCadAnnotateCanvas = () => {};
const openModal = (m) => { openModalCalls.push(m.id); };
const requestCloseCadAnnotate = () => {};
const loadCadAnnotateRender = (url, name) => { loadedRender = { url, name }; };
const showToast = () => {};
""" + face_specs.group(0).removeprefix("export ") + "\n" + "\n".join(fns) + r"""
// (a) Hidden when job is running or when deviation.per_face_mm is absent/empty
renderCadPerFaceAccuracy({ id: "j1", status: "running", deviation: { per_face_mm: { top: 0.2 } } });
assert.strictEqual(els.cadPerFaceBox.style.display, "none");
renderCadPerFaceAccuracy({ id: "j1", status: "completed", deviation: {} });
assert.strictEqual(els.cadPerFaceBox.style.display, "none");
renderCadPerFaceAccuracy({ id: "j1", status: "completed", deviation: { per_face_mm: {} } });
assert.strictEqual(els.cadPerFaceBox.style.display, "none");

// (b) Renders all 6 faces with exact threshold classes, icons, and descriptive aria-labels
renderCadPerFaceAccuracy({
  id: "j2",
  status: "completed",
  artifacts: [{ name: "rebuilt_cad_mm_corners.png", url: "/c.png" }, { name: "cad_vs_scan_views.png", url: "/v.png" }],
  deviation: {
    grade: "WARN",
    per_face_mm: { top: 0.9, bottom: 0.2, front: 0.5, back: 2.1, left: null, right: 1.5 },
  },
});
assert.strictEqual(els.cadPerFaceBox.style.display, "flex");
const chips = els.cadPerFaceGrid.children;
assert.strictEqual(chips.length, 6);
const byFace = Object.fromEntries(chips.map((c) => [c.dataset.face, c]));
assert.deepStrictEqual(
  chips.map((c) => c.children[0].textContent),
  ["Top", "Bottom", "Front", "Back", "Left", "Right"],
);
assert.ok(byFace.bottom.className.includes("b-pass"));
assert.strictEqual(byFace.bottom.children[1].textContent, "✓ 0.20 mm");
assert.ok(byFace.front.className.includes("b-pass"));
assert.strictEqual(byFace.front.children[1].textContent, "✓ 0.50 mm");
assert.ok(byFace.top.className.includes("b-warn"));
assert.strictEqual(byFace.top.children[1].textContent, "! 0.90 mm");
assert.ok(byFace.right.className.includes("b-warn"));
assert.strictEqual(byFace.right.children[1].textContent, "! 1.50 mm");
assert.ok(byFace.back.className.includes("b-fail"));
assert.strictEqual(byFace.back.children[1].textContent, "✕ 2.10 mm");
assert.ok(byFace.left.className.includes("b-muted"));
assert.strictEqual(byFace.left.children[1].textContent, "—");
for (const c of chips) {
  assert.ok(c.getAttribute("aria-label").includes(c.children[0].textContent));
}

// (c) All 6 faces <= 0.50 mm and grade PASS shows caption and hides actions
renderCadPerFaceAccuracy({
  id: "j3",
  status: "completed",
  deviation: {
    grade: "PASS",
    per_face_mm: { top: 0.1, bottom: 0.2, front: 0.3, back: 0.4, left: 0.5, right: 0.25 },
  },
});
assert.strictEqual(els.cadPerFaceCaption.hidden, false);
assert.strictEqual(els.cadPerFaceCaption.textContent, "All 6 faces within 0.50 mm");
assert.strictEqual(els.cadPerFaceActions.hidden, true);

// (d) & (f) Revisable job with missed faces opens annotate modal with cad_vs_scan_views.png & worst-first notes
const revisableJob = {
  id: "j4",
  status: "completed",
  artifacts: [
    { name: "rebuilt_cad_mm_corners.png", url: "/corners.png" },
    { name: "cad_vs_scan_views.png", url: "/views.png" },
  ],
  deviation: {
    grade: "FAIL",
    per_face_mm: { top: 0.9, bottom: 0.2, front: 0.3, back: 2.1, left: 0.1, right: 0.4 },
  },
};
renderCadPerFaceAccuracy(revisableJob);
assert.strictEqual(els.cadPerFaceActions.hidden, false);
assert.strictEqual(els.btnRefineMissedAreas.textContent, "✨ Refine Missed Areas");
els.btnRefineMissedAreas.onclick();
assert.strictEqual(openModalCalls.length, 1);
assert.strictEqual(els.cadAnnotateImageSelect.value, "/views.png");
assert.deepStrictEqual(loadedRender, { url: "/views.png", name: "cad_vs_scan_views.png" });
assert.ok(els.cadAnnotateNotes.value.includes("Back 2.10 mm, Top 0.90 mm"));

// Clicking individual Warn/Miss chip pre-fills specifically for that face without overwriting existing notes for same job
els.cadAnnotateNotes.value = "Existing user note";
const topChip = els.cadPerFaceGrid.children[0];
assert.strictEqual(topChip.tagName, "BUTTON");
topChip.dispatch("click");
assert.strictEqual(els.cadAnnotateNotes.value, "Existing user note");

// When notes are empty for the same job, clicking the chip fills that single face prompt
els.cadAnnotateNotes.value = "";
topChip.dispatch("click");
assert.ok(els.cadAnnotateNotes.value.includes("Top face (0.90 mm off scan)"));

// (e) Failed/non-revisable job shows "Retry with Missed-Face Hints", opens drawer, scrolls, pre-fills #cadNotes
els.cadContextDrawer.open = false;
els.cadNotes.value = "";
els.cadGoalGroup.scrolled = 0;
renderCadPerFaceAccuracy({
  id: "j5",
  status: "failed",
  artifacts: [{ name: "cad_vs_scan_views.png", url: "/views.png" }],
  deviation: {
    grade: "FAIL",
    per_face_mm: { top: 0.9, bottom: 0.2, front: 0.3, back: 2.1, left: 0.1, right: 0.4 },
  },
});
assert.strictEqual(els.cadPerFaceActions.hidden, false);
assert.strictEqual(els.btnRefineMissedAreas.textContent, "Retry with Missed-Face Hints");
els.btnRefineMissedAreas.onclick();
assert.strictEqual(els.cadContextDrawer.open, true);
assert.strictEqual(els.cadGoalGroup.scrolled, 1);
assert.ok(els.cadNotes.value.includes("Back 2.10 mm, Top 0.90 mm"));
""")




def test_cad_run_button_is_the_wide_main_action_and_the_local_check_says_what_it_does() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    actions = html.split('<div class="cad-run-actions">', 1)[1].split("</div>", 1)[0]
    run, inspect = re.findall(r"<button[^>]*>[^<]*</button>", actions)
    assert 'id="btnRunCadAgent" class="accent-cta"' in run and "✨ AI Mesh → CAD" in run
    assert 'id="btnAnalyzeMesh" class="ghost"' in inspect and "🔍 Inspect Scan Only (Local, No AI)" in inspect
    assert "nowrap" not in actions and "style=" not in actions
    # One button per line, and long labels wrap inside the button
    assert re.search(r"\.cad-run-actions \{ display: grid; gap: \d+px; \}", html)
    css = re.search(r"\.cad-run-actions button \{([^}]*)\}", html)
    assert css
    for rule in ("width: 100%", "white-space: normal", "overflow-wrap: anywhere"):
        assert rule in css.group(1)
    # No text still uses the old name, and the results panel it points to exists
    assert "Analyze Mesh" not in html
    assert html.count("<span>Pipeline Progress, Visual Comparison &amp; Exports</span>") == 1


def test_clear_all_frames_asks_first_and_waits_for_running_work() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    title = html.split('id="filmstripPanel"', 1)[1].split('id="filmstrip"', 1)[0]
    assert title.index('id="btnCleanBlurry"') < title.index('id="btnClearAllFrames"')
    assert re.search(r'<button type="button" id="btnClearAllFrames" class="sm ghost-danger"[^>]* hidden>Clear All</button>', title)
    assert ".clear-frames-confirm[hidden] { display: none; }" in html
    assert "clearFramesAsking = false;" in _extract_js_function(app_js, "clearProjectScreen")
    for caller in ("renderSession", "renderJob", "renderRigState"):
        assert "syncClearAllFrames();" in _extract_js_function(app_js, caller), caller

    block = re.search(r"    /\*\* Photos can't be cleared.*?(?=    document\.getElementById\(\"btnCleanBlurry\"\))", app_js, re.S)
    assert block and "innerHTML" not in block.group(0)
    _run_node(r"""
const assert = require("assert");
const els = {}, calls = [], toasts = [];
const el = (id) => ({
  id, hidden: false, disabled: false, textContent: "", title: "", on: {},
  addEventListener(type, fn) { this.on[type] = fn; },
  focus() { document.activeElement = this; },
});
const document = { activeElement: null, getElementById: (id) => (els[id] ??= el(id)) };
class ProjectChanged extends Error {}
let autoScanRunning = false, clearFramesAsking = false, clearFramesBusy = false;
const reconJobState = { sessionId: "s1", status: "completed" };
let currentSession = { id: "s1", frames: [{}, {}, {}] }, reply = null;
const projectFetch = async (url, opts) => { calls.push([opts.method, url]); if (reply instanceof Error) throw reply; return reply; };
const refreshProject = async () => { calls.push(["refresh"]); currentSession = { id: "s1", frames: [] }; syncClearAllFrames(); };
const showToast = (title, text, tone) => toasts.push([title, text, tone]);
""" + block.group(0) + r"""
const btn = els.btnClearAllFrames, ask = els.clearFramesConfirm, yes = els.btnClearFramesConfirm, no = els.btnClearFramesCancel;
const answer = (status, body) => ({ ok: status < 300, status, json: async () => body });
(async () => {
  syncClearAllFrames();
  assert.deepStrictEqual([btn.hidden, btn.disabled, ask.hidden], [false, false, true]);

  // The first tap only asks, with the number of photos, and puts the focus on Cancel
  btn.on.click();
  assert.deepStrictEqual([btn.hidden, ask.hidden, els.clearFramesConfirmText.textContent], [true, false, "Clear all 3 frames?"]);
  assert.strictEqual(document.activeElement, no);
  assert.strictEqual(calls.length, 0);
  no.on.click();
  assert.deepStrictEqual([btn.hidden, ask.hidden, document.activeElement, calls.length], [false, true, btn, 0]);
  btn.on.click();
  ask.on.keydown({ key: "Escape", stopPropagation() {} });
  assert.deepStrictEqual([ask.hidden, calls.length], [true, 0]);

  // Not while an Auto-Scan or a 3D build runs
  for (const [scan, build] of [[true, "completed"], [false, "running"], [false, "queued"]]) {
    autoScanRunning = scan; reconJobState.status = build;
    syncClearAllFrames();
    assert.deepStrictEqual([btn.disabled, yes.disabled], [true, true], `${scan} ${build}`);
    await yes.on.click();
  }
  assert.strictEqual(calls.length, 0);
  autoScanRunning = false; reconJobState.status = "completed";

  // The server can still refuse; the question stays so the user can try again
  btn.on.click();
  reply = answer(409, { detail: "Stop the running Auto-Scan before clearing frames." });
  await yes.on.click();
  assert.deepStrictEqual(toasts.at(-1), ["Can't clear the frames yet", "Stop the running Auto-Scan before clearing frames.", "warn"]);
  reply = new Error("Load failed");
  await yes.on.click();
  assert.deepStrictEqual([toasts.at(-1)[0], toasts.at(-1)[2], ask.hidden, yes.disabled], ["Couldn't clear the frames", "error", false, false]);

  reply = answer(200, { deleted: 3, remaining: 0 });
  calls.length = 0;
  await yes.on.click();
  assert.deepStrictEqual(calls, [["DELETE", "/api/sessions/s1/frames"], ["refresh"]]);
  assert.strictEqual(toasts.at(-1)[0], "Cleared 3 frames");
  assert.deepStrictEqual([btn.hidden, ask.hidden, clearFramesAsking], [true, true, false]);

  // With no photos left, a question still open is dropped
  currentSession = { id: "s1", frames: [{}] };
  btn.on.click();
  currentSession = { id: "s1", frames: [] };
  syncClearAllFrames();
  assert.deepStrictEqual([clearFramesAsking, ask.hidden, btn.hidden], [false, true, true]);
  currentSession = { id: "s1", frames: [{}] };
  syncClearAllFrames();
  assert.strictEqual(els.clearFramesConfirmText.textContent, "Clear all 1 frame?");
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_stitch_merge_mode_undo_and_summary() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    rig_js = RIG_PANEL_JS.read_text(encoding="utf-8")
    options = re.findall(r"<option ([^>]*)>([^<]*)</option>", _extract_select_block(html, "stitchMergeMode"))
    assert options == [
        ('value="auto" selected', "Auto (Seamless Blend)"),
        ('value="poisson"', "Seamless Blend (Poisson)"),
        ('value="union"', "Exact Union (CAD)"),
    ]
    links = html.split('id="stitchLinks"', 1)[1].split("</div>\n              </div>", 1)[0]
    assert links.index('id="dlStitchedStl"') < links.index('id="btnPreviewStitched"') < links.index('id="btnUndoStitch"')
    assert '<button type="button" class="ghost sm" id="btnUndoStitch">↩ Undo Stitch (Revert to Single Scan)</button>' in links

    stitch = re.search(r'    document\.getElementById\("btnStitchFlip"\)\.addEventListener\(.*?\n    \}\)\);\n', app_js, re.S)
    undo = re.search(r'    document\.getElementById\("btnUndoStitch"\)\.addEventListener\(.*?\n    \}\);\n', app_js, re.S)
    summary = re.search(r"export const STITCH_METHOD_LABELS = \{.*?(?=export function getUsbStatusMeta\()", rig_js, re.S)
    accepted = re.search(r"^    const acceptedCad = .*;$", app_js, re.M)
    picker = re.search(r"    const artifactUrl = .*?(?=    async function printCurrentModel\()", app_js, re.S)
    assert stitch and undo and summary and accepted and picker
    assert ".innerHTML" not in summary.group(0) + undo.group(0)
    summary_uri = RIG_PANEL_JS.as_uri()
    _run_node_esm(f"""
import {{ createRequire }} from "module";
import {{ STITCH_METHOD_LABELS, stitchSummary }} from {summary_uri!r};
const require = createRequire(import.meta.url);
""" + r"""
const assert = require("assert");
const makeEl = (id) => ({
  id, value: "", style: {}, dataset: {}, children: [], textContent: "", on: {},
  addEventListener(type, fn) { this.on[type] = fn; },
  replaceChildren(...kids) { this.children = kids; },
});
const els = {}, calls = [], toasts = [], loaded = [];
const document = { getElementById: (id) => (els[id] ??= makeEl(id)), createElement: () => makeEl() };
class ProjectChanged extends Error {}
let answer = true, reply = null, flipProjectId = "flip_b";
const window = { confirm: () => answer };
const withButtonBusy = (_btn, _label, fn) => fn();
const showToast = (title, text, tone) => toasts.push([title, tone]);
const proStatusDefault = "Ready", loadSTLIntoViewer = (url) => loaded.push(url);
const scanModel = (s) => (s.metrology ? { url: `/api/sessions/${s.id}/artifacts/calibrated_part_mm.stl` } : null);
const art = (name) => `/api/sessions/s1/artifacts/${name}`;
const stitched = { download_url: art("stitched_full_360_mm.stl") };
let currentSession = {
  id: "s1", metrology: {}, dual_pass_stitch: stitched,
  pipeline_handoff: { best_stl: { source: "dual_pass_stitch", url: art("stitched_full_360_mm.stl") } },
};
const projectFetch = async (url, opts) => {
  calls.push([opts.method, url, opts.body ? JSON.parse(opts.body) : null]);
  return reply;
};
const refreshProject = async () => {
  // The server forgot the stitch, so the project comes back without it
  currentSession = { id: "s1", metrology: {}, pipeline_handoff: { best_stl: { source: "metrology", url: art("calibrated_part_mm.stl") } } };
  renderPrintChoice(currentSession);
};
""" + "\n".join([accepted.group(0), picker.group(0), stitch.group(0), undo.group(0)]) + r"""
const options = () => els.scanPrintVersion.children.map((o) => o.textContent);
(async () => {
  // The chosen merge mode goes with the stitch request
  document.getElementById("stitchMergeMode").value = "union";
  reply = { ok: false, status: 400, json: async () => ({ detail: "stop here" }) };
  await els.btnStitchFlip.on.click({ currentTarget: {} });
  assert.deepStrictEqual(calls.at(-1), ["POST", "/api/sessions/s1/stitch-flip", { flip_session_id: "flip_b", flip_pass_b: true, merge_mode: "union" }]);
  els.stitchMergeMode.value = "";
  await els.btnStitchFlip.on.click({ currentTarget: {} });
  assert.strictEqual(calls.at(-1)[2].merge_mode, "auto");

  // Undo asks first
  renderPrintChoice(currentSession);
  assert.deepStrictEqual(options(), ["Original Scan", "Both Sides"]);
  answer = false;
  calls.length = 0;
  await els.btnUndoStitch.on.click({ currentTarget: {} });
  assert.strictEqual(calls.length, 0);

  answer = true;
  reply = { ok: false, status: 409, json: async () => ({ detail: "A build is running." }) };
  await els.btnUndoStitch.on.click({ currentTarget: {} });
  assert.deepStrictEqual([toasts.at(-1), currentSession.dual_pass_stitch === stitched], [["Couldn't undo the stitch", "error"], true]);

  els.proStatusBadge.textContent = "Stitched (±0.1 mm)";
  reply = { ok: true, status: 200, json: async () => ({ ok: true, reverted: true }) };
  await els.btnUndoStitch.on.click({ currentTarget: {} });
  assert.deepStrictEqual(calls.at(-1).slice(0, 2), ["DELETE", "/api/sessions/s1/stitch-flip"]);
  assert.deepStrictEqual([toasts.at(-1), els.proStatusBadge.textContent], [["Reverted to single scan", "ok"], "Ready"]);
  assert.strictEqual(currentSession.dual_pass_stitch, undefined);
  assert.deepStrictEqual([options(), els.scanPrintVersion.style.display], [["Original Scan"], "none"]);
  assert.deepStrictEqual(loaded, [art("calibrated_part_mm.stl")]);

  // The summary in words
  const full = stitchSummary({
    merge_method: "screened_poisson_blend", icp_rms_mm: 0.12, p90_error_mm: 0.31, scale_factor: 1.0042,
    stray_components_removed: 2, dimensions_mm: { x: 40, y: 30, z: 24 }, is_watertight: true,
  });
  assert.deepStrictEqual(full, {
    text: "Stitched · Seamless 360° Blend · ICP RMS ±0.12 mm · p90 0.31 mm · Scale 1.004× · 2 stray pieces removed · 40×30×24 mm · Watertight",
    warning: "",
  });
  const plain = stitchSummary({ merge_method: "manifold3d_boolean_union", icp_rms_mm: 0.2, scale_factor: 1.001, stray_components_removed: 0 });
  assert.strictEqual(plain.text, "Stitched · Exact Union · ICP RMS ±0.2 mm · Open");
  assert.ok(stitchSummary({ merge_method: "concat_repaired" }).text.startsWith("Stitched · Merged and repaired"));
  assert.ok(stitchSummary({ merge_method: "something_new" }).text.startsWith("Stitched · Merged ·"));
  assert.strictEqual(stitchSummary({ fit_warning: true, warnings: ["Bottom pass is 4% larger."] }).warning, "⚠ Bottom pass is 4% larger.");
  assert.ok(stitchSummary({ fit_warning: true }).warning.startsWith("⚠ "));
})().catch((err) => { console.error(err); process.exit(1); });
""")


_MODEL_PICKER_IMPORTS = f"""
import {{ createRequire }} from "module";
import {{
  CLOUD_PROVIDERS, LOCAL_PROVIDERS, HARNESS_PROVIDERS,
  MODEL_ALIAS_LABELS, MODEL_HARNESS_NAMES, MODEL_VENDOR_NAMES, MODEL_WORD_NAMES,
  MODEL_SOURCE_TAGS, MODEL_KEY_HINT, PROVIDER_MODEL_SOURCES,
  providerModelsCache, providerModelsSeq, providerModelsInflight,
  formatModelLabel, normalizeModelItems, modelChipPicks, urlOrigin,
}} from {MODEL_PICKER_JS.as_uri()!r};
const require = createRequire(import.meta.url);
"""

_MODEL_PICKER_PRELUDE = _MODEL_PICKER_IMPORTS + r"""
const assert = require("assert");
const makeEl = (id) => {
  const el = {
    id, value: "", style: {}, dataset: {}, children: [], textContent: "", title: "", type: "", className: "", on: {},
    options: [], attrs: {}, hidden: false,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { this.on[type] = fn; },
    replaceChildren(...kids) { this.children = kids; },
    appendChild(kid) { this.children.push(kid); },
  };
  el.classList = {
    toggle(c, on) {
      const set = new Set(el.className.split(" ").filter(Boolean));
      if (on ?? !set.has(c)) set.add(c); else set.delete(c);
      el.className = [...set].join(" ");
    },
    contains: (c) => el.className.split(" ").includes(c),
  };
  return el;
};
const els = new Proxy({}, { get: (store, id) => (store[id] ??= makeEl(id)) });
const document = { getElementById: (id) => els[id], createElement: () => makeEl() };
let cadConnectorFormDirty = false, cachedLocalModels = null, onboardingStep = 2;
const onboardingModal = { classList: { contains: () => true } };
const escHtml = (s) => String(s);
const ensureLocalModelsLoaded = async () => null;
const XSS = "<img src=x onerror=alert(1)>";
let cadAgentStatus = {
  config: { ai_provider: "t3_code", model: "antigravity:gemini-4-neon", api_key_configured: false,
            recent_models: { t3_code: ["claudeAgent:claude-sonnet-5-6"] } },
  providers: [
    { id: "t3_code", supports_live_discovery: true, requires_api_key: false, default_model: "antigravity:gemini-4-neon",
      models: ["antigravity:gemini-4-neon"] },
    { id: "anthropic", supports_live_discovery: true, requires_api_key: true, default_model: "claude-opus-5-6",
      default_base_url: "https://api.anthropic.com", models: ["claude-opus-5-6", "opus"] },
    { id: "claude_code", supports_live_discovery: false, models: ["sonnet", "opus"] },
    { id: "openai", supports_live_discovery: true, requires_api_key: true, default_model: "gpt-5.4",
      default_base_url: "https://api.openai.com/v1", models: ["gpt-5.4"] },
    { id: "lmstudio", supports_live_discovery: true, requires_api_key: false,
      default_base_url: "http://127.0.0.1:1234/v1", models: [] },
  ],
};
const calls = [];
const pending = [];
let reply = null;
const fetch = (url, opts = {}) => {
  calls.push([opts.method || "GET", url, opts.body ? JSON.parse(opts.body) : null]);
  if (reply) return Promise.resolve(reply);
  return new Promise((resolve) => pending.push(resolve));
};
const answer = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });
"""


def test_model_picker_labels_any_model_and_loads_live_lists() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    mp_js = MODEL_PICKER_JS.read_text(encoding="utf-8")
    assert "MODEL_FRIENDLY_LABELS" not in app_js and "MODEL_FRIENDLY_LABELS" not in mp_js

    # Both pickers are free-text comboboxes with a refresh button, quick picks and a status line
    assert '<select id="onboardAiModel"' not in html
    assert (
        '<input id="onboardAiModel" placeholder="Pick a live model or type any model ID…" aria-label="Onboarding AI Model"'
    ) in html
    for eid in ("onboardAiModelList", "cadAiModelList"):
        assert f'<datalist id="{eid}"></datalist>' in html
    for eid in ("onboardModelQuickChips", "cadModelQuickChips"):
        assert f'<div id="{eid}" class="cad-model-chips"></div>' in html
    assert 'id="onboardModelDiscoveryStatus"' in html and 'id="cadLocalDiscoveryStatus"' in html
    for btn in ("btnOnboardRefreshModels", "btnDetectLocalModels"):
        assert re.search(rf'<button type="button" id="{btn}" [^>]*>↻ Refresh Models</button>', html)
    assert "Detect Local" not in html

    # Refresh buttons force a live fetch; both connection tests fold their model lists into the cache
    assert 'refreshModelSurface("onboard", { force: true })' in app_js
    assert 'refreshModelSurface("cad", { force: true })' in app_js
    assert "mergeTestConnectionModels(provider, out.ai, testSlot)" in app_js
    assert "mergeTestConnectionModels(payload.ai_provider, out.ai, testSlot)" in app_js
    assert 'friendlyM = formatModelLabel(cfg.model)' in app_js

    block = re.search(r"    const MODEL_SURFACES = \{.*?(?=    let cachedLocalModels = null;)", app_js, re.S)
    sync = _extract_js_function(app_js, "syncOnboardingStep2UI")
    assert block
    assert "innerHTML" not in block.group(0) and "innerHTML" not in mp_js
    _run_node_esm(_MODEL_PICKER_PRELUDE + block.group(0) + "\n" + sync + r"""
const texts = (id) => els[id].children.map((c) => c.textContent);
const values = (id) => els[id].children.map((c) => c.value);
const flush = () => new Promise((r) => setTimeout(r, 0));
(async () => {
  // Labels for model ids that do not exist yet, aliases, and the server's own labels
  const cases = {
    "claudeAgent:claude-opus-5-6": "Claude Code · Claude Opus 5.6",
    "antigravity:claude-opus-5-6": "Antigravity · Claude Opus 5.6",
    "claude-opus-5-6": "Claude Opus 5.6",
    "claude-opus-6-0": "Claude Opus 6.0",
    "gemini-4-neon": "Gemini 4 Neon",
    "openai/gpt-5.4": "OpenAI · GPT-5.4",
    "gpt-4o-mini": "GPT-4o Mini",
    "google/gemini-2.5-pro": "Google · Gemini 2.5 Pro",
    "qwen2.5-coder:7b": "Qwen2.5 Coder · 7B",
    "claude-sonnet-4-5-20250929": "Claude Sonnet 4.5 (2025-09-29)",
    opus: "Opus (Always Latest)", sonnet: "Sonnet (Always Latest)", haiku: "Haiku (Always Latest)",
    default: "Default", auto: "T3 Project Default (Auto)", "t3:default": "T3 Project Default (Auto)",
    "external-mcp-agent": "External MCP Agent",
  };
  for (const [slug, want] of Object.entries(cases)) assert.strictEqual(formatModelLabel(slug), want, slug);
  assert.strictEqual(formatModelLabel("claude-opus-7-1", "  Claude Opus 7.1 (Preview) "), "Claude Opus 7.1 (Preview)");
  // A live label keeps its harness, once
  assert.strictEqual(formatModelLabel("claudeAgent:claude-opus-5-6", "Claude Opus 5.6"), "Claude Code · Claude Opus 5.6");
  assert.strictEqual(formatModelLabel("antigravity:x", "Antigravity · Gemini 5"), "Antigravity · Gemini 5");
  assert.strictEqual(formatModelLabel("opencode:opencode/big-pickle"), "OpenCode · Big Pickle");
  assert.strictEqual(formatModelLabel("opencode:anthropic/claude-opus-5-6"), "OpenCode · Anthropic · Claude Opus 5.6");
  assert.strictEqual(formatModelLabel("x-1", "   "), "X 1");
  assert.strictEqual(formatModelLabel(""), "");

  // Opening Step 2 fills the onboarding picker from the saved config, then loads the live list
  els.onboardAiProvider.value = "t3_code";
  syncOnboardingStep2UI(false);
  assert.strictEqual(els.onboardAiModel.value, "antigravity:gemini-4-neon");
  const first = refreshModelSurface("onboard");
  assert.deepStrictEqual(calls.at(-1), ["GET", "/api/cad-agent/models?provider=t3_code&refresh=0", null]);
  assert.strictEqual(els.onboardModelDiscoveryStatus.textContent, "Fetching models from T3 Code…");
  // The user types a brand-new model id while the list is loading
  els.onboardAiModel.value = "claudeAgent:claude-opus-6-0";
  els.onboardAiModel.on.input?.();
  cadConnectorFormDirty = true;
  pending.shift()(answer({
    ok: true, provider: "t3_code", live: true, cached: false, source: "live", note: "From T3 project settings",
    models: [
      { id: "claudeAgent:claude-opus-5-6", label: "Claude Opus 5.6", source: "live", group: "claudeAgent" },
      { id: "antigravity:gemini-4-neon", label: "", source: "live", group: "antigravity" },
      { id: "evil", label: XSS, source: "live" },
    ],
    model_ids: ["claudeAgent:claude-opus-5-6", "antigravity:gemini-4-neon", "evil", "auto"],
  }));
  await first;
  assert.strictEqual(els.onboardAiModel.value, "claudeAgent:claude-opus-6-0", "typed model was replaced");
  assert.deepStrictEqual(values("onboardAiModelList").slice(0, 4), ["claudeAgent:claude-opus-5-6", "antigravity:gemini-4-neon", "evil", "auto"]);
  assert.deepStrictEqual(texts("onboardAiModelList").slice(0, 4), ["Claude Code · Claude Opus 5.6", "Antigravity · Gemini 4 Neon", XSS, "T3 Project Default (Auto)"]);
  assert.strictEqual(els.onboardModelDiscoveryStatus.textContent, "Live · 4 models from T3 Code · From T3 project settings");
  // Quick picks: the typed model (active), recent, then live ones; markup stays text
  const chips = els.onboardModelQuickChips.children;
  assert.deepStrictEqual(chips.slice(0, 3).map((c) => c.title), ["claudeAgent:claude-opus-6-0", "claudeAgent:claude-sonnet-5-6", "claudeAgent:claude-opus-5-6"]);
  assert.strictEqual(chips[0].textContent, "Claude Code · Claude Opus 6.0");
  assert.ok(chips[0].className.includes("active"));
  assert.ok(chips.some((c) => c.textContent === XSS));
  assert.ok(chips.length <= 8);
  chips[2].on.click();
  assert.strictEqual(els.onboardAiModel.value, "claudeAgent:claude-opus-5-6");
  assert.ok(chips[2].className.includes("active") && !chips[0].className.includes("active"));
  // Re-syncing keeps a custom id, switching provider replaces it
  els.onboardAiModel.value = "my-own-finetune";
  syncOnboardingStep2UI(false);
  assert.strictEqual(els.onboardAiModel.value, "my-own-finetune");

  // A cloud provider with no key shows a hint and makes no call
  const before = calls.length;
  els.onboardAiProvider.value = "anthropic";
  syncOnboardingStep2UI(false);
  assert.strictEqual(els.onboardAiModel.value, "claude-opus-5-6");
  await refreshModelSurface("onboard", { force: true });
  assert.strictEqual(calls.length, before);
  assert.strictEqual(els.onboardModelDiscoveryStatus.textContent, MODEL_KEY_HINT);
  assert.strictEqual(els.btnOnboardRefreshModels.style.display, "inline-flex");

  // With a typed key the Tab 2 refresh POSTs it (never in the URL) along with a custom endpoint
  els.cadAiProvider.value = "anthropic";
  els.cadAiApiKey.value = " sk-test ";
  els.cadAiBaseUrl.value = "https://proxy.example.com";
  els.cadAiModel.value = "claude-opus-6-0";
  cadConnectorFormDirty = true;
  reply = answer({
    ok: true, provider: "anthropic", live: true, cached: false, warning: XSS,
    models: [{ id: "claude-opus-6-0", label: "Claude Opus 6.0", source: "live" }, { id: "claude-haiku-6-0", label: "", source: "live" }],
  });
  await refreshModelSurface("cad", { force: true });
  reply = null;
  assert.deepStrictEqual(calls.at(-1), ["POST", "/api/cad-agent/models",
    { ai_provider: "anthropic", base_url: "https://proxy.example.com", api_key: "sk-test", refresh: true }]);
  assert.strictEqual(els.cadAiModel.value, "claude-opus-6-0");
  assert.deepStrictEqual(values("cadAiModelList"), ["claude-opus-6-0", "claude-haiku-6-0", "claude-opus-5-6", "opus"]);
  assert.deepStrictEqual(texts("cadAiModelList"), ["Claude Opus 6.0", "Claude Haiku 6.0", "Claude Opus 5.6", "Opus (Always Latest)"]);
  assert.strictEqual(els.cadLocalDiscoveryStatus.textContent, `Live · 2 models from Anthropic API · ⚠ ${XSS}`);
  assert.strictEqual(els.cadLocalDiscoveryStatus.style.display, "block");

  // Providers without live discovery hide the button and status
  els.cadAiProvider.value = "claude_code";
  renderModelSurface("cad");
  assert.strictEqual(els.btnDetectLocalModels.style.display, "none");
  assert.strictEqual(els.cadLocalDiscoveryStatus.style.display, "none");
  // Before status loads, only external_agent hides it
  const saved = cadAgentStatus;
  cadAgentStatus = null;
  assert.deepStrictEqual(["ollama", "openai", "t3_code", "claude_code", "external_agent"].map(providerSupportsDiscovery), [true, true, true, true, false]);
  cadAgentStatus = saved;

  // A slow answer for the old provider is dropped once the user switched
  els.cadAiProvider.value = "t3_code";
  els.cadAiApiKey.value = "";
  els.cadAiBaseUrl.value = "";
  const slow = refreshModelSurface("cad", { force: true });
  els.cadAiProvider.value = "claude_code";
  renderModelSurface("cad");
  pending.shift()(answer({ ok: true, live: true, models: [{ id: "stale-model", source: "live" }] }));
  await slow;
  assert.ok(!values("cadAiModelList").includes("stale-model"));
  assert.strictEqual(els.cadLocalDiscoveryStatus.style.display, "none");
  // Two plain asks at once share one request
  const callsBefore = calls.length;
  const askA = fetchProviderModels("llamacpp_vllm");
  const askB = fetchProviderModels("llamacpp_vllm");
  assert.strictEqual(calls.length, callsBefore + 1);
  pending.shift()(answer({ ok: true, live: true, models: [{ id: "local-model", source: "live" }] }));
  assert.strictEqual(await askA, await askB);
  assert.strictEqual(await fetchProviderModels("llamacpp_vllm"), await askA);
  assert.strictEqual(calls.length, callsBefore + 1);
  // Two forced requests for one provider: the older answer never overwrites the newer one
  const older = fetchProviderModels("lmstudio", { force: true });
  const newer = fetchProviderModels("lmstudio", { force: true });
  pending.shift()(answer({ ok: true, live: true, models: [{ id: "old-model", source: "live" }] }));
  pending.shift()(answer({ ok: true, live: true, models: [{ id: "new-model", source: "live" }] }));
  await Promise.all([older, newer]);
  assert.deepStrictEqual(providerModelsCache.lmstudio.items.map((m) => m.id), ["new-model"]);

  // An empty, untouched field takes the provider default after loading; failures say so in text
  cadConnectorFormDirty = false;
  els.cadAiProvider.value = "openrouter";
  els.cadAiModel.value = "";
  els.cadAiApiKey.value = "k";
  reply = answer({ ok: true, live: false, needs_api_key: true, models: [{ id: "openai/gpt-5.4", source: "fallback" }] });
  await refreshModelSurface("cad");
  assert.strictEqual(els.cadAiModel.value, "openai/gpt-5.4");
  assert.strictEqual(els.cadLocalDiscoveryStatus.textContent, MODEL_KEY_HINT);
  reply = answer({ detail: XSS }, 502);
  await refreshModelSurface("cad", { force: true });
  assert.strictEqual(els.cadLocalDiscoveryStatus.textContent, `Couldn't load models (${XSS}) · Type any model ID`);
  reply = null;

  // Connection tests merge every model list they return
  assert.strictEqual(mergeTestConnectionModels("ollama", {}), false);
  assert.ok(mergeTestConnectionModels("ollama", {
    model_items: [{ id: "llama4:8b", label: "Llama 4 8B", source: "live" }],
    available_models: ["qwen3-coder:30b"], installed_models: ["llama4:8b", "gemma4"],
  }));
  assert.deepStrictEqual(providerModelsCache.ollama.items.map((m) => [m.id, m.label]),
    [["llama4:8b", "Llama 4 8B"], ["qwen3-coder:30b", ""], ["gemma4", ""]]);
  assert.strictEqual(providerModelsCache.ollama.live, true);
  assert.strictEqual(defaultModelFor("ollama"), "llama4:8b");
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_model_picker_never_sends_a_key_to_another_provider_or_host() -> None:
    app_js = APP_JS.read_text(encoding="utf-8")
    block = re.search(r"    const MODEL_SURFACES = \{.*?(?=    let cachedLocalModels = null;)", app_js, re.S)
    sync = _extract_js_function(app_js, "syncOnboardingStep2UI")
    cad_change = re.search(
        r'    document\.getElementById\("cadAiProvider"\)\.addEventListener\("change", \(\) => \{.*?\n    \}\);\n', app_js, re.S
    )
    ob_change = re.search(
        r'    document\.getElementById\("onboardAiProvider"\)\?\.addEventListener\("change", \(\) => \{.*?\n    \}\);\n',
        app_js,
        re.S,
    )
    guards = re.search(
        r'    \["input", "change"\]\.forEach\(type => \{\n      document\.getElementById\("cadAiModel"\).*?\n    \}\);\n', app_js, re.S
    )
    assert block and cad_change and ob_change and guards
    assert "clearTypedKey(\"cad\")" in cad_change.group(0) and "clearTypedKey(\"onboard\")" in ob_change.group(0)
    # Save and connection tests only ever send a key for a cloud provider too
    assert app_js.count('const apiKey = typedCloudKey("cad", payload.ai_provider);') == 2
    assert app_js.count('const apiKey = typedCloudKey("onboard", provider);') == 2
    _run_node_esm(_MODEL_PICKER_PRELUDE + block.group(0) + "\n" + sync + r"""
const renderCadAdapters = () => {};
function syncCadProviderFields(fromStatus = false) {
  if (!fromStatus) els.cadAiBaseUrl.value = providerMeta(els.cadAiProvider.value)?.default_base_url || "";
  renderModelSurface("cad");
}
""" + cad_change.group(0) + ob_change.group(0) + guards.group(0) + r"""
const flush = () => new Promise((r) => setTimeout(r, 0));
const values = (id) => els[id].children.map((c) => c.value);
const typeKey = (id, value) => { els[id].value = value; els[id].on.input?.(); };
const pick = (id, value) => { els[id].value = value; els[id].on.change(); };
const sentKeys = () => calls.map((c) => c[2]?.api_key).filter(Boolean);
const live = (ids) => answer({ ok: true, live: true, models: ids.map((id) => ({ id, source: "live" })) });
(async () => {
  // Tab 2: a key typed for OpenAI goes to OpenAI only
  pick("cadAiProvider", "openai");
  assert.strictEqual(els.cadAiBaseUrl.value, "https://api.openai.com/v1");
  typeKey("cadAiApiKey", "sk-openai");
  reply = live(["gpt-5.4-draft"]);
  await refreshModelSurface("cad", { force: true });
  assert.deepStrictEqual(calls.at(-1), ["POST", "/api/cad-agent/models", { ai_provider: "openai", api_key: "sk-openai", refresh: true }]);

  // Switching to Anthropic drops it: nothing is sent, the no-key hint shows
  let before = calls.length;
  pick("cadAiProvider", "anthropic");
  assert.strictEqual(els.cadAiApiKey.value, "");
  await refreshModelSurface("cad", { force: true });
  assert.strictEqual(calls.length, before);
  assert.strictEqual(els.cadLocalDiscoveryStatus.textContent, MODEL_KEY_HINT);

  // Switching to LM Studio drops it too, and a leftover in the hidden field is never read
  typeKey("cadAiApiKey", "sk-anthropic");
  pick("cadAiProvider", "lmstudio");
  assert.strictEqual(els.cadAiApiKey.value, "");
  els.cadAiApiKey.value = "sk-hidden-leftover";
  reply = live(["qwen3-coder"]);
  await refreshModelSurface("cad", { force: true });
  assert.deepStrictEqual(calls.at(-1), ["GET", "/api/cad-agent/models?provider=lmstudio&refresh=1", null]);
  assert.deepStrictEqual(sentKeys(), ["sk-openai"]);

  // Onboarding: same rules
  els.onboardAiProvider.value = "openai";
  syncOnboardingStep2UI(false);
  typeKey("onboardAiApiKey", "sk-ob-openai");
  pick("onboardAiProvider", "lmstudio");
  await flush();
  assert.strictEqual(els.onboardAiApiKey.value, "");
  els.onboardAiApiKey.value = "sk-ob-hidden";
  await refreshModelSurface("onboard", { force: true });
  assert.deepStrictEqual(calls.at(-1)[0], "GET");
  typeKey("onboardAiApiKey", "sk-ob-openai");
  pick("onboardAiProvider", "anthropic");
  await flush();
  assert.strictEqual(els.onboardAiApiKey.value, "");
  assert.deepStrictEqual(sentKeys(), ["sk-openai"]);
  reply = null;

  // Tab 2: a new path on the same host keeps the key, a different host clears it
  pick("cadAiProvider", "openai");
  typeKey("cadAiApiKey", "sk-openai-2");
  typeKey("cadAiBaseUrl", "https://api.openai.com/v2");
  assert.strictEqual(els.cadAiApiKey.value, "sk-openai-2");
  typeKey("cadAiBaseUrl", "https://evil.example.com/v1");
  assert.strictEqual(els.cadAiApiKey.value, "");
  assert.strictEqual(els.cadLocalDiscoveryStatus.textContent, MODEL_KEY_HINT);
  // A key with no known host (filled in without typing) is cleared on any endpoint edit
  els.cadAiApiKey.value = "sk-autofill";
  delete els.cadAiApiKey.dataset.origin;
  els.cadAiBaseUrl.on.change();
  assert.strictEqual(els.cadAiApiKey.value, "");

  // Draft key lists stay apart from the saved-config list
  cadAgentStatus.config = { ...cadAgentStatus.config, ai_provider: "openai", api_key_configured: true, base_url: "https://api.openai.com/v1" };
  els.cadAiBaseUrl.value = "https://api.openai.com/v1";
  reply = live(["gpt-saved"]);
  await refreshModelSurface("cad", { force: true });
  assert.deepStrictEqual(calls.at(-1)[0], "GET");
  typeKey("cadAiApiKey", "sk-draft");
  reply = live(["gpt-draft-only"]);
  await refreshModelSurface("cad", { force: true });
  assert.deepStrictEqual(providerModelsCache.openai.items.map((m) => m.id), ["gpt-saved"]);
  assert.deepStrictEqual(providerModelsCache["openai::"].items.map((m) => m.id), ["gpt-draft-only"]);
  assert.ok(values("cadAiModelList").includes("gpt-draft-only"));
  els.cadAiApiKey.value = "";
  renderModelSurface("cad");
  assert.ok(values("cadAiModelList").includes("gpt-saved") && !values("cadAiModelList").includes("gpt-draft-only"));
  // A plain (non-forced) ask is answered from the saved-config list, never the draft one
  const callsNow = calls.length;
  assert.deepStrictEqual((await fetchProviderModels("openai")).items.map((m) => m.id), ["gpt-saved"]);
  assert.strictEqual(calls.length, callsNow);
  // Connection-test results land in the slot that test used
  assert.ok(mergeTestConnectionModels("openai", { available_models: ["gpt-test-draft"] }, modelCacheKey("openai", { apiKey: "k" })));
  assert.ok(!providerModelsCache.openai.items.some((m) => m.id === "gpt-test-draft"));
  reply = null;

  // Leaving a provider mid-load never leaves "Fetching…" behind
  pick("cadAiProvider", "t3_code");
  await flush();
  assert.strictEqual(modelSurfaceLoading.cad, "t3_code");
  assert.strictEqual(els.cadLocalDiscoveryStatus.textContent, "Fetching models from T3 Code…");
  pick("cadAiProvider", "claude_code");
  assert.strictEqual(modelSurfaceLoading.cad, "");
  pending.shift()(live(["antigravity:gemini-5"]));
  await flush();
  pick("cadAiProvider", "t3_code");
  await flush();
  assert.strictEqual(modelSurfaceLoading.cad, "");
  assert.ok(els.cadLocalDiscoveryStatus.textContent.startsWith("Live · "), els.cadLocalDiscoveryStatus.textContent);
  // A provider set in code (as saved-config hydration does) clears the load on the next early return
  delete providerModelsCache.t3_code;
  const pendingLoad = refreshModelSurface("cad", { force: true });
  assert.strictEqual(modelSurfaceLoading.cad, "t3_code");
  els.cadAiProvider.value = "anthropic";
  await refreshModelSurface("cad");
  assert.strictEqual(modelSurfaceLoading.cad, "");
  pending.shift()(live(["antigravity:gemini-5"]));
  await pendingLoad;
  els.cadAiProvider.value = "t3_code";
  renderModelSurface("cad");
  assert.ok(!els.cadLocalDiscoveryStatus.textContent.startsWith("Fetching"), els.cadLocalDiscoveryStatus.textContent);
  // Same for onboarding, and for an early return while another load is out
  els.onboardAiProvider.value = "t3_code";
  delete providerModelsCache.t3_code;
  const slow = refreshModelSurface("onboard", { force: true });
  assert.strictEqual(modelSurfaceLoading.onboard, "t3_code");
  pick("onboardAiProvider", "anthropic");
  await flush();
  assert.strictEqual(modelSurfaceLoading.onboard, "");
  pending.shift()(live(["late"]));
  await slow;
  assert.strictEqual(els.onboardModelDiscoveryStatus.textContent, MODEL_KEY_HINT);
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_onboarding_next_clears_typed_api_key_after_save() -> None:
    app_js = APP_JS.read_text(encoding="utf-8")
    m = re.search(r'    document\.getElementById\("btnOnboardNext"\)\.addEventListener\(.*?\n    \}\)\);\n', app_js, re.S)
    assert m, "btnOnboardNext handler not found"
    body = m.group(0)
    assert "clearTypedKey(\"onboard\")" in body
    assert body.index('postSettings("/api/cad-agent/config", cfgBody)') < body.index('clearTypedKey("onboard")') < body.index("await fetchCadAgentStatus();")


def test_model_combobox_lists_every_model_and_filters_as_you_type() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    for inp, toggle, menu in (
        ("cadAiModel", "btnCadModelMenu", "cadAiModelMenu"),
        ("onboardAiModel", "btnOnboardModelMenu", "onboardAiModelMenu"),
    ):
        tag = re.search(rf'<input id="{inp}"[^>]*>', html).group(0)
        assert " list=" not in tag  # Chrome's datalist popup only shows matches for what is already typed
        assert 'role="combobox"' in tag and f'aria-controls="{menu}"' in tag
        assert re.search(rf'<button type="button" id="{toggle}" class="model-combo-toggle"[^>]*>▾</button>', html)
        assert f'<div id="{menu}" class="model-menu" role="listbox"' in html
    assert re.search(r"\.model-menu \{\s*position: fixed; z-index: 200;", html)  # above the setup dialog (100)
    assert 'initModelCombobox("cad");' in app_js and 'initModelCombobox("onboard");' in app_js

    block = re.search(r"    const MODEL_SURFACES = \{.*?(?=    let cachedLocalModels = null;)", app_js, re.S)
    assert block and "innerHTML" not in block.group(0)
    _run_node_esm(_MODEL_PICKER_PRELUDE + block.group(0) + r"""
const docListeners = {};
document.body = makeEl("body");
document.body.appendChild = function (kid) { this.children.push(kid); kid.parentElement = this; };
document.addEventListener = (type, fn) => { docListeners[type] = fn; };
document.activeElement = null;
const window = { innerHeight: 900, innerWidth: 1280, addEventListener() {} };
for (const id of ["cadAiModel", "onboardAiModel"]) {
  els[id].parentElement = { getBoundingClientRect: () => ({ top: 300, bottom: 336, left: 100, width: 420 }) };
  els[id].focus = function () { document.activeElement = this; this.on.focus?.(); };
}
for (const id of ["cadAiModelMenu", "onboardAiModelMenu", "btnCadModelMenu", "btnOnboardModelMenu"]) {
  els[id].contains = function (t) { return t === this || this.children.some((c) => c === t || c.children.includes(t)); };
}
const key = (surface, k) => {
  const e = { key: k, prevented: false, stopped: false, preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
  els[MODEL_SURFACES[surface].input].on.keydown(e);
  return e;
};
const rows = (menuId) => els[menuId].children.filter((r) => r.attrs.role === "option");
const labels = (menuId) => rows(menuId).map((r) => r.children[0].textContent);

cadAgentStatus.providers.find((p) => p.id === "anthropic").models = ["claude-opus-5-6", "opus", "claude-haiku-4-5"];
providerModelsCache.anthropic = {
  items: normalizeModelItems([
    { id: "claude-opus-5-6", label: "Claude Opus 5.6", source: "live" },
    { id: "claude-sonnet-5-6", label: "", source: "live" },
    { id: "evil", label: XSS, source: "live" },
    { id: "opus", label: "", source: "alias" },
  ]),
  live: true, cached: false, note: "", warning: "", needsApiKey: false,
};

// Quick picks keep aliases and defaults when only a few live models came back
const picks = modelChipPicks("anthropic", "", modelChoicesFor("anthropic")).map((c) => c.id);
assert.deepStrictEqual(picks, ["claude-opus-5-6", "claude-sonnet-5-6", "evil", "opus", "claude-haiku-4-5"]);
assert.strictEqual(modelChipPicks("anthropic", "x", modelChoicesFor("anthropic")).length, 6);

els.cadAiProvider.value = "anthropic";
els.cadAiModel.value = "opus";
initModelCombobox("cad");
assert.strictEqual(els.cadAiModelMenu.parentElement, document.body);  // not clipped by the panel

// ▾ lists every model even though "opus" is already typed
els.btnCadModelMenu.on.click();
assert.strictEqual(els.cadAiModelMenu.hidden, false);
assert.strictEqual(els.cadAiModel.attrs["aria-expanded"], "true");
assert.deepStrictEqual(labels("cadAiModelMenu"), ["Claude Opus 5.6", "Claude Sonnet 5.6", XSS, "Opus (Always Latest)", "Claude Haiku 4.5"]);
assert.deepStrictEqual(rows("cadAiModelMenu").map((r) => r.children.at(-1).textContent), ["Live", "Live", "Live", "Latest", "claude-haiku-4-5"]);
assert.strictEqual(rows("cadAiModelMenu")[3].attrs["aria-selected"], "true");
assert.strictEqual(rows("cadAiModelMenu")[0].children[1].textContent, "claude-opus-5-6");  // the raw id under the name
assert.strictEqual(els.cadAiModelMenu.style.top, "340px");
assert.strictEqual(els.cadAiModelMenu.style.width, "420px");
// ▾ again closes it
els.btnCadModelMenu.on.click();
assert.strictEqual(els.cadAiModelMenu.hidden, true);

// Typing filters by id or name; an unlisted id is offered as-is
els.cadAiModel.focus();
assert.strictEqual(labels("cadAiModelMenu").length, 5);
els.cadAiModel.value = "5.6";
els.cadAiModel.on.input();
assert.deepStrictEqual(labels("cadAiModelMenu"), ["Claude Opus 5.6", "Claude Sonnet 5.6", "Use custom model: 5.6"]);
assert.ok(rows("cadAiModelMenu").at(-1).className.includes("custom"));
cadConnectorFormDirty = false;
assert.ok(key("cad", "ArrowDown").prevented);
assert.ok(rows("cadAiModelMenu")[0].className.includes("active"));
assert.strictEqual(els.cadAiModel.attrs["aria-activedescendant"], "cadAiModelMenu-opt-0");
assert.ok(key("cad", "Enter").prevented);
assert.deepStrictEqual([els.cadAiModel.value, els.cadAiModelMenu.hidden, cadConnectorFormDirty], ["claude-opus-5-6", true, true]);

// Mouse pick, brand-new ids, Escape and outside clicks
els.cadAiModel.value = "claude-opus-9-9";
els.cadAiModel.on.input();
assert.deepStrictEqual(labels("cadAiModelMenu").at(-1), "Use custom model: claude-opus-9-9");
assert.strictEqual(els.cadAiModelMenu.children[0].textContent, "No listed model matches");
const down = { prevented: false, preventDefault() { this.prevented = true; } };
rows("cadAiModelMenu").at(-1).on.mousedown(down);
assert.deepStrictEqual([down.prevented, els.cadAiModel.value, els.cadAiModelMenu.hidden], [true, "claude-opus-9-9", true]);
els.cadAiModel.on.focus();
key("cad", "ArrowDown"); key("cad", "ArrowDown"); key("cad", "ArrowUp");
assert.ok(rows("cadAiModelMenu")[0].className.includes("active"));
const esc = key("cad", "Escape");
assert.deepStrictEqual([esc.prevented, esc.stopped, els.cadAiModelMenu.hidden], [true, true, true]);  // the dialog stays open
assert.strictEqual(key("cad", "Escape").stopped, false);  // a closed menu lets Escape through
els.cadAiModel.on.focus();
docListeners.mousedown({ target: rows("cadAiModelMenu")[0] });
assert.strictEqual(els.cadAiModelMenu.hidden, false);
docListeners.mousedown({ target: makeEl("elsewhere") });
assert.strictEqual(els.cadAiModelMenu.hidden, true);
els.cadAiModel.on.focus();
els.cadAiModel.on.blur();
assert.strictEqual(els.cadAiModelMenu.hidden, true);

// An open menu picks up a freshly loaded list
els.cadAiModel.on.focus();
providerModelsCache.anthropic.items.push(...normalizeModelItems([{ id: "claude-opus-6-0", source: "live" }]));
renderModelSurface("cad");
assert.ok(labels("cadAiModelMenu").includes("Claude Opus 6.0"));

// Near the bottom of the window the menu opens upward
els.cadAiModel.parentElement = { getBoundingClientRect: () => ({ top: 760, bottom: 796, left: 100, width: 420 }) };
els.cadAiModel.on.focus();
assert.deepStrictEqual([els.cadAiModelMenu.style.top, els.cadAiModelMenu.style.bottom], ["", "144px"]);

// Onboarding: same combobox
els.onboardAiProvider.value = "anthropic";
els.onboardAiModel.value = "opus";
initModelCombobox("onboard");
els.onboardAiModel.on.focus();
assert.strictEqual(els.onboardAiModelMenu.hidden, false);
assert.ok(labels("onboardAiModelMenu").includes("Claude Opus 5.6") && labels("onboardAiModelMenu").length >= 5);
els.onboardAiModel.value = "5.6";
els.onboardAiModel.on.input();
const pick = rows("onboardAiModelMenu").find((r) => r.children[1]?.textContent === "claude-opus-5-6");
pick.on.mousedown({ preventDefault() {} });
assert.strictEqual(els.onboardAiModel.value, "claude-opus-5-6");
""")


def test_3d_viewport_uses_shadow_free_camera_lighting() -> None:
    vp_js = VIEWPORT3D_JS.read_text(encoding="utf-8")
    viewport = _extract_js_function(vp_js, "createOrbit3DViewport")
    assert "renderer.toneMapping = THREE.NeutralToneMapping ?? THREE.ACESFilmicToneMapping;" in viewport
    assert "renderer.toneMappingExposure = 1.05;" in viewport
    assert "new THREE.HemisphereLight(0xf8fafc, 0xdbeafe, 0.95)" in viewport
    for light in ("camKey", "camFill", "camRim"):
        assert f"{light}.target.position.set(0, 0, 0);" in viewport
    assert "camera.add(camKey, camKey.target, camFill, camFill.target, camRim, camRim.target);" in viewport
    assert "scene.add(camera, grid, measureGroup, hemi, ambient);" in viewport
    assert "dir1" not in viewport and "dir2" not in viewport
    assert "castShadow" not in viewport and "shadowMap.enabled = true" not in viewport
    # One matte-satin surface for the model and the edit preview
    assert "const MESH_SURFACE = { metalness: 0.04, roughness: 0.58 };" in vp_js
    assert "metalness: 0.14" not in viewport
    assert "const surface = MESH_SURFACE;" in viewport
    assert "new THREE.MeshStandardMaterial({ ...MESH_SURFACE, color: meshColor })" in viewport


def test_cad_handoff_card_says_why_nothing_is_running_and_what_to_do() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    cards_js = CAD_CARDS_JS.read_text(encoding="utf-8")
    # Layout: run notice right above the Run button; handoff card right below the live banner
    assert html.index('id="cadRunExecNotice"') < html.index('id="btnRunCadAgent"')
    assert html.index('id="cadLiveBanner"') < html.index('id="cadHandoffCard"') < html.index('id="cadAnalysisSummary"')
    assert '<div id="cadLiveTelemetry" class="cad-live-telemetry" hidden></div>' in html
    assert "WAITING FOR AGENT" not in html and "WAITING FOR AGENT" not in app_js and "WAITING FOR AGENT" not in cards_js

    detail = _extract_js_function(app_js, "renderCadJobDetail")
    for call in ("cadJobBadge(job)", "renderCadLiveBanner(job);", "const handoffCommand = renderCadHandoffCard(job);"):
        assert call in detail
    # The T3 box doesn't repeat a command the handoff card already shows
    assert 'const t3Command = job.t3_command && job.t3_command.trim() !== handoffCommand ? job.t3_command : "";' in detail
    assert "if (t3Command || job.thread_link || job.thread_id)" in detail and "codeEl.textContent = t3Command;" in detail
    reset = _extract_js_function(app_js, "resetCadJobPanel")
    assert "stopCadLiveTicker();" in reset and "renderCadHandoffCard(null);" in reset

    block = re.search(r"    function cadAgentName\(provId\) \{.*?(?=    function renderCadJobDetail\(job\) \{)", app_js, re.S)
    assert block and ".innerHTML" not in block.group(0) and ".innerHTML" not in cards_js
    fns = "\n".join(
        _extract_js_function(app_js, name)
        for name in ("cadJobStlUrl", "getCadContinuationTarget", "grantLocalAgentExecConsent")
    )
    _run_node_esm(f"""
import {{ createRequire }} from "module";
import {{
  LOCAL_AGENT_PROVIDERS, CAD_AGENT_NAMES, CAD_HANDOFF_REASONS, CAD_ACTIVE_STATUSES,
  CAD_STILL_RUNNING_AFTER_S, CAD_USAGE_LIMIT_RE, CAD_RESUME_FALLBACK_PROVIDERS,
  extStatusBadgeClass, isCadUsageLimitPaused,
  cadHandoffReason as cadHandoffReasonCore,
  isUnstartedCadJob as isUnstartedCadJobCore,
  isCadJobLive,
  cadJobBadge as cadJobBadgeCore,
  rankResumeAlternateModels, resolveCadFailureGuidance, createResumeSwitcher,
}} from {CAD_CARDS_JS.as_uri()!r};
import {{ getCadContinuationTarget as getCadContinuationTargetCore }} from {CAD_CONTEXT_JS.as_uri()!r};
const require = createRequire(import.meta.url);
""" + r"""
const assert = require("assert");
const makeEl = (id = "") => {
  const el = {
    id, value: "", style: {}, dataset: {}, children: [], textContent: "", className: "", hidden: false, disabled: false, on: {},
    addEventListener(type, fn) { this.on[type] = fn; },
    replaceChildren(...kids) { this.children = kids; },
    appendChild(kid) { this.children.push(kid); },
  };
  el.classList = {
    add: (c) => { if (!el.className.split(" ").includes(c)) el.className = `${el.className} ${c}`.trim(); },
    remove: (c) => { el.className = el.className.split(" ").filter((x) => x && x !== c).join(" "); },
    contains: (c) => el.className.split(" ").includes(c),
  };
  return el;
};
const els = new Proxy({}, { get: (store, id) => (store[id] ??= makeEl(id)) });
const document = { getElementById: (id) => els[id], createElement: () => makeEl() };
globalThis.document = document;
let now = 1_000_000;
Date.now = () => now;
const timers = { set: [], cleared: [] };
const setInterval = (fn, ms) => { timers.set.push({ fn, ms }); return timers.set.length; };
const clearInterval = (id) => { timers.cleared.push(id); };
const toasts = [], clipboard = [], calls = [];
const showToast = (title, body, tone) => toasts.push([title, tone]);
async function copyTextToClipboard(text, okTitle, okBody = "") {
  await navigator.clipboard.writeText(String(text));
  showToast(okTitle, okBody, "ok");
  return true;
}
Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: async (t) => { clipboard.push(t); } } }, configurable: true });
let answer = true, consentReply = { ok: true }, serverTurnsOn = true, runs = 0;
const window = { confirm: () => { calls.push(["confirm"]); return answer; } };
globalThis.window = window;
const fetch = async (url, opts = {}) => {
  calls.push([opts.method || "GET", url]);
  if (url === "/api/cad-agent/execution-consent") return { ...consentReply, status: consentReply.ok ? 200 : 500, statusText: "x", json: async () => ({ detail: "nope" }) };
  if (url.includes("/artifacts/mcp.json")) return { ok: true, text: async () => '{"mcpServers":{"orbitscan":{}}}' };
  return { ok: true, json: async () => ({ mcp_json_text: '{"from":"config"}' }) };
};
globalThis.fetch = fetch;
const projectFetch = fetch;
const modelChoicesFor = () => [];
const fetchProviderModels = async () => ({ items: [] });
const providerNeedsKey = () => false;
const handleCadAgentForbidden = () => false;
const pollCadAgentJob = () => {};
const acceptedCad = () => false;
let cadAgentStatus = { code_exec_enabled: false, code_exec_source: "default" };
let cadConnectorFormDirty = false, cadContinuationMode = "continue", cadContinuationUserPicked = false;
let selectedCadAdapter = "solidcraft", currentSession = null, activeCadJobObj = null;
const providerMeta = () => null;
const withButtonBusy = async (_btn, _label, fn) => fn();
const _captureConnectorDraftState = () => ({}), _restoreConnectorDraftState = () => {};
const fetchCadAgentStatus = async () => { cadAgentStatus = { ...cadAgentStatus, code_exec_enabled: serverTurnsOn }; };
const syncCadContinuationBar = () => {};
els.btnRunCadAgent.click = () => { runs++; };
""" + fns + "\n" + block.group(0) + r"""
const XSS = "<img src=x onerror=alert(1)>";
const action = (id) => els.cadHandoffActions.children.find((b) => b.id === id);
const press = (id) => action(id).on.click({ currentTarget: action(id) });
(async () => {
  // 1. Claude Code held back by the consent switch (the reason the server sent)
  const held = { id: "j1", status: "handoff_ready", handoff_reason: "exec_consent_required", ai_provider: "claude_code",
                 cli_command: `claude -p --mcp-config job/mcp.json -- "Rebuild ${XSS}"` };
  assert.strictEqual(renderCadHandoffCard(held), held.cli_command);
  assert.strictEqual(els.cadHandoffCard.hidden, false);
  assert.deepStrictEqual([els.cadHandoffBadge.textContent, els.cadHandoffBadge.className], ["NOT STARTED (CONSENT NEEDED)", "badge b-warn"]);
  assert.deepStrictEqual(cadJobBadge(held), { cls: "b-warn", text: "NOT STARTED (CONSENT NEEDED)" });
  assert.strictEqual(els.cadHandoffTitle.textContent, "Claude Code was not started");
  assert.ok(/prepared the workspace for Claude Code \(mcp\.json, your scan photos and the instructions\) but did not launch it/.test(els.cadHandoffText.textContent));
  assert.ok(els.cadHandoffText.textContent.includes("off by default"));
  assert.deepStrictEqual(els.cadHandoffActions.children.map((b) => b.textContent), ["✓ Allow Local Execution & Run Now", "Copy CLI Command"]);
  assert.strictEqual(action("btnHandoffRunNow").disabled, false);
  assert.deepStrictEqual([els.cadHandoffCommand.textContent, els.cadHandoffCommand.hidden], [held.cli_command, false]);
  await press("btnHandoffCopyCmd");
  assert.deepStrictEqual([clipboard.at(-1), toasts.at(-1)], [held.cli_command, ["Copied CLI command", "ok"]]);

  // Same answer for older jobs that don't say why, when it must be the consent switch
  const legacy = { id: "j2", status: "handoff_ready", ai_provider: "opencode" };
  assert.strictEqual(cadHandoffReason(legacy), "exec_consent_required");
  assert.strictEqual(cadJobBadge(legacy).text, "NOT STARTED (CONSENT NEEDED)");
  assert.strictEqual(cadHandoffReason({ ...legacy, ai_provider: "t3_code" }), "exec_consent_required");
  assert.strictEqual(cadHandoffReason({ ...legacy, thread_id: "t-1" }), "external_mcp");
  assert.strictEqual(cadHandoffReason({ ...legacy, ai_provider: "external_agent" }), "external_mcp");
  assert.strictEqual(cadHandoffReason({ ...legacy, status: "waiting_for_agent" }), "external_mcp");
  cadAgentStatus.code_exec_enabled = true;
  assert.strictEqual(cadHandoffReason(legacy), "external_mcp");
  cadAgentStatus.code_exec_enabled = false;
  assert.strictEqual(cadHandoffReason({ ...legacy, status: "running" }), "");

  // 2. Run Now only after consent really went through, and as a fresh run (never "continue")
  answer = false;
  assert.strictEqual(await press("btnHandoffRunNow"), false);
  assert.strictEqual(runs, 0);
  answer = true; consentReply = { ok: false };
  assert.strictEqual(await allowExecAndRunNow(makeEl()), false);
  assert.deepStrictEqual([runs, toasts.at(-1)], [0, ["Could not enable local execution", "error"]]);
  consentReply = { ok: true }; serverTurnsOn = false;
  assert.strictEqual(await allowExecAndRunNow(makeEl()), false);  // the server said OK but local runs are still off
  assert.strictEqual(runs, 0);
  serverTurnsOn = true;
  assert.strictEqual(await press("btnHandoffRunNow"), true);
  assert.deepStrictEqual([runs, cadContinuationMode, cadAgentStatus.code_exec_enabled], [1, "fresh", true]);
  // Once allowed, the same card just offers to run it
  renderCadHandoffCard(held);
  assert.strictEqual(action("btnHandoffRunNow").textContent, "▶ Run Now");
  assert.ok(els.cadHandoffText.textContent.endsWith("so you can start it here."));

  // 3. Locked off on this Mac: the button is disabled and says why; consent is never even asked
  cadAgentStatus = { code_exec_enabled: false, code_exec_source: "env_disabled" };
  renderCadHandoffCard(held);
  assert.strictEqual(action("btnHandoffRunNow").disabled, true);
  assert.ok(els.cadHandoffNote.textContent.includes("ORBITSCAN_ALLOW_CAD_CODE_EXEC=0") && !els.cadHandoffNote.hidden);
  const confirmsBefore = calls.filter((c) => c[0] === "confirm").length;
  assert.strictEqual(await grantLocalAgentExecConsent(makeEl()), false);
  assert.strictEqual(calls.filter((c) => c[0] === "confirm").length, confirmsBefore);
  cadAgentStatus = { code_exec_enabled: false, code_exec_source: "default" };

  // 4. External MCP agent: copy this job's own mcp.json (same-origin only)
  const ext = { id: "j3", status: "waiting_for_agent", handoff_reason: "external_mcp", ai_provider: "external_agent",
                artifacts: [{ name: "mcp.json", url: "/api/cad-agent/jobs/j3/artifacts/mcp.json" }] };
  assert.strictEqual(renderCadHandoffCard(ext), "");
  assert.strictEqual(els.cadHandoffBadge.textContent, "WAITING FOR MCP AGENT");
  assert.strictEqual(cadJobBadge(ext).text, "WAITING FOR MCP AGENT");
  assert.deepStrictEqual(els.cadHandoffActions.children.map((b) => b.textContent), ["Copy mcp.json"]);
  assert.strictEqual(els.cadHandoffCommand.hidden, true);
  await press("btnHandoffCopyMcp");
  assert.deepStrictEqual([calls.at(-1), clipboard.at(-1)], [["GET", "/api/cad-agent/jobs/j3/artifacts/mcp.json"], '{"mcpServers":{"orbitscan":{}}}']);
  renderCadHandoffCard({ ...ext, artifacts: [{ name: "mcp.json", url: "https://evil.example.com/mcp.json" }] });
  await press("btnHandoffCopyMcp");
  assert.deepStrictEqual([calls.at(-1), clipboard.at(-1)], [["GET", "/api/cad-agent/mcp-config?cad_adapter=solidcraft"], '{"from":"config"}']);

  // 5. No STL, missing key, adapter needs MCP: the server's words (as text), or a plain fallback
  renderCadHandoffCard({ id: "j4", status: "handoff_ready", handoff_reason: "no_stl_output", handoff_detail: `Agent exited 0 ${XSS}` });
  assert.deepStrictEqual([els.cadHandoffBadge.textContent, els.cadHandoffBadge.className], ["NO STL GENERATED", "badge b-reject"]);
  assert.deepStrictEqual([els.cadHandoffText.textContent, els.cadHandoffDetail.hidden, els.cadHandoffActions.children.length], [`Agent exited 0 ${XSS}`, true, 0]);
  renderCadHandoffCard({ id: "j4", status: "handoff_ready", handoff_reason: "no_stl_output" });
  assert.ok(els.cadHandoffText.textContent.startsWith("The agent stopped without writing an STL"));
  renderCadHandoffCard({ id: "j5", status: "handoff_ready", handoff_reason: "missing_api_key", handoff_detail: "No key for OpenAI." });
  assert.deepStrictEqual([els.cadHandoffBadge.textContent, els.cadHandoffText.textContent], ["API KEY REQUIRED", "No key for OpenAI."]);
  renderCadHandoffCard({ id: "j6", status: "handoff_ready", handoff_reason: "adapter_requires_mcp" });
  assert.strictEqual(els.cadHandoffBadge.textContent, "MCP ADAPTER REQUIRED");
  // An explicit reason keeps its extra detail when the card has its own text
  renderCadHandoffCard({ ...held, handoff_detail: "Consent is off for this Mac." });
  assert.deepStrictEqual([els.cadHandoffDetail.textContent, els.cadHandoffDetail.hidden], ["Consent is off for this Mac.", false]);
  // A T3 job shows its t3 command once, here
  assert.strictEqual(renderCadHandoffCard({ id: "j7", status: "handoff_ready", ai_provider: "t3_code", t3_command: "t3 thread start --wait" }), "t3 thread start --wait");
  // Not waiting: hidden
  assert.strictEqual(renderCadHandoffCard({ id: "j8", status: "completed" }), "");
  assert.strictEqual(els.cadHandoffCard.hidden, true);
  renderCadHandoffCard(null);
  assert.strictEqual(els.cadHandoffCard.hidden, true);

  // 6. Run notice above the Run button
  const notice = (prov, status) => { cadAgentStatus = status; els.cadAiProvider.value = prov; syncCadRunExecNotice(); return els.cadRunExecNotice.hidden; };
  const off = { code_exec_enabled: false, code_exec_source: "default" };
  assert.deepStrictEqual(["claude_code", "opencode", "t3_code", "ollama", "openai", "external_agent"].map((p) => notice(p, off)),
    [false, false, false, true, true, true]);
  assert.strictEqual(els.cadExecModeHint.style.display, "block");  // the general hint is back for other providers
  notice("claude_code", off);
  assert.strictEqual(els.cadExecModeHint.style.display, "none");  // one consent button, not two
  assert.ok(els.cadRunExecNoticeText.textContent.startsWith("Claude Code won't start yet: local agent runs are off"));
  assert.deepStrictEqual([els.btnRunExecConsent.disabled, els.cadRunExecNoticeNote.hidden], [false, true]);
  assert.strictEqual(notice("claude_code", { code_exec_enabled: true, code_exec_source: "consent" }), true);
  assert.strictEqual(notice("opencode", { code_exec_enabled: false, code_exec_source: "env_disabled" }), false);
  assert.deepStrictEqual([els.btnRunExecConsent.disabled, els.cadRunExecNoticeNote.hidden], [true, false]);
  assert.strictEqual(els.cadRunExecNoticeNote.textContent, "Locked off on this Mac by ORBITSCAN_ALLOW_CAD_CODE_EXEC=0.");
  cadAgentStatus = off;

  // 7. A job that never ran doesn't turn the Run button into "Continue Refining CAD"
  const sess = { id: "s1" };
  assert.strictEqual(getCadContinuationTarget(sess, { ...held, scan_id: "s1" }), null);
  const empty = { id: "j9", scan_id: "s1", status: "handoff_ready", handoff_reason: "external_mcp", ai_provider: "external_agent" };
  assert.strictEqual(getCadContinuationTarget(sess, empty), null);
  assert.strictEqual(getCadContinuationTarget(sess, { ...empty, deviation: { grade: "B" } }).jobId, "j9");
  assert.strictEqual(getCadContinuationTarget(sess, { ...empty, artifacts: [{ name: "rebuilt_cad_mm.stl", url: "/x.stl" }] }).jobId, "j9");
  assert.strictEqual(getCadContinuationTarget(sess, { id: "j10", scan_id: "s1", status: "completed" }).jobId, "j10");
  // ...but the project's earlier accepted CAD is still there to continue
  const withCad = { id: "s1", cad_rebuild: { job_id: "old", promoted: true } };
  assert.strictEqual(getCadContinuationTarget(withCad, { ...held, scan_id: "s1" }).jobId, "old");

  // 8. Live banner: who is running, what it is doing, and a 1 s clock
  const running = { id: "r1", status: "running", stage: "generating_cad", ai_provider: "claude_code", elapsed_seconds: 65,
                    process_alive: true, agent_step_count: 12, workspace_file_count: 5, latest_tool: "mcp__orbitscan__slice_cross_sections",
                    last_activity_age_seconds: 4, latest_activity: "Slicing the scan" };
  assert.deepStrictEqual(cadJobBadge(running), { cls: "b-pass", text: "RUNNING LIVE" });
  renderCadLiveBanner(running);
  assert.ok(els.cadLiveBanner.classList.contains("show"));
  assert.strictEqual(els.cadLiveTitle.textContent, "Claude Code · Stage 2: AI Agent Rebuilding Parametric CAD…");
  assert.deepStrictEqual([els.cadLiveHeartbeat.textContent, els.cadLiveElapsed.textContent], ["RUNNING LIVE", "Elapsed 01:05"]);
  assert.strictEqual(els.cadLiveTelemetry.textContent, "● Process alive · 12 steps · 5 files · Tool: mcp__orbitscan__slice_cross_sections · output 4s ago");
  assert.strictEqual(els.cadLiveTelemetry.hidden, false);
  assert.deepStrictEqual(timers.set.map((t) => t.ms), [1000]);
  now += 17_000;
  timers.set[0].fn();
  assert.strictEqual(els.cadLiveElapsed.textContent, "Elapsed 01:22");
  assert.strictEqual(els.cadLiveTelemetry.textContent,
    "Still running (thinking/tool) · ● Process alive · 12 steps · 5 files · Tool: mcp__orbitscan__slice_cross_sections · last output 21s ago");
  renderCadLiveBanner({ ...running, elapsed_seconds: 81, last_activity_age_seconds: 1 });  // the next poll, rounded down
  assert.strictEqual(timers.set.length, 1);  // still one clock
  assert.strictEqual(els.cadLiveElapsed.textContent, "Elapsed 01:22");  // never ticks back
  assert.ok(els.cadLiveTelemetry.textContent.endsWith("output 1s ago"));
  renderCadLiveBanner({ ...running, elapsed_seconds: 3 });  // a restarted run resets for real
  assert.strictEqual(els.cadLiveElapsed.textContent, "Elapsed 00:03");
  renderCadLiveBanner({ ...running, ai_provider: "t3_code", stage: "deviation_audit" });
  assert.strictEqual(els.cadLiveTitle.textContent, "T3 Code · Stage 3: Running QA & Scan Deviation Audit…");
  // A queued job whose process is up counts as live too
  assert.strictEqual(cadJobBadge({ status: "queued", process_alive: true }).text, "RUNNING LIVE");
  assert.strictEqual(cadJobBadge({ status: "queued" }).text, "QUEUED");
  // Finished: the banner goes and the clock stops
  renderCadLiveBanner({ ...running, status: "completed" });
  assert.ok(!els.cadLiveBanner.classList.contains("show"));
  assert.deepStrictEqual([timers.cleared, cadLiveClock], [[1], null]);
  renderCadLiveBanner(running);
  stopCadLiveTicker();
  assert.deepStrictEqual(timers.cleared, [1, 2]);
  assert.deepStrictEqual(cadJobBadge({ status: "completed", promoted: false }), { cls: "b-reject", text: "QA HELD (FAIL)" });
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_cad_usage_limit_paused_card_model_switcher_and_resume() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    cards_js = CAD_CARDS_JS.read_text(encoding="utf-8")

    # 1. Static DOM / wiring checks
    assert html.index('id="cadHandoffCard"') < html.index('id="cadUsageLimitCard"') < html.index('id="cadAnalysisSummary"')
    assert "renderCadUsageLimitCard(null)" in _extract_js_function(app_js, "resetCadJobPanel")
    detail_src = _extract_js_function(app_js, "renderCadJobDetail")
    assert "renderCadUsageLimitCard(job)" in detail_src
    assert "Resumed (" in detail_src and "escHtml(String(resumeCount))" in detail_src
    assert "Resumed (" in cards_js and "escHtml(String(resumeCount))" in cards_js

    block = re.search(
        r"(    function cadAgentName\(provId\) \{.*?)    function renderCadJobDetail\(job\) \{",
        app_js,
        re.S,
    )
    assert block, "missing cadAgentName .. renderCadJobDetail block"
    assert ".innerHTML" not in block.group(1) and ".innerHTML" not in cards_js

    fns = "\n".join(
        _extract_js_function(app_js, name)
        for name in (
            "cadJobStlUrl",
            "getCadContinuationTarget",
            "renderCadStageTrack",
            "stopCadAgentJobPoll",
            "pollCadAgentJob",
            "selectCadAgentJob",
        )
    )

    _run_node_esm(f"""
import {{ createRequire }} from "module";
import {{
  LOCAL_AGENT_PROVIDERS, CAD_AGENT_NAMES, CAD_HANDOFF_REASONS, CAD_ACTIVE_STATUSES,
  CAD_STILL_RUNNING_AFTER_S, CAD_USAGE_LIMIT_RE, CAD_RESUME_FALLBACK_PROVIDERS,
  extStatusBadgeClass, isCadUsageLimitPaused,
  cadHandoffReason as cadHandoffReasonCore,
  isUnstartedCadJob as isUnstartedCadJobCore,
  isCadJobLive,
  cadJobBadge as cadJobBadgeCore,
  rankResumeAlternateModels, resolveCadFailureGuidance, createResumeSwitcher,
}} from {CAD_CARDS_JS.as_uri()!r};
import {{ getCadContinuationTarget as getCadContinuationTargetCore }} from {CAD_CONTEXT_JS.as_uri()!r};
const require = createRequire(import.meta.url);
""" + r"""
const assert = require("assert");
const makeEl = (tag = "div") => {
  const classes = new Set();
  const el = {
    tagName: tag.toUpperCase(),
    id: "",
    type: "",
    value: "",
    hidden: false,
    disabled: false,
    className: "",
    textContent: "",
    innerHTML: "",
    dataset: {},
    attrs: {},
    style: {},
    children: [],
    on: {},
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(type, fn) { this.on[type] = fn; },
    replaceChildren(...kids) { this.children = kids; },
    querySelectorAll() { return []; },
  };
  return el;
};

const els = {};
const stageNodes = Array.from({ length: 5 }, () => {
  const classes = new Set();
  return {
    get className() { return ["cad-stage-node", ...classes].join(" "); },
    set className(v) {
      classes.clear();
      String(v || "").split(/\s+/).filter(c => c && c !== "cad-stage-node").forEach(c => classes.add(c));
    },
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
    },
  };
});

const document = {
  getElementById: (id) => (els[id] ??= makeEl()),
  createElement: (tag) => makeEl(tag),
  querySelectorAll: (sel) => (sel === "#cadStageTrack .cad-stage-node" ? stageNodes : []),
};
globalThis.document = document;

let now = 1_700_000_000_000;
Date.now = () => now;
const intervals = { next: 1, active: [], cleared: [] };
const setInterval = (fn, ms) => { const id = intervals.next++; intervals.active.push({ id, fn, ms }); return id; };
const clearInterval = (id) => { intervals.cleared.push(id); };
const timeouts = { next: 100, set: [], cleared: [] };
const setTimeout = (fn, ms) => { const id = timeouts.next++; timeouts.set.push({ id, fn, ms }); return id; };
const clearTimeout = (id) => { timeouts.cleared.push(id); };

const toasts = [];
const showToast = (title, body, tone, duration) => toasts.push({ title, body, tone, duration });

let cadJobPollTimer = null;
let lastDisplayedCadJob = null;
let activeCadJobObj = null;
let currentSession = { id: "s1" };
let selectedCadPreviewViewName = null;
let viewerModelMode = "cad";
let selectedCadAdapter = "solidcraft";
let cadContinuationMode = "continue";
let cadContinuationUserPicked = false;
let cadAgentStatus = {
  code_exec_enabled: false,
  code_exec_source: "default",
  providers: [
    { id: "claude_code", name: "Claude Code CLI (Direct)" },
    { id: "opencode", name: "OpenCode CLI (Direct)" },
    { id: "t3_code", name: "T3 Code Harness" },
    { id: "ollama", name: "Ollama (Local)" },
    { id: "openai", name: "OpenAI" },
    { id: "external_agent", name: "External MCP Agent" },
  ],
};

const savedKeys = new Set();
const providerNeedsKey = (provId) => provId === "openai" && !savedKeys.has("openai");
const providerMeta = (id) => cadAgentStatus.providers.find(p => p.id === id) || null;
const formatModelLabel = (id, label) => label || id;
let mockModelChoices = {};
const modelChoicesFor = (provId) => mockModelChoices[provId] || [];
const fetchProviderModels = async (provId) => ({ items: mockModelChoices[provId] || [] });
const withButtonBusy = async (_btn, _label, fn) => fn();
const handleCadAgentForbidden = () => false;
const fetchCadAgentStatus = async () => {};
const refreshProject = async () => {};
const syncCadViewportFromSession = () => {};
const grantLocalAgentExecConsent = async () => false;
const syncCadContinuationBar = () => {};

const fetchCalls = [];
let mockFetchResponder = async () => ({ ok: true, json: async () => ({}) });
const projectFetch = async (url, init = {}) => {
  fetchCalls.push({ url, method: init.method || "GET", body: init.body ? JSON.parse(init.body) : undefined });
  return mockFetchResponder(url, init);
};
const fetch = projectFetch;

function renderCadJobDetail(job) {
  lastDisplayedCadJob = job;
  activeCadJobObj = job;
  renderCadStageTrack(job.stage, job.status, job);
  renderCadLiveBanner(job);
  renderCadHandoffCard(job);
  renderCadUsageLimitCard(job);
}

const flush = () => new Promise((resolve) => setImmediate(resolve));
""" + fns + "\n" + block.group(1) + r"""
(async () => {
  // 1. Paused + usage_limit detection & UI state
  assert.strictEqual(isCadUsageLimitPaused({ status: "paused", pause_reason: "usage_limit" }), true);
  assert.strictEqual(isCadUsageLimitPaused({ status: "failed", error: "HTTP 429 rate limit exceeded" }), true);
  assert.strictEqual(
    isCadUsageLimitPaused({
      status: "failed",
      error: "Claude Code (opus) exited with code 1: [Tool] Bash You've hit your 5-hour limit · resets 1:50pm (America/Los_Angeles)",
    }),
    true
  );
  assert.strictEqual(isCadUsageLimitPaused({ status: "failed", error: "exceeds build plate limit" }), false);
  assert.strictEqual(isCadUsageLimitPaused({ status: "paused", pause_reason: "manual" }), false);
  assert.strictEqual(isCadUsageLimitPaused({ status: "completed" }), false);

  const pausedJob = {
    id: "j1",
    scan_id: "s1",
    status: "paused",
    pause_reason: "usage_limit",
    stage: "usage_limit",
    ai_provider: "t3_code",
    model: "claudeAgent:claude-opus-5-6",
    usage_limit: {
      provider: "t3_code",
      model: "claudeAgent:claude-opus-5-6",
      previous_stage: "audit",
      message: "Usage limit reached for Opus.",
      reset_hint: "Resets in 2 hours",
      workspace_files: ["model.sc", "part.stl"],
    },
  };
  assert.deepStrictEqual(cadJobBadge(pausedJob), { cls: "b-warn", text: "USAGE LIMIT — PAUSED" });
  assert.deepStrictEqual(cadJobBadge({ status: "paused", pause_reason: "manual" }), { cls: "b-warn", text: "PAUSED" });

  // Start live ticker on running job, then transition to paused usage_limit job
  const runningJob = { id: "j1", scan_id: "s1", status: "running", stage: "generating_cad", ai_provider: "t3_code", process_alive: true };
  renderCadLiveBanner(runningJob);
  assert.ok(els.cadLiveBanner.classList.contains("show"));
  assert.strictEqual(intervals.active.length, 1);

  renderCadJobDetail(pausedJob);
  assert.strictEqual(els.cadUsageLimitCard.hidden, false);
  assert.strictEqual(els.cadHandoffCard.hidden, true);
  assert.strictEqual(els.cadLiveBanner.classList.contains("show"), false);
  assert.deepStrictEqual(intervals.cleared, [1]);

  renderCadStageTrack("usage_limit", "paused", pausedJob);
  assert.ok(stageNodes[0].classList.contains("done"));
  assert.ok(stageNodes[1].classList.contains("done"));
  assert.ok(stageNodes[2].classList.contains("active") && stageNodes[2].classList.contains("paused"));
  assert.ok(stageNodes.every(n => !n.classList.contains("error")));

  assert.strictEqual(getCadContinuationTarget({ id: "s1", cad_rebuild: { job_id: "old" } }, pausedJob), null);

  // 2. Smart alternate model pre-pick & provider dropdown
  const provOpts = els.cadResumeProvider.children.map(o => ({ value: o.value, text: o.textContent }));
  assert.ok(provOpts.every(o => o.value !== "external_agent"));
  assert.strictEqual(provOpts.find(o => o.value === "openai").text, "OpenAI (needs API key in Settings)");

  mockModelChoices = {
    t3_code: [
      "claudeAgent:claude-opus-5-6",
      "claudeAgent:claude-sonnet-5-5",
      "codex:gpt-6-luna",
      "antigravity:gemini-4-neon",
    ],
    claude_code: [
      "claude-opus-5-6",
      "claude-sonnet-5-5",
      "claude-haiku-5-5",
    ],
  };
  renderCadUsageLimitCard(pausedJob);
  await flush();
  assert.strictEqual(els.cadResumeModel.value, "codex:gpt-6-luna");
  const t3Chips = els.cadResumeModelChips.children.map(b => b.dataset.modelId);
  assert.ok(!t3Chips.includes("claudeAgent:claude-opus-5-6"));
  assert.deepStrictEqual(t3Chips.slice(0, 2), ["codex:gpt-6-luna", "antigravity:gemini-4-neon"]);
  assert.ok(t3Chips.indexOf("antigravity:gemini-4-neon") < t3Chips.indexOf("claudeAgent:claude-sonnet-5-5"));

  const claudePaused = {
    ...pausedJob,
    id: "j_cc",
    ai_provider: "claude_code",
    model: "claude-opus-5-6",
    usage_limit: { ...pausedJob.usage_limit, provider: "claude_code", model: "claude-opus-5-6" },
  };
  renderCadUsageLimitCard(claudePaused);
  await flush();
  assert.strictEqual(els.cadResumeModel.value, "claude-sonnet-5-5");
  assert.notStrictEqual(els.cadResumeModel.value, "claude-opus-5-6");

  // 3. Consent guard
  for (const state of [
    { code_exec_enabled: false, code_exec_source: "default" },
    { code_exec_enabled: false, code_exec_source: "env_disabled" },
  ]) {
    cadAgentStatus = { ...cadAgentStatus, ...state };
    for (const cliProv of ["claude_code", "opencode", "t3_code"]) {
      els.cadResumeProvider.value = cliProv;
      els.cadResumeProvider.on.change();
      await flush();
      assert.strictEqual(els.btnCadResumeContinue.disabled, true, `${cliProv} should be disabled under ${state.code_exec_source}`);
      assert.strictEqual(els.cadResumeExecNote.hidden, false);
      assert.ok(els.cadResumeExecNote.textContent.trim().length > 0);
    }
    els.cadResumeProvider.value = "ollama";
    els.cadResumeProvider.on.change();
    await flush();
    assert.strictEqual(els.btnCadResumeContinue.disabled, false);
  }

  // 4. Resume POST flow & error handling
  cadAgentStatus = { ...cadAgentStatus, code_exec_enabled: true, code_exec_source: "consent" };
  renderCadUsageLimitCard(pausedJob);
  await flush();
  els.cadResumeNote.value = "   ";

  // HTTP 409 error keeps card open and surfaces inline error + toast
  fetchCalls.length = 0;
  toasts.length = 0;
  mockFetchResponder = async () => ({
    ok: false,
    status: 409,
    statusText: "Conflict",
    json: async () => ({ detail: "Model still rate-limited" }),
  });
  await els.btnCadResumeContinue.on.click({ currentTarget: els.btnCadResumeContinue });
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].method, "POST");
  assert.strictEqual(fetchCalls[0].url, "/api/cad-agent/jobs/j1/resume");
  assert.deepStrictEqual(Object.keys(fetchCalls[0].body).sort(), ["ai_provider", "model"]);
  assert.strictEqual(fetchCalls[0].body.ai_provider, "t3_code");
  assert.strictEqual(fetchCalls[0].body.model, "codex:gpt-6-luna");
  assert.strictEqual(els.cadUsageLimitCard.hidden, false);
  assert.strictEqual(els.cadResumeError.hidden, false);
  assert.ok(els.cadResumeError.textContent.includes("Model still rate-limited"));
  assert.ok(toasts.some(t => t.tone === "error"));

  // HTTP 200 clears error, hides card via renderCadJobDetail, schedules poll, emits toast
  toasts.length = 0;
  timeouts.set.length = 0;
  mockFetchResponder = async () => ({
    ok: true,
    status: 200,
    json: async () => ({
      ok: true,
      job_id: "j1",
      ai_provider: "t3_code",
      model: "codex:gpt-6-luna",
      resume_count: 1,
      job: { id: "j1", scan_id: "s1", status: "running", stage: "rebuild", resume_count: 1 },
    }),
  });
  await els.btnCadResumeContinue.on.click({ currentTarget: els.btnCadResumeContinue });
  assert.strictEqual(els.cadResumeError.hidden, true);
  assert.strictEqual(els.cadUsageLimitCard.hidden, true);
  assert.strictEqual(timeouts.set.length, 1);
  assert.ok(toasts.some(t => t.title === "Continuing CAD Rebuild" && t.tone === "ok"));

  // 5. Polling transition (selectCadAgentJob) stops polling and warns
  lastDisplayedCadJob = { id: "j1", status: "running" };
  timeouts.set.length = 0;
  toasts.length = 0;
  mockFetchResponder = async () => ({
    ok: true,
    status: 200,
    json: async () => pausedJob,
  });
  await selectCadAgentJob("j1");
  assert.strictEqual(timeouts.set.length, 0);
  assert.ok(toasts.some(t => t.title === "Usage limit reached" && t.tone === "warn"));

  // 6. XSS safety
  const XSS = "<img src=x onerror=alert(1)>";
  renderCadUsageLimitCard({
    ...pausedJob,
    id: "j_xss",
    usage_limit: {
      provider: "t3_code",
      model: XSS,
      message: `Limit hit ${XSS}`,
      reset_hint: `Try later ${XSS}`,
    },
  });
  assert.ok(els.cadUsageLimitTitle.textContent.includes(XSS));
  assert.strictEqual(els.cadUsageLimitTitle.innerHTML, "");
  assert.strictEqual(els.cadUsageLimitMeta.textContent, `Try later ${XSS}`);
  assert.strictEqual(els.cadUsageLimitMeta.innerHTML, "");
  assert.strictEqual(els.cadUsageLimitReason.textContent, `Limit hit ${XSS}`);
  assert.strictEqual(els.cadUsageLimitReason.innerHTML, "");

  // 7. Hide / reset
  renderCadUsageLimitCard(null);
  assert.strictEqual(els.cadUsageLimitCard.hidden, true);
  assert.strictEqual(els.cadResumeModelChips.children.length, 0);
  assert.strictEqual(els.cadResumeError.hidden, true);

  renderCadUsageLimitCard(pausedJob);
  assert.strictEqual(els.cadUsageLimitCard.hidden, false);
  renderCadUsageLimitCard({ id: "j2", status: "completed" });
  assert.strictEqual(els.cadUsageLimitCard.hidden, true);
  assert.strictEqual(els.cadResumeModelChips.children.length, 0);
  assert.strictEqual(els.cadResumeError.hidden, true);
})().catch((err) => { console.error(err); process.exit(1); });
""")


def test_cad_failure_guidance_card_explains_failure_and_how_to_fix() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    cards_js = CAD_CARDS_JS.read_text(encoding="utf-8")

    # 1. Static DOM & wiring checks
    assert html.index('id="cadUsageLimitCard"') < html.index('id="cadFailedBox"') < html.index('id="cadAnalysisSummary"')
    failed_box_start = html.index('id="cadFailedBox"')
    summary_start = html.index('id="cadAnalysisSummary"')
    assert 'id="btnCadFailedPrint"' in html[failed_box_start:summary_start]
    assert 'document.getElementById("btnCadFailedPrint").addEventListener("click", printCurrentModel);' in app_js

    assert "renderCadFailureCard(null)" in _extract_js_function(app_js, "resetCadJobPanel")
    detail_src = _extract_js_function(app_js, "renderCadJobDetail")
    assert "renderCadFailureCard(job)" in detail_src
    assert 'if (job?.error && !isCadUsageLimitPaused(job) && stLower !== "failed")' in cards_js

    block = re.search(
        r"(    function cadAgentName\(provId\) \{.*?)    function renderCadJobDetail\(job\) \{",
        app_js,
        re.S,
    )
    assert block, "missing cadAgentName .. renderCadJobDetail block"
    assert ".innerHTML" not in block.group(1) and ".innerHTML" not in cards_js

    fns = "\n".join(
        _extract_js_function(app_js, name)
        for name in (
            "cadJobStlUrl",
            "renderCadStageTrack",
            "stopCadAgentJobPoll",
            "pollCadAgentJob",
        )
    )

    _run_node_esm(f"""
import {{ createRequire }} from "module";
import {{
  LOCAL_AGENT_PROVIDERS, CAD_AGENT_NAMES, CAD_HANDOFF_REASONS, CAD_ACTIVE_STATUSES,
  CAD_STILL_RUNNING_AFTER_S, CAD_USAGE_LIMIT_RE, CAD_RESUME_FALLBACK_PROVIDERS,
  extStatusBadgeClass, isCadUsageLimitPaused,
  cadHandoffReason as cadHandoffReasonCore,
  isUnstartedCadJob as isUnstartedCadJobCore,
  isCadJobLive,
  cadJobBadge as cadJobBadgeCore,
  rankResumeAlternateModels, resolveCadFailureGuidance, createResumeSwitcher,
}} from {CAD_CARDS_JS.as_uri()!r};
const require = createRequire(import.meta.url);
""" + r"""
const assert = require("assert");
const makeEl = (tag = "div") => {
  const classes = new Set();
  const el = {
    tagName: tag.toUpperCase(),
    id: "",
    type: "",
    value: "",
    hidden: false,
    disabled: false,
    open: false,
    className: "",
    textContent: "",
    innerHTML: "",
    dataset: {},
    attrs: {},
    style: {},
    children: [],
    on: {},
    scrolled: 0,
    focused: 0,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(type, fn) { this.on[type] = fn; },
    replaceChildren(...kids) { this.children = kids; },
    scrollIntoView() { this.scrolled++; },
    focus() { this.focused++; },
    querySelectorAll() { return []; },
  };
  return el;
};

const els = {};
const stageNodes = Array.from({ length: 5 }, () => {
  const classes = new Set();
  return {
    get className() { return ["cad-stage-node", ...classes].join(" "); },
    set className(v) {
      classes.clear();
      String(v || "").split(/\s+/).filter(c => c && c !== "cad-stage-node").forEach(c => classes.add(c));
    },
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
    },
  };
});

const document = {
  getElementById: (id) => (els[id] ??= makeEl()),
  createElement: (tag) => makeEl(tag),
  querySelectorAll: (sel) => (sel === "#cadStageTrack .cad-stage-node" ? stageNodes : []),
};
globalThis.document = document;

let now = 1_700_000_000_000;
Date.now = () => now;
const intervals = { next: 1, active: [], cleared: [] };
const setInterval = (fn, ms) => { const id = intervals.next++; intervals.active.push({ id, fn, ms }); return id; };
const clearInterval = (id) => { intervals.cleared.push(id); };
const timeouts = { next: 100, set: [], cleared: [] };
const setTimeout = (fn, ms) => { const id = timeouts.next++; timeouts.set.push({ id, fn, ms }); return id; };
const clearTimeout = (id) => { timeouts.cleared.push(id); };

const toasts = [];
const showToast = (title, body, tone, duration) => toasts.push({ title, body, tone, duration });

let cadJobPollTimer = null;
let lastDisplayedCadJob = null;
let activeCadJobObj = null;
let currentSession = { id: "s1" };
let selectedCadAdapter = "solidcraft";
let cadContinuationMode = "fresh";
let cadContinuationUserPicked = false;
const setCadContinuationMode = (mode, opts) => {
  cadContinuationMode = mode;
  cadContinuationUserPicked = Boolean(opts?.userPicked);
};
const annotateCalls = [];
const openCadAnnotateModal = (job, opts) => { annotateCalls.push({ job, opts }); };
const acceptedCad = () => false;

let cadAgentStatus = {
  code_exec_enabled: false,
  code_exec_source: "default",
  providers: [
    { id: "claude_code", name: "Claude Code CLI (Direct)" },
    { id: "opencode", name: "OpenCode CLI (Direct)" },
    { id: "t3_code", name: "T3 Code Harness" },
    { id: "ollama", name: "Ollama (Local)" },
    { id: "openai", name: "OpenAI" },
    { id: "external_agent", name: "External MCP Agent" },
  ],
};

const savedKeys = new Set();
const providerNeedsKey = (provId) => provId === "openai" && !savedKeys.has("openai");
const providerMeta = (id) => cadAgentStatus.providers.find(p => p.id === id) || null;
const formatModelLabel = (id, label) => label || id;
let mockModelChoices = {
  t3_code: [
    "claudeAgent:claude-opus-5-6",
    "claudeAgent:claude-sonnet-5-5",
    "codex:gpt-6-luna",
    "antigravity:gemini-4-neon",
  ],
  claude_code: ["claude-opus-5-6", "claude-sonnet-5-5", "claude-haiku-5-5"],
  ollama: ["qwen3-coder:30b", "llama4:8b"],
};
const modelChoicesFor = (provId) => mockModelChoices[provId] || [];
const fetchProviderModels = async (provId) => ({ items: mockModelChoices[provId] || [] });
const withButtonBusy = async (_btn, _label, fn) => fn();
const handleCadAgentForbidden = () => false;
const fetchCadAgentStatus = async () => {};
const grantLocalAgentExecConsent = async () => false;
const syncCadContinuationBar = () => {};

const fetchCalls = [];
let mockFetchResponder = async () => ({ ok: true, json: async () => ({}) });
const projectFetch = async (url, init = {}) => {
  fetchCalls.push({ url, method: init.method || "GET", body: init.body ? JSON.parse(init.body) : undefined });
  return mockFetchResponder(url, init);
};
const fetch = projectFetch;

function renderCadJobDetail(job) {
  lastDisplayedCadJob = job;
  activeCadJobObj = job;
  renderCadStageTrack(job.stage, job.status, job);
  renderCadLiveBanner(job);
  renderCadHandoffCard(job);
  renderCadUsageLimitCard(job);
  renderCadFailureCard(job);
}

const flush = () => new Promise((resolve) => setImmediate(resolve));
""" + fns + "\n" + block.group(1) + r"""
(async () => {
  const actionLabels = () => els.cadFailedActions.children.map(b => b.textContent);
  const findAction = (label) => els.cadFailedActions.children.find(b => b.textContent === label);

  // Hard invariant: completed + promoted:false still reports QA HELD (FAIL)
  assert.deepStrictEqual(cadJobBadge({ status: "completed", promoted: false }), { cls: "b-reject", text: "QA HELD (FAIL)" });

  // 1. qa_deviation with backend failure_guidance
  const qaJob = {
    id: "j_qa",
    scan_id: "s1",
    status: "failed",
    stage: "deviation_audit",
    ai_provider: "t3_code",
    model: "claudeAgent:claude-opus-5-6",
    error: "Deviation P95 4.12 mm exceeded target",
    deviation: { grade: "FAIL", p95_mm: 3.45, per_face_mm: { back: 4.12, left: 1.8 } },
    artifacts: [
      { name: "rebuilt_cad_mm.stl", url: "/api/cad-agent/jobs/j_qa/artifacts/rebuilt_cad_mm.stl" },
      { name: "cad_vs_scan_views.png", url: "/api/cad-agent/jobs/j_qa/artifacts/cad_vs_scan_views.png" },
    ],
    failure_guidance: {
      category: "qa_deviation",
      badge: "NEEDS ITERATION",
      headline: "Draft CAD built — needs one more pass to match the scan",
      explanation: "The AI built a draft CAD model, but 95% surface deviation is 3.45 mm with largest gaps on Back (4.12 mm).",
      steps: [
        "Open Annotate & Fix on Render to mark the missed contours.",
        "Or choose Refine with Notes to tighten Back (4.12 mm).",
      ],
      can_iterate_cad: true,
      can_resume_workspace: true,
      needs_setup: false,
      has_draft_cad: true,
      prefill_note: "Refine the draft CAD on Back (4.12 mm off).",
      worst_faces: [{ face: "back", label: "Back", mm: 4.12 }],
    },
  };

  assert.deepStrictEqual(cadJobBadge(qaJob), { cls: "b-warn", text: "NEEDS ITERATION" });
  renderCadJobDetail(qaJob);
  assert.strictEqual(els.cadFailedBox.hidden, false);
  assert.strictEqual(els.cadFailedBadge.textContent, "NEEDS ITERATION");
  assert.ok(els.cadFailedExplanation.textContent.includes("3.45 mm"));
  assert.ok(els.cadFailedExplanation.textContent.includes("Back (4.12 mm)"));
  assert.strictEqual(els.cadFailedSteps.children.length, 2);
  assert.ok(els.cadFailedSteps.children.every(li => li.tagName === "LI"));
  assert.deepStrictEqual(actionLabels(), [
    "✏️ Annotate & Fix on Render",
    "✨ Refine with Notes",
    "🔁 Switch Model & Continue",
  ]);
  assert.strictEqual(els.btnCadFailedPrint.hidden, false);

  // Stage track: stages 0-1 done, stage 2 active + paused, zero error nodes
  renderCadStageTrack("deviation_audit", "failed", qaJob);
  assert.ok(stageNodes[0].classList.contains("done"));
  assert.ok(stageNodes[1].classList.contains("done"));
  assert.ok(stageNodes[2].classList.contains("active") && stageNodes[2].classList.contains("paused"));
  assert.ok(stageNodes.every(n => !n.classList.contains("error")));

  // Clicking Annotate & Fix on Render calls openCadAnnotateModal with worst-face prefill
  const clickAction = (label) => {
    const btn = findAction(label);
    return btn.on.click({ currentTarget: btn });
  };
  clickAction("✏️ Annotate & Fix on Render");
  assert.strictEqual(annotateCalls.length, 1);
  assert.strictEqual(annotateCalls[0].job, qaJob);
  assert.deepStrictEqual(annotateCalls[0].opts, {
    preferredImage: "cad_vs_scan_views.png",
    prefillNotes: "Refine the draft CAD on Back (4.12 mm off).",
  });

  // Clicking Refine with Notes sets continue mode, opens #cadContextDrawer, prefills #cadNotes
  document.getElementById("cadNotes").value = "";
  clickAction("✨ Refine with Notes");
  assert.strictEqual(cadContinuationMode, "continue");
  assert.strictEqual(cadContinuationUserPicked, true);
  assert.strictEqual(els.cadContextDrawer.open, true);
  assert.strictEqual(els.cadNotes.value, "Refine the draft CAD on Back (4.12 mm off).");

  // Client fallback for qa_deviation (no backend failure_guidance)
  const qaFallback = { ...qaJob, id: "j_qa_fb", failure_guidance: undefined };
  assert.deepStrictEqual(cadJobBadge(qaFallback), { cls: "b-warn", text: "NEEDS ITERATION" });
  renderCadFailureCard(qaFallback);
  assert.strictEqual(els.cadFailedBadge.textContent, "NEEDS ITERATION");
  assert.ok(els.cadFailedExplanation.textContent.includes("3.45 mm"));
  assert.ok(els.cadFailedExplanation.textContent.includes("Back (4.12 mm)"));
  assert.ok(resolveCadFailureGuidance(qaFallback).prefill_note.includes("Back (4.12 mm off)"));

  // 2. Non-QA client fallbacks: timeout_or_idle, no_stl_produced, auth_or_config
  const timeoutJob = {
    id: "j_to",
    scan_id: "s1",
    status: "failed",
    ai_provider: "t3_code",
    model: "claudeAgent:claude-opus-5-6",
    error: "Agent timed out after 600s",
  };
  renderCadFailureCard(timeoutJob);
  assert.strictEqual(resolveCadFailureGuidance(timeoutJob).category, "timeout_or_idle");
  assert.strictEqual(els.cadFailedBadge.textContent, "STOPPED — CAN CONTINUE");
  assert.deepStrictEqual(actionLabels(), [
    "▶ Continue from Saved Workspace",
    "🔁 Switch Model & Continue",
    "✨ Start Fresh with Notes",
  ]);

  const noStlJob = {
    id: "j_nostl",
    scan_id: "s1",
    status: "failed",
    ai_provider: "claude_code",
    model: "claude-opus-5-6",
    error: "Agent exited without writing rebuilt_cad_mm.stl (no STL produced)",
  };
  renderCadFailureCard(noStlJob);
  assert.strictEqual(resolveCadFailureGuidance(noStlJob).category, "no_stl_produced");
  assert.strictEqual(els.cadFailedBadge.textContent, "STOPPED — CAN CONTINUE");
  assert.deepStrictEqual(actionLabels(), [
    "▶ Continue from Saved Workspace",
    "🔁 Switch Model & Continue",
    "✨ Start Fresh with Notes",
  ]);

  const authJob = {
    id: "j_auth",
    scan_id: "s1",
    status: "failed",
    ai_provider: "openai",
    model: "gpt-5",
    error: "HTTP 401 unauthorized: invalid API key",
  };
  renderCadFailureCard(authJob);
  assert.strictEqual(resolveCadFailureGuidance(authJob).category, "auth_or_config");
  assert.strictEqual(els.cadFailedBadge.textContent, "NEEDS SETUP");
  assert.ok(actionLabels().includes("⚙️ Open Connect AI & CAD"));
  document.getElementById("cadConnectorsDrawer").open = false;
  document.getElementById("cadAiProvider").scrolled = 0;
  els.cadAiProvider.focused = 0;
  clickAction("⚙️ Open Connect AI & CAD");
  assert.strictEqual(els.cadConnectorsDrawer.open, true);
  assert.ok(els.cadAiProvider.scrolled >= 1);
  assert.ok(els.cadAiProvider.focused >= 1);

  // 3. Switch Model & Continue panel + consent guard + POST flow
  renderCadFailureCard(qaJob);
  clickAction("🔁 Switch Model & Continue");
  await flush();
  assert.strictEqual(els.cadFailedResumePanel.hidden, false);
  assert.strictEqual(els.cadFailedResumeModel.value, "codex:gpt-6-luna");
  assert.notStrictEqual(els.cadFailedResumeModel.value, "claudeAgent:claude-opus-5-6");

  // Consent guard: disabled for CLI providers when code_exec_enabled is false, enabled for ollama
  cadAgentStatus = { ...cadAgentStatus, code_exec_enabled: false, code_exec_source: "default" };
  for (const cliProv of ["claude_code", "opencode", "t3_code"]) {
    els.cadFailedResumeProvider.value = cliProv;
    els.cadFailedResumeProvider.on.change();
    await flush();
    assert.strictEqual(els.btnCadFailedResumeGo.disabled, true, `${cliProv} should be disabled`);
    assert.strictEqual(els.cadFailedResumeExecNote.hidden, false);
    assert.ok(els.cadFailedResumeExecNote.textContent.trim().length > 0);
  }
  els.cadFailedResumeProvider.value = "ollama";
  els.cadFailedResumeProvider.on.change();
  await flush();
  assert.strictEqual(els.btnCadFailedResumeGo.disabled, false);

  // HTTP 409 / 400 keep card & panel open, show inline error + error toast
  cadAgentStatus = { ...cadAgentStatus, code_exec_enabled: true, code_exec_source: "consent" };
  els.cadFailedResumeProvider.value = "t3_code";
  els.cadFailedResumeProvider.on.change();
  await flush();
  els.cadFailedResumeModel.value = "codex:gpt-6-luna";
  els.cadFailedResumeNote.value = "Tighten back contour";

  for (const errStatus of [409, 400]) {
    fetchCalls.length = 0;
    toasts.length = 0;
    mockFetchResponder = async () => ({
      ok: false,
      status: errStatus,
      statusText: errStatus === 409 ? "Conflict" : "Bad Request",
      json: async () => ({ detail: `Cannot resume (${errStatus})` }),
    });
    await els.btnCadFailedResumeGo.on.click({ currentTarget: els.btnCadFailedResumeGo });
    assert.strictEqual(fetchCalls.length, 1);
    assert.strictEqual(fetchCalls[0].method, "POST");
    assert.strictEqual(fetchCalls[0].url, "/api/cad-agent/jobs/j_qa/resume");
    assert.deepStrictEqual(Object.keys(fetchCalls[0].body).sort(), ["ai_provider", "model", "notes"]);
    assert.strictEqual("api_key" in fetchCalls[0].body, false);
    assert.strictEqual("base_url" in fetchCalls[0].body, false);
    assert.strictEqual(els.cadFailedBox.hidden, false);
    assert.strictEqual(els.cadFailedResumePanel.hidden, false);
    assert.strictEqual(els.cadFailedResumeError.hidden, false);
    assert.ok(els.cadFailedResumeError.textContent.includes(`Cannot resume (${errStatus})`));
    assert.ok(toasts.some(t => t.tone === "error"));
  }

  // HTTP 200 hides card & panel, clears error, schedules poll, emits ok toast
  toasts.length = 0;
  timeouts.set.length = 0;
  mockFetchResponder = async () => ({
    ok: true,
    status: 200,
    json: async () => ({
      ok: true,
      job_id: "j_qa",
      ai_provider: "t3_code",
      model: "codex:gpt-6-luna",
      resume_count: 1,
      job: { id: "j_qa", scan_id: "s1", status: "running", stage: "rebuild", resume_count: 1 },
    }),
  });
  await els.btnCadFailedResumeGo.on.click({ currentTarget: els.btnCadFailedResumeGo });
  assert.strictEqual(els.cadFailedResumeError.hidden, true);
  assert.strictEqual(els.cadFailedResumePanel.hidden, true);
  assert.strictEqual(els.cadFailedBox.hidden, true);
  assert.strictEqual(timeouts.set.length, 1);
  assert.ok(toasts.some(t => t.title === "Continuing CAD Rebuild" && t.tone === "ok"));

  // 4. Usage-limit isolation (paused usage_limit and 429 fallback)
  const pausedUsage = {
    id: "j_ul",
    scan_id: "s1",
    status: "paused",
    pause_reason: "usage_limit",
    ai_provider: "t3_code",
    model: "claudeAgent:claude-opus-5-6",
    usage_limit: { provider: "t3_code", model: "claudeAgent:claude-opus-5-6", message: "Quota hit" },
  };
  renderCadJobDetail(pausedUsage);
  assert.strictEqual(els.cadUsageLimitCard.hidden, false);
  assert.strictEqual(els.cadFailedBox.hidden, true);

  const fallback429 = {
    id: "j_429",
    scan_id: "s1",
    status: "failed",
    ai_provider: "openai",
    error: "HTTP 429 rate limit",
  };
  renderCadJobDetail(fallback429);
  assert.strictEqual(els.cadUsageLimitCard.hidden, false);
  assert.strictEqual(els.cadFailedBox.hidden, true);

  // 5. XSS safety: raw HTML rendered strictly via textContent
  const XSS = "<img src=x onerror=alert(1)>";
  renderCadFailureCard({
    id: "j_xss",
    scan_id: "s1",
    status: "failed",
    error: `Boom ${XSS}`,
    failure_guidance: {
      category: "generic_error",
      badge: "STOPPED — CAN CONTINUE",
      headline: `Head ${XSS}`,
      explanation: `Exp ${XSS}`,
      steps: [`Step ${XSS}`],
      can_iterate_cad: false,
      can_resume_workspace: true,
    },
  });
  assert.strictEqual(els.cadFailedHeadline.textContent, `Head ${XSS}`);
  assert.strictEqual(els.cadFailedHeadline.innerHTML, "");
  assert.strictEqual(els.cadFailedExplanation.textContent, `Exp ${XSS}`);
  assert.strictEqual(els.cadFailedExplanation.innerHTML, "");
  assert.strictEqual(els.cadFailedSteps.children[0].textContent, `Step ${XSS}`);
  assert.strictEqual(els.cadFailedSteps.children[0].innerHTML, "");
  assert.strictEqual(els.cadFailedTechError.textContent, `Boom ${XSS}`);
  assert.strictEqual(els.cadFailedTechError.innerHTML, "");

  // 6. Reset / hide clears everything
  renderCadFailureCard(null);
  assert.strictEqual(els.cadFailedBox.hidden, true);
  assert.strictEqual(els.cadFailedSteps.children.length, 0);
  assert.strictEqual(els.cadFailedActions.children.length, 0);
  assert.strictEqual(els.cadFailedResumeModelChips.children.length, 0);
  assert.strictEqual(els.cadFailedResumeError.hidden, true);
  assert.strictEqual(els.cadFailedResumePanel.hidden, true);
  assert.strictEqual(els.btnCadFailedPrint.hidden, true);
})().catch((err) => { console.error(err); process.exit(1); });
""")
