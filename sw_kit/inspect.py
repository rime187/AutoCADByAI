"""Read-only SolidWorks 2021-2026 inspection, concave cylindrical hole extraction, and interference detection."""
from __future__ import annotations

import math
from contextlib import suppress
from pathlib import Path
from typing import Any, Sequence

import pythoncom, win32com.client
from . import com_safe
from .assembly import Xf
from .com_safe import MM, byref_bool, call_method, feature_type, get_val, iter_features, to_list

def cylinder_orientation(cylinder_params: Sequence[float], sample15: Sequence[float], face_in_surface_sense: bool) -> float:
    if not cylinder_params or len(cylinder_params) != 7 or not sample15 or len(sample15) != 15: return math.nan
    cyl, smp = [float(v) for v in cylinder_params], [float(v) for v in sample15]
    if any(not math.isfinite(v) for v in cyl) or cyl[6] <= 0.0 or any(not math.isfinite(v) for v in smp): return math.nan
    if (axis_len := math.sqrt(cyl[3] ** 2 + cyl[4] ** 2 + cyl[5] ** 2)) <= 0.0: return math.nan
    ax, ay, az = cyl[3] / axis_len, cyl[4] / axis_len, cyl[5] / axis_len
    rx, ry, rz = smp[0] - cyl[0], smp[1] - cyl[1], smp[2] - cyl[2]
    proj = rx * ax + ry * ay + rz * az
    return ((rx - proj * ax) * smp[12] + (ry - proj * ay) * smp[13] + (rz - proj * az) * smp[14]) * (-1.0 if face_in_surface_sense else 1.0)

def classify_hole_axis(axis_vec: Sequence[float], tol: float = 1e-6) -> str:
    ax, ay, az = abs(float(axis_vec[0])), abs(float(axis_vec[1])), abs(float(axis_vec[2]))
    for lbl, v, o1, o2 in (("X", ax, ay, az), ("Y", ay, ax, az), ("Z", az, ax, ay)):
        if abs(v - 1.0) <= tol and o1 <= tol and o2 <= tol: return lbl
    return "CUSTOM"

def analyze_concave_cylinder_hole(cylinder_params: Sequence[float], sample15: Sequence[float], face_in_surface_sense: bool, circle_edges: Sequence[tuple[Sequence[float], float, float]], non_circle_non_line_count: int = 0, geom_tol_m: float = 1e-6) -> tuple[dict[str, Any] | None, str | None]:
    orient = cylinder_orientation(cylinder_params, sample15, face_in_surface_sense)
    if not math.isfinite(orient) or abs(orient) < 1e-12: return None, "ambiguous cylinder orientation"
    if orient >= 0.0: return None, None
    if non_circle_non_line_count > 0: return None, "concave cylinder skipped: contains non-circular curved boundary edge"
    cyl = [float(v) for v in cylinder_params]
    axis_len = math.sqrt(cyl[3] ** 2 + cyl[4] ** 2 + cyl[5] ** 2)
    axis_hat, r_m, ends = [cyl[3] / axis_len, cyl[4] / axis_len, cyl[5] / axis_len], cyl[6], []
    for c_params, umin, umax in circle_edges:
        if abs((span := abs(float(umax) - float(umin))) - 2.0 * math.pi) > 1e-5:
            return None, f"concave cylinder skipped: partial arc boundary (span={span:.6f} rad)"
        cp = [float(v) for v in c_params]
        if len(cp) != 7 or any(not math.isfinite(v) for v in cp): return None, "concave cylinder skipped: invalid CircleParams"
        if abs(cp[6] - r_m) > max(geom_tol_m, 1e-5): return None, "concave cylinder skipped: end circle radius mismatch"
        if (c_len := math.sqrt(cp[3] ** 2 + cp[4] ** 2 + cp[5] ** 2)) <= 0.0: return None, "concave cylinder skipped: zero end circle axis"
        if abs(abs(sum((cp[3 + i] / c_len) * axis_hat[i] for i in range(3))) - 1.0) > 1e-5: return None, "concave cylinder skipped: end circle axis misalignment"
        ends.append((sum((cp[i] - cyl[i]) * axis_hat[i] for i in range(3)), cp[0:3]))
    if len(ends) != 2: return None, f"concave cylinder skipped: expected 2 full circular ends, found {len(ends)}"
    if abs(ends[1][0] - ends[0][0]) <= geom_tol_m: return None, "concave cylinder skipped: degenerate zero-length hole"
    ends.sort(key=lambda item: item[0])
    s_m, e_m = ends[0][1], ends[1][1]
    return {"center_mm": [round(((s_m[i] + e_m[i]) * 0.5) / MM, 6) for i in range(3)], "axis": classify_hole_axis(axis_hat), "axis_vec": [round(axis_hat[i], 6) for i in range(3)], "diameter_mm": round((2.0 * r_m) / MM, 6), "radius_mm": round(r_m / MM, 6), "start_mm": [round(s_m[i] / MM, 6) for i in range(3)], "end_mm": [round(e_m[i] / MM, 6) for i in range(3)]}, None

def _read_custom_properties(doc: Any) -> dict[str, str]:
    props: dict[str, str] = {}
    with suppress(Exception):
        cpm = get_val(doc, "Extension").CustomPropertyManager("")
        for key in (str(n) for n in to_list(get_val(cpm, "GetNames"))):
            try: val = call_method(cpm, "Get", key); props[key] = "" if val is None else str(val)
            except Exception:
                props[key] = ""
                with suppress(Exception):
                    vo, ro = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, ""), win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
                    call_method(cpm, "Get4", key, False, vo, ro); props[key] = str(ro.value or vo.value or "")
    return props

def _collect_feature_dims(feat: Any, seen: set[str], out: list[dict[str, Any]]) -> None:
    dd = get_val(feat, "GetFirstDisplayDimension")
    while dd is not None:
        with suppress(Exception):
            if (dim := call_method(dd, "GetDimension2", 0)) is not None:
                full = str(get_val(dim, "FullName") or f"{get_val(dim, 'Name')}@{get_val(feat, 'Name')}")
                if full not in seen:
                    seen.add(full); ptype = int(get_val(dim, "GetType"))
                    if (vals := to_list(call_method(dim, "GetSystemValue3", com_safe.SW_IN_THIS_CONFIGURATION, None))):
                        raw = float(vals[0])
                        val, unit = (round(raw / MM, 6), "mm") if ptype == com_safe.SW_DIM_PARAM_LINEAR else ((round(math.degrees(raw), 6), "deg") if ptype == com_safe.SW_DIM_PARAM_ANGULAR else (round(raw, 6), "count"))
                        out.append({"full_name": full, "value": val, "unit": unit})
        dd = call_method(feat, "GetNextDisplayDimension", dd)

def _read_dimensions(doc: Any) -> list[dict[str, Any]]:
    dims, seen = [], set()
    for feat in iter_features(doc): _collect_feature_dims(feat, seen, dims)
    return dims

def _scan_feature_tree(doc: Any, collect_dims: bool) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    features, orphans, dims, seen_dims = [], [], [], set()
    for feat in iter_features(doc):
        ftype, fname = feature_type(feat), str(get_val(feat, "Name"))
        sup = to_list(call_method(feat, "IsSuppressed2", com_safe.SW_IN_THIS_CONFIGURATION, None))
        suppressed, warn = (bool(sup[0]) if sup else False), byref_bool(False)
        err = int(call_method(feat, "GetErrorCode2", warn))
        features.append({"name": fname, "type": ftype, "suppressed": suppressed, "error_code": err, "warning": bool(warn.value)})
        if ftype == "ProfileFeature" and not suppressed and not to_list(get_val(feat, "GetChildren")): orphans.append(fname)
        if collect_dims: _collect_feature_dims(feat, seen_dims, dims)
    return features, orphans, dims

def _extract_holes_from_faces(faces: Sequence[Any]) -> tuple[list[dict[str, Any]], list[str]]:
    holes, notes = [], []
    for face in faces:
        if (surf := get_val(face, "GetSurface")) is None or not bool(get_val(surf, "IsCylinder")): continue
        cyl, uv = to_list(get_val(surf, "CylinderParams")), to_list(get_val(face, "GetUVBounds"))
        if len(cyl) != 7 or len(uv) != 4: notes.append("concave/cylinder skipped: invalid CylinderParams or UVBounds"); continue
        sample = to_list(call_method(surf, "Evaluate", (float(uv[0]) + float(uv[1])) * 0.5, (float(uv[2]) + float(uv[3])) * 0.5, 1, 1))
        sense = bool(get_val(face, "FaceInSurfaceSense"))
        orient = cylinder_orientation(cyl, sample, sense)
        if math.isfinite(orient) and orient >= 1e-12: continue  # Convex cylinder: skip edge COM traversal
        circle_edges, bad_edges = [], 0
        for edge in to_list(get_val(face, "GetEdges")):
            curve = get_val(edge, "GetCurve")
            if curve is None: bad_edges += 1
            elif bool(get_val(curve, "IsLine")): continue
            elif not bool(get_val(curve, "IsCircle")): bad_edges += 1
            else:
                cp3 = get_val(edge, "GetCurveParams3")
                circle_edges.append((to_list(get_val(curve, "CircleParams")), float(get_val(cp3, "UMinValue")), float(get_val(cp3, "UMaxValue"))))
        hole, note = analyze_concave_cylinder_hole(cyl, sample, sense, circle_edges, bad_edges)
        if hole is not None: holes.append(hole)
        elif note: notes.append(note)
    holes.sort(key=lambda h: (*h["center_mm"], h["diameter_mm"]))
    return holes, notes

def detect_interferences(asm_doc: Any) -> list[dict[str, Any]]:
    if (idm := get_val(asm_doc, "InterferenceDetectionManager")) is None:
        raise RuntimeError("AssemblyDoc.InterferenceDetectionManager returned None")
    try:
        idm.TreatCoincidenceAsInterference = idm.TreatSubAssembliesAsComponents = idm.IncludeMultibodyPartInterferences = idm.MakeInterferingPartsTransparent = idm.UseTransform = False
        if (raw := get_val(idm, "GetInterferences")) is None: return []
        out: list[dict[str, Any]] = []
        for it in to_list(raw):
            vol_mm3, comps = round(float(get_val(it, "Volume")) / (MM ** 3), 6), to_list(get_val(it, "Components"))
            if len(comps) == 2:
                ca, cb = comps
                na, nb, pa, pb, rel_mm = str(get_val(ca, "Name2")), str(get_val(cb, "Name2")), str(get_val(ca, "GetPathName") or ""), str(get_val(cb, "GetPathName") or ""), None
                with suppress(Exception):
                    xfa = Xf.from_sw_array(to_list(get_val(call_method(ca, "GetTotalTransform", False), "ArrayData")))
                    xfb = Xf.from_sw_array(to_list(get_val(call_method(cb, "GetTotalTransform", False), "ArrayData")))
                    rel_mm = Xf.relative(xfb, xfa).to_sw_array16()
            else: na, nb, pa, pb, rel_mm = " / ".join(str(get_val(c, "Name2")) for c in comps), "", "", "", None
            out.append({"name_a": na, "name_b": nb, "path_a": pa, "path_b": pb, "volume_mm3": vol_mm3, "rel_transform_mm": rel_mm})
        out.sort(key=lambda item: item["volume_mm3"], reverse=True)
        return out
    finally: call_method(idm, "Done")

def _box_and_span(raw_m: Sequence[Any]) -> tuple[list[float] | None, list[float] | None]:
    v = [float(x) / MM for x in raw_m]
    return ([round(x, 6) for x in v], [round(v[3 + i] - v[i], 6) for i in range(3)]) if len(v) == 6 else (None, None)

def inspect_file(sw_app: Any, path: str | Path, include_interferences: bool = False) -> dict[str, Any]:
    abs_path, ext = str(Path(path).resolve()), Path(path).suffix.lower()
    if ext not in (".sldprt", ".sldasm"): raise ValueError(f"Unsupported file extension for inspect_file: {ext}")
    is_part = ext == ".sldprt"
    need_vis = (not is_part) and bool(include_interferences)
    with com_safe.borrow_doc(sw_app, abs_path, visible=need_vis) as doc:
        doc_vis = com_safe.is_doc_visible(doc)
        with com_safe.fast_ui(sw_app, doc if doc_vis else None, suppress_graphics=doc_vis):
            return _inspect_doc(doc, abs_path, is_part, include_interferences)


def _inspect_doc(doc: Any, abs_path: str, is_part: bool, include_interferences: bool) -> dict[str, Any]:
    active_cfg = ""
    with suppress(Exception): active_cfg = str(get_val(get_val(get_val(doc, "ConfigurationManager"), "ActiveConfiguration"), "Name"))
    features, orphans, dims = _scan_feature_tree(doc, collect_dims=is_part)
    res: dict[str, Any] = {
        "ok": True, "file": abs_path, "kind": "part" if is_part else "assembly",
        "configuration": active_cfg, "configurations": [str(c) for c in to_list(get_val(doc, "GetConfigurationNames"))],
        "properties": _read_custom_properties(doc), "features": features, "orphan_sketches": orphans,
        "body_count": 0, "volume_mm3": None, "bbox_mm": None, "span_mm": None, "bodies": [], "dimensions": dims,
        "holes": [], "hole_notes": [], "components": [], "component_count": 0, "leaf_component_count": 0, "floating_components": [], "interferences": [],
    }
    if is_part:
        bodies = to_list(call_method(doc, "GetBodies2", com_safe.SW_BODY_SOLID, True))
        res["body_count"], res["volume_mm3"] = len(bodies), round(com_safe.doc_volume_mm3(doc), 6)
        if bodies: res["bbox_mm"], res["span_mm"] = _box_and_span(to_list(call_method(doc, "GetPartBox", True)))
        all_faces: list[Any] = []
        for body in bodies:
            bmp, faces = [float(v) for v in to_list(call_method(body, "GetMassProperties", 1.0))], to_list(get_val(body, "GetFaces"))
            all_faces.extend(faces)
            res["bodies"].append({"name": str(get_val(body, "Name")), "volume_mm3": round(bmp[3] / (MM ** 3), 6) if len(bmp) > 3 else 0.0, "bbox_mm": [round(float(v) / MM, 6) for v in to_list(get_val(body, "GetBodyBox"))], "face_count": len(faces), "edge_count": len(to_list(get_val(body, "GetEdges")))})
        res["holes"], res["hole_notes"] = _extract_holes_from_faces(all_faces)
        return res

    if com_safe.get_warm_pool() is None:
        with suppress(Exception): call_method(doc, "ResolveAllLightWeightComponents", False)
    res["bbox_mm"], res["span_mm"] = _box_and_span(to_list(call_method(doc, "GetBox", 0)))
    all_comps, top_comps = to_list(call_method(doc, "GetComponents", False)), to_list(call_method(doc, "GetComponents", True))
    by_name, leaf_count = {}, 0
    for comp in all_comps:
        cname, cpath = str(get_val(comp, "Name2")), str(get_val(comp, "GetPathName") or "")
        suppressed, fixed = bool(get_val(comp, "IsSuppressed")), bool(get_val(comp, "IsFixed"))
        by_name[cname] = (suppressed, fixed)
        if not suppressed and cpath.lower().endswith(".sldprt"): leaf_count += 1
        xf_mm = None
        with suppress(Exception):
            if (xf := get_val(comp, "Transform2")) is not None: xf_mm = Xf.from_sw_array(to_list(get_val(xf, "ArrayData"))).to_sw_array16()
        res["components"].append({"name": cname, "path": cpath, "suppressed": suppressed, "fixed": fixed, "visible": int(get_val(comp, "Visible")) == com_safe.SW_COMPONENT_VISIBLE, "configuration": str(get_val(comp, "ReferencedConfiguration") or ""), "transform_mm": xf_mm})
    top_cnt, floating = 0, []
    for comp in top_comps:
        cname = str(get_val(comp, "Name2"))
        suppressed, fixed = by_name.get(cname) or (bool(get_val(comp, "IsSuppressed")), bool(get_val(comp, "IsFixed")))
        if not suppressed:
            top_cnt += 1
            if not fixed and not to_list(get_val(comp, "GetMates")): floating.append(cname)
    res.update(component_count=top_cnt, leaf_component_count=leaf_count, floating_components=floating, interferences=detect_interferences(doc) if include_interferences else [])
    return res
