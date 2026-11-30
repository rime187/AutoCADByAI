using System;
using System.IO;
using System.Linq;
using CadKernel;

namespace CadCli
{
    /// <summary>
    /// Phase 3 原子增量命令路由 (step-part / step-asm / step-draw / inspect)。
    /// 零直接 COM 引用, 全部 SolidWorks 交互逻辑位于 CadKernel.AtomicOps。
    /// 支持 --json: 执行期间将进度日志导向 stderr, 确保 stdout 输出纯净可解析 JSON。
    /// </summary>
    static class AtomicCommands
    {
        public static bool TryExecute(string cmd, string root, string[] args, Func<string, string> opt,
            Func<string, string> resolveInput, Func<DesignInput, CadProject> findProject, Func<string> readTask,
            Func<int> usage, out int exitCode)
        {
            exitCode = 0;
            bool json = args.Contains("--json", StringComparer.OrdinalIgnoreCase);
            try
            {
                switch (cmd)
                {
                    case "inspect":
                    {
                        if (args.Length < 2) { exitCode = usage(); return true; }
                        string file = Path.GetFullPath(args[1]);
                        var res = RunWithSw(json, () => AtomicOps.Inspect(file));
                        if (json) Console.WriteLine(AtomicOps.ToJson(res));
                        else PrintInspect(res);
                        exitCode = res.Ok ? 0 : 1;
                        return true;
                    }
                    case "step-part":
                    {
                        if (args.Length < 3) { exitCode = usage(); return true; }
                        string inputDir = resolveInput(args[1]);
                        string partId = args[2];
                        string runOpt = opt("--run");
                        string runDir = string.IsNullOrWhiteSpace(runOpt) ? null : Program.RunDir(root, runOpt);
                        var input = DesignInput.Load(inputDir);
                        var project = findProject(input);
                        var res = RunWithSw(json, () => AtomicOps.StepPart(project, input, partId, runDir));
                        if (json) Console.WriteLine(AtomicOps.ToJson(res));
                        else PrintStepPart(res);
                        exitCode = res.Ok ? 0 : 1;
                        return true;
                    }
                    case "step-asm":
                    {
                        if (args.Length < 2) { exitCode = usage(); return true; }
                        string runDir = Program.RunDir(root, args[1]);
                        var input = DesignInput.Load(Path.Combine(runDir, "input"));
                        input.Task = readTask() ?? input.Task;
                        var project = findProject(input);
                        var res = RunWithSw(json, () => AtomicOps.StepAsm(project, input, runDir));
                        if (json) Console.WriteLine(AtomicOps.ToJson(res));
                        else PrintStepAsm(res);
                        exitCode = res.Ok ? 0 : 1;
                        return true;
                    }
                    case "step-draw":
                    {
                        if (args.Length < 2) { exitCode = usage(); return true; }
                        string runDir = Program.RunDir(root, args[1]);
                        string only = opt("--only") ?? opt("--drawings");
                        bool renderQa = args.Contains("--render-qa", StringComparer.OrdinalIgnoreCase);
                        var input = DesignInput.Load(Path.Combine(runDir, "input"));
                        input.Task = readTask() ?? input.Task;
                        var project = findProject(input);
                        var res = RunWithSw(json, () => AtomicOps.StepDraw(project, input, runDir, only, renderQa));
                        if (json) Console.WriteLine(AtomicOps.ToJson(res));
                        else PrintStepDraw(res);
                        exitCode = res.Ok ? 0 : 1;
                        return true;
                    }
                    default:
                        return false;
                }
            }
            catch (Exception ex) when (json)
            {
                Console.WriteLine(AtomicOps.ToJson(new { ok = false, error = ex.Message }));
                exitCode = 1;
                return true;
            }
        }

        static T RunWithSw<T>(bool jsonMode, Func<T> work)
        {
            TextWriter origOut = Console.Out;
            if (jsonMode) Console.SetOut(Console.Error);
            try
            {
                Sw.Connect();
                try { return work(); }
                finally { try { Sw.CloseAll(); } catch { } Sw.Disconnect(); }
            }
            finally
            {
                if (jsonMode) Console.SetOut(origOut);
            }
        }

        static void PrintInspect(InspectResult r)
        {
            Console.WriteLine(string.Format("{0} ({1}, 配置={2})", Path.GetFileName(r.File), r.Kind, r.Configuration));
            if (r.Kind == "part")
            {
                Console.WriteLine(string.Format("  实体={0}  体积={1:F3} mm³  孔={2}  孤立草图={3}",
                    r.BodyCount, r.VolumeMm3, r.Holes.Count, r.OrphanSketches.Count));
                if (r.BoxMm != null && r.BoxMm.Length == 6)
                    Console.WriteLine(string.Format("  包围盒 X[{0:F2},{1:F2}] Y[{2:F2},{3:F2}] Z[{4:F2},{5:F2}]",
                        r.BoxMm[0], r.BoxMm[3], r.BoxMm[1], r.BoxMm[4], r.BoxMm[2], r.BoxMm[5]));
                Console.WriteLine(string.Format("  特征 {0} 项, 尺寸 {1} 项, 属性 {2} 项", r.Features.Count, r.Dimensions.Count, r.Properties.Count));
                foreach (var n in r.HoleNotes) Console.WriteLine("  注: " + n);
            }
            else if (r.Kind == "assembly")
            {
                Console.WriteLine(string.Format("  零部件 {0} 个, 特征 {1} 项", r.Components.Count, r.Features.Count));
            }
        }

        static void PrintStepPart(StepPartResult r)
        {
            if (!r.Ok) { Console.WriteLine("[ERR] " + r.Error); return; }
            Console.WriteLine(string.Format("✓ 单件重建完成 ({0:F1} s): {1} {2} -> {3}", r.Seconds, r.Code, r.Name, r.File));
            Console.WriteLine(string.Format("  实体={0}  体积={1:F3} mm³  质量={2:F3} kg  孤立草图={3}",
                r.BodyCount, r.VolumeMm3, r.MassKg, r.OrphanSketches.Count));
            Console.WriteLine("  运行目录: " + r.RunDir);
        }

        static void PrintStepAsm(StepAsmResult r)
        {
            if (!string.IsNullOrEmpty(r.Error)) { Console.WriteLine("[ERR] " + r.Error); return; }
            Console.WriteLine(string.Format("{0} 装配增量检查 ({1:F1} s): 总干涉 {2}, 新增干涉 {3}",
                r.Ok ? "✓" : "✗", r.Seconds, r.TotalInterferences, r.FreshInterferences));
            foreach (var a in r.Assemblies)
            {
                Console.WriteLine(string.Format("  {0}: 零件 {1}, {2:F0}×{3:F0}×{4:F0} mm, 干涉 {5} (新增 {6})",
                    a.Name, a.Parts, a.LengthMm, a.HeightMm, a.WidthMm, a.Interferences, a.FreshInterferences));
                foreach (var s in a.FocusShots) Console.WriteLine("    聚焦截图: " + s);
            }
        }

        static void PrintStepDraw(StepDrawResult r)
        {
            if (!string.IsNullOrEmpty(r.Error)) { Console.WriteLine("[ERR] " + r.Error); return; }
            Console.WriteLine(string.Format("{0} 单图重出完成 ({1:F1} s): {2} 张, 版面问题 {3}, 外形读数 {4} (未读 {5}, 不符 {6})",
                r.Ok ? "✓" : "✗", r.Seconds, r.Drawings.Count, r.AuditProblemCount, r.ExtentTotal, r.ExtentUnread, r.ExtentWrong.Count));
            if (r.QaManifest != null) Console.WriteLine("  视觉审图清单: " + r.QaManifest);
            foreach (var p in r.QaPngs) Console.WriteLine("  审图 PNG: " + p);
        }
    }
}
