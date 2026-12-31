"""CLI & persistent warm JSON-lines worker invoked by Rust sworks-mcp (SolidWorks 2021-2026)."""
from __future__ import annotations

import argparse, contextlib, gc, io, json, os, runpy, sys, traceback
from contextlib import suppress
from pathlib import Path
from typing import Any, Sequence

from . import com_safe, compat, drawing, export, inspect, render, session
from .assembly import AssemblyBuilder, MateAssemblyBuilder, Xf
from .drawing import DrawingBuilder
from .part import PartBuilder, SketchContext

_ACTIVE_CONTEXT: dict[str, Any] | None = None
_RPC_DISCONNECT = ("-2147023174", "-2147023170", "-2147417848", "0x800706ba", "0x800706be", "0x80010108", "rpc server is unavailable")

class _WorkerState:
    """Persistent COM/SolidWorks handle & warm DocPool cache for `--worker` mode."""
    def __init__(self) -> None:
        self.sw_app, self.pid, self.ct, self.cad_dir, self.prefs_disabled = None, 0, 0, "", False
        self.pool, self._cfg_cache = com_safe.DocPool(max_docs=8), {}

    def get_config(self, config_path: str) -> dict[str, Any]:
        key = os.path.abspath(config_path)
        try: mtime = os.stat(key).st_mtime_ns
        except OSError: return session.load_config(config_path)
        if (hit := self._cfg_cache.get(key)) is not None and hit[0] == mtime: return hit[1]
        cfg = session.load_config(config_path); self._cfg_cache[key] = (mtime, cfg); return cfg

    def clear_sw(self) -> None:
        self.pool.clear_refs(); self.sw_app, self.pid, self.ct, self.cad_dir, self.prefs_disabled = None, 0, 0, "", False; gc.collect()

    def connect(self, cfg: dict[str, Any], warnings: list[str]) -> tuple[Any, dict[str, Any]]:
        cdir, sw_exe = Path(cfg["_cad_dir"]).resolve(), cfg.get("_sw_exe") or str(Path(cfg["solidworks_dir"]) / "SLDWORKS.exe")
        recycle_gb = float(cfg.get("sw_memory_recycle_gb", 3.5))
        if self.sw_app is not None and session.read_pid_record(cdir) == (self.pid, self.ct) and str(cdir) == self.cad_dir:
            if session.is_owned_process(self.pid, self.ct, sw_exe) and ((mem := session.get_process_memory_gb(self.pid)) is None or mem <= recycle_gb):
                with suppress(Exception):
                    if (cdir / "sw_export_prefs_orig.json").is_file(): session.restore_export_prefs(self.sw_app, cdir)
                    if (cdir / "sw_dxf_prefs_orig.json").is_file(): session.restore_dxf_prefs(self.sw_app, cdir)
                    if (cdir / "sw_img_prefs_orig.json").is_file(): session.restore_img_prefs(self.sw_app, cdir)
                    if not self.prefs_disabled or not (cdir / "sw_pref_orig.txt").is_file():
                        session.backup_and_disable_dim_pref(self.sw_app, cdir); session.backup_and_disable_anim_prefs(self.sw_app, cdir); self.prefs_disabled = True
                    return self.sw_app, {"action": "start", "running": True, "owned": True, "pid": self.pid, "creation_filetime": str(self.ct), "memory_gb": mem, "rot_connected": True, "prefs_restored": False, "started_new": False, "message": f"Connected to dedicated SolidWorks PID {self.pid}"}
            self.clear_sw()
        sw_app, info = session.connect(cfg, warnings=warnings, on_before_wait=self.clear_sw)
        self.sw_app, self.pid, self.ct, self.cad_dir, self.prefs_disabled = sw_app, int(info["pid"]), int(info["creation_filetime"]), str(cdir), True
        return sw_app, info

def load_context() -> dict[str, Any]:
    if _ACTIVE_CONTEXT is not None: return dict(_ACTIVE_CONTEXT)
    spec_path = os.environ.get("SWORKS_SPEC_PATH") or os.environ.get("SW_CAD_SPEC_PATH")
    run_dir = os.environ.get("SWORKS_RUN_DIR") or os.environ.get("SW_CAD_RUN_DIR")
    if not spec_path or not run_dir: raise RuntimeError("No active sw_kit.runner context (must run via sw_kit.runner run-script)")
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    tid = os.environ.get("SWORKS_TASK_ID") or os.environ.get("SW_CAD_TASK_ID") or spec.get("meta", {}).get("task_id", "")
    kind = os.environ.get("SWORKS_KIND") or os.environ.get("SW_CAD_KIND", "part")
    mdir = os.environ.get("SWORKS_MODELS_DIR") or os.environ.get("SW_CAD_MODELS_DIR") or str(Path(run_dir) / "models")
    ddir = os.environ.get("SWORKS_DRAWINGS_DIR") or os.environ.get("SW_CAD_DRAWINGS_DIR") or str(Path(run_dir) / "drawings")
    return {"spec": spec, "task_id": tid, "kind": kind, "run_dir": run_dir, "task_dir": run_dir, "models_dir": mdir, "drawings_dir": ddir, "sw_app": None}

def _parse_bool(val: str) -> bool:
    if (low := str(val).strip().lower()) in ("true", "1", "yes", "y"): return True
    if low in ("false", "0", "no", "n"): return False
    raise argparse.ArgumentTypeError(f"Expected true/false boolean, got {val!r}")
def _split_multi_tokens(values: Sequence[str] | None, default: list[str]) -> list[str]: return [s for item in (values or ()) for part in str(item).split(",") if (s := part.strip())] or list(default)
def _com_ctx(worker: _WorkerState | None): return contextlib.nullcontext() if worker is not None else com_safe.com_session()
def _req_file(path: str, label: str = "Model file") -> Path:
    if not (p := Path(path).resolve()).is_file(): raise FileNotFoundError(f"{label} not found: {p}")
    return p
@contextlib.contextmanager
def _sw_call(cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None):
    with _com_ctx(worker):
        sw_app, _ = worker.connect(cfg, warnings) if worker is not None else session.connect(cfg, warnings=warnings)
        try: yield sw_app
        finally:
            with suppress(Exception): session.release_dir(sw_app)

def _cmd_doctor(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    del args
    sw_exe = cfg.get("_sw_exe") or str(Path(cfg["solidworks_dir"]) / "SLDWORKS.exe")
    sw_exists = Path(sw_exe).is_file()
    sw_year, pe_ver = compat.read_exe_sw_version(sw_exe) if sw_exists else (cfg.get("_sw_year"), None)
    if not sw_exists: warnings.append(f"SolidWorks executable not found: {sw_exe}")
    elif sw_year is not None and not compat.is_supported_year(sw_year):
        warnings.append(f"Detected SolidWorks {sw_year} ({pe_ver}) outside supported range {compat.MIN_SUPPORTED_YEAR}-{compat.MAX_SUPPORTED_YEAR}")
    if (adapters := session.active_macless_ip_adapters()): warnings.append(f"Active macless TUN adapters detected ({', '.join(adapters)}): ~150 MB/s WMI leak risk in SolidWorks")
    with _com_ctx(worker): sess = session.status(cfg, rot_connected_override=(True if (worker and worker.sw_app is not None) else None))
    tpls = {**compat.read_registry_templates(sw_year), "year": sw_year}
    sw_dir = cfg.get("solidworks_dir")
    if not tpls.get("part_template"):
        with suppress(Exception): tpls["part_template"] = compat.resolve_default_template(None, "part", year=sw_year, sw_dir=sw_dir)
    if not tpls.get("assembly_template"):
        with suppress(Exception): tpls["assembly_template"] = compat.resolve_default_template(None, "assembly", year=sw_year, sw_dir=sw_dir)
    if not tpls.get("drawing_template"):
        with suppress(Exception): tpls["drawing_template"] = compat.resolve_drawing_template_and_format(None, "A3", "gb", year=sw_year, sw_dir=sw_dir)[0]
    return {
        "python": {"executable": sys.executable, "version": sys.version.split()[0], "pywin32_ok": True},
        "solidworks": {
            "dir": cfg.get("solidworks_dir"), "exe": sw_exe, "exists": sw_exists,
            "year": sw_year, "major_rev": compat.major_rev_from_year(sw_year) if sw_year else None,
            "file_version": pe_ver, "prog_id": compat.prog_id_for_year(sw_year) if sw_year else None,
            "supported_range": f"{compat.MIN_SUPPORTED_YEAR}-{compat.MAX_SUPPORTED_YEAR}",
            "tlb_enums_loaded": cfg.get("_sw_tlb_enums", 0),
        },
        "installed_versions": compat.discover_installations(),
        "templates": tpls, "macless_adapters": adapters, "session": sess, "warnings": warnings,
    }

def _cmd_session(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    action = args.action
    with _com_ctx(worker):
        if action == "status": return session.status(cfg, rot_connected_override=(True if (worker and worker.sw_app is not None) else None))
        if action == "start":
            sw_app, info = worker.connect(cfg, warnings) if worker is not None else session.connect(cfg, warnings=warnings)
            session.release_dir(sw_app); return info
        cached, clear_cb = (worker.sw_app, worker.clear_sw) if worker is not None else (None, None)
        if action == "recycle":
            info = session.recycle(cfg, warnings=warnings, sw_app=cached, on_before_wait=clear_cb)
            if worker is not None: worker.clear_sw()
            return info
        if action == "shutdown": return session.shutdown(cfg, sw_app=cached, on_before_wait=clear_cb)
    raise ValueError(f"Unsupported session action: {action}")

def _snapshot_models(*dirs: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for d in dirs:
        if d.is_dir():
            for p in d.iterdir():
                if p.is_file() and p.suffix.lower() in (".sldprt", ".sldasm", ".slddrw"):
                    st = p.stat()
                    snap[str(p.resolve())] = (int(st.st_mtime_ns), int(st.st_size))
    return snap

def _close_untitled_docs(sw_app: Any) -> None:
    with suppress(Exception):
        doc, to_close = com_safe.get_val(sw_app, "GetFirstDocument"), []
        while doc is not None:
            if not (com_safe.get_val(doc, "GetPathName") or ""): to_close.append(doc)
            doc = com_safe.get_val(doc, "GetNext")
        for d in to_close: com_safe.ensure_graphics_on(d); com_safe.close_doc(sw_app, d)

def _reconcile_script_output_docs(sw_app: Any, outputs: Sequence[str], worker: _WorkerState | None) -> None:
    """Park or close any newly saved task docs that a user script left open with close=False."""
    if not outputs or sw_app is None: return
    out_norms = {com_safe.norm_path(p): p for p in outputs}
    with suppress(Exception):
        doc = com_safe.get_val(sw_app, "GetFirstDocument")
        open_hits: list[tuple[int, Any, str, str]] = []
        while doc is not None:
            p = com_safe.get_val(doc, "GetPathName") or ""
            if p and (np := com_safe.norm_path(p)) in out_norms:
                prio = 0 if np.endswith(".slddrw") else (1 if np.endswith(".sldasm") else 2)
                open_hits.append((prio, doc, np, out_norms[np]))
            doc = com_safe.get_val(doc, "GetNext")
        open_hits.sort(key=lambda item: item[0])
        for _, d, np, orig_p in open_hits:
            if worker is not None:
                if np not in worker.pool._entries:
                    worker.pool.park(sw_app, d, orig_p, writable=True, visible=com_safe.is_doc_visible(d))
            else:
                com_safe.close_doc(sw_app, d)

def _cmd_run_script(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    global _ACTIVE_CONTEXT
    script_path, task_dir, spec_path = _req_file(args.script, "Script file"), Path(args.task_dir).resolve(), _req_file(args.spec, "Spec file")
    compile(script_path.read_text(encoding="utf-8"), str(script_path), "exec")  # Fail fast before SW connect/launch
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    task_id = str(spec.get("meta", {}).get("task_id", ""))
    models_dir, drawings_dir = (task_dir / "models").resolve(), (task_dir / "drawings").resolve()
    models_dir.mkdir(parents=True, exist_ok=True)
    drawings_dir.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        SWORKS_RUN_DIR=str(task_dir), SWORKS_MODELS_DIR=str(models_dir), SWORKS_DRAWINGS_DIR=str(drawings_dir), SWORKS_SPEC_PATH=str(spec_path), SWORKS_KIND=str(args.kind), SWORKS_TASK_ID=task_id,
        SW_CAD_RUN_DIR=str(task_dir), SW_CAD_MODELS_DIR=str(models_dir), SW_CAD_DRAWINGS_DIR=str(drawings_dir), SW_CAD_SPEC_PATH=str(spec_path), SW_CAD_KIND=str(args.kind), SW_CAD_TASK_ID=task_id,
    )
    before = _snapshot_models(models_dir, drawings_dir)
    with _sw_call(cfg, warnings, worker) as sw_app:
        if worker is not None:
            if args.kind == "drawing": worker.pool.evict_drawings(sw_app)
            else: worker.pool.evict_assemblies(sw_app); worker.pool.evict_drawings(sw_app)
        ctx = {"spec": spec, "task_id": task_id, "kind": args.kind, "run_dir": str(task_dir), "task_dir": str(task_dir), "models_dir": str(models_dir), "drawings_dir": str(drawings_dir), "sw_app": sw_app}
        _ACTIVE_CONTEXT, failed, ns = ctx, False, None
        try:
            g = {**ctx, "PartBuilder": PartBuilder, "SketchContext": SketchContext, "AssemblyBuilder": AssemblyBuilder, "MateAssemblyBuilder": MateAssemblyBuilder, "DrawingBuilder": DrawingBuilder, "Xf": Xf, "com_safe": com_safe}
            with com_safe.fast_ui(sw_app, suppress_graphics=False): ns = runpy.run_path(str(script_path), init_globals=g, run_name="__main__")
        except Exception: failed = True; raise
        finally:
            _ACTIVE_CONTEXT = None
            if ns is not None: ns.clear()
            _close_untitled_docs(sw_app)
            with suppress(Exception): com_safe.ensure_graphics_on(com_safe.get_val(sw_app, "ActiveDoc"), sw_app)
        after = _snapshot_models(models_dir, drawings_dir)
        outputs = sorted(p for p, m in after.items() if before.get(p) != m)
        if not failed:
            _reconcile_script_output_docs(sw_app, outputs, worker)
    return {"kind": args.kind, "task_id": task_id, "models_dir": str(models_dir), "drawings_dir": str(drawings_dir), "outputs": outputs}

def _cmd_inspect(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    with _sw_call(cfg, warnings, worker) as sw_app: return inspect.inspect_file(sw_app, _req_file(args.file), include_interferences=bool(args.include_interferences))
def _cmd_render(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    with _sw_call(cfg, warnings, worker) as sw_app: return render.render_views(sw_app, _req_file(args.file), args.out_dir, views=_split_multi_tokens(args.views, ["iso", "front", "top", "right"]))
def _cmd_export(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    src = _req_file(args.file)
    def_fmts = ["pdf", "dxf"] if src.suffix.lower() == ".slddrw" else ["step"]
    fmts = _split_multi_tokens(args.formats, def_fmts) if args.formats is not None else def_fmts
    with _sw_call(cfg, warnings, worker) as sw_app:
        return export.export_file(sw_app, src, args.out_dir, Path(cfg["_cad_dir"]), formats=fmts, verify_step_flag=bool(args.verify_step), dxf_scale_1to1=bool(getattr(args, "dxf_scale_1to1", True)))

def _cmd_drawing(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    task_dir = Path(args.task_dir).resolve()
    spec = json.loads(_req_file(args.spec, "Spec file").read_text(encoding="utf-8")) if getattr(args, "spec", None) else None
    pjson: dict[str, Any] = {}
    if getattr(args, "params_json", None):
        parsed = json.loads(args.params_json)
        if not isinstance(parsed, dict):
            raise ValueError("--params-json must decode to a JSON object")
        pjson = parsed

    pack = bool(pjson["pack"]) if ("pack" in pjson and pjson["pack"] is not None) else bool(args.pack)
    standard = str(pjson.get("standard") or args.standard or "gb")
    projection = pjson.get("projection") if pjson.get("projection") is not None else args.projection
    sheet_size = str(pjson.get("sheet_size") or args.sheet_size or "auto")
    scale = str(pjson.get("scale") or args.scale or "auto")
    template = pjson.get("template") if pjson.get("template") is not None else args.template
    raw_views = pjson.get("views") if pjson.get("views") is not None else args.views
    if raw_views is None or raw_views == "auto":
        views: str | list[str] = "auto"
    elif isinstance(raw_views, (list, tuple)):
        v_toks = _split_multi_tokens([str(v) for v in raw_views], ["auto"])
        views = "auto" if v_toks == ["auto"] else v_toks
    else:
        v_toks = _split_multi_tokens([str(raw_views)], ["auto"])
        views = "auto" if v_toks == ["auto"] else v_toks
    raw_fmts = pjson.get("formats") if pjson.get("formats") is not None else args.formats
    formats = _split_multi_tokens([str(f) for f in raw_fmts], ["slddrw", "pdf", "dxf", "png"]) if raw_fmts is not None else None
    dxf_1to1 = bool(pjson["dxf_scale_1to1"]) if ("dxf_scale_1to1" in pjson and pjson["dxf_scale_1to1"] is not None) else bool(args.dxf_scale_1to1)

    with _sw_call(cfg, warnings, worker) as sw_app:
        return drawing.generate_drawings(
            sw_app,
            args.file,
            task_dir,
            Path(cfg["_cad_dir"]).resolve(),
            spec=spec,
            pack=pack,
            standard=standard,
            projection=projection,
            sheet_size=sheet_size,
            scale=scale,
            template=template,
            views=views,
            sections=pjson.get("sections"),
            details=pjson.get("details"),
            formats=formats,
            dxf_scale_1to1=dxf_1to1,
            title_block=pjson.get("title_block"),
            notes=pjson.get("notes"),
        )

def _check_expected_drawing_exports(task_dir: Path, did: str, formats: Sequence[str]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    drawings_dir, exports_dir, images_dir = (task_dir / "drawings").resolve(), (task_dir / "exports").resolve(), (task_dir / "images").resolve()
    f_checks: dict[str, dict[str, Any]] = {}
    issues: list[str] = []
    for raw_f in formats:
        fmt = str(raw_f).strip().lower()
        if fmt == "slddrw":
            p = drawings_dir / f"{did}.SLDDRW"
            ok = p.is_file() and p.stat().st_size > 0
            f_checks["slddrw"] = {"passed": ok, "format": "slddrw", "path": str(p), "issues": [] if ok else [f"missing or empty SLDDRW: {p}"]}
        elif fmt == "pdf":
            f_checks["pdf"] = export.verify_pdf_file(exports_dir / f"{did}.pdf")
        elif fmt == "dxf":
            f_checks["dxf"] = export.verify_dxf_file(exports_dir / f"{did}.dxf")
        elif fmt == "dwg":
            f_checks["dwg"] = export.verify_dwg_file(exports_dir / f"{did}.dwg")
        elif fmt == "png":
            cand = images_dir / f"{did}_drw.png"
            if not cand.is_file() and (exports_dir / f"{did}.png").is_file():
                cand = exports_dir / f"{did}.png"
            f_checks["png"] = export.verify_png_file(cand)
        if fmt in f_checks and not f_checks[fmt]["passed"]:
            issues.extend(f_checks[fmt].get("issues") or [f"{fmt} check failed"])
    all_ok = all(bool(v["passed"]) for v in f_checks.values()) if f_checks else True
    return f_checks, {"passed": all_ok, "checks": {k: bool(v["passed"]) for k, v in f_checks.items()}, "issues": issues}

def _cmd_verify_readback(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    task_dir, spec = Path(args.task_dir).resolve(), json.loads(_req_file(args.spec, "Spec file").read_text(encoding="utf-8"))
    models_dir, drawings_dir = (task_dir / "models").resolve(), (task_dir / "drawings").resolve()
    parts_out, asms_out, drawings_out = {}, {}, {}
    with _sw_call(cfg, warnings, worker) as sw_app:
        for part in spec.get("parts", []):
            pid, pf = str(part["id"]), models_dir / f"{part['id']}.SLDPRT"
            if not pf.is_file(): parts_out[pid] = {"file": str(pf), "exists": False, "inspect": None, "error": f"missing model file: {pf}"}; continue
            try: parts_out[pid] = {"file": str(pf), "exists": True, "inspect": inspect.inspect_file(sw_app, pf, False), "error": None}
            except Exception as exc: parts_out[pid] = {"file": str(pf), "exists": True, "inspect": None, "error": str(exc)}
        for asm in spec.get("assemblies", []):
            aid, af = str(asm["id"]), models_dir / f"{asm['id']}.SLDASM"
            if not af.is_file(): asms_out[aid] = {"file": str(af), "exists": False, "inspect": None, "interference_images": [], "interferences_manifest": None, "error": f"missing model file: {af}"}; continue
            try:
                data = inspect.inspect_file(sw_app, af, include_interferences=True)
                interfs = data.get("interferences") or []
                shots, mf = render.focus_interferences(sw_app, af, interfs, task_dir / "images" / "interferences") if len(interfs) > int(asm.get("expected", {}).get("max_interferences", 0)) else ([], None)
                asms_out[aid] = {"file": str(af), "exists": True, "inspect": data, "interference_images": shots, "interferences_manifest": mf, "error": None}
            except Exception as exc: asms_out[aid] = {"file": str(af), "exists": True, "inspect": None, "interference_images": [], "interferences_manifest": None, "error": str(exc)}
        for drw in spec.get("drawings", []):
            did, df = str(drw["id"]), drawings_dir / f"{drw['id']}.SLDDRW"
            req_fmts = drw.get("formats") or ["slddrw", "pdf", "dxf", "png"]
            f_checks, drw_chk = _check_expected_drawing_exports(task_dir, did, req_fmts)
            if not df.is_file():
                drawings_out[did] = {"file": str(df), "exists": False, "inspect": None, "format_checks": f_checks, "drawing_check": drw_chk, "error": f"missing drawing file: {df}"}
                continue
            try:
                drawings_out[did] = {"file": str(df), "exists": True, "inspect": inspect.inspect_file(sw_app, df, False), "format_checks": f_checks, "drawing_check": drw_chk, "error": None}
            except Exception as exc:
                drawings_out[did] = {"file": str(df), "exists": True, "inspect": None, "format_checks": f_checks, "drawing_check": drw_chk, "error": str(exc)}
    return {"task_id": str(spec.get("meta", {}).get("task_id", "")), "parts": parts_out, "assemblies": asms_out, "drawings": drawings_out}

def _cmd_finalize(args: argparse.Namespace, cfg: dict[str, Any], warnings: list[str], worker: _WorkerState | None) -> dict[str, Any]:
    del warnings
    task_dir, cad_dir = Path(args.task_dir).resolve(), Path(cfg["_cad_dir"]).resolve()
    closed_docs, cwd_released, prefs_restored, did_shutdown = 0, False, True, False
    with _com_ctx(worker):
        st = session.status(cfg, rot_connected_override=(True if (worker and worker.sw_app is not None) else None))
        sw_app = None
        if st.get("running") and st.get("owned"):
            sw_app = worker.sw_app if (worker and worker.sw_app is not None and worker.pid == int(st["pid"])) else session.find_sw_in_rot(int(st["pid"]))
            if sw_app is not None:
                if worker is not None: closed_docs += worker.pool.flush(sw_app, task_dir=task_dir)
                closed_docs += session.close_task_docs(sw_app, task_dir=task_dir, runs_dir=cfg.get("_runs_dir"))
                cwd_released, prefs_restored = session.release_dir(sw_app), session.restore_all_prefs(sw_app, cad_dir)
                if worker is not None: worker.prefs_disabled = False
        else: prefs_restored = session._prefs_clean(cad_dir)
        if args.shutdown:
            session.shutdown(cfg, sw_app=sw_app, on_before_wait=(worker.clear_sw if worker is not None else None))
            did_shutdown, prefs_restored = True, session._prefs_clean(cad_dir)
    return {"closed_docs": closed_docs, "prefs_restored": prefs_restored, "cwd_released": cwd_released, "shutdown": did_shutdown}

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sw_kit.runner", description="SolidWorks 2021-2026 JSON runner")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, extras in (
        ("doctor", [(("--task-dir", "--run-dir"), dict(dest="task_dir", default=None))]),
        ("session", [(("--action",), dict(required=True, choices=["start", "status", "recycle", "shutdown"]))]),
        ("run-script", [(("--kind",), dict(required=True, choices=["part", "assembly", "drawing"])), (("--script",), dict(required=True)), (("--task-dir", "--run-dir"), dict(dest="task_dir", required=True)), (("--spec",), dict(required=True))]),
        ("inspect", [(("--file",), dict(required=True)), (("--include-interferences",), dict(action="store_true"))]),
        ("verify-readback", [(("--task-dir", "--run-dir"), dict(dest="task_dir", required=True)), (("--spec",), dict(required=True))]),
        ("render", [(("--file",), dict(required=True)), (("--out-dir",), dict(required=True)), (("--views",), dict(nargs="+", default=["iso", "front", "top", "right"]))]),
        ("export", [(("--file",), dict(required=True)), (("--out-dir",), dict(required=True)), (("--formats",), dict(nargs="+", default=None)), (("--verify-step",), dict(type=_parse_bool, default=True)), (("--dxf-scale-1to1",), dict(type=_parse_bool, default=True))]),
        ("drawing", [
            (("--file",), dict(required=True)),
            (("--task-dir", "--run-dir"), dict(dest="task_dir", required=True)),
            (("--spec",), dict(default=None)),
            (("--params-json",), dict(default=None)),
            (("--pack",), dict(action="store_true")),
            (("--standard",), dict(default="gb")),
            (("--projection",), dict(default=None)),
            (("--sheet-size",), dict(default="auto")),
            (("--scale",), dict(default="auto")),
            (("--template",), dict(default=None)),
            (("--views",), dict(nargs="+", default=None)),
            (("--formats",), dict(nargs="+", default=None)),
            (("--dxf-scale-1to1",), dict(type=_parse_bool, default=True)),
        ]),
        ("finalize", [(("--task-dir", "--run-dir"), dict(dest="task_dir", required=True)), (("--shutdown",), dict(action="store_true"))]),
    ):
        p = sub.add_parser(name); p.add_argument("--config", required=True)
        for flags, kw in extras: p.add_argument(*flags, **kw)
    return parser

_DISPATCH = {"doctor": _cmd_doctor, "session": _cmd_session, "run-script": _cmd_run_script, "inspect": _cmd_inspect, "verify-readback": _cmd_verify_readback, "render": _cmd_render, "export": _cmd_export, "drawing": _cmd_drawing, "finalize": _cmd_finalize}

def _ensure_utf8_streams() -> None:
    for stream, err_mode in ((sys.stdin, "replace"), (sys.stdout, "backslashreplace"), (sys.stderr, "backslashreplace")):
        if isinstance(stream, io.TextIOWrapper):
            with suppress(Exception):
                stream.reconfigure(encoding="utf-8", errors=err_mode)

def run_cli(argv: Sequence[str] | None = None, parser: argparse.ArgumentParser | None = None, worker: _WorkerState | None = None) -> tuple[int, dict[str, Any]]:
    with contextlib.redirect_stdout(sys.stderr):
        try: args = (parser if parser is not None else build_parser()).parse_args(list(argv) if argv is not None else None)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 2
            return (2 if code != 0 else 0, {"ok": False, "command": (argv[0] if argv else ""), "data": None, "error": {"code": "CLI_ARG_ERROR", "message": f"Invalid CLI arguments (exit={code})"}, "warnings": []})
    warnings, cmd = [], args.command
    try:
        cfg = worker.get_config(args.config) if worker is not None else session.load_config(args.config)
        with contextlib.redirect_stdout(sys.stderr): data = _DISPATCH[cmd](args, cfg, warnings, worker)
        return (0, {"ok": True, "command": cmd, "data": data, "error": None, "warnings": warnings})
    except Exception as exc:
        if worker is not None and any(tag in str(exc).lower() for tag in _RPC_DISCONNECT): worker.clear_sw()
        code = 2 if (cmd in ("inspect", "render", "export", "drawing") and isinstance(exc, ValueError)) else 1
        return (code, {"ok": False, "command": cmd, "data": None, "error": {"code": type(exc).__name__.upper(), "message": str(exc), "traceback": traceback.format_exc()}, "warnings": warnings})

@contextlib.contextmanager
def _temp_env(overrides: dict[str, Any] | None):
    if not overrides: yield; return
    saved = {k: os.environ.get(k) for k in overrides}
    for k, v in overrides.items(): os.environ[str(k)] = str(v)
    try: yield
    finally:
        for k, prev in saved.items():
            if prev is None: os.environ.pop(k, None)
            else: os.environ[k] = prev

def run_worker(stdin: Any = None, stdout: Any = None) -> int:
    """Persistent JSON-lines worker keeping COM, imports, sw_app, and open docs warm across calls."""
    if stdin is None and stdout is None: _ensure_utf8_streams()
    in_stream, real_stdout, state, parser = (stdin or sys.stdin), (stdout or sys.stdout), _WorkerState(), build_parser()
    def _send(obj: dict[str, Any]) -> None: real_stdout.write(json.dumps(obj, ensure_ascii=True) + "\n"); real_stdout.flush()
    with com_safe.com_session(), contextlib.redirect_stdout(sys.stderr):
        com_safe.set_warm_pool(state.pool)
        try:
            _send({"ready": True, "protocol": 1})
            for raw in in_stream:
                if not (line := raw.strip()): continue
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict): raise ValueError("Request line must be a JSON object")
                except Exception as exc:
                    _send({"ok": False, "command": "", "data": None, "error": {"code": "WORKER_JSON_ERROR", "message": str(exc)}, "warnings": [], "stderr": ""}); continue
                has_id, req_id = ("id" in req), req.get("id")
                argv = [str(x) for x in (req.get("argv") or [])]
                env = req.get("env") if isinstance(req.get("env"), dict) else None
                if argv in (["__ping__"], ["__exit__"]):
                    cmd = argv[0]
                    resp: dict[str, Any] = {"ok": True, "command": cmd, "data": {"pid": os.getpid(), "sw_cached": state.sw_app is not None} if cmd == "__ping__" else {"exiting": True}, "error": None, "warnings": [], "stderr": ""}
                    if has_id: resp["id"] = req_id
                    _send(resp)
                    if cmd == "__exit__": break
                    continue
                buf = io.StringIO()
                with _temp_env(env), contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf): _, env_resp = run_cli(argv, parser=parser, worker=state)
                env_resp["stderr"] = buf.getvalue()
                if has_id: env_resp["id"] = req_id
                _send(env_resp)
        finally:
            com_safe.set_warm_pool(None); state.clear_sw()
    return 0

def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_streams()
    args = list(argv) if argv is not None else sys.argv[1:]
    if args == ["--worker"]: return run_worker()
    real_stdout = sys.stdout
    with contextlib.redirect_stdout(sys.stderr): exit_code, envelope = run_cli(args)
    real_stdout.write(json.dumps(envelope, ensure_ascii=True) + "\n"); real_stdout.flush()
    return exit_code

if __name__ == "__main__":
    raise SystemExit(main())
