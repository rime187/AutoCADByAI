---
name: sw-spec-planner
description: Break down 3D mechanical design and 2D engineering drawing requirements into a schema-valid spec.json with analytical ground truth and initialize the task via cad_spec_init before SolidWorks modeling.
---

# SolidWorks Spec Planner (`sw-spec-planner`)

Use this skill at the start of every new mechanical CAD design task. Under `sworks-mcp`, **Spec-First gating is mandatory** for task workflows: `cad_run_script` (`part`, `assembly`, `drawing`), `cad_verify`, `cad_render`, 3D `cad_export` (`step`, `stl`), and `cad_finalize` are all blocked (`SPEC_GATE_BLOCKED`) until a valid `spec.json` is registered through `cad_spec_init`. (`cad_drawing` and `.SLDDRW` `cad_inspect` / `cad_export` also support standalone Spec-free one-click 3D-to-2D conversion on existing `.SLDPRT`, `.SLDASM`, or `.STEP`/`.STP` files — see `sw-drawing-2d`.)

## Scope Boundaries

- **Included (Full 3D + 2D Engineering Loop)**: Parametric 3D part modeling (`.SLDPRT`), 3D assemblies (`.SLDASM`), geometric readback, interference & 2D drawing contract verification (`cad_verify`), multi-view PNG rendering (`cad_render`), AP214 STEP / optional single-file STL export (`cad_export` + `StepCheck`), GB/ISO/ANSI 2D engineering drawings (`.SLDDRW`, `cad_drawing`, `cad_run_script(kind="drawing")`, BOM tables & `AutoBalloon5`, `pack=true` multi-page PDF drawing packs, `1:1` DXF/DWG & PDF export with `DrawingCheck`), and direct `.STEP`/`.STP` import-to-2D drawing generation.
- **Out of Scope**: External STEP reverse-engineering / feature recognition into parametric 3D feature trees.

## Workflow

1. **Preflight (`cad_doctor`)**: If environment health has not been verified in this session, call `cad_doctor` first to confirm installed SolidWorks 2021–2026 version, Python + `pywin32`, macless TUN adapter warnings, and GBK `MAX_PATH` headroom.
2. **Decompose Requirements into Parameters & Coordinate Frame**:
   - Define a clear shared coordinate convention (units strictly `"mm"`).
   - Put every driving dimension, count, angle, and ratio into `parameters` so modeling scripts read `spec["parameters"]` directly without drifting magic numbers.
   - Keep `meta.task_id` concise (`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`) so all predicted `runs/<task_id>/models/<id>.SLDPRT`, `.SLDASM`, and `runs/<task_id>/drawings/<id>.SLDDRW` paths stay `<= 222` bytes under Windows ANSI CP936 (GBK) `MAX_PATH`.
3. **Compute Analytical Ground Truth**:
   - **`body_count`**: Expected solid body count (typically `1` for single-body machined/turned parts).
   - **`volume_mm3`**: Compute exact closed-form volume (`target`, `tol_pct` in `(0, 10]`, typically `0.1`–`0.5`%). Subtract all cut/hole volumes from gross additive volumes (e.g., `100*80*12 + 100*12*60 - 4*pi*4^2*12 - pi*10^2*12 = 161817.345658`).
   - **`bbox_mm`**: Axis-aligned bounding box **spans** (`x = xmax - xmin`, `y = ymax - ymin`, `z = zmax - zmin`, all `> 0`) and `tol_mm` (typically `0.05`).
   - **`holes[]`**: List every full-360° cylindrical through-hole with:
     - `center_mm`: `[x, y, z]` midpoint of the cylindrical hole axis in **part coordinates**.
     - `axis`: `"X"`, `"Y"`, or `"Z"`.
     - `diameter_mm`: nominal bore diameter (`> 0`).
     - `tol_mm`: position/diameter tolerance (`> 0`, typically `0.05`).
     - `through`: `true` (default).
   - **`assemblies[]`** (when assembling multiple parts): Specify `id`, `name`, `components[]` (`{ "part_id", "instance", "positioning" }`), optional `mates_summary`, and `expected`:
     - `component_count`: count of **top-level unsuppressed** components.
     - `max_interferences`: `0` for valid zero-collision assemblies.
     - `bbox_mm`: `{ "x", "y", "z", "tol_mm" }` overall assembly spans.
   - **`drawings[]`** *(optional, when 2D engineering drawing deliverables should be contract-verified by `cad_verify`)*: Specify `id` (set equal to `target_id` when using `cad_drawing`), `target_id` (referencing a declared `parts[].id` or `assemblies[].id`), `target_kind` (`"part"` or `"assembly"`), optional `sheet_size` (`"auto"` or `"A4"`..`"A0"`), optional `formats` (subset of `["slddrw", "pdf", "dxf", "dwg", "png"]`, default `["slddrw", "pdf", "dxf", "png"]`), and `expected`:
     - `min_views` (`>= 1`, typically `3` for parts/assemblies, `2`–`3` for axisymmetric shafts).
     - `min_dimensions` (`>= 0`, default `1`).
     - `require_bom` (`true` for BOM assemblies, default `false`).
     - `min_balloons` (`>= 0`, e.g. `2` for multi-part BOM assemblies, default `0`).
4. **Initialize Task (`cad_spec_init`)**:
   - Pass the completed `spec` object (or file path) to `cad_spec_init`.
   - `cad_spec_init` validates against `spec.schema.json` (Draft 2020-12), checks GBK `MAX_PATH`, creates `runs/<task_id>/{models,drawings,exports,checks,images,.scratch}`, writes `runs/<task_id>/spec.json`, and unlocks the Spec-First gate.

## `spec.json` Schema Reference (`spec.schema.json`)

Top-level object (`additionalProperties: false`):

```json
{
  "meta": {
    "task_id": "my_part_task",
    "name": "Descriptive Task Name",
    "units": "mm",
    "description": "Concise mechanical design intent.",
    "schema_version": "1.0"
  },
  "parameters": {
    "plate_w": { "value": 100.0, "unit": "mm", "purpose": "Base plate width along X" },
    "hole_d":  { "value": 8.0,   "unit": "mm", "purpose": "Mounting through-hole diameter" }
  },
  "parts": [
    {
      "id": "my_plate",
      "name": "Base Plate",
      "material": "6061-T6",
      "expected": {
        "body_count": 1,
        "volume_mm3": { "target": 119246.02, "tol_pct": 0.1 },
        "bbox_mm": { "x": 100.0, "y": 80.0, "z": 15.0, "tol_mm": 0.05 },
        "holes": [
          { "center_mm": [0.0, 0.0, 7.5], "axis": "Z", "diameter_mm": 8.0, "tol_mm": 0.05, "through": true }
        ]
      }
    }
  ],
  "assemblies": [
    {
      "id": "my_asm",
      "name": "Top Assembly",
      "components": [
        { "part_id": "my_plate", "instance": "my_plate-1", "positioning": "Fixed at origin" }
      ],
      "expected": {
        "component_count": 1,
        "max_interferences": 0,
        "bbox_mm": { "x": 100.0, "y": 80.0, "z": 15.0, "tol_mm": 0.05 }
      }
    }
  ],
  "drawings": [
    {
      "id": "my_plate",
      "target_id": "my_plate",
      "target_kind": "part",
      "sheet_size": "auto",
      "formats": ["slddrw", "pdf", "dxf", "png"],
      "expected": { "min_views": 3, "min_dimensions": 1 }
    }
  ]
}
```

## Checklist Before Calling `cad_spec_init`

- `meta.units` is `"mm"` and `meta.task_id` matches `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`.
- Every `parts[].id`, `assemblies[].id`, and optional `drawings[].id` matches `^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$`.
- Every hole `center_mm` is the axial **midpoint** (not entry face center) in part coordinates.
- No negative or zero `volume_mm3.target` or `bbox_mm` spans.
- All parts referenced by `assemblies[].components[].part_id` exist in `parts[]`.
- Every optional `drawings[]` entry's `target_id` matches a declared `parts[].id` (for `target_kind: "part"`) or `assemblies[].id` (for `target_kind: "assembly"`).
