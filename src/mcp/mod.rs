pub mod http;
pub mod stdio;

use crate::tools::{
    self, AppState, DoctorParams, ExportParams, FinalizeParams, InspectParams, RenderParams,
    RunScriptParams, SessionParams, SpecInitParams, ToolOutcome, VerifyParams,
};
use serde_json::{json, Value};
use std::sync::OnceLock;

pub const SERVER_NAME: &str = "sworks-mcp";
pub const SERVER_VERSION: &str = env!("CARGO_PKG_VERSION");

fn tool_def(name: &str, desc: &str, req: &[&str], props: Value) -> Value {
    let mut schema = json!({ "type": "object", "additionalProperties": false, "properties": props });
    if !req.is_empty() { schema["required"] = json!(req); }
    json!({ "name": name, "description": desc, "inputSchema": schema })
}

pub fn tool_definitions() -> &'static Value {
    static DEFS: OnceLock<Value> = OnceLock::new();
    DEFS.get_or_init(|| {
        let tid = json!({ "type": "string", "description": "Optional task_id overriding the active task." });
        let file = json!({ "type": "string", "minLength": 1, "description": "Model file (.SLDPRT or .SLDASM)." });
        json!([
            tool_def("cad_doctor", "Verify SolidWorks 2021-2026 discovery, Python/pywin32, templates, TUN adapters, session status, and GBK MAX_PATH.", &[], json!({ "task_id": tid })),
            tool_def("cad_session", "Manage dedicated SolidWorks 2021-2026 instance (start, status, recycle, shutdown) via PID + creation time.", &["action"], json!({ "action": { "type": "string", "enum": ["start", "status", "recycle", "shutdown"] } })),
            tool_def("cad_spec_init", "Validate spec.json (Draft 2020-12), check GBK MAX_PATH, create runs/<task_id>/, and unlock Spec-First tools.", &["spec"], json!({ "spec": { "oneOf": [{ "type": "object" }, { "type": "string" }] } })),
            tool_def("cad_run_script", "Spec-First gated: execute a Python sw_kit script under global SW lock with timeout kill and .scratch/ cleanup.", &["kind", "script"], json!({ "kind": { "type": "string", "enum": ["part", "assembly"] }, "script": { "type": "string", "minLength": 1 }, "task_id": tid, "timeout_secs": { "type": "integer", "minimum": 1 } })),
            tool_def("cad_inspect", "Read-only inspection of .SLDPRT/.SLDASM (features, bodies, volume, bbox, concave holes, components, interferences).", &["file"], json!({ "file": file, "include_interferences": { "type": "boolean", "default": false }, "task_id": tid })),
            tool_def("cad_verify", "Spec-First gated: read back parts/assemblies, check interferences (capturing PNGs on failure), and write report.{json,md}.", &[], json!({ "task_id": tid })),
            tool_def("cad_render", "Spec-First gated: render shaded multi-view PNGs (default iso, front, top, right) into runs/<task_id>/images/.", &["file"], json!({ "file": file, "views": { "type": "array", "items": { "type": "string", "enum": ["iso", "front", "back", "left", "right", "top", "bottom"] } }, "task_id": tid })),
            tool_def("cad_export", "Spec-First gated: export AP214 STEP/STL into runs/<task_id>/exports/ with StepCheck and preference restoration.", &["file"], json!({ "file": file, "formats": { "type": "array", "items": { "type": "string", "enum": ["step", "stl"] } }, "verify_step": { "type": "boolean", "default": true }, "task_id": tid })),
            tool_def("cad_finalize", "Spec-First gated: close task docs, restore prefs, delete .scratch/, write manifest.json, clear active_task, optional shutdown.", &[], json!({ "task_id": tid, "shutdown": { "type": "boolean", "default": false } })),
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
    match serde_json::from_str::<Value>(raw) {
        Ok(v) => handle_jsonrpc_value(state, v).await,
        Err(e) => Some(jsonrpc_error(None, -32700, format!("Parse error: {e}"))),
    }
}

pub async fn handle_jsonrpc_value(state: &AppState, msg: Value) -> Option<Value> {
    let Some(obj) = msg.as_object() else { return Some(jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")); };
    let (has_id, id_val) = (obj.contains_key("id"), obj.get("id").cloned());
    if obj.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
        return has_id.then(|| jsonrpc_error(id_val, -32600, "Invalid Request: jsonrpc must be '2.0'"));
    }
    let Some(method) = obj.get("method").and_then(Value::as_str) else {
        return has_id.then(|| jsonrpc_error(id_val, -32600, "Invalid Request: missing method"));
    };
    if !has_id { return None; }

    let (id, params) = (id_val.unwrap_or(Value::Null), obj.get("params").cloned().unwrap_or_else(|| json!({})));
    match method {
        "initialize" => {
            let ver = if params.get("protocolVersion").and_then(Value::as_str) == Some("2024-11-05") { "2024-11-05" } else { "2025-03-26" };
            Some(jsonrpc_result(id, json!({ "protocolVersion": ver, "capabilities": { "tools": {} }, "serverInfo": { "name": SERVER_NAME, "version": SERVER_VERSION } })))
        }
        "ping" => Some(jsonrpc_result(id, json!({}))),
        "tools/list" => Some(jsonrpc_result(id, json!({ "tools": tool_definitions() }))),
        "tools/call" => {
            let Some(name) = params.get("name").and_then(Value::as_str) else {
                return Some(jsonrpc_error(Some(id), -32602, "Invalid params: missing tool 'name'"));
            };
            let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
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

        let r2 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {} })).await.unwrap();
        assert_eq!(r2["result"]["protocolVersion"], "2025-03-26");
        assert!(handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "method": "notifications/initialized" })).await.is_none());

        let r3 = handle_jsonrpc_value(&state, json!({ "jsonrpc": "2.0", "id": 3, "method": "tools/list" })).await.unwrap();
        assert_eq!(r3["result"]["tools"].as_array().unwrap().len(), 9);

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
