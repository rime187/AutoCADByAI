using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using SolidWorks.Interop.sldworks;

namespace CadKernel
{
    /// <summary>强类型图纸目录条目, 序列化为 drawings/index.json (供 merge_drawings.py、audit_drawings.py 与 Baseline 共用)</summary>
    public sealed class DrawingRecord
    {
        public string Code { get; set; }
        public string Name { get; set; }
        public string Size { get; set; }
        public string Scale { get; set; }
        public string File { get; set; }
        public string Pdf { get; set; }
        public string Remark { get; set; }
        public string Kind { get; set; }
        public int? Dims { get; set; }
        public int? Holes { get; set; }
        public int? Balloons { get; set; }
        public List<double> Extents { get; set; }
        public List<double?[]> ExtentMarks { get; set; }

        public static DrawingRecord Create(string code, string name, string size, string scale, string file,
            string remark, int? dims, int? holes, int? balloons, List<double> extents, List<double?[]> extentMarks)
        {
            string normalized = (file ?? "").Replace('\\', '/');
            return new DrawingRecord
            {
                Code = code ?? "",
                Name = name ?? "",
                Size = size ?? "",
                Scale = scale ?? "",
                File = normalized,
                Pdf = Path.ChangeExtension(normalized, ".pdf").Replace('\\', '/'),
                Remark = remark ?? "",
                Kind = normalized.StartsWith("装配图", StringComparison.Ordinal) ? "assembly" : "part",
                Dims = dims,
                Holes = holes,
                Balloons = balloons,
                Extents = extents,
                ExtentMarks = extentMarks,
            };
        }
    }

    public static partial class Drw
    {
        /// <summary>一个外形尺寸: 尺寸对象与应有值 (按视图几何, mm)。存盘前取其文字位置写入图纸目录, 后处理在 PDF 上按位置读出标注值核对</summary>
        sealed class ExtentMark { public DisplayDimension Dm; public double Geo; }

        static List<DrawingRecord> Index { get { return RunContext.Current.DrawingIndex; } }

        static readonly JsonSerializerOptions IndexJsonOptions = new JsonSerializerOptions
        {
            WriteIndented = true,
            PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
            Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
            ReadCommentHandling = JsonCommentHandling.Skip,
            AllowTrailingCommas = true,
        };

        /// <summary>存盘前取各外形尺寸文字在图纸上的位置 (mm, 原点左下) 与应有值; 位置读不出时 x、y 记 null</summary>
        static List<double?[]> BuildMarks(List<ExtentMark> marks)
        {
            var rows = new List<double?[]>();
            foreach (var m in marks)
            {
                double[] p = null;
                try { p = (double[])((Annotation)m.Dm.GetAnnotation()).GetPosition(); } catch (Exception e) { Sw.Log("   外形尺寸位置读不出: " + e.Message); }
                rows.Add(p == null
                    ? new double?[] { null, null, Round3(m.Geo) }
                    : new double?[] { Round3(p[0] / MM), Round3(p[1] / MM), Round3(m.Geo) });
            }
            return rows;
        }

        static double? Round3(double x) { return double.IsNaN(x) ? (double?)null : Math.Round(x, 3); }

        static string MarksCol(List<ExtentMark> marks)
        {
            var rows = BuildMarks(marks).Select(r => new[] { r[0] ?? double.NaN, r[1] ?? double.NaN, r[2] ?? double.NaN });
            return MarksJson(rows);
        }

        /// <summary>[[x,y,应有值],…] (mm) → JSON 文本; NaN 写作 null</summary>
        internal static string MarksJson(IEnumerable<double[]> rows)
        {
            var ci = CultureInfo.InvariantCulture;
            Func<double, string> f = x => double.IsNaN(x) ? "null" : Math.Round(x, 3).ToString("0.###", ci);
            return "[" + string.Join(",", rows.Select(r => "[" + string.Join(",", r.Select(f)) + "]")) + "]";
        }

        /// <summary>图纸目录列 → [[x,y,应有值],…] (null 保留); 空或无法解析为 null</summary>
        internal static List<double?[]> ParseMarks(string col)
        {
            if (string.IsNullOrWhiteSpace(col)) return null;
            try { return JsonSerializer.Deserialize<List<double?[]>>(col); } catch { return null; }
        }

        /// <summary>外形尺寸读数 (mm) → 图纸目录列: 保留 2 位、升序的 JSON 数组文本, 如 "[174.1,480,900]"; 没有外形尺寸为 "[]"</summary>
        internal static string ExtentsCol(IEnumerable<double> mm)
        {
            return "[" + string.Join(",", mm.Select(x => Math.Round(x, 2)).OrderBy(x => x)
                                              .Select(x => x.ToString("0.##", CultureInfo.InvariantCulture))) + "]";
        }

        /// <summary>图纸目录列 → 外形尺寸读数; 空或无法解析为 null</summary>
        internal static List<double> ParseExtents(string col)
        {
            if (string.IsNullOrWhiteSpace(col)) return null;
            try { return JsonSerializer.Deserialize<List<double>>(col); } catch { return null; }
        }

        /// <summary>
        /// 后处理: 把 python/audit_drawings.py 在 PDF 上按位置读出的外形尺寸标注值写入图纸目录 (外形尺寸读数, 供回归基准比对),
        /// 并与应有值 (视图几何) 核对: 相差超过显示精度的一半 (+0.02 mm) 即不符。
        /// </summary>
        public static int ApplyExtentReadings(string auditJson, out int unread, out List<string> wrong)
        {
            var byPdf = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
            using (var doc = JsonDocument.Parse(File.ReadAllText(auditJson)))
                if (doc.RootElement.TryGetProperty("extents", out JsonElement ex))
                    foreach (var e in ex.EnumerateArray()) byPdf[e.GetProperty("file").GetString()] = e.Clone();
            int total = 0, un = 0;
            var bad = new List<string>();
            WriteIndex(all =>
            {
                foreach (var r in all.Values)
                {
                    if (r.ExtentMarks == null) continue;
                    var vals = new List<double>();
                    string pdf = string.IsNullOrEmpty(r.Pdf) ? Path.ChangeExtension(r.File, ".pdf").Replace('\\', '/') : r.Pdf.Replace('\\', '/');
                    JsonElement[] reads = byPdf.TryGetValue(pdf, out JsonElement e)
                        ? e.GetProperty("marks").EnumerateArray().ToArray() : new JsonElement[0];
                    for (int i = 0; i < r.ExtentMarks.Count; i++)
                    {
                        total++;
                        double geo = r.ExtentMarks[i].Length >= 3 ? (r.ExtentMarks[i][2] ?? double.NaN) : double.NaN;
                        JsonElement q = i < reads.Length ? reads[i] : default;
                        if (q.ValueKind != JsonValueKind.Object || q.GetProperty("read").ValueKind != JsonValueKind.Number) { un++; continue; }
                        double v = q.GetProperty("read").GetDouble(), tol = q.GetProperty("tol").GetDouble();
                        vals.Add(v);
                        if (!(Math.Abs(v - geo) <= tol))
                            bad.Add(string.Format(CultureInfo.InvariantCulture, "{0} 标注 {1}, 应为 {2:0.##}", Path.GetFileName(r.File), q.GetProperty("text").GetString(), geo));
                    }
                    r.Extents = vals.Select(x => Math.Round(x, 2)).OrderBy(x => x).ToList();
                }
            });
            unread = un; wrong = bad;
            return total;
        }

        /// <summary>
        /// 图纸目录持久化: 以 drawings/index.json 为唯一机读真源 (续跑旧运行目录时单向兼容读取遗留 index.tsv),
        /// 与本次内存新增条目按文件合并后写出 index.json 与 图纸目录.md。
        /// </summary>
        internal static void WriteIndex(Action<Dictionary<string, DrawingRecord>> edit = null)
        {
            WriteIndexTo(DrwRoot, Index, edit);
        }

        internal static void WriteIndexTo(string drwRoot, IEnumerable<DrawingRecord> additions, Action<Dictionary<string, DrawingRecord>> edit = null)
        {
            Directory.CreateDirectory(drwRoot);
            var all = LoadExistingIndex(drwRoot);
            foreach (var r in additions ?? Enumerable.Empty<DrawingRecord>())
            {
                string key = (r.File ?? "").Replace('\\', '/');
                r.File = key;
                r.Pdf = string.IsNullOrEmpty(r.Pdf) ? Path.ChangeExtension(key, ".pdf").Replace('\\', '/') : r.Pdf.Replace('\\', '/');
                r.Kind = string.IsNullOrEmpty(r.Kind) ? (key.StartsWith("装配图", StringComparison.Ordinal) ? "assembly" : "part") : r.Kind;
                all[key] = r;
            }
            edit?.Invoke(all);
            var ordered = all.Values.OrderBy(q => q.Code).ToList();

            var sb = new StringBuilder();
            sb.AppendLine("# 图纸目录");
            sb.AppendLine();
            sb.AppendLine("> 由 `cad run` 自动生成。每张图同时输出 `.SLDDRW` 与 `.PDF`; 激光下料件另有 `exports/dxf/` 下 1:1 DXF。");
            sb.AppendLine();
            sb.AppendLine("| 序号 | 图号 | 名称 | 图幅 | 比例 | 文件 | 备注 |");
            sb.AppendLine("|---:|---|---|---|---|---|---|");
            int i = 0;
            foreach (var r in ordered)
                sb.AppendLine(string.Format("| {0} | {1} | {2} | {3} | {4} | {5} | {6} |", ++i, r.Code, r.Name, r.Size, r.Scale, r.File, r.Remark));
            File.WriteAllText(Path.Combine(drwRoot, "图纸目录.md"), sb.ToString(), new UTF8Encoding(false));

            File.WriteAllText(Path.Combine(drwRoot, "index.json"),
                JsonSerializer.Serialize(ordered, IndexJsonOptions),
                new UTF8Encoding(false));
        }

        static Dictionary<string, DrawingRecord> LoadExistingIndex(string drwRoot)
        {
            var all = new Dictionary<string, DrawingRecord>(StringComparer.OrdinalIgnoreCase);
            string jsonPath = Path.Combine(drwRoot, "index.json");
            if (File.Exists(jsonPath))
            {
                var rows = JsonSerializer.Deserialize<List<DrawingRecord>>(File.ReadAllText(jsonPath, Encoding.UTF8), IndexJsonOptions);
                foreach (var r in rows ?? Enumerable.Empty<DrawingRecord>())
                {
                    if (string.IsNullOrWhiteSpace(r?.File)) continue;
                    string key = r.File.Replace('\\', '/');
                    if (!File.Exists(Path.Combine(drwRoot, key.Replace('/', Path.DirectorySeparatorChar)))) continue;
                    r.File = key;
                    r.Pdf = string.IsNullOrEmpty(r.Pdf) ? Path.ChangeExtension(key, ".pdf").Replace('\\', '/') : r.Pdf.Replace('\\', '/');
                    r.Kind = string.IsNullOrEmpty(r.Kind) ? (key.StartsWith("装配图", StringComparison.Ordinal) ? "assembly" : "part") : r.Kind;
                    all[key] = r;
                }
                return all;
            }
            // 单向兼容旧运行目录: 只有遗留 index.tsv 时读回, 下次写出转为 index.json 单真源
            string tsvPath = Path.Combine(drwRoot, "index.tsv");
            if (File.Exists(tsvPath))
            {
                Func<string, int?> num = s => { int v; return int.TryParse(s, out v) ? v : (int?)null; };
                foreach (string ln in File.ReadAllLines(tsvPath, Encoding.UTF8))
                {
                    string[] c = ln.Split('\t');
                    if (c.Length < 6) continue;
                    string key = c[4].Replace('\\', '/');
                    if (!File.Exists(Path.Combine(drwRoot, key.Replace('/', Path.DirectorySeparatorChar)))) continue;
                    Array.Resize(ref c, 11);
                    all[key] = DrawingRecord.Create(c[0], c[1], c[2], c[3], key, c[5], num(c[6]), num(c[7]), num(c[8]), ParseExtents(c[9]), ParseMarks(c[10]));
                }
            }
            return all;
        }
    }
}
