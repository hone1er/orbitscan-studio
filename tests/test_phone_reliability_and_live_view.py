# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reliable phone uploads, stable Studio identity, the connect card, and the live camera view."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime
import io
from pathlib import Path
import re
import shutil
import subprocess
import time
from types import SimpleNamespace
from typing import Dict, Iterator
import uuid

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from PIL import Image
import pytest

import backend.server as server
from backend.server import SCANS_DIR, app, hub
import backend.tls_certs as tls_certs
from backend.tls_certs import ensure_tls_certificate

REPO = Path(__file__).resolve().parent.parent
JPEG_FRAME = b"\xff\xd8\xff\xe0live-frame"


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.effect_noise((320, 240), 60).convert("RGB").save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sid(client: TestClient) -> Iterator[str]:
    session_id = client.post("/api/sessions", json={"name": "Reliability", "mat_preset": "standard"}).json()["id"]
    yield session_id
    hub.live_view_sessions.discard(session_id)
    shutil.rmtree(SCANS_DIR / session_id, ignore_errors=True)


def _receive_until(ws, kind: str) -> Dict:
    for _ in range(12):
        msg = ws.receive_json()
        if msg["type"] == kind:
            return msg
    raise AssertionError(f"never received {kind}")


def _frames(client: TestClient, sid: str) -> list:
    return client.get(f"/api/sessions/{sid}").json()["frames"]


def test_resent_photo_is_stored_once(client: TestClient, sid: str) -> None:
    upload_id = str(uuid.uuid4())

    def send(uid: str) -> Dict:
        resp = client.post(
            f"/api/sessions/{sid}/upload",
            files={"file": ("shot_001.jpg", _jpeg(), "image/jpeg")},
            data={"pair_id": "shot_001", "upload_id": uid},
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    first = send(upload_id)
    assert send(upload_id)["id"] == first["id"]
    assert len(_frames(client, sid)) == 1
    # The shot counter restarts when the app restarts: same name, different photo
    assert send(str(uuid.uuid4()))["id"] != first["id"]
    assert len(_frames(client, sid)) == 2
    assert len(list((SCANS_DIR / sid / "frames").glob("*.jpg"))) == 2


def test_retry_during_processing_waits_for_the_first_attempt(
    client: TestClient, sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, calls = server.analyze_frame, []

    def slow(*args, **kwargs):
        calls.append(1)
        time.sleep(0.6)
        return real(*args, **kwargs)

    monkeypatch.setattr(server, "analyze_frame", slow)
    upload_id = str(uuid.uuid4())

    def send(_: int) -> str:
        return client.post(
            f"/api/sessions/{sid}/upload",
            files={"file": ("a.jpg", _jpeg(), "image/jpeg")},
            data={"upload_id": upload_id},
        ).json()["id"]

    with ThreadPoolExecutor(3) as pool:
        ids = set(pool.map(send, range(3)))
    assert len(ids) == 1 and len(calls) == 1
    assert len(_frames(client, sid)) == 1


def test_resent_focus_stack_is_stored_once(client: TestClient, sid: str) -> None:
    data = {"upload_id": str(uuid.uuid4()), "align": "false"}
    ids = set()
    for _ in range(2):
        files = [("files", (f"p{i}.jpg", _jpeg(), "image/jpeg")) for i in range(2)]
        resp = client.post(f"/api/sessions/{sid}/upload-focus-bracket", files=files, data=data)
        assert resp.status_code == 200, resp.text
        ids.add(resp.json()["id"])
    assert len(ids) == 1 and len(_frames(client, sid)) == 1


def test_upload_id_is_optional_and_validated(client: TestClient, sid: str) -> None:
    def send(data: Dict) -> int:
        files = {"file": ("a.jpg", _jpeg(), "image/jpeg")}
        return client.post(f"/api/sessions/{sid}/upload", files=files, data=data).status_code

    assert send({}) == 200  # Safari capture page
    assert send({"upload_id": "../../etc/passwd"}) == 400
    assert len(_frames(client, sid)) == 1


def test_certificate_keeps_its_key_when_addresses_change(tmp_path: Path) -> None:
    def spki() -> bytes:
        cert = x509.load_pem_x509_certificate((tmp_path / "orbitscan.crt").read_bytes())
        return cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    ensure_tls_certificate(tmp_path, lan_ip="192.0.2.25", extra_ips=["192.0.2.25"])
    before, cert_before = spki(), (tmp_path / "orbitscan.crt").read_bytes()
    ensure_tls_certificate(tmp_path, lan_ip="192.0.2.25", extra_ips=["192.0.2.25", "198.51.100.4"])
    assert (tmp_path / "orbitscan.crt").read_bytes() != cert_before
    assert spki() == before
    assert (tmp_path / "orbitscan.key").stat().st_mode & 0o777 == 0o600
    # An unusable key is replaced instead of stopping Studio from starting
    (tmp_path / "orbitscan.key").write_text("damaged")
    ensure_tls_certificate(tmp_path, lan_ip="192.0.2.25", extra_ips=["192.0.2.25", "198.51.100.4"])
    assert spki() != before


def test_expiring_certificate_is_renewed_with_the_same_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def load() -> x509.Certificate:
        return x509.load_pem_x509_certificate((tmp_path / "orbitscan.crt").read_bytes())

    ensure_tls_certificate(tmp_path, lan_ip="192.0.2.25")
    first = load()

    class Later(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime.now(tz) + datetime.timedelta(days=340)

    fake = SimpleNamespace(datetime=Later, timezone=datetime.timezone, timedelta=datetime.timedelta)
    monkeypatch.setattr(tls_certs, "datetime", fake)
    ensure_tls_certificate(tmp_path, lan_ip="192.0.2.25")
    assert load().not_valid_after_utc > first.not_valid_after_utc
    assert load().public_key() == first.public_key()


def test_native_hello_reports_scan_and_addresses(
    client: TestClient, sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub, "usb_ip", None)
    monkeypatch.setattr(hub, "lan_ip", "192.0.2.25")
    monkeypatch.setattr(hub, "_net_cache_at", time.monotonic())
    with client.websocket_connect(f"/ws/{sid}?role=single") as phone:
        phone.send_json({"type": "hello", "supports_live_view": True})
        hello = _receive_until(phone, "studio_hello")
        assert hello["frame_count"] == 0 and hello["session_name"] == "Reliability"
        assert any("192.0.2.25" in a for a in hello["addresses"])
        # Plugging in USB-C later is announced with the next heartbeat
        monkeypatch.setattr(hub, "usb_ip", "169.254.10.1")
        phone.send_json({"type": "clock_ping", "t0": 1.0})
        assert "169.254.10.1" in _receive_until(phone, "studio_addresses")["addresses"][0]


def test_new_addresses_are_found_with_no_studio_page_open(
    client: TestClient, sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub, "usb_ip", None)
    monkeypatch.setattr(hub, "_net_cache_at", None)
    monkeypatch.setattr(hub, "refresh_network_state", lambda: setattr(hub, "usb_ip", "169.254.10.9"))
    with client.websocket_connect(f"/ws/{sid}?role=single") as phone:
        phone.send_json({"type": "hello"})
        for n in range(3):
            phone.send_json({"type": "clock_ping", "t0": float(n)})
            time.sleep(0.1)
        assert "169.254.10.9" in _receive_until(phone, "studio_addresses")["addresses"][0]


def test_deleting_a_scan_forgets_its_live_view(client: TestClient) -> None:
    session_id = client.post("/api/sessions", json={"name": "Gone", "mat_preset": "standard"}).json()["id"]
    hub.live_view_sessions.add(session_id)
    assert client.delete(f"/api/sessions/{session_id}").status_code == 200
    assert session_id not in hub.live_view_sessions


def test_live_view_toggle_and_relay(client: TestClient, sid: str) -> None:
    with client.websocket_connect(f"/ws/{sid}?role=single") as phone:
        phone.send_json({"type": "hello", "supports_live_view": True})
        assert _receive_until(phone, "set_live_view")["enabled"] is False
        with client.websocket_connect(f"/ws/{sid}?role=studio") as studio:
            first = _receive_until(studio, "devices_updated")
            assert first["live_view"] is False and first["devices"][0]["supports_live_view"] is True

            phone.send_bytes(JPEG_FRAME)  # off: must not be relayed
            studio.send_json({"type": "set_live_view", "enabled": True})
            assert _receive_until(studio, "devices_updated")["live_view"] is True
            assert _receive_until(phone, "set_live_view")["enabled"] is True
            assert client.get(f"/api/sessions/{sid}").json()["live_view"] is True

            phone.send_bytes(b"not a jpeg")
            phone.send_bytes(b"\xff\xd8\xff" + b"x" * server.MAX_LIVE_FRAME_BYTES)
            phone.send_bytes(JPEG_FRAME)
            assert studio.receive_bytes() == JPEG_FRAME

            # Control messages still work on the same connection
            phone.send_json({"type": "clock_ping", "t0": 5.0})
            assert _receive_until(phone, "clock_pong")["t0"] == 5.0
            # Nobody is watching any more, so the phone is told to stop; it resumes when Studio is reopened
            studio.close()
            assert _receive_until(phone, "set_live_view")["enabled"] is False
        with client.websocket_connect(f"/ws/{sid}?role=studio"):
            assert _receive_until(phone, "set_live_view")["enabled"] is True
            phone.send_json({"type": "set_live_view", "enabled": False})  # the phone can switch it off too
            assert _receive_until(phone, "set_live_view")["enabled"] is False
    assert not list((SCANS_DIR / sid / "frames").iterdir())


def test_studio_page_cannot_inject_live_frames(client: TestClient, sid: str) -> None:
    hub.live_view_sessions.add(sid)
    with client.websocket_connect(f"/ws/{sid}?role=studio") as studio:
        _receive_until(studio, "devices_updated")
        studio.send_bytes(JPEG_FRAME)
        studio.send_json({"type": "clock_ping", "t0": 2.0})
        assert _receive_until(studio, "clock_pong")["t0"] == 2.0


def test_pending_uploads_are_shown_and_cleaned(client: TestClient, sid: str) -> None:
    with client.websocket_connect(f"/ws/{sid}?role=single") as phone:
        for sent, shown in ((3, 3), (-5, 0), ("lots", 0)):
            _receive_until(phone, "devices_updated")
            phone.send_json({"type": "device_status", "pending_uploads": sent})
            msg = _receive_until(phone, "devices_updated")
            assert msg["devices"][0]["pending_uploads"] == shown
            phone.send_json({"type": "device_status", "pending_uploads": 0})


def test_connect_card_decisions() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = r"""
const assert = require("assert");
const { decideConnectCard: d } = require(process.argv[1]);
// Connecting closes the card
assert.strictEqual(d({ expanded: true, wasOnline: false, online: true }).expanded, false);
// A card the user opened stays open while photos keep arriving
assert.strictEqual(d({ expanded: true, wasOnline: true, online: true }).expanded, true);
// A brief drop does not flash the QR code
const blip = d({ expanded: false, wasOnline: true, online: false, offlineMs: 1000 });
assert.deepStrictEqual(blip, { expanded: false, settledOnline: true, reconnecting: true });
assert.strictEqual(d({ expanded: false, wasOnline: true, online: true, offlineMs: 0 }).expanded, false);
// A real disconnect reopens it
const gone = d({ expanded: false, wasOnline: true, online: false, offlineMs: 4000 });
assert.deepStrictEqual(gone, { expanded: true, settledOnline: false, reconnecting: false });
// The user may close it while offline
assert.strictEqual(d({ expanded: false, wasOnline: false, online: false, offlineMs: 9000 }).expanded, false);
"""
    logic = REPO / "frontend" / "assets" / "phone_connect_logic.js"
    res = subprocess.run([node, "-e", js, str(logic)], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr


def test_phone_capture_pipeline_does_not_wait_for_encoding() -> None:
    """Runs the /phone capture functions in node with a fake camera, canvas and network."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    html = (REPO / "frontend" / "phone.html").read_text(encoding="utf-8")
    shutter_css = re.search(r"button\.shutter \{([^}]*)\}", html)
    assert shutter_css and "touch-action: manipulation" in shutter_css.group(1)
    assert "isCapturing" not in html

    consts = re.findall(r"^    const (?:MAX_INFLIGHT|MAX_PENDING|MAX_FAILED|UPLOAD)_\w+ = \d+;", html, re.M)
    assert len(consts) == 5
    names = (
        "pendingPhotoCount", "isCaptureSaturated", "updateShutterButton", "updateFinishButton", "updateUploadQueueUI",
        "waitForPendingUploads", "notifyIfUploadsIdle", "scheduleSyncedCapture", "runUploadWorker",
        "pumpUploadQueue", "showCaptureError", "grabVideoFrame", "encodeFrame", "encodeAndEnqueue", "captureAndUpload",
        "enqueueUpload", "retryFailedUploads",
    )
    functions = []
    for name in names:
        found = re.search(rf"^    (?:async )?function {name}\(.*?^    \}}$", html, re.M | re.S)
        assert found, f"missing {name}()"
        functions.append(found.group(0))

    js = r"""
const assert = require("assert");
const el = () => ({ style: {}, disabled: false, textContent: "", classList: { add() {}, remove() {} } });
const btnTrigger = el(), btnFinishBuild = el(), flashEl = el(), shotPill = el(), els = {};
const encodes = [], uploads = [], toasts = [], canvases = [];
let failDrawImage = false;
const document = {
  getElementById: (id) => (els[id] ??= el()),
  createElement: () => {
    const c = {
      width: 0,
      height: 0,
      getContext: () => ({ drawImage() { if (failDrawImage) throw new Error("gpu context lost"); } }),
      toBlob: (cb) => encodes.push(cb),
    };
    canvases.push(c);
    return c;
  },
};
const video = { videoWidth: 3840, videoHeight: 2160 }, stream = {}, cameraStarted = true, clockOffsetMs = 0;
const uploadQueue = [], failedUploads = [], freeCaptureCanvases = [], nodeBootTag = "test", nativeMode = false;
let sessionId = "part_a", shotsTaken = 0, lostPhotosCount = 0, uploadSerial = 0, uploadIdleResolvers = [];
let activeUploadWorkers = 0, inFlightEncodes = 0, flashTimer = null, autoScanActive = false;
const playShutterClick = () => {}, isAutoReconEnabled = () => true, showToast = (msg) => toasts.push(msg);
const uploadSingleFrameTask = (item) => new Promise((done, fail) =>
  uploads.push({ item, done: () => done({}), refuse: () => fail(Object.assign(new Error("HTTP 403"), { httpStatus: 403 })) }));
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));
const until = async (ok) => { for (let i = 0; i < 400 && !ok(); i++) await tick(5); assert(ok(), String(ok)); };
"""
    js += "\n".join(consts + functions)
    js += r"""
(async () => {
  // The shutter is ready again as soon as a frame is grabbed, until three are being encoded
  captureAndUpload("s1", 0);
  assert.strictEqual(btnTrigger.disabled, false);
  captureAndUpload("s2", 0);
  scheduleSyncedCapture("s3", Date.now());
  assert.deepStrictEqual([inFlightEncodes, btnTrigger.disabled, btnTrigger.textContent], [3, true, "Saving Burst…"]);
  captureAndUpload("dropped", 0);
  assert.deepStrictEqual([inFlightEncodes, toasts.length], [3, 1]);

  // Finishing waits for encodes, keeps "Finishing Uploads…" intact, and keeps each photo on its part
  let idle = false;
  shotsTaken = 6;
  btnFinishBuild.disabled = true;
  btnFinishBuild.textContent = "Finishing Uploads…";
  waitForPendingUploads().then(() => { idle = true; });
  sessionId = "part_b";
  await until(() => encodes.length === 3);
  assert.strictEqual(idle, false);
  encodes.shift()({});
  await until(() => uploads.length === 1);
  assert.deepStrictEqual([uploads[0].item.pairId, uploads[0].item.targetSessionId], ["s1", "part_a"]);
  assert.strictEqual(btnTrigger.disabled, false);
  assert.strictEqual(btnFinishBuild.textContent, "Finishing Uploads…");

  // A failed encode frees its canvas and, as the last pending photo, still lets Finish continue
  encodes.shift()({});
  await until(() => uploads.length === 2);
  uploads.splice(0).forEach((u) => u.done());
  await until(() => activeUploadWorkers === 0);
  assert.strictEqual(idle, false);
  encodes.shift()(null);
  await until(() => idle);
  assert.deepStrictEqual([inFlightEncodes, freeCaptureCanvases.length, lostPhotosCount], [0, 3, 1]);
  assert.strictEqual(toasts.at(-1), "Capture failed");
  assert.strictEqual(btnFinishBuild.textContent, "Finishing Uploads…");
  btnFinishBuild.disabled = false;
  updateFinishButton();
  assert.strictEqual(btnFinishBuild.textContent, "Finish & Build →");

  // A frame-grab throw returns its canvas to the pool without leaking inFlightEncodes
  failDrawImage = true;
  captureAndUpload("bad_draw", 0);
  failDrawImage = false;
  assert.deepStrictEqual([inFlightEncodes, freeCaptureCanvases.length, canvases.length], [0, 3, 3]);
  assert.strictEqual(toasts.at(-1), "Capture failed");

  // With the Mac stalled, capture stops at 24 pending photos, then resumes when one is saved
  for (let n = 1; n <= 24; n++) {
    captureAndUpload(`b${n}`, 0);
    await until(() => encodes.length === 1);
    encodes.shift()({});
    await until(() => inFlightEncodes === 0);
  }
  assert.deepStrictEqual([pendingPhotoCount(), uploads.length, btnTrigger.disabled], [24, 3, true]);
  assert.strictEqual(canvases.length, 3);
  uploads.shift().done();
  await until(() => btnTrigger.disabled === false);
  assert.strictEqual(pendingPhotoCount(), 23);

  // Photos the Mac did not take are kept, and are sent again under the same upload_id and to the same part
  const sent = [];
  while (pendingPhotoCount() > 2) {
    await until(() => uploads.length > 0);
    uploads.shift().done();
    await tick();
  }
  await until(() => uploads.length === 2);
  for (const u of uploads.splice(0)) { sent.push(u.item); u.refuse(); }
  await until(() => activeUploadWorkers === 0);
  assert.deepStrictEqual([failedUploads.length, pendingPhotoCount()], [2, 0]);
  assert.deepStrictEqual([els.btnRetryFailedUploads.hidden, els.btnRetryFailedUploads.textContent], [false, "Retry Failed (2)"]);
  sessionId = "part_c";
  retryFailedUploads();
  await until(() => uploads.length === 2);
  assert.deepStrictEqual(uploads.map((u) => [u.item.uploadId, u.item.targetSessionId]), sent.map((i) => [i.uploadId, "part_b"]));
  assert.strictEqual(new Set(sent.map((i) => i.uploadId)).size, 2);
  for (const i of sent) assert.match(i.uploadId, /^[A-Za-z0-9-]{8,64}$/);
  uploads.splice(0).forEach((u) => u.done());
  await until(() => activeUploadWorkers === 0);
  assert.deepStrictEqual([failedUploads.length, els.btnRetryFailedUploads.hidden], [0, true]);
})().catch((err) => { console.error(err); process.exit(1); });
"""
    res = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
