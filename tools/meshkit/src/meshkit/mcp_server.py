# SPDX-License-Identifier: AGPL-3.0-or-later
"""`meshkit-mcp`: stdio MCP server exposing the shared meshkit tool registry.

Every tool in `meshkit.tools.TOOLS` is registered with its signature (-> input schema) and
docstring (-> description). Results are JSON objects. Paths are resolved relative to the
server's working directory, so launch it from the project root (see tools/meshkit/README.md).

Requires the optional `mcp` extra: `uv pip install -e 'tools/meshkit[mcp]'`.
"""

from __future__ import annotations

import functools
import inspect
import json
import sys
from typing import Any, get_args, get_origin


def _annotation_to_json_schema(ann: Any) -> dict[str, Any]:
    """Convert simple Python type annotations into JSON Schema for zero-dep MCP tools/list."""
    if ann is inspect._empty or ann is Any:
        return {}
    if isinstance(ann, str):
        low = ann.lower()
        if "bool" in low:
            return {"type": "boolean"}
        if "int" in low and "float" not in low:
            return {"type": "integer"}
        if "float" in low:
            return {"type": "number"}
        if "list" in low or "sequence" in low:
            return {"type": "array"}
        if "dict" in low:
            return {"type": "object"}
        return {"type": "string"}
    origin = get_origin(ann)
    if origin is list:
        args = get_args(ann)
        item_schema = _annotation_to_json_schema(args[0]) if args else {}
        return {"type": "array", "items": item_schema} if item_schema else {"type": "array"}
    if origin is dict:
        return {"type": "object"}
    if origin is not None:
        # Union / Optional (X | None)
        non_none = [a for a in get_args(ann) if a is not type(None)]
        if len(non_none) == 1:
            return _annotation_to_json_schema(non_none[0])
    if ann is bool:
        return {"type": "boolean"}
    if ann is int:
        return {"type": "integer"}
    if ann is float:
        return {"type": "number"}
    if ann is str:
        return {"type": "string"}
    return {}


def _tool_input_schema(fn: Any) -> dict[str, Any]:
    sig = inspect.signature(fn)
    props: dict[str, Any] = {}
    required: list[str] = []
    for name, param in sig.parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        schema = _annotation_to_json_schema(param.annotation)
        if param.default is not inspect._empty and param.default is not None:
            if isinstance(param.default, (str, int, float, bool, list, dict)):
                schema["default"] = param.default
        else:
            if param.default is inspect._empty:
                required.append(name)
        props[name] = schema
    out: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


def _run_stdlib_jsonrpc_stdio() -> None:
    """Zero-dependency JSON-RPC 2.0 MCP stdio fallback when optional `mcp` SDK is not installed."""
    from meshkit.tools import TOOLS, call_tool

    try:
        from importlib.metadata import version as _pkg_version

        version = _pkg_version("meshkit")
    except Exception:
        version = "0.0.0"

    tool_specs = [
        {
            "name": spec.name,
            "description": (spec.fn.__doc__ or "").strip(),
            "inputSchema": _tool_input_schema(spec.fn),
        }
        for spec in TOOLS.values()
    ]

    def _write(resp: dict[str, Any], use_cl: bool) -> None:
        raw = json.dumps(resp, default=str).encode("utf-8")
        if use_cl:
            sys.stdout.buffer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        else:
            sys.stdout.buffer.write(raw + b"\n")
        sys.stdout.buffer.flush()

    stdin = sys.stdin.buffer
    while True:
        line = stdin.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue
        use_cl = False
        if stripped.lower().startswith(b"content-length:"):
            use_cl = True
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                length = -1
            while True:
                hdr = stdin.readline()
                if not hdr or hdr.strip() == b"":
                    break
            if length < 0 or length > 50 * 1024 * 1024:
                _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid Content-Length"}}, True)
                continue
            raw_text = stdin.read(length).decode("utf-8", errors="replace")
        else:
            raw_text = stripped.decode("utf-8", errors="replace")

        try:
            msg = json.loads(raw_text)
        except json.JSONDecodeError:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, use_cl)
            continue
        if not isinstance(msg, dict):
            continue
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if req_id is None or method.startswith("notifications/"):
            continue
        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "meshkit", "version": version},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": tool_specs}
            elif method == "tools/call":
                t_name = str(params.get("name") or "")
                t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                try:
                    out = call_tool(t_name, **t_args)
                    result = {
                        "content": [{"type": "text", "text": json.dumps(out, indent=2, default=str)}],
                        "structuredContent": out,
                        "isError": False,
                    }
                except Exception as exc:
                    result = {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                        "isError": True,
                    }
            else:
                _write(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
                    use_cl,
                )
                continue
            _write({"jsonrpc": "2.0", "id": req_id, "result": result}, use_cl)
        except Exception as exc:
            _write({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)}}, use_cl)


def build_server() -> Any:
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.types import ToolAnnotations
    except ImportError:
        return None

    from meshkit.tools import TOOLS, call_tool

    try:
        from importlib.metadata import version as _pkg_version

        version = _pkg_version("meshkit")
    except Exception:  # pragma: no cover - running from a source checkout without install
        version = "0.0.0"

    server = MCPServer(
        name="meshkit",
        version=version,
        instructions=(
            "Deterministic 3D scan-to-print, photo-analysis, Bambu H2C slicing & shop-deliverables toolkit (mm units, compact JSON). "
            "Start with scan_triage + photo_sheet + print_log, ask the user what is unclear, write a part spec and run ledger_init with it. "
            "finish runs the whole chain for one part; gates given run_dir record their own verdict and file hashes. "
            "At 'finished' a fresh reviewer (never the builder) uses review_packet and review_record; then verify_bundle and handoff. "
            "Stuck after 2-3 attempts: report NEED HELP instead of grinding."
        ),
    )
    for spec in TOOLS.values():
        @functools.wraps(spec.fn)
        def _wrapped(_name: str = spec.name, **kwargs: Any) -> dict[str, Any]:
            return call_tool(_name, **kwargs)

        server.add_tool(
            _wrapped,
            name=spec.name,
            description=(spec.fn.__doc__ or "").strip(),
            annotations=ToolAnnotations(readOnlyHint=spec.read_only, destructiveHint=False, idempotentHint=True),
        )
    return server


def main() -> None:
    srv = build_server()
    if srv is None:
        _run_stdlib_jsonrpc_stdio()
        return
    srv.run("stdio")


if __name__ == "__main__":
    sys.exit(main())
