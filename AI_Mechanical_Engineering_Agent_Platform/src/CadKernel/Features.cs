using System;
using System.Collections.Generic;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    /// <summary>
    /// 基准轴、圆角、倒角、扫掠、放样、抽壳与实体平面查找等补充建模特征。
    /// 与 Sk 相同的原则: 特征 API 失败时不抛异常, 因此每个特征后均核对非空、重建错误码与体积变化。
    /// </summary>
    public static class Features
    {
        const double MM = Sw.MM;

        internal static void ValidateChamfer(double distMm, double angleDeg)
        {
            Parameters.Positive(distMm, nameof(distMm));
            if (!double.IsFinite(angleDeg) || angleDeg <= 0 || angleDeg >= 90)
                throw new ArgumentOutOfRangeException(nameof(angleDeg), "倒角角度须在 (0, 90)°");
        }

        internal static void ValidateLoftCount(int count)
        {
            if (count < 2) throw new ArgumentOutOfRangeException(nameof(count), "放样至少需要 2 个截面草图");
        }

        internal static int AxisIndex(char axis)
        {
            char c = char.ToUpperInvariant(axis);
            if (c == 'X') return 0;
            if (c == 'Y') return 1;
            if (c == 'Z') return 2;
            throw new ArgumentOutOfRangeException(nameof(axis), "坐标轴须为 X / Y / Z");
        }

        static void CheckFeature(ModelDoc2 m, Feature f, double v0, int volDir, string name, string what)
        {
            if (f == null) throw new Exception(what + " 创建失败 (返回 null)");
            bool warning; int error = f.GetErrorCode2(out warning);
            if (error != 0 || warning) throw new Exception(what + " 存在重建错误/警告: error=" + error);
            double v1 = Sw.Volume(m);
            if (volDir > 0 && v1 <= v0 + 1e-4) throw new Exception(what + " 未增加材料");
            if (volDir < 0 && v1 >= v0 - 1e-4) throw new Exception(what + " 未去除材料");
            if (volDir == 0 && Math.Abs(v1 - v0) < 1e-4) throw new Exception(what + " 未改变几何体积");
            if (!string.IsNullOrEmpty(name)) f.Name = name;
        }

        /// <summary>两基准面相交生成基准轴 (按特征树顺序 0=前视 1=上视 2=右视, 与模板语言无关)</summary>
        public static Feature AxisFromPlanes(ModelDoc2 m, int p1, int p2, string name)
        {
            var pl = Sw.Planes(m);
            m.ClearSelection2(true);
            pl[p1].Select2(false, 0);
            pl[p2].Select2(true, 0);
            bool ok = m.InsertAxis2(true);
            return Named(m, ok, name);
        }

        /// <summary>选取过点 (mm) 的圆柱面生成基准轴。取点应避开圆柱面的 0° 接缝</summary>
        public static Feature AxisFromFace(ModelDoc2 m, double x, double y, double z, string name)
        {
            m.ClearSelection2(true);
            bool sel = m.Extension.SelectByID2("", "FACE", x * MM, y * MM, z * MM, false, 0, null, 0);
            bool ok = sel && m.InsertAxis2(true);
            return Named(m, ok, name);
        }

        /// <summary>
        /// 由圆柱面生成基准轴: 按圆柱参数精确查找 (轴线平行于全局 axis 'X'/'Y'/'Z', 轴线过 (u,v), 半径 r, mm), 不依赖视图与拾取点。
        /// 按坐标点选 (AxisFromFace) 的结果受当前视图方向影响, 点恰在圆柱面上时可能选到端面或什么都不选。
        /// </summary>
        public static Feature AxisFromCylinder(ModelDoc2 m, char axis, double u, double v, double r, string name, double tol = 0.01)
        {
            int a = AxisIndex(axis);
            Face2 hit = null;
            foreach (Body2 bo in Geom.Solids(m))
                foreach (object fo in (object[])bo.GetFaces() ?? new object[0])
                {
                    Surface s = (Surface)((Face2)fo).GetSurface();
                    if (!s.IsCylinder()) continue;
                    double[] p = (double[])s.CylinderParams;   // 原点 xyz, 轴向 xyz, 半径 (m)
                    if (Math.Abs(Math.Abs(p[3 + a]) - 1) > 1e-6) continue;
                    double[] uv = a == 0 ? new[] { p[1], p[2] } : a == 1 ? new[] { p[2], p[0] } : new[] { p[0], p[1] };
                    if (Math.Abs(uv[0] / MM - u) < tol && Math.Abs(uv[1] / MM - v) < tol && Math.Abs(p[6] / MM - r) < tol) { hit = (Face2)fo; break; }
                }
            if (hit == null) throw new Exception(string.Format("找不到圆柱面 (轴 {0}, 过 ({1:F2},{2:F2}), R{3}): {4}", axis, u, v, r, name));
            m.ClearSelection2(true);
            bool ok = ((Entity)hit).Select4(false, null) && m.InsertAxis2(true);
            return Named(m, ok, name);
        }

        static Feature Named(ModelDoc2 m, bool ok, string name)
        {
            Feature f = Sw.LastFeature(m);
            m.ClearSelection2(true);
            if (!ok || f == null || f.GetTypeName2() != "RefAxis") throw new Exception("基准轴创建失败: " + name);
            f.Name = name;
            return f;
        }

        /// <summary>按法向坐标轴与平面位置 (mm) 查找全部匹配的实体平面, 按面积降序返回。normalSign = +1/-1 过滤朝向, 0 不限。</summary>
        public static List<Face2> FindPlanarFaces(ModelDoc2 m, char normalAxis, double levelMm, double tol = 0.05, int normalSign = 0)
        {
            int a = AxisIndex(normalAxis);
            var hits = new List<Tuple<Face2, double>>();
            foreach (Body2 bo in Geom.Solids(m))
                foreach (object fo in (object[])bo.GetFaces() ?? new object[0])
                {
                    Face2 f = (Face2)fo;
                    Surface s = (Surface)f.GetSurface();
                    if (s == null || !s.IsPlane()) continue;
                    double[] p = (double[])s.PlaneParams;      // nx ny nz px py pz (m)
                    if (Math.Abs(Math.Abs(p[a]) - 1) > 1e-5) continue;
                    double outSign = p[a] * (f.FaceInSurfaceSense() ? -1 : 1);
                    if (normalSign != 0 && Math.Sign(outSign) != Math.Sign(normalSign)) continue;
                    double level = p[3 + a] / MM;
                    if (Math.Abs(level - levelMm) <= tol) hits.Add(Tuple.Create(f, f.GetArea()));
                }
            return hits.OrderByDescending(h => h.Item2).Select(h => h.Item1).ToList();
        }

        /// <summary>按法向坐标轴与平面位置 (mm) 查找面积最大的实体平面 (供 Sk.OnFace / Shell / Mirror 使用)。</summary>
        public static Face2 FindPlanarFace(ModelDoc2 m, char normalAxis, double levelMm, double tol = 0.05, int normalSign = 0)
        {
            var list = FindPlanarFaces(m, normalAxis, levelMm, tol, normalSign);
            if (list.Count == 0) throw new Exception(string.Format("找不到平面 (法向 {0}, 位置 {1:F2}±{2:F2} mm)", normalAxis, levelMm, tol));
            return list[0];
        }

        /// <summary>按 (cx, cy, cz, r) [mm] 查找零件中的圆形边线</summary>
        public static List<Edge> CircularEdges(ModelDoc2 m, IList<double[]> specs, double tol = 0.05)
        {
            var found = new List<Edge>();
            foreach (Body2 bo in Geom.Solids(m))
                foreach (object eo in (object[])bo.GetEdges() ?? new object[0])
                {
                    Edge e = (Edge)eo;
                    Curve c = (Curve)e.GetCurve();
                    if (!c.IsCircle()) continue;
                    double[] p = (double[])c.CircleParams;     // cx cy cz ax ay az r (m)
                    foreach (double[] s in specs)
                        if (Math.Abs(p[0] / MM - s[0]) < tol && Math.Abs(p[1] / MM - s[1]) < tol &&
                            Math.Abs(p[2] / MM - s[2]) < tol && Math.Abs(p[6] / MM - s[3]) < tol)
                            found.Add(e);
                }
            return found;
        }

        /// <summary>给按 (cx, cy, cz, r) 指定的圆形边线加等半径圆角; 边数必须与规格数一致, 体积必须变化</summary>
        public static Feature FilletCircles(ModelDoc2 m, IList<double[]> specs, double r, string name = null)
        {
            var edges = CircularEdges(m, specs);
            if (edges.Count != specs.Count) throw new Exception(string.Format("圆角边线: 找到 {0} 条, 期望 {1}", edges.Count, specs.Count));
            double v0 = Sw.Volume(m);
            m.ClearSelection2(true);
            SelectionMgr sm = (SelectionMgr)m.SelectionManager;
            SelectData sd = (SelectData)sm.CreateSelectData();
            sd.Mark = 1;
            for (int i = 0; i < edges.Count; i++) ((Entity)edges[i]).Select4(i > 0, sd);
            int opts = (int)(swFeatureFilletOptions_e.swFeatureFilletPropagate | swFeatureFilletOptions_e.swFeatureFilletUniformRadius |
                             swFeatureFilletOptions_e.swFeatureFilletAttachEdges | swFeatureFilletOptions_e.swFeatureFilletKeepFeatures);
            Feature f = (Feature)m.FeatureManager.FeatureFillet3(opts, r * MM, 0, 0, 0, 0, 0, null, null, null, null, null, null, null);
            m.ClearSelection2(true);
            if (f == null) throw new Exception("圆角创建失败 R" + r);
            if (Math.Abs(Sw.Volume(m) - v0) < 1e-3) throw new Exception("圆角未改变几何 R" + r);
            if (name != null) f.Name = name;
            return f;
        }

        /// <summary>对指定边线倒角 (角度-距离模式, 默认 45°; 核对非空、重建无错、体积减小)。</summary>
        public static Feature ChamferEdges(ModelDoc2 m, IList<Edge> edges, double distMm, double angleDeg = 45, string name = null, bool tangentPropagation = true)
        {
            ValidateChamfer(distMm, angleDeg);
            if (edges == null || edges.Count == 0 || edges.Any(e => e == null))
                throw new ArgumentException("倒角边线列表不能为空", nameof(edges));
            double v0 = Sw.Volume(m);
            m.ClearSelection2(true);
            try
            {
                SelectData sd = (SelectData)((SelectionMgr)m.SelectionManager).CreateSelectData();
                sd.Mark = 0;
                for (int i = 0; i < edges.Count; i++)
                    if (!((Entity)edges[i]).Select4(i > 0, sd)) throw new Exception("倒角边线选择失败 #" + (i + 1));
                int opts = (int)swFeatureChamferOption_e.swFeatureChamferKeepFeature
                         | (tangentPropagation ? (int)swFeatureChamferOption_e.swFeatureChamferTangentPropagation : 0);
                Feature f = m.FeatureManager.InsertFeatureChamfer(opts, (int)swChamferType_e.swChamferAngleDistance,
                    distMm * MM, angleDeg * Math.PI / 180.0, 0, 0, 0, 0);
                CheckFeature(m, f, v0, -1, name, "倒角 C" + distMm);
                return f;
            }
            finally { m.ClearSelection2(true); }
        }

        /// <summary>按 (cx, cy, cz, r) [mm] 查找圆形边线并倒角。</summary>
        public static Feature ChamferCircles(ModelDoc2 m, IList<double[]> specs, double distMm, double angleDeg = 45, string name = null, double tol = 0.05)
        {
            var edges = CircularEdges(m, specs, tol);
            if (edges.Count != specs.Count) throw new Exception(string.Format("倒角圆边: 找到 {0} 条, 期望 {1}", edges.Count, specs.Count));
            return ChamferEdges(m, edges, distMm, angleDeg, name);
        }

        /// <summary>按端点/方向查找某实体平面边界上的全部边线 (方便对顶面/台阶外轮廓整体倒角)。</summary>
        public static List<Edge> FaceEdges(Face2 face)
        {
            if (face == null) throw new ArgumentNullException(nameof(face));
            return ((object[])face.GetEdges() ?? new object[0]).Cast<Edge>().ToList();
        }

        /// <summary>扫掠凸台或扫掠切除 (profileSketch Mark 1, pathSketch Mark 4; 核对非空、无重建错、体积变化)。</summary>
        public static Feature Sweep(ModelDoc2 m, Feature profileSketch, Feature pathSketch, bool cut = false, bool merge = true, string name = null)
        {
            if (profileSketch == null) throw new ArgumentNullException(nameof(profileSketch));
            if (pathSketch == null) throw new ArgumentNullException(nameof(pathSketch));
            double v0 = Sw.Volume(m);
            m.ClearSelection2(true);
            try
            {
                if (!profileSketch.Select2(false, 1)) throw new Exception("扫掠轮廓草图选择失败: " + profileSketch.Name);
                if (!pathSketch.Select2(true, 4)) throw new Exception("扫掠路径草图选择失败: " + pathSketch.Name);
                PatternFeatures.RequireSelection(m, new[] { ((int)swSelectType_e.swSelSKETCHES, 1), ((int)swSelectType_e.swSelSKETCHES, 4) });
                Feature f = cut
                    ? m.FeatureManager.InsertCutSwept4(false, false, 0, false, false, 0, 0, false, 0, 0, 0, 0, true, true, 0, true, false, false, false)
                    : m.FeatureManager.InsertProtrusionSwept4(false, false, 0, false, false, 0, 0, false, 0, 0, 0, 0, merge, true, true, 0, true, false, 0, 0);
                CheckFeature(m, f, v0, cut ? -1 : 1, name, cut ? "扫掠切除" : "扫掠");
                return f;
            }
            finally { m.ClearSelection2(true); }
        }

        /// <summary>放样凸台 (按轮廓顺序全部 Mark 1; 核对非空、无重建错、体积增加)。</summary>
        public static Feature Loft(ModelDoc2 m, IList<Feature> profileSketches, bool merge = true, bool closed = false, string name = null)
        {
            if (profileSketches == null || profileSketches.Any(s => s == null))
                throw new ArgumentException("放样轮廓列表不能为空", nameof(profileSketches));
            ValidateLoftCount(profileSketches.Count);
            double v0 = Sw.Volume(m);
            m.ClearSelection2(true);
            try
            {
                var expected = new List<(int Type, int Mark)>();
                for (int i = 0; i < profileSketches.Count; i++)
                {
                    if (!profileSketches[i].Select2(i > 0, 1)) throw new Exception("放样轮廓选择失败: " + profileSketches[i].Name);
                    expected.Add(((int)swSelectType_e.swSelSKETCHES, 1));
                }
                PatternFeatures.RequireSelection(m, expected);
                Feature f = m.FeatureManager.InsertProtrusionBlend2(closed, true, false, 1.0, 0, 0, 1.0, 1.0, true, true,
                    false, 0, 0, 0, merge, true, true, 0);
                CheckFeature(m, f, v0, 1, name, "放样");
                return f;
            }
            finally { m.ClearSelection2(true); }
        }

        /// <summary>抽壳 (openFaces Mark 1 为移除的面, 可为空表示封闭空心壳; outward=false 向内抽壳)。</summary>
        public static Feature Shell(ModelDoc2 m, IList<Face2> openFaces, double thicknessMm, bool outward = false, string name = null)
        {
            Parameters.Positive(thicknessMm, nameof(thicknessMm));
            double v0 = Sw.Volume(m);
            m.ClearSelection2(true);
            try
            {
                if (openFaces != null && openFaces.Count > 0)
                {
                    SelectData sd = (SelectData)((SelectionMgr)m.SelectionManager).CreateSelectData();
                    sd.Mark = 1;
                    for (int i = 0; i < openFaces.Count; i++)
                    {
                        if (openFaces[i] == null || !((Entity)openFaces[i]).Select4(i > 0, sd))
                            throw new Exception("抽壳开口面选择失败 #" + (i + 1));
                    }
                }
                m.InsertFeatureShell(thicknessMm * MM, outward);
                Feature f = Sw.LastFeature(m);
                if (f == null || f.GetTypeName2() != "Shell") throw new Exception("抽壳创建失败 t=" + thicknessMm);
                CheckFeature(m, f, v0, outward ? 1 : -1, name, "抽壳 t=" + thicknessMm);
                return f;
            }
            finally { m.ClearSelection2(true); }
        }
    }
}
