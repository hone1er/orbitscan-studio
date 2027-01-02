# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hermetic tests for LAN 3D printer bridge, slicer CLI wrapper, auth matrix, and all-gates auto-dispatch."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from backend import auth_matrix, printer_bridge
from backend import server as server_mod


@pytest.fixture()
def isolated_printers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True)
    monkeypatch.setattr(printer_bridge, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server_mod, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_SKIP_PRINTER_DNS", "1")
    monkeypatch.setenv("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")
    return scans_dir


def test_connection_store_0600_repair_redaction_and_host_change_clears_secrets(isolated_printers: Path) -> None:
    import asyncio

    # Seed pre-existing 0644 file and confirm load repairs it to 0600
    cfg = isolated_printers / "_printer_connections.json"
    cfg.write_text(json.dumps({"default_connection_id": "", "connections": []}), encoding="utf-8")
    os.chmod(cfg, 0o644)

    res = asyncio.run(printer_bridge.upsert_connection({
        "name": "Shop H2D",
        "protocol": "bambu_lan",
        "host": "192.168.1.50",
        "port": 990,
        "serial": "01P00A123456789",
        "access_code": "12345678",
        "auto_dispatch_mode": "upload_only",
        "profile_id": "bambu_h2d_h2c",
    }))
    assert res["ok"] is True
    assert (stat.S_IMODE(cfg.stat().st_mode)) == 0o600
    pub = res["connection"]
    assert pub["has_serial"] is True
    assert pub["serial_masked"] == "••••6789"
    assert "01P00A123456789" not in json.dumps(pub)
    assert "12345678" not in json.dumps(pub)
    assert pub["has_access_code"] is True

    # Updating name on same host preserves secrets
    res2 = asyncio.run(printer_bridge.upsert_connection({
        "id": pub["id"],
        "name": "Shop H2D Renamed",
    }))
    assert res2["connection"]["has_access_code"] is True
    assert res2["connection"]["has_serial"] is True

    # Changing host without re-supplying secrets wipes stored secrets
    res3 = asyncio.run(printer_bridge.upsert_connection({
        "id": pub["id"],
        "host": "192.168.1.51",
    }))
    assert res3["connection"]["has_access_code"] is False
    assert res3["connection"]["has_serial"] is False


@pytest.mark.parametrize(
    "bad_host",
    ["169.254.169.254", "metadata.google.internal", "100.64.0.10", "127.0.0.1", "localhost", "0.0.0.0"],
)
def test_validate_printer_host_blocks_ssrf_targets(bad_host: str) -> None:
    import asyncio

    with pytest.raises(ValueError):
        asyncio.run(printer_bridge.validate_printer_host(bad_host, 7125, allow_loopback=False, resolve_dns=False))


def test_validate_printer_host_allows_rfc1918_and_fails_closed_on_bad_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import socket

    h, p, ip = asyncio.run(printer_bridge.validate_printer_host("192.168.1.42", 7125, resolve_dns=True))
    assert (h, p, ip) == ("192.168.1.42", 7125, "192.168.1.42")

    def _fake_getaddrinfo(host, port, type=0):
        del host, port, type
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 7125))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(ValueError, match="blocked IP"):
        asyncio.run(printer_bridge.validate_printer_host("evil.local", 7125, resolve_dns=True))


def test_printer_routes_in_auth_matrix_and_confirm_bed_clear_gate(
    isolated_printers: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    total, missing, orphans = auth_matrix.audit_app_route_coverage(server_mod.app)
    assert total > 0
    assert missing == []
    assert orphans == []

    assert auth_matrix.policy_tier_for_request("/api/printers/connections", "GET") == auth_matrix.TIER_PAIRED_DEVICE
    assert auth_matrix.policy_tier_for_request("/api/printers/connections", "POST") == auth_matrix.TIER_MASTER
    assert auth_matrix.policy_tier_for_request("/api/sessions/s1/printer/arm", "POST") == auth_matrix.TIER_MASTER
    assert auth_matrix.policy_tier_for_request("/api/sessions/s1/printer/dispatch", "POST") == auth_matrix.TIER_MASTER

    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-tok")
    client = TestClient(server_mod.app)
    assert client.get("/api/printers/connections").status_code == 401
    assert client.post("/api/printers/connections", json={"name": "P", "protocol": "moonraker", "host": "192.168.1.50"}).status_code == 401

    hdr = {"Authorization": "Bearer master-tok"}
    r_save = client.post(
        "/api/printers/connections",
        headers=hdr,
        json={"name": "Voron", "protocol": "moonraker", "host": "192.168.1.55", "auto_dispatch_mode": "upload_only"},
    )
    assert r_save.status_code == 200, r_save.text
    sid = "scan_disp_demo"
    sdir = isolated_printers / sid
    (sdir / "output").mkdir(parents=True)
    (sdir / "session.json").write_text(json.dumps({"id": sid, "name": "Demo"}), encoding="utf-8")

    # Manual start_print without confirm_bed_clear=true must fail 400
    r_bad = client.post(
        f"/api/sessions/{sid}/printer/dispatch",
        headers=hdr,
        json={"start_print": True, "confirm_bed_clear": False},
    )
    assert r_bad.status_code == 400


def test_bambu_mqtt_packet_helpers_and_sliced_3mf_validation(tmp_path: Path) -> None:
    pkt = printer_bridge._mqtt_build_connect("cid-1", "bblp", "secret")
    assert pkt[0] == 0x10
    pub = printer_bridge._mqtt_build_publish("device/S1/request", b'{"a":1}')
    topic, payload = printer_bridge._mqtt_parse_publish(pub[0], pub[2:])
    assert topic == "device/S1/request"
    assert payload == b'{"a":1}'

    bad_3mf = tmp_path / "unsliced.3mf"
    with zipfile.ZipFile(bad_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
    ok, _ = printer_bridge.validate_sliced_artifact(bad_3mf)
    assert ok is False

    good_3mf = tmp_path / "part.gcode.3mf"
    with zipfile.ZipFile(good_3mf, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", "G28\nM104 S240\n")
    ok2, entry = printer_bridge.validate_sliced_artifact(good_3mf)
    assert ok2 is True and entry == "Metadata/plate_1.gcode"


def test_http_protocol_adapters_moonraker_octoprint_prusalink(
    isolated_printers: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import asyncio

    seen: list[tuple[str, str]] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url.path)))
        if request.url.path == "/printer/objects/query":
            return httpx.Response(200, json={"result": {"status": {"print_stats": {"state": "standby"}, "webhooks": {"state": "ready"}, "extruder": {"temperature": 25.0}, "heater_bed": {"temperature": 24.0}}}})
        if request.url.path == "/server/files/upload":
            return httpx.Response(201, json={"item": {"path": "part.gcode"}})
        if request.url.path == "/api/printer":
            return httpx.Response(200, json={"state": {"text": "Operational", "flags": {"operational": True, "ready": True, "printing": False, "paused": False}}, "temperature": {"tool0": {"actual": 22.0}, "bed": {"actual": 21.0}}})
        if request.url.path == "/api/files/local":
            return httpx.Response(201, json={"files": {"local": {"name": "part.gcode"}}})
        if request.url.path == "/api/v1/status":
            return httpx.Response(200, json={"printer": {"state": "IDLE", "temp_nozzle": 23.0, "temp_bed": 22.0}})
        if request.url.path.startswith("/api/v1/files/usb/"):
            assert request.headers.get("Print-After-Upload") == "?1"
            return httpx.Response(201, json={})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)
    gfile = tmp_path / "part.gcode"
    gfile.write_text("G28\n", encoding="utf-8")

    for proto, port in (("moonraker", 7125), ("octoprint", 80), ("prusalink", 80)):
        conn = {"id": f"c_{proto}", "name": proto, "protocol": proto, "host": "192.168.1.99", "port": port, "api_key": "k"}
        st = asyncio.run(printer_bridge.probe_printer_status(conn))
        assert st["connected"] is True and st["printer_idle"] is True
        up = asyncio.run(printer_bridge.upload_to_printer(conn, gfile, start_print=True))
        assert up["ok"] is True and up["print_started"] is True

    assert ("POST", "/server/files/upload") in seen
    assert ("POST", "/api/files/local") in seen
    assert ("PUT", "/api/v1/files/usb/part.gcode") in seen


@pytest.mark.parametrize("materials, started", [(["PETG"], True), (["PETG", "PLA"], False)])
def test_a_print_with_two_materials_is_sent_but_not_started(
    isolated_printers: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, materials: list[str], started: bool
) -> None:
    import asyncio

    sliced = tmp_path / "part.gcode.3mf"
    with zipfile.ZipFile(sliced, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", "G28\n")
        rows = "".join(f'<filament id="{i}" type="{m}" used_g="5"/>' for i, m in enumerate(materials, 1))
        zf.writestr("Metadata/slice_info.config", f"<config><plate>{rows}</plate></config>")
    sent: list[str] = []
    commands: list[dict] = []
    monkeypatch.setattr(printer_bridge, "_bambu_ftps_upload_sync", lambda *a, **k: sent.append(a[4]))

    async def _fake_mqtt(*args, publish_payload=None, **kwargs):
        commands.append(publish_payload)
        return {}

    monkeypatch.setattr(printer_bridge, "_bambu_mqtt_exchange", _fake_mqtt)
    monkeypatch.setenv("ORBITSCAN_SKIP_PRINTER_DNS", "1")
    conn = {"protocol": "bambu_lan", "host": "192.168.1.50", "serial": "01P00A000000111", "access_code": "11223344"}
    res = asyncio.run(printer_bridge.upload_to_printer(conn, sliced, start_print=True))

    assert sent == ["part.gcode.3mf"]
    assert res["print_started"] is started and len(commands) == int(started)
    if not started:
        assert "PETG and PLA" in res["start_blocked_reason"]
        assert "Bambu Studio" in res["message"]


def test_sliced_filament_types_ignores_unused_entries_and_starts_single_material(
    isolated_printers: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio

    # Plate 1 marks id=2 unused; plate 2 uses id=2, so deduplication must not drop it.
    multi_plate = tmp_path / "multi_plate.gcode.3mf"
    with zipfile.ZipFile(multi_plate, "w") as zf:
        zf.writestr(
            "Metadata/slice_info.config",
            "<config>"
            '<plate>'
            '<filament id="1" type="PETG" used_g="12.5" used_m="4.1"/>'
            '<filament id="2" type="PLA" used_g="0.00" used_m="0.00"/>'
            '<filament id="3" type="ASA" directly_used="false"/>'
            '<filament id="4" type="TPU"/>'
            "</plate>"
            '<plate><filament id="2" type="PLA" used_g="1.2"/></plate>'
            "</config>",
        )
    assert printer_bridge.sliced_filament_types(multi_plate) == ["PETG", "TPU", "PLA"]

    # Unused second filament must not block auto-start on a single-material print.
    single_used = tmp_path / "single.gcode.3mf"
    with zipfile.ZipFile(single_used, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", "G28\n")
        zf.writestr(
            "Metadata/slice_info.config",
            "<config><plate>"
            '<filament id="1" type="PETG" used_g="25.0" used_m="8.3"/>'
            '<filament id="2" type="PLA" used_g="0.00" used_m="0.00"/>'
            "</plate></config>",
        )
    assert printer_bridge.sliced_filament_types(single_used) == ["PETG"]
    sent: list[str] = []
    commands: list[dict] = []
    monkeypatch.setattr(printer_bridge, "_bambu_ftps_upload_sync", lambda *a, **k: sent.append(a[4]))

    async def _fake_mqtt(*args, publish_payload=None, **kwargs):
        commands.append(publish_payload)
        return {}

    monkeypatch.setattr(printer_bridge, "_bambu_mqtt_exchange", _fake_mqtt)
    monkeypatch.setenv("ORBITSCAN_SKIP_PRINTER_DNS", "1")
    conn = {"protocol": "bambu_lan", "host": "192.168.1.50", "serial": "01P00A000000111", "access_code": "11223344"}
    res = asyncio.run(printer_bridge.upload_to_printer(conn, single_used, start_print=True))
    assert sent == ["single.gcode.3mf"]
    assert res["print_started"] is True and res["start_blocked_reason"] is None and len(commands) == 1


@pytest.mark.parametrize("protocol, port", [("moonraker", 7125), ("octoprint", 80), ("prusalink", 80)])
def test_multi_material_print_is_blocked_from_starting_on_http_protocols(
    isolated_printers: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    protocol: str,
    port: int,
) -> None:
    import asyncio

    sliced = tmp_path / "dual.gcode.3mf"
    with zipfile.ZipFile(sliced, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", "G28\n")
        zf.writestr(
            "Metadata/slice_info.config",
            "<config><plate>"
            '<filament id="1" type="PETG" used_g="50.0"/>'
            '<filament id="2" type="PLA" used_g="5.0"/>'
            "</plate></config>",
        )

    requests_seen: list[httpx.Request] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        if request.url.path == "/server/files/upload":
            body = request.content.decode("utf-8", errors="ignore")
            assert 'name="print"\r\n\r\nfalse' in body
            return httpx.Response(201, json={"item": {"path": "dual.gcode.3mf"}})
        if request.url.path == "/api/files/local":
            body = request.content.decode("utf-8", errors="ignore")
            assert 'name="select"\r\n\r\nfalse' in body
            assert 'name="print"\r\n\r\nfalse' in body
            return httpx.Response(201, json={"files": {"local": {"name": "dual.gcode.3mf"}}})
        if request.url.path.startswith("/api/v1/files/usb/"):
            assert request.headers.get("Print-After-Upload") == "?0"
            return httpx.Response(201, json={})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)
    monkeypatch.setenv("ORBITSCAN_SKIP_PRINTER_DNS", "1")
    conn = {"id": f"c_{protocol}", "name": protocol, "protocol": protocol, "host": "192.168.1.99", "port": port, "api_key": "k"}
    res = asyncio.run(printer_bridge.upload_to_printer(conn, sliced, start_print=True))

    assert len(requests_seen) == 1
    assert res["ok"] is True
    assert res["print_started"] is False
    assert "PETG and PLA" in res["start_blocked_reason"]
    assert "your slicer" in res["start_blocked_reason"]
    assert "Not started" in res["message"]


def test_all_gates_and_one_shot_bed_clear_arm_latch(
    isolated_printers: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    sid = "scan_gate_demo"
    sdir = isolated_printers / sid
    (sdir / "output").mkdir(parents=True)
    (sdir / "output" / "rebuilt_cad_mm.3mf").write_bytes(b"3mf")
    session_data = {
        "id": sid,
        "name": "Bracket",
        "metrology": {"calibrated": True, "dimensions_mm": {"x": 50.0, "y": 40.0, "z": 20.0}},
        "auto_print_arm": {"armed": True, "session_id": sid, "connection_id": "c1", "mode": "upload_and_print"},
    }
    (sdir / "session.json").write_text(json.dumps(session_data), encoding="utf-8")

    conn = {
        "id": "c1",
        "name": "H2D",
        "protocol": "bambu_lan",
        "host": "192.168.1.50",
        "port": 990,
        "profile_id": "bambu_h2d_h2c",
        "auto_dispatch_mode": "upload_and_print",
        "overhang_auto_print_limit_pct": 15.0,
        "allow_auto_supports": False,
        "enabled": True,
    }
    good_job = {
        "status": "completed",
        "promoted": True,
        "qa_override": False,
        "review_passed": True,
        "verified_export": True,
        "printability": {
            "watertight": True,
            "printable": True,
            "fits_build_plate": True,
            "extents_mm": [50.0, 40.0, 20.0],
            "overhang_gt45_pct": 3.0,
        },
        "deviation": {"grade": "PASS"},
    }

    # Blocked if review failed, qa_override, or uncalibrated
    assert printer_bridge.evaluate_cad_print_gates(session_data, {**good_job, "review_passed": False}, conn, sdir=sdir)["all_gates_passed"] is False
    assert printer_bridge.evaluate_cad_print_gates(session_data, {**good_job, "qa_override": True}, conn, sdir=sdir)["all_gates_passed"] is False
    assert printer_bridge.evaluate_cad_print_gates({**session_data, "metrology": {"calibrated": False}}, good_job, conn, sdir=sdir)["all_gates_passed"] is False

    # Passing base + arm + mock slice + mock idle probe fires print & disarms latch
    store = {"default_connection_id": "c1", "connections": [conn]}
    (isolated_printers / "_printer_connections.json").write_text(json.dumps(store), encoding="utf-8")

    async def _fake_slice(model_path, out_dir, conn_obj, session_material="PETG"):
        del model_path, conn_obj, session_material
        p = out_dir / "part.gcode.3mf"
        p.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("Metadata/plate_1.gcode", "G28\n")
        return {"sliced": True, "slicer_used": "Bambu Studio", "output_path": str(p)}

    async def _fake_probe(conn_obj, timeout_s=8.0):
        del conn_obj, timeout_s
        return {"connected": True, "printer_idle": True, "state": "idle"}

    uploaded_flags: list[bool] = []

    async def _fake_upload(conn_obj, file_path, start_print=False, gcode_entry="Metadata/plate_1.gcode", timeout_s=60.0):
        del conn_obj, file_path, gcode_entry, timeout_s
        uploaded_flags.append(start_print)
        return {"ok": True, "protocol": "bambu_lan", "remote_filename": "part.gcode.3mf", "print_started": start_print, "message": "ok"}

    monkeypatch.setattr(printer_bridge, "slice_model_for_printer", _fake_slice)
    monkeypatch.setattr(printer_bridge, "probe_printer_status", _fake_probe)
    monkeypatch.setattr(printer_bridge, "upload_to_printer", _fake_upload)

    res = asyncio.run(printer_bridge.maybe_auto_dispatch_to_printer(scan_id=sid, job=good_job, sdir=sdir, out_dir=sdir / "output"))
    assert res is not None and res["ok"] is True and res["print_started"] is True
    assert uploaded_flags == [True]
    after = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert after["auto_print_arm"]["armed"] is False


def test_parse_bambu_filaments_multi_ams_ht_and_external_spools() -> None:
    report = {
        "gcode_state": "IDLE",
        "ams": {
            "tray_now": "1",
            "ams": [
                {
                    "id": "0",
                    "tray": [
                        {"id": "0", "tray_type": "PLA", "tray_sub_brands": "Bambu PLA Basic", "tray_color": "FFFFFFFF", "tray_info_idx": "GFA00", "remain": 80, "nozzle_temp_min": "190", "nozzle_temp_max": "230"},
                        {"id": "1", "tray_type": "PETG", "tray_sub_brands": "Bambu PETG HF", "tray_color": "00AE42FF", "tray_info_idx": "GFG02", "remain": 65, "nozzle_temp_min": "230", "nozzle_temp_max": "260", "bed_temp": "70"},
                        {"id": "2", "tray_type": ""},  # empty slot skipped
                    ],
                },
                {
                    "id": "128",
                    "tray": [
                        {"id": "0", "tray_type": "PA6-CF", "tray_sub_brands": "Bambu PA6-CF", "tray_color": "161616FF", "tray_info_idx": "GFN05", "remain": -1},
                    ],
                },
            ],
        },
        "vt_tray": {"id": "254", "tray_type": "TPU", "tray_sub_brands": "Generic TPU 95A", "tray_color": "FF6A13FF", "tray_info_idx": "GFU99", "remain": 40},
        "vir_slot": [
            {"id": "254", "tray_type": "PLA"},  # duplicate of vt_tray skipped
            {"id": "255", "tray_type": "ASA", "tray_sub_brands": "Bambu ASA", "tray_color": "0066CCFF", "tray_info_idx": "GFB01", "remain": 90},
        ],
    }

    trays = printer_bridge.parse_bambu_filaments_from_print_report(report)
    assert len(trays) == 5
    by_key = {t["slot_key"]: t for t in trays}

    a1 = by_key["ams:0:0"]
    assert a1["slot_label"] == "A1" and a1["color_hex"] == "#FFFFFF" and a1["color_name"] == "White"
    assert a1["is_active"] is False and a1["use_ams"] is True and a1["ams_slot"] == 0

    a2 = by_key["ams:0:1"]
    assert a2["slot_label"] == "A2" and a2["ams_slot"] == 1 and a2["is_active"] is True
    assert a2["color_hex"] == "#00AE42" and a2["color_name"] == "Green"
    assert a2["filament_id"] == "GFG02" and a2["remain_pct"] == 65
    assert "[Active]" in printer_bridge.format_filament_label(a2)

    ht1 = by_key["ams:128:0"]
    assert ht1["source"] == "ams_ht" and ht1["ams_slot"] == 128 and ht1["remain_pct"] is None
    assert ht1["slot_label"] == "HT1" and ht1["color_name"] == "Black"

    ext1 = by_key["ext:254"]
    assert ext1["source"] == "external" and ext1["use_ams"] is False and ext1["ams_slot"] == 254
    assert ext1["material"] == "TPU" and ext1["color_name"] == "Orange"

    ext2 = by_key["ext:255"]
    assert ext2["slot_label"] == "Ext 2" and ext2["material"] == "ASA" and ext2["color_name"] == "Blue"


def test_bambu_mqtt_exchange_merges_delta_and_pushall_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import struct

    frames: list[bytes] = [
        b"\x20\x02\x00\x00",  # CONNACK ok
        b"\x90\x03\x00\x01\x00",  # SUBACK
        printer_bridge._mqtt_build_publish("device/S1/report", json.dumps({"print": {"gcode_state": "IDLE", "bed_temper": 25}}).encode("utf-8")),
        printer_bridge._mqtt_build_publish(
            "device/S1/report",
            json.dumps({"print": {"ams": {"tray_now": "0", "ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PETG", "tray_color": "00AE42FF"}]}]}}}).encode("utf-8"),
        ),
    ]
    buf = bytearray()
    for f in frames:
        buf.extend(f)

    class _FakeReader:
        def __init__(self, data: bytes):
            self._data = data
            self._pos = 0

        async def readexactly(self, n: int) -> bytes:
            if self._pos + n > len(self._data):
                raise asyncio.TimeoutError()
            chunk = self._data[self._pos : self._pos + n]
            self._pos += n
            return chunk

    class _FakeWriter:
        def write(self, data: bytes) -> None:
            del data

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    async def _fake_open_conn(host, port, ssl=None):
        del host, port, ssl
        return _FakeReader(bytes(buf)), _FakeWriter()

    monkeypatch.setattr(asyncio, "open_connection", _fake_open_conn)
    _ = struct  # keep symmetry with packet helpers
    merged = asyncio.run(
        printer_bridge._bambu_mqtt_exchange("192.168.1.50", 8883, "S1", "code", wait_for_ams=True, timeout_s=2.0)
    )
    assert merged["print"]["gcode_state"] == "IDLE"
    assert "ams" in merged["print"]
    trays = printer_bridge.parse_bambu_filaments_from_print_report(merged["print"])
    assert len(trays) == 1 and trays[0]["material"] == "PETG"


def test_resolve_slicer_profiles_matches_exact_filament_id_name_and_fallback(tmp_path: Path) -> None:
    app_bin = tmp_path / "BambuStudio.app" / "Contents" / "MacOS" / "BambuStudio"
    bbl = tmp_path / "BambuStudio.app" / "Contents" / "Resources" / "profiles" / "BBL"
    (bbl / "machine").mkdir(parents=True)
    (bbl / "process").mkdir(parents=True)
    (bbl / "filament" / "SUNLU").mkdir(parents=True)

    (bbl / "machine" / "Bambu Lab H2C 0.4 nozzle.json").write_text(json.dumps({"name": "H2C"}), encoding="utf-8")
    (bbl / "process" / "0.20mm Standard @BBL H2C.json").write_text(json.dumps({"name": "std"}), encoding="utf-8")
    (bbl / "filament" / "Bambu PETG HF @base.json").write_text(
        json.dumps({"name": "Bambu PETG HF @base", "filament_id": "GFG02"}), encoding="utf-8"
    )
    (bbl / "filament" / "Bambu PETG HF @BBL H2C.json").write_text(
        json.dumps({"name": "Bambu PETG HF @BBL H2C", "inherits": "Bambu PETG HF @base"}), encoding="utf-8"
    )
    (bbl / "filament" / "SUNLU" / "SUNLU PLA+ @base.json").write_text(
        json.dumps({"name": "SUNLU PLA+ @base", "filament_id": "GFSNL05"}), encoding="utf-8"
    )
    (bbl / "filament" / "SUNLU" / "SUNLU PLA+ @BBL H2C.json").write_text(
        json.dumps({"name": "SUNLU PLA+ @BBL H2C", "inherits": "SUNLU PLA+ @base"}), encoding="utf-8"
    )
    (bbl / "filament" / "Generic PETG @BBL H2C.json").write_text(
        json.dumps({"name": "Generic PETG @BBL H2C"}), encoding="utf-8"
    )

    slicer_info = {"path": str(app_bin)}
    printer_bridge._index_bbl_filament_bases.cache_clear()

    # 1) Exact filament_id match (incl. nested brand subdirectory)
    r_id = printer_bridge.resolve_slicer_profiles(
        slicer_info, profile_id="bambu_h2d_h2c", material="PLA", layer_height_mm="0.20", filament_id="GFSNL05"
    )
    assert r_id is not None and r_id["filament_match_source"] == "filament_id"
    assert r_id["filament"].endswith("SUNLU PLA+ @BBL H2C.json")

    # 2) Exact filament_name match
    r_name = printer_bridge.resolve_slicer_profiles(
        slicer_info, profile_id="bambu_h2d_h2c", material="PETG", layer_height_mm="0.20", filament_name="Bambu PETG HF"
    )
    assert r_name is not None and r_name["filament_match_source"] == "filament_name"
    assert r_name["filament"].endswith("Bambu PETG HF @BBL H2C.json")

    # 3) Generic material fallback
    r_gen = printer_bridge.resolve_slicer_profiles(
        slicer_info, profile_id="bambu_h2d_h2c", material="PETG", layer_height_mm="0.20", filament_id="UNKNOWN99"
    )
    assert r_gen is not None and r_gen["filament_match_source"] == "generic_material"
    assert r_gen["filament"].endswith("Generic PETG @BBL H2C.json")


def test_sync_filaments_api_auth_redaction_and_slot_dispatch(
    isolated_printers: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    total, missing, orphans = auth_matrix.audit_app_route_coverage(server_mod.app)
    assert total > 0 and missing == [] and orphans == []
    assert auth_matrix.policy_tier_for_request("/api/printers/filaments", "GET") == auth_matrix.TIER_PAIRED_DEVICE
    assert auth_matrix.policy_tier_for_request("/api/printers/connections/c1/sync-filaments", "POST") == auth_matrix.TIER_MASTER

    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-tok")
    client = TestClient(server_mod.app)
    assert client.get("/api/printers/filaments").status_code == 401
    assert client.post("/api/printers/connections/active/sync-filaments").status_code == 401

    hdr = {"Authorization": "Bearer master-tok"}
    r_save = client.post(
        "/api/printers/connections",
        headers=hdr,
        json={"name": "Shop H2C", "protocol": "bambu_lan", "host": "192.168.1.50", "serial": "01P00A999888777", "access_code": "87654321"},
    )
    assert r_save.status_code == 200
    cid = r_save.json()["connection"]["id"]

    async def _fake_mqtt(*args, **kwargs):
        del args, kwargs
        return {
            "print": {
                "gcode_state": "IDLE",
                "ams": {
                    "tray_now": "1",
                    "ams": [
                        {
                            "id": "0",
                            "tray": [
                                {"id": "0", "tray_type": "PLA", "tray_sub_brands": "Bambu PLA Basic", "tray_color": "FFFFFFFF", "tray_info_idx": "GFA00", "remain": 50},
                                {"id": "1", "tray_type": "PETG", "tray_sub_brands": "Bambu PETG HF", "tray_color": "00AE42FF", "tray_info_idx": "GFG02", "remain": 85},
                            ],
                        }
                    ],
                },
                "vt_tray": {"id": "254", "tray_type": "TPU", "tray_sub_brands": "Generic TPU", "tray_color": "FF6A13FF", "remain": 30},
            }
        }

    monkeypatch.setattr(printer_bridge, "_bambu_mqtt_exchange", _fake_mqtt)
    r_sync = client.post("/api/printers/connections/active/sync-filaments", headers=hdr)
    assert r_sync.status_code == 200, r_sync.text
    sync_body = r_sync.json()
    assert sync_body["count"] == 3
    assert "01P00A999888777" not in json.dumps(sync_body)
    assert "87654321" not in json.dumps(sync_body)

    r_list = client.get("/api/printers/filaments", headers=hdr)
    assert r_list.status_code == 200 and r_list.json()["count"] == 3

    # Verify auto_match picks active matching PETG slot, ext:254 disables use_ams, mismatch is detected
    raw_conn = printer_bridge.get_connection_raw(cid)
    assert raw_conn is not None
    sel_auto = printer_bridge.resolve_filament_selection(raw_conn, slot_key="auto_match", material="PETG")
    assert sel_auto["matched"] is True and sel_auto["slot_key"] == "ams:0:1" and sel_auto["use_ams"] is True and sel_auto["ams_slot"] == 1
    sel_ext = printer_bridge.resolve_filament_selection(raw_conn, slot_key="ext:254", material="PETG")
    assert sel_ext["matched"] is True and sel_ext["use_ams"] is False and sel_ext["ams_slot"] == 254 and sel_ext["material_mismatch"] is True

    # Verify host change clears synced filaments so stale spools never leak
    r_move = client.post("/api/printers/connections", headers=hdr, json={"id": cid, "host": "192.168.1.90"})
    assert r_move.status_code == 200
    assert r_move.json()["connection"]["synced_filaments"] == []

    # Verify dispatch_session_to_printer forwards explicit slot's use_ams and ams_slot to upload_to_printer
    asyncio.run(printer_bridge.upsert_connection({"id": cid, "host": "192.168.1.50", "serial": "01P00A999888777", "access_code": "87654321"}))
    asyncio.run(printer_bridge.sync_printer_filaments(cid))
    sid = "scan_fil_disp"
    sdir = isolated_printers / sid
    (sdir / "output").mkdir(parents=True)
    (sdir / "output" / "rebuilt_cad_mm.3mf").write_bytes(b"3mf")
    sdata = {"id": sid, "name": "Horn cover", "metrology": {"calibrated": True}}
    (sdir / "session.json").write_text(json.dumps(sdata), encoding="utf-8")

    seen_uploads: list[tuple[bool, int]] = []
    sliced_names: list[str] = []

    async def _fake_slice(model_path, out_dir, conn_obj, session_material="PETG"):
        sliced_names.append(model_path.name)
        del conn_obj, session_material
        p = out_dir / "part.gcode.3mf"
        p.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("Metadata/plate_1.gcode", "G28\n")
        return {"sliced": True, "slicer_used": "Bambu Studio", "output_path": str(p), "filament_preset": "Bambu PETG HF @BBL H2C.json"}

    async def _fake_upload(conn_obj, file_path, start_print=False, gcode_entry="Metadata/plate_1.gcode", timeout_s=60.0):
        del file_path, gcode_entry, timeout_s
        seen_uploads.append((bool(conn_obj.get("use_ams")), int(conn_obj.get("ams_slot"))))
        return {"ok": True, "protocol": "bambu_lan", "remote_filename": "part.gcode.3mf", "print_started": start_print, "message": "ok"}

    monkeypatch.setattr(printer_bridge, "slice_model_for_printer", _fake_slice)
    monkeypatch.setattr(printer_bridge, "upload_to_printer", _fake_upload)

    d1 = asyncio.run(printer_bridge.dispatch_session_to_printer(sid, sdir, sdata, conn_id=cid, filament_slot="ams:0:1"))
    d2 = asyncio.run(printer_bridge.dispatch_session_to_printer(sid, sdir, sdata, conn_id=cid, filament_slot="ext:254"))
    assert d1["ok"] is True and d1["filament_id"] == "GFG02"
    assert d2["ok"] is True and d2["filament_slot"] == "ext:254"
    assert seen_uploads == [(True, 1), (False, 254)]
    # The printer's screen shows the file name, so it carries the part's name.
    assert sliced_names == ["Horn_cover_rebuilt_cad_mm.3mf"] * 2

    # Verify Stage 1 auto_pipeline.filament_slot normalizes cleanly and serves as dispatch default
    ap_ok = server_mod._normalize_auto_pipeline({"material": "PLA", "filament_slot": "ams:0:0"})
    ap_bad = server_mod._normalize_auto_pipeline({"material": "PLA", "filament_slot": "bad;value"})
    assert ap_ok["filament_slot"] == "ams:0:0"
    assert ap_bad["filament_slot"] == ""

    sdata_s1 = {
        "id": sid,
        "name": "Part",
        "metrology": {"calibrated": True},
        "auto_pipeline": ap_ok,
    }
    d3 = asyncio.run(printer_bridge.dispatch_session_to_printer(sid, sdir, sdata_s1, conn_id=cid, filament_slot=None))
    d4 = asyncio.run(printer_bridge.dispatch_session_to_printer(sid, sdir, sdata_s1, conn_id=cid, filament_slot="ext:254"))
    assert d3["ok"] is True and d3["filament_slot"] == "ams:0:0"
    assert d4["ok"] is True and d4["filament_slot"] == "ext:254"
    assert seen_uploads[-2:] == [(True, 0), (False, 254)]


def test_slice_model_preserves_preconfigured_print_prep_3mf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setenv("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")
    monkeypatch.setattr(
        printer_bridge,
        "_pick_slicer_cli",
        lambda slicer_id, proto: {"id": "bambu_studio", "name": "Bambu Studio", "family": "bambu", "path": "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"},
    )
    pre_3mf = tmp_path / "oriented_part.3mf"
    with zipfile.ZipFile(pre_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps({
                "nozzle_diameter": ["0.6", "0.6"],
                "wall_loops": "5",
                "gcode_flavor": "marlin",
                "machine_start_gcode": ";===== machine: H2C =====\nG28\n",
                "extruder_max_nozzle_count": ["1", "6"],
                "extruder_nozzle_count": ["1", "6"],
                "extruder_nozzle_slot": ["0", "1", "2", "3", "4", "5", "6"],
                "extruder_nozzle_diameter": ["0.6"] * 7,
            }),
        )
        zf.writestr("Metadata/orbitscan_print_prep.json", json.dumps({"readiness_verdict": "PASS"}))

    res = asyncio.run(
        printer_bridge.slice_model_for_printer(
            pre_3mf,
            tmp_path / "sliced",
            {"slicer_id": "auto", "protocol": "bambu_lan", "profile_id": "bambu_h2d_h2c"},
        )
    )
    argv = res.get("argv_preview") or []
    assert "--allow-mix-temp" in argv
    assert "--load-settings" not in argv
    assert "--load-filaments" not in argv
    assert "--slice" in argv and str(pre_3mf) in argv


def test_flatten_bbl_profile_include_and_seed_multi_extruder_nozzles(tmp_path: Path) -> None:
    mach_dir = tmp_path / "machine"
    mach_dir.mkdir()
    (mach_dir / "common.json").write_text(json.dumps({"name": "common", "gcode_flavor": "marlin"}), encoding="utf-8")
    (mach_dir / "start.json").write_text(
        json.dumps({"name": "start", "machine_start_gcode": ";===== machine: H2C =====\nG28\n"}),
        encoding="utf-8",
    )
    (mach_dir / "end.json").write_text(json.dumps({"name": "end", "machine_end_gcode": "M400\n"}), encoding="utf-8")
    leaf = mach_dir / "h2c.json"
    leaf.write_text(
        json.dumps({
            "name": "Bambu Lab H2C 0.4 nozzle",
            "inherits": "common",
            "include": ["start", "end"],
            "extruder_max_nozzle_count": ["1", "6"],
            "nozzle_diameter": ["0.4", "0.4"],
            "default_nozzle_volume_type": ["Standard", "Standard"],
        }),
        encoding="utf-8",
    )
    printer_bridge._index_bbl_dir_profiles.cache_clear()
    flat = printer_bridge._flatten_bbl_profile(leaf, mach_dir)
    assert "inherits" not in flat and "include" not in flat
    assert flat["gcode_flavor"] == "marlin"
    assert "machine: H2C" in flat["machine_start_gcode"]
    assert flat["machine_end_gcode"] == "M400\n"

    printer_bridge._seed_multi_extruder_nozzles(flat)
    assert flat["extruder_nozzle_count"] == ["1", "6"]
    assert flat["extruder_nozzle_slot"] == ["0", "1", "2", "3", "4", "5", "6"]
    assert flat["extruder_nozzle_diameter"] == ["0.4"] * 7
    assert flat["extruder_nozzle_stats"] == ["Standard#1", "Standard#6"]

    h2d = {"extruder_max_nozzle_count": ["1", "1"], "nozzle_diameter": ["0.4", "0.4"]}
    printer_bridge._seed_multi_extruder_nozzles(h2d)
    assert h2d["extruder_nozzle_count"] == ["1", "1"]
    assert h2d["extruder_nozzle_slot"] == ["0", "1"]

    x1c = {"extruder_max_nozzle_count": ["1"], "nozzle_diameter": ["0.4"]}
    printer_bridge._seed_multi_extruder_nozzles(x1c)
    assert "extruder_nozzle_count" not in x1c


def test_resolve_slicer_profiles_prefers_h2c_for_h2c_printer_name(tmp_path: Path) -> None:
    app_bin = tmp_path / "BambuStudio.app" / "Contents" / "MacOS" / "BambuStudio"
    bbl = tmp_path / "BambuStudio.app" / "Contents" / "Resources" / "profiles" / "BBL"
    (bbl / "machine").mkdir(parents=True)
    (bbl / "process").mkdir(parents=True)
    (bbl / "filament").mkdir(parents=True)
    for name in ("Bambu Lab H2D 0.4 nozzle.json", "Bambu Lab H2C 0.4 nozzle.json", "Bambu Lab H2C 0.6 nozzle.json"):
        (bbl / "machine" / name).write_text(json.dumps({"name": name[:-5]}), encoding="utf-8")
    for name in ("0.20mm Standard @BBL H2D.json", "0.20mm Standard @BBL H2C.json", "0.24mm Balanced Quality @BBL H2C 0.6 nozzle.json"):
        (bbl / "process" / name).write_text(json.dumps({"name": name[:-5]}), encoding="utf-8")
    for name in ("Generic PETG @BBL H2D.json", "Generic PETG @BBL H2C.json"):
        (bbl / "filament" / name).write_text(json.dumps({"name": name[:-5]}), encoding="utf-8")

    slicer_info = {"path": str(app_bin)}
    prof = printer_bridge.resolve_slicer_profiles(
        slicer_info,
        profile_id="bambu_h2d_h2c",
        material="PETG",
        layer_height_mm="0.20",
        printer_name="H2C",
    )
    assert prof is not None
    assert prof["machine"].endswith("Bambu Lab H2C 0.4 nozzle.json")
    assert prof["process"].endswith("0.20mm Standard @BBL H2C.json")
    assert prof["filament"].endswith("Generic PETG @BBL H2C.json")

    prof_06 = printer_bridge.resolve_slicer_profiles(
        slicer_info,
        profile_id="bambu_h2d_h2c",
        material="PETG",
        layer_height_mm="0.20",
        printer_name="H2C",
        nozzle_mm="0.6",
    )
    assert prof_06 is not None and prof_06["machine"].endswith("Bambu Lab H2C 0.6 nozzle.json")


def test_slice_model_repairs_broken_and_trimesh_fallback_print_prep_3mfs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    app_bin = tmp_path / "BambuStudio.app" / "Contents" / "MacOS" / "BambuStudio"
    bbl = tmp_path / "BambuStudio.app" / "Contents" / "Resources" / "profiles" / "BBL"
    (bbl / "machine").mkdir(parents=True)
    (bbl / "process").mkdir(parents=True)
    (bbl / "filament").mkdir(parents=True)
    (bbl / "machine" / "start_h2c.json").write_text(
        json.dumps({"name": "start_h2c", "machine_start_gcode": ";===== machine: H2C =====\nG28\n"}),
        encoding="utf-8",
    )
    (bbl / "machine" / "Bambu Lab H2C 0.4 nozzle.json").write_text(
        json.dumps({
            "name": "Bambu Lab H2C 0.4 nozzle",
            "gcode_flavor": "marlin",
            "include": ["start_h2c"],
            "extruder_max_nozzle_count": ["1", "6"],
            "nozzle_diameter": ["0.4", "0.4"],
            "default_nozzle_volume_type": ["Standard", "Standard"],
        }),
        encoding="utf-8",
    )
    (bbl / "process" / "0.20mm Standard @BBL H2C.json").write_text(
        json.dumps({"name": "0.20mm Standard @BBL H2C", "outer_wall_speed": ["200", "200"], "default_acceleration": ["10000", "10000"]}),
        encoding="utf-8",
    )
    (bbl / "filament" / "Generic PETG @BBL H2C.json").write_text(
        json.dumps({"name": "Generic PETG @BBL H2C"}),
        encoding="utf-8",
    )

    printer_bridge._index_bbl_dir_profiles.cache_clear()
    monkeypatch.delenv("ORBITSCAN_SKIP_SLICER_LAUNCH", raising=False)
    monkeypatch.setattr(
        printer_bridge,
        "_pick_slicer_cli",
        lambda slicer_id, proto: {"id": "bambu_studio", "name": "Bambu Studio", "family": "bambu", "path": str(app_bin)},
    )
    monkeypatch.setattr(printer_bridge, "_ensure_bambu_headless_prefs_macos", lambda: None)

    captured: list[dict] = []

    class _FakeProc:
        returncode = 1

        def __init__(self, argv: list[str]):
            ls_val = argv[argv.index("--load-settings") + 1]
            mp, pp = ls_val.split(";", 1)
            fp = argv[argv.index("--load-filaments") + 1]
            captured.append({
                "argv": argv,
                "mach": json.loads(Path(mp).read_text(encoding="utf-8")),
                "proc": json.loads(Path(pp).read_text(encoding="utf-8")),
                "fil": json.loads(Path(fp).read_text(encoding="utf-8")),
            })

        async def communicate(self):
            return b"", b"2026-12-31 ApplePersistenceIgnoreState: noise\n"

    async def _fake_create_proc(argv, cwd=None, stdout=None, stderr=None):
        assert cwd and Path(cwd).name.startswith("orbitscan_slice_cfg_")  # keeps result.json out of the repo
        del stdout, stderr
        return _FakeProc(list(argv))

    monkeypatch.setattr(printer_bridge.process_launcher, "create_async_proc", _fake_create_proc)

    # Case 1: Old broken H2C .3mf (extruder_nozzle_count=["1"], missing start gcode)
    broken_3mf = tmp_path / "broken_h2c.3mf"
    with zipfile.ZipFile(broken_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps({
                "printer_model": "Bambu Lab H2C",
                "gcode_flavor": "marlin",
                "extruder_max_nozzle_count": ["1", "6"],
                "extruder_nozzle_count": ["1"],
                "extruder_nozzle_slot": [],
                "extruder_nozzle_diameter": ["0.4"],
                "wall_loops": "5",
                "support_style": "tree_slim",
                "brim_width": "6",
                "filament_colour": ["#161616"],
            }),
        )
        zf.writestr("Metadata/orbitscan_print_prep.json", json.dumps({"recommended_settings": {"nozzle_mm": 0.4, "layer_height_mm": "0.20"}}))

    # Case 2: Trimesh-fallback .3mf (minimal project_settings.config, no gcode_flavor)
    tri_3mf = tmp_path / "tri_fallback.3mf"
    with zipfile.ZipFile(tri_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps({"printer_model": "Bambu Lab H2C", "wall_loops": "5", "brim_width": "6", "support_style": "tree_slim"}),
        )
        zf.writestr("Metadata/orbitscan_print_prep.json", json.dumps({"recommended_settings": {"walls": 5, "brim_mm": 6, "support_type": "tree_slim", "outer_wall_speed_mm_s": 80}}))

    conn = {"name": "H2C", "slicer_id": "auto", "protocol": "bambu_lan", "profile_id": "bambu_h2d_h2c"}
    r1 = asyncio.run(printer_bridge.slice_model_for_printer(broken_3mf, tmp_path / "out1", conn, session_material="PETG"))
    r2 = asyncio.run(printer_bridge.slice_model_for_printer(tri_3mf, tmp_path / "out2", conn, session_material="PETG"))
    assert r1["sliced"] is False and r2["sliced"] is False
    assert len(captured) == 2
    for idx, cap in enumerate(captured):
        assert "--allow-mix-temp" in cap["argv"]
        assert "--load-settings" in cap["argv"]
        assert "--load-filaments" in cap["argv"]
        assert "machine: H2C" in cap["mach"]["machine_start_gcode"]
        assert cap["mach"]["extruder_nozzle_count"] == ["1", "6"]
        assert len(cap["mach"]["extruder_nozzle_slot"]) == 7
        assert cap["mach"]["curr_bed_type"] == "Textured PEI Plate"
        assert cap["proc"]["wall_loops"] == "5"
        assert cap["proc"]["support_style"] == "tree_slim"
        assert cap["proc"]["brim_width"] == "6"
        if idx == 0:
            assert cap["fil"]["default_filament_colour"] == ["#161616"]
        else:
            assert cap["proc"]["outer_wall_speed"] == ["80", "80"]


def test_parse_bambu_nozzles_and_persistence_wipe_on_host_change(
    isolated_printers: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    # Multi-nozzle H2C device.nozzle.info report
    multi_report = {
        "gcode_state": "IDLE",
        "device": {
            "nozzle": {
                "info": [
                    {"id": "0", "extruder_id": 0, "diameter": 0.4, "type": "hardened_steel", "installed": True},
                    {"id": "1", "extruder_id": 1, "diameter": "0.6", "type": "stainless", "installed": True},
                ]
            }
        },
    }
    parsed_multi = printer_bridge.parse_bambu_nozzles_from_print_report(multi_report)
    assert len(parsed_multi) == 2
    assert parsed_multi[0]["diameter_mm"] == 0.4 and parsed_multi[0]["extruder_id"] == 0
    assert parsed_multi[1]["diameter_mm"] == 0.6 and parsed_multi[1]["extruder_id"] == 1

    # Legacy single-nozzle keys
    legacy_report = {"gcode_state": "IDLE", "nozzle_diameter": "0.4", "nozzle_type": "hardened_steel"}
    parsed_legacy = printer_bridge.parse_bambu_nozzles_from_print_report(legacy_report)
    assert len(parsed_legacy) == 1 and parsed_legacy[0]["diameter_mm"] == 0.4

    # Persist synced_nozzles via sync_printer_filaments, expose publicly, wipe on host change
    res = asyncio.run(printer_bridge.upsert_connection({
        "name": "H2C",
        "protocol": "bambu_lan",
        "host": "192.168.1.50",
        "serial": "01P00A111222333",
        "access_code": "12345678",
    }))
    cid = res["connection"]["id"]

    async def _fake_mqtt(*_a, **_kw):
        return {"print": multi_report}

    monkeypatch.setattr(printer_bridge, "_bambu_mqtt_exchange", _fake_mqtt)
    synced = asyncio.run(printer_bridge.sync_printer_filaments(cid))
    assert len(synced["synced_nozzles"]) == 2
    payload = printer_bridge.list_synced_filaments_payload(cid)
    assert len(payload["synced_nozzles"]) == 2

    moved = asyncio.run(printer_bridge.upsert_connection({"id": cid, "host": "192.168.1.99"}))
    assert moved["connection"]["synced_nozzles"] == []


def test_resolve_slicer_profiles_06_nozzle_no_fallback_and_diff_stamp_and_summary(tmp_path: Path) -> None:
    app_bin = tmp_path / "BambuStudio.app" / "Contents" / "MacOS" / "BambuStudio"
    bbl = tmp_path / "BambuStudio.app" / "Contents" / "Resources" / "profiles" / "BBL"
    (bbl / "machine").mkdir(parents=True)
    (bbl / "process").mkdir(parents=True)
    (bbl / "filament").mkdir(parents=True)

    (bbl / "machine" / "Bambu Lab H2C 0.6 nozzle.json").write_text(json.dumps({"name": "Bambu Lab H2C 0.6 nozzle"}), encoding="utf-8")
    (bbl / "process" / "0.20mm Standard @BBL H2C.json").write_text(json.dumps({"name": "0.20mm Standard @BBL H2C", "wall_loops": "2"}), encoding="utf-8")
    (bbl / "process" / "0.24mm Balanced Quality @BBL H2C 0.6 nozzle.json").write_text(
        json.dumps({"name": "0.24mm Balanced Quality @BBL H2C 0.6 nozzle", "wall_loops": "2", "enable_support": "0", "brim_width": "5"}),
        encoding="utf-8",
    )
    (bbl / "process" / "0.30mm Standard @BBL H2C 0.6 nozzle.json").write_text(
        json.dumps({"name": "0.30mm Standard @BBL H2C 0.6 nozzle", "wall_loops": "2"}),
        encoding="utf-8",
    )
    (bbl / "filament" / "Bambu PETG HF @base.json").write_text(json.dumps({"name": "Bambu PETG HF @base", "filament_id": "GFG02"}), encoding="utf-8")
    (bbl / "filament" / "Bambu PETG HF @BBL H2C 0.4 nozzle.json").write_text(json.dumps({"name": "Bambu PETG HF @BBL H2C 0.4 nozzle", "inherits": "Bambu PETG HF @base"}), encoding="utf-8")
    (bbl / "filament" / "Bambu PETG HF @BBL H2C 0.6 nozzle.json").write_text(json.dumps({"name": "Bambu PETG HF @BBL H2C 0.6 nozzle", "inherits": "Bambu PETG HF @base"}), encoding="utf-8")

    printer_bridge._index_bbl_filament_bases.cache_clear()
    printer_bridge._index_bbl_dir_profiles.cache_clear()

    slicer_info = {"path": str(app_bin)}
    prof = printer_bridge.resolve_slicer_profiles(
        slicer_info,
        profile_id="bambu_h2d_h2c",
        material="PETG",
        layer_height_mm="0.24",
        filament_id="GFG02",
        printer_name="H2C",
        nozzle_mm="0.6",
    )
    assert prof is not None
    assert prof["process"].endswith("0.24mm Balanced Quality @BBL H2C 0.6 nozzle.json")
    assert prof["filament"].endswith("Bambu PETG HF @BBL H2C 0.6 nozzle.json")

    # Requesting 0.20mm with 0.6 nozzle picks nearest 0.6 nozzle process (0.24mm), never 0.4mm!
    prof_near = printer_bridge.resolve_slicer_profiles(
        slicer_info,
        profile_id="bambu_h2d_h2c",
        material="PETG",
        layer_height_mm="0.20",
        filament_id="GFG02",
        printer_name="H2C",
        nozzle_mm="0.6",
    )
    assert prof_near is not None
    assert prof_near["process"].endswith("0.24mm Balanced Quality @BBL H2C 0.6 nozzle.json")

    # Stamp different_settings_to_system + extract slice_summary
    out_3mf = tmp_path / "out.gcode.3mf"
    with zipfile.ZipFile(out_3mf, "w") as zf:
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps({
                "print_settings_id": "0.24mm Balanced Quality @BBL H2C 0.6 nozzle",
                "wall_loops": "4",
                "enable_support": "1",
                "brim_width": "5",
                "different_settings_to_system": ["", "", ""],
            }),
        )
        zf.writestr(
            "Metadata/slice_info.config",
            '<config><plate>'
            '<metadata key="support_used" value="true"/>'
            '<metadata key="prediction" value="1234"/>'
            '<metadata key="weight" value="42.5"/>'
            '<metadata key="nozzle_diameters" value="0.6,0.6"/>'
            '</plate></config>',
        )
    printer_bridge._stamp_different_settings_3mf(
        out_3mf,
        bbl,
        {"wall_loops": "4", "enable_support": "1", "brim_width": "5"},
        extra_filament_keys=["filament_colour"],
        extra_machine_keys=["curr_bed_type"],
    )
    with zipfile.ZipFile(out_3mf, "r") as zf:
        ps_after = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    ds = ps_after["different_settings_to_system"]
    assert "enable_support" in ds[0].split(";")
    assert "wall_loops" in ds[0].split(";")
    assert "brim_width" not in ds[0].split(";")  # matches base preset
    assert ds[1] == "filament_colour"
    assert ds[2] == "curr_bed_type"

    summary = printer_bridge._extract_slice_summary(out_3mf)
    assert summary == {"support_used": True, "prediction_s": 1234, "weight_g": 42.5, "nozzle_diameters": "0.6,0.6"}


def test_real_h2c_report_separates_rack_nozzles_and_unidentified_spools(isolated_printers: Path) -> None:
    """Field values from a live H2C report (2026-12-31), identifiers removed."""
    import asyncio

    def _noz(nid: int, dia: float, ntype: str) -> dict:
        return {"id": nid, "diameter": dia, "type": ntype, "tm": 350, "stat": 0, "fila_id": "", "wear": 0.0}

    report = {
        "nozzle_diameter": "0.4",
        "nozzle_type": "HS01-0.4",
        "device": {"nozzle": {
            "exist": 2031619,
            "info": [
                _noz(20, 0.4, "HS01"), _noz(1, 0.6, "HS05"), _noz(16, 0.2, "HS00"), _noz(19, 0.4, "HS01"),
                _noz(0, 0.6, "HS01"), _noz(18, 0.4, "HS01"), _noz(17, 0.4, "HS01"), _noz(21, 0.8, "HS01"),
            ],
        }},
        "ams": {
            "tray_exist_bits": "f",
            "tray_now": "3",
            "ams": [
                {"id": "0", "tray": [
                    {"id": "0", "tray_type": "PETG", "remain": 100},
                    {"id": "1", "tray_type": "PETG", "remain": 9},
                    {"id": "2", "tray_type": "PETG", "remain": 100},
                    {"id": "3", "state": 9},
                ]},
                {"id": "128", "tray": [{"id": "0", "state": 10}]},
            ],
        },
    }
    nozzles = {n["id"]: n for n in printer_bridge.parse_bambu_nozzles_from_print_report(report)}
    assert nozzles["0"]["extruder_id"] == 0 and nozzles["1"]["extruder_id"] == 1
    assert nozzles["20"]["extruder_id"] is None
    assert nozzles["20"]["installed"] is True
    assert nozzles["21"]["installed"] is False  # not in the `exist` bitmask

    slots = printer_bridge.parse_bambu_unidentified_slots(report)
    assert slots == [{"slot_key": "ams:0:3", "slot_label": "A4"}]

    res = asyncio.run(printer_bridge.upsert_connection({
        "name": "H2C", "protocol": "bambu_lan", "host": "192.168.1.50", "serial": "01P00A111222333", "access_code": "12345678",
    }))
    cid = res["connection"]["id"]
    trays = printer_bridge.parse_bambu_filaments_from_print_report(report)
    printer_bridge._persist_synced_filaments(cid, trays, unidentified_slots=slots)
    # A report without spool data must not erase the cached spools.
    printer_bridge._persist_synced_filaments(cid, None, nozzles=list(nozzles.values()))
    payload = printer_bridge.list_synced_filaments_payload(cid)
    assert payload["count"] == 3
    assert payload["unidentified_slots"] == slots
    assert len(payload["synced_nozzles"]) == 8
