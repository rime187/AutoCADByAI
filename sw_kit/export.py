"""AP214 STEP / STL 3D export, 2D Drawing (.SLDDRW -> PDF / 1:1 DXF / DWG / PNG) export, and StepCheck / DrawingCheck verification."""
from __future__ import annotations

import os, re, struct, zlib
from contextlib import suppress
from pathlib import Path
from typing import Any, Sequence

from . import com_safe, render, session
from .com_safe import call_method, empty_dispatch, ensure_graphics_on, get_val, to_list

_PRODUCT_RE = re.compile(r"PRODUCT\s*\(\s*'((?:[^']|'')*)'")
_X2_RE = re.compile(r"\\X2\\([0-9A-Fa-f]+)\\X0\\")
_BREP_RE = re.compile(r"MANIFOLD_SOLID_BREP\s*\(")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?![A-Za-z])")
_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
DXF_GEOM_ENTITY_TAGS: frozenset[str] = frozenset({"LINE", "ARC", "CIRCLE", "LWPOLYLINE", "POLYLINE", "SPLINE", "ELLIPSE", "INSERT"})
_DXF_SKIP_TAGS: frozenset[str] = frozenset({"ENDSEC", "VERTEX", "SEQEND"})

def decode_step_string(s: str) -> str:
    return _X2_RE.sub(lambda m: "".join(chr(int(m.group(1)[i : i + 4], 16)) for i in range(0, len(m.group(1)) - len(m.group(1)) % 4, 4)), str(s).replace("''", "'"))

def extract_step_products(step_text: str) -> list[str]:
    seen: set[str] = set()
    return [name for m in _PRODUCT_RE.finditer(step_text) if (name := decode_step_string(m.group(1))).lower() not in seen and not seen.add(name.lower())]

def count_step_breps(step_text: str) -> int: return sum(1 for _ in _BREP_RE.finditer(step_text))

def verify_step_text(step_text: str, root_name: str, references: Sequence[tuple[str, str]] | None = None, is_assembly: bool = False) -> dict[str, Any]:
    issues, missing = [], []
    if not step_text.startswith("ISO-10303-21"): issues.append("STEP header does not start with ISO-10303-21")
    if (breps := count_step_breps(step_text)) <= 0: issues.append("No solid bodies found (MANIFOLD_SOLID_BREP count == 0)")
    products = extract_step_products(step_text)
    products_ci = {p.lower() for p in products}
    if root_name.lower() not in products_ci:
        issues.append(f"Root product name '{root_name}' missing from STEP PRODUCT list"); missing.append(root_name)
    if is_assembly:
        grouped, display_stem = {}, {}
        for ps_raw, cf_raw in (references or []):
            ps, cf = str(ps_raw or "").strip(), str(cf_raw or "").strip()
            if not ps or not cf: issues.append("Assembly component has empty part stem or ReferencedConfiguration"); continue
            key = ps.lower(); display_stem.setdefault(key, ps); cfgs = grouped.setdefault(key, [])
            if cf.lower() not in [c.lower() for c in cfgs]: cfgs.append(cf)
        checked = 0
        for key, cfgs in grouped.items():
            stem = display_stem[key]
            for cf in cfgs:
                checked += 1
                if f"{stem}_{cf}".lower() not in products_ci and not (len(cfgs) == 1 and key in products_ci): missing.append(f"{stem} [{cf}]")
        if checked == 0: issues.append("No assembly part/configuration references found to verify")
        elif missing: issues.append(f"Missing {len(missing)}/{checked} part/configuration products: {missing[:5]}")
    passed = not issues
    summary = f"StepCheck PASSED: root='{root_name}', breps={breps}, products={len(products)}" if passed else f"StepCheck FAILED: {'; '.join(issues)}"
    return {"passed": passed, "root_name": root_name, "brep_count": breps, "product_count": len(products), "products": products, "missing": missing, "issues": issues, "summary": summary}

def _collect_asm_part_refs(asm_doc: Any) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    for comp in to_list(call_method(asm_doc, "GetComponents", False)):
        sup = False
        with suppress(Exception): sup = bool(get_val(comp, "IsSuppressed"))
        if not sup and (cpath := str(get_val(comp, "GetPathName") or "")).lower().endswith(".sldprt"):
            refs.append((Path(cpath).stem, str(get_val(comp, "ReferencedConfiguration") or "")))
    return refs

def verify_step(step_path: str | Path, source_path: str | Path, sw_app: Any = None) -> dict[str, Any]:
    step_text, src = Path(step_path).read_text(encoding="latin-1"), Path(source_path).resolve()
    is_asm, refs = src.suffix.lower() == ".sldasm", []
    if is_asm:
        if sw_app is None: raise RuntimeError("verify_step requires sw_app to read component references from .SLDASM")
        with com_safe.borrow_doc(sw_app, src, visible=False) as doc:
            if com_safe.get_warm_pool() is None:
                with suppress(Exception): call_method(doc, "ResolveAllLightWeightComponents", False)
            refs = _collect_asm_part_refs(doc)
    return verify_step_text(step_text, src.stem, references=refs, is_assembly=is_asm)

def _export_step_doc(sw_app: Any, doc: Any, abs_src: Path, out_path: Path, cdir: Path, verify: bool) -> dict[str, Any]:
    is_asm, refs, unhidden = abs_src.suffix.lower() == ".sldasm", [], []
    with com_safe.fast_ui(sw_app, suppress_graphics=False):
        try:
            if com_safe.is_doc_visible(doc): com_safe.activate_doc(sw_app, doc, str(abs_src))
            if is_asm:
                if com_safe.get_warm_pool() is None:
                    with suppress(Exception): call_method(doc, "ResolveAllLightWeightComponents", False)
                for comp in to_list(call_method(doc, "GetComponents", False)):
                    if int(get_val(comp, "Visible")) == com_safe.SW_COMPONENT_HIDDEN:
                        comp.Visible = com_safe.SW_COMPONENT_VISIBLE; unhidden.append(comp)
                refs = _collect_asm_part_refs(doc)
            session.backup_export_prefs(sw_app, cdir)
            try:
                call_method(sw_app, "SetUserPreferenceIntegerValue", com_safe.SW_PREF_INT_STEP_AP, 214)
                call_method(sw_app, "SetUserPreferenceToggle", com_safe.SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS, True)
                call_method(sw_app, "SetUserPreferenceToggle", com_safe.SW_PREF_TOGGLE_STEP_EXPORT_APPEARANCES, True)
                saved = com_safe.save_as(doc, out_path / f"{abs_src.stem}.step", options=com_safe.SW_SAVE_OPT_SILENT_COPY, sw_app=sw_app)
            finally:
                session.restore_export_prefs(sw_app, cdir)
        finally:
            for comp in unhidden:
                with suppress(Exception): comp.Visible = com_safe.SW_COMPONENT_HIDDEN
    step_check = None
    if verify:
        step_check = verify_step_text(Path(saved).read_text(encoding="latin-1"), abs_src.stem, references=refs, is_assembly=is_asm)
        if not step_check["passed"]: raise RuntimeError(step_check["summary"])
    return {"format": "step", "path": saved, "step_check": step_check}

def _export_stl_doc(sw_app: Any, doc: Any, abs_src: Path, out_path: Path) -> dict[str, Any]:
    com_safe.ensure_graphics_on(doc, sw_app)
    com_safe.activate_doc(sw_app, doc, str(abs_src))
    k, prev_one = com_safe.SW_PREF_TOGGLE_STL_COMPONENTS_INTO_ONE_FILE, None
    if abs_src.suffix.lower() == ".sldasm":
        with suppress(Exception):
            prev_one = bool(call_method(sw_app, "GetUserPreferenceToggle", k))
            if not prev_one: call_method(sw_app, "SetUserPreferenceToggle", k, True)
    try:
        saved = com_safe.save_as(doc, out_path / f"{abs_src.stem}.stl", options=com_safe.SW_SAVE_OPT_SILENT_COPY, sw_app=sw_app)
    finally:
        if prev_one is False:
            with suppress(Exception): call_method(sw_app, "SetUserPreferenceToggle", k, False)
    return {"format": "stl", "path": saved, "step_check": None}

def verify_pdf_file(pdf_path: str | Path) -> dict[str, Any]:
    """Defense Line 3 DrawingCheck: verify PDF header, EOF trailer, and page_count >= 1."""
    p = Path(pdf_path).resolve()
    issues: list[str] = []
    if not p.is_file():
        return {"passed": False, "format": "pdf", "path": str(p), "size_bytes": 0, "page_count": 0, "issues": [f"PDF file missing: {p}"], "summary": f"DrawingCheck(PDF) FAILED: missing {p.name}"}
    data = p.read_bytes()
    if len(data) < 32: issues.append(f"PDF file too small ({len(data)} bytes)")
    if not data[:16].lstrip().startswith(b"%PDF-"): issues.append("PDF header does not start with %PDF-")
    if b"%%EOF" not in data[-2048:]: issues.append("PDF missing %%EOF trailer")
    page_count = len(_PDF_PAGE_RE.findall(data))
    if page_count == 0 and b"/ObjStm" in data:
        for m in _PDF_STREAM_RE.finditer(data):
            with suppress(Exception):
                page_count += len(_PDF_PAGE_RE.findall(zlib.decompress(m.group(1))))
    if page_count < 1: issues.append("PDF contains 0 /Type /Page objects")
    passed = not issues
    summary = f"DrawingCheck(PDF) PASSED: pages={page_count}, bytes={len(data)}" if passed else f"DrawingCheck(PDF) FAILED: {'; '.join(issues)}"
    return {"passed": passed, "format": "pdf", "path": str(p), "size_bytes": len(data), "page_count": page_count, "issues": issues, "summary": summary}


def verify_dxf_file(dxf_path: str | Path) -> dict[str, Any]:
    """Defense Line 3 DrawingCheck: verify DXF SECTION structure and non-empty geometric ENTITIES."""
    p = Path(dxf_path).resolve()
    issues: list[str] = []
    if not p.is_file():
        return {"passed": False, "format": "dxf", "path": str(p), "size_bytes": 0, "entity_count": 0, "geom_entity_count": 0, "entity_types": {}, "issues": [f"DXF file missing: {p}"], "summary": f"DrawingCheck(DXF) FAILED: missing {p.name}"}
    raw_bytes = p.read_bytes()
    text = raw_bytes.decode("latin-1", errors="replace")
    lines = [ln.strip() for ln in text.splitlines()]
    has_section, has_entities, in_entities, entities_closed = False, False, False, False
    counts: dict[str, int] = {}
    idx, n = 0, len(lines)
    while idx + 1 < n:
        code_s, val = lines[idx], lines[idx + 1]
        try: code = int(code_s)
        except ValueError: idx += 1; continue
        idx += 2
        if code == 0 and val == "SECTION":
            has_section = True
            if idx + 1 < n:
                try: ncode = int(lines[idx])
                except ValueError: ncode = -1
                if ncode == 2:
                    sec_name = lines[idx + 1].upper()
                    idx += 2
                    if sec_name == "ENTITIES":
                        has_entities = in_entities = True
        elif in_entities and code == 0:
            tag = val.upper()
            if tag == "ENDSEC":
                in_entities, entities_closed = False, True
            elif tag not in _DXF_SKIP_TAGS:
                counts[tag] = counts.get(tag, 0) + 1
    total_entities = sum(counts.values())
    geom_count = sum(cnt for tag, cnt in counts.items() if tag in DXF_GEOM_ENTITY_TAGS)
    if not has_section: issues.append("DXF missing SECTION header")
    if not has_entities: issues.append("DXF missing ENTITIES section")
    elif not entities_closed: issues.append("DXF ENTITIES section missing ENDSEC")
    if geom_count < 1: issues.append(f"DXF ENTITIES contains 0 geometric entities (found tags: {list(counts)})")
    passed = not issues
    summary = f"DrawingCheck(DXF) PASSED: geom_entities={geom_count}, total={total_entities}" if passed else f"DrawingCheck(DXF) FAILED: {'; '.join(issues)}"
    return {"passed": passed, "format": "dxf", "path": str(p), "size_bytes": len(raw_bytes), "entity_count": total_entities, "geom_entity_count": geom_count, "entity_types": counts, "issues": issues, "summary": summary}


def verify_dwg_file(dwg_path: str | Path) -> dict[str, Any]:
    """Defense Line 3 DrawingCheck: verify binary AutoCAD DWG AC10xx signature."""
    p = Path(dwg_path).resolve()
    issues: list[str] = []
    if not p.is_file():
        return {"passed": False, "format": "dwg", "path": str(p), "size_bytes": 0, "version_magic": "", "issues": [f"DWG file missing: {p}"], "summary": f"DrawingCheck(DWG) FAILED: missing {p.name}"}
    data = p.read_bytes()
    magic = data[:6].decode("ascii", errors="replace")
    if len(data) < 64: issues.append(f"DWG file too small ({len(data)} bytes)")
    if not data.startswith(b"AC10"): issues.append(f"Invalid DWG header magic {magic!r} (expected AC10xx)")
    passed = not issues
    summary = f"DrawingCheck(DWG) PASSED: magic={magic}, bytes={len(data)}" if passed else f"DrawingCheck(DWG) FAILED: {'; '.join(issues)}"
    return {"passed": passed, "format": "dwg", "path": str(p), "size_bytes": len(data), "version_magic": magic, "issues": issues, "summary": summary}


def verify_png_file(png_path: str | Path) -> dict[str, Any]:
    """Defense Line 3 DrawingCheck: verify PNG signature, IHDR dimensions, IDAT payload, and IEND."""
    p = Path(png_path).resolve()
    issues: list[str] = []
    if not p.is_file():
        return {"passed": False, "format": "png", "path": str(p), "size_bytes": 0, "width": 0, "height": 0, "issues": [f"PNG file missing: {p}"], "summary": f"DrawingCheck(PNG) FAILED: missing {p.name}"}
    data = p.read_bytes()
    w = h = idat_bytes = 0
    has_iend = False
    if len(data) < 33 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        issues.append("Invalid PNG file signature")
    else:
        pos = 8
        while pos + 12 <= len(data):
            clen = struct.unpack_from(">I", data, pos)[0]
            ctype = data[pos + 4 : pos + 8]
            if pos + 12 + clen > len(data):
                issues.append("Truncated PNG chunk"); break
            if ctype == b"IHDR" and clen >= 8:
                w, h = struct.unpack_from(">II", data, pos + 8)
            elif ctype == b"IDAT":
                idat_bytes += clen
            elif ctype == b"IEND":
                has_iend = True; break
            pos += 12 + clen
        if w <= 0 or h <= 0: issues.append(f"Invalid PNG dimensions ({w}x{h})")
        if idat_bytes <= 0: issues.append("PNG missing IDAT image data")
        if not has_iend: issues.append("PNG missing IEND trailer")
    passed = not issues
    summary = f"DrawingCheck(PNG) PASSED: {w}x{h}, bytes={len(data)}" if passed else f"DrawingCheck(PNG) FAILED: {'; '.join(issues)}"
    return {"passed": passed, "format": "png", "path": str(p), "size_bytes": len(data), "width": w, "height": h, "issues": issues, "summary": summary}


def export_drawing_pdf_doc(sw_app: Any, doc: Any, abs_src: Path, target_pdf: Path, verify: bool = True) -> dict[str, Any]:
    ensure_graphics_on(doc, sw_app)
    com_safe.activate_doc(sw_app, doc, str(abs_src) if abs_src.is_file() else None)
    with suppress(Exception): call_method(doc, "ViewZoomtofit2")
    pdf_data = None
    with suppress(Exception):
        pdf_data = call_method(sw_app, "GetExportFileData", com_safe.SW_EXPORT_PDF_DATA)
        if pdf_data is not None:
            with suppress(Exception): pdf_data.ViewPdfAfterSaving = False
            with suppress(Exception): pdf_data.ExportAs3D = False
            with suppress(Exception): call_method(pdf_data, "SetSheets", com_safe.SW_EXPORT_SHEETS_ALL, empty_dispatch())
    saved = com_safe.save_as(doc, target_pdf, options=com_safe.SW_SAVE_OPT_SILENT_COPY, export_data=pdf_data, sw_app=sw_app)
    chk = verify_pdf_file(saved)
    if verify and not chk["passed"]: raise RuntimeError(chk["summary"])
    return {"format": "pdf", "path": saved, "step_check": None, "drawing_check": chk}


def export_drawing_dxf_dwg_doc(sw_app: Any, doc: Any, abs_src: Path, target_file: Path, cdir: Path, fmt: str = "dxf", dxf_scale_1to1: bool = True, verify: bool = True) -> dict[str, Any]:
    fmt_low = fmt.lower()
    ensure_graphics_on(doc, sw_app)
    com_safe.activate_doc(sw_app, doc, str(abs_src) if abs_src.is_file() else None)
    with suppress(Exception): call_method(doc, "ViewZoomtofit2")
    session.configure_dxf_export_prefs(sw_app, cdir, scale_1to1=bool(dxf_scale_1to1), multi_sheet=False)
    try:
        saved = com_safe.save_as(doc, target_file, options=com_safe.SW_SAVE_OPT_SILENT_COPY, sw_app=sw_app)
    finally:
        session.restore_dxf_prefs(sw_app, cdir)
    chk = verify_dxf_file(saved) if fmt_low == "dxf" else verify_dwg_file(saved)
    if verify and not chk["passed"]: raise RuntimeError(chk["summary"])
    return {"format": fmt_low, "path": saved, "step_check": None, "drawing_check": chk}


def export_drawing_png_doc(
    sw_app: Any,
    doc: Any,
    abs_src: Path,
    target_png: Path,
    cdir: Path | None = None,
    width: int = 1920,
    height: int = 1357,
    dpi: int = 200,
    verify: bool = True,
) -> dict[str, Any]:
    target_png = Path(target_png).resolve()
    target_png.parent.mkdir(parents=True, exist_ok=True)
    ensure_graphics_on(doc, sw_app)
    com_safe.activate_doc(sw_app, doc, str(abs_src) if abs_src.is_file() else None)
    with suppress(Exception): call_method(doc, "ClearSelection2", True)
    with suppress(Exception): call_method(doc, "ViewZoomtofit2")
    with suppress(Exception): call_method(doc, "GraphicsRedraw2")
    captured = False
    if cdir is not None:
        prefs_backed_up = False
        try:
            session.configure_img_export_prefs(sw_app, Path(cdir), dpi=dpi)
            prefs_backed_up = True
            com_safe.save_as(doc, target_png, options=com_safe.SW_SAVE_OPT_SILENT_COPY, sw_app=sw_app)
            captured = target_png.is_file() and target_png.stat().st_size > 0
        except Exception:
            captured = False
        finally:
            if prefs_backed_up:
                session.restore_img_prefs(sw_app, Path(cdir))
    if not captured:
        tmp_bmp = str(target_png.with_suffix(".tmp.bmp"))
        try:
            if bool(call_method(doc, "SaveBMP", tmp_bmp, int(width), int(height))) and os.path.isfile(tmp_bmp):
                render._bmp_to_png(tmp_bmp, str(target_png))
                captured = True
        except Exception:
            captured = False
        finally:
            with suppress(OSError):
                if os.path.exists(tmp_bmp): os.remove(tmp_bmp)
    if not captured:
        com_safe.save_as(doc, target_png, options=com_safe.SW_SAVE_OPT_SILENT_COPY, sw_app=sw_app)
    saved = str(target_png)
    chk = verify_png_file(saved)
    if verify and not chk["passed"]: raise RuntimeError(chk["summary"])
    return {"format": "png", "path": saved, "step_check": None, "drawing_check": chk}


_DRAWING_EXPORT_FORMATS = ("pdf", "dxf", "dwg", "png")
_MODEL_EXPORT_FORMATS = ("step", "stl")


def export_file(
    sw_app: Any,
    src_path: str | Path,
    out_dir: str | Path,
    cad_dir: str | Path,
    formats: Sequence[str] | None = None,
    verify_step_flag: bool = True,
    dxf_scale_1to1: bool = True,
) -> dict[str, Any]:
    abs_src, out_path, cdir = Path(src_path).resolve(), Path(out_dir).resolve(), Path(cad_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    ext = abs_src.suffix.lower()
    is_drw = ext == ".slddrw"
    default_fmts = ["pdf", "dxf"] if is_drw else ["step"]
    req = [s for f in (formats or default_fmts) if (s := str(f).strip().lower())] or default_fmts
    for fmt in req:
        if fmt not in EXPORT_HANDLERS:
            raise ValueError(f"Unsupported export format {fmt!r}; supported: {list(EXPORT_HANDLERS)}")
        if is_drw and fmt not in _DRAWING_EXPORT_FORMATS:
            raise ValueError(f"Format {fmt!r} is not valid for .SLDDRW drawings; expected one of {list(_DRAWING_EXPORT_FORMATS)}")
        if not is_drw and fmt not in _MODEL_EXPORT_FORMATS:
            raise ValueError(f"Format {fmt!r} is only valid for .SLDDRW drawings, not {ext}")
    if is_drw:
        opts = com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_READONLY | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT
        with com_safe.borrow_doc(sw_app, abs_src, options=opts, writable=False, visible=True) as doc:
            results = []
            for f in req:
                if f == "pdf":
                    results.append(export_drawing_pdf_doc(sw_app, doc, abs_src, out_path / f"{abs_src.stem}.pdf", verify=verify_step_flag))
                elif f in ("dxf", "dwg"):
                    results.append(export_drawing_dxf_dwg_doc(sw_app, doc, abs_src, out_path / f"{abs_src.stem}.{f}", cdir, fmt=f, dxf_scale_1to1=dxf_scale_1to1, verify=verify_step_flag))
                elif f == "png":
                    results.append(export_drawing_png_doc(sw_app, doc, abs_src, out_path / f"{abs_src.stem}.png", cdir=cdir, verify=verify_step_flag))
        return {"file": str(abs_src), "out_dir": str(out_path), "exports": results}

    is_asm = ext == ".sldasm"
    need_w, need_vis = (is_asm and ("step" in req)), ("stl" in req)
    opts = com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT | (0 if need_w else com_safe.SW_OPEN_READONLY)
    with com_safe.borrow_doc(sw_app, abs_src, options=opts, writable=need_w, visible=need_vis) as doc:
        results = [_export_step_doc(sw_app, doc, abs_src, out_path, cdir, verify_step_flag) if f == "step" else _export_stl_doc(sw_app, doc, abs_src, out_path) for f in req]
    return {"file": str(abs_src), "out_dir": str(out_path), "exports": results}

def export_step(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = True) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["step"], verify_step_flag=verify)["exports"][0]

def export_stl(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = False) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["stl"], verify_step_flag=verify)["exports"][0]

def export_pdf(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = True) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["pdf"], verify_step_flag=verify)["exports"][0]

def export_dxf(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = True, dxf_scale_1to1: bool = True) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["dxf"], verify_step_flag=verify, dxf_scale_1to1=dxf_scale_1to1)["exports"][0]

def export_dwg(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = True, dxf_scale_1to1: bool = True) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["dwg"], verify_step_flag=verify, dxf_scale_1to1=dxf_scale_1to1)["exports"][0]

def export_png(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = True) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["png"], verify_step_flag=verify)["exports"][0]

EXPORT_HANDLERS = {"step": export_step, "stl": export_stl, "pdf": export_pdf, "dxf": export_dxf, "dwg": export_dwg, "png": export_png}
