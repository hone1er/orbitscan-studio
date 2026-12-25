# SPDX-License-Identifier: AGPL-3.0-or-later
"""Linux-safe unit tests for tools/swift_engine_build.py, launchd/deploy wiring, and CI packaging."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tomllib

import yaml

from tools import swift_engine_build as seb

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_fake_engine_repo(root: Path) -> tuple[Path, Path]:
    eng = root / "swift-engine"
    src_dir = eng / "Sources" / "OrbitScanEngine"
    src_dir.mkdir(parents=True, exist_ok=True)
    (eng / "Package.swift").write_text('// swift-tools-version: 5.10\nlet name = "OrbitScanEngine"\n', encoding="utf-8")
    (src_dir / "main.swift").write_text('print("ok")\n', encoding="utf-8")

    bin_path = eng / seb.BINARY_REL
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    bin_path.write_bytes(b"#!/bin/sh\necho '{\"ok\": true, \"abi\": 1}'\n")
    bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR)

    src_hash = seb.compute_source_tree_hash(eng)
    bin_sha = seb.compute_file_sha256(bin_path)
    seb.write_build_sidecar(
        eng,
        source_hash=src_hash,
        binary_sha256=bin_sha,
        swift_version="Apple Swift version 6.0",
        abi=seb.ENGINE_ABI_VERSION,
    )
    return eng, bin_path


def test_tree_hash_detects_package_multifile_swift_and_metal_changes(tmp_path: Path) -> None:
    eng, _bin_path = _make_fake_engine_repo(tmp_path)
    h0 = seb.compute_source_tree_hash(eng)
    assert len(h0) == 64

    # 1. Editing Package.swift changes tree hash
    (eng / "Package.swift").write_text('// swift-tools-version: 5.10\nlet name = "OrbitScanEngineV2"\n', encoding="utf-8")
    h1 = seb.compute_source_tree_hash(eng)
    assert h1 != h0

    # 2. Adding a secondary .swift file changes tree hash (no main.swift blind spot)
    helper = eng / "Sources" / "OrbitScanEngine" / "MetalTSDF.swift"
    helper.write_text("struct MetalTSDF {}\n", encoding="utf-8")
    h2 = seb.compute_source_tree_hash(eng)
    assert h2 != h1

    # 3. Adding or editing a .metal shader changes tree hash
    shader = eng / "Sources" / "OrbitScanEngine" / "Shaders" / "tsdf.metal"
    shader.parent.mkdir(parents=True, exist_ok=True)
    shader.write_text("#include <metal_stdlib>\nkernel void fuse() {}\n", encoding="utf-8")
    h3 = seb.compute_source_tree_hash(eng)
    assert h3 != h2

    shader.write_text("#include <metal_stdlib>\nkernel void fuse(uint id [[thread_position_in_grid]]) {}\n", encoding="utf-8")
    h4 = seb.compute_source_tree_hash(eng)
    assert h4 != h3

    # 4. Generated ShaderSources.generated.swift must NOT perturb tree hash
    gen = seb.embed_metal_shaders(eng)
    assert gen is not None and gen.is_file()
    assert seb.compute_source_tree_hash(eng) == h4

    # 5. Symlinked .swift and .metal files are skipped by collectors
    outside_swift = tmp_path / "external.swift"
    outside_swift.write_text("let secret = 1\n", encoding="utf-8")
    outside_metal = tmp_path / "external.metal"
    outside_metal.write_text("kernel void secret() {}\n", encoding="utf-8")
    (eng / "Sources" / "OrbitScanEngine" / "link.swift").symlink_to(outside_swift)
    (eng / "Sources" / "OrbitScanEngine" / "Shaders" / "link.metal").symlink_to(outside_metal)
    assert seb.compute_source_tree_hash(eng) == h4
    assert all(p.name != "link.metal" for p in seb.collect_metal_shader_files(eng))


def test_staleness_and_sidecar_mismatch_detection(tmp_path: Path) -> None:
    eng, bin_path = _make_fake_engine_repo(tmp_path)

    # Fresh build passes
    st_ok = seb.inspect_engine_status(tmp_path)
    assert st_ok["stale"] is False
    assert st_ok["reasons"] == []

    # CLI --check-stale exits 0 when fresh
    proc_ok = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "swift_engine_build.py"), "--repo-dir", str(tmp_path), "--check-stale"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0, proc_ok.stderr

    # Source edit triggers source_hash_mismatch and --check-stale exits 1
    (eng / "Sources" / "OrbitScanEngine" / "Shaders").mkdir(parents=True, exist_ok=True)
    (eng / "Sources" / "OrbitScanEngine" / "Shaders" / "depth.metal").write_text("kernel void d() {}\n", encoding="utf-8")
    st_src = seb.inspect_engine_status(tmp_path)
    assert st_src["stale"] is True
    assert "source_hash_mismatch" in st_src["reasons"]

    proc_stale = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "swift_engine_build.py"), "--repo-dir", str(tmp_path), "--check-stale"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_stale.returncode == 1

    # Tampering binary triggers binary_hash_mismatch
    bin_path.write_bytes(b"#!/bin/sh\necho tampered\n")
    st_tamper = seb.inspect_engine_status(tmp_path)
    assert "binary_hash_mismatch" in st_tamper["reasons"]

    # ABI mismatch in sidecar triggers abi_mismatch
    seb.write_build_sidecar(
        eng,
        source_hash=seb.compute_source_tree_hash(eng),
        binary_sha256=seb.compute_file_sha256(bin_path),
        swift_version="Apple Swift version 6.0",
        abi=999,
    )
    st_abi = seb.inspect_engine_status(tmp_path)
    assert st_abi["stale"] is True
    assert "abi_mismatch" in st_abi["reasons"]

    # Missing sidecar triggers sidecar_missing
    (eng / seb.SIDECAR_REL).unlink()
    st_missing_sc = seb.inspect_engine_status(tmp_path)
    assert st_missing_sc["stale"] is True
    assert "sidecar_missing" in st_missing_sc["reasons"]

    # Symlinked binary & symlinked sidecar are flagged stale in inspect_engine_status
    outside = tmp_path / "ext_target"
    outside.write_text("{}", encoding="utf-8")
    bin_path.unlink()
    bin_path.symlink_to(outside)
    (eng / seb.SIDECAR_REL).symlink_to(outside)
    st_sym = seb.inspect_engine_status(tmp_path)
    assert st_sym["stale"] is True
    assert "binary_symlink_rejected" in st_sym["reasons"]
    assert "sidecar_symlink_rejected" in st_sym["reasons"]


def test_verify_engine_binary_enforces_symlink_containment_and_sha256(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    eng, bin_path = _make_fake_engine_repo(repo)

    # 1. Valid binary passes (both ABI v2 default and ABI v1 transition accepted)
    assert seb.ENGINE_ABI_VERSION == 2
    res_ok = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert res_ok["ok"] is True
    assert res_ok["reason"] is None
    assert res_ok["abi"] == 2
    assert res_ok["source_stale"] is False

    seb.write_build_sidecar(
        eng,
        source_hash=seb.compute_source_tree_hash(eng),
        binary_sha256=seb.compute_file_sha256(bin_path),
        swift_version="Apple Swift version 6.0",
        abi=1,
    )
    res_v1 = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert res_v1["ok"] is True
    assert res_v1["abi"] == 1

    # 2. Editing source sets source_stale=True while binary integrity itself stays ok
    (eng / "Sources" / "OrbitScanEngine" / "extra.swift").write_text("let x = 1\n", encoding="utf-8")
    res_stale = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert res_stale["ok"] is True
    assert res_stale["source_stale"] is True

    # 3. Tampered binary fails with binary_hash_mismatch
    bin_path.write_bytes(b"#!/bin/sh\necho evil\n")
    res_bad_sha = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert res_bad_sha["ok"] is False
    assert "binary_hash_mismatch" in res_bad_sha["reasons"]

    # 4. Symlinked binary fails with symlink_rejected
    outside = tmp_path / "outside_bin"
    outside.write_bytes(b"#!/bin/sh\necho outside\n")
    outside.chmod(outside.stat().st_mode | stat.S_IXUSR)
    bin_path.unlink()
    bin_path.symlink_to(outside)
    res_sym = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert res_sym["ok"] is False
    assert "symlink_rejected" in res_sym["reasons"]

    # 5. Binary outside repo_root fails with outside_repo_root
    out_sc = tmp_path / "orbitscan-engine.build.json"
    out_sc.write_text(
        json.dumps({"abi": seb.ENGINE_ABI_VERSION, "binary_sha256": seb.compute_file_sha256(outside)}),
        encoding="utf-8",
    )
    res_outside = seb.verify_engine_binary(outside, repo_root=repo, sidecar_path=out_sc)
    assert res_outside["ok"] is False
    assert "outside_repo_root" in res_outside["reasons"]

    # 6. Symlinked sidecar fails with sidecar_symlink_rejected
    bin_path.unlink()
    bin_path.write_bytes(b"#!/bin/sh\necho clean\n")
    bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR)
    sc_path = eng / seb.SIDECAR_REL
    sc_path.unlink()
    sc_path.symlink_to(out_sc)
    res_sc_sym = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert res_sc_sym["ok"] is False
    assert "sidecar_symlink_rejected" in res_sc_sym["reasons"]


def test_clt_safe_metal_shader_embedding_handles_delimiters_and_cleanup(tmp_path: Path) -> None:
    eng, _ = _make_fake_engine_repo(tmp_path)

    # No .metal files -> returns None and does not create generated file
    assert seb.embed_metal_shaders(eng) is None
    gen_path = eng / seb.GENERATED_SHADERS_REL
    assert not gen_path.exists()

    # Add two .metal files including tricky raw-string delimiter characters
    sdir = eng / "Sources" / "OrbitScanEngine" / "Shaders"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "a_fuse.metal").write_text('kernel void a() { /* """ #""" */ }\n', encoding="utf-8")
    (sdir / "b_normals.metal").write_text("kernel void b() {}\n", encoding="utf-8")

    out = seb.embed_metal_shaders(eng)
    assert out == gen_path
    content = gen_path.read_text(encoding="utf-8")
    assert "SPDX-License-Identifier: AGPL-3.0-or-later" in content
    assert "enum OrbitScanEmbeddedShaders" in content
    assert '"Sources/OrbitScanEngine/Shaders/a_fuse.metal"' in content
    assert '"Sources/OrbitScanEngine/Shaders/b_normals.metal"' in content
    assert '##"""' in content  # escalated delimiter avoids #""" collision

    # Idempotent second call preserves mtime
    mtime1 = gen_path.stat().st_mtime_ns
    seb.embed_metal_shaders(eng)
    assert gen_path.stat().st_mtime_ns == mtime1

    # Removing all .metal files removes stale generated file cleanly
    for m in sdir.glob("*.metal"):
        m.unlink()
    assert seb.embed_metal_shaders(eng) is None
    assert not gen_path.exists()


def test_parse_check_output_handles_modern_abi_legacy_and_errors() -> None:
    modern_v2 = seb.parse_check_output(
        '{"ok": true, "abi": 2, "metal": true, "device": "Apple M1", "capabilities": ["realitykit", "metal_tsdf"]}\n',
        0,
    )
    assert modern_v2["ok"] is True
    assert modern_v2["abi"] == 2
    assert modern_v2["abi_compatible"] is True
    assert modern_v2["metal"] is True
    assert "metal_tsdf" in modern_v2["capabilities"]

    modern_v1 = seb.parse_check_output('{"ok": true, "abi": 1, "metal": true}\n', 0)
    assert modern_v1["ok"] is True
    assert modern_v1["abi_compatible"] is True

    bad_abi = seb.parse_check_output('{"ok": true, "abi": 42, "metal": true}\n', 0)
    assert bad_abi["ok"] is False
    assert bad_abi["abi_compatible"] is False

    legacy = seb.parse_check_output('{"event": "check", "supported": true}\n', 0)
    assert legacy["ok"] is True
    assert legacy["abi_compatible"] is True

    failed = seb.parse_check_output('{"ok": false, "abi": 1}\n', 1)
    assert failed["ok"] is False


def test_packaging_reconciliation_launchd_and_ci_macos_job() -> None:
    # 1. pyproject.toml <-> requirements.txt reconciliation + hypermesh-apple extra
    pyp = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj_deps = pyp["project"]["dependencies"]
    opt_deps = pyp["project"]["optional-dependencies"]

    def _pkg_name(spec: str) -> str:
        return re.split(r"[<>=!~;\[\s]", spec.strip(), maxsplit=1)[0].lower().replace("_", "-")

    pyp_pkgs = {_pkg_name(d) for d in proj_deps}
    req_lines = [
        ln.strip()
        for ln in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    req_pkgs = {_pkg_name(ln) for ln in req_lines}
    assert pyp_pkgs == req_pkgs, f"pyproject/requirements drift: {pyp_pkgs ^ req_pkgs}"
    assert "coremltools" not in pyp_pkgs
    assert "mlx" not in pyp_pkgs

    hm_extra = opt_deps.get("hypermesh-apple", [])
    assert any("mlx>=0.22.0" in d and "darwin" in d and "arm64" in d for d in hm_extra)

    # 2. Shell scripts executable + bash -n + launchd plist template wiring
    launch_sh = REPO_ROOT / "tools" / "service" / "launch_studio.sh"
    assert launch_sh.is_file() and os.access(launch_sh, os.X_OK)
    for sh in (
        REPO_ROOT / "start_orbitscan.sh",
        launch_sh,
        REPO_ROOT / "tools" / "service" / "deploy_rackmac.sh",
    ):
        proc = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"bash -n failed on {sh}: {proc.stderr}"

    plist_tpl = (REPO_ROOT / "tools" / "service" / "com.orbitscan.studio.plist.template").read_text(encoding="utf-8")
    assert "tools/service/launch_studio.sh" in plist_tpl
    assert "__PYTHON_BIN__" in plist_tpl

    # 3. CI workflow has path-filtered macos-15 Swift build job and keeps Linux CI lean
    ci = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "workflow_dispatch" in (ci.get("on") or ci.get(True) or {})
    jobs = ci["jobs"]
    assert "detect-swift-changes" in jobs
    assert "macos-swift-engine" in jobs
    detect_steps = jobs["detect-swift-changes"]["steps"]
    assert detect_steps[0]["with"]["fetch-depth"] == 0
    assert "EVENT_NAME" in detect_steps[1]["env"]
    assert "BASE_SHA" in detect_steps[1]["env"]
    assert "${{" not in detect_steps[1]["run"]
    assert jobs["macos-swift-engine"]["runs-on"] == "macos-15"
    assert jobs["macos-swift-engine"]["needs"] == "detect-swift-changes"
    linux_blob = json.dumps(jobs["test-and-lint"])
    assert "hypermesh-apple" not in linux_blob
    assert "mlx" not in linux_blob


def test_swiftpm_64_release_alias_symlink_allowed_while_escapes_and_leaf_symlinks_rejected(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    eng = repo / "swift-engine"
    (eng / "Sources" / "OrbitScanEngine").mkdir(parents=True)
    (eng / "Package.swift").write_text("// swift-tools-version: 5.10\n", encoding="utf-8")
    (eng / "Sources" / "OrbitScanEngine" / "main.swift").write_text("print(\"hi\")\n", encoding="utf-8")

    # 1. Valid SwiftPM 6.4 layout: .build/release -> out/Products/Release
    real_release = eng / ".build" / "out" / "Products" / "Release"
    real_release.mkdir(parents=True)
    release_alias = eng / ".build" / "release"
    release_alias.symlink_to("out/Products/Release")

    bin_path = release_alias / "orbitscan-engine"
    (real_release / "orbitscan-engine").write_bytes(b"#!/bin/sh\necho ok\n")
    (real_release / "orbitscan-engine").chmod(0o755)

    src_hash = seb.compute_source_tree_hash(eng)
    bin_hash = seb.compute_file_sha256(bin_path)
    sidecar = seb.write_build_sidecar(
        eng,
        source_hash=src_hash,
        binary_sha256=bin_hash,
        swift_version="Swift 6.4",
        abi=seb.ENGINE_ABI_VERSION,
    )
    assert sidecar.is_file() and not sidecar.is_symlink()

    status = seb.inspect_engine_status(repo)
    assert status["stale"] is False, status
    ver = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert ver["ok"] is True, ver

    # 2. Symlinked leaf binary inside out/Products/Release is still rejected
    alt_bin = real_release / "real-bin"
    alt_bin.write_bytes(b"#!/bin/sh\necho alt\n")
    alt_bin.chmod(0o755)
    (real_release / "orbitscan-engine").unlink()
    (real_release / "orbitscan-engine").symlink_to(alt_bin)
    ver_leaf = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert ver_leaf["ok"] is False and "symlink_rejected" in ver_leaf["reasons"]

    # Restore real binary, then symlink leaf sidecar -> still rejected
    (real_release / "orbitscan-engine").unlink()
    (real_release / "orbitscan-engine").write_bytes(b"#!/bin/sh\necho ok\n")
    (real_release / "orbitscan-engine").chmod(0o755)
    real_sidecar = real_release / "alt.json"
    real_sidecar.write_text(sidecar.read_text(encoding="utf-8"), encoding="utf-8")
    (real_release / "orbitscan-engine.build.json").unlink()
    (real_release / "orbitscan-engine.build.json").symlink_to(real_sidecar)
    ver_sc = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert ver_sc["ok"] is False and "sidecar_symlink_rejected" in ver_sc["reasons"]

    # 3. .build/release pointing outside .build/ is strictly rejected
    evil_dir = tmp_path / "evil"
    evil_dir.mkdir()
    (evil_dir / "orbitscan-engine").write_bytes(b"#!/bin/sh\necho evil\n")
    (evil_dir / "orbitscan-engine").chmod(0o755)
    (evil_dir / "orbitscan-engine.build.json").write_text(real_sidecar.read_text(encoding="utf-8"), encoding="utf-8")
    release_alias.unlink()
    release_alias.symlink_to(evil_dir)
    ver_esc = seb.verify_engine_binary(bin_path, repo_root=repo)
    assert ver_esc["ok"] is False and "symlink_rejected" in ver_esc["reasons"]
