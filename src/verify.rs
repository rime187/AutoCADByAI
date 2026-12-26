use crate::spec::{atomic_write_string, BboxExpected, HoleExpected, SpecAssembly, SpecDoc, SpecPart};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fmt::Write as _;
use std::path::Path;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CheckItem {
    pub name: String,
    pub passed: bool,
    pub expected: String,
    pub actual: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PartVerifyResult {
    pub id: String, pub file: Option<String>, pub passed: bool, pub checks: Vec<CheckItem>,
    #[serde(default)] pub errors: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AssemblyVerifyResult {
    pub id: String, pub file: Option<String>, pub passed: bool, pub checks: Vec<CheckItem>,
    #[serde(default)] pub interference_images: Vec<String>, #[serde(default)] pub errors: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VerifyReport {
    pub task_id: String, pub passed: bool, pub part_results: Vec<PartVerifyResult>,
    pub assembly_results: Vec<AssemblyVerifyResult>, pub interference_images: Vec<String>,
    pub report_json_path: String, pub report_md_path: String,
}

struct ActualHole { center_mm: [f64; 3], axis: String, diameter_mm: f64 }

fn item(name: &str, passed: bool, expected: String, actual: String, note: Option<String>) -> CheckItem {
    CheckItem { name: name.into(), passed, expected, actual, note }
}

fn count_check(name: &str, actual: Option<u64>, expected: usize) -> CheckItem {
    let exp = expected as u64;
    item(name, actual == Some(exp), exp.to_string(), actual.map_or_else(|| "missing".into(), |v| v.to_string()), None)
}

pub fn evaluate_and_write_report(spec: &SpecDoc, readback: &Value, task_dir: &Path) -> anyhow::Result<VerifyReport> {
    let (pmap, amap) = (readback.get("parts").and_then(Value::as_object), readback.get("assemblies").and_then(Value::as_object));
    let part_results: Vec<_> = spec.parts.iter().map(|p| evaluate_part(p, pmap.and_then(|m| m.get(&p.id)))).collect();
    let assembly_results: Vec<_> = spec.assemblies.iter().map(|a| evaluate_assembly(a, amap.and_then(|m| m.get(&a.id)))).collect();
    let interference_images: Vec<_> = assembly_results.iter().flat_map(|a| a.interference_images.iter().cloned()).collect();
    let passed = part_results.iter().all(|p| p.passed) && assembly_results.iter().all(|a| a.passed);

    let checks_dir = task_dir.join("checks");
    std::fs::create_dir_all(&checks_dir)?;
    let (json_p, md_p) = (checks_dir.join("report.json"), checks_dir.join("report.md"));
    let report = VerifyReport {
        task_id: spec.meta.task_id.clone(), passed, part_results, assembly_results, interference_images,
        report_json_path: json_p.display().to_string(), report_md_path: md_p.display().to_string(),
    };
    atomic_write_string(&json_p, &serde_json::to_string_pretty(&report)?)?;
    atomic_write_string(&md_p, &render_report_markdown(&report))?;
    Ok(report)
}

fn unwrap_inspect<'a>(kind: &str, id: &str, entry: Option<&'a Value>, checks: &mut Vec<CheckItem>, errors: &mut Vec<String>) -> (Option<String>, Option<&'a Value>) {
    let Some(ev) = entry else {
        errors.push(format!("Missing readback entry for {kind} '{id}'"));
        return (None, None);
    };
    let file = ev.get("file").and_then(Value::as_str).map(str::to_string);
    if !ev.get("exists").and_then(Value::as_bool).unwrap_or(false) {
        let msg = ev.get("error").and_then(Value::as_str).unwrap_or("Model file missing");
        errors.push(msg.into());
        checks.push(item("exists", false, "true".into(), "false".into(), Some(msg.into())));
        return (file, None);
    }
    let Some(insp) = ev.get("inspect").filter(|v| v.is_object()) else {
        errors.push(ev.get("error").and_then(Value::as_str).unwrap_or("Missing inspect payload").into());
        return (file, None);
    };
    if insp.get("ok").and_then(Value::as_bool) == Some(false) { errors.push(format!("{kind} inspect returned ok=false")); }
    (file, Some(insp))
}

fn check_bbox(inspect: &Value, exp: &BboxExpected) -> CheckItem {
    let span = extract_span_mm(inspect);
    let ok = span.is_some_and(|[dx, dy, dz]| (dx - exp.x).abs() <= exp.tol_mm && (dy - exp.y).abs() <= exp.tol_mm && (dz - exp.z).abs() <= exp.tol_mm);
    item("bbox_mm", ok, format!("[{:.3}, {:.3}, {:.3}] +/- {:.3}", exp.x, exp.y, exp.z, exp.tol_mm),
        span.map_or_else(|| "missing".into(), |[x, y, z]| format!("[{x:.3}, {y:.3}, {z:.3}]")), None)
}

fn evaluate_part(p: &SpecPart, entry: Option<&Value>) -> PartVerifyResult {
    let (mut checks, mut errors) = (Vec::new(), Vec::new());
    let (file, insp) = unwrap_inspect("part", &p.id, entry, &mut checks, &mut errors);
    let Some(inspect) = insp else { return PartVerifyResult { id: p.id.clone(), file, passed: false, checks, errors }; };

    checks.push(count_check("body_count", inspect.get("body_count").and_then(Value::as_u64), p.expected.body_count));
    let act_vol = inspect.get("volume_mm3").and_then(Value::as_f64);
    let (t_vol, t_pct) = (p.expected.volume_mm3.target, p.expected.volume_mm3.tol_pct);
    let tol_abs = t_vol * (t_pct / 100.0);
    checks.push(item("volume_mm3", act_vol.is_some_and(|v| v.is_finite() && (v - t_vol).abs() <= tol_abs),
        format!("{t_vol:.3} +/- {tol_abs:.3} ({t_pct:.3}%)"), act_vol.map_or_else(|| "missing".into(), |v| format!("{v:.3}")), None));
    checks.push(check_bbox(inspect, &p.expected.bbox_mm));

    let act_holes = extract_holes(inspect);
    let (h_ok, h_note) = match_holes(&p.expected.holes, &act_holes);
    checks.push(item("holes", h_ok, format!("{} hole(s)", p.expected.holes.len()), format!("{} hole(s)", act_holes.len()), h_note));

    let passed = errors.is_empty() && checks.iter().all(|c| c.passed);
    PartVerifyResult { id: p.id.clone(), file, passed, checks, errors }
}

fn evaluate_assembly(a: &SpecAssembly, entry: Option<&Value>) -> AssemblyVerifyResult {
    let (mut checks, mut errors) = (Vec::new(), Vec::new());
    let interference_images = entry.and_then(|e| e.get("interference_images").or_else(|| e.get("interference_shots")))
        .and_then(Value::as_array).map(|arr| arr.iter().filter_map(|v| v.as_str().map(str::to_string)).collect()).unwrap_or_default();
    let (file, insp) = unwrap_inspect("assembly", &a.id, entry, &mut checks, &mut errors);
    let Some(inspect) = insp else { return AssemblyVerifyResult { id: a.id.clone(), file, passed: false, checks, interference_images, errors }; };

    checks.push(count_check("component_count", inspect.get("component_count").and_then(Value::as_u64), a.expected.component_count));
    let floating: Option<Vec<String>> = inspect.get("floating_components").and_then(Value::as_array).map(|arr| {
        arr.iter().filter_map(|x| x.as_str().or_else(|| x.get("name").and_then(Value::as_str)).map(str::to_string)).collect()
    });
    checks.push(item("floating_components", floating.as_ref().is_some_and(Vec::is_empty), "0".into(),
        floating.as_ref().map_or_else(|| "missing".into(), |l| l.len().to_string()),
        floating.filter(|l| !l.is_empty()).map(|l| format!("Floating: {}", l.join(", ")))));
    checks.push(check_bbox(inspect, &a.expected.bbox_mm));

    let interfs = inspect.get("interferences").and_then(Value::as_array);
    let note = interfs.filter(|v| !v.is_empty()).map(|arr| arr.iter().take(8).map(|x| format!(
        "{} <-> {} ({:.2} mm^3)",
        x.get("name_a").and_then(Value::as_str).unwrap_or("?"),
        x.get("name_b").and_then(Value::as_str).unwrap_or("?"),
        x.get("volume_mm3").and_then(Value::as_f64).unwrap_or(0.0),
    )).collect::<Vec<_>>().join("; "));
    checks.push(item("interferences", interfs.is_some_and(|v| v.len() <= a.expected.max_interferences),
        format!("<= {}", a.expected.max_interferences), interfs.map_or_else(|| "missing".into(), |v| v.len().to_string()), note));

    let passed = errors.is_empty() && checks.iter().all(|c| c.passed);
    AssemblyVerifyResult { id: a.id.clone(), file, passed, checks, interference_images, errors }
}

fn extract_span_mm(inspect: &Value) -> Option<[f64; 3]> {
    if let Some(a) = inspect.get("span_mm").and_then(Value::as_array).filter(|a| a.len() == 3) {
        let v = [a[0].as_f64()?, a[1].as_f64()?, a[2].as_f64()?];
        if v.iter().all(|x| x.is_finite()) { return Some(v); }
    }
    let a = inspect.get("bbox_mm").and_then(Value::as_array).filter(|a| a.len() == 6)?;
    Some([(a[3].as_f64()? - a[0].as_f64()?).abs(), (a[4].as_f64()? - a[1].as_f64()?).abs(), (a[5].as_f64()? - a[2].as_f64()?).abs()])
}

fn extract_holes(inspect: &Value) -> Vec<ActualHole> {
    inspect.get("holes").and_then(Value::as_array).map(|arr| arr.iter().filter_map(|h| {
        let c = h.get("center_mm").and_then(Value::as_array).filter(|a| a.len() == 3)?;
        Some(ActualHole { center_mm: [c[0].as_f64()?, c[1].as_f64()?, c[2].as_f64()?], axis: h.get("axis")?.as_str()?.into(), diameter_mm: h.get("diameter_mm")?.as_f64()? })
    }).collect()).unwrap_or_default()
}

fn hole_matches(exp: &HoleExpected, act: &ActualHole) -> bool {
    exp.axis.eq_ignore_ascii_case(&act.axis)
        && (act.diameter_mm - exp.diameter_mm).abs() <= exp.tol_mm
        && (0..3).map(|i| (act.center_mm[i] - exp.center_mm[i]).powi(2)).sum::<f64>().sqrt() <= exp.tol_mm
}

fn match_holes(expected: &[HoleExpected], actual: &[ActualHole]) -> (bool, Option<String>) {
    if expected.len() != actual.len() {
        return (false, Some(format!("Hole count mismatch: expected {}, actual {}", expected.len(), actual.len())));
    }
    let (n, mut match_act, mut unmatched) = (expected.len(), vec![None; expected.len()], Vec::new());
    for (i, exp) in expected.iter().enumerate() {
        let mut vis = vec![false; n];
        if !try_augment(i, expected, actual, &mut vis, &mut match_act) {
            unmatched.push(format!("Unmatched expected hole #{i} (axis={}, center={:?}, D={})", exp.axis, exp.center_mm, exp.diameter_mm));
        }
    }
    if unmatched.is_empty() { (true, None) } else { (false, Some(unmatched.join("; "))) }
}

fn try_augment(exp_idx: usize, expected: &[HoleExpected], actual: &[ActualHole], vis: &mut [bool], match_act: &mut [Option<usize>]) -> bool {
    for (j, act) in actual.iter().enumerate() {
        if vis[j] || !hole_matches(&expected[exp_idx], act) { continue; }
        vis[j] = true;
        if match_act[j].is_none() || try_augment(match_act[j].unwrap(), expected, actual, vis, match_act) {
            match_act[j] = Some(exp_idx);
            return true;
        }
    }
    false
}

fn write_entity_md(out: &mut String, id: &str, passed: bool, file: Option<&str>, errors: &[String], checks: &[CheckItem], imgs: &[String]) {
    let _ = writeln!(out, "### `{id}` — {}", if passed { "PASS" } else { "FAIL" });
    if let Some(f) = file { let _ = writeln!(out, "- File: `{f}`"); }
    for e in errors { let _ = writeln!(out, "- Error: {e}"); }
    out.push_str("\n| Check | Status | Expected | Actual | Note |\n|---|---|---|---|---|\n");
    for c in checks {
        let _ = writeln!(out, "| {} | {} | {} | {} | {} |", c.name, if c.passed { "PASS" } else { "FAIL" }, c.expected, c.actual, c.note.as_deref().unwrap_or(""));
    }
    if !imgs.is_empty() {
        out.push_str("\nInterference Images:\n");
        for img in imgs { let _ = writeln!(out, "- `{img}`"); }
    }
    out.push('\n');
}

fn render_report_markdown(report: &VerifyReport) -> String {
    let mut out = format!("# Verification Report: `{}`\n\n- **Overall**: {}\n\n## Parts\n\n", report.task_id, if report.passed { "PASSED" } else { "FAILED" });
    for p in &report.part_results { write_entity_md(&mut out, &p.id, p.passed, p.file.as_deref(), &p.errors, &p.checks, &[]); }
    if !report.assembly_results.is_empty() {
        out.push_str("## Assemblies\n\n");
        for a in &report.assembly_results { write_entity_md(&mut out, &a.id, a.passed, a.file.as_deref(), &a.errors, &a.checks, &a.interference_images); }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::spec::test_fixtures;
    use serde_json::json;

    fn base_spec() -> SpecDoc { serde_json::from_value(test_fixtures::valid_spec("verify_demo")).unwrap() }

    fn passing_readback() -> Value {
        json!({
            "task_id": "verify_demo",
            "parts": { "bracket": { "file": "bracket.SLDPRT", "exists": true, "error": null, "inspect": {
                "ok": true, "body_count": 1, "volume_mm3": 161817.345, "span_mm": [100.0, 80.0, 72.0],
                "holes": [
                    { "center_mm": [0.0, 34.01, 42.0], "axis": "Y", "diameter_mm": 20.01 },
                    { "center_mm": [35.0, -15.0, 6.0], "axis": "Z", "diameter_mm": 8.0 },
                    { "center_mm": [-35.0, -15.0, 6.0], "axis": "Z", "diameter_mm": 8.0 }
                ]
            }}},
            "assemblies": { "bracket_shaft_asm": { "file": "bracket_shaft_asm.SLDASM", "exists": true, "error": null, "interference_images": [],
                "inspect": { "ok": true, "component_count": 1, "floating_components": [], "span_mm": [100.0, 80.0, 72.0], "interferences": [] }
            }}
        })
    }

    #[test]
    fn verify_comparator_pass_and_failure_modes() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_verify_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let spec = base_spec();

        assert!(evaluate_and_write_report(&spec, &passing_readback(), &tmp).unwrap().passed);
        assert!(tmp.join("checks/report.json").is_file() && tmp.join("checks/report.md").is_file());

        let mut rb = passing_readback(); rb["parts"]["bracket"]["inspect"]["volume_mm3"] = json!(150000.0);
        assert!(!evaluate_and_write_report(&spec, &rb, &tmp).unwrap().passed);

        let mut rb = passing_readback(); rb["parts"]["bracket"]["inspect"]["span_mm"] = json!([100.0, 82.0, 72.0]);
        assert!(!evaluate_and_write_report(&spec, &rb, &tmp).unwrap().passed);

        let mut rb = passing_readback(); rb["parts"]["bracket"]["inspect"]["holes"][0]["center_mm"] = json!([0.0, 34.5, 42.0]);
        assert!(!evaluate_and_write_report(&spec, &rb, &tmp).unwrap().passed);

        let mut rb = passing_readback(); rb["parts"]["bracket"]["inspect"]["holes"][0]["diameter_mm"] = json!(21.0);
        assert!(!evaluate_and_write_report(&spec, &rb, &tmp).unwrap().passed);

        let mut rb = passing_readback(); rb["parts"]["bracket"]["inspect"]["holes"].as_array_mut().unwrap().pop();
        assert!(!evaluate_and_write_report(&spec, &rb, &tmp).unwrap().passed);

        let mut rb = passing_readback();
        rb["assemblies"]["bracket_shaft_asm"]["inspect"]["interferences"] = json!([{ "name_a": "bracket-1", "name_b": "shaft-1", "volume_mm3": 1963.5 }]);
        rb["assemblies"]["bracket_shaft_asm"]["interference_images"] = json!(["images/interferences/shot_01.png"]);
        let rep = evaluate_and_write_report(&spec, &rb, &tmp).unwrap();
        assert!(!rep.passed && rep.interference_images == vec!["images/interferences/shot_01.png"]);
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
