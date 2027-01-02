# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pre-Flight Workflow Approval Checkpoints (gates) for OrbitScan Studio.

Every checked checkpoint acts as a gate that must be green (approved for the
current artifact signature) before OrbitScan continues to the next workflow
step. Works identically across automatic (Zero-Touch AI Autopilot,
event-triggered pipelines, auto-print) and manual runs.

Keep this module pure (no imports from ``backend.server``) to prevent circular
imports across ``server``, ``cad_agent``, ``extensions``, ``pipelines``, and
``printer_bridge``.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

CHECKPOINT_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "scan_approval",
        "label": "Human approval for Scan required",
        "short_label": "Scan",
        "step_label": "Scan → 3D Mesh",
        "tooltip": (
            "Checking this box will request human approval of the captured scan photos "
            "before 3D mesh reconstruction runs."
        ),
        "inspect_stage": 1,
        "inspect_layer": "raw",
        "default_block_reason": (
            "Human approval for Scan is required before 3D mesh reconstruction can run."
        ),
    },
    {
        "id": "mesh_approval",
        "label": "Human approval for 3D Mesh required",
        "short_label": "3D Mesh",
        "step_label": "3D Mesh → AI CAD",
        "tooltip": (
            "Checking this box will request human approval of the reconstructed 3D mesh "
            "before AI Mesh → CAD or scan extensions run."
        ),
        "inspect_stage": 1,
        "inspect_layer": "raw",
        "default_block_reason": (
            "Human approval for 3D Mesh is required before AI Mesh → CAD or scan extensions can run."
        ),
    },
    {
        "id": "cad_approval",
        "label": "Human approval for CAD required",
        "short_label": "CAD",
        "step_label": "CAD → Extensions",
        "tooltip": (
            "Checking this box will request human approval of the finalized CAD output "
            "before any extensions run."
        ),
        "inspect_stage": 3,
        "inspect_layer": "cad",
        "default_block_reason": (
            "Human approval for CAD is required before any extensions or downstream steps can run."
        ),
    },
    {
        "id": "print_approval",
        "label": "Human approval for Print Dispatch required",
        "short_label": "Print",
        "step_label": "Print Dispatch",
        "tooltip": (
            "Checking this box will request human approval before sending or starting a print "
            "on your 3D printer."
        ),
        "inspect_stage": 3,
        "inspect_layer": "cad",
        "default_block_reason": (
            "Human approval for Print Dispatch is required before sending or starting a print."
        ),
    },
)

CHECKPOINT_IDS: Tuple[str, ...] = tuple(str(spec["id"]) for spec in CHECKPOINT_SPECS)
CHECKPOINT_SPEC_BY_ID: Dict[str, Dict[str, Any]] = {
    str(spec["id"]): dict(spec) for spec in CHECKPOINT_SPECS
}
DEFAULT_CHECKPOINTS: Dict[str, bool] = {cid: False for cid in CHECKPOINT_IDS}

_MAX_PENDING_ACTIONS = 20
_MAX_NOTE_LEN = 500


class CheckpointRequiredError(Exception):
    """Raised when a workflow action is blocked by an unapproved checkpoint gate."""

    def __init__(self, payload: Dict[str, Any]) -> None:
        self.payload = dict(payload)
        super().__init__(str(payload.get("detail") or "Workflow checkpoint approval required."))


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _sha1_prefix(value: Any, length: int = 12) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:length]


def normalize_checkpoints_config(raw: Any, *, strict: bool = False) -> Dict[str, bool]:
    """Normalize a checkpoint config dict.

    When ``strict=True``, reject non-dicts, unknown keys, and non-bool values
    with ``ValueError`` (for HTTP 400 validation). Non-strict mode fills missing
    or invalid keys with ``False``.
    """
    if strict:
        if not isinstance(raw, dict):
            raise ValueError("checkpoints must be an object mapping gate ids to booleans")
        unknown = [k for k in raw.keys() if not isinstance(k, str) or k not in CHECKPOINT_SPEC_BY_ID]
        if unknown:
            raise ValueError(
                f"Unknown checkpoint key(s): {', '.join(str(k) for k in unknown)}; "
                f"allowed: {', '.join(CHECKPOINT_IDS)}"
            )
        out: Dict[str, bool] = {}
        for k, v in raw.items():
            if not isinstance(v, bool):
                raise ValueError(f"Checkpoint '{k}' must be a boolean")
            out[k] = v
        return out

    src = raw if isinstance(raw, dict) else {}
    return {cid: src.get(cid) is True for cid in CHECKPOINT_IDS}


def _session_checkpoints_config(session_data: Dict[str, Any]) -> Dict[str, bool]:
    ap = session_data.get("auto_pipeline") if isinstance(session_data.get("auto_pipeline"), dict) else {}
    return normalize_checkpoints_config(ap.get("checkpoints"), strict=False)


def compute_artifact_signature(session_data: Dict[str, Any], gate: str) -> str:
    """Compute a deterministic fingerprint of the upstream artifact for ``gate``.

    Re-running an upstream stage changes its signature, automatically
    invalidating stale approvals for that gate.
    """
    if gate == "scan_approval":
        frames = session_data.get("frames") if isinstance(session_data.get("frames"), list) else []
        frame_ids = sorted(
            str(f.get("id") or f.get("filename") or idx)
            for idx, f in enumerate(frames)
            if isinstance(f, dict)
        )
        return f"frames:{len(frame_ids)}:{_sha1_prefix(frame_ids)}"

    if gate == "mesh_approval":
        recon = session_data.get("reconstruction") if isinstance(session_data.get("reconstruction"), dict) else {}
        met = session_data.get("metrology") if isinstance(session_data.get("metrology"), dict) else {}
        cleanup = session_data.get("cad_cleanup") if isinstance(session_data.get("cad_cleanup"), dict) else None
        stitch = session_data.get("dual_pass_stitch") if isinstance(session_data.get("dual_pass_stitch"), dict) else {}
        payload = {
            "recon_started_at": recon.get("started_at"),
            "recon_status": recon.get("status"),
            "dims": met.get("dimensions_mm"),
            "calibrated": met.get("calibrated"),
            "cleanup_at": cleanup.get("completed_at") or cleanup.get("updated_at") if cleanup else None,
            "cleanup_ok": cleanup.get("ok") if cleanup else None,
            "cleanup_verts": cleanup.get("vertex_count") or cleanup.get("vertices") if cleanup else None,
            "stitch_at": stitch.get("completed_at"),
        }
        return f"mesh:{_sha1_prefix(payload)}"

    if gate == "cad_approval":
        cad = session_data.get("cad_rebuild") if isinstance(session_data.get("cad_rebuild"), dict) else {}
        payload = {
            "job_id": cad.get("job_id"),
            "revision_count": cad.get("revision_count"),
            "completed_at": cad.get("completed_at"),
            "promoted": cad.get("promoted"),
            "output_scale": cad.get("output_scale"),
        }
        return f"cad:{_sha1_prefix(payload)}"

    if gate == "print_approval":
        cad_sig = compute_artifact_signature(session_data, "cad_approval")
        mesh_sig = compute_artifact_signature(session_data, "mesh_approval")
        return f"print:{cad_sig}:{mesh_sig}"

    raise ValueError(f"Unknown checkpoint gate '{gate}'")


def has_stage_output(session_data: Dict[str, Any], gate: str) -> bool:
    """Return True when the session has an upstream artifact ready for review at ``gate``."""
    if gate == "scan_approval":
        frames = session_data.get("frames")
        return bool(isinstance(frames, list) and len(frames) > 0)

    if gate == "mesh_approval":
        recon = session_data.get("reconstruction") if isinstance(session_data.get("reconstruction"), dict) else {}
        return bool(
            session_data.get("metrology")
            or recon.get("status") == "completed"
            or session_data.get("dual_pass_stitch")
            or session_data.get("cad_cleanup")
        )

    if gate == "cad_approval":
        cad = session_data.get("cad_rebuild") if isinstance(session_data.get("cad_rebuild"), dict) else {}
        return bool(cad and cad.get("promoted") is True)

    if gate == "print_approval":
        return has_stage_output(session_data, "cad_approval") or has_stage_output(session_data, "mesh_approval")

    raise ValueError(f"Unknown checkpoint gate '{gate}'")


def _action_dedupe_key(action: Dict[str, Any]) -> Tuple[str, str, str, str]:
    payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
    return (
        str(action.get("kind") or ""),
        str(action.get("extension_id") or payload.get("extension_id") or ""),
        str(action.get("pipeline_id") or payload.get("pipeline_id") or ""),
        str(action.get("job_id") or payload.get("job_id") or ""),
    )


def _sanitize_pending_actions_public(actions: Any) -> List[Dict[str, str]]:
    if not isinstance(actions, list):
        return []
    out: List[Dict[str, str]] = []
    for item in actions:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip()
        label = str(item.get("label") or kind or "Continue workflow").strip()
        if kind or label:
            out.append({"kind": kind, "label": label})
    return out


def evaluate_checkpoint_states(session_data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Evaluate normalized runtime status for every workflow checkpoint gate."""
    cfg = _session_checkpoints_config(session_data)
    stored_map = (
        session_data.get("workflow_checkpoints")
        if isinstance(session_data.get("workflow_checkpoints"), dict)
        else {}
    )
    out: Dict[str, Dict[str, Any]] = {}
    for spec in CHECKPOINT_SPECS:
        cid = str(spec["id"])
        enabled = bool(cfg.get(cid, False))
        current_sig = compute_artifact_signature(session_data, cid)
        has_out = has_stage_output(session_data, cid)
        stored = stored_map.get(cid) if isinstance(stored_map.get(cid), dict) else {}
        stored_status = str(stored.get("status") or "pending").strip().lower()
        approved_sig = str(stored.get("approved_sig") or "")
        is_approved_current = stored_status == "approved" and approved_sig == current_sig
        is_stale = enabled and stored_status == "approved" and approved_sig != current_sig
        pending_public = _sanitize_pending_actions_public(stored.get("pending_actions"))

        if not enabled:
            status = "disabled"
            green = True
        elif is_approved_current:
            status = "approved"
            green = True
        elif stored_status == "waiting_approval":
            status = "waiting_approval"
            green = False
        else:
            status = "pending"
            green = False

        out[cid] = {
            "id": cid,
            "label": spec["label"],
            "short_label": spec["short_label"],
            "step_label": spec["step_label"],
            "tooltip": spec["tooltip"],
            "inspect_stage": spec["inspect_stage"],
            "inspect_layer": spec["inspect_layer"],
            "enabled": enabled,
            "status": status,
            "green": green,
            "stale": is_stale,
            "artifact_sig": current_sig,
            "has_output": has_out,
            "requested_at": stored.get("requested_at") if enabled else None,
            "approved_at": stored.get("approved_at") if (enabled and is_approved_current) else None,
            "reason": str(stored.get("reason") or "") if (enabled and status == "waiting_approval") else "",
            "required_gates": [],
            "pending_action_count": len(pending_public) if enabled else 0,
            "pending_actions": pending_public if enabled else [],
        }
    for cid in CHECKPOINT_IDS:
        entry_out = out[cid]
        if not (entry_out["enabled"] and entry_out["status"] == "waiting_approval"):
            continue
        stored = stored_map.get(cid) if isinstance(stored_map.get(cid), dict) else {}
        raw_req = stored.get("required_gates") if isinstance(stored.get("required_gates"), list) else []
        req_filtered: List[str] = [cid]
        for gid in raw_req:
            if not isinstance(gid, str) or gid not in CHECKPOINT_SPEC_BY_ID or gid in req_filtered:
                continue
            if out[gid]["enabled"] and not out[gid]["green"]:
                req_filtered.append(gid)
        entry_out["required_gates"] = req_filtered
    return out


def is_checkpoint_blocking(session_data: Dict[str, Any], gate: str) -> bool:
    """Return True when ``gate`` is checked and not yet approved for the current artifact."""
    if gate not in CHECKPOINT_SPEC_BY_ID:
        raise ValueError(f"Unknown checkpoint gate '{gate}'")
    return not evaluate_checkpoint_states(session_data)[gate]["green"]


def get_unapproved_gates(
    session_data: Dict[str, Any],
    gates: Sequence[str],
) -> List[str]:
    """Return the ordered, deduplicated subset of ``gates`` that are currently blocking."""
    states = evaluate_checkpoint_states(session_data)
    unapproved: List[str] = []
    seen: set[str] = set()
    for gate in gates:
        if not isinstance(gate, str) or gate not in CHECKPOINT_SPEC_BY_ID:
            raise ValueError(f"Unknown checkpoint gate '{gate}'")
        if gate in seen:
            continue
        seen.add(gate)
        if not states[gate]["green"]:
            unapproved.append(gate)
    return unapproved


def dedupe_pending_actions(actions: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deduplicate pending checkpoint actions by action key, keeping the latest payload."""
    deduped: List[Dict[str, Any]] = []
    key_to_idx: Dict[Tuple[str, str, str, str], int] = {}
    for action in actions:
        if not isinstance(action, dict):
            continue
        key = _action_dedupe_key(action)
        if key in key_to_idx:
            deduped[key_to_idx[key]] = dict(action)
        else:
            key_to_idx[key] = len(deduped)
            deduped.append(dict(action))
    return deduped


def record_waiting_approval(
    session_data: Dict[str, Any],
    gate: str,
    *,
    reason: str,
    pending_action: Optional[Dict[str, Any]] = None,
    required_gates: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Mark ``gate`` as waiting for human approval and queue ``pending_action`` without duplicates."""
    if gate not in CHECKPOINT_SPEC_BY_ID:
        raise ValueError(f"Unknown checkpoint gate '{gate}'")
    spec = CHECKPOINT_SPEC_BY_ID[gate]
    store = session_data.setdefault("workflow_checkpoints", {})
    if not isinstance(store, dict):
        store = {}
        session_data["workflow_checkpoints"] = store
    entry = store.get(gate) if isinstance(store.get(gate), dict) else {}
    current_sig = compute_artifact_signature(session_data, gate)

    existing_actions: List[Dict[str, Any]] = []
    if entry.get("artifact_sig") == current_sig and isinstance(entry.get("pending_actions"), list):
        existing_actions = [a for a in entry["pending_actions"] if isinstance(a, dict)]

    req_gates: List[str] = [gate]
    if entry.get("artifact_sig") == current_sig and isinstance(entry.get("required_gates"), list):
        for gid in entry["required_gates"]:
            if isinstance(gid, str) and gid in CHECKPOINT_SPEC_BY_ID and gid not in req_gates:
                req_gates.append(gid)
    if required_gates:
        for gid in required_gates:
            if isinstance(gid, str) and gid in CHECKPOINT_SPEC_BY_ID and gid not in req_gates:
                req_gates.append(gid)

    if isinstance(pending_action, dict):
        new_key = _action_dedupe_key(pending_action)
        replaced = False
        for idx, existing in enumerate(existing_actions):
            if _action_dedupe_key(existing) == new_key:
                existing_actions[idx] = dict(pending_action)
                replaced = True
                break
        if not replaced:
            existing_actions.append(dict(pending_action))
        if len(existing_actions) > _MAX_PENDING_ACTIONS:
            existing_actions = existing_actions[-_MAX_PENDING_ACTIONS:]

    updated = {
        "status": "waiting_approval",
        "artifact_sig": current_sig,
        "requested_at": _now_iso(),
        "approved_at": None,
        "approved_sig": None,
        "approved_note": "",
        "reason": str(reason or spec["default_block_reason"]).strip()[:600],
        "required_gates": req_gates,
        "pending_actions": existing_actions,
    }
    store[gate] = updated
    return updated


def mark_checkpoint_approved(
    session_data: Dict[str, Any],
    gate: str,
    *,
    note: str = "",
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Approve ``gate`` for the current artifact signature and drain any queued actions."""
    if gate not in CHECKPOINT_SPEC_BY_ID:
        raise ValueError(f"Unknown checkpoint gate '{gate}'")
    store = session_data.setdefault("workflow_checkpoints", {})
    if not isinstance(store, dict):
        store = {}
        session_data["workflow_checkpoints"] = store
    entry = store.get(gate) if isinstance(store.get(gate), dict) else {}
    pending = (
        [dict(a) for a in entry.get("pending_actions", []) if isinstance(a, dict)]
        if isinstance(entry.get("pending_actions"), list)
        else []
    )
    current_sig = compute_artifact_signature(session_data, gate)
    clean_note = str(note or "").strip()[:_MAX_NOTE_LEN]
    updated = {
        "status": "approved",
        "artifact_sig": current_sig,
        "requested_at": entry.get("requested_at"),
        "approved_at": _now_iso(),
        "approved_sig": current_sig,
        "approved_note": clean_note,
        "reason": "",
        "required_gates": [],
        "pending_actions": [],
    }
    store[gate] = updated
    return updated, pending


def reset_checkpoint(session_data: Dict[str, Any], gate: str) -> Dict[str, Any]:
    """Reset ``gate`` back to pending and clear any queued actions."""
    if gate not in CHECKPOINT_SPEC_BY_ID:
        raise ValueError(f"Unknown checkpoint gate '{gate}'")
    store = session_data.setdefault("workflow_checkpoints", {})
    if not isinstance(store, dict):
        store = {}
        session_data["workflow_checkpoints"] = store
    current_sig = compute_artifact_signature(session_data, gate)
    updated = {
        "status": "pending",
        "artifact_sig": current_sig,
        "requested_at": None,
        "approved_at": None,
        "approved_sig": None,
        "approved_note": "",
        "reason": "",
        "required_gates": [],
        "pending_actions": [],
    }
    store[gate] = updated
    return updated


def clear_disabled_checkpoint_waits(session_data: Dict[str, Any]) -> List[str]:
    """Clear runtime wait state for any checkpoint that has been unchecked."""
    cfg = _session_checkpoints_config(session_data)
    store = session_data.get("workflow_checkpoints")
    if not isinstance(store, dict):
        return []
    cleared: List[str] = []
    for cid in CHECKPOINT_IDS:
        if cfg.get(cid, False):
            continue
        entry = store.get(cid)
        if isinstance(entry, dict) and entry.get("status") == "waiting_approval":
            reset_checkpoint(session_data, cid)
            cleared.append(cid)
    return cleared


def build_checkpoint_blocked_payload(
    session_data: Dict[str, Any],
    gate: str,
    *,
    reason: Optional[str] = None,
    unapproved_gates: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Build the structured HTTP 409 response payload for a blocked checkpoint gate."""
    if gate not in CHECKPOINT_SPEC_BY_ID:
        raise ValueError(f"Unknown checkpoint gate '{gate}'")
    spec = CHECKPOINT_SPEC_BY_ID[gate]
    effective_unapproved: List[str] = []
    if unapproved_gates is not None:
        seen: set[str] = set()
        for g in unapproved_gates:
            if not isinstance(g, str) or g not in CHECKPOINT_SPEC_BY_ID:
                raise ValueError(f"Unknown checkpoint gate '{g}'")
            if g not in seen:
                seen.add(g)
                effective_unapproved.append(g)
        if gate not in seen:
            effective_unapproved.insert(0, gate)
    else:
        effective_unapproved = [gate]

    payload: Dict[str, Any] = {
        "detail": str(reason or spec["default_block_reason"]),
        "checkpoint_required": True,
        "checkpoint": gate,
        "checkpoint_label": spec["short_label"],
        "checkpoint_step": spec["step_label"],
        "unapproved_gates": effective_unapproved,
        "workflow_checkpoints": evaluate_checkpoint_states(session_data),
    }
    return payload


__all__ = [
    "CHECKPOINT_IDS",
    "CHECKPOINT_SPECS",
    "CHECKPOINT_SPEC_BY_ID",
    "CheckpointRequiredError",
    "DEFAULT_CHECKPOINTS",
    "build_checkpoint_blocked_payload",
    "clear_disabled_checkpoint_waits",
    "compute_artifact_signature",
    "dedupe_pending_actions",
    "evaluate_checkpoint_states",
    "get_unapproved_gates",
    "has_stage_output",
    "is_checkpoint_blocking",
    "mark_checkpoint_approved",
    "normalize_checkpoints_config",
    "record_waiting_approval",
    "reset_checkpoint",
]
