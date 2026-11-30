using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    /// <summary>
    /// 工程图自动生成入口 (GB 模板, 第一角投影):
    ///   - 几何提取与选边: DrawingGeometry.cs (零件图用 GetPolylines7, 装配图用 AsmGeo 可见边)
    ///   - 零件图与 DXF:   PartDrawingEngine.cs
    ///   - 装配图与明细表: AsmDrawingEngine.cs
    ///   - 图纸目录与读数: DrawingIndex.cs (index.json 单真源 + 图纸目录.md)
    ///   - 诊断探针:       DrawingDiagnostics.cs (cad dump / cad probe-asm)
    /// </summary>
    public static partial class Drw
    {
        static string DrwRoot { get { return Run.Drawings; } }
        static string DxfRoot { get { return Run.Dxf; } }

        // GB/T 14690 优先比例 + 允许比例 (1:1.5, 1:2.5, 1:3, 1:4, 1:6 及其 ×10ⁿ)
        static readonly double[] SCALES = { 0.2, 0.25, 0.4, 0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 10, 15, 20, 25, 30, 40, 50 };   // <1 为放大比例 (0.5 = 2:1)
        const double MM = Sw.MM;

        /// <summary>比例文字: 1:n 或 n:1</summary>
        static string ScaleText(double n) { return n >= 1 ? "1:" + n : (1 / n).ToString("0.#") + ":1"; }

        /// <summary>零件图技术要求末条 (设计项目的通用技术条件), null = 不加</summary>
        public static string PartGeneralNote { get { return RunContext.Current.PartGeneralNote; } set { RunContext.Current.PartGeneralNote = value; } }
        /// <summary>装配图技术要求 (多行, 不含标题 "技术要求")</summary>
        public static string AsmNotes { get { return RunContext.Current.AsmNotes; } set { RunContext.Current.AsmNotes = value; } }
        /// <summary>强制用 A0 出图的装配体 (如整机总装)</summary>
        public static HashSet<string> ForceA0 { get { return RunContext.Current.ForceA0; } }
        /// <summary>明细表只列顶层的装配体 (强制 A0 的总装也是顶层明细)</summary>
        public static HashSet<string> TopLevelBom { get { return RunContext.Current.TopLevelBom; } }

        public const string NeedsDims = "待补尺寸";
        /// <summary>取视图几何的超时 (s): 正常最大的视图 (微波实验炉总装) 也只要几秒, 超过即视为挂起</summary>
        const int GEO_TIMEOUT_S = 300;
        /// <summary>专用实例因挂起被结束 (或崩溃) 后, 同一张图重启实例重画的次数上限</summary>
        const int LOST_RETRIES = 2;
        static int nOk { get { return RunContext.Current.DrawingOk; } set { RunContext.Current.DrawingOk = value; } }
        static int nFail { get { return RunContext.Current.DrawingFail; } set { RunContext.Current.DrawingFail = value; } }
        static int nDxf { get { return RunContext.Current.DrawingDxf; } set { RunContext.Current.DrawingDxf = value; } }
        /// <summary>最近一次 All() 的失败张数</summary>
        public static int Failed { get { return RunContext.Current.DrawingFailed; } set { RunContext.Current.DrawingFailed = value; } }

        /// <summary>清空出图状态与设计项目的出图设置 (每次运行开始时由 Pipeline 调用)</summary>
        public static void Reset()
        {
            Index.Clear(); nOk = nFail = nDxf = 0; Failed = 0;
            ForceA0.Clear(); TopLevelBom.Clear(); PartGeneralNote = null; AsmNotes = RunContext.DefaultAsmNotes;
        }

        /// <summary>
        /// 各图幅空白图纸 (只有 GB 图框与标题栏) 导出到 drawings/_formats/format_A3.pdf 等,
        /// 供 python/audit_drawings.py 区分"图纸格式"与"内容" (同图幅只有一张图时, 统计法无法识别格式元素)。
        /// </summary>
        public static void FormatSheets()
        {
            string dir = Path.Combine(DrwRoot, "_formats");
            Directory.CreateDirectory(dir);
            foreach (string size in new[] { "a3", "a2", "a0" })
            {
                ModelDoc2 d;
                NewDrawing(size, out d);
                try { SaveExport(d, Path.Combine(dir, "format_" + size.ToUpper() + ".pdf")); }
                finally { Sw.App.CloseDoc(d.GetTitle()); }
            }
        }

        /// <summary>重新打开已保存的工程图并导出 PDF (大装配体视图后台生成, 新建后立即导出会得到空视图)</summary>
        public static void Pdf(string drwPath, string ext = ".pdf")
        {
            ModelDoc2 d = Sw.Open(drwPath);
            try
            {
                d.ForceRebuild3(false);
                SaveExport(d, Path.ChangeExtension(drwPath, ext));
                Sw.Log(ext.ToUpper() + " OK " + Path.GetFileName(drwPath));
            }
            finally { Sw.App.CloseDoc(d.GetTitle()); }
        }

        static void SaveAndPdf(ModelDoc2 drawing, string path)
        {
            Sw.Save(drawing, path);
            var saved = (ModelDoc2)Sw.App.GetOpenDocumentByName(path);
            if (saved != null) Sw.Close(saved);
            Pdf(path);
        }

        static void SaveExport(ModelDoc2 d, string path)
        {
            int errors = 0, warnings = 0;
            bool ok = d.Extension.SaveAs(path, 0, (int)swSaveAsOptions_e.swSaveAsOptions_Silent, null, ref errors, ref warnings);
            if (!ok || errors != 0)
                throw new IOException("工程图导出失败 err=" + errors + " warn=" + warnings + ": " + path);
        }

        /// <summary>
        /// 出图: 本次运行已建零件中 _DRW 非空者出零件图 (filter 按路径片段筛选, "asm" = 只出装配图);
        /// assemblies 为要出装配图的装配体路径 (按给定顺序)。
        /// </summary>
        public static void All(string filter, IEnumerable<string> assemblies)
        {
            Sw.Head("工程图");
            Directory.CreateDirectory(DrwRoot); Directory.CreateDirectory(DxfRoot);
            var paths = Cat.Reg.Values.Where(p => p.EndsWith(".SLDPRT", StringComparison.OrdinalIgnoreCase) && File.Exists(p))
                                      .Distinct(StringComparer.OrdinalIgnoreCase).OrderBy(p => p).ToList();
            foreach (string path in paths)
            {
                bool asmOnly = filter != null && (filter == "asm" || filter.StartsWith("asm:"));
                if (asmOnly) break;
                if (filter != null && !filter.Split(',').Any(fl => path.Contains(fl))) continue;
                if (path.Contains(@"\00_标准件\") || path.Contains(@"\00_外购件\") || path.Contains(@"\管段\")) continue;
                bool dxfDone = false;
                for (int attempt = 1; ; attempt++)
                {
                    if (Sw.Lost) Sw.Reconnect();
                    Sw.CloseAll();
                    Sw.Recycle(5.0);
                    ModelDoc2 m = null;
                    try
                    {
                        m = Sw.Open(path);
                        string type = Sw.GetProp(m, "_DRW");
                        if (type == "" || type == "none") { Sw.Close(m); break; }
                        // DXF 须在出图前导出 (PartDrawing 结束时关闭零件); 重画时已导出的不再导出
                        string dxf = Sw.GetProp(m, "_DXF");
                        if (dxf != "" && !dxfDone) { Dxf(m, path, dxf); dxfDone = true; }
                        PartDrawing(m, path, type);
                        nOk++;
                        WriteIndex();                    // 每张图后更新目录: 中途中断也不丢失已出图记录
                    }
                    catch (Exception e)
                    {
                        RuntimeEvents.Record("PartDrawing", "failed", path, e, attempt, Sw.Lost && attempt <= LOST_RETRIES ? "restart_and_redraw" : null);
                        // 专用实例被超时看守结束 (或崩溃): 重启后整张重画
                        if (Sw.Lost && attempt <= LOST_RETRIES) { Sw.Log("!! " + Path.GetFileName(path) + ": " + e.Message + " → 重启专用实例后重画 (第 " + attempt + " 次)"); continue; }
                        nFail++; Sw.Log("!! 出图失败 " + Path.GetFileName(path) + ": " + e.Message);
                    }
                    break;
                }
            }
            if (filter == null || filter == "asm" || filter.StartsWith("asm:"))
                foreach (string ap in assemblies ?? new string[0])
                {
                    if (filter != null && filter.StartsWith("asm:") && !ap.Contains(filter.Substring(4))) continue;   // asm:M03
                    if (Sw.Lost) Sw.Reconnect();
                    Sw.CloseAll();
                    Sw.Recycle(ForceA0.Contains(ap) ? 2.5 : 5.0);   // 大图前尽量从干净的实例开始
                    // 大装配图保存偶发 err=1 (CFC 与微波实验炉实测, 同一张图下次即正常) → 关闭专用实例中的全部文档 (含未保存的这张图) 后整张重画一次。
                    // 专用实例被超时看守结束 (或崩溃) 时重启后重画, 另计次数 (至多 LOST_RETRIES 次), 不占上述重画
                    for (int attempt = 1, lost = 0; attempt <= 2; attempt++)
                    {
                        if (Sw.Lost) Sw.Reconnect();          // 重画次数用尽后的保存失败重画同样要先有实例
                        try { AsmDrawing(ap); nOk++; WriteIndex(); break; }
                        catch (Exception e)
                        {
                            RuntimeEvents.Record("AsmDrawing", "failed", ap, e, attempt, Sw.Lost && lost < LOST_RETRIES ? "restart_and_redraw" : attempt < 2 ? "redraw" : null);
                            Sw.Log("!! 装配图失败 " + Path.GetFileName(ap) + " (第 " + attempt + " 次): " + e.Message);
                            if (Sw.Lost && lost++ < LOST_RETRIES) { Sw.Log("   重启专用实例后重画"); attempt--; continue; }
                            try { Sw.App.CloseAllDocuments(true); } catch { }
                            if (attempt == 2) nFail++;
                        }
                    }
                }
            Sw.CloseAll();
            WriteIndex();
            Sw.Log(string.Format("工程图完成: 成功 {0} / 失败 {1}; DXF {2}", nOk, nFail, nDxf));
            Failed = nFail;
        }

        // ===================================================================================== 模板与通用辅助
        static string Tpl(string size) { return Path.Combine(Sw.TplDir, "gb_" + size + ".drwdot"); }

        /// <summary>图纸比例 1:n (保持模板图幅与第一视角; Sheet.SetScale 实测不生效)</summary>
        static void SheetScale(DrawingDoc dd, double n)
        {
            Sheet sh = (Sheet)dd.GetCurrentSheet();
            double[] p = (double[])sh.GetProperties2();
            // 模板内记录的图纸格式路径是模板作者机器上的 (v:\updated cs\...); A0 时 SetupSheet5 因此失败 → 改用本机 sheetformat 目录中的同名文件
            string fmt = sh.GetTemplateName();
            double s1n = n >= 1 ? 1 : 1 / n, s2n = n >= 1 ? n : 1;      // 放大比例按 n:1 写入
            bool ok = dd.SetupSheet5(sh.GetName(), (int)p[0], (int)p[1], s1n, s2n, true, fmt, p[5], p[6], "默认", false);
            if (!ok && !File.Exists(fmt))
            {
                string exe = Sw.App.GetExecutablePath();
                string alt = Path.Combine(exe, @"lang\chinese-simplified\sheetformat", Path.GetFileName(fmt));
                if (!File.Exists(alt)) alt = Path.Combine(Path.GetDirectoryName(exe), @"lang\chinese-simplified\sheetformat", Path.GetFileName(fmt));
                if (File.Exists(alt)) ok = dd.SetupSheet5(sh.GetName(), (int)p[0], (int)p[1], s1n, s2n, true, alt, p[5], p[6], "默认", false);
            }
            double[] q = (double[])sh.GetProperties2();
            double actual = q[3] / q[2];
            if (!double.IsFinite(actual) || Math.Abs(actual - n) > 1e-6)
                throw new IOException(string.Format("图纸比例未生效: 实际 {0}, 期望 {1} (SetupSheet5={2})", ScaleText(actual), ScaleText(n), ok));
        }

        static DrawingDoc NewDrawing(string size, out ModelDoc2 d)
        {
            int ps = size == "a3" ? (int)swDwgPaperSizes_e.swDwgPaperA3size : size == "a2" ? (int)swDwgPaperSizes_e.swDwgPaperA2size
                   : size == "a1" ? (int)swDwgPaperSizes_e.swDwgPaperA1size : (int)swDwgPaperSizes_e.swDwgPaperA0size;
            double[] wh = size == "a3" ? new[] { 0.42, 0.297 } : size == "a2" ? new[] { 0.594, 0.42 } : size == "a1" ? new[] { 0.841, 0.594 } : new[] { 1.189, 0.841 };
            d = (ModelDoc2)Sw.App.NewDocument(Tpl(size), ps, wh[0], wh[1]);
            if (d == null) throw new Exception("新建工程图失败 " + size);
            // GB A0/A1 模板显示基准轴/原点/参考点, 统一关闭 (其质量单位为 g: 明细表与标题栏质量改用零件属性 "质量", 不受影响)
            var ext = d.Extension;
            foreach (var t in new[] { swUserPreferenceToggle_e.swDisplayAxes, swUserPreferenceToggle_e.swDisplayOrigins,
                                      swUserPreferenceToggle_e.swDisplayReferencePoints, swUserPreferenceToggle_e.swDisplayReferencePoints2 })
                ext.SetUserPreferenceToggle((int)t, 0, false);
            return (DrawingDoc)d;
        }

        /// <summary>"名称|值;名称|值" -> 有序行</summary>
        internal static List<string[]> ParseTable(string s)
        {
            var r = new List<string[]>();
            if (string.IsNullOrWhiteSpace(s)) return r;
            foreach (string row in s.Split(';'))
            {
                int i = row.IndexOf('|');
                if (i > 0) r.Add(new[] { row.Substring(0, i).Trim(), row.Substring(i + 1).Trim() });
            }
            return r;
        }

        /// <summary>"16;31" -> 直径集合 (mm)</summary>
        internal static List<double> ParseDias(string s)
        {
            var r = new List<double>();
            foreach (string t in (s ?? "").Split(';'))
            {
                double v;
                if (double.TryParse(t.Trim(), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out v)) r.Add(v);
            }
            return r;
        }

        internal static Dictionary<double, string> ParseMap(string s)
        {
            var r = new Dictionary<double, string>();
            if (string.IsNullOrEmpty(s)) return r;
            foreach (string t in s.Split(';'))
            {
                int i = t.IndexOf(':');
                if (i > 0)
                {
                    double dv;
                    if (double.TryParse(t.Substring(0, i), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out dv))
                        r[dv] = t.Substring(i + 1);
                }
            }
            return r;
        }

        static string Near(Dictionary<double, string> m, double d)
        {
            foreach (var kv in m) if (Math.Abs(kv.Key - d) < 0.05) return kv.Value;
            return null;
        }

        static void Note(ModelDoc2 d, string text, double x, double y, double h = 0.0035)
        {
            Note n = (Note)d.InsertNote(text);
            if (n == null) return;
            Annotation an = (Annotation)n.GetAnnotation();
            an.SetPosition2(x, y, 0);
            try
            {
                TextFormat tf = (TextFormat)an.GetTextFormat(0);
                tf.CharHeight = h;
                an.SetTextFormat(0, false, tf);
            }
            catch { }
        }

        static string RelDir(string path)
        {
            string full = Path.GetFullPath(path), root = Path.GetFullPath(Run.Models);
            if (!full.StartsWith(root, StringComparison.OrdinalIgnoreCase)) return "";
            return Path.GetDirectoryName(full.Substring(root.Length).TrimStart('\\'));
        }

        static IEnumerable<string> Wrap(string s, int n)
        {
            var r = new List<string>();
            while (s.Length > n) { r.Add(s.Substring(0, n)); s = "   " + s.Substring(n); }
            r.Add(s);
            return r;
        }
    }
}
