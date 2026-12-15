# Independent VLM Visual QA Judge Rubric

Standard operating rubric for evaluating 3D CAD/mesh deliverables visually using the packets produced by `meshkit.render_judge.build_visual_judge_packet()`.

## 1. Anti-Confirmation-Bias Isolation Protocol

To prevent the builder agent from rationalizing away visible defects:
1. **Fresh isolated judge:** Spawn an independent visual judge subagent that receives **only** the `judge_packet.md` / `judge_packet.json` and the rendered PNG files listed under `images`.
2. **No builder chatter:** Do **not** pass build script source code, intermediate debug logs, or claims like "this looks clean now".
3. **Mandatory image inspection:** The judge must open and read every image listed in `images` before issuing a verdict. Any missing image must be flagged immediately.
4. **Evidence-backed answers:** Every answer to `targeted_questions` (`Q1`–`Q8`) must cite concrete view tiles (e.g., `FRONT`, `BOTTOM`, `ISO INNER`, `TOP — Overlay`, `Boss_L`).

## 2. Targeted Visual Inspection Checklist

| Question ID | Category | What to Inspect | Common Visual Failure Signals |
| :--- | :--- | :--- | :--- |
| `Q1_silhouette_match` | Silhouette | Overall outline & aspect ratio across `FRONT`, `BACK`, `TOP`, `BOTTOM`, `RIGHT`, `ISO OUTER`, `ISO INNER` | Stretched/squashed axes, 90° axis-swap errors, truncated flanges, asymmetric lean |
| `Q2_surface_continuity` | Surface Quality | Curved panels, fillets, SDF patch transitions | Visible rectangular seam around SDF patch box, stair-stepping/aliasing, pinching, waviness, faceting |
| `Q3_crease_and_normals` | Shading & Topology | Crisp mechanical edges and MatCap/raycast shading continuity | Black/dark shading patches (inverted normals), coplanar z-fighting speckles, stray floating islands, self-intersecting spikes |
| `Q4_functional_features` | Features | Tabs, bosses, ribs, mounting holes, slots, lip flanges, chamfers | Plugged/partially occluded holes, severed tabs, clipped ribs, misaligned mirror symmetry |
| `Q5_printability_visual` | DFAM | Wall solidity, base flatness, overhang lips, thin fins | Knife-edge walls, floating unsupported hooks, warped/non-flat bed-contact bottom, paper-thin slivers |
| `Q6_alignment_overlay` | Alignment (when comparison present) | Blue (Model) vs. Green (Scan/Ref) overlap in `Overlay` column | Systematic shift/rotation, wrong mirror hand, mating perimeter protruding beyond scan |
| `Q7_open_boundary_check` | Topology Alert (when `is_watertight=false`) | Visible cracks, open bottom skirts, missing end caps | Hollow interior visible through gap, unsealed shell rim |
| `Q8_deviation_hotspot` | Deviation Alert (when p95/max > 1.0 mm) | Concentration of blue/green mismatch in `Overlay` | Verify whether hotspot matches `reference_notes` (intentional cleanup/edit) or is an unintended defect |

## 3. Defect Severity Levels

- **`blocker`**: Unprintable, broken geometry, or gross functional mismatch. Examples: inverted normals, open holes/cracks, detached floating shells, missing/blocked mounting holes, wrong mirror handedness, gross alignment offset (>2 mm on untouched mating surfaces), severe self-intersection.
- **`major`**: Structurally risky or clearly visible geometric flaw that degrades fit or print quality. Examples: visible rectangular seam step at an SDF patch boundary, knife-edge wall or thin sliver, unintentional overhang ledge, asymmetric feature drift >0.8 mm.
- **`minor`**: Localized imperfection unlikely to break fit/function but worth polishing if iterating. Examples: slight faceting on secondary fillet, minor shading pinch on non-mating bevel, tiny residual bump on decorative face.
- **`cosmetic`**: Negligible visual nuance with no functional or printability impact. Examples: faint triangle tessellation line visible only under extreme cavity enhancement.

## 4. Verdict Decision Matrix

| Verdict | Criteria | Pipeline Action |
| :--- | :--- | :--- |
| **`pass`** | **0 `blocker`** defects, **0 `major`** defects, all critical questions answered `yes`, and visual appearance is consistent with deterministic `qa_metrics`. | Record it: `review_record --verdict pass`. Then `verify_bundle --run-dir runs/<part>`. |
| **`needs_revision`** | **0 `blocker`** defects, but **1+ `major`** defects (or multiple fixable `minor` defects on primary surfaces) with clear actionable CAD fixes. | Record `review_record --verdict changes` with the defects as findings. The builder fixes them (or rebuilds from sources if the ledger says `escalate_fresh_rebuild`) and runs `finish` again. |
| **`fail`** | **1+ `blocker`** defects, unresolved mismatch between visual evidence and QA claims, or missing required evidence renders. | Record `review_record --verdict changes`; stop handoff and fix from clean sources before the next review. |

## 5. Required Output JSON Schema

Judges must return structured JSON matching `subagent_judge_protocol.expected_verdict_schema`:
```json
{
  "verdict": "pass | needs_revision | fail",
  "confidence": "high | medium | low",
  "question_answers": [
    {
      "id": "Q1_silhouette_match",
      "answer": "yes | no | unclear",
      "evidence": "Specific view tiles and visual observations"
    }
  ],
  "defects": [
    {
      "severity": "blocker | major | minor | cosmetic",
      "view": "Tile / view name",
      "description": "What is wrong visually",
      "suggested_fix": "Actionable CAD/mesh change"
    }
  ],
  "summary": "2-4 sentence overall visual quality assessment"
}
```
