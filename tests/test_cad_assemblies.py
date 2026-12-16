# SPDX-License-Identifier: AGPL-3.0-or-later
"""True-to-life CAD assembly, tolerance, COTS fit & motion simulation regression tests.

Runs the independent disk-STL assembly simulator (`cad/verify_assemblies.py`) and the kit simulation (`cad/kit_simulation.py`) across every
OrbitScan Studio 3D-printable rig so CI permanently blocks regressions such as:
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
    return cad_verifier.verify_compact_rigs(render_dir=None, step=5.0)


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


@pytest.fixture(scope="module")
def xl_reports(cad_verifier):
    return cad_verifier.verify_autorig_xl(render_dir=None, step=5.0)


def test_motorized_standard(compact_reports):
    assert len(compact_reports[0].checks) >= 43
    _assert_all_checks_pass(compact_reports[0])


def test_manual_standard(compact_reports):
    assert len(compact_reports[1].checks) >= 30
    _assert_all_checks_pass(compact_reports[1])


def test_motorized_xl(xl_reports):
    assert len(xl_reports[0].checks) >= 34
    _assert_all_checks_pass(xl_reports[0])


def test_manual_xl(xl_reports):
    assert len(xl_reports[1].checks) >= 27
    _assert_all_checks_pass(xl_reports[1])
