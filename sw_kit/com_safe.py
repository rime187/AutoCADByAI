"""Safe COM marshaling, apartment lifecycle, warm doc pooling, and SolidWorks 2021-2026 constants."""
from __future__ import annotations

import os
from collections import OrderedDict
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from typing import Any, Iterable, Iterator

import pythoncom, win32com.client, win32com.client.dynamic

MM = 0.001
SW_DOC_PART, SW_DOC_ASSEMBLY, SW_DOC_DRAWING = 1, 2, 3
SW_OPEN_SILENT, SW_OPEN_READONLY, SW_OPEN_OVERRIDE_LIGHTWEIGHT = 1, 2, 64
SW_SAVE_CURRENT_VERSION, SW_SAVE_OPT_SILENT, SW_SAVE_OPT_COPY, SW_SAVE_OPT_SILENT_COPY = 0, 1, 2, 3
SW_REBUILD_DONT_ON_ACTIVATION = 1
SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE, SW_PREF_TOGGLE_STL_COMPONENTS_INTO_ONE_FILE, SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS, SW_PREF_TOGGLE_STEP_EXPORT_APPEARANCES, SW_PREF_TOGGLE_AUTO_NORMAL_TO_SKETCH = 10, 72, 397, 787, 477
SW_PREF_TOGGLE_ALWAYS_USE_DEFAULT_TEMPLATES, SW_PREF_TOGGLE_ENABLE_3D_INTERCONNECT = 111, 691
SW_PREF_TOGGLE_DXF_MAPPING, SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP = 8, 21
SW_PREF_TOGGLE_TIFF_SCALE_TO_FIT, SW_PREF_TOGGLE_TIFF_ALL_SHEETS, SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE = 28, 405, 406
SW_PREF_INT_UNITS_LINEAR, SW_PREF_INT_STEP_AP = 47, 75
SW_PREF_INT_TIFF_SCREEN_OR_PRINT, SW_PREF_INT_TIFF_IMAGE_TYPE, SW_PREF_INT_TIFF_PRINT_DPI, SW_TIFF_IMAGE_RGB = 6, 7, 9, 1
SW_PREF_INT_DXF_VERSION, SW_PREF_INT_DXF_OUTPUT_FONTS, SW_PREF_INT_DXF_OUTPUT_LINESTYLES, SW_PREF_INT_DXF_OUTPUT_NO_SCALE, SW_PREF_INT_DXF_MULTI_SHEET_OPTION = 0, 1, 135, 136, 253
SW_PREF_INT_DXF_OUTPUT_1TO1_SCALE = SW_PREF_INT_DXF_OUTPUT_NO_SCALE
SW_PREF_INT_DRAWING_PROJECTION_TYPE = 79
SW_PREF_DBL_MATE_ANIM_SPEED, SW_PREF_DBL_VIEW_ANIM_SPEED, SW_PREF_DBL_VIEW_TRANS_HIDE_SHOW, SW_PREF_DBL_VIEW_TRANS_ISOLATE = 37, 38, 87, 88
SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR = 79
SW_PREF_STR_DOC_TEMPLATES, SW_PREF_STR_SHEET_FORMATS = 6, 7
SW_PREF_STR_DEFAULT_TEMPLATE_PART, SW_PREF_STR_DEFAULT_TEMPLATE_ASSEMBLY, SW_PREF_STR_DEFAULT_TEMPLATE_DRAWING, SW_PREF_STR_BOM_TEMPLATES, SW_LENGTH_UNIT_MM = 8, 9, 10, 22, 0
SW_END_COND_BLIND, SW_END_COND_THROUGH_ALL, SW_END_COND_MID_PLANE, SW_START_SKETCH_PLANE = 0, 1, 6, 0
SW_REF_PLANE_DISTANCE, SW_REF_PLANE_OPTION_FLIP = 8, 256
SW_BODY_SOLID, SW_IN_THIS_CONFIGURATION, SW_CUSTOM_INFO_TEXT, SW_CUSTOM_PROP_REPLACE = 0, 1, 30, 2
SW_DIM_PARAM_LINEAR, SW_DIM_PARAM_ANGULAR, SW_DIM_PARAM_INTEGER = 0, 1, 2
SW_SET_VALUE_IN_THIS_CONFIG, SW_SET_VALUE_SUCCESSFUL, SW_DIM_DRIVING = 1, 0, 2
SW_FILLET_PROPAGATE, SW_FILLET_UNIFORM_RADIUS, SW_FILLET_ATTACH_EDGES, SW_FILLET_KEEP_FEATURES = 1, 2, 64, 128
SW_CHAMFER_KEEP_FEATURE, SW_CHAMFER_TANGENT_PROPAGATION, SW_CHAMFER_ANGLE_DISTANCE = 2, 4, 1
(SW_MATE_COINCIDENT, SW_MATE_CONCENTRIC, SW_MATE_PERPENDICULAR, SW_MATE_PARALLEL, SW_MATE_TANGENT, SW_MATE_DISTANCE, SW_MATE_ANGLE, SW_MATE_GEAR, SW_MATE_LOCK) = (0, 1, 2, 3, 4, 5, 6, 10, 16)
SW_MATE_ALIGN_ALIGNED, SW_MATE_ALIGN_ANTI_ALIGNED, SW_MATE_ALIGN_CLOSEST, SW_ADD_MATE_NO_ERROR = 0, 1, 2, 1
SW_COMPONENT_HIDDEN, SW_COMPONENT_VISIBLE = 0, 1
SW_VIEW_FRONT, SW_VIEW_BACK, SW_VIEW_LEFT, SW_VIEW_RIGHT, SW_VIEW_TOP, SW_VIEW_BOTTOM, SW_VIEW_ISO = 1, 2, 3, 4, 5, 6, 7
SW_EXPORT_PDF_DATA, SW_EXPORT_SHEETS_ALL, SW_EXPORT_SHEETS_CURRENT = 1, 1, 2
SW_DXF_ACTIVE_SHEET_ONLY, SW_DXF_SEPARATE_SHEETS, SW_DXF_MULTI_SHEET, SW_DXF_FORMAT_R2013 = 0, 1, 2, 7
SW_FIRST_ANGLE_PROJECTION, SW_THIRD_ANGLE_PROJECTION = 1, 2
SW_PAPER_A4, SW_PAPER_A4_VERTICAL, SW_PAPER_A3, SW_PAPER_A2, SW_PAPER_A1, SW_PAPER_A0, SW_PAPER_USER_DEFINED = 6, 7, 8, 9, 10, 11, 12
SW_TEMPLATE_CUSTOM, SW_TEMPLATE_NONE = 12, 13
SW_DISPLAY_WIREFRAME, SW_DISPLAY_HIDDEN_GREYED, SW_DISPLAY_HIDDEN, SW_DISPLAY_SHADED, SW_DISPLAY_SHADED_EDGES = 0, 1, 2, 3, 7
SW_IMPORT_ITEMS_ENTIRE_MODEL = 0
SW_INSERT_DIMENSIONS, SW_INSERT_DIMS_MARKED, SW_INSERT_DIMS_UNMARKED, SW_INSERT_HOLE_CALLOUT = 8, 32768, 524288, 1048576
SW_CENTERMARK_HOLE, SW_CENTERMARK_FILLETS, SW_CENTERMARK_SLOTS = 1, 2, 4
SW_CENTERMARK_LINEAR_LINES, SW_CENTERMARK_CIRCULAR_LINES = 1, 2
SW_BOM_ANCHOR_TOP_LEFT, SW_BOM_ANCHOR_TOP_RIGHT, SW_BOM_ANCHOR_BOTTOM_LEFT, SW_BOM_ANCHOR_BOTTOM_RIGHT = 1, 2, 3, 4
SW_BOM_TYPE_PARTS_ONLY, SW_BOM_TYPE_TOP_LEVEL_ONLY, SW_BOM_TYPE_INDENTED, SW_INDENTED_BOM_NOT_SET = 1, 2, 3, 3
SW_TABLE_TYPE_BOM = 2
SW_BALLOON_LAYOUT_SQUARE, SW_BALLOON_LAYOUT_CIRCLE, SW_BALLOON_LAYOUT_TOP, SW_BALLOON_LAYOUT_BOTTOM, SW_BALLOON_LAYOUT_RIGHT, SW_BALLOON_LAYOUT_LEFT = 1, 2, 3, 4, 5, 6
SW_BALLOON_STYLE_CIRCULAR, SW_BALLOON_FIT_2CHARS, SW_BALLOON_TEXT_ITEM_NUMBER, SW_BALLOON_TEXT_QUANTITY = 1, 2, 1, 2
SW_VIEW_ENTITY_EDGE, SW_VIEW_ENTITY_VERTEX, SW_VIEW_ENTITY_FACE, SW_VIEW_ENTITY_SILHOUETTE_EDGE = 1, 2, 3, 4
SW_SECTION_NOT_ALIGNED, SW_SECTION_OFFSET, SW_SECTION_CHANGE_DIR, SW_SECTION_SCALE_WITH_MODEL = 1, 2, 4, 8
SW_LEADER_NONE, SW_LEADER_STRAIGHT, SW_LEADER_BENT, SW_TEXT_JUSTIFY_LEFT, SW_DIM_TEXT_PREFIX = 0, 1, 2, 1, 1

_EXT_TO_DOC = {".sldprt": SW_DOC_PART, ".sldasm": SW_DOC_ASSEMBLY, ".slddrw": SW_DOC_DRAWING}
_DISPATCH_TYPES = (win32com.client.dynamic.CDispatch, win32com.client.DispatchBaseClass)
_UI_FLAGS = (("FeatureManager", "EnableFeatureTree"), ("FeatureManager", "EnableFeatureTreeWindow"), ("ActiveView", "EnableGraphicsUpdate"))

@contextmanager
def com_session():
    pythoncom.CoInitialize()
    try: yield
    finally: pythoncom.CoUninitialize()

def byref_i4(val: int = 0) -> win32com.client.VARIANT: return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, int(val))
def byref_bool(val: bool = False) -> win32com.client.VARIANT: return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, bool(val))
def empty_dispatch() -> win32com.client.VARIANT: return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
def variant_r8_array(vals: Iterable[float]) -> win32com.client.VARIANT: return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(v) for v in vals])
def variant_bstr_array(vals: Iterable[str]) -> win32com.client.VARIANT: return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [str(v) for v in vals])
def to_list(val: Any) -> list[Any]:
    if val is None: return []
    if isinstance(val, (list, tuple)): return list(val)
    if isinstance(val, (str, bytes)): return [val]
    try: return list(val)
    except TypeError: return [val]
def flag_methods(obj: Any, *attrs: str) -> Any:
    if isinstance(obj, win32com.client.dynamic.CDispatch) or hasattr(type(obj), "_FlagAsMethod"):
        mf = getattr(getattr(obj, "_olerepr_", None), "mapFuncs", None)
        for a in attrs:
            if mf is None or a not in mf: obj._FlagAsMethod(a)
    return obj
def get_val(obj: Any, attr: str) -> Any:
    val = getattr(obj, attr)
    return val() if (not isinstance(val, _DISPATCH_TYPES) and callable(val)) else val
def call_method(obj: Any, attr: str, *args: Any) -> Any: flag_methods(obj, attr); return getattr(obj, attr)(*args)
def call_or_get(obj: Any, attr: str, *args: Any) -> Any: return get_val(obj, attr) if not args else call_method(obj, attr, *args)
def norm_path(path: str | os.PathLike[str]) -> str: return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))
def same_document(expected_path: str, expected_title: str, actual_path: str, actual_title: str) -> bool:
    return ((not actual_path) and expected_title == actual_title) if not expected_path else (bool(actual_path) and norm_path(expected_path) == norm_path(actual_path))
def is_doc_visible(doc: Any) -> bool:
    with suppress(Exception): return bool(get_val(doc, "Visible"))
    return True
def iter_features(doc: Any) -> Iterator[Any]:
    feat = get_val(doc, "FirstFeature")
    while feat is not None: yield feat; feat = get_val(feat, "GetNextFeature")
def feature_type(feat: Any) -> str:
    t2 = ""
    with suppress(Exception): t2 = get_val(feat, "GetTypeName2") or ""
    if t2 == "ICE":
        with suppress(Exception): return get_val(feat, "GetTypeName") or t2
    return t2
def set_props(doc: Any, props: dict[str, Any] | None) -> None:
    if not props: return
    cpm = get_val(doc, "Extension").CustomPropertyManager("")
    for k, v in props.items(): call_method(cpm, "Add3", str(k), SW_CUSTOM_INFO_TEXT, "" if v is None else str(v), SW_CUSTOM_PROP_REPLACE)

def activate_doc(sw_app: Any, doc: Any, expected_path: str | None = None) -> None:
    if doc is None: raise ValueError("Cannot activate None document")
    cur_path = get_val(doc, "GetPathName") or ""
    doc_path = expected_path or cur_path
    doc_title = get_val(doc, "GetTitle") or (Path(doc_path).name if doc_path else "")
    actual = get_val(sw_app, "ActiveDoc")
    if actual is not None and same_document(cur_path, doc_title, get_val(actual, "GetPathName") or "", get_val(actual, "GetTitle") or ""):
        return
    name, err = (doc_title or doc_path), byref_i4(0)
    active = call_method(sw_app, "ActivateDoc3", name, True, SW_REBUILD_DONT_ON_ACTIVATION, err)
    actual = get_val(sw_app, "ActiveDoc")
    if err.value != 0 or active is None or actual is None:
        raise RuntimeError(f"ActivateDoc3 failed err={err.value} for '{name}'")
    ap, at = get_val(actual, "GetPathName") or "", get_val(actual, "GetTitle") or ""
    if not same_document(cur_path, doc_title, ap, at):
        raise RuntimeError(f"Active document mismatch after ActivateDoc3: expected '{doc_path or doc_title}', got '{ap or at}'")

def open_doc(sw_app: Any, path: str | os.PathLike[str], doc_type: int | None = None, options: int = SW_OPEN_SILENT | SW_OPEN_READONLY | SW_OPEN_OVERRIDE_LIGHTWEIGHT, config: str = "") -> Any:
    abs_path = os.path.abspath(str(path))
    if not os.path.exists(abs_path): raise FileNotFoundError(f"Model file not found: {abs_path}")
    if doc_type is None and (doc_type := _EXT_TO_DOC.get(Path(abs_path).suffix.lower())) is None:
        raise ValueError(f"Unsupported SolidWorks extension: {Path(abs_path).suffix.lower()}")
    err, warn = byref_i4(0), byref_i4(0)
    doc = call_method(sw_app, "OpenDoc6", abs_path, int(doc_type), int(options), str(config), err, warn)
    if doc is None or err.value != 0: raise RuntimeError(f"OpenDoc6 failed err={err.value} warn={warn.value}: {abs_path}")
    return doc

def doc_volume_mm3(doc: Any) -> float:
    """Read solid volume (mm^3) using official SW 2021-2026 CreateMassProperty2 with CreateMassProperty fallback."""
    ext = get_val(doc, "Extension")
    with suppress(Exception):
        mp2 = call_method(ext, "CreateMassProperty2")
        if mp2 is not None:
            with suppress(Exception): mp2.UseSystemUnits = True
            v = float(get_val(mp2, "Volume")) / (MM ** 3)
            if v > 0.0: return v
    with suppress(Exception):
        mp = call_method(ext, "CreateMassProperty")
        if mp is not None: return float(get_val(mp, "Volume")) / (MM ** 3)
    return 0.0

def save_as(doc: Any, path: str | os.PathLike[str], version: int = SW_SAVE_CURRENT_VERSION, options: int = SW_SAVE_OPT_SILENT, export_data: Any = None, sw_app: Any = None, activate: bool = True, adv_options: Any = None) -> str:
    abs_path = os.path.abspath(str(path))
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    if _WARM_POOL is not None and sw_app is not None and Path(abs_path).suffix.lower() in (".sldprt", ".sldasm", ".slddrw"):
        _WARM_POOL.evict_for_save(sw_app, abs_path, doc)
    if sw_app is not None and activate and is_doc_visible(doc): activate_doc(sw_app, doc)
    ext, ed, adv = get_val(doc, "Extension"), (export_data if export_data is not None else empty_dispatch()), (adv_options if adv_options is not None else empty_dispatch())
    err, warn = byref_i4(0), byref_i4(0)
    try:
        ok = call_method(ext, "SaveAs3", abs_path, int(version), int(options), ed, adv, err, warn)
    except AttributeError:
        ok = call_method(ext, "SaveAs", abs_path, int(version), int(options), ed, err, warn)
    if not bool(ok) or err.value != 0: raise RuntimeError(f"SaveAs3 failed ok={ok} err={err.value} warn={warn.value} -> {abs_path}")
    if not os.path.exists(abs_path): raise RuntimeError(f"SaveAs3 reported success but output missing on disk: {abs_path}")
    return abs_path

def close_doc(sw_app: Any, doc: Any) -> None:
    if sw_app is None or doc is None: return
    title, path = "", ""
    with suppress(Exception): title = get_val(doc, "GetTitle") or ""
    with suppress(Exception): path = get_val(doc, "GetPathName") or ""
    for cand in dict.fromkeys(c for c in (title, Path(title).stem if title else "", Path(path).stem if path else "", Path(path).name if path else "", path) if c):
        with suppress(Exception): call_method(sw_app, "CloseDoc", cand)
        if not path: return
        try:
            if call_method(sw_app, "GetOpenDocumentByName", path) is None: return
        except Exception: return

def _file_stamp(abs_path: str) -> tuple[int, int] | None:
    try: st = os.stat(abs_path); return (int(st.st_mtime_ns), int(st.st_size))
    except OSError: return None

def ensure_graphics_on(doc: Any, sw_app: Any = None) -> None:
    if sw_app is not None:
        with suppress(Exception): sw_app.CommandInProgress = False
    if doc is not None:
        for oa, fa in _UI_FLAGS:
            with suppress(Exception):
                if (owner := get_val(doc, oa)) is not None: setattr(owner, fa, True)

@contextmanager
def doc_invisible(sw_app: Any, doc_type: int):
    toggled = False
    if sw_app is not None:
        with suppress(Exception): call_method(sw_app, "DocumentVisible", False, int(doc_type)); toggled = True
    try: yield toggled
    finally:
        if toggled:
            with suppress(Exception): call_method(sw_app, "DocumentVisible", True, int(doc_type))

@contextmanager
def fast_ui(sw_app: Any, doc: Any = None, suppress_graphics: bool = True):
    saved: list[tuple[Any, str, Any]] = []
    targets: list[tuple[Any, str, Any]] = [(sw_app, "CommandInProgress", True)] if sw_app is not None else []
    if doc is not None and suppress_graphics:
        for oa, fa in _UI_FLAGS:
            with suppress(Exception):
                if (owner := get_val(doc, oa)) is not None: targets.append((owner, fa, False))
    for obj, attr, val in targets:
        with suppress(Exception): prev = getattr(obj, attr); setattr(obj, attr, val); saved.append((obj, attr, prev))
    try: yield
    finally:
        for obj, attr, prev in reversed(saved):
            with suppress(Exception): setattr(obj, attr, prev)

class DocPool:
    """Bounded LRU cache of warm open SolidWorks docs tracking disk stamp & visibility."""
    def __init__(self, max_docs: int = 8) -> None:
        self.max_docs = max_docs
        self._entries: OrderedDict[str, tuple[Any, Any, tuple[int, int], bool, bool]] = OrderedDict()

    def _evict(self, key: str, sw_app: Any = None) -> None:
        if (e := self._entries.pop(key, None)) is not None: close_doc(sw_app or e[0], e[1])

    def _store(self, key: str, entry: tuple[Any, Any, tuple[int, int], bool, bool], sw_app: Any) -> None:
        self._entries[key] = entry
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_docs:
            _, (c_app, c_doc, *_) = self._entries.popitem(last=False)
            close_doc(sw_app or c_app, c_doc)

    def evict_assemblies(self, sw_app: Any = None) -> None:
        for k in [k for k in self._entries if k.endswith(".sldasm")]: self._evict(k, sw_app)

    def evict_drawings(self, sw_app: Any = None) -> None:
        for k in [k for k in self._entries if k.endswith(".slddrw")]: self._evict(k, sw_app)

    def evict_for_save(self, sw_app: Any, abs_path: str, current_doc: Any) -> None:
        key, cur = norm_path(abs_path), ""
        with suppress(Exception): cur = get_val(current_doc, "GetPathName") or ""
        if key.endswith(".sldprt"):
            self.evict_assemblies(sw_app)
            self.evict_drawings(sw_app)
        elif key.endswith(".sldasm"):
            self.evict_drawings(sw_app)
        if not (cur and norm_path(cur) == key):
            self._evict(key, sw_app)
            with suppress(Exception):
                if (ex := call_method(sw_app, "GetOpenDocumentByName", abs_path)) is not None: close_doc(sw_app, ex)

    def park(self, sw_app: Any, doc: Any, abs_path: str, writable: bool = True, visible: bool = True) -> None:
        if abs_path.lower().endswith(".slddrw"): visible = True
        if (stamp := _file_stamp(abs_path)) is None: close_doc(sw_app, doc); return
        self._store(norm_path(abs_path), (sw_app, doc, stamp, writable, visible), sw_app)

    def acquire(self, sw_app: Any, abs_path: str, options: int, writable: bool, visible: bool) -> Any:
        key, stamp = norm_path(abs_path), _file_stamp(abs_path)
        is_asm, is_drw = key.endswith(".sldasm"), key.endswith(".slddrw")
        if is_drw: visible = True  # DrawingDoc MUST NEVER be opened invisible
        if (e := self._entries.get(key)) is not None:
            c_app, c_doc, c_stamp, c_w, c_vis = e
            if c_app is sw_app and stamp is not None and c_stamp == stamp and (not writable or c_w) and (not visible or c_vis):
                with suppress(Exception):
                    if (cur := get_val(c_doc, "GetPathName") or "") and norm_path(cur) == key:
                        self._entries.move_to_end(key); return c_doc
            self._evict(key, sw_app)
            if key.endswith(".sldprt"):
                self.evict_assemblies(sw_app)
                self.evict_drawings(sw_app)
        eff_opts = (SW_OPEN_SILENT | SW_OPEN_OVERRIDE_LIGHTWEIGHT) if is_asm else options
        with (nullcontext() if visible else doc_invisible(sw_app, SW_DOC_ASSEMBLY if is_asm else SW_DOC_PART)):
            doc = open_doc(sw_app, abs_path, options=eff_opts)
        if is_asm or is_drw:
            with suppress(Exception): call_method(doc, "ResolveAllLightWeightComponents", False)
        if (stamp := _file_stamp(abs_path)) is not None:
            self._store(key, (sw_app, doc, stamp, not bool(eff_opts & SW_OPEN_READONLY), visible), sw_app)
        return doc

    def flush(self, sw_app: Any = None, task_dir: str | Path | None = None) -> int:
        scope_norm = norm_path(task_dir) if task_dir else None
        scope_prefix = (scope_norm + os.sep) if scope_norm else None
        matched = [
            k for k in self._entries
            if scope_norm is None or k == scope_norm or (scope_prefix is not None and k.startswith(scope_prefix))
        ]
        # Evict drawings first, then assemblies, then parts so parent document locks release before child parts close
        matched.sort(key=lambda p: 0 if p.endswith(".slddrw") else (1 if p.endswith(".sldasm") else 2))
        for k in matched:
            self._evict(k, sw_app)
        return len(matched)

    def clear_refs(self) -> None: self._entries.clear()

_WARM_POOL: DocPool | None = None
def set_warm_pool(pool: DocPool | None) -> None: global _WARM_POOL; _WARM_POOL = pool
def get_warm_pool() -> DocPool | None: return _WARM_POOL

@contextmanager
def borrow_doc(sw_app: Any, path: str | os.PathLike[str], options: int = SW_OPEN_SILENT | SW_OPEN_READONLY | SW_OPEN_OVERRIDE_LIGHTWEIGHT, writable: bool = False, visible: bool = True):
    abs_path = os.path.abspath(str(path))
    ext = Path(abs_path).suffix.lower()
    if ext == ".slddrw": visible = True
    if _WARM_POOL is not None:
        yield _WARM_POOL.acquire(sw_app, abs_path, options, writable, visible); return
    with (nullcontext() if visible else doc_invisible(sw_app, _EXT_TO_DOC.get(ext, SW_DOC_PART))):
        doc = open_doc(sw_app, abs_path, options=options)
    try: yield doc
    finally: close_doc(sw_app, doc)

def park_saved_doc(sw_app: Any, doc: Any, abs_path: str, close: bool = True, visible: bool = True) -> None:
    if close:
        if _WARM_POOL is not None: _WARM_POOL.park(sw_app, doc, abs_path, writable=True, visible=visible)
        else: close_doc(sw_app, doc)
