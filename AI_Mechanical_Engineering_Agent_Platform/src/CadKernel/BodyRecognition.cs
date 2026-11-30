using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;
using SolidWorks.Interop.sldworks;

namespace CadKernel
{
    /// <summary>单个实体的识别结果 (截面拉伸 / 钣金 / 后续扩展识别器)。</summary>
    public sealed class BodyRecognitionResult
    {
        public string Kind { get; set; }
        public PrismDef Prism { get; set; }
        public SheetDef Sheet { get; set; }
        public bool VerifiedWithCuts { get; set; }
        public string FailureReason { get; set; }
        /// <summary>当后续识别器因形状近似但细节不符而失败时 (如已有基板和法兰的钣金), 优先采用其失败原因</summary>
        public bool PreferFailureReason { get; set; }
        public bool Succeeded { get { return Prism != null || Sheet != null; } }
    }

    /// <summary>STEP 导入实体的特征识别器扩展点; 按管线顺序依次尝试, 命中即停止。</summary>
    public interface IBodyRecognizer
    {
        string Id { get; }
        int Version { get; }
        BodyRecognitionResult TryRecognize(Body2 body, string partId);
    }

    /// <summary>2.5D 截面拉伸 (含斜口/横孔) 实体识别器。</summary>
    public sealed class PrismBodyRecognizer : IBodyRecognizer
    {
        public string Id { get { return "prism"; } }
        public int Version { get { return 1; } }

        public BodyRecognitionResult TryRecognize(Body2 body, string partId)
        {
            string why;
            var pr = Prism.Recognize(body, out why);
            bool verifiedCut = false;
            if (pr != null && (pr.Cuts != null || pr.Holes != null))
            {
                string v = Prism.Verify(pr, body);
                if (v != null)
                {
                    Sw.Log(string.Format("      {0} 实体 (体积 {1:F0} mm³, 轴 {2}): {3}", partId, pr.VolumeMm3, pr.Axis, v));
                    return new BodyRecognitionResult { Kind = Id, FailureReason = "带斜口 / 横孔, 重建后与原实体不符" };
                }
                verifiedCut = true;
            }
            if (pr != null) return new BodyRecognitionResult { Kind = Id, Prism = pr, VerifiedWithCuts = verifiedCut };
            return new BodyRecognitionResult { Kind = Id, FailureReason = why };
        }
    }

    /// <summary>钣金实体 (基体法兰 + 边线法兰 + 回折边 + 冲孔) 识别器。</summary>
    public sealed class SheetMetalBodyRecognizer : IBodyRecognizer
    {
        public string Id { get { return "sheet"; } }
        public int Version { get { return 1; } }

        public BodyRecognitionResult TryRecognize(Body2 body, string partId)
        {
            string why;
            var sh = SheetMetal.Recognize(body, out why);
            if (sh != null)
            {
                string v = Prism.Verify(m => SheetMetal.Build(m, sh), body);
                if (v == null) return new BodyRecognitionResult { Kind = Id, Sheet = sh };
                Sw.Log(string.Format("      {0} 钣金实体 (体积 {1:F0} mm³, ⟂{2}): {3}", partId, sh.VolumeMm3, sh.Axis, v));
                return new BodyRecognitionResult { Kind = Id, FailureReason = "钣金, 重建后与原实体不符", PreferFailureReason = true };
            }
            bool relevant = why != null && !why.StartsWith("钣金: 找不到基板") && !why.StartsWith("钣金: 基板没有") && !why.StartsWith("钣金: 没有法兰");
            return new BodyRecognitionResult { Kind = Id, FailureReason = why, PreferFailureReason = relevant };
        }
    }

    /// <summary>单个零件的实体特征识别汇总 (可用于 JSON 缓存持久化)。</summary>
    public sealed class PartRecognitionOutcome
    {
        public string Pipeline { get; set; }
        public string FileSha256 { get; set; }
        public int BodyCount { get; set; }
        public List<PrismDef> Prisms { get; set; } = new List<PrismDef>();
        public List<SheetDef> Sheets { get; set; } = new List<SheetDef>();
        public int CutCount { get; set; }
        public Dictionary<string, int> UnrebuiltReasons { get; set; } = new Dictionary<string, int>();

        public int RebuiltCount { get { return (Prisms?.Count ?? 0) + (Sheets?.Count ?? 0); } }
    }

    /// <summary>有序实体识别管线: 依次尝试已注册的 IBodyRecognizer。</summary>
    public sealed class BodyRecognitionPipeline
    {
        public static readonly BodyRecognitionPipeline Default = new BodyRecognitionPipeline(new IBodyRecognizer[]
        {
            new PrismBodyRecognizer(),
            new SheetMetalBodyRecognizer(),
        });

        readonly List<IBodyRecognizer> recognizers;
        public IReadOnlyList<IBodyRecognizer> Recognizers { get { return recognizers; } }
        public string Fingerprint { get; }

        public BodyRecognitionPipeline(IEnumerable<IBodyRecognizer> recognizers)
        {
            this.recognizers = (recognizers ?? throw new ArgumentNullException(nameof(recognizers))).ToList();
            if (this.recognizers.Count == 0) throw new ArgumentException("识别管线至少需要一个识别器", nameof(recognizers));
            Fingerprint = string.Join("_", this.recognizers.Select(r => r.Id + "-v" + r.Version));
        }

        public PartRecognitionOutcome RecognizePart(string partId, ModelDoc2 md)
        {
            var outcome = new PartRecognitionOutcome { Pipeline = Fingerprint };
            var bodies = Geom.Solids(md);
            outcome.BodyCount = bodies.Count;
            foreach (Body2 b in bodies)
            {
                string bestReason = null;
                bool matched = false;
                foreach (var rec in recognizers)
                {
                    var res = rec.TryRecognize(b, partId);
                    if (res.Succeeded)
                    {
                        if (res.Prism != null) outcome.Prisms.Add(res.Prism);
                        if (res.Sheet != null) outcome.Sheets.Add(res.Sheet);
                        if (res.VerifiedWithCuts) outcome.CutCount++;
                        matched = true;
                        break;
                    }
                    if (bestReason == null || res.PreferFailureReason) bestReason = res.FailureReason;
                }
                if (!matched && !string.IsNullOrEmpty(bestReason))
                    outcome.UnrebuiltReasons[bestReason] = outcome.UnrebuiltReasons.TryGetValue(bestReason, out int c) ? c + 1 : 1;
            }
            return outcome;
        }
    }

    /// <summary>
    /// 按 (x_t 文件 SHA-256 + 识别管线版本指纹) 索引的导入识别缓存。
    /// 仅加速 cad import 阶段重复识别未变动的几何; cad run 运行时仍 100% 当场做 B-Rep 差集真值校核。
    /// </summary>
    public static class RecognitionCache
    {
        static readonly JsonSerializerOptions JsonOptions = new JsonSerializerOptions
        {
            WriteIndented = true,
            PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
            Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
            DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
            ReadCommentHandling = JsonCommentHandling.Skip,
            AllowTrailingCommas = true,
        };

        public static string DefaultDir { get { return Path.Combine(Run.StateDir, "recognition_cache"); } }

        public static string ComputeFileSha256(string filePath)
        {
            using (var sha = SHA256.Create())
            using (var fs = File.OpenRead(filePath))
            {
                byte[] hash = sha.ComputeHash(fs);
                var sb = new StringBuilder(hash.Length * 2);
                foreach (byte b in hash) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        internal static string EntryPath(string cacheDir, string sha256, string fingerprint)
        {
            return Path.Combine(cacheDir, sha256 + "_" + fingerprint + ".json");
        }

        /// <summary>校验缓存条目是否完整有效 (SHA、管线指纹、实体数、每个 PrismDef/SheetDef 均通过合法性检查)。</summary>
        internal static bool IsValid(PartRecognitionOutcome outcome, string expectedSha, string expectedFingerprint, int expectedBodies)
        {
            if (outcome == null) return false;
            if (!string.Equals(outcome.FileSha256, expectedSha, StringComparison.OrdinalIgnoreCase)) return false;
            if (!string.Equals(outcome.Pipeline, expectedFingerprint, StringComparison.Ordinal)) return false;
            if (outcome.BodyCount != expectedBodies || outcome.RebuiltCount > expectedBodies) return false;
            if (outcome.Prisms != null && outcome.Prisms.Any(p => Prism.Check(p) != null)) return false;
            if (outcome.Sheets != null && outcome.Sheets.Any(s => SheetMetal.Check(s) != null)) return false;
            return true;
        }

        public static bool TryLoad(string cacheDir, string filePath, string fingerprint, int expectedBodies, out PartRecognitionOutcome outcome)
        {
            outcome = null;
            if (string.IsNullOrWhiteSpace(cacheDir) || !File.Exists(filePath)) return false;
            try
            {
                string sha = ComputeFileSha256(filePath);
                string path = EntryPath(cacheDir, sha, fingerprint);
                if (!File.Exists(path)) return false;
                var parsed = JsonSerializer.Deserialize<PartRecognitionOutcome>(File.ReadAllText(path, Encoding.UTF8), JsonOptions);
                if (!IsValid(parsed, sha, fingerprint, expectedBodies)) return false;
                outcome = parsed;
                return true;
            }
            catch { return false; }
        }

        public static void Save(string cacheDir, string filePath, string fingerprint, PartRecognitionOutcome outcome)
        {
            if (string.IsNullOrWhiteSpace(cacheDir) || !File.Exists(filePath) || outcome == null) return;
            try
            {
                Directory.CreateDirectory(cacheDir);
                string sha = ComputeFileSha256(filePath);
                outcome.FileSha256 = sha;
                outcome.Pipeline = fingerprint;
                string target = EntryPath(cacheDir, sha, fingerprint);
                string tmp = target + "." + Guid.NewGuid().ToString("N") + ".tmp";
                File.WriteAllText(tmp, JsonSerializer.Serialize(outcome, JsonOptions), new UTF8Encoding(false));
                if (File.Exists(target)) File.Replace(tmp, target, null);
                else File.Move(tmp, target);
            }
            catch { }
        }
    }
}
