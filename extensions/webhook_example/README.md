# OrbitScan Studio — Webhook / Slicer Example Extension

A minimal (~100-line) reference implementation of the **OrbitScan Studio Extension HTTP Contract**. Use this as a template to build custom integrations for PrusaSlicer / OrcaSlicer / Bambu Studio auto-slicing, OctoPrint / Moonraker print-farm dispatch, PDM/PLM archiving, or custom webhooks.

## Run Locally

```bash
python extensions/webhook_example/server.py
```

Then start OrbitScan Studio with:

```bash
ORBITSCAN_EXTENSION_URLS="http://127.0.0.1:8510" ./start_orbitscan.sh
```

Open **Extensions & Pipelines** in OrbitScan Studio to send any calibrated millimeter STL directly to this extension.
