# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan CAD Agent — Dynamic model discovery, TTL caching, public release catalog, and status payload."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import subprocess
import time
from datetime import datetime
from typing import Any, Dict, Optional, Sequence, Tuple

import httpx

from backend.cad_adapters import cad_code_exec_source, is_cad_code_exec_enabled, list_cad_adapters

from backend.cad_agent.store import (
    ROOT_DIR,
    SKILL_MD_PATH,
    _ASCII_CTRL_RE,
    _JOBS,
    _config_path,
    _load_persisted_jobs,
    _load_raw_config,
    _now_iso,
)
from backend.cad_agent.diagnostics import _enrich_job_live_timings
from backend.cad_agent.providers import (
    LIVE_DISCOVERY_PROVIDERS,
    PROVIDER_SPECS,
    ROLLING_ALIAS_PROVIDERS,
    _active_external_mcp_agent,
    _find_claude_bin,
    _find_ollama_bin,
    _find_opencode_bin,
    _find_t3_bin,
    _public_config_view,
    _sanitize_model_id,
    _sanitize_recent_models,
    _t3_subprocess_env,
)

_MODEL_CATALOG_TTL_S = 300.0

_PUBLIC_CATALOG_TTL_S = 900.0

_PUBLIC_OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

_MAX_MODEL_CACHE_ENTRIES = 64

_MAX_MODEL_RESPONSE_BYTES = 4 * 1024 * 1024

_VALID_MODEL_SOURCES = frozenset({"live", "recent", "alias", "fallback"})

_OPENAI_NON_CHAT_TOKENS: Tuple[str, ...] = (
    "embedding",
    "whisper",
    "tts",
    "dall-e",
    "moderation",
    "realtime",
    "audio",
    "transcribe",
    "image",
    "sora",
    "babbage",
    "davinci",
    "search-api",
)

_GEMINI_EXCLUDED_TOKENS: Tuple[str, ...] = ("embedding", "aqa", "imagen", "veo", "tts")

_PUBLIC_GEMINI_EXCLUDED_TOKENS: Tuple[str, ...] = ("embedding", "aqa", "imagen", "veo", "tts", "nano-banana")

_OPENROUTER_FLAGSHIP_PREFIXES: Tuple[str, ...] = (
    "anthropic/",
    "openai/",
    "google/",
    "qwen/",
    "deepseek/",
    "x-ai/",
    "meta-llama/",
)

# In-memory 300s TTL cache for discovered model catalogs.
# Keyed by (provider_id, effective_base_url, sha256(api_key)[:16]) — never stores raw API keys.
_MODEL_CATALOG_CACHE: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

# Single bounded in-memory 900s TTL cache for the unauthenticated public release directory.
_PUBLIC_CATALOG_CACHE: Dict[str, Any] = {}


def _list_opencode_models_sync(oc_bin: str) -> list[str]:
    try:
        p = subprocess.run(
            [oc_bin, "models"],
            env=_t3_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=5.0,
            shell=False,
        )
        if p.returncode != 0:
            return []
        out: list[str] = []
        seen: set[str] = set()
        for line in (p.stdout or "").splitlines():
            s = _ASCII_CTRL_RE.sub("", line).strip()[:160]
            if (
                s
                and "/" in s
                and not s.startswith("-")
                and not s.startswith(("USAGE", "DESCRIPTION", "ERROR", "WARN"))
                and s not in seen
            ):
                seen.add(s)
                out.append(s)
                if len(out) >= 150:
                    break
        return out
    except Exception:
        return []


def _parse_unix_timestamp(raw: Any) -> Optional[int]:
    """Parse an integer/float unix timestamp (seconds or ms) or ISO-8601 string into unix seconds."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if not math.isfinite(val) or val <= 0:
            return None
        ts = int(val)
        if ts > 10_000_000_000:
            ts //= 1000
        return ts if ts > 0 else None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            ts = int(dt.timestamp())
            return ts if ts > 0 else None
        except ValueError:
            return None
    return None


def _sanitize_model_item(
    model_id: Any,
    label: Any = None,
    source: str = "live",
    group: Any = None,
    created: Any = None,
) -> Optional[Dict[str, Any]]:
    """Build a sanitized model catalog item matching the locked backend<->frontend contract."""
    clean_id = _sanitize_model_id(model_id)
    if not clean_id:
        return None
    eff_source = source if source in _VALID_MODEL_SOURCES else "fallback"
    item: Dict[str, Any] = {
        "id": clean_id,
        "source": eff_source,
    }
    if isinstance(label, str):
        clean_label = _ASCII_CTRL_RE.sub("", label).strip()[:200]
        if clean_label:
            item["label"] = clean_label
    if isinstance(group, str):
        clean_group = _ASCII_CTRL_RE.sub("", group).strip()[:80]
        if clean_group:
            item["group"] = clean_group
    ts = _parse_unix_timestamp(created)
    if ts is not None:
        item["created"] = ts
    return item


def _infer_model_group(provider_id: str, model_id: str) -> Optional[str]:
    if provider_id == "t3_code" and ":" in model_id:
        return model_id.split(":", 1)[0].strip() or None
    if provider_id in ("openrouter", "opencode") and "/" in model_id:
        return model_id.split("/", 1)[0].strip() or None
    return None


def _provider_alias_items(provider_id: str) -> list[Dict[str, Any]]:
    if provider_id == "claude_code":
        specs = (
            ("sonnet", "Claude Sonnet (Always Latest)"),
            ("opus", "Claude Opus (Always Latest)"),
            ("haiku", "Claude Haiku (Always Latest)"),
            ("default", "Claude Code Default"),
        )
        return [
            item
            for mid, lbl in specs
            if (item := _sanitize_model_item(mid, label=lbl, source="alias")) is not None
        ]
    if provider_id == "t3_code":
        auto_item = _sanitize_model_item("auto", label="T3 Project Default (Auto)", source="alias")
        return [auto_item] if auto_item is not None else []
    return []


def _provider_fallback_items(provider_id: str) -> list[Dict[str, Any]]:
    spec = PROVIDER_SPECS.get(provider_id)
    if spec is None:
        return []
    out: list[Dict[str, Any]] = []
    for mid in spec.models:
        label = "External MCP Agent" if (provider_id == "external_agent" and mid == "external-mcp-agent") else None
        item = _sanitize_model_item(
            mid,
            label=label,
            source="fallback",
            group=_infer_model_group(provider_id, mid),
        )
        if item is not None:
            out.append(item)
    return out


def _merge_model_catalog_items(
    provider_id: str,
    recent_ids: Sequence[str],
    live_items: Sequence[Dict[str, Any]],
) -> list[Dict[str, Any]]:
    """Merge recent (promoted to live if present in live) -> live -> alias -> fallback, deduplicated by id."""
    sanitized_live: list[Dict[str, Any]] = []
    live_by_id: Dict[str, Dict[str, Any]] = {}
    for raw_item in live_items:
        if not isinstance(raw_item, dict):
            continue
        item = _sanitize_model_item(
            raw_item.get("id"),
            label=raw_item.get("label"),
            source="live",
            group=raw_item.get("group") or _infer_model_group(provider_id, str(raw_item.get("id") or "")),
            created=raw_item.get("created"),
        )
        if item is not None and item["id"] not in live_by_id:
            live_by_id[item["id"]] = item
            sanitized_live.append(item)

    alias_items = _provider_alias_items(provider_id)
    alias_by_id = {item["id"]: item for item in alias_items}
    fallback_items = _provider_fallback_items(provider_id)
    fallback_by_id = {item["id"]: item for item in fallback_items}

    merged: list[Dict[str, Any]] = []
    seen: set[str] = set()

    for raw_recent in recent_ids:
        rid = _sanitize_model_id(raw_recent)
        if not rid or rid in seen:
            continue
        if rid in live_by_id:
            merged.append(dict(live_by_id[rid]))
        else:
            ref = alias_by_id.get(rid) or fallback_by_id.get(rid)
            rec_item = _sanitize_model_item(
                rid,
                label=ref.get("label") if ref else None,
                source="recent",
                group=(ref.get("group") if ref else None) or _infer_model_group(provider_id, rid),
            )
            if rec_item is not None:
                merged.append(rec_item)
        seen.add(rid)

    for item in sanitized_live:
        if item["id"] not in seen:
            merged.append(dict(item))
            seen.add(item["id"])

    for item in alias_items:
        if item["id"] not in seen:
            merged.append(dict(item))
            seen.add(item["id"])

    for item in fallback_items:
        if item["id"] not in seen:
            merged.append(dict(item))
            seen.add(item["id"])

    return merged


def _model_cache_key(provider_id: str, effective_base_url: str, eff_key: str) -> Tuple[str, str, str]:
    key_hash = hashlib.sha256(str(eff_key or "").encode("utf-8")).hexdigest()[:16]
    return (provider_id, str(effective_base_url or "").strip().rstrip("/"), key_hash)


def _get_cached_model_entry(provider_id: str, effective_base_url: str, eff_key: str) -> Optional[Dict[str, Any]]:
    ckey = _model_cache_key(provider_id, effective_base_url, eff_key)
    entry = _MODEL_CATALOG_CACHE.get(ckey)
    if not isinstance(entry, dict):
        return None
    if (time.time() - float(entry.get("fetched_epoch") or 0.0)) >= _MODEL_CATALOG_TTL_S:
        _MODEL_CATALOG_CACHE.pop(ckey, None)
        return None
    return {
        "fetched_epoch": float(entry["fetched_epoch"]),
        "fetched_at": str(entry.get("fetched_at") or _now_iso()),
        "live": bool(entry.get("live", False)),
        "items": [dict(x) for x in (entry.get("items") or []) if isinstance(x, dict)],
        "note": str(entry.get("note") or ""),
        "warning": entry.get("warning"),
    }


def _set_cached_model_entry(
    provider_id: str,
    effective_base_url: str,
    eff_key: str,
    *,
    live: bool,
    items: Sequence[Dict[str, Any]],
    note: str,
    warning: Optional[str] = None,
    fetched_at: Optional[str] = None,
) -> Dict[str, Any]:
    ckey = _model_cache_key(provider_id, effective_base_url, eff_key)
    now_ts = time.time()
    if len(_MODEL_CATALOG_CACHE) >= _MAX_MODEL_CACHE_ENTRIES and ckey not in _MODEL_CATALOG_CACHE:
        for k in list(_MODEL_CATALOG_CACHE.keys()):
            if (now_ts - float(_MODEL_CATALOG_CACHE[k].get("fetched_epoch") or 0.0)) >= _MODEL_CATALOG_TTL_S:
                _MODEL_CATALOG_CACHE.pop(k, None)
        while len(_MODEL_CATALOG_CACHE) >= _MAX_MODEL_CACHE_ENTRIES:
            oldest_k = min(
                _MODEL_CATALOG_CACHE,
                key=lambda k: float(_MODEL_CATALOG_CACHE[k].get("fetched_epoch") or 0.0),
            )
            _MODEL_CATALOG_CACHE.pop(oldest_k, None)
    rec = {
        "fetched_epoch": now_ts,
        "fetched_at": fetched_at or _now_iso(),
        "live": bool(live),
        "items": [dict(x) for x in items if isinstance(x, dict)],
        "note": note,
        "warning": warning,
    }
    _MODEL_CATALOG_CACHE[ckey] = rec
    return rec


def _parse_anthropic_models_payload(data: Any) -> list[Dict[str, Any]]:
    raw_list = (data.get("data") if isinstance(data, dict) else None) or []
    if not isinstance(raw_list, list):
        return []
    parsed: list[Tuple[int, int, Dict[str, Any]]] = []
    for idx, m in enumerate(raw_list):
        if not isinstance(m, dict):
            continue
        item = _sanitize_model_item(
            m.get("id"),
            label=m.get("display_name"),
            source="live",
            created=m.get("created_at") if m.get("created_at") is not None else m.get("created"),
        )
        if item is not None:
            parsed.append((int(item.get("created") or 0), -idx, item))
    parsed.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [t[2] for t in parsed[:100]]


def _parse_openai_models_payload(data: Any) -> list[Dict[str, Any]]:
    raw_list = (data.get("data") if isinstance(data, dict) else None) or []
    if not isinstance(raw_list, list):
        return []
    all_items: list[Dict[str, Any]] = []
    filtered: list[Dict[str, Any]] = []
    for m in raw_list:
        if not isinstance(m, dict):
            continue
        item = _sanitize_model_item(
            m.get("id"),
            source="live",
            created=m.get("created"),
        )
        if item is None:
            continue
        all_items.append(item)
        low_id = item["id"].lower()
        if not any(tok in low_id for tok in _OPENAI_NON_CHAT_TOKENS):
            filtered.append(item)
    chosen = filtered if filtered else all_items
    chosen.sort(key=lambda x: (-int(x.get("created") or 0), x["id"].lower()))
    return chosen[:100]


def _gemini_version_sort_key(model_id: str) -> Tuple[Tuple[int, ...], int, str]:
    low = model_id.lower()
    nums = [int(n) for n in re.findall(r"\d+", low)[:3]]
    while len(nums) < 3:
        nums.append(0)
    tier = 4 if "neon" in low else 3 if "ultra" in low else 2 if "pro" in low else 1 if ("carbon" in low or "flash" in low) else 0
    return (tuple(nums), tier, low)


def _parse_google_gemini_models_payload(data: Any) -> list[Dict[str, Any]]:
    raw_list = (data.get("models") if isinstance(data, dict) else None) or []
    if not isinstance(raw_list, list):
        return []
    out: list[Dict[str, Any]] = []
    for m in raw_list:
        if not isinstance(m, dict):
            continue
        raw_name = str(m.get("name") or "").removeprefix("models/")
        low_name = raw_name.lower()
        if not low_name.startswith("gemini-"):
            continue
        if any(tok in low_name for tok in _GEMINI_EXCLUDED_TOKENS):
            continue
        methods = m.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            continue
        item = _sanitize_model_item(
            raw_name,
            label=m.get("displayName"),
            source="live",
        )
        if item is not None:
            out.append(item)
    out.sort(key=lambda x: _gemini_version_sort_key(x["id"]), reverse=True)
    return out[:100]


def _parse_openrouter_models_payload(data: Any) -> list[Dict[str, Any]]:
    raw_list = (data.get("data") if isinstance(data, dict) else None) or []
    if not isinstance(raw_list, list):
        return []
    out: list[Dict[str, Any]] = []
    for m in raw_list:
        if not isinstance(m, dict):
            continue
        arch = m.get("architecture")
        if isinstance(arch, dict):
            out_mods = arch.get("output_modalities")
            if isinstance(out_mods, list) and out_mods:
                if "text" not in [str(x).lower() for x in out_mods]:
                    continue
            else:
                mod_str = arch.get("modality")
                if isinstance(mod_str, str) and "->" in mod_str:
                    if "text" not in mod_str.split("->", 1)[1].lower():
                        continue
        mid = str(m.get("id") or "")
        item = _sanitize_model_item(
            mid,
            label=m.get("name"),
            source="live",
            group=_infer_model_group("openrouter", mid),
            created=m.get("created"),
        )
        if item is not None:
            out.append(item)

    def _or_sort_key(item: Dict[str, Any]) -> Tuple[int, int, int, str]:
        low = item["id"].lower()
        rank = len(_OPENROUTER_FLAGSHIP_PREFIXES)
        for i, prefix in enumerate(_OPENROUTER_FLAGSHIP_PREFIXES):
            if low.startswith(prefix):
                rank = i
                break
        is_non_flagship = 0 if rank < len(_OPENROUTER_FLAGSHIP_PREFIXES) else 1
        return (is_non_flagship, -int(item.get("created") or 0), rank, low)

    out.sort(key=_or_sort_key)
    return out[:150]


def _parse_custom_openai_models_payload(data: Any) -> list[Dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    raw_list = data.get("data")
    if not isinstance(raw_list, list):
        raw_list = data.get("models")
    if not isinstance(raw_list, list):
        return []
    out: list[Dict[str, Any]] = []
    for m in raw_list:
        if isinstance(m, str):
            item = _sanitize_model_item(m, source="live")
        elif isinstance(m, dict):
            item = _sanitize_model_item(
                m.get("id") or m.get("name"),
                label=m.get("display_name") or m.get("name") if m.get("id") else None,
                source="live",
                created=m.get("created"),
            )
        else:
            item = None
        if item is not None:
            out.append(item)
    return out[:100]


def _parse_ollama_models_payload(data: Any) -> list[Dict[str, Any]]:
    raw_list = (data.get("models") if isinstance(data, dict) else None) or []
    if not isinstance(raw_list, list):
        return []
    out: list[Dict[str, Any]] = []
    for m in raw_list:
        if not isinstance(m, dict):
            continue
        name = _sanitize_model_id(m.get("name"))
        if not name:
            continue
        details = m.get("details") if isinstance(m.get("details"), dict) else {}
        param_size = _ASCII_CTRL_RE.sub("", str(details.get("parameter_size") or "")).strip()[:32]
        label = f"{name} ({param_size})" if param_size else None
        item = _sanitize_model_item(
            name,
            label=label,
            source="live",
            created=m.get("modified_at"),
        )
        if item is not None:
            out.append(item)
    return out[:100]


def _parse_openai_compat_models_payload(data: Any) -> list[Dict[str, Any]]:
    raw_list = (data.get("data") if isinstance(data, dict) else None) or []
    if not isinstance(raw_list, list):
        return []
    out: list[Dict[str, Any]] = []
    for m in raw_list:
        if not isinstance(m, dict):
            continue
        item = _sanitize_model_item(m.get("id"), source="live", created=m.get("created"))
        if item is not None:
            out.append(item)
    return out[:100]


def _extract_t3_models_from_threads(parsed: Any) -> Tuple[Optional[int], list[Dict[str, Any]]]:
    """Extract thread count and unique `providerInstanceId:model` items sorted by updatedAt desc."""
    threads: Optional[list[Any]] = None
    if isinstance(parsed, list):
        threads = parsed
    elif isinstance(parsed, dict) and isinstance(parsed.get("threads"), list):
        threads = parsed["threads"]
    if threads is None:
        return None, []
    by_id: Dict[str, Tuple[int, Dict[str, Any]]] = {}
    for th in threads:
        if not isinstance(th, dict):
            continue
        ms = th.get("modelSelection") if isinstance(th.get("modelSelection"), dict) else {}
        prov_raw = (
            th.get("providerInstanceId")
            or th.get("provider")
            or ms.get("providerInstanceId")
            or ms.get("provider")
            or ""
        )
        model_raw = th.get("model") or ms.get("model") or ""
        prov = _sanitize_model_id(str(prov_raw)) if prov_raw else ""
        mod = _sanitize_model_id(str(model_raw)) if model_raw else ""
        if not mod:
            continue
        if ":" in mod and not prov:
            prov_part, slug_part = mod.split(":", 1)
            prov = prov_part.strip()
            mod = slug_part.strip()
        if not prov or not mod:
            continue
        full_id = mod if mod.startswith(f"{prov}:") else f"{prov}:{mod}"
        updated_ts = _parse_unix_timestamp(
            th.get("updatedAt") or th.get("updated_at") or th.get("createdAt") or th.get("created_at")
        )
        item = _sanitize_model_item(full_id, source="live", group=prov, created=updated_ts)
        if item is None:
            continue
        prev = by_id.get(item["id"])
        score = int(updated_ts or 0)
        if prev is None or score > prev[0]:
            by_id[item["id"]] = (score, item)
    ordered = sorted(by_id.values(), key=lambda pair: (-pair[0], pair[1]["id"].lower()))
    return len(threads), [pair[1] for pair in ordered]


def _probe_t3_threads_sync(
    t3_bin: str,
    *,
    include_status_fallback: bool = False,
) -> Tuple[bool, Optional[int], list[Dict[str, Any]]]:
    """Query T3 Code CLI for live threads and extract discovered `provider:model` entries."""
    t3_env = _t3_subprocess_env()
    for args in (
        [t3_bin, "thread", "list", "--project", str(ROOT_DIR), "--json"],
        [t3_bin, "thread", "list", "--json"],
    ):
        try:
            proc = subprocess.run(
                args,
                env=t3_env,
                capture_output=True,
                text=True,
                timeout=4.0,
                shell=False,
            )
            if proc.returncode == 0:
                cnt: Optional[int] = None
                items: list[Dict[str, Any]] = []
                try:
                    parsed = json.loads(proc.stdout or "[]")
                    cnt, items = _extract_t3_models_from_threads(parsed)
                except json.JSONDecodeError:
                    pass
                return True, cnt, items
        except Exception:
            pass
    if include_status_fallback:
        try:
            p_stat = subprocess.run(
                [t3_bin, "status"],
                env=t3_env,
                capture_output=True,
                text=True,
                timeout=4.0,
                shell=False,
            )
            if p_stat.returncode == 0:
                return True, None, []
        except Exception:
            pass
    return False, None, []


def _discover_t3_live_models_sync(
    t3_bin: Optional[str],
    *,
    include_status_fallback: bool = False,
    opencode_models: Optional[Sequence[str]] = None,
) -> Tuple[bool, Optional[int], list[Dict[str, Any]]]:
    """Discover live T3 Code models from `t3 thread list --json` plus optional `opencode:<slug>` (cap 30)."""
    reachable = False
    thread_count: Optional[int] = None
    items: list[Dict[str, Any]] = []
    seen: set[str] = set()
    if t3_bin:
        reachable, thread_count, t3_items = _probe_t3_threads_sync(
            t3_bin, include_status_fallback=include_status_fallback
        )
        for item in t3_items:
            if item["id"] not in seen:
                seen.add(item["id"])
                items.append(item)
    if opencode_models is None:
        oc_bin = _find_opencode_bin()
        oc_list: Sequence[str] = _list_opencode_models_sync(oc_bin)[:30] if oc_bin else ()
    else:
        oc_list = list(opencode_models)[:30]
    for slug in oc_list:
        item = _sanitize_model_item(f"opencode:{slug}", source="live", group="opencode")
        if item is not None and item["id"] not in seen:
            seen.add(item["id"])
            items.append(item)
    return reachable, thread_count, items


def _build_status_model_items(provider_id: str, raw_cfg: Dict[str, Any]) -> list[Dict[str, Any]]:
    """Non-blocking merge of any already-cached live models + recent + aliases + fallback seeds."""
    p_spec = PROVIDER_SPECS[provider_id]
    recent_map = _sanitize_recent_models(raw_cfg.get("recent_models"))
    recent_ids = recent_map.get(provider_id, [])
    if provider_id == raw_cfg.get("ai_provider"):
        eff_url = str(raw_cfg.get("base_url") or p_spec.default_base_url).strip().rstrip("/")
        eff_key = str(raw_cfg.get("api_key") or "")
    else:
        eff_url = p_spec.default_base_url.strip().rstrip("/")
        eff_key = ""
    cached_entry = _get_cached_model_entry(provider_id, eff_url, eff_key)
    live_items = cached_entry["items"] if cached_entry else []
    return _merge_model_catalog_items(provider_id, recent_ids, live_items)


async def _fetch_bounded_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: int = _MAX_MODEL_RESPONSE_BYTES,
) -> Tuple[int, Any]:
    """GET a JSON payload while capping total bytes read to `max_bytes` (default 4 MiB)."""
    stream_fn = getattr(client, "stream", None)
    if callable(stream_fn):
        async with stream_fn("GET", url, params=params, headers=headers) as resp:
            status = int(resp.status_code)
            if status != 200:
                return status, None
            raw_cl = resp.headers.get("content-length") if getattr(resp, "headers", None) else None
            if raw_cl is not None:
                try:
                    cl_int = int(raw_cl)
                except ValueError:
                    cl_int = -1
                if cl_int > max_bytes:
                    raise ValueError(f"Model catalog response exceeded {max_bytes} byte limit.")
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                if len(buf) + len(chunk) > max_bytes:
                    raise ValueError(f"Model catalog response exceeded {max_bytes} byte limit.")
                buf.extend(chunk)
            return status, json.loads(buf.decode("utf-8"))

    req_kwargs: Dict[str, Any] = {}
    if params is not None:
        req_kwargs["params"] = params
    if headers is not None:
        req_kwargs["headers"] = headers
    resp = await client.get(url, **req_kwargs)
    status = int(resp.status_code)
    if status != 200:
        return status, None
    raw_content = getattr(resp, "content", None)
    if raw_content is not None and len(raw_content) > max_bytes:
        raise ValueError(f"Model catalog response exceeded {max_bytes} byte limit.")
    return status, resp.json()


async def _fetch_public_release_catalog(*, refresh: bool = False) -> list[Dict[str, Any]]:
    """Fetch unauthenticated public model release entries from OpenRouter with 900s TTL cache.

    Sends ZERO API keys and ZERO user headers, enforces `follow_redirects=False` and bounded
    reads (`_MAX_MODEL_RESPONSE_BYTES`), and degrades gracefully to `[]` on any error.
    """
    if not refresh:
        cached_entries = _PUBLIC_CATALOG_CACHE.get("entries")
        fetched_epoch = float(_PUBLIC_CATALOG_CACHE.get("fetched_epoch") or 0.0)
        if isinstance(cached_entries, list) and (time.time() - fetched_epoch) < _PUBLIC_CATALOG_TTL_S:
            return [dict(e) for e in cached_entries if isinstance(e, dict)]

    timeout = httpx.Timeout(connect=3.0, read=8.0, write=5.0, pool=3.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            status, payload_json = await _fetch_bounded_json(
                client,
                _PUBLIC_OPENROUTER_MODELS_URL,
                headers=None,
                max_bytes=_MAX_MODEL_RESPONSE_BYTES,
            )
            if status != 200 or not isinstance(payload_json, dict):
                return []
            raw_list = payload_json.get("data")
            if not isinstance(raw_list, list):
                return []
            entries = [dict(e) for e in raw_list if isinstance(e, dict)]
            if entries:
                _PUBLIC_CATALOG_CACHE.clear()
                _PUBLIC_CATALOG_CACHE["fetched_epoch"] = time.time()
                _PUBLIC_CATALOG_CACHE["entries"] = entries
            return entries
    except Exception:
        return []


def _extract_public_anthropic_models(raw_entries: Sequence[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Normalize `anthropic/claude-*` public catalog entries into Anthropic release IDs sorted newest first."""
    candidates: list[Tuple[int, int, Dict[str, Any]]] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            continue
        raw_id = str(entry.get("id") or "").strip()
        if not raw_id.startswith("anthropic/claude-") or ":" in raw_id:
            continue
        slug = raw_id[len("anthropic/"):]
        norm_id = re.sub(r"(?<=\d)\.(?=\d)", "-", slug)
        raw_name = entry.get("name")
        label = raw_name.removeprefix("Anthropic: ").strip() if isinstance(raw_name, str) else None
        item = _sanitize_model_item(
            norm_id,
            label=label,
            source="live",
            created=entry.get("created"),
        )
        if item is not None:
            candidates.append((int(item.get("created") or 0), -idx, item))
    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
    out: list[Dict[str, Any]] = []
    for _ts, _neg_idx, item in candidates:
        if item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
            if len(out) >= 25:
                break
    return out


def _extract_public_google_gemini_models(raw_entries: Sequence[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Normalize `google/gemini-*` public catalog entries sorted newest first (excluding non-chat models)."""
    candidates: list[Tuple[int, int, Dict[str, Any]]] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            continue
        raw_id = str(entry.get("id") or "").strip()
        low_id = raw_id.lower()
        if not low_id.startswith("google/gemini-") or ":" in raw_id:
            continue
        if any(tok in low_id for tok in _PUBLIC_GEMINI_EXCLUDED_TOKENS):
            continue
        slug = raw_id[len("google/"):]
        raw_name = entry.get("name")
        label = raw_name.removeprefix("Google: ").strip() if isinstance(raw_name, str) else None
        item = _sanitize_model_item(
            slug,
            label=label,
            source="live",
            created=entry.get("created"),
        )
        if item is not None:
            candidates.append((int(item.get("created") or 0), -idx, item))
    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
    out: list[Dict[str, Any]] = []
    for _ts, _neg_idx, item in candidates:
        if item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
            if len(out) >= 15:
                break
    return out


async def _discover_provider_models(
    ai_provider: str,
    base_url: str,
    api_key: str,
    *,
    recent_ids: Sequence[str] = (),
    refresh: bool = False,
) -> Dict[str, Any]:
    """Discover available models for `ai_provider` with 300s TTL caching and safe fallback merging."""
    p_spec = PROVIDER_SPECS[ai_provider]
    eff_url = str(base_url or "").strip().rstrip("/")
    eff_key = str(api_key or "").strip()

    def _response(
        *,
        live: bool,
        cached: bool,
        needs_api_key: bool,
        fetched_at: str,
        note: str,
        warning: Optional[str],
        live_items: Sequence[Dict[str, Any]],
    ) -> Dict[str, Any]:
        merged = _merge_model_catalog_items(ai_provider, recent_ids, live_items)
        if live:
            top_source = "live"
        elif ai_provider in ROLLING_ALIAS_PROVIDERS:
            top_source = "alias"
        elif any(m.get("source") == "recent" for m in merged):
            top_source = "recent"
        else:
            top_source = "fallback"
        return {
            "ok": True,
            "provider": ai_provider,
            "live": bool(live),
            "cached": bool(cached),
            "source": top_source,
            "needs_api_key": bool(needs_api_key),
            "fetched_at": fetched_at,
            "note": note,
            "warning": warning,
            "models": merged,
            "model_ids": [m["id"] for m in merged],
        }

    # Static provider (no live discovery)
    if ai_provider == "external_agent":
        return _response(
            live=False,
            cached=False,
            needs_api_key=False,
            fetched_at=_now_iso(),
            note="External MCP agent selects its own model in the host client.",
            warning=None,
            live_items=(),
        )

    # Return fresh cached live discovery unless refresh=True
    if not refresh:
        cached_entry = _get_cached_model_entry(ai_provider, eff_url, eff_key)
        if cached_entry is not None:
            return _response(
                live=cached_entry["live"],
                cached=True,
                needs_api_key=False,
                fetched_at=cached_entry["fetched_at"],
                note=cached_entry["note"],
                warning=cached_entry["warning"],
                live_items=cached_entry["items"],
            )

    if ai_provider == "claude_code":
        raw_catalog = await _fetch_public_release_catalog(refresh=refresh)
        live_items = _extract_public_anthropic_models(raw_catalog)
        fetched_at = _now_iso()
        if live_items:
            note = (
                f"Fetched {len(live_items)} live Claude release(s) + rolling aliases "
                "(opus/sonnet/haiku always track latest)."
            )
            _set_cached_model_entry(
                ai_provider,
                eff_url,
                eff_key,
                live=True,
                items=live_items,
                note=note,
                fetched_at=fetched_at,
            )
            return _response(
                live=True,
                cached=False,
                needs_api_key=False,
                fetched_at=fetched_at,
                note=note,
                warning=None,
                live_items=live_items,
            )
        return _response(
            live=False,
            cached=False,
            needs_api_key=False,
            fetched_at=fetched_at,
            note="Claude Code uses rolling model aliases (sonnet, opus, haiku, default).",
            warning=None,
            live_items=(),
        )

    # Local CLI harness discovery
    if ai_provider == "opencode":
        oc_bin = _find_opencode_bin()
        if not oc_bin:
            return _response(
                live=False,
                cached=False,
                needs_api_key=False,
                fetched_at=_now_iso(),
                note="OpenCode CLI not found; showing seed models.",
                warning="OpenCode CLI ('opencode') is not installed or not on PATH.",
                live_items=(),
            )
        oc_models = await asyncio.to_thread(_list_opencode_models_sync, oc_bin)
        live_items = [
            item
            for slug in oc_models
            if (item := _sanitize_model_item(slug, source="live", group=_infer_model_group("opencode", slug))) is not None
        ]
        fetched_at = _now_iso()
        if live_items:
            note = f"Fetched {len(live_items)} live models from OpenCode CLI."
            _set_cached_model_entry(ai_provider, eff_url, eff_key, live=True, items=live_items, note=note, fetched_at=fetched_at)
            return _response(live=True, cached=False, needs_api_key=False, fetched_at=fetched_at, note=note, warning=None, live_items=live_items)
        return _response(
            live=False,
            cached=False,
            needs_api_key=False,
            fetched_at=fetched_at,
            note="OpenCode CLI returned no models; showing seed models.",
            warning="Could not list models via `opencode models`.",
            live_items=(),
        )

    if ai_provider == "t3_code":
        t3_bin = _find_t3_bin()
        oc_bin = _find_opencode_bin()
        thread_task = (
            asyncio.to_thread(_probe_t3_threads_sync, t3_bin, include_status_fallback=False)
            if t3_bin
            else None
        )
        oc_task = asyncio.to_thread(_list_opencode_models_sync, oc_bin) if oc_bin else None
        catalog_task = _fetch_public_release_catalog(refresh=refresh)

        reachable = False
        thread_items: list[Dict[str, Any]] = []
        oc_models: list[str] = []
        if thread_task is not None and oc_task is not None:
            (reachable, _cnt, thread_items), oc_models, raw_catalog = await asyncio.gather(
                thread_task, oc_task, catalog_task
            )
        elif thread_task is not None:
            (reachable, _cnt, thread_items), raw_catalog = await asyncio.gather(thread_task, catalog_task)
        elif oc_task is not None:
            oc_models, raw_catalog = await asyncio.gather(oc_task, catalog_task)
        else:
            raw_catalog = await catalog_task

        live_items: list[Dict[str, Any]] = []
        seen_t3: set[str] = set()
        # 1. Active thread models first
        for item in thread_items:
            if item["id"] not in seen_t3:
                seen_t3.add(item["id"])
                live_items.append(item)
        # 2. Public Claude releases (claudeAgent:<slug>)
        for anth_item in _extract_public_anthropic_models(raw_catalog):
            prefixed = _sanitize_model_item(
                f"claudeAgent:{anth_item['id']}",
                label=anth_item.get("label"),
                source="live",
                group="claudeAgent",
                created=anth_item.get("created"),
            )
            if prefixed is not None and prefixed["id"] not in seen_t3:
                seen_t3.add(prefixed["id"])
                live_items.append(prefixed)
        # 3. Public Google Gemini releases (antigravity:<slug>)
        for gem_item in _extract_public_google_gemini_models(raw_catalog):
            prefixed = _sanitize_model_item(
                f"antigravity:{gem_item['id']}",
                label=gem_item.get("label"),
                source="live",
                group="antigravity",
                created=gem_item.get("created"),
            )
            if prefixed is not None and prefixed["id"] not in seen_t3:
                seen_t3.add(prefixed["id"])
                live_items.append(prefixed)
        # 4. Local OpenCode CLI models (opencode:<slug>, cap 30)
        for slug in oc_models[:30]:
            oc_item = _sanitize_model_item(f"opencode:{slug}", source="live", group="opencode")
            if oc_item is not None and oc_item["id"] not in seen_t3:
                seen_t3.add(oc_item["id"])
                live_items.append(oc_item)

        fetched_at = _now_iso()
        is_live = bool(reachable or live_items)
        if is_live:
            note = f"Discovered {len(live_items)} live model(s) for T3 Code."
            _set_cached_model_entry(ai_provider, eff_url, eff_key, live=True, items=live_items, note=note, fetched_at=fetched_at)
            return _response(live=True, cached=False, needs_api_key=False, fetched_at=fetched_at, note=note, warning=None, live_items=live_items)
        warn_msg = (
            "T3 Code CLI ('t3') not found."
            if not t3_bin
            else "T3 Code server did not return threads; showing default aliases and seed models."
        )
        return _response(
            live=False,
            cached=False,
            needs_api_key=False,
            fetched_at=fetched_at,
            note="Showing T3 Code default aliases and seed models.",
            warning=warn_msg,
            live_items=(),
        )

    # Cloud APIs requiring an API key (note: openrouter & custom_openai can probe without a key)
    if ai_provider in ("anthropic", "openai", "google_gemini") and not eff_key:
        return _response(
            live=False,
            cached=False,
            needs_api_key=True,
            fetched_at=_now_iso(),
            note=f"Add an API key for {p_spec.name} to fetch live models.",
            warning=None,
            live_items=(),
        )

    timeout = httpx.Timeout(connect=3.0, read=10.0, write=5.0, pool=3.0)
    fetched_at = _now_iso()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            if ai_provider == "anthropic":
                status, payload_json = await _fetch_bounded_json(
                    client,
                    f"{eff_url}/v1/models",
                    params={"limit": 100},
                    headers={"x-api-key": eff_key, "anthropic-version": "2023-06-01"},
                )
                if status != 200:
                    return _response(
                        live=False,
                        cached=False,
                        needs_api_key=status in (401, 403),
                        fetched_at=fetched_at,
                        note="Showing fallback Anthropic models.",
                        warning=f"Anthropic API returned HTTP {status}.",
                        live_items=(),
                    )
                live_items = _parse_anthropic_models_payload(payload_json)
                note = f"Fetched {len(live_items)} live models from Anthropic API."
            elif ai_provider == "openai":
                status, payload_json = await _fetch_bounded_json(
                    client,
                    f"{eff_url}/models",
                    headers={"authorization": f"Bearer {eff_key}"},
                )
                if status != 200:
                    return _response(
                        live=False,
                        cached=False,
                        needs_api_key=status in (401, 403),
                        fetched_at=fetched_at,
                        note="Showing fallback OpenAI models.",
                        warning=f"OpenAI API returned HTTP {status}.",
                        live_items=(),
                    )
                live_items = _parse_openai_models_payload(payload_json)
                note = f"Fetched {len(live_items)} live models from OpenAI API."
            elif ai_provider == "google_gemini":
                status, payload_json = await _fetch_bounded_json(
                    client,
                    f"{eff_url}/models",
                    params={"pageSize": 100},
                    headers={"x-goog-api-key": eff_key},
                )
                if status != 200:
                    return _response(
                        live=False,
                        cached=False,
                        needs_api_key=status in (401, 403),
                        fetched_at=fetched_at,
                        note="Showing fallback Google Gemini models.",
                        warning=f"Google Gemini API returned HTTP {status}.",
                        live_items=(),
                    )
                live_items = _parse_google_gemini_models_payload(payload_json)
                note = f"Fetched {len(live_items)} live models from Google Gemini API."
            elif ai_provider == "openrouter":
                headers = {"authorization": f"Bearer {eff_key}"} if eff_key else {}
                status, payload_json = await _fetch_bounded_json(client, f"{eff_url}/models", headers=headers)
                if status != 200:
                    return _response(
                        live=False,
                        cached=False,
                        needs_api_key=False,
                        fetched_at=fetched_at,
                        note="Showing fallback OpenRouter models.",
                        warning=f"OpenRouter API returned HTTP {status}.",
                        live_items=(),
                    )
                live_items = _parse_openrouter_models_payload(payload_json)
                note = f"Fetched {len(live_items)} live models from OpenRouter API."
            elif ai_provider == "custom_openai":
                headers = {"authorization": f"Bearer {eff_key}"} if eff_key else {}
                status, payload_json = await _fetch_bounded_json(client, f"{eff_url}/models", headers=headers)
                if status != 200:
                    return _response(
                        live=False,
                        cached=False,
                        needs_api_key=(status in (401, 403) and not eff_key),
                        fetched_at=fetched_at,
                        note="Showing fallback Custom OpenAI-Compatible models.",
                        warning=f"Custom endpoint returned HTTP {status}.",
                        live_items=(),
                    )
                live_items = _parse_custom_openai_models_payload(payload_json)
                note = f"Fetched {len(live_items)} live models from Custom OpenAI-Compatible endpoint."
            elif ai_provider == "ollama":
                status, payload_json = await _fetch_bounded_json(client, f"{eff_url}/api/tags")
                if status != 200:
                    return _response(
                        live=False,
                        cached=False,
                        needs_api_key=False,
                        fetched_at=fetched_at,
                        note="Showing fallback Ollama models.",
                        warning=f"Ollama returned HTTP {status} at {eff_url}.",
                        live_items=(),
                    )
                live_items = _parse_ollama_models_payload(payload_json)
                note = f"Fetched {len(live_items)} installed model(s) from Ollama."
            else:
                # lmstudio & llamacpp_vllm
                headers = {"authorization": f"Bearer {eff_key}"} if eff_key else {}
                status, payload_json = await _fetch_bounded_json(client, f"{eff_url}/models", headers=headers)
                if status != 200:
                    return _response(
                        live=False,
                        cached=False,
                        needs_api_key=False,
                        fetched_at=fetched_at,
                        note=f"Showing fallback {p_spec.name} models.",
                        warning=f"{p_spec.name} returned HTTP {status} at {eff_url}.",
                        live_items=(),
                    )
                live_items = _parse_openai_compat_models_payload(payload_json)
                note = f"Fetched {len(live_items)} live model(s) from {p_spec.name}."
    except Exception as exc:
        err_kind = type(exc).__name__
        return _response(
            live=False,
            cached=False,
            needs_api_key=False,
            fetched_at=fetched_at,
            note=f"Showing fallback {p_spec.name} models.",
            warning=f"Could not reach {p_spec.name} ({err_kind}).",
            live_items=(),
        )

    _set_cached_model_entry(
        ai_provider,
        eff_url,
        eff_key,
        live=True,
        items=live_items,
        note=note,
        warning=None,
        fetched_at=fetched_at,
    )
    return _response(
        live=True,
        cached=False,
        needs_api_key=False,
        fetched_at=fetched_at,
        note=note,
        warning=None,
        live_items=live_items,
    )


def _build_status_payload(scan_id: Optional[str] = None) -> Dict[str, Any]:
    raw = _load_raw_config()
    cad_adapters = list_cad_adapters(raw["cad_adapter"], raw.get("cad_settings"))
    direct_adapters = [a["id"] for a in cad_adapters if a.get("supports_direct_script")]
    all_adapter_ids = [a["id"] for a in cad_adapters]
    t3_detected = bool(_find_t3_bin())
    claude_detected = bool(_find_claude_bin())
    opencode_bin = _find_opencode_bin()
    opencode_detected = bool(opencode_bin)
    ollama_installed = bool(_find_ollama_bin())
    ext_mcp = _active_external_mcp_agent()

    providers = []
    for p in PROVIDER_SPECS.values():
        p_model_items = _build_status_model_items(p.id, raw)
        p_models = [m["id"] for m in p_model_items]
        compatible = all_adapter_ids if p.kind in ("harness", "external") else direct_adapters
        detected = (
            t3_detected if p.id == "t3_code"
            else claude_detected if p.id == "claude_code"
            else opencode_detected if p.id == "opencode"
            else ollama_installed if p.id == "ollama"
            else bool(ext_mcp) if p.id == "external_agent"
            else None
        )
        providers.append({
            "id": p.id,
            "name": p.name,
            "kind": p.kind,
            "default_model": p.default_model,
            "default_base_url": p.default_base_url,
            "requires_api_key": p.requires_api_key,
            "supports_live_discovery": p.id in LIVE_DISCOVERY_PROVIDERS,
            "uses_rolling_aliases": p.id in ROLLING_ALIAS_PROVIDERS,
            "model_items": p_model_items,
            "models": p_models,
            "detected": detected,
            "compatible_adapters": compatible,
        })
    _load_persisted_jobs()
    jobs = [j for j in _JOBS.values() if scan_id is None or j.get("scan_id") == scan_id]
    recent_jobs = [_enrich_job_live_timings(j) for j in sorted(jobs, key=lambda j: j.get("created_at", ""), reverse=True)[:20]]
    if claude_detected:
        rec_provider = "claude_code"
    elif opencode_detected:
        rec_provider = "opencode"
    elif t3_detected:
        rec_provider = "t3_code"
    else:
        rec_provider = "external_agent"
    if t3_detected:
        # Prefer T3 Code when installed if it is already configured or user hasn't picked a direct CLI
        rec_provider = "t3_code"
    avail_cad = next((a["id"] for a in cad_adapters if a.get("available")), None)
    rec_cad = "solidcraft" if any(a["id"] == "solidcraft" and a.get("available") for a in cad_adapters) else (avail_cad or "solidcraft")
    return {
        "config": _public_config_view(raw),
        "configured": _config_path().is_file(),
        "providers": providers,
        "cad_adapters": cad_adapters,
        "skill_available": SKILL_MD_PATH.is_file(),
        "skill_path": "skills/mesh-to-cad/SKILL.md",
        "code_exec_enabled": is_cad_code_exec_enabled(),
        "code_exec_source": cad_code_exec_source(),
        "detected_local": {
            "t3_code": t3_detected,
            "claude_code": claude_detected,
            "opencode": opencode_detected,
            "ollama_installed": ollama_installed,
            "antigravity_via_t3": t3_detected,
            "external_mcp_agent": ext_mcp,
            "recommended_provider": rec_provider,
            "recommended_model": PROVIDER_SPECS[rec_provider].default_model,
            "recommended_cad_adapter": rec_cad,
        },
        "recent_jobs": recent_jobs,
    }
