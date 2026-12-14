# SPDX-License-Identifier: AGPL-3.0-or-later
"""True-to-life CAD assembly, tolerance, COTS fit & motion simulation regression tests.

Runs the independent disk-STL assembly simulator (`cad/verify_assemblies.py`) across all 4
OrbitScan Studio 3D-printable hardware rigs so CI permanently blocks regressions such as:
- severed / disconnected STL components or non-watertight meshes
- 608ZZ bearing shield rubs, bolt-head / nut clashes, or blind inaccessible fastener pockets
- dynamic 360° involute gear binding or platter/shroud interference
- 15°–65° elevation clashes, USB-C desk collisions, or cased iPhone 17 Pro Max fit failures
- excessive PLA snap-pin cantilever strain (>2.0%) or asymmetric $0 barb retention
- invalid or out-of-sync 1-click `.3mf` print plate archives
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFY_SCRIPT = REPO_ROOT / "cad" / "verify_assemblies.py"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("orbitscan_cad_verify", VERIFY_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cad_verifier():
    return _load_verifier()


@pytest.fixture(scope="module")
def compact_reports(cad_verifier):
    return cad_verifier.verify_compact_rigs(render_dir=None)


def _assert_all_checks_pass(report) -> None:
    failures = [
        f"[{c.severity}] {c.name}: measured={c.measured} (expected {c.requirement})"
        for c in report.checks
        if not c.passed
    ]
    assert not failures, f"{report.title} failed {len(failures)} check(s):\n" + "\n".join(failures)


def test_manual_lazy_susan_assembly_and_motion(cad_verifier):
    report = cad_verifier.verify_lazy_susan(render_dir=None)
    assert len(report.checks) >= 14
    _assert_all_checks_pass(report)


def test_compact_motorized_assembly_and_motion(compact_reports):
    rep_motorized, _ = compact_reports
    assert len(rep_motorized.checks) >= 19
    _assert_all_checks_pass(rep_motorized)


def test_compact_zero_hw_manual_assembly_and_motion(compact_reports):
    _, rep_manual = compact_reports
    assert len(rep_manual.checks) >= 13
    _assert_all_checks_pass(rep_manual)


def test_autorig_xl_assembly_and_motion(cad_verifier):
    report = cad_verifier.verify_autorig_xl(render_dir=None)
    assert len(report.checks) >= 19
    _assert_all_checks_pass(report)
