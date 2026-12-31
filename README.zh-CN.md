<p align="center">
  <img src="./docs/assets/hero-banner.jpg" alt="sworks-mcp — 面向 SolidWorks 2021-2026 的 Spec-First Rust MCP 服务端" width="100%" />
</p>

<h1 align="center">sworks-mcp</h1>

<p align="center">
  <a href="./README.md">English</a> | <strong>简体中文</strong>
</p>

<p align="center">
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT" /></a>
  <a href="https://github.com/rime187/sworks-mcp/releases/tag/v0.2.0"><img src="https://img.shields.io/badge/Release-v0.2.0-orange.svg" alt="Release v0.2.0" /></a>
  <img src="https://img.shields.io/badge/SolidWorks-2021--2026-red.svg" alt="SolidWorks 2021-2026" />
  <img src="https://img.shields.io/badge/Platform-Windows%20x64-0078D6.svg" alt="Platform: Windows x64" />
  <img src="https://img.shields.io/badge/MCP-Stdio%20%7C%20Streamable%20HTTP-22C55E.svg" alt="MCP: Stdio | Streamable HTTP" />
  <a href="https://glama.ai/mcp/servers/rime187/sworks-mcp"><img src="https://glama.ai/mcp/servers/rime187/sworks-mcp/badges/score.svg" alt="sworks-mcp MCP server on Glama" /></a>
  <a href="https://www.tensorblock.co/mcp/servers/github-rime187-sworks-mcp-1f574d66"><img src="https://mcp-index.tensorblock.co/v1/servers/github-rime187-sworks-mcp-1f574d66/badge.svg" alt="Indexed on TensorBlock MCP Index" /></a>
</p>

**`sworks-mcp`** 是一个轻量级、**契约优先（Spec-First）** 的 **Rust MCP 服务端**（`sworks-mcp.exe`，约 5.6 MB），搭配极薄的 **Python `win32com` SolidWorks 2021–2026 运行时**（`sw_kit`）、JSON Schema Draft 2020-12 硬门禁与 4 份 Agent Skills，面向 AI Agent 提供三维机械零件建模、装配、几何/孔位/干涉校核、多视角渲染、**国标 GB/ISO/ANSI 二维工程图一键生成**（`.SLDDRW`、BOM 明细表与球标、`pack=true` 多页级联 PDF 图册、`1:1` DXF/DWG 及外来 `.STEP` 一键转二维图）以及 AP214 STEP / STL 导出全链路闭环能力。

---

## 核心特性

- **零配置适配 SolidWorks 2021–2026**：通过 Windows 注册表与标准路径自动发现本机已安装的 **SolidWorks 2021（29.x）– 2026（34.x）**，并在启动时动态加载对应版本 `<solidworks_dir>\swconst.tlb` 的精确枚举值。
- **极致轻快的 Rust + Python 架构**：
  - 单一原生 Windows 可执行文件（`sworks-mcp.exe`，约 5.6 MB），同时支持 **Stdio MCP**（默认）、**Streamable HTTP MCP**（`--http 127.0.0.1:<port>`）与 **CLI 命令行**。
  - 常驻 JSON-lines Python COM Worker（崩溃/超时自动强杀并透明拉起）、纯 Rust Win32 离线快路径、跨进程 `LockFileEx` 锁、GBK `MAX_PATH` 字节预检，以及 `.scratch/` 临时脚本用完即删。
- **Spec-First 防跑偏硬门禁 + 3+1 防线**：
  - 未通过 `cad_spec_init` 完成 `spec.json` 参数与预期指标校验前，所有三维建模、装配、定制脚本、校核、渲染、三维导出与收尾工具均由 Rust 层硬拦截。
  - 内建逐特征体积增减校验、零孤立草图校验、实体数与特征错误码检查、凹圆柱通孔独立读回、装配干涉聚焦高亮 PNG 截图以及 AP214 STEP `StepCheck` 身份核对。
- **三维一键转国标二维工程图（`cad_drawing`）+ 2D 四道质量防线**：
  - **双模式兼容**：既支持在 Spec 任务内联动出图与 `drawings[]` 联合校核，也支持对任意现存 `.SLDPRT`、`.SLDASM` 或 `.STEP`/`.STP` 文件**免写 3D Spec 直接一键出图**。
  - 几何自适应排图（常规件三视图 + 等轴测、回转轴套水平主视 + 端面、装配体 `AutoBalloon5` 球标 + 国标 BOM 明细表）、`pack=true` 级联生成全套子零件图并合成为多页 `<stem>_pack.pdf` 图册、包围盒碰撞自动降比例/升图幅重排、强制 `1:1` 毫米比例 DXF/DWG 输出与 `DrawingCheck` 深度体检。
- **专用隔离 SolidWorks 实例**：严格按 `PID + 进程启动时间` 经 ROT（`SolidWorks_PID_<pid>`）附着自有实例，绝不触碰用户手动打开的 SolidWorks 窗口；所有临时修改的用户偏好均在退出时读回还原。
- **全主流 AI 客户端通用**：原生兼容 **Cursor**、**Claude Code**、**Claude Desktop**、**Antigravity**、**OpenAI Codex CLI**、**Windsurf**、**VS Code（GitHub Copilot）**、**Cline / Roo Code**、**OpenCode** 及任意标准 Stdio / Streamable HTTP MCP 客户端。

---

## SolidWorks 2021–2026 版本兼容矩阵

| SolidWorks 版本 | 内部主版本号 | 版本专属 COM ProgID | 注册表路径 (`HKLM` / `HKCU`) | 原生另存旧版本 (`SaveAsPreviousVersion`) |
|---|---:|---|---|---|
| **SOLIDWORKS 2021** | `29` | `SldWorks.Application.29` | `SOLIDWORKS 2021` | — |
| **SOLIDWORKS 2022** | `30` | `SldWorks.Application.30` | `SOLIDWORKS 2022` | — |
| **SOLIDWORKS 2023** | `31` | `SldWorks.Application.31` | `SOLIDWORKS 2023` | — |
| **SOLIDWORKS 2024** | `32` | `SldWorks.Application.32` | `SOLIDWORKS 2024` | 2023、2022 |
| **SOLIDWORKS 2025** | `33` | `SldWorks.Application.33` | `SOLIDWORKS 2025` | 2024、2023 |
| **SOLIDWORKS 2026** | `34` | `SldWorks.Application.34` | `SOLIDWORKS 2026` | 2025、2024 |

默认 [sworks.json](./sworks.json) 中 `solidworks_version`、`solidworks_dir`、`python` 均为 `"auto"`（自动优先选用本机最新已装的 SolidWorks 2021–2026 及真实 Python 解释器，自动避开 `WindowsApps` 假入口）；也可以按需锁定具体年份（如 `"2024"`）或显式路径：

```json
{
  "solidworks_version": "auto",
  "solidworks_dir": "auto",
  "python": "auto",
  "runs_dir": "runs",
  "python_timeout_secs": 300,
  "sw_connect_timeout_secs": 180,
  "sw_memory_recycle_gb": 3.5
}
```

---

## 快速开始

### 环境要求

- **操作系统**：Windows 10 / 11（64 位）
- **SolidWorks**：2021 – 2026 任一版本
- **Python**：Python 3.10+（64 位）并安装 `pywin32`（`pip install pywin32`）
- **Rust**（仅从源码编译时需要）：`stable-x86_64-pc-windows-gnu`（免装 Visual Studio Build Tools）或 `msvc`

### 方式一：直接使用预编译版（推荐）

1. 克隆仓库：
   ```powershell
   git clone https://github.com/rime187/sworks-mcp.git
   cd sworks-mcp
   ```
2. 从 [GitHub Releases](https://github.com/rime187/sworks-mcp/releases/latest) 下载 `sworks-mcp-v0.2.0-windows-x86_64.exe`，放到 `target\release\sworks-mcp.exe`。
3. 运行环境自检：
   ```powershell
   .\target\release\sworks-mcp.exe doctor
   ```

### 方式二：从源码编译

```powershell
cargo build --release
.\target\release\sworks-mcp.exe doctor
```

---

## 主流 AI 客户端接入配置

将下方示例中的 `C:\\path\\to\\sworks-mcp` 替换为你的本地实际路径即可。

### 1. Cursor

添加到项目 `.cursor/mcp.json` 或全局 `~/.cursor/mcp.json`（或在 **Cursor Settings → Tools & MCP → Add new global MCP server** 中粘贴）：

```json
{
  "mcpServers": {
    "sworks-mcp": {
      "command": "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe",
      "args": ["serve", "--stdio"],
      "env": {
        "SWORKS_MCP_ROOT": "C:\\path\\to\\sworks-mcp"
      }
    }
  }
}
```

> **提示**：Cursor 也支持 Streamable HTTP 接入——先运行 `sworks-mcp.exe --http 127.0.0.1:8765`，再在配置中填 `"url": "http://127.0.0.1:8765/mcp"`；也可将 `skills/` 或 `rules/AGENTS.md` 引入 `.cursor/rules/` 获得完整 Spec-First 引导。

### 2. Claude Code

仓库根目录已内置 `.mcp.json` 与 `.claude-plugin/plugin.json`，在仓库目录启动 Claude Code 即可自动加载；若需全局注册到任意工作区：

```powershell
claude mcp add sworks-mcp -e SWORKS_MCP_ROOT=C:\path\to\sworks-mcp -- C:\path\to\sworks-mcp\target\release\sworks-mcp.exe serve --stdio
```

### 3. Claude Desktop

添加到 `%APPDATA%\Claude\claude_desktop_config.json`：

```json
{
  "mcpServers": {
    "sworks-mcp": {
      "command": "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe",
      "args": ["serve", "--stdio"],
      "env": {
        "SWORKS_MCP_ROOT": "C:\\path\\to\\sworks-mcp"
      }
    }
  }
}
```

### 4. Antigravity

本仓库已按 Antigravity 原生插件规范内置 `plugin.json`、`mcp_config.json`、`rules/AGENTS.md` 与 `skills/`。如需在全局配置中注册，添加到 `~/.gemini/config/mcp_config.json`：

```json
{
  "mcpServers": {
    "sworks-mcp": {
      "command": "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe",
      "args": ["serve", "--stdio"],
      "env": {
        "SWORKS_MCP_ROOT": "C:\\path\\to\\sworks-mcp"
      }
    }
  }
}
```

### 5. OpenAI Codex CLI

添加到 `~/.codex/config.toml`：

```toml
[mcp_servers.sworks-mcp]
command = "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe"
args = ["serve", "--stdio"]

[mcp_servers.sworks-mcp.env]
SWORKS_MCP_ROOT = "C:\\path\\to\\sworks-mcp"
```

### 6. Windsurf

添加到 `~/.codeium/windsurf/mcp_config.json`（或在 **Windsurf Settings → Cascade → MCP Servers** 中配置）：

```json
{
  "mcpServers": {
    "sworks-mcp": {
      "command": "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe",
      "args": ["serve", "--stdio"],
      "env": {
        "SWORKS_MCP_ROOT": "C:\\path\\to\\sworks-mcp"
      }
    }
  }
}
```

### 7. VS Code（GitHub Copilot）

添加到工作区 `.vscode/mcp.json`：

```json
{
  "servers": {
    "sworks-mcp": {
      "type": "stdio",
      "command": "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe",
      "args": ["serve", "--stdio"],
      "env": {
        "SWORKS_MCP_ROOT": "C:\\path\\to\\sworks-mcp"
      }
    }
  }
}
```

### 8. Cline / Roo Code

添加到 `cline_mcp_settings.json`（或 Roo Code MCP 配置）：

```json
{
  "mcpServers": {
    "sworks-mcp": {
      "command": "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe",
      "args": ["serve", "--stdio"],
      "env": {
        "SWORKS_MCP_ROOT": "C:\\path\\to\\sworks-mcp"
      }
    }
  }
}
```

### 9. OpenCode、Cherry Studio 及其他通用 MCP 客户端（Stdio / Streamable HTTP）

- **Stdio 模式**：`command = "...\sworks-mcp.exe"`，`args = ["serve", "--stdio"]`，环境变量 `SWORKS_MCP_ROOT = "<仓库根目录>"`。
- **Streamable HTTP 模式**：先启动本地服务：
  ```powershell
  .\target\release\sworks-mcp.exe --http 127.0.0.1:8765
  ```
  客户端连接 `http://127.0.0.1:8765/mcp`（`POST /mcp` 处理 JSON-RPC 2.0 请求与通知，`GET /health` 返回健康状态，`GET /mcp` 返回 `405`）。

---

## 10 个核心 MCP 工具

| 工具名 | 门禁 | 作用 |
|---|---|---|
| `cad_doctor` | 随时可用 | 检查 SolidWorks 2021–2026 自动发现、`swconst.tlb` 枚举、Python/`pywin32`、模板、虚拟 TUN 网卡、会话状态与 GBK `MAX_PATH`。 |
| `cad_session` | 随时可用 | 管理专用 SolidWorks 实例（`start` / `status` / `recycle` / `shutdown`），基于 Win32 `PID + 启动时间` 严格隔离。 |
| `cad_spec_init` | 解锁门禁 | 按 `spec.schema.json`（Draft 2020-12）校验并落盘 `runs/<task_id>/spec.json`，校验 GBK 路径上限并解锁建模工具。 |
| `cad_run_script` | **Spec-First** | 在常驻 Python Worker 中执行 `part` / `assembly` / `drawing`（`DrawingBuilder`）脚本，持跨进程锁与超时强杀；成功即删临时 `.py`，失败仅保留 `.scratch/last_failed.py`。 |
| `cad_drawing` | **双模式** | 从任务内模型或外部任意 `.SLDPRT` / `.SLDASM` / `.STEP` 一键生成 GB/ISO/ANSI 二维工程图（`.SLDDRW` + `.PDF` + `1:1 .DXF` + `.PNG` 预览，可选 `.DWG`），支持 BOM 明细表、自动球标、`pack=true` 全套级联多页 PDF 图册与 `DrawingCheck`。 |
| `cad_inspect` | 随时可用 | 只读检查 `.SLDPRT` / `.SLDASM` / `.SLDDRW`（特征树、尺寸、实体、体积、包围盒、凹圆柱通孔、装配零部件与干涉、工程图图幅/视图/球标/BOM 明细表）。 |
| `cad_verify` | **Spec-First** | 按 `spec.json` 独立读回校核全部零件、装配体及可选 `drawings[]`，发生干涉时自动输出隔离高亮聚焦 PNG，并写入 `checks/report.{json,md}`。 |
| `cad_render` | **Spec-First** | 渲染着色多视角 PNG（`SaveBMP` → `zlib` 编码，跨语言 `swStandardViews_e`）到 `runs/<task_id>/images/`。 |
| `cad_export` | **Spec-First** *(`.SLDDRW` 免门禁)* | 对 `.SLDPRT`/`.SLDASM` 导出 AP214 STEP（`StepCheck`）与单文件 STL；对 `.SLDDRW` 导出 `PDF` / `1:1 DXF` / `DWG` / `PNG`（`DrawingCheck`）。 |
| `cad_finalize` | **Spec-First** | 清空 `.scratch/`、关闭任务文档、释放工作目录锁、还原全部用户偏好、生成 `manifest.json`（含 `drawings` 清单）并按需关闭 SolidWorks。 |

### CLI 命令行直调示例

10 个 MCP 工具同样支持通过 `sworks-mcp.exe` 子命令直接调用：

```powershell
# 环境与 SolidWorks 2021-2026 自动发现自检
.\target\release\sworks-mcp.exe doctor

# 免 Spec 独立模式：任意 .SLDPRT / .SLDASM / .STEP 一键生成国标二维工程图
.\target\release\sworks-mcp.exe drawing path\to\part_or_model.STEP --out-dir runs\step_drw --standard gb --formats slddrw,pdf,dxf,png

# 装配体全套级联出图（BOM 明细表 + 自动球标 + 全部子零件图 + 合并多页 _pack.pdf 图册）
.\target\release\sworks-mcp.exe drawing bracket_shaft_asm.SLDASM --task-id bracket_shaft_demo --pack --standard gb

# 对现存 .SLDDRW 重新导出矢量 PDF 与 1:1 毫米比例 DXF（含 DrawingCheck 校验）
.\target\release\sworks-mcp.exe export runs\step_drw\drawings\part_or_model.SLDDRW --formats pdf,dxf

# 专用 SolidWorks 会话生命周期管理
.\target\release\sworks-mcp.exe session status
.\target\release\sworks-mcp.exe session shutdown
```

---

## 仓库目录结构

```text
sworks-mcp/
├── Cargo.toml                  # Rust 工程与可执行文件配置 (sworks-mcp.exe)
├── sworks.json                 # 零配置主机配置（自动发现 SW 2021-2026 与 Python）
├── spec.schema.json            # Draft 2020-12 强契约 Schema（同时编译内置兜底）
├── plugin.json                 # Antigravity 插件清单
├── mcp_config.json             # Antigravity MCP 配置
├── .mcp.json                   # Claude Code / Codex / 通用 MCP 配置
├── .claude-plugin/plugin.json  # Claude Code 插件清单
├── AGENTS.md                   # 工程与建模协作规则
├── rules/AGENTS.md             # Antigravity 插件常驻规则
├── docs/sw_calibration.md      # SolidWorks 2021-2026 官方 API 与 COM 标定手册
├── skills/                     # 4 份 Agent Skills：sw-spec-planner、sw-part-modeling、sw-assembly-verify、sw-drawing-2d
├── src/                        # Rust MCP 核心服务（Stdio / HTTP / CLI）、Spec-First 门禁与 Worker 池
├── sw_kit/                     # Python SolidWorks 2021-2026 COM 运行时与常驻 JSON-lines Worker
└── tests/                      # demo_spec.json、integration_tests.rs、test_sw_kit.py、e2e_sw.py
```

---

## 开发与测试

```powershell
# 编译优化裁剪版二进制（零警告）
cargo build --release

# Rust 单元与集成测试（不启动 SolidWorks）
cargo test

# Python 纯逻辑单测（含 SW 2021-2026 兼容、工程图自适应重排、PDF 图册合并与 DrawingCheck）
python -m unittest tests/test_sw_kit.py

# SolidWorks 真机全链路 E2E 验收（Stdio MCP + HTTP /mcp，全部 10 工具 + 2D 图册 + STEP 一键出图）
python tests/e2e_sw.py
```

## 能力边界

- **包含**：**SolidWorks 2021–2026** 3D + 2D 全链路工程闭环（`.SLDPRT` 零件、`.SLDASM` 装配体、`cad_verify` 联合校核、多视角 PNG 渲染、AP214 STEP + `StepCheck`、单文件 STL、`.SLDDRW` 国标 GB/ISO/ANSI 二维工程图、BOM 明细表与自动球标、`pack=true` 多页汇总 PDF 图册、`1:1` DXF/DWG 与 PDF 导出 `DrawingCheck`，以及 `.STEP`/`.STP` 直接导入一键转二维工程图）。
- **暂不包含**：外来 STEP 逆向重建参数化三维特征树。

## Glama MCP 目录

在安装之前，你可以前往 [Glama MCP 目录页](https://glama.ai/mcp/servers/rime187/sworks-mcp) 预览 `sworks-mcp`：

- 查看服务元数据、开源协议及质量/维护评分
- 使用 [MCP Inspector](https://glama.ai/mcp/inspector) 在线探索和调试 MCP 服务

<a href="https://glama.ai/mcp/servers/rime187/sworks-mcp">
  <img width="380" height="200" src="https://glama.ai/mcp/servers/rime187/sworks-mcp/badges/card.svg" alt="sworks-mcp MCP server – quality and maintenance score on Glama" />
</a>

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
