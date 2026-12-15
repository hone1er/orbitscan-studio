# SPDX-License-Identifier: AGPL-3.0-or-later
"""Log of real prints: what was printed with which settings, how it came out, why, and what to do next time.

One JSON object per line in `docs/print-log.jsonl`, tracked in git and read at intake. Settings are read from the
plate file; what nobody knows stays null.
"""

from __future__ import annotations

from datetime import date as _date
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from meshkit.evidence import file_record
from meshkit.plate import read_plate

PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_LOG = PROJECT_ROOT / "docs" / "print-log.jsonl"
RESULTS = ("worked", "partly", "failed", "unknown")
CAUSE_STATUS = ("confirmed", "suspected", "unknown")


def read_log(log_path: str | Path | None = None) -> list[dict[str, Any]]:
    p = Path(log_path or DEFAULT_LOG)
    if not p.is_file():
        if log_path is not None:
            raise FileNotFoundError(f"Print log not found: {p}")
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def add_print(
    part: str,
    result: str,
    what_happened: str,
    plate_path: str | Path | None = None,
    photos: Sequence[str | Path] = (),
    cause: str | None = None,
    cause_status: str = "unknown",
    evidence: str | None = None,
    rule: str | None = None,
    reported_by: str = "user",
    date: str | None = None,
    material: str | None = None,
    support_strategy: str | None = None,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Append one real print. Settings come from the plate; without a plate only what is stated here is recorded."""
    if result not in RESULTS:
        raise ValueError(f"result must be one of {', '.join(RESULTS)}")
    if cause_status not in CAUSE_STATUS:
        raise ValueError(f"cause_status must be one of {', '.join(CAUSE_STATUS)}")
    if cause and cause_status == "unknown":
        raise ValueError("Say whether the cause is confirmed (a reprint proved it) or only suspected.")
    if cause_status == "confirmed" and not evidence:
        raise ValueError("A confirmed cause needs evidence: say what the cause rests on, for example which single change the reprint made and who reported it.")
    if date is not None and date != "unknown":
        _date.fromisoformat(date)
    plate = settings = None
    if plate_path is not None:
        info = read_plate(plate_path)
        stated = {"material": (material, info["materials"]["part"]), "support_strategy": (support_strategy, info["materials"]["support_strategy"])}
        wrong = [f"{k} {a!r}, plate says {b!r}" for k, (a, b) in stated.items() if a is not None and b is not None and a != b]
        if wrong:
            raise ValueError("Stated settings disagree with the plate: " + "; ".join(wrong) + ". Leave them out, or log the right plate.")
        plate = {"path": _short(info["path"]), "sha256": info["sha256"], "sliced": info["sliced"]}
        settings = {"materials": info["materials"], "filaments": info["filaments"], "hours": info["hours"], "layer_ranges": info["layer_ranges"], **info["settings"]}
    entry = {
        "date": date or _date.today().isoformat(),
        "part": part,
        "result": result,
        "what_happened": what_happened,
        "cause": cause,
        "cause_status": cause_status,
        "evidence": evidence,
        "rule": rule,
        "material": (settings["materials"]["part"] if settings else None) or material,
        "support_strategy": (settings["materials"]["support_strategy"] if settings else None) or support_strategy,
        "plate": plate,
        "settings": settings,
        "photos": [{**file_record(p), "path": _short(p)} for p in photos],
        "reported_by": reported_by,
    }
    missing = [p["path"] for p in entry["photos"] if p["sha256"] is None]
    if missing:
        raise FileNotFoundError(f"Photo not found: {', '.join(missing)}")
    p = Path(log_path or DEFAULT_LOG)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"log_path": str(p), "entry": entry}


def _short(path: str | Path) -> str:
    p = Path(path).expanduser().resolve()
    return str(p.relative_to(PROJECT_ROOT)) if p.is_relative_to(PROJECT_ROOT) else str(p)


def summarize(entries: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The short form an agent reads at intake."""
    keys = ("date", "part", "result", "material", "support_strategy", "what_happened", "cause", "cause_status", "evidence", "rule")
    return [{k: e.get(k) for k in keys} for e in entries]


def relevant_prints(spec: Mapping[str, Any], part_name: str | None, log_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Prints that bear on a part: the same part, or the same material. Without a material, all of them."""
    material = ((spec.get("material") or {}).get("part") or "").upper()
    name = str(part_name or "").casefold()
    out = [
        e
        for e in read_log(log_path)
        if not material or (material != "?" and str(e.get("material") or "").upper() in ("", material)) or (name and (name in e["part"].casefold() or e["part"].casefold() in name))
    ]
    return summarize(out)
