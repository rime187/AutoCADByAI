"""SolidWorks 2021-2026 rigid-transform (Xf) and mate-based assembly builders."""
from __future__ import annotations

import math
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Sequence

from . import com_safe, compat
from .com_safe import MM, byref_i4, call_method, empty_dispatch, get_val, iter_features, set_props, to_list, variant_bstr_array, variant_r8_array

_AXIS_MAP = {"+X": (1., 0., 0.), "-X": (-1., 0., 0.), "+Y": (0., 1., 0.), "-Y": (0., -1., 0.), "+Z": (0., 0., 1.), "-Z": (0., 0., -1.)}
_DIR_TABLE = {
    "+Z": ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.)), "-Z": ((1., 0., 0.), (0., -1., 0.), (0., 0., -1.)),
    "+X": ((0., 0., -1.), (0., 1., 0.), (1., 0., 0.)), "-X": ((0., 0., 1.), (0., 1., 0.), (-1., 0., 0.)),
    "+Y": ((1., 0., 0.), (0., 0., -1.), (0., 1., 0.)), "-Y": ((1., 0., 0.), (0., 0., 1.), (0., -1., 0.)),
}

def _dot(a: Sequence[float], b: Sequence[float]) -> float: return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(a[2]) * float(b[2])
def _cross(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (float(a[1]) * float(b[2]) - float(a[2]) * float(b[1]), float(a[2]) * float(b[0]) - float(a[0]) * float(b[2]), float(a[0]) * float(b[1]) - float(a[1]) * float(b[0]))

class Xf:
    """Rigid 3D transform in mm matching SolidWorks MathTransform.ArrayData row-vector layout."""
    def __init__(self, x_axis: Sequence[float] = (1., 0., 0.), y_axis: Sequence[float] = (0., 1., 0.), z_axis: Sequence[float] = (0., 0., 1.), tx: float = 0.0, ty: float = 0.0, tz: float = 0.0) -> None:
        self.X, self.Y, self.Z = [float(v) for v in x_axis[:3]], [float(v) for v in y_axis[:3]], [float(v) for v in z_axis[:3]]
        self.tx, self.ty, self.tz = float(tx), float(ty), float(tz)

    @property
    def T(self) -> list[float]: return [self.tx, self.ty, self.tz]
    @classmethod
    def translate(cls, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> "Xf": return cls(tx=x, ty=y, tz=z)
    @classmethod
    def dir(cls, z_dir: str, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> "Xf":
        if (key := str(z_dir).strip().upper()) not in _DIR_TABLE: raise ValueError(f"Unsupported direction {z_dir!r}")
        return cls(*_DIR_TABLE[key], x, y, z)
    @classmethod
    def frame(cls, z_dir: str, y_dir: str, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> "Xf":
        zk, yk = str(z_dir).strip().upper(), str(y_dir).strip().upper()
        if zk not in _AXIS_MAP or yk not in _AXIS_MAP: raise ValueError(f"Unsupported axis direction ({z_dir!r}, {y_dir!r})")
        zv, yv = _AXIS_MAP[zk], _AXIS_MAP[yk]
        if abs(_dot(yv, zv)) > 1e-9: raise ValueError(f"y_dir={y_dir} and z_dir={z_dir} must be orthogonal")
        return cls(_cross(yv, zv), yv, zv, x, y, z)
    @classmethod
    def rot_z(cls, deg: float, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> "Xf":
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        return cls((c, s, 0.0), (-s, c, 0.0), (0.0, 0.0, 1.0), x, y, z)
    @classmethod
    def from_sw_array(cls, arr: Sequence[float]) -> "Xf":
        v = [float(x) for x in arr]
        if len(v) < 13: raise ValueError(f"Expected >= 13 elements in SolidWorks transform array, got {len(v)}")
        return cls(v[0:3], v[3:6], v[6:9], v[9] / MM, v[10] / MM, v[11] / MM)
    @classmethod
    def relative(cls, world: "Xf", parent_world: "Xf") -> "Xf":
        dt = (world.tx - parent_world.tx, world.ty - parent_world.ty, world.tz - parent_world.tz)
        return cls(parent_world.inv_vec(world.X), parent_world.inv_vec(world.Y), parent_world.inv_vec(world.Z), _dot(dt, parent_world.X), _dot(dt, parent_world.Y), _dot(dt, parent_world.Z))

    def vec(self, v: Sequence[float]) -> list[float]: return [v[0] * self.X[i] + v[1] * self.Y[i] + v[2] * self.Z[i] for i in range(3)]
    def inv_vec(self, w: Sequence[float]) -> list[float]: return [_dot(w, self.X), _dot(w, self.Y), _dot(w, self.Z)]
    def pt(self, p: Sequence[float]) -> list[float]: v = self.vec(p); return [v[0] + self.tx, v[1] + self.ty, v[2] + self.tz]
    def compose(self, parent: "Xf") -> "Xf": t = parent.pt(self.T); return Xf(parent.vec(self.X), parent.vec(self.Y), parent.vec(self.Z), t[0], t[1], t[2])
    def to_sw_array16(self) -> list[float]: return [*self.X, *self.Y, *self.Z, self.tx * MM, self.ty * MM, self.tz * MM, 1.0, 0.0, 0.0, 0.0]

def _new_asm_doc(sw_app: Any) -> Any:
    tpl = compat.resolve_default_template(sw_app, "assembly")
    if (doc := call_method(sw_app, "NewDocument", tpl, 0, 0, 0)) is None:
        raise RuntimeError(f"NewDocument returned None for assembly template: {tpl}")
    call_method(doc, "SetUserPreferenceIntegerValue", com_safe.SW_PREF_INT_UNITS_LINEAR, com_safe.SW_LENGTH_UNIT_MM)
    return doc

def _ensure_fixed(doc: Any, asm: Any) -> None:
    comps = to_list(call_method(asm, "GetComponents", True))
    if not (loose := [c for c in comps if not bool(get_val(c, "IsFixed"))]): return
    for c in loose:
        call_method(doc, "ClearSelection2", True); call_method(c, "Select4", False, empty_dispatch(), False); call_method(asm, "FixComponent")
    call_method(doc, "ClearSelection2", True)
    if (still := [str(get_val(c, "Name2")) for c in comps if not bool(get_val(c, "IsFixed"))]):
        raise RuntimeError(f"Components failed FixComponent readback verification: {still}")

class AssemblyBuilder:
    """Mode A: Rigid transform-based assembly using AddComponents3 + FixComponent readback."""
    def __init__(self, sw_app: Any) -> None: self.sw_app, self.items = sw_app, []
    def add(self, part_path: str | Path, xf: Xf | None = None) -> "AssemblyBuilder":
        self.items.append((str(Path(part_path).resolve()), xf if xf is not None else Xf.translate())); return self
    def add_xyz(self, part_path: str | Path, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> "AssemblyBuilder":
        return self.add(part_path, Xf.translate(x, y, z))

    def build_fixed(self, asm_path: str | Path, props: dict[str, Any] | None = None, close: bool = True) -> str:
        if not self.items: raise ValueError("AssemblyBuilder has no components to add")
        for p, _ in self.items:
            if not Path(p).is_file(): raise FileNotFoundError(f"Referenced component file not found: {p}")
        target = str(Path(asm_path).resolve())
        with (com_safe.doc_invisible(self.sw_app, com_safe.SW_DOC_ASSEMBLY) if close else nullcontext()) as invis:
            doc = _new_asm_doc(self.sw_app)
            with com_safe.fast_ui(self.sw_app, doc if not invis else None, suppress_graphics=not invis):
                for start in range(0, len(self.items), 400):
                    chunk = self.items[start : start + 400]
                    ins = to_list(call_method(doc, "AddComponents3", variant_bstr_array([p for p, _ in chunk]), variant_r8_array([v for _, xf in chunk for v in xf.to_sw_array16()]), variant_bstr_array([""] * len(chunk))))
                    if len(ins) != len(chunk): raise RuntimeError(f"AddComponents3 inserted {len(ins)}/{len(chunk)} components in {Path(target).name}")
                call_method(doc, "ClearSelection2", True)
                for comp in to_list(call_method(doc, "GetComponents", True)): call_method(comp, "Select4", True, empty_dispatch(), False)
                call_method(doc, "FixComponent"); call_method(doc, "ClearSelection2", True)
                _ensure_fixed(doc, doc)
                call_method(doc, "ForceRebuild3", True)  # Top-level rebuild only (avoid NeedsRegen on parts)
                set_props(doc, props)
                saved = com_safe.save_as(doc, target, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=self.sw_app, activate=not invis)
        com_safe.park_saved_doc(self.sw_app, doc, saved, close=close, visible=not invis)
        return saved

class MateAssemblyBuilder:
    """Mode B: Mate-based assembly using pre-opened OpenDoc6 + AddComponent5 + AddMate5."""
    def __init__(self, sw_app: Any, doc: Any, asm_path: str) -> None:
        self.sw_app, self.doc, self.asm_path = sw_app, doc, str(Path(asm_path).resolve())
        self.asm_name, self._opened_parts = Path(self.asm_path).stem, []

    @classmethod
    def create(cls, sw_app: Any, asm_path: str | Path, part_paths: Sequence[str | Path]) -> "MateAssemblyBuilder":
        opened = [com_safe.open_doc(sw_app, p, options=com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT) for p in part_paths]
        doc = _new_asm_doc(sw_app)
        inst = cls(sw_app, doc, com_safe.save_as(doc, asm_path, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=sw_app))
        inst._opened_parts = opened
        return inst

    def add(self, part_path: str | Path, xf: Xf | None = None) -> Any:
        xf_val, abs_part = (xf if xf is not None else Xf.translate()), str(Path(part_path).resolve())
        com_safe.activate_doc(self.sw_app, self.doc, self.asm_path)
        if (comp := call_method(self.doc, "AddComponent5", abs_part, 0, "", False, "", xf_val.tx * MM, xf_val.ty * MM, xf_val.tz * MM)) is None:
            raise RuntimeError(f"AddComponent5 returned None for {abs_part}")
        comp.Transform2 = call_method(get_val(self.sw_app, "GetMathUtility"), "CreateTransform", variant_r8_array(xf_val.to_sw_array16()))
        return comp

    def fix(self, comp: Any) -> None:
        com_safe.activate_doc(self.sw_app, self.doc, self.asm_path); call_method(self.doc, "ClearSelection2", True)
        if not call_method(comp, "Select4", False, empty_dispatch(), False): raise RuntimeError(f"Failed to select component {get_val(comp, 'Name2')} for FixComponent")
        call_method(self.doc, "FixComponent"); call_method(self.doc, "ClearSelection2", True)
        if not bool(get_val(comp, "IsFixed")): raise RuntimeError(f"Component {get_val(comp, 'Name2')} remained unfixed after FixComponent")

    def entity_sel(self, comp: Any, entity: str, sel_type: str) -> tuple[str, str]: return (f"{entity}@{get_val(comp, 'Name2')}@{self.asm_name}", str(sel_type))

    def _mates(self) -> list[Any]:
        out = []
        for feat in iter_features(self.doc):
            if get_val(feat, "GetTypeName2") == "MateGroup":
                sub = get_val(feat, "GetFirstSubFeature")
                while sub is not None: out.append(sub); sub = get_val(sub, "GetNextSubFeature")
        return out

    def add_mate(self, mate_type: int, selections: Sequence[tuple[str, str]], name: str | None = None, align: int = com_safe.SW_MATE_ALIGN_CLOSEST, flip: bool = False, dist_mm: float = 0.0, angle_rad: float = 0.0, num: float = 1.0, den: float = 1.0) -> Any:
        if len(selections) < 2: raise ValueError("add_mate requires at least 2 (id, type) selections")
        com_safe.activate_doc(self.sw_app, self.doc, self.asm_path); call_method(self.doc, "ClearSelection2", True)
        ext = get_val(self.doc, "Extension")
        for idx, (sid, stype) in enumerate(selections):
            if not call_method(ext, "SelectByID2", sid, stype, 0.0, 0.0, 0.0, idx > 0, 1, empty_dispatch(), 0):
                call_method(self.doc, "ClearSelection2", True); raise RuntimeError(f"SelectByID2 failed for mate selection {sid} [{stype}]")
        err, d, a = byref_i4(0), float(dist_mm) * MM, float(angle_rad)
        try:
            call_method(self.doc, "AddMate5", int(mate_type), int(align), bool(flip), d, d, d, float(num), float(den), a, a, a, False, False, 0, err)
            ok_code = int(err.value)
        except AttributeError:
            md = call_method(self.doc, "CreateMateData", int(mate_type))
            if md is None:
                call_method(self.doc, "ClearSelection2", True); raise RuntimeError(f"CreateMateData returned None for mate_type={mate_type}")
            for attr, val in (("MateAlignment", int(align)), ("FlipDimension", bool(flip)), ("Distance", d), ("Angle", a)):
                if hasattr(md, attr): setattr(md, attr, val)
            ok_code = com_safe.SW_ADD_MATE_NO_ERROR if call_method(self.doc, "CreateMate", md) is not None else 0
        call_method(self.doc, "ClearSelection2", True)
        if ok_code != com_safe.SW_ADD_MATE_NO_ERROR: raise RuntimeError(f"AddMate5 failed err={ok_code} (expected 1=NoError) for {name or mate_type}")
        if not (mates := self._mates()): raise RuntimeError(f"AddMate5 succeeded but no mate feature found for {name or mate_type}")
        if name: mates[-1].Name = name
        return mates[-1]

    def save(self, props: dict[str, Any] | None = None, close: bool = True) -> str:
        com_safe.activate_doc(self.sw_app, self.doc, self.asm_path); call_method(self.doc, "ForceRebuild3", True); set_props(self.doc, props)
        saved = com_safe.save_as(self.doc, self.asm_path, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=self.sw_app)
        if close: self.close()
        return saved

    def close(self) -> None:
        com_safe.close_doc(self.sw_app, self.doc)
        for p in self._opened_parts: com_safe.close_doc(self.sw_app, p)
        self._opened_parts.clear()
