# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and API tests for dynamic model discovery, TTL caching, safety guards, and recent models."""

from __future__ import annotations

import asyncio
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend import cad_agent
import backend.server as server
from backend.server import app

_LOCKED_DISCOVERY_KEYS = frozenset({
    "ok",
    "provider",
    "live",
    "cached",
    "source",
    "needs_api_key",
    "fetched_at",
    "note",
    "warning",
    "models",
    "model_ids",
})


@pytest.fixture(autouse=True)
def _isolate_cad_agent_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate SCANS_DIR, model catalog cache, job state, and CLI execution consent per test."""
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
    monkeypatch.setattr(server.hub, "last_remote_client", None)
    monkeypatch.setattr(server.hub, "last_remote_by_transport", {})
    cad_agent._MODEL_CATALOG_CACHE.clear()
    cad_agent._PUBLIC_CATALOG_CACHE.clear()
    cad_agent._JOBS.clear()
    cad_agent._JOB_TASKS.clear()
    monkeypatch.setattr(cad_agent, "_ACTIVE_JOB_TASK", None)
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)
    # Default offline HTTP stub so tests without an explicit mock never reach external networks.
    _install_mock_async_client(monkeypatch, lambda _req: httpx.Response(503))
    yield
    cad_agent._MODEL_CATALOG_CACHE.clear()
    cad_agent._PUBLIC_CATALOG_CACHE.clear()
    cad_agent._JOBS.clear()
    cad_agent._JOB_TASKS.clear()


def _make_client() -> TestClient:
    return TestClient(app, client=("127.0.0.1", 50000))


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _install_mock_async_client(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    """Route all cad_agent httpx.AsyncClient calls through httpx.MockTransport."""
    transport = httpx.MockTransport(handler)

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(cad_agent.httpx, "AsyncClient", _factory)


def _create_scan_fixture(scans_dir: Path, scan_id: str = "scan_dyn_01") -> Path:
    """Create a minimal watertight STL scan session inside isolated SCANS_DIR."""
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    (sdir / "session.json").write_text(
        json.dumps({"id": scan_id, "name": "Dynamic Model Bracket"}),
        encoding="utf-8",
    )
    mm = m3d.Manifold.cube([20.0, 15.0, 6.0], center=True).to_mesh()
    mesh = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=False,
    )
    stl_path = out_dir / "model_clean.stl"
    mesh.export(str(stl_path))
    return stl_path


def _wait_for_job_terminal(client: TestClient, job_id: str, timeout_s: float = 10.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/cad-agent/jobs/{job_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last.get("status") in ("handoff_ready", "completed", "failed", "cancelled"):
            return last
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for job {job_id}: last status={last.get('status')}")


def _assert_locked_discovery_shape(body: Dict[str, Any], expected_provider: str) -> None:
    assert set(body.keys()) == _LOCKED_DISCOVERY_KEYS
    assert body["ok"] is True
    assert body["provider"] == expected_provider
    assert isinstance(body["live"], bool)
    assert isinstance(body["cached"], bool)
    assert body["source"] in ("live", "recent", "alias", "fallback")
    assert isinstance(body["needs_api_key"], bool)
    assert isinstance(body["fetched_at"], str) and body["fetched_at"]
    assert isinstance(body["note"], str)
    assert body["warning"] is None or isinstance(body["warning"], str)
    assert isinstance(body["models"], list)
    assert isinstance(body["model_ids"], list)
    assert body["model_ids"] == [m["id"] for m in body["models"]]


def _fake_completed(
    args: List[str],
    stdout: str = "",
    stderr: str = "",
    returncode: int = 0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


# ---------------------------------------------------------------------------
# 1. Anthropic discovery
# ---------------------------------------------------------------------------


def test_anthropic_discovery_and_test_connection_warms_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: List[httpx.Request] = []
    anth_key = "sk-ant-test-dummy-987654"

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/v1/models"
        assert request.url.params.get("limit") == "100"
        assert request.headers.get("x-api-key") == anth_key
        assert request.headers.get("anthropic-version") == "2023-06-01"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "claude-3-5-sonnet-20241022",
                        "display_name": "Claude 3.5 Sonnet",
                        "created_at": "2024-10-22T00:00:00Z",
                    },
                    {
                        "id": "claude-opus-5-6",
                        "display_name": "Claude Opus 5.6",
                        "created_at": "2026-06-15T12:00:00Z",
                    },
                ]
            },
        )

    _install_mock_async_client(monkeypatch, _handler)
    monkeypatch.setattr(
        cad_agent,
        "detect_adapter_status",
        lambda adapter_id, settings=None: {"id": adapter_id, "name": "OpenSCAD", "available": True, "detected_path": "/usr/bin/openscad"},
    )

    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "anthropic", "api_key": anth_key},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        _assert_locked_discovery_shape(body, "anthropic")
        assert body["live"] is True
        assert body["cached"] is False
        assert body["source"] == "live"
        assert body["needs_api_key"] is False
        assert body["model_ids"][:2] == ["claude-opus-5-6", "claude-3-5-sonnet-20241022"]
        first = body["models"][0]
        assert first["id"] == "claude-opus-5-6"
        assert first["label"] == "Claude Opus 5.6"
        assert first["source"] == "live"
        assert isinstance(first["created"], int)
        assert len(requests) == 1

        # Clear cache and verify POST /test-connection populates available_models, model_items, and cache
        cad_agent._MODEL_CATALOG_CACHE.clear()
        rt = client.post(
            "/api/cad-agent/test-connection",
            json={
                "ai_provider": "anthropic",
                "api_key": anth_key,
                "cad_adapter": "openscad",
                "ping": False,
            },
        )
        assert rt.status_code == 200, rt.text
        tb = rt.json()
        assert tb["ai"]["ok"] is True
        assert tb["ai"]["available_models"][:2] == ["claude-opus-5-6", "claude-3-5-sonnet-20241022"]
        assert tb["ai"]["model_items"][0]["label"] == "Claude Opus 5.6"
        assert len(requests) == 2

        # Subsequent discovery request must hit the cache warmed by /test-connection
        r_cached = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "anthropic", "api_key": anth_key},
        )
        assert r_cached.status_code == 200, r_cached.text
        assert r_cached.json()["cached"] is True
        assert len(requests) == 2


# ---------------------------------------------------------------------------
# 2. OpenAI discovery
# ---------------------------------------------------------------------------


def test_openai_discovery_filters_non_chat_and_sorts_newest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        assert request.headers.get("authorization") == "Bearer sk-openai-test-0001"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "gpt-4o", "created": 1715000000},
                    {"id": "gpt-5.2", "created": 1770000000},
                    {"id": "text-embedding-3-large", "created": 1780000000},
                    {"id": "whisper-1", "created": 1780000001},
                    {"id": "tts-1-hd", "created": 1780000002},
                    {"id": "dall-e-3", "created": 1780000003},
                    {"id": "omni-moderation-latest", "created": 1780000004},
                    {"id": "gpt-4o-realtime-preview", "created": 1780000005},
                    {"id": "gpt-4o-audio-preview", "created": 1780000006},
                    {"id": "sora-1", "created": 1780000007},
                    {"id": "davinci-002", "created": 1780000008},
                    {"id": "babbage-002", "created": 1780000009},
                    {"id": "gpt-4o-search-api", "created": 1780000010},
                ]
            },
        )

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "openai", "api_key": "sk-openai-test-0001"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        _assert_locked_discovery_shape(body, "openai")
        live_ids = [m["id"] for m in body["models"] if m["source"] == "live"]
        assert live_ids == ["gpt-5.2", "gpt-4o"]


def test_openai_discovery_falls_back_to_unfiltered_when_all_excluded() -> None:
    items = cad_agent._parse_openai_models_payload({
        "data": [
            {"id": "text-embedding-3-small", "created": 1700000001},
            {"id": "whisper-1", "created": 1700000005},
        ]
    })
    assert [m["id"] for m in items] == ["whisper-1", "text-embedding-3-small"]


# ---------------------------------------------------------------------------
# 3. Google Gemini discovery & strict URL allowlist
# ---------------------------------------------------------------------------


def test_google_gemini_discovery_filters_and_sorts_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).startswith("https://generativelanguage.googleapis.com/v1beta/models")
        assert request.url.params.get("pageSize") == "100"
        assert request.headers.get("x-goog-api-key") == "AIza-test-dummy-0001"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-2.0-flash",
                        "displayName": "Gemini 2.0 Flash",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-2.5-pro",
                        "displayName": "Gemini 2.5 Pro",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-4-neon",
                        "displayName": "Gemini 4 Neon",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/text-embedding-004",
                        "displayName": "Text Embedding 004",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                    {
                        "name": "models/aqa",
                        "displayName": "AQA",
                        "supportedGenerationMethods": ["generateAnswer"],
                    },
                    {
                        "name": "models/imagen-3",
                        "displayName": "Imagen 3",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/veo-2",
                        "displayName": "Veo 2",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-2.5-flash-tts",
                        "displayName": "Gemini 2.5 Flash TTS",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-9-no-gen",
                        "displayName": "Gemini 9 No Gen",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                ]
            },
        )

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "google_gemini", "api_key": "AIza-test-dummy-0001"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        _assert_locked_discovery_shape(body, "google_gemini")
        live = [m for m in body["models"] if m["source"] == "live"]
        assert [m["id"] for m in live] == ["gemini-4-neon", "gemini-2.5-pro", "gemini-2.0-flash"]
        assert [m["label"] for m in live] == ["Gemini 4 Neon", "Gemini 2.5 Pro", "Gemini 2.0 Flash"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example.com/v1beta",
        "https://generativelanguage.googleapis.com/v1beta?key=abc",
        "https://generativelanguage.googleapis.com/v1beta#frag",
        "https://generativelanguage.googleapis.com/v10",
    ],
)
def test_google_gemini_post_models_rejects_disallowed_urls(bad_url: str) -> None:
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "google_gemini", "base_url": bad_url},
        )
        assert r.status_code == 400, f"Expected 400 for {bad_url}, got {r.status_code}: {r.text}"


# ---------------------------------------------------------------------------
# 4. OpenRouter discovery
# ---------------------------------------------------------------------------


def test_openrouter_discovery_without_api_key_filters_and_prioritizes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_auth: List[Optional[str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        assert request.url.path == "/api/v1/models"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "misc-vendor/ultra-new-chat",
                        "name": "Misc Ultra New",
                        "created": 1790000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "black-forest-labs/flux-pro",
                        "name": "FLUX Pro",
                        "created": 1795000000,
                        "architecture": {"output_modalities": ["image"]},
                    },
                    {
                        "id": "openai/gpt-5",
                        "name": "OpenAI GPT-5",
                        "created": 1775000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "anthropic/claude-opus-5-6",
                        "name": "Anthropic Claude Opus 5.6",
                        "created": 1780000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "google/gemini-4-neon",
                        "name": "Google Gemini 4 Neon",
                        "created": 1780000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "qwen/qwen3-coder",
                        "name": "Qwen3 Coder",
                        "created": 1770000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "deepseek/deepseek-r2",
                        "name": "DeepSeek R2",
                        "created": 1770000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "x-ai/grok-4",
                        "name": "Grok 4",
                        "created": 1765000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "meta-llama/llama-4-maverick",
                        "name": "Llama 4 Maverick",
                        "created": 1760000000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                ]
            },
        )

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        r_post = client.post("/api/cad-agent/models", json={"ai_provider": "openrouter"})
        assert r_post.status_code == 200, r_post.text
        bp = r_post.json()
        _assert_locked_discovery_shape(bp, "openrouter")
        assert bp["needs_api_key"] is False
        assert bp["live"] is True
        live_items = [m for m in bp["models"] if m["source"] == "live"]
        live_ids = [m["id"] for m in live_items]
        assert "black-forest-labs/flux-pro" not in live_ids
        # Flagship models precede non-flagship even when non-flagship is newer; tie on created breaks by flagship rank
        assert live_ids[0] == "anthropic/claude-opus-5-6"
        assert live_ids[1] == "google/gemini-4-neon"
        assert live_ids[2] == "openai/gpt-5"
        assert live_ids[-1] == "misc-vendor/ultra-new-chat"
        assert all(m["group"] == m["id"].split("/", 1)[0] for m in live_items)

        # GET endpoint also works without an API key and sends no Authorization header
        r_get = client.get("/api/cad-agent/models?provider=openrouter&refresh=true")
        assert r_get.status_code == 200, r_get.text
        bg = r_get.json()
        assert bg["needs_api_key"] is False
        assert bg["live"] is True
        assert bg["cached"] is False
        assert seen_auth == [None, None]


# ---------------------------------------------------------------------------
# 5. Local & harness providers
# ---------------------------------------------------------------------------


def test_ollama_lmstudio_llamacpp_and_custom_openai_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{cad_agent.OLLAMA_FIXED_URL}/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "qwen2.5-coder:14b",
                            "modified_at": "2026-01-10T00:00:00Z",
                            "details": {"parameter_size": "14.8B"},
                        },
                        {
                            "name": "llama3.3:latest",
                            "details": {},
                        },
                    ]
                },
            )
        if url == f"{cad_agent.LMSTUDIO_FIXED_URL}/models":
            return httpx.Response(200, json={"data": [{"id": "lm-qwen-coder"}]})
        if url == f"{cad_agent.LLAMACPP_FIXED_URL}/models":
            return httpx.Response(200, json={"data": [{"id": "gguf-deepseek-14b"}]})
        if url == "https://custom-a.example.com/v1/models":
            assert request.headers.get("authorization") == "Bearer sk-custom-a"
            return httpx.Response(200, json={"data": [{"id": "custom-data-model"}]})
        if url == "https://custom-b.example.com/v1/models":
            assert request.headers.get("authorization") is None
            return httpx.Response(200, json={"models": [{"id": "custom-models-obj"}, "custom-models-str"]})
        raise AssertionError(f"Unexpected URL: {url}")

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        ro = client.post("/api/cad-agent/models", json={"ai_provider": "ollama"})
        assert ro.status_code == 200, ro.text
        ol = {m["id"]: m for m in ro.json()["models"] if m["source"] == "live"}
        assert ol["qwen2.5-coder:14b"]["label"] == "qwen2.5-coder:14b (14.8B)"
        assert "llama3.3:latest" in ol

        rl = client.post("/api/cad-agent/models", json={"ai_provider": "lmstudio"})
        assert rl.status_code == 200, rl.text
        assert "lm-qwen-coder" in rl.json()["model_ids"]

        rc = client.post("/api/cad-agent/models", json={"ai_provider": "llamacpp_vllm"})
        assert rc.status_code == 200, rc.text
        assert "gguf-deepseek-14b" in rc.json()["model_ids"]

        rca = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "custom_openai", "base_url": "https://custom-a.example.com/v1", "api_key": "sk-custom-a"},
        )
        assert rca.status_code == 200, rca.text
        assert "custom-data-model" in rca.json()["model_ids"]

        rcb = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "custom_openai", "base_url": "https://custom-b.example.com/v1"},
        )
        assert rcb.status_code == 200, rcb.text
        assert "custom-models-obj" in rcb.json()["model_ids"]
        assert "custom-models-str" in rcb.json()["model_ids"]


def test_opencode_and_t3_code_discovery_and_local_models(monkeypatch: pytest.MonkeyPatch) -> None:
    oc_lines = "\n".join([f"opencode/model-{i:03d}" for i in range(170)])
    t3_calls: List[List[str]] = []

    def _fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "/fake/opencode" and cmd[1:] == ["models"]:
            return _fake_completed(cmd, stdout=oc_lines)
        if cmd[0] == "/fake/t3" and cmd[:3] == ["/fake/t3", "thread", "list"]:
            t3_calls.append(cmd)
            if "--project" in cmd:
                return _fake_completed(cmd, stderr="project not registered", returncode=1)
            payload = [
                {
                    "id": "thr_old",
                    "providerInstanceId": "antigravity",
                    "model": "gemini-4-carbon",
                    "updatedAt": "2026-06-01T10:00:00Z",
                },
                {
                    "id": "thr_new",
                    "providerInstanceId": "claudeAgent",
                    "model": "claude-opus-5-6",
                    "updatedAt": "2026-06-20T12:00:00Z",
                },
            ]
            return _fake_completed(cmd, stdout=json.dumps(payload))
        raise AssertionError(f"Unexpected subprocess call: {cmd}")

    monkeypatch.setattr(cad_agent, "_find_opencode_bin", lambda: "/fake/opencode")
    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "/fake/t3")
    monkeypatch.setattr(cad_agent, "_find_ollama_bin", lambda: "/fake/ollama")
    monkeypatch.setattr(cad_agent.subprocess, "run", _fake_run)

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{cad_agent.OLLAMA_FIXED_URL}/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5-coder:14b", "details": {"parameter_size": "14.8B"}}]})
        if url == f"{cad_agent.LMSTUDIO_FIXED_URL}/models":
            return httpx.Response(200, json={"data": [{"id": "lm-live"}]})
        if url == f"{cad_agent.LLAMACPP_FIXED_URL}/models":
            return httpx.Response(200, json={"data": [{"id": "vllm-live"}]})
        if url == cad_agent._PUBLIC_OPENROUTER_MODELS_URL:
            return httpx.Response(503)
        raise AssertionError(f"Unexpected HTTP URL: {url}")

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        # OpenCode caps at 150 models
        r_oc = client.post("/api/cad-agent/models", json={"ai_provider": "opencode"})
        assert r_oc.status_code == 200, r_oc.text
        oc_live = [m for m in r_oc.json()["models"] if m["source"] == "live"]
        assert len(oc_live) == 150
        assert oc_live[0]["id"] == "opencode/model-000"
        assert oc_live[-1]["id"] == "opencode/model-149"

        # T3 Code falls back from --project to bare --json, sorts by updatedAt desc, merges opencode:<slug>, includes auto alias
        r_t3 = client.post("/api/cad-agent/models", json={"ai_provider": "t3_code"})
        assert r_t3.status_code == 200, r_t3.text
        t3_body = r_t3.json()
        _assert_locked_discovery_shape(t3_body, "t3_code")
        assert any("--project" in c for c in t3_calls)
        assert any("--project" not in c for c in t3_calls)
        t3_live = [m for m in t3_body["models"] if m["source"] == "live"]
        assert t3_live[0]["id"] == "claudeAgent:claude-opus-5-6"
        assert t3_live[1]["id"] == "antigravity:gemini-4-carbon"
        assert "opencode:opencode/model-000" in [m["id"] for m in t3_live]
        auto_item = next(m for m in t3_body["models"] if m["id"] == "auto")
        assert auto_item["label"] == "T3 Project Default (Auto)"
        assert auto_item["source"] == "alias"

        # GET /api/cad-agent/local-models returns legacy + new keys and populates _MODEL_CATALOG_CACHE
        cad_agent._MODEL_CATALOG_CACHE.clear()
        r_loc = client.get("/api/cad-agent/local-models")
        assert r_loc.status_code == 200, r_loc.text
        lb = r_loc.json()
        for key in ("ollama", "lmstudio", "llamacpp_vllm", "opencode", "t3_code", "models"):
            assert key in lb
        assert lb["ollama"]["online"] is True
        assert lb["ollama"]["models"] == ["qwen2.5-coder:14b"]
        assert lb["lmstudio"]["models"] == ["lm-live"]
        assert lb["llamacpp_vllm"]["models"] == ["vllm-live"]
        assert len(lb["opencode"]["models"]) == 150
        assert "claudeAgent:claude-opus-5-6" in lb["t3_code"]["models"]
        cached_providers = {k[0] for k in cad_agent._MODEL_CATALOG_CACHE}
        assert {"ollama", "lmstudio", "llamacpp_vllm", "opencode", "t3_code"}.issubset(cached_providers)


def test_claude_code_and_external_agent_models() -> None:
    with _make_client() as client:
        # Save a custom recent model for claude_code
        r_cfg = client.post(
            "/api/cad-agent/config",
            json={"ai_provider": "claude_code", "model": "claude-opus-5-6"},
        )
        assert r_cfg.status_code == 200, r_cfg.text

        r_cc = client.get("/api/cad-agent/models?provider=claude_code")
        assert r_cc.status_code == 200, r_cc.text
        cc = r_cc.json()
        _assert_locked_discovery_shape(cc, "claude_code")
        assert cc["source"] == "alias"
        assert cc["live"] is False
        assert cc["model_ids"][0] == "claude-opus-5-6"
        assert cc["models"][0]["source"] == "recent"
        aliases = {m["id"]: m for m in cc["models"] if m["source"] == "alias"}
        assert set(aliases.keys()) == {"sonnet", "opus", "haiku", "default"}

        st = client.get("/api/cad-agent/status").json()
        cc_prov = next(p for p in st["providers"] if p["id"] == "claude_code")
        assert cc_prov["uses_rolling_aliases"] is True

        r_ext = client.get("/api/cad-agent/models?provider=external_agent")
        assert r_ext.status_code == 200, r_ext.text
        ext = r_ext.json()
        _assert_locked_discovery_shape(ext, "external_agent")
        assert ext["model_ids"] == ["external-mcp-agent"]


# ---------------------------------------------------------------------------
# 6. Rolling / auto CLI handling & flag-injection guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["", "auto", "AUTO", "default", "t3:default", "T3:DEFAULT"])
def test_parse_t3_model_auto_aliases(raw: str) -> None:
    assert cad_agent._parse_t3_model(raw) == (None, "")


def test_flag_injection_guard_helpers() -> None:
    assert cad_agent._safe_cli_model_arg("--evil-flag") == ""
    assert cad_agent._safe_cli_model_arg("-x") == ""
    assert cad_agent._safe_cli_model_arg("gpt-5.2") == "gpt-5.2"
    assert cad_agent._claude_cli_model_arg("default") == ""
    assert cad_agent._claude_cli_model_arg("DEFAULT") == ""
    assert cad_agent._claude_cli_model_arg("--evil-flag") == ""
    assert cad_agent._claude_cli_model_arg("sonnet") == "sonnet"
    assert cad_agent._parse_t3_model("--evil-flag") == (None, "")
    assert cad_agent._parse_t3_model("--bad:model") == (None, "model")
    assert cad_agent._parse_t3_model("claudeAgent:--evil") == (None, "claudeAgent")


def test_run_and_test_connection_omit_auto_and_default_model_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    _create_scan_fixture(cad_agent.SCANS_DIR, "scan_cli_flags")
    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "/fake/t3")
    monkeypatch.setattr(cad_agent, "_find_claude_bin", lambda: "/fake/claude")
    monkeypatch.setattr(
        cad_agent,
        "detect_adapter_status",
        lambda adapter_id, settings=None: {"id": adapter_id, "name": "OpenSCAD", "available": True, "detected_path": "/usr/bin/openscad"},
    )

    seen_ping_cmds: List[List[str]] = []

    def _fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd == ["/fake/claude", "--version"]:
            return _fake_completed(cmd, stdout="claude 1.2.3")
        if cmd[0] == "/fake/claude" and "-p" in cmd:
            seen_ping_cmds.append(cmd)
            return _fake_completed(cmd, stdout="OK_CAD")
        raise AssertionError(f"Unexpected subprocess call: {cmd}")

    monkeypatch.setattr(cad_agent.subprocess, "run", _fake_run)

    with _make_client() as client:
        # t3_code with model="auto" omits --provider and --model from t3_command
        r_t3 = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_cli_flags",
                "ai_provider": "t3_code",
                "model": "auto",
                "cad_adapter": "openscad",
            },
        )
        assert r_t3.status_code == 200, r_t3.text
        t3_job = _wait_for_job_terminal(client, r_t3.json()["job_id"])
        assert t3_job["status"] == "handoff_ready"
        t3_tokens = shlex.split(t3_job["t3_command"])
        assert "--provider" not in t3_tokens
        assert "--model" not in t3_tokens

        # claude_code with model="default" omits --model from cli_command
        r_cc = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_cli_flags",
                "ai_provider": "claude_code",
                "model": "default",
                "cad_adapter": "openscad",
            },
        )
        assert r_cc.status_code == 200, r_cc.text
        cc_job = _wait_for_job_terminal(client, r_cc.json()["job_id"])
        assert cc_job["status"] == "handoff_ready"
        cc_tokens = shlex.split(cc_job["cli_command"])
        assert "--model" not in cc_tokens

        # claude_code test-connection ping_cmd omits --model for "default" and "--evil-flag"
        for bad_or_default in ("default", "--evil-flag"):
            rt = client.post(
                "/api/cad-agent/test-connection",
                json={
                    "ai_provider": "claude_code",
                    "model": bad_or_default,
                    "cad_adapter": "openscad",
                    "ping": True,
                },
            )
            assert rt.status_code == 200, rt.text
        assert len(seen_ping_cmds) == 2
        assert all("--model" not in cmd for cmd in seen_ping_cmds)


# ---------------------------------------------------------------------------
# 7. TTL cache, key security, mutation gate, status, recent_models & sanitization
# ---------------------------------------------------------------------------


def test_ttl_cache_refresh_expiry_and_no_raw_api_key_in_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    secret_key = "fake-anthropic-cache-test-42"

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"data": [{"id": f"claude-gen-{calls}", "display_name": f"Gen {calls}"}]})

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        r1 = client.post("/api/cad-agent/models", json={"ai_provider": "anthropic", "api_key": secret_key})
        assert r1.status_code == 200
        assert r1.json()["cached"] is False
        assert calls == 1

        # Verify raw API key does not appear anywhere in cache keys or values
        cache_dump = json.dumps(
            [{"key": list(k), "val": v} for k, v in cad_agent._MODEL_CATALOG_CACHE.items()]
        )
        assert secret_key not in cache_dump

        # Cache hit avoids second HTTP call
        r2 = client.post("/api/cad-agent/models", json={"ai_provider": "anthropic", "api_key": secret_key})
        assert r2.status_code == 200
        assert r2.json()["cached"] is True
        assert calls == 1

        # refresh=True bypasses cache
        r3 = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "anthropic", "api_key": secret_key, "refresh": True},
        )
        assert r3.status_code == 200
        assert r3.json()["cached"] is False
        assert calls == 2

        # Expire cache entries past _MODEL_CATALOG_TTL_S (300s)
        for entry in cad_agent._MODEL_CATALOG_CACHE.values():
            entry["fetched_epoch"] -= cad_agent._MODEL_CATALOG_TTL_S + 1.0

        r4 = client.post("/api/cad-agent/models", json={"ai_provider": "anthropic", "api_key": secret_key})
        assert r4.status_code == 200
        assert r4.json()["cached"] is False
        assert calls == 3


def test_saved_api_key_never_leaks_across_provider_or_host(monkeypatch: pytest.MonkeyPatch) -> None:
    saved_key = "sk-openai-saved-secret-0099"
    seen_headers: List[Dict[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append({"url": str(request.url), **{k.lower(): v for k, v in request.headers.items()}})
        return httpx.Response(200, json={"data": [{"id": "gpt-4o"}]})

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        r_save = client.post(
            "/api/cad-agent/config",
            json={
                "ai_provider": "openai",
                "base_url": "https://api.openai.com/v1",
                "api_key": saved_key,
            },
        )
        assert r_save.status_code == 200, r_save.text

        # Different provider without api_key -> needs_api_key=True, no outbound call with saved key
        r_other_prov = client.post("/api/cad-agent/models", json={"ai_provider": "anthropic"})
        assert r_other_prov.status_code == 200, r_other_prov.text
        assert r_other_prov.json()["needs_api_key"] is True
        assert seen_headers == []

        # Same provider, different host without api_key -> needs_api_key=True, no outbound call with saved key
        r_other_host = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "openai", "base_url": "https://other.example.com/v1"},
        )
        assert r_other_host.status_code == 200, r_other_host.text
        assert r_other_host.json()["needs_api_key"] is True
        assert seen_headers == []

        # Custom endpoint with different host never receives OpenAI saved key either
        r_custom = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "custom_openai", "base_url": "https://other.example.com/v1"},
        )
        assert r_custom.status_code == 200, r_custom.text
        assert len(seen_headers) == 1
        assert saved_key not in json.dumps(seen_headers)


def test_models_endpoint_validation_and_mutation_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    with _make_client() as client:
        assert client.get("/api/cad-agent/models?provider=bogus").status_code == 400
        r_415 = client.post(
            "/api/cad-agent/models",
            content="ai_provider=openrouter",
            headers={"Content-Type": "text/plain"},
        )
        assert r_415.status_code == 415

    with TestClient(app, client=("203.0.113.10", 54321)) as remote_client:
        r_403 = remote_client.post("/api/cad-agent/models", json={"ai_provider": "openrouter"})
        assert r_403.status_code == 403


def test_status_makes_zero_http_calls_and_reflects_warm_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail_http(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"GET /status must not make outbound HTTP calls: {request.url}")

    _install_mock_async_client(monkeypatch, _fail_http)
    cad_agent._set_cached_model_entry(
        "ollama",
        cad_agent.OLLAMA_FIXED_URL,
        "",
        live=True,
        items=[{"id": "qwen3:32b", "label": "qwen3:32b (32.8B)", "source": "live"}],
        note="cached",
    )

    with _make_client() as client:
        r = client.get("/api/cad-agent/status")
        assert r.status_code == 200, r.text
        body = r.json()
        assert "recent_models" in body["config"]
        assert isinstance(body["config"]["recent_models"], dict)
        for p in body["providers"]:
            assert isinstance(p["supports_live_discovery"], bool)
            assert isinstance(p["uses_rolling_aliases"], bool)
            assert isinstance(p["model_items"], list)
            assert p["models"] == [m["id"] for m in p["model_items"]]
        ollama_p = next(p for p in body["providers"] if p["id"] == "ollama")
        assert ollama_p["supports_live_discovery"] is True
        assert ollama_p["models"][0] == "qwen3:32b"
        assert ollama_p["model_items"][0]["source"] == "live"


def test_recent_models_persistence_mru_cap_promotion_and_config_rejects_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _create_scan_fixture(cad_agent.SCANS_DIR, "scan_recent_01")

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"id": "gpt-live-star", "created": 1780000000}]},
        )

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        # Reject direct recent_models write via POST /config
        r_reject = client.post(
            "/api/cad-agent/config",
            json={"ai_provider": "openai", "recent_models": {"openai": ["hacked"]}},
        )
        assert r_reject.status_code == 400

        # Save 9 distinct models + duplicate to verify MRU ordering, dedup, and cap of 8
        for i in range(9):
            r = client.post(
                "/api/cad-agent/config",
                json={"ai_provider": "openai", "model": f"gpt-m-{i}"},
            )
            assert r.status_code == 200, r.text
        r_dup = client.post(
            "/api/cad-agent/config",
            json={"ai_provider": "openai", "model": "gpt-m-3"},
        )
        assert r_dup.status_code == 200, r_dup.text
        recent_after_cfg = r_dup.json()["config"]["recent_models"]["openai"]
        assert len(recent_after_cfg) == 8
        assert recent_after_cfg == [
            "gpt-m-3",
            "gpt-m-8",
            "gpt-m-7",
            "gpt-m-6",
            "gpt-m-5",
            "gpt-m-4",
            "gpt-m-2",
            "gpt-m-1",
        ]

        # POST /run persists the run's model at the front of recent_models
        r_run = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_recent_01",
                "ai_provider": "openai",
                "model": "gpt-live-star",
                "cad_adapter": "openscad",
            },
        )
        assert r_run.status_code == 200, r_run.text
        _wait_for_job_terminal(client, r_run.json()["job_id"])

        st = client.get("/api/cad-agent/status").json()
        recent_after_run = st["config"]["recent_models"]["openai"]
        assert len(recent_after_run) == 8
        assert recent_after_run[0] == "gpt-live-star"

        # When recent model is also returned in live discovery, it is promoted to source == "live"
        r_disc = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "openai", "api_key": "sk-openai-test-promo"},
        )
        assert r_disc.status_code == 200, r_disc.text
        models = r_disc.json()["models"]
        assert models[0]["id"] == "gpt-live-star"
        assert models[0]["source"] == "live"
        assert models[1]["id"] == "gpt-m-3"
        assert models[1]["source"] == "recent"


def test_sanitize_model_item_control_chars_empty_and_truncation() -> None:
    assert cad_agent._sanitize_model_item("") is None
    assert cad_agent._sanitize_model_item("   \t\n  ") is None
    assert cad_agent._sanitize_model_item("\x00\x07\x1b\x7f") is None
    assert cad_agent._sanitize_model_item(None) is None

    long_id = "m" * 200
    long_label = "L" * 260
    item = cad_agent._sanitize_model_item(
        f"\x00{long_id}\x1f",
        label=f"\x07{long_label}\x7f",
        source="live",
        group="\x1bvendor\x00",
    )
    assert item is not None
    assert item["id"] == "m" * 160
    assert len(item["id"]) == 160
    assert item["label"] == "L" * 200
    assert len(item["label"]) == 200
    assert item["group"] == "vendor"
    assert item["source"] == "live"


# ---------------------------------------------------------------------------
# 8. Security & efficiency regressions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "expected_raw_path", "expect_quoted_slash"),
    [
        ("../files", b"/v1beta/models/..%2Ffiles:generateContent", True),
        ("models/gemini-4-neon", b"/v1beta/models/gemini-4-neon:generateContent", False),
        ("models/models/../secret", b"/v1beta/models/models%2F..%2Fsecret:generateContent", True),
    ],
)
def test_gemini_generate_content_quotes_path_traversal(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    expected_raw_path: bytes,
    expect_quoted_slash: bool,
) -> None:
    captured: List[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]},
        )

    _install_mock_async_client(monkeypatch, _handler)
    out = asyncio.run(
        cad_agent._call_ai_provider_for_cad_script(
            "google_gemini",
            model,
            "https://generativelanguage.googleapis.com/v1beta",
            "AIza-test",
            "sys",
            "user",
        )
    )
    assert out == "ok"
    assert len(captured) == 1
    req = captured[0]
    assert req.url.raw_path == expected_raw_path
    assert req.url.raw_path.startswith(b"/v1beta/models/")
    assert str(req.url).startswith("https://generativelanguage.googleapis.com/v1beta/models/")
    assert (b"%2F" in req.url.raw_path) is expect_quoted_slash


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://generativelanguage.googleapis.com/v1alpha",
        "https://generativelanguage.googleapis.com/v1beta/extra",
        "https://generativelanguage.googleapis.com/v1beta/%2e%2e",
    ],
)
def test_gemini_validate_provider_url_strict_path_rejection(bad_url: str) -> None:
    with pytest.raises(ValueError):
        cad_agent._validate_provider_url("google_gemini", bad_url)
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "google_gemini", "base_url": bad_url},
        )
        assert r.status_code == 400, f"Expected 400 for {bad_url}, got {r.status_code}: {r.text}"


@pytest.mark.parametrize(
    "good_url",
    [
        "https://generativelanguage.googleapis.com/v1",
        "https://generativelanguage.googleapis.com/v1beta",
    ],
)
def test_gemini_validate_provider_url_accepts_v1_and_v1beta(good_url: str) -> None:
    assert cad_agent._validate_provider_url("google_gemini", good_url) == good_url
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "google_gemini", "base_url": good_url},
        )
        assert r.status_code == 200, r.text
        assert r.json()["needs_api_key"] is True


def test_model_catalog_cache_bounded_at_64_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "claude-bound-test"}]})

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        for i in range(80):
            r = client.post(
                "/api/cad-agent/models",
                json={"ai_provider": "anthropic", "api_key": f"sk-ant-bound-{i:03d}"},
            )
            assert r.status_code == 200, r.text
    assert len(cad_agent._MODEL_CATALOG_CACHE) <= 64
    assert len(cad_agent._MODEL_CATALOG_CACHE) == 64


def test_post_models_master_only_while_get_models_readable_by_paired_device(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "CERTS_DIR", tmp_path / "certs")
    with server._PAIR_CODES_LOCK:
        server._PAIR_CODES.clear()
    with server._PAIR_EXCHANGE_FAILS_LOCK:
        server._PAIR_EXCHANGE_FAILS.clear()
    with server._PAIRED_DEVICES_LOCK:
        server._PAIRED_DEVICES_CACHE = None

    master_token = "master-secret-token-xyz"
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", master_token)
    master_headers = {"Authorization": f"Bearer {master_token}"}

    with _make_client() as client:
        pc = client.post("/api/auth/pair-code", headers=master_headers)
        assert pc.status_code == 200, pc.text
        code = pc.json()["code"]
        assert code

        ex = client.post(
            "/api/auth/pair-exchange",
            json={"code": code, "device_name": "Regression Test Phone"},
        )
        assert ex.status_code == 200, ex.text
        device_token = ex.json()["device_token"]
        client.cookies.clear()

        dev_headers = {"Authorization": f"Bearer {device_token}"}
        r_dev_post = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "claude_code"},
            headers=dev_headers,
        )
        assert r_dev_post.status_code == 403, r_dev_post.text

        r_dev_get = client.get(
            "/api/cad-agent/models?provider=claude_code",
            headers=dev_headers,
        )
        assert r_dev_get.status_code == 200, r_dev_get.text

        r_master_post = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "claude_code"},
            headers=master_headers,
        )
        assert r_master_post.status_code == 200, r_master_post.text


def test_discover_provider_models_rejects_oversized_response_without_json_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oversized_body = b'{"data":[]}' + (b" " * (4 * 1024 * 1024 + 1024))
    assert len(oversized_body) > 4 * 1024 * 1024

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=oversized_body,
        )

    _install_mock_async_client(monkeypatch, _handler)
    loads_calls: List[int] = []
    orig_loads = cad_agent.json.loads

    def _spy_loads(s: Any, *args: Any, **kwargs: Any) -> Any:
        loads_calls.append(len(s))
        return orig_loads(s, *args, **kwargs)

    monkeypatch.setattr(cad_agent.json, "loads", _spy_loads)
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "anthropic", "api_key": "sk-ant-oversized-test"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        _assert_locked_discovery_shape(body, "anthropic")
        assert body["live"] is False
        assert "ValueError" in (body["warning"] or "")
        assert all(n <= 4 * 1024 * 1024 for n in loads_calls)


def test_discover_provider_models_does_not_follow_302_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    follow_flags: List[Any] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "redirected.example.com":
            raise AssertionError(f"Must not follow redirect to {request.url}")
        return httpx.Response(
            302,
            headers={"Location": "https://redirected.example.com/models"},
        )

    transport = httpx.MockTransport(_handler)

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        follow_flags.append(kwargs.get("follow_redirects"))
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(cad_agent.httpx, "AsyncClient", _factory)
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "anthropic", "api_key": "sk-ant-redirect-test"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        _assert_locked_discovery_shape(body, "anthropic")
        assert body["live"] is False
        assert "HTTP 302" in (body["warning"] or "")
        assert follow_flags == [False]


def test_post_models_refresh_string_false_hits_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"data": [{"id": f"claude-cache-{calls}"}]})

    _install_mock_async_client(monkeypatch, _handler)
    key = "sk-ant-refresh-str-false"
    with _make_client() as client:
        r1 = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "anthropic", "api_key": key},
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["cached"] is False
        assert calls == 1

        r2 = client.post(
            "/api/cad-agent/models",
            json={"ai_provider": "anthropic", "api_key": key, "refresh": "false"},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["cached"] is True
        assert calls == 1


def test_local_models_calls_list_opencode_models_sync_only_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oc_calls = 0

    def _spy_list_opencode(oc_bin: str) -> List[str]:
        nonlocal oc_calls
        oc_calls += 1
        assert oc_bin == "/fake/opencode"
        return ["opencode/model-alpha"]

    def _fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "/fake/t3" and cmd[:3] == ["/fake/t3", "thread", "list"]:
            payload = [
                {
                    "id": "thr_1",
                    "providerInstanceId": "claudeAgent",
                    "model": "claude-opus-5-6",
                    "updatedAt": "2026-06-20T12:00:00Z",
                }
            ]
            return _fake_completed(cmd, stdout=json.dumps(payload))
        raise AssertionError(f"Unexpected subprocess call: {cmd}")

    monkeypatch.setattr(cad_agent, "_find_opencode_bin", lambda: "/fake/opencode")
    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "/fake/t3")
    monkeypatch.setattr(cad_agent, "_find_ollama_bin", lambda: None)
    monkeypatch.setattr(cad_agent, "_list_opencode_models_sync", _spy_list_opencode)
    monkeypatch.setattr(cad_agent.subprocess, "run", _fake_run)

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        r = client.get("/api/cad-agent/local-models")
        assert r.status_code == 200, r.text
        body = r.json()
        assert oc_calls == 1
        assert body["opencode"]["models"] == ["opencode/model-alpha"]
        assert "claudeAgent:claude-opus-5-6" in body["t3_code"]["models"]
        assert "opencode:opencode/model-alpha" in body["t3_code"]["models"]


def test_t3_command_uses_double_dash_before_positionals(monkeypatch: pytest.MonkeyPatch) -> None:
    _create_scan_fixture(cad_agent.SCANS_DIR, "scan_t3_dd_01")
    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "/fake/t3")
    with _make_client() as client:
        r = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_t3_dd_01",
                "ai_provider": "t3_code",
                "model": "auto",
                "cad_adapter": "solidcraft",
            },
        )
        assert r.status_code == 200, r.text
        job = _wait_for_job_terminal(client, r.json()["job_id"])
        assert job["status"] == "handoff_ready"
        tokens = shlex.split(job["t3_command"])
        assert "--" in tokens
        dd_idx = tokens.index("--")
        assert tokens[dd_idx + 1] == str(cad_agent.ROOT_DIR)
        assert tokens[:dd_idx][-1] == "--json"


def test_test_connection_enforces_no_redirects_and_bounded_response_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    follow_flags: List[Any] = []
    mode = "redirect"

    def _handler(request: httpx.Request) -> httpx.Response:
        if mode == "redirect":
            return httpx.Response(302, headers={"Location": "https://evil.example.com/steal"})
        big_body = b'{"data": [' + (b'"x",' * 1_200_000) + b'"y"]}'
        assert len(big_body) > cad_agent._MAX_MODEL_RESPONSE_BYTES
        return httpx.Response(200, content=big_body, headers={"content-type": "application/json"})

    transport = httpx.MockTransport(_handler)

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        follow_flags.append(kwargs.get("follow_redirects"))
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(cad_agent.httpx, "AsyncClient", _factory)
    with _make_client() as client:
        r_redir = client.post(
            "/api/cad-agent/test-connection",
            json={
                "ai_provider": "anthropic",
                "api_key": "sk-ant-tc-redir",
                "cad_adapter": "openscad",
            },
        )
        assert r_redir.status_code == 200, r_redir.text
        redir_ai = r_redir.json()["ai"]
        assert redir_ai["ok"] is False
        assert "HTTP 302" in redir_ai["message"]
        assert follow_flags == [False]

        mode = "oversized"
        r_big = client.post(
            "/api/cad-agent/test-connection",
            json={
                "ai_provider": "anthropic",
                "api_key": "sk-ant-tc-big",
                "cad_adapter": "openscad",
            },
        )
        assert r_big.status_code == 200, r_big.text
        big_ai = r_big.json()["ai"]
        assert big_ai["ok"] is False
        assert "byte limit" in big_ai["message"].lower()
        assert follow_flags == [False, False]


# ---------------------------------------------------------------------------
# 9. Public release catalog discovery for claude_code & t3_code
# ---------------------------------------------------------------------------


def test_claude_code_discovers_live_public_releases_and_falls_back_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    online = True
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert str(request.url) == cad_agent._PUBLIC_OPENROUTER_MODELS_URL
        if not online:
            raise httpx.ConnectError("offline")
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "anthropic/claude-sonnet-5.6",
                        "name": "Anthropic: Claude Sonnet 5.6",
                        "created": 1785000000,
                    },
                    {
                        "id": "anthropic/claude-opus-5.6",
                        "name": "Anthropic: Claude Opus 5.6",
                        "created": 1790000000,
                    },
                    {
                        "id": "anthropic/claude-opus-5.6:thinking",
                        "name": "Anthropic: Claude Opus 5.6 (Thinking)",
                        "created": 1795000000,
                    },
                    {
                        "id": "google/gemini-4-neon",
                        "name": "Google: Gemini 4 Neon",
                        "created": 1799000000,
                    },
                ]
            },
        )

    _install_mock_async_client(monkeypatch, _handler)
    with _make_client() as client:
        r = client.post("/api/cad-agent/models", json={"ai_provider": "claude_code"})
        assert r.status_code == 200, r.text
        body = r.json()
        _assert_locked_discovery_shape(body, "claude_code")
        assert body["live"] is True
        assert body["cached"] is False
        assert body["source"] == "live"
        assert "live Claude release(s)" in body["note"]
        live_items = [m for m in body["models"] if m["source"] == "live"]
        assert [m["id"] for m in live_items] == ["claude-opus-5-6", "claude-sonnet-5-6"]
        assert live_items[0]["label"] == "Claude Opus 5.6"
        assert live_items[1]["label"] == "Claude Sonnet 5.6"
        assert "claude-opus-5-6:thinking" not in body["model_ids"]
        aliases = {m["id"] for m in body["models"] if m["source"] == "alias"}
        assert aliases == {"sonnet", "opus", "haiku", "default"}
        assert calls == 1

        # Second call hits 300s TTL cache
        r_cached = client.post("/api/cad-agent/models", json={"ai_provider": "claude_code"})
        assert r_cached.status_code == 200, r_cached.text
        assert r_cached.json()["cached"] is True
        assert calls == 1

        # GET /status stays non-blocking and reports supports_live_discovery + uses_rolling_aliases
        st = client.get("/api/cad-agent/status").json()
        providers = {p["id"]: p for p in st["providers"]}
        assert providers["claude_code"]["supports_live_discovery"] is True
        assert providers["claude_code"]["uses_rolling_aliases"] is True
        assert providers["claude_code"]["models"][:2] == ["claude-opus-5-6", "claude-sonnet-5-6"]
        assert providers["external_agent"]["supports_live_discovery"] is False
        assert calls == 1

        # Offline fallback degrades cleanly to rolling aliases
        online = False
        cad_agent._MODEL_CATALOG_CACHE.clear()
        cad_agent._PUBLIC_CATALOG_CACHE.clear()
        r_off = client.post("/api/cad-agent/models", json={"ai_provider": "claude_code"})
        assert r_off.status_code == 200, r_off.text
        off_body = r_off.json()
        assert off_body["live"] is False
        assert off_body["source"] == "alias"
        assert {"sonnet", "opus", "haiku", "default"}.issubset(set(off_body["model_ids"]))


def test_t3_code_augments_threads_with_public_releases_prioritizing_thread_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "/fake/opencode" and cmd[1:] == ["models"]:
            return _fake_completed(cmd, stdout="opencode/big-pickle\n")
        if cmd[0] == "/fake/t3" and cmd[:3] == ["/fake/t3", "thread", "list"]:
            # Threads have ONLY gemini-4-carbon (no Opus 5.6 yet)
            payload = [
                {
                    "id": "thr_existing",
                    "providerInstanceId": "antigravity",
                    "model": "gemini-4-carbon",
                    "updatedAt": "2026-06-01T10:00:00Z",
                }
            ]
            return _fake_completed(cmd, stdout=json.dumps(payload))
        raise AssertionError(f"Unexpected subprocess call: {cmd}")

    def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == cad_agent._PUBLIC_OPENROUTER_MODELS_URL
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "anthropic/claude-opus-5.6",
                        "name": "Anthropic: Claude Opus 5.6",
                        "created": 1790000000,
                    },
                    {
                        "id": "anthropic/claude-sonnet-5.6",
                        "name": "Anthropic: Claude Sonnet 5.6",
                        "created": 1785000000,
                    },
                    {
                        "id": "google/gemini-4-neon",
                        "name": "Google: Gemini 4 Neon",
                        "created": 1788000000,
                    },
                    {
                        "id": "google/gemini-4-neon:free",
                        "name": "Google: Gemini 4 Neon (Free)",
                        "created": 1789000000,
                    },
                    {
                        "id": "google/gemini-2.5-flash-tts",
                        "name": "Google: Gemini 2.5 Flash TTS",
                        "created": 1787000000,
                    },
                    {
                        "id": "google/gemini-2.5-flash-nano-banana",
                        "name": "Google: Nano Banana",
                        "created": 1787000001,
                    },
                ]
            },
        )

    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "/fake/t3")
    monkeypatch.setattr(cad_agent, "_find_opencode_bin", lambda: "/fake/opencode")
    monkeypatch.setattr(cad_agent.subprocess, "run", _fake_run)
    _install_mock_async_client(monkeypatch, _handler)

    with _make_client() as client:
        r = client.post("/api/cad-agent/models", json={"ai_provider": "t3_code"})
        assert r.status_code == 200, r.text
        body = r.json()
        _assert_locked_discovery_shape(body, "t3_code")
        assert body["live"] is True
        live_items = [m for m in body["models"] if m["source"] == "live"]
        live_ids = [m["id"] for m in live_items]
        # Active thread model comes first, then public claudeAgent, then public antigravity, then opencode
        assert live_ids == [
            "antigravity:gemini-4-carbon",
            "claudeAgent:claude-opus-5-6",
            "claudeAgent:claude-sonnet-5-6",
            "antigravity:gemini-4-neon",
            "opencode:opencode/big-pickle",
        ]
        opus_item = next(m for m in live_items if m["id"] == "claudeAgent:claude-opus-5-6")
        assert opus_item["group"] == "claudeAgent"
        assert opus_item["label"] == "Claude Opus 5.6"
        neon_item = next(m for m in live_items if m["id"] == "antigravity:gemini-4-neon")
        assert neon_item["group"] == "antigravity"
        assert neon_item["label"] == "Gemini 4 Neon"
        assert "antigravity:gemini-2.5-flash-tts" not in body["model_ids"]
        assert "antigravity:gemini-2.5-flash-nano-banana" not in body["model_ids"]
        assert "antigravity:gemini-4-neon:free" not in body["model_ids"]


def test_public_catalog_sends_zero_api_keys_or_auth_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved_secret = "fake-saved-provider-credential-99"
    draft_secret = "fake-draft-provider-credential-88"
    captured: List[httpx.Request] = []
    follow_flags: List[Any] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "anthropic/claude-opus-5.6",
                        "name": "Anthropic: Claude Opus 5.6",
                        "created": 1790000000,
                    }
                ]
            },
        )

    transport = httpx.MockTransport(_handler)

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        follow_flags.append(kwargs.get("follow_redirects"))
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(cad_agent.httpx, "AsyncClient", _factory)
    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: None)
    monkeypatch.setattr(cad_agent, "_find_opencode_bin", lambda: None)

    with _make_client() as client:
        r_cfg = client.post(
            "/api/cad-agent/config",
            json={"ai_provider": "anthropic", "api_key": saved_secret},
        )
        assert r_cfg.status_code == 200, r_cfg.text

        for prov in ("claude_code", "t3_code"):
            cad_agent._MODEL_CATALOG_CACHE.clear()
            cad_agent._PUBLIC_CATALOG_CACHE.clear()
            r = client.post(
                "/api/cad-agent/models",
                json={"ai_provider": prov, "api_key": draft_secret, "refresh": True},
            )
            assert r.status_code == 200, r.text

    assert len(captured) == 2
    assert follow_flags == [False, False]
    for req in captured:
        assert str(req.url) == cad_agent._PUBLIC_OPENROUTER_MODELS_URL
        assert req.headers.get("authorization") is None
        assert req.headers.get("x-api-key") is None
        assert req.headers.get("x-goog-api-key") is None
        serialized = json.dumps(dict(req.headers)) + str(req.url)
        assert saved_secret not in serialized
        assert draft_secret not in serialized


# ---------------------------------------------------------------------------
# 10. Structured handoff reasons, Claude CLI live streaming telemetry, & timings
# ---------------------------------------------------------------------------


def test_handoff_reason_and_detail_across_exec_consent_external_mcp_and_no_stl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_scan_fixture(cad_agent.SCANS_DIR, "scan_handoff_01")
    monkeypatch.setattr(cad_agent, "_find_claude_bin", lambda: "/fake/claude")
    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "/fake/t3")

    with _make_client() as client:
        # 1. Default (env unset) keeps local execution OFF -> exec_consent_required
        monkeypatch.delenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", raising=False)
        assert cad_agent.is_cad_code_exec_enabled() is False

        r_cc = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_handoff_01",
                "ai_provider": "claude_code",
                "model": "opus",
                "cad_adapter": "openscad",
            },
        )
        assert r_cc.status_code == 200, r_cc.text
        cc_job = _wait_for_job_terminal(client, r_cc.json()["job_id"])
        assert cc_job["status"] == "handoff_ready"
        assert cc_job["handoff_reason"] == "exec_consent_required"
        assert cc_job["waiting_for_agent"] is False
        assert "did NOT launch Claude Code CLI" in (cc_job.get("handoff_detail") or "")
        assert "off by default" in (cc_job.get("handoff_detail") or "").lower()

        # Verify ORBITSCAN_ALLOW_CAD_CODE_EXEC=0 hard-locks execution OFF even if config has consent
        cfg = cad_agent._load_raw_config()
        cfg["allow_local_agent_exec"] = True
        cad_agent._write_config_atomic_0600(cfg)
        monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
        assert cad_agent.is_cad_code_exec_enabled() is False
        r_lock = client.post(
            "/api/cad-agent/execution-consent",
            json={"enabled": True, "acknowledged_risk": True},
        )
        assert r_lock.status_code == 409

        # 2. External MCP agent -> external_mcp with waiting_for_agent=True
        r_ext = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_handoff_01",
                "ai_provider": "external_agent",
                "cad_adapter": "openscad",
            },
        )
        assert r_ext.status_code == 200, r_ext.text
        ext_job = _wait_for_job_terminal(client, r_ext.json()["job_id"])
        assert ext_job["status"] == "handoff_ready"
        assert ext_job["handoff_reason"] == "external_mcp"
        assert ext_job["waiting_for_agent"] is True
        assert "external MCP client" in (ext_job.get("handoff_detail") or "")

        # 3. T3 Code enabled, finishes thread without writing rebuilt_cad_mm.stl -> no_stl_output
        monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
        assert cad_agent.is_cad_code_exec_enabled() is True

        def _fake_t3_start(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["/fake/t3", "thread", "start"]:
                return _fake_completed(
                    cmd,
                    stdout=json.dumps({"threadId": "thr_nostl_1", "link": "t3://thr_nostl_1"}),
                )
            raise AssertionError(f"Unexpected subprocess call: {cmd}")

        async def _fake_poll(*args: Any, **kwargs: Any) -> str:
            return "Finished notes without writing STL."

        monkeypatch.setattr(cad_agent.subprocess, "run", _fake_t3_start)
        monkeypatch.setattr(cad_agent, "_poll_t3_thread_live", _fake_poll)

        r_t3 = client.post(
            "/api/cad-agent/run",
            json={
                "scan_id": "scan_handoff_01",
                "ai_provider": "t3_code",
                "model": "auto",
                "cad_adapter": "openscad",
            },
        )
        assert r_t3.status_code == 200, r_t3.text
        t3_job = _wait_for_job_terminal(client, r_t3.json()["job_id"])
        assert t3_job["status"] == "handoff_ready"
        assert t3_job["handoff_reason"] == "no_stl_output"
        assert t3_job["waiting_for_agent"] is True
        assert "without writing rebuilt_cad_mm.stl" in (t3_job.get("handoff_detail") or "")


def test_stream_cli_subprocess_claude_live_telemetry_and_persistence(tmp_path: Path) -> None:
    sdir = cad_agent.SCANS_DIR / "scan_stream_01"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "session.json").write_text(json.dumps({"id": "scan_stream_01"}), encoding="utf-8")
    job_dir = sdir / "cad_job" / "cad_stream_01"
    job_dir.mkdir(parents=True, exist_ok=True)

    # Emit realistic Claude stream-json events, create a file in work/, pause briefly so mid-stream state can be observed
    emitter_code = (
        "import json, pathlib, sys, time\n"
        f"work_dir = pathlib.Path({str(job_dir / 'work')!r})\n"
        "work_dir.mkdir(parents=True, exist_ok=True)\n"
        "events = [\n"
        "  {'type': 'system', 'subtype': 'init', 'model': 'claude-opus-5-6', 'env': {'SECRET': 'never-log-me'}},\n"
        "  {'type': 'assistant', 'message': {'content': [\n"
        "      {'type': 'tool_use', 'name': 'mcp__orbitscan-mesh__inspect_scan_mesh'},\n"
        "      {'type': 'text', 'text': 'Inspecting scan geometry'},\n"
        "  ]}},\n"
        "]\n"
        "for ev in events:\n"
        "  print(json.dumps(ev), flush=True)\n"
        "(work_dir / 'draft.py').write_text('x = 1\\n', encoding='utf-8')\n"
        "time.sleep(0.25)\n"
        "print(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'content': 'ok'}]}}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'num_turns': 2, 'result': 'Completed CAD draft'}), flush=True)\n"
    )
    job: Dict[str, Any] = {
        "id": "cad_stream_01",
        "scan_id": "scan_stream_01",
        "status": "running",
        "stage": "generating_cad",
        "progress": 0.35,
        "started_epoch": time.time(),
        "last_activity_at": cad_agent._now_iso(),
        "last_activity_epoch": time.time(),
        "elapsed_seconds": 0,
        "workspace_file_count": 0,
        "log": [],
    }
    observed_alive: List[bool] = []
    observed_step: List[int] = []
    observed_tool: List[Optional[str]] = []

    async def _run_and_observe() -> List[str]:
        stream_task = asyncio.create_task(
            cad_agent._stream_cli_subprocess(
                cmd=[sys.executable, "-c", emitter_code],
                run_env=cad_agent._t3_subprocess_env(),
                job=job,
                job_dir=job_dir,
                provider_label="Claude Code",
                is_claude_stream_json=True,
            )
        )
        deadline = time.monotonic() + 5.0
        while not stream_task.done() and time.monotonic() < deadline:
            if job.get("process_alive") and job.get("agent_step_count", 0) >= 1:
                observed_alive.append(bool(job["process_alive"]))
                observed_step.append(int(job["agent_step_count"]))
                observed_tool.append(job.get("latest_tool"))
                break
            await asyncio.sleep(0.02)
        return await stream_task

    out_lines = asyncio.run(_run_and_observe())
    assert observed_alive == [True]
    assert observed_step == [1]
    assert observed_tool == ["mcp__orbitscan-mesh__inspect_scan_mesh"]
    assert job["process_alive"] is False
    assert job["agent_step_count"] == 1
    assert job["latest_tool"] == "mcp__orbitscan-mesh__inspect_scan_mesh"
    assert job["workspace_file_count"] >= 1
    assert job["cli_result_subtype"] == "success"
    assert job["cli_num_turns"] == 2
    assert any("Completed CAD draft" in ln for ln in out_lines)
    assert any(
        "Tool finished (mcp__orbitscan-mesh__inspect_scan_mesh) — Claude Code analyzing result…" in ln
        for ln in job["log"]
    )
    assert any("CLI session initialized (claude-opus-5-6)" in ln for ln in job["log"])
    all_text = "\n".join(job["log"]) + str(job.get("latest_activity") or "")
    assert "never-log-me" not in all_text

    persisted = json.loads((job_dir / "job_state.json").read_text(encoding="utf-8"))
    assert persisted["process_alive"] is False
    assert persisted["agent_step_count"] == 1
    assert persisted["latest_tool"] == "mcp__orbitscan-mesh__inspect_scan_mesh"
    assert persisted["workspace_file_count"] >= 1


def test_last_activity_age_seconds_computed_for_active_jobs_and_safe_when_missing() -> None:
    now = time.time()
    cad_agent._JOBS["job_active_run"] = {
        "id": "job_active_run",
        "scan_id": "s1",
        "status": "running",
        "started_epoch": now - 20.0,
        "last_activity_epoch": now - 12.5,
        "created_at": "2026-12-22T10:00:00",
    }
    cad_agent._JOBS["job_active_wait"] = {
        "id": "job_active_wait",
        "scan_id": "s1",
        "status": "waiting_input",
        "started_epoch": now - 10.0,
        "last_activity_epoch": now - 4.0,
        "created_at": "2026-12-22T10:01:00",
    }
    cad_agent._JOBS["job_missing_epoch"] = {
        "id": "job_missing_epoch",
        "scan_id": "s1",
        "status": "running",
        "started_epoch": now - 5.0,
        "created_at": "2026-12-22T10:02:00",
    }
    cad_agent._JOBS["job_bad_epoch"] = {
        "id": "job_bad_epoch",
        "scan_id": "s1",
        "status": "running",
        "started_epoch": now - 5.0,
        "last_activity_epoch": "not-a-number",
        "created_at": "2026-12-22T10:03:00",
    }

    with _make_client() as client:
        r_run = client.get("/api/cad-agent/jobs/job_active_run")
        assert r_run.status_code == 200, r_run.text
        age_run = r_run.json()["last_activity_age_seconds"]
        assert isinstance(age_run, (int, float)) and 12.0 <= age_run <= 20.0

        r_wait = client.get("/api/cad-agent/jobs/job_active_wait")
        assert r_wait.status_code == 200, r_wait.text
        age_wait = r_wait.json()["last_activity_age_seconds"]
        assert isinstance(age_wait, (int, float)) and 3.5 <= age_wait <= 12.0

        r_miss = client.get("/api/cad-agent/jobs/job_missing_epoch")
        assert r_miss.status_code == 200, r_miss.text
        assert r_miss.json()["last_activity_age_seconds"] is None

        r_bad = client.get("/api/cad-agent/jobs/job_bad_epoch")
        assert r_bad.status_code == 200, r_bad.text
        assert r_bad.json()["last_activity_age_seconds"] is None

        r_list = client.get("/api/cad-agent/jobs")
        assert r_list.status_code == 200, r_list.text
        by_id = {j["id"]: j for j in r_list.json()["jobs"]}
        assert isinstance(by_id["job_active_run"]["last_activity_age_seconds"], (int, float))
        assert by_id["job_missing_epoch"]["last_activity_age_seconds"] is None
