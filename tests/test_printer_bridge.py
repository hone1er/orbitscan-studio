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
