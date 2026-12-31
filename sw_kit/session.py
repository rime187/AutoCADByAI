"""Dedicated SolidWorks 2021-2026 session lifecycle, ROT integer matching, and Win32 identity verification."""
from __future__ import annotations

import ctypes, gc, json, os, re, subprocess, sys, tempfile, time
from contextlib import suppress
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

import pythoncom, win32com.client.dynamic
from . import com_safe, compat

_ROT_PID_RE = re.compile(r"SolidWorks_PID_(\d+)(?!\d)")
_PROC_Q, _PROC_TERM, _SYNC, _DETACHED = 0x1000, 0x0001, 0x00100000, 0x00000208
_DLLS: dict[str, ctypes.WinDLL] = {}
_PREF_FILES = ("sw_pref_orig.txt", "sw_export_prefs_orig.json", "sw_anim_prefs_orig.json", "sw_dxf_prefs_orig.json", "sw_img_prefs_orig.json")
_PREF_METHODS = {"int": ("GetUserPreferenceIntegerValue", "SetUserPreferenceIntegerValue", int), "double": ("GetUserPreferenceDoubleValue", "SetUserPreferenceDoubleValue", float), "bool": ("GetUserPreferenceToggle", "SetUserPreferenceToggle", bool)}

def _export_prefs() -> tuple[tuple[int, str], ...]:
    return ((com_safe.SW_PREF_INT_STEP_AP, "int"), (com_safe.SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS, "bool"), (com_safe.SW_PREF_TOGGLE_STEP_EXPORT_APPEARANCES, "bool"))
def _dxf_prefs() -> tuple[tuple[int, str], ...]:
    return (
        (com_safe.SW_PREF_INT_DXF_OUTPUT_NO_SCALE, "int"),
        (com_safe.SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR, "double"),
        (com_safe.SW_PREF_INT_DXF_VERSION, "int"),
        (com_safe.SW_PREF_INT_DXF_MULTI_SHEET_OPTION, "int"),
        (com_safe.SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP, "bool"),
        (com_safe.SW_PREF_TOGGLE_DXF_MAPPING, "bool"),
    )
def _img_prefs() -> tuple[tuple[int, str], ...]:
    return (
        (com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT, "int"),
        (com_safe.SW_PREF_INT_TIFF_IMAGE_TYPE, "int"),
        (com_safe.SW_PREF_INT_TIFF_PRINT_DPI, "int"),
        (com_safe.SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE, "bool"),
        (com_safe.SW_PREF_TOGGLE_TIFF_SCALE_TO_FIT, "bool"),
        (com_safe.SW_PREF_TOGGLE_TIFF_ALL_SHEETS, "bool"),
    )
def _anim_prefs() -> tuple[tuple[int, str], ...]:
    return ((com_safe.SW_PREF_TOGGLE_AUTO_NORMAL_TO_SKETCH, "bool"), (com_safe.SW_PREF_DBL_VIEW_ANIM_SPEED, "double"), (com_safe.SW_PREF_DBL_MATE_ANIM_SPEED, "double"), (com_safe.SW_PREF_DBL_VIEW_TRANS_HIDE_SHOW, "double"), (com_safe.SW_PREF_DBL_VIEW_TRANS_ISOLATE, "double"))

def _dll(name: str) -> ctypes.WinDLL:
    if name not in _DLLS: _DLLS[name] = ctypes.WinDLL(name, use_last_error=True)
    return _DLLS[name]
class _FILETIME(ctypes.Structure): _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]
class _MEM_COUNTERS(ctypes.Structure): _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), *[(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]]
class _IP_ADAPTER(ctypes.Structure): _fields_ = [("Length", wintypes.ULONG), ("IfIndex", wintypes.DWORD), ("Next", ctypes.c_void_p), ("AdapterName", ctypes.c_char_p), ("FirstUnicastAddress", ctypes.c_void_p), ("FirstAnycastAddress", ctypes.c_void_p), ("FirstMulticastAddress", ctypes.c_void_p), ("FirstDnsServerAddress", ctypes.c_void_p), ("DnsSuffix", wintypes.LPWSTR), ("Description", wintypes.LPWSTR), ("FriendlyName", wintypes.LPWSTR), ("PhysicalAddress", ctypes.c_ubyte * 8), ("PhysicalAddressLength", wintypes.DWORD), ("Flags", wintypes.DWORD), ("Mtu", wintypes.DWORD), ("IfType", wintypes.DWORD), ("OperStatus", ctypes.c_int)]

def _with_proc(pid: int, access: int, fn: Callable[[Any, int], Any], default: Any = None) -> Any:
    if pid <= 0: return default
    k32 = _dll("kernel32")
    if not (h := k32.OpenProcess(access, False, int(pid))): return default
    try: return fn(k32, h)
    finally: k32.CloseHandle(h)
def get_process_creation_time(pid: int) -> int | None:
    def _q(k32: Any, h: int) -> int | None:
        c, e, k, u = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        return ((int(c.dwHighDateTime) << 32) | int(c.dwLowDateTime)) if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)) else None
    return _with_proc(pid, _PROC_Q, _q)
def get_process_image_path(pid: int) -> str | None:
    def _q(k32: Any, h: int) -> str | None:
        sz, buf = wintypes.DWORD(1024), ctypes.create_unicode_buffer(1024)
        return buf.value if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)) else None
    return _with_proc(pid, _PROC_Q, _q)
def get_process_memory_gb(pid: int) -> float | None:
    def _q(_: Any, h: int) -> float | None:
        with suppress(Exception):
            c = _MEM_COUNTERS(cb=ctypes.sizeof(_MEM_COUNTERS))
            if _dll("psapi").GetProcessMemoryInfo(h, ctypes.byref(c), c.cb): return round(max(int(c.WorkingSetSize), int(c.PrivateUsage)) / (1024.0 ** 3), 3)
        return None
    return _with_proc(pid, _PROC_Q, _q)
def is_process_alive(pid: int) -> bool:
    def _q(k32: Any, h: int) -> bool:
        code = wintypes.DWORD(0); return bool(k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value == 259)
    return bool(_with_proc(pid, _PROC_Q, _q, False))
def wait_process_exit(pid: int, timeout_ms: int = 60000) -> bool: return bool(_with_proc(pid, _SYNC, lambda k32, h: k32.WaitForSingleObject(h, int(timeout_ms)) == 0, True))
def terminate_process(pid: int, timeout_ms: int = 10000) -> bool: return bool(_with_proc(pid, _PROC_TERM | _SYNC, lambda k32, h: bool(k32.TerminateProcess(h, 1)) and (k32.WaitForSingleObject(h, int(timeout_ms)) or True), False))
def is_owned_process(pid: int, creation_filetime_64: int, expected_exe: str | None = None) -> bool:
    if not is_process_alive(pid) or get_process_creation_time(pid) != int(creation_filetime_64): return False
    return (not expected_exe) or bool((exe := get_process_image_path(pid)) and com_safe.norm_path(exe) == com_safe.norm_path(expected_exe))

def active_macless_ip_adapters() -> list[str]:
    found: list[str] = []
    with suppress(Exception):
        iphlp, size = _dll("iphlpapi"), wintypes.ULONG(0)
        iphlp.GetAdaptersAddresses(0, 0, None, None, ctypes.byref(size))
        if not size.value: return found
        buf = ctypes.create_string_buffer(size.value)
        if iphlp.GetAdaptersAddresses(0, 0, None, buf, ctypes.byref(size)) != 0: return found
        ptr = ctypes.addressof(buf)
        while ptr:
            aa = _IP_ADAPTER.from_address(ptr)
            if aa.OperStatus == 1 and aa.IfType != 24 and aa.FirstUnicastAddress and aa.PhysicalAddressLength == 0:
                f, d = (aa.FriendlyName or "").strip(), (aa.Description or "").strip()
                found.append(f"{f} ({d})" if f and d else (d or f or f"IfType={aa.IfType}"))
            ptr = aa.Next
    return found

def parse_rot_pid(display_name: str) -> int | None: return int(m.group(1)) if (m := _ROT_PID_RE.search(display_name or "")) else None

def find_sw_in_rot(pid: int) -> Any | None:
    rot = pythoncom.GetRunningObjectTable(0)
    if rot is None or (enum := rot.EnumRunning()) is None: return None
    ctx, target = pythoncom.CreateBindCtx(0), int(pid)
    while (mks := enum.Next(1)):
        try: name = mks[0].GetDisplayName(ctx, None)
        except Exception: continue
        if parse_rot_pid(name) == target:
            return win32com.client.dynamic.Dispatch(rot.GetObject(mks[0]).QueryInterface(pythoncom.IID_IDispatch))
    return None

def _has_config(d: Path) -> bool: return (d / "sworks.json").is_file() or (d / "config" / "sw_cad.json").is_file()

def find_repo_root(start: str | Path | None = None) -> Path:
    for var in ("SWORKS_MCP_ROOT", "SW_CAD_ROOT"):
        if (env := os.environ.get(var)) and _has_config(Path(env).resolve()): return Path(env).resolve()
    cur = Path(start or __file__).resolve()
    for base in (cur.parent if cur.is_file() else cur, Path.cwd().resolve()):
        for cand in (base, *base.parents):
            if _has_config(cand): return cand
    raise FileNotFoundError("Could not locate repo root containing sworks.json")

def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    if config_path:
        cfg_file = Path(config_path).resolve()
    else:
        rr = find_repo_root()
        cfg_file = rr / "sworks.json" if (rr / "sworks.json").is_file() else rr / "config" / "sw_cad.json"
    repo_root = cfg_file.parent.parent if cfg_file.parent.name == "config" else cfg_file.parent
    cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
    runs_dir = cfg.get("runs_dir", "runs")
    resolved = compat.resolve_solidworks_install(cfg.get("solidworks_dir", "auto"), cfg.get("solidworks_version", "auto"))
    tlb_count = compat.apply_tlb_enums(com_safe, resolved["dir"])
    if not cfg.get("python") or str(cfg.get("python")).strip().lower() == "auto":
        cfg["python"] = sys.executable
    cfg.update(
        solidworks_dir=resolved["dir"],
        _repo_root=str(repo_root), _config_path=str(cfg_file),
        _runs_dir=runs_dir if Path(runs_dir).is_absolute() else str((repo_root / runs_dir).resolve()),
        _cad_dir=str((repo_root / ".cad").resolve()), _sw_exe=resolved["exe"],
        _sw_year=resolved["year"], _sw_major_rev=resolved["major_rev"], _sw_prog_id=resolved["prog_id"],
        _sw_tlb_enums=tlb_count,
    )
    return cfg

def _prefs_clean(cdir: Path) -> bool: return not any((cdir / f).is_file() for f in _PREF_FILES)
def _paths(cfg: dict[str, Any], cad_dir: str | Path | None) -> tuple[Path, str]: return Path(cad_dir or cfg["_cad_dir"]).resolve(), cfg.get("_sw_exe") or str(Path(cfg["solidworks_dir"]) / "SLDWORKS.exe")
def read_pid_record(cad_dir: Path) -> tuple[int, int] | None:
    if not (pf := cad_dir / "sw_pid.txt").is_file(): return None
    parts = pf.read_text(encoding="utf-8").strip().split("\t")
    try: return (int(parts[0]), int(parts[1])) if len(parts) == 2 else None
    except ValueError: return None
def write_pid_record(cad_dir: Path, pid: int, creation_filetime_64: int) -> None: cad_dir.mkdir(parents=True, exist_ok=True); (cad_dir / "sw_pid.txt").write_text(f"{int(pid)}\t{int(creation_filetime_64)}\n", encoding="utf-8")
def remove_pid_record(cad_dir: Path, expected_pid: int | None = None, expected_ct: int | None = None) -> None:
    pf = cad_dir / "sw_pid.txt"
    if pf.is_file() and (expected_pid is None or expected_ct is None or read_pid_record(cad_dir) == (int(expected_pid), int(expected_ct))):
        with suppress(OSError): pf.unlink()
def _get_pref(sw_app: Any, k: int, kind: str) -> Any: gm, _, cast = _PREF_METHODS[kind]; return cast(com_safe.call_method(sw_app, gm, k))
def _set_pref(sw_app: Any, k: int, kind: str, v: Any) -> None: _, sm, cast = _PREF_METHODS[kind]; com_safe.call_method(sw_app, sm, k, cast(v))
def backup_and_disable_dim_pref(sw_app: Any, cad_dir: Path) -> None:
    cad_dir.mkdir(parents=True, exist_ok=True)
    pf, k = cad_dir / "sw_pref_orig.txt", com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE
    if not pf.is_file(): pf.write_text("True" if _get_pref(sw_app, k, "bool") else "False", encoding="utf-8")
    _set_pref(sw_app, k, "bool", False)
    if _get_pref(sw_app, k, "bool"): raise RuntimeError("Failed to disable swInputDimValOnCreate")
def restore_dim_pref(sw_app: Any, cad_dir: Path) -> bool:
    if not (pf := cad_dir / "sw_pref_orig.txt").is_file(): return True
    if sw_app is None: raise RuntimeError("Cannot restore swInputDimValOnCreate: SolidWorks instance unavailable")
    if (raw := pf.read_text(encoding="utf-8").strip()) not in ("True", "False"): raise ValueError(f"Invalid sw_pref_orig.txt contents: {raw!r}")
    orig, k = (raw == "True"), com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE
    _set_pref(sw_app, k, "bool", orig)
    if (actual := _get_pref(sw_app, k, "bool")) != orig: raise RuntimeError(f"swInputDimValOnCreate readback mismatch: expected {orig}, got {actual}")
    pf.unlink(); return True
def _backup_json_prefs(sw_app: Any, path: Path, spec: tuple[tuple[int, str], ...], restore_if_exists: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        if restore_if_exists: _restore_json_prefs(sw_app, path, spec, path.name)
        else: return
    path.write_text(json.dumps([_get_pref(sw_app, k, t) for k, t in spec]), encoding="utf-8")
def _restore_json_prefs(sw_app: Any, path: Path, spec: tuple[tuple[int, str], ...], label: str) -> bool:
    if not path.is_file(): return True
    if sw_app is None: raise RuntimeError(f"Cannot restore {label}: SolidWorks instance unavailable")
    vals = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(vals, list) or len(vals) != len(spec): raise ValueError(f"Invalid {path.name} contents: {vals!r}")
    exp = [_PREF_METHODS[t][2](v) for (_, t), v in zip(spec, vals)]
    for (k, t), v in zip(spec, exp): _set_pref(sw_app, k, t, v)
    got = [_get_pref(sw_app, k, t) for k, t in spec]
    if not all((abs(g - e) <= 1e-6 if t == "double" else g == e) for (_, t), g, e in zip(spec, got, exp)):
        raise RuntimeError(f"{label} readback mismatch: expected {exp}, got {got}")
    path.unlink(); return True
def backup_export_prefs(sw_app: Any, cad_dir: Path) -> None: _backup_json_prefs(sw_app, cad_dir / "sw_export_prefs_orig.json", _export_prefs(), True)
def restore_export_prefs(sw_app: Any, cad_dir: Path) -> bool: return _restore_json_prefs(sw_app, cad_dir / "sw_export_prefs_orig.json", _export_prefs(), "STEP export preferences")
def backup_dxf_prefs(sw_app: Any, cad_dir: Path) -> None: _backup_json_prefs(sw_app, cad_dir / "sw_dxf_prefs_orig.json", _dxf_prefs(), True)
def restore_dxf_prefs(sw_app: Any, cad_dir: Path) -> bool: return _restore_json_prefs(sw_app, cad_dir / "sw_dxf_prefs_orig.json", _dxf_prefs(), "DXF export preferences")
def configure_dxf_export_prefs(sw_app: Any, cad_dir: Path, scale_1to1: bool = True, multi_sheet: bool = False) -> None:
    backup_dxf_prefs(sw_app, cad_dir)
    _set_pref(sw_app, com_safe.SW_PREF_INT_DXF_OUTPUT_NO_SCALE, "int", 1 if scale_1to1 else 0)
    _set_pref(sw_app, com_safe.SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR, "double", 1.0)
    _set_pref(sw_app, com_safe.SW_PREF_INT_DXF_MULTI_SHEET_OPTION, "int", com_safe.SW_DXF_MULTI_SHEET if multi_sheet else com_safe.SW_DXF_ACTIVE_SHEET_ONLY)
    _set_pref(sw_app, com_safe.SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP, "bool", True)
    _set_pref(sw_app, com_safe.SW_PREF_TOGGLE_DXF_MAPPING, "bool", False)
def backup_img_prefs(sw_app: Any, cad_dir: Path) -> None: _backup_json_prefs(sw_app, cad_dir / "sw_img_prefs_orig.json", _img_prefs(), True)
def restore_img_prefs(sw_app: Any, cad_dir: Path) -> bool:
    path, spec = cad_dir / "sw_img_prefs_orig.json", _img_prefs()
    if not path.is_file(): return True
    if sw_app is None: raise RuntimeError("Cannot restore drawing image print-capture preferences: SolidWorks instance unavailable")
    vals = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(vals, list) or len(vals) != len(spec): raise ValueError(f"Invalid {path.name} contents: {vals!r}")
    exp = [_PREF_METHODS[t][2](v) for (_, t), v in zip(spec, vals)]
    by_key = {k: (t, v) for (k, t), v in zip(spec, exp)}
    # Restore swTiffPrintDPI FIRST while still in print-capture mode, skipping uninitialized sentinel (< 50, e.g. 1)
    dpi_k, mode_k = com_safe.SW_PREF_INT_TIFF_PRINT_DPI, com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT
    orig_dpi = int(by_key[dpi_k][1])
    if orig_dpi >= 50:
        _set_pref(sw_app, dpi_k, "int", orig_dpi)
    for (k, t), v in zip(spec, exp):
        if k not in (dpi_k, mode_k): _set_pref(sw_app, k, t, v)
    _set_pref(sw_app, mode_k, "int", by_key[mode_k][1])
    got = [_get_pref(sw_app, k, t) for k, t in spec]
    ok = all(
        (True if (k == dpi_k and orig_dpi < 50) else (abs(g - e) <= 1e-6 if t == "double" else g == e))
        for (k, t), g, e in zip(spec, got, exp)
    )
    if not ok:
        raise RuntimeError(f"drawing image print-capture preferences readback mismatch: expected {exp}, got {got}")
    path.unlink(); return True
def configure_img_export_prefs(sw_app: Any, cad_dir: Path, dpi: int = 200) -> None:
    backup_img_prefs(sw_app, cad_dir)
    _set_pref(sw_app, com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT, "int", 1)
    _set_pref(sw_app, com_safe.SW_PREF_INT_TIFF_IMAGE_TYPE, "int", com_safe.SW_TIFF_IMAGE_RGB)
    _set_pref(sw_app, com_safe.SW_PREF_INT_TIFF_PRINT_DPI, "int", int(dpi))
    _set_pref(sw_app, com_safe.SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE, "bool", True)
    _set_pref(sw_app, com_safe.SW_PREF_TOGGLE_TIFF_SCALE_TO_FIT, "bool", True)
    _set_pref(sw_app, com_safe.SW_PREF_TOGGLE_TIFF_ALL_SHEETS, "bool", False)
def backup_and_disable_anim_prefs(sw_app: Any, cad_dir: Path) -> None:
    with suppress(Exception):
        ap = _anim_prefs()
        _backup_json_prefs(sw_app, cad_dir / "sw_anim_prefs_orig.json", ap, False)
        for k, t in ap: _set_pref(sw_app, k, t, False if t == "bool" else 0.0)
def restore_anim_prefs(sw_app: Any, cad_dir: Path) -> bool: return _restore_json_prefs(sw_app, cad_dir / "sw_anim_prefs_orig.json", _anim_prefs(), "animation preferences")
def restore_all_prefs(sw_app: Any, cad_dir: Path) -> bool:
    errs = []
    for fn in (restore_dim_pref, restore_export_prefs, restore_dxf_prefs, restore_img_prefs, restore_anim_prefs):
        try: fn(sw_app, cad_dir)
        except Exception as exc: errs.append(str(exc))
    if errs: raise RuntimeError("; ".join(errs))
    return True
def release_dir(sw_app: Any) -> bool:
    if sw_app is None: return False
    com_safe.call_method(sw_app, "SetCurrentWorkingDirectory", tempfile.gettempdir()); return True

def close_task_docs(sw_app: Any, task_dir: str | Path | None = None, runs_dir: str | Path | None = None) -> int:
    if sw_app is None: return 0
    raw_scope = task_dir or runs_dir
    scope_norm = com_safe.norm_path(raw_scope) if raw_scope else None
    scope_prefix = (scope_norm + os.sep) if scope_norm else None
    docs: list[tuple[int, Any]] = []
    doc = com_safe.get_val(sw_app, "GetFirstDocument")
    while doc is not None:
        p = ""
        with suppress(Exception): p = com_safe.get_val(doc, "GetPathName") or ""
        if p:
            np = com_safe.norm_path(p)
            if scope_norm is None or np == scope_norm or (scope_prefix is not None and np.startswith(scope_prefix)):
                prio = 0 if np.endswith(".slddrw") else (1 if np.endswith(".sldasm") else 2)
                docs.append((prio, doc))
        try: doc = com_safe.get_val(doc, "GetNext")
        except Exception: break
    # Close .SLDDRW first, then .SLDASM, then .SLDPRT so parent references release before child parts close
    docs.sort(key=lambda item: item[0])
    closed = 0
    for _, d in docs:
        try: com_safe.close_doc(sw_app, d); closed += 1
        except Exception as exc: print(f"[sw_kit.session] warning closing doc: {exc}", file=sys.stderr)
    return closed

def _info(action: str, cdir: Path, message: str, **kw: Any) -> dict[str, Any]:
    return {"action": action, "running": False, "owned": False, "pid": None, "creation_filetime": None, "memory_gb": None, "rot_connected": False, "prefs_restored": _prefs_clean(cdir), "message": message, **kw}

def _retire_owned(sw_app: Any, pid: int, ct: int, sw_exe: str, cad_dir: Path, runs_dir: str | None, wait_secs: float = 60.0, on_before_wait: Callable[[], None] | None = None) -> None:
    if not is_owned_process(pid, ct, sw_exe): remove_pid_record(cad_dir, pid, ct); return
    app = sw_app
    if app is None:
        with suppress(Exception): app = find_sw_in_rot(pid)
    if app is not None:
        for fn in (lambda: release_dir(app), lambda: restore_all_prefs(app, cad_dir), lambda: close_task_docs(app, runs_dir=runs_dir), lambda: com_safe.call_method(app, "CloseAllDocuments", True), lambda: com_safe.call_method(app, "ExitApp")):
            try: fn()
            except Exception as exc: print(f"[sw_kit.session] retire warning: {exc}", file=sys.stderr)
    app = sw_app = None
    if on_before_wait is not None: on_before_wait()
    gc.collect()
    wait_process_exit(pid, int(wait_secs * 1000))
    if is_owned_process(pid, ct, sw_exe): terminate_process(pid)
    remove_pid_record(cad_dir, pid, ct)

def connect(config: dict[str, Any], cad_dir: str | Path | None = None, warnings: list[str] | None = None, on_before_wait: Callable[[], None] | None = None) -> tuple[Any, dict[str, Any]]:
    cdir, sw_exe = _paths(config, cad_dir)
    if not os.path.isfile(sw_exe): raise FileNotFoundError(f"SolidWorks executable not found: {sw_exe}")
    timeout_secs, recycle_gb, runs_dir = float(config.get("sw_connect_timeout_secs", 180)), float(config.get("sw_memory_recycle_gb", 3.5)), config.get("_runs_dir")
    pid, ct, started_new = None, None, False
    if (rec := read_pid_record(cdir)) is not None:
        cpid, cct = rec
        if is_owned_process(cpid, cct, sw_exe):
            if (mem := get_process_memory_gb(cpid)) is not None and mem > recycle_gb:
                msg = f"Dedicated SolidWorks PID {cpid} memory {mem:.2f} GB > {recycle_gb} GB; recycling"
                print(f"[sw_kit.session] {msg}", file=sys.stderr)
                if warnings is not None: warnings.append(msg)
                _retire_owned(None, cpid, cct, sw_exe, cdir, runs_dir, on_before_wait=on_before_wait)
            else: pid, ct = cpid, cct
        else: remove_pid_record(cdir, cpid, cct)
    if pid is None:
        if (adapters := active_macless_ip_adapters()):
            w = f"Active macless Layer-3 TUN adapters detected [{', '.join(adapters)}]: SolidWorks WMI startup query may leak ~150 MB/s"
            print(f"[sw_kit.session] WARNING: {w}", file=sys.stderr)
            if warnings is not None: warnings.append(w)
        proc = subprocess.Popen([sw_exe], creationflags=_DETACHED, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        pid, ct = int(proc.pid), get_process_creation_time(int(proc.pid))
        if ct is None or not is_owned_process(pid, ct, sw_exe): raise RuntimeError(f"Launched SLDWORKS.exe PID {pid} failed identity verification")
        write_pid_record(cdir, pid, ct); started_new = True
        print(f"[sw_kit.session] Launched dedicated SolidWorks PID {pid}", file=sys.stderr)
    sw_app, deadline = None, time.monotonic() + timeout_secs
    try:
        while time.monotonic() < deadline:
            if not is_owned_process(pid, ct, sw_exe): raise RuntimeError(f"Dedicated SolidWorks PID {pid} exited during startup")
            with suppress(Exception): sw_app = find_sw_in_rot(pid)
            if sw_app is not None: break
            time.sleep(0.1)
        if sw_app is None: raise TimeoutError(f"Timed out waiting for SolidWorks_PID_{pid} in ROT ({timeout_secs}s)")
        if (actual_pid := int(com_safe.get_val(sw_app, "GetProcessID"))) != pid or not is_owned_process(pid, ct, sw_exe):
            raise RuntimeError(f"ROT COM GetProcessID={actual_pid} mismatch with owned PID={pid}")
        sw_app.Visible = True
        rev_str, sw_year, prog_id = None, config.get("_sw_year"), config.get("_sw_prog_id")
        with suppress(Exception):
            rev_str = str(com_safe.get_val(sw_app, "RevisionNumber") or "").strip() or None
            if (parsed := compat.parse_revision_number(rev_str)):
                sw_year, prog_id = parsed[3], compat.prog_id_for_year(parsed[3])
        if sw_year is not None and not compat.is_supported_year(sw_year):
            w = f"Connected SolidWorks {sw_year} ({rev_str}) is outside tested range {compat.MIN_SUPPORTED_YEAR}-{compat.MAX_SUPPORTED_YEAR}"
            if warnings is not None: warnings.append(w)
        restore_export_prefs(sw_app, cdir)
        restore_dxf_prefs(sw_app, cdir)
        restore_img_prefs(sw_app, cdir)
        backup_and_disable_dim_pref(sw_app, cdir)
        backup_and_disable_anim_prefs(sw_app, cdir)
        return sw_app, _info("start", cdir, f"Connected to dedicated SolidWorks {sw_year or ''} PID {pid}".replace("  ", " "), running=True, owned=True, pid=pid, creation_filetime=str(ct), memory_gb=get_process_memory_gb(pid), rot_connected=True, prefs_restored=False, started_new=started_new, sw_year=sw_year, revision=rev_str, prog_id=prog_id)
    except Exception:
        if started_new and pid is not None and ct is not None:
            with suppress(Exception): _retire_owned(sw_app, pid, ct, sw_exe, cdir, runs_dir, wait_secs=15.0, on_before_wait=on_before_wait)
        raise

def status(config: dict[str, Any], cad_dir: str | Path | None = None, rot_connected_override: bool | None = None) -> dict[str, Any]:
    cdir, sw_exe = _paths(config, cad_dir)
    if (rec := read_pid_record(cdir)) is None: return _info("status", cdir, "No dedicated SolidWorks session recorded")
    pid, ct = rec
    if not is_owned_process(pid, ct, sw_exe):
        remove_pid_record(cdir, pid, ct); return _info("status", cdir, f"Stale PID record {pid} cleared (process no longer owned/alive)")
    rot_ok = rot_connected_override if rot_connected_override is not None else False
    if rot_connected_override is None:
        with suppress(Exception): rot_ok = find_sw_in_rot(pid) is not None
    return _info("status", cdir, f"Dedicated SolidWorks PID {pid} running", running=True, owned=True, pid=pid, creation_filetime=str(ct), memory_gb=get_process_memory_gb(pid), rot_connected=rot_ok)

def shutdown(config: dict[str, Any], cad_dir: str | Path | None = None, sw_app: Any = None, on_before_wait: Callable[[], None] | None = None) -> dict[str, Any]:
    cdir, sw_exe = _paths(config, cad_dir)
    if (rec := read_pid_record(cdir)) is None:
        if on_before_wait is not None: on_before_wait()
        return _info("shutdown", cdir, "No dedicated SolidWorks session to shut down")
    pid, ct = rec
    if not is_owned_process(pid, ct, sw_exe):
        remove_pid_record(cdir, pid, ct)
        if on_before_wait is not None: on_before_wait()
        return _info("shutdown", cdir, f"PID {pid} was not owned/alive; cleared stale record without touching external processes")
    _retire_owned(sw_app, pid, ct, sw_exe, cdir, config.get("_runs_dir"), wait_secs=60.0, on_before_wait=on_before_wait)
    return _info("shutdown", cdir, f"Dedicated SolidWorks PID {pid} shut down cleanly", pid=pid, creation_filetime=str(ct))

def recycle(config: dict[str, Any], cad_dir: str | Path | None = None, warnings: list[str] | None = None, sw_app: Any = None, on_before_wait: Callable[[], None] | None = None) -> dict[str, Any]:
    shutdown(config, cad_dir=cad_dir, sw_app=sw_app, on_before_wait=on_before_wait)
    _, info = connect(config, cad_dir=cad_dir, warnings=warnings, on_before_wait=on_before_wait)
    info.update(action="recycle", message=f"Recycled dedicated SolidWorks session (PID {info['pid']})")
    return info
