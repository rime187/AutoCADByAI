use crate::config::cad_state_dir;
use anyhow::{anyhow, Context, Result};
use serde_json::{json, Value};
#[cfg(windows)]
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tokio::sync::{Mutex, OwnedMutexGuard};
#[cfg(windows)]
use windows_sys::Win32::Foundation::{CloseHandle, FILETIME, HANDLE, INVALID_HANDLE_VALUE};
#[cfg(windows)]
use windows_sys::Win32::Storage::FileSystem::{
    CreateFileW, LockFileEx, UnlockFileEx, FILE_ATTRIBUTE_NORMAL, FILE_GENERIC_READ,
    FILE_GENERIC_WRITE, FILE_SHARE_READ, FILE_SHARE_WRITE, LOCKFILE_EXCLUSIVE_LOCK, OPEN_ALWAYS,
};
#[cfg(windows)]
use windows_sys::Win32::System::IO::OVERLAPPED;
#[cfg(windows)]
use windows_sys::Win32::System::Threading::{
    GetExitCodeProcess, GetProcessTimes, OpenProcess, QueryFullProcessImageNameW,
    PROCESS_QUERY_LIMITED_INFORMATION,
};

#[cfg(windows)]
struct Win32FileLock(isize);

#[cfg(windows)]
impl Win32FileLock {
    fn acquire_blocking(lock_path: &Path) -> Result<Self> {
        if let Some(p) = lock_path.parent() {
            std::fs::create_dir_all(p).with_context(|| format!("Failed to create {}", p.display()))?;
        }
        let wide: Vec<u16> = lock_path.as_os_str().encode_wide().chain(Some(0)).collect();
        let h: HANDLE = unsafe {
            CreateFileW(
                wide.as_ptr(), FILE_GENERIC_READ | FILE_GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                std::ptr::null(), OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, std::ptr::null_mut(),
            )
        };
        if h == INVALID_HANDLE_VALUE || h.is_null() {
            return Err(anyhow!("CreateFileW failed for {}: {}", lock_path.display(), std::io::Error::last_os_error()));
        }
        let mut ov: OVERLAPPED = unsafe { std::mem::zeroed() };
        if unsafe { LockFileEx(h, LOCKFILE_EXCLUSIVE_LOCK, 0, 1, 0, &mut ov) } == 0 {
            let err = std::io::Error::last_os_error();
            unsafe { CloseHandle(h); }
            return Err(anyhow!("LockFileEx failed for {}: {err}", lock_path.display()));
        }
        Ok(Self(h as isize))
    }
}

#[cfg(windows)]
impl Drop for Win32FileLock {
    fn drop(&mut self) {
        if self.0 != 0 {
            let h = self.0 as HANDLE;
            let mut ov: OVERLAPPED = unsafe { std::mem::zeroed() };
            unsafe { UnlockFileEx(h, 0, 1, 0, &mut ov); CloseHandle(h); }
            self.0 = 0;
        }
    }
}

#[cfg(not(windows))]
struct Win32FileLock;

#[cfg(not(windows))]
impl Win32FileLock {
    fn acquire_blocking(lock_path: &Path) -> Result<Self> {
        if let Some(p) = lock_path.parent() {
            std::fs::create_dir_all(p).with_context(|| format!("Failed to create {}", p.display()))?;
        }
        let _ = std::fs::OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(false)
            .open(lock_path)
            .with_context(|| format!("Failed to open {}", lock_path.display()))?;
        Ok(Self)
    }
}

pub struct SwLockGuard { file_lock: Option<Win32FileLock>, in_process: OwnedMutexGuard<()> }

impl SwLockGuard {
    pub async fn release(mut self) {
        if let Some(fl) = self.file_lock.take() {
            #[cfg(windows)]
            let _ = tokio::task::spawn_blocking(move || drop(fl)).await;
            #[cfg(not(windows))]
            let _ = fl;
        }
        drop(self.in_process);
    }
}

#[derive(Clone)]
pub struct SwSessionLock { in_process: Arc<Mutex<()>>, lock_path: PathBuf }

impl SwSessionLock {
    pub fn new(repo_root: &Path) -> Self {
        Self { in_process: Arc::new(Mutex::new(())), lock_path: cad_state_dir(repo_root).join("sw.lock") }
    }

    pub async fn acquire(&self) -> Result<SwLockGuard> {
        let in_process = Arc::clone(&self.in_process).lock_owned().await;
        let path = self.lock_path.clone();
        let fl = tokio::task::spawn_blocking(move || Win32FileLock::acquire_blocking(&path))
            .await.map_err(|e| anyhow!("Lock task join error: {e}"))??;
        Ok(SwLockGuard { file_lock: Some(fl), in_process })
    }
}

fn read_pid_record(cad_dir: &Path) -> Option<(u32, u64)> {
    let raw = std::fs::read_to_string(cad_dir.join("sw_pid.txt")).ok()?;
    let (p, ct) = raw.trim().split_once('\t')?;
    Some((p.parse().ok()?, ct.parse().ok()?))
}

#[cfg(windows)]
fn norm_win(p: &str) -> String {
    p.trim().trim_start_matches(r"\\?\").replace('/', "\\").to_ascii_lowercase()
}

#[cfg(windows)]
pub fn is_owned_sw_process(pid: u32, expected_ct: u64, sw_exe: &Path) -> bool {
    if pid == 0 { return false; }
    let h = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    if h.is_null() { return false; }
    let ok = (|| {
        let mut code = 0u32;
        if unsafe { GetExitCodeProcess(h, &mut code) } == 0 || code != 259 { return false; }
        let (mut ct, mut et, mut kt, mut ut): (FILETIME, FILETIME, FILETIME, FILETIME) = unsafe { std::mem::zeroed() };
        if unsafe { GetProcessTimes(h, &mut ct, &mut et, &mut kt, &mut ut) } == 0 { return false; }
        if (((ct.dwHighDateTime as u64) << 32) | (ct.dwLowDateTime as u64)) != expected_ct { return false; }
        let mut buf = [0u16; 1024];
        let mut len = buf.len() as u32;
        if unsafe { QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut len) } == 0 { return false; }
        let used = (len as usize).min(buf.len());
        norm_win(&String::from_utf16_lossy(&buf[..used])) == norm_win(&sw_exe.display().to_string())
    })();
    unsafe { CloseHandle(h); }
    ok
}

#[cfg(not(windows))]
pub fn is_owned_sw_process(_pid: u32, _expected_ct: u64, _sw_exe: &Path) -> bool {
    false
}

/// Pure-Rust zero-subprocess fast path for `cad_session(status|shutdown)` when no owned SW is alive.
pub fn fast_offline_session_response(repo_root: &Path, sw_exe: &Path, action: &str) -> Option<Value> {
    if !matches!(action, "status" | "shutdown") { return None; }
    let cad = cad_state_dir(repo_root);
    let prefs_ok = !cad.join("sw_pref_orig.txt").is_file()
        && !cad.join("sw_export_prefs_orig.json").is_file()
        && !cad.join("sw_anim_prefs_orig.json").is_file()
        && !cad.join("sw_dxf_prefs_orig.json").is_file()
        && !cad.join("sw_img_prefs_orig.json").is_file();
    let msg = match read_pid_record(&cad) {
        None => if action == "status" { "No dedicated SolidWorks session recorded".into() }
                else { "No dedicated SolidWorks session to shut down".into() },
        Some((pid, ct)) => {
            if is_owned_sw_process(pid, ct, sw_exe) { return None; }
            if read_pid_record(&cad) == Some((pid, ct)) { let _ = std::fs::remove_file(cad.join("sw_pid.txt")); }
            if action == "status" { format!("Stale PID record {pid} cleared (process no longer owned/alive)") }
            else { format!("PID {pid} was not owned/alive; cleared stale record without touching external processes") }
        }
    };
    Some(json!({
        "action": action, "running": false, "owned": false, "pid": null, "creation_filetime": null,
        "memory_gb": null, "rot_connected": false, "prefs_restored": prefs_ok, "message": msg,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn session_lock_acquires_and_releases_across_awaits() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_lock_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let lock = SwSessionLock::new(&tmp);
        let g1 = lock.acquire().await.unwrap();
        tokio::task::yield_now().await;
        assert!(tmp.join(".cad/sw.lock").is_file());
        g1.release().await;
        lock.acquire().await.unwrap().release().await;
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn fast_offline_session_handles_missing_and_stale_pid() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_sess_{}", uuid::Uuid::new_v4()));
        let cad = tmp.join(".cad");
        std::fs::create_dir_all(&cad).unwrap();
        let sw_exe = Path::new(r"C:\Program Files\SOLIDWORKS2023\SOLIDWORKS\SLDWORKS.exe");
        let r1 = fast_offline_session_response(&tmp, sw_exe, "status").unwrap();
        assert_eq!(r1["running"], false);
        assert_eq!(r1["prefs_restored"], true);
        std::fs::write(cad.join("sw_pid.txt"), "999999\t123456\n").unwrap();
        let r2 = fast_offline_session_response(&tmp, sw_exe, "shutdown").unwrap();
        assert_eq!(r2["running"], false);
        assert!(!cad.join("sw_pid.txt").exists());
        std::fs::write(cad.join("sw_img_prefs_orig.json"), "{}").unwrap();
        assert_eq!(fast_offline_session_response(&tmp, sw_exe, "status").unwrap()["prefs_restored"], false);
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
