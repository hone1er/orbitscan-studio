# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for safe inline artifact preview responses, #filePreviewModal, and Card 3 CAD continuation UX."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import extensions as ext_mod
from backend import pipelines as pipe_mod
from backend import server as server_mod
from backend.server import SCANS_DIR, app

ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "frontend" / "index.html"
JS_DIR = ROOT / "frontend" / "assets" / "js"
APP_JS = JS_DIR / "app.js"
CAD_CONTEXT_JS = JS_DIR / "cad_context.js"


def _read_frontend_js() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(JS_DIR.glob("*.js")))


def _extract_js_function(source: str, fn_name: str) -> str:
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
                return source[m.start() : idx + 1]
    raise AssertionError(f"Unclosed JS function {fn_name}()")


def _run_node(js: str, *, esm: bool = False) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    cmd = [node, "--input-type=module", "-e", js] if esm else [node, "-e", js]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr or res.stdout


def test_safe_inline_artifact_response_helper_and_header_sanitization(tmp_path: Path) -> None:
    assert server_mod._safe_inline_artifact_response is ext_mod.safe_inline_artifact_response

    assert ext_mod.parse_inline_query_param("1") is True
    assert ext_mod.parse_inline_query_param("true") is True
    assert ext_mod.parse_inline_query_param("TRUE") is True
    assert ext_mod.parse_inline_query_param("0") is False
    assert ext_mod.parse_inline_query_param(None) is False
    assert ext_mod.parse_inline_query_param("yes") is False

    # Header filename sanitization strips directory prefixes, quotes, CR/LF, and backslashes
    assert ext_mod.sanitize_artifact_header_filename('../../evil\\dir\\test.png') == "test.png"
    assert ext_mod.sanitize_artifact_header_filename('evil\r\n"name.png') == "evilname.png"
    assert ext_mod.sanitize_artifact_header_filename("...hidden.txt") == "hidden.txt"
    assert ext_mod.sanitize_artifact_header_filename("") == "artifact.bin"

    # Disk Path response preserves MIME allowlist, nosniff, and inline/attachment policy
    html_file = tmp_path / "report.html"
    html_file.write_text("<script>alert(1)</script>", encoding="utf-8")
    r_html_inline = ext_mod.safe_inline_artifact_response(html_file, "report.html", inline=True)
    assert r_html_inline.media_type == "text/plain; charset=utf-8"
    assert r_html_inline.headers["content-disposition"] == 'inline; filename="report.html"'
    assert r_html_inline.headers["x-content-type-options"] == "nosniff"

    r_html_dl = ext_mod.safe_inline_artifact_response(html_file, "report.html", inline=False)
    assert r_html_dl.media_type == "application/octet-stream"
    assert r_html_dl.headers["content-disposition"] == 'attachment; filename="report.html"'
    assert r_html_dl.headers["x-content-type-options"] == "nosniff"

    stl_file = tmp_path / "part.stl"
    stl_file.write_bytes(b"solid test\nendsolid test\n")
    r_stl_inline = ext_mod.safe_inline_artifact_response(stl_file, "part.stl", inline=True)
    assert r_stl_inline.headers["content-disposition"] == 'attachment; filename="part.stl"'
    assert r_stl_inline.headers["x-content-type-options"] == "nosniff"


def test_session_artifacts_inline_and_attachment_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    sid = "scan_inline_preview_test"
    sdir = SCANS_DIR / sid
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    (sdir / "session.json").write_text(json.dumps({"id": sid, "name": "Inline Preview Test"}), encoding="utf-8")

    files = {
        "preview.png": b"\x89PNG\r\n\x1a\nfake",
        "photo.jpg": b"\xff\xd8\xff\xe0fakejpg",
        "shot.webp": b"RIFF\x00\x00\x00\x00WEBP",
        "sheet.pdf": b"%PDF-1.4\n%%EOF\n",
        "report.html": b"<html><script>alert(1)</script></html>",
        "diagram.svg": b'<svg onload="alert(1)"></svg>',
        "model.step": b"ISO-10303-21;\nEND-ISO-10303-21;\n",
        "handoff.md": b"# Handoff\n",
        "analysis.json": b'{"ok":true}',
        "part.stl": b"solid part\nendsolid part\n",
        "plate.3mf": b"PK\x03\x04mock3mf",
    }
    for fname, raw in files.items():
        (out_dir / fname).write_bytes(raw)

    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("top-secret", encoding="utf-8")
    (out_dir / "escape.txt").symlink_to(outside_secret)

    try:
        with TestClient(app) as client:
            # 1. Default without ?inline=1 ALWAYS returns attachment + nosniff
            for fname in files:
                r = client.get(f"/api/sessions/{sid}/artifacts/{fname}")
                assert r.status_code == 200, fname
                assert r.headers.get("x-content-type-options") == "nosniff"
                disp = r.headers.get("content-disposition") or ""
                assert disp.startswith("attachment;"), f"{fname}: {disp}"
                if fname.endswith((".html", ".svg")):
                    assert r.headers.get("content-type", "").startswith("application/octet-stream")

            # 2. ?inline=1 and ?inline=true allow safe images + PDF inline
            for q in ("inline=1", "inline=true"):
                for fname, expected_ct in (
                    ("preview.png", "image/png"),
                    ("photo.jpg", "image/jpeg"),
                    ("shot.webp", "image/webp"),
                    ("sheet.pdf", "application/pdf"),
                ):
                    r = client.get(f"/api/sessions/{sid}/artifacts/{fname}?{q}")
                    assert r.status_code == 200, (fname, q)
                    assert r.headers.get("content-type", "").startswith(expected_ct)
                    assert (r.headers.get("content-disposition") or "").startswith("inline;")
                    assert r.headers.get("x-content-type-options") == "nosniff"

            # 3. ?inline=1 forces HTML/SVG/STEP/MD/JSON to text/plain; charset=utf-8 + nosniff (zero XSS)
            for fname in ("report.html", "diagram.svg", "model.step", "handoff.md", "analysis.json"):
                r = client.get(f"/api/sessions/{sid}/artifacts/{fname}?inline=1")
                assert r.status_code == 200, fname
                assert r.headers.get("content-type") == "text/plain; charset=utf-8"
                assert (r.headers.get("content-disposition") or "").startswith("inline;")
                assert r.headers.get("x-content-type-options") == "nosniff"

            # 4. ?inline=1 keeps .stl and .3mf as attachment + nosniff
            for fname in ("part.stl", "plate.3mf"):
                r = client.get(f"/api/sessions/{sid}/artifacts/{fname}?inline=1")
                assert r.status_code == 200, fname
                assert (r.headers.get("content-disposition") or "").startswith("attachment;")
                assert r.headers.get("x-content-type-options") == "nosniff"

            # 5. Symlink artifact is rejected
            r_sym = client.get(f"/api/sessions/{sid}/artifacts/escape.txt?inline=1")
            assert r_sym.status_code == 400
    finally:
        shutil.rmtree(sdir, ignore_errors=True)


def test_extension_and_pipeline_artifact_routes_inline_safety(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_EXTENSION_URLS", "http://127.0.0.1:8597")

    artifacts_map = {
        "preview.png": (b"\x89PNG\r\n\x1a\n", "image/png"),
        "evil.html": (b"<script>alert(1)</script>", "text/html; charset=utf-8"),
        "evil.svg": (b'<svg onload="alert(1)"/>', "image/svg+xml"),
        "cad.step": (b"ISO-10303-21;\n", "application/octet-stream"),
        "notes.md": (b"# Notes\n", "text/markdown"),
        "report.json": (b'{"grade":"PASS"}', "application/json"),
        "drawing.pdf": (b"%PDF-1.4\n%%EOF\n", "application/pdf"),
        "mesh.stl": (b"solid m\nendsolid m\n", "model/stl"),
    }

    class _MockExtClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url: str, **kwargs):
            req = httpx.Request("GET", url)
            if url.endswith("/manifest.json"):
                return httpx.Response(
                    200,
                    json={"id": "preview_ext", "name": "Preview Ext", "version": "1.0.0", "fields": []},
                    request=req,
                )
            for fname, (raw, ct) in artifacts_map.items():
                if url.endswith(f"/artifacts/{fname}"):
                    return httpx.Response(200, content=raw, headers={"content-type": ct}, request=req)
            return httpx.Response(404, request=req)

    monkeypatch.setattr(ext_mod.httpx, "AsyncClient", _MockExtClient)

    run_id = "run_inline_preview_01"
    pipe_mod._RUNS[run_id] = {
        "run_id": run_id,
        "pipeline_id": "pipe_inline_preview",
        "status": "completed",
        "step_results": [
            {
                "step_id": "step_1",
                "extension_id": "preview_ext",
                "job_id": "job_prev_1",
                "status": "completed",
                "artifacts": [
                    {
                        "name": fname,
                        "relpath": fname,
                        "proxy_url": f"/api/extensions/preview_ext/jobs/job_prev_1/artifacts/{fname}",
                    }
                    for fname in artifacts_map
                ],
            }
        ],
    }

    try:
        with TestClient(app) as client:
            prefixes = (
                "/api/extensions/preview_ext/jobs/job_prev_1/artifacts",
                f"/api/pipelines/runs/{run_id}/steps/step_1/artifacts",
            )
            for prefix in prefixes:
                # Default: attachment + nosniff
                r_def_png = client.get(f"{prefix}/preview.png")
                assert r_def_png.status_code == 200
                assert (r_def_png.headers.get("content-disposition") or "").startswith("attachment;")
                assert r_def_png.headers.get("x-content-type-options") == "nosniff"

                r_def_html = client.get(f"{prefix}/evil.html")
                assert r_def_html.status_code == 200
                assert r_def_html.headers.get("content-type", "").startswith("application/octet-stream")
                assert (r_def_html.headers.get("content-disposition") or "").startswith("attachment;")
                assert r_def_html.headers.get("x-content-type-options") == "nosniff"

                # ?inline=1: PNG & PDF inline with safe MIME
                r_png = client.get(f"{prefix}/preview.png?inline=1")
                assert r_png.status_code == 200
                assert r_png.headers.get("content-type", "").startswith("image/png")
                assert (r_png.headers.get("content-disposition") or "").startswith("inline;")
                assert r_png.headers.get("x-content-type-options") == "nosniff"

                r_pdf = client.get(f"{prefix}/drawing.pdf?inline=true")
                assert r_pdf.status_code == 200
                assert r_pdf.headers.get("content-type", "").startswith("application/pdf")
                assert (r_pdf.headers.get("content-disposition") or "").startswith("inline;")
                assert r_pdf.headers.get("x-content-type-options") == "nosniff"

                # ?inline=1: HTML/SVG/STEP/MD/JSON -> text/plain; charset=utf-8 + inline + nosniff
                for txt_name in ("evil.html", "evil.svg", "cad.step", "notes.md", "report.json"):
                    r_txt = client.get(f"{prefix}/{txt_name}?inline=1")
                    assert r_txt.status_code == 200, (prefix, txt_name)
                    assert r_txt.headers.get("content-type") == "text/plain; charset=utf-8"
                    assert (r_txt.headers.get("content-disposition") or "").startswith("inline;")
                    assert r_txt.headers.get("x-content-type-options") == "nosniff"

                # ?inline=1: STL stays attachment + nosniff
                r_stl = client.get(f"{prefix}/mesh.stl?inline=1")
                assert r_stl.status_code == 200
                assert (r_stl.headers.get("content-disposition") or "").startswith("attachment;")
                assert r_stl.headers.get("x-content-type-options") == "nosniff"

                # Path traversal rejected
                r_trav = client.get(f"{prefix}/%2e%2e/secret.txt?inline=1")
                assert r_trav.status_code == 400

            # Unknown pipeline run/step returns 404
            assert client.get("/api/pipelines/runs/missing_run/steps/step_1/artifacts/preview.png?inline=1").status_code == 404
            assert client.get(f"/api/pipelines/runs/{run_id}/steps/step_99/artifacts/preview.png?inline=1").status_code == 404
    finally:
        pipe_mod._RUNS.pop(run_id, None)


def test_frontend_preview_modal_and_continuation_markup_and_node_syntax() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    js_src = _read_frontend_js()

    # 1. #filePreviewModal exists with accessible modal markup
    for eid in (
        "filePreviewModal",
        "filePreviewTitle",
        "filePreviewTypeBadge",
        "filePreviewSizeBadge",
        "filePreviewOpenRaw",
        "btnFilePreviewDownload",
        "btnCloseFilePreview",
        "filePreviewToolbar",
        "filePreviewBody",
    ):
        assert f'id="{eid}"' in html, f"Missing #{eid}"
    assert 'id="filePreviewModal" class="modal-backdrop" role="dialog" aria-modal="true"' in html

    # 2. Card 3 continuation bar & #cadMaxAttempts exist with expected options
    for eid in (
        "cadContinuationBar",
        "cadContinueModeGroup",
        "btnCadModeContinue",
        "btnCadModeFresh",
        "btnCadClearAndFresh",
        "cadContinuationSummary",
        "cadContinueError",
        "cadMaxAttempts",
    ):
        assert f'id="{eid}"' in html, f"Missing #{eid}"

    drawer_start = html.index('id="cadContextDrawer"')
    drawer_end = html.index("</details>", drawer_start)
    drawer_html = html[drawer_start:drawer_end]
    assert 'id="cadMaxAttempts"' in drawer_html
    m_sel = re.search(r'<select[^>]*\bid="cadMaxAttempts"[^>]*>(.*?)</select>', drawer_html, re.DOTALL)
    assert m_sel is not None
    sel_body = m_sel.group(1)
    for val in ("5", "8", "10", "12"):
        assert f'value="{val}"' in sel_body
    assert 'value="8" selected' in sel_body

    # 3. Zero .innerHTML inside ALL new preview & continuation functions
    new_fns = (
        "openFilePreviewModal",
        "closeFilePreviewModal",
        "renderFilePreviewStatus",
        "previewStlInViewport",
        "renderArtifactPreviewLinks",
        "downloadArtifactFile",
        "getCadMaxAttempts",
        "getCadContinuationTarget",
        "syncCadContinuationBar",
        "setCadContinuationMode",
        "resetCadContinuationState",
        "handleCadClearAndStartFresh",
    )
    for fn_name in new_fns:
        src = _extract_js_function(js_src, fn_name)
        assert ".innerHTML" not in src, f"Forbidden .innerHTML found in {fn_name}()"

    # 4. External ES modules under frontend/assets/js/ parse cleanly via `node --check`
    assert '<script type="module" src="/assets/js/app.js' in html
    node = shutil.which("node")
    if node:
        js_files = sorted(JS_DIR.glob("*.js"))
        assert js_files, "No ES module files found under frontend/assets/js/"
        for js_path in js_files:
            res = subprocess.run([node, "--check", str(js_path)], capture_output=True, text=True, timeout=30, check=False)
            assert res.returncode == 0, f"{js_path.name}: {res.stderr}"


def test_frontend_preview_modal_and_continuation_behavior_in_node() -> None:
    app_js = APP_JS.read_text(encoding="utf-8")

    preview_fns = [
        _extract_js_function(app_js, name)
        for name in (
            "getArtifactExtension",
            "getArtifactDisplayName",
            "appendInlineParam",
            "stripInlineParam",
            "isSafeSameOriginArtifactUrl",
            "revokeFilePreviewObjectUrls",
            "downloadArtifactFile",
            "closeFilePreviewModal",
            "setFilePreviewSizeBadge",
            "renderFilePreviewStatus",
            "previewStlInViewport",
            "openFilePreviewModal",
            "renderArtifactPreviewLinks",
        )
    ]

    cad_block_match = re.search(
        r'    let cadContextGoal = "exact_replica";.*?document\.getElementById\("btnRunCadAgent"\)\.addEventListener\(.*?\n    \}\)\);\n',
        app_js,
        re.S,
    )
    assert cad_block_match is not None

    cad_context_uri = CAD_CONTEXT_JS.resolve().as_uri()

    _run_node(
        f"""
import assert from "node:assert";
import {{
  CAD_GOAL_HINTS,
  CAD_FEATURE_FLAG_LABELS,
  CAD_MAX_MEASUREMENTS,
  CAD_FACE_SPECS,
  getCadContinuationTarget as getCadContinuationTargetCore,
  isCadJobRevisable,
  buildMissedFacePrompt,
}} from {json.dumps(cad_context_uri)};
"""
        + r"""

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
    placeholder: "",
    href: "",
    src: "",
    alt: "",
    title: "",
    download: "",
    checked: false,
    disabled: false,
    hidden: false,
    open: false,
    tabIndex: 0,
    naturalWidth: 400,
    naturalHeight: 300,
    style: {},
    dataset: {},
    attrs: {},
    children: [],
    parentNode: null,
    listeners: {},
    classList: makeClassList(),
    setAttribute(k, v) { this.attrs[k] = String(v); if (k === "href") this.href = String(v); },
    getAttribute(k) { return this.attrs[k] ?? (k === "href" ? this.href : null); },
    removeAttribute(k) { delete this.attrs[k]; if (k === "href") this.href = ""; },
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    dispatch(type, ev = {}) {
      for (const fn of this.listeners[type] || []) fn({ target: this, currentTarget: this, preventDefault() {}, ...ev });
    },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    replaceChildren(...kids) { this.children = []; for (const k of kids) this.appendChild(k); },
    scrollIntoView() {},
    focus() {},
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children || []) {
          if (sel === 'button[role="radio"]' && c.tagName === "BUTTON" && c.attrs.role === "radio") out.push(c);
          if (sel === ".cad-flag-chip" && c.className.split(/\s+/).includes("cad-flag-chip")) out.push(c);
          if (sel === ".cad-meas-row" && c.className.split(/\s+/).includes("cad-meas-row")) out.push(c);
          if (sel === ".cad-meas-row.invalid" && c.className.split(/\s+/).includes("cad-meas-row") && c.classList.contains("invalid")) out.push(c);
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
for (const id of [
  "filePreviewModal", "filePreviewTitle", "filePreviewTypeBadge", "filePreviewSizeBadge",
  "filePreviewOpenRaw", "btnFilePreviewDownload", "btnCloseFilePreview", "filePreviewToolbar", "filePreviewBody",
  "cadViewerDimsHud", "viewerDimsHud", "cadViewportPanel", "viewportPanel",
  "cadContinuationBar", "cadContinueModeGroup", "btnCadModeContinue", "btnCadModeFresh",
  "btnCadClearAndFresh", "cadContinuationSummary", "cadNotesLabel", "cadContinueError",
  "cadGoalGroup", "cadGoalHint", "cadContextDrawer", "cadContextBadge", "cadPurpose",
  "cadFeatureFlagsGroup", "btnAddCadMeasurement", "cadMeasurementsList", "cadMeasurementsError",
  "btnResetCadContext", "cadMaxAttempts", "cadIncludeScanPhotos", "cadScanPhotoCount",
  "cadMeasurementMm", "cadConfirmScale1to1", "cadPartName", "cadMaterial", "cadNotes",
  "cadAiProvider", "cadAiModel", "cadRequireReview", "btnRunCadAgent",
]) {
  reg(id, id.startsWith("btn") ? "button" : "div");
}
els.cadMaxAttempts.value = "8";
els.cadScanPhotoCount.value = "8";
els.cadMaterial.value = "PETG";
els.cadAiProvider.value = "claude_code";
els.cadRequireReview.checked = true;
els.cadContinuationBar.hidden = true;
els.cadContinueError.hidden = true;
els.cadMeasurementsError.hidden = true;
els.filePreviewSizeBadge.hidden = true;
els.filePreviewOpenRaw.hidden = true;

const document = {
  getElementById: (id) => els[id] || null,
  createElement: (tag) => makeEl(tag),
};
const location = { origin: "https://studio.local:8443" };
const filePreviewModal = els.filePreviewModal;
const FILE_PREVIEW_MAX_TEXT_BYTES = 512 * 1024;
const FILE_PREVIEW_IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".webp"]);
const FILE_PREVIEW_TEXT_EXTS = new Set([
  ".md", ".txt", ".log", ".json", ".py", ".scad", ".sc", ".step", ".stp",
  ".csv", ".yaml", ".yml", ".xml", ".html", ".htm", ".svg", ".toml",
]);
const FILE_PREVIEW_UNSAFE_RAW_EXTS = new Set([".html", ".htm", ".svg", ".xml"]);
const filePreviewState = { reqId: 0, objectUrls: [], rawUrl: "", filename: "" };

let activeTab = "extensions";
let currentSession = { id: "scan_1" };
let activeCadJobObj = null;
const cadAgentStatus = null;
const cadJobStlUrl = () => null;
const selectedCadAdapter = "solidcraft";
const openedModals = [];
const closedModals = [];
const revokedUrls = [];
const loadedCadStls = [];
const switchedTabs = [];
const fetchedUrls = [];
const sentRequests = [];
let confirmCalls = 0;
let confirmAnswer = true;
const confirm = () => { confirmCalls += 1; return confirmAnswer; };

let nextBlobId = 1;
URL.createObjectURL = () => `blob:mock-${nextBlobId++}`;
URL.revokeObjectURL = (u) => revokedUrls.push(u);

const formatBytes = (n) => n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
const openModal = (m) => openedModals.push(m.id);
const closeModal = (m) => closedModals.push(m.id);
const switchTab = (t) => { activeTab = t; switchedTabs.push(t); };
const loadSTLIntoCadViewer = (url) => loadedCadStls.push(url);
const loadSTLIntoViewer = (url) => loadedCadStls.push("scan:" + url);
const clickHiddenLink = () => {};
const triggerDownload = () => {};
const showToast = () => {};
const withButtonBusy = (_btn, _label, fn) => fn();
const handleCadAgentForbidden = () => false;
const renderCadJobDetail = () => {};
const fetchCadAgentStatus = async () => {};
const selectCadAgentJob = async () => {};

globalThis.fetch = async (url, opts) => {
  fetchedUrls.push([url, opts]);
  if (url.includes("evil.html")) {
    const buf = new TextEncoder().encode("<script>alert(1)</script>").buffer;
    return { ok: true, status: 200, arrayBuffer: async () => buf };
  }
  if (url.includes("huge.log")) {
    const buf = new Uint8Array(600 * 1024).fill(65).buffer;
    return { ok: true, status: 200, arrayBuffer: async () => buf };
  }
  if (url.includes("shot.png")) {
    return { ok: true, status: 200, blob: async () => ({ size: 1234, type: "image/png" }) };
  }
  if (url.includes("doc.pdf")) {
    const buf = new TextEncoder().encode("%PDF-1.4").buffer;
    return { ok: true, status: 200, arrayBuffer: async () => buf };
  }
  return { ok: false, status: 404 };
};

const projectFetch = async (url, init) => {
  sentRequests.push([url, JSON.parse(init.body)]);
  return { ok: true, json: async () => ({ job_id: "cad_new", revision: 2 }) };
};
"""
        + "\n".join(preview_fns)
        + "\n"
        + cad_block_match.group(0)
        + r"""
(async () => {
  // 1. HTML preview omits Open Raw and renders text safely in <pre> via textContent
  await openFilePreviewModal({ url: "/api/sessions/scan_1/artifacts/evil.html", name: "evil.html" });
  assert.strictEqual(openedModals.at(-1), "filePreviewModal");
  assert.strictEqual(els.filePreviewOpenRaw.hidden, true);
  assert.ok(fetchedUrls.at(-1)[0].includes("inline=1"));
  assert.strictEqual(fetchedUrls.at(-1)[1].credentials, "same-origin");
  const pre = els.filePreviewBody.children.find((c) => c.tagName === "PRE");
  assert.ok(pre && pre.textContent === "<script>alert(1)</script>");

  // 2. Large text file truncates at 512 KB with banner note
  await openFilePreviewModal({ url: "/api/sessions/scan_1/artifacts/huge.log", name: "huge.log" });
  assert.strictEqual(els.filePreviewOpenRaw.hidden, false);
  const note = els.filePreviewBody.children.find((c) => c.className === "file-preview-note");
  assert.ok(note && note.textContent.includes("truncated"));
  const hugePre = els.filePreviewBody.children.find((c) => c.tagName === "PRE");
  assert.strictEqual(hugePre.textContent.length, 512 * 1024);

  // 3. Image preview fetches blob, creates object URL, supports zoom Fit/100%/200%, revokes on close
  await openFilePreviewModal({ url: "/api/sessions/scan_1/artifacts/shot.png", name: "shot.png" });
  assert.strictEqual(els.filePreviewOpenRaw.hidden, false);
  assert.strictEqual(filePreviewState.objectUrls.length, 1);
  const createdImgUrl = filePreviewState.objectUrls[0];
  const zoomButtons = els.filePreviewToolbar.children[0].children;
  assert.deepStrictEqual(zoomButtons.map((b) => b.textContent), ["Fit", "100%", "200%"]);
  zoomButtons[2].dispatch("click");
  assert.strictEqual(zoomButtons[2].getAttribute("aria-pressed"), "true");
  closeFilePreviewModal();
  assert.ok(revokedUrls.includes(createdImgUrl));
  assert.strictEqual(filePreviewState.objectUrls.length, 0);

  // 4. PDF preview uses sandboxed iframe and revokes blob URL on close
  await openFilePreviewModal({ url: "/api/sessions/scan_1/artifacts/doc.pdf", name: "doc.pdf" });
  const frame = els.filePreviewBody.children.find((c) => c.tagName === "IFRAME");
  assert.ok(frame && frame.getAttribute("sandbox") === "");
  const createdPdfUrl = filePreviewState.objectUrls[0];
  closeFilePreviewModal();
  assert.ok(revokedUrls.includes(createdPdfUrl));

  // 5. STL preview shows View in 3D Viewport button which loads STL into CAD viewport & closes modal
  await openFilePreviewModal({ url: "/api/extensions/slicer/jobs/j1/artifacts/part.stl", name: "part.stl" });
  assert.strictEqual(els.filePreviewOpenRaw.hidden, true);
  const card = els.filePreviewBody.children[0];
  const btnRow = card.children[2];
  const viewBtn = btnRow.children[0];
  assert.ok(viewBtn.textContent.includes("View in 3D Viewport"));
  viewBtn.dispatch("click");
  assert.deepStrictEqual(loadedCadStls, ["/api/extensions/slicer/jobs/j1/artifacts/part.stl"]);
  assert.strictEqual(switchedTabs.at(-1), "cad-agent");
  assert.strictEqual(closedModals.at(-1), "filePreviewModal");

  // 6. Card 3 Continuation UX: no CAD job -> hidden bar, Fresh run includes max_attempts
  syncCadContinuationBar();
  assert.strictEqual(els.cadContinuationBar.hidden, true);
  els.cadMaxAttempts.value = "10";
  sentRequests.length = 0;
  await els.btnRunCadAgent.dispatch("click");
  assert.strictEqual(sentRequests.length, 1);
  assert.strictEqual(sentRequests[0][0], "/api/cad-agent/run");
  assert.strictEqual(sentRequests[0][1].max_attempts, 10);

  // 7. Existing CAD job -> bar visible, defaults to Continue mode, validates empty instructions
  activeCadJobObj = {
    id: "cad_existing_1",
    scan_id: "scan_1",
    status: "completed",
    revision_count: 2,
    attempt_count: 5,
    deviation: { grade: "WARN" },
  };
  syncCadContinuationBar();
  assert.strictEqual(els.cadContinuationBar.hidden, false);
  assert.strictEqual(els.btnRunCadAgent.textContent, "✨ Continue Refining CAD");
  assert.ok(els.cadContinuationSummary.textContent.includes("cad_existing_1"));
  assert.ok(els.cadContinuationSummary.textContent.includes("Rev #2"));
  assert.ok(els.cadContinuationSummary.textContent.includes("Grade WARN"));

  els.cadNotes.value = "";
  sentRequests.length = 0;
  await els.btnRunCadAgent.dispatch("click");
  assert.strictEqual(sentRequests.length, 0);
  assert.strictEqual(els.cadContinueError.hidden, false);

  // 8. Continue mode with instructions sends POST /api/cad-agent/jobs/{id}/request-changes
  els.cadNotes.value = "Add the AC prong cutouts on top";
  els.cadIncludeScanPhotos.checked = true;
  els.cadScanPhotoCount.value = "12";
  els.cadMaxAttempts.value = "12";
  await els.btnRunCadAgent.dispatch("click");
  assert.strictEqual(sentRequests.length, 1);
  assert.strictEqual(sentRequests[0][0], "/api/cad-agent/jobs/cad_existing_1/request-changes");
  assert.deepStrictEqual(sentRequests[0][1], {
    instructions: "Add the AC prong cutouts on top",
    include_scan_photos: true,
    scan_photo_count: 12,
    max_attempts: 12,
  });

  // 9. Clear & Start Fresh confirms once, clears notes, switches to fresh mode
  els.cadNotes.value = "stale follow-up";
  confirmAnswer = true;
  els.btnCadClearAndFresh.dispatch("click");
  assert.strictEqual(confirmCalls, 1);
  assert.strictEqual(els.cadNotes.value, "");
  assert.strictEqual(els.cadContinuationBar.hidden, true);
  assert.strictEqual(els.btnRunCadAgent.textContent, "✨ AI Mesh → CAD");

  // 10. Project switch reset resets max_attempts to 8 and hides bar
  els.cadMaxAttempts.value = "12";
  resetCadContinuationState();
  assert.strictEqual(els.cadMaxAttempts.value, "8");
  assert.strictEqual(els.cadContinuationBar.hidden, true);
})().catch((err) => { console.error(err); process.exit(1); });
""",
        esm=True,
    )
