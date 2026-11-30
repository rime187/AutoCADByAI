using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    /// <summary>
    /// 调试与诊断探针 (由 cad diag / probe-* / try-* / compare-geometry 调用, 均不写正式输出文件)。
    /// 收敛在内核层, 使 CadCli 不直接引用任何 SolidWorks COM 接口。
    /// </summary>
    public static class Diagnostics
    {
        /// <summary>对一个零件几何文件逐实体做 2.5D 截面拉伸识别并打印过程 (不写文件)。</summary>
        public static void ProbePrism(string file, string filter = null)
        {
            var m = Sw.LoadGeometry(Path.GetFullPath(file));
            int i = 0, ok = 0;
            foreach (Body2 b in Geom.Solids(m))
            {
                var trace = new List<string>();
                string why;
                var sw = Stopwatch.StartNew();
                var p = Prism.Recognize(b, out why, trace);
                trace.Add(string.Format("识别 {0:F1} s", sw.Elapsed.TotalSeconds));
                if (p != null && (p.Cuts != null || p.Holes != null))
                {
                    // 与导入时相同: 带斜口 / 横孔的实际建一次核对
                    sw.Restart();
                    string w = Prism.Verify(p, b);
                    trace.Add(string.Format("重建核对: {0} ({1:F1} s)", w ?? "与原实体一致", sw.Elapsed.TotalSeconds));
                    if (w != null) { why = "带斜口 / 横孔, 重建后与原实体不符"; p = null; }
                }
                if (p != null) ok++;
                if (filter == null || filter == "all" || (p == null) == (filter == "fail"))
                {
                    var bb = Geom.BodyBoxMm(b);
                    Console.WriteLine(string.Format("实体 {0}: {1}  [{2:F1} × {3:F1} × {4:F1} @ {5:F1},{6:F1},{7:F1}]", ++i, p != null ? "可重建" : why,
                        bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2], bb[0], bb[1], bb[2]));
                    foreach (string t in trace) Console.WriteLine("    " + t);
                }
                else i++;
            }
            Console.WriteLine("可重建 " + ok + "/" + i);
            Sw.App.CloseDoc(m.GetTitle());
        }

        /// <summary>逐实体打印面的构成; 可按 1-based 实体序号或区域包围盒 [x0,y0,z0,x1,y1,z1] (mm) 过滤。</summary>
        public static void ProbeFaces(string file, HashSet<int> pick, double[] region)
        {
            var m = Sw.LoadGeometry(Path.GetFullPath(file));
            int i = 0;
            foreach (Body2 b in Geom.Solids(m))
            {
                i++;
                if (pick != null && pick.Count > 0 && !pick.Contains(i)) continue;
                var bb = Geom.BodyBoxMm(b);
                if (region != null && Enumerable.Range(0, 3).Any(k => bb[k + 3] < region[k] || bb[k] > region[k + 3])) continue;   // 实体顺序每次载入都可能不同, 按区域选
                var faces = ((object[])b.GetFaces() ?? new object[0]).Cast<Face2>().ToList();
                Console.WriteLine(string.Format("实体 {0}: 面 {1} 个, 体积 {2:F0} mm³  [{3:F1} × {4:F1} × {5:F1} @ {6:F1},{7:F1},{8:F1}]", i, faces.Count,
                    Geom.BodyVolumeMm3(b), bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2], bb[0], bb[1], bb[2]));
                var planes = new List<Tuple<string, double, double>>();     // 法向, 位置, 面积
                var cyls = new List<string>();
                if (region != null)
                {
                    foreach (var f in faces)
                    {
                        var fb = ((double[])f.GetBox()).Select(Geom.Mm).ToArray();
                        if (Enumerable.Range(0, 3).Any(k => fb[k + 3] < region[k] || fb[k] > region[k + 3])) continue;
                        var s = (Surface)f.GetSurface();
                        string desc = s.IsPlane() ? "平面 " + string.Join(",", ((double[])s.PlaneParams).Select((x, k) => (k < 3 ? x : Geom.Mm(x)).ToString("F3")))
                            : s.IsCylinder() ? "圆柱 " + string.Join(",", ((double[])s.CylinderParams).Select((x, k) => (k >= 3 && k < 6 ? x : Geom.Mm(x)).ToString("F3")))
                            : s.IsTorus() ? "圆环面" : s.IsCone() ? "圆锥面" : s.IsParametric() ? "样条面" : "其它曲面";
                        Console.WriteLine(string.Format("    {0}  面积 {1:F2}  [{2:F2}..{3:F2}, {4:F2}..{5:F2}, {6:F2}..{7:F2}]  边 {8}", desc, f.GetArea() / 1e-6,
                            fb[0], fb[3], fb[1], fb[4], fb[2], fb[5], f.GetEdgeCount()));
                    }
                    continue;
                }
                foreach (var f in faces)
                {
                    var s = (Surface)f.GetSurface();
                    double area = f.GetArea() / 1e-6;
                    if (s.IsPlane())
                    {
                        var q = (double[])s.PlaneParams;
                        var n = new[] { q[0], q[1], q[2] };
                        int sg = n.Select(Math.Abs).ToList().IndexOf(n.Select(Math.Abs).Max());
                        if (n[sg] < 0) n = n.Select(x => -x).ToArray();
                        double off = Geom.Mm(n[0] * q[3] + n[1] * q[4] + n[2] * q[5]);
                        planes.Add(Tuple.Create(string.Join(",", n.Select(x => x.ToString("F3"))), off, area));
                    }
                    else if (s.IsCylinder())
                    {
                        var q = (double[])s.CylinderParams;
                        cyls.Add(string.Format("轴 {0:F3},{1:F3},{2:F3} R{3:F3}", q[3], q[4], q[5], Geom.Mm(q[6])));
                    }
                    else
                    {
                        var fb = ((double[])f.GetBox()).Select(Geom.Mm).ToArray();
                        string t = s.IsTorus() ? "圆环面" : s.IsCone() ? "圆锥面" : s.IsSphere() ? "球面" : s.IsParametric() ? "样条面" : "其它曲面";
                        Console.WriteLine(string.Format("    {0} 面积 {1:F1} mm²  [{2:F1}..{3:F1}, {4:F1}..{5:F1}, {6:F1}..{7:F1}]", t, area, fb[0], fb[3], fb[1], fb[4], fb[2], fb[5]));
                    }
                }
                foreach (var g in planes.GroupBy(p => p.Item1).OrderByDescending(g => g.Sum(p => p.Item3)))
                    Console.WriteLine("    平面 n=" + g.Key + ": " + string.Join("  ", g.OrderBy(p => p.Item2).Select(p => p.Item2.ToString("F2") + "(" + p.Item3.ToString("F0") + ")")));
                foreach (var g in cyls.GroupBy(c => c).OrderByDescending(g => g.Count()))
                    Console.WriteLine("    圆柱 " + g.Key + " ×" + g.Count());
            }
            Sw.App.CloseDoc(m.GetTitle());
        }

        /// <summary>对一个零件几何文件逐实体做钣金识别并在临时零件中建出核对差集 (不写文件)。</summary>
        public static void ProbeSheet(string file, string filter = null)
        {
            var m = Sw.LoadGeometry(Path.GetFullPath(file));
            int i = 0, ok = 0;
            foreach (Body2 b in Geom.Solids(m))
            {
                var trace = new List<string>();
                string why;
                var sw = Stopwatch.StartNew();
                if (Prism.Recognize(b, out why) != null) { i++; continue; }          // 与导入时同序: 截面拉伸认得的不再试钣金
                var d = SheetMetal.Recognize(b, out why, trace);
                if (d != null)
                {
                    string w = Prism.Verify(mm => SheetMetal.Build(mm, d), b);
                    trace.Add(string.Format("重建核对: {0} ({1:F1} s)", w ?? "与原实体一致", sw.Elapsed.TotalSeconds));
                    if (w != null) { why = "钣金重建后与原实体不符"; d = null; }
                }
                if (d != null) ok++;
                var bb = Geom.BodyBoxMm(b);
                if (filter == null || filter == "all" || (d == null) == (filter == "fail"))
                {
                    Console.WriteLine(string.Format("实体 {0}: {1}  [{2:F1} × {3:F1} × {4:F1} @ {5:F1},{6:F1},{7:F1}]", ++i, d != null ? "可重建" : why,
                        bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2], bb[0], bb[1], bb[2]));
                    foreach (string t in trace) Console.WriteLine("    " + t);
                }
                else i++;
            }
            Console.WriteLine("钣金可重建 " + ok + "/" + i);
            Sw.App.CloseDoc(m.GetTitle());
        }

        /// <summary>取 import.json 中一个零件的钣金定义, 在临时零件中建出并与原实体做差集 (不写文件)。</summary>
        public static void TrySheet(string root, string task, string partId)
        {
            string idir = Path.Combine(root, "input", task);
            var ip = ImportModel.Load(idir).Part(partId);
            if (ip?.Model.Sheets == null) throw new Exception(partId + " 没有钣金定义");
            var orig = Sw.LoadGeometry(Path.Combine(idir, ip.Model.File));
            foreach (var d in ip.Model.Sheets)
            {
                var ob = Prism.Find(orig, d) ?? throw new Exception("原几何中找不到这个钣金实体");
                var sw = Stopwatch.StartNew();
                string w = Prism.Verify(mm => SheetMetal.Build(mm, d), ob);
                Console.WriteLine(string.Format("钣金 ⟂{0} 上表面 {1}: {2} (共 {3:F0} s)", d.Axis, d.Top, w ?? "与原实体一致", sw.Elapsed.TotalSeconds));
            }
            Sw.App.CloseDoc(orig.GetTitle());
        }

        /// <summary>按运行时同样步骤在一个零件中重建并逐实体比对 (不写正式文件); 无问题返回 0, 否则返回 1。</summary>
        public static int TryRebuild(string file)
        {
            file = Path.GetFullPath(file);
            var orig = Sw.LoadGeometry(file);
            var prisms = new List<PrismDef>(); var sheets = new List<SheetDef>();
            foreach (Body2 b in Geom.Solids(orig))
            {
                // 与导入时相同: 带切除的截面拉伸与钣金先在临时零件中核对
                string w;
                var pr = Prism.Recognize(b, out w);
                if (pr != null && ((pr.Cuts == null && pr.Holes == null) || Prism.Verify(pr, b) == null)) { prisms.Add(pr); continue; }
                if (pr != null) continue;
                var sh = SheetMetal.Recognize(b, out w);
                if (sh != null && Prism.Verify(mm => SheetMetal.Build(mm, sh), b) == null) sheets.Add(sh);
            }
            var defs = prisms.Cast<IBodyDef>().Concat(sheets).ToList();
            Console.WriteLine(string.Format("识别并核对: 截面拉伸 {0}, 钣金 {1}", prisms.Count, sheets.Count));
            // 同一文件再载入会得到已打开的同一文档 → 复制成另一个文件名再载入
            string copy = Path.Combine(Path.GetTempPath(), "try_rebuild_" + Path.GetFileName(file));
            File.Copy(file, copy, true);
            var built = Sw.LoadGeometry(copy);
            var sw = Stopwatch.StartNew();
            Prism.RemoveRebuilt(built, defs);
            Console.WriteLine("已删去被重建的原实体, 剩 " + Sw.BodyCount(built));
            foreach (var pr in prisms) Prism.Build(built, pr);
            Console.WriteLine("截面拉伸建完, 实体 " + Sw.BodyCount(built));
            int n = 0;
            foreach (var sh in sheets)
            {
                try { SheetMetal.Build(built, sh); }
                catch (Exception e) { Console.WriteLine(string.Format("钣金 {0} (⟂{1} 上表面 {2}) 失败: {3}\n{4}", n + 1, sh.Axis, sh.Top, e.Message, e.StackTrace)); throw; }
                Console.WriteLine(string.Format("钣金 {0} 建完, 实体 {1}", ++n, Sw.BodyCount(built)));
            }
            built.ForceRebuild3(false);
            var orphan = Sw.OrphanSketches(built);
            Console.WriteLine(string.Format("重建 {0:F0} s, 实体 {1}, 未消费草图 {2}", sw.Elapsed.TotalSeconds, Sw.BodyCount(built), orphan.Count == 0 ? "无" : string.Join(",", orphan)));
            var cmp = Prism.Compare(orig, built, defs);
            Console.WriteLine(string.Format("实体 {0}/{1} 一致: 重建 {2} 个, 最大差集 {3:F6} mm³; 保留原几何 {4} 个", cmp.Matched, cmp.Original, cmp.Rebuilt, cmp.MaxXorMm3, cmp.Kept));
            foreach (string s in cmp.Problems) Console.WriteLine("  !! " + s);
            Sw.App.CloseDoc(orig.GetTitle()); Sw.App.CloseDoc(built.GetTitle());
            return cmp.Problems.Count == 0 ? 0 : 1;
        }

        /// <summary>对导入任务中按实体重建的零件做原几何与重建零件逐实体比对; 无问题返回 0, 否则返回 1。</summary>
        public static int CompareGeometry(string root, string task, string partId, string partFile)
        {
            string idir = Path.Combine(root, "input", task);
            var ip = ImportModel.Load(idir).Part(partId);
            if (ip == null || ip.Model.Type != "bodies") throw new Exception(partId + " 不是 input/" + task + " 中按实体重建的零件");
            var orig = Sw.LoadGeometry(Path.Combine(idir, ip.Model.File));
            var built = Sw.Open(Path.GetFullPath(partFile));
            var cmp = Prism.Compare(orig, built, ip.Model.Rebuilt());
            Console.WriteLine(string.Format("实体 {0}/{1} 一致: 重建 {2} 个, 最大差集 {3:F6} mm³ (相对 {4:E1}); 保留原几何 {5} 个",
                cmp.Matched, cmp.Original, cmp.Rebuilt, cmp.MaxXorMm3, cmp.MaxXorRel, cmp.Kept));
            foreach (string s in cmp.Problems) Console.WriteLine("  !! " + s);
            Sw.App.CloseDoc(orig.GetTitle());
            Sw.Close(built);
            return cmp.Problems.Count == 0 ? 0 : 1;
        }

        /// <summary>打印文档特征树 (含压缩状态); 零件同时打印包围盒、体积与质量。</summary>
        public static void DiagModel(string file)
        {
            var m = Sw.Open(Path.GetFullPath(file));
            for (var f = (Feature)m.FirstFeature(); f != null; f = (Feature)f.GetNextFeature())
                Console.WriteLine(string.Format("  {0,-22} {1}{2}", f.GetTypeName2(), f.Name,
                    ((bool[])f.IsSuppressed2((int)swInConfigurationOpts_e.swThisConfiguration, null))[0] ? "  (压缩)" : ""));
            if (m.GetType() == (int)swDocumentTypes_e.swDocPART)
                Console.WriteLine("  包围盒 " + Sw.BoxStr(Sw.PartBox(m)) + "  体积 " + Sw.Volume(m).ToString("F0") + " mm³  质量 " + Sw.GetProp(m, "质量"));
            Sw.Close(m);
        }
    }
}
