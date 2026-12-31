# SPDX-License-Identifier: AGPL-3.0-or-later
"""One scan = one project: a single open project that Studio and the phone share, with no data from other projects."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
import re
import shutil
from typing import Dict, Iterator

from fastapi.testclient import TestClient
from PIL import Image
import pytest

import backend.cad_agent as cad_agent
import backend.extensions as extensions
import backend.pipelines as pipelines
from backend.server import SCANS_DIR, app, hub

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Removes only the projects the test made."""
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    before = set(SCANS_DIR.iterdir())
    with TestClient(app) as c:
        yield c
    for path in set(SCANS_DIR.iterdir()) - before:
        if path.name.startswith("scan_"):
            shutil.rmtree(path, ignore_errors=True)


def _new(client: TestClient, name: str) -> str:
    res = client.post("/api/projects/new", json={"name": name})
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _add_photo(client: TestClient, sid: str) -> None:
    buf = io.BytesIO()
    Image.effect_noise((320, 240), 60).convert("RGB").save(buf, "JPEG")
    res = client.post(
        f"/api/sessions/{sid}/upload",
        files={"file": ("a.jpg", buf.getvalue(), "image/jpeg")},
        data={"role": "single", "pair_id": "shot_001"},
    )
    assert res.status_code == 200, res.text


def _until(ws, kind: str) -> Dict:
    for _ in range(12):
        msg = ws.receive_json()
        if msg["type"] == kind:
            return msg
    raise AssertionError(f"never received {kind}")


def test_new_project_is_opened_and_remembered(client: TestClient) -> None:
    assert client.get("/api/projects/current").json()["id"] is None
    a = _new(client, "Bracket")
    _add_photo(client, a)
    b = _new(client, "Housing")
    assert b != a
    assert client.get("/api/projects/current").json() == {"id": b, "name": "Housing"}
    assert client.get(f"/api/sessions/{b}").json()["frames"] == []

    assert client.post(f"/api/projects/{a}/open").json() == {"id": a, "name": "Bracket"}
    assert client.get("/api/projects/current").json()["id"] == a
    assert len(client.get(f"/api/sessions/{a}").json()["frames"]) == 1
    assert client.post("/api/projects/scan_missing/open").status_code == 404
    assert client.get("/api/projects/current").json()["id"] == a


def test_new_project_reuses_only_a_completely_empty_one(client: TestClient) -> None:
    a = _new(client, "First name")
    client.post(f"/api/sessions/{a}/settings", json={"printer_scale_factor": 1.1})
    assert _new(client, "Second name") == a
    fresh = client.get(f"/api/sessions/{a}").json()
    assert fresh["name"] == "Second name" and fresh["printer_scale_factor"] == 1.0

    # A phone that still holds photos for it makes it not empty
    with client.websocket_connect(f"/ws/{a}?role=single") as phone:
        phone.send_json({"type": "device_status", "pending_uploads": 3})
        for _ in range(12):
            msg = phone.receive_json()
            if msg["type"] == "devices_updated" and msg["devices"][0]["pending_uploads"] == 3:
                break
        assert _new(client, "Third") != a


def test_phone_and_other_windows_follow_the_open_project(client: TestClient) -> None:
    a = _new(client, "A")
    _add_photo(client, a)
    with client.websocket_connect(f"/ws/{a}?role=single") as phone, client.websocket_connect(f"/ws/{a}?role=studio") as page:
        page.send_json({"type": "set_live_view", "enabled": True})
        _until(phone, "devices_updated")
        b = _new(client, "B")
        for ws in (phone, page):
            assert _until(ws, "project_opened") == {"type": "project_opened", "session_id": b, "session_name": "B"}
    # Live view stays on for the project the phone moved to
    assert client.get(f"/api/sessions/{b}").json()["live_view"] is True
    hub.live_view_sessions.discard(b)

    # A phone that was asleep during the change is told as soon as it is back; one already there is not disturbed
    with client.websocket_connect(f"/ws/{a}?role=single") as phone:
        assert _until(phone, "project_opened")["session_id"] == b
    with client.websocket_connect(f"/ws/{b}?role=single") as phone:
        phone.send_json({"type": "clock_ping", "t0": 1})
        kinds = []
        while "clock_pong" not in kinds:
            kinds.append(phone.receive_json()["type"])
        assert "project_opened" not in kinds


def test_new_project_resets_phone_zoom_to_1x(client: TestClient) -> None:
    # 1. Creating a brand-new project resets the phone to 1.0x when it joins the new session
    a = _new(client, "Part A")
    with client.websocket_connect(f"/ws/{a}?role=single") as phone:
        assert _until(phone, "set_zoom") == {"type": "set_zoom", "zoom": 1.0}
        # Reusing the same empty project while the phone is already connected immediately broadcasts set_zoom 1.0
        a_reused = _new(client, "Part A Fresh")
        assert a_reused == a
        assert _until(phone, "project_opened")["session_id"] == a
        assert _until(phone, "set_zoom") == {"type": "set_zoom", "zoom": 1.0}

    # 2. A subsequent reconnect after the initial reset does NOT forcibly overwrite zoom again
    with client.websocket_connect(f"/ws/{a}?role=single") as phone:
        phone.send_json({"type": "clock_ping", "t0": 2})
        msgs = []
        while not any(m["type"] == "clock_pong" for m in msgs):
            msgs.append(phone.receive_json())
        assert not any(m["type"] == "set_zoom" for m in msgs)

    # 3. After adding a photo, creating a second project queues a 1.0x reset for the new session
    _add_photo(client, a)
    b = _new(client, "Part B")
    assert b != a
    with client.websocket_connect(f"/ws/{b}?role=single") as phone:
        assert _until(phone, "set_zoom") == {"type": "set_zoom", "zoom": 1.0}

    # 4. Explicit Studio set_zoom cancels any pending new-project 1.0x reset before the phone connects
    _add_photo(client, b)
    c = _new(client, "Part C")
    with client.websocket_connect(f"/ws/{c}?role=studio") as studio:
        studio.send_json({"type": "set_zoom", "zoom": 4.0})
        studio.send_json({"type": "clock_ping", "t0": 3})
        _until(studio, "clock_pong")
    with client.websocket_connect(f"/ws/{c}?role=single") as phone:
        phone.send_json({"type": "clock_ping", "t0": 4})
        msgs = []
        while not any(m["type"] == "clock_pong" for m in msgs):
            msgs.append(phone.receive_json())
        assert not any(m["type"] == "set_zoom" for m in msgs)


def test_deleting_the_open_project_moves_connected_phones(client: TestClient) -> None:
    a = _new(client, "A")
    _add_photo(client, a)
    b = _new(client, "B")
    with client.websocket_connect(f"/ws/{b}?role=single") as phone:
        assert client.delete(f"/api/sessions/{b}").status_code == 200
        assert client.get("/api/projects/current").json()["id"] is None
        client.post(f"/api/projects/{a}/open")
        assert _until(phone, "project_opened")["session_id"] == a


def test_switching_waits_for_a_motorized_scan(client: TestClient) -> None:
    a = _new(client, "A")
    _add_photo(client, a)
    b = client.post("/api/sessions", json={"name": "B"}).json()["id"]
    hub.auto_scans[a] = {"status": "running"}
    try:
        assert client.post(f"/api/projects/{b}/open").status_code == 409
        assert client.post("/api/projects/new", json={}).status_code == 409
        assert client.post(f"/api/projects/{a}/open").status_code == 200
        listed = {p["id"]: p for p in client.get("/api/sessions").json()}
        assert listed[a]["activity"] == "scanning" and listed[b]["activity"] is None
    finally:
        hub.auto_scans.pop(a, None)


def test_rename_and_empty_flag(client: TestClient) -> None:
    a = _new(client, "Old")
    assert client.post(f"/api/sessions/{a}/settings", json={"name": "  New  "}).json()["name"] == "New"
    assert client.post(f"/api/sessions/{a}/settings", json={"name": " "}).status_code == 400
    flag = lambda: next(p for p in client.get("/api/sessions").json() if p["id"] == a)["is_empty"]  # noqa: E731
    assert flag() is True
    _add_photo(client, a)
    assert flag() is False


def test_cad_jobs_are_listed_per_project(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", True)
    # 30 newer jobs in B must not push A's only job off the list
    jobs = {f"b{i}": {"id": f"b{i}", "scan_id": "B", "created_at": f"2026-02-{i % 28 + 1:02d}", "status": "completed"} for i in range(30)}
    jobs["a1"] = {"id": "a1", "scan_id": "A", "created_at": "2026-01-01", "status": "running"}
    monkeypatch.setattr(cad_agent, "_JOBS", jobs)
    assert [j["id"] for j in client.get("/api/cad-agent/status?scan_id=A").json()["recent_jobs"]] == ["a1"]
    assert client.get("/api/cad-agent/status?scan_id=").json()["recent_jobs"] == []
    assert cad_agent.has_active_job_for_scan("A") and not cad_agent.has_active_job_for_scan("B")


def test_pipeline_history_is_kept_per_project(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(pipelines, "_runs_path", lambda: tmp_path / "runs.json")
    monkeypatch.setattr(pipelines, "_RUNS", {})
    runs = [{"run_id": f"b{i:03d}", "session_id": "B", "created_at": f"2026-02-01T{i:03d}"} for i in range(80)]
    pipelines._save_runs_sync([*runs, {"run_id": "a1", "session_id": "A", "created_at": "2026-01-01"}])
    assert [r["run_id"] for r in client.get("/api/pipelines?session_id=A").json()["runs"]] == ["a1"]
    assert len(client.get("/api/pipelines?session_id=B").json()["runs"]) == pipelines.MAX_RUN_HISTORY
    asyncio.run(pipelines.forget_session_runs("B"))
    assert [r["run_id"] for r in pipelines._load_runs_sync()] == ["a1"]


def test_extension_jobs_are_listed_per_project(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    a = _new(client, "A")
    _add_photo(client, a)
    b = _new(client, "B")
    extensions._remember_project_job(a, "quote", "job_a")
    extensions._remember_project_job(a, "quote", "job_a")
    extensions._remember_project_job(b, "other", "job_b")
    assert extensions._project_job_ids(a, "quote") == ["job_a"]

    class _Resp:
        def raise_for_status(self) -> None: ...
        def json(self) -> Dict:
            return {"jobs": [{"job_id": "job_a"}, {"job_id": "job_b"}, {"job_id": "from_before"}]}

    class _Client:
        def __init__(self, **_kw) -> None: ...
        async def __aenter__(self) -> "_Client":
            return self
        async def __aexit__(self, *_a) -> None: ...
        async def get(self, _url: str) -> _Resp:
            return _Resp()

    async def _live(_ext_id: str) -> Dict:
        return {"id": "quote", "url": "http://127.0.0.1:1"}

    monkeypatch.setattr(extensions, "_resolve_live_extension", _live)
    monkeypatch.setattr(extensions.httpx, "AsyncClient", _Client)
    ids = lambda q: [j["job_id"] for j in client.get(f"/api/extensions/quote/jobs{q}").json()["jobs"]]  # noqa: E731
    assert ids(f"?session_id={a}") == ["job_a"]
    assert ids(f"?session_id={b}") == []
    assert ids("") == ["job_a", "job_b", "from_before"]


def test_ui_has_one_project_switcher() -> None:
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "frontend" / "assets" / "js").glob("*.js")))
    combined = f"{html}\n{js}"
    for old in ("sessionSelect", "cadScanSelect", "extSessionSelect", "pipeSessionSelect", "flipSessionSelect", "btnOpenPartHistory"):
        assert f'"{old}"' not in combined, old
    assert html.count('id="btnProjects"') == 1 and html.count('id="projectsModal"') == 1
    # Anything tied to the open project goes through projectFetch, which drops answers for a project that was left
    unguarded = re.findall(r"(?<!project)(?:\bfetch)\(`/api/sessions/\$\{encodeURIComponent\(currentSession\.id\)\}/([\w-]+)", js)
    assert unguarded == ["auto-scan/stop".split("/")[0]]


def test_session_cache_invalidates_on_disk_edit_and_draft_decode_preserves_exif_dims(
    client: TestClient, tmp_path: Path
) -> None:
    import json
    from PIL import Image
    import backend.server as server
    from backend.vision_pipeline import load_image_rgb_and_exif

    # 1. Stat-validated session cache stays consistent when session.json changes externally
    sid = _new(client, "CacheTest")
    listed_1 = [s for s in server._list_sessions_sync() if s["id"] == sid]
    assert listed_1 and listed_1[0]["name"] == "CacheTest"

    meta_path = server.SCANS_DIR / sid / "session.json"
    raw = json.loads(meta_path.read_text())
    raw["name"] = "CacheTestUpdated"
    meta_path.write_text(json.dumps(raw, indent=2))

    assert server._load_session_readonly(sid)["name"] == "CacheTestUpdated"
    listed_2 = [s for s in server._list_sessions_sync() if s["id"] == sid]
    assert listed_2 and listed_2[0]["name"] == "CacheTestUpdated"

    # 2. JPEG draft decode preserves full EXIF-transposed dimensions (Orientation=6 rotates 90 deg)
    img_path = tmp_path / "rot_big.jpg"
    im = Image.new("RGB", (2400, 1600), (120, 130, 140))
    exif = im.getexif()
    exif[274] = 6  # Rotate 90 CW -> transposed full dims are 1600 x 2400
    im.save(img_path, format="JPEG", quality=85, exif=exif)
    rgb, info = load_image_rgb_and_exif(img_path, max_decode_dim=1200)
    assert info["width"] == 1600 and info["height"] == 2400
    assert rgb.shape[1] < rgb.shape[0]  # decoded pixels are also portrait-oriented
