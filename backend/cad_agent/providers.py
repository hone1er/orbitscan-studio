# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan CAD Agent — AI provider specifications, URL/CLI helpers, photo consent, and direct provider calls."""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

import httpx

from backend.cad_adapters import (
    ADAPTER_SPECS,
    ALLOWED_HTTP_CAD_SETTINGS_KEYS,
    adapter_supports_direct_script,
    cad_code_exec_source,
    is_cad_code_exec_enabled,
)
from backend.security import validate_outbound_url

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
        valid = validate_outbound_url(url, allow_loopback=False).rstrip("/")
        parsed = urllib.parse.urlparse(valid)
        if parsed.scheme.lower() != "https":
            raise ValueError("Cloud AI provider base_url must use https://")
        if provider_id == "google_gemini":
            host = (parsed.hostname or "").strip().lower()
            if host != "generativelanguage.googleapis.com":
                raise ValueError(
                    "Google Gemini must strictly use the official Gemini Developer API host "
                    "'generativelanguage.googleapis.com' (unofficial OAuth/Cloud Code/proxy/Vertex URLs are rejected for TOS safety)."
                )
            if parsed.port not in (None, 443):
                raise ValueError("Google Gemini base_url must not use a non-standard port")
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("Google Gemini base_url must not contain userinfo credentials")
            if parsed.query or parsed.fragment or "?" in valid or "#" in valid:
                raise ValueError("Google Gemini base_url must not contain query parameters or fragments")
            clean_path = parsed.path.rstrip("/")
            if clean_path not in ("/v1", "/v1beta"):
                raise ValueError(
                    "Google Gemini base_url path must be '/v1' or '/v1beta' "
                    "(e.g. https://generativelanguage.googleapis.com/v1beta)"
                )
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
})

ALLOWED_RESUME_POST_KEYS = frozenset({"ai_provider", "model", "notes", "include_scan_photos"})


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
        "recent_models": _sanitize_recent_models(raw.get("recent_models")),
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
) -> str:
    """Call configured Cloud or Local AI provider to generate or revise a parametric CAD script.

    When `image_paths` is supplied (e.g. a user-annotated render PNG), attaches the images via each
    provider's native multimodal format so the model directly sees red/yellow/cyan callout circles.
    Local servers that reject image inputs automatically fall back once to text-only.
    `brief_thinking` limits how long Gemini reasons before it answers; other providers ignore it.
    `json_answer` makes Ollama answer in JSON, which small local models need; other providers ignore it.
    """
    spec = PROVIDER_SPECS[provider_id]
    eff_url = _validate_provider_url(provider_id, base_url)
    if spec.requires_api_key and not api_key:
        raise RuntimeError(f"API key is required for provider '{provider_id}'")

    img_attachments = _encode_image_attachments(image_paths)

    # The answer arrives in one piece, and thinking models can take over 5 minutes to correct a shape from pictures.
    timeout = httpx.Timeout(connect=15.0, read=600.0, write=30.0, pool=15.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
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
            resp = await client.post(
                f"{eff_url}/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": 16384,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": user_content}],
                },
            )
            _raise_for_ai_response_status(resp, provider_id, model)
            data = resp.json()
            if data.get("stop_reason") == "max_tokens":
                raise RuntimeError(
                    "Anthropic response was truncated (stop_reason=max_tokens); refusing to run incomplete CAD script."
                )
            blocks = data.get("content") or []
            return "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict))

        if provider_id == "google_gemini":
            parts: list[Dict[str, Any]] = [{"text": user_prompt}]
            for mime, b64 in img_attachments:
                parts.append({"inlineData": {"mimeType": mime, "data": b64}})
            # Gemini's thinking counts towards its reply limit, so a long think can leave no room for the script, or
            # last until the connection drops. Then ask once more with little thinking. Models without this setting answer 400: ask them plainly.
            levels: list[Optional[str]] = ["low", None] if brief_thinking else [None, "low"]
            cands: list[Dict[str, Any]] = []
            truncated = False
            for level in levels:
                body: Dict[str, Any] = {
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": parts}],
                }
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
                cands = resp.json().get("candidates") or []
                truncated = bool(cands) and str(cands[0].get("finishReason") or "").upper() == "MAX_TOKENS"
                if not truncated or level:
                    break
            if truncated:
                raise RuntimeError(
                    "Google Gemini response was truncated (finishReason=MAX_TOKENS); refusing to run incomplete CAD script."
                )
            if not cands:
                return ""
            out_parts = ((cands[0].get("content") or {}).get("parts")) or []
            return "\n".join(str(p.get("text") or "") for p in out_parts if isinstance(p, dict))

        if provider_id == "ollama":
            user_msg: Dict[str, Any] = {"role": "user", "content": user_prompt}
            if img_attachments:
                user_msg["images"] = [b64 for _, b64 in img_attachments]
            json_format = {"format": "json"} if json_answer else {}
            resp = await client.post(
                f"{eff_url}/api/chat",
                json={
                    "model": model,
                    "stream": False,
                    **json_format,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        user_msg,
                    ],
                },
            )
            if resp.status_code == 400 and img_attachments:
                if _detect_usage_limit(_extract_http_error_snippet(resp), status_code=400) is None:
                    # Non-vision local Ollama coding model — fall back once to text-only prompt
                    resp = await client.post(
                        f"{eff_url}/api/chat",
                        json={
                            "model": model,
                            "stream": False,
                            **json_format,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                        },
                    )
            _raise_for_ai_response_status(resp, provider_id, model)
            data = resp.json()
            if str(data.get("done_reason") or "").lower() == "length":
                raise RuntimeError(
                    "Ollama response was truncated (done_reason=length); refusing to run incomplete CAD script."
                )
            return str((data.get("message") or {}).get("content") or "")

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
        resp = await client.post(
            f"{eff_url}/chat/completions",
            headers=headers,
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": oai_user_content},
                ],
                "temperature": 0.1,
            },
        )
        if resp.status_code == 400 and img_attachments:
            if _detect_usage_limit(_extract_http_error_snippet(resp), status_code=400) is None:
                # Text-only OpenAI-compatible endpoint — fall back once to text-only prompt
                resp = await client.post(
                    f"{eff_url}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        "temperature": 0.1,
                    },
                )
        _raise_for_ai_response_status(resp, provider_id, model)
        data = resp.json()
        choices = data.get("choices") or []
        if choices and str(choices[0].get("finish_reason") or "").lower() == "length":
            raise RuntimeError(
                f"{provider_id} response was truncated (finish_reason=length); refusing to run incomplete CAD script."
            )
        if not choices:
            return ""
        return str((choices[0].get("message") or {}).get("content") or "")
