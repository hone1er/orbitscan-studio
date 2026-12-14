# CAD-Agnostic Adapter Setup & MCP Pairing Guide

OrbitScan Studio never locks you into a single CAD program. Combine **`orbitscan-mesh`** (`bin/orbitscan-mcp`) with **any** MCP-enabled or CLI-driven CAD engine in `backend/cad_adapters.py` or inside your external AI coding agent (`Claude Code`, `Codex`, `Gemini CLI`, `Cursor`, `Antigravity`).

---

## Universal `mcp.json` Pattern (Mesh Tools + Any CAD MCP Server)

Use `GET /api/cad-agent/mcp-config` (or click **Copy Universal `mcp.json`** in OrbitScan Studio's **Mesh → CAD** tab) to generate a ready-to-drop config for your agent. The standard structure pairs `orbitscan-mesh` with your chosen CAD MCP server:

```json
{
  "mcpServers": {
    "orbitscan-mesh": {
      "command": "./bin/orbitscan-mcp",
      "args": []
    },
    "solidcraft": {
      "command": "solidcraft-mcp",
      "args": []
    }
  }
}
```

---

## Built-In CAD Adapters (`backend/cad_adapters.py`)

| Adapter ID | CAD Engine | Connection Mode | Primary Exports | Best For |
|---|---|---|---|---|
| `solidcraft` | **SolidCraft MCP** *(default)* | Stdio or HTTP MCP server | `.step`, `.stl` | First-class native parametric MCP CAD modeling |
| `fusion360` | **Autodesk Fusion 360** | MCP bridge / local Fusion add-in HTTP endpoint | `.step`, `.stl`, `.f3d` | Engineers already working in Fusion timelines |
| `freecad` | **FreeCAD** | Headless `freecadcmd` Python script OR FreeCAD MCP | `.step`, `.stl`, `.FCStd` | 100% open-source B-rep parametric solids |
| `openscad` | **OpenSCAD** | Direct local `openscad` CLI (`shell=False`, timeout 60 s) | `.stl`, `.scad` | Fast deterministic CSG brackets, adapters & enclosures |
| `build123d` | **Build123d / CadQuery** | Local Python parametric runner | `.step`, `.stl`, `.py` | Code-first B-rep CAD with clean fillets & STEP export |
| `custom_mcp` | **Custom MCP CAD Server** | User-configured stdio command or HTTP URL | Adapter-defined | Onshape, Blender, Rhino, or custom in-house CAD MCPs |
| `custom_cli` | **Custom CLI CAD Tool** | User-configured executable + argument template | Adapter-defined | Any scriptable CAD binary or batch converter |

---

## Adapter-Specific Prompt & Workflow Notes

### 1. SolidCraft MCP (`solidcraft`)
- Pair `orbitscan-mesh` + `solidcraft` in `mcp.json`.
- Build features sequentially: base sketch on `XY` (`Z = 0`), extrude primary body, add bosses/ribs from `slice_cross_sections` offsets, cut through-holes/counterbores from `detect_primitive_features`, apply edge fillets last, export both `.step` and `.stl`, then verify via `compare_cad_to_scan`.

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

## Security & Execution Boundaries

- **Loopback / API Token Gate:** Mutating endpoints (`POST /api/cad-agent/config`, `/run`, `/test-connection`, `/analyze/{scan_id}`) return **HTTP `403`** unless the request comes directly from loopback (`127.0.0.1` / `::1`) OR `ORBITSCAN_API_TOKEN` is configured and authenticated.
- **Model-Written Python CAD Execution (`ORBITSCAN_ALLOW_CAD_CODE_EXEC=1`):** Executing LLM-generated Python CAD scripts (`build123d` / `CadQuery` / headless `FreeCAD`) is **OFF by default**. Enabling `ORBITSCAN_ALLOW_CAD_CODE_EXEC=1` explicitly opts in to executing model-written code inside an isolated subprocess (never `exec()` in-process) with `cwd` confined to a per-job directory under `scans/<id>/cad_job/`, a stripped environment (zero `*_API_KEY` or `ORBITSCAN_*` tokens), strict timeout (`60–120 s`), and a POSIX `RLIMIT_CPU` cap.
- **OpenSCAD Sandboxing:** OpenSCAD scripts run with `shell=False`, `cwd` locked to the job directory, fixed `-o` output path, timeout, and static rejection of `import`/`include`/`use`/`surface` directives referencing absolute paths or `..` (including named `file=` arguments).
- **API Key Hygiene:** Provider keys are stored atomically (`0600`) in `scans/_cad_agent_config.json`, never returned by `GET` endpoints (only `api_key_configured` + masked `api_key_hint`), and automatically cleared if `base_url` or `ai_provider` changes so keys can never be redirected to a different host.
