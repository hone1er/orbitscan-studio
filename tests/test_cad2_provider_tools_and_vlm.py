# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 4 Track 4B tests: spec_builder, providers tool loops/security, and isolated vlm_judge."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
from typing import Any, Callable, Dict, List

import httpx
import pytest
import trimesh
from PIL import Image

from backend.cad_agent import providers, spec_builder, vlm_judge
from meshkit import align_compare, solidcraft_bridge, tools as meshkit_tools
from meshkit.evidence import file_record
from meshkit.ledger import append_event
from meshkit.spec import SPEC_FIELDS, load_spec, validate_spec


def _make_box_stl(path: Path, extents: tuple[float, float, float] = (40.0, 30.0, 20.0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    box = trimesh.creation.box(extents=extents)
    box.export(str(path), file_type="stl")
    return path


def _make_minimal_png(path: Path, size: tuple[int, int] = (8, 8)) -> tuple[Path, bytes]:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color=(40, 120, 200))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    raw = buf.getvalue()
    path.write_bytes(raw)
    return path, raw


def _make_mock_client_factory(
    handler: Callable[[httpx.Request], httpx.Response],
) -> Callable[..., httpx.AsyncClient]:
    transport = httpx.MockTransport(handler)

    def _factory(**kwargs: Any) -> httpx.AsyncClient:
        kwargs.pop("follow_redirects", None)
        return httpx.AsyncClient(transport=transport, follow_redirects=False, **kwargs)

    return _factory


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# 1. spec_builder.py — build_and_write_job_spec & meshkit.spec compliance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rebuild_goal",
    ["functional_replacement", "exact_replica", "fit_dummy", None],
)
@pytest.mark.parametrize("material", ["PLA", "PETG", "ABS", "TPU"])
@pytest.mark.parametrize("output_scale", [1.0, 0.5])
def test_build_and_write_job_spec_valid_keys_and_min_wall(
    tmp_path: Path,
    rebuild_goal: str | None,
    material: str,
    output_scale: float,
) -> None:
    job_dir = tmp_path / "job"
    mesh_path = _make_box_stl(job_dir / "input_scan.stl")
    cad_context: Dict[str, Any] = {}
    if rebuild_goal is not None:
        cad_context["rebuild_goal"] = rebuild_goal

    out = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="bracket_v1",
        canonical_mesh_path=mesh_path,
        material=material,
        scale_confirmed=True,
        output_scale=output_scale,
        cad_context=cad_context,
    )

    spec_path = Path(out["spec_path"])
    run_dir = Path(out["run_dir"])
    spec = out["spec"]

    assert spec_path == job_dir / "spec.json"
    assert spec_path.is_file()
    assert (run_dir / "ledger.jsonl").is_file()

    # Only valid meshkit.spec.SPEC_FIELDS keys are allowed; explicitly forbid legacy keys
    assert set(spec.keys()).issubset(set(SPEC_FIELDS.keys()))
    raw_disk = json.loads(spec_path.read_text(encoding="utf-8"))
    assert set(raw_disk.keys()).issubset(set(SPEC_FIELDS.keys()))
    for forbidden_key in ("schema_version", "name", "kind", "print", "fit"):
        assert forbidden_key not in spec
        assert forbidden_key not in raw_disk

    # Must validate and reload cleanly
    revalidated = validate_spec(spec)
    reloaded = load_spec(spec_path)
    assert revalidated["material"]["part"] == material
    assert reloaded["material"]["part"] == material

    # min_wall_mm policy
    expected_min_wall = 0.8 if (output_scale == 0.5 or rebuild_goal == "exact_replica") else 1.6
    assert spec["min_wall_mm"] == pytest.approx(expected_min_wall)


@pytest.mark.parametrize(
    ("scale_confirmed", "scale_calibrated", "expected_status", "expected_source"),
    [
        (True, False, "confirmed", "user_confirmed_scale"),
        (False, True, "aruco_only", "aruco_calibrated_scan (ArUco mat calibration only; not yet confirmed with physical calipers)"),
        (True, True, "confirmed", "user_confirmed_scale"),
        (False, False, "unconfirmed", None),
    ],
)
def test_build_and_write_job_spec_scale_status(
    tmp_path: Path,
    scale_confirmed: bool,
    scale_calibrated: bool,
    expected_status: str,
    expected_source: str | None,
) -> None:
    job_dir = tmp_path / "job"
    mesh_path = _make_box_stl(job_dir / "scan.stl", extents=(50.0, 30.0, 20.0))

    out = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="scale_test_part",
        canonical_mesh_path=mesh_path,
        scale_confirmed=scale_confirmed,
        scale_calibrated=scale_calibrated,
    )
    scale = out["spec"]["scale"]
    assert scale["status"] == expected_status
    if expected_status in ("confirmed", "aruco_only"):
        assert scale["real_mm"] > 0.0
        assert scale["scan_mm"] > 0.0
        assert scale["source"] == expected_source
    else:
        assert isinstance(scale.get("reason"), str) and scale["reason"].strip()


def test_build_and_write_job_spec_critical_measurements_and_dedup(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    mesh_path = _make_box_stl(job_dir / "scan.stl")
    cad_context = {
        "rebuild_goal": "functional_replacement",
        "critical_measurements": [
            {"feature": "overall_width_x", "mm": 40.0},
            {"feature": "overall_width_x", "mm": 41.0},
            {"name": "mount_span", "value_mm": 30.0, "extent_axis": "Y"},
            {"feature": "bolt_bore_d", "mm": 6.2},
            {"feature": "ignored_zero", "mm": 0.0},
            {"feature": "ignored_bool", "mm": True},
        ],
    }

    out = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="measured_bracket",
        canonical_mesh_path=mesh_path,
        scale_confirmed=True,
        cad_context=cad_context,
    )
    dims = out["spec"]["dimensions"]
    assert len(dims) == 4

    assert dims[0] == {
        "name": "overall_width_x",
        "value_mm": 40.0,
        "tag": "measured",
        "source": "cad_context.critical_measurements[0]",
        "critical": True,
        "tolerance_mm": 0.5,
        "extent_axis": "x",
    }
    assert dims[1]["name"] == "overall_width_x (2)"
    assert dims[1]["value_mm"] == 41.0
    assert dims[1]["tag"] == "measured"
    assert dims[1]["source"] == "cad_context.critical_measurements[1]"
    assert dims[1]["critical"] is True
    assert dims[1]["tolerance_mm"] == 0.5
    assert dims[1]["extent_axis"] == "x"

    assert dims[2]["name"] == "mount_span"
    assert dims[2]["value_mm"] == 30.0
    assert dims[2]["extent_axis"] == "y"

    assert dims[3]["name"] == "bolt_bore_d"
    assert dims[3]["value_mm"] == 6.2
    assert "extent_axis" not in dims[3]

    # Confirmed scale should reuse first measured dimension
    assert out["spec"]["scale"]["feature"] == "overall_width_x"
    assert out["spec"]["scale"]["real_mm"] == 40.0


def test_build_and_write_job_spec_idempotent_ledger_preserved(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    mesh_path = _make_box_stl(job_dir / "scan.stl")

    first = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="idemp_part",
        canonical_mesh_path=mesh_path,
        material="PETG",
        scale_confirmed=False,
    )
    ledger_path = Path(first["run_dir"]) / "ledger.jsonl"
    first_lines = _read_jsonl(ledger_path)
    assert len(first_lines) >= 1

    append_event(
        first["run_dir"],
        {"event": "note", "message": "existing-history-marker"},
    )
    mid_lines = _read_jsonl(ledger_path)
    assert len(mid_lines) == len(first_lines) + 1

    second = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="idemp_part",
        canonical_mesh_path=mesh_path,
        material="PLA",
        scale_confirmed=True,
    )
    after_lines = _read_jsonl(Path(second["run_dir"]) / "ledger.jsonl")
    assert len(after_lines) >= len(mid_lines)
    assert any(ev.get("message") == "existing-history-marker" for ev in after_lines)
    assert second["spec"]["material"]["part"] == "PLA"
    assert second["spec"]["scale"]["status"] == "confirmed"


# ---------------------------------------------------------------------------
# 2. spec_builder.py — evaluate_meshkit_promotion_gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("enable_bambu_slice", [False, True])
def test_promotion_gate_real_box_passes_and_bambu_skips_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enable_bambu_slice: bool,
) -> None:
    job_dir = tmp_path / "job"
    stl_path = _make_box_stl(job_dir / "rebuilt_cad_mm.stl", extents=(40.0, 30.0, 20.0))
    spec_out = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="rebuilt_box",
        canonical_mesh_path=stl_path,
        material="PETG",
        scale_confirmed=True,
        cad_context={"rebuild_goal": "functional_replacement"},
    )
    monkeypatch.setattr(spec_builder, "_find_bambu_studio_bin", lambda: None)

    gate = spec_builder.evaluate_meshkit_promotion_gate(
        stl_path,
        spec_path=spec_out["spec_path"],
        run_dir=spec_out["run_dir"],
        cad_context={"rebuild_goal": "functional_replacement"},
        output_scale=1.0,
        enable_bambu_slice=enable_bambu_slice,
    )
    assert gate["passed"] is True
    assert gate["blocking"] == []
    assert gate["slicer"]["status"] == "skipped"


@pytest.mark.parametrize(
    ("case_label", "mock_preflight"),
    [
        (
            "non_watertight",
            {"passed": False, "blocking": ["Mesh is not watertight (12 boundary edges)."], "warnings": []},
        ),
        (
            "inconsistent_winding",
            {"passed": False, "blocking": ["Mesh has inconsistent winding order."], "warnings": []},
        ),
        (
            "weld_sliver_1e4",
            {"passed": False, "blocking": ["Vertex weld 1e-4 mm produced degenerate slivers."], "warnings": []},
        ),
        (
            "weld_self_intersection_1e3",
            {"passed": False, "blocking": ["Vertex weld 1e-3 mm revealed self-intersections."], "warnings": []},
        ),
        (
            "knife_fold",
            {"passed": False, "blocking": ["Detected 4 knife-fold edges > 150 deg."], "warnings": []},
        ),
        (
            "stray_disconnected_bodies",
            {"passed": False, "blocking": ["Expected 1 body, found 3 stray disconnected bodies."], "warnings": []},
        ),
        (
            "wall_below_0_8_blocking_msg",
            {
                "passed": False,
                "blocking": ["Thin wall detected: thinnest 0.60 mm is below min_wall_mm 1.6."],
                "warnings": [],
                "wall_thickness": {"measured_min_mm": 0.60},
            },
        ),
        (
            "wall_below_0_8_structured_only",
            {
                "passed": True,
                "blocking": [],
                "warnings": [],
                "wall_thickness": {"thin_regions": [{"min_mm": 0.60}]},
            },
        ),
    ],
)
def test_promotion_gate_hard_blocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_label: str,
    mock_preflight: Dict[str, Any],
) -> None:
    stl_path = _make_box_stl(tmp_path / f"{case_label}.stl")
    monkeypatch.setattr(meshkit_tools, "qa_preflight", lambda *_a, **_kw: dict(mock_preflight))

    gate = spec_builder.evaluate_meshkit_promotion_gate(
        stl_path,
        cad_context={"rebuild_goal": "functional_replacement"},
        output_scale=1.0,
        enable_bambu_slice=False,
    )
    assert gate["passed"] is False, f"Expected hard-block for {case_label}, got {gate}"
    assert len(gate["blocking"]) >= 1


def test_promotion_gate_hard_blocks_critical_extent_axis_tolerance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_dir = tmp_path / "job"
    stl_path = _make_box_stl(job_dir / "rebuilt.stl", extents=(40.0, 30.0, 20.0))
    spec_out = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="extent_fail_part",
        canonical_mesh_path=stl_path,
        scale_confirmed=True,
        cad_context={
            "rebuild_goal": "functional_replacement",
            "critical_measurements": [
                {"feature": "overall_width_x", "mm": 40.0, "tolerance_mm": 0.5},
            ],
        },
    )
    monkeypatch.setattr(
        meshkit_tools,
        "qa_preflight",
        lambda *_a, **_kw: {
            "passed": True,
            "blocking": [],
            "warnings": [],
            "extents_mm": [42.0, 30.0, 20.0],
        },
    )

    gate = spec_builder.evaluate_meshkit_promotion_gate(
        stl_path,
        spec_path=spec_out["spec_path"],
        run_dir=spec_out["run_dir"],
        cad_context={"rebuild_goal": "functional_replacement"},
        output_scale=1.0,
        enable_bambu_slice=False,
    )
    assert gate["passed"] is False
    assert gate["fit"]["status"] == "extent_only"
    assert gate["fit"]["passed"] is False
    assert any("overall_width_x" in msg for msg in gate["blocking"])


@pytest.mark.parametrize(
    ("case_label", "rebuild_goal", "output_scale", "mock_preflight"),
    [
        (
            "functional_wall_1_2_msg_downgrade",
            "functional_replacement",
            1.0,
            {
                "passed": False,
                "blocking": ["Thin wall detected: thinnest 1.20 mm is below min_wall_mm 1.6."],
                "warnings": [],
                "wall_thickness": {"measured_min_mm": 1.20},
            },
        ),
        (
            "functional_wall_1_2_structured",
            "functional_replacement",
            1.0,
            {
                "passed": True,
                "blocking": [],
                "warnings": [],
                "wall_thickness": {"measured_min_mm": 1.20},
            },
        ),
        (
            "exact_replica_thin_0_55",
            "exact_replica",
            1.0,
            {
                "passed": False,
                "blocking": ["Thin wall detected: thinnest 0.55 mm."],
                "warnings": [],
                "wall_thickness": {"measured_min_mm": 0.55},
            },
        ),
        (
            "scaled_down_0_5_thin_0_55",
            "functional_replacement",
            0.5,
            {
                "passed": False,
                "blocking": ["Thin wall detected: thinnest 0.55 mm."],
                "warnings": [],
                "wall_thickness": {"measured_min_mm": 0.55},
            },
        ),
        (
            "smooth_surfaces_banding",
            "functional_replacement",
            1.0,
            {
                "passed": False,
                "blocking": ["banding: max facet step 18.2 deg exceeds smooth_surfaces limit."],
                "warnings": [],
            },
        ),
        (
            "sharp_edges_warning",
            "functional_replacement",
            1.0,
            {
                "passed": True,
                "blocking": [],
                "warnings": ["sharp_edges: 2 knife edges under 53 deg."],
            },
        ),
        (
            "slits_warning",
            "functional_replacement",
            1.0,
            {
                "passed": True,
                "blocking": [],
                "warnings": ["slits: hairline slit under 0.01 mm."],
            },
        ),
        (
            "dfam_overhangs_warn_only",
            "functional_replacement",
            1.0,
            {
                "passed": True,
                "blocking": [],
                "warnings": [],
                "dfam": {"overhang_fraction": 0.14, "needs_supports": True},
            },
        ),
    ],
)
def test_promotion_gate_warn_only_still_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_label: str,
    rebuild_goal: str,
    output_scale: float,
    mock_preflight: Dict[str, Any],
) -> None:
    stl_path = _make_box_stl(tmp_path / f"{case_label}.stl")
    monkeypatch.setattr(meshkit_tools, "qa_preflight", lambda *_a, **_kw: dict(mock_preflight))

    gate = spec_builder.evaluate_meshkit_promotion_gate(
        stl_path,
        cad_context={"rebuild_goal": rebuild_goal},
        output_scale=output_scale,
        enable_bambu_slice=False,
    )
    assert gate["passed"] is True, f"Expected warn-only pass for {case_label}, got {gate}"
    assert gate["blocking"] == []
    assert len(gate["warnings"]) >= 1


# ---------------------------------------------------------------------------
# 3. providers.py — Bounded multi-round tool loops & Ollama fallback
# ---------------------------------------------------------------------------


def _sample_tool_schemas() -> List[Dict[str, Any]]:
    return [
        {
            "name": "slice_cross_sections",
            "description": "Slice mesh cross sections.",
            "parameters": {
                "type": "object",
                "properties": {"axis": {"type": "string"}},
                "required": [],
            },
        }
    ]


def test_provider_anthropic_multi_round_tool_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_seen: List[Dict[str, Any]] = []
    tool_calls_seen: List[tuple[str, Dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if len(requests_seen) == 1:
            return httpx.Response(
                200,
                json={
                    "stop_reason": "tool_use",
                    "usage": {"input_tokens": 100, "output_tokens": 30},
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_01",
                            "name": "slice_cross_sections",
                            "input": {"axis": "z"},
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 150, "output_tokens": 45},
                "content": [{"type": "text", "text": "cube([40, 30, 20]);"}],
            },
        )

    def executor(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        tool_calls_seen.append((name, args))
        return {"ok": True, "width_mm": 40.0}

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id="anthropic",
            model="claude-sonnet-5-6",
            base_url="https://api.anthropic.com",
            api_key="dummy-anthropic-key-01",
            system_prompt="You are a CAD builder.",
            user_prompt="Build the bracket.",
            tool_executor=executor,
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=3,
        )
    )

    assert result == "cube([40, 30, 20]);"
    assert tool_calls_seen == [("slice_cross_sections", {"axis": "z"})]
    assert len(requests_seen) == 2
    assert "tools" in requests_seen[0]
    assert "tools" in requests_seen[1]
    round1_user_blocks = requests_seen[1]["messages"][-1]["content"]
    assert round1_user_blocks[0]["type"] == "tool_result"
    assert round1_user_blocks[0]["tool_use_id"] == "toolu_01"
    assert json.loads(round1_user_blocks[0]["content"])["width_mm"] == 40.0


def test_provider_anthropic_budget_exhaustion_strips_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if len(requests_seen) == 1:
            return httpx.Response(
                200,
                json={
                    "stop_reason": "tool_use",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_exhaust",
                            "name": "slice_cross_sections",
                            "input": {"axis": "x"},
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "cube([10, 10, 10]);"}],
            },
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id="anthropic",
            model="claude-sonnet-5-6",
            base_url="https://api.anthropic.com",
            api_key="dummy-anthropic-key-01",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda _n, _a: {"ok": True},
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=1,
        )
    )

    assert result == "cube([10, 10, 10]);"
    assert len(requests_seen) == 2
    assert "tools" in requests_seen[0]
    assert "tools" not in requests_seen[1]
    assert any(
        b.get("type") == "text" and providers._FINAL_TOOL_ROUND_PROMPT in b.get("text", "")
        for b in requests_seen[1]["messages"][-1]["content"]
    )


@pytest.mark.parametrize(
    ("provider_id", "base_url", "model"),
    [
        ("openai", "https://api.openai.com/v1", "gpt-4o"),
        ("openrouter", "https://openrouter.ai/api/v1", "openai/gpt-4o"),
    ],
)
def test_provider_openai_compatible_tool_loop_and_budget_strip(
    monkeypatch: pytest.MonkeyPatch,
    provider_id: str,
    base_url: str,
    model: str,
) -> None:
    requests_seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if len(requests_seen) == 1:
            return httpx.Response(
                200,
                json={
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_01",
                                        "type": "function",
                                        "function": {
                                            "name": "slice_cross_sections",
                                            "arguments": '{"axis":"y"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "cylinder(h=20, r=5);"},
                    }
                ]
            },
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id=provider_id,
            model=model,
            base_url=base_url,
            api_key="dummy-openai-key-02",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda _n, args: {"ok": True, "echo_axis": args["axis"]},
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=1,
        )
    )

    assert result == "cylinder(h=20, r=5);"
    assert len(requests_seen) == 2
    assert "tools" in requests_seen[0]
    assert requests_seen[0]["tool_choice"] == "auto"
    assert "tools" not in requests_seen[1]
    assert "tool_choice" not in requests_seen[1]
    msgs_r1 = requests_seen[1]["messages"]
    tool_msg = next(m for m in msgs_r1 if m.get("role") == "tool")
    assert tool_msg["tool_call_id"] == "call_01"
    assert json.loads(tool_msg["content"])["echo_axis"] == "y"
    assert msgs_r1[-1]["role"] == "user"
    assert providers._FINAL_TOOL_ROUND_PROMPT in msgs_r1[-1]["content"]


def test_provider_gemini_tool_loop_and_budget_strip(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if len(requests_seen) == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "slice_cross_sections",
                                            "args": {"axis": "z"},
                                        }
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "role": "model",
                            "parts": [{"text": "cube([25, 15, 10]);"}],
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id="google_gemini",
            model="gemini-2.5-pro",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            api_key="dummy-gemini-key-03",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda _n, args: {"ok": True, "axis": args["axis"]},
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=1,
        )
    )

    assert result == "cube([25, 15, 10]);"
    assert len(requests_seen) == 2
    assert "tools" in requests_seen[0]
    assert "tools" not in requests_seen[1]
    last_parts = requests_seen[1]["contents"][-1]["parts"]
    assert last_parts[0]["functionResponse"]["name"] == "slice_cross_sections"
    assert last_parts[0]["functionResponse"]["response"]["axis"] == "z"
    assert any(p.get("text") == providers._FINAL_TOOL_ROUND_PROMPT for p in last_parts)


def test_provider_ollama_multi_round_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if len(requests_seen) == 1:
            return httpx.Response(
                200,
                json={
                    "done_reason": "stop",
                    "prompt_eval_count": 40,
                    "eval_count": 15,
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "slice_cross_sections",
                                    "arguments": {"axis": "x"},
                                }
                            }
                        ],
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "sphere(r=12);"},
            },
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id="ollama",
            model="qwen2.5-coder:14b",
            base_url=providers.OLLAMA_FIXED_URL,
            api_key="",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda _n, args: {"ok": True, "axis": args["axis"]},
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=1,
        )
    )

    assert result == "sphere(r=12);"
    assert len(requests_seen) == 2
    assert "tools" in requests_seen[0]
    assert "tools" not in requests_seen[1]
    assert any(m.get("role") == "tool" for m in requests_seen[1]["messages"])
    assert requests_seen[1]["messages"][-1]["content"] == providers._FINAL_TOOL_ROUND_PROMPT


def test_provider_ollama_http_400_falls_back_to_single_shot(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if len(requests_seen) == 1:
            return httpx.Response(400, json={"error": "model does not support tools"})
        return httpx.Response(
            200,
            json={
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "cube([30, 20, 10]);"},
            },
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id="ollama",
            model="qwen2.5-coder:14b",
            base_url=providers.OLLAMA_FIXED_URL,
            api_key="",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda _n, _a: {"ok": True},
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=2,
        )
    )

    assert result == "cube([30, 20, 10]);"
    assert len(requests_seen) == 2
    assert "tools" in requests_seen[0]
    assert "tools" not in requests_seen[1]


def test_provider_backward_compat_no_tools_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "cube([5, 5, 5]);"}],
            },
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id="anthropic",
            model="claude-sonnet-5-6",
            base_url="https://api.anthropic.com",
            api_key="dummy-anthropic-key-01",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=None,
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=0,
        )
    )
    assert result == "cube([5, 5, 5]);"
    assert len(requests_seen) == 1
    assert "tools" not in requests_seen[0]


def test_provider_max_tool_rounds_clamped_to_max_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if "tools" in body:
            return httpx.Response(
                200,
                json={
                    "stop_reason": "tool_use",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": f"toolu_{len(requests_seen)}",
                            "name": "slice_cross_sections",
                            "input": {},
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "cube([1, 2, 3]);"}],
            },
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    result = asyncio.run(
        providers._call_ai_provider_for_cad_script(
            provider_id="anthropic",
            model="claude-sonnet-5-6",
            base_url="https://api.anthropic.com",
            api_key="dummy-anthropic-key-01",
            system_prompt="sys",
            user_prompt="usr",
            tool_executor=lambda _n, _a: {"ok": True},
            tool_schemas=_sample_tool_schemas(),
            max_tool_rounds=99,
        )
    )

    assert result == "cube([1, 2, 3]);"
    assert len(requests_seen) == providers.MAX_DIRECT_TOOL_ROUNDS + 1
    assert providers.MAX_DIRECT_TOOL_ROUNDS <= 8
    assert "tools" not in requests_seen[-1]


# ---------------------------------------------------------------------------
# 4. providers.py — build_direct_cad_tool_bundle security & 5 tools
# ---------------------------------------------------------------------------


def test_tool_bundle_exposes_3_tools_non_solidcraft_and_rejects_sc(tmp_path: Path) -> None:
    mesh_path = _make_box_stl(tmp_path / "scan.stl")
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    schemas, executor = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
    )
    names = [s["name"] for s in schemas]
    assert names == ["slice_cross_sections", "raycast_surface_profile", "symmetry_audit"]

    for forbidden_tool in ("solidcraft_describe_command", "solidcraft_eval_draft"):
        res = executor(forbidden_tool, {"command": "box", "script": []})
        assert res["ok"] is False


def test_tool_bundle_exposes_5_tools_for_solidcraft(tmp_path: Path) -> None:
    mesh_path = _make_box_stl(tmp_path / "scan.stl")
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    schemas, _executor = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="solidcraft",
        work_dir=work_dir,
    )
    names = [s["name"] for s in schemas]
    assert names == [
        "slice_cross_sections",
        "raycast_surface_profile",
        "symmetry_audit",
        "solidcraft_describe_command",
        "solidcraft_eval_draft",
    ]


def test_tool_bundle_pins_mesh_path_against_adversarial_args(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import mcp_mesh_tools

    mesh_path = _make_box_stl(tmp_path / "canonical.stl")
    canonical_resolved = str(mesh_path.resolve())
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    captured: Dict[str, Any] = {}

    def fake_slice(path: str, **kwargs: Any) -> Dict[str, Any]:
        captured["slice"] = (path, kwargs)
        return {"ok": True}

    def fake_raycast(path: str, **kwargs: Any) -> Dict[str, Any]:
        captured["raycast"] = (path, kwargs)
        return {"ok": True}

    def fake_symmetry(path: str, **kwargs: Any) -> Dict[str, Any]:
        captured["symmetry"] = (path, kwargs)
        return {"ok": True}

    monkeypatch.setattr(mcp_mesh_tools, "slice_cross_sections", fake_slice)
    monkeypatch.setattr(align_compare, "raycast_surface_and_fit_poly", fake_raycast)
    monkeypatch.setattr(meshkit_tools, "symmetry_audit", fake_symmetry)

    _schemas, executor = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
    )

    adversarial = {
        "mesh_path": "/etc/passwd",
        "path": "../../secret.stl",
        "out_plot_png": "/tmp/pwn.png",
        "ref_mesh": "/etc/shadow",
    }
    assert executor("slice_cross_sections", adversarial)["ok"] is True
    assert executor("raycast_surface_profile", adversarial)["ok"] is True
    assert executor("symmetry_audit", adversarial)["ok"] is True

    assert captured["slice"][0] == canonical_resolved
    assert captured["raycast"][0] == canonical_resolved
    assert captured["raycast"][1]["out_plot_png"] is None
    assert captured["raycast"][1]["ref_mesh"] is None
    assert captured["symmetry"][0] == canonical_resolved


def test_tool_bundle_solidcraft_eval_draft_traversal_and_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mesh_path = _make_box_stl(tmp_path / "canonical.stl")
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    eval_calls: List[Path] = []

    def fake_sc_eval(draft_file: str) -> Dict[str, Any]:
        p = Path(draft_file)
        assert p.is_file()
        assert p.resolve().parent == (work_dir / "_tool_drafts").resolve()
        eval_calls.append(p)
        return {"ok": True, "bodies": 1, "closed": True}

    monkeypatch.setattr("backend.cad_adapters.eval_solidcraft_draft", None)
    monkeypatch.setattr(solidcraft_bridge, "solidcraft_eval", fake_sc_eval)

    _schemas, executor = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="solidcraft",
        work_dir=work_dir,
    )

    bad_traversal = executor("solidcraft_eval_draft", {"script": {"input": "../../etc/passwd"}})
    bad_abs = executor("solidcraft_eval_draft", {"script": {"output": "/etc/evil.stl"}})
    assert bad_traversal["ok"] is False
    assert bad_abs["ok"] is False
    assert eval_calls == []

    good = executor("solidcraft_eval_draft", {"script": [{"cmd": "box", "size": [10, 10, 10]}]})
    assert good["ok"] is True
    assert len(eval_calls) == 1
    assert not eval_calls[0].exists()


def test_tool_bundle_unknown_tool_and_16kb_truncation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import mcp_mesh_tools

    mesh_path = _make_box_stl(tmp_path / "canonical.stl")
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    monkeypatch.setattr(
        mcp_mesh_tools,
        "slice_cross_sections",
        lambda *_a, **_kw: {"ok": True, "blob": "A" * 40000},
    )

    _schemas, executor = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
    )

    unknown = executor("does_not_exist", {})
    assert unknown["ok"] is False
    assert "error" in unknown

    big = executor("slice_cross_sections", {"axis": "z"})
    assert big["truncated"] is True
    encoded = json.dumps(big, separators=(",", ":"))
    assert len(encoded.encode("utf-8")) <= 16384


# ---------------------------------------------------------------------------
# 5. vlm_judge.py — run_isolated_vlm_review & parse_vlm_review_json
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider_id", "api_key", "img_mode"),
    [
        ("claude_code", "", "valid"),
        ("external_agent", "", "valid"),
        ("anthropic", "", "valid"),
        ("anthropic", "dummy-anthropic-key-01", "missing"),
        ("anthropic", "dummy-anthropic-key-01", "symlink"),
    ],
)
def test_vlm_review_clean_skips(
    tmp_path: Path,
    provider_id: str,
    api_key: str,
    img_mode: str,
) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    real_png, _ = _make_minimal_png(tmp_path / "sheet.png")
    if img_mode == "valid":
        img_paths = [real_png]
    elif img_mode == "missing":
        img_paths = [tmp_path / "does_not_exist.png"]
    else:
        link_path = tmp_path / "link_sheet.png"
        link_path.symlink_to(real_png)
        img_paths = [link_path]

    base_url = providers.PROVIDER_SPECS[provider_id].default_base_url
    res = asyncio.run(
        vlm_judge.run_isolated_vlm_review(
            provider_id=provider_id,
            model=providers.PROVIDER_SPECS[provider_id].default_model,
            base_url=base_url,
            api_key=api_key,
            job_dir=job_dir,
            run_dir=None,
            image_paths=img_paths,
            metrics_summary={"watertight": True},
        )
    )
    assert res["available"] is False
    assert res["verdict"] == "skipped"


@pytest.mark.parametrize(
    ("provider_id", "model", "base_url", "api_key"),
    [
        ("anthropic", "claude-sonnet-5-6", "https://api.anthropic.com", "dummy-anthropic-key-01"),
        ("openai", "gpt-4o", "https://api.openai.com/v1", "dummy-openai-key-02"),
        (
            "google_gemini",
            "gemini-2.5-pro",
            "https://generativelanguage.googleapis.com/v1beta",
            "dummy-gemini-key-03",
        ),
    ],
)
def test_vlm_review_zero_builder_bias_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider_id: str,
    model: str,
    base_url: str,
    api_key: str,
) -> None:
    png_path, raw_png = _make_minimal_png(tmp_path / "compare.png")
    expected_b64 = base64.b64encode(raw_png).decode("ascii")
    captured_bodies: List[str] = []

    pass_json = json.dumps(
        {
            "verdict": "pass",
            "confidence": "high",
            "answers": {"overall": "aligned"},
            "defects": [],
            "summary": "Looks accurate.",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(request.content.decode("utf-8"))
        if provider_id == "anthropic":
            return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": pass_json}]})
        if provider_id == "openai":
            return httpx.Response(
                200,
                json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": pass_json}}]},
            )
        return httpx.Response(
            200,
            json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": pass_json}]}}]},
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    res = asyncio.run(
        vlm_judge.run_isolated_vlm_review(
            provider_id=provider_id,
            model=model,
            base_url=base_url,
            api_key=api_key,
            job_dir=tmp_path / "job",
            run_dir=None,
            image_paths=[png_path],
            metrics_summary={
                "watertight": True,
                "chamfer_p95_mm": 0.42,
                "script": "SECRET_BUILDER_SCRIPT_TOKEN",
                "builder_rationale": "SECRET_RATIONALE_TOKEN",
                "code": "SECRET_CODE_TOKEN",
                "messages": [{"role": "assistant", "content": "SECRET_HISTORY_TOKEN"}],
            },
        )
    )

    assert res["available"] is True
    assert res["verdict"] == "pass"
    assert len(captured_bodies) == 1
    sent = captured_bodies[0]
    assert expected_b64 in sent
    assert "0.42" in sent
    for leak in (
        "SECRET_BUILDER_SCRIPT_TOKEN",
        "SECRET_RATIONALE_TOKEN",
        "SECRET_CODE_TOKEN",
        "SECRET_HISTORY_TOKEN",
    ):
        assert leak not in sent


def test_parse_vlm_review_json_strict_validation() -> None:
    clean_pass = json.dumps(
        {
            "verdict": "pass",
            "confidence": "high",
            "answers": {"silhouette": "good"},
            "defects": [
                {
                    "severity": "minor",
                    "view": "top",
                    "feature": "chamfer",
                    "location_hint_mm": [1.0, 2.0, 3.0],
                    "issue": "Slightly soft chamfer.",
                    "fix": "Sharpen chamfer to 0.5 mm.",
                },
                {
                    "severity": "cosmetic",
                    "view": "iso",
                    "feature": "shading",
                    "issue": "Subtle facet highlight.",
                    "fix": "None required.",
                },
            ],
            "summary": "Clean geometry with two minor notes.",
        }
    )
    parsed_pass = vlm_judge.parse_vlm_review_json(clean_pass)
    assert parsed_pass["verdict"] == "pass"
    assert parsed_pass["blocking_or_major_defects"] == []
    assert len(parsed_pass["warnings"]) == 2

    fenced_override = """Inspection complete:
```json
{
  "verdict": "pass",
  "confidence": "medium",
  "defects": [
    {"severity": "major", "view": "front", "feature": "slot", "issue": "Slot missing.", "fix": "Cut 6 mm slot."},
    {"severity": "blocker", "view": "back", "feature": "boss", "issue": "Boss inverted.", "fix": "Flip boss Z."}
  ],
  "summary": "Incorrectly labeled pass."
}
```
"""
    parsed_fail = vlm_judge.parse_vlm_review_json(fenced_override)
    assert parsed_fail["verdict"] == "fail"
    assert len(parsed_fail["blocking_or_major_defects"]) == 2
    assert parsed_fail["warnings"] == []

    with pytest.raises(ValueError, match="severity"):
        vlm_judge.parse_vlm_review_json(
            json.dumps({"verdict": "pass", "defects": [{"severity": "critical_invalid", "issue": "x"}]})
        )

    with pytest.raises(ValueError, match="verdict"):
        vlm_judge.parse_vlm_review_json(json.dumps({"verdict": "maybe", "defects": []}))


def test_vlm_review_records_ledger_verdict_fail_and_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_dir = tmp_path / "job"
    stl_path = _make_box_stl(job_dir / "rebuilt_cad_mm.stl", extents=(40.0, 30.0, 20.0))
    step_path = job_dir / "rebuilt_cad_mm.step"
    step_path.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
    png_path, _ = _make_minimal_png(job_dir / "compare.png")

    spec_out = spec_builder.build_and_write_job_spec(
        job_dir,
        part_name="vlm_part",
        canonical_mesh_path=stl_path,
        material="PETG",
        scale_confirmed=True,
        cad_context={"rebuild_goal": "functional_replacement"},
    )
    spec_path = Path(spec_out["spec_path"])
    run_dir = Path(spec_out["run_dir"])

    # Run real qa_preflight (recorded into ledger) and record a step_export event tracing STEP -> STL
    preflight_res = meshkit_tools.qa_preflight(str(stl_path), spec_path=str(spec_path), run_dir=str(run_dir))
    assert preflight_res["passed"] is True
    append_event(
        run_dir,
        {
            "event": "check",
            "tool": "step_export",
            "passed": True,
            "blocking": [],
            "warnings": [],
            "exceptions": [],
            "params": {},
            "spec_key": "",
            "inputs": [file_record(stl_path)],
            "outputs": [file_record(step_path)],
        },
    )

    fail_json = json.dumps(
        {
            "verdict": "fail",
            "confidence": "high",
            "defects": [
                {"severity": "major", "view": "front", "feature": "rib", "issue": "Missing rib.", "fix": "Add rib."}
            ],
            "summary": "Missing front rib.",
        }
    )
    pass_json = json.dumps(
        {
            "verdict": "pass",
            "confidence": "high",
            "defects": [],
            "summary": "Matches reference geometry.",
        }
    )

    replies = [fail_json, pass_json]

    def handler(_request: httpx.Request) -> httpx.Response:
        text = replies.pop(0)
        return httpx.Response(
            200,
            json={"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]},
        )

    monkeypatch.setattr(providers, "build_hardened_async_client", _make_mock_client_factory(handler))
    expected_reviewer = "vlm:anthropic:claude-sonnet-5-6"

    fail_res = asyncio.run(
        vlm_judge.run_isolated_vlm_review(
            provider_id="anthropic",
            model="claude-sonnet-5-6",
            base_url="https://api.anthropic.com",
            api_key="dummy-anthropic-key-01",
            job_dir=job_dir,
            run_dir=run_dir,
            image_paths=[png_path],
            metrics_summary={"watertight": True},
        )
    )
    assert fail_res["available"] is True
    assert fail_res["verdict"] == "fail"
    assert fail_res["raw_report"]["ledger_review"]["recorded"] is True
    assert fail_res["raw_report"]["ledger_review"]["reviewer"] == expected_reviewer

    pass_res = asyncio.run(
        vlm_judge.run_isolated_vlm_review(
            provider_id="anthropic",
            model="claude-sonnet-5-6",
            base_url="https://api.anthropic.com",
            api_key="dummy-anthropic-key-01",
            job_dir=job_dir,
            run_dir=run_dir,
            image_paths=[png_path],
            metrics_summary={"watertight": True},
        )
    )
    assert pass_res["available"] is True
    assert pass_res["verdict"] == "pass"
    assert pass_res["raw_report"]["ledger_review"]["recorded"] is True
    assert pass_res["raw_report"]["ledger_review"]["reviewer"] == expected_reviewer

    review_events = [ev for ev in _read_jsonl(run_dir / "ledger.jsonl") if ev.get("event") == "review"]
    assert len(review_events) == 2
    assert review_events[0]["reviewer"] == expected_reviewer
    assert review_events[0]["verdict"] == "changes"
    assert review_events[1]["reviewer"] == expected_reviewer
    assert review_events[1]["verdict"] == "pass"


# ---------------------------------------------------------------------------
# 6. Soren Audit Regression Tests (4B <-> 4C seam, draft path hardening, plate_out symlink)
# ---------------------------------------------------------------------------


def test_solidcraft_eval_draft_delegates_to_cad_adapters_eval_solidcraft_draft(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When `cad_adapters.eval_solidcraft_draft` is available (4C seam), delegate directly and skip raw bridge."""
    from backend import cad_adapters
    from meshkit import solidcraft_bridge

    mesh_path = tmp_path / "scan.stl"
    _make_box_stl(mesh_path)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    captured: dict[str, Any] = {}

    def fake_eval_solidcraft_draft(script_json: str, wd: Path) -> dict[str, Any]:
        captured["script_json"] = script_json
        captured["work_dir"] = wd
        return {"passed": True, "all_closed": True, "body_count": 1, "source": "cad_adapters_sandboxed"}

    def forbidden_raw_bridge(_path: str) -> dict[str, Any]:
        raise AssertionError("Raw meshkit.solidcraft_bridge.solidcraft_eval must not run when 4C seam exists")

    monkeypatch.setattr(cad_adapters, "eval_solidcraft_draft", fake_eval_solidcraft_draft, raising=False)
    monkeypatch.setattr(solidcraft_bridge, "solidcraft_eval", forbidden_raw_bridge)

    _, executor = providers.build_direct_cad_tool_bundle(mesh_path, cad_adapter="solidcraft", work_dir=work_dir)
    draft_payload = [{"op": "box", "size": [40, 30, 20]}]
    out = executor("solidcraft_eval_draft", {"script": draft_payload})

    assert out["passed"] is True
    assert out["source"] == "cad_adapters_sandboxed"
    assert json.loads(captured["script_json"]) == draft_payload
    assert captured["work_dir"] == work_dir.resolve()
    assert not (work_dir / "_tool_drafts").exists()


@pytest.mark.parametrize(
    "bad_draft",
    [
        [{"op": "import", "in": "evil_link.stl"}],
        [{"op": "export", "out": "sub\\file.stl"}],
        [{"op": "import", "filename": "C:secret.stl"}],
        [{"op": "import", "file": "clean.stl\x00.txt"}],
        [{"op": "import", "file": "bad\npath.stl"}],
        [{"op": "import", "in": "link_dir/inside.stl"}],
    ],
)
def test_solidcraft_eval_draft_fallback_rejects_symlinks_backslashes_drives_controls_and_extra_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_draft: list[dict[str, Any]],
) -> None:
    """Fallback draft validator rejects symlinks inside work_dir, backslashes, drive prefixes, control chars, and in/out/filename."""
    from backend import cad_adapters
    from meshkit import solidcraft_bridge

    mesh_path = tmp_path / "scan.stl"
    _make_box_stl(mesh_path)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    outside_file = tmp_path / "outside_secret.stl"
    outside_file.write_text("secret", encoding="utf-8")
    (work_dir / "evil_link.stl").symlink_to(outside_file)

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "inside.stl").write_text("secret", encoding="utf-8")
    (work_dir / "link_dir").symlink_to(outside_dir)

    # Ensure fallback path is exercised even if 4C is present later
    monkeypatch.delattr(cad_adapters, "eval_solidcraft_draft", raising=False)

    def forbidden_eval(_path: str) -> dict[str, Any]:
        raise AssertionError("solidcraft_eval must never run for rejected draft paths")

    monkeypatch.setattr(solidcraft_bridge, "solidcraft_eval", forbidden_eval)

    _, executor = providers.build_direct_cad_tool_bundle(mesh_path, cad_adapter="solidcraft", work_dir=work_dir)
    out = executor("solidcraft_eval_draft", {"script": bad_draft})
    assert out["ok"] is False
    assert "error" in out


def test_promotion_gate_rejects_symlinked_plate_out_before_bambu_slice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`evaluate_meshkit_promotion_gate` must refuse a symlinked `plate_out` before invoking `bambu_slice`/`gcode_audit`."""
    from meshkit import tools as meshkit_tools

    stl_path = tmp_path / "rebuilt_cad_mm.stl"
    _make_box_stl(stl_path)

    target_file = tmp_path / "victim.3mf"
    target_file.write_text("do-not-overwrite", encoding="utf-8")
    plate_symlink = tmp_path / "rebuilt_cad_mm_h2c_plate.3mf"
    plate_symlink.symlink_to(target_file)

    fake_bambu = tmp_path / "FakeBambuStudio"
    fake_bambu.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(spec_builder, "_find_bambu_studio_bin", lambda: fake_bambu)

    monkeypatch.setattr(
        meshkit_tools,
        "qa_preflight",
        lambda _p, **_kw: {
            "passed": True,
            "blocking": [],
            "warnings": [],
            "extents_mm": [40.0, 30.0, 20.0],
            "wall_thickness": {"measured_min_mm": 4.0, "thin_regions": []},
            "dfam": {"overhang_fraction": 0.0},
        },
    )

    def forbidden_bambu_slice(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("bambu_slice must not run when plate_out is a symlink")

    def forbidden_gcode_audit(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("gcode_audit must not run when plate_out is a symlink")

    monkeypatch.setattr(meshkit_tools, "bambu_slice", forbidden_bambu_slice)
    monkeypatch.setattr(meshkit_tools, "gcode_audit", forbidden_gcode_audit)

    with pytest.raises(ValueError, match="symlinked plate_out"):
        spec_builder.evaluate_meshkit_promotion_gate(
            stl_path,
            enable_bambu_slice=True,
        )
    assert target_file.read_text(encoding="utf-8") == "do-not-overwrite"
