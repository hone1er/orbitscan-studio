# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for Rank 1 Software Wins #2 (Poly Budget UI) and #3 (Post-Recon Memory/Detail Guards)."""

from __future__ import annotations

import inspect
import logging
from pathlib import Path

import numpy as np
import pytest
import trimesh

from backend import cad_cleanup, mesh_metrology


def _make_high_poly_open_dome(target_min_tris: int = 205_000) -> trimesh.Trimesh:
    """Build a curved non-planar open shell with >200K triangles fast in vectorized NumPy.

    A curved paraboloid dome with an irregular wavy rim + an inner notch cannot be closed
    by planar ear-clipping or simple trimesh.repair.fill_holes, so close_mesh_watertight()
    reaches the level-set fallback guard deterministically.
    """
    # Grid of (n_u x n_v) quads -> 2 * (n_u - 1) * (n_v - 1) triangles.
    # For 330 x 330 -> 2 * 329 * 329 = 216,482 triangles (> 200_000).
    n_side = max(16, int(np.ceil(np.sqrt(target_min_tris / 2.0))) + 1)
    u = np.linspace(-30.0, 30.0, n_side, dtype=np.float64)
    v = np.linspace(-30.0, 30.0, n_side, dtype=np.float64)
    uu, vv = np.meshgrid(u, v, indexing="ij")
    # Curved 3D dome with wavy non-planar perimeter so planar capping cannot seal it
    r2 = uu * uu + vv * vv
    zz = 25.0 - 0.018 * r2 + 2.5 * np.sin(uu * 0.18) * np.cos(vv * 0.18)

    verts = np.column_stack([uu.ravel(), vv.ravel(), zz.ravel()])
    idx = np.arange(n_side * n_side, dtype=np.int64).reshape(n_side, n_side)
    i00 = idx[:-1, :-1].ravel()
    i10 = idx[1:, :-1].ravel()
    i01 = idx[:-1, 1:].ravel()
    i11 = idx[1:, 1:].ravel()
    f1 = np.column_stack([i00, i10, i11])
    f2 = np.column_stack([i00, i11, i01])
    faces = np.vstack([f1, f2])

    # Carve a non-planar central hole too so fill_holes cannot trivially close it
    fc = verts[faces].mean(axis=1)
    keep = (fc[:, 0] ** 2 + fc[:, 1] ** 2) > 36.0
    faces = faces[keep]
    used, inv = np.unique(faces.ravel(), return_inverse=True)
    return trimesh.Trimesh(vertices=verts[used], faces=inv.reshape(-1, 3), process=False)


def _make_small_open_curved_shell() -> trimesh.Trimesh:
    """Small (~1,500-tri) wavy curved open dome with a center hole that requires level-set fallback."""
    return _make_high_poly_open_dome(target_min_tris=1_600)


# ---------------------------------------------------------------------------
# Win #3a: calibrate_and_export_mesh export_alt_formats default = False
# ---------------------------------------------------------------------------


def test_calibrate_and_export_mesh_default_skips_alt_formats_standard_path(tmp_path: Path) -> None:
    """Default export_alt_formats=False writes calibrated binary STL only (no redundant ASCII .obj/.ply)."""
    sig = inspect.signature(mesh_metrology.calibrate_and_export_mesh)
    assert sig.parameters["export_alt_formats"].default is False

    box = trimesh.creation.box(extents=(0.060, 0.040, 0.025))
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    box.export(raw_dir / "model.obj")

    out_dir = tmp_path / "out_default"
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_dir,
        out_dir,
        detect_aruco_mat=False,
        preserve_y_up=True,
    )

    stl_path = out_dir / "calibrated_part_mm.stl"
    assert stl_path.is_file() and stl_path.stat().st_size > 84
    assert report["outputs"]["stl"] == str(stl_path)
    assert report["outputs"]["obj"] is None
    assert report["outputs"]["ply"] is None
    assert report["outputs"]["with_mat_obj"] is None
    assert not (out_dir / "calibrated_part_mm.obj").exists()
    assert not (out_dir / "calibrated_part_mm.ply").exists()
    assert not (out_dir / "calibrated_with_mat.obj").exists()

    reloaded = trimesh.load(str(stl_path), force="mesh")
    assert len(reloaded.faces) >= 12


def test_calibrate_and_export_mesh_explicit_export_alt_formats_true_writes_obj_and_ply(tmp_path: Path) -> None:
    """Passing export_alt_formats=True still writes .obj and .ply alongside binary STL."""
    box = trimesh.creation.box(extents=(0.050, 0.030, 0.020))
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    box.export(raw_dir / "model.obj")

    out_dir = tmp_path / "out_alt"
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_dir,
        out_dir,
        detect_aruco_mat=False,
        preserve_y_up=True,
        export_alt_formats=True,
    )

    assert (out_dir / "calibrated_part_mm.stl").is_file()
    assert (out_dir / "calibrated_part_mm.obj").is_file()
    assert (out_dir / "calibrated_part_mm.ply").is_file()
    assert report["outputs"]["obj"] == str(out_dir / "calibrated_part_mm.obj")
    assert report["outputs"]["ply"] == str(out_dir / "calibrated_part_mm.ply")


def test_calibrate_and_export_mesh_already_calibrated_respects_export_alt_formats(tmp_path: Path) -> None:
    """already_calibrated_mm fast path skips .obj/.ply by default and writes them when explicitly requested."""
    box = trimesh.creation.box(extents=(40.0, 30.0, 20.0))
    raw_dir = tmp_path / "raw_fast"
    raw_dir.mkdir()
    box.export(raw_dir / "hyper.stl")

    out_default = tmp_path / "out_fast_default"
    rep_default = mesh_metrology.calibrate_and_export_mesh(
        raw_dir,
        out_default,
        already_calibrated_mm=True,
    )
    assert (out_default / "calibrated_part_mm.stl").is_file()
    assert rep_default["outputs"]["obj"] is None
    assert rep_default["outputs"]["ply"] is None
    assert not (out_default / "calibrated_part_mm.obj").exists()
    assert not (out_default / "calibrated_part_mm.ply").exists()

    out_alt = tmp_path / "out_fast_alt"
    rep_alt = mesh_metrology.calibrate_and_export_mesh(
        raw_dir,
        out_alt,
        already_calibrated_mm=True,
        export_alt_formats=True,
    )
    assert (out_alt / "calibrated_part_mm.stl").is_file()
    assert (out_alt / "calibrated_part_mm.obj").is_file()
    assert (out_alt / "calibrated_part_mm.ply").is_file()
    assert rep_alt["outputs"]["obj"] == str(out_alt / "calibrated_part_mm.obj")
    assert rep_alt["outputs"]["ply"] == str(out_alt / "calibrated_part_mm.ply")


# ---------------------------------------------------------------------------
# Win #3b: cad_cleanup high-poly (>200K tris) level-set guard
# ---------------------------------------------------------------------------


def test_precompute_level_set_grid_guards_high_poly_mesh_by_default(caplog: pytest.LogCaptureFixture) -> None:
    """_precompute_level_set_grid refuses coarse 650K-voxel remesh on >200K-tri meshes unless opted in."""
    assert cad_cleanup.HIGH_POLY_LEVEL_SET_MAX_TRIS == 200_000
    high_poly = _make_high_poly_open_dome(target_min_tris=220_000)
    tri_count = len(high_poly.faces)
    assert tri_count > 200_000

    with caplog.at_level(logging.WARNING, logger="backend.cad_cleanup"):
        res = cad_cleanup._precompute_level_set_grid(high_poly)

    assert res["coarse_remesh_skipped_high_poly"] is True
    assert res["triangle_count"] == tri_count
    assert res["sdf_grid"] is None
    assert "warning" in res and str(tri_count) in res["warning"].replace(",", "")
    assert any("Skipping coarse" in rec.message for rec in caplog.records)

    # _level_set_watertight_solid must return the original high-res geometry untouched
    preserved = cad_cleanup._level_set_watertight_solid(high_poly)
    assert len(preserved.faces) == tri_count
    assert len(preserved.vertices) == len(high_poly.vertices)


def test_close_mesh_watertight_preserves_high_poly_mesh_without_coarse_remesh(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """close_mesh_watertight preserves >200K-tri open meshes instead of crushing them via 650K-voxel SDF."""
    high_poly = _make_high_poly_open_dome(target_min_tris=220_000)
    orig_tris = len(high_poly.faces)
    assert orig_tris > 200_000

    with caplog.at_level(logging.WARNING, logger="backend.cad_cleanup"):
        out_mesh, info = cad_cleanup.close_mesh_watertight(
            high_poly,
            taubin_iterations=0,
            allow_arch_bridge=True,
        )

    assert info["coarse_remesh_skipped_high_poly"] is True
    assert info["closure_method"] == "skipped_coarse_remesh_high_poly"
    assert info["triangle_count"] == len(out_mesh.faces)
    assert len(out_mesh.faces) == orig_tris
    assert "warning" in info and "200,000" in info["warning"]
    assert any("Skipping coarse" in rec.message for rec in caplog.records)


def test_high_poly_guard_allows_explicit_opt_in() -> None:
    """allow_coarse_remesh_high_poly=True explicitly opts into level-set solidification past the threshold."""
    shell = _make_small_open_curved_shell()
    assert len(shell.faces) > 200
    assert shell.is_watertight is False

    # With a custom low limit (200) and default opt-out, guard triggers and preserves original mesh
    kept, info_skipped = cad_cleanup.close_mesh_watertight(
        shell,
        taubin_iterations=0,
        max_grid_dim=64,
        allow_arch_bridge=True,
        high_poly_tri_limit=200,
    )
    assert info_skipped["coarse_remesh_skipped_high_poly"] is True
    assert info_skipped["closure_method"] == "skipped_coarse_remesh_high_poly"
    assert len(kept.faces) == len(shell.faces)

    # With explicit opt-in, level-set solidification runs and closes the open curved shell cleanly
    pre = cad_cleanup._precompute_level_set_grid(
        shell,
        max_grid_dim=64,
        allow_coarse_remesh_high_poly=True,
        high_poly_tri_limit=200,
    )
    assert pre["coarse_remesh_skipped_high_poly"] is False
    assert pre["sdf_grid"] is not None

    closed, info_optin = cad_cleanup.close_mesh_watertight(
        shell,
        taubin_iterations=0,
        max_grid_dim=64,
        allow_arch_bridge=True,
        allow_coarse_remesh_high_poly=True,
        high_poly_tri_limit=200,
    )
    assert info_optin["coarse_remesh_skipped_high_poly"] is False
    assert info_optin["is_watertight"] is True
    assert closed.is_watertight is True


# ---------------------------------------------------------------------------
# Win #2: Truthful Poly Budget UI dropdown & impact helper copy
# ---------------------------------------------------------------------------


def test_poly_budget_ui_copy_is_truthful_and_has_no_innerhtml() -> None:
    """index.html dropdown & app.js impact helper accurately describe <=250K .custom vs >250K Undecimated .raw."""
    repo_root = Path(__file__).resolve().parents[1]
    index_html = (repo_root / "frontend" / "index.html").read_text(encoding="utf-8")
    app_js = (repo_root / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")

    # Extract #reconPolyBudgetRow block from index.html
    start = index_html.index('id="reconPolyBudgetRow"')
    end = index_html.index('id="reconPolyImpactBox"', start)
    budget_html = index_html[start:end]

    assert "RealityKit Full ~250K" in budget_html
    assert "350K tris — Undecimated .raw" in budget_html
    assert "5.0M tris — Undecimated .raw" in budget_html
    assert "25K – 10M tris" not in budget_html
    assert "Undecimated .raw" in budget_html

    # Extract Poly Budget impact helper block from app.js
    js_start = app_js.index("function _describeTruthfulPolyImpact")
    js_end = app_js.index("function applyReconMaxPolysToUi", js_start)
    budget_js = app_js[js_start:js_end]

    assert "RealityKit .custom" in budget_js
    assert "Single-Pass Undecimated RealityKit .raw" in budget_js
    assert "platter" in budget_js.lower()
    assert "16 GB RackMac safe image caps" in budget_js
    assert "innerHTML" not in budget_js


def test_dl_obj_button_is_strictly_gated_on_exported_obj() -> None:
    """#dlObj must only be shown when metrology actually exported an OBJ file."""
    repo_root = Path(__file__).resolve().parents[1]
    app_js = (repo_root / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")

    start = app_js.index('const dlObj = document.getElementById("dlObj");')
    end = app_js.index('const dlUsdz = document.getElementById("dlUsdz");', start)
    dl_obj_block = app_js[start:end]

    assert "if (m.outputs?.obj)" in dl_obj_block
    assert "!isImportedMesh" not in dl_obj_block
