"""Pure-logic unit tests for spec.schema.json, demo_spec.json, and sw_kit (SolidWorks 2021-2026)."""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sw_kit import DrawingBuilder, com_safe, compat, drawing, export, inspect, part, render, runner, session  # noqa: E402
from sw_kit.assembly import Xf  # noqa: E402


def _validate_against_schema(doc: object, schema: dict, root_schema: dict, path: str = "$") -> list[str]:
    """Minimal Draft 2020-12 JSON Schema validator for self-contained Python unit testing."""
    errors: list[str] = []
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref.startswith("#/$defs/"):
            def_name = ref.split("/", 2)[2]
            schema = root_schema["$defs"][def_name]

    expected_type = schema.get("type")
    if expected_type == "object":
        if not isinstance(doc, dict):
            return [f"{path}: expected object, got {type(doc).__name__}"]
        for req in schema.get("required", []):
            if req not in doc:
                errors.append(f"{path}: missing required key '{req}'")
        if "minProperties" in schema and len(doc) < schema["minProperties"]:
            errors.append(f"{path}: minProperties {schema['minProperties']} violated")
        props = schema.get("properties", {})
        addl = schema.get("additionalProperties", True)
        for k, v in doc.items():
            if k in props:
                errors.extend(_validate_against_schema(v, props[k], root_schema, f"{path}.{k}"))
            elif addl is False:
                errors.append(f"{path}: unexpected additional property '{k}'")
            elif isinstance(addl, dict):
                errors.extend(_validate_against_schema(v, addl, root_schema, f"{path}.{k}"))
    elif expected_type == "array":
        if not isinstance(doc, list):
            return [f"{path}: expected array, got {type(doc).__name__}"]
        if "minItems" in schema and len(doc) < schema["minItems"]:
            errors.append(f"{path}: minItems {schema['minItems']} violated")
        if "maxItems" in schema and len(doc) > schema["maxItems"]:
            errors.append(f"{path}: maxItems {schema['maxItems']} violated")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(doc):
                errors.extend(_validate_against_schema(item, item_schema, root_schema, f"{path}[{idx}]"))
    elif expected_type == "string":
        if not isinstance(doc, str):
            return [f"{path}: expected string, got {type(doc).__name__}"]
        if "minLength" in schema and len(doc) < schema["minLength"]:
            errors.append(f"{path}: minLength {schema['minLength']} violated")
        if "pattern" in schema and not re.match(schema["pattern"], doc):
            errors.append(f"{path}: pattern {schema['pattern']} mismatch for {doc!r}")
        if "const" in schema and doc != schema["const"]:
            errors.append(f"{path}: expected const {schema['const']!r}, got {doc!r}")
        if "enum" in schema and doc not in schema["enum"]:
            errors.append(f"{path}: expected one of {schema['enum']}, got {doc!r}")
    elif expected_type == "integer":
        if isinstance(doc, bool) or not isinstance(doc, int):
            return [f"{path}: expected integer, got {type(doc).__name__}"]
        if "minimum" in schema and doc < schema["minimum"]:
            errors.append(f"{path}: minimum {schema['minimum']} violated ({doc})")
    elif expected_type == "number":
        if isinstance(doc, bool) or not isinstance(doc, (int, float)) or not math.isfinite(float(doc)):
            return [f"{path}: expected finite number, got {doc!r}"]
        val = float(doc)
        if "exclusiveMinimum" in schema and val <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: exclusiveMinimum {schema['exclusiveMinimum']} violated ({val})")
        if "maximum" in schema and val > schema["maximum"]:
            errors.append(f"{path}: maximum {schema['maximum']} violated ({val})")
    elif expected_type == "boolean":
        if not isinstance(doc, bool):
            return [f"{path}: expected boolean, got {type(doc).__name__}"]
    return errors


class TestSchemaAndDemoSpec(unittest.TestCase):
    def test_schema_and_demo_spec_valid(self) -> None:
        schema_path = REPO_ROOT / "spec.schema.json"
        spec_path = REPO_ROOT / "tests" / "demo_spec.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        spec = json.loads(spec_path.read_text(encoding="utf-8"))

        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        errs = _validate_against_schema(spec, schema, schema)
        self.assertEqual(errs, [], f"Schema validation errors: {errs}")

        # Verify analytical geometry consistency in demo spec
        p = {k: v["value"] for k, v in spec["parameters"].items()}
        bracket_gross = p["base_w"] * p["base_d"] * p["base_t"] + p["base_w"] * p["wall_t"] * p["wall_h"]
        mount_holes_vol = 4.0 * math.pi * (p["mount_hole_d"] / 2.0) ** 2 * p["base_t"]
        bore_vol = math.pi * (p["bore_d"] / 2.0) ** 2 * p["wall_t"]
        bracket_net = bracket_gross - mount_holes_vol - bore_vol

        parts_by_id = {item["id"]: item for item in spec["parts"]}
        self.assertAlmostEqual(parts_by_id["bracket"]["expected"]["volume_mm3"]["target"], bracket_net, places=5)
        self.assertEqual(len(parts_by_id["bracket"]["expected"]["holes"]), 5)

        shaft_vol = math.pi * (
            (p["shaft_d1"] / 2.0) ** 2 * p["shaft_l1"]
            + (p["shaft_d2"] / 2.0) ** 2 * p["shaft_l2"]
            + (p["shaft_d3"] / 2.0) ** 2 * p["shaft_l3"]
        )
        self.assertAlmostEqual(parts_by_id["stepped_shaft"]["expected"]["volume_mm3"]["target"], shaft_vol, places=5)

        asm = spec["assemblies"][0]
        self.assertEqual(asm["expected"]["component_count"], 2)
        self.assertEqual(asm["expected"]["max_interferences"], 0)
        self.assertEqual(asm["expected"]["bbox_mm"]["y"], 92.0)

        # Reject invalid spec missing required field
        bad = json.loads(spec_path.read_text(encoding="utf-8"))
        del bad["meta"]["units"]
        self.assertTrue(_validate_against_schema(bad, schema, schema))


class TestXfAndPartMath(unittest.TestCase):
    def test_xf_dir_and_shaft_placement(self) -> None:
        xf = Xf.dir("-Y", 0.0, 52.0, 42.0)
        arr = xf.to_sw_array16()
        self.assertEqual(len(arr), 16)
        self.assertEqual(arr[0:3], [1.0, 0.0, 0.0])
        self.assertEqual(arr[3:6], [0.0, 0.0, 1.0])
        self.assertEqual(arr[6:9], [0.0, -1.0, 0.0])
        self.assertAlmostEqual(arr[9], 0.0)
        self.assertAlmostEqual(arr[10], 0.052)
        self.assertAlmostEqual(arr[11], 0.042)
        self.assertEqual(arr[12], 1.0)

        # Shaft shoulder Z=24 maps to Y_world=28 (flush against bracket wall face Y=28)
        self.assertEqual(xf.pt((0.0, 0.0, 24.0)), [0.0, 28.0, 42.0])
        # Shaft tip Z=70 maps to Y_world=-18
        self.assertEqual(xf.pt((0.0, 0.0, 70.0)), [0.0, -18.0, 42.0])

    def test_all_dir_axes_are_proper_rotations(self) -> None:
        for d in ("+X", "-X", "+Y", "-Y", "+Z", "-Z"):
            xf = Xf.dir(d, 10.0, -20.0, 30.0)
            x, y, z = xf.X, xf.Y, xf.Z
            # Determinant X . (Y x Z) == +1
            cx = y[1] * z[2] - y[2] * z[1]
            cy = y[2] * z[0] - y[0] * z[2]
            cz = y[0] * z[1] - y[1] * z[0]
            det = x[0] * cx + x[1] * cy + x[2] * cz
            self.assertAlmostEqual(det, 1.0, places=9)

            rt = Xf.from_sw_array(xf.to_sw_array16())
            self.assertAlmostEqual(rt.tx, 10.0, places=9)
            self.assertAlmostEqual(rt.ty, -20.0, places=9)
            self.assertAlmostEqual(rt.tz, 30.0, places=9)

    def test_xf_rot_z_frame_and_relative(self) -> None:
        parent = Xf.rot_z(90.0, 100.0, 200.0, 300.0)
        child_local = Xf.frame("+X", "+Z", 10.0, 0.0, 5.0)
        world = child_local.compose(parent)
        recovered = Xf.relative(world, parent)
        for a, b in zip(child_local.to_sw_array16(), recovered.to_sw_array16()):
            self.assertAlmostEqual(a, b, places=9)

    def test_plane_mapping_and_turn_steps(self) -> None:
        self.assertEqual(part.plane_to_sketch_mm(0, 10.0, 20.0), (10.0, 20.0))
        self.assertEqual(part.plane_to_sketch_mm(1, 10.0, 20.0), (10.0, -20.0))
        self.assertEqual(part.plane_to_sketch_mm(2, 10.0, 20.0), (-10.0, 20.0))
        self.assertEqual(part.arc_dir(0, 1), 1)
        self.assertEqual(part.arc_dir(1, 1), -1)
        self.assertEqual(part.arc_dir(2, 1), -1)

        prof = part.turn_steps_profile(0.0, (24.0, 20.0), (16.0, 30.0), (30.0, 16.0))
        self.assertEqual(
            prof,
            [
                0.0, 0.0,
                0.0, 10.0,
                24.0, 10.0,
                24.0, 15.0,
                40.0, 15.0,
                40.0, 8.0,
                70.0, 8.0,
                70.0, 0.0,
            ],
        )


class TestStepCheck(unittest.TestCase):
    def test_decode_step_x2_and_apostrophe(self) -> None:
        raw = r"\X2\6D4B8BD590E84EF6\X0\_O''Ring"
        self.assertEqual(export.decode_step_string(raw), "测试部件_O'Ring")

    def test_verify_step_part_and_assembly_identity(self) -> None:
        step_text = (
            "ISO-10303-21;\n"
            "HEADER;\nENDSEC;\nDATA;\n"
            "#1=PRODUCT('bracket_shaft_asm','bracket_shaft_asm','',(#2));\n"
            "#3=PRODUCT('bracket','bracket','',(#2));\n"
            "#4=PRODUCT('stepped_shaft_Default','stepped_shaft_Default','',(#2));\n"
            "#10=MANIFOLD_SOLID_BREP('B1',#11);\n"
            "#20=MANIFOLD_SOLID_BREP('B2',#21);\n"
            "ENDSEC;\nEND-ISO-10303-21;\n"
        )
        res = export.verify_step_text(
            step_text,
            "bracket_shaft_asm",
            references=[("bracket", "Default"), ("stepped_shaft", "Default")],
            is_assembly=True,
        )
        self.assertTrue(res["passed"], res["summary"])
        self.assertEqual(res["brep_count"], 2)

        # Wrong root name must fail
        bad_root = export.verify_step_text(
            step_text,
            "other_asm",
            references=[("bracket", "Default")],
            is_assembly=True,
        )
        self.assertFalse(bad_root["passed"])

        # Multi-config ambiguity: if stepped_shaft has 2 configs referenced, bare 'stepped_shaft' must NOT satisfy
        multi_cfg_step = (
            "ISO-10303-21;\nDATA;\n"
            "#1=PRODUCT('asm','asm','',(#2));\n"
            "#3=PRODUCT('pin','pin','',(#2));\n"
            "#10=MANIFOLD_SOLID_BREP('B1',#11);\n"
            "END-ISO-10303-21;\n"
        )
        bad_multi = export.verify_step_text(
            multi_cfg_step,
            "asm",
            references=[("pin", "CfgA"), ("pin", "CfgB")],
            is_assembly=True,
        )
        self.assertFalse(bad_multi["passed"])
        self.assertEqual(len(bad_multi["missing"]), 2)

        # Missing header or zero breps fails
        no_brep = export.verify_step_text("ISO-10303-21;\nPRODUCT('p','p','',());\n", "p", is_assembly=False)
        self.assertFalse(no_brep["passed"])
        bad_hdr = export.verify_step_text("NOT-ISO;\nPRODUCT('p','p','',());\nMANIFOLD_SOLID_BREP('x',#1);\n", "p")
        self.assertFalse(bad_hdr["passed"])

    def test_verify_step_chinese_x2_root_and_empty_assembly_refs(self) -> None:
        # "测试装配体" in UTF-16BE hex: 6D4B 8BD5 88C5 914D 4F53 (mixed-case hex supported)
        step_cn = (
            "ISO-10303-21;\n"
            "DATA;\n"
            "#1=PRODUCT('\\X2\\6d4b8bd588C5914D4F53\\X0\\','\\X2\\6d4b8bd588C5914D4F53\\X0\\','',(#2));\n"
            "#3=PRODUCT('\\X2\\81544F53\\X0\\_A','\\X2\\81544F53\\X0\\_A','',(#2));\n"
            "#10=MANIFOLD_SOLID_BREP('B1',#11);\n"
            "ENDSEC;\n"
            "END-ISO-10303-21;\n"
        )
        ok_res = export.verify_step_text(
            step_cn,
            "测试装配体",
            references=[("腔体", "A")],
            is_assembly=True,
        )
        self.assertTrue(ok_res["passed"], ok_res["summary"])

        # Empty assembly references must fail cleanly
        empty_refs = export.verify_step_text(
            step_cn,
            "测试装配体",
            references=[],
            is_assembly=True,
        )
        self.assertFalse(empty_refs["passed"])
        self.assertIn("No assembly part/configuration references", empty_refs["summary"])


class TestConcaveHoleMath(unittest.TestCase):
    def _sample15(self, pt: tuple[float, float, float], normal: tuple[float, float, float]) -> list[float]:
        return [pt[0], pt[1], pt[2], 0, 0, 0, 0, 0, 0, 0, 0, 0, normal[0], normal[1], normal[2]]

    def test_concave_y_axis_bore_and_convex_shaft(self) -> None:
        # Bore along Y at X=0, Z=0.042m, Y in [0.028, 0.040], radius=0.010m
        cyl = [0.0, 0.034, 0.042, 0.0, 1.0, 0.0, 0.010]
        # Point on wall at (+0.010, 0.034, 0.042); inward normal points (-1, 0, 0)
        smp_inward = self._sample15((0.010, 0.034, 0.042), (-1.0, 0.0, 0.0))
        self.assertLess(inspect.cylinder_orientation(cyl, smp_inward, False), 0.0)
        # Inverted FaceInSurfaceSense with outward evaluate normal -> still concave (< 0)
        smp_outward = self._sample15((0.010, 0.034, 0.042), (1.0, 0.0, 0.0))
        self.assertLess(inspect.cylinder_orientation(cyl, smp_outward, True), 0.0)
        # External shaft (outward normal, FaceInSurfaceSense=False) -> convex (> 0)
        self.assertGreater(inspect.cylinder_orientation(cyl, smp_outward, False), 0.0)

        edges = [
            ([0.0, 0.028, 0.042, 0.0, 1.0, 0.0, 0.010], 0.0, 2.0 * math.pi),
            ([0.0, 0.040, 0.042, 0.0, 1.0, 0.0, 0.010], 0.0, 2.0 * math.pi),
        ]
        hole, note = inspect.analyze_concave_cylinder_hole(cyl, smp_inward, False, edges)
        self.assertIsNone(note)
        assert hole is not None
        self.assertEqual(hole["axis"], "Y")
        self.assertEqual(hole["center_mm"], [0.0, 34.0, 42.0])
        self.assertEqual(hole["diameter_mm"], 20.0)

        # Convex cylinder skipped cleanly with no note
        convex_hole, convex_note = inspect.analyze_concave_cylinder_hole(cyl, smp_outward, False, edges)
        self.assertIsNone(convex_hole)
        self.assertIsNone(convex_note)

        # Partial arc split cylinder rejected with note
        split_edges = [
            ([0.0, 0.028, 0.042, 0.0, 1.0, 0.0, 0.010], 0.0, math.pi),
            ([0.0, 0.040, 0.042, 0.0, 1.0, 0.0, 0.010], 0.0, math.pi),
        ]
        split_hole, split_note = inspect.analyze_concave_cylinder_hole(cyl, smp_inward, False, split_edges)
        self.assertIsNone(split_hole)
        self.assertIn("partial arc", split_note or "")

    def test_read_dimensions_uses_feature_get_next_display_dimension(self) -> None:
        class FakeDim:
            def __init__(self, full_name: str, name: str, dim_type: int, raw_val: float) -> None:
                self.FullName = full_name
                self.Name = name
                self._dim_type = dim_type
                self._raw_val = raw_val

            def GetType(self) -> int:
                return self._dim_type

            def GetSystemValue3(self, _cfg_opt: int, _cfg_names: object) -> tuple[float]:
                return (self._raw_val,)

        class FakeDisplayDim:
            def __init__(self, dim: FakeDim) -> None:
                self._dim = dim

            def GetDimension2(self, idx: int) -> FakeDim:
                assert idx == 0
                return self._dim
            # Deliberately NO GetNextDisplayDimension on IDisplayDimension!

        class FakeFeature:
            def __init__(self, name: str, display_dims: list[FakeDisplayDim], nxt: object = None) -> None:
                self.Name = name
                self._dds = display_dims
                self._nxt = nxt

            @property
            def GetFirstDisplayDimension(self) -> object:
                return self._dds[0] if self._dds else None

            def GetNextDisplayDimension(self, dd: FakeDisplayDim) -> object:
                idx = self._dds.index(dd)
                return self._dds[idx + 1] if idx + 1 < len(self._dds) else None

            @property
            def GetNextFeature(self) -> object:
                return self._nxt

        class FakeDoc:
            def __init__(self, first_feat: FakeFeature) -> None:
                self.FirstFeature = first_feat

        dd1 = FakeDisplayDim(FakeDim("D1@Boss1", "D1", com_safe.SW_DIM_PARAM_LINEAR, 0.012))
        dd2 = FakeDisplayDim(FakeDim("D2@Boss1", "D2", com_safe.SW_DIM_PARAM_ANGULAR, math.radians(45.0)))
        dd3 = FakeDisplayDim(FakeDim("Count@Pat1", "Count", com_safe.SW_DIM_PARAM_INTEGER, 4.0))
        dd_dup = FakeDisplayDim(FakeDim("D1@Boss1", "D1", com_safe.SW_DIM_PARAM_LINEAR, 0.012))

        f2 = FakeFeature("Pat1", [dd3, dd_dup], None)
        f1 = FakeFeature("Boss1", [dd1, dd2], f2)
        doc = FakeDoc(f1)

        dims = inspect._read_dimensions(doc)
        self.assertEqual(
            dims,
            [
                {"full_name": "D1@Boss1", "value": 12.0, "unit": "mm"},
                {"full_name": "D2@Boss1", "value": 45.0, "unit": "deg"},
                {"full_name": "Count@Pat1", "value": 4.0, "unit": "count"},
            ],
        )


class TestViewAndSessionLogic(unittest.TestCase):
    def test_view_resolution_en_and_zh(self) -> None:
        self.assertEqual(
            render.resolve_standard_view_from_names(["*Front", "*Top", "*Right", "*Isometric"], "iso"),
            "*Isometric",
        )
        self.assertEqual(
            render.resolve_standard_view_from_names(["*前视", "*上视", "*右视", "*等轴测"], "front"),
            "*前视",
        )
        with self.assertRaises(RuntimeError):
            render.resolve_standard_view_from_names(["*Top"], "front")

    def test_rot_pid_exact_integer_match(self) -> None:
        self.assertEqual(session.parse_rot_pid("!SolidWorks_PID_1234"), 1234)
        self.assertNotEqual(session.parse_rot_pid("!SolidWorks_PID_12345"), 1234)
        self.assertIsNone(session.parse_rot_pid("OtherObject"))

    def test_pref_backup_restore_readback_safety(self) -> None:
        class FakeSwApp:
            def __init__(self, fail_readback: bool = False) -> None:
                self.toggles = {
                    com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE: True,
                    com_safe.SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS: False,
                    com_safe.SW_PREF_TOGGLE_STEP_EXPORT_APPEARANCES: True,
                }
                self.ints = {com_safe.SW_PREF_INT_STEP_AP: 203}
                self.fail_readback = fail_readback

            def GetUserPreferenceToggle(self, key: int) -> bool:
                if self.fail_readback:
                    return not self.toggles[key]
                return self.toggles[key]

            def SetUserPreferenceToggle(self, key: int, val: bool) -> None:
                self.toggles[key] = bool(val)

            def GetUserPreferenceIntegerValue(self, key: int) -> int:
                return self.ints[key]

            def SetUserPreferenceIntegerValue(self, key: int, val: int) -> None:
                self.ints[key] = int(val)

        with tempfile.TemporaryDirectory() as tmp:
            cad_dir = Path(tmp)
            app = FakeSwApp()
            session.backup_and_disable_dim_pref(app, cad_dir)
            self.assertTrue((cad_dir / "sw_pref_orig.txt").is_file())
            self.assertFalse(app.toggles[com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE])

            # If readback fails, backup file MUST be kept!
            app.fail_readback = True
            with self.assertRaises(RuntimeError):
                session.restore_dim_pref(app, cad_dir)
            self.assertTrue((cad_dir / "sw_pref_orig.txt").is_file())

            # When readback succeeds, original value is restored AND backup file is deleted
            app.fail_readback = False
            self.assertTrue(session.restore_dim_pref(app, cad_dir))
            self.assertFalse((cad_dir / "sw_pref_orig.txt").is_file())
            self.assertTrue(app.toggles[com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE])

            # Export prefs backup & restore
            session.backup_export_prefs(app, cad_dir)
            self.assertTrue((cad_dir / "sw_export_prefs_orig.json").is_file())
            app.ints[com_safe.SW_PREF_INT_STEP_AP] = 214
            app.toggles[com_safe.SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS] = True
            session.restore_export_prefs(app, cad_dir)
            self.assertFalse((cad_dir / "sw_export_prefs_orig.json").is_file())
            self.assertEqual(app.ints[com_safe.SW_PREF_INT_STEP_AP], 203)
            self.assertFalse(app.toggles[com_safe.SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS])

    def test_com_safe_get_val_and_call_or_get(self) -> None:
        import win32com.client.dynamic

        class FakeDynamicChild(win32com.client.dynamic.CDispatch):
            def __init__(self) -> None:
                pass

            def __call__(self, *args):
                raise AssertionError("get_val must NOT invoke __call__ on a CDispatch object")

        class FakeObj:
            GetProcessID = 4242
            NullVoid = None

            def __init__(self) -> None:
                self.Extension = FakeDynamicChild()

            def GetTitle(self) -> str:
                return "part1.SLDPRT"

            def Add(self, a: int, b: int) -> int:
                return a + b

        obj = FakeObj()
        self.assertEqual(com_safe.get_val(obj, "GetProcessID"), 4242)
        self.assertIsNone(com_safe.get_val(obj, "NullVoid"))
        self.assertEqual(com_safe.get_val(obj, "GetTitle"), "part1.SLDPRT")
        self.assertIs(com_safe.get_val(obj, "Extension"), obj.Extension)
        self.assertEqual(com_safe.call_or_get(obj, "GetProcessID"), 4242)
        self.assertEqual(com_safe.call_or_get(obj, "Add", 3, 4), 7)

    def test_call_method_and_flag_methods_switch_none_propget_to_callable(self) -> None:
        class FakeOlerepr:
            def __init__(self) -> None:
                self.mapFuncs: dict[str, object] = {"AlreadyMapped": object()}

        class FakeDynamicDoc:
            def __init__(self) -> None:
                self._olerepr_ = FakeOlerepr()
                self.flagged: list[str] = []

            def _FlagAsMethod(self, *names: str) -> None:
                for n in names:
                    self.flagged.append(n)
                    self._olerepr_.mapFuncs[n] = object()

            def __getattr__(self, attr: str):
                if attr == "AddComponents3":
                    if attr in self._olerepr_.mapFuncs:
                        return lambda names, xfs, csys: ("comp1", "comp2")
                    return None  # Simulates INVOKE_PROPERTYGET returning S_OK + VT_EMPTY
                if attr == "AlreadyMapped":
                    return lambda x: f"ok:{x}"
                raise AttributeError(attr)

        doc = FakeDynamicDoc()
        # Before flagging, raw getattr returns None (which caused TypeError: 'NoneType' object is not callable)
        self.assertIsNone(doc.AddComponents3)
        res = com_safe.call_method(doc, "AddComponents3", ["a", "b"], [0.0], ["", ""])
        self.assertEqual(res, ("comp1", "comp2"))
        self.assertEqual(doc.flagged, ["AddComponents3"])

        # Already-mapped method must NOT be overwritten by _FlagAsMethod
        self.assertEqual(com_safe.call_method(doc, "AlreadyMapped", 99), "ok:99")
        self.assertEqual(doc.flagged, ["AddComponents3"])

    def test_select4_and_select_by_id2_pass_vt_dispatch_not_raw_none(self) -> None:
        import pythoncom
        import win32com.client
        from sw_kit.assembly import AssemblyBuilder, MateAssemblyBuilder

        select4_args: list[tuple] = []
        select_by_id2_args: list[tuple] = []

        def _is_vt_dispatch_none(arg: object) -> bool:
            return (
                isinstance(arg, win32com.client.VARIANT)
                and arg.varianttype == pythoncom.VT_DISPATCH
                and arg.value is None
            )

        class FakeComp:
            def __init__(self, name: str) -> None:
                self.Name2 = name
                self.Visible = com_safe.SW_COMPONENT_VISIBLE

            def Select4(self, append: bool, data: object, show_popup: bool) -> bool:
                select4_args.append((append, data, show_popup))
                return True

            def IsFixed(self) -> bool:
                return True

            def GetParent(self) -> object:
                return None

        class FakeFeature:
            Name = "Mate1"

            def GetTypeName2(self) -> str:
                return "MateGroup"

            def GetFirstSubFeature(self) -> object:
                return self

            def GetNextSubFeature(self) -> object:
                return None

            def GetNextFeature(self) -> object:
                return None

        class FakeExt:
            def SelectByID2(self, sid, stype, x, y, z, append, mark, callout, opt) -> bool:
                select_by_id2_args.append((sid, stype, callout))
                return True

            def SaveAs(self, *args) -> bool:
                return True

        class FakeDoc:
            def __init__(self, comps: list[FakeComp]) -> None:
                self._comps = comps
                self.Extension = FakeExt()

            def GetPathName(self) -> str:
                return "asm.SLDASM"

            def GetTitle(self) -> str:
                return "asm"

            def SetUserPreferenceIntegerValue(self, *args) -> None:
                pass

            def AddComponents3(self, names, xfs, csys) -> list[FakeComp]:
                return self._comps

            def GetComponents(self, top_only: bool) -> list[FakeComp]:
                return self._comps

            def ClearSelection2(self, all_sel: bool) -> None:
                pass

            def FixComponent(self) -> None:
                pass

            def ForceRebuild3(self, top_only: bool) -> bool:
                return True

            def ShowNamedView2(self, *args) -> None:
                pass

            def ViewZoomtofit2(self) -> None:
                pass

            def ViewZoomToSelection(self) -> None:
                pass

            def ViewDisplayShaded(self) -> None:
                pass

            def GraphicsRedraw2(self) -> None:
                pass

            def GetModelViewNames(self) -> list[str]:
                return ["*Isometric"]

            def ResolveAllLightWeightComponents(self, warn: bool) -> int:
                return 0

            def AddMate5(self, *args) -> None:
                args[-1].value = com_safe.SW_ADD_MATE_NO_ERROR

            def FirstFeature(self) -> FakeFeature:
                return FakeFeature()

        class FakeSwApp:
            def __init__(self, doc: FakeDoc) -> None:
                self.ActiveDoc = doc

            def GetUserPreferenceStringValue(self, key: int) -> str:
                return "asm.asmdot"

            def NewDocument(self, *args) -> FakeDoc:
                return self.ActiveDoc

            def ActivateDoc3(self, *args) -> FakeDoc:
                return self.ActiveDoc

            def CloseDoc(self, *args) -> None:
                pass

            def GetOpenDocumentByName(self, *args) -> object:
                return None

        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "p1.SLDPRT"
            p2 = Path(tmp) / "p2.SLDPRT"
            p1.write_text("dummy", encoding="utf-8")
            p2.write_text("dummy", encoding="utf-8")
            asm_path = Path(tmp) / "asm.SLDASM"
            asm_path.write_text("dummy", encoding="utf-8")

            comps = [FakeComp("p1-1"), FakeComp("p2-1")]
            doc = FakeDoc(comps)
            app = FakeSwApp(doc)

            with mock.patch("sw_kit.com_safe.save_as", return_value=str(asm_path)):
                ab = AssemblyBuilder(app)
                ab.add(p1).add(p2)
                ab.build_fixed(asm_path)

                mb = MateAssemblyBuilder(app, doc, str(asm_path))
                mb.add_mate(com_safe.SW_MATE_COINCIDENT, [("A", "FACE"), ("B", "FACE")], name="M1")

            with (
                mock.patch("sw_kit.com_safe.open_doc", return_value=doc),
                mock.patch("sw_kit.com_safe.save_as", side_effect=lambda d, p, **kw: (Path(p).write_bytes(b"png"), str(p))[1]),
            ):
                render.focus_interferences(
                    app,
                    asm_path,
                    [{"name_a": "p1-1", "name_b": "p2-1", "volume_mm3": 100.0}],
                    Path(tmp) / "out",
                )

        self.assertGreaterEqual(len(select4_args), 4)
        for append, data, show_popup in select4_args:
            self.assertTrue(_is_vt_dispatch_none(data), f"Select4 received raw {data!r} instead of VT_DISPATCH")
        self.assertEqual(len(select_by_id2_args), 2)
        for sid, stype, callout in select_by_id2_args:
            self.assertTrue(_is_vt_dispatch_none(callout), f"SelectByID2 received raw {callout!r} instead of VT_DISPATCH")

    def test_session_connect_with_propget_and_callable_get_process_id(self) -> None:
        class PropGetSwApp:
            GetProcessID = 7788
            Visible = False

        class CallableSwApp:
            Visible = False

            def GetProcessID(self) -> int:
                return 7788

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "SLDWORKS.exe"
            fake_exe.write_text("stub", encoding="utf-8")
            cad_dir = Path(tmp) / ".cad"
            cfg = {
                "solidworks_dir": tmp,
                "_sw_exe": str(fake_exe),
                "_cad_dir": str(cad_dir),
                "_runs_dir": str(Path(tmp) / "runs"),
                "sw_connect_timeout_secs": 5,
                "sw_memory_recycle_gb": 3.5,
            }

            for app_factory in (PropGetSwApp, CallableSwApp):
                fake_app = app_factory()
                with (
                    mock.patch("sw_kit.session.read_pid_record", return_value=(7788, 133700000000000000)),
                    mock.patch("sw_kit.session.is_owned_process", return_value=True),
                    mock.patch("sw_kit.session.get_process_memory_gb", return_value=0.5),
                    mock.patch("sw_kit.session.find_sw_in_rot", return_value=fake_app),
                    mock.patch("sw_kit.session.restore_export_prefs", return_value=True),
                    mock.patch("sw_kit.session.backup_and_disable_dim_pref", return_value=None),
                ):
                    sw_app, info = session.connect(cfg, cad_dir=cad_dir)
                    self.assertIs(sw_app, fake_app)
                    self.assertTrue(fake_app.Visible)
                    self.assertEqual(info["pid"], 7788)
                    self.assertTrue(info["rot_connected"])


class TestRunnerCliAndIsolation(unittest.TestCase):
    def test_cli_arg_parsing(self) -> None:
        parser = runner.build_parser()
        a1 = parser.parse_args(["render", "--config", "c.json", "--file", "a.SLDPRT", "--out-dir", "img", "--views", "iso", "front"])
        self.assertEqual(a1.views, ["iso", "front"])
        a2 = parser.parse_args(["render", "--config", "c.json", "--file", "a.SLDPRT", "--out-dir", "img", "--views", "iso,front,top"])
        self.assertEqual(runner._split_multi_tokens(a2.views, []), ["iso", "front", "top"])
        a3 = parser.parse_args(["export", "--config", "c.json", "--file", "a.SLDASM", "--out-dir", "exp", "--formats", "step", "stl", "--verify-step", "false"])
        self.assertEqual(a3.formats, ["step", "stl"])
        self.assertFalse(a3.verify_step)
        a4 = parser.parse_args(["inspect", "--config", "c.json", "--file", "a.SLDASM", "--include-interferences"])
        self.assertTrue(a4.include_interferences)
        a5 = parser.parse_args(["finalize", "--config", "c.json", "--task-dir", "runs/t1", "--shutdown"])
        self.assertTrue(a5.shutdown)

    def test_runner_stdout_pure_ascii_and_redirect_isolation(self) -> None:
        cfg_path = REPO_ROOT / "sworks.json"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            spec_file = tmp_path / "spec.json"
            spec_file.write_text(
                json.dumps({"meta": {"task_id": "t1", "name": "测试任务", "units": "mm", "description": "d"}}),
                encoding="utf-8",
            )
            script_file = tmp_path / "user_script.py"
            script_file.write_text(
                "import os\n"
                "from sw_kit import runner\n"
                "print('USER_STDOUT_NON_ASCII_中文_SHOULD_GO_TO_STDERR')\n"
                "ctx = runner.load_context()\n"
                "assert ctx['task_id'] == 't1'\n"
                "assert os.environ['SW_CAD_TASK_ID'] == 't1'\n",
                encoding="utf-8",
            )
            fake_out = io.StringIO()
            fake_err = io.StringIO()
            with mock.patch("sw_kit.session.connect", return_value=(object(), {"pid": 99999})):
                with mock.patch("sw_kit.session.release_dir", return_value=True):
                    with contextlib.redirect_stdout(fake_out), contextlib.redirect_stderr(fake_err):
                        code = runner.main(
                            [
                                "run-script",
                                "--config",
                                str(cfg_path),
                                "--kind",
                                "part",
                                "--script",
                                str(script_file),
                                "--task-dir",
                                str(tmp_path),
                                "--spec",
                                str(spec_file),
                            ]
                        )

            self.assertEqual(code, 0)
            stdout_text = fake_out.getvalue().strip()
            stderr_text = fake_err.getvalue()
            self.assertIn("USER_STDOUT_NON_ASCII_中文_SHOULD_GO_TO_STDERR", stderr_text)
            self.assertNotIn("USER_STDOUT_NON_ASCII", stdout_text)
            self.assertEqual(len(stdout_text.splitlines()), 1)
            self.assertTrue(all(ord(ch) < 128 for ch in stdout_text), "stdout JSON must be pure ASCII")
            payload = json.loads(stdout_text)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["command"], "run-script")
            self.assertEqual(payload["data"]["task_id"], "t1")

    def test_doctor_pure_ascii_without_launching_sw(self) -> None:
        cfg_path = REPO_ROOT / "sworks.json"
        fake_out = io.StringIO()
        fake_err = io.StringIO()
        with contextlib.redirect_stdout(fake_out), contextlib.redirect_stderr(fake_err):
            code = runner.main(["doctor", "--config", str(cfg_path)])
        self.assertEqual(code, 0)
        line = fake_out.getvalue().strip()
        self.assertEqual(len(line.splitlines()), 1)
        self.assertTrue(all(ord(ch) < 128 for ch in line))
        payload = json.loads(line)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["command"], "doctor")
        self.assertIn("python", payload["data"])
        self.assertIn("solidworks", payload["data"])
        self.assertIn("macless_adapters", payload["data"])
        self.assertFalse(payload["data"]["session"]["running"])

    def test_worker_protocol_banner_lockstep_env_and_syntax_fail_fast(self) -> None:
        cfg_path = REPO_ROOT / "sworks.json"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            spec_file = tmp_path / "spec.json"
            spec_file.write_text(
                json.dumps({"meta": {"task_id": "w1", "name": "WorkerTest", "units": "mm", "description": "d"}}),
                encoding="utf-8",
            )
            bad_script = tmp_path / "bad.py"
            bad_script.write_text("def broken(:\n    pass\n", encoding="utf-8")
            ok_script = tmp_path / "ok.py"
            ok_script.write_text(
                "import os\n"
                "print('WORKER_CAPTURED_中文')\n"
                "assert os.environ['EXTRA_TOKEN'] == 'abc123'\n"
                "assert task_id == 'w1'\n",
                encoding="utf-8",
            )
            reqs = [
                {"id": 10, "argv": ["__ping__"]},
                {
                    "id": 11,
                    "argv": ["run-script", "--config", str(cfg_path), "--kind", "part", "--script", str(bad_script), "--task-dir", str(tmp_path), "--spec", str(spec_file)],
                },
                {
                    "id": 12,
                    "argv": ["run-script", "--config", str(cfg_path), "--kind", "part", "--script", str(ok_script), "--task-dir", str(tmp_path), "--spec", str(spec_file)],
                    "env": {"EXTRA_TOKEN": "abc123"},
                },
                {"id": 13, "argv": ["__exit__"]},
            ]
            fake_in = io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\n")
            fake_out = io.StringIO()
            connect_calls = 0

            def _fake_connect(*_a, **_kw):
                nonlocal connect_calls
                connect_calls += 1
                return object(), {"pid": 8888, "creation_filetime": "123456"}

            with (
                mock.patch("sw_kit.session.connect", side_effect=_fake_connect),
                mock.patch("sw_kit.session.release_dir", return_value=True),
                mock.patch("sw_kit.session.read_pid_record", return_value=None),
            ):
                rc = runner.run_worker(stdin=fake_in, stdout=fake_out)

            self.assertEqual(rc, 0)
            self.assertNotIn("EXTRA_TOKEN", os.environ)
            # Syntax error failed BEFORE calling session.connect(); only valid script connected!
            self.assertEqual(connect_calls, 1)
            lines = [l for l in fake_out.getvalue().splitlines() if l.strip()]
            self.assertEqual(len(lines), 5)
            for l in lines:
                self.assertTrue(all(ord(ch) < 128 for ch in l), "worker stdout must be pure ASCII")
            banner = json.loads(lines[0])
            self.assertEqual(banner, {"ready": True, "protocol": 1})
            r_ping, r_bad, r_ok, r_exit = (json.loads(l) for l in lines[1:])
            self.assertEqual(r_ping["id"], 10)
            self.assertTrue(r_ping["ok"])
            self.assertEqual(r_bad["id"], 11)
            self.assertFalse(r_bad["ok"])
            self.assertEqual(r_bad["error"]["code"], "SYNTAXERROR")
            self.assertEqual(r_ok["id"], 12)
            self.assertTrue(r_ok["ok"])
            self.assertIn("WORKER_CAPTURED_中文", r_ok["stderr"])
            self.assertEqual(r_exit["id"], 13)
            self.assertTrue(r_exit["ok"])


class TestTurboPoolAnimAndPng(unittest.TestCase):
    def test_doc_pool_reuse_visibility_upgrade_and_invalidation(self) -> None:
        closed_titles: list[str] = []
        opened_log: list[tuple[str, bool]] = []

        class FakeDoc:
            def __init__(self, path: str, visible: bool) -> None:
                self._path = path
                self.Visible = visible

            def GetPathName(self) -> str:
                return self._path

            def GetTitle(self) -> str:
                return Path(self._path).name

        class FakeSwApp:
            def __init__(self) -> None:
                self._vis = {1: True, 2: True}

            def DocumentVisible(self, val: bool, dtype: int) -> None:
                self._vis[dtype] = bool(val)

            def OpenDoc6(self, path: str, dtype: int, opts: int, cfg: str, err, warn) -> FakeDoc:
                opened_log.append((Path(path).name, self._vis.get(dtype, True)))
                return FakeDoc(path, self._vis.get(dtype, True))

            def CloseDoc(self, name: str) -> None:
                closed_titles.append(name)

            def GetOpenDocumentByName(self, path: str) -> object:
                return None

        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "part1.SLDPRT"
            a1 = Path(tmp) / "asm1.SLDASM"
            p1.write_text("v1", encoding="utf-8")
            a1.write_text("a1", encoding="utf-8")
            app = FakeSwApp()
            pool = com_safe.DocPool(max_docs=4)
            com_safe.set_warm_pool(pool)
            try:
                # 1. Cold invisible part inspect -> opens invisible, cached
                with com_safe.borrow_doc(app, p1, visible=False) as d1:
                    self.assertFalse(d1.Visible)
                # 2. Second invisible borrow -> cache hit (no reopen)
                with com_safe.borrow_doc(app, p1, visible=False) as d2:
                    self.assertIs(d2, d1)
                self.assertEqual(len(opened_log), 1)
                # 3. Visible borrow on invisible cached doc -> evicts & reopens visible
                with com_safe.borrow_doc(app, p1, visible=True) as d3:
                    self.assertTrue(d3.Visible)
                    self.assertIsNot(d3, d1)
                self.assertEqual(len(opened_log), 2)
                # 4. Subsequent invisible borrow reuses already-open visible doc (0ms hit)
                with com_safe.borrow_doc(app, p1, visible=False) as d4:
                    self.assertIs(d4, d3)
                self.assertEqual(len(opened_log), 2)
                # 5. Assembly parked invisible -> evict_for_save on part evicts assembly too!
                with com_safe.borrow_doc(app, a1, visible=False) as da:
                    self.assertFalse(da.Visible)
                new_part_doc = FakeDoc("", True)
                pool.evict_for_save(app, str(p1), new_part_doc)
                self.assertEqual(pool.flush(app), 0)
                self.assertIn("asm1.SLDASM", closed_titles)
                self.assertIn("part1.SLDPRT", closed_titles)
            finally:
                com_safe.set_warm_pool(None)

    def test_anim_prefs_backup_disable_and_readback_restore(self) -> None:
        class AnimSwApp:
            def __init__(self) -> None:
                self.toggles = {com_safe.SW_PREF_TOGGLE_AUTO_NORMAL_TO_SKETCH: True}
                self.doubles = {
                    com_safe.SW_PREF_DBL_VIEW_ANIM_SPEED: 0.5,
                    com_safe.SW_PREF_DBL_MATE_ANIM_SPEED: 0.5,
                    com_safe.SW_PREF_DBL_VIEW_TRANS_HIDE_SHOW: 0.2,
                    com_safe.SW_PREF_DBL_VIEW_TRANS_ISOLATE: 0.25,
                }

            def GetUserPreferenceToggle(self, k: int) -> bool: return self.toggles[k]
            def SetUserPreferenceToggle(self, k: int, v: bool) -> None: self.toggles[k] = bool(v)
            def GetUserPreferenceDoubleValue(self, k: int) -> float: return self.doubles[k]
            def SetUserPreferenceDoubleValue(self, k: int, v: float) -> None: self.doubles[k] = float(v)

        with tempfile.TemporaryDirectory() as tmp:
            cdir, app = Path(tmp), AnimSwApp()
            session.backup_and_disable_anim_prefs(app, cdir)
            self.assertTrue((cdir / "sw_anim_prefs_orig.json").is_file())
            self.assertFalse(app.toggles[com_safe.SW_PREF_TOGGLE_AUTO_NORMAL_TO_SKETCH])
            self.assertEqual(app.doubles[com_safe.SW_PREF_DBL_VIEW_ANIM_SPEED], 0.0)
            self.assertTrue(session.restore_anim_prefs(app, cdir))
            self.assertFalse((cdir / "sw_anim_prefs_orig.json").is_file())
            self.assertTrue(app.toggles[com_safe.SW_PREF_TOGGLE_AUTO_NORMAL_TO_SKETCH])
            self.assertAlmostEqual(app.doubles[com_safe.SW_PREF_DBL_VIEW_TRANS_ISOLATE], 0.25)

    def test_bmp_to_png_24bit_and_32bit_pixel_fidelity(self) -> None:
        import struct, zlib

        def _make_bmp(w: int, h: int, bpp: int, top_down: bool, bgr_rows: list[bytes]) -> bytes:
            step = bpp // 8
            stride = (w * step + 3) & ~3
            pix = b"".join(r.ljust(stride, b"\x00") for r in (bgr_rows if top_down else list(reversed(bgr_rows))))
            hdr = struct.pack("<2sIHHI", b"BM", 54 + len(pix), 0, 0, 54)
            dib = struct.pack("<IiiHHIIiiII", 40, w, -h if top_down else h, 1, bpp, 0, len(pix), 2835, 2835, 0, 0)
            return hdr + dib + pix

        with tempfile.TemporaryDirectory() as tmp:
            # 2x2 image: top row = Red(255,0,0), Green(0,255,0); bottom row = Blue(0,0,255), White(255,255,255)
            for bpp, top_down, rows in (
                (24, False, [b"\x00\x00\xff\x00\xff\x00", b"\xff\x00\x00\xff\xff\xff"]),
                (32, True, [b"\x00\x00\xff\x00\x00\xff\x00\x00", b"\xff\x00\x00\x00\xff\xff\xff\x00"]),
            ):
                bmp_p, png_p = Path(tmp) / f"t_{bpp}.bmp", Path(tmp) / f"t_{bpp}.png"
                bmp_p.write_bytes(_make_bmp(2, 2, bpp, top_down, rows))
                render._bmp_to_png(str(bmp_p), str(png_p))
                png = png_p.read_bytes()
                self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
                # Parse IDAT payload and verify exact RGB scanlines
                pos, idat = 8, b""
                while pos < len(png):
                    clen = struct.unpack_from(">I", png, pos)[0]
                    ctype = png[pos + 4 : pos + 8]
                    cdata = png[pos + 8 : pos + 8 + clen]
                    if ctype == b"IDAT":
                        idat += cdata
                    pos += 12 + clen
                raw = zlib.decompress(idat)
                self.assertEqual(raw, b"\x00\xff\x00\x00\x00\xff\x00\x00\x00\x00\xff\xff\xff\xff")

    def test_export_visibility_contract_stl_requires_visible_step_allows_invisible(self) -> None:
        calls: list[tuple[str, bool]] = []

        @contextlib.contextmanager
        def _fake_borrow(_sw_app, path, options=0, writable=False, visible=True):
            calls.append((Path(path).name, bool(visible)))
            yield object()

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bracket.SLDPRT"
            p.write_text("dummy", encoding="utf-8")
            out = Path(tmp) / "exports"
            cdir = Path(tmp) / ".cad"
            with (
                mock.patch("sw_kit.com_safe.borrow_doc", side_effect=_fake_borrow),
                mock.patch("sw_kit.export._export_step_doc", return_value={"format": "step", "path": "a.step", "step_check": None}),
                mock.patch("sw_kit.export._export_stl_doc", return_value={"format": "stl", "path": "a.stl", "step_check": None}),
            ):
                export.export_file(object(), p, out, cdir, formats=["step"], verify_step_flag=False)
                export.export_file(object(), p, out, cdir, formats=["stl"], verify_step_flag=False)
                export.export_file(object(), p, out, cdir, formats=["step", "stl"], verify_step_flag=False)
        self.assertEqual(calls, [("bracket.SLDPRT", False), ("bracket.SLDPRT", True), ("bracket.SLDPRT", True)])


class TestSolidWorks2021To2026Compat(unittest.TestCase):
    def test_version_matrix_2021_to_2026_and_back_save_capabilities(self) -> None:
        expected = {
            2021: (29, "SldWorks.Application.29", False, []),
            2022: (30, "SldWorks.Application.30", False, []),
            2023: (31, "SldWorks.Application.31", False, []),
            2024: (32, "SldWorks.Application.32", True, [2023, 2022]),
            2025: (33, "SldWorks.Application.33", True, [2024, 2023]),
            2026: (34, "SldWorks.Application.34", True, [2025, 2024]),
        }
        self.assertEqual(compat.SUPPORTED_YEARS, tuple(expected.keys()))
        for yr, (rev, prog_id, can_prev, prev_yrs) in expected.items():
            self.assertEqual(compat.major_rev_from_year(yr), rev)
            self.assertEqual(compat.year_from_major_rev(rev), yr)
            self.assertEqual(compat.prog_id_for_year(yr), prog_id)
            self.assertTrue(compat.is_supported_year(yr))
            self.assertEqual(compat.parse_revision_number(f"{rev}.5.0"), (rev, 5, 0, yr))
            self.assertEqual(compat.supports_save_as_previous_version(yr), can_prev)
            self.assertEqual(compat.valid_previous_save_years(yr), prev_yrs)
            self.assertEqual(compat.parse_version_setting(yr), yr)
            self.assertEqual(compat.parse_version_setting(str(yr)), yr)

        self.assertIsNone(compat.parse_version_setting("auto"))
        self.assertIsNone(compat.parse_version_setting(None))
        self.assertFalse(compat.is_supported_year(2020))
        self.assertFalse(compat.is_supported_year(2027))
        with self.assertRaises(ValueError):
            compat.parse_version_setting(2020)
        with self.assertRaises(ValueError):
            compat.parse_version_setting(2027)

    def test_local_server_exe_parser_and_tlb_enum_loader(self) -> None:
        self.assertEqual(
            compat.parse_local_server_exe(r'"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\sldworks.exe" /Embedding'),
            r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\sldworks.exe",
        )
        self.assertEqual(
            compat.parse_local_server_exe(r"C:\Program Files\SOLIDWORKS2026\SOLIDWORKS\SLDWORKS.exe -Embedding"),
            r"C:\Program Files\SOLIDWORKS2026\SOLIDWORKS\SLDWORKS.exe",
        )
        installs = compat.discover_installations()
        if installs and installs[0].get("swconst_tlb"):
            enums = compat.load_tlb_enums(installs[0]["dir"])
            self.assertGreaterEqual(len(enums), 30)
            self.assertEqual(enums["swAddMateError_NoError"], 1)
            self.assertEqual(enums["swFrontView"], 1)
            self.assertEqual(enums["swIsometricView"], 7)

    def test_save_as3_primary_with_save_as_fallback_and_mass_property2(self) -> None:
        calls: list[tuple[str, int]] = []

        class ExtSaveAs3:
            def SaveAs3(self, path, ver, opts, ed, adv, err, warn):
                calls.append(("SaveAs3", 7))
                Path(path).write_bytes(b"ok3")
                return True

        class ExtLegacySaveAs:
            def SaveAs(self, path, ver, opts, ed, err, warn):
                calls.append(("SaveAs", 6))
                Path(path).write_bytes(b"ok1")
                return True

        class FakeDoc:
            def __init__(self, ext):
                self.Extension = ext
                self.Visible = False

        with tempfile.TemporaryDirectory() as tmp:
            p1, p2 = Path(tmp) / "a.step", Path(tmp) / "b.step"
            com_safe.save_as(FakeDoc(ExtSaveAs3()), p1)
            com_safe.save_as(FakeDoc(ExtLegacySaveAs()), p2)
            self.assertEqual(calls, [("SaveAs3", 7), ("SaveAs", 6)])

        class MP2:
            UseSystemUnits = False
            Volume = 2.5e-6  # 2500 mm^3

        class ExtMP2:
            def CreateMassProperty2(self): return MP2()

        class ExtMP1:
            def CreateMassProperty(self):
                return type("MP1", (), {"Volume": 1.25e-6})()

        self.assertAlmostEqual(com_safe.doc_volume_mm3(FakeDoc(ExtMP2())), 2500.0, places=6)
        self.assertAlmostEqual(com_safe.doc_volume_mm3(FakeDoc(ExtMP1())), 1250.0, places=6)

    def test_standard_view_enum_and_create_mate_fallback(self) -> None:
        from sw_kit.assembly import MateAssemblyBuilder

        shown: list[tuple[str, int]] = []

        class ViewDoc:
            def ShowNamedView2(self, name: str, vid: int) -> None:
                shown.append((name, vid))

        res = render._show_standard_view(ViewDoc(), "iso")
        self.assertEqual(shown, [("", com_safe.SW_VIEW_ISO)])
        self.assertIn("swStandardViews_e", res)

        # MateAssemblyBuilder CreateMateData/CreateMate fallback when AddMate5 is absent
        created_mates: list[int] = []

        class FakeMateData:
            MateAlignment = 0
            FlipDimension = False
            Distance = 0.0
            Angle = 0.0

        class FakeMateFeat:
            Name = "M"
            def GetTypeName2(self): return "MateGroup"
            def GetFirstSubFeature(self): return self
            def GetNextSubFeature(self): return None
            def GetNextFeature(self): return None

        class ModernAsmDoc:
            def __init__(self):
                self.Extension = type("E", (), {"SelectByID2": lambda *a: True})()
            def GetPathName(self): return "a.SLDASM"
            def GetTitle(self): return "a"
            def ClearSelection2(self, _): pass
            def CreateMateData(self, mtype: int):
                created_mates.append(mtype)
                return FakeMateData()
            def CreateMate(self, md): return object()
            def FirstFeature(self): return FakeMateFeat()

        doc = ModernAsmDoc()
        sw_app = type("App", (), {"ActiveDoc": doc})()
        mb = MateAssemblyBuilder(sw_app, doc, "a.SLDASM")
        m = mb.add_mate(com_safe.SW_MATE_CONCENTRIC, [("A", "FACE"), ("B", "FACE")], name="Concentric1")
        self.assertEqual(created_mates, [com_safe.SW_MATE_CONCENTRIC])
        self.assertEqual(m.Name, "Concentric1")


class TestDrawing2DEngineAndChecks(unittest.TestCase):
    def test_tlb_drawing_enums_and_template_resolvers(self) -> None:
        installs = compat.discover_installations()
        if installs and installs[0].get("swconst_tlb"):
            enums = compat.load_tlb_enums(installs[0]["dir"])
            self.assertEqual(enums["swDefaultTemplateDrawing"], 10)
            self.assertEqual(enums["swExportPdfData"], 1)
            self.assertEqual(enums["swDxfOutputNoScale"], 136)
            self.assertEqual(enums["swDxfMultiSheetOption"], 253)
            self.assertEqual(enums["swDrawing1stAngleProjection"], 1)
            self.assertEqual(enums["swDrawing3rdAngleProjection"], 2)
            self.assertEqual(enums["swBOMConfigurationAnchor_BottomRight"], 4)
            self.assertEqual(enums["swBomType_TopLevelOnly"], 2)
            self.assertEqual(enums["swHIDDEN_GREYED"], 1)
            self.assertEqual(enums["swHIDDEN"], 2)
            self.assertEqual(enums["swSHADED_EDGES"], 7)

            applied = compat.apply_tlb_enums(com_safe, installs[0]["dir"])
            self.assertGreaterEqual(applied, 60)
            self.assertEqual(com_safe.SW_PREF_INT_DXF_OUTPUT_1TO1_SCALE, 136)

            drwdot, slddrt = compat.resolve_drawing_template_and_format(None, "A3", standard="gb", year=installs[0]["year"], sw_dir=installs[0]["dir"])
            self.assertTrue(Path(drwdot).is_file())
            self.assertEqual(Path(drwdot).suffix.lower(), ".drwdot")
            if slddrt is not None:
                self.assertTrue(Path(slddrt).is_file())
                self.assertEqual(Path(slddrt).suffix.lower(), ".slddrt")
            bom_tpl = compat.resolve_bom_template(None, standard="gb", year=installs[0]["year"], sw_dir=installs[0]["dir"])
            self.assertTrue(Path(bom_tpl).is_file())
            self.assertEqual(Path(bom_tpl).suffix.lower(), ".sldbomtbt")

    def test_doc_pool_forces_visible_true_for_slddrw(self) -> None:
        invis_calls: list[tuple[bool, int]] = []

        class FakeDrwDoc:
            def __init__(self, path: str) -> None:
                self._path = path
                self.Visible = True
            def GetPathName(self) -> str: return self._path
            def GetTitle(self) -> str: return Path(self._path).name
            def ResolveAllLightWeightComponents(self, _warn: bool) -> int: return 0

        class FakeApp:
            def DocumentVisible(self, val: bool, dtype: int) -> None:
                invis_calls.append((bool(val), int(dtype)))
            def OpenDoc6(self, path: str, *_args) -> FakeDrwDoc:
                return FakeDrwDoc(path)
            def CloseDoc(self, _name: str) -> None:
                pass
            def GetOpenDocumentByName(self, _p: str) -> object:
                return None

        with tempfile.TemporaryDirectory() as tmp:
            drw_file = Path(tmp) / "test.SLDDRW"
            drw_file.write_text("drw", encoding="utf-8")
            app = FakeApp()
            # Even if caller passes visible=False, .SLDDRW MUST stay visible=True (both cold & pooled)
            with com_safe.borrow_doc(app, drw_file, visible=False) as d1:
                self.assertTrue(d1.Visible)
            pool = com_safe.DocPool(max_docs=4)
            com_safe.set_warm_pool(pool)
            try:
                with com_safe.borrow_doc(app, drw_file, visible=False) as d2:
                    self.assertTrue(d2.Visible)
            finally:
                com_safe.set_warm_pool(None)
            self.assertEqual(invis_calls, [], "DocumentVisible(False, SW_DOC_DRAWING) must never be called")

    def test_dxf_prefs_backup_configure_and_readback_restore(self) -> None:
        class FakeDxfApp:
            def __init__(self) -> None:
                self.ints = {
                    com_safe.SW_PREF_INT_DXF_OUTPUT_NO_SCALE: 0,
                    com_safe.SW_PREF_INT_DXF_VERSION: 4,
                    com_safe.SW_PREF_INT_DXF_MULTI_SHEET_OPTION: 2,
                }
                self.doubles = {com_safe.SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR: 2.0}
                self.toggles = {
                    com_safe.SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP: False,
                    com_safe.SW_PREF_TOGGLE_DXF_MAPPING: True,
                    com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE: True,
                }
                self.corrupt_readback = False

            def GetUserPreferenceIntegerValue(self, k: int) -> int:
                return 999 if self.corrupt_readback else self.ints[k]
            def SetUserPreferenceIntegerValue(self, k: int, v: int) -> None:
                self.ints[k] = int(v)
            def GetUserPreferenceDoubleValue(self, k: int) -> float:
                return self.doubles[k]
            def SetUserPreferenceDoubleValue(self, k: int, v: float) -> None:
                self.doubles[k] = float(v)
            def GetUserPreferenceToggle(self, k: int) -> bool:
                return self.toggles[k]
            def SetUserPreferenceToggle(self, k: int, v: bool) -> None:
                self.toggles[k] = bool(v)

        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp)
            app = FakeDxfApp()
            session.configure_dxf_export_prefs(app, cdir, scale_1to1=True, multi_sheet=False)
            self.assertTrue((cdir / "sw_dxf_prefs_orig.json").is_file())
            self.assertFalse(session._prefs_clean(cdir))
            self.assertEqual(app.ints[com_safe.SW_PREF_INT_DXF_OUTPUT_NO_SCALE], 1)
            self.assertAlmostEqual(app.doubles[com_safe.SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR], 1.0)
            self.assertTrue(app.toggles[com_safe.SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP])
            self.assertFalse(app.toggles[com_safe.SW_PREF_TOGGLE_DXF_MAPPING])

            # Readback mismatch must keep sw_dxf_prefs_orig.json on disk
            app.corrupt_readback = True
            with self.assertRaises(RuntimeError):
                session.restore_dxf_prefs(app, cdir)
            self.assertTrue((cdir / "sw_dxf_prefs_orig.json").is_file())

            # Verified restore removes backup file and restores every original user preference
            app.corrupt_readback = False
            self.assertTrue(session.restore_all_prefs(app, cdir))
            self.assertTrue(session._prefs_clean(cdir))
            self.assertEqual(app.ints[com_safe.SW_PREF_INT_DXF_OUTPUT_NO_SCALE], 0)
            self.assertEqual(app.ints[com_safe.SW_PREF_INT_DXF_MULTI_SHEET_OPTION], 2)
            self.assertAlmostEqual(app.doubles[com_safe.SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR], 2.0)
            self.assertFalse(app.toggles[com_safe.SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP])
            self.assertTrue(app.toggles[com_safe.SW_PREF_TOGGLE_DXF_MAPPING])

    def test_geometry_classifier_axisymmetric_prismatic_and_assembly(self) -> None:
        # 1. stepped_shaft: 30 x 30 x 70 mm single-body revolved shaft -> axisymmetric along Z
        shaft_insp = {
            "kind": "part",
            "body_count": 1,
            "span_mm": [30.0, 30.0, 70.0],
            "bbox_mm": [-15.0, -15.0, 0.0, 15.0, 15.0, 70.0],
            "volume_mm3": math.pi * (10.0**2 * 24.0 + 15.0**2 * 16.0 + 8.0**2 * 30.0),
            "holes": [],
        }
        shaft_fs = {"cyl_cone_count": 3, "convex_cyl_count": 3, "concave_cyl_count": 0, "side_planar_count": 0, "cyl_cone_area_ratio": 0.78}
        g_shaft = drawing.classify_geometry(shaft_insp, face_stats=shaft_fs)
        self.assertEqual(g_shaft["geometry_class"], "axisymmetric")
        self.assertEqual(g_shaft["axis"], "Z")
        self.assertFalse(g_shaft["has_coaxial_bore"])

        # Pure-dict fallback without face_stats also classifies stepped_shaft as axisymmetric
        self.assertEqual(drawing.classify_geometry(shaft_insp)["geometry_class"], "axisymmetric")

        # 2. Hollow bushing along Y with coaxial through-bore -> axisymmetric + has_coaxial_bore=True
        bushing_insp = {
            "kind": "part",
            "body_count": 1,
            "span_mm": [40.0, 55.0, 40.0],
            "bbox_mm": [-20.0, 0.0, -20.0, 20.0, 55.0, 20.0],
            "holes": [{"axis": "Y", "center_mm": [0.0, 27.5, 0.0], "diameter_mm": 20.0}],
        }
        bushing_fs = {"cyl_cone_count": 2, "convex_cyl_count": 1, "concave_cyl_count": 1, "side_planar_count": 0, "cyl_cone_area_ratio": 0.82}
        g_bush = drawing.classify_geometry(bushing_insp, face_stats=bushing_fs)
        self.assertEqual(g_bush["geometry_class"], "axisymmetric")
        self.assertEqual(g_bush["axis"], "Y")
        self.assertTrue(g_bush["has_coaxial_bore"])

        # 3. Square block 60 x 60 x 20 mm (equal X/Y spans, but planar side faces dominate) -> prismatic!
        sq_plate_insp = {
            "kind": "part",
            "body_count": 1,
            "span_mm": [60.0, 60.0, 20.0],
            "volume_mm3": 60.0 * 60.0 * 20.0,
            "holes": [],
        }
        sq_plate_fs = {"cyl_cone_count": 0, "convex_cyl_count": 0, "concave_cyl_count": 0, "side_planar_count": 4, "cyl_cone_area_ratio": 0.0}
        self.assertEqual(drawing.classify_geometry(sq_plate_insp, face_stats=sq_plate_fs)["geometry_class"], "prismatic")
        self.assertEqual(drawing.classify_geometry(sq_plate_insp)["geometry_class"], "prismatic")

        # 4. bracket 96 x 64 x 62 mm -> prismatic; assembly -> assembly
        self.assertEqual(drawing.classify_geometry({"kind": "part", "body_count": 1, "span_mm": [96.0, 62.0, 64.0]})["geometry_class"], "prismatic")
        self.assertEqual(drawing.classify_geometry({"kind": "assembly", "span_mm": [96.0, 92.0, 62.0]})["geometry_class"], "assembly")

    def test_gb_scale_parsing_and_sheet_collision_reflow(self) -> None:
        self.assertEqual(drawing.parse_scale_ratio("1:2.5"), (2, 5))
        self.assertEqual(drawing.parse_scale_ratio("2:5"), (2, 5))
        self.assertEqual(drawing.format_scale_label(2, 5), "1:2.5")
        self.assertEqual(drawing.parse_scale_ratio("2:1"), (2, 1))
        self.assertEqual(drawing.resolve_projection("gb", None), ("first_angle", True))
        self.assertEqual(drawing.resolve_projection("ansi", None), ("third_angle", False))
        self.assertEqual(drawing.resolve_projection("gb", "third_angle"), ("third_angle", False))

        # 1. stepped_shaft (70 x 30 mm axisymmetric) fits cleanly at 1:1 on A4 or A3 with zero collisions
        shaft_views = drawing.estimate_unscaled_view_spans_mm([30.0, 30.0, 70.0], "axisymmetric", axis="Z")
        sh_sheet, sh_scale, sh_layout, _ = drawing.plan_initial_sheet_and_scale(shaft_views, sheet_size="auto", scale="auto", is_assembly=False)
        self.assertIn(sh_sheet, ("A4", "A3"))
        self.assertEqual(sh_scale, (1, 1))
        self.assertTrue(sh_layout["fits"], sh_layout["issues"])

        # 2. Assembly with BOM always selects at least A3 in auto mode
        asm_views = drawing.estimate_unscaled_view_spans_mm([96.0, 62.0, 92.0], "assembly")
        asm_sheet, asm_scale, asm_layout, _ = drawing.plan_initial_sheet_and_scale(asm_views, sheet_size="auto", scale="auto", is_assembly=True, bom_rows=3)
        self.assertNotEqual(asm_sheet, "A4")
        self.assertIn(asm_sheet, ("A3", "A2"))
        self.assertTrue(asm_layout["fits"], asm_layout["issues"])

        # 3. Large 650 x 420 x 380 mm machine frame on fixed A3 automatically steps down GB scale to avoid collision
        huge_views = drawing.estimate_unscaled_view_spans_mm([650.0, 380.0, 420.0], "prismatic")
        lg_sheet, lg_scale, lg_layout, _ = drawing.plan_initial_sheet_and_scale(huge_views, sheet_size="A3", scale="auto", is_assembly=False)
        self.assertEqual(lg_sheet, "A3")
        self.assertLess(lg_scale[0] / lg_scale[1], 0.3)
        self.assertTrue(lg_layout["fits"], lg_layout["issues"])

        # 4. Fixed 1:1 scale on 220 x 140 x 120 mm part upgrades sheet size beyond A4
        fixed_views = drawing.estimate_unscaled_view_spans_mm([220.0, 140.0, 120.0], "prismatic")
        up_sheet, up_scale, up_layout, _ = drawing.plan_initial_sheet_and_scale(fixed_views, sheet_size="auto", scale="1:1", is_assembly=False)
        self.assertEqual(up_scale, (1, 1))
        self.assertIn(up_sheet, ("A2", "A1", "A0"))
        self.assertTrue(up_layout["fits"], up_layout["issues"])

    def test_drawing_check_pdf_dxf_dwg_and_png(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # Valid & invalid DXF
            ok_dxf = tdir / "ok.dxf"
            ok_dxf.write_text(
                "0\nSECTION\n2\nHEADER\n0\nENDSEC\n"
                "0\nSECTION\n2\nENTITIES\n"
                "0\nLINE\n8\n0\n10\n0.0\n20\n0.0\n11\n96.0\n21\n0.0\n"
                "0\nCIRCLE\n8\n0\n10\n48.0\n20\n32.0\n40\n10.0\n"
                "0\nENDSEC\n0\nEOF\n",
                encoding="ascii",
            )
            chk_dxf = export.verify_dxf_file(ok_dxf)
            self.assertTrue(chk_dxf["passed"], chk_dxf["summary"])
            self.assertEqual(chk_dxf["geom_entity_count"], 2)

            empty_dxf = tdir / "empty.dxf"
            empty_dxf.write_text("0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n", encoding="ascii")
            self.assertFalse(export.verify_dxf_file(empty_dxf)["passed"])

            # Valid & invalid DWG
            ok_dwg = tdir / "ok.dwg"
            ok_dwg.write_bytes(b"AC1027" + b"\x00" * 128)
            self.assertTrue(export.verify_dwg_file(ok_dwg)["passed"])
            bad_dwg = tdir / "bad.dwg"
            bad_dwg.write_bytes(b"NOTDWG" + b"\x00" * 128)
            self.assertFalse(export.verify_dwg_file(bad_dwg)["passed"])

            # Valid & invalid PNG
            ok_png = tdir / "ok.png"
            ok_png.write_bytes(
                b"\x89PNG\r\n\x1a\n"
                + render._png_chunk(b"IHDR", b"\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00")
                + render._png_chunk(b"IDAT", b"\x78\x9c\x63\x00\x00\x00\x01\x00\x01")
                + render._png_chunk(b"IEND", b"")
            )
            chk_png = export.verify_png_file(ok_png)
            self.assertTrue(chk_png["passed"], chk_png["summary"])
            self.assertEqual((chk_png["width"], chk_png["height"]), (16, 16))
            bad_png = tdir / "bad.png"
            bad_png.write_bytes(b"BMnotapng")
            self.assertFalse(export.verify_png_file(bad_png)["passed"])

    def test_pure_python_lossless_multipage_pdf_merger_xref_and_objstm(self) -> None:
        import zlib

        def _make_classic_pdf(label: str, media_box: str = "[0 0 842 595]") -> bytes:
            stream_payload = zlib.compress(f"BT /F1 12 Tf 72 500 Td ({label}) Tj ET".encode("ascii"))
            objs = [
                b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
                f"2 0 obj\n<< /Type /Pages /Count 1 /Kids [3 0 R] /MediaBox {media_box} /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n".encode("ascii"),
                b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>\nendobj\n",
                f"4 0 obj\n<< /Length {len(stream_payload)} /Filter /FlateDecode >>\nstream\n".encode("ascii") + stream_payload + b"\nendstream\nendobj\n",
                b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
            ]
            buf = bytearray(b"%PDF-1.4\n")
            offs = []
            for o in objs:
                offs.append(len(buf))
                buf.extend(o)
            xref_pos = len(buf)
            buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
            for off in offs:
                buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
            buf.extend(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
            return bytes(buf)

        def _make_objstm_pdf(label: str) -> bytes:
            # PDF 1.5+ file where Catalog(1), Pages(2), and Page(3) are packed inside a compressed /Type /ObjStm (obj 10)
            o1 = b"<< /Type /Catalog /Pages 2 0 R >>"
            o2 = b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>"
            o3 = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1191 842] /Resources << >> /Contents 4 0 R >>"
            idx_hdr = f"1 0 2 {len(o1) + 1} 3 {len(o1) + len(o2) + 2} ".encode("ascii")
            raw_objstm = idx_hdr + o1 + b"\n" + o2 + b"\n" + o3
            comp_objstm = zlib.compress(raw_objstm)
            content_bytes = f"BT ({label}) Tj ET".encode("ascii")
            buf = bytearray(b"%PDF-1.6\n")
            buf.extend(f"4 0 obj\n<< /Length {len(content_bytes)} >>\nstream\n".encode("ascii") + content_bytes + b"\nendstream\nendobj\n")
            buf.extend(
                f"10 0 obj\n<< /Type /ObjStm /N 3 /First {len(idx_hdr)} /Filter /FlateDecode /Length {len(comp_objstm)} >>\nstream\n".encode("ascii")
                + comp_objstm
                + b"\nendstream\nendobj\n"
            )
            buf.extend(b"11 0 obj\n<< /Type /XRef /Root 1 0 R /Size 12 /Length 0 >>\nstream\n\nendstream\nendobj\nstartxref\n0\n%%EOF\n")
            return bytes(buf)

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p_asm = tdir / "asm.pdf"
            p_part1 = tdir / "bracket.pdf"
            p_part2 = tdir / "shaft.pdf"
            p_asm.write_bytes(_make_objstm_pdf("ASM_SHEET_A3"))
            p_part1.write_bytes(_make_classic_pdf("BRACKET_PART_1", "[0 0 1191 842]"))
            p_part2.write_bytes(_make_classic_pdf("SHAFT_PART_2", "[0 0 842 595]"))

            # Verify verify_pdf_file detects page inside ObjStm PDF too!
            chk_single_objstm = export.verify_pdf_file(p_asm)
            self.assertTrue(chk_single_objstm["passed"], chk_single_objstm["summary"])
            self.assertEqual(chk_single_objstm["page_count"], 1)

            out_pack = tdir / "bracket_shaft_asm_pack.pdf"
            merged = drawing.merge_pdfs([p_asm, p_part1, p_part2], out_pack)
            self.assertEqual(merged["page_count"], 3)
            self.assertEqual(merged["source_count"], 3)
            self.assertTrue(merged["drawing_check"]["passed"])
            self.assertEqual(merged["drawing_check"]["page_count"], 3)

            pack_bytes = out_pack.read_bytes()
            # Inherited /MediaBox and /Resources from parent /Pages must be preserved on leaf pages
            self.assertIn(b"[0 0 842 595]", pack_bytes)
            self.assertIn(b"[0 0 1191 842]", pack_bytes)
            self.assertIn(b"/BaseFont /Helvetica", pack_bytes)

    def test_inspect_drawing_doc_top_and_bottom_gb_bom_headers(self) -> None:
        class FakeNote:
            def __init__(self, text: str, balloon: bool = False, nxt: object = None) -> None:
                self._txt = text
                self._bal = balloon
                self._nxt = nxt
            def IsBomBalloon(self) -> bool: return self._bal
            def HasBalloon(self) -> bool: return self._bal
            def GetText(self) -> str: return self._txt
            def GetNext(self) -> object: return self._nxt

        class FakeDispDim:
            def __init__(self, nxt: object = None) -> None:
                self._nxt = nxt
            def GetNext5(self) -> object: return self._nxt

        class FakeBomTable:
            Type = com_safe.SW_TABLE_TYPE_BOM
            TotalRowCount = 3
            TotalColumnCount = 3
            # GB bottom-header BOM table: rows 0 & 1 are parts, row 2 is bottom header
            _cells = [
                ["2", "stepped_shaft", "1"],
                ["1", "bracket", "1"],
                ["序号", "代号/名称", "数量"],
            ]
            def GetHeaderStyle(self) -> int: return 2
            def GetHeaderCount(self) -> int: return 1
            def GetComponentsCount(self, row: int) -> int: return 1 if row in (0, 1) else 0
            def DisplayedText(self, r: int, c: int) -> str: return self._cells[r][c]
            def GetNext(self) -> object: return None

        class FakeView:
            def __init__(self, name: str, model: str, orient: str, outline: list[float], edges: int, dims: object, note: object, tbl: object, nxt: object) -> None:
                self._name = name
                self._model = model
                self._orient = orient
                self._outline = outline
                self._edges = edges
                self._dims = dims
                self._note = note
                self._tbl = tbl
                self._nxt = nxt
            def GetName2(self) -> str: return self._name
            def GetReferencedModelName(self) -> str: return self._model
            def GetOrientationName(self) -> str: return self._orient
            def GetOutline(self) -> list[float]: return self._outline
            def GetVisibleEntityCount2(self, _comp: object, et: int) -> int: return self._edges if et == 1 else 0
            def GetFirstDisplayDimension5(self) -> object: return self._dims
            def GetFirstNote(self) -> object: return self._note
            def GetFirstTableAnnotation(self) -> object: return self._tbl
            def GetNextView(self) -> object: return self._nxt

        class FakeSheet:
            def GetName(self) -> str: return "Sheet1"
            def GetProperties2(self) -> list[float]:
                return [float(com_safe.SW_PAPER_A3), 12.0, 2.0, 5.0, 1.0, 0.420, 0.297, 1.0]

        v_iso = FakeView("Drawing View3", "asm.SLDASM", "*Isometric", [0.30, 0.18, 0.39, 0.27], 18, None, None, None, None)
        v_main = FakeView(
            "Drawing View1", "asm.SLDASM", "*Front", [0.05, 0.16, 0.18, 0.26], 24,
            FakeDispDim(FakeDispDim(None)),
            FakeNote("1", True, FakeNote("2", True, None)),
            FakeBomTable(),
            v_iso,
        )
        v_sheet = FakeView("Sheet1", "", "", [0.0, 0.0, 0.420, 0.297], 0, None, FakeNote("技术要求\r\n1. 无毛刺", False), None, v_main)

        class FakeDrwDoc:
            Extension = type("E", (), {"CustomPropertyManager": lambda self, _c: type("CPM", (), {"GetNames": lambda s: ["Title"], "Get": lambda s, k: "总装图"})()})()
            def GetSheetNames(self) -> list[str]: return ["Sheet1"]
            def GetCurrentSheet(self) -> FakeSheet: return FakeSheet()
            def GetFirstView(self) -> FakeView: return v_sheet
            FirstFeature = None

        info = inspect._inspect_drawing_doc(FakeDrwDoc(), "D:/runs/t1/drawings/asm.SLDDRW")
        self.assertTrue(info["ok"])
        self.assertEqual(info["kind"], "drawing")
        self.assertEqual(info["sheet_size"], "A3")
        self.assertEqual(info["scale"], "1:2.5")
        self.assertAlmostEqual(info["scale_ratio"], 0.4)
        self.assertEqual(info["projection"], "first_angle")
        self.assertEqual(info["view_count"], 2)
        self.assertEqual(info["dimension_count"], 2)
        self.assertEqual(info["balloon_count"], 2)
        self.assertEqual(info["note_count"], 1)
        self.assertEqual(info["bom_part_row_count"], 2)
        self.assertEqual(info["bom_tables"][0]["headers"], ["序号", "代号/名称", "数量"])

    def test_runner_drawing_cli_run_script_kind_drawing_and_verify_readback(self) -> None:
        parser = runner.build_parser()
        args = parser.parse_args([
            "drawing", "--config", "sworks.json", "--file", "bracket_shaft_asm.SLDASM",
            "--task-dir", "runs/demo", "--pack", "--standard", "gb",
            "--sheet-size", "A3", "--scale", "1:2.5",
            "--views", "front", "top", "left", "iso",
            "--formats", "slddrw", "pdf", "dxf", "png",
            "--dxf-scale-1to1", "true",
        ])
        self.assertEqual(args.command, "drawing")
        self.assertTrue(args.pack)
        self.assertEqual(args.sheet_size, "A3")
        self.assertEqual(args.scale, "1:2.5")
        self.assertTrue(args.dxf_scale_1to1)

        # Verify run-script --kind drawing injects DrawingBuilder & drawings_dir and tracks .SLDDRW outputs
        cfg_path = REPO_ROOT / "sworks.json"
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            spec_file = tpath / "spec.json"
            spec_file.write_text(
                json.dumps({
                    "meta": {"task_id": "drw_t1", "name": "DrawingTest", "units": "mm", "description": "d"},
                    "drawings": [{"id": "bracket", "target_id": "bracket", "target_kind": "part", "formats": ["slddrw", "dxf"], "expected": {"min_views": 3}}],
                }),
                encoding="utf-8",
            )
            script_file = tpath / "make_drw.py"
            script_file.write_text(
                "from pathlib import Path\n"
                "assert kind == 'drawing'\n"
                "assert DrawingBuilder is not None\n"
                "out_drw = Path(drawings_dir) / 'bracket.SLDDRW'\n"
                "out_drw.write_bytes(b'FAKE_SLDDRW')\n",
                encoding="utf-8",
            )
            fake_out, fake_err = io.StringIO(), io.StringIO()
            with (
                mock.patch("sw_kit.session.connect", return_value=(object(), {"pid": 99999})),
                mock.patch("sw_kit.session.release_dir", return_value=True),
                contextlib.redirect_stdout(fake_out),
                contextlib.redirect_stderr(fake_err),
            ):
                rc = runner.main([
                    "run-script", "--config", str(cfg_path), "--kind", "drawing",
                    "--script", str(script_file), "--task-dir", str(tpath), "--spec", str(spec_file),
                ])
            self.assertEqual(rc, 0)
            payload = json.loads(fake_out.getvalue().strip())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["data"]["kind"], "drawing")
            self.assertEqual(len(payload["data"]["outputs"]), 1)
            self.assertTrue(payload["data"]["outputs"][0].endswith("bracket.SLDDRW"))

            # Verify verify-readback checks drawings[] and exported DXF ENTITIES
            (tpath / "exports").mkdir(parents=True, exist_ok=True)
            (tpath / "exports" / "bracket.dxf").write_text(
                "0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0\n20\n0\n11\n10\n21\n0\n0\nENDSEC\n0\nEOF\n",
                encoding="ascii",
            )
            vr_out = io.StringIO()
            with (
                mock.patch("sw_kit.session.connect", return_value=(object(), {"pid": 99999})),
                mock.patch("sw_kit.session.release_dir", return_value=True),
                mock.patch("sw_kit.inspect.inspect_file", return_value={"ok": True, "kind": "drawing", "view_count": 4, "dimension_count": 5, "balloon_count": 0, "bom_part_row_count": 0, "bom_tables": []}),
                contextlib.redirect_stdout(vr_out),
                contextlib.redirect_stderr(fake_err),
            ):
                rc2 = runner.main(["verify-readback", "--config", str(cfg_path), "--task-dir", str(tpath), "--spec", str(spec_file)])
            self.assertEqual(rc2, 0)
            vr_payload = json.loads(vr_out.getvalue().strip())
            self.assertTrue(vr_payload["ok"])
            drw_entry = vr_payload["data"]["drawings"]["bracket"]
            self.assertTrue(drw_entry["exists"])
            self.assertTrue(drw_entry["drawing_check"]["passed"])
            self.assertEqual(drw_entry["inspect"]["view_count"], 4)

    def test_gate6_print_capture_png_placeholder_filter_and_split_step_arcs(self) -> None:
        # 1. Template placeholder filtering ('“图样代号”', '“图样名称”', 'Material <not specified>')
        for ph in ("“图样代号”", "图样代号", '"图样名称"', "Material <not specified>", "<not specified>", '"SW-Material@p1.SLDPRT"'):
            self.assertEqual(drawing.clean_prop_value(ph), "")
        self.assertEqual(drawing.clean_prop_value("45钢"), "45钢")
        self.assertEqual(drawing.clean_prop_value("BRACKET-01"), "BRACKET-01")
        # $PRPSHEET expressions on non-placeholder fields (校核/审核/版本/替代) MUST NOT be overwritten with '45钢'!
        self.assertNotEqual(drawing.clean_prop_value('$PRPSHEET:"校核"'), "")
        self.assertIsNone(drawing.placeholder_replacement("校核", '$PRPSHEET:"校核"', "CODE1", "NAME1", "45钢"))
        self.assertIsNone(drawing.placeholder_replacement("审核", "", "CODE1", "NAME1", "45钢"))
        self.assertIsNone(drawing.placeholder_replacement("版本", "<none>", "CODE1", "NAME1", "45钢"))
        self.assertEqual(drawing.placeholder_replacement("代号", "“图样代号”", "CODE1", "NAME1", "45钢"), "CODE1")
        self.assertEqual(drawing.placeholder_replacement("名称", "“图样名称”", "CODE1", "NAME1", "45钢"), "NAME1")
        self.assertEqual(drawing.placeholder_replacement("材料", "Material <not specified>", "CODE1", "NAME1", "45钢"), "45钢")
        self.assertEqual(drawing.placeholder_replacement("", "Material <not specified>", "CODE1", "NAME1", "45钢"), "45钢")

        # 2. Split AP214 STEP 180-deg semicircular hole arcs merge into 1 hole per circle, while 90-deg corner fillets are rejected
        arcs = [
            # 4 split mounting holes (each split into two pi-radian semicircular arcs) -> must yield 4 circles, not 8!
            *(
                item
                for hx, hy in ((-0.03, -0.02), (0.03, -0.02), (-0.03, 0.02), (0.03, 0.02))
                for item in ((hx, hy, 8.0, math.pi, f"arcA_{hx}_{hy}"), (hx, hy, 8.0, math.pi, f"arcB_{hx}_{hy}"))
            ),
            # 1 full circle bore (2*pi) -> 1 circle
            (0.0, 0.04, 20.0, 2.0 * math.pi, "full_bore"),
            # 2 outer 90-deg corner fillets (pi/2) -> must be rejected!
            (-0.045, -0.035, 10.0, math.pi * 0.5, "fillet_L"),
            (0.045, -0.035, 10.0, math.pi * 0.5, "fillet_R"),
        ]
        clustered = drawing.cluster_projected_circle_arcs(arcs)
        by_diam: dict[float, int] = {}
        for _, _, d_mm, _, _ in clustered:
            by_diam[d_mm] = by_diam.get(d_mm, 0) + 1
        self.assertEqual(by_diam, {8.0: 4, 20.0: 1})

        # 3. Print-capture PNG preference backup/restore INCLUDING fresh SW 2023 swTiffPrintDPI=1 uninitialized sentinel!
        class PrintPngApp:
            def __init__(self, init_dpi: int = 1) -> None:
                self.ints = {
                    com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT: 0,
                    com_safe.SW_PREF_INT_TIFF_IMAGE_TYPE: 1,
                    com_safe.SW_PREF_INT_TIFF_PRINT_DPI: init_dpi,
                }
                self.toggles = {
                    com_safe.SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE: False,
                    com_safe.SW_PREF_TOGGLE_TIFF_SCALE_TO_FIT: False,
                    com_safe.SW_PREF_TOGGLE_TIFF_ALL_SHEETS: True,
                }
            def GetUserPreferenceIntegerValue(self, k: int) -> int: return self.ints[k]
            def SetUserPreferenceIntegerValue(self, k: int, v: int) -> None:
                # Replicate real SW 2023 behavior: rejects swTiffPrintDPI < 50 OR when screen_or_print == 0!
                if k == com_safe.SW_PREF_INT_TIFF_PRINT_DPI:
                    if int(v) < 50 or self.ints[com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT] == 0:
                        return
                self.ints[k] = int(v)
            def GetUserPreferenceToggle(self, k: int) -> bool: return self.toggles[k]
            def SetUserPreferenceToggle(self, k: int, v: bool) -> None: self.toggles[k] = bool(v)

        valid_png = (
            b"\x89PNG\r\n\x1a\n"
            + render._png_chunk(b"IHDR", b"\x00\x00\x00\x20\x00\x00\x00\x16\x08\x02\x00\x00\x00")
            + render._png_chunk(b"IDAT", b"\x78\x9c\x63\x00\x00\x00\x01\x00\x01")
            + render._png_chunk(b"IEND", b"")
        )
        for init_dpi, expected_dpi_after in ((1, 200), (300, 300)):
            with tempfile.TemporaryDirectory() as tmp:
                cdir = Path(tmp) / ".cad"
                out_png = Path(tmp) / "images" / "sheet_drw.png"
                app = PrintPngApp(init_dpi=init_dpi)
                seen_print_mode: list[int] = []

                def _fake_save_as(_doc, path, **_kw):
                    seen_print_mode.append(app.ints[com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT])
                    Path(path).write_bytes(valid_png)
                    return str(path)

                fake_doc = type("D", (), {
                    "Visible": False,
                    "ClearSelection2": lambda self, _: None,
                    "ViewZoomtofit2": lambda self: None,
                    "GraphicsRedraw2": lambda self: None,
                })()
                with (
                    mock.patch("sw_kit.com_safe.activate_doc", return_value=None),
                    mock.patch("sw_kit.com_safe.save_as", side_effect=_fake_save_as),
                ):
                    res = export.export_drawing_png_doc(app, fake_doc, Path(tmp) / "sheet.SLDDRW", out_png, cdir=cdir)
                self.assertTrue(res["drawing_check"]["passed"])
                self.assertEqual(seen_print_mode, [1], "Must switch to Print Capture (1) during PNG SaveAs")
                self.assertEqual(app.ints[com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT], 0)
                self.assertEqual(app.ints[com_safe.SW_PREF_INT_TIFF_PRINT_DPI], expected_dpi_after)
                self.assertFalse(app.toggles[com_safe.SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE])
                self.assertTrue(app.toggles[com_safe.SW_PREF_TOGGLE_TIFF_ALL_SHEETS])
                self.assertTrue(session._prefs_clean(cdir))


if __name__ == "__main__":
    unittest.main()
