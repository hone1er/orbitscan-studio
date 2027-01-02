# SPDX-License-Identifier: AGPL-3.0-or-later
"""Studio-hosted AI Advisor Proxy for local OrbitScan HTTP extensions.

Lets loopback extensions request structured advice from the user's configured OrbitScan
Studio agent (T3 Code, Claude Code, OpenCode, or saved Cloud/Local provider credentials)
using short-lived, call-capped, loopback-only tokens — without ever exposing raw API keys
to third-party extensions.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from backend import cad_agent
from backend.cad_adapters import is_cad_code_exec_enabled
from backend.process_launcher import aterminate_process_group, create_async_proc

ROOT_DIR = Path(__file__).resolve().parent.parent

ADVISOR_TOKEN_HEADER = "X-OrbitScan-Advisor-Token"
ADVISOR_TOKEN_TTL_S = 420.0  # Print Prep slices several poses before it asks
ADVISOR_TOKEN_MAX_CALLS = 3
MAX_ACTIVE_ADVISOR_TOKENS = 128

PRINTER_TOKEN_HEADER = "X-OrbitScan-Printer-Token"
PRINTER_TOKEN_TTL_S = 600.0
PRINTER_TOKEN_MAX_CALLS = 4
MAX_ACTIVE_PRINTER_TOKENS = 64

MAX_PROMPT_CHARS = 24_000
MAX_SYSTEM_PROMPT_CHARS = 16_000
MAX_ADVISOR_IMAGES = 4
MAX_ADVISOR_IMAGE_BYTES = 2 * 1024 * 1024
MAX_ADVISOR_WORKSPACE_FILES = 8
MAX_ADVISOR_WORKSPACE_BYTES = 25 * 1024 * 1024
DEFAULT_ADVISOR_TIMEOUT_S = 90.0
MIN_ADVISOR_TIMEOUT_S = 10.0
MAX_ADVISOR_TIMEOUT_S = 180.0
_ALLOWED_WORKSPACE_EXTS = frozenset({".stl", ".3mf", ".obj", ".md", ".json", ".txt", ".png", ".jpg", ".jpeg"})
_SAFE_WORKSPACE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,96}$")

VALID_AGENT_MODES = frozenset({"inherit_studio", "custom_override", "deterministic_only"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_TOKENS_LOCK = threading.Lock()
_ADVISOR_TOKENS: Dict[str, Dict[str, Any]] = {}
_PRINTER_TOKENS: Dict[str, Dict[str, Any]] = {}


def is_loopback_url(raw_url: str) -> bool:
    """Return True iff `raw_url` is an http(s) URL pointing strictly at a loopback host."""
    try:
        parsed = urllib.parse.urlparse(str(raw_url or "").strip())
    except ValueError:
        return False
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def _resolve_studio_loopback_origin() -> str:
    """Resolve OrbitScan Studio's own loopback origin for extension advisor callbacks."""
    env_url = os.environ.get("ORBITSCAN_STUDIO_URL", "").strip()
    if env_url:
        if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in env_url):
            raise ValueError("ORBITSCAN_STUDIO_URL must not contain whitespace or control characters")
        parsed = urllib.parse.urlparse(env_url)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            raise ValueError("ORBITSCAN_STUDIO_URL must use http:// or https://")
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise ValueError("ORBITSCAN_STUDIO_URL must not contain userinfo credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("ORBITSCAN_STUDIO_URL must not contain query parameters or fragments")
        if parsed.path not in ("", "/"):
            raise ValueError("ORBITSCAN_STUDIO_URL must be a base origin without a sub-path")
        host = (parsed.hostname or "").strip().lower()
        if host not in _LOOPBACK_HOSTS:
            raise ValueError("ORBITSCAN_STUDIO_URL must point to a loopback host (127.0.0.1, localhost, ::1)")
        port = parsed.port
        host_part = f"[{host}]" if ":" in host else host
        return f"{scheme}://{host_part}{f':{port}' if port is not None else ''}"

    disable_tls = os.environ.get("ORBITSCAN_DISABLE_TLS", "").strip() == "1"
    cert_path = ROOT_DIR / ".certs" / "orbitscan.crt"
    scheme = "https" if (not disable_tls and cert_path.is_file()) else "http"
    try:
        port = int(os.environ.get("ORBITSCAN_PORT", "8443"))
    except ValueError:
        port = 8443
    if not (1 <= port <= 65535):
        port = 8443
    return f"{scheme}://127.0.0.1:{port}"


def _provider_is_ready(cfg: Dict[str, Any], provider_id: str) -> bool:
    spec = cad_agent.PROVIDER_SPECS.get(provider_id)
    if spec is None:
        return False
    if provider_id == "claude_code":
        return cad_agent._find_claude_bin() is not None
    if provider_id == "opencode":
        return cad_agent._find_opencode_bin() is not None
    if provider_id == "t3_code":
        return cad_agent._find_t3_bin() is not None
    if spec.kind == "external":
        return False
    if spec.kind == "local":
        return True
    api_key, base_url = cad_agent._resolve_provider_saved_credential(cfg, provider_id)
    return bool(api_key and base_url)


def get_studio_agent_summary() -> Dict[str, Any]:
    """Return a strictly secret-free summary of Studio's active AI agent and configured providers."""
    cfg = cad_agent._load_raw_config()
    active_provider = str(cfg.get("ai_provider") or "").strip().lower()
    active_spec = cad_agent.PROVIDER_SPECS.get(active_provider)
    active_model = str(cfg.get("model") or (active_spec.default_model if active_spec else "")).strip()

    available: List[Dict[str, Any]] = []
    recent_map = cfg.get("recent_models") if isinstance(cfg.get("recent_models"), dict) else {}
    for pid, spec in cad_agent.PROVIDER_SPECS.items():
        if spec.kind == "external":
            continue
        raw_recent = recent_map.get(pid)
        recent_models = (
            [str(m).strip() for m in raw_recent if isinstance(m, str) and m.strip()][:8]
            if isinstance(raw_recent, list)
            else []
        )
        available.append(
            {
                "id": pid,
                "name": spec.name,
                "kind": spec.kind,
                "default_model": spec.default_model,
                "models": list(spec.models),
                "recent_models": recent_models,
                "requires_api_key": bool(spec.requires_api_key),
                "supports_live_discovery": pid in cad_agent.LIVE_DISCOVERY_PROVIDERS,
                "needs_local_exec": spec.kind == "harness",
                "ready": _provider_is_ready(cfg, pid),
            }
        )

    return {
        "ai_provider": active_provider,
        "provider_name": active_spec.name if active_spec else (active_provider or "Not configured"),
        "model": active_model,
        "local_exec_enabled": is_cad_code_exec_enabled(),
        "available_providers": available,
    }


def _prune_expired_tokens_locked(now_m: float) -> None:
    expired = [tok for tok, rec in _ADVISOR_TOKENS.items() if float(rec.get("expires_at") or 0.0) <= now_m]
    for tok in expired:
        _ADVISOR_TOKENS.pop(tok, None)


def _resolve_effective_target(
    cfg: Dict[str, Any],
    *,
    agent_mode: str,
    provider_override: str,
    model_override: str,
) -> Tuple[str, str]:
    if agent_mode == "custom_override" and provider_override:
        eff_provider = provider_override
        spec = cad_agent.PROVIDER_SPECS.get(eff_provider)
        eff_model = model_override or (spec.default_model if spec else "")
        return eff_provider, eff_model

    eff_provider = str(cfg.get("ai_provider") or "").strip().lower()
    spec = cad_agent.PROVIDER_SPECS.get(eff_provider)
    if agent_mode == "custom_override" and model_override:
        return eff_provider, model_override
    eff_model = str(cfg.get("model") or (spec.default_model if spec else "")).strip()
    return eff_provider, eff_model


def mint_advisor_token(
    *,
    ext_id: str,
    agent_mode: str,
    provider_override: str = "",
    model_override: str = "",
) -> Optional[Dict[str, Any]]:
    """Mint a short-lived, call-capped loopback advisor grant for a single extension run."""
    mode = str(agent_mode or "").strip().lower()
    if mode not in VALID_AGENT_MODES or mode == "deterministic_only":
        return None

    clean_prov = str(provider_override or "").strip().lower()
    if clean_prov and clean_prov not in cad_agent.PROVIDER_SPECS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown ai_provider override '{clean_prov}'.",
        )
    raw_model = str(model_override or "").strip()
    clean_model = cad_agent._sanitize_model_id(raw_model) if raw_model else ""
    if raw_model and (not clean_model or clean_model.startswith("-")):
        raise HTTPException(status_code=400, detail="Invalid ai_model override.")

    cfg = cad_agent._load_raw_config()
    eff_provider, eff_model = _resolve_effective_target(
        cfg,
        agent_mode=mode,
        provider_override=clean_prov,
        model_override=clean_model,
    )
    origin = _resolve_studio_loopback_origin()
    tok = secrets.token_urlsafe(32)
    now_m = time.monotonic()

    with _TOKENS_LOCK:
        _prune_expired_tokens_locked(now_m)
        while len(_ADVISOR_TOKENS) >= MAX_ACTIVE_ADVISOR_TOKENS:
            oldest_key = min(
                _ADVISOR_TOKENS,
                key=lambda k: float(_ADVISOR_TOKENS[k].get("expires_at") or 0.0),
            )
            _ADVISOR_TOKENS.pop(oldest_key, None)
        _ADVISOR_TOKENS[tok] = {
            "ext_id": str(ext_id or "").strip().lower(),
            "agent_mode": mode,
            "provider_override": clean_prov,
            "model_override": clean_model,
            "expires_at": now_m + ADVISOR_TOKEN_TTL_S,
            "calls_used": 0,
            "max_calls": ADVISOR_TOKEN_MAX_CALLS,
        }

    return {
        "endpoint": f"{origin}/api/extensions/internal/agent-advise",
        "token": tok,
        "agent_mode": mode,
        "effective_provider": eff_provider,
        "effective_model": eff_model,
        "expires_in_s": int(ADVISOR_TOKEN_TTL_S),
    }


def _find_token_locked(raw_token: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    candidate = str(raw_token or "").strip()
    if not candidate:
        return None
    matched_key: Optional[str] = None
    for stored_tok in list(_ADVISOR_TOKENS.keys()):
        if hmac.compare_digest(stored_tok, candidate):
            matched_key = stored_tok
    if matched_key is None:
        return None
    return matched_key, _ADVISOR_TOKENS[matched_key]


def peek_advisor_token(raw_token: str) -> bool:
    """Return True if `raw_token` matches an active, unexpired grant (quota enforced in consume)."""
    now_m = time.monotonic()
    with _TOKENS_LOCK:
        _prune_expired_tokens_locked(now_m)
        return _find_token_locked(raw_token) is not None


def consume_advisor_token(raw_token: str) -> Dict[str, Any]:
    """Validate and consume one call from a scoped extension advisor token."""
    now_m = time.monotonic()
    with _TOKENS_LOCK:
        _prune_expired_tokens_locked(now_m)
        found = _find_token_locked(raw_token)
        if found is None:
            raise HTTPException(status_code=401, detail="Invalid or expired extension advisor token.")
        _, rec = found
        used = int(rec.get("calls_used") or 0)
        cap = int(rec.get("max_calls") or ADVISOR_TOKEN_MAX_CALLS)
        if used >= cap:
            raise HTTPException(status_code=429, detail="Extension advisor token call quota exhausted.")
        rec["calls_used"] = used + 1
        return dict(rec)


def _prune_expired_printer_tokens_locked(now_m: float) -> None:
    expired = [tok for tok, rec in _PRINTER_TOKENS.items() if float(rec.get("expires_at") or 0.0) <= now_m]
    for tok in expired:
        _PRINTER_TOKENS.pop(tok, None)


def _find_printer_token_locked(raw_token: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    candidate = str(raw_token or "").strip()
    if not candidate:
        return None
    matched_key: Optional[str] = None
    for stored_tok in list(_PRINTER_TOKENS.keys()):
        if hmac.compare_digest(stored_tok, candidate):
            matched_key = stored_tok
    if matched_key is None:
        return None
    return matched_key, _PRINTER_TOKENS[matched_key]


def mint_printer_dispatch_token(ext_id: str, *, session_id: str = "") -> Dict[str, Any]:
    """Mint a short-lived, call-capped loopback printer-dispatch relay token."""
    origin = _resolve_studio_loopback_origin()
    tok = secrets.token_urlsafe(32)
    now_m = time.monotonic()
    with _TOKENS_LOCK:
        _prune_expired_printer_tokens_locked(now_m)
        while len(_PRINTER_TOKENS) >= MAX_ACTIVE_PRINTER_TOKENS:
            oldest_key = min(
                _PRINTER_TOKENS,
                key=lambda k: float(_PRINTER_TOKENS[k].get("expires_at") or 0.0),
            )
            _PRINTER_TOKENS.pop(oldest_key, None)
        _PRINTER_TOKENS[tok] = {
            "ext_id": str(ext_id or "").strip().lower(),
            "session_id": str(session_id or "").strip(),
            "expires_at": now_m + PRINTER_TOKEN_TTL_S,
            "calls_used": 0,
            "max_calls": PRINTER_TOKEN_MAX_CALLS,
        }
    return {
        "endpoint": f"{origin}/api/extensions/internal/printer-dispatch",
        "token": tok,
        "expires_in_s": int(PRINTER_TOKEN_TTL_S),
    }


def peek_printer_dispatch_token(raw_token: str) -> bool:
    """Return True if `raw_token` matches an active, unexpired printer-dispatch grant."""
    now_m = time.monotonic()
    with _TOKENS_LOCK:
        _prune_expired_printer_tokens_locked(now_m)
        return _find_printer_token_locked(raw_token) is not None


def consume_printer_dispatch_token(raw_token: str) -> Dict[str, Any]:
    """Validate and consume one call from a scoped extension printer-dispatch token."""
    now_m = time.monotonic()
    with _TOKENS_LOCK:
        _prune_expired_printer_tokens_locked(now_m)
        found = _find_printer_token_locked(raw_token)
        if found is None:
            raise HTTPException(status_code=401, detail="Invalid or expired extension printer-dispatch token.")
        _, rec = found
        used = int(rec.get("calls_used") or 0)
        cap = int(rec.get("max_calls") or PRINTER_TOKEN_MAX_CALLS)
        if used >= cap:
            raise HTTPException(status_code=429, detail="Extension printer-dispatch token call quota exhausted.")
        rec["calls_used"] = used + 1
        return dict(rec)


def _decode_advisor_images(raw_images: Any, tmp_dir: Path) -> List[Path]:
    if not raw_images:
        return []
    if not isinstance(raw_images, list):
        raise HTTPException(status_code=400, detail="images must be a list of base64 image entries")
    paths: List[Path] = []
    for idx, item in enumerate(raw_images[:MAX_ADVISOR_IMAGES]):
        raw_b64 = item.get("base64") if isinstance(item, dict) else item
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            continue
        clean = raw_b64.strip()
        if clean.startswith("data:"):
            _, comma, clean = clean.partition(",")
            if not comma:
                raise HTTPException(status_code=400, detail="Malformed image data URL")
        if len(clean) > 4 * (MAX_ADVISOR_IMAGE_BYTES // 3 + 2):
            raise HTTPException(status_code=413, detail="Advisor image exceeds 2 MiB limit.")
        try:
            blob = base64.b64decode(clean, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 advisor image") from exc
        if len(blob) > MAX_ADVISOR_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Advisor image exceeds 2 MiB limit.")
        if blob.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif blob.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        else:
            raise HTTPException(status_code=400, detail="Advisor images must be valid PNG or JPEG.")
        out_path = tmp_dir / f"advisor_img_{idx}{ext}"
        out_path.write_bytes(blob)
        paths.append(out_path)
    return paths


def _extract_harness_stdout_text(raw_stdout: str) -> str:
    txt = str(raw_stdout or "").strip()
    if not txt:
        return ""
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            # `t3 thread start --wait --json` prints {threadId, runId, status, reply, error, output?}.
            if isinstance(parsed.get("output"), dict):
                return json.dumps(parsed["output"])
            for key in ("reply", "text", "response", "result", "message", "output", "assistant"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
            if "threadId" in parsed:
                return ""
    except json.JSONDecodeError:
        pass
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    collected: List[str] = []
    for ln in lines:
        if ln.startswith("{") and ln.endswith("}"):
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                if isinstance(obj.get("text"), str) and obj["text"].strip():
                    collected.append(obj["text"].strip())
                elif isinstance(obj.get("part"), dict) and isinstance(obj["part"].get("text"), str):
                    collected.append(obj["part"]["text"].strip())
    if collected:
        return "\n".join(collected)
    return txt


def _stage_advisor_workspace_files(raw_files: Any, tmp_dir: Path) -> List[Path]:
    """Validate and stage safe extension workspace files (STL/SKILL.md/JSON/PNG) inside `tmp_dir`."""
    if not raw_files:
        return []
    if not isinstance(raw_files, list):
        raise HTTPException(status_code=400, detail="workspace_files must be a list of file objects.")
    if len(raw_files) > MAX_ADVISOR_WORKSPACE_FILES:
        raise HTTPException(
            status_code=413,
            detail=f"workspace_files exceeds maximum count ({MAX_ADVISOR_WORKSPACE_FILES}).",
        )
    resolved_base = tmp_dir.resolve()
    staged: List[Path] = []
    seen_names: set[str] = set()
    total_bytes = 0
    for item in raw_files:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail="Each workspace_files entry must be an object.")
        raw_name = str(item.get("name") or "").strip()
        if (
            not raw_name
            or "/" in raw_name
            or "\\" in raw_name
            or ".." in raw_name
            or raw_name.startswith(".")
            or "\x00" in raw_name
            or not _SAFE_WORKSPACE_NAME_RE.match(raw_name)
        ):
            raise HTTPException(status_code=400, detail=f"Invalid workspace filename '{raw_name[:40]}'.")
        ext = Path(raw_name).suffix.lower()
        if ext not in _ALLOWED_WORKSPACE_EXTS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported workspace file extension '{ext or '(none)'}'.",
            )
        if raw_name in seen_names:
            continue
        raw_b64 = item.get("base64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise HTTPException(status_code=400, detail=f"Missing base64 content for '{raw_name}'.")
        try:
            blob = base64.b64decode(raw_b64.strip(), validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid base64 content for '{raw_name}'.") from exc
        total_bytes += len(blob)
        if total_bytes > MAX_ADVISOR_WORKSPACE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"workspace_files exceeds {MAX_ADVISOR_WORKSPACE_BYTES // (1024 * 1024)} MiB total limit.",
            )
        out_path = (resolved_base / raw_name).resolve()
        if not out_path.is_relative_to(resolved_base) or out_path.is_symlink():
            raise HTTPException(status_code=400, detail=f"Unsafe workspace destination for '{raw_name}'.")
        out_path.write_bytes(blob)
        seen_names.add(raw_name)
        staged.append(out_path)
    return staged


def _resolve_advisor_temp_parent() -> Optional[Path]:
    """Keep advisor temp workspaces under `SCANS_DIR/_advisor_tmp` (within the T3 project root)."""
    scans_dir = getattr(cad_agent, "SCANS_DIR", None)
    if not isinstance(scans_dir, Path) or not scans_dir.is_dir() or scans_dir.is_symlink():
        return None
    adv_dir = scans_dir / "_advisor_tmp"
    if adv_dir.is_symlink():
        return None
    try:
        adv_dir.mkdir(parents=True, exist_ok=True)
        if not adv_dir.resolve().is_relative_to(scans_dir.resolve()):
            return None
        return adv_dir
    except OSError:
        return None


def _format_staged_files_prefix(files_list: List[Path], *, relative_to: Optional[Path] = None) -> str:
    if not files_list:
        return ""
    if relative_to is None:
        names = ", ".join(p.name for p in files_list)
        return f"Staged workspace files in your current directory: {names}\n\n"
    root_res = relative_to.resolve()
    rels: List[str] = []
    for p in files_list:
        try:
            rels.append(p.resolve().relative_to(root_res).as_posix())
        except ValueError:
            rels.append(str(p))
    return f"Staged workspace files to inspect: {', '.join(rels)}\n\n"


async def _call_harness_single_shot(
    provider_id: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    timeout_s: float = DEFAULT_ADVISOR_TIMEOUT_S,
    workspace_dir: Optional[Path] = None,
    staged_files: Optional[List[Path]] = None,
) -> Tuple[bool, str, str]:
    """Run a single-shot local CLI harness advisor call (strictly gated on local exec consent)."""
    if not is_cad_code_exec_enabled():
        return (
            False,
            "",
            "Local agent execution is off in Studio settings; enable 1-Click Local Agent Execution "
            "or pick a direct API / Ollama override.",
        )

    files_list = list(staged_files or [])
    base_prompt = f"{system_prompt}\n\n{user_prompt}".strip() if system_prompt else user_prompt.strip()

    async def _run_in_dir(tmp_dir: str) -> Tuple[bool, str, str]:
        env: Optional[Dict[str, str]] = None
        proc_cwd = tmp_dir
        if provider_id == "claude_code":
            combined_prompt = f"{_format_staged_files_prefix(files_list)}{base_prompt}".strip()
            cli_bin = cad_agent._find_claude_bin()
            if not cli_bin:
                return False, "", "Claude Code CLI ('claude') not found on this host."
            cmd = [cli_bin, "-p", "--output-format", "text"]
            if files_list:
                cmd.extend(["--tools", "Read,Glob,Grep", "--add-dir", tmp_dir])
            else:
                cmd.extend(["--tools", ""])
            m_arg = cad_agent._claude_cli_model_arg(model)
            if m_arg:
                cmd.extend(["--model", m_arg])
            cmd.extend(["--", combined_prompt])
        elif provider_id == "opencode":
            combined_prompt = f"{_format_staged_files_prefix(files_list)}{base_prompt}".strip()
            cli_bin = cad_agent._find_opencode_bin()
            if not cli_bin:
                return False, "", "OpenCode CLI ('opencode') not found on this host."
            cmd = [cli_bin, "run", "--standalone", "--format", "json"]
            m_arg = cad_agent._safe_cli_model_arg(model)
            if m_arg:
                cmd.extend(["-m", m_arg])
            cmd.extend(["--", combined_prompt])
        elif provider_id == "t3_code":
            project_dir = Path(cad_agent.ROOT_DIR)
            proc_cwd = str(project_dir)
            combined_prompt = (
                f"{_format_staged_files_prefix(files_list, relative_to=project_dir)}{base_prompt}".strip()
            )
            cli_bin = cad_agent._find_t3_bin()
            if not cli_bin:
                return False, "", "T3 Code CLI ('t3') not found on this host."
            prov, model_slug = cad_agent._parse_t3_model(model)
            cmd = [cli_bin, "thread", "start"]
            if prov and model_slug:
                cmd.extend(["--provider", prov, "--model", model_slug])
            elif model_slug:
                cmd.extend(["--model", model_slug])
            cmd.extend(["--title", "OrbitScan Extension Advisor", "--wait", "--json", "--", proc_cwd, combined_prompt])
            env = cad_agent._t3_subprocess_env()
        else:
            return False, "", f"Unsupported harness provider '{provider_id}'."

        proc = await create_async_proc(
            cmd,
            cwd=proc_cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=(os.name == "posix"),
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            await aterminate_process_group(proc)
            return False, "", f"{provider_id} advisor call timed out after {int(timeout_s)}s."

        stdout_s = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_s = stderr_b.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            err_clean = cad_agent._redact_secrets(stderr_s[:240] or f"exit code {proc.returncode}")
            return False, "", f"{provider_id} advisor failed: {err_clean}"

        text = _extract_harness_stdout_text(stdout_s)
        if not text:
            return False, "", f"{provider_id} advisor returned empty output."
        return True, text, ""

    if workspace_dir is not None:
        return await _run_in_dir(str(workspace_dir))
    with tempfile.TemporaryDirectory(prefix="orbitscan_ext_advise_") as tmp_dir:
        return await _run_in_dir(tmp_dir)


async def run_extension_advisor_prompt(
    grant: Dict[str, Any],
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Execute one scoped advisor prompt using Studio's active agent or the step's override."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Advisor request payload must be a JSON object.")

    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt is required.")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise HTTPException(status_code=413, detail=f"prompt exceeds {MAX_PROMPT_CHARS} character limit.")

    system_prompt = str(payload.get("system_prompt") or "").strip()
    if len(system_prompt) > MAX_SYSTEM_PROMPT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"system_prompt exceeds {MAX_SYSTEM_PROMPT_CHARS} character limit.",
        )
    if not system_prompt:
        system_prompt = (
            "You are a concise manufacturing and 3D-printing advisor for OrbitScan Studio. "
            "Respond only with the requested structured JSON or plain technical guidance."
        )

    cfg = cad_agent._load_raw_config()
    eff_provider, eff_model = _resolve_effective_target(
        cfg,
        agent_mode=str(grant.get("agent_mode") or "inherit_studio"),
        provider_override=str(grant.get("provider_override") or ""),
        model_override=str(grant.get("model_override") or ""),
    )
    spec = cad_agent.PROVIDER_SPECS.get(eff_provider)
    if spec is None:
        return {
            "ok": True,
            "used": False,
            "provider": eff_provider,
            "model": eff_model,
            "text": "",
            "reason": f"Configured provider '{eff_provider or 'none'}' is not recognized by Studio.",
        }

    raw_timeout = payload.get("timeout_s")
    eff_timeout_s = DEFAULT_ADVISOR_TIMEOUT_S
    if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool):
        eff_timeout_s = max(MIN_ADVISOR_TIMEOUT_S, min(MAX_ADVISOR_TIMEOUT_S, float(raw_timeout)))

    with tempfile.TemporaryDirectory(prefix="orbitscan_ext_imgs_", dir=_resolve_advisor_temp_parent()) as img_tmp:
        ws_dir = Path(img_tmp)
        image_paths = _decode_advisor_images(payload.get("images"), ws_dir)
        staged_files = _stage_advisor_workspace_files(payload.get("workspace_files"), ws_dir)
        staged_names = [p.name for p in staged_files]
        try:
            if spec.kind in ("cloud", "local"):
                api_key, base_url = cad_agent._resolve_provider_saved_credential(cfg, eff_provider)
                if spec.requires_api_key and not api_key:
                    return {
                        "ok": True,
                        "used": False,
                        "provider": eff_provider,
                        "model": eff_model,
                        "text": "",
                        "staged_files": staged_names,
                        "reason": f"No saved API key for '{eff_provider}' in Studio Settings.",
                    }
                if not base_url:
                    return {
                        "ok": True,
                        "used": False,
                        "provider": eff_provider,
                        "model": eff_model,
                        "text": "",
                        "staged_files": staged_names,
                        "reason": f"No valid base URL configured for '{eff_provider}' in Studio Settings.",
                    }
                text = await asyncio.wait_for(
                    cad_agent._call_ai_provider_for_cad_script(
                        provider_id=eff_provider,
                        model=eff_model,
                        base_url=base_url,
                        api_key=api_key,
                        system_prompt=system_prompt,
                        user_prompt=prompt,
                        image_paths=image_paths or None,
                        brief_thinking=True,
                        json_answer=True,
                    ),
                    timeout=eff_timeout_s,
                )
                clean_text = str(text or "").strip()
                return {
                    "ok": True,
                    "used": bool(clean_text),
                    "provider": eff_provider,
                    "model": eff_model,
                    "text": clean_text,
                    "staged_files": staged_names,
                    "reason": "" if clean_text else "Provider returned empty response.",
                }

            if spec.kind == "harness":
                used, text, err = await _call_harness_single_shot(
                    eff_provider,
                    eff_model,
                    system_prompt,
                    prompt,
                    timeout_s=eff_timeout_s,
                    workspace_dir=ws_dir,
                    staged_files=[*staged_files, *image_paths],
                )
                return {
                    "ok": True,
                    "used": used,
                    "provider": eff_provider,
                    "model": eff_model,
                    "text": text,
                    "staged_files": staged_names,
                    "reason": err,
                }

            return {
                "ok": True,
                "used": False,
                "provider": eff_provider,
                "model": eff_model,
                "text": "",
                "staged_files": staged_names,
                "reason": (
                    f"Provider '{eff_provider}' is an external MCP agent; synchronous extension advisor "
                    "calls require a direct cloud/local provider or enabled CLI harness override."
                ),
            }
        except asyncio.TimeoutError:
            return {
                "ok": True,
                "used": False,
                "provider": eff_provider,
                "model": eff_model,
                "text": "",
                "staged_files": staged_names,
                "reason": f"Advisor request timed out after {int(eff_timeout_s)}s.",
            }
        except Exception as exc:
            err_msg = cad_agent._redact_secrets(str(exc)[:240] or type(exc).__name__)
            return {
                "ok": True,
                "used": False,
                "provider": eff_provider,
                "model": eff_model,
                "text": "",
                "reason": f"Advisor unavailable: {err_msg}",
            }
