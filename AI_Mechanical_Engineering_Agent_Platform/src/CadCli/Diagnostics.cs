using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using CadKernel;

namespace CadCli
{
    /// <summary>
    /// 调试与探针类子命令的参数解析与分发 (probe-prism / probe-faces / probe-sheet / try-sheet /
    /// try-rebuild / compare-geometry / diag / dump / probe-asm)。不引用 SolidWorks COM 类型。
    /// </summary>
    static class DiagnosticsCli
    {
        public static bool TryExecute(string cmd, string root, string[] args, Func<string, string> opt, Func<int> usage, out int exitCode)
        {
            exitCode = 0;
            switch (cmd)
            {
                case "probe-prism":
                {
                    if (args.Length < 2) { exitCode = usage(); return true; }
                    Sw.Connect();
                    try { Diagnostics.ProbePrism(args[1], args.Length > 2 ? args[2] : null); }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "probe-faces":
                {
                    if (args.Length < 2) { exitCode = usage(); return true; }
                    var pick = new HashSet<int>(args.Skip(2).Where(a => !a.StartsWith("@")).Select(int.Parse));
                    var region = args.Skip(2).Where(a => a.StartsWith("@")).Select(a => a.Substring(1).Split(',').Select(double.Parse).ToArray()).FirstOrDefault();
                    Sw.Connect();
                    try { Diagnostics.ProbeFaces(args[1], pick, region); }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "probe-sheet":
                {
                    if (args.Length < 2) { exitCode = usage(); return true; }
                    Sw.Connect();
                    try { Diagnostics.ProbeSheet(args[1], args.Length > 2 ? args[2] : null); }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "try-sheet":
                {
                    if (args.Length < 3) { exitCode = usage(); return true; }
                    string idir = Path.Combine(root, "input", args[1]);
                    if (ImportModel.Load(idir).Part(args[2])?.Model.Sheets == null)
                        throw new Exception(args[2] + " 没有钣金定义");
                    Sw.Connect();
                    try { Diagnostics.TrySheet(root, args[1], args[2]); }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "try-rebuild":
                {
                    if (args.Length < 2) { exitCode = usage(); return true; }
                    Sw.Connect();
                    try { exitCode = Diagnostics.TryRebuild(args[1]); }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "compare-geometry":
                {
                    if (args.Length < 4) { exitCode = usage(); return true; }
                    string idir = Path.Combine(root, "input", args[1]);
                    var ip = ImportModel.Load(idir).Part(args[2]);
                    if (ip == null || ip.Model.Type != "bodies")
                        throw new Exception(args[2] + " 不是 input/" + args[1] + " 中按实体重建的零件");
                    Sw.Connect();
                    try { exitCode = Diagnostics.CompareGeometry(root, args[1], args[2], args[3]); }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "diag":
                {
                    if (args.Length < 2) { exitCode = usage(); return true; }
                    try { Sw.Connect(); Diagnostics.DiagModel(args[1]); }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "dump":
                {
                    if (args.Length < 2) { exitCode = usage(); return true; }
                    try
                    {
                        Sw.Connect();
                        Drw.Dump(Path.GetFullPath(args[1]), args.Length > 2 ? int.Parse(args[2]) : 1, args.Length > 3 ? int.Parse(args[3]) : 12);
                    }
                    finally { Sw.Disconnect(); }
                    return true;
                }
                case "probe-asm":
                {
                    if (args.Length < 2) { exitCode = usage(); return true; }
                    string outDir = Path.GetFullPath(opt("--out") ?? Path.Combine(root, "output", "_probe_asm_" + DateTime.Now.ToString("yyyyMMdd_HHmmss")));
                    Sw.Connect();
                    try
                    {
                        Drw.ProbeAsm(Path.GetFullPath(args[1]), opt("--size") ?? "a2", double.Parse(opt("--scale") ?? "10", CultureInfo.InvariantCulture),
                            int.Parse(opt("--n") ?? "10"), outDir, args.Contains("--top-bom"), opt("--preload") == null ? null : Path.GetFullPath(opt("--preload")));
                    }
                    finally { Sw.CloseAll(); Sw.Disconnect(); }
                    return true;
                }
                default:
                    return false;
            }
        }
    }
}
