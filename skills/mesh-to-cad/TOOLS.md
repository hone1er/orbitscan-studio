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
