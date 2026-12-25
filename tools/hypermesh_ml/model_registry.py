# SPDX-License-Identifier: AGPL-3.0-or-later
"""AGPL-3.0-safe local ML model registry, license guard, and symlink-safe cache resolver.

Security & Licensing Invariants:
- Strict permissive license allowlist (``Apache-2.0``, ``MIT``, ``BSD-2-Clause``,
  ``BSD-3-Clause``, ``ISC``, ``MPL-2.0``).
- Hard-rejects Non-Commercial / research-only weights (``VGGT-1B``, ``DUSt3R``,
  ``MASt3R``, ``SuperPoint``, Inria ``2DGS``/``3DGS``/``GoF``, or any ``CC-BY-NC`` /
  non-commercial license string).
- Zero automatic downloads — local artifacts only.
- Refuses unpinned SHA-256 verification (placeholder / ``None`` digests fail closed).
- Rejects symlinks BEFORE ``.resolve()`` on cache root, intermediate directories,
  target bundle/file, and any nested file inside a ``.mlpackage`` directory.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import os
from pathlib import Path
import re
import sys
from typing import Dict, List, Optional, Tuple

ALLOWED_LICENSES = frozenset({
    "Apache-2.0",
    "MIT",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "MPL-2.0",
})

# Explicitly banned Non-Commercial / Research-Only models incompatible with AGPL-3.0
BANNED_NON_COMMERCIAL_MODELS: Dict[str, str] = {
    "vggt": "Meta VGGT-1B weights carry a Non-Commercial Research License (incompatible with AGPL-3.0).",
    "vggt-1b": "Meta VGGT-1B weights carry a Non-Commercial Research License (incompatible with AGPL-3.0).",
    "dust3r": "Naver DUSt3R weights are CC-BY-NC-SA 4.0 Non-Commercial (incompatible with AGPL-3.0).",
    "mast3r": "Naver MASt3R weights are CC-BY-NC-SA 4.0 Non-Commercial (incompatible with AGPL-3.0).",
    "superpoint": "Magic Leap SuperPoint weights carry a Non-Commercial License (incompatible with AGPL-3.0).",
    "2dgs": "Original Inria 2DGS carries the Inria Non-Commercial Research License (incompatible with AGPL-3.0).",
    "3dgs": "Original Inria 3DGS carries the Inria Non-Commercial Research License (incompatible with AGPL-3.0).",
    "gof": "Original Inria GoF carries a Non-Commercial Research License (incompatible with AGPL-3.0).",
    "inria-3dgs": "Original Inria 3DGS carries the Inria Non-Commercial Research License (incompatible with AGPL-3.0).",
}

_SAFE_MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_NC_LICENSE_RE = re.compile(
    r"(non[\s_-]*commercial|cc[\s_-]*by[\s_-]*nc|research[\s_-]*only|inria|magic[\s_-]*leap|proprietary|all[\s_-]*rights[\s_-]*reserved)",
    re.IGNORECASE,
)


class LicensePolicyError(ValueError):
    """Raised when a model or license violates OrbitScan's AGPL-3.0-compatible license policy."""


class UnpinnedModelError(ValueError):
    """Raised when attempting to verify/install a model without a valid pinned 64-hex SHA-256 digest."""


class DigestMismatchError(ValueError):
    """Raised when a local model artifact's computed SHA-256 does not match its pinned digest."""


class UnsafeCachePathError(ValueError):
    """Raised when a model cache path uses symlinks, traversal, or escapes the cache root."""


@dataclass(frozen=True)
class ModelSpec:
    """Declarative metadata for a local Apple Silicon CoreML / Metal model candidate."""

    model_id: str
    display_name: str
    role: str
    license_spdx: str
    artifact_filename: str
    precision: str = "FP16"
    default_input_hw: Tuple[int, int] = (480, 640)
    sha256: Optional[str] = None
    upstream_repo: str = ""
    notes: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "model_id": self.model_id,
            "display_name": self.display_name,
            "role": self.role,
            "license_spdx": self.license_spdx,
            "artifact_filename": self.artifact_filename,
            "precision": self.precision,
            "default_input_hw": list(self.default_input_hw),
            "sha256": self.sha256,
            "sha256_pinned": bool(self.sha256 and _SHA256_HEX_RE.fullmatch(self.sha256.lower())),
            "upstream_repo": self.upstream_repo,
            "notes": self.notes,
        }


def validate_license_allowed(model_id: str, license_spdx: str) -> str:
    """Validate that ``model_id`` is not banned and ``license_spdx`` is in ``ALLOWED_LICENSES``."""
    clean_id = str(model_id or "").strip().lower()
    if clean_id in BANNED_NON_COMMERCIAL_MODELS:
        raise LicensePolicyError(
            f"Model '{clean_id}' is explicitly blocked: {BANNED_NON_COMMERCIAL_MODELS[clean_id]}"
        )
    # Also catch prefixed/suffixed variants like "meta-vggt-1b" or "naver_mast3r_vit"
    for banned_key, reason in BANNED_NON_COMMERCIAL_MODELS.items():
        if banned_key in clean_id:
            raise LicensePolicyError(f"Model '{clean_id}' matches blocked non-commercial model '{banned_key}': {reason}")

    lic = str(license_spdx or "").strip()
    if not lic:
        raise LicensePolicyError(f"Model '{clean_id}' is missing an explicit SPDX license identifier.")
    if _NC_LICENSE_RE.search(lic):
        raise LicensePolicyError(
            f"Model '{clean_id}' license '{lic}' is Non-Commercial / Research-Only and forbidden under AGPL-3.0."
        )
    if lic not in ALLOWED_LICENSES:
        raise LicensePolicyError(
            f"Model '{clean_id}' license '{lic}' is not in the AGPL-3.0-compatible allowlist: "
            f"{', '.join(sorted(ALLOWED_LICENSES))}."
        )
    return lic


def _validate_model_id_syntax(model_id: str) -> str:
    clean_id = str(model_id or "").strip().lower()
    if not clean_id or ".." in clean_id or "/" in clean_id or "\\" in clean_id or not _SAFE_MODEL_ID_RE.fullmatch(clean_id):
        raise UnsafeCachePathError(f"Invalid model_id '{model_id}'")
    return clean_id


def _validate_artifact_filename(filename: str) -> str:
    clean = str(filename or "").strip()
    if (
        not clean
        or ".." in clean
        or "/" in clean
        or "\\" in clean
        or "\x00" in clean
        or clean.startswith(".")
    ):
        raise UnsafeCachePathError(f"Invalid artifact_filename '{filename}'")
    return clean


# Pre-registered AGPL-3.0-compatible Wave 2 CoreML candidate models (zero auto-download;
# sha256 stays None until exact converted CoreML FP16 artifact digests are pinned).
_DEFAULT_MODEL_SPECS: Tuple[ModelSpec, ...] = (
    ModelSpec(
        model_id="xfeat",
        display_name="XFeat (CoreML FP16)",
        role="sparse_feature_extractor",
        license_spdx="Apache-2.0",
        artifact_filename="xfeat_fp16.mlpackage",
        precision="FP16",
        default_input_hw=(960, 1280),
        sha256=None,
        upstream_repo="verlab/accelerated_features",
        notes="Lightweight 0.7M-param learned keypoint extractor for matte/glossy black plastic.",
    ),
    ModelSpec(
        model_id="lightglue",
        display_name="LightGlue (CoreML FP16)",
        role="sparse_feature_matcher",
        license_spdx="Apache-2.0",
        artifact_filename="lightglue_xfeat_fp16.mlpackage",
        precision="FP16",
        default_input_hw=(1024, 64),
        sha256=None,
        upstream_repo="cvg/LightGlue",
        notes="Rig-neighbor sparse feature matcher paired with XFeat for <0.05 mm bundle adjustment.",
    ),
    ModelSpec(
        model_id="dsine",
        display_name="DSINE Surface Normals (CoreML FP16)",
        role="selective_normal_prior",
        license_spdx="MIT",
        artifact_filename="dsine_fp16.mlpackage",
        precision="FP16",
        default_input_hw=(480, 640),
        sha256=None,
        upstream_repo="baegwangbin/DSINE",
        notes="Selective normal prior strictly for low-confidence glossy/black patches; never overrides 4-LED PS.",
    ),
    ModelSpec(
        model_id="birefnet-lite",
        display_name="BiRefNet-Lite Matting (CoreML FP16)",
        role="foreground_matting_fallback",
        license_spdx="MIT",
        artifact_filename="birefnet_lite_fp16.mlpackage",
        precision="FP16",
        default_input_hw=(512, 512),
        sha256=None,
        upstream_repo="ZhengPeng7/BiRefNet",
        notes="Optional foreground matting fallback when Apple Vision mask confidence is soft on dark/thin parts.",
    ),
)

_REGISTRY: Dict[str, ModelSpec] = {}


def register_model_spec(spec: ModelSpec, *, registry: Optional[Dict[str, ModelSpec]] = None) -> ModelSpec:
    """Validate license & filename safety and register a model spec."""
    clean_id = _validate_model_id_syntax(spec.model_id)
    validate_license_allowed(clean_id, spec.license_spdx)
    clean_fname = _validate_artifact_filename(spec.artifact_filename)
    if spec.sha256 is not None:
        digest = str(spec.sha256).strip().lower()
        if not _SHA256_HEX_RE.fullmatch(digest):
            raise UnpinnedModelError(f"Invalid SHA-256 format for model '{clean_id}': expected 64 lowercase hex chars")
    else:
        digest = None

    normalized = ModelSpec(
        model_id=clean_id,
        display_name=spec.display_name,
        role=spec.role,
        license_spdx=spec.license_spdx,
        artifact_filename=clean_fname,
        precision=spec.precision,
        default_input_hw=spec.default_input_hw,
        sha256=digest,
        upstream_repo=spec.upstream_repo,
        notes=spec.notes,
    )
    target = _REGISTRY if registry is None else registry
    target[clean_id] = normalized
    return normalized


for _spec in _DEFAULT_MODEL_SPECS:
    register_model_spec(_spec)


def get_model_spec(model_id: str) -> ModelSpec:
    """Look up a registered model spec, explicitly raising ``LicensePolicyError`` for banned NC models."""
    clean_id = _validate_model_id_syntax(model_id)
    if clean_id in BANNED_NON_COMMERCIAL_MODELS:
        raise LicensePolicyError(
            f"Model '{clean_id}' is explicitly blocked: {BANNED_NON_COMMERCIAL_MODELS[clean_id]}"
        )
    for banned_key, reason in BANNED_NON_COMMERCIAL_MODELS.items():
        if banned_key in clean_id:
            raise LicensePolicyError(f"Model '{clean_id}' matches blocked non-commercial model '{banned_key}': {reason}")
    spec = _REGISTRY.get(clean_id)
    if spec is None:
        raise KeyError(f"Unknown HyperMesh model '{clean_id}'. Registered: {', '.join(sorted(_REGISTRY))}")
    return spec


def list_registered_models() -> List[ModelSpec]:
    """Return all registered AGPL-3.0-compatible model specs in deterministic order."""
    return [_REGISTRY[k] for k in sorted(_REGISTRY)]


def _check_no_symlink_components(path: Path, *, stop_at: Optional[Path] = None) -> None:
    """Reject symlinks on ``path`` and every parent component down to ``stop_at`` BEFORE ``.resolve()``."""
    cur = path
    stop_str = str(stop_at) if stop_at is not None else None
    while True:
        if cur.is_symlink():
            raise UnsafeCachePathError(f"Refusing symlink in model cache path: {cur.name}")
        if stop_str is not None and str(cur) == stop_str:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def resolve_cache_root(models_dir: Optional[Path] = None) -> Path:
    """Resolve the local model cache directory safely without following symlinks on the root."""
    if models_dir is not None:
        raw_root = Path(models_dir).expanduser()
    else:
        env_dir = os.environ.get("ORBITSCAN_MODELS_DIR", "").strip()
        if env_dir:
            raw_root = Path(env_dir).expanduser()
        elif sys.platform == "darwin":
            raw_root = Path.home() / "Library" / "Caches" / "orbitscan-studio" / "models"
        else:
            xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
            base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
            raw_root = base / "orbitscan-studio" / "models"

    if raw_root.is_symlink():
        raise UnsafeCachePathError("Refusing symlinked model cache root directory")
    return raw_root.resolve()


def resolve_model_cache_path(
    model_id: str,
    *,
    models_dir: Optional[Path] = None,
) -> Path:
    """Resolve the expected local path for ``model_id`` under the cache root (symlink-safe, zero download)."""
    spec = get_model_spec(model_id)
    root = resolve_cache_root(models_dir)
    model_subdir_raw = root / spec.model_id
    artifact_raw = model_subdir_raw / spec.artifact_filename

    # Reject symlinks BEFORE calling .resolve()
    _check_no_symlink_components(artifact_raw, stop_at=root)

    resolved_artifact = artifact_raw.resolve()
    if not resolved_artifact.is_relative_to(root):
        raise UnsafeCachePathError(f"Resolved model path escapes cache root for '{spec.model_id}'")
    return resolved_artifact


def compute_artifact_sha256(artifact_path: Path) -> str:
    """Compute a deterministic SHA-256 hex digest for a local file or ``.mlpackage`` directory bundle.

    Refuses symlinks on ``artifact_path`` and on any nested file/directory inside a bundle.
    """
    raw_path = Path(artifact_path)
    if raw_path.is_symlink():
        raise UnsafeCachePathError(f"Refusing symlinked model artifact: {raw_path.name}")
    if not raw_path.exists():
        raise FileNotFoundError(f"Model artifact not found: {raw_path.name}")

    hasher = hashlib.sha256()
    if raw_path.is_file():
        with raw_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()

    if raw_path.is_dir():
        root_resolved = raw_path.resolve()
        rel_files: List[Tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(raw_path, followlinks=False):
            dp = Path(dirpath)
            dirnames.sort()
            for dname in dirnames:
                cand_d = dp / dname
                if cand_d.is_symlink():
                    raise UnsafeCachePathError(f"Refusing symlinked directory inside model bundle: {dname}")
            for fname in sorted(filenames):
                cand_f = dp / fname
                if cand_f.is_symlink():
                    raise UnsafeCachePathError(f"Refusing symlinked file inside model bundle: {fname}")
                resolved_f = cand_f.resolve()
                if not resolved_f.is_relative_to(root_resolved):
                    raise UnsafeCachePathError(f"Model bundle file escapes root: {fname}")
                rel = resolved_f.relative_to(root_resolved).as_posix()
                rel_files.append((rel, resolved_f))
        rel_files.sort(key=lambda item: item[0])
        for rel_posix, fpath in rel_files:
            hasher.update(rel_posix.encode("utf-8") + b"\x00")
            with fpath.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    hasher.update(chunk)
            hasher.update(b"\x00")
        return hasher.hexdigest()

    raise UnsafeCachePathError(f"Unsupported model artifact type: {raw_path.name}")


def verify_model_artifact_sha256(
    artifact_path: Path,
    expected_sha256: Optional[str],
    *,
    model_id: str = "",
) -> str:
    """Verify a local model artifact against a pinned 64-hex SHA-256 digest.

    Fails closed (``UnpinnedModelError``) whenever ``expected_sha256`` is ``None``,
    empty, or not a valid 64-character lowercase hex digest.
    """
    label = model_id or Path(artifact_path).name
    clean_expected = str(expected_sha256 or "").strip().lower()
    if not _SHA256_HEX_RE.fullmatch(clean_expected):
        raise UnpinnedModelError(
            f"Refusing unpinned model '{label}': a valid 64-hex SHA-256 digest is required before loading or downloading."
        )
    actual = compute_artifact_sha256(artifact_path)
    if not hmac.compare_digest(actual, clean_expected):
        raise DigestMismatchError(
            f"SHA-256 mismatch for model '{label}': expected {clean_expected[:16]}…, got {actual[:16]}…."
        )
    return actual


__all__ = [
    "ALLOWED_LICENSES",
    "BANNED_NON_COMMERCIAL_MODELS",
    "DigestMismatchError",
    "LicensePolicyError",
    "ModelSpec",
    "UnpinnedModelError",
    "UnsafeCachePathError",
    "compute_artifact_sha256",
    "get_model_spec",
    "list_registered_models",
    "register_model_spec",
    "resolve_cache_root",
    "resolve_model_cache_path",
    "validate_license_allowed",
    "verify_model_artifact_sha256",
]
