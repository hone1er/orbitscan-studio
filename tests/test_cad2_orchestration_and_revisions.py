# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 4 (Track 4D-Orchestration) verification tests:
- Un-rebored scan preference (`pick_part_model(include_cleaned=False)` + legacy fallback + eval order).
- Unified canonical scan frame (`prepare_canonical_scan`), `spec.json` init (`build_and_write_job_spec`),
  and canonical-aligned scan photo sheet disclaimer removal.
- Markup `location` 3D unprojection parsing & padded `edit_zones` (incl. through-feature `-normal` extension)
  + revision candidate ranking via `outside_edit_zones_p99_mm`.
- Direct AI tool loop (`build_direct_cad_tool_bundle` + `max_tool_rounds=6/4`), `qa_preflight` promotion gate,
  isolated VLM review (at most 1 retry), `no_gain_streak >= 2` escalation notice, promoted `.camera.json`
  SHA-256 re-pointing, new `cad_context` feature flags, SolidCraft Recipe A/B routing rule, and fixed CLI flags.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest
import trimesh

from backend import auth_matrix, server
from backend.cad_agent import diagnostics, prompts, routes, runners, store
from backend.part_models import pick_part_model


def _write_box_stl(path: Path, extents: tuple[float, float, float] = (40.0, 30.0, 20.0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=extents)
    mesh.export(str(path), file_type="stl")
    return path


# ---------------------------------------------------------------------------
# Deliverable 1: Stop feeding post-rebored print_ready_cad_mm.stl to CAD rebuild
# ---------------------------------------------------------------------------


def test_unrebored_scan_preference_and_legacy_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "SCANS_DIR", tmp_path)
    sdir = tmp_path / "scan_unrebored"
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / "cad_01"
    out_dir.mkdir(parents=True)
    job_dir.mkdir(parents=True)
    (sdir / "session.json").write_text(json.dumps({"id": "scan_unrebored", "frames": []}), encoding="utf-8")

    cal_stl = _write_box_stl(out_dir / "calibrated_part_mm.stl")
    cleaned_stl = _write_box_stl(out_dir / "print_ready_cad_mm.stl")
    # Make print_ready_cad_mm.stl newer than calibrated_part_mm.stl
    now = cal_stl.stat().st_mtime + 10.0
    os.utime(cleaned_stl, (now, now))

    # Default include_cleaned=True still prefers cleaned STL for printing/extensions
    m_default = pick_part_model(out_dir, include_cad=False)
    assert m_default is not None
    assert m_default.path == cleaned_stl

    # include_cleaned=False skips post-rebored print_ready_cad_mm.stl
    m_raw = pick_part_model(out_dir, include_cad=False, include_cleaned=False)
    assert m_raw is not None
    assert m_raw.path == cal_stl

    # _resolve_scan_mesh prefers un-rebored scan over print_ready_cad_mm.stl
    _, resolved, _ = store._resolve_scan_mesh("scan_unrebored")
    assert resolved.resolve() == cal_stl.resolve()

    # _resolve_job_eval_scan_mesh puts calibrated_part_mm.stl ahead of print_ready_cad_mm.stl
    eval_mesh = routes._resolve_job_eval_scan_mesh(job_dir, sdir)
    assert eval_mesh is not None
    assert eval_mesh.name == "calibrated_part_mm.stl"

    # When stitched_full_360_mm.stl exists and is fresh, it beats calibrated & print_ready
    stitched_stl = _write_box_stl(out_dir / "stitched_full_360_mm.stl")
    os.utime(stitched_stl, (now + 5.0, now + 5.0))
    _, resolved2, _ = store._resolve_scan_mesh("scan_unrebored")
    assert resolved2.resolve() == stitched_stl.resolve()
    eval_mesh2 = routes._resolve_job_eval_scan_mesh(job_dir, sdir)
    assert eval_mesh2 is not None
    assert eval_mesh2.name == "stitched_full_360_mm.stl"

    # Legacy fallback: if ONLY print_ready_cad_mm.stl exists, _resolve_scan_mesh still succeeds
    cal_stl.unlink()
    stitched_stl.unlink()
    _, resolved_fb, _ = store._resolve_scan_mesh("scan_unrebored")
    assert resolved_fb.resolve() == cleaned_stl.resolve()

    # diagnostics.py has_raw_scan check works and prefers stitched/calibrated ahead of print_ready
    diag_src = (Path(__file__).resolve().parent.parent / "backend" / "cad_agent" / "diagnostics.py").read_text(
        encoding="utf-8"
    )
    assert diag_src.index('"stitched_full_360_mm.stl"') < diag_src.index('"print_ready_cad_mm.stl"')
    assert diag_src.index('"calibrated_part_mm.stl"') < diag_src.index('"print_ready_cad_mm.stl"')
    caps = diagnostics.compute_job_capabilities(
        {"id": "cad_01", "scan_id": "scan_unrebored", "status": "completed"},
        scans_dir=tmp_path,
    )
    assert caps["has_raw_scan"] is True


# ---------------------------------------------------------------------------
# Deliverable 3: Markup location parsing & edit_zones padding (-normal extension)
# ---------------------------------------------------------------------------


def test_markup_location_parsing_and_edit_zones_padding_with_through_feature():
    # MeshKit v2 nested `location` dict with circled_region & surface normal
    callout_v2 = {
        "callout_id": 1,
        "color": "red",
        "center_px": [120, 240],
        "location": {
            "panel": "Top",
            "point": [10.0, 20.0, 30.0],
            "normal": [0.0, 0.0, 1.0],
            "circled_region": [5.0, 15.0, 29.0, 15.0, 25.0, 31.0],
        },
    }
    info = routes._extract_callout_location(callout_v2)
    assert info["panel"] == "Top"
    assert info["point"] == (10.0, 20.0, 30.0)
    assert info["normal"] == (0.0, 0.0, 1.0)
    assert info["circled_region"] == (5.0, 15.0, 29.0, 15.0, 25.0, 31.0)

    # diag = sqrt(10^2 + 10^2 + 2^2) = sqrt(204) ~= 14.283 -> pad = max(6.0, 0.5 * 14.283) ~= 7.14
    zones_cosmetic = routes._compute_edit_zones_from_callouts([callout_v2], "smooth the top ridge")
    assert len(zones_cosmetic) == 1
    z0 = zones_cosmetic[0]
    assert z0["through_feature_extended"] is False
    assert 7.0 <= z0["pad_mm"] <= 7.3
    assert z0["min_xyz"][2] == pytest.approx(29.0 - z0["pad_mm"], abs=0.05)
    assert z0["max_xyz"][2] == pytest.approx(31.0 + z0["pad_mm"], abs=0.05)

    # Through-feature instruction ("add M5 through hole") extends along -normal (i.e. -Z)
    zones_through = routes._compute_edit_zones_from_callouts([callout_v2], "add M5 through hole at red circle")
    assert len(zones_through) == 1
    zt = zones_through[0]
    assert zt["through_feature_extended"] is True
    assert zt["min_xyz"][2] < z0["min_xyz"][2] - 20.0  # Extended deeply along -Z
    assert zt["max_xyz"][2] == pytest.approx(z0["max_xyz"][2], abs=0.05)  # +Z unchanged

    # Point-only legacy top-level fallback uses default pad = 8.0 mm
    callout_legacy = {
        "callout_id": 2,
        "panel": "Front\r\n<inject>\x07" + "X" * 90,
        "model_point_mm": [0.0, 0.0, 10.0],
    }
    zones_legacy = routes._compute_edit_zones_from_callouts([callout_legacy], "fix boss")
    assert len(zones_legacy) == 1
    assert zones_legacy[0]["pad_mm"] == 8.0
    assert zones_legacy[0]["min_xyz"] == [-8.0, -8.0, 2.0]
    assert zones_legacy[0]["max_xyz"] == [8.0, 8.0, 18.0]
    # Control-char & length sanitization on panel
    assert "\r" not in zones_legacy[0]["panel"]
    assert "\n" not in zones_legacy[0]["panel"]
    assert "\x07" not in zones_legacy[0]["panel"]
    assert len(zones_legacy[0]["panel"]) <= 64


# ---------------------------------------------------------------------------
# Deliverable 4: New cad_context flags, SolidCraft Recipe A/B, & Fixed CLI Flags
# ---------------------------------------------------------------------------


def test_new_cad_context_flags_solidcraft_routing_rule_and_fixed_cli_prompt_flags():
    ctx = prompts._normalize_cad_context(
        {
            "rebuild_goal": "exact_replica",
            "feature_flags": [
                "keep_vents_louvers",
                "exclude_attached_hardware",
                "restore_broken_tabs_symmetry",
            ],
        }
    )
    assert ctx is not None
    assert "exclude_attached_hardware" in ctx["feature_flags"]
    assert "restore_broken_tabs_symmetry" in ctx["feature_flags"]
    note_lines = "\n".join(prompts._format_cad_context_note_lines(ctx))
    assert "exclude_attached_hardware" in note_lines
    assert "restore_broken_tabs_symmetry" in note_lines

    # SolidCraft system prompt includes v0.59.0 Geometry Routing Rule & live-verified 4C Recipe A/B tokens
    _, sys_prompt, _ = asyncio.run(prompts._build_direct_cad_system_prompt("solidcraft"))
    for token in (
        "GEOMETRY ROUTING RULE",
        "Recipe A",
        "Recipe B",
        "file.insert_mesh",
        "work/scan_canonical.stl",
        "mesh.section_stack",
        '"body": "RefScan"',
        '"name": "RefScan"',
        "surface.loft",
        "surface.fair",
        "surface.thicken",
        "mesh.reduce",
        "mesh.convert",
        "solid.remove",
        '"bodies": ["RefScan", "ShellSurf"]',
        '"bodies": ["RefScan"]',
    ):
        assert token in sys_prompt, f"Missing SolidCraft prompt token: {token}"
    assert "mesh.import" not in sys_prompt
    assert '"mesh": "RefScan"' not in sys_prompt

    # Fixed CLI flags in runners.py prompt template
    runners_src = (Path(__file__).resolve().parent.parent / "backend" / "cad_agent" / "runners.py").read_text(
        encoding="utf-8"
    )
    assert "review_record {job_dir / 'run' / 'review.json'} --reviewer <name> --verdict pass --findings-json" in runners_src
    assert "write 'spec.json' with prefix 'rebuilt_cad_mm'" in runners_src
    assert "output_prefix" not in runners_src


# ---------------------------------------------------------------------------
# Deliverable 4: Promoted .camera.json SHA-256 Re-pointing
# ---------------------------------------------------------------------------


def test_promote_camera_sidecar_repoints_sha256_and_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runners, "SCANS_DIR", tmp_path)
    sdir = tmp_path / "scan_cam"
    job_dir = sdir / "cad_job" / "cad_99"
    out_dir = sdir / "output"
    job_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    job_stl = _write_box_stl(job_dir / "rebuilt_cad_mm.stl")
    out_stl = out_dir / "rebuilt_cad_mm.stl"
    out_stl.write_bytes(job_stl.read_bytes())

    src_png = job_dir / "rebuilt_cad_mm_views.png"
    dst_png = out_dir / "rebuilt_cad_mm_views.png"
    src_png.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
    dst_png.write_bytes(src_png.read_bytes())

    src_sidecar = Path(f"{src_png}.camera.json")
    src_sidecar.write_text(
        json.dumps(
            {
                "size": [1200, 800],
                "meshes": {
                    "part": {
                        "path": str(job_stl.resolve()),
                        "sha256": "0" * 64,
                    },
                    "cad": {
                        "path": str(job_stl.resolve()),
                        "sha256": "1" * 64,
                    },
                },
                "panels": [{"name": "Top", "box": [0, 0, 400, 400]}],
            }
        ),
        encoding="utf-8",
    )

    promoted_sidecar = runners._promote_camera_sidecar(src_png, dst_png, out_stl)
    assert promoted_sidecar is not None
    assert promoted_sidecar.is_file()
    data = json.loads(promoted_sidecar.read_text(encoding="utf-8"))
    expected_sha = hashlib.sha256(out_stl.read_bytes()).hexdigest()
    for mesh_key in ("part", "cad"):
        rec = data["meshes"][mesh_key]
        assert Path(rec["path"]).resolve() == out_stl.resolve()
        assert rec["sha256"] == expected_sha

    # Symlink rejection: symlinked promoted_stl or symlinked src_sidecar must return None safely
    sym_stl = out_dir / "sym_rebuilt.stl"
    sym_stl.symlink_to(out_stl)
    assert runners._promote_camera_sidecar(src_png, out_dir / "sym_out.png", sym_stl) is None
    sym_png = job_dir / "sym_views.png"
    sym_png.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
    Path(f"{sym_png}.camera.json").symlink_to(src_sidecar)
    assert runners._promote_camera_sidecar(sym_png, out_dir / "sym_out2.png", out_stl) is None


# ---------------------------------------------------------------------------
# Deliverables 2 & 4: Canonical Scan, spec.json Init, Canonical Photo Sheet,
# Tool Loop, Preflight Gate, VLM Review (max 1 retry), & Revision edit_zones
# ---------------------------------------------------------------------------


def test_canonical_scan_spec_init_and_canonical_photo_sheet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runners, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(store, "SCANS_DIR", tmp_path)
    sdir = tmp_path / "scan_canon"
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / "cad_canon"
    out_dir.mkdir(parents=True)
    job_dir.mkdir(parents=True)
    raw_stl = _write_box_stl(out_dir / "calibrated_part_mm.stl")
    (sdir / "session.json").write_text(
        json.dumps({"id": "scan_canon", "metrology": {"calibrated": True}}),
        encoding="utf-8",
    )

    seen_mesh_paths: List[str] = []
    spec_calls: List[Dict[str, Any]] = []

    fake_canonical_mod = types.ModuleType("backend.cad_canonical")

    def fake_prepare_canonical_scan(raw_mesh_path, work_dir, session_data=None):
        canon = Path(work_dir) / "scan_canonical.stl"
        _write_box_stl(canon, (40.0, 30.0, 20.0))
        t_json = Path(work_dir) / "canonical_transform.json"
        t_json.write_text(json.dumps({"tier": "B"}), encoding="utf-8")
        # Track 4A exact keys: canonical_stl_path & transform_json_path
        return {
            "canonical_stl_path": str(canon),
            "transform_json_path": str(t_json),
            "scan_raw_to_canonical_4x4": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            "canonical_to_scan_raw_4x4": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            "leveling_applied": True,
            "tier": "B",
        }

    fake_canonical_mod.prepare_canonical_scan = fake_prepare_canonical_scan  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.cad_canonical", fake_canonical_mod)

    fake_spec_mod = types.ModuleType("backend.cad_agent.spec_builder")

    def fake_build_spec(*, job_dir, canonical_mesh_path, scale_calibrated=False, **_rest):
        spec_calls.append({
            "job_dir": job_dir,
            "canonical_mesh_path": canonical_mesh_path,
            "scale_calibrated": scale_calibrated,
        })
        (Path(job_dir) / "spec.json").write_text(json.dumps({"prefix": "rebuilt_cad_mm"}), encoding="utf-8")
        (Path(job_dir) / "run").mkdir(parents=True, exist_ok=True)
        return {"ok": True}

    fake_spec_mod.build_and_write_job_spec = fake_build_spec  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.cad_agent.spec_builder", fake_spec_mod)

    orig_inspect = runners.inspect_scan_mesh

    def spy_inspect(p: str):
        seen_mesh_paths.append(p)
        return orig_inspect(p)

    monkeypatch.setattr(runners, "inspect_scan_mesh", spy_inspect)

    res = runners._run_deterministic_analysis_sync(
        "scan_canon",
        sdir,
        raw_stl,
        part_name="Bracket",
        job_dir=job_dir,
    )
    assert res["canonical_scan"]["available"] is True
    assert res["canonical_scan"]["leveling_applied"] is True
    assert res["canonical_scan"]["transform_json"] is not None
    assert Path(seen_mesh_paths[0]).name == "scan_canonical.stl"
    assert (job_dir / "spec.json").is_file()
    assert len(spec_calls) == 1
    assert Path(spec_calls[0]["canonical_mesh_path"]).name == "scan_canonical.stl"
    assert spec_calls[0]["scale_calibrated"] is True

    # Test Track 4A canonical photo sheet path: build_scan_photo_sheet is 2-arg alias for render_scan_photo_sheet!
    import backend.cad_vision as cv_mod

    def fake_select_photos(sdir_arg, session_data, count=8, canonical_transform_4x4=None):
        assert canonical_transform_4x4 is not None
        return [
            {"label": "Front", "canonical_aligned": True},
            {"label": "Right", "canonical_aligned": True},
        ]

    def fake_render_sheet(selected_arg, out_png):
        assert isinstance(selected_arg, list) and len(selected_arg) == 2
        Path(out_png).write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return Path(out_png)

    monkeypatch.setattr(cv_mod, "select_scan_photos", fake_select_photos, raising=False)
    monkeypatch.setattr(cv_mod, "render_scan_photo_sheet", fake_render_sheet)
    monkeypatch.setattr(cv_mod, "build_scan_photo_sheet", fake_render_sheet, raising=False)
    sheet_p, selected, aligned = runners._build_scan_photo_sheet_with_meta(
        sdir,
        job_dir,
        8,
        canonical_transform_4x4=res["canonical_scan"]["scan_raw_to_canonical_4x4"],
    )
    assert sheet_p is not None and sheet_p.is_file()
    assert len(selected) == 2
    assert aligned is True


def test_direct_tool_loop_vlm_retry_preflight_gate_and_revision_edit_zones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(runners, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(store, "SCANS_DIR", tmp_path)
    sdir = tmp_path / "scan_direct"
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / "cad_direct"
    out_dir.mkdir(parents=True)
    job_dir.mkdir(parents=True)
    raw_stl = _write_box_stl(out_dir / "calibrated_part_mm.stl")
    (sdir / "session.json").write_text(
        json.dumps({"id": "scan_direct", "metrology": {"calibrated": True}}),
        encoding="utf-8",
    )

    # 1) Tool loop forwarding in _invoke_ai_with_usage (forwards when supported, skips when mock lacks kwargs)
    captured_tool_kwargs: List[Dict[str, Any]] = []

    async def fake_provider_with_tools(**kwargs):
        captured_tool_kwargs.append(dict(kwargs))
        return '```json\n{"commands": []}\n```'

    monkeypatch.setattr(runners, "_call_ai_provider_for_cad_script", fake_provider_with_tools)
    dummy_job: Dict[str, Any] = {"log": []}
    asyncio.run(
        runners._invoke_ai_with_usage(
            dummy_job,
            provider_id="gemini",
            model="gemini-2.5-pro",
            base_url="",
            api_key="k",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda name, args: {"ok": True},
            tool_schemas=[{"name": "measure"}],
            max_tool_rounds=6,
        )
    )
    assert captured_tool_kwargs[-1]["max_tool_rounds"] == 6
    assert callable(captured_tool_kwargs[-1]["tool_executor"])
    assert captured_tool_kwargs[-1]["tool_schemas"] == [{"name": "measure"}]

    async def fake_legacy_provider(
        *, provider_id, model, base_url, api_key, system_prompt, user_prompt, image_paths=None, brief_thinking=False
    ):
        return "legacy_ok"

    monkeypatch.setattr(runners, "_call_ai_provider_for_cad_script", fake_legacy_provider)
    out_legacy = asyncio.run(
        runners._invoke_ai_with_usage(
            dummy_job,
            provider_id="gemini",
            model="gemini-2.5-pro",
            base_url="",
            api_key="k",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda n, a: {},
            tool_schemas=[],
            max_tool_rounds=6,
        )
    )
    assert out_legacy == "legacy_ok"

    # 2) Preflight promotion gate blocking promotion when passed=False (exact 4B schema) & forwarding spec_path/cad_context/output_scale
    gate_calls: List[Dict[str, Any]] = []
    fake_spec_mod = types.ModuleType("backend.cad_agent.spec_builder")
    spec_json_file = job_dir / "spec.json"
    spec_json_file.write_text(json.dumps({"prefix": "rebuilt_cad_mm"}), encoding="utf-8")

    def fake_eval_gate(rebuilt_stl, *, spec_path=None, cad_context=None, output_scale=1.0, enable_bambu_slice=False, **_rest):
        gate_calls.append({
            "spec_path": spec_path,
            "cad_context": cad_context,
            "output_scale": output_scale,
            "enable_bambu_slice": enable_bambu_slice,
        })
        return {"passed": False, "blocking": ["thin wall 0.4 mm < 0.8 mm"]}

    fake_spec_mod.evaluate_meshkit_promotion_gate = fake_eval_gate  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.cad_agent.spec_builder", fake_spec_mod)

    cand_stl = _write_box_stl(job_dir / "rebuilt_cad_mm.stl")
    fin_job: Dict[str, Any] = {
        "id": "cad_direct",
        "scan_id": "scan_direct",
        "part_name": "Box",
        "cad_adapter": "solidcraft",
        "cad_context": {"rebuild_goal": "exact_replica"},
        "output_scale": 1.0,
        "enable_bambu_slice": True,
        "require_review": False,
        "artifacts": [],
        "log": [],
    }
    asyncio.run(
        runners._finalize_rebuilt_cad_job(
            job=fin_job,
            job_id="cad_direct",
            scan_id="scan_direct",
            sdir=sdir,
            out_dir=out_dir,
            job_dir=job_dir,
            mesh_path=raw_stl,
            rebuilt_stl=cand_stl,
            part_name="Box",
            cad_adapter="solidcraft",
            label="Test",
        )
    )
    assert gate_calls and gate_calls[0]["enable_bambu_slice"] is True
    assert gate_calls[0]["spec_path"] == spec_json_file.resolve()
    assert gate_calls[0]["cad_context"] == {"rebuild_goal": "exact_replica"}
    assert gate_calls[0]["output_scale"] == pytest.approx(1.0)
    assert fin_job["promoted"] is False
    assert fin_job["status"] == "failed"
    assert "thin wall" in fin_job["error"]

    # 3) Revision ranking via outside_edit_zones_p99_mm + max_tool_rounds=4 + exact 4B (specs, executor) tuple order
    fake_spec_mod.evaluate_meshkit_promotion_gate = lambda *_a, **_kw: {"passed": True, "blocking": []}  # type: ignore[attr-defined]

    import backend.cad_agent.providers as providers_mod

    bundle_calls: List[Dict[str, Any]] = []

    def fake_4b_tool_bundle(*, canonical_mesh_path, work_dir):
        bundle_calls.append({"canonical_mesh_path": canonical_mesh_path, "work_dir": work_dir})
        # Exact 4B tuple order: (specs, _tool_executor)
        return ([{"name": "inspect_scan_mesh"}], lambda n, a: {"ok": True})

    monkeypatch.setattr(providers_mod, "build_direct_cad_tool_bundle", fake_4b_tool_bundle, raising=False)
    exec_fn, specs_list = runners._maybe_build_direct_cad_tool_bundle(
        job_dir=job_dir, eval_scan=raw_stl, cad_adapter="solidcraft"
    )
    assert callable(exec_fn)
    assert specs_list == [{"name": "inspect_scan_mesh"}]
    assert bundle_calls[-1]["canonical_mesh_path"] == raw_stl
    assert bundle_calls[-1]["work_dir"] == job_dir
    rev_tool_rounds: List[int] = []
    rev_call_idx = {"n": 0}

    async def fake_rev_ai(**kwargs):
        rev_call_idx["n"] += 1
        if "max_tool_rounds" in kwargs:
            rev_tool_rounds.append(kwargs["max_tool_rounds"])
        return f'```json\n{{"commands": [{{"command": "parameters.add", "params": {{"name": "r", "value": {rev_call_idx["n"]}}}}}]}}\n```'

    monkeypatch.setattr(runners, "_call_ai_provider_for_cad_script", fake_rev_ai)

    def fake_exec_cad(adapter, script, out_dir_arg, output_stl_name="rebuilt_cad_mm.stl", **_kw):
        p = _write_box_stl(Path(out_dir_arg) / output_stl_name)
        return {"output_stl": str(p)}

    monkeypatch.setattr(runners, "execute_cad_script", fake_exec_cad)

    compare_idx = {"n": 0}
    seen_edit_zones: List[Any] = []

    def fake_compare(scan_p, cad_p, expected_scale=1.0, edit_zones=None):
        seen_edit_zones.append(edit_zones)
        compare_idx["n"] += 1
        # Call 1 = baseline stashed_stl (outside_p99=0.40); Call 2 = attempt 1 (global p95=4.0 due to hole edit,
        # but outside_edit_zones_p99_mm=0.38 <= limit 0.55 -> PASSES immediately!)
        if compare_idx["n"] == 1:
            return {"p95_mm": 0.35, "median_mm": 0.12, "max_mm": 0.5, "grade": "PASS", "outside_edit_zones_p99_mm": 0.40}
        return {"p95_mm": 4.2, "median_mm": 0.15, "max_mm": 8.0, "grade": "FAIL", "outside_edit_zones_p99_mm": 0.38}

    monkeypatch.setattr(runners, "compare_cad_to_scan", fake_compare)
    monkeypatch.setattr(runners, "render_scan_vs_cad", lambda *_a, **_kw: None)
    monkeypatch.setattr(runners, "describe_mismatch", lambda *_a, **_kw: "mismatch")

    stashed = _write_box_stl(job_dir / "stashed_prev.stl")
    rev_job: Dict[str, Any] = {
        "id": "cad_rev1",
        "scan_id": "scan_direct",
        "part_name": "Box",
        "cad_adapter": "solidcraft",
        "require_review": False,
        "artifacts": [],
        "log": [],
        "analysis": {"features": {"circular_features": []}},
    }
    rev_job_dir = sdir / "cad_job" / "cad_rev1"
    rev_job_dir.mkdir(parents=True, exist_ok=True)
    runners._JOBS["cad_rev1"] = rev_job
    try:
        edit_zones = [{"callout_id": 1, "min_mm": [0, 0, 0], "max_mm": [15, 15, 15], "pad_mm": 8.0}]
        asyncio.run(
            runners._run_direct_model_revision_job(
                job_id="cad_rev1",
                scan_id="scan_direct",
                sdir=sdir,
                mesh_path=raw_stl,
                ai_provider="gemini",
                model="gemini-2.5-pro",
                base_url="",
                api_key="k",
                cad_adapter="solidcraft",
                cad_settings={},
                revision_num=1,
                change_prompt="add through hole",
                stashed_stl=stashed,
                max_attempts=3,
                edit_zones=edit_zones,
            )
        )
        assert rev_tool_rounds == [4]
        assert rev_call_idx["n"] == 1  # Early exit because outside_edit_zones_p99_mm=0.38 <= 0.55!
        assert any(z == edit_zones for z in seen_edit_zones)
        assert rev_job["promoted"] is True
        assert rev_job["status"] == "completed"
    finally:
        runners._JOBS.pop("cad_rev1", None)

    # 4) Isolated VLM review helper forwards exact 4B image_paths/metrics_summary/revision_instructions
    vlm_calls: List[Dict[str, Any]] = []
    fake_vlm_mod = types.ModuleType("backend.cad_agent.vlm_judge")
    dummy_views = job_dir / "rebuilt_cad_mm_views.png"
    dummy_views.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    async def fake_vlm_review(*, image_paths, metrics_summary, revision_instructions="", **_rest):
        vlm_calls.append({
            "image_paths": image_paths,
            "metrics_summary": metrics_summary,
            "revision_instructions": revision_instructions,
        })
        return {"verdict": "fail", "blocking_or_major_defects": ["missing boss on top face"]}

    fake_vlm_mod.run_isolated_vlm_review = fake_vlm_review  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.cad_agent.vlm_judge", fake_vlm_mod)
    fin_job["revision_instructions"] = "keep top boss"
    vlm_out = asyncio.run(
        runners._maybe_run_isolated_vlm_review(
            job_dir=job_dir,
            rebuilt_stl=cand_stl,
            eval_scan=raw_stl,
            cad_views_png=dummy_views,
            cmp_png=None,
            job=fin_job,
            provider_id="gemini",
            model="gemini-2.5-pro",
            base_url="",
            api_key="k",
        )
    )
    assert vlm_out == {"verdict": "fail", "blocking_or_major_defects": ["missing boss on top face"]}
    assert vlm_calls[0]["image_paths"] == [dummy_views]
    assert vlm_calls[0]["revision_instructions"] == "keep top boss"
    assert set(vlm_calls[0]["metrics_summary"].keys()) == {"deviation", "qa", "preflight_gate"}

    # 5) auth_matrix stays 100% covered (0 missing, 0 orphans)
    total, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert total >= 120
    assert missing == []
    assert orphans == []


def test_direct_initial_run_vlm_at_most_one_retry_no_gain_escalation_and_aligned_photo_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(runners, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(store, "SCANS_DIR", tmp_path)
    sdir = tmp_path / "scan_vlm_e2e"
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True)
    raw_stl = _write_box_stl(out_dir / "calibrated_part_mm.stl")
    (sdir / "session.json").write_text(
        json.dumps({"id": "scan_vlm_e2e", "metrology": {"calibrated": True}, "frames": []}),
        encoding="utf-8",
    )

    # Canonical scan mock + canonical-aligned photo sheet mock
    fake_canonical_mod = types.ModuleType("backend.cad_canonical")

    def fake_prepare(raw_p, work_dir, session_data=None):
        c_stl = _write_box_stl(Path(work_dir) / "scan_canonical.stl")
        return {
            "canonical_stl_path": str(c_stl),
            "scan_raw_to_canonical_4x4": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            "leveling_applied": True,
            "tier": "A",
        }

    fake_canonical_mod.prepare_canonical_scan = fake_prepare  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.cad_canonical", fake_canonical_mod)

    import backend.cad_vision as cv_mod

    monkeypatch.setattr(
        cv_mod,
        "select_scan_photos",
        lambda _sdir, _sdata, count=8, canonical_transform_4x4=None: [{"label": "Front", "canonical_aligned": True}],
        raising=False,
    )
    monkeypatch.setattr(
        cv_mod,
        "render_scan_photo_sheet",
        lambda _sel, out_png: (Path(out_png).write_bytes(b"\x89PNG\r\n\x1a\nfake"), Path(out_png))[1],
    )

    import backend.cad_agent.providers as providers_mod

    monkeypatch.setattr(
        providers_mod,
        "build_direct_cad_tool_bundle",
        lambda *, canonical_mesh_path, work_dir: ([{"name": "inspect_scan_mesh"}], lambda n, a: {"ok": True}),
        raising=False,
    )

    fake_spec_mod = types.ModuleType("backend.cad_agent.spec_builder")
    fake_spec_mod.build_and_write_job_spec = lambda *, job_dir, canonical_mesh_path, scale_calibrated=False, **_r: {"ok": True}  # type: ignore[attr-defined]
    fake_spec_mod.evaluate_meshkit_promotion_gate = lambda *_a, **_kw: {"passed": True, "blocking": []}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.cad_agent.spec_builder", fake_spec_mod)

    vlm_calls = {"n": 0}
    fake_vlm_mod = types.ModuleType("backend.cad_agent.vlm_judge")

    async def always_fail_vlm(*, image_paths, metrics_summary, revision_instructions="", **_rest):
        vlm_calls["n"] += 1
        return {"verdict": "fail", "blocking_or_major_defects": ["top chamfer too sharp " + ("Z" * 6000)]}

    fake_vlm_mod.run_isolated_vlm_review = always_fail_vlm  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.cad_agent.vlm_judge", fake_vlm_mod)

    ai_calls: List[Dict[str, Any]] = []

    async def fake_ai(**kwargs):
        ai_calls.append(dict(kwargs))
        return '```json\n{"commands": [{"command": "parameters.add", "params": {"name": "w", "value": 40}}]}\n```'

    monkeypatch.setattr(runners, "_provider_adapter_compatibility", lambda *_a, **_kw: (True, ""))
    monkeypatch.setattr(runners, "is_cad_code_exec_enabled", lambda: True)
    monkeypatch.setattr(runners, "_call_ai_provider_for_cad_script", fake_ai)
    monkeypatch.setattr(
        runners,
        "execute_cad_script",
        lambda adapter, script, out_d, output_stl_name="rebuilt_cad_mm.stl", **_kw: {
            "output_stl": str(_write_box_stl(Path(out_d) / output_stl_name))
        },
    )
    # Keep P95 constant (3.0 mm, WARN) across attempts so no_gain_streak hits 2 and logs escalation
    monkeypatch.setattr(
        runners,
        "compare_cad_to_scan",
        lambda *_a, **_kw: {"p95_mm": 3.0, "median_mm": 1.0, "max_mm": 4.0, "grade": "WARN"},
    )
    monkeypatch.setattr(runners, "render_scan_vs_cad", lambda *_a, **_kw: None)
    monkeypatch.setattr(runners, "describe_mismatch", lambda *_a, **_kw: "mismatch")
    monkeypatch.setattr(runners, "_render_cad_corners_sheet", lambda stl, out_p: bool(Path(out_p).write_bytes(b"\x89PNG\r\n\x1a\nfake")))
    monkeypatch.setattr(runners, "render_comparison_views", lambda *_a, out_png=None, **_kw: {"width": 100, "height": 100, "views": []})

    job_id = "cad_vlm_e2e"
    job: Dict[str, Any] = {
        "id": job_id,
        "scan_id": "scan_vlm_e2e",
        "part_name": "TestPart",
        "cad_adapter": "solidcraft",
        "require_review": False,
        "artifacts": [],
        "log": [],
    }
    runners._JOBS[job_id] = job
    try:
        asyncio.run(
            runners._run_cad_agent_job(
                job_id,
                "scan_vlm_e2e",
                sdir,
                raw_stl,
                part_name="TestPart",
                material="PETG",
                notes="",
                real_measurement_mm="",
                ai_provider="gemini",
                model="gemini-2.5-pro",
                base_url="",
                api_key="k",
                cad_adapter="solidcraft",
                cad_settings={},
                require_review=False,
                include_scan_photos=True,
                scan_photo_count=4,
                max_attempts=3,
            )
        )
        # Initial attempts used max_tool_rounds=6, VLM retry used max_tool_rounds=4 (and ran at most 1 retry -> 2 VLM reviews total)
        assert ai_calls[0]["max_tool_rounds"] == 6
        assert vlm_calls["n"] == 2
        assert job.get("vlm_retry_used") is True
        # VLM retry findings text was bounded to <= 4000 chars
        assert "Z" * 4500 not in ai_calls[-1]["user_prompt"]
        assert any("no_gain_streak=2" in line for line in job["log"])
        # Stale turntable mismatch disclaimer removed when canonical_aligned=True
        handoff_txt = (out_dir / "agent_handoff.md").read_text(encoding="utf-8")
        assert "sides of the turntable and may not match" not in handoff_txt
        assert "aligned to the canonical CAD axes" in handoff_txt
    finally:
        runners._JOBS.pop(job_id, None)
