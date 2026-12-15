# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unified `meshkit` command line over the shared tool registry (`meshkit.tools.TOOLS`).

    meshkit list                       # all tools, grouped
    meshkit <tool> --help              # flags generated from the tool's signature
    meshkit qa_audit part.3mf          # input paths are positional
    meshkit qa_repair part.3mf --out-path fixed.3mf   # other required args are flags
    meshkit cross_sections a.stl b.stl --out-png s.png --positions -40,0,40
    meshkit qa_audit --args-json '{"path": "part.3mf"}'

Output is always JSON on stdout. Exit code: 0 ok, 1 when the result has
`passed: false` (reasons are in `blocking`), 2 on usage or runtime error.
"""

from __future__ import annotations

import argparse
import inspect
import json
import sys
import types
import typing
from typing import Any, Union, get_args, get_origin

from meshkit.evidence import gate
from meshkit.tools import TOOLS, ToolSpec, call_tool


def _unwrap_optional(tp: Any) -> tuple[Any, bool]:
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        args = [a for a in get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return args[0], True
    return tp, False


def _parse_scalar(kind: Any, raw: str) -> Any:
    if kind is bool:
        low = raw.strip().lower()
        if low in {"1", "true", "yes", "y"}:
            return True
        if low in {"0", "false", "no", "n"}:
            return False
        raise argparse.ArgumentTypeError(f"expected a boolean, got {raw!r}")
    return kind(raw)


def _list_parser(item_kind: Any) -> Any:
    def parse(raw: str) -> Any:
        raw = raw.strip()
        if raw.startswith("["):
            return json.loads(raw)
        # "a,b,c" -> flat list; "x0,y0,z0,x1,y1,z1;..." -> nested list (for list[list[float]])
        if get_origin(item_kind) is list:
            inner = get_args(item_kind)[0]
            return [[_parse_scalar(inner, t) for t in grp.split(",") if t.strip()] for grp in raw.split(";") if grp.strip()]
        return [_parse_scalar(item_kind, t) for t in raw.split(",") if t.strip()]

    return parse


# Required parameters with these names are positional (inputs); every other required parameter
# becomes a required --flag so commands stay unambiguous (e.g. `--out-path`, `--version`).
_POSITIONAL_INPUTS = {
    "path", "paths", "path_a", "path_b", "source_path", "target_path", "model_path", "ref_path",
    "image_path", "image_paths", "run_dir", "output_dir", "packet_json",
}


# Flags a tool no longer takes, with the one line that says what to pass instead. Checked before argparse so an old
# script gets this message rather than "the following arguments are required".
_REMOVED_FLAGS = {
    "shop_deliverables": (
        {"--petg-g", "--pla-g", "--hours", "--part-only-g"},
        "shop_deliverables no longer takes --petg-g/--pla-g/--hours/--part-only-g (weights and time are read from the "
        "slice): pass --mesh-paths <part.3mf> --plate-paths <sliced plate.3mf> [--bare-paths <plate sliced without supports>].",
    ),
}


def _removed_flag_message(name: str, rest: list[str]) -> str | None:
    if name not in _REMOVED_FLAGS:
        return None
    flags, message = _REMOVED_FLAGS[name]
    given = {a.split("=", 1)[0] for a in rest if a.startswith("--")}
    if any(a.startswith("--args-json") for a in rest):
        i = next(i for i, a in enumerate(rest) if a.startswith("--args-json"))
        raw = rest[i].split("=", 1)[1] if "=" in rest[i] else (rest[i + 1] if i + 1 < len(rest) else "{}")
        try:
            given |= {_flag(k) for k in json.loads(raw)}
        except (ValueError, TypeError, AttributeError):
            pass
    return message if given & flags else None


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


def _build_tool_parser(spec: ToolSpec) -> tuple[argparse.ArgumentParser, list[str], set[str]]:
    hints = typing.get_type_hints(spec.fn)
    sig = inspect.signature(spec.fn)
    parser = argparse.ArgumentParser(
        prog=f"meshkit {spec.name}",
        description=(spec.fn.__doc__ or "").strip(),
    )
    parser.add_argument("--args-json", default=None, help="All arguments as one JSON object (overrides flags).")
    parser.add_argument("--pretty", action="store_true", default=False, help="Pretty-print JSON output (default: compact single-line).")
    positional: list[str] = []
    list_flags: set[str] = set()
    for pname, param in sig.parameters.items():
        tp, optional = _unwrap_optional(hints.get(pname, str))
        required = param.default is inspect.Parameter.empty
        if get_origin(tp) is list:
            conv = _list_parser(get_args(tp)[0])
            list_flags.add(_flag(pname))
            helptext = "comma-separated list (or JSON array)"
            if get_origin(get_args(tp)[0]) is list:
                helptext = "groups separated by ';', values by ',' (or JSON array of arrays)"
        elif tp is bool:
            conv = None
            helptext = "boolean"
        else:
            conv = tp if tp in (int, float, str) else str
            helptext = getattr(tp, "__name__", "value")
        if required and pname in _POSITIONAL_INPUTS:
            # A required list of inputs absorbs all remaining positionals (nargs="+").
            if get_origin(tp) is list and get_args(tp)[0] is str:
                parser.add_argument(pname, nargs="+", help=f"{pname} (one or more)")
            elif tp is bool:
                parser.add_argument(pname, type=lambda s: _parse_scalar(bool, s), help=f"{pname} (true/false)")
            else:
                parser.add_argument(pname, type=conv, help=f"{pname} ({helptext})")
            positional.append(pname)
            continue
        if required:
            if tp is bool:
                parser.add_argument(
                    _flag(pname), dest=pname, required=True, type=lambda s: _parse_scalar(bool, s), help="true/false (required)"
                )
            else:
                parser.add_argument(_flag(pname), dest=pname, required=True, type=conv, help=f"{helptext} (required)")
            continue
        default_txt = "none" if param.default is None else json.dumps(param.default)
        if tp is bool and not optional:
            parser.add_argument(
                _flag(pname), dest=pname, action=argparse.BooleanOptionalAction, default=param.default,
                help=f"(default: {default_txt})",
            )
        else:
            parser.add_argument(
                _flag(pname), dest=pname, type=conv, default=param.default, help=f"{helptext} (default: {default_txt})"
            )
    return parser, positional, list_flags


def _join_negative_values(argv: list[str], list_flags: set[str]) -> list[str]:
    """`--positions -40,0,40` -> `--positions=-40,0,40` (argparse would read -40,0,40 as a flag)."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in list_flags and i + 1 < len(argv) and argv[i + 1].startswith("-") and len(argv[i + 1]) > 1 and (
            argv[i + 1][1].isdigit() or argv[i + 1][1] == "."
        ):
            out.append(f"{tok}={argv[i + 1]}")
            i += 2
            continue
        out.append(tok)
        i += 1
    return out


def _print_list() -> None:
    groups: dict[str, list[ToolSpec]] = {}
    for spec in TOOLS.values():
        groups.setdefault(spec.group, []).append(spec)
    for group, specs in groups.items():
        print(f"[{group}]")
        for spec in specs:
            print(f"  {spec.name:<22} {spec.summary}")
    print("\nRun `meshkit <tool> --help` for arguments. Output is JSON.")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    pretty = False
    if "--pretty" in argv:
        pretty = True
        argv = [a for a in argv if a != "--pretty"]
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(__doc__.strip())
        print()
        _print_list()
        return 0
    if argv[0] == "list":
        if "--json" in argv:
            payload = {n: {"group": s.group, "summary": s.summary, "read_only": s.read_only} for n, s in TOOLS.items()}
            print(json.dumps(payload, indent=2) if pretty else json.dumps(payload, separators=(",", ":")))
        else:
            _print_list()
        return 0

    name = argv[0].replace("-", "_")
    if name not in TOOLS:
        print(f"meshkit: unknown tool '{argv[0]}'. Run `meshkit list`.", file=sys.stderr)
        return 2
    spec = TOOLS[name]
    rest = argv[1:]
    removed = _removed_flag_message(name, rest)
    if removed:
        print(f"meshkit {name}: {removed}", file=sys.stderr)
        return 2
    kwargs: dict[str, Any]
    json_args = [a for a in rest if a.startswith("--args-json")]
    if json_args:
        # JSON mode bypasses flag parsing entirely (required positionals included).
        i = rest.index(json_args[0])
        raw = json_args[0].split("=", 1)[1] if "=" in json_args[0] else rest[i + 1]
        kwargs = json.loads(raw)
    else:
        parser, _, list_flags = _build_tool_parser(spec)
        ns = parser.parse_args(_join_negative_values(rest, list_flags))
        kwargs = {k: v for k, v in vars(ns).items() if k not in {"args_json", "pretty"}}
    try:
        result = call_tool(name, **kwargs)
    except Exception as exc:  # report as JSON so agents can parse failures too
        err = {"tool": name, "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(err, indent=2) if pretty else json.dumps(err, separators=(",", ":")))
        return 2
    print(json.dumps(result, indent=2) if pretty else json.dumps(result, separators=(",", ":")))
    verdict = gate(result)
    return 1 if verdict is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
