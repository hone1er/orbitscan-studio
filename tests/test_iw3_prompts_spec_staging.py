# SPDX-License-Identifier: AGPL-3.0-or-later
"""Track IW-3 tests: spec aruco_only, ledger parametric rebuild escalation, reproject staging, prompt sync & skills."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
import trimesh
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
MESHKIT_SRC = ROOT / "tools" / "meshkit" / "src"
if str(MESHKIT_SRC) not in sys.path:
    sys.path.insert(0, str(MESHKIT_SRC))

from backend.cad_agent import prompts, runners, spec_builder, store  # noqa: E402
from meshkit.ledger import (  # noqa: E402
    PARAMETRIC_REBUILD_QA_FAILURE_THRESHOLD,
    get_ledger_status,
    init_run,
    log_iteration,
)
from meshkit.spec import SpecError, open_questions, validate_spec  # noqa: E402


def _write_box_stl(path: Path, extents: tuple[float, float, float] = (40.0, 30.0, 20.0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box(extents=extents).export(str(path), file_type="stl")
    return path


# ---------------------------------------------------------------------------
# 1. spec.py — aruco_only vs confirmed vs unconfirmed
# ---------------------------------------------------------------------------


def test_spec_scale_aruco_only_non_blocking_and_confirmed_unconfirmed_rules() -> None:
    base = {
        "part_name": "bracket_iw3",
        "mode": "replica",
        "sources": ["work/scan_canonical.stl"],
    }

    # aruco_only requires only `source` and permits optional metadata including rms_mm
    spec_aruco_min = validate_spec({
        **base,
        "scale": {"status": "aruco_only", "source": "aruco_mat_v2"},
    })
    assert spec_aruco_min["scale"]["status"] == "aruco_only"
    assert open_questions(spec_aruco_min) == []

    spec_aruco_full = validate_spec({
        **base,
        "scale": {
            "status": "aruco_only",
            "source": "aruco_mat_v2",
            "feature": "outer_span_x",
            "real_mm": 80.0,
            "scan_mm": 80.0,
            "reason": "Calibrated from ArUco mat only",
            "rms_mm": 0.14,
        },
    })
    assert spec_aruco_full["scale"]["rms_mm"] == pytest.approx(0.14)
    assert open_questions(spec_aruco_full) == []

    # aruco_only without source fails validation
    with pytest.raises(SpecError):
        validate_spec({**base, "scale": {"status": "aruco_only"}})

    # unconfirmed remains blocking in open_questions
    spec_unconf = validate_spec({
        **base,
        "scale": {"status": "unconfirmed", "reason": "No calibration target or caliper measurement"},
    })
    qs = open_questions(spec_unconf)
    assert len(qs) == 1
    assert "unconfirmed" in qs[0].lower()

    # confirmed still requires feature, real_mm, scan_mm, source
    with pytest.raises(SpecError):
        validate_spec({**base, "scale": {"status": "confirmed", "source": "caliper"}})

    spec_conf = validate_spec({
        **base,
        "scale": {
            "status": "confirmed",
            "feature": "overall_width",
            "real_mm": 40.0,
            "scan_mm": 40.1,
            "source": "digital_caliper",
        },
    })
    assert open_questions(spec_conf) == []


# ---------------------------------------------------------------------------
# 2. spec_builder.py — aruco_only vs confirmed vs unconfirmed
# ---------------------------------------------------------------------------


def test_spec_builder_distinguishes_aruco_only_from_user_confirmed(tmp_path: Path) -> None:
    mesh = _write_box_stl(tmp_path / "scan.stl", extents=(50.0, 30.0, 20.0))

    # ArUco calibrated only -> aruco_only (non-blocking)
    out_aruco = spec_builder.build_and_write_job_spec(
        tmp_path / "job_aruco",
        part_name="aruco_part",
        canonical_mesh_path=mesh,
        scale_calibrated=True,
        scale_confirmed=False,
    )
    assert out_aruco["spec"]["scale"]["status"] == "aruco_only"
    assert "aruco" in out_aruco["spec"]["scale"]["source"].lower()
    assert open_questions(out_aruco["spec"]) == []

    # Explicit user confirmation -> confirmed
    out_conf = spec_builder.build_and_write_job_spec(
        tmp_path / "job_conf",
        part_name="conf_part",
        canonical_mesh_path=mesh,
        scale_calibrated=True,
        scale_confirmed=True,
    )
    assert out_conf["spec"]["scale"]["status"] == "confirmed"
    assert out_conf["spec"]["scale"]["source"] == "user_confirmed_scale"

    # Explicit real_measurement_mm -> confirmed even when scale_confirmed=False
    out_meas = spec_builder.build_and_write_job_spec(
        tmp_path / "job_meas",
        part_name="meas_part",
        canonical_mesh_path=mesh,
        scale_calibrated=True,
        scale_confirmed=False,
        real_measurement_mm="50.0 mm outer X",
    )
    assert out_meas["spec"]["scale"]["status"] == "confirmed"
    assert out_meas["spec"]["scale"]["source"] == "user_real_measurement_mm"

    # Neither -> unconfirmed
    out_unconf = spec_builder.build_and_write_job_spec(
        tmp_path / "job_unconf",
        part_name="unconf_part",
        canonical_mesh_path=mesh,
        scale_calibrated=False,
        scale_confirmed=False,
    )
    assert out_unconf["spec"]["scale"]["status"] == "unconfirmed"
    assert len(open_questions(out_unconf["spec"])) == 1


# ---------------------------------------------------------------------------
# 3. ledger.py — parametric_rebuild clean-source escalation & messaging
# ---------------------------------------------------------------------------


def test_ledger_parametric_rebuild_avoids_false_escalation_and_clean_message(tmp_path: Path) -> None:
    src = tmp_path / "scan_canonical.stl"
    _write_box_stl(src)

    # A) parametric_rebuild=True on clean source does NOT escalate at 2, 3, or 4 consecutive QA failures
    run_param = tmp_path / "run_parametric"
    init_run(run_param, part_name="housing", source_files=[src])

    for i in range(1, PARAMETRIC_REBUILD_QA_FAILURE_THRESHOLD):
        ev = log_iteration(
            run_param,
            version_tag=f"v{i}",
            base_input=src,
            operations_summary=f"parametric pass {i}",
            qa_passed=False,
            parametric_rebuild=True,
        )
        assert ev["stacked_depth"] == 0
        assert ev["rebuilt_from_clean_source"] is True
        assert ev["escalate_fresh_rebuild"] is False, f"Should not escalate on clean parametric pass {i}"
        assert get_ledger_status(run_param)["escalate_fresh_rebuild"] is False

    # At threshold (5), it escalates with a clean message (never "Stop stacking mesh patches" when stacked_depth == 0)
    ev_thresh = log_iteration(
        run_param,
        version_tag=f"v{PARAMETRIC_REBUILD_QA_FAILURE_THRESHOLD}",
        base_input=src,
        operations_summary="parametric pass at threshold",
        qa_passed=False,
        parametric_rebuild=True,
    )
    assert ev_thresh["escalate_fresh_rebuild"] is True
    assert "Stop stacking mesh patches" not in (ev_thresh["escalation_reason"] or "")
    st_thresh = get_ledger_status(run_param)
    assert st_thresh["escalate_fresh_rebuild"] is True
    assert "Stop stacking mesh patches" not in (st_thresh["escalation_reason"] or "")

    # B) Backward compatibility: default parametric_rebuild=False escalates on 2 failures,
    #    and stacked_depth == 0 still omits "Stop stacking mesh patches"
    run_compat = tmp_path / "run_compat"
    init_run(run_compat, part_name="housing_compat", source_files=[src])
    log_iteration(run_compat, "v1", src, "pass 1", qa_passed=False)
    ev2 = log_iteration(run_compat, "v2", src, "pass 2", qa_passed=False)
    assert ev2["stacked_depth"] == 0
    assert ev2["escalate_fresh_rebuild"] is True
    assert "Stop stacking mesh patches" not in (ev2["escalation_reason"] or "")

    # C) Derived-output stacking (stacked_depth > 0) keeps the "Stop stacking mesh patches" warning
    run_stacked = tmp_path / "run_stacked"
    init_run(run_stacked, part_name="housing_stacked", source_files=[src])
    derived = tmp_path / "derived_v1.stl"
    log_iteration(run_stacked, "v1", derived, "patch 1", qa_passed=False)
    ev_st2 = log_iteration(run_stacked, "v2", derived, "patch 2", qa_passed=False)
    assert ev_st2["stacked_depth"] == 2
    assert ev_st2["escalate_fresh_rebuild"] is True
    assert "Stop stacking mesh patches" in (ev_st2["escalation_reason"] or "")


# ---------------------------------------------------------------------------
# 4. runners.py — Auto-staged reproject JSONs, privacy guard, and symlink rejection
# ---------------------------------------------------------------------------


def _make_calibrated_session(tmp_path: Path, scan_id: str = "scan_iw3_cal") -> tuple[Path, Path, list[list[float]]]:
    sdir = tmp_path / scan_id
    out_dir = sdir / "output"
    frames_dir = sdir / "frames"
    recon_dir = sdir / "recon_input"
    for d in (out_dir, frames_dir, recon_dir):
        d.mkdir(parents=True, exist_ok=True)

    raw_stl = _write_box_stl(out_dir / "calibrated_part_mm.stl")

    # Frame 1 has .heic in frames/ and .jpg in recon_input/ -> must prefer recon_input/frame_01.jpg!
    (frames_dir / "frame_01.heic").write_bytes(b"FAKE_HEIC_BYTES")
    Image.new("RGB", (320, 240), (80, 120, 160)).save(recon_dir / "frame_01.jpg", format="JPEG")
    Image.new("RGB", (320, 240), (140, 100, 90)).save(frames_dir / "frame_02.jpg", format="JPEG")

    k_mat = [[300.0, 0.0, 160.0], [0.0, 300.0, 120.0], [0.0, 0.0, 1.0]]
    r_id = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    frames_meta = [
        {
            "filename": "frame_01.heic",
            "camera_pose": {"R": r_id, "t": [0.0, 0.0, 200.0]},
            "analysis": {
                "verdict": "good",
                "quality_score": 90,
                "pose": {"pose_valid": True, "azimuth_deg": 0.0, "elevation_deg": 20.0},
            },
        },
        {
            "filename": "frame_02.jpg",
            "camera_pose": {"R": r_id, "t": [10.0, -5.0, 210.0]},
            "analysis": {
                "verdict": "good",
                "quality_score": 85,
                "pose": {"pose_valid": True, "azimuth_deg": 90.0, "elevation_deg": 25.0},
            },
        },
    ]
    (sdir / "session.json").write_text(
        json.dumps({
            "id": scan_id,
            "metrology": {"calibrated": True},
            "camera_calibration": {
                "K": k_mat,
                "dist_coeffs": [0.01, -0.02, 0.0, 0.0, 0.0],
                "calibration_ref_dims": [320, 240],
            },
            "frames": frames_meta,
        }),
        encoding="utf-8",
    )
    tf_4x4 = [
        [1.0, 0.0, 0.0, 1.5],
        [0.0, 1.0, 0.0, -2.0],
        [0.0, 0.0, 1.0, 0.5],
        [0.0, 0.0, 0.0, 1.0],
    ]
    return sdir, raw_stl, tf_4x4


def test_reproject_staging_respects_privacy_transform_keys_and_symlink_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runners, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(store, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(runners, "is_cad_code_exec_enabled", lambda: False)
    monkeypatch.setattr(runners, "_provider_adapter_compatibility", lambda *_a, **_kw: (True, ""))

    sdir, raw_stl, tf_4x4 = _make_calibrated_session(tmp_path)

    # Mock canonical scan to emit a deterministic 4x4 transform
    def _fake_canon(mesh_p: Path, work_dir: Path, session_data: Any = None) -> Dict[str, Any]:
        work_dir.mkdir(parents=True, exist_ok=True)
        canon_stl = work_dir / "scan_canonical.stl"
        canon_stl.write_bytes(mesh_p.read_bytes())
        return {
            "canonical_stl": canon_stl,
            "transform_json": None,
            "scan_raw_to_canonical_4x4": tf_4x4,
            "canonical_to_scan_raw_4x4": tf_4x4,
            "leveling_applied": True,
            "tier": "A",
            "available": True,
        }

    monkeypatch.setattr(runners, "_maybe_prepare_canonical_scan", _fake_canon)

    # 1. Privacy check: include_scan_photos=False MUST NOT write reproject_photos.json, reproject_tf.json, or key_photos
    job_priv_id = "cad_iw3_priv"
    runners._JOBS[job_priv_id] = {
        "id": job_priv_id,
        "scan_id": sdir.name,
        "part_name": "PrivacyPart",
        "cad_adapter": "solidcraft",
        "require_review": True,
        "include_scan_photos": False,
        "artifacts": [],
        "log": [],
    }
    try:
        asyncio.run(
            runners._run_cad_agent_job(
                job_priv_id,
                sdir.name,
                sdir,
                raw_stl,
                part_name="PrivacyPart",
                material="PETG",
                notes="",
                real_measurement_mm="",
                ai_provider="claude_code",
                model="claude-sonnet-4-6",
                base_url="",
                api_key="",
                cad_adapter="solidcraft",
                cad_settings={},
                require_review=True,
                include_scan_photos=False,
            )
        )
        priv_dir = sdir / "cad_job" / job_priv_id
        assert not (priv_dir / "work" / "reproject_photos.json").exists()
        assert not (priv_dir / "work" / "reproject_tf.json").exists()
        assert not (priv_dir / "work" / "key_photos").exists()
        priv_cli = runners._JOBS[job_priv_id]["cli_command"]
        assert "reproject_photos.json" not in priv_cli
        assert "reproject_tf.json" not in priv_cli
    finally:
        runners._JOBS.pop(job_priv_id, None)

    # 2. Opt-in: include_scan_photos=True writes both JSONs with recon_input/*.jpg preference & both transform keys
    job_opt_id = "cad_iw3_optin"
    runners._JOBS[job_opt_id] = {
        "id": job_opt_id,
        "scan_id": sdir.name,
        "part_name": "CalibratedPart",
        "cad_adapter": "solidcraft",
        "require_review": True,
        "include_scan_photos": True,
        "artifacts": [],
        "log": [],
    }
    try:
        asyncio.run(
            runners._run_cad_agent_job(
                job_opt_id,
                sdir.name,
                sdir,
                raw_stl,
                part_name="CalibratedPart",
                material="PETG",
                notes="",
                real_measurement_mm="",
                ai_provider="claude_code",
                model="claude-sonnet-4-6",
                base_url="",
                api_key="",
                cad_adapter="solidcraft",
                cad_settings={},
                require_review=True,
                include_scan_photos=True,
            )
        )
        opt_dir = sdir / "cad_job" / job_opt_id
        rp_path = opt_dir / "work" / "reproject_photos.json"
        tf_path = opt_dir / "work" / "reproject_tf.json"
        assert rp_path.is_file() and not rp_path.is_symlink()
        assert tf_path.is_file() and not tf_path.is_symlink()

        rp_data = json.loads(rp_path.read_text(encoding="utf-8"))
        assert isinstance(rp_data.get("views"), list) and len(rp_data["views"]) == 2
        paths = [Path(v["photo_path"]) for v in rp_data["views"]]
        # Must prefer recon_input/frame_01.jpg over frames/frame_01.heic
        assert any(p.parent.name == "recon_input" and p.name == "frame_01.jpg" for p in paths)
        assert all(p.suffix.lower() != ".heic" for p in paths)
        for v in rp_data["views"]:
            assert "K" in v and "R" in v and "t" in v and "T_world_to_cam" in v
            assert "dist_coeffs" in v and "label" in v

        tf_data = json.loads(tf_path.read_text(encoding="utf-8"))
        assert tf_data["canonical_transform_4x4"] == tf_4x4
        assert tf_data["scan_raw_to_canonical_4x4"] == tf_4x4

        # Verify staged JSONs run directly through meshkit.tools.photo_reproject
        from meshkit.tools import photo_reproject as meshkit_photo_reproject

        reproj_out_png = opt_dir / "work" / "staged_check.png"
        reproj_res = meshkit_photo_reproject(
            str(raw_stl),
            str(reproj_out_png),
            photos_json=str(rp_path),
            canonical_transform_json=str(tf_path),
        )
        assert reproj_out_png.is_file() and reproj_out_png.stat().st_size > 0
        assert reproj_res["views_rendered"] == 2

        # Prompt embeds pre-staged workspace manifest & reproject JSON references
        cli_cmd = runners._JOBS[job_opt_id]["cli_command"]
        assert "Pre-Staged Workspace Manifest" in cli_cmd
        assert "reproject_photos.json" in cli_cmd
        assert "reproject_tf.json" in cli_cmd
    finally:
        runners._JOBS.pop(job_opt_id, None)

    # 3. Symlink rejection on work/, reproject_photos.json, reproject_tf.json, and job_dir
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.json"
    victim.write_text('{"keep": true}', encoding="utf-8")

    sym_job = tmp_path / "sym_job"
    sym_job.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        runners._stage_reproject_artifacts_safe(sdir, sym_job, [], tf_4x4)

    bad_work_job = tmp_path / "bad_work_job"
    bad_work_job.mkdir()
    (bad_work_job / "work").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        runners._stage_reproject_artifacts_safe(sdir, bad_work_job, [], tf_4x4)

    bad_file_job = tmp_path / "bad_file_job"
    (bad_file_job / "work").mkdir(parents=True)
    (bad_file_job / "work" / "reproject_tf.json").symlink_to(victim)
    with pytest.raises(ValueError, match="symlink"):
        runners._stage_reproject_artifacts_safe(sdir, bad_file_job, [], tf_4x4)
    assert victim.read_text(encoding="utf-8") == '{"keep": true}'


# ---------------------------------------------------------------------------
# 5. Prompt sync & sandbox security lockdown
# ---------------------------------------------------------------------------


def test_prompt_sync_manifest_crib_sheet_review_rules_and_sandbox_lockdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runners, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(store, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(runners, "is_cad_code_exec_enabled", lambda: False)
    monkeypatch.setattr(runners, "_provider_adapter_compatibility", lambda *_a, **_kw: (True, ""))

    sdir, raw_stl, tf_4x4 = _make_calibrated_session(tmp_path, "scan_iw3_prompt")
    job_id = "cad_iw3_prompt"
    runners._JOBS[job_id] = {
        "id": job_id,
        "scan_id": sdir.name,
        "part_name": "SensorHousing",
        "cad_adapter": "solidcraft",
        "require_review": True,
        "include_scan_photos": True,
        "artifacts": [],
        "log": [],
    }
    try:
        asyncio.run(
            runners._run_cad_agent_job(
                job_id,
                sdir.name,
                sdir,
                raw_stl,
                part_name="SensorHousing",
                material="PETG",
                notes="",
                real_measurement_mm="",
                ai_provider="claude_code",
                model="claude-sonnet-4-6",
                base_url="",
                api_key="",
                cad_adapter="solidcraft",
                cad_settings={},
                require_review=True,
                include_scan_photos=True,
            )
        )
        job_dir = sdir / "cad_job" / job_id
        cli_cmd = runners._JOBS[job_id]["cli_command"]

        # Pre-staged workspace manifest & no duplicate ledger_init when run/ledger.jsonl exists
        assert (job_dir / "run" / "ledger.jsonl").is_file()
        assert "Pre-Staged Workspace Manifest" in cli_cmd
        assert "already initialized in `run/ledger.jsonl`" in cli_cmd
        assert "ledger_init" in cli_cmd and "--update" in cli_cmd
        assert "initialize ledger in" not in cli_cmd

        # No "finish immediately" contradiction when require_review=True
        assert "finish immediately" not in cli_cmd.lower()
        assert "Finish ONLY after all deliverables" in cli_cmd
        assert "verify_bundle" in cli_cmd

        # --run-dir reminder, exact review_record findings schema, unified preview.stl naming
        assert f"--run-dir {job_dir / 'run'}" in cli_cmd
        assert "sc_run" in cli_cmd and "qa_preflight" in cli_cmd and "step_export" in cli_cmd and "render_sheet" in cli_cmd
        assert '"severity":"minor"' in cli_cmd and '"summary"' in cli_cmd
        assert "preview.stl" in cli_cmd and "rebuilt_cad_mm - preview.stl" in cli_cmd

        # Inline SolidCraft v0.59.0 Crib Sheet + on-demand SKILL.md reads
        for token in (
            "SOLIDCRAFT v0.59.0 COMPACT CRIB SHEET",
            "2–3 station ruled/filleted loft",
            "0.4–0.8 mm",
            "40k–80k",
            "solid.loft",
            "solid.shell",
            "solid.fillet",
            "sketch.text",
            "solid.remove",
            "sc_run --run-dir",
            "only on demand",
        ):
            assert token in cli_cmd, f"Missing SolidCraft crib token: {token}"

        # Caliper ask, occluded interior / QA gate disclosure, lighter verification tier
        assert "caliper-measurement" in cli_cmd.lower()
        assert "occluded interior geometry" in cli_cmd.lower()
        assert "failed, waived, or overridden qa gates" in cli_cmd.lower()
        assert "lighter verification tier" in cli_cmd.lower()

        # Resume prompt parity in prompts.py
        resume_txt = prompts._build_resume_handoff_prompt(
            scan_id=sdir.name,
            mesh_rel="scans/scan_iw3_prompt/output/calibrated_part_mm.stl",
            job_dir=job_dir,
            out_dir=sdir / "output",
            part_name="SensorHousing",
            material="PETG",
            cad_adapter="solidcraft",
            prev_provider="claude_code",
            prev_model="claude-sonnet-4-6",
            checkpoint={"has_spec_json": True, "has_ledger": True, "files": ["spec.json"]},
            require_review=True,
            include_scan_photos=True,
        )
        assert "Pre-Staged Workspace Manifest" in resume_txt
        assert "already initialized in `run/ledger.jsonl`" in resume_txt
        assert "SOLIDCRAFT v0.59.0 COMPACT CRIB SHEET" in resume_txt
        assert f"--run-dir {job_dir / 'run'}" in resume_txt
        assert "--findings-json" in resume_txt and '"severity":"minor"' in resume_txt
        assert "rebuilt_cad_mm - preview.stl" in resume_txt
        assert "occluded interior geometry" in resume_txt.lower()
        assert "lighter verification tier" in resume_txt.lower()
        assert "allowed to use OrbitScan MCP" in resume_txt
    finally:
        runners._JOBS.pop(job_id, None)

    # _build_claude_allowed_tools stays strictly locked down
    allowed = prompts._build_claude_allowed_tools(cad_adapter="solidcraft")
    tokens = allowed.split(",")
    for forbidden in ("&&", "||", ";", "|", "Bash(ls", "Bash(cd", "bypassPermissions", "dangerously"):
        assert all(forbidden not in tok for tok in tokens), f"Sandbox weakened by token matching {forbidden!r}: {tokens}"
    assert "Bash(./bin/meshkit:*)" in tokens
    assert "Bash(./bin/orbitscan-mcp:*)" in tokens
    assert "Bash(.venv/bin/python:*)" in tokens
    assert "Bash(./bin/solidcraft:*)" in tokens


# ---------------------------------------------------------------------------
# 6. skills/*.md hygiene & IW-3 notes
# ---------------------------------------------------------------------------


def test_owned_skill_docs_have_no_stale_meshkit_venv_and_include_iw3_notes() -> None:
    owned_skills = [
        ROOT / "skills/mesh-visual-judge/SKILL.md",
        ROOT / "skills/scan-align-and-compare/SKILL.md",
        ROOT / "skills/fdm-printability-qa/SKILL.md",
        ROOT / "skills/watertight-mesh-cad/SKILL.md",
        ROOT / "skills/solidcraft-cad/SKILL.md",
        ROOT / "skills/scan-to-print-pipeline/SKILL.md",
        ROOT / "skills/mesh-to-cad/SKILL.md",
    ]
    for path in owned_skills:
        text = path.read_text(encoding="utf-8")
        assert "tools/meshkit/.venv/bin/python" not in text, f"Stale venv path remained in {path}"

    for path in (
        ROOT / "skills/solidcraft-cad/SKILL.md",
        ROOT / "skills/scan-to-print-pipeline/SKILL.md",
        ROOT / "skills/mesh-to-cad/SKILL.md",
    ):
        text = path.read_text(encoding="utf-8")
        assert "--run-dir" in text and "sc_run" in text, f"Missing sc_run --run-dir note in {path.name}"
        assert "preview.stl" in text, f"Missing preview.stl note in {path.name}"
        assert "aruco_only" in text, f"Missing aruco_only note in {path.name}"
        assert "Hybrid B-Rep" in text or "hybrid B-Rep" in text, f"Missing hybrid B-Rep note in {path.name}"
