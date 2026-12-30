# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan CAD Agent — Usage-limit detection, reset-hint parsing, and 10-category CAD failure guidance."""

from __future__ import annotations

import contextvars
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import httpx

from backend.cad_adapters import cad_code_exec_source, is_cad_code_exec_enabled
from backend.job_runner import heavy_job_runner
from backend.cad_agent.store import (
    SCANS_DIR,
    _ASCII_CTRL_RE,
    _config_path,
    _count_workspace_files,
    _load_raw_config,
    _now_iso,
    _refresh_job_artifacts,
    _restore_stashed_stl,
    _save_job_state,
    _summarize_workspace_checkpoint,
)

_USAGE_LIMIT_TEXT_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"rate[\s_-]*limit", re.IGNORECASE),
    re.compile(r"(?:hit|reached|exceeded)[^.\n]{0,40}\b(?:usage\s+)?limit\b", re.IGNORECASE),
    re.compile(r"usage[\s_-]*limit|spending[\s_-]*(?:limit|cap)|out of extra usage", re.IGNORECASE),
    re.compile(r"quota[\s_-]*exceeded|insufficient[\s_-]*quota|resource_exhausted|exceeded your current quota", re.IGNORECASE),
    re.compile(r"too many requests|http\s*429\b|\b429\b[^.\n]{0,40}(?:limit|quota|requests|exhausted)", re.IGNORECASE),
    re.compile(r"credit balance is too low|insufficient[\s_-]*credits|billing hard limit", re.IGNORECASE),
    re.compile(r"overloaded_error|api is (?:temporarily )?overloaded", re.IGNORECASE),
)

_USAGE_LIMIT_400_403_PHRASES: Tuple[str, ...] = (
    "credit balance is too low",
    "insufficient_quota",
    "exceeded your current quota",
    "billing hard limit",
    "spending limit",
    "usage limit",
    "out of extra usage",
)

_RESET_HINT_RE = re.compile(
    r"(resets?\s+[^\n.;,()]{2,30}(?:\([^)\n]{2,32}\))?|try again in\s+[^\n.;,]{2,30})",
    re.IGNORECASE,
)

_SECRET_REDACT_RE = re.compile(
    r"(?:"
    r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"
    r"|(?<![A-Za-z0-9])(?:"
    r"sk-ant-[A-Za-z0-9._\-]{8,}"
    r"|sk-proj-[A-Za-z0-9._\-]{8,}"
    r"|sk-or-v1-[A-Za-z0-9._\-]{8,}"
    r"|(?:sk|pk|rk|key|AIza|osd_|ghp_|gho_|ghu_|ghs_|github_pat_|hf_|r8_|xai-|pplx-|gsk_)[A-Za-z0-9._\-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
    r")"
    r")",
    re.IGNORECASE,
)

_SECRET_KV_REDACT_PATTERNS: Tuple[re.Pattern[str], ...] = (
    # Authorization header with explicit scheme + credential
    re.compile(
        r"(\bauthorization\s*[:=]\s*(?:bearer|basic|token)\s+)([^\s\"',;}{)(\[\]]{4,})",
        re.IGNORECASE,
    ),
    # API key / auth headers (preserve header name so auth-error classification still works)
    re.compile(
        r"(\b(?:x-api-key|x-goog-api-key|x-orbitscan-token|x-auth-token|api-key)\s*[:=]\s*['\"]?)([^\s\"',;}{)(\[\]]{4,})",
        re.IGNORECASE,
    ),
    # URL query string secrets (?key=..., &api_key=..., &token=..., etc.)
    re.compile(
        r"([?&](?:api[_-]?key|apikey|key|token|access[_-]?token|auth[_-]?token|secret|password|passwd|client[_-]?secret)=)([^&\s\"'#<>]{4,})",
        re.IGNORECASE,
    ),
    # JSON / quoted key-value secret fields
    re.compile(
        r"([\"'](?:api[_-]?key|apikey|token|access[_-]?token|auth[_-]?token|refresh[_-]?token|secret|password|authorization|x-api-key|x-goog-api-key)[\"']\s*:\s*[\"'])([^\"']{4,})",
        re.IGNORECASE,
    ),
    # Explicit key=value / key: value forms for API keys & tokens
    re.compile(
        r"(\b(?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|refresh[_-]?token|client[_-]?secret|orbitscan_api_token)\s*[:=]\s*['\"]?)([^\s\"',;}{)(\[\]&]{4,})",
        re.IGNORECASE,
    ),
    # Bare key=..., token=..., secret=... pairs (requires '=' so prose like 'key is required' stays intact)
    re.compile(
        r"(\b(?:key|token|secret)=['\"]?)([^\s\"',;}{)(\[\]&]{4,})",
        re.IGNORECASE,
    ),
)

_SENSITIVE_ENV_KEY_RE = re.compile(
    r"(?:^ORBITSCAN_API_TOKEN$|_API_KEY$|_ACCESS_TOKEN$|_AUTH_TOKEN$|_SECRET$|_TOKEN$)",
    re.IGNORECASE,
)
_NON_SECRET_ENV_KEY_RE = re.compile(r"(?:_MAX_.*TOKENS?$|_TOKEN_LIMIT$|_TOKENS_PER_)", re.IGNORECASE)


def _collect_runtime_secret_literals() -> Tuple[str, ...]:
    """Gather active env & saved-config secret literals (len >= 8) for exact-match redaction."""
    secrets: list[str] = []
    seen: set[str] = set()

    def _add(raw_val: Any) -> None:
        val = str(raw_val or "").strip()
        if len(val) < 8 or val in seen:
            return
        if val.isdigit() or val.lower() in ("true", "false", "none", "null", "localhost"):
            return
        seen.add(val)
        secrets.append(val)

    for env_k, env_v in os.environ.items():
        if _NON_SECRET_ENV_KEY_RE.search(env_k):
            continue
        if _SENSITIVE_ENV_KEY_RE.search(env_k):
            _add(env_v)

    try:
        if _config_path().is_file():
            cfg = _load_raw_config()
            if isinstance(cfg, dict):
                _add(cfg.get("api_key"))
                raw_creds = cfg.get("provider_credentials")
                if isinstance(raw_creds, dict):
                    for cred_val in raw_creds.values():
                        if isinstance(cred_val, dict):
                            _add(cred_val.get("api_key"))
                        elif isinstance(cred_val, str):
                            _add(cred_val)
    except Exception:
        pass

    secrets.sort(key=len, reverse=True)
    return tuple(secrets)


def _redact_secrets(raw: str) -> str:
    """Redact API keys, auth headers, query/JSON tokens, JWTs, and live runtime secrets."""
    text = str(raw or "")
    if not text:
        return ""
    for pat in _SECRET_KV_REDACT_PATTERNS:
        text = pat.sub(r"\1[redacted]", text)
    text = _SECRET_REDACT_RE.sub("[redacted]", text)
    for literal in _collect_runtime_secret_literals():
        if literal in text:
            text = text.replace(literal, "[redacted]")
    return text


def _sanitize_usage_limit_message(raw: str, max_len: int = 320) -> str:
    clean = _ASCII_CTRL_RE.sub(" ", str(raw or ""))
    clean = _redact_secrets(clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:max_len]


class _UsageLimitError(RuntimeError):
    """Raised when an AI provider or CLI hits a rate, quota, credit, usage, or overload limit."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        model: str = "",
        retry_after_seconds: Optional[int] = None,
        reset_hint: Optional[str] = None,
    ) -> None:
        clean_msg = _sanitize_usage_limit_message(message) or "AI provider usage or rate limit reached."
        super().__init__(clean_msg)
        self.message = clean_msg
        self.provider = str(provider or "")
        self.model = str(model or "")
        self.retry_after_seconds = retry_after_seconds
        self.reset_hint = _sanitize_usage_limit_message(reset_hint, max_len=80) if reset_hint else None


def _parse_retry_after_seconds(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        val = float(s)
        if math.isfinite(val) and val > 0:
            return min(86400, max(1, int(round(val))))
    except ValueError:
        pass
    return None


def _detect_usage_limit(
    text: str,
    *,
    status_code: Optional[int] = None,
    retry_after: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Classify whether an HTTP status and/or provider text indicates a usage/rate/quota/credit/overload limit."""
    raw_multiline = _redact_secrets(str(text or ""))[:1600]
    clean_text = _sanitize_usage_limit_message(text, max_len=1200)
    low = clean_text.lower()
    matched = False
    if status_code in (429, 402, 529):
        matched = True
    elif status_code in (400, 403):
        matched = any(phrase in low for phrase in _USAGE_LIMIT_400_403_PHRASES)
    elif status_code is None and clean_text:
        matched = any(pat.search(clean_text) for pat in _USAGE_LIMIT_TEXT_PATTERNS)

    if not matched:
        return None

    retry_s = _parse_retry_after_seconds(retry_after)
    hint_m = _RESET_HINT_RE.search(raw_multiline)
    reset_hint = _sanitize_usage_limit_message(hint_m.group(1), max_len=80) if hint_m else None
    if clean_text:
        msg = _sanitize_usage_limit_message(clean_text, max_len=320)
    elif status_code == 429:
        msg = "HTTP 429: Rate or usage limit reached."
    elif status_code == 402:
        msg = "HTTP 402: Credit or billing limit reached."
    elif status_code == 529:
        msg = "HTTP 529: AI provider API is temporarily overloaded."
    else:
        msg = "AI provider usage or rate limit reached."
    return {
        "message": msg,
        "retry_after_seconds": retry_s,
        "reset_hint": reset_hint,
    }


def _extract_http_error_snippet(resp: httpx.Response) -> str:
    """Safely extract a concise error message from an httpx.Response without exposing headers or keys."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                parts = [str(err.get(k) or "").strip() for k in ("status", "type", "code", "message") if err.get(k)]
                if parts:
                    return _sanitize_usage_limit_message(" — ".join(parts), max_len=500)
            elif isinstance(err, str) and err.strip():
                return _sanitize_usage_limit_message(err, max_len=500)
            for key in ("message", "detail"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return _sanitize_usage_limit_message(val, max_len=500)
    except Exception:
        pass
    try:
        return _sanitize_usage_limit_message(resp.text[:500], max_len=500)
    except Exception:
        return ""


def _raise_for_ai_response_status(resp: httpx.Response, provider_id: str, model: str) -> None:
    """Raise `_UsageLimitError` on usage/rate/quota/credit/overload responses, else `resp.raise_for_status()`."""
    if resp.status_code < 400:
        return
    snippet = _extract_http_error_snippet(resp)
    retry_after = resp.headers.get("retry-after") if getattr(resp, "headers", None) else None
    ul = _detect_usage_limit(snippet, status_code=resp.status_code, retry_after=retry_after)
    if ul is not None:
        raise _UsageLimitError(
            ul["message"],
            provider=provider_id,
            model=model,
            retry_after_seconds=ul["retry_after_seconds"],
            reset_hint=ul["reset_hint"],
        )
    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        short_snip = snippet.strip()[:220]
        if short_snip and short_snip not in str(exc):
            raise httpx.HTTPStatusError(
                f"{exc} — {short_snip}",
                request=exc.request,
                response=exc.response,
            ) from exc
        raise

_FACE_HUMAN_LABELS: Dict[str, str] = {
    "top": "Top",
    "bottom": "Bottom",
    "front": "Front",
    "back": "Back",
    "left": "Left",
    "right": "Right",
    "+z": "Top",
    "-z": "Bottom",
    "-y": "Front",
    "+y": "Back",
    "-x": "Left",
    "+x": "Right",
}


def _extract_worst_faces(deviation: Optional[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Extract up to 3 worst faces (> 0.50 mm) from `deviation["per_face_mm"]`, sorted descending."""
    if not isinstance(deviation, dict):
        return []
    per_face = deviation.get("per_face_mm")
    if not isinstance(per_face, dict):
        return []
    ranked: list[Tuple[float, str, str]] = []
    for raw_face, raw_val in per_face.items():
        face_key = str(raw_face or "").strip().lower()
        if not face_key:
            continue
        mm_raw: Any = None
        if isinstance(raw_val, dict):
            mm_raw = raw_val.get("p95_mm")
            if mm_raw is None:
                mm_raw = raw_val.get("mm")
            if mm_raw is None:
                mm_raw = raw_val.get("max_mm")
        elif isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
            mm_raw = raw_val
        if isinstance(mm_raw, (int, float)) and not isinstance(mm_raw, bool) and math.isfinite(float(mm_raw)):
            mm_val = float(mm_raw)
            if mm_val > 0.50:
                label = _FACE_HUMAN_LABELS.get(face_key, face_key.replace("_", " ").title())
                ranked.append((mm_val, face_key, label))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [
        {"face": face_key, "label": label, "mm": round(mm_val, 2)}
        for mm_val, face_key, label in ranked[:3]
    ]


def _build_failure_guidance(
    job: Dict[str, Any],
    *,
    job_dir: Optional[Path] = None,
    error_text: str = "",
    deviation: Optional[Dict[str, Any]] = None,
    cad_qa: Optional[Dict[str, Any]] = None,
    missing_openscad_src: bool = False,
    openscad_verified: bool = True,
    openscad_verify_msg: str = "",
) -> Dict[str, Any]:
    """Classify a failed CAD job into plain-English, actionable, secret-redacted recovery guidance."""
    raw_err = str(error_text or job.get("error") or "")
    clean_err = _sanitize_usage_limit_message(raw_err, max_len=360)
    low_err = clean_err.lower()

    ws_count = _count_workspace_files(job_dir) if (job_dir is not None and job_dir.is_dir()) else int(job.get("workspace_file_count") or 0)
    has_disk_stl = False
    if job_dir is not None and job_dir.is_dir():
        stl_p = job_dir / "rebuilt_cad_mm.stl"
        try:
            has_disk_stl = stl_p.is_file() and not stl_p.is_symlink() and stl_p.stat().st_size > 0
        except OSError:
            has_disk_stl = False
    has_draft_stl = has_disk_stl or bool(job.get("rebuilt_stl_url"))
    worst_faces = _extract_worst_faces(deviation)

    def _result(
        *,
        category: str,
        badge: str,
        headline: str,
        explanation: str,
        steps: list[str],
        can_iterate_cad: bool,
        can_resume_workspace: bool,
        needs_setup: bool,
        has_draft_cad: bool,
        recommended_action: str,
        prefill_note: str,
        faces: Optional[list[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        return {
            "category": category,
            "badge": badge,
            "headline": _sanitize_usage_limit_message(headline, max_len=140),
            "explanation": _sanitize_usage_limit_message(explanation, max_len=420),
            "steps": [_sanitize_usage_limit_message(s, max_len=240) for s in steps if str(s).strip()],
            "can_iterate_cad": bool(can_iterate_cad),
            "can_resume_workspace": bool(can_resume_workspace),
            "needs_setup": bool(needs_setup),
            "has_draft_cad": bool(has_draft_cad),
            "recommended_action": recommended_action,
            "prefill_note": _sanitize_usage_limit_message(prefill_note, max_len=320),
            "worst_faces": list(faces) if faces is not None else [],
            "workspace_file_count": max(0, int(ws_count)),
        }

    # 1. OpenSCAD missing source or source-vs-STL mismatch
    if missing_openscad_src or not openscad_verified:
        verify_snip = _sanitize_usage_limit_message(openscad_verify_msg, max_len=200)
        if missing_openscad_src:
            expl = (
                "A draft STL was created, but no editable model.scad file was saved alongside it. "
                "Your workspace is intact — one quick continuation pass can write and compile model.scad cleanly."
            )
        else:
            detail_part = f" ({verify_snip})" if verify_snip else ""
            expl = (
                f"The saved model.scad did not compile to the same mesh as rebuilt_cad_mm.stl{detail_part}. "
                "Your draft workspace is saved — resuming will sync model.scad and re-compile it directly."
            )
        return _result(
            category="openscad_source_mismatch",
            badge="NEEDS ITERATION",
            headline="Draft CAD built — OpenSCAD source needs syncing",
            explanation=expl,
            steps=[
                "Click Resume in Same Workspace so the AI writes a clean model.scad that compiles directly to rebuilt_cad_mm.stl.",
                "If you prefer another engine, switch CAD Adapter (for example SolidCraft) or switch models when resuming.",
                "Verify the compiled preview once the synced pass finishes.",
            ],
            can_iterate_cad=True,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=True,
            recommended_action="resume_workspace",
            prefill_note=(
                "Write clean parametric OpenSCAD code to model.scad and compile it directly to rebuilt_cad_mm.stl "
                "so the editable .scad source matches the exported STL."
            ),
            faces=worst_faces,
        )

    # 2. QA not watertight
    if isinstance(cad_qa, dict) and cad_qa.get("watertight") is False:
        return _result(
            category="qa_not_watertight",
            badge="NEEDS ITERATION",
            headline="Draft CAD needs a watertight cleanup pass",
            explanation=(
                "Your draft CAD model is saved, but the mesh still has open or non-manifold edges that would cause "
                "slicer errors. This usually takes one quick refinement pass to overlap boolean joints cleanly."
            ),
            steps=[
                "Click Refine with Notes using the pre-filled watertight repair instruction.",
                "Keep boolean overlaps at ~0.2 mm and avoid coplanar tangent faces so the solid closes cleanly.",
                "If the same model repeats the seam issue, switch to another model in Resume Workspace.",
            ],
            can_iterate_cad=True,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=True,
            recommended_action="refine_with_notes",
            prefill_note=(
                "Fix open and non-manifold edges so rebuilt_cad_mm.stl is strictly watertight: overlap boolean "
                "unions/cuts by 0.2 mm, remove coplanar tangent faces, and verify watertight=true."
            ),
            faces=worst_faces,
        )

    # 3. QA unprintable (while watertight)
    if isinstance(cad_qa, dict) and cad_qa.get("printable") is False:
        facts: list[str] = []
        ov = cad_qa.get("overhang_gt45_pct")
        if isinstance(ov, (int, float)) and not isinstance(ov, bool) and ov > 0:
            facts.append(f"{round(float(ov), 1)}% overhangs >45°")
        if cad_qa.get("fits_build_plate") is False:
            facts.append("exceeds default build-plate envelope")
        ext = cad_qa.get("extents_mm")
        if isinstance(ext, dict) and all(k in ext for k in ("x", "y", "z")):
            facts.append(f"size {ext['x']}×{ext['y']}×{ext['z']} mm")
        warns = cad_qa.get("warnings") or cad_qa.get("issues") or []
        if isinstance(warns, list):
            for w in warns[:2]:
                w_txt = _sanitize_usage_limit_message(str(w), max_len=90)
                if w_txt:
                    facts.append(w_txt)
        fact_str = f" ({'; '.join(facts)})" if facts else ""
        return _result(
            category="qa_unprintable",
            badge="NEEDS ITERATION",
            headline="Draft CAD is watertight — needs a printability tweak",
            explanation=(
                f"Your draft CAD mesh is watertight and saved, but flagged FDM printability checks{fact_str}. "
                "A quick refinement pass can adjust overhangs, wall thickness, or base flatness."
            ),
            steps=[
                "Click Refine with Notes using the suggested printability fix to chamfer overhangs and thicken thin walls.",
                "Check the recommended print orientation or enable a flat Z=0 base if the bottom face is uneven.",
                "Re-run QA on the refined draft — once printable, it promotes automatically for slicing.",
            ],
            can_iterate_cad=True,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=True,
            recommended_action="refine_with_notes",
            prefill_note=(
                f"Adjust the existing watertight CAD model to pass FDM printability QA{fact_str}: "
                "add 45° self-supporting chamfers on steep overhangs, keep structural walls >= 2.0 mm, and flatten the Z=0 base."
            ),
            faces=worst_faces,
        )

    # 4. QA deviation FAIL (while watertight & printable)
    if isinstance(deviation, dict) and str(deviation.get("grade") or "").upper() == "FAIL":
        p95 = deviation.get("p95_mm")
        med = deviation.get("cad_to_scan_median_mm", deviation.get("median_mm"))
        metric_bits: list[str] = []
        if isinstance(p95, (int, float)) and not isinstance(p95, bool):
            metric_bits.append(f"P95={round(float(p95), 2)} mm")
        if isinstance(med, (int, float)) and not isinstance(med, bool):
            metric_bits.append(f"median={round(float(med), 2)} mm")
        metric_txt = f" ({', '.join(metric_bits)})" if metric_bits else ""
        if worst_faces:
            face_list = ", ".join(f"{f['label']} ({f['mm']:.2f} mm)" for f in worst_faces)
            expl = (
                f"A printable draft CAD model was built and saved, but surface accuracy missed the auto-pass threshold{metric_txt} "
                f"— largest gaps on {face_list}. This just needs targeted iteration between you and the AI."
            )
            prefill = (
                f"Refine the existing draft CAD to tighten scan match on {face_list}, "
                "preserving overall envelope, watertightness, and printability."
            )
        else:
            expl = (
                f"A printable draft CAD model was built and saved, but surface deviation missed the auto-pass threshold{metric_txt}. "
                "This does not mean the part cannot be built — one guided refinement pass usually dials in the fit."
            )
            prefill = (
                "Refine the existing draft CAD against the scan comparison views to reduce P95 surface deviation "
                "while keeping the part watertight and printable."
            )
        return _result(
            category="qa_deviation",
            badge="NEEDS ITERATION",
            headline="Draft CAD built — needs one guided refinement pass",
            explanation=expl,
            steps=[
                "Open Annotate & Refine on the scan-vs-CAD comparison image and circle the features that look off.",
                "Add a short note (or use the suggested refinement note) pointing out key recesses, bosses, or dimensions.",
                "Run the refinement pass — you can iterate or switch models right from this saved draft.",
            ],
            can_iterate_cad=True,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=True,
            recommended_action="annotate_and_refine",
            prefill_note=prefill,
            faces=worst_faces,
        )

    # 5. No STL produced
    if any(
        phrase in low_err
        for phrase in (
            "without producing rebuilt_cad_mm.stl",
            "without writing a new rebuilt_cad_mm.stl",
            "without producing a new rebuilt_cad_mm.stl",
            "without writing rebuilt_cad_mm.stl",
        )
    ):
        ws_note = f"{ws_count} workspace file(s)" if ws_count > 0 else "your scan analysis and prompt"
        return _result(
            category="no_stl_produced",
            badge="STOPPED — CAN CONTINUE",
            headline="Agent stopped before exporting rebuilt_cad_mm.stl",
            explanation=(
                f"The agent exited before writing rebuilt_cad_mm.stl, but {ws_note} are safely saved in this job folder. "
                "You can continue directly from those files instead of starting over."
            ),
            steps=[
                "Click Resume in Same Workspace so the AI reads its saved notes/scripts and finishes exporting rebuilt_cad_mm.stl.",
                "Check ai_response.md in Artifacts if the agent paused to ask for a missing measurement or clarification.",
                "Switch to another model if this agent stopped early without compiling the mesh.",
            ],
            can_iterate_cad=has_draft_stl,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=has_draft_stl,
            recommended_action="resume_workspace",
            prefill_note=(
                "Continue from the existing files in this workspace and export the final watertight millimeter mesh "
                "directly to rebuilt_cad_mm.stl."
            ),
        )

    # 6. Auth or config setup error (check before generic/connection)
    if (
        "api key is required" in low_err
        or "api key not valid" in low_err
        or "invalid x-api-key" in low_err
        or "invalid api key" in low_err
        or "unknown ai_provider" in low_err
        or "model not found" in low_err
        or "not found for api version" in low_err
        or "bad request" in low_err
        or "not found on path" in low_err
        or "cli ('claude') not found" in low_err
        or "cli ('opencode') not found" in low_err
        or "cli ('t3') not found" in low_err
        or bool(re.search(r"\b(?:http\s*)?(?:400|401|403|404)\b", low_err))
    ):
        err_snip = f" ({clean_err[:180]})" if clean_err else ""
        return _result(
            category="auth_or_config",
            badge="NEEDS SETUP",
            headline="AI provider, model, or CLI setup needs attention",
            explanation=(
                f"OrbitScan could not run with the configured AI provider/model{err_snip}. "
                "Adjust the AI Provider, Model, or API key above, then click Restart Rebuild."
            ),
            steps=[
                "Check the selected AI Provider, Model ID, and API key or CLI path in AI & CAD Setup.",
                "Click Test Connection to confirm the provider is authenticated and reachable.",
                "Click Restart Rebuild to run again with your updated settings.",
            ],
            can_iterate_cad=has_draft_stl,
            can_resume_workspace=True,
            needs_setup=True,
            has_draft_cad=has_draft_stl,
            recommended_action="open_settings",
            prefill_note="Provider setup is now fixed — continue the CAD rebuild from the saved workspace.",
        )

    # 7. Timeout or idle watchdog
    if (
        "timed out after" in low_err
        or "produced no output for" in low_err
        or "readtimeout" in low_err
        or "timeoutexception" in low_err
        or "connecttimeout" in low_err
    ):
        ws_note = f"{ws_count} saved workspace file(s)" if ws_count > 0 else "your scan analysis"
        return _result(
            category="timeout_or_idle",
            badge="STOPPED — CAN CONTINUE",
            headline="Build timed out — workspace progress is saved",
            explanation=(
                f"The model or CAD command hit its timeout/idle limit before finishing, while {ws_note} remain intact. "
                "Resuming picks up right from the saved checkpoint."
            ),
            steps=[
                "Click Resume in Same Workspace so the AI continues from the existing scripts and specs.",
                "If this model was slow or hung, pick a faster model in the Resume picker.",
                "For complex parts, start with the main body first and add fine features in a follow-up refinement pass.",
            ],
            can_iterate_cad=has_draft_stl,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=has_draft_stl,
            recommended_action="resume_workspace",
            prefill_note=(
                "Continue from the saved workspace checkpoint, keep CAD operations concise, and export rebuilt_cad_mm.stl."
            ),
        )

    # 8. Compiler / script / truncation / oversized script error
    is_truncation = any(tok in low_err for tok in ("max_tokens", "done_reason=length", "response was truncated"))
    is_oversized_script = "exceeds 120,000-char" in low_err or "120,000-char" in low_err or "exceeds 120000" in low_err
    is_compile_err = (
        is_truncation
        or is_oversized_script
        or "did not contain a fenced" in low_err
        or "failed after retries" in low_err
        or "failed to compile" in low_err
        or "cad execution" in low_err
        or any(
            eng in low_err and any(w in low_err for w in ("error", "fail", "compile", "syntax", "invalid", "exit"))
            for eng in ("solidcraft", "openscad", "freecad", "build123d")
        )
    )
    if is_compile_err:
        if is_truncation:
            headline = "Model output cut off mid-script — switch or continue"
            expl = (
                "The AI hit its output token limit before finishing the CAD script, so OrbitScan safely refused to run "
                "an incomplete script. Switch to a model with a larger output window or resume to build in simpler stages."
            )
            prefill = (
                "Write a concise, modular parametric CAD script using loops/parameters instead of repetitive steps "
                "so the entire script fits cleanly in one response."
            )
        elif is_oversized_script:
            headline = "CAD script exceeded 120 KB limit — simplify and continue"
            expl = (
                "The existing CAD script grew past OrbitScan's 120,000-character limit for direct editing. "
                "Resume with a cleaner parameterized script (loops/arrays instead of huge raw point lists)."
            )
            prefill = (
                "Refactor the CAD script into compact parametric primitives and loops (under 120 KB) "
                "while keeping the same dimensions and features."
            )
        else:
            err_snip = f" ({clean_err[:180]})" if clean_err else ""
            headline = "CAD script hit a compile error — ready to iterate"
            expl = (
                f"The generated CAD script did not compile cleanly{err_snip}. "
                "Your scan analysis and previous attempts are saved — switching to a stronger coding model or resuming fixes most syntax/boolean errors."
            )
            prefill = (
                "Fix the CAD compilation error from the previous attempt using valid adapter syntax and clean watertight booleans."
            )
        return _result(
            category="compiler_or_script_error",
            badge="STOPPED — CAN CONTINUE",
            headline=headline,
            explanation=expl,
            steps=[
                "Switch to a stronger CAD/coding model (such as Claude Opus/Sonnet or Gemini Neon) and click Resume in Same Workspace.",
                "Check the job log or saved attempt script in Artifacts if a specific CAD command failed.",
                "Add a short note simplifying complex curves or fillets if the script kept hitting geometry errors.",
            ],
            can_iterate_cad=has_draft_stl,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=has_draft_stl,
            recommended_action="switch_model",
            prefill_note=prefill,
        )

    # 9. Connection / network / local server dropped
    if (
        "connecterror" in low_err
        or "connection problem" in low_err
        or "connectionrefused" in low_err
        or "remoteprotocolerror" in low_err
        or "did not finish its answer" in low_err
        or "lost connection polling" in low_err
        or "readerror" in low_err
        or "dns" in low_err
        or bool(re.search(r"\b(?:http\s*)?(?:502|503|504)\b", low_err))
    ):
        err_snip = f" ({clean_err[:180]})" if clean_err else ""
        return _result(
            category="connection_error",
            badge="STOPPED — CAN CONTINUE",
            headline="Connection dropped — resume right where it left off",
            explanation=(
                f"The network or local model server connection dropped mid-build{err_snip}. "
                "Your workspace files are safely preserved — once connectivity is back, resume without losing progress."
            ),
            steps=[
                "Check your internet connection or make sure your local server (Ollama, LM Studio, or T3 Code) is running.",
                "Click Resume in Same Workspace to pick up from the saved checkpoint.",
                "Or switch to another reachable model right from the Resume panel.",
            ],
            can_iterate_cad=has_draft_stl,
            can_resume_workspace=True,
            needs_setup=False,
            has_draft_cad=has_draft_stl,
            recommended_action="resume_workspace",
            prefill_note="Connection is back — continue the CAD rebuild from the saved workspace checkpoint.",
        )

    # 10. Generic fallback
    err_snip = clean_err[:240] if clean_err else "An unexpected error stopped the build."
    return _result(
        category="generic_error",
        badge="STOPPED — CAN CONTINUE",
        headline="Build stopped — you can continue or try another model",
        explanation=(
            f"The CAD run stopped with: {err_snip}. "
            "Your scan analysis and workspace files are preserved so you can resume or switch models without starting over."
        ),
        steps=[
            "Review the error details and job log to see which step stopped.",
            "Click Resume in Same Workspace (optionally switching models) to continue from the saved files.",
            "If the workspace looks broken, start a fresh CAD run from the scan.",
        ],
        can_iterate_cad=has_draft_stl,
        can_resume_workspace=True,
        needs_setup=False,
        has_draft_cad=has_draft_stl,
        recommended_action="resume_workspace",
        prefill_note="Inspect the saved workspace files and previous error, fix the issue, and export rebuilt_cad_mm.stl.",
    )


CANONICAL_UI_STATES = frozenset({
    "queued",
    "running",
    "handoff_exec_consent",
    "usage_limit_paused",
    "failed_iteratable",
    "failed_stopped",
    "failed_setup",
    "completed",
})

_LOCAL_FREE_PROVIDERS = frozenset({"ollama", "lmstudio", "llamacpp_vllm"})

# Maintained static USD pricing table: model_prefix -> (input_usd_per_1m_tokens, output_usd_per_1m_tokens).
# Unknown models or missing token counts MUST return (None, "unavailable") — never fabricate estimates.
_MODEL_PRICING_USD_PER_MTOK: Tuple[Tuple[str, float, float], ...] = (
    # Anthropic Claude
    ("claude-opus-5", 15.0, 75.0),
    ("claude-opus-4", 15.0, 75.0),
    ("claude-sonnet-5", 3.0, 15.0),
    ("claude-sonnet-4", 3.0, 15.0),
    ("claude-3-7-sonnet", 3.0, 15.0),
    ("claude-3-5-sonnet", 3.0, 15.0),
    ("claude-haiku-5", 0.80, 4.0),
    ("claude-haiku-4", 0.80, 4.0),
    ("claude-3-5-haiku", 0.80, 4.0),
    # OpenAI
    ("gpt-4.1-mini", 0.40, 1.60),
    ("gpt-4.1-nano", 0.10, 0.40),
    ("gpt-4.1", 2.0, 8.0),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.0),
    ("o4-mini", 1.10, 4.40),
    ("o3-mini", 1.10, 4.40),
    ("o3", 2.0, 8.0),
    # Google Gemini
    ("gemini-2.5-pro", 1.25, 10.0),
    ("gemini-2.5-flash", 0.15, 0.60),
    ("gemini-2.0-flash", 0.10, 0.40),
)

_ACTIVE_USAGE_SINK: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "orbitscan_cad_usage_sink",
    default=None,
)


def _record_provider_call_usage(
    *,
    provider_id: str,
    model: str,
    input_tokens: Optional[int],
    output_tokens: Optional[int],
    elapsed_seconds: float,
) -> None:
    """Push real token/latency measurements from a provider HTTP call into the active job sink."""
    sink = _ACTIVE_USAGE_SINK.get()
    if sink is None:
        return
    sink["provider_id"] = provider_id
    sink["model"] = model
    sink["input_tokens"] = input_tokens
    sink["output_tokens"] = output_tokens
    sink["elapsed_seconds"] = max(0.0, float(elapsed_seconds))
    sink["recorded"] = True


def estimate_usage_cost(
    provider_id: str,
    model: str,
    input_tokens: Optional[int],
    output_tokens: Optional[int],
) -> Tuple[Optional[float], str]:
    """Return ``(cost_usd, cost_source)`` without ever fabricating estimates.

    - Local providers (``ollama``, ``lmstudio``, ``llamacpp_vllm``) -> ``(0.0, "local_free")``
    - Known cloud provider model with real token counts -> ``(round(usd, 6), "estimated_usd")``
    - Missing token counts OR unknown/custom model rate -> ``(None, "unavailable")``
    """
    pid = str(provider_id or "").strip().lower()
    if pid in _LOCAL_FREE_PROVIDERS:
        return 0.0, "local_free"

    if (
        input_tokens is None
        or output_tokens is None
        or isinstance(input_tokens, bool)
        or isinstance(output_tokens, bool)
        or input_tokens < 0
        or output_tokens < 0
    ):
        return None, "unavailable"

    # Only compute static rates for first-party cloud providers where pricing is well-defined
    if pid not in ("anthropic", "openai", "google_gemini"):
        return None, "unavailable"

    norm_model = str(model or "").strip().lower()
    if norm_model.startswith("models/"):
        norm_model = norm_model[len("models/"):]
    for prefix, in_rate, out_rate in _MODEL_PRICING_USD_PER_MTOK:
        if norm_model == prefix or norm_model.startswith(prefix + "-") or norm_model.startswith(prefix + "."):
            usd = (float(input_tokens) * in_rate + float(output_tokens) * out_rate) / 1_000_000.0
            return round(usd, 6), "estimated_usd"
    return None, "unavailable"


def record_job_usage_telemetry(
    job: Dict[str, Any],
    *,
    provider_id: str,
    model: str,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    elapsed_seconds: Optional[float] = None,
    reported_cost_usd: Optional[float] = None,
) -> Dict[str, Any]:
    """Accumulate real token counts, latency, and honest USD cost telemetry onto ``job['usage_telemetry']``."""
    prev = job.get("usage_telemetry") if isinstance(job.get("usage_telemetry"), dict) else {}
    in_tok = int(input_tokens) if isinstance(input_tokens, int) and not isinstance(input_tokens, bool) and input_tokens >= 0 else None
    out_tok = int(output_tokens) if isinstance(output_tokens, int) and not isinstance(output_tokens, bool) and output_tokens >= 0 else None

    if reported_cost_usd is not None and not isinstance(reported_cost_usd, bool):
        try:
            rep_f = float(reported_cost_usd)
            if math.isfinite(rep_f) and rep_f >= 0.0:
                call_cost: Optional[float] = round(rep_f, 6)
                call_source = "estimated_usd"
            else:
                call_cost, call_source = estimate_usage_cost(provider_id, model, in_tok, out_tok)
        except (TypeError, ValueError):
            call_cost, call_source = estimate_usage_cost(provider_id, model, in_tok, out_tok)
    else:
        call_cost, call_source = estimate_usage_cost(provider_id, model, in_tok, out_tok)

    prev_calls = int(prev.get("calls") or 0)
    prev_in = prev.get("input_tokens")
    prev_out = prev.get("output_tokens")
    prev_elapsed = float(prev.get("elapsed_seconds") or 0.0)
    prev_cost = prev.get("cost_usd")
    prev_source = str(prev.get("cost_source") or "")

    # Accumulate tokens cleanly (stay None if never observed)
    if in_tok is not None:
        acc_in: Optional[int] = (int(prev_in) if isinstance(prev_in, int) else 0) + in_tok
    else:
        acc_in = int(prev_in) if isinstance(prev_in, int) else None

    if out_tok is not None:
        acc_out: Optional[int] = (int(prev_out) if isinstance(prev_out, int) else 0) + out_tok
    else:
        acc_out = int(prev_out) if isinstance(prev_out, int) else None

    acc_total: Optional[int] = (acc_in + acc_out) if (acc_in is not None and acc_out is not None) else None

    add_elapsed = 0.0
    if elapsed_seconds is not None and not isinstance(elapsed_seconds, bool):
        try:
            ef = float(elapsed_seconds)
            if math.isfinite(ef) and ef > 0.0:
                add_elapsed = ef
        except (TypeError, ValueError):
            pass
    acc_elapsed = round(prev_elapsed + add_elapsed, 3)

    # Accumulate cost honestly: never fabricate a sum if any paid call has unavailable cost
    if prev_calls == 0:
        acc_cost = call_cost
        acc_source = call_source
    elif prev_source == "unavailable" or call_source == "unavailable":
        acc_cost = None
        acc_source = "unavailable"
    elif prev_source == "local_free" and call_source == "local_free":
        acc_cost = 0.0
        acc_source = "local_free"
    else:
        acc_cost = round(float(prev_cost or 0.0) + float(call_cost or 0.0), 6)
        acc_source = "estimated_usd"

    telemetry: Dict[str, Any] = {
        "input_tokens": acc_in,
        "output_tokens": acc_out,
        "total_tokens": acc_total,
        "elapsed_seconds": acc_elapsed,
        "cost_usd": acc_cost,
        "cost_source": acc_source,
        "calls": prev_calls + 1,
    }
    job["usage_telemetry"] = telemetry
    return telemetry


def compute_preprint_dfam_summary(
    stl_path: Optional[Path],
    cad_qa: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Run a lightweight, fail-safe pre-print DFAM summary on a completed CAD STL mesh."""
    if stl_path is None:
        return None
    p = Path(stl_path)
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size <= 0:
            return None
    except OSError:
        return None

    try:
        import numpy as np
        import trimesh

        loaded = trimesh.load(str(p), force="mesh")
        if isinstance(loaded, trimesh.Scene):
            loaded = loaded.dump(concatenate=True)
        if not isinstance(loaded, trimesh.Trimesh) or len(loaded.faces) == 0:
            return None

        watertight = bool(loaded.is_watertight)
        try:
            components = len(loaded.split(only_watertight=False))
        except Exception:
            components = 1

        if isinstance(cad_qa, dict) and cad_qa.get("non_manifold_edges") is not None:
            non_manifold_edges = int(cad_qa.get("non_manifold_edges") or 0)
        else:
            edges_sorted = np.sort(loaded.edges, axis=1)
            _, counts = np.unique(edges_sorted, axis=0, return_counts=True)
            non_manifold_edges = int(np.sum(counts != 2))

        total_area = max(float(loaded.area), 1e-6)
        normals = np.asarray(loaded.face_normals, dtype=np.float64)
        areas = np.asarray(loaded.area_faces, dtype=np.float64)
        centers = np.asarray(loaded.triangles_center, dtype=np.float64)
        z_min = float(loaded.bounds[0][2])

        # Bottom bed contact area (faces near Z_min pointing downward)
        bed_mask = (centers[:, 2] <= z_min + 0.35) & (normals[:, 2] < -0.7)
        bed_contact_area_mm2 = round(float(np.sum(areas[bed_mask])), 2)

        if isinstance(cad_qa, dict) and cad_qa.get("overhang_gt45_pct") is not None:
            overhang_pct = round(float(cad_qa.get("overhang_gt45_pct") or 0.0), 2)
        else:
            oh_mask = (normals[:, 2] < -0.7071) & (centers[:, 2] > z_min + 0.5)
            overhang_pct = round(float(np.sum(areas[oh_mask])) / total_area * 100.0, 2)

        best_orientation = str((cad_qa or {}).get("best_orientation") or "upright_+Z")
        if isinstance(cad_qa, dict) and "fits_build_plate" in cad_qa:
            fits_build_plate = bool(cad_qa.get("fits_build_plate"))
        elif isinstance(cad_qa, dict) and isinstance(cad_qa.get("printer_fit"), dict) and "fits" in cad_qa["printer_fit"]:
            fits_build_plate = bool(cad_qa["printer_fit"]["fits"])
        else:
            fits_build_plate = True
        printable = bool((cad_qa or {}).get("printable", watertight and non_manifold_edges == 0))

        # Lightweight min-wall estimate: prefer explicit qa_printability value; else fast extent/volume heuristic
        min_wall_mm_est: Optional[float] = None
        if isinstance(cad_qa, dict) and cad_qa.get("min_wall_mm") is not None:
            try:
                min_wall_mm_est = round(float(cad_qa["min_wall_mm"]), 2)
            except (TypeError, ValueError):
                min_wall_mm_est = None
        if min_wall_mm_est is None:
            try:
                extents = [float(v) for v in loaded.extents]
                min_ext = min(extents) if extents else 0.0
                if watertight and loaded.volume > 0 and total_area > 0:
                    # 2 * V / A gives exact thickness for a thin slab/shell; cap at min bounding extent
                    slab_est = min(min_ext, (2.0 * float(loaded.volume)) / total_area)
                    if math.isfinite(slab_est) and slab_est > 0:
                        min_wall_mm_est = round(slab_est, 2)
                elif min_ext > 0:
                    min_wall_mm_est = round(min_ext, 2)
            except Exception:
                min_wall_mm_est = None

        warnings: list[str] = []
        if not watertight:
            warnings.append(f"Mesh is not watertight ({non_manifold_edges} open/non-manifold edges).")
        if components > 1:
            warnings.append(f"Mesh has {components} disconnected shell components.")
        if overhang_pct > 20.0:
            warnings.append(f"Significant overhangs ({overhang_pct:.1f}% > 45°) — supports or reorientation recommended.")
        if bed_contact_area_mm2 < 25.0:
            warnings.append(f"Small build-plate contact area ({bed_contact_area_mm2:.1f} mm²) — consider a brim.")
        if min_wall_mm_est is not None and min_wall_mm_est < 1.2:
            warnings.append(f"Thin feature estimate ({min_wall_mm_est:.2f} mm < 1.2 mm) — verify nozzle wall count.")
        if not fits_build_plate:
            warnings.append(
                "Exceeds single build plate — can be split into pieces in your slicer or scaled down to print in one piece."
            )

        return {
            "watertight": watertight,
            "connected_components": int(components),
            "non_manifold_edges": int(non_manifold_edges),
            "overhang_pct": overhang_pct,
            "best_orientation": best_orientation,
            "bed_contact_area_mm2": bed_contact_area_mm2,
            "min_wall_mm_est": min_wall_mm_est,
            "fits_build_plate": fits_build_plate,
            "printable": printable,
            "warnings": warnings,
        }
    except Exception:
        return None


def compute_job_ui_state(job: Dict[str, Any]) -> str:
    """Compute the canonical backend-owned UI state enum for a CAD job (8 fixed values)."""
    status = str(job.get("status") or "").strip().lower()
    stage = str(job.get("stage") or "").strip().lower()
    handoff_reason = str(job.get("handoff_reason") or "").strip().lower()
    pause_reason = str(job.get("pause_reason") or "").strip().lower()
    provider = str(job.get("ai_provider") or "").strip().lower()
    err_txt = str(job.get("error") or "")

    if status == "queued":
        return "queued"
    if status == "completed":
        return "completed"
    if status in ("cancelled", "interrupted"):
        return "failed_stopped"
    if status == "paused":
        if (
            pause_reason == "usage_limit"
            or stage == "usage_limit"
            or bool(job.get("usage_limit"))
            or _detect_usage_limit(err_txt) is not None
        ):
            return "usage_limit_paused"
        return "failed_stopped"
    if status == "handoff_ready":
        if handoff_reason == "exec_consent_required":
            return "handoff_exec_consent"
        if handoff_reason in ("missing_api_key", "adapter_requires_mcp"):
            return "failed_setup"
        if handoff_reason == "no_stl_output":
            return "failed_iteratable"
        if provider in ("claude_code", "opencode", "t3_code") and not is_cad_code_exec_enabled() and handoff_reason != "external_mcp":
            return "handoff_exec_consent"
        return "running"
    if status in ("running", "waiting_input"):
        return "running"
    if status == "failed":
        if (
            pause_reason == "usage_limit"
            or bool(job.get("usage_limit"))
            or _detect_usage_limit(err_txt) is not None
        ):
            return "usage_limit_paused"
        low_err = err_txt.lower()
        if job.get("cancel_requested") is True or "cancelled by user" in low_err or "canceled by user" in low_err:
            return "failed_stopped"
        fg = job.get("failure_guidance") if isinstance(job.get("failure_guidance"), dict) else None
        if fg is None:
            fg = _build_failure_guidance(
                job,
                job_dir=None,
                error_text=err_txt,
                deviation=job.get("deviation") if isinstance(job.get("deviation"), dict) else None,
                cad_qa=job.get("printability") if isinstance(job.get("printability"), dict) else None,
                missing_openscad_src=bool(job.get("editable_source_missing", False)),
                openscad_verified=bool(job.get("openscad_verified", True)),
                openscad_verify_msg=str(job.get("openscad_verify_message") or ""),
            )
        cat = str(fg.get("category") or "").strip().lower()
        if cat in ("auth_or_config", "connection_error") or fg.get("needs_setup") is True:
            return "failed_setup"
        if (
            cat == "generic_error"
            and not fg.get("has_draft_cad")
            and not isinstance(job.get("deviation"), dict)
        ):
            return "failed_stopped"
        return "failed_iteratable"

    return "running" if job.get("process_alive") else "failed_iteratable"


def compute_job_capabilities(
    job: Dict[str, Any],
    *,
    ui_state: Optional[str] = None,
    scans_dir: Optional[Path] = None,
) -> Dict[str, bool]:
    """Compute canonical UI action capabilities for a CAD job."""
    state = ui_state or compute_job_ui_state(job)
    base_scans = Path(scans_dir) if scans_dir is not None else SCANS_DIR
    exec_src = cad_code_exec_source(base_scans)
    exec_env_disabled = exec_src == "env_disabled"
    can_allow_exec = exec_src == "default_off"

    artifact_names: list[str] = []
    for item in job.get("artifacts") or []:
        if isinstance(item, dict) and item.get("name"):
            artifact_names.append(str(item["name"]).lower())
        elif isinstance(item, str) and item.strip():
            artifact_names.append(item.strip().lower())

    scan_id = str(job.get("scan_id") or "").strip()
    job_id = str(job.get("id") or job.get("job_id") or "").strip()

    has_step = any(n.endswith((".step", ".stp")) for n in artifact_names)
    has_cad_stl = bool(job.get("rebuilt_stl_url")) or any(
        n == "rebuilt_cad_mm.stl" for n in artifact_names
    )
    has_raw_scan = False

    if scan_id and "/" not in scan_id and "\\" not in scan_id and ".." not in scan_id:
        sdir = base_scans / scan_id
        out_dir = sdir / "output"
        if out_dir.is_dir() and not out_dir.is_symlink():
            for raw_name in (
                "stitched_full_360_mm.stl",
                "calibrated_part_mm.stl",
                "print_ready_cad_mm.stl",
                "reconstructed_mesh.obj",
            ):
                cand = out_dir / raw_name
                try:
                    if cand.is_file() and not cand.is_symlink() and cand.stat().st_size > 0:
                        has_raw_scan = True
                        break
                except OSError:
                    continue
        if job_id and "/" not in job_id and "\\" not in job_id and ".." not in job_id:
            jdir = sdir / "cad_job" / job_id
            if jdir.is_dir() and not jdir.is_symlink():
                if not has_step:
                    for sn in ("rebuilt_cad_mm.step", "rebuilt_cad_mm.stp"):
                        sp = jdir / sn
                        try:
                            if sp.is_file() and not sp.is_symlink() and sp.stat().st_size > 0:
                                has_step = True
                                break
                        except OSError:
                            continue
                if not has_cad_stl:
                    stlp = jdir / "rebuilt_cad_mm.stl"
                    try:
                        if stlp.is_file() and not stlp.is_symlink() and stlp.stat().st_size > 0:
                            has_cad_stl = True
                    except OSError:
                        pass

    can_resume = (
        state in ("usage_limit_paused", "failed_iteratable", "failed_stopped", "failed_setup", "handoff_exec_consent")
        or bool(job.get("can_resume"))
    ) and state not in ("queued", "running", "completed")
    can_annotate = state in ("completed", "failed_iteratable", "usage_limit_paused") and has_cad_stl
    can_open_slicer = bool(has_cad_stl or has_raw_scan) and state not in ("queued", "running")
    can_download_step = bool(has_step)

    return {
        "can_resume": bool(can_resume),
        "can_annotate": bool(can_annotate),
        "can_open_slicer": bool(can_open_slicer),
        "can_download_step": bool(can_download_step),
        "can_allow_exec": bool(can_allow_exec),
        "exec_consent_env_disabled": bool(exec_env_disabled),
        "has_raw_scan": bool(has_raw_scan),
    }


def _enrich_job_live_timings(job: Dict[str, Any]) -> Dict[str, Any]:
    """Compute live elapsed_seconds/last_activity_age_seconds/queue_position, canonical ui_state/capabilities,
    and backfill failure_guidance non-destructively."""
    status = str(job.get("status") or "").lower()
    if status == "queued":
        jid = str(job.get("id") or "")
        qpos = heavy_job_runner.get_queue_position(jid)
        if qpos is not None:
            job["queue_position"] = qpos
        job["process_alive"] = False
        ui_st = compute_job_ui_state(job)
        job["ui_state"] = ui_st
        job["capabilities"] = compute_job_capabilities(job, ui_state=ui_st)
        return job
    if status in ("running", "waiting_input"):
        job["queue_position"] = None
        now_ts = time.time()
        raw_started = job.get("started_epoch")
        if raw_started is not None and not isinstance(raw_started, bool):
            try:
                started_f = float(raw_started)
                if math.isfinite(started_f):
                    job["elapsed_seconds"] = int(max(0.0, now_ts - started_f))
            except (TypeError, ValueError):
                pass
        raw_act = job.get("last_activity_epoch")
        age: Optional[float] = None
        if raw_act is not None and not isinstance(raw_act, bool):
            try:
                act_f = float(raw_act)
                if math.isfinite(act_f):
                    age = round(max(0.0, now_ts - act_f), 1)
            except (TypeError, ValueError):
                age = None
        job["last_activity_age_seconds"] = age
        ui_st = compute_job_ui_state(job)
        job["ui_state"] = ui_st
        job["capabilities"] = compute_job_capabilities(job, ui_state=ui_st)
        return job

    copy_job = dict(job)
    if (
        status == "failed"
        and not copy_job.get("failure_guidance")
        and not _detect_usage_limit(str(copy_job.get("error") or ""))
    ):
        copy_job["failure_guidance"] = _build_failure_guidance(
            copy_job,
            job_dir=None,
            error_text=str(copy_job.get("error") or ""),
            deviation=copy_job.get("deviation") if isinstance(copy_job.get("deviation"), dict) else None,
            cad_qa=copy_job.get("printability") if isinstance(copy_job.get("printability"), dict) else None,
            missing_openscad_src=bool(copy_job.get("editable_source_missing", False)),
            openscad_verified=bool(copy_job.get("openscad_verified", True)),
            openscad_verify_msg=str(copy_job.get("openscad_verify_message") or ""),
        )
    ui_st = compute_job_ui_state(copy_job)
    copy_job["ui_state"] = ui_st
    copy_job["capabilities"] = compute_job_capabilities(copy_job, ui_state=ui_st)
    return copy_job


def _pause_job_for_usage_limit(
    job: Dict[str, Any],
    job_dir: Path,
    job_id: str,
    exc: _UsageLimitError,
    *,
    stashed_stl: Optional[Path] = None,
) -> None:
    """Pause a job cleanly on usage/rate/quota/credit limit while preserving all workspace progress."""
    preferred_stl = job_dir / "rebuilt_cad_mm.stl"
    has_valid_stl = preferred_stl.is_file() and not preferred_stl.is_symlink() and preferred_stl.stat().st_size > 0
    if not has_valid_stl:
        _restore_stashed_stl(job_dir, stashed_stl)

    prev_stage = str(job.get("stage") or "generating_cad")
    _refresh_job_artifacts(job, job_dir, job_id)
    cad_adapter = str(job.get("cad_adapter") or "solidcraft")
    ckpt = _summarize_workspace_checkpoint(job_dir, cad_adapter)

    provider_id = exc.provider or str(job.get("ai_provider") or "")
    model_id = exc.model or str(job.get("model") or "")
    msg = _sanitize_usage_limit_message(exc.message, max_len=320) or "AI provider usage or rate limit reached."

    job["status"] = "paused"
    job["stage"] = "usage_limit"
    job["pause_reason"] = "usage_limit"
    job["can_resume"] = True
    job["waiting_for_agent"] = False
    job["process_alive"] = False
    job["failure_guidance"] = None
    job["error"] = msg
    job["workspace_file_count"] = _count_workspace_files(job_dir)
    job["usage_limit"] = {
        "provider": provider_id,
        "model": model_id,
        "message": msg,
        "retry_after_seconds": exc.retry_after_seconds,
        "reset_hint": exc.reset_hint,
        "detected_at": _now_iso(),
        "previous_stage": prev_stage,
        "workspace_files": ckpt["files"],
    }
    job["latest_activity"] = (
        f"Paused due to usage limit on {provider_id} ({model_id}) — select another model to resume seamlessly"
    )[:220]
    job["log"].append(f"PAUSED (USAGE LIMIT): {msg}")
    if len(job["log"]) > 150:
        job["log"] = job["log"][-150:]
    _save_job_state(job_dir, job)
