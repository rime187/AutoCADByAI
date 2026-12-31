pub mod http;
pub mod stdio;

use crate::tools::{
    self, AppState, DoctorParams, DrawingParams, ExportParams, FinalizeParams, InspectParams,
    RenderParams, RunScriptParams, SessionParams, SpecInitParams, ToolOutcome, VerifyParams,
};
use serde_json::{json, Value};
use std::sync::OnceLock;

pub const SERVER_NAME: &str = "sworks-mcp";
pub const SERVER_VERSION: &str = env!("CARGO_PKG_VERSION");
pub const SERVER_INSTRUCTIONS: &str = "\
sworks-mcp automates SolidWorks 2021-2026 3D CAD modeling, assembly verification, and GB/ISO/ANSI 2D engineering drawings under an isolated COM session (ROT PID + creation-time matching; never touches user SolidWorks windows) serialized by .cad/sw.lock.\n\
1. Preflight & Session: Call cad_doctor to verify SolidWorks 2021-2026 discovery, Python/pywin32, templates, and Win32 ANSI/GBK MAX_PATH (<260 bytes). Use cad_session (status|start|recycle|shutdown) to manage the dedicated SolidWorks process.\n\
2. Spec-First 3D Workflow: Call cad_spec_init first to validate spec.json (JSON Schema Draft 2020-12) and initialize runs/<task_id>/. This unlocks Spec-First gated tools: cad_run_script (part|assembly|drawing), cad_verify (volume, bbox, holes, zero-float, interference checks + collision PNGs), cad_render (shaded PNG views), 3D cad_export (AP214 STEP with StepCheck, STL), and cad_finalize (.scratch/ cleanup, preference restoration, manifest.json).\n\
3. Dual-Mode 2D Drawings & Inspection: cad_drawing (automated GB/ISO/ANSI .SLDDRW, PDF, 1:1 DXF/DWG, PNG, BOM, AutoBalloon, pack=true multi-page PDF), .SLDDRW cad_export, and read-only cad_inspect work both inside an active Spec task and standalone Spec-free directly on existing .SLDPRT, .SLDASM, or .STEP/.STP files.";

fn tool_annotations(title: &str, read_only: bool, destructive: bool, idempotent: bool) -> Value {
    json!({
        "title": title,
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "idempotentHint": idempotent,
        "openWorldHint": false
    })
}

fn tool_def(name: &str, title: &str, desc: &str, annotations: Value, req: &[&str], props: Value) -> Value {
    let mut schema = json!({ "type": "object", "additionalProperties": false, "properties": props });
    if !req.is_empty() { schema["required"] = json!(req); }
    json!({
        "name": name,
        "title": title,
        "description": desc,
        "annotations": annotations,
        "inputSchema": schema
    })
}

pub fn tool_definitions() -> &'static Value {
    static DEFS: OnceLock<Value> = OnceLock::new();
    DEFS.get_or_init(|| {
        let tid = json!({
            "type": "string",
            "minLength": 1,
            "description": "Optional safe ASCII task identifier (^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$) overriding .cad/active_task.txt."
        });
        let file_3d = json!({
            "type": "string",
            "minLength": 1,
            "description": "3D model filename or path (.SLDPRT or .SLDASM), resolved under runs/<task_id>/models/ or workspace root (no '..' traversal)."
        });
        let file_any = json!({
            "type": "string",
            "minLength": 1,
            "description": "SolidWorks part, assembly, or 2D drawing filename or path (.SLDPRT, .SLDASM, or .SLDDRW; no '..' traversal)."
        });
        let bbox_part_schema = json!({
            "type": "object",
            "description": "Expected axis-aligned bounding-box spans along X, Y, Z in mm with absolute tolerance.",
            "additionalProperties": true,
            "properties": {
                "x": { "type": "number", "description": "Expected bounding-box span along global X in mm (> 0)." },
                "y": { "type": "number", "description": "Expected bounding-box span along global Y in mm (> 0)." },
                "z": { "type": "number", "description": "Expected bounding-box span along global Z in mm (> 0)." },
                "tol_mm": { "type": "number", "description": "Maximum allowed absolute deviation per bounding-box axis in mm (> 0)." }
            }
        });
        let holes_schema = json!({
            "type": "array",
            "description": "Optional list of expected concave cylindrical holes matched 1-to-1 by cad_verify.",
            "items": {
                "type": "object",
                "description": "Expected cylindrical hole center, axis, diameter, and positional/diametral tolerance in mm.",
                "additionalProperties": true,
                "properties": {
                    "center_mm": {
                        "type": "array",
                        "minItems": 3,
                        "maxItems": 3,
                        "description": "3D hole midpoint coordinates [x, y, z] in mm in the part coordinate system.",
                        "items": { "type": "number", "description": "Coordinate value along X, Y, or Z in mm." }
                    },
                    "axis": {
                        "type": "string",
                        "enum": ["X", "Y", "Z"],
                        "description": "Principal global axis parallel to the cylindrical hole ('X', 'Y', or 'Z')."
                    },
                    "diameter_mm": { "type": "number", "description": "Expected hole diameter in mm (> 0)." },
                    "tol_mm": { "type": "number", "description": "Maximum allowed 3D center distance and diameter deviation in mm (> 0)." },
                    "through": { "type": "boolean", "description": "Whether the hole passes completely through the solid body (defaults to true)." }
                }
            }
        });
        let meta_schema = json!({
            "type": "object",
            "description": "Task identity, human-readable title, millimeter unit lock, and design intent summary.",
            "additionalProperties": true,
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "Safe ASCII task directory identifier (^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$, non-reserved Windows name) used for runs/<task_id>/."
                },
                "name": { "type": "string", "description": "Human-readable project or assembly title (non-empty)." },
                "units": {
                    "type": "string",
                    "enum": ["mm"],
                    "description": "Base linear engineering unit for all coordinates and tolerances; must be 'mm' (millimeters)."
                },
                "description": { "type": "string", "description": "Concise summary of the mechanical design intent and functional requirements." },
                "schema_version": { "type": "string", "description": "Specification schema version string (defaults to '1.0')." }
            }
        });
        let parameters_schema = json!({
            "type": "object",
            "description": "Non-empty map of named engineering parameters to {value, unit, purpose, formula?} records.",
            "properties": {},
            "additionalProperties": {
                "type": "object",
                "description": "Engineering parameter definition with numeric value, unit, purpose, and optional formula.",
                "additionalProperties": true,
                "properties": {
                    "value": { "type": "number", "description": "Numeric parameter value in the declared unit." },
                    "unit": {
                        "type": "string",
                        "enum": ["mm", "deg", "count", "ratio"],
                        "description": "Engineering unit for value: 'mm' (millimeters), 'deg' (degrees), 'count', or 'ratio'."
                    },
                    "purpose": { "type": "string", "description": "Engineering role of this parameter in the part or assembly." },
                    "formula": { "type": "string", "description": "Optional symbolic expression documenting how value is derived from sibling parameters." }
                }
            }
        });
        let part_expected_schema = json!({
            "type": "object",
            "description": "Quantitative 3D verification targets enforced by cad_verify for this part.",
            "additionalProperties": true,
            "properties": {
                "body_count": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Expected solid body count in the finished .SLDPRT (integer >= 1, typically 1)."
                },
                "volume_mm3": {
                    "type": "object",
                    "description": "Expected net solid volume target in mm^3 and relative percentage tolerance.",
                    "additionalProperties": true,
                    "properties": {
                        "target": { "type": "number", "description": "Expected solid volume in cubic millimeters (mm^3, > 0)." },
                        "tol_pct": { "type": "number", "description": "Maximum allowed relative volume deviation in percent (%, > 0 and <= 10)." }
                    }
                },
                "bbox_mm": bbox_part_schema.clone(),
                "holes": holes_schema
            }
        });
        let parts_schema = json!({
            "type": "array",
            "description": "Non-empty list of 3D part specifications (<id>.SLDPRT) and expected geometry verification contracts.",
            "items": {
                "type": "object",
                "description": "Single 3D part specification and expected readback verification tolerances.",
                "additionalProperties": true,
                "properties": {
                    "id": { "type": "string", "description": "Safe ASCII file stem for runs/<task_id>/models/<id>.SLDPRT (1-48 chars, ^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$)." },
                    "name": { "type": "string", "description": "Human-readable part name shown in reports and drawing title blocks." },
                    "material": { "type": "string", "description": "Engineering material designation (e.g. '6061-T6', 'AISI 304', '45 Steel')." },
                    "description": { "type": "string", "description": "Optional geometric summary and feature modeling notes for this part." },
                    "expected": part_expected_schema
                }
            }
        });
        let asm_components_schema = json!({
            "type": "array",
            "description": "Non-empty list of part instances placed in this assembly.",
            "items": {
                "type": "object",
                "description": "Component instance binding a declared part_id to an instance name and placement note.",
                "additionalProperties": true,
                "properties": {
                    "part_id": { "type": "string", "description": "Referenced part id declared in parts[] (1-48 chars)." },
                    "instance": { "type": "string", "description": "SolidWorks component instance identifier (e.g. 'bracket-1')." },
                    "positioning": { "type": "string", "description": "Description of fixed row-vector transform or mate constraints locating this instance." }
                }
            }
        });
        let asm_expected_schema = json!({
            "type": "object",
            "description": "Quantitative assembly verification targets enforced by cad_verify.",
            "additionalProperties": true,
            "properties": {
                "component_count": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Expected top-level component instance count (integer >= 1; zero floating components required)."
                },
                "max_interferences": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Maximum permitted volumetric interferences between components (integer >= 0, default 0)."
                },
                "bbox_mm": bbox_part_schema
            }
        });
        let assemblies_schema = json!({
            "type": "array",
            "description": "Optional list of 3D assembly specifications (<id>.SLDASM), component instances, and interference/bbox contracts.",
            "items": {
                "type": "object",
                "description": "Single 3D assembly specification, component list, and expected verification contract.",
                "additionalProperties": true,
                "properties": {
                    "id": { "type": "string", "description": "Safe ASCII file stem for runs/<task_id>/models/<id>.SLDASM (1-48 chars)." },
                    "name": { "type": "string", "description": "Human-readable assembly title." },
                    "mates_summary": { "type": "string", "description": "Optional summary of assembly mates or kinematic positioning strategy." },
                    "components": asm_components_schema,
                    "expected": asm_expected_schema
                }
            }
        });
        let drawings_schema = json!({
            "type": "array",
            "description": "Optional list of 2D engineering drawing specifications (<id>.SLDDRW) and expected sheet/BOM/balloon contracts.",
            "items": {
                "type": "object",
                "description": "Single 2D drawing specification targeting a declared part or assembly.",
                "additionalProperties": true,
                "properties": {
                    "id": { "type": "string", "description": "Safe ASCII file stem for runs/<task_id>/drawings/<id>.SLDDRW (1-48 chars)." },
                    "target_id": { "type": "string", "description": "Target part.id or assembly.id declared in this specification." },
                    "target_kind": { "type": "string", "enum": ["part", "assembly"], "description": "Category of target_id: 'part' or 'assembly'." },
                    "sheet_size": {
                        "type": "string",
                        "enum": ["auto", "A4", "A3", "A2", "A1", "A0"],
                        "description": "Preferred ISO/GB sheet format ('auto', 'A4', 'A3', 'A2', 'A1', or 'A0'; default 'auto')."
                    },
                    "formats": {
                        "type": "array",
                        "description": "Required drawing deliverable formats (unique subset of ['slddrw', 'pdf', 'dxf', 'dwg', 'png']).",
                        "items": {
                            "type": "string",
                            "enum": ["slddrw", "pdf", "dxf", "dwg", "png"],
                            "description": "2D drawing deliverable extension ('slddrw', 'pdf', 'dxf', 'dwg', or 'png')."
                        }
                    },
                    "expected": {
                        "type": "object",
                        "description": "Minimum view, dimension, BOM, and balloon counts enforced by cad_verify on the .SLDDRW.",
                        "additionalProperties": true,
                        "properties": {
                            "min_views": { "type": "integer", "minimum": 1, "description": "Minimum required drawing view count on the sheet (integer >= 1)." },
                            "min_dimensions": { "type": "integer", "minimum": 0, "description": "Minimum required annotation dimension count across views (integer >= 0, default 1)." },
                            "require_bom": { "type": "boolean", "description": "Whether at least one Bill of Materials table with >= 1 part row is required (default false)." },
                            "min_balloons": { "type": "integer", "minimum": 0, "description": "Minimum required item balloon callout count on assembly views (integer >= 0, default 0)." }
                        }
                    }
                }
            }
        });
        let spec_obj_schema = json!({
            "type": "object",
            "description": "Inline CAD specification object conforming to spec.schema.json (Draft 2020-12).",
            "required": ["meta", "parameters", "parts"],
            "additionalProperties": true,
            "properties": {
                "meta": meta_schema,
                "parameters": parameters_schema,
                "parts": parts_schema,
                "assemblies": assemblies_schema,
                "drawings": drawings_schema
            }
        });
        let sections_schema = json!({
            "type": "array",
            "description": "Optional hatched section views cut across a parent orthographic view.",
            "items": {
                "type": "object",
                "description": "Section view cutting-plane definition (parent view, orientation, offset in mm, and label).",
                "additionalProperties": false,
                "properties": {
                    "parent_view": {
                        "type": "string",
                        "default": "main",
                        "description": "Parent view slot to cut ('main', 'front', 'top', or 'side'; default 'main')."
                    },
                    "orientation": {
                        "type": "string",
                        "enum": ["horizontal", "vertical"],
                        "default": "horizontal",
                        "description": "Cutting-plane line direction across the parent view ('horizontal' or 'vertical'; default 'horizontal')."
                    },
                    "offset_mm": {
                        "type": "number",
                        "default": 0.0,
                        "description": "Signed cutting-plane offset from the parent view center in mm (default 0.0)."
                    },
                    "label": {
                        "type": "string",
                        "description": "Optional section callout letter (e.g. 'A' for Section A-A)."
                    }
                }
            }
        });
        let details_schema = json!({
            "type": "array",
            "description": "Optional magnified circular detail views extracted from a parent orthographic view.",
            "items": {
                "type": "object",
                "description": "Detail view circle center, radius in mm, magnification factor, and label.",
                "additionalProperties": false,
                "properties": {
                    "parent_view": {
                        "type": "string",
                        "default": "main",
                        "description": "Parent view slot to magnify ('main', 'front', 'top', or 'side'; default 'main')."
                    },
                    "center_uv_mm": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "items": {
                            "type": "number",
                            "description": "Planar offset coordinate (u or v) in mm from the parent view center."
                        },
                        "description": "2D [u, v] center offset in mm relative to the parent view center."
                    },
                    "radius_mm": {
                        "type": "number",
                        "default": 12.0,
                        "description": "Detail capture circle radius in model-space mm (> 0, default 12.0)."
                    },
                    "scale_factor": {
                        "type": "number",
                        "default": 2.0,
                        "description": "Magnification multiplier relative to the base sheet scale (> 1.0, default 2.0)."
                    },
                    "label": {
                        "type": "string",
                        "description": "Optional detail view identifier letter (e.g. 'B')."
                    }
                }
            }
        });
        json!([
            tool_def(
                "cad_doctor",
                "Diagnose SolidWorks & Host Environment",
                "Audit SolidWorks 2021-2026 discovery, Python/pywin32, templates, VPN/TUN adapter risks, and Win32 ANSI/GBK MAX_PATH (<260 bytes). Open preflight tool (no cad_spec_init needed); use cad_session(action='status') instead for a fast session-only poll.\nParams: omit task_id to check .cad/active_task.txt spec paths (falling back to baseline workspace paths if unset), or pass task_id to audit a specific runs/<task_id>/spec.json.\nRead-only and lock-free: never spawns SolidWorks, acquires .cad/sw.lock, or writes files. Returns {ok, active_task, rust_checks, path_check, python_doctor, error} (PYTHON_MISSING, RUNNER_ERROR).",
                tool_annotations("Diagnose SolidWorks & Host Environment", true, false, true),
                &[],
                json!({ "task_id": tid })
            ),
            tool_def(
                "cad_session",
                "Manage Dedicated SolidWorks Session",
                "Control the dedicated SolidWorks 2021-2026 COM process; use cad_doctor for host checks or cad_finalize for task cleanup. Open tool (no cad_spec_init needed; modeling tools auto-attach on demand).\nParams: action='status' polls health/RAM without .cad/sw.lock when offline; 'start' launches or attaches via ROT; 'recycle' restarts a high-RAM process and restores prefs; 'shutdown' quits the owned process and restores prefs.\nIsolates strictly by .cad/sw_pid.txt (PID + creation_time) under .cad/sw.lock, never touching user SolidWorks windows. Returns {ok, action, data: {running, owned, pid, memory_gb, prefs_restored}, warnings} (INVALID_PARAMS, LOCK_ERROR, RUNNER_ERROR).",
                tool_annotations("Manage Dedicated SolidWorks Session", false, false, false),
                &["action"],
                json!({
                    "action": {
                        "type": "string",
                        "enum": ["start", "status", "recycle", "shutdown"],
                        "description": "Lifecycle command for the dedicated SolidWorks instance: 'status' (poll health/RAM), 'start' (launch/attach via ROT), 'recycle' (clean restart + restore prefs), or 'shutdown' (quit owned instance + restore prefs)."
                    }
                })
            ),
            tool_def(
                "cad_spec_init",
                "Initialize & Validate CAD Specification",
                "Validate a CAD contract against spec.schema.json (Draft 2020-12) and initialize runs/<task_id>/ to unlock Spec-First 3D tools; skip only for standalone cad_drawing, .SLDDRW cad_export, or cad_inspect.\nParams: spec accepts an inline JSON object, a spec.json file path, or a JSON string; meta.units must be 'mm' and drawings[].target_id must match declared parts[] or assemblies[]. Re-running updates spec.json and switches .cad/active_task.txt.\nEnforces GBK MAX_PATH (<260 bytes) and creates models/, drawings/, exports/, checks/, images/, and .scratch/ without launching SolidWorks. Returns {ok, task_id, task_dir, spec_path, part_ids, assembly_ids, drawing_ids, path_check} (SPEC_GATE_BLOCKED, INVALID_PARAMS).",
                tool_annotations("Initialize & Validate CAD Specification", false, false, true),
                &["spec"],
                json!({
                    "spec": {
                        "description": "CAD design contract supplied as an inline JSON object, a workspace/absolute path to spec.json, or a serialized JSON object string.",
                        "anyOf": [
                            spec_obj_schema,
                            {
                                "type": "string",
                                "minLength": 1,
                                "description": "Workspace-relative or absolute path to a spec.json file, or an inline serialized JSON object string."
                            }
                        ]
                    }
                })
            ),
            tool_def(
                "cad_run_script",
                "Execute Parametric sw_kit Modeling Script",
                "Run a Python sw_kit script to build .SLDPRT, .SLDASM, or custom .SLDDRW files; prefer cad_drawing for automated 2D sheets. Spec-First gated: requires cad_spec_init (SPEC_GATE_BLOCKED otherwise).\nParams: kind ('part'|'assembly'|'drawing') sets SWORKS_KIND and warm-cache eviction; script receives sw_app, spec, models_dir, drawings_dir, and sw_kit builders (print() redirects to stderr); task_id overrides active task; timeout_secs (default 300) hard-kills hung workers.\nHolds .cad/sw.lock on dedicated ROT SolidWorks, deletes temp .py on success, or saves .scratch/last_failed.py on error. Returns {ok, task_id, kind, data, warnings} or {error, stderr, last_failed_script} (SPEC_GATE_BLOCKED, INVALID_PARAMS, LOCK_ERROR, RUNNER_ERROR).",
                tool_annotations("Execute Parametric sw_kit Modeling Script", false, false, false),
                &["kind", "script"],
                json!({
                    "kind": {
                        "type": "string",
                        "enum": ["part", "assembly", "drawing"],
                        "description": "Modeling domain passed to sw_kit (SWORKS_KIND): 'part' (PartBuilder .SLDPRT), 'assembly' (AssemblyBuilder .SLDASM), or 'drawing' (custom DrawingBuilder .SLDDRW)."
                    },
                    "script": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Non-empty Python 3 script source using sw_kit; print() output is redirected to stderr so stdout remains pure JSON."
                    },
                    "task_id": tid,
                    "timeout_secs": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Optional execution timeout in seconds (>= 1, defaults to sworks.json python_timeout_secs = 300s) before force-killing the worker."
                    }
                })
            ),
            tool_def(
                "cad_inspect",
                "Inspect SolidWorks Model or Drawing Metadata",
                "Read metadata from one .SLDPRT (features, bodies, volume, bbox, holes), .SLDASM (components, float state, interferences), or .SLDDRW (sheets, views, dimensions, BOM, balloons). Open tool (no cad_spec_init needed); use cad_verify to evaluate spec.json tolerances.\nParams: bare file names resolve in runs/<task_id>/{models,drawings}/ via task_id or .cad/active_task.txt, falling back to workspace root; include_interferences=true runs collision checks on .SLDASM only (no effect on .SLDPRT/.SLDDRW).\nAcquires .cad/sw.lock and reads via dedicated ROT SolidWorks without modifying or saving files. Returns {ok, file, data, warnings} (INVALID_PATH, FILE_NOT_FOUND, MAX_PATH_EXCEEDED, LOCK_ERROR, RUNNER_ERROR).",
                tool_annotations("Inspect SolidWorks Model or Drawing Metadata", true, false, true),
                &["file"],
                json!({
                    "file": file_any,
                    "include_interferences": {
                        "type": "boolean",
                        "default": false,
                        "description": "When true on an .SLDASM file, run SolidWorks InterferenceDetectionManager and include colliding component pairs and volumes (mm^3)."
                    },
                    "task_id": tid
                })
            ),
            tool_def(
                "cad_verify",
                "Verify CAD Models & Drawings Against Spec",
                "Verify all task parts[], assemblies[], and optional drawings[] against spec.json tolerances (volume, bbox, 1-to-1 holes, zero float, interferences, views/BOM/balloons); use cad_inspect for single-file metadata. Spec-First gated: requires cad_spec_init.\nParams: task_id overrides .cad/active_task.txt; drawings[] checks run only when declared in spec.json, and geometry/drawing tolerance mismatches return passed=false with full report details rather than raising a runner error.\nHolds .cad/sw.lock on dedicated SolidWorks, writes checks/report.{json,md}, and captures collision PNGs into images/ on interference. Returns {ok, passed, task_id, interference_images, report, warnings} (SPEC_GATE_BLOCKED, VERIFY_REPORT_ERROR, LOCK_ERROR, RUNNER_ERROR).",
                tool_annotations("Verify CAD Models & Drawings Against Spec", false, false, true),
                &[],
                json!({ "task_id": tid })
            ),
            tool_def(
                "cad_render",
                "Render Shaded 3D Model Views to PNG",
                "Render shaded multi-view PNG snapshots of a 3D .SLDPRT or .SLDASM for visual review; use cad_drawing or cad_export for 2D sheets and CAD deliverables. Spec-First gated: requires cad_spec_init (SPEC_GATE_BLOCKED otherwise).\nParams: file accepts .SLDPRT/.SLDASM only (bare names resolve in runs/<task_id>/models/; .SLDDRW is rejected); views defaults to ['iso', 'front', 'top', 'right'] when omitted; task_id overrides .cad/active_task.txt.\nHolds .cad/sw.lock, renders visibly in dedicated SolidWorks without mutating geometry, restores capture prefs, and writes <stem>_<view>.png to runs/<task_id>/images/. Returns {ok, task_id, file, data, warnings} (SPEC_GATE_BLOCKED, INVALID_PARAMS, INVALID_PATH, FILE_NOT_FOUND, LOCK_ERROR, RUNNER_ERROR).",
                tool_annotations("Render Shaded 3D Model Views to PNG", false, false, true),
                &["file"],
                json!({
                    "file": file_3d,
                    "views": {
                        "type": "array",
                        "description": "Camera orientations to render as shaded PNGs (defaults to ['iso', 'front', 'top', 'right']).",
                        "items": {
                            "type": "string",
                            "enum": ["iso", "front", "back", "left", "right", "top", "bottom"],
                            "description": "Standard camera orientation name ('iso', 'front', 'back', 'left', 'right', 'top', or 'bottom')."
                        }
                    },
                    "task_id": tid
                })
            ),
            tool_def(
                "cad_export",
                "Export 3D STEP/STL or 2D PDF/DXF/DWG/PNG",
                "Export .SLDPRT/.SLDASM models to AP214 step/stl or existing .SLDDRW sheets to pdf, 1:1 dxf/dwg, and png; use cad_drawing to generate new .SLDDRW sheets. Dual-mode: 3D requires cad_spec_init; .SLDDRW runs Spec-linked or standalone.\nParams: formats must match file type (3D: step|stl, default ['step']; .SLDDRW: pdf|dxf|dwg|png, default ['pdf','dxf']); verify_step (default true) runs StepCheck on 3D step only; setting task_id forces Spec-gated resolution.\nHolds .cad/sw.lock, restores STEP/DXF/image prefs, runs DrawingCheck on 2D files, and writes to exports/. Returns {ok, file, task_id?, data: {out_dir, exports}, warnings} (SPEC_GATE_BLOCKED, STEP_CHECK_FAILED, DRAWING_CHECK_FAILED, MAX_PATH_EXCEEDED, FILE_NOT_FOUND).",
                tool_annotations("Export 3D STEP/STL or 2D PDF/DXF/DWG/PNG", false, false, true),
                &["file"],
                json!({
                    "file": file_any,
                    "formats": {
                        "type": "array",
                        "description": "Deliverable formats to export: ['step', 'stl'] for 3D .SLDPRT/.SLDASM (default ['step']), or ['pdf', 'dxf', 'dwg', 'png'] for 2D .SLDDRW (default ['pdf', 'dxf']).",
                        "items": {
                            "type": "string",
                            "enum": ["step", "stl", "pdf", "dxf", "dwg", "png"],
                            "description": "Export file format identifier ('step' or 'stl' for 3D; 'pdf', 'dxf', 'dwg', or 'png' for 2D drawings)."
                        }
                    },
                    "verify_step": {
                        "type": "boolean",
                        "default": true,
                        "description": "When true (default), re-import exported AP214 STEP files via StepCheck to assert non-zero solid B-rep bodies."
                    },
                    "task_id": tid
                })
            ),
            tool_def(
                "cad_drawing",
                "Generate 2D Engineering Drawings & Packs",
                "Generate GB/ISO/ANSI 2D drawings (.SLDDRW, pdf, 1:1 dxf/dwg, png, BOM, AutoBalloon) from .SLDPRT, .SLDASM, .STEP/.STP, or 'all'; use cad_export for existing .SLDDRW or cad_run_script for custom scripts. Dual-mode: Spec-linked or standalone.\nParams: file='all' or task_id requires cad_spec_init; out_dir (without task_id) forces standalone mode; pack=true on assemblies cascades part sheets, auto-enables 'pdf', and merges <id>_pack.pdf; projection follows standard unless overridden.\nHolds .cad/sw.lock, checks GBK MAX_PATH, restores DXF/image prefs, writes drawings/ and exports/, and runs DrawingCheck. Returns {ok, task_id, task_dir, data: {mode, drawings, pack_pdf}, warnings} (DRAWING_CHECK_FAILED, MAX_PATH_EXCEEDED, SPEC_GATE_BLOCKED, FILE_NOT_FOUND).",
                tool_annotations("Generate 2D Engineering Drawings & Packs", false, false, true),
                &["file"],
                json!({
                    "file": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Source 3D model path/filename (.SLDPRT, .SLDASM, .STEP, .STP) for Spec-linked or standalone Spec-free 2D generation, or 'all' to generate drawings for an active Spec task."
                    },
                    "task_id": tid,
                    "out_dir": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Optional output root directory for standalone Spec-free mode (creates drawings/, exports/, models/, images/ inside it; defaults to runs/<sanitized_stem>_drw/)."
                    },
                    "pack": {
                        "type": "boolean",
                        "default": false,
                        "description": "When true on an assembly, automatically generate 2D drawings for all unique child parts and merge a multi-page <id>_pack.pdf."
                    },
                    "standard": {
                        "type": "string",
                        "enum": ["gb", "iso", "ansi"],
                        "default": "gb",
                        "description": "Drafting standard controlling borders, title block, BOM layout, and default projection ('gb', 'iso', or 'ansi'; default 'gb')."
                    },
                    "projection": {
                        "type": "string",
                        "enum": ["first_angle", "third_angle"],
                        "description": "Orthographic projection convention (defaults to 'first_angle' for gb/iso and 'third_angle' for ansi)."
                    },
                    "sheet_size": {
                        "type": "string",
                        "enum": ["auto", "A4", "A3", "A2", "A1", "A0"],
                        "default": "auto",
                        "description": "ISO/GB sheet size ('A4'..'A0') or 'auto' (default) to auto-reflow across scales and A4..A0 sheets via IView::GetOutline()."
                    },
                    "scale": {
                        "type": "string",
                        "default": "auto",
                        "description": "Sheet scale ratio string such as '1:1', '1:2', '2:1', or 'auto' (default) for GB/ISO preferred scale selection."
                    },
                    "template": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Optional path to a custom SolidWorks drawing template (.drwdot) or sheet format (.slddrt; no '..' traversal)."
                    },
                    "views": {
                        "type": "array",
                        "description": "Orthographic/isometric view set to place (e.g. ['auto'] or ['front', 'top', 'left', 'iso']; 'auto' adapts to axisymmetric vs prismatic parts).",
                        "items": {
                            "type": "string",
                            "enum": ["auto", "front", "back", "top", "bottom", "left", "right", "iso"],
                            "description": "Standard drawing view selector ('auto', 'front', 'back', 'top', 'bottom', 'left', 'right', or 'iso')."
                        }
                    },
                    "sections": sections_schema,
                    "details": details_schema,
                    "formats": {
                        "type": "array",
                        "description": "2D drawing deliverables to save and validate via DrawingCheck (default ['slddrw', 'pdf', 'dxf', 'png']).",
                        "items": {
                            "type": "string",
                            "enum": ["slddrw", "pdf", "dxf", "dwg", "png"],
                            "description": "2D drawing output format ('slddrw', 'pdf', 'dxf', 'dwg', or 'png')."
                        },
                        "default": ["slddrw", "pdf", "dxf", "png"]
                    },
                    "dxf_scale_1to1": {
                        "type": "boolean",
                        "default": true,
                        "description": "When true (default), force 1:1 model-space scaling on DXF/DWG exports for CNC/laser fabrication."
                    },
                    "title_block": {
                        "type": "object",
                        "description": "Optional key-value overrides populated into the drawing sheet title block.",
                        "additionalProperties": true,
                        "properties": {
                            "title": { "type": "string", "description": "Drawing sheet title or component name." },
                            "drawing_no": { "type": "string", "description": "Engineering drawing or part identification number." },
                            "material": { "type": "string", "description": "Material specification displayed in the title block (e.g. '6061-T6')." },
                            "designer": { "type": "string", "description": "Designer or author name shown in the title block." },
                            "company": { "type": "string", "description": "Organization or company name shown in the title block." },
                            "date": { "type": "string", "description": "Issue date string in ISO YYYY-MM-DD format." }
                        }
                    },
                    "notes": {
                        "type": "array",
                        "description": "Optional technical requirement lines placed above the title block (defaults to standard GB/ISO general tolerance notes).",
                        "items": {
                            "type": "string",
                            "description": "Single technical note or general tolerance requirement line."
                        }
                    }
                })
            ),
            tool_def(
                "cad_finalize",
                "Finalize CAD Task & Restore Preferences",
                "Finalize a Spec task: close task docs, restore preferences, purge runs/<task_id>/.scratch/, write manifest.json, and clear .cad/active_task.txt; use cad_session to recycle SolidWorks mid-task. Spec-First gated: requires cad_spec_init (not needed for standalone cad_drawing).\nParams: task_id overrides .cad/active_task.txt (clearing active_task.txt only if it matches); shutdown=false (default) keeps SolidWorks warm, while shutdown=true also exits the dedicated owned SolidWorks process.\nDestructive to .scratch/ (deletes last_failed.py) under .cad/sw.lock, never touching user SolidWorks windows. Returns {ok, task_id, manifest_path, scratch_removed, active_task_cleared, shutdown, runner, warnings} (SPEC_GATE_BLOCKED, SCRATCH_CLEANUP_ERROR, MANIFEST_WRITE_ERROR).",
                tool_annotations("Finalize CAD Task & Restore Preferences", false, true, true),
                &[],
                json!({
                    "task_id": tid,
                    "shutdown": {
                        "type": "boolean",
                        "default": false,
                        "description": "When true, also gracefully shut down the dedicated owned SolidWorks instance after closing task documents and restoring preferences."
                    }
                })
            ),
        ])
    })
}

pub fn jsonrpc_error(id: Option<Value>, code: i64, message: impl Into<String>) -> Value {
    json!({ "jsonrpc": "2.0", "id": id.unwrap_or(Value::Null), "error": { "code": code, "message": message.into() } })
}

pub fn jsonrpc_result(id: Value, result: Value) -> Value {
    json!({ "jsonrpc": "2.0", "id": id, "result": result })
}

pub async fn handle_jsonrpc_text(state: &AppState, raw: &str) -> Option<Value> {
    let clean = raw.trim_start_matches('\u{feff}');
    match serde_json::from_str::<Value>(clean) {
        Ok(v) => handle_jsonrpc_value(state, v).await,
        Err(e) => Some(jsonrpc_error(None, -32700, format!("Parse error: {e}"))),
    }
}

pub async fn handle_jsonrpc_value(state: &AppState, msg: Value) -> Option<Value> {
    if let Value::Array(batch) = msg {
        if batch.is_empty() {
            return Some(jsonrpc_error(None, -32600, "Invalid Request: empty JSON-RPC batch"));
        }
        let mut responses = Vec::with_capacity(batch.len());
        for item in batch {
            if let Some(resp) = handle_jsonrpc_single(state, item).await {
                responses.push(resp);
            }
        }
        return (!responses.is_empty()).then_some(Value::Array(responses));
    }
    handle_jsonrpc_single(state, msg).await
}

async fn handle_jsonrpc_single(state: &AppState, msg: Value) -> Option<Value> {
    let Some(obj) = msg.as_object() else { return Some(jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")); };
    let (has_id, id_val) = (obj.contains_key("id"), obj.get("id").cloned());
    if obj.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
        return has_id.then(|| jsonrpc_error(id_val, -32600, "Invalid Request: jsonrpc must be '2.0'"));
    }
    let Some(method) = obj.get("method").and_then(Value::as_str) else {
        return has_id.then(|| jsonrpc_error(id_val, -32600, "Invalid Request: missing method"));
    };
    if !has_id { return None; }

    let id = id_val.unwrap_or(Value::Null);
    let params = obj.get("params").filter(|v| !v.is_null()).cloned().unwrap_or_else(|| json!({}));
    match method {
        "initialize" => {
            const SUPPORTED_VERSIONS: [&str; 4] = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"];
            let req_ver = params.get("protocolVersion").and_then(Value::as_str);
            let ver = req_ver
                .and_then(|rv| SUPPORTED_VERSIONS.into_iter().find(|&sv| sv == rv))
                .unwrap_or("2025-03-26");
            Some(jsonrpc_result(id, json!({
                "protocolVersion": ver,
                "capabilities": { "tools": {} },
                "serverInfo": { "name": SERVER_NAME, "version": SERVER_VERSION },
                "instructions": SERVER_INSTRUCTIONS
            })))
        }
        "ping" => Some(jsonrpc_result(id, json!({}))),
        "tools/list" => Some(jsonrpc_result(id, json!({ "tools": tool_definitions() }))),
        "resources/list" => Some(jsonrpc_result(id, json!({ "resources": [] }))),
        "resources/templates/list" => Some(jsonrpc_result(id, json!({ "resourceTemplates": [] }))),
        "prompts/list" => Some(jsonrpc_result(id, json!({ "prompts": [] }))),
        "tools/call" => {
            let Some(name) = params.get("name").and_then(Value::as_str) else {
                return Some(jsonrpc_error(Some(id), -32602, "Invalid params: missing tool 'name'"));
            };
            let args = params.get("arguments").filter(|v| !v.is_null()).cloned().unwrap_or_else(|| json!({}));
            match dispatch_tool(state, name, args).await {
                Ok(out) => {
                    let text = serde_json::to_string(&out.payload).unwrap_or_else(|_| out.payload.to_string());
                    Some(jsonrpc_result(id, json!({ "content": [{ "type": "text", "text": text }], "isError": out.is_error })))
                }
                Err((code, msg)) => Some(jsonrpc_error(Some(id), code, msg)),
            }
        }
        _ => Some(jsonrpc_error(Some(id), -32601, format!("Method not found: {method}"))),
    }
}

macro_rules! dispatch_tools {
    ($name:expr, $state:expr, $args:expr; $($tool:literal => $p:ty => $f:path),* $(,)?) => {
        match $name {
            $($tool => Ok($f($state, serde_json::from_value::<$p>($args).map_err(|e| (-32602, format!("Invalid params for {}: {e}", $tool)))?).await),)*
            _ => Err((-32601, format!("Unknown tool: {}", $name))),
        }
    };
}

async fn dispatch_tool(state: &AppState, name: &str, args: Value) -> Result<ToolOutcome, (i64, String)> {
    dispatch_tools!(name, state, args;
        "cad_doctor" => DoctorParams => tools::cad_doctor,
        "cad_session" => SessionParams => tools::cad_session,
        "cad_spec_init" => SpecInitParams => tools::cad_spec_init,
        "cad_run_script" => RunScriptParams => tools::cad_run_script,
        "cad_inspect" => InspectParams => tools::cad_inspect,
        "cad_verify" => VerifyParams => tools::cad_verify,
        "cad_render" => RenderParams => tools::cad_render,
        "cad_export" => ExportParams => tools::cad_export,
        "cad_drawing" => DrawingParams => tools::cad_drawing,
        "cad_finalize" => FinalizeParams => tools::cad_finalize,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::AppConfig;
    use crate::spec::{test_fixtures, SpecManager};

    #[tokio::test]
    async fn mcp_handshake_tools_list_notifications_and_spec_gate() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_mcp_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let cfg = AppConfig::default();
        let mgr = SpecManager::with_schema_value(tmp.clone(), cfg.clone(), &test_fixtures::embedded_schema()).unwrap();
        let state = AppState::with_spec_manager(tmp.clone(), cfg, mgr);

        let r1 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": { "protocolVersion": "2024-11-05" } })).await.unwrap();
        assert_eq!(r1["result"]["protocolVersion"], "2024-11-05");
        assert_eq!(r1["result"]["serverInfo"]["name"], "sworks-mcp");
        assert!(r1["result"]["instructions"].as_str().is_some_and(|s| s.contains("cad_spec_init") && s.contains("cad_drawing")));

        let r2 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {} })).await.unwrap();
        assert_eq!(r2["result"]["protocolVersion"], "2025-03-26");
        assert!(handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "method": "notifications/initialized" })).await.is_none());

        let r3 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 3, "method": "tools/list" })).await.unwrap();
        let tools = r3["result"]["tools"].as_array().unwrap();
        assert_eq!(tools.len(), 10);
        for t in tools {
            assert!(t["title"].as_str().is_some_and(|s| !s.is_empty()));
            assert!(t["annotations"]["readOnlyHint"].is_boolean());
            assert!(t["annotations"]["destructiveHint"].is_boolean());
            assert!(t["annotations"]["idempotentHint"].is_boolean());
            assert_eq!(t["annotations"]["openWorldHint"], false);
        }

        let r4 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": { "name": "cad_run_script", "arguments": { "kind": "part", "script": "print(1)" } } })).await.unwrap();
        assert_eq!(r4["result"]["isError"], true);
        let p: Value = serde_json::from_str(r4["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
        assert_eq!(p["code"], "SPEC_GATE_BLOCKED");

        let r5 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": { "name": "cad_spec_init", "arguments": { "spec": test_fixtures::valid_spec("mcp_test_task") } } })).await.unwrap();
        assert_eq!(r5["result"]["isError"], false);

        let r6 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 6, "method": "unknown/method" })).await.unwrap();
        assert_eq!(r6["error"]["code"], -32601);
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
