using System;
using System.Diagnostics;
using System.Threading;
using SolidWorks.Interop.sldworks;

namespace CadKernel
{
    /// <summary>
    /// SolidWorks 专用实例连接会话状态容器。
    /// 通过 AsyncLocal 驱动静态门面 Sw, 既保持全部既有设计项目与单测零破坏兼容,
    /// 又支持同一进程内按作用域隔离会话状态、连续增量操作与并发纯逻辑单测。
    /// </summary>
    public sealed class CadSession : IDisposable
    {
        static readonly AsyncLocal<CadSession> Scoped = new AsyncLocal<CadSession>();

        /// <summary>进程默认会话 (未进入 Use 作用域时由静态门面 Sw 使用)。</summary>
        public static CadSession Default { get; } = new CadSession();

        /// <summary>当前异步执行流绑定的会话 (未显式绑定时返回 Default)。</summary>
        public static CadSession Current { get { return Scoped.Value ?? Default; } }

        public SldWorks App { get; set; }
        public string PartTpl { get; set; }
        public string AsmTpl { get; set; }
        public string TplDir { get; set; }
        public string Version { get; internal set; }
        public int ForcedCleanupCount { get; internal set; }
        public bool LastShutdownNormal { get; internal set; }

        internal Process SwProc;
        internal bool FreshScope;
        internal int CreatedPid;
        internal long CreatedStartTicks;
        internal Timer Watchdog;
        internal int SwPid;

        bool _shutdownOnDispose;
        bool _manageLifecycle;
        bool _disposed;

        public int? ProcessId { get { try { return SwProc?.Id; } catch { return null; } } }
        public long? ProcessStartUtcTicks { get { try { return SwProc?.StartTime.ToUniversalTime().Ticks; } catch { return null; } } }
        public bool IsConnected { get { return App != null; } }

        /// <summary>将指定会话绑定到当前异步执行流, Dispose 时恢复先前绑定 (不关闭 SolidWorks)。</summary>
        public static IDisposable Use(CadSession session)
        {
            var prev = Scoped.Value;
            Scoped.Value = session ?? throw new ArgumentNullException(nameof(session));
            return new ScopeRestore(prev);
        }

        /// <summary>创建新会话并立即连接专用 SolidWorks 实例; Dispose 时自动清理连接或退出实例。</summary>
        public static CadSession ConnectNew(bool fresh = false, bool shutdownOnDispose = false)
        {
            var session = new CadSession { _manageLifecycle = true, _shutdownOnDispose = shutdownOnDispose };
            using (Use(session))
            {
                Sw.Connect(fresh);
            }
            return session;
        }

        public void Dispose()
        {
            if (_disposed) return;
            _disposed = true;
            if (!_manageLifecycle) return;
            using (Use(this))
            {
                try { if (App != null) Sw.CloseAll(); } catch { }
                if (_shutdownOnDispose) Sw.Shutdown();
                else if (App != null) Sw.Disconnect();
            }
        }

        sealed class ScopeRestore : IDisposable
        {
            readonly CadSession _previous;
            bool _disposed;
            public ScopeRestore(CadSession previous) { _previous = previous; }
            public void Dispose()
            {
                if (_disposed) return;
                _disposed = true;
                Scoped.Value = _previous;
            }
        }
    }
}
