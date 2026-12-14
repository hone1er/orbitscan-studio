# OrbitScan Manufacturing Cost & Margin Estimator (`cost-estimator`)

Physics-based unit-cost, volume price-break (`Qty 1–100`), and target-margin pricing calculator for OrbitScan Studio (`AGPL-3.0-or-later`).

## Supported Processes

- **FDM 3D Printing:** Shell + infill volume physics (`wall_loops`, `infill_pct`, extrusion flow rate, support waste multiplier automatically inherited from upstream `dfm-inspector`!).
- **SLA Resin:** Layer-count timing, resin density, wash & UV cure labor.
- **SLS / MJF Nylon (`PA12`):** Bounding-box pack allocation + 30% refresh powder overhead.
- **3-Axis CNC Milling (`6061 Aluminum`, `Delrin/POM`, `304 Stainless`):** Raw billet envelope sizing, chip-removal volume MRR timing, setup amortization, and deburring labor.

## Outputs & Artifacts

- `manufacturing_quote.json` — Full cost breakdown & tier data
- `QUOTE_BREAKDOWN.csv` — Spreadsheet-ready Qty 1 / 5 / 10 / 25 / 100 pricing table
- `QUOTE_SUMMARY.txt` — Human-readable quote sheet
- Structured outputs (`unit_cost_usd`, `suggested_price_usd`, `mass_grams`, `cycle_time_hours`, `quote_summary`) ready to map into `bambu-studio`, `webhook-example`, or `orbitscan-shopify-extension`.

## Quick Start

```bash
.venv/bin/python extensions/cost_estimator/server.py
```
