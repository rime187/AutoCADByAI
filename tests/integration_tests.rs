use jsonschema::Validator;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn bin_path() -> PathBuf {
    PathBuf::from(env!("CARGO_BIN_EXE_sworks-mcp"))
}

fn load_schema_and_demo() -> (Value, Value, Validator) {
    let root = repo_root();
    let schema_raw = std::fs::read_to_string(root.join("spec.schema.json"))
        .expect("read spec.schema.json");
    let demo_raw = std::fs::read_to_string(root.join("tests").join("demo_spec.json"))
        .expect("read tests/demo_spec.json");
    let schema: Value = serde_json::from_str(&schema_raw).expect("parse spec.schema.json");
    let demo: Value = serde_json::from_str(&demo_raw).expect("parse demo spec.json");
    let validator =
        jsonschema::draft202012::new(&schema).expect("compile Draft 2020-12 spec schema");
    (schema, demo, validator)
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(dst)?;
    for entry in std::fs::read_dir(src)? {
        let entry = entry?;
        let name = entry.file_name();
        if name == "__pycache__" {
            continue;
        }
        let s = entry.path();
        let d = dst.join(&name);
        if s.is_dir() {
            copy_dir_recursive(&s, &d)?;
        } else {
            std::fs::copy(&s, &d)?;
        }
    }
    Ok(())
}

struct TempWorkspace {
    root: PathBuf,
}

impl TempWorkspace {
    fn new(prefix: &str) -> Self {
        let root = std::env::temp_dir().join(format!("{}_{}", prefix, uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();

        let src_root = repo_root();
        std::fs::copy(src_root.join("sworks.json"), root.join("sworks.json")).unwrap();
        std::fs::copy(src_root.join("spec.schema.json"), root.join("spec.schema.json")).unwrap();
        copy_dir_recursive(&src_root.join("sw_kit"), &root.join("sw_kit")).unwrap();

        Self { root }
    }
}

impl Drop for TempWorkspace {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

struct ChildGuard(Child);

impl Drop for ChildGuard {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn free_loopback_port() -> SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").expect("bind ephemeral port");
    listener.local_addr().unwrap()
}

fn http_request(addr: SocketAddr, method: &str, path: &str, body: Option<&str>) -> (u16, String) {
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(3))
        .expect("connect to HTTP MCP server");
    stream
        .set_read_timeout(Some(Duration::from_secs(10)))
        .unwrap();

    let mut req = format!(
        "{method} {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n"
    );
    if let Some(b) = body {
        req.push_str(&format!(
            "Content-Type: application/json\r\nContent-Length: {}\r\n",
            b.len()
        ));
    }
    req.push_str("\r\n");
    if let Some(b) = body {
        req.push_str(b);
    }

    stream.write_all(req.as_bytes()).unwrap();
    stream.flush().unwrap();

    let mut buf = Vec::new();
    stream.read_to_end(&mut buf).unwrap();
    let text = String::from_utf8_lossy(&buf).into_owned();
    let (head, resp_body) = text.split_once("\r\n\r\n").unwrap_or((&text, ""));
    let status_line = head.lines().next().unwrap_or("");
    let status_code: u16 = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|s| s.parse().ok())
        .unwrap_or(0);
    (status_code, resp_body.to_string())
}

#[test]
fn schema_accepts_demo_and_rejects_broken_variants() {
    let (_schema, demo, validator) = load_schema_and_demo();

    let errs: Vec<String> = validator
        .iter_errors(&demo)
        .map(|e| format!("{}: {}", e.instance_path, e))
        .collect();
    assert!(errs.is_empty(), "Expected demo spec to pass, got: {errs:?}");

    // Table-driven broken variants
    let mut missing_meta = demo.clone();
    missing_meta.as_object_mut().unwrap().remove("meta");

    let mut wrong_units = demo.clone();
    wrong_units["meta"]["units"] = json!("inch");

    let mut missing_volume = demo.clone();
    missing_volume["parts"][0]["expected"]
        .as_object_mut()
        .unwrap()
        .remove("volume_mm3");

    let mut traversal_task_id = demo.clone();
    traversal_task_id["meta"]["task_id"] = json!("../evil_task");

    let mut valid_with_drawings = demo.clone();
    valid_with_drawings["drawings"] = json!([
        {
            "id": "bracket",
            "target_id": "bracket",
            "target_kind": "part",
            "expected": { "min_views": 3, "min_dimensions": 2 }
        },
        {
            "id": "bracket_shaft_asm",
            "target_id": "bracket_shaft_asm",
            "target_kind": "assembly",
            "sheet_size": "A3",
            "formats": ["slddrw", "pdf", "dxf", "dwg", "png"],
            "expected": { "min_views": 4, "min_dimensions": 2, "require_bom": true, "min_balloons": 2 }
        }
    ]);
    assert!(
        validator.is_valid(&valid_with_drawings),
        "Valid spec with drawings[] failed schema validation"
    );

    let mut bad_drw_kind = valid_with_drawings.clone();
    bad_drw_kind["drawings"][0]["target_kind"] = json!("sketch");

    let mut bad_drw_views = valid_with_drawings.clone();
    bad_drw_views["drawings"][0]["expected"]["min_views"] = json!(0);

    let mut bad_drw_fmt = valid_with_drawings.clone();
    bad_drw_fmt["drawings"][0]["formats"] = json!(["svg"]);

    let mut bad_drw_extra = valid_with_drawings.clone();
    bad_drw_extra["drawings"][0]["unexpected"] = json!(true);

    let mut reserved_task_id = demo.clone();
    reserved_task_id["meta"]["task_id"] = json!("CON");

    let mut reserved_part_id = demo.clone();
    reserved_part_id["parts"][0]["id"] = json!("nul");

    let mut reserved_drw_id = valid_with_drawings.clone();
    reserved_drw_id["drawings"][0]["id"] = json!("COM1");

    let mut empty_drw_fmts = valid_with_drawings.clone();
    empty_drw_fmts["drawings"][0]["formats"] = json!([]);

    let mut dup_drw_fmts = valid_with_drawings.clone();
    dup_drw_fmts["drawings"][0]["formats"] = json!(["pdf", "pdf"]);

    let broken_cases = [
        ("missing_meta", missing_meta),
        ("wrong_units", wrong_units),
        ("missing_expected_volume_mm3", missing_volume),
        ("path_traversal_task_id", traversal_task_id),
        ("bad_drawing_target_kind", bad_drw_kind),
        ("bad_drawing_min_views_zero", bad_drw_views),
        ("bad_drawing_format", bad_drw_fmt),
        ("bad_drawing_extra_property", bad_drw_extra),
        ("reserved_windows_task_id_con", reserved_task_id),
        ("reserved_windows_part_id_nul", reserved_part_id),
        ("reserved_windows_drawing_id_com1", reserved_drw_id),
        ("empty_drawing_formats", empty_drw_fmts),
        ("duplicate_drawing_formats", dup_drw_fmts),
    ];

    for (label, invalid) in broken_cases {
        assert!(
            !validator.is_valid(&invalid),
            "Broken variant '{label}' unexpectedly passed schema validation"
        );
    }
}

#[test]
fn stdio_mcp_subprocess_handshake_notifications_and_spec_gate() {
    let ws = TempWorkspace::new("sw_cad_it_stdio");
    let (_, demo_spec, _) = load_schema_and_demo();

    let mut child = Command::new(bin_path())
        .args(["serve", "--stdio"])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp serve --stdio");

    let mut stdin = child.stdin.take().unwrap();
    let stdout = child.stdout.take().unwrap();
    let mut reader = BufReader::new(stdout);

    let send_and_read = |stdin: &mut std::process::ChildStdin,
                         reader: &mut BufReader<std::process::ChildStdout>,
                         msg: &Value|
     -> Value {
        let line = serde_json::to_string(msg).unwrap();
        writeln!(stdin, "{line}").unwrap();
        stdin.flush().unwrap();
        let mut resp_line = String::new();
        let n = reader.read_line(&mut resp_line).unwrap();
        assert!(n > 0, "Expected JSON-RPC response line on stdout, got EOF");
        serde_json::from_str(&resp_line).expect("parse stdout JSON-RPC line")
    };

    // 1. initialize
    let init_resp = send_and_read(
        &mut stdin,
        &mut reader,
        &json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": { "protocolVersion": "2024-11-05" }
        }),
    );
    assert_eq!(init_resp["id"], 1);
    assert_eq!(init_resp["result"]["protocolVersion"], "2024-11-05");
    assert_eq!(init_resp["result"]["serverInfo"]["name"], "sworks-mcp");
    assert!(
        init_resp["result"]["instructions"]
            .as_str()
            .is_some_and(|s| !s.trim().is_empty() && s.contains("cad_spec_init")),
        "Expected non-empty initialize instructions, got: {:?}",
        init_resp["result"]["instructions"]
    );

    // 2. notifications/initialized MUST produce 0 bytes on stdout; the next line read after tools/list must be id=2
    let notif = json!({ "jsonrpc": "2.0", "method": "notifications/initialized" });
    writeln!(stdin, "{}", serde_json::to_string(&notif).unwrap()).unwrap();
    stdin.flush().unwrap();

    let list_resp = send_and_read(
        &mut stdin,
        &mut reader,
        &json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list"
        }),
    );
    assert_eq!(list_resp["id"], 2, "Notification leaked stdout output before tools/list");
    let tools = list_resp["result"]["tools"].as_array().unwrap();
    assert_eq!(tools.len(), 10);
    let names: Vec<&str> = tools.iter().map(|t| t["name"].as_str().unwrap()).collect();
    for expected_name in [
        "cad_doctor",
        "cad_session",
        "cad_spec_init",
        "cad_run_script",
        "cad_inspect",
        "cad_verify",
        "cad_render",
        "cad_export",
        "cad_drawing",
        "cad_finalize",
    ] {
        assert!(names.contains(&expected_name), "Missing tool {expected_name}");
    }

    // 3. Spec-First gate blocks cad_run_script before cad_spec_init
    let blocked_resp = send_and_read(
        &mut stdin,
        &mut reader,
        &json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "cad_run_script",
                "arguments": { "kind": "part", "script": "print('blocked')" }
            }
        }),
    );
    assert_eq!(blocked_resp["id"], 3);
    assert_eq!(blocked_resp["result"]["isError"], true);
    let blocked_payload: Value =
        serde_json::from_str(blocked_resp["result"]["content"][0]["text"].as_str().unwrap())
            .unwrap();
    assert_eq!(blocked_payload["error_code"], "SPEC_GATE_BLOCKED");

    // 4. cad_spec_init rejects invalid spec and leaves gate blocked
    let mut bad_spec = demo_spec.clone();
    bad_spec["meta"]["units"] = json!("inch");
    let bad_init_resp = send_and_read(
        &mut stdin,
        &mut reader,
        &json!({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "cad_spec_init",
                "arguments": { "spec": bad_spec }
            }
        }),
    );
    assert_eq!(bad_init_resp["result"]["isError"], true);
    let bad_init_payload: Value =
        serde_json::from_str(bad_init_resp["result"]["content"][0]["text"].as_str().unwrap())
            .unwrap();
    assert_eq!(bad_init_payload["error_code"], "SPEC_GATE_BLOCKED");

    // 5. cad_spec_init with valid demo spec succeeds in temp SW_CAD_ROOT
    let ok_init_resp = send_and_read(
        &mut stdin,
        &mut reader,
        &json!({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "cad_spec_init",
                "arguments": { "spec": demo_spec }
            }
        }),
    );
    assert_eq!(ok_init_resp["result"]["isError"], false);
    let ok_init_payload: Value =
        serde_json::from_str(ok_init_resp["result"]["content"][0]["text"].as_str().unwrap())
            .unwrap();
    assert_eq!(ok_init_payload["ok"], true);
    assert_eq!(ok_init_payload["task_id"], "bracket_shaft_demo");
    assert!(ws.root.join("runs/bracket_shaft_demo/spec.json").is_file());

    // Close stdin and ensure clean exit (and verify no extra trailing stdout lines)
    drop(stdin);
    let mut trailing = String::new();
    reader.read_to_string(&mut trailing).unwrap();
    assert!(trailing.is_empty(), "Unexpected trailing stdout: {trailing:?}");
    let status = child.wait().unwrap();
    assert!(status.success(), "Stdio server exited with {status}");
}

#[test]
fn http_mcp_subprocess_routes_and_spec_gate() {
    let ws = TempWorkspace::new("sw_cad_it_http");
    let (_, demo_spec, _) = load_schema_and_demo();
    let addr = free_loopback_port();
    let addr_str = addr.to_string();

    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp --http");
    let _guard = ChildGuard(child);

    // Wait for /health
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut ready = false;
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            let (code, body) = http_request(addr, "GET", "/health", None);
            if code == 200 {
                let h: Value = serde_json::from_str(&body).unwrap();
                assert_eq!(h["status"], "ok");
                assert_eq!(h["service"], "sworks-mcp");
                ready = true;
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!(ready, "HTTP MCP server did not become ready on {addr}");

    // 1. GET /mcp -> 405
    let (code, _) = http_request(addr, "GET", "/mcp", None);
    assert_eq!(code, 405);

    // 2. POST /mcp notifications/initialized -> 202 empty body
    let notif = json!({ "jsonrpc": "2.0", "method": "notifications/initialized" });
    let (code, body) = http_request(addr, "POST", "/mcp", Some(&notif.to_string()));
    assert_eq!(code, 202);
    assert!(body.is_empty(), "Expected empty 202 body, got: {body:?}");

    // 3. POST /mcp initialize -> 200
    let init_req = json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": { "protocolVersion": "2025-03-26" }
    });
    let (code, body) = http_request(addr, "POST", "/mcp", Some(&init_req.to_string()));
    assert_eq!(code, 200);
    let init_resp: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(init_resp["result"]["serverInfo"]["name"], "sworks-mcp");

    // 4. POST /mcp tools/list -> 10 tools
    let list_req = json!({ "jsonrpc": "2.0", "id": 2, "method": "tools/list" });
    let (code, body) = http_request(addr, "POST", "/mcp", Some(&list_req.to_string()));
    assert_eq!(code, 200);
    let list_resp: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(list_resp["result"]["tools"].as_array().unwrap().len(), 10);

    // 5. POST /mcp cad_run_script blocked before cad_spec_init
    let run_req = json!({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {
            "name": "cad_run_script",
            "arguments": { "kind": "part", "script": "print('blocked')" }
        }
    });
    let (code, body) = http_request(addr, "POST", "/mcp", Some(&run_req.to_string()));
    assert_eq!(code, 200);
    let run_resp: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(run_resp["result"]["isError"], true);
    let run_payload: Value =
        serde_json::from_str(run_resp["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
    assert_eq!(run_payload["error_code"], "SPEC_GATE_BLOCKED");

    // 6. POST /mcp cad_spec_init succeeds
    let spec_req = json!({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {
            "name": "cad_spec_init",
            "arguments": { "spec": demo_spec }
        }
    });
    let (code, body) = http_request(addr, "POST", "/mcp", Some(&spec_req.to_string()));
    assert_eq!(code, 200);
    let spec_resp: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(spec_resp["result"]["isError"], false);
    assert!(ws.root.join("runs/bracket_shaft_demo/spec.json").is_file());
}

const STUB_RUNNER_PY: &str = r#"import argparse
import contextlib
import json
import os
import runpy
import sys
import time
import traceback
from pathlib import Path


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor")
    d.add_argument("--config", required=True)
    d.add_argument("--task-dir", default=None)

    r = sub.add_parser("run-script")
    r.add_argument("--config", required=True)
    r.add_argument("--kind", required=True)
    r.add_argument("--script", required=True)
    r.add_argument("--task-dir", required=True)
    r.add_argument("--spec", required=True)

    f = sub.add_parser("finalize")
    f.add_argument("--config", required=True)
    f.add_argument("--task-dir", required=True)
    f.add_argument("--shutdown", action="store_true")

    ins = sub.add_parser("inspect")
    ins.add_argument("--config", required=True)
    ins.add_argument("--file", required=True)
    ins.add_argument("--include-interferences", action="store_true")

    exp = sub.add_parser("export")
    exp.add_argument("--config", required=True)
    exp.add_argument("--file", required=True)
    exp.add_argument("--out-dir", required=True)
    exp.add_argument("--formats", nargs="+", required=True)
    exp.add_argument("--verify-step", required=True)

    vr = sub.add_parser("verify-readback")
    vr.add_argument("--config", required=True)
    vr.add_argument("--task-dir", required=True)
    vr.add_argument("--spec", required=True)

    drw = sub.add_parser("drawing")
    drw.add_argument("--config", required=True)
    drw.add_argument("--file", required=True)
    drw.add_argument("--task-dir", required=True)
    drw.add_argument("--spec", default=None)
    drw.add_argument("--params-json", default="{}")

    args = p.parse_args()
    if args.cmd == "inspect":
        fp = Path(args.file)
        env = {
            "ok": True,
            "command": "inspect",
            "data": {
                "kind": "drawing" if fp.suffix.lower() == ".slddrw" else "part",
                "file": str(fp),
                "view_count": 4,
                "dimension_count": 5,
                "bom_part_row_count": 2,
            },
            "error": None,
            "warnings": [],
        }
        print(json.dumps(env, ensure_ascii=True))
        return 0
    if args.cmd == "export":
        fp = Path(args.file)
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        passed = "fail_check" not in fp.stem.lower()
        exports = []
        for fmt in args.formats:
            out_p = out_dir / f"{fp.stem}.{fmt}"
            out_p.write_text(f"stub {fmt}", encoding="utf-8")
            entry = {"format": fmt, "path": str(out_p)}
            if fp.suffix.lower() == ".slddrw":
                entry["drawing_check"] = {"passed": passed, "issues": [] if passed else ["empty DXF ENTITIES"]}
            elif fmt == "step":
                entry["step_check"] = {"passed": passed, "solid_brep_count": 1 if passed else 0}
            exports.append(entry)
        env = {
            "ok": True,
            "command": "export",
            "data": {"file": str(fp), "out_dir": str(out_dir), "exports": exports},
            "error": None,
            "warnings": [],
        }
        print(json.dumps(env, ensure_ascii=True))
        return 0
    if args.cmd == "verify-readback":
        task_dir = Path(args.task_dir)
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        parts_out = {}
        for part in spec.get("parts", []):
            pid = part["id"]
            exp_p = part["expected"]
            parts_out[pid] = {
                "file": str(task_dir / "models" / f"{pid}.SLDPRT"),
                "exists": True,
                "inspect": {
                    "ok": True,
                    "body_count": exp_p["body_count"],
                    "volume_mm3": exp_p["volume_mm3"]["target"],
                    "span_mm": [exp_p["bbox_mm"]["x"], exp_p["bbox_mm"]["y"], exp_p["bbox_mm"]["z"]],
                    "holes": exp_p.get("holes", []),
                },
                "error": None,
            }
        asms_out = {}
        for asm in spec.get("assemblies", []):
            aid = asm["id"]
            exp_a = asm["expected"]
            asms_out[aid] = {
                "file": str(task_dir / "models" / f"{aid}.SLDASM"),
                "exists": True,
                "interference_images": [],
                "inspect": {
                    "ok": True,
                    "component_count": exp_a["component_count"],
                    "floating_components": [],
                    "span_mm": [exp_a["bbox_mm"]["x"], exp_a["bbox_mm"]["y"], exp_a["bbox_mm"]["z"]],
                    "interferences": [],
                },
                "error": None,
            }
        drws_out = {}
        for d in spec.get("drawings", []):
            did = d["id"]
            dp = task_dir / "drawings" / f"{did}.SLDDRW"
            if not dp.is_file():
                drws_out[did] = {"file": str(dp), "exists": False, "inspect": None, "error": f"missing drawing: {dp}"}
            else:
                drws_out[did] = {
                    "file": str(dp),
                    "exists": True,
                    "inspect": {
                        "ok": True,
                        "view_count": 4,
                        "dimension_count": 6,
                        "balloon_count": 2,
                        "bom_tables": [{"row_count": 3}],
                        "bom_part_row_count": 2,
                    },
                    "drawing_check": {"passed": True, "issues": []},
                    "error": None,
                }
        env = {
            "ok": True,
            "command": "verify-readback",
            "data": {"task_id": spec["meta"]["task_id"], "parts": parts_out, "assemblies": asms_out, "drawings": drws_out},
            "error": None,
            "warnings": [],
        }
        print(json.dumps(env, ensure_ascii=True))
        return 0
    if args.cmd == "drawing":
        task_dir = Path(args.task_dir)
        opts = json.loads(args.params_json or "{}")
        stem = "all" if args.file.lower() == "all" else Path(args.file).stem
        passed = "fail_check" not in stem.lower()
        slddrw = task_dir / "drawings" / f"{stem}.SLDDRW"
        slddrw.parent.mkdir(parents=True, exist_ok=True)
        slddrw.write_text("stub slddrw", encoding="utf-8")
        pdf = task_dir / "exports" / f"{stem}.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_text("%PDF-1.4 stub", encoding="utf-8")
        env = {
            "ok": True,
            "command": "drawing",
            "data": {
                "mode": "spec" if args.spec else "standalone",
                "source_file": args.file,
                "task_dir": str(task_dir),
                "spec": args.spec,
                "opts": opts,
                "pack": bool(opts.get("pack", False)),
                "pack_pdf": None,
                "drawings": [
                    {
                        "id": stem,
                        "slddrw_path": str(slddrw),
                        "sheet_size": opts.get("sheet_size", "auto"),
                        "standard": opts.get("standard", "gb"),
                        "view_count": 4,
                        "dimension_count": 5,
                        "exports": {"pdf": str(pdf)},
                        "drawing_check": {"passed": passed, "issues": [] if passed else ["empty DXF ENTITIES"]},
                    }
                ],
            },
            "error": None,
            "warnings": [],
        }
        print(json.dumps(env, ensure_ascii=True))
        return 0
    if args.cmd == "doctor":
        env = {
            "ok": True,
            "command": "doctor",
            "data": {
                "python": {"pywin32_ok": True},
                "solidworks": {"exists": True},
                "macless_adapters": [],
                "session": {"running": False},
            },
            "error": None,
            "warnings": [],
        }
        print(json.dumps(env, ensure_ascii=True))
        return 0
    if args.cmd == "finalize":
        delay_ms = int(os.environ.get("SW_TEST_SLOW_FINALIZE_MS", "0") or "0")
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        env = {
            "ok": True,
            "command": "finalize",
            "data": {
                "closed_docs": 0,
                "prefs_restored": True,
                "cwd_released": True,
                "shutdown": bool(args.shutdown),
            },
            "error": None,
            "warnings": [],
        }
        print(json.dumps(env, ensure_ascii=True))
        return 0
    if args.cmd == "run-script":
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        try:
            with contextlib.redirect_stdout(sys.stderr):
                runpy.run_path(
                    args.script,
                    init_globals={"spec": spec, "task_dir": args.task_dir},
                    run_name="__main__",
                )
            env = {
                "ok": True,
                "command": "run-script",
                "data": {
                    "kind": args.kind,
                    "task_id": spec["meta"]["task_id"],
                    "models_dir": str(Path(args.task_dir) / "models"),
                    "outputs": [],
                },
                "error": None,
                "warnings": [],
            }
            print(json.dumps(env, ensure_ascii=True))
            return 0
        except Exception as exc:
            env = {
                "ok": False,
                "command": "run-script",
                "data": None,
                "error": {
                    "code": type(exc).__name__.upper(),
                    "message": str(exc),
                    "traceback": traceback.format_exc(),
                },
                "warnings": [],
            }
            print(json.dumps(env, ensure_ascii=True))
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
"#;

impl TempWorkspace {
    fn new_with_stub_runner(prefix: &str, runs_dir: &str) -> Self {
        let root = std::env::temp_dir().join(format!("{}_{}", prefix, uuid::Uuid::new_v4()));
        let stub_sw = root.join("stub_sw");
        std::fs::create_dir_all(&stub_sw).unwrap();
        std::fs::write(stub_sw.join("SLDWORKS.exe"), b"stub").unwrap();
        std::fs::create_dir_all(root.join("sw_kit")).unwrap();

        let src_root = repo_root();
        let mut cfg: Value = serde_json::from_str(
            &std::fs::read_to_string(src_root.join("sworks.json")).unwrap(),
        )
        .unwrap();
        cfg["runs_dir"] = json!(runs_dir);
        cfg["solidworks_dir"] = json!(stub_sw.display().to_string());
        std::fs::write(
            root.join("sworks.json"),
            serde_json::to_string_pretty(&cfg).unwrap(),
        )
        .unwrap();
        std::fs::copy(src_root.join("spec.schema.json"), root.join("spec.schema.json")).unwrap();
        std::fs::write(root.join("sw_kit").join("__init__.py"), "").unwrap();
        std::fs::write(root.join("sw_kit").join("runner.py"), STUB_RUNNER_PY).unwrap();

        Self { root }
    }
}

fn padded_boundary_workspace(prefix: &str) -> (TempWorkspace, String) {
    let sep = std::path::MAIN_SEPARATOR;
    let sample_root = std::env::temp_dir().join(format!(
        "{prefix}_00000000-0000-4000-8000-000000000000"
    ));
    let model_suffix = format!("{sep}models{sep}.SLDPRT");
    let (_, suffix_bytes) = ansi_byte_len(&model_suffix);
    let mut runs_sub = String::from("runs_测试装配体_测试装配体_测试装配体_abc");
    while {
        let sample_runs = sample_root.join(&runs_sub);
        let (_, prefix_bytes) = ansi_byte_len(&format!("{}{sep}", sample_runs.display()));
        prefix_bytes + suffix_bytes < 176
    } {
        runs_sub.push_str("_padseg0");
    }
    let ws = TempWorkspace::new_with_stub_runner(prefix, &runs_sub);
    (ws, runs_sub)
}

fn minimal_demo_spec(task_id: &str, part_id: &str) -> Value {
    let (_, mut demo, _) = load_schema_and_demo();
    demo["meta"]["task_id"] = json!(task_id);
    let first_part = demo["parts"][0].clone();
    demo["parts"] = json!([first_part]);
    demo["parts"][0]["id"] = json!(part_id);
    demo["assemblies"] = json!([]);
    demo
}

#[cfg(windows)]
fn ansi_byte_len(s: &str) -> (u32, usize) {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Globalization::{GetACP, WideCharToMultiByte, CP_ACP};

    let acp = unsafe { GetACP() };
    let wide: Vec<u16> = OsStr::new(s).encode_wide().collect();
    if wide.is_empty() {
        return (acp, 0);
    }
    let len = unsafe {
        WideCharToMultiByte(
            CP_ACP,
            0,
            wide.as_ptr(),
            wide.len() as i32,
            std::ptr::null_mut(),
            0,
            std::ptr::null(),
            std::ptr::null_mut(),
        )
    };
    assert!(len > 0);
    (acp, len as usize)
}

#[cfg(not(windows))]
fn ansi_byte_len(s: &str) -> (u32, usize) {
    (65001, s.len())
}

#[cfg(windows)]
fn is_win32_pid_alive(pid: u32) -> bool {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::Threading::{
        GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
    };

    const STILL_ACTIVE: u32 = 259;
    let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    if handle.is_null() {
        return false;
    }
    let mut exit_code: u32 = 0;
    let ok = unsafe { GetExitCodeProcess(handle, &mut exit_code) };
    unsafe { CloseHandle(handle) };
    ok != 0 && exit_code == STILL_ACTIVE
}

#[cfg(not(windows))]
fn is_win32_pid_alive(pid: u32) -> bool {
    let Ok(stat) = std::fs::read_to_string(format!("/proc/{pid}/stat")) else {
        return false;
    };
    let Some((_, after)) = stat.rsplit_once(") ") else {
        return false;
    };
    !after.starts_with('Z')
}

#[test]
fn timeout_kills_python_child_and_manages_scratch_lifecycle() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_timeout", "runs");
    let spec_path = ws.root.join("input_spec.json");
    std::fs::write(
        &spec_path,
        serde_json::to_string(&minimal_demo_spec("timeout_task", "bracket")).unwrap(),
    )
    .unwrap();

    let init_out = Command::new(bin_path())
        .args(["spec-init", spec_path.to_str().unwrap()])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    assert!(
        init_out.status.success(),
        "spec-init failed: {}",
        String::from_utf8_lossy(&init_out.stdout)
    );

    let pid_file = ws.root.join("child_pid.txt");
    let sleep_script = ws.root.join("sleep_15.py");
    std::fs::write(
        &sleep_script,
        format!(
            "import os, time\nwith open(r'{}', 'w') as fh:\n    fh.write(str(os.getpid()))\n    fh.flush()\ntime.sleep(15)\n",
            pid_file.display()
        ),
    )
    .unwrap();

    let start = Instant::now();
    let timeout_out = Command::new(bin_path())
        .args([
            "run-script",
            "--kind",
            "part",
            "--script-file",
            sleep_script.to_str().unwrap(),
            "--timeout-secs",
            "1",
        ])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    let elapsed = start.elapsed();

    assert!(!timeout_out.status.success(), "Expected timeout failure");
    assert!(
        elapsed < Duration::from_secs(6),
        "Timeout took too long: {elapsed:?}"
    );
    let timeout_json: Value =
        serde_json::from_slice(&timeout_out.stdout).expect("parse timeout CLI JSON");
    assert_eq!(timeout_json["code"], "RUNNER_ERROR");
    assert!(timeout_json["message"]
        .as_str()
        .unwrap()
        .contains("timed out"));

    let child_pid: u32 = std::fs::read_to_string(&pid_file)
        .expect("child python should have written PID before sleep")
        .trim()
        .parse()
        .unwrap();
    std::thread::sleep(Duration::from_millis(200));
    assert!(
        !is_win32_pid_alive(child_pid),
        "Child Python PID {child_pid} survived timeout kill"
    );

    let scratch_dir = ws.root.join("runs").join("timeout_task").join(".scratch");
    let scratch_entries: Vec<String> = std::fs::read_dir(&scratch_dir)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert_eq!(scratch_entries, vec!["last_failed.py".to_string()]);

    let pass_script = ws.root.join("pass.py");
    std::fs::write(&pass_script, "x = 42\n").unwrap();
    let pass_out = Command::new(bin_path())
        .args([
            "run-script",
            "--kind",
            "part",
            "--script-file",
            pass_script.to_str().unwrap(),
            "--timeout-secs",
            "10",
        ])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    assert!(
        pass_out.status.success(),
        "Passing script failed: {}",
        String::from_utf8_lossy(&pass_out.stdout)
    );
    let scratch_after: Vec<String> = std::fs::read_dir(&scratch_dir)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert!(
        scratch_after.is_empty(),
        "Expected empty .scratch after passing run, got {scratch_after:?}"
    );
}

#[test]
fn concurrent_http_mcp_and_cli_serialize_via_sw_lock() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_conc", "runs");
    let addr = free_loopback_port();
    let addr_str = addr.to_string();

    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp --http");
    let _guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(10);
    let mut ready = false;
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            let (code, _) = http_request(addr, "GET", "/health", None);
            if code == 200 {
                ready = true;
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!(ready, "HTTP MCP server did not become ready on {addr}");

    let init_req = json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "cad_spec_init",
            "arguments": { "spec": minimal_demo_spec("conc_task", "bracket") }
        }
    });
    let (code, body) = http_request(addr, "POST", "/mcp", Some(&init_req.to_string()));
    assert_eq!(code, 200);
    let init_resp: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(init_resp["result"]["isError"], false);

    let trace_file = ws.root.join("trace.log");
    let mut handles = Vec::new();
    for i in 0..6 {
        let trace_clone = trace_file.clone();
        handles.push(std::thread::spawn(move || {
            let script = format!(
                "import time\nwith open(r'{}', 'a', encoding='utf-8') as f:\n    f.write('ENTER {}\\n')\n    f.flush()\ntime.sleep(0.06)\nwith open(r'{}', 'a', encoding='utf-8') as f:\n    f.write('EXIT {}\\n')\n    f.flush()\n",
                trace_clone.display(),
                i,
                trace_clone.display(),
                i
            );
            let req = json!({
                "jsonrpc": "2.0",
                "id": 100 + i,
                "method": "tools/call",
                "params": {
                    "name": "cad_run_script",
                    "arguments": { "kind": "part", "script": script, "timeout_secs": 30 }
                }
            });
            let (st, resp_body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
            assert_eq!(st, 200);
            let resp: Value = serde_json::from_str(&resp_body).unwrap();
            assert_eq!(resp["result"]["isError"], false, "worker {i} failed: {resp}");
        }));
    }

    // Concurrent cross-process CLI run-script sharing the same .cad/sw.lock (Win32 LockFileEx)
    #[cfg(windows)]
    let cli_handle = {
        let cli_script = ws.root.join("cli_worker.py");
        std::fs::write(
            &cli_script,
            format!(
                "import time\nwith open(r'{}', 'a', encoding='utf-8') as f:\n    f.write('ENTER CLI\\n')\n    f.flush()\ntime.sleep(0.06)\nwith open(r'{}', 'a', encoding='utf-8') as f:\n    f.write('EXIT CLI\\n')\n    f.flush()\n",
                trace_file.display(),
                trace_file.display()
            ),
        )
        .unwrap();
        let ws_root_clone = ws.root.clone();
        std::thread::spawn(move || {
            let out = Command::new(bin_path())
                .args([
                    "run-script",
                    "--kind",
                    "part",
                    "--script-file",
                    cli_script.to_str().unwrap(),
                    "--task-id",
                    "conc_task",
                ])
                .env("SW_CAD_ROOT", &ws_root_clone)
                .output()
                .unwrap();
            assert!(
                out.status.success(),
                "CLI worker failed: {}",
                String::from_utf8_lossy(&out.stdout)
            );
        })
    };

    for h in handles {
        h.join().unwrap();
    }
    #[cfg(windows)]
    cli_handle.join().unwrap();

    let lines: Vec<String> = std::fs::read_to_string(&trace_file)
        .unwrap()
        .lines()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let expected_lines = if cfg!(windows) { 14 } else { 12 };
    assert_eq!(lines.len(), expected_lines, "Expected {expected_lines} trace lines, got {lines:?}");
    let (pairs, rem) = lines.as_chunks::<2>();
    assert!(rem.is_empty(), "Expected even number of trace lines, got {lines:?}");
    for pair in pairs {
        let enter: Vec<&str> = pair[0].split_whitespace().collect();
        let exit: Vec<&str> = pair[1].split_whitespace().collect();
        assert_eq!(enter[0], "ENTER");
        assert_eq!(exit[0], "EXIT");
        assert_eq!(enter[1], exit[1], "Interleaved trace detected: {lines:?}");
    }
}

#[test]
fn gbk_max_path_and_chinese_boundary_probes() {
    let sep = std::path::MAIN_SEPARATOR;
    let (ws, runs_sub) = padded_boundary_workspace("sworks_it_gbk_测试装配体");
    let runs_root = ws.root.join(&runs_sub);
    let (_, prefix_bytes) = ansi_byte_len(&format!("{}{sep}", runs_root.display()));
    let (_, suffix_bytes) = ansi_byte_len(&format!("{sep}models{sep}.SLDPRT"));

    for (target_bytes, expected_status, expect_ok) in [
        (222usize, "ok", true),
        (223usize, "warn", true),
        (259usize, "warn", true),
        (260usize, "fail", false),
    ] {
        let rem = target_bytes
            .checked_sub(prefix_bytes + suffix_bytes)
            .expect("temp path prefix unexpectedly long");
        assert!((2..=112).contains(&rem), "rem={rem} out of schema ID bounds");
        let pid_len = (rem / 2).clamp(1, 48);
        let tid_len = rem - pid_len;
        let tid = "t".repeat(tid_len);
        let pid = "p".repeat(pid_len);

        let predicted = runs_root.join(&tid).join("models").join(format!("{pid}.SLDPRT"));
        let (_, actual_bytes) = ansi_byte_len(&predicted.display().to_string());
        assert_eq!(actual_bytes, target_bytes);

        let spec_file = ws.root.join(format!("spec_{target_bytes}.json"));
        std::fs::write(
            &spec_file,
            serde_json::to_string(&minimal_demo_spec(&tid, &pid)).unwrap(),
        )
        .unwrap();

        let init_out = Command::new(bin_path())
            .args(["spec-init", spec_file.to_str().unwrap()])
            .env("SW_CAD_ROOT", &ws.root)
            .output()
            .unwrap();
        let init_json: Value = serde_json::from_slice(&init_out.stdout).unwrap();
        assert_eq!(init_out.status.success(), expect_ok, "{init_json}");

        if expect_ok {
            assert_eq!(init_json["path_check"]["max_bytes"], target_bytes);
            assert_eq!(init_json["path_check"]["status"], expected_status);

            let doc_out = Command::new(bin_path())
                .args(["doctor", "--task-id", &tid])
                .env("SW_CAD_ROOT", &ws.root)
                .output()
                .unwrap();
            let doc_json: Value = serde_json::from_slice(&doc_out.stdout).unwrap();
            assert!(doc_out.status.success(), "{doc_json}");
            assert_eq!(doc_json["path_check"]["max_bytes"], target_bytes);
            assert_eq!(doc_json["path_check"]["status"], expected_status);
        } else {
            assert_eq!(init_json["error_code"], "SPEC_GATE_BLOCKED");
        }
    }
}

#[test]
fn path_traversal_drive_relative_all_gates_and_malformed_jsonrpc() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_sec", "runs");
    let addr = free_loopback_port();
    let addr_str = addr.to_string();

    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp --http");
    let _guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(10);
    let mut ready = false;
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            let (code, _) = http_request(addr, "GET", "/health", None);
            if code == 200 {
                ready = true;
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!(ready);

    // 1. Malformed JSON-RPC requests
    for (raw, expected_code) in [
        ("{not json", -32700i64),
        ("[]", -32600),
        (r#"{"id":1,"method":"ping"}"#, -32600),
        (r#"{"jsonrpc":"1.0","id":1,"method":"ping"}"#, -32600),
        (r#"{"jsonrpc":"2.0","id":1}"#, -32600),
        (r#"{"jsonrpc":"2.0","id":1,"method":"unknown/method"}"#, -32601),
        (r#"{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{}}"#, -32602),
        (
            r#"{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"nope","arguments":{}}}"#,
            -32601,
        ),
    ] {
        let (st, body) = http_request(addr, "POST", "/mcp", Some(raw));
        assert_eq!(st, 200, "raw={raw}");
        let j: Value = serde_json::from_str(&body).unwrap();
        assert_eq!(j["error"]["code"], expected_code, "raw={raw}, resp={j}");
    }

    // 2. All 5 Spec-First gated tools blocked before cad_spec_init
    for (tool, args) in [
        ("cad_run_script", json!({"kind": "part", "script": "x=1"})),
        ("cad_verify", json!({})),
        ("cad_render", json!({"file": "a.SLDPRT"})),
        ("cad_export", json!({"file": "a.SLDPRT"})),
        ("cad_finalize", json!({})),
    ] {
        let req = json!({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": { "name": tool, "arguments": args }
        });
        let (st, body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
        assert_eq!(st, 200);
        let j: Value = serde_json::from_str(&body).unwrap();
        assert_eq!(j["result"]["isError"], true, "{tool} should be blocked");
        let payload: Value =
            serde_json::from_str(j["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
        assert_eq!(payload["error_code"], "SPEC_GATE_BLOCKED");
    }

    // 3. Init valid spec, then verify traversal & drive-relative rejection across task_id and file
    let init_req = json!({
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": { "name": "cad_spec_init", "arguments": { "spec": minimal_demo_spec("sec_task", "bracket") } }
    });
    let (_, init_body) = http_request(addr, "POST", "/mcp", Some(&init_req.to_string()));
    let init_resp: Value = serde_json::from_str(&init_body).unwrap();
    assert_eq!(init_resp["result"]["isError"], false);

    for bad_tid in ["../other", "a/b", "a\\b", "bad.id"] {
        for (tool, args) in [
            ("cad_run_script", json!({"kind": "part", "script": "x=1", "task_id": bad_tid})),
            ("cad_verify", json!({"task_id": bad_tid})),
            ("cad_render", json!({"file": "a.SLDPRT", "task_id": bad_tid})),
            ("cad_export", json!({"file": "a.SLDPRT", "task_id": bad_tid})),
            ("cad_finalize", json!({"task_id": bad_tid})),
        ] {
            let req = json!({
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": { "name": tool, "arguments": args }
            });
            let (st, body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
            assert_eq!(st, 200);
            let j: Value = serde_json::from_str(&body).unwrap();
            assert_eq!(j["result"]["isError"], true, "{tool} allowed bad task_id {bad_tid}");
        }
    }

    for bad_file in [
        "../secret.SLDPRT",
        "sub\\..\\secret.SLDPRT",
        "C:foo.SLDPRT",
        "\\\\?\\C:\\a\\..\\b.SLDPRT",
        "",
        "foo\0.SLDPRT",
    ] {
        for tool in ["cad_inspect", "cad_render", "cad_export"] {
            let req = json!({
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": { "name": tool, "arguments": { "file": bad_file } }
            });
            let (st, body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
            assert_eq!(st, 200);
            let j: Value = serde_json::from_str(&body).unwrap();
            assert_eq!(j["result"]["isError"], true, "{tool} allowed bad file {bad_file:?}");
            let payload: Value =
                serde_json::from_str(j["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
            assert_eq!(payload["code"], "INVALID_PATH");
        }
    }

    // 4. Stdio malformed JSON-RPC resilience: stays alive across parse errors and blanks
    let mut stdio_child = Command::new(bin_path())
        .args(["serve", "--stdio"])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    {
        let mut stdin = stdio_child.stdin.take().unwrap();
        stdin
            .write_all(
                b"\n{broken\n[]\n{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}\n{\"jsonrpc\":\"2.0\",\"id\":99,\"method\":\"ping\"}\n",
            )
            .unwrap();
    }
    let stdio_out = stdio_child.wait_with_output().unwrap();
    assert!(stdio_out.status.success());
    let stdout_lines: Vec<&str> = std::str::from_utf8(&stdio_out.stdout)
        .unwrap()
        .lines()
        .collect();
    assert_eq!(stdout_lines.len(), 3);
    let l0: Value = serde_json::from_str(stdout_lines[0]).unwrap();
    let l1: Value = serde_json::from_str(stdout_lines[1]).unwrap();
    let l2: Value = serde_json::from_str(stdout_lines[2]).unwrap();
    assert_eq!(l0["error"]["code"], -32700);
    assert_eq!(l1["error"]["code"], -32600);
    assert_eq!(l2["id"], 99);
    assert_eq!(l2["result"], json!({}));
}

#[test]
fn concurrent_finalize_and_run_script_no_race_or_file_not_found() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_fin_race", "runs");
    let addr = free_loopback_port();
    let addr_str = addr.to_string();

    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .env("SW_TEST_SLOW_FINALIZE_MS", "200")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp --http");
    let _guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(10);
    let mut ready = false;
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            let (code, _) = http_request(addr, "GET", "/health", None);
            if code == 200 {
                ready = true;
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!(ready, "HTTP MCP server did not become ready on {addr}");

    // Case A: Implicit active_task — cad_finalize acquires sw_lock first, cad_run_script arrives ~50ms later.
    // Once cad_finalize completes (clearing active_task and deleting .scratch/), cad_run_script must reject
    // cleanly with SPEC_GATE_BLOCKED (never FILENOTFOUNDERROR on a deleted temp script).
    let init_implicit = json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "cad_spec_init",
            "arguments": { "spec": minimal_demo_spec("fin_implicit_task", "bracket") }
        }
    });
    let (st, body) = http_request(addr, "POST", "/mcp", Some(&init_implicit.to_string()));
    assert_eq!(st, 200);
    assert_eq!(
        serde_json::from_str::<Value>(&body).unwrap()["result"]["isError"],
        false
    );

    let fin_handle = std::thread::spawn(move || {
        let req = json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": { "name": "cad_finalize", "arguments": {} }
        });
        http_request(addr, "POST", "/mcp", Some(&req.to_string()))
    });
    std::thread::sleep(Duration::from_millis(50));
    let run_handle = std::thread::spawn(move || {
        let req = json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "cad_run_script",
                "arguments": { "kind": "part", "script": "x = 1\n" }
            }
        });
        http_request(addr, "POST", "/mcp", Some(&req.to_string()))
    });

    let (fin_st, fin_body) = fin_handle.join().unwrap();
    let (run_st, run_body) = run_handle.join().unwrap();
    assert_eq!(fin_st, 200);
    assert_eq!(run_st, 200);

    let fin_resp: Value = serde_json::from_str(&fin_body).unwrap();
    let run_resp: Value = serde_json::from_str(&run_body).unwrap();
    assert_eq!(fin_resp["result"]["isError"], false, "finalize failed: {fin_resp}");
    assert_eq!(
        run_resp["result"]["isError"], true,
        "implicit cad_run_script after finalize should be gated: {run_resp}"
    );
    let run_payload: Value =
        serde_json::from_str(run_resp["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
    assert_eq!(
        run_payload["error_code"], "SPEC_GATE_BLOCKED",
        "Expected SPEC_GATE_BLOCKED, got: {run_payload}"
    );
    assert!(
        !ws.root.join("runs/fin_implicit_task/.scratch").exists(),
        ".scratch should remain removed after finalize"
    );

    // Case B: Explicit task_id — cad_finalize acquires sw_lock first, cad_run_script arrives ~50ms later
    // with explicit task_id. It must recreate .scratch/ inside sw_lock and succeed cleanly (zero FILENOTFOUNDERROR).
    let init_explicit = json!({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {
            "name": "cad_spec_init",
            "arguments": { "spec": minimal_demo_spec("fin_explicit_task", "bracket") }
        }
    });
    let (st, body) = http_request(addr, "POST", "/mcp", Some(&init_explicit.to_string()));
    assert_eq!(st, 200);
    assert_eq!(
        serde_json::from_str::<Value>(&body).unwrap()["result"]["isError"],
        false
    );

    let fin_handle2 = std::thread::spawn(move || {
        let req = json!({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "cad_finalize",
                "arguments": { "task_id": "fin_explicit_task" }
            }
        });
        http_request(addr, "POST", "/mcp", Some(&req.to_string()))
    });
    std::thread::sleep(Duration::from_millis(50));
    let run_handle2 = std::thread::spawn(move || {
        let req = json!({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "cad_run_script",
                "arguments": {
                    "kind": "part",
                    "task_id": "fin_explicit_task",
                    "script": "x = 2\n"
                }
            }
        });
        http_request(addr, "POST", "/mcp", Some(&req.to_string()))
    });

    let (fin2_st, fin2_body) = fin_handle2.join().unwrap();
    let (run2_st, run2_body) = run_handle2.join().unwrap();
    assert_eq!(fin2_st, 200);
    assert_eq!(run2_st, 200);

    let fin2_resp: Value = serde_json::from_str(&fin2_body).unwrap();
    let run2_resp: Value = serde_json::from_str(&run2_body).unwrap();
    assert_eq!(fin2_resp["result"]["isError"], false, "finalize2 failed: {fin2_resp}");
    assert_eq!(
        run2_resp["result"]["isError"], false,
        "explicit cad_run_script after finalize failed unexpectedly: {run2_resp}"
    );
    let scratch_leftover: Vec<String> =
        std::fs::read_dir(ws.root.join("runs/fin_explicit_task/.scratch"))
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
    assert!(
        scratch_leftover.is_empty(),
        "Expected no leftover temp scripts, got {scratch_leftover:?}"
    );
}

const STUB_WORKER_RUNNER_PY: &str = r#"import argparse, contextlib, io, json, os, runpy, sys, traceback
from pathlib import Path

def dispatch(argv):
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run-script")
    r.add_argument("--config", required=True)
    r.add_argument("--kind", required=True)
    r.add_argument("--script", required=True)
    r.add_argument("--task-dir", required=True)
    r.add_argument("--spec", required=True)
    args = p.parse_args(argv)
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    try:
        runpy.run_path(args.script, init_globals={"spec": spec, "task_dir": args.task_dir}, run_name="__main__")
        return {"ok": True, "command": "run-script", "data": {"worker_pid": os.getpid(), "outputs": []}, "error": None, "warnings": []}
    except Exception as exc:
        return {"ok": False, "command": "run-script", "data": None, "error": {"code": type(exc).__name__.upper(), "message": str(exc), "traceback": traceback.format_exc()}, "warnings": []}

def main():
    if "--worker" in sys.argv[1:]:
        real_out = sys.stdout
        sys.stdout = sys.stderr
        real_out.write(json.dumps({"ready": True, "protocol": 1}) + "\n")
        real_out.flush()
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            req = json.loads(raw)
            buf = io.StringIO()
            old_env = {}
            for k, v in (req.get("env") or {}).items():
                old_env[k] = os.environ.get(k)
                os.environ[k] = str(v)
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                env = dispatch(req["argv"])
            for k, old in old_env.items():
                if old is None: os.environ.pop(k, None)
                else: os.environ[k] = old
            env["id"] = req.get("id")
            env["stderr"] = buf.getvalue()
            real_out.write(json.dumps(env, ensure_ascii=True) + "\n")
            real_out.flush()
        return 0
    env = dispatch(sys.argv[1:])
    print(json.dumps(env, ensure_ascii=True))
    return 0 if env["ok"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
"#;

#[cfg(windows)]
fn terminate_win32_pid(pid: u32) {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::Threading::{OpenProcess, TerminateProcess, WaitForSingleObject, PROCESS_TERMINATE};
    const SYNCHRONIZE: u32 = 0x0010_0000;
    let h = unsafe { OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, 0, pid) };
    assert!(!h.is_null(), "OpenProcess failed for PID {pid}");
    unsafe {
        TerminateProcess(h, 1);
        WaitForSingleObject(h, 5000);
        CloseHandle(h);
    }
}

#[cfg(not(windows))]
fn terminate_win32_pid(pid: u32) {
    let status = Command::new("kill")
        .args(["-9", &pid.to_string()])
        .status()
        .expect("run kill -9");
    assert!(status.success(), "kill -9 failed for PID {pid}");
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline && is_win32_pid_alive(pid) {
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn warm_worker_reuses_pid_and_recovers_from_crash_and_timeout() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_worker", "runs");
    std::fs::write(ws.root.join("sw_kit/runner.py"), STUB_WORKER_RUNNER_PY).unwrap();

    let addr = free_loopback_port();
    let addr_str = addr.to_string();
    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped())
        .spawn().expect("spawn --http");
    let _guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            if http_request(addr, "GET", "/health", None).0 == 200 { break; }
        }
        std::thread::sleep(Duration::from_millis(50));
    }

    let call = |id: u64, tool: &str, args: Value| -> (bool, Value) {
        let req = json!({"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":tool,"arguments":args}});
        let (st, body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
        assert_eq!(st, 200);
        let j: Value = serde_json::from_str(&body).unwrap();
        let err = j["result"]["isError"].as_bool().unwrap();
        let payload: Value = serde_json::from_str(j["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
        (err, payload)
    };

    assert!(!call(1, "cad_spec_init", json!({"spec": minimal_demo_spec("worker_task", "bracket")})).0);

    // 1. Two sequential calls share the EXACT SAME warm Python worker PID
    let (e1, p1) = call(2, "cad_run_script", json!({"kind": "part", "script": "x = 1\n"}));
    let (e2, p2) = call(3, "cad_run_script", json!({"kind": "part", "script": "x = 2\n"}));
    assert!(!e1 && !e2, "p1={p1}, p2={p2}");
    let pid1 = p1["data"]["worker_pid"].as_u64().unwrap() as u32;
    let pid2 = p2["data"]["worker_pid"].as_u64().unwrap() as u32;
    assert_eq!(pid1, pid2, "Expected warm worker PID reuse");

    // 2. Burst of 20 warm calls should be very fast (< 2s) and keep same PID
    let t0 = Instant::now();
    for i in 0..20u64 {
        let (e, p) = call(10 + i, "cad_run_script", json!({"kind": "part", "script": "y = 42\n"}));
        assert!(!e, "burst call {i} failed: {p}");
        assert_eq!(p["data"]["worker_pid"].as_u64().unwrap() as u32, pid1);
    }
    assert!(t0.elapsed() < Duration::from_secs(3), "20 warm worker calls took {:?}", t0.elapsed());

    // 3. External worker crash recovery: kill warm worker PID -> next call transparently respawns!
    terminate_win32_pid(pid1);
    assert!(!is_win32_pid_alive(pid1));
    let (e3, p3) = call(40, "cad_run_script", json!({"kind": "part", "script": "z = 3\n"}));
    assert!(!e3, "Crash recovery failed: {p3}");
    let pid3 = p3["data"]["worker_pid"].as_u64().unwrap() as u32;
    assert_ne!(pid3, pid1, "Expected newly spawned worker PID after crash");

    // 4. Timeout hard-kills worker, preserves .scratch/last_failed.py, and next call respawns cleanly
    let (e4, p4) = call(41, "cad_run_script", json!({"kind": "part", "script": "import time\ntime.sleep(15)\n", "timeout_secs": 1}));
    assert!(e4 && p4["code"] == "RUNNER_ERROR" && p4["message"].as_str().unwrap().contains("timed out"), "p4={p4}");
    std::thread::sleep(Duration::from_millis(200));
    assert!(!is_win32_pid_alive(pid3), "Timed-out worker PID {pid3} survived kill");
    assert!(ws.root.join("runs/worker_task/.scratch/last_failed.py").is_file());

    let (e5, p5) = call(42, "cad_run_script", json!({"kind": "part", "script": "ok = True\n"}));
    assert!(!e5, "Respawn after timeout failed: {p5}");
    let pid5 = p5["data"]["worker_pid"].as_u64().unwrap() as u32;
    assert_ne!(pid5, pid3);
    assert!(!ws.root.join("runs/worker_task/.scratch/last_failed.py").exists());
}

#[test]
fn cad_drawing_standalone_spec_free_and_gbk_max_path() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_drw_free", "runs");

    // 1. file="all" without an active Spec task is blocked by Spec-First gate
    let all_out = Command::new(bin_path())
        .args(["drawing", "all"])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    assert!(!all_out.status.success());
    let all_json: Value = serde_json::from_slice(&all_out.stdout).unwrap();
    assert_eq!(all_json["error_code"], "SPEC_GATE_BLOCKED");

    // 2. Standalone Spec-free cad_drawing on an external .STEP file succeeds without cad_spec_init
    let ext_step = ws.root.join("ext_part.STEP");
    std::fs::write(&ext_step, "ISO-10303-21;").unwrap();
    let drw_out = Command::new(bin_path())
        .args([
            "drawing",
            "ext_part.STEP",
            "--sheet-size",
            "a3",
            "--standard",
            "gb",
            "--views",
            "front,top,left,iso",
        ])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    assert!(
        drw_out.status.success(),
        "Standalone drawing CLI failed: {}",
        String::from_utf8_lossy(&drw_out.stdout)
    );
    let drw_json: Value = serde_json::from_slice(&drw_out.stdout).unwrap();
    assert_eq!(drw_json["ok"], true);
    assert!(drw_json["task_id"].is_null());
    assert_eq!(drw_json["data"]["mode"], "standalone");
    assert!(drw_json["data"]["spec"].is_null());
    assert_eq!(drw_json["data"]["opts"]["sheet_size"], "A3");
    assert!(ws.root.join("runs/ext_part_drw/drawings/ext_part.SLDDRW").is_file());
    assert!(ws.root.join("runs/ext_part_drw/models").is_dir());

    // 3. Non-ASCII external STEP stem sanitizes task directory to ext_model_drw
    let cjk_step = ws.root.join("法兰支架.STEP");
    std::fs::write(&cjk_step, "ISO-10303-21;").unwrap();
    let cjk_out = Command::new(bin_path())
        .args(["drawing", "法兰支架.STEP"])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    assert!(cjk_out.status.success(), "{}", String::from_utf8_lossy(&cjk_out.stdout));
    let cjk_json: Value = serde_json::from_slice(&cjk_out.stdout).unwrap();
    assert!(cjk_json["task_dir"].as_str().unwrap().ends_with("ext_model_drw"));
    assert!(ws.root.join("runs/ext_model_drw/drawings").is_dir());

    // 4. DrawingCheck failure propagates DRAWING_CHECK_FAILED
    std::fs::write(ws.root.join("fail_check.STEP"), "ISO-10303-21;").unwrap();
    let fail_out = Command::new(bin_path())
        .args(["drawing", "fail_check.STEP", "--out-dir", "runs/fail_drw_out"])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    assert!(!fail_out.status.success());
    let fail_json: Value = serde_json::from_slice(&fail_out.stdout).unwrap();
    assert_eq!(fail_json["code"], "DRAWING_CHECK_FAILED");

    // 5. GBK MAX_PATH check rejects >= 260 ANSI-byte predicted .SLDDRW path in standalone mode
    let long_out = format!("runs/{}", "long_目录_".repeat(32));
    let maxp_out = Command::new(bin_path())
        .args(["drawing", "ext_part.STEP", "--out-dir", &long_out])
        .env("SW_CAD_ROOT", &ws.root)
        .output()
        .unwrap();
    assert!(!maxp_out.status.success());
    let maxp_json: Value = serde_json::from_slice(&maxp_out.stdout).unwrap();
    assert_eq!(maxp_json["code"], "MAX_PATH_EXCEEDED");
}

#[test]
fn cad_drawing_spec_linked_verify_export_and_invalid_params() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_drw_spec", "runs");
    let addr = free_loopback_port();
    let addr_str = addr.to_string();

    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp --http");
    let _guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            if http_request(addr, "GET", "/health", None).0 == 200 {
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }

    let call = |id: u64, tool: &str, args: Value| -> (bool, Value) {
        let req = json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": "tools/call",
            "params": { "name": tool, "arguments": args }
        });
        let (st, body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
        assert_eq!(st, 200);
        let j: Value = serde_json::from_str(&body).unwrap();
        let err = j["result"]["isError"].as_bool().unwrap();
        let payload: Value =
            serde_json::from_str(j["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
        (err, payload)
    };

    // 1. Traversal & invalid parameter rejection on cad_drawing
    for (bad_args, expected_code) in [
        (json!({"file": "../evil.STEP"}), "INVALID_PATH"),
        (json!({"file": "C:rel.STEP"}), "INVALID_PATH"),
        (json!({"file": ""}), "INVALID_PATH"),
        (json!({"file": "a.STEP", "out_dir": "../escape"}), "INVALID_PATH"),
        (json!({"file": "a.STEP", "template": "../escape.drwdot"}), "INVALID_PATH"),
        (json!({"file": "readme.txt"}), "INVALID_PARAMS"),
        (json!({"file": "a.STEP", "standard": "din"}), "INVALID_PARAMS"),
        (json!({"file": "a.STEP", "projection": "oblique"}), "INVALID_PARAMS"),
        (json!({"file": "a.STEP", "sheet_size": "B4"}), "INVALID_PARAMS"),
        (json!({"file": "a.STEP", "views": ["diagonal"]}), "INVALID_PARAMS"),
        (json!({"file": "a.STEP", "formats": ["svg"]}), "INVALID_PARAMS"),
    ] {
        let (err, payload) = call(100, "cad_drawing", bad_args.clone());
        assert!(err, "Expected error for {bad_args}: {payload}");
        assert_eq!(payload["code"], expected_code, "args={bad_args}, payload={payload}");
    }

    // 2. Spec with dangling drawing.target_id is rejected by cad_spec_init
    let mut bad_spec = minimal_demo_spec("drw_bad_spec", "bracket");
    bad_spec["drawings"] = json!([{
        "id": "ghost_drw",
        "target_id": "nonexistent_part",
        "target_kind": "part",
        "expected": { "min_views": 3 }
    }]);
    let (err, bad_p) = call(1, "cad_spec_init", json!({"spec": bad_spec}));
    assert!(err && bad_p["error_code"] == "SPEC_GATE_BLOCKED");

    // 3. Valid spec with drawings[] initializes runs/drw_task/drawings/
    let mut spec = minimal_demo_spec("drw_task", "bracket");
    spec["drawings"] = json!([{
        "id": "bracket",
        "target_id": "bracket",
        "target_kind": "part",
        "sheet_size": "A4",
        "expected": { "min_views": 3, "min_dimensions": 2 }
    }]);
    let (err, init_p) = call(2, "cad_spec_init", json!({"spec": spec}));
    assert!(!err && init_p["ok"] == true, "{init_p}");
    assert_eq!(init_p["drawing_ids"], json!(["bracket"]));
    let task_dir = ws.root.join("runs/drw_task");
    assert!(task_dir.join("drawings").is_dir());

    // Create dummy bracket.SLDPRT in models/
    std::fs::write(task_dir.join("models/bracket.SLDPRT"), "part").unwrap();

    // 4. cad_run_script(kind="drawing") passes SWORKS_DRAWINGS_DIR & SW_CAD_DRAWINGS_DIR
    let env_check_py = ws.root.join("drw_env_out.txt");
    let script = format!(
        "import os\nassert os.environ['SWORKS_KIND'] == 'drawing'\nassert os.environ['SWORKS_DRAWINGS_DIR'].endswith('drawings')\nassert os.environ['SW_CAD_DRAWINGS_DIR'].endswith('drawings')\nopen(r'{}', 'w').write('ok')\n",
        env_check_py.display()
    );
    let (err, rs_p) = call(3, "cad_run_script", json!({"kind": "drawing", "script": script}));
    assert!(!err && rs_p["ok"] == true, "{rs_p}");
    assert_eq!(std::fs::read_to_string(&env_check_py).unwrap(), "ok");

    // 5. Before cad_drawing generates bracket.SLDDRW, cad_verify fails on missing drawing
    let (err, ver_before) = call(4, "cad_verify", json!({}));
    assert!(!err && ver_before["passed"] == false, "{ver_before}");
    assert_eq!(ver_before["report"]["drawing_results"][0]["passed"], false);

    // 6. Spec-linked cad_drawing automatically links active task & passes views="auto"
    let (err, drw_p) = call(5, "cad_drawing", json!({"file": "bracket.SLDPRT", "views": "auto"}));
    assert!(!err && drw_p["ok"] == true, "{drw_p}");
    assert_eq!(drw_p["task_id"], "drw_task");
    assert_eq!(drw_p["data"]["mode"], "spec");
    assert_eq!(drw_p["data"]["opts"]["views"], json!(["auto"]));
    assert!(task_dir.join("drawings/bracket.SLDDRW").is_file());

    // 7. cad_verify now passes including drawing_results & ## Drawings markdown section
    let (err, ver_after) = call(6, "cad_verify", json!({}));
    assert!(!err && ver_after["passed"] == true, "{ver_after}");
    assert_eq!(ver_after["report"]["drawing_results"][0]["passed"], true);
    let report_md = std::fs::read_to_string(task_dir.join("checks/report.md")).unwrap();
    assert!(report_md.contains("## Drawings"));

    // 8. cad_inspect and cad_export resolve bare "bracket.SLDDRW" inside runs/drw_task/drawings/
    let (err, insp_p) = call(7, "cad_inspect", json!({"file": "bracket.SLDDRW"}));
    assert!(!err && insp_p["data"]["kind"] == "drawing", "{insp_p}");

    let (err, exp_p) = call(8, "cad_export", json!({"file": "bracket.SLDDRW", "formats": ["pdf", "dxf", "dwg"]}));
    assert!(!err && exp_p["ok"] == true, "{exp_p}");
    assert_eq!(exp_p["data"]["exports"].as_array().unwrap().len(), 3);

    // Invalid format on .SLDDRW (e.g. "step") is rejected with INVALID_PARAMS
    let (err, bad_exp) = call(9, "cad_export", json!({"file": "bracket.SLDDRW", "formats": ["step"]}));
    assert!(err && bad_exp["code"] == "INVALID_PARAMS", "{bad_exp}");

    // 9. cad_finalize records drawings in manifest.json and clears active task
    let (err, fin_p) = call(10, "cad_finalize", json!({}));
    assert!(!err && fin_p["ok"] == true, "{fin_p}");
    let mf: Value = serde_json::from_str(&std::fs::read_to_string(task_dir.join("manifest.json")).unwrap()).unwrap();
    assert_eq!(mf["artifacts"]["drawings"], json!(["drawings/bracket.SLDDRW"]));

    // 10. Standalone cad_export on .SLDDRW works even with NO active Spec task, and catches DRAWING_CHECK_FAILED
    let (err, stand_exp) = call(11, "cad_export", json!({"file": "runs/drw_task/drawings/bracket.SLDDRW"}));
    assert!(!err && stand_exp["ok"] == true, "{stand_exp}");
    assert_eq!(stand_exp["data"]["exports"].as_array().unwrap().len(), 2);

    std::fs::write(task_dir.join("drawings/fail_check.SLDDRW"), "bad").unwrap();
    let (err, fail_exp) = call(12, "cad_export", json!({"file": "runs/drw_task/drawings/fail_check.SLDDRW"}));
    assert!(err && fail_exp["code"] == "DRAWING_CHECK_FAILED", "{fail_exp}");
}

fn assert_strict_mcp_schema_node(node: &Value, path: &str) {
    assert_strict_mcp_schema_node_inner(node, path, false);
}

fn assert_strict_mcp_schema_node_inner(node: &Value, path: &str, require_desc: bool) {
    let Some(obj) = node.as_object() else { return; };
    if require_desc {
        let desc = obj.get("description").and_then(Value::as_str).unwrap_or("").trim();
        assert!(
            !desc.is_empty(),
            "Missing or empty 'description' on schema node at {path}"
        );
    }
    assert!(
        !obj.contains_key("oneOf"),
        "Strict MCP client compatibility violation: 'oneOf' found at {path}"
    );
    assert!(
        !obj.contains_key("const"),
        "Strict MCP client compatibility violation: 'const' found at {path}"
    );
    if let Some(ty) = obj.get("type").and_then(Value::as_str) {
        if ty == "array" {
            assert!(obj.contains_key("items"), "Missing 'items' on array schema at {path}");
        }
        if ty == "object" {
            assert!(obj.contains_key("properties"), "Missing 'properties' on object schema at {path}");
        }
    }
    if let Some(props) = obj.get("properties").and_then(Value::as_object) {
        for (k, v) in props {
            assert_strict_mcp_schema_node_inner(v, &format!("{path}.properties.{k}"), true);
        }
    }
    if let Some(items) = obj.get("items") {
        assert_strict_mcp_schema_node_inner(items, &format!("{path}.items"), true);
    }
    if let Some(add_props) = obj.get("additionalProperties").filter(|v| v.is_object()) {
        assert_strict_mcp_schema_node_inner(add_props, &format!("{path}.additionalProperties"), true);
    }
    if let Some(any_of) = obj.get("anyOf").and_then(Value::as_array) {
        for (idx, branch) in any_of.iter().enumerate() {
            assert_strict_mcp_schema_node_inner(branch, &format!("{path}.anyOf[{idx}]"), true);
        }
    }
}

#[test]
fn mcp_protocol_versions_strict_tool_schemas_null_args_and_batches() {
    let ws = TempWorkspace::new_with_stub_runner("sw_cad_it_mcp_strict", "runs");
    let (_, demo_spec, _) = load_schema_and_demo();
    let addr = free_loopback_port();
    let addr_str = addr.to_string();

    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp --http");
    let _guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            if http_request(addr, "GET", "/health", None).0 == 200 {
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }

    // 1. Protocol version negotiation across 2024-11-05, 2025-03-26, 2025-06-18, 2025-11-25, and future unknown
    for (req_ver, exp_ver) in [
        ("2024-11-05", "2024-11-05"),
        ("2025-03-26", "2025-03-26"),
        ("2025-06-18", "2025-06-18"),
        ("2025-11-25", "2025-11-25"),
        ("2099-01-01", "2025-03-26"),
    ] {
        let req = json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": { "protocolVersion": req_ver }
        });
        let (st, body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
        assert_eq!(st, 200);
        let resp: Value = serde_json::from_str(&body).unwrap();
        assert_eq!(resp["result"]["protocolVersion"], exp_ver, "req_ver={req_ver}");
        let instr = resp["result"]["instructions"]
            .as_str()
            .expect("initialize result must include instructions string");
        assert!(
            !instr.trim().is_empty()
                && instr.contains("cad_doctor")
                && instr.contains("cad_spec_init")
                && instr.contains("cad_drawing"),
            "initialize instructions missing core workflow guidance: {instr}"
        );
    }

    // 2. Strict schema + Glama TDQS annotations/descriptions audit across all 10 tools
    let (_, list_body) = http_request(
        addr,
        "POST",
        "/mcp",
        Some(&json!({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": null}).to_string()),
    );
    let list_resp: Value = serde_json::from_str(&list_body).unwrap();
    let tools = list_resp["result"]["tools"].as_array().unwrap();
    assert_eq!(tools.len(), 10);

    for t in tools {
        let name = t["name"].as_str().unwrap();
        let title = t["title"].as_str().unwrap_or("").trim();
        assert!(!title.is_empty(), "Tool '{name}' missing non-empty title");

        let desc = t["description"].as_str().unwrap_or("");
        let desc_len = desc.chars().count();
        assert!(
            (200..=900).contains(&desc_len) && (200..=900).contains(&desc.len()),
            "Tool '{name}' description length {desc_len} chars ({} bytes) outside 200..=900",
            desc.len()
        );
        assert!(
            (desc.contains("cad_spec_init") || desc.contains("Spec-First")) && desc.contains("Returns "),
            "Tool '{name}' description must cover cad_spec_init/Spec-First prerequisite and Returns output fields: {desc}"
        );

        let ann = t["annotations"]
            .as_object()
            .unwrap_or_else(|| panic!("Tool '{name}' missing annotations object"));
        assert!(
            ann.get("title").and_then(Value::as_str).is_some_and(|s| !s.trim().is_empty()),
            "Tool '{name}' annotations.title missing"
        );
        for hint in ["readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"] {
            assert!(
                ann.get(hint).is_some_and(Value::is_boolean),
                "Tool '{name}' annotations.{hint} must be boolean"
            );
        }
        assert_eq!(ann["openWorldHint"], json!(false), "Tool '{name}' openWorldHint must be false");
        let expected_ro = matches!(name, "cad_doctor" | "cad_inspect");
        let expected_destr = name == "cad_finalize";
        let expected_idemp = !matches!(name, "cad_session" | "cad_run_script");
        assert_eq!(ann["readOnlyHint"], json!(expected_ro), "Tool '{name}' readOnlyHint mismatch");
        assert_eq!(ann["destructiveHint"], json!(expected_destr), "Tool '{name}' destructiveHint mismatch");
        assert_eq!(ann["idempotentHint"], json!(expected_idemp), "Tool '{name}' idempotentHint mismatch");

        let schema = &t["inputSchema"];
        assert_strict_mcp_schema_node(schema, name);
        let compiled = jsonschema::draft202012::new(schema)
            .unwrap_or_else(|e| panic!("Tool '{name}' inputSchema failed Draft 2020-12 compilation: {e}"));

        if name == "cad_spec_init" {
            assert!(compiled.is_valid(&json!({ "spec": demo_spec })));
            assert!(compiled.is_valid(&json!({ "spec": "tests/demo_spec.json" })));
            assert!(!compiled.is_valid(&json!({ "spec": "" })));
        }
        if name == "cad_drawing" {
            assert!(compiled.is_valid(&json!({
                "file": "bracket.SLDPRT",
                "views": ["auto"],
                "sections": [{ "parent_view": "main", "orientation": "horizontal", "offset_mm": 0.0, "label": "A" }],
                "details": [{ "parent_view": "main", "center_uv_mm": [5.0, 10.0], "radius_mm": 12.0, "scale_factor": 2.0, "label": "B" }],
                "formats": ["slddrw", "pdf", "dxf", "png"],
                "title_block": { "title": "Bracket", "drawing_no": "BRK-001", "material": "6061-T6" },
                "notes": ["1. Deburr all sharp edges."]
            })));
        }
    }

    // 3. tools/call with "arguments": null succeeds on zero-required-arg tools (e.g. cad_doctor)
    let null_args_req = format!(
        "\u{feff}{}",
        json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": { "name": "cad_doctor", "arguments": null }
        })
    );
    let (st, body) = http_request(addr, "POST", "/mcp", Some(&null_args_req));
    assert_eq!(st, 200);
    let doc_resp: Value = serde_json::from_str(&body).unwrap();
    assert!(doc_resp.get("error").is_none(), "Null arguments caused JSON-RPC error: {doc_resp}");
    assert_eq!(doc_resp["result"]["isError"], false, "cad_doctor failed: {doc_resp}");

    // 4. JSON-RPC 2.0 batch requests & notification-only batch
    let batch_req = json!([
        { "jsonrpc": "2.0", "id": 10, "method": "ping" },
        { "jsonrpc": "2.0", "method": "notifications/initialized" },
        { "jsonrpc": "2.0", "id": 11, "method": "resources/list" }
    ]);
    let (st, body) = http_request(addr, "POST", "/mcp", Some(&batch_req.to_string()));
    assert_eq!(st, 200);
    let batch_resp: Value = serde_json::from_str(&body).unwrap();
    let arr = batch_resp.as_array().expect("Expected JSON array batch response");
    assert_eq!(arr.len(), 2);
    assert_eq!(arr[0]["id"], 10);
    assert_eq!(arr[1]["id"], 11);
    assert_eq!(arr[1]["result"]["resources"], json!([]));

    let notif_batch = json!([
        { "jsonrpc": "2.0", "method": "notifications/initialized" },
        { "jsonrpc": "2.0", "method": "notifications/cancelled", "params": { "requestId": 99 } }
    ]);
    let (st, body) = http_request(addr, "POST", "/mcp", Some(&notif_batch.to_string()));
    assert_eq!(st, 202);
    assert!(body.is_empty());
}

#[test]
fn stale_active_task_deleted_task_dir_file_all_and_reserved_windows_paths() {
    let (ws, runs_sub_buf) = padded_boundary_workspace("sw_cad_it_dual_edge");
    let runs_sub = runs_sub_buf.as_str();
    let ext_dir = std::env::temp_dir().join(format!("sw_cad_ext_{}", uuid::Uuid::new_v4()));
    std::fs::create_dir_all(&ext_dir).unwrap();

    let addr = free_loopback_port();
    let addr_str = addr.to_string();
    let child = Command::new(bin_path())
        .args(["--http", &addr_str])
        .env("SW_CAD_ROOT", &ws.root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn sworks-mcp --http");
    let _guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        if let Ok(s) = TcpStream::connect_timeout(&addr, Duration::from_millis(200)) {
            let _ = s.shutdown(std::net::Shutdown::Both);
            if http_request(addr, "GET", "/health", None).0 == 200 {
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }

    let call = |id: u64, tool: &str, args: Value| -> (bool, Value) {
        let req = json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": "tools/call",
            "params": { "name": tool, "arguments": args }
        });
        let (st, body) = http_request(addr, "POST", "/mcp", Some(&req.to_string()));
        assert_eq!(st, 200);
        let j: Value = serde_json::from_str(&body).unwrap();
        let err = j["result"]["isError"].as_bool().unwrap();
        let payload: Value =
            serde_json::from_str(j["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
        (err, payload)
    };

    // 1. Initialize "old_task" so .cad/active_task.txt points to "old_task"
    let (err, init_old) = call(1, "cad_spec_init", json!({ "spec": minimal_demo_spec("old_task", "bracket") }));
    assert!(!err && init_old["ok"] == true, "{init_old}");
    let old_task_dir = ws.root.join(runs_sub).join("old_task");
    assert!(old_task_dir.join("spec.json").is_file());

    // 2. External STEP files (both workspace-relative inbox/part.step and completely outside workspace)
    //    MUST run in Standalone Spec-Free Mode even while "old_task" is active!
    std::fs::create_dir_all(ws.root.join("inbox")).unwrap();
    std::fs::write(ws.root.join("inbox/part.step"), "ISO-10303-21;").unwrap();
    let vendor_step = ext_dir.join("vendor.step");
    std::fs::write(&vendor_step, "ISO-10303-21;").unwrap();

    let (err, inbox_drw) = call(2, "cad_drawing", json!({ "file": "inbox/part.step" }));
    assert!(!err && inbox_drw["ok"] == true, "{inbox_drw}");
    assert!(inbox_drw["task_id"].is_null(), "Expected standalone null task_id, got {inbox_drw}");
    assert_eq!(inbox_drw["data"]["mode"], "standalone");
    assert!(ws.root.join(runs_sub).join("part_drw/drawings/part.SLDDRW").is_file());
    assert!(!old_task_dir.join("drawings/part.SLDDRW").exists());

    let (err, vendor_drw) = call(3, "cad_drawing", json!({ "file": vendor_step.display().to_string() }));
    assert!(!err && vendor_drw["ok"] == true, "{vendor_drw}");
    assert!(vendor_drw["task_id"].is_null(), "Expected standalone null task_id, got {vendor_drw}");
    assert_eq!(vendor_drw["data"]["mode"], "standalone");
    let vendor_slddrw = ws.root.join(runs_sub).join("vendor_drw/drawings/vendor.SLDDRW");
    assert!(vendor_slddrw.is_file());

    // 3. Standalone cad_export on external .SLDDRW while "old_task" is active must NOT attach to "old_task"
    let ext_slddrw = ext_dir.join("standalone_sheet.SLDDRW");
    std::fs::write(&ext_slddrw, "stub slddrw").unwrap();
    let (err, exp_ext) = call(4, "cad_export", json!({ "file": ext_slddrw.display().to_string(), "formats": ["pdf", "dxf"] }));
    assert!(!err && exp_ext["ok"] == true, "{exp_ext}");
    assert!(exp_ext.get("task_id").is_none(), "Unexpected task_id on standalone export: {exp_ext}");
    assert!(ext_dir.join("exports/standalone_sheet.pdf").is_file());
    assert!(!old_task_dir.join("exports/standalone_sheet.pdf").exists());

    // 4. Delete runs/old_task directory while .cad/active_task.txt STILL points to "old_task"!
    std::fs::remove_dir_all(&old_task_dir).unwrap();
    assert!(ws.root.join(".cad/active_task.txt").is_file());

    let (err, after_del_drw) = call(5, "cad_drawing", json!({ "file": "inbox/part.step" }));
    assert!(!err && after_del_drw["data"]["mode"] == "standalone", "{after_del_drw}");

    let (err, after_del_exp) = call(6, "cad_export", json!({ "file": vendor_slddrw.display().to_string(), "formats": ["pdf"] }));
    assert!(!err && after_del_exp["ok"] == true, "{after_del_exp}");

    let (err, after_del_insp) = call(7, "cad_inspect", json!({ "file": vendor_slddrw.display().to_string() }));
    assert!(!err && after_del_insp["data"]["kind"] == "drawing", "{after_del_insp}");

    let (err, after_del_doc) = call(8, "cad_doctor", json!({}));
    assert!(!err && after_del_doc["active_task"].is_null(), "{after_del_doc}");

    // Gated tool still enforces Spec-First gate when active_task directory was deleted
    let (err, gated_ver) = call(9, "cad_verify", json!({}));
    assert!(err && gated_ver["error_code"] == "SPEC_GATE_BLOCKED", "{gated_ver}");

    // 5. cad_drawing(file="all") passes --file all in Spec-linked mode AND enforces GBK MAX_PATH on predicted .SLDDRW!
    let (err, init_all_ok) = call(10, "cad_spec_init", json!({ "spec": minimal_demo_spec("all_ok_task", "bracket") }));
    assert!(!err && init_all_ok["ok"] == true, "{init_all_ok}");
    let (err, all_ok_drw) = call(11, "cad_drawing", json!({ "file": "all" }));
    assert!(!err && all_ok_drw["ok"] == true, "{all_ok_drw}");
    assert_eq!(all_ok_drw["task_id"], "all_ok_task");
    assert_eq!(all_ok_drw["data"]["mode"], "spec");
    assert_eq!(all_ok_drw["data"]["source_file"], "all");

    // Craft a task where models/<pid>.SLDPRT is 258 ANSI bytes (warn -> allowed by cad_spec_init),
    // so drawings/<pid>.SLDDRW is 260 ANSI bytes (fail -> rejected by cad_drawing(file="all") with MAX_PATH_EXCEEDED!)
    let sep = std::path::MAIN_SEPARATOR;
    let runs_root = ws.root.join(runs_sub);
    let (_, prefix_bytes) = ansi_byte_len(&format!("{}{sep}", runs_root.display()));
    let (_, model_suffix) = ansi_byte_len(&format!("{sep}models{sep}.SLDPRT"));
    let rem = 258usize.checked_sub(prefix_bytes + model_suffix).unwrap();
    let pid_len = (rem / 2).clamp(1, 48);
    let tid_len = rem - pid_len;
    let boundary_tid = "b".repeat(tid_len);
    let boundary_pid = "p".repeat(pid_len);

    let (_, drw_bytes) = ansi_byte_len(
        &runs_root
            .join(&boundary_tid)
            .join("drawings")
            .join(format!("{boundary_pid}.SLDDRW"))
            .display()
            .to_string(),
    );
    assert_eq!(drw_bytes, 260);

    let (err, init_258) = call(12, "cad_spec_init", json!({ "spec": minimal_demo_spec(&boundary_tid, &boundary_pid) }));
    assert!(!err && init_258["path_check"]["status"] == "warn", "{init_258}");

    let (err, all_maxp) = call(13, "cad_drawing", json!({ "file": "all" }));
    assert!(err && all_maxp["code"] == "MAX_PATH_EXCEEDED", "Expected MAX_PATH_EXCEEDED for 260-byte .SLDDRW, got {all_maxp}");

    // 6. Windows reserved device names, trailing dots/spaces, ADS, and device namespace rejection
    for bad_path in [
        "CON.STEP",
        "nul.SLDPRT",
        "COM1.SLDDRW",
        "runs/LPT9/part.STEP",
        "part.STEP.",
        "part.STEP ",
        "runs/bad./part.STEP",
        "part.STEP:stream",
        r"\\.\CON",
    ] {
        let (err, p_drw) = call(100, "cad_drawing", json!({ "file": bad_path }));
        assert!(err && p_drw["code"] == "INVALID_PATH", "bad_path={bad_path}, got={p_drw}");
        let (err, p_exp) = call(101, "cad_export", json!({ "file": bad_path }));
        assert!(err && p_exp["code"] == "INVALID_PATH", "bad_path={bad_path}, got={p_exp}");
        let (err, p_ins) = call(102, "cad_inspect", json!({ "file": bad_path }));
        assert!(err && p_ins["code"] == "INVALID_PATH", "bad_path={bad_path}, got={p_ins}");
    }

    let (err, bad_con_spec) = call(110, "cad_spec_init", json!({ "spec": minimal_demo_spec("CON", "bracket") }));
    assert!(err && bad_con_spec["error_code"] == "SPEC_GATE_BLOCKED", "{bad_con_spec}");

    let _ = std::fs::remove_dir_all(&ext_dir);
}
