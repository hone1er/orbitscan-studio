# CAD-Agnostic Adapter Setup & MCP Pairing Guide

OrbitScan Studio never locks you into a single CAD program. Combine **`orbitscan-mesh`** (`bin/orbitscan-mcp`) with **any** MCP-enabled or CLI-driven CAD engine in `backend/cad_adapters.py` or inside your external AI coding agent (`Claude Code`, `Codex`, `Gemini CLI`, `Cursor`, `Antigravity`).

---

## Universal `mcp.json` Pattern (Mesh Tools + Any CAD MCP Server)

Use `GET /api/cad-agent/mcp-config` (or click **Copy Universal `mcp.json`** in OrbitScan Studio's **Mesh → CAD** tab) to generate a ready-to-drop config for your agent, with the full paths for your computer filled in. It pairs `orbitscan-mesh` and `orbitscan-meshkit` with your chosen CAD server (`cad-<adapter>`):

```json
{
  "mcpServers": {
    "orbitscan-mesh": {
      "command": "<repo>/.venv/bin/python",
      "args": ["<repo>/bin/orbitscan-mcp"],
      "cwd": "<repo>"
    },
    "orbitscan-meshkit": {
      "command": "<repo>/.venv/bin/python",
      "args": ["-m", "meshkit.mcp_server"],
      "env": {"PYTHONPATH": "<repo>/tools/meshkit/src"},
      "cwd": "<repo>"
    },
    "cad-solidcraft": {
      "command": "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli",
      "args": ["mcp"]
    }
  }
}
```

Without the SolidCraft app, the `cad-solidcraft` entry falls back to `npx -y solidcraft-mcp`.

---

## Built-In CAD Adapters (`backend/cad_adapters.py`)

| Adapter ID | CAD Engine | Connection Mode | Primary Exports | Best For |
|---|---|---|---|---|
| `solidcraft` | **SolidCraft MCP** *(default)* | Stdio or HTTP MCP server + headless CLI | `.step`, `.3mf`, `.stl`, `.sc` | First-class native parametric MCP & headless B-Rep CAD modeling |
| `fusion360` | **Autodesk Fusion 360** | MCP bridge / local Fusion add-in HTTP endpoint | `.step`, `.stl`, `.f3d` | Engineers already working in Fusion timelines |
| `freecad` | **FreeCAD** | Headless `freecadcmd` Python script OR FreeCAD MCP | `.step`, `.stl`, `.FCStd` | 100% open-source B-rep parametric solids |
| `openscad` | **OpenSCAD** | Direct local `openscad` CLI (`shell=False`, timeout 60 s) | `.stl`, `.scad` | Fast deterministic CSG brackets, adapters & enclosures |
| `build123d` | **Build123d / CadQuery** | Local Python parametric runner | `.step`, `.stl`, `.py` | Code-first B-rep CAD with clean fillets & STEP export |
| `custom_mcp` | **Custom MCP CAD Server** | User-configured stdio command or HTTP URL | Adapter-defined | Onshape, Blender, Rhino, or custom in-house CAD MCPs |
| `custom_cli` | **Custom CLI CAD Tool** | User-configured executable + argument template | Adapter-defined | Any scriptable CAD binary or batch converter |

---

## Adapter-Specific Prompt & Workflow Notes

### 1. SolidCraft MCP & Headless CLI (`solidcraft`, v0.59.0+)
- Pair `orbitscan-mesh` + `cad-solidcraft` in `mcp.json`, or compile JSON command recipes headlessly via `backend/cad_adapters.py` (`solidcraft-cli run <script.json> --script-relative --param-check warn --quality fine --out rebuilt_cad_mm.stl --out rebuilt_cad_mm.3mf --out rebuilt_cad_mm.step --save rebuilt_cad_mm.sc`; when calling the app bundle binary `SolidCraft` directly, prepend `--cli`, whereas `solidcraft-cli` omits `--cli`).
- **Geometry Routing Rule:**
  - **Prismatic / mechanical parts** (brackets, mounts, chargers, enclosures): build sequentially from constrained sketches (`XY` on `Z = 0`), `solid.extrude`, bosses/ribs from `slice_cross_sections`, through-holes/slots from `detect_primitive_features`, and edge fillets last.
  - **Compound-curved / organic shells** (contoured covers, trim, fairings):
    - **Recipe A (lofted NURBS shell):** `file.insert_mesh` (`"name": "RefScan"`, relative path under `work_dir` such as `work/scan_canonical.stl`) → `mesh.section_stack` (`"body": "RefScan"`) → `surface.loft` (`"body_name": "ShellSurf"`) → `surface.fair` → `surface.thicken` → `solid.remove` (`"RefScan"`, `"ShellSurf"`).
    - **Recipe B (reduced analytic convert):** `file.insert_mesh` (`"name": "RefScan"`) → `mesh.reduce` (`"body": "RefScan"`) → `mesh.convert` (`"body": "RefScan"`, replaces in-place) → `solid.remove` on any remaining helper bodies.
- **4 Live-Verified SolidCraft v0.59.0 Gotchas:**
  1. Always set explicit `"name": "RefScan"` on `file.insert_mesh` and `"body": "RefScan"` on downstream `mesh.*` ops.
  2. `mesh.section_stack` names sketches `"Sec 1 of N (<offset>)"` and returns deterministic integer IDs `sketches: [4, 5, ...]` for `surface.loft`.
  3. Always call `solid.remove` for `"RefScan"` and `"ShellSurf"` before exporting so raw scan meshes or open surfaces do not leak into `.stl`/`.3mf`/`.step`.
  4. `mesh.convert` replaces in-place (always pair with `mesh.reduce` on dense scans); `--quality fine` and `--chord` are mutually exclusive — never pass both.
- **Path Containment & Draft Dry-Run:** Every `file.*` path inside `params` (and nested dicts/lists) is restricted to safe relative paths inside `work_dir` (no absolute paths, `~`, `..`, backslashes, drive prefixes, control chars, or symlink escapes). Use `describe_solidcraft_command(command_id)` to inspect live command schemas and `eval_solidcraft_draft(script_text, work_dir)` to dry-run scripts with `--results` (no mesh export).
- **MeshKit Verification & Review Flags:** Use `prefix` (not `output_prefix`) in `spec.json`, and record independent reviews with `./bin/meshkit review_record <review.json> --reviewer <name> --verdict pass --findings-json '[...]'`.

### 2. Autodesk Fusion 360 (`fusion360`)
- Run your Fusion 360 MCP bridge or local add-in endpoint and enter its URL/command in OrbitScan's **Mesh → CAD** panel.
- Prefer timeline-ordered sketches with explicit millimeter dimensions and `Combine (Cut)` / `Hole` features so the resulting `.f3d` / `.step` remains cleanly editable inside Fusion.

### 3. FreeCAD (`freecad`)
- OrbitScan auto-detects `freecadcmd` on `PATH` or `/Applications/FreeCAD.app`.
- Generate clean `Part` / `PartDesign` Python scripts that build a single solid `Shape`, check `shape.isValid()` and `shape.isClosed()`, and export both `shape.exportStep(...)` and `MeshPart.meshFromShape(..., LinearDeflection=0.05)` to `.stl`.

### 4. OpenSCAD (`openscad`)
- OrbitScan auto-detects `openscad` on `PATH` and executes safely via `subprocess.run(..., shell=False, timeout=60)` with `$fn = 64` (or `96` on precision bores).
- Always pad Boolean cuts by `±0.2 mm` to prevent coplanar z-fighting, validate `watertight == true` via `qa_printability`, and keep all dimensions parameterized at the top of the `.scad` file.

### 5. Build123d / CadQuery (`build123d`)
- Ideal for pure-Python B-rep CAD that outputs real `.step` files without opening a GUI.
- Construct a single `BuildPart()` solid anchored at `Z = 0`, verify `part.is_valid`, and call `export_step(part, ...)` + `export_stl(part, ..., tolerance=0.02)`.

### 6. Custom MCP / CLI (`custom_mcp` / `custom_cli`)
- **Local-Only Security Configuration:** For security, executable paths, custom stdio commands, and custom CLI argument templates are **never accepted over HTTP** (`POST /api/cad-agent/config` rejects executable/command fields with HTTP `400`). Configure them exclusively via local environment variables (`ORBITSCAN_CUSTOM_MCP_CMD`, `ORBITSCAN_CUSTOM_MCP_ARGS`, `ORBITSCAN_CUSTOM_CLI_CMD`, `ORBITSCAN_CUSTOM_CLI_ARGS` — see [`.env.example`](../../.env.example)) or your local `scans/_cad_agent_config.json` file (`0600` permissions), and select the adapter ID in the UI.
- Follow the exact same 6-stage loop in [`SKILL.md`](SKILL.md): inspect → slice & detect → build → `compare_cad_to_scan` → `qa_printability` → `render_comparison_views`.

---

## Security, Gemini TOS Compliance & AI Harness Boundaries

### Official Google Gemini & Antigravity ("agy") TOS Policy
- **Google Gemini (`google_gemini`):** Strictly enforces the official Gemini Developer API endpoint (`https://generativelanguage.googleapis.com/v1beta` with `x-goog-api-key`). Non-official hosts (including `aiplatform.googleapis.com`, unofficial OAuth/Cloud Code endpoints, proxy hosts, userinfo URLs, or custom ports) are rejected with HTTP `400`. Never configure browser cookies or unofficial OAuth tokens.
- **Antigravity (`agy`) — Two Supported Paths:**
  1. **Universal MCP Handoff (`external_agent`):** Export `mcp.json` (`GET /api/cad-agent/mcp-config`) + `agent_handoff.md` and connect Antigravity IDE directly to `./bin/orbitscan-mcp` over stdio alongside your chosen CAD MCP server.
  2. **T3 Code Harness (`t3_code`):** Select **T3 Code Harness** with a `provider:model` target such as `antigravity:gemini-4-neon`, `antigravity:gemini-4-carbon`, `claudeAgent:claude-opus-5-5`, or `claudeAgent:claude-sonnet-5-5`. OrbitScan probes the local `t3` CLI (`t3 --version`, `t3 thread list --project <repo> --json`, `t3 status`) and generates the positional command:
     ```bash
     t3 thread start --provider antigravity --model gemini-4-neon --title "OrbitScan CAD: <part>" --wait --json <repo_dir> "<handoff_prompt>"
     ```
     Autonomous execution of `t3 thread start` is **OFF by default** (completing safely at `handoff_ready` with `t3_command`) and runs only after you click **Allow Local Agent Runs** in Studio or set `ORBITSCAN_ALLOW_CAD_CODE_EXEC=1` (`0` blocks CAD jobs from starting it). Subprocesses receive a sanitized environment (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TMPDIR`, `T3CODE_HOME`) with all `ORBITSCAN_*`, `*_API_KEY`, `*_TOKEN`, and `*_SECRET` variables stripped. Optionally set `ORBITSCAN_T3_BIN` locally if `t3` is installed outside `PATH` / `~/.local/bin/t3`.

### Execution & Network Controls
- **Loopback / API Token Gate:** Every `POST /api/cad-agent/*` endpoint returns **HTTP `403`** unless the request comes directly from loopback (`127.0.0.1` / `::1`) OR `ORBITSCAN_API_TOKEN` is configured and authenticated.
- **Live MCP URL Probing (`cad_settings.mcp_url`):** For `mcp` and `hybrid` adapters (`solidcraft`, `fusion360`, `freecad`, `custom_mcp`), `POST /api/cad-agent/test-connection` validates `mcp_url` via `validate_outbound_url(..., allow_loopback=True)` and probes the live endpoint (`POST` JSON-RPC `initialize` with `GET` fallback) to report `cad.ok`.
- **Model-Written Python CAD & Local Agent Execution:** Executing LLM-generated Python CAD scripts (`build123d` / `CadQuery` / headless `FreeCAD`), the custom CLI adapter, or local agent CLIs (Claude Code, OpenCode, `t3 thread start`) is **OFF by default**. Clicking **Allow Local Agent Runs** in Studio or setting `ORBITSCAN_ALLOW_CAD_CODE_EXEC=1` opts in; setting it to `0` blocks CAD jobs from running local code or agents and disables the button (Test Connection checks and replies to an existing T3 thread still run). Model-written CAD scripts then run in a separate subprocess (never `exec()` in-process) with `cwd` confined to a per-job directory under `scans/<id>/cad_job/`, a stripped environment (zero `*_API_KEY` or `ORBITSCAN_*` tokens), strict timeout (`60–120 s`), and a POSIX `RLIMIT_CPU` cap.
- **OpenSCAD Sandboxing:** OpenSCAD scripts run with `shell=False`, `cwd` locked to the job directory, fixed `-o` output path, timeout, and static rejection of `import`/`include`/`use`/`surface` directives referencing absolute paths or `..` (including named `file=` arguments).
- **API Key Hygiene:** Provider keys are stored atomically (`0600`) in `scans/_cad_agent_config.json`, never returned by `GET` endpoints (only `api_key_configured` + masked `api_key_hint`), and automatically cleared if `base_url` or `ai_provider` changes so keys can never be redirected to a different host.
