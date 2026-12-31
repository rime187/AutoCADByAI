---
name: sw-drawing-2d
description: Generate GB/ISO/ANSI 2D engineering drawings (.SLDDRW, PDF, 1:1 DXF/DWG, PNG, multi-page assembly drawing packs) from SolidWorks parts, assemblies, or STEP files via cad_drawing and DrawingBuilder.
---

# SolidWorks 2D Engineering Drawings (`sw-drawing-2d`)

Use this skill to convert 3D mechanical models (`.SLDPRT`, `.SLDASM`, or external `.STEP`/`.STP`) into production-ready 2D engineering drawings (`.SLDDRW` + `.PDF` + `1:1 .DXF` + `.PNG` preview, optional `.DWG`), complete with orthographic/section/detail views, centerlines, dimensions, aligned assembly balloons, GB BOM tables, and multi-page PDF drawing booklets.

## 1. Dual-Mode Workflow

`cad_drawing` supports two operating modes while always enforcing Win32 `LockFileEx` session locking and ANSI CP936 (GBK) `MAX_PATH` (`< 260` bytes) protection:

### Mode A: Spec-Linked Task Drawing (`runs/<task_id>/`)
Inside an active `cad_spec_init` task, generate drawings directly from task models:
- Single part or assembly:
  `cad_drawing(file="bracket.SLDPRT", task_id="<task_id>")`
- Batch all task targets:
  `cad_drawing(file="all", task_id="<task_id>")`
- Outputs are written to `runs/<task_id>/drawings/<stem>.SLDDRW`, `runs/<task_id>/exports/<stem>.{pdf,dxf,dwg}`, and `runs/<task_id>/images/<stem>_drw.png`, and indexed under `artifacts.drawings` in `manifest.json` during `cad_finalize`.
- **Optional `drawings[]` Contract in `spec.json`**:
  Declare expected 2D drawing deliverables in `spec.json` (set `id` equal to `target_id` so `drawings/<id>.SLDDRW` matches the model stem); `cad_verify` independently audits them into `report["drawing_results"]` (`checks/report.{json,md}`):

```json
"drawings": [
  {
    "id": "bracket",
    "target_id": "bracket",
    "target_kind": "part",
    "sheet_size": "auto",
    "formats": ["slddrw", "pdf", "dxf", "png"],
    "expected": { "min_views": 3, "min_dimensions": 1 }
  },
  {
    "id": "bracket_shaft_asm",
    "target_id": "bracket_shaft_asm",
    "target_kind": "assembly",
    "sheet_size": "auto",
    "formats": ["slddrw", "pdf", "dxf", "png"],
    "expected": { "min_views": 3, "min_dimensions": 1, "require_bom": true, "min_balloons": 2 }
  }
]
```

### Mode B: Standalone Spec-Free One-Click 3D-to-2D
Convert any existing `.SLDPRT`, `.SLDASM`, or `.STEP`/`.STP` file on disk **without** writing a 3D `spec.json` or calling `cad_spec_init`:

```json
{
  "file": "path/to/external_part.STEP",
  "out_dir": "runs/external_part_drw",
  "standard": "gb",
  "formats": ["slddrw", "pdf", "dxf", "png"],
  "dxf_scale_1to1": true
}
```

- External `.STEP`/`.STP` inputs are silently imported via `GetImportFileData` + `LoadFile4` into native `.SLDPRT`/`.SLDASM` models under `<out_dir>/models/` and dimensioned via B-Rep geometry analysis (overall X/Y/Z envelope spans, concave cylindrical hole diameters/positions, and stepped cylinder diameters/segment lengths).
- If `out_dir` is omitted when no Spec task is active, outputs default to `runs/<safe_stem>_drw/`.

## 2. Geometry-Adaptive Layout, Standards & Assembly Drawing Packs (`pack=true`)

- **Standard, Projection & Scale**:
  - Defaults to **`standard="gb"` + First-Angle projection (`"first_angle"`)** (`"iso"` also defaults to First-Angle; `"ansi"` defaults to `"third_angle"`; overridable via `projection`).
  - Automatically selects along the GB scale sequence (`5:1, 2:1, 1:1, 1:2, 1:2.5, 1:5, 1:10, 1:20, 1:50`) and paper formats (`A4`..`A0`; parts prefer `A4`/`A3`, assemblies with BOM use `>= A3`).
  - Populates title block custom properties (`title_block` overrides `drawing_no`, `title`, `material`, `designer`, `company`, `date`) and GB `"技术要求"` technical notes (`notes=[...]` to customize, `notes=[]` to omit).
- **Geometry-Adaptive View Selection (`views="auto"`)**:
  - **`"prismatic"`** (plates, brackets, housings): Main + Top + Left orthographic views (dashed hidden lines) + top-right Isometric view, centermarks/centerlines, deduplicated `InsertModelAnnotations3` feature/hole dimensions + overall bounding spans.
  - **`"axisymmetric"`** (stepped shafts, bushings, sleeves): Orients the revolution axis horizontally as the Main view (with axial section / bore visibility for hollow parts) + circular End view + top-right Isometric view.
  - **`"assembly"`**: Main + Top + Left + Isometric views, overall envelope dimensions, aligned `AutoBalloon5` item callouts, and a GB top-level BOM table (`InsertBomTable4`) anchored directly above the bottom-right title block.
  - Optional declarative `sections` (`{ "parent_view": "front", "orientation": "vertical"|"horizontal", "offset_mm": 0.0, "label": "A" }`) and `details` (`{ "parent_view": "front", "center_uv_mm": [x, y], "radius_mm": r, "scale_factor": 2.0, "label": "B" }`).
- **Assembly Full Drawing Pack (`pack=true`)**:
  - Calling `cad_drawing(file="<asm>.SLDASM", pack=true)` generates the top-level assembly drawing (overall dims + `AutoBalloon5` + GB BOM table), cascades individual 2D part drawings for all unique unsuppressed child `.SLDPRT` components, and losslessly merges every sheet into `<out_dir>/exports/<asm_stem>_pack.pdf`.

## 3. Output Bundle, Visual Review, Inspection & Re-Export

1. **Default Output Bundle**:
   - `drawings/<stem>.SLDDRW` — editable native SolidWorks drawing document
   - `exports/<stem>.pdf` (plus `exports/<asm_stem>_pack.pdf` when `pack=true`) — vector engineering PDF
   - `exports/<stem>.dxf` (and optional `.dwg`) — forced **`1:1` true-millimeter geometry** (`dxf_scale_1to1=true`) ready for laser cutting, CNC, or AutoCAD
   - `images/<stem>_drw.png` — full-sheet unclipped 200 DPI print-capture PNG (`SaveAs3` print capture with `.cad/sw_img_prefs_orig.json` backup/restore)
2. **Mandatory Multimodal Visual Inspection (`read_file`)**:
   - Always inspect every generated `images/<stem>_drw.png` with `read_file` to confirm views sit cleanly inside the sheet border, projection hand matches First/Third-Angle intent, and no dimensions, balloons, notes, BOM rows, or title block cells collide.
3. **Structured Inspection & Re-Export**:
   - Call `cad_inspect(file="<stem>.SLDDRW")` to read back `kind == "drawing"`, `sheet_size`, `scale`, `projection`, `view_count`, `views[]` (outlines & `visible_edge_count`), `dimension_count`, `balloon_count`, `notes`, `bom_tables`, and `bom_part_row_count`.
   - Call `cad_export(file="<stem>.SLDDRW", formats=["pdf", "dxf", "dwg"])` to re-export existing `.SLDDRW` sheets with `DrawingCheck` verification (supported both inside a Spec task and standalone).

## 4. Custom Drawing Scripts (`cad_run_script(kind="drawing", ...)`)

When bespoke multi-sheet layouts, offset/aligned section lines, detail callouts, or custom annotations are needed inside a Spec task, run a Python script with `cad_run_script(kind="drawing", script=...)`. Pre-populated globals include `sw_app`, `spec`, `task_id`, `run_dir`, `models_dir`, `drawings_dir`, `DrawingBuilder`, and `com_safe`:

```python
import os

part_path = os.path.join(models_dir, "bracket.SLDPRT")
out_drw = os.path.join(drawings_dir, "bracket_custom.SLDDRW")

opts = com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT
with com_safe.borrow_doc(sw_app, part_path, options=opts, writable=True, visible=True) as model_doc:
    db = DrawingBuilder(sw_app)
    db.new_drawing(sheet_size="A3", standard="gb", scale=(1, 1), projection="first_angle")
    v_main = db.place_model_view(part_path, "front", 115.0, 205.0, slot_name="main", model_doc=model_doc)
    db.place_unfolded_view(v_main, 115.0, 95.0, slot_name="top")
    db.place_model_view(
        part_path, "iso", 345.0, 205.0, slot_name="iso",
        display_mode=com_safe.SW_DISPLAY_SHADED_EDGES, model_doc=model_doc,
    )
    db.add_section_view(parent_slot="main", orientation="vertical", offset_mm=0.0, label="A")
    _, layout = db.reflow_views_to_safe_layout(
        [("A3", (1, 1)), ("A3", (1, 2)), ("A2", (1, 1))],
        is_assembly=False,
        has_notes=True,
    )
    db.populate_title_block_and_notes(
        stem="bracket_custom",
        is_assembly=False,
        model_doc=model_doc,
        title_block={"title": "Mounting Bracket (Section A-A)", "material": "6061-T6"},
        notes=["1. 未注尺寸公差按 GB/T 1804-m 执行；", "2. 锐边倒钝 C0.5，去除毛刺。"],
        note_xy_mm=layout.get("note_xy_mm"),
    )
    db.annotate_smart(model_doc=model_doc, geometry_class="prismatic")
    db.save(out_drw, close=True)
# Then call cad_export(file="bracket_custom.SLDDRW", formats=["pdf", "dxf", "png"])
```

> **CRITICAL Calibration**: Never call `DocumentVisible(False)` on a `DrawingDoc` — SolidWorks requires `visible=True` for `IView::GetOutline()`, `AutoBalloon5`, `SaveAs3` print-capture PNG / `SaveBMP`, and `1:1` DXF/PDF projection.

## 5. The 2D 4-Line Quality Defense

1. **Line 1 (Bbox Collision & Boundary Auto-Reflow)**: Evaluates `IView::GetOutline()` across all views against sheet margins, BOM table, technical notes, and title block; automatically steps down along the GB scale sequence or upgrades sheet size (`A4 -> A3 -> A2 -> A1 -> A0`) and rebuilds layout on overlap or clipping.
2. **Line 2 (Non-Empty View Edges & BOM Reconciliation)**: Verifies projected views contain non-zero visible model edges and reconciles assembly `bom_part_row_count` against unique top-level unsuppressed components.
3. **Line 3 (`DrawingCheck` & DXF/PNG Preference Hygiene)**: Verifies `.PDF` (`%PDF-` header and `/Type /Page >= 1`), `.DXF` (`SECTION` + non-empty `ENTITIES` containing geometric primitives `LINE`/`ARC`/`CIRCLE`/etc.), and `.PNG` signature/dimensions; backs up and readback-restores user `1:1` DXF and print-capture PNG preferences via `.cad/sw_dxf_prefs_orig.json` and `.cad/sw_img_prefs_orig.json`.
4. **Line 4 (`cad_inspect` & `cad_verify` Contract Readback)**: Independently audits `.SLDDRW` view count, dimension count, balloon count, BOM rows, and export integrity against `spec.json` `drawings[]`.
