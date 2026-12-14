# OrbitScan Studio — Webhook / Slicer Example Extension

A runnable reference implementation of the **OrbitScan Studio Extension HTTP Contract** and **Multi-Step Pipeline Chaining**. Use this as a template to build custom integrations for PrusaSlicer / OrcaSlicer / Bambu Studio auto-slicing, OctoPrint / Moonraker print-farm dispatch, PDM/PLM archiving, QA sign-off, or custom webhooks.

## Run Locally

```bash
python extensions/webhook_example/server.py
```

Then start OrbitScan Studio with:

```bash
ORBITSCAN_EXTENSION_URLS="http://127.0.0.1:8510" ./start_orbitscan.sh
```

## Pipeline Chaining Support

- **Declared Manifest Contract:** `category: "automation"`, `inputs` (`stl_base64`, `artifacts_in`, `upstream`), `outputs` (`summary_text`, `report_filename`, `forwarded_model`, `tag`, `upstream_job_id`), and `events` (`job.completed`, `job.artifact_ready`).
- **Upstream Consumption:** Safely persists incoming `artifacts_in` inside the job directory (with path confinement and an 80 MB total cap) and merges `upstream.message` / `upstream.outputs` into `summary.txt` and `pipeline_report.json`.
- **Downstream Handoff:** Emits structured `outputs` in both `POST /run` and `GET /jobs/{job_id}` so downstream extensions (such as `bambu-studio`) can map `prev.outputs.summary_text` or `prev.outputs.tag` directly into form fields.
