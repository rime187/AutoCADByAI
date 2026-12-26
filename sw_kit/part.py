"""Parametric SolidWorks 2021-2026 part modeling builder with AddToDB and 3-line defense checks."""
from __future__ import annotations

import math, os
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable, Sequence

from . import com_safe, compat
from .com_safe import MM, byref_bool, call_method, empty_dispatch, ensure_graphics_on, feature_type, get_val, iter_features, set_props, to_list, variant_r8_array

def plane_to_sketch_mm(plane_idx: int, u_mm: float, v_mm: float) -> tuple[float, float]:
    return (-float(u_mm) if plane_idx == 2 else float(u_mm)), (-float(v_mm) if plane_idx == 1 else float(v_mm))

def arc_dir(plane_idx: int, direction: int = 1) -> int: return int(direction if plane_idx <= 0 else -direction)

def turn_steps_profile(a0: float, *segs: float | tuple[float, float]) -> list[float]:
    flat: list[float] = []
    for item in segs:
        if isinstance(item, (tuple, list)):
            if len(item) != 2: raise ValueError(f"Each step segment must be (length_mm, diameter_mm), got {item!r}")
            flat.extend((float(item[0]), float(item[1])))
        else: flat.append(float(item))
    if not flat or len(flat) % 2 != 0: raise ValueError("turn_steps requires pairs of (length_mm, diameter_mm)")
    a, pts = float(a0), [float(a0), 0.0]
    for i in range(0, len(flat), 2):
        length, diam = flat[i], flat[i + 1]
        if length <= 0 or diam <= 0: raise ValueError(f"Step length and diameter must be > 0, got ({length}, {diam})")
        r = diam * 0.5; pts.extend((a, r, a + length, r)); a += length
    pts.extend((a, 0.0))
    dedup: list[float] = []
    for i in range(0, len(pts), 2):
        if len(dedup) < 2 or abs(dedup[-2] - pts[i]) >= 1e-9 or abs(dedup[-1] - pts[i + 1]) >= 1e-9: dedup.extend((pts[i], pts[i + 1]))
    return dedup

def _axis_index(axis: str) -> int:
    if (ax := str(axis).strip().upper()) in ("X", "Y", "Z"): return "XYZ".index(ax)
    raise ValueError(f"Axis must be X, Y, or Z; got {axis!r}")

def _xf_point(a: Sequence[float], p: Sequence[float]) -> tuple[float, float, float]:
    s = float(a[12])
    return (s * (p[0] * a[0] + p[1] * a[3] + p[2] * a[6]) + a[9], s * (p[0] * a[1] + p[1] * a[4] + p[2] * a[7]) + a[10], s * (p[0] * a[2] + p[1] * a[5] + p[2] * a[8]) + a[11])

def _set_dim_value(dim: Any, value: float, is_angular: bool = False, label: str = "") -> Any:
    target = math.radians(value) if is_angular else float(value) * MM
    if (st := int(dim.SetSystemValue3(target, com_safe.SW_SET_VALUE_IN_THIS_CONFIG, None))) != com_safe.SW_SET_VALUE_SUCCESSFUL:
        raise RuntimeError(f"SetSystemValue3 failed status={st} for {label or dim.Name}")
    vals = to_list(dim.GetSystemValue3(com_safe.SW_IN_THIS_CONFIGURATION, None))
    actual = (math.degrees(float(vals[0])) if is_angular else float(vals[0]) / MM) if len(vals) == 1 else math.nan
    if len(vals) != 1 or abs(actual - float(value)) > 1e-6:
        raise RuntimeError(f"Dimension readback mismatch for {label or dim.Name}: {actual} != {value}")
    return dim

class SketchContext:
    """Active SolidWorks sketch context with automatic plane coordinate mapping and AddToDB."""
    def __init__(self, builder: "PartBuilder", plane_idx: int = -1, offset_mm: float = 0.0, ref_plane: Any = None, face: Any = None, edit_sketch: Any = None) -> None:
        self.builder, self.doc, self.plane_idx = builder, builder.doc, int(plane_idx)
        self.sm = get_val(self.doc, "SketchManager")
        call_method(self.doc, "ClearSelection2", True)
        if edit_sketch is not None:
            if not call_method(edit_sketch, "Select2", False, 0): raise RuntimeError(f"Failed to select sketch {get_val(edit_sketch, 'Name')}")
            call_method(self.doc, "EditSketch")
        elif face is not None:
            surf = get_val(face, "GetSurface")
            if surf is None or not bool(get_val(surf, "IsPlane")): raise ValueError("sketch_on_face requires a planar Face2")
            if not call_method(face, "Select4", False, empty_dispatch()): raise RuntimeError("Failed to select planar face for sketch")
            call_method(self.sm, "InsertSketch", True)
        else:
            target = ref_plane if ref_plane is not None else builder.plane(self.plane_idx, offset_mm)
            if not call_method(target, "Select2", False, 0): raise RuntimeError(f"Failed to select plane {self.plane_idx}")
            call_method(self.sm, "InsertSketch", True)
        if get_val(self.sm, "ActiveSketch") is None: raise RuntimeError("Failed to enter sketch edit mode (ActiveSketch is None)")
        self.sm.AddToDB = True

    def constrained(self) -> "SketchContext": self.sm.AddToDB = False; return self
    def _xy(self, u: float, v: float) -> tuple[float, float]: lx, ly = plane_to_sketch_mm(self.plane_idx, u, v); return lx * MM, ly * MM
    def to_sketch_mm(self, x_mm: float, y_mm: float, z_mm: float) -> tuple[float, float]:
        if (sk := get_val(self.sm, "ActiveSketch")) is None: raise RuntimeError("Not in sketch edit mode")
        if (xf := get_val(sk, "ModelToSketchTransform")) is None: raise RuntimeError("Sketch.ModelToSketchTransform returned None")
        pt = _xf_point([float(v) for v in to_list(get_val(xf, "ArrayData"))], (float(x_mm) * MM, float(y_mm) * MM, float(z_mm) * MM))
        return pt[0] / MM, pt[1] / MM
    def line_3d(self, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float) -> "SketchContext":
        u1, v1 = self.to_sketch_mm(x1, y1, z1); u2, v2 = self.to_sketch_mm(x2, y2, z2)
        self.sm.CreateLine(u1 * MM, v1 * MM, 0.0, u2 * MM, v2 * MM, 0.0); return self
    def circle_3d(self, cx_mm: float, cy_mm: float, cz_mm: float, d_mm: float) -> "SketchContext":
        u, v = self.to_sketch_mm(cx_mm, cy_mm, cz_mm); self.sm.CreateCircleByRadius(u * MM, v * MM, 0.0, float(d_mm) * 0.5 * MM); return self
    def _seg(self, method: str, u1: float, v1: float, u2: float, v2: float) -> "SketchContext":
        x1, y1 = self._xy(u1, v1); x2, y2 = self._xy(u2, v2)
        getattr(self.sm, method)(x1, y1, 0.0, x2, y2, 0.0); return self
    def line(self, u1: float, v1: float, u2: float, v2: float) -> "SketchContext": return self._seg("CreateLine", u1, v1, u2, v2)
    def centerline(self, u1: float, v1: float, u2: float, v2: float) -> "SketchContext": return self._seg("CreateCenterLine", u1, v1, u2, v2)
    cline = centerline
    def poly(self, *coords: float | Sequence[float]) -> "SketchContext":
        seq = coords[0] if (len(coords) == 1 and isinstance(coords[0], (list, tuple))) else coords
        flat = [float(v) for item in seq for v in (item[:2] if isinstance(item, (list, tuple)) else (item,))]
        n = len(flat) // 2
        if n < 3 or len(flat) % 2 != 0: raise ValueError("poly requires at least 3 (u, v) points")
        for i in range(n): self.line(flat[2 * i], flat[2 * i + 1], flat[2 * ((i + 1) % n)], flat[2 * ((i + 1) % n) + 1])
        return self
    def rect(self, u1: float, v1: float, u2: float, v2: float) -> "SketchContext": return self.poly(u1, v1, u2, v1, u2, v2, u1, v2)
    def rect_center(self, uc: float, vc: float, w: float, h: float) -> "SketchContext": return self.rect(uc - w * 0.5, vc - h * 0.5, uc + w * 0.5, vc + h * 0.5)
    def circle(self, u: float, v: float, d: float) -> "SketchContext": x, y = self._xy(u, v); self.sm.CreateCircleByRadius(x, y, 0.0, float(d) * 0.5 * MM); return self
    def arc(self, uc: float, vc: float, u1: float, v1: float, u2: float, v2: float, direction: int = 1) -> "SketchContext":
        xc, yc = self._xy(uc, vc); x1, y1 = self._xy(u1, v1); x2, y2 = self._xy(u2, v2)
        self.sm.CreateArc(xc, yc, 0.0, x1, y1, 0.0, x2, y2, 0.0, arc_dir(self.plane_idx, direction)); return self
    def slot(self, u1: float, v1: float, u2: float, v2: float, w: float) -> "SketchContext":
        dx, dy = u2 - u1, v2 - v1
        if (length := math.hypot(dx, dy)) <= 1e-9: raise ValueError("slot endpoints must be distinct")
        nx, ny = -dy / length * w * 0.5, dx / length * w * 0.5
        return self.line(u1 + nx, v1 + ny, u2 + nx, v2 + ny).line(u2 - nx, v2 - ny, u1 - nx, v1 - ny).arc(u2, v2, u2 - nx, v2 - ny, u2 + nx, v2 + ny).arc(u1, v1, u1 + nx, v1 + ny, u1 - nx, v1 - ny)
    def rrect(self, u1: float, v1: float, u2: float, v2: float, r: float) -> "SketchContext":
        return self.line(u1 + r, v1, u2 - r, v1).line(u2, v1 + r, u2, v2 - r).line(u2 - r, v2, u1 + r, v2).line(u1, v2 - r, u1, v1 + r).arc(u2 - r, v1 + r, u2 - r, v1, u2, v1 + r).arc(u2 - r, v2 - r, u2, v2 - r, u2 - r, v2).arc(u1 + r, v2 - r, u1 + r, v2, u1, v2 - r).arc(u1 + r, v1 + r, u1, v1 + r, u1 + r, v1)
    def spline(self, pts: Sequence[Sequence[float]]) -> "SketchContext":
        if self.sm.CreateSpline2(variant_r8_array([c for pt in pts for c in (*self._xy(pt[0], pt[1]), 0.0)]), True) is None: raise RuntimeError("CreateSpline2 returned None")
        return self
    def hex(self, uc: float, vc: float, s: float) -> "SketchContext":
        r = float(s) / math.sqrt(3.0)
        return self.poly([c for i in range(6) for c in (uc + r * math.cos(math.pi / 6.0 + i * math.pi / 3.0), vc + r * math.sin(math.pi / 6.0 + i * math.pi / 3.0))])
    def _add_dim(self, method: str, u_mm: float, v_mm: float, value_mm: float | None, name: str | None) -> Any:
        x, y = self._xy(u_mm, v_mm)
        if (dd := getattr(self.doc, method)(x, y, 0.0)) is None or (dim := dd.GetDimension2(0)) is None: raise RuntimeError("Dimension creation returned None")
        if name: dim.Name = name
        return _set_dim_value(dim, value_mm) if value_mm is not None else dim
    def dim_horizontal(self, u_mm: float, v_mm: float, value_mm: float | None = None, name: str | None = None) -> Any: return self._add_dim("AddHorizontalDimension2", u_mm, v_mm, value_mm, name)
    def dim_vertical(self, u_mm: float, v_mm: float, value_mm: float | None = None, name: str | None = None) -> Any: return self._add_dim("AddVerticalDimension2", u_mm, v_mm, value_mm, name)
    def dim_diameter(self, u_mm: float, v_mm: float, value_mm: float | None = None, name: str | None = None) -> Any: return self._add_dim("AddDiameterDimension2", u_mm, v_mm, value_mm, name)

    def finish_sketch(self, name: str | None = None) -> Any:
        self.sm.AddToDB = False; active = get_val(self.sm, "ActiveSketch")
        call_method(self.sm, "InsertSketch", True); call_method(self.doc, "ClearSelection2", True)
        sk = active if active is not None else self.builder.last_feature()
        if sk is None or feature_type(sk) != "ProfileFeature": raise RuntimeError("Sketch was not created (ProfileFeature missing)")
        if name: sk.Name = name
        return sk
    def close(self) -> None:
        self.sm.AddToDB = False
        if get_val(self.sm, "ActiveSketch") is not None: call_method(self.sm, "InsertSketch", True)
        call_method(self.doc, "ClearSelection2", True)
    def _end_for_feature(self, scope_body: Any = None) -> Any:
        sk = self.finish_sketch()
        if not call_method(sk, "Select2", False, 0): raise RuntimeError(f"Failed to select finished sketch {get_val(sk, 'Name')}")
        if scope_body is not None:
            sd = get_val(get_val(self.doc, "SelectionManager"), "CreateSelectData"); sd.Mark = 8
            if not call_method(scope_body, "Select2", True, sd): raise RuntimeError(f"Failed to select scope body {getattr(scope_body, 'Name', '?')} with Mark=8")
        return sk
    def extrude(self, depth_mm: float, dir: int = 1, merge: bool = True, name: str | None = None) -> Any:
        if depth_mm <= 0: raise ValueError(f"extrude depth_mm must be > 0, got {depth_mm}")
        self._end_for_feature(); v0, ec = self.builder._cur_vol(), (com_safe.SW_END_COND_MID_PLANE if dir == 0 else com_safe.SW_END_COND_BLIND)
        feat = get_val(self.doc, "FeatureManager").FeatureExtrusion3(True, False, dir < 0, ec, 0, float(depth_mm) * MM, 0.0, False, False, False, False, 0.0, 0.0, False, False, False, False, bool(merge), True, True, com_safe.SW_START_SKETCH_PLANE, 0.0, False)
        return self.builder.check_feature(feat, v0, 1, name=name, label=f"extrude {depth_mm}mm")
    def _cut(self, sd_single: bool, flip: bool, t1: int, t2: int, depth_m: float, scope_body: Any, name: str | None, label: str) -> Any:
        self._end_for_feature(scope_body); v0 = self.builder._cur_vol()
        feat = get_val(self.doc, "FeatureManager").FeatureCut4(sd_single, False, flip, t1, t2, depth_m, 0.0, False, False, False, False, 0.0, 0.0, False, False, False, False, False, True, scope_body is None, False, False, False, com_safe.SW_START_SKETCH_PLANE, 0.0, False, False)
        return self.builder.check_feature(feat, v0, -1, name=name, label=label)
    def cut(self, depth_mm: float, dir: int = 1, scope_body: Any = None, name: str | None = None) -> Any:
        if depth_mm <= 0: raise ValueError(f"cut depth_mm must be > 0, got {depth_mm}")
        return self._cut(True, dir > 0, com_safe.SW_END_COND_MID_PLANE if dir == 0 else com_safe.SW_END_COND_BLIND, 0, float(depth_mm) * MM, scope_body, name, f"cut {depth_mm}mm")
    def cut_thru(self, dir: int = 0, scope_body: Any = None, name: str | None = None) -> Any:
        ta, sd_single = com_safe.SW_END_COND_THROUGH_ALL, (dir != 0)
        return self._cut(sd_single, dir > 0, ta, 0 if sd_single else ta, 0.0, scope_body, name, "cut_thru")
    def revolve(self, cut: bool = False, merge: bool = True, angle_deg: float = 360.0, name: str | None = None) -> Any:
        if not (0.0 < angle_deg <= 360.0): raise ValueError(f"revolve angle_deg must be in (0, 360], got {angle_deg}")
        self._end_for_feature(); v0 = self.builder._cur_vol()
        feat = get_val(self.doc, "FeatureManager").FeatureRevolve2(True, True, False, bool(cut), False, False, com_safe.SW_END_COND_BLIND, 0, math.radians(angle_deg), 0.0, False, False, 0.0, 0.0, 0, 0.0, 0.0, bool(merge), True, True)
        return self.builder.check_feature(feat, v0, -1 if cut else 1, name=name, label="revolve_cut" if cut else "revolve")

class PartBuilder:
    """High-level SolidWorks 2021-2026 part modeling builder enforcing 3-line checks."""
    def __init__(self, sw_app: Any, doc: Any = None) -> None:
        self.sw_app, self.doc, self._planes_cache, self._last_vol = sw_app, doc, None, None

    def new_part(self) -> Any:
        tpl = compat.resolve_default_template(self.sw_app, "part")
        if (doc := self.sw_app.NewDocument(tpl, 0, 0, 0)) is None:
            raise RuntimeError(f"NewDocument returned None for part template: {tpl}")
        doc.SetUserPreferenceIntegerValue(com_safe.SW_PREF_INT_UNITS_LINEAR, com_safe.SW_LENGTH_UNIT_MM)
        self.doc, self._planes_cache, self._last_vol = doc, None, 0.0
        for oa, fa in com_safe._UI_FLAGS:
            with suppress(Exception):
                if (owner := get_val(doc, oa)) is not None: setattr(owner, fa, False)
        return doc

    def _require_doc(self) -> Any:
        if self.doc is None: raise RuntimeError("No active part document; call new_part() first")
        return self.doc

    def _cur_vol(self) -> float: return self._last_vol if self._last_vol is not None else self.volume_mm3()

    def planes(self) -> list[Any]:
        doc = self._require_doc()
        if self._planes_cache is not None and len(self._planes_cache) == 3: return self._planes_cache
        out = []
        for feat in iter_features(doc):
            if feature_type(feat) == "RefPlane":
                out.append(feat)
                if len(out) == 3: break
        if len(out) < 3: raise RuntimeError(f"Expected 3 standard RefPlane features, found {len(out)}")
        self._planes_cache = out
        return out

    def plane(self, idx: int, offset_mm: float = 0.0) -> Any:
        if not (0 <= idx <= 2): raise ValueError(f"Standard plane idx must be 0 (Front), 1 (Top), or 2 (Right); got {idx}")
        base = self.planes()[idx]
        if abs(offset_mm) < 1e-9: return base
        doc = self._require_doc(); doc.ClearSelection2(True)
        if not base.Select2(False, 0): raise RuntimeError(f"Failed to select plane idx={idx}")
        c = com_safe.SW_REF_PLANE_DISTANCE | (com_safe.SW_REF_PLANE_OPTION_FLIP if offset_mm < 0 else 0)
        if (rp := get_val(doc, "FeatureManager").InsertRefPlane(c, abs(float(offset_mm)) * MM, 0, 0.0, 0, 0.0)) is None:
            raise RuntimeError(f"InsertRefPlane failed idx={idx} offset_mm={offset_mm}")
        return rp

    def sketch(self, plane_idx: int, offset_mm: float = 0.0) -> SketchContext: self._require_doc(); return SketchContext(self, plane_idx=plane_idx, offset_mm=offset_mm)
    def sketch_xy(self, z_mm: float = 0.0) -> SketchContext: return self.sketch(0, z_mm)
    def sketch_xz(self, y_mm: float = 0.0) -> SketchContext: return self.sketch(1, y_mm)
    def sketch_yz(self, x_mm: float = 0.0) -> SketchContext: return self.sketch(2, x_mm)
    def sketch_on_face(self, face: Any) -> SketchContext: self._require_doc(); return SketchContext(self, face=face)
    def sketch_on_plane(self, ref_plane: Any) -> SketchContext: self._require_doc(); return SketchContext(self, ref_plane=ref_plane)
    def edit_sketch(self, sketch_feat: Any, plane_idx: int = 0) -> SketchContext: self._require_doc(); return SketchContext(self, plane_idx=plane_idx, edit_sketch=sketch_feat)

    def last_feature(self) -> Any:
        last = None
        for last in iter_features(self._require_doc()): pass
        return last

    def volume_mm3(self) -> float: return com_safe.doc_volume_mm3(self._require_doc())

    def bodies(self, visible_only: bool = True) -> list[Any]: return to_list(self._require_doc().GetBodies2(com_safe.SW_BODY_SOLID, bool(visible_only)))
    def body_count(self) -> int: return len(self.bodies(True))

    def _is_orphan(self, feat: Any) -> bool:
        return feature_type(feat) == "ProfileFeature" and not to_list(get_val(feat, "GetChildren")) and not (bool(s[0]) if (s := to_list(feat.IsSuppressed2(com_safe.SW_IN_THIS_CONFIGURATION, None))) else False)

    def orphan_sketches(self) -> list[str]:
        return [str(get_val(f, "Name")) for f in iter_features(self._require_doc()) if self._is_orphan(f)]

    def check_feature(self, feat: Any, v0: float, vol_dir: int, name: str | None = None, label: str = "feature", tol: float = 1e-3) -> Any:
        if feat is None: raise RuntimeError(f"{label} failed: returned None")
        warn = byref_bool(False)
        if (err := int(feat.GetErrorCode2(warn))) != 0 or bool(warn.value): raise RuntimeError(f"{label} rebuild error={err} warning={bool(warn.value)}")
        v1 = self.volume_mm3()
        if (vol_dir > 0 and v1 <= v0 + tol) or (vol_dir < 0 and v1 >= v0 - tol) or (vol_dir == 0 and abs(v1 - v0) <= tol):
            raise RuntimeError(f"{label} failed volume check (dir={vol_dir}, v0={v0:.4f}, v1={v1:.4f} mm3)")
        self._last_vol = v1
        if name: feat.Name = name
        return feat

    def turn_solid(self, axis: str, profile_pts: Sequence[float], cut: bool = False, merge: bool = True, name: str | None = None) -> Any:
        ax = str(axis).strip().upper()
        if len(profile_pts) < 6 or len(profile_pts) % 2 != 0 or ax not in ("X", "Y", "Z"): raise ValueError(f"Invalid turn_solid args (axis={axis!r})")
        pts = [float(v) for v in profile_pts]; amin, amax = min(pts[0::2]), max(pts[0::2])
        sk = self.sketch(2 if ax == "Z" else 0)
        if ax == "Y": sk.centerline(0.0, amin - 10.0, 0.0, amax + 10.0).poly([c for i in range(0, len(pts), 2) for c in (pts[i + 1], pts[i])])
        else: sk.centerline(amin - 10.0, 0.0, amax + 10.0, 0.0).poly(pts)
        return sk.revolve(cut=cut, merge=merge, name=name)

    def turn_steps(self, axis: str, a0: float, *segs: float | tuple[float, float], cut: bool = False, merge: bool = True, name: str | None = None) -> Any:
        return self.turn_solid(axis, turn_steps_profile(a0, *segs), cut=cut, merge=merge, name=name)

    def _entities(self, attr: str):
        for body in self.bodies(True):
            yield from to_list(get_val(body, attr))

    def find_planar_faces(self, normal_axis: str, level_mm: float, tol: float = 0.05, normal_sign: int = 0) -> list[Any]:
        a, hits = _axis_index(normal_axis), []
        for face in self._entities("GetFaces"):
            if (surf := get_val(face, "GetSurface")) is not None and bool(get_val(surf, "IsPlane")):
                p = [float(v) for v in to_list(get_val(surf, "PlaneParams"))]
                if len(p) >= 6 and abs(abs(p[a]) - 1.0) <= 1e-5 and abs(p[3 + a] / MM - float(level_mm)) <= tol:
                    out_s = p[a] * (-1.0 if bool(get_val(face, "FaceInSurfaceSense")) else 1.0)
                    if normal_sign == 0 or ((out_s > 0) == (normal_sign > 0)): hits.append((face, float(get_val(face, "GetArea"))))
        return [item[0] for item in sorted(hits, key=lambda x: x[1], reverse=True)]

    def find_planar_face(self, normal_axis: str, level_mm: float, tol: float = 0.05, normal_sign: int = 0) -> Any:
        if not (faces := self.find_planar_faces(normal_axis, level_mm, tol=tol, normal_sign=normal_sign)):
            raise RuntimeError(f"Planar face not found (axis={normal_axis}, level={level_mm}±{tol}mm)")
        return faces[0]

    def circular_edges(self, specs: Sequence[Sequence[float]], tol: float = 0.05) -> list[Any]:
        parsed, found = [(float(s[0]), float(s[1]), float(s[2]), float(s[3])) for s in specs], []
        for edge in self._entities("GetEdges"):
            if (curve := get_val(edge, "GetCurve")) is not None and bool(get_val(curve, "IsCircle")):
                p = [float(v) for v in to_list(get_val(curve, "CircleParams"))]
                if len(p) >= 7 and any(abs(p[0] / MM - cx) < tol and abs(p[1] / MM - cy) < tol and abs(p[2] / MM - cz) < tol and abs(p[6] / MM - r) < tol for cx, cy, cz, r in parsed):
                    found.append(edge)
        return found

    def axis_from_cylinder(self, axis: str, u_mm: float, v_mm: float, r_mm: float, name: str = "RefAxis", tol: float = 0.01) -> Any:
        a, hit = _axis_index(axis), None
        for face in self._entities("GetFaces"):
            if (surf := get_val(face, "GetSurface")) is not None and bool(get_val(surf, "IsCylinder")):
                p = [float(v) for v in to_list(get_val(surf, "CylinderParams"))]
                if len(p) >= 7 and abs(abs(p[3 + a]) - 1.0) <= 1e-6:
                    uv = (p[1], p[2]) if a == 0 else ((p[2], p[0]) if a == 1 else (p[0], p[1]))
                    if abs(uv[0] / MM - float(u_mm)) < tol and abs(uv[1] / MM - float(v_mm)) < tol and abs(p[6] / MM - float(r_mm)) < tol: hit = face; break
        if hit is None: raise RuntimeError(f"Cylinder face not found (axis={axis}, uv=({u_mm},{v_mm}), r={r_mm})")
        doc = self._require_doc(); doc.ClearSelection2(True)
        ok = bool(call_method(hit, "Select4", False, empty_dispatch())) and bool(call_method(doc, "InsertAxis2", True))
        feat = self.last_feature(); call_method(doc, "ClearSelection2", True)
        if not ok or feat is None or feature_type(feat) != "RefAxis": raise RuntimeError(f"InsertAxis2 failed for {name}")
        if name: feat.Name = name
        return feat

    def _select_edges(self, doc: Any, edges: Sequence[Any], mark: int, label: str) -> None:
        sd = get_val(get_val(doc, "SelectionManager"), "CreateSelectData"); sd.Mark = mark
        for i, e in enumerate(edges):
            if not call_method(e, "Select4", i > 0, sd): raise RuntimeError(f"Failed to select edge #{i + 1} for {label}")
    def _select_direction(self, target: Any, append: bool, mark: int) -> None:
        if hasattr(target, "GetTypeName2"):
            if not call_method(target, "Select2", append, int(mark)): raise RuntimeError(f"Failed to select direction feature {get_val(target, 'Name')}")
            return
        sd = get_val(get_val(self._require_doc(), "SelectionManager"), "CreateSelectData"); sd.Mark = int(mark)
        if not call_method(target, "Select4", append, sd): raise RuntimeError(f"Failed to select direction entity with Mark={mark}")
    def _select_seeds(self, seeds: Sequence[Any], mark: int, append_first: bool = True) -> None:
        for i, s in enumerate(seeds):
            if not call_method(s, "Select2", append_first or (i > 0), mark): raise RuntimeError(f"Failed to select seed {get_val(s, 'Name')} with Mark={mark}")
    def _sel_feature(self, label: str, vol_dir: int, name: str | None, fn: Callable[[Any, Any], Any], tol: float = 1e-3) -> Any:
        doc, v0 = self._require_doc(), self._cur_vol(); doc.ClearSelection2(True)
        try: return self.check_feature(fn(doc, get_val(doc, "FeatureManager")), v0, vol_dir, name=name, label=label, tol=tol)
        finally: call_method(doc, "ClearSelection2", True)
    def chamfer(self, edges: Sequence[Any], dist_mm: float, angle_deg: float = 45.0, tangent_prop: bool = True, name: str | None = None) -> Any:
        if dist_mm <= 0 or not (0.0 < angle_deg < 90.0) or not edges: raise ValueError(f"Invalid chamfer parameters dist={dist_mm}, angle={angle_deg}")
        opts = com_safe.SW_CHAMFER_KEEP_FEATURE | (com_safe.SW_CHAMFER_TANGENT_PROPAGATION if tangent_prop else 0)
        return self._sel_feature(f"chamfer C{dist_mm}", -1, name, lambda doc, fm: (self._select_edges(doc, edges, 0, "chamfer"), call_method(fm, "InsertFeatureChamfer", opts, com_safe.SW_CHAMFER_ANGLE_DISTANCE, float(dist_mm) * MM, math.radians(angle_deg), 0.0, 0.0, 0.0, 0.0))[1], tol=1e-4)
    def fillet(self, edges: Sequence[Any], radius_mm: float, name: str | None = None) -> Any:
        if radius_mm <= 0 or not edges: raise ValueError(f"Invalid fillet parameters radius_mm={radius_mm}")
        opts = com_safe.SW_FILLET_PROPAGATE | com_safe.SW_FILLET_UNIFORM_RADIUS | com_safe.SW_FILLET_ATTACH_EDGES | com_safe.SW_FILLET_KEEP_FEATURES
        return self._sel_feature(f"fillet R{radius_mm}", 0, name, lambda doc, fm: (self._select_edges(doc, edges, 1, "fillet"), call_method(fm, "FeatureFillet3", opts, float(radius_mm) * MM, 0.0, 0.0, 0.0, 0.0, 0.0, None, None, None, None, None, None, None))[1])
    def linear_pattern(self, seeds: Sequence[Any], dir1: Any, count1: int, spacing1_mm: float, reverse1: bool = False, dir2: Any = None, count2: int = 1, spacing2_mm: float = 0.0, reverse2: bool = False, name: str | None = None) -> Any:
        two_dir = dir2 is not None and count2 > 1
        if not seeds or count1 < 2 or spacing1_mm <= 0 or (two_dir and spacing2_mm <= 0): raise ValueError("Invalid linear_pattern arguments")
        def _build(_doc: Any, fm: Any) -> Any:
            self._select_direction(dir1, False, 1)
            if two_dir: self._select_direction(dir2, True, 2)
            self._select_seeds(seeds, 4)
            try:
                return call_method(fm, "FeatureLinearPattern5", int(count1), float(spacing1_mm) * MM, int(count2) if two_dir else 1, float(spacing2_mm) * MM if two_dir else 0.01, bool(reverse1), bool(reverse2), "", "", False, False, False, False, False, False, False, False, False, False, 0, 0, False, False)
            except AttributeError:
                return call_method(fm, "FeatureLinearPattern4", int(count1), float(spacing1_mm) * MM, int(count2) if two_dir else 1, float(spacing2_mm) * MM if two_dir else 0.01, bool(reverse1), bool(reverse2), "", "", False, False, False, False, False, False, False, False, False, False, 0, 0)
        return self._sel_feature("linear_pattern", 0, name, _build)
    def circular_pattern(self, seeds: Sequence[Any], axis_or_face: Any, count: int, total_angle_deg: float = 360.0, equal_spacing: bool = True, reverse: bool = False, name: str | None = None) -> Any:
        if not seeds or count < 2 or not (0.0 < total_angle_deg <= 360.0): raise ValueError("Invalid circular_pattern arguments")
        def _build(_d: Any, fm: Any) -> Any:
            self._select_direction(axis_or_face, False, 1); self._select_seeds(seeds, 4)
            try: return call_method(fm, "FeatureCircularPattern4", int(count), math.radians(total_angle_deg), bool(reverse), "", False, bool(equal_spacing), False)
            except AttributeError: return call_method(fm, "FeatureCircularPattern5", int(count), math.radians(total_angle_deg), bool(reverse), "", False, bool(equal_spacing), False, False, False, False, 1, 0.0, "", False)
        return self._sel_feature("circular_pattern", 0, name, _build)
    def mirror(self, seeds: Sequence[Any], mirror_plane_or_face: Any, geometry_pattern: bool = False, name: str | None = None) -> Any:
        if not seeds: raise ValueError("mirror requires at least one seed feature")
        return self._sel_feature("mirror", 0, name, lambda _d, fm: (self._select_seeds(seeds, 1, append_first=False), self._select_direction(mirror_plane_or_face, True, 2), call_method(fm, "InsertMirrorFeature2", False, bool(geometry_pattern), True, False, 0))[2])
    def named_dim(self, feature: Any, raw_dim_name: str, new_name: str, value_mm: float) -> Any:
        feat_name = get_val(feature, "Name") if hasattr(feature, "Name") else str(feature)
        if (dim := self._require_doc().Parameter(f"{raw_dim_name}@{feat_name}")) is None: raise RuntimeError(f"Dimension not found: {raw_dim_name}@{feat_name}")
        dim.Name = new_name; return _set_dim_value(dim, value_mm, label=f"{new_name}@{feat_name}")
    def set_prop(self, name: str, value: Any) -> None: set_props(self._require_doc(), {name: value})
    def set_props(self, props: dict[str, Any]) -> None: set_props(self._require_doc(), props)

    def set_material(self, material_name: str, mat_db: str | None = None) -> None:
        db = mat_db or ""
        if not db:
            with suppress(Exception):
                sw_dir = Path(str(get_val(self.sw_app, "GetExecutablePath")))
                sw_dir = sw_dir.parent if sw_dir.suffix.lower() == ".exe" else sw_dir
                roots = [sw_dir / "lang"]
                if (pd := Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "SOLIDWORKS").is_dir():
                    roots.extend(pd / f"SOLIDWORKS {yr}" / "lang" for yr in reversed(compat.SUPPORTED_YEARS))
                for root in roots:
                    if root.is_dir() and (cands := list(root.glob("*/sldmaterials/solidworks materials.sldmat"))):
                        db = str(cands[0]); break
        self._require_doc().SetMaterialPropertyName2("", db, str(material_name))

    def validate_before_save(self, expected_body_count: int | None = None) -> None:
        doc = self._require_doc()
        if get_val(get_val(doc, "SketchManager"), "ActiveSketch") is not None:
            raise RuntimeError("Pre-save check failed: a sketch is still open (ActiveSketch is not None)")
        if expected_body_count is not None and (actual := self.body_count()) != int(expected_body_count):
            raise RuntimeError(f"Pre-save check failed: body_count={actual}, expected={expected_body_count}")
        orphans = []
        for feat in iter_features(doc):
            warn = byref_bool(False)
            if (err := int(feat.GetErrorCode2(warn))) != 0 or bool(warn.value):
                raise RuntimeError(f"Pre-save check failed: feature '{get_val(feat, 'Name')}' has error={err}, warning={bool(warn.value)}")
            if self._is_orphan(feat): orphans.append(str(get_val(feat, "Name")))
        if orphans: raise RuntimeError(f"Pre-save check failed: orphan sketches present: {orphans}")

    def save(self, path: str | Path, expected_body_count: int | None = None, props: dict[str, Any] | None = None, close: bool = True) -> str:
        doc = self._require_doc()
        self.validate_before_save(expected_body_count=expected_body_count)
        set_props(doc, props)
        saved = com_safe.save_as(doc, path, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=self.sw_app)
        if close:
            com_safe.close_doc(self.sw_app, doc)
            self.doc = self._planes_cache = self._last_vol = None
        else:
            ensure_graphics_on(doc)
        return saved
