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
    "swAlwaysUseDefaultTemplates": ("SW_PREF_TOGGLE_ALWAYS_USE_DEFAULT_TEMPLATES", 111),
    "swMultiCAD_Enable3DInterconnect": ("SW_PREF_TOGGLE_ENABLE_3D_INTERCONNECT", 691),
    "swUnitsLinear": ("SW_PREF_INT_UNITS_LINEAR", 47),
    "swStepAP": ("SW_PREF_INT_STEP_AP", 75),
    "swMateAnimationSpeed": ("SW_PREF_DBL_MATE_ANIM_SPEED", 37),
    "swViewAnimationSpeed": ("SW_PREF_DBL_VIEW_ANIM_SPEED", 38),
    "swViewTransitionHideShowComponent": ("SW_PREF_DBL_VIEW_TRANS_HIDE_SHOW", 87),
    "swViewTransitionIsolate": ("SW_PREF_DBL_VIEW_TRANS_ISOLATE", 88),
    "swFileLocationsDocumentTemplates": ("SW_PREF_STR_DOC_TEMPLATES", 6),
    "swFileLocationsSheetFormat": ("SW_PREF_STR_SHEET_FORMATS", 7),
    "swDefaultTemplatePart": ("SW_PREF_STR_DEFAULT_TEMPLATE_PART", 8),
    "swDefaultTemplateAssembly": ("SW_PREF_STR_DEFAULT_TEMPLATE_ASSEMBLY", 9),
    "swDefaultTemplateDrawing": ("SW_PREF_STR_DEFAULT_TEMPLATE_DRAWING", 10),
    "swFileLocationsBOMTemplates": ("SW_PREF_STR_BOM_TEMPLATES", 22),
    "swDxfVersion": ("SW_PREF_INT_DXF_VERSION", 0),
    "swDxfOutputFonts": ("SW_PREF_INT_DXF_OUTPUT_FONTS", 1),
    "swDxfOutputLineStyles": ("SW_PREF_INT_DXF_OUTPUT_LINESTYLES", 135),
    "swDxfOutputNoScale": ("SW_PREF_INT_DXF_OUTPUT_NO_SCALE", 136),
    "swDxfMultiSheetOption": ("SW_PREF_INT_DXF_MULTI_SHEET_OPTION", 253),
    "swDxfOutputScaleFactor": ("SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR", 79),
    "swDxfMapping": ("SW_PREF_TOGGLE_DXF_MAPPING", 8),
    "swDXFDontShowMap": ("SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP", 21),
    "swTiffScreenOrPrintCapture": ("SW_PREF_INT_TIFF_SCREEN_OR_PRINT", 6),
    "swTiffImageType": ("SW_PREF_INT_TIFF_IMAGE_TYPE", 7),
    "swTiffPrintDPI": ("SW_PREF_INT_TIFF_PRINT_DPI", 9),
    "swTiffImageRGB": ("SW_TIFF_IMAGE_RGB", 1),
    "swTiffPrintScaleToFit": ("SW_PREF_TOGGLE_TIFF_SCALE_TO_FIT", 28),
    "swTiffPrintAllSheets": ("SW_PREF_TOGGLE_TIFF_ALL_SHEETS", 405),
    "swTiffPrintUseSheetSize": ("SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE", 406),
    "swDimensionTextPrefix": ("SW_DIM_TEXT_PREFIX", 1),
    "swDxfActiveSheetOnly": ("SW_DXF_ACTIVE_SHEET_ONLY", 0),
    "swDxfSeparateSheets": ("SW_DXF_SEPARATE_SHEETS", 1),
    "swDxfMultiSheet": ("SW_DXF_MULTI_SHEET", 2),
    "swDxfFormat_R2013": ("SW_DXF_FORMAT_R2013", 7),
    "swExportPdfData": ("SW_EXPORT_PDF_DATA", 1),
    "swExportData_ExportAllSheets": ("SW_EXPORT_SHEETS_ALL", 1),
    "swExportData_ExportCurrentSheet": ("SW_EXPORT_SHEETS_CURRENT", 2),
    "swDrawingProjectionType": ("SW_PREF_INT_DRAWING_PROJECTION_TYPE", 79),
    "swDrawing1stAngleProjection": ("SW_FIRST_ANGLE_PROJECTION", 1),
    "swDrawing3rdAngleProjection": ("SW_THIRD_ANGLE_PROJECTION", 2),
    "swDwgPaperA4size": ("SW_PAPER_A4", 6),
    "swDwgPaperA4sizeVertical": ("SW_PAPER_A4_VERTICAL", 7),
    "swDwgPaperA3size": ("SW_PAPER_A3", 8),
    "swDwgPaperA2size": ("SW_PAPER_A2", 9),
    "swDwgPaperA1size": ("SW_PAPER_A1", 10),
    "swDwgPaperA0size": ("SW_PAPER_A0", 11),
    "swDwgPapersUserDefined": ("SW_PAPER_USER_DEFINED", 12),
    "swDwgTemplateCustom": ("SW_TEMPLATE_CUSTOM", 12),
    "swDwgTemplateNone": ("SW_TEMPLATE_NONE", 13),
    "swWIREFRAME": ("SW_DISPLAY_WIREFRAME", 0),
    "swHIDDEN_GREYED": ("SW_DISPLAY_HIDDEN_GREYED", 1),
    "swHIDDEN": ("SW_DISPLAY_HIDDEN", 2),
    "swSHADED": ("SW_DISPLAY_SHADED", 3),
    "swSHADED_EDGES": ("SW_DISPLAY_SHADED_EDGES", 7),
    "swImportModelItemsFromEntireModel": ("SW_IMPORT_ITEMS_ENTIRE_MODEL", 0),
    "swInsertDimensions": ("SW_INSERT_DIMENSIONS", 8),
    "swInsertDimensionsMarkedForDrawing": ("SW_INSERT_DIMS_MARKED", 32768),
    "swInsertDimensionsNotMarkedForDrawing": ("SW_INSERT_DIMS_UNMARKED", 524288),
    "swInsertholeCallout": ("SW_INSERT_HOLE_CALLOUT", 1048576),
    "swAutoInsertCenterMarkType_Hole": ("SW_CENTERMARK_HOLE", 1),
    "swAutoInsertCenterMarkType_Fillets": ("SW_CENTERMARK_FILLETS", 2),
    "swAutoInsertCenterMarkType_Slots": ("SW_CENTERMARK_SLOTS", 4),
    "swCenterMark_ShowLinearConnectLines": ("SW_CENTERMARK_LINEAR_LINES", 1),
    "swCenterMark_ShowCircularConnectLines": ("SW_CENTERMARK_CIRCULAR_LINES", 2),
    "swBOMConfigurationAnchor_TopLeft": ("SW_BOM_ANCHOR_TOP_LEFT", 1),
    "swBOMConfigurationAnchor_TopRight": ("SW_BOM_ANCHOR_TOP_RIGHT", 2),
    "swBOMConfigurationAnchor_BottomLeft": ("SW_BOM_ANCHOR_BOTTOM_LEFT", 3),
    "swBOMConfigurationAnchor_BottomRight": ("SW_BOM_ANCHOR_BOTTOM_RIGHT", 4),
    "swBomType_PartsOnly": ("SW_BOM_TYPE_PARTS_ONLY", 1),
    "swBomType_TopLevelOnly": ("SW_BOM_TYPE_TOP_LEVEL_ONLY", 2),
    "swBomType_Indented": ("SW_BOM_TYPE_INDENTED", 3),
    "swIndentedBOMNotSet": ("SW_INDENTED_BOM_NOT_SET", 3),
    "swTableAnnotation_BillOfMaterials": ("SW_TABLE_TYPE_BOM", 2),
    "swDetailingBalloonLayout_Square": ("SW_BALLOON_LAYOUT_SQUARE", 1),
    "swDetailingBalloonLayout_Circle": ("SW_BALLOON_LAYOUT_CIRCLE", 2),
    "swDetailingBalloonLayout_Top": ("SW_BALLOON_LAYOUT_TOP", 3),
    "swDetailingBalloonLayout_Bottom": ("SW_BALLOON_LAYOUT_BOTTOM", 4),
    "swDetailingBalloonLayout_Right": ("SW_BALLOON_LAYOUT_RIGHT", 5),
    "swDetailingBalloonLayout_Left": ("SW_BALLOON_LAYOUT_LEFT", 6),
    "swBS_Circular": ("SW_BALLOON_STYLE_CIRCULAR", 1),
    "swBF_2Chars": ("SW_BALLOON_FIT_2CHARS", 2),
    "swBalloonTextItemNumber": ("SW_BALLOON_TEXT_ITEM_NUMBER", 1),
    "swBalloonTextQuantity": ("SW_BALLOON_TEXT_QUANTITY", 2),
    "swViewEntityType_Edge": ("SW_VIEW_ENTITY_EDGE", 1),
    "swViewEntityType_Vertex": ("SW_VIEW_ENTITY_VERTEX", 2),
    "swViewEntityType_Face": ("SW_VIEW_ENTITY_FACE", 3),
    "swViewEntityType_SilhouetteEdge": ("SW_VIEW_ENTITY_SILHOUETTE_EDGE", 4),
    "swCreateSectionView_NotAligned": ("SW_SECTION_NOT_ALIGNED", 1),
    "swCreateSectionView_OffsetSection": ("SW_SECTION_OFFSET", 2),
    "swCreateSectionView_ChangeDirection": ("SW_SECTION_CHANGE_DIR", 4),
    "swCreateSectionView_ScaleWithModel": ("SW_SECTION_SCALE_WITH_MODEL", 8),
    "swNO_LEADER": ("SW_LEADER_NONE", 0),
    "swSTRAIGHT": ("SW_LEADER_STRAIGHT", 1),
    "swBENT": ("SW_LEADER_BENT", 2),
    "swTextJustificationLeft": ("SW_TEXT_JUSTIFY_LEFT", 1),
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
        com_safe_mod.SW_PREF_INT_DXF_OUTPUT_1TO1_SCALE = int(com_safe_mod.SW_PREF_INT_DXF_OUTPUT_NO_SCALE)
    return applied


def read_registry_templates(year: int | None) -> dict[str, str | None]:
    """Read default Part/Assembly/Drawing template paths from HKCU SOLIDWORKS <year> Document Templates."""
    out: dict[str, str | None] = {"part_template": None, "assembly_template": None, "drawing_template": None}
    if year is None: return out
    with suppress(Exception):
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\SolidWorks\SOLIDWORKS {int(year)}\Document Templates") as k:
            for names, key in (
                (("Default Part template",), "part_template"),
                (("Default Assy template", "Default Assembly template"), "assembly_template"),
                (("Default Drawing template", "Default Draw template"), "drawing_template"),
            ):
                for rn in names:
                    with suppress(OSError):
                        if (val := str(winreg.QueryValueEx(k, rn)[0]).strip()): out[key] = val; break
    return out


def _sw_year_and_dirs(sw_app: Any, year: int | None = None, sw_dir: str | Path | None = None) -> tuple[int | None, list[Path], list[Path]]:
    from . import com_safe
    if year is None and sw_app is not None:
        with suppress(Exception):
            if (parsed := parse_revision_number(com_safe.get_val(sw_app, "RevisionNumber"))): year = parsed[3]
    prog_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    yrs = ([year] if year else []) + [y for y in reversed(SUPPORTED_YEARS) if y != year]
    tpl_roots: list[Path] = []
    lang_roots: list[Path] = []
    if sw_app is not None:
        with suppress(Exception):
            raw_tpl = str(com_safe.call_method(sw_app, "GetUserPreferenceStringValue", com_safe.SW_PREF_STR_DOC_TEMPLATES) or "")
            for part_dir in raw_tpl.split(";"):
                if (s := part_dir.strip()): tpl_roots.append(Path(s))
    if sw_dir:
        sw_p = Path(sw_dir)
        tpl_roots.extend((sw_p / "templates", sw_p / "data" / "templates"))
        lang_roots.append(sw_p / "lang")
    for pd_sub in ("SOLIDWORKS", "SolidWorks"):
        for yr in yrs:
            base = prog_data / pd_sub / f"SOLIDWORKS {yr}"
            tpl_roots.append(base / "templates")
            lang_roots.append(base / "lang")
    if sw_app is not None:
        with suppress(Exception):
            exe = Path(str(com_safe.get_val(sw_app, "GetExecutablePath")))
            exe_dir = exe.parent if exe.suffix.lower() == ".exe" else exe
            tpl_roots.extend((exe_dir / "templates", exe_dir / "data" / "templates"))
            lang_roots.append(exe_dir / "lang")
    if not sw_dir:
        for inst in discover_installations():
            if inst.get("dir"):
                ip = Path(inst["dir"])
                tpl_roots.extend((ip / "templates", ip / "data" / "templates"))
                lang_roots.append(ip / "lang")

    def _dedup(paths: list[Path]) -> list[Path]:
        seen: set[str] = set()
        out: list[Path] = []
        for p in paths:
            if p.is_dir():
                k = os.path.normcase(str(p.resolve()))
                if k not in seen: seen.add(k); out.append(p)
        return out

    return year, _dedup(tpl_roots), _dedup(lang_roots)


def resolve_default_template(sw_app: Any, kind: str, year: int | None = None, sw_dir: str | Path | None = None) -> str:
    """Resolve a valid .prtdot / .asmdot / .drwdot template across SolidWorks 2021-2026 even on fresh installs."""
    from . import com_safe
    k_low = kind.strip().lower()
    if k_low == "part":
        pref_key, ext, reg_key = com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_PART, ".prtdot", "part_template"
    elif k_low in ("assembly", "asm"):
        pref_key, ext, reg_key = com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_ASSEMBLY, ".asmdot", "assembly_template"
    elif k_low in ("drawing", "drw"):
        pref_key, ext, reg_key = com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_DRAWING, ".drwdot", "drawing_template"
    else:
        raise ValueError(f"Unsupported template kind {kind!r}; expected 'part', 'assembly', or 'drawing'")
    pref_tpl = ""
    if sw_app is not None:
        with suppress(Exception):
            pref_tpl = str(com_safe.call_method(sw_app, "GetUserPreferenceStringValue", pref_key) or "").strip()
    if pref_tpl and os.path.isfile(pref_tpl):
        return pref_tpl
    year, tpl_roots, lang_roots = _sw_year_and_dirs(sw_app, year=year, sw_dir=sw_dir)
    reg_tpls = read_registry_templates(year)
    if (rt := reg_tpls.get(reg_key)) and os.path.isfile(rt):
        return rt
    for root in (*tpl_roots, *lang_roots):
        hits = sorted(
            root.rglob(f"*{ext}"),
            key=lambda p: ("port" in p.stem.lower() or (ext == ".drwdot" and p.stem.lower().endswith("p")), p.name.lower()),
        )
        if hits: return str(hits[0].resolve())
    if pref_tpl:
        return pref_tpl
    raise RuntimeError(f"Could not locate a valid SolidWorks {kind} template (*{ext}) for SW {year or '2021-2026'}")


def _iter_lang_dirs(lang_roots: list[Path], prefer_zh: bool) -> list[Path]:
    pref_order = ("chinese-simplified", "english") if prefer_zh else ("english", "chinese-simplified")
    ordered: list[Path] = []
    seen: set[str] = set()
    for target in (*pref_order, None):
        for lr in lang_roots:
            for sub in sorted(lr.iterdir()):
                if not sub.is_dir(): continue
                if target is not None and sub.name.lower() != target: continue
                k = os.path.normcase(str(sub.resolve()))
                if k not in seen: seen.add(k); ordered.append(sub)
    return ordered


def resolve_drawing_template_and_format(
    sw_app: Any,
    sheet_size: str = "A3",
    standard: str = "gb",
    custom_template: str | Path | None = None,
    year: int | None = None,
    sw_dir: str | Path | None = None,
) -> tuple[str, str | None]:
    """Resolve (.drwdot template, .slddrt sheet format) matching requested sheet size (A4..A0) and standard (gb/iso/ansi)."""
    sz = str(sheet_size or "A3").strip().upper()
    if sz == "AUTO" or sz not in ("A4", "A3", "A2", "A1", "A0"): sz = "A3"
    sz_low = sz.lower()
    std = str(standard or "gb").strip().lower()
    if custom_template:
        cp = Path(custom_template).resolve()
        if not cp.is_file(): raise FileNotFoundError(f"Custom drawing template/format not found: {cp}")
        if cp.suffix.lower() == ".drwdot": return str(cp), None
        if cp.suffix.lower() == ".slddrt":
            return resolve_default_template(sw_app, "drawing", year=year, sw_dir=sw_dir), str(cp)
        raise ValueError(f"Custom drawing template must end with .drwdot or .slddrt, got {cp.name!r}")

    year, tpl_roots, lang_roots = _sw_year_and_dirs(sw_app, year=year, sw_dir=sw_dir)
    drwdot: str | None = None
    for root in tpl_roots:
        for cand_name in (f"{std}_{sz_low}.drwdot", f"gb_{sz_low}.drwdot" if std == "gb" else ""):
            if cand_name and (cand := root / cand_name).is_file():
                drwdot = str(cand.resolve()); break
        if drwdot: break
    if not drwdot:
        drwdot = resolve_default_template(sw_app, "drawing", year=year, sw_dir=sw_dir)

    from . import com_safe
    std_cands = {
        "gb": (
            f"{sz_low} - gb.slddrt", f"gb_{sz_low}.slddrt", f"{sz_low} - iso.slddrt",
            f"{sz_low} - din.slddrt", f"{sz_low} - landscape.slddrt", f"{sz_low} - ansi.slddrt",
            f"{sz_low} - bsi.slddrt", f"{sz_low} - jis.slddrt",
        ),
        "iso": (
            f"{sz_low} - iso.slddrt", f"{sz_low} - din.slddrt", f"{sz_low} - bsi.slddrt",
            f"{sz_low} - gb.slddrt", f"{sz_low} - landscape.slddrt", f"{sz_low} - ansi.slddrt",
            f"{sz_low} - jis.slddrt",
        ),
        "ansi": (
            f"{sz_low} - ansi.slddrt", f"{sz_low} - landscape.slddrt", f"{sz_low} - iso.slddrt",
            f"{sz_low} - din.slddrt", f"{sz_low} - bsi.slddrt", f"{sz_low} - gb.slddrt",
            f"{sz_low} - jis.slddrt",
        ),
    }.get(std, (f"{sz_low} - gb.slddrt", f"{sz_low} - iso.slddrt", f"{sz_low} - landscape.slddrt", f"{sz_low} - ansi.slddrt"))

    sf_dirs: list[Path] = []
    if sw_app is not None:
        with suppress(Exception):
            raw_sf = str(com_safe.call_method(sw_app, "GetUserPreferenceStringValue", com_safe.SW_PREF_STR_SHEET_FORMATS) or "")
            for part_dir in raw_sf.split(";"):
                if (s := part_dir.strip()) and (p := Path(s)).is_dir(): sf_dirs.append(p)
    for ldir in _iter_lang_dirs(lang_roots, prefer_zh=(std == "gb")):
        if (sfd := ldir / "sheetformat").is_dir(): sf_dirs.append(sfd)

    slddrt: str | None = None
    for cand_name in std_cands:
        for sf_dir in sf_dirs:
            sf = sf_dir / cand_name
            if sf.is_file():
                slddrt = str(sf.resolve()); break
        if slddrt: break
    if not slddrt:
        for sf_dir in sf_dirs:
            hits = [p for p in sorted(sf_dir.glob(f"{sz_low}*.slddrt")) if "port" not in p.stem.lower() and not p.stem.lower().startswith(f"{sz_low}p")]
            if hits: slddrt = str(hits[0].resolve()); break
    return drwdot, slddrt


def resolve_bom_template(
    sw_app: Any,
    standard: str = "gb",
    year: int | None = None,
    sw_dir: str | Path | None = None,
) -> str:
    """Resolve a SolidWorks .sldbomtbt BOM table template (preferring gb-bom-material.sldbomtbt for GB, falling back to English bom-standard.sldbomtbt)."""
    from . import com_safe
    std = str(standard or "gb").strip().lower()
    cand_names = (
        ("gb-bom-material.sldbomtbt", "bom-standard.sldbomtbt", "bom-material.sldbomtbt", "bom-all.sldbomtbt")
        if std == "gb"
        else ("bom-standard.sldbomtbt", "bom-material.sldbomtbt", "bom-all.sldbomtbt", "gb-bom-material.sldbomtbt")
    )
    search_dirs: list[Path] = []
    if sw_app is not None:
        with suppress(Exception):
            raw = str(com_safe.call_method(sw_app, "GetUserPreferenceStringValue", com_safe.SW_PREF_STR_BOM_TEMPLATES) or "")
            for part_dir in raw.split(";"):
                if (s := part_dir.strip()) and (p := Path(s)).is_dir(): search_dirs.append(p)
    _, tpl_roots, lang_roots = _sw_year_and_dirs(sw_app, year=year, sw_dir=sw_dir)
    search_dirs.extend(_iter_lang_dirs(lang_roots, prefer_zh=(std == "gb")))
    search_dirs.extend(tpl_roots)
    for cname in cand_names:
        for sdir in search_dirs:
            cand = sdir / cname
            if cand.is_file(): return str(cand.resolve())
    for sdir in search_dirs:
        hits = sorted(sdir.glob("*.sldbomtbt"))
        if hits: return str(hits[0].resolve())
    raise RuntimeError(f"Could not locate a SolidWorks BOM template (*.sldbomtbt) for standard={std!r}")
