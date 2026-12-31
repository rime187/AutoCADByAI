use crate::config::{
    cad_state_dir, check_spec_model_paths, runs_root, validate_path_no_traversal, validate_safe_id,
    AppConfig, PathCheckReport, PathLengthStatus,
};
use anyhow::{anyhow, Context, Result};
use jsonschema::Validator;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
use std::fmt::Display;
use std::path::{Path, PathBuf};
use std::sync::RwLock;
use std::time::SystemTime;

#[derive(Debug, Clone, Deserialize)]
pub struct SpecMeta { pub task_id: String, pub name: String }
#[derive(Debug, Clone, Deserialize)]
pub struct VolumeExpected { pub target: f64, pub tol_pct: f64 }
#[derive(Debug, Clone, Deserialize)]
pub struct BboxExpected { pub x: f64, pub y: f64, pub z: f64, pub tol_mm: f64 }
#[derive(Debug, Clone, Deserialize)]
pub struct HoleExpected { pub center_mm: [f64; 3], pub axis: String, pub diameter_mm: f64, pub tol_mm: f64 }
#[derive(Debug, Clone, Deserialize)]
pub struct SpecPartExpected { pub body_count: usize, pub volume_mm3: VolumeExpected, pub bbox_mm: BboxExpected, #[serde(default)] pub holes: Vec<HoleExpected> }
#[derive(Debug, Clone, Deserialize)]
pub struct SpecPart { pub id: String, pub expected: SpecPartExpected }
fn default_min_dimensions() -> usize { 1 }
fn default_drawing_formats() -> Vec<String> {
    vec!["slddrw".into(), "pdf".into(), "dxf".into(), "png".into()]
}

#[derive(Debug, Clone, Deserialize)]
pub struct SpecAssemblyExpected { pub component_count: usize, #[serde(default)] pub max_interferences: usize, pub bbox_mm: BboxExpected }
#[derive(Debug, Clone, Deserialize)]
pub struct SpecAssembly { pub id: String, pub expected: SpecAssemblyExpected }
#[derive(Debug, Clone, Deserialize)]
pub struct SpecDrawingExpected {
    pub min_views: usize,
    #[serde(default = "default_min_dimensions")]
    pub min_dimensions: usize,
    #[serde(default)]
    pub require_bom: bool,
    #[serde(default)]
    pub min_balloons: usize,
}
#[derive(Debug, Clone, Deserialize)]
pub struct SpecDrawing {
    pub id: String,
    pub target_id: String,
    pub target_kind: String,
    #[serde(default = "default_drawing_formats")]
    pub formats: Vec<String>,
    pub expected: SpecDrawingExpected,
}
#[derive(Debug, Clone, Deserialize)]
pub struct SpecDoc {
    pub meta: SpecMeta,
    pub parts: Vec<SpecPart>,
    #[serde(default)]
    pub assemblies: Vec<SpecAssembly>,
    #[serde(default)]
    pub drawings: Vec<SpecDrawing>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SpecGateError {
    pub error_code: &'static str,
    pub message: String,
    pub remediation: &'static str,
    pub details: Vec<String>,
}

impl SpecGateError {
    pub fn blocked(message: impl Into<String>, details: Vec<String>) -> Self {
        Self {
            error_code: "SPEC_GATE_BLOCKED",
            message: message.into(),
            remediation: "Run cad_spec_init with a valid spec.json matching spec.schema.json first.",
            details,
        }
    }
}

fn gate_map<E: Display>(msg: impl Into<String>) -> impl FnOnce(E) -> SpecGateError {
    let msg = msg.into();
    move |e| SpecGateError::blocked(msg, vec![e.to_string()])
}

#[derive(Debug, Clone, Serialize)]
pub struct SpecInitResult {
    pub task_id: String,
    pub task_dir: String,
    pub spec_path: String,
    pub part_ids: Vec<String>,
    pub assembly_ids: Vec<String>,
    pub drawing_ids: Vec<String>,
    pub path_check: PathCheckReport,
}

pub enum SpecInput { Json(Value), FilePath(PathBuf) }
struct CachedSpec { spec_path: PathBuf, mtime: SystemTime, len: u64, doc: SpecDoc }

pub struct SpecManager {
    repo_root: PathBuf,
    config: AppConfig,
    validator: RwLock<Option<Validator>>,
    active_task: RwLock<Option<String>>,
    spec_cache: RwLock<Option<CachedSpec>>,
}

impl SpecManager {
    pub fn new(repo_root: PathBuf, config: AppConfig) -> Self {
        let active = read_active_task_file(&repo_root);
        Self { repo_root, config, validator: RwLock::new(None), active_task: RwLock::new(active), spec_cache: RwLock::new(None) }
    }

    #[cfg(test)]
    pub fn with_schema_value(repo_root: PathBuf, config: AppConfig, schema: &Value) -> Result<Self> {
        let v = jsonschema::draft202012::new(schema).map_err(|e| anyhow!("Schema error: {e}"))?;
        let active = read_active_task_file(&repo_root);
        Ok(Self { repo_root, config, validator: RwLock::new(Some(v)), active_task: RwLock::new(active), spec_cache: RwLock::new(None) })
    }

    pub fn schema_loaded(&self) -> bool { self.ensure_validator().is_ok() }

    fn ensure_validator(&self) -> Result<(), SpecGateError> {
        if self.validator.read().map_err(|_| SpecGateError::blocked("Schema lock poisoned", vec![]))?.is_some() {
            return Ok(());
        }
        let primary = self.repo_root.join("spec.schema.json");
        let legacy = self.repo_root.join("schemas").join("spec.schema.json");
        let raw = if primary.is_file() {
            std::fs::read_to_string(&primary).map_err(gate_map(format!("Failed to read schema {}", primary.display())))?
        } else if legacy.is_file() {
            std::fs::read_to_string(&legacy).map_err(gate_map(format!("Failed to read schema {}", legacy.display())))?
        } else {
            include_str!("../spec.schema.json").to_string()
        };
        let val: Value = serde_json::from_str(raw.trim_start_matches('\u{feff}')).map_err(gate_map("Failed to parse spec.schema.json"))?;
        let compiled = jsonschema::draft202012::new(&val).map_err(gate_map("Failed to compile spec.schema.json"))?;
        *self.validator.write().map_err(|_| SpecGateError::blocked("Schema lock poisoned", vec![]))? = Some(compiled);
        Ok(())
    }

    fn validate_value(&self, value: &Value) -> Result<(), SpecGateError> {
        self.ensure_validator()?;
        let guard = self.validator.read().map_err(|_| SpecGateError::blocked("Schema lock poisoned", vec![]))?;
        let Some(validator) = guard.as_ref() else {
            return Err(SpecGateError::blocked("Schema validator unavailable", vec![]));
        };
        let errors: Vec<String> = validator.iter_errors(value).take(16).map(|e| format!("{}: {e}", e.instance_path)).collect();
        if !errors.is_empty() {
            return Err(SpecGateError::blocked("spec.json failed JSON Schema Draft 2020-12 validation", errors));
        }
        Ok(())
    }

    pub fn resolve_task_id(&self, explicit: Option<&str>) -> Result<String, SpecGateError> {
        if let Some(tid) = explicit.map(str::trim).filter(|s| !s.is_empty()) {
            validate_safe_id(tid, "task_id").map_err(gate_map("Invalid task_id"))?;
            return Ok(tid.to_string());
        }
        if let Some(tid) = self.active_task.read().ok().and_then(|g| g.clone()) {
            validate_safe_id(&tid, "task_id").map_err(gate_map("Invalid active task_id"))?;
            return Ok(tid);
        }
        if let Some(tid) = read_active_task_file(&self.repo_root) {
            validate_safe_id(&tid, "task_id").map_err(gate_map("Invalid persisted active_task"))?;
            if let Ok(mut g) = self.active_task.write() { *g = Some(tid.clone()); }
            return Ok(tid);
        }
        Err(SpecGateError::blocked("No active CAD task is initialized", vec!["active_task is unset and .cad/active_task.txt does not exist".into()]))
    }

    pub fn task_dir(&self, task_id: &str) -> PathBuf { runs_root(&self.repo_root, &self.config).join(task_id) }

    pub fn active_existing_task_id(&self, explicit: Option<&str>) -> Option<String> {
        if let Some(tid) = explicit.map(str::trim).filter(|s| !s.is_empty()) {
            return self.resolve_task_id(Some(tid)).ok();
        }
        self.resolve_task_id(None).ok().filter(|tid| self.task_dir(tid).is_dir())
    }

    pub fn parse_spec_input(&self, raw: &Value) -> Result<SpecInput> {
        match raw {
            Value::Object(_) => Ok(SpecInput::Json(raw.clone())),
            Value::String(s) => {
                let no_bom = s.trim_start_matches('\u{feff}');
                let t = no_bom.trim();
                if t.starts_with('{') { return Ok(SpecInput::Json(serde_json::from_str(t).context("Invalid inline JSON spec")?)); }
                validate_path_no_traversal(no_bom)?;
                let p = PathBuf::from(t);
                let resolved = if p.is_absolute() { p } else {
                    let rc = self.repo_root.join(&p);
                    if rc.exists() { rc } else { std::env::current_dir().ok().map(|d| d.join(&p)).filter(|c| c.exists()).unwrap_or(rc) }
                };
                Ok(SpecInput::FilePath(resolved))
            }
            _ => Err(anyhow!("spec must be a JSON object or path string")),
        }
    }

    pub fn init_spec(&self, input: SpecInput) -> Result<SpecInitResult, SpecGateError> {
        let value: Value = match input {
            SpecInput::Json(v) => v,
            SpecInput::FilePath(path) => {
                let raw = std::fs::read_to_string(&path).map_err(gate_map(format!("Failed to read spec {}", path.display())))?;
                serde_json::from_str(raw.trim_start_matches('\u{feff}')).map_err(gate_map(format!("Failed to parse spec {}", path.display())))?
            }
        };
        self.validate_value(&value)?;
        let spec_doc: SpecDoc = serde_json::from_value(value.clone()).map_err(gate_map("Failed to deserialize spec.json"))?;

        let task_id = spec_doc.meta.task_id.clone();
        let part_ids: Vec<String> = spec_doc.parts.iter().map(|p| p.id.clone()).collect();
        let assembly_ids: Vec<String> = spec_doc.assemblies.iter().map(|a| a.id.clone()).collect();
        let drawing_ids: Vec<String> = spec_doc.drawings.iter().map(|d| d.id.clone()).collect();
        for (lbl, id) in std::iter::once(("meta.task_id", task_id.as_str()))
            .chain(part_ids.iter().map(|s| ("part.id", s.as_str())))
            .chain(assembly_ids.iter().map(|s| ("assembly.id", s.as_str())))
            .chain(drawing_ids.iter().map(|s| ("drawing.id", s.as_str())))
        {
            validate_safe_id(id, lbl).map_err(gate_map(format!("Invalid {lbl}")))?;
        }
        validate_drawing_targets(&spec_doc, &part_ids, &assembly_ids)?;

        let path_check = check_spec_model_paths(&self.repo_root, &self.config, &task_id, &part_ids, &assembly_ids, &drawing_ids)
            .map_err(gate_map("GBK MAX_PATH check failed"))?;
        if path_check.status == PathLengthStatus::Fail {
            return Err(SpecGateError::blocked(
                format!("Predicted model path exceeds Win32 ANSI MAX_PATH (260 bytes): {} bytes (ACP={})", path_check.max_bytes, path_check.acp),
                path_check.checked_paths.iter().map(|c| format!("{} ({} bytes)", c.path, c.ansi_bytes)).collect(),
            ));
        }

        let task_dir = self.task_dir(&task_id);
        for sub in ["models", "drawings", "exports", "checks", "images", ".scratch"] {
            std::fs::create_dir_all(task_dir.join(sub)).map_err(gate_map("Failed to create task directory"))?;
        }
        let spec_path = task_dir.join("spec.json");
        let pretty = serde_json::to_string_pretty(&value).map_err(gate_map("Failed to serialize spec.json"))?;
        atomic_write_string(&spec_path, &pretty).map_err(gate_map("Failed to write spec.json"))?;
        self.cache_spec(&spec_path, &spec_doc);
        self.set_active_task(&task_id).map_err(gate_map("Failed to persist active task"))?;

        Ok(SpecInitResult {
            task_id, task_dir: task_dir.display().to_string(), spec_path: spec_path.display().to_string(),
            part_ids, assembly_ids, drawing_ids, path_check,
        })
    }

    pub fn enforce_gate(&self, explicit_task_id: Option<&str>) -> Result<(String, PathBuf, PathBuf, SpecDoc), SpecGateError> {
        let task_id = self.resolve_task_id(explicit_task_id)?;
        let task_dir = self.task_dir(&task_id);
        let spec_path = task_dir.join("spec.json");
        let meta = std::fs::metadata(&spec_path).ok().filter(|m| m.is_file()).ok_or_else(|| {
            SpecGateError::blocked(format!("Task '{task_id}' has not initialized spec.json"), vec![format!("Missing {}", spec_path.display())])
        })?;
        if let (Ok(mtime), Ok(cache)) = (meta.modified(), self.spec_cache.read()) {
            if let Some(c) = cache.as_ref().filter(|c| c.spec_path == spec_path && c.mtime == mtime && c.len == meta.len() && c.doc.meta.task_id == task_id) {
                return Ok((task_id, task_dir, spec_path, c.doc.clone()));
            }
        }
        let raw = std::fs::read_to_string(&spec_path).map_err(gate_map("Failed to read spec.json"))?;
        let val: Value = serde_json::from_str(raw.trim_start_matches('\u{feff}')).map_err(gate_map("Invalid JSON in spec.json"))?;
        self.validate_value(&val)?;
        let spec_doc: SpecDoc = serde_json::from_value(val).map_err(gate_map("Failed to parse spec structure"))?;
        if spec_doc.meta.task_id != task_id {
            return Err(SpecGateError::blocked(format!("spec.meta.task_id '{}' != '{task_id}'", spec_doc.meta.task_id), vec![]));
        }
        let pids: Vec<String> = spec_doc.parts.iter().map(|p| p.id.clone()).collect();
        let aids: Vec<String> = spec_doc.assemblies.iter().map(|a| a.id.clone()).collect();
        validate_drawing_targets(&spec_doc, &pids, &aids)?;
        self.cache_spec(&spec_path, &spec_doc);
        Ok((task_id, task_dir, spec_path, spec_doc))
    }

    fn cache_spec(&self, spec_path: &Path, doc: &SpecDoc) {
        if let Ok(meta) = std::fs::metadata(spec_path) {
            if let (Ok(mtime), Ok(mut cache)) = (meta.modified(), self.spec_cache.write()) {
                *cache = Some(CachedSpec { spec_path: spec_path.to_path_buf(), mtime, len: meta.len(), doc: doc.clone() });
            }
        }
    }

    fn set_active_task(&self, task_id: &str) -> Result<()> {
        let dir = cad_state_dir(&self.repo_root);
        std::fs::create_dir_all(&dir)?;
        atomic_write_string(&dir.join("active_task.txt"), task_id)?;
        if let Ok(mut g) = self.active_task.write() { *g = Some(task_id.to_string()); }
        Ok(())
    }

    pub fn clear_active_task_if_matches(&self, task_id: &str) -> Result<bool> {
        let mut cleared = false;
        if let Ok(mut g) = self.active_task.write() {
            if g.as_deref() == Some(task_id) { *g = None; cleared = true; }
        }
        if let Ok(mut c) = self.spec_cache.write() {
            if c.as_ref().is_some_and(|x| x.doc.meta.task_id == task_id) { *c = None; }
        }
        let active_file = cad_state_dir(&self.repo_root).join("active_task.txt");
        if std::fs::read_to_string(&active_file).ok().is_some_and(|s| s.trim() == task_id) {
            let _ = std::fs::remove_file(&active_file);
            cleared = true;
        }
        Ok(cleared)
    }
}

fn ensure_unique_ids(ids: &[String], label: &str) -> Result<(), SpecGateError> {
    let mut seen = HashSet::with_capacity(ids.len());
    for id in ids {
        let key = id.to_ascii_lowercase();
        if !seen.insert(key) {
            return Err(SpecGateError::blocked(
                format!("Duplicate {label} '{id}' in spec.json (case-insensitive on Windows)"),
                vec![],
            ));
        }
    }
    Ok(())
}

fn validate_drawing_targets(spec_doc: &SpecDoc, part_ids: &[String], assembly_ids: &[String]) -> Result<(), SpecGateError> {
    ensure_unique_ids(part_ids, "part.id")?;
    ensure_unique_ids(assembly_ids, "assembly.id")?;
    let drawing_ids: Vec<String> = spec_doc.drawings.iter().map(|d| d.id.clone()).collect();
    ensure_unique_ids(&drawing_ids, "drawing.id")?;
    for d in &spec_doc.drawings {
        validate_safe_id(&d.target_id, "drawing.target_id").map_err(gate_map("Invalid drawing.target_id"))?;
        match d.target_kind.as_str() {
            "part" if !part_ids.iter().any(|p| p == &d.target_id) => {
                return Err(SpecGateError::blocked(
                    format!("Drawing '{}' target_id '{}' does not match any declared part.id", d.id, d.target_id),
                    vec![format!("Available part_ids: {}", part_ids.join(", "))],
                ));
            }
            "assembly" if !assembly_ids.iter().any(|a| a == &d.target_id) => {
                return Err(SpecGateError::blocked(
                    format!("Drawing '{}' target_id '{}' does not match any declared assembly.id", d.id, d.target_id),
                    vec![format!("Available assembly_ids: {}", assembly_ids.join(", "))],
                ));
            }
            "part" | "assembly" => {}
            other => {
                return Err(SpecGateError::blocked(
                    format!("Drawing '{}' has unsupported target_kind '{other}'", d.id),
                    vec!["Expected 'part' or 'assembly'".into()],
                ));
            }
        }
    }
    Ok(())
}

fn read_active_task_file(repo_root: &Path) -> Option<String> {
    let s = std::fs::read_to_string(cad_state_dir(repo_root).join("active_task.txt")).ok()?;
    let t = s.trim_start_matches('\u{feff}').trim();
    (!t.is_empty()).then(|| t.to_string())
}

pub fn atomic_write_string(path: &Path, content: &str) -> Result<()> {
    if let Some(parent) = path.parent() { std::fs::create_dir_all(parent)?; }
    let tmp = path.with_extension(format!("tmp.{}", uuid::Uuid::new_v4()));
    std::fs::write(&tmp, content.as_bytes())?;
    if std::fs::rename(&tmp, path).is_err() {
        if path.exists() {
            let _ = std::fs::remove_file(path);
        }
        if let Err(e) = std::fs::rename(&tmp, path) {
            let _ = std::fs::remove_file(&tmp);
            return Err(e.into());
        }
    }
    Ok(())
}

#[cfg(test)]
pub(crate) mod test_fixtures {
    use serde_json::{json, Value};

    pub fn embedded_schema() -> Value {
        serde_json::from_str(include_str!("../spec.schema.json")).expect("valid spec.schema.json")
    }

    pub fn valid_spec(task_id: &str) -> Value {
        json!({
            "meta": { "task_id": task_id, "name": "Demo Bracket & Shaft", "units": "mm", "description": "Self-contained test spec", "schema_version": "1.0" },
            "parameters": { "base_w": { "value": 100.0, "unit": "mm", "purpose": "Base width" } },
            "parts": [{
                "id": "bracket", "name": "Bracket", "material": "6061-T6",
                "expected": {
                    "body_count": 1, "volume_mm3": { "target": 161817.345658, "tol_pct": 0.1 }, "bbox_mm": { "x": 100.0, "y": 80.0, "z": 72.0, "tol_mm": 0.05 },
                    "holes": [
                        { "center_mm": [-35.0, -15.0, 6.0], "axis": "Z", "diameter_mm": 8.0, "tol_mm": 0.05 },
                        { "center_mm": [35.0, -15.0, 6.0], "axis": "Z", "diameter_mm": 8.0, "tol_mm": 0.05 },
                        { "center_mm": [0.0, 34.0, 42.0], "axis": "Y", "diameter_mm": 20.0, "tol_mm": 0.05 }
                    ]
                }
            }],
            "assemblies": [{
                "id": "bracket_shaft_asm", "name": "Bracket Shaft Assembly",
                "components": [{ "part_id": "bracket", "instance": "bracket-1", "positioning": "origin" }],
                "expected": { "component_count": 1, "max_interferences": 0, "bbox_mm": { "x": 100.0, "y": 80.0, "z": 72.0, "tol_mm": 0.05 } }
            }]
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn schema_validation_and_spec_first_gate() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_spec_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let mgr = SpecManager::with_schema_value(tmp.clone(), AppConfig::default(), &test_fixtures::embedded_schema()).unwrap();

        assert_eq!(mgr.enforce_gate(None).unwrap_err().error_code, "SPEC_GATE_BLOCKED");
        let bad = json!({ "meta": { "task_id": "bad", "name": "Bad", "units": "inch", "description": "bad" }, "parts": [] });
        assert_eq!(mgr.init_spec(SpecInput::Json(bad)).unwrap_err().error_code, "SPEC_GATE_BLOCKED");
        assert!(mgr.enforce_gate(None).is_err());

        let init = mgr.init_spec(SpecInput::Json(test_fixtures::valid_spec("unit_demo"))).unwrap();
        assert_eq!(init.task_id, "unit_demo");
        assert!(
            tmp.join("runs/unit_demo/models").is_dir()
                && tmp.join("runs/unit_demo/drawings").is_dir()
                && tmp.join("runs/unit_demo/.scratch").is_dir()
                && tmp.join("runs/unit_demo/spec.json").is_file()
        );

        let mut bad_drw = test_fixtures::valid_spec("bad_drw_target");
        bad_drw["drawings"] = json!([{
            "id": "missing_drw",
            "target_id": "nonexistent_part",
            "target_kind": "part",
            "expected": { "min_views": 3 }
        }]);
        assert_eq!(mgr.init_spec(SpecInput::Json(bad_drw)).unwrap_err().error_code, "SPEC_GATE_BLOCKED");

        let mut ok_drw = test_fixtures::valid_spec("ok_drw_task");
        ok_drw["drawings"] = json!([{
            "id": "bracket",
            "target_id": "bracket",
            "target_kind": "part",
            "sheet_size": "A3",
            "formats": ["slddrw", "pdf", "dxf", "png"],
            "expected": { "min_views": 3, "min_dimensions": 2 }
        }]);
        let drw_init = mgr.init_spec(SpecInput::Json(ok_drw)).unwrap();
        assert_eq!(drw_init.drawing_ids, vec!["bracket"]);
        assert!(drw_init.path_check.checked_paths.iter().any(|c| c.path.ends_with("bracket.SLDDRW")));

        assert_eq!(mgr.enforce_gate(Some("unit_demo")).unwrap().0, "unit_demo");
        assert_eq!(mgr.enforce_gate(Some("unit_demo")).unwrap().3.parts.len(), 1);
        mgr.clear_active_task_if_matches("ok_drw_task").unwrap();
        assert!(mgr.enforce_gate(None).is_err());
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
