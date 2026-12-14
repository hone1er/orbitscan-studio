# OrbitScan Studio — Extensions & Post-Export Pipelines

OrbitScan Studio stays intentionally lean and vendor-neutral: its core focuses exclusively on **sub-millimeter 3D scanning, ArUco metrology, print-ready CAD cleanup, and AI Mesh-to-CAD**.

Whenever you want to automate what happens *after* a scan finishes—sending a cleaned STL to **Bambu Studio / OrcaSlicer / PrusaSlicer**, uploading to a print farm (OctoPrint / Bambu / Prusa Connect), posting a webhook, running a custom CAD script, or connecting a standalone companion service such as **`orbitscan-shopify-extension`**—you can plug in one or more **HTTP Extensions** and chain them into multi-step pipelines using OrbitScan's open Extension Contract. *(New to OrbitScan Studio? Start with [`docs/SETUP_GUIDE.md`](SETUP_GUIDE.md).)*

---

## Connecting an Extension (30 Seconds)

1. Start your extension service locally (or on your LAN), for example on port `8500`.
2. Add its base URL to `ORBITSCAN_EXTENSION_URLS` in `.env` (comma-separated for multiple extensions):
   ```bash
   ORBITSCAN_EXTENSION_URLS=http://127.0.0.1:8500
   ```
   *(OrbitScan also auto-discovers local extension manifests placed in `extensions/*/manifest.json`.)*
3. Restart OrbitScan Studio (`./start_orbitscan.sh`) and open the **Extensions & Pipelines** tab in the Studio UI!

OrbitScan automatically fetches each extension's manifest, renders its declared form fields, bundles your session's best calibrated STL (`print_ready_cad_mm.stl` → `stitched_full_360_mm.stl` → `calibrated_part_mm.stl`) + measured millimeter bounding box + sharpest reference photos, and proxies job status, logs, artifacts, and optional interactive replies safely through the Studio UI.

---

## Included & Official Extensions

### 1. Bambu Studio & Slicer Connector (`extensions/bambu_studio/`) — Included

First-party open-source connector in [`extensions/bambu_studio/`](../extensions/bambu_studio/) that bridges calibrated scans, parametric CAD outputs, and AutoRig `.3mf` plates straight to **Bambu Studio**, **OrcaSlicer**, or **PrusaSlicer**:

- [`extensions/bambu_studio/manifest.json`](../extensions/bambu_studio/manifest.json) — Printer presets (`H2D/H2C`, `X1C/P1S`, `A1`, `A1 Mini`, `Generic 220×220`), filament, layer height, walls, infill, and direct slicer launch fields
- [`extensions/bambu_studio/server.py`](../extensions/bambu_studio/server.py) — Localhost-only FastAPI bridge (`127.0.0.1:8520`) with allowlisted slicer auto-detection and optional env-only Bambu LAN-Mode config
- [`extensions/bambu_studio/README.md`](../extensions/bambu_studio/README.md) — Quick start and Bambu LAN-Mode setup

### 2. Shopify Print-to-Store Pipeline (`orbitscan-shopify-extension`) — Separate Open-Source Repo

Standalone **and** OrbitScan Studio plugin repo at **[https://github.com/hone1er/orbitscan-shopify-extension](https://github.com/hone1er/orbitscan-shopify-extension)** (`AGPL-3.0-or-later`) for turning calibrated scans into sliced print files and staged Shopify store listings. Run it on `http://127.0.0.1:8500` and set `ORBITSCAN_EXTENSION_URLS="http://127.0.0.1:8500"`!

### 3. Minimal Webhook Reference Extension (`extensions/webhook_example/`) — Included

OrbitScan also ships with a minimal, runnable open-source example extension in [`extensions/webhook_example/`](../extensions/webhook_example/):

- [`extensions/webhook_example/manifest.json`](../extensions/webhook_example/manifest.json) — Example manifest declaring extension metadata and UI fields
- [`extensions/webhook_example/server.py`](../extensions/webhook_example/server.py) — Tiny FastAPI reference server implementing the full Extension Contract
- [`extensions/webhook_example/README.md`](../extensions/webhook_example/README.md) — Instructions for running and adapting it for your own slicer or print-farm workflow

---

## OrbitScan Host Proxy Endpoints

OrbitScan Studio exposes these generic routes (mounted by [`backend/extensions.py`](../backend/extensions.py)):

| Method & Path | Purpose |
|---|---|
| `GET /api/extensions` | Lists all configured/discovered extensions with live connection status, UI `fields`, `inputs`, `outputs`, and `events` |
| `POST /api/extensions/{ext_id}/run` | Sends the selected session's calibrated STL + metadata + form `fields` (plus optional `upstream`/`artifacts_in`) to the extension |
| `GET /api/extensions/{ext_id}/jobs` | Lists jobs tracked by the extension |
| `GET /api/extensions/{ext_id}/jobs/{job_id}` | Fetches detailed job status, logs, open questions, structured `outputs`, and artifact proxy URLs |
| `POST /api/extensions/{ext_id}/jobs/{job_id}/reply` | Sends a human reply (`{"message": "..."}`) to an interactive extension job |
| `GET /api/extensions/{ext_id}/jobs/{job_id}/artifacts/{name}` | Streams downloadable output artifacts safely through the OrbitScan host |

### Multi-Step Pipeline Choreography Endpoints (`backend/pipelines.py`)

| Method & Path | Purpose |
|---|---|
| `GET /api/pipelines` | Lists all saved multi-step pipelines and the 50 most recent pipeline runs |
| `POST /api/pipelines` | Creates or updates a customizable 1–12 step extension pipeline |
| `DELETE /api/pipelines/{pipeline_id}` | Deletes a saved pipeline definition |
| `POST /api/pipelines/{pipeline_id}/run` | Runs a pipeline sequentially (`wait=true` or background `wait=false`) with optional `session_id` and `fields_by_step` |
| `GET /api/pipelines/runs` | Lists recent pipeline execution records |
| `GET /api/pipelines/runs/{run_id}` | Returns step-by-step execution status, `inputs_sent`, `outputs`, `artifacts`, `events_emitted`, and errors |
| `POST /api/pipelines/runs/{run_id}/resume` | Sends an optional `reply_message` to a paused (`waiting_input`) step and resumes remaining steps |

---

## Multi-Step Extension Pipelines (Workflow Choreography)

OrbitScan Studio lets you chain multiple HTTP extensions sequentially across any reverse-engineering workflow—not limited to 3D printing (e.g., QA sign-off → CAD/slicer staging, slicer staging → PDM/webhook archival, inspection → notification).

### Step Trigger Gates (`trigger_on`)

- **`pipeline_start`** *(required on Step 1)* — Runs immediately when the pipeline starts.
- **`prev_completed`** — Runs only when the immediately preceding step finished with `completed`.
- **`prev_artifact_ready`** — Runs only when the previous step completed **and** produced at least 1 artifact matching `artifact_filter` (e.g. `[".stl", ".3mf"]`); otherwise skips cleanly.
- **`prev_any_finished`** — Runs regardless of whether the previous step completed, failed, or was skipped (useful for cleanup/alerting steps).

### Input Mappings & Upstream Artifact Routing

Each step can route data from the previous step or session into its own `fields` or artifacts:

- **`input_mappings`**: List of `{"source": "...", "target_field": "...", "mode": "field" | "artifact"}`:
  - Supported dot-paths: `prev.outputs.*`, `prev.message`, `prev.job_id`, `prev.status`, `prev.artifacts.<idx>.name`, `session.id`, `session.name`, `session.dimensions_mm`, `trigger.event`.
  - If a `source` resolves to `None` or is missing, any static `fields[target_field]` default is preserved cleanly.
- **`forward_upstream_artifacts`** (`bool`, default `true` for step ≥ 2): Downloads matching artifacts from the previous step (capped at 80 MB total) and sends them in `artifacts_in`.
- **`promote_upstream_mesh`** (`bool`, default `true`): If forwarded artifacts include a `.stl`, `.3mf`, or `.obj`, promotes it to `stl_base64`/`model_base64`/`stl_filename`, overriding the raw session STL for that step.

### Interactive Pause & Resume (`waiting_input`)

If an extension step returns a paused status (`need_help`, `needs_input`, `waiting`, `waiting_input`, or `paused`), the pipeline saves state at `paused_step_index` and transitions the run to `waiting_input`. Call `POST /api/pipelines/runs/{run_id}/resume` with `{"reply_message": "..."}` to reply to the paused extension job and continue executing downstream steps.

### Bidirectional Chaining Examples (`webhook-example` ↔ `bambu-studio`)

1. **QA Prep → Slicer Staging (`webhook-example` → `bambu-studio`):**
   - Step 1 (`webhook-example`) tags the session STL (`tag="qa-verified"`), generates `summary.txt` + `pipeline_report.json`, and returns `outputs.summary_text`.
   - Step 2 (`bambu-studio`, `trigger_on="prev_artifact_ready"`, `input_mappings: [{"source": "prev.outputs.summary_text", "target_field": "notes", "mode": "field"}]`) promotes the forwarded `.stl` and merges `summary_text` into `PRINT_NOTES.txt` and `slicer_profile.json`.
2. **Slicer Staging → Webhook / Archival Log (`bambu-studio` → `webhook-example`):**
   - Step 1 (`bambu-studio`) stages the model and generates `slicer_profile.json` + `PRINT_NOTES.txt`, emitting `outputs.staged_model` and `outputs.slicer_used`.
   - Step 2 (`webhook-example`) receives all staged artifacts in `artifacts_in` and logs them into `summary.txt` + `pipeline_report.json`.

---

## Writing Your Own Extension (HTTP Contract)

Any language or framework (Python, Node.js, Go, Rust) can implement an OrbitScan extension by serving these JSON endpoints over HTTP/HTTPS:

### 1. `GET /manifest.json`

Describes the extension and the form fields OrbitScan Studio should render in the **Extensions & Pipelines** tab:

```json
{
  "id": "my-slicer-hook",
  "name": "My Slicer & Print Farm",
  "version": "1.0.0",
  "category": "slicer",
  "description": "Auto-slice calibrated STLs and upload 3MF plates to my printer.",
  "icon": "🖨️",
  "standalone_url": "http://127.0.0.1:8500",
  "supports_reply": false,
  "inputs": [
    {"name": "stl_base64", "type": "mesh", "required": false},
    {"name": "artifacts_in", "type": "artifacts", "required": false},
    {"name": "upstream", "type": "json", "required": false}
  ],
  "outputs": [
    {"name": "summary_text", "type": "string"},
    {"name": "staged_model", "type": "string"}
  ],
  "events": ["job.completed", "job.artifact_ready"],
  "fields": [
    {
      "name": "material",
      "label": "Filament Material",
      "type": "select",
      "default": "PETG",
      "options": ["PLA", "PETG", "ABS", "ASA"]
    },
    {
      "name": "notes",
      "label": "Build Notes",
      "type": "textarea",
      "placeholder": "Optional wall count, infill, or fitment notes"
    }
  ]
}
```

Supported field `type` values: `"text"`, `"select"`, `"textarea"`, `"checkbox"`, `"number"`. The optional `category`, `inputs`, `outputs`, and `events` fields allow OrbitScan Studio's pipeline builder to advertise compatible downstream field mappings and trigger rules (existing manifests without these fields continue to work seamlessly).

### 2. `POST /run`

Receives the scan bundle from OrbitScan Studio (including `session_id`, best STL path/payload or upstream-promoted mesh, `dimensions_mm`, sharpest reference photos if requested, the user-supplied `fields` dictionary, plus optional `upstream` metadata and `artifacts_in` from prior pipeline steps) and returns:

```json
{
  "ok": true,
  "job_id": "job_20261213_001",
  "status": "queued",
  "message": "Queued for slicing",
  "outputs": {
    "summary_text": "Part ready for slicing"
  }
}
```

### 3. `GET /jobs` & `GET /jobs/{job_id}`

- **`GET /jobs`** returns `{"jobs": [{job_id, title, status, stage, progress, created_at, updated_at, message, needs_reply, open_questions, external_url}]}`.
- **`GET /jobs/{job_id}`** returns detailed status, `log` lines, optional `messages`, optional structured `outputs` dict (if omitted, OrbitScan synthesizes a fallback `outputs` dict from `job_id`, `status`, `message`, and `artifacts`), and `artifacts: [{name, kind, size_bytes}]`.

### 4. `POST /jobs/{job_id}/reply` *(optional, when `supports_reply: true`)*

Accepts `{"message": "..."}` and forwards the operator's answer to an interactive workflow.

### 5. `GET /jobs/{job_id}/artifacts/{name}`

Streams the requested output file (e.g. `.3mf`, `.gcode`, `.step`, `.png`). OrbitScan validates filenames strictly before proxying downloads.

---

## Security Guidelines for Extensions

- **Bind local extensions to `127.0.0.1`** unless you explicitly require LAN access.
- OrbitScan validates every URL in `ORBITSCAN_EXTENSION_URLS` through [`backend/security.py`](../backend/security.py) (enforcing `http`/`https` schemes and blocking cloud metadata IPs while allowing local loopback for developer extensions).
- Never trust arbitrary text from untrusted networks inside an extension that executes shell commands or autonomous agents; if exposing OrbitScan on a shared LAN, always enable `ORBITSCAN_API_TOKEN` so extension endpoints require authenticated Studio sessions.
