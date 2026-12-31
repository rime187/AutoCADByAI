---
name: sw-assembly-verify
description: Build 3D SolidWorks assemblies via sw_kit.assembly, verify 3D geometry, interferences, and optional 2D drawings[] contracts with cad_verify, inspect renders and interference PNGs, export AP214 STEP with StepCheck (or .SLDDRW with DrawingCheck), and finalize cleanly.
---

# SolidWorks Assembly, Verification, Render & Export (`sw-assembly-verify`)

Use this skill after all required `.SLDPRT` files exist to assemble `.SLDASM` models, run contract verification (`cad_verify`), visually review PNG renders (`cad_render`), export AP214 STEP (`cad_export`), and close the task cleanly (`cad_finalize` + `cad_session`).

## 1. Building Assemblies (`cad_run_script(kind="assembly", ...)`)

### Mode A: Rigid-Transform Assembly (`AssemblyBuilder.build_fixed` + `Xf`)
Preferred for deterministic, mate-solver-free positioning:
- `Xf` uses **millimeters** and **row-vector convention** (`ArrayData[0..2]` = local X axis, `[3..5]` = local Y, `[6..8]` = local Z, `[9..11]` = translation in meters, `[12..15]` = `[1, 0, 0, 0]`):
  - `Xf.translate(x, y, z)`
  - `Xf.dir(z_dir, x, y, z)` (maps local `+Z` to `"-Y"`, `"+X"`, etc.)
  - `Xf.frame(z_dir, y_dir, x, y, z)`
  - `Xf.rot_z(deg, x, y, z)`
- Register each component via `ab.add(part_path, xf)` (or `ab.add_xyz(...)`), then call `ab.build_fixed(out_path, props=None, close=True)`:
  - Uses `AddComponents3` (3rd arg is `CoordinateSystemNames` `""`, does not require parts pre-opened).
  - Runs mandatory `EnsureFixed` readback (`c.IsFixed()` per component, retrying individual selection + `FixComponent()` if needed).
  - Calls `ForceRebuild3(True)` (**top-level only** — never `ForceRebuild3(False)`, which stamps `NeedsRegen` onto saved parts).
  - Saves `.SLDASM` (`options=1`) and closes cleanly.

```python
import os

p = {k: v["value"] for k, v in spec["parameters"].items()}
asm_spec = spec["assemblies"][0]
out_path = os.path.join(models_dir, f"{asm_spec['id']}.SLDASM")

ab = AssemblyBuilder(sw_app)
ab.add(os.path.join(models_dir, "bracket.SLDPRT"), Xf.translate(0.0, 0.0, 0.0))
ab.add(os.path.join(models_dir, "stepped_shaft.SLDPRT"), Xf.dir("-Y", 0.0, 52.0, 42.0))
ab.build_fixed(out_path)
```

### Mode B: Mate-Based Assembly (`MateAssemblyBuilder`)
Use when explicit SolidWorks mates are required:
- Referenced parts **must be pre-opened** (`OpenDoc6`) before `AddComponent5`.
- Always activate the assembly document (`ActivateDoc3`) before `SelectByID2` and `AddMate5`.
- **CRITICAL**: `AddMate5` returns **`err == 1` (`swAddMateError_NoError == 1`, NOT `0`!)** on success. Raise on any other code.
- Call `ForceRebuild3(True)` (never `False`), save `.SLDASM`, and close assembly + opened parts.

## 2. Verification & Interference Diagnosis (`cad_verify`)

Run `cad_verify(task_id=...)` to enforce the **4th line of defense** and write `runs/<task_id>/checks/report.json` and `checks/report.md`:
- **Part checks (`cad_verify`)**: `body_count`, `volume_mm3` within `tol_pct`, `bbox_mm` spans within `tol_mm`, and unordered 1-to-1 concave cylindrical `holes[]` match (center midpoint, axis, diameter). (Orphan sketches and feature errors are enforced pre-save by `PartBuilder.validate_before_save()` and reported by `cad_inspect`.)
- **Assembly checks (`cad_verify`)**: `component_count` (unsuppressed top-level), zero `floating_components` (must be fixed or mated), `bbox_mm` spans within `tol_mm`, and `len(interferences) <= expected.max_interferences`.
- **2D Drawing checks (`cad_verify`, when `spec.json` declares `drawings[]`)**: audits each `runs/<task_id>/drawings/<id>.SLDDRW` (`view_count >= min_views`, `dimension_count >= min_dimensions`, `require_bom`, `balloon_count >= min_balloons`) plus `DrawingCheck` across declared `formats` (`slddrw`, `pdf`, `dxf`, `dwg`, `png`), recording results under `report["drawing_results"]`.
- **On interference failure**:
  1. Inspect `runs/<task_id>/checks/report.json` for colliding pairs (`name_a`, `name_b`) and `volume_mm3`.
  2. `cad_verify` automatically generates focused **interference-highlight PNGs** under `runs/<task_id>/images/interferences/` (listed in `interferences_manifest.json`). Read those PNGs visually with `read_file` to see exactly where the solids overlap.
  3. Fix the transform `Xf` or mate offset in your assembly script, re-run `cad_run_script(kind="assembly", ...)`, and re-run `cad_verify` until `passed: true`.

## 3. Multi-View Rendering & Visual Review (`cad_render`)

Call `cad_render(file="<asm_or_part>.SLDASM", views=["iso", "front", "top", "right"])`:
- `render.py` uses language-independent `swStandardViews_e` (`ShowNamedView2("", view_id)`) across SolidWorks 2021–2026 (with `GetModelViewNames()` fallback) and saves `<stem>_<view>.png` into `runs/<task_id>/images/`.
- **Always visually inspect** the rendered PNGs (`read_file`) to confirm proper orientation, flush seating, concentric bores, and absence of unexpected geometry.

## 4. AP214 STEP Export & `StepCheck` (`cad_export`)

Call `cad_export(file="<asm_or_part>.SLDASM", formats=["step"], verify_step=True)`:
- Temporarily sets `swStepAP = 214`, `swStepExportFaceEdgeProps = True`, `swStepExportAppearances = True`, reveals hidden assembly components (without saving `.SLDASM`), exports to `runs/<task_id>/exports/`, and restores user SolidWorks preferences with readback verification.
- `StepCheck` (`verify_step=True`) inspects the exported `.step` file (`ISO-10303-21` header, `MANIFOLD_SOLID_BREP > 0`, decoded `\X2\...\X0\` `PRODUCT` names matching root stem and every assembly component `stem` / `stem_config`).
- Optional `"stl"` can be passed in `formats` (e.g., `["step", "stl"]`, exporting assemblies as a single combined `.stl`).
- For **2D engineering drawings** (`.SLDDRW`, vector `.PDF`, `1:1 .DXF`/`.DWG`, `_drw.png` preview, GB BOM + `AutoBalloon5`, and `pack=true` multi-page assembly drawing packs), use `cad_drawing` (see the `sw-drawing-2d` skill), or call `cad_export(file="<stem>.SLDDRW", formats=["pdf", "dxf", "dwg", "png"])` to re-export an existing `.SLDDRW` sheet with `DrawingCheck` verification.

## 5. Finalization & Clean Shutdown (`cad_finalize` + `cad_session`)

1. Call `cad_finalize(task_id=...)` at task completion:
   - Deletes `runs/<task_id>/.scratch/` completely.
   - Closes open task documents in the dedicated SolidWorks instance and releases its working directory lock.
   - Restores any remaining user SolidWorks preferences (including STEP, `1:1` DXF, and print-capture PNG preferences).
   - Writes `runs/<task_id>/manifest.json` (indexing `models`, `drawings`, `exports`, `checks`, and `images`) and clears active task state.
2. Call `cad_session(action="shutdown")` when ending work so the dedicated SolidWorks 2021–2026 instance (`PID + start_time` verified) exits cleanly without touching any user SolidWorks window.
