# SPDX-License-Identifier: AGPL-3.0-or-later
"""A CAD job says when its progress could not be saved, and Studio says whether it is safe to restart.

Also: page files in nested folders, and a warning when the Swift engine needs building again.
"""

import asyncio
import errno
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest
from fastapi.testclient import TestClient

import backend.cad_agent as cad_agent
import backend.server as server
from backend.server import hub

DRAIN = "/api/ops/drain-status"
MASTER = "master-token-for-tests"
SID = "scan_state"
JOB = "cad_state"


@pytest.fixture
def scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "CERTS_DIR", tmp_path / "certs")
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_agent, "_JOBS", {})
    monkeypatch.setattr(cad_agent, "_JOB_TASKS", {})
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", True)
    for name in ("auto_scans", "auto_scan_tasks", "active_jobs", "active_tasks", "active_procs", "clients"):
        monkeypatch.setattr(hub, name, {})
    monkeypatch.setattr(hub, "active_stitches", [])
    (tmp_path / SID).mkdir()
    (tmp_path / SID / "session.json").write_text(json.dumps({"id": SID, "name": "State", "frames": []}))
    return tmp_path


@pytest.fixture
def local(scans: Path) -> Iterator[TestClient]:
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        yield client


def _job(**fields: Any) -> Dict[str, Any]:
    return {"id": JOB, "scan_id": SID, "status": "running", "log": [], **fields}


def _job_dir(scans: Path) -> Path:
    return scans / SID / "cad_job" / JOB


def _full_disk(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    real = Path.write_text

    def write_text(self: Path, *args: Any, **kwargs: Any) -> int:
        if self.name == "job_state.tmp":
            raise OSError(errno.ENOSPC, "No space left on device", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    return monkeypatch


# ── Saving a job ─────────────────────────────────────────────────────────────


def test_a_failed_save_is_logged_and_shown_until_a_save_works(
    scans: Path, local: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    job = _job()
    cad_agent._JOBS[JOB] = job
    cad_agent._save_job_state(_job_dir(scans), job)
    assert "state_save_error" not in job

    job["status"] = "completed"
    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR, logger="backend.cad_agent"):
        _full_disk(patch)
        cad_agent._save_job_state(_job_dir(scans), job)
        cad_agent._save_job_state(_job_dir(scans), job)
    assert "No space left on device" in job["state_save_error"]
    assert str(scans) not in job["state_save_error"], "the page must not show paths"
    assert job["log"] == [job["state_save_error"]], "one line in the job log, not one per attempt"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR and JOB in r.getMessage()]
    assert len(errors) == 2 and errors[0].exc_info

    # The older file on disk still says "running" and must not replace the finished job
    shown = local.get(f"/api/cad-agent/jobs/{JOB}").json()
    assert shown["status"] == "completed" and shown["state_save_error"] == job["state_save_error"]
    assert local.get("/api/cad-agent/jobs").json()["jobs"][0]["state_save_error"]

    cad_agent._save_job_state(_job_dir(scans), job)
    assert "state_save_error" not in job
    saved = json.loads((_job_dir(scans) / "job_state.json").read_text())
    assert saved["status"] == "completed" and "state_save_error" not in saved
    assert not (_job_dir(scans) / "job_state.tmp").exists()


def test_a_job_that_cannot_be_written_as_json_does_not_raise(scans: Path) -> None:
    job = _job()
    job["loop"] = job
    cad_agent._save_job_state(_job_dir(scans), job)
    assert "ValueError" in job["state_save_error"]


def test_a_deleted_scan_is_not_an_error(scans: Path) -> None:
    job = _job()
    cad_agent._save_job_state(scans / "deleted" / "cad_job" / JOB, job)
    assert "state_save_error" not in job and not (scans / "deleted").exists()


def test_an_interrupted_job_stays_interrupted(
    scans: Path, local: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cad_agent._save_job_state(_job_dir(scans), _job())
    broken = scans / SID / "cad_job" / "cad_broken"
    broken.mkdir()
    (broken / "job_state.json").write_text("{")
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)  # as after a restart
    with caplog.at_level(logging.WARNING, logger="backend.cad_agent"):
        for _ in range(2):
            assert local.get(f"/api/cad-agent/jobs/{JOB}").json()["status"] == "interrupted"
    assert "cad_broken" in caplog.text
    assert local.get(DRAIN).json()["safe_to_restart"] is True


# ── Is it safe to restart? ───────────────────────────────────────────────────


def _check_busy(client: TestClient, group: str, *ids: str) -> None:
    body = client.get(DRAIN).json()
    assert body["safe_to_restart"] is False
    for name, state in body["active"].items():
        expected = sorted(ids) if name == group else []
        assert state == {"count": len(expected), "ids": expected}, name


def test_an_idle_studio_is_safe_to_restart(local: TestClient) -> None:
    hub.auto_scans["done"] = {"status": "completed"}
    hub.active_jobs["done"] = {"status": "completed"}
    for status in ("completed", "failed", "cancelled", "paused", "handoff_ready", "interrupted"):
        cad_agent._JOBS[status] = {"id": status, "status": status}
    empty = {"count": 0, "ids": []}
    assert local.get(DRAIN).json() == {
        "safe_to_restart": True,
        "active": {"captures": empty, "reconstructions": empty, "stitches": empty, "cad_jobs": empty},
        "server_pid": os.getpid(),
    }


def test_captures_block_a_restart(local: TestClient) -> None:
    hub.auto_scans.update(a={"status": "running"}, b={"status": "waiting_for_arm"})
    _check_busy(local, "captures", "a", "b")


def test_photos_still_on_the_phone_block_a_restart(local: TestClient) -> None:
    with local.websocket_connect(f"/ws/{SID}?role=single&device_name=iPhone") as phone:
        phone.receive_json()
        for pending, safe in ((3, False), (0, True)):
            phone.send_json({"type": "device_status", "device_name": "iPhone", "pending_uploads": pending})
            while phone.receive_json().get("type") != "devices_updated":
                pass
            body = local.get(DRAIN).json()
            assert body["safe_to_restart"] is safe
            assert body["active"]["captures"]["ids"] == ([] if safe else [SID])
            assert "iPhone" not in json.dumps(body)


def test_reconstructions_block_a_restart(local: TestClient) -> None:
    class Proc:
        returncode = None

    hub.active_jobs["a"] = {"status": "running"}
    hub.active_procs["b"] = Proc()  # type: ignore[assignment]
    _check_busy(local, "reconstructions", "a", "b")


@pytest.mark.parametrize("status", ["queued", "running", "waiting_input"])
def test_cad_jobs_block_a_restart(local: TestClient, status: str) -> None:
    cad_agent._JOBS[JOB] = _job(status=status)
    _check_busy(local, "cad_jobs", JOB)


def test_a_cad_job_is_busy_until_its_task_ends(scans: Path) -> None:
    async def check() -> None:
        cad_agent._JOBS[JOB] = _job(status="completed")
        cad_agent._JOB_TASKS[JOB] = asyncio.create_task(asyncio.sleep(30))
        assert cad_agent.active_job_ids() == [JOB]
        cad_agent._JOB_TASKS[JOB].cancel()
        await asyncio.gather(cad_agent._JOB_TASKS[JOB], return_exceptions=True)
        assert cad_agent.active_job_ids() == []

    asyncio.run(check())


def test_a_job_claimed_by_an_outside_agent_blocks_a_restart(scans: Path, local: TestClient) -> None:
    job = _job(status="handoff_ready")
    cad_agent._JOBS[JOB] = job
    cad_agent._save_job_state(_job_dir(scans), job)
    assert local.get(DRAIN).json()["safe_to_restart"] is True
    (_job_dir(scans) / "job_state.json").write_text(json.dumps({**job, "status": "running"}))
    _check_busy(local, "cad_jobs", JOB)


def test_a_stitch_blocks_a_restart_until_it_ends(
    scans: Path, local: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for sid in (SID, "scan_flip"):
        out = scans / sid / "output"
        out.mkdir(parents=True)
        (out / "calibrated_part_mm.stl").write_bytes(b"solid")
        (scans / sid / "session.json").write_text(json.dumps({"id": sid, "name": sid, "frames": []}))
    started, finish = threading.Event(), threading.Event()

    def slow_stitch(*_: Any, **__: Any) -> Dict[str, Any]:
        started.set()
        assert finish.wait(20)
        raise ValueError("The two scans do not line up")

    monkeypatch.setattr(server, "stitch_dual_pass_meshes", slow_stitch)
    replies = []
    request = threading.Thread(target=lambda: replies.append(
        local.post(f"/api/sessions/{SID}/stitch-flip", json={"flip_session_id": "scan_flip"})
    ))
    request.start()
    try:
        assert started.wait(10)
        _check_busy(local, "stitches", SID)
    finally:
        finish.set()
        request.join(20)
    assert replies[0].status_code == 400
    assert local.get(DRAIN).json()["safe_to_restart"] is True, "a failed stitch must not block restarts for good"


# ── Who may ask ──────────────────────────────────────────────────────────────


def test_without_a_token_only_this_computer_may_ask(scans: Path) -> None:
    with TestClient(server.app, client=("127.0.0.1", 50000)) as local:
        assert local.get(DRAIN).status_code == 200
        assert local.post(DRAIN).status_code == 405
        for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
            assert local.get(DRAIN, headers={header: "192.0.2.7"}).status_code == 403, "came through a proxy"
    with TestClient(server.app, client=("192.168.1.20", 50000)) as remote:
        assert remote.get(DRAIN).status_code == 403


def test_with_a_token_the_master_or_this_computer_may_ask(scans: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", MASTER)
    master = {"Authorization": f"Bearer {MASTER}"}
    with TestClient(server.app, client=("127.0.0.1", 50000)) as local, \
            TestClient(server.app, client=("192.168.1.20", 50000)) as remote:
        code = local.post("/api/auth/pair-code", headers=master).json()["code"]
        paired = remote.post("/api/auth/pair-exchange", json={"code": code, "device_name": "Phone"}).json()
        phone_cookie = f"{server.SESSION_COOKIE_NAME}={remote.cookies.get(server.SESSION_COOKIE_NAME)}"
        local.cookies.clear()
        remote.cookies.clear()

        assert local.get(DRAIN).status_code == 200
        for client in (local, remote):
            r = client.get(DRAIN, headers=master)
            assert r.status_code == 200
            assert MASTER not in r.text and paired["device_token"] not in r.text
            for login in ({"Authorization": f"Bearer {paired['device_token']}"}, {"Cookie": phone_cookie}):
                assert client.get(DRAIN, headers=login).status_code == 403, "a paired phone"
            assert client.get(DRAIN, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert remote.get(DRAIN).status_code == 401
        assert local.get(DRAIN, headers={"X-Forwarded-For": "192.0.2.7"}).status_code == 401
        # Only this one route is open to this computer without a login
        assert local.get("/api/sessions").status_code == 401


# ── Page files and the Swift engine ──────────────────────────────────────────


def test_nested_page_files_are_served(local: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assets = tmp_path / "assets"
    monkeypatch.setattr(server, "FRONTEND_ASSETS_DIR", assets)
    script, day, short = "application/javascript; charset=utf-8", "public, max-age=86400", "public, max-age=300"
    for path, mime, cache in (
        ("vendor/three/build/three.module.js", script, day),
        ("vendor/three/addons/loader.mjs", script, day),
        ("vendor/logo.svg", "image/svg+xml", day),
        ("js/cad_cards.js", script, "no-cache"),
        ("js/deep/part.mjs", script, "no-cache"),
        ("step.svg", "image/svg+xml", short),
        ("vendorish/icon.png", "image/png", short),
    ):
        (assets / path).parent.mkdir(parents=True, exist_ok=True)
        (assets / path).write_text(path)
        r = local.get(f"/assets/{path}")
        assert r.status_code == 200 and r.text == path, path
        assert (r.headers["content-type"], r.headers["cache-control"]) == (mime, cache), path


def test_unsafe_page_file_paths_are_refused(
    local: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = tmp_path / "assets"
    outside = tmp_path / "outside"
    monkeypatch.setattr(server, "FRONTEND_ASSETS_DIR", assets)
    for path in ("js/ok.js", "js/.hidden.js", ".git/a.js", "js/page.html", "js/noext"):
        (assets / path).parent.mkdir(parents=True, exist_ok=True)
        (assets / path).write_text("x")
    outside.mkdir()
    (outside / "secret.js").write_text("secret")
    (assets / "linked.js").symlink_to(outside / "secret.js")
    (assets / "linked_dir").symlink_to(outside, target_is_directory=True)
    (assets / "inside.js").symlink_to(assets / "js" / "ok.js")
    (assets / "folder.js").mkdir()

    assert local.get("/assets/js/ok.js").status_code == 200
    for path in (
        "", "/js/ok.js", "js//ok.js", "js/%2E/ok.js", "js/%2E%2E/js/ok.js", "%2E%2E/outside/secret.js",
        "..%2Foutside%2Fsecret.js", "js%5Cok.js", "js/.hidden.js", ".git/a.js", "js/page.html", "js/noext",
        "linked.js", "linked_dir/secret.js", "inside.js", "folder.js", "js/ok.js/", "js/gone.js", "js/%00.js",
    ):
        assert local.get(f"/assets/{path}").status_code == 404, path


def test_an_outdated_swift_engine_is_reported(
    local: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, program = tmp_path / "main.swift", tmp_path / "engine"
    monkeypatch.setattr(server, "SWIFT_ENGINE_SRC", source)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", program)
    assert server._swift_engine_stale() is False, "nothing is built"
    source.write_text("")
    assert server._swift_engine_stale() is False, "still nothing is built"
    program.write_text("")
    for source_age, expected in ((200, True), (100, False), (50, False)):
        os.utime(program, (100, 100))
        os.utime(source, (source_age, source_age))
        assert server._swift_engine_stale() is expected

    async def ready() -> bool:
        return True

    monkeypatch.setattr(hub, "check_swift_engine_ready", ready)
    assert local.get("/api/system").json()["swift_engine_stale"] is False
