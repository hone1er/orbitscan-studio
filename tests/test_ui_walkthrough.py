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


def _extract_select_block(html: str, select_id: str) -> str:
    m = re.search(rf'<select[^>]*\bid="{re.escape(select_id)}"[^>]*>(.*?)</select>', html, re.DOTALL)
    assert m is not None, f"Missing <select id='{select_id}'>"
    return m.group(1)


def _extract_js_function(html: str, fn_name: str) -> str:
    m = re.search(rf"(?:async\s+)?function\s+{re.escape(fn_name)}\s*\([^)]*\)\s*\{{", html)
    assert m is not None, f"Missing JS function {fn_name}()"
    depth = 0
    for idx in range(m.end() - 1, len(html)):
        ch = html[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return html[m.start() : idx + 1]
    raise AssertionError(f"Unclosed JS function {fn_name}()")


def _find_undefined_css_vars(html: str) -> set[str]:
    defined = set(re.findall(r"(--[A-Za-z0-9_-]+)\s*:", html))
    used = set(re.findall(r"var\(\s*(--[A-Za-z0-9_-]+)\b", html))
    return used - defined


def test_desktop_index_html_integrity_and_controls() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")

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
    assert "cadMcpUrl" in html
    assert "mcp_url" in html
    assert "cad_settings" in html

    # 4. Version-specific Print Rig filter pills & kit metadata
    assert 'id="printKitFilterBar"' in html
    assert "slicer_notes" in html

    # 5. Multi-step Extension Pipeline Builder & interactive resume controls
    for eid in ("extPipelinesPanel", "pipeSelect", "pipeRunCard", "pipeResumeBox"):
        assert f'id="{eid}"' in html, f"Missing pipeline control #{eid}"

    # 6. Transport switcher & Connection Diagnostics buttons
    for tr in ("wifi", "usb", "mdns"):
        assert f'data-transport="{tr}"' in html, f'Missing transport switcher button data-transport="{tr}"'
    assert 'id="btnOnboardDiagnostics"' in html
    assert 'id="btnConnDiagnostics"' in html
    assert 'id="btnSidebarConnHelp"' in html
    assert "userPickedTransport" in html
    assert "/api/network/diagnostics" in html

    # 7. Reconstruction cancel & balanced retry recovery controls
    for eid in ("btnCancelRecon", "reconRecoveryBox", "btnRetryBalancedRecon"):
        assert f'id="{eid}"' in html, f"Missing reconstruction control #{eid}"

    # 8. renderJob(job) parses job.elapsed_s and numeric job.started_at
    render_job_src = _extract_js_function(html, "renderJob")
    assert "elapsed_s" in render_job_src
    assert "started_at" in render_job_src
    assert any(tok in render_job_src for tok in ("typeof", "Number(", "isFinite", "* 1000"))


def _section(html: str, section_id: str) -> str:
    m = re.search(rf'<section id="{section_id}".*?</section>', html, re.DOTALL)
    assert m is not None, f"Missing <section id={section_id}>"
    return m.group(0)


def test_scan_and_cad_tabs_have_separate_3d_viewports() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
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
    assert html.count("= createOrbit3DViewport({") == 2
    cad_config = html.split("const cadViewport = createOrbit3DViewport({", 1)[1].split("});", 1)[0]
    assert "onCaliperMeasured: null" in cad_config
    assert "new ResizeObserver(" in _extract_js_function(html, "createOrbit3DViewport")

    # The scan viewport never loads CAD; switching projects empties both viewports
    assert "cad_rebuild" not in _extract_js_function(html, "scanModel")
    assert "loadSTLIntoCadViewer(" in _extract_js_function(html, "syncCadViewportFromSession")
    switched = html.split("if (switchedSession) {", 1)[1].split("resetReconMonitor();", 1)[0]
    assert "clearStudioMesh();" in switched and "clearCadMesh();" in switched

    preview = html.split("👁 Preview Rebuilt CAD in 3D Viewport", 1)[1].split("quickBox.appendChild(viewBtn)", 1)[0]
    assert 'switchTab("scan")' not in preview
    assert 'switchTab("cad-agent")' in preview and "syncCadViewportFromSession(" in preview


def test_cad_viewport_model_choice() -> None:
    """Runs the functions that pick the CAD model, so polling never swaps or reloads it by accident."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    html = INDEX_HTML.read_text(encoding="utf-8")
    consts = [re.search(rf"^    const {name} = .*;$", html, re.M) for name in ("acceptedCad", "dimsText")]
    assert all(consts)
    functions = [_extract_js_function(html, name) for name in ("cadJobStlUrl", "isCadJobBusy", "currentCadModel")]
    js = "\n".join(["let lastDisplayedCadJob = null;", *(c.group(0) for c in consts), *functions])
    js += r"""
const assert = require("assert");
const dims = { x: 1, y: 2, z: 3 };
const pick = (s, job) => { lastDisplayedCadJob = job; return currentCadModel(s); };
const accepted = { id: "s", cad_rebuild: { stl_url: "/accepted.stl", promoted: true, job_id: "j1", revision_count: 2, dimensions_mm: dims } };
const job = { id: "j1", scan_id: "s", status: "completed", promoted: true, revision_count: 2, rebuilt_stl_url: "/job.stl", printability: { extents_mm: dims } };

assert.strictEqual(pick({ id: "s" }, null), null);
assert.deepStrictEqual(pick(accepted, null), { url: "/accepted.stl", key: "cad:j1:2", rev: 2, label: "CAD Rev #2: 1 × 2 × 3 mm" });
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
// Another project's job is ignored
assert.strictEqual(pick({ id: "other" }, job), null);
"""
    res = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr


def test_open_in_bambu_studio_from_a_remote_browser() -> None:
    """Static checks, then the link builder and the launch fallbacks in node."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    modal = html.split('id="printScannerModal"', 1)[1].split('id="cadAnnotateModal"', 1)[0]
    assert 'id="printModalRemoteHint"' in modal and 'id="printModalRemoteFallback"' in modal
    assert "bambustudioopen://" in html and "bambustudio://open?file=" in html
    render = _extract_js_function(html, "renderPrintKits")
    assert '"Open in Bambu Studio"' in render
    assert "if (installedSlicer)" not in render, "every plate row needs the button, also without a slicer on the server"
    assert 'launch_mode: slicerClientIsLocal ? "auto" : "deep_link"' in _extract_js_function(html, "openInSlicer")

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    names = ("slicerChoices", "buildBambuStudioDeepLink", "launchSlicerResponse")
    js = "\n".join(_extract_js_function(html, name) for name in names)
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
    stage_fn = _extract_js_function(idx_html, "renderCadStageTrack")
    assert "isPartialDone" in stage_fn

    # 5. Toast stack capped to avoid covering right-side forms
    toast_fn = _extract_js_function(idx_html, "showToast")
    assert "stack.children.length >= 3" in toast_fn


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
""" + "\n".join(_extract_js_function(html, name) for name in names) + r"""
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
    assert not re.search(r"""[mM]odal\w*\.classList\.(?:add|remove|toggle)\("show\"""", html.replace(
        _extract_js_function(html, "openModal"), "").replace(_extract_js_function(html, "closeModal"), ""))
    for modal_id in ("cadAnnotateModal", "extStoreModal"):
        tag = re.search(rf'<div\b[^>]*\bid="{modal_id}"[^>]*>', html)
        assert tag and "modal-backdrop" in tag.group(0), modal_id
    assert "openModal(modal, requestCloseCadAnnotate)" in html
    assert "openModal(extStoreModal, closeExtStoreModal)" in html


def test_extension_reply_draft_survives_a_refresh() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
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
""" + "\n".join(_extract_js_function(html, name) for name in ("setExtJobDetail", "clearExtReplyDraft")) + r"""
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
    assert re.search(r"\.cad-annotate-body \{[^}]*overflow-y: auto", html)
    assert '<label for="cadAnnotateNotes"' in html
    pin_ink = re.search(r"^    const CAD_PIN_INK = .*;$", html, re.M)
    scale_fn = re.search(r"^    const cadAnnotateScale = .*;$", html, re.M)
    assert pin_ink and scale_fn
    extracted = "\n".join([
        pin_ink.group(0),
        scale_fn.group(0),
        *(_extract_js_function(html, name) for name in ("isCadAnnotatePin", "drawCadAnnotatePin", "redrawCadAnnotateCanvas")),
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
    html = INDEX_HTML.read_text(encoding="utf-8")
    default_slicer = re.search(r"^    const defaultSlicerId = .*;$", html, re.M)
    assert default_slicer
    extracted = "\n".join([
        _extract_js_function(html, "slicerChoices"),
        default_slicer.group(0),
        _extract_js_function(html, "openInSlicer"),
        _extract_js_function(html, "openMultiColorMatInSlicer"),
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
    box = re.search(r'<input[^>]*id="cadIncludeScanPhotos"[^>]*>', html)
    assert box and "checked" not in box.group(0)
    assert "Include Scan Photos (4–16 angles)" in html
    assert re.search(r'<select id="cadScanPhotoCount" aria-label="Max scan photos to send"[^>]*\bdisabled>', html)
    options = re.findall(r"<option ([^>]*)>(\d+)</option>", _extract_select_block(html, "cadScanPhotoCount"))
    assert options == [('value="4"', "4"), ('value="8" selected', "8"), ('value="12"', "12"), ('value="16"', "16")]
    assert html.index('id="cadIncludeScanPhotos"') < html.index('id="cadRequireReview"')
    # Agreed to for one project only
    assert 'getElementById("cadIncludeScanPhotos").checked = false' in _extract_js_function(html, "clearProjectScreen")

    block = re.search(r'    function syncScanPhotoCount\(\) \{.*?btnRunCadAgent"\)\.addEventListener\(.*?\n    \}\)\);\n', html, re.S)
    assert block
    _run_node(r"""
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
    assert "syncRemoteCamera(phone);" in _extract_js_function(html, "renderDevices")
    for element in ('id="btnRemoteTorch"', 'id="remoteZoomGroup"'):
        tag = re.search(rf"<[^>]*{element}[^>]*>", html)
        assert tag and tag.group(0).endswith(" hidden>")
    assert ".seg-group[hidden] { display: none; }" in html
    assert "innerHTML" not in _extract_js_function(html, "renderRemoteCamera")

    block = re.search(r'    function sendStudioCommand\(.*?btnRemoteTorch"\)\.addEventListener\(.*?\n    \}\);\n', html, re.S)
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
    links = html.split('id="cadCleanLinks"', 1)[1].split("<!-- 2-Pass Flip", 1)[0]
    assert 'id="btnRevertCadClean"' in links, "the button must hide together with the cleaned model"
    handler = re.search(r'    document\.getElementById\("btnRevertCadClean"\)\.addEventListener\(.*?\n    \}\);\n', html, re.S)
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
    assert re.search(r'<select id="scanPrintVersion" aria-label="Model version to print" style="display:none;', html)
    assert "renderPrintChoice(s);" in _extract_js_function(html, "renderSession")
    # Keep and Undo change which model is the best one without sending the project again
    assert "if (before) refreshPrintChoice();" in _extract_js_function(html, "applyMeshEdit")
    accepted = re.search(r"^    const acceptedCad = .*;$", html, re.M)
    block = re.search(r"    const artifactUrl = .*?(?=    async function printCurrentModel\()", html, re.S)
    assert accepted and block and "innerHTML" not in block.group(0)
    extracted = "\n".join([accepted.group(0), block.group(0), _extract_js_function(html, "printCurrentModel")])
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
    html = INDEX_HTML.read_text(encoding="utf-8")
    handler = re.search(
        r'    document\.getElementById\("btnSubmitCadAnnotation"\)\?\.addEventListener\(.*?\n    \}\)\);\n',
        html,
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
    html = INDEX_HTML.read_text(encoding="utf-8")
    fn = _extract_js_function(html, "fetchPrintKits")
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

