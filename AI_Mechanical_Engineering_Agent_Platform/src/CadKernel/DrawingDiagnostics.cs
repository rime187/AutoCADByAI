using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    public static partial class Drw
    {
        /// <summary>调试 (cad dump): 输出工程图各视图概况与第 viewIndex 个模型视图 (1 起) 的折线原始记录</summary>
        public static void Dump(string drwPath, int viewIndex = 1, int maxRecords = 6)
        {
            ModelDoc2 d = Sw.Open(drwPath);
            View v = (View)((DrawingDoc)d).GetFirstView();
            Sheet sh = (Sheet)((DrawingDoc)d).GetCurrentSheet();
            Sw.Log("图纸属性 " + string.Join(" ", ((double[])sh.GetProperties2()).Select(q => q.ToString("0.###"))) + " 格式=" + sh.GetTemplateName());
            object[] ns = (object[])v.GetNotes();
            if (ns != null) foreach (Note nt in ns)
                {
                    string t = nt.PropertyLinkedText ?? "";
                    if (t.Contains("$") || nt.GetText().Contains(":")) Sw.Log("  注释 " + t + " => " + nt.GetText());
                }
            LayerMgr lm = (LayerMgr)d.GetLayerManager();
            Sw.Log("  当前图层: " + lm.GetCurrentLayer());
            foreach (string ln in (string[])lm.GetLayerList() ?? new string[0])
            {
                Layer ly = (Layer)lm.GetLayer(ln);
                Sw.Log(string.Format("    图层 {0} 可见={1} 打印={2}", ln, ly.Visible, ly.Printable));
            }
            for (View q = (View)v.GetNextView(); q != null; q = (View)q.GetNextView())
            {
                object[] tas = (object[])q.GetTableAnnotations();
                if (tas != null)
                    foreach (TableAnnotation ta in tas)
                    {
                        var sb = new StringBuilder();
                        for (int r = 0; r < Math.Min(ta.RowCount, 4); r++) { for (int c = 0; c < ta.ColumnCount; c++) sb.Append(ta.get_Text(r, c) + "|"); sb.Append(" // "); }
                        Sw.Log(string.Format("  表格 类型={0} 行={1} 列={2}: {3}", ta.Type, ta.RowCount, ta.ColumnCount, sb));
                        if (ta.Type == (int)swTableAnnotationType_e.swTableAnnotation_BillOfMaterials)
                        {
                            BomFeature bf = ((BomTableAnnotation)ta).BomFeature;
                            object vis = null;
                            object cf = bf.GetConfigurations(true, ref vis);
                            Sw.Log(string.Format("  明细表: 类型={0} 配置={1}", bf.TableType, cf == null ? "-" : string.Join(",", (string[])cf)));
                        }
                    }
                double[] ol = (double[])q.GetOutline(); double[] ps = (double[])q.Position;
                object[] eq = Sw.Guard("视图 " + q.Name + " 取几何 (GetPolylines7)", GEO_TIMEOUT_S, () => { object o; return (object[])q.GetPolylines7(1, out o); });
                Sw.Log(string.Format("  视图 {0} 模型={1} 位置=({2:F3},{3:F3}) 外框=({4:F3},{5:F3})-({6:F3},{7:F3}) 比例={8} 可见={9} 边数={10} 注释={11}",
                    q.Name, Path.GetFileName(q.GetReferencedModelName()), ps[0], ps[1], ol[0], ol[1], ol[2], ol[3], q.ScaleDecimal,
                    q.GetVisible(), eq == null ? 0 : eq.Length, q.GetNoteCount()));
                var hid = ((object[])q.GetHiddenComponents() ?? new object[0]).OfType<Component2>().Select(c => c.Name2).ToList();
                Sw.Log(string.Format("      轻化={0} 显示的零部件 {1} 个, 视图中隐藏 {2} 个{3}", q.IsLightweight(), q.GetVisibleComponentCount(),
                    hid.Count, hid.Count == 0 ? "" : ": " + string.Join(", ", hid)));
            }
            for (int vi = 0; vi < viewIndex; vi++) v = (View)v.GetNextView();
            object plo = null;
            object[] ents = Sw.Guard("视图 " + v.Name + " 取几何 (GetPolylines7)", GEO_TIMEOUT_S, () => { object o; var e = (object[])v.GetPolylines7(1, out o); plo = o; return e; });
            double[] pl = (double[])plo;
            Sw.Log("视图 " + v.Name + " 实体 " + ents.Length + " 数据 " + pl.Length);
            int shown = 0;
            var types = new Dictionary<string, int>();
            string perr;
            foreach (var rec in ParsePolylines(pl, ents.Length, out perr))
            {
                string tk = "type=" + rec.Type + " gs=" + (int)pl[rec.GeomAt - 1] + (rec.GeomLen == (int)pl[rec.GeomAt - 1] ? "" : "(无几何数据)");
                types[tk] = types.TryGetValue(tk, out int tc) ? tc + 1 : 1;
                if (shown < maxRecords && (rec.Type != 0 || rec.Np != 2))
                {
                    shown++;
                    double mnx = double.MaxValue, mxx = double.MinValue, mny = double.MaxValue, mxy = double.MinValue;
                    for (int j = 0; j < rec.Np; j++)
                    {
                        double px = pl[rec.PtsAt + 3 * j], py = pl[rec.PtsAt + 3 * j + 1];
                        mnx = Math.Min(mnx, px); mxx = Math.Max(mxx, px); mny = Math.Min(mny, py); mxy = Math.Max(mxy, py);
                    }
                    object e = ents[rec.Index];
                    Sw.Log(string.Format("      实体={0} 点范围 x[{1:F5},{2:F5}] y[{3:F5},{4:F5}]", e == null ? "null" : (e is Edge ? "Edge" : e.GetType().Name), mnx, mxx, mny, mxy));
                    var sb = new StringBuilder();
                    for (int j = 0; j < Math.Min(rec.GeomLen, 16); j++) sb.Append(pl[rec.GeomAt + j].ToString("F4") + " ");
                    Sw.Log(string.Format("  [{0}] {1} np={2} geom: {3}", rec.Index, tk, rec.Np, sb));
                    var pt = new StringBuilder();
                    for (int j = 0; j < Math.Min(rec.Np, 4); j++) pt.Append(string.Format("({0:F4},{1:F4}) ", pl[rec.PtsAt + 3 * j], pl[rec.PtsAt + 3 * j + 1]));
                    Sw.Log("      pts: " + pt);
                }
            }
            Sw.Log("记录类型: " + string.Join(", ", types.Select(kv => kv.Key + "×" + kv.Value)) + (perr == null ? "" : "; !! " + perr));
            List<Seg> soft;
            var g = Geo(v, out soft);
            Sw.Log(string.Format("Geo: 直线 {0} 整圆 {1} 软直线 {2}; View.Position = ({3:F4},{4:F4}) 比例 {5}", g.Count(q => !q.Circle), g.Count(q => q.Circle), soft.Count,
                ((double[])v.Position)[0], ((double[])v.Position)[1], v.ScaleDecimal));
            foreach (var s in g.Where(q => !q.Circle).Concat(soft))
                Sw.Log(string.Format("   {0} ({1:F5},{2:F5})-({3:F5},{4:F5})", soft.Contains(s) ? "软" : "线", s.X1, s.Y1, s.X2, s.Y2));
            double[] o = ToSheet(v, 0, 0, 0);
            Sw.Log(string.Format("模型原点 -> 图纸 ({0:F4},{1:F4})", o[0], o[1]));
            DimProbe(d, v, pl, ents);
            Sw.App.CloseDoc(d.GetTitle());
        }

        /// <summary>调试 (cad dump): 仅用于排查 GetPolylines7 跨实例选边现象 (生产装配图已改用 AsmGeo)</summary>
        static object InstanceEnt(View v, Seg s, List<(Component2 c, double[] xf)> parts, out string miss, out Component2 comp)
        {
            miss = null; comp = null;
            Edge e = s.Ent as Edge;
            if (e == null) { miss = "非边"; return s.Ent; }
            if (parts == null || parts.Count == 0) { miss = "无零件实例"; return s.Ent; }
            double[] p1, p2;
            try
            {
                if (((Entity)e).GetComponent() != null) return s.Ent;
                Curve cv = e.GetCurve() as Curve;
                if (cv == null || !cv.IsLine()) { miss = "非直线边"; return s.Ent; }
                var cp = e.GetCurveParams3();
                p1 = (double[])cp.StartPoint; p2 = (double[])cp.EndPoint;
            }
            catch (Exception x) { miss = x.Message; return s.Ent; }
            var vm = new VMap(v);
            double[] vt = (double[])v.ModelToViewTransform.ArrayData;
            double r1x = vm.X(s.X1), r1y = vm.Y(s.Y1), r2x = vm.X(s.X2), r2y = vm.Y(s.Y2);
            const double TOL = 1e-5;
            double best = double.MaxValue;
            int hits = 0;
            foreach (var (c, xf) in parts)
            {
                double[] a = XfPoint(vt, XfPoint(xf, p1)), b = XfPoint(vt, XfPoint(xf, p2));
                double dev = Math.Max(SegDist(r1x, r1y, a[0], a[1], b[0], b[1]), SegDist(r2x, r2y, a[0], a[1], b[0], b[1]));
                best = Math.Min(best, dev);
                if (dev > TOL) continue;
                hits++;
                object ce = null;
                try { ce = c.GetCorrespondingEntity(e); } catch { }
                if (ce != null) { comp = c; return ce; }
            }
            miss = hits > 0 ? hits + " 个几何吻合的实例取不到对应边" : string.Format("无几何吻合的实例 (最近 {0:F3} mm)", best * 1000);
            return s.Ent;
        }

        static void DimProbe(ModelDoc2 d, View v, double[] pl, object[] ents)
        {
            string perr;
            var hl = new List<(Seg s, int i)>();
            foreach (var rec in ParsePolylines(pl, ents.Length, out perr))
            {
                if (rec.Np != 2 || (rec.Type == 1 && rec.GeomLen >= 9)) continue;
                var s = new Seg { X1 = pl[rec.PtsAt], Y1 = pl[rec.PtsAt + 1], X2 = pl[rec.PtsAt + 3], Y2 = pl[rec.PtsAt + 4], Ent = ents[rec.Index] };
                if (Math.Abs(s.Y1 - s.Y2) < 1e-7 && Math.Abs(s.X1 - s.X2) > 1e-4) hl.Add((s, rec.Index));
            }
            if (hl.Count == 0) return;
            var bot = hl.OrderBy(h => h.s.Y1).ThenByDescending(h => Math.Abs(h.s.X1 - h.s.X2)).Take(4).ToList();
            var top = hl.OrderByDescending(h => h.s.Y1).ThenByDescending(h => Math.Abs(h.s.X1 - h.s.X2)).Take(8).ToList();
            var parts = AsmParts(v.ReferencedDocument as AssemblyDoc);
            var inst = new Dictionary<int, Seg>();
            Sw.Log(string.Format("尺寸探针: 零件实例 {0} 个; 最下 / 最上水平线候选", parts.Count));
            foreach (var h in bot.Concat(top))
            {
                string geo = "", miss;
                try
                {
                    var cp = ((Edge)h.s.Ent).GetCurveParams3();
                    double[] a = (double[])cp.StartPoint, b = (double[])cp.EndPoint;
                    geo = string.Format(" 边 (零件坐标 mm) ({0:F2},{1:F2},{2:F2})-({3:F2},{4:F2},{5:F2})", a[0] * 1000, a[1] * 1000, a[2] * 1000, b[0] * 1000, b[1] * 1000, b[2] * 1000);
                }
                catch { geo = " 边几何读不出"; }
                Component2 ic;
                inst[h.i] = new Seg { X1 = h.s.X1, Y1 = h.s.Y1, X2 = h.s.X2, Y2 = h.s.Y2, Ent = InstanceEnt(v, h.s, parts, out miss, out ic) };
                string cn = ic != null ? ic.Name2 : miss ?? "原实体已带零部件";
                Sw.Log(string.Format("   [{0}] y={1:F9} m 长 {2:F1} mm x[{3:F1},{4:F1}] 实例 {5}{6}", h.i, h.s.Y1, Math.Abs(h.s.X1 - h.s.X2) * 1000,
                    Math.Min(h.s.X1, h.s.X2) * 1000, Math.Max(h.s.X1, h.s.X2) * 1000, cn, geo));
            }
            double[] ol = (double[])v.GetOutline();
            Func<Seg, Seg, string> dim = (p, q) =>
            {
                if (!Sel(d, v, p, false) || !Sel(d, v, q, true)) return "选不中";
                var dm = (DisplayDimension)d.AddVerticalDimension2(ol[0] - 0.012, (ol[1] + ol[3]) / 2, 0);
                if (dm == null) return "标不出";
                string val;
                try { val = (((Dimension)dm.GetDimension2(0)).SystemValue * 1000).ToString("F3"); } catch (Exception x) { val = "读数失败 " + x.Message; }
                d.ClearSelection2(true);
                ((Annotation)dm.GetAnnotation()).Select3(false, null);
                d.Extension.DeleteSelection2(0);
                return val;
            };
            foreach (var t in top)
                Sw.Log(string.Format("   [{0}]-[{1}] 几何 {2:F3} mm, 按实例选边 {3}, 按原实体选边 {4}", bot[0].i, t.i, (t.s.Y1 - bot[0].s.Y1) * 1000,
                    dim(inst[bot[0].i], inst[t.i]), dim(bot[0].s, t.s)));
            d.ClearSelection2(true);
        }

        class AnnRead { public string View, Name, Kind, Text = ""; public double X, Y; public double[] Bal, Box, Att; }

        static List<AnnRead> Readings(View v)
        {
            var r = new List<AnnRead>();
            foreach (object o in (object[])v.GetAnnotations() ?? new object[0])
            {
                Annotation a = (Annotation)o;
                int t = a.GetType();
                var q = new AnnRead { View = v.Name, Name = a.GetName(), Kind = ((swAnnotationType_e)t).ToString().Replace("sw", "") };
                double[] p = a.GetPosition() as double[];
                if (p != null) { q.X = p[0]; q.Y = p[1]; } else { q.X = q.Y = double.NaN; }
                if (t == (int)swAnnotationType_e.swNote)
                {
                    Note n = (Note)a.GetSpecificAnnotation();
                    q.Text = n.GetText() ?? "";
                    if (n.IsBomBalloon())
                    {
                        q.Kind = "Balloon";
                        double[] bi = n.GetBalloonInfo() as double[];
                        if (bi != null && bi.Length >= 7) q.Bal = new[] { bi[0], bi[1], bi[6] };
                    }
                    double[] e = n.GetExtent() as double[];
                    if (e != null && e.Length >= 6) q.Box = new[] { e[0], e[1], e[3], e[4] };
                    double[] at = n.GetAttachPos() as double[];
                    if (at != null && at.Length >= 2) q.Att = new[] { at[0], at[1] };
                }
                else if (t == (int)swAnnotationType_e.swDisplayDimension)
                    try { q.Text = (((Dimension)((DisplayDimension)a.GetSpecificAnnotation()).GetDimension2(0)).SystemValue * 1000).ToString("0.###") + " mm"; } catch { }
                r.Add(q);
            }
            return r;
        }

        static string Conflict(AnnRead q)
        {
            var s = new List<string>();
            if (double.IsNaN(q.X)) s.Add("无位置读数");
            else
            {
                if (q.Bal != null && !Consistent(new[] { q.X, q.Y }, q.Bal)) s.Add("位置不在序号圆旁");
                if (q.Box != null && (q.X < q.Box[0] - 0.003 || q.X > q.Box[2] + 0.003 || q.Y < q.Box[1] - 0.003 || q.Y > q.Box[3] + 0.003)) s.Add("位置不在文字框旁");
            }
            return string.Join(", ", s);
        }

        static string Fmt(AnnRead q)
        {
            Func<double, string> f = x => (x * 1000).ToString("F1");
            return string.Format("{0,-10} {1,-16} {2,-18} pos=({3},{4}){5}{6}{7} \"{8}\"", q.View, q.Name, q.Kind, f(q.X), f(q.Y),
                q.Bal == null ? "" : string.Format(" 圆=({0},{1}) r={2}", f(q.Bal[0]), f(q.Bal[1]), f(q.Bal[2])),
                q.Box == null ? "" : string.Format(" 框=({0},{1})-({2},{3})", f(q.Box[0]), f(q.Box[1]), f(q.Box[2]), f(q.Box[3])),
                q.Att == null ? "" : string.Format(" 附着=({0},{1})", f(q.Att[0]), f(q.Att[1])), q.Text.Replace("\n", " "));
        }

        /// <summary>调试 (cad probe-asm): 按装配图流程重复 n 次并逐个注释核对位置读数</summary>
        public static void ProbeAsm(string path, string size, double scale, int n, string outDir, bool topBom, string preload = null)
        {
            double[] sh = AsmSheet(size);
            double[] g1 = null;
            var summary = new List<string>();
            for (int it = 1; it <= n; it++)
            {
                Sw.CloseAll();
                Sw.Recycle(5.0);
                var watch = System.Diagnostics.Stopwatch.StartNew();
                if (preload != null) { ModelDoc2 pm = Sw.Open(preload); Sw.Close(pm); }
                ModelDoc2 am = Sw.Open(path);
                try { ((AssemblyDoc)am).ResolveAllLightWeightComponents(false); } catch { }
                double[] b = (double[])((AssemblyDoc)am).GetBox(0);
                ModelDoc2 d; DrawingDoc dd = NewDrawing(size, out d);
                View vf, vt; int nd, nb; List<ExtentMark> marks;
                AsmViews(dd, d, am, path, sh, scale, (b[3] - b[0]) / MM, (b[4] - b[1]) / MM, (b[5] - b[2]) / MM, false, topBom, out vf, out vt, out nd, out nb, out marks);
                var r1 = Readings(vf).Concat(Readings(vt)).ToList();
                double[] g = Union(Ext(vf), Ext(vt));
                d.ForceRebuild3(false);
                var r2 = Readings(vf).Concat(Readings(vt)).ToList();
                double[] g2 = Union(Ext(vf), Ext(vt));
                if (g1 == null) g1 = g;
                var bad = new List<string>();
                Func<double[], double> w = q => q[2] - q[0], h = q => q[3] - q[1];
                if (Math.Abs(w(g) - w(g1)) > 0.010 || Math.Abs(h(g) - h(g1)) > 0.010) bad.Add("外框与第 1 次相差 10 mm 以上");
                if (g.Zip(g2, (x, y) => Math.Abs(x - y)).Max() > 0.002) bad.Add("重建后外框变化");
                Sw.Log(string.Format("== 第 {0} 次: 外框 ({1:F1},{2:F1})-({3:F1},{4:F1}) = {5:F0}×{6:F0} mm; 重建后 {7:F0}×{8:F0}; 尺寸 {9} 序号 {10} 外形 [位置 x,y, 应有值] {11}",
                    it, g[0] * 1000, g[1] * 1000, g[2] * 1000, g[3] * 1000, w(g) * 1000, h(g) * 1000, w(g2) * 1000, h(g2) * 1000, nd, nb, MarksCol(marks)));
                foreach (View v in new[] { vf, vt })
                {
                    double[] o = (double[])v.GetOutline(), p = (double[])v.Position;
                    Sw.Log(string.Format("   视图 {0} 位置 ({1:F1},{2:F1}) 外框 ({3:F1},{4:F1})-({5:F1},{6:F1})", v.Name, p[0] * 1000, p[1] * 1000, o[0] * 1000, o[1] * 1000, o[2] * 1000, o[3] * 1000));
                }
                foreach (var q in r1)
                {
                    var q2 = r2.FirstOrDefault(x => x.View == q.View && x.Name == q.Name);
                    string c = Conflict(q);
                    if (q2 == null) c += (c == "" ? "" : ", ") + "重建后消失";
                    else if (Math.Abs(q2.X - q.X) > 0.002 || Math.Abs(q2.Y - q.Y) > 0.002) c += (c == "" ? "" : ", ") + string.Format("重建后位置变为 ({0:F1},{1:F1})", q2.X * 1000, q2.Y * 1000);
                    if (q.X < 0 || q.X > sh[0] || q.Y < 0 || q.Y > sh[1]) c += (c == "" ? "" : ", ") + "图纸外";
                    Sw.Log("   " + Fmt(q) + (c == "" ? "" : "   !! " + c));
                    if (c != "") bad.Add(q.Name + ": " + c);
                }
                int nb2 = AsmBom(am, d, vf, sh[0], sh[1], topBom, nb);
                var items = BomBalloons(vf).Select(x => (x.GetText() ?? "").Trim()).OrderBy(x => x.Length).ThenBy(x => x).ToList();
                Sw.Log(string.Format("   明细表后序号 {0} 个 (视图中 {1} 个): {2}", nb2, items.Count, string.Join(" ", items)));
                string line = string.Format("第 {0,2} 次 {1:F0}×{2:F0} mm  序号 {3}->{4}  {5:F0} s{6}", it, w(g) * 1000, h(g) * 1000, nb, nb2,
                    watch.Elapsed.TotalSeconds, bad.Count == 0 ? "" : "  !! " + string.Join("; ", bad));
                summary.Add(line);
                string f = Path.Combine(outDir, string.Format("probe_{0:00}.SLDDRW", it));
                SaveAndPdf(d, f);
                Sw.Close(am);
            }
            Sw.Log("== 汇总 (" + Path.GetFileName(path) + " " + size.ToUpper() + " 1:" + scale + ")");
            foreach (string s in summary) Sw.Log("   " + s);
        }
    }
}
