# SPDX-License-Identifier: AGPL-3.0-or-later
"""CAD-Agnostic MCP & CLI Adapter Registry for OrbitScan Studio.

Supports built-in and custom CAD engines:
  - solidcraft  (SolidCraft MCP — default first-class MCP CAD server)
  - fusion360   (Autodesk Fusion 360 MCP / add-in bridge)
  - freecad     (FreeCAD headless `freecadcmd` Python script or FreeCAD MCP)
  - openscad    (OpenSCAD CLI `.scad` -> `.stl` safe `shell=False` execution)
  - build123d   (Build123d / CadQuery Python parametric STEP/STL runner)
  - custom_mcp  (Local-env configured MCP CAD server via stdio or HTTP URL)
  - custom_cli  (Local-env configured CLI CAD tool via executable + argv template)

Security controls:
  - Executables, stdio commands, and local binary paths are NEVER accepted over HTTP;
    they are read strictly from local environment variables or local disk config.
  - LLM-generated Python CAD execution (`build123d`, `freecad`, `custom_cli`) is OFF
    by default and requires explicit `ORBITSCAN_ALLOW_CAD_CODE_EXEC=1`.
  - Every subprocess runs with `shell=False`, a stripped environment (zero API keys
    or OrbitScan tokens), per-job `cwd`, timeout, and POSIX CPU rlimits.
  - OpenSCAD scripts are scanned to reject `import`/`include`/`use` targeting
    absolute paths or `..` directory traversal before execution.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.security import ensure_within_dir, validate_outbound_url

ROOT_DIR = Path(__file__).resolve().parent.parent

TupleStr = tuple[str, ...]

# Strict allowlist of CAD adapter setting keys accepted over HTTP (all executables/commands are local-only)
ALLOWED_HTTP_CAD_SETTINGS_KEYS = frozenset({"mcp_url"})

# Keys preserved locally on disk (never writable over HTTP or echoed back over HTTP)
FORBIDDEN_HTTP_EXEC_KEYS = frozenset({
    "mcp_command",
    "mcp_args",
    "cli_executable",
    "cli_args_template",
    "openscad_path",
    "freecad_path",
    "freecadcmd",
    "openscad",
    "command",
    "args",
    "executable",
    "binary",
    "bin_path",
})

_OPENSCAD_ANGLE_RE = re.compile(r"(?i)\b(?:include|use)\s*<\s*([^>]+?)\s*>")
_OPENSCAD_CALL_RE = re.compile(r"(?is)\b(?:import|surface)\s*\(([^)]*)\)")
_OPENSCAD_QUOTED_RE = re.compile(r"""["']([^"']+)["']""")


@dataclass(frozen=True)
class CadAdapterSpec:
    id: str
    name: str
    kind: str  # "mcp" | "cli" | "hybrid"
    description: str
    code_language: str  # "mcp" | "openscad" | "python_freecad" | "python_build123d" | "cli"
    default_mcp_command: Optional[str] = None
    default_mcp_args: TupleStr = ()
    default_mcp_url: Optional[str] = None
    requires_code_exec_opt_in: bool = False


ADAPTER_SPECS: Dict[str, CadAdapterSpec] = {
    "solidcraft": CadAdapterSpec(
        id="solidcraft",
        name="SolidCraft (MCP)",
        kind="mcp",
        description="First-class open-source parametric CAD MCP server (editable sketch/extrude/fillet/hole/boolean tree + STEP/STL export).",
        code_language="mcp",
        default_mcp_command="npx",
        default_mcp_args=("-y", "solidcraft-mcp"),
        default_mcp_url="",
    ),
    "fusion360": CadAdapterSpec(
        id="fusion360",
        name="Autodesk Fusion 360",
        kind="mcp",
        description="Connect to Autodesk Fusion 360 via a local Fusion MCP bridge or Fusion API HTTP add-in endpoint.",
        code_language="mcp",
        default_mcp_command="",
        default_mcp_args=(),
        default_mcp_url="http://127.0.0.1:8765/mcp",
    ),
    "freecad": CadAdapterSpec(
        id="freecad",
        name="FreeCAD (Headless CLI / MCP)",
        kind="hybrid",
        description="Run parametric FreeCAD Python scripts via headless `freecadcmd` (requires ORBITSCAN_ALLOW_CAD_CODE_EXEC=1) or attach a FreeCAD MCP server.",
        code_language="python_freecad",
        default_mcp_command="freecad-mcp",
        default_mcp_args=(),
        default_mcp_url="",
        requires_code_exec_opt_in=True,
    ),
    "openscad": CadAdapterSpec(
        id="openscad",
        name="OpenSCAD (CLI)",
        kind="cli",
        description="Generate parametric `.scad` scripts and compile directly to watertight `.stl` via local `openscad` CLI (`shell=False`, sanitized includes).",
        code_language="openscad",
    ),
    "build123d": CadAdapterSpec(
        id="build123d",
        name="Build123d / CadQuery (Python)",
        kind="cli",
        description="Write Python B-Rep scripts using `build123d` or `cadquery` to export `.step` and `.stl` (requires ORBITSCAN_ALLOW_CAD_CODE_EXEC=1).",
        code_language="python_build123d",
        requires_code_exec_opt_in=True,
    ),
    "custom_mcp": CadAdapterSpec(
        id="custom_mcp",
        name="Custom MCP CAD Server",
        kind="mcp",
        description="Connect any third-party MCP CAD server. Configure stdio commands locally via ORBITSCAN_CUSTOM_MCP_CMD / ORBITSCAN_CUSTOM_MCP_ARGS or local config file.",
        code_language="mcp",
    ),
    "custom_cli": CadAdapterSpec(
        id="custom_cli",
        name="Custom CLI CAD Tool",
        kind="cli",
        description="Invoke a local CLI CAD executable configured via ORBITSCAN_CUSTOM_CLI_CMD / ORBITSCAN_CUSTOM_CLI_ARGS (requires ORBITSCAN_ALLOW_CAD_CODE_EXEC=1).",
        code_language="cli",
        requires_code_exec_opt_in=True,
    ),
}


def is_cad_code_exec_enabled() -> bool:
    return os.environ.get("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "").strip() == "1"


def _find_openscad() -> Optional[str]:
    found = shutil.which("openscad")
    if found:
        return found
    mac_bin = Path("/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD")
    if mac_bin.is_file():
        return str(mac_bin)
    return None


def _find_freecad() -> Optional[str]:
    for name in ("freecadcmd", "FreeCADCmd", "freecad"):
        found = shutil.which(name)
        if found:
            return found
    for mac_bin in (
        Path("/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd"),
        Path("/Applications/FreeCAD.app/Contents/MacOS/FreeCADCmd"),
    ):
        if mac_bin.is_file():
            return str(mac_bin)
    return None


def _find_build123d() -> Optional[str]:
    for mod in ("build123d", "cadquery"):
        if importlib.util.find_spec(mod) is not None:
            return f"python:{mod}"
    return None


def _find_bin(cmd: Optional[str]) -> Optional[str]:
    if not cmd:
        return None
    return shutil.which(cmd)


def _local_env_custom_mcp() -> TupleStr:
    cmd = os.environ.get("ORBITSCAN_CUSTOM_MCP_CMD", "").strip()
    args_raw = os.environ.get("ORBITSCAN_CUSTOM_MCP_ARGS", "").strip()
    if not cmd:
        return ()
    args = shlex.split(args_raw)[:24] if args_raw else []
    return (cmd, *args)


def _local_env_custom_cli() -> TupleStr:
    cmd = os.environ.get("ORBITSCAN_CUSTOM_CLI_CMD", "").strip()
    args_raw = os.environ.get("ORBITSCAN_CUSTOM_CLI_ARGS", "").strip()
    if not cmd:
        return ()
    args = shlex.split(args_raw)[:24] if args_raw else ["{input}", "{output}"]
    return (cmd, *args)


def detect_adapter_status(
    adapter_id: str,
    cad_settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return adapter metadata + live local availability detection (never leaking user paths)."""
    spec = ADAPTER_SPECS.get(adapter_id)
    if spec is None:
        raise ValueError(f"Unknown CAD adapter '{adapter_id}'")
    settings = cad_settings if isinstance(cad_settings, dict) else {}

    available = False
    detected_label: Optional[str] = None

    if adapter_id == "openscad":
        p = _find_openscad()
        available = p is not None
        detected_label = Path(p).name if p else None
    elif adapter_id == "freecad":
        custom_url = str(settings.get("mcp_url") or "").strip()
        p = _find_freecad()
        if custom_url:
            available = True
            detected_label = f"{Path(p).name} + MCP HTTP" if p else "MCP HTTP configured"
        else:
            available = p is not None
            detected_label = Path(p).name if p else None
    elif adapter_id == "build123d":
        mod = _find_build123d()
        available = mod is not None
        detected_label = mod
    elif adapter_id == "solidcraft":
        custom_url = str(settings.get("mcp_url") or "").strip()
        local_sc_bin = Path(os.environ.get("ORBITSCAN_SOLIDCRAFT_BIN", "/Applications/SolidCraft.app/Contents/MacOS/SolidCraft"))
        if custom_url:
            available = True
            detected_label = "MCP HTTP configured"
        elif local_sc_bin.is_file() and os.access(local_sc_bin, os.X_OK):
            available = True
            detected_label = "SolidCraft.app (local B-Rep + MCP)"
        elif spec.default_mcp_command and _find_bin(spec.default_mcp_command):
            available = True
            detected_label = f"MCP stdio ({spec.default_mcp_command})"
    elif adapter_id == "fusion360":
        url = str(settings.get("mcp_url") or spec.default_mcp_url or "").strip()
        available = bool(url)
        detected_label = "MCP bridge URL" if url else None
    elif adapter_id == "custom_mcp":
        url = str(settings.get("mcp_url") or "").strip()
        env_mcp = _local_env_custom_mcp()
        local_cmd = env_mcp[0] if env_mcp else str(settings.get("mcp_command") or "").strip()
        if url:
            available = True
            detected_label = "Custom MCP URL"
        elif local_cmd:
            available = _find_bin(local_cmd) is not None
            detected_label = Path(local_cmd).name if available else "local env command not on PATH"
    elif adapter_id == "custom_cli":
        env_cli = _local_env_custom_cli()
        local_exe = env_cli[0] if env_cli else str(settings.get("cli_executable") or "").strip()
        if local_exe:
            available = _find_bin(local_exe) is not None
            detected_label = Path(local_exe).name if available else "local env command not on PATH"

    default_mcp: Dict[str, Any] = {}
    if spec.default_mcp_command:
        default_mcp = {"command": spec.default_mcp_command, "args": list(spec.default_mcp_args)}
    elif spec.default_mcp_url:
        default_mcp = {"url": spec.default_mcp_url}

    return {
        "id": spec.id,
        "name": spec.name,
        "kind": spec.kind,
        "code_language": spec.code_language,
        "description": spec.description,
        "available": available,
        "detected_path": detected_label,
        "requires_code_exec_opt_in": spec.requires_code_exec_opt_in,
        "code_exec_enabled": (not spec.requires_code_exec_opt_in) or is_cad_code_exec_enabled(),
        "default_mcp": default_mcp,
    }


def list_cad_adapters(
    selected_adapter: str = "solidcraft",
    cad_settings: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    out = []
    for aid in ADAPTER_SPECS:
        st = cad_settings if aid == selected_adapter else None
        out.append(detect_adapter_status(aid, st))
    return out


def validate_cad_settings_http(adapter_id: str, settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate CAD adapter settings submitted over HTTP using a strict allowlist.

    Only `mcp_url` (for MCP/hybrid adapters) is accepted over HTTP; EVERY other key
    (including any executable, binary path, or stdio command/args) is rejected with ValueError (HTTP 400).
    """
    if adapter_id not in ADAPTER_SPECS:
        raise ValueError(f"Unknown CAD adapter '{adapter_id}'")
    if settings is None:
        return {}
    if not isinstance(settings, dict):
        raise ValueError("cad_settings must be a JSON object")

    disallowed = sorted(str(k) for k in settings if str(k).strip().lower() not in ALLOWED_HTTP_CAD_SETTINGS_KEYS)
    if disallowed:
        raise ValueError(
            f"Unsupported or local-only CAD settings key(s) over HTTP ({', '.join(disallowed)}). "
            "Only 'mcp_url' may be configured over HTTP; set custom CLI/MCP executables locally via "
            "ORBITSCAN_CUSTOM_MCP_CMD / ORBITSCAN_CUSTOM_CLI_CMD or edit scans/_cad_agent_config.json on the host."
        )

    clean: Dict[str, Any] = {}
    mcp_url = str(settings.get("mcp_url") or "").strip()
    if mcp_url:
        if ADAPTER_SPECS[adapter_id].kind not in ("mcp", "hybrid"):
            raise ValueError(f"Adapter '{adapter_id}' does not accept mcp_url")
        clean["mcp_url"] = validate_outbound_url(mcp_url, allow_loopback=True)

    return clean


def build_universal_mcp_config(
    cad_adapter: str = "solidcraft",
    cad_settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Generate a ready-to-drop universal `mcp.json` combining `orbitscan-mesh` + selected CAD MCP server."""
    if cad_adapter not in ADAPTER_SPECS:
        cad_adapter = "solidcraft"
    spec = ADAPTER_SPECS[cad_adapter]
    settings = cad_settings if isinstance(cad_settings, dict) else {}

    servers: Dict[str, Any] = {
        "orbitscan-mesh": {
            "command": "python3",
            "args": ["bin/orbitscan-mcp"],
            "description": "OrbitScan Studio deterministic 3D mesh inspection, slicing, feature detection, ICP comparison, printability QA, and 4-view rendering.",
        },
        "orbitscan-meshkit": {
            "command": "bash",
            "args": ["bin/meshkit-mcp"],
            "description": "OrbitScan MeshKit 50+ deterministic tools: scan_triage, scan_clean, scan_level, deviation_audit, cross_sections, qa_preflight, qa_thickness, qa_dfam, step_export, sc_run/sc_stl_to_step, render_sheet, render_compare, ledger, review_packet, and verify_bundle.",
        },
    }

    if spec.kind in ("mcp", "hybrid"):
        url = str(settings.get("mcp_url") or spec.default_mcp_url or "").strip()
        env_mcp = _local_env_custom_mcp() if cad_adapter == "custom_mcp" else ()
        cmd = env_mcp[0] if env_mcp else str(spec.default_mcp_command or "").strip()
        args = list(env_mcp[1:]) if env_mcp else list(spec.default_mcp_args)
        server_key = f"cad-{cad_adapter}"
        if url:
            servers[server_key] = {"url": url}
        elif cmd:
            servers[server_key] = {"command": cmd, "args": [str(a) for a in args]}

    mcp_json = {"mcpServers": servers}
    return {
        "cad_adapter": cad_adapter,
        "mcp_json": mcp_json,
        "mcp_json_text": json.dumps(mcp_json, indent=2),
        "cli_command": "./bin/meshkit scan_triage scans/<session_id>/output/print_ready_cad_mm.stl",
        "skill_paths": [
            "skills/scan-to-print-pipeline/SKILL.md",
            "skills/mesh-to-cad/SKILL.md",
            "skills/scan-align-and-compare/SKILL.md",
            "skills/solidcraft-cad/SKILL.md",
            "skills/watertight-mesh-cad/SKILL.md",
            "skills/fdm-printability-qa/SKILL.md",
            "skills/mesh-visual-judge/SKILL.md",
            "skills/photo-reference-analysis/SKILL.md",
            "skills/dfm-review/SKILL.md",
            "skills/agentscad-fdm-dfam/SKILL.md",
            "skills/sketch-to-cad/SKILL.md",
        ],
    }


def _assert_safe_openscad_ref(ref: str) -> None:
    clean = ref.strip()
    if not clean:
        return
    if (
        clean.startswith(("/", "\\", "~"))
        or ".." in clean.replace("\\", "/").split("/")
        or re.match(r"^[A-Za-z]:", clean)
        or "\x00" in clean
    ):
        raise ValueError(
            f"Unsafe OpenSCAD include/use/import/surface path rejected: '{clean}' "
            "(absolute paths and '..' traversal are forbidden)."
        )


def sanitize_openscad_script(script_text: str) -> None:
    """Reject unsafe or dynamic OpenSCAD `include`, `use`, `import(...)`, and `surface(...)` file references.

    Blocks both literal absolute/`..` paths AND variable/expression bypasses like `f="/etc/passwd"; import(f);`.
    """
    text = script_text or ""
    # Strip comments so commented-out examples don't false-positive while preventing comment smuggling
    no_comments = re.sub(r"//[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
    for match in _OPENSCAD_ANGLE_RE.finditer(no_comments):
        _assert_safe_openscad_ref(match.group(1))
    for call_match in _OPENSCAD_CALL_RE.finditer(no_comments):
        arg_str = call_match.group(1).strip()
        if not arg_str:
            raise ValueError("Empty OpenSCAD import()/surface() call rejected.")
        # Require the file argument (first positional arg or `file=...`) to be a single static quoted literal!
        file_kw = re.search(r'\bfile\s*=\s*([^,]+)', arg_str)
        first_arg = file_kw.group(1).strip() if file_kw else arg_str.split(",", 1)[0].strip()
        lit = re.fullmatch(r'"([^"]*)"', first_arg)
        if not lit:
            raise ValueError(
                "Unsafe dynamic OpenSCAD import()/surface() argument rejected: "
                "only static relative string literals are allowed (variables/expressions are forbidden)."
            )
        _assert_safe_openscad_ref(lit.group(1))
        for ref in _OPENSCAD_QUOTED_RE.findall(arg_str):
            _assert_safe_openscad_ref(ref)


def _stripped_subprocess_env(work_dir: Path) -> Dict[str, str]:
    """Minimal subprocess environment containing ZERO API keys or OrbitScan tokens."""
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(work_dir),
        "TMPDIR": str(work_dir),
        "LANG": "C.UTF-8",
    }


def _make_rlimit_preexec(cpu_limit_s: int):
    def _apply() -> None:
        try:
            import resource

            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit_s, cpu_limit_s + 5))
        except (ImportError, ValueError, OSError):
            pass

    return _apply


def execute_cad_script(
    adapter_id: str,
    script_text: str,
    work_dir: Path,
    *,
    output_stl_name: str = "rebuilt_cad_mm.stl",
    cad_settings: Optional[Dict[str, Any]] = None,
    timeout_s: int = 60,
) -> Dict[str, Any]:
    """Execute a local CLI CAD script in a stripped-env subprocess (`shell=False`, CPU-limited; no OS filesystem/network sandbox)."""
    if adapter_id not in ADAPTER_SPECS:
        raise ValueError(f"Unknown CAD adapter '{adapter_id}'")
    spec = ADAPTER_SPECS[adapter_id]
    if spec.requires_code_exec_opt_in and not is_cad_code_exec_enabled():
        raise PermissionError(
            f"Executing model-written Python/CLI CAD code for '{adapter_id}' is disabled by default for security. "
            "Set ORBITSCAN_ALLOW_CAD_CODE_EXEC=1 in your local environment to opt in, or use OpenSCAD / External Agent Handoff."
        )

    work_dir.mkdir(parents=True, exist_ok=True)
    out_stl = (work_dir / Path(output_stl_name).name).resolve()
    settings = cad_settings if isinstance(cad_settings, dict) else {}

    if adapter_id == "openscad":
        sanitize_openscad_script(script_text)
        exe = _find_openscad()
        if not exe:
            raise RuntimeError("OpenSCAD CLI ('openscad') is not installed on PATH.")
        src_path = (work_dir / "model.scad").resolve()
        src_path.write_text(script_text, encoding="utf-8")
        cmd = [exe, "-o", str(out_stl), str(src_path)]
    elif adapter_id == "freecad":
        exe = _find_freecad()
        if not exe:
            raise RuntimeError("FreeCAD CLI ('freecadcmd') is not installed on PATH.")
        src_path = (work_dir / "model_freecad.py").resolve()
        src_path.write_text(script_text, encoding="utf-8")
        cmd = [exe, str(src_path), str(out_stl)]
    elif adapter_id == "build123d":
        if not _find_build123d():
            raise RuntimeError("Neither 'build123d' nor 'cadquery' is installed in this Python environment.")
        src_path = (work_dir / "model_build123d.py").resolve()
        src_path.write_text(script_text, encoding="utf-8")
        cmd = [sys.executable, str(src_path), str(out_stl)]
    elif adapter_id == "custom_cli":
        env_cli = _local_env_custom_cli()
        if env_cli:
            exe_raw, tmpl = env_cli[0], list(env_cli[1:])
        else:
            exe_raw = str(settings.get("cli_executable") or "").strip()
            tmpl = list(settings.get("cli_args_template") or ["{input}", "{output}"])
        exe = _find_bin(exe_raw)
        if not exe:
            raise RuntimeError("Custom CLI executable is not configured locally or not found on PATH.")
        src_path = (work_dir / "model_custom.txt").resolve()
        src_path.write_text(script_text, encoding="utf-8")
        args = [str(a).replace("{input}", str(src_path)).replace("{output}", str(out_stl)) for a in tmpl]
        cmd = [exe, *args]
    else:
        raise RuntimeError(
            f"CAD adapter '{adapter_id}' uses MCP/external execution rather than direct local CLI script compilation."
        )

    eff_timeout = max(5, min(120, int(timeout_s)))
    proc = subprocess.run(
        cmd,
        cwd=str(work_dir),
        env=_stripped_subprocess_env(work_dir),
        capture_output=True,
        text=True,
        timeout=eff_timeout,
        shell=False,
        preexec_fn=_make_rlimit_preexec(eff_timeout) if os.name == "posix" else None,
    )
    if proc.returncode != 0 or not out_stl.is_file() or out_stl.stat().st_size == 0:
        err_msg = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()[:500]
        raise RuntimeError(f"CAD execution ({adapter_id}) failed: {err_msg}")
    if out_stl.is_symlink():
        raise ValueError(f"CAD execution ({adapter_id}) produced a symlinked output file; rejected.")
    safe_out_stl = ensure_within_dir(work_dir, out_stl)

    return {
        "ok": True,
        "adapter": adapter_id,
        "source_path": str(src_path),
        "output_stl": str(safe_out_stl),
        "size_bytes": int(safe_out_stl.stat().st_size),
        "stdout": (proc.stdout or "")[-400:],
        "stderr": (proc.stderr or "")[-400:],
    }
