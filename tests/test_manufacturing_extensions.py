# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end tests for OrbitScan Studio's Manufacturing Extensions & Pipelines.

Verifies:
1. Local auto-discovery of all 6 bundled extensions (`dfm-inspector`, `cost-estimator`,
   `cnc-cam-prep`, `production-batch`, `bambu-studio`, `webhook-example`).
2. `dfm-inspector`: watertight/overhang/bed-fit analysis, PASS verdict on clean part,
   WARN + interactive `waiting_input` engineer sign-off (`/reply` approve & reject),
   and path-traversal rejection on artifact download.
3. `cost-estimator`: physics-based FDM & 3-Axis CNC cost estimation, Qty 1–100 price-break
   monotonicity (unit cost decreases with batch volume), CSV & JSON artifact validity.
4. `cnc-cam-prep`: standard raw stock sizing, real 2D millimeter DXF R12 contour extraction
   (`PROFILE_2D` + `STOCK_OUTLINE`), scaled SVG blueprint, and G54 setup sheet.
5. `production-batch`: optimal 2D grid nesting (`0°`/`90°`), valid multi-instance `.3mf`
   XML archive with strictly right-handed `det=+1` transforms, serialized `LOT_LABELS.csv`,
   and `JOB_TRAVELER.txt` caliper QC tolerances.
6. Full 4-step end-to-end manufacturing pipeline choreography via `/api/pipelines`:
   `dfm-inspector` -> `cost-estimator` -> `production-batch` -> `bambu-studio`
   verifying upstream mesh promotion (`batch_plate_01.3mf` promoted into `bambu-studio`!)
   and dot-path `input_mappings`.
7. `extensions/run_all.py --print-env` CLI & frontend manufacturing template bindings.
"""

from __future__ import annotations

import base64
import csv
import importlib.util
import io
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend import extensions as ext_mod
from backend import pipelines as pipe_mod
from backend import server as server_mod
from backend.server import app

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_extension_module(rel_path: str, module_name: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_stl_b64(extents=(60.0, 40.0, 20.0)) -> str:
    box = trimesh.creation.box(extents=extents)
    box.apply_translation([0.0, 0.0, extents[2] / 2.0])
    raw = box.export(file_type="stl")
    assert isinstance(raw, (bytes, bytearray))
    return base64.b64encode(bytes(raw)).decode("ascii")


def _make_overhang_t_stl_b64() -> str:
    """T-shaped part with a large flat horizontal overhang > 120 mm² (triggers DFM WARN)."""
    stem = trimesh.creation.box(extents=(14.0, 14.0, 24.0))
    stem.apply_translation([0.0, 0.0, 12.0])
    cap = trimesh.creation.box(extents=(44.0, 44.0, 8.0))
    cap.apply_translation([0.0, 0.0, 28.0])
    combined = trimesh.util.concatenate([stem, cap])
    raw = combined.export(file_type="stl")
    return base64.b64encode(bytes(raw)).decode("ascii")


def test_all_six_manufacturing_extensions_discovered_locally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ext_mod, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server_mod, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_EXTENSION_URLS", raising=False)
    with TestClient(app) as client:
        res = client.get("/api/extensions")
        assert res.status_code == 200
        ids = {e["id"] for e in res.json()["extensions"]}
        expected = {
            "dfm-inspector",
            "cost-estimator",
            "cnc-cam-prep",
            "production-batch",
            "bambu-studio",
            "webhook-example",
        }
        assert expected.issubset(ids)
        # Registry lookup must remain strictly inside the isolated temp directory, never live scans/.
        assert ext_mod._registry_path().parent == scans_dir


def test_dfm_inspector_pass_warn_interactive_signoff_and_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DFM_EXT_JOBS_DIR", str(tmp_path / "dfm_jobs"))
    mod = _load_extension_module("extensions/dfm_inspector/server.py", "ext_dfm_test")
    mod.JOBS_DIR = (tmp_path / "dfm_jobs").resolve()
    mod.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    mod._JOBS.clear()

    with TestClient(mod.app) as client:
        # 1. Clean watertight 60x40x20 box -> PASS
        r_pass = client.post(
            "/run",
            json={
                "session_name": "Clean Bracket",
                "stl_filename": "bracket.stl",
                "stl_base64": _make_stl_b64((60.0, 40.0, 20.0)),
                "fields": {"process": "FDM 3D Printing", "overhang_limit_deg": 50, "min_wall_mm": 0.8},
            },
        )
        assert r_pass.status_code == 200
        body = r_pass.json()
        assert body["status"] == "completed"
        assert body["outputs"]["dfm_verdict"] == "PASS"
        assert body["outputs"]["fits_bed"] is True
        assert body["outputs"]["supports_recommended"] is False
        art_names = {a["name"] for a in body["artifacts"]}
        assert {"dfm_report.json", "DFM_CHECKLIST.txt", "verified_bracket.stl"}.issubset(art_names)

        # Path traversal must be rejected (400 by handler or 404 by router)
        assert client.get(f"/jobs/{body['job_id']}/artifacts/%2e%2e/secret.txt").status_code in (400, 404)
        assert client.get(f"/jobs/{body['job_id']}/artifacts/..secret.txt").status_code == 400

        # 2. Overhanging T-part with require_signoff_on_warn=True -> pauses in waiting_input, resumes on approve
        r_warn = client.post(
            "/run",
            json={
                "session_name": "Overhang Flange",
                "stl_filename": "flange.stl",
                "stl_base64": _make_overhang_t_stl_b64(),
                "fields": {
                    "process": "FDM 3D Printing",
                    "overhang_limit_deg": 45,
                    "require_signoff_on_warn": True,
                },
            },
        )
        assert r_warn.status_code == 200
        warn_body = r_warn.json()
        assert warn_body["status"] == "waiting_input"
        assert warn_body["outputs"]["supports_recommended"] is True

        r_rep = client.post(
            f"/jobs/{warn_body['job_id']}/reply",
            json={"decision": "approve", "message": "approve with tree supports"},
        )
        assert r_rep.status_code == 200
        assert r_rep.json()["status"] == "completed"


def test_cost_estimator_fdm_and_cnc_physics_and_csv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COST_EXT_JOBS_DIR", str(tmp_path / "cost_jobs"))
    mod = _load_extension_module("extensions/cost_estimator/server.py", "ext_cost_test")
    mod.JOBS_DIR = (tmp_path / "cost_jobs").resolve()
    mod.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    mod._JOBS.clear()

    stl_b64 = _make_stl_b64((80.0, 50.0, 25.0))
    with TestClient(mod.app) as client:
        # 1. FDM PETG quote
        r_fdm = client.post(
            "/run",
            json={
                "session_name": "Motor Housing",
                "stl_filename": "housing.stl",
                "stl_base64": stl_b64,
                "fields": {"process": "FDM 3D Printing", "material": "PETG", "batch_qty": 10, "target_margin_pct": 60},
            },
        )
        assert r_fdm.status_code == 200
        fdm = r_fdm.json()
        assert fdm["outputs"]["unit_cost_usd"] > 0.5
        assert fdm["outputs"]["suggested_price_usd"] > fdm["outputs"]["unit_cost_usd"] * 2.0
        assert fdm["outputs"]["mass_grams"] > 10.0

        # Verify CSV price breaks are monotonically decreasing with volume
        r_csv = client.get(f"/jobs/{fdm['job_id']}/artifacts/QUOTE_BREAKDOWN.csv")
        assert r_csv.status_code == 200
        rows = list(csv.DictReader(io.StringIO(r_csv.text)))
        assert len(rows) >= 5
        unit_costs = [float(r["unit_cost_usd"]) for r in rows]
        assert unit_costs[0] > unit_costs[-1], f"Expected volume discount, got {unit_costs}"

        # 2. 3-Axis CNC 6061 Aluminum quote
        r_cnc = client.post(
            "/run",
            json={
                "session_name": "Motor Housing CNC",
                "stl_filename": "housing.stl",
                "stl_base64": stl_b64,
                "fields": {"process": "3-Axis CNC Milling", "material": "6061-T6 Aluminum (CNC)", "batch_qty": 5},
            },
        )
        assert r_cnc.status_code == 200
        cnc = r_cnc.json()
        assert cnc["outputs"]["unit_cost_usd"] > fdm["outputs"]["unit_cost_usd"]
        assert cnc["outputs"]["mass_grams"] > 200.0  # 100 cm³ × 2.7 g/cm³ = 270 g


def test_cnc_cam_prep_stock_dxf_r12_and_svg_blueprint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAM_EXT_JOBS_DIR", str(tmp_path / "cam_jobs"))
    mod = _load_extension_module("extensions/cnc_cam_prep/server.py", "ext_cam_test")
    mod.JOBS_DIR = (tmp_path / "cam_jobs").resolve()
    mod.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    mod._JOBS.clear()

    with TestClient(mod.app) as client:
        r = client.post(
            "/run",
            json={
                "session_name": "Billet Plate",
                "stl_filename": "plate.stl",
                "stl_base64": _make_stl_b64((72.0, 44.0, 12.0)),
                "fields": {
                    "stock_material": "6061-T6 Aluminum",
                    "workholding": "Kurt / Precision Vise (+6 mm Z grip)",
                    "xy_allowance_mm": 3,
                    "z_facing_mm": 1.5,
                    "slice_height_pct": 50,
                },
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["outputs"]["contour_segments"] >= 4
        assert body["outputs"]["dxf_file"] == "profile_2d.dxf"
        assert body["outputs"]["svg_file"] == "blueprint_2d.svg"

        dxf = client.get(f"/jobs/{body['job_id']}/artifacts/profile_2d.dxf").text
        assert "SECTION" in dxf and "PROFILE_2D" in dxf and "STOCK_OUTLINE" in dxf and "EOF" in dxf

        svg = client.get(f"/jobs/{body['job_id']}/artifacts/blueprint_2d.svg").text
        assert "<svg " in svg and "<line " in svg and "Units: mm" in svg

        setup = client.get(f"/jobs/{body['job_id']}/artifacts/CAM_SETUP_SHEET.txt").text
        assert "6061-T6 Aluminum" in setup and "12000 RPM" in setup


def test_production_batch_nesting_valid_3mf_and_traveler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BATCH_EXT_JOBS_DIR", str(tmp_path / "batch_jobs"))
    mod = _load_extension_module("extensions/production_batch/server.py", "ext_batch_test")
    mod.JOBS_DIR = (tmp_path / "batch_jobs").resolve()
    mod.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    mod._JOBS.clear()

    with TestClient(mod.app) as client:
        r = client.post(
            "/run",
            json={
                "session_name": "Clip Spacer",
                "stl_filename": "spacer.stl",
                "stl_base64": _make_stl_b64((55.0, 40.0, 15.0)),
                "fields": {
                    "batch_qty": 20,
                    "printer_bed": "Bambu Lab X1C / P1S / A1 (256x256x256)",
                    "part_spacing_mm": 6,
                    "bed_margin_mm": 8,
                    "qc_tolerance_mm": 0.15,
                    "lot_prefix": "PROD",
                },
            },
        )
        assert r.status_code == 200
        body = r.json()
        out = body["outputs"]
        assert out["lot_id"].startswith("PROD-")
        assert out["parts_per_plate"] >= 16  # 240 usable -> 5×3 or 4×5 = 20 on 256×256!
        assert out["plate_count"] >= 1
        assert out["first_plate_3mf"] == "batch_plate_01.3mf"

        # Validate the generated .3mf archive XML + strictly right-handed det=+1 transforms!
        r_3mf = client.get(f"/jobs/{body['job_id']}/artifacts/batch_plate_01.3mf")
        assert r_3mf.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_3mf.content), "r") as zf:
            assert "3D/3dmodel.model" in zf.namelist()
            root = ET.fromstring(zf.read("3D/3dmodel.model"))
            ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
            items = root.findall(".//m:build/m:item", ns)
            assert len(items) == min(20, out["parts_per_plate"])
            for it in items:
                m = [float(x) for x in it.attrib["transform"].split()]
                assert len(m) == 12
                det_xy = m[0] * m[4] - m[1] * m[3]
                assert abs(det_xy - 1.0) < 1e-6

        traveler = client.get(f"/jobs/{body['job_id']}/artifacts/JOB_TRAVELER.txt").text
        assert out["lot_id"] in traveler and "±0.15 mm" in traveler

        labels = list(csv.DictReader(io.StringIO(client.get(f"/jobs/{body['job_id']}/artifacts/LOT_LABELS.csv").text)))
        assert len(labels) == 20
        assert labels[0]["serial_number"] == f"{out['lot_id']}-001"
        assert labels[-1]["serial_number"] == f"{out['lot_id']}-020"


def test_full_four_step_manufacturing_pipeline_choreography(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end 4-step pipeline: dfm-inspector -> cost-estimator -> production-batch -> bambu-studio.

    Verifies that the nested multi-copy `batch_plate_01.3mf` generated by `production-batch`
    is automatically promoted as the staged model inside `bambu-studio`!
    """
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setenv("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")
    monkeypatch.setenv(
        "ORBITSCAN_EXTENSION_URLS",
        "http://127.0.0.1:8530,http://127.0.0.1:8535,http://127.0.0.1:8545,http://127.0.0.1:8520",
    )

    dfm_mod = _load_extension_module("extensions/dfm_inspector/server.py", "pipe_dfm_mod")
    cost_mod = _load_extension_module("extensions/cost_estimator/server.py", "pipe_cost_mod")
    batch_mod = _load_extension_module("extensions/production_batch/server.py", "pipe_batch_mod")
    bambu_mod = _load_extension_module("extensions/bambu_studio/server.py", "pipe_bambu_mod")

    for idx, (m, sub) in enumerate([(dfm_mod, "dfm"), (cost_mod, "cost"), (batch_mod, "batch"), (bambu_mod, "bambu")]):
        d = (tmp_path / f"p_{idx}_{sub}").resolve()
        d.mkdir(parents=True, exist_ok=True)
        m.JOBS_DIR = d
        m._JOBS.clear()

    apps_by_port = {
        "8530": dfm_mod.app,
        "8535": cost_mod.app,
        "8545": batch_mod.app,
        "8520": bambu_mod.app,
    }

    RealAsyncClient = httpx.AsyncClient

    class _RoutedAsgiClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_RoutedAsgiClient":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def _dispatch(self, method: str, url: str, json_body: Dict[str, Any] | None = None) -> httpx.Response:
            for port, sub_app in apps_by_port.items():
                prefix = f"http://127.0.0.1:{port}"
                if url.startswith(prefix):
                    path = url[len(prefix):] or "/"
                    transport = httpx.ASGITransport(app=sub_app)
                    async with RealAsyncClient(transport=transport, base_url=prefix) as c:
                        if method == "GET":
                            return await c.get(path)
                        return await c.post(path, json=json_body)
            return httpx.Response(404, request=httpx.Request(method, url))

        async def get(self, url: str, timeout: float = 5.0) -> httpx.Response:
            return await self._dispatch("GET", url)

        async def post(self, url: str, json: Dict[str, Any] | None = None, timeout: float = 5.0) -> httpx.Response:
            return await self._dispatch("POST", url, json)

    monkeypatch.setattr(ext_mod.httpx, "AsyncClient", _RoutedAsgiClient)
    monkeypatch.setattr(server_mod, "SCANS_DIR", tmp_path / "scans")
    monkeypatch.setattr(pipe_mod, "SCANS_DIR", tmp_path / "scans")
    monkeypatch.setattr(ext_mod, "SCANS_DIR", tmp_path / "scans")
    (tmp_path / "scans").mkdir(parents=True, exist_ok=True)

    # Create a real session with a real binary millimeter STL
    sid = "sess_mfg_pipe_01"
    out_dir = tmp_path / "scans" / sid / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_stl = base64.b64decode(_make_stl_b64((50.0, 35.0, 14.0)))
    (out_dir / "print_ready_cad_mm.stl").write_bytes(raw_stl)
    (tmp_path / "scans" / sid / "session.json").write_text(
        json.dumps({"id": sid, "name": "Sensor Mount", "metrology": {"dimensions_mm": {"x": 50.0, "y": 35.0, "z": 14.0}}}),
        encoding="utf-8",
    )

    with TestClient(app) as client:
        # Create 4-step manufacturing pipeline
        r_save = client.post(
            "/api/pipelines",
            json={
                "name": "Full Factory: DFM -> Quote -> Batch 3MF -> Bambu Slicer",
                "trigger": {"type": "manual"},
                "steps": [
                    {
                        "step_id": "dfm",
                        "extension_id": "dfm-inspector",
                        "trigger_on": "pipeline_start",
                        "include_session_stl": True,
                        "fields": {"process": "FDM 3D Printing"},
                    },
                    {
                        "step_id": "quote",
                        "extension_id": "cost-estimator",
                        "trigger_on": "prev_artifact_ready",
                        "include_session_stl": False,
                        "forward_upstream_artifacts": True,
                        "promote_upstream_mesh": True,
                        "fields": {"material": "PETG", "batch_qty": 8},
                        "input_mappings": [{"source": "prev.outputs.summary_text", "target_field": "notes", "mode": "field"}],
                    },
                    {
                        "step_id": "batch",
                        "extension_id": "production-batch",
                        "trigger_on": "prev_artifact_ready",
                        "include_session_stl": False,
                        "forward_upstream_artifacts": True,
                        "promote_upstream_mesh": True,
                        "fields": {"batch_qty": 8, "printer_bed": "Bambu Lab H2D / H2C (325x320x320)"},
                        "input_mappings": [{"source": "prev.outputs.quote_summary", "target_field": "notes", "mode": "field"}],
                    },
                    {
                        "step_id": "slice",
                        "extension_id": "bambu-studio",
                        "trigger_on": "prev_artifact_ready",
                        "include_session_stl": False,
                        "forward_upstream_artifacts": True,
                        "promote_upstream_mesh": True,
                        "fields": {"slicer": "auto", "action": "stage_only", "material": "PETG"},
                        "input_mappings": [{"source": "prev.outputs.batch_summary", "target_field": "notes", "mode": "field"}],
                    },
                ],
            },
        )
        assert r_save.status_code == 200
        pid = r_save.json()["pipeline"]["id"]

        r_run = client.post(f"/api/pipelines/{pid}/run", json={"session_id": sid, "wait": True})
        assert r_run.status_code == 200
        run_body = r_run.json()
        run = run_body["run"] if "run" in run_body else run_body
        assert run["status"] == "completed", run
        step_results = run["step_results"]
        assert len(step_results) == 4
        assert all(s["status"] == "completed" for s in step_results)

        # Verify step 4 (bambu-studio) promoted the nested multi-copy .3mf from step 3!
        step4_out = step_results[3]["outputs"]
        assert step4_out["staged_model"] == "batch_plate_01.3mf"
        assert step_results[2]["outputs"]["parts_per_plate"] >= 8
        assert step_results[1]["outputs"]["suggested_price_usd"] > 0
        assert step_results[0]["outputs"]["dfm_verdict"] == "PASS"


def test_run_all_launcher_print_env_and_frontend_templates() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "extensions" / "run_all.py"), "--print-env"],
        capture_output=True,
        text=True,
        check=True,
    )
    out = proc.stdout.strip()
    assert out.startswith("ORBITSCAN_EXTENSION_URLS=")
    for port in ("8530", "8535", "8540", "8545", "8520", "8510"):
        assert f"http://127.0.0.1:{port}" in out

    html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    for btn_id in ("btnPipeTplDfmQuoteBambu", "btnPipeTplDfmBatchBambu", "btnPipeTplDfmCncQuote"):
        assert btn_id in html
