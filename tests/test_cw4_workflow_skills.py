# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contract regression tests for CW-4 CAD workflow skill documentation overhaul."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MESH_TO_CAD = ROOT / "skills/mesh-to-cad/SKILL.md"
PIPELINE = ROOT / "skills/scan-to-print-pipeline/SKILL.md"
SOLIDCRAFT = ROOT / "skills/solidcraft-cad/SKILL.md"
PHOTO_REF = ROOT / "skills/photo-reference-analysis/SKILL.md"
SCAN_ALIGN = ROOT / "skills/scan-align-and-compare/SKILL.md"


def _read_lower(path: Path) -> str:
    assert path.is_file(), f"Missing skill file: {path}"
    return path.read_text(encoding="utf-8").lower()


def test_cw4_photo_first_trust_hierarchy_present() -> None:
    """Photos are primary truth for surface class/creases/topology; scan is 1:1 mm metric truth."""
    for path in (MESH_TO_CAD, PHOTO_REF, PIPELINE):
        txt = _read_lower(path)
        assert "surface class" in txt, f"Missing surface class rule in {path.name}"
        assert "crease sharpness" in txt, f"Missing crease sharpness rule in {path.name}"
        assert "1:1 mm metric truth" in txt, f"Missing 1:1 mm metric truth rule in {path.name}"
        assert "never chase `< 1 mm` scan deviation" in txt, f"Missing <1 mm no-chase rule in {path.name}"
        assert "scan_confidence" in txt, f"Missing scan_confidence reference in {path.name}"
        assert "twin-bar bridges" in txt, f"Missing small-feature photo example in {path.name}"


def test_cw4_stage1_primitive_decomp_and_confidence_masking_before_slicing() -> None:
    """scan_primitives and scan_confidence run BEFORE targeted cross_sections (no mandatory 5-10 mm bias)."""
    for path in (MESH_TO_CAD, SCAN_ALIGN, PIPELINE):
        txt = _read_lower(path)
        assert "./bin/meshkit scan_primitives" in txt, f"Missing scan_primitives CLI in {path.name}"
        assert "./bin/meshkit scan_confidence" in txt, f"Missing scan_confidence CLI in {path.name}"
        assert "ransac planes" in txt and "cylinders" in txt and "cones" in txt, (
            f"Missing primitive types in {path.name}"
        )
        assert "putty" in txt and "platter contact" in txt and "concave interior" in txt, (
            f"Missing scan_confidence contamination zones in {path.name}"
        )

    mesh_txt = _read_lower(MESH_TO_CAD)
    assert "plus dense python `trimesh` cross-sections every `5–10 mm`" not in mesh_txt
    assert mesh_txt.index("scan_primitives") < mesh_txt.index("stage 2")
    assert mesh_txt.index("scan_confidence") < mesh_txt.index("stage 2")


def test_cw4_primitive_brep_default_and_solidcraft_v59_schemas_preserved() -> None:
    """Tier 1 is primitive B-Rep default; multi-station spline lofts reserved for organic freeform only."""
    for path in (MESH_TO_CAD, SOLIDCRAFT):
        txt = _read_lower(path)
        assert "tier 1 (default)" in txt, f"Missing Tier 1 (Default) routing in {path.name}"
        assert "2-profile ruled/faceted lofts" in txt, f"Missing 2-profile ruled/faceted loft rule in {path.name}"
        assert "boolean plane cuts" in txt, f"Missing Boolean plane cuts in {path.name}"
        assert "selective edge fillets" in txt, f"Missing selective edge fillets in {path.name}"
        assert "solid.shell" in txt, f"Missing native solid.shell in {path.name}"
        assert "melt crisp primitive" in txt, f"Missing spline-loft caveat in {path.name}"
        assert "organic freeform" in txt, f"Missing Tier 2 organic freeform scope in {path.name}"
        # Live-verified SolidCraft v0.59.0 gotchas & fine-detail schemas remain intact
        for token in (
            "refscan",
            "sec 1 of n",
            "solid.remove",
            "mesh.convert",
            "mutually exclusive",
            "sketch.text",
            "sketch.edit_text",
            "solid.emboss",
            "sketch.slot.overall",
            "sketch.slot.center_point",
            "solid.cell_grid",
        ):
            assert token in txt, f"Regressed SolidCraft v0.59.0 token '{token}' in {path.name}"


def test_cw4_key_photos_and_calibrated_photo_reproject_primary_gate() -> None:
    """photo_sheet stays for triage; 4-6 full-res work/key_photos/ + photo_reproject is primary visual gate."""
    for path in (PHOTO_REF, MESH_TO_CAD, PIPELINE):
        txt = _read_lower(path)
        assert "photo_sheet" in txt, f"Missing photo_sheet triage in {path.name}"
        assert "work/key_photos/" in txt, f"Missing work/key_photos/ in {path.name}"
        assert "./bin/meshkit photo_reproject" in txt, f"Missing photo_reproject CLI in {path.name}"
        assert ">28°" in txt or ">28 deg" in txt, f"Missing >28 deg crease wireframe in {path.name}"
        assert "silhouette iou" in txt, f"Missing 2D silhouette IoU metric in {path.name}"
        assert "contour" in txt and "px error" in txt, f"Missing contour px error metric in {path.name}"


def test_cw4_streamlined_review_after_design_closure() -> None:
    """qa_preflight + verify_bundle remain fast final gates; heavy review waits for photo_reproject closure."""
    for path in (PIPELINE, MESH_TO_CAD):
        txt = _read_lower(path)
        assert "qa_preflight" in txt, f"Missing qa_preflight in {path.name}"
        assert "verify_bundle" in txt, f"Missing verify_bundle in {path.name}"
        assert "primitive feature checklist" in txt, f"Missing primitive feature checklist closure in {path.name}"
        assert "design-intent match against calibrated photos" in txt, (
            f"Missing photo-first reviewer guidance in {path.name}"
        )
        assert "review_record" in txt and "--reviewer" in txt and "--verdict" in txt and "--findings-json" in txt
        assert "never `output_prefix`" in txt or "not `output_prefix`" in txt


def test_independent_reviewer_mcp_access_documented_in_skills() -> None:
    """Both orchestrator skills authorize independent reviewers to use OrbitScan MCP & armed Active Vision."""
    for path in (PIPELINE, MESH_TO_CAD):
        txt = _read_lower(path)
        assert "allowed to use orbitscan mcp" in txt or "authorized to use orbitscan mcp" in txt, (
            f"Missing reviewer MCP authorization in {path.name}"
        )
        assert "./bin/orbitscan-mcp" in txt
        assert "active_vision_status" in txt
        assert "capture_active_closeup" in txt
        assert 'purpose="cad_inspect"' in txt
        assert "overlay_cad_on_closeup" in txt
        assert "encouraged" in txt
        assert "holes" in txt and "mounts" in txt
        assert "work/review_*.png" in txt
        assert "execute_nbv_infill" in txt
        assert "submit_cad_result" in txt
        assert "claim_cad_job" in txt
