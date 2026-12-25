# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for SolidCraft v0.59.0 headless adapter, path containment, schema inspection, and draft dry-run."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend import cad_adapters, process_launcher
from backend.process_launcher import SandboxConfig


# ---------------------------------------------------------------------------
# 1. _check_sc_obj recursive path validation & symlink containment
# ---------------------------------------------------------------------------


def test_check_sc_obj_accepts_valid_relative_paths_and_non_file_commands(tmp_path: Path) -> None:
    work_dir = tmp_path / "job"
    (work_dir / "work").mkdir(parents=True)
    scan_file = work_dir / "work" / "scan_canonical.stl"
    scan_file.write_bytes(b"solid scan\nendsolid scan\n")

    recipe = {
        "commands": [
            {
                "command": "file.insert_mesh",
                "params": {"path": "work/scan_canonical.stl", "units": "mm", "name": "RefScan"},
            },
            {
                "command": "mesh.section_stack",
                "params": {"body": "RefScan", "plane": "YZ", "spacing": "15 mm"},
            },
            {
                "command": "sketch.text",
                "params": {"text": "REV A", "at": [0, 0], "path": "curve_1"},
            },
            {
                "command": "file.export",
                "params": {"out": "work/export_preview.stl"},
            },
        ]
    }
    # Should not raise
    cad_adapters._check_sc_obj(recipe, work_dir)


@pytest.mark.parametrize(
    "path_key",
    ["path", "file", "filename", "in", "out", "input", "output"],
)
@pytest.mark.parametrize(
    "bad_value",
    [
        "../secret.stl",
        "work/../../etc/passwd",
        "/etc/passwd",
        "~/secret.stl",
        "~root/secret.stl",
        "C:scan.stl",
        "D:/scan.stl",
        r"work\scan.stl",
        r"..\secret.stl",
        "work/scan\x00.stl",
        "work/scan\n.stl",
        "work/scan\x1f.stl",
        "work/scan\x7f.stl",
        "",
        "   ",
    ],
)
def test_check_sc_obj_rejects_nested_params_unsafe_paths(
    tmp_path: Path,
    path_key: str,
    bad_value: str,
) -> None:
    work_dir = tmp_path / "job"
    work_dir.mkdir()

    # Nested inside step["params"]
    recipe_params = {
        "commands": [
            {
                "command": "file.insert_mesh",
                "params": {path_key: bad_value, "name": "RefScan"},
            }
        ]
    }
    with pytest.raises(ValueError):
        cad_adapters._check_sc_obj(recipe_params, work_dir)

    # Deeply nested dict/list inside step["params"]
    recipe_deep = {
        "commands": [
            {
                "command": "file.import",
                "params": {"items": [{"nested": {path_key: bad_value}}]},
            }
        ]
    }
    with pytest.raises(ValueError):
        cad_adapters._check_sc_obj(recipe_deep, work_dir)


def test_check_sc_obj_rejects_symlink_target_and_symlink_parent_escapes(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.stl"
    outside_file.write_text("secret", encoding="utf-8")

    work_dir = tmp_path / "job"
    (work_dir / "work").mkdir(parents=True)

    # 1. Symlink file pointing outside work_dir
    escape_file_link = work_dir / "work" / "escape_target.stl"
    escape_file_link.symlink_to(outside_file)
    recipe_file_escape = {
        "commands": [
            {
                "command": "file.insert_mesh",
                "params": {"path": "work/escape_target.stl", "name": "RefScan"},
            }
        ]
    }
    with pytest.raises(ValueError, match="escapes work_dir"):
        cad_adapters._check_sc_obj(recipe_file_escape, work_dir)

    # 2. Symlink parent directory pointing outside work_dir (even for a non-existent leaf file)
    escape_parent_link = work_dir / "linked_parent"
    escape_parent_link.symlink_to(outside_dir)
    recipe_parent_escape = {
        "commands": [
            {
                "command": "file.export",
                "params": {"input": "linked_parent/nonexistent_write.stl"},
            }
        ]
    }
    with pytest.raises(ValueError, match="escapes work_dir"):
        cad_adapters._check_sc_obj(recipe_parent_escape, work_dir)


# ---------------------------------------------------------------------------
# 2. execute_cad_script SolidCraft v0.59.0 headless CLI args
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sc_bin", "expect_cli_flag"),
    [
        ("/Applications/SolidCraft.app/Contents/MacOS/SolidCraft", True),
        ("/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli", False),
    ],
)
def test_execute_cad_script_solidcraft_v59_cli_args_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sc_bin: str,
    expect_cli_flag: bool,
) -> None:
    work_dir = tmp_path / "sc_job"
    (work_dir / "work").mkdir(parents=True)
    (work_dir / "work" / "scan_canonical.stl").write_bytes(b"solid s\nendsolid s\n")

    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-must-not-leak")
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "tok-secret-must-not-leak")
    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: sc_bin)

    captured: Dict[str, Any] = {}

    def _fake_run_cmd(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = list(cmd)
        captured["env"] = dict(kwargs.get("env") or {})
        captured["cwd"] = kwargs.get("cwd")
        for fname in ("rebuilt_cad_mm.stl", "rebuilt_cad_mm.3mf", "rebuilt_cad_mm.step", "rebuilt_cad_mm.sc"):
            (work_dir / fname).write_bytes(b"dummy-payload")
        return subprocess.CompletedProcess(args=list(cmd), returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(process_launcher, "run_cmd", _fake_run_cmd)

    recipe = json.dumps(
        {
            "commands": [
                {
                    "command": "file.insert_mesh",
                    "params": {"path": "work/scan_canonical.stl", "units": "mm", "name": "RefScan"},
                },
                {"command": "solid.box", "params": {"length": 20, "width": 15, "height": 10}},
                {"command": "solid.remove", "params": {"bodies": ["RefScan"]}},
            ]
        }
    )

    res = cad_adapters.execute_cad_script("solidcraft", recipe, work_dir)
    assert res["ok"] is True
    assert Path(res["output_stl"]).name == "rebuilt_cad_mm.stl"
    assert Path(res["output_3mf"]).name == "rebuilt_cad_mm.3mf"
    assert Path(res["output_step"]).name == "rebuilt_cad_mm.step"
    assert Path(res["output_sc"]).name == "rebuilt_cad_mm.sc"

    cmd = captured["cmd"]
    assert cmd[0] == sc_bin
    if expect_cli_flag:
        assert cmd[1:3] == ["--cli", "run"]
    else:
        assert "--cli" not in cmd
        assert cmd[1] == "run"

    assert "--script-relative" in cmd
    assert "--chord" not in cmd
    p_idx = cmd.index("--param-check")
    assert cmd[p_idx + 1] == "warn"
    q_idx = cmd.index("--quality")
    assert cmd[q_idx + 1] == "fine"

    out_targets = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--out"]
    assert [Path(p).name for p in out_targets] == [
        "rebuilt_cad_mm.stl",
        "rebuilt_cad_mm.3mf",
        "rebuilt_cad_mm.step",
    ]
    save_idx = cmd.index("--save")
    assert Path(cmd[save_idx + 1]).name == "rebuilt_cad_mm.sc"

    # Stripped environment must never leak secrets
    assert "OPENAI_API_KEY" not in captured["env"]
    assert "ORBITSCAN_API_TOKEN" not in captured["env"]


def test_execute_cad_script_solidcraft_blocks_traversal_before_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_dir = tmp_path / "sc_blocked"
    work_dir.mkdir()
    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: "/usr/local/bin/solidcraft-cli")

    called = False

    def _never_run(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("Subprocess must not run for unsafe SolidCraft recipe")

    monkeypatch.setattr(process_launcher, "run_cmd", _never_run)

    evil_recipe = json.dumps(
        {"commands": [{"command": "file.insert_mesh", "params": {"path": "../outside.stl"}}]}
    )
    with pytest.raises(ValueError, match="Unsafe SolidCraft file path"):
        cad_adapters.execute_cad_script("solidcraft", evil_recipe, work_dir)
    assert called is False


def test_execute_cad_script_solidcraft_rejects_symlinked_model_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside = tmp_path / "outside_target.json"
    outside.write_text("do-not-overwrite", encoding="utf-8")
    work_dir = tmp_path / "sc_sym_src"
    work_dir.mkdir()
    (work_dir / "model_solidcraft.json").symlink_to(outside)

    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: "/usr/local/bin/solidcraft-cli")
    recipe = json.dumps({"commands": [{"command": "solid.box", "params": {"length": 10, "width": 10, "height": 10}}]})
    with pytest.raises(ValueError, match="symlinked model_solidcraft.json"):
        cad_adapters.execute_cad_script("solidcraft", recipe, work_dir)
    assert outside.read_text(encoding="utf-8") == "do-not-overwrite"


# ---------------------------------------------------------------------------
# 3. describe_solidcraft_command regex allowlist & CLI dispatch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "--help",
        "-v",
        ".hidden",
        "Solid.Box",
        "solid.box --help",
        "solid.box;id",
        "solid.box\n",
        "../solid.box",
        "solid/box",
        "a" * 65,
    ],
)
def test_describe_solidcraft_command_rejects_invalid_command_id(bad_id: str) -> None:
    with pytest.raises(ValueError, match="Invalid SolidCraft command_id"):
        cad_adapters.describe_solidcraft_command(bad_id)


def test_describe_solidcraft_command_graceful_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: None)
    res = cad_adapters.describe_solidcraft_command("mesh.section_stack")
    assert res["available"] is False
    assert "reason" in res


@pytest.mark.parametrize(
    ("sc_bin", "expected_cmd"),
    [
        (
            "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli",
            ["/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli", "commands", "--id", "surface.loft"],
        ),
        (
            "/Applications/SolidCraft.app/Contents/MacOS/SolidCraft",
            ["/Applications/SolidCraft.app/Contents/MacOS/SolidCraft", "--cli", "commands", "--id", "surface.loft"],
        ),
    ],
)
def test_describe_solidcraft_command_invokes_cli_with_stripped_env(
    monkeypatch: pytest.MonkeyPatch,
    sc_bin: str,
    expected_cmd: List[str],
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-key")
    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: sc_bin)
    captured: Dict[str, Any] = {}

    def _fake_run_cmd(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = list(cmd)
        captured["env"] = dict(kwargs.get("env") or {})
        captured["timeout"] = kwargs.get("timeout")
        payload = {"id": "surface.loft", "input": {"required": ["sections"], "properties": {"sections": {}}}}
        return subprocess.CompletedProcess(args=list(cmd), returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(process_launcher, "run_cmd", _fake_run_cmd)

    res = cad_adapters.describe_solidcraft_command("surface.loft", timeout_s=8)
    assert captured["cmd"] == expected_cmd
    assert captured["timeout"] == 8
    assert "ANTHROPIC_API_KEY" not in captured["env"]
    assert res["available"] is True
    assert res["ok"] is True
    assert res["id"] == "surface.loft"
    assert res["input"]["required"] == ["sections"]


# ---------------------------------------------------------------------------
# 4. eval_solidcraft_draft dry-run execution & temp-file cleanup
# ---------------------------------------------------------------------------


def test_eval_solidcraft_draft_runs_results_without_export_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_dir = tmp_path / "draft_work"
    (work_dir / "work").mkdir(parents=True)
    (work_dir / "work" / "scan_canonical.stl").write_bytes(b"solid x\nendsolid x\n")

    monkeypatch.setenv("ORBITSCAN_CAD_SANDBOX", "1")
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "must-strip")
    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: "/usr/local/bin/solidcraft-cli")

    captured: Dict[str, Any] = {}

    def _fake_run_cmd(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = list(cmd)
        captured["env"] = dict(kwargs.get("env") or {})
        captured["sandbox_opts"] = kwargs.get("sandbox_opts")
        tmp_json = Path(cmd[2])
        captured["tmp_existed_during_run"] = tmp_json.is_file()
        captured["tmp_path"] = tmp_json
        stdout = json.dumps(
            [
                {"name": "InsertMesh1", "bodies": ["RefScan"], "created_bodies": ["RefScan"], "warning": None},
                {"name": "Thicken1", "bodies": ["RefScan", "PartBody"], "created_bodies": ["PartBody"], "warning": None},
                {"name": "Remove1", "bodies": ["PartBody"], "removed_bodies": ["RefScan"], "warning": None},
            ]
        )
        return subprocess.CompletedProcess(args=list(cmd), returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(process_launcher, "run_cmd", _fake_run_cmd)

    recipe = json.dumps(
        {
            "commands": [
                {"command": "file.insert_mesh", "params": {"path": "work/scan_canonical.stl", "name": "RefScan"}},
                {"command": "solid.remove", "params": {"bodies": ["RefScan"]}},
            ]
        }
    )
    res = cad_adapters.eval_solidcraft_draft(recipe, work_dir, timeout_s=12)

    assert res["ok"] is True
    assert res["available"] is True
    assert res["bodies"] == ["PartBody"]
    assert len(res["results"]) == 3
    assert res["error"] is None

    cmd = captured["cmd"]
    assert cmd[0] == "/usr/local/bin/solidcraft-cli"
    assert cmd[1] == "run"
    assert "--script-relative" in cmd
    assert "--results" in cmd
    assert cmd[cmd.index("--param-check") + 1] == "warn"
    assert "--out" not in cmd
    assert "--save" not in cmd
    assert "--chord" not in cmd
    assert "--quality" not in cmd
    assert "ORBITSCAN_API_TOKEN" not in captured["env"]
    assert isinstance(captured["sandbox_opts"], SandboxConfig)
    assert captured["sandbox_opts"].allow_network is False

    # Temp JSON existed inside work_dir during execution and was deleted in finally:
    assert captured["tmp_existed_during_run"] is True
    assert captured["tmp_path"].parent == work_dir.resolve()
    assert not captured["tmp_path"].exists()
    assert list(work_dir.glob("_draft_solidcraft_*.json")) == []


def test_eval_solidcraft_draft_cleans_up_temp_file_on_error_and_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_dir = tmp_path / "draft_err"
    work_dir.mkdir()
    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: "/Applications/SolidCraft.app/Contents/MacOS/SolidCraft")

    recipe = json.dumps({"commands": [{"command": "solid.does_not_exist", "params": {}}]})

    # 1. Step failure JSON returned by SolidCraft
    def _fake_step_err(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        err_payload = {
            "error": {"step": 1, "command": "solid.does_not_exist", "error": "unknown command"},
            "results": [],
        }
        return subprocess.CompletedProcess(args=list(cmd), returncode=1, stdout=json.dumps(err_payload), stderr="error: step 1")

    monkeypatch.setattr(process_launcher, "run_cmd", _fake_step_err)
    res = cad_adapters.eval_solidcraft_draft(recipe, work_dir)
    assert res["ok"] is False
    assert res["error"]["command"] == "solid.does_not_exist"
    assert list(work_dir.glob("_draft_solidcraft_*.json")) == []

    # 2. Unexpected exception raised during subprocess execution
    def _fake_boom(cmd: List[str], **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(process_launcher, "run_cmd", _fake_boom)
    with pytest.raises(RuntimeError, match="boom"):
        cad_adapters.eval_solidcraft_draft(recipe, work_dir)
    assert list(work_dir.glob("_draft_solidcraft_*.json")) == []

    # 3. TimeoutExpired still cleans up temp file
    def _fake_timeout(cmd: List[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    monkeypatch.setattr(process_launcher, "run_cmd", _fake_timeout)
    res_to = cad_adapters.eval_solidcraft_draft(recipe, work_dir, timeout_s=5)
    assert res_to["ok"] is False
    assert "timed out" in str(res_to["error"])
    assert list(work_dir.glob("_draft_solidcraft_*.json")) == []


def test_eval_solidcraft_draft_rejects_unsafe_path_before_creating_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_dir = tmp_path / "draft_reject"
    work_dir.mkdir()
    monkeypatch.setattr(cad_adapters, "_find_solidcraft_bin", lambda: "/usr/local/bin/solidcraft-cli")

    evil = json.dumps({"commands": [{"command": "file.insert_mesh", "params": {"input": "../../etc/passwd"}}]})
    with pytest.raises(ValueError, match="Unsafe SolidCraft file path"):
        cad_adapters.eval_solidcraft_draft(evil, work_dir)
    assert list(work_dir.glob("_draft_solidcraft_*.json")) == []
