# SPDX-License-Identifier: AGPL-3.0-or-later
"""`meshkit-mcp`: stdio MCP server exposing the shared meshkit tool registry.

Every tool in `meshkit.tools.TOOLS` is registered with its signature (-> input schema) and
docstring (-> description). Results are JSON objects. Paths are resolved relative to the
server's working directory, so launch it from the project root (see tools/meshkit/README.md).

Requires the optional `mcp` extra: `uv pip install -e 'tools/meshkit[mcp]'`.
"""

from __future__ import annotations

import functools
import sys
from typing import Any


def build_server() -> Any:
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.types import ToolAnnotations
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise SystemExit(
            "meshkit-mcp needs the MCP SDK (mcp>=2): install with `uv pip install -e 'tools/meshkit[mcp]'`."
        ) from exc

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
    build_server().run("stdio")


if __name__ == "__main__":
    sys.exit(main())
