# SPDX-License-Identifier: AGPL-3.0-or-later
"""Integration tests for Print Prep Extension Store listing, Bambu auto-print gating, and on_cad_complete pipeline."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend import extensions, pipelines

ROOT = Path(__file__).resolve().parents[1]
BAMBU_SERVER_PATH = ROOT / "extensions" / "bambu_studio" / "server.py"
PRINT_PREP_REPO = ROOT.parent / "orbitscan-print-prep"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _box_b64() -> str:
    mesh = trimesh.creation.box(extents=(50.0, 35.0, 18.0))
    buf = io.BytesIO()
    mesh.export(buf, file_type="stl")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_extension_store_lists_and_installs_print_prep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extensions, "SCANS_DIR", tmp_path)
    monkeypatch.delenv("ORBITSCAN_EXTENSION_URLS", raising=False)

    catalog = asyncio.run(extensions.build_store_catalog_payload())
    match = next((e for e in catalog["extensions"] if e["id"] == "print-prep"), None)
    assert match is not None
    assert match["default_url"] == "http://127.0.0.1:8565"
    assert match["repo_url"] == "https://github.com/hone1er/orbitscan-print-prep"

    installed = asyncio.run(extensions.install_store_extension({"id": "print-prep"}))
    assert installed["ok"] is True
    assert installed["id"] == "print-prep"
    assert installed["url"] == "http://127.0.0.1:8565"


def test_bambu_studio_gates_fail_verdict_bed_clear_and_dispatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bambu_mod = _load_module("ext_bambu_test_mod", BAMBU_SERVER_PATH)
    monkeypatch.setattr(bambu_mod, "JOBS_DIR", tmp_path)
    bambu_mod._JOBS.clear()

    dispatched: list[Dict[str, Any]] = []

    async def _fake_dispatch(model_path: Path, jdir: Path, *, profile: Dict[str, Any], start_print: bool, **_kw: Any):
        dispatched.append({"model": model_path.name, "profile": profile, "start_print": start_print})
        return {
            "ok": True,
            "waiting_input": False,
            "uploaded": True,
            "print_started": start_print,
            "printer_name": "Bambu Lab H2C",
            "message": "Uploaded and started on Bambu Lab H2C.",
        }

    monkeypatch.setattr(bambu_mod, "_dispatch_to_lan_printer", _fake_dispatch)
    client = TestClient(bambu_mod.app)
    b64 = _box_b64()

    # 1) FAIL verdict pauses auto-print
    r_fail = client.post(
        "/run",
        json={
            "stl_filename": "oriented_part.stl",
            "stl_base64": b64,
            "fields": {
                "action": "upload_and_print",
                "readiness_verdict": "FAIL",
                "bed_clear_confirmed": True,
                "infill_pattern": "cubic",
                "support_type": "tree_strong",
                "brim_mm": "8",
            },
        },
    )
    assert r_fail.status_code == 200
    assert r_fail.json()["status"] == "waiting_input"
    assert dispatched == []

    # 2) PASS verdict without bed_clear_confirmed pauses for confirmation -> reply approves & starts
    r_bed = client.post(
        "/run",
        json={
            "stl_filename": "oriented_part.stl",
            "stl_base64": b64,
            "fields": {
                "action": "upload_and_print",
                "readiness_verdict": "PASS",
                "bed_clear_confirmed": False,
                "infill_pattern": "gyroid",
                "support_type": "tree_slim",
                "brim_mm": "6",
            },
        },
    )
    assert r_bed.status_code == 200
    assert r_bed.json()["status"] == "waiting_input"
    assert dispatched == []

    r_rep = client.post(f"/jobs/{r_bed.json()['job_id']}/reply", json={"message": "bed clear"})
    assert r_rep.status_code == 200
    assert r_rep.json()["status"] == "completed"
    assert r_rep.json()["outputs"]["print_started"] is True
    assert dispatched[-1]["profile"]["infill_pattern"] == "gyroid"
    assert dispatched[-1]["profile"]["support_type"] == "tree_slim"
    assert dispatched[-1]["profile"]["brim_mm"] == "6"


def test_on_cad_complete_pipeline_print_prep_to_bambu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not (PRINT_PREP_REPO / "server.py").is_file():
        pytest.skip("Standalone orbitscan-print-prep repo not present next to orbitscan-studio")

    # Seed session with calibrated STL
    scans_dir = tmp_path / "scans"
    sid = "scan_pp_pipe"
    out_dir = scans_dir / sid / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box(extents=(60.0, 40.0, 18.0)).export(out_dir / "rebuilt_cad_mm.stl")
    (scans_dir / sid / "session.json").write_text(
        json.dumps({"id": sid, "name": "Horn Cover", "metrology": {"calibrated": True, "dimensions_mm": {"x": 60, "y": 40, "z": 18}}}),
        encoding="utf-8",
    )

    monkeypatch.setattr(extensions, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(pipelines, "SCANS_DIR", scans_dir)
    pipelines._RUNS.clear()

    if str(PRINT_PREP_REPO) not in sys.path:
        sys.path.insert(0, str(PRINT_PREP_REPO))
    prep_mod = _load_module("ext_print_prep_int_mod", PRINT_PREP_REPO / "server.py")
    bambu_mod = _load_module("ext_bambu_int_mod", BAMBU_SERVER_PATH)
    monkeypatch.setattr(prep_mod, "JOBS_DIR", tmp_path / "prep_jobs")
    monkeypatch.setattr(bambu_mod, "JOBS_DIR", tmp_path / "bambu_jobs")
    (tmp_path / "prep_jobs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "bambu_jobs").mkdir(parents=True, exist_ok=True)
    prep_mod._JOBS.clear()
    bambu_mod._JOBS.clear()

    async def _fake_dispatch(model_path: Path, jdir: Path, *, profile: Dict[str, Any], start_print: bool, **_kw: Any):
        return {
            "ok": True,
            "waiting_input": False,
            "uploaded": True,
            "print_started": start_print,
            "printer_name": "Bambu Lab H2C",
            "message": f"Uploaded {model_path.name} and started print.",
        }

    monkeypatch.setattr(bambu_mod, "_dispatch_to_lan_printer", _fake_dispatch)

    async def _fake_discover():
        return [
            {
                "id": "print-prep",
                "name": "Print Prep",
                "url": "http://127.0.0.1:8565",
                "connected": True,
            },
            {
                "id": "bambu-studio",
                "name": "Bambu Studio",
                "url": "http://127.0.0.1:8520",
                "connected": True,
            },
        ]

    monkeypatch.setattr(extensions, "discover_extensions", _fake_discover)

    orig_async_client = httpx.AsyncClient
    prep_transport = httpx.ASGITransport(app=prep_mod.app)
    bambu_transport = httpx.ASGITransport(app=bambu_mod.app)

    def _routed_client(*args: Any, **kwargs: Any):
        class _Router:
            async def __aenter__(self):
                self._p = orig_async_client(transport=prep_transport, base_url="http://127.0.0.1:8565")
                self._b = orig_async_client(transport=bambu_transport, base_url="http://127.0.0.1:8520")
                return self

            async def __aexit__(self, *exc: Any):
                await self._p.aclose()
                await self._b.aclose()

            def _pick(self, url: str):
                return self._p if ":8565" in str(url) else self._b

            async def get(self, url: str, **kw: Any):
                return await self._pick(url).get(url, **kw)

            async def post(self, url: str, **kw: Any):
                return await self._pick(url).post(url, **kw)

        return _Router()

    monkeypatch.setattr(extensions.httpx, "AsyncClient", _routed_client)

    async def _run():
        saved = await pipelines.save_pipeline({
            "id": "cad_to_bambu_auto",
            "name": "CAD Delivery -> Print Prep -> Bambu Auto-Print",
            "trigger": {"type": "on_cad_complete"},
            "steps": [
                {
                    "step_id": "step_1",
                    "extension_id": "print-prep",
                    "trigger_on": "pipeline_start",
                    "include_session_stl": True,
                    "include_photos": False,
                    "forward_upstream_artifacts": False,
                    "promote_upstream_mesh": False,
                    "fields": {"material": "PETG", "quality_goal": "max_quality", "simulate_print": True},
                },
                {
                    "step_id": "step_2",
                    "extension_id": "bambu-studio",
                    "trigger_on": "prev_artifact_ready",
                    "artifact_filter": [".3mf", ".stl"],
                    "include_session_stl": False,
                    "forward_upstream_artifacts": True,
                    "promote_upstream_mesh": True,
                    "fields": {"action": "upload_and_print", "bed_clear_confirmed": True},
                    "input_mappings": [
                        {"source": "prev.outputs.material", "target_field": "material", "mode": "field"},
                        {"source": "prev.outputs.layer_height_mm", "target_field": "layer_height_mm", "mode": "field"},
                        {"source": "prev.outputs.walls", "target_field": "walls", "mode": "field"},
                        {"source": "prev.outputs.infill_pct", "target_field": "infill_pct", "mode": "field"},
                        {"source": "prev.outputs.infill_pattern", "target_field": "infill_pattern", "mode": "field"},
                        {"source": "prev.outputs.support_type", "target_field": "support_type", "mode": "field"},
                        {"source": "prev.outputs.brim_mm", "target_field": "brim_mm", "mode": "field"},
                        {"source": "prev.outputs.readiness_verdict", "target_field": "readiness_verdict", "mode": "field"},
                        {"source": "prev.outputs.summary_text", "target_field": "notes", "mode": "field"},
                    ],
                },
            ],
        })
        assert saved["id"] == "cad_to_bambu_auto"
        runs = await pipelines.trigger_pipelines_for_event("on_cad_complete", sid, wait=True)
        assert len(runs) == 1
        run = runs[0]
        assert run["status"] == "completed", run
        assert run["step_results"][0]["status"] == "completed"
        assert run["step_results"][1]["status"] == "completed"
        s2_out = run["step_results"][1]["outputs"]
        assert s2_out["print_started"] is True
        assert s2_out["staged_model"].startswith("Horn_Cover_")

    asyncio.run(_run())


def test_advisor_token_minting_scope_and_non_loopback_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import cad_agent, extensions_advisor

    monkeypatch.setattr(
        cad_agent,
        "_load_raw_config",
        lambda: {"ai_provider": "google_gemini", "model": "gemini-2.5-flash", "api_key": "SUPER_SECRET_KEY"},
    )
    summary = extensions_advisor.get_studio_agent_summary()
    assert summary["ai_provider"] == "google_gemini"
    assert summary["model"] == "gemini-2.5-flash"
    assert "SUPER_SECRET_KEY" not in json.dumps(summary)

    captured_outbound: list[dict[str, Any]] = []

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, json: dict[str, Any] | None = None, **kw: Any):
            captured_outbound.append({"url": url, "body": json or {}})
            return httpx.Response(200, request=httpx.Request("POST", url), json={"ok": True, "job_id": "j1"})

    monkeypatch.setattr(extensions.httpx, "AsyncClient", lambda **kw: _FakeClient())

    async def _fake_resolve(ext_id: str):
        return {
            "id": ext_id,
            "connected": True,
            "url": "http://127.0.0.1:8565" if ext_id == "local-ext" else "https://remote.example.com",
        }

    monkeypatch.setattr(extensions, "_resolve_live_extension", _fake_resolve)

    # 1) Loopback + inherit_studio mints advisor token without leaking raw API key
    asyncio.run(extensions.dispatch_extension_run("local-ext", {"fields": {"agent_mode": "inherit_studio"}}))
    body1 = captured_outbound[-1]["body"]
    assert "studio_advisor" in body1
    assert body1["studio_advisor"]["endpoint"].endswith("/api/extensions/internal/agent-advise")
    assert "SUPER_SECRET_KEY" not in json.dumps(body1)

    # 2) Loopback + deterministic_only omits advisor token
    asyncio.run(extensions.dispatch_extension_run("local-ext", {"fields": {"agent_mode": "deterministic_only"}}))
    assert "studio_advisor" not in captured_outbound[-1]["body"]

    # 3) Non-loopback URL NEVER receives an advisor token
    asyncio.run(extensions.dispatch_extension_run("remote-ext", {"fields": {"agent_mode": "inherit_studio"}}))
    assert "studio_advisor" not in captured_outbound[-1]["body"]


def test_advisor_proxy_endpoint_auth_quota_override_and_harness_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import cad_agent, extensions_advisor
    from backend.server import app

    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "studio-master-token-test-123456")
    monkeypatch.delenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", raising=False)

    monkeypatch.setattr(
        cad_agent,
        "_load_raw_config",
        lambda: {
            "ai_provider": "google_gemini",
            "model": "gemini-2.5-flash",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": "fake-gem-key-never-leak",
            "provider_credentials": {
                "google_gemini": {
                    "api_key": "fake-gem-key-never-leak",
                    "base_url": "https://generativelanguage.googleapis.com/v1beta",
                },
                "openai": {
                    "api_key": "fake-openai-key",
                    "base_url": "https://api.openai.com/v1",
                },
            },
        },
    )

    provider_calls: list[tuple[str, str]] = []

    async def _fake_ai_call(**kwargs):
        provider_calls.append((kwargs["provider_id"], kwargs["model"]))
        return '{"walls": 4, "support_type": "tree_slim", "note": "ok"}'

    monkeypatch.setattr(cad_agent, "_call_ai_provider_for_cad_script", _fake_ai_call)
    monkeypatch.setattr(extensions_advisor, "is_cad_code_exec_enabled", lambda: False)

    local_client = TestClient(app, client=("127.0.0.1", 50000))
    remote_client = TestClient(app, client=("192.168.1.99", 50000))

    grant = extensions_advisor.mint_advisor_token(
        ext_id="print-prep",
        agent_mode="inherit_studio",
    )
    assert grant is not None
    tok = grant["token"]

    # Missing token rejected (401)
    assert local_client.post("/api/extensions/internal/agent-advise", json={"prompt": "hi"}).status_code == 401
    # Invalid token rejected (401)
    assert (
        local_client.post(
            "/api/extensions/internal/agent-advise",
            headers={extensions_advisor.ADVISOR_TOKEN_HEADER: "wrong"},
            json={"prompt": "hi"},
        ).status_code
        == 401
    )
    # Forwarded proxy header rejected (401/403)
    assert (
        local_client.post(
            "/api/extensions/internal/agent-advise",
            headers={
                extensions_advisor.ADVISOR_TOKEN_HEADER: tok,
                "X-Forwarded-For": "10.0.0.5",
            },
            json={"prompt": "hi"},
        ).status_code
        in (401, 403)
    )
    # Non-loopback peer rejected (401/403)
    assert (
        remote_client.post(
            "/api/extensions/internal/agent-advise",
            headers={extensions_advisor.ADVISOR_TOKEN_HEADER: tok},
            json={"prompt": "hi"},
        ).status_code
        in (401, 403)
    )

    # Valid loopback calls succeed up to quota (3 calls), then 4th call returns 429
    for _ in range(3):
        r_ok = local_client.post(
            "/api/extensions/internal/agent-advise",
            headers={extensions_advisor.ADVISOR_TOKEN_HEADER: tok},
            json={"prompt": "orient part"},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["used"] is True
        assert "fake-gem-key-never-leak" not in r_ok.text
    assert (
        local_client.post(
            "/api/extensions/internal/agent-advise",
            headers={extensions_advisor.ADVISOR_TOKEN_HEADER: tok},
            json={"prompt": "4th call"},
        ).status_code
        == 429
    )

    # custom_override routes to requested provider/model
    ov_grant = extensions_advisor.mint_advisor_token(
        ext_id="print-prep",
        agent_mode="custom_override",
        provider_override="openai",
        model_override="gpt-4o-mini",
    )
    assert ov_grant is not None
    r_ov = local_client.post(
        "/api/extensions/internal/agent-advise",
        headers={extensions_advisor.ADVISOR_TOKEN_HEADER: ov_grant["token"]},
        json={"prompt": "override check"},
    )
    assert r_ov.status_code == 200
    assert r_ov.json()["provider"] == "openai"
    assert provider_calls[-1] == ("openai", "gpt-4o-mini")

    # Harness provider returns used=False safely when local execution consent is off
    h_grant = extensions_advisor.mint_advisor_token(
        ext_id="print-prep",
        agent_mode="custom_override",
        provider_override="claude_code",
        model_override="sonnet",
    )
    assert h_grant is not None
    r_h = local_client.post(
        "/api/extensions/internal/agent-advise",
        headers={extensions_advisor.ADVISOR_TOKEN_HEADER: h_grant["token"]},
        json={"prompt": "cli check"},
    )
    assert r_h.status_code == 200
    assert r_h.json()["used"] is False
    assert "Local agent execution is off" in r_h.json()["reason"]


def test_print_prep_end_to_end_via_studio_advisor_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend import cad_agent, extensions_advisor
    from backend.server import app

    print_prep_server = PRINT_PREP_REPO / "server.py"
    if not print_prep_server.is_file():
        pytest.skip("Standalone orbitscan-print-prep repo not present beside orbitscan-studio")

    sys.path.insert(0, str(PRINT_PREP_REPO))
    try:
        pp_mod = _load_module("ext_print_prep_proxy_e2e", print_prep_server)
    finally:
        if str(PRINT_PREP_REPO) in sys.path:
            sys.path.remove(str(PRINT_PREP_REPO))

    monkeypatch.setattr(pp_mod, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(
        cad_agent,
        "_load_raw_config",
        lambda: {
            "ai_provider": "google_gemini",
            "model": "gemini-2.5-flash",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": "fake-key",
        },
    )

    async def _fake_ai_call(**kwargs):
        return '{"walls": 5, "brim_mm": 4, "support_type": "tree_auto", "note": "proxy advice"}'

    monkeypatch.setattr(cad_agent, "_call_ai_provider_for_cad_script", _fake_ai_call)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "http://127.0.0.1:8443")

    studio_tc = TestClient(app, client=("127.0.0.1", 50000))
    grant = extensions_advisor.mint_advisor_token(ext_id="print-prep", agent_mode="inherit_studio")
    assert grant is not None

    import agent_advisor as pp_advisor

    class _LoopbackBridge:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, headers: dict | None = None, json: dict | None = None):
            r = studio_tc.post("/api/extensions/internal/agent-advise", headers=headers, json=json)
            return httpx.Response(r.status_code, request=httpx.Request("POST", url), content=r.content, headers=dict(r.headers))

    monkeypatch.setattr(pp_advisor.httpx, "AsyncClient", _LoopbackBridge)

    with TestClient(pp_mod.app) as pp_tc:
        resp = pp_tc.post(
            "/run",
            json={
                "stl_filename": "bracket.stl",
                "stl_base64": _box_b64(),
                "studio_advisor": grant,
                "fields": {"agent_mode": "inherit_studio", "material": "PETG", "simulate_print": True},
            },
        )
        assert resp.status_code == 200, resp.text
        out = resp.json()
        if out["status"] in ("queued", "running"):
            import time

            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                poll = pp_tc.get(f"/jobs/{out['job_id']}")
                assert poll.status_code == 200, poll.text
                job_data = poll.json()
                if job_data.get("status") not in ("queued", "running"):
                    out = {**job_data, "job": job_data}
                    break
                time.sleep(0.05)
    assert out["status"] == "completed"
    assert out["job"]["plan"]["agent_advisor"]["via"] == "studio_proxy"
    assert out["job"]["plan"]["agent_advisor"]["used"] is True
    assert int(out["outputs"]["walls"]) >= 5


def test_bambu_extension_synced_filaments_manifest_dispatch_and_mismatch_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import zipfile

    from backend import printer_bridge

    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True)
    monkeypatch.setattr(printer_bridge, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_SKIP_PRINTER_DNS", "1")
    monkeypatch.setenv("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")

    asyncio.run(printer_bridge.upsert_connection({
        "name": "Lab H2C",
        "protocol": "bambu_lan",
        "host": "192.168.1.50",
        "serial": "01P00A000111222",
        "access_code": "11223344",
    }))

    async def _fake_mqtt(*args, **kwargs):
        del args, kwargs
        return {
            "print": {
                "gcode_state": "IDLE",
                "ams": {
                    "tray_now": "1",
                    "ams": [
                        {
                            "id": "0",
                            "tray": [
                                {"id": "0", "tray_type": "PLA", "tray_sub_brands": "Bambu PLA Basic", "tray_color": "FFFFFFFF", "tray_info_idx": "GFA00", "remain": 70},
                                {"id": "1", "tray_type": "PETG", "tray_sub_brands": "Bambu PETG HF", "tray_color": "00AE42FF", "tray_info_idx": "GFG02", "remain": 90},
                            ],
                        }
                    ],
                },
                "vt_tray": {"id": "254", "tray_type": "TPU", "tray_sub_brands": "Generic TPU", "tray_color": "FF6A13FF", "remain": 45},
            }
        }

    monkeypatch.setattr(printer_bridge, "_bambu_mqtt_exchange", _fake_mqtt)

    bambu_mod = _load_module("ext_bambu_filaments_test_mod", BAMBU_SERVER_PATH)
    monkeypatch.setattr(bambu_mod, "JOBS_DIR", tmp_path / "bambu_jobs")
    (tmp_path / "bambu_jobs").mkdir(parents=True)
    bambu_mod._JOBS.clear()

    tc = TestClient(bambu_mod.app)

    # Sync through extension endpoint
    r_sync = tc.post("/sync-filaments", json={})
    assert r_sync.status_code == 200, r_sync.text
    assert r_sync.json()["count"] == 3
    assert "11223344" not in json.dumps(r_sync.json())

    r_fil = tc.get("/filaments")
    assert r_fil.status_code == 200 and r_fil.json()["count"] == 3

    # Dynamic manifest injects exact synced options (zero MQTT call)
    r_man = tc.get("/manifest.json")
    assert r_man.status_code == 200
    fil_field = next(f for f in r_man.json()["fields"] if f["name"] == "filament_slot")
    opt_values = [o["value"] for o in fil_field["options"]]
    assert opt_values == ["printer_default", "auto_match", "ams:0:0", "ams:0:1", "ext:254"]

    seen_uploads: list[tuple[bool, int, bool]] = []

    async def _fake_probe(conn_obj, timeout_s=8.0):
        del conn_obj, timeout_s
        return {"connected": True, "printer_idle": True, "state": "idle"}

    async def _fake_slice(model_path, out_dir, conn_obj, session_material="PETG"):
        del model_path, conn_obj, session_material
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "part.gcode.3mf"
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("Metadata/plate_1.gcode", "G28\n")
        return {"sliced": True, "slicer_used": "Bambu Studio", "output_path": str(p)}

    async def _fake_upload(conn_obj, file_path, start_print=False, gcode_entry="Metadata/plate_1.gcode", timeout_s=60.0):
        del file_path, gcode_entry, timeout_s
        seen_uploads.append((bool(conn_obj.get("use_ams")), int(conn_obj.get("ams_slot")), bool(start_print)))
        return {"ok": True, "protocol": "bambu_lan", "remote_filename": "part.gcode.3mf", "print_started": start_print, "message": "ok"}

    monkeypatch.setattr(printer_bridge, "probe_printer_status", _fake_probe)
    monkeypatch.setattr(printer_bridge, "slice_model_for_printer", _fake_slice)
    monkeypatch.setattr(printer_bridge, "upload_to_printer", _fake_upload)

    b64 = _box_b64()

    # Exact AMS slot (ams:0:1) matching PETG dispatches with use_ams=True, ams_slot=1
    r_ams = tc.post(
        "/run",
        json={
            "stl_filename": "part.stl",
            "stl_base64": b64,
            "fields": {"action": "upload_and_print", "material": "PETG", "filament_slot": "ams:0:1", "bed_clear_confirmed": True},
        },
    )
    assert r_ams.status_code == 200 and r_ams.json()["status"] == "completed"
    assert r_ams.json()["outputs"]["ams_slot"] == 1
    assert r_ams.json()["outputs"]["filament_id"] == "GFG02"
    assert seen_uploads[-1] == (True, 1, True)

    # Exact External Spool (ext:254) matching TPU dispatches with use_ams=False, ams_slot=254
    r_ext = tc.post(
        "/run",
        json={
            "stl_filename": "part.stl",
            "stl_base64": b64,
            "fields": {"action": "upload_only", "material": "TPU", "filament_slot": "ext:254"},
        },
    )
    assert r_ext.status_code == 200 and r_ext.json()["status"] == "completed"
    assert r_ext.json()["outputs"]["ams_slot"] == 254
    assert seen_uploads[-1] == (False, 254, False)

    # A slot chosen while answering Print Prep overrides the part's saved slot
    r_op = tc.post(
        "/run",
        json={
            "stl_filename": "part.stl",
            "stl_base64": b64,
            "filament_slot": "ams:0:3",
            "upstream": {"extension_id": "print-prep", "outputs": {"operator_filament_slot": "ams:0:1"}},
            "fields": {"action": "upload_only", "material": "PETG", "filament_slot": "ams:0:3"},
        },
    )
    assert r_op.status_code == 200 and r_op.json()["outputs"]["filament_slot"] == "ams:0:1"
    assert seen_uploads[-1] == (True, 1, False)

    # Material mismatch (PLA slot vs PETG planned) pauses upload_and_print until user replies approve
    r_mis = tc.post(
        "/run",
        json={
            "stl_filename": "part.stl",
            "stl_base64": b64,
            "fields": {"action": "upload_and_print", "material": "PETG", "filament_slot": "ams:0:0", "bed_clear_confirmed": True},
        },
    )
    assert r_mis.status_code == 200 and r_mis.json()["status"] == "waiting_input"
    assert "does not match" in r_mis.json()["message"]
    assert len(seen_uploads) == 3

    r_ok = tc.post(f"/jobs/{r_mis.json()['job_id']}/reply", json={"message": "approve"})
    assert r_ok.status_code == 200 and r_ok.json()["status"] == "completed"
    assert seen_uploads[-1] == (True, 0, True)


def test_studio_agent_summary_metadata_for_override_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import cad_agent, extensions_advisor

    monkeypatch.setattr(
        cad_agent,
        "_load_raw_config",
        lambda: {
            "ai_provider": "t3_code",
            "model": "claudeAgent:claude-opus-5-6",
            "api_key": "NEVER_EXPOSE_THIS_KEY",
            "recent_models": {"google_gemini": ["gemini-2.5-pro", "gemini-2.5-flash"]},
        },
    )
    summary = extensions_advisor.get_studio_agent_summary()
    assert "NEVER_EXPOSE_THIS_KEY" not in json.dumps(summary)
    by_id = {p["id"]: p for p in summary["available_providers"]}
    assert "custom_openai" in by_id
    assert by_id["google_gemini"]["requires_api_key"] is True
    assert by_id["google_gemini"]["supports_live_discovery"] is True
    assert by_id["google_gemini"]["recent_models"] == ["gemini-2.5-pro", "gemini-2.5-flash"]
    assert len(by_id["google_gemini"]["models"]) >= 2
    assert by_id["t3_code"]["needs_local_exec"] is True


def test_dispatch_extension_run_inherits_global_part_filament_and_preserves_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    sid = "scan_global_fil"
    sdir = scans_dir / sid
    (sdir / "output").mkdir(parents=True)
    trimesh.creation.box(extents=(30.0, 20.0, 10.0)).export(sdir / "output" / "rebuilt_cad_mm.stl")
    (sdir / "session.json").write_text(
        json.dumps({
            "id": sid,
            "name": "Global Filament Part",
            "auto_pipeline": {"material": "PETG", "filament_slot": "ams:0:1"},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(extensions, "SCANS_DIR", scans_dir)

    from backend import printer_bridge

    monkeypatch.setattr(printer_bridge, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_SKIP_PRINTER_DNS", "1")
    asyncio.run(printer_bridge.upsert_connection({
        "name": "Workshop H2C",
        "protocol": "bambu_lan",
        "host": "192.168.1.50",
        "serial": "01P00A000000111",
        "access_code": "11223344",
    }))
    conn = printer_bridge.get_active_connection_raw()
    assert conn is not None
    printer_bridge._persist_synced_filaments(conn["id"], [{
        "slot_key": "ams:0:1",
        "source": "ams",
        "unit_id": 0,
        "tray_id": 1,
        "use_ams": True,
        "ams_slot": 1,
        "unit_label": "AMS 1",
        "slot_label": "A2",
        "material": "PETG",
        "filament_name": "Bambu PETG HF",
        "filament_id": "GFG02",
        "color_hex": "#00AE42",
        "color_name": "Green",
        "remain_pct": 85,
        "is_active": True,
    }])

    captured: list[dict[str, Any]] = []

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, json: dict[str, Any] | None = None, **kw: Any):
            del kw
            captured.append(json or {})
            return httpx.Response(200, request=httpx.Request("POST", url), json={"ok": True, "job_id": "j_fil"})

    monkeypatch.setattr(extensions.httpx, "AsyncClient", lambda **kw: _FakeClient())

    async def _fake_resolve(ext_id: str):
        return {"id": ext_id, "connected": True, "url": "http://127.0.0.1:8520"}

    monkeypatch.setattr(extensions, "_resolve_live_extension", _fake_resolve)

    # 1) Omitting material/slot inherits part's global filament and enriched swatch metadata
    asyncio.run(extensions.dispatch_extension_run("bambu-studio", {"session_id": sid, "fields": {"action": "stage_only"}}))
    out1 = captured[-1]
    assert out1["fields"]["material"] == "PETG"
    assert out1["fields"]["filament_slot"] == "ams:0:1"
    assert out1["part_filament"]["color_hex"] == "#00AE42"
    assert out1["part_filament"]["filament_id"] == "GFG02"
    assert "11223344" not in json.dumps(out1)

    # 2) Stage 1 specific spool overrides generic auto_match / printer_default
    asyncio.run(extensions.dispatch_extension_run("bambu-studio", {"session_id": sid, "fields": {"filament_slot": "auto_match"}}))
    assert captured[-1]["fields"]["filament_slot"] == "ams:0:1"

    # 3) Explicit non-FDM override (e.g. CNC material) and explicit slot override are preserved
    asyncio.run(extensions.dispatch_extension_run("cost-estimator", {"session_id": sid, "fields": {"material": "6061-T6 Aluminum (CNC)", "filament_slot": "ext:254"}}))
    assert captured[-1]["fields"]["material"] == "6061-T6 Aluminum (CNC)"
    assert captured[-1]["fields"]["filament_slot"] == "ext:254"

    # 4) The pre-flight support material reaches the extension; a choice made for this run wins
    assert "support_material" not in out1["fields"]
    meta = scans_dir / sid / "session.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["auto_pipeline"]["multi_material"] = {"support": "PLA"}
    meta.write_text(json.dumps(data), encoding="utf-8")
    for asked, sent in ((None, "PLA"), ("inherit_part", "PLA"), ("off", "off"), ("SUPPORT", "SUPPORT")):
        fields = {} if asked is None else {"support_material": asked}
        asyncio.run(extensions.dispatch_extension_run("print-prep", {"session_id": sid, "fields": fields}))
        assert captured[-1]["fields"]["support_material"] == sent


def test_advisor_proxy_stages_workspace_files_and_validates_filenames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    from backend import cad_agent, extensions_advisor

    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    monkeypatch.setattr(
        cad_agent,
        "_load_raw_config",
        lambda: {"ai_provider": "claude_code", "model": "sonnet"},
    )
    monkeypatch.setattr(cad_agent, "_find_claude_bin", lambda: "/usr/local/bin/claude")

    seen_cmd: list[str] = []
    seen_files: list[str] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b'{"nozzle_mm":0.6,"walls":5}', b""

    async def _fake_create_proc(cmd, cwd=None, **kw):
        del kw
        seen_cmd.extend(cmd)
        if cwd:
            seen_files.extend(sorted(p.name for p in Path(cwd).iterdir()))
        return _FakeProc()

    monkeypatch.setattr(extensions_advisor, "create_async_proc", _fake_create_proc)

    grant = extensions_advisor.mint_advisor_token(ext_id="print-prep", agent_mode="inherit_studio")
    assert grant is not None
    consumed = extensions_advisor.consume_advisor_token(grant["token"])

    stl_b64 = _box_b64()
    skill_b64 = base64.b64encode(b"# FDM Print Prep Skill").decode("ascii")
    res = asyncio.run(
        extensions_advisor.run_extension_advisor_prompt(
            consumed,
            {
                "prompt": "Prep part",
                "workspace_files": [
                    {"name": "SKILL.md", "base64": skill_b64},
                    {"name": "input_part.stl", "base64": stl_b64},
                ],
            },
        )
    )
    assert res["used"] is True
    assert set(res["staged_files"]) == {"SKILL.md", "input_part.stl"}
    assert "SKILL.md" in seen_files and "input_part.stl" in seen_files
    assert "--tools" in seen_cmd and "Read,Glob,Grep" in seen_cmd and "--add-dir" in seen_cmd

    # Traversal and disallowed extensions are rejected 400
    for bad in ({"name": "../evil.md", "base64": skill_b64}, {"name": "run.sh", "base64": skill_b64}):
        with pytest.raises(HTTPException) as exc_info:
            extensions_advisor._stage_advisor_workspace_files([bad], Path("/tmp"))
        assert exc_info.value.status_code == 400
