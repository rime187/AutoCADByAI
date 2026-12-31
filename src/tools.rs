use crate::config::{
    check_baseline_doctor_path, check_model_paths, check_spec_model_paths, config_file_path,
    path_is_within, resolve_model_file, runs_root, sanitize_stem_base, sanitize_task_stem,
    validate_path_no_traversal, validate_safe_id, AppConfig, PathLengthStatus,
};
use crate::runner::{runner_args, RunnerEnvelope, RunnerError, RunnerPool, ScratchScriptGuard};
use crate::session::{fast_offline_session_response, SwSessionLock};
use crate::spec::{atomic_write_string, SpecDoc, SpecGateError, SpecManager};
use crate::verify;
use chrono::Utc;
use serde::{Deserialize, Deserializer};
use serde_json::{json, Value};
use std::future::Future;
use std::path::{Path, PathBuf};
use std::sync::Arc;

#[derive(Clone)]
pub struct AppState {
    pub repo_root: PathBuf,
    pub config: AppConfig,
    pub spec_manager: Arc<SpecManager>,
    pub sw_lock: SwSessionLock,
    pub runner: Arc<RunnerPool>,
}

impl AppState {
    pub fn new(repo_root: PathBuf, config: AppConfig, use_worker: bool) -> Self {
        let spec_manager = Arc::new(SpecManager::new(repo_root.clone(), config.clone()));
        let sw_lock = SwSessionLock::new(&repo_root);
        Self { repo_root, config, spec_manager, sw_lock, runner: Arc::new(RunnerPool::new(use_worker)) }
    }

    #[cfg(test)]
    pub fn with_spec_manager(repo_root: PathBuf, config: AppConfig, spec_manager: SpecManager) -> Self {
        let sw_lock = SwSessionLock::new(&repo_root);
        Self { repo_root, config, spec_manager: Arc::new(spec_manager), sw_lock, runner: Arc::new(RunnerPool::new(false)) }
    }

    async fn run_py(&self, args: &[String], extra_env: &[(&str, String)], timeout: u64) -> anyhow::Result<(RunnerEnvelope, String)> {
        self.runner.run(&self.config, &self.repo_root, args, extra_env, timeout).await
    }
}

#[derive(Debug, Clone)]
pub struct ToolOutcome { pub is_error: bool, pub payload: Value }

impl ToolOutcome {
    pub fn ok(payload: Value) -> Self { Self { is_error: false, payload } }
    pub fn err(payload: Value) -> Self { Self { is_error: true, payload } }
    pub fn code_err(code: &str, msg: impl Into<String>) -> Self {
        Self::err(json!({ "ok": false, "code": code, "message": msg.into() }))
    }
    pub fn from_gate_error(e: SpecGateError) -> Self {
        Self::err(json!({
            "ok": false, "code": e.error_code, "error_code": e.error_code,
            "message": e.message, "remediation": e.remediation, "details": e.details,
        }))
    }
}

fn deser_opt_string_or_vec<'de, D: Deserializer<'de>>(d: D) -> std::result::Result<Option<Vec<String>>, D::Error> {
    let v = Option::<Value>::deserialize(d)?;
    match v {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => {
            if s.contains(',') {
                Ok(Some(s.split(',').map(|p| p.trim().to_string()).collect()))
            } else {
                Ok(Some(vec![s]))
            }
        }
        Some(Value::Array(arr)) => arr
            .into_iter()
            .map(|x| x.as_str().map(str::to_string).ok_or_else(|| serde::de::Error::custom("array items must be strings")))
            .collect::<std::result::Result<Vec<_>, _>>()
            .map(Some),
        _ => Err(serde::de::Error::custom("expected a string or array of strings")),
    }
}

#[derive(Debug, Deserialize)] pub struct DoctorParams { pub task_id: Option<String> }
#[derive(Debug, Deserialize)] pub struct SessionParams { pub action: String }
#[derive(Debug, Deserialize)] pub struct SpecInitParams { pub spec: Value }
#[derive(Debug, Deserialize)] pub struct RunScriptParams { pub kind: String, pub script: String, pub task_id: Option<String>, pub timeout_secs: Option<u64> }
#[derive(Debug, Deserialize)] pub struct InspectParams { pub file: String, #[serde(default)] pub include_interferences: bool, pub task_id: Option<String> }
#[derive(Debug, Deserialize)] pub struct VerifyParams { pub task_id: Option<String> }
#[derive(Debug, Deserialize)]
pub struct RenderParams {
    pub file: String,
    #[serde(default, deserialize_with = "deser_opt_string_or_vec")]
    pub views: Option<Vec<String>>,
    pub task_id: Option<String>,
}
#[derive(Debug, Deserialize)]
pub struct ExportParams {
    pub file: String,
    #[serde(default, deserialize_with = "deser_opt_string_or_vec")]
    pub formats: Option<Vec<String>>,
    pub verify_step: Option<bool>,
    pub task_id: Option<String>,
}
#[derive(Debug, Clone, Deserialize)]
pub struct DrawingParams {
    pub file: String,
    pub task_id: Option<String>,
    pub out_dir: Option<String>,
    #[serde(default)]
    pub pack: bool,
    pub standard: Option<String>,
    pub projection: Option<String>,
    pub sheet_size: Option<String>,
    pub scale: Option<String>,
    pub template: Option<String>,
    #[serde(default, deserialize_with = "deser_opt_string_or_vec")]
    pub views: Option<Vec<String>>,
    pub sections: Option<Vec<Value>>,
    pub details: Option<Vec<Value>>,
    #[serde(default, deserialize_with = "deser_opt_string_or_vec")]
    pub formats: Option<Vec<String>>,
    pub dxf_scale_1to1: Option<bool>,
    pub title_block: Option<Value>,
    pub notes: Option<Vec<String>>,
}
#[derive(Debug, Deserialize)] pub struct FinalizeParams { pub task_id: Option<String>, #[serde(default)] pub shutdown: bool }

async fn with_gated<F, Fut>(state: &AppState, task_id: Option<&str>, f: F) -> ToolOutcome
where
    F: FnOnce(String, PathBuf, PathBuf, SpecDoc) -> Fut,
    Fut: Future<Output = ToolOutcome>,
{
    if let Err(e) = state.spec_manager.enforce_gate(task_id) { return ToolOutcome::from_gate_error(e); }
    let lock = match state.sw_lock.acquire().await {
        Ok(l) => l,
        Err(e) => return ToolOutcome::code_err("LOCK_ERROR", e.to_string()),
    };
    let out = match state.spec_manager.enforce_gate(task_id) {
        Ok((tid, tdir, spath, sdoc)) => f(tid, tdir, spath, sdoc).await,
        Err(e) => ToolOutcome::from_gate_error(e),
    };
    lock.release().await;
    out
}

fn resolve_existing_file(state: &AppState, task_id: Option<&str>, file: &str) -> Result<PathBuf, ToolOutcome> {
    let p = resolve_model_file(&state.repo_root, &state.config, task_id, file)
        .map_err(|e| ToolOutcome::code_err("INVALID_PATH", e.to_string()))?;
    if !p.is_file() { return Err(ToolOutcome::code_err("FILE_NOT_FOUND", format!("Model file not found: {}", p.display()))); }
    Ok(p)
}

fn merge(mut base: Value, extra: Value) -> Value {
    if let (Some(dst), Some(src)) = (base.as_object_mut(), extra.as_object()) {
        for (k, v) in src { dst.insert(k.clone(), v.clone()); }
    }
    base
}

fn runner_to_outcome(res: anyhow::Result<(RunnerEnvelope, String)>, extra: Value) -> ToolOutcome {
    match res {
        Ok((env, _)) if env.ok => ToolOutcome::ok(merge(json!({ "ok": true, "data": env.data, "warnings": env.warnings }), extra)),
        Ok((env, stderr)) => ToolOutcome::err(merge(json!({ "ok": false, "error": env.error, "warnings": env.warnings, "stderr": non_empty(&stderr) }), extra)),
        Err(e) => ToolOutcome::err(merge(json!({ "ok": false, "code": "RUNNER_ERROR", "message": e.to_string() }), extra)),
    }
}

fn check_paths_not_exceeded(paths: &[PathBuf]) -> Result<(), ToolOutcome> {
    let mut unique: Vec<PathBuf> = Vec::with_capacity(paths.len());
    for p in paths {
        let key = p.display().to_string().to_ascii_lowercase();
        if !unique.iter().any(|u| u.display().to_string().to_ascii_lowercase() == key) {
            unique.push(p.clone());
        }
    }
    let pc = check_model_paths(&unique).map_err(|e| ToolOutcome::code_err("PATH_CHECK_ERROR", e.to_string()))?;
    if pc.status == PathLengthStatus::Fail {
        return Err(ToolOutcome::err(json!({
            "ok": false,
            "code": "MAX_PATH_EXCEEDED",
            "message": format!("Predicted path exceeds Win32 ANSI MAX_PATH (260 bytes): {} bytes (ACP={})", pc.max_bytes, pc.acp),
            "path_check": pc,
        })));
    }
    Ok(())
}

fn predicted_spec_drawing_paths(tdir: &Path, spec_doc: &SpecDoc, single_source: Option<&Path>, pack: bool) -> Vec<PathBuf> {
    let drawings_dir = tdir.join("drawings");
    let exports_dir = tdir.join("exports");
    let mut paths = Vec::new();
    if let Some(src) = single_source {
        paths.push(src.to_path_buf());
        let stem = src.file_stem().and_then(|s| s.to_str()).unwrap_or("model");
        paths.push(drawings_dir.join(format!("{stem}.SLDDRW")));
        let mut drw_id = stem.to_string();
        for sd in &spec_doc.drawings {
            if sd.target_id.eq_ignore_ascii_case(stem) || sd.id.eq_ignore_ascii_case(stem) {
                drw_id = sd.id.clone();
                paths.push(drawings_dir.join(format!("{}.SLDDRW", sd.id)));
            }
        }
        let is_asm = src.extension().and_then(|e| e.to_str()).is_some_and(|e| e.eq_ignore_ascii_case("sldasm"));
        if pack && is_asm {
            paths.push(exports_dir.join(format!("{drw_id}_pack.pdf")));
            for pt in &spec_doc.parts {
                paths.push(drawings_dir.join(format!("{}.SLDDRW", pt.id)));
            }
        }
    } else {
        for sd in &spec_doc.drawings {
            paths.push(drawings_dir.join(format!("{}.SLDDRW", sd.id)));
            if pack && sd.target_kind.eq_ignore_ascii_case("assembly") {
                paths.push(exports_dir.join(format!("{}_pack.pdf", sd.id)));
            }
        }
        for pt in &spec_doc.parts {
            paths.push(drawings_dir.join(format!("{}.SLDDRW", pt.id)));
        }
        for asm in &spec_doc.assemblies {
            paths.push(drawings_dir.join(format!("{}.SLDDRW", asm.id)));
            if pack {
                paths.push(exports_dir.join(format!("{}_pack.pdf", asm.id)));
            }
        }
    }
    paths
}

pub async fn cad_doctor(state: &AppState, params: DoctorParams) -> ToolOutcome {
    let resolved_task = state.spec_manager.active_existing_task_id(params.task_id.as_deref());
    let task_dir = resolved_task.as_deref().map(|tid| state.spec_manager.task_dir(tid));
    let sw_resolved = state.config.resolve_solidworks().ok();
    let sw_exe = sw_resolved.as_ref().map(|i| i.exe.clone()).unwrap_or_else(|| state.config.resolved_sw_exe());
    let python_resolved = state.config.resolved_python();
    let python_exe = Path::new(&python_resolved);
    let schema_ok = state.spec_manager.schema_loaded();

    let path_check = match (&resolved_task, task_dir.as_ref()) {
        (Some(tid), Some(tdir)) if tdir.join("spec.json").is_file() => state.spec_manager.enforce_gate(Some(tid))
            .map(|(_, _, _, d)| (
                d.parts.into_iter().map(|p| p.id).collect::<Vec<_>>(),
                d.assemblies.into_iter().map(|a| a.id).collect::<Vec<_>>(),
                d.drawings.into_iter().map(|drw| drw.id).collect::<Vec<_>>(),
            ))
            .map_or_else(
                |_| check_baseline_doctor_path(&state.repo_root, &state.config),
                |(ps, asms, drws)| check_spec_model_paths(&state.repo_root, &state.config, tid, &ps, &asms, &drws),
            ),
        _ => check_baseline_doctor_path(&state.repo_root, &state.config),
    };
    let (path_val, path_ok) = match path_check {
        Ok(pc) => (serde_json::to_value(&pc).unwrap_or(Value::Null), pc.status != PathLengthStatus::Fail),
        Err(e) => (json!({ "error": e.to_string() }), false),
    };

    let (py_ok, sw_ok) = (python_exe.is_file(), sw_exe.is_file());
    let (runner_ok, runner_data, runner_err) = if py_ok {
        let pairs: Vec<_> = task_dir.iter().map(|d| ("--task-dir", d.display().to_string())).collect();
        let args = runner_args(&state.repo_root, "doctor", &pairs, &[]);
        match state.run_py(&args, &[], state.config.python_timeout_secs.min(60)).await {
            Ok((env, _)) => (env.ok, env.data, env.error),
            Err(e) => (false, None, Some(RunnerError { code: "RUNNER_ERROR".into(), message: e.to_string(), traceback: None })),
        }
    } else {
        (false, None, Some(RunnerError { code: "PYTHON_MISSING".into(), message: format!("Python executable not found at {}", python_exe.display()), traceback: None }))
    };

    let ok = py_ok && sw_ok && schema_ok && path_ok && runner_ok;
    let payload = json!({
        "ok": ok, "repo_root": state.repo_root.display().to_string(),
        "config_path": config_file_path(&state.repo_root).display().to_string(), "active_task": resolved_task,
        "rust_checks": {
            "python_exists": py_ok, "python_config": state.config.python, "python_path": python_resolved,
            "solidworks_version_config": state.config.solidworks_version,
            "solidworks_year": sw_resolved.as_ref().and_then(|i| i.year),
            "solidworks_prog_id": sw_resolved.as_ref().map(|i| i.prog_id.as_str()),
            "supported_solidworks_versions": "2021-2026",
            "solidworks_exe_exists": sw_ok, "solidworks_exe": sw_exe.display().to_string(), "schema_loaded": schema_ok,
        },
        "path_check": path_val, "python_doctor": runner_data, "error": runner_err,
    });
    if ok { ToolOutcome::ok(payload) } else { ToolOutcome::err(payload) }
}

pub async fn cad_session(state: &AppState, params: SessionParams) -> ToolOutcome {
    let action = params.action.trim().to_ascii_lowercase();
    if !matches!(action.as_str(), "start" | "status" | "recycle" | "shutdown") {
        return ToolOutcome::code_err("INVALID_PARAMS", format!("Invalid session action '{}'; expected start|status|recycle|shutdown", params.action));
    }
    let sw_exe = state.config.resolved_sw_exe();
    if action == "status" {
        if let Some(data) = fast_offline_session_response(&state.repo_root, &sw_exe, "status") {
            return ToolOutcome::ok(json!({ "ok": true, "action": "status", "data": data, "warnings": [] }));
        }
    }
    let lock = if action != "status" {
        match state.sw_lock.acquire().await { Ok(g) => Some(g), Err(e) => return ToolOutcome::code_err("LOCK_ERROR", e.to_string()) }
    } else { None };
    let out = if let Some(data) = fast_offline_session_response(&state.repo_root, &sw_exe, &action) {
        ToolOutcome::ok(json!({ "ok": true, "action": action, "data": data, "warnings": [] }))
    } else {
        let args = runner_args(&state.repo_root, "session", &[("--action", action.clone())], &[]);
        let timeout = state.config.sw_connect_timeout_secs.max(state.config.python_timeout_secs);
        runner_to_outcome(state.run_py(&args, &[], timeout).await, json!({ "action": action }))
    };
    if let Some(g) = lock { g.release().await; }
    out
}

pub async fn cad_spec_init(state: &AppState, params: SpecInitParams) -> ToolOutcome {
    let input = match state.spec_manager.parse_spec_input(&params.spec) {
        Ok(i) => i,
        Err(e) => return ToolOutcome::code_err("INVALID_PARAMS", e.to_string()),
    };
    match state.spec_manager.init_spec(input) {
        Ok(r) => ToolOutcome::ok(json!({
            "ok": true, "task_id": r.task_id, "task_dir": r.task_dir, "spec_path": r.spec_path,
            "part_ids": r.part_ids, "assembly_ids": r.assembly_ids, "drawing_ids": r.drawing_ids,
            "path_check": r.path_check,
        })),
        Err(e) => ToolOutcome::from_gate_error(e),
    }
}

pub async fn cad_run_script(state: &AppState, params: RunScriptParams) -> ToolOutcome {
    let kind = params.kind.trim().to_ascii_lowercase();
    if !matches!(kind.as_str(), "part" | "assembly" | "drawing") {
        return ToolOutcome::code_err("INVALID_PARAMS", format!("Invalid kind '{}'; expected 'part', 'assembly', or 'drawing'", params.kind));
    }
    if params.script.trim().is_empty() { return ToolOutcome::code_err("INVALID_PARAMS", "script cannot be empty"); }

    with_gated(state, params.task_id.as_deref(), |task_id, task_dir, spec_path, _| async move {
        let drawings_dir = task_dir.join("drawings");
        if let Err(e) = std::fs::create_dir_all(&drawings_dir) {
            return ToolOutcome::code_err("IO_ERROR", e.to_string());
        }
        let guard = match ScratchScriptGuard::create(&task_dir, &params.script) {
            Ok(g) => g,
            Err(e) => return ToolOutcome::code_err("SCRATCH_ERROR", e.to_string()),
        };
        let extra_env = [
            ("SWORKS_RUN_DIR", task_dir.display().to_string()),
            ("SWORKS_MODELS_DIR", task_dir.join("models").display().to_string()),
            ("SWORKS_DRAWINGS_DIR", drawings_dir.display().to_string()),
            ("SWORKS_SPEC_PATH", spec_path.display().to_string()),
            ("SWORKS_KIND", kind.clone()),
            ("SWORKS_TASK_ID", task_id.clone()),
            ("SW_CAD_RUN_DIR", task_dir.display().to_string()),
            ("SW_CAD_MODELS_DIR", task_dir.join("models").display().to_string()),
            ("SW_CAD_DRAWINGS_DIR", drawings_dir.display().to_string()),
            ("SW_CAD_SPEC_PATH", spec_path.display().to_string()),
            ("SW_CAD_KIND", kind.clone()),
            ("SW_CAD_TASK_ID", task_id.clone()),
        ];
        let args = runner_args(&state.repo_root, "run-script", &[
            ("--kind", kind.clone()), ("--script", guard.script_path().display().to_string()),
            ("--task-dir", task_dir.display().to_string()), ("--spec", spec_path.display().to_string()),
        ], &[]);
        let timeout = params.timeout_secs.unwrap_or(state.config.python_timeout_secs);
        match state.run_py(&args, &extra_env, timeout).await {
            Ok((env, _)) if env.ok => match guard.mark_success() {
                Ok(()) => ToolOutcome::ok(json!({ "ok": true, "task_id": task_id, "kind": kind, "data": env.data, "warnings": env.warnings })),
                Err(e) => ToolOutcome::code_err("SCRATCH_CLEANUP_ERROR", e.to_string()),
            },
            Ok((env, stderr)) => ToolOutcome::err(json!({
                "ok": false, "task_id": task_id, "kind": kind, "error": env.error, "warnings": env.warnings,
                "stderr": non_empty(&stderr), "last_failed_script": guard.mark_failure().ok().map(|p| p.display().to_string()),
            })),
            Err(e) => ToolOutcome::err(json!({
                "ok": false, "code": "RUNNER_ERROR", "task_id": task_id, "kind": kind, "message": e.to_string(),
                "last_failed_script": guard.mark_failure().ok().map(|p| p.display().to_string()),
            })),
        }
    }).await
}

pub async fn cad_inspect(state: &AppState, params: InspectParams) -> ToolOutcome {
    if let Err(e) = validate_path_no_traversal(&params.file) {
        return ToolOutcome::code_err("INVALID_PATH", e.to_string());
    }
    let file = if let Some(raw_tid) = params.task_id.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        if let Err(e) = validate_safe_id(raw_tid, "task_id") {
            return ToolOutcome::code_err("INVALID_PATH", e.to_string());
        }
        match resolve_existing_file(state, Some(raw_tid), &params.file) {
            Ok(p) => p,
            Err(o) => return o,
        }
    } else {
        let active_tid = state.spec_manager.active_existing_task_id(None);
        match active_tid
            .as_deref()
            .and_then(|tid| resolve_existing_file(state, Some(tid), &params.file).ok())
        {
            Some(p) => p,
            None => match resolve_existing_file(state, None, &params.file) {
                Ok(p) => p,
                Err(o) => return o,
            },
        }
    };
    if let Err(o) = check_paths_not_exceeded(std::slice::from_ref(&file)) {
        return o;
    }
    let lock = match state.sw_lock.acquire().await { Ok(l) => l, Err(e) => return ToolOutcome::code_err("LOCK_ERROR", e.to_string()) };
    let args = runner_args(&state.repo_root, "inspect", &[("--file", file.display().to_string())], &[("--include-interferences", params.include_interferences)]);
    let out = runner_to_outcome(state.run_py(&args, &[], state.config.python_timeout_secs).await, json!({ "file": file.display().to_string() }));
    lock.release().await;
    out
}

pub async fn cad_verify(state: &AppState, params: VerifyParams) -> ToolOutcome {
    with_gated(state, params.task_id.as_deref(), |task_id, task_dir, spec_path, spec_doc| async move {
        let args = runner_args(&state.repo_root, "verify-readback", &[
            ("--task-dir", task_dir.display().to_string()), ("--spec", spec_path.display().to_string()),
        ], &[]);
        match state.run_py(&args, &[], state.config.python_timeout_secs).await {
            Ok((env, stderr)) if !env.ok => {
                let msg = env.error.as_ref().map(|e| format!("[{}] {}", e.code, e.message)).unwrap_or_else(|| "verify-readback failed".into());
                ToolOutcome::err(json!({ "ok": false, "task_id": task_id, "error": env.error, "message": msg, "warnings": env.warnings, "stderr": non_empty(&stderr) }))
            }
            Ok((env, _)) => match verify::evaluate_and_write_report(&spec_doc, &env.data.unwrap_or_else(|| json!({})), &task_dir) {
                Ok(report) => ToolOutcome::ok(json!({
                    "ok": report.passed, "passed": report.passed, "task_id": task_id,
                    "interference_images": report.interference_images, "report": report, "warnings": env.warnings,
                })),
                Err(e) => ToolOutcome::err(json!({ "ok": false, "code": "VERIFY_REPORT_ERROR", "task_id": task_id, "message": e.to_string() })),
            },
            Err(e) => ToolOutcome::err(json!({ "ok": false, "code": "RUNNER_ERROR", "task_id": task_id, "message": e.to_string() })),
        }
    }).await
}

pub async fn cad_render(state: &AppState, params: RenderParams) -> ToolOutcome {
    let views = params.views.filter(|v| !v.is_empty()).unwrap_or_else(|| ["iso", "front", "top", "right"].map(String::from).into());
    if let Some(bad) = views.iter().find(|v| !matches!(v.to_ascii_lowercase().as_str(), "iso" | "front" | "back" | "left" | "right" | "top" | "bottom")) {
        return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported view '{bad}'; expected iso|front|back|left|right|top|bottom"));
    }
    if let Err(e) = validate_path_no_traversal(&params.file) { return ToolOutcome::code_err("INVALID_PATH", e.to_string()); }

    with_gated(state, params.task_id.as_deref(), |task_id, task_dir, _, _| async move {
        let file = match resolve_existing_file(state, Some(&task_id), &params.file) { Ok(p) => p, Err(o) => return o };
        let out_dir = task_dir.join("images");
        if let Err(e) = std::fs::create_dir_all(&out_dir) { return ToolOutcome::code_err("IO_ERROR", e.to_string()); }
        let mut args = runner_args(&state.repo_root, "render", &[("--file", file.display().to_string()), ("--out-dir", out_dir.display().to_string())], &[]);
        args.push("--views".into());
        args.extend(views);
        runner_to_outcome(state.run_py(&args, &[], state.config.python_timeout_secs).await, json!({ "task_id": task_id, "file": file.display().to_string() }))
    }).await
}

pub async fn cad_export(state: &AppState, params: ExportParams) -> ToolOutcome {
    if let Err(e) = validate_path_no_traversal(&params.file) {
        return ToolOutcome::code_err("INVALID_PATH", e.to_string());
    }
    let is_drawing = params.file.trim().to_ascii_lowercase().ends_with(".slddrw");
    if is_drawing {
        let formats: Vec<String> = params
            .formats
            .filter(|f| !f.is_empty())
            .map(|v| v.into_iter().map(|s| s.trim().to_ascii_lowercase()).collect())
            .unwrap_or_else(|| vec!["pdf".into(), "dxf".into()]);
        if let Some(bad) = formats.iter().find(|f| !matches!(f.as_str(), "pdf" | "dxf" | "dwg" | "png")) {
            return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported drawing export format '{bad}'; expected pdf|dxf|dwg|png"));
        }
        if params.task_id.is_some() {
            return with_gated(state, params.task_id.as_deref(), |task_id, task_dir, _, _| async move {
                let file = match resolve_existing_file(state, Some(&task_id), &params.file) { Ok(p) => p, Err(o) => return o };
                let out_dir = task_dir.join("exports");
                run_drawing_export(state, &file, &out_dir, formats, json!({ "task_id": task_id, "file": file.display().to_string() })).await
            }).await;
        }
        let lock = match state.sw_lock.acquire().await {
            Ok(l) => l,
            Err(e) => return ToolOutcome::code_err("LOCK_ERROR", e.to_string()),
        };
        let linked = state.spec_manager.enforce_gate(None).ok().and_then(|(tid, tdir, _, _)| {
            let cand = resolve_model_file(&state.repo_root, &state.config, Some(&tid), &params.file).ok()?;
            (cand.is_file() && path_is_within(&cand, &tdir)).then_some((tid, tdir, cand))
        });
        let out = if let Some((tid, tdir, cand)) = linked {
            let out_dir = tdir.join("exports");
            run_drawing_export(state, &cand, &out_dir, formats, json!({ "task_id": tid, "file": cand.display().to_string() })).await
        } else {
            let active_tid = state.spec_manager.active_existing_task_id(None);
            match resolve_existing_file(state, None, &params.file)
                .or_else(|e| match active_tid.as_deref() {
                    Some(tid) => resolve_existing_file(state, Some(tid), &params.file),
                    None => Err(e),
                })
            {
                Ok(file) => {
                    let parent = file.parent().unwrap_or(&state.repo_root);
                    let out_dir = if parent.file_name().and_then(|n| n.to_str()).is_some_and(|n| n.eq_ignore_ascii_case("drawings")) {
                        parent.parent().unwrap_or(parent).join("exports")
                    } else {
                        parent.join("exports")
                    };
                    run_drawing_export(state, &file, &out_dir, formats, json!({ "file": file.display().to_string() })).await
                }
                Err(o) => o,
            }
        };
        lock.release().await;
        return out;
    }

    let formats: Vec<String> = params.formats.filter(|f| !f.is_empty())
        .map(|v| v.into_iter().map(|s| s.to_ascii_lowercase()).collect()).unwrap_or_else(|| vec!["step".into()]);
    if let Some(bad) = formats.iter().find(|f| !matches!(f.as_str(), "step" | "stl")) {
        return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported export format '{bad}'; 3D models support step, stl"));
    }

    with_gated(state, params.task_id.as_deref(), |task_id, task_dir, _, _| async move {
        let file = match resolve_existing_file(state, Some(&task_id), &params.file) { Ok(p) => p, Err(o) => return o };
        let verify_step = params.verify_step.unwrap_or(true);
        let out_dir = task_dir.join("exports");
        if let Err(e) = std::fs::create_dir_all(&out_dir) { return ToolOutcome::code_err("IO_ERROR", e.to_string()); }
        let mut args = runner_args(&state.repo_root, "export", &[("--file", file.display().to_string()), ("--out-dir", out_dir.display().to_string())], &[]);
        args.push("--formats".into());
        args.extend(formats);
        args.extend(["--verify-step".into(), if verify_step { "true" } else { "false" }.into()]);
        let extra = json!({ "task_id": task_id, "file": file.display().to_string() });
        match state.run_py(&args, &[], state.config.python_timeout_secs).await {
            Ok((env, _)) if env.ok && has_failed_step_check(verify_step, env.data.as_ref()) => {
                ToolOutcome::err(merge(json!({ "ok": false, "code": "STEP_CHECK_FAILED", "data": env.data, "warnings": env.warnings }), extra))
            }
            other => runner_to_outcome(other, extra),
        }
    }).await
}

async fn run_drawing_export(state: &AppState, file: &Path, out_dir: &Path, formats: Vec<String>, extra: Value) -> ToolOutcome {
    let stem = file.file_stem().and_then(|s| s.to_str()).unwrap_or("drawing");
    let mut check_targets = Vec::with_capacity(formats.len() + 1);
    check_targets.push(file.to_path_buf());
    for fmt in &formats {
        check_targets.push(out_dir.join(format!("{stem}.{fmt}")));
    }
    if let Err(o) = check_paths_not_exceeded(&check_targets) {
        return o;
    }
    if let Err(e) = std::fs::create_dir_all(out_dir) {
        return ToolOutcome::code_err("IO_ERROR", e.to_string());
    }
    let mut args = runner_args(&state.repo_root, "export", &[("--file", file.display().to_string()), ("--out-dir", out_dir.display().to_string())], &[]);
    args.push("--formats".into());
    args.extend(formats);
    args.extend(["--verify-step".into(), "false".into()]);
    match state.run_py(&args, &[], state.config.python_timeout_secs).await {
        Ok((env, _)) if env.ok && has_failed_drawing_check(env.data.as_ref()) => {
            ToolOutcome::err(merge(json!({ "ok": false, "code": "DRAWING_CHECK_FAILED", "data": env.data, "warnings": env.warnings }), extra))
        }
        other => runner_to_outcome(other, extra),
    }
}

fn is_supported_drawing_source(path: &Path) -> bool {
    path.extension()
        .and_then(|e| e.to_str())
        .is_some_and(|e| matches!(e.to_ascii_lowercase().as_str(), "sldprt" | "sldasm" | "step" | "stp"))
}

pub async fn cad_drawing(state: &AppState, params: DrawingParams) -> ToolOutcome {
    if params.file.trim().is_empty() {
        return ToolOutcome::code_err("INVALID_PATH", "File path cannot be empty");
    }
    let is_all = params.file.trim().eq_ignore_ascii_case("all");
    if !is_all {
        if let Err(e) = validate_path_no_traversal(&params.file) {
            return ToolOutcome::code_err("INVALID_PATH", e.to_string());
        }
    }
    let raw_file = params.file.trim();
    if let Some(od) = params.out_dir.as_deref() {
        if let Err(e) = validate_path_no_traversal(od) {
            return ToolOutcome::code_err("INVALID_PATH", e.to_string());
        }
    }
    if let Some(tpl) = params.template.as_deref() {
        if let Err(e) = validate_path_no_traversal(tpl) {
            return ToolOutcome::code_err("INVALID_PATH", e.to_string());
        }
    }

    let standard = params
        .standard
        .as_deref()
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "gb".into());
    if !matches!(standard.as_str(), "gb" | "iso" | "ansi") {
        return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported standard '{standard}'; expected gb|iso|ansi"));
    }

    let projection = match params.projection.as_deref().map(|s| s.trim().to_ascii_lowercase()).filter(|s| !s.is_empty()) {
        None => None,
        Some(p) if matches!(p.as_str(), "first_angle" | "third_angle") => Some(p),
        Some(bad) => return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported projection '{bad}'; expected first_angle|third_angle")),
    };

    let sheet_size = match params.sheet_size.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        None => "auto".into(),
        Some(s) if s.eq_ignore_ascii_case("auto") => "auto".into(),
        Some(s) => {
            let up = s.to_ascii_uppercase();
            if !matches!(up.as_str(), "A4" | "A3" | "A2" | "A1" | "A0") {
                return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported sheet_size '{s}'; expected auto|A4|A3|A2|A1|A0"));
            }
            up
        }
    };

    let scale = params
        .scale
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("auto")
        .to_string();

    let normalized_views = match params.views.as_ref().filter(|v| !v.is_empty()) {
        None => None,
        Some(vs) => {
            let mut out = Vec::with_capacity(vs.len());
            for v in vs {
                let low = v.trim().to_ascii_lowercase();
                if !matches!(low.as_str(), "auto" | "front" | "back" | "top" | "bottom" | "left" | "right" | "iso") {
                    return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported view '{v}'; expected auto|front|back|top|bottom|left|right|iso"));
                }
                out.push(low);
            }
            Some(out)
        }
    };

    let formats: Vec<String> = match params.formats.as_ref().filter(|f| !f.is_empty()) {
        None => vec!["slddrw".into(), "pdf".into(), "dxf".into(), "png".into()],
        Some(fs) => {
            let mut out = Vec::with_capacity(fs.len());
            for f in fs {
                let low = f.trim().to_ascii_lowercase();
                if !matches!(low.as_str(), "slddrw" | "pdf" | "dxf" | "dwg" | "png") {
                    return ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported drawing format '{f}'; expected slddrw|pdf|dxf|dwg|png"));
                }
                out.push(low);
            }
            out
        }
    };
    let dxf_scale_1to1 = params.dxf_scale_1to1.unwrap_or(true);

    if params.task_id.is_some() || is_all {
        if let Err(e) = state.spec_manager.enforce_gate(params.task_id.as_deref()) {
            return ToolOutcome::from_gate_error(e);
        }
    }

    let lock = match state.sw_lock.acquire().await {
        Ok(l) => l,
        Err(e) => return ToolOutcome::code_err("LOCK_ERROR", e.to_string()),
    };

    let resolved_ctx: Result<(Option<String>, PathBuf, Option<PathBuf>, String), ToolOutcome> = (|| {
        if params.task_id.is_some() || is_all {
            let (tid, tdir, spath, sdoc) = state.spec_manager.enforce_gate(params.task_id.as_deref()).map_err(ToolOutcome::from_gate_error)?;
            let resolved_file = if is_all {
                check_paths_not_exceeded(&predicted_spec_drawing_paths(&tdir, &sdoc, None, params.pack))?;
                "all".to_string()
            } else {
                if !is_supported_drawing_source(Path::new(raw_file)) {
                    return Err(ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported 3D source file '{raw_file}'; expected .SLDPRT, .SLDASM, .STEP, or .STP")));
                }
                let src = resolve_existing_file(state, Some(&tid), raw_file)?;
                check_paths_not_exceeded(&predicted_spec_drawing_paths(&tdir, &sdoc, Some(&src), params.pack))?;
                src.display().to_string()
            };
            for sub in ["models", "drawings", "exports", "images", ".scratch"] {
                std::fs::create_dir_all(tdir.join(sub)).map_err(|e| ToolOutcome::code_err("IO_ERROR", e.to_string()))?;
            }
            return Ok((Some(tid), tdir, Some(spath), resolved_file));
        }

        if !is_supported_drawing_source(Path::new(raw_file)) {
            return Err(ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported 3D source file '{raw_file}'; expected .SLDPRT, .SLDASM, .STEP, or .STP")));
        }

        if params.out_dir.is_none() {
            if let Ok((active_tid, active_tdir, active_spath, active_sdoc)) = state.spec_manager.enforce_gate(None) {
                if let Ok(cand) = resolve_model_file(&state.repo_root, &state.config, Some(&active_tid), raw_file) {
                    if cand.is_file() && path_is_within(&cand, &active_tdir) {
                        check_paths_not_exceeded(&predicted_spec_drawing_paths(&active_tdir, &active_sdoc, Some(&cand), params.pack))?;
                        for sub in ["models", "drawings", "exports", "images", ".scratch"] {
                            std::fs::create_dir_all(active_tdir.join(sub)).map_err(|e| ToolOutcome::code_err("IO_ERROR", e.to_string()))?;
                        }
                        return Ok((Some(active_tid), active_tdir, Some(active_spath), cand.display().to_string()));
                    }
                }
            }
        }

        // Standalone Spec-free mode
        let src_file = resolve_existing_file(state, None, raw_file)?;
        if !is_supported_drawing_source(&src_file) {
            return Err(ToolOutcome::code_err("INVALID_PARAMS", format!("Unsupported 3D source file '{}'; expected .SLDPRT, .SLDASM, .STEP, or .STP", src_file.display())));
        }
        let raw_stem = src_file.file_stem().and_then(|s| s.to_str()).unwrap_or("model");
        let safe_stem = sanitize_stem_base(raw_stem);
        let safe_task_name = sanitize_task_stem(raw_stem);
        let task_dir = match params.out_dir.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
            Some(od) => {
                let p = Path::new(od);
                if p.is_absolute() { p.to_path_buf() } else { state.repo_root.join(p) }
            }
            None => runs_root(&state.repo_root, &state.config).join(&safe_task_name),
        };

        let mut check_targets = vec![
            src_file.clone(),
            task_dir.join("drawings").join(format!("{safe_stem}.SLDDRW")),
        ];
        if raw_stem != safe_stem && !raw_stem.is_empty() {
            check_targets.push(task_dir.join("drawings").join(format!("{raw_stem}.SLDDRW")));
        }
        if params.pack {
            check_targets.push(task_dir.join("exports").join(format!("{safe_stem}_pack.pdf")));
        }
        check_paths_not_exceeded(&check_targets)?;
        for sub in ["models", "drawings", "exports", "images", ".scratch"] {
            std::fs::create_dir_all(task_dir.join(sub)).map_err(|e| ToolOutcome::code_err("IO_ERROR", e.to_string()))?;
        }
        Ok((None, task_dir, None, src_file.display().to_string()))
    })();

    let (task_id_opt, task_dir, spec_path_opt, resolved_file) = match resolved_ctx {
        Ok(ctx) => ctx,
        Err(out) => {
            lock.release().await;
            return out;
        }
    };

    let resolved_template = params.template.as_deref().map(str::trim).filter(|s| !s.is_empty()).map(|t| {
        let p = Path::new(t);
        if p.is_absolute() {
            p.display().to_string()
        } else {
            let cand = state.repo_root.join(p);
            if cand.exists() { cand.display().to_string() } else { t.to_string() }
        }
    });

    let mut opts = serde_json::Map::new();
    opts.insert("pack".into(), Value::Bool(params.pack));
    opts.insert("standard".into(), Value::String(standard));
    if let Some(proj) = projection {
        opts.insert("projection".into(), Value::String(proj));
    }
    opts.insert("sheet_size".into(), Value::String(sheet_size));
    opts.insert("scale".into(), Value::String(scale));
    if let Some(tpl) = resolved_template {
        opts.insert("template".into(), Value::String(tpl));
    }
    if let Some(vs) = normalized_views {
        opts.insert("views".into(), json!(vs));
    }
    if let Some(secs) = params.sections {
        opts.insert("sections".into(), Value::Array(secs));
    }
    if let Some(dets) = params.details {
        opts.insert("details".into(), Value::Array(dets));
    }
    opts.insert("formats".into(), json!(formats));
    opts.insert("dxf_scale_1to1".into(), Value::Bool(dxf_scale_1to1));
    if let Some(tb) = params.title_block {
        opts.insert("title_block".into(), tb);
    }
    if let Some(notes) = params.notes {
        opts.insert("notes".into(), json!(notes));
    }
    let params_json = Value::Object(opts).to_string();

    let mut pairs = vec![
        ("--file", resolved_file),
        ("--task-dir", task_dir.display().to_string()),
        ("--params-json", params_json),
    ];
    if let Some(sp) = spec_path_opt {
        pairs.push(("--spec", sp.display().to_string()));
    }
    let args = runner_args(&state.repo_root, "drawing", &pairs, &[]);
    let py_res = state.run_py(&args, &[], state.config.python_timeout_secs).await;
    lock.release().await;

    let extra = json!({
        "task_id": task_id_opt,
        "task_dir": task_dir.display().to_string(),
    });
    match py_res {
        Ok((env, _)) if env.ok && has_failed_drawing_check(env.data.as_ref()) => ToolOutcome::err(merge(
            json!({ "ok": false, "code": "DRAWING_CHECK_FAILED", "data": env.data, "warnings": env.warnings }),
            extra,
        )),
        other => runner_to_outcome(other, extra),
    }
}

pub async fn cad_finalize(state: &AppState, params: FinalizeParams) -> ToolOutcome {
    with_gated(state, params.task_id.as_deref(), |task_id, task_dir, spec_path, spec_doc| async move {
        let sw_exe = state.config.resolved_sw_exe();
        let act = if params.shutdown { "shutdown" } else { "status" };
        if let Some(off) = fast_offline_session_response(&state.repo_root, &sw_exe, act) {
            let rdata = Some(json!({
                "closed_docs": 0, "prefs_restored": off["prefs_restored"], "cwd_released": false, "shutdown": params.shutdown,
            }));
            return match finalize_workspace(&state.spec_manager, &task_id, &task_dir, &spec_path, &spec_doc.meta.name, params.shutdown, rdata) {
                Ok(p) => ToolOutcome::ok(merge(p, json!({ "warnings": [] }))),
                Err((code, msg)) => ToolOutcome::err(json!({ "ok": false, "code": code, "task_id": task_id, "message": msg })),
            };
        }
        let args = runner_args(&state.repo_root, "finalize", &[("--task-dir", task_dir.display().to_string())], &[("--shutdown", params.shutdown)]);
        match state.run_py(&args, &[], state.config.python_timeout_secs).await {
            Ok((env, stderr)) if !env.ok => ToolOutcome::err(json!({ "ok": false, "task_id": task_id, "error": env.error, "warnings": env.warnings, "stderr": non_empty(&stderr) })),
            Ok((env, _)) => match finalize_workspace(&state.spec_manager, &task_id, &task_dir, &spec_path, &spec_doc.meta.name, params.shutdown, env.data) {
                Ok(p) => ToolOutcome::ok(merge(p, json!({ "warnings": env.warnings }))),
                Err((code, msg)) => ToolOutcome::err(json!({ "ok": false, "code": code, "task_id": task_id, "message": msg })),
            },
            Err(e) => ToolOutcome::err(json!({ "ok": false, "code": "RUNNER_ERROR", "task_id": task_id, "message": e.to_string() })),
        }
    }).await
}

pub(crate) fn finalize_workspace(
    spec_manager: &SpecManager, task_id: &str, task_dir: &Path, spec_path: &Path,
    spec_name: &str, shutdown: bool, runner_data: Option<Value>,
) -> Result<Value, (&'static str, String)> {
    let scratch_dir = task_dir.join(".scratch");
    if scratch_dir.exists() {
        std::fs::remove_dir_all(&scratch_dir).map_err(|e| ("SCRATCH_CLEANUP_ERROR", format!("Failed to remove {}: {e}", scratch_dir.display())))?;
    }
    let manifest_path = task_dir.join("manifest.json");
    let manifest_val = json!({
        "task_id": task_id, "name": spec_name, "finalized_at": Utc::now().to_rfc3339(),
        "spec_path": spec_path.display().to_string(), "scratch_removed": !scratch_dir.exists(), "shutdown": shutdown,
        "artifacts": {
            "models": list_files_rel(task_dir, "models"),
            "drawings": list_files_rel(task_dir, "drawings"),
            "exports": list_files_rel(task_dir, "exports"),
            "checks": list_files_rel(task_dir, "checks"),
            "images": list_files_rel(task_dir, "images"),
        },
        "runner": runner_data,
    });
    atomic_write_string(&manifest_path, &serde_json::to_string_pretty(&manifest_val).unwrap_or_default())
        .map_err(|e| ("MANIFEST_WRITE_ERROR", e.to_string()))?;
    let cleared = spec_manager.clear_active_task_if_matches(task_id).unwrap_or(false);
    Ok(json!({
        "ok": true, "task_id": task_id, "manifest_path": manifest_path.display().to_string(),
        "scratch_removed": !scratch_dir.exists(), "active_task_cleared": cleared, "shutdown": shutdown, "runner": manifest_val["runner"],
    }))
}

fn list_files_rel(task_dir: &Path, sub: &str) -> Vec<String> {
    let mut out = Vec::new();
    let base = task_dir.join(sub);
    if base.is_dir() { collect_files(&base, task_dir, &mut out); out.sort(); }
    out
}

fn collect_files(dir: &Path, root: &Path, out: &mut Vec<String>) {
    if let Ok(entries) = std::fs::read_dir(dir) {
        for p in entries.flatten().map(|e| e.path()) {
            if p.is_dir() { collect_files(&p, root, out); }
            else if let Ok(rel) = p.strip_prefix(root) { out.push(rel.display().to_string().replace('\\', "/")); }
        }
    }
}

fn has_failed_step_check(verify_step: bool, data: Option<&Value>) -> bool {
    verify_step && data.and_then(|d| d.get("exports")).and_then(Value::as_array).is_some_and(|arr| {
        arr.iter().any(|item| item.get("format").and_then(Value::as_str) == Some("step")
            && item.get("step_check").and_then(|sc| sc.get("passed").or_else(|| sc.get("ok"))).and_then(Value::as_bool) == Some(false))
    })
}

fn is_drawing_check_failed(chk: &Value) -> bool {
    chk.get("passed").or_else(|| chk.get("ok")).and_then(Value::as_bool) == Some(false)
}

fn has_failed_drawing_check(data: Option<&Value>) -> bool {
    let Some(d) = data else { return false; };
    if d.get("drawing_check").is_some_and(is_drawing_check_failed) {
        return true;
    }
    let exports_bad = d.get("exports").and_then(Value::as_array).is_some_and(|arr| {
        arr.iter().any(|item| item.get("drawing_check").is_some_and(is_drawing_check_failed))
    });
    let drawings_bad = d.get("drawings").and_then(Value::as_array).is_some_and(|arr| {
        arr.iter().any(|item| item.get("drawing_check").is_some_and(is_drawing_check_failed))
    });
    exports_bad || drawings_bad
}

fn non_empty(s: &str) -> Option<&str> { let t = s.trim(); (!t.is_empty()).then_some(t) }

#[cfg(test)]
mod tests {
    use super::*;
    use crate::spec::{test_fixtures, SpecInput};

    #[test]
    fn finalize_removes_scratch_writes_manifest_and_clears_active_task() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_fin_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let mgr = SpecManager::with_schema_value(tmp.clone(), AppConfig::default(), &test_fixtures::embedded_schema()).unwrap();
        let init = mgr.init_spec(SpecInput::Json(test_fixtures::valid_spec("fin_demo"))).unwrap();
        let (task_dir, spec_path) = (PathBuf::from(&init.task_dir), PathBuf::from(&init.spec_path));

        std::fs::write(task_dir.join(".scratch/last_failed.py"), "err").unwrap();
        std::fs::write(task_dir.join("models/bracket.SLDPRT"), "part").unwrap();
        std::fs::write(task_dir.join("drawings/bracket.SLDDRW"), "drw").unwrap();
        let res = finalize_workspace(&mgr, "fin_demo", &task_dir, &spec_path, "Demo", false, Some(json!({"prefs_restored": true}))).unwrap();
        assert_eq!(res["ok"], true);
        assert_eq!(res["scratch_removed"], true);
        assert_eq!(res["active_task_cleared"], true);
        assert!(!task_dir.join(".scratch").exists() && task_dir.join("manifest.json").is_file() && mgr.resolve_task_id(None).is_err());
        let mf: Value = serde_json::from_str(&std::fs::read_to_string(task_dir.join("manifest.json")).unwrap()).unwrap();
        assert_eq!(mf["artifacts"]["drawings"], json!(["drawings/bracket.SLDDRW"]));
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn step_check_failure_detection_supports_passed_and_ok_fields() {
        let f1 = json!({ "exports": [{ "format": "step", "path": "out.step", "step_check": { "passed": false, "solid_brep_count": 0 } }] });
        assert!(has_failed_step_check(true, Some(&f1)) && !has_failed_step_check(false, Some(&f1)));
        let f2 = json!({ "exports": [{ "format": "step", "path": "out.step", "step_check": { "ok": false } }] });
        assert!(has_failed_step_check(true, Some(&f2)));
        let ok = json!({ "exports": [{ "format": "step", "path": "out.step", "step_check": { "passed": true, "solid_brep_count": 1 } }] });
        assert!(!has_failed_step_check(true, Some(&ok)));

        let bad_drw = json!({ "drawings": [{ "id": "bracket", "drawing_check": { "passed": false, "issues": ["empty DXF"] } }] });
        assert!(has_failed_drawing_check(Some(&bad_drw)));
        let bad_exp_drw = json!({ "exports": [{ "format": "dxf", "drawing_check": { "passed": false } }] });
        assert!(has_failed_drawing_check(Some(&bad_exp_drw)));
        let ok_drw = json!({ "drawings": [{ "id": "bracket", "drawing_check": { "passed": true } }] });
        assert!(!has_failed_drawing_check(Some(&ok_drw)));
    }

    #[tokio::test]
    async fn concurrent_finalize_and_run_script_do_not_race_on_scratch_or_gate() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_race_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let cfg = AppConfig {
            python: "cmd.exe".into(),
            python_timeout_secs: 5,
            ..Default::default()
        };

        let mgr = SpecManager::with_schema_value(tmp.clone(), cfg.clone(), &test_fixtures::embedded_schema()).unwrap();
        let init = mgr.init_spec(SpecInput::Json(test_fixtures::valid_spec("race_demo"))).unwrap();
        let (task_dir, spec_path) = (PathBuf::from(&init.task_dir), PathBuf::from(&init.spec_path));
        let state = AppState::with_spec_manager(tmp.clone(), cfg, mgr);

        let lock = state.sw_lock.acquire().await.unwrap();
        let (s1, s2) = (state.clone(), state.clone());
        let f1 = tokio::spawn(async move { cad_run_script(&s1, RunScriptParams { kind: "part".into(), script: "print('implicit')".into(), task_id: None, timeout_secs: Some(5) }).await });
        let f2 = tokio::spawn(async move { cad_run_script(&s2, RunScriptParams { kind: "part".into(), script: "print('explicit')".into(), task_id: Some("race_demo".into()), timeout_secs: Some(5) }).await });

        tokio::task::yield_now().await;
        finalize_workspace(&state.spec_manager, "race_demo", &task_dir, &spec_path, "Race Demo", false, None).unwrap();
        assert!(!task_dir.join(".scratch").exists());
        lock.release().await;

        let r1 = f1.await.unwrap();
        assert!(r1.is_error && r1.payload["code"] == "SPEC_GATE_BLOCKED");
        let r2 = f2.await.unwrap();
        assert!(r2.is_error && r2.payload["code"] != "SCRATCH_ERROR" && task_dir.join(".scratch/last_failed.py").is_file());
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
