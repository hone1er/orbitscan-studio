# SPDX-License-Identifier: AGPL-3.0-or-later
"""The AI sees the scan, is told what it got wrong, and the closest attempt is the one that is kept."""

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
import trimesh
from PIL import Image

import backend.cad_agent as cad_agent
from backend import cad_vision

L_SHAPE = (((60, 30, 8), (0, 0, 4)), ((8, 30, 40), (-26, 0, 28)))


def _l_bracket(mirrored: bool = False, offset: tuple = (0.0, 0.0, 0.0)) -> trimesh.Trimesh:
    """A base plate with an upright on the -X side (or the +X side when mirrored)."""
    parts = []
    for size, (x, y, z) in L_SHAPE:
        box = trimesh.creation.box(size)
        box.apply_translation((-x if mirrored else x, y, z))
        parts.append(box)
    mesh = trimesh.boolean.union(parts, engine="manifold")
    mesh.apply_translation(offset)
    return mesh


def test_pictures_and_text_use_one_frame_wherever_the_scan_sits(tmp_path: Path) -> None:
    scan = tmp_path / "scan.stl"
    _l_bracket(offset=(100.0, -40.0, 12.0)).export(scan)

    text = cad_vision.describe_geometry(
        scan,
        [{"kind": "bore_hole", "diameter_mm": 5.0, "center_xy_mm": [110.0, -40.0], "z_range_mm": [13.0, 19.0]}],
    )
    assert "Size: X 60.0, Y 30.0, Z 48.0" in text
    assert "centre X 10.0 Y 0.0, seen from Z 1.0 to 7.0" in text

    for render in (cad_vision.render_reference_views, cad_vision.render_sections):
        out = render(scan, tmp_path / f"{render.__name__}.png")
        with Image.open(out) as img:
            assert len(img.getcolors(maxcolors=1 << 24) or []) > 5, "the picture is blank"


def test_feedback_shows_a_part_built_backwards(tmp_path: Path) -> None:
    scan, cad = tmp_path / "scan.stl", tmp_path / "cad.stl"
    _l_bracket(offset=(50.0, 0.0, 0.0)).export(scan)
    _l_bracket(mirrored=True).export(cad)

    text = cad_vision.describe_mismatch(scan, cad, {"p95_mm": 9.0, "max_mm": 20.0})
    missing, extra = text.split("- CAD surface that is not on the scan:")
    assert "X -30..-20" in missing, "the missing upright is on the -X side"
    assert "X 20..30" in extra, "the extra upright is on the +X side"



def _run_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: List[Any]
) -> tuple[Dict[str, Any], Path, List[Dict[str, Any]]]:
    """Run a direct-model job. Each answer is the mesh that attempt builds, or an exception the AI call raises."""
    scans = tmp_path / "scans"
    sdir = scans / "scan_retry"
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True)
    _l_bracket().export(out_dir / "calibrated_part_mm.stl")
    (sdir / "session.json").write_text(json.dumps({
        "id": "scan_retry", "name": "Bracket",
        "metrology": {"calibrated": True, "calibration_method": "handheld_known_dimension"},
    }))
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans)
    calls: List[Dict[str, Any]] = []

    async def fake_ai(**kwargs: Any) -> str:
        answer = answers[len(calls)]
        calls.append(kwargs)
        if isinstance(answer, Exception):
            raise answer
        return f"```openscad\n// attempt {len(calls)}\ncube(1);\n```"

    def fake_execute(adapter: str, script: str, job_dir: Path, **_: Any) -> Dict[str, Any]:
        stl = Path(job_dir) / "rebuilt_cad_mm.stl"
        assert not stl.exists(), "an earlier attempt's model is still in place"
        answers[len(calls) - 1].export(stl)
        (Path(job_dir) / "model.scad").write_text(script)
        return {"ok": True, "output_stl": str(stl)}

    monkeypatch.setattr(cad_agent, "_call_ai_provider_for_cad_script", fake_ai)
    monkeypatch.setattr(cad_agent, "execute_cad_script", fake_execute)
    monkeypatch.setattr(cad_agent, "_verify_openscad_source_matches_stl", lambda *a, **k: (True, ""))

    job_id = "job_retry"
    job: Dict[str, Any] = {"id": job_id, "scan_id": "scan_retry", "status": "running", "log": [], "artifacts": [],
                           "require_review": False}
    monkeypatch.setitem(cad_agent._JOBS, job_id, job)
    asyncio.run(cad_agent._run_cad_agent_job(
        job_id, "scan_retry", sdir, out_dir / "calibrated_part_mm.stl",
        part_name="Bracket", material="PETG", real_measurement_mm="", notes="", ai_provider="openai",
        model="m", base_url="https://api.openai.com/v1", api_key="k", cad_adapter="openscad", cad_settings={},
    ))
    return job, sdir / "cad_job" / job_id, calls


def test_wrong_shape_is_sent_back_with_a_picture_and_fixed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job, job_dir, calls = _run_job(tmp_path, monkeypatch, [_l_bracket(mirrored=True).apply_scale([1, 1, 0.5]), _l_bracket()])

    assert job["status"] == "completed", job["log"]
    assert len(calls) == 2
    names0 = [p.name for p in calls[0]["image_paths"]]
    assert names0 == ["scan_reference_views.png", "face_relief_sheet.png", "scan_sections.png"]
    assert calls[1]["image_paths"][0].name == "attempt1_vs_scan.png"
    assert all(p.is_file() for call in calls for p in call["image_paths"])
    assert "does not match the scan" in calls[1]["user_prompt"] and "// attempt 1" in calls[1]["user_prompt"]
    assert "// attempt 2" in (job_dir / "model.scad").read_text()


def test_closest_attempt_is_kept_with_its_own_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    close = _l_bracket().apply_scale([1.0, 1.0, 1.2])
    far = trimesh.creation.box((60, 30, 48), transform=trimesh.transformations.translation_matrix((0, 0, 24)))
    job, job_dir, calls = _run_job(tmp_path, monkeypatch, [close, far, far, far])

    assert len(calls) == 4, "allows recovery retries and stops after three non-improving attempts"
    assert job["status"] == "failed" and not job["promoted"]
    assert "// attempt 1" in (job_dir / "model.scad").read_text()
    kept = trimesh.load(job_dir / "rebuilt_cad_mm.stl", force="mesh")
    assert kept.extents[2] == pytest.approx(48 * 1.2, abs=0.1)
    session = json.loads((job_dir.parent.parent / "session.json").read_text())
    assert session["last_cad_attempt"]["grade"] == "FAIL"


def test_failed_correction_request_keeps_the_first_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job, job_dir, calls = _run_job(
        tmp_path, monkeypatch, [_l_bracket().apply_scale([1, 1, 1.3]), RuntimeError("quota exceeded")]
    )
    assert len(calls) == 2
    assert (job_dir / "rebuilt_cad_mm.stl").is_file()
    assert "failed QA" in job["error"], "reports the model's quality, not the failed request"


def test_handoff_says_where_the_scale_came_from(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, job_dir, calls = _run_job(tmp_path, monkeypatch, [_l_bracket()])
    prompt = calls[0]["user_prompt"]
    assert len(calls) == 1
    assert "aruco_calibrated=`False`, scaled_to_user_dimension=`True`" in prompt
    assert "use calibrated ArUco scale" not in prompt


def test_gemini_retries_a_cut_off_reply_with_less_thinking(monkeypatch):
    import asyncio
    import json

    import httpx

    from backend import cad_agent

    def ask(replies, **kwargs):
        levels = []

        def handler(request: httpx.Request) -> httpx.Response:
            config = json.loads(request.content).get("generationConfig") or {}
            levels.append((config.get("thinkingConfig") or {}).get("thinkingLevel"))
            status, reason = replies[len(levels) - 1]
            if status == 0:
                raise httpx.ReadError("")
            if status != 200:
                return httpx.Response(status, json={"error": {"message": "unknown setting"}})
            return httpx.Response(200, json={"candidates": [{"finishReason": reason, "content": {"parts": [{"text": "script"}]}}]})

        with monkeypatch.context() as m:
            real = httpx.AsyncClient
            m.setattr(cad_agent.httpx, "AsyncClient", lambda *a, **kw: real(transport=httpx.MockTransport(handler)))
            try:
                text = asyncio.run(cad_agent._call_ai_provider_for_cad_script(
                    "google_gemini", "gemini-4-neon", "https://generativelanguage.googleapis.com/v1beta", "k", "sys", "user", **kwargs
                ))
            except RuntimeError as exc:
                text = str(exc)
        return text, levels

    assert ask([(200, "STOP")]) == ("script", [None])
    assert ask([(200, "MAX_TOKENS"), (200, "STOP")]) == ("script", [None, "low"])
    assert ask([(200, "STOP")], brief_thinking=True) == ("script", ["low"])
    # Older models refuse the setting
    assert ask([(400, ""), (200, "STOP")], brief_thinking=True) == ("script", ["low", None])
    text, levels = ask([(200, "MAX_TOKENS"), (400, "")])
    assert "truncated" in text and levels == [None, "low"]
    text, levels = ask([(200, "MAX_TOKENS"), (200, "MAX_TOKENS")])
    assert "truncated" in text and levels == [None, "low"]
    assert "truncated" in ask([(200, "MAX_TOKENS")], brief_thinking=True)[0]
    # A dropped connection carries no message of its own
    assert ask([(0, ""), (200, "STOP")]) == ("script", [None, "low"])
    text, levels = ask([(0, ""), (0, "")])
    assert "did not finish" in text and levels == [None, "low"]
    assert cad_agent._error_text(httpx.ReadError("")) == "Connection problem (ReadError)"
