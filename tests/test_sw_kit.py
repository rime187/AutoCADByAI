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


def _make_test_config(tmp_dir: Path) -> Path:
    """Return repo sworks.json when SolidWorks is installed, else write an isolated stub config for CI."""
    if compat.discover_installations():
        return REPO_ROOT / "sworks.json"
    cfg_dir = tmp_dir / "_test_cfg"
    stub_sw = cfg_dir / "stub_sw"
    stub_sw.mkdir(parents=True, exist_ok=True)
    (stub_sw / "SLDWORKS.exe").write_bytes(b"")
    cfg = json.loads((REPO_ROOT / "sworks.json").read_text(encoding="utf-8"))
    cfg["solidworks_dir"] = str(stub_sw)
    cfg_path = cfg_dir / "sworks.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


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

        # norm_path resolves Windows 8.3 short paths (e.g. RUNNER~1 / PROGRA~1) even when target file does not exist yet
        import ctypes
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        if os.path.isdir(pf):
            buf = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.kernel32.GetShortPathNameW(pf, buf, len(buf)) and buf.value:
                self.assertEqual(
                    com_safe.norm_path(Path(buf.value) / "nonexistent_83_probe.SLDPRT"),
                    com_safe.norm_path(Path(pf).resolve() / "nonexistent_83_probe.SLDPRT"),
                )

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
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = _make_test_config(tmp_path)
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
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = _make_test_config(Path(tmp))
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

            # Verify doctor also succeeds cleanly when zero SolidWorks installations exist on host (CI runner)
            with mock.patch("sw_kit.compat.discover_installations", return_value=[]):
                ci_cfg = _make_test_config(Path(tmp) / "ci_no_sw")
                ci_out, ci_err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(ci_out), contextlib.redirect_stderr(ci_err):
                    ci_code = runner.main(["doctor", "--config", str(ci_cfg)])
                self.assertEqual(ci_code, 0)
                ci_payload = json.loads(ci_out.getvalue().strip())
                self.assertTrue(ci_payload["ok"])
                self.assertEqual(ci_payload["data"]["installed_versions"], [])
                self.assertFalse(ci_payload["data"]["session"]["running"])

    def test_worker_protocol_banner_lockstep_env_and_syntax_fail_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = _make_test_config(tmp_path)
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

    def _assert_layout_clean_and_note_safe(self, lay: dict, pad: float = 13.0) -> dict[str, list[float]]:
        """Assert zero layout issues, return unpadded view outlines, and verify notes avoid views/zones."""
        self.assertTrue(lay["fits"], f"Expected clean fit, got issues: {lay['issues']}")
        self.assertEqual(lay["issues"], [])
        outlines: dict[str, list[float]] = {}
        for k, b in lay["boxes_mm"].items():
            p = 6.0 if k == "iso" else (pad * 0.8 if k == "section" else (pad * 0.6 if k == "detail" else pad))
            outlines[k] = [b[0] + p, b[1] + p, b[2] - p, b[3] - p]
        if lay.get("note_xy_mm") is not None:
            nx, ny = lay["note_xy_mm"]
            right_stack_left = min(z[0] for z in lay["reserved_mm"].values())
            nw = max(56.0, min(84.0, right_stack_left - 32.0))
            nbox = [nx, ny - 28.0, nx + nw, ny]
            for zk, zb in lay["reserved_mm"].items():
                self.assertFalse(drawing.boxes_overlap_mm(nbox, zb, 0.5), f"Note box {nbox} overlaps {zk} {zb}")
            for vk, vb in lay["boxes_mm"].items():
                self.assertFalse(drawing.boxes_overlap_mm(nbox, vb, 0.5), f"Note box {nbox} overlaps view '{vk}' {vb}")
        return outlines

    def test_balanced_centered_layout_prismatic_a4_a3_a2(self) -> None:
        # 1. No-iso 3-view on A3 must sit symmetrically near sheet center (not pinned to top-left 22/18 mm caps)
        lay_noiso = drawing.solve_sheet_layout_mm(
            "A3", {"main": (80.0, 50.0), "top": (80.0, 50.0), "side": (50.0, 50.0)}, first_angle=True
        )
        out = self._assert_layout_clean_and_note_safe(lay_noiso)
        left_m = out["main"][0] - 26.0
        right_m = (420.0 - 12.0) - out["side"][2]
        top_m = (297.0 - 12.0) - out["main"][3]
        bot_m = out["top"][1] - 12.0
        self.assertGreater(left_m, 60.0)
        self.assertGreater(top_m, 40.0)
        self.assertLessEqual(abs(left_m - right_m), 15.0)
        self.assertLessEqual(abs(top_m - bot_m), 20.0)

        # 2. Flanged bearing housing (110x60x90) on A3 auto-scale keeps crisp 1:1 with zero collisions & centered ortho
        housing_uv = drawing.estimate_unscaled_view_spans_mm([110.0, 60.0, 90.0], "prismatic")
        h_sh, h_sc, h_lay, _ = drawing.plan_initial_sheet_and_scale(housing_uv, sheet_size="A3", scale="auto", first_angle=True)
        self.assertEqual((h_sh, h_sc), ("A3", (1, 1)))
        h_out = self._assert_layout_clean_and_note_safe(h_lay)
        self.assertGreater(h_out["main"][0] - 26.0, 40.0)
        self.assertLessEqual(abs((h_out["main"][0] - 26.0) - ((420.0 - 12.0) - h_out["side"][2])), 15.0)

        # 3. Spacious 1:2 on A3 and 1:1 on A2 both center cleanly with balanced margins & breathing gaps
        for sh, sc in (("A3", "1:2"), ("A2", "1:1")):
            s_out, sc_out, lay, _ = drawing.plan_initial_sheet_and_scale(housing_uv, sheet_size=sh, scale=sc, first_angle=True)
            self.assertEqual(s_out, sh)
            o = self._assert_layout_clean_and_note_safe(lay)
            w, h = lay["width_mm"], lay["height_mm"]
            l_m = o["main"][0] - 26.0
            r_all = (w - 12.0) - max(v[2] for v in o.values())
            t_m = (h - 12.0) - o["main"][3]
            b_m = o["top"][1] - 12.0
            self.assertGreater(l_m, 45.0)
            self.assertGreater(t_m, 50.0)
            self.assertLessEqual(abs(l_m - r_all), 16.0)
            self.assertLessEqual(abs(t_m - b_m), 20.0)
            # Modest gap breathing (> base 34 mm when sheet has spare room)
            self.assertGreater(o["side"][0] - o["main"][2], 42.0)
            self.assertGreater(o["main"][1] - o["top"][3], 42.0)

        # 4. Small prismatic part on A4 stays clear of A4 title block with balanced vertical centering
        small_uv = drawing.estimate_unscaled_view_spans_mm([50.0, 35.0, 30.0], "prismatic")
        a4_sh, a4_sc, a4_lay, _ = drawing.plan_initial_sheet_and_scale(small_uv, sheet_size="A4", scale="1:1", first_angle=True)
        self.assertEqual((a4_sh, a4_sc), ("A4", (1, 1)))
        a4_o = self._assert_layout_clean_and_note_safe(a4_lay)
        self.assertLessEqual(abs(((210.0 - 12.0) - a4_o["main"][3]) - (a4_o["top"][1] - 12.0)), 15.0)

        # 5. Third-angle ANSI prismatic layout on A3 fits cleanly with zero overlaps
        ansi_uv = drawing.estimate_unscaled_view_spans_mm([96.0, 62.0, 64.0], "prismatic")
        _, _, ansi_lay, _ = drawing.plan_initial_sheet_and_scale(ansi_uv, sheet_size="A3", scale="auto", first_angle=False)
        self._assert_layout_clean_and_note_safe(ansi_lay)

    def test_balanced_centered_layout_axisymmetric_shafts_a4_a3_a2(self) -> None:
        # 1. 5-stage keyed transmission shaft (160x48x48) fits at crisp 1:1 on A3 with main+side centered horizontally
        shaft5_uv = drawing.estimate_unscaled_view_spans_mm([48.0, 48.0, 160.0], "axisymmetric", axis="Z")
        s_sh, s_sc, s_lay, _ = drawing.plan_initial_sheet_and_scale(shaft5_uv, sheet_size="A3", scale="auto", first_angle=True)
        self.assertEqual((s_sh, s_sc), ("A3", (1, 1)))
        s_o = self._assert_layout_clean_and_note_safe(s_lay)
        l_m = s_o["main"][0] - 26.0
        r_ortho = (420.0 - 12.0) - s_o["side"][2]
        self.assertGreater(l_m, 45.0, "Shaft main view must no longer be pinned by old 28 mm cap")
        self.assertLessEqual(abs(l_m - r_ortho), 12.0)

        # 2. Axisymmetric shafts across A4, A3 (1:2 & short 1:1), and A2 (1:1) center symmetrically above title block
        for span, sh, sc in (
            ([30.0, 30.0, 70.0], "A4", "1:1"),
            ([30.0, 30.0, 70.0], "A3", "1:1"),
            ([48.0, 48.0, 160.0], "A3", "1:2"),
            ([48.0, 48.0, 160.0], "A2", "1:1"),
        ):
            uv = drawing.estimate_unscaled_view_spans_mm(span, "axisymmetric", axis="Z")
            _, _, lay, _ = drawing.plan_initial_sheet_and_scale(uv, sheet_size=sh, scale=sc, first_angle=True)
            o = self._assert_layout_clean_and_note_safe(lay)
            w = lay["width_mm"]
            l_margin = o["main"][0] - 26.0
            r_all = (w - 12.0) - max(v[2] for v in o.values())
            self.assertLessEqual(abs(l_margin - r_all), 18.0, f"{sh} {sc}: L={l_margin:.1f} vs R={r_all:.1f}")
            if sh in ("A3", "A2"):
                self.assertGreater(l_margin, 50.0)
            self.assertGreater(lay["boxes_mm"]["main"][1], lay["reserved_mm"]["title_block"][3])

        # 3. Hollow bushing with section view fits cleanly on both A4 and A3
        bush_uv = drawing.estimate_unscaled_view_spans_mm([40.0, 55.0, 40.0], "axisymmetric", axis="Y")
        bush_uv["section"] = bush_uv["main"]
        for sh in ("A4", "A3"):
            _, _, b_lay, _ = drawing.plan_initial_sheet_and_scale(bush_uv, sheet_size=sh, scale="auto", first_angle=True)
            self._assert_layout_clean_and_note_safe(b_lay)

    def test_balanced_centered_layout_4part_assembly_with_bom_a3_a2(self) -> None:
        # 4-part bearing drive assembly (160x110x90, 4 BOM rows) on A3 (1:2) and A2 (1:1)
        asm4_uv = drawing.estimate_unscaled_view_spans_mm([160.0, 110.0, 90.0], "assembly")
        for sh, expected_sc in (("A3", (1, 2)), ("A2", (1, 1))):
            out_sh, out_sc, lay, _ = drawing.plan_initial_sheet_and_scale(
                asm4_uv, sheet_size=sh, scale="auto", first_angle=True, is_assembly=True, bom_rows=4
            )
            self.assertEqual((out_sh, out_sc), (sh, expected_sc))
            o = self._assert_layout_clean_and_note_safe(lay)
            w, h = lay["width_mm"], lay["height_mm"]
            l_m = o["main"][0] - 26.0
            r_all = (w - 12.0) - max(v[2] for v in o.values())
            t_m = (h - 12.0) - o["main"][3]
            b_m = o["top"][1] - 12.0
            ortho_cy = (o["main"][3] + o["top"][1]) * 0.5
            self.assertGreater(l_m, 30.0)
            self.assertGreater(t_m, 45.0)
            self.assertLessEqual(abs(l_m - r_all), 15.0)
            self.assertLessEqual(abs(t_m - b_m), 18.0)
            self.assertLessEqual(abs(ortho_cy - h * 0.5), 12.0)
            # Side & iso remain strictly above 4-row BOM
            bom_top = lay["reserved_mm"]["bom"][3]
            self.assertGreater(lay["boxes_mm"]["side"][1], bom_top)
            self.assertGreater(lay["boxes_mm"]["iso"][1], bom_top)

        # Tall 14-row BOM assembly on A3 automatically lifts side/iso clear of BOM with zero overlaps
        tall_bom_lay = drawing.solve_sheet_layout_mm(
            "A3",
            {"main": (60.0, 45.0), "top": (60.0, 40.0), "side": (40.0, 45.0), "iso": (65.0, 55.0)},
            first_angle=True,
            is_assembly=True,
            bom_rows=14,
        )
        self._assert_layout_clean_and_note_safe(tall_bom_lay)
        self.assertGreater(tall_bom_lay["boxes_mm"]["side"][1], tall_bom_lay["reserved_mm"]["bom"][3])

    def test_iso_right_border_breathing_room_and_scale_consistency(self) -> None:
        # Case 1 flanged bearing housing in BOTH [110,90,60] and [110,60,90] orientations + live-outline stress check
        for span in ([110.0, 90.0, 60.0], [110.0, 60.0, 90.0]):
            uv = drawing.estimate_unscaled_view_spans_mm(span, "prismatic")
            sh, sc, lay, _ = drawing.plan_initial_sheet_and_scale(uv, sheet_size="A3", scale="auto", first_angle=True)
            self.assertEqual((sh, sc), ("A3", (1, 1)))
            out = self._assert_layout_clean_and_note_safe(lay)
            gb_inner_right = 420.0 - 15.0  # A3 outer 10mm margin + 5mm GB zone strip
            self.assertGreaterEqual(gb_inner_right - out["iso"][2], 10.0, f"Iso right margin too tight for {span}: {out['iso']}")

        # Live SolidWorks GetOutline() stress check (112 x 118 mm iso at 1:1 on A3)
        live_lay = drawing.solve_sheet_layout_mm(
            "A3",
            {"main": (110.0, 90.0), "top": (110.0, 60.0), "side": (60.0, 90.0), "iso": (112.0, 118.0)},
            first_angle=True,
        )
        live_out = self._assert_layout_clean_and_note_safe(live_lay)
        self.assertGreaterEqual((420.0 - 15.0) - live_out["iso"][2], 10.0)
        self.assertAlmostEqual(drawing.ISO_VIEW_SCALE_RATIO, 0.80, places=2)

    def test_live_bom_presync_numeric_weights_and_placeholder_sanitization(self) -> None:
        # Pure numeric mass formatting strips ' kg' / converts ' g' so GB BOM equations (={2}`Weight`/1) evaluate non-zero
        self.assertEqual(drawing._format_mass_kg_num(0.209), "0.209")
        self.assertEqual(drawing._format_mass_kg_num(None, "0.525 kg"), "0.525")
        self.assertEqual(drawing._format_mass_kg_num(None, "255 g"), "0.255")
        self.assertEqual(drawing._format_mass_kg_num(0.0, "0.00"), "")

        rebuild_log: list[str] = []

        class StubCPM:
            def __init__(self, store: dict[str, str]) -> None:
                self.store = store
            def GetNames(self) -> list[str]: return list(self.store.keys())
            def Get(self, k: str) -> str: return self.store.get(k, "")
            def Delete2(self, k: str) -> int: self.store.pop(k, None); return 0
            def Add3(self, k: str, _t: int, v: str, _opt: int) -> int: self.store[str(k)] = str(v); return 0

        class StubPartDoc:
            def __init__(self, stem: str, mass_kg: float, mat: str, init_props: dict[str, str]) -> None:
                self._stem = stem
                self._mass = mass_kg
                self._mat = mat
                self.props = dict(init_props)
                self.Extension = type("E", (), {
                    "CustomPropertyManager": lambda _s, _cfg: StubCPM(self.props),
                    "CreateMassProperty2": lambda _s: type("MP", (), {"UseSystemUnits": True, "Mass": self._mass})(),
                })()
            def GetConfigurationNames(self) -> list[str]: return ["Default"]
            def GetMaterialPropertyName2(self, _cfg: str, _db: object) -> str: return self._mat
            def GetTitle(self) -> str: return f"{self._stem}.SLDPRT"

        class StubComp:
            def __init__(self, path: str, cdoc: StubPartDoc) -> None:
                self._path = path
                self._cdoc = cdoc
                self.Name2 = f"{Path(path).stem}-1"
                self.ReferencedConfiguration = "Default"
            def IsSuppressed(self) -> bool: return False
            def GetPathName(self) -> str: return self._path
            def GetModelDoc2(self) -> StubPartDoc: return self._cdoc

        p_housing = StubPartDoc("flanged_bearing_housing", 0.553, "ZL104", {"代号": "“图样代号”", "名称": "“图样名称”", "Weight": "0.553 kg"})
        p_shaft = StubPartDoc("keyed_transmission_shaft", 0.772, "40Cr", {"代号": "“图样代号”", "名称": "“图样名称”"})
        p_base = StubPartDoc("base_plate", 1.730, "45钢", {})
        p_cap = StubPartDoc("retainer_endcap", 0.255, "H62 Brass", {})
        comps = [
            StubComp(r"C:\m\flanged_bearing_housing.SLDPRT", p_housing),
            StubComp(r"C:\m\keyed_transmission_shaft.SLDPRT", p_shaft),
            StubComp(r"C:\m\base_plate.SLDPRT", p_base),
            StubComp(r"C:\m\retainer_endcap.SLDPRT", p_cap),
        ]

        class StubAsmDoc:
            def __init__(self) -> None:
                self.props: dict[str, str] = {}
                self.Extension = type("E", (), {"CustomPropertyManager": lambda _s, _cfg: StubCPM(self.props)})()
            def GetPathName(self) -> str: return r"C:\m\bearing_drive_assembly.SLDASM"
            def GetTitle(self) -> str: return "bearing_drive_assembly.SLDASM"
            def GetConfigurationNames(self) -> list[str]: return ["Default"]
            def ResolveAllLightWeightComponents(self, _w: bool) -> int: return 0
            def GetComponents(self, _top: bool) -> list[StubComp]: return comps

        # GB bottom-header BOM table initially flashing placeholders and 0.00 weights (including qty=2 on row 3)
        class StubGbBomTable:
            def __init__(self) -> None:
                self.cells = [
                    ["1", "“图样代号”", "“图样名称”", "1", "ZL104", "0.00", "0.00", ""],
                    ["2", "KEYED_TRANSMISSION_SHAFT", "keyed_transmission_shaft", "1", "40Cr", "0.00", "0.00", ""],
                    ["3", "BASE_PLATE", "base_plate", "1", "45钢", "0.00", "0.00", ""],
                    ["4", "RETAINER_ENDCAP", "retainer_endcap", "2", "H62 Brass", "0.00", "0.00", ""],
                    ["序号", "代号", "名称", "数量", "材料", "单重", "总重", "备注"],
                ]
            @property
            def TotalRowCount(self) -> int: return len(self.cells)
            @property
            def TotalColumnCount(self) -> int: return len(self.cells[0])
            def GetHeaderStyle(self) -> int: return 2
            def GetComponentsCount(self, r: int) -> int: return 1 if r < 4 else 0
            def GetComponents2(self, r: int) -> list[StubComp]: return [comps[r]] if r < 4 else []
            def DisplayedText(self, r: int, c: int) -> str: return self.cells[r][c]
            def SetCellText(self, r: int, c: int, val: str) -> None: self.cells[r][c] = str(val)

        bom_tbl = StubGbBomTable()
        seen_opts: list[int] = []

        class StubMainView:
            def GetName2(self) -> str: return "Drawing View1"
            def GetOutline(self) -> list[float]: return [0.070, 0.175, 0.150, 0.230]
            def InsertBomTable4(self, *_a) -> StubGbBomTable:
                # Child properties MUST ALREADY be synced cleanly before InsertBomTable4 executes!
                assert p_housing.props["代号"] == "FLANGED_BEARING_HOUSING"
                assert p_housing.props["Weight"] == "0.553"
                assert p_shaft.props["Weight"] == "0.772"
                return bom_tbl

        class StubDrwDoc:
            def __init__(self) -> None:
                self.props: dict[str, str] = {}
                self.Extension = type("E", (), {
                    "CustomPropertyManager": lambda _s, _cfg: StubCPM(self.props),
                    "SelectByID2": lambda *_a: True,
                })()
            def ClearSelection2(self, _all: bool) -> None: pass
            def EditRebuild3(self) -> bool: rebuild_log.append("EditRebuild3"); return True
            def ForceRebuild3(self, top_only: bool) -> bool: rebuild_log.append(f"ForceRebuild3({top_only})"); return True
            def GraphicsRedraw2(self) -> None: rebuild_log.append("GraphicsRedraw2")
            def CreateAutoBalloonOptions(self) -> object: return type("ABO", (), {"Layout": 0})()
            def AutoBalloon5(self, opts: object) -> list[object]:
                seen_opts.append(int(getattr(opts, "Layout", -1)))
                return [object(), object(), object(), object()]

        db = DrawingBuilder(object(), doc=StubDrwDoc())
        db.sheet_size = "A3"
        db.standard = "gb"
        db.views["main"] = StubMainView()
        asm_doc = StubAsmDoc()

        tbl, n_bal = db.insert_bom_and_balloons(model_doc=asm_doc)
        self.assertIs(tbl, bom_tbl)
        self.assertEqual(n_bal, 4)
        # 1. AutoBalloon5 defaults to TOP perimeter (never colliding with bottom width dimension!)
        self.assertEqual(seen_opts, [com_safe.SW_BALLOON_LAYOUT_TOP])
        # 2. Live GUI rebuild + redraw executed immediately around BOM creation & sanitization
        self.assertIn("EditRebuild3", rebuild_log)
        self.assertIn("ForceRebuild3(True)", rebuild_log)
        self.assertIn("GraphicsRedraw2", rebuild_log)
        # 3. Placeholders removed and real non-zero 单重/总重 populated (including 2 * 0.255 = 0.51 for qty=2!)
        self.assertEqual(bom_tbl.cells[0][1], "FLANGED_BEARING_HOUSING")
        self.assertEqual(bom_tbl.cells[0][2], "flanged_bearing_housing")
        self.assertEqual((bom_tbl.cells[0][5], bom_tbl.cells[0][6]), ("0.55", "0.55"))
        self.assertEqual((bom_tbl.cells[1][5], bom_tbl.cells[1][6]), ("0.77", "0.77"))
        self.assertEqual((bom_tbl.cells[2][5], bom_tbl.cells[2][6]), ("1.73", "1.73"))
        self.assertEqual((bom_tbl.cells[3][5], bom_tbl.cells[3][6]), ("0.26", "0.51"))

    def test_autoballoon_layout_right_fallback_and_balloon_aware_dimension_staggering(self) -> None:
        # 1. When main view is very close to top border (< 18 mm below 282mm on A3), layout chooses RIGHT instead of TOP
        db = DrawingBuilder(object(), doc=type("D", (), {"ClearSelection2": lambda s, a: None})())
        db.sheet_size = "A3"
        high_view = type("V", (), {"GetOutline": lambda s: [0.070, 0.210, 0.150, 0.270]})()
        normal_view = type("V", (), {"GetOutline": lambda s: [0.070, 0.175, 0.150, 0.230]})()
        self.assertEqual(db._choose_balloon_layout(normal_view), com_safe.SW_BALLOON_LAYOUT_TOP)
        self.assertEqual(db._choose_balloon_layout(high_view), com_safe.SW_BALLOON_LAYOUT_RIGHT)

        # 2. _clean_and_stagger_dimensions pushes a dimension annotation cleanly away from a colliding BOM balloon
        moved_pos: list[tuple[float, float]] = []

        class StubAnn:
            def __init__(self, x_mm: float, y_mm: float) -> None:
                self._x, self._y = x_mm * com_safe.MM, y_mm * com_safe.MM
            def GetPosition(self) -> list[float]: return [self._x, self._y, 0.0]
            def SetPosition2(self, x: float, y: float, _z: float) -> None:
                self._x, self._y = x, y
                moved_pos.append((round(x / com_safe.MM, 2), round(y / com_safe.MM, 2)))

        class StubBalloonNote:
            def __init__(self, x_mm: float, y_mm: float) -> None:
                self._ann = StubAnn(x_mm, y_mm)
            def IsBomBalloon(self) -> bool: return True
            def HasBalloon(self) -> bool: return True
            def GetAnnotation(self) -> StubAnn: return self._ann
            def GetNext(self) -> object: return None

        class StubDim:
            def GetType(self) -> int: return com_safe.SW_DIM_PARAM_LINEAR
            def GetSystemValue3(self, *_a) -> tuple[float]: return (0.160,)

        class StubDispDim:
            def __init__(self, x_mm: float, y_mm: float) -> None:
                self._ann = StubAnn(x_mm, y_mm)
            def Diametric(self) -> bool: return False
            def GetText(self, _which: int) -> str: return ""
            def IsHoleCallout(self) -> bool: return False
            def GetDimension2(self, _i: int) -> StubDim: return StubDim()
            def GetAnnotation(self) -> StubAnn: return self._ann
            def GetNext5(self) -> object: return None

        # View outline [70, 175, 150, 230]; bottom dimension initially at (110, 167) right on top of balloon at (112, 166)
        view_with_collision = type("V", (), {
            "GetOutline": lambda s: [0.070, 0.175, 0.150, 0.230],
            "GetFirstDisplayDimension5": lambda s: StubDispDim(110.0, 167.0),
            "GetFirstNote": lambda s: StubBalloonNote(112.0, 166.0),
        })()
        db.views["main"] = view_with_collision
        cnt, lin_vals, _ = db._clean_and_stagger_dimensions()
        self.assertEqual(cnt, 1)
        self.assertIn(160.0, lin_vals)
        self.assertTrue(moved_pos, "Dimension overlapping BOM balloon must be staggered clear")
        final_x, final_y = moved_pos[-1]
        self.assertGreaterEqual(abs(final_y - 166.0), 12.0, f"Dimension {(final_x, final_y)} still too close to balloon (112, 166)")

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
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            cfg_path = _make_test_config(tpath)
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


class TestReleaseAuditHardening(unittest.TestCase):
    def test_english_only_host_template_sheetformat_and_bom_fallbacks_with_projection_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prog_data = root / "ProgramData"
            sw_dir = root / "SW2024"
            tpl_dir = prog_data / "SOLIDWORKS" / "SOLIDWORKS 2024" / "templates"
            en_sf_dir = prog_data / "SOLIDWORKS" / "SOLIDWORKS 2024" / "lang" / "english" / "sheetformat"
            en_tut_dir = sw_dir / "lang" / "english" / "tutorial"
            en_bom_dir = sw_dir / "lang" / "english"
            for d in (tpl_dir, en_sf_dir, en_tut_dir, en_bom_dir):
                d.mkdir(parents=True, exist_ok=True)

            # English-only installation: NO gb_a3.drwdot, NO Chinese-Simplified, NO gb-bom-material.sldbomtbt
            portrait_drwdot = tpl_dir / "a4 - portrait.drwdot"
            default_drwdot = tpl_dir / "Drawing.drwdot"
            tutorial_drwdot = en_tut_dir / "tutorial.drwdot"
            iso_slddrt = en_sf_dir / "a3 - iso.slddrt"
            ansi_slddrt = en_sf_dir / "a3 - ansi.slddrt"
            en_bom = en_bom_dir / "bom-standard.sldbomtbt"
            for f in (portrait_drwdot, default_drwdot, tutorial_drwdot, iso_slddrt, ansi_slddrt, en_bom):
                f.write_text("stub", encoding="utf-8")

            with (
                mock.patch.dict(os.environ, {"ProgramData": str(prog_data)}),
                mock.patch("sw_kit.compat.read_registry_templates", return_value={"part_template": None, "assembly_template": None, "drawing_template": None}),
            ):
                # 1. standard="gb" falls back to Drawing.drwdot (preferring non-portrait) + a3 - iso.slddrt + bom-standard.sldbomtbt
                drwdot, slddrt = compat.resolve_drawing_template_and_format(None, "A3", standard="gb", year=2024, sw_dir=sw_dir)
                self.assertEqual(Path(drwdot).resolve(), default_drwdot.resolve())
                self.assertEqual(Path(slddrt).resolve(), iso_slddrt.resolve())
                bom_path = compat.resolve_bom_template(None, standard="gb", year=2024, sw_dir=sw_dir)
                self.assertEqual(Path(bom_path).resolve(), en_bom.resolve())

                # 2. If a3 - iso.slddrt and Drawing.drwdot are absent, falls back to tutorial.drwdot + a3 - ansi.slddrt
                iso_slddrt.unlink()
                default_drwdot.unlink()
                portrait_drwdot.unlink()
                drwdot2, slddrt2 = compat.resolve_drawing_template_and_format(None, "A3", standard="gb", year=2024, sw_dir=sw_dir)
                self.assertEqual(Path(drwdot2).resolve(), tutorial_drwdot.resolve())
                self.assertEqual(Path(slddrt2).resolve(), ansi_slddrt.resolve())

                # 3. Verify DrawingBuilder still enforces First-Angle for gb/iso and Third-Angle for ansi via SetupSheet5
                setup_calls: list[tuple] = []
                proj_prefs: list[int] = []

                class StubSheet:
                    def GetName(self) -> str: return "Sheet1"
                    def GetProperties2(self) -> list[float]: return [8.0, 12.0, 1.0, 1.0, 0.0, 0.42, 0.297]
                    def SetScale(self, *a) -> bool: return True

                class StubDrwDoc:
                    def SetUserPreferenceIntegerValue(self, k: int, v: int) -> None:
                        if k == com_safe.SW_PREF_INT_DRAWING_PROJECTION_TYPE:
                            proj_prefs.append(int(v))
                    def GetCurrentSheet(self) -> StubSheet: return StubSheet()
                    def SetupSheet5(self, *args) -> bool:
                        setup_calls.append(args)
                        return True
                    def ForceRebuild3(self, _top: bool) -> bool: return True

                class StubSwApp:
                    RevisionNumber = "32.0.0"
                    GetExecutablePath = str(sw_dir / "SLDWORKS.exe")
                    def GetUserPreferenceStringValue(self, _k: int) -> str: return ""
                    def DocumentVisible(self, _v: bool, _t: int) -> None: pass
                    def NewDocument(self, *_a) -> StubDrwDoc: return StubDrwDoc()

                db_gb = DrawingBuilder(StubSwApp())
                db_gb.new_drawing(sheet_size="A3", standard="gb", scale="1:2")
                self.assertEqual(setup_calls[-1][5], True)  # First-Angle enforced despite English ANSI sheetformat fallback!
                self.assertEqual(proj_prefs[-1], com_safe.SW_FIRST_ANGLE_PROJECTION)

                db_iso = DrawingBuilder(StubSwApp())
                db_iso.new_drawing(sheet_size="A3", standard="iso", scale="1:1")
                self.assertEqual(setup_calls[-1][5], True)
                self.assertEqual(proj_prefs[-1], com_safe.SW_FIRST_ANGLE_PROJECTION)

                db_ansi = DrawingBuilder(StubSwApp())
                db_ansi.new_drawing(sheet_size="A3", standard="ansi", scale="1:1")
                self.assertEqual(setup_calls[-1][5], False)  # Third-Angle enforced for ANSI
                self.assertEqual(proj_prefs[-1], com_safe.SW_THIRD_ANGLE_PROJECTION)

                # 4. Bare install without any .slddrt sheet format returns slddrt=None and SW_TEMPLATE_NONE without crashing
                ansi_slddrt.unlink()
                drwdot3, slddrt3 = compat.resolve_drawing_template_and_format(None, "A3", standard="gb", year=2024, sw_dir=sw_dir)
                self.assertEqual(Path(drwdot3).resolve(), tutorial_drwdot.resolve())
                self.assertIsNone(slddrt3)
                db_bare = DrawingBuilder(StubSwApp())
                db_bare.new_drawing(sheet_size="A3", standard="gb")
                self.assertEqual(setup_calls[-1][2], com_safe.SW_TEMPLATE_NONE)

    def test_generate_drawings_file_all_iterates_all_parts_and_assemblies_without_pack_duplication(self) -> None:
        import zlib

        def _mini_pdf(tag: str) -> bytes:
            st = zlib.compress(f"BT ({tag}) Tj ET".encode("ascii"))
            body = (
                b"%PDF-1.4\n"
                b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
                b"2 0 obj\n<< /Type /Pages /Count 1 /Kids [3 0 R] /MediaBox [0 0 842 595] /Resources << >> >>\nendobj\n"
                b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>\nendobj\n"
                + f"4 0 obj\n<< /Length {len(st)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
                + st
                + b"\nendstream\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
            )
            return body

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "runs" / "all_demo"
            mdir = tdir / "models"
            edir = tdir / "exports"
            cdir = Path(tmp) / ".cad"
            mdir.mkdir(parents=True, exist_ok=True)
            edir.mkdir(parents=True, exist_ok=True)

            p_brk = mdir / "bracket.SLDPRT"
            p_shf = mdir / "stepped_shaft.SLDPRT"
            p_asm = mdir / "bracket_shaft_asm.SLDASM"
            for p in (p_brk, p_shf, p_asm):
                p.write_text("model", encoding="utf-8")

            # Standard 3D spec without drawings[] (like demo_spec.json)
            spec_no_drws = {
                "meta": {"task_id": "all_demo", "name": "AllDemo", "units": "mm", "description": "d"},
                "parts": [{"id": "bracket"}, {"id": "stepped_shaft"}],
                "assemblies": [{"id": "bracket_shaft_asm"}],
            }
            # Explicit drawings[] contract (e.g., e2e HTTP spec declaring specific drawing targets + extra 'dwg')
            spec_with_drws = {
                **spec_no_drws,
                "drawings": [
                    {
                        "id": "bracket",
                        "target_id": "bracket",
                        "target_kind": "part",
                        "sheet_size": "A3",
                        "formats": ["slddrw", "pdf", "dxf", "dwg", "png"],
                        "expected": {"min_views": 3},
                    },
                    {
                        "id": "bracket_shaft_asm",
                        "target_id": "bracket_shaft_asm",
                        "target_kind": "assembly",
                        "formats": ["slddrw", "pdf", "dxf", "png"],
                        "expected": {"min_views": 3, "require_bom": True},
                    },
                ],
            }

            calls: list[tuple[str, list[str], str]] = []

            def _fake_single(_sw_app, model_path, task_dir, _cad_dir, drawing_id=None, sheet_size="auto", formats=None, **_kw):
                mp = Path(model_path).resolve()
                did = str(drawing_id or mp.stem)
                fmts = list(formats or ["slddrw", "pdf", "dxf", "png"])
                calls.append((did, fmts, str(sheet_size)))
                pdf_p = Path(task_dir) / "exports" / f"{did}.pdf"
                pdf_p.write_bytes(_mini_pdf(did))
                is_asm = mp.suffix.lower() == ".sldasm"
                return {
                    "id": did,
                    "source_file": str(mp),
                    "kind": "assembly" if is_asm else "part",
                    "geometry_class": "assembly" if is_asm else "prismatic",
                    "slddrw_path": str(Path(task_dir) / "drawings" / f"{did}.SLDDRW"),
                    "sheet_size": "A3",
                    "scale": "1:1",
                    "projection": "first_angle",
                    "standard": "gb",
                    "reflow_attempts": 0,
                    "view_count": 4,
                    "views": [],
                    "dimension_count": 4,
                    "balloon_count": 2 if is_asm else 0,
                    "bom_row_count": 2 if is_asm else 0,
                    "exports": {f: (str(pdf_p) if f == "pdf" else f"{did}.{f}") for f in fmts},
                    "drawing_check": {"passed": True, "checks": {}, "issues": []},
                    "_child_parts": [str(p_brk), str(p_shf)] if is_asm else [],
                }

            with mock.patch("sw_kit.drawing.generate_single_drawing", side_effect=_fake_single):
                # Case A: file="all" without drawings[] iterates every part in spec["parts"] and every assembly in spec["assemblies"]
                res_a = drawing.generate_drawings(object(), "all", tdir, cdir, spec=spec_no_drws, pack=False)
                self.assertEqual([d["id"] for d in res_a["drawings"]], ["bracket", "stepped_shaft", "bracket_shaft_asm"])
                self.assertEqual(len(calls), 3)

                # Case B: file="all" + pack=True without drawings[] -> generates all 3 once (0 duplicate child parts!) + 3-page pack_pdf
                calls.clear()
                res_b = drawing.generate_drawings(object(), "all", tdir, cdir, spec=spec_no_drws, pack=True)
                self.assertEqual([d["id"] for d in res_b["drawings"]], ["bracket", "stepped_shaft", "bracket_shaft_asm"])
                self.assertEqual(len(calls), 3, "pack=True with file='all' must not duplicate already-generated child parts")
                self.assertIsNotNone(res_b["pack_pdf"])
                chk_pack = export.verify_pdf_file(res_b["pack_pdf"])
                self.assertTrue(chk_pack["passed"])
                self.assertEqual(chk_pack["page_count"], 3)

                # Case C: Explicit drawings[] contract generates declared drawings (2) & honors sheet_size="A3" + extra "dwg"
                calls.clear()
                res_c = drawing.generate_drawings(
                    object(), "all", tdir, cdir, spec=spec_with_drws, pack=False, formats=["slddrw", "pdf", "dxf", "png"]
                )
                self.assertEqual([d["id"] for d in res_c["drawings"]], ["bracket", "bracket_shaft_asm"])
                self.assertEqual(len(calls), 2)
                self.assertIn("dwg", calls[0][1])
                self.assertEqual(calls[0][2], "A3")
                # Caller explicit sheet_size="A2" overrides spec.drawings[].sheet_size
                calls.clear()
                drawing.generate_drawings(object(), "all", tdir, cdir, spec=spec_with_drws, sheet_size="A2", pack=False)
                self.assertEqual(calls[0][2], "A2")

                # Case D: Reverse order [assembly, child_part] in drawings[] with pack=True deduplicates child_part in outer loop
                calls.clear()
                rev_spec = {**spec_no_drws, "drawings": list(reversed(spec_with_drws["drawings"]))}
                res_d = drawing.generate_drawings(object(), "all", tdir, cdir, spec=rev_spec, pack=True)
                self.assertEqual([d["id"] for d in res_d["drawings"]], ["bracket_shaft_asm", "bracket", "stepped_shaft"])
                self.assertEqual(len(calls), 3)

                # Case E: CLI runner dispatch with `--file all --spec <spec.json>`
                calls.clear()
                cfg_path = _make_test_config(Path(tmp))
                spec_path = tdir / "spec.json"
                spec_path.write_text(json.dumps(spec_no_drws), encoding="utf-8")
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with (
                    mock.patch("sw_kit.session.connect", return_value=(object(), {"pid": 1234})),
                    mock.patch("sw_kit.session.release_dir", return_value=True),
                    contextlib.redirect_stdout(out_buf),
                    contextlib.redirect_stderr(err_buf),
                ):
                    rc = runner.main([
                        "drawing", "--config", str(cfg_path),
                        "--file", "all", "--task-dir", str(tdir), "--spec", str(spec_path), "--pack",
                    ])
                self.assertEqual(rc, 0)
                env = json.loads(out_buf.getvalue().strip())
                self.assertTrue(env["ok"])
                self.assertEqual([d["id"] for d in env["data"]["drawings"]], ["bracket", "stepped_shaft", "bracket_shaft_asm"])

                # Missing declared model raises FileNotFoundError instead of silently skipping
                p_shf.unlink()
                with self.assertRaises(FileNotFoundError):
                    drawing.generate_drawings(object(), "all", tdir, cdir, spec=spec_no_drws, pack=False)

    def test_drawing_builder_scripted_section_detail_notes_dims_bom_save_and_direct_exports(self) -> None:
        add_to_db_history: list[bool] = []
        section_calls: list[tuple] = []
        detail_calls: list[tuple] = []
        closed_docs: list[str] = []

        class StubView:
            def __init__(self, name: str, outline_m: list[float], pos_m: list[float]) -> None:
                self._name = name
                self._outline = outline_m
                self.Position = pos_m
                self.ScaleDecimal = 1.0
                self.Angle = 0.0
            def GetName2(self) -> str: return self._name
            def GetOutline(self) -> list[float]: return self._outline
            def SetDisplayMode3(self, *_a) -> bool: return True
            def AutoInsertCenterMarks2(self, *_a) -> bool: return True
            def InsertBomTable4(self, *_a) -> object:
                return type("Tbl", (), {"TotalRowCount": 2, "TotalColumnCount": 3, "GetRowHeight": lambda s, r: 0.008})()
            def GetFirstDisplayDimension5(self) -> object: return None
            def ModelToViewTransform(self) -> object:
                return type("Xf", (), {"ArrayData": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.1, 0.15, 0.0, 1.0, 0.0, 0.0, 0.0]})()
            def GetVisibleEntities2(self, _comp: object, et: int) -> list:
                if et == com_safe.SW_VIEW_ENTITY_VERTEX:
                    v1 = type("V", (), {"GetPoint": lambda s: [0.0, 0.0, 0.0], "Select4": lambda s, app, d: True})()
                    v2 = type("V", (), {"GetPoint": lambda s: [0.1, 0.08, 0.0], "Select4": lambda s, app, d: True})()
                    return [v1, v2]
                return []

        class StubSketchSeg:
            def Select4(self, _append: bool, _data: object) -> bool: return True

        class StubSketchMgr:
            def __init__(self) -> None:
                self._add_to_db = False
            @property
            def AddToDB(self) -> bool: return self._add_to_db
            @AddToDB.setter
            def AddToDB(self, val: bool) -> None:
                self._add_to_db = bool(val)
                add_to_db_history.append(bool(val))
            def CreateLine(self, *_a) -> StubSketchSeg:
                assert self._add_to_db, "SketchManager.AddToDB must be True during section line creation"
                return StubSketchSeg()
            def CreateCircleByRadius(self, *_a) -> StubSketchSeg:
                assert self._add_to_db, "SketchManager.AddToDB must be True during detail circle creation"
                return StubSketchSeg()

        class StubDrwExt:
            def __init__(self) -> None:
                self.props: dict[str, str] = {}
            def SelectByID2(self, *_a) -> bool: return True
            def CustomPropertyManager(self, _cfg: str) -> object:
                props = self.props
                return type("CPM", (), {
                    "Add3": lambda s, k, t, v, opt: (props.__setitem__(str(k), str(v)) or 0),
                    "GetNames": lambda s: list(props.keys()),
                    "Get": lambda s, k: props.get(k, ""),
                })()
            def SaveAs3(self, path: str, *_a) -> bool:
                p = Path(path)
                if p.suffix.lower() == ".pdf":
                    p.write_bytes(b"%PDF-1.4\n1 0 obj\n<< /Type /Page >>\nendobj\n%%EOF\n")
                elif p.suffix.lower() == ".dxf":
                    p.write_text("0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0\n20\n0\n11\n10\n21\n0\n0\nENDSEC\n0\nEOF\n", encoding="ascii")
                elif p.suffix.lower() == ".png":
                    p.write_bytes(
                        b"\x89PNG\r\n\x1a\n"
                        + render._png_chunk(b"IHDR", b"\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00")
                        + render._png_chunk(b"IDAT", b"\x78\x9c\x63\x00\x00\x00\x01\x00\x01")
                        + render._png_chunk(b"IEND", b"")
                    )
                else:
                    p.write_bytes(b"SLDDRW_BINARY")
                return True

        class StubDrwDoc:
            def __init__(self) -> None:
                self.Visible = True
                self._path = ""
                self.Extension = StubDrwExt()
                self.SketchManager = StubSketchMgr()
                self.notes: list[str] = []
                self._v_idx = 0
            def GetPathName(self) -> str: return self._path
            def GetTitle(self) -> str: return Path(self._path).name if self._path else "Draw1"
            def SetUserPreferenceIntegerValue(self, *_a) -> None: pass
            def GetCurrentSheet(self) -> object:
                return type("Sh", (), {
                    "GetName": lambda s: "Sheet1",
                    "GetProperties2": lambda s: [8.0, 12.0, 1.0, 1.0, 1.0, 0.42, 0.297],
                    "SetScale": lambda s, *a: True,
                })()
            def SetupSheet5(self, *_a) -> bool: return True
            def ForceRebuild3(self, _top: bool) -> bool: return True
            def ClearSelection2(self, _all: bool) -> None: pass
            def ActivateView(self, _name: str) -> bool: return True
            def ActivateSheet(self, _name: str) -> bool: return True
            def ViewZoomtofit2(self) -> None: pass
            def GraphicsRedraw2(self) -> None: pass
            def InsertCenterLine2(self) -> None: pass
            def InsertModelAnnotations3(self, *_a) -> object: return None
            def AddHorizontalDimension2(self, *_a) -> object: return object()
            def AddVerticalDimension2(self, *_a) -> object: return object()
            def CreateAutoBalloonOptions(self) -> object: return type("ABO", (), {})()
            def AutoBalloon5(self, _opts: object) -> list[object]: return [object(), object()]
            def EditTemplate(self) -> None: pass
            def EditSheet(self) -> None: pass
            def GetFirstView(self) -> object: return None
            def InsertNote(self, txt: str) -> object:
                self.notes.append(txt)
                return type("Nt", (), {
                    "SetHeight": lambda s, h: None,
                    "SetTextJustification": lambda s, j: None,
                    "GetAnnotation": lambda s: type("Ann", (), {"SetLeader3": lambda a, *x: None, "SetPosition2": lambda a, *x: None})(),
                })()
            def CreateDrawViewFromModelView3(self, _mp: str, vname: str, x: float, y: float, _z: float) -> object:
                # Simulate localized Chinese host rejecting '*Front' and accepting '*前视' even when model_doc=None!
                if vname == "*Front":
                    return None
                self._v_idx += 1
                return StubView(f"Drawing View{self._v_idx}", [x - 0.04, y - 0.03, x + 0.04, y + 0.03], [x, y])
            def CreateUnfoldedViewAt3(self, x: float, y: float, _z: float, _b: bool) -> object:
                self._v_idx += 1
                return StubView(f"Drawing View{self._v_idx}", [x - 0.04, y - 0.025, x + 0.04, y + 0.025], [x, y])
            def CreateSectionViewAt5(self, x: float, y: float, _z: float, label: str, opts: int, *_a) -> object:
                section_calls.append((round(x / com_safe.MM, 2), round(y / com_safe.MM, 2), label, opts))
                self._v_idx += 1
                return StubView(f"Section View {label}", [x - 0.03, y - 0.03, x + 0.03, y + 0.03], [x, y])
            def CreateDetailViewAt4(self, x: float, y: float, _z: float, _style: int, d_num: float, d_den: float, label: str, *_a) -> object:
                detail_calls.append((round(x / com_safe.MM, 2), round(y / com_safe.MM, 2), d_num, d_den, label))
                self._v_idx += 1
                return StubView(f"Detail View {label}", [x - 0.025, y - 0.025, x + 0.025, y + 0.025], [x, y])

        class StubApp:
            def __init__(self) -> None:
                self.ActiveDoc: StubDrwDoc | None = None
                self.ints = {
                    com_safe.SW_PREF_INT_DXF_OUTPUT_NO_SCALE: 0,
                    com_safe.SW_PREF_INT_DXF_VERSION: 7,
                    com_safe.SW_PREF_INT_DXF_MULTI_SHEET_OPTION: 0,
                    com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT: 0,
                    com_safe.SW_PREF_INT_TIFF_IMAGE_TYPE: 1,
                    com_safe.SW_PREF_INT_TIFF_PRINT_DPI: 200,
                }
                self.doubles = {com_safe.SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR: 1.0}
                self.toggles = {
                    com_safe.SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP: False,
                    com_safe.SW_PREF_TOGGLE_DXF_MAPPING: False,
                    com_safe.SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE: False,
                    com_safe.SW_PREF_TOGGLE_TIFF_SCALE_TO_FIT: False,
                    com_safe.SW_PREF_TOGGLE_TIFF_ALL_SHEETS: False,
                }
            def DocumentVisible(self, *_a) -> None: pass
            def NewDocument(self, *_a) -> StubDrwDoc:
                self.ActiveDoc = StubDrwDoc()
                return self.ActiveDoc
            def ActivateDoc3(self, *_a) -> object: return self.ActiveDoc
            def GetExportFileData(self, *_a) -> object: return None
            def GetUserPreferenceIntegerValue(self, k: int) -> int: return self.ints[k]
            def SetUserPreferenceIntegerValue(self, k: int, v: int) -> None: self.ints[k] = int(v)
            def GetUserPreferenceDoubleValue(self, k: int) -> float: return self.doubles[k]
            def SetUserPreferenceDoubleValue(self, k: int, v: float) -> None: self.doubles[k] = float(v)
            def GetUserPreferenceToggle(self, k: int) -> bool: return self.toggles[k]
            def SetUserPreferenceToggle(self, k: int, v: bool) -> None: self.toggles[k] = bool(v)
            def CloseDoc(self, name: str) -> None: closed_docs.append(name)
            def GetOpenDocumentByName(self, _p: str) -> object: return None

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            cdir = tdir / ".cad"
            part_path = tdir / "bracket.SLDPRT"
            part_path.write_bytes(b"PART")
            drw_dot = tdir / "gb_a3.drwdot"
            drw_dot.write_text("tpl", encoding="utf-8")
            bom_tbt = tdir / "gb-bom.sldbomtbt"
            bom_tbt.write_text("bom", encoding="utf-8")
            out_drw = tdir / "drawings" / "bracket.SLDDRW"

            app = StubApp()
            pool = com_safe.DocPool(max_docs=4)
            com_safe.set_warm_pool(pool)
            try:
                with (
                    mock.patch("sw_kit.compat.resolve_drawing_template_and_format", return_value=(str(drw_dot), None)),
                    mock.patch("sw_kit.compat.resolve_bom_template", return_value=str(bom_tbt)),
                ):
                    with DrawingBuilder(app) as db:
                        db.new_drawing(sheet_size="A3", standard="gb", scale=(1, 1))
                        v_main = db.place_model_view(part_path, "front", 115.0, 195.0, slot_name="front")
                        db.place_unfolded_view("front", 115.0, 95.0, slot_name="top")
                        db.place_model_view(part_path, "isometric", 335.0, 215.0, slot_name="iso")
                        sec_a = db.add_section_view("front", orientation="vertical", offset_mm=0.0, label="A")
                        sec_c = db.add_section_view(v_main, orientation="horizontal", offset_mm=4.0, label="C")
                        det_b = db.add_detail_view("front", center_uv_mm=(0.0, 15.0), radius_mm=12.0, scale_factor=2.0, label="B")
                        self.assertIsNotNone(sec_a)
                        self.assertIsNotNone(sec_c)
                        self.assertIsNotNone(det_b)
                        self.assertIn("section", db.views)
                        self.assertIn("section_c", db.views)
                        self.assertIn("detail", db.views)

                        db.auto_dimension()
                        tbl, n_bal = db.insert_bom_and_balloons()
                        self.assertIsNotNone(tbl)
                        self.assertEqual(n_bal, 2)
                        db.populate_title_block_and_notes(
                            stem="bracket",
                            is_assembly=False,
                            title_block={"title": "支架总成", "material": "6061-T6", "company": "TestCorp"},
                            notes=["1. 未注公差按 GB/T 1804-m 执行。"],
                        )
                        db.add_note("检验章: PASS", x_mm=40.0, y_mm=20.0)

                        # Save keeping doc open for direct PDF/DXF/PNG export, then exit context manager -> auto-parks in DocPool!
                        saved = db.save(out_drw, close=False)
                        app.ActiveDoc._path = saved
                        self.assertTrue(db.export_pdf(tdir / "exports" / "bracket.pdf")["drawing_check"]["passed"])
                        self.assertTrue(db.export_dxf(tdir / "exports" / "bracket.dxf", cad_dir=cdir)["drawing_check"]["passed"])
                        self.assertTrue(db.export_png(tdir / "images" / "bracket_drw.png", cad_dir=cdir)["drawing_check"]["passed"])

                    # Context manager exit parked the saved .SLDDRW in warm DocPool and cleared db.doc
                    self.assertIsNone(db.doc)
                    self.assertEqual(len(pool._entries), 1)
                    self.assertEqual(pool.flush(app, task_dir=tdir), 1)
                    self.assertIn("bracket.SLDDRW", closed_docs)
                    self.assertTrue(session._prefs_clean(cdir))
            finally:
                com_safe.set_warm_pool(None)

        self.assertEqual(len(section_calls), 2)
        self.assertEqual(section_calls[0][2], "A")
        self.assertEqual(section_calls[1][2], "C")
        self.assertEqual(len(detail_calls), 1)
        self.assertEqual((detail_calls[0][2], detail_calls[0][3], detail_calls[0][4]), (2.0, 1.0, "B"))
        self.assertEqual(add_to_db_history, [True, False] * 4)
        self.assertFalse(app.ActiveDoc.SketchManager.AddToDB)

    def test_import_step_to_native_multipart_assembly_virtual_non_ascii_and_subassembly(self) -> None:
        saved_order: list[str] = []
        cwd_set: list[str] = []

        class FakeChildDoc:
            def __init__(self, title: str, doc_type: int = com_safe.SW_DOC_PART) -> None:
                self._title = title
                self._type = doc_type
                self.Visible = True
                self.Extension = type("E", (), {
                    "SaveAs3": lambda s, path, *a: (saved_order.append(Path(path).name), Path(path).write_bytes(b"NATIVE"), True)[2]
                })()
            def GetTitle(self) -> str: return self._title
            def GetType(self) -> int: return self._type
            def GetPathName(self) -> str: return ""

        class FakeComp:
            def __init__(self, name: str, cdoc: FakeChildDoc | None, path: str = "", virtual: bool = False) -> None:
                self.Name2 = name
                self._cdoc = cdoc
                self._path = path
                self.IsVirtual = virtual
                self.IsSuppressed = False
            def GetPathName(self) -> str: return self._path
            def GetModelDoc2(self) -> FakeChildDoc | None: return self._cdoc
            def SaveVirtualComponent(self, target: str) -> bool:
                saved_order.append(Path(target).name)
                Path(target).write_bytes(b"VIRTUAL_SAVED")
                return True

        doc_bracket = FakeChildDoc("bracket", com_safe.SW_DOC_PART)
        doc_cn_1 = FakeChildDoc("腔体", com_safe.SW_DOC_PART)
        doc_cn_2 = FakeChildDoc("转轴", com_safe.SW_DOC_PART)
        doc_sub_asm = FakeChildDoc("sub_unit", com_safe.SW_DOC_ASSEMBLY)

        # Put sub-assembly BEFORE leaf parts in GetComponents(False) to verify leaf-first sorting!
        comps = [
            FakeComp("sub_unit-1", doc_sub_asm),
            FakeComp("bracket-1", doc_bracket),
            FakeComp("bracket-2", doc_bracket),  # Second instance of same ModelDoc2 -> must NOT duplicate save!
            FakeComp("腔体-1", doc_cn_1),         # Non-ASCII #1 -> imported_model.SLDPRT
            FakeComp("转轴-1", doc_cn_2),         # Non-ASCII #2 -> imported_model_2.SLDPRT (distinct!)
            FakeComp("vpin^asm-1", None, virtual=True),  # Virtual component -> SaveVirtualComponent
        ]

        class FakeImportedAsmDoc:
            Visible = True
            def __init__(self) -> None:
                self.Extension = type("E", (), {
                    "SaveAs3": lambda s, path, *a: (saved_order.append(Path(path).name), Path(path).write_bytes(b"ASM_SAVED"), True)[2]
                })()
            def GetType(self) -> int: return com_safe.SW_DOC_ASSEMBLY
            def GetPathName(self) -> str: return ""
            def GetTitle(self) -> str: return "bracket_shaft_asm"
            def ForceRebuild3(self, _top: bool) -> bool: return True
            def GetComponents(self, _top_only: bool) -> list[FakeComp]: return comps

        class FakeImportSwApp:
            def __init__(self, asm_doc: FakeImportedAsmDoc, tpl_file: str) -> None:
                self.asm_doc = asm_doc
                self.ActiveDoc = asm_doc
                self.toggles = {
                    com_safe.SW_PREF_TOGGLE_ALWAYS_USE_DEFAULT_TEMPLATES: False,
                    com_safe.SW_PREF_TOGGLE_ENABLE_3D_INTERCONNECT: True,
                }
                self.strs = {
                    com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_PART: tpl_file,
                    com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_ASSEMBLY: tpl_file,
                }
                self.load_toggles_snapshot: dict[int, bool] = {}
            def GetUserPreferenceToggle(self, k: int) -> bool: return self.toggles[k]
            def SetUserPreferenceToggle(self, k: int, v: bool) -> None: self.toggles[k] = bool(v)
            def GetUserPreferenceStringValue(self, k: int) -> str: return self.strs.get(k, "")
            def SetUserPreferenceStringValue(self, k: int, v: str) -> None: self.strs[k] = str(v)
            def SetCurrentWorkingDirectory(self, d: str) -> bool: cwd_set.append(d); return True
            def GetImportFileData(self, _p: str) -> object: return type("IFD", (), {"MapConfigurationData": False})()
            def LoadFile4(self, *_a) -> FakeImportedAsmDoc:
                self.load_toggles_snapshot = dict(self.toggles)
                return self.asm_doc
            def ActivateDoc3(self, *_a) -> object: return self.ActiveDoc
            def CloseDoc(self, *_a) -> None: pass
            def GetOpenDocumentByName(self, *_a) -> object: return None

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            step_file = tdir / "bracket_shaft_asm.step"
            step_file.write_text("ISO-10303-21;\nNEXT_ASSEMBLY_USAGE_OCCURRENCE();\nEND-ISO-10303-21;\n", encoding="ascii")
            tpl_dummy = tdir / "default.prtdot"
            tpl_dummy.write_text("tpl", encoding="utf-8")
            models_dir = tdir / "models"

            app = FakeImportSwApp(FakeImportedAsmDoc(), str(tpl_dummy))
            with mock.patch("sw_kit.com_safe.activate_doc", return_value=None):
                imp = drawing.import_step_to_native(app, step_file, models_dir)

            self.assertEqual(imp["kind"], "assembly")
            self.assertTrue(imp["imported_from_step"])
            self.assertEqual(Path(imp["native_path"]).resolve(), (models_dir / "bracket_shaft_asm.SLDASM").resolve())
            self.assertEqual(cwd_set, [str(models_dir.resolve())])

            # During LoadFile4: default templates forced ON and 3D Interconnect forced OFF; both restored afterwards!
            self.assertEqual(app.load_toggles_snapshot[com_safe.SW_PREF_TOGGLE_ALWAYS_USE_DEFAULT_TEMPLATES], True)
            self.assertEqual(app.load_toggles_snapshot[com_safe.SW_PREF_TOGGLE_ENABLE_3D_INTERCONNECT], False)
            self.assertEqual(app.toggles[com_safe.SW_PREF_TOGGLE_ALWAYS_USE_DEFAULT_TEMPLATES], False)
            self.assertEqual(app.toggles[com_safe.SW_PREF_TOGGLE_ENABLE_3D_INTERCONNECT], True)

            # Leaf parts saved first (bracket once, 2 distinct non-ASCII parts, 1 virtual part), then sub-assembly, then top assembly!
            self.assertEqual(
                saved_order,
                [
                    "bracket.SLDPRT",
                    "imported_model.SLDPRT",
                    "imported_model_2.SLDPRT",
                    "vpin.SLDPRT",
                    "sub_unit.SLDASM",
                    "bracket_shaft_asm.SLDASM",
                ],
            )

    def test_doc_pool_flush_and_close_task_docs_evict_slddrw_first_and_restore_all_5_prefs_resilience(self) -> None:
        close_order: list[str] = []

        class OpenDocStub:
            def __init__(self, path: str, nxt: object = None) -> None:
                self._path = path
                self._nxt = nxt
                self.Visible = True
            def GetPathName(self) -> str: return self._path
            def GetTitle(self) -> str: return Path(self._path).name
            def GetNext(self) -> object: return self._nxt

        class FlushAppStub:
            def __init__(self, first_doc: object = None) -> None:
                self._first = first_doc
            def GetFirstDocument(self) -> object: return self._first
            def CloseDoc(self, name: str) -> None: close_order.append(name)
            def GetOpenDocumentByName(self, _p: str) -> object: return None

        with tempfile.TemporaryDirectory() as tmp:
            t1 = Path(tmp) / "runs" / "task_alpha"
            t2 = Path(tmp) / "runs" / "task_beta"
            (t1 / "models").mkdir(parents=True)
            (t1 / "drawings").mkdir(parents=True)
            (t2 / "drawings").mkdir(parents=True)

            p_prt = t1 / "models" / "bracket.SLDPRT"
            p_asm = t1 / "models" / "asm.SLDASM"
            p_drw = t1 / "drawings" / "asm.SLDDRW"
            p_other = t2 / "drawings" / "other.SLDDRW"
            for p in (p_prt, p_asm, p_drw, p_other):
                p.write_text("x", encoding="utf-8")

            # 1. DocPool.flush evicts .SLDDRW first, .SLDASM second, .SLDPRT third, and leaves other tasks untouched
            app = FlushAppStub()
            pool = com_safe.DocPool(max_docs=8)
            pool.park(app, OpenDocStub(str(p_prt)), str(p_prt))
            pool.park(app, OpenDocStub(str(p_asm)), str(p_asm))
            pool.park(app, OpenDocStub(str(p_drw)), str(p_drw))
            pool.park(app, OpenDocStub(str(p_other)), str(p_other))

            flushed = pool.flush(app, task_dir=str(t1).lower())  # Case-insensitive Windows path match
            self.assertEqual(flushed, 3)
            self.assertEqual(close_order, ["asm.SLDDRW", "asm.SLDASM", "bracket.SLDPRT"])
            self.assertEqual(len(pool._entries), 1)

            # 2. session.close_task_docs ALSO closes .SLDDRW -> .SLDASM -> .SLDPRT in reverse-dependency order
            close_order.clear()
            d4 = OpenDocStub(str(p_other), None)
            d3 = OpenDocStub(str(p_drw), d4)
            d2 = OpenDocStub(str(p_asm), d3)
            d1 = OpenDocStub(str(p_prt).upper(), d2)
            app2 = FlushAppStub(first_doc=d1)
            closed_cnt = session.close_task_docs(app2, task_dir=t1)
            self.assertEqual(closed_cnt, 3)
            self.assertEqual(close_order, ["asm.SLDDRW", "asm.SLDASM", "BRACKET.SLDPRT"])

            # 3. restore_all_prefs continues through all 5 backups even when 1 fails readback
            cdir = Path(tmp) / ".cad"
            cdir.mkdir(parents=True)

            class All5PrefsApp:
                def __init__(self) -> None:
                    self.ints = {
                        com_safe.SW_PREF_INT_STEP_AP: 214,
                        com_safe.SW_PREF_INT_DXF_OUTPUT_NO_SCALE: 1,
                        com_safe.SW_PREF_INT_DXF_VERSION: 7,
                        com_safe.SW_PREF_INT_DXF_MULTI_SHEET_OPTION: 0,
                        com_safe.SW_PREF_INT_TIFF_SCREEN_OR_PRINT: 1,
                        com_safe.SW_PREF_INT_TIFF_IMAGE_TYPE: 1,
                        com_safe.SW_PREF_INT_TIFF_PRINT_DPI: 200,
                    }
                    self.doubles = {
                        com_safe.SW_PREF_DBL_DXF_OUTPUT_SCALE_FACTOR: 1.0,
                        com_safe.SW_PREF_DBL_VIEW_ANIM_SPEED: 0.0,
                        com_safe.SW_PREF_DBL_MATE_ANIM_SPEED: 0.0,
                        com_safe.SW_PREF_DBL_VIEW_TRANS_HIDE_SHOW: 0.0,
                        com_safe.SW_PREF_DBL_VIEW_TRANS_ISOLATE: 0.0,
                    }
                    self.toggles = {
                        com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE: False,
                        com_safe.SW_PREF_TOGGLE_STEP_EXPORT_FACE_EDGE_PROPS: True,
                        com_safe.SW_PREF_TOGGLE_STEP_EXPORT_APPEARANCES: True,
                        com_safe.SW_PREF_TOGGLE_DXF_DONT_SHOW_MAP: True,
                        com_safe.SW_PREF_TOGGLE_DXF_MAPPING: False,
                        com_safe.SW_PREF_TOGGLE_TIFF_USE_SHEET_SIZE: True,
                        com_safe.SW_PREF_TOGGLE_TIFF_SCALE_TO_FIT: True,
                        com_safe.SW_PREF_TOGGLE_TIFF_ALL_SHEETS: False,
                        com_safe.SW_PREF_TOGGLE_AUTO_NORMAL_TO_SKETCH: False,
                    }
                    self.fail_step_ap = True

                def GetUserPreferenceIntegerValue(self, k: int) -> int:
                    if self.fail_step_ap and k == com_safe.SW_PREF_INT_STEP_AP:
                        return 999
                    return self.ints[k]
                def SetUserPreferenceIntegerValue(self, k: int, v: int) -> None: self.ints[k] = int(v)
                def GetUserPreferenceDoubleValue(self, k: int) -> float: return self.doubles[k]
                def SetUserPreferenceDoubleValue(self, k: int, v: float) -> None: self.doubles[k] = float(v)
                def GetUserPreferenceToggle(self, k: int) -> bool: return self.toggles[k]
                def SetUserPreferenceToggle(self, k: int, v: bool) -> None: self.toggles[k] = bool(v)

            papp = All5PrefsApp()
            (cdir / "sw_pref_orig.txt").write_text("True", encoding="utf-8")
            (cdir / "sw_export_prefs_orig.json").write_text(json.dumps([203, False, False]), encoding="utf-8")
            (cdir / "sw_dxf_prefs_orig.json").write_text(json.dumps([0, 2.0, 4, 2, False, True]), encoding="utf-8")
            (cdir / "sw_img_prefs_orig.json").write_text(json.dumps([0, 1, 300, False, False, True]), encoding="utf-8")
            (cdir / "sw_anim_prefs_orig.json").write_text(json.dumps([True, 0.5, 0.5, 0.2, 0.25]), encoding="utf-8")

            with self.assertRaises(RuntimeError) as ctx:
                session.restore_all_prefs(papp, cdir)
            self.assertIn("STEP export preferences", str(ctx.exception))
            # The 4 non-failing preference backups MUST be restored and deleted even though STEP export failed!
            self.assertFalse((cdir / "sw_pref_orig.txt").exists())
            self.assertTrue((cdir / "sw_export_prefs_orig.json").is_file())
            self.assertFalse((cdir / "sw_dxf_prefs_orig.json").exists())
            self.assertFalse((cdir / "sw_img_prefs_orig.json").exists())
            self.assertFalse((cdir / "sw_anim_prefs_orig.json").exists())
            self.assertTrue(papp.toggles[com_safe.SW_PREF_TOGGLE_INPUT_DIM_VAL_ON_CREATE])
            self.assertEqual(papp.ints[com_safe.SW_PREF_INT_TIFF_PRINT_DPI], 300)
            self.assertAlmostEqual(papp.doubles[com_safe.SW_PREF_DBL_VIEW_ANIM_SPEED], 0.5)

            # Fix STEP readback -> final restore cleans the last file
            papp.fail_step_ap = False
            self.assertTrue(session.restore_all_prefs(papp, cdir))
            self.assertTrue(session._prefs_clean(cdir))

    def test_unicode_chinese_paths_notes_and_worker_cli_pure_ascii_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = _make_test_config(Path(tmp))
            cn_dir = Path(tmp) / "中文任务_⌀20"
            cn_dir.mkdir(parents=True)
            spec_file = cn_dir / "spec.json"
            spec_file.write_text(
                json.dumps({"meta": {"task_id": "cn_t1", "name": "支架总成 ⌀20", "units": "mm", "description": "中文说明"}}, ensure_ascii=False),
                encoding="utf-8",
            )
            script_file = cn_dir / "build_中文.py"
            script_file.write_text(
                "from pathlib import Path\n"
                "print('日志输出: 技术要求 4x ⌀8 孔, 材料 45钢')\n"
                "(Path(drawings_dir) / '支架_drw.SLDDRW').write_bytes(b'DRW')\n",
                encoding="utf-8",
            )
            reqs = [
                {
                    "id": 1,
                    "argv": [
                        "run-script", "--config", str(cfg_path), "--kind", "drawing",
                        "--script", str(script_file), "--task-dir", str(cn_dir), "--spec", str(spec_file),
                    ],
                },
                {"id": 2, "argv": ["__exit__"]},
            ]
            fake_in = io.StringIO("\n".join(json.dumps(r, ensure_ascii=False) for r in reqs) + "\n")
            fake_out = io.StringIO()
            with (
                mock.patch("sw_kit.session.connect", return_value=(object(), {"pid": 7777, "creation_filetime": "999"})),
                mock.patch("sw_kit.session.release_dir", return_value=True),
                mock.patch("sw_kit.session.read_pid_record", return_value=None),
            ):
                rc = runner.run_worker(stdin=fake_in, stdout=fake_out)
            self.assertEqual(rc, 0)
            lines = [ln for ln in fake_out.getvalue().splitlines() if ln.strip()]
            self.assertTrue(all(ord(c) < 128 for ln in lines for c in ln), "Worker stdout must be 100% pure ASCII")
            resp = json.loads(lines[1])
            self.assertTrue(resp["ok"])
            self.assertIn("4x ⌀8", resp["stderr"])
            self.assertTrue(resp["data"]["outputs"][0].endswith("支架_drw.SLDDRW"))


if __name__ == "__main__":
    unittest.main()
