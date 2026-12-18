# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for OrbitScan Studio multi-plate .3mf packer and dynamic Print Kit APIs."""

from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from backend import print_kits
from backend import server as server_mod
from backend.calibration_mat import build_xl_multicolor_platter_zip
from backend.printer_profiles import CURATED_PRINTERS
from backend.security import make_signed_download_params, verify_signed_download_request
from backend.server import app
from cad.build_print_plates import (
    DEFAULT_OUT_DIR,
    GUIDES_DIR,
    VARIANT_ALIASES,
    VARIANT_ORDER,
    guide_images,
    pack_variant_plates,
)


def test_all_variants_pack_cleanly_across_bed_sizes() -> None:
    expected_pieces = {
        "compact_manual_zero_hw": 19,
        "xl_manual_zero_hw": 50,
        "compact_motorized": 28,
        "xl_motorized": 61,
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
    assert xl_kit["total_pieces"] == 61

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


def test_guide_pictures_travel_with_the_guide() -> None:
    client = TestClient(app)
    for vid in VARIANT_ORDER:
        guide = (DEFAULT_OUT_DIR / vid / "PRINT_GUIDE.md").read_text(encoding="utf-8")
        pictures = guide_images(guide)
        assert guide.count("![") == len(pictures), vid
        for rel, source in pictures.items():
            assert (DEFAULT_OUT_DIR / vid / rel).read_bytes() == source.read_bytes(), (vid, rel)
        r = client.get(f"/api/printers/kits/{vid}/download?printer_id=bambu_h2d_h2c")
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            zipped = {n.split("/", 1)[1]: zf.read(n) for n in zf.namelist() if "/images/" in n}
        assert zipped == {rel: source.read_bytes() for rel, source in pictures.items()}, vid


def test_every_manual_xl_step_has_a_picture() -> None:
    text = (GUIDES_DIR / "xl_manual_zero_hw.md").read_text(encoding="utf-8")
    steps = []
    for section, body in re.findall(r"^## (\d)\. .*?\n(.*?)(?=^## |\Z)", text, re.M | re.S):
        for step, rest in re.findall(r"^(\d)\. .*\n\n(.*)", body, re.M):
            assert f"](images/xl_manual/{section}-{step}.png)" in rest, (section, step)
            steps.append(f"{section}-{step}")
        assert len(re.findall(r"^\d\. ", body, re.M)) == sum(s.startswith(f"{section}-") for s in steps), section
    assert len(steps) == 27
    # No picture is left over, and the kits that borrow these steps do not show a frame without their motor
    assert set(guide_images(text).values()) == set((GUIDES_DIR / "images" / "xl_manual").glob("*.png"))
    for vid in ("xl_motorized", "xl_upgrade"):
        assert "xl_manual/" not in (DEFAULT_OUT_DIR / vid / "PRINT_GUIDE.md").read_text(encoding="utf-8")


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


def test_signed_download_token_scoping_expiry_and_tamper_resistance() -> None:
    token = "unit-test-token"
    path = "/api/printers/kits/xl_motorized/plate/1.3mf"
    query = [("printer_id", "bambu_h2d_h2c"), ("multicolor_platter", "true")]
    now = 1_000_000.0
    signed = make_signed_download_params(token, path, query, now=now)
    assert signed["dl_exp"] == "1000120"
    assert token not in signed["dl_sig"]
    full = [*query, *signed.items()]

    def ok(p: str = path, q=full, at: float = now, key: str = token) -> bool:
        return verify_signed_download_request(key, p, q, now=at)

    # Valid for mappings, any parameter order, and up to the last second
    assert ok()
    assert ok(q=dict(full))
    assert ok(q=full[::-1])
    assert ok(at=now + 120)

    # Expired, or dated further ahead than any link we issue, even when correctly signed
    assert not ok(at=now + 121)
    assert not ok(at=now - 541)

    # Altered path, query, signature, expiry or key
    sig = signed["dl_sig"]
    assert not ok(p=path.replace("/1.3mf", "/2.3mf"))
    assert not ok(q=[("printer_id", "prusa_mk4s"), *full[1:]])
    assert not ok(q=[*full, ("extra", "1")])
    assert not ok(q=full[1:])
    assert not ok(q=[*query, ("dl_exp", "1000121"), ("dl_sig", sig)])
    assert not ok(key="another-token")
    for bad_sig in ("", "0" * 64, sig[:-1], "\u00e9" * 64):
        assert not ok(q=[*query, ("dl_exp", signed["dl_exp"]), ("dl_sig", bad_sig)])

    # Malformed, missing or duplicated signature fields
    for bad_exp in ("", "-1", "1e9", "\u0661\u0662", "9" * 5000):
        assert not ok(q=[*query, ("dl_exp", bad_exp), ("dl_sig", sig)])
    assert not ok(q=query)
    assert not ok(q=[*full, ("dl_sig", sig)])
    assert not ok(q=[*full, ("dl_exp", signed["dl_exp"])])

    # Lifetime is clamped to 10..600 seconds
    assert make_signed_download_params(token, path, now=now, ttl_seconds=1)["dl_exp"] == "1000010"
    assert make_signed_download_params(token, path, now=now, ttl_seconds=9999)["dl_exp"] == "1000600"

    # Without an API token downloads are open, so there is nothing to sign or check
    assert make_signed_download_params("", path, query) == {}
    assert verify_signed_download_request("", path, query)


def test_remote_bambu_deeplink_and_signed_3mf_auth_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    token = "raw-token-that-must-never-leak"
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", token)
    auth = {"X-OrbitScan-Token": token}
    client = TestClient(app)

    def no_local_launch(*_args, **_kwargs):
        raise AssertionError("a remote request must not start a slicer on the server")

    monkeypatch.setattr(print_kits.subprocess, "Popen", no_local_launch)
    monkeypatch.setattr("backend.server.launch_3mf_in_slicer", no_local_launch)
    monkeypatch.setattr("backend.server.open_plate_in_local_slicer", no_local_launch)

    kit = "/api/printers/kits/compact_manual_zero_hw"
    assert client.get(f"{kit}/plate/1.3mf?printer_id=bambu_h2d_h2c").status_code == 401
    assert client.post(f"{kit}/open-in-slicer", json={"plate": 1}).status_code == 401

    slicers = client.get("/api/printers/slicers", headers=auth).json()
    assert slicers["client_is_local"] is False
    assert [s["id"] for s in slicers["deep_link_slicers"]] == ["bambu_studio"]

    requests = [
        (f"{kit}/open-in-slicer", {"plate": 1, "printer_id": "bambu_h2d_h2c"}),
        (f"{kit}/open-in-slicer", {"plate": 1, "bed_x_mm": 256, "bed_y_mm": 256.0, "multicolor_platter": True}),
        ("/api/calibration-mat/open-in-slicer", {"preset": "compact_platter"}),
    ]
    signed_queries = []
    for url, body in requests:
        r = client.post(url, json=body, headers=auth)
        assert r.status_code == 200
        assert token not in r.text
        data = r.json()
        assert data["ok"] is True
        assert data["launched"] is False
        assert data["launch_mode"] == "deep_link"
        assert data["expires_in_seconds"] == 120

        # The plain link still needs a login; the signed one works on its own and fetches the same file
        assert client.get(data["download_url"]).status_code == 401
        dl = client.get(data["signed_download_url"])
        assert dl.status_code == 200
        assert dl.headers["content-type"].startswith("model/3mf")
        assert dl.headers["cache-control"] == "private, no-store"
        assert data["filename"] in dl.headers["content-disposition"]

        # Any change to the query breaks the signature
        parts = urlsplit(data["signed_download_url"])
        query = parse_qsl(parts.query)
        signed_queries.append(parts.query)
        tampered = [(query[0][0], query[0][1] + "x"), *query[1:]]
        assert client.get(f"{parts.path}?{urlencode(tampered)}").status_code == 401
        assert client.get(f"{data['signed_download_url']}&extra=1").status_code == 401

    # A signature opens neither other routes nor a mutating request
    for query in signed_queries:
        for path in ("/api/sessions", f"{kit}/download", f"{kit}/plate/2.3mf"):
            assert client.get(f"{path}?{query}").status_code == 401
        assert client.post(f"{kit}/plate/1.3mf?{query}").status_code == 401
    assert client.get("/api/calibration-mat/3mf?preset=xl_platter&plate=all&" + signed_queries[2]).status_code == 401

    # Even correctly signed, paths outside the allowlist stay closed
    for path, items in (
        ("/api/sessions", []),
        (f"{kit}/download", []),
        ("/api/calibration-mat/3mf", [("preset", "xl_platter"), ("plate", "all")]),
    ):
        signed = make_signed_download_params(token, path, items)
        assert client.get(path, params=[*items, *signed.items()]).status_code == 401

    # Remote callers cannot open a slicer window on the Studio computer through either route
    for url in (f"{kit}/open-in-slicer", "/api/calibration-mat/open-in-slicer"):
        assert client.post(url, json={"plate": 1, "launch_mode": "local"}, headers=auth).status_code == 403
        assert client.post(url, json={"plate": 1, "slicer": "orca_slicer"}, headers=auth).status_code == 403
    assert client.post(f"{kit}/open-in-slicer", json={"launch_mode": "nope"}, headers=auth).status_code == 400
    assert client.post(f"{kit}/open-in-slicer", json={"plate": "abc"}, headers=auth).status_code == 400


def test_slicer_opens_locally_for_a_browser_on_the_studio_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    installed = [{"id": "bambu_studio", "name": "Bambu Studio", "installed": True, "path": "/x/BambuStudio.app"}]
    monkeypatch.setattr(print_kits, "detect_local_slicers", lambda: installed)
    monkeypatch.setattr("backend.server.detect_local_slicers", lambda: installed)
    client = TestClient(app, client=("127.0.0.1", 50000))
    assert client.get("/api/printers/slicers").json()["client_is_local"] is True

    kit_url = "/api/printers/kits/compact_manual_zero_hw/open-in-slicer"
    mat_url = "/api/calibration-mat/open-in-slicer"
    for url, body in ((kit_url, {"plate": 1}), (mat_url, {"preset": "compact_platter"})):
        local = client.post(url, json=body).json()
        assert local["launch_mode"] == "local"
        assert local["slicer"] == "Bambu Studio"
        # No API token is set, so there is nothing to sign
        assert local["signed_download_url"] == local["download_url"]
        assert client.post(url, json={**body, "launch_mode": "deep_link"}).json()["launch_mode"] == "deep_link"

    # With no slicer found here, "auto" falls back to the link
    monkeypatch.setattr("backend.server.detect_local_slicers", lambda: [{**installed[0], "installed": False}])
    assert client.post(kit_url, json={"plate": 1}).json()["launch_mode"] == "deep_link"


@pytest.mark.parametrize("multicolor_platter", [False, True])
@pytest.mark.parametrize("printer", CURATED_PRINTERS, ids=lambda p: p.id)
def test_every_curated_printer_lists_kits_with_parts_inside_the_bed(
    printer, multicolor_platter: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    packed = []
    real_pack = print_kits.pack_variant_plates

    def record(*args, **kwargs):
        plates = real_pack(*args, **kwargs)
        packed.extend(plates)
        return plates

    monkeypatch.setattr(print_kits, "pack_variant_plates", record)
    kits = print_kits.list_print_kits(printer_id=printer.id, multicolor_platter=multicolor_platter)["kits"]

    assert [k["id"] for k in kits] == list(VARIANT_ORDER)
    for kit in kits:
        if kit["fits_printer"]:
            assert kit["fit_error"] is None and kit["plate_count"] > 0
        else:
            assert "does not fit on" in kit["fit_error"] and kit["plates"] == []
    if printer.id == "bambu_a1_mini":
        assert not all(k["fits_printer"] for k in kits)
    if printer.id == "prusa_mk4s":
        assert all(k["fits_printer"] for k in kits)

    bed_x, bed_y, bed_z = printer.build_volume_mm
    for plate in packed:
        assert plate.max_z_mm <= bed_z
        for it in plate.items:
            assert it.x_mm >= 0 and it.y_mm >= 0, (plate.plate_number, it.instance_name)
            assert it.x_mm + it.w_mm <= bed_x and it.y_mm + it.h_mm <= bed_y, (plate.plate_number, it.instance_name)


def test_mat_open_in_slicer_is_gated_for_remote_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    def must_not_run(*_args, **_kwargs):
        raise AssertionError("a rejected request must not build or open a plate")

    monkeypatch.setattr(server_mod, "launch_3mf_in_slicer", must_not_run)
    monkeypatch.setattr(server_mod, "generate_multicolor_mat_3mf_file", must_not_run)
    remote = TestClient(app, client=("192.168.1.20", 50000))
    url = "/api/calibration-mat/open-in-slicer"

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    for body in ({"preset": "standard"}, {"preset": "standard", "slicer": "bambu_studio", "launch_mode": "deep_link"}):
        assert remote.post(url, json=body).status_code == 403

    # A form post from another website cannot reach the route, even on the Studio computer
    local = TestClient(app, client=("127.0.0.1", 50000))
    assert local.post(url, content="{}", headers={"Content-Type": "text/plain"}).status_code == 415

    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "test-token")
    assert remote.post(url, json={"preset": "standard"}).status_code == 401


@pytest.mark.parametrize("preset", ["standard", "macro"])
def test_mat_3mf_download_never_writes_to_the_tracked_assets(
    preset: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans, mats = tmp_path / "scans", tmp_path / "mats"
    scans.mkdir()
    mats.mkdir()
    tracked = mats / f"orbitscan_mat_{preset}_multicolor.3mf"
    tracked.write_bytes(b"tracked")
    monkeypatch.setattr(server_mod, "SCANS_DIR", scans)
    monkeypatch.setattr(server_mod, "MATS_DIR", mats)

    r = TestClient(app).get(f"/api/calibration-mat/3mf?preset={preset}")
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert zf.testzip() is None

    cached = scans / "_print_plates" / "multicolor_aruco" / tracked.name
    assert cached.read_bytes() == r.content
    assert [p for p in tmp_path.rglob("*") if p.is_file() and p != cached] == [tracked]
    assert tracked.read_bytes() == b"tracked"


def test_xl_multicolor_zip_readme_explains_wedge_order_and_status() -> None:
    with zipfile.ZipFile(io.BytesIO(build_xl_multicolor_platter_zip())) as zf:
        readme = zf.read("XL_MULTICOLOR_PLATTER_README.md").decode("utf-8")
    assert "Follow the pips" in readme
    assert "then 8, 7, 6, 5, 4, 3 and 2" in readme
    assert "CAD and simulation only" in readme
