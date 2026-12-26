"""AP214 STEP export, optional STL export, and StepCheck identity verification."""
from __future__ import annotations

import re
from contextlib import suppress
from pathlib import Path
from typing import Any, Sequence

from . import com_safe, session
from .com_safe import call_method, get_val, to_list

_PRODUCT_RE = re.compile(r"PRODUCT\s*\(\s*'((?:[^']|'')*)'")
_X2_RE = re.compile(r"\\X2\\([0-9A-Fa-f]+)\\X0\\")
_BREP_RE = re.compile(r"MANIFOLD_SOLID_BREP\s*\(")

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

def export_file(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, formats: Sequence[str] | None = None, verify_step_flag: bool = True) -> dict[str, Any]:
    abs_src, out_path, cdir = Path(src_path).resolve(), Path(out_dir).resolve(), Path(cad_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    req = [s for f in (formats or ["step"]) if (s := str(f).strip().lower())] or ["step"]
    for fmt in req:
        if fmt not in EXPORT_HANDLERS: raise ValueError(f"Unsupported export format {fmt!r}; supported: {list(EXPORT_HANDLERS)}")
    is_asm = abs_src.suffix.lower() == ".sldasm"
    need_w, need_vis = (is_asm and ("step" in req)), ("stl" in req)
    opts = com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT | (0 if need_w else com_safe.SW_OPEN_READONLY)
    with com_safe.borrow_doc(sw_app, abs_src, options=opts, writable=need_w, visible=need_vis) as doc:
        results = [_export_step_doc(sw_app, doc, abs_src, out_path, cdir, verify_step_flag) if f == "step" else _export_stl_doc(sw_app, doc, abs_src, out_path) for f in req]
    return {"file": str(abs_src), "out_dir": str(out_path), "exports": results}

def export_step(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = True) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["step"], verify_step_flag=verify)["exports"][0]

def export_stl(sw_app: Any, src_path: str | Path, out_dir: str | Path, cad_dir: str | Path, verify: bool = False) -> dict[str, Any]:
    return export_file(sw_app, src_path, out_dir, cad_dir, formats=["stl"], verify_step_flag=verify)["exports"][0]

EXPORT_HANDLERS = {"step": export_step, "stl": export_stl}
