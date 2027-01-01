# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for wiring scan metrology RMS and rig calibration provenance into spec.json & handoff."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import trimesh

from backend.cad_agent import prompts, runners as cad_runners, spec_builder

_MESHKIT_SRC = Path(__file__).resolve().parents[1] / "tools" / "meshkit" / "src"
if str(_MESHKIT_SRC) not in sys.path:
    sys.path.insert(0, str(_MESHKIT_SRC))

from meshkit.spec import open_questions, validate_spec  # noqa: E402


def _make_box_stl(path: Path, extents: tuple[float, float, float] = (50.0, 30.0, 20.0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=extents)
    mesh.export(str(path))
    return path


def test_spec_builder_records_scan_rms_and_valid_rig_calibration(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    mesh_path = _make_box_stl(job_dir / "scan.stl")

    out = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="horn_cover",
        canonical_mesh_path=mesh_path,
        scale_calibrated=True,
        scale_confirmed=False,
        calibration_method="pose_direct_aruco_sim3",
        calibration_rms_mm=0.3572,
        rig_calibration={
            "valid": True,
            "status": "amber",
            "reprojection_rms_mm": 0.5055,
            "rotation_rms_deg": 0.21,
            "rig_profile": "xl_450",
        },
    )
    spec = validate_spec(out["spec"])
    assert open_questions(spec) == []
    scale = spec["scale"]
    assert scale["status"] == "aruco_only"
    assert scale["rms_mm"] == pytest.approx(0.3572)
    src = scale["source"]
    assert "pose_direct_aruco_sim3" in src
    assert "0.357 mm" in src
    assert "amber" in src
    assert "0.505 mm" in src


def test_spec_builder_falls_back_to_rig_rms_and_ignores_invalid_rig(tmp_path: Path) -> None:
    mesh_path = _make_box_stl(tmp_path / "scan.stl")

    out_rig_fallback = spec_builder.build_and_write_job_spec(
        tmp_path / "job_rig",
        part_name="rig_fallback",
        canonical_mesh_path=mesh_path,
        scale_calibrated=True,
        scale_confirmed=False,
        calibration_method="pose_direct_rig_kinematics_sim3",
        calibration_rms_mm=None,
        rig_calibration={
            "valid": True,
            "status": "green",
            "reprojection_rms_mm": 0.281,
        },
    )
    scale_fb = validate_spec(out_rig_fallback["spec"])["scale"]
    assert scale_fb["rms_mm"] == pytest.approx(0.281)
    assert "green" in scale_fb["source"]
    assert "0.281 mm" in scale_fb["source"]

    out_invalid = spec_builder.build_and_write_job_spec(
        tmp_path / "job_invalid",
        part_name="invalid_rig",
        canonical_mesh_path=mesh_path,
        scale_calibrated=True,
        scale_confirmed=False,
        rig_calibration={
            "valid": False,
            "status": "fail",
            "reprojection_rms_mm": 1.92,
        },
    )
    scale_inv = validate_spec(out_invalid["spec"])["scale"]
    assert "rms_mm" not in scale_inv
    assert "fail" not in scale_inv["source"]
    assert "1.92" not in scale_inv["source"]
    assert scale_inv["source"] == (
        "aruco_calibrated_scan (ArUco mat calibration only; not yet confirmed with physical calipers)"
    )


def test_extract_calibration_provenance_reads_report_and_global_rig(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cad_runners, "SCANS_DIR", tmp_path)
    sdir = tmp_path / "scan_01"
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True)

    (out_dir / "calibration_report.json").write_text(
        json.dumps(
            {
                "calibrated": True,
                "calibration_method": "pose_direct_aruco_sim3",
                "rms_error_mm": 0.3572,
                "preset": "xl_450",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "_rig_calibration.json").write_text(
        json.dumps(
            {
                "valid": True,
                "status": "amber",
                "reprojection_rms_mm": 0.5055,
                "rotation_rms_deg": 0.19,
                "rig_profile": "xl_450",
            }
        ),
        encoding="utf-8",
    )

    prov = cad_runners._extract_calibration_provenance(sdir, {"metrology": {"calibrated": True}})
    assert prov["calibrated"] is True
    assert prov["calibration_method"] == "pose_direct_aruco_sim3"
    assert prov["scale_from_mat"] is True
    assert prov["rms_mm"] == pytest.approx(0.3572)
    assert prov["preset"] == "xl_450"
    assert prov["rig_calibration"] == {
        "valid": True,
        "status": "amber",
        "reprojection_rms_mm": 0.5055,
        "rotation_rms_deg": 0.19,
        "rig_profile": "xl_450",
    }

    # Invalid global _rig_calibration.json must be ignored
    (tmp_path / "_rig_calibration.json").write_text(
        json.dumps({"valid": False, "status": "fail", "reprojection_rms_mm": 1.92}),
        encoding="utf-8",
    )
    prov_inv = cad_runners._extract_calibration_provenance(sdir, {"metrology": {"calibrated": True}})
    assert prov_inv["rig_calibration"] is None


def test_extract_calibration_provenance_refuses_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_root = tmp_path / "scans"
    outside = tmp_path / "outside"
    scans_root.mkdir()
    outside.mkdir()
    monkeypatch.setattr(cad_runners, "SCANS_DIR", scans_root)

    sdir = scans_root / "scan_sym"
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True)

    secret_report = outside / "report.json"
    secret_report.write_text(
        json.dumps({"calibrated": True, "calibration_method": "evil", "rms_error_mm": 0.01}),
        encoding="utf-8",
    )
    secret_rig = outside / "rig.json"
    secret_rig.write_text(
        json.dumps({"valid": True, "status": "green", "reprojection_rms_mm": 0.01}),
        encoding="utf-8",
    )
    (out_dir / "calibration_report.json").symlink_to(secret_report)
    (scans_root / "_rig_calibration.json").symlink_to(secret_rig)

    prov = cad_runners._extract_calibration_provenance(sdir, {"metrology": {"calibrated": False}})
    assert prov["calibrated"] is False
    assert prov["calibration_method"] is None
    assert prov["rms_mm"] is None
    assert prov["rig_calibration"] is None


def test_render_handoff_markdown_includes_calibration_provenance() -> None:
    analysis = {
        "inspection": {"extents_mm": {"x": 180.0, "y": 210.0, "z": 35.0}, "watertight": True, "scale_sanity": "ok"},
        "features": {"circular_features": [], "wall_thickness_mm": {"median_mm": 2.4, "p10_mm": 2.0}},
        "printability": {"printable": True, "overhang_gt45_pct": 0.0, "recommended_orientation": "+Z"},
    }
    md = prompts._render_handoff_markdown(
        scan_id="scan_01",
        part_name="Horn Cover",
        mesh_rel="scans/scan_01/output/calibrated_part_mm.stl",
        cad_adapter="solidcraft",
        material="PETG",
        real_measurement_mm="",
        notes="",
        analysis=analysis,
        scale_calibrated=True,
        scale_confirmed=False,
        scale_from_mat=True,
        calibration_method="pose_direct_aruco_sim3",
        calibration_rms_mm=0.3572,
        rig_calibration={"valid": True, "status": "amber", "reprojection_rms_mm": 0.5055},
    )
    assert "**Scale & Rig Calibration:**" in md
    assert "method=pose_direct_aruco_sim3" in md
    assert "scan_rms=±0.357 mm" in md
    assert "rig_calibration=amber (±0.505 mm reproj RMS)" in md
    assert "real_measurement_mm: (use calibrated ArUco scale: method=pose_direct_aruco_sim3" in md

    md_invalid = prompts._render_handoff_markdown(
        scan_id="scan_01",
        part_name="Horn Cover",
        mesh_rel="scans/scan_01/output/calibrated_part_mm.stl",
        cad_adapter="solidcraft",
        material="PETG",
        real_measurement_mm="",
        notes="",
        analysis=analysis,
        scale_calibrated=True,
        scale_confirmed=False,
        scale_from_mat=True,
        rig_calibration={"valid": False, "status": "fail", "reprojection_rms_mm": 1.92},
    )
    assert "**Scale & Rig Calibration:**" not in md_invalid
    assert "1.92" not in md_invalid
    assert "fail" not in md_invalid
