# SPDX-License-Identifier: AGPL-3.0-or-later
"""Black-box acceptance tests for Gemini TOS allowlist, T3 Code harness, CAD MCP probing, and stdio MCP."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend import cad_agent
from backend.server import app

ROOT = Path(__file__).resolve().parent.parent


def _make_box_stl(path: Path) -> None:
    """Create a watertight 40 x 30 x 12 mm block with a centered Ø8.0 mm hole."""
    plate = m3d.Manifold.cube([40.0, 30.0, 12.0], center=True).translate([0.0, 0.0, 6.0])
    try:
        hole = m3d.Manifold.cylinder(16.0, 4.0, 4.0, 48).translate([0.0, 0.0, -2.0])
    except TypeError:
        hole = m3d.Manifold.cylinder(
            height=16.0, radius_low=4.0, radius_high=4.0, circular_segments=48
        ).translate([0.0, 0.0, -2.0])
    mm = (plate - hole).to_mesh()
    mesh = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh.export(str(path))


def _write_fake_t3_cli(bin_path: Path, log_path: Path) -> None:
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    script = f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_file = Path({json.dumps(str(log_path))})
entry = {{"args": args, "env": dict(os.environ)}}
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\\n")

if args == ["--version"]:
    print("t3 0.1.15")
    sys.exit(0)

if len(args) >= 2 and args[0] == "thread" and args[1] == "list":
    if "--project" in args:
        print("project not registered", file=sys.stderr)
        sys.exit(1)
    print(json.dumps([{{"id": "thr_demo_1"}}, {{"id": "thr_demo_2"}}]))
    sys.exit(0)

if len(args) >= 2 and args[0] == "thread" and args[1] == "start":
    if "--project" in args:
        print("unexpected --project flag", file=sys.stderr)
        sys.exit(2)
    print(json.dumps({{
        "threadId": "thr_mock_9001",
        "link": "t3://thread/thr_mock_9001",
        "reply": "Analyzed mesh and prepared parametric CAD instructions."
    }}))
    sys.exit(0)

if args == ["status"]:
    print("ready")
    sys.exit(0)

print(f"unknown command: {{args}}", file=sys.stderr)
sys.exit(1)
"""
    bin_path.write_text(script, encoding="utf-8")
    os.chmod(bin_path, 0o755)


def test_google_gemini_strict_url_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "gemini-allowlist-token")
    hdr = {"X-OrbitScan-Token": "gemini-allowlist-token"}

    rejected_urls = [
        "https://aiplatform.googleapis.com/v1",
        "https://user:pass@generativelanguage.googleapis.com/v1beta",
        "https://generativelanguage.googleapis.com:8443/v1beta",
        "http://generativelanguage.googleapis.com/v1beta",
        "https://generativelanguage.googleapis.com.evil.example/v1beta",
        "https://unofficial-proxy.example.com/v1beta",
        "https://generativelanguage.googleapis.com/admin",
    ]

    with TestClient(app) as client:
        for bad_url in rejected_urls:
            r_bad = client.post(
                "/api/cad-agent/config",
                json={"ai_provider": "google_gemini", "base_url": bad_url},
                headers=hdr,
            )
            assert r_bad.status_code == 400, f"Expected 400 for {bad_url}, got {r_bad.status_code}: {r_bad.text}"

        r_ok = client.post(
            "/api/cad-agent/config",
            json={
                "ai_provider": "google_gemini",
                "model": "gemini-2.5-pro",
                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                "api_key": "AIza-fake-test-key-0001",
            },
            headers=hdr,
        )
        assert r_ok.status_code == 200, r_ok.text
        cfg = r_ok.json()["config"]
        assert cfg["ai_provider"] == "google_gemini"
        assert cfg["base_url"] == "https://generativelanguage.googleapis.com/v1beta"


def test_t3_code_status_probe_and_run_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "t3-connector-token")
    hdr = {"X-OrbitScan-Token": "t3-connector-token"}

    real_mpl_dir = os.environ.get("MPLCONFIGDIR") or str(Path.home() / ".matplotlib")
    monkeypatch.setenv("MPLCONFIGDIR", real_mpl_dir)
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("ORBITSCAN_T3_BIN", raising=False)
    monkeypatch.delenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", raising=False)

    # Prepare isolated scan session with watertight STL
    scan_id = "scan_t3_box_01"
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True)
    _make_box_stl(out_dir / "print_ready_cad_mm.stl")
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": scan_id,
                "name": "T3 Test Bracket",
                "metrology": {"calibrated": True, "dimensions_mm": {"x": 40.0, "y": 30.0, "z": 12.0}},
            }
        ),
        encoding="utf-8",
    )

    with TestClient(app) as client:
        # 1. t3_code appears in GET /api/cad-agent/status
        r_st = client.get("/api/cad-agent/status", headers=hdr)
        assert r_st.status_code == 200
        providers = {p["id"]: p for p in r_st.json()["providers"]}
        assert "t3_code" in providers
        assert providers["t3_code"]["kind"] == "harness"
        assert providers["t3_code"]["requires_api_key"] is False

        # 2. Missing t3 binary fails cleanly in test-connection
        orig_which = shutil.which
        monkeypatch.setattr(shutil, "which", lambda name, *a, **kw: None if name == "t3" else orig_which(name, *a, **kw))
        r_miss = client.post(
            "/api/cad-agent/test-connection",
            json={"ai_provider": "t3_code", "cad_adapter": "solidcraft"},
            headers=hdr,
        )
        assert r_miss.status_code == 200
        miss_body = r_miss.json()
        assert miss_body["ok"] is False
        assert miss_body["ai"]["ok"] is False
        assert "t3" in (miss_body["ai"].get("message") or "").lower()

        # 3. Mocked t3 CLI probes --version + thread list fallback cleanly
        fake_t3 = tmp_path / "bin" / "t3"
        t3_log = tmp_path / "t3_invocations.jsonl"
        _write_fake_t3_cli(fake_t3, t3_log)
        monkeypatch.setenv("ORBITSCAN_T3_BIN", str(fake_t3))

        r_probe = client.post(
            "/api/cad-agent/test-connection",
            json={"ai_provider": "t3_code", "cad_adapter": "solidcraft"},
            headers=hdr,
        )
        assert r_probe.status_code == 200, r_probe.text
        probe_body = r_probe.json()
        assert probe_body["ok"] is True
        assert probe_body["ai"]["ok"] is True
        assert "0.1.15" in (probe_body["ai"].get("message") or "")
        assert "2" in (probe_body["ai"].get("message") or "")

        # Save custom mcp_url to verify handoff markdown & mcp.json stay in sync
        r_cfg = client.post(
            "/api/cad-agent/config",
            json={
                "ai_provider": "t3_code",
                "model": "antigravity:gemini-4-neon",
                "cad_adapter": "solidcraft",
                "cad_settings": {"mcp_url": "http://127.0.0.1:9455/mcp"},
            },
            headers=hdr,
        )
        assert r_cfg.status_code == 200, r_cfg.text

        # 4. Run with ORBITSCAN_ALLOW_CAD_CODE_EXEC=0 -> handoff_ready with valid positional t3_command (no --project)
        t3_log.unlink(missing_ok=True)
        r_run_off = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": scan_id,
                "part_name": "T3 Bracket",
                "material": "PETG",
                "ai_provider": "t3_code",
                "model": "antigravity:gemini-4-neon",
                "cad_adapter": "solidcraft",
            },
            headers=hdr,
        )
        assert r_run_off.status_code == 200, r_run_off.text
        job_id_off = r_run_off.json()["job_id"]
        job_off: Dict[str, Any] | None = None
        for _ in range(200):
            job_off = client.get(f"/api/cad-agent/jobs/{job_id_off}", headers=hdr).json()
            if job_off["status"] in ("completed", "handoff_ready", "failed"):
                break
            time.sleep(0.08)

        assert job_off is not None
        assert job_off["status"] in ("completed", "handoff_ready"), job_off
        t3_cmd = str(job_off.get("t3_command") or "")
        assert "thread start" in t3_cmd
        assert "--project" not in t3_cmd
        assert "--provider antigravity" in t3_cmd
        assert "--model gemini-4-neon" in t3_cmd
        assert not t3_log.exists(), "t3 thread start must NOT execute when ORBITSCAN_ALLOW_CAD_CODE_EXEC=0"

        # Both agent_handoff.md and mcp.json must reflect the saved cad_settings.mcp_url
        art_names = {a["name"] for a in job_off["artifacts"]}
        assert "agent_handoff.md" in art_names
        assert "mcp.json" in art_names
        handoff_text = (sdir / "output" / "agent_handoff.md").read_text(encoding="utf-8")
        mcp_json = client.get(f"/api/cad-agent/jobs/{job_id_off}/artifacts/mcp.json", headers=hdr)
        assert mcp_json.status_code == 200
        assert "http://127.0.0.1:9455/mcp" in mcp_json.text
        assert "http://127.0.0.1:9455/mcp" in handoff_text

        # 5. Run with ORBITSCAN_ALLOW_CAD_CODE_EXEC=1 -> executes mocked t3 thread start even with solidcraft MCP
        monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-should-be-stripped")
        monkeypatch.setenv("GITHUB_TOKEN", "ghp-secret-should-be-stripped")
        monkeypatch.setenv("CUSTOM_SECRET", "top-secret-should-be-stripped")
        monkeypatch.setenv("ORBITSCAN_INTERNAL_VAR", "internal-should-be-stripped")

        r_run_on = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": scan_id,
                "part_name": "T3 Bracket Exec",
                "material": "PETG",
                "ai_provider": "t3_code",
                "model": "antigravity:gemini-4-neon",
                "cad_adapter": "solidcraft",
            },
            headers=hdr,
        )
        assert r_run_on.status_code == 200, r_run_on.text
        job_id_on = r_run_on.json()["job_id"]
        job_on: Dict[str, Any] | None = None
        for _ in range(200):
            job_on = client.get(f"/api/cad-agent/jobs/{job_id_on}", headers=hdr).json()
            if job_on["status"] in ("completed", "handoff_ready", "failed"):
                break
            time.sleep(0.08)

        assert job_on is not None
        assert job_on["status"] in ("completed", "handoff_ready"), job_on
        assert job_on.get("thread_id") == "thr_mock_9001"
        assert job_on.get("thread_link") == "t3://thread/thr_mock_9001"

        assert t3_log.is_file()
        invocations: List[Dict[str, Any]] = [
            json.loads(line) for line in t3_log.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        start_calls = [c for c in invocations if len(c["args"]) >= 2 and c["args"][:2] == ["thread", "start"]]
        assert len(start_calls) == 1
        start_args = start_calls[0]["args"]
        assert "--project" not in start_args
        assert "--provider" in start_args and "antigravity" in start_args
        assert "--model" in start_args and "gemini-4-neon" in start_args
        assert str(ROOT) in start_args

        sub_env = start_calls[0]["env"]
        assert "HOME" in sub_env and "PATH" in sub_env
        assert not any(k.startswith("ORBITSCAN_") for k in sub_env), f"Leaked ORBITSCAN_* in {list(sub_env)}"
        for secret_var in ("OPENAI_API_KEY", "GITHUB_TOKEN", "CUSTOM_SECRET"):
            assert secret_var not in sub_env, f"Leaked {secret_var} to t3 subprocess"


def test_cad_connection_test_validates_cad_settings_and_probes_mcp_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "cad-conn-token")
    hdr = {"X-OrbitScan-Token": "cad-conn-token"}

    class _MockMcpHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length > 0:
                self.rfile.read(length)
            payload = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockMcpHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    # Reserve and immediately close a socket so we have a guaranteed unreachable localhost port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]

    try:
        with TestClient(app) as client:
            # 1. Invalid cad_settings keys return 400
            r_bad = client.post(
                "/api/cad-agent/test-connection",
                json={
                    "ai_provider": "external_agent",
                    "cad_adapter": "fusion360",
                    "cad_settings": {"command": "/bin/sh"},
                },
                headers=hdr,
            )
            assert r_bad.status_code == 400

            # 2. Before any external MCP agent connects, external_agent reports ai.ok=False (no fake green tick!)
            r_down = client.post(
                "/api/cad-agent/test-connection",
                json={
                    "ai_provider": "external_agent",
                    "cad_adapter": "fusion360",
                    "cad_settings": {"mcp_url": f"http://127.0.0.1:{closed_port}/mcp"},
                },
                headers=hdr,
            )
            assert r_down.status_code == 200, r_down.text
            down_data = r_down.json()
            assert down_data["ok"] is False
            assert down_data["ai"]["ok"] is False
            assert down_data["cad"]["ok"] is False

            # 2b. Once an external MCP agent registers a live heartbeat, ai.ok becomes True while unreachable cad.ok stays False
            from backend.mcp_mesh_tools import heartbeat_mcp_agent

            heartbeat_mcp_agent("test-mcp-client", client_version="1.0")
            r_down2 = client.post(
                "/api/cad-agent/test-connection",
                json={
                    "ai_provider": "external_agent",
                    "cad_adapter": "fusion360",
                    "cad_settings": {"mcp_url": f"http://127.0.0.1:{closed_port}/mcp"},
                },
                headers=hdr,
            )
            assert r_down2.status_code == 200, r_down2.text
            down_data2 = r_down2.json()
            assert down_data2["ok"] is True
            assert down_data2["ai"]["ok"] is True
            assert down_data2["cad"]["ok"] is False
            assert down_data["cad"]["adapter"] == "fusion360"

            # 3. Reachable mcp_url -> cad.ok is True and top-level ok tracks ai_ok
            r_up = client.post(
                "/api/cad-agent/test-connection",
                json={
                    "ai_provider": "external_agent",
                    "cad_adapter": "fusion360",
                    "cad_settings": {"mcp_url": f"http://127.0.0.1:{port}/mcp"},
                },
                headers=hdr,
            )
            assert r_up.status_code == 200, r_up.text
            up_data = r_up.json()
            assert up_data["ok"] is True
            assert up_data["cad"]["ok"] is True

            # 4. When ai_ok is False (e.g. openai without API key) and cad.ok is True, top-level ok stays False
            r_ai_fail = client.post(
                "/api/cad-agent/test-connection",
                json={
                    "ai_provider": "openai",
                    "base_url": "https://api.openai.com/v1",
                    "cad_adapter": "fusion360",
                    "cad_settings": {"mcp_url": f"http://127.0.0.1:{port}/mcp"},
                },
                headers=hdr,
            )
            assert r_ai_fail.status_code == 200, r_ai_fail.text
            ai_fail_data = r_ai_fail.json()
            assert ai_fail_data["ai"]["ok"] is False
            assert ai_fail_data["cad"]["ok"] is True
            assert ai_fail_data["ok"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_orbitscan_mcp_stdio_handles_notifications_and_all_six_tools(tmp_path: Path) -> None:
    scan_stl = tmp_path / "part.stl"
    _make_box_stl(scan_stl)
    mcp_bin = ROOT / "bin" / "orbitscan-mcp"

    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "inspect_scan_mesh", "arguments": {"mesh_path": str(scan_stl)}},
        },
    ]
    stdin_payload = "\n".join(json.dumps(m) for m in messages) + "\n"

    sub_env = dict(os.environ)
    sub_env["ORBITSCAN_SCANS_DIR"] = str(tmp_path / "scans")
    proc = subprocess.run(
        [str(mcp_bin)],
        cwd=str(ROOT),
        env=sub_env,
        input=stdin_payload,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"orbitscan-mcp failed: {proc.stderr}"

    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert [r["id"] for r in responses] == [1, 2, 3], f"Unexpected notification response in {responses}"

    tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
    assert tool_names == {
        "inspect_scan_mesh",
        "slice_cross_sections",
        "raycast_surface_profile",
        "detect_primitive_features",
        "compare_cad_to_scan",
        "qa_printability",
        "render_comparison_views",
        "heartbeat_mcp_agent",
        "list_pending_cad_jobs",
        "claim_cad_job",
        "report_cad_progress",
        "submit_cad_result",
        "active_vision_status",
        "plan_nbv_views",
        "capture_active_closeup",
        "execute_nbv_infill",
        "overlay_cad_on_closeup",
        "scan_part_frame",
        "project_3d_grid",
        "triangulate_photo_feature",
        "list_scan_photos",
        "fetch_scan_photo",
        "request_part_flip",
    }

    call_out = json.loads(responses[2]["result"]["content"][0]["text"])
    assert call_out["watertight"] is True
    assert abs(call_out["extents_mm"]["x"] - 40.0) < 0.2


def test_gemini_url_rejects_query_fragment_and_non_v1_prefix() -> None:
    for bad_url in (
        "https://generativelanguage.googleapis.com/v1beta?key=abc",
        "https://generativelanguage.googleapis.com/v1beta#frag",
        "https://generativelanguage.googleapis.com/v10",
    ):
        with pytest.raises(ValueError):
            cad_agent._validate_provider_url("google_gemini", bad_url)


def test_orbitscan_mcp_stdio_handles_malformed_content_length() -> None:
    mcp_bin = ROOT / "bin" / "orbitscan-mcp"
    payload = (
        b"Content-Length: notanumber\r\n\r\n"
        + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
        + b"\n"
    )
    proc = subprocess.run(
        [str(mcp_bin)],
        cwd=str(ROOT),
        input=payload,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"orbitscan-mcp crashed on bad Content-Length: {proc.stderr.decode('utf-8', 'replace')}"
