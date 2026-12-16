# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for OrbitScan Studio multi-plate .3mf packer and dynamic Print Kit APIs."""

from __future__ import annotations

import io
import json
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient

from backend.server import app
from cad.build_print_plates import (
    DEFAULT_OUT_DIR,
    VARIANT_ALIASES,
    VARIANT_ORDER,
    pack_variant_plates,
)


def test_all_variants_pack_cleanly_across_bed_sizes() -> None:
    expected_pieces = {
        "compact_manual_zero_hw": 19,
        "xl_manual_zero_hw": 46,
        "compact_motorized": 28,
        "xl_motorized": 57,
        "compact_upgrade": 10,
        "xl_upgrade": 11,
    }
    assert set(VARIANT_ORDER) == set(expected_pieces)
    for vid in VARIANT_ORDER:
        plates_220 = pack_variant_plates(vid, bed_x_mm=220.0, bed_y_mm=220.0)
        plates_h2d = pack_variant_plates(vid, bed_x_mm=325.0, bed_y_mm=320.0)
        assert sum(len(p.items) for p in plates_220) == expected_pieces[vid]
        assert sum(len(p.items) for p in plates_h2d) == expected_pieces[vid]
        assert len(plates_h2d) < len(plates_220)


def test_pregenerated_3mf_plates_are_valid_xml_and_non_empty() -> None:
    assert (DEFAULT_OUT_DIR / "README.md").is_file()
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}

    for vid in VARIANT_ORDER:
        vdir = DEFAULT_OUT_DIR / vid
        assert (vdir / "PRINT_GUIDE.md").is_file()
        assert (vdir / "plates_manifest.json").is_file()
        plate_files = sorted(vdir.glob("plate_*.3mf"))
        assert len(plate_files) >= 2

        # Spot-check first and last plate of every variant
        for pf in (plate_files[0], plate_files[-1]):
            with zipfile.ZipFile(pf, "r") as zf:
                names = set(zf.namelist())
                assert {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"} <= names
                root = ET.fromstring(zf.read("3D/3dmodel.model"))
                objs = root.findall("m:resources/m:object", ns)
                items = root.findall("m:build/m:item", ns)
                assert len(objs) >= 1
                assert len(items) >= 1
                # Verify right-handed +1 determinant on every 3MF transform
                for it in items:
                    m = [float(x) for x in it.attrib["transform"].split()]
                    assert len(m) == 12
                    det_xy = m[0] * m[4] - m[1] * m[3]
                    assert abs(det_xy - 1.0) < 1e-6


def test_print_kits_api_endpoints_and_zip_contents() -> None:
    client = TestClient(app)

    # 1. List kits for Bambu H2D (325x320) vs small A1 Mini (180x180)
    r_h2d = client.get("/api/printers/kits?printer_id=bambu_h2d_h2c")
    assert r_h2d.status_code == 200
    data_h2d = r_h2d.json()
    assert len(data_h2d["kits"]) == len(VARIANT_ORDER)
    xl_kit = next(k for k in data_h2d["kits"] if k["id"] == "xl_motorized")
    assert xl_kit["fits_printer"] is True
    assert xl_kit["plate_count"] == 11
    assert xl_kit["total_pieces"] == 57

    r_mini = client.get("/api/printers/kits?printer_id=bambu_a1_mini")
    assert r_mini.status_code == 200
    xl_mini = next(k for k in r_mini.json()["kits"] if k["id"] == "xl_motorized")
    assert xl_mini["fits_printer"] is False
    assert xl_mini["fit_error"]

    # 2. Download single .3mf plate for the complete Manual Upgradeable Lazy Susan
    exposed_ids = {k["id"] for k in data_h2d["kits"]}
    assert "compact_manual_zero_hw" in exposed_ids
    assert "lazy_susan_bearing" not in exposed_ids
    assert "lazy_susan_zero_hw" not in exposed_ids

    r_plate = client.get("/api/printers/kits/compact_manual_zero_hw/plate/1.3mf?printer_id=bambu_h2d_h2c")
    assert r_plate.status_code == 200
    assert r_plate.headers["content-type"].startswith("model/3mf")
    assert "plate_01_of_04.3mf" in r_plate.headers["content-disposition"]
    assert "attachment;" in r_plate.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r_plate.content), "r") as zf:
        assert "3D/3dmodel.model" in zf.namelist()

    # 3. Download full ready-to-print .zip kit
    r_zip = client.get("/api/printers/kits/compact_manual_zero_hw/download?printer_id=bambu_h2d_h2c")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
        names = zf.namelist()
        assert any(n.endswith("/plates/plate_01.3mf") for n in names)
        assert any(n.endswith("/PRINT_GUIDE.md") for n in names)
        assert any(n.endswith("/individual_stls/01_pedestal_base.stl") for n in names)
        assert any(n.endswith("/individual_stls/02_geared_platter.stl") for n in names)
        assert any(n.endswith("/individual_stls/15_zero_hw_glide_ring_r64.stl") for n in names)
        assert any(n.endswith("/individual_stls/17_manual_servo_bay_adapter.stl") for n in names)
        assert any(n.endswith("/calibration_mats/orbitscan_mat_standard_letter.pdf") for n in names)

    # 4. Unknown variant returns 404
    assert client.get("/api/printers/kits/nonexistent/download").status_code == 404
    assert Path("cad/print_plates/xl_manual_zero_hw/plate_01.3mf").is_file()

    # 5. Local slicer detection & loopback/token gate on open-in-slicer
    r_slicers = client.get("/api/printers/slicers")
    assert r_slicers.status_code == 200
    assert len(r_slicers.json()["slicers"]) == 3

    # TestClient peer is "testclient" (non-loopback) without token -> 403
    r_blocked = client.post(
        "/api/printers/kits/compact_manual_zero_hw/open-in-slicer",
        json={"plate": 1, "printer_id": "bambu_h2d_h2c"},
    )
    assert r_blocked.status_code == 403


def test_upgrade_is_exactly_what_a_manual_kit_lacks() -> None:
    """Counted on the packed plates, for a 220 mm bed and an H2C, so a part lost in packing fails too."""

    def pieces(vid: str, bed: tuple[float, float]) -> Counter:
        return Counter(it.part.filename for p in pack_variant_plates(vid, *bed) for it in p.items)

    for bed in ((220.0, 220.0), (325.0, 320.0)):
        for size in ("compact", "xl"):
            manual, full, upgrade = (pieces(f"{size}_{k}", bed) for k in ("manual_zero_hw", "motorized", "upgrade"))
            assert upgrade == full - manual
            assert not full - (manual + upgrade)
            # The only manual part a motorized build does not use
            assert set(manual - full) == ({"17_manual_servo_bay_adapter.stl"} if size == "compact" else set())


def test_manual_kit_spares_cover_the_pins_an_upgrade_takes_out() -> None:
    for folder, pins in (("motorized_rig", ("center_pin", "m8_pin")), ("autorig_xl", ("center_pin", "pivot_pin"))):
        fasteners = json.loads(Path(f"cad/{folder}/build_manifest.json").read_text(encoding="utf-8"))["fasteners"]
        for pin in pins:
            assert fasteners[pin]["spare"] >= 1, (folder, pin)


def test_old_kit_names_still_download() -> None:
    client = TestClient(app)
    for old, new in VARIANT_ALIASES.items():
        r = client.get(f"/api/printers/kits/{old}/plate/1.3mf?printer_id=bambu_h2d_h2c")
        assert r.status_code == 200, old
        assert new in VARIANT_ORDER


def test_every_kit_guide_stands_on_its_own() -> None:
    for vid in VARIANT_ORDER:
        guide = (DEFAULT_OUT_DIR / vid / "PRINT_GUIDE.md").read_text(encoding="utf-8")
        assert "{{" not in guide
        steps = ("## Take the manual turntable apart",) if "upgrade" in vid else ("fit_test.stl", "## Which pin goes where")
        for needed in ("## What to buy", *steps):
            assert needed in guide, (vid, needed)
        # Links to other folders would be dead in the downloaded kit
        assert "](../" not in guide, vid


def test_motor_kit_download_has_wiring_docs() -> None:
    client = TestClient(app)
    for vid in VARIANT_ORDER:
        r = client.get(f"/api/printers/kits/{vid}/download?printer_id=bambu_h2d_h2c")
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            docs = {n.rsplit("/", 1)[-1] for n in zf.namelist() if "/docs/" in n}
        assert docs == ({"BOM_AND_WIRING.md", "ASSEMBLY_AND_WIRING_GUIDE.md"} if "manual" not in vid else set())


def test_wedges_nest_two_per_plate_on_a_large_bed() -> None:
    plates = pack_variant_plates("xl_manual_zero_hw", bed_x_mm=325.0, bed_y_mm=320.0)
    per_plate = [sum(it.part.filename.startswith("02b") for it in p.items) for p in plates]
    assert max(per_plate) == 2 and sum(per_plate) == 8


def test_bambu_studio_extension_manifest_run_and_artifacts(tmp_path: Path, monkeypatch) -> None:
    import base64
    import importlib.util

    monkeypatch.setenv("BAMBU_EXT_JOBS_DIR", str(tmp_path / "bambu_jobs"))
    monkeypatch.setenv("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")
    spec = importlib.util.spec_from_file_location("bambu_ext_server", Path("extensions/bambu_studio/server.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    ext_client = TestClient(mod.app)
    r_man = ext_client.get("/manifest.json")
    assert r_man.status_code == 200
    assert r_man.json()["id"] == "bambu-studio"

    r_st = ext_client.get("/status")
    assert r_st.status_code == 200
    assert r_st.json()["ok"] is True

    stl_b64 = base64.b64encode(b"solid test\nendsolid test\n").decode("ascii")
    r_run = ext_client.post(
        "/run",
        json={
            "session_name": "Demo Bracket",
            "stl_filename": "demo_bracket.stl",
            "stl_base64": stl_b64,
            "fields": {"material": "PETG", "walls": "4", "action": "open_in_slicer"},
        },
    )
    assert r_run.status_code == 200
    job_id = r_run.json()["job_id"]
    r_art = ext_client.get(f"/jobs/{job_id}/artifacts/PRINT_NOTES.txt")
    assert r_art.status_code == 200
    assert "PETG" in r_art.text
    assert r_art.headers.get("x-content-type-options") == "nosniff"
