use anyhow::{anyhow, bail, Context, Result};
use serde::{Deserialize, Deserializer, Serialize};
use std::ffi::OsStr;
#[cfg(windows)]
use std::os::windows::ffi::OsStrExt;
#[cfg(windows)]
use std::path::{Component, Prefix};
use std::path::{Path, PathBuf};
#[cfg(windows)]
use windows_sys::Win32::Globalization::{GetACP, WideCharToMultiByte, CP_ACP};
#[cfg(windows)]
use windows_sys::Win32::System::Registry::{
    RegCloseKey, RegOpenKeyExW, RegQueryValueExW, HKEY, HKEY_CLASSES_ROOT, HKEY_CURRENT_USER,
    HKEY_LOCAL_MACHINE, KEY_READ, REG_EXPAND_SZ, REG_SZ,
};

pub const MIN_SW_YEAR: u16 = 2021;
pub const MAX_SW_YEAR: u16 = 2026;
#[cfg_attr(not(windows), allow(dead_code))]
pub const SUPPORTED_SW_YEARS: [u16; 6] = [2021, 2022, 2023, 2024, 2025, 2026];

fn default_auto() -> String { "auto".into() }
fn default_runs_dir() -> String { "runs".into() }
fn default_py_timeout() -> u64 { 300 }
fn default_sw_timeout() -> u64 { 180 }
fn default_recycle_gb() -> f64 { 3.5 }

fn deser_sw_version<'de, D: Deserializer<'de>>(d: D) -> std::result::Result<String, D::Error> {
    let v = serde_json::Value::deserialize(d)?;
    match v {
        serde_json::Value::Null => Ok("auto".into()),
        serde_json::Value::String(s) => Ok(if s.trim().is_empty() { "auto".into() } else { s.trim().into() }),
        serde_json::Value::Number(n) => Ok(n.to_string()),
        _ => Err(serde::de::Error::custom("solidworks_version must be 'auto' or a year (2021..2026)")),
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppConfig {
    #[serde(default = "default_auto", deserialize_with = "deser_sw_version")]
    pub solidworks_version: String,
    #[serde(default = "default_auto")]
    pub solidworks_dir: String,
    #[serde(default = "default_auto")]
    pub python: String,
    #[serde(default = "default_runs_dir")]
    pub runs_dir: String,
    #[serde(default = "default_py_timeout")]
    pub python_timeout_secs: u64,
    #[serde(default = "default_sw_timeout")]
    pub sw_connect_timeout_secs: u64,
    #[serde(default = "default_recycle_gb")]
    pub sw_memory_recycle_gb: f64,
}

#[cfg(test)]
impl Default for AppConfig {
    fn default() -> Self {
        Self {
            solidworks_version: default_auto(), solidworks_dir: default_auto(), python: String::new(),
            runs_dir: default_runs_dir(), python_timeout_secs: default_py_timeout(),
            sw_connect_timeout_secs: default_sw_timeout(), sw_memory_recycle_gb: default_recycle_gb(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SwInstallInfo {
    pub year: Option<u16>,
    pub major_rev: Option<u16>,
    pub prog_id: String,
    pub dir: PathBuf,
    pub exe: PathBuf,
    pub source: String,
}

pub fn major_rev_from_year(year: u16) -> u16 { year.saturating_sub(1992) }
pub fn prog_id_for_year(year: u16) -> String { format!("SldWorks.Application.{}", major_rev_from_year(year)) }

pub fn parse_sw_version_year(raw: &str) -> Result<Option<u16>> {
    let t = raw.trim().to_ascii_lowercase();
    if t.is_empty() || t == "auto" { return Ok(None); }
    let yr: u16 = t.parse().map_err(|_| anyhow!("Invalid solidworks_version '{raw}'; expected 'auto' or 2021..2026"))?;
    if !(MIN_SW_YEAR..=MAX_SW_YEAR).contains(&yr) {
        bail!("Unsupported solidworks_version {yr}; supported range is {MIN_SW_YEAR}..={MAX_SW_YEAR}");
    }
    Ok(Some(yr))
}

#[cfg(windows)]
fn reg_read_string(root: HKEY, subkey: &str, value_name: &str) -> Option<String> {
    let wide_key: Vec<u16> = OsStr::new(subkey).encode_wide().chain(Some(0)).collect();
    let mut hkey: HKEY = std::ptr::null_mut();
    if unsafe { RegOpenKeyExW(root, wide_key.as_ptr(), 0, KEY_READ, &mut hkey) } != 0 { return None; }
    let wide_val: Vec<u16> = OsStr::new(value_name).encode_wide().chain(Some(0)).collect();
    let (mut kind, mut size) = (0u32, 0u32);
    let ok = unsafe { RegQueryValueExW(hkey, wide_val.as_ptr(), std::ptr::null(), &mut kind, std::ptr::null_mut(), &mut size) };
    let res = if ok == 0 && (kind == REG_SZ || kind == REG_EXPAND_SZ) && size >= 2 {
        let mut buf = vec![0u16; (size as usize).div_ceil(2)];
        if unsafe { RegQueryValueExW(hkey, wide_val.as_ptr(), std::ptr::null(), &mut kind, buf.as_mut_ptr() as *mut u8, &mut size) } == 0 {
            let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
            Some(String::from_utf16_lossy(&buf[..end]).trim().to_string())
        } else { None }
    } else { None };
    unsafe { RegCloseKey(hkey); }
    res.filter(|s| !s.is_empty())
}

#[cfg_attr(not(windows), allow(dead_code))]
pub fn parse_local_server_exe(raw: &str) -> Option<PathBuf> {
    let t = raw.trim();
    if let Some(rest) = t.strip_prefix('"') {
        if let Some(end) = rest.find('"') {
            let p = rest[..end].trim();
            return p.to_ascii_lowercase().ends_with(".exe").then(|| PathBuf::from(p));
        }
    }
    let low = t.to_ascii_lowercase();
    if let Some(idx) = low.find("sldworks.exe") {
        return Some(PathBuf::from(t[..idx + "sldworks.exe".len()].trim().trim_matches('"')));
    }
    let first = t.split_whitespace().next()?.trim_matches('"');
    first.to_ascii_lowercase().ends_with(".exe").then(|| PathBuf::from(first))
}

#[cfg(windows)]
pub fn discover_solidworks_installs() -> Vec<SwInstallInfo> {
    let mut found: Vec<SwInstallInfo> = Vec::new();
    let mut push = |exe: PathBuf, year: Option<u16>, source: String| {
        if !exe.is_file() { return; }
        let Some(dir) = exe.parent().map(Path::to_path_buf) else { return; };
        let key = dir.display().to_string().to_ascii_lowercase();
        if found.iter().any(|x| x.dir.display().to_string().to_ascii_lowercase() == key) { return; }
        let major_rev = year.map(major_rev_from_year);
        let prog_id = year.map(prog_id_for_year).unwrap_or_else(|| "SldWorks.Application".into());
        found.push(SwInstallInfo { year, major_rev, prog_id, dir, exe, source });
    };

    for &yr in SUPPORTED_SW_YEARS.iter().rev() {
        let rev = major_rev_from_year(yr);
        if let Some(clsid) = reg_read_string(HKEY_CLASSES_ROOT, &format!(r"SldWorks.Application.{rev}\CLSID"), "") {
            if let Some(raw) = reg_read_string(HKEY_CLASSES_ROOT, &format!(r"CLSID\{clsid}\LocalServer32"), "") {
                if let Some(exe) = parse_local_server_exe(&raw) {
                    push(exe, Some(yr), format!("HKCR:SldWorks.Application.{rev}"));
                }
            }
        }
        if let Some(folder) = reg_read_string(HKEY_LOCAL_MACHINE, &format!(r"SOFTWARE\SolidWorks\SOLIDWORKS {yr}\Setup"), "SolidWorks Folder") {
            push(PathBuf::from(folder).join("SLDWORKS.exe"), Some(yr), format!("HKLM:SOLIDWORKS {yr}"));
        }
    }
    if let Some(clsid) = reg_read_string(HKEY_CLASSES_ROOT, r"SldWorks.Application\CLSID", "") {
        if let Some(raw) = reg_read_string(HKEY_CLASSES_ROOT, &format!(r"CLSID\{clsid}\LocalServer32"), "") {
            if let Some(exe) = parse_local_server_exe(&raw) {
                push(exe, None, "HKCR:SldWorks.Application".into());
            }
        }
    }
    let pf = PathBuf::from(std::env::var("ProgramFiles").unwrap_or_else(|_| r"C:\Program Files".into()));
    for &yr in SUPPORTED_SW_YEARS.iter().rev() {
        for rel in [format!("SOLIDWORKS{yr}\\SOLIDWORKS"), format!("SOLIDWORKS {yr}\\SOLIDWORKS"), format!("SOLIDWORKS Corp\\SOLIDWORKS {yr}")] {
            push(pf.join(rel).join("SLDWORKS.exe"), Some(yr), "filesystem".into());
        }
    }
    push(pf.join(r"SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe"), None, "filesystem".into());
    found
}

#[cfg(not(windows))]
pub fn discover_solidworks_installs() -> Vec<SwInstallInfo> {
    Vec::new()
}

#[cfg_attr(not(windows), allow(dead_code))]
pub fn is_windowsapps_stub(p: &Path) -> bool {
    p.display().to_string().to_ascii_lowercase().contains(r"\microsoft\windowsapps\")
}

#[cfg(windows)]
pub fn discover_python_exe() -> Option<PathBuf> {
    let mut cands: Vec<PathBuf> = Vec::new();
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        let lp = PathBuf::from(&local);
        cands.push(lp.join(r"Python\bin\python.exe"));
        for minor in (9..=16).rev() {
            cands.push(lp.join(format!(r"Programs\Python\Python3{minor}\python.exe")));
        }
    }
    for root in [HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE] {
        for minor in (9..=16).rev() {
            if let Some(p) = reg_read_string(root, &format!(r"SOFTWARE\Python\PythonCore\3.{minor}\InstallPath"), "ExecutablePath") {
                cands.push(PathBuf::from(p));
            } else if let Some(d) = reg_read_string(root, &format!(r"SOFTWARE\Python\PythonCore\3.{minor}\InstallPath"), "") {
                cands.push(PathBuf::from(d).join("python.exe"));
            }
        }
    }
    if let Some(paths) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&paths) {
            cands.push(dir.join("python.exe"));
            cands.push(dir.join("python3.exe"));
        }
    }
    for minor in (9..=16).rev() {
        cands.push(PathBuf::from(format!(r"C:\Python3{minor}\python.exe")));
    }
    cands.into_iter().find(|p| p.is_file() && !is_windowsapps_stub(p))
}

#[cfg(not(windows))]
pub fn discover_python_exe() -> Option<PathBuf> {
    let paths = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&paths) {
        for name in ["python3", "python"] {
            let cand = dir.join(name);
            if cand.is_file() {
                return Some(cand);
            }
        }
    }
    None
}

impl AppConfig {
    pub fn resolved_python(&self) -> String {
        let raw = self.python.trim();
        if !raw.is_empty() && !raw.eq_ignore_ascii_case("auto") {
            return raw.to_string();
        }
        discover_python_exe()
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| if cfg!(windows) { "python.exe".into() } else { "python3".into() })
    }

    pub fn resolve_solidworks(&self) -> Result<SwInstallInfo> {
        let pinned = parse_sw_version_year(&self.solidworks_version)?;
        let raw_dir = self.solidworks_dir.trim();
        if !raw_dir.is_empty() && !raw_dir.eq_ignore_ascii_case("auto") {
            let dir = PathBuf::from(raw_dir);
            let exe = dir.join("SLDWORKS.exe");
            let major_rev = pinned.map(major_rev_from_year);
            let prog_id = pinned.map(prog_id_for_year).unwrap_or_else(|| "SldWorks.Application".into());
            return Ok(SwInstallInfo { year: pinned, major_rev, prog_id, dir, exe, source: "config".into() });
        }
        let installs = discover_solidworks_installs();
        if let Some(yr) = pinned {
            if let Some(hit) = installs.into_iter().find(|i| i.year == Some(yr)) { return Ok(hit); }
            bail!("SolidWorks {yr} was requested in sworks.json but was not found on this machine");
        }
        installs.into_iter().next().ok_or_else(|| anyhow!("No SolidWorks {MIN_SW_YEAR}-{MAX_SW_YEAR} installation found via registry or standard paths"))
    }

    pub fn resolved_sw_exe(&self) -> PathBuf {
        self.resolve_solidworks().map(|i| i.exe).unwrap_or_else(|_| PathBuf::from(&self.solidworks_dir).join("SLDWORKS.exe"))
    }
}

pub fn config_file_path(repo_root: &Path) -> PathBuf {
    let primary = repo_root.join("sworks.json");
    if primary.is_file() { return primary; }
    let legacy = repo_root.join("config").join("sw_cad.json");
    if legacy.is_file() { legacy } else { primary }
}
pub fn cad_state_dir(repo_root: &Path) -> PathBuf { repo_root.join(".cad") }
pub fn runs_root(repo_root: &Path, config: &AppConfig) -> PathBuf {
    let p = Path::new(&config.runs_dir);
    if p.is_absolute() { p.to_path_buf() } else { repo_root.join(p) }
}

fn has_config(d: &Path) -> bool { d.join("sworks.json").is_file() || d.join("config").join("sw_cad.json").is_file() }
fn find_root_up(start: &Path) -> Option<PathBuf> { start.ancestors().find(|d| has_config(d)).map(Path::to_path_buf) }

pub fn discover_repo_root() -> Result<PathBuf> {
    for var in ["SWORKS_MCP_ROOT", "SW_CAD_ROOT"] {
        if let Some(p) = std::env::var_os(var).map(PathBuf::from).filter(|p| has_config(p)) { return Ok(p); }
    }
    std::env::current_dir().ok().and_then(|d| find_root_up(&d))
        .or_else(|| std::env::current_exe().ok().and_then(|e| e.parent().and_then(find_root_up)))
        .ok_or_else(|| anyhow!("Could not locate repo root containing sworks.json"))
}

pub fn load_config(repo_root: &Path) -> Result<AppConfig> {
    let path = config_file_path(repo_root);
    let raw = std::fs::read_to_string(&path).with_context(|| format!("Failed to read {}", path.display()))?;
    let clean = raw.trim_start_matches('\u{feff}');
    let cfg: AppConfig = serde_json::from_str(clean).with_context(|| format!("Failed to parse {}", path.display()))?;
    parse_sw_version_year(&cfg.solidworks_version)?;
    if cfg.runs_dir.trim().is_empty() {
        bail!("runs_dir in {} cannot be empty", path.display());
    }
    validate_path_no_traversal(&cfg.runs_dir).with_context(|| format!("Invalid runs_dir in {}", path.display()))?;
    if !cfg.sw_memory_recycle_gb.is_finite() || cfg.sw_memory_recycle_gb <= 0.0 {
        bail!("sw_memory_recycle_gb in {} must be a finite positive number", path.display());
    }
    Ok(cfg)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum PathLengthStatus { Ok, Warn, Fail }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CheckedPathEntry { pub path: String, pub ansi_bytes: usize, pub status: PathLengthStatus }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PathCheckReport { pub acp: u32, pub max_bytes: usize, pub status: PathLengthStatus, pub checked_paths: Vec<CheckedPathEntry> }

#[cfg(windows)]
fn current_acp() -> u32 {
    unsafe { GetACP() }
}

#[cfg(not(windows))]
fn current_acp() -> u32 {
    65001
}

#[cfg(windows)]
pub fn ansi_byte_len_os(s: &OsStr) -> Result<(u32, usize)> {
    let acp = current_acp();
    let wide: Vec<u16> = s.encode_wide().collect();
    if wide.is_empty() { return Ok((acp, 0)); }
    let len = unsafe {
        WideCharToMultiByte(CP_ACP, 0, wide.as_ptr(), wide.len() as i32, std::ptr::null_mut(), 0, std::ptr::null(), std::ptr::null_mut())
    };
    if len <= 0 { bail!("WideCharToMultiByte failed (ACP={acp})"); }
    Ok((acp, len as usize))
}

#[cfg(not(windows))]
pub fn ansi_byte_len_os(s: &OsStr) -> Result<(u32, usize)> {
    Ok((65001, s.to_string_lossy().len()))
}

pub fn classify_ansi_path_bytes(bytes: usize) -> PathLengthStatus {
    if bytes >= 260 { PathLengthStatus::Fail } else if bytes >= 223 { PathLengthStatus::Warn } else { PathLengthStatus::Ok }
}

pub fn check_model_paths(paths: &[PathBuf]) -> Result<PathCheckReport> {
    let acp = current_acp();
    let (mut max_bytes, mut status) = (0usize, PathLengthStatus::Ok);
    let mut checked_paths = Vec::with_capacity(paths.len());
    for p in paths {
        let (_, ansi_bytes) = ansi_byte_len_os(p.as_os_str())?;
        let st = classify_ansi_path_bytes(ansi_bytes);
        max_bytes = max_bytes.max(ansi_bytes);
        status = status.max(st);
        checked_paths.push(CheckedPathEntry { path: p.display().to_string(), ansi_bytes, status: st });
    }
    Ok(PathCheckReport { acp, max_bytes, status, checked_paths })
}

pub fn check_spec_model_paths(
    repo_root: &Path,
    config: &AppConfig,
    task_id: &str,
    part_ids: &[String],
    assembly_ids: &[String],
    drawing_ids: &[String],
) -> Result<PathCheckReport> {
    let tdir = runs_root(repo_root, config).join(task_id);
    let models_dir = tdir.join("models");
    let drawings_dir = tdir.join("drawings");
    let paths: Vec<PathBuf> = part_ids.iter().map(|id| models_dir.join(format!("{id}.SLDPRT")))
        .chain(assembly_ids.iter().map(|id| models_dir.join(format!("{id}.SLDASM"))))
        .chain(drawing_ids.iter().map(|id| drawings_dir.join(format!("{id}.SLDDRW"))))
        .collect();
    check_model_paths(&paths)
}

pub fn check_baseline_doctor_path(repo_root: &Path, config: &AppConfig) -> Result<PathCheckReport> {
    let tdir = runs_root(repo_root, config).join("bracket_shaft_demo");
    check_model_paths(&[
        tdir.join("models").join("bracket_shaft_asm.SLDASM"),
        tdir.join("drawings").join("bracket_shaft_asm.SLDDRW"),
    ])
}

pub fn is_windows_reserved_device_stem(seg: &str) -> bool {
    let base = seg
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end_matches([' ', '\t', '.']);
    if base.is_empty() {
        return false;
    }
    let up = base.to_ascii_uppercase();
    if matches!(up.as_str(), "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$" | "CLOCK$") {
        return true;
    }
    if let Some(rest) = up.strip_prefix("COM").or_else(|| up.strip_prefix("LPT")) {
        if matches!(rest, "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "\u{00b9}" | "\u{00b2}" | "\u{00b3}") {
            return true;
        }
    }
    false
}

pub fn sanitize_stem_base(stem: &str) -> String {
    let mut s = String::with_capacity(stem.len().min(44));
    for ch in stem.chars() {
        if ch.is_ascii_alphanumeric() || ch == '_' || ch == '-' {
            s.push(ch);
        } else if !s.ends_with('_') {
            s.push('_');
        }
    }
    let trimmed = s
        .trim_start_matches(|c: char| !c.is_ascii_alphanumeric())
        .trim_end_matches(['_', '-']);
    let alnum_count = trimmed.chars().filter(|c| c.is_ascii_alphanumeric()).count();
    if trimmed.is_empty() || (!stem.is_ascii() && alnum_count < 2) {
        return "ext_model".into();
    }
    let capped = match trimmed.get(..44) {
        Some(sub) => sub.trim_end_matches(['_', '-']),
        None => trimmed,
    };
    if capped.is_empty() || is_windows_reserved_device_stem(capped) {
        "ext_model".into()
    } else {
        capped.to_string()
    }
}

pub fn sanitize_task_stem(stem: &str) -> String {
    format!("{}_drw", sanitize_stem_base(stem))
}

pub fn validate_safe_id(id: &str, label: &str) -> Result<()> {
    if id.is_empty() { bail!("{label} cannot be empty"); }
    if id.len() > 64 { bail!("{label} '{id}' exceeds maximum length of 64 characters"); }
    if id.contains("..") || id.contains(['/', '\\', '\0']) { bail!("{label} '{id}' contains forbidden path characters"); }
    if !id.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric) {
        bail!("{label} '{id}' must start with an ASCII alphanumeric character");
    }
    if !id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-') {
        bail!("{label} '{id}' must contain only ASCII alphanumeric, '_' or '-' characters");
    }
    if is_windows_reserved_device_stem(id) {
        bail!("{label} '{id}' is a reserved Windows device name");
    }
    Ok(())
}

pub fn validate_path_no_traversal(file: &str) -> Result<()> {
    if file.trim().is_empty() { bail!("File path cannot be empty"); }
    if file.contains('\0') { bail!("File path contains NUL byte"); }
    if file.chars().any(|c| (c as u32) < 0x20) {
        bail!("File path contains control characters in '{file}'");
    }
    let raw = file.trim_start_matches([' ', '\t']);
    for (idx, seg) in raw.split(['/', '\\']).enumerate() {
        if seg.is_empty() {
            continue;
        }
        if seg == ".." {
            bail!("Path traversal ('..') is forbidden in '{file}'");
        }
        if idx == 0 && seg.len() == 2 && seg.as_bytes()[0].is_ascii_alphabetic() && seg.as_bytes()[1] == b':' {
            continue;
        }
        if seg != "." && (seg.ends_with('.') || seg.ends_with(' ')) {
            bail!("Trailing dots or spaces in path segment '{seg}' are forbidden in '{file}'");
        }
        if is_windows_reserved_device_stem(seg) {
            bail!("Reserved Windows device name '{seg}' is forbidden in '{file}'");
        }
    }
    #[cfg(windows)]
    {
        let (mut has_prefix, mut has_root) = (false, false);
        for comp in Path::new(raw).components() {
            match comp {
                Component::ParentDir => bail!("Path traversal ('..') is forbidden in '{file}'"),
                Component::Prefix(p) => {
                    if matches!(p.kind(), Prefix::DeviceNS(_)) {
                        bail!("Win32 device namespace paths are forbidden in '{file}'");
                    }
                    has_prefix = true;
                }
                Component::RootDir => has_root = true,
                Component::Normal(os) => {
                    let s = os.to_string_lossy();
                    if s.contains(['<', '>', ':', '"', '|', '?', '*']) {
                        bail!("Forbidden Windows filename characters in '{file}'");
                    }
                }
                Component::CurDir => {}
            }
        }
        if has_prefix && !has_root { bail!("Drive-relative paths are forbidden in '{file}'"); }
    }
    #[cfg(not(windows))]
    {
        if raw.starts_with(r"\\.\") || raw.starts_with("//./") {
            bail!("Win32 device namespace paths are forbidden in '{file}'");
        }
        let body = raw.strip_prefix(r"\\?\").unwrap_or(raw);
        let rest = if body.len() >= 2 && body.as_bytes()[0].is_ascii_alphabetic() && body.as_bytes()[1] == b':' {
            let after = &body[2..];
            if !after.starts_with(['/', '\\']) {
                bail!("Drive-relative paths are forbidden in '{file}'");
            }
            after
        } else {
            body
        };
        for seg in rest.split(['/', '\\']) {
            if seg == ".." {
                bail!("Path traversal ('..') is forbidden in '{file}'");
            }
            if seg.contains(['<', '>', ':', '"', '|', '?', '*']) {
                bail!("Forbidden Windows filename characters in '{file}'");
            }
        }
    }
    Ok(())
}

#[cfg(windows)]
fn norm_win_components(p: &Path) -> Vec<String> {
    let raw = p.display().to_string();
    let stripped = raw.trim().trim_start_matches(r"\\?\");
    Path::new(stripped)
        .components()
        .filter(|c| !matches!(c, Component::CurDir))
        .map(|c| c.as_os_str().to_string_lossy().to_ascii_lowercase())
        .collect()
}

#[cfg(not(windows))]
fn norm_win_components(p: &Path) -> Vec<String> {
    let raw = p.display().to_string();
    let stripped = raw.trim().trim_start_matches(r"\\?\");
    stripped
        .split(['/', '\\'])
        .filter(|s| !s.is_empty() && *s != ".")
        .map(|s| s.to_ascii_lowercase())
        .collect()
}

pub fn path_is_within(child: &Path, parent: &Path) -> bool {
    if let (Ok(cc), Ok(cp)) = (std::fs::canonicalize(child), std::fs::canonicalize(parent)) {
        let c_segs = norm_win_components(&cc);
        let p_segs = norm_win_components(&cp);
        return c_segs.len() >= p_segs.len() && c_segs[..p_segs.len()] == p_segs[..];
    }
    let c_segs = norm_win_components(child);
    let p_segs = norm_win_components(parent);
    !p_segs.is_empty() && c_segs.len() >= p_segs.len() && c_segs[..p_segs.len()] == p_segs[..]
}

pub fn resolve_model_file(repo_root: &Path, config: &AppConfig, task_id: Option<&str>, file: &str) -> Result<PathBuf> {
    validate_path_no_traversal(file)?;
    let trimmed = file.trim();
    let p = Path::new(trimmed);
    if p.is_absolute() { return Ok(p.to_path_buf()); }
    if let Some(tid) = task_id {
        validate_safe_id(tid, "task_id")?;
        let tdir = runs_root(repo_root, config).join(tid);
        let cands = [
            tdir.join("models").join(p),
            tdir.join("drawings").join(p),
            tdir.join(p),
            repo_root.join(p),
        ];
        if let Some(hit) = cands.iter().find(|c| c.exists()) {
            return Ok(hit.clone());
        }
        if let Some(cwd_hit) = std::env::current_dir().ok().map(|d| d.join(p)).filter(|c| c.exists()) {
            return Ok(cwd_hit);
        }
        let default_idx = usize::from(trimmed.to_ascii_lowercase().ends_with(".slddrw"));
        return Ok(cands[default_idx].clone());
    }
    let repo_cand = repo_root.join(p);
    if repo_cand.exists() { return Ok(repo_cand); }
    Ok(std::env::current_dir().ok().map(|d| d.join(p)).filter(|c| c.exists()).unwrap_or(repo_cand))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sw_2021_2026_version_matrix_and_local_server_parser() {
        for (yr, rev) in [(2021, 29), (2022, 30), (2023, 31), (2024, 32), (2025, 33), (2026, 34)] {
            assert_eq!(major_rev_from_year(yr), rev);
            assert_eq!(prog_id_for_year(yr), format!("SldWorks.Application.{rev}"));
            assert_eq!(parse_sw_version_year(&yr.to_string()).unwrap(), Some(yr));
        }
        assert_eq!(parse_sw_version_year("auto").unwrap(), None);
        assert!(parse_sw_version_year("2020").is_err());
        assert!(parse_sw_version_year("2027").is_err());

        assert_eq!(
            parse_local_server_exe(r#""C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\sldworks.exe" /Embedding"#),
            Some(PathBuf::from(r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\sldworks.exe"))
        );
        assert_eq!(
            parse_local_server_exe(r"C:\Program Files\SOLIDWORKS2026\SOLIDWORKS\SLDWORKS.exe -Embedding"),
            Some(PathBuf::from(r"C:\Program Files\SOLIDWORKS2026\SOLIDWORKS\SLDWORKS.exe"))
        );

        let cfg: AppConfig = serde_json::from_str(r#"{"solidworks_version": 2026, "solidworks_dir": "auto", "python": "py.exe"}"#).unwrap();
        assert_eq!(cfg.solidworks_version, "2026");
    }

    #[test]
    fn gbk_max_path_and_classification() {
        let ascii = "d:\\cad\\runs\\demo\\models\\bracket.SLDPRT";
        let (acp, ascii_len) = ansi_byte_len_os(OsStr::new(ascii)).unwrap();
        assert_eq!(ascii_len, ascii.len());
        assert!(acp > 0);
        let cjk = "d:\\cad\\测试装配体\\bracket.SLDPRT";
        let (_, cjk_len) = ansi_byte_len_os(OsStr::new(cjk)).unwrap();
        if acp == 936 { assert_eq!(cjk_len, 32); } else { assert!(cjk_len >= cjk.chars().count()); }
        assert_eq!(classify_ansi_path_bytes(222), PathLengthStatus::Ok);
        assert_eq!(classify_ansi_path_bytes(223), PathLengthStatus::Warn);
        assert_eq!(classify_ansi_path_bytes(259), PathLengthStatus::Warn);
        assert_eq!(classify_ansi_path_bytes(260), PathLengthStatus::Fail);
    }

    #[test]
    fn reject_path_traversal_and_drive_relative() {
        for bad in [
            "../secret.SLDPRT",
            "sub\\..\\secret.SLDPRT",
            "..",
            "C:relative.SLDPRT",
            "",
            "CON",
            "con.SLDPRT",
            "runs/NUL/part.SLDPRT",
            "COM1.step",
            "lpt9.slddrw",
            "part.SLDPRT.",
            "part.SLDPRT ",
            "runs/trailing./part.SLDPRT",
            "runs/trailing /part.SLDPRT",
            "part.SLDPRT:ads",
            r"\\.\CON",
            r"\\.\PhysicalDrive0",
        ] {
            assert!(validate_path_no_traversal(bad).is_err(), "{bad}");
        }
        for bad_id in ["", "CON", "nul", "COM1", "LPT9", "-leading", "_leading", "a/b", ".."] {
            assert!(validate_safe_id(bad_id, "id").is_err(), "{bad_id}");
        }
        assert_eq!(sanitize_task_stem("CON"), "ext_model_drw");
        assert_eq!(sanitize_task_stem("com1"), "ext_model_drw");
        for ok in ["bracket.SLDPRT", "models/bracket.SLDPRT", "./models/bracket.SLDPRT", "D:\\temp\\bracket.SLDPRT", "/tmp/linux_dir/bracket.SLDPRT", "connector.SLDPRT"] {
            assert!(validate_path_no_traversal(ok).is_ok(), "{ok}");
        }
        assert!(path_is_within(Path::new(r"d:\Work\runs\demo\models\a.SLDPRT"), Path::new(r"D:\work\RUNS\demo")));
        assert!(!path_is_within(Path::new(r"D:\Work\runs\demo_other\models\a.SLDPRT"), Path::new(r"D:\Work\runs\demo")));
    }

    #[test]
    fn relative_file_resolution_order_and_sanitize_task_stem() {
        let tmp = std::env::temp_dir().join(format!("sworks_cfg_{}", uuid::Uuid::new_v4()));
        let (task_dir, models_dir, drawings_dir) = (
            tmp.join("runs/demo_task"),
            tmp.join("runs/demo_task/models"),
            tmp.join("runs/demo_task/drawings"),
        );
        std::fs::create_dir_all(&models_dir).unwrap();
        std::fs::create_dir_all(&drawings_dir).unwrap();
        std::fs::create_dir_all(task_dir.join("exports")).unwrap();
        std::fs::write(models_dir.join("partA.SLDPRT"), b"a").unwrap();
        std::fs::write(drawings_dir.join("partA.SLDDRW"), b"d").unwrap();
        std::fs::write(task_dir.join("exports/extra.txt"), b"b").unwrap();
        std::fs::write(tmp.join("root_file.SLDPRT"), b"c").unwrap();

        let cfg = AppConfig::default();
        assert_eq!(resolve_model_file(&tmp, &cfg, Some("demo_task"), "partA.SLDPRT").unwrap(), models_dir.join("partA.SLDPRT"));
        assert_eq!(resolve_model_file(&tmp, &cfg, Some("demo_task"), "partA.SLDDRW").unwrap(), drawings_dir.join("partA.SLDDRW"));
        assert_eq!(resolve_model_file(&tmp, &cfg, Some("demo_task"), "missing.SLDDRW").unwrap(), drawings_dir.join("missing.SLDDRW"));
        assert_eq!(resolve_model_file(&tmp, &cfg, Some("demo_task"), "exports/extra.txt").unwrap(), task_dir.join("exports/extra.txt"));
        assert_eq!(resolve_model_file(&tmp, &cfg, Some("demo_task"), "root_file.SLDPRT").unwrap(), tmp.join("root_file.SLDPRT"));
        assert!(resolve_model_file(&tmp, &cfg, Some("demo_task"), "../evil.SLDPRT").is_err());

        assert_eq!(sanitize_task_stem("bracket"), "bracket_drw");
        assert_eq!(sanitize_task_stem("Part V1.2 (Rev-A)"), "Part_V1_2_Rev-A_drw");
        assert_eq!(sanitize_task_stem("法兰盘支架"), "ext_model_drw");
        assert_eq!(sanitize_task_stem("---"), "ext_model_drw");
        let long_stem = sanitize_task_stem(&"a".repeat(80));
        assert_eq!(long_stem.len(), 48);
        assert!(long_stem.ends_with("_drw"));
        assert!(validate_safe_id(&long_stem, "task_id").is_ok());
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
