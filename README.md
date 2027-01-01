<p align="center">
  <img src="./docs/assets/hero-banner.jpg" alt="sworks-mcp — Spec-First Rust MCP Server for SolidWorks 2021-2026" width="100%" />
</p>

<h1 align="center">sworks-mcp</h1>

<p align="center">
  <strong>English</strong> | <a href="./README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT" /></a>
  <a href="https://github.com/rime187/sworks-mcp/releases/tag/v0.2.2"><img src="https://img.shields.io/badge/Release-v0.2.2-orange.svg" alt="Release v0.2.2" /></a>
  <img src="https://img.shields.io/badge/SolidWorks-2021--2026-red.svg" alt="SolidWorks 2021-2026" />
  <img src="https://img.shields.io/badge/Platform-Windows%20x64-0078D6.svg" alt="Platform: Windows x64" />
  <img src="https://img.shields.io/badge/MCP-Stdio%20%7C%20Streamable%20HTTP-22C55E.svg" alt="MCP: Stdio | Streamable HTTP" />
  <a href="https://glama.ai/mcp/servers/rime187/sworks-mcp"><img src="https://glama.ai/mcp/servers/rime187/sworks-mcp/badges/score.svg" alt="sworks-mcp MCP server on Glama" /></a>
  <a href="https://www.tensorblock.co/mcp/servers/github-rime187-sworks-mcp-1f574d66"><img src="https://mcp-index.tensorblock.co/v1/servers/github-rime187-sworks-mcp-1f574d66/badge.svg" alt="Indexed on TensorBlock MCP Index" /></a>
</p>

**`sworks-mcp`** is a lightweight, **Spec-First** **Rust MCP server** (`sworks-mcp.exe`, ~5.6 MB) paired with a thin **Python `win32com` SolidWorks 2021–2026 runtime** (`sw_kit`), JSON Schema Draft 2020-12 contract gating, and 4 Agent Skills for AI-driven 3D mechanical modeling, assembly, geometry & interference verification, multi-view rendering, **GB/ISO/ANSI 2D engineering drawings** (`.SLDDRW`, BOM & AutoBalloon, `pack=true` multi-page PDF drawing packs, `1:1` DXF/DWG, and one-click `.STEP`-to-2D), and AP214 STEP / STL export.

---

## Key Features

- **Zero-Config SolidWorks 2021–2026 Support**: Automatically discovers installed SolidWorks **2021 (`29.x`) – 2026 (`34.x`)** via Windows Registry and dynamically loads exact enum values from `<solidworks_dir>\swconst.tlb`.
- **Fast & Lean Rust + Python Architecture**:
  - Single stripped native Windows binary (`sworks-mcp.exe`, ~5.6 MB) supporting **Stdio MCP** (default), **Streamable HTTP MCP** (`--http 127.0.0.1:<port>`), and direct **CLI** subcommands.
  - Persistent warm JSON-lines Python COM worker with automatic crash/timeout kill & respawn, pure-Rust Win32 offline fast paths, cross-process `LockFileEx` locking, GBK `MAX_PATH` guard, and RAII `.scratch/` temporary script auto-cleanup.
- **Spec-First Hard Gate & 3+1 Defenses**:
  - Blocks 3D modeling, assembly, custom `cad_run_script`, verification, rendering, 3D export, and finalization until a schema-valid `spec.json` is initialized via `cad_spec_init`.
  - Enforces per-feature volume delta checks, zero orphan sketches, body count & feature error checks, concave cylindrical hole readback, assembly interference detection with focused highlight PNGs, and `StepCheck` identity verification on AP214 STEP output.
- **One-Click 3D-to-2D Engineering Drawings (`cad_drawing`) & 2D 4-Line Defense**:
  - Dual-mode 2D drawing engine: works inside a Spec-First task (with optional `drawings[]` verified by `cad_verify`) **or** standalone Spec-free directly on any existing `.SLDPRT`, `.SLDASM`, or `.STEP`/`.STP` file.
  - Geometry-adaptive GB/ISO/ANSI sheet & scale layout (prismatic parts, axisymmetric horizontal shafts, and BOM + `AutoBalloon5` assemblies), `pack=true` cascaded part drawings + merged `<stem>_pack.pdf`, auto-reflow on `IView::GetOutline()` collisions, forced `1:1` millimeter DXF/DWG output, and `DrawingCheck` verification.
- **Isolated Dedicated SolidWorks Instance**: Launches and attaches strictly to its own `PID + creation_time` SolidWorks process via ROT (`SolidWorks_PID_<pid>`) — never attaches to or closes your personal SolidWorks windows, and backs up & restores all modified user preferences.
- **Universal AI Client Compatibility**: Works out of the box with **Cursor**, **Claude Code**, **Claude Desktop**, **Antigravity**, **OpenAI Codex CLI**, **Windsurf**, **VS Code (GitHub Copilot)**, **Cline / Roo Code**, **OpenCode**, and any standard Stdio or Streamable HTTP MCP client.

---

## SolidWorks 2021–2026 Compatibility Matrix

| SolidWorks Release | Major Rev | COM ProgID | Registry Hive (`HKLM` / `HKCU`) | Native Back-Save (`SaveAsPreviousVersion`) |
|---|---:|---|---|---|
| **SOLIDWORKS 2021** | `29` | `SldWorks.Application.29` | `SOLIDWORKS 2021` | — |
| **SOLIDWORKS 2022** | `30` | `SldWorks.Application.30` | `SOLIDWORKS 2022` | — |
| **SOLIDWORKS 2023** | `31` | `SldWorks.Application.31` | `SOLIDWORKS 2023` | — |
| **SOLIDWORKS 2024** | `32` | `SldWorks.Application.32` | `SOLIDWORKS 2024` | 2023, 2022 |
| **SOLIDWORKS 2025** | `33` | `SldWorks.Application.33` | `SOLIDWORKS 2025` | 2024, 2023 |
| **SOLIDWORKS 2026** | `34` | `SldWorks.Application.34` | `SOLIDWORKS 2026` | 2025, 2024 |

By default, `sworks.json` uses `"auto"` for `solidworks_version`, `solidworks_dir`, and `python` (automatically selecting the newest installed SolidWorks 2021–2026 and a non-WindowsApps Python interpreter). You can also pin a specific year (e.g. `"2024"`) or explicit paths in `sworks.json`:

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

## Quick Start

### Prerequisites

- **OS**: Windows 10/11 (64-bit)
- **SolidWorks**: Any version from **2021 to 2026**
- **Python**: Python 3.10+ (64-bit) with `pywin32` installed (`pip install pywin32`)
- **Rust** *(only needed if building from source)*: `stable-x86_64-pc-windows-gnu` (no Visual Studio Build Tools required) or `msvc`

### Option A: Use Prebuilt Binary (Recommended)

1. Clone this repository:
   ```powershell
   git clone https://github.com/rime187/sworks-mcp.git
   cd sworks-mcp
   ```
2. Download `sworks-mcp-v0.2.2-windows-x86_64.exe` from [GitHub Releases](https://github.com/rime187/sworks-mcp/releases/latest) and place it at `target\release\sworks-mcp.exe`.
3. Verify your environment:
   ```powershell
   .\target\release\sworks-mcp.exe doctor
   ```

### Option B: Build from Source

```powershell
cargo build --release
.\target\release\sworks-mcp.exe doctor
```

---

## Connecting Mainstream AI Clients

Replace `C:\\path\\to\\sworks-mcp` below with your actual local clone path.

### 1. Cursor

Add to project `.cursor/mcp.json` or global `~/.cursor/mcp.json` (or via **Cursor Settings → Tools & MCP → Add new global MCP server**):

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

> **Tip**: You can also connect Cursor over Streamable HTTP by running `sworks-mcp.exe --http 127.0.0.1:8765` and setting `"url": "http://127.0.0.1:8765/mcp"`, and copy `skills/` or `rules/AGENTS.md` into `.cursor/rules/` for guided Spec-First workflows.

### 2. Claude Code

This repository includes `.mcp.json` and `.claude-plugin/plugin.json` at the root. Opening the repo in Claude Code auto-loads `sworks-mcp`, or register it globally from any directory:

```powershell
claude mcp add sworks-mcp -e SWORKS_MCP_ROOT=C:\path\to\sworks-mcp -- C:\path\to\sworks-mcp\target\release\sworks-mcp.exe serve --stdio
```

### 3. Claude Desktop

Add to `%APPDATA%\Claude\claude_desktop_config.json`:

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

This repository is structured as a ready-to-use Antigravity plugin (`plugin.json`, `mcp_config.json`, `rules/AGENTS.md`, `skills/`). To register globally outside this workspace, add to `~/.gemini/config/mcp_config.json`:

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

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.sworks-mcp]
command = "C:\\path\\to\\sworks-mcp\\target\\release\\sworks-mcp.exe"
args = ["serve", "--stdio"]

[mcp_servers.sworks-mcp.env]
SWORKS_MCP_ROOT = "C:\\path\\to\\sworks-mcp"
```

### 6. Windsurf

Add to `~/.codeium/windsurf/mcp_config.json` (via **Windsurf Settings → Cascade → MCP Servers**):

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

### 7. VS Code (GitHub Copilot)

Add to workspace `.vscode/mcp.json`:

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

Add to `cline_mcp_settings.json` (or Roo Code MCP settings):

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

### 9. OpenCode, Cherry Studio & Generic MCP Clients (Stdio / Streamable HTTP)

- **Stdio MCP**: `command = "...\sworks-mcp.exe"`, `args = ["serve", "--stdio"]`, `env.SWORKS_MCP_ROOT = "<repo_root>"`.
- **Streamable HTTP MCP**: Start the local server with:
  ```powershell
  .\target\release\sworks-mcp.exe --http 127.0.0.1:8765
  ```
  Then point your MCP client to `http://127.0.0.1:8765/mcp` (`POST /mcp` handles JSON-RPC 2.0 requests/notifications, `GET /health` returns server status, `GET /mcp` returns `405`).

---

## 10 MCP Tools

| Tool | Gate | Purpose |
|---|---|---|
| `cad_doctor` | Open | Verifies SolidWorks 2021–2026 discovery, `swconst.tlb` enums, Python/`pywin32`, templates, virtual TUN adapters, session state, and GBK `MAX_PATH`. |
| `cad_session` | Open | Manages dedicated SolidWorks instance (`start`, `status`, `recycle`, `shutdown`) via Win32 `PID + creation_time`. |
| `cad_spec_init` | Unlocks | Validates `spec.json` against `spec.schema.json` (Draft 2020-12), checks GBK `MAX_PATH`, initializes `runs/<task_id>/`, and unlocks gated tools. |
| `cad_run_script` | **Spec-First** | Executes a `part`, `assembly`, or `drawing` (`DrawingBuilder`) Python `sw_kit` script in the warm worker under Win32 `LockFileEx` + timeout kill; deletes `.py` immediately on success and retains only `.scratch/last_failed.py` on failure. |
| `cad_drawing` | **Dual-Mode** | Generates GB/ISO/ANSI 2D engineering drawings (`.SLDDRW` + `.PDF` + `1:1 .DXF` + `.PNG` preview, optional `.DWG`) from task models or standalone `.SLDPRT` / `.SLDASM` / `.STEP` files, supporting BOM + `AutoBalloon5` and `pack=true` multi-page PDF drawing packs with `DrawingCheck`. |
| `cad_inspect` | Open | Read-only inspection of `.SLDPRT`, `.SLDASM`, and `.SLDDRW` (features, dimensions, bodies, volume, bbox, concave cylindrical holes, components, interferences, drawing views/sheets/balloons/BOM tables). |
| `cad_verify` | **Spec-First** | Independently verifies all task parts, assemblies, and optional `drawings[]` against `spec.json`, captures focused interference-highlight PNGs on collision, and writes `checks/report.{json,md}`. |
| `cad_render` | **Spec-First** | Renders shaded multi-view PNGs (`SaveBMP` → `zlib` PNG, language-independent `swStandardViews_e`) into `runs/<task_id>/images/`. |
| `cad_export` | **Spec-First** *(Open for `.SLDDRW`)* | Exports `.SLDPRT`/`.SLDASM` to AP214 STEP (`StepCheck`) and optional single-file STL, or `.SLDDRW` to `PDF` / `1:1 DXF` / `DWG` / `PNG` (`DrawingCheck`). |
| `cad_finalize` | **Spec-First** | Removes `.scratch/`, closes task docs, releases SW working-dir lock, restores user SW preferences, writes `manifest.json` (including `drawings`), and optionally shuts down SW. |

### Direct CLI Subcommands

Every MCP tool is also exposed as a direct CLI subcommand on `sworks-mcp.exe`:

```powershell
# Environment & SolidWorks 2021-2026 discovery check
.\target\release\sworks-mcp.exe doctor

# Standalone one-click 3D-to-2D GB engineering drawing (no spec.json required)
.\target\release\sworks-mcp.exe drawing path\to\part_or_model.STEP --out-dir runs\step_drw --standard gb --formats slddrw,pdf,dxf,png

# Full assembly drawing pack (BOM + AutoBalloon + cascaded child part drawings + merged _pack.pdf)
.\target\release\sworks-mcp.exe drawing bracket_shaft_asm.SLDASM --task-id bracket_shaft_demo --pack --standard gb

# Re-export an existing .SLDDRW to vector PDF and 1:1 millimeter DXF with DrawingCheck
.\target\release\sworks-mcp.exe export runs\step_drw\drawings\part_or_model.SLDDRW --formats pdf,dxf

# Dedicated SolidWorks session lifecycle
.\target\release\sworks-mcp.exe session status
.\target\release\sworks-mcp.exe session shutdown
```

---

## Architecture & Repository Layout

```text
sworks-mcp/
├── Cargo.toml                  # Rust crate & binary (sworks-mcp.exe)
├── sworks.json                 # Zero-config defaults (auto SW 2021-2026 & Python discovery)
├── spec.schema.json            # Draft 2020-12 contract schema (also embedded as fallback)
├── plugin.json                 # Antigravity plugin manifest
├── mcp_config.json             # Antigravity MCP config
├── .mcp.json                   # Claude Code / Codex / generic MCP config
├── .claude-plugin/plugin.json  # Claude Code plugin manifest
├── AGENTS.md                   # Engineering & modeling rules
├── rules/AGENTS.md             # Antigravity persistent plugin rules
├── docs/sw_calibration.md      # SolidWorks 2021-2026 official API & COM calibration reference
├── skills/                     # 4 Agent Skills: sw-spec-planner, sw-part-modeling, sw-assembly-verify, sw-drawing-2d
├── src/                        # Rust MCP server (Stdio / HTTP / CLI), Spec-First gate, warm worker pool
├── sw_kit/                     # Python SolidWorks 2021-2026 COM runtime & warm JSON-lines worker
└── tests/                      # demo_spec.json, integration_tests.rs, test_sw_kit.py, e2e_sw.py
```

---

## Development & Testing

```powershell
# Build optimized stripped release binary (0 warnings)
cargo build --release

# Rust unit + integration tests (no SolidWorks launch required)
cargo test

# Python pure-logic unit tests (incl. SW 2021-2026 compat, drawing reflow, PDF merger & DrawingCheck)
python -m unittest tests/test_sw_kit.py

# Full live SolidWorks E2E acceptance (Stdio MCP + HTTP /mcp, all 10 tools + 2D drawings + STEP-to-2D)
python tests/e2e_sw.py
```

## Scope Boundaries

- **Included**: Full **3D + 2D engineering loop** across **SolidWorks 2021–2026** — parametric `.SLDPRT` parts, `.SLDASM` assemblies, `cad_verify`, multi-view PNG renders, AP214 STEP (`StepCheck`) & single-file STL, `.SLDDRW` GB/ISO/ANSI 2D engineering drawings (`cad_drawing` & `DrawingBuilder`), BOM tables & `AutoBalloon5`, `pack=true` multi-page PDF drawing packs, `1:1` DXF/DWG & PDF export (`DrawingCheck`), and direct `.STEP`/`.STP` import-to-2D drawing generation.
- **Out of Scope**: External STEP reverse-engineering into parametric 3D feature trees.

## Glama MCP Listing

Explore `sworks-mcp` on the [Glama MCP Server Directory](https://glama.ai/mcp/servers/rime187/sworks-mcp) before installing — you can:

- browse the server's metadata, license, and quality/maintenance score
- inspect and test MCP servers using [MCP Inspector](https://glama.ai/mcp/inspector)

<a href="https://glama.ai/mcp/servers/rime187/sworks-mcp">
  <img width="380" height="200" src="https://glama.ai/mcp/servers/rime187/sworks-mcp/badges/card.svg" alt="sworks-mcp MCP server – quality and maintenance score on Glama" />
</a>

## License

Released under the [MIT License](./LICENSE).
