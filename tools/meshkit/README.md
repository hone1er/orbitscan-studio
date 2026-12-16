# meshkit

Deterministic 3D scan + reference-photo → parametric SolidCraft CAD → printable-part + shop-deliverables toolkit used by the skills in `.agents/skills/` (symlinked into `.claude/skills/`). Units are millimeters throughout.

| Module | Purpose | Skill |
| --- | --- | --- |
| `io_utils` | Load/export/reload-verify meshes, libigl `raycast_first_hit`, unit detection, JSON-safe output | (shared) |
| `solidcraft_bridge` | Headless SolidCraft CLI bridge (`sc_run`, `sc_eval`, `sc_snapshot`, `sc_stl_to_step`) for parametric `.sc`/`.step`/`.3mf` builds & Metal GPU snapshots | `solidcraft-cad` |
| `image_analysis` | Token-efficient photo contact sheets + EXIF, ruler `px->mm` measurement, 2D silhouette/profile extraction, red/yellow/cyan markup crop detector, photo-vs-render comparisons | `photo-reference-analysis` |
| `align_compare` | Scan triage, floating debris cleanup (`clean_scan_debris`), units, floor detection, leveling + symmetry yaw, trimmed ICP, point-to-surface deviation, cross-sections, smooth surface fitting | `scan-align-and-compare` |
| `cad_ops` | manifold3d booleans, SDF grids/patches, smooth blends, lofts, PCHIP cutters, warps, mirroring | `watertight-mesh-cad` |
| `qa_dfam` | 1-call `qa_preflight`, multi-part `qa_mating_fit`, strict weld-sweep QA, wall thickness, DFAM, orientation ranking, global & memory-safe local repair (`repair_mesh_local`), budget-guarded simplification (with quadric fallback), STEP export | `fdm-printability-qa` |
| `slicer_bambu` | Bambu H2C safe-bed auto-placement, collision-free prime-tower XY, CLI slicing (`bambu_slice`), G-code exclusion/layer/T0-probe auditing (`gcode_audit`), shop cost/4× price/`product info.txt`/web `preview.stl` (`shop_deliverables`) | `fdm-printability-qa` / `scan-to-print-pipeline` |
| `render_judge` | Inspection / comparison / studio / white-background Cycles shop preview (`render_shop_preview`) / closeup renders and visual-judge packets | `mesh-visual-judge` |
| `ledger`, `evidence` | Append-only run ledger, tool results recorded with file hashes, one verdict (`passed`/`blocking`/`warnings`), atomic outputs, fresh-rebuild escalation | `scan-to-print-pipeline` |
| `spec` | The part spec: validation, defaults, open questions for the user | `scan-to-print-pipeline` |
| `mesh_checks`, `fit` | `qa_preflight` (topology, bodies, walls, banding, defect xyz) and `qa_fit` / `qa_mating_fit` | `fdm-printability-qa` |
| `finish`, `bundle` | One-command runner; bundle gate, independent review, handoff | `scan-to-print-pipeline` |
| `fence`, `plate`, `shop`, `print_log`, `inbox_prep` | Sacrificial fence, reading Bambu plates, product files & generic storefront export staging (`shop_stage`), print log, 1-call workspace prep (`inbox_prepare`) | `fdm-printability-qa` / `scan-to-print-pipeline` |
| `sheet_camera` | Camera files of review sheets: circled pixel to model point | `mesh-visual-judge` |
| `tools` | **One registry** of 54 compact path-in / JSON-out tools shared by the CLI and MCP server | — |

## Four ways to call the pipeline

1. **SolidCraft MCP (`solidcraft`, set up in your own agent) & `./bin/solidcraft` CLI:** Native parametric B-Rep CAD (replaces Fusion 360; 8 core MCP tools with `--compact --allow-any-path`, auto-bridges to open SolidCraft desktop app or runs headless).
2. **Unified `meshkit` CLI** (`./bin/meshkit` wrapper or `tools/meshkit/.venv/bin/meshkit`):
   ```bash
   ./bin/meshkit list                                           # 54 tools across qa/scan/cad/solidcraft/render/photo/slice/ledger
   ./bin/meshkit inbox_prepare part_folder                      # 1-call drop prep: sort scans/photos, parse notes.txt, triage, photo_sheet
   ./bin/meshkit scan_triage raw_scan.obj                       # 1-call raw scan intake (units + debris + floor)
   ./bin/meshkit photo_sheet p1.jpg p2.jpg --out-png sheet.png  # 1-call photo contact sheet (saves vision tokens)
   ./bin/meshkit sc_run build.json --save-sc p.sc --out-paths p.step,p.3mf
   ./bin/meshkit sc_stl_to_step part.3mf --out-path part.step   # fast analytic B-Rep STEP via SolidCraft
   ./bin/meshkit qa_preflight part.3mf --spec-path spec.json --run-dir runs/part   # the gate: limits from the spec, result recorded (quick look without a spec: --min-thickness-mm 2.0)
   ./bin/meshkit finish runs/part --spec-path spec.json --builder me   # whole chain for one part
   ./bin/meshkit qa_mating_fit left.3mf right.3mf --min-clearance-mm 0.20
   ./bin/meshkit gcode_audit plate.3mf                          # exclusion-zone, variable-layer & T0 extrusion check
   ./bin/meshkit render_shop_preview part.3mf --out-png preview.png --views hero,side
   ./bin/meshkit shop_deliverables --mesh-paths p.3mf --plate-paths plate.3mf --spec-path spec.json --out-txt "p - product info.txt"
   ./bin/meshkit shop_stage out --run-dir runs/part             # stage verified bundle into export/storefront folder
   ```
   Output is compact single-line JSON by default (pass `--pretty` for indented JSON). Exit `0` = ok, `1` = `passed: false` (reasons in `blocking`; `ready_to_print`/`verified`/`ok` always agree with it), `2` = usage/runtime error.
3. **`meshkit` MCP server** (`./bin/meshkit-mcp`, stdio): included as `orbitscan-meshkit` in the `mcp.json` that Studio generates (`GET /api/cad-agent/mcp-config`). Same 54 tools with JSON-schema inputs and read-only annotations.
4. **Skill scripts** (per-domain flags documented in each `SKILL.md`):
   - `.agents/skills/photo-reference-analysis/scripts/photo_ref.py`
   - `.agents/skills/scan-align-and-compare/scripts/scan_align.py`
   - `.agents/skills/watertight-mesh-cad/scripts/mesh_ops.py`
   - `.agents/skills/fdm-printability-qa/scripts/print_qa.py`
   - `.agents/skills/mesh-visual-judge/scripts/render_sheet.py`
   - `.agents/skills/scan-to-print-pipeline/scripts/pipeline_ledger.py`

## Environment

```bash
cd tools/meshkit
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e '.[full,mcp]'
```

The repo's own test suite (`pytest -v` from the root) covers the parts of `meshkit` that Studio relies on.

External binaries: SolidCraft (`/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli`, `./bin/solidcraft`), Blender (`/opt/homebrew/bin/blender`), FreeCAD (`/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd`), BambuStudio (`/Applications/BambuStudio.app/Contents/MacOS/BambuStudio`).
