using System;
using System.Collections.Generic;
using System.IO;
using System.Threading;
using SolidWorks.Interop.sldworks;

namespace CadKernel
{
    /// <summary>
    /// 单次运行的全部可变上下文 (收敛原分散在 Run / Cat / Std / Drw 四个静态类中的全局状态)。
    /// 静态类 Run / Cat / Std / Drw 作为薄门面委托给 RunContext.Current, 实现:
    ///   1. 既有 6 个设计项目与全部旧单测零改动兼容;
    ///   2. 新单测无需 [Collection("Run")] 即可通过 RunContext.BeginScope() 并行隔离运行;
    ///   3. 同进程内支持连续多步原子操作与局部重跑。
    /// </summary>
    public sealed class RunContext
    {
        internal sealed class PendingPartDef
        {
            public Part Part;
            public Action<ModelDoc2> Build;
            public string GeometryFile;
        }

        static readonly AsyncLocal<RunContext> Scoped = new AsyncLocal<RunContext>();

        /// <summary>进程默认上下文 (未进入 BeginScope 时由静态门面使用)。</summary>
        public static RunContext Default { get; } = new RunContext();

        /// <summary>当前异步执行流绑定的运行上下文。</summary>
        public static RunContext Current { get { return Scoped.Value ?? Default; } }

        // ---- Run 状态 ----
        readonly object _logLock = new object();
        public string PlatformRoot { get; set; }
        public string Dir { get; set; }
        public RunManifest Manifest { get; set; } = new RunManifest();
        internal StreamWriter LogFile { get; private set; }

        internal void SetLogFile(StreamWriter writer)
        {
            lock (_logLock)
            {
                LogFile?.Dispose();
                LogFile = writer;
            }
        }

        internal void CloseLogFile()
        {
            lock (_logLock)
            {
                if (LogFile == null) return;
                LogFile.Dispose();
                LogFile = null;
            }
        }

        internal void WriteLog(Action<StreamWriter> write)
        {
            lock (_logLock)
            {
                if (LogFile != null) write(LogFile);
            }
        }

        // ---- Cat 状态 ----
        public Dictionary<string, string> Reg { get; } = new Dictionary<string, string>();
        public Dictionary<string, Part> Parts { get; } = new Dictionary<string, Part>();
        internal Dictionary<string, string> Planned { get; } = new Dictionary<string, string>();
        internal Dictionary<string, PendingPartDef> Pending { get; } = new Dictionary<string, PendingPartDef>(StringComparer.OrdinalIgnoreCase);
        public int Built { get; set; }
        public string ProjectName { get; set; } = "";
        public string Version { get; set; } = "V1.0";
        public string Date { get; set; } = DateTime.Now.ToString("yyyy-MM-dd");
        public bool Lazy { get; set; }

        // ---- Std 状态 ----
        internal Dictionary<string, string> FastenerSets { get; } = new Dictionary<string, string>();

        // ---- Drw 状态 ----
        internal const string DefaultAsmNotes = "1. 装配前所有零件清洗干净, 去毛刺。\n2. 螺栓按标准拧紧力矩紧固。\n3. 未注明处按通用技术条件执行。";
        internal List<DrawingRecord> DrawingIndex { get; } = new List<DrawingRecord>();
        public HashSet<string> ForceA0 { get; } = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        public HashSet<string> TopLevelBom { get; } = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        public string PartGeneralNote { get; set; }
        public string AsmNotes { get; set; } = DefaultAsmNotes;
        internal int DrawingOk;
        internal int DrawingFail;
        internal int DrawingDxf;
        public int DrawingFailed { get; internal set; }

        /// <summary>清空本运行内的登记表、紧固件缓存与出图目录状态。</summary>
        public void ResetArtifacts()
        {
            Reg.Clear(); Parts.Clear(); Planned.Clear(); Pending.Clear();
            Built = 0; Lazy = false;
            ProjectName = ""; Version = "V1.0"; Date = DateTime.Now.ToString("yyyy-MM-dd");
            FastenerSets.Clear();
            DrawingIndex.Clear();
            DrawingOk = 0; DrawingFail = 0; DrawingDxf = 0; DrawingFailed = 0;
            ForceA0.Clear(); TopLevelBom.Clear();
            PartGeneralNote = null; AsmNotes = DefaultAsmNotes;
        }

        /// <summary>
        /// 开启一个独立的 RunContext 作用域 (默认继承当前 PlatformRoot);
        /// Dispose 时自动关闭本作用域打开的 run.log 并恢复先前的 RunContext。
        /// </summary>
        public static IDisposable BeginScope(RunContext context = null)
        {
            var prev = Scoped.Value;
            var next = context ?? new RunContext { PlatformRoot = Current.PlatformRoot };
            Scoped.Value = next;
            return new ScopeRestore(prev, next, closeLogOnDispose: true);
        }

        /// <summary>临时在当前异步执行流绑定已有 RunContext (如后台定时器回调), Dispose 时只恢复绑定而不关闭其日志。</summary>
        public static IDisposable Use(RunContext context)
        {
            var prev = Scoped.Value;
            Scoped.Value = context ?? throw new ArgumentNullException(nameof(context));
            return new ScopeRestore(prev, context, closeLogOnDispose: false);
        }

        sealed class ScopeRestore : IDisposable
        {
            readonly RunContext _previous;
            readonly RunContext _owned;
            readonly bool _closeLogOnDispose;
            bool _disposed;

            public ScopeRestore(RunContext previous, RunContext owned, bool closeLogOnDispose)
            {
                _previous = previous;
                _owned = owned;
                _closeLogOnDispose = closeLogOnDispose;
            }

            public void Dispose()
            {
                if (_disposed) return;
                _disposed = true;
                try
                {
                    if (_closeLogOnDispose) _owned.CloseLogFile();
                }
                finally
                {
                    Scoped.Value = _previous;
                }
            }
        }
    }
}
