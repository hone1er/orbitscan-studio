# Stage Gates & Escalation

| Stage | Done when | Recorded evidence |
| --- | --- | --- |
| 0 Prep & Triage | scans/photos separated, `notes.txt` parsed, scans triaged in mm, photo sheet packed, print log checked | `inbox_prepare` or `scan_triage` + `photo_sheet` + `print_log` |
| 1 Intake & Spec | unresolvable gaps asked once (or 0 if clear), answers recorded in `spec.json` | `ledger_init --spec-path` returns empty `ask_user_before_building` |
| 2 Build & Fidelity | build script generates `<prefix>.3mf` (and `.sc`/`.step`); outer surfaces match scan (`deviation_audit`) | `finish` step `build`; `deviation_audit` + `render_compare` on replicas |
| 3 Mesh & Fit Gates | `qa_preflight` and `qa_fit` pass against current `spec.json` | recorded `check` events with SHA-256 hashes |
| 4 Slice & G-Code | `bambu_slice` passes with safe bed, `moves_in_exclusion == 0`, and 0 unaccepted warnings | recorded `bambu_slice` event stamped with mesh SHA-256 |
| 5 Deliverables | `_light` mesh, STEP, studio renders, white-bg `preview.png`, `<=100k`-tri `preview.stl`, `product info.txt` | `finish` summary (`passed: true`) |
| 6 Independent Review | a fresh reviewer (not a builder of this run) records `pass` on exact current file hashes | `review_record` event in ledger |
| 7 Bundle, Store & Handoff | `verify_bundle --run-dir` passes; `shop_stage` populates `Products/<folder>/` (if listed); `handoff.md` written | `verify_bundle`, `shop_stage`, `handoff` |

## Fresh-Rebuild Escalation
The ledger sets `escalate_fresh_rebuild` when `stacked_depth >= 3` (three consecutive patches on derived meshes) or `consecutive_qa_failures >= 2`. Stop patching derived files immediately and consolidate everything learned into a clean parametric rebuild from the original sources.

## Standalone Ledger Script
`scripts/pipeline_ledger.py init|log|status|verify-bundle` wraps the same ledger API:
- `pipeline_ledger.py init --run-dir runs/<part> --part-name <name> --source scan.obj --spec-path spec.json --builder <you>`
- `pipeline_ledger.py log --run-dir runs/<part> --version v2 --base-input scan.obj --ops "..." --mesh out/part.3mf`
- `pipeline_ledger.py verify-bundle --output-dir out --run-dir runs/<part>`
