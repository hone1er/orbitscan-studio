# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for loopback printer-dispatch relay, bambu-studio double-approval fix, and resume open_questions refresh."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import extensions, extensions_advisor, pipelines, printer_bridge
from backend.server import app


def _load_bambu_ext(tmp_path: Path):
    ext_path = Path(__file__).resolve().parents[1] / "extensions" / "bambu_studio" / "server.py"
    spec = importlib.util.spec_from_file_location("bambu_ext_relay_test", ext_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    mod.JOBS_DIR = tmp_path
    mod._JOBS.clear()
    return mod


def test_printer_dispatch_token_and_loopback_relay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "http://127.0.0.1:8443")
    grant = extensions_advisor.mint_printer_dispatch_token("bambu-studio")
    assert grant["endpoint"] == "http://127.0.0.1:8443/api/extensions/internal/printer-dispatch"
    assert extensions_advisor.peek_printer_dispatch_token(grant["token"]) is True

    monkeypatch.setattr(
        printer_bridge,
        "get_active_connection_raw",
        lambda: {"id": "p1", "name": "H2C", "protocol": "bambu_lan", "use_ams": True, "ams_slot": 3},
    )
    monkeypatch.setattr(
        printer_bridge,
        "resolve_filament_selection",
        lambda *_a, **_kw: {
            "slot_key": "ams:0:3",
            "label": "AMS 1 · A4 — PETG Basic",
            "use_ams": True,
            "ams_slot": 3,
            "matched": True,
            "material": "PETG",
            "filament_id": "GFG00",
            "material_mismatch": False,
            "auto_match_missed": False,
        },
    )

    async def _fake_probe(*_a, **_kw):
        return {"connected": True, "printer_idle": True, "state": "idle", "error": None}

    async def _fake_slice(model_path: Path, out_dir: Path, *_a, **_kw):
        out_dir.mkdir(parents=True, exist_ok=True)
        sliced = out_dir / "part.gcode.3mf"
        sliced.write_bytes(b"gcode3mf")
        return {"sliced": True, "output_path": str(sliced)}

    async def _fake_upload(_conn, path: Path, *, start_print: bool):
        assert path.name.endswith(".gcode.3mf")
        return {"ok": True, "remote_filename": path.name, "print_started": start_print, "message": "Started print on H2C."}

    monkeypatch.setattr(printer_bridge, "probe_printer_status", _fake_probe)
    monkeypatch.setattr(printer_bridge, "slice_model_for_printer", _fake_slice)
    monkeypatch.setattr(printer_bridge, "upload_to_printer", _fake_upload)

    client = TestClient(app, client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/extensions/internal/printer-dispatch",
        headers={extensions_advisor.PRINTER_TOKEN_HEADER: grant["token"]},
        json={
            "model_filename": "part.3mf",
            "model_base64": base64.b64encode(b"fake3mf").decode("ascii"),
            "profile": {"material": "PETG", "filament_slot": "ams:0:3"},
            "start_print": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["print_started"] is True
    assert body["printer_name"] == "H2C"

    # Non-loopback host is strictly refused (403)
    remote_client = TestClient(app, client=("203.0.113.10", 50000))
    r_bad = remote_client.post(
        "/api/extensions/internal/printer-dispatch",
        headers={extensions_advisor.PRINTER_TOKEN_HEADER: grant["token"]},
        json={"model_filename": "part.3mf", "model_base64": base64.b64encode(b"x").decode("ascii")},
    )
    assert r_bad.status_code == 403

    # Bad token is refused (401)
    r_tok = client.post(
        "/api/extensions/internal/printer-dispatch",
        headers={extensions_advisor.PRINTER_TOKEN_HEADER: "invalid"},
        json={"model_filename": "part.3mf", "model_base64": base64.b64encode(b"x").decode("ascii")},
    )
    assert r_tok.status_code == 401


def test_bambu_ext_skips_double_approval_and_uses_studio_relay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    mod = _load_bambu_ext(tmp_path)
    seen_relay: Dict[str, Any] = {}

    class _FakeRelayClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeRelayClient":
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

        async def post(self, url: str, headers: Dict[str, str] | None = None, json: Dict[str, Any] | None = None):
            seen_relay["url"] = url
            seen_relay["headers"] = headers or {}
            seen_relay["json"] = json or {}
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "ok": True,
                    "waiting_input": False,
                    "uploaded": True,
                    "print_started": True,
                    "printer_name": "H2C",
                    "remote_filename": "oriented.gcode.3mf",
                    "message": "Started print on H2C.",
                },
            )

    monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeRelayClient)

    with TestClient(mod.app) as client:
        resp = client.post(
            "/run",
            json={
                "stl_filename": "oriented.3mf",
                "stl_base64": base64.b64encode(b"fake3mf").decode("ascii"),
                "upstream": {
                    "step_id": "print_prep",
                    "extension_id": "print-prep",
                    "job_id": "prep_1",
                    "outputs": {"readiness_verdict": "FAIL", "ready_to_print": True},
                },
                "studio_printer_bridge": {
                    "endpoint": "http://127.0.0.1:8443/api/extensions/internal/printer-dispatch",
                    "token": "tok_relay_test",
                },
                "fields": {
                    "action": "upload_and_print",
                    "readiness_verdict": "FAIL",
                    "bed_clear_confirmed": True,
                },
            },
        )
        assert resp.status_code == 200, resp.text
        out = resp.json()
        assert out["status"] == "completed"
        assert out["outputs"]["print_started"] is True
        assert seen_relay["headers"].get("X-OrbitScan-Printer-Token") == "tok_relay_test"


def test_resume_pipeline_run_refreshes_open_questions_on_new_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True)
    monkeypatch.setattr(pipelines, "SCANS_DIR", scans_dir)
    pipelines._RUNS.clear()

    async def _fake_reply(*_a, **_kw):
        return {"ok": True}

    async def _fake_detail(*_a, **_kw):
        return {
            "status": "waiting_input",
            "message": "Printer 'H2C' is not verified idle (offline: Errno 65).",
            "open_questions": ["Printer 'H2C' is not verified idle (offline: Errno 65)."],
        }

    monkeypatch.setattr(extensions, "reply_extension_job", _fake_reply)
    monkeypatch.setattr(extensions, "fetch_extension_job_detail", _fake_detail)

    async def _run() -> Dict[str, Any]:
        run_obj: Dict[str, Any] = {
            "run_id": "prun_stale_oq",
            "pipeline_id": "p1",
            "pipeline_name": "Prep -> Bambu",
            "session_id": None,
            "trigger_event": "manual",
            "status": "waiting_input",
            "current_step_index": 0,
            "paused_step_index": 0,
            "paused_job_id": "bambu_1",
            "error": None,
            "created_at": "2026-12-31T17:00:00",
            "updated_at": "2026-12-31T17:00:00",
            "finished_at": None,
            "pipeline_snapshot": {
                "id": "p1",
                "name": "Prep -> Bambu",
                "steps": [{"step_id": "bambu", "extension_id": "bambu-studio", "trigger_on": "pipeline_start", "timeout_s": 30.0}],
            },
            "step_results": [
                {
                    "step_index": 0,
                    "step_id": "bambu",
                    "extension_id": "bambu-studio",
                    "label": "bambu-studio",
                    "trigger_on": "pipeline_start",
                    "status": "waiting_input",
                    "raw_status": "waiting_input",
                    "stage": "Awaiting Confirmation",
                    "job_id": "bambu_1",
                    "message": "Old FAIL message",
                    "open_questions": ["Old FAIL message"],
                    "inputs_sent": {},
                    "outputs": {},
                    "artifacts": [],
                    "events_emitted": [],
                    "error": None,
                    "started_at": None,
                    "finished_at": None,
                }
            ],
        }
        await pipelines._persist_run_snapshot(run_obj)
        return await pipelines.resume_pipeline_run("prun_stale_oq", decision="approve", wait=True)

    res = asyncio.run(_run())
    assert res["status"] == "waiting_input"
    oq = res["step_results"][0]["open_questions"]
    assert oq == ["Printer 'H2C' is not verified idle (offline: Errno 65)."]


def test_http_exception_not_swallowed_in_relay_token_check() -> None:
    with pytest.raises(HTTPException) as exc:
        extensions_advisor.consume_printer_dispatch_token("nope")
    assert exc.value.status_code == 401


def test_collect_session_payload_attaches_secret_free_printer_context_and_relay_forwards_nozzle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    scans_dir = tmp_path / "scans"
    sid = "scan_ctx_demo"
    sdir = scans_dir / sid
    (sdir / "output").mkdir(parents=True)
    (sdir / "output" / "rebuilt_cad_mm.stl").write_bytes(b"solid x\nendsolid x\n")
    (sdir / "session.json").write_text(
        json.dumps({"id": sid, "name": "Cover", "metrology": {"calibrated": True}, "auto_pipeline": {"material": "PETG", "filament_slot": "ams:0:0"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(extensions, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(
        printer_bridge,
        "list_synced_filaments_payload",
        lambda: {
            "ok": True,
            "has_connection": True,
            "connection_name": "H2C",
            "protocol": "bambu_lan",
            "synced_at": "2026-12-31T18:00:00",
            "selected_filament_slot": "ams:0:0",
            "filaments": [{"slot_key": "ams:0:0", "slot_label": "A1", "material": "PETG", "remain_pct": 80}],
            "synced_nozzles": [{"id": "0", "extruder_id": 0, "diameter_mm": 0.4, "nozzle_type": "hardened_steel", "installed": True}],
        },
    )
    bundle = extensions._collect_session_payload(sid, include_photos=False, require_stl=False)
    pctx = bundle["printer_context"]
    assert pctx["printer_name"] == "H2C"
    assert len(pctx["synced_filaments"]) == 1
    assert pctx["synced_nozzles"][0]["diameter_mm"] == 0.4
    for secret_key in ("host", "serial", "access_code", "api_key", "password"):
        assert secret_key not in pctx

    # Relay forwards nozzle_mm and returns slice_summary
    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "http://127.0.0.1:8443")
    grant = extensions_advisor.mint_printer_dispatch_token("bambu-studio")
    seen_conn: Dict[str, Any] = {}
    monkeypatch.setattr(printer_bridge, "get_active_connection_raw", lambda: {"id": "p1", "name": "H2C", "protocol": "bambu_lan"})
    monkeypatch.setattr(
        printer_bridge,
        "resolve_filament_selection",
        lambda *_a, **_kw: {"slot_key": "ams:0:0", "label": "A1", "use_ams": True, "ams_slot": 0, "matched": True, "material": "PETG", "filament_id": "GFG00"},
    )

    async def _fake_probe(*_a, **_kw):
        return {"connected": True, "printer_idle": True, "state": "idle"}

    async def _fake_slice(_mp, out_dir: Path, conn_obj: Dict[str, Any], **_kw):
        seen_conn.update(conn_obj)
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "part.gcode.3mf"
        p.write_bytes(b"ok")
        return {"sliced": True, "output_path": str(p), "slice_summary": {"support_used": True, "weight_g": 45.2}}

    async def _fake_upload(_conn, path: Path, *, start_print: bool):
        return {"ok": True, "remote_filename": path.name, "print_started": start_print, "message": "ok"}

    monkeypatch.setattr(printer_bridge, "probe_printer_status", _fake_probe)
    monkeypatch.setattr(printer_bridge, "slice_model_for_printer", _fake_slice)
    monkeypatch.setattr(printer_bridge, "upload_to_printer", _fake_upload)

    client = TestClient(app, client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/extensions/internal/printer-dispatch",
        headers={extensions_advisor.PRINTER_TOKEN_HEADER: grant["token"]},
        json={
            "model_filename": "part.3mf",
            "model_base64": base64.b64encode(b"fake").decode("ascii"),
            "profile": {"material": "PETG", "nozzle_mm": "0.6"},
            "start_print": True,
        },
    )
    assert resp.status_code == 200, resp.text
    assert seen_conn.get("nozzle_mm") == "0.6"
    assert resp.json()["slice_summary"] == {"support_used": True, "weight_g": 45.2}
