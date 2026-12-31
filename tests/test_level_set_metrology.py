# SPDX-License-Identifier: AGPL-3.0-or-later
"""Metrology regression tests for level-set watertight solidification in backend/cad_cleanup.py.

Verifies zero outward surface inflation on solids (`has_interior_core == True`) and
strictly inward-only thickening on thin open shells (`not has_interior_core`) with
bottom-plane preservation, opening/slot fidelity, robust normal orientation, and
float32 STL watertightness.
"""

from __future__ import annotations

import numpy as np
import trimesh

from backend import cad_cleanup


def _exterior_signed_normal_offset(
    ref_mesh: trimesh.Trimesh,
    out_mesh: trimesh.Trimesh,
    pitch: float,
    *,
    n_rays: int = 800,
) -> tuple[float, float]:
    """Return ``(median_offset_mm, hit_fraction)`` of ``out_mesh`` exterior relative to ``ref_mesh``.

    Casts rays inward from ``p + 6 * pitch * n_out`` along ``-n_out`` so the outermost
    hit on ``out_mesh`` measures the true exterior surface offset (positive = outward
    inflation, negative = inward shift).
    """
    pts, f_idx = trimesh.sample.sample_surface(ref_mesh, n_rays, seed=0)
    norms = np.asarray(ref_mesh.face_normals[f_idx], dtype=np.float64)
    origins = pts + norms * (6.0 * pitch)
    locs, idx_ray, _ = out_mesh.ray.intersects_location(origins, -norms, multiple_hits=False)
    hit_frac = float(len(idx_ray)) / float(len(pts))
    assert len(idx_ray) > 0, "Expected rays from reference exterior to hit solidified mesh"
    offsets = np.einsum("ij,ij->i", locs - pts[idx_ray], norms[idx_ray])
    return float(np.median(offsets)), hit_frac


def _build_flat_rim_dome(radius: float = 50.0, z_cut: float = 15.0, n_phi: int = 36, n_th: int = 80) -> trimesh.Trimesh:
    """Build a smoothly curved open dome resting flat at z = 0 with verified outward normals."""
    phi_max = float(np.arccos(z_cut / radius))
    phis = np.linspace(0.02, phi_max, n_phi)
    ths = np.linspace(0.0, 2.0 * np.pi, n_th, endpoint=False)
    pp, tt = np.meshgrid(phis, ths, indexing="ij")
    xx = radius * np.sin(pp) * np.cos(tt)
    yy = radius * np.sin(pp) * np.sin(tt)
    zz = radius * np.cos(pp) - z_cut
    verts = np.vstack([[0.0, 0.0, radius - z_cut], np.column_stack([xx.ravel(), yy.ravel(), zz.ravel()])])
    faces: list[list[int]] = []
    for j in range(n_th):
        jn = (j + 1) % n_th
        faces.append([0, 1 + j, 1 + jn])
    for i in range(n_phi - 1):
        for j in range(n_th):
            jn = (j + 1) % n_th
            a = 1 + i * n_th + j
            b = 1 + i * n_th + jn
            c = 1 + (i + 1) * n_th + jn
            d = 1 + (i + 1) * n_th + j
            faces.append([a, c, b])
            faces.append([a, d, c])
    mesh = trimesh.Trimesh(vertices=verts, faces=np.asarray(faces, dtype=np.int64), process=True)
    trimesh.repair.fix_winding(mesh)
    c_surf = mesh.triangles_center.mean(axis=0)
    if float(np.sum(mesh.area_faces * np.einsum("ij,ij->i", mesh.triangles_center - c_surf, mesh.face_normals))) < 0.0:
        mesh.invert()
    mesh.vertices[:, 2] -= float(mesh.vertices[:, 2].min())
    return mesh


def _build_slotted_open_cover() -> trimesh.Trimesh:
    """Build a 200x100x40 mm open-bottom cover with two top slots (wide 50x12.5 mm & narrow 37.5x12.5 mm)."""
    box = trimesh.creation.box(extents=[200.0, 100.0, 40.0]).subdivide().subdivide().subdivide().subdivide()
    box.apply_translation([0.0, 0.0, 20.0])
    centers = box.triangles_center
    slot_a = (centers[:, 2] > 39.5) & (np.abs(centers[:, 0] + 37.5) < 25.0) & (np.abs(centers[:, 1]) < 6.2)
    slot_b = (centers[:, 2] > 39.5) & (np.abs(centers[:, 0] - 43.75) < 18.0) & (np.abs(centers[:, 1]) < 6.2)
    keep = (centers[:, 2] > 0.5) & (~slot_a) & (~slot_b)
    return trimesh.Trimesh(vertices=box.vertices.copy(), faces=box.faces[keep].copy(), process=True)


def _build_noisy_slotted_curved_bezel() -> trimesh.Trimesh:
    """Build a noisy 225 mm curved half-cylinder bezel at z >= 0 with a 30x14 mm and 24x5.6 mm slot."""
    nx_g, nt_g = 90, 48
    xs = np.linspace(-112.5, 112.5, nx_g)
    thetas = np.linspace(0.15, np.pi - 0.15, nt_g)
    xx, tt = np.meshgrid(xs, thetas, indexing="ij")
    yy = 55.0 * np.cos(tt)
    zz = 55.0 * np.sin(tt)
    zz -= float(zz.min())
    vs = np.column_stack([xx.ravel(), yy.ravel(), zz.ravel()])
    fs: list[list[int]] = []
    for i in range(nx_g - 1):
        for j in range(nt_g - 1):
            a = i * nt_g + j
            b = (i + 1) * nt_g + j
            c = (i + 1) * nt_g + j + 1
            d = i * nt_g + j + 1
            fs.append([a, c, b])
            fs.append([a, d, c])
    full = trimesh.Trimesh(vertices=vs, faces=np.asarray(fs, dtype=np.int64), process=True)
    trimesh.repair.fix_winding(full)
    c_surf = full.triangles_center.mean(axis=0)
    if float(np.sum(full.area_faces * np.einsum("ij,ij->i", full.triangles_center - c_surf, full.face_normals))) < 0.0:
        full.invert()
    bc = full.triangles_center
    cut_wide = (np.abs(bc[:, 0] + 35.0) < 15.0) & (np.abs(bc[:, 1]) < 7.0)
    cut_narrow = (np.abs(bc[:, 0] - 40.0) < 12.0) & (np.abs(bc[:, 1]) < 2.8)
    bezel = trimesh.Trimesh(
        vertices=full.vertices.copy(),
        faces=full.faces[~(cut_wide | cut_narrow)].copy(),
        process=True,
    )
    rng = np.random.default_rng(123)
    bezel.vertices += rng.normal(0.0, 0.18, size=bezel.vertices.shape)
    bezel.vertices[:, 2] = np.maximum(bezel.vertices[:, 2], 0.0)
    return bezel


def test_level_set_thin_open_curved_dome_inward_only_and_normal_orientation() -> None:
    """Thin open curved dome thickens strictly inward, anchors z=0, and tolerates inverted/mixed normals."""
    dome = _build_flat_rim_dome(radius=50.0, z_cut=15.0)
    assert not dome.is_watertight

    # Case A: Clean outward normals
    # Case B: Globally inverted normals (faces[:, ::-1])
    dome_inv = trimesh.Trimesh(vertices=dome.vertices.copy(), faces=dome.faces[:, ::-1].copy(), process=False)

    # Case C: Split 2-patch open shell where one patch is inverted across a crack
    fc = dome.triangles_center
    flip_half = fc[:, 0] > 0.0
    v_l = dome.vertices.copy()
    v_r = dome.vertices.copy()
    dome_mixed = trimesh.Trimesh(
        vertices=np.vstack([v_l, v_r]),
        faces=np.vstack([dome.faces[~flip_half], dome.faces[flip_half][:, ::-1] + len(v_l)]),
        process=False,
    )

    for label, candidate in (("outward", dome), ("inverted", dome_inv), ("mixed_2patch", dome_mixed)):
        pre = cad_cleanup._precompute_level_set_grid(candidate, max_grid_dim=96, seal_bottom_z=False)
        assert pre["is_thin_open_shell"] is True, f"{label}: expected is_thin_open_shell=True"
        pitch = float(pre["pitch"])

        out = cad_cleanup._level_set_watertight_solid(
            candidate, max_grid_dim=96, smooth_sigma=0.75, precomputed=pre
        )
        assert cad_cleanup._is_watertight_after_stl_f32(out) is True, f"{label}: must be f32 STL watertight"
        genus = cad_cleanup._compute_watertight_euler_genus(out)
        assert genus is not None and genus <= 25, f"{label}: unexpected genus={genus}"

        med_off_mm, hit_frac = _exterior_signed_normal_offset(dome, out, pitch)
        assert hit_frac >= 0.90, f"{label}: expected >=90% exterior ray coverage, got {hit_frac:.2f}"
        assert abs(med_off_mm) <= 0.25 * pitch, (
            f"{label}: exterior median normal offset {med_off_mm:+.3f} mm "
            f"({med_off_mm / pitch:+.3f}x pitch) exceeded ±0.25x pitch"
        )

        ext_delta = out.extents - dome.extents
        assert float(ext_delta[0]) <= 0.5 * pitch and float(ext_delta[1]) <= 0.5 * pitch, (
            f"{label}: XY extents grew outward by {ext_delta[:2].tolist()} mm (pitch={pitch:.3f})"
        )

        z_shift = float(out.vertices[:, 2].min() - dome.vertices[:, 2].min())
        assert abs(z_shift) <= 0.35 * pitch, (
            f"{label}: bottom Z plane shifted by {z_shift:+.3f} mm ({z_shift / pitch:+.3f}x pitch)"
        )


def test_level_set_thin_open_slotted_cover_and_noisy_bezel_preserve_openings_and_extents() -> None:
    """Thin open slotted cover and noisy 225 mm bezel avoid outward bloat, anchor z=0, and keep >3*pitch slots open."""
    slotted = _build_slotted_open_cover()
    pre_cov = cad_cleanup._precompute_level_set_grid(slotted, max_grid_dim=160, seal_bottom_z=False)
    assert pre_cov["is_thin_open_shell"] is True
    pitch_cov = float(pre_cov["pitch"])

    out_cov = cad_cleanup._level_set_watertight_solid(
        slotted, max_grid_dim=160, smooth_sigma=0.75, precomputed=pre_cov
    )
    assert cad_cleanup._is_watertight_after_stl_f32(out_cov) is True
    genus_cov = cad_cleanup._compute_watertight_euler_genus(out_cov)
    assert genus_cov is not None and 1 <= genus_cov <= 25

    med_cov, hit_cov = _exterior_signed_normal_offset(slotted, out_cov, pitch_cov)
    assert hit_cov >= 0.90
    assert abs(med_cov) <= 0.25 * pitch_cov, (
        f"Slotted cover median offset {med_cov:+.3f} mm ({med_cov / pitch_cov:+.3f}x pitch) exceeded ±0.25x pitch"
    )
    ext_delta_cov = out_cov.extents - slotted.extents
    assert float(ext_delta_cov[0]) <= 0.5 * pitch_cov and float(ext_delta_cov[1]) <= 0.5 * pitch_cov
    z_shift_cov = float(out_cov.vertices[:, 2].min() - slotted.vertices[:, 2].min())
    assert abs(z_shift_cov) <= 0.35 * pitch_cov

    # Both top slots must remain strictly open (zero vertical hits through slot centers)
    for sx in (-37.5, 43.75):
        hits = out_cov.ray.intersects_location(np.array([[sx, 0.0, 60.0]]), np.array([[0.0, 0.0, -1.0]]))[0]
        assert len(hits) == 0, f"Top slot at x={sx} unexpectedly sealed shut ({len(hits)} hits)"

    # Noisy 225 mm curved bezel with a narrow 5.6 mm slot (~4.1 * pitch) and wide 14 mm slot
    bezel = _build_noisy_slotted_curved_bezel()
    pre_bez = cad_cleanup._precompute_level_set_grid(bezel, max_grid_dim=180, seal_bottom_z=False)
    assert pre_bez["is_thin_open_shell"] is True
    pitch_bez = float(pre_bez["pitch"])

    out_bez = cad_cleanup._level_set_watertight_solid(
        bezel, max_grid_dim=180, smooth_sigma=0.75, precomputed=pre_bez
    )
    assert cad_cleanup._is_watertight_after_stl_f32(out_bez) is True
    genus_bez = cad_cleanup._compute_watertight_euler_genus(out_bez)
    assert genus_bez is not None and 2 <= genus_bez <= 25

    med_bez, hit_bez = _exterior_signed_normal_offset(bezel, out_bez, pitch_bez)
    assert hit_bez >= 0.90
    assert abs(med_bez) <= 0.25 * pitch_bez, (
        f"Noisy bezel median offset {med_bez:+.3f} mm ({med_bez / pitch_bez:+.3f}x pitch) exceeded ±0.25x pitch"
    )
    ext_delta_bez = out_bez.extents - bezel.extents
    assert float(ext_delta_bez[0]) <= 0.5 * pitch_bez and float(ext_delta_bez[1]) <= 0.5 * pitch_bez
    z_shift_bez = float(out_bez.vertices[:, 2].min() - bezel.vertices[:, 2].min())
    assert abs(z_shift_bez) <= 0.35 * pitch_bez

    for sx in (-35.0, 40.0):
        hits = out_bez.ray.intersects_location(np.array([[sx, 0.0, 80.0]]), np.array([[0.0, 0.0, -1.0]]))[0]
        assert len(hits) == 0, f"Bezel slot at x={sx} unexpectedly sealed shut ({len(hits)} hits)"

    # End-to-end close_mesh_watertight (including Taubin smoothing + Z=0 seating) keeps XY faithful & watertight
    closed_bez, info_bez = cad_cleanup.close_mesh_watertight(
        bezel, taubin_iterations=2, max_grid_dim=180, allow_arch_bridge=True
    )
    assert info_bez["closure_method"] == "manifold_level_set_solid"
    assert info_bez["is_watertight"] is True
    e2e_delta = closed_bez.extents - bezel.extents
    assert float(e2e_delta[0]) <= 0.5 * pitch_bez and float(e2e_delta[1]) <= 0.5 * pitch_bez


def test_level_set_solid_open_bottom_block_zero_outward_inflation() -> None:
    """Solid parts (`has_interior_core == True`) keep zero-crossing on the scanned exterior without +0.75v bloat."""
    box = trimesh.creation.box(extents=[50.0, 36.0, 24.0]).subdivide().subdivide()
    box.apply_translation([0.0, 0.0, 12.0])
    open_block = trimesh.Trimesh(
        vertices=box.vertices.copy(),
        faces=box.faces[box.triangles_center[:, 2] > 0.5].copy(),
        process=True,
    )
    open_block_inv = trimesh.Trimesh(
        vertices=open_block.vertices.copy(),
        faces=open_block.faces[:, ::-1].copy(),
        process=False,
    )

    # Also test a concave L-bracket open-bottom solid
    b1 = trimesh.creation.box(extents=[60.0, 20.0, 25.0])
    b1.apply_translation([0.0, -10.0, 12.5])
    b2 = trimesh.creation.box(extents=[20.0, 60.0, 25.0])
    b2.apply_translation([-20.0, 10.0, 12.5])
    l_br = trimesh.boolean.union([b1, b2], engine="manifold").subdivide()
    open_l = trimesh.Trimesh(
        vertices=l_br.vertices.copy(),
        faces=l_br.faces[l_br.triangles_center[:, 2] > 0.5].copy(),
        process=True,
    )

    for label, ref, cand, grid_dim in (
        ("open_block", open_block, open_block, 72),
        ("open_block_inverted", open_block, open_block_inv, 72),
        ("concave_l_bracket", open_l, open_l, 96),
    ):
        pre = cad_cleanup._precompute_level_set_grid(cand, max_grid_dim=grid_dim, seal_bottom_z=True)
        assert pre["is_thin_open_shell"] is False, f"{label}: expected is_thin_open_shell=False"
        pitch = float(pre["pitch"])

        for sigma in (0.75, 1.1):
            out = cad_cleanup._level_set_watertight_solid(
                cand, max_grid_dim=grid_dim, smooth_sigma=sigma, precomputed=pre
            )
            assert cad_cleanup._is_watertight_after_stl_f32(out) is True, (
                f"{label} sigma={sigma}: must be f32 STL watertight"
            )
            assert cad_cleanup._compute_watertight_euler_genus(out) == 0, f"{label} sigma={sigma}: expected genus 0"

            med_off, hit_frac = _exterior_signed_normal_offset(ref, out, pitch)
            assert hit_frac >= 0.95
            assert abs(med_off) <= 0.25 * pitch, (
                f"{label} sigma={sigma}: median offset {med_off:+.3f} mm "
                f"({med_off / pitch:+.3f}x pitch) exceeded ±0.25x pitch"
            )

            ext_delta = out.extents - ref.extents
            assert float(ext_delta[0]) <= 0.5 * pitch and float(ext_delta[1]) <= 0.5 * pitch
            z_shift = float(out.vertices[:, 2].min() - ref.vertices[:, 2].min())
            assert abs(z_shift) <= 0.35 * pitch
