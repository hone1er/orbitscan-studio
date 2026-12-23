# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for CAD Agent plain-English failure guidance, redaction, backfill, finalize, and resume clearing."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

import backend.cad_agent as cad_agent
import backend.server as server_mod


EXPECTED_GUIDANCE_KEYS = {
    "category",
    "badge",
    "headline",
    "explanation",
    "steps",
    "can_iterate_cad",
    "can_resume_workspace",
    "needs_setup",
    "has_draft_cad",
    "recommended_action",
    "prefill_note",
    "worst_faces",
    "workspace_file_count",
}

ALL_CANONICAL_CATEGORIES = {
    "openscad_source_mismatch",
    "qa_not_watertight",
    "qa_unprintable",
    "qa_deviation",
    "no_stl_produced",
    "compiler_or_script_error",
    "timeout_or_idle",
    "auth_or_config",
    "connection_error",
    "generic_error",
}

SECRET_BEARER = "Bearer tok_redaction_test_99887766"
SECRET_KEY = "key_redaction_secret_123456"


@pytest.fixture(autouse=True)
def _isolate_cad_agent_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate SCANS_DIR, in-memory job state, and API token per test."""
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server_mod, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "_JOBS", {})
    monkeypatch.setattr(cad_agent, "_JOB_TASKS", {})
    monkeypatch.setattr(cad_agent, "_ACTIVE_JOB_TASK", None)
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)
    return scans_dir


def _assert_guidance_schema(guidance: Dict[str, Any], *, expected_category: str) -> None:
    assert isinstance(guidance, dict)
    assert set(guidance.keys()) == EXPECTED_GUIDANCE_KEYS
    assert guidance["category"] == expected_category
    assert isinstance(guidance["badge"], str) and guidance["badge"].strip()
    assert isinstance(guidance["headline"], str) and guidance["headline"].strip()
    assert isinstance(guidance["explanation"], str) and guidance["explanation"].strip()
    assert isinstance(guidance["steps"], list) and len(guidance["steps"]) >= 1
    assert all(isinstance(step, str) and step.strip() for step in guidance["steps"])
    for flag in ("can_iterate_cad", "can_resume_workspace", "needs_setup", "has_draft_cad"):
        assert isinstance(guidance[flag], bool)
    assert isinstance(guidance["recommended_action"], str) and guidance["recommended_action"].strip()
    assert isinstance(guidance["prefill_note"], str) and guidance["prefill_note"].strip()
    assert isinstance(guidance["worst_faces"], list)
    assert isinstance(guidance["workspace_file_count"], int) and guidance["workspace_file_count"] >= 0


def _write_tiny_png(path: Path, size: tuple[int, int] = (16, 16)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (40, 80, 120)).save(path, format="PNG")
    return path


def _make_scan_and_job_dirs(
    scans_dir: Path,
    *,
    scan_id: str = "scan_fg_01",
    job_id: str = "job_fg_01",
) -> tuple[Path, Path, Path, Path, Path]:
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    job_dir.mkdir(parents=True, exist_ok=True)
    mesh_path = out_dir / "calibrated_part_mm.stl"
    rebuilt_stl = job_dir / "rebuilt_cad_mm.stl"
    trimesh.creation.box((40.0, 30.0, 12.0)).export(mesh_path)
    trimesh.creation.box((40.0, 30.0, 12.0)).export(rebuilt_stl)
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": scan_id,
                "name": "Failure Guidance Test Part",
                "metrology": {"calibrated": True, "calibration_method": "handheld_known_dimension"},
                "frames": [],
            }
        ),
        encoding="utf-8",
    )
    return sdir, out_dir, job_dir, mesh_path, rebuilt_stl


# ---------------------------------------------------------------------------
# 1. All 10 canonical categories + locked schema keys
# ---------------------------------------------------------------------------
def test_all_ten_categories_and_schema(tmp_path: Path) -> None:
    seen_categories: set[str] = set()
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / "notes.md").write_text("draft", encoding="utf-8")
    (ws_dir / "model.py").write_text("print('hi')\n", encoding="utf-8")

    # 1. openscad_source_mismatch (missing_openscad_src=True)
    g_missing = cad_agent._build_failure_guidance(
        {"job_id": "j1"},
        job_dir=ws_dir,
        missing_openscad_src=True,
    )
    _assert_guidance_schema(g_missing, expected_category="openscad_source_mismatch")
    assert g_missing["badge"] == "NEEDS ITERATION"
    assert g_missing["recommended_action"] == "resume_workspace"
    assert g_missing["has_draft_cad"] is True
    assert g_missing["can_iterate_cad"] is True
    assert g_missing["can_resume_workspace"] is True
    assert g_missing["needs_setup"] is False
    assert "model.scad" in g_missing["explanation"]
    assert g_missing["workspace_file_count"] == 2
    seen_categories.add(g_missing["category"])

    # 1b. openscad_source_mismatch (openscad_verified=False with verify msg)
    g_mismatch = cad_agent._build_failure_guidance(
        {"job_id": "j1b"},
        job_dir=ws_dir,
        openscad_verified=False,
        openscad_verify_msg="compiled volume differed by 24%",
    )
    _assert_guidance_schema(g_mismatch, expected_category="openscad_source_mismatch")
    assert "compiled volume differed by 24%" in g_mismatch["explanation"]
    assert g_mismatch["recommended_action"] == "resume_workspace"

    # 2. qa_not_watertight
    g_nw = cad_agent._build_failure_guidance(
        {"job_id": "j2"},
        cad_qa={"watertight": False, "printable": False},
    )
    _assert_guidance_schema(g_nw, expected_category="qa_not_watertight")
    assert g_nw["badge"] == "NEEDS ITERATION"
    assert g_nw["recommended_action"] == "refine_with_notes"
    assert g_nw["has_draft_cad"] is True
    assert g_nw["can_iterate_cad"] is True
    seen_categories.add(g_nw["category"])

    # 3. qa_unprintable (watertight=True, printable=False, concrete metrics in explanation)
    g_unp = cad_agent._build_failure_guidance(
        {"job_id": "j3"},
        cad_qa={
            "watertight": True,
            "printable": False,
            "overhang_gt45_pct": 38.5,
            "fits_build_plate": False,
            "warnings": ["thin wall"],
        },
    )
    _assert_guidance_schema(g_unp, expected_category="qa_unprintable")
    assert g_unp["badge"] == "NEEDS ITERATION"
    assert g_unp["recommended_action"] == "refine_with_notes"
    assert g_unp["has_draft_cad"] is True
    assert "38.5%" in g_unp["explanation"]
    assert "build-plate" in g_unp["explanation"]
    assert "thin wall" in g_unp["explanation"]
    seen_categories.add(g_unp["category"])

    # 4. qa_deviation
    g_dev = cad_agent._build_failure_guidance(
        {"job_id": "j4"},
        deviation={
            "grade": "FAIL",
            "p95_mm": 3.45,
            "median_mm": 0.9,
            "per_face_mm": {"back": {"p95_mm": 3.45}},
        },
        cad_qa={"watertight": True, "printable": True},
    )
    _assert_guidance_schema(g_dev, expected_category="qa_deviation")
    assert g_dev["badge"] == "NEEDS ITERATION"
    assert g_dev["recommended_action"] == "annotate_and_refine"
    assert g_dev["has_draft_cad"] is True
    assert "P95=3.45 mm" in g_dev["explanation"]
    assert "median=0.9 mm" in g_dev["explanation"]
    seen_categories.add(g_dev["category"])

    # 5. no_stl_produced
    for err in (
        "Agent finished without producing rebuilt_cad_mm.stl",
        "Agent finished without writing a new rebuilt_cad_mm.stl",
    ):
        g_nostl = cad_agent._build_failure_guidance({"job_id": "j5"}, job_dir=ws_dir, error_text=err)
        _assert_guidance_schema(g_nostl, expected_category="no_stl_produced")
        assert g_nostl["badge"] == "STOPPED — CAN CONTINUE"
        assert g_nostl["recommended_action"] == "resume_workspace"
        assert g_nostl["has_draft_cad"] is False
        assert g_nostl["can_resume_workspace"] is True
        seen_categories.add(g_nostl["category"])

    # 6. compiler_or_script_error (truncation, oversized script, compile errors)
    for trunc_err in (
        "Google Gemini response was truncated (finishReason=MAX_TOKENS)",
        "Ollama stream stopped early: done_reason=length",
    ):
        g_tr = cad_agent._build_failure_guidance({"job_id": "j6t"}, error_text=trunc_err)
        _assert_guidance_schema(g_tr, expected_category="compiler_or_script_error")
        assert g_tr["recommended_action"] == "switch_model"
        assert "cut off" in g_tr["headline"].lower()
        seen_categories.add(g_tr["category"])

    g_big = cad_agent._build_failure_guidance(
        {"job_id": "j6b"},
        error_text="existing script exceeds 120,000-char limit",
    )
    _assert_guidance_schema(g_big, expected_category="compiler_or_script_error")
    assert g_big["recommended_action"] == "switch_model"
    assert "120 kb" in g_big["headline"].lower()

    for comp_err in (
        "Output did not contain a fenced OpenSCAD block",
        "CAD generation failed after retries.",
        "SolidCraft syntax error on line 42",
    ):
        g_cp = cad_agent._build_failure_guidance({"job_id": "j6c"}, error_text=comp_err)
        _assert_guidance_schema(g_cp, expected_category="compiler_or_script_error")
        assert g_cp["recommended_action"] == "switch_model"
        assert "compile error" in g_cp["headline"].lower()

    # 7. timeout_or_idle
    for to_err in (
        "Claude Code timed out after 2400s.",
        "Agent produced no output for 600s",
        "ReadTimeout while waiting for response",
    ):
        g_to = cad_agent._build_failure_guidance({"job_id": "j7"}, error_text=to_err)
        _assert_guidance_schema(g_to, expected_category="timeout_or_idle")
        assert g_to["badge"] == "STOPPED — CAN CONTINUE"
        assert g_to["recommended_action"] == "resume_workspace"
        seen_categories.add(g_to["category"])

    # 8. auth_or_config
    for auth_err in (
        "API key is required for provider 'anthropic'",
        "HTTP 401 unauthorized",
        "HTTP 403 forbidden",
        "Claude Code CLI ('claude') not found on PATH",
    ):
        g_auth = cad_agent._build_failure_guidance({"job_id": "j8"}, error_text=auth_err)
        _assert_guidance_schema(g_auth, expected_category="auth_or_config")
        assert g_auth["badge"] == "NEEDS SETUP"
        assert g_auth["needs_setup"] is True
        assert g_auth["recommended_action"] == "open_settings"
        seen_categories.add(g_auth["category"])

    # 9. connection_error
    for conn_err in (
        "ConnectError: ConnectionRefused",
        "Google Gemini did not finish its answer",
        "Lost connection polling T3 thread",
        "Upstream returned HTTP 503",
    ):
        g_conn = cad_agent._build_failure_guidance({"job_id": "j9"}, error_text=conn_err)
        _assert_guidance_schema(g_conn, expected_category="connection_error")
        assert g_conn["badge"] == "STOPPED — CAN CONTINUE"
        assert g_conn["recommended_action"] == "resume_workspace"
        seen_categories.add(g_conn["category"])

    # 10. generic_error
    g_gen = cad_agent._build_failure_guidance({"job_id": "j10"}, error_text="Unexpected disk glitch")
    _assert_guidance_schema(g_gen, expected_category="generic_error")
    assert g_gen["badge"] == "STOPPED — CAN CONTINUE"
    assert g_gen["recommended_action"] == "resume_workspace"
    assert "Unexpected disk glitch" in g_gen["explanation"]
    seen_categories.add(g_gen["category"])

    assert seen_categories == ALL_CANONICAL_CATEGORIES


# ---------------------------------------------------------------------------
# 2. Worst-face extraction (_extract_worst_faces + qa_deviation)
# ---------------------------------------------------------------------------
def test_extract_worst_faces_nested_dict_and_qa_deviation() -> None:
    deviation = {
        "grade": "FAIL",
        "p95_mm": 4.12,
        "median_mm": 1.15,
        "per_face_mm": {
            "back": {"p95_mm": 4.12},
            "front": {"p95_mm": 2.3},
            "top": {"p95_mm": 0.50},
            "bottom": {"p95_mm": 0.2},
            "left": {"p95_mm": 1.1},
            "right": {"p95_mm": 3.0},
        },
    }
    faces = cad_agent._extract_worst_faces(deviation)
    assert faces == [
        {"face": "back", "label": "Back", "mm": 4.12},
        {"face": "right", "label": "Right", "mm": 3.0},
        {"face": "front", "label": "Front", "mm": 2.3},
    ]

    guidance = cad_agent._build_failure_guidance(
        {"job_id": "j_faces"},
        deviation=deviation,
        cad_qa={"watertight": True, "printable": True},
    )
    _assert_guidance_schema(guidance, expected_category="qa_deviation")
    assert guidance["worst_faces"] == faces
    for snippet in ("Back (4.12 mm)", "Right (3.00 mm)", "Front (2.30 mm)"):
        assert snippet in guidance["explanation"]
        assert snippet in guidance["prefill_note"]
    for excluded in ("Top", "Bottom", "Left"):
        assert excluded not in guidance["explanation"]


def test_extract_worst_faces_simple_float_shape() -> None:
    deviation = {"per_face_mm": {"+y": 4.12, "-z": 0.49, "-x": 1.8}}
    assert cad_agent._extract_worst_faces(deviation) == [
        {"face": "+y", "label": "Back", "mm": 4.12},
        {"face": "-x", "label": "Left", "mm": 1.8},
    ]


# ---------------------------------------------------------------------------
# 3. Secret redaction
# ---------------------------------------------------------------------------
def test_secret_redaction_in_error_text_and_openscad_verify_msg() -> None:
    cases = [
        cad_agent._build_failure_guidance(
            {"job_id": "j_sec1"},
            error_text=f"HTTP 401 {SECRET_BEARER} {SECRET_KEY}",
        ),
        cad_agent._build_failure_guidance(
            {"job_id": "j_sec2"},
            openscad_verified=False,
            openscad_verify_msg=f"Verify failed with {SECRET_BEARER} and {SECRET_KEY}",
        ),
    ]
    expected_categories = ("auth_or_config", "openscad_source_mismatch")
    for guidance, expected_cat in zip(cases, expected_categories, strict=True):
        _assert_guidance_schema(guidance, expected_category=expected_cat)
        all_fields = [
            guidance["headline"],
            guidance["explanation"],
            guidance["prefill_note"],
            *guidance["steps"],
        ]
        for text in all_fields:
            assert SECRET_BEARER not in text
            assert "tok_redaction_test_99887766" not in text
            assert SECRET_KEY not in text
        assert "[redacted]" in guidance["explanation"]


# ---------------------------------------------------------------------------
# 4. End-to-end _finalize_rebuilt_cad_job
# ---------------------------------------------------------------------------
def _stub_finalize_helpers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    deviation: Dict[str, Any],
    per_face_mm: Dict[str, Any] | None,
    cad_qa: Dict[str, Any],
) -> None:
    monkeypatch.setattr(cad_agent, "compare_cad_to_scan", lambda _s, _c: dict(deviation))
    monkeypatch.setattr(cad_agent, "_maybe_compute_per_face_deviation", lambda _s, _c: per_face_mm)
    monkeypatch.setattr(cad_agent, "qa_printability", lambda _c: dict(cad_qa))

    def _fake_render(_scan: str, _cad: str | None = None, out_png: str = "") -> Dict[str, Any]:
        if out_png:
            _write_tiny_png(Path(out_png))
        return {"width": 16, "height": 16}

    monkeypatch.setattr(cad_agent, "render_comparison_views", _fake_render)


def test_finalize_rebuilt_cad_job_fail_populates_and_persists_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    sdir, out_dir, job_dir, mesh_path, rebuilt_stl = _make_scan_and_job_dirs(
        scans_dir,
        scan_id="scan_fin_fail",
        job_id="job_fin_fail",
    )
    _stub_finalize_helpers(
        monkeypatch,
        deviation={"grade": "FAIL", "p95_mm": 3.45, "median_mm": 0.9, "max_mm": 5.1},
        per_face_mm={"back": {"p95_mm": 4.12}, "right": {"p95_mm": 3.0}, "top": {"p95_mm": 0.25}},
        cad_qa={"watertight": True, "printable": True, "extents_mm": {"x": 40.0, "y": 30.0, "z": 12.0}},
    )
    job: Dict[str, Any] = {
        "job_id": "job_fin_fail",
        "scan_id": "scan_fin_fail",
        "status": "running",
        "log": [],
        "artifacts": [],
        "require_review": False,
    }
    asyncio.run(
        cad_agent._finalize_rebuilt_cad_job(
            job=job,
            job_id="job_fin_fail",
            scan_id="scan_fin_fail",
            sdir=sdir,
            out_dir=out_dir,
            job_dir=job_dir,
            mesh_path=mesh_path,
            rebuilt_stl=rebuilt_stl,
            part_name="bracket",
            cad_adapter="solidcraft",
            label="TestRunner",
        )
    )

    assert job["status"] == "failed"
    assert job["promoted"] is False
    fg = job["failure_guidance"]
    _assert_guidance_schema(fg, expected_category="qa_deviation")
    assert fg["badge"] == "NEEDS ITERATION"
    assert fg["recommended_action"] == "annotate_and_refine"
    assert fg["worst_faces"] == [
        {"face": "back", "label": "Back", "mm": 4.12},
        {"face": "right", "label": "Right", "mm": 3.0},
    ]

    persisted = json.loads((job_dir / "job_state.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "failed"
    assert persisted["failure_guidance"] == fg


def test_finalize_rebuilt_cad_job_pass_clears_stale_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    sdir, out_dir, job_dir, mesh_path, rebuilt_stl = _make_scan_and_job_dirs(
        scans_dir,
        scan_id="scan_fin_pass",
        job_id="job_fin_pass",
    )
    _stub_finalize_helpers(
        monkeypatch,
        deviation={"grade": "PASS", "p95_mm": 0.22, "median_mm": 0.08, "max_mm": 0.45},
        per_face_mm={"back": {"p95_mm": 0.2}},
        cad_qa={"watertight": True, "printable": True, "extents_mm": {"x": 40.0, "y": 30.0, "z": 12.0}},
    )
    job: Dict[str, Any] = {
        "job_id": "job_fin_pass",
        "scan_id": "scan_fin_pass",
        "status": "running",
        "log": [],
        "artifacts": [],
        "require_review": False,
        "failure_guidance": {"category": "generic_error", "badge": "STALE"},
    }
    asyncio.run(
        cad_agent._finalize_rebuilt_cad_job(
            job=job,
            job_id="job_fin_pass",
            scan_id="scan_fin_pass",
            sdir=sdir,
            out_dir=out_dir,
            job_dir=job_dir,
            mesh_path=mesh_path,
            rebuilt_stl=rebuilt_stl,
            part_name="bracket",
            cad_adapter="solidcraft",
            label="TestRunner",
        )
    )

    assert job["status"] == "completed"
    assert job["promoted"] is True
    assert job["failure_guidance"] is None

    persisted = json.loads((job_dir / "job_state.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "completed"
    assert persisted["failure_guidance"] is None


# ---------------------------------------------------------------------------
# 5. Non-destructive backfill in _enrich_job_live_timings & GET /jobs/{job_id}
# ---------------------------------------------------------------------------
def test_enrich_job_live_timings_backfills_without_mutating_original() -> None:
    orig: Dict[str, Any] = {
        "job_id": "job_hist_01",
        "status": "failed",
        "error": "CAD rebuild failed QA",
        "deviation": {"grade": "FAIL", "p95_mm": 2.8, "median_mm": 0.7, "per_face_mm": {"+y": 3.2}},
        "printability": {"watertight": True, "printable": True},
        "workspace_file_count": 5,
    }
    enriched = cad_agent._enrich_job_live_timings(orig)

    assert "failure_guidance" not in orig
    assert enriched is not orig
    fg = enriched["failure_guidance"]
    _assert_guidance_schema(fg, expected_category="qa_deviation")
    assert fg["workspace_file_count"] == 5
    assert fg["worst_faces"] == [{"face": "+y", "label": "Back", "mm": 3.2}]


def test_enrich_job_live_timings_skips_usage_limit_errors() -> None:
    orig: Dict[str, Any] = {
        "job_id": "job_rl_01",
        "status": "failed",
        "error": "Rate limit reached — resets 2pm",
    }
    assert cad_agent._detect_usage_limit(orig["error"]) is not None

    enriched = cad_agent._enrich_job_live_timings(orig)
    assert "failure_guidance" not in orig
    assert "failure_guidance" not in enriched


def test_get_job_detail_returns_synthesized_guidance_without_mutating_jobs() -> None:
    orig: Dict[str, Any] = {
        "job_id": "job_get_01",
        "scan_id": "scan_get_01",
        "status": "failed",
        "error": "Agent finished without producing rebuilt_cad_mm.stl",
        "workspace_file_count": 4,
    }
    cad_agent._JOBS["job_get_01"] = orig

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        resp = client.get("/api/cad-agent/jobs/job_get_01")

    assert resp.status_code == 200
    body = resp.json()
    _assert_guidance_schema(body["failure_guidance"], expected_category="no_stl_produced")
    assert body["failure_guidance"]["workspace_file_count"] == 4
    assert "failure_guidance" not in cad_agent._JOBS["job_get_01"]


# ---------------------------------------------------------------------------
# 6. api_cad_agent_job_resume clears failure_guidance
# ---------------------------------------------------------------------------
def test_resume_endpoint_clears_failure_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    _sdir, _out_dir, job_dir, _mesh_path, _rebuilt_stl = _make_scan_and_job_dirs(
        scans_dir,
        scan_id="scan_resume_01",
        job_id="job_resume_01",
    )
    stale_guidance = cad_agent._build_failure_guidance(
        {"job_id": "job_resume_01"},
        error_text="Agent finished without producing rebuilt_cad_mm.stl",
    )
    seeded_job: Dict[str, Any] = {
        "job_id": "job_resume_01",
        "scan_id": "scan_resume_01",
        "ai_provider": "claude_code",
        "model": "sonnet",
        "cad_adapter": "solidcraft",
        "status": "failed",
        "stage": "generating_cad",
        "error": "Agent finished without producing rebuilt_cad_mm.stl",
        "failure_guidance": stale_guidance,
        "log": [],
        "resume_count": 0,
    }
    cad_agent._JOBS["job_resume_01"] = seeded_job
    (job_dir / "job_state.json").write_text(json.dumps(seeded_job, indent=2), encoding="utf-8")

    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    launched_calls: List[Dict[str, Any]] = []

    async def _fake_run_resumed(**kwargs: Any) -> None:
        launched_calls.append(kwargs)

    monkeypatch.setattr(cad_agent, "_run_resumed_cad_agent_job", _fake_run_resumed)

    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/api/cad-agent/jobs/job_resume_01/resume",
            json={"ai_provider": "claude_code", "model": "sonnet", "notes": "Continue export"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["job"]["status"] == "running"
    assert body["job"]["failure_guidance"] is None
    assert cad_agent._JOBS["job_resume_01"]["status"] == "running"
    assert cad_agent._JOBS["job_resume_01"]["failure_guidance"] is None

    persisted = json.loads((job_dir / "job_state.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "running"
    assert persisted["failure_guidance"] is None
    assert len(launched_calls) == 1


# ---------------------------------------------------------------------------
# 7. Comprehensive secret redaction across all 12 providers
# ---------------------------------------------------------------------------
def test_failure_guidance_redacts_secrets_across_all_twelve_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    all_providers = tuple(cad_agent.PROVIDER_SPECS.keys())
    assert len(all_providers) == 12

    env_secret = "unprefixed_env_secret_value_887766"
    saved_secret = "saved_custom_provider_secret_445566"
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", env_secret)
    monkeypatch.setattr(
        cad_agent.diagnostics,
        "_load_raw_config",
        lambda: {"api_key": saved_secret},
    )
    # Ensure _config_path().is_file() returns True so saved-config literal redaction path is exercised
    cfg_path = cad_agent._config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"api_key": saved_secret}), encoding="utf-8")

    # Assemble synthetic test tokens so static secret scanners do not flag test fixtures.
    synthetic_anthropic_sk = "sk-ant-" + "api03-998877665544332211"
    leaked_secrets = [
        ("openai_sk", "sk-1234567890abcdef1234567890"),
        ("openai_proj", "sk-proj-abcdef1234567890xyz"),
        ("anthropic_sk", synthetic_anthropic_sk),
        ("openrouter_sk", "sk-or-v1-aabbccddeeff0011223344"),
        ("gemini_aiza", "AIzaSyDummyGoogleKey1234567890"),
        ("bearer_tok", "Bearer my_secret_bearer_token_9911"),
        ("query_key", "https://api.example.test/v1?key=querySecretVal9876&foo=1"),
        ("query_token", "https://api.example.test/v1?token=urlTokSecret6543"),
        ("header_x_api_key", "x-api-key: rawHeaderSecretKey1234"),
        ("header_x_goog", "x-goog-api-key: rawGoogSecretKey5678"),
        ("json_api_key", '{"api_key": "jsonSecretKey901234"}'),
        ("device_osd", "osd_deviceTokenSecret987654321"),
        ("env_literal", env_secret),
        ("saved_literal", saved_secret),
    ]
    raw_fragments_that_must_vanish = [
        "sk-1234567890abcdef1234567890",
        "sk-proj-abcdef1234567890xyz",
        synthetic_anthropic_sk,
        "sk-or-v1-aabbccddeeff0011223344",
        "AIzaSyDummyGoogleKey1234567890",
        "my_secret_bearer_token_9911",
        "querySecretVal9876",
        "urlTokSecret6543",
        "rawHeaderSecretKey1234",
        "rawGoogSecretKey5678",
        "jsonSecretKey901234",
        "osd_deviceTokenSecret987654321",
        env_secret,
        saved_secret,
    ]

    for provider_id in all_providers:
        for label, sample in leaked_secrets:
            guidance = cad_agent._build_failure_guidance(
                {"id": f"job_{provider_id}_{label}", "ai_provider": provider_id},
                error_text=f"HTTP 401 unauthorized for {provider_id}: {sample}",
            )
            _assert_guidance_schema(guidance, expected_category="auth_or_config")
            rendered = " ".join(
                [
                    guidance["headline"],
                    guidance["explanation"],
                    guidance["prefill_note"],
                    *guidance["steps"],
                ]
            )
            for secret_frag in raw_fragments_that_must_vanish:
                assert secret_frag not in rendered, (
                    f"Secret {secret_frag!r} leaked for provider={provider_id} case={label}"
                )
            assert "[redacted]" in guidance["explanation"]


def test_secret_redaction_preserves_non_secret_words_and_auth_classification() -> None:
    clean = cad_agent._redact_secrets("disk_space_exceeded during task_execution_failed: invalid x-api-key")
    assert "disk_space_exceeded" in clean
    assert "task_execution_failed" in clean
    assert "invalid x-api-key" in clean

    g = cad_agent._build_failure_guidance(
        {"id": "j_auth_header_phrase"},
        error_text="invalid x-api-key: rawSecretHeaderVal1234",
    )
    _assert_guidance_schema(g, expected_category="auth_or_config")
    assert "rawSecretHeaderVal1234" not in g["explanation"]
    assert "[redacted]" in g["explanation"]
