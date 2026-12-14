# OrbitScan Studio — Extensions & Post-Export Pipelines

OrbitScan Studio stays intentionally lean and vendor-neutral: its core focuses exclusively on **sub-millimeter 3D scanning, ArUco metrology, and print-ready CAD cleanup**.

Whenever you want to automate what happens *after* a scan finishes—sending a cleaned STL to a slicer, uploading to a print farm (OctoPrint / Bambu / Prusa Connect), posting a webhook, running a custom CAD script, or connecting a standalone companion service such as **`orbitscan-shopify-extension`**—you can plug in an **HTTP Extension** using OrbitScan's open Extension Contract.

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
| `GET /api/extensions` | Lists all configured/discovered extensions with live connection status and UI field schemas |
| `POST /api/extensions/{ext_id}/run` | Sends the selected session's calibrated STL + metadata + form `fields` to the extension |
| `GET /api/extensions/{ext_id}/jobs` | Lists jobs tracked by the extension |
| `GET /api/extensions/{ext_id}/jobs/{job_id}` | Fetches detailed job status, logs, open questions, and artifact proxy URLs |
| `POST /api/extensions/{ext_id}/jobs/{job_id}/reply` | Sends a human reply (`{"message": "..."}`) to an interactive extension job |
| `GET /api/extensions/{ext_id}/jobs/{job_id}/artifacts/{name}` | Streams downloadable output artifacts safely through the OrbitScan host |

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
  "description": "Auto-slice calibrated STLs and upload 3MF plates to my printer.",
  "icon": "🖨️",
  "standalone_url": "http://127.0.0.1:8500",
  "supports_reply": false,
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

Supported field `type` values: `"text"`, `"select"`, `"textarea"`, `"checkbox"`, `"number"`.

### 2. `POST /run`

Receives the scan bundle from OrbitScan Studio (including `session_id`, best STL path/payload, `dimensions_mm`, sharpest reference photos if requested, and the user-supplied `fields` dictionary) and returns:

```json
{
  "ok": true,
  "job_id": "job_20261213_001",
  "status": "queued",
  "message": "Queued for slicing"
}
```

### 3. `GET /jobs` & `GET /jobs/{job_id}`

- **`GET /jobs`** returns `{"jobs": [{job_id, title, status, stage, progress, created_at, updated_at, message, needs_reply, open_questions, external_url}]}`.
- **`GET /jobs/{job_id}`** returns detailed status, `log` lines, optional `messages`, and `artifacts: [{name, kind, size_bytes}]`.

### 4. `POST /jobs/{job_id}/reply` *(optional, when `supports_reply: true`)*

Accepts `{"message": "..."}` and forwards the operator's answer to an interactive workflow.

### 5. `GET /jobs/{job_id}/artifacts/{name}`

Streams the requested output file (e.g. `.3mf`, `.gcode`, `.step`, `.png`). OrbitScan validates filenames strictly before proxying downloads.

---

## Security Guidelines for Extensions

- **Bind local extensions to `127.0.0.1`** unless you explicitly require LAN access.
- OrbitScan validates every URL in `ORBITSCAN_EXTENSION_URLS` through [`backend/security.py`](../backend/security.py) (enforcing `http`/`https` schemes and blocking cloud metadata IPs while allowing local loopback for developer extensions).
- Never trust arbitrary text from untrusted networks inside an extension that executes shell commands or autonomous agents; if exposing OrbitScan on a shared LAN, always enable `ORBITSCAN_API_TOKEN` so extension endpoints require authenticated Studio sessions.
