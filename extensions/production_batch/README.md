# OrbitScan Production Batch Nesting & Job Traveler (`production-batch`)

Print-farm batch nesting and shop-floor traveler generator for OrbitScan Studio (`AGPL-3.0-or-later`).

## What It Generates

- **`batch_plate_01.3mf` …** — Real, slicer-ready multi-instance `.3mf` print plates automatically testing `0°` and `90°` orientations for maximum bed yield, using right-handed `det=+1` XML transforms. Chain directly into `bambu-studio` to open the full nested plate in 1 click!
- **`JOB_TRAVELER.txt`** — Printable shop-floor traveler with Lot ID, serial number range (`LOT-XXXXXX-001..N`), filament & farm-time budget, and caliper first-article QC acceptance bands (`±qc_tolerance_mm`).
- **`LOT_LABELS.csv` & `batch_manifest.json`** — Serial-numbered unit tracking table ready for label printers or ERP/Shopify inventory sync.

## Quick Start

```bash
.venv/bin/python extensions/production_batch/server.py
```
