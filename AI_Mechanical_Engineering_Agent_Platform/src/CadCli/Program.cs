using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using CadKernel;

namespace CadCli
{
    /// <summary>
    /// cad run    &lt;input 目录&gt; [--from 步骤] [--drawings 过滤]   新建一次运行 (output/&lt;时间&gt;_&lt;任务&gt;/)
    /// cad resume &lt;运行目录&gt;  [--from 步骤] [--drawings 过滤]   在已有运行目录上续跑
    /// cad baseline &lt;运行目录&gt;                                    把该次结果写成回归基准 input/&lt;任务&gt;/expected.json
    /// cad import &lt;STEP&gt; [--task 名] [--force]                     STEP → input/&lt;任务&gt;/import.json + geometry/ (之后 cad run)
    /// cad list                                                  设计项目、输入任务、最近运行
    /// cad doctor                                                 环境检查 (不启动 SolidWorks)
    /// cad clean                                                  关闭专用实例中 output/ 下的文档
    /// cad diag   &lt;文件&gt;                                          特征树 + 包围盒 + 体积
    /// 步骤: parts assembly checks drawings export post
    /// </summary>
    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            Console.OutputEncoding = Encoding.UTF8;
            try
            {
                string root = Env.FindPlatformRoot(AppContext.BaseDirectory);
                Env.Load(root);
                Run.Init(root);
                string cmd = args.Length > 0 ? args[0].ToLowerInvariant() : "help";
                // 整条命令持有互斥, 包括实例回收/重连的间隙; 只读查询不占用它。
                using var commandLock = cmd == "list" || cmd == "doctor" || cmd == "help" ? null : CadCommandLock.Acquire();
                string Opt(string name) { int i = Array.IndexOf(args, name); return i >= 0 && i + 1 < args.Length ? args[i + 1] : null; }
                switch (cmd)
                {
                    case "run":
                    {
                        if (args.Length < 2) return Usage();
                        string dir = ResolveInput(root, args[1]);
                        var input = DesignInput.Load(dir);
                        return Pipeline.Execute(FindProject(input), input, null, Opt("--from"), Opt("--drawings"), regression: args.Contains("--regression"));
                    }
                    case "resume":
                    {
                        if (args.Length < 2) return Usage();
                        string runDir = RunDir(root, args[1]);
                        Run.EnsureResumable(runDir);
                        var input = DesignInput.Load(Path.Combine(runDir, "input"));
                        input.Task = ReadTask(runDir) ?? input.Task;
                        return Pipeline.Execute(FindProject(input), input, runDir, Opt("--from") ?? "drawings", Opt("--drawings"));
                    }
                    case "list": return List(root);
                    case "doctor": return Doctor(root);
                    case "verify":
                        if (args.Length < 2) return Usage();
                        return Verification.Execute(RunDir(root, args[1]));
                    case "baseline":
                        if (args.Length < 2) return Usage();
                        return MakeBaseline(root, RunDir(root, args[1]));
                    case "import":
                        if (args.Length < 2) return Usage();
                        return ImportStep(root, args[1], Opt("--task"), args.Contains("--force"));
                    case "clean":
                        if (args.Contains("--shutdown", StringComparer.OrdinalIgnoreCase))
                        {
                            Sw.Shutdown();
                            Console.WriteLine("已关闭并退出专用 SolidWorks 实例");
                            return 0;
                        }
                        try { Sw.Connect(); Sw.CloseAll(); }
                        finally { Sw.Disconnect(); }
                        Console.WriteLine("已关闭专用实例中 output/ 下的文档");
                        return 0;
                    default:
                        if (AtomicCommands.TryExecute(cmd, root, args, Opt, a => ResolveInput(root, a), FindProject,
                            () => args.Length >= 2 ? ReadTask(RunDir(root, args[1])) : null, Usage, out int atomicCode))
                            return atomicCode;
                        return DiagnosticsCli.TryExecute(cmd, root, args, Opt, Usage, out int code) ? code : Usage();
                }
            }
            catch (Exception ex)
            {
                Console.WriteLine("[ERR] " + ex.Message);
                return 1;
            }
        }

        static int Usage()
        {
            Console.WriteLine("用法:");
            Console.WriteLine("  cad run <input/任务目录> [--regression] [--from parts|assembly|checks|drawings|export|post] [--drawings 路径片段|asm]");
            Console.WriteLine("    普通运行写 output/; --regression 写 qa/<时间>_reg_<任务>");
            Console.WriteLine("  cad resume <output或活动qa运行目录> [--from 步骤]   (默认从 drawings 续跑; qa/archive 只读)");
            Console.WriteLine("  cad verify <运行目录>                       (独立复验, 新报告写 qa/<时间>_verify_<任务>)");
            Console.WriteLine("  cad baseline <运行目录>                     (看图确认无误后, 把该次结果写成 input/<任务>/expected.json)");
            Console.WriteLine("  cad import <STEP 文件> [--task 任务名] [--force]   (STEP → input/<任务>/import.json + geometry/, 之后 cad run <任务>)");
            Console.WriteLine("  cad step-part <任务> <零件Id|代号> [--run <运行目录>] [--json]  (增量重建单件并做三道防线校核)");
            Console.WriteLine("  cad step-asm  <运行目录> [--json]                              (基于已有零件增量重建装配并跑干涉与聚焦截图)");
            Console.WriteLine("  cad step-draw <运行目录> --only <图号|片段|asm> [--render-qa] [--json]  (只重出单图、审计并可选渲染审图 PNG)");
            Console.WriteLine("  cad inspect   <模型文件> [--json]                              (只读输出特征树、尺寸、实体、孔位与属性)");
            Console.WriteLine("  cad list | doctor | clean | diag <文件> | dump <工程图> [视图序号] [记录数] | probe-asm <装配体> [--scale 10] [--size a2] [--n 10] [--top-bom] [--preload 装配体] [--out 目录] | probe-prism <x_t> [all|fail] | probe-sheet <x_t> [all|fail] | try-sheet <任务> <零件Id> | try-rebuild <x_t> | probe-faces <x_t> [@x0,y0,z0,x1,y1,z1] | compare-geometry <任务> <零件Id> <零件文件>");
            return 2;
        }

        /// <summary>运行目录: 绝对/平台相对路径, 或 output/、活动 qa/、qa/archive/ 下的目录名。</summary>
        internal static string RunDir(string root, string a)
        {
            if (Path.IsPathRooted(a)) return Path.GetFullPath(a);
            var candidates = new[] { Path.Combine(root, a), Path.Combine(root, "output", a), Path.Combine(root, "qa", a), Path.Combine(root, "qa", "archive", a) };
            return Path.GetFullPath(candidates.FirstOrDefault(p => File.Exists(Path.Combine(p, "run.json"))) ?? Path.Combine(root, "output", a));
        }

        /// <summary>
        /// STEP → input/&lt;任务&gt;/: import.json (装配层级、实例位置、零件表, 可编辑) + geometry/*.x_t (各零件原几何) + design.json (project = imported)。
        /// 已有 import.json 时须加 --force (会覆盖对它的手工修改)。
        /// </summary>
        static int ImportStep(string root, string stepArg, string task, bool force)
        {
            string step = Path.GetFullPath(stepArg);
            if (!File.Exists(step)) throw new FileNotFoundException("找不到 STEP 文件: " + step);
            task = task ?? Run.Safe(Path.GetFileNameWithoutExtension(step));
            string dir = Path.Combine(root, "input", task);
            if (File.Exists(Path.Combine(dir, ImportModel.FileName)) && !force)
            {
                Console.WriteLine("input/" + task + "/" + ImportModel.FileName + " 已存在; 重新导入会覆盖其中的手工修改, 确认请加 --force");
                return 2;
            }
            Directory.CreateDirectory(dir);
            // 原几何先写临时目录, 导入全部成功后才替换 geometry/ 与 import.json —— 中途失败时旧数据原样保留
            string geo = Path.Combine(dir, "geometry"), stage = Path.Combine(dir, ".geometry_importing");
            Sw.Connect();
            try
            {
                // 专用实例对载入过的 x_t 所在目录持有句柄, 只有实例退出才释放 (见 Sw.Shutdown): 上次导入、调试或被中途结束的运行
                // 可能占着暂存目录 / geometry/ —— 删不掉就先退出实例
                if (Directory.Exists(stage))
                {
                    try { Directory.Delete(stage, true); }
                    catch (IOException) { Sw.Shutdown(); Sw.Connect(); Directory.Delete(stage, true); }
                }
                ImportModel model;
                try { model = StepImport.FromStep(step, stage); }
                catch { try { Sw.Shutdown(); Directory.Delete(stage, true); } catch { } throw; }
                Sw.Shutdown();            // 换 geometry/ 之前退出实例, 释放它对新旧几何目录的句柄
                var problems = StepImport.ValidateAndCommitImport(dir, stage, model);
                if (problems.Count > 0)
                {
                    Console.WriteLine("导入完整性未通过, 未替换正式输入; 暂存几何保留在 " + stage);
                    foreach (string p in problems) Console.WriteLine("  !! " + p);
                    return 1;
                }
                string dj = Path.Combine(dir, "design.json");
                if (!File.Exists(dj))
                    File.WriteAllText(dj, "{\n  // 由 cad import 生成: 零件、装配与位置见 import.json, 原几何在 geometry/ (不入库, 可由源 STEP 重新导入)\n" +
                        "  \"project\": \"imported\",\n  \"title\": " + JsonSerializer.Serialize(model.Asm(model.Root).Name,
                        new JsonSerializerOptions { Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping }) + ",\n  \"params\": {}\n}\n", new UTF8Encoding(false));
                long bytes = Directory.GetFiles(geo).Sum(f => new FileInfo(f).Length);
                Console.WriteLine();
                Console.WriteLine(string.Format("已写入 input/{0}/: import.json, geometry/ ({1} 个文件, {2:F1} MB)", task, Directory.GetFiles(geo).Length, bytes / 1048576.0));
                foreach (var g in model.Parts.GroupBy(p => p.Kind + (p.Model.Type == "tube" ? " (直管, 参数化)" : "")))
                    Console.WriteLine(string.Format("  {0,-18} {1,3} 种 {2,4} 件", g.Key, g.Count(), g.Sum(p => model.World[p.Id].Count)));
                Console.WriteLine("下一步: cad run " + task);
                return 0;
            }
            finally { Sw.Disconnect(); }
        }

        /// <summary>
        /// 由一次运行生成回归基准。只接受全部步骤完成、除"回归基准"外全部校核通过的运行;
        /// 已有基准时先列出新旧差异, 便于在提交说明里写明这次结果为什么变了。
        /// </summary>
        internal static int MakeBaseline(string root, string runDir)
        {
            string mf = Path.Combine(runDir, "run.json");
            if (!File.Exists(mf)) throw new FileNotFoundException("不是运行目录 (缺 run.json): " + runDir);
            var m = JsonSerializer.Deserialize<RunManifest>(File.ReadAllText(mf), new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower });
            var bad = m.Checks.Where(c => !c.Passed && c.Name != Baseline.CheckName).Select(c => c.Name).ToList();
            var notRun = Pipeline.AllSteps.Length - m.Steps.Count(s => s.Status == "passed");
            if (m.Error != null || bad.Count > 0 || notRun > 0)
            {
                Console.WriteLine("该运行不能作为基准: " + (m.Error ?? "") + (bad.Count > 0 ? " 未通过的校核: " + string.Join(", ", bad) : "")
                                  + (notRun > 0 ? " 有 " + notRun + " 个步骤未完成" : ""));
                return 1;
            }
            string inputDir = Path.Combine(root, "input", m.Task);
            if (!File.Exists(Path.Combine(inputDir, "design.json"))) throw new DirectoryNotFoundException("找不到输入任务 input/" + m.Task);
            string idx = Path.Combine(runDir, "drawings", "index.json");
            string indexJson = File.ReadAllText(idx);
            var drawings = Baseline.ReadIndex(indexJson);
            if (drawings.Count == 0 || drawings.Any(r => string.IsNullOrWhiteSpace(r.File) || string.IsNullOrWhiteSpace(r.Size) || string.IsNullOrWhiteSpace(r.Scale)))
                throw new InvalidDataException("图纸索引为空或缺少文件名、图幅、比例, 不能生成基准: " + idx);
            string target = Path.Combine(inputDir, Baseline.FileName);
            if (File.Exists(target))
            {
                var diffs = Baseline.Compare(Baseline.Parse(File.ReadAllText(target)), m, indexJson);
                Console.WriteLine(diffs.Count == 0 ? "与现有基准一致" : "相对现有基准的变化 " + diffs.Count + " 处:");
                foreach (string d in diffs) Console.WriteLine("  - " + d);
            }
            File.WriteAllText(target, Baseline.Generate(m, indexJson, Path.GetFileName(runDir)), new UTF8Encoding(false));
            Console.WriteLine("已写入 " + Path.GetRelativePath(root, target));
            // 外形尺寸读数逐张列出: 与 PDF 上标的尺寸核对后再提交
            foreach (var r in drawings.Where(r => r.Extents != null))
                Console.WriteLine("  外形尺寸 " + r.File + ": " + string.Join(" / ", r.Extents.Select(v => v.ToString("0.##", CultureInfo.InvariantCulture))) + " mm");
            return 0;
        }

        static string ResolveInput(string root, string a)
        {
            if (Directory.Exists(a)) return Path.GetFullPath(a);
            string p = Path.Combine(root, "input", a);
            if (Directory.Exists(p)) return p;
            throw new DirectoryNotFoundException("找不到输入目录: " + a);
        }

        static string ReadTask(string runDir)
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(Path.Combine(runDir, "run.json")));
            return doc.RootElement.TryGetProperty("task", out var t) ? t.GetString() : null;
        }

        static IEnumerable<CadProject> Projects()
        {
            return ProjectLoader.Discover(typeof(CadProjects.PlanetaryGear.PlanetaryGearbox).Assembly);
        }

        static CadProject FindProject(DesignInput input)
        {
            return ProjectLoader.Find(typeof(CadProjects.PlanetaryGear.PlanetaryGearbox).Assembly, input.Project, input.Assembly, input.Dir);
        }

        internal static int List(string root)
        {
            Console.WriteLine("设计项目 (src/CadProjects):");
            foreach (var p in Projects()) Console.WriteLine(string.Format("  {0,-18} {1}", p.Id, p.Description));
            Console.WriteLine();
            Console.WriteLine("输入任务 (input/):");
            foreach (string d in (Directory.Exists(Path.Combine(root, "input")) ? Directory.GetDirectories(Path.Combine(root, "input")) : Array.Empty<string>()).OrderBy(x => x))
                if (File.Exists(Path.Combine(d, "design.json")))
                {
                    var i = DesignInput.Load(d);
                    Console.WriteLine(string.Format("  {0,-22} project={1}  {2}", Path.GetFileName(d), i.Project, i.Title));
                }
            void Runs(string label, string dir)
            {
                Console.WriteLine();
                Console.WriteLine(label);
                if (!Directory.Exists(dir)) return;
                foreach (string d in Directory.GetDirectories(dir).Where(d => File.Exists(Path.Combine(d, "run.json"))).OrderByDescending(x => x).Take(10))
                {
                    using var doc = JsonDocument.Parse(File.ReadAllText(Path.Combine(d, "run.json")));
                    var r = doc.RootElement;
                    Console.WriteLine(string.Format("  {0,-40} {1,-8} {2}", Path.GetFileName(d), r.GetProperty("status").GetString(),
                        r.TryGetProperty("title", out var t) ? t.GetString() : ""));
                }
            }
            Runs("交付运行 (output/):", Path.Combine(root, "output"));
            Runs("活动验证 (qa/):", Path.Combine(root, "qa"));
            Runs("历史验证 (qa/archive/, 只读):", Path.Combine(root, "qa", "archive"));
            return 0;
        }

        /// <summary>环境检查: 只读, 不启动 SolidWorks</summary>
        static int Doctor(string root)
        {
            int bad = 0;
            void Row(bool ok, string what, string detail, bool warn = false)
            {
                if (!ok) bad++;
                Console.WriteLine(string.Format("  {0} {1,-26} {2}", !ok ? "✗" : warn ? "!" : "✓", what, detail));
            }
            Console.WriteLine("平台根目录: " + root);
            Row(File.Exists(Env.SolidWorksExe), "SolidWorks 可执行文件", Env.SolidWorksExe);
            Row(File.Exists(Env.MaterialDb), "SolidWorks 材料库", Env.MaterialDb);
            // 与内核相同的来源: SolidWorks 用户选项中的默认零件模板, 工程图模板取同一目录
            string partTpl = Env.DefaultPartTemplate();
            Row(partTpl != null && File.Exists(partTpl), "默认零件模板 (用户选项)", partTpl ?? "注册表中读不到");
            if (partTpl != null)
            {
                string tpl = Path.GetDirectoryName(partTpl);
                foreach (string t in new[] { "gb_a3.drwdot", "gb_a2.drwdot", "gb_a0.drwdot" })
                    Row(File.Exists(Path.Combine(tpl, t)), "工程图模板 " + t, Path.Combine(tpl, t));
            }
            string bom = Path.Combine(Env.SolidWorksDir, @"lang\chinese-simplified\gb-bom-material.sldbomtbt");
            Row(File.Exists(bom), "GB 明细表模板", bom);
            Row(true, "SolidWorks 类型库 (PIA)", Sw.InteropVersion());
            try
            {
                var psi = new ProcessStartInfo(Env.Python, "-c \"import pymupdf, sys; print(sys.version.split()[0], pymupdf.__version__)\"")
                { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true };
                using var p = Process.Start(psi);
                string o = p.StandardOutput.ReadToEnd().Trim(), e = p.StandardError.ReadToEnd().Trim();
                p.WaitForExit();
                // WindowsApps 下的 python.exe 应用执行别名可能排在 PATH 前面且什么都不输出: 在 config/cad.json 写解释器完整路径
                Row(p.ExitCode == 0, "Python + PyMuPDF", p.ExitCode == 0 ? o
                    : e != "" ? e.Split('\n').Last() : Env.Python + " 退出码 " + p.ExitCode + " (无输出; 在 config/cad.json 的 python 写解释器完整路径)");
            }
            catch (Exception ex) { Row(false, "Python + PyMuPDF", ex.Message); }
            Row(true, "专用 SolidWorks 实例", Sw.InstanceStatus());
            var tunAdapters = Env.ActiveMaclessIpAdapters();
            Row(true, "无 MAC 虚拟网卡 (TUN)", tunAdapters.Count == 0
                ? "无 (安全)"
                : string.Join(", ", tunAdapters) + " (SolidWorks 启动会 ~150 MB/s 内存泄漏; 请断开 Tailscale / 关闭代理 TUN 改用系统代理)",
                tunAdapters.Count > 0);
            // 模型路径长度 (见 PathLimit): 按每个输入任务在本平台目录下新建一次运行估算; ≥ MAX_PATH 时出图会挂起
            var paths = new List<KeyValuePair<string, PathLimit.Estimate>>();
            foreach (string d in Directory.GetDirectories(Path.Combine(root, "input")).OrderBy(x => x))
            {
                if (!File.Exists(Path.Combine(d, "design.json"))) continue;
                try
                {
                    var input = DesignInput.Load(d);
                    var project = FindProject(input);
                    project.Bind(input);
                    paths.Add(new KeyValuePair<string, PathLimit.Estimate>(input.Task, PathLimit.ForRun(project, input.Task)));
                }
                catch (Exception ex) { Row(true, "模型路径 " + Path.GetFileName(d), "无法估算: " + ex.Message, true); }
            }
            if (paths.Count > 0)
            {
                var worst = paths.OrderByDescending(x => x.Value.Bytes).First();
                var level = worst.Value.Level;
                Row(level != PathLimit.Level.Over, "模型路径长度 (MAX_PATH)", worst.Key + " " + PathLimit.Describe(worst.Value), level == PathLimit.Level.Unverified);
                foreach (var x in paths.Where(x => x.Key != worst.Key && x.Value.Level != PathLimit.Level.Ok))
                    Console.WriteLine(string.Format("      {0}: {1} 字节{2}", x.Key, x.Value.Bytes, x.Value.Level == PathLimit.Level.Over ? " (≥ MAX_PATH)" : ""));
                foreach (string s in PathLimit.Advice(worst.Value, root, false)) Console.WriteLine("      " + s);
            }
            Console.WriteLine(bad == 0 ? "环境就绪" : bad + " 项未就绪");
            return bad == 0 ? 0 : 1;
        }
    }
}
