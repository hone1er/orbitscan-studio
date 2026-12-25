#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic hash-based Swift/Metal engine builder & staleness checker.

Single source of truth for `swift-engine/.build/release/orbitscan-engine` across
`start_orbitscan.sh`, `tools/service/launch_studio.sh` (launchd),
`tools/service/deploy_rackmac.sh`, `backend/server.py`, and CI.

Key invariants:
- Computes a deterministic SHA-256 tree hash over `swift-engine/Package.swift` and all
  `Sources/**/*.{swift,metal,h,c,cpp}` (excluding generated shader output), eliminating
  single-file `main.swift` mtime blind spots.
- Embeds any `.metal` shader files into `Sources/OrbitScanEngine/ShaderSources.generated.swift`
  so `orbitscan-engine` compiles cleanly on Xcode Command Line Tools-only Macs (zero
  `xcrun metal` / `.metallib` requirement) and remains a single standalone binary with
  no `.bundle` relocation hazards.
- Writes an atomic build sidecar `orbitscan-engine.build.json` (`source_hash`,
  `binary_sha256`, `swift_version`, `abi`) and verifies it on every staleness check.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

ENGINE_ABI_VERSION = 2
SUPPORTED_ENGINE_ABIS = frozenset({1, 2})
SOURCE_EXTENSIONS = (".swift", ".metal", ".h", ".c", ".cpp")
GENERATED_SHADERS_REL = Path("Sources/OrbitScanEngine/ShaderSources.generated.swift")
BINARY_REL = Path(".build/release/orbitscan-engine")
SIDECAR_REL = Path(".build/release/orbitscan-engine.build.json")
LOCK_REL = Path(".build/.orbitscan-engine.build.lock")


def engine_dir_for(repo_root: Path) -> Path:
    return repo_root / "swift-engine"


def _is_safe_regular_file(path: Path, root_dir: Path) -> bool:
    """Return True if `path` is a non-symlink regular file strictly inside `root_dir`."""
    if _has_symlink_component(path, root_dir):
        return False
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return False
    return resolved.is_file() and resolved.is_relative_to(root_dir.resolve())


def _safe_atomic_write_text(dest: Path, text: str, root_dir: Optional[Path] = None) -> None:
    """Atomically write UTF-8 text to `dest`, refusing pre-existing symlinks on dest or tmp."""
    if _has_symlink_component(dest, root_dir):
        raise OSError(f"Refusing to write through symlink: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")
    if tmp.is_symlink():
        raise OSError(f"Refusing to write through symlink temp path: {tmp}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    if dest.is_symlink():
        try:
            tmp.unlink()
        except OSError:
            pass
        raise OSError(f"Refusing to replace symlink target: {dest}")
    os.replace(tmp, dest)


def collect_engine_source_files(engine_dir: Path) -> List[Path]:
    """Return sorted non-symlink source files that define the Swift/Metal engine build."""
    files: List[Path] = []
    pkg = engine_dir / "Package.swift"
    if _is_safe_regular_file(pkg, engine_dir):
        files.append(pkg)

    sources_dir = engine_dir / "Sources"
    generated_abs = (engine_dir / GENERATED_SHADERS_REL).resolve()
    if sources_dir.is_dir() and not _has_symlink_component(sources_dir, engine_dir):
        for path in sources_dir.rglob("*"):
            if path.name.startswith("."):
                continue
            if path.suffix.lower() not in SOURCE_EXTENSIONS:
                continue
            if not _is_safe_regular_file(path, engine_dir):
                continue
            if path.resolve() == generated_abs:
                continue
            files.append(path)

    files.sort(key=lambda p: p.relative_to(engine_dir).as_posix())
    return files


def compute_source_tree_hash(engine_dir: Path) -> str:
    """Compute a deterministic SHA-256 over Package.swift and all engine source/shader files."""
    h = hashlib.sha256()
    for path in collect_engine_source_files(engine_dir):
        rel = path.relative_to(engine_dir).as_posix().encode("utf-8")
        h.update(rel)
        h.update(b"\x00")
        h.update(path.read_bytes())
        h.update(b"\x00")
    return h.hexdigest()


def compute_file_sha256(path: Path) -> str:
    """Stream SHA-256 digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _swift_raw_multiline_literal(text: str) -> str:
    """Wrap arbitrary Metal source in a Swift raw multiline string literal safely."""
    pounds = 1
    while f'"""{"#" * pounds}' in text or f'{"#" * pounds}"""' in text:
        pounds += 1
    fence = "#" * pounds
    # Preserve exact text using leading/trailing newline inside multiline literal.
    return f'{fence}"""\n{text}\n"""{fence}'


def collect_metal_shader_files(engine_dir: Path) -> List[Path]:
    """Return sorted non-symlink `.metal` shader files under `swift-engine/Sources`."""
    sources_dir = engine_dir / "Sources"
    if not sources_dir.is_dir() or _has_symlink_component(sources_dir, engine_dir):
        return []
    found = [
        p
        for p in sources_dir.rglob("*.metal")
        if not p.name.startswith(".") and _is_safe_regular_file(p, engine_dir)
    ]
    found.sort(key=lambda p: p.relative_to(engine_dir).as_posix())
    return found


def _find_xcrun_metal() -> Optional[str]:
    """Return path to Xcode's `metal` compiler if available, else None (CLT-only Macs / Linux)."""
    xcrun_bin = shutil.which("xcrun")
    if not xcrun_bin:
        return None
    try:
        proc = subprocess.run(
            [xcrun_bin, "-find", "metal"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            found = (proc.stdout or "").strip().splitlines()
            if found and found[0].strip():
                metal_path = found[0].strip()
                # Xcode 26/27 exposes a `metal` stub even when the optional
                # `MetalToolchain` component is not installed; probe `--version`
                # so we skip gracefully rather than reporting a shader syntax error.
                probe = subprocess.run(
                    [metal_path, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if probe.returncode == 0:
                    return metal_path
    except Exception:
        return None
    return None


def validate_metal_shaders_with_xcrun(
    engine_dir: Path,
    *,
    timeout_s: float = 30.0,
) -> Dict[str, Any]:
    """Optionally pre-validate `.metal` shaders via `xcrun metal` when installed.

    Gracefully skips on Linux and Xcode Command Line Tools-only Macs (where `xcrun metal`
    is absent) so CLT-only builds never break. Symlinked shaders are always skipped.
    """
    metal_files = collect_metal_shader_files(engine_dir)
    if not metal_files:
        return {"ok": True, "action": "skipped", "reason": "no_metal_shaders", "checked": []}

    metal_bin = _find_xcrun_metal()
    if not metal_bin:
        return {"ok": True, "action": "skipped", "reason": "xcrun_metal_unavailable", "checked": []}

    checked: List[str] = []
    with tempfile.TemporaryDirectory(prefix="orbitscan-metal-lint-") as tmpdir:
        for idx, mpath in enumerate(metal_files):
            rel = mpath.relative_to(engine_dir).as_posix()
            out_air = Path(tmpdir) / f"shader_{idx}.air"
            try:
                proc = subprocess.run(
                    [metal_bin, "-x", "metal", "-c", str(mpath), "-o", str(out_air)],
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return {
                    "ok": False,
                    "action": "failed",
                    "reason": f"metal_validation_timeout:{rel}",
                    "failed_shader": rel,
                    "checked": checked,
                }
            if proc.returncode != 0:
                err_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1500:]
                err_lower = err_tail.lower()
                if "missing metal toolchain" in err_lower or "downloadcomponent metaltoolchain" in err_lower:
                    return {
                        "ok": True,
                        "action": "skipped",
                        "reason": "xcrun_metal_toolchain_missing",
                        "checked": [],
                    }
                return {
                    "ok": False,
                    "action": "failed",
                    "reason": "metal_syntax_error",
                    "failed_shader": rel,
                    "stderr": err_tail,
                    "checked": checked,
                }
            checked.append(rel)

    return {"ok": True, "action": "validated", "checked": checked}


def embed_metal_shaders(engine_dir: Path) -> Optional[Path]:
    """Generate CLT-safe `ShaderSources.generated.swift` when `.metal` shaders are present.

    If no `.metal` files exist, removes any stale generated file and returns `None` so
    `swift-engine/Sources/` stays untouched until Metal shaders are added.
    """
    out_path = engine_dir / GENERATED_SHADERS_REL
    metal_files = collect_metal_shader_files(engine_dir)
    if not metal_files:
        if out_path.exists():
            out_path.unlink()
        return None

    h = hashlib.sha256()
    entries: List[str] = []
    for mpath in metal_files:
        rel = mpath.relative_to(engine_dir).as_posix()
        src = mpath.read_text(encoding="utf-8")
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(src.encode("utf-8"))
        h.update(b"\x00")
        lit = _swift_raw_multiline_literal(src)
        entries.append(f'        "{rel}": {lit},')

    shader_hash = h.hexdigest()
    body = "\n".join(
        [
            "// SPDX-License-Identifier: AGPL-3.0-or-later",
            "// AUTO-GENERATED by tools/swift_engine_build.py — do not edit manually.",
            "import Foundation",
            "",
            "enum OrbitScanEmbeddedShaders {",
            f'    static let shaderTreeSHA256: String = "{shader_hash}"',
            "    static let sources: [String: String] = [",
            *entries,
            "    ]",
            "",
            "    static func combinedSource() -> String {",
            '        sources.keys.sorted().compactMap { sources[$0] }.joined(separator: "\\n\\n")',
            "    }",
            "}",
            "",
        ]
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if _has_symlink_component(out_path, engine_dir):
        raise OSError(f"Refusing to overwrite symlinked generated shader file: {out_path}")
    if not out_path.is_file() or out_path.read_text(encoding="utf-8") != body:
        _safe_atomic_write_text(out_path, body, root_dir=engine_dir)
    return out_path


def read_build_sidecar(engine_dir: Path) -> Optional[Dict[str, Any]]:
    sidecar = engine_dir / SIDECAR_REL
    if not _is_safe_regular_file(sidecar, engine_dir):
        return None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_build_sidecar(
    engine_dir: Path,
    *,
    source_hash: str,
    binary_sha256: str,
    swift_version: str,
    abi: int = ENGINE_ABI_VERSION,
    hypermesh_metal_supported: Optional[bool] = None,
) -> Path:
    sidecar = engine_dir / SIDECAR_REL
    payload: Dict[str, Any] = {
        "abi": int(abi),
        "source_hash": source_hash,
        "binary_sha256": binary_sha256,
        "swift_version": swift_version,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if hypermesh_metal_supported is not None:
        payload["hypermesh_metal_supported"] = bool(hypermesh_metal_supported)
    _safe_atomic_write_text(sidecar, json.dumps(payload, indent=2, sort_keys=True) + "\n", root_dir=engine_dir)
    return sidecar


def detect_swift_version() -> str:
    swift_bin = shutil.which("swift")
    if not swift_bin:
        return ""
    try:
        proc = subprocess.run(
            [swift_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        first = (proc.stdout or proc.stderr or "").strip().splitlines()
        return first[0].strip() if first else ""
    except Exception:
        return ""


def parse_check_output(stdout: str, returncode: int) -> Dict[str, Any]:
    """Parse `orbitscan-engine --check` JSON or legacy output and validate ABI."""
    parsed: Optional[Dict[str, Any]] = None
    for line in reversed((stdout or "").splitlines()):
        s = line.strip()
        if not s or not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                parsed = obj
                break
        except json.JSONDecodeError:
            continue

    if parsed is None:
        return {
            "ok": returncode == 0,
            "returncode": returncode,
            "abi": None,
            "abi_compatible": returncode == 0,
            "metal": None,
            "device": None,
            "recommended_workers": None,
            "thermal_state": None,
            "hypermesh_metal_supported": None,
            "capabilities": [],
            "raw": (stdout or "").strip()[:500],
        }

    abi_val = parsed.get("abi")
    abi_int: Optional[int] = None
    if isinstance(abi_val, int) and not isinstance(abi_val, bool):
        abi_int = abi_val
    abi_ok = True if abi_int is None else (abi_int in SUPPORTED_ENGINE_ABIS)

    if "ok" in parsed:
        ok_flag = bool(parsed.get("ok"))
    elif "supported" in parsed:
        ok_flag = bool(parsed.get("supported"))
    else:
        ok_flag = returncode == 0

    caps = parsed.get("capabilities")
    if not isinstance(caps, list):
        caps = []

    metal_val = parsed.get("metal_supported") if "metal_supported" in parsed else parsed.get("metal")
    device_val = parsed.get("metal_device") if "metal_device" in parsed else parsed.get("device")
    raw_hm = parsed.get("hypermesh_metal_supported")
    hm_supported = bool(raw_hm) if isinstance(raw_hm, bool) else None

    result_ok = bool(returncode == 0 and ok_flag and abi_ok)
    return {
        "ok": result_ok,
        "returncode": returncode,
        "abi": abi_int,
        "abi_compatible": abi_ok,
        "metal": metal_val,
        "device": device_val,
        "recommended_workers": parsed.get("recommended_workers"),
        "thermal_state": parsed.get("thermal_state"),
        "hypermesh_metal_supported": hm_supported,
        "capabilities": caps,
        "payload": parsed,
    }


def _is_allowed_swiftpm_release_alias(cur: Path, leaf_path: Path) -> bool:
    """Allow SwiftPM 6.4's own `.build/release -> out/Products/Release` directory alias.

    Still rejects symlinked leaf files, symlinked `.build/`, or any symlink target
    that leaves `.build/` or does not resolve to an existing directory.
    """
    if cur == leaf_path or cur.name != "release" or cur.parent.name != ".build":
        return False
    if cur.parent.is_symlink():
        return False
    try:
        build_res = cur.parent.resolve(strict=True)
        target_res = cur.resolve(strict=True)
    except OSError:
        return False
    return target_res.is_dir() and target_res != build_res and target_res.is_relative_to(build_res)


def _has_symlink_component(path: Path, stop_at: Optional[Path] = None) -> bool:
    """Return True if `path` or any disallowed parent component below `stop_at` is a symlink."""
    if path.is_symlink():
        return True
    if stop_at is None:
        return False
    stop_res = stop_at.resolve()
    cur = path.parent
    while cur != cur.parent:
        if cur.is_symlink() and not _is_allowed_swiftpm_release_alias(cur, path):
            return True
        try:
            if cur.resolve() == stop_res:
                break
        except OSError:
            return True
        cur = cur.parent
    return False


def verify_engine_binary(
    binary_path: Path,
    repo_root: Optional[Path] = None,
    sidecar_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify `orbitscan-engine` integrity before runtime execution (never compiles).

    Intended for runtime callers such as `backend/server.py` (returning HTTP 503 on failure):
    - Rejects missing, non-executable, or symlinked binaries.
    - Enforces containment inside `repo_root` when provided.
    - Requires a non-symlink `orbitscan-engine.build.json` sidecar with matching
      `binary_sha256` (constant-time comparison) and compatible `abi`.
    """
    bin_p = Path(binary_path)
    root_res = Path(repo_root).resolve() if repo_root is not None else None
    sc_p = Path(sidecar_path) if sidecar_path is not None else bin_p.parent / SIDECAR_REL.name

    reasons: List[str] = []
    if _has_symlink_component(bin_p, root_res):
        reasons.append("symlink_rejected")
    if not bin_p.exists() or not bin_p.is_file():
        reasons.append("binary_missing")
    elif not os.access(bin_p, os.X_OK):
        reasons.append("binary_not_executable")

    resolved_bin: Optional[Path] = None
    if not reasons:
        try:
            resolved_bin = bin_p.resolve(strict=True)
        except OSError:
            reasons.append("binary_unresolvable")
        else:
            if root_res is not None and not resolved_bin.is_relative_to(root_res):
                reasons.append("outside_repo_root")

    if _has_symlink_component(sc_p, root_res):
        reasons.append("sidecar_symlink_rejected")
    elif not sc_p.is_file():
        reasons.append("sidecar_missing")
    elif root_res is not None:
        try:
            if not sc_p.resolve(strict=True).is_relative_to(root_res):
                reasons.append("sidecar_outside_repo_root")
        except OSError:
            reasons.append("sidecar_unresolvable")

    sidecar: Optional[Dict[str, Any]] = None
    if not any(r.startswith("sidecar_") for r in reasons):
        try:
            loaded = json.loads(sc_p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                sidecar = loaded
            else:
                reasons.append("sidecar_invalid_json")
        except Exception:
            reasons.append("sidecar_invalid_json")

    actual_sha: Optional[str] = None
    expected_sha: Optional[str] = None
    sidecar_abi: Optional[int] = None
    source_stale = False

    if resolved_bin is not None and not reasons:
        actual_sha = compute_file_sha256(resolved_bin)
        raw_exp = sidecar.get("binary_sha256") if sidecar else None
        expected_sha = str(raw_exp).strip().lower() if isinstance(raw_exp, str) and raw_exp.strip() else None
        if not expected_sha or not hmac.compare_digest(actual_sha, expected_sha):
            reasons.append("binary_hash_mismatch")

        raw_abi = sidecar.get("abi") if sidecar else None
        if isinstance(raw_abi, int) and not isinstance(raw_abi, bool):
            sidecar_abi = raw_abi
        if sidecar_abi not in SUPPORTED_ENGINE_ABIS:
            reasons.append("abi_mismatch")

        if root_res is not None and sidecar is not None:
            eng_dir = engine_dir_for(root_res)
            if eng_dir.is_dir():
                cur_src_hash = compute_source_tree_hash(eng_dir)
                if sidecar.get("source_hash") != cur_src_hash:
                    source_stale = True

    return {
        "ok": len(reasons) == 0,
        "reason": reasons[0] if reasons else None,
        "reasons": reasons,
        "binary_sha256": actual_sha,
        "expected_sha256": expected_sha,
        "abi": sidecar_abi,
        "source_stale": source_stale,
    }


def run_engine_check(binary_path: Path, timeout_s: float = 10.0) -> Dict[str, Any]:
    if not binary_path.is_file() or not os.access(binary_path, os.X_OK):
        return {
            "ok": False,
            "returncode": -1,
            "abi": None,
            "abi_compatible": False,
            "error": "binary_missing",
        }
    try:
        proc = subprocess.run(
            [str(binary_path), "--check"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return parse_check_output(proc.stdout or "", proc.returncode)
    except Exception as exc:
        return {
            "ok": False,
            "returncode": -1,
            "abi": None,
            "abi_compatible": False,
            "error": str(exc),
        }


def inspect_engine_status(repo_root: Path, *, run_check: bool = False) -> Dict[str, Any]:
    """Inspect whether `orbitscan-engine` matches current Swift/Metal sources."""
    engine_dir = engine_dir_for(repo_root)
    binary = engine_dir / BINARY_REL
    sidecar_path = engine_dir / SIDECAR_REL
    sources = collect_engine_source_files(engine_dir)
    metal_files = [p.relative_to(engine_dir).as_posix() for p in collect_metal_shader_files(engine_dir)]
    source_hash = compute_source_tree_hash(engine_dir) if sources else ""

    binary_symlink = _has_symlink_component(binary, engine_dir)
    sidecar_symlink = _has_symlink_component(sidecar_path, engine_dir)
    binary_exists = (not binary_symlink) and binary.is_file()
    binary_executable = binary_exists and os.access(binary, os.X_OK)
    binary_sha256 = compute_file_sha256(binary) if binary_exists else None
    sidecar = None if sidecar_symlink else read_build_sidecar(engine_dir)

    reasons: List[str] = []
    if not engine_dir.is_dir() or not sources:
        reasons.append("engine_sources_missing")
    if binary_symlink:
        reasons.append("binary_symlink_rejected")
    elif not binary_exists:
        reasons.append("binary_missing")
    elif not binary_executable:
        reasons.append("binary_not_executable")

    if sidecar_symlink:
        reasons.append("sidecar_symlink_rejected")
    elif sidecar is None:
        if binary_exists:
            reasons.append("sidecar_missing")
    else:
        if sidecar.get("source_hash") != source_hash:
            reasons.append("source_hash_mismatch")
        if binary_sha256 is not None and sidecar.get("binary_sha256") != binary_sha256:
            reasons.append("binary_hash_mismatch")
        if sidecar.get("abi") not in SUPPORTED_ENGINE_ABIS:
            reasons.append("abi_mismatch")

    check_info: Optional[Dict[str, Any]] = None
    if run_check and binary_executable:
        check_info = run_engine_check(binary)
        if not check_info.get("abi_compatible", True):
            reasons.append("check_abi_mismatch")

    hm_supported: Optional[bool] = None
    if check_info is not None and isinstance(check_info.get("hypermesh_metal_supported"), bool):
        hm_supported = check_info["hypermesh_metal_supported"]
    elif sidecar is not None and isinstance(sidecar.get("hypermesh_metal_supported"), bool):
        hm_supported = sidecar["hypermesh_metal_supported"]

    return {
        "stale": len(reasons) > 0,
        "reasons": reasons,
        "abi": ENGINE_ABI_VERSION,
        "source_hash": source_hash,
        "source_file_count": len(sources),
        "metal_files": metal_files,
        "hypermesh_metal_supported": hm_supported,
        "binary_path": binary.relative_to(repo_root).as_posix() if engine_dir.is_dir() else str(BINARY_REL),
        "sidecar_path": sidecar_path.relative_to(repo_root).as_posix() if engine_dir.is_dir() else str(SIDECAR_REL),
        "binary_exists": binary_exists,
        "binary_executable": binary_executable,
        "binary_sha256": binary_sha256,
        "sidecar": sidecar,
        "check": check_info,
    }


def ensure_engine_built(
    repo_root: Path,
    *,
    timeout_s: float = 120.0,
    force: bool = False,
) -> Dict[str, Any]:
    """Build `orbitscan-engine` if missing or stale; safe no-op on non-macOS hosts."""
    if sys.platform != "darwin":
        return {
            "ok": True,
            "action": "skipped",
            "reason": f"non_macos_platform:{sys.platform}",
        }
    swift_bin = shutil.which("swift")
    if not swift_bin:
        return {
            "ok": True,
            "action": "skipped",
            "reason": "swift_not_installed",
        }

    engine_dir = engine_dir_for(repo_root)
    if not (engine_dir / "Package.swift").is_file():
        return {
            "ok": False,
            "action": "error",
            "reason": "package_swift_missing",
        }

    lock_path = engine_dir / LOCK_REL
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if _has_symlink_component(lock_path, engine_dir):
        return {
            "ok": False,
            "action": "error",
            "reason": "lock_symlink_rejected",
        }
    lock_flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        lock_fd = os.open(lock_path, lock_flags, 0o600)
    except OSError as exc:
        return {
            "ok": False,
            "action": "error",
            "reason": f"lock_open_failed:{exc}",
        }
    lock_fh = os.fdopen(lock_fd, "w", encoding="utf-8")
    try:
        if fcntl is not None:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)

        status = inspect_engine_status(repo_root)
        if not force and not status["stale"]:
            return {
                "ok": True,
                "action": "up_to_date",
                "source_hash": status["source_hash"],
                "binary_sha256": status["binary_sha256"],
                "abi": ENGINE_ABI_VERSION,
            }

        metal_val = validate_metal_shaders_with_xcrun(engine_dir)
        if not metal_val.get("ok"):
            return {
                "ok": False,
                "action": "error",
                "reason": metal_val.get("reason", "metal_validation_failed"),
                "metal_validation": metal_val,
            }

        embed_metal_shaders(engine_dir)
        source_hash = compute_source_tree_hash(engine_dir)

        try:
            proc = subprocess.run(
                [swift_bin, "build", "-c", "release"],
                cwd=str(engine_dir),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "action": "error",
                "reason": f"swift_build_timeout_after_{timeout_s}s",
            }

        if proc.returncode != 0:
            tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-2000:]
            return {
                "ok": False,
                "action": "error",
                "reason": f"swift_build_failed_exit_{proc.returncode}",
                "output_tail": tail,
            }

        binary = engine_dir / BINARY_REL
        if not binary.is_file() or not os.access(binary, os.X_OK):
            return {
                "ok": False,
                "action": "error",
                "reason": "binary_missing_after_build",
            }

        bin_sha = compute_file_sha256(binary)
        swift_ver = detect_swift_version()
        check_meta = run_engine_check(binary)
        hm_supported = (
            check_meta.get("hypermesh_metal_supported")
            if isinstance(check_meta.get("hypermesh_metal_supported"), bool)
            else None
        )
        write_build_sidecar(
            engine_dir,
            source_hash=source_hash,
            binary_sha256=bin_sha,
            swift_version=swift_ver,
            abi=ENGINE_ABI_VERSION,
            hypermesh_metal_supported=hm_supported,
        )
        return {
            "ok": True,
            "action": "rebuilt",
            "reasons": status["reasons"],
            "source_hash": source_hash,
            "binary_sha256": bin_sha,
            "swift_version": swift_ver,
            "abi": ENGINE_ABI_VERSION,
            "hypermesh_metal_supported": hm_supported,
            "metal_validation": metal_val,
        }
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        lock_fh.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic Swift/Metal engine builder, shader embedder, and staleness checker."
    )
    parser.add_argument(
        "--repo-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to this repo root).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ensure", action="store_true", help="Rebuild orbitscan-engine if missing or stale.")
    mode.add_argument("--check-stale", action="store_true", help="Exit 0 if fresh, 1 if stale/missing.")
    mode.add_argument("--status", action="store_true", help="Print JSON status of orbitscan-engine and exit 0.")
    mode.add_argument("--embed-shaders", action="store_true", help="Generate CLT-safe embedded Metal shaders file.")

    parser.add_argument("--timeout", type=float, default=120.0, help="Build timeout in seconds for --ensure (default: 120).")
    parser.add_argument("--force", action="store_true", help="Force rebuild even if up to date (with --ensure).")
    parser.add_argument("--run-check", action="store_true", help="Also run `orbitscan-engine --check` (with --status/--check-stale).")
    args = parser.parse_args(argv)

    repo_root = args.repo_dir.resolve()

    if args.embed_shaders:
        out = embed_metal_shaders(engine_dir_for(repo_root))
        print(json.dumps({"ok": True, "generated": str(out) if out else None}))
        return 0

    if args.status:
        st = inspect_engine_status(repo_root, run_check=args.run_check)
        print(json.dumps(st, indent=2, sort_keys=True))
        return 0

    if args.check_stale:
        st = inspect_engine_status(repo_root, run_check=args.run_check)
        print(json.dumps(st, sort_keys=True))
        return 1 if st["stale"] else 0

    res = ensure_engine_built(repo_root, timeout_s=args.timeout, force=args.force)
    print(json.dumps(res, sort_keys=True))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
