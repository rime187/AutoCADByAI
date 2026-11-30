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
        /// <summary>单张零件图的布局上下文 (取代原有静态字段 TabX / TabY / CurBox)</summary>
        sealed class PartDrawingContext
        {
            public double TabX = 0.307, TabY = 0.287;
            public double[] CurBox;
        }

        static DisplayDimension DimH(ModelDoc2 d, View v, Seg a, Seg b, double sx, double sy)
        {
            if (!Sel(d, v, a, false) || !Sel(d, v, b, true)) return null;
            return (DisplayDimension)d.AddHorizontalDimension2(sx, sy, 0);
        }

        static DisplayDimension DimV(ModelDoc2 d, View v, Seg a, Seg b, double sx, double sy)
        {
            if (!Sel(d, v, a, false) || !Sel(d, v, b, true)) return null;
            return (DisplayDimension)d.AddVerticalDimension2(sx, sy, 0);
        }

        /// <summary>纯几何匹配 FeatureDimHint 指定的两条平行边 (用于台阶/凸台等内部定位尺寸标注)。</summary>
        internal static Tuple<Seg, Seg> MatchHintEdges(IList<Seg> segs, FeatureDimHint hint)
        {
            if (segs == null || hint == null || !(hint.ToMm > hint.FromMm)) return null;
            bool vert = string.Equals(hint.Orientation, "V", StringComparison.OrdinalIgnoreCase);
            double tol = hint.TolMm > 0 ? hint.TolMm * MM : 0.25 * MM;
            var ls = vert
                ? segs.Where(s => !s.Circle && Math.Abs(s.Y1 - s.Y2) < 1e-7 && Math.Abs(s.X1 - s.X2) > 1e-4).ToList()
                : segs.Where(s => !s.Circle && Math.Abs(s.X1 - s.X2) < 1e-7 && Math.Abs(s.Y1 - s.Y2) > 1e-4).ToList();
            if (ls.Count < 2) return null;
            Func<Seg, double> pos = s => vert ? s.Y1 : s.X1;
            Func<Seg, double> len = s => vert ? Math.Abs(s.X1 - s.X2) : Math.Abs(s.Y1 - s.Y2);
            double lo = ls.Min(pos);
            double target1 = lo + hint.FromMm * MM, target2 = lo + hint.ToMm * MM;
            var a = ls.Where(s => Math.Abs(pos(s) - target1) <= tol).OrderByDescending(len).FirstOrDefault();
            var b = ls.Where(s => Math.Abs(pos(s) - target2) <= tol).OrderByDescending(len).FirstOrDefault();
            if (a == null || b == null || Math.Abs(pos(b) - pos(a)) < 1e-5) return null;
            return Tuple.Create(a, b);
        }

        /// <summary>按 DrawingSpec.ExtraDims 标注内部台阶/凸台定位尺寸。</summary>
        static int ExtraDims(ModelDoc2 d, View vMain, View vSide, View vBelow, IList<FeatureDimHint> hints)
        {
            var cache = new Dictionary<View, List<Seg>>();
            int n = 0;
            foreach (var h in hints)
            {
                if (h == null) continue;
                string vw = (h.View ?? "main").ToLowerInvariant();
                View v = vw == "side" ? vSide : vw == "below" ? vBelow : vMain;
                if (v == null) continue;
                if (!cache.TryGetValue(v, out var segs)) cache[v] = segs = Geo(v);
                var pair = MatchHintEdges(segs, h);
                if (pair == null) { Sw.Log(string.Format("   额外尺寸未匹配到边线 ({0} {1} {2:0.##}..{3:0.##} mm)", vw, h.Orientation, h.FromMm, h.ToMm)); continue; }
                double[] ol = (double[])v.GetOutline();
                bool vert = string.Equals(h.Orientation, "V", StringComparison.OrdinalIgnoreCase);
                double off = h.OffsetMm * MM;
                double sx = vert ? (off >= 0 ? ol[2] + off : ol[0] + off) : (ol[0] + ol[2]) / 2;
                double sy = vert ? (ol[1] + ol[3]) / 2 : (off >= 0 ? ol[3] + off : ol[1] + off);
                DisplayDimension dm = vert ? DimV(d, v, pair.Item1, pair.Item2, sx, sy) : DimH(d, v, pair.Item1, pair.Item2, sx, sy);
                if (dm == null) continue;
                if (!string.IsNullOrEmpty(h.Prefix)) dm.SetText((int)swDimensionTextParts_e.swDimensionTextPrefix, h.Prefix);
                if (!string.IsNullOrEmpty(h.Fit)) dm.SetText((int)swDimensionTextParts_e.swDimensionTextSuffix, h.Fit);
                n++;
            }
            return n;
        }

        /// <summary>参数表 (左上角在 x,y; 两列 40+56 mm, 行高 4.2 mm, 字高 2.2 mm), 与孔坐标表同一格式</summary>
        static void ParamTable(DrawingDoc dd, List<string[]> rows, double x, double y)
        {
            TableAnnotation ta = dd.InsertTableAnnotation2(false, x, y, 1, "", rows.Count, 2);
            if (ta == null) throw new Exception("InsertTableAnnotation2 返回 null");
            for (int i = 0; i < rows.Count; i++) { ta.set_Text(i, 0, rows[i][0]); ta.set_Text(i, 1, rows[i][1]); }
            TextFormat tf = ta.GetTextFormat(); tf.CharHeight = 0.0022; ta.SetTextFormat(false, tf);
            ta.SetColumnWidth(0, 0.040, 0); ta.SetColumnWidth(1, 0.056, 0);
            for (int i = 0; i < rows.Count; i++) ta.SetRowHeight(i, 0.0042, 0);
        }

        /// <summary>单个零件出图 (不写入本设备的图纸目录)</summary>
        public static void Single(ModelDoc2 m, string path, string type) { PartDrawing(m, path, type); }

        static void PartDrawing(ModelDoc2 m, string path, string type)
        {
            string code = Sw.GetProp(m, "代号"), name = Sw.GetProp(m, "名称");
            var spec = DrawingSpec.FromModel(m, type);
            var fits = spec.Fits ?? new Dictionary<double, string>();
            var taps = spec.Taps ?? new Dictionary<double, string>();
            var noteList = spec.Notes ?? new List<string>();
            string dxfN = spec.DxfNormal ?? "";
            double[] b = Sw.PartBox(m);
            double dx = b[3] - b[0], dy = b[4] - b[1], dz = b[5] - b[2];

            // ---- 主视图方向 ----
            string mainView; double mw, mh, depth;
            if (type == "turn") { mainView = "*前视"; mw = dz; mh = Math.Max(dx, dy); depth = Math.Max(dx, dy); }
            else
            {
                string n = DrawingSpec.NormalizeMainNormal(spec.MainNormal) ?? (dxfN == "" ? "" : dxfN + "+");
                if (n == "") n = HoleFace(m, b);
                if (n == "")
                {
                    double aF = dx * dy, aT = dx * dz, aR = dz * dy;
                    n = aF >= aT && aF >= aR ? "Z+" : aT >= aR ? "Y+" : "X+";
                }
                var names = new Dictionary<string, string> { { "Z+", "*前视" }, { "Z-", "*后视" }, { "Y+", "*上视" }, { "Y-", "*下视" }, { "X+", "*右视" }, { "X-", "*左视" } };
                mainView = names[n];
                if (n[0] == 'Z') { mw = dx; mh = dy; depth = dz; }
                else if (n[0] == 'Y') { mw = dx; mh = dz; depth = dy; }
                else { mw = dz; mh = dy; depth = dx; }
            }
            bool threeViews = type == "weld" || type == "sheet";
            bool holeTable = type != "turn";

            // ---- 技术要求 (左下角) ----
            var lines = new List<string> { "技术要求" };
            int li = 1;
            foreach (string t in noteList) if (!string.IsNullOrWhiteSpace(t)) lines.AddRange(Wrap(li++ + ". " + t.Trim(), 34));
            if (dxfN != "") lines.AddRange(Wrap(li++ + ". 外形及全部开孔按 1:1 DXF 数控下料: exports/dxf/" + Path.Combine(RelDir(path), Path.GetFileNameWithoutExtension(path) + ".dxf").Replace('\\', '/'), 34));
            if (!string.IsNullOrEmpty(PartGeneralNote)) lines.AddRange(Wrap(li + ". " + PartGeneralNote, 34));
            double notesTop = Math.Min(0.012 + 0.0046 * lines.Count + 0.002, 0.118);

            // ---- 版面 (A3 横, 单位 m) ----
            int predHoles = type == "turn" ? 0 : HoleCount(m, mainView);
            var param = spec.ParamTable ?? new List<string[]>();
            bool useHoleTab = holeTable && predHoles > 4;
            bool useTab = useHoleTab || param.Count > 0;
            double paramH = param.Count * 0.0042, holeH = useHoleTab ? (Math.Min(predHoles, 44) + 1) * 0.0042 : 0;
            double tabW = 0.096, tabH = paramH + holeH + (param.Count > 0 && useHoleTab ? 0.004 : 0);
            int la = type == "turn" ? 2 : (mainView == "*右视" || mainView == "*左视") ? 2 : 0;
            var cuts = mw >= 6 * Math.Max(mh, 1) ? BreakSpans(m, la, b, Math.Max(mh, type == "turn" ? 0 : depth)) : new List<double[]>();
            double cutLen = cuts.Sum(c => c[1] - c[0]);
            const double BRKGAP = 0.010;
            const double ML = 0.020, MR = 0.022, MB = 0.026, MT = 0.012;
            // 回转体剖视图上方由 SolidWorks 自动生成 "A-A" 视图标题 (高约 22 mm), 须预留 30 mm 顶距防出框
            double mt = type == "turn" ? 0.030 : MT;
            double GX = type == "turn" ? 0.040 : 0.032, GY = 0.032;
            double zx0 = 0.030, zy0 = Math.Max(notesTop, 0.076) + 0.004, zy1 = 0.287;
            Func<double, double> wMain = sc => (mw - cutLen) * MM / sc + cuts.Count * BRKGAP;
            Func<double, double[]> groupWH = sc =>
            {
                double k = MM / sc;
                if (type == "turn") return new[] { wMain(sc) + GX + mh * k, mh * k };
                return new[] { wMain(sc) + GX + depth * k, (threeViews ? mh + depth : mh) * k + (threeViews ? GY : 0) };
            };
            double scale = 0, gLeft = 0, gTop = 0; double[] tabPos = null;
            for (int pass = 0; pass < 2 && tabPos == null; pass++)
            {
                double zx1 = pass == 0 ? 0.410 : 0.300;
                scale = SCALES[SCALES.Length - 1];
                foreach (double sc in SCALES)
                {
                    if (cuts.Count > 0 && sc < 1) continue;
                    double[] wh0 = groupWH(sc);
                    if (wh0[0] + ML + MR <= (zx1 - zx0) && wh0[1] + MB + mt <= (zy1 - zy0)) { scale = sc; break; }
                }
                double[] G = groupWH(scale);
                gLeft = zx0 + ML + ((zx1 - zx0) - ML - MR - G[0]) / 2;
                gTop = zy1 - mt - ((zy1 - zy0) - mt - MB - G[1]) / 2;
                if (!useTab) break;
                double k = MM / scale, wm = wMain(scale), mhS = mh * k, dS = (type == "turn" ? mh : depth) * k;
                var occ = new List<double[]> {
                    new[] { gLeft - ML, gTop - mhS - MB, gLeft + wm + 0.020, gTop + mt },
                    new[] { gLeft + wm + GX - 0.006, gTop - mhS - MB, gLeft + wm + GX + dS + MR, gTop + mt } };
                if (threeViews) occ.Add(new[] { gLeft - ML, gTop - mhS - GY - dS - MB, gLeft + wm + 0.020, gTop - mhS - GY + 0.006 });
                var cand = new List<double[]> {
                    new[] { 0.403 - tabW, 0.287 - tabH, 0.403, 0.287 },
                    new[] { 0.403 - tabW, zy0 + 0.002, 0.403, zy0 + 0.002 + tabH } };
                foreach (var c in cand)
                    if (c[1] >= zy0 - 1e-6 && !occ.Any(o => c[0] < o[2] && c[2] > o[0] && c[1] < o[3] && c[3] > o[1])) { tabPos = c; break; }
                if (tabPos == null && pass == 1) tabPos = cand[0];
            }
            var ctx = new PartDrawingContext
            {
                TabX = tabPos != null ? tabPos[0] : 0.307,
                TabY = tabPos != null ? tabPos[3] : 0.287,
                CurBox = b,
            };
            double paramY = ctx.TabY;
            if (param.Count > 0) ctx.TabY -= paramH + 0.004;

            ModelDoc2 d;
            DrawingDoc dd = NewDrawing("a3", out d);
            foreach (var t in new[] { swUserPreferenceToggle_e.swDetailingAutoInsertCenterMarks, swUserPreferenceToggle_e.swDetailingAutoInsertCenterMarksForHoles,
                                      swUserPreferenceToggle_e.swDetailingAutoInsertCenterLines, swUserPreferenceToggle_e.swDetailingCenterMarkShowLines })
                d.Extension.SetUserPreferenceToggle((int)t, 0, true);
            SheetScale(dd, scale);
            double s1 = 1 / scale;
            double wM = wMain(scale);

            View vMain, vSide = null, vBelow = null;
            var want = new List<Tuple<View, double?, double?>>();
            if (type == "turn")
            {
                double ex = gLeft + wM + GX + mh * MM * s1 / 2, ey = gTop - mh * MM * s1 / 2;
                View ve = dd.CreateDrawViewFromModelView3(path, StandardViewName((string[])m.GetModelViewNames(), "*前视"), ex, ey, 0);
                ve.ScaleDecimal = s1;
                dd.ActivateView(ve.Name);
                // 剖切线两端各伸出零件外轮廓约 8 mm (图纸尺度), 避免放大比例时伸出图框
                double L = Math.Max(dx, dy) * 0.5 * MM + 0.008 / s1;
                d.SketchManager.AddToDB = true;
                SketchSegment ln = d.SketchManager.CreateLine(0, L, 0, 0, -L, 0);
                d.SketchManager.AddToDB = false;
                d.ClearSelection2(true);
                ln.Select4(false, null);
                vMain = dd.CreateSectionViewAt5(gLeft + wM / 2, ey, 0, "A", 0, null, 0);
                if (vMain == null) throw new Exception("剖视图创建失败");
                vSide = ve;
                want.Add(Tuple.Create(ve, (double?)ex, (double?)ey));
                want.Add(Tuple.Create(vMain, (double?)(gLeft + wM / 2), (double?)null));
            }
            else
            {
                double mx = gLeft + wM / 2, my = gTop - mh * MM * s1 / 2;
                vMain = dd.CreateDrawViewFromModelView3(path, StandardViewName((string[])m.GetModelViewNames(), mainView), mx, my, 0);
                if (vMain == null) throw new Exception("主视图创建失败");
                vMain.ScaleDecimal = s1;
                d.ClearSelection2(true);
                d.Extension.SelectByID2(vMain.Name, "DRAWINGVIEW", 0, 0, 0, false, 0, null, 0);
                vSide = dd.CreateUnfoldedViewAt3(gLeft + wM + GX + depth * MM * s1 / 2, my, 0, false);
                want.Add(Tuple.Create(vMain, (double?)mx, (double?)my));
                want.Add(Tuple.Create(vSide, (double?)(gLeft + wM + GX + depth * MM * s1 / 2), (double?)null));
                if (threeViews)
                {
                    d.ClearSelection2(true);
                    d.Extension.SelectByID2(vMain.Name, "DRAWINGVIEW", 0, 0, 0, false, 0, null, 0);
                    vBelow = dd.CreateUnfoldedViewAt3(mx, my - mh * MM * s1 / 2 - GY - depth * MM * s1 / 2, 0, false);
                    want.Add(Tuple.Create(vBelow, (double?)null, (double?)(my - mh * MM * s1 / 2 - GY - depth * MM * s1 / 2)));
                }
            }
            SheetScale(dd, scale);
            foreach (View v in new[] { vMain, vSide, vBelow }) if (v != null) try { v.UseSheetScale = 1; } catch { }
            d.ForceRebuild3(false);
            if (want.Aggregate(false, (moved, w) => Place(w.Item1, w.Item2, w.Item3) | moved)) d.ForceRebuild3(false);

            // ---- 尺寸 ----
            int nd = 0;
            var marks = new List<ExtentMark>();
            var cutLocal = new List<double[]>();
            foreach (var c in cuts)
            {
                double[] ps0 = (double[])vMain.Position, mid = { (b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2 };
                double[] p1 = (double[])mid.Clone(), p2 = (double[])mid.Clone(); p1[la] = c[0]; p2[la] = c[1];
                double u1 = (ToSheet(vMain, p1[0], p1[1], p1[2])[0] - ps0[0]) / vMain.ScaleDecimal, u2 = (ToSheet(vMain, p2[0], p2[1], p2[2])[0] - ps0[0]) / vMain.ScaleDecimal;
                cutLocal.Add(new[] { Math.Min(u1, u2), Math.Max(u1, u2) });
            }
            try { nd += type == "turn" ? TurnDims(d, vMain, fits, cutLocal, spec.TurnDiameters) : Overall(d, vMain, marks, true, true); } catch (Exception e) { Sw.Log("   尺寸(主) " + e.Message); }
            try
            {
                if (vSide != null && type != "turn")
                {
                    double[] so = (double[])vSide.GetOutline();
                    bool low = so[2] > 0.420 - 0.005 - 0.180 && so[1] - 0.020 < 0.005 + 0.056 + 0.004;
                    nd += Overall(d, vSide, marks, true, false, low);
                }
            }
            catch { }
            try { if (vBelow != null) nd += Overall(d, vBelow, marks, false, true); } catch { }
            if (spec.ExtraDims != null && spec.ExtraDims.Count > 0)
                try { nd += ExtraDims(d, vMain, vSide, vBelow, spec.ExtraDims); } catch (Exception e) { Sw.Log("   额外定位尺寸 " + e.Message); }
            int nh = 0;
            View tabView = null;
            if (type != "turn") try
            {
                var hvs = new[] { vMain, vSide, vBelow }.Where(v => v != null)
                          .Select(v => new { V = v, N = Geo(v).Count(g => g.Circle && IsHoleEdge(g.Ent)) }).Where(q => q.N > 0)
                          .OrderByDescending(q => q.N).ToList();
                for (int i = 0; i < hvs.Count; i++) nh += Holes(d, dd, hvs[i].V, taps, fits, i == 0, 0, ctx);
                if (hvs.Count > 0) tabView = hvs[0].V;
            }
            catch (Exception e) { Sw.Log("   孔标注 " + e.Message); }
            if (cuts.Count > 0)
                foreach (View v in new[] { vMain, vBelow }) if (v != null) ApplyBreaks(d, dd, v, cuts, la, b);
            if (tabView != null) try { nh += Holes(d, dd, tabView, taps, fits, true, 1, ctx); } catch (Exception e) { Sw.Log("   孔坐标表 " + e.Message); }

            // ---- 技术要求 + 粗糙度 ----
            dd.ActivateView(((View)dd.GetFirstView()).Name); d.ClearSelection2(true);
            Note(d, string.Join("\n", lines.ToArray()), 0.028, notesTop, 0.0030);
            string ra = spec.Ra ?? "";
            if (ra != "-") Note(d, "其余 Ra " + (ra == "" ? "3.2" : ra), 0.372, 0.070, 0.0035);
            if (param.Count > 0) try { ParamTable(dd, param, ctx.TabX, paramY); } catch (Exception e) { Sw.Log("   参数表 " + e.Message); }

            d.ForceRebuild3(false);
            if (want.Aggregate(false, (moved, w) => Place(w.Item1, w.Item2, w.Item3, 0.420, 0.297) | moved))
            {
                d.ForceRebuild3(false);
                foreach (var w in want) if (Place(w.Item1, w.Item2, w.Item3, 0.420, 0.297)) Sw.Log("   !! 视图 " + w.Item1.Name + " 重建后又离开请求位置");
            }
            var extentMarks = BuildMarks(marks);
            string dir = Path.Combine(DrwRoot, RelDir(path));
            Directory.CreateDirectory(dir);
            string f = Path.Combine(dir, Path.GetFileNameWithoutExtension(path) + ".SLDDRW");
            SaveAndPdf(d, f);
            Index.Add(DrawingRecord.Create(code, name, "A3", ScaleText(scale), Path.Combine(RelDir(path), Path.GetFileName(f)),
                nd + nh > 0 ? "" : NeedsDims, nd, nh, null, marks.Count == 0 ? new List<double>() : null, extentMarks));
            Sw.Log(string.Format("{0,-16} {1,-22} A3 {2,-6} 尺寸 {3,3}  孔 {4,3}", code, name, ScaleText(scale), nd, nh));
            Sw.Close(m);
        }

        /// <summary>
        /// 外形尺寸: 最左/最右竖直边 -> 水平尺寸; 最下/最上水平边 -> 竖直尺寸。标注成功的尺寸连同应有值追加到 marks。
        /// 装配图视图 (parts 非空) 通过 AsmGeo 取各零部件可见边 (已带零部件实例), 零件图通过 Geo (GetPolylines7) 取边。
        /// </summary>
        static int Overall(ModelDoc2 d, View v, List<ExtentMark> marks, bool horiz, bool vert, bool hAbove = false, List<(Component2 c, double[] xf)> parts = null)
        {
            List<Seg> soft;
            bool asm = parts != null && parts.Count > 0;
            var g = asm ? AsmGeo(v, parts, out soft) : Geo(v, out soft);
            var vm = new VMap(v);
            double[] ol = (double[])v.GetOutline();
            int n = 0;
            var vl = g.Where(s => !s.Circle && Math.Abs(s.X1 - s.X2) < 1e-7 && Math.Abs(s.Y1 - s.Y2) > 1e-4).ToList();
            var hl = g.Where(s => !s.Circle && Math.Abs(s.Y1 - s.Y2) < 1e-7 && Math.Abs(s.X1 - s.X2) > 1e-4).ToList();
            if (vl.Count < 2) vl.AddRange(soft.Where(s => Math.Abs(s.X1 - s.X2) < 1e-7));
            if (hl.Count < 2) hl.AddRange(soft.Where(s => Math.Abs(s.Y1 - s.Y2) < 1e-7));
            DisplayDimension dm0;
            double mm;
            if (horiz && vl.Count >= 2 && (dm0 = ExtentDim(d, v, vl, s => s.X1, s => Math.Abs(s.Y1 - s.Y2), false,
                                                    (ol[0] + ol[2]) / 2, hAbove ? ol[3] + 0.010 : ol[1] - 0.012, out mm)) != null) { n++; marks.Add(new ExtentMark { Dm = dm0, Geo = mm }); }
            if (vert && hl.Count >= 2 && (dm0 = ExtentDim(d, v, hl, s => s.Y1, s => Math.Abs(s.X1 - s.X2), true,
                                                   ol[0] - 0.012, (ol[1] + ol[3]) / 2, out mm)) != null) { n++; marks.Add(new ExtentMark { Dm = dm0, Geo = mm }); }
            if (horiz && vert && n == 0)
            {
                var c = g.Where(s => s.Circle && !IsHoleEdge(s.Ent)).OrderByDescending(s => s.R).FirstOrDefault();
                if (c != null && Sel(d, v, c, false))
                {
                    double ang = 0.785;
                    var dm = (DisplayDimension)d.AddDiameterDimension2(vm.X(c.Cx) + (c.R * vm.S + 0.010) * Math.Cos(ang), vm.Y(c.Cy) + (c.R * vm.S + 0.010) * Math.Sin(ang), 0);
                    if (dm != null) { n++; marks.Add(new ExtentMark { Dm = dm, Geo = 2 * c.R / MM }); }
                }
            }
            return n;
        }

        /// <summary>
        /// 一个外形尺寸: ls 中坐标 pos 最小与最大的两组边之间 (vertical = 竖直尺寸); 排除导入件短样条边, 极值 0.001 mm 内长边优先。
        /// 装配图边已由 AsmGeo 直接取自各零部件实例, 无需再按实例换边; 实际印出值由后处理 PDF 核对 (ApplyExtentReadings)。
        /// </summary>
        static DisplayDimension ExtentDim(ModelDoc2 d, View v, List<Seg> ls, Func<Seg, double> pos, Func<Seg, double> len, bool vertical,
                                          double sx, double sy, out double geoMm)
        {
            geoMm = double.NaN;
            var isLine = new Dictionary<Seg, bool>();
            Func<Seg, bool> straight = s =>
            {
                if (!isLine.TryGetValue(s, out bool ok))
                {
                    ok = true;
                    if (s.Ent is Edge e) try { var cv = (Curve)e.GetCurve(); ok = cv.IsLine() || cv.IsCircle(); } catch { }
                    isLine[s] = ok;
                }
                return ok;
            };
            Seg first = ls.OrderBy(pos).FirstOrDefault(straight), last = ls.OrderByDescending(pos).FirstOrDefault(straight);
            if (first == null || last == null) return null;
            double lo = pos(first), hi = pos(last);
            if (hi - lo <= 1e-4) return null;
            var A = ls.Where(s => Math.Abs(pos(s) - lo) < 1e-6 && straight(s)).OrderByDescending(len).Take(3).ToList();
            var B = ls.Where(s => Math.Abs(hi - pos(s)) < 1e-6 && straight(s)).OrderByDescending(len).Take(3).ToList();
            foreach (var a in A)
                foreach (var b in B)
                {
                    if (!Sel(d, v, a, false) || !Sel(d, v, b, true)) continue;
                    var dm = (DisplayDimension)(vertical ? d.AddVerticalDimension2(sx, sy, 0) : d.AddHorizontalDimension2(sx, sy, 0));
                    if (dm == null) continue;
                    geoMm = (pos(b) - pos(a)) / MM;
                    return dm;
                }
            d.ClearSelection2(true);
            return null;
        }

        static int TurnDims(ModelDoc2 d, View v, Dictionary<double, string> fits, List<double[]> cutLocal = null, List<double> only = null)
        {
            var g = Geo(v); var vm = new VMap(v);
            double[] ol = (double[])v.GetOutline();
            int n = 0;
            var hl = g.Where(s => !s.Circle && Math.Abs(s.Y1 - s.Y2) < 1e-7 && Math.Abs(s.X1 - s.X2) > 5e-4).ToList();
            var done = new HashSet<long>();
            var usedX = new List<double>();
            int row = 0;
            foreach (var top in hl.Where(s => s.Y1 > 1e-4).OrderByDescending(s => Math.Abs(s.X1 - s.X2)))
            {
                long key = (long)Math.Round(top.Y1 * 2e4);
                if (done.Contains(key)) continue;
                double xm = (top.X1 + top.X2) / 2;
                var bots = hl.Where(s => Math.Abs(s.Y1 + top.Y1) < 1e-6 && Math.Min(s.X1, s.X2) <= xm + 1e-6 && Math.Max(s.X1, s.X2) >= xm - 1e-6).ToList();
                if (bots.Count == 0) continue;
                double dia = top.Y1 * 2 / MM;
                if (only != null && only.Count > 0 && !only.Any(o => Math.Abs(o - dia) < 0.05)) { done.Add(key); continue; }
                double xl = xm + (row % 2 == 0 ? 0.004 : -0.004) * (row / 2 + 1) / vm.S;
                if (cutLocal != null)
                {
                    double lo = Math.Min(top.X1, top.X2), hi = Math.Max(top.X1, top.X2), mg = 0.006 / vm.S;
                    foreach (var c in cutLocal)
                        if (xl > c[0] - mg && xl < c[1] + mg)
                            xl = (xl - c[0] < c[1] - xl && c[0] - mg > lo) || c[1] + mg >= hi ? c[0] - mg : c[1] + mg;
                }
                double sx = vm.X(xl);
                double dir = xm >= 0 ? 1 : -1;
                for (int k = 0; k < 20 && usedX.Any(u => Math.Abs(u - sx) < 0.006); k++) sx += dir * 0.007;
                DisplayDimension dm = null;
                foreach (var bot in bots) { dm = DimV(d, v, top, bot, sx, vm.Y(0) + 0.002); if (dm != null) break; }
                if (dm == null) continue;
                done.Add(key); usedX.Add(sx);
                n++; row++;
                dm.SetText((int)swDimensionTextParts_e.swDimensionTextPrefix, "<MOD-DIAM>");
                string fit = Near(fits, dia);
                if (fit != null)
                {
                    try
                    {
                        DimensionTolerance tol = ((Dimension)dm.GetDimension2(0)).Tolerance;
                        tol.Type = (int)swTolType_e.swTolFIT;
                        if (char.IsUpper(fit[0])) tol.SetFitValues(fit, ""); else tol.SetFitValues("", fit);
                    }
                    catch { }
                }
            }
            var vl = g.Where(s => !s.Circle && Math.Abs(s.X1 - s.X2) < 1e-7 && Math.Max(s.Y1, s.Y2) - Math.Max(Math.Min(s.Y1, s.Y2), 0) >= 2e-3).ToList();
            var xs = vl.Select(s => s.X1).OrderBy(x => x).ToList();
            var uniq = new List<Seg>();
            foreach (double x in xs.Distinct())
            {
                if (uniq.Count > 0 && x - uniq[uniq.Count - 1].X1 < 3e-3) continue;
                uniq.Add(vl.Where(s => Math.Abs(s.X1 - x) < 1e-7).OrderByDescending(s => Math.Abs(s.Y1 - s.Y2)).First());
            }
            double yb = ol[1] - 0.010;
            for (int i = 0; i + 1 < uniq.Count; i++)
                if (DimH(d, v, uniq[i], uniq[i + 1], vm.X((uniq[i].X1 + uniq[i + 1].X1) / 2), yb - (i % 2) * 0.006) != null) n++;
            if (uniq.Count > 2 && DimH(d, v, uniq[0], uniq[uniq.Count - 1], vm.X((uniq[0].X1 + uniq[uniq.Count - 1].X1) / 2), yb - 0.016) != null) n++;
            return n;
        }

        /// <summary>孔圆心相对视图外形左下角的真实坐标 (mm): 由模型几何经 ModelToViewTransform 换算, 不受断开画法影响</summary>
        static double[] HoleXY(View v, Seg h, double lx0, double ly0, double[] curBox)
        {
            Edge e = h.Ent as Edge;
            if (e == null || curBox == null) return new[] { (h.Cx - lx0) / MM, (h.Cy - ly0) / MM };
            double[] cp = (double[])((Curve)e.GetCurve()).CircleParams;
            double[] c = ToSheet(v, cp[0] / MM, cp[1] / MM, cp[2] / MM);
            double sx0 = double.MaxValue, sy0 = double.MaxValue;
            for (int i = 0; i < 8; i++)
            {
                double[] q = ToSheet(v, curBox[(i & 1) == 0 ? 0 : 3], curBox[(i & 2) == 0 ? 1 : 4], curBox[(i & 4) == 0 ? 2 : 5]);
                sx0 = Math.Min(sx0, q[0]); sy0 = Math.Min(sy0, q[1]);
            }
            double sc = v.ScaleDecimal;
            return new[] { (c[0] - sx0) / sc / MM, (c[1] - sy0) / sc / MM };
        }

        static int Holes(ModelDoc2 d, DrawingDoc dd, View v, Dictionary<double, string> taps, Dictionary<double, string> fits, bool table, int phase, PartDrawingContext ctx)
        {
            var g = Geo(v).Where(s => s.Circle && IsHoleEdge(s.Ent)).ToList();
            if (g.Count == 0) return 0;
            var vm = new VMap(v);
            double[] ol = (double[])v.GetOutline();
            var all = Geo(v).Where(s => !s.Circle).ToList();
            double lx0 = all.Count > 0 ? all.Min(s => Math.Min(s.X1, s.X2)) : g.Min(s => s.Cx - s.R);
            double ly0 = all.Count > 0 ? all.Min(s => Math.Min(s.Y1, s.Y2)) : g.Min(s => s.Cy - s.R);
            var holes = new List<Seg>();
            foreach (var c in g.OrderByDescending(s => s.R))
                if (!holes.Any(h => Math.Abs(h.Cx - c.Cx) < 1e-5 && Math.Abs(h.Cy - c.Cy) < 1e-5)) holes.Add(c);
            var groups = holes.GroupBy(h => Math.Round(h.R * 2 / MM, 1)).OrderByDescending(k => k.Key).ToList();
            int n = 0; char tag = 'A';
            var rows = new List<string[]>();
            bool useTable = table && holes.Count > 4;
            if ((phase == 0) == useTable) return 0;
            if (phase == 1) { dd.ActivateView(((View)dd.GetFirstView()).Name); d.ClearSelection2(true); }
            foreach (var grp in groups)
            {
                double dia = grp.Key;
                var first = grp.OrderBy(h => h.Cy).ThenBy(h => h.Cx).First();
                string tap = Near(taps, dia), fit = Near(fits, dia);
                string lbl = tap != null ? tap.Split(' ')[0] : "φ" + dia.ToString("0.#");
                string depth = tap != null && tap.Contains(" ") ? " " + tap.Substring(tap.IndexOf(' ') + 1) : "";
                if (!useTable) try
                {
                    d.ClearSelection2(true);
                    if (v.SelectEntity(first.Ent, false))
                    {
                        double ang = 0.785;
                        DisplayDimension dm = (DisplayDimension)d.AddDiameterDimension2(vm.X(first.Cx) + (first.R * vm.S + 0.008) * Math.Cos(ang),
                                                                                       vm.Y(first.Cy) + (first.R * vm.S + 0.008) * Math.Sin(ang), 0);
                        if (dm != null)
                        {
                            n++;
                            string pre = grp.Count() > 1 ? grp.Count() + "×" : "";
                            if (tap != null) { dm.ShowDimensionValue = false; dm.SetText((int)swDimensionTextParts_e.swDimensionTextPrefix, pre + lbl + depth); }
                            else
                            {
                                dm.SetText((int)swDimensionTextParts_e.swDimensionTextPrefix, pre + "<MOD-DIAM>");
                                if (fit != null)
                                {
                                    try
                                    {
                                        DimensionTolerance tol = ((Dimension)dm.GetDimension2(0)).Tolerance;
                                        tol.Type = (int)swTolType_e.swTolFIT; tol.SetFitValues(fit, "");
                                    }
                                    catch { }
                                }
                            }
                        }
                    }
                }
                catch { }
                if (!useTable) continue;
                int k = 1;
                foreach (var h in grp.OrderBy(q => Math.Round(q.Cy, 4)).ThenBy(q => q.Cx))
                {
                    string t = tag.ToString() + k++;
                    double[] hxy = HoleXY(v, h, lx0, ly0, ctx.CurBox);
                    rows.Add(new[] { t, hxy[0].ToString("0.0"), hxy[1].ToString("0.0"),
                                     lbl + (fit != null && tap == null ? fit : "") + depth });
                    Note(d, t, vm.X(h.Cx) + h.R * vm.S * 0.7 + 0.0005, vm.Y(h.Cy) - h.R * vm.S * 0.7 - 0.0003, 0.0018);
                    n++;
                }
                tag++;
            }
            if (rows.Count > 44) Sw.Log("   ! 孔坐标表超过 44 行, 已截断 (" + rows.Count + ")");
            if (holes.Count <= 4) n += HolePos(d, v, holes, all, ol);
            if (useTable && rows.Count > 0)
            {
                int nr = Math.Min(rows.Count, 44);
                TableAnnotation ta = dd.InsertTableAnnotation2(false, ctx.TabX, ctx.TabY, 1, "", nr + 1, 4);
                if (ta != null)
                {
                    ta.set_Text(0, 0, "孔"); ta.set_Text(0, 1, "X"); ta.set_Text(0, 2, "Y"); ta.set_Text(0, 3, "规格");
                    for (int i = 0; i < nr; i++) for (int j = 0; j < 4; j++) ta.set_Text(i + 1, j, rows[i][j]);
                    try
                    {
                        TextFormat tf = ta.GetTextFormat(); tf.CharHeight = 0.0022; ta.SetTextFormat(false, tf);
                        ta.SetColumnWidth(0, 0.010, 0); ta.SetColumnWidth(1, 0.020, 0); ta.SetColumnWidth(2, 0.020, 0); ta.SetColumnWidth(3, 0.046, 0);
                        for (int i = 0; i <= nr; i++) ta.SetRowHeight(i, 0.0042, 0);
                    }
                    catch { }
                }
                Note(d, "孔坐标基准 O: 视图外形左下角", vm.X(lx0), vm.Y(ly0) - 0.004, 0.0022);
            }
            return n + (table ? rows.Count : 0);
        }

        /// <summary>DXF: 选取法向与 _DXF 一致的最大平面, 1:1 导出轮廓 (激光切割/折弯展开)</summary>
        static void Dxf(ModelDoc2 m, string path, string normal)
        {
            Sw.Activate(m);
            Face2 best = null; double ba = 0;
            foreach (Body2 bo in Geom.Solids(m))
                foreach (object fo in (object[])bo.GetFaces() ?? new object[0])
                {
                    Face2 f = (Face2)fo;
                    Surface su = (Surface)f.GetSurface();
                    if (!su.IsPlane()) continue;
                    double[] pp = (double[])su.PlaneParams;
                    double c = normal == "X" ? Math.Abs(pp[0]) : normal == "Y" ? Math.Abs(pp[1]) : Math.Abs(pp[2]);
                    if (c < 0.999) continue;
                    double a = f.GetArea();
                    if (a > ba) { ba = a; best = f; }
                }
            if (best == null) throw new IOException("DXF 无合适平面: " + path);
            m.ClearSelection2(true);
            ((Entity)best).Select4(false, null);
            string dir = Path.Combine(DxfRoot, RelDir(path));
            Directory.CreateDirectory(dir);
            string f2 = Path.Combine(dir, Path.GetFileNameWithoutExtension(path) + ".dxf");
            bool ok = ((PartDoc)m).ExportToDWG2(f2, path, (int)swExportToDWG_e.swExportToDWG_ExportSelectedFacesOrLoops, true, null, false, false, 0, null);
            if (!ok) throw new IOException("DXF 导出失败: " + f2);
            nDxf++;
        }

        static string HoleFace(ModelDoc2 m, double[] box)
        {
            var cnt = new Dictionary<string, int>();
            foreach (string k in new[] { "Z+", "Y+", "X+", "Z-", "Y-", "X-" }) cnt[k] = 0;
            foreach (Body2 bo in Geom.Solids(m))
                foreach (object eo in (object[])bo.GetEdges() ?? new object[0])
                {
                    Edge e = (Edge)eo;
                    if (e.GetStartVertex() != null) continue;
                    Curve c = (Curve)e.GetCurve();
                    if (!c.IsCircle()) continue;
                    double[] cp = (double[])c.CircleParams;
                    int a = Math.Abs(cp[3]) > 0.999 ? 0 : Math.Abs(cp[4]) > 0.999 ? 1 : Math.Abs(cp[5]) > 0.999 ? 2 : -1;
                    if (a < 0) continue;
                    double mid = (box[a] + box[a + 3]) / 2 * MM;
                    cnt["XYZ"[a] + (cp[a] >= mid ? "+" : "-")]++;
                }
            var best = cnt.OrderByDescending(q => q.Value).First();
            return best.Value > 0 ? best.Key : "";
        }

        static List<double[]> BreakSpans(ModelDoc2 m, int a, double[] box, double sec)
        {
            var pos = new List<double>();
            foreach (Body2 bo in Geom.Solids(m))
                foreach (object eo in (object[])bo.GetEdges() ?? new object[0])
                {
                    Edge e = (Edge)eo;
                    Curve c = (Curve)e.GetCurve();
                    if (c.IsCircle())
                    {
                        double[] cp = (double[])c.CircleParams;
                        double ctr = cp[a] / MM, r = cp[6] / MM;
                        if (Math.Abs(cp[3 + a]) > 0.999) pos.Add(ctr);
                        else { pos.Add(ctr - r); pos.Add(ctr + r); }
                    }
                    Vertex v0 = (Vertex)e.GetStartVertex(), v1 = (Vertex)e.GetEndVertex();
                    foreach (Vertex vx in new[] { v0, v1 }) if (vx != null) pos.Add(((double[])vx.GetPoint())[a] / MM);
                }
            pos.Add(box[a]); pos.Add(box[a + 3]);
            var ps = pos.Select(q => Math.Round(q, 1)).Distinct().OrderBy(q => q).ToList();
            var cuts = new List<double[]>();
            double keep = Math.Max(sec, 40), need = Math.Max(4 * sec, 150);
            for (int i = 0; i + 1 < ps.Count; i++)
                if (ps[i + 1] - ps[i] > need && ps[i + 1] - ps[i] - 2 * keep >= 2 * sec)
                    cuts.Add(new[] { ps[i] + keep, ps[i + 1] - keep });
            return cuts;
        }

        static void ApplyBreaks(ModelDoc2 d, DrawingDoc dd, View v, List<double[]> cuts, int a, double[] box)
        {
            double[] ps = (double[])v.Position;
            double[] mid = { (box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2 };
            foreach (var c in cuts)
            {
                double[] p1 = (double[])mid.Clone(), p2 = (double[])mid.Clone();
                p1[a] = c[0]; p2[a] = c[1];
                double q1 = ToSheet(v, p1[0], p1[1], p1[2])[0] - ps[0], q2 = ToSheet(v, p2[0], p2[1], p2[2])[0] - ps[0];
                v.InsertBreak2((int)swBreakLineOrientation_e.swBreakLineVertical, Math.Min(q1, q2), Math.Max(q1, q2), (int)swBreakLineStyle_e.swBreakLine_ZigZag, 1);
            }
            d.ClearSelection2(true);
            d.Extension.SelectByID2(v.Name, "DRAWINGVIEW", 0, 0, 0, false, 0, null, 0);
            dd.BreakView();
            d.ForceRebuild3(false);
        }

        static int HoleCount(ModelDoc2 m, string view)
        {
            int a = view == "*前视" || view == "*后视" ? 2 : view == "*上视" || view == "*下视" ? 1 : 0;
            var set = new HashSet<string>();
            foreach (Body2 bo in Geom.Solids(m))
                foreach (object eo in (object[])bo.GetEdges() ?? new object[0])
                {
                    Edge e = (Edge)eo;
                    if (e.GetStartVertex() != null) continue;
                    Curve c = (Curve)e.GetCurve();
                    if (!c.IsCircle()) continue;
                    double[] cp = (double[])c.CircleParams;
                    if (Math.Abs(cp[3 + a]) < 0.999 || !IsHoleEdge(e)) continue;
                    int u = (a + 1) % 3, w = (a + 2) % 3;
                    set.Add(Math.Round(cp[u] * 1e4) + "," + Math.Round(cp[w] * 1e4));
                }
            return set.Count;
        }

        static int HolePos(ModelDoc2 d, View v, List<Seg> holes, List<Seg> lines, double[] ol)
        {
            var usedH = new List<double[]>(); var usedV = new List<double[]>();
            int n = 0;
            var vl = lines.Where(s => Math.Abs(s.X1 - s.X2) < 1e-7 && Math.Abs(s.Y1 - s.Y2) > 1e-4).ToList();
            var hl = lines.Where(s => Math.Abs(s.Y1 - s.Y2) < 1e-7 && Math.Abs(s.X1 - s.X2) > 1e-4).ToList();
            var vm = new VMap(v);
            if (vl.Count > 0)
            {
                Seg prev = vl.OrderBy(s => s.X1).ThenByDescending(s => Math.Abs(s.Y1 - s.Y2)).First();
                double px = prev.X1;
                foreach (var h in holes.OrderBy(q => q.Cx))
                {
                    if (Math.Abs(h.Cx - px) < 5e-4) continue;
                    double yy = Math.Abs(h.Cx - px) * vm.S < 0.010 && (n % 2 == 1) ? ol[1] - 0.018 : ol[1] - 0.006;
                    double a0 = vm.X(Math.Min(px, h.Cx)), a1 = vm.X(Math.Max(px, h.Cx));
                    while (usedH.Any(u => Math.Abs(u[0] - yy) < 0.004 && u[1] < a1 && u[2] > a0)) yy -= 0.010;
                    if (DimH(d, v, prev, h, vm.X((px + h.Cx) / 2), yy) != null) { n++; usedH.Add(new[] { yy, a0, a1 }); }
                    prev = h; px = h.Cx;
                }
            }
            if (hl.Count > 0)
            {
                Seg prev = hl.OrderBy(s => s.Y1).ThenByDescending(s => Math.Abs(s.X1 - s.X2)).First();
                double py = prev.Y1;
                foreach (var h in holes.OrderBy(q => q.Cy))
                {
                    if (Math.Abs(h.Cy - py) < 5e-4) continue;
                    double xx = Math.Abs(h.Cy - py) * vm.S < 0.010 && (n % 2 == 1) ? ol[2] + 0.016 : ol[2] + 0.006;
                    double b0 = vm.Y(Math.Min(py, h.Cy)), b1 = vm.Y(Math.Max(py, h.Cy));
                    while (usedV.Any(u => Math.Abs(u[0] - xx) < 0.004 && u[1] < b1 && u[2] > b0)) xx += 0.010;
                    if (DimV(d, v, prev, h, xx, vm.Y((py + h.Cy) / 2)) != null) { n++; usedV.Add(new[] { xx, b0, b1 }); }
                    prev = h; py = h.Cy;
                }
            }
            return n;
        }
    }
}
