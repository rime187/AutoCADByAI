# SolidWorks MCP Persistent Rules (`sworks-mcp`)

When the `sworks-mcp` plugin is enabled, follow these mandatory rules on every CAD task (SolidWorks 2021–2026):

1. **Spec-First Always (with Dual-Mode 3D-to-2D)**: Never attempt 3D modeling, assembly, custom `cad_run_script`, verification, rendering, 3D export, or finalization before planning a schema-valid `spec.json` (`spec.schema.json`, optionally including `drawings[]`) and calling `cad_spec_init`. For existing `.SLDPRT`, `.SLDASM`, or `.STEP`/`.STP` files, `cad_drawing` (and `.SLDDRW` `cad_inspect` / `cad_export`) also supports standalone Spec-free one-click 2D drawing generation.
2. **Parameter Fidelity**: Drive all part, assembly, and custom drawing scripts from `spec["parameters"]` (`spec.json`). Never invent conflicting hardcoded dimensions or silently drift from `spec.expected`.
3. **Never Bypass Verification, `StepCheck`, or `DrawingCheck`**:
   - Always run `cad_verify` and confirm `passed: true` in `runs/<task_id>/checks/report.json` (including `drawing_results` when `drawings[]` is declared).
   - Always keep `verify_step: true` (default) when calling `cad_export` for AP214 STEP deliverables, and confirm `drawing_check.passed: true` on all `.SLDDRW` PDF / `1:1` DXF / DWG / PNG deliverables.
4. **Multimodal Visual Review**:
   - Always visually inspect `cad_render` multi-view PNGs (`runs/<task_id>/images/`) and every generated 2D drawing sheet `<stem>_drw.png` via `read_file` to verify clean layout without view, dimension, balloon, BOM, or title-block collisions.
   - Whenever `cad_verify` reports assembly interference, visually inspect the focused interference-highlight PNGs (`runs/<task_id>/images/interferences/`) before fixing transforms or mates.
5. **Clean Finalization & Isolation**:
   - Always call `cad_finalize` at the end of a Spec task so `.scratch/` temporary scripts are removed, SolidWorks working directory locks are released, and all backed-up user SolidWorks preferences (including STEP, `1:1` DXF, and print-capture PNG preferences) are restored.
   - Use `cad_session(action="shutdown")` when ending the session. Never attach to or kill user SolidWorks windows (`sw_kit` manages only its dedicated `PID + start_time` instance).
6. **3D + 2D Scope Boundary**:
   - `sworks-mcp` covers the **full 3D + 2D engineering loop** (`.SLDPRT`, `.SLDASM`, `.SLDDRW` GB/ISO/ANSI 2D drawings, BOM & AutoBalloon, `pack=true` multi-page PDF drawing packs, `1:1` DXF/DWG & PDF export, `cad_verify`, PNG renders, AP214 STEP / optional STL export, and direct `.STEP/.STP` import-to-2D drawing generation).
   - External STEP reverse-engineering into parametric 3D feature trees remains out of scope.
