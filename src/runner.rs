use crate::config::{config_file_path, AppConfig};
use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, ChildStdout, Command};
use tokio::sync::Mutex;
#[cfg(windows)]
use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RunnerError {
    pub code: String,
    pub message: String,
    #[serde(default)]
    pub traceback: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RunnerEnvelope {
    #[serde(default)]
    pub id: Option<u64>,
    pub ok: bool,
    pub command: String,
    #[serde(default)]
    pub data: Option<Value>,
    #[serde(default)]
    pub error: Option<RunnerError>,
    #[serde(default)]
    pub warnings: Vec<String>,
    #[serde(default)]
    pub stderr: String,
}

pub struct ScratchScriptGuard { scratch_dir: PathBuf, script_path: PathBuf, resolved: bool }

impl ScratchScriptGuard {
    pub fn create(task_dir: &Path, script_body: &str) -> Result<Self> {
        let scratch_dir = task_dir.join(".scratch");
        std::fs::create_dir_all(&scratch_dir).with_context(|| format!("Failed to create {}", scratch_dir.display()))?;
        let script_path = scratch_dir.join(format!("run_{}.py", uuid::Uuid::new_v4().simple()));
        std::fs::write(&script_path, script_body.as_bytes()).with_context(|| format!("Failed to write {}", script_path.display()))?;
        Ok(Self { scratch_dir, script_path, resolved: false })
    }

    pub fn script_path(&self) -> &Path { &self.script_path }

    pub fn mark_success(mut self) -> Result<()> {
        self.resolved = true;
        for p in [&self.script_path, &self.scratch_dir.join("last_failed.py")] {
            if p.exists() { std::fs::remove_file(p).with_context(|| format!("Failed to remove {}", p.display()))?; }
        }
        Ok(())
    }

    pub fn mark_failure(mut self) -> Result<PathBuf> {
        self.resolved = true;
        persist_failed_and_remove(&self.scratch_dir, &self.script_path)
    }
}

impl Drop for ScratchScriptGuard {
    fn drop(&mut self) {
        if !self.resolved {
            let _ = persist_failed_and_remove(&self.scratch_dir, &self.script_path);
            self.resolved = true;
        }
    }
}

fn persist_failed_and_remove(scratch_dir: &Path, script_path: &Path) -> Result<PathBuf> {
    let last_failed = scratch_dir.join("last_failed.py");
    if script_path.exists() {
        std::fs::copy(script_path, &last_failed).with_context(|| format!("Failed to save {}", last_failed.display()))?;
        std::fs::remove_file(script_path).with_context(|| format!("Failed to delete {}", script_path.display()))?;
    }
    Ok(last_failed)
}

pub fn runner_args(repo_root: &Path, cmd: &str, pairs: &[(&str, String)], flags: &[(&str, bool)]) -> Vec<String> {
    let mut args = vec![cmd.into(), "--config".into(), config_file_path(repo_root).display().to_string()];
    for (k, v) in pairs { args.extend([(*k).into(), v.clone()]); }
    for (flag, on) in flags { if *on { args.push((*flag).into()); } }
    args
}

struct LiveWorker { child: Child, stdin: ChildStdin, stdout: BufReader<ChildStdout>, next_id: u64 }
#[derive(Default)]
struct WorkerState { live: Option<LiveWorker>, unsupported: bool }
pub struct RunnerPool { use_worker: bool, state: Mutex<WorkerState> }

impl RunnerPool {
    pub fn new(use_worker: bool) -> Self {
        let disabled = ["SWORKS_MCP_NO_WORKER", "SW_CAD_NO_WORKER"].iter().any(|k| std::env::var(k).ok().is_some_and(|v| v == "1"));
        Self { use_worker: use_worker && !disabled, state: Mutex::new(WorkerState::default()) }
    }

    pub async fn run(
        &self,
        config: &AppConfig,
        repo_root: &Path,
        args: &[String],
        extra_env: &[(&str, String)],
        timeout_secs: u64,
    ) -> Result<(RunnerEnvelope, String)> {
        if !self.use_worker {
            return run_oneshot(config, repo_root, args, extra_env, timeout_secs).await;
        }
        let mut guard = self.state.lock().await;
        if let Some(w) = guard.live.as_mut() {
            if matches!(w.child.try_wait(), Ok(Some(_)) | Err(_)) { guard.live = None; }
        }
        let mut retried = false;
        loop {
            if guard.unsupported {
                drop(guard);
                return run_oneshot(config, repo_root, args, extra_env, timeout_secs).await;
            }
            if guard.live.is_none() {
                match spawn_worker(config, repo_root, timeout_secs).await? {
                    Some(w) => guard.live = Some(w),
                    None => { guard.unsupported = true; continue; }
                }
            }
            let Some(w) = guard.live.as_mut() else {
                return Err(anyhow!("Python worker unavailable"));
            };
            let req_id = w.next_id;
            w.next_id += 1;
            let env_map: HashMap<&str, &str> = extra_env.iter().map(|(k, v)| (*k, v.as_str())).collect();
            let mut line = serde_json::to_string(&json!({ "id": req_id, "argv": args, "env": env_map }))?;
            line.push('\n');
            let wrote = async { w.stdin.write_all(line.as_bytes()).await?; w.stdin.flush().await }.await;
            if wrote.is_err() {
                kill_worker(&mut guard.live).await;
                if !retried { retried = true; continue; }
                return Err(anyhow!("Failed writing request to Python worker"));
            }
            let mut resp = String::new();
            match tokio::time::timeout(Duration::from_secs(timeout_secs.max(1)), w.stdout.read_line(&mut resp)).await {
                Ok(Ok(0)) => { kill_worker(&mut guard.live).await; return Err(anyhow!("Persistent Python worker exited unexpectedly (EOF)")); }
                Ok(Ok(_)) => {
                    let mut env = parse_runner_envelope(&resp).with_context(|| format!("Invalid JSON from Python worker: '{}'", resp.trim()))?;
                    if env.id.is_some() && env.id != Some(req_id) {
                        kill_worker(&mut guard.live).await;
                        return Err(anyhow!("Worker ID mismatch: expected {req_id}, got {:?}", env.id));
                    }
                    let stderr = std::mem::take(&mut env.stderr);
                    return Ok((env, stderr));
                }
                Ok(Err(e)) => { kill_worker(&mut guard.live).await; return Err(anyhow!("Worker read error: {e}")); }
                Err(_) => {
                    kill_worker(&mut guard.live).await;
                    return Err(anyhow!("Process '{}' timed out after {timeout_secs}s and was terminated", config.resolved_python()));
                }
            }
        }
    }
}

async fn kill_worker(slot: &mut Option<LiveWorker>) {
    if let Some(mut w) = slot.take() { let _ = w.child.kill().await; let _ = w.child.wait().await; }
}

async fn spawn_worker(config: &AppConfig, repo_root: &Path, timeout_secs: u64) -> Result<Option<LiveWorker>> {
    let py = config.resolved_python();
    let mut cmd = Command::new(&py);
    cmd.args(["-u", "-m", "sw_kit.runner", "--worker"])
        .current_dir(repo_root)
        .env("SWORKS_MCP_ROOT", repo_root).env("SW_CAD_ROOT", repo_root)
        .env("PYTHONPATH", repo_root)
        .env("PYTHONIOENCODING", "utf-8").env("PYTHONUTF8", "1")
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped())
        .kill_on_drop(true);
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    let mut child = cmd.spawn().with_context(|| format!("Failed to spawn '{py}'"))?;
    let stdin = child.stdin.take().ok_or_else(|| anyhow!("Missing worker stdin"))?;
    let mut stdout = BufReader::new(child.stdout.take().ok_or_else(|| anyhow!("Missing worker stdout"))?);
    if let Some(mut err_pipe) = child.stderr.take() {
        tokio::spawn(async move { let mut b = [0u8; 4096]; while matches!(err_pipe.read(&mut b).await, Ok(n) if n > 0) {} });
    }
    let mut banner = String::new();
    let ready = tokio::time::timeout(Duration::from_secs(timeout_secs.clamp(5, 30)), stdout.read_line(&mut banner)).await;
    let ok = matches!(ready, Ok(Ok(n)) if n > 0)
        && serde_json::from_str::<Value>(banner.trim()).ok().and_then(|v| v.get("ready").and_then(Value::as_bool)) == Some(true);
    if ok { Ok(Some(LiveWorker { child, stdin, stdout, next_id: 1 })) }
    else { let _ = child.kill().await; let _ = child.wait().await; Ok(None) }
}

pub async fn run_oneshot(config: &AppConfig, repo_root: &Path, args: &[String], extra_env: &[(&str, String)], timeout_secs: u64) -> Result<(RunnerEnvelope, String)> {
    let mut full = Vec::with_capacity(args.len() + 2);
    full.extend(["-m".into(), "sw_kit.runner".into()]);
    full.extend(args.iter().cloned());
    let mut envs = vec![
        ("SWORKS_MCP_ROOT".into(), repo_root.display().to_string()),
        ("SW_CAD_ROOT".into(), repo_root.display().to_string()),
        ("PYTHONPATH".into(), repo_root.display().to_string()),
        ("PYTHONIOENCODING".into(), "utf-8".into()),
        ("PYTHONUTF8".into(), "1".into()),
    ];
    envs.extend(extra_env.iter().map(|(k, v)| ((*k).to_string(), v.clone())));
    let py = config.resolved_python();
    let (exit_code, stdout, stderr) = spawn_with_timeout(&py, &full, &envs, Some(repo_root), timeout_secs).await?;
    let env = parse_runner_envelope(&stdout).with_context(|| {
        format!("Python runner did not return valid JSON envelope (exit={exit_code:?}, stderr='{}', stdout='{}')", stderr.trim(), stdout.trim())
    })?;
    Ok((env, stderr))
}

pub async fn spawn_with_timeout(program: &str, args: &[String], envs: &[(String, String)], cwd: Option<&Path>, timeout_secs: u64) -> Result<(Option<i32>, String, String)> {
    let mut cmd = Command::new(program);
    if let Some(dir) = cwd { cmd.current_dir(dir); }
    cmd.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped())
        .kill_on_drop(true);
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    for (k, v) in envs { cmd.env(k, v); }
    let mut child = cmd.spawn().with_context(|| format!("Failed to spawn process '{program}'"))?;
    let mut out_p = child.stdout.take().ok_or_else(|| anyhow!("Failed to capture stdout"))?;
    let mut err_p = child.stderr.take().ok_or_else(|| anyhow!("Failed to capture stderr"))?;
    let out_t = tokio::spawn(async move { let mut b = Vec::new(); let _ = out_p.read_to_end(&mut b).await; String::from_utf8_lossy(&b).into_owned() });
    let err_t = tokio::spawn(async move { let mut b = Vec::new(); let _ = err_p.read_to_end(&mut b).await; String::from_utf8_lossy(&b).into_owned() });

    match tokio::time::timeout(Duration::from_secs(timeout_secs.max(1)), child.wait()).await {
        Ok(res) => Ok((res.context("Failed waiting for child")?.code(), out_t.await.unwrap_or_default(), err_t.await.unwrap_or_default())),
        Err(_) => {
            let _ = child.kill().await;
            let _ = child.wait().await;
            let (out, err) = (out_t.await.unwrap_or_default(), err_t.await.unwrap_or_default());
            Err(anyhow!("Process '{program}' timed out after {timeout_secs}s and was terminated (stderr: '{}', stdout: '{}')", err.trim(), out.trim()))
        }
    }
}

pub fn parse_runner_envelope(stdout: &str) -> Result<RunnerEnvelope> {
    let t = stdout.trim();
    if t.is_empty() { return Err(anyhow!("Empty stdout from runner")); }
    if let Ok(env) = serde_json::from_str::<RunnerEnvelope>(t) { return Ok(env); }
    for line in t.lines().rev().map(str::trim).filter(|l| l.starts_with('{') && l.ends_with('}')) {
        if let Ok(env) = serde_json::from_str::<RunnerEnvelope>(line) { return Ok(env); }
    }
    Err(anyhow!("Could not parse RunnerEnvelope JSON from stdout"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scratch_script_raii_lifecycle() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_scratch_{}", uuid::Uuid::new_v4()));
        let scratch = tmp.join(".scratch");
        std::fs::create_dir_all(&scratch).unwrap();

        let g_fail = ScratchScriptGuard::create(&tmp, "print('bad')").unwrap();
        let tp = g_fail.script_path().to_path_buf();
        let fp = g_fail.mark_failure().unwrap();
        assert!(!tp.exists() && fp == scratch.join("last_failed.py") && std::fs::read_to_string(&fp).unwrap() == "print('bad')");

        let g_ok = ScratchScriptGuard::create(&tmp, "print('ok')").unwrap();
        let tp_ok = g_ok.script_path().to_path_buf();
        g_ok.mark_success().unwrap();
        assert!(!tp_ok.exists() && !scratch.join("last_failed.py").exists());

        let dropped_tp;
        { dropped_tp = ScratchScriptGuard::create(&tmp, "print('dropped')").unwrap().script_path().to_path_buf(); }
        assert!(!dropped_tp.exists() && std::fs::read_to_string(scratch.join("last_failed.py")).unwrap() == "print('dropped')");
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn runner_cli_flag_builders() {
        let root = Path::new("d:\\repo");
        let rs = runner_args(root, "run-script", &[("--kind", "part".into()), ("--script", "a.py".into()), ("--task-dir", "t".into()), ("--spec", "s.json".into())], &[]);
        assert_eq!(rs[0], "run-script");
        assert!(rs.contains(&"--task-dir".to_string()) && rs.contains(&"--spec".to_string()) && rs.contains(&"--script".to_string()));
        let fnz = runner_args(root, "finalize", &[("--task-dir", "t".into())], &[("--shutdown", true)]);
        assert_eq!(fnz[0], "finalize");
        assert!(fnz.contains(&"--shutdown".to_string()));
    }

    #[tokio::test]
    async fn timeout_kills_process_and_stdout_parses_envelope() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_proc_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let json_file = tmp.join("env.json");
        std::fs::write(&json_file, r#"{"ok":true,"command":"doctor","data":{"ready":true},"error":null,"warnings":[]}"#).unwrap();

        #[cfg(windows)]
        let (_, stdout, _) = spawn_with_timeout("cmd.exe", &["/C".into(), "type".into(), json_file.display().to_string()], &[], None, 5).await.unwrap();
        #[cfg(not(windows))]
        let (_, stdout, _) = spawn_with_timeout("cat", &[json_file.display().to_string()], &[], None, 5).await.unwrap();
        let env = parse_runner_envelope(&stdout).unwrap();
        assert!(env.ok && env.command == "doctor");

        #[cfg(windows)]
        let err = spawn_with_timeout("powershell.exe", &["-NoProfile".into(), "-Command".into(), "Start-Sleep -Seconds 10".into()], &[], None, 1).await.unwrap_err();
        #[cfg(not(windows))]
        let err = spawn_with_timeout("sleep", &["10".into()], &[], None, 1).await.unwrap_err();
        assert!(err.to_string().contains("timed out"));
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
