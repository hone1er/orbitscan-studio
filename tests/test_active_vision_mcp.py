# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Track AV-3: Active Vision MCP tools, SSRF/path guards, and direct CAD agent wiring."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import types
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import pytest
import trimesh

from backend import mcp_mesh_tools
from backend.cad_agent import prompts, providers


EXPECTED_EXISTING_12_TOOLS = (
    "inspect_scan_mesh",
    "slice_cross_sections",
    "raycast_surface_profile",
    "detect_primitive_features",
    "compare_cad_to_scan",
    "qa_printability",
    "render_comparison_views",
    "heartbeat_mcp_agent",
    "list_pending_cad_jobs",
    "claim_cad_job",
    "report_cad_progress",
    "submit_cad_result",
)

EXPECTED_ACTIVE_VISION_6_TOOLS = (
    "active_vision_status",
    "plan_nbv_views",
    "capture_active_closeup",
    "execute_nbv_infill",
    "overlay_cad_on_closeup",
    "request_part_flip",
)


EXPECTED_IW4_3_TOOLS = (
    "scan_part_frame",
    "project_3d_grid",
    "triangulate_photo_feature",
)

EXPECTED_PHOTO_2_TOOLS = (
    "list_scan_photos",
    "fetch_scan_photo",
)

EXPECTED_PRESCAN_SETUP_5_TOOLS = (
    "prescan_setup_status",
    "probe_prescan_view",
    "run_prescan_optics_analysis",
    "request_part_removal_calibration",
    "apply_prescan_optics",
)


class _FakeHTTPResponse:
    def __init__(self, body: Dict[str, Any]) -> None:
        self._raw = json.dumps(body).encode("utf-8")

    def read(self, n: int = -1) -> bytes:
        return self._raw if n < 0 else self._raw[:n]

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *_exc: Any) -> bool:
        return False


def _make_dummy_stl(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box(extents=[20.0, 20.0, 10.0]).export(str(path))
    return path


# ---------------------------------------------------------------------------
# 1. TOOL_FUNCTIONS / MCP_TOOLS_SPEC Parity (28 tools)
# ---------------------------------------------------------------------------


def test_tool_functions_and_mcp_spec_exact_parity_28_tools() -> None:
    expected_all = (
        list(EXPECTED_EXISTING_12_TOOLS)
        + list(EXPECTED_ACTIVE_VISION_6_TOOLS)
        + list(EXPECTED_IW4_3_TOOLS)
        + list(EXPECTED_PHOTO_2_TOOLS)
        + list(EXPECTED_PRESCAN_SETUP_5_TOOLS)
    )
    fn_names = list(mcp_mesh_tools.TOOL_FUNCTIONS.keys())
    spec_names = [item["name"] for item in mcp_mesh_tools.MCP_TOOLS_SPEC]

    assert len(fn_names) == 28
    assert len(spec_names) == 28
    assert fn_names == expected_all
    assert spec_names == expected_all

    # None of the Active Vision or Pre-Scan Setup tools may accept URLs or tokens as MCP arguments
    spec_by_name = {item["name"]: item for item in mcp_mesh_tools.MCP_TOOLS_SPEC}
    forbidden_arg_names = {"url", "base_url", "studio_url", "token", "api_token", "headers"}
    for name in (*EXPECTED_ACTIVE_VISION_6_TOOLS, *EXPECTED_PRESCAN_SETUP_5_TOOLS):
        props = set((spec_by_name[name].get("inputSchema") or {}).get("properties", {}).keys())
        assert props.isdisjoint(forbidden_arg_names), f"{name} exposed forbidden arg(s): {props & forbidden_arg_names}"

    # Schema export stays valid for all 4 formats
    for fmt in ("mcp", "openai", "anthropic", "gemini"):
        exported = mcp_mesh_tools.export_tool_schemas(fmt)
        assert len(exported) == 28


# ---------------------------------------------------------------------------
# 2. Loopback SSRF & session_id Traversal Refusal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://evil.example:8443",
        "http://10.0.0.5:8443",
        "http://127.0.0.1@evil.example",
        "file:///etc/passwd",
        "https://user:pass@127.0.0.1:8443",
        "ftp://127.0.0.1:8443",
        "http://127.0.0.2:8443",
        "https://127.0.0.1:8443/api/other",
        "https://localhost:8443?next=http://evil.example",
    ],
)
def test_ssrf_studio_urls_rejected_before_any_network_call(
    bad_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network_called = False

    def _forbid_build_opener(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal network_called
        network_called = True
        raise AssertionError("Network opener must never be called for non-loopback ORBITSCAN_STUDIO_URL")

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", bad_url)
    monkeypatch.setattr(urllib.request, "build_opener", _forbid_build_opener)

    with pytest.raises(ValueError):
        mcp_mesh_tools.active_vision_status("scan_ok_01")
    with pytest.raises(ValueError):
        mcp_mesh_tools.plan_nbv_views("scan_ok_01")
    with pytest.raises(ValueError):
        mcp_mesh_tools.capture_active_closeup("scan_ok_01")
    with pytest.raises(ValueError):
        mcp_mesh_tools.execute_nbv_infill("scan_ok_01")

    assert network_called is False


@pytest.mark.parametrize(
    "bad_session_id",
    [
        "",
        "../other",
        "a/b",
        "scan_01/../secret",
        "scan_01?foo=bar",
        "-leading-dash",
        "has space",
        "scan_01\n",
        "a" * 97,
    ],
)
def test_session_id_traversal_rejected_before_any_network_call(
    bad_session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network_called = False

    def _forbid_build_opener(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal network_called
        network_called = True
        raise AssertionError("Network opener must never be called for invalid session_id")

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    monkeypatch.setattr(urllib.request, "build_opener", _forbid_build_opener)

    with pytest.raises(ValueError):
        mcp_mesh_tools.active_vision_status(bad_session_id)
    with pytest.raises(ValueError):
        mcp_mesh_tools.plan_nbv_views(bad_session_id)
    with pytest.raises(ValueError):
        mcp_mesh_tools.capture_active_closeup(bad_session_id)
    with pytest.raises(ValueError):
        mcp_mesh_tools.execute_nbv_infill(bad_session_id)

    assert network_called is False


# ---------------------------------------------------------------------------
# 3. Mocked Loopback HTTP Requests (Headers, Paths, Payloads, Error Scrubbing)
# ---------------------------------------------------------------------------


def test_active_vision_loopback_http_requests_headers_paths_and_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: List[Dict[str, Any]] = []

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            body_raw = req.data.decode("utf-8") if req.data else None
            recorded.append(
                {
                    "method": req.get_method(),
                    "url": req.full_url,
                    "headers": {k.lower(): v for k, v in req.header_items()},
                    "body": json.loads(body_raw) if body_raw else None,
                    "timeout": timeout,
                }
            )
            return _FakeHTTPResponse({"ok": True, "echo_url": req.full_url})

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "av-secret-token-xyz")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _FakeOpener())

    # 1. active_vision_status -> GET .../status
    r_status = mcp_mesh_tools.active_vision_status("scan_av_42")
    assert r_status["ok"] is True

    # 2. plan_nbv_views -> POST .../plan-nbv
    r_plan = mcp_mesh_tools.plan_nbv_views(
        "scan_av_42",
        max_views=8,
        min_views_threshold=3,
        prefer_closeup_zoom=2.0,
        enable_torch_below_deg=30.0,
    )
    assert r_plan["ok"] is True

    # 3. capture_active_closeup -> POST .../capture
    r_cap = mcp_mesh_tools.capture_active_closeup(
        "scan_av_42",
        turntable_deg=45.0,
        arm_deg=32.5,
        target_xyz_mm=[10.0, -2.5, 6.0],
        normal_xyz=[0.0, 0.0, 1.0],
        feature_span_mm=12.0,
        zoom_factor=2.5,
        torch=True,
        led_mask=4,
        focus_mode="manual",
        focus_position=0.65,
        ev_bias=-0.5,
        purpose="bore_check",
    )
    assert r_cap["ok"] is True

    # 4. execute_nbv_infill -> POST .../execute-nbv
    r_exec = mcp_mesh_tools.execute_nbv_infill(
        "scan_av_42",
        max_views=6,
        views=[{"turntable_deg": 90.0, "arm_deg": 40.0}],
        settle_ms=350,
    )
    assert r_exec["ok"] is True

    assert len(recorded) == 4
    for entry in recorded:
        assert entry["headers"].get("x-orbitscan-token") == "av-secret-token-xyz"

    assert recorded[0]["method"] == "GET"
    assert recorded[0]["url"] == "https://127.0.0.1:8443/api/sessions/scan_av_42/active-vision/status"
    assert recorded[0]["body"] is None

    assert recorded[1]["method"] == "POST"
    assert recorded[1]["url"] == "https://127.0.0.1:8443/api/sessions/scan_av_42/active-vision/plan-nbv"
    assert recorded[1]["body"] == {
        "max_views": 8,
        "min_views_threshold": 3,
        "prefer_closeup_zoom": 2.0,
        "enable_torch_below_deg": 30.0,
    }

    assert recorded[2]["method"] == "POST"
    assert recorded[2]["url"] == "https://127.0.0.1:8443/api/sessions/scan_av_42/active-vision/capture"
    assert recorded[2]["body"] == {
        "turntable_deg": 45.0,
        "arm_deg": 32.5,
        "target_xyz_mm": [10.0, -2.5, 6.0],
        "normal_xyz": [0.0, 0.0, 1.0],
        "feature_span_mm": 12.0,
        "zoom_factor": 2.5,
        "torch": True,
        "led_mask": 4,
        "focus_mode": "manual",
        "focus_position": 0.65,
        "ev_bias": -0.5,
        "purpose": "bore_check",
    }

    assert recorded[3]["method"] == "POST"
    assert recorded[3]["url"] == "https://127.0.0.1:8443/api/sessions/scan_av_42/active-vision/execute-nbv"
    assert recorded[3]["body"] == {
        "max_views": 6,
        "views": [{"turntable_deg": 90.0, "arm_deg": 40.0}],
        "settle_ms": 350,
    }


@pytest.mark.parametrize(
    ("studio_url", "expected_prefix"),
    [
        ("http://localhost:8000/", "http://localhost:8000"),
        ("https://[::1]:8443", "https://[::1]:8443"),
    ],
)
def test_valid_loopback_host_variants_accepted(
    studio_url: str,
    expected_prefix: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_urls: List[str] = []

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            seen_urls.append(req.full_url)
            return _FakeHTTPResponse({"ok": True})

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", studio_url)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _FakeOpener())

    res = mcp_mesh_tools.active_vision_status("sess_loopback")
    assert res["ok"] is True
    assert seen_urls == [f"{expected_prefix}/api/sessions/sess_loopback/active-vision/status"]


@pytest.mark.parametrize("status_code", [403, 409, 429])
def test_capture_active_closeup_propagates_http_errors_without_leaking_token(
    status_code: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_tok = "super-secret-av-token-9999"

    class _ErrorOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> Any:
            err_body = json.dumps(
                {"detail": f"Blocked ({status_code}); echoed header token {secret_tok}"}
            ).encode("utf-8")
            raise urllib.error.HTTPError(
                req.full_url,
                status_code,
                "Blocked",
                hdrs={},
                fp=io.BytesIO(err_body),
            )

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", secret_tok)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _ErrorOpener())

    res = mcp_mesh_tools.capture_active_closeup("scan_locked_01")
    assert res["ok"] is False
    assert res["status_code"] == status_code
    serialized = json.dumps(res)
    assert secret_tok not in serialized
    assert "[REDACTED]" in serialized


# ---------------------------------------------------------------------------
# 4. overlay_cad_on_closeup (Symlink Guards, AV-1 Missing Fallback, Mocked Call)
# ---------------------------------------------------------------------------


def test_overlay_cad_on_closeup_rejects_symlinks(tmp_path: Path) -> None:
    cad_real = _make_dummy_stl(tmp_path / "cad.stl")
    photo_real = tmp_path / "photo.jpg"
    photo_real.write_bytes(b"\xff\xd8\xff\xd9")
    cal_real = tmp_path / "rig_cal.json"
    cal_real.write_text("{}", encoding="utf-8")
    tf_real = tmp_path / "tf.json"
    tf_real.write_text("[[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]", encoding="utf-8")
    out_real = tmp_path / "overlay.png"

    sym_cad = tmp_path / "sym_cad.stl"
    sym_cad.symlink_to(cad_real)
    with pytest.raises(ValueError, match="symlink"):
        mcp_mesh_tools.overlay_cad_on_closeup(str(sym_cad), str(photo_real), str(out_real))

    sym_photo = tmp_path / "sym_photo.jpg"
    sym_photo.symlink_to(photo_real)
    with pytest.raises(ValueError, match="symlink"):
        mcp_mesh_tools.overlay_cad_on_closeup(str(cad_real), str(sym_photo), str(out_real))

    sym_out = tmp_path / "sym_out.png"
    sym_out.symlink_to(tmp_path / "target_out.png")
    with pytest.raises(ValueError, match="symlink"):
        mcp_mesh_tools.overlay_cad_on_closeup(str(cad_real), str(photo_real), str(sym_out))

    sym_cal = tmp_path / "sym_cal.json"
    sym_cal.symlink_to(cal_real)
    with pytest.raises(ValueError, match="symlink"):
        mcp_mesh_tools.overlay_cad_on_closeup(
            str(cad_real),
            str(photo_real),
            str(out_real),
            rig_calibration_path=str(sym_cal),
        )

    sym_tf = tmp_path / "sym_tf.json"
    sym_tf.symlink_to(tf_real)
    with pytest.raises(ValueError, match="symlink"):
        mcp_mesh_tools.overlay_cad_on_closeup(
            str(cad_real),
            str(photo_real),
            str(out_real),
            canonical_transform_path=str(sym_tf),
        )


def test_overlay_cad_on_closeup_clean_error_when_av1_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cad_real = _make_dummy_stl(tmp_path / "cad.stl")
    photo_real = tmp_path / "photo.jpg"
    photo_real.write_bytes(b"\xff\xd8\xff\xd9")
    out_real = tmp_path / "overlay.png"

    real_import = mcp_mesh_tools.importlib.import_module

    def _missing_av(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "backend.active_vision":
            raise ModuleNotFoundError("No module named 'backend.active_vision'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(mcp_mesh_tools.importlib, "import_module", _missing_av)

    res = mcp_mesh_tools.overlay_cad_on_closeup(str(cad_real), str(photo_real), str(out_real))
    assert res["ok"] is False
    assert "backend.active_vision" in res["error"]


def test_overlay_cad_on_closeup_calls_mocked_project_cad_wireframe_on_photo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cad_real = _make_dummy_stl(tmp_path / "cad.stl")
    photo_real = tmp_path / "photo.jpg"
    photo_real.write_bytes(b"\xff\xd8\xff\xd9")
    out_real = tmp_path / "overlay.png"
    cal_path = tmp_path / "rig_cal.json"
    cal_data = {"camera_matrix": [[1000.0, 0.0, 500.0], [0.0, 1000.0, 500.0], [0.0, 0.0, 1.0]]}
    cal_path.write_text(json.dumps(cal_data), encoding="utf-8")
    tf_path = tmp_path / "canonical_tf.json"
    mat4 = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
    tf_path.write_text(json.dumps({"canonical_to_mat_4x4": mat4}), encoding="utf-8")

    captured: Dict[str, Any] = {}

    def _fake_project(
        cad_mesh_path: str,
        photo_path: str,
        out_png_path: str,
        *,
        T_mat_to_cam: Any = None,
        K: Any = None,
        dist_coeffs: Any = None,
        rig_calibration: Any = None,
        turntable_deg: Any = None,
        arm_deg: Any = None,
        zoom_factor: float = 1.0,
        canonical_to_mat_4x4: Any = None,
    ) -> Dict[str, Any]:
        captured.update(
            {
                "cad_mesh_path": cad_mesh_path,
                "photo_path": photo_path,
                "out_png_path": out_png_path,
                "rig_calibration": rig_calibration,
                "turntable_deg": turntable_deg,
                "arm_deg": arm_deg,
                "zoom_factor": zoom_factor,
                "canonical_to_mat_4x4": canonical_to_mat_4x4,
            }
        )
        return {"ok": True, "out_png_path": out_png_path, "projected_edges": 42}

    fake_mod = types.ModuleType("backend.active_vision")
    fake_mod.project_cad_wireframe_on_photo = _fake_project  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.active_vision", fake_mod)

    res = mcp_mesh_tools.overlay_cad_on_closeup(
        str(cad_real),
        str(photo_real),
        str(out_real),
        turntable_deg=30.0,
        arm_deg=25.0,
        zoom_factor=2.0,
        rig_calibration_path=str(cal_path),
        canonical_transform_path=str(tf_path),
    )

    assert res["ok"] is True
    assert res["projected_edges"] == 42
    assert captured["cad_mesh_path"] == str(cad_real.resolve())
    assert captured["photo_path"] == str(photo_real.resolve())
    assert captured["out_png_path"] == str(out_real.resolve())
    assert captured["rig_calibration"] == cal_data
    assert captured["turntable_deg"] == 30.0
    assert captured["arm_deg"] == 25.0
    assert captured["zoom_factor"] == 2.0
    assert captured["canonical_to_mat_4x4"] == mat4


# ---------------------------------------------------------------------------
# 5. build_direct_cad_tool_bundle Active Vision Gating, Pinning & Truncation
# ---------------------------------------------------------------------------


def test_direct_cad_tool_bundle_omits_active_vision_unless_both_env_and_armed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mesh_path = _make_dummy_stl(tmp_path / "canonical.stl")
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    av_names = {"active_vision_status", "capture_active_closeup", "overlay_cad_on_closeup"}

    # Case A: env unset, armed=True -> omitted
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
    schemas_a, exec_a = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
        active_vision_session_id="sess_01",
        active_vision_armed=True,
    )
    assert av_names.isdisjoint({s["name"] for s in schemas_a})
    assert exec_a("capture_active_closeup", {})["ok"] is False

    # Case B: env="0", armed=True -> omitted
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "0")
    schemas_b, _ = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
        active_vision_session_id="sess_01",
        active_vision_armed=True,
    )
    assert av_names.isdisjoint({s["name"] for s in schemas_b})

    # Case C: env="1", armed=False (default) -> omitted
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    schemas_c, _ = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
        active_vision_session_id="sess_01",
        active_vision_armed=False,
    )
    assert av_names.isdisjoint({s["name"] for s in schemas_c})

    # Case D: env="1", armed=True, invalid session_id -> omitted
    schemas_d, _ = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
        active_vision_session_id="../escape",
        active_vision_armed=True,
    )
    assert av_names.isdisjoint({s["name"] for s in schemas_d})

    # Case E: env="1" AND armed=True AND valid session_id -> all 3 exposed
    schemas_e, _ = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="openscad",
        work_dir=work_dir,
        active_vision_session_id="sess_valid_99",
        active_vision_armed=True,
    )
    names_e = [s["name"] for s in schemas_e]
    assert names_e == [
        "slice_cross_sections",
        "raycast_surface_profile",
        "symmetry_audit",
        "active_vision_status",
        "capture_active_closeup",
        "overlay_cad_on_closeup",
    ]


def test_direct_cad_tool_bundle_pins_session_id_and_work_dir_and_caps_16kb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mesh_path = _make_dummy_stl(tmp_path / "canonical.stl")
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    cad_in = _make_dummy_stl(work_dir / "candidate.stl")
    photo_in = work_dir / "closeup.jpg"
    photo_in.write_bytes(b"\xff\xd8\xff\xd9")
    outside_stl = _make_dummy_stl(outside_dir / "secret.stl")
    outside_photo = outside_dir / "secret.jpg"
    outside_photo.write_bytes(b"\xff\xd8\xff\xd9")
    sym_inside = work_dir / "sym_escape.jpg"
    sym_inside.symlink_to(outside_photo)

    calls: Dict[str, Any] = {}

    def _fake_status(session_id: str) -> Dict[str, Any]:
        calls["status_session_id"] = session_id
        return {"ok": True, "armed": True, "blob": "Z" * 30000}

    def _fake_capture(session_id: str, **kwargs: Any) -> Dict[str, Any]:
        calls["capture_session_id"] = session_id
        calls["capture_kwargs"] = kwargs
        return {"ok": True, "photo_path": "closeup.jpg"}

    def _fake_overlay(cad_p: str, photo_p: str, out_p: str, **kwargs: Any) -> Dict[str, Any]:
        calls["overlay"] = (cad_p, photo_p, out_p, kwargs)
        return {"ok": True, "out_png_path": out_p}

    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(mcp_mesh_tools, "active_vision_status", _fake_status)
    monkeypatch.setattr(mcp_mesh_tools, "capture_active_closeup", _fake_capture)
    monkeypatch.setattr(mcp_mesh_tools, "overlay_cad_on_closeup", _fake_overlay)

    _schemas, executor = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="solidcraft",
        work_dir=work_dir,
        active_vision_session_id="server_pinned_sess",
        active_vision_armed=True,
    )

    # 1. LLM-supplied session_id is ignored; 16 KB output cap enforced
    res_status = executor("active_vision_status", {"session_id": "attacker_other_sess"})
    assert calls["status_session_id"] == "server_pinned_sess"
    assert res_status["truncated"] is True
    assert len(json.dumps(res_status, separators=(",", ":")).encode("utf-8")) <= providers.MAX_TOOL_OUTPUT_BYTES

    # 2. capture_active_closeup pins session_id
    res_cap = executor(
        "capture_active_closeup",
        {"session_id": "../other", "turntable_deg": 15.0, "zoom_factor": 2.0, "torch": True},
    )
    assert res_cap["ok"] is True
    assert calls["capture_session_id"] == "server_pinned_sess"
    assert calls["capture_kwargs"]["turntable_deg"] == 15.0
    assert calls["capture_kwargs"]["zoom_factor"] == 2.0
    assert calls["capture_kwargs"]["torch"] is True

    # 3. overlay_cad_on_closeup refuses path escapes and symlinks outside work_dir
    for bad_args in (
        {"cad_mesh_path": "../outside/secret.stl", "photo_path": "closeup.jpg", "out_png_path": "ov.png"},
        {"cad_mesh_path": str(outside_stl), "photo_path": "closeup.jpg", "out_png_path": "ov.png"},
        {"cad_mesh_path": "candidate.stl", "photo_path": "sym_escape.jpg", "out_png_path": "ov.png"},
        {"cad_mesh_path": "candidate.stl", "photo_path": "closeup.jpg", "out_png_path": "../outside/pwn.png"},
        {"cad_mesh_path": "candidate.stl", "photo_path": "closeup.jpg", "out_png_path": "/tmp/pwn.png"},
    ):
        bad_res = executor("overlay_cad_on_closeup", bad_args)
        assert bad_res["ok"] is False
        assert "overlay" not in calls

    # 4. Valid in-work_dir paths succeed cleanly
    ok_res = executor(
        "overlay_cad_on_closeup",
        {
            "cad_mesh_path": "candidate.stl",
            "photo_path": "closeup.jpg",
            "out_png_path": "overlay_out.png",
            "turntable_deg": 15.0,
            "zoom_factor": 2.0,
        },
    )
    assert ok_res["ok"] is True
    assert calls["overlay"][0] == str(cad_in.resolve())
    assert calls["overlay"][1] == str(photo_in.resolve())
    assert calls["overlay"][2] == str((work_dir / "overlay_out.png").resolve())


def test_direct_cad_system_prompt_mentions_active_vision_only_when_present() -> None:
    _lang, sys_prompt, _hints = asyncio.run(prompts._build_direct_cad_system_prompt("openscad"))
    low = sys_prompt.lower()
    assert "capture_active_closeup" in sys_prompt
    assert "overlay_cad_on_closeup" in sys_prompt
    assert "shot cap" in low
    assert "encouraged" in low
    assert "holes" in low
    assert "mounts" in low
    assert "selectively" not in low


# ---------------------------------------------------------------------------
# 6. Soren AV-S Audit Regressions: purpose pin, optional zoom/torch, AV-2 bounds
# ---------------------------------------------------------------------------


def test_direct_cad_tool_hard_pins_purpose_and_preserves_none_zoom_torch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mesh_path = _make_dummy_stl(tmp_path / "canonical.stl")
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    captured_kwargs: Dict[str, Any] = {}

    def _fake_capture(session_id: str, **kwargs: Any) -> Dict[str, Any]:
        captured_kwargs["session_id"] = session_id
        captured_kwargs.update(kwargs)
        return {"ok": True}

    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(mcp_mesh_tools, "capture_active_closeup", _fake_capture)

    schemas, executor = providers.build_direct_cad_tool_bundle(
        mesh_path,
        cad_adapter="solidcraft",
        work_dir=work_dir,
        active_vision_session_id="sess_av_pin",
        active_vision_armed=True,
    )

    cap_schema = next(s for s in schemas if s["name"] == "capture_active_closeup")
    assert "purpose" not in cap_schema["parameters"]["properties"]

    # Untrusted LLM attempts to smuggle purpose="mesh_nbv" and omits zoom_factor & torch
    res = executor(
        "capture_active_closeup",
        {"purpose": "mesh_nbv", "target_xyz_mm": [1.0, 2.0, 3.0]},
    )
    assert res["ok"] is True
    assert captured_kwargs["session_id"] == "sess_av_pin"
    assert captured_kwargs["purpose"] == "cad_inspect"
    assert captured_kwargs["zoom_factor"] is None
    assert captured_kwargs["torch"] is None


def test_capture_active_closeup_omits_none_zoom_and_torch_from_http_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_bodies: List[Dict[str, Any]] = []

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
            seen_bodies.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"ok": True})

    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _FakeOpener())

    res = mcp_mesh_tools.capture_active_closeup(
        "sess_defaults",
        target_xyz_mm=[10.0, 0.0, 5.0],
        normal_xyz=[0.0, 0.0, 1.0],
        feature_span_mm=15.0,
    )
    assert res["ok"] is True
    assert len(seen_bodies) == 1
    assert "zoom_factor" not in seen_bodies[0]
    assert "torch" not in seen_bodies[0]
    assert seen_bodies[0]["purpose"] == "cad_inspect"


def test_active_vision_bounds_parity_with_av2_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORBITSCAN_STUDIO_URL", "https://127.0.0.1:8443")
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *_h: (_ for _ in ()).throw(AssertionError("Must reject out-of-bounds before HTTP")),
    )

    # plan_nbv_views bounds
    with pytest.raises(ValueError, match="max_views"):
        mcp_mesh_tools.plan_nbv_views("sess_b", max_views=25)
    with pytest.raises(ValueError, match="min_views_threshold"):
        mcp_mesh_tools.plan_nbv_views("sess_b", min_views_threshold=21)
    with pytest.raises(ValueError, match="prefer_closeup_zoom"):
        mcp_mesh_tools.plan_nbv_views("sess_b", prefer_closeup_zoom=8.5)
    with pytest.raises(ValueError, match="enable_torch_below_deg"):
        mcp_mesh_tools.plan_nbv_views("sess_b", enable_torch_below_deg=-1.0)
    with pytest.raises(ValueError, match="enable_torch_below_deg"):
        mcp_mesh_tools.plan_nbv_views("sess_b", enable_torch_below_deg=91.0)

    # capture_active_closeup bounds
    with pytest.raises(ValueError, match="zoom_factor"):
        mcp_mesh_tools.capture_active_closeup("sess_b", zoom_factor=8.1)
    with pytest.raises(ValueError, match="zoom_factor"):
        mcp_mesh_tools.capture_active_closeup("sess_b", zoom_factor=0.49)
    with pytest.raises(ValueError, match="arm_deg"):
        mcp_mesh_tools.capture_active_closeup("sess_b", arm_deg=14.9)
    with pytest.raises(ValueError, match="arm_deg"):
        mcp_mesh_tools.capture_active_closeup("sess_b", arm_deg=65.1)
    for bad_mask in (-1, 3, 5, 6, 7, 9, 16, True):
        with pytest.raises(ValueError, match="led_mask"):
            mcp_mesh_tools.capture_active_closeup("sess_b", led_mask=bad_mask)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="ev_bias"):
        mcp_mesh_tools.capture_active_closeup("sess_b", ev_bias=-2.1)
    with pytest.raises(ValueError, match="ev_bias"):
        mcp_mesh_tools.capture_active_closeup("sess_b", ev_bias=2.1)

    # execute_nbv_infill bounds
    with pytest.raises(ValueError, match="max_views"):
        mcp_mesh_tools.execute_nbv_infill("sess_b", max_views=25)
    with pytest.raises(ValueError, match="settle_ms"):
        mcp_mesh_tools.execute_nbv_infill("sess_b", settle_ms=3001)
    with pytest.raises(ValueError, match="views"):
        mcp_mesh_tools.execute_nbv_infill("sess_b", views=[{"turntable_deg": 0.0}] * 25)

    # overlay_cad_on_closeup bounds
    cad_real = _make_dummy_stl(tmp_path / "cad.stl")
    photo_real = tmp_path / "photo.jpg"
    photo_real.write_bytes(b"\xff\xd8\xff\xd9")
    out_real = tmp_path / "ov.png"
    with pytest.raises(ValueError, match="arm_deg"):
        mcp_mesh_tools.overlay_cad_on_closeup(str(cad_real), str(photo_real), str(out_real), arm_deg=10.0)
    with pytest.raises(ValueError, match="zoom_factor"):
        mcp_mesh_tools.overlay_cad_on_closeup(str(cad_real), str(photo_real), str(out_real), zoom_factor=8.5)

    # TOOLS.md path parity check
    tools_md = (Path(__file__).resolve().parent.parent / "skills/mesh-to-cad/TOOLS.md").read_text(encoding="utf-8")
    assert "scans/<session_id>/cad_job/active_closeups/" in tools_md
    assert "scans/<session_id>/active_vision/" not in tools_md


def test_dotenv_token_fallback_symlink_refusal_and_scrubbing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    env_file = tmp_path / ".env"
    env_file.write_text(
        'export ORBITSCAN_API_TOKEN="secret-loopback-tok-99"\n'
        "ORBITSCAN_STUDIO_URL=http://127.0.0.1:8443 # local\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_STUDIO_URL", raising=False)

    assert mcp_mesh_tools._read_repo_dotenv_key("ORBITSCAN_API_TOKEN", env_path=env_file) == "secret-loopback-tok-99"
    assert mcp_mesh_tools._read_repo_dotenv_key("ORBITSCAN_STUDIO_URL", env_path=env_file) == "http://127.0.0.1:8443"
    # Never mutates os.environ
    assert "ORBITSCAN_API_TOKEN" not in os.environ
    assert "ORBITSCAN_STUDIO_URL" not in os.environ

    # Symlinked .env must be refused
    sym_env = tmp_path / "sym.env"
    sym_env.symlink_to(env_file)
    assert mcp_mesh_tools._read_repo_dotenv_key("ORBITSCAN_API_TOKEN", env_path=sym_env) == ""

    # Under pytest with env_path=None, auto-load is skipped cleanly
    assert mcp_mesh_tools._read_repo_dotenv_key("ORBITSCAN_API_TOKEN") == ""

    # _active_vision_http_request falls back to _read_repo_dotenv_key and scrubs token on error
    seen_headers: Dict[str, str] = {}

    class _ErrOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> Any:
            seen_headers.update({k.lower(): v for k, v in req.header_items()})
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},  # type: ignore[arg-type]
                io.BytesIO(b'{"detail":"bad token secret-loopback-tok-99"}'),
            )

    monkeypatch.setattr(
        mcp_mesh_tools,
        "_read_repo_dotenv_key",
        lambda k, **_kw: "secret-loopback-tok-99" if k == "ORBITSCAN_API_TOKEN" else "",
    )
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: _ErrOpener())
    res = mcp_mesh_tools.active_vision_status("scan_env_01")
    assert seen_headers.get("x-orbitscan-token") == "secret-loopback-tok-99"
    assert res["ok"] is False
    assert "secret-loopback-tok-99" not in json.dumps(res)
    assert "[REDACTED]" in res["error"]


def test_active_vision_handoff_section_and_resume_prompt(tmp_path: Path) -> None:
    job_dir = tmp_path / "scans" / "scan_av_p1" / "cad_job" / "cad_01"
    job_dir.mkdir(parents=True)

    assert prompts._format_active_vision_handoff_section("scan_av_p1", job_dir, enabled=False, armed=True) == ""
    assert prompts._format_active_vision_handoff_section("scan_av_p1", job_dir, enabled=True, armed=False) == ""
    assert prompts._format_active_vision_handoff_section("../bad", job_dir, enabled=True, armed=True) == ""

    sec = prompts._format_active_vision_handoff_section("scan_av_p1", job_dir, enabled=True, armed=True, max_shots=24)
    sec_low = sec.lower()
    assert "./bin/orbitscan-mcp --cli active_vision_status" in sec
    assert "./bin/orbitscan-mcp --cli capture_active_closeup" in sec
    assert "./bin/orbitscan-mcp --cli overlay_cad_on_closeup" in sec
    assert '"purpose": "cad_inspect"' in sec
    assert "up to 24 `cad_inspect` close-up shots" in sec
    assert "selectively" not in sec_low
    assert "encouraged" in sec_low
    assert "holes" in sec_low
    assert "mounts" in sec_low
    assert "cad_mesh_path" in sec
    assert "photo_path" in sec
    assert "rig_calibration_path" in sec
    assert "cad_stl_path" not in sec
    assert "closeup_photo_path" not in sec
    assert "Independent Reviewer MCP Access" in sec
    assert "work/review_*.png" in sec
    assert "execute_nbv_infill" in sec
    assert "submit_cad_result" in sec
    assert "claim_cad_job" in sec

    handoff_md = prompts._render_handoff_markdown(
        scan_id="scan_av_p1",
        part_name="Bracket",
        mesh_rel="scans/scan_av_p1/output/calibrated_part_mm.stl",
        cad_adapter="solidcraft",
        material="PETG",
        real_measurement_mm="",
        notes="",
        analysis={"inspection": {}, "features": {}, "printability": {}},
    )
    assert "capture_active_closeup" in handoff_md
    assert "encouraged" in handoff_md.lower()
    assert "ACTIVE VISION RIG CONTROL" not in handoff_md

    p_unarmed = prompts._build_resume_handoff_prompt(
        scan_id="scan_av_p1",
        mesh_rel="scans/scan_av_p1/output/calibrated_part_mm.stl",
        job_dir=job_dir,
        out_dir=tmp_path / "scans" / "scan_av_p1" / "output",
        part_name="Bracket",
        material="PETG",
        cad_adapter="solidcraft",
        prev_provider="t3_code",
        prev_model="m1",
        checkpoint={},
        require_review=False,
        active_vision_enabled=True,
        active_vision_armed=False,
    )
    assert "ACTIVE VISION RIG CONTROL" not in p_unarmed

    p_armed = prompts._build_resume_handoff_prompt(
        scan_id="scan_av_p1",
        mesh_rel="scans/scan_av_p1/output/calibrated_part_mm.stl",
        job_dir=job_dir,
        out_dir=tmp_path / "scans" / "scan_av_p1" / "output",
        part_name="Bracket",
        material="PETG",
        cad_adapter="solidcraft",
        prev_provider="t3_code",
        prev_model="m1",
        checkpoint={},
        require_review=True,
        active_vision_enabled=True,
        active_vision_armed=True,
        active_vision_max_shots=30,
    )
    assert "ACTIVE VISION RIG CONTROL (ARMED FOR THIS SESSION)" in p_armed
    assert "./bin/orbitscan-mcp --cli capture_active_closeup" in p_armed
    assert "up to 30 `cad_inspect` close-up shots" in p_armed
    assert "--out-md" in p_armed
    assert "review.md" in p_armed
    assert "IS allowed to use OrbitScan MCP" in p_armed
    assert "work/review_*.png" in p_armed


def test_request_changes_prompt_embeds_active_vision_when_armed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.cad_agent import routes as cad_routes
    from backend.cad_agent import runners as cad_runners

    scans_dir = tmp_path / "scans"
    scan_id = "scan_rev_av_msg"
    job_id = "cad_rev_av_01"
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / job_id
    out_dir.mkdir(parents=True)
    job_dir.mkdir(parents=True)
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": scan_id,
                "active_vision_armed": True,
                "active_vision_max_shots": 18,
                "active_vision_max_shots_explicit": True,
            }
        ),
        encoding="utf-8",
    )
    job_doc: Dict[str, Any] = {
        "job_id": job_id,
        "scan_id": scan_id,
        "part_name": "Mount Bracket",
        "cad_adapter": "solidcraft",
        "ai_provider": "external_agent",
        "status": "handoff_ready",
        "revision_count": 0,
        "artifacts": [],
        "log": [],
    }

    monkeypatch.setattr(cad_routes, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_runners, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_routes, "_ACTIVE_JOB_TASK", None)
    monkeypatch.setattr(cad_routes, "_get_or_load_job", lambda jid: job_doc if jid == job_id else None)
    monkeypatch.setattr(cad_routes, "_load_raw_config", lambda: {"ai_provider": "external_agent", "cad_adapter": "solidcraft"})
    monkeypatch.setattr(cad_routes, "_is_active_vision_enabled", lambda: True)
    monkeypatch.setattr(cad_routes, "is_cad_code_exec_enabled", lambda: False)
    monkeypatch.setattr(cad_routes, "_save_job_state", lambda *_a, **_kw: None)

    asyncio.run(
        cad_routes.api_cad_agent_request_changes(
            job_id,
            {"instructions": "Verify mounting hole chamfer and pocket depth."},
        )
    )
    armed_prompt = (job_dir / "change_request_1.md").read_text(encoding="utf-8")
    assert "ACTIVE VISION RIG CONTROL (ARMED FOR THIS SESSION)" in armed_prompt
    assert "up to 18 `cad_inspect` close-up shots" in armed_prompt
    assert "capture_active_closeup" in armed_prompt
    assert "encouraged" in armed_prompt.lower()
    assert "cad_mesh_path" in armed_prompt

    # Unarmed session omits ACTIVE VISION RIG CONTROL while keeping reviewer encouragement
    (sdir / "session.json").write_text(json.dumps({"id": scan_id, "active_vision_armed": False}), encoding="utf-8")
    asyncio.run(
        cad_routes.api_cad_agent_request_changes(
            job_id,
            {"instructions": "Double check hole pitch."},
        )
    )
    unarmed_prompt = (job_dir / "change_request_2.md").read_text(encoding="utf-8")
    assert "ACTIVE VISION RIG CONTROL" not in unarmed_prompt
    assert "PART FLIP REQUEST (PREFER FLIPPING OVER GUESSING)" in unarmed_prompt
    assert "IS allowed to use OrbitScan MCP" in unarmed_prompt
    assert "encouraged" in unarmed_prompt.lower()


def test_request_part_flip_mcp_validation_and_http_notification_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    from backend import active_vision_routes, notifier, server

    # 1. MCP validation rejects bad inputs before network call
    with pytest.raises(ValueError):
        mcp_mesh_tools.request_part_flip("../escape", reason="Need flip")
    with pytest.raises(ValueError):
        mcp_mesh_tools.request_part_flip("scan_flip_1", reason="   ")
    with pytest.raises(ValueError):
        mcp_mesh_tools.request_part_flip("scan_flip_1", reason="Need flip", next_action="bogus")

    captured_req: Dict[str, Any] = {}

    def _fake_http(method: str, path: str, payload: Dict[str, Any] | None = None, **_kw: Any) -> Dict[str, Any]:
        captured_req.update({"method": method, "path": path, "payload": payload})
        return {"ok": True}

    monkeypatch.setattr(mcp_mesh_tools, "_active_vision_http_request", _fake_http)
    res_mcp = mcp_mesh_tools.request_part_flip(
        "scan_flip_1",
        reason="Need underside view\x00",
        target_orientation="Flip 180 deg",
        missing_features=["internal ribs", "wall thickness"],
        next_action="pass2_scan",
    )
    assert res_mcp == {"ok": True}
    assert captured_req == {
        "method": "POST",
        "path": "/api/sessions/scan_flip_1/active-vision/request-flip",
        "payload": {
            "reason": "Need underside view",
            "target_orientation": "Flip 180 deg",
            "missing_features": ["internal ribs", "wall thickness"],
            "next_action": "pass2_scan",
        },
    }

    # 2. Backend endpoints persist flip request, notify user even when rig unarmed, and ack flipped/dismissed
    scans_dir = tmp_path / "scans"
    sid = "scan_flip_api"
    sdir = scans_dir / sid
    sdir.mkdir(parents=True)
    (sdir / "session.json").write_text(
        json.dumps({"id": sid, "name": "Housing Cover", "frames": [], "active_vision_armed": False}),
        encoding="utf-8",
    )
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)

    notified: List[Dict[str, Any]] = []

    async def _fake_notify(event_type: str, session_id: str, title: str, body: str, **kwargs: Any) -> Dict[str, Any]:
        notified.append({"event_type": event_type, "session_id": session_id, "title": title, "body": body, **kwargs})
        return {"ok": True, "channels": ["macos"]}

    monkeypatch.setattr(notifier, "notify_event", _fake_notify)
    assert notifier.EVENT_TOGGLE_KEY["part_flip_requested"] == "notify_need_help"
    assert active_vision_routes.router is not None

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        r_bad = client.post(f"/api/sessions/{sid}/active-vision/request-flip", json={"reason": "   "})
        assert r_bad.status_code == 400

        r_ok = client.post(
            f"/api/sessions/{sid}/active-vision/request-flip",
            json={
                "reason": "Underside cavities are hidden on platter",
                "missing_features": ["bottom bosses", "rib thickness"],
                "next_action": "closeup_photos",
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        body = r_ok.json()
        assert body["ok"] is True
        assert body["flip_request"]["status"] == "pending"
        assert body["flip_request"]["missing_features"] == ["bottom bosses", "rib thickness"]
        assert len(notified) == 1
        assert notified[0]["event_type"] == "part_flip_requested"
        assert "Housing Cover" in notified[0]["title"]

        st = client.get(f"/api/sessions/{sid}/active-vision/status")
        assert st.status_code == 200
        assert st.json()["part_flip_request"]["status"] == "pending"

        r_ack = client.post(
            f"/api/sessions/{sid}/active-vision/flip-ack",
            json={"status": "flipped", "user_note": "Turned upside down"},
        )
        assert r_ack.status_code == 200, r_ack.text
        assert r_ack.json()["flip_request"]["status"] == "flipped"
        assert r_ack.json()["flip_request"]["user_note"] == "Turned upside down"

        st2 = client.get(f"/api/sessions/{sid}/active-vision/status")
        assert st2.json()["part_flip_request"]["status"] == "flipped"

        r_dis = client.post(f"/api/sessions/{sid}/active-vision/flip-ack", json={"status": "dismissed"})
        assert r_dis.status_code == 200
        assert r_dis.json()["flip_request"]["status"] == "dismissed"


def test_mcp_and_provider_schemas_allow_continuous_zoom_0_5_to_8_0(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP tools and CAD provider schemas accept any zoom factor in [0.5, 8.0]."""
    specs = {t["name"]: t["inputSchema"]["properties"] for t in mcp_mesh_tools.MCP_TOOLS_SPEC}
    assert specs["plan_nbv_views"]["prefer_closeup_zoom"]["minimum"] == 0.5
    assert specs["plan_nbv_views"]["prefer_closeup_zoom"]["maximum"] == 8.0
    assert specs["capture_active_closeup"]["zoom_factor"]["minimum"] == 0.5
    assert specs["capture_active_closeup"]["zoom_factor"]["maximum"] == 8.0
    assert specs["overlay_cad_on_closeup"]["zoom_factor"]["minimum"] == 0.5
    assert specs["overlay_cad_on_closeup"]["zoom_factor"]["maximum"] == 8.0

    from backend.cad_agent import providers

    prov_specs = {t["name"]: t["parameters"]["properties"] for t in providers._ACTIVE_VISION_DIRECT_TOOL_SPECS}
    assert prov_specs["capture_active_closeup"]["zoom_factor"]["minimum"] == 0.5
    assert prov_specs["capture_active_closeup"]["zoom_factor"]["maximum"] == 8.0
    assert prov_specs["overlay_cad_on_closeup"]["zoom_factor"]["minimum"] == 0.5
    assert prov_specs["overlay_cad_on_closeup"]["zoom_factor"]["maximum"] == 8.0

    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        mcp_mesh_tools,
        "_active_vision_http_request",
        lambda method, path, payload=None, **_kw: seen.append({"path": path, "payload": payload}) or {"ok": True},
    )
    for z in (0.5, 1.0, 3.25, 4.0, 6.75, 8.0):
        mcp_mesh_tools.capture_active_closeup("sess_zoom", turntable_deg=0.0, arm_deg=35.0, zoom_factor=z)
    mcp_mesh_tools.plan_nbv_views("sess_zoom", prefer_closeup_zoom=7.5)
    assert [e["payload"]["zoom_factor"] for e in seen[:6]] == [0.5, 1.0, 3.25, 4.0, 6.75, 8.0]
    assert seen[6]["payload"]["prefer_closeup_zoom"] == 7.5


def test_t3_cad_job_pauses_on_pending_part_flip_and_resumes_on_ack(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    import time
    from fastapi.testclient import TestClient

    from backend import process_launcher, server
    from backend.cad_agent import runners as cad_runners

    scans_dir = tmp_path / "scans"
    sid = "scan_flip_t3"
    job_id = "cad_flip_t3_01"
    sdir = scans_dir / sid
    job_dir = sdir / "cad_job" / job_id
    job_dir.mkdir(parents=True)
    (sdir / "session.json").write_text(
        json.dumps(
            {
                "id": sid,
                "name": "Flip Housing",
                "frames": [],
                "active_vision_armed": True,
                "part_flip_request": {
                    "id": "flip_01",
                    "status": "pending",
                    "reason": "Need underside bosses",
                    "target_orientation": "Flip upside down 180 deg",
                    "missing_features": ["bosses"],
                    "next_action": "closeup_photos",
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_runners, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_runners, "_find_t3_bin", lambda: "/fake/t3")
    monkeypatch.setattr(cad_runners, "emit_cad_job_updated", lambda _j: None)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    job: Dict[str, Any] = {
        "id": job_id,
        "scan_id": sid,
        "thread_id": "thread:test:flip",
        "status": "running",
        "stage": "executing_cad",
        "progress": 0.5,
        "started_epoch": time.time(),
        "log": [],
        "chat_events": [],
    }
    monkeypatch.setitem(cad_runners._JOBS, job_id, job)

    async def _fast_sleep(_s: float) -> None:
        return None

    poll_state = {"calls": 0}
    sent_cmds: List[List[str]] = []

    def _fake_run_cmd(cmd: List[str], **_kw: Any) -> Any:
        if cmd[1:3] == ["thread", "show"]:
            poll_state["calls"] += 1
            if poll_state["calls"] == 1:
                # Agent requested part flip and ended turn cleanly -> must pause in waiting_input
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(
                        {
                            "thread": {"status": "completed", "activeRunId": None, "pendingRequestCount": 0},
                            "messages": [{"role": "assistant", "text": "Please flip the part."}],
                        }
                    ),
                    stderr="",
                )
            if poll_state["calls"] == 2:
                # Flip ack just fired (grace period active) -> must keep polling until new run finishes
                (sdir / "session.json").write_text(
                    json.dumps(
                        {
                            "id": sid,
                            "name": "Flip Housing",
                            "frames": [],
                            "active_vision_armed": True,
                            "part_flip_request": {"id": "flip_01", "status": "flipped"},
                        }
                    ),
                    encoding="utf-8",
                )
                cad_runners.mark_part_flip_resuming(sid, grace_s=30.0)
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(
                        {
                            "thread": {"status": "idle", "activeRunId": None, "pendingRequestCount": 0},
                            "messages": [{"role": "assistant", "text": "Please flip the part."}],
                        }
                    ),
                    stderr="",
                )
            if poll_state["calls"] == 3:
                # Resumed turn is running -> clears grace window
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(
                        {
                            "thread": {"status": "running", "activeRunId": "run_2", "pendingRequestCount": 0},
                            "messages": [{"role": "assistant", "text": "Inspecting flipped side..."}],
                        }
                    ),
                    stderr="",
                )
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "thread": {"status": "completed", "activeRunId": None, "pendingRequestCount": 0},
                        "messages": [{"role": "assistant", "text": "Finished rebuilt_cad_mm.stl"}],
                    }
                ),
                stderr="",
            )
        sent_cmds.append(cmd)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(process_launcher, "run_cmd", _fake_run_cmd)

    # First check: _poll_t3_thread_live holds waiting_input on pending flip, honors grace window, then finishes
    seen_waiting: List[tuple[str, bool]] = []
    orig_emit = cad_runners.emit_cad_job_updated

    def _capture_emit(j: Dict[str, Any]) -> None:
        seen_waiting.append((str(j.get("status")), j.get("waiting_for_part_flip") is True))
        orig_emit(j)

    monkeypatch.setattr(cad_runners, "emit_cad_job_updated", _capture_emit)
    final_reply = asyncio.run(
        cad_runners._poll_t3_thread_live(
            job=job,
            job_dir=job_dir,
            t3_bin="/fake/t3",
            t3_env={},
            thread_id="thread:test:flip",
        )
    )
    assert final_reply == "Finished rebuilt_cad_mm.stl"
    assert ("waiting_input", True) in seen_waiting
    assert poll_state["calls"] == 4

    # Second check: flip-ack sends `t3 thread send` when resume_agent is true (default), skips when false
    job["status"] = "waiting_input"
    job["waiting_for_part_flip"] = True
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        r_skip = client.post(
            f"/api/sessions/{sid}/active-vision/flip-ack",
            json={"status": "flipped", "resume_agent": False},
        )
        assert r_skip.status_code == 200
        assert r_skip.json()["cad_job_resumed"] == {"resumed": False, "reason": "skipped_by_caller"}
        assert sent_cmds == []

        r_res = client.post(
            f"/api/sessions/{sid}/active-vision/flip-ack",
            json={"status": "flipped", "user_note": "Flipped cleanly"},
        )
        assert r_res.status_code == 200
        assert r_res.json()["cad_job_resumed"] == {
            "resumed": True,
            "job_id": job_id,
            "thread_id": "thread:test:flip",
        }
        assert len(sent_cmds) == 1
        assert sent_cmds[0][:5] == ["/fake/t3", "thread", "send", "--", "thread:test:flip"]
        assert "Flipped cleanly" in sent_cmds[0][5]
        assert job["status"] == "running"
        assert job["waiting_for_part_flip"] is False
