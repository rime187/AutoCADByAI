using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace CadKernel
{
    public enum RunPurpose { Modeling, Regression, Verification }

    /// <summary>
    /// 一次运行 = output/&lt;时间&gt;_&lt;任务&gt;/ 下的一套完整产物:
    /// <code>
    ///   run.json   流程清单 (输入、步骤、耗时、校核结论、产物计数)      run.log  完整日志
    ///   input/     输入快照        models/    零件与装配体        drawings/  SLDDRW + PDF + 图纸目录
    ///   exports/   STEP、dxf/      bom/       物料清单 (md + csv)  checks/    校核报告        images/  视图截图
    /// </code>
    /// 同一次运行内的所有文件互相引用, 整个目录可以原样拷走。
    /// </summary>
    public static class Run
    {
        static RunContext Ctx { get { return RunContext.Current; } }

        public static string PlatformRoot { get { return Ctx.PlatformRoot; } private set { Ctx.PlatformRoot = value; } }
        public static string Dir { get { return Ctx.Dir; } private set { Ctx.Dir = value; } }

        public static string Models { get { return Path.Combine(Dir, "models"); } }
        public static string Drawings { get { return Path.Combine(Dir, "drawings"); } }
        public static string Exports { get { return Path.Combine(Dir, "exports"); } }
        public static string Dxf { get { return Path.Combine(Exports, "dxf"); } }
        public static string Bom { get { return Path.Combine(Dir, "bom"); } }
        public static string Checks { get { return Path.Combine(Dir, "checks"); } }
        public static string Images { get { return Path.Combine(Dir, "images"); } }
        public static string InputSnapshot { get { return Path.Combine(Dir, "input"); } }
        public static string OutputRoot { get { return Path.Combine(PlatformRoot, "output"); } }
        public static string QaRoot { get { return Path.Combine(PlatformRoot, "qa"); } }
        /// <summary>机器级状态 (专用 SolidWorks 实例 PID、被临时修改的用户选项原值), 不属于任何一次运行</summary>
        public static string StateDir { get { return Path.Combine(PlatformRoot, ".cad"); } }

        public static RunManifest Manifest { get { return Ctx.Manifest; } private set { Ctx.Manifest = value; } }
        static readonly JsonSerializerOptions Json = new JsonSerializerOptions
        {
            WriteIndented = true,
            PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
            Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
            DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        };

        /// <summary>只记录平台根目录; 目录在真正写入时才创建 (list / doctor 等只读命令不在平台里留下文件)</summary>
        public static void Init(string platformRoot)
        {
            PlatformRoot = platformRoot;
        }

        public static string RootForPurpose(RunPurpose purpose = RunPurpose.Modeling)
        {
            switch (purpose)
            {
                case RunPurpose.Modeling: return OutputRoot;
                case RunPurpose.Regression: case RunPurpose.Verification: return QaRoot;
                default: throw new ArgumentOutOfRangeException(nameof(purpose));
            }
        }

        /// <summary>普通运行沿用原名; 回归与独立复验分别加 reg / verify, 路径估算与实际创建共用。</summary>
        public static string NewDirName(string task, RunPurpose purpose = RunPurpose.Modeling)
        {
            string prefix;
            switch (purpose)
            {
                case RunPurpose.Modeling: prefix = ""; break;
                case RunPurpose.Regression: prefix = "reg_"; break;
                case RunPurpose.Verification: prefix = "verify_"; break;
                default: throw new ArgumentOutOfRangeException(nameof(purpose));
            }
            return DateTime.Now.ToString("yyyyMMdd_HHmmss") + "_" + prefix + Safe(task);
        }

        /// <summary>新建运行目录并拷贝输入快照</summary>
        public static string Begin(string task, string projectId, string title, string inputDir,
            RunPurpose purpose = RunPurpose.Modeling, string sourceRun = null)
        {
            string root = RootForPurpose(purpose);
            Directory.CreateDirectory(root);
            Dir = Path.Combine(root, NewDirName(task, purpose));
            if (Directory.Exists(Dir)) throw new IOException("运行目录已存在: " + Dir);
            foreach (string d in new[] { Dir, Models, Drawings, Exports, Bom, Checks, Images, InputSnapshot }) Directory.CreateDirectory(d);
            // 含子目录 (导入设计的 geometry/): 续跑读的是快照, 运行目录也须能整体拷走
            if (inputDir != null && Directory.Exists(inputDir))
                foreach (string f in Directory.GetFiles(inputDir, "*", SearchOption.AllDirectories))
                {
                    string to = Path.Combine(InputSnapshot, Path.GetRelativePath(inputDir, f));
                    Directory.CreateDirectory(Path.GetDirectoryName(to));
                    File.Copy(f, to);
                }
            Manifest = new RunManifest
            {
                Task = task, Project = projectId, Title = title, RunDir = Dir, Input = inputDir,
                Purpose = purpose.ToString().ToLowerInvariant(), SourceRun = sourceRun == null ? null : Path.GetFullPath(sourceRun),
                StartedAt = Now(), Status = "running", Machine = Environment.MachineName,
            };
            StartLog();
            Save();
            return Dir;
        }

        /// <summary>续跑已有运行目录 (如零件和装配已完成, 只补出图)</summary>
        public static void Resume(string runDir)
        {
            EnsureResumable(runDir);
            Dir = Path.GetFullPath(runDir);
            string mf = Path.Combine(Dir, "run.json");
            if (!File.Exists(mf)) throw new FileNotFoundException("不是运行目录 (缺 run.json): " + Dir);
            Manifest = JsonSerializer.Deserialize<RunManifest>(File.ReadAllText(mf), Json);
            Manifest.Status = "running";
            Manifest.FinishedAt = null;
            StartLog();
            Save();
        }

        /// <summary>qa/archive 为只读历史区; 即使指定绝对路径也不得原地续跑。</summary>
        public static void EnsureResumable(string runDir)
        {
            if (IsArchivedRun(runDir)) throw new IOException("归档运行只读, 不能续跑: " + Path.GetFullPath(runDir));
        }

        public static bool IsArchivedRun(string runDir)
        {
            if (string.IsNullOrWhiteSpace(runDir)) return false;
            for (var d = new DirectoryInfo(Path.GetFullPath(runDir)); d != null; d = d.Parent)
                if (string.Equals(d.Name, "archive", StringComparison.OrdinalIgnoreCase) &&
                    string.Equals(d.Parent?.Name, "qa", StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        /// <summary>仅 output/ 与活动 qa/ 下的路径属于可操作产物; 排除同名前缀目录和只读归档。</summary>
        public static bool IsOwnedOutputPath(string path)
        {
            if (PlatformRoot == null || string.IsNullOrWhiteSpace(path) || IsArchivedRun(path)) return false;
            string full = Path.GetFullPath(path);
            bool Under(string root) { return full.StartsWith(Path.GetFullPath(root).TrimEnd('\\', '/') + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase); }
            return Under(OutputRoot) || Under(QaRoot);
        }

        static readonly object LogRouterLock = new object();
        static RunLogRouter logRouter;

        /// <summary>仅将当前上下文指向已有运行目录并加载清单 (不劫持控制台流, 适合原子增量命令 --json)。</summary>
        internal static void AttachExisting(string runDir, bool startLog = false)
        {
            EnsureResumable(runDir);
            Dir = Path.GetFullPath(runDir);
            string mf = Path.Combine(Dir, "run.json");
            if (!File.Exists(mf)) throw new FileNotFoundException("不是运行目录 (缺 run.json): " + Dir);
            Manifest = JsonSerializer.Deserialize<RunManifest>(File.ReadAllText(mf), Json) ?? new RunManifest();
            if (startLog) StartLog();
        }

        static void EnsureLogRouter()
        {
            lock (LogRouterLock)
            {
                if (logRouter != null) return;
                logRouter = new RunLogRouter(Console.Out);
                Console.SetOut(logRouter);
            }
        }

        static void StartLog()
        {
            EnsureLogRouter();
            Ctx.SetLogFile(new StreamWriter(Path.Combine(Dir, "run.log"), true, new UTF8Encoding(false)) { AutoFlush = true });
        }

        /// <summary>停止向 run.log 复制控制台输出并释放文件</summary>
        public static void CloseLog()
        {
            Ctx.CloseLogFile();
        }

        /// <summary>记录一个流程步骤的起止、耗时与结论; 抛出的异常照常向上传播 (失败即中止)</summary>
        public static void Step(string name, Action body)
        {
            var rec = new StepRecord { Name = name, StartedAt = Now(), Status = "running" };
            Manifest.Steps.RemoveAll(s => s.Name == name);
            Manifest.Steps.Add(rec);
            Save();
            Console.WriteLine();
            Console.WriteLine("##### 步骤: " + name + " #####");
            var sw = Stopwatch.StartNew();
            try
            {
                body();
                rec.Status = "passed";
            }
            catch (Exception e)
            {
                try { RuntimeEvents.Record("Run.Step", "failed", error: e); }
                catch (Exception loggingError) { Console.Error.WriteLine("运行事件写入失败: " + loggingError.Message); }
                rec.Status = "failed";
                rec.Message = e.Message;
                throw;
            }
            finally
            {
                rec.Seconds = Math.Round(sw.Elapsed.TotalSeconds, 1);
                Save();
            }
        }

        /// <summary>登记一项校核结论。passed=false 不中止运行, 但运行最终状态为 failed</summary>
        public static void Check(string name, bool passed, string summary, string file = null)
        {
            Manifest.Checks.RemoveAll(c => c.Name == name);
            Manifest.Checks.Add(new CheckRecord { Name = name, Passed = passed, Summary = summary, File = file == null ? null : Rel(file) });
            Console.WriteLine(string.Format("  [校核] {0}: {1}  {2}", name, passed ? "通过" : "不通过", summary));
            Save();
        }

        /// <summary>
        /// 登记一项可比对的数值指标 (零件数、外形、质量、残差…), 写入 run.json 的 metrics, 供回归基准 (Baseline) 比对。
        /// tol = 绝对允差, tolPct = 相对允差 (%), 都为 0 表示必须相等; 生成基准时允差一并写入 expected.json。
        /// </summary>
        public static void Metric(string key, double value, double tol = 0, double tolPct = 0)
        {
            Manifest.Metrics[key] = new MetricRecord { Value = Math.Round(value, 6), Tol = tol, TolPct = tolPct };
            Save();
        }

        public static void Finish(bool ok, string error = null)
        {
            Manifest.FinishedAt = Now();
            Manifest.Error = error;
            Manifest.Artifacts = CountArtifacts();
            bool checksOk = Manifest.Checks.All(c => c.Passed);
            var incomplete = Manifest.Steps.Where(s => s.Status != "passed").Select(s => s.Name).ToList();
            bool stepsOk = Manifest.Steps.Count > 0 && incomplete.Count == 0;
            if (ok && error == null && !stepsOk)
                Manifest.Error = "步骤未完成: " + (incomplete.Count > 0 ? string.Join(", ", incomplete) : "没有执行步骤");
            Manifest.Status = ok && checksOk && stepsOk && Manifest.Error == null ? "passed" : "failed";
            Save();
        }

        public static void Save()
        {
            if (Dir == null) return;
            File.WriteAllText(Path.Combine(Dir, "run.json"), JsonSerializer.Serialize(Manifest, Json), new UTF8Encoding(false));
        }

        public static string Rel(string path)
        {
            string full = Path.GetFullPath(path);
            return full.StartsWith(Dir, StringComparison.OrdinalIgnoreCase) ? full.Substring(Dir.Length).TrimStart('\\', '/').Replace('\\', '/') : full;
        }

        static Dictionary<string, int> CountArtifacts()
        {
            // 不计 SolidWorks 锁文件 (~$) 与版面审核用的空白图框 (drawings/_formats)
            Func<string, string, int> n = (dir, pat) => Directory.Exists(dir) ? Directory.GetFiles(dir, pat, SearchOption.AllDirectories)
                .Count(f => !Path.GetFileName(f).StartsWith("~$") && !f.Contains(Path.DirectorySeparatorChar + "_formats" + Path.DirectorySeparatorChar)) : 0;
            return new Dictionary<string, int>
            {
                { "parts", n(Models, "*.SLDPRT") },
                { "assemblies", n(Models, "*.SLDASM") },
                { "drawings", n(Drawings, "*.SLDDRW") },
                { "pdf", n(Drawings, "*.pdf") },
                { "step", n(Exports, "*.step") },
                { "dxf", n(Exports, "*.dxf") },
                { "bom_csv", n(Bom, "*.csv") },
            };
        }

        static string Now() { return DateTime.Now.ToString("yyyy-MM-ddTHH:mm:ss"); }

        public static string Safe(string s)
        {
            foreach (char c in Path.GetInvalidFileNameChars()) s = s.Replace(c, '_');
            return s.Replace(' ', '_');
        }

        sealed class RunLogRouter : TextWriter
        {
            readonly TextWriter _baseOut;
            public RunLogRouter(TextWriter baseOut) { _baseOut = baseOut; }
            public override Encoding Encoding { get { return Encoding.UTF8; } }
            public override void Write(char value) { _baseOut.Write(value); RunContext.Current.WriteLog(w => w.Write(value)); }
            public override void Write(string value) { _baseOut.Write(value); RunContext.Current.WriteLog(w => w.Write(value)); }
            public override void WriteLine(string value) { _baseOut.WriteLine(value); RunContext.Current.WriteLog(w => w.WriteLine(value)); }
            public override void Flush() { _baseOut.Flush(); RunContext.Current.WriteLog(w => w.Flush()); }
        }
    }

    public sealed class RunManifest
    {
        public string Task { get; set; }
        public string Project { get; set; }
        public string Title { get; set; }
        public string RunDir { get; set; }
        public string Input { get; set; }
        public string Purpose { get; set; }
        public string SourceRun { get; set; }
        public string StartedAt { get; set; }
        public string FinishedAt { get; set; }
        public string Status { get; set; }
        public string Error { get; set; }
        public string Machine { get; set; }
        public string SolidWorks { get; set; }
        public List<StepRecord> Steps { get; set; } = new List<StepRecord>();
        public List<CheckRecord> Checks { get; set; } = new List<CheckRecord>();
        public Dictionary<string, MetricRecord> Metrics { get; set; } = new Dictionary<string, MetricRecord>();
        public Dictionary<string, int> Artifacts { get; set; }
    }

    public sealed class MetricRecord
    {
        public double Value { get; set; }
        public double Tol { get; set; }
        public double TolPct { get; set; }
    }

    public sealed class StepRecord
    {
        public string Name { get; set; }
        public string Status { get; set; }
        public string StartedAt { get; set; }
        public double Seconds { get; set; }
        public string Message { get; set; }
    }

    public sealed class CheckRecord
    {
        public string Name { get; set; }
        public bool Passed { get; set; }
        public string Summary { get; set; }
        public string File { get; set; }
    }
}
