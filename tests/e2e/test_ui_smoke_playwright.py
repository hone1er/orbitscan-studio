# SPDX-License-Identifier: AGPL-3.0-or-later
"""10-flow headless Chromium Playwright smoke suite for OrbitScan Studio.

Runs against a single ephemeral local `uvicorn` instance backed by an isolated
`tmp_path` `SCANS_DIR`, blocking all non-localhost network requests to prove
100% offline local Three.js and asset delivery across core and Wave 5 Calm UX flows.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterator, List
from urllib.parse import urlparse

import pytest
import trimesh

playwright_sync = pytest.importorskip("playwright.sync_api")

REPO_ROOT = Path(__file__).resolve().parents[2]

# 1x1 transparent PNG for mocked QR image responses
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

_SERVER_BOOTSTRAP = r"""
import os, sys
from pathlib import Path

scans_dir = Path(sys.argv[1])
port = int(sys.argv[2])
scans_dir.mkdir(parents=True, exist_ok=True)

os.environ["ORBITSCAN_SKIP_OSASCRIPT"] = "1"
os.environ["ORBITSCAN_SKIP_SLICER_LAUNCH"] = "1"
os.environ["ORBITSCAN_DISABLE_BG_LOOPS"] = "1"
os.environ.pop("ORBITSCAN_API_TOKEN", None)
os.environ.pop("ORBITSCAN_SCANS_DIR", None)

import uvicorn
import backend.cad_agent as cad_agent
import backend.extensions as extensions
import backend.notifier as notifier
import backend.pipelines as pipelines
import backend.printer_profiles as printer_profiles
import backend.rig_controller as rig_controller
import backend.server as server

for mod in (server, cad_agent, extensions, pipelines, notifier, printer_profiles):
    mod.SCANS_DIR = scans_dir
server.WORKFLOW_PREFS_FILE = scans_dir / "_workflow_prefs.json"
rig_controller.RigController._names_path = (
    lambda self: self._names_path_getter() if self._names_path_getter is not None else scans_dir / "_rig_names.json"
)
rig_controller.RigController._state_path = (
    lambda self: self._state_path_getter() if self._state_path_getter is not None else scans_dir / "_rig_state.json"
)

uvicorn.run(server.app, host="127.0.0.1", port=port, log_level="warning")
"""


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(base_url: str, proc: subprocess.Popen[str], timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise RuntimeError(f"Ephemeral uvicorn exited early ({proc.returncode}): {out}\n{err}")
        try:
            with urllib.request.urlopen(f"{base_url}/api/config/public", timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:  # pragma: no cover - transient startup poll
            last_err = exc
        time.sleep(0.1)
    raise TimeoutError(f"Ephemeral uvicorn did not become ready at {base_url}: {last_err}")


@pytest.fixture(scope="module")
def live_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Dict[str, Any]]:
    """Start one isolated ephemeral uvicorn server on 127.0.0.1 for all 10 E2E flows."""
    scans_dir = tmp_path_factory.mktemp("e2e_scans")
    port = _free_local_port()
    base_url = f"http://127.0.0.1:{port}"

    env = dict(os.environ)
    meshkit_src = str(REPO_ROOT / "tools" / "meshkit" / "src")
    prev_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(REPO_ROOT), meshkit_src, prev_py) if p)
    env["ORBITSCAN_SKIP_OSASCRIPT"] = "1"
    env["ORBITSCAN_SKIP_SLICER_LAUNCH"] = "1"
    env["ORBITSCAN_DISABLE_BG_LOOPS"] = "1"
    env.pop("ORBITSCAN_API_TOKEN", None)
    env.pop("ORBITSCAN_SCANS_DIR", None)

    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVER_BOOTSTRAP, str(scans_dir), str(port)],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_server(base_url, proc)
        yield {"base_url": base_url, "scans_dir": scans_dir, "port": port}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    """Launch one headless Chromium browser instance shared across all 10 smoke flows."""
    with playwright_sync.sync_playwright() as pw:
        launch_args = [
            "--use-gl=angle",
            "--use-angle=swiftshader",
            "--enable-unsafe-swiftshader",
        ]
        try:
            br = pw.chromium.launch(headless=True, args=launch_args)
        except Exception:  # pragma: no cover - fallback if angle flags unsupported
            br = pw.chromium.launch(headless=True)
        try:
            yield br
        finally:
            br.close()


def _open_offline_context(
    browser: Any,
    *,
    skip_onboarding: bool = True,
    viewport: Dict[str, int] | None = None,
) -> tuple[Any, Any, List[str], List[str], List[str]]:
    """Create an isolated browser context blocking every non-localhost host."""
    ctx = browser.new_context(viewport=viewport or {"width": 1440, "height": 900})
    if skip_onboarding:
        ctx.add_init_script("try { localStorage.setItem('orbitscan_onboarded_v1', '1'); } catch (_) {}")
    page = ctx.new_page()

    console_errors: List[str] = []
    page_errors: List[str] = []
    blocked_external: List[str] = []

    def _on_console(msg: Any) -> None:
        if msg.type == "error":
            console_errors.append(msg.text)

    page.on("console", _on_console)
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))

    def _block_non_local(route: Any) -> None:
        url = route.request.url
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.hostname not in ("127.0.0.1", "localhost"):
            blocked_external.append(url)
            route.abort("blockedbyclient")
            return
        route.continue_()

    page.route("**/*", _block_non_local)
    return ctx, page, console_errors, page_errors, blocked_external


def _create_project_api(base_url: str, name: str) -> str:
    req = urllib.request.Request(
        f"{base_url}/api/projects/new",
        data=json.dumps({"name": name}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        assert resp.status == 200
        return str(json.loads(resp.read().decode("utf-8"))["id"])


def _post(live_server: Dict[str, Any], path: str, body: Dict[str, Any] | None = None) -> Dict[str, Any]:
    data = json.dumps(body or {}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    req = urllib.request.Request(live_server["base_url"] + path, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        return dict(json.loads(resp.read().decode("utf-8")))


def test_flow_1_offline_boot_and_viewport_canvas(live_server: Dict[str, Any], browser: Any) -> None:
    """Flow 1: Boot offline with non-localhost hosts blocked, zero console/page errors, Three.js viewport renders."""
    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    three_loaded: List[int] = []
    page.on(
        "response",
        lambda resp: three_loaded.append(resp.status)
        if "/assets/vendor/three/three.module.min.js" in resp.url
        else None,
    )
    try:
        resp = page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        assert resp is not None and resp.status == 200

        vp = page.get_by_test_id("viewport-canvas")
        vp.wait_for(state="visible", timeout=10000)
        canvas = vp.locator("canvas")
        canvas.wait_for(state="attached", timeout=10000)

        box = canvas.bounding_box()
        assert box is not None and box["width"] > 100 and box["height"] > 100
        assert three_loaded == [200], f"Expected local three.module.min.js 200, got {three_loaded}"
        assert blocked_external == [], f"Unexpected external CDN requests: {blocked_external}"
        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
    finally:
        ctx.close()


def test_flow_2_project_switch_and_tabs_keep_viewport_healthy(live_server: Dict[str, Any], browser: Any) -> None:
    """Flow 2: Create/open project, switch Scan <-> CAD Agent tabs, verify viewport-canvas remains healthy."""
    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.get_by_test_id("viewport-canvas").locator("canvas").wait_for(state="attached", timeout=10000)

        # Create & open a named project via Stage 1 New & Pre-Flight
        page.get_by_test_id("top-new-project-btn").click()
        page.locator("#s1PartName").wait_for(state="visible", timeout=5000)
        page.locator("#s1PartName").fill("Playwright Bracket")
        page.locator("#btnS1CreateAndScan").click()
        page.wait_for_function(
            "() => (document.getElementById('studioTopProjectName')?.textContent || '').includes('Playwright Bracket')"
            " && (document.getElementById('navProjectName')?.textContent || '').includes('Playwright Bracket')",
            timeout=5000,
        )

        # Switch to CAD Agent tab and verify its 3D viewport mounts cleanly
        page.locator("#tabBtnCadAgent").click()
        page.locator("#viewCadAgent").wait_for(state="visible", timeout=5000)
        cad_canvas = page.locator("#cadViewer3d canvas")
        cad_canvas.wait_for(state="attached", timeout=5000)
        cad_box = cad_canvas.bounding_box()
        assert cad_box is not None and cad_box["width"] > 100 and cad_box["height"] > 100

        # Switch back to Scan tab and confirm viewport-canvas stays healthy
        page.locator("#tabBtnScan").click()
        vp_canvas = page.get_by_test_id("viewport-canvas").locator("canvas")
        vp_canvas.wait_for(state="visible", timeout=5000)
        scan_box = vp_canvas.bounding_box()
        assert scan_box is not None and scan_box["width"] > 100 and scan_box["height"] > 100

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_flow_3_modal_open_and_escape_dismissal(live_server: Dict[str, Any], browser: Any) -> None:
    """Flow 3: Open modal via top-nav trigger and verify Escape dismisses modal-stack cleanly."""
    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.get_by_test_id("top-projects-btn").wait_for(state="visible", timeout=10000)

        # 1. Slide-over Projects drawer opens and dismisses cleanly on Escape
        projects_drawer = page.locator("#studioProjectsDrawer")
        assert not projects_drawer.is_visible()
        page.get_by_test_id("top-projects-btn").click()
        projects_drawer.wait_for(state="visible", timeout=5000)
        assert "open" in (projects_drawer.get_attribute("class") or "")
        page.keyboard.press("Escape")
        projects_drawer.wait_for(state="hidden", timeout=5000)

        # 2. Modal dialog opened from Rig & Defaults drawer dismisses cleanly on Escape
        modal = page.locator("#connectionsModal")
        assert not modal.is_visible()
        page.get_by_test_id("open-rig-defaults-btn").click()
        page.get_by_test_id("rig-drawer-tab-hardware").click()
        page.get_by_test_id("drawer-open-connections-btn").click()
        modal.wait_for(state="visible", timeout=5000)
        assert "show" in (modal.get_attribute("class") or "")

        page.keyboard.press("Escape")
        modal.wait_for(state="hidden", timeout=5000)
        assert "show" not in (modal.get_attribute("class") or "")

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_flow_4_usage_limit_paused_card_and_resume_submit_xss_safe(
    live_server: Dict[str, Any],
    browser: Any,
) -> None:
    """Flow 4: Render mocked usage_limit paused CAD job, verify cad-action-card + cad-resume-submit & XSS safety."""
    sid = _create_project_api(live_server["base_url"], "Usage Limit Flow")
    job_id = "job_e2e_ul_01"
    xss_probe = '<img src=x onerror="window.__e2eXss=1">'
    resume_payloads: List[Dict[str, Any]] = []

    paused_job: Dict[str, Any] = {
        "id": job_id,
        "job_id": job_id,
        "scan_id": sid,
        "part_name": "Usage Limit Flow",
        "ai_provider": "claude_code",
        "model": "opus",
        "cad_adapter": "solidcraft",
        "status": "paused",
        "stage": "usage_limit",
        "pause_reason": "usage_limit",
        "can_resume": True,
        "waiting_for_agent": False,
        "process_alive": False,
        "resume_count": 0,
        "model_history": [],
        "progress": 0.52,
        "error": f"Usage limit reached {xss_probe}",
        "usage_limit": {
            "provider": "claude_code",
            "model": "opus",
            "message": f"You've hit your limit {xss_probe}",
            "retry_after_seconds": 60,
            "reset_hint": f"resets 2pm {xss_probe}",
            "detected_at": "2026-12-22T12:00:00",
            "previous_stage": "executing_cad",
            "workspace_files": ["spec.json", "model.sc"],
        },
        "artifacts": [],
        "log": ["PAUSED (USAGE LIMIT)"],
    }

    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        def _mock_status(route: Any) -> None:
            upstream = route.fetch()
            body = upstream.json()
            body["code_exec_enabled"] = True
            body["code_exec_source"] = "consent"
            body["recent_jobs"] = [paused_job]
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        def _mock_job_detail(route: Any) -> None:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(paused_job))

        def _mock_resume(route: Any) -> None:
            raw = route.request.post_data or "{}"
            payload = json.loads(raw)
            resume_payloads.append(payload)
            resumed = {
                **paused_job,
                "status": "running",
                "stage": "executing_cad",
                "pause_reason": None,
                "can_resume": False,
                "resume_count": 1,
                "ai_provider": payload.get("ai_provider", "claude_code"),
                "model": payload.get("model", "sonnet"),
            }
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": True,
                        "job_id": job_id,
                        "ai_provider": resumed["ai_provider"],
                        "model": resumed["model"],
                        "resume_count": 1,
                        "job": resumed,
                    }
                ),
            )

        page.route("**/api/cad-agent/status*", _mock_status)
        page.route(f"**/api/cad-agent/jobs/{job_id}", _mock_job_detail)
        page.route(f"**/api/cad-agent/jobs/{job_id}/resume", _mock_resume)

        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.locator("#tabBtnCadAgent").click()

        card = page.get_by_test_id("cad-action-card")
        submit = page.get_by_test_id("cad-resume-submit")
        card.wait_for(state="visible", timeout=10000)
        submit.wait_for(state="visible", timeout=5000)

        # Verify XSS payload was rendered strictly as text, never parsed as HTML/img
        assert page.evaluate("() => window.__e2eXss") is None
        assert card.locator("img").count() == 0
        card_text = card.inner_text() or ""
        assert "Paused · Limit" in card_text
        assert "hit its usage limit" in card_text

        # Submit resume and verify clean narrow wire payload (no api_key/base_url)
        submit.click()
        submit.wait_for(state="hidden", timeout=5000)
        card_after = card.inner_text() or ""
        assert "Running" in card_after
        assert len(resume_payloads) == 1
        assert "ai_provider" in resume_payloads[0]
        assert "model" in resume_payloads[0]
        assert "api_key" not in resume_payloads[0]
        assert "base_url" not in resume_payloads[0]

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_flow_5_phone_pair_status_displays_and_responds_to_api(live_server: Dict[str, Any], browser: Any) -> None:
    """Flow 5: Verify phone-pair-status displays when pairing auth is enabled and responds to pairing QR API."""
    _create_project_api(live_server["base_url"], "Phone Pair Flow")
    qr_requests: List[str] = []
    qr_should_fail = {"flag": False}

    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        def _mock_public_config(route: Any) -> None:
            upstream = route.fetch()
            body = upstream.json()
            body["auth_required"] = True
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        def _mock_auth_session(route: Any) -> None:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))

        def _mock_qr(route: Any) -> None:
            qr_requests.append(route.request.url)
            if qr_should_fail["flag"]:
                route.fulfill(status=401, content_type="application/json", body=json.dumps({"detail": "Unauthorized"}))
            else:
                route.fulfill(status=200, content_type="image/png", body=_TINY_PNG)

        page.route("**/api/config/public", _mock_public_config)
        page.route("**/api/auth/session", _mock_auth_session)
        page.route("**/api/qr*", _mock_qr)

        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        pair_status = page.get_by_test_id("phone-pair-status")

        # Live iPhone pairing lives only in Rig & Defaults -> Hardware & Rig; the top-bar iPhone chip jumps there
        page.get_by_test_id("top-phone-chip").wait_for(state="visible", timeout=10000)
        assert not pair_status.is_visible()
        page.get_by_test_id("top-phone-chip").click()
        pair_status.wait_for(state="visible", timeout=10000)
        assert page.get_by_test_id("rig-drawer-tab-hardware").get_attribute("aria-selected") == "true"

        # Sign in via Connections modal (opened from Rig & Defaults drawer) to activate live 1-scan pair=1 QR flow
        page.get_by_test_id("drawer-open-connections-btn").click()
        token_input = page.locator("#connApiTokenInput")
        if not token_input.is_visible():
            page.locator("#connAuthDrawer > summary").click()
        token_input.wait_for(state="visible", timeout=5000)
        token_input.fill("e2e-demo-token")
        page.locator("#btnSaveApiToken").click()
        page.keyboard.press("Escape")

        page.wait_for_function(
            "() => (document.querySelector('[data-testid=\"phone-pair-status\"]')?.textContent || '').includes('1-scan pairing active')",
            timeout=10000,
        )
        assert any("pair=1" in u for u in qr_requests), f"Expected pair=1 QR request, got {qr_requests}"

        # Simulate expired/unauthorized pairing QR response -> status updates cleanly
        qr_should_fail["flag"] = True
        page.get_by_test_id("top-phone-chip").click()
        page.locator("#btnRefreshPairCode").click()
        page.wait_for_function(
            "() => (document.querySelector('[data-testid=\"phone-pair-status\"]')?.textContent || '').includes('Sign in to enable 1-scan QR pairing')",
            timeout=10000,
        )

        assert blocked_external == []
        assert page_errors == []
        # Note: intentional mocked 401 on <img> emits a browser resource error in console; verify zero JS/page errors.
        assert all("TypeError" not in e and "ReferenceError" not in e for e in console_errors)
    finally:
        ctx.close()


def test_flow_6_slicer_launch_btn_handles_403_and_200_cleanly(live_server: Dict[str, Any], browser: Any) -> None:
    """Flow 6: Verify slicer-launch-btn handles mocked HTTP 403 download fallback and HTTP 200 launch cleanly."""
    sid = _create_project_api(live_server["base_url"], "Slicer Launch Flow")
    sdir: Path = live_server["scans_dir"] / sid
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((36.0, 24.0, 10.0)).export(out_dir / "calibrated_part_mm.stl")

    meta_path = sdir / "session.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["metrology"] = {
        "calibrated": True,
        "calibration_method": "handheld_known_dimension",
        "dimensions_mm": {"x": 36.0, "y": 24.0, "z": 10.0},
        "outputs": {"stl": f"/api/sessions/{sid}/files/output/calibrated_part_mm.stl"},
    }
    meta["reconstruction"] = {"status": "completed"}
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    slicer_calls: List[Dict[str, Any]] = []
    mode = {"status": 403}

    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        def _mock_open_in_slicer(route: Any) -> None:
            raw = route.request.post_data or "{}"
            slicer_calls.append({"status": mode["status"], "body": json.loads(raw)})
            if mode["status"] == 403:
                route.fulfill(
                    status=403,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "detail": "Local slicer launch requires localhost",
                            "stl_url": f"/api/sessions/{sid}/files/output/calibrated_part_mm.stl",
                        }
                    ),
                )
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"ok": True, "launched": True, "slicer": "Bambu Studio"}),
                )

        page.route(f"**/api/sessions/{sid}/open-in-slicer", _mock_open_in_slicer)

        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.wait_for_function("() => Boolean(window.__orbitscanStudio)", timeout=10000)
        page.wait_for_function(
            "() => document.getElementById('studioTopProjectName')?.textContent === 'Slicer Launch Flow'",
            timeout=10000,
        )
        assert not page.locator("#scanNextStepBar").is_visible()
        page.get_by_test_id("stage-tab-3").click()
        slicer_btn = page.get_by_test_id("s4-open-slicer-btn")
        slicer_btn.wait_for(state="visible", timeout=10000)

        # 1. Mocked HTTP 403 -> clean download fallback toast, button re-enabled, no crash
        slicer_btn.click()
        page.wait_for_function(
            "() => (document.getElementById('toastStack')?.textContent || '').includes('STL downloaded')",
            timeout=5000,
        )
        assert not slicer_btn.is_disabled()

        # 2. Mocked HTTP 200 -> clean "Opened in Bambu Studio" toast, button re-enabled
        mode["status"] = 200
        slicer_btn.click()
        page.wait_for_function(
            "() => (document.getElementById('toastStack')?.textContent || '').includes('Opened in Bambu Studio')",
            timeout=5000,
        )
        assert not slicer_btn.is_disabled()
        assert [c["status"] for c in slicer_calls] == [403, 200]

        assert blocked_external == []
        assert page_errors == []
        assert all("TypeError" not in e and "ReferenceError" not in e for e in console_errors)
    finally:
        ctx.close()


def test_flow_7_guides_hub_modal_safe_markdown_and_sandboxed_iframe(
    live_server: Dict[str, Any],
    browser: Any,
) -> None:
    """Flow 7: Guides Hub loads real GET /api/guides, searches, previews interactive viewer in sandbox="allow-scripts" iframe, closes on Escape."""
    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.get_by_test_id("open-rig-defaults-btn").wait_for(state="visible", timeout=10000)

        page.get_by_test_id("open-rig-defaults-btn").click()
        page.get_by_test_id("rig-drawer-tab-guides").click()
        page.get_by_test_id("drawer-open-guides-btn").click()
        modal = page.locator("#guidesModal")
        modal.wait_for(state="visible", timeout=5000)
        assert "show" in (modal.get_attribute("class") or "")

        # Wait for real GET /api/guides categories and catalog entries
        modal.locator('[role="tab"]').first.wait_for(state="visible", timeout=10000)
        assert modal.locator('[role="tab"]').count() >= 5
        modal.locator(".guides-list-item").first.wait_for(state="visible", timeout=10000)

        # Search query filters across categories
        search = page.locator("#guidesSearchInput")
        search.fill("wiring")
        modal.locator(".guides-search-meta").wait_for(state="visible", timeout=5000)
        assert "matching guide" in (modal.locator(".guides-search-meta").inner_text() or "")

        # Switch to Interactive Viewers tab, pick a viewer, and mount inline preview iframe
        modal.get_by_role("tab", name="Interactive Viewers").click()
        viewer_item = modal.locator('[data-guide-id="viewer-wiring"]')
        viewer_item.wait_for(state="visible", timeout=5000)
        viewer_item.click()

        preview_btn = modal.get_by_role("button", name="Preview Inline")
        preview_btn.wait_for(state="visible", timeout=5000)
        preview_btn.click()

        iframe = modal.locator("iframe")
        iframe.wait_for(state="visible", timeout=5000)
        sandbox_attr = iframe.get_attribute("sandbox") or ""
        assert sandbox_attr == "allow-scripts", f"Unexpected iframe sandbox: {sandbox_attr!r}"
        assert "allow-same-origin" not in sandbox_attr

        page.keyboard.press("Escape")
        modal.wait_for(state="hidden", timeout=5000)
        assert "show" not in (modal.get_attribute("class") or "")

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_flow_8_bench_wizard_mandatory_step0_safety_gate_and_buck_check(
    live_server: Dict[str, Any],
    browser: Any,
) -> None:
    """Flow 8: Bench Wizard enforces Step 0 dual safety checkboxes and Step 1 4.90-5.10 V buck voltage gate."""
    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        # Rig controls live only in Rig & Defaults -> Hardware & Rig; the top-bar Rig chip jumps there
        page.get_by_test_id("top-rig-chip").wait_for(state="visible", timeout=10000)
        assert not page.locator("#esp32Drawer").is_visible()
        page.get_by_test_id("top-rig-chip").click()
        page.locator("#esp32Drawer > summary").wait_for(state="visible", timeout=10000)

        open_btn = page.locator('#esp32Drawer [data-testid="open-bench-wizard-btn"]')
        open_btn.wait_for(state="visible", timeout=5000)
        open_btn.click()

        modal = page.locator("#benchWizardModal")
        modal.wait_for(state="visible", timeout=5000)
        assert "show" in (modal.get_attribute("class") or "")

        honesty = page.get_by_test_id("bench-honesty-pill")
        honesty.wait_for(state="visible", timeout=5000)
        assert "Not Yet Physically Bench-Tested" in (honesty.inner_text() or "")

        begin_btn = page.get_by_test_id("bench-begin-btn")
        chk_usb = page.get_by_test_id("bench-chk-usb")
        chk_phone = page.get_by_test_id("bench-chk-phone")

        # 0 checked -> disabled; 1 checked -> still disabled; 2 checked -> enabled
        assert begin_btn.is_disabled()
        chk_usb.check()
        assert begin_btn.is_disabled()
        chk_phone.check()
        assert not begin_btn.is_disabled()

        # Enter Step 1 and validate buck voltage window
        begin_btn.click()
        buck_input = page.get_by_test_id("bench-buck-input")
        buck_badge = page.get_by_test_id("bench-buck-badge")
        next_btn = page.get_by_test_id("bench-next-btn")
        buck_input.wait_for(state="visible", timeout=5000)

        buck_input.fill("5.40")
        assert next_btn.is_disabled()
        assert "b-fail" in (buck_badge.get_attribute("class") or "")

        buck_input.fill("5.00")
        assert "b-pass" in (buck_badge.get_attribute("class") or "")
        assert not next_btn.is_disabled()

        page.keyboard.press("Escape")
        modal.wait_for(state="hidden", timeout=5000)
        assert "show" not in (modal.get_attribute("class") or "")

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_flow_9_calm_next_action_card_ui_state_and_telemetry_honesty(
    live_server: Dict[str, Any],
    browser: Any,
) -> None:
    """Flow 9: Calm Next-Action Card renders completed ui_state, honest telemetry (no fabricated $), collapsed details, and OFF auto-fallback."""
    sid = _create_project_api(live_server["base_url"], "Calm Card Flow")
    job_id = "job_e2e_calm_01"
    completed_job: Dict[str, Any] = {
        "id": job_id,
        "job_id": job_id,
        "scan_id": sid,
        "part_name": "Calm Card Flow",
        "ai_provider": "claude_code",
        "model": "sonnet",
        "cad_adapter": "solidcraft",
        "status": "completed",
        "ui_state": "completed",
        "promoted": True,
        "stage": "export",
        "usage_telemetry": {
            "total_tokens": 14200,
            "elapsed_seconds": 38,
            "cost_source": "unavailable",
        },
        "capabilities": {
            "can_open_slicer": True,
            "can_annotate": True,
        },
        "artifacts": [],
        "log": ["Export verified"],
    }

    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        def _mock_status(route: Any) -> None:
            upstream = route.fetch()
            body = upstream.json()
            body["recent_jobs"] = [completed_job]
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        def _mock_job_detail(route: Any) -> None:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(completed_job))

        page.route("**/api/cad-agent/status*", _mock_status)
        page.route(f"**/api/cad-agent/jobs/{job_id}", _mock_job_detail)

        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.locator("#tabBtnCadAgent").click()

        card = page.get_by_test_id("cad-next-action-card")
        card.wait_for(state="visible", timeout=10000)
        card_text = card.inner_text() or ""
        assert "Ready" in card_text
        assert "Rebuilt CAD ready" in card_text
        assert "14.2k tok · 38 s" in card_text

        cost_pill = page.locator("#cadCostSummaryPill")
        cost_pill.wait_for(state="visible", timeout=5000)
        assert "$" not in (cost_pill.inner_text() or "")

        tech_details = card.locator("details.cad-next-tech")
        assert tech_details.count() == 1
        assert "Technical Details & Logs" in (tech_details.locator("summary").inner_text() or "")
        assert not tech_details.evaluate("el => el.open")

        assert not page.locator("#chkAllowAutoFallback").is_checked()

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_flow_10_mobile_375px_one_handed_zero_horizontal_overflow(
    live_server: Dict[str, Any],
    browser: Any,
) -> None:
    """Flow 10: At 375x812 viewport, Scan and Mesh -> CAD tabs have zero horizontal overflow and >=44px primary CTA."""
    sid = _create_project_api(live_server["base_url"], "Mobile 375 Flow")
    job_id = "job_e2e_mob_01"
    failed_job: Dict[str, Any] = {
        "id": job_id,
        "job_id": job_id,
        "scan_id": sid,
        "part_name": "Mobile 375 Flow",
        "ai_provider": "claude_code",
        "model": "sonnet",
        "cad_adapter": "solidcraft",
        "status": "failed",
        "ui_state": "failed_iteratable",
        "stage": "audit",
        "deviation": {"grade": "FAIL", "p95_mm": 2.85},
        "failure_guidance": {
            "category": "qa_deviation",
            "summary": "Back contour drifted from scan.",
        },
        "capabilities": {
            "can_annotate": True,
            "has_raw_scan": True,
        },
        "artifacts": [],
        "log": ["Deviation FAIL"],
    }

    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(
        browser,
        viewport={"width": 375, "height": 812},
    )
    try:
        def _mock_status(route: Any) -> None:
            upstream = route.fetch()
            body = upstream.json()
            body["recent_jobs"] = [failed_job]
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        def _mock_job_detail(route: Any) -> None:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(failed_job))

        page.route("**/api/cad-agent/status*", _mock_status)
        page.route(f"**/api/cad-agent/jobs/{job_id}", _mock_job_detail)

        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.get_by_test_id("viewport-canvas").wait_for(state="visible", timeout=10000)

        scan_scroll_w = page.evaluate("() => document.documentElement.scrollWidth")
        assert scan_scroll_w <= 375, f"Scan tab horizontal overflow at 375px: scrollWidth={scan_scroll_w}"

        page.locator("#tabBtnCadAgent").click()
        card = page.get_by_test_id("cad-next-action-card")
        card.wait_for(state="visible", timeout=10000)

        cad_scroll_w = page.evaluate("() => document.documentElement.scrollWidth")
        assert cad_scroll_w <= 375, f"CAD tab horizontal overflow at 375px: scrollWidth={cad_scroll_w}"

        primary_cta = card.locator(".cad-next-actions button").first
        primary_cta.wait_for(state="visible", timeout=5000)
        box = primary_cta.bounding_box()
        assert box is not None and box["height"] >= 44, f"Expected primary CTA height >= 44px, got {box}"

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


@pytest.fixture()
def pretend_rig() -> Iterator[Dict[str, Any]]:
    """A rig on this computer that knows two screens and remembers what it is told."""
    display = {"detected": True, "type": "screen-one", "title": "Screen one", "screen": "auto", "privacy_mode": True}
    rig: Dict[str, Any] = {"display": display, "changes": [], "refuse": False, "pairing_key": "5e" * 32}

    class Rig(BaseHTTPRequestHandler):
        def _answer(self, body: Dict[str, Any], status: int = 200) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _status(self) -> Dict[str, Any]:
            pose = {"turntable_deg": 0.0, "arm_deg": 20.0}
            return {"online": True, "firmware": "9.9.9", **pose, "display": display, "pairing_key": rig["pairing_key"]}

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/screens":
                screens = [{"id": "screen-one", "title": "Screen one"}, {"id": "screen-two", "title": "Screen <b>two</b>"}]
                return self._answer({"screen": display["screen"], "screens": screens})
            self._answer(self._status())

        def do_POST(self) -> None:  # noqa: N802
            change = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/config" and change.keys() & {"screen", "privacy_mode"}:
                if rig["refuse"]:
                    return self._answer({"error": "unknown"}, 400)
                rig["changes"].append(change)
                display.update(change)
            self._answer(self._status())

        def log_message(self, *_args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Rig)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield {**rig, "url": f"http://127.0.0.1:{server.server_port}", "state": rig}
    finally:
        server.shutdown()
        server.server_close()


def test_choose_the_screen_of_the_rig(live_server: Dict[str, Any], browser: Any, pretend_rig: Dict[str, Any]) -> None:
    """The rig card lists the screens the rig knows, and passes the choice and the privacy switch on to it."""
    ctx, page, console_errors, page_errors, _blocked = _open_offline_context(browser)

    def _wait_for_message(title: str, text: str) -> None:
        shown = "([title, text]) => document.querySelector(`#toastStack [data-toast-title='${title}']`)?.textContent.includes(text)"
        page.wait_for_function(shown, arg=[title, text], timeout=5000)

    try:
        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        assert _post(live_server, "/api/rig/connect", {"url": pretend_rig["url"]})["connected"] is True
        page.reload(wait_until="domcontentloaded")
        page.evaluate("() => { document.getElementById('esp32Drawer').open = true; }")
        page.wait_for_function("() => document.querySelectorAll('#rigScreenSelect option').length === 4", timeout=10000)
        options = page.eval_on_selector_all("#rigScreenSelect option", "all => all.map(o => o.textContent)")
        assert options == [
            "Find it automatically",
            "Screen one",
            "Screen <b>two</b>",
            "None, or only the small 1602 text display",
        ]
        assert page.eval_on_selector("#rigScreenSelect", "s => s.value") == "auto"
        assert page.eval_on_selector("#chkRigPrivacy", "c => c.checked") is True
        assert page.eval_on_selector("#chkRigPairing", "c => c.checked") is True
        assert page.eval_on_selector("#rigPairingRow", "row => row.style.display") == "flex"
        assert page.eval_on_selector("#rigSideLcdBadge", "b => b.textContent + ' / ' + b.title") == "Screen ✓ / Screen one"

        choose = "([id, value]) => { const s = document.getElementById(id); if (s.type === 'checkbox') s.checked = value; else s.value = value; s.dispatchEvent(new Event('change', {bubbles: true})); }"
        page.evaluate(choose, ["rigScreenSelect", "screen-two"])
        _wait_for_message("Saved", "Screen: Screen <b>two</b>")
        page.evaluate(choose, ["chkRigPrivacy", False])
        deadline = time.monotonic() + 5
        while len(pretend_rig["changes"]) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert pretend_rig["changes"] == [{"screen": "screen-two"}, {"privacy_mode": False}]
        _wait_for_message("Saved", "The Wi-Fi name and address are always visible.")

        # Whether a phone can be paired there is not up to the rig
        page.evaluate(choose, ["chkRigPairing", False])
        _wait_for_message("Saved", "The rig no longer shows pairing codes.")
        assert _post(live_server, "/api/rig/connect", {"url": pretend_rig["url"]})["pairing_allowed"] is False
        assert len(pretend_rig["changes"]) == 2

        # A rig that says no: the list goes back to what the rig really uses
        pretend_rig["state"]["refuse"] = True
        page.evaluate(choose, ["rigScreenSelect", "off"])
        _wait_for_message("Not changed", "")
        assert page.eval_on_selector("#rigScreenSelect", "s => s.value") == "screen-two"

        pretend_rig["state"]["pairing_key"] = None  # Older software, which cannot show a code
        assert _post(live_server, "/api/rig/connect", {"url": pretend_rig["url"]})["pairing_allowed"] is None
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#rigScreenSelect option').length === 4", timeout=10000)
        assert page.eval_on_selector("#rigPairingRow", "row => row.style.display") == "none"
        assert page_errors == []
        assert [e for e in console_errors if "400" not in e] == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        _post(live_server, "/api/rig/disconnect")
        ctx.close()


def test_studio_says_when_a_phone_was_paired_at_the_rig(live_server: Dict[str, Any], browser: Any) -> None:
    _create_project_api(live_server["base_url"], "Pairing Bracket")
    ctx, page, _console_errors, page_errors, _blocked = _open_offline_context(browser)
    sockets: List[Any] = []
    asked_for_devices: List[str] = []

    def _listen(socket_of_page: Any) -> None:
        socket_of_page.connect_to_server()
        sockets.append(socket_of_page)

    page.route_web_socket(lambda url: "/ws/" in url, _listen)
    page.on("request", lambda r: asked_for_devices.append(r.url) if r.url.endswith("/api/auth/devices") else None)
    try:
        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        deadline = time.monotonic() + 10
        while not sockets and time.monotonic() < deadline:  # Until the project is open
            page.wait_for_timeout(50)
        before = len(asked_for_devices)
        sockets[-1].send(json.dumps({"type": "paired_at_rig", "device_name": "Bench <b>phone</b>"}))
        toast = page.locator("#toastStack [data-toast-title='Phone paired at the rig']")
        toast.wait_for(state="visible", timeout=5000)
        assert "Bench <b>phone</b> can use your Studio now." in toast.text_content()
        assert len(asked_for_devices) == before + 1
        assert page_errors == []
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_a_scan_started_at_the_rig_takes_as_many_photos_as_set_there(
    live_server: Dict[str, Any], browser: Any, pretend_rig: Dict[str, Any]
) -> None:
    """The Studio page and the phone page use the number from the menu of the rig, or their own when it has none.

    It does not count for a rehearsal without a phone, nor when the arm is moved by hand.
    """
    _create_project_api(live_server["base_url"], "Knob Bracket")
    assert _post(live_server, "/api/rig/connect", {"url": "mock://simulator"})["connected"] is True
    studio_ctx, studio, _console_errors, studio_errors, _blocked = _open_offline_context(browser)
    phone_ctx, phone, _console_errors, phone_errors, _blocked = _open_offline_context(browser)
    started: List[Dict[str, Any]] = []

    def _start(route: Any) -> None:
        started.append(json.loads(route.request.post_data))
        route.fulfill(status=409, content_type="application/json", body='{"detail": "Only a test"}')

    def _press(pages: List[Any], photos: int = 0) -> List[Any]:
        """What each page starts, and whether it says that the number of photos comes from the rig."""
        started.clear()
        said = [False] * len(pages)
        _post(live_server, "/api/rig/button-trigger", {"action": "start_scan", **({"photos": photos} if photos else {})})
        deadline = time.monotonic() + 10
        while len(started) < len(pages) and time.monotonic() < deadline:  # The phone counts down first
            pages[-1].wait_for_timeout(50)
            text = f"Taking {photos} photos, as set on the rig."
            said = [before or text in page.text_content("body") for before, page in zip(said, pages, strict=True)]
        scans = [(s["manual_arm"], s.get("elevation_angles"), s["shots_per_ring"]) for s in started]
        return [(*scan, told) for scan, told in zip(scans, said, strict=True)]

    try:
        for page in (studio, phone):
            page.route("**/auto-scan/start", _start)
        studio.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        project_is_open = "() => document.getElementById('navProjectName')?.textContent.includes('Knob Bracket')"
        studio.wait_for_function(project_is_open, timeout=10000)
        studio.wait_for_function("() => document.getElementById('connSseBadge')?.textContent.includes('Live')")
        assert _press([studio], photos=180) == [(False, [20, 48], 6, False)]
        assert started[0]["dry_run"] is True

        assert _post(live_server, "/api/rig/connect", {"url": pretend_rig["url"]})["connected"] is True
        phone.add_init_script(
            """navigator.mediaDevices.getUserMedia = async () => {
                const canvas = Object.assign(document.createElement('canvas'), {width: 640, height: 480});
                canvas.getContext('2d').fillRect(0, 0, 640, 480);
                return canvas.captureStream(5);
            };"""
        )
        phone.goto(live_server["base_url"] + "/phone", wait_until="domcontentloaded", timeout=15000)
        phone.locator("#btnStart").click()
        phone.wait_for_function("() => cameraStarted && ws?.readyState === WebSocket.OPEN", timeout=10000)

        both = [studio, phone]
        assert _press(both, photos=36) == 2 * [(False, [18, 50], 18, True)]
        assert _press(both) == 2 * [(False, [15, 30, 46, 62], 18, False)]
        by_hand = "() => document.querySelector('[id$=ArmModeGroup] button[data-mode=manual]').click()"
        for page in both:
            page.evaluate(by_hand)
        assert _press(both, photos=72) == 2 * [(True, None, 18, False)]
        assert studio_errors + phone_errors == []
    finally:
        _post(live_server, "/api/rig/disconnect")
        for page, ctx in ((studio, studio_ctx), (phone, phone_ctx)):
            page.unroute_all(behavior="ignoreErrors")
            ctx.close()
