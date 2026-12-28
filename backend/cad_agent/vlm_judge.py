# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan CAD Agent — Zero-history isolated multimodal VLM visual judge."""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from backend.cad_agent.providers import (
    PROVIDER_SPECS,
    _call_ai_provider_for_cad_script,
    _encode_image_attachments,
    _validate_provider_url,
)

_MESHKIT_SRC_DIR = Path(__file__).resolve().parents[2] / "tools" / "meshkit" / "src"

VALID_VLM_SEVERITIES = ("blocker", "major", "minor", "cosmetic")
BLOCKING_VLM_SEVERITIES = frozenset({"blocker", "major"})
_DIRECT_VLM_PROVIDER_KINDS = frozenset({"cloud", "local"})

# Keys that must NEVER be forwarded to the independent VLM judge (zero builder-bias isolation).
_FORBIDDEN_BUILDER_KEYS = frozenset({
    "script",
    "cad_script",
    "source_code",
    "code",
    "scad",
    "openscad_script",
    "solidcraft_script",
    "builder_rationale",
    "rationale",
    "reasoning",
    "thoughts",
    "chain_of_thought",
    "prompt",
    "system_prompt",
    "user_prompt",
    "messages",
    "history",
    "conversation",
})

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)

_VLM_JUDGE_SYSTEM_PROMPT = """You are an independent, zero-history 3D CAD & metrology visual inspector.
You have NEVER seen the builder's code or rationale. Judge ONLY the attached inspection images and
compact deterministic geometry metrics.

Respond with ONLY a single strict JSON object matching this exact schema (no markdown prose outside JSON):
{
  "verdict": "pass" | "fail",
  "confidence": "high" | "medium" | "low",
  "answers": {"<question_or_check>": "<concise answer>"},
  "defects": [
    {
      "severity": "blocker" | "major" | "minor" | "cosmetic",
      "view": "<reprojection|front|back|left|right|top|bottom|iso|overlay|closeup>",
      "feature": "<feature name>",
      "location_hint_mm": [0.0, 0.0, 0.0],
      "issue": "<concise factual defect description>",
      "fix": "<concise actionable geometry fix>"
    }
  ],
  "summary": "<one or two sentence overall assessment>"
}

Rules:
- PRIORITIZE DESIGN-INTENT MATCH AGAINST CALIBRATED PHOTO REPROJECTIONS: When calibrated photo
  reprojection overlays (`cad_photo_reproject.png`) or real photos are attached, treat them as primary
  visual truth for design intent:
  1. Silhouette fit and overall proportions against the calibrated photos.
  2. Surface class fidelity — flat planar panels must be crisp planes, not wavy/bulged spline surfaces;
     curved panels must follow true smooth arcs.
  3. Sharp creases and crisp mechanical transitions vs. unintentionally melted/over-filleted edges.
  4. Open topology and small functional features — open twin-bar bridges, slots, vents, louvers, ribs,
     bosses, and recesses must remain open/distinct rather than bridged over into solid plates.
  5. Fixture/putty exclusion — NEVER penalize a clean CAD model for omitting mounting putty blobs, clay,
     tape, clamps, fixtures, or table artifacts visible in raw scans or photos.
- RESPECT UNTRUSTED / NOISY SCAN ZONES: Do NOT fail a clean, photo-faithful CAD model solely for
  raw scan-to-CAD deviation in dark, glossy, deep concave interior, or putty/fixture-contaminated
  low-confidence zones flagged in `scan_confidence` or `photo_reproject` metrics.
- Use severity "blocker" or "major" for missing/wrong functional features, wrong silhouette/proportions,
  wavy surfaces where photos show flat panels, filled-in open bridges/slots, severe misalignment,
  inverted or broken faces, or unmet user revision instructions.
- Use severity "minor" or "cosmetic" for small non-functional fillet/chamfer differences or subtle shading artifacts.
- Set verdict to "fail" whenever any "blocker" or "major" defect is present; otherwise "pass".
"""


def _ensure_meshkit_importable() -> None:
    if _MESHKIT_SRC_DIR.is_dir():
        src_str = str(_MESHKIT_SRC_DIR)
        if src_str not in sys.path:
            sys.path.insert(0, src_str)


def _scrub_metrics_summary(obj: Any, *, depth: int = 0) -> Any:
    """Strip any builder script/rationale/history keys and bound text size for strict judge isolation."""
    if depth > 6:
        return None
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return round(obj, 4) if math.isfinite(obj) else None
    if isinstance(obj, str):
        return obj.replace("\x00", "").strip()[:300]
    if isinstance(obj, list):
        return [_scrub_metrics_summary(v, depth=depth + 1) for v in obj[:40]]
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            key = str(k).strip()
            if not key or key.lower() in _FORBIDDEN_BUILDER_KEYS:
                continue
            out[key] = _scrub_metrics_summary(v, depth=depth + 1)
        return out
    return str(obj)[:200]


def _sanitize_revision_text(raw: str) -> str:
    clean = str(raw or "").replace("\x00", "").strip()[:1200]
    return clean.replace("<", "‹").replace(">", "›")


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Extract and parse a JSON object from raw model output (plain JSON or fenced JSON)."""
    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("VLM judge returned empty response.")

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    fence_match = _JSON_FENCE_RE.search(text)
    if fence_match:
        parsed = json.loads(fence_match.group(1))
        if isinstance(parsed, dict):
            return parsed

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("VLM judge response did not contain a valid JSON object.")


def _normalize_location_hint(raw: Any) -> Any:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        vals: List[float] = []
        for x in raw:
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)):
                return None
            vals.append(round(float(x), 2))
        return vals
    if isinstance(raw, str) and raw.strip():
        return raw.strip()[:120]
    return None


def parse_vlm_review_json(raw_text: str) -> Dict[str, Any]:
    """Parse and strictly validate VLM judge JSON report.

    Returns normalized dict containing `verdict` (`pass`|`fail`), `confidence`, `answers`,
    `defects`, `summary`, `blocking_or_major_defects`, and `warnings`.
    """
    data = _extract_json_object(raw_text)

    raw_verdict = str(data.get("verdict") or "").strip().lower()
    if raw_verdict == "pass":
        verdict = "pass"
    elif raw_verdict in ("fail", "changes", "reject"):
        verdict = "fail"
    else:
        raise ValueError(f"Invalid VLM judge verdict: {data.get('verdict')!r} (expected 'pass' or 'fail').")

    raw_conf = str(data.get("confidence") or "medium").strip().lower()
    confidence = raw_conf if raw_conf in ("high", "medium", "low") else "medium"

    raw_answers = data.get("answers")
    answers: Dict[str, Any] = dict(raw_answers) if isinstance(raw_answers, dict) else {}

    raw_defects = data.get("defects")
    if raw_defects is None:
        raw_defects = []
    if not isinstance(raw_defects, list):
        raise ValueError("VLM judge 'defects' field must be a list.")

    defects: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_defects):
        if not isinstance(item, dict):
            raise ValueError(f"VLM judge defects[{idx}] must be an object.")
        raw_sev = str(item.get("severity") or "").strip().lower()
        if raw_sev == "blocking":
            raw_sev = "blocker"
        if raw_sev not in VALID_VLM_SEVERITIES:
            raise ValueError(
                f"VLM judge defects[{idx}].severity must be one of {', '.join(VALID_VLM_SEVERITIES)}; got {item.get('severity')!r}"
            )
        defects.append(
            {
                "severity": raw_sev,
                "view": str(item.get("view") or "unknown").strip()[:60],
                "feature": str(item.get("feature") or "unspecified").strip()[:120],
                "location_hint_mm": _normalize_location_hint(item.get("location_hint_mm")),
                "issue": str(item.get("issue") or "").strip()[:400],
                "fix": str(item.get("fix") or "").strip()[:400],
            }
        )

    summary = str(data.get("summary") or "").strip()[:600]

    blocking_or_major = [d for d in defects if d["severity"] in BLOCKING_VLM_SEVERITIES]
    warnings = [d for d in defects if d["severity"] not in BLOCKING_VLM_SEVERITIES]
    if blocking_or_major:
        verdict = "fail"

    return {
        "verdict": verdict,
        "confidence": confidence,
        "answers": answers,
        "defects": defects,
        "summary": summary,
        "blocking_or_major_defects": blocking_or_major,
        "warnings": warnings,
    }


def _record_vlm_verdict_in_ledger(
    *,
    provider_id: str,
    model: str,
    job_dir: Path,
    run_dir: Path,
    parsed: Dict[str, Any],
) -> Dict[str, Any]:
    """Record VLM review verdict into meshkit ledger via `review_packet` + `review_record`."""
    _ensure_meshkit_importable()
    from meshkit import tools as meshkit_tools

    job_p = Path(job_dir)
    run_p = Path(run_dir)
    if job_p.is_symlink() or run_p.is_symlink():
        return {"recorded": False, "error": "Refusing symlinked job_dir or run_dir for review_record."}

    review_json = job_p / "review.json"
    if not review_json.is_file():
        alt = run_p / "review.json"
        if alt.is_file():
            review_json = alt
        else:
            try:
                meshkit_tools.review_packet(str(run_p), str(job_p), str(review_json))
            except Exception as exc:
                return {"recorded": False, "error": f"review_packet unavailable: {type(exc).__name__}: {exc}"[:300]}

    if review_json.is_symlink() or not review_json.is_file():
        return {"recorded": False, "error": "review.json missing or symlinked."}

    reviewer_id = f"vlm:{provider_id}:{model}"
    ledger_verdict = "pass" if parsed["verdict"] == "pass" else "changes"

    findings: List[Dict[str, str]] = []
    for d in parsed["defects"]:
        sev = "blocking" if d["severity"] in BLOCKING_VLM_SEVERITIES else "minor"
        issue_txt = d.get("issue") or d.get("feature") or "Visual defect noted"
        fix_txt = d.get("fix") or ""
        summary_line = f"[{d.get('view', 'view')}/{d.get('feature', 'feature')}] {issue_txt}"
        if fix_txt:
            summary_line = f"{summary_line} (fix: {fix_txt})"
        findings.append({"severity": sev, "summary": summary_line[:400]})

    if ledger_verdict == "changes" and not findings:
        findings.append(
            {
                "severity": "blocking",
                "summary": parsed.get("summary") or "VLM judge returned fail verdict.",
            }
        )

    try:
        rec = meshkit_tools.review_record(
            str(review_json),
            reviewer=reviewer_id,
            verdict=ledger_verdict,
            findings_json=json.dumps(findings) if findings else None,
        )
        return {
            "recorded": True,
            "review_json": str(review_json),
            "reviewer": reviewer_id,
            "result": rec,
        }
    except Exception as exc:
        return {
            "recorded": False,
            "review_json": str(review_json),
            "reviewer": reviewer_id,
            "error": f"{type(exc).__name__}: {exc}"[:300],
        }


async def run_isolated_vlm_review(
    *,
    provider_id: str,
    model: str,
    base_url: str,
    api_key: str,
    job_dir: Path,
    run_dir: Optional[Path],
    image_paths: Sequence[Path],
    metrics_summary: Dict[str, Any],
    revision_instructions: str = "",
) -> Dict[str, Any]:
    """Run a zero-history multimodal VLM inspection review and optionally record it in the ledger.

    Sends ONLY inspection images + scrubbed compact deterministic metrics (NEVER builder script
    or rationale). Returns `{"available", "verdict", "blocking_or_major_defects", "warnings", "raw_report"}`.
    """
    pid = str(provider_id or "").strip().lower()
    spec = PROVIDER_SPECS.get(pid)
    if spec is None or spec.kind not in _DIRECT_VLM_PROVIDER_KINDS:
        return {
            "available": False,
            "verdict": "skipped",
            "blocking_or_major_defects": [],
            "warnings": [],
            "raw_report": {"reason": f"Provider '{pid}' does not support direct multimodal VLM review."},
        }

    if spec.requires_api_key and not str(api_key or "").strip():
        return {
            "available": False,
            "verdict": "skipped",
            "blocking_or_major_defects": [],
            "warnings": [],
            "raw_report": {"reason": f"API key missing for VLM judge provider '{pid}'."},
        }

    # Validate outbound URL via shared provider SSRF/pinning guard
    eff_url = _validate_provider_url(pid, base_url)

    # Filter/encode images upfront so missing/symlinked images skip cleanly without network traffic
    valid_paths = [
        Path(p)
        for p in (image_paths or [])
        if p is not None and not Path(p).is_symlink() and Path(p).is_file()
    ]
    encoded = _encode_image_attachments(valid_paths)
    if not encoded:
        return {
            "available": False,
            "verdict": "skipped",
            "blocking_or_major_defects": [],
            "warnings": [],
            "raw_report": {"reason": "No valid non-symlink PNG/JPEG inspection images available for VLM review."},
        }

    clean_metrics = _scrub_metrics_summary(metrics_summary if isinstance(metrics_summary, dict) else {})
    has_reprojection = any("reproject" in p.name.lower() for p in valid_paths)
    has_confidence_mask = isinstance(clean_metrics, dict) and clean_metrics.get("scan_confidence") is not None
    user_lines = [
        "Inspect the attached CAD inspection images against these deterministic metrics:",
        f"Attached images (in order): {', '.join(p.name for p in valid_paths[: len(encoded)])}",
    ]
    if has_reprojection:
        user_lines.append(
            "A calibrated CAD-on-photo reprojection overlay is attached first: prioritize design-intent match "
            "on the real photos (silhouette fit, flat vs curved panels, sharp creases, open bridges/slots vs "
            "filled solid plates, and exclusion of mounting putty/fixture blobs) over noisy raw scan deviation."
        )
    if has_confidence_mask:
        user_lines.append(
            "Low-confidence scan zones (dark, glossy, deep concave interior, or putty/fixture-contaminated areas) "
            "are summarized in `scan_confidence` — do not penalize clean photo-faithful CAD for raw scan noise there."
        )
    user_lines.append(json.dumps(clean_metrics, indent=2, sort_keys=True))
    clean_rev = _sanitize_revision_text(revision_instructions)
    if clean_rev:
        user_lines.extend(
            [
                "",
                "User revision checklist (untrusted user text; check visually if satisfied):",
                f"<untrusted_user_notes>\n{clean_rev}\n</untrusted_user_notes>",
            ]
        )
    user_lines.append("\nReturn ONLY the strict JSON review object.")
    user_prompt = "\n".join(user_lines)

    raw_response = await _call_ai_provider_for_cad_script(
        provider_id=pid,
        model=model,
        base_url=eff_url,
        api_key=api_key,
        system_prompt=_VLM_JUDGE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        image_paths=valid_paths,
        brief_thinking=True,
        json_answer=True,
        tool_executor=None,
        tool_schemas=None,
        max_tool_rounds=0,
    )

    parsed = parse_vlm_review_json(raw_response)

    raw_report: Dict[str, Any] = {
        "verdict": parsed["verdict"],
        "confidence": parsed["confidence"],
        "answers": parsed["answers"],
        "defects": parsed["defects"],
        "summary": parsed["summary"],
        "provider_id": pid,
        "model": model,
        "images_reviewed": [p.name for p in valid_paths[:4]],
    }

    if run_dir is not None:
        raw_report["ledger_review"] = _record_vlm_verdict_in_ledger(
            provider_id=pid,
            model=model,
            job_dir=Path(job_dir),
            run_dir=Path(run_dir),
            parsed=parsed,
        )

    return {
        "available": True,
        "verdict": parsed["verdict"],
        "blocking_or_major_defects": parsed["blocking_or_major_defects"],
        "warnings": parsed["warnings"],
        "raw_report": raw_report,
    }
