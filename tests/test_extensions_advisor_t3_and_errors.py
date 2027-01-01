# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for T3 Code advisor project cwd, httpx exception formatting, and pipeline step timeouts."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import HTTPException

from backend import cad_agent, extensions, extensions_advisor, pipelines


def test_t3_code_advisor_uses_root_project_cwd_and_scans_advisor_tmp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_root = tmp_path / "repo"
    fake_scans = fake_root / "scans"
    fake_scans.mkdir(parents=True)

    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    monkeypatch.setattr(cad_agent, "ROOT_DIR", fake_root)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", fake_scans)
    monkeypatch.setattr(
        cad_agent,
        "_load_raw_config",
        lambda: {"ai_provider": "t3_code", "model": "anthropic:claude-opus"},
    )
    monkeypatch.setattr(cad_agent, "_find_t3_bin", lambda: "/usr/local/bin/t3")
    monkeypatch.setattr(cad_agent, "_t3_subprocess_env", lambda: {"PATH": "/usr/bin"})

    seen_cmd: List[str] = []
    seen_cwd: List[str] = []
    staged_exists: List[bool] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b'{"text": "{\\"walls\\": 4}"}', b""

    async def _fake_create_proc(cmd: List[str], cwd: str | None = None, **_kw: Any):
        seen_cmd.extend(cmd)
        seen_cwd.append(str(cwd))
        # Confirm staged file sits under scans/_advisor_tmp/ inside ROOT_DIR while subprocess runs
        adv_root = fake_scans / "_advisor_tmp"
        staged_exists.append(any(p.name == "SKILL.md" for p in adv_root.rglob("*")))
        return _FakeProc()

    monkeypatch.setattr(extensions_advisor, "create_async_proc", _fake_create_proc)

    grant = extensions_advisor.mint_advisor_token(ext_id="print-prep", agent_mode="inherit_studio")
    assert grant is not None
    consumed = extensions_advisor.consume_advisor_token(grant["token"])

    skill_b64 = base64.b64encode(b"# Skill").decode("ascii")
    res = asyncio.run(
        extensions_advisor.run_extension_advisor_prompt(
            consumed,
            {
                "prompt": "Pick orientation",
                "workspace_files": [{"name": "SKILL.md", "base64": skill_b64}],
            },
        )
    )
    assert res["used"] is True
    assert seen_cwd == [str(fake_root)]
    assert staged_exists == [True]
    sep_idx = seen_cmd.index("--")
    assert seen_cmd[sep_idx + 1] == str(fake_root)
    assert "scans/_advisor_tmp/" in seen_cmd[sep_idx + 2]
    assert "SKILL.md" in seen_cmd[sep_idx + 2]


def test_dispatch_extension_run_includes_exception_type_on_empty_read_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_resolve(_ext_id: str) -> Dict[str, Any]:
        return {"id": "print-prep", "url": "http://127.0.0.1:8565", "connected": True}

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *_args: Any) -> bool:
            return False

        async def post(self, _url: str, json: Dict[str, Any] | None = None) -> Any:
            del json
            raise httpx.ReadTimeout("")

    monkeypatch.setattr(extensions, "_resolve_live_extension", _fake_resolve)
    monkeypatch.setattr(extensions.httpx, "AsyncClient", _FakeClient)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(extensions.dispatch_extension_run("print-prep", {"fields": {}}))
    assert exc_info.value.status_code == 502
    assert "ReadTimeout" in str(exc_info.value.detail)
    assert not str(exc_info.value.detail).rstrip().endswith(":")


def test_pipeline_default_and_max_step_timeouts() -> None:
    assert pipelines.DEFAULT_STEP_TIMEOUT_S >= 180.0
    assert pipelines.MAX_STEP_TIMEOUT_S >= 600.0
    # An extension may work for most of its step before it asks the advisor.
    assert extensions_advisor.ADVISOR_TOKEN_TTL_S >= pipelines.DEFAULT_STEP_TIMEOUT_S


def test_extract_harness_stdout_text_handles_t3_json_envelopes() -> None:
    # Shape printed by `t3 thread start --wait --json` (v0.1.18)
    done = {"threadId": "t1", "runId": "r1", "status": "completed", "reply": '{"walls": 5}', "error": None}
    assert extensions_advisor._extract_harness_stdout_text(json.dumps(done)) == '{"walls": 5}'
    # No reply must read as empty, never as the envelope itself
    assert extensions_advisor._extract_harness_stdout_text(json.dumps({**done, "reply": None})) == ""
    # `output` dict (`--output-schema`)
    out_dict = extensions_advisor._extract_harness_stdout_text('{"output": {"walls": 4, "brim_mm": 6}}')
    assert '"walls": 4' in out_dict and '"brim_mm": 6' in out_dict
