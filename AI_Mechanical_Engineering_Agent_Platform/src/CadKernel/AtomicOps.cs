using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    public sealed class InspectFeatureInfo
    {
        public string Name { get; set; }
        public string Type { get; set; }
        public bool Suppressed { get; set; }
        public int ErrorCode { get; set; }
        public bool Warning { get; set; }
    }

    public sealed class InspectDimensionInfo
    {
        public string FullName { get; set; }
        public double Value { get; set; }
        public string Unit { get; set; }
    }

    public sealed class InspectBodyInfo
    {
        public string Name { get; set; }
        public double VolumeMm3 { get; set; }
        public double[] BoxMm { get; set; }
        public int FaceCount { get; set; }
        public int EdgeCount { get; set; }
    }

    public sealed class InspectHoleInfo
    {
        public double[] StartMm { get; set; }
        public double[] EndMm { get; set; }
        public double RadiusMm { get; set; }
        public double DiameterMm { get; set; }
    }

    public sealed class InspectComponentInfo
    {
        public string Name { get; set; }
        public string Path { get; set; }
        public bool Suppressed { get; set; }
        public bool Fixed { get; set; }
        public bool Visible { get; set; }
    }

    public sealed class InspectResult
    {
        public bool Ok { get; set; }
        public string File { get; set; }
        public string Kind { get; set; }
        public string Configuration { get; set; }
        public List<string> Configurations { get; set; } = new List<string>();
        public int BodyCount { get; set; }
        public double VolumeMm3 { get; set; }
        public double[] BoxMm { get; set; }
        public List<string> OrphanSketches { get; set; } = new List<string>();
        public Dictionary<string, string> Properties { get; set; } = new Dictionary<string, string>();
        public List<InspectFeatureInfo> Features { get; set; } = new List<InspectFeatureInfo>();
        public List<InspectDimensionInfo> Dimensions { get; set; } = new List<InspectDimensionInfo>();
        public List<InspectBodyInfo> Bodies { get; set; } = new List<InspectBodyInfo>();
        public List<InspectHoleInfo> Holes { get; set; } = new List<InspectHoleInfo>();
        public List<string> HoleNotes { get; set; } = new List<string>();
        public List<InspectComponentInfo> Components { get; set; } = new List<InspectComponentInfo>();
    }

    public sealed class StepPartResult
    {
        public bool Ok { get; set; }
        public string RunDir { get; set; }
        public string PartId { get; set; }
        public string Code { get; set; }
        public string Name { get; set; }
        public string File { get; set; }
        public int BodyCount { get; set; }
        public double VolumeMm3 { get; set; }
        public double MassKg { get; set; }
        public double[] BoxMm { get; set; }
        public List<string> OrphanSketches { get; set; } = new List<string>();
        public double Seconds { get; set; }
        public string Error { get; set; }
    }

    public sealed class StepAsmItem
    {
        public string Name { get; set; }
        public string File { get; set; }
        public int Parts { get; set; }
        public int Interferences { get; set; }
        public int Accepted { get; set; }
        public int FreshInterferences { get; set; }
        public double LengthMm { get; set; }
        public double HeightMm { get; set; }
        public double WidthMm { get; set; }
        public List<string> FocusShots { get; set; } = new List<string>();
        public bool Failed { get; set; }
        public string Error { get; set; }
    }

    public sealed class StepAsmResult
    {
        public bool Ok { get; set; }
        public string RunDir { get; set; }
        public int TotalInterferences { get; set; }
        public int FreshInterferences { get; set; }
        public List<StepAsmItem> Assemblies { get; set; } = new List<StepAsmItem>();
        public double Seconds { get; set; }
        public string Error { get; set; }
    }

    public sealed class StepDrawResult
    {
        public bool Ok { get; set; }
        public string RunDir { get; set; }
        public string Filter { get; set; }
        public int DrawingFailed { get; set; }
        public List<DrawingRecord> Drawings { get; set; } = new List<DrawingRecord>();
        public int AuditProblemCount { get; set; }
        public int ExtentTotal { get; set; }
        public int ExtentUnread { get; set; }
        public List<string> ExtentWrong { get; set; } = new List<string>();
        public string AuditJson { get; set; }
        public string QaManifest { get; set; }
        public List<string> QaPngs { get; set; } = new List<string>();
        public double Seconds { get; set; }
        public string Error { get; set; }
    }

    /// <summary>
    /// 面向 AI 交互闭环的原子增量内核操作 (inspect / step-part / step-asm / step-draw)。
    /// 收口在 CadKernel 内, 保证 CadCli 不直接引用任何 SolidWorks COM 接口。
    /// </summary>
    public static class AtomicOps
    {
        /// <summary>
        /// 命令行 --json 输出采用标准 ASCII 安全的 \uXXXX 转义 (不启用 UnsafeRelaxedJsonEscaping),
        /// 避免 Windows GBK(CP936) PowerShell 管道捕获 stdout 时把 UTF-8 中文路径解码成乱码;
        /// 所有标准 JSON 解析器 (ConvertFrom-Json / json.loads / JsonDocument) 均原样还原 Unicode 中文。
        /// </summary>
        public static readonly JsonSerializerOptions JsonOptions = new JsonSerializerOptions
        {
            WriteIndented = true,
            PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
            DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        };

        public static string ToJson<T>(T value)
        {
            return JsonSerializer.Serialize(value, JsonOptions);
        }

        /// <summary>
        /// 按 IDimension.GetType() 实际返回的 swDimensionParamType_e 换算系统值:
        /// 0 (DoubleLinear, 米) → mm; 1 (DoubleAngular, 弧度) → deg; 2 (Integer) → count。
        /// 注意: IDimension.GetType() 返回 swDimensionParamType_e, 并非 swDimensionType_e (后者用于 IDisplayDimension.Type2)。
        /// </summary>
        internal static (double Value, string Unit) ConvertDimensionValue(double rawSystemValue, int dimParamType)
        {
            if (dimParamType == (int)swDimensionParamType_e.swDimensionParamTypeDoubleLinear)
                return (Math.Round(rawSystemValue / Sw.MM, 6), "mm");
            if (dimParamType == (int)swDimensionParamType_e.swDimensionParamTypeDoubleAngular)
                return (Math.Round(rawSystemValue * 180.0 / Math.PI, 6), "deg");
            if (dimParamType == (int)swDimensionParamType_e.swDimensionParamTypeInteger)
                return (Math.Round(rawSystemValue, 6), "count");
            return (Math.Round(rawSystemValue, 6), "raw");
        }

        static ModelDoc2 OpenReadOnly(string path)
        {
            string full = Path.GetFullPath(path);
            if (!File.Exists(full)) throw new FileNotFoundException("找不到模型文件: " + full);
            string ext = Path.GetExtension(full).ToLowerInvariant();
            int docType = ext == ".sldprt" ? (int)swDocumentTypes_e.swDocPART
                        : ext == ".sldasm" ? (int)swDocumentTypes_e.swDocASSEMBLY
                        : ext == ".slddrw" ? (int)swDocumentTypes_e.swDocDRAWING
                        : throw new ArgumentException("仅支持 SLDPRT / SLDASM / SLDDRW 文件: " + full);
            int errs = 0, warns = 0;
            int opts = (int)(swOpenDocOptions_e.swOpenDocOptions_Silent | swOpenDocOptions_e.swOpenDocOptions_ReadOnly);
            var doc = Sw.App.OpenDoc6(full, docType, opts, "", ref errs, ref warns) as ModelDoc2;
            if (doc == null || errs != 0) throw new IOException("只读打开模型失败 err=" + errs + ": " + full);
            return doc;
        }

        /// <summary>只读检查零件或装配体: 特征树、具名尺寸、实体/包围盒、Z 向圆柱孔、自定义属性与零部件清单。</summary>
        public static InspectResult Inspect(string file)
        {
            string full = Path.GetFullPath(file);
            var doc = OpenReadOnly(full);
            try
            {
                int docType = doc.GetType();
                var res = new InspectResult
                {
                    Ok = true,
                    File = full,
                    Kind = docType == (int)swDocumentTypes_e.swDocPART ? "part"
                         : docType == (int)swDocumentTypes_e.swDocASSEMBLY ? "assembly"
                         : "drawing",
                    Configuration = doc.ConfigurationManager?.ActiveConfiguration?.Name ?? "",
                    Configurations = ((string[])doc.GetConfigurationNames() ?? Array.Empty<string>()).ToList(),
                };

                // 自定义属性
                try
                {
                    var cpm = doc.Extension.get_CustomPropertyManager("");
                    foreach (string name in ((object[])cpm.GetNames() ?? Array.Empty<object>()).OfType<string>())
                        res.Properties[name] = Sw.GetProp(doc, name);
                }
                catch { }

                // 特征树与驱动尺寸
                var seenDims = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                for (var f = doc.FirstFeature() as Feature; f != null; f = f.GetNextFeature() as Feature)
                {
                    bool suppressed = false;
                    try { suppressed = ((bool[])f.IsSuppressed2((int)swInConfigurationOpts_e.swThisConfiguration, null))[0]; } catch { }
                    bool warning = false;
                    int errCode = 0;
                    try { errCode = f.GetErrorCode2(out warning); } catch { }
                    res.Features.Add(new InspectFeatureInfo
                    {
                        Name = f.Name,
                        Type = f.GetTypeName2(),
                        Suppressed = suppressed,
                        ErrorCode = errCode,
                        Warning = warning,
                    });

                    if (docType == (int)swDocumentTypes_e.swDocPART)
                    {
                        try
                        {
                            for (var dd = f.GetFirstDisplayDimension() as DisplayDimension; dd != null; dd = f.GetNextDisplayDimension(dd) as DisplayDimension)
                            {
                                var dim = dd.GetDimension2(0) as Dimension;
                                if (dim == null) continue;
                                string fullName;
                                try { fullName = dim.FullName; } catch { fullName = dim.Name + "@" + f.Name; }
                                if (string.IsNullOrWhiteSpace(fullName) || !seenDims.Add(fullName)) continue;
                                var vals = dim.GetSystemValue3((int)swInConfigurationOpts_e.swThisConfiguration, null) as Array;
                                if (vals != null && vals.Length == 1)
                                {
                                    double raw = Convert.ToDouble(vals.GetValue(0), CultureInfo.InvariantCulture);
                                    var (converted, unit) = ConvertDimensionValue(raw, dim.GetType());
                                    res.Dimensions.Add(new InspectDimensionInfo
                                    {
                                        FullName = fullName,
                                        Value = converted,
                                        Unit = unit,
                                    });
                                }
                            }
                        }
                        catch { }
                    }
                }

                if (docType == (int)swDocumentTypes_e.swDocPART)
                {
                    res.OrphanSketches = Sw.OrphanSketches(doc);
                    var solids = Geom.Solids(doc);
                    res.BodyCount = solids.Count;
                    res.VolumeMm3 = Math.Round(Sw.Volume(doc), 6);
                    if (solids.Count > 0)
                        res.BoxMm = Sw.PartBox(doc).Select(x => Math.Round(x, 4)).ToArray();
                    foreach (var b in solids)
                    {
                        res.Bodies.Add(new InspectBodyInfo
                        {
                            Name = b.Name,
                            VolumeMm3 = Math.Round(Geom.BodyVolumeMm3(b), 6),
                            BoxMm = Geom.BodyBoxMm(b).Select(x => Math.Round(x, 4)).ToArray(),
                            FaceCount = b.GetFaceCount(),
                            EdgeCount = b.GetEdgeCount(),
                        });
                    }
                    ExtractPartHoles(solids, res.Holes, res.HoleNotes);
                }
                else if (docType == (int)swDocumentTypes_e.swDocASSEMBLY)
                {
                    var asm = (AssemblyDoc)doc;
                    try { asm.ResolveAllLightWeightComponents(false); } catch { }
                    var box = (double[])asm.GetBox(0);
                    if (box != null && box.Length == 6)
                        res.BoxMm = box.Select(x => Math.Round(x / Sw.MM, 4)).ToArray();
                    foreach (Component2 c in ((object[])asm.GetComponents(false) ?? Array.Empty<object>()).OfType<Component2>())
                    {
                        res.Components.Add(new InspectComponentInfo
                        {
                            Name = c.Name2,
                            Path = c.GetPathName(),
                            Suppressed = c.IsSuppressed(),
                            Fixed = c.IsFixed(),
                            Visible = c.Visible == (int)swComponentVisibilityState_e.swComponentVisible,
                        });
                    }
                }
                return res;
            }
            finally { Sw.Close(doc); }
        }

        static void ExtractPartHoles(IReadOnlyList<Body2> solids, List<InspectHoleInfo> holes, List<string> notes)
        {
            int skippedNonZ = 0, skippedPartial = 0;
            foreach (var body in solids)
                foreach (Face2 face in ((object[])body.GetFaces() ?? Array.Empty<object>()).OfType<Face2>())
                {
                    var surf = face.GetSurface() as Surface;
                    if (surf == null || !surf.IsCylinder()) continue;
                    if (!Geom.TryIsConcaveCylinder(face, surf, out bool isConcave, out double[] cyl, out _)) continue;
                    if (!isConcave) continue;
                    double al = Math.Sqrt(cyl[3] * cyl[3] + cyl[4] * cyl[4] + cyl[5] * cyl[5]);
                    if (al < 1e-12) continue;
                    if (Math.Abs(cyl[3] / al) > 1e-6 || Math.Abs(cyl[4] / al) > 1e-6) { skippedNonZ++; continue; }
                    var ends = new List<double[]>();
                    bool partial = false;
                    foreach (Edge e in ((object[])face.GetEdges() ?? Array.Empty<object>()).OfType<Edge>())
                    {
                        var cv = e.GetCurve() as Curve;
                        if (cv == null || cv.IsLine()) continue;
                        if (!cv.IsCircle()) { partial = true; break; }
                        var range = e.GetCurveParams3();
                        if (Math.Abs(Math.Abs(range.UMaxValue - range.UMinValue) - 2 * Math.PI) > 1e-5) { partial = true; break; }
                        var cp = (double[])cv.CircleParams;
                        ends.Add(new[] { Math.Round(cp[0] / Sw.MM, 4), Math.Round(cp[1] / Sw.MM, 4), Math.Round(cp[2] / Sw.MM, 4) });
                    }
                    if (partial || ends.Count != 2 || Math.Abs(ends[0][2] - ends[1][2]) <= 1e-6) { skippedPartial++; continue; }
                    ends.Sort((a, b) => a[2].CompareTo(b[2]));
                    double rMm = Math.Round(cyl[6] / Sw.MM, 4);
                    holes.Add(new InspectHoleInfo { StartMm = ends[0], EndMm = ends[1], RadiusMm = rMm, DiameterMm = Math.Round(2 * rMm, 4) });
                }
            holes.Sort((a, b) =>
            {
                int c = a.StartMm[0].CompareTo(b.StartMm[0]);
                if (c != 0) return c;
                c = a.StartMm[1].CompareTo(b.StartMm[1]);
                return c != 0 ? c : a.StartMm[2].CompareTo(b.StartMm[2]);
            });
            if (skippedNonZ > 0) notes.Add("存在 " + skippedNonZ + " 个非 Z 向凹圆柱面 (未计入 Z 向直孔列表)");
            if (skippedPartial > 0) notes.Add("存在 " + skippedPartial + " 个非整圆/分裂凹圆柱面 (如圆角/齿根过渡, 未计入整圆孔)");
        }

        /// <summary>原子增量重建单个零件 (按 Part.Id 或 Part.Code 匹配), 运行全部三道防线并更新运行目录 registry.tsv。</summary>
        public static StepPartResult StepPart(CadProject project, DesignInput input, string partId, string runDir = null)
        {
            var sw = Stopwatch.StartNew();
            using (RunContext.BeginScope())
            {
                Cat.Reset(); Std.Reset(); Drw.Reset();
                project.Bind(input);
                var problems = ValidateProject(project, input);
                if (problems.Count > 0)
                    return new StepPartResult { Ok = false, PartId = partId, Error = "参数校验未通过: " + string.Join("; ", problems), Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2) };

                if (!string.IsNullOrWhiteSpace(runDir))
                {
                    Run.AttachExisting(runDir, startLog: false);
                    if (File.Exists(Cat.RegFile)) Cat.LoadReg();
                }
                else
                {
                    Run.Begin(input.Task, project.Id, project.Title, input.Dir, RunPurpose.Modeling);
                    Run.CloseLog();
                }

                Cat.Date = (Run.Manifest.StartedAt ?? DateTime.Now.ToString("yyyy-MM-dd")).Substring(0, 10);
                project.Prepare();
                // 强制启用按需登记, 使 project.BuildParts() 只收集全部零件定义而不构建无关零件
                Cat.Lazy = true;
                project.BuildParts();
                if (!Cat.TryFindPartId(partId, out string matchedId, out Part partDef))
                {
                    var avail = Cat.ListPlanned().Select(x => string.IsNullOrEmpty(x.Code) ? x.Id : x.Id + "(" + x.Code + " " + x.Name + ")");
                    return new StepPartResult
                    {
                        Ok = false, RunDir = Run.Dir, PartId = partId,
                        Error = "未找到零件 " + partId + "; 可用: " + string.Join(", ", avail.Take(20)),
                        Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2),
                    };
                }

                // 清除旧已建记录以确保强制重做该零件
                Cat.Reg.Remove(matchedId);
                Cat.Parts.Remove(matchedId);
                Sw.CloseAll();
                string savedPath = Cat.P(matchedId);
                Cat.SaveReg();

                var info = Inspect(savedPath);
                double massKg = 0;
                if (info.Properties.TryGetValue("质量", out string massStr))
                    double.TryParse(massStr, NumberStyles.Float, CultureInfo.InvariantCulture, out massKg);
                return new StepPartResult
                {
                    Ok = true,
                    RunDir = Run.Dir,
                    PartId = matchedId,
                    Code = partDef?.Code ?? info.Properties.GetValueOrDefault("代号", ""),
                    Name = partDef?.Name ?? info.Properties.GetValueOrDefault("名称", ""),
                    File = savedPath,
                    BodyCount = info.BodyCount,
                    VolumeMm3 = info.VolumeMm3,
                    MassKg = massKg,
                    BoxMm = info.BoxMm,
                    OrphanSketches = info.OrphanSketches,
                    Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2),
                };
            }
        }

        /// <summary>基于已有运行目录快速重建装配体并执行干涉检查 (新增干涉自动输出聚焦截图)。</summary>
        public static StepAsmResult StepAsm(CadProject project, DesignInput input, string runDir)
        {
            var sw = Stopwatch.StartNew();
            using (RunContext.BeginScope())
            {
                Cat.Reset(); Std.Reset(); Drw.Reset();
                project.Bind(input);
                var problems = ValidateProject(project, input);
                if (problems.Count > 0)
                    return new StepAsmResult { Ok = false, RunDir = runDir, Error = "参数校验未通过: " + string.Join("; ", problems), Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2) };

                Run.AttachExisting(runDir, startLog: false);
                if (File.Exists(Cat.RegFile)) Cat.LoadReg();
                Cat.Date = (Run.Manifest.StartedAt ?? DateTime.Now.ToString("yyyy-MM-dd")).Substring(0, 10);
                project.Prepare();
                // 延迟登记零件定义: 已存在于 registry.tsv 且磁盘文件完好的直接复用, 缺失零件自动按需补建
                Cat.Lazy = true;
                project.BuildParts();
                Cat.ReuseExistingBuiltParts();

                Sw.CloseAll();
                var targets = project.BuildAssemblies();
                Cat.SaveReg();
                Pipeline.SaveTargets(targets);

                var itfMd = new StringBuilder();
                var results = targets.Select(t => Checks.Assembly(t.Path, t.TopLevel, itfMd, project.AcceptInterference)).ToList();
                Checks.Report(results, itfMd);
                int total = results.Sum(r => r.Interferences);
                int fresh = results.Sum(r => r.Interferences - r.Accepted);
                bool ok = fresh == 0 && results.All(r => !r.Failed);

                return new StepAsmResult
                {
                    Ok = ok,
                    RunDir = Run.Dir,
                    TotalInterferences = total,
                    FreshInterferences = fresh,
                    Assemblies = results.Select(r => new StepAsmItem
                    {
                        Name = r.Name,
                        File = r.File,
                        Parts = r.Parts,
                        Interferences = r.Interferences,
                        Accepted = r.Accepted,
                        FreshInterferences = r.Interferences - r.Accepted,
                        LengthMm = Math.Round(r.L, 2),
                        HeightMm = Math.Round(r.H, 2),
                        WidthMm = Math.Round(r.W, 2),
                        FocusShots = r.FocusShots,
                        Failed = r.Failed,
                        Error = r.Error,
                    }).ToList(),
                    Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2),
                };
            }
        }

        /// <summary>只重出匹配滤镜的单张或部分工程图, 可选同步渲染多模态审图 PNG 并跑版面审计。</summary>
        public static StepDrawResult StepDraw(CadProject project, DesignInput input, string runDir, string onlyFilter, bool renderQa = false)
        {
            var sw = Stopwatch.StartNew();
            if (string.IsNullOrWhiteSpace(onlyFilter))
                return new StepDrawResult { Ok = false, RunDir = runDir, Error = "请通过 --only 指定图号/路径片段或 asm", Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2) };

            using (RunContext.BeginScope())
            {
                Cat.Reset(); Std.Reset(); Drw.Reset();
                project.Bind(input);
                var problems = ValidateProject(project, input);
                if (problems.Count > 0)
                    return new StepDrawResult { Ok = false, RunDir = runDir, Filter = onlyFilter, Error = "参数校验未通过: " + string.Join("; ", problems), Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2) };

                Run.AttachExisting(runDir, startLog: false);
                if (File.Exists(Cat.RegFile)) Cat.LoadReg();
                var targets = Pipeline.LoadTargets() ?? new List<AsmTarget>();
                Cat.Date = (Run.Manifest.StartedAt ?? DateTime.Now.ToString("yyyy-MM-dd")).Substring(0, 10);
                project.Prepare();
                project.ConfigureDrawings();
                Drw.ForceA0.Clear(); Drw.TopLevelBom.Clear();
                foreach (var t in targets.Where(t => t.ForceA0)) Drw.ForceA0.Add(t.Path);
                foreach (var t in targets.Where(t => t.TopLevelBom)) Drw.TopLevelBom.Add(t.Path);

                string actualFilter = string.Equals(onlyFilter, "all", StringComparison.OrdinalIgnoreCase) ? null : onlyFilter;
                Drw.All(actualFilter, targets.Where(t => t.Drawing).Select(t => t.Path));
                string fmtDir = Path.Combine(Run.Drawings, "_formats");
                if (!File.Exists(Path.Combine(fmtDir, "format_A3.pdf"))) Drw.FormatSheets();

                string py = Path.Combine(Run.PlatformRoot, "python");
                string auditJson = Path.Combine(Run.Checks, "drawing_audit.json");
                string qaDir = Path.Combine(Run.Images, "drawings");
                string pyArgs = Pipeline.Q(Run.Drawings) + " --json " + Pipeline.Q(auditJson)
                              + (renderQa ? " --render-qa " + Pipeline.Q(qaDir) : "");
                int rc = Pipeline.Python(Path.Combine(py, "audit_drawings.py"), pyArgs);

                int auditProblems = -1, unread = 0, extentTotal = 0;
                var wrong = new List<string>();
                if (rc == 0 && File.Exists(auditJson))
                {
                    using var doc = JsonDocument.Parse(File.ReadAllText(auditJson));
                    auditProblems = doc.RootElement.GetProperty("problem_count").GetInt32();
                    extentTotal = Drw.ApplyExtentReadings(auditJson, out unread, out wrong);
                }

                string qaManifest = Path.Combine(qaDir, "visual_qa_manifest.json");
                var qaPngs = new List<string>();
                if (renderQa && File.Exists(qaManifest))
                {
                    using var mdoc = JsonDocument.Parse(File.ReadAllText(qaManifest));
                    foreach (var it in mdoc.RootElement.GetProperty("items").EnumerateArray())
                    {
                        string relPng = it.GetProperty("png").GetString();
                        if (actualFilter == null || relPng.Contains(actualFilter, StringComparison.OrdinalIgnoreCase)
                            || (actualFilter == "asm" && relPng.StartsWith("装配图", StringComparison.Ordinal)))
                            qaPngs.Add(Path.Combine(qaDir, relPng.Replace('/', Path.DirectorySeparatorChar)));
                    }
                }

                var generated = RunContext.Current.DrawingIndex.ToList();
                bool ok = Drw.Failed == 0 && rc == 0 && auditProblems == 0 && unread == 0 && wrong.Count == 0 && generated.Count > 0;
                return new StepDrawResult
                {
                    Ok = ok,
                    RunDir = Run.Dir,
                    Filter = onlyFilter,
                    DrawingFailed = Drw.Failed,
                    Drawings = generated,
                    AuditProblemCount = auditProblems,
                    ExtentTotal = extentTotal,
                    ExtentUnread = unread,
                    ExtentWrong = wrong,
                    AuditJson = File.Exists(auditJson) ? auditJson : null,
                    QaManifest = renderQa && File.Exists(qaManifest) ? qaManifest : null,
                    QaPngs = qaPngs,
                    Seconds = Math.Round(sw.Elapsed.TotalSeconds, 2),
                    Error = generated.Count == 0 ? "滤镜未匹配到任何可出图零件或装配体: " + onlyFilter : null,
                };
            }
        }

        static List<string> ValidateProject(CadProject project, DesignInput input)
        {
            List<string> problems;
            try { problems = project.Validate(); }
            catch (Exception ex) { problems = new List<string> { ex.Message }; }
            var unknown = input.Unknown(project.KnownParams);
            if (unknown.Count > 0) problems.Add("未知参数: " + string.Join(", ", unknown));
            return problems;
        }
    }
}
