# Editing a scan directly

Some parts cannot be rebuilt as parametric CAD: figures, organic shapes, broken pieces. Mesh editing changes the scan itself. You circle an area or tap a spot, say what you want, look at the preview, then keep it or undo it.

## Rules

1. **The geometry is exact, not guessed.** The circle and the tapped point come from the 3D view. The AI only picks operations and sizes from the list below. It never writes code or returns a mesh, so editing works with `ORBITSCAN_ALLOW_CAD_CODE_EXEC=0`.
2. **Simple edits need no AI.** Circle + Remove, and tap + hole size, work with no AI set up.
3. **Nothing changes until you accept the preview.** The original scan file is never modified, and every accepted edit can be undone.
4. **If the request is unclear, ask.** A missing size or place gives one question back, not a guess.
5. **Millimeters need a real size.** On a scan with no real size yet, operations with a size in mm are refused with "Set one known dimension first". Removing a circled area still works.

## Coordinates

Points and directions are in the frame of the STL file being edited: millimeters, Z up. The 3D view turns and moves the model for display, so the browser converts back before sending.

## Selection

```json
{
  "kind": "lasso",
  "polygon": [[-0.2, 0.1], [0.3, 0.1], [0.1, -0.4]],
  "view_proj": [16 numbers],
  "depth": "through"
}
```

- `polygon`: the drawn loop in normalized device coordinates, -1 to 1, Y up. 3 to 512 points, no repeated end point, must not cross itself.
- `view_proj`: projection × view × model, column-major (`THREE.Matrix4.elements`), from STL millimeters to clip space.
- `depth`: `through` takes everything behind the loop. `front` takes only the piece nearest the viewer.

```json
{ "kind": "point", "point": [12.0, 3.5, 40.0], "normal": [0, 0, 1] }
```

`normal` points out of the part.

## Operations

| `op` | Fields | Result |
| :--- | :--- | :--- |
| `remove_region` | `selection` (lasso) | Cuts away what the loop covers |
| `cut_plane` | `point`, `normal` | Keeps the side `normal` points to, with a flat closed face |
| `hole` | `point`, `direction` (into the part), `diameter_mm`, `depth_mm` (`null` = all the way through) | Round hole |
| `add_shape` | `shape` (`cylinder` or `box`), `point`, `direction` (away from the part), `size_mm` (`[diameter, height]` or `[x, y, height]`), optional `embed_mm` (default 1) | Adds a solid joined to the part |
| `smooth_region` | `selection` (lasso), `strength` 0 to 1 | Evens out a rough patch |

At most 10 operations in one edit.

## Python (`backend/mesh_edit.py`)

```python
validate_operations(raw: object) -> list[dict]           # raises MeshEditError with a message for the user
describe_selection(stl: Path, selection: dict) -> dict   # facts for the AI: size, center, average normal, flat or not, fitted plane
apply_operations(src: Path, dst: Path, operations: list[dict]) -> dict   # raises MeshEditError; writes dst only on success
```

`describe_selection` returns `size_mm` `[x, y, z]`, `center` `[x, y, z]` (a point on the surface), `normal` `[x, y, z]` (average, pointing out), `is_flat`, and `plane` (`{"point", "normal"}`, or `null` when no plane fits).

`apply_operations` returns `dimensions_before_mm`, `dimensions_after_mm`, `volume_removed_cm3`, `volume_added_cm3`, `pieces_dropped`, `is_watertight` and `warnings`.

## HTTP

All changes need the same access check as the CAD agent's changes.

| Request | Body | Answer |
| :--- | :--- | :--- |
| `GET /api/sessions/{id}/mesh-edit` | | State |
| `POST /api/sessions/{id}/mesh-edit/preview` | `base_version`, and either `operations`, or `instructions` with optional `selections`, `image_png_base64` and `reply_to` | `202` + state with `pending` |
| `POST /api/sessions/{id}/mesh-edit/accept` | `edit_id` | State |
| `POST /api/sessions/{id}/mesh-edit/discard` | `edit_id` | State |
| `POST /api/sessions/{id}/mesh-edit/undo` | | State |

Every `POST` needs `Content-Type: application/json`, including `undo`, which takes no fields.

To answer a question, send `preview` again with `reply_to` set to the `edit_id` and the answer in `instructions`. The server keeps the earlier request, selections and picture.

State:

```json
{
  "version": 2,
  "seq": 14,
  "model_url": "/api/sessions/ID/artifacts/edited_part_mm.stl",
  "previous_model_url": null,
  "notice": null,
  "has_real_size": true,
  "can_undo": true,
  "history": [{ "version": 1, "summary": "Removed the circled area" }],
  "pending": {
    "edit_id": "e_1a2b",
    "status": "planning | working | ready | question | failed",
    "summary": "12 mm hole, all the way through",
    "question": null,
    "error": null,
    "operations": [],
    "preview_url": "/api/sessions/ID/mesh-edit/preview/e_1a2b.stl",
    "report": {}
  }
}
```

- `seq` is a whole number that goes up on every change of this object, and survives a restart. Answers and WebSocket messages can arrive out of order, so a client drops anything older than what it shows.
- `version` goes up on every change to the model, including undo, rescale and rebuild, and never goes back. `history[].version` is the number that edit was given.
- When the scan is rebuilt, replaced or stitched, earlier edits no longer fit it. The new scan becomes the model, the edited one stays at `previous_model_url`, and `notice` says so.

Every change of state is also broadcast on the session WebSocket as `{"type": "mesh_edit_updated", "mesh_edit": STATE}`. A `base_version` that is no longer current gives `409`.

The accepted model is `output/edited_part_mm.stl`. Printing, extensions and the CAD agent use it in place of the scan it was made from. If a project also has a rebuilt CAD model, the newer of the two is used.

Rescaling scales the edited part, its undo steps and the stored operations. CAD Cleanup on an edited part is one more edit that can be undone.

## Plain words

The AI answers with operations, sizes and references such as `"at": "S1"` (the first selection) or `"bottom"`, never with coordinates. The server fills in the real points and then checks the result. This needs a provider Studio calls directly (Gemini, OpenAI, Claude API, Ollama and so on). Circle and tap edits work without one.
