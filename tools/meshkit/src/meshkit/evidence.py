# SPDX-License-Identifier: AGPL-3.0-or-later
"""One verdict per tool result, file hashes, and atomic output replacement.

Every gate in the toolkit reports `passed` plus the reasons, split into `blocking` (fails the gate) and
`warnings` (does not). `ready_to_print`, `verified` and `ok` are older names for the same verdict and are
always set to the same value.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Iterable, Iterator, Sequence
import zipfile

VERDICT_ALIASES = ("ready_to_print", "verified", "ok")


def gate(payload: dict[str, Any]) -> bool | None:
    """The pass/fail verdict of a result, or None when the tool only reports."""
    if isinstance(payload.get("passed"), bool):
        return payload["passed"]
    found = [payload[k] for k in VERDICT_ALIASES if isinstance(payload.get(k), bool)]
    return all(found) if found else None


def set_verdict(payload: dict[str, Any], blocking: Iterable[str], warnings: Iterable[str] = ()) -> dict[str, Any]:
    """Write the one verdict into `payload`; alias keys already present are made to agree."""
    payload["blocking"] = list(blocking)
    payload["warnings"] = list(warnings)
    payload["passed"] = not payload["blocking"]
    return unify_verdict(payload)


def unify_verdict(payload: dict[str, Any]) -> dict[str, Any]:
    """Make every verdict key in a result carry the same value."""
    verdict = gate(payload)
    if verdict is not None:
        payload["passed"] = verdict
        for key in VERDICT_ALIASES:
            if isinstance(payload.get(key), bool):
                payload[key] = verdict
    return payload


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def file_record(path: str | Path) -> dict[str, Any]:
    """`{path, sha256}` for an existing file; `sha256` is None when it does not exist."""
    p = Path(path).expanduser().resolve()
    return {"path": str(p), "sha256": file_sha256(p) if p.is_file() else None}


SOURCE_MEMBER = "Metadata/meshkit_source.json"


def stamp_sources(path: str | Path, sources: Sequence[str | Path]) -> list[str]:
    """Write into a 3MF which files it was made from, including what those files were themselves made from."""
    shas: list[str] = []
    for s in sources:
        shas += [file_sha256(s), *read_sources(s)]
    shas = list(dict.fromkeys(shas))
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(SOURCE_MEMBER, json.dumps({"sources_sha256": shas}))
    return shas


def read_sources(path: str | Path) -> list[str]:
    """Hashes of the files a 3MF was made from; empty when it was not written by this toolkit."""
    if Path(path).suffix.lower() != ".3mf" or not zipfile.is_zipfile(path):
        return []
    with zipfile.ZipFile(path) as zf:
        return list(json.loads(zf.read(SOURCE_MEMBER))["sources_sha256"]) if SOURCE_MEMBER in zf.namelist() else []


def toolkit_hash() -> str:
    """Hash of the toolkit's own source and profiles: a recorded pass from older checks is not reused."""
    h = hashlib.sha256()
    root = Path(__file__).resolve().parent
    for p in sorted(root.rglob("*")):
        if p.suffix in {".py", ".json"}:
            h.update(str(p.relative_to(root)).encode() + b"\0" + p.read_bytes())
    return h.hexdigest()[:16]


_INPUT_PARAMS = {
    "path", "paths", "path_a", "path_b", "source_path", "target_path", "model_path", "ref_path", "image_path", "image_paths",
    "photo_paths", "render_paths", "in_design", "template_3mf", "mesh_paths", "plate_paths", "bare_paths", "sheet_png", "other_path",
}  # fmt: skip
_OUTPUT_PARAMS = {"save_sc", "closeup_png"}


def split_files(kwargs: dict[str, Any]) -> tuple[list[str], list[str], dict[str, Any]]:
    """Split a tool call into input files, output files and the remaining settings."""
    inputs: list[str] = []
    outputs: list[str] = []
    params: dict[str, Any] = {}
    for k, v in kwargs.items():
        if v is None or k in {"run_dir", "spec_path", "work_dir"}:
            continue
        files = [str(x) for x in (v if isinstance(v, (list, tuple)) else [v])]
        if k in _INPUT_PARAMS:
            inputs += files
        elif k in _OUTPUT_PARAMS or (k.startswith("out_") and k != "out_prefix"):
            outputs += files
        else:
            params[k] = v
    return inputs, outputs, params


def set_aside(path: str | Path) -> Path | None:
    """Rename an output that is no longer current to `<name>.stale` so nothing reads it as current."""
    p = Path(path)
    if not p.exists():
        return None
    stale = p.with_name(p.name + ".stale")
    os.replace(p, stale)
    return stale


@contextmanager
def staged_outputs(targets: Sequence[str | Path]) -> Iterator["StagedOutputs"]:
    """Build outputs in a temporary folder beside the first target and move them into place only on `commit()`.

    Without a commit (failure, exception), existing targets are renamed to `<name>.stale`: the caller asked
    for a new version, so the old file must not pass for it.
    """
    staged = StagedOutputs([Path(t) for t in targets])
    try:
        yield staged
    finally:
        staged.close()


class StagedOutputs:
    def __init__(self, targets: list[Path]) -> None:
        for t in targets:
            t.parent.mkdir(parents=True, exist_ok=True)
        base = targets[0].parent if targets else None
        self.dir = Path(tempfile.mkdtemp(prefix=".meshkit_build_", dir=base))
        # One subfolder per target keeps the real file name (exporters may write it into the file).
        self.map: dict[Path, Path] = {}
        for i, t in enumerate(targets):
            sub = self.dir / str(i)
            sub.mkdir()
            self.map[t] = sub / t.name
        self.committed = False
        self.stale: list[str] = []

    def path(self, target: str | Path) -> Path:
        return self.map[Path(target)]

    def missing(self) -> list[str]:
        return [str(t) for t, s in self.map.items() if not (s.is_file() and s.stat().st_size > 0)]

    def commit(self) -> None:
        missing = self.missing()
        if missing:
            raise RuntimeError(f"Build did not produce: {missing}")
        for target, tmp in self.map.items():
            os.replace(tmp, target)
            target.with_name(target.name + ".stale").unlink(missing_ok=True)
        self.committed = True

    def close(self) -> None:
        if not self.committed:
            self.stale = [str(s) for s in (set_aside(t) for t in self.map) if s is not None]
        shutil.rmtree(self.dir, ignore_errors=True)
