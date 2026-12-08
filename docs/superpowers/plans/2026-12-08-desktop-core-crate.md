# 上游桌面壳可复用化（U1–U3）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `zen-agent` 的桌面壳可以被下游产品以「Rust crate 路径依赖 + 构建期/装配期配置」的方式复用——sidecar 名、启动参数、品牌身份都不再写死 ZenAgent，而上游自身行为逐字节不变。

**Architecture:** 三步递进。① 把 `desktop/src-tauri` 拆成「可复用 lib crate `zenagent-desktop-core` + 上游自己的薄 app crate」（纯移动，行为不变）；② 给 core crate 加 `ShellOptions { sidecar_name }`，并让托盘文案取自下游自带的 `tauri.conf.json` 的 `productName`；③ 前端加两个注入口：`ZenShellConfig.spawn`（启动参数与 `--app`）与构建期 `__APP_NAME__`（品牌字符串，含 i18n 与 native dialog 标题）。

**Tech Stack:** Rust（Tauri 2、cargo workspace）、TypeScript / React 18 + Vite 6、`node --test`、`pnpm`。

**与设计文档的两处细化（不改变范围）：**
- §5.1 U1 写的是「由 `appId` 生成 `--app <id>`」。本计划改为显式的 `ZenShellConfig.spawn.app`：上游默认配置的 `appId` 就是 `'zenagent'`，而 `zenagent` 并不是一个已注册的 `ZenAppSpec`，由 `appId` 推导就必须给 `'zenagent'` 开特例；显式字段没有这个特例，下游也只多写一行。
- §5.1 U2 提到的 updater 端点与公钥**不需要上游改动**：`updater_configured` 已经从 `context.config().plugins.updater.pubkey` 读，`endpoints` 同理，下游自带 `tauri.conf.json` 即可。关于页的品牌已经走 `BrandConfig.title`（`SettingsPage.tsx` 的 about hero），也不需要改。

**Spec:** [2026-12-08-phase3-novel-desktop-design.md](file:///Users/mac/novel-vibe-v2-worktrees/phase3-novel-desktop/docs/superpowers/specs/2026-12-08-phase3-novel-desktop-design.md) §5.1（U1/U2/U3）、§2 反目标、§5.2 下游结构。本计划只做上游；下游接线见 Plan 2（`novel-core`）与 Plan 3（`packages/novel-desktop`）。

## Global Constraints

- **不发 npm 包**；不新增 `desktop/package.json` 的 `exports` 条目（下游用 Vite alias 深 import 上游组件与 CSS，这是 Spec 2 的既定非目标）。
- **不向上游引入任何下游领域概念**：crate 名、配置项、类型名一律通用（`zenagent-desktop-core`、`ShellOptions`、`sidecar_name`、`ShellSpawnConfig`、`__APP_NAME__`）；上游仓库里不出现 `lingqi` / `novel` 字样（测试断言里的示例值除外，且仅出现在单元测试中）。
- **不碰 Python 内核**：本计划不改 `zenagent/` 下任何文件；尤其不动子代理权限不变量（`_CHILD_TOOL_DENYLIST`、`child_allowed`）。
- **上游行为零变化**：默认 `spawnArgs()` 输出逐字节不变（含带 `resume` 的调用）；默认品牌仍是 `ZenAgent`；`ZEN_DESKTOP_BIN` 仍具有最高优先级；`desktop/e2e/*` 不改也能过。唯一例外见 Task 4 的 sessionBoot fallback 行为对齐。
- **版本单一来源**：`pyproject.toml` 的 `[project] version` 是唯一版本源，`scripts/sync-desktop-version.py` 负责同步到 `desktop/package.json`、`tauri.conf.json`、`Cargo.toml`、`Cargo.lock`。本计划新增第五处（core crate），同步脚本与 `desktop/tests/version.test.ts` 必须覆盖它。
- **门禁**：Python 侧 `bash scripts/check.sh`；桌面侧 `bash scripts/check-desktop.sh --with-rust`。两者必须全绿。
  - **已知基线**：`python3 scripts/check_worktrees.py` 在本计划开始前就返回 1（`/private/tmp/clean-89b` 是 detached HEAD 且已合并，判定 RETIRE）。这是既存状态，**不要**用 `--apply` 静默清理；跑 `check.sh` 时若只在这一步红，如实报告即可。
- **提交**：每个 Task 结束一次提交，提交信息用 `feat(desktop):` / `refactor(desktop):` / `docs:` 前缀。**不推送、不打 tag**——发版由用户明确决定。

## Review Focus

以下输入类别是 spec 隐含要求、但没有任何任务的主路径测试会自然覆盖的；每条在所属 Task 里补一条测试钉住。

1. `ZEN_DESKTOP_BIN` 覆盖必须仍然优先于 sidecar 名（空串视为未设置）——Task 2。
2. Windows 下 sidecar 名要带 `.exe`（`lingqi-zen` → `lingqi-zen.exe`）——Task 2。
3. 分离会话窗口（`session-*`）在自己 spawn 子进程时也必须带上 spawn 配置，否则下游的分离窗口会启动默认 `zen` 而不是下游 app——Task 4。
4. `tauri.conf.json` 缺 `productName`（或为空串）时托盘文案要有确定回退——Task 3。
5. `__APP_NAME__` 在 `node --test`（没有 Vite `define`）下不能抛 `ReferenceError`，且 i18n 的 `{app}` 在调用方未传 `params` 时也必须被替换——Task 5。
6. `{app}` 与既有 `{version}` 等 params 共存时互不吞噬——Task 5。

---

### Task 1: 抽出 `zenagent-desktop-core` crate（纯移动，行为不变）

**Files:**
- Create: `desktop/src-tauri/crates/zenagent-desktop-core/Cargo.toml`
- Create: `desktop/src-tauri/crates/zenagent-desktop-core/src/lib.rs`（内容来自 `desktop/src-tauri/src/lib.rs`）
- Create: `desktop/src-tauri/crates/zenagent-desktop-core/src/rpc.rs`（`git mv` 自 `desktop/src-tauri/src/rpc.rs`，内容不改）
- Modify: `desktop/src-tauri/Cargo.toml`
- Modify: `desktop/src-tauri/src/lib.rs`（缩成 3 行）
- Modify: `scripts/check-desktop.sh`（rust 段加 `--workspace`）
- Modify: `scripts/sync-desktop-version.py`
- Test: `desktop/tests/version.test.ts`（新增 core crate 版本断言）

**Interfaces:**
- Consumes: 无（第一个任务）。
- Produces:
  - crate `zenagent-desktop-core`，lib 名 `zenagent_desktop_core`，无 `build.rs`、无 `tauri.conf.json`、无 `capabilities/`。
  - `pub fn run(context: tauri::Context<tauri::Wry>)`——core 不再自己调用 `tauri::generate_context!()`（该宏在编译期读取调用方 crate 的 `tauri.conf.json` 与图标，必须留在 app crate）。
  - `rpc` 模块保持 crate 内私有（`mod rpc;`），`prewarm_shell_env` / `kill_all` 由 core 的 `run` 使用。

- [ ] **Step 1: 写失败的版本一致性测试**

在 `desktop/tests/version.test.ts` 里新增一个 `cargoTomlVersionOf(relative)` / `cargoLockVersionOf(name)` 形态的断言（把现有 `cargoTomlVersion()` / `cargoLockVersion()` 参数化为路径与 crate 名），并加一条测试：core crate 的 `Cargo.toml` `[package] version` 与 `Cargo.lock` 中 `name = "zenagent-desktop-core"` 条目的版本都等于 `projectVersion()`。

- [ ] **Step 2: 运行测试确认失败**

Run: `pnpm --dir desktop test`
Expected: FAIL（`crates/zenagent-desktop-core/Cargo.toml` 不存在，读取抛 ENOENT）

- [ ] **Step 3: 建 core crate 清单**

`desktop/src-tauri/crates/zenagent-desktop-core/Cargo.toml`：

```toml
[package]
name = "zenagent-desktop-core"
version = "0.20.0"
description = "Reusable Tauri shell core: drives `zen rpc` over JSONL and owns tray/window lifecycle"
edition = "2021"

[dependencies]
serde = { version = "1", features = ["derive"] }
serde_json = "1"
tauri = { version = "2", features = ["tray-icon"] }
tauri-plugin-dialog = "2"
tauri-plugin-notification = "2.7"
tauri-plugin-updater = "2.14.1"

[lib]
name = "zenagent_desktop_core"
crate-type = ["rlib"]
```

- [ ] **Step 4: 移动源码**

`git mv desktop/src-tauri/src/rpc.rs desktop/src-tauri/crates/zenagent-desktop-core/src/rpc.rs`（内容零改动，含全部既有 `#[cfg(test)] mod`）。
把 `desktop/src-tauri/src/lib.rs` 的内容搬到 core 的 `src/lib.rs`，只做两处改动：
- `pub fn run()` → `pub fn run(context: tauri::Context<tauri::Wry>)`，删掉 `let context = tauri::generate_context!();` 这一行；
- 其余（updater 判定、Builder、plugin 注册、`on_window_event`、`invoke_handler`、`setup`、`RunEvent`）逐字保留。

- [ ] **Step 5: 改 app crate**

`desktop/src-tauri/Cargo.toml`：
- `[package]` / `[lib] name = "zenagent_desktop_lib"` / `[[bin]]` / `[profile.release]` 保持不变；
- 依赖改为 `tauri = "2"`、`zenagent-desktop-core = { path = "crates/zenagent-desktop-core" }`，并**保留** `tauri-plugin-dialog`、`tauri-plugin-notification`、`tauri-plugin-updater` 三个直接依赖（core 不再需要它们出现在这里，但 `tauri_build::build()` 只从**直接**依赖的 build script 收集插件权限清单；缺了它们，`capabilities/default.json` 里的 `dialog:allow-open` / `notification:default` / `updater:allow-*` 会在构建期报「permission not found」。加一行注释说明这个原因）；
- 删除 `serde`、`serde_json`；
- 新增 `[workspace]` 段：`members = ["crates/zenagent-desktop-core"]`（让 `--workspace` 能覆盖 core 的测试）。

`desktop/src-tauri/src/lib.rs` 缩成：

```rust
//! ZenAgent desktop shell: the app crate around `zenagent-desktop-core`.

pub fn run() {
    zenagent_desktop_core::run(tauri::generate_context!())
}
```

`src/main.rs` 不改。

- [ ] **Step 6: 更新两个门禁脚本**

- `scripts/check-desktop.sh` 的 rust 段改为 `cargo check --workspace --tests --manifest-path "$DESKTOP_DIR/src-tauri/Cargo.toml"` 与 `cargo test --workspace --manifest-path "$DESKTOP_DIR/src-tauri/Cargo.toml"`。
- `scripts/sync-desktop-version.py`：把单 crate 常量 `CRATE = "zenagent-desktop"` 换成 `CRATES = ("zenagent-desktop", "zenagent-desktop-core")`，并为 core crate 增一份 `CARGO_TOML` 路径（`desktop/src-tauri/crates/zenagent-desktop-core/Cargo.toml`）；`--check` 与写入两条路径都要覆盖两个 crate。

- [ ] **Step 7: 运行门禁确认通过**

Run:
```bash
pnpm --dir desktop test
python3 scripts/sync-desktop-version.py --check
cargo test --workspace --manifest-path desktop/src-tauri/Cargo.toml
bash scripts/check-desktop.sh
```
Expected: `version.test.ts` PASS；`cargo test` 里 `rpc.rs` 的既有测试全部 PASS（`candidate_paths_*`、`stop_proc_*`、`basename_*`、`shape_tests`、`open_external_tests` 等）；`check-desktop.sh` 全绿（style guards / eslint / unit tests / `tsc --noEmit && vite build`）。若 `cargo check` 报 capability 权限找不到，回到 Step 5 确认三个插件直接依赖还在。

- [ ] **Step 8: 提交**

```bash
git add desktop/src-tauri scripts/check-desktop.sh scripts/sync-desktop-version.py desktop/tests/version.test.ts
git commit -m "refactor(desktop): extract zenagent-desktop-core crate from src-tauri"
```

---

### Task 2: `ShellOptions { sidecar_name }` 与二进制解析

**Files:**
- Modify: `desktop/src-tauri/crates/zenagent-desktop-core/src/rpc.rs`
- Modify: `desktop/src-tauri/crates/zenagent-desktop-core/src/lib.rs`
- Modify: `desktop/src-tauri/src/lib.rs`
- Test: `desktop/src-tauri/crates/zenagent-desktop-core/src/rpc.rs`（新增 `#[cfg(test)] mod sidecar_tests`）

**Interfaces:**
- Consumes: Task 1 的 `run(context: tauri::Context<tauri::Wry>)`。
- Produces:
  - `pub struct ShellOptions { pub sidecar_name: String }` + `impl Default`（默认 `"zen"`），在 `run` 里 `app.manage(options.clone())`。
  - `pub fn run(context: tauri::Context<tauri::Wry>, options: ShellOptions)`。
  - crate 内：`fn sidecar_exe_name(sidecar: &str) -> String`、`fn resolve_bin_with(env_override: Option<&str>, requested: Option<&str>, sidecar: &str, exe_dir: Option<&Path>, home: Option<&str>, dev_bin: Option<String>) -> String`、`fn resolve_bin(requested: Option<&str>, sidecar: &str) -> String`。
  - 命令签名变化：`rpc_start(app, state: State<'_, RpcState>, shell: State<'_, ShellOptions>, options: StartOptions)`；`runtime_probe(shell: State<'_, ShellOptions>)`。
  - 上游 app crate 传 `ShellOptions { sidecar_name: "zen".into() }`（行为不变）。

- [ ] **Step 1: 写失败的测试**

在 `rpc.rs` 末尾新增：

```rust
#[cfg(test)]
mod sidecar_tests {
    use super::*;

    #[test]
    fn a_configured_sidecar_name_is_used_for_the_executable_sibling() { /* sidecar_exe_name + candidate_paths */ }

    #[cfg(windows)]
    #[test]
    fn the_windows_sidecar_keeps_the_exe_extension() { /* assert_eq!(sidecar_exe_name("lingqi-zen"), "lingqi-zen.exe") */ }

    #[test]
    fn an_env_override_beats_the_sidecar_name() { /* resolve_bin_with(Some("/opt/zen"), ...) == "/opt/zen" */ }

    #[test]
    fn an_empty_env_override_is_ignored() { /* resolve_bin_with(Some("  "), None, "lingqi-zen", None, None, None) == "lingqi-zen" */ }

    #[test]
    fn an_explicit_path_wins_over_the_sidecar_name() { /* requested = Some("/x/y/zen") */ }

    #[test]
    fn without_any_candidate_the_requested_or_sidecar_name_is_the_fallback() { /* requested None → sidecar; requested Some("zen") → "zen" */ }
}
```
断言要点：`resolve_bin_with` 的优先级固定为 ①非空 `env_override` ②含 `/` 的 `requested` ③`candidate_paths(sidecar_exe_name(sidecar), exe_dir, home)` 中第一个存在的文件（`exe_dir` 存在时先看 sibling，再看 `dev_bin`，再按前缀顺序）④`requested.unwrap_or(sidecar)`。

- [ ] **Step 2: 运行测试确认失败**

Run: `cargo test --workspace --manifest-path desktop/src-tauri/Cargo.toml sidecar_tests`
Expected: FAIL（`sidecar_exe_name` / `resolve_bin_with` 未定义）

- [ ] **Step 3: 实现解析函数**

- `exe_sibling_name() -> &'static str` 换成 `sidecar_exe_name(sidecar: &str) -> String`：Windows 追加 `.exe`，其余平台原样返回。
- `resolve_bin(bin: &str) -> String` 拆成两层：`resolve_bin` 读 `ZEN_DESKTOP_BIN` / `exe_dir()` / `HOME` / `dev_checkout_bin()` 后调用纯函数 `resolve_bin_with`；`resolve_bin_with` 内部把原来写死的 `exe_sibling_name()` 换成 `sidecar_exe_name(sidecar)`，并把末尾的 `bin.to_string()` 换成 `requested.unwrap_or(sidecar).to_string()`。`candidate_paths` 本身签名不变。
- `start_rpc_blocking(app, state, options, sidecar: String)`：`let bin = resolve_bin(options.bin.as_deref(), &sidecar);`；`sibling_exists` 用 `sidecar_exe_name(&sidecar)`。
- `runtime_probe` 改为 `resolve_bin(None, &shell.sidecar_name)`（前端从不传 `bin`，探测必须跟随同一配置）。
- `rpc_start` 把 `shell.sidecar_name.clone()` 传进 `spawn_blocking` 闭包。

- [ ] **Step 4: 实现 `ShellOptions` 并接线**

core `src/lib.rs`：

```rust
/// What a downstream app crate configures; everything else is derived from
/// the app crate's own `tauri.conf.json`.
#[derive(Clone, Debug)]
pub struct ShellOptions {
    /// The CLI this shell resolves and spawns (`zen` upstream).
    pub sidecar_name: String,
}

impl Default for ShellOptions { /* sidecar_name: "zen".into() */ }

pub fn run(context: tauri::Context<tauri::Wry>, options: ShellOptions) { /* ... .manage(options.clone()) ... */ }
```

上游 `desktop/src-tauri/src/lib.rs` 改为 `zenagent_desktop_core::run(tauri::generate_context!(), ShellOptions::default())`。

- [ ] **Step 5: 运行测试与门禁**

Run: `cargo test --workspace --manifest-path desktop/src-tauri/Cargo.toml` → 全绿（含既有 `candidate_paths_*` 与新 `sidecar_tests`）；`cargo check --workspace --tests --manifest-path desktop/src-tauri/Cargo.toml` → 通过。

- [ ] **Step 6: 提交**

```bash
git add desktop/src-tauri
git commit -m "feat(desktop): make the sidecar name configurable via ShellOptions"
```

---

### Task 3: 托盘身份取自 `productName`

**Files:**
- Modify: `desktop/src-tauri/crates/zenagent-desktop-core/src/lib.rs`
- Test: 同文件内新增 `#[cfg(test)] mod identity_tests`

**Interfaces:**
- Consumes: Task 2 的 `run(context, options)`。
- Produces: crate 内 `struct TrayLabels { open: String, quit: String, tooltip: String }` 与 `fn tray_labels(name: &str) -> TrayLabels`；`run` 的 `setup` 用 `context.config().product_name` 派生 `name`，`name` 为 `None` / 空白时回退 `"ZenAgent"`。

- [ ] **Step 1: 写失败的测试**

```rust
#[cfg(test)]
mod identity_tests {
    use super::*;

    #[test]
    fn tray_labels_follow_the_product_name() { /* tray_labels("灵器 AI") == ("Open 灵器 AI", "Quit 灵器 AI", "灵器 AI") */ }

    #[test]
    fn a_blank_product_name_falls_back_to_zenagent() { /* tray_labels("   ") → 三个值都以 "ZenAgent" 为名 */ }
}
```
`TrayLabels` 需要 `#[derive(Debug, PartialEq)]` 才能直接 `assert_eq!`。

- [ ] **Step 2: 运行测试确认失败**

Run: `cargo test --workspace --manifest-path desktop/src-tauri/Cargo.toml identity_tests`
Expected: FAIL（`tray_labels` 未定义）

- [ ] **Step 3: 实现**

- 新增 `TrayLabels` + `tray_labels(name: &str) -> TrayLabels`（`open` = `format!("Open {name}")`，`quit` = `format!("Quit {name}")`，`tooltip` = `name.to_string()`），并把「空/空白回退 `ZenAgent`」放在 `tray_labels` 内部（`let name = if name.trim().is_empty() { "ZenAgent" } else { name.trim() }`），这样回退逻辑本身被测试覆盖。
- `run` 的 `setup` 闭包开头：`let name = context.config().product_name.clone().unwrap_or_default(); let labels = tray_labels(&name);`，然后 `MenuItem::with_id(app, "open", labels.open, true, None::<&str>)?`、`MenuItem::with_id(app, "quit", labels.quit, ...)`、`.tooltip(labels.tooltip)`。
- `context.config()` 已在同文件用于 updater 判定，沿用同一访问方式；`product_name` 是 `Option<String>`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cargo test --workspace --manifest-path desktop/src-tauri/Cargo.toml`
Expected: PASS（`identity_tests` 两条 + 既有全部）

- [ ] **Step 5: 提交**

```bash
git add desktop/src-tauri
git commit -m "feat(desktop): derive tray labels from the app crate's productName"
```

---

### Task 4: 前端 spawn 配置（`ZenShellConfig.spawn`）

**Files:**
- Create: `desktop/src/shell/spawn.ts`
- Modify: `desktop/src/shell/types.ts`
- Modify: `desktop/src/shell/index.ts`
- Modify: `desktop/src/shell/context.tsx`
- Modify: `desktop/src/state/prefs.ts`
- Modify: `desktop/src/state/sessionBoot.ts`
- Test: `desktop/tests/prefs.test.ts`、`desktop/tests/sessionBoot.test.ts`

**Interfaces:**
- Consumes: Task 1–3 与上游既有 `spawnArgs` / `RpcClient.start`。
- Produces:

```ts
// desktop/src/shell/spawn.ts —— 零 import 的叶子模块
export interface ShellSpawnConfig {
  /** 激活已注册的 ZenAppSpec：追加 `--app <id>`。 */
  app?: string
  /** 完整替换默认标志列表；`--app` 与 `--resume` 仍在其后追加。 */
  args?: readonly string[]
}
export function setSpawnConfig(config: ShellSpawnConfig | undefined): void
export function getSpawnConfig(): ShellSpawnConfig
```

`ZenShellConfig` 增加 `spawn?: ShellSpawnConfig`；`desktop/src/shell/index.ts` 导出 `ShellSpawnConfig` 类型与 `getSpawnConfig`（下游只读，setter 供 `ShellProvider` 与测试使用）。

- [ ] **Step 1: 写失败的测试**

`desktop/tests/prefs.test.ts` 新增（每个用例 `finally` 里 `setSpawnConfig(undefined)` 复位，因为配置是模块级单例）：

- `默认 spawnArgs 逐字节不变`：`spawnArgs()` 与 `spawnArgs('/sessions/c.jsonl')` 仍等于现有断言（回归锁）。
- `app 追加在默认标志之后`：`setSpawnConfig({ app: 'lingqi-novel' })` → `spawnArgs()` 末尾是 `['--app', 'lingqi-novel']`；`spawnArgs('/s.jsonl')` 同时含 `--resume /s.jsonl` 与 `--app lingqi-novel`。
- `args 完全替换默认标志`：`setSpawnConfig({ args: ['--mode', 'ask'] })` → `spawnArgs()` 恰为 `['--mode','ask']`（不含 `--retries` / `--automations` / `--builtin-browser`）；`setSpawnConfig({ args: ['--mode','ask'], app: 'x' })` → `['--mode','ask','--app','x']`。
- `undefined 复位`：`setSpawnConfig({ app: 'x' })` 后 `setSpawnConfig(undefined)` → `spawnArgs()` 回到默认。

`desktop/tests/sessionBoot.test.ts`：在 `scripted()` 里让 `rpc_start` 分支把 `args?.options` 记进 `starts: Record<string, unknown>[]`（`scripted` 的返回值加 `starts`），并扩展既有用例 `a dead runtime falls back to rpc_start, then pins the session`：断言 `fake.starts[0]?.args` 深等于 `spawnArgs()`（Review Focus 3）。

- [ ] **Step 2: 运行测试确认失败**

Run: `pnpm --dir desktop test`
Expected: FAIL（`../src/shell/spawn.ts` 不存在 / `spawnArgs` 忽略配置 / `starts` 未记录）

- [ ] **Step 3: 实现**

- `src/shell/spawn.ts`：模块级 `let current: ShellSpawnConfig = {}`；`setSpawnConfig(config)` 存 `config ?? {}`；`getSpawnConfig()` 返回 `current`。
- `src/state/prefs.ts` 的 `spawnArgs`：

```ts
export function spawnArgs(resume?: string | null): string[] {
  const { app, args } = getSpawnConfig()
  if (args) {
    const flags = [...args]
    if (app !== undefined && app !== '') flags.push('--app', app)
    if (resume) flags.push('--resume', resume)
    return flags
  }
  // 默认分支保持今天的字节级顺序（--resume 在 --automations 之前），
  // 既有断言按原样通过；只有 args 替换分支才把 --app/--resume 追加在
  // 自定义标志之后。
  const flags = ['--mode', 'ask', '--retries', String(SPAWN_RETRIES)]
  if (resume) flags.push('--resume', resume)
  flags.push('--automations', '--builtin-browser')
  if (app !== undefined && app !== '') flags.push('--app', app)
  return flags
}
```
（`SPAWN_RETRIES` 保持导出；默认分支——含带 `resume` 的调用——的输出与今天逐字节一致，既有 `deepEqual` 断言按原样通过。）
- `src/shell/context.tsx` 的 `ShellProvider`：在计算 `value` 的 `useMemo` 体内调用 `setSpawnConfig(value.spawn)`，并加一行注释说明为什么必须在 render 期写入（React 子组件的 effect 先于父组件 effect 执行，`App` 的自动 `connect` 会抢在 `ShellProvider` 的 effect 之前读配置）。
- `src/shell/types.ts`：`import type { ShellSpawnConfig } from './spawn.ts'` 并在 `ZenShellConfig` 加 `spawn?: ShellSpawnConfig`；`src/shell/index.ts` 导出该类型与 `getSpawnConfig`。
- `src/state/sessionBoot.ts`：`import { spawnArgs } from './prefs.ts'`，把 `rpc.start({ cwd: override.project ?? undefined })` 改为 `rpc.start({ cwd: override.project ?? undefined, args: spawnArgs() })`。（有意的行为对齐：今天 runtime 挂掉后 fallback 起的子进程不带任何 flag，改后与 `connectionSlice` 常规 connect 路径一致地携带默认标志——这是本任务唯一一处上游行为变化，e2e 是否仍绿以门禁为准。）

- [ ] **Step 4: 运行测试与类型检查**

Run: `pnpm --dir desktop test && pnpm --dir desktop build`
Expected: 全绿（新增 prefs/sessionBoot 用例 PASS；`tsc --noEmit` 通过）。

- [ ] **Step 5: 提交**

```bash
git add desktop/src desktop/tests
git commit -m "feat(desktop): let ZenShellConfig override spawn args and activate an app"
```

---

### Task 5: 前端品牌字符串（`__APP_NAME__`）

**Files:**
- Create: `desktop/src/brand.ts`
- Modify: `desktop/src/vite-env.d.ts`
- Modify: `desktop/vite.config.ts`
- Modify: `desktop/src/i18n/messages.ts`
- Modify: `desktop/src/ErrorBoundary.tsx`
- Modify: `desktop/src/state/detachWindow.ts`
- Modify: `desktop/src/ui/sessions/fileDialog.ts`
- Modify: `desktop/src/ui/composer/pickImages.ts`
- Test: `desktop/tests/brand.test.ts`（新建）

**Interfaces:**
- Consumes: 无。
- Produces: `export const APP_NAME: string`（`desktop/src/brand.ts`）；`declare const __APP_NAME__: string`（`vite-env.d.ts`）；i18n 目录新增 `{app}` 占位符语义——`translate()` 在应用 `params` 之前先把 `{app}` 替换为 `APP_NAME`。

- [ ] **Step 1: 写失败的测试**

`desktop/tests/brand.test.ts`：

```ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { APP_NAME } from '../src/brand.ts'
import { translate } from '../src/i18n/messages.ts'

test('APP_NAME falls back to ZenAgent without a Vite define', () => {
  assert.equal(APP_NAME, 'ZenAgent')
})

test('the {app} placeholder is substituted without params', () => {
  assert.equal(translate('zh', 'composer.placeholder'), '给 ZenAgent 一个任务…（/ 唤出命令）')
  assert.ok(!translate('en', 'rpc.error.sessionLeaseBusy').includes('{app}'))
})

test('{app} and {version} coexist', () => {
  assert.equal(translate('en', 'update.available', { version: '9.9.9' }), 'ZenAgent 9.9.9 is available')
  assert.equal(translate('zh', 'update.manual', { version: '9.9.9' }), 'ZenAgent 9.9.9 可用（请下载安装包）')
})
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pnpm --dir desktop test`
Expected: FAIL（`../src/brand.ts` 不存在）

- [ ] **Step 3: 实现 `brand.ts` 与构建期注入**

```ts
// desktop/src/brand.ts
declare const __APP_NAME__: string

/** The product name baked in at build time (`vite.config.ts` `define`);
 * `ZenAgent` when the bundler did not define one (node --test, plain vite). */
export const APP_NAME: string =
  typeof __APP_NAME__ === 'string' && __APP_NAME__.trim() !== '' ? __APP_NAME__ : 'ZenAgent'
```

- `src/vite-env.d.ts` 追加 `declare const __APP_NAME__: string`。
- `vite.config.ts` 的 `define` 增加 `__APP_NAME__: JSON.stringify('ZenAgent')`。

- [ ] **Step 4: i18n 与四处硬编码**

- `src/i18n/messages.ts`：把 14 处字面量 `ZenAgent`（zh 7 处：`rpc.error.sessionLeaseBusy`、`composer.placeholder`、`update.manual`、`update.available`、`update.blocked`、`home.titleInProjectBefore`、`home.titleIdleBefore`；en 对应 7 处）改成 `{app}`；文件顶部 `import { APP_NAME } from '../brand.ts'`；`translate()` 改为先 `const text = (dicts[locale][key] ?? key).replaceAll('{app}', APP_NAME)`，再走原有的 `params` 替换（`{app}` 不再需要调用方传参）。
- `src/ErrorBoundary.tsx` 的 `document.title = 'ZenAgent'` → `document.title = APP_NAME`。
- `src/state/detachWindow.ts` 的 `` `${info.title} · ZenAgent` `` → `` `${info.title} · ${APP_NAME}` ``。
- `src/ui/sessions/fileDialog.ts`（2 处 `title: 'ZenAgent'`）与 `src/ui/composer/pickImages.ts`（1 处）→ `title: APP_NAME`。
- `desktop/index.html` 的 `<title>` 不改（下游自带自己的 `index.html`）。

- [ ] **Step 5: 运行测试与门禁**

Run: `pnpm --dir desktop test && pnpm --dir desktop lint && pnpm --dir desktop build`
Expected: 全绿。既有 `tests/fileDialog.test.ts` / `tests/pickImages.test.ts` 断言 `title: 'ZenAgent'` 仍成立（默认品牌未变）；`tests/i18nKeys.test.ts` 不受影响。

- [ ] **Step 6: 提交**

```bash
git add desktop/src desktop/tests desktop/vite.config.ts
git commit -m "feat(desktop): inject the product name at build time for chrome and i18n"
```

---

### Task 6: 下游手册补齐 Rust crate 与构建期配置

**Files:**
- Modify: `docs/guide/downstream-apps.md`

**Interfaces:**
- Consumes: Task 1–5 的最终接口（`zenagent-desktop-core`、`ShellOptions`、`ShellSpawnConfig`、`__APP_NAME__`）。
- Produces: 手册新增一节，供 Plan 3 的实现者直接照做。

- [ ] **Step 1: 补写文档**

在 `docs/guide/downstream-apps.md` 的「四、前端桌面壳」之后新增「五、Rust 壳 crate 与构建期身份」，内容必须覆盖：

1. **依赖方式**：`zenagent-desktop-core = { path = "<上游 checkout>/desktop/src-tauri/crates/zenagent-desktop-core" }`（本地路径依赖；不发 crates.io、不发 npm）。
2. **下游 app crate 必须自备的东西**：`tauri.conf.json`（`productName` / `identifier` / 窗口 `label: "main"` / CSP）、`build.rs`（`tauri_build::build()`）、`capabilities/default.json`（沿用上游的 `windows: ["main", "session-*"]` 与权限列表）、`icons/`、`tauri.release.conf.json`（`bundle.externalBin` 指向自己的 sidecar 名），以及三个 `tauri-plugin-*` 直接依赖（ACL 发现需要，见 Task 1 Step 5）。
3. **入口**：`fn main() { zenagent_desktop_core::run(tauri::generate_context!(), ShellOptions { sidecar_name: "lingqi-zen".into() }) }`，并说明 `sidecar_name` 同时决定 `runtime_probe` 的探测目标；`ZEN_DESKTOP_BIN` 仍然最高优先（开发期指向自己的 venv CLI）。
4. **前端 spawn 配置**：`ZenShellConfig.spawn` 的 `app`（→ `--app <id>`）与 `args`（完整替换默认标志）的语义，以及「分离会话窗口也会带上同一份配置」。
5. **品牌**：`__APP_NAME__` 由下游自己的 `vite.config.ts` `define` 注入；i18n 里的 `{app}`、native dialog 标题、托盘文案（来自 `productName`）都不需要下游再改代码。
6. **明确不做**：不 fork `desktop/` 源码树；不新增 `package.json` exports；深 import 只集中在下游的一层目录里。

- [ ] **Step 2: 自查文档与实现一致**

逐条对照 Task 1–5 的最终签名与字段名（`ShellOptions.sidecar_name`、`ShellSpawnConfig.app` / `.args`、`__APP_NAME__`、`zenagent-desktop-core`），确保手册里没有已不存在的名字。

- [ ] **Step 3: 提交**

```bash
git add docs/guide/downstream-apps.md
git commit -m "docs: document the reusable desktop core crate and build-time identity"
```

---

### Task 7: 版本、Changelog 与全量门禁

**Files:**
- Modify: `pyproject.toml`
- Modify: `CHANGELOG.md`
- Modify（由脚本写入）: `desktop/package.json`、`desktop/src-tauri/tauri.conf.json`、`desktop/src-tauri/Cargo.toml`、`desktop/src-tauri/crates/zenagent-desktop-core/Cargo.toml`、`desktop/src-tauri/Cargo.lock`

**Interfaces:**
- Consumes: Task 1–6 全部完成。
- Produces: 一个可发版的 0.21.0 分支状态（**不打 tag、不推送**）。

- [ ] **Step 1: 提升版本**

`pyproject.toml` 的 `[project] version` 改为 `0.21.0`，然后：

```bash
python3 scripts/sync-desktop-version.py
python3 scripts/sync-desktop-version.py --check
```
Expected: `--check` 退出 0（core crate 也被同步）。

- [ ] **Step 2: 写 Changelog**

`CHANGELOG.md` 顶部（`# Changelog` 说明段之后、`## v0.20.0` 之前）新增 `## v0.21.0 — 2026-12-08`，`### Added` 三条：
- 可复用 Rust 壳 crate `zenagent-desktop-core`（`ShellOptions.sidecar_name`，托盘文案取自 `productName`）；
- `ZenShellConfig.spawn`（`app` → `--app <id>`，`args` 完整替换默认启动标志；分离会话窗口同样生效）；
- 构建期品牌注入 `__APP_NAME__`（i18n `{app}` 占位符、native dialog 标题、窗口标题、错误边界）。

**不要**改写或删除任何既有版本条目。

- [ ] **Step 3: 跑全量门禁**

Run:
```bash
bash scripts/check.sh
bash scripts/check-desktop.sh --with-rust
```
Expected: 两者全绿。`check.sh` 的 worktree hygiene 一步若因既存的 `/private/tmp/clean-89b` 报红，如实记录（见 Global Constraints），不要 `--apply`。

- [ ] **Step 4: 提交**

```bash
git add pyproject.toml CHANGELOG.md desktop
git commit -m "chore(release): 0.21.0 — reusable desktop core crate, spawn and brand config"
```

- [ ] **Step 5: 停手交接**

发版（`git tag v0.21.0` / `git push` / `scripts/release-check.sh` 之后的 PyPI 发布）**需要用户明确同意**才执行。本任务只把分支留在可发版状态。
