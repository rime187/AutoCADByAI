# SolidWorks MCP Persistent Rules (`sworks-mcp`)

When the `sworks-mcp` plugin is enabled, follow these mandatory rules on every CAD task (SolidWorks 2021–2026):

1. **Spec-First Always**: Never attempt modeling, assembly, verification, rendering, export, or finalization before planning a schema-valid `spec.json` (`spec.schema.json`) and calling `cad_spec_init`.
2. **Parameter Fidelity**: Drive all part and assembly scripts from `spec["parameters"]` (`spec.json`). Never invent conflicting hardcoded dimensions or silently drift from `spec.expected`.
3. **Never Bypass Verification or `StepCheck`**:
   - Always run `cad_verify` and confirm `passed: true` in `runs/<task_id>/checks/report.json`.
   - Always keep `verify_step: true` (default) when calling `cad_export` for AP214 STEP deliverables.
4. **Multimodal Visual Review**:
   - Always visually inspect `cad_render` multi-view PNGs (`runs/<task_id>/images/`).
   - Whenever `cad_verify` reports assembly interference, visually inspect the focused interference-highlight PNGs (`runs/<task_id>/images/interferences/`) before fixing transforms or mates.
5. **Clean Finalization & Isolation**:
   - Always call `cad_finalize` at the end of a task so `.scratch/` temporary scripts are removed, SolidWorks working directory locks are released, and all backed-up user SolidWorks preferences are restored.
   - Use `cad_session(action="shutdown")` when ending the session. Never attach to or kill user SolidWorks windows (`sw_kit` manages only its dedicated `PID + start_time` instance).
6. **v1 3D-Only Scope Boundary**:
   - v1 covers the 3D core loop only (`.SLDPRT`, `.SLDASM`, `cad_verify`, PNG renders, AP214 STEP / optional STL export).
   - Do not attempt `.SLDDRW` 2D drawings, PDF/DXF drawing sheets, or external STEP reverse-engineering in v1.
