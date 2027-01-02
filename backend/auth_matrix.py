# SPDX-License-Identifier: AGPL-3.0-or-later
"""Declarative HTTP API route authorization matrix and refresh cooldown guard.

Every FastAPI `/api/*` HTTP route registered on OrbitScan Studio is assigned an explicit
policy tier in `ROUTE_AUTH_MATRIX`:
- `"public"`                 — Accessible without API token (health, public config, login/logout, pair-exchange).
- `"loopback_or_master"`     — Accessible to direct local loopback (no proxy headers, no non-master login) or Mac master token.
- `"master"`                 — Strictly Mac master API token only (denied 403 to paired-device principals).
- `"paired_device_cad_exec"` — Allowed for Mac master token; denied 403 to paired-device principals unless
                               `allow_cad_exec: true` is explicitly granted on that device record.
- `"paired_device"`          — Allowed for both Mac master and paired-device principals.

Unknown `/api/*` routes fail closed to `"master"`, and `audit_app_route_coverage(app)` lets tests
guarantee 100% explicit route coverage across both root routes and included APIRouters.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

TIER_PUBLIC = "public"
TIER_LOOPBACK_OR_MASTER = "loopback_or_master"
TIER_MASTER = "master"
TIER_PAIRED_DEVICE = "paired_device"
TIER_PAIRED_DEVICE_CAD_EXEC = "paired_device_cad_exec"

AUTH_POLICY_TIERS = frozenset(
    {
        TIER_PUBLIC,
        TIER_LOOPBACK_OR_MASTER,
        TIER_MASTER,
        TIER_PAIRED_DEVICE,
        TIER_PAIRED_DEVICE_CAD_EXEC,
    }
)

PAIRED_DEVICE_CAD_EXEC_DENIED_DETAIL = (
    "CAD execution from this paired device is off by default. Enable it in Studio → Paired Devices."
)
MASTER_ONLY_DENIED_DETAIL = (
    "Master Studio API token required for host administration and execution controls."
)


@dataclass(frozen=True)
class RoutePolicy:
    method: str
    path_template: str
    tier: str


def _compile_template_regex(path_template: str) -> re.Pattern[str]:
    """Compile a FastAPI path template (supporting `{param}` and `{param:path}`) into a full-match regex."""
    norm = path_template.rstrip("/") or "/"
    parts: List[str] = ["^"]
    idx = 0
    for m in re.finditer(r"\{([^{}]+)\}", norm):
        parts.append(re.escape(norm[idx : m.start()]))
        inner = m.group(1)
        if inner.endswith(":path"):
            parts.append(".+")
        else:
            parts.append("[^/]+")
        idx = m.end()
    parts.append(re.escape(norm[idx:]))
    parts.append("$")
    return re.compile("".join(parts))


def _template_specificity(path_template: str) -> Tuple[int, int, int]:
    """Higher tuple sorts earlier: exact literals before single-segment params before `:path` catch-alls."""
    has_path_wildcard = 1 if ":path}" in path_template else 0
    param_count = len(re.findall(r"\{[^{}]+\}", path_template))
    literal_len = len(re.sub(r"\{[^{}]+\}", "", path_template))
    return (has_path_wildcard, param_count, -literal_len)


# Single declarative authorization matrix covering every `/api/*` route registered on `backend.server.app`.
ROUTE_AUTH_MATRIX: Tuple[RoutePolicy, ...] = (
    # --- Public (accessible before login / token exchange) ---
    RoutePolicy("GET", "/api/health", TIER_PUBLIC),
    RoutePolicy("GET", "/api/config/public", TIER_PUBLIC),
    RoutePolicy("POST", "/api/auth/session", TIER_PUBLIC),
    RoutePolicy("POST", "/api/auth/logout", TIER_PUBLIC),
    RoutePolicy("POST", "/api/auth/pair-exchange", TIER_PUBLIC),

    # --- Loopback-or-Master (host ops / drain status) ---
    RoutePolicy("GET", "/api/ops/drain-status", TIER_LOOPBACK_OR_MASTER),

    # --- Master-Only (device admin, host config, secrets, notifications, store, slicer launch) ---
    RoutePolicy("POST", "/api/auth/pair-code", TIER_MASTER),
    RoutePolicy("GET", "/api/auth/devices", TIER_MASTER),
    RoutePolicy("DELETE", "/api/auth/devices/{device_id}", TIER_MASTER),
    RoutePolicy("PATCH", "/api/pairing/devices/{device_id}/capabilities", TIER_MASTER),
    RoutePolicy("GET", "/api/cad-agent/config", TIER_MASTER),
    RoutePolicy("POST", "/api/cad-agent/config", TIER_MASTER),
    RoutePolicy("POST", "/api/cad-agent/models", TIER_MASTER),
    RoutePolicy("POST", "/api/cad-agent/execution-consent", TIER_MASTER),
    RoutePolicy("POST", "/api/cad-agent/ai-rig-control-consent", TIER_MASTER),
    RoutePolicy("POST", "/api/rig/pairing", TIER_MASTER),
    RoutePolicy("POST", "/api/cad-agent/test-connection", TIER_MASTER),
    RoutePolicy("GET", "/api/cad-agent/mcp-config", TIER_MASTER),
    RoutePolicy("GET", "/api/notifications/config", TIER_MASTER),
    RoutePolicy("POST", "/api/notifications/config", TIER_MASTER),
    RoutePolicy("POST", "/api/notifications/test", TIER_MASTER),
    RoutePolicy("POST", "/api/notifications/clear", TIER_MASTER),
    RoutePolicy("GET", "/api/extensions/store", TIER_MASTER),
    RoutePolicy("POST", "/api/extensions/store/install", TIER_MASTER),
    RoutePolicy("POST", "/api/extensions/store/sync", TIER_MASTER),
    RoutePolicy("POST", "/api/extensions/store/settings", TIER_MASTER),
    RoutePolicy("DELETE", "/api/extensions/store/{ext_id}", TIER_MASTER),
    RoutePolicy("POST", "/api/extensions/internal/agent-advise", TIER_LOOPBACK_OR_MASTER),
    RoutePolicy("POST", "/api/extensions/internal/printer-dispatch", TIER_LOOPBACK_OR_MASTER),
    RoutePolicy("POST", "/api/calibration-mat/open-in-slicer", TIER_MASTER),
    RoutePolicy("POST", "/api/printers/kits/{variant_id}/open-in-slicer", TIER_MASTER),
    RoutePolicy("POST", "/api/printers/connections", TIER_MASTER),
    RoutePolicy("DELETE", "/api/printers/connections/{conn_id}", TIER_MASTER),
    RoutePolicy("POST", "/api/printers/connections/{conn_id}/test", TIER_MASTER),
    RoutePolicy("POST", "/api/printers/connections/{conn_id}/sync-filaments", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/printer/arm", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/printer/dispatch", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/open-in-slicer", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/active-vision/arm", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/active-vision/budget", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/active-vision/capture", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/active-vision/execute-nbv", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/active-vision/request-flip", TIER_MASTER),
    RoutePolicy("POST", "/api/sessions/{session_id}/active-vision/flip-ack", TIER_MASTER),

    # --- Paired-Device CAD Execution (default-OFF for paired phones; requires allow_cad_exec=true) ---
    RoutePolicy("POST", "/api/cad-agent/run", TIER_PAIRED_DEVICE_CAD_EXEC),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/resume", TIER_PAIRED_DEVICE_CAD_EXEC),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/reply", TIER_PAIRED_DEVICE_CAD_EXEC),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/request-changes", TIER_PAIRED_DEVICE_CAD_EXEC),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/promote", TIER_PAIRED_DEVICE_CAD_EXEC),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/override-qa", TIER_PAIRED_DEVICE_CAD_EXEC),

    # --- Paired-Device (capture, projects, reconstruction, read/cancel CAD, printers, rig, pipelines, mesh-edit) ---
    RoutePolicy("GET", "/api/bench-qr", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/calibration-mat", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/calibration-mat/3mf", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/calibration-mat/{preset}/{paper}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/network/diagnostics", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/printers", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/printers/check-fit", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/printers/default", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/printers/kits", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/printers/kits/{variant_id}/download", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/printers/kits/{variant_id}/plate/{plate_num}.3mf", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/printers/slicers", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/printers/connections", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/printers/filaments", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/printer/dispatch-status", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/projects/current", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/projects/new", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/projects/{session_id}/open", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/qr", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/recon/presets", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/auto-connect", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/button-trigger", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/calibrate", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/rig/calibrate/status", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/calibrate/stop", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/calibrate/upload", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/rig/vibration/status", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/vibration/calibrate", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/vibration/apply", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/vibration/stop", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/config", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/connect", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/disconnect", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/rig/discover", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/discover", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/display", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/rig/events", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/jog", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/leds", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/rename", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/rig/screens", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/screens", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/rig/simulate-button", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/rig/status", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions", TIER_PAIRED_DEVICE),
    RoutePolicy("DELETE", "/api/sessions/{session_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/active-vision/status", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/active-vision/plan-nbv", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/prescan-setup/status", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/prescan-setup/probe", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/prescan-setup/analyze", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/prescan-setup/request-calibration", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/prescan-setup/calibration-ack", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/prescan-setup/apply", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/prescan-setup/cancel", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/prescan-setup/reply", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/artifacts/{filename}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/files/{rel_path:path}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/export-zip", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/live-mesh", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/viewport-mesh/{filename}", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/auto-scan/cleanup", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/auto-scan/discard", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/auto-scan/finish", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/auto-scan/next-ring", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/auto-scan/resume", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/auto-scan/start", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/auto-scan/stop", TIER_PAIRED_DEVICE),
    RoutePolicy("DELETE", "/api/sessions/{session_id}/cad-cleanup", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/cad-cleanup", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/cad-deviation-mesh", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/cad-deviation-mesh/geometry", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/cad-deviation-mesh/values", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/cad-view-alignment", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/calibrate-lens", TIER_PAIRED_DEVICE),
    RoutePolicy("DELETE", "/api/sessions/{session_id}/cleanup-targets", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/checkpoints", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/checkpoints/{gate}/approve", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/checkpoints/{gate}/reset", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/chat-events", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/chat/send", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/chat/gates/{gate_id}/act", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/dispatch-autopilot", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/flip-pass/cancel", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/flip-pass/start", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/flip-pass/stitch", TIER_PAIRED_DEVICE),
    RoutePolicy("DELETE", "/api/sessions/{session_id}/frames", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/frames/clean-blurry", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/frames/{filename}", TIER_PAIRED_DEVICE),
    RoutePolicy("DELETE", "/api/sessions/{session_id}/frames/{frame_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/handoff", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/import-batch", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/import-mesh", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/import-reference-photos", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/joint-reconstruct", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/photometric-stereo", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/reconstruct", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/reconstruct/cancel", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/rescale", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/rescale-caliper", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/rescale-caliper/undo", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/rig/aim-to-view", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/settings", TIER_PAIRED_DEVICE),
    RoutePolicy("DELETE", "/api/sessions/{session_id}/stitch-flip", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/stitch-flip", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/thumbs/{filename}", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/upload", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/upload-focus-bracket", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/system", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/workflow/preferences", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/workflow/preferences", TIER_PAIRED_DEVICE),

    # --- CAD Agent read/cancel/analyze (paired_device) ---
    RoutePolicy("GET", "/api/cad-agent/status", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/cad-agent/models", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/cad-agent/local-models", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/cad-agent/analyze/{scan_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/cad-agent/jobs", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/cad-agent/jobs/{job_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/cancel", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/cad-agent/jobs/{job_id}/artifacts/{filename}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/cad-agent/jobs/{job_id}/viewport-mesh/{filename}", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/scale", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/cad-agent/jobs/{job_id}/scale/undo", TIER_PAIRED_DEVICE),

    # --- Extensions (non-store) ---
    RoutePolicy("GET", "/api/extensions", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/extensions/{ext_id}/run", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/extensions/{ext_id}/jobs", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/extensions/{ext_id}/jobs/{job_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/extensions/{ext_id}/jobs/{job_id}/reply", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/extensions/{ext_id}/jobs/{job_id}/artifacts/{name:path}", TIER_PAIRED_DEVICE),

    # --- Pipelines ---
    RoutePolicy("GET", "/api/pipelines", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/pipelines", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/pipelines/runs", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/pipelines/runs/{run_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/pipelines/runs/{run_id}/steps/{step_id}/artifacts/{name:path}", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/pipelines/runs/{run_id}/resume", TIER_PAIRED_DEVICE),
    RoutePolicy("DELETE", "/api/pipelines/{pipeline_id}", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/pipelines/{pipeline_id}/run", TIER_PAIRED_DEVICE),

    # --- Guides Hub ---
    RoutePolicy("GET", "/api/guides", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/guides/{guide_id}", TIER_PAIRED_DEVICE),

    # --- Mesh Edit ---
    RoutePolicy("GET", "/api/sessions/{session_id}/mesh-edit", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/mesh-edit/preview", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/mesh-edit/accept", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/mesh-edit/discard", TIER_PAIRED_DEVICE),
    RoutePolicy("POST", "/api/sessions/{session_id}/mesh-edit/undo", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/mesh-edit/preview/{edit_id}.stl", TIER_PAIRED_DEVICE),
    RoutePolicy("GET", "/api/sessions/{session_id}/mesh-edit/previous.stl", TIER_PAIRED_DEVICE),
)


_COMPILED_MATRIX: Tuple[Tuple[RoutePolicy, re.Pattern[str]], ...] = tuple(
    (policy, _compile_template_regex(policy.path_template))
    for policy in sorted(ROUTE_AUTH_MATRIX, key=lambda p: _template_specificity(p.path_template))
)
_EXACT_POLICY_MAP: Dict[Tuple[str, str], RoutePolicy] = {
    (p.method.upper(), p.path_template.rstrip("/") or "/"): p for p in ROUTE_AUTH_MATRIX
}


def resolve_route_policy(path: str, method: str) -> Optional[RoutePolicy]:
    """Match an incoming HTTP `(path, method)` against `ROUTE_AUTH_MATRIX`."""
    norm_path = (path or "/").rstrip("/") or "/"
    norm_method = str(method or "GET").upper()
    if norm_method == "HEAD":
        norm_method = "GET"
    for policy, pattern in _COMPILED_MATRIX:
        if policy.method == norm_method and pattern.fullmatch(norm_path):
            return policy
    return None


def policy_tier_for_request(path: str, method: str) -> str:
    """Return the explicit policy tier for `(path, method)`, failing closed to `TIER_MASTER` if unlisted."""
    policy = resolve_route_policy(path, method)
    if policy is None:
        return TIER_MASTER
    return policy.tier


def iter_app_api_routes(app: Any) -> List[Tuple[str, str]]:
    """Recursively enumerate every registered `(METHOD, path_template)` under `/api/*` on a FastAPI app.

    Handles both direct `APIRoute` entries and FastAPI's `_IncludedRouter` / mounted sub-router containers.
    """
    found: List[Tuple[str, str]] = []
    seen: set[Tuple[str, str]] = set()

    def _walk(routes: Iterable[Any], prefix: str = "") -> None:
        for route in routes:
            orig_router = getattr(route, "original_router", None)
            if orig_router is not None:
                ctx = getattr(route, "include_context", None)
                sub_prefix = prefix + (getattr(ctx, "prefix", "") or "")
                _walk(getattr(orig_router, "routes", ()), sub_prefix)
                continue
            sub_routes = getattr(route, "routes", None)
            if sub_routes is not None and not hasattr(route, "methods"):
                sub_prefix = prefix + (getattr(route, "path", "") or "")
                _walk(sub_routes, sub_prefix)
                continue
            methods = getattr(route, "methods", None)
            path = getattr(route, "path", None)
            if not methods or not path:
                continue
            full_path = (prefix + path).rstrip("/") or "/"
            if not full_path.startswith("/api/"):
                continue
            for method in sorted(methods):
                m_up = str(method).upper()
                if m_up in ("HEAD", "OPTIONS"):
                    continue
                key = (m_up, full_path)
                if key not in seen:
                    seen.add(key)
                    found.append(key)

    _walk(getattr(app, "routes", ()))
    found.sort(key=lambda pair: (pair[1], pair[0]))
    return found


def audit_app_route_coverage(app: Any) -> Tuple[int, List[Tuple[str, str]], List[Tuple[str, str]]]:
    """Return `(registered_count, missing_from_matrix, orphan_matrix_entries)` for `app`."""
    registered = iter_app_api_routes(app)
    reg_set = set(registered)
    matrix_set = set(_EXACT_POLICY_MAP.keys())
    missing = sorted(reg_set - matrix_set, key=lambda pair: (pair[1], pair[0]))
    orphans = sorted(matrix_set - reg_set, key=lambda pair: (pair[1], pair[0]))
    return len(registered), missing, orphans


class RefreshCooldownGuard:
    """Thread-safe bounded per-key cooldown guard (e.g. for `GET /api/cad-agent/models?refresh=1`)."""

    def __init__(self, cooldown_s: float = 8.0, max_keys: int = 256) -> None:
        self.cooldown_s = float(cooldown_s)
        self.max_keys = max(16, int(max_keys))
        self._lock = threading.Lock()
        self._last_seen: Dict[str, float] = {}

    def check_and_record(self, key: str, *, now: Optional[float] = None) -> Tuple[bool, float]:
        """Return `(allowed, retry_after_seconds)`. Records timestamp when allowed."""
        now_ts = time.monotonic() if now is None else float(now)
        with self._lock:
            prev = self._last_seen.get(key)
            if prev is not None:
                elapsed = now_ts - prev
                if elapsed < self.cooldown_s:
                    return False, max(0.1, round(self.cooldown_s - elapsed, 2))
            if len(self._last_seen) >= self.max_keys and key not in self._last_seen:
                # Prune expired keys first, then evict oldest
                expired = [k for k, ts in self._last_seen.items() if (now_ts - ts) >= self.cooldown_s]
                for k in expired:
                    self._last_seen.pop(k, None)
                while len(self._last_seen) >= self.max_keys:
                    oldest = min(self._last_seen, key=lambda k: self._last_seen[k])
                    self._last_seen.pop(oldest, None)
            self._last_seen[key] = now_ts
            return True, 0.0

    def clear(self) -> None:
        with self._lock:
            self._last_seen.clear()


def is_truthy_refresh_param(raw: Optional[str]) -> bool:
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def summarize_matrix_counts(policies: Sequence[RoutePolicy] = ROUTE_AUTH_MATRIX) -> Dict[str, int]:
    counts: Dict[str, int] = {tier: 0 for tier in sorted(AUTH_POLICY_TIERS)}
    for p in policies:
        counts[p.tier] = counts.get(p.tier, 0) + 1
    return counts
