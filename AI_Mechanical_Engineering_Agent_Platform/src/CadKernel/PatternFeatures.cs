using System;
using System.Collections.Generic;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    /// <summary>
    /// 特征阵列与镜像原语。
    /// 通用入口 (Linear / Circular / Mirror / MirrorBody 及无必填体积的 LinearCut) 解耦建模与解析体积断言,
    /// 支持任意方向边/基准轴/圆柱面/偏移基准面/实体平面与多实体目标;
    /// 同时保留原 LinearCut / CircularCut / MirrorCut 带 expectedMm3 的重载, 保持 REASW 回归样例完全兼容。
    /// </summary>
    public static class PatternFeatures
    {
        internal static void CheckSelection(IReadOnlyList<(int Type, int Mark)> actual, IReadOnlyList<(int Type, int Mark)> expected)
        {
            if (actual.Count != expected.Count) throw new InvalidOperationException("选择数量不符: " + actual.Count + "/" + expected.Count);
            for (int i = 0; i < expected.Count; i++)
                if (actual[i] != expected[i]) throw new InvalidOperationException("选择类型或标记不符: 第 " + (i + 1) + " 项 " + actual[i] + ", 预期 " + expected[i]);
        }

        internal static void RequireSelection(ModelDoc2 model, IReadOnlyList<(int Type, int Mark)> expected)
        {
            var manager = (SelectionMgr)model.SelectionManager;
            int count = manager.GetSelectedObjectCount2(-1);
            var actual = new List<(int Type, int Mark)>();
            for (int i = 1; i <= count; i++) actual.Add((manager.GetSelectedObjectType3(i, -1), manager.GetSelectedObjectMark(i)));
            CheckSelection(actual, expected);
        }

        internal static void ValidatePattern(int count, double spacingMm = 1)
        {
            if (count < 2 || count > 1000) throw new ArgumentOutOfRangeException(nameof(count), "阵列数量须为 2~1000");
            Parameters.Positive(spacingMm, nameof(spacingMm));
        }

        internal static void ValidateCircular(int count, double totalAngleDeg)
        {
            ValidatePattern(count);
            if (!double.IsFinite(totalAngleDeg) || totalAngleDeg <= 0 || totalAngleDeg > 360)
                throw new ArgumentOutOfRangeException(nameof(totalAngleDeg), "圆周阵列角度须在 (0, 360]°");
        }

        static void SelectEntity(ModelDoc2 model, Entity entity, bool append, int mark)
        {
            var data = (SelectData)((SelectionMgr)model.SelectionManager).CreateSelectData();
            data.Mark = mark;
            if (entity == null || !entity.Select4(append, data)) throw new InvalidOperationException("实体选择失败, mark=" + mark);
        }

        static int SelectDirection(ModelDoc2 model, object direction, bool append, int mark)
        {
            if (direction is Feature feat)
            {
                if (!feat.Select2(append, mark)) throw new InvalidOperationException("方向特征选择失败: " + feat.Name);
                string t = feat.GetTypeName2();
                return t == "RefAxis" ? (int)swSelectType_e.swSelDATUMAXES : (int)swSelectType_e.swSelBODYFEATURES;
            }
            if (direction is Edge edge)
            {
                SelectEntity(model, (Entity)edge, append, mark);
                return (int)swSelectType_e.swSelEDGES;
            }
            if (direction is Face2 face)
            {
                SelectEntity(model, (Entity)face, append, mark);
                return (int)swSelectType_e.swSelFACES;
            }
            throw new ArgumentException("不支持的方向参考类型 (需 Edge / Face2 / RefAxis Feature)", nameof(direction));
        }

        static void Seed(Feature seed)
        {
            if (seed == null) throw new ArgumentNullException(nameof(seed), "仅支持一个拉伸切除种子特征");
            RequireCutSeedType(seed.GetTypeName2(), () => seed.GetTypeName());
        }

        internal static void RequireCutSeedType(string typeName2, Func<string> underlyingType)
        {
            // 官方 2023 IFeature.GetTypeName: Instant3D 的 GetTypeName2 为 ICE 时须读取底层类型。
            // https://help.solidworks.com/2023/english/api/sldworksapi/solidworks.interop.sldworks~solidworks.interop.sldworks.ifeature~gettypename.html
            string legacy = typeName2 == "ICE" ? underlyingType() : null;
            string actual = typeName2 == "ICE" ? legacy : typeName2;
            if (actual != "Cut")
                throw new ArgumentException("仅支持一个拉伸切除种子特征: GetTypeName2=" + (typeName2 ?? "<null>") +
                    ", GetTypeName=" + (typeName2 == "ICE" ? legacy ?? "<null>" : "<未调用>"), "seed");
        }

        static void RequireNonEmptySeeds(IList<Feature> seeds)
        {
            if (seeds == null || seeds.Count == 0 || seeds.Any(s => s == null))
                throw new ArgumentException("阵列/镜像种子特征列表不能为空", nameof(seeds));
        }

        static void ClearAfterFailure(ModelDoc2 model)
        {
            // 成功路径由 Finish 严格清除; RPC 已断开时这里只尽力清理, 不覆盖原始特征调用异常。
            try { model.ClearSelection2(true); } catch { }
        }

        static Body2 SingleBody(ModelDoc2 model)
        {
            var bodies = ((PartDoc)model).GetBodies2((int)swBodyType_e.swSolidBody, false) as object[];
            if (bodies == null || bodies.Length != 1) throw new InvalidOperationException("阵列/镜像仅支持单实体零件");
            return (Body2)bodies[0];
        }

        enum VolumeExpectation { AnyChange, Decrease, Increase }

        static Feature Finish(ModelDoc2 model, Feature feature, string name, double beforeMm3, VolumeExpectation vol, double? expectedMm3 = null, int? expectedBodies = 1)
        {
            model.ClearSelection2(true);
            if (feature == null) throw new InvalidOperationException(name + " 返回 null");
            bool warning; int error = feature.GetErrorCode2(out warning);
            if (error != 0 || warning) throw new InvalidOperationException(name + " 特征错误/警告: " + error);
            if (!string.IsNullOrEmpty(name)) feature.Name = name;
            Parameters.Rebuild(model, expectedBodies);
            double after = Sw.Volume(model);
            if (!double.IsFinite(after)) throw new InvalidOperationException(name + " 体积读取无效");
            if (vol == VolumeExpectation.Decrease && after >= beforeMm3 - 1e-3) throw new InvalidOperationException(name + " 未新增切除材料");
            if (vol == VolumeExpectation.Increase && after <= beforeMm3 + 1e-3) throw new InvalidOperationException(name + " 未新增实体材料");
            if (vol == VolumeExpectation.AnyChange && Math.Abs(after - beforeMm3) < 1e-3) throw new InvalidOperationException(name + " 未改变模型体积");
            if (expectedMm3.HasValue) Parameters.AssertVolume(model, expectedMm3.Value);
            return feature;
        }

        static Edge FindAxisEdge(Body2 body, int axis, out bool edgeFlipped)
        {
            edgeFlipped = false;
            foreach (object item in (object[])body.GetEdges() ?? new object[0])
            {
                var edge = (Edge)item;
                var curve = (Curve)edge.GetCurve();
                if (curve == null || !curve.IsLine()) continue;
                var start = edge.GetStartVertex() as Vertex; var end = edge.GetEndVertex() as Vertex;
                if (start == null || end == null) continue;
                var a = (double[])start.GetPoint(); var b = (double[])end.GetPoint();
                if (Math.Abs(b[axis] - a[axis]) <= 1e-6 || Enumerable.Range(0, 3).Any(i => i != axis && Math.Abs(b[i] - a[i]) > 1e-7)) continue;
                edgeFlipped = b[axis] < a[axis];
                return edge;
            }
            return null;
        }

        // ======================================================================== 线性阵列
        /// <summary>通用线性阵列 (支持单向或双向、任意边/基准轴方向、单个或多个凸台/切除种子特征、多实体零件)。</summary>
        public static Feature Linear(ModelDoc2 model, IList<Feature> seeds, object dir1, int count1, double spacing1Mm,
            bool reverse1 = false, object dir2 = null, int count2 = 1, double spacing2Mm = 0, bool reverse2 = false,
            string name = "LinearPattern", int? expectedBodies = null)
        {
            RequireNonEmptySeeds(seeds);
            ValidatePattern(count1, spacing1Mm);
            bool twoDir = dir2 != null && count2 > 1;
            if (twoDir) ValidatePattern(count2, spacing2Mm);
            Parameters.Activate(model);
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                var expected = new List<(int Type, int Mark)>();
                expected.Add((SelectDirection(model, dir1, false, 1), 1));
                if (twoDir) expected.Add((SelectDirection(model, dir2, true, 2), 2));
                foreach (var s in seeds)
                {
                    if (!s.Select2(true, 4)) throw new InvalidOperationException("线阵种子选择失败: " + s.Name);
                    expected.Add(((int)swSelectType_e.swSelBODYFEATURES, 4));
                }
                RequireSelection(model, expected);
                Feature pattern = model.FeatureManager.FeatureLinearPattern5(
                    count1, spacing1Mm * Sw.MM, twoDir ? count2 : 1, twoDir ? spacing2Mm * Sw.MM : 0.01,
                    reverse1, reverse2, "", "", false, false, false, false, false, false, false, false, false, false, 0, 0, false, false);
                return Finish(model, pattern, name, before, VolumeExpectation.AnyChange, expectedMm3: null, expectedBodies: expectedBodies);
            }
            finally { ClearAfterFailure(model); }
        }

        /// <summary>沿模型坐标轴的直边作单向等距切除阵列 (无强制解析体积断言, 支持通过 body 指定多实体目标)。</summary>
        public static Feature LinearCut(ModelDoc2 model, Feature seed, int axis, int count, double spacingMm,
            bool reverse = false, string name = "LinearCutPattern", Body2 body = null)
        {
            ValidatePattern(count, spacingMm); Seed(seed);
            if (axis < 0 || axis > 2) throw new ArgumentOutOfRangeException(nameof(axis));
            Parameters.Activate(model);
            Body2 target = body ?? SingleBody(model);
            Edge direction = FindAxisEdge(target, axis, out bool edgeFlipped);
            if (direction == null) throw new InvalidOperationException("找不到指定方向直边");
            bool flip = reverse ? !edgeFlipped : edgeFlipped;
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                SelectEntity(model, (Entity)direction, false, 1);
                if (!seed.Select2(true, 4)) throw new InvalidOperationException("线阵种子选择失败");
                RequireSelection(model, new[] { ((int)swSelectType_e.swSelEDGES, 1), ((int)swSelectType_e.swSelBODYFEATURES, 4) });
                Feature pattern = model.FeatureManager.FeatureLinearPattern5(count, spacingMm * Sw.MM, 1, 0.01,
                    flip, false, "", "", false, false, false, false, false, false, false, false, false, false, 0, 0, false, false);
                return Finish(model, pattern, name, before, VolumeExpectation.Decrease, expectedMm3: null, expectedBodies: body == null ? 1 : (int?)null);
            }
            finally { ClearAfterFailure(model); }
        }

        /// <summary>沿模型坐标轴的直边作单向等距切除阵列并核对解析体积; count 包含种子。</summary>
        public static Feature LinearCut(ModelDoc2 model, Feature seed, int axis, int count, double spacingMm, double expectedMm3, string name = "LinearCutPattern")
        {
            Parameters.Positive(expectedMm3, nameof(expectedMm3));
            Feature f = LinearCut(model, seed, axis, count, spacingMm, reverse: false, name: name, body: null);
            Parameters.AssertVolume(model, expectedMm3);
            return f;
        }

        // ======================================================================== 圆周阵列
        /// <summary>通用圆周阵列 (支持任意基准轴 RefAxis / 圆柱面 Face2 / 圆边 Edge, 支持任意角度与多个种子特征)。</summary>
        public static Feature Circular(ModelDoc2 model, IList<Feature> seeds, object axisOrFace, int count,
            double totalAngleDeg = 360.0, bool equalSpacing = true, bool reverse = false, string name = "CircularPattern", int? expectedBodies = null)
        {
            RequireNonEmptySeeds(seeds);
            ValidateCircular(count, totalAngleDeg);
            Parameters.Activate(model);
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                var expected = new List<(int Type, int Mark)>();
                expected.Add((SelectDirection(model, axisOrFace, false, 1), 1));
                foreach (var s in seeds)
                {
                    if (!s.Select2(true, 4)) throw new InvalidOperationException("圆阵种子选择失败: " + s.Name);
                    expected.Add(((int)swSelectType_e.swSelBODYFEATURES, 4));
                }
                RequireSelection(model, expected);
                double rad = totalAngleDeg * Math.PI / 180.0;
                Feature pattern = model.FeatureManager.FeatureCircularPattern4(count, rad, reverse, "", false, equalSpacing, false);
                return Finish(model, pattern, name, before, VolumeExpectation.AnyChange, expectedMm3: null, expectedBodies: expectedBodies);
            }
            finally { ClearAfterFailure(model); }
        }

        /// <summary>以过模型原点、平行 Z 的外圆柱面为方向, 完整一周等角度切除阵列。</summary>
        public static Feature CircularCut(ModelDoc2 model, Feature seed, double outerRadiusMm, int count, double expectedMm3, string name = "CircularCutPattern")
        {
            ValidatePattern(count); Parameters.Positive(outerRadiusMm, nameof(outerRadiusMm)); Parameters.Positive(expectedMm3, nameof(expectedMm3)); Seed(seed);
            Parameters.Activate(model);
            var candidates = new List<Face2>();
            foreach (object item in (object[])SingleBody(model).GetFaces())
            {
                var face = (Face2)item; var surface = (Surface)face.GetSurface();
                if (!surface.IsCylinder()) continue;
                var p = (double[])surface.CylinderParams;
                if (Math.Abs(p[6] / Sw.MM - outerRadiusMm) <= 1e-6 && Math.Abs(Math.Abs(p[5]) - 1) <= 1e-6 && Math.Abs(p[0]) <= 1e-9 && Math.Abs(p[1]) <= 1e-9)
                    candidates.Add(face);
            }
            if (candidates.Count != 1) throw new InvalidOperationException("外圆柱方向面不唯一: " + candidates.Count);
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                SelectEntity(model, (Entity)candidates[0], false, 1);
                if (!seed.Select2(true, 4)) throw new InvalidOperationException("圆阵种子选择失败");
                RequireSelection(model, new[] { ((int)swSelectType_e.swSelFACES, 1), ((int)swSelectType_e.swSelBODYFEATURES, 4) });
                Feature pattern = model.FeatureManager.FeatureCircularPattern4(count, 2 * Math.PI, false, "", false, true, false);
                return Finish(model, pattern, name, before, VolumeExpectation.Decrease, expectedMm3: expectedMm3, expectedBodies: 1);
            }
            finally { ClearAfterFailure(model); }
        }

        // ======================================================================== 镜像
        /// <summary>围绕任意基准面 (含偏移基准面) 镜像一个或多个特征。</summary>
        public static Feature Mirror(ModelDoc2 model, IList<Feature> seeds, Feature mirrorPlane,
            string name = "MirrorFeature", bool geometryPattern = false, int? expectedBodies = null)
        {
            RequireNonEmptySeeds(seeds);
            if (mirrorPlane == null) throw new ArgumentNullException(nameof(mirrorPlane));
            Parameters.Activate(model);
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                var expected = new List<(int Type, int Mark)>();
                for (int i = 0; i < seeds.Count; i++)
                {
                    if (!seeds[i].Select2(i > 0, 1)) throw new InvalidOperationException("镜像种子选择失败: " + seeds[i].Name);
                    expected.Add(((int)swSelectType_e.swSelBODYFEATURES, 1));
                }
                if (!mirrorPlane.Select2(true, 2)) throw new InvalidOperationException("镜像基准面选择失败: " + mirrorPlane.Name);
                expected.Add(((int)swSelectType_e.swSelDATUMPLANES, 2));
                RequireSelection(model, expected);
                Feature mirror = model.FeatureManager.InsertMirrorFeature2(false, geometryPattern, true, false, 0);
                return Finish(model, mirror, name, before, VolumeExpectation.AnyChange, expectedMm3: null, expectedBodies: expectedBodies);
            }
            finally { ClearAfterFailure(model); }
        }

        /// <summary>围绕任意平面实体面镜像一个或多个特征。</summary>
        public static Feature Mirror(ModelDoc2 model, IList<Feature> seeds, Face2 mirrorFace,
            string name = "MirrorFeature", bool geometryPattern = false, int? expectedBodies = null)
        {
            RequireNonEmptySeeds(seeds);
            if (mirrorFace == null || !((Surface)mirrorFace.GetSurface()).IsPlane())
                throw new ArgumentException("镜像参考面必须是平面", nameof(mirrorFace));
            Parameters.Activate(model);
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                var expected = new List<(int Type, int Mark)>();
                for (int i = 0; i < seeds.Count; i++)
                {
                    if (!seeds[i].Select2(i > 0, 1)) throw new InvalidOperationException("镜像种子选择失败: " + seeds[i].Name);
                    expected.Add(((int)swSelectType_e.swSelBODYFEATURES, 1));
                }
                SelectEntity(model, (Entity)mirrorFace, true, 2);
                expected.Add(((int)swSelectType_e.swSelFACES, 2));
                RequireSelection(model, expected);
                Feature mirror = model.FeatureManager.InsertMirrorFeature2(false, geometryPattern, true, false, 0);
                return Finish(model, mirror, name, before, VolumeExpectation.AnyChange, expectedMm3: null, expectedBodies: expectedBodies);
            }
            finally { ClearAfterFailure(model); }
        }

        /// <summary>围绕任意基准面镜像实体 (Mark 256 = 实体, Mark 2 = 镜像面)。</summary>
        public static Feature MirrorBody(ModelDoc2 model, Body2 body, Feature mirrorPlane, bool merge = true, string name = "MirrorBody")
        {
            if (body == null) throw new ArgumentNullException(nameof(body));
            if (mirrorPlane == null) throw new ArgumentNullException(nameof(mirrorPlane));
            Parameters.Activate(model);
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                var sd = (SelectData)((SelectionMgr)model.SelectionManager).CreateSelectData();
                sd.Mark = 256;
                if (!body.Select2(false, sd)) throw new InvalidOperationException("镜像实体选择失败");
                if (!mirrorPlane.Select2(true, 2)) throw new InvalidOperationException("镜像基准面选择失败: " + mirrorPlane.Name);
                RequireSelection(model, new[] { ((int)swSelectType_e.swSelSOLIDBODIES, 256), ((int)swSelectType_e.swSelDATUMPLANES, 2) });
                Feature mirror = model.FeatureManager.InsertMirrorFeature2(true, false, merge, false, 0);
                return Finish(model, mirror, name, before, VolumeExpectation.Increase, expectedMm3: null, expectedBodies: null);
            }
            finally { ClearAfterFailure(model); }
        }

        /// <summary>围绕三个标准基准面之一镜像一个切除特征, 不复制实体。</summary>
        public static Feature MirrorCut(ModelDoc2 model, Feature seed, int plane, double expectedMm3, string name = "MirrorCutFeature")
        {
            Parameters.Positive(expectedMm3, nameof(expectedMm3)); Seed(seed);
            if (plane < 0 || plane > 2) throw new ArgumentOutOfRangeException(nameof(plane));
            Parameters.Activate(model); SingleBody(model);
            model.ClearSelection2(true);
            double before = Sw.Volume(model);
            try
            {
                if (!seed.Select2(false, 1) || !Sw.Planes(model)[plane].Select2(true, 2)) throw new InvalidOperationException("镜像种子或基准面选择失败");
                RequireSelection(model, new[] { ((int)swSelectType_e.swSelBODYFEATURES, 1), ((int)swSelectType_e.swSelDATUMPLANES, 2) });
                Feature mirror = model.FeatureManager.InsertMirrorFeature2(false, false, true, false, 0);
                return Finish(model, mirror, name, before, VolumeExpectation.Decrease, expectedMm3: expectedMm3, expectedBodies: 1);
            }
            finally { ClearAfterFailure(model); }
        }
    }
}
