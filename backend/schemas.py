# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typed Pydantic v2 wire contracts for OrbitScan Studio core API payloads.

All models configure ``extra="allow"`` so additive or dynamic fields remain
backwards-compatible for existing clients while locking the core contract keys
used across the CAD Agent, Handoff, and Scan Session endpoints.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


class JobResponse(BaseModel):
    """Frozen core contract for a CAD Agent job payload."""

    model_config = ConfigDict(extra="allow")

    id: str
    scan_id: str
    status: str
    stage: Optional[str] = None
    ui_state: Optional[Union[str, Dict[str, Any]]] = None
    revision_count: int = 0
    handoff_reason: Optional[str] = None
    handoff_detail: Optional[str] = None
    failure_guidance: Optional[Dict[str, Any]] = None
    artifacts: List[Union[Dict[str, Any], str]] = Field(default_factory=list)
    deviation: Optional[Dict[str, Any]] = None
    process_alive: Optional[bool] = None
    elapsed_seconds: Optional[float] = None
    last_activity_age_seconds: Optional[float] = None
    state_save_error: Optional[str] = None


class HandoffResponse(BaseModel):
    """Frozen core contract for a CAD Agent external/CLI handoff payload."""

    model_config = ConfigDict(extra="allow")

    reason: Optional[str] = None
    detail: Optional[str] = None
    cli_command: Optional[str] = None
    code_exec_enabled: bool = False
    env_disabled: bool = False
    workspace_path: Optional[str] = None


class SessionResponse(BaseModel):
    """Frozen core contract for a scan session payload."""

    model_config = ConfigDict(extra="allow")

    id: str
    name: Optional[str] = None
    status: Optional[str] = None
    photo_count: int = 0
    cad_rebuild: Optional[Dict[str, Any]] = None
    dual_pass_stitch: Optional[Dict[str, Any]] = None
    metrology: Optional[Dict[str, Any]] = None


__all__ = [
    "HandoffResponse",
    "JobResponse",
    "SessionResponse",
]
