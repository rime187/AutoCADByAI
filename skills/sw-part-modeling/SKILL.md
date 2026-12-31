---
name: sw-part-modeling
description: Write Python 3D part modeling scripts for cad_run_script(kind="part") using sw_kit.part.PartBuilder and SketchContext with SolidWorks 2021-2026 calibrations and three-line defenses.
---

# SolidWorks Part Modeling (`sw-part-modeling`)

Use this skill after `cad_spec_init` succeeds to build `.SLDPRT` models via `cad_run_script(kind="part", script=...)`.

## Execution Environment & Parameter Fidelity

- `runner.py` executes your script inside an isolated warm Python worker attached via ROT (`PID + start_time`) to the dedicated SolidWorks 2021–2026 instance.
- Pre-populated globals (also accessible via `ctx = sw_kit.runner.load_context()`):
  - `spec` (parsed `runs/<task_id>/spec.json`)
  - `task_id`, `kind`, `run_dir`, `task_dir`, `models_dir`, `drawings_dir`
  - `sw_app` (attached `SldWorks.Application`)
  - `PartBuilder`, `SketchContext`, `AssemblyBuilder`, `MateAssemblyBuilder`, `DrawingBuilder`, `Xf`, `com_safe`
- **Always read dimensions from `spec["parameters"]`**:

```python
import os
p = {k: v["value"] for k, v in spec["parameters"].items()}
```

- Save each part to `os.path.join(models_dir, f"{part_id}.SLDPRT")` where `part_id` matches `spec["parts"][i]["id"]`.
- **Stdout purity**: `runner.py` redirects `stdout` to `stderr` (`contextlib.redirect_stdout(sys.stderr)`) so `print(...)` is safe for diagnostics and will not corrupt the JSON envelope on `stdout`. Never write directly to `sys.__stdout__`.

## `PartBuilder` & `SketchContext` Calibrations (SolidWorks 2021–2026)

All `sw_kit` APIs accept **millimeters (`mm`)** and **degrees (`deg`)** (`MM = 0.001` internally).

### 1. Language-Independent Reference Planes & Coordinate Mapping
Never hardcode localized plane names (`"前视基准面"` vs `"Front Plane"`). Use `pb.plane(idx, offset_mm=0.0)` or `pb.sketch(plane_idx, offset_mm=0.0)`:
- `plane_idx = 0`: **Front / XY** (normal `+Z`). Sketch `(u, v)` maps `(X, Y) -> (X, Y)`.
- `plane_idx = 1`: **Top / XZ** (normal `+Y`). Sketch `(u, v)` maps `(X, Z) -> (X, -Z)`.
- `plane_idx = 2`: **Right / YZ** (normal `+X`). Sketch `(u, v)` maps `(Z, Y) -> (-Z, Y)`.
- `SketchContext` applies the `Top (X, Z) -> (X, -Z)` and `Right (Z, Y) -> (-Z, Y)` mapping and flips `arc()` direction when `plane_idx > 0`.
- Negative `offset_mm` automatically sets `OptionFlip` in `InsertRefPlane`.
- For planar faces, use `pb.sketch_on_face(face)` (verifies `IsPlane()`, uses `ModelToSketchTransform`).

### 2. `AddToDB = True` & Clean Sketch Exit
- `SketchContext` sets `SketchManager.AddToDB = True` during sketch creation to disable interactive snap/inferencing and auto-merge endpoints cleanly.
- Feature methods on `SketchContext` (`sk.extrude(...)`, `sk.cut(...)`, `sk.cut_thru(...)`, `sk.revolve(...)`) call `sk.finish_sketch()` internally (disabling `AddToDB`, capturing `ActiveSketch`, calling `InsertSketch(True)`, and selecting the finished sketch). Only call `sk.finish_sketch()` manually when exiting a sketch without immediately invoking a `SketchContext` feature method.

### 3. Cuts, Through-All & Multi-Body Scope
- **`sk.cut_thru(dir=0)` (`Sd = False`)**: For a two-sided through-all cut (`dir=0`), SolidWorks **silently fails** if `Sd = True` is passed with `swEndCondThroughAll`. `SketchContext.cut_thru(dir=0)` enforces `Sd = False` with `T1 = T2 = swEndCondThroughAll`. If calling COM `FeatureCut4` directly, always set `Sd = False` for two-sided through-all cuts.
- **Cut direction**: `FeatureCut4` `Flip` is opposite to boss extrusion (`Flip = False` cuts along `-normal`).
- **Multi-body scoped cut**: Pass `scope_body` to `sk.cut(...)` / `sk.cut_thru(...)` (selects target `Body2` with `Mark = 8`, `UseFeatScope = True`, `UseAutoSelect = False`), and re-acquire `Body2` references afterward.
- **Stepped shafts**: Use `sk.revolve(...)` with a closed half-profile (`centerline` + closed outline) or `PartBuilder` helpers `pb.turn_solid(...)` / `pb.turn_steps(...)`.

### 4. Three Lines of Defense Against Silent COM Failures
SolidWorks COM feature calls return `null` or no-op silently rather than throwing exceptions. `PartBuilder` / `SketchContext` enforce:
1. **Per-feature volume check**: Boss `sk.extrude` / additive `sk.revolve` must strictly increase solid volume (`v1 > v0 + 1e-3`); `sk.cut` / `sk.cut_thru` / `pb.chamfer` must strictly decrease volume (`v1 < v0 - 1e-3`).
2. **No orphan sketches**: `pb.validate_before_save()` rejects any unsuppressed `ProfileFeature` sketch with zero child features.
3. **Body count & feature error check**: `pb.save(out_path, expected_body_count=...)` checks `body_count == expected_body_count`, checks every feature `GetErrorCode2() == 0`, writes custom properties before saving, and closes the document cleanly.

## Minimal Part Script Pattern

```python
import os

p = {k: v["value"] for k, v in spec["parameters"].items()}
part_spec = next(x for x in spec["parts"] if x["id"] == "bracket")

pb = PartBuilder(sw_app)
pb.new_part()

# Base plate on Front (XY, plane_idx=0) extruded +Z
# sk.extrude() calls finish_sketch() internally
sk = pb.sketch(0)
sk.rect_center(0.0, 0.0, p["base_w"], p["base_d"])
sk.extrude(p["base_t"], dir=1, merge=True, name="base")

# Vertical wall on offset plane or face, then sk.cut(...) / sk.cut_thru(...) for holes...
# Always pass expected_body_count from spec
out_path = os.path.join(models_dir, f"{part_spec['id']}.SLDPRT")
pb.save(out_path, expected_body_count=part_spec["expected"]["body_count"])
```

## Debugging Failures (`.scratch/last_failed.py`)

- When `cad_run_script` succeeds, the temporary script in `.scratch/` is deleted immediately along with any old `last_failed.py`.
- When `cad_run_script` fails, the script is retained solely at `runs/<task_id>/.scratch/last_failed.py` and the error + traceback are returned.
- Read `runs/<task_id>/.scratch/last_failed.py`, diagnose which feature/sketch/volume check failed (e.g., plane sign flip, cut direction, unclosed profile, wrong `expected_body_count`), and re-run `cad_run_script`.
- You can inspect an existing `.SLDPRT` at any time using `cad_inspect(file="<part_id>.SLDPRT")` to check features, dimensions, body count, volume, bbox, and detected concave cylindrical holes.
