# SPDX-License-Identifier: AGPL-3.0-or-later
"""Permanent Open-Source Hygiene & Secret/PII Leak Regression Suite.

Ensures no absolute home paths, private keys, hardcoded credentials, or legacy
dual-phone / private-store leftovers sneak into trackable repository files, and
verifies OSS governance files, licenses, and .gitignore coverage remain intact.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Iterable, List, Tuple

ROOT = Path(__file__).resolve().parent.parent

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    ".certs",
    "scans",
    "calibrations",
    "simulation_output",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
    ".build",
    "dist",
    "build",
}

IGNORED_EXACT_RELPATHS = {
    ".env",
    "firmware/esp32_orbitscan_rig/include/secrets.h",
}

BINARY_EXTENSIONS = {
    ".stl",
    ".obj",
    ".3mf",
    ".ply",
    ".glb",
    ".usdz",
    ".step",
    ".stp",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".pdf",
    ".pyc",
    ".pyo",
    ".so",
    ".dylib",
    ".bin",
    ".zip",
    ".gz",
    ".tar",
    ".woff",
    ".woff2",
    ".ttf",
    ".pem",
    ".key",
    ".crt",
    ".log",
    ".plist",
}

# Purely generic secret/path patterns — zero personal literals anywhere in this file.
FORBIDDEN_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("macos_user_home_path", re.compile(r"/" + r"Users/[A-Za-z0-9._-]+/")),
    ("linux_user_home_path", re.compile(r"/" + r"home/[A-Za-z0-9._-]+/")),
    (
        "private_key_block",
        re.compile("-----BEGIN " + r"(?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?" + "PRIVATE KEY-----"),
    ),
    ("github_pat", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("shopify_token", re.compile(r"\bshpat_[A-Za-z0-9]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{15,}\b")),
]

SELF_RELPATH = "tests/test_oss_hygiene.py"


def _is_ignored_dir_part(part: str) -> bool:
    low = part.lower()
    return part in IGNORED_DIRS or "venv" in low


def _iter_trackable_text_files(root: Path) -> Iterable[Path]:
    # Prefer `git ls-files` when inside a git checkout so contributor venvs or local scratch dirs never interfere.
    if (root / ".git").exists():
        res = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=str(root),
            capture_output=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            for raw in res.stdout.split(b"\x00"):
                if not raw:
                    continue
                rel_str = raw.decode("utf-8", errors="replace")
                if rel_str in IGNORED_EXACT_RELPATHS:
                    continue
                path = root / rel_str
                if not path.is_file():
                    continue
                if path.suffix.lower() in BINARY_EXTENSIONS or path.name == ".DS_Store":
                    continue
                yield path
            return

    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(_is_ignored_dir_part(part) for part in rel.parts):
            continue
        if rel.as_posix() in IGNORED_EXACT_RELPATHS:
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() in BINARY_EXTENSIONS or path.name == ".DS_Store":
            continue
        yield path


def test_no_pii_or_secrets_in_tracked_files() -> None:
    violations: List[str] = []
    scanned = 0
    for path in _iter_trackable_text_files(ROOT):
        scanned += 1
        try:
            text = path.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(ROOT).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in FORBIDDEN_PATTERNS:
                if pattern.search(line):
                    violations.append(f"{rel}:{lineno} [{label}] {line.strip()[:120]}")

    assert scanned > 20, f"Expected to scan >20 text files, only scanned {scanned}"
    assert not violations, "PII/secret leak(s) detected:\n" + "\n".join(violations[:40])


def test_gitignore_protects_runtime_and_secrets() -> None:
    gi_path = ROOT / ".gitignore"
    assert gi_path.is_file(), "Missing root .gitignore"
    content = gi_path.read_text(encoding="utf-8")
    required_entries = [
        ".venv",
        ".certs",
        "scans",
        "calibrations",
        "simulation_output",
        ".env",
        "secrets.h",
        "__pycache__",
        ".pytest_cache",
        ".DS_Store",
        "*.pem",
        "*.key",
        "*.crt",
        "*.log",
        "*.plist",
    ]
    missing = [entry for entry in required_entries if entry not in content]
    assert not missing, f".gitignore is missing required exclusions: {missing}"
    assert not (ROOT / "ios-companion").exists(), "Legacy ios-companion/ directory should be extracted to orbitscan-ios"


def test_oss_governance_and_licenses_present() -> None:
    license_path = ROOT / "LICENSE"
    assert license_path.is_file(), "Missing LICENSE"
    lic_text = license_path.read_text(encoding="utf-8")
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in lic_text.upper()
    assert "Version 3" in lic_text

    hw_license_path = ROOT / "HARDWARE_LICENSE"
    assert hw_license_path.is_file(), "Missing HARDWARE_LICENSE"
    hw_text = hw_license_path.read_text(encoding="utf-8")
    assert "CERN Open Hardware Licence Version 2" in hw_text
    assert "Strongly Reciprocal" in hw_text

    required_files = [
        "README.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "CHANGELOG.md",
        "AGENTS.md",
        "CLAUDE.md",
        "docs/EXTENSIONS.md",
        "docs/IOS_COMPANION.md",
        "docs/SETUP_GUIDE.md",
        "skills/mesh-to-cad/SKILL.md",
        "skills/mesh-to-cad/TOOLS.md",
        "skills/mesh-to-cad/CAD_ADAPTERS.md",
        ".env.example",
        "requirements.txt",
        "pyproject.toml",
        ".github/FUNDING.yml",
        ".github/workflows/ci.yml",
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/hardware_build.yml",
    ]
    for rel in required_files:
        p = ROOT / rel
        assert p.is_file() and p.stat().st_size > 20, f"Missing or empty OSS file: {rel}"

    import yaml

    for tpl in (
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/hardware_build.yml",
    ):
        parsed = yaml.safe_load((ROOT / tpl).read_text(encoding="utf-8"))
        assert isinstance(parsed, dict) and parsed.get("name") and isinstance(parsed.get("body"), list), (
            f"Invalid GitHub issue template YAML: {tpl}"
        )

    # Hardware WIP / Not Yet Bench-Tested disclaimer must appear in all hardware & root quickstart docs
    wip_docs = [
        "README.md",
        "HIGH_PRECISION_BUILD_PARTS.md",
        "BENCH_QUICKSTART.md",
        "cad/motorized_rig/BOM_AND_WIRING.md",
        "cad/autorig_xl/BOM_AND_WIRING.md",
        "docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md",
    ]
    for rel in wip_docs:
        txt = (ROOT / rel).read_text(encoding="utf-8").lower()
        assert "not yet" in txt and "bench-tested" in txt, f"Missing Hardware WIP disclaimer in {rel}"
    xl_bom = (ROOT / "cad/autorig_xl/BOM_AND_WIRING.md").read_text(encoding="utf-8").lower()
    assert "physically built & bench-tested" in xl_bom and "4-led" in xl_bom


def test_cad_manifests_use_portable_relative_paths_and_pass() -> None:
    m_motor = ROOT / "cad/motorized_rig/build_manifest.json"
    assert m_motor.is_file()
    raw_motor = m_motor.read_text(encoding="utf-8")
    assert ("/" + "Users/") not in raw_motor, "Absolute macOS path found in motorized_rig build_manifest.json"
    data_motor = json.loads(raw_motor)
    assert data_motor.get("exhaustive_verification", {}).get("status") == "PASS"

    m_manual = ROOT / "cad/lazy_susan/build_manifest.json"
    assert m_manual.is_file()
    raw_manual = m_manual.read_text(encoding="utf-8")
    assert ("/" + "Users/") not in raw_manual, "Absolute macOS path found in lazy_susan build_manifest.json"
    data_manual = json.loads(raw_manual)
    assert data_manual.get("dynamic_360_check", {}).get("status") == "PASS"

    m_xl = ROOT / "cad/autorig_xl/build_manifest.json"
    assert m_xl.is_file(), "Missing cad/autorig_xl/build_manifest.json"
    raw_xl = m_xl.read_text(encoding="utf-8")
    assert ("/" + "Users/") not in raw_xl, "Absolute macOS path found in autorig_xl build_manifest.json"
    data_xl = json.loads(raw_xl)
    ev_xl = data_xl.get("exhaustive_verification", {})
    assert ev_xl.get("status") == "PASS"
    assert ev_xl.get("all_stls_watertight_on_reload") is True
    assert ev_xl.get("all_stls_fit_220x220_bed", True) is True

    import trimesh

    xl_parts = data_xl.get("parts") or []
    assert len(xl_parts) >= 20
    for part in xl_parts:
        rel_f = str(part.get("file") or "")
        assert rel_f and not rel_f.startswith("/"), f"Non-relative path in autorig_xl manifest: {rel_f}"
        stl_path = ROOT / rel_f
        assert stl_path.is_file(), f"Missing XL STL referenced in manifest: {rel_f}"
        mesh = trimesh.load(str(stl_path), force="mesh")
        assert mesh.is_watertight, f"XL STL not watertight on reload: {rel_f}"
        ext = mesh.extents
        assert float(ext[0]) <= 212.0 + 1e-3 and float(ext[1]) <= 212.0 + 1e-3, (
            f"XL STL {rel_f} exceeds 212x212 mm bed limit: {ext}"
        )


def test_no_legacy_dual_phone_or_private_store_strings_in_core() -> None:
    """Ensure streamlined 1-phone OrbitScan core has zero dual-phone or private-store leftovers."""
    forbidden_dual_phone = [
        ("two_phones_synced", re.compile(r"2\s+Phones\s+Synced", re.IGNORECASE)),
        ("cam_b_label", re.compile(r"\bCam\s+B\b", re.IGNORECASE)),
        ("secondary_iphone_15_pro", re.compile(r"\b15\s+Pro\b", re.IGNORECASE)),
        ("dual_phone_stereo_fuse", re.compile(r"Fuse\s+calibrated\s+dual-phone", re.IGNORECASE)),
    ]
    forbidden_core_brand = [
        ("legacy_dualscan_name", re.compile(r"\bdual" + r"scan\b", re.IGNORECASE)),
        ("legacy_dualsync_name", re.compile(r"\bdual" + r"sync\b", re.IGNORECASE)),
        ("private_shopify_core", re.compile(r"\bshopify\b", re.IGNORECASE)),
        ("private_24gb_mac", re.compile(r"24\s*GB\s+Mac", re.IGNORECASE)),
    ]

    violations: List[str] = []

    # 1. Check frontend/ and root *.md for legacy dual-phone copy
    ui_and_docs: List[Path] = []
    frontend_dir = ROOT / "frontend"
    if frontend_dir.is_dir():
        ui_and_docs.extend(
            sorted(p for p in frontend_dir.rglob("*") if p.is_file() and p.suffix.lower() in (".html", ".js", ".css"))
        )
    ui_and_docs.extend(sorted(p for p in ROOT.glob("*.md") if p.is_file()))
    for path in ui_and_docs:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pat in forbidden_dual_phone:
                if pat.search(line):
                    violations.append(f"{rel}:{lineno} [{label}] {line.strip()[:120]}")

    # 2. Check core backend/ and frontend/ for private Shopify / 24 GB Mac / legacy brand names
    for folder in ("backend", "frontend"):
        d = ROOT / folder
        if not d.is_dir():
            continue
        for path in sorted(d.rglob("*")):
            if not path.is_file() or any(_is_ignored_dir_part(part) for part in path.parts):
                continue
            if path.suffix.lower() not in (".py", ".html", ".js", ".css"):
                continue
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(ROOT).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                for label, pat in forbidden_core_brand:
                    if pat.search(line):
                        violations.append(f"{rel}:{lineno} [{label}] {line.strip()[:120]}")

    assert not violations, "Legacy / private-store string(s) found:\n" + "\n".join(violations[:40])


def test_all_relative_markdown_links_resolve() -> None:
    """Verify 100% of relative Markdown links across tracked `.md` files resolve cleanly."""
    link_re = re.compile(r"!?\[([^\]]*)\]\(([^)]+)\)")
    broken: List[str] = []
    md_count = 0

    for path in _iter_trackable_text_files(ROOT):
        if path.suffix.lower() != ".md":
            continue
        md_count += 1
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        in_fence = False
        for lineno, line in enumerate(text.splitlines(), start=1):
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for _label, raw_target in link_re.findall(line):
                target = raw_target.strip()
                if not target or target.startswith(("http://", "https://", "mailto:", "#", "data:")):
                    continue
                target_path = target.split()[0].split("#", 1)[0]
                if not target_path:
                    continue
                resolved = (path.parent / target_path).resolve()
                if not resolved.exists():
                    broken.append(f"{rel}:{lineno} -> {target}")

    assert md_count >= 25, f"Expected >=25 tracked markdown files, found {md_count}"
    assert not broken, "Broken relative Markdown link(s) found:\n" + "\n".join(broken[:40])


def test_spdx_headers_present_and_accurate() -> None:
    """Ensure every tracked source file declares the correct SPDX license identifier."""
    code_exts = {".py", ".sh", ".swift", ".cpp", ".h", ".c", ".hpp"}
    violations: List[str] = []
    checked = 0

    for path in _iter_trackable_text_files(ROOT):
        rel = path.relative_to(ROOT).as_posix()
        if path.suffix.lower() not in code_exts and rel != "bin/orbitscan-mcp":
            continue
        if path.name == "__init__.py" and path.stat().st_size == 0:
            continue
        checked += 1
        head = "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[:10])
        is_hardware = rel.startswith(("cad/", "docs/wiring/", "assets/calibration_mats/"))
        is_third_party_mit = rel in {"skills/agentscad-fdm-dfam/scripts/dfam.py"}
        expected = "CERN-OHL-S-2.0" if is_hardware else ("MIT" if is_third_party_mit else "AGPL-3.0-or-later")
        if "SPDX-License-Identifier:" not in head:
            violations.append(f"{rel}: missing SPDX-License-Identifier (expected {expected})")
        elif expected not in head:
            violations.append(f"{rel}: wrong SPDX-License-Identifier (expected {expected})")

    assert checked >= 30, f"Expected >=30 source files checked for SPDX, found {checked}"
    assert not violations, "SPDX header violation(s) found:\n" + "\n".join(violations[:40])
