"""Live SolidWorks 2021-2026 End-to-End Acceptance Harness (Stdio MCP + HTTP /mcp).

Run during live verification (not in fast non-SW unit test runs):
  python tests/e2e_sw.py
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sw_kit import export as sw_export, session as sw_session  # noqa: E402

EXE_PATH = REPO_ROOT / "target" / "release" / "sworks-mcp.exe"
DEMO_SPEC_PATH = REPO_ROOT / "tests" / "demo_spec.json"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

STDIO_TASK_ID = "bracket_shaft_demo"
HTTP_TASK_ID = "bracket_shaft_http_demo"
STANDALONE_STEP_DIR_NAME = "standalone_step_drw"

BRACKET_SCRIPT = r"""import os

p = {k: v["value"] for k, v in spec["parameters"].items()}
part_spec = next(x for x in spec["parts"] if x["id"] == "bracket")

pb = PartBuilder(sw_app)
pb.new_part()

# 1. Base plate: X in [-50, 50], Y in [-40, 40], Z in [0, 12]
sk = pb.sketch(0)
sk.rect_center(0.0, 0.0, p["base_w"], p["base_d"])
sk.extrude(p["base_t"], dir=1, merge=True, name="BasePlate")

# 2. Vertical wall: X in [-50, 50], Y in [28, 40], Z in [12, 72]
y_max = p["base_d"] / 2.0
y_min = y_max - p["wall_t"]
sk = pb.sketch(0, offset_mm=p["base_t"])
sk.rect(-p["base_w"] / 2.0, y_min, p["base_w"] / 2.0, y_max)
sk.extrude(p["wall_h"], dir=1, merge=True, name="VerticalWall")

# 3. 4x D8 Z-axis mounting holes through base plate
sk = pb.sketch(0)
for sx in (-1.0, 1.0):
    for sy in (p["mount_hole_y_front"], p["mount_hole_y_back"]):
        sk.circle(sx * p["mount_hole_x"], sy, p["mount_hole_d"])
sk.cut_thru(dir=0, name="MountHoles")

# 4. 1x D20 Y-axis shaft bore through vertical wall at (X=0, Z=42)
sk = pb.sketch(1)
sk.circle(0.0, p["bore_z"], p["bore_d"])
sk.cut_thru(dir=0, name="ShaftBore")

out_path = os.path.join(models_dir, f"{part_spec['id']}.SLDPRT")
pb.save(out_path, expected_body_count=part_spec["expected"]["body_count"], props={"Part": part_spec["id"]})
"""

SHAFT_SCRIPT = r"""import os

p = {k: v["value"] for k, v in spec["parameters"].items()}
part_spec = next(x for x in spec["parts"] if x["id"] == "stepped_shaft")

pb = PartBuilder(sw_app)
pb.new_part()
pb.turn_steps(
    "Z",
    0.0,
    (p["shaft_l1"], p["shaft_d1"]),
    (p["shaft_l2"], p["shaft_d2"]),
    (p["shaft_l3"], p["shaft_d3"]),
    name="SteppedShaft",
)

out_path = os.path.join(models_dir, f"{part_spec['id']}.SLDPRT")
pb.save(out_path, expected_body_count=part_spec["expected"]["body_count"], props={"Part": part_spec["id"]})
"""

CUSTOM_DRAWING_SCRIPT = r"""import os

part_path = os.path.join(models_dir, "bracket.SLDPRT")
out_drw = os.path.join(drawings_dir, "bracket_custom.SLDDRW")

opts = com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT
with com_safe.borrow_doc(sw_app, part_path, options=opts, writable=True, visible=True) as model_doc:
    db = DrawingBuilder(sw_app)
    db.new_drawing(sheet_size="A3", standard="gb", scale=(1, 1), projection="first_angle")
    v_main = db.place_model_view(part_path, "front", 115.0, 205.0, slot_name="main", model_doc=model_doc)
    db.place_unfolded_view(v_main, 115.0, 95.0, slot_name="top")
    db.place_model_view(
        part_path,
        "iso",
        345.0,
        205.0,
        slot_name="iso",
        display_mode=com_safe.SW_DISPLAY_SHADED_EDGES,
        model_doc=model_doc,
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
        title_block={
            "title": "Holed L-Bracket (Section A-A)",
            "drawing_no": "BRK-CUST-01",
            "material": "6061-T6",
        },
        notes=[
            "1. 未注尺寸公差按 GB/T 1804-m 执行；",
            "2. 锐边倒钝 C0.5，去除毛刺。",
        ],
        note_xy_mm=layout.get("note_xy_mm"),
    )
    db.annotate_smart(model_doc=model_doc, geometry_class="prismatic")
    db.save(out_drw, close=True)
"""


def make_assembly_script(shaft_y: float) -> str:
    return f"""import os

asm_spec = spec["assemblies"][0]
out_path = os.path.join(models_dir, f"{{asm_spec['id']}}.SLDASM")

ab = AssemblyBuilder(sw_app)
ab.add(os.path.join(models_dir, "bracket.SLDPRT"), Xf.translate(0.0, 0.0, 0.0))
ab.add(os.path.join(models_dir, "stepped_shaft.SLDPRT"), Xf.dir("-Y", 0.0, {shaft_y:.6f}, 42.0))
ab.build_fixed(out_path, props={{"Assembly": asm_spec["id"]}})
"""


def log(msg: str) -> None:
    print(f"[e2e_sw] {msg}", flush=True)


def assert_valid_png(path: str | Path) -> None:
    p = Path(path)
    assert p.is_file(), f"PNG file does not exist: {p}"
    data = p.read_bytes()
    assert len(data) > 256, f"PNG file too small ({len(data)} bytes): {p}"
    assert data.startswith(PNG_SIGNATURE), f"Invalid PNG signature in {p}"


def assert_valid_pdf(path: str | Path) -> None:
    p = Path(path)
    assert p.is_file(), f"PDF file does not exist: {p}"
    data = p.read_bytes()
    assert len(data) > 128, f"PDF file too small ({len(data)} bytes): {p}"
    assert data.startswith(b"%PDF-"), f"Invalid PDF header in {p}"


def assert_valid_dxf(path: str | Path) -> None:
    p = Path(path)
    assert p.is_file(), f"DXF file does not exist: {p}"
    text = p.read_text(encoding="utf-8", errors="ignore")
    assert "ENTITIES" in text, f"DXF missing ENTITIES section: {p}"
    entity_tags = ("LINE", "ARC", "CIRCLE", "LWPOLYLINE", "POLYLINE", "SPLINE", "ELLIPSE", "INSERT")
    assert any(tag in text for tag in entity_tags), f"DXF ENTITIES contains no geometric primitives: {p}"


def unwrap_drawing_payload(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if isinstance(data, dict) and "drawings" in data:
        return data
    return payload


def resolve_drawing_artifact(d: dict[str, Any], base_dir: Path, stem: str, fmt: str) -> Path:
    if fmt == "slddrw":
        raw = d.get("slddrw_path")
        if isinstance(raw, str) and raw:
            return Path(raw)
        return base_dir / "drawings" / f"{stem}.SLDDRW"
    exps = d.get("exports")
    if isinstance(exps, dict) and fmt in exps:
        val = exps[fmt]
        if isinstance(val, str) and val:
            return Path(val)
        if isinstance(val, dict) and isinstance(val.get("path"), str):
            return Path(val["path"])
    elif isinstance(exps, list):
        for entry in exps:
            if (
                isinstance(entry, dict)
                and str(entry.get("format", "")).lower() == fmt
                and isinstance(entry.get("path"), str)
            ):
                return Path(entry["path"])
    if fmt == "png":
        return base_dir / "images" / f"{stem}_drw.png"
    return base_dir / "exports" / f"{stem}.{fmt}"


def parse_tool_result(rpc_resp: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    assert "result" in rpc_resp, f"Expected JSON-RPC result, got: {rpc_resp}"
    res = rpc_resp["result"]
    is_err = bool(res.get("isError", False))
    content = res.get("content", [])
    assert content and content[0].get("type") == "text", f"Unexpected content: {res}"
    payload = json.loads(content[0]["text"])
    return is_err, payload


def _drain_stream(stream: Any, sink: list[str]) -> None:
    try:
        for line in stream:
            sink.append(line)
    except Exception:
        pass


class StdioMcpClient:
    def __init__(self, exe: Path, cwd: Path) -> None:
        self.proc = subprocess.Popen(
            [str(exe), "serve", "--stdio"],
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._next_id = 1
        self.stderr_lines: list[str] = []
        self._drain = threading.Thread(
            target=_drain_stream, args=(self.proc.stderr, self.stderr_lines), daemon=True
        )
        self._drain.start()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            stderr_tail = "".join(self.stderr_lines[-20:])
            raise RuntimeError(f"Stdio MCP EOF on {method}; stderr:\n{stderr_tail}")
        resp = json.loads(line)
        assert resp.get("id") == req_id, f"ID mismatch: sent {req_id}, got {resp}"
        return resp

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        return parse_tool_result(resp)

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


class HttpMcpClient:
    def __init__(self, exe: Path, cwd: Path) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.addr = f"127.0.0.1:{self.port}"
        self.base_url = f"http://{self.addr}"
        self.proc = subprocess.Popen(
            [str(exe), "--http", self.addr],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._next_id = 1
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        threading.Thread(
            target=_drain_stream, args=(self.proc.stdout, self.stdout_lines), daemon=True
        ).start()
        threading.Thread(
            target=_drain_stream, args=(self.proc.stderr, self.stderr_lines), daemon=True
        ).start()
        self._wait_ready()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"HTTP MCP exited early ({self.proc.returncode}):\n{''.join(self.stderr_lines)}"
                )
            try:
                with urllib.request.urlopen(f"{self.base_url}/health", timeout=2) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        assert data["status"] == "ok"
                        assert data["service"] == "sworks-mcp"
                        return
            except Exception:
                time.sleep(0.15)
        raise TimeoutError(f"HTTP MCP server did not become ready on {self.base_url}")

    def check_get_mcp_405(self) -> None:
        req = urllib.request.Request(f"{self.base_url}/mcp", method="GET")
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("Expected HTTP 405 for GET /mcp")
        except urllib.error.HTTPError as exc:
            assert exc.code == 405, f"Expected 405 for GET /mcp, got {exc.code}"

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        data = json.dumps(msg).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/mcp",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 202, f"Expected 202 for notification, got {resp.status}"
            body = resp.read()
            assert body == b"", f"Expected empty body for 202 notification, got {body!r}"

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        data = json.dumps(msg).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/mcp",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=360) as resp:
            assert resp.status == 200, f"Expected 200 for POST /mcp, got {resp.status}"
            body = json.loads(resp.read().decode("utf-8"))
            assert body.get("id") == req_id, f"ID mismatch: {body}"
            return body

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        return parse_tool_result(resp)

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


def cleanup_stale_state() -> None:
    log("Cleaning stale run directories and active task state...")
    for tid in (STDIO_TASK_ID, HTTP_TASK_ID, STANDALONE_STEP_DIR_NAME):
        tdir = REPO_ROOT / "runs" / tid
        if tdir.exists():
            shutil.rmtree(tdir)
    active_file = REPO_ROOT / ".cad" / "active_task.txt"
    if active_file.is_file():
        active_file.unlink()


def assert_scratch_empty(task_dir: Path) -> None:
    scratch = task_dir / ".scratch"
    if scratch.exists():
        leftover = list(scratch.iterdir())
        assert not leftover, f"Expected empty .scratch/, found: {leftover}"


def assert_session_cleanly_shut_down(prev_pid: int | None, prev_ct: int | None) -> None:
    cad_dir = REPO_ROOT / ".cad"
    assert not (cad_dir / "sw_pid.txt").exists(), ".cad/sw_pid.txt still exists after shutdown"
    for pref_name in (
        "sw_pref_orig.txt",
        "sw_export_prefs_orig.json",
        "sw_anim_prefs_orig.json",
        "sw_dxf_prefs_orig.json",
        "sw_img_prefs_orig.json",
    ):
        assert not (cad_dir / pref_name).exists(), f".cad/{pref_name} still exists after shutdown"
    leftover_orig = [p.name for p in cad_dir.glob("*orig*")] if cad_dir.is_dir() else []
    assert not leftover_orig, f"Expected 0 *orig* backup files in .cad/, found: {leftover_orig}"
    if prev_pid is not None and prev_ct is not None:
        cfg = sw_session.load_config(REPO_ROOT / "sworks.json")
        assert not sw_session.is_owned_process(prev_pid, prev_ct, cfg["_sw_exe"]), (
            f"Dedicated SolidWorks PID {prev_pid} is still alive after shutdown"
        )


def check_repo_invariants() -> None:
    log("Checking core project files (sworks.json, spec.schema.json, tests/demo_spec.json)...")
    for rel in ("sworks.json", "spec.schema.json", "tests/demo_spec.json"):
        assert (REPO_ROOT / rel).is_file(), f"Missing required project file: {rel}"


def run_stdio_acceptance() -> None:
    log("=== PHASE 1: Stdio MCP Full E2E Acceptance ===")
    task_dir = REPO_ROOT / "runs" / STDIO_TASK_ID
    client = StdioMcpClient(EXE_PATH, REPO_ROOT)
    owned_pid: int | None = None
    owned_ct: int | None = None
    try:
        # Handshake + notification + tools/list
        init = client.request("initialize", {"protocolVersion": "2024-11-05"})
        assert init["result"]["serverInfo"]["name"] == "sworks-mcp"
        client.notify("notifications/initialized")
        tools_resp = client.request("tools/list")
        assert len(tools_resp["result"]["tools"]) == 10
        assert "cad_drawing" in {t["name"] for t in tools_resp["result"]["tools"]}

        # 1. Pre-spec_init: cad_doctor & cad_session(status) succeed; cad_run_script blocked
        is_err, doc = client.call_tool("cad_doctor")
        assert not is_err and doc["ok"] is True, f"cad_doctor failed: {doc}"

        is_err, sess = client.call_tool("cad_session", {"action": "status"})
        assert not is_err and sess["ok"] is True, f"cad_session(status) failed: {sess}"
        if sess["data"]["running"]:
            # Start clean by shutting down any leftover owned instance
            is_err, sd = client.call_tool("cad_session", {"action": "shutdown"})
            assert not is_err and sd["ok"] is True

        is_err, blocked = client.call_tool(
            "cad_run_script", {"kind": "part", "script": "print('blocked')"}
        )
        assert is_err and blocked["error_code"] == "SPEC_GATE_BLOCKED", f"Expected gate block: {blocked}"

        # 2. cad_spec_init with tests/demo_spec.json
        is_err, spec_init = client.call_tool(
            "cad_spec_init", {"spec": "tests/demo_spec.json"}
        )
        assert not is_err and spec_init["ok"] is True, f"cad_spec_init failed: {spec_init}"
        assert spec_init["task_id"] == STDIO_TASK_ID

        # 3. Intentional script failure -> diagnostics + .scratch/last_failed.py, no run_*.py
        log("Testing intentional script failure and .scratch/last_failed.py...")
        is_err, fail_res = client.call_tool(
            "cad_run_script",
            {"kind": "part", "script": "def broken_syntax(:\n    pass\n", "task_id": STDIO_TASK_ID},
        )
        assert is_err and fail_res["ok"] is False, f"Expected syntax error failure: {fail_res}"
        assert fail_res.get("error"), f"Expected error diagnostics: {fail_res}"
        scratch_dir = task_dir / ".scratch"
        scratch_files = [p.name for p in scratch_dir.iterdir()]
        assert scratch_files == ["last_failed.py"], (
            f"Expected only last_failed.py in .scratch/, got: {scratch_files}"
        )

        # 4. Valid bracket part + cad_inspect + empty .scratch/
        log("Building bracket.SLDPRT via Stdio MCP...")
        is_err, brk_res = client.call_tool(
            "cad_run_script", {"kind": "part", "script": BRACKET_SCRIPT, "task_id": STDIO_TASK_ID}
        )
        assert not is_err and brk_res["ok"] is True, f"bracket modeling failed: {brk_res}"
        assert_scratch_empty(task_dir)

        is_err, brk_insp = client.call_tool(
            "cad_inspect", {"file": "bracket.SLDPRT", "task_id": STDIO_TASK_ID}
        )
        assert not is_err and brk_insp["ok"] is True, f"bracket inspect failed: {brk_insp}"
        bdata = brk_insp["data"]
        assert bdata["body_count"] == 1
        assert abs(bdata["volume_mm3"] - 161817.345658) < 161.8
        assert len(bdata["holes"]) == 5, f"Expected 5 holes on bracket, got {bdata['holes']}"

        # 5. Valid stepped_shaft part + cad_inspect + empty .scratch/
        log("Building stepped_shaft.SLDPRT via Stdio MCP...")
        is_err, sh_res = client.call_tool(
            "cad_run_script", {"kind": "part", "script": SHAFT_SCRIPT, "task_id": STDIO_TASK_ID}
        )
        assert not is_err and sh_res["ok"] is True, f"stepped_shaft modeling failed: {sh_res}"
        assert_scratch_empty(task_dir)

        is_err, sh_insp = client.call_tool(
            "cad_inspect", {"file": "stepped_shaft.SLDPRT", "task_id": STDIO_TASK_ID}
        )
        assert not is_err and sh_insp["ok"] is True, f"stepped_shaft inspect failed: {sh_insp}"
        sdata = sh_insp["data"]
        assert sdata["body_count"] == 1
        assert abs(sdata["volume_mm3"] - 24881.413816) < 24.9
        assert len(sdata["holes"]) == 0

        # 6. Intentional colliding assembly (Y=57) -> cad_verify FAILS + interference-highlight PNG
        log("Building colliding assembly (Y=57) and verifying interference detection...")
        is_err, bad_asm = client.call_tool(
            "cad_run_script",
            {"kind": "assembly", "script": make_assembly_script(57.0), "task_id": STDIO_TASK_ID},
        )
        assert not is_err and bad_asm["ok"] is True, f"colliding assembly script failed: {bad_asm}"
        assert_scratch_empty(task_dir)

        is_err, ver_fail = client.call_tool("cad_verify", {"task_id": STDIO_TASK_ID})
        assert not is_err, f"cad_verify tool invocation errored: {ver_fail}"
        assert ver_fail["passed"] is False, f"Expected cad_verify failure on collision: {ver_fail}"
        interf_imgs = ver_fail.get("interference_images", [])
        assert len(interf_imgs) >= 1, f"Expected interference highlight PNG(s), got: {ver_fail}"
        for img_path in interf_imgs:
            assert_valid_png(img_path)

        # 7. Corrected flush assembly (Y=52) -> cad_verify PASSES
        log("Building flush assembly (Y=52) and verifying pass...")
        is_err, ok_asm = client.call_tool(
            "cad_run_script",
            {"kind": "assembly", "script": make_assembly_script(52.0), "task_id": STDIO_TASK_ID},
        )
        assert not is_err and ok_asm["ok"] is True, f"flush assembly script failed: {ok_asm}"
        assert_scratch_empty(task_dir)

        is_err, ver_ok = client.call_tool("cad_verify", {"task_id": STDIO_TASK_ID})
        assert not is_err and ver_ok["passed"] is True, f"Expected cad_verify PASS: {ver_ok}"
        assert (task_dir / "checks" / "report.json").is_file()
        assert (task_dir / "checks" / "report.md").is_file()

        # 8. cad_render multi-view PNGs
        log("Rendering multi-view PNGs for bracket_shaft_asm.SLDASM...")
        is_err, ren_res = client.call_tool(
            "cad_render",
            {
                "file": "bracket_shaft_asm.SLDASM",
                "views": ["iso", "front", "top", "right"],
                "task_id": STDIO_TASK_ID,
            },
        )
        assert not is_err and ren_res["ok"] is True, f"cad_render failed: {ren_res}"
        rendered = ren_res["data"]["images"]
        assert len(rendered) == 4
        for item in rendered:
            assert_valid_png(item["path"])

        # 9. cad_export AP214 STEP + StepCheck (assembly + bracket part for standalone STEP-to-2D test)
        log("Exporting AP214 STEP and verifying StepCheck...")
        is_err, exp_res = client.call_tool(
            "cad_export",
            {
                "file": "bracket_shaft_asm.SLDASM",
                "formats": ["step"],
                "verify_step": True,
                "task_id": STDIO_TASK_ID,
            },
        )
        assert not is_err and exp_res["ok"] is True, f"cad_export failed: {exp_res}"
        exports = exp_res["data"]["exports"]
        assert len(exports) == 1
        assert exports[0]["step_check"]["passed"] is True
        assert Path(exports[0]["path"]).is_file()

        is_err, brk_exp = client.call_tool(
            "cad_export",
            {
                "file": "bracket.SLDPRT",
                "formats": ["step"],
                "verify_step": True,
                "task_id": STDIO_TASK_ID,
            },
        )
        assert not is_err and brk_exp["ok"] is True, f"bracket STEP export failed: {brk_exp}"
        assert brk_exp["data"]["exports"][0]["step_check"]["passed"] is True

        # 9a. cad_drawing on stepped_shaft.SLDPRT (axisymmetric 2D drawing)
        log("Generating GB 2D engineering drawing for stepped_shaft.SLDPRT...")
        is_err, sh_drw_res = client.call_tool(
            "cad_drawing",
            {"file": "stepped_shaft.SLDPRT", "task_id": STDIO_TASK_ID},
        )
        assert not is_err and sh_drw_res["ok"] is True, f"stepped_shaft cad_drawing failed: {sh_drw_res}"
        sh_drw_data = unwrap_drawing_payload(sh_drw_res)
        assert len(sh_drw_data["drawings"]) == 1, f"Expected 1 drawing entry: {sh_drw_data}"
        sh_d0 = sh_drw_data["drawings"][0]
        assert sh_d0["geometry_class"] == "axisymmetric", f"Expected axisymmetric class: {sh_d0}"
        assert sh_d0["drawing_check"]["passed"] is True, f"DrawingCheck failed on shaft: {sh_d0}"
        assert resolve_drawing_artifact(sh_d0, task_dir, "stepped_shaft", "slddrw").is_file()
        assert_valid_pdf(resolve_drawing_artifact(sh_d0, task_dir, "stepped_shaft", "pdf"))
        assert_valid_dxf(resolve_drawing_artifact(sh_d0, task_dir, "stepped_shaft", "dxf"))
        assert_valid_png(resolve_drawing_artifact(sh_d0, task_dir, "stepped_shaft", "png"))

        # 9b. cad_drawing on bracket_shaft_asm.SLDASM with pack=True + cad_inspect(.SLDDRW)
        log("Generating full GB 2D drawing pack (pack=True) for bracket_shaft_asm.SLDASM...")
        is_err, asm_drw_res = client.call_tool(
            "cad_drawing",
            {"file": "bracket_shaft_asm.SLDASM", "pack": True, "task_id": STDIO_TASK_ID},
        )
        assert not is_err and asm_drw_res["ok"] is True, f"assembly pack cad_drawing failed: {asm_drw_res}"
        asm_drw_data = unwrap_drawing_payload(asm_drw_res)
        pack_drawings = asm_drw_data["drawings"]
        assert len(pack_drawings) >= 3, f"Expected >= 3 drawings in pack, got: {pack_drawings}"
        for d_item in pack_drawings:
            assert d_item["drawing_check"]["passed"] is True, f"Pack item failed DrawingCheck: {d_item}"
        asm_drw_item = next(
            (
                d
                for d in pack_drawings
                if d.get("kind") == "assembly"
                or d.get("geometry_class") == "assembly"
                or d.get("id") == "bracket_shaft_asm"
            ),
            pack_drawings[0],
        )
        assert asm_drw_item["bom_row_count"] >= 2, f"Expected bom_row_count >= 2: {asm_drw_item}"
        assert resolve_drawing_artifact(asm_drw_item, task_dir, "bracket_shaft_asm", "slddrw").is_file()
        assert_valid_pdf(resolve_drawing_artifact(asm_drw_item, task_dir, "bracket_shaft_asm", "pdf"))
        assert_valid_dxf(resolve_drawing_artifact(asm_drw_item, task_dir, "bracket_shaft_asm", "dxf"))
        assert_valid_png(resolve_drawing_artifact(asm_drw_item, task_dir, "bracket_shaft_asm", "png"))
        pack_pdf_path = asm_drw_data.get("pack_pdf")
        assert pack_pdf_path, f"Expected non-empty pack_pdf path in pack=True result: {asm_drw_data}"
        assert_valid_pdf(pack_pdf_path)
        pack_pdf_chk = sw_export.verify_pdf_file(pack_pdf_path)
        assert pack_pdf_chk["passed"] is True and pack_pdf_chk["page_count"] >= 3, (
            f"Expected >= 3 merged pages in pack PDF, got: {pack_pdf_chk}"
        )

        log("Inspecting bracket_shaft_asm.SLDDRW via cad_inspect...")
        is_err, drw_insp = client.call_tool(
            "cad_inspect",
            {"file": "bracket_shaft_asm.SLDDRW", "task_id": STDIO_TASK_ID},
        )
        assert not is_err and drw_insp["ok"] is True, f"cad_inspect(.SLDDRW) failed: {drw_insp}"
        assert drw_insp["data"]["kind"] == "drawing", f"Expected kind=='drawing': {drw_insp}"
        assert drw_insp["data"]["view_count"] >= 3, f"Expected view_count >= 3: {drw_insp}"
        assert drw_insp["data"]["bom_part_row_count"] >= 2, f"Expected bom_part_row_count >= 2: {drw_insp}"
        assert drw_insp["data"]["balloon_count"] >= 1, f"Expected balloon_count >= 1: {drw_insp}"

        # 9c. Custom DrawingBuilder script via cad_run_script(kind="drawing") + cad_inspect + cad_export(.SLDDRW)
        log("Running custom DrawingBuilder script via cad_run_script(kind='drawing')...")
        is_err, cust_drw_res = client.call_tool(
            "cad_run_script",
            {"kind": "drawing", "script": CUSTOM_DRAWING_SCRIPT, "task_id": STDIO_TASK_ID},
        )
        assert not is_err and cust_drw_res["ok"] is True, (
            f"cad_run_script(kind='drawing') failed: {cust_drw_res}"
        )
        assert_scratch_empty(task_dir)
        cust_slddrw = task_dir / "drawings" / "bracket_custom.SLDDRW"
        assert cust_slddrw.is_file() and cust_slddrw.stat().st_size > 0, (
            f"Expected custom .SLDDRW output at {cust_slddrw}"
        )

        is_err, cust_insp = client.call_tool(
            "cad_inspect",
            {"file": "bracket_custom.SLDDRW", "task_id": STDIO_TASK_ID},
        )
        assert not is_err and cust_insp["ok"] is True, f"cad_inspect(bracket_custom.SLDDRW) failed: {cust_insp}"
        assert cust_insp["data"]["kind"] == "drawing"
        assert cust_insp["data"]["view_count"] >= 4, f"Expected >= 4 views (incl. Section A-A): {cust_insp}"
        assert cust_insp["data"]["dimension_count"] >= 1, f"Expected >= 1 dimension on custom drawing: {cust_insp}"

        log("Re-exporting bracket_custom.SLDDRW to PDF/1:1 DXF/PNG via cad_export + DrawingCheck...")
        is_err, cust_exp = client.call_tool(
            "cad_export",
            {
                "file": "bracket_custom.SLDDRW",
                "formats": ["pdf", "dxf", "png"],
                "task_id": STDIO_TASK_ID,
            },
        )
        assert not is_err and cust_exp["ok"] is True, f"cad_export(bracket_custom.SLDDRW) failed: {cust_exp}"
        cust_exports = cust_exp["data"]["exports"]
        assert len(cust_exports) == 3, f"Expected 3 drawing exports (pdf, dxf, png), got: {cust_exports}"
        by_fmt = {e["format"]: e for e in cust_exports}
        for req_fmt in ("pdf", "dxf", "png"):
            assert req_fmt in by_fmt, f"Missing {req_fmt} export in {cust_exports}"
            assert by_fmt[req_fmt]["drawing_check"]["passed"] is True, (
                f"DrawingCheck failed for {req_fmt}: {by_fmt[req_fmt]}"
            )
        assert_valid_pdf(by_fmt["pdf"]["path"])
        assert_valid_dxf(by_fmt["dxf"]["path"])
        assert_valid_png(by_fmt["png"]["path"])

        # Record owned PID before finalize/shutdown
        is_err, sess_before = client.call_tool("cad_session", {"action": "status"})
        assert not is_err and sess_before["data"]["running"] is True
        owned_pid = int(sess_before["data"]["pid"])
        owned_ct = int(sess_before["data"]["creation_filetime"])

        # 10. cad_finalize + cad_session(shutdown)
        log("Finalizing Stdio task and shutting down dedicated SolidWorks...")
        is_err, fin_res = client.call_tool(
            "cad_finalize", {"task_id": STDIO_TASK_ID, "shutdown": False}
        )
        assert not is_err and fin_res["ok"] is True, f"cad_finalize failed: {fin_res}"
        assert fin_res["scratch_removed"] is True
        assert not (task_dir / ".scratch").exists()
        assert not (REPO_ROOT / ".cad" / "active_task.txt").exists()
        manifest_file = Path(fin_res["manifest_path"])
        assert manifest_file.is_file()
        manifest_json = json.loads(manifest_file.read_text(encoding="utf-8"))
        arts = manifest_json["artifacts"]
        for req_key in ("models", "drawings", "exports", "checks", "images"):
            assert req_key in arts and len(arts[req_key]) >= 1, (
                f"Expected non-empty '{req_key}' in manifest artifacts: {arts}"
            )
        assert len(arts["models"]) >= 3, f"Expected >= 3 models in manifest: {arts['models']}"
        assert len(arts["drawings"]) >= 4, (
            f"Expected >= 4 drawings (pack + custom) in manifest: {arts['drawings']}"
        )

        is_err, sd_res = client.call_tool("cad_session", {"action": "shutdown"})
        assert not is_err and sd_res["ok"] is True, f"cad_session(shutdown) failed: {sd_res}"
        assert_session_cleanly_shut_down(owned_pid, owned_ct)
    finally:
        client.close()


def run_http_acceptance() -> None:
    log("=== PHASE 2: HTTP /mcp Full E2E Acceptance (All 10 Tools) ===")
    task_dir = REPO_ROOT / "runs" / HTTP_TASK_ID
    standalone_dir = REPO_ROOT / "runs" / STANDALONE_STEP_DIR_NAME
    client = HttpMcpClient(EXE_PATH, REPO_ROOT)
    owned_pid: int | None = None
    owned_ct: int | None = None
    try:
        client.check_get_mcp_405()
        init = client.request("initialize", {"protocolVersion": "2025-03-26"})
        assert init["result"]["serverInfo"]["name"] == "sworks-mcp"
        client.notify("notifications/initialized")
        tools_resp = client.request("tools/list")
        assert len(tools_resp["result"]["tools"]) == 10
        assert "cad_drawing" in {t["name"] for t in tools_resp["result"]["tools"]}

        # 1. Pre-spec_init: doctor, session(start/status), gate block, AND standalone Spec-free STEP-to-2D!
        is_err, doc = client.call_tool("cad_doctor")
        assert not is_err and doc["ok"] is True, f"HTTP cad_doctor failed: {doc}"

        is_err, sess_start = client.call_tool("cad_session", {"action": "start"})
        assert not is_err and sess_start["ok"] is True, f"HTTP cad_session(start) failed: {sess_start}"
        owned_pid = int(sess_start["data"]["pid"])
        owned_ct = int(sess_start["data"]["creation_filetime"])

        is_err, sess_st = client.call_tool("cad_session", {"action": "status"})
        assert not is_err and sess_st["data"]["running"] is True

        is_err, blocked = client.call_tool(
            "cad_run_script", {"kind": "part", "script": "print('blocked')"}
        )
        assert is_err and blocked["error_code"] == "SPEC_GATE_BLOCKED"

        # 1b. Standalone Spec-Free STEP-to-2D One-Click Drawing (NO active task initialized!)
        log("Testing standalone Spec-free STEP-to-2D cad_drawing via HTTP before cad_spec_init...")
        step_src_rel = f"runs/{STDIO_TASK_ID}/exports/bracket.step"
        assert (REPO_ROOT / step_src_rel).is_file(), f"Missing exported STEP file: {step_src_rel}"
        is_err, step_drw_res = client.call_tool(
            "cad_drawing",
            {
                "file": step_src_rel,
                "out_dir": f"runs/{STANDALONE_STEP_DIR_NAME}",
            },
        )
        assert not is_err and step_drw_res["ok"] is True, (
            f"Standalone Spec-free STEP cad_drawing failed: {step_drw_res}"
        )
        step_drw_data = unwrap_drawing_payload(step_drw_res)
        assert len(step_drw_data["drawings"]) == 1, f"Expected 1 standalone drawing: {step_drw_data}"
        sd0 = step_drw_data["drawings"][0]
        assert sd0["drawing_check"]["passed"] is True, f"Standalone STEP DrawingCheck failed: {sd0}"
        assert resolve_drawing_artifact(sd0, standalone_dir, "bracket", "slddrw").is_file()
        assert_valid_pdf(resolve_drawing_artifact(sd0, standalone_dir, "bracket", "pdf"))
        assert_valid_dxf(resolve_drawing_artifact(sd0, standalone_dir, "bracket", "dxf"))
        assert_valid_png(resolve_drawing_artifact(sd0, standalone_dir, "bracket", "png"))

        # 1c. Standalone Spec-Free cad_export on .SLDDRW (NO active task initialized!)
        log("Testing standalone Spec-free cad_export on .SLDDRW via HTTP before cad_spec_init...")
        is_err, st_drw_exp = client.call_tool(
            "cad_export",
            {
                "file": f"runs/{STANDALONE_STEP_DIR_NAME}/drawings/bracket.SLDDRW",
                "formats": ["pdf", "dxf"],
            },
        )
        assert not is_err and st_drw_exp["ok"] is True, (
            f"Standalone Spec-free cad_export(.SLDDRW) failed: {st_drw_exp}"
        )
        for exp_entry in st_drw_exp["data"]["exports"]:
            assert exp_entry["drawing_check"]["passed"] is True, (
                f"Standalone cad_export DrawingCheck failed: {exp_entry}"
            )

        # 2. cad_spec_init with HTTP task_id AND drawings[] contract (part + BOM assembly)
        http_spec = copy.deepcopy(json.loads(DEMO_SPEC_PATH.read_text(encoding="utf-8")))
        http_spec["meta"]["task_id"] = HTTP_TASK_ID
        http_spec["drawings"] = [
            {
                "id": "bracket",
                "target_id": "bracket",
                "target_kind": "part",
                "formats": ["slddrw", "pdf", "dxf", "png"],
                "expected": {
                    "min_views": 3,
                    "min_dimensions": 1,
                },
            },
            {
                "id": "bracket_shaft_asm",
                "target_id": "bracket_shaft_asm",
                "target_kind": "assembly",
                "formats": ["slddrw", "pdf", "dxf", "png"],
                "expected": {
                    "min_views": 3,
                    "min_dimensions": 1,
                    "require_bom": True,
                    "min_balloons": 1,
                },
            },
        ]
        is_err, spec_init = client.call_tool("cad_spec_init", {"spec": http_spec})
        assert not is_err and spec_init["ok"] is True, f"HTTP cad_spec_init failed: {spec_init}"

        # 3. Build bracket, stepped_shaft, and flush assembly
        for kind, script in (
            ("part", BRACKET_SCRIPT),
            ("part", SHAFT_SCRIPT),
            ("assembly", make_assembly_script(52.0)),
        ):
            is_err, res = client.call_tool(
                "cad_run_script", {"kind": kind, "script": script, "task_id": HTTP_TASK_ID}
            )
            assert not is_err and res["ok"] is True, f"HTTP cad_run_script({kind}) failed: {res}"
            assert_scratch_empty(task_dir)

        # 3b. Batch-generate Spec-linked 2D drawings (file='all') to satisfy spec.drawings[]
        log("Generating Spec-linked 2D drawings (file='all') via HTTP...")
        is_err, http_drw = client.call_tool(
            "cad_drawing",
            {"file": "all", "task_id": HTTP_TASK_ID},
        )
        assert not is_err and http_drw["ok"] is True, f"HTTP cad_drawing(all) failed: {http_drw}"
        http_drw_data = unwrap_drawing_payload(http_drw)
        assert len(http_drw_data["drawings"]) == 2, f"Expected 2 drawings for file='all': {http_drw_data}"
        for d_entry in http_drw_data["drawings"]:
            assert d_entry["drawing_check"]["passed"] is True, f"HTTP DrawingCheck failed: {d_entry}"

        # 4. cad_inspect
        is_err, insp = client.call_tool(
            "cad_inspect",
            {"file": "bracket_shaft_asm.SLDASM", "include_interferences": True, "task_id": HTTP_TASK_ID},
        )
        assert not is_err and insp["ok"] is True, f"HTTP cad_inspect failed: {insp}"
        assert insp["data"]["component_count"] == 2
        assert insp["data"]["interferences"] == []

        # 5. cad_verify (verifies parts, assemblies, AND spec.drawings[] -> report.drawing_results)
        is_err, ver = client.call_tool("cad_verify", {"task_id": HTTP_TASK_ID})
        assert not is_err and ver["passed"] is True, f"HTTP cad_verify failed: {ver}"
        drw_results = ver["report"].get("drawing_results", [])
        assert len(drw_results) == 2, f"Expected 2 drawing_results entries in verify report: {ver['report']}"
        assert {d["id"] for d in drw_results} == {"bracket", "bracket_shaft_asm"}
        assert all(d["passed"] is True for d in drw_results), (
            f"Expected all spec.drawings[] verifications to pass: {drw_results}"
        )

        # 6. cad_render
        is_err, ren = client.call_tool(
            "cad_render",
            {"file": "bracket_shaft_asm.SLDASM", "views": ["iso", "front"], "task_id": HTTP_TASK_ID},
        )
        assert not is_err and ren["ok"] is True, f"HTTP cad_render failed: {ren}"
        for item in ren["data"]["images"]:
            assert_valid_png(item["path"])

        # 7. cad_export
        is_err, exp = client.call_tool(
            "cad_export",
            {
                "file": "bracket_shaft_asm.SLDASM",
                "formats": ["step"],
                "verify_step": True,
                "task_id": HTTP_TASK_ID,
            },
        )
        assert not is_err and exp["ok"] is True, f"HTTP cad_export failed: {exp}"
        assert exp["data"]["exports"][0]["step_check"]["passed"] is True

        # 8. cad_finalize(shutdown=True)
        log("Finalizing HTTP task with shutdown=True...")
        is_err, fin = client.call_tool(
            "cad_finalize", {"task_id": HTTP_TASK_ID, "shutdown": True}
        )
        assert not is_err and fin["ok"] is True, f"HTTP cad_finalize failed: {fin}"
        assert fin["scratch_removed"] is True
        assert not (task_dir / ".scratch").exists()
        assert not (REPO_ROOT / ".cad" / "active_task.txt").exists()
        http_manifest_path = Path(fin["manifest_path"])
        assert http_manifest_path.is_file()
        http_manifest = json.loads(http_manifest_path.read_text(encoding="utf-8"))
        for req_key in ("models", "drawings", "exports", "checks", "images"):
            assert req_key in http_manifest["artifacts"] and len(http_manifest["artifacts"][req_key]) >= 1, (
                f"Expected non-empty '{req_key}' in HTTP manifest: {http_manifest['artifacts']}"
            )
        assert_session_cleanly_shut_down(owned_pid, owned_ct)
    finally:
        client.close()


def main() -> int:
    assert EXE_PATH.is_file(), f"Release binary missing: {EXE_PATH}"
    check_repo_invariants()
    cleanup_stale_state()
    run_stdio_acceptance()
    run_http_acceptance()
    log("ALL E2E ACCEPTANCE CHECKS PASSED (Stdio MCP + HTTP /mcp + SolidWorks 2021-2026)!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
