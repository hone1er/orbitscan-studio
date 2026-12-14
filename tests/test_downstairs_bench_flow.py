# SPDX-License-Identifier: AGPL-3.0-or-later
"""
End-to-end verification of the real-world 'Bench with iPhone' scenario:
  1. Permanent Bench QR sticker (`GET /api/bench-qr`) & mDNS URL (`GET /api/system`)
  2. Standalone `/phone` opens without `?session=` and creates a session with `auto_pipeline` enabled
  3. Zero-friction rig auto-connect (`POST /api/rig/auto-connect`) gracefully handles offline ESP32
     and connects seamlessly with simulator fallback
  4. Connected iPhone WebSocket receives `fire_shutter` from `POST /api/sessions/{sid}/auto-scan/start`
     and uploads frames cleanly
  5. Zero-Touch Autopilot (`POST /api/sessions/{sid}/dispatch-autopilot`) automatically runs
     CAD Cleanup (`print_ready_cad_mm.stl`) and exposes clean calibrated STL + reference photos handoff.
"""

from __future__ import annotations

import io
import json
import shutil
import time
from pathlib import Path

import manifold3d as m3d
import numpy as np
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

from backend.server import SCANS_DIR, app


def _make_sample_jpg() -> bytes:
    arr = np.full((180, 240, 3), 120, dtype=np.uint8)
    arr[40:140, 60:180] = [200, 180, 160]
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _make_sample_part_stl(path: Path) -> None:
    plate = m3d.Manifold.cube([42.0, 28.0, 12.0], center=False).translate([-21.0, -14.0, 0.0])
    try:
        hole = m3d.Manifold.cylinder(16.0, 1.54, 1.54, 24).translate([8.0, 0.0, -2.0])
    except TypeError:
        hole = m3d.Manifold.cylinder(height=16.0, radius_low=1.54, radius_high=1.54, circular_segments=24).translate([8.0, 0.0, -2.0])
    mm = (plate - hole).to_mesh()
    mesh = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh.export(str(path))


def test_downstairs_iphone_full_scenario_end_to_end(tmp_path: Path, monkeypatch):
    # Prevent test from firing a real macOS Notification Center popup
    from backend import notifier

    async def _noop_notify(*args, **kwargs):
        return {"delivered": False}

    monkeypatch.setattr(notifier, "notify_event", _noop_notify)

    with TestClient(app) as client:
        # 1. System info exposes permanent mDNS bench URL & permanent Bench QR PNG
        sys_data = client.get("/api/system").json()
        assert sys_data["bench_phone_url"].endswith("/phone")
        assert ".local:" in sys_data["mdns_url"] or "localhost:" in sys_data["mdns_url"]

        qr_res = client.get("/api/bench-qr")
        assert qr_res.status_code == 200
        assert qr_res.headers["content-type"] == "image/png"
        assert qr_res.content[:8] == b"\x89PNG\r\n\x1a\n"

        # 2. Standalone /phone page renders Bench Setup & Auto-Scan controls
        phone_html = client.get("/phone").text
        assert "benchPartName" in phone_html
        assert "btnRigAutoScan" in phone_html
        assert "btnFinishBuild" in phone_html

        # 3. Bench user enters Part Name + Autopilot on iPhone -> creates session
        sess = client.post(
            "/api/sessions",
            json={
                "name": "Mounting Bracket v2",
                "mat_preset": "standard",
                "capture_mode": "single",
                "auto_pipeline": {
                    "enabled": True,
                    "notes": "Bench scan test",
                },
            },
        ).json()
        sid = sess["id"]
        assert sess["auto_pipeline"]["enabled"] is True

        try:
            # 4. Rig auto-connect: unreachable URL returns clean JSON (200, connected=False), simulator fallback connects cleanly
            client.post("/api/rig/disconnect")
            r_miss = client.post("/api/rig/auto-connect", json={"url": "http://127.0.0.1:1"})
            assert r_miss.status_code == 200
            assert r_miss.json()["connected"] is False

            r_sim = client.post(
                "/api/rig/auto-connect",
                json={"url": "http://127.0.0.1:1", "fallback_simulator": True},
            )
            assert r_sim.status_code == 200
            assert r_sim.json()["connected"] is True
            assert r_sim.json()["rig"]["is_simulated"] is True

            # 5. Connect iPhone WebSocket, start 1-tap Auto-Scan (1 ring x 6 shots fast test), upload on shutter!
            jpg_bytes = _make_sample_jpg()
            with client.websocket_connect(f"/ws/{sid}?role=single&device_name=iPhone17Pro") as ws:
                # Drain initial devices_updated
                ws.receive_json()

                as_res = client.post(
                    f"/api/sessions/{sid}/auto-scan/start",
                    json={
                        "elevation_angles": [20],
                        "shots_per_ring": 6,
                        "settle_ms": 0,
                        "upload_timeout_s": 5.0,
                        "auto_reconstruct": False,
                    },
                )
                assert as_res.status_code == 200

                shots_uploaded = 0
                completed = False
                deadline = time.time() + 12.0
                while time.time() < deadline and not completed:
                    msg = ws.receive_json()
                    mtype = msg.get("type")
                    if mtype == "fire_shutter":
                        up = client.post(
                            f"/api/sessions/{sid}/upload",
                            data={
                                "camera_role": "single",
                                "pair_id": msg["pair_id"],
                                "device_name": "iPhone 17 Pro",
                                "capture_skew_ms": "0.0",
                            },
                            files={"file": (f"{msg['pair_id']}.jpg", jpg_bytes, "image/jpeg")},
                        )
                        assert up.status_code == 200
                        shots_uploaded += 1
                    elif mtype == "autoscan_update":
                        st = (msg.get("auto_scan") or {}).get("status")
                        if st == "completed":
                            completed = True
                assert completed is True
                assert shots_uploaded >= 6

            # 6. Simulate RealityKit + Metrology output (`calibrated_part_mm.stl` + metrology dims), then fire Autopilot!
            _make_sample_part_stl(SCANS_DIR / sid / "output" / "calibrated_part_mm.stl")
            meta_path = SCANS_DIR / sid / "session.json"
            sdata = json.loads(meta_path.read_text())
            sdata["metrology"] = {
                "calibrated": True,
                "dimensions_mm": {"x": 42.0, "y": 28.0, "z": 12.0},
                "rms_error_mm": 0.14,
            }
            meta_path.write_text(json.dumps(sdata))

            ap_res = client.post(f"/api/sessions/{sid}/dispatch-autopilot")
            assert ap_res.status_code == 200
            ap = ap_res.json()
            assert ap["cad_cleanup_ok"] is True
            assert (SCANS_DIR / sid / "output" / "print_ready_cad_mm.stl").exists()
            assert ap["handoff"]["best_stl"]["filename"] == "print_ready_cad_mm.stl"
            assert ap["extension"]["ok"] is True
        finally:
            client.post("/api/rig/disconnect")
            shutil.rmtree(SCANS_DIR / sid, ignore_errors=True)
