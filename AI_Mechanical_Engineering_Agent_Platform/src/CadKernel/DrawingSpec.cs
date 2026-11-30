using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;
using SolidWorks.Interop.sldworks;

namespace CadKernel
{
    /// <summary>零件工程图额外定位/台阶/凸台尺寸标注提示 (距离视图最小外轮廓边的偏移坐标, 单位 mm)。</summary>
    public sealed class FeatureDimHint
    {
        /// <summary>目标视图: "main" (默认) / "side" / "below"</summary>
        public string View { get; set; } = "main";
        /// <summary>标注方向: "H" (水平, 取两条竖直边) / "V" (竖直, 取两条水平边)</summary>
        public string Orientation { get; set; } = "H";
        /// <summary>起始边相对视图左/下最外轮廓边的距离 (mm, ≥ 0)</summary>
        public double FromMm { get; set; }
        /// <summary>终止边相对视图左/下最外轮廓边的距离 (mm, &gt; FromMm)</summary>
        public double ToMm { get; set; }
        /// <summary>尺寸文字相对视图外框偏移 (mm; 正值=上方/右侧, 负值=下方/左侧)</summary>
        public double OffsetMm { get; set; } = 18;
        /// <summary>边线位置匹配允差 (mm)</summary>
        public double TolMm { get; set; } = 0.25;
        /// <summary>可选前缀 (如 "Φ")</summary>
        public string Prefix { get; set; }
        /// <summary>可选配合公差带 (如 "h7")</summary>
        public string Fit { get; set; }
    }

    /// <summary>
    /// 结构化零件出图元数据 (序列化为零件自定义属性 _DRW_META), 逐步替代 8 个以分号/冒号/竖线拼接的旧微语法属性。
    /// 与旧属性 (_DRW / _FITS / _TAPS / _NOTES / _TABLE / _DIAS / _DXF / _RA) 双向兼容。
    /// </summary>
    public sealed class DrawingSpec
    {
        public const string PropName = "_DRW_META";

        public string Type { get; set; }
        public Dictionary<double, string> Fits { get; set; }
        public Dictionary<double, string> Taps { get; set; }
        public List<string> Notes { get; set; }
        public List<string[]> ParamTable { get; set; }
        public List<double> TurnDiameters { get; set; }
        public List<FeatureDimHint> ExtraDims { get; set; }
        public string Ra { get; set; }
        public string DxfNormal { get; set; }
        /// <summary>可选主视图投影法向 ("X+"/"X-"/"Y+"/"Y-"/"Z+"/"Z-"), 显式覆盖 HoleFace / 最大投影面自动判定。</summary>
        public string MainNormal { get; set; }

        static readonly JsonSerializerOptions JsonOptions = new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
            Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
            DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
            ReadCommentHandling = JsonCommentHandling.Skip,
            AllowTrailingCommas = true,
        };

        public string ToJson()
        {
            return JsonSerializer.Serialize(this, JsonOptions);
        }

        public static DrawingSpec Parse(string json)
        {
            if (string.IsNullOrWhiteSpace(json)) return null;
            return JsonSerializer.Deserialize<DrawingSpec>(json, JsonOptions);
        }

        /// <summary>由 Part 的强类型 Drawing 与旧字段合并出规范对象 (Drawing 非空字段优先, 兼容未迁移的旧项目)。</summary>
        public static DrawingSpec Resolve(Part p)
        {
            if (p == null) throw new ArgumentNullException(nameof(p));
            var d = p.Drawing;
            string type = p.Kind == Kind.Make ? (d?.Type ?? p.DrwType ?? "") : "none";
            var fits = d?.Fits ?? ParseMapOrNull(p.Fits);
            var taps = d?.Taps ?? ParseMapOrNull(p.Taps);
            var notes = d?.Notes ?? SplitNotesOrNull(p.Notes);
            var table = d?.ParamTable ?? ParseTableOrNull(p.Table);
            var dias = d?.TurnDiameters ?? ParseDiasOrNull(p.Dias);
            string ra = d?.Ra ?? (string.IsNullOrEmpty(p.Ra) ? null : p.Ra);
            string dxf = d?.DxfNormal ?? (p.Dxf ? p.DxfNormal : null);
            if (string.IsNullOrWhiteSpace(dxf)) dxf = null;
            return new DrawingSpec
            {
                Type = type,
                Fits = fits != null && fits.Count > 0 ? new Dictionary<double, string>(fits) : null,
                Taps = taps != null && taps.Count > 0 ? new Dictionary<double, string>(taps) : null,
                Notes = notes != null && notes.Count > 0 ? notes.Where(s => !string.IsNullOrWhiteSpace(s)).Select(s => s.Trim()).ToList() : null,
                ParamTable = table != null && table.Count > 0 ? table : null,
                TurnDiameters = dias != null && dias.Count > 0 ? dias : null,
                ExtraDims = d?.ExtraDims != null && d.ExtraDims.Count > 0 ? d.ExtraDims : null,
                Ra = ra,
                DxfNormal = dxf,
                MainNormal = NormalizeMainNormal(d?.MainNormal),
            };
        }

        internal static string NormalizeMainNormal(string raw)
        {
            if (string.IsNullOrWhiteSpace(raw)) return null;
            string s = raw.Trim().ToUpperInvariant();
            if (s == "X" || s == "Y" || s == "Z") return s + "+";
            return s == "X+" || s == "X-" || s == "Y+" || s == "Y-" || s == "Z+" || s == "Z-" ? s : null;
        }

        /// <summary>从模型自定义属性读取出图规范: 优先读 _DRW_META JSON, 缺失时兼容回退至旧 8 项属性。</summary>
        public static DrawingSpec FromModel(ModelDoc2 m, string typeOverride = null)
        {
            string raw = Sw.GetProp(m, PropName);
            DrawingSpec spec = null;
            if (!string.IsNullOrWhiteSpace(raw))
            {
                try { spec = Parse(raw); }
                catch (Exception e) { Sw.Log("   !! _DRW_META 解析失败, 回退旧属性: " + e.Message); }
            }
            if (spec == null)
            {
                spec = FromLegacy(
                    Sw.GetProp(m, "_DRW"), Sw.GetProp(m, "_FITS"), Sw.GetProp(m, "_TAPS"),
                    Sw.GetProp(m, "_NOTES"), Sw.GetProp(m, "_TABLE"), Sw.GetProp(m, "_DIAS"),
                    Sw.GetProp(m, "_RA"), Sw.GetProp(m, "_DXF"));
            }
            if (!string.IsNullOrEmpty(typeOverride)) spec.Type = typeOverride;
            return spec;
        }

        internal static DrawingSpec FromLegacy(string type, string fits, string taps, string notes, string table, string dias, string ra, string dxf)
        {
            return new DrawingSpec
            {
                Type = type ?? "",
                Fits = ParseMapOrNull(fits),
                Taps = ParseMapOrNull(taps),
                Notes = SplitNotesOrNull(notes),
                ParamTable = ParseTableOrNull(table),
                TurnDiameters = ParseDiasOrNull(dias),
                Ra = string.IsNullOrEmpty(ra) ? null : ra,
                DxfNormal = string.IsNullOrWhiteSpace(dxf) ? null : dxf.Trim(),
            };
        }

        // ---- 旧微语法兼容序列化 (保证写盘期旧工具与旧流程继续可读) ----
        internal string FitsLegacy() { return FormatMap(Fits); }
        internal string TapsLegacy() { return FormatMap(Taps); }
        internal string NotesLegacy() { return Notes == null ? "" : string.Join("|", Notes.Where(s => !string.IsNullOrWhiteSpace(s))); }
        internal string TableLegacy() { return ParamTable == null ? "" : string.Join(";", ParamTable.Where(r => r != null && r.Length >= 2).Select(r => r[0] + "|" + r[1])); }
        internal string DiasLegacy() { return TurnDiameters == null ? "" : string.Join(";", TurnDiameters.Select(v => v.ToString("0.###", CultureInfo.InvariantCulture))); }

        static string FormatMap(Dictionary<double, string> map)
        {
            if (map == null || map.Count == 0) return "";
            return string.Join(";", map.Select(kv => kv.Key.ToString("0.###", CultureInfo.InvariantCulture) + ":" + kv.Value));
        }

        static Dictionary<double, string> ParseMapOrNull(string s)
        {
            var r = Drw.ParseMap(s);
            return r.Count > 0 ? r : null;
        }

        static List<string> SplitNotesOrNull(string s)
        {
            if (string.IsNullOrWhiteSpace(s)) return null;
            var r = s.Split('|').Select(x => x.Trim()).Where(x => x != "").ToList();
            return r.Count > 0 ? r : null;
        }

        static List<string[]> ParseTableOrNull(string s)
        {
            var r = Drw.ParseTable(s);
            return r.Count > 0 ? r : null;
        }

        static List<double> ParseDiasOrNull(string s)
        {
            var r = Drw.ParseDias(s);
            return r != null && r.Count > 0 ? r : null;
        }
    }
}
