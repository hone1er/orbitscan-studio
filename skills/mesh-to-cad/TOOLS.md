# OrbitScan Mesh Analysis Tools — MCP & CLI Reference

All deterministic mesh reverse-engineering tools live in `backend/mcp_mesh_tools.py` and are exposed via the executable **`bin/orbitscan-mcp`**.

- **MCP Mode (stdio JSON-RPC 2.0):** Run `bin/orbitscan-mcp` with no arguments (supports `initialize`, `tools/list`, `tools/call`).
- **Direct CLI Mode:** Run `bin/orbitscan-mcp --cli <tool_name> --args '<json>'`.
- **Exported Tool Schemas:** Automatically exported as OpenAI / Anthropic / Gemini JSON-schema tool definitions by `backend/mcp_mesh_tools.py` for OrbitScan's built-in AI loop.
- **Ready-to-Drop `mcp.json`:** Fetch `GET /api/cad-agent/mcp-config` from a running OrbitScan Studio server or copy the snippet in [`CAD_ADAPTERS.md`](CAD_ADAPTERS.md).

---

## Tool Catalog

### 1. `inspect_scan_mesh`
Returns watertightness, axis-aligned extents (`X/Y/Z mm`), volume, centroid, principal axes, triangle/vertex counts, and a scale sanity check.

**Parameters:**
```json
{
  "mesh_path": "scans/<session_id>/print_ready_cad_mm.stl"
}
```

**CLI Example:**
```bash
./bin/orbitscan-mcp --cli inspect_scan_mesh \
  --args '{"mesh_path": "scans/demo/print_ready_cad_mm.stl"}'
```

---

### 2. `slice_cross_sections`
Computes planar cross-sections along `x`, `y`, or `z` returning 2D contour bounds, perimeter/area, and circular bore/boss candidates (center + diameter in mm).

**Parameters:**
```json
{
  "mesh_path": "scans/<session_id>/print_ready_cad_mm.stl",
  "axis": "z",
  "positions_mm": null,
  "num_slices": 5
}
```

- `axis`: `"x"`, `"y"`, or `"z"` (default `"z"`).
- `positions_mm`: optional explicit list of slice coordinates in mm; when `null`, distributes `num_slices` evenly across the mesh span.

**CLI Example:**
```bash
./bin/orbitscan-mcp --cli slice_cross_sections \
  --args '{"mesh_path": "scans/demo/print_ready_cad_mm.stl", "axis": "z", "num_slices": 7}'
```

---

### 3. `detect_primitive_features`
Extracts dominant planar faces & unit normals, estimated wall thickness (via ray / nearest-surface sampling), circular hole/boss candidates, and X/Y symmetry scores.

**Parameters:**
```json
{
  "mesh_path": "scans/<session_id>/print_ready_cad_mm.stl"
}
```

**CLI Example:**
```bash
./bin/orbitscan-mcp --cli detect_primitive_features \
  --args '{"mesh_path": "scans/demo/print_ready_cad_mm.stl"}'
```

---

### 4. `compare_cad_to_scan`
Aligns the rebuilt CAD mesh against the scan mesh (optional ICP) and computes quantitative surface-to-surface deviation metrics (`mean`, `median`, `p95`, `p99`, `max` in mm; `% within 0.25 / 0.50 / 1.00 mm`) plus a `pass` / `warn` / `fail` grade.

**Parameters:**
```json
{
  "scan_path": "scans/<session_id>/print_ready_cad_mm.stl",
  "cad_path": "scans/<session_id>/cad_rebuild.stl",
  "align_icp": true,
  "sample_count": 15000
}
```

**CLI Example:**
```bash
./bin/orbitscan-mcp --cli compare_cad_to_scan \
  --args '{"scan_path": "scans/demo/print_ready_cad_mm.stl", "cad_path": "scans/demo/cad_rebuild.stl", "align_icp": true}'
```

---

### 5. `qa_printability`
Checks watertightness, non-manifold edges, minimum wall thickness, overhang area fraction (`> 45°`), recommended print orientation, and exact print-bed fit (0°/90° flat + 45° diagonal) against OrbitScan's 14 curated printer profiles (`backend/printer_profiles.py`).

**Parameters:**
```json
{
  "mesh_path": "scans/<session_id>/cad_rebuild.stl",
  "printer_id": "bambu_h2d_h2c",
  "min_wall_mm": 1.6
}
```

- `printer_id`: optional; defaults to the user's persisted default printer in OrbitScan Studio.

**CLI Example:**
```bash
./bin/orbitscan-mcp --cli qa_printability \
  --args '{"mesh_path": "scans/demo/cad_rebuild.stl", "printer_id": "creality_ender3_v3", "min_wall_mm": 1.6}'
```

---

### 6. `render_comparison_views`
Renders a clean 4-view orthographic + isometric comparison PNG (`Top`, `Front`, `Side`, `Isometric`) of the scan alone or overlaid/side-by-side with the rebuilt CAD mesh so multimodal AI agents can visually self-critique their geometry.

**Parameters:**
```json
{
  "scan_path": "scans/<session_id>/print_ready_cad_mm.stl",
  "cad_path": "scans/<session_id>/cad_rebuild.stl",
  "out_png": "scans/<session_id>/comparison_views.png"
}
```

**CLI Example:**
```bash
./bin/orbitscan-mcp --cli render_comparison_views \
  --args '{"scan_path": "scans/demo/print_ready_cad_mm.stl", "cad_path": "scans/demo/cad_rebuild.stl", "out_png": "scans/demo/comparison_views.png"}'
```

---

## CAD Job Tools (External Agents)

These five tools let an agent connected over MCP pick up the jobs that Studio creates when the AI provider is **External MCP Agent**:

| Tool | What it does | Parameters |
| --- | --- | --- |
| `heartbeat_mcp_agent` | Shows the agent as connected in Studio | `agent_name`, `client_version` |
| `list_pending_cad_jobs` | Lists jobs waiting for an agent | none |
| `claim_cad_job` | Claims a job and marks it as running | `job_id`, `agent_name` |
| `report_cad_progress` | Sends a progress message to Studio | `job_id`, `message`, `stage`, `progress` (0 to 0.95), `agent_name` |
| `submit_cad_result` | Returns the rebuilt CAD. Studio compares it with the scan and checks printability. | `job_id`, `stl_path`, `summary`, `step_path`, `threemf_path`, `agent_name` |

---

## Active Vision Tools (Rig Close-Ups, NBV Infill & Wireframe Overlay)

These five tools let an AI agent inspect Active Vision status, plan and execute Next-Best-View (NBV) infill captures, take targeted close-up inspection photos, and project candidate CAD wireframes onto captured close-ups.

### Safety Gates & Loopback Enforcement
- **Dual-Opt-In Rig Control:** Active rig motion (`capture_active_closeup` and `execute_nbv_infill`, plus exposing Active Vision tools in the direct CAD agent bundle) requires **`ORBITSCAN_ALLOW_AI_RIG_CONTROL=1`** on the host AND an explicitly **armed** scan session with a remaining shot budget. When disarmed or disabled, Studio fails closed with HTTP `403`, `409`, or `429`.
- **Loopback-Only Studio URL (Zero SSRF):** Networked Active Vision tools read `ORBITSCAN_STUDIO_URL` (default `https://127.0.0.1:8443`) from the environment and strictly reject any host outside `{"127.0.0.1", "localhost", "::1"}`, any userinfo (`user@host`), any sub-path/query/fragment, or any non-`http`/`https` scheme. Redirects and proxy env vars are disabled; URLs and tokens are never accepted as MCP tool arguments.
- **Silent Token Forwarding:** `ORBITSCAN_API_TOKEN` is read silently from the environment and sent via `X-OrbitScan-Token` without ever being logged or echoed in error payloads.
- **Strict Session & Path Guards:** `session_id` must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$` (no slashes or `..`). `overlay_cad_on_closeup` refuses symlinked paths before resolution, caps optional calibration/transform JSON reads, and in direct CAD agent bundles pins all file paths strictly inside `work_dir` and caps tool output to `<= 16 KB` UTF-8.

### 1. `active_vision_status`
Queries Active Vision arming state, shot budget, calibration status, and rig readiness via `GET /api/sessions/{session_id}/active-vision/status`.

**Parameters:**
```json
{
  "session_id": "scan_demo_01"
}
```

**CLI Example:**
```bash
./bin/orbitscan-mcp --cli active_vision_status \
  --args '{"session_id": "scan_demo_01"}'
```

### 2. `plan_nbv_views`
Plans Next-Best-View (NBV) infill capture poses for under-observed regions via `POST /api/sessions/{session_id}/active-vision/plan-nbv`.

**Parameters:**
```json
{
  "session_id": "scan_demo_01",
  "max_views": 12,
  "min_views_threshold": 2,
  "prefer_closeup_zoom": 1.5,
  "enable_torch_below_deg": 45.0
}
```

### 3. `capture_active_closeup`
Captures a targeted close-up photo from the armed rig via `POST /api/sessions/{session_id}/active-vision/capture`. Proactively encouraged whenever inspecting tough-to-see shapes, holes, mounts, bosses, pockets, undercuts, and fine features using `zoom_factor` and `torch: true` for dark cavities. Fails closed cleanly (propagating HTTP `403`/`409`/`429` without leaking tokens) if `ORBITSCAN_ALLOW_AI_RIG_CONTROL` or session arming is off.

**Parameters:**
```json
{
  "session_id": "scan_demo_01",
  "turntable_deg": 45.0,
  "arm_deg": 35.0,
  "target_xyz_mm": [12.0, -4.5, 8.0],
  "normal_xyz": [0.0, 0.0, 1.0],
  "feature_span_mm": 14.0,
  "zoom_factor": 2.0,
  "torch": false,
  "led_mask": 0,
  "focus_mode": "auto",
  "focus_position": null,
  "ev_bias": 0.0,
  "purpose": "cad_inspect"
}
```

### 4. `execute_nbv_infill`
Executes a planned NBV infill capture sequence on the armed rig via `POST /api/sessions/{session_id}/active-vision/execute-nbv`.

**Parameters:**
```json
{
  "session_id": "scan_demo_01",
  "max_views": 12,
  "views": null,
  "settle_ms": 400
}
```

### 5. `overlay_cad_on_closeup`
Projects a candidate CAD mesh wireframe onto an Active Vision close-up photo using `backend.active_vision.project_cad_wireframe_on_photo`.

**Parameters:**
```json
{
  "cad_mesh_path": "scans/<session_id>/cad_rebuild.stl",
  "photo_path": "scans/<session_id>/cad_job/active_closeups/closeup_001.jpg",
  "out_png_path": "scans/<session_id>/cad_job/active_closeups/overlay_001.png",
  "turntable_deg": 45.0,
  "arm_deg": 35.0,
  "zoom_factor": 2.0,
  "rig_calibration_path": null,
  "canonical_transform_path": null
}
```
