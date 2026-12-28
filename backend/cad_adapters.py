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
import subprocess  # noqa: F401 - exposed for unit-test monkeypatching
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend import process_launcher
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


def _active_scans_dir(scans_dir: Optional[Path] = None) -> Path:
    if scans_dir is not None:
        return scans_dir
    cad_agent_mod = sys.modules.get("backend.cad_agent")
    if cad_agent_mod is not None and hasattr(cad_agent_mod, "SCANS_DIR"):
        return Path(cad_agent_mod.SCANS_DIR)
    return ROOT_DIR / "scans"


def cad_code_exec_source(scans_dir: Optional[Path] = None) -> str:
    """Return why local CAD/agent execution is enabled or disabled.

    Priority:
      1. ORBITSCAN_ALLOW_CAD_CODE_EXEC=1 -> 'env_enabled'
      2. ORBITSCAN_ALLOW_CAD_CODE_EXEC=0 -> 'env_disabled' (hard admin lock)
      3. Local opt-in consent stored in scans/_cad_agent_config.json -> 'ui_consent'
      4. Default on fresh install -> 'default_off'
    """
    raw_env = os.environ.get("ORBITSCAN_ALLOW_CAD_CODE_EXEC")
    if raw_env is not None and raw_env.strip() != "":
        return "env_enabled" if raw_env.strip() == "1" else "env_disabled"
    cfg_path = _active_scans_dir(scans_dir) / "_cad_agent_config.json"
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("allow_local_agent_exec") is True:
                return "ui_consent"
        except Exception:
            pass
    return "default_off"


def is_cad_code_exec_enabled(scans_dir: Optional[Path] = None) -> bool:
    return cad_code_exec_source(scans_dir) in ("env_enabled", "ui_consent")


def ai_rig_control_source(scans_dir: Optional[Path] = None) -> str:
    """Return why AI-driven active-vision rig control is enabled or disabled.

    Priority:
      1. ORBITSCAN_ALLOW_AI_RIG_CONTROL=1 -> 'env_enabled'
      2. Any other non-empty ORBITSCAN_ALLOW_AI_RIG_CONTROL -> 'env_disabled' (hard admin lock)
      3. Local opt-in consent stored in scans/_cad_agent_config.json -> 'ui_consent'
      4. Default on fresh install -> 'default_off'
    """
    raw_env = os.environ.get("ORBITSCAN_ALLOW_AI_RIG_CONTROL")
    if raw_env is not None and raw_env.strip() != "":
        return "env_enabled" if raw_env.strip() == "1" else "env_disabled"
    cfg_path = _active_scans_dir(scans_dir) / "_cad_agent_config.json"
    if not cfg_path.is_symlink() and cfg_path.is_file():
        try:
            if cfg_path.stat().st_size <= 1024 * 1024:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("allow_ai_rig_control") is True:
                    return "ui_consent"
        except Exception:
            pass
    return "default_off"


def is_ai_rig_control_enabled(scans_dir: Optional[Path] = None) -> bool:
    return ai_rig_control_source(scans_dir) in ("env_enabled", "ui_consent")


def _find_solidcraft_mcp_cmd() -> Optional[TupleStr]:
    cand = Path("/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli")
    if cand.is_file() and os.access(str(cand), os.X_OK):
        return (str(cand), "mcp")
    found = shutil.which("solidcraft-cli")
    if found:
        return (found, "mcp")
    return None


_SOLIDCRAFT_REF_CACHE: Optional[str] = None


def _solidcraft_cli_prefix(sc_bin: str) -> List[str]:
    """Return argv prefix for headless SolidCraft CLI invocations.

    `solidcraft-cli` accepts subcommands directly (`run`, `commands`, `skill`), whereas
    the app bundle binary (`SolidCraft`) requires `--cli` before the subcommand.
    """
    if Path(sc_bin).name == "solidcraft-cli":
        return [sc_bin]
    return [sc_bin, "--cli"]


def get_solidcraft_cli_reference(max_chars: int = 12000) -> str:
    """Read SolidCraft's built-in `solidcraft-modeling reference.md` via local CLI (cached)."""
    global _SOLIDCRAFT_REF_CACHE
    if _SOLIDCRAFT_REF_CACHE is not None:
        return _SOLIDCRAFT_REF_CACHE[:max_chars]
    sc_bin = _find_solidcraft_bin()
    if not sc_bin:
        return ""
    try:
        p = process_launcher.run_cmd(
            [*_solidcraft_cli_prefix(sc_bin), "skill", "solidcraft-modeling", "reference.md"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if p.returncode == 0 and (p.stdout or "").strip():
            _SOLIDCRAFT_REF_CACHE = p.stdout.strip()
            return _SOLIDCRAFT_REF_CACHE[:max_chars]
    except Exception:
        pass
    return ""


def _find_solidcraft_bin() -> Optional[str]:
    env_bin = os.environ.get("ORBITSCAN_SOLIDCRAFT_BIN")
    if env_bin is not None and env_bin.strip() != "":
        cand = Path(env_bin.strip())
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
        return None
    for cand in (
        Path("/Applications/SolidCraft.app/Contents/MacOS/SolidCraft"),
        Path("/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli"),
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    found = shutil.which("solidcraft-cli")
    if found and os.access(found, os.X_OK):
        return found
    return None


def adapter_supports_direct_script(adapter_id: str, cad_settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return True iff OrbitScan can execute LLM-generated scripts directly for this CAD adapter."""
    if adapter_id in ("openscad", "freecad", "build123d", "custom_cli"):
        return True
    if adapter_id == "solidcraft":
        return _find_solidcraft_bin() is not None
    return False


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
        "supports_direct_script": adapter_supports_direct_script(adapter_id, settings),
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


def resolve_default_cad_adapter(
    explicit_adapter: Optional[str] = None,
    cad_settings: Optional[Dict[str, Any]] = None,
) -> str:
    """Resolve the CAD adapter with SolidCraft native B-Rep (.sc -> .step + .stl) preferred first.

    If ``explicit_adapter`` is specified (and not ``"auto"``), returns it verbatim so explicit user
    choices (``openscad``, ``freecad``, ``fusion360``, ``build123d``, ``custom_mcp``, ``custom_cli``,
    ``solidcraft``) are always honored. When unset or ``"auto"``, prefers ``solidcraft`` if either
    the local ``solidcraft`` CLI or MCP server is available; otherwise falls back cleanly to the
    first available parametric/B-Rep adapter.
    """
    clean = str(explicit_adapter or "").strip().lower()
    if clean and clean != "auto":
        if clean in ADAPTER_SPECS:
            return clean
        raise ValueError(f"Unknown cad_adapter '{clean}'")

    try:
        sc_status = detect_adapter_status("solidcraft", cad_settings)
        if sc_status.get("installed") or sc_status.get("mcp_ready"):
            return "solidcraft"
    except Exception:
        pass

    exec_ok = is_cad_code_exec_enabled()
    for fallback_id in ("build123d", "freecad", "openscad", "fusion360"):
        spec = ADAPTER_SPECS[fallback_id]
        if spec.requires_code_exec_opt_in and not exec_ok:
            continue
        try:
            st = detect_adapter_status(fallback_id, cad_settings)
            if st.get("installed") or st.get("mcp_ready"):
                return fallback_id
        except Exception:
            continue

    return "solidcraft"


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


def _resolve_project_python() -> str:
    venv_py = ROOT_DIR / ".venv" / "bin" / "python"
    if venv_py.is_file() and os.access(str(venv_py), os.X_OK):
        return str(venv_py)
    return sys.executable or "python3"


def build_universal_mcp_config(
    cad_adapter: str = "solidcraft",
    cad_settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Generate a ready-to-drop universal `mcp.json` (plus OpenCode `opencode.json` schema) using absolute runtime paths."""
    if cad_adapter not in ADAPTER_SPECS:
        cad_adapter = "solidcraft"
    spec = ADAPTER_SPECS[cad_adapter]
    settings = cad_settings if isinstance(cad_settings, dict) else {}

    py_exe = _resolve_project_python()
    orbitscan_mcp_script = str((ROOT_DIR / "bin" / "orbitscan-mcp").resolve())
    meshkit_src_dir = str((ROOT_DIR / "tools" / "meshkit" / "src").resolve())
    root_str = str(ROOT_DIR.resolve())

    servers: Dict[str, Any] = {
        "orbitscan-mesh": {
            "command": py_exe,
            "args": [orbitscan_mcp_script],
            "cwd": root_str,
            "description": "OrbitScan Studio deterministic 3D mesh inspection, slicing, feature detection, ICP comparison, printability QA, 4-view rendering, and live CAD job coordination.",
        },
        "orbitscan-meshkit": {
            "command": py_exe,
            "args": ["-m", "meshkit.mcp_server"],
            "env": {"PYTHONPATH": meshkit_src_dir},
            "cwd": root_str,
            "description": "OrbitScan MeshKit 50+ deterministic tools: scan_triage, scan_clean, scan_level, deviation_audit, cross_sections, qa_preflight, qa_thickness, qa_dfam, step_export, sc_run/sc_stl_to_step, render_sheet, render_compare, ledger, review_packet, and verify_bundle.",
        },
    }

    if spec.kind in ("mcp", "hybrid"):
        url = str(settings.get("mcp_url") or spec.default_mcp_url or "").strip()
        env_mcp = _local_env_custom_mcp() if cad_adapter == "custom_mcp" else ()
        sc_local_mcp = _find_solidcraft_mcp_cmd() if cad_adapter == "solidcraft" else None
        cmd = (
            env_mcp[0] if env_mcp
            else sc_local_mcp[0] if sc_local_mcp
            else str(spec.default_mcp_command or "").strip()
        )
        args = (
            list(env_mcp[1:]) if env_mcp
            else list(sc_local_mcp[1:]) if sc_local_mcp
            else list(spec.default_mcp_args)
        )
        server_key = f"cad-{cad_adapter}"
        if url:
            servers[server_key] = {"url": url}
        elif cmd:
            resolved_cmd = shutil.which(cmd) or cmd
            servers[server_key] = {"command": resolved_cmd, "args": [str(a) for a in args]}

    # Also build OpenCode's exact native `mcp.servers` config schema (`opencode mcp add` format)
    opencode_servers: Dict[str, Any] = {}
    for s_name, s_cfg in servers.items():
        if "url" in s_cfg:
            opencode_servers[s_name] = {
                "type": "remote",
                "url": s_cfg["url"],
                "disabled": False,
            }
        else:
            entry: Dict[str, Any] = {
                "type": "local",
                "command": [s_cfg["command"], *(s_cfg.get("args") or [])],
                "disabled": False,
            }
            if isinstance(s_cfg.get("env"), dict) and s_cfg["env"]:
                entry["environment"] = dict(s_cfg["env"])
            opencode_servers[s_name] = entry

    mcp_json = {"mcpServers": servers}
    opencode_json = {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {"servers": opencode_servers},
    }
    return {
        "cad_adapter": cad_adapter,
        "mcp_json": mcp_json,
        "mcp_json_text": json.dumps(mcp_json, indent=2),
        "opencode_mcp_json": opencode_json,
        "opencode_mcp_json_text": json.dumps(opencode_json, indent=2),
        "cli_command": f"{py_exe} {orbitscan_mcp_script} --cli inspect_scan_mesh --args '{{\"mesh_path\": \"scans/<session_id>/output/calibrated_part_mm.stl\"}}'",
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


def _assert_safe_openscad_ref(ref: str, *, had_escape: bool = False) -> None:
    if had_escape:
        raise ValueError(
            "Unsafe OpenSCAD file path containing backslash escape sequence rejected "
            "(only plain relative paths are allowed)."
        )
    clean = ref.strip()
    if not clean:
        return
    if (
        clean.startswith(("/", "\\", "~"))
        or "\\" in clean
        or ".." in clean.replace("\\", "/").split("/")
        or re.match(r"^[A-Za-z]:", clean)
        or any(ord(ch) < 32 for ch in clean)
    ):
        raise ValueError(
            f"Unsafe OpenSCAD include/use/import/surface path rejected: '{clean}' "
            "(absolute paths, escapes, and '..' traversal are forbidden)."
        )


def _decode_openscad_escape(text: str, pos: int) -> tuple[str, int]:
    """Decode an OpenSCAD string escape starting at `pos` (index of `\\`). Returns (decoded_char, next_index)."""
    n = len(text)
    if pos + 1 >= n:
        return "\\", n
    esc = text[pos + 1]
    simple = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}
    if esc in simple:
        return simple[esc], pos + 2
    if esc == "x" and pos + 4 <= n:
        hx = text[pos + 2 : pos + 4]
        if all(c in "0123456789abcdefABCDEF" for c in hx):
            return chr(int(hx, 16)), pos + 4
    if esc == "u" and pos + 6 <= n:
        hx = text[pos + 2 : pos + 6]
        if all(c in "0123456789abcdefABCDEF" for c in hx):
            return chr(int(hx, 16)), pos + 6
    if esc == "U" and pos + 8 <= n:
        hx = text[pos + 2 : pos + 8]
        if all(c in "0123456789abcdefABCDEF" for c in hx):
            code = int(hx, 16)
            return (chr(code) if 0 <= code <= 0x10FFFF else "\ufffd"), pos + 8
    return esc, pos + 2


def _tokenize_openscad(text: str) -> List[tuple[str, str]]:
    """Lex OpenSCAD source into tokens, skipping // and /* */ comments ONLY outside string literals."""
    tokens: List[tuple[str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        # Line comment (outside string)
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        # Block comment (outside string)
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        # Double-quoted string literal with full OpenSCAD escape decoding (\xHH, \uHHHH, \UHHHHHH)
        if ch == '"':
            j = i + 1
            buf: List[str] = []
            had_esc = False
            while j < n:
                c = text[j]
                if c == "\\" and j + 1 < n:
                    had_esc = True
                    dec, j = _decode_openscad_escape(text, j)
                    buf.append(dec)
                    continue
                if c == '"':
                    j += 1
                    break
                buf.append(c)
                j += 1
            tokens.append(("STRING_ESC" if had_esc else "STRING", "".join(buf)))
            i = j
            continue
        # Angle-bracket path immediately following include/use
        if ch == "<" and tokens and tokens[-1][0] == "IDENT" and tokens[-1][1] in ("include", "use"):
            end = text.find(">", i + 1)
            if end == -1:
                raise ValueError("Unterminated OpenSCAD include/use <...> directive rejected.")
            tokens.append(("ANGLE", text[i + 1 : end]))
            i = end + 1
            continue
        # Identifier
        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in ("_", "$")):
                j += 1
            tokens.append(("IDENT", text[i:j]))
            i = j
            continue
        # Punctuation / operators
        tokens.append(("PUNCT", ch))
        i += 1
    return tokens


def sanitize_openscad_script(script_text: str) -> None:
    """Reject unsafe or dynamic OpenSCAD `include`, `use`, `import(...)`, and `surface(...)` file references.

    Uses a real character-level lexer so string literals containing `//` or `/*` cannot
    smuggle past comment stripping, and rejects dynamic arguments, expressions, and
    duplicate `file=` keyword arguments (M5).
    """
    tokens = _tokenize_openscad(script_text or "")
    n = len(tokens)
    i = 0
    while i < n:
        kind, val = tokens[i]
        if kind == "IDENT" and val in ("include", "use"):
            if i + 1 < n and tokens[i + 1][0] == "ANGLE":
                _assert_safe_openscad_ref(tokens[i + 1][1])
                i += 2
                continue
            raise ValueError(f"Malformed OpenSCAD {val} directive rejected.")
        if kind == "IDENT" and val in ("import", "surface") and i + 1 < n and tokens[i + 1] == ("PUNCT", "("):
            # Collect balanced (...) token slice
            depth = 1
            j = i + 2
            arg_tokens: List[tuple[str, str]] = []
            while j < n and depth > 0:
                tk = tokens[j]
                if tk == ("PUNCT", "("):
                    depth += 1
                elif tk == ("PUNCT", ")"):
                    depth -= 1
                    if depth == 0:
                        break
                arg_tokens.append(tk)
                j += 1
            if depth != 0:
                raise ValueError(f"Unterminated OpenSCAD {val}() call rejected.")
            # Split top-level comma-separated arguments
            args: List[List[tuple[str, str]]] = []
            cur: List[tuple[str, str]] = []
            p_depth = 0
            b_depth = 0
            for tk in arg_tokens:
                if tk == ("PUNCT", "("):
                    p_depth += 1
                elif tk == ("PUNCT", ")"):
                    p_depth -= 1
                elif tk == ("PUNCT", "["):
                    b_depth += 1
                elif tk == ("PUNCT", "]"):
                    b_depth -= 1
                elif tk == ("PUNCT", ",") and p_depth == 0 and b_depth == 0:
                    args.append(cur)
                    cur = []
                    continue
                cur.append(tk)
            if cur:
                args.append(cur)
            if not args or all(len(a) == 0 for a in args):
                raise ValueError(f"Empty OpenSCAD {val}() call rejected.")

            # Validate ALL file= arguments (reject duplicates!) and positional file argument
            file_kw_args: List[List[tuple[str, str]]] = []
            positional_args: List[List[tuple[str, str]]] = []
            for a in args:
                if len(a) >= 2 and a[0][0] == "IDENT" and a[1] == ("PUNCT", "="):
                    if a[0][1] == "file":
                        file_kw_args.append(a[2:])
                else:
                    positional_args.append(a)

            if len(file_kw_args) > 1:
                raise ValueError(f"Duplicate file= argument in OpenSCAD {val}() rejected.")
            if file_kw_args and positional_args:
                raise ValueError(f"Ambiguous positional and file= arguments in OpenSCAD {val}() rejected.")

            target_expr = file_kw_args[0] if file_kw_args else (positional_args[0] if positional_args else [])
            if len(target_expr) != 1 or target_expr[0][0] not in ("STRING", "STRING_ESC"):
                raise ValueError(
                    f"Unsafe dynamic OpenSCAD {val}() argument rejected: "
                    "only a single static relative string literal is allowed."
                )
            _assert_safe_openscad_ref(target_expr[0][1], had_escape=(target_expr[0][0] == "STRING_ESC"))
            # Also check every string literal inside the call for traversal/absolute paths/escapes
            for tk_kind, tk_val in arg_tokens:
                if tk_kind in ("STRING", "STRING_ESC"):
                    _assert_safe_openscad_ref(tk_val, had_escape=(tk_kind == "STRING_ESC"))
            i = j + 1
            continue
        i += 1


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


_SC_PATH_KEYS = frozenset({"path", "file", "filename", "in", "out", "input", "output"})
_SC_COMMAND_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")


def _validate_sc_rel_path(raw_path: str, work_dir: Path) -> Path:
    """Validate that a SolidCraft `file.*` path is strictly relative and stays within `work_dir`."""
    if not isinstance(raw_path, str):
        raise ValueError("SolidCraft file path must be a string.")
    if "\x00" in raw_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        raise ValueError(f"Unsafe SolidCraft file path rejected (control character): {raw_path!r}")
    if "\\" in raw_path:
        raise ValueError(f"Unsafe SolidCraft file path rejected (backslash): {raw_path!r}")
    clean = raw_path.strip()
    if not clean:
        raise ValueError("Empty SolidCraft file path rejected.")
    if clean.startswith(("/", "~")) or Path(clean).is_absolute():
        raise ValueError(f"Unsafe SolidCraft file path rejected (absolute or home path): {raw_path!r}")
    if re.match(r"^[A-Za-z]:", clean):
        raise ValueError(f"Unsafe SolidCraft file path rejected (drive prefix): {raw_path!r}")
    parts = clean.split("/")
    if any(p == ".." for p in parts):
        raise ValueError(f"Unsafe SolidCraft file path rejected (traversal): {raw_path!r}")

    base = work_dir.resolve()
    cur = base
    for part in parts:
        if part in ("", "."):
            continue
        cur = cur / part
        try:
            resolved_cur = cur.resolve()
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Unsafe SolidCraft file path rejected (unresolvable symlink): {raw_path!r}") from exc
        if not resolved_cur.is_relative_to(base):
            raise ValueError(f"Unsafe SolidCraft file path rejected (escapes work_dir): {raw_path!r}")

    try:
        return ensure_within_dir(base, base / clean)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"Unsafe SolidCraft file path rejected (escapes work_dir): {raw_path!r}") from exc


def _check_sc_obj(obj: Any, work_dir: Path, *, _in_file_cmd: bool = False) -> None:
    """Recursively validate SolidCraft JSON recipe steps so `file.*` paths stay strictly within `work_dir`."""
    if isinstance(obj, dict):
        cmd_name = str(obj.get("command") or obj.get("cmd") or "").strip().lower()
        in_file = _in_file_cmd or cmd_name.startswith("file.") or cmd_name in ("canvas.insert", "pointcloud.insert")
        for k, v in obj.items():
            k_norm = str(k).strip().lower()
            if in_file and k_norm in _SC_PATH_KEYS:
                if isinstance(v, str):
                    _validate_sc_rel_path(v, work_dir)
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, str):
                            _validate_sc_rel_path(item, work_dir)
                        else:
                            _check_sc_obj(item, work_dir, _in_file_cmd=True)
                elif isinstance(v, dict):
                    _check_sc_obj(v, work_dir, _in_file_cmd=True)
                elif v is not None:
                    raise ValueError(f"Unsafe SolidCraft file path value for '{k}': expected relative path string.")
            else:
                _check_sc_obj(v, work_dir, _in_file_cmd=in_file)
    elif isinstance(obj, list):
        for item in obj:
            _check_sc_obj(item, work_dir, _in_file_cmd=_in_file_cmd)


def _build_cad_sandbox_config(work_dir: Path, eff_timeout: int) -> Optional[process_launcher.SandboxConfig]:
    if not process_launcher.should_sandbox_cad_exec():
        return None
    scans_root = _active_scans_dir()
    active_scan_dir = None
    try:
        resolved_work = work_dir.resolve()
        resolved_scans = scans_root.resolve()
        if resolved_work.is_relative_to(resolved_scans):
            rel_parts = resolved_work.relative_to(resolved_scans).parts
            if rel_parts:
                active_scan_dir = resolved_scans / rel_parts[0]
    except Exception:
        active_scan_dir = None
    return process_launcher.SandboxConfig(
        job_dir=work_dir,
        repo_root=ROOT_DIR,
        scans_dir=scans_root,
        active_scan_dir=active_scan_dir,
        allow_network=False,
        require_sandbox=(sys.platform == "darwin"),
        timeout_s=float(eff_timeout),
    )


def describe_solidcraft_command(command_id: str, *, timeout_s: int = 10) -> Dict[str, Any]:
    """Query SolidCraft CLI for the JSON schema and documentation of one command ID."""
    if not isinstance(command_id, str) or not _SC_COMMAND_ID_RE.fullmatch(command_id):
        raise ValueError(f"Invalid SolidCraft command_id: {command_id!r}")
    sc_bin = _find_solidcraft_bin()
    if not sc_bin:
        return {
            "available": False,
            "command_id": command_id,
            "reason": "SolidCraft CLI binary is not installed locally.",
        }
    eff_timeout = max(1, min(60, int(timeout_s)))
    cmd = [*_solidcraft_cli_prefix(sc_bin), "commands", "--id", command_id]
    try:
        proc = process_launcher.run_cmd(
            cmd,
            env=_stripped_subprocess_env(Path(tempfile.gettempdir())),
            capture_output=True,
            text=True,
            timeout=eff_timeout,
            start_new_session=(os.name == "posix"),
        )
    except subprocess.TimeoutExpired:
        return {
            "available": False,
            "command_id": command_id,
            "reason": f"SolidCraft commands --id timed out after {eff_timeout}s.",
        }
    except OSError as exc:
        return {
            "available": False,
            "command_id": command_id,
            "reason": f"Failed to execute SolidCraft CLI: {exc}",
        }
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()[:500]
        return {
            "available": True,
            "ok": False,
            "command_id": command_id,
            "error": err_msg,
        }
    try:
        parsed = json.loads(proc.stdout or "")
    except json.JSONDecodeError as exc:
        return {
            "available": True,
            "ok": False,
            "command_id": command_id,
            "error": f"Invalid JSON returned by SolidCraft commands --id: {exc}",
        }
    if not isinstance(parsed, dict):
        return {
            "available": True,
            "ok": False,
            "command_id": command_id,
            "error": "Unexpected non-object JSON returned by SolidCraft commands --id.",
        }
    out: Dict[str, Any] = dict(parsed)
    out["available"] = True
    out["ok"] = True
    out.setdefault("command_id", command_id)
    out["schema"] = parsed
    return out


def eval_solidcraft_draft(script_text: str, work_dir: Path, *, timeout_s: int = 15) -> Dict[str, Any]:
    """Dry-run a SolidCraft JSON recipe inside `work_dir` with `--results` and NO mesh export.

    Parses and sanitizes all `file.*` paths via `_check_sc_obj(parsed, work_dir)`, writes a
    unique temporary JSON file inside `work_dir`, runs SolidCraft headless in a stripped env
    with sandbox + timeout, and always deletes the temp file in `finally:`.
    """
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        parsed_recipe = json.loads(script_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"SolidCraft CLI recipe must be valid JSON: {exc}") from exc
    if not isinstance(parsed_recipe, (list, dict)):
        raise ValueError("SolidCraft CLI recipe must be a JSON object or command list.")
    _check_sc_obj(parsed_recipe, work_dir)

    sc_bin = _find_solidcraft_bin()
    if not sc_bin:
        return {
            "ok": False,
            "available": False,
            "reason": "SolidCraft CLI binary is not installed locally.",
            "error": "SolidCraft CLI binary is not installed locally.",
            "results": [],
            "bodies": [],
            "warnings": [],
        }

    eff_timeout = max(2, min(120, int(timeout_s)))
    sandbox_opts = _build_cad_sandbox_config(work_dir, eff_timeout)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix="_draft_solidcraft_",
            suffix=".json",
            dir=str(work_dir),
            delete=False,
        ) as tmp_f:
            tmp_path = Path(tmp_f.name).resolve()
            json.dump(parsed_recipe, tmp_f, indent=2)

        cmd = [
            *_solidcraft_cli_prefix(sc_bin),
            "run",
            str(tmp_path),
            "--script-relative",
            "--param-check",
            "warn",
            "--results",
        ]
        try:
            proc = process_launcher.run_cmd(
                cmd,
                cwd=str(work_dir),
                env=_stripped_subprocess_env(work_dir),
                capture_output=True,
                text=True,
                timeout=eff_timeout,
                start_new_session=(os.name == "posix"),
                preexec_fn=_make_rlimit_preexec(eff_timeout) if os.name == "posix" else None,
                sandbox_opts=sandbox_opts,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "available": True,
                "returncode": -1,
                "results": [],
                "bodies": [],
                "warnings": [],
                "error": f"SolidCraft draft evaluation timed out after {eff_timeout}s.",
                "stdout": "",
                "stderr": "",
            }

        results: List[Dict[str, Any]] = []
        step_error: Any = None
        raw_out = (proc.stdout or "").strip()
        if raw_out:
            try:
                parsed_out = json.loads(raw_out)
                if isinstance(parsed_out, list):
                    results = [r for r in parsed_out if isinstance(r, dict)]
                elif isinstance(parsed_out, dict):
                    raw_res = parsed_out.get("results")
                    if isinstance(raw_res, list):
                        results = [r for r in raw_res if isinstance(r, dict)]
                    if parsed_out.get("error") is not None:
                        step_error = parsed_out.get("error")
            except json.JSONDecodeError:
                pass

        bodies: List[str] = []
        warnings: List[str] = []
        for step_res in results:
            if isinstance(step_res.get("bodies"), list):
                bodies = [str(b) for b in step_res["bodies"]]
            elif isinstance(step_res.get("created_bodies"), list):
                for b in step_res["created_bodies"]:
                    sb = str(b)
                    if sb not in bodies:
                        bodies.append(sb)
                for rb in step_res.get("removed_bodies") or []:
                    srb = str(rb)
                    if srb in bodies:
                        bodies.remove(srb)
            warn = step_res.get("warning")
            if warn:
                warnings.append(str(warn))

        ok = (proc.returncode == 0) and (step_error is None)
        error: Any = None
        if not ok:
            error = step_error if step_error is not None else (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()[:500]

        return {
            "ok": ok,
            "available": True,
            "returncode": int(proc.returncode),
            "results": results,
            "bodies": bodies,
            "warnings": warnings,
            "error": error,
            "stdout": (proc.stdout or "")[-2000:],
            "stderr": (proc.stderr or "")[-1000:],
        }
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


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
    elif adapter_id == "solidcraft":
        sc_bin = _find_solidcraft_bin()
        if not sc_bin:
            raise RuntimeError("SolidCraft.app CLI binary is not installed locally.")
        # Validate JSON recipe and reject arbitrary file paths outside work_dir
        try:
            parsed_recipe = json.loads(script_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"SolidCraft CLI recipe must be valid JSON: {exc}") from exc
        if not isinstance(parsed_recipe, (list, dict)):
            raise ValueError("SolidCraft CLI recipe must be a JSON object or command list.")
        _check_sc_obj(parsed_recipe, work_dir)
        raw_src_path = work_dir / "model_solidcraft.json"
        if raw_src_path.is_symlink():
            raise ValueError("Refusing to overwrite symlinked model_solidcraft.json.")
        src_path = ensure_within_dir(work_dir, raw_src_path)
        src_path.write_text(json.dumps(parsed_recipe, indent=2), encoding="utf-8")
        out_3mf = (work_dir / "rebuilt_cad_mm.3mf").resolve()
        out_step = (work_dir / "rebuilt_cad_mm.step").resolve()
        out_sc = (work_dir / "rebuilt_cad_mm.sc").resolve()
        cmd = [
            *_solidcraft_cli_prefix(sc_bin),
            "run",
            str(src_path),
            "--script-relative",
            "--param-check",
            "warn",
            "--quality",
            "fine",
            "--out",
            str(out_stl),
            "--out",
            str(out_3mf),
            "--out",
            str(out_step),
            "--save",
            str(out_sc),
        ]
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
    sandbox_opts = _build_cad_sandbox_config(work_dir, eff_timeout)
    proc = process_launcher.run_cmd(
        cmd,
        cwd=str(work_dir),
        env=_stripped_subprocess_env(work_dir),
        capture_output=True,
        text=True,
        timeout=eff_timeout,
        start_new_session=(os.name == "posix"),
        preexec_fn=_make_rlimit_preexec(eff_timeout) if os.name == "posix" else None,
        sandbox_opts=sandbox_opts,
    )
    if proc.returncode != 0 or not out_stl.is_file() or out_stl.stat().st_size == 0:
        err_msg = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()[:500]
        raise RuntimeError(f"CAD execution ({adapter_id}) failed: {err_msg}")
    if out_stl.is_symlink():
        raise ValueError(f"CAD execution ({adapter_id}) produced a symlinked output file; rejected.")
    safe_out_stl = ensure_within_dir(work_dir, out_stl)

    result: Dict[str, Any] = {
        "ok": True,
        "adapter": adapter_id,
        "source_path": str(src_path),
        "output_stl": str(safe_out_stl),
        "size_bytes": int(safe_out_stl.stat().st_size),
        "stdout": (proc.stdout or "")[-400:],
        "stderr": (proc.stderr or "")[-400:],
    }
    if adapter_id == "solidcraft":
        for key, candidate in (
            ("output_3mf", work_dir / "rebuilt_cad_mm.3mf"),
            ("output_step", work_dir / "rebuilt_cad_mm.step"),
            ("output_sc", work_dir / "rebuilt_cad_mm.sc"),
        ):
            if candidate.is_symlink():
                raise ValueError(f"CAD execution ({adapter_id}) produced a symlinked output file ({candidate.name}); rejected.")
            if candidate.is_file() and candidate.stat().st_size > 0:
                result[key] = str(ensure_within_dir(work_dir, candidate))
    return result
