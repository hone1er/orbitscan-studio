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
    m = re.search(rf"function\s+{re.escape(fn_name)}\s*\([^)]*\)\s*\{{", html)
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
