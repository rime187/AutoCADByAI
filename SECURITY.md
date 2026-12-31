# Security Policy

## Supported Versions

Security updates are provided for the latest minor release series of `sworks-mcp`:

| Version | Supported |
| :--- | :--- |
| `0.2.x` | Yes |
| `< 0.2.0` | No |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues, discussions, or pull requests.**

Report suspected vulnerabilities privately via **GitHub Private Vulnerability Reporting**:

- **Advisory Submission**: <https://github.com/rime187/sworks-mcp/security/advisories/new>

Please include:
1. Affected `sworks-mcp` version (or commit SHA), host Windows version, and SolidWorks version (if applicable).
2. Minimal reproduction steps, CLI arguments, or JSON-RPC / `spec.json` payload.
3. Expected vs. observed security impact (e.g., path escape, unintended process attachment, denial of service).

You can expect an initial acknowledgment within **72 hours** and status updates as triage and remediation progress.

## Security Architecture & Controls

`sworks-mcp` is designed for deterministic, local SolidWorks CAD automation with defense-in-depth boundaries between the MCP client, the Rust server, and the SolidWorks COM runtime:

- **Spec-First JSON Schema Gating**: All 3D modeling, `cad_run_script`, verification, rendering, 3D export, and finalization tools enforce a hard gate (`SPEC_GATE_BLOCKED`) backed by Draft 2020-12 JSON Schema validation (`spec.schema.json`) initialized via `cad_spec_init`.
- **Strict Path & Identifier Validation**: Every `task_id`, entity ID, and file/output path is validated in Rust before touching the filesystem or COM layer. Path traversal (`..`), drive-relative paths (`C:foo`), Win32 device namespaces (`\\.\`), NTFS Alternate Data Streams (`:`), Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), control characters, trailing dots/spaces, and paths exceeding Win32 ANSI/CP936 `MAX_PATH` (`260` bytes) are rejected.
- **Dedicated SolidWorks Process & ROT Isolation**: `sworks-mcp` attaches only to its own dedicated SolidWorks instance in the Running Object Table (`SolidWorks_PID_<pid>`), verified by matching both the OS `PID` and 64-bit process `creation_filetime` plus executable path. It never attaches to, modifies, or terminates user-opened SolidWorks windows. Concurrent tool calls are serialized via an exclusive cross-process file lock (`.cad/sw.lock`).
- **Local-Only Transport Defaults**: `sworks-mcp` defaults to local `stdio` MCP transport. Optional Streamable HTTP (`serve --http 127.0.0.1:<port>`) enforces a `4 MiB` request body limit and must only be bound to `127.0.0.1` loopback interfaces—never expose the HTTP endpoint on untrusted networks.
- **Preference Backup/Restore & Ephemeral Script Hygiene**: SolidWorks user preferences (UI prompts, STEP AP214, 1:1 DXF, and image capture settings) are snapshotted to `.cad/sw_*_orig*` before mutation and readback-restored automatically. Temporary `cad_run_script` scripts execute inside `runs/<task_id>/.scratch/`, are deleted immediately upon success, and are purged by `cad_finalize`.
- **Local Execution Trust Model**: By design, `cad_run_script` executes Python modeling scripts against the local `sw_kit` SolidWorks COM runtime under the current OS user account. Only connect `sworks-mcp` to trusted MCP clients and prompts.
