//! JSONL bridge between the webview and one `zen rpc` subprocess.
//!
//! The protocol mirrors `zenagent/cli/rpc.py`: the frontend writes request
//! objects (each carrying a client-chosen `id`), the subprocess answers with
//! exactly one `{"type":"result"}` or `{"type":"error"}` frame per request,
//! and any number of `{"type":"event", ...}` frames may arrive between them.
//! This module owns the child process, correlates result frames with pending
//! callers by id, and forwards everything else to the webview as Tauri
//! events (`rpc:frame`, `rpc:stderr`, `rpc:exit`).

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Emitter, State};

use crate::ShellOptions;

/// Shared pending-request registry: request id → one-shot result sender.
type Pending = Arc<Mutex<HashMap<String, Sender<Value>>>>;

struct Proc {
    /// Shared with the waiter thread (it polls `try_wait` under the lock so a
    /// concurrent kill from `stop_proc` can never race `wait`).
    child: Arc<Mutex<Child>>,
    stdin: Mutex<ChildStdin>,
    pending: Pending,
    /// Flipped false once the child is gone (reader EOF or waiter).
    alive: Arc<AtomicBool>,
}

/// Shared handle to the running subprocess slot. The inner `Arc` makes the
/// state cheaply cloneable so an async command can move a copy into a
/// `spawn_blocking` closure (which must be `'static`) without borrowing the
/// Tauri `State`.
#[derive(Clone, Default)]
pub struct RpcState {
    proc: Arc<Mutex<Option<Arc<Proc>>>>,
}

#[derive(Deserialize)]
pub struct StartOptions {
    /// Binary to launch; defaults to `zen`.
    #[serde(default)]
    pub bin: Option<String>,
    /// Working directory handed to `--cwd`.
    #[serde(default)]
    pub cwd: Option<String>,
    /// Extra CLI flags after `rpc` (e.g. `["--mode","plan"]`). MCP stays on:
    /// the shell's MCP/Plugins pages act through this child's manager.
    #[serde(default)]
    pub args: Vec<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct StartReport {
    pub pid: u32,
    /// True when the requested cwd no longer exists and the runtime was
    /// started without one — the webview must not re-remember that path.
    pub cwd_dropped: bool,
}

/// Why `rpc_start` could not run the CLI. `runtime_missing` is the one the UI
/// turns into a "no runtime" card; the JSON keys are camelCase for the webview.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct StartError {
    pub code: &'static str,
    pub bin: String,
    pub os_error: String,
}

/// What the shell found when asked where the runtime is (Settings → diagnostics).
#[derive(Serialize)]
pub struct RuntimeProbe {
    pub resolved: Option<String>,
    pub exists: bool,
    pub version: Option<String>,
}

/// The two boot-time policy flags the webview needs before its first paint,
/// folded into one round-trip. JSON keys are camelCase for the frontend.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct InitialState {
    pub updates_disabled: bool,
    pub self_updatable: bool,
}

/// One pending send: registered before the request hits stdin so an answer
/// racing the write can never miss its receiver.
struct Guard {
    pending: Pending,
    id: String,
}

impl Guard {
    fn register(pending: &Pending, id: String) -> (Self, Receiver<Value>) {
        let (tx, rx) = std::sync::mpsc::channel();
        pending.lock().unwrap().insert(id.clone(), tx);
        (Self {
            pending: Arc::clone(pending),
            id,
        }, rx)
    }
}

impl Drop for Guard {
    fn drop(&mut self) {
        self.pending.lock().unwrap().remove(&self.id);
    }
}

fn fail_all_pending(pending: &Pending, message: &str) {
    let mut map = pending.lock().unwrap();
    let ids: Vec<String> = map.keys().cloned().collect();
    for id in ids {
        if let Some(tx) = map.remove(&id) {
            let _ = tx.send(serde_json::json!({
                "type": "error", "id": id, "message": message,
            }));
        }
    }
}

fn kill_quiet(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
}

/// Stop the running subprocess: ask `shutdown` first, then force-kill after a
/// grace period. `zen rpc` settles pending approvals and finishes its run on
/// its own shutdown path; a hard kill only happens when it is stuck.
fn stop_proc(proc: &Arc<Proc>) {
    proc.alive.store(false, Ordering::SeqCst);
    {
        let mut stdin = proc.stdin.lock().unwrap();
        let request = serde_json::json!({"type": "shutdown", "id": "__stop__"}).to_string();
        let _ = writeln!(stdin, "{request}");
        let _ = stdin.flush();
    }
    for _ in 0..30 {
        {
            let mut child = proc.child.lock().unwrap();
            match child.try_wait() {
                Ok(Some(_)) | Err(_) => return,
                Ok(None) => {}
            }
        }
        thread::sleep(Duration::from_millis(100));
    }
    let mut child = proc.child.lock().unwrap();
    kill_quiet(&mut child);
}

/// Spawn a console-subsystem child with no window on Windows. The release
/// shell is a GUI program with no console of its own, so a bare spawn of the
/// console-built runtime makes Windows open one for it — a Windows Terminal /
/// conhost window titled with the exe path, and closing that window kills the
/// runtime (`STATUS_CONTROL_C_EXIT`). A hidden console rather than
/// `DETACHED_PROCESS`: the CLIs the runtime spawns inherit it instead of each
/// opening a window of their own.
#[cfg(windows)]
fn hide_console_window(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
fn hide_console_window(_command: &mut Command) {}

/// The venv CLI a debug build runs against: the core crate sits four
/// directories below the repo checkout, whose `.venv` holds `zen` with the
/// RPC methods an installed release may not have yet.
fn dev_checkout_candidate(manifest_dir: &Path) -> PathBuf {
    manifest_dir.join("../../../../.venv/bin/zen")
}

/// A debug build runs from the repo checkout, so prefer its venv CLI: the
/// frontend needs RPC methods that may not exist in the installed release yet.
fn dev_checkout_bin() -> Option<String> {
    if !cfg!(debug_assertions) {
        return None;
    }
    let candidate = dev_checkout_candidate(Path::new(env!("CARGO_MANIFEST_DIR")));
    candidate
        .is_file()
        .then(|| candidate.to_string_lossy().into_owned())
}

/// The sidecar Tauri bundles sits next to the shell's own executable: macOS
/// keeps it in `Contents/MacOS/`, deb/AppImage put both in `usr/bin/`, and the
/// Windows installers drop it beside the app executable. The name is whatever
/// the app crate configured (`ShellOptions::sidecar_name`), with `.exe`
/// appended where Windows demands it.
fn sidecar_exe_name(sidecar: &str) -> String {
    if cfg!(windows) {
        format!("{sidecar}.exe")
    } else {
        sidecar.to_string()
    }
}

/// The directory holding this executable, where the bundled sidecar sits.
fn exe_dir() -> Option<PathBuf> {
    std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
}

/// Every place a CLI can plausibly live, in priority order: the bundled
/// sidecar first (the shipped app must run its own runtime), then the usual
/// user-local prefixes because a GUI app inherits launchd's minimal PATH.
pub fn candidate_paths(bin: &str, exe_dir: Option<&Path>, home: Option<&str>) -> Vec<String> {
    let mut paths = Vec::new();
    if let Some(dir) = exe_dir {
        paths.push(dir.join(bin).to_string_lossy().into_owned());
    }
    if let Some(home) = home {
        paths.push(format!("{home}/.local/bin/{bin}"));
    }
    paths.push(format!("/opt/homebrew/bin/{bin}"));
    paths.push(format!("/usr/local/bin/{bin}"));
    paths
}

/// Resolve the CLI binary: the `ZEN_DESKTOP_BIN` override wins, then an
/// explicit path, then the bundled sidecar beside this executable, then (in
/// dev) the checkout's venv, then the user-local prefixes.
/// The cwd the runtime may spawn with: a requested directory that no longer
/// exists (moved/deleted project) is dropped instead of failing the spawn.
fn effective_cwd(requested: Option<&str>) -> Option<String> {
    match requested {
        Some(path) if Path::new(path).is_dir() => Some(path.to_string()),
        _ => None,
    }
}

/// Resolve the CLI binary for this shell: the `ZEN_DESKTOP_BIN` override wins,
/// then an explicit path, then the configured sidecar beside this executable,
/// then (in dev) the checkout's venv, then the user-local prefixes.
fn resolve_bin(requested: Option<&str>, sidecar: &str) -> String {
    let env_override = std::env::var("ZEN_DESKTOP_BIN").ok();
    resolve_bin_with(
        env_override.as_deref(),
        requested,
        sidecar,
        exe_dir().as_deref(),
        std::env::var("HOME").ok().as_deref(),
        dev_checkout_bin(),
    )
}

/// The pure half of `resolve_bin`, so the resolution order is unit-testable:
/// ① a non-empty env override, ② an explicit path, ③ the first existing
/// candidate for the configured sidecar (the sibling beside this executable
/// first, then the dev checkout, then the user-local prefixes), ④ the
/// requested bare name or the sidecar name itself.
fn resolve_bin_with(
    env_override: Option<&str>,
    requested: Option<&str>,
    sidecar: &str,
    exe_dir: Option<&Path>,
    home: Option<&str>,
    dev_bin: Option<String>,
) -> String {
    if let Some(override_bin) = env_override {
        if !override_bin.trim().is_empty() {
            return override_bin.to_string();
        }
    }
    if let Some(bin) = requested {
        if bin.contains('/') {
            return bin.to_string();
        }
    }
    let candidates = candidate_paths(&sidecar_exe_name(sidecar), exe_dir, home);
    let sibling = exe_dir.is_some();
    if sibling {
        if let Some(first) = candidates.first() {
            if Path::new(first).is_file() {
                return first.clone();
            }
        }
    }
    if let Some(dev_bin) = dev_bin {
        return dev_bin;
    }
    for candidate in candidates.iter().skip(if sibling { 1 } else { 0 }) {
        if Path::new(candidate).is_file() {
            return candidate.clone();
        }
    }
    requested.unwrap_or(sidecar).to_string()
}

/// Collect the user's login-shell environment (dsh desktop does the same):
/// a GUI app inherits launchd's minimal env, so API keys and PATH entries the
/// user configures in their shell profile would be invisible to `zen rpc`.
/// Best-effort: on any failure or timeout return an empty map and spawn
/// as-is. A timed-out harvest leaks its worker thread until the child exits
/// on its own — bounded by the child's lifetime, never by the UI thread.
fn login_shell_env_with(
    mut command: Command,
    timeout: Duration,
) -> (HashMap<String, String>, bool) {
    let (tx, rx) = std::sync::mpsc::channel();
    thread::spawn(move || {
        let stdout = command
            .output()
            .ok()
            .filter(|output| output.status.success())
            .map(|output| output.stdout);
        let _ = tx.send(stdout);
    });
    let mut map = HashMap::new();
    match rx.recv_timeout(timeout) {
        Ok(Some(stdout)) => {
            for entry in stdout.split(|byte| *byte == 0) {
                let text = String::from_utf8_lossy(entry);
                if let Some((key, value)) = text.split_once('=') {
                    if !key.is_empty() && key != "_" && key != "PWD" {
                        map.insert(key.to_string(), value.to_string());
                    }
                }
            }
            (map, false)
        }
        Ok(None) => (map, false),
        Err(_) => (map, true),
    }
}

/// One harvest per app launch, reused by every child.
///
/// An interactive login shell is the single most expensive step of a spawn
/// (hundreds of milliseconds with a themed zsh, up to the 3s timeout), and the
/// environment it reports cannot change while the app runs. Caching it is what
/// makes a project switch (which replaces the child) feel like a content swap
/// instead of a reload. Restart the app to pick up a changed shell profile.
static LOGIN_SHELL_ENV: OnceLock<(HashMap<String, String>, bool)> = OnceLock::new();

fn login_shell_env() -> (HashMap<String, String>, bool) {
    LOGIN_SHELL_ENV
        .get_or_init(|| {
            let shell = std::env::var("SHELL").unwrap_or_else(|_| "/bin/zsh".to_string());
            let mut command = Command::new(&shell);
            command
                .arg("-l")
                .arg("-i")
                .arg("-c")
                .arg("/usr/bin/env -0")
                .stderr(Stdio::null());
            login_shell_env_with(command, Duration::from_secs(3))
        })
        .clone()
}

/// Warm the login-shell env cache off the main thread during setup, so the
/// first `rpc_start` does not pay the (up to 3s) harvest cost. Best-effort:
/// `login_shell_env` already falls back to an empty map on failure/timeout.
pub fn prewarm_shell_env() {
    let _ = login_shell_env();
}

/// Classify a spawn failure. A bundled runtime that is present but will not
/// run (wrong architecture, no execute bit, missing interpreter) is the same
/// user-visible problem as a missing one: the app has no agent.
fn runtime_problem(
    kind: std::io::ErrorKind,
    raw_os_error: Option<i32>,
    sibling_exists: bool,
) -> &'static str {
    let unusable = matches!(
        kind,
        std::io::ErrorKind::NotFound | std::io::ErrorKind::PermissionDenied
    ) || matches!(raw_os_error, Some(8) | Some(86) | Some(193))
        || sibling_exists;
    if unusable {
        "runtime_missing"
    } else {
        "spawn_failed"
    }
}

/// The webview only ever needs the program name, never the resolved absolute
/// path (which can leak the user's home directory or install layout). Keep just
/// the final path component; a bare name or an empty string passes through.
fn basename(bin: &str) -> String {
    Path::new(bin)
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_else(|| bin.to_string())
}

/// A stable, short, user-facing description of a spawn failure. The raw
/// `io::Error` text (which embeds the full path and OS wording) goes to stderr
/// instead, so the webview never sees machine-specific detail.
fn os_error_message(kind: std::io::ErrorKind, raw_os_error: Option<i32>) -> String {
    match kind {
        std::io::ErrorKind::NotFound => "not found".to_string(),
        std::io::ErrorKind::PermissionDenied => "permission denied".to_string(),
        _ => match raw_os_error {
            Some(code) => format!("spawn failed (os error {code})"),
            None => "spawn failed".to_string(),
        },
    }
}

#[tauri::command]
pub async fn rpc_start(
    app: AppHandle,
    state: State<'_, RpcState>,
    shell: State<'_, ShellOptions>,
    options: StartOptions,
) -> Result<StartReport, StartError> {
    let state = state.inner().clone();
    let sidecar = shell.sidecar_name.clone();
    tauri::async_runtime::spawn_blocking(move || start_rpc_blocking(app, state, options, sidecar))
        .await
        .map_err(|error| {
            eprintln!("[zen] rpc_start blocking task join failed: {error}");
            StartError {
                code: "spawn_failed",
                bin: String::new(),
                os_error: "spawn failed (internal)".to_string(),
            }
        })?
}

/// The blocking body of `rpc_start`: stop any previous child, harvest the
/// login-shell env, spawn the new runtime and wire up its reader/waiter
/// threads. Runs on the blocking pool so none of it touches the main thread.
fn start_rpc_blocking(
    app: AppHandle,
    state: RpcState,
    options: StartOptions,
    sidecar: String,
) -> Result<StartReport, StartError> {
    let mut slot = state.proc.lock().unwrap();
    if let Some(existing) = slot.take() {
        stop_proc(&existing);
    }

    let bin = resolve_bin(options.bin.as_deref(), &sidecar);
    // A missing cwd fails the spawn itself with ErrorKind::NotFound — the
    // panel would blame the binary while the real problem is a remembered
    // project directory that no longer exists. Drop it and boot projectless.
    let cwd = effective_cwd(options.cwd.as_deref());
    let cwd_dropped = cwd != options.cwd;
    if cwd_dropped {
        let _ = app.emit(
            "rpc:stderr",
            serde_json::json!({ "line": "[zen] the remembered project directory no longer exists; starting without it" }),
        );
    }
    let (shell_env, shell_env_timed_out) = login_shell_env();
    if shell_env_timed_out {
        let _ = app.emit(
            "rpc:stderr",
            serde_json::json!({ "line": "[zen] login-shell env harvest timed out; spawning without shell profile env" }),
        );
    }
    let mut command = Command::new(&bin);
    hide_console_window(&mut command);
    command.arg("rpc").args(&options.args);
    if let Some(cwd) = &cwd {
        command.arg("--cwd").arg(cwd).current_dir(cwd);
    }
    command
        .envs(shell_env)
        // Windows defaults stdio to legacy OEM/GBK code pages; the JSONL wire
        // is strictly UTF-8, so force UTF-8 mode on the sidecar child.
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let sibling_exists = exe_dir()
        .map(|dir| dir.join(sidecar_exe_name(&sidecar)).is_file())
        .unwrap_or(false);
    let mut child = command.spawn().map_err(|error| {
        eprintln!("[zen] rpc_start could not spawn {bin}: {error}");
        StartError {
            code: runtime_problem(error.kind(), error.raw_os_error(), sibling_exists),
            bin: basename(&bin),
            os_error: os_error_message(error.kind(), error.raw_os_error()),
        }
    })?;
    let pid = child.id();
    let stdin = child
        .stdin
        .take()
        .ok_or_else(|| StartError {
            code: "spawn_failed",
            bin: basename(&bin),
            os_error: "no stdin handle".to_string(),
        })?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| StartError {
            code: "spawn_failed",
            bin: basename(&bin),
            os_error: "no stdout handle".to_string(),
        })?;
    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| StartError {
            code: "spawn_failed",
            bin: basename(&bin),
            os_error: "no stderr handle".to_string(),
        })?;

    let pending: Pending = Arc::new(Mutex::new(HashMap::new()));
    let alive = Arc::new(AtomicBool::new(true));
    let child = Arc::new(Mutex::new(child));

    // stdout: correlate result frames, forward everything else.
    {
        let pending = Arc::clone(&pending);
        let app = app.clone();
        let alive = Arc::clone(&alive);
        thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines() {
                let Ok(line) = line else { break };
                if line.trim().is_empty() {
                    continue;
                }
                let Ok(frame) = serde_json::from_str::<Value>(&line) else {
                    let _ = app.emit("rpc:stderr", serde_json::json!({ "line": line }));
                    continue;
                };
                let kind = frame.get("type").and_then(Value::as_str);
                if matches!(kind, Some("result") | Some("error")) {
                    let id = frame.get("id").map(|id| match id {
                        Value::String(text) => text.clone(),
                        other => other.to_string(),
                    });
                    if let Some(id) = id {
                        let tx = pending.lock().unwrap().remove(&id);
                        if let Some(tx) = tx {
                            let _ = tx.send(frame);
                            continue;
                        }
                    }
                }
                let _ = app.emit("rpc:frame", serde_json::json!({ "frame": frame }));
            }
            alive.store(false, Ordering::SeqCst);
        });
    }

    // stderr: diagnostics for the UI (zenagent: warnings land here).
    {
        let app = app.clone();
        thread::spawn(move || {
            let reader = BufReader::new(stderr);
            for line in reader.lines() {
                let Ok(line) = line else { break };
                let _ = app.emit("rpc:stderr", serde_json::json!({ "line": line }));
            }
        });
    }

    // Waiter: poll the shared child, surface the exit, fail pending callers.
    {
        let pending = Arc::clone(&pending);
        let app = app.clone();
        let child = Arc::clone(&child);
        let alive = Arc::clone(&alive);
        thread::spawn(move || loop {
            let status = {
                let mut guard = child.lock().unwrap();
                guard.try_wait()
            };
            match status {
                Ok(Some(status)) => {
                    alive.store(false, Ordering::SeqCst);
                    fail_all_pending(&pending, "the zen rpc process exited");
                    let _ = app.emit(
                        "rpc:exit",
                        serde_json::json!({ "code": status.code(), "pid": pid }),
                    );
                    break;
                }
                Ok(None) => thread::sleep(Duration::from_millis(150)),
                Err(_) => {
                    alive.store(false, Ordering::SeqCst);
                    break;
                }
            }
        });
    }

    let proc = Arc::new(Proc {
        child,
        stdin: Mutex::new(stdin),
        pending,
        alive,
    });
    *slot = Some(Arc::clone(&proc));
    Ok(StartReport { pid, cwd_dropped })
}

#[tauri::command]
pub async fn rpc_send(
    state: State<'_, RpcState>,
    payload: Value,
    timeout_ms: Option<u64>,
) -> Result<Value, String> {
    let proc = {
        let slot = state.proc.lock().unwrap();
        match slot.as_ref() {
            Some(proc) => Arc::clone(proc),
            None => return Err("no zen rpc process; call rpc_start first".into()),
        }
    };
    let request = payload;
    let id = match request.get("id") {
        Some(Value::String(text)) if !text.is_empty() => text.clone(),
        _ => return Err("request needs a string id".into()),
    };
    if !proc.alive.load(Ordering::SeqCst) {
        return Err("the zen rpc process is not running".into());
    }

    let line = request.to_string();
    // Register the receiver before the request hits stdin so an answer racing
    // the write can never miss it. The blocking stdin write/flush and the mpsc
    // wait both run on the blocking pool, never on an async worker.
    let (guard, rx) = Guard::register(&proc.pending, id.clone());
    let timeout = Duration::from_millis(timeout_ms.unwrap_or(900_000));
    tauri::async_runtime::spawn_blocking(move || {
        {
            let mut stdin = proc.stdin.lock().unwrap();
            writeln!(stdin, "{line}").map_err(|error| format!("stdin write failed: {error}"))?;
            stdin
                .flush()
                .map_err(|error| format!("stdin flush failed: {error}"))?;
        }
        match rx.recv_timeout(timeout) {
            Ok(frame) => Ok(frame),
            Err(_) => {
                drop(guard);
                Err(format!("no answer within timeout for request {id}"))
            }
        }
    })
    .await
    .map_err(|error| format!("rpc_send join failed: {error}"))?
}

#[tauri::command]
pub async fn rpc_stop(state: State<'_, RpcState>) -> Result<(), String> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let slot = state.proc.lock().unwrap();
        if let Some(proc) = slot.as_ref() {
            stop_proc(proc);
        }
    })
    .await
    .map_err(|error| format!("rpc_stop join failed: {error}"))
}

/// Whether a sidecar is already running, for any window that boots: a
/// detached session window adopts the running process instead of spawning a
/// second runtime (which would fork session state). Read-only and cheap.
#[tauri::command]
pub fn rpc_alive(state: State<'_, RpcState>) -> bool {
    let slot = state.proc.lock().unwrap();
    match slot.as_ref() {
        Some(proc) => proc.alive.load(Ordering::SeqCst),
        None => false,
    }
}

/// Can this install replace itself? The Tauri updater only handles AppImages
/// on Linux: a .deb comes from a package manager, so the UI links there instead
/// of offering a restart that can only fail.
fn install_can_self_update() -> bool {
    if cfg!(target_os = "linux") {
        return std::env::var("APPIMAGE")
            .map(|value| !value.trim().is_empty())
            .unwrap_or(false);
    }
    true
}

/// True when the environment asks every zen frontend to stop checking for
/// updates. Kept alongside the settings switch: either one silences it.
fn env_requests_no_update_check() -> bool {
    let value = std::env::var("ZENAGENT_NO_UPDATE_CHECK").unwrap_or_default();
    matches!(value.trim().to_lowercase().as_str(), "1" | "true" | "yes")
}

/// The boot-time policy flags in a single round-trip (see `InitialState`).
/// Replaces the former `updates_disabled_by_env` / `updates_self_updatable`
/// commands so the webview's first paint needs one invoke, not two.
#[tauri::command]
pub fn get_initial_state() -> InitialState {
    InitialState {
        updates_disabled: env_requests_no_update_check(),
        self_updatable: install_can_self_update(),
    }
}

/// Restart the shell after an update installed itself. Stop the child first:
/// `app.restart()` takes the whole process down, and a hard death would skip
/// the child's shutdown path (it drops the session file an unused launch
/// wrote), so the new bundle would start on top of a fresh `(empty)` session.
/// The graceful stop can block for seconds, so it runs on the blocking pool.
#[tauri::command]
pub async fn relaunch_app(app: AppHandle, state: State<'_, RpcState>) -> Result<(), String> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        if let Some(proc) = state.proc.lock().unwrap().take() {
            stop_proc(&proc);
        }
    })
    .await
    .map_err(|error| format!("relaunch_app join failed: {error}"))?;
    app.restart()
}

/// Ask the binary its version, but never let a wedged runtime freeze the UI:
/// the probe runs on the screen the user presses "Retry" on.
fn version_of(bin: String) -> Option<String> {
    let (sender, receiver) = std::sync::mpsc::channel();
    thread::spawn(move || {
        let mut command = Command::new(&bin);
        hide_console_window(&mut command);
        let output = command.arg("--version").output().ok();
        let _ = sender.send(output);
    });
    receiver
        .recv_timeout(Duration::from_secs(2))
        .ok()
        .flatten()
        .filter(|output| output.status.success())
        .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_string())
        .filter(|text| !text.is_empty())
}

/// Where the shell would look for the runtime, and what it reports there.
/// Settings shows this so a user can tell a missing sidecar from a broken one.
/// The resolve/stat/version probe can block (the version call waits up to 2s),
/// so the whole thing runs on the blocking pool.
#[tauri::command]
pub async fn runtime_probe(shell: State<'_, ShellOptions>) -> Result<RuntimeProbe, String> {
    // The frontend never passes a binary here: the probe must follow the same
    // configured sidecar the shell would spawn.
    let sidecar = shell.sidecar_name.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let resolved = resolve_bin(None, &sidecar);
        let exists = Path::new(&resolved).is_file();
        let version = if exists {
            version_of(resolved.clone())
        } else {
            None
        };
        RuntimeProbe {
            resolved: Some(resolved),
            exists,
            version,
        }
    })
    .await
    .map_err(|error| format!("runtime_probe join failed: {error}"))
}

/// Best-effort teardown on app exit: the same graceful stop `rpc_stop` uses.
/// A hard kill here would skip the child's own shutdown path — which is what
/// drops the session file a launch never wrote a message to — so an unused
/// launch would leave an `(empty)` session behind on every quit.
pub fn kill_all(state: &RpcState) {
    if let Some(proc) = state.proc.lock().unwrap().take() {
        stop_proc(&proc);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn candidate_paths_puts_the_executable_sibling_first() {
        let paths = candidate_paths(
            "zen",
            Some(Path::new("/Applications/ZenAgent.app/Contents/MacOS")),
            Some("/Users/u"),
        );
        assert_eq!(paths[0], "/Applications/ZenAgent.app/Contents/MacOS/zen");
        assert_eq!(paths[1], "/Users/u/.local/bin/zen");
        assert_eq!(paths[2], "/opt/homebrew/bin/zen");
        assert_eq!(paths[3], "/usr/local/bin/zen");
    }

    #[test]
    fn candidate_paths_skips_what_it_does_not_know() {
        assert_eq!(
            candidate_paths("zen", None, None),
            vec!["/opt/homebrew/bin/zen", "/usr/local/bin/zen"]
        );
    }

    #[test]
    fn candidate_paths_keeps_the_windows_extension() {
        let paths = candidate_paths("zen.exe", Some(Path::new("C:\\Zen")), None);
        assert!(paths[0].contains("Zen"));
        assert!(paths[0].ends_with("zen.exe"));
    }
}

#[cfg(test)]
mod runtime_tests {
    use super::*;

    #[test]
    fn a_runtime_that_cannot_exec_reads_as_missing_not_as_a_random_failure() {
        // Nothing there at all.
        assert_eq!(
            runtime_problem(std::io::ErrorKind::NotFound, None, false),
            "runtime_missing"
        );
        // There, but not executable.
        assert_eq!(
            runtime_problem(std::io::ErrorKind::PermissionDenied, Some(13), true),
            "runtime_missing"
        );
        // Wrong architecture: ENOEXEC on Linux, EBADARCH on macOS, 193 on Windows.
        assert_eq!(
            runtime_problem(std::io::ErrorKind::Other, Some(8), true),
            "runtime_missing"
        );
        assert_eq!(
            runtime_problem(std::io::ErrorKind::Other, Some(86), true),
            "runtime_missing"
        );
        assert_eq!(
            runtime_problem(std::io::ErrorKind::Other, Some(193), true),
            "runtime_missing"
        );
        // The sidecar is present but the spawn failed for another reason: still
        // "this runtime does not work", never a bare exit screen.
        assert_eq!(
            runtime_problem(std::io::ErrorKind::Other, Some(24), true),
            "runtime_missing"
        );
        // A PATH lookup for a CLI nothing shipped: a plain spawn failure.
        assert_eq!(
            runtime_problem(std::io::ErrorKind::Other, Some(24), false),
            "spawn_failed"
        );
    }
}

#[cfg(test)]
mod env_tests {
    use super::*;

    #[test]
    fn login_env_fast_shell_returns_map() {
        let mut command = Command::new("/bin/sh");
        command
            .arg("-l")
            .arg("-i")
            .arg("-c")
            .arg("/usr/bin/env -0")
            .stderr(Stdio::null());
        let (map, timed_out) = login_shell_env_with(command, Duration::from_secs(10));
        assert!(!timed_out);
        assert!(!map.is_empty());
    }

    #[test]
    fn login_env_slow_shell_times_out_to_empty() {
        let mut command = Command::new("/bin/sleep");
        command.arg("5");
        let (map, timed_out) = login_shell_env_with(command, Duration::from_millis(200));
        assert!(timed_out);
        assert!(map.is_empty());
    }
}

#[cfg(test)]
mod stop_tests {
    use super::*;

    /// A child that runs its own teardown and exits once it reads a
    /// `shutdown` line — the contract `zen rpc`'s loop honours. Anything
    /// else keeps it alive.
    fn shutdown_aware_child() -> (Proc, Arc<Mutex<Child>>) {
        let mut child = Command::new("/bin/sh")
            .arg("-c")
            .arg("while IFS= read -r line; do case \"$line\" in *shutdown*) exit 0;; esac; done")
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("spawn the stub child");
        let stdin = child.stdin.take().expect("child has stdin");
        let child = Arc::new(Mutex::new(child));
        let kept = Arc::clone(&child);
        (
            Proc {
                child,
                stdin: Mutex::new(stdin),
                pending: Arc::new(Mutex::new(HashMap::new())),
                alive: Arc::new(AtomicBool::new(true)),
            },
            kept,
        )
    }

    /// `Some(_)` means the child exited on its own; `None` means a signal
    /// killed it — the exact distinction that decides whether `zen rpc` got
    /// to run `Runtime.close()` and drop an unused session file.
    fn exit_code(kept: &Arc<Mutex<Child>>) -> Option<i32> {
        let mut child = kept.lock().unwrap();
        child.wait().expect("wait for the child").code()
    }

    #[test]
    fn stop_proc_lets_a_cooperative_child_exit_cleanly() {
        let (proc, kept) = shutdown_aware_child();
        stop_proc(&Arc::new(proc));
        assert_eq!(exit_code(&kept), Some(0));
    }

    #[test]
    fn kill_all_stops_the_registered_child_the_same_way() {
        let (proc, kept) = shutdown_aware_child();
        let state = RpcState {
            proc: Arc::new(Mutex::new(Some(Arc::new(proc)))),
        };
        kill_all(&state);
        assert_eq!(exit_code(&kept), Some(0));
    }
}

#[cfg(test)]
mod sanitize_tests {
    use super::*;

    #[test]
    fn basename_keeps_only_the_final_path_component() {
        assert_eq!(basename("/opt/homebrew/bin/zen"), "zen");
        assert_eq!(basename("/Users/u/.local/bin/zen"), "zen");
        assert_eq!(basename("zen"), "zen");
    }

    #[test]
    fn basename_of_empty_stays_empty() {
        assert_eq!(basename(""), "");
    }

    #[test]
    fn effective_cwd_drops_a_missing_directory() {
        let existing = std::env::temp_dir();
        let existing = existing.to_string_lossy().into_owned();
        assert_eq!(effective_cwd(Some(&existing)), Some(existing));
        assert_eq!(effective_cwd(Some("/definitely/not/a/dir")), None);
        assert_eq!(effective_cwd(None), None);
    }

    #[test]
    fn os_error_message_maps_kinds_to_stable_short_text() {
        assert_eq!(
            os_error_message(std::io::ErrorKind::NotFound, None),
            "not found"
        );
        assert_eq!(
            os_error_message(std::io::ErrorKind::PermissionDenied, Some(13)),
            "permission denied"
        );
        assert_eq!(
            os_error_message(std::io::ErrorKind::Other, Some(24)),
            "spawn failed (os error 24)"
        );
        assert_eq!(
            os_error_message(std::io::ErrorKind::Other, None),
            "spawn failed"
        );
    }
}

#[cfg(test)]
mod shape_tests {
    use super::*;

    #[test]
    fn start_error_serializes_camel_case_keys() {
        let value = serde_json::to_value(StartError {
            code: "runtime_missing",
            bin: "zen".into(),
            os_error: "not found".into(),
        })
        .unwrap();
        assert_eq!(value["code"], "runtime_missing");
        assert_eq!(value["bin"], "zen");
        assert_eq!(value["osError"], "not found");
        assert!(value.get("os_error").is_none());
        assert_eq!(value.as_object().unwrap().len(), 3);
    }

    #[test]
    fn runtime_probe_serializes_resolved_exists_version() {
        let value = serde_json::to_value(RuntimeProbe {
            resolved: Some("/opt/homebrew/bin/zen".into()),
            exists: true,
            version: Some("0.10.1".into()),
        })
        .unwrap();
        assert_eq!(value["resolved"], "/opt/homebrew/bin/zen");
        assert_eq!(value["exists"], true);
        assert_eq!(value["version"], "0.10.1");
        assert_eq!(value.as_object().unwrap().len(), 3);
    }

    #[test]
    fn initial_state_serializes_camel_case_keys() {
        let value = serde_json::to_value(InitialState {
            updates_disabled: true,
            self_updatable: false,
        })
        .unwrap();
        assert_eq!(value["updatesDisabled"], true);
        assert_eq!(value["selfUpdatable"], false);
        assert!(value.get("updates_disabled").is_none());
        assert!(value.get("self_updatable").is_none());
        assert_eq!(value.as_object().unwrap().len(), 2);
    }
}

/// Open an http(s) URL in the system browser (audit P2: model-markdown links
/// must never navigate the app window — a hostile page could phish for keys).
#[tauri::command]
pub fn open_external(url: String) -> Result<(), String> {
    if !is_openable_http_url(&url) {
        return Err("only http(s) URLs can be opened externally".into());
    }
    #[cfg(target_os = "macos")]
    {
        Command::new("open")
            .arg("-u")
            .arg(&url)
            .spawn()
            .map(|_| ())
            .map_err(|e| e.to_string())
    }
    #[cfg(target_os = "windows")]
    {
        open_url_windows(&url)
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        Command::new("xdg-open")
            .arg(&url)
            .spawn()
            .map(|_| ())
            .map_err(|e| e.to_string())
    }
}

/// Launch a validated http(s) URL directly through the Windows shell API
/// (`ShellExecuteW`) instead of `cmd /C start`, so shell metacharacters like
/// `&`, `|`, `^`, `%`, and `"` in query strings can never be interpreted as
/// command separators.
#[cfg(target_os = "windows")]
fn open_url_windows(url: &str) -> Result<(), String> {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::ptr;

    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteW(
            hwnd: *mut std::ffi::c_void,
            lp_operation: *const u16,
            lp_file: *const u16,
            lp_parameters: *const u16,
            lp_directory: *const u16,
            n_show_cmd: i32,
        ) -> isize;
    }

    const SW_SHOWNORMAL: i32 = 1;
    let op: Vec<u16> = OsStr::new("open").encode_wide().chain(Some(0)).collect();
    let target: Vec<u16> = OsStr::new(url).encode_wide().chain(Some(0)).collect();
    // SAFETY: `op` and `target` are NUL-terminated UTF-16 buffers valid for the
    // duration of the synchronous call; unused pointer arguments are null.
    let rc = unsafe {
        ShellExecuteW(
            ptr::null_mut(),
            op.as_ptr(),
            target.as_ptr(),
            ptr::null(),
            ptr::null(),
            SW_SHOWNORMAL,
        )
    };
    if rc > 32 {
        Ok(())
    } else {
        Err(format!("ShellExecuteW failed with code {rc}"))
    }
}

/// The scheme allowlist the external opener relies on: http(s) only, non-empty
/// host authority, bounded length, and no control, whitespace, or quote chars.
fn is_openable_http_url(url: &str) -> bool {
    if url.len() > 2048 {
        return false;
    }
    if url.chars().any(|c| c.is_control() || c.is_whitespace() || c == '"') {
        return false;
    }
    let rest = if let Some(s) = url.strip_prefix("https://") {
        s
    } else if let Some(s) = url.strip_prefix("http://") {
        s
    } else {
        return false;
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let host_port = authority.rsplit_once('@').map_or(authority, |(_, hp)| hp);
    let host = if let Some(after_bracket) = host_port.strip_prefix('[') {
        after_bracket.split(']').next().unwrap_or("")
    } else {
        host_port.split(':').next().unwrap_or("")
    };
    !host.is_empty()
}

#[cfg(test)]
mod open_external_tests {
    use super::is_openable_http_url;

    #[test]
    fn accepts_only_http_and_https() {
        assert!(is_openable_http_url("https://example.com/x"));
        assert!(is_openable_http_url("http://example.com"));
        assert!(is_openable_http_url("http://[::1]:8080/health"));
        assert!(is_openable_http_url("https://example.com/path?a=1&b=2#top"));
        assert!(!is_openable_http_url("http://"));
        assert!(!is_openable_http_url("https://"));
        assert!(!is_openable_http_url("https:///only-path"));
        assert!(!is_openable_http_url("https://user:pass@"));
        assert!(!is_openable_http_url("https://:80/path"));
        assert!(!is_openable_http_url("https://example.com/\"calc\""));
        assert!(!is_openable_http_url("https://example.com/a b"));
        assert!(!is_openable_http_url("https://example.com/\tx"));
        assert!(!is_openable_http_url("file:///etc/passwd"));
        assert!(!is_openable_http_url("javascript:alert(1)"));
        assert!(!is_openable_http_url("https://x\nrm -rf /"));
        assert!(!is_openable_http_url(&"https://x".repeat(2000)));
    }
}

#[cfg(test)]
mod sidecar_tests {
    use super::*;

    #[test]
    fn a_configured_sidecar_name_is_used_for_the_executable_sibling() {
        // Every candidate location derives from the configured name, whatever
        // it is — nothing may still point at the upstream `zen` default.
        let paths = candidate_paths(
            &sidecar_exe_name("lingqi-zen"),
            Some(Path::new("/Applications/Lingqi.app/Contents/MacOS")),
            Some("/Users/u"),
        );
        assert!(paths.iter().all(|path| path.contains("lingqi-zen")));
        assert!(paths[0].starts_with("/Applications/Lingqi.app/Contents/MacOS/"));
        assert_eq!(paths[1], "/Users/u/.local/bin/lingqi-zen");
        assert_eq!(paths[2], "/opt/homebrew/bin/lingqi-zen");
        assert_eq!(paths[3], "/usr/local/bin/lingqi-zen");
    }

    #[cfg(windows)]
    #[test]
    fn the_windows_sidecar_keeps_the_exe_extension() {
        assert_eq!(sidecar_exe_name("lingqi-zen"), "lingqi-zen.exe");
    }

    #[test]
    fn an_env_override_beats_the_sidecar_name() {
        assert_eq!(
            resolve_bin_with(
                Some("/opt/zen"),
                None,
                "lingqi-zen",
                Some(Path::new("/Applications/Lingqi.app/Contents/MacOS")),
                Some("/Users/u"),
                Some("/repo/.venv/bin/zen".to_string()),
            ),
            "/opt/zen"
        );
    }

    #[test]
    fn an_empty_env_override_is_ignored() {
        // A whitespace-only override counts as unset: the configured sidecar
        // name is the next candidate, and nothing else is consulted first.
        assert_eq!(
            resolve_bin_with(Some("  "), None, "lingqi-zen", None, None, None),
            "lingqi-zen"
        );
    }

    #[test]
    fn an_explicit_path_wins_over_the_sidecar_name() {
        assert_eq!(
            resolve_bin_with(
                None,
                Some("/x/y/zen"),
                "lingqi-zen",
                Some(Path::new("/Applications/Lingqi.app/Contents/MacOS")),
                Some("/Users/u"),
                None,
            ),
            "/x/y/zen"
        );
    }

    #[test]
    fn without_any_candidate_the_requested_or_sidecar_name_is_the_fallback() {
        // No exe_dir, no home, no dev checkout, and the distinctive sidecar
        // name never exists in the system prefixes: the name itself is what
        // the child is launched with.
        assert_eq!(
            resolve_bin_with(None, None, "lingqi-zen", None, None, None),
            "lingqi-zen"
        );
        assert_eq!(
            resolve_bin_with(None, Some("zen"), "lingqi-zen", None, None, None),
            "zen"
        );
    }
}

#[cfg(test)]
mod dev_checkout_tests {
    use super::*;

    #[test]
    fn the_dev_checkout_candidate_reaches_the_repo_root_venv() {
        // CARGO_MANIFEST_DIR is the core crate (desktop/src-tauri/crates/
        // zenagent-desktop-core); the checkout's venv CLI sits four parent
        // jumps up, at the repo root. Pin the depth against the real repo:
        // a crate move that skips a level silently dead-ends the dev
        // resolution order (candidate ④ of resolve_bin_with).
        let candidate = dev_checkout_candidate(Path::new(env!("CARGO_MANIFEST_DIR")));
        assert!(candidate.ends_with(Path::new(".venv/bin/zen")));
        let repo_root = candidate.ancestors().nth(3).expect("venv/bin/zen above the repo root");
        assert!(repo_root.join("pyproject.toml").is_file());
    }
}
