using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    /// <summary>
    /// 具名长度尺寸、草图约束、配置与单配置方程式原语。
    /// 保留原有 Block / ConstrainedCylinder / DriveSingleConfiguration 兼容入口,
    /// 同时提供可复用于多特征零件的通用草图尺寸、多特征命名及全局变量绑定能力 (仍严守单配置 Add2 边界, 不支持多配置 Add3)。
    /// </summary>
    public static class Parameters
    {
        public const string Profile = "ParameterProfile", Boss = "ParameterBoss", BaseConfiguration = "Base";

        internal static void Positive(double value, string name)
        {
            if (!double.IsFinite(value) || value <= 0) throw new ArgumentOutOfRangeException(name, "必须是有限正数");
        }

        internal static void Identifier(string value, string name)
        {
            if (string.IsNullOrWhiteSpace(value) || value.Any(c => c == '@' || c == '"' || char.IsControl(c)))
                throw new ArgumentException("名称不能为空, 不能含 @、引号或控制字符", name);
        }

        public static string DimensionName(string name, string owner)
        {
            Identifier(name, nameof(name)); Identifier(owner, nameof(owner));
            return name + "@" + owner;
        }

        internal static string VariableEquation(string name, double millimeters)
        {
            Identifier(name, nameof(name)); Positive(millimeters, nameof(millimeters));
            return "\"" + name + "\" = " + millimeters.ToString("R", CultureInfo.InvariantCulture) + "mm";
        }

        internal static string DrivingEquation(string dimension, string variable)
        {
            ValidateDimensionName(dimension); Identifier(variable, nameof(variable));
            return "\"" + dimension + "\" = \"" + variable + "\"";
        }

        internal static void ValidateDimensionName(string name)
        {
            string[] fields = (name ?? "").Split('@');
            if (fields.Length != 2) throw new ArgumentException("尺寸名须为 Name@Feature", nameof(name));
            Identifier(fields[0], nameof(name)); Identifier(fields[1], nameof(name));
        }

        /// <summary>在方程式列表中查找全局变量定义 `"var" = ...` 的索引, 未找到返回 -1。</summary>
        internal static int FindVariableEquationIndex(IEnumerable<string> equations, string variable)
        {
            Identifier(variable, nameof(variable));
            string prefix = "\"" + variable + "\"";
            int i = 0;
            foreach (string raw in equations ?? Enumerable.Empty<string>())
            {
                string s = (raw ?? "").TrimStart();
                if (s.StartsWith(prefix, StringComparison.Ordinal))
                {
                    string rest = s.Substring(prefix.Length).TrimStart();
                    if (rest.StartsWith("=", StringComparison.Ordinal)) return i;
                }
                i++;
            }
            return -1;
        }

        internal static void Activate(ModelDoc2 model)
        {
            Sw.Activate(model);
            var active = Sw.App.ActiveDoc as ModelDoc2;
            if (active == null || active.GetTitle() != model.GetTitle() || active.GetPathName() != model.GetPathName())
                throw new InvalidOperationException("活动文档与参数操作目标不一致");
        }

        static Dimension FindDimension(ModelDoc2 model, string name)
        {
            ValidateDimensionName(name);
            return model.Parameter(name) as Dimension ?? throw new InvalidOperationException("找不到具名尺寸 " + name);
        }

        static double ValueMm(Dimension dimension)
        {
            var values = dimension.GetSystemValue3((int)swInConfigurationOpts_e.swThisConfiguration, null) as Array;
            if (values == null || values.Length != 1) throw new InvalidOperationException("当前配置尺寸读数个数不是 1");
            double value = Convert.ToDouble(values.GetValue(0), CultureInfo.InvariantCulture) / Sw.MM;
            Positive(value, "尺寸读数");
            return value;
        }

        static void NameAndSet(Dimension dimension, string name, double valueMm)
        {
            if (dimension == null) throw new InvalidOperationException("驱动尺寸创建失败");
            Identifier(name, nameof(name)); Positive(valueMm, nameof(valueMm));
            dimension.Name = name;
            int result = dimension.SetSystemValue3(valueMm * Sw.MM, (int)swSetValueInConfiguration_e.swSetValue_InThisConfiguration, null);
            if (result != (int)swSetValueReturnStatus_e.swSetValue_Successful || dimension.DrivenState != (int)swDimensionDrivenState_e.swDimensionDriving)
                throw new InvalidOperationException("尺寸不是可驱动状态或赋值失败: " + name + ", status=" + result);
            if (Math.Abs(ValueMm(dimension) - valueMm) > 1e-6) throw new InvalidOperationException("尺寸赋值读回不符: " + name);
        }

        /// <summary>重命名当前活动草图特征 (sketchName 为 null 时保留 SolidWorks 默认命名)。</summary>
        public static Feature ActiveProfile(ModelDoc2 model, string sketchName = Profile)
        {
            if (model.SketchManager.ActiveSketch == null) throw new InvalidOperationException("不在草图编辑状态");
            Feature found = model.SketchManager.ActiveSketch as Feature;
            if (found == null)
            {
                for (Feature f = model.FirstFeature() as Feature; f != null; f = f.GetNextFeature() as Feature)
                    if (f.GetTypeName2() == "ProfileFeature") found = f;
            }
            if (found == null) throw new InvalidOperationException("找不到活动草图特征");
            if (sketchName != null)
            {
                Identifier(sketchName, nameof(sketchName));
                found.Name = sketchName;
            }
            return found;
        }

        /// <summary>在受约束草图中固定指定草图点 (sgFIXED)。</summary>
        public static void FixPoint(ModelDoc2 model, SketchPoint point)
        {
            if (point == null) throw new ArgumentNullException(nameof(point));
            model.ClearSelection2(true);
            if (!point.Select4(false, null)) throw new InvalidOperationException("草图点选择失败");
            PatternFeatures.RequireSelection(model, new[] { ((int)swSelectType_e.swSelSKETCHPOINTS, 0) });
            model.SketchAddConstraints("sgFIXED");
            model.ClearSelection2(true);
        }

        /// <summary>在受约束草图中给线段添加具名水平驱动尺寸并校验读回。</summary>
        public static Dimension DimHorizontal(ModelDoc2 model, SketchSegment segment, string name, double valueMm, double textXmm = 0, double textYmm = -15)
        {
            if (segment == null) throw new ArgumentNullException(nameof(segment));
            Identifier(name, nameof(name)); Positive(valueMm, nameof(valueMm));
            model.ClearSelection2(true);
            if (!segment.Select4(false, null)) throw new InvalidOperationException("水平尺寸线段选择失败: " + name);
            PatternFeatures.RequireSelection(model, new[] { ((int)swSelectType_e.swSelSKETCHSEGS, 0) });
            var display = model.AddHorizontalDimension2(textXmm * Sw.MM, textYmm * Sw.MM, 0) as DisplayDimension;
            var dim = display?.GetDimension2(0) as Dimension;
            NameAndSet(dim, name, valueMm);
            model.ClearSelection2(true);
            return dim;
        }

        /// <summary>在受约束草图中给线段添加具名竖直驱动尺寸并校验读回。</summary>
        public static Dimension DimVertical(ModelDoc2 model, SketchSegment segment, string name, double valueMm, double textXmm = -15, double textYmm = 0)
        {
            if (segment == null) throw new ArgumentNullException(nameof(segment));
            Identifier(name, nameof(name)); Positive(valueMm, nameof(valueMm));
            model.ClearSelection2(true);
            if (!segment.Select4(false, null)) throw new InvalidOperationException("竖直尺寸线段选择失败: " + name);
            PatternFeatures.RequireSelection(model, new[] { ((int)swSelectType_e.swSelSKETCHSEGS, 0) });
            var display = model.AddVerticalDimension2(textXmm * Sw.MM, textYmm * Sw.MM, 0) as DisplayDimension;
            var dim = display?.GetDimension2(0) as Dimension;
            NameAndSet(dim, name, valueMm);
            model.ClearSelection2(true);
            return dim;
        }

        /// <summary>在受约束草图中给圆添加具名直径驱动尺寸并校验读回。</summary>
        public static Dimension DimDiameter(ModelDoc2 model, SketchSegment circle, string name, double valueMm, double textXmm, double textYmm)
        {
            if (circle == null) throw new ArgumentNullException(nameof(circle));
            Identifier(name, nameof(name)); Positive(valueMm, nameof(valueMm));
            model.ClearSelection2(true);
            if (!circle.Select4(false, null)) throw new InvalidOperationException("直径圆选择失败: " + name);
            PatternFeatures.RequireSelection(model, new[] { ((int)swSelectType_e.swSelSKETCHSEGS, 0) });
            var display = model.AddDiameterDimension2(textXmm * Sw.MM, textYmm * Sw.MM, 0) as DisplayDimension;
            var dim = display?.GetDimension2(0) as Dimension;
            NameAndSet(dim, name, valueMm);
            model.ClearSelection2(true);
            return dim;
        }

        /// <summary>给已有特征的内部尺寸 (如 D1) 赋新名与数值并核对读回。</summary>
        public static void NameFeatureDimension(Feature feature, string rawDimName, string newName, double valueMm)
        {
            if (feature == null) throw new ArgumentNullException(nameof(feature));
            NameAndSet(feature.Parameter(rawDimName) as Dimension, newName, valueMm);
        }

        static Sk OpenSketchOnPlane(ModelDoc2 model, int plane, double offsetMm)
        {
            return plane == 0 ? Sk.XY(model, offsetMm) : plane == 1 ? Sk.XZ(model, offsetMm) : plane == 2 ? Sk.YZ(model, offsetMm)
                : throw new ArgumentOutOfRangeException(nameof(plane), "基准面索引须为 0(XY) / 1(XZ) / 2(YZ)");
        }

        /// <summary>
        /// 建立具名宽高深块; 默认沿用 ParameterProfile / ParameterBoss, 也可自定义特征与尺寸名称以在同一零件中建多个具名参数化特征。
        /// 拉伸仍由 Sk.Ext 执行并校验体积。
        /// </summary>
        public static Feature Block(ModelDoc2 model, double widthMm, double heightMm, double depthMm,
            string sketchName = Profile, string featureName = Boss, string widthDim = "Width", string heightDim = "Height", string depthDim = "Depth",
            int plane = 0, double planeOffsetMm = 0, int dir = 1, bool merge = true)
        {
            Positive(widthMm, nameof(widthMm)); Positive(heightMm, nameof(heightMm)); Positive(depthMm, nameof(depthMm));
            if (featureName != null) Identifier(featureName, nameof(featureName));
            Activate(model);
            bool freshPart = Sw.BodyCount(model) == 0;
            var sketch = OpenSketchOnPlane(model, plane, planeOffsetMm).Constrained();
            ActiveProfile(model, sketchName);
            var segments = model.SketchManager.CreateCenterRectangle(0, 0, 0, widthMm * Sw.MM / 2, heightMm * Sw.MM / 2, 0) as object[];
            if (segments == null) throw new InvalidOperationException("中心矩形创建失败");
            SketchSegment horizontal = null, vertical = null;
            foreach (var item in segments)
            {
                var segment = (SketchSegment)item;
                if (segment.ConstructionGeometry || segment.GetType() != (int)swSketchSegments_e.swSketchLINE) continue;
                var line = (SketchLine)item;
                var a = (SketchPoint)line.GetStartPoint2(); var b = (SketchPoint)line.GetEndPoint2();
                if (Math.Abs(a.Y - b.Y) < 1e-8 && Math.Abs(a.X - b.X) > 1e-5 && horizontal == null) horizontal = segment;
                if (Math.Abs(a.X - b.X) < 1e-8 && Math.Abs(a.Y - b.Y) > 1e-5 && vertical == null) vertical = segment;
            }
            if (horizontal == null || vertical == null) throw new InvalidOperationException("矩形轮廓缺少水平或竖直边");
            DimHorizontal(model, horizontal, widthDim, widthMm, 0, -(heightMm / 2 + 15));
            DimVertical(model, vertical, heightDim, heightMm, -(widthMm / 2 + 15), 0);
            Feature boss = sketch.Ext(depthMm, dir, merge);
            if (featureName != null) boss.Name = featureName;
            NameFeatureDimension(boss, "D1", depthDim, depthMm);
            Rebuild(model, expectedBodies: freshPart ? 1 : (int?)null);
            if (freshPart) AssertVolume(model, widthMm * heightMm * depthMm);
            return boss;
        }

        /// <summary>固定圆心 + 直径驱动的完全约束圆柱; 支持自定义草图/特征/尺寸名称与基准面偏移。</summary>
        public static Feature ConstrainedCylinder(ModelDoc2 model, double diameterMm, double depthMm, double xMm = 0, double yMm = 0,
            string sketchName = Profile, string featureName = Boss, string diameterDim = "Diameter", string depthDim = "Depth",
            int plane = 0, double planeOffsetMm = 0, int dir = 1, bool merge = true)
        {
            Positive(diameterMm, nameof(diameterMm)); Positive(depthMm, nameof(depthMm));
            if (!double.IsFinite(xMm) || !double.IsFinite(yMm)) throw new ArgumentException("圆心必须有限");
            if (featureName != null) Identifier(featureName, nameof(featureName));
            Activate(model);
            bool freshPart = Sw.BodyCount(model) == 0;
            var context = OpenSketchOnPlane(model, plane, planeOffsetMm).Constrained();
            ActiveProfile(model, sketchName);
            var circle = model.SketchManager.CreateCircleByRadius(xMm * Sw.MM, yMm * Sw.MM, 0, diameterMm * Sw.MM / 2) as SketchSegment;
            if (circle == null) throw new InvalidOperationException("圆创建失败");
            var center = ((SketchArc)circle).GetCenterPoint2() as SketchPoint;
            FixPoint(model, center);
            DimDiameter(model, circle, diameterDim, diameterMm, xMm + diameterMm, yMm + diameterMm);
            int state = ((Sketch)model.SketchManager.ActiveSketch).GetConstrainedStatus();
            if (state != (int)swConstrainedStatus_e.swFullyConstrained) throw new InvalidOperationException("圆草图未完全约束: " + state);
            var readCenter = (SketchPoint)((SketchArc)circle).GetCenterPoint2();
            if (circle.ConstructionGeometry || Math.Abs(readCenter.X / Sw.MM - xMm) > 1e-6 || Math.Abs(readCenter.Y / Sw.MM - yMm) > 1e-6 ||
                Math.Abs(((SketchArc)circle).GetRadius() / Sw.MM - diameterMm / 2) > 1e-6)
                throw new InvalidOperationException("完全约束圆的圆心或半径读回不符");
            Feature boss = context.Ext(depthMm, dir, merge);
            if (featureName != null) boss.Name = featureName;
            NameFeatureDimension(boss, "D1", depthDim, depthMm);
            Rebuild(model, expectedBodies: freshPart ? 1 : (int?)null);
            if (freshPart) AssertVolume(model, Math.PI * diameterMm * diameterMm / 4 * depthMm);
            return boss;
        }

        public static double ReadMm(ModelDoc2 model, string dimension)
        {
            Activate(model);
            return ValueMm(FindDimension(model, dimension)); // 每次读取重新取得, 不跨配置缓存 Dimension。
        }

        public static void SetMm(ModelDoc2 model, string dimension, double millimeters, int? expectedBodies = 1)
        {
            Positive(millimeters, nameof(millimeters)); Activate(model);
            var value = FindDimension(model, dimension);
            int status = value.SetSystemValue3(millimeters * Sw.MM, (int)swSetValueInConfiguration_e.swSetValue_InThisConfiguration, null);
            if (status != (int)swSetValueReturnStatus_e.swSetValue_Successful) throw new InvalidOperationException("驱动尺寸修改失败: " + dimension + ", status=" + status);
            Rebuild(model, expectedBodies);
            if (Math.Abs(ReadMm(model, dimension) - millimeters) > 1e-6) throw new InvalidOperationException("重建后具名尺寸不符: " + dimension);
        }

        public static void RenameSingleConfiguration(ModelDoc2 model, string name = BaseConfiguration)
        {
            Identifier(name, nameof(name)); Activate(model);
            if (model.GetConfigurationCount() != 1) throw new InvalidOperationException("只允许重命名新单配置零件");
            model.ConfigurationManager.ActiveConfiguration.Name = name;
            if (model.ConfigurationManager.ActiveConfiguration.Name != name) throw new InvalidOperationException("配置重命名失败");
        }

        public static void AddConfiguration(ModelDoc2 model, string name)
        {
            Identifier(name, nameof(name)); Activate(model);
            string original = model.ConfigurationManager.ActiveConfiguration.Name;
            try
            {
                if (model.GetConfigurationByName(name) != null) throw new InvalidOperationException("配置已存在: " + name);
                if (model.ConfigurationManager.AddConfiguration2(name, "参数化回归样例", "", 0, "", "", true) == null)
                    throw new InvalidOperationException("配置创建失败: " + name);
            }
            finally { SelectConfiguration(model, original); }
        }

        static void SelectConfiguration(ModelDoc2 model, string name)
        {
            if (model.ConfigurationManager.ActiveConfiguration.Name != name && !model.ShowConfiguration2(name))
                throw new InvalidOperationException("配置切换失败: " + name);
            if (model.ConfigurationManager.ActiveConfiguration.Name != name) throw new InvalidOperationException("活动配置身份不符: " + name);
            Rebuild(model);
        }

        internal static T InConfiguration<T>(Func<string> current, Action<string> select, string name, Func<T> body)
        {
            Identifier(name, nameof(name));
            string original = current();
            try
            {
                select(name);
                if (current() != name) throw new InvalidOperationException("活动配置身份不符: " + name);
                return body();
            }
            finally
            {
                select(original);
                if (current() != original) throw new InvalidOperationException("原配置恢复失败: " + original);
            }
        }

        public static T InConfiguration<T>(ModelDoc2 model, string name, Func<T> body)
        {
            Activate(model);
            return InConfiguration(() => model.ConfigurationManager.ActiveConfiguration.Name, cfg => SelectConfiguration(model, cfg), name, body);
        }

        static int FindEquationIndex(EquationMgr equations, string variable)
        {
            var existing = new List<string>();
            int count = equations.GetCount();
            for (int i = 0; i < count; i++) existing.Add(equations.get_Equation(i));
            return FindVariableEquationIndex(existing, variable);
        }

        /// <summary>单配置 Add2 设置或更新全局变量方程式 ("variable" = valueMm), 严守单配置边界, 返回方程式索引。</summary>
        public static int SetEquation(ModelDoc2 model, string variable, double valueMm, int? expectedBodies = 1)
        {
            string eq = VariableEquation(variable, valueMm);
            Activate(model);
            RequireSingleConfiguration(model.GetConfigurationCount());
            var equations = (EquationMgr)model.GetEquationMgr();
            equations.AutomaticRebuild = true;
            equations.AutomaticSolveOrder = true;
            int index = FindEquationIndex(equations, variable);
            if (index >= 0) equations.set_Equation(index, eq);
            else
            {
                index = equations.Add2(-1, eq, false);
                if (index < 0) throw new InvalidOperationException("Add2 全局变量方程式创建失败: " + variable);
            }
            equations.EvaluateAll();
            Rebuild(model, expectedBodies);
            return FindEquationIndex(equations, variable);
        }

        /// <summary>单配置 Add2 将具名尺寸绑定到已有全局变量 ("dim@feat" = "variable"), 并核对重建后读数与变量值一致。</summary>
        public static int BindDimension(ModelDoc2 model, string dimension, string variable, int? expectedBodies = 1)
        {
            string driving = DrivingEquation(dimension, variable);
            Activate(model);
            RequireSingleConfiguration(model.GetConfigurationCount());
            var equations = (EquationMgr)model.GetEquationMgr();
            equations.AutomaticRebuild = true;
            equations.AutomaticSolveOrder = true;
            if (FindEquationIndex(equations, variable) < 0) throw new InvalidOperationException("未找到全局变量方程式: " + variable);
            int idx = equations.Add2(-1, driving, false);
            if (idx < 0) throw new InvalidOperationException("Add2 驱动方程式创建失败: " + dimension);
            equations.EvaluateAll();
            Rebuild(model, expectedBodies);
            int varIdx = FindEquationIndex(equations, variable);
            if (varIdx < 0) throw new InvalidOperationException("重建后找不到全局变量方程式: " + variable);
            double expectedMm = equations.get_Value(varIdx);
            if (Math.Abs(ReadMm(model, dimension) - expectedMm) > 1e-6)
                throw new InvalidOperationException("单配置方程式未驱动尺寸: " + dimension);
            return idx;
        }

        /// <summary>单配置 Add2 路线, 显式检查初值和更新值; 不回退到尚未证实的 Add3。</summary>
        public static void DriveSingleConfiguration(ModelDoc2 model, string dimension, string variable, double initialMm, double finalMm)
        {
            SetEquation(model, variable, initialMm);
            BindDimension(model, dimension, variable);
            if (Math.Abs(ReadMm(model, dimension) - initialMm) > 1e-6) throw new InvalidOperationException("单配置方程式初值未驱动几何");
            SetEquation(model, variable, finalMm);
            if (Math.Abs(ReadMm(model, dimension) - finalMm) > 1e-6) throw new InvalidOperationException("单配置方程式更新未驱动几何");
        }

        internal static void RequireSingleConfiguration(int count)
        {
            if (count != 1) throw new InvalidOperationException("Add2 方程式仅支持单配置; 多配置 Add3 尚未验证");
        }

        public static void Rebuild(ModelDoc2 model, int? expectedBodies = 1)
        {
            model.ClearSelection2(true);
            if (model.SketchManager.ActiveSketch != null) throw new InvalidOperationException("仍在草图编辑状态");
            if (!model.EditRebuild3()) throw new InvalidOperationException("参数化重建失败");
            if (expectedBodies.HasValue && Sw.BodyCount(model) != expectedBodies.Value)
                throw new InvalidOperationException("参数化零件实体数不符: 实际 " + Sw.BodyCount(model) + ", 预期 " + expectedBodies.Value);
            for (Feature f = model.FirstFeature() as Feature; f != null; f = f.GetNextFeature() as Feature)
            {
                bool warning; int error = f.GetErrorCode2(out warning);
                if (error != 0 || warning) throw new InvalidOperationException("特征重建错误/警告: " + f.Name + ", error=" + error);
            }
        }

        public static void AssertVolume(ModelDoc2 model, double expectedMm3, double toleranceMm3 = 1e-3)
        {
            Positive(expectedMm3, nameof(expectedMm3)); Positive(toleranceMm3, nameof(toleranceMm3));
            if (toleranceMm3 >= expectedMm3) throw new ArgumentOutOfRangeException(nameof(toleranceMm3));
            model.ClearSelection2(true);
            double actual = Sw.Volume(model);
            if (!double.IsFinite(actual) || Math.Abs(actual - expectedMm3) > toleranceMm3)
                throw new InvalidOperationException(string.Format(CultureInfo.InvariantCulture, "解析体积不符: 实际 {0:R}, 预期 {1:R} ±{2:R} mm³", actual, expectedMm3, toleranceMm3));
        }

        /// <summary>生产链中重开零件核对指定配置; 最终独立只读验收由 Verification 另行执行。</summary>
        public static void CheckSavedPart(string path, string configuration, double expectedMm3, IDictionary<string, double> dimensionsMm, double toleranceMm3 = 1e-3)
        {
            Sw.CloseAll();
            ModelDoc2 model = Sw.Open(path);
            try
            {
                InConfiguration(model, configuration, () =>
                {
                    AssertVolume(model, expectedMm3, toleranceMm3);
                    foreach (var dimension in dimensionsMm)
                        if (Math.Abs(ReadMm(model, dimension.Key) - dimension.Value) > 1e-6)
                            throw new InvalidOperationException("保存后具名尺寸不符: " + configuration + "/" + dimension.Key);
                    return true;
                });
            }
            finally { Sw.Close(model); }
        }
    }
}
