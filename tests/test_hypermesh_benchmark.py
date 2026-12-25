# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast (<5s) CPU unit tests for the Project HyperMesh Golden Benchmark Harness & Release Gates."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import manifold3d as m3d
import numpy as np
import pytest
import trimesh

from tools.hypermesh_benchmark import adapters as adapters_mod
from tools.hypermesh_benchmark.adapters import (
    ADAPTER_REGISTRY,
    HyperMeshMetalAdapter,
    RealityKitEngineAdapter,
    StageTimings,
    StaticMeshAdapter,
    TurboRealityKitAdapter,
    get_adapter,
    register_adapter,
    validate_detail_preset,
    validate_ordering,
    validate_timeout_s,
)
from tools.hypermesh_benchmark.blender_render import generate_rig_trajectory
from tools.hypermesh_benchmark.evaluator import compute_euler_genus, evaluate_candidate_mesh
from tools.hypermesh_benchmark.fixtures import (
    FIXTURE_BUILDERS,
    _box,
    _cyl_z,
    _manifold_to_trimesh,
    build_fixture,
    export_fixture,
)
from tools.hypermesh_benchmark.gates import (
    RACKMAC_REFERENCE_BASELINE,
    evaluate_release_gate,
    ram_budget_for_host_mb,
)
from tools.hypermesh_benchmark.run import main as cli_main


def test_all_three_ground_truth_fixtures_topology_extents_and_genus() -> None:
    expected = {
        "fixture_metrology_bracket": (2, [80.0, 50.0, 28.0]),
        "fixture_thin_wall_shell": (1, [90.0, 60.0, 32.0]),
        "fixture_hard_specular": (1, None),
    }
    assert set(FIXTURE_BUILDERS.keys()) == set(expected.keys())

    for name, (exp_genus, exp_extents) in expected.items():
        mesh, manifest = build_fixture(name)
        topo = compute_euler_genus(mesh)
        assert topo["watertight"] is True, name
        assert topo["winding_consistent"] is True, name
        assert topo["non_manifold_edges"] == 0, name
        assert topo["component_count"] == 1, name
        assert topo["euler_genus"] == exp_genus, (name, topo)
        assert manifest["expected_genus"] == exp_genus
        if exp_extents is not None:
            np.testing.assert_allclose(mesh.extents, exp_extents, atol=1e-3)
        else:
            assert mesh.extents[0] > 100.0 and mesh.extents[1] > 45.0 and mesh.extents[2] > 30.0


def test_exact_copy_scores_zero_error_and_passes_wave2_gate() -> None:
    ref_mesh, manifest = build_fixture("fixture_metrology_bracket")
    report = evaluate_candidate_mesh(ref_mesh.copy(), ref_mesh, manifest=manifest, samples=6000, seed=42)

    surf = report["surface"]
    assert surf["median_mm"] == 0.0
    assert surf["p95_mm"] == 0.0
    assert surf["p99_mm"] == 0.0
    assert surf["hausdorff_max_mm"] == 0.0
    assert surf["signed_mean_bias_mm"] == 0.0
    assert surf["fscore_015mm_pct"] == 100.0
    assert surf["scale_drift_pct"] == 0.0
    assert report["bbox"]["bbox_max_axis_err_mm"] == 0.0
    assert report["sharp_edges"]["sharp_edge_p95_mm"] == 0.0
    assert report["holes"]["holes_expected"] == 2
    assert report["holes"]["holes_detected"] == 2
    assert report["holes"]["max_hole_diameter_err_mm"] < 0.05
    assert report["topology"]["euler_genus"] == 2

    verdict = evaluate_release_gate(
        report,
        wave="wave2",
        post_capture_to_stl_s=3.8,
        offline_batch_s=18.5,
        streaming_mode=True,
        peak_rss_mb=3200.0,
        host_ram_gb=16.0,
    )
    assert verdict.passed is True, verdict.to_dict()
    assert verdict.hard_failures == []
    assert verdict.gate_failures == []


def test_inflated_mesh_plus_020mm_caught_by_signed_bias() -> None:
    ref = _manifold_to_trimesh(_box(-40.0, 40.0, -25.0, 25.0, 0.0, 28.0))
    # Exact +0.20 mm outward offset on all 6 faces
    inflated = _manifold_to_trimesh(_box(-40.2, 40.2, -25.2, 25.2, -0.2, 28.2))
    manifest = {"name": "offset_box", "expected_genus": 0, "sharp_edge_angle_deg": 60.0}

    report = evaluate_candidate_mesh(inflated, ref, manifest=manifest, samples=4000, seed=42, allow_icp=False)
    bias = report["surface"]["signed_mean_bias_mm"]
    assert 0.18 <= bias <= 0.22, f"Expected ~+0.20 mm signed bias, got {bias}"
    assert report["surface"]["signed_p95_mm"] >= 0.19

    w1 = evaluate_release_gate(report, wave="wave1", post_capture_to_stl_s=50.0)
    w2 = evaluate_release_gate(report, wave="wave2", post_capture_to_stl_s=3.5, streaming_mode=True)
    assert w1.passed is False and any("signed_mean_bias_mm" in m for m in w1.gate_failures)
    assert w2.passed is False and any("signed_mean_bias_mm" in m for m in w2.gate_failures)


def test_plugged_through_hole_caught_by_euler_genus_hard_blocker() -> None:
    ref_mesh, manifest = build_fixture("fixture_metrology_bracket")
    # Reconstruct bracket with the Ø8 mm hole plugged -> genus drops from 2 to 1
    base = _box(-40.0, 40.0, -25.0, 25.0, 0.0, 12.0)
    step = _box(-40.0, -10.0, -25.0, 25.0, 0.0, 28.0)
    boss = _cyl_z(18.0, 0.0, 11.5, 24.0, radius=8.0, segments=96)
    hole_12 = _cyl_z(-25.0, 8.0, -1.0, 30.0, radius=6.0, segments=96)
    pocket = _box(-32.0, -18.0, -20.0, -10.0, 22.0, 30.0)
    plugged = _manifold_to_trimesh(base + step + boss - hole_12 - pocket)

    report = evaluate_candidate_mesh(plugged, ref_mesh, manifest=manifest, samples=4000, seed=42, allow_icp=False)
    assert report["topology"]["euler_genus"] == 1
    assert report["holes"]["holes_detected"] == 1

    verdict = evaluate_release_gate(report, wave="wave1", post_capture_to_stl_s=40.0)
    assert verdict.passed is False
    assert any("Euler genus mismatch" in f for f in verdict.hard_failures)


def test_smoothed_edges_caught_by_sharp_edge_p95_metric() -> None:
    ref = _manifold_to_trimesh(_box(-40.0, 40.0, -25.0, 25.0, 0.0, 28.0))
    # Subdivide and apply heavy Taubin/Laplacian smoothing to round off the crisp 90-deg edges
    smoothed = ref.subdivide().subdivide()
    trimesh.smoothing.filter_laplacian(smoothed, lamb=0.5, iterations=12)
    manifest = {"name": "smooth_box", "expected_genus": 0, "sharp_edge_angle_deg": 60.0}

    report = evaluate_candidate_mesh(smoothed, ref, manifest=manifest, samples=4000, seed=42, allow_icp=False)
    sharp_p95 = report["sharp_edges"]["sharp_edge_p95_mm"]
    assert sharp_p95 is not None and sharp_p95 > 0.80, f"Expected rounded edges to spike sharp_edge_p95_mm, got {sharp_p95}"

    verdict = evaluate_release_gate(report, wave="wave1", post_capture_to_stl_s=40.0)
    assert verdict.passed is False
    assert any("Sharp-edge P95" in f for f in verdict.gate_failures)


def test_scale_drift_caught_as_hard_failure() -> None:
    ref_mesh, manifest = build_fixture("fixture_thin_wall_shell")
    scaled = ref_mesh.copy()
    scaled.apply_scale(1.025)  # +2.5% scale drift (> 1.0% hard ceiling)

    report = evaluate_candidate_mesh(scaled, ref_mesh, manifest=manifest, samples=4000, seed=42, allow_icp=True)
    assert report["surface"]["scale_drift_pct"] > 1.5, report["surface"]

    verdict = evaluate_release_gate(report, wave="wave1", post_capture_to_stl_s=40.0)
    assert verdict.passed is False
    assert any("Scale drift" in f for f in verdict.hard_failures)


def test_wave1_wave2_speed_ram_and_regression_gates() -> None:
    assert RACKMAC_REFERENCE_BASELINE["post_capture_to_stl_s"] == pytest.approx(206.3)
    assert ram_budget_for_host_mb(16.0) == (4608.0, 5632.0)
    assert ram_budget_for_host_mb(24.0) == (6656.0, 8192.0)

    clean_eval = {
        "expected_genus": 2,
        "surface": {
            "median_mm": 0.08,
            "p95_mm": 0.22,
            "signed_mean_bias_mm": 0.01,
            "scale_drift_pct": 0.05,
        },
        "bbox": {"bbox_max_axis_err_mm": 0.10},
        "holes": {"holes_expected": 2, "holes_detected": 2, "max_hole_diameter_err_mm": 0.08},
        "sharp_edges": {"sharp_edge_p95_mm": 0.15},
        "topology": {
            "watertight": True,
            "winding_consistent": True,
            "non_manifold_edges": 0,
            "component_count": 1,
            "euler_genus": 2,
        },
    }

    # Wave 1 speedup gate (>= 3x vs 206.3 s -> <= 68.7 s)
    assert evaluate_release_gate(clean_eval, wave="wave1", post_capture_to_stl_s=60.0).passed is True
    v_w1_slow = evaluate_release_gate(clean_eval, wave="wave1", post_capture_to_stl_s=80.0)
    assert v_w1_slow.passed is False and any("Post-capture speedup" in m for m in v_w1_slow.gate_failures)

    # Wave 2 speedup gates: >= 20x post-capture (<= 10.3 s) OR <= 4.5 s streaming, AND >= 10x offline (<= 20.6 s)
    assert (
        evaluate_release_gate(
            clean_eval, wave="wave2", post_capture_to_stl_s=10.0, offline_batch_s=19.0
        ).passed
        is True
    )
    assert (
        evaluate_release_gate(
            clean_eval, wave="wave2", post_capture_to_stl_s=4.2, offline_batch_s=20.0, streaming_mode=True
        ).passed
        is True
    )
    v_w2_offline_slow = evaluate_release_gate(
        clean_eval, wave="wave2", post_capture_to_stl_s=4.0, offline_batch_s=25.0, streaming_mode=True
    )
    assert v_w2_offline_slow.passed is False and any("Offline batch speedup" in m for m in v_w2_offline_slow.gate_failures)

    # Dual host RAM budgets:
    #   <= 16 GB host: target 4608 MiB (4.5 GB), hard ceiling 5632 MiB (5.5 GB)
    #   >= 24 GB host: target 6656 MiB (6.5 GB), hard ceiling 8192 MiB (8.0 GB)
    v_ram_16_warn = evaluate_release_gate(
        clean_eval,
        wave="wave2",
        post_capture_to_stl_s=4.0,
        streaming_mode=True,
        peak_rss_mb=5000.0,
        host_ram_gb=16.0,
        thermal_state="nominal",
    )
    assert v_ram_16_warn.passed is True and len(v_ram_16_warn.warnings) == 1
    assert v_ram_16_warn.metrics_summary["thermal_state"] == "nominal"
    assert "cpu_load_headroom_pct" in v_ram_16_warn.metrics_summary
    v_ram_16_fail = evaluate_release_gate(
        clean_eval,
        wave="wave2",
        post_capture_to_stl_s=4.0,
        streaming_mode=True,
        peak_rss_mb=5800.0,
        host_ram_gb=16.0,
        thermal_state="nominal",
    )
    assert v_ram_16_fail.passed is False and any("hard host RAM ceiling" in m for m in v_ram_16_fail.hard_failures)
    v_ram_24_warn = evaluate_release_gate(
        clean_eval,
        wave="wave2",
        post_capture_to_stl_s=4.0,
        streaming_mode=True,
        peak_rss_mb=7000.0,
        host_ram_gb=24.0,
        thermal_state="serious",
    )
    assert v_ram_24_warn.passed is True and len(v_ram_24_warn.warnings) == 2
    assert any("thermal state" in w.lower() for w in v_ram_24_warn.warnings)
    v_ram_24_fail = evaluate_release_gate(
        clean_eval,
        wave="wave2",
        post_capture_to_stl_s=4.0,
        streaming_mode=True,
        peak_rss_mb=8500.0,
        host_ram_gb=24.0,
        thermal_state="nominal",
    )
    assert v_ram_24_fail.passed is False and any("hard host RAM ceiling" in m for m in v_ram_24_fail.hard_failures)

    # >10% regression vs prior tagged baseline fails hard
    v_reg_speed = evaluate_release_gate(
        clean_eval,
        wave="wave2",
        post_capture_to_stl_s=4.4,
        streaming_mode=True,
        prior_report={"post_capture_to_stl_s": 3.5, "surface": {"median_mm": 0.08}},
    )
    assert v_reg_speed.passed is False and any("Speed regression" in m for m in v_reg_speed.hard_failures)

    v_reg_acc = evaluate_release_gate(
        clean_eval,
        wave="wave2",
        post_capture_to_stl_s=4.0,
        streaming_mode=True,
        prior_report={"post_capture_to_stl_s": 4.0, "surface": {"median_mm": 0.05}},
    )
    assert v_reg_acc.passed is False and any("Median accuracy regression" in m for m in v_reg_acc.hard_failures)

    # Non-watertight mesh always hard-fails
    bad_topo = {**clean_eval, "topology": {**clean_eval["topology"], "watertight": False}}
    v_wt = evaluate_release_gate(bad_topo, wave="wave1", post_capture_to_stl_s=30.0)
    assert v_wt.passed is False and any("not watertight" in m for m in v_wt.hard_failures)


def test_trajectory_adapter_registry_and_cli_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    traj = generate_rig_trajectory(rings=4, views_per_ring=24, pose_noise_deg=0.2, seed=42)
    assert len(traj["frames"]) == 96
    assert len(traj["intrinsics"]["K"]) == 3
    r0 = np.asarray(traj["frames"][0]["R_cw"], dtype=np.float64)
    np.testing.assert_allclose(r0.T @ r0, np.eye(3), atol=1e-5)
    assert np.linalg.det(r0) == pytest.approx(1.0, abs=1e-5)

    stl_p, man_p, _ = export_fixture("fixture_metrology_bracket", tmp_path / "gt")
    adapter = StaticMeshAdapter(
        stl_p,
        timings=StageTimings(capture_s=24.0, stage_s=0.3, recon_s=3.0, post_s=0.5, offline_batch_s=15.0),
        peak_rss_mb=2200.0,
        streaming_mode=True,
        engine_label="mock_hypermesh",
    )
    monkeypatch.setitem(ADAPTER_REGISTRY, "mock_hypermesh", adapter)
    register_adapter("mock_hypermesh", adapter)
    res = get_adapter("mock_hypermesh").run(tmp_path, tmp_path / "out", fixture_name="fixture_metrology_bracket")
    assert res.stage_timings_s.post_capture_to_stl_s == pytest.approx(3.8)
    assert res.stage_timings_s.total_scan_to_stl_s == pytest.approx(27.8)

    out_json = tmp_path / "eval_report.json"
    rc = cli_main(
        [
            "evaluate",
            "--candidate",
            str(stl_p),
            "--reference",
            str(stl_p),
            "--manifest",
            str(man_p),
            "--samples",
            "3000",
            "--wave",
            "wave2",
            "--post-capture-s",
            "3.8",
            "--offline-batch-s",
            "15.0",
            "--peak-rss-mb",
            "2200",
            "--host-ram-gb",
            "16",
            "--streaming",
            "--gate",
            "--out-json",
            str(out_json),
        ]
    )
    assert rc == 0
    saved = json.loads(out_json.read_text(encoding="utf-8"))
    assert saved["gate"]["passed"] is True
    assert saved["evaluation"]["topology"]["euler_genus"] == 2
    assert isinstance(m3d.Manifold.cube([1.0, 1.0, 1.0]), m3d.Manifold)


def test_rig_poses_v1_schema_and_strictly_relative_paths() -> None:
    traj = generate_rig_trajectory(
        rings=3,
        views_per_ring=12,
        bounds_mm={"min": [-45.0, -30.0, 0.0], "max": [45.0, 30.0, 33.0]},
        voxel_size_mm=0.25,
        emit_masks=True,
        emit_depth=True,
        seed=42,
    )
    assert traj["schema_version"] == 1
    assert traj["units"] == "mm"
    assert traj["world_frame"] == "z_up"
    assert traj["voxel_size_mm"] == pytest.approx(0.25)
    assert traj["bounds_mm"] == {"min": [-45.0, -30.0, 0.0], "max": [45.0, 30.0, 33.0]}
    assert len(traj["frames"]) == 36
    assert len(traj["views"]) == 36
    assert traj["views"] == traj["frames"]

    for fr in traj["views"]:
        assert fr["id"] == fr["frame_index"]
        assert fr["width"] == 1280 and fr["height"] == 960
        assert fr["depth_bin_path"] == fr["depth_path"]
        assert fr["depth_width"] == 1280 and fr["depth_height"] == 960
        assert fr["led_dir_cam"] is None
        for key in ("image_path", "mask_path", "depth_path", "depth_bin_path"):
            rel = fr[key]
            assert isinstance(rel, str) and rel
            assert not rel.startswith("/") and ".." not in rel and "\\" not in rel
        assert fr["image_path"].startswith("frames/")
        assert fr["mask_path"].startswith("masks/")
        assert fr["depth_path"].endswith("_depth.bin")
        assert len(fr["K"]) == 3 and len(fr["K"][0]) == 3
        r_mat = np.asarray(fr["R_world_to_cam"], dtype=np.float64)
        assert r_mat.shape == (3, 3)
        np.testing.assert_allclose(r_mat.T @ r_mat, np.eye(3), atol=1e-5)
        assert np.linalg.det(r_mat) == pytest.approx(1.0, abs=1e-5)
        assert len(fr["t_world_to_cam_mm"]) == 3

    traj_no_depth = generate_rig_trajectory(rings=1, views_per_ring=4, emit_depth=False, seed=42)
    v0 = traj_no_depth["views"][0]
    assert v0["depth_path"] is None and v0["depth_bin_path"] is None
    assert v0["depth_width"] is None and v0["depth_height"] is None
    assert v0["led_dir_cam"] is None


def test_wave2_adapters_and_security_allowlist_and_timeout_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "realitykit_turbo" in ADAPTER_REGISTRY
    assert "hypermesh_metal" in ADAPTER_REGISTRY
    assert isinstance(get_adapter("realitykit_turbo"), TurboRealityKitAdapter)
    assert isinstance(get_adapter("hypermesh_metal"), HyperMeshMetalAdapter)

    # Allowlist & leading '-' rejection guards
    for bad_detail in ("--evil", "-full", "ultra", "", "full;rm"):
        with pytest.raises(ValueError):
            validate_detail_preset(bad_detail)
    for bad_ord in ("--unordered", "-seq", "random", ""):
        with pytest.raises(ValueError):
            validate_ordering(bad_ord)
    for bad_t in (0, -10.0, 99999.0):
        with pytest.raises(ValueError):
            validate_timeout_s(bad_t)

    fake_bin = tmp_path / "orbitscan-engine"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    session_dir = tmp_path / "session"
    (session_dir / "frames").mkdir(parents=True)
    poses_json = session_dir / "rig_poses.json"
    poses_json.write_text(json.dumps({"schema_version": 1, "frames": []}), encoding="utf-8")

    # 1. TurboRealityKitAdapter command construction (safe default: cad_fast=False, opt-in cad_fast=True)
    turbo = TurboRealityKitAdapter(engine_bin=fake_bin)
    cmd_turbo, meta_turbo = turbo.build_command(session_dir / "frames", tmp_path / "out_turbo" / "recon_raw")
    assert "--cad-fast" not in cmd_turbo
    assert "--max-polys" not in cmd_turbo
    assert "--export-poses" in cmd_turbo
    assert cmd_turbo[cmd_turbo.index("--max-image-dim") + 1] == "2048"
    assert cmd_turbo[cmd_turbo.index("--masking") + 1] == "true"
    assert "--precomputed-masks-dir" not in cmd_turbo
    assert meta_turbo["cad_fast"] is False
    assert meta_turbo["max_polys"] is None
    assert meta_turbo["masking"] is True
    assert meta_turbo["precomputed_masks_dir"] is None

    cmd_turbo_cf, meta_turbo_cf = turbo.build_command(
        session_dir / "frames",
        tmp_path / "out_turbo_cf" / "recon_raw",
        options={"cad_fast": True, "max_polys": 350_000, "masking": False},
    )
    assert "--cad-fast" in cmd_turbo_cf
    assert "--export-poses" in cmd_turbo_cf
    assert cmd_turbo_cf[cmd_turbo_cf.index("--max-polys") + 1] == "350000"
    assert cmd_turbo_cf[cmd_turbo_cf.index("--max-image-dim") + 1] == "2048"
    assert cmd_turbo_cf[cmd_turbo_cf.index("--masking") + 1] == "false"
    assert meta_turbo_cf["cad_fast"] is True
    assert meta_turbo_cf["max_polys"] == 350_000
    assert meta_turbo_cf["masking"] is False

    # Forwarding `--masking true` + `--precomputed-masks-dir` when `<dataset>/masks/` has non-symlink PNGs
    masks_dir = session_dir / "masks"
    masks_dir.mkdir(parents=True)
    (masks_dir / "shot_000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    rk = RealityKitEngineAdapter(engine_bin=fake_bin)
    cmd_rk, meta_rk = rk.build_command(session_dir / "frames", tmp_path / "raw_rk")
    assert cmd_rk[cmd_rk.index("--masking") + 1] == "true"
    assert cmd_rk[cmd_rk.index("--precomputed-masks-dir") + 1] == str(masks_dir)
    assert meta_rk["masking"] is True
    assert meta_rk["precomputed_masks_dir"] == str(masks_dir)

    cmd_turbo_m, meta_turbo_m = turbo.build_command(session_dir / "frames", tmp_path / "raw_turbo_m")
    assert cmd_turbo_m[cmd_turbo_m.index("--precomputed-masks-dir") + 1] == str(masks_dir)
    assert meta_turbo_m["precomputed_masks_dir"] == str(masks_dir)

    # Opt-out disables precomputed mask forwarding
    cmd_rk_nomask, meta_rk_nomask = rk.build_command(
        session_dir / "frames",
        tmp_path / "raw_rk_nm",
        options={"use_precomputed_masks": False, "masking": False},
    )
    assert cmd_rk_nomask[cmd_rk_nomask.index("--masking") + 1] == "false"
    assert "--precomputed-masks-dir" not in cmd_rk_nomask
    assert meta_rk_nomask["precomputed_masks_dir"] is None

    # Reject symlinked `masks/` directory
    sym_session = tmp_path / "sym_session"
    (sym_session / "frames").mkdir(parents=True)
    (sym_session / "masks").symlink_to(masks_dir)
    with pytest.raises(ValueError, match="Symlinked masks directory"):
        rk.build_command(sym_session / "frames", tmp_path / "raw_sym")
    with pytest.raises(ValueError, match="Symlinked masks directory"):
        turbo.build_command(sym_session / "frames", tmp_path / "raw_sym_t")

    # Symlink-only PNG inside real masks/ is not forwarded
    sym_png_session = tmp_path / "sym_png_session"
    (sym_png_session / "frames").mkdir(parents=True)
    (sym_png_session / "masks").mkdir(parents=True)
    (sym_png_session / "masks" / "shot_000.png").symlink_to(masks_dir / "shot_000.png")
    cmd_sym_png, meta_sym_png = rk.build_command(sym_png_session / "frames", tmp_path / "raw_sym_png")
    assert "--precomputed-masks-dir" not in cmd_sym_png
    assert meta_sym_png["precomputed_masks_dir"] is None

    # Reject leading '-' detail/ordering in adapter command builder
    with pytest.raises(ValueError):
        rk.build_command(session_dir / "frames", tmp_path / "raw", options={"detail": "--cad-fast"})
    with pytest.raises(ValueError):
        rk.build_command(session_dir / "frames", tmp_path / "raw", options={"ordering": "-sequential"})

    # 2. HyperMeshMetalAdapter command construction + explicit subprocess timeout verification
    hm = HyperMeshMetalAdapter(engine_bin=fake_bin)
    cmd_hm, meta_hm = hm.build_command(session_dir, tmp_path / "out_hm" / "hypermesh_out")
    assert cmd_hm[cmd_hm.index("--engine") + 1] == "hypermesh"
    assert "--poses-json" in cmd_hm
    assert cmd_hm[cmd_hm.index("--voxel-size-mm") + 1] == "0.2500"
    assert meta_hm["voxel_size_mm"] == pytest.approx(0.25)

    with pytest.raises(ValueError):
        hm.build_command(session_dir, tmp_path / "raw", options={"voxel_size_mm": 0.01})
    with pytest.raises(ValueError):
        hm.build_command(session_dir, tmp_path / "raw", options={"poses_json": "-evil.json"})

    captured_timeouts: list[float] = []

    def _fake_subproc_run(argv, **kwargs):
        if "--output-dir" not in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="0\n", stderr="")
        captured_timeouts.append(float(kwargs["timeout"]))
        out_dir = Path(argv[argv.index("--output-dir") + 1])
        obj_dir = out_dir / "obj"
        obj_dir.mkdir(parents=True, exist_ok=True)
        stl_out = obj_dir / "hypermesh_mm.stl"
        trimesh.creation.box((20.0, 20.0, 20.0)).export(str(stl_out))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr(adapters_mod.subprocess, "run", _fake_subproc_run)
    res = hm.run(session_dir, tmp_path / "hm_run", fixture_name="fixture_metrology_bracket", options={"timeout_s": 42.5})
    assert captured_timeouts == [42.5]
    assert res.engine == "hypermesh_metal"
    assert res.stl_path.is_file()
    assert res.stl_path.parent.name == "obj" and res.stl_path.name == "hypermesh_mm.stl"

    # Symlinked obj/hypermesh_mm.stl must be skipped in favor of real fallback STL
    outside_stl = tmp_path / "outside.stl"
    trimesh.creation.box((10.0, 10.0, 10.0)).export(str(outside_stl))

    def _fake_subproc_symlink(argv, **kwargs):
        if "--output-dir" not in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="0\n", stderr="")
        out_dir = Path(argv[argv.index("--output-dir") + 1])
        obj_dir = out_dir / "obj"
        obj_dir.mkdir(parents=True, exist_ok=True)
        (obj_dir / "hypermesh_mm.stl").symlink_to(outside_stl)
        (out_dir / "aaa_symlink.stl").symlink_to(outside_stl)
        real_fallback = out_dir / "nested" / "real_part.stl"
        real_fallback.parent.mkdir(parents=True, exist_ok=True)
        trimesh.creation.box((15.0, 15.0, 15.0)).export(str(real_fallback))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr(adapters_mod.subprocess, "run", _fake_subproc_symlink)
    res_sym = hm.run(session_dir, tmp_path / "hm_run_sym", fixture_name="fixture_metrology_bracket")
    assert res_sym.stl_path.name == "real_part.stl"
    assert not res_sym.stl_path.is_symlink()


def test_exact_closest_to_mesh_chunking_matches_unchunked_and_recovers_memory_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scipy.spatial import cKDTree

    from tools.hypermesh_benchmark import evaluator as eval_mod

    mesh = trimesh.creation.box((30.0, 20.0, 10.0))
    rng = np.random.default_rng(7)
    query_pts = rng.uniform(-25.0, 25.0, size=(6_200, 3)).astype(np.float64)
    dummy_pts = np.asarray(mesh.vertices, dtype=np.float64)
    dummy_fidx = np.zeros(len(dummy_pts), dtype=np.int64)
    dummy_tree = cKDTree(dummy_pts)

    cp_ref, d_ref, fi_ref = trimesh.proximity.closest_point(mesh, query_pts)

    seen_batch_sizes: list[int] = []
    real_closest = trimesh.proximity.closest_point

    def _spy_closest(m, pts):
        seen_batch_sizes.append(len(pts))
        return real_closest(m, pts)

    monkeypatch.setattr(trimesh.proximity, "closest_point", _spy_closest)
    cp_c, d_c, fi_c = eval_mod._exact_closest_to_mesh(query_pts, mesh, dummy_pts, dummy_fidx, dummy_tree)
    assert seen_batch_sizes == [5_000, 1_200]
    np.testing.assert_allclose(cp_c, cp_ref, atol=1e-12)
    np.testing.assert_allclose(d_c, d_ref, atol=1e-12)
    np.testing.assert_array_equal(fi_c, fi_ref)

    # Parameterized batch size
    seen_batch_sizes.clear()
    cp_p, d_p, fi_p = eval_mod._exact_closest_to_mesh(
        query_pts[:1_800], mesh, dummy_pts, dummy_fidx, dummy_tree, batch_size=750
    )
    assert seen_batch_sizes == [750, 750, 300]
    np.testing.assert_allclose(d_p, d_ref[:1_800], atol=1e-12)
    np.testing.assert_allclose(cp_p, cp_ref[:1_800], atol=1e-12)
    np.testing.assert_array_equal(fi_p, fi_ref[:1_800])

    # Adaptive MemoryError halving recovery
    def _oom_above_600(m, pts):
        if len(pts) > 600:
            raise MemoryError("simulated trimesh _MEMORY_LIMIT")
        return real_closest(m, pts)

    monkeypatch.setattr(trimesh.proximity, "closest_point", _oom_above_600)
    cp_m, d_m, fi_m = eval_mod._exact_closest_to_mesh(
        query_pts[:1_100], mesh, dummy_pts, dummy_fidx, dummy_tree, batch_size=1_100
    )
    np.testing.assert_allclose(cp_m, cp_ref[:1_100], atol=1e-12)
    np.testing.assert_allclose(d_m, d_ref[:1_100], atol=1e-12)
    np.testing.assert_array_equal(fi_m, fi_ref[:1_100])

    # Empty query array returns cleanly shaped empty outputs
    cp_e, d_e, fi_e = eval_mod._exact_closest_to_mesh(
        np.empty((0, 3), dtype=np.float64), mesh, dummy_pts, dummy_fidx, dummy_tree
    )
    assert cp_e.shape == (0, 3) and d_e.shape == (0,) and fi_e.shape == (0,)


def test_bounds_from_stl_clamps_turntable_floor_at_z_zero(tmp_path: Path) -> None:
    """Synthetic turntable _bounds_from_stl must never emit a negative underground Z slab."""
    from tools.hypermesh_benchmark.blender_render import _bounds_from_stl

    # Part resting on Z = 0.0..28.0 mm
    bracket, _ = build_fixture("fixture_metrology_bracket")
    stl_path = tmp_path / "bracket.stl"
    bracket.export(str(stl_path))

    b = _bounds_from_stl(stl_path, margin_mm=5.0)
    assert b["min"][2] == 0.0
    assert b["max"][2] == pytest.approx(33.0, abs=1e-3)
    assert b["min"][0] == pytest.approx(-45.0, abs=1e-3)
    assert b["max"][0] == pytest.approx(45.0, abs=1e-3)

    # Part lifted to Z = 3.0..13.0 mm keeps lo[2] >= 3.0 (never negative)
    lifted = trimesh.creation.box((20.0, 20.0, 10.0))
    lifted.apply_translation([0.0, 0.0, 8.0])
    lifted_stl = tmp_path / "lifted.stl"
    lifted.export(str(lifted_stl))
    b_lifted = _bounds_from_stl(lifted_stl, margin_mm=5.0)
    assert b_lifted["min"][2] == pytest.approx(3.0, abs=1e-3)


def test_wave2b_hypermesh_vision_mask_rings_validation_and_rackmac_profile_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tools.hypermesh_benchmark import gates as gates_mod
    from tools.hypermesh_benchmark import run as run_mod
    from tools.hypermesh_benchmark.adapters import DEFAULT_4RING_ELEVATIONS_DEG, validate_rings

    fake_bin = tmp_path / "orbitscan-engine"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    session_dir = tmp_path / "session"
    (session_dir / "frames").mkdir(parents=True)
    (session_dir / "rig_poses.json").write_text(json.dumps({"schema_version": 1, "views": []}), encoding="utf-8")

    hm = HyperMeshMetalAdapter(engine_bin=fake_bin)

    # 1. `--vision-mask` opt-in forwarding on HyperMeshMetalAdapter
    cmd_default, meta_default = hm.build_command(session_dir, tmp_path / "out_def")
    assert "--vision-mask" not in cmd_default
    assert meta_default["vision_mask"] is None

    cmd_vm_on, meta_vm_on = hm.build_command(
        session_dir,
        tmp_path / "out_vm_on",
        options={"vision_mask": True, "rings": 4},
    )
    assert cmd_vm_on[cmd_vm_on.index("--vision-mask") + 1] == "true"
    assert meta_vm_on["vision_mask"] is True
    assert meta_vm_on["rings"] == 4
    assert meta_vm_on["elevations_deg"] == list(DEFAULT_4RING_ELEVATIONS_DEG)
    assert meta_vm_on["elevations_deg"] == [18.0, 38.0, 62.0, 82.0]

    cmd_vm_off, meta_vm_off = hm.build_command(
        session_dir,
        tmp_path / "out_vm_off",
        options={"vision_mask": False, "rings": 3},
    )
    assert cmd_vm_off[cmd_vm_off.index("--vision-mask") + 1] == "false"
    assert meta_vm_off["vision_mask"] is False
    assert meta_vm_off["rings"] == 3
    assert "elevations_deg" not in meta_vm_off

    # 2. Strict `--rings` validation (`1..6` only; 0, 7, -1, bool rejected)
    for good_r in (1, 3, 4, 6):
        assert validate_rings(good_r) == good_r
    for bad_r in (0, 7, -1, True, False, "4"):
        with pytest.raises(ValueError):
            validate_rings(bad_r)
    for bad_r in (0, 7):
        with pytest.raises(ValueError):
            hm.build_command(session_dir, tmp_path / "out_bad_r", options={"rings": bad_r})

    # CLI rejects --rings 0 and --rings 7 on both render-synthetic and run-engine
    for bad_cli_r in ("0", "7"):
        with pytest.raises(SystemExit) as exc_ren:
            cli_main(
                [
                    "render-synthetic",
                    "--fixture",
                    "fixture_metrology_bracket",
                    "--out-dir",
                    str(tmp_path / "ren_bad"),
                    "--rings",
                    bad_cli_r,
                ]
            )
        assert exc_ren.value.code != 0
        with pytest.raises(SystemExit) as exc_run:
            cli_main(
                [
                    "run-engine",
                    "--engine",
                    "hypermesh_metal",
                    "--fixture",
                    "fixture_metrology_bracket",
                    "--session-dir",
                    str(session_dir),
                    "--out-dir",
                    str(tmp_path / "run_bad"),
                    "--rings",
                    bad_cli_r,
                ]
            )
        assert exc_run.value.code != 0

    # 3. Profile resolution fallback constants (`4608`/`5632 MB` & `206.3 s`) + lazy gates hook
    p_rack = run_mod.resolve_benchmark_profile("rackmac_m1_pro_16gb")
    assert p_rack is not None
    assert p_rack["host_ram_gb"] == pytest.approx(16.0)
    assert p_rack["ram_target_mb"] == pytest.approx(4608.0)
    assert p_rack["ram_hard_ceiling_mb"] == pytest.approx(5632.0)
    assert p_rack["baseline_post_capture_s"] == pytest.approx(206.3)

    p_m4 = run_mod.resolve_benchmark_profile("m4_pro_24gb")
    assert p_m4 is not None
    assert p_m4["host_ram_gb"] == pytest.approx(24.0)
    assert p_m4["ram_hard_ceiling_mb"] == pytest.approx(8192.0)

    # Lazy resolve_gate_profile integration when present on gates module
    monkeypatch.setattr(
        gates_mod,
        "resolve_gate_profile",
        lambda name: {
            "label": "Custom RackMac Gate Profile",
            "host_ram_gb": 16.0,
            "ram_target_mb": 4608.0,
            "ram_hard_ceiling_mb": 5632.0,
            "baseline_post_capture_s": 206.3,
        },
        raising=False,
    )
    p_lazy = run_mod.resolve_benchmark_profile("rackmac_m1_pro_16gb")
    assert p_lazy is not None and p_lazy["label"] == "Custom RackMac Gate Profile"

    # 4. CLI evaluate with `--profile rackmac_m1_pro_16gb` enforces <= 5.5 GB hard ceiling & prints summary
    stl_p, man_p, _ = export_fixture("fixture_metrology_bracket", tmp_path / "gt_prof")
    out_ok = tmp_path / "eval_rack_ok.json"
    rc_ok = cli_main(
        [
            "evaluate",
            "--candidate",
            str(stl_p),
            "--reference",
            str(stl_p),
            "--manifest",
            str(man_p),
            "--samples",
            "2000",
            "--wave",
            "wave2",
            "--profile",
            "rackmac_m1_pro_16gb",
            "--post-capture-s",
            "1.2",
            "--offline-batch-s",
            "1.2",
            "--peak-rss-mb",
            "4200",
            "--streaming",
            "--gate",
            "--out-json",
            str(out_ok),
        ]
    )
    assert rc_ok == 0
    captured_ok = capsys.readouterr()
    assert "rackmac_m1_pro_16gb" in captured_ok.err
    assert "<= 5.5 GB hard" in captured_ok.err
    saved_ok = json.loads(out_ok.read_text(encoding="utf-8"))
    assert saved_ok["gate"]["passed"] is True
    assert saved_ok["profile"]["ram_hard_ceiling_mb"] == pytest.approx(5632.0)

    # Exceeding 5.5 GB (5800 MB) fails RackMac profile gate, passes M4 Pro 24 GB profile gate
    rc_fail_rack = cli_main(
        [
            "evaluate",
            "--candidate",
            str(stl_p),
            "--reference",
            str(stl_p),
            "--manifest",
            str(man_p),
            "--samples",
            "2000",
            "--wave",
            "wave2",
            "--profile",
            "rackmac_m1_pro_16gb",
            "--post-capture-s",
            "1.2",
            "--offline-batch-s",
            "1.2",
            "--peak-rss-mb",
            "5800",
            "--streaming",
            "--gate",
        ]
    )
    assert rc_fail_rack == 1
    captured_fail = capsys.readouterr()
    assert "EXCEEDS" in captured_fail.err and "<= 5.5 GB hard" in captured_fail.err

    # 5. CLI run-engine forwards `--rings 4` and `--vision-mask` into adapter options and uses profile
    seen_opts: dict = {}

    class _SpyAdapter(StaticMeshAdapter):
        def run(self, session_dir, out_dir, *, fixture_name="custom", options=None):
            seen_opts.update(dict(options or {}))
            return super().run(session_dir, out_dir, fixture_name=fixture_name, options=options)

    spy_adapter = _SpyAdapter(
        stl_p,
        timings=StageTimings(stage_s=0.0, recon_s=1.5, post_s=0.0, offline_batch_s=1.5),
        peak_rss_mb=320.0,
        streaming_mode=True,
        engine_label="spy_hypermesh",
    )
    monkeypatch.setitem(ADAPTER_REGISTRY, "spy_hypermesh", spy_adapter)
    rc_run = cli_main(
        [
            "run-engine",
            "--engine",
            "spy_hypermesh",
            "--fixture",
            "fixture_metrology_bracket",
            "--session-dir",
            str(session_dir),
            "--out-dir",
            str(tmp_path / "run_spy_out"),
            "--rings",
            "4",
            "--vision-mask",
            "--profile",
            "rackmac_m1_pro_16gb",
            "--wave",
            "wave2",
            "--gate",
        ]
    )
    assert rc_run == 0
    assert seen_opts == {"rings": 4, "vision_mask": True}
    captured_run = capsys.readouterr()
    assert "rackmac_m1_pro_16gb" in captured_run.err and "<= 5.5 GB hard" in captured_run.err


def test_real_scan_qa_retention_and_cad_shape_gate(tmp_path: Path) -> None:
    """Real-scan QA gate verifies frame retention, scale-normalized CAD fidelity, and symlink rejection."""
    from tools.hypermesh_benchmark.real_scan_qa import (
        audit_real_scan_session_retention,
        evaluate_mesh_against_cad_ground_truth,
    )

    # 1. Retention audit passes on smooth-yellow session (100 legacy rescued) and fails on real blur collapse
    good_frames = [
        {
            "id": f"p_{i}",
            "analysis": {
                "verdict": "pass",
                "pose": {"detected_markers": 0},
                "quality": {"sharpness_global": 45.0, "sharpness_center": 60.0, "mean_luma": 135.0},
            },
        }
        for i in range(91)
    ] + [
        {
            "id": f"s_{i}",
            "analysis": {
                "verdict": "reject",
                "pose": {"detected_markers": 0},
                "quality": {"sharpness_global": 24.0, "sharpness_center": 36.0, "mean_luma": 135.0},
            },
        }
        for i in range(100)
    ] + [
        {
            "id": "blur_0",
            "analysis": {
                "verdict": "reject",
                "pose": {"detected_markers": 0},
                "quality": {"sharpness_global": 7.0, "sharpness_center": 9.0, "mean_luma": 135.0},
            },
        }
    ]
    good_json = tmp_path / "good_session.json"
    good_json.write_text(json.dumps({"frames": good_frames}), encoding="utf-8")
    ret_good = audit_real_scan_session_retention(good_json, min_retention_frac=0.85)
    assert ret_good["passed"] is True
    assert ret_good["kept_frames"] == 191
    assert ret_good["rescued_smooth_frames"] == 100

    bad_frames = good_frames[:91] + [
        {
            "id": f"b_{i}",
            "analysis": {
                "verdict": "reject",
                "pose": {"detected_markers": 0},
                "quality": {"sharpness_global": 6.0, "sharpness_center": 8.0, "mean_luma": 135.0},
            },
        }
        for i in range(101)
    ]
    bad_json = tmp_path / "bad_session.json"
    bad_json.write_text(json.dumps({"frames": bad_frames}), encoding="utf-8")
    ret_bad = audit_real_scan_session_retention(bad_json, min_retention_frac=0.85)
    assert ret_bad["passed"] is False
    assert ret_bad["kept_frames"] == 91

    # 2. Scale-normalized CAD shape gate PASSES on scaled+rotated watertight bracket, FAILS on flat blob
    gt_mesh, _ = build_fixture("fixture_metrology_bracket")
    gt_stl = tmp_path / "gt.stl"
    gt_mesh.export(str(gt_stl))

    scaled_rot = gt_mesh.copy()
    rot = trimesh.transformations.rotation_matrix(np.deg2rad(37.0), [0.2, 0.5, 0.8])
    scaled_rot.apply_transform(rot)
    scaled_rot.apply_scale(3.4)
    scaled_rot.apply_translation([120.0, -45.0, 250.0])
    recon_ok_stl = tmp_path / "recon_ok.stl"
    scaled_rot.export(str(recon_ok_stl))

    cad_ok = evaluate_mesh_against_cad_ground_truth(
        recon_ok_stl,
        gt_stl,
        calibrated=False,
        sample_count=4_000,
    )
    assert cad_ok["passed"] is True, cad_ok
    assert cad_ok["normalized_median_mm"] < 0.5

    flat_blob = trimesh.creation.box((500.0, 480.0, 35.0))
    recon_bad_stl = tmp_path / "recon_bad.stl"
    flat_blob.export(str(recon_bad_stl))
    cad_bad = evaluate_mesh_against_cad_ground_truth(
        recon_bad_stl,
        gt_stl,
        calibrated=False,
        sample_count=4_000,
    )
    assert cad_bad["passed"] is False
    assert len(cad_bad["failures"]) >= 2

    # 3. Symlink inputs are strictly rejected
    sym_stl = tmp_path / "sym_recon.stl"
    sym_stl.symlink_to(recon_ok_stl)
    with pytest.raises(ValueError, match="symlink"):
        evaluate_mesh_against_cad_ground_truth(sym_stl, gt_stl, sample_count=500)

    sym_json = tmp_path / "sym_session.json"
    sym_json.symlink_to(good_json)
    with pytest.raises(ValueError, match="symlink"):
        audit_real_scan_session_retention(sym_json)

    # 4. CLI validate-real-scan returns exit 0 on pass and exit 1 on fail with --gate
    assert (
        cli_main(
            [
                "validate-real-scan",
                "--session-json",
                str(good_json),
                "--recon-mesh",
                str(recon_ok_stl),
                "--gt-cad",
                str(gt_stl),
                "--samples",
                "4000",
                "--gate",
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "validate-real-scan",
                "--session-json",
                str(bad_json),
                "--gate",
            ]
        )
        == 1
    )


def _make_dimpled_box(extents=(60.0, 40.0, 24.0), amplitude_mm: float = 0.55, wavelength_mm: float = 8.0) -> trimesh.Trimesh:
    """Create a watertight subdivided box whose smooth interior faces have sinusoidal dimples."""
    box = trimesh.creation.box(extents)
    mesh = box.subdivide().subdivide().subdivide().subdivide()
    verts = np.asarray(mesh.vertices, dtype=np.float64).copy()
    hx, hy, hz = extents[0] * 0.5, extents[1] * 0.5, extents[2] * 0.5
    k = 2.0 * np.pi / float(wavelength_mm)
    # Displace interior points on smooth faces (leave corners/edges intact so bbox stays exact)
    on_top = np.isclose(verts[:, 2], hz, atol=1e-4) & (np.abs(verts[:, 0]) < hx - 2.5) & (np.abs(verts[:, 1]) < hy - 2.5)
    on_bot = np.isclose(verts[:, 2], -hz, atol=1e-4) & (np.abs(verts[:, 0]) < hx - 2.5) & (np.abs(verts[:, 1]) < hy - 2.5)
    on_pos_y = np.isclose(verts[:, 1], hy, atol=1e-4) & (np.abs(verts[:, 0]) < hx - 2.5) & (np.abs(verts[:, 2]) < hz - 2.5)
    on_neg_y = np.isclose(verts[:, 1], -hy, atol=1e-4) & (np.abs(verts[:, 0]) < hx - 2.5) & (np.abs(verts[:, 2]) < hz - 2.5)
    wave_xy = amplitude_mm * np.sin(k * verts[:, 0]) * np.sin(k * verts[:, 1])
    wave_xz = amplitude_mm * np.sin(k * verts[:, 0]) * np.sin(k * verts[:, 2])
    verts[on_top, 2] += wave_xy[on_top]
    verts[on_bot, 2] -= wave_xy[on_bot]
    verts[on_pos_y, 1] += wave_xz[on_pos_y]
    verts[on_neg_y, 1] -= wave_xz[on_neg_y]
    return trimesh.Trimesh(vertices=verts, faces=np.asarray(mesh.faces, dtype=np.int64), process=True)


def test_wave3_anti_dimple_micro_feature_scale_and_compare_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.hypermesh_benchmark import real_scan_qa as real_qa_mod
    from tools.hypermesh_benchmark.real_scan_qa import (
        _render_contact_sheet,
        evaluate_mesh_against_cad_ground_truth,
    )

    # 1. Dimpled/sinusoidal wavy surface fails local_dimple_rms_mm + normal_angle_p95_deg
    clean_box = trimesh.creation.box((60.0, 40.0, 24.0))
    dimpled_box = _make_dimpled_box((60.0, 40.0, 24.0), amplitude_mm=0.55, wavelength_mm=8.0)
    box_manifest = {"name": "smooth_pla_box", "expected_genus": 0, "sharp_edge_angle_deg": 60.0}

    rep_clean = evaluate_candidate_mesh(clean_box.copy(), clean_box, manifest=box_manifest, samples=4000, seed=42, allow_icp=False)
    assert rep_clean["fidelity"]["normal_angle_p95_deg"] == 0.0
    assert rep_clean["fidelity"]["local_dimple_rms_mm"] == 0.0
    assert rep_clean["fidelity"]["micro_feature_retention_pct"] == 100.0
    assert rep_clean["fidelity"]["strict_scale_err_pct"] == 0.0

    rep_dimpled = evaluate_candidate_mesh(dimpled_box, clean_box, manifest=box_manifest, samples=5000, seed=42, allow_icp=False)
    assert rep_dimpled["fidelity"]["local_dimple_rms_mm"] > 0.08, rep_dimpled["fidelity"]
    assert rep_dimpled["fidelity"]["normal_angle_p95_deg"] > 18.0, rep_dimpled["fidelity"]
    v_dimpled = evaluate_release_gate(rep_dimpled, wave="wave2", post_capture_to_stl_s=3.0, streaming_mode=True)
    assert v_dimpled.passed is False
    assert any("local_dimple_rms_mm" in f for f in v_dimpled.gate_failures)
    assert any("normal_angle_p95_deg" in f for f in v_dimpled.gate_failures)

    # 2. Plugged/washed-out small features drop micro_feature_retention_pct
    ref_bracket, bracket_manifest = build_fixture("fixture_metrology_bracket")
    base = _box(-40.0, 40.0, -25.0, 25.0, 0.0, 12.0)
    step = _box(-40.0, -10.0, -25.0, 25.0, 0.0, 28.0)
    # Missing BOTH through-holes, boss, and blind pocket -> washed-out features
    washed_out = _manifold_to_trimesh(base + step)
    rep_br_clean = evaluate_candidate_mesh(ref_bracket.copy(), ref_bracket, manifest=bracket_manifest, samples=4000, seed=42, allow_icp=False)
    rep_br_washed = evaluate_candidate_mesh(washed_out, ref_bracket, manifest=bracket_manifest, samples=4000, seed=42, allow_icp=False)
    assert rep_br_clean["fidelity"]["micro_feature_retention_pct"] == 100.0
    assert rep_br_washed["fidelity"]["micro_feature_retention_pct"] < 80.0, rep_br_washed["fidelity"]
    v_washed = evaluate_release_gate(rep_br_washed, wave="wave2", post_capture_to_stl_s=3.0, streaming_mode=True)
    assert any("micro_feature_retention_pct" in f for f in v_washed.gate_failures)

    # Calibrated strict_scale_err_pct (> 0.5%) fails calibrated real_scan_qa gate
    gt_stl = tmp_path / "gt_box.stl"
    clean_box.export(str(gt_stl))
    scaled_stl = tmp_path / "scaled_box.stl"
    scaled_box = clean_box.copy()
    scaled_box.apply_scale(1.015)  # +1.5% scale error
    scaled_box.export(str(scaled_stl))
    cad_scaled = evaluate_mesh_against_cad_ground_truth(scaled_stl, gt_stl, calibrated=True, sample_count=3000)
    assert cad_scaled["strict_scale_err_pct"] > 0.5
    assert cad_scaled["passed"] is False
    assert any("strict_scale_err_pct" in f for f in cad_scaled["failures"])

    # 3. Leading '-' filename rejected in _render_contact_sheet (Soren Wave 2 [Low] fix)
    valid_stl = tmp_path / "clean_box.stl"
    clean_box.export(str(valid_stl))
    with pytest.raises(ValueError, match="leading '-'"):
        _render_contact_sheet(tmp_path / "-evil.stl", tmp_path / "out.png")
    with pytest.raises(ValueError, match="leading '-'"):
        _render_contact_sheet(valid_stl, tmp_path / "-evil.png")
    with pytest.raises(ValueError, match="leading '-'"):
        _render_contact_sheet(Path("-flag.stl"), tmp_path / "out.png")

    # 4. compare-wave3-modes ranks clean mesh ahead of dimpled mesh, renders 4-view sheets, and gates RSS ceiling
    dimpled_stl = tmp_path / "dimpled_box.stl"
    dimpled_box.export(str(dimpled_stl))

    rendered_calls: list[tuple[str, str]] = []

    def _fake_render_sheet(mesh_p: Path, out_p: Path) -> str:
        rendered_calls.append((mesh_p.name, str(out_p)))
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(b"\x89PNG\r\n\x1a\n")
        return str(out_p)

    monkeypatch.setattr(real_qa_mod, "_render_contact_sheet", _fake_render_sheet)

    out_cmp_json = tmp_path / "w3_compare.json"
    render_root = tmp_path / "w3_sheets"
    rc_cmp = cli_main(
        [
            "compare-wave3-modes",
            "--gt-cad",
            str(gt_stl),
            "--mode",
            f"rear_1x_lidar={dimpled_stl}",
            "--mode",
            f"photometric_4led={valid_stl}",
            "--rss-mb",
            "rear_1x_lidar=3200",
            "--rss-mb",
            "photometric_4led=2400",
            "--calibrated",
            "--profile",
            "rackmac_m1_pro_16gb",
            "--samples",
            "3000",
            "--render-out-dir",
            str(render_root),
            "--out-json",
            str(out_cmp_json),
        ]
    )
    assert rc_cmp == 0
    saved = json.loads(out_cmp_json.read_text(encoding="utf-8"))
    assert saved["winner"] == "photometric_4led"
    assert saved["any_rss_breach"] is False
    assert [m["mode"] for m in saved["modes"]] == ["photometric_4led", "rear_1x_lidar"]
    assert saved["modes"][0]["rank"] == 1 and saved["modes"][0]["passed"] is True
    assert saved["modes"][1]["rank"] == 2 and saved["modes"][1]["passed"] is False
    assert saved["modes"][1]["local_dimple_rms_mm"] > 0.08
    assert saved["modes"][1]["normal_angle_p95_deg"] > 18.0
    assert len(rendered_calls) == 4  # recon + gt sheet per mode

    # Exceeding RackMac 16 GB hard ceiling (5632 MiB) exits non-zero with --gate
    out_rss_json = tmp_path / "w3_rss_breach.json"
    rc_rss_fail = cli_main(
        [
            "compare-wave3-modes",
            "--gt-cad",
            str(gt_stl),
            "--mode",
            f"front_truedepth_ir={valid_stl}",
            "--rss-mb",
            "front_truedepth_ir=5800",
            "--calibrated",
            "--profile",
            "rackmac_m1_pro_16gb",
            "--samples",
            "2000",
            "--out-json",
            str(out_rss_json),
            "--gate",
        ]
    )
    assert rc_rss_fail == 1
    saved_rss = json.loads(out_rss_json.read_text(encoding="utf-8"))
    assert saved_rss["any_rss_breach"] is True
    assert saved_rss["all_passed"] is False
    assert saved_rss["modes"][0]["rss_passed"] is False
    assert any("hard ceiling" in f for f in saved_rss["modes"][0]["failures"])

