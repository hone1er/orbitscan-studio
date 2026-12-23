# SPDX-License-Identifier: AGPL-3.0-or-later
"""6-flow headless Chromium Playwright smoke suite for OrbitScan Studio.

Runs against a single ephemeral local `uvicorn` instance backed by an isolated
`tmp_path` `SCANS_DIR`, blocking all non-localhost network requests to prove
100% offline local Three.js and asset delivery before the frontend ES-module split.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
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
    """Start one isolated ephemeral uvicorn server on 127.0.0.1 for all 6 E2E flows."""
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
    """Launch one headless Chromium browser instance shared across all 6 smoke flows."""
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
) -> tuple[Any, Any, List[str], List[str], List[str]]:
    """Create an isolated browser context blocking every non-localhost host."""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    if skip_onboarding:
        ctx.add_init_script("localStorage.setItem('orbitscan_onboarded_v1', '1');")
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

        # Create & open a named project via the Projects modal
        page.locator("#btnProjects").click()
        modal = page.get_by_test_id("modal-stack")
        modal.wait_for(state="visible", timeout=5000)
        page.locator("#newProjectName").fill("Playwright Bracket")
        page.locator("#btnCreateProject").click()
        modal.wait_for(state="hidden", timeout=5000)
        page.wait_for_function(
            "() => (document.getElementById('navProjectName')?.textContent || '').includes('Playwright Bracket')",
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
        ctx.close()


def test_flow_3_modal_open_and_escape_dismissal(live_server: Dict[str, Any], browser: Any) -> None:
    """Flow 3: Open modal via top-nav trigger and verify Escape dismisses modal-stack cleanly."""
    ctx, page, console_errors, page_errors, blocked_external = _open_offline_context(browser)
    try:
        page.goto(live_server["base_url"], wait_until="domcontentloaded", timeout=15000)
        page.locator("#btnProjects").wait_for(state="visible", timeout=10000)

        modal = page.get_by_test_id("modal-stack")
        assert not modal.is_visible()

        page.locator("#btnProjects").click()
        modal.wait_for(state="visible", timeout=5000)
        assert "show" in (modal.get_attribute("class") or "")

        page.keyboard.press("Escape")
        modal.wait_for(state="hidden", timeout=5000)
        assert "show" not in (modal.get_attribute("class") or "")

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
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
        assert "USAGE LIMIT REACHED" in (card.inner_text() or "")

        # Submit resume and verify clean narrow wire payload (no api_key/base_url)
        submit.click()
        card.wait_for(state="hidden", timeout=5000)
        assert len(resume_payloads) == 1
        assert "ai_provider" in resume_payloads[0]
        assert "model" in resume_payloads[0]
        assert "api_key" not in resume_payloads[0]
        assert "base_url" not in resume_payloads[0]

        assert blocked_external == []
        assert page_errors == []
        assert console_errors == []
    finally:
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
        pair_status.wait_for(state="visible", timeout=10000)

        # Sign in via Connections modal to activate live 1-scan pair=1 QR flow
        page.locator("#btnConnectionsModal").click()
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
        slicer_btn = page.get_by_test_id("slicer-launch-btn")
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
