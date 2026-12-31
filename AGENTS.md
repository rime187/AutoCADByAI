# `sworks-mcp` Development & Agent Rules

This repository implements **`sworks-mcp`**: a lightweight Rust MCP server (`sworks-mcp.exe`) paired with a thin Python `win32com` **SolidWorks 2021–2026** runtime (`sw_kit/`) and JSON Schema Draft 2020-12 Spec-First gating.

## Architecture Overview

- `src/` — Rust MCP server & CLI (`Cargo.toml`, pure-Rust `x86_64-pc-windows-gnu` build):
  - Transports: Stdio MCP (default), local Streamable HTTP (`--http 127.0.0.1:<port>` exposing `POST /mcp`, `GET /health`, `GET /mcp -> 405`), and CLI subcommands.
  - Exposes 10 tools: `cad_doctor`, `cad_session`, `cad_spec_init`, `cad_run_script`, `cad_drawing`, `cad_inspect`, `cad_verify`, `cad_render`, `cad_export`, `cad_finalize`.
  - Enforces hard **Spec-First gating** (plus dual-mode standalone Spec-free `cad_drawing` and `.SLDDRW` `cad_export` support), pure-Rust Win32 SolidWorks 2021–2026 registry discovery, cross-process RAII `LockFileEx` locking (`.cad/sw.lock`), persistent warm Python `--worker` IPC with crash/timeout auto-respawn, GBK `MAX_PATH` checking (`GetACP()`), and `.scratch/` RAII cleanup.
- `sw_kit/` — Python `win32com` SolidWorks 2021–2026 runtime (`compat.py`, `com_safe.py`, `session.py`, `part.py`, `assembly.py`, `drawing.py`, `inspect.py`, `render.py`, `export.py`, `runner.py`):
  - Dynamically loads enum integers from `<solidworks_dir>\swconst.tlb`, supports official `SaveAs3` / `CreateMassProperty2` / `swStandardViews_e` / `CreateMate` / `SetupSheet5` / `InsertBomTable4` / `AutoBalloon5` fallbacks across SolidWorks 2021–2026 (major revs `29`–`34`).
  - Attaches via ROT (`SolidWorks_PID_<pid>` integer match + Win32 `PID + creation_filetime_64` verification) to a dedicated SolidWorks instance without touching user windows.
  - Pure ASCII JSON on `stdout`; user script `print()` output is redirected to `stderr`.
- `spec.schema.json` — Draft 2020-12 JSON Schema contract (`meta`, `parameters`, `parts[]`, `assemblies[]`, optional `drawings[]`).
- `sworks.json` — Host configuration (`solidworks_version`: `"auto"` or `2021`..`2026`, `solidworks_dir`: `"auto"` or explicit path, `python`: `"auto"` or explicit path, `runs_dir`, timeouts, `sw_memory_recycle_gb`).
- `skills/` — 4 Agent Skills: `sw-spec-planner`, `sw-part-modeling`, `sw-assembly-verify`, `sw-drawing-2d`.
- `docs/sw_calibration.md` — Verified SolidWorks 2021–2026 COM & host calibrations.
- `tests/` — `demo_spec.json`, `integration_tests.rs`, `test_sw_kit.py`, `e2e_sw.py`.

## Build & Test Commands

```powershell
# Release binary (zero warnings required on x86_64-pc-windows-gnu)
cargo build --release

# Rust unit + integration tests
cargo test

# Python pure-logic unit tests (use a real Python 3.x with pywin32, never WindowsApps stub)
python -m unittest tests/test_sw_kit.py

# Environment & SolidWorks 2021-2026 discovery doctor check
.\target\release\sworks-mcp.exe doctor
```

## Mandatory Engineering & Modeling Rules

1. **Spec-First Gate & Dual-Mode 2D Drawings**: Every 3D modeling, assembly, custom `cad_run_script`, verification, render, 3D export, and finalize operation requires a validated `runs/<task_id>/spec.json` created via `cad_spec_init`. Never bypass the gate or edit `runs/<task_id>/spec.json` to weaken tolerances after a failed check without updating design intent. `cad_drawing` (and `.SLDDRW` `cad_inspect` / `cad_export`) supports both Spec-linked task mode and standalone Spec-free one-click 3D-to-2D generation on existing `.SLDPRT`, `.SLDASM`, or `.STEP`/`.STP` files under `LockFileEx` and GBK `MAX_PATH` protection.
2. **The 3+1 3D Defenses & 2D 4-Line Quality Defense**:
   - **Line 1 (Per-feature volume check)**: Additive features must strictly increase volume (`v1 > v0 + 1e-3`); subtractive features must strictly decrease volume (`v1 < v0 - 1e-3`).
   - **Line 2 (No orphan sketches)**: Reject unsuppressed `ProfileFeature` sketches with zero child features before saving.
   - **Line 3 (Body count & feature error check)**: Verify `body_count == expected` and `GetErrorCode2() == 0` before saving.
   - **Line 4 (`cad_verify` readback & interference check)**: Independently verify volume, bbox spans, unordered 1-to-1 concave cylindrical through-holes, component count, zero floating components, interference count (`<= max_interferences`) with focused interference-highlight PNGs on collision, and optional `drawings[]` contracts.
   - **2D 4-Line Quality Defense (`cad_drawing`)**: (1) `IView::GetOutline()` bbox collision/overflow auto-reflow across GB scales and `A4`..`A0` sheets; (2) non-empty view visible edges + BOM row count vs. top-level component count reconciliation; (3) `DrawingCheck` on `.PDF` (`%PDF-`/pages), `1:1 .DXF` (non-empty `ENTITIES`), and `.PNG` preview; (4) `cad_inspect(.SLDDRW)` & `cad_verify` readback.
3. **SolidWorks 2021–2026 Calibrations (`docs/sw_calibration.md`)**:
   - Keep `SketchManager.AddToDB = True` during programmatic sketch creation and disable on `finish_sketch()`.
   - Respect plane coordinate mappings: Front `0` `(X, Y) -> (X, Y)`, Top `1` `(X, Z) -> (X, -Z)`, Right `2` `(Z, Y) -> (-Z, Y)`.
   - Two-sided through-all cuts (`cut_thru(dir=0)`) MUST pass `Sd = False` with `swEndCondThroughAll` (`Sd = True` silently fails).
   - Assembly `Xf` uses row-vector convention; `AddMate5` success is `err == 1` (`swAddMateError_NoError == 1`, NOT `0`); always use `ForceRebuild3(True)` (never `False`).
   - Never use `DocumentVisible(False)` for `PartBuilder` sketching, `DrawingDoc` (`.SLDDRW` creation, `GetOutline`, `AutoBalloon5`, `inspect`, or `PDF`/`DXF`/`PNG` export), `InterferenceDetectionManager`, `render`, or `.STL` `SaveAs3` export (safe only for part inspect, `AssemblyBuilder.build_fixed`, and STEP export).
   - Back up and readback-restore `1:1` DXF export preferences (`.cad/sw_dxf_prefs_orig.json`) and print-capture PNG preferences (`.cad/sw_img_prefs_orig.json`) alongside STEP/UI preferences.
   - Never attach to or close user SolidWorks windows; use `PID + start_time` verification only.
   - Keep task paths shallow (`<= 222` bytes, hard fail `>= 260` bytes under ANSI CP936 GBK `MAX_PATH`).
4. **Temporary Script Hygiene**: `cad_run_script` deletes temporary `.py` files immediately on success and retains only `.scratch/last_failed.py` on failure. Always run `cad_finalize` when done to remove `.scratch/` and restore all SolidWorks user preferences.
5. **Scope Boundaries**:
   - `sworks-mcp` covers the **full 3D + 2D engineering loop**: `.SLDPRT`, `.SLDASM`, `cad_verify`, `cad_render`, AP214 STEP / optional STL export, `.SLDDRW` GB/ISO/ANSI 2D engineering drawings (`cad_drawing` & `cad_run_script(kind="drawing")`), BOM & `AutoBalloon5`, `pack=true` multi-page PDF drawing packs, `1:1` DXF/DWG & PDF export (`DrawingCheck`), and direct `.STEP/.STP` import-to-2D drawing generation.
   - **Out of Scope**: External STEP reverse-engineering into parametric 3D feature trees.
