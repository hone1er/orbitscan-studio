# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for OrbitScan Mesh MCP Server/CLI, CAD-Agnostic Adapters, and Multi-Provider CAD Agent."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend import cad_adapters, cad_agent
from backend.mcp_mesh_tools import (
    compare_cad_to_scan,
    detect_primitive_features,
    inspect_scan_mesh,
    qa_printability,
    render_comparison_views,
    slice_cross_sections,
)
from backend.server import app

ROOT = Path(__file__).resolve().parent.parent


def _make_box_with_hole_stl(path: Path, *, offset_xyz: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> None:
    """Create a watertight 40 x 30 x 12 mm block with a centered Ø8.0 mm vertical through-hole."""
    plate = m3d.Manifold.cube([40.0, 30.0, 12.0], center=True).translate([0.0, 0.0, 6.0])
    try:
        hole = m3d.Manifold.cylinder(16.0, 4.0, 4.0, 48).translate([0.0, 0.0, -2.0])
    except TypeError:
        hole = m3d.Manifold.cylinder(
            height=16.0, radius_low=4.0, radius_high=4.0, circular_segments=48
        ).translate([0.0, 0.0, -2.0])
    solid = (plate - hole).translate(list(offset_xyz))
    mm = solid.to_mesh()
    mesh = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh.export(str(path))


def test_mcp_mesh_tools_end_to_end_on_synthetic_box_with_hole(tmp_path: Path) -> None:
    scan_stl = tmp_path / "scan.stl"
    cad_stl = tmp_path / "cad.stl"
    _make_box_with_hole_stl(scan_stl)
    _make_box_with_hole_stl(cad_stl, offset_xyz=(0.12, -0.08, 0.0))

    # 1. inspect_scan_mesh
    insp = inspect_scan_mesh(str(scan_stl))
    assert insp["watertight"] is True
    assert abs(insp["extents_mm"]["x"] - 40.0) < 0.2
    assert abs(insp["extents_mm"]["y"] - 30.0) < 0.2
    assert abs(insp["extents_mm"]["z"] - 12.0) < 0.2
    assert insp["volume_cm3"] > 10.0

    # 2. slice_cross_sections
    slices = slice_cross_sections(str(scan_stl), axis="z", num_slices=5)
    assert slices["axis"] == "z"
    assert len(slices["slices"]) >= 3
    all_circles = [c for sl in slices["slices"] for c in sl.get("circular_candidates", [])]
    assert any(abs(c["diameter_mm"] - 8.0) < 0.6 for c in all_circles), f"Expected Ø8mm hole in {all_circles}"

    # 3. detect_primitive_features
    feats = detect_primitive_features(str(scan_stl))
    assert len(feats["dominant_planes"]) >= 3
    assert 0.0 <= feats["symmetry"]["x_plane_score"] <= 1.0
    assert feats["symmetry"]["x_mirror_mean_mm"] < 2.5
    assert "wall_thickness_mm" in feats

    # 4. compare_cad_to_scan
    cmp_res = compare_cad_to_scan(str(scan_stl), str(cad_stl), align_icp=True, sample_count=4000)
    assert cmp_res["grade"] == "PASS"
    assert cmp_res["p95_mm"] < 0.35
    assert cmp_res["within_050mm_pct"] >= 95.0

    # 5. qa_printability
    qa = qa_printability(str(scan_stl), printer_id="bambu_h2d_h2c")
    assert qa["watertight"] is True
    assert qa["non_manifold_edges"] == 0
    assert qa["printer_fit"]["fits"] is True

    # 6. render_comparison_views
    out_png = tmp_path / "views.png"
    rnd = render_comparison_views(str(scan_stl), str(cad_stl), out_png=str(out_png))
    assert Path(rnd["png_path"]).is_file()
    assert rnd["width"] == 1200 and rnd["height"] == 900
    assert out_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_orbitscan_mcp_stdio_jsonrpc_and_cli_roundtrip(tmp_path: Path) -> None:
    scan_stl = tmp_path / "part.stl"
    _make_box_with_hole_stl(scan_stl)

    mcp_bin = ROOT / "bin" / "orbitscan-mcp"
    assert mcp_bin.is_file()
    sub_env = {**os.environ, "ORBITSCAN_SCANS_DIR": str(tmp_path / "scans")}

    # 1. Direct CLI mode
    cli_proc = subprocess.run(
        [str(mcp_bin), "--cli", "inspect_scan_mesh", "--args", json.dumps({"mesh_path": str(scan_stl)})],
        cwd=str(ROOT),
        env=sub_env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert cli_proc.returncode == 0, f"CLI failed: {cli_proc.stderr}"
    cli_out = json.loads(cli_proc.stdout)
    assert cli_out["watertight"] is True
    assert abs(cli_out["extents_mm"]["x"] - 40.0) < 0.2

    # 2. Real stdio JSON-RPC 2.0 MCP round-trip (initialize -> tools/list -> tools/call)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "inspect_scan_mesh", "arguments": {"mesh_path": str(scan_stl)}},
        },
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    mcp_proc = subprocess.run(
        [str(mcp_bin)],
        cwd=str(ROOT),
        env=sub_env,
        input=stdin_payload,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert mcp_proc.returncode == 0, f"MCP stdio failed: {mcp_proc.stderr}"
    responses = [json.loads(line) for line in mcp_proc.stdout.splitlines() if line.strip()]
    assert len(responses) == 3

    assert responses[0]["id"] == 1
    assert "serverInfo" in responses[0]["result"]

    tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
    assert {
        "inspect_scan_mesh",
        "slice_cross_sections",
        "detect_primitive_features",
        "compare_cad_to_scan",
        "qa_printability",
        "render_comparison_views",
    }.issubset(tool_names)

    call_text = responses[2]["result"]["content"][0]["text"]
    call_data = json.loads(call_text)
    assert call_data["watertight"] is True
    assert abs(call_data["extents_mm"]["z"] - 12.0) < 0.2


def test_cad_adapters_registry_mcp_json_and_security_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapters = {a["id"]: a for a in cad_adapters.list_cad_adapters()}
    assert {
        "solidcraft",
        "fusion360",
        "freecad",
        "openscad",
        "build123d",
        "custom_mcp",
        "custom_cli",
    }.issubset(adapters.keys())

    # Universal mcp.json includes both orbitscan-mesh and selected MCP CAD server
    mcp_cfg = cad_adapters.build_universal_mcp_config("solidcraft")
    servers = mcp_cfg["mcp_json"]["mcpServers"]
    assert "orbitscan-mesh" in servers
    assert "cad-solidcraft" in servers

    # OpenSCAD traversal sanitizer blocks absolute paths and '..' across include/use/import/surface
    cad_adapters.sanitize_openscad_script(
        'difference() { cube([20, 20, 10]); cylinder(h=12, d=6); }\n'
        'import(center=true, file="local_mesh.stl");\n'
        'surface(center=true, file="heightmap.dat");\n'
    )
    for evil_scad in (
        "include </etc/passwd>",
        "use <../secret.scad>",
        'import("/etc/hosts");',
        'import("../../escape.stl");',
        'import(center=true, file="/etc/passwd");',
        'import(convexity=5, file="../../escape.stl");',
        'surface("/etc/passwd");',
        'surface(file="/etc/passwd", center=true);',
        'surface(center=true, file="../secret.dat");',
        'surface(file="~/private.png");',
    ):
        with pytest.raises(ValueError):
            cad_adapters.sanitize_openscad_script(evil_scad)

    # Python CAD code execution is OFF by default unless ORBITSCAN_ALLOW_CAD_CODE_EXEC=1
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.delenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", raising=False)
    assert cad_adapters.is_cad_code_exec_enabled() is False
    with pytest.raises(PermissionError):
        cad_adapters.execute_cad_script("build123d", "print('blocked')", tmp_path, output_stl_name="out.stl")

    # If openscad is installed locally, verify real safe CLI export
    if shutil.which("openscad") or Path("/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD").is_file():
        res = cad_adapters.execute_cad_script("openscad", "cube([12, 10, 8]);", tmp_path, output_stl_name="scad_cube.stl")
        assert res["ok"] is True
        out_stl = Path(res["output_stl"])
        assert out_stl.is_file()
        m = trimesh.load(str(out_stl), force="mesh")
        assert m.is_watertight


def test_cad_agent_security_gates_key_masking_and_0600_perms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(app) as client:
        # 1. GET /api/health & GET /api/cad-agent/status stay accessible
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["ok"] is True

        r_st = client.get("/api/cad-agent/status")
        assert r_st.status_code == 200
        assert r_st.json()["skill_available"] is True

        # 2. Non-loopback client ('testclient') with ORBITSCAN_API_TOKEN unset MUST receive 403 on all mutating POSTs
        # Even when spoofing X-Forwarded-For: 127.0.0.1!
        spoof_hdrs = {"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"}
        assert (
            client.post("/api/cad-agent/config", json={"ai_provider": "external_agent"}, headers=spoof_hdrs).status_code
            == 403
        )
        assert (
            client.post("/api/cad-agent/test-connection", json={}, headers=spoof_hdrs).status_code == 403
        )
        assert (
            client.post("/api/cad-agent/analyze/scan_fake", json={}, headers=spoof_hdrs).status_code == 403
        )
        assert (
            client.post("/api/cad-agent/run", json={"scan_id": "scan_fake"}, headers=spoof_hdrs).status_code == 403
        )

        # 3. Enable ORBITSCAN_API_TOKEN to test authenticated security controls
        monkeypatch.setenv("ORBITSCAN_API_TOKEN", "cad-agent-test-token")
        auth_hdr = {"X-OrbitScan-Token": "cad-agent-test-token"}

        # Strict JSON Content-Type: text/plain or form POST returns 415
        r_plain = client.post(
            "/api/cad-agent/config",
            content='{"ai_provider":"external_agent"}',
            headers={**auth_hdr, "Content-Type": "text/plain"},
        )
        assert r_plain.status_code == 415

        # Reject executable/command/path fields over HTTP with 400
        for bad_settings in (
            {"command": "/bin/sh"},
            {"executable": "sh"},
            {"freecadcmd": "/usr/bin/id"},
            {"openscad_path": "/bin/echo"},
            {"args": ["-c", "id"]},
        ):
            r_exec = client.post(
                "/api/cad-agent/config",
                json={"cad_adapter": "custom_cli", "cad_settings": bad_settings},
                headers=auth_hdr,
            )
            assert r_exec.status_code == 400, f"Expected 400 for {bad_settings}, got {r_exec.status_code}"

        # Cloud base_url must be HTTPS and non-loopback
        assert (
            client.post(
                "/api/cad-agent/config",
                json={"ai_provider": "openai", "base_url": "http://api.openai.com/v1"},
                headers=auth_hdr,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/cad-agent/config",
                json={"ai_provider": "openai", "base_url": "https://127.0.0.1/v1"},
                headers=auth_hdr,
            ).status_code
            == 400
        )

        # Save secret key -> config file has 0600 mode, raw key NEVER appears in GET status
        secret_key = "sk-test-never-echo-9876"
        r_save = client.post(
            "/api/cad-agent/config",
            json={
                "ai_provider": "openai",
                "model": "gpt-4o",
                "base_url": "https://api.openai.com/v1",
                "api_key": secret_key,
                "cad_adapter": "solidcraft",
            },
            headers=auth_hdr,
        )
        assert r_save.status_code == 200
        cfg_file = tmp_path / "_cad_agent_config.json"
        assert cfg_file.is_file()
        assert stat.S_IMODE(os.stat(cfg_file).st_mode) == 0o600

        r_get = client.get("/api/cad-agent/status", headers=auth_hdr)
        assert r_get.status_code == 200
        assert secret_key not in r_get.text
        cfg_view = r_get.json()["config"]
        assert cfg_view["api_key_configured"] is True
        assert cfg_view["api_key_hint"].endswith("9876")

        # Changing base_url or ai_provider MUST clear the stored API key automatically
        r_switch = client.post(
            "/api/cad-agent/config",
            json={"ai_provider": "openai", "base_url": "https://other.example.com/v1"},
            headers=auth_hdr,
        )
        assert r_switch.status_code == 200
        assert r_switch.json()["config"]["api_key_configured"] is False

        # Host-header allowlist rejects DNS rebinding hostnames with 400
        r_rebind = client.get("/api/health", headers={"Host": "evil.attacker.example"})
        assert r_rebind.status_code == 400


def test_cad_agent_analyze_and_external_agent_handoff_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "cad-lifecycle-token")
    auth_hdr = {"X-OrbitScan-Token": "cad-lifecycle-token"}

    # Prepare an isolated scan session with a watertight millimeter STL
    scan_id = "scan_test_box_01"
    sdir = tmp_path / scan_id
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    _make_box_with_hole_stl(out_dir / "print_ready_cad_mm.stl")
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": scan_id,
                "name": "Test Box With Hole",
                "metrology": {"calibrated": True, "dimensions_mm": {"x": 40.0, "y": 30.0, "z": 12.0}},
            }
        ),
        encoding="utf-8",
    )

    with TestClient(app) as client:
        # 1. Deterministic mesh analysis endpoint
        r_an = client.post(f"/api/cad-agent/analyze/{scan_id}", json={}, headers=auth_hdr)
        assert r_an.status_code == 200, f"Analyze failed: {r_an.text}"
        an = r_an.json()
        assert an["ok"] is True
        assert an["inspection"]["watertight"] is True
        assert (sdir / "output" / "mesh_analysis.json").is_file()
        assert (sdir / "output" / "comparison_views.png").is_file()
        assert (sdir / "output" / "agent_handoff.md").is_file()

        # 2. Universal mcp-config endpoint
        r_mcp = client.get("/api/cad-agent/mcp-config?cad_adapter=solidcraft", headers=auth_hdr)
        assert r_mcp.status_code == 200
        assert "orbitscan-mesh" in r_mcp.json()["mcp_json"]["mcpServers"]

        # 3. External agent handoff job lifecycle
        r_run = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": scan_id,
                "part_name": "Test Mounting Block",
                "material": "PETG",
                "real_measurement_mm": "40.0 mm overall X length",
                "ai_provider": "external_agent",
                "cad_adapter": "solidcraft",
            },
            headers=auth_hdr,
        )
        assert r_run.status_code == 200, f"Run failed: {r_run.text}"
        job_id = r_run.json()["job_id"]

        # Poll briefly until external_agent handoff packet finishes
        job = None
        for _ in range(40):
            r_j = client.get(f"/api/cad-agent/jobs/{job_id}", headers=auth_hdr)
            assert r_j.status_code == 200
            job = r_j.json()
            if job["status"] in ("completed", "handoff_ready", "failed"):
                break
            time.sleep(0.1)

        assert job is not None
        assert job["status"] in ("completed", "handoff_ready"), f"Unexpected job status: {job}"
        art_names = {a["name"] for a in job["artifacts"]}
        assert "agent_handoff.md" in art_names
        assert "mcp.json" in art_names

        # Download job artifact (mcp.json) and verify sandbox + attachment security headers
        r_art = client.get(f"/api/cad-agent/jobs/{job_id}/artifacts/mcp.json", headers=auth_hdr)
        assert r_art.status_code == 200
        assert "orbitscan-mesh" in r_art.text
        assert "attachment" in (r_art.headers.get("content-disposition") or "").lower()
        assert r_art.headers.get("content-security-policy") == "sandbox"


def test_cad_agent_and_adapter_reject_symlink_output_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Symlinked or out-of-directory rebuilt STLs must be rejected before reading bytes."""
    import asyncio

    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_HOST_BYTES", encoding="utf-8")

    # 1. Direct guard inside cad_adapters.execute_cad_script
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    monkeypatch.setattr(cad_adapters, "_find_build123d", lambda: True)

    def _fake_subprocess_creating_symlink(cmd, **kwargs):
        out_path = Path(cmd[-1])
        out_path.symlink_to(outside_secret)

        class _Proc:
            returncode = 0
            stdout = ""
            stderr = ""

        return _Proc()

    monkeypatch.setattr(cad_adapters.subprocess, "run", _fake_subprocess_creating_symlink)
    with pytest.raises(ValueError, match="symlink|escapes"):
        cad_adapters.execute_cad_script(
            "build123d",
            "# stub",
            work_dir,
            output_stl_name="rebuilt_cad_mm.stl",
        )

    # 2. Defense-in-depth guard inside cad_agent._run_cad_agent_job
    scans_dir = tmp_path / "scans"
    scan_id = "scan_symlink_test"
    out_dir = scans_dir / scan_id / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    _make_box_with_hole_stl(out_dir / "print_ready_cad_mm.stl")
    (scans_dir / scan_id / "session.json").write_text(
        json.dumps({"id": scan_id, "name": "Symlink Guard Test"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)

    async def _fake_call_ai(**kwargs) -> str:
        return "```openscad\ncube([10, 10, 10]);\n```"

    def _fake_exec_returning_symlink(adapter_id, script, job_dir, **kwargs):
        sym = Path(job_dir) / "rebuilt_cad_mm.stl"
        sym.symlink_to(outside_secret)
        return {"ok": True, "output_stl": str(sym), "stdout": "", "stderr": ""}

    monkeypatch.setattr(cad_agent, "_call_ai_provider_for_cad_script", _fake_call_ai)
    monkeypatch.setattr(cad_agent, "execute_cad_script", _fake_exec_returning_symlink)

    job_id = "job_symlink_guard"
    cad_agent._JOBS[job_id] = {
        "job_id": job_id,
        "scan_id": scan_id,
        "status": "queued",
        "stage": "queued",
        "progress": 0.0,
        "log": [],
        "artifacts": [],
    }
    try:
        asyncio.run(
            cad_agent._run_cad_agent_job(
                job_id,
                scan_id,
                scans_dir / scan_id,
                out_dir / "print_ready_cad_mm.stl",
                part_name="Symlink Test",
                material="PETG",
                real_measurement_mm="",
                notes="",
                ai_provider="openai",
                model="gpt-4o",
                base_url="https://api.openai.com/v1",
                api_key="sk-fake",
                cad_adapter="openscad",
                cad_settings={},
            )
        )
        job = cad_agent._JOBS[job_id]
        assert job["status"] == "failed", f"Expected failed job on symlink escape, got {job}"
        assert "symlink" in (job.get("error") or "").lower() or "escapes" in (job.get("error") or "").lower()
        assert not (out_dir / "rebuilt_cad_mm.stl").exists()
    finally:
        cad_agent._JOBS.pop(job_id, None)
