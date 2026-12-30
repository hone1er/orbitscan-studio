# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan CAD Agent — AI provider specifications, URL/CLI helpers, photo consent, and direct provider calls."""

from __future__ import annotations

import base64
import io
import json
import math
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx

from backend.cad_adapters import (
    ADAPTER_SPECS,
    ALLOWED_HTTP_CAD_SETTINGS_KEYS,
    adapter_supports_direct_script,
    ai_rig_control_source,
    cad_code_exec_source,
    is_ai_rig_control_enabled,
    is_cad_code_exec_enabled,
)
from backend.http_client import build_hardened_async_client, validate_google_gemini_url
from backend.security import ensure_within_dir, validate_outbound_url

from backend.cad_agent.store import (
    SCANS_DIR,
    _ASCII_CTRL_RE,
    _MAX_IMAGE_FILE_BYTES,
    _MAX_RECENT_MODELS_PER_PROVIDER,
    _MAX_TOTAL_IMAGE_ATTACHMENT_BYTES,
)
from backend.cad_agent.diagnostics import (
    _detect_usage_limit,
    _extract_http_error_snippet,
    _raise_for_ai_response_status,
    _record_provider_call_usage,
)

OLLAMA_FIXED_URL = "http://127.0.0.1:11434"

LMSTUDIO_FIXED_URL = "http://127.0.0.1:1234/v1"

LLAMACPP_FIXED_URL = "http://127.0.0.1:8000/v1"

LIVE_DISCOVERY_PROVIDERS = frozenset({
    "claude_code",
    "t3_code",
    "opencode",
    "ollama",
    "lmstudio",
    "llamacpp_vllm",
    "openai",
    "anthropic",
    "google_gemini",
    "openrouter",
    "custom_openai",
})

ROLLING_ALIAS_PROVIDERS = frozenset({"claude_code"})


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    name: str
    kind: str  # "cloud" | "local" | "external" | "harness"
    default_model: str
    default_base_url: str
    requires_api_key: bool
    models: Tuple[str, ...]

PROVIDER_SPECS: Dict[str, ProviderSpec] = {
    "claude_code": ProviderSpec(
        id="claude_code",
        name="Claude Code CLI (Direct)",
        kind="harness",
        default_model="sonnet",
        default_base_url="",
        requires_api_key=False,
        models=("sonnet", "opus", "haiku", "default"),
    ),
    "opencode": ProviderSpec(
        id="opencode",
        name="OpenCode CLI (Direct)",
        kind="harness",
        default_model="opencode/big-pickle",
        default_base_url="",
        requires_api_key=False,
        models=(
            "opencode/big-pickle",
            "opencode/deepseek-v4.1-flash-free",
            "opencode/nemotron-3.5-super-vl-free",
        ),
    ),
    "t3_code": ProviderSpec(
        id="t3_code",
        name="T3 Code Harness (Antigravity / Claude / OpenCode / Codex)",
        kind="harness",
        default_model="antigravity:gemini-4-neon",
        default_base_url="",
        requires_api_key=False,
        models=(
            "antigravity:gemini-4-neon",
            "antigravity:claude-opus-5-5",
            "antigravity:gemini-4-carbon",
            "claudeAgent:claude-opus-5-6",
            "claudeAgent:claude-sonnet-5-6",
            "claudeAgent:claude-opus-5-5",
            "claudeAgent:claude-sonnet-5-5",
            "opencode:opencode/big-pickle",
            "opencode:opencode/deepseek-v4.1-flash-free",
        ),
    ),
    "external_agent": ProviderSpec(
        id="external_agent",
        name="External MCP Agent (Generic MCP · Cursor / Windsurf / Codex)",
        kind="external",
        default_model="external-mcp-agent",
        default_base_url="",
        requires_api_key=False,
        models=("external-mcp-agent",),
    ),
    "ollama": ProviderSpec(
        id="ollama",
        name="Ollama (Local)",
        kind="local",
        default_model="qwen2.5-coder:14b",
        default_base_url=OLLAMA_FIXED_URL,
        requires_api_key=False,
        models=("qwen2.5-coder:14b", "qwen3:14b", "llama3.3:latest", "deepseek-r1:14b"),
    ),
    "lmstudio": ProviderSpec(
        id="lmstudio",
        name="LM Studio (Local)",
        kind="local",
        default_model="local-model",
        default_base_url=LMSTUDIO_FIXED_URL,
        requires_api_key=False,
        models=("local-model",),
    ),
    "llamacpp_vllm": ProviderSpec(
        id="llamacpp_vllm",
        name="llama.cpp / vLLM (Local OpenAI API)",
        kind="local",
        default_model="local-model",
        default_base_url="http://127.0.0.1:8000/v1",
        requires_api_key=False,
        models=("local-model",),
    ),
    "openai": ProviderSpec(
        id="openai",
        name="OpenAI (Cloud)",
        kind="cloud",
        default_model="gpt-4o",
        default_base_url="https://api.openai.com/v1",
        requires_api_key=True,
        models=("gpt-4o", "gpt-4.1", "o4-mini"),
    ),
    "anthropic": ProviderSpec(
        id="anthropic",
        name="Anthropic Claude (Cloud)",
        kind="cloud",
        default_model="claude-sonnet-5-6",
        default_base_url="https://api.anthropic.com",
        requires_api_key=True,
        models=(
            "claude-sonnet-5-6",
            "claude-opus-5-6",
            "claude-haiku-5-5",
            "claude-sonnet-4-6",
            "claude-opus-4-6",
            "claude-haiku-4-5",
        ),
    ),
    "google_gemini": ProviderSpec(
        id="google_gemini",
        name="Google Gemini (Cloud)",
        kind="cloud",
        default_model="gemini-4-neon",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        requires_api_key=True,
        models=("gemini-4-neon", "gemini-4-carbon", "gemini-2.5-pro", "gemini-2.5-flash"),
    ),
    "openrouter": ProviderSpec(
        id="openrouter",
        name="OpenRouter (Cloud)",
        kind="cloud",
        default_model="anthropic/claude-sonnet-4.6",
        default_base_url="https://openrouter.ai/api/v1",
        requires_api_key=True,
        models=("anthropic/claude-sonnet-4.6", "openai/gpt-4o", "google/gemini-4-neon", "google/gemini-2.5-pro", "qwen/qwen3-coder"),
    ),
    "custom_openai": ProviderSpec(
        id="custom_openai",
        name="Custom OpenAI-Compatible (Cloud HTTPS)",
        kind="cloud",
        default_model="gpt-4o",
        default_base_url="https://api.openai.com/v1",
        requires_api_key=True,
        models=("gpt-4o",),
    ),
}


def _mask_api_key(raw_key: Optional[str]) -> Tuple[bool, str]:
    clean = str(raw_key or "").strip()
    if not clean:
        return False, ""
    if len(clean) >= 8:
        return True, f"...{clean[-4:]}"
    return True, "****"


def _validate_provider_url(provider_id: str, raw_url: str) -> str:
    spec = PROVIDER_SPECS.get(provider_id)
    if spec is None:
        raise ValueError(f"Unknown ai_provider '{provider_id}'")
    url = str(raw_url or "").strip().rstrip("/")
    if spec.kind in ("external", "harness"):
        return ""
    if not url:
        return spec.default_base_url
    if spec.kind == "cloud":
        if provider_id == "google_gemini":
            return validate_google_gemini_url(url, allow_v1=True)
        valid = validate_outbound_url(url, allow_loopback=False).rstrip("/")
        parsed = urllib.parse.urlparse(valid)
        if parsed.scheme.lower() != "https":
            raise ValueError("Cloud AI provider base_url must use https://")
        return valid
    return validate_outbound_url(url, allow_loopback=True).rstrip("/")

_T3_ALLOWED_ENV_KEYS = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "T3CODE_HOME")


def _find_t3_bin() -> Optional[str]:
    """Locate the local T3 Code CLI (`t3`) binary (never configurable via HTTP)."""
    env_bin = os.environ.get("ORBITSCAN_T3_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file() and os.access(str(p), os.X_OK):
            return str(p)
        return shutil.which(env_bin)
    found = shutil.which("t3")
    if found:
        return found
    for cand in (Path.home() / ".local" / "bin" / "t3", Path.home() / ".t3" / "bin" / "t3"):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _find_claude_bin() -> Optional[str]:
    """Locate the local Claude Code CLI (`claude`) binary (never configurable via HTTP)."""
    env_bin = os.environ.get("ORBITSCAN_CLAUDE_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file() and os.access(str(p), os.X_OK):
            return str(p)
        return shutil.which(env_bin)
    found = shutil.which("claude")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "claude",
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _find_opencode_bin() -> Optional[str]:
    """Locate the local OpenCode CLI (`opencode`) binary (never configurable via HTTP)."""
    env_bin = os.environ.get("ORBITSCAN_OPENCODE_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file() and os.access(str(p), os.X_OK):
            return str(p)
        return shutil.which(env_bin)
    found = shutil.which("opencode")
    if found:
        return found
    for cand in (
        Path("/opt/homebrew/bin/opencode"),
        Path.home() / ".local" / "bin" / "opencode",
        Path("/usr/local/bin/opencode"),
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _find_ollama_bin() -> Optional[str]:
    found = shutil.which("ollama")
    if found:
        return found
    for cand in (Path("/opt/homebrew/bin/ollama"), Path("/usr/local/bin/ollama")):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _active_external_mcp_agent(max_age_s: float = 300.0) -> Optional[Dict[str, Any]]:
    """Read live external MCP client heartbeat from scans/_mcp_agent_bridge.json."""
    bridge_path = SCANS_DIR / "_mcp_agent_bridge.json"
    if not bridge_path.is_file():
        return None
    try:
        data = json.loads(bridge_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        now = time.time()
        last_epoch = float(data.get("last_seen_epoch") or 0.0)
        age = max(0.0, now - last_epoch)
        if age <= max_age_s and data.get("last_agent"):
            agents = data.get("agents") if isinstance(data.get("agents"), dict) else {}
            rec = agents.get(data["last_agent"]) if isinstance(agents.get(data["last_agent"]), dict) else {}
            return {
                "connected": True,
                "agent_name": str(data["last_agent"]),
                "version": str(rec.get("version") or ""),
                "last_seen_at": str(data.get("last_seen_at") or ""),
                "age_seconds": round(age, 1),
            }
    except Exception:
        pass
    return None


def _provider_adapter_compatibility(
    ai_provider: str,
    cad_adapter: str,
    cad_settings: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """Check whether `ai_provider` can actually drive `cad_adapter` (never fake a no-op run, R3 Item 1)."""
    p_spec = PROVIDER_SPECS.get(ai_provider)
    a_spec = ADAPTER_SPECS.get(cad_adapter)
    if p_spec is None or a_spec is None:
        return False, "Unknown provider or CAD adapter."
    if p_spec.kind in ("harness", "external"):
        return True, f"{p_spec.name} supports {a_spec.name} via MCP / CLI tools."
    # Direct chat-completion API or local model (ollama, lmstudio, openai, anthropic, gemini, etc.)
    if adapter_supports_direct_script(cad_adapter, cad_settings):
        return True, f"{p_spec.name} can generate & compile {a_spec.name} scripts directly."
    return (
        False,
        f"{p_spec.name} is a direct model API and cannot drive MCP-only adapter '{a_spec.name}'. "
        "Choose a scriptable CAD adapter (OpenSCAD, Build123d, FreeCAD, or local SolidCraft CLI), "
        "or switch AI Provider to Claude Code, OpenCode, T3 Code, or External MCP Agent.",
    )


def _sanitize_model_id(raw: Any) -> str:
    """Strip ASCII control chars, trim, and cap model ID length to 160 chars."""
    if not isinstance(raw, str):
        return ""
    return _ASCII_CTRL_RE.sub("", raw).strip()[:160]


def _safe_cli_model_arg(raw: Any) -> str:
    """Sanitize a model identifier for CLI flags, rejecting leading '-' to prevent flag injection."""
    clean = _sanitize_model_id(raw if isinstance(raw, str) else str(raw or ""))
    if not clean or clean.startswith("-"):
        return ""
    return clean


def _claude_cli_model_arg(raw: Any) -> str:
    """Return `--model` argument for Claude Code CLI, omitting it for rolling `'default'` or flag-like input."""
    clean = _safe_cli_model_arg(raw)
    if not clean or clean.lower() == "default":
        return ""
    return clean


def _sanitize_recent_models(raw: Any) -> Dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    clean: Dict[str, list[str]] = {}
    for k, vals in raw.items():
        pid = str(k or "").strip().lower()
        if pid not in PROVIDER_SPECS or not isinstance(vals, list):
            continue
        deduped: list[str] = []
        seen: set[str] = set()
        for v in vals:
            mid = _sanitize_model_id(v)
            if mid and mid not in seen:
                seen.add(mid)
                deduped.append(mid)
                if len(deduped) >= _MAX_RECENT_MODELS_PER_PROVIDER:
                    break
        if deduped:
            clean[pid] = deduped
    return clean


def _record_recent_model(cfg: Dict[str, Any], provider_id: str, model_id: str) -> Dict[str, list[str]]:
    recent = _sanitize_recent_models(cfg.get("recent_models"))
    pid = str(provider_id or "").strip().lower()
    mid = _sanitize_model_id(model_id)
    if pid in PROVIDER_SPECS and mid:
        existing = [m for m in recent.get(pid, []) if m != mid]
        recent[pid] = [mid, *existing][:_MAX_RECENT_MODELS_PER_PROVIDER]
    return recent


def _parse_t3_model(model: str) -> Tuple[Optional[str], str]:
    """Split 'provider:model' into (provider, model_slug) or (None, model).

    Treats '', 'auto', 'default', and 't3:default' (case-insensitive) as (None, '')
    so `t3 thread start` omits `--provider`/`--model` and uses T3 Code's project default.
    """
    clean = _sanitize_model_id(str(model or ""))
    if clean.lower() in ("", "auto", "default", "t3:default"):
        return None, ""
    if ":" in clean:
        prov, slug = clean.split(":", 1)
        p_clean = _safe_cli_model_arg(prov)
        s_clean = _safe_cli_model_arg(slug)
        if p_clean and s_clean:
            return p_clean, s_clean
        return None, s_clean or p_clean
    return None, _safe_cli_model_arg(clean)


def _t3_subprocess_env() -> Dict[str, str]:
    """Build a sanitized environment for `t3` CLI subprocesses.

    Preserves only safe runtime variables so `t3` can reach local `~/.t3/` state,
    while strictly stripping all `ORBITSCAN_*` and `*_API_KEY`, `*_TOKEN`, `*_SECRET` variables.
    """
    env: Dict[str, str] = {}
    for key in _T3_ALLOWED_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None and val != "":
            env[key] = val
    if "PATH" not in env:
        env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    if "LANG" not in env:
        env["LANG"] = "C.UTF-8"
    for k in list(env.keys()):
        ku = k.upper()
        if ku.startswith("ORBITSCAN_") or ku.endswith(("_API_KEY", "_TOKEN", "_SECRET")):
            env.pop(k, None)
    return env

ALLOWED_CONFIG_POST_KEYS = frozenset({
    "ai_provider",
    "model",
    "base_url",
    "api_key",
    "clear_api_key",
    "cad_adapter",
    "cad_settings",
    "allow_auto_fallback",
    "auto_fallback_allowlist",
    "auto_fallback_max_usd",
})

ALLOWED_RESUME_POST_KEYS = frozenset({"ai_provider", "model", "notes", "include_scan_photos"})

PROVIDER_TRUST_BOUNDARIES = ("local", "cloud", "host_cli")
_LOCAL_BOUNDARY_PROVIDERS = frozenset({"ollama", "lmstudio", "llamacpp_vllm"})
_HOST_CLI_BOUNDARY_PROVIDERS = frozenset({"claude_code", "opencode", "t3_code"})
_AUTO_FALLBACK_MAX_ALLOWLIST_ENTRIES = 8
_AUTO_FALLBACK_MAX_USD_CAP = 100.0
_AUTO_FALLBACK_MAX_ATTEMPTS = 1


def provider_trust_boundary(provider_id: str) -> str:
    """Classify a provider strictly into ``'local'``, ``'cloud'``, ``'host_cli'``, or ``'external'``."""
    pid = str(provider_id or "").strip().lower()
    if pid in _LOCAL_BOUNDARY_PROVIDERS:
        return "local"
    if pid in _HOST_CLI_BOUNDARY_PROVIDERS:
        return "host_cli"
    spec = PROVIDER_SPECS.get(pid)
    if spec is not None and spec.kind == "cloud":
        return "cloud"
    return "external"


def _sanitize_auto_fallback_allowlist(raw: Any, *, strict: bool = True) -> list[Dict[str, str]]:
    """Validate and normalize an ordered ``auto_fallback_allowlist`` of ``{provider, model}`` dicts."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        if strict:
            raise ValueError("auto_fallback_allowlist must be a list of {provider, model} objects")
        return []
    if strict and len(raw) > _AUTO_FALLBACK_MAX_ALLOWLIST_ENTRIES:
        raise ValueError(
            f"auto_fallback_allowlist supports at most {_AUTO_FALLBACK_MAX_ALLOWLIST_ENTRIES} entries"
        )
    out: list[Dict[str, str]] = []
    seen: set[Tuple[str, str]] = set()
    for item in raw[:_AUTO_FALLBACK_MAX_ALLOWLIST_ENTRIES]:
        if not isinstance(item, dict):
            if strict:
                raise ValueError("Each auto_fallback_allowlist entry must be a {provider, model} object")
            continue
        extra_keys = set(item.keys()) - {"provider", "model"}
        if extra_keys:
            if strict:
                raise ValueError(
                    f"Unsupported field(s) in auto_fallback_allowlist entry: {', '.join(sorted(str(k) for k in extra_keys))}"
                )
            continue
        pid = str(item.get("provider") or "").strip().lower()
        if pid not in PROVIDER_SPECS or pid == "external_agent":
            if strict:
                raise ValueError(f"Unsupported provider '{pid}' in auto_fallback_allowlist")
            continue
        raw_model = str(item.get("model") or "").strip()
        model_id = _sanitize_model_id(raw_model) if raw_model else PROVIDER_SPECS[pid].default_model
        if not model_id or model_id.startswith("-"):
            if strict:
                raise ValueError(f"Invalid model '{raw_model}' for provider '{pid}' in auto_fallback_allowlist")
            continue
        pair = (pid, model_id)
        if pair in seen:
            continue
        seen.add(pair)
        out.append({"provider": pid, "model": model_id})
    return out


def _parse_auto_fallback_max_usd(raw: Any) -> float:
    """Validate ``auto_fallback_max_usd`` as a finite float in ``[0.0, 100.0]``."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError("auto_fallback_max_usd must be a finite number between 0.0 and 100.0")
    val = float(raw)
    if not math.isfinite(val) or val < 0.0 or val > _AUTO_FALLBACK_MAX_USD_CAP:
        raise ValueError(f"auto_fallback_max_usd must be between 0.0 and {_AUTO_FALLBACK_MAX_USD_CAP}")
    return round(val, 4)


def _resolve_provider_saved_credential(cfg: Dict[str, Any], target_provider: str) -> Tuple[str, str]:
    """Resolve ONLY the target provider's own host-bound ``(api_key, bound_base_url)``.

    NEVER forwards another provider's key and NEVER returns a legacy unbound bare-string
    credential against a default/different host.
    """
    target_pid = str(target_provider or "").strip().lower()
    spec = PROVIDER_SPECS.get(target_pid)
    if spec is None:
        return "", ""
    if not spec.requires_api_key:
        try:
            return "", _resolve_provider_saved_base_url(cfg, target_pid)
        except ValueError:
            return "", ""

    creds = cfg.get("provider_credentials")
    if isinstance(creds, dict):
        saved = creds.get(target_pid)
        if isinstance(saved, dict):
            ckey = str(saved.get("api_key") or "").strip()
            curl_raw = str(saved.get("base_url") or "").strip()
            if ckey and curl_raw:
                try:
                    bound_url = _validate_provider_url(target_pid, curl_raw)
                except ValueError:
                    return "", ""
                if bound_url:
                    return ckey, bound_url
        # Legacy bare strings in provider_credentials have no bound base_url: refuse to use them!

    active_pid = str(cfg.get("ai_provider") or "").strip().lower()
    if target_pid == active_pid:
        active_key = str(cfg.get("api_key") or "").strip()
        if active_key:
            try:
                bound_url = _validate_provider_url(target_pid, str(cfg.get("base_url") or ""))
            except ValueError:
                return "", ""
            if bound_url:
                return active_key, bound_url
    return "", ""


def _resolve_provider_saved_base_url(cfg: Dict[str, Any], target_provider: str) -> str:
    """Resolve ONLY the target provider's own host-bound or default base URL — NEVER forward another provider's host."""
    target_pid = str(target_provider or "").strip().lower()
    spec = PROVIDER_SPECS.get(target_pid)
    if spec is None:
        return ""
    creds = cfg.get("provider_credentials")
    if isinstance(creds, dict):
        saved = creds.get(target_pid)
        if isinstance(saved, dict):
            curl_raw = str(saved.get("base_url") or "").strip()
            if curl_raw:
                return _validate_provider_url(target_pid, curl_raw)
    active_pid = str(cfg.get("ai_provider") or "").strip().lower()
    if target_pid == active_pid:
        return _validate_provider_url(target_pid, str(cfg.get("base_url") or ""))
    return _validate_provider_url(target_pid, spec.default_base_url)


def select_auto_fallback_target(
    job: Dict[str, Any],
    cfg: Dict[str, Any],
    *,
    source_provider: str,
    source_model: str,
    cad_adapter: str,
    cad_settings: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Select the first eligible guarded auto-fallback target, or ``(None, rejection_reason)``.

    Enforces ALL hard security & cost invariants:
    1. Opt-in only (``allow_auto_fallback is True``; OFF by default).
    2. Cap at 1 automatic fallback per job (``auto_fallback_attempts < 1``).
    3. Spend cap guard (accumulated ``usage_telemetry.cost_usd`` < ``auto_fallback_max_usd``;
       fails closed with ``spend_cap_unverifiable`` when paid cloud calls > 0 have ``cost_usd=None``).
    4. Strict trust-boundary preservation (``local``, ``cloud``, ``host_cli`` NEVER crossed).
    5. Configured-only targets with strict per-provider host-bound credential isolation + adapter compatibility.
    6. Fresh fail-closed per-target scan-photo consent via ``_resolve_resume_scan_photo_consent``.
    """
    if cfg.get("allow_auto_fallback") is not True:
        return None, "auto_fallback_disabled"

    attempts = int(job.get("auto_fallback_attempts") or 0)
    if attempts >= _AUTO_FALLBACK_MAX_ATTEMPTS:
        return None, "auto_fallback_cap_reached"

    src_pid = str(source_provider or "").strip().lower()
    src_model = str(source_model or "").strip()
    src_boundary = provider_trust_boundary(src_pid)
    if src_boundary not in PROVIDER_TRUST_BOUNDARIES:
        return None, "source_boundary_not_eligible"

    try:
        max_usd = _parse_auto_fallback_max_usd(cfg.get("auto_fallback_max_usd", 1.0))
    except ValueError:
        max_usd = 1.0

    telemetry = job.get("usage_telemetry") if isinstance(job.get("usage_telemetry"), dict) else {}
    raw_cost = telemetry.get("cost_usd")
    raw_calls = telemetry.get("calls")
    billed_calls = int(raw_calls) if isinstance(raw_calls, int) and not isinstance(raw_calls, bool) and raw_calls > 0 else 0
    cost_source = str(telemetry.get("cost_source") or "").strip().lower()
    if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool) and math.isfinite(float(raw_cost)):
        if float(raw_cost) >= max_usd and src_boundary != "local":
            return None, "spend_cap_exceeded"
    elif src_boundary == "cloud" and billed_calls > 0 and (raw_cost is None or cost_source == "unavailable"):
        return None, "spend_cap_unverifiable"
    if src_boundary == "cloud" and max_usd <= 0.0:
        return None, "spend_cap_exceeded"

    allowlist = _sanitize_auto_fallback_allowlist(cfg.get("auto_fallback_allowlist"), strict=False)
    if not allowlist:
        return None, "empty_allowlist"

    last_rejection = "no_eligible_target"
    exec_enabled = is_cad_code_exec_enabled()
    for entry in allowlist:
        tgt_pid = entry["provider"]
        tgt_model = entry["model"]
        if tgt_pid == src_pid and tgt_model == src_model:
            last_rejection = "same_provider_and_model"
            continue
        tgt_boundary = provider_trust_boundary(tgt_pid)
        if tgt_boundary != src_boundary:
            last_rejection = f"cross_boundary_rejected:{src_boundary}->{tgt_boundary}"
            continue

        spec = PROVIDER_SPECS.get(tgt_pid)
        if spec is None:
            continue

        # Host CLI guard: requires local execution consent AND binary installed
        if tgt_boundary == "host_cli":
            if not exec_enabled:
                last_rejection = "exec_consent_required"
                continue
            cli_bin = (
                _find_claude_bin()
                if tgt_pid == "claude_code"
                else _find_opencode_bin()
                if tgt_pid == "opencode"
                else _find_t3_bin()
            )
            if not cli_bin:
                last_rejection = f"cli_not_installed:{tgt_pid}"
                continue

        # Cloud guard: strictly target provider's OWN host-bound saved credential
        tgt_api_key, bound_base_url = _resolve_provider_saved_credential(cfg, tgt_pid)
        if spec.requires_api_key and (not tgt_api_key or not bound_base_url):
            last_rejection = f"unconfigured_provider:{tgt_pid}"
            continue

        compat_ok, _compat_msg = _provider_adapter_compatibility(tgt_pid, cad_adapter, cad_settings)
        if not compat_ok:
            last_rejection = f"adapter_incompatible:{tgt_pid}"
            continue

        try:
            tgt_base_url = _resolve_provider_saved_base_url(cfg, tgt_pid)
        except ValueError:
            last_rejection = f"invalid_base_url:{tgt_pid}"
            continue

        # Hard host-binding check: never send a credential to any URL other than its bound URL
        if spec.requires_api_key and tgt_base_url != bound_base_url:
            last_rejection = f"credential_host_mismatch:{tgt_pid}"
            continue

        allow_photos, consented_providers = _resolve_resume_scan_photo_consent(
            job,
            prev_provider=src_pid,
            new_provider=tgt_pid,
            raw_payload={},
        )
        return (
            {
                "provider": tgt_pid,
                "model": tgt_model,
                "base_url": tgt_base_url,
                "api_key": tgt_api_key,
                "trust_boundary": tgt_boundary,
                "include_scan_photos": allow_photos,
                "scan_photos_consented_providers": consented_providers,
            },
            "ok",
        )

    return None, last_rejection


def _provider_is_local_only(provider_id: str) -> bool:
    spec = PROVIDER_SPECS.get(str(provider_id or "").strip().lower())
    return bool(spec and spec.kind == "local")


def _resolve_resume_scan_photo_consent(
    job: Dict[str, Any],
    *,
    prev_provider: str,
    new_provider: str,
    raw_payload: Dict[str, Any],
) -> Tuple[bool, list[str]]:
    """Fail-closed scan-photo consent resolution for `/resume`.

    - Explicit `include_scan_photos: false` (or any non-True value when supplied) opts out unconditionally.
    - Explicit `include_scan_photos: true` grants consent for `new_provider`.
    - When omitted on `/resume`, photos stay enabled ONLY if `job["include_scan_photos"] is True` AND either:
      (a) `new_provider` is a local-only model (`ollama` / `lmstudio` / `llamacpp_vllm`), OR
      (b) `new_provider` already has explicit consent in `job["scan_photos_consented_providers"]`
          (or for legacy persisted jobs lacking that field, `new_provider == prev_provider` and `prev_provider`
          was already non-local).
    """
    prev_pid = str(prev_provider or "").strip().lower()
    new_pid = str(new_provider or "").strip().lower()
    raw_consented = job.get("scan_photos_consented_providers")
    has_consented_field = "scan_photos_consented_providers" in job and isinstance(raw_consented, list)
    consented: list[str] = []
    if isinstance(raw_consented, list):
        for p in raw_consented:
            pid = str(p or "").strip().lower()
            if pid and pid not in consented:
                consented.append(pid)

    if "include_scan_photos" in raw_payload:
        if raw_payload.get("include_scan_photos") is True:
            if new_pid and new_pid not in consented:
                consented.append(new_pid)
            return True, consented
        return False, []

    if job.get("include_scan_photos") is not True:
        return False, []

    if _provider_is_local_only(new_pid):
        return True, consented

    if has_consented_field:
        return (new_pid in consented), consented

    # Legacy job_state.json without `scan_photos_consented_providers`: never cross local->cloud or cloudA->cloudB
    if not _provider_is_local_only(prev_pid) and new_pid == prev_pid:
        return True, [new_pid]
    return False, consented


def _public_config_view(raw: Dict[str, Any]) -> Dict[str, Any]:
    has_key, hint = _mask_api_key(raw.get("api_key"))
    safe_cad_settings = {
        k: v
        for k, v in (raw.get("cad_settings") or {}).items()
        if str(k).strip().lower() in ALLOWED_HTTP_CAD_SETTINGS_KEYS
    }
    return {
        "ai_provider": raw["ai_provider"],
        "model": raw["model"],
        "base_url": raw.get("base_url") or "",
        "api_key_configured": has_key,
        "api_key_hint": hint,
        "cad_adapter": raw["cad_adapter"],
        "cad_settings": safe_cad_settings,
        "allow_local_agent_exec": bool(raw.get("allow_local_agent_exec", False)),
        "code_exec_enabled": is_cad_code_exec_enabled(),
        "code_exec_source": cad_code_exec_source(),
        "allow_ai_rig_control": bool(raw.get("allow_ai_rig_control", False)),
        "ai_rig_control_enabled": is_ai_rig_control_enabled(scans_dir=SCANS_DIR),
        "ai_rig_control_source": ai_rig_control_source(scans_dir=SCANS_DIR),
        "recent_models": _sanitize_recent_models(raw.get("recent_models")),
        "allow_auto_fallback": raw.get("allow_auto_fallback") is True,
        "auto_fallback_allowlist": _sanitize_auto_fallback_allowlist(
            raw.get("auto_fallback_allowlist"),
            strict=False,
        ),
        "auto_fallback_max_usd": float(raw.get("auto_fallback_max_usd", 1.0)),
    }


def _select_attachment_images(*candidates: Optional[Path], max_images: int = 4) -> list[Path]:
    """Return up to `max_images` unique existing non-symlink image paths in priority order."""
    selected: list[Path] = []
    seen: set[str] = set()
    for raw_p in candidates:
        if len(selected) >= max_images:
            break
        if raw_p is None:
            continue
        p = Path(raw_p)
        try:
            if p.is_symlink() or not p.is_file() or p.stat().st_size <= 0:
                continue
            key = str(p.resolve())
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        selected.append(p)
    return selected


def _encode_image_attachments(
    image_paths: Optional[Sequence[Path]] = None,
    max_images: int = 4,
    *,
    max_file_bytes: int = _MAX_IMAGE_FILE_BYTES,
    max_total_bytes: int = _MAX_TOTAL_IMAGE_ATTACHMENT_BYTES,
) -> list[tuple[str, str]]:
    """Load up to `max_images` local PNG/JPEG files (no symlinks) as (mime_type, base64_data).

    Guards against oversized raw files via pre-read `stat().st_size` (default 50 MB) and caps
    aggregate encoded payload bytes across attachments (default 12 MB). Images exceeding 3.8 MB
    are automatically resized/compressed with Pillow so multimodal revisions never silently drop
    user annotations.
    """
    if not image_paths or max_images <= 0 or max_total_bytes <= 0:
        return []
    max_bytes = int(3.8 * 1024 * 1024)
    out: list[tuple[str, str]] = []
    total_bytes = 0
    for raw_p in image_paths:
        if len(out) >= max_images or total_bytes >= max_total_bytes:
            break
        try:
            p = Path(raw_p)
            if p.is_symlink() or not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext not in (".png", ".jpg", ".jpeg"):
                continue
            st_size = p.stat().st_size
            if st_size <= 0 or st_size > max_file_bytes:
                continue
            raw_bytes = p.read_bytes()
            if not raw_bytes or len(raw_bytes) > max_file_bytes:
                continue
            mime = "image/png" if ext == ".png" else "image/jpeg"
            if len(raw_bytes) > max_bytes:
                # Re-encode / downscale cleanly so large high-DPI renders still reach the vision model
                from PIL import Image

                with Image.open(io.BytesIO(raw_bytes)) as im:
                    rgb = im.convert("RGB")
                    rgb.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=86, optimize=True)
                    comp = buf.getvalue()
                    if comp and len(comp) <= max_bytes:
                        raw_bytes = comp
                        mime = "image/jpeg"
                    else:
                        continue
            if total_bytes + len(raw_bytes) > max_total_bytes:
                continue
            total_bytes += len(raw_bytes)
            out.append((mime, base64.b64encode(raw_bytes).decode("ascii")))
        except Exception:
            continue
    return out


MAX_DIRECT_TOOL_ROUNDS = 8
MAX_TOOL_OUTPUT_BYTES = 16 * 1024
_FINAL_TOOL_ROUND_PROMPT = (
    "Tool call budget reached. Do NOT call any more tools. "
    "Emit ONLY the final complete, executable CAD script now."
)

_MESHKIT_SRC_DIR = Path(__file__).resolve().parents[2] / "tools" / "meshkit" / "src"

_GEOMETRY_TOOL_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "slice_cross_sections",
        "description": (
            "Slice planar cross-sections of the canonical scan mesh along x, y, or z to inspect "
            "2D contour bounds, inner holes, and circular bore/boss candidates."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "axis": {"type": "string", "enum": ["x", "y", "z"], "description": "Slice normal axis."},
                "positions_mm": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional explicit slice coordinates in mm (max 25).",
                },
                "num_slices": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 25,
                    "description": "Number of evenly spaced slices when positions_mm is omitted.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "raycast_surface_profile",
        "description": (
            "Raycast an elevation map on the canonical scan mesh along x, y, or z and fit a "
            "normalized 2D polynomial surface profile."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "axis": {"type": "string", "enum": ["x", "y", "z"], "description": "Raycast axis."},
                "direction": {
                    "type": "integer",
                    "enum": [-1, 1],
                    "description": "-1 rays from +axis downward, +1 rays from -axis upward.",
                },
                "degree": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 6,
                    "description": "Total polynomial degree (default 4).",
                },
                "erode_mm": {"type": "number", "minimum": 0.0, "description": "Boundary erosion margin in mm."},
                "grid_step_mm": {
                    "type": "number",
                    "minimum": 0.25,
                    "description": "Raycast grid spacing in mm (default 2.0).",
                },
            },
            "required": [],
        },
    },
    {
        "name": "symmetry_audit",
        "description": (
            "Mirror surface samples of the canonical scan mesh across axis=plane and measure "
            "point-to-surface symmetry deviation in mm."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "axis": {"type": "string", "enum": ["x", "y", "z"], "description": "Mirror axis (default x)."},
                "plane": {"type": "number", "description": "Mirror plane coordinate in mm (default 0.0)."},
                "samples": {
                    "type": "integer",
                    "minimum": 1000,
                    "maximum": 50000,
                    "description": "Surface sample count (default 10000).",
                },
            },
            "required": [],
        },
    },
)

_SOLIDCRAFT_TOOL_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "solidcraft_describe_command",
        "description": (
            "Look up SolidCraft CLI / modeling command syntax and parameter documentation for a command name."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "SolidCraft command name or keyword to look up."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "solidcraft_eval_draft",
        "description": (
            "Dry-run evaluate a draft SolidCraft JSON command script in an isolated temp file inside the job "
            "workspace and return exact B-Rep body volume, bbox, and closed status without exporting files."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "script": {
                    "description": "SolidCraft JSON command script (JSON string, list of commands, or object).",
                },
            },
            "required": ["script"],
        },
    },
)

_ACTIVE_VISION_DIRECT_TOOL_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "active_vision_status",
        "description": (
            "Query Active Vision arming state, remaining close-up shot budget, and rig readiness "
            "for the active scan session."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "capture_active_closeup",
        "description": (
            "Proactively capture a high-detail close-up photo from the armed Active Vision rig "
            "(with optical zoom and optional torch illumination) to inspect tough-to-see shapes, holes, "
            "counterbores, mounts, bosses, pockets, cavities, undercuts, ribs, embossed text, or "
            "dark/low-confidence scan areas before committing CAD dimensions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "turntable_deg": {"type": "number", "description": "Optional explicit turntable angle in degrees."},
                "arm_deg": {
                    "type": "number",
                    "minimum": 15.0,
                    "maximum": 65.0,
                    "description": "Optional explicit arm elevation angle in degrees (15..65).",
                },
                "target_xyz_mm": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional 3D target point [x, y, z] in mm.",
                },
                "normal_xyz": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional outward surface normal [nx, ny, nz] at target.",
                },
                "feature_span_mm": {"type": "number", "description": "Optional feature span in mm."},
                "zoom_factor": {
                    "type": "number",
                    "minimum": 0.5,
                    "maximum": 4.0,
                    "description": "Optional zoom factor (0.5..4.0; omit to use server-computed framing zoom).",
                },
                "torch": {
                    "type": "boolean",
                    "description": "Optional camera torch override (omit to use server torch_recommended).",
                },
                "led_mask": {
                    "type": "integer",
                    "enum": [0, 1, 2, 4, 8],
                    "description": "Optional one-hot photometric LED bitmask (0, 1, 2, 4, or 8).",
                },
                "focus_mode": {"type": "string", "description": "Camera focus mode (default 'auto')."},
                "focus_position": {"type": "number", "description": "Optional manual lens focus position (0..1)."},
                "ev_bias": {
                    "type": "number",
                    "minimum": -2.0,
                    "maximum": 2.0,
                    "description": "Exposure compensation bias (-2..2).",
                },
            },
            "required": [],
        },
    },
    {
        "name": "overlay_cad_on_closeup",
        "description": (
            "Project a candidate CAD mesh wireframe onto an Active Vision close-up photo inside the job "
            "workspace to verify geometric alignment."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "cad_mesh_path": {"type": "string", "description": "CAD mesh path inside work_dir."},
                "photo_path": {"type": "string", "description": "Close-up photo path inside work_dir."},
                "out_png_path": {"type": "string", "description": "Output overlay PNG path inside work_dir."},
                "turntable_deg": {"type": "number", "description": "Optional turntable angle in degrees."},
                "arm_deg": {
                    "type": "number",
                    "minimum": 15.0,
                    "maximum": 65.0,
                    "description": "Optional arm angle in degrees (15..65).",
                },
                "zoom_factor": {
                    "type": "number",
                    "minimum": 0.5,
                    "maximum": 4.0,
                    "description": "Camera zoom factor (0.5..4.0, default 1.0).",
                },
                "rig_calibration_path": {"type": "string", "description": "Optional rig calibration JSON path inside work_dir."},
                "canonical_transform_path": {"type": "string", "description": "Optional 4x4 transform JSON path inside work_dir."},
            },
            "required": ["cad_mesh_path", "photo_path", "out_png_path"],
        },
    },
)


def _ensure_meshkit_src_on_path() -> None:
    if _MESHKIT_SRC_DIR.is_dir():
        src_str = str(_MESHKIT_SRC_DIR)
        if src_str not in sys.path:
            sys.path.insert(0, src_str)


def _cap_tool_result(payload: Any, max_bytes: int = MAX_TOOL_OUTPUT_BYTES) -> Tuple[Dict[str, Any], str]:
    """Ensure every tool result is a JSON-serializable dict whose UTF-8 JSON size is <= `max_bytes`."""
    obj: Dict[str, Any] = payload if isinstance(payload, dict) else {"result": payload}
    encoded = json.dumps(obj, separators=(",", ":"), default=str)
    raw = encoded.encode("utf-8")
    if len(raw) <= max_bytes:
        return obj, encoded

    # Shrink preview cleanly so final JSON envelope is strictly <= max_bytes UTF-8 bytes
    overhead = 192
    budget = max(64, max_bytes - overhead)
    preview = raw[:budget].decode("utf-8", errors="ignore")
    while True:
        truncated_obj: Dict[str, Any] = {
            "truncated": True,
            "original_bytes": len(raw),
            "max_bytes": max_bytes,
            "preview": preview,
        }
        trunc_json = json.dumps(truncated_obj, separators=(",", ":"), default=str)
        if len(trunc_json.encode("utf-8")) <= max_bytes or len(preview) <= 32:
            return truncated_obj, trunc_json
        preview = preview[: max(32, len(preview) - 256)]


def _normalize_tool_schemas(tool_schemas: Optional[Sequence[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Normalize canonical, OpenAI-function, or Anthropic-style tool schemas into canonical dicts."""
    if not tool_schemas:
        return []
    out: List[Dict[str, Any]] = []
    for raw in tool_schemas:
        if not isinstance(raw, dict):
            continue
        if raw.get("type") == "function" and isinstance(raw.get("function"), dict):
            fn = raw["function"]
            name = str(fn.get("name") or "").strip()
            desc = str(fn.get("description") or "").strip()
            params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {"type": "object", "properties": {}}
        else:
            name = str(raw.get("name") or "").strip()
            desc = str(raw.get("description") or "").strip()
            raw_params = raw.get("parameters") if isinstance(raw.get("parameters"), dict) else raw.get("input_schema")
            params = raw_params if isinstance(raw_params, dict) else {"type": "object", "properties": {}}
        if not name:
            continue
        out.append({"name": name, "description": desc, "parameters": params})
    return out


_DRAFT_PATH_KEYS = frozenset({
    "file",
    "filename",
    "path",
    "in",
    "out",
    "input",
    "output",
    "out_path",
    "in_design",
    "save",
    "mesh_path",
    "stl",
    "step",
})


def _validate_no_external_paths_in_draft(obj: Any, work_dir_resolved: Path) -> None:
    """Reject path traversal, symlinks, control chars, backslashes, or external paths in a SolidCraft draft."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in _DRAFT_PATH_KEYS:
                if isinstance(v, str) and v.strip():
                    if any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
                        raise ValueError("Draft script path must not contain control characters.")
                    raw_s = v.strip()
                    if "\\" in raw_s:
                        raise ValueError("Draft script path must not contain backslashes.")
                    if len(raw_s) >= 2 and raw_s[0].isalpha() and raw_s[1] == ":":
                        raise ValueError("Draft script path must not use drive prefixes.")
                    raw_p = Path(raw_s)
                    if ".." in raw_p.parts or raw_s.startswith("~"):
                        raise ValueError("Draft script path traversal is not allowed.")

                    cand = raw_p if raw_p.is_absolute() else (work_dir_resolved / raw_p)
                    if cand.is_symlink():
                        raise ValueError("Draft script must not reference symlinked paths.")
                    if not raw_p.is_absolute():
                        cur = work_dir_resolved
                        for part in raw_p.parts:
                            cur = cur / part
                            if cur.is_symlink():
                                raise ValueError("Draft script must not traverse symlinked paths.")
                    else:
                        try:
                            rel_parts = cand.relative_to(work_dir_resolved).parts
                        except ValueError as exc:
                            raise ValueError("Draft script references path outside work_dir.") from exc
                        cur = work_dir_resolved
                        for part in rel_parts:
                            cur = cur / part
                            if cur.is_symlink():
                                raise ValueError("Draft script must not traverse symlinked paths.")

                    try:
                        cand.resolve().relative_to(work_dir_resolved)
                    except ValueError as exc:
                        raise ValueError("Draft script references path outside work_dir.") from exc
            _validate_no_external_paths_in_draft(v, work_dir_resolved)
    elif isinstance(obj, list):
        for item in obj:
            _validate_no_external_paths_in_draft(item, work_dir_resolved)


def _describe_solidcraft_command_text(command: str, reference_text: str) -> Dict[str, Any]:
    """Extract relevant SolidCraft command documentation lines from reference markdown."""
    cmd = str(command or "").strip()
    if not cmd:
        return {"ok": False, "command": "", "found": False, "error": "command must be a non-empty string"}
    if not reference_text:
        return {
            "ok": True,
            "command": cmd,
            "found": False,
            "documentation": "SolidCraft CLI reference is unavailable on this host.",
        }
    lines = reference_text.splitlines()
    needle = cmd.lower()
    matches: List[str] = []
    for idx, line in enumerate(lines):
        if needle in line.lower():
            start = max(0, idx - 2)
            end = min(len(lines), idx + 12)
            snippet = "\n".join(lines[start:end]).strip()
            if snippet and snippet not in matches:
                matches.append(snippet)
            if len(matches) >= 3:
                break
    if not matches:
        return {
            "ok": True,
            "command": cmd,
            "found": False,
            "documentation": f"No exact entry found for '{cmd}' in SolidCraft reference.",
        }
    return {
        "ok": True,
        "command": cmd,
        "found": True,
        "documentation": "\n\n---\n\n".join(matches)[:8000],
    }


def _pin_tool_path_in_work_dir(
    raw_path: Any,
    work_dir_resolved: Path,
    *,
    work_dir_raw: Optional[Path] = None,
    field_name: str,
    must_exist: bool,
) -> Path:
    """Strictly pin a model-supplied path inside `work_dir_resolved`, refusing symlinks and traversal."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"{field_name} must be a non-empty path inside work_dir.")
    raw_s = raw_path.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_s):
        raise ValueError(f"{field_name} must not contain control characters.")
    if "\\" in raw_s:
        raise ValueError(f"{field_name} must not contain backslashes.")
    if len(raw_s) >= 2 and raw_s[0].isalpha() and raw_s[1] == ":":
        raise ValueError(f"{field_name} must not use drive prefixes.")
    raw_p = Path(raw_s)
    if ".." in raw_p.parts or raw_s.startswith("~"):
        raise ValueError(f"{field_name} path traversal is not allowed.")

    if raw_p.is_absolute():
        if raw_p.is_symlink():
            raise ValueError(f"Refusing symlinked {field_name}.")
        rel_parts: Optional[Tuple[str, ...]] = None
        for base_cand in (work_dir_resolved, work_dir_raw):
            if base_cand is None:
                continue
            try:
                rel_parts = raw_p.relative_to(base_cand).parts
                break
            except ValueError:
                continue
        if rel_parts is None:
            raise ValueError(f"{field_name} escapes work_dir.")
        cand = work_dir_resolved.joinpath(*rel_parts)
    else:
        rel_parts = raw_p.parts
        cand = work_dir_resolved / raw_p

    cur = work_dir_resolved
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing symlinked path component in {field_name}.")
    if cand.is_symlink():
        raise ValueError(f"Refusing symlinked {field_name}.")

    resolved = ensure_within_dir(work_dir_resolved, cand)
    if resolved.is_symlink():
        raise ValueError(f"Refusing symlinked {field_name}.")
    if must_exist and not resolved.is_file():
        raise FileNotFoundError(f"{field_name} not found inside work_dir.")
    if not must_exist and resolved.is_dir():
        raise ValueError(f"{field_name} must be a file path, not a directory.")
    return resolved


def build_direct_cad_tool_bundle(
    canonical_mesh_path: Path,
    *,
    cad_adapter: str,
    work_dir: Path,
    active_vision_session_id: Optional[str] = None,
    active_vision_armed: bool = False,
    scans_dir: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], Callable[[str, Dict[str, Any]], Dict[str, Any]]]:
    """Build bounded read-only tool schemas and a security-pinned `tool_executor` for direct CAD loops.

    Exposes `slice_cross_sections`, `raycast_surface_profile`, and `symmetry_audit` for all adapters,
    plus `solidcraft_describe_command` and `solidcraft_eval_draft` when `cad_adapter == "solidcraft"`.
    Optionally exposes `active_vision_status`, `capture_active_closeup`, and `overlay_cad_on_closeup`
    ONLY when AI rig control is enabled (env `ORBITSCAN_ALLOW_AI_RIG_CONTROL=1` or saved UI consent
    without `=0` lock), `active_vision_armed=True`, and `active_vision_session_id`
    is valid. Pins `mesh_path`, `session_id`, and Active Vision file paths strictly inside `work_dir`,
    validates unknown tool names, and caps every serialized tool result to <= 16 KB.
    """
    mesh_p = Path(canonical_mesh_path)
    if mesh_p.is_symlink():
        raise ValueError("Refusing symlinked canonical_mesh_path for CAD tool bundle.")
    work_p = Path(work_dir)
    if work_p.is_symlink():
        raise ValueError("Refusing symlinked work_dir for CAD tool bundle.")

    pinned_mesh_str = str(mesh_p.resolve())
    work_dir_resolved = work_p.resolve()
    adapter_norm = str(cad_adapter or "").strip().lower()

    specs: List[Dict[str, Any]] = [dict(s) for s in _GEOMETRY_TOOL_SPECS]
    if adapter_norm == "solidcraft":
        specs.extend(dict(s) for s in _SOLIDCRAFT_TOOL_SPECS)

    pinned_av_session_id: Optional[str] = None
    if (
        active_vision_armed is True
        and is_ai_rig_control_enabled(scans_dir=scans_dir)
        and isinstance(active_vision_session_id, str)
    ):
        from backend import mcp_mesh_tools as _av_mcp_tools

        try:
            pinned_av_session_id = _av_mcp_tools._validate_active_vision_session_id(active_vision_session_id)
        except ValueError:
            pinned_av_session_id = None
        if pinned_av_session_id is not None:
            specs.extend(dict(s) for s in _ACTIVE_VISION_DIRECT_TOOL_SPECS)

    allowed_names = frozenset(s["name"] for s in specs)

    def _tool_executor(tool_name: str, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        name = str(tool_name or "").strip()
        if name not in allowed_names:
            capped, _ = _cap_tool_result({"ok": False, "error": f"Unknown or disallowed tool '{name}'."})
            return capped
        args = raw_args if isinstance(raw_args, dict) else {}

        try:
            if name == "slice_cross_sections":
                from backend import mcp_mesh_tools

                axis = str(args.get("axis") or "z").strip().lower()
                if axis not in ("x", "y", "z"):
                    axis = "z"
                raw_pos = args.get("positions_mm")
                positions_mm: Optional[List[float]] = None
                if isinstance(raw_pos, list) and raw_pos:
                    positions_mm = [
                        float(v)
                        for v in raw_pos[:25]
                        if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v))
                    ]
                raw_num = args.get("num_slices", 5)
                num_slices = (
                    max(1, min(25, int(raw_num)))
                    if not isinstance(raw_num, bool) and isinstance(raw_num, (int, float))
                    else 5
                )
                # Strictly pin mesh_path to canonical_mesh_path (ignore any LLM-supplied mesh_path/path)
                res = mcp_mesh_tools.slice_cross_sections(
                    pinned_mesh_str,
                    axis=axis,
                    positions_mm=positions_mm,
                    num_slices=num_slices,
                )
                capped, _ = _cap_tool_result(res)
                return capped

            if name == "raycast_surface_profile":
                _ensure_meshkit_src_on_path()
                from meshkit import align_compare

                axis = str(args.get("axis") or "z").strip().lower()
                if axis not in ("x", "y", "z"):
                    axis = "z"
                raw_dir = args.get("direction", -1)
                direction = 1 if (not isinstance(raw_dir, bool) and isinstance(raw_dir, (int, float)) and raw_dir > 0) else -1
                raw_deg = args.get("degree", 4)
                degree = (
                    max(0, min(6, int(raw_deg)))
                    if not isinstance(raw_deg, bool) and isinstance(raw_deg, (int, float))
                    else 4
                )
                raw_erode = args.get("erode_mm", 2.0)
                erode_mm = (
                    max(0.0, min(50.0, float(raw_erode)))
                    if not isinstance(raw_erode, bool) and isinstance(raw_erode, (int, float)) and math.isfinite(float(raw_erode))
                    else 2.0
                )
                raw_step = args.get("grid_step_mm", 2.0)
                grid_step_mm = (
                    max(0.25, min(25.0, float(raw_step)))
                    if not isinstance(raw_step, bool) and isinstance(raw_step, (int, float)) and math.isfinite(float(raw_step))
                    else 2.0
                )
                # Strictly pin scan_mesh to canonical_mesh_path; forbid ref_mesh/out_plot_png writes
                res = align_compare.raycast_surface_and_fit_poly(
                    pinned_mesh_str,
                    ref_mesh=None,
                    axis=axis,
                    direction=direction,
                    degree=degree,
                    erode_mm=erode_mm,
                    grid_step_mm=grid_step_mm,
                    out_plot_png=None,
                )
                capped, _ = _cap_tool_result(res)
                return capped

            if name == "symmetry_audit":
                _ensure_meshkit_src_on_path()
                from meshkit import tools as meshkit_tools

                axis = str(args.get("axis") or "x").strip().lower()
                if axis not in ("x", "y", "z"):
                    axis = "x"
                raw_plane = args.get("plane", 0.0)
                plane = (
                    float(raw_plane)
                    if not isinstance(raw_plane, bool) and isinstance(raw_plane, (int, float)) and math.isfinite(float(raw_plane))
                    else 0.0
                )
                raw_samples = args.get("samples", 10000)
                samples = (
                    max(1000, min(50000, int(raw_samples)))
                    if not isinstance(raw_samples, bool) and isinstance(raw_samples, (int, float))
                    else 10000
                )
                res = meshkit_tools.symmetry_audit(
                    pinned_mesh_str,
                    axis=axis,
                    plane=plane,
                    samples=samples,
                )
                capped, _ = _cap_tool_result(res)
                return capped

            if name == "solidcraft_describe_command":
                from backend import cad_adapters

                cmd = str(args.get("command") or "").strip()
                describe_fn = getattr(cad_adapters, "describe_solidcraft_command", None)
                if callable(describe_fn):
                    res = describe_fn(cmd)
                else:
                    ref_text = cad_adapters.get_solidcraft_cli_reference(max_chars=24000)
                    res = _describe_solidcraft_command_text(cmd, ref_text)
                capped, _ = _cap_tool_result(res)
                return capped

            if name == "solidcraft_eval_draft":
                from backend import cad_adapters

                raw_script = args.get("script")
                if raw_script is None:
                    capped, _ = _cap_tool_result({"ok": False, "error": "Missing required 'script' argument."})
                    return capped
                if isinstance(raw_script, str):
                    try:
                        parsed_script = json.loads(raw_script)
                    except json.JSONDecodeError as exc:
                        capped, _ = _cap_tool_result({"ok": False, "error": f"Invalid SolidCraft JSON: {exc}"})
                        return capped
                elif isinstance(raw_script, (dict, list)):
                    parsed_script = raw_script
                else:
                    capped, _ = _cap_tool_result({"ok": False, "error": "SolidCraft draft script must be JSON."})
                    return capped

                eval_draft_fn = getattr(cad_adapters, "eval_solidcraft_draft", None)
                if callable(eval_draft_fn):
                    res = eval_draft_fn(json.dumps(parsed_script), work_dir_resolved)
                else:
                    _validate_no_external_paths_in_draft(parsed_script, work_dir_resolved)
                    _ensure_meshkit_src_on_path()
                    from meshkit import solidcraft_bridge

                    drafts_dir = work_dir_resolved / "_tool_drafts"
                    if drafts_dir.is_symlink():
                        raise ValueError("Refusing symlinked _tool_drafts directory.")
                    drafts_dir.mkdir(parents=True, exist_ok=True)
                    fd, tmp_name = tempfile.mkstemp(prefix="draft_", suffix=".json", dir=str(drafts_dir))
                    draft_path = Path(tmp_name)
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as fh:
                            json.dump(parsed_script, fh)
                        res = solidcraft_bridge.solidcraft_eval(str(draft_path))
                    finally:
                        try:
                            if draft_path.exists():
                                draft_path.unlink()
                        except OSError:
                            pass
                capped, _ = _cap_tool_result(res)
                return capped

            if name == "active_vision_status" and pinned_av_session_id is not None:
                from backend import mcp_mesh_tools

                # Strictly pin session_id to server-provided active_vision_session_id (ignore any LLM arg)
                res = mcp_mesh_tools.active_vision_status(pinned_av_session_id)
                capped, _ = _cap_tool_result(res)
                return capped

            if name == "capture_active_closeup" and pinned_av_session_id is not None:
                from backend import mcp_mesh_tools

                # Strictly pin session_id AND purpose='cad_inspect' (ignore any LLM arg so the CAD loop
                # cannot pass 'mesh_nbv' to mutate scans/{sid}/frames/ or double its shot cap).
                # Forward zoom_factor and torch untouched so None lets AV-2 apply AV-1 framing/torch defaults.
                res = mcp_mesh_tools.capture_active_closeup(
                    pinned_av_session_id,
                    turntable_deg=args.get("turntable_deg"),
                    arm_deg=args.get("arm_deg"),
                    target_xyz_mm=args.get("target_xyz_mm"),
                    normal_xyz=args.get("normal_xyz"),
                    feature_span_mm=args.get("feature_span_mm"),
                    zoom_factor=args.get("zoom_factor"),
                    torch=args.get("torch"),
                    led_mask=0 if args.get("led_mask") is None else args["led_mask"],
                    focus_mode="auto" if args.get("focus_mode") is None else args["focus_mode"],
                    focus_position=args.get("focus_position"),
                    ev_bias=0.0 if args.get("ev_bias") is None else args["ev_bias"],
                    purpose="cad_inspect",
                )
                capped, _ = _cap_tool_result(res)
                return capped

            if name == "overlay_cad_on_closeup" and pinned_av_session_id is not None:
                from backend import mcp_mesh_tools

                pinned_cad = _pin_tool_path_in_work_dir(
                    args.get("cad_mesh_path"),
                    work_dir_resolved,
                    work_dir_raw=work_p,
                    field_name="cad_mesh_path",
                    must_exist=True,
                )
                pinned_photo = _pin_tool_path_in_work_dir(
                    args.get("photo_path"),
                    work_dir_resolved,
                    work_dir_raw=work_p,
                    field_name="photo_path",
                    must_exist=True,
                )
                pinned_out = _pin_tool_path_in_work_dir(
                    args.get("out_png_path"),
                    work_dir_resolved,
                    work_dir_raw=work_p,
                    field_name="out_png_path",
                    must_exist=False,
                )
                pinned_cal: Optional[str] = None
                if args.get("rig_calibration_path") is not None and str(args.get("rig_calibration_path")).strip():
                    pinned_cal = str(
                        _pin_tool_path_in_work_dir(
                            args.get("rig_calibration_path"),
                            work_dir_resolved,
                            work_dir_raw=work_p,
                            field_name="rig_calibration_path",
                            must_exist=True,
                        )
                    )
                pinned_tf: Optional[str] = None
                if (
                    args.get("canonical_transform_path") is not None
                    and str(args.get("canonical_transform_path")).strip()
                ):
                    pinned_tf = str(
                        _pin_tool_path_in_work_dir(
                            args.get("canonical_transform_path"),
                            work_dir_resolved,
                            work_dir_raw=work_p,
                            field_name="canonical_transform_path",
                            must_exist=True,
                        )
                    )
                res = mcp_mesh_tools.overlay_cad_on_closeup(
                    str(pinned_cad),
                    str(pinned_photo),
                    str(pinned_out),
                    turntable_deg=args.get("turntable_deg"),
                    arm_deg=args.get("arm_deg"),
                    zoom_factor=1.0 if args.get("zoom_factor") is None else args["zoom_factor"],
                    rig_calibration_path=pinned_cal,
                    canonical_transform_path=pinned_tf,
                )
                capped, _ = _cap_tool_result(res)
                return capped

        except Exception as exc:
            capped, _ = _cap_tool_result({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]})
            return capped

        capped, _ = _cap_tool_result({"ok": False, "error": f"Unhandled tool '{name}'."})
        return capped

    return specs, _tool_executor


def _invoke_tool_safely(
    tool_executor: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    tool_name: str,
    raw_args: Any,
) -> Tuple[Dict[str, Any], str]:
    """Execute one model-requested tool safely and return `(capped_dict, capped_json_str)` <= 16 KB."""
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args) if raw_args.strip() else {}
            args: Dict[str, Any] = parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError as exc:
            return _cap_tool_result({"ok": False, "error": f"Malformed JSON tool arguments: {exc}"})
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        args = {}
    try:
        out = tool_executor(str(tool_name or ""), args)
    except Exception as exc:
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]}
    return _cap_tool_result(out)


async def _call_ai_provider_for_cad_script(
    provider_id: str,
    model: str,
    base_url: str,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    image_paths: Optional[Sequence[Path]] = None,
    brief_thinking: bool = False,
    json_answer: bool = False,
    tool_executor: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    tool_schemas: Optional[Sequence[Dict[str, Any]]] = None,
    max_tool_rounds: int = 0,
) -> str:
    """Call configured Cloud or Local AI provider to generate or revise a parametric CAD script.

    When `image_paths` is supplied (e.g. a user-annotated render PNG), attaches the images via each
    provider's native multimodal format so the model directly sees red/yellow/cyan callout circles.
    Local servers that reject image inputs automatically fall back once to text-only.
    `brief_thinking` limits how long Gemini reasons before it answers; other providers ignore it.
    `json_answer` makes Ollama answer in JSON, which small local models need; other providers ignore it.
    When `tool_executor`, `tool_schemas`, and `max_tool_rounds > 0` (clamped `0..8`) are supplied,
    runs a bounded read-only tool loop and strips tools on the final round so the model emits a script.
    """
    spec = PROVIDER_SPECS[provider_id]
    eff_url = _validate_provider_url(provider_id, base_url)
    if spec.requires_api_key and not api_key:
        raise RuntimeError(f"API key is required for provider '{provider_id}'")

    img_attachments = _encode_image_attachments(image_paths)
    norm_tools = _normalize_tool_schemas(tool_schemas)
    eff_max_rounds = max(0, min(MAX_DIRECT_TOOL_ROUNDS, int(max_tool_rounds or 0)))
    use_tools = bool(tool_executor is not None and norm_tools and eff_max_rounds > 0)

    # The answer arrives in one piece, and thinking models can take over 5 minutes to correct a shape from pictures.
    timeout = httpx.Timeout(connect=15.0, read=600.0, write=30.0, pool=15.0)
    async with build_hardened_async_client(timeout=timeout) as client:
        if provider_id == "anthropic":
            if img_attachments:
                user_content: Any = [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": mime, "data": b64},
                    }
                    for mime, b64 in img_attachments
                ] + [{"type": "text", "text": user_prompt}]
            else:
                user_content = user_prompt
            anthropic_tools = [
                {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                for t in norm_tools
            ]
            messages: List[Dict[str, Any]] = [{"role": "user", "content": user_content}]
            total_rounds = eff_max_rounds + 1 if use_tools else 1
            for round_idx in range(total_rounds):
                t_call_start = time.monotonic()
                body: Dict[str, Any] = {
                    "model": model,
                    "max_tokens": 16384,
                    "system": system_prompt,
                    "messages": messages,
                }
                if use_tools and round_idx < eff_max_rounds:
                    body["tools"] = anthropic_tools
                resp = await client.post(
                    f"{eff_url}/v1/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json=body,
                )
                _raise_for_ai_response_status(resp, provider_id, model)
                data = resp.json()
                usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                _record_provider_call_usage(
                    provider_id=provider_id,
                    model=model,
                    input_tokens=usage.get("input_tokens") if isinstance(usage.get("input_tokens"), int) else None,
                    output_tokens=usage.get("output_tokens") if isinstance(usage.get("output_tokens"), int) else None,
                    elapsed_seconds=time.monotonic() - t_call_start,
                )
                if data.get("stop_reason") == "max_tokens":
                    raise RuntimeError(
                        "Anthropic response was truncated (stop_reason=max_tokens); refusing to run incomplete CAD script."
                    )
                blocks = data.get("content") or []
                tool_uses = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
                if use_tools and tool_executor is not None and tool_uses and round_idx < eff_max_rounds:
                    messages.append({"role": "assistant", "content": blocks})
                    result_blocks: List[Dict[str, Any]] = []
                    for idx_tu, tu in enumerate(tool_uses):
                        _, res_json = _invoke_tool_safely(
                            tool_executor,
                            str(tu.get("name") or ""),
                            tu.get("input"),
                        )
                        result_blocks.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": str(tu.get("id") or f"toolu_{round_idx}_{idx_tu}"),
                                "content": res_json,
                            }
                        )
                    if round_idx == eff_max_rounds - 1:
                        result_blocks.append({"type": "text", "text": _FINAL_TOOL_ROUND_PROMPT})
                    messages.append({"role": "user", "content": result_blocks})
                    continue
                return "\n".join(
                    str(b.get("text") or "")
                    for b in blocks
                    if isinstance(b, dict) and b.get("type", "text") == "text"
                )
            return ""

        if provider_id == "google_gemini":
            parts: list[Dict[str, Any]] = [{"text": user_prompt}]
            for mime, b64 in img_attachments:
                parts.append({"inlineData": {"mimeType": mime, "data": b64}})
            gemini_tools = [
                {
                    "functionDeclarations": [
                        {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}
                        for t in norm_tools
                    ]
                }
            ]
            contents: List[Dict[str, Any]] = [{"role": "user", "parts": parts}]
            total_rounds = eff_max_rounds + 1 if use_tools else 1
            for round_idx in range(total_rounds):
                t_call_start = time.monotonic()
                # Gemini's thinking counts towards its reply limit, so a long think can leave no room for the script, or
                # last until the connection drops. Then ask once more with little thinking. Models without this setting answer 400: ask them plainly.
                levels: list[Optional[str]] = ["low", None] if brief_thinking else [None, "low"]
                cands: list[Dict[str, Any]] = []
                last_gemini_data: Dict[str, Any] = {}
                truncated = False
                for level in levels:
                    body = {
                        "systemInstruction": {"parts": [{"text": system_prompt}]},
                        "contents": contents,
                    }
                    if use_tools and round_idx < eff_max_rounds:
                        body["tools"] = gemini_tools
                    if level:
                        body["generationConfig"] = {"thinkingConfig": {"thinkingLevel": level}}
                    try:
                        clean_gemini_model = str(model or "").strip()
                        if clean_gemini_model.startswith("models/"):
                            clean_gemini_model = clean_gemini_model[len("models/"):]
                        quoted_gemini_model = urllib.parse.quote(clean_gemini_model, safe="")
                        resp = await client.post(
                            f"{eff_url}/models/{quoted_gemini_model}:generateContent",
                            headers={"x-goog-api-key": api_key, "content-type": "application/json"},
                            json=body,
                        )
                    except httpx.ConnectError:
                        raise
                    except httpx.TransportError as exc:
                        if level is None and levels[-1] == "low":
                            continue
                        raise RuntimeError(f"Google Gemini did not finish its answer ({type(exc).__name__}).") from exc
                    if level and resp.status_code == 400:
                        if _detect_usage_limit(_extract_http_error_snippet(resp), status_code=400) is None:
                            continue
                    _raise_for_ai_response_status(resp, provider_id, model)
                    raw_json = resp.json()
                    last_gemini_data = raw_json if isinstance(raw_json, dict) else {}
                    cands = last_gemini_data.get("candidates") or []
                    truncated = bool(cands) and str(cands[0].get("finishReason") or "").upper() == "MAX_TOKENS"
                    if not truncated or level:
                        break
                umeta = last_gemini_data.get("usageMetadata") if isinstance(last_gemini_data.get("usageMetadata"), dict) else {}
                gem_in = umeta.get("promptTokenCount") if isinstance(umeta.get("promptTokenCount"), int) else None
                gem_cand = umeta.get("candidatesTokenCount") if isinstance(umeta.get("candidatesTokenCount"), int) else None
                gem_thoughts = umeta.get("thoughtsTokenCount") if isinstance(umeta.get("thoughtsTokenCount"), int) else 0
                gem_out = (gem_cand + gem_thoughts) if gem_cand is not None else None
                _record_provider_call_usage(
                    provider_id=provider_id,
                    model=model,
                    input_tokens=gem_in,
                    output_tokens=gem_out,
                    elapsed_seconds=time.monotonic() - t_call_start,
                )
                if truncated:
                    raise RuntimeError(
                        "Google Gemini response was truncated (finishReason=MAX_TOKENS); refusing to run incomplete CAD script."
                    )
                if not cands:
                    return ""
                out_parts = ((cands[0].get("content") or {}).get("parts")) or []
                fn_calls = [
                    p["functionCall"]
                    for p in out_parts
                    if isinstance(p, dict) and isinstance(p.get("functionCall"), dict)
                ]
                if use_tools and tool_executor is not None and fn_calls and round_idx < eff_max_rounds:
                    contents.append({"role": "model", "parts": out_parts})
                    resp_parts: List[Dict[str, Any]] = []
                    for fc in fn_calls:
                        fc_name = str(fc.get("name") or "")
                        res_dict, _ = _invoke_tool_safely(tool_executor, fc_name, fc.get("args"))
                        resp_parts.append(
                            {
                                "functionResponse": {
                                    "name": fc_name,
                                    "response": res_dict,
                                }
                            }
                        )
                    if round_idx == eff_max_rounds - 1:
                        resp_parts.append({"text": _FINAL_TOOL_ROUND_PROMPT})
                    contents.append({"role": "user", "parts": resp_parts})
                    continue
                return "\n".join(str(p.get("text") or "") for p in out_parts if isinstance(p, dict) and "text" in p)
            return ""

        if provider_id == "ollama":
            user_msg: Dict[str, Any] = {"role": "user", "content": user_prompt}
            if img_attachments:
                user_msg["images"] = [b64 for _, b64 in img_attachments]
            json_format = {"format": "json"} if json_answer else {}
            ollama_tools = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["parameters"],
                    },
                }
                for t in norm_tools
            ]
            ollama_messages: List[Dict[str, Any]] = [
                {"role": "system", "content": system_prompt},
                user_msg,
            ]
            tools_active = use_tools
            total_rounds = eff_max_rounds + 1 if tools_active else 1
            for round_idx in range(total_rounds):
                t_call_start = time.monotonic()
                pass_tools = tools_active and round_idx < eff_max_rounds
                payload: Dict[str, Any] = {
                    "model": model,
                    "stream": False,
                    "messages": ollama_messages,
                }
                if pass_tools:
                    payload["tools"] = ollama_tools
                else:
                    payload.update(json_format)

                resp = await client.post(f"{eff_url}/api/chat", json=payload)

                # On round 0 HTTP 400 (unsupported tools on older/small Ollama models), fall back cleanly to single-shot
                if resp.status_code == 400 and round_idx == 0 and pass_tools:
                    if _detect_usage_limit(_extract_http_error_snippet(resp), status_code=400) is None:
                        tools_active = False
                        pass_tools = False
                        fallback_payload: Dict[str, Any] = {
                            "model": model,
                            "stream": False,
                            **json_format,
                            "messages": ollama_messages,
                        }
                        resp = await client.post(f"{eff_url}/api/chat", json=fallback_payload)

                if resp.status_code == 400 and img_attachments and round_idx == 0:
                    if _detect_usage_limit(_extract_http_error_snippet(resp), status_code=400) is None:
                        # Non-vision local Ollama coding model — fall back once to text-only prompt
                        ollama_messages = [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ]
                        retry_payload: Dict[str, Any] = {
                            "model": model,
                            "stream": False,
                            "messages": ollama_messages,
                        }
                        if pass_tools:
                            retry_payload["tools"] = ollama_tools
                        else:
                            retry_payload.update(json_format)
                        resp = await client.post(f"{eff_url}/api/chat", json=retry_payload)

                _raise_for_ai_response_status(resp, provider_id, model)
                data = resp.json()
                _record_provider_call_usage(
                    provider_id=provider_id,
                    model=model,
                    input_tokens=data.get("prompt_eval_count") if isinstance(data.get("prompt_eval_count"), int) else None,
                    output_tokens=data.get("eval_count") if isinstance(data.get("eval_count"), int) else None,
                    elapsed_seconds=time.monotonic() - t_call_start,
                )
                if str(data.get("done_reason") or "").lower() == "length":
                    raise RuntimeError(
                        "Ollama response was truncated (done_reason=length); refusing to run incomplete CAD script."
                    )
                msg = data.get("message") if isinstance(data.get("message"), dict) else {}
                tool_calls = msg.get("tool_calls") or []
                if tools_active and tool_executor is not None and tool_calls and round_idx < eff_max_rounds:
                    ollama_messages.append(
                        {
                            "role": "assistant",
                            "content": str(msg.get("content") or ""),
                            "tool_calls": tool_calls,
                        }
                    )
                    for tc in tool_calls:
                        fn = tc.get("function") if isinstance(tc, dict) and isinstance(tc.get("function"), dict) else {}
                        _, res_json = _invoke_tool_safely(
                            tool_executor,
                            str(fn.get("name") or ""),
                            fn.get("arguments"),
                        )
                        ollama_messages.append({"role": "tool", "content": res_json})
                    if round_idx == eff_max_rounds - 1:
                        ollama_messages.append({"role": "user", "content": _FINAL_TOOL_ROUND_PROMPT})
                    continue
                return str(msg.get("content") or "")
            return ""

        # OpenAI-compatible (openai, openrouter, custom_openai, lmstudio, llamacpp_vllm)
        headers = {"content-type": "application/json"}
        if api_key:
            headers["authorization"] = f"Bearer {api_key}"
        if img_attachments:
            oai_user_content: Any = [{"type": "text", "text": user_prompt}] + [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
                for mime, b64 in img_attachments
            ]
        else:
            oai_user_content = user_prompt
        oai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["parameters"],
                },
            }
            for t in norm_tools
        ]
        oai_messages: List[Dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": oai_user_content},
        ]
        tools_active = use_tools
        total_rounds = eff_max_rounds + 1 if tools_active else 1
        for round_idx in range(total_rounds):
            t_call_start = time.monotonic()
            pass_tools = tools_active and round_idx < eff_max_rounds
            oai_payload: Dict[str, Any] = {
                "model": model,
                "messages": oai_messages,
                "temperature": 0.1,
            }
            if pass_tools:
                oai_payload["tools"] = oai_tools
                oai_payload["tool_choice"] = "auto"

            resp = await client.post(
                f"{eff_url}/chat/completions",
                headers=headers,
                json=oai_payload,
            )
            if resp.status_code == 400 and round_idx == 0 and pass_tools and spec.kind == "local":
                if _detect_usage_limit(_extract_http_error_snippet(resp), status_code=400) is None:
                    tools_active = False
                    pass_tools = False
                    oai_payload.pop("tools", None)
                    oai_payload.pop("tool_choice", None)
                    resp = await client.post(
                        f"{eff_url}/chat/completions",
                        headers=headers,
                        json=oai_payload,
                    )
            if resp.status_code == 400 and img_attachments and round_idx == 0:
                if _detect_usage_limit(_extract_http_error_snippet(resp), status_code=400) is None:
                    # Text-only OpenAI-compatible endpoint — fall back once to text-only prompt
                    oai_messages = [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ]
                    retry_oai: Dict[str, Any] = {
                        "model": model,
                        "messages": oai_messages,
                        "temperature": 0.1,
                    }
                    if pass_tools:
                        retry_oai["tools"] = oai_tools
                        retry_oai["tool_choice"] = "auto"
                    resp = await client.post(
                        f"{eff_url}/chat/completions",
                        headers=headers,
                        json=retry_oai,
                    )
            _raise_for_ai_response_status(resp, provider_id, model)
            data = resp.json()
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            _record_provider_call_usage(
                provider_id=provider_id,
                model=model,
                input_tokens=usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else None,
                output_tokens=usage.get("completion_tokens") if isinstance(usage.get("completion_tokens"), int) else None,
                elapsed_seconds=time.monotonic() - t_call_start,
            )
            choices = data.get("choices") or []
            if choices and str(choices[0].get("finish_reason") or "").lower() == "length":
                raise RuntimeError(
                    f"{provider_id} response was truncated (finish_reason=length); refusing to run incomplete CAD script."
                )
            if not choices:
                return ""
            msg = choices[0].get("message") if isinstance(choices[0].get("message"), dict) else {}
            tool_calls = msg.get("tool_calls") or []
            if tools_active and tool_executor is not None and tool_calls and round_idx < eff_max_rounds:
                oai_messages.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": tool_calls,
                    }
                )
                for idx_tc, tc in enumerate(tool_calls):
                    fn = tc.get("function") if isinstance(tc, dict) and isinstance(tc.get("function"), dict) else {}
                    _, res_json = _invoke_tool_safely(
                        tool_executor,
                        str(fn.get("name") or ""),
                        fn.get("arguments"),
                    )
                    oai_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(tc.get("id") or f"call_{round_idx}_{idx_tc}"),
                            "content": res_json,
                        }
                    )
                if round_idx == eff_max_rounds - 1:
                    oai_messages.append({"role": "user", "content": _FINAL_TOOL_ROUND_PROMPT})
                continue
            return str(msg.get("content") or "")
        return ""
