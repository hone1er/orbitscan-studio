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

Or skip steps 2 and 3: open the **Extension Store** in that tab and add the URL there. No restart is needed.

OrbitScan automatically fetches each extension's manifest, renders its declared form fields, bundles your session's best calibrated STL (`print_ready_cad_mm.stl` → `stitched_full_360_mm.stl` → `calibrated_part_mm.stl`) + measured millimeter bounding box + sharpest reference photos, and proxies job status, logs, artifacts, and optional interactive replies safely through the Studio UI.

---

## Included & Official Manufacturing Extensions

Start all 6 bundled local extensions in one command (they bind strictly to `127.0.0.1` and are auto-discovered by OrbitScan Studio):

```bash
.venv/bin/python extensions/run_all.py
# Or print the exact ORBITSCAN_EXTENSION_URLS line for your .env:
.venv/bin/python extensions/run_all.py --print-env
```

| # | Extension | Port | Category | What It Does & Artifacts Produced |
|---|---|---:|---|---|
| 1 | **[DFM & Printability Inspector](../extensions/dfm_inspector/)** (`dfm-inspector`) | `8530` | `quality` | Checks manifold/watertightness, flat & 45° bed fit, overhang & undercut area, bed-contact stability (brim recommendation), and minimum wall thickness across FDM, SLA, SLS/MJF, and 3-Axis CNC. Supports interactive engineer sign-off (`waiting_input` pause/resume). Exports `dfm_report.json`, `DFM_CHECKLIST.txt`, and `verified_*.stl`. |
| 2 | **[Manufacturing Cost & Margin Estimator](../extensions/cost_estimator/)** (`cost-estimator`) | `8535` | `quoting` | Physics-based mass, cycle/print time, unit cost, Qty `1 / 5 / 10 / 25 / 100` volume price breaks, and target-margin retail/wholesale pricing for FDM, SLA, SLS/MJF, and 3-Axis CNC (`6061 Aluminum`, `Delrin`, `304 Stainless`). Exports `manufacturing_quote.json`, `QUOTE_BREAKDOWN.csv`, and `QUOTE_SUMMARY.txt`. |
| 3 | **[CNC Stock, 2D DXF/SVG & CAM Prep](../extensions/cnc_cam_prep/)** (`cnc-cam-prep`) | `8540` | `cam` | Sizes standard raw billet/plate stock (XY allowance, facing, vise grip), slices real millimeter cross-section contours into CAD-ready ASCII DXF R12 (`profile_2d.dxf`) + technical SVG blueprint (`blueprint_2d.svg`), and generates a G54 `CAM_SETUP_SHEET.txt` with material speeds & feeds. |
| 4 | **[Production Batch Nesting & Traveler](../extensions/production_batch/)** (`production-batch`) | `8545` | `production` | Optimally nests `1–500` copies onto slicer-ready multi-instance `.3mf` plates (`batch_plate_01.3mf`, …), exports a serialized shop-floor `JOB_TRAVELER.txt` with caliper QC tolerance checkpoints (`±mm`), `LOT_LABELS.csv`, and `batch_manifest.json`. Promotes `batch_plate_01.3mf` straight into `bambu-studio`! |
| 5 | **[Bambu Studio & Slicer Connector](../extensions/bambu_studio/)** (`bambu-studio`) | `8520` | `slicer` | Stages calibrated STLs, upstream nested `.3mf` plates, or AutoRig plates and launches allowlisted local **Bambu Studio**, **OrcaSlicer**, or **PrusaSlicer** with filament/wall/infill settings and optional env-only Bambu LAN-Mode config. |
| 6 | **[Minimal Webhook Reference](../extensions/webhook_example/)** (`webhook-example`) | `8510` | `automation` | Minimal FastAPI reference extension demonstrating the full OrbitScan Extension Contract, artifact forwarding, and webhook/archival logging. |
| 7 | **[Shopify Print-to-Store Pipeline](https://github.com/hone1er/orbitscan-shopify-extension)** *(Separate OSS Repo)* | `8560` | `commerce` | Standalone **and** OrbitScan Studio plugin (`AGPL-3.0-or-later`) for turning calibrated scans and quotes into sliced print files and staged Shopify listings (`ORBITSCAN_EXTENSION_URLS=http://127.0.0.1:8560`). |
| 8 | **[Print Prep, Orientation & Simulation](https://github.com/hone1er/orbitscan-print-prep)** *(Separate OSS Repo)* | `8565` | `slicer` | Standalone **and** OrbitScan Studio plugin (`AGPL-3.0-or-later`) that orients parts to protect visible cosmetic faces from supports, stabilizes tall parts against wobble, tunes walls/infill/supports/brim, can print the supports' contact layers in a second material that peels off (set **Support Material** in the project setup), optionally consults an AI workflow advisor, and simulates layer-by-layer printability before handing off to `bambu-studio`. |

### Built-In Manufacturing Pipeline Templates (1-Click in Studio UI)

1. **🧭 CAD Delivery → Print Prep & Simulation → 🖨️ Bambu Auto-Print (`on_cad_complete`):** Automatically orients the delivered CAD mesh, simulates stability/wobble/supports, and maps tuned settings + oriented `.3mf`/`.stl` into `bambu-studio` (`upload_and_print`, pausing cleanly on `FAIL` or unconfirmed bed clear). A print with two materials is uploaded but not started, because Studio can only choose one spool: open the print file in Bambu Studio and start it there.
2. **🔍 DFM Audit → 💰 Cost Quote → 🖨️ Bambu Slicer:** Audits printability, feeds `supports_recommended` + DFM summary into cost/margin estimation, and opens the verified mesh in Bambu Studio with the quote attached to `PRINT_NOTES.txt`.
3. **🔍 DFM Audit → 🏭 Batch Nesting (`.3mf`) → 🖨️ Bambu Slicer:** Audits printability, packs a multi-copy production `.3mf` plate + serialized `JOB_TRAVELER.txt`, and automatically promotes `batch_plate_01.3mf` directly into Bambu Studio.
4. **🔍 CNC DFM → 🛠️ CNC Stock & 2D DXF Prep → 💰 CNC Cost Quote:** Audits 3-axis undercuts, generates raw billet sizing + `profile_2d.dxf` + `blueprint_2d.svg` + `CAM_SETUP_SHEET.txt`, and calculates CNC volume price breaks.

---

## OrbitScan Host Proxy Endpoints

OrbitScan Studio exposes these generic routes (mounted by [`backend/extensions.py`](../backend/extensions.py)):

| Method & Path | Purpose |
|---|---|
| `GET /api/extensions` | Lists all configured/discovered extensions with live connection status, UI `fields`, `inputs`, `outputs`, `events`, `capabilities`, and secret-free `studio_agent` summary |
| `GET /api/extensions/store` | Lists the Official, Verified Community, and Custom sideloaded extensions, trust tiers, capability badges, and registry sync status |
| `POST /api/extensions/store/install` | Adds an extension from the curated store or sideloads a custom HTTP URL (`tier: "custom"`, `trust_tier: "custom_unverified"`) |
| `POST /api/extensions/store/sync` | Fetches, schema-validates, and caches the curated remote registry (`catalog.json`, HTTPS-only, ETag-aware) |
| `POST /api/extensions/store/settings` | Toggles opt-in `remote_registry_enabled` (offline-safe bundled baseline stays active when disabled) |
| `DELETE /api/extensions/store/{ext_id}` | Removes an added extension |
| `POST /api/extensions/internal/agent-advise` | Loopback-only, short-lived-token (`X-OrbitScan-Advisor-Token`) AI Advisor Proxy letting extensions reuse Studio's active agent without exposing API keys |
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

## Curated Extension Store Registry, Trust Tiers & Sideloading

- **Offline-first baseline:** `extensions/catalog.json` (`schema_version: 2`) ships bundled with OrbitScan Studio so the Store always works offline.
- **Curated remote registry:** [`hone1er/orbitscan-extensions-registry`](https://github.com/hone1er/orbitscan-extensions-registry) holds the PR-reviewed `catalog.json` validated by CI (`scripts/validate_catalog.py` + `schema/catalog.schema.json`). Users can opt in via **Allow Official Remote Registry** + **Sync Official Registry** in the Extension Store (or override with HTTPS-only `ORBITSCAN_EXTENSION_REGISTRY_URL`; set to `off` to disable).
- **Trust tiers:**
  - **Official (`trust_tier: "official"`):** Bundled or first-party OrbitScan-maintained extensions (e.g., `bambu-studio`, `dfm-inspector`, `print-prep`).
  - **Verified Community (`trust_tier: "verified_community"`):** Third-party repositories accepted through PR review and CI schema/capability checks (e.g., `shopify-pipeline`).
  - **Custom · Unverified (`trust_tier: "custom_unverified"`):** Any user-sideloaded HTTP URL added through the Store modal or `ORBITSCAN_EXTENSION_URLS` — always permitted without store approval.
- **Declared capabilities:** `can_control_printer`, `uses_ai_agent`, `runs_local_slicer`, `requires_network`, `modifies_files`, `controls_rig`, `publishes_storefront`.

## Studio-Hosted AI Advisor Proxy (`agent_mode`)

Extensions can offer an `agent_mode` selector (`inherit_studio`, `custom_override`, `deterministic_only`) plus optional `ai_provider` / `ai_model` fields.

- When a run targets a **loopback** extension (`127.0.0.1` / `localhost` / `::1`) with `agent_mode` set to `inherit_studio` or `custom_override` (or legacy `use_agent: true`), Studio mints a short-lived, 3-call token (`X-OrbitScan-Advisor-Token`) and attaches `studio_advisor: {endpoint, token, agent_mode, effective_provider, effective_model, expires_in_s}` to `POST /run`.
- Third-party extensions **never receive raw API keys**. They POST `{"prompt": "...", "system_prompt": "..."}` to `POST /api/extensions/internal/agent-advise` directly over loopback. Local CLI harnesses (`claude_code`, `opencode`, `t3_code`) still enforce Studio's default-OFF local execution consent gate.

## Security Guidelines for Extensions

- **Bind local extensions to `127.0.0.1`** unless you explicitly require LAN access.
- OrbitScan validates every URL in `ORBITSCAN_EXTENSION_URLS` through [`backend/security.py`](../backend/security.py) (enforcing `http`/`https` schemes and blocking cloud metadata IPs while allowing local loopback for developer extensions).
- Never trust arbitrary text from untrusted networks inside an extension that executes shell commands or autonomous agents; if exposing OrbitScan on a shared LAN, always enable `ORBITSCAN_API_TOKEN` so extension endpoints require authenticated Studio sessions.
