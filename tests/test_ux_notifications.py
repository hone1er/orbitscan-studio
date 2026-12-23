# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automated regression tests for Onboarding UX, Mac-vs-iPhone clarity,
<select> chevron padding, background processing reassurance, 1-click rescale UI,
and backend recon_complete / recon_failed notifications.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import notifier, server

ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "frontend" / "index.html"
JS_DIR = ROOT / "frontend" / "assets" / "js"
PHONE_HTML = ROOT / "frontend" / "phone.html"


def _read_studio_frontend() -> str:
    return "\n".join(
        [
            INDEX_HTML.read_text(encoding="utf-8"),
            *(p.read_text(encoding="utf-8") for p in sorted(JS_DIR.glob("*.js"))),
        ]
    )


def test_onboarding_order_connect_iphone_last_and_modes() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")

    pills = re.findall(
        r'<button[^>]*class="onboard-step-pill[^"]*"[^>]*data-ob-step="(\d+)"[^>]*>(.*?)</button>',
        html,
        re.DOTALL,
    )
    assert [int(n) for n, _ in pills] == [1, 2, 3], f"Expected 3 onboarding steps, got {pills}"
    assert "Scan Mode" in pills[0][1] and "Printer" in pills[0][1]
    assert "AI" in pills[1][1] and "CAD" in pills[1][1]
    assert "Connect iPhone" in pills[2][1]

    # Step 1 pane includes all 4 scan modes (Handheld + Manual Ready Now, AutoRig Compact/XL WIP) + printer & print plates
    pane1 = re.search(r'data-ob-pane="1">(.*?)<!-- Step 2:', html, re.DOTALL)
    assert pane1 is not None
    p1 = pane1.group(1)
    assert 'data-hw-choice="handheld"' in p1
    assert "Handheld (No Mat" in p1
    assert 'data-hw-choice="manual"' in p1
    assert "Manual Upgradeable Lazy Susan ($0)" in p1
    assert 'data-hw-choice="compact"' in p1
    assert 'data-hw-choice="xl_450"' in p1
    assert "Ready Now" in p1
    assert "WIP · Untested" in p1
    assert 'id="onboardPrinterSelect"' in p1
    assert 'id="btnOnboardPrintScanner"' in p1

    # Step 2 pane is optional AI & CAD with Skip for Later button
    pane2 = re.search(r'data-ob-pane="2">(.*?)<!-- Step 3:', html, re.DOTALL)
    assert pane2 is not None
    p2 = pane2.group(1)
    assert 'id="onboardAiProvider"' in p2
    assert 'id="onboardCadAdapter"' in p2
    assert 'id="btnOnboardSkipAi"' in p2

    # Step 3 pane is Connect iPhone & Start First Scan (LAST)
    pane3 = re.search(r'data-ob-pane="3">(.*?)</div>\s*<div class="onboard-footer">', html, re.DOTALL)
    assert pane3 is not None
    p3 = pane3.group(1)
    assert 'id="onboardQrImg"' in p3
    assert "USB-C Direct" in p3
    assert 'id="btnOnboardDiagnostics"' in p3


def test_select_chevron_padding_and_visual_polish_css() -> None:
    for path in (INDEX_HTML, PHONE_HTML):
        html = path.read_text(encoding="utf-8")
        assert "appearance: none;" in html, f"Missing appearance: none in {path.name}"
        assert "-webkit-appearance: none;" in html, f"Missing -webkit-appearance: none in {path.name}"
        assert "background-position: right 12px center;" in html, f"Missing right 12px chevron inset in {path.name}"
        assert "padding-right: 36px;" in html, f"Missing 36px right padding on <select> in {path.name}"
        assert "data:image/svg+xml" in html, f"Missing inline SVG chevron in {path.name}"
        assert 'name="mobile-web-app-capable"' in html, f"Missing mobile-web-app-capable meta in {path.name}"

        # No inline select padding that collapses right padding below 28px
        for m in re.finditer(r"<select[^>]*style=\"([^\"]+)\"[^>]*>", html):
            style = m.group(1)
            assert "padding:5px 9px" not in style.replace(" ", "")
            assert "padding:6px 8px" not in style.replace(" ", "")

    idx = INDEX_HTML.read_text(encoding="utf-8")
    # Mobile media query preserves 36px right padding on select
    assert "padding: 11px 36px 11px 12px;" in idx
    # Crushed thumbnail regression guard on .filmstrip / .frame-card
    assert "grid-auto-rows: max-content;" in idx
    assert "align-content: start;" in idx
    assert "min-height: 186px;" in idx
    # Toast explicit dismiss button & opaque phone start gate
    assert "toast-close" in idx
    phone = PHONE_HTML.read_text(encoding="utf-8")
    assert "z-index: 25;" in phone


def test_mac_vs_iphone_role_badges_bg_reassurance_and_rescale_ui() -> None:
    idx = _read_studio_frontend()
    phone = PHONE_HTML.read_text(encoding="utf-8")

    # Crisp visual role badges across desktop and mobile
    assert "On Your Mac" in idx
    assert "On Your iPhone" in idx
    assert "role-mac" in idx and "role-iphone" in idx
    assert "On Your iPhone" in phone
    assert "Processing on Your Mac" in phone

    # Calm background processing reassurance banner
    assert 'id="reconBgBanner"' in idx
    assert (
        "Processing on your Mac in the background — safe to switch tabs or close this window. "
        "We'll notify you when your STL is ready."
    ) in idx
    assert 'id="phoneBgBanner"' in phone
    assert "Processing on your Mac in the background" in phone

    # Browser Web Notifications API + mutable chime + completion banner + reload recovery
    assert "Notification.requestPermission" in idx
    assert "new Notification(" in idx
    assert "playReconCompleteChime" in idx
    assert "reconChimeMuted" in idx
    assert 'id="btnEnableBrowserNotif"' in idx
    assert 'id="btnToggleReconChime"' in idx
    assert 'id="reconDoneBanner"' in idx
    assert "orbitscan_last_session_id" in idx
    assert "pollActiveReconstructionStatus" in idx
    assert 'id="btnClearAlertLog"' in idx

    # 1-Click Uncalibrated Handheld Rescale card + dynamic handheld card headings
    assert 'id="uncalibratedRescaleCard"' in idx
    assert "Set 1 Known Dimension (mm)" in idx
    assert 'id="rescaleAxisSelect"' in idx
    for axis in ("longest", "x", "y", "z"):
        assert f'value="{axis}"' in idx
    assert 'id="rescaleKnownMm"' in idx
    assert 'id="btnApplyRescale"' in idx
    assert "/rescale" in idx
    assert 'id="buildCardTitle"' in idx
    assert 'id="viewportCardTitle"' in idx
    assert "syncScanCardHeadings" in idx
    assert "3D Mesh Viewport (Scale Pending)" in idx
    assert 'block: "end"' in idx

    # /phone handheld-adaptive preflight tips + compact non-clipping camera row
    assert 'value="handheld"' in phone
    assert "syncPhoneScanModeTips" in phone
    assert 'id="preflightStep1"' in phone
    assert 'id="preflightStep2"' in phone
    assert 'id="preflightStep3"' in phone
    assert "Rear Lens (Auto)" in phone
    assert ".controls .camera-row" in phone


def test_notifier_recon_events_and_clear_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(notifier, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_SKIP_OSASCRIPT", "1")
    notifier.reset_status_watcher_state()

    assert notifier.EVENT_TOGGLE_KEY["recon_complete"] == "notify_handoff"
    assert notifier.EVENT_TOGGLE_KEY["recon_failed"] == "notify_need_help"
    assert "recon_complete" in notifier.EVENT_SUBTITLE
    assert "recon_failed" in notifier.EVENT_SUBTITLE
    assert "recon_complete" in notifier.EVENT_NTFY_TAGS
    assert "recon_failed" in notifier.EVENT_NTFY_TAGS

    captured_http: List[Dict[str, Any]] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, content=None, headers=None, json=None):
            captured_http.append({"url": url, "content": content, "headers": headers, "json": json})
            return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    notifier.save_config({
        "enabled": True,
        "macos_alerts": True,
        "ntfy_topic": "orbitscan-ux-test",
        "ntfy_server": "https://ntfy.example.com",
    })

    ev_ok = asyncio.run(
        notifier.notify_event(
            "recon_complete",
            "scan_bracket",
            "OrbitScan: Bracket STL ready",
            "84.2 × 42.1 × 19.5 mm (Calibrated)",
            dedupe_key="scan_bracket:recon_complete:1001",
        )
    )
    assert ev_ok["delivered"] is True
    assert ev_ok["event_type"] == "recon_complete"

    ev_fail = asyncio.run(
        notifier.notify_event(
            "recon_failed",
            "scan_bracket",
            "OrbitScan Build Failed: Bracket",
            "Insufficient overlap",
            dedupe_key="scan_bracket:recon_failed:1002",
        )
    )
    assert ev_fail["delivered"] is True
    assert ev_fail["event_type"] == "recon_failed"

    # recon_failed uses high priority on ntfy
    fail_call = next(c for c in captured_http if "Build Failed" in str(c["headers"].get("Title", "")))
    assert fail_call["headers"]["Priority"] == "high"

    # POST /api/notifications/clear empties recent_events while keeping config
    test_app = FastAPI()
    test_app.include_router(notifier.router)
    with TestClient(test_app) as client:
        assert len(notifier.load_state()["recent_events"]) == 2
        res = client.post("/api/notifications/clear")
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["recent_events"] == []
        assert body["config"]["ntfy_topic"] == "orbitscan-ux-test"
        assert notifier.load_state()["recent_events"] == []


def test_reconstruction_worker_emits_recon_complete_and_recon_failed_notifications(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(notifier, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_SKIP_OSASCRIPT", "1")

    sid = "scan_notif_test"
    sdir = scans_dir / sid
    (sdir / "frames").mkdir(parents=True, exist_ok=True)
    (sdir / "output").mkdir(parents=True, exist_ok=True)
    frame_file = sdir / "frames" / "f001.jpg"
    frame_file.write_bytes(b"\xff\xd8\xff\xd9")

    session_doc = {
        "id": sid,
        "name": "Heater Cover",
        "mat_preset": "standard",
        "printer_scale_factor": 1.0,
        "frames": [{"id": "f001", "filename": "f001.jpg", "analysis": {"verdict": "pass"}}],
        "reconstruction": {"status": "running", "progress": 0.05, "started_at": 1700000100.0, "log": []},
        "auto_pipeline": {"enabled": False},
    }
    (sdir / "session.json").write_text(json.dumps(session_doc))

    events_called: List[Dict[str, Any]] = []

    async def _fake_notify_event(event_type, slug, title, body, **kwargs):
        events_called.append({
            "event_type": event_type,
            "slug": slug,
            "title": title,
            "body": body,
            "kwargs": kwargs,
        })
        return {"event_type": event_type, "delivered": True}

    monkeypatch.setattr(notifier, "notify_event", _fake_notify_event)

    # 1. Success path -> triggers recon_complete
    class _FakeStdout:
        def __init__(self, raw_obj: Path):
            self._raw_obj = raw_obj
            self._lines = [
                b'{"event":"progress","fraction":0.85}\n',
                b'{"event":"completed"}\n',
                b"",
            ]

        async def readline(self) -> bytes:
            self._raw_obj.parent.mkdir(parents=True, exist_ok=True)
            self._raw_obj.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
            return self._lines.pop(0) if self._lines else b""

    class _FakeProcOk:
        pid = None
        returncode = 0
        stderr = None

        def __init__(self, raw_obj: Path):
            self.stdout = _FakeStdout(raw_obj)

        async def wait(self):
            return 0

    raw_obj_path = sdir / "raw_mesh" / "obj" / "raw_model.obj"

    async def _fake_exec_ok(*args, **kwargs):
        return _FakeProcOk(raw_obj_path)

    def _fake_calibrate(*args, **kwargs):
        return {
            "calibrated": True,
            "markers_detected_on_mesh": 16,
            "markers_total": 20,
            "dimensions_mm": {"x": 120.5, "y": 64.2, "z": 31.0},
            "rms_error_mm": 0.14,
            "triangle_count": 42000,
            "is_watertight": True,
            "volume_cm3": 88.4,
            "outputs": {},
        }

    monkeypatch.setattr(server.process_launcher, "create_async_proc", _fake_exec_ok)
    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_calibrate)

    server.hub.active_jobs[sid] = dict(session_doc["reconstruction"])
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=session_doc["frames"],
            engine="realitykit",
            detail="medium",
            sensitivity="high",
            object_masking=True,
            use_lens_undistort=False,
            z_crop_mm=0.45,
        )
    )
    assert len(events_called) == 1
    assert events_called[0]["event_type"] == "recon_complete"
    assert events_called[0]["slug"] == sid
    assert "Heater Cover" in events_called[0]["title"]
    assert "120.5 × 64.2 × 31.0 mm" in events_called[0]["body"]

    # 2. Failure path -> triggers recon_failed
    events_called.clear()

    async def _fake_exec_fail(*args, **kwargs):
        raise RuntimeError("RealityKit GPU out of memory")

    monkeypatch.setattr(server.process_launcher, "create_async_proc", _fake_exec_fail)
    server.hub.active_jobs[sid] = {
        "status": "running",
        "progress": 0.1,
        "started_at": 1700000200.0,
        "log": [],
        "cancelled": False,
    }
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=session_doc["frames"],
            engine="realitykit",
            detail="medium",
            sensitivity="high",
            object_masking=True,
            use_lens_undistort=False,
            z_crop_mm=0.45,
        )
    )
    assert len(events_called) == 1
    assert events_called[0]["event_type"] == "recon_failed"
    assert events_called[0]["slug"] == sid
    assert "Heater Cover" in events_called[0]["title"]
    assert "RealityKit GPU out of memory" in events_called[0]["body"]
    server.hub.active_jobs.pop(sid, None)


def _css_media_blocks(html: str, condition: str) -> List[str]:
    """Every @media (<condition>) block body, with nested braces balanced."""
    blocks: List[str] = []
    pos = 0
    while (match := re.search(rf"@media\s*\({re.escape(condition)}\)\s*\{{", html[pos:])) is not None:
        start = pos + match.end()
        depth = 1
        for idx in range(start, len(html)):
            if html[idx] == "{":
                depth += 1
            elif html[idx] == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(html[start:idx])
                    pos = idx + 1
                    break
        else:
            raise AssertionError(f"Unclosed @media ({condition}) block")
    return blocks


def _css_declarations(css: str, selector: str) -> Dict[str, str]:
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", css, re.DOTALL)
    assert match is not None, f"Missing {selector} rule"
    declarations: Dict[str, str] = {}
    for part in match.group(1).split(";"):
        if ":" in part:
            key, value = part.split(":", 1)
            declarations[key.strip()] = value.strip()
    return declarations


def _px(value: str) -> float:
    match = re.match(r"([\d.]+)px$", value.strip())
    assert match is not None, f"Expected a px value, got {value!r}"
    return float(match.group(1))


def test_phone_start_gate_cta_clear_of_controls_on_narrow_viewports() -> None:
    """Static proxy for 390x844: the wrapped preflight tips must not push the Start CTA under the controls deck."""
    html = PHONE_HTML.read_text(encoding="utf-8")
    media = next(
        (block for block in _css_media_blocks(html, "max-width: 420px") if ".start-gate-inner" in block),
        None,
    )
    assert media is not None, "Missing a max-width: 420px Start Gate block"

    # Bottom clearance inside the scroll container keeps the CTA above .controls.
    gate = _css_declarations(media, ".start-gate")
    assert gate["padding-bottom"].startswith("max(16px")

    # The stack is compacted enough to recover the reported overlap.
    assert _px(_css_declarations(media, ".start-gate-inner")["gap"]) <= 9
    form = _css_declarations(media, ".bench-form")
    assert _px(form["padding"]) <= 12
    assert _px(form["gap"]) <= 8
    assert _px(_css_declarations(media, ".preflight-step")["padding"].split()[0]) <= 6
    assert _px(_css_declarations(media, ".start-btn")["padding"].split()[0]) <= 12
