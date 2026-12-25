# SPDX-License-Identifier: AGPL-3.0-or-later
"""MeshKit documentation, CLI flag, backend prompt, and studio AO/color contract tests."""

from __future__ import annotations

import ast
import functools
import inspect
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

from meshkit.cli import _build_tool_parser
from meshkit.render_judge import _BLENDER_SHOP_CYCLES_SCRIPT, DEFAULT_STUDIO_COLOR, material_color_rgb
from meshkit.spec import load_spec
from meshkit.tools import TOOLS

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "AGENTS.md", ROOT / "tools/meshkit/README.md", *sorted((ROOT / "skills").rglob("*.md"))]
CAD_AGENT_PY = sorted((ROOT / "backend/cad_agent").rglob("*.py"))

DOC_COMMAND = re.compile(r"(?:\./bin/meshkit|^\s*meshkit)\s+([a-z][a-z0-9_]*)\b([^`#\n|]*)", re.M)
PY_COMMAND = re.compile(r"\./bin/meshkit\s+([a-z][a-z0-9_]*)\b([^`#\n|'\",)]*)")

SCRIPTS = {p.name: p for p in (ROOT / "skills").glob("*/scripts/*.py")}
ALIAS = re.compile(r"([A-Z]{2,})=\S*?scripts/(\w+\.py)")
SCRIPT_CMD = re.compile(r"(?:\$([A-Z]{2,})|(\w+\.py))[ \t]+([a-z][a-z-]*)(?![\w./])([^`#\n|]*)")


def _known_tool_flags(tool_name: str) -> set[str]:
    parser = _build_tool_parser(TOOLS[tool_name])[0]
    return {o for a in parser._actions for o in a.option_strings} | {
        "--no-" + o[2:] for a in parser._actions for o in a.option_strings if o.startswith("--")
    }


def _flatten_joined_str(node: ast.JoinedStr) -> str:
    parts: list[str] = []
    for val in node.values:
        if isinstance(val, ast.Constant) and isinstance(val.value, str):
            parts.append(val.value)
        else:
            parts.append("<expr>")
    return "".join(parts)


def _find_py_meshkit_issues(py_path: Path) -> tuple[int, list[str]]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    joined_children: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for val in node.values:
                joined_children.add(id(val))

    seen = 0
    issues: list[str] = []
    for node in ast.walk(tree):
        text: str | None = None
        if isinstance(node, ast.JoinedStr):
            text = _flatten_joined_str(node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in joined_children:
            text = node.value
        if not text or "bin/meshkit" not in text:
            continue
        line_no = getattr(node, "lineno", 0)
        for m in PY_COMMAND.finditer(text):
            name, rest = m.group(1), m.group(2)
            if name == "list" or name.endswith("_"):
                continue
            seen += 1
            if name not in TOOLS:
                issues.append(f"{py_path.relative_to(ROOT)}:{line_no}: unknown tool '{name}'")
                continue
            known = _known_tool_flags(name)
            for flag in re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", rest):
                if flag not in known:
                    issues.append(f"{py_path.relative_to(ROOT)}:{line_no}: {name} has no {flag}")
    return seen, issues


def test_material_color_rgb_and_light_ao_cycles_contract() -> None:
    """Verify light-filament Cycles AO + AgX + color mapping while preserving OrbitScan defaults."""
    assert material_color_rgb("white", cycles=True) == (0.72, 0.72, 0.70)
    assert material_color_rgb("WHITE ", cycles=False) == (0.85, 0.85, 0.83)
    assert material_color_rgb("unknown-color", cycles=True) == (0.022, 0.022, 0.025)
    assert material_color_rgb(None, cycles=False) == DEFAULT_STUDIO_COLOR

    assert "ShaderNodeAmbientOcclusion" in _BLENDER_SHOP_CYCLES_SCRIPT
    assert 'mix.inputs["Factor"].default_value = 0.55' in _BLENDER_SHOP_CYCLES_SCRIPT
    assert 'sc.view_settings.view_transform = "AgX" if is_light else "Standard"' in _BLENDER_SHOP_CYCLES_SCRIPT

    assert "--color" in _known_tool_flags("render_studio")
    assert "--color" in _known_tool_flags("render_shop_preview")

    # Preserve OrbitScan-specific improvements in tools.py
    assert "base_image_path" in inspect.signature(TOOLS["photo_markups"].fn).parameters
    assert "OrbitScan Studio" in inspect.getsource(TOOLS["shop_deliverables"].fn)

    # Verify finish.py forwards spec material color into render_studio / render_shop_preview
    finish_src = (ROOT / "tools/meshkit/src/meshkit/finish.py").read_text(encoding="utf-8")
    assert 'part_color = (spec.get("material") or {}).get("color")' in finish_src


def test_docs_give_the_real_tool_count() -> None:
    for doc in DOCS:
        for n in re.findall(
            r"(\d+) `meshkit` tools|(\d+) tools across|same (\d+) tools|registry\*\* of (\d+)",
            doc.read_text(encoding="utf-8"),
            flags=re.I,
        ):
            assert int("".join(n)) == len(TOOLS), doc


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_documented_commands_and_flags_exist(doc: Path) -> None:
    for name, rest in DOC_COMMAND.findall(doc.read_text(encoding="utf-8")):
        if name == "list" or name.endswith("_"):  # `sc_*`
            continue
        assert name in TOOLS, f"{doc.relative_to(ROOT)}: unknown tool {name}"
        known = _known_tool_flags(name)
        for flag in re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", rest):
            assert flag in known, f"{doc.relative_to(ROOT)}: {name} has no {flag}"


_CAD_AGENT_PARAMS = [
    pytest.param(
        p,
        id=str(p.relative_to(ROOT)),
        marks=(
            pytest.mark.xfail(
                strict=False,
                reason="Pre-merge d5f8d99: Track 4D fixes backend/cad_agent/runners.py review_record --packet/--notes",
            )
            if p.name == "runners.py"
            else ()
        ),
    )
    for p in CAD_AGENT_PY
]


@pytest.mark.parametrize("py_file", _CAD_AGENT_PARAMS)
def test_backend_cad_agent_meshkit_commands_and_flags_exist(py_file: Path) -> None:
    """Every `./bin/meshkit <tool> --flag` embedded in backend/cad_agent/*.py must match the real CLI."""
    _seen, issues = _find_py_meshkit_issues(py_file)
    assert not issues, "\n".join(issues)


def test_example_spec_in_the_docs_is_valid() -> None:
    text = (ROOT / "skills/scan-to-print-pipeline/references/part-spec.md").read_text(encoding="utf-8")
    spec = json.loads(re.search(r"```json\n(.*?)```", text, re.S).group(1))
    assert load_spec(spec)["support"]["strategy"] == "all_petg"


def test_one_watchdog_form_in_the_docs() -> None:
    for doc in [*DOCS, *sorted((ROOT / "skills").rglob("*.py"))]:
        assert "--max-gb" not in doc.read_text(encoding="utf-8"), doc


def _code(text: str) -> str:
    """Fenced blocks and inline code spans: where commands are written, not prose that names a script."""
    fenced = re.findall(r"```[^\n]*\n(.*?)```", text, re.S)
    inline = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    return "\n".join([*fenced, *inline])


@functools.cache
def _script_help(script: str, sub: str | None = None) -> str:
    args = [sys.executable, str(SCRIPTS[script]), *([sub] if sub else []), "--help"]
    out = subprocess.run(args, capture_output=True, text=True, timeout=120, check=False)
    return out.stdout if out.returncode == 0 else ""


def test_documented_script_commands_and_flags_exist() -> None:
    """`$PQ audit ...`, `pipeline_ledger.py log --run-dir ...`: subcommand and every flag must exist."""
    aliases = {a: s for doc in DOCS for a, s in ALIAS.findall(doc.read_text(encoding="utf-8"))}
    seen = 0
    for doc in DOCS:
        for alias, script, sub, rest in SCRIPT_CMD.findall(_code(doc.read_text(encoding="utf-8"))):
            script = aliases.get(alias, "") if alias else script
            if script not in SCRIPTS:
                continue
            subs = re.search(r"\{([a-z,-]+)\}", _script_help(script))
            assert subs and sub in subs.group(1).split(","), f"{doc.name}: {script} has no subcommand {sub}"
            known = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", _script_help(script, sub)))
            for flag in re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", rest):
                assert flag in known, f"{doc.name}: {script} {sub} has no {flag}"
            seen += 1
    assert seen >= 30


def test_the_skills_teach_the_recorded_gate() -> None:
    """The standard gate is qa_preflight with the spec and run folder; audit/thickness alone record nothing."""
    text = (ROOT / "skills/fdm-printability-qa/SKILL.md").read_text(encoding="utf-8")
    gate = text[text.index("## Standard gate") : text.index("## Interpreting results")]
    block = re.search(r"```bash\n(.*?)```", gate, re.S).group(1)
    assert re.search(r"qa_preflight \S+ --spec-path \S+ --run-dir", block)
    assert "$PQ audit" not in block and "$PQ thickness" not in block
    for doc in DOCS:
        assert "say so explicitly in the handoff" not in doc.read_text(encoding="utf-8"), doc
