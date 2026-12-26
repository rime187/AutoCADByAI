"""SolidWorks 2021-2026 version matrix, Windows registry discovery, swconst.tlb dynamic enum loader, and template resolution."""
from __future__ import annotations

import ctypes, os, re, shlex
from contextlib import suppress
from ctypes import wintypes
from pathlib import Path
from typing import Any

# Official SolidWorks release mapping (RevisionNumber major = Year - 1992)
MIN_SUPPORTED_YEAR, MAX_SUPPORTED_YEAR = 2021, 2026
SUPPORTED_YEARS: tuple[int, ...] = (2021, 2022, 2023, 2024, 2025, 2026)
VERSION_CATALOG: dict[int, dict[str, Any]] = {
    yr: {"year": yr, "major_rev": yr - 1992, "prog_id": f"SldWorks.Application.{yr - 1992}", "reg_name": f"SOLIDWORKS {yr}"}
    for yr in SUPPORTED_YEARS
}

# Verified static fallbacks (overridden dynamically at runtime from the installed version's swconst.tlb)
TLB_ENUM_BINDINGS: dict[str, tuple[str, int]] = {
    "swDocPART": ("SW_DOC_PART", 1),
    "swDocASSEMBLY": ("SW_DOC_ASSEMBLY", 2),
    "swDocDRAWING": ("SW_DOC_DRAWING", 3),
    "swOpenDocOptions_Silent": ("SW_OPEN_SILENT", 1),
    "swOpenDocOptions_ReadOnly": ("SW_OPEN_READONLY", 2),
    "swOpenDocOptions_OverrideDefaultLoadLightweight": ("SW_OPEN_OVERRIDE_LIGHTWEIGHT", 64),
    "swSaveAsCurrentVersion": ("SW_SAVE_CURRENT_VERSION", 0),
    "swSaveAsOptions_Silent": ("SW_SAVE_OPT_SILENT", 1),
    "swSaveAsOptions_Copy": ("SW_SAVE_OPT_COPY", 2),
    "swRebuildOnActivation_DontRebuild": ("SW_REBUILD_DONT_ON_ACTIVATION", 1),
    "swInputDimValOnCreate": ("SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE", 10),
    "swSTLComponentsIntoOneFile": ("SW_PREF_TOGGLE_STL_COMPONENTS_INTO_ONE_FILE", 72),
    "swStepExportFaceEdgeProps": ("SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS", 397),
    "swStepExportAppearances": ("SW_PREF_TOGGLE_STEP_EXPORT_APPEARANCES", 787),
    "swAutoNormalToSketchMode": ("SW_PREF_TOGGLE_AUTO_NORMAL_TO_SKETCH", 477),
    "swUnitsLinear": ("SW_PREF_INT_UNITS_LINEAR", 47),
    "swStepAP": ("SW_PREF_INT_STEP_AP", 75),
    "swMateAnimationSpeed": ("SW_PREF_DBL_MATE_ANIM_SPEED", 37),
    "swViewAnimationSpeed": ("SW_PREF_DBL_VIEW_ANIM_SPEED", 38),
    "swViewTransitionHideShowComponent": ("SW_PREF_DBL_VIEW_TRANS_HIDE_SHOW", 87),
    "swViewTransitionIsolate": ("SW_PREF_DBL_VIEW_TRANS_ISOLATE", 88),
    "swDefaultTemplatePart": ("SW_PREF_STR_DEFAULT_TEMPLATE_PART", 8),
    "swDefaultTemplateAssembly": ("SW_PREF_STR_DEFAULT_TEMPLATE_ASSEMBLY", 9),
    "swEndCondBlind": ("SW_END_COND_BLIND", 0),
    "swEndCondThroughAll": ("SW_END_COND_THROUGH_ALL", 1),
    "swEndCondMidPlane": ("SW_END_COND_MID_PLANE", 6),
    "swDimensionParamTypeDoubleLinear": ("SW_DIM_PARAM_LINEAR", 0),
    "swDimensionParamTypeDoubleAngular": ("SW_DIM_PARAM_ANGULAR", 1),
    "swDimensionParamTypeInteger": ("SW_DIM_PARAM_INTEGER", 2),
    "swAddMateError_NoError": ("SW_ADD_MATE_NO_ERROR", 1),
    "swFrontView": ("SW_VIEW_FRONT", 1),
    "swBackView": ("SW_VIEW_BACK", 2),
    "swLeftView": ("SW_VIEW_LEFT", 3),
    "swRightView": ("SW_VIEW_RIGHT", 4),
    "swTopView": ("SW_VIEW_TOP", 5),
    "swBottomView": ("SW_VIEW_BOTTOM", 6),
    "swIsometricView": ("SW_VIEW_ISO", 7),
}

_REV_RE = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?")
_TLB_CACHE: dict[str, dict[str, int]] = {}


def year_from_major_rev(major_rev: int) -> int: return int(major_rev) + 1992
def major_rev_from_year(year: int) -> int: return int(year) - 1992
def prog_id_for_year(year: int) -> str: return f"SldWorks.Application.{major_rev_from_year(year)}"
def is_supported_year(year: int | None) -> bool: return year is not None and MIN_SUPPORTED_YEAR <= int(year) <= MAX_SUPPORTED_YEAR
def supports_save_as_previous_version(year: int | None) -> bool: return year is not None and int(year) >= 2024
def valid_previous_save_years(year: int | None) -> list[int]: return [int(year) - 1, int(year) - 2] if supports_save_as_previous_version(year) else []


def parse_revision_number(rev_str: str | None) -> tuple[int, int, int, int] | None:
    """Parse ISldWorks::RevisionNumber (e.g. '31.5.0' -> (31, 5, 0, 2023))."""
    if not rev_str or not (m := _REV_RE.search(str(rev_str).strip())): return None
    maj, mn, sp = int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0)
    return (maj, mn, sp, year_from_major_rev(maj))


def parse_local_server_exe(raw: str | None) -> str | None:
    """Extract SLDWORKS.exe path from COM LocalServer32 string (handles quotes and /Embedding flags)."""
    if not raw: return None
    text = str(raw).strip()
    if text.startswith('"') and (end := text.find('"', 1)) > 1:
        cand = text[1:end].strip()
        return cand if cand.lower().endswith(".exe") else None
    idx = text.lower().find("sldworks.exe")
    if idx >= 0: return text[: idx + len("sldworks.exe")].strip().strip('"')
    with suppress(ValueError):
        if (parts := shlex.split(text, posix=False)):
            c = parts[0].strip('"')
            if c.lower().endswith(".exe"): return c
    return None


def read_exe_sw_version(sw_exe: str | Path) -> tuple[int | None, str | None]:
    """Read SolidWorks year and major.minor version directly from SLDWORKS.exe PE FileVersion."""
    exe = str(sw_exe)
    if not os.path.isfile(exe): return None, None
    with suppress(Exception):
        ver = ctypes.WinDLL("version", use_last_error=True)
        if not (size := ver.GetFileVersionInfoSizeW(exe, None)): return None, None
        buf, ptr, length = ctypes.create_string_buffer(size), ctypes.c_void_p(), wintypes.UINT(0)
        if not (ver.GetFileVersionInfoW(exe, 0, size, buf) and ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length))):
            return None, None
        class _FFI(ctypes.Structure):
            _fields_ = [("sig", wintypes.DWORD), ("struc", wintypes.DWORD), ("ms", wintypes.DWORD), ("ls", wintypes.DWORD)]
        ffi = _FFI.from_address(ptr.value)
        maj, mn, bld = (ffi.ms >> 16) & 0xFFFF, ffi.ms & 0xFFFF, (ffi.ls >> 16) & 0xFFFF
        if maj >= 20: return year_from_major_rev(maj), f"{maj}.{mn}.{bld}"
    return None, None


def _entry_from_exe(exe_path: str | Path, hint_year: int | None = None, source: str = "registry") -> dict[str, Any] | None:
    exe = Path(exe_path)
    if not exe.is_file(): return None
    sw_dir = exe.parent.resolve()
    pe_year, pe_ver = read_exe_sw_version(exe)
    year = pe_year or hint_year
    major = major_rev_from_year(year) if year is not None else None
    return {
        "year": year,
        "major_rev": major,
        "file_version": pe_ver,
        "prog_id": prog_id_for_year(year) if year is not None else "SldWorks.Application",
        "supported": is_supported_year(year),
        "dir": str(sw_dir),
        "exe": str((sw_dir / exe.name).resolve()),
        "swconst_tlb": str((sw_dir / "swconst.tlb").resolve()) if (sw_dir / "swconst.tlb").is_file() else None,
        "source": source,
    }


def discover_installations() -> list[dict[str, Any]]:
    """Discover installed SolidWorks 2021-2026 instances via Windows Registry + standard paths (newest first)."""
    found: dict[str, dict[str, Any]] = {}

    def _add(exe_path: str | Path | None, hint_year: int | None, source: str) -> None:
        if not exe_path: return
        item = _entry_from_exe(exe_path, hint_year=hint_year, source=source)
        if item is not None:
            key = os.path.normcase(item["dir"])
            if key not in found or (found[key]["year"] is None and item["year"] is not None):
                found[key] = item

    with suppress(ImportError):
        import winreg
        for year in reversed(SUPPORTED_YEARS):
            rev = major_rev_from_year(year)
            # 1. HKCR\SldWorks.Application.<rev>\CLSID -> LocalServer32
            with suppress(OSError):
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"SldWorks.Application.{rev}\CLSID") as k:
                    clsid = str(winreg.QueryValueEx(k, "")[0]).strip()
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32") as k:
                    _add(parse_local_server_exe(winreg.QueryValueEx(k, "")[0]), year, f"HKCR:SldWorks.Application.{rev}")
            # 2. HKLM\SOFTWARE\SolidWorks\SOLIDWORKS <year>\Setup [SolidWorks Folder]
            with suppress(OSError):
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\SolidWorks\SOLIDWORKS {year}\Setup") as k:
                    folder = str(winreg.QueryValueEx(k, "SolidWorks Folder")[0]).strip()
                    if folder: _add(Path(folder) / "SLDWORKS.exe", year, f"HKLM:SOLIDWORKS {year}")
        # 3. Default version-independent ProgID fallback
        with suppress(OSError):
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"SldWorks.Application\CLSID") as k:
                clsid = str(winreg.QueryValueEx(k, "")[0]).strip()
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32") as k:
                _add(parse_local_server_exe(winreg.QueryValueEx(k, "")[0]), None, "HKCR:SldWorks.Application")

    # 4. Standard filesystem fallback paths
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    cands: list[tuple[Path, int | None]] = [(pf / "SOLIDWORKS Corp" / "SOLIDWORKS" / "SLDWORKS.exe", None)]
    for year in reversed(SUPPORTED_YEARS):
        cands.extend([
            (pf / f"SOLIDWORKS{year}" / "SOLIDWORKS" / "SLDWORKS.exe", year),
            (pf / f"SOLIDWORKS {year}" / "SOLIDWORKS" / "SLDWORKS.exe", year),
            (pf / "SOLIDWORKS Corp" / f"SOLIDWORKS {year}" / "SLDWORKS.exe", year),
            (pf / "SOLIDWORKS Corp" / f"SOLIDWORKS{year}" / "SLDWORKS.exe", year),
        ])
    for exe, hy in cands:
        if exe.is_file(): _add(exe, hy, "filesystem")

    return sorted(found.values(), key=lambda x: (x["supported"], x["year"] or 0), reverse=True)


def parse_version_setting(val: Any) -> int | None:
    """Parse solidworks_version config ('auto'/None -> None; 2021..2026 or '2021'..'2026' -> int)."""
    if val is None: return None
    s = str(val).strip().lower()
    if not s or s == "auto": return None
    try: yr = int(s)
    except ValueError as exc: raise ValueError(f"Invalid solidworks_version={val!r}; expected 'auto' or 2021..2026") from exc
    if not is_supported_year(yr):
        raise ValueError(f"Unsupported solidworks_version={yr}; supported range is {MIN_SUPPORTED_YEAR}..{MAX_SUPPORTED_YEAR}")
    return yr


def resolve_solidworks_install(solidworks_dir: str | None = "auto", solidworks_version: Any = "auto") -> dict[str, Any]:
    """Resolve active SolidWorks 2021-2026 installation from explicit path, pinned year, or auto-discovery."""
    pinned_year = parse_version_setting(solidworks_version)
    raw_dir = str(solidworks_dir or "").strip()
    if raw_dir and raw_dir.lower() != "auto":
        sw_dir = Path(raw_dir)
        exe = sw_dir / "SLDWORKS.exe"
        item = _entry_from_exe(exe, hint_year=pinned_year, source="config")
        if item is not None:
            return item
        return {
            "year": pinned_year, "major_rev": major_rev_from_year(pinned_year) if pinned_year else None,
            "file_version": None, "prog_id": prog_id_for_year(pinned_year) if pinned_year else "SldWorks.Application",
            "supported": is_supported_year(pinned_year), "dir": str(sw_dir), "exe": str(exe),
            "swconst_tlb": str(sw_dir / "swconst.tlb") if (sw_dir / "swconst.tlb").is_file() else None, "source": "config",
        }
    installed = discover_installations()
    if pinned_year is not None:
        for item in installed:
            if item["year"] == pinned_year: return item
        avail = [i["year"] for i in installed if i["year"] is not None]
        raise FileNotFoundError(f"SolidWorks {pinned_year} not found on host (discovered versions: {avail})")
    for item in installed:
        if item["supported"]: return item
    if installed: return installed[0]
    raise FileNotFoundError(f"No SolidWorks {MIN_SUPPORTED_YEAR}-{MAX_SUPPORTED_YEAR} installation found via registry or standard paths")


def load_tlb_enums(sw_dir: str | Path | None) -> dict[str, int]:
    """Load exact enum integers for the installed SolidWorks 2021-2026 version from swconst.tlb."""
    if not sw_dir: return {}
    tlb_path = Path(sw_dir) / "swconst.tlb"
    key = os.path.normcase(str(tlb_path.resolve())) if tlb_path.is_file() else ""
    if not key: return {}
    if key in _TLB_CACHE: return _TLB_CACHE[key]
    resolved: dict[str, int] = {}
    with suppress(Exception):
        import pythoncom
        tlb = pythoncom.LoadTypeLib(key)
        wanted = set(TLB_ENUM_BINDINGS)
        for i in range(tlb.GetTypeInfoCount()):
            ti = tlb.GetTypeInfo(i)
            ta = ti.GetTypeAttr()
            if ta.typekind == pythoncom.TKIND_ENUM:
                for j in range(ta.cVars):
                    vd = ti.GetVarDesc(j)
                    name = ti.GetNames(vd.memid)[0]
                    if name in wanted: resolved[name] = int(vd.value)
            if len(resolved) == len(wanted): break
    _TLB_CACHE[key] = resolved
    return resolved


def apply_tlb_enums(com_safe_mod: Any, sw_dir: str | Path | None) -> int:
    """Apply swconst.tlb enum values onto sw_kit.com_safe constants for exact 2021-2026 alignment."""
    enums = load_tlb_enums(sw_dir)
    applied = 0
    for tlb_name, val in enums.items():
        if (binding := TLB_ENUM_BINDINGS.get(tlb_name)) is not None:
            setattr(com_safe_mod, binding[0], int(val))
            applied += 1
    if applied:
        com_safe_mod.SW_SAVE_OPT_SILENT_COPY = int(com_safe_mod.SW_SAVE_OPT_SILENT) | int(com_safe_mod.SW_SAVE_OPT_COPY)
    return applied


def read_registry_templates(year: int | None) -> dict[str, str | None]:
    """Read default Part/Assembly template paths from HKCU SOLIDWORKS <year> Document Templates."""
    out: dict[str, str | None] = {"part_template": None, "assembly_template": None}
    if year is None: return out
    with suppress(Exception):
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\SolidWorks\SOLIDWORKS {int(year)}\Document Templates") as k:
            for names, key in ((("Default Part template",), "part_template"), (("Default Assy template", "Default Assembly template"), "assembly_template")):
                for rn in names:
                    with suppress(OSError):
                        if (val := str(winreg.QueryValueEx(k, rn)[0]).strip()): out[key] = val; break
    return out


def resolve_default_template(sw_app: Any, kind: str, year: int | None = None, sw_dir: str | Path | None = None) -> str:
    """Resolve a valid .prtdot / .asmdot template across SolidWorks 2021-2026 even on fresh installs."""
    from . import com_safe
    is_part = kind.lower() == "part"
    pref_key = com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_PART if is_part else com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_ASSEMBLY
    ext = ".prtdot" if is_part else ".asmdot"
    pref_tpl = ""
    with suppress(Exception):
        pref_tpl = str(com_safe.call_method(sw_app, "GetUserPreferenceStringValue", pref_key) or "").strip()
    if pref_tpl and os.path.isfile(pref_tpl):
        return pref_tpl
    if year is None:
        with suppress(Exception):
            if (parsed := parse_revision_number(com_safe.get_val(sw_app, "RevisionNumber"))): year = parsed[3]
    reg_tpls = read_registry_templates(year)
    if (rt := reg_tpls["part_template" if is_part else "assembly_template"]) and os.path.isfile(rt):
        return rt
    roots: list[Path] = []
    prog_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    for yr in ([year] if year else []) + list(reversed(SUPPORTED_YEARS)):
        roots.append(prog_data / "SOLIDWORKS" / f"SOLIDWORKS {yr}" / "templates")
    if sw_dir: roots.append(Path(sw_dir) / "lang")
    with suppress(Exception):
        exe = Path(str(com_safe.get_val(sw_app, "GetExecutablePath")))
        roots.append((exe.parent if exe.suffix.lower() == ".exe" else exe) / "lang")
    for root in roots:
        if root.is_dir():
            hits = sorted(root.rglob(f"*{ext}"))
            if hits: return str(hits[0])
    if pref_tpl:
        return pref_tpl
    raise RuntimeError(f"Could not locate a valid SolidWorks {kind} template (*{ext}) for SW {year or '2021-2026'}")
