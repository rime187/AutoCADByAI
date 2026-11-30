using System;
using System.Collections.Generic;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    public static partial class Drw
    {
        internal class Seg { public bool Circle; public double X1, Y1, X2, Y2, Cx, Cy, R; public object Ent; }

        /// <summary>GetPolylines7 中的一条记录: 类型、几何数据 (起点, 个数)、折线点 (起点, 个数), Index = 对应实体序号</summary>
        internal struct PolyRec { public int Index, Type, GeomAt, GeomLen, PtsAt, Np; }

        /// <summary>视图局部坐标 -> 图纸坐标。GetPolylines7 的坐标以视图中心 (模型包围盒中心) 为原点, 模型尺度 (实测)</summary>
        class VMap
        {
            public double Ox, Oy, S;
            public VMap(View v)
            {
                double[] a = (double[])v.Position;
                Ox = a[0]; Oy = a[1]; S = v.ScaleDecimal;
            }
            public double X(double lx) { return Ox + S * lx; }
            public double Y(double ly) { return Oy + S * ly; }
        }

        /// <summary>创建视图必须使用模型实际返回的标准视图名称; 保留中文环境原名。</summary>
        internal static string StandardViewName(string[] names, string requested)
        {
            if (names.Contains(requested)) return requested;
            string english = requested switch
            {
                "*前视" => "*Front", "*后视" => "*Back", "*左视" => "*Left", "*右视" => "*Right",
                "*上视" => "*Top", "*下视" => "*Bottom", "*等轴测" => "*Isometric",
                _ => throw new ArgumentException("不支持的标准视图: " + requested)
            };
            if (names.Contains(english)) return english;
            throw new InvalidOperationException("模型缺少标准视图: " + requested + " / " + english);
        }

        static double[] ToSheet(View v, double x, double y, double z)
        {
            MathUtility mu = (MathUtility)Sw.App.GetMathUtility();
            MathPoint mp = (MathPoint)mu.CreatePoint(new double[] { x * MM, y * MM, z * MM });
            mp = (MathPoint)mp.MultiplyTransform(v.ModelToViewTransform);
            return (double[])mp.ArrayData;
        }

        /// <summary>视图几何 (视图局部坐标, 米, 模型尺度): 直线 + 整圆</summary>
        static List<Seg> Geo(View v) { List<Seg> soft; return Geo(v, out soft); }

        /// <summary>
        /// 同上; soft = 侧看的圆/圆弧边 (投影为与坐标轴平行的直线)。实测 (2026-10-09): 这类边以圆弧记录返回,
        /// 起点 ≠ 终点、折线点共线 (如 68 点), 原逻辑既不当圆也不当直线。只作外形尺寸的后备, 不参与孔与回转体尺寸。
        /// </summary>
        static List<Seg> Geo(View v, out List<Seg> soft)
        {
            var r = new List<Seg>();
            soft = new List<Seg>();
            // GetPolylines7 偶发不返回 (SolidWorks 空闲挂起, api_calibration.md 第 4 节第 10 条): 超时即结束专用实例, 由出图循环重启后重画这张图
            object plo = null;
            object[] ents = Sw.Guard("视图 " + v.Name + " 取几何 (GetPolylines7)", GEO_TIMEOUT_S, () => { object o; var e = (object[])v.GetPolylines7(1, out o); plo = o; return e; });
            double[] pl = (double[])plo;
            if (ents == null || pl == null) return r;
            string perr;
            foreach (var rec in ParsePolylines(pl, ents.Length, out perr))
            {
                int type = rec.Type, g0 = rec.GeomAt, np = rec.Np, p0 = rec.PtsAt, i = rec.Index;
                var xs = new double[np]; var ys = new double[np];
                for (int j = 0; j < np; j++) { xs[j] = pl[p0 + 3 * j]; ys[j] = pl[p0 + 3 * j + 1]; }
                if (type == 1 && rec.GeomLen >= 9)
                {
                    // 圆弧: [圆心 xyz, 起点 xyz, 终点 xyz, 法向]; 起点 = 终点 即整圆
                    double cx = pl[g0], cy = pl[g0 + 1], sx = pl[g0 + 3], sy = pl[g0 + 4], ex = pl[g0 + 6], ey = pl[g0 + 7];
                    double rr = Math.Sqrt((sx - cx) * (sx - cx) + (sy - cy) * (sy - cy));
                    if (rr > 1e-6 && Math.Abs(sx - ex) < 1e-7 && Math.Abs(sy - ey) < 1e-7)
                        r.Add(new Seg { Circle = true, Cx = cx, Cy = cy, R = rr, Ent = ents[i] });
                    else { var s = AxisLine(xs, ys, ents[i]); if (s != null) soft.Add(s); }
                }
                else if (np == 2) r.Add(new Seg { X1 = xs[0], Y1 = ys[0], X2 = xs[1], Y2 = ys[1], Ent = ents[i] });
                else if (np > 2) { var s = AxisLine(xs, ys, ents[i]); if (s != null) soft.Add(s); }
            }
            if (perr != null) Sw.Log("   ! 视图 " + v.Name + " 折线数据: " + perr + " (之后的边未参与标注)");
            return r;
        }

        /// <summary>
        /// 解析 GetPolylines7 返回的数组。记录 = [类型, gs, 几何(gs 个), 线属性 6 个, 点数, 点 (3×点数)]。
        /// 实测 (2026-10-10, 微波实验炉装配图): 由样条转成折线的边 (类型 0) 第二个数为 17, 后面却没有几何数据、直接是线属性 →
        /// 按 gs 跳过会错位, 之后的记录全部读乱 (数组长度为负 → 异常 → 该视图外形尺寸整张漏标)。
        /// 每条先按 gs 解析, 若下一条记录的起点不合理, 改按"无几何数据"解析; 两种都不合理即停止并返回出错位置 (不抛异常)。
        /// </summary>
        internal static List<PolyRec> ParsePolylines(double[] pl, int count, out string error)
        {
            var r = new List<PolyRec>(); error = null;
            int k = 0;
            for (int i = 0; i < count && k < pl.Length; i++)
            {
                PolyRec a, b;
                bool okA = TryRec(pl, k, i, Gs(pl, k), out a), okB = TryRec(pl, k, i, 0, out b);
                PolyRec rec;
                if (okA && StartOk(pl, a.PtsAt + 3 * a.Np)) rec = a;
                else if (okB && StartOk(pl, b.PtsAt + 3 * b.Np)) rec = b;
                else if (okA) rec = a;
                else if (okB) rec = b;
                else { error = string.Format("第 {0} 条记录 (偏移 {1}) 无法解析", i, k); break; }
                r.Add(rec);
                k = rec.PtsAt + 3 * rec.Np;
            }
            return r;
        }

        static bool IsInt(double v) { return Math.Abs(v - Math.Round(v)) < 1e-9; }
        static int Gs(double[] pl, int k) { return k + 1 < pl.Length && IsInt(pl[k + 1]) && pl[k + 1] >= 0 && pl[k + 1] < 1e5 ? (int)pl[k + 1] : -1; }

        static bool TryRec(double[] pl, int k, int i, int geomLen, out PolyRec rec)
        {
            rec = default(PolyRec);
            if (geomLen < 0 || k + 1 >= pl.Length || !IsInt(pl[k]) || pl[k] < 0 || !IsInt(pl[k + 1])) return false;
            long npAt = (long)k + 2 + geomLen + 6;
            if (npAt >= pl.Length || !IsInt(pl[npAt]) || pl[npAt] < 0) return false;
            long np = (long)pl[npAt];
            if (npAt + 1 + 3 * np > pl.Length) return false;
            rec = new PolyRec { Index = i, Type = (int)pl[k], GeomAt = k + 2, GeomLen = geomLen, PtsAt = (int)npAt + 1, Np = (int)np };
            return true;
        }

        static bool StartOk(double[] pl, int j)
        {
            if (j == pl.Length) return true;
            if (j > pl.Length - 9 || !IsInt(pl[j]) || pl[j] < 0 || pl[j] > 64) return false;
            PolyRec t;
            return TryRec(pl, j, 0, Gs(pl, j), out t) || TryRec(pl, j, 0, 0, out t);
        }

        /// <summary>折线点共线且平行于坐标轴时, 返回其外包直线段; 否则 null</summary>
        static Seg AxisLine(double[] xs, double[] ys, object ent)
        {
            if (xs.Length < 2) return null;
            double x0 = xs.Min(), x1 = xs.Max(), y0 = ys.Min(), y1 = ys.Max();
            if (x1 - x0 < 1e-7 && y1 - y0 > 1e-4) return new Seg { X1 = x0, Y1 = y0, X2 = x0, Y2 = y1, Ent = ent };
            if (y1 - y0 < 1e-7 && x1 - x0 > 1e-4) return new Seg { X1 = x0, Y1 = y0, X2 = x1, Y2 = y0, Ent = ent };
            return null;
        }

        /// <summary>
        /// 孔 = 相邻圆柱/圆锥面为凹面 (面的外法向指向轴线) 的圆边。
        /// 圆柱面优先使用与 Verification.ReadHoles 统一的精确 Surface.Evaluate + FaceInSurfaceSense 判据 (Geom.TryIsConcaveCylinder);
        /// 圆锥面或曲面求值不可用时回退三角化法向 (Geom.Concave)。无法取得边或相邻面时保持原行为按孔处理。
        /// </summary>
        internal static bool IsHoleEdge(object ent)
        {
            Edge e = ent as Edge;
            if (e == null) return true;
            Curve c = e.GetCurve() as Curve;
            if (c == null || !c.IsCircle()) return true;
            double[] cp = (double[])c.CircleParams;           // 圆心 xyz, 轴向 xyz, 半径 (m)
            object[] fs = (object[])e.GetTwoAdjacentFaces2();
            if (fs == null) return true;
            foreach (object fo in fs)
            {
                Face2 f = fo as Face2;
                if (f == null) continue;
                Surface s = (Surface)f.GetSurface();
                if (s.IsCylinder() && Geom.TryIsConcaveCylinder(f, s, out bool concave, out _, out _))
                    return concave;
                if (!(s.IsCylinder() || s.IsCone())) continue;
                float[] tri = f.GetTessTriangles(true) as float[];
                float[] nrm = f.GetTessNorms() as float[];
                if (tri == null || nrm == null || tri.Length < 9 || nrm.Length < 3) return true;
                return Concave(new double[] { tri[0], tri[1], tri[2] }, new double[] { nrm[0], nrm[1], nrm[2] }, cp);
            }
            return false;
        }

        internal static bool Concave(double[] p, double[] n, double[] cp) { return Geom.Concave(p, n, cp); }
        internal static double[] XfPoint(double[] t, double[] p) { return Geom.XfPoint(t, p); }
        internal static double SegDist(double px, double py, double ax, double ay, double bx, double by) { return Geom.SegDist(px, py, ax, ay, bx, by); }

        /// <summary>
        /// 装配图视图的几何 (视图局部坐标, 米, 模型尺度, 与 Geo 相同), 取自各零部件的可见边 (View.GetVisibleEntities2), 不用 GetPolylines7。
        /// 可见边带零部件, 选中即是该实例, 绕开 GetPolylines7 挂起与跨实例误选 (api_calibration.md 第 2 节第 26 条 / 第 4 节第 10 条)。
        /// </summary>
        static List<Seg> AsmGeo(View v, List<(Component2 c, double[] xf)> parts, out List<Seg> soft)
        {
            const int LINE = (int)swCurveTypes_e.LINE_TYPE, CIRCLE = (int)swCurveTypes_e.CIRCLE_TYPE;
            var r = new List<Seg>();
            soft = new List<Seg>();
            var vm = new VMap(v);
            double[] vt = (double[])v.ModelToViewTransform.ArrayData;
            foreach (var (c, xf) in parts)
            {
                Func<double[], double[]> at = p => { var q = XfPoint(vt, XfPoint(xf, p)); return new[] { (q[0] - vm.Ox) / vm.S, (q[1] - vm.Oy) / vm.S }; };
                object[] es = Sw.Guard("视图 " + v.Name + " 取可见边", GEO_TIMEOUT_S, () => (object[])v.GetVisibleEntities2(c, (int)swViewEntityType_e.swViewEntityType_Edge));
                foreach (object o in es ?? new object[0])
                {
                    if (!(o is Edge e)) continue;
                    try
                    {
                        double[] p = (double[])e.GetCurveParams2();
                        int type = (int)(BitConverter.DoubleToInt64Bits(p[8]) >> 32);
                        double[] s0 = { p[0], p[1], p[2] }, s1 = { p[3], p[4], p[5] };
                        if (type == LINE)
                        {
                            double[] a = at(s0), b = at(s1);
                            if (Math.Abs(a[0] - b[0]) + Math.Abs(a[1] - b[1]) > 1e-9) r.Add(new Seg { X1 = a[0], Y1 = a[1], X2 = b[0], Y2 = b[1], Ent = e });
                        }
                        else if (type == CIRCLE && Math.Abs(s0[0] - s1[0]) + Math.Abs(s0[1] - s1[1]) + Math.Abs(s0[2] - s1[2]) < 1e-9)   // 只取整圆 (与 Geo 相同)
                        {
                            double[] cp = (double[])((Curve)e.GetCurve()).CircleParams;     // 圆心 xyz, 轴向 xyz, 半径
                            double rr = cp[6];
                            double[] o0 = at(new[] { cp[0], cp[1], cp[2] }), o1 = at(new[] { cp[0] + cp[3], cp[1] + cp[4], cp[2] + cp[5] });
                            double ax = o1[0] - o0[0], ay = o1[1] - o0[1], al = Math.Sqrt(ax * ax + ay * ay);
                            if (al < 1e-6) r.Add(new Seg { Circle = true, Cx = o0[0], Cy = o0[1], R = rr, Ent = e });
                            else if (Math.Abs(ax) < 1e-6 * al || Math.Abs(ay) < 1e-6 * al)
                            {
                                double px = -ay / al, py = ax / al;
                                soft.Add(new Seg { X1 = o0[0] - px * rr, Y1 = o0[1] - py * rr, X2 = o0[0] + px * rr, Y2 = o0[1] + py * rr, Ent = e });
                            }
                        }
                    }
                    catch { }
                }
            }
            return r;
        }

        static bool Sel(ModelDoc2 d, View v, Seg s, bool append)
        {
            if (!append) d.ClearSelection2(true);
            return s.Ent != null && v.SelectEntity(s.Ent, append);
        }

        /// <summary>装配体的可见叶零件实例及其相对顶层装配体的变换; 不用 View.GetVisibleComponents (实测常返回空)</summary>
        static List<(Component2 c, double[] xf)> AsmParts(AssemblyDoc am)
        {
            var r = new List<(Component2, double[])>();
            if (am == null) return r;
            foreach (Component2 c in ((object[])am.GetComponents(false) ?? new object[0]).OfType<Component2>())
            {
                try
                {
                    if (c.IsSuppressed() || c.Visible != (int)swComponentVisibilityState_e.swComponentVisible) continue;
                    object[] ch = (object[])c.GetChildren();
                    if (ch != null && ch.Length > 0) continue;
                    r.Add((c, (double[])c.Transform2.ArrayData));
                }
                catch { }
            }
            return r;
        }
    }
}
