# SPDX-License-Identifier: AGPL-3.0-or-later
"""P0 security audit regression tests: /resume & revision photo-consent isolation,
cad_vision symlink/traversal guards, cleanup/slicer symlink guards, Host header checks,
WS paired-device role confinement, and 100.64.0.0/10 (CGNAT/Tailscale) subnet trust.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict

import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

import backend.cad_agent as cad_agent
import backend.cad_vision as cad_vision
import backend.server as server


def _make_jpeg(path: Path, color: tuple[int, int, int] = (40, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path, format="JPEG", quality=85)
    return path


def _make_png(path: Path, color: tuple[int, int, int] = (80, 160, 90)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path, format="PNG")
    return path


def _make_box_stl(path: Path, extents: tuple[float, float, float] = (40.0, 30.0, 20.0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=extents)
    mesh.export(str(path))
    return path


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "CERTS_DIR", certs_dir)
    monkeypatch.setattr(cad_agent, "_config_path", lambda: tmp_path / "cad_agent_config.json")
    monkeypatch.setattr(server, "_PAIRED_DEVICES_CACHE", None)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
    cad_agent._JOBS.clear()
    cad_agent._JOB_TASKS.clear()
    cad_agent._ACTIVE_JOB_TASK = None
    yield scans_dir
    cad_agent._JOBS.clear()
    cad_agent._JOB_TASKS.clear()
    cad_agent._ACTIVE_JOB_TASK = None


def _seed_resume_job(
    scans_dir: Path,
    *,
    job_id: str,
    scan_id: str,
    provider: str,
    model: str,
    include_scan_photos: bool = True,
    consented_providers: list[str] | None = None,
    with_photo_sheet: bool = True,
) -> tuple[Path, Path]:
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    job_dir.mkdir(parents=True, exist_ok=True)

    _make_box_stl(out_dir / "calibrated_part_mm.stl")
    _make_png(out_dir / cad_agent.SCAN_VIEWS_PNG)
    _make_png(out_dir / cad_agent.SCAN_SECTIONS_PNG)
    _make_png(job_dir / "cad_vs_scan_views.png")
    if with_photo_sheet:
        _make_png(job_dir / cad_agent.SCAN_PHOTOS_PNG, color=(200, 50, 50))

    (out_dir / "agent_handoff.md").write_text(
        "# Scan Analysis\nMeasured box: 40 x 30 x 20 mm.\n\n"
        "## Representative Scan Photos (Opt-In)\n"
        f"File: `scans/{scan_id}/cad_job/{job_id}/{cad_agent.SCAN_PHOTOS_PNG}`. "
        f"{cad_agent.SCAN_PHOTOS_PNG} shows 4 real photos of the part: #1 Front · Mid 35°.\n\n"
        "## Detected Circular Features\n[]\n",
        encoding="utf-8",
    )
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": scan_id,
                "name": "Bracket Test",
                "frames": [],
                "reconstruction": {"status": "completed", "mesh_path": "output/calibrated_part_mm.stl"},
                "metrology": {"calibrated_mm": True, "scale_source": "manual"},
            }
        ),
        encoding="utf-8",
    )
    job: Dict[str, Any] = {
        "id": job_id,
        "scan_id": scan_id,
        "part_name": "Bracket Test",
        "material": "PETG",
        "notes": "Keep walls 2.4 mm",
        "real_measurement_mm": "40 mm",
        "status": "paused_usage_limit",
        "stage": "paused_usage_limit",
        "progress": 0.4,
        "ai_provider": provider,
        "model": model,
        "cad_adapter": "openscad",
        "require_review": False,
        "scale_confirmed": True,
        "include_scan_photos": include_scan_photos,
        "scan_photo_count": 4,
        "selected_scan_photos_count": 4 if with_photo_sheet else 0,
        "max_attempts": 1,
        "pause_reason": "usage_limit",
        "can_resume": True,
        "log": [],
        "artifacts": [],
    }
    if consented_providers is not None:
        job["scan_photos_consented_providers"] = list(consented_providers)
    cad_agent._JOBS[job_id] = job
    cad_agent._save_job_state(job_dir, job)
    return sdir, job_dir


def _wait_for_job(client: TestClient, job_id: str, timeout_s: float = 15.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/cad-agent/jobs/{job_id}")
        assert r.status_code == 200, r.text
        data = r.json()
        if data.get("status") not in ("running", "queued"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout_s}s")


def _patch_direct_cad_mocks(
    monkeypatch: pytest.MonkeyPatch,
    captured_calls: list[Dict[str, Any]],
) -> None:
    async def _fake_call_ai(**kwargs: Any) -> str:
        captured_calls.append(
            {
                "provider_id": kwargs.get("provider_id"),
                "user_prompt": str(kwargs.get("user_prompt") or ""),
                "image_paths": [Path(p).name for p in (kwargs.get("image_paths") or []) if p is not None],
            }
        )
        return "```openscad\ncube([40, 30, 20], center=true);\n```"

    def _fake_exec_openscad(_adapter: str, script: str, work_dir: Path, **_kwargs: Any) -> Dict[str, Any]:
        out_stl = Path(work_dir) / "rebuilt_cad_mm.stl"
        _make_box_stl(out_stl)
        (Path(work_dir) / "model.scad").write_text(script, encoding="utf-8")
        return {"ok": True, "output_stl": str(out_stl)}

    monkeypatch.setattr(cad_agent, "_call_ai_provider_for_cad_script", _fake_call_ai)
    monkeypatch.setattr(cad_agent, "execute_cad_script", _fake_exec_openscad)
    monkeypatch.setattr(
        cad_agent,
        "compare_cad_to_scan",
        lambda *_a, **_k: {"p95_mm": 0.25, "mean_mm": 0.1, "grade": "PASS", "extents_mm": [40.0, 30.0, 20.0]},
    )
    monkeypatch.setattr(cad_agent, "describe_geometry", lambda *_a, **_k: "Box 40x30x20 mm")
    monkeypatch.setattr(cad_agent, "describe_mismatch", lambda *_a, **_k: "P95=0.25mm")
    monkeypatch.setattr(cad_agent, "render_scan_vs_cad", lambda _s, _c, out_png: _make_png(Path(out_png)))


# ---------------------------------------------------------------------------
# 1. Photo-consent leak fixes on /resume & /request-changes
# ---------------------------------------------------------------------------


def test_resume_local_to_anthropic_keeps_scan_photos_unless_opted_out(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scan photos are enabled by default across providers on /resume unless explicitly opted out."""
    cad_agent._write_config_atomic_0600(
        {
            "ai_provider": "anthropic",
            "model": "claude-sonnet-4-5",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-ant-test-dummy-0001",
            "cad_adapter": "openscad",
            "cad_settings": {},
        }
    )
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    _seed_resume_job(
        isolated_env,
        job_id="cad_local_to_cloud",
        scan_id="scan_p0_1",
        provider="ollama",
        model="qwen2.5-coder:14b",
        include_scan_photos=True,
        consented_providers=["ollama"],
    )

    captured: list[Dict[str, Any]] = []
    _patch_direct_cad_mocks(monkeypatch, captured)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/jobs/cad_local_to_cloud/resume",
            json={"ai_provider": "anthropic", "model": "claude-sonnet-4-5"},
        )
        assert resp.status_code == 200, resp.text
        _wait_for_job(client, "cad_local_to_cloud")

    assert len(captured) >= 1
    for call in captured:
        assert call["provider_id"] == "anthropic"
        assert cad_agent.SCAN_PHOTOS_PNG in call["image_paths"]

    job = cad_agent._JOBS["cad_local_to_cloud"]
    assert job["include_scan_photos"] is True
    assert "anthropic" in job["scan_photos_consented_providers"]


def test_resume_explicit_opt_out_blocks_photos_even_on_same_cloud_provider(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit include_scan_photos=False (or non-bool truthy string) unconditionally withholds scan photos."""
    cad_agent._write_config_atomic_0600(
        {
            "ai_provider": "anthropic",
            "model": "claude-sonnet-4-5",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-ant-test-dummy-0002",
            "cad_adapter": "openscad",
            "cad_settings": {},
        }
    )
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    _seed_resume_job(
        isolated_env,
        job_id="cad_opt_out",
        scan_id="scan_p0_2",
        provider="anthropic",
        model="claude-sonnet-4-5",
        include_scan_photos=True,
        consented_providers=["anthropic"],
    )

    captured: list[Dict[str, Any]] = []
    _patch_direct_cad_mocks(monkeypatch, captured)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/jobs/cad_opt_out/resume",
            json={"ai_provider": "anthropic", "include_scan_photos": False},
        )
        assert resp.status_code == 200, resp.text
        _wait_for_job(client, "cad_opt_out")

    assert len(captured) >= 1
    for call in captured:
        assert cad_agent.SCAN_PHOTOS_PNG not in call["image_paths"]
        assert "Representative Scan Photos" not in call["user_prompt"]

    job = cad_agent._JOBS["cad_opt_out"]
    assert job["include_scan_photos"] is False
    assert job["scan_photos_consented_providers"] == []


def test_resume_truthy_string_does_not_enable_cloud_photos(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only JSON boolean `true` grants cloud photo consent; strings like 'true' fail closed."""
    job = {
        "include_scan_photos": True,
        "scan_photos_consented_providers": ["ollama"],
    }
    allowed, consented = cad_agent._resolve_resume_scan_photo_consent(
        job,
        prev_provider="ollama",
        new_provider="anthropic",
        raw_payload={"include_scan_photos": "true"},
    )
    assert allowed is False
    assert consented == []


def test_resume_explicit_cloud_opt_in_attaches_scan_photos(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit include_scan_photos=True on /resume grants consent for the target cloud provider."""
    cad_agent._write_config_atomic_0600(
        {
            "ai_provider": "anthropic",
            "model": "claude-sonnet-4-5",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-ant-test-dummy-0003",
            "cad_adapter": "openscad",
            "cad_settings": {},
        }
    )
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    _seed_resume_job(
        isolated_env,
        job_id="cad_explicit_opt_in",
        scan_id="scan_p0_3",
        provider="ollama",
        model="qwen2.5-coder:14b",
        include_scan_photos=True,
        consented_providers=["ollama"],
    )

    captured: list[Dict[str, Any]] = []
    _patch_direct_cad_mocks(monkeypatch, captured)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/jobs/cad_explicit_opt_in/resume",
            json={"ai_provider": "anthropic", "include_scan_photos": True},
        )
        assert resp.status_code == 200, resp.text
        _wait_for_job(client, "cad_explicit_opt_in")

    assert len(captured) >= 1
    assert cad_agent.SCAN_PHOTOS_PNG in captured[0]["image_paths"]
    assert "anthropic" in cad_agent._JOBS["cad_explicit_opt_in"]["scan_photos_consented_providers"]


def test_resume_cloud_a_to_cloud_b_keeps_photos_unless_job_opted_out() -> None:
    """Omitting include_scan_photos on /resume keeps photos ON across providers; job-level False stays off."""
    job = {
        "include_scan_photos": True,
        "scan_photos_consented_providers": ["openai"],
    }
    allowed, consented = cad_agent._resolve_resume_scan_photo_consent(
        job, prev_provider="openai", new_provider="anthropic", raw_payload={}
    )
    assert allowed is True
    assert "anthropic" in consented

    opted_out_job = {"include_scan_photos": False, "scan_photos_consented_providers": []}
    opted_out_ok, _ = cad_agent._resolve_resume_scan_photo_consent(
        opted_out_job, prev_provider="openai", new_provider="anthropic", raw_payload={}
    )
    assert opted_out_ok is False

    # Staying local-to-local (ollama -> lmstudio) preserves local photos
    local_job = {"include_scan_photos": True, "scan_photos_consented_providers": ["ollama"]}
    local_ok, _ = cad_agent._resolve_resume_scan_photo_consent(
        local_job, prev_provider="ollama", new_provider="lmstudio", raw_payload={}
    )
    assert local_ok is True


def test_resume_cli_prompt_and_checkpoint_hide_scan_photos_when_withheld(isolated_env: Path) -> None:
    sdir, job_dir = _seed_resume_job(
        isolated_env,
        job_id="cad_cli_resume",
        scan_id="scan_p0_4",
        provider="ollama",
        model="qwen2.5-coder:14b",
        include_scan_photos=True,
        consented_providers=["ollama"],
    )
    cp_hidden = cad_agent._summarize_workspace_checkpoint(job_dir, "openscad", include_scan_photos=False)
    assert cad_agent.SCAN_PHOTOS_PNG not in cp_hidden["files"]

    prompt = cad_agent._build_resume_handoff_prompt(
        scan_id="scan_p0_4",
        mesh_rel="scans/scan_p0_4/output/calibrated_part_mm.stl",
        job_dir=job_dir,
        out_dir=sdir / "output",
        part_name="Bracket",
        material="PETG",
        cad_adapter="openscad",
        prev_provider="ollama",
        prev_model="qwen2.5-coder:14b",
        checkpoint=cp_hidden,
        require_review=False,
        include_scan_photos=False,
    )
    assert "Scan photos sheet:" not in prompt
    assert "Privacy rule: Do NOT open or inspect scan_photos_sheet.png" in prompt


def test_revision_strips_handoff_scan_photos_when_not_opted_in(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct revision without include_scan_photos=True must strip prior opt-in photo block from agent_handoff.md."""
    cad_agent._write_config_atomic_0600(
        {
            "ai_provider": "anthropic",
            "model": "claude-sonnet-4-5",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-ant-test-dummy-0004",
            "cad_adapter": "openscad",
            "cad_settings": {},
        }
    )
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    _, job_dir = _seed_resume_job(
        isolated_env,
        job_id="cad_rev_strip",
        scan_id="scan_p0_5",
        provider="anthropic",
        model="claude-sonnet-4-5",
        include_scan_photos=True,
        consented_providers=["anthropic"],
    )
    cad_agent._JOBS["cad_rev_strip"]["status"] = "completed"
    _make_box_stl(job_dir / "rebuilt_cad_mm.stl")
    (job_dir / "model.scad").write_text("cube([40, 30, 20], center=true);\n", encoding="utf-8")

    captured: list[Dict[str, Any]] = []
    _patch_direct_cad_mocks(monkeypatch, captured)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/jobs/cad_rev_strip/request-changes",
            json={"instructions": "Make walls 3 mm thick", "include_scan_photos": False},
        )
        assert resp.status_code == 200, resp.text
        _wait_for_job(client, "cad_rev_strip")

    assert len(captured) >= 1
    for call in captured:
        assert cad_agent.SCAN_PHOTOS_PNG not in call["image_paths"]
        assert "Representative Scan Photos" not in call["user_prompt"]
        assert cad_agent.SCAN_PHOTOS_PNG not in call["user_prompt"]
    assert cad_agent._JOBS["cad_rev_strip"]["scan_photos_consented_providers"] == []


# ---------------------------------------------------------------------------
# 2. cad_vision symlink & path-traversal guards (b4f5e51 audit)
# ---------------------------------------------------------------------------


def test_cad_vision_rejects_symlinked_frames_dir_and_traversal_filenames(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_img = _make_jpeg(outside / "secret.jpg", color=(255, 0, 0))

    # Case A: symlinked frames/ directory
    sdir_sym = tmp_path / "scan_sym_frames"
    sdir_sym.mkdir()
    (sdir_sym / "frames").symlink_to(outside)
    res_sym = cad_vision.select_representative_scan_photos(
        sdir_sym, {"frames": [{"filename": "secret.jpg"}]}
    )
    assert res_sym == []

    # Case B: symlinked sdir itself
    real_sdir = tmp_path / "scan_real"
    _make_jpeg(real_sdir / "frames" / "good.jpg")
    sdir_link = tmp_path / "scan_link"
    sdir_link.symlink_to(real_sdir)
    assert cad_vision.select_representative_scan_photos(
        sdir_link, {"frames": [{"filename": "good.jpg"}]}
    ) == []

    # Case C: symlinked file, traversal, absolute path, backslash, null byte, dotfile
    frames = real_sdir / "frames"
    (frames / "link.jpg").symlink_to(secret_img)
    _make_jpeg(frames / ".hidden.jpg")
    session_data = {
        "frames": [
            {"filename": "link.jpg"},
            {"filename": "../outside/secret.jpg"},
            {"filename": str(secret_img)},
            {"filename": "sub\\secret.jpg"},
            {"filename": "bad\x00.jpg"},
            {"filename": ".hidden.jpg"},
            {"filename": "good.jpg"},
        ]
    }
    selected = cad_vision.select_representative_scan_photos(real_sdir, session_data)
    assert [p["filename"] for p in selected] == ["good.jpg"]


def test_cad_vision_render_scan_photo_sheet_refuses_symlink_output_and_input(tmp_path: Path) -> None:
    good = _make_jpeg(tmp_path / "good.jpg")
    secret_target = tmp_path / "important.json"
    secret_target.write_text('{"keep": true}', encoding="utf-8")
    out_link = tmp_path / "scan_photos_sheet.png"
    out_link.symlink_to(secret_target)

    with pytest.raises(ValueError, match="symlink"):
        cad_vision.render_scan_photo_sheet(
            [{"path": good, "label": "#1 Front"}],
            out_link,
        )
    assert secret_target.read_text(encoding="utf-8") == '{"keep": true}'

    # Direct symlinked input photo is skipped rather than decoded
    img_link = tmp_path / "linked.jpg"
    img_link.symlink_to(good)
    out_ok = tmp_path / "out.png"
    assert cad_vision.render_scan_photo_sheet([{"path": img_link, "label": "#1 Front"}], out_ok) is None
    assert not out_ok.exists()


# ---------------------------------------------------------------------------
# 3. Host header, cleanup/slicer symlinks, WS role confinement, 100.64.0.0/10
# ---------------------------------------------------------------------------


def test_host_header_rejects_injection_characters() -> None:
    for bad in (
        "127.0.0.1/evil",
        "127.0.0.1?x=1",
        "127.0.0.1#frag",
        "user@127.0.0.1",
        "127.0.0.1 evil.com",
        "127.0.0.1\r\nX-Injected: 1",
    ):
        assert server._extract_host_without_port(bad) == ""
        assert server._is_trusted_host(bad, "127.0.0.1") is False


def test_cleanup_and_slicer_reject_symlinked_output_or_stl(isolated_env: Path) -> None:
    sid = "scan_sym_cleanup"
    sdir = isolated_env / sid
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    orig = _make_box_stl(out_dir / "calibrated_part_mm.stl")
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": sid,
                "name": "Symlink Test",
                "frames": [],
                "reconstruction": {"status": "completed", "mesh_path": "output/calibrated_part_mm.stl"},
                "metrology": {"calibrated_mm": True, "scale_source": "manual"},
            }
        ),
        encoding="utf-8",
    )
    # Plant symlink at print_ready_cad_mm.stl pointing to calibrated_part_mm.stl
    cleaned = out_dir / "print_ready_cad_mm.stl"
    cleaned.symlink_to(orig)

    client = TestClient(server.app, client=("127.0.0.1", 50000))
    r_del = client.delete(f"/api/sessions/{sid}/cad-cleanup")
    assert r_del.status_code == 400
    assert orig.is_file()

    r_post = client.post(f"/api/sessions/{sid}/cad-cleanup", json={})
    assert r_post.status_code == 400
    assert orig.is_file()

    r_slicer = client.post(f"/api/sessions/{sid}/open-in-slicer", json={"version": "cleaned"})
    assert r_slicer.status_code == 400


def test_cgnat_100_64_subnet_requires_api_token_when_unset(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """100.64.0.0/10 (CGNAT/Tailscale) peers are rejected when ORBITSCAN_API_TOKEN is unset,
    and allowed only with valid auth when ORBITSCAN_API_TOKEN is set.
    """
    assert server._is_cgnat_peer("100.64.0.1") is True
    assert server._is_cgnat_peer("100.127.255.254") is True
    assert server._is_cgnat_peer("::ffff:100.100.10.2") is True
    assert server._is_cgnat_peer("100.63.255.255") is False
    assert server._is_cgnat_peer("100.128.0.1") is False
    assert server._is_cgnat_peer("127.0.0.1") is False
    assert server._is_cgnat_peer("172.16.0.5") is False

    # Token unset: CGNAT peer blocked with 403 on /api/sessions, allowed on /api/health
    cgnat_client = TestClient(server.app, client=("100.64.10.5", 50000))
    assert cgnat_client.get("/api/health").status_code == 200
    r_blocked = cgnat_client.get("/api/sessions")
    assert r_blocked.status_code == 403
    assert "100.64.0.0/10" in r_blocked.json()["detail"]

    # Local loopback stays open when token unset
    local_client = TestClient(server.app, client=("127.0.0.1", 50000))
    assert local_client.get("/api/sessions").status_code == 200

    # Token set: CGNAT peer requires valid auth (401 without token, 200 with master token)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-secret-token-p0-test")
    assert cgnat_client.get("/api/sessions").status_code == 401
    assert cgnat_client.get(
        "/api/sessions", headers={"X-OrbitScan-Token": "master-secret-token-p0-test"}
    ).status_code == 200


def test_ws_paired_device_cannot_claim_studio_role_and_sanitizes_device_name(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paired-device token must stay confined to role='single' even if ?role=studio is requested."""
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-secret-token-ws-test")
    sid = "scan_ws_role"
    sdir = isolated_env / sid
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "session.json").write_text(json.dumps({"id": sid, "name": "WS Test", "frames": []}), encoding="utf-8")

    # Mint a real paired-device token via pair-code + pair-exchange
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    r_code = client.post(
        "/api/auth/pair-code",
        headers={"X-OrbitScan-Token": "master-secret-token-ws-test"},
        json={},
    )
    assert r_code.status_code == 200, r_code.text
    code = r_code.json()["code"]
    r_ex = client.post(
        "/api/auth/pair-exchange",
        json={"code": code, "device_name": "Test Phone"},
    )
    assert r_ex.status_code == 200, r_ex.text
    device_token = r_ex.json()["device_token"]

    with client.websocket_connect(
        f"/ws/{sid}?role=studio&device_name=Bad%0d%0aPhone",
        headers={"X-OrbitScan-Token": device_token},
    ) as ws:
        # First broadcast is devices list
        first_msg = ws.receive_json()
        assert first_msg["type"] == "devices_updated"
        devices = first_msg["devices"]
        assert len(devices) == 1
        assert devices[0]["role"] == "single"
        assert "\r" not in devices[0]["device_name"]
        assert "\n" not in devices[0]["device_name"]

        # Attempt to send studio-only set_torch command; must NOT be echoed back to single clients
        ws.send_json({"type": "set_torch", "enabled": True})
        ws.send_json({"type": "clock_ping", "t0": 123})
        reply = ws.receive_json()
        assert reply["type"] == "clock_pong"
