using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    public static partial class Drw
    {
        static readonly double[] ASM_SCALES = { 1, 1.5, 2, 2.5, 3, 4, 5, 6, 10, 15, 20, 25, 30, 40, 50, 60, 100 };
        // 装配图版面: 明细表宽, 技术要求区高, 图框右 / 左边距 (GB/T 14689)
        const double BOMW = 0.195, NOTEH = 0.075, FR = 0.010, FL = 0.025;
        /// <summary>视图组外框允许超出可用区的量: 一个注释外扩量 (见 AsmDrawing 版面校核)</summary>
        const double FIT_TOL = 0.006;

        /// <summary>装配图图幅与主+俯视图组可用区: [宽, 高, L, R, B, T] (图纸坐标, m)</summary>
        static double[] AsmSheet(string size)
        {
            double W = size == "a0" ? 1.189 : 0.594, H = size == "a0" ? 0.841 : 0.42;
            return new[] { W, H, FL + 0.004, W - FR - BOMW - 0.012, NOTEH + 0.005, H - FR - 0.004 };
        }

        static void AsmViews(DrawingDoc dd, ModelDoc2 d, ModelDoc2 am, string path, double[] sh, double scale, double dx, double dy, double dz, bool draft, bool topBom,
                             out View vf, out View vt, out int nd, out int nb, out List<ExtentMark> marks)
        {
            double s1 = 1 / scale, L = sh[2], T = sh[5];
            SheetScale(dd, scale);
            double mx = L + 0.03 + dx * MM * s1 / 2, my = T - 0.03 - dy * MM * s1 / 2;
            vf = dd.CreateDrawViewFromModelView3(path, StandardViewName((string[])am.GetModelViewNames(), "*前视"), mx, my, 0);
            if (vf == null) throw new Exception("主视图创建失败");
            vf.ScaleDecimal = s1;
            d.ClearSelection2(true);
            d.Extension.SelectByID2(vf.Name, "DRAWINGVIEW", 0, 0, 0, false, 0, null, 0);
            double ty = my - dy * MM * s1 / 2 - 0.035 - dz * MM * s1 / 2;
            vt = dd.CreateUnfoldedViewAt3(mx, ty, 0, false);
            if (draft)
                foreach (View v in new[] { vf, vt }) try { v.SetDisplayMode3(false, (int)swDisplayMode_e.swHIDDEN, true, false); } catch { }
            SheetScale(dd, scale);
            d.ForceRebuild3(false);
            if (Place(vf, mx, my) | Place(vt, null, ty)) d.ForceRebuild3(false);
            nd = 0; nb = 0; marks = new List<ExtentMark>();
            var parts = AsmParts(am as AssemblyDoc);
            try { nd += Overall(d, vf, marks, true, true, parts: parts); nd += Overall(d, vt, marks, false, true, parts: parts); } catch { }
            try { nb = Balloons(dd, d, vf, topBom); }
            catch (Exception e) { Sw.Log("   序号 " + e.Message); }
            d.ForceRebuild3(false);
            try { FixBalloons(d, vf); }
            catch (Exception e) { Sw.Log("   序号位置 " + e.Message); }
        }

        static double[] Circle(Note n)
        {
            double[] bi = n.GetBalloonInfo() as double[];
            return bi == null || bi.Length < 7 || bi[6] <= 0 ? null : new[] { bi[0], bi[1], bi[6] };
        }

        static bool Consistent(double[] p, double[] c)
        {
            return Math.Sqrt((p[0] - c[0]) * (p[0] - c[0]) + (p[1] - c[1]) * (p[1] - c[1])) <= 2 * c[2] + 0.005;
        }

        static int FixBalloons(ModelDoc2 d, View v)
        {
            int moved = 0;
            foreach (Note n in BomBalloons(v))
            {
                Annotation a = (Annotation)n.GetAnnotation();
                double[] c0 = Circle(n), p0 = a.GetPosition() as double[];
                if (c0 == null || p0 == null || Consistent(p0, c0)) continue;
                double x = c0[0], y = c0[1];
                double[] c = c0, p = p0;
                for (int k = 0; k < 2; k++)
                {
                    a.SetPosition2(x, y, 0);
                    d.ForceRebuild3(false);
                    c = Circle(n); p = a.GetPosition() as double[];
                    if (c == null || p == null) break;
                    double ex = c0[0] - c[0], ey = c0[1] - c[1];
                    if (Math.Abs(ex) < 0.001 && Math.Abs(ey) < 0.001) break;
                    x = p[0] + ex; y = p[1] + ey;
                }
                bool ok = c != null && p != null && Consistent(p, c) && Math.Abs(c[0] - c0[0]) < 0.002 && Math.Abs(c[1] - c0[1]) < 0.002;
                if (ok) moved++;
                Sw.Log(string.Format("   {0} 序号 {1} \"{2}\" 存储位置 ({3:F1},{4:F1}) 不在序号圆 ({5:F1},{6:F1}) 旁{7}", ok ? "" : "!", a.GetName(), (n.GetText() ?? "").Trim(),
                    p0[0] * 1000, p0[1] * 1000, c0[0] * 1000, c0[1] * 1000,
                    ok ? ", 已移回" : string.Format(", 移动后仍不一致: 位置 ({0:F1},{1:F1}) 序号圆 ({2:F1},{3:F1})",
                        p == null ? double.NaN : p[0] * 1000, p == null ? double.NaN : p[1] * 1000, c == null ? double.NaN : c[0] * 1000, c == null ? double.NaN : c[1] * 1000)));
            }
            return moved;
        }

        static int Balloons(DrawingDoc dd, ModelDoc2 d, View vf, bool topBom)
        {
            d.ClearSelection2(true);
            d.Extension.SelectByID2(vf.Name, "DRAWINGVIEW", 0, 0, 0, false, 0, null, 0);
            AutoBalloonOptions ab = (AutoBalloonOptions)dd.CreateAutoBalloonOptions();
            ab.Layout = (int)swBalloonLayoutType_e.swDetailingBalloonLayout_Square;
            ab.IgnoreMultiple = true;
            object[] notes = dd.AutoBalloon5(ab) as object[];
            if (notes == null) return 0;
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var dup = new List<Annotation>();
            int unknown = 0;
            foreach (object o in notes)
            {
                Annotation a = (Annotation)((Note)o).GetAnnotation();
                string key = BomKey(a, topBom);
                if (key == null) unknown++;
                else if (!seen.Add(key)) dup.Add(a);
            }
            if (unknown > 0) Sw.Log(string.Format("   ! {0} 个序号读不出所指零部件, 保留 (明细表插入后按项号复核)", unknown));
            if (dup.Count == 0) return notes.Length;
            int kept = notes.Length - DeleteAnnotations(d, vf, dup);
            Sw.Log(string.Format("   序号: 自动生成 {0} 个, 同一明细表项的 {1} 个已删除, 留 {2} 个", notes.Length, dup.Count, kept));
            return kept;
        }

        static int AsmBom(ModelDoc2 am, ModelDoc2 d, View vf, double W, double H, bool topBom, int nb)
        {
            string exe = Sw.App.GetExecutablePath();
            string tpl = Path.Combine(exe, @"lang\chinese-simplified\gb-bom-material.sldbomtbt");
            if (!File.Exists(tpl)) tpl = Path.Combine(Path.GetDirectoryName(exe), @"lang\chinese-simplified\gb-bom-material.sldbomtbt");
            if (!File.Exists(tpl)) { Sw.Log("   ! 未找到 GB 明细表模板, 用默认模板"); tpl = ""; }
            try
            {
                int bt = topBom ? (int)swBomType_e.swBomType_TopLevelOnly : (int)swBomType_e.swBomType_PartsOnly;
                string cfgName = ((Configuration)am.GetActiveConfiguration()).Name;
                BomTableAnnotation bom = vf.InsertBomTable4(false, W - FR, 0.066, (int)swBOMConfigurationAnchorType_e.swBOMConfigurationAnchor_BottomRight,
                    bt, cfgName, tpl, false, (int)swNumberingType_e.swNumberingType_Flat, false);
                if (bom != null) { FitBom(bom, H - FR - 0.004 - 0.066); nb = UniqueItems(d, vf, nb); }
                else Sw.Log("   ! 明细表插入失败 (配置 " + cfgName + ")");
            }
            catch (Exception e) { Sw.Log("   明细表 " + e.Message); }
            return nb;
        }

        static string BomKey(Annotation a, bool topBom)
        {
            object[] ents = a.GetAttachedEntities3() as object[];
            if (ents == null) return null;
            foreach (object e in ents)
            {
                Component2 c = null;
                try { c = (Component2)((Entity)e).GetComponent(); } catch { }
                if (c == null) continue;
                if (topBom) for (Component2 p = (Component2)c.GetParent(); p != null; p = (Component2)p.GetParent()) c = p;
                return c.GetPathName() + "|" + c.ReferencedConfiguration;
            }
            return null;
        }

        static List<Note> BomBalloons(View v)
        {
            return ((object[])v.GetNotes() ?? new object[0]).Cast<Note>().Where(n => n.IsBomBalloon()).ToList();
        }

        static int DeleteAnnotations(ModelDoc2 d, View v, List<Annotation> del)
        {
            int before = BomBalloons(v).Count;
            d.ClearSelection2(true);
            foreach (Annotation a in del) a.Select3(true, null);
            d.Extension.DeleteSelection2(0);
            d.ClearSelection2(true);
            int n = before - BomBalloons(v).Count;
            if (n != del.Count) Sw.Log(string.Format("   ! 应删除 {0} 个序号, 实际删除 {1} 个", del.Count, n));
            return n;
        }

        static int UniqueItems(ModelDoc2 d, View vf, int nb)
        {
            d.ForceRebuild3(false);
            var seen = new HashSet<string>();
            var dup = BomBalloons(vf).Where(n => { string t = (n.GetText() ?? "").Trim(); return t != "" && !seen.Add(t); })
                                     .Select(n => (Annotation)n.GetAnnotation()).ToList();
            if (dup.Count == 0) return nb;
            Sw.Log(string.Format("   ! 明细表插入后仍有 {0} 个序号与其它序号同项号, 删除", dup.Count));
            return nb - DeleteAnnotations(d, vf, dup);
        }

        static void AsmDrawing(string path)
        {
            ModelDoc2 am = Sw.Open(path);
            try { ((AssemblyDoc)am).ResolveAllLightWeightComponents(false); } catch { }
            string code = Path.GetFileNameWithoutExtension(path), no, nm;
            AsmBuild.CodeName(path, out no, out nm);
            double kg = 0;
            foreach (object co in (object[])((AssemblyDoc)am).GetComponents(false) ?? new object[0])
            {
                Component2 c = (Component2)co;
                if (c.IsSuppressed()) continue;
                ModelDoc2 cm = (ModelDoc2)c.GetModelDoc2();
                if (cm == null || cm.GetType() != (int)swDocumentTypes_e.swDocPART || Sw.GetProp(cm, "类别") == "工艺物料") continue;
                double v; if (double.TryParse(Sw.GetProp(cm, "质量"), out v)) kg += v;
            }
            Sw.Prop(am, "代号", no); Sw.Prop(am, "零件号", no); Sw.Prop(am, "名称", nm); Sw.Prop(am, "材料", " ");
            Sw.Prop(am, "质量", kg.ToString("0.0")); Sw.Prop(am, "版本", Cat.Version); Sw.Prop(am, "设计日期", Cat.Date);
            int se = 0, sw = 0;
            am.Save3((int)swSaveAsOptions_e.swSaveAsOptions_Silent, ref se, ref sw);

            double[] b = (double[])((AssemblyDoc)am).GetBox(0);
            double dx = (b[3] - b[0]) / MM, dy = (b[4] - b[1]) / MM, dz = (b[5] - b[2]) / MM;
            bool top = ForceA0.Contains(path), topBom = top || TopLevelBom.Contains(path);
            string size = top ? "a0" : "a2";
            double W = 0, H = 0, scale = 0;
            ModelDoc2 d = null; DrawingDoc dd = null; View vf = null, vt = null;
            double[] g = null;
            int nd = 0, nb = 0;
            List<ExtentMark> marks = null;
            for (int si = 0; ; si++)
            {
                double[] sh = AsmSheet(size);
                W = sh[0]; H = sh[1];
                double L = sh[2], R = sh[3], B = sh[4], T = sh[5];
                var cand = ASM_SCALES.Where(sc => dx * MM / sc <= (R - L) * 0.85 && (dy + dz) * MM / sc + 0.03 <= (T - B) * 0.85).ToList();
                if (si >= cand.Count || (size == "a2" && cand[si] > 20))
                {
                    if (size == "a2") { size = "a0"; si = -1; continue; }
                    throw new Exception("A0 图幅仍放不下");
                }
                scale = cand[si];
                dd = NewDrawing(size, out d);
                AsmViews(dd, d, am, path, sh, scale, dx, dy, dz, top, topBom, out vf, out vt, out nd, out nb, out marks);
                g = Union(Ext(vf), Ext(vt));
                if (g[2] - g[0] <= R - L + FIT_TOL && g[3] - g[1] <= T - B + FIT_TOL)
                {
                    double sx = Shift(g[0], g[2], L, R), sy = Shift(g[1], g[3], B, T);
                    if (sx != 0 || sy != 0)
                    {
                        foreach (View v in new[] { vf, vt })
                        {
                            double[] p = (double[])v.Position;
                            v.Position = new[] { p[0] + sx, p[1] + sy };
                        }
                        d.ForceRebuild3(false);
                        g = Union(Ext(vf), Ext(vt));
                    }
                    if (g[0] >= L - FIT_TOL && g[2] <= R + FIT_TOL && g[1] >= B - FIT_TOL && g[3] <= T + FIT_TOL)
                    {
                        Sw.Log(string.Format("   {0} 1:{1} 连同尺寸/序号 {2:F0}×{3:F0} mm, 可用区 {4:F0}×{5:F0}",
                            size.ToUpper(), scale, (g[2] - g[0]) * 1000, (g[3] - g[1]) * 1000, (R - L) * 1000, (T - B) * 1000));
                        break;
                    }
                }
                Sw.Log(string.Format("   {0} 1:{1} 连同尺寸/序号 {2:F0}×{3:F0} mm 超出可用区 {4:F0}×{5:F0}, 改小比例",
                    size.ToUpper(), scale, (g[2] - g[0]) * 1000, (g[3] - g[1]) * 1000, (R - L) * 1000, (T - B) * 1000));
                Sw.App.CloseDoc(d.GetTitle());
            }

            var stage = System.Diagnostics.Stopwatch.StartNew();
            nb = AsmBom(am, d, vf, W, H, topBom, nb);
            Sw.Log(string.Format("   明细表 {0:F0} s", stage.Elapsed.TotalSeconds)); stage.Restart();

            double iw = (dx + dz) * 0.707 * MM, ih = (dy * 0.816 + (dx + dz) * 0.408) * MM;
            double[][] reg = {
                new[] { g[2] + 0.015, NOTEH + 0.005, W - FR - BOMW - 0.012, H - FR - 0.004 },
                new[] { 0.24, FR + 0.004, W - FR - BOMW - 0.012, g[1] - 0.010 } };
            double isoS = 0; double[] ir = null;
            foreach (var r in reg)
            {
                double rw = r[2] - r[0], rh = r[3] - r[1];
                if (rw <= 0.05 || rh <= 0.05) continue;
                double fit = 0.9 * Math.Min(rw / iw, rh / ih), pick = 0;
                foreach (double sc in ASM_SCALES) if (1 / sc <= fit) { pick = 1 / sc; break; }
                if (pick > isoS) { isoS = pick; ir = r; }
            }
            if (ir != null)
            {
                View vi = dd.CreateDrawViewFromModelView3(path, StandardViewName((string[])am.GetModelViewNames(), "*等轴测"), (ir[0] + ir[2]) / 2, (ir[1] + ir[3]) / 2, 0);
                try { vi.SetDisplayMode3(false, (int)swDisplayMode_e.swSHADED_EDGES, false, true); } catch { }
                foreach (double sc in ASM_SCALES.Where(q => 1 / q <= isoS))
                {
                    vi.ScaleDecimal = 1 / sc; isoS = 1 / sc;
                    d.ForceRebuild3(false);
                    double[] o = (double[])vi.GetOutline();
                    if (o[2] - o[0] <= ir[2] - ir[0] && o[3] - o[1] <= ir[3] - ir[1])
                    {
                        double[] p = (double[])vi.Position;
                        vi.Position = new[] { p[0] + ((ir[0] + ir[2]) - (o[0] + o[2])) / 2, p[1] + ((ir[1] + ir[3]) - (o[1] + o[3])) / 2 };
                        break;
                    }
                }
            }
            Sw.Log(string.Format("   轴测图 {0:F0} s", stage.Elapsed.TotalSeconds)); stage.Restart();
            dd.ActivateView(((View)dd.GetFirstView()).Name);
            d.ClearSelection2(true);
            Note(d, "技术要求\n" + AsmNotes, FL + 0.005, NOTEH - 0.005, 0.0035);
            d.ForceRebuild3(false);
            var extentMarks = BuildMarks(marks);
            string dir = Path.Combine(DrwRoot, "装配图");
            Directory.CreateDirectory(dir);
            string f = Path.Combine(dir, code + ".SLDDRW");
            SaveAndPdf(d, f);
            Sw.Log(string.Format("   技术要求、保存与导出 PDF {0:F0} s", stage.Elapsed.TotalSeconds));
            Sw.Close(am);
            Index.Add(DrawingRecord.Create(no, nm, size.ToUpper(), "1:" + scale, "装配图/" + Path.GetFileName(f),
                nd > 0 ? "" : NeedsDims, nd, null, nb, marks.Count == 0 ? new List<double>() : null, extentMarks));
            Sw.Log(string.Format("装配图 {0,-40} {1} 1:{2}  轴测 1:{3}  尺寸 {4}  序号 {5}", code, size.ToUpper(), scale, isoS > 0 ? (1 / isoS).ToString("0") : "-", nd, nb));
        }

        static double[] Ext(View v)
        {
            double[] o = (double[])v.GetOutline();
            if (!OnAnySheet(o[0], o[1]) || !OnAnySheet(o[2], o[3]))
                Sw.Log(string.Format("   ! 视图 {0} 外框读数异常 ({1:F3},{2:F3})-({3:F3},{4:F3})", v.Name, o[0], o[1], o[2], o[3]));
            double x0 = o[0], y0 = o[1], x1 = o[2], y1 = o[3];
            object[] an = (object[])v.GetAnnotations();
            if (an != null)
                foreach (object a in an)
                {
                    double[] p = (double[])((Annotation)a).GetPosition();
                    if (p == null) continue;
                    if (!OnAnySheet(p[0], p[1]))
                    {
                        Sw.Log(string.Format("   ! 视图 {0} 注释位置读数异常 ({1:F3},{2:F3}) 类型 {3}, 不计入版面", v.Name, p[0], p[1], ((Annotation)a).GetType()));
                        continue;
                    }
                    const double r = 0.006;
                    x0 = Math.Min(x0, p[0] - r); y0 = Math.Min(y0, p[1] - r); x1 = Math.Max(x1, p[0] + r); y1 = Math.Max(y1, p[1] + r);
                    Note n = ((Annotation)a).GetType() == (int)swAnnotationType_e.swNote ? (Note)((Annotation)a).GetSpecificAnnotation() : null;
                    double[] c = n != null && n.IsBomBalloon() ? Circle(n) : null;
                    if (c != null && OnAnySheet(c[0], c[1]))
                    {
                        x0 = Math.Min(x0, c[0] - c[2]); y0 = Math.Min(y0, c[1] - c[2]); x1 = Math.Max(x1, c[0] + c[2]); y1 = Math.Max(y1, c[1] + c[2]);
                    }
                }
            return new[] { x0, y0, x1, y1 };
        }

        static bool Place(View v, double? x, double? y, double sheetW = 0, double sheetH = 0)
        {
            if (v == null) return false;
            double[] p = (double[])v.Position;
            double nx = x ?? p[0], ny = y ?? p[1];
            if (Math.Abs(p[0] - nx) < 0.02 && Math.Abs(p[1] - ny) < 0.02) return false;
            double dx = nx - p[0], dy = ny - p[1];
            Sw.Log(string.Format("   ! 视图 {0} 位置 ({1:F3},{2:F3}) 偏离请求 ({3:F3},{4:F3}), 已改回", v.Name, p[0], p[1], nx, ny));
            v.Position = new[] { nx, ny };
            if (sheetW > 0 && sheetH > 0)
            {
                // 视图偏离后改回时, SolidWorks 会连带把附着尺寸按改回位移拖出图框 → 仅将因此越界且还原后在框内的尺寸拉回
                foreach (object ao in (object[])v.GetAnnotations() ?? new object[0])
                {
                    var an = ao as Annotation;
                    if (an == null || an.GetType() != (int)swAnnotationType_e.swDisplayDimension) continue;
                    double[] pos = an.GetPosition() as double[];
                    if (pos == null || pos.Length < 2) continue;
                    bool outOfFrame = pos[0] < 0.025 || pos[0] > sheetW - 0.010 || pos[1] < 0.008 || pos[1] > sheetH - 0.008;
                    if (!outOfFrame) continue;
                    double rx = pos[0] - dx, ry = pos[1] - dy;
                    if (rx >= 0.025 && rx <= sheetW - 0.010 && ry >= 0.008 && ry <= sheetH - 0.008)
                        an.SetPosition2(rx, ry, pos.Length > 2 ? pos[2] : 0);
                }
            }
            return true;
        }

        static double Shift(double lo, double hi, double a, double b)
        {
            if (hi - lo > b - a) return (a + b) / 2 - (lo + hi) / 2;
            return lo < a ? a - lo : hi > b ? b - hi : 0;
        }

        static bool OnAnySheet(double x, double y) { return x > -0.5 && x < 1.189 + 0.5 && y > -0.5 && y < 0.841 + 0.5; }

        static double[] Union(double[] a, double[] b)
        {
            return new[] { Math.Min(a[0], b[0]), Math.Min(a[1], b[1]), Math.Max(a[2], b[2]), Math.Max(a[3], b[3]) };
        }

        static void FitBom(BomTableAnnotation bom, double availH)
        {
            TableAnnotation ta = (TableAnnotation)bom;
            for (int c = 0; c < ta.ColumnCount; c++)
            {
                string t = "";
                for (int r = 0; r < ta.RowCount && t == ""; r++) { string x = ta.get_Text(r, c) ?? ""; if (x == "材料" || x == "备注" || x == "单重") t = x; }
                if (t == "材料") bom.SetColumnCustomProperty(c, "材料");
                if (t == "单重") bom.SetColumnCustomProperty(c, "质量");
                if (t == "备注") bom.SetColumnCustomProperty(c, "类别");
            }
            int cQ = -1, cU = -1, cT = -1, hdr = -1;
            for (int r = 0; r < ta.RowCount && hdr < 0; r++)
                for (int c = 0; c < ta.ColumnCount; c++)
                {
                    string x = ta.get_Text(r, c) ?? "";
                    if (x == "数量") { cQ = c; hdr = r; } else if (x == "单重") cU = c; else if (x == "总重") cT = c;
                }
            if (cQ >= 0 && cU >= 0 && cT >= 0)
                for (int r = 0; r < ta.RowCount; r++)
                {
                    double q, u;
                    if (r == hdr || !double.TryParse(ta.get_Text(r, cQ), out q) || !double.TryParse(ta.get_Text(r, cU), out u)) continue;
                    ta.set_Text(r, cT, (q * u).ToString("0.00"));
                }
            int n = ta.RowCount;
            double rh = Math.Max(0.004, Math.Min(0.007, availH / n));
            try
            {
                TextFormat tf = ta.GetTextFormat(); tf.CharHeight = Math.Min(0.0035, rh * 0.5); ta.SetTextFormat(false, tf);
            }
            catch { }
            for (int r = 0; r < n; r++) try { ta.SetRowHeight(r, rh, 0); } catch { }
            if (rh * n > availH + 1e-4) Sw.Log(string.Format("   ! 明细表 {0} 行超出图幅可用高度", n));
        }
    }
}
