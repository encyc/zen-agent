# SSH 主机管理与专用 SSH 工具 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 Zen Agent 构建完整的 SSH 主机管理（`~/.zenagent/ssh.json` + `~/.ssh/config` 幂等导入）、基于系统 OpenSSH + `ControlMaster` 的专用工具（`ssh_exec` / `ssh_transfer`）、细粒度安全审批、CLI（`zen ssh`）及 Desktop 设置页管理界面。

**Architecture:** 新增纯底层包 `zenagent/ssh/`（无 `app`/`cli` 依赖）负责配置存储、OpenSSH 配置解析和子进程执行；在 `zenagent/tools/ssh.py` 暴露按需挂载的 `ssh_exec`/`ssh_transfer` 工具并在 `zenagent/prompts/` 注册可选的 `ssh_hosts` 块；在 `PermissionGate` 接入主机策略与灾难/破坏性/凭证保护规则，并通过 `zen ssh` CLI 与 RPC + Desktop `SshSettings` 提供双端一致管理。

**Tech Stack:** Python 3.11+（纯标准库 `asyncio`/`subprocess`/`json`/`shlex`/`hashlib`/`tempfile`）、系统 OpenSSH (`ssh`/`scp`)、pytest、mypy、ruff、React + TypeScript + Vite + CSS Modules + Vitest。

**Spec:** `docs/superpowers/specs/2026-12-22-ssh-management-design.md`

## Global Constraints

- 零新增第三方 Python 依赖；仅使用 Python 标准库与系统 OpenSSH (`ssh` / `scp`)。
- 严格遵守导入分层：`zenagent/ssh/` 不得导入 `zenagent.app` 或 `zenagent.cli`；通过 `python3 scripts/check_shape.py`。
- 新 Python 模块必须通过 `uv run mypy zenagent` 和 `uv run ruff check .`。
- 未启用任何 SSH 主机时，`ALL_TOOLS` 与默认系统提示渲染结果保持不变，不破坏 `scripts/prompt_goldens.py` 测试。
- 配置文件 `~/.zenagent/ssh.json` 原子写入，权限 `0600`（目录 `0700`），支持 `ZENAGENT_SSH_CONFIG_PATH` 环境变量覆盖；绝不复制或暴露 SSH 私钥。
- RPC 协议修改后必须运行 `uv run python scripts/gen_rpc_ts.py` 同步 `desktop/src/rpc/wire.gen.ts`，并通过 `--check`。
- Desktop 新增文案接入双语 `desktop/src/i18n/messages.ts`，样式遵守设计 token，通过 `bash scripts/check-desktop.sh`。

## Review Focus

- **`~/.ssh/config` 复杂语法与循环 `Include`**：大小写混写、`Key=Value` 语法、混合别名 `Host lingqiai *.prod` 及互相 `Include` 的文件必须安全解析、只提取具名非通配别名、不陷入死循环（由 Task 2 测试钉死）。
- **路径与参数注入**：远端 `cwd` 含空格/单引号、或文件名以 `-` 开头（如 `-oProxyCommand=...`）时，必须通过 `shlex.quote` 与 `--` 分隔符彻底防注入（由 Task 3 测试钉死）。
- **非交互挂起防护**：遇到密码认证失败或主机不可达时，必须传 `-o BatchMode=yes` 与 `-o ConnectTimeout=...` 且 `stdin=DEVNULL`，超时或 `abort` 时立即终止子进程（由 Task 3 测试钉死）。
- **符号链接绕过凭证上传保护**：工作区内指向 `~/.ssh/id_ed25519` 的软链接通过 `ssh_transfer(upload)` 上传时，必须解析真实路径并硬拒绝 `refuse`（由 Task 5 测试钉死）。
- **macOS 长 `TMPDIR` 导致 `ControlPath` 超长**：控制 socket 路径总长度必须严格小于 90 字节（目录权限 `0700`），避免 OpenSSH 报 `Unix domain socket path too long`（由 Task 3 测试钉死）。

---

## File Structure

| 文件 | 职责 |
|---|---|
| `zenagent/ssh/__init__.py` | 包导出（模型、存储、解析器、执行器） |
| `zenagent/ssh/store.py` | `SshHost` 数据模型、校验、`~/.zenagent/ssh.json` 原子读写与容错 |
| `zenagent/ssh/config_parser.py` | `~/.ssh/config` 解析（含一级 `Include`）与幂等导入 |
| `zenagent/ssh/runner.py` | OpenSSH `ssh`/`scp` 参数构造、`ControlMaster` 路径与清理、执行/传输/测通 |
| `zenagent/tools/ssh.py` | `ssh_exec` 与 `ssh_transfer` 工具构建器 |
| `zenagent/prompts/blocks/ssh_hosts.md` | 可选系统提示块：已启用 SSH 主机清单 |
| `zenagent/prompts/blocks/tools/ssh_exec.md` / `ssh_transfer.md` | 两个 SSH 工具的提示词描述块 |
| `zenagent/prompts/spec.py` & `zenagent/prompts/__init__.py` | 注册 `ssh_hosts` 与两个工具描述块并支持按需渲染 |
| `zenagent/app/safety.py` & `zenagent/app/permissions.py` | 远端破坏性命令检查、SSH 审批目标与 `PermissionGate.assess` 集成 |
| `zenagent/app/runtime/skills_recompose.py` & `zenagent/app/runtime/core.py` | 按需挂载 SSH 工具、渲染 `ssh_hosts` 块、热刷新方法 |
| `zenagent/subagent/policy.py` & `zenagent/subagent/tools.py` | 向子代理注入 `ssh_hosts` 清单块 |
| `zenagent/cli/sshcmd.py` & `zenagent/cli/main.py` | `zen ssh` 子命令组（list/import/add/edit/enable/disable/remove/test） |
| `zenagent/cli/rpc/protocol/_views.py`（或 `_ssh.py`）& `ops_ssh.py` & `server.py` | RPC 协议类型、handler 挂载与会话热刷新 |
| `desktop/src/rpc/wire.gen.ts` & `desktop/src/rpc/client.ts` | 生成 TS 线协议与 `ssh.*` 客户端封装 |
| `desktop/src/i18n/messages.ts` & `desktop/src/ui/pages/settingsNav.tsx` & `SettingsPage.tsx` | 注册「SSH 主机」导航项、双语文案与懒加载路由 |
| `desktop/src/ui/pages/SshSettings.tsx` & `SshSettings.module.css` | Desktop SSH 主机管理页（列表、扫描导入弹窗、新增/编辑表单、测通） |

---

### Task 1: SSH 配置存储与数据模型 (`zenagent/ssh/store.py`)

**Files:**
- Create: `zenagent/ssh/__init__.py`
- Create: `zenagent/ssh/store.py`
- Test: `tests/test_ssh_store.py`

**Interfaces:**
- Produces:
  - `SshHost` frozen dataclass（字段：`id: str`, `kind: Literal["ssh"] = "ssh"`, `label: str = ""`, `source: Literal["ssh_config", "manual"] = "manual"`, `ssh_alias: str | None = None`, `hostname: str | None = None`, `user: str | None = None`, `port: int | None = None`, `identity_file: str | None = None`, `proxy_jump: str | None = None`, `description: str = ""`, `default_cwd: str | None = None`, `enabled: bool = False`, `permission: Literal["ask", "auto"] = "ask"`, `strict_host_key: Literal["accept-new", "yes"] = "accept-new"`, `connect_timeout_s: int = 10`）
  - `SshStoreSnapshot(hosts: tuple[SshHost, ...], problem: str | None = None)`
  - `ssh_config_store_path() -> Path`
  - `validate_ssh_host(host: SshHost) -> SshHost`
  - `load_ssh_store() -> SshStoreSnapshot`
  - `save_ssh_hosts(hosts: Sequence[SshHost]) -> None`
  - `upsert_ssh_host(host: SshHost) -> SshHost`
  - `remove_ssh_host(host_id: str) -> bool`
  - `set_ssh_host_enabled(host_id: str, enabled: bool) -> SshHost`
  - `enabled_ssh_hosts() -> list[SshHost]`
  - `get_ssh_host(host_id: str) -> SshHost | None`

- [ ] **Step 1: Write failing tests in `tests/test_ssh_store.py`**

```python
import os
import stat
import pytest
from zenagent.ssh.store import (
    SshHost,
    enabled_ssh_hosts,
    load_ssh_store,
    remove_ssh_host,
    set_ssh_host_enabled,
    upsert_ssh_host,
)

def test_roundtrip_and_file_permissions(tmp_path, monkeypatch):
    store_file = tmp_path / "ssh.json"
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(store_file))
    host = SshHost(
        id="lingqiai",
        source="ssh_config",
        ssh_alias="lingqiai",
        description="Backend server",
        default_cwd="/srv/app",
        enabled=True,
        permission="ask",
    )
    upsert_ssh_host(host)
    assert stat.S_IMODE(os.stat(store_file).st_mode) == 0o600
    snap = load_ssh_store()
    assert snap.problem is None
    assert len(snap.hosts) == 1
    assert snap.hosts[0].id == "lingqiai"
    assert snap.hosts[0].kind == "ssh"
    assert [h.id for h in enabled_ssh_hosts()] == ["lingqiai"]

def test_validation_rejects_invalid_id_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    with pytest.raises(ValueError):
        upsert_ssh_host(SshHost(id="-bad", source="manual", hostname="1.2.3.4"))
    with pytest.raises(ValueError):
        upsert_ssh_host(SshHost(id="ok", source="manual", hostname="1.2.3.4", connect_timeout_s=1))
    with pytest.raises(ValueError):
        upsert_ssh_host(SshHost(id="nohost", source="manual"))

def test_corrupt_json_returns_problem_without_overwriting(tmp_path, monkeypatch):
    store_file = tmp_path / "ssh.json"
    store_file.write_text("{broken json", encoding="utf-8")
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(store_file))
    snap = load_ssh_store()
    assert snap.problem is not None
    assert snap.hosts == ()
    assert enabled_ssh_hosts() == []
    assert store_file.read_text(encoding="utf-8") == "{broken json"

def test_toggle_and_remove(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(id="xiguang", source="ssh_config", ssh_alias="xiguang"))
    assert enabled_ssh_hosts() == []
    set_ssh_host_enabled("xiguang", True)
    assert [h.id for h in enabled_ssh_hosts()] == ["xiguang"]
    assert remove_ssh_host("xiguang") is True
    assert remove_ssh_host("xiguang") is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ssh_store.py -v`  
Expected: FAIL (`ModuleNotFoundError: No module named 'zenagent.ssh'`).

- [ ] **Step 3: Implement `zenagent/ssh/store.py` and `zenagent/ssh/__init__.py`**

实现要求：
- `ssh_config_store_path()` 读取 `ZENAGENT_SSH_CONFIG_PATH`，否则使用 `zenagent.project.zenagent_home() / "ssh.json"`。
- `validate_ssh_host()` 校验：`id` 匹配 `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`；`source == "ssh_config"` 时要求 `ssh_alias` 非空；`source == "manual"` 时要求 `hostname` 非空；`port` 若非空须在 `1..65535`；`connect_timeout_s` 须在 `3..60`；`description` 去除换行并限长 160 字符；`label` 为空时默认等于 `id`。
- `save_ssh_hosts()` 使用同目录临时文件 + `os.chmod(0o600)` + `os.replace()` 原子写入，父目录权限 `0700`（参考 `zenagent/settings.py`）。
- 仅使用标准库与 `zenagent.project.zenagent_home`。

- [ ] **Step 4: Run test & lint**

Run: `uv run pytest tests/test_ssh_store.py -v && uv run mypy zenagent/ssh && uv run ruff check zenagent/ssh tests/test_ssh_store.py`  
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/ssh/__init__.py zenagent/ssh/store.py tests/test_ssh_store.py
git commit -m "feat(ssh): add SSH host data model and atomic store"
```

---

### Task 2: `~/.ssh/config` 解析与幂等导入 (`zenagent/ssh/config_parser.py`)

**Files:**
- Create: `zenagent/ssh/config_parser.py`
- Modify: `zenagent/ssh/__init__.py`
- Test: `tests/test_ssh_config_parser.py`

**Interfaces:**
- Consumes: `zenagent.ssh.store` (`SshHost`, `load_ssh_store`, `save_ssh_hosts`)
- Produces:
  - `ParsedSshConfigHost` frozen dataclass（`alias: str`, `hostname: str | None`, `user: str | None`, `port: int | None`, `identity_file: str | None`, `proxy_jump: str | None`, `already_imported: bool = False`）
  - `ImportResult` frozen dataclass（`added: tuple[str, ...]`, `skipped: tuple[str, ...]`, `hosts: tuple[SshHost, ...]`）
  - `default_ssh_config_path() -> Path`
  - `scan_ssh_config(config_path: Path | None = None) -> list[ParsedSshConfigHost]`
  - `import_ssh_config_hosts(config_path: Path | None = None, *, aliases: Sequence[str] | None = None, enable: bool = False) -> ImportResult`
  - `missing_ssh_config_aliases(hosts: Sequence[SshHost], config_path: Path | None = None) -> set[str]`

- [ ] **Step 1: Write failing tests in `tests/test_ssh_config_parser.py`**

```python
from zenagent.ssh.config_parser import (
    import_ssh_config_hosts,
    missing_ssh_config_aliases,
    scan_ssh_config,
)
from zenagent.ssh.store import SshHost, load_ssh_store, upsert_ssh_host

def test_parse_named_hosts_wildcards_equals_and_cyclic_include(tmp_path):
    conf_d = tmp_path / "conf.d"
    conf_d.mkdir()
    main_cfg = tmp_path / "config"
    sub_cfg = conf_d / "extra.conf"
    # Cyclic include back to main_cfg must not loop infinitely
    sub_cfg.write_text(
        f"Include {main_cfg}\n"
        "host xiguang\n"
        "  HostName=10.0.0.2\n"
        "  User ubuntu\n"
        "  Port 2222\n",
        encoding="utf-8",
    )
    main_cfg.write_text(
        f"Include {conf_d}/*.conf\n"
        "Host *\n"
        "  ServerAliveInterval 60\n"
        "Host lingqiai *.prod !bad\n"
        "  HostName 1.2.3.4\n"
        "  User root\n"
        "  IdentityFile ~/.ssh/id_ed25519\n"
        "  ProxyJump jumpserver\n",
        encoding="utf-8",
    )
    entries = scan_ssh_config(main_cfg)
    by_alias = {e.alias: e for e in entries}
    assert set(by_alias) == {"lingqiai", "xiguang"}
    assert by_alias["lingqiai"].hostname == "1.2.3.4"
    assert by_alias["lingqiai"].proxy_jump == "jumpserver"
    assert by_alias["xiguang"].port == 2222

def test_idempotent_import_preserves_existing_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    cfg = tmp_path / "config"
    cfg.write_text(
        "Host lingqiai\n  HostName 1.2.3.4\nHost xiguang\n  HostName 5.6.7.8\n",
        encoding="utf-8",
    )
    upsert_ssh_host(
        SshHost(
            id="lingqiai",
            source="ssh_config",
            ssh_alias="lingqiai",
            description="keep me",
            enabled=True,
            permission="auto",
        )
    )
    res = import_ssh_config_hosts(cfg)
    assert res.added == ("xiguang",)
    assert res.skipped == ("lingqiai",)
    snap = load_ssh_store()
    by_id = {h.id: h for h in snap.hosts}
    assert by_id["lingqiai"].description == "keep me"
    assert by_id["lingqiai"].enabled is True
    assert by_id["lingqiai"].permission == "auto"
    assert by_id["xiguang"].enabled is False
    assert by_id["xiguang"].permission == "ask"

def test_missing_aliases_detected(tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text("Host lingqiai\n  HostName 1.2.3.4\n", encoding="utf-8")
    hosts = [
        SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai"),
        SshHost(id="gone", source="ssh_config", ssh_alias="gone"),
        SshHost(id="manual1", source="manual", hostname="9.9.9.9"),
    ]
    assert missing_ssh_config_aliases(hosts, cfg) == {"gone"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ssh_config_parser.py -v`  
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `zenagent/ssh/config_parser.py` and re-export in `zenagent/ssh/__init__.py`**

实现要点：
- 支持行内 `#` 注释剔除（引号外）、大小写不敏感关键字、`Key Value` 与 `Key=Value` 两种语法。
- `Include` 相对路径按 `~/.ssh`（或当前文件所在目录）解析，用 `visited: set[Path]` 记录已解析文件防止循环，并限制最大递归深度（例如 2）。
- 跳过包含 `*`、`?`、`!` 的 Host token；同一 `Host` 块中多个具名 token 共享该块后续字段。
- `import_ssh_config_hosts` 幂等合并：若 `aliases` 参数非空，仅导入指定别名；已存在的 `id` 或同 `ssh_alias` 条目记入 `skipped` 且保持原设置不变。

- [ ] **Step 4: Run test & lint**

Run: `uv run pytest tests/test_ssh_config_parser.py -v && uv run mypy zenagent/ssh && uv run ruff check zenagent/ssh tests/test_ssh_config_parser.py`  
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/ssh/__init__.py zenagent/ssh/config_parser.py tests/test_ssh_config_parser.py
git commit -m "feat(ssh): parse ~/.ssh/config with idempotent import"
```

---

### Task 3: OpenSSH 执行引擎与 ControlMaster 复用 (`zenagent/ssh/runner.py`)

**Files:**
- Create: `zenagent/ssh/runner.py`
- Modify: `zenagent/ssh/__init__.py`
- Test: `tests/test_ssh_runner.py`

**Interfaces:**
- Consumes: `zenagent.ssh.store.SshHost`
- Produces:
  - `SshExecResult(host_id: str, exit_code: int, stdout: str, stderr: str, duration_ms: int, truncated: bool = False, timed_out: bool = False, aborted: bool = False)`
  - `SshTransferResult(host_id: str, direction: Literal["upload", "download"], local_path: str, remote_path: str, exit_code: int, stdout: str, stderr: str, duration_ms: int)`
  - `SshTestResult(ok: bool, latency_ms: int, message: str, error_kind: str | None = None)`
  - `ssh_binary() -> str | None` / `scp_binary() -> str | None`
  - `control_socket_path(host: SshHost) -> Path | None`
  - `build_ssh_argv(host: SshHost, remote_command: str, *, cwd: str | None = None, use_control_master: bool = True) -> list[str]`
  - `build_scp_argv(host: SshHost, *, direction: Literal["upload", "download"], local_path: str, remote_path: str, recursive: bool = False, use_control_master: bool = True) -> list[str]`
  - `async def run_ssh_exec(host: SshHost, command: str, *, cwd: str | None = None, timeout_s: int = 60, max_output_bytes: int = 32_768, abort: asyncio.Event | None = None) -> SshExecResult`
  - `async def run_ssh_transfer(host: SshHost, *, direction: Literal["upload", "download"], local_path: str, remote_path: str, recursive: bool = False, timeout_s: int = 120, abort: asyncio.Event | None = None) -> SshTransferResult`
  - `async def test_ssh_host(host: SshHost) -> SshTestResult`
  - `async def close_control_master(host: SshHost) -> None`

- [ ] **Step 1: Write failing tests in `tests/test_ssh_runner.py`**

```python
import asyncio
import stat
from pathlib import Path
import pytest
from zenagent.ssh.runner import (
    build_scp_argv,
    build_ssh_argv,
    control_socket_path,
    run_ssh_exec,
    test_ssh_host,
)
from zenagent.ssh.store import SshHost

def test_control_socket_path_is_short_and_private(monkeypatch, tmp_path):
    # Simulate long macOS TMPDIR
    long_tmp = tmp_path / ("a" * 80)
    long_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(long_tmp))
    host = SshHost(id="very-long-server-name-01", source="ssh_config", ssh_alias="very-long-server-name-01")
    sock = control_socket_path(host)
    if sock is not None:  # POSIX
        assert len(str(sock).encode("utf-8")) < 90
        assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o700

def test_build_ssh_argv_non_interactive_and_quoted_cwd():
    host = SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", default_cwd="/srv/my app's")
    argv = build_ssh_argv(host, "ls -la")
    assert "BatchMode=yes" in argv
    assert "ClearAllForwardings=yes" in argv
    assert "--" in argv
    # Quoted cwd prevents injection
    assert "cd '/srv/my app'\"'\"'s' && ls -la" in argv[-1]

def test_build_scp_argv_prevents_option_injection():
    host = SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai")
    argv = build_scp_argv(
        host,
        direction="upload",
        local_path="-oProxyCommand=evil",
        remote_path="/tmp/out",
        recursive=True,
    )
    assert "-B" in argv
    assert "-r" in argv
    sep_idx = argv.index("--")
    assert argv[sep_idx + 1] == "-oProxyCommand=evil"
    assert argv[sep_idx + 2] == "lingqiai:/tmp/out"

@pytest.mark.asyncio
async def test_run_ssh_exec_timeout_and_abort(monkeypatch, tmp_path):
    fake_ssh = tmp_path / "fake_ssh"
    fake_ssh.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
    fake_ssh.chmod(0o755)
    monkeypatch.setattr("zenagent.ssh.runner.ssh_binary", lambda: str(fake_ssh))
    host = SshHost(id="t1", source="ssh_config", ssh_alias="t1")
    res = await run_ssh_exec(host, "sleep 5", timeout_s=1)
    assert res.timed_out is True
    assert res.exit_code != 0

    abort = asyncio.Event()
    async def _trigger():
        await asyncio.sleep(0.1)
        abort.set()
    asyncio.create_task(_trigger())
    res2 = await run_ssh_exec(host, "sleep 5", timeout_s=10, abort=abort)
    assert res2.aborted is True

@pytest.mark.asyncio
async def test_test_ssh_host_classifies_auth_failure(monkeypatch, tmp_path):
    fake_ssh = tmp_path / "fake_ssh"
    fake_ssh.write_text("#!/bin/sh\necho 'Permission denied (publickey).' >&2\nexit 255\n", encoding="utf-8")
    fake_ssh.chmod(0o755)
    monkeypatch.setattr("zenagent.ssh.runner.ssh_binary", lambda: str(fake_ssh))
    host = SshHost(id="t1", source="ssh_config", ssh_alias="t1")
    res = await test_ssh_host(host)
    assert res.ok is False
    assert res.error_kind == "auth_failed"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ssh_runner.py -v`  
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `zenagent/ssh/runner.py` and re-export in `zenagent/ssh/__init__.py`**

实现要点：
- `control_socket_path(host)`：Windows 返回 `None`；POSIX 优先选用短路径 `/tmp/za-ssh-<uid>`（权限 `0700`；校验属主为当前 uid），文件名取 `sha256(f"{host.id}:{target}")[:16]`，确保总路径 < 90 字节。
- `build_ssh_argv` / `build_scp_argv`：严格以参数列表传给 `create_subprocess_exec`；支持 `manual` 模式覆盖 `hostname`/`user`/`port`/`identity_file`/`proxy_jump`（`scp` 用 `-P` 传端口，`ssh` 用 `-p`）；`stdin=asyncio.subprocess.DEVNULL`；输出按 `max_output_bytes` 截断并标记 `truncated=True`。
- 错误分类（`test_ssh_host`）：`auth_failed`（Permission denied / publickey）、`host_key_failed`（Host key verification failed）、`timeout`（timed out / Operation timed out）、`unreachable`（Could not resolve / Connection refused / No route to host）、`missing_binary`（未找到 `ssh`）、`unknown`。

- [ ] **Step 4: Run test & lint**

Run: `uv run pytest tests/test_ssh_runner.py -v && uv run mypy zenagent/ssh && uv run ruff check zenagent/ssh tests/test_ssh_runner.py`  
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/ssh/__init__.py zenagent/ssh/runner.py tests/test_ssh_runner.py
git commit -m "feat(ssh): add OpenSSH runner with ControlMaster and timeout/abort"
```

---

### Task 4: 专用 Agent 工具 (`zenagent/tools/ssh.py`) 与提示词块 (`zenagent/prompts/`)

**Files:**
- Create: `zenagent/tools/ssh.py`
- Create: `zenagent/prompts/blocks/ssh_hosts.md`
- Create: `zenagent/prompts/blocks/tools/ssh_exec.md`
- Create: `zenagent/prompts/blocks/tools/ssh_transfer.md`
- Modify: `zenagent/prompts/spec.py`
- Modify: `zenagent/prompts/__init__.py`
- Test: `tests/test_ssh_tools.py`

**Interfaces:**
- Consumes: `zenagent.ssh.store` (`SshHost`, `enabled_ssh_hosts`), `zenagent.ssh.runner` (`run_ssh_exec`, `run_ssh_transfer`)
- Produces:
  - `build_ssh_tools(*, cwd: Path | None = None, max_output_bytes: int | None = None, host_loader: Callable[[], Sequence[SshHost]] | None = None) -> list[AgentTool]`
  - `format_ssh_hosts_entries(hosts: Sequence[SshHost], *, max_chars: int = 1200) -> str`
  - `zenagent/prompts/spec.py` 中新增 `ssh_hosts`（`optional=True`, `cache_class="session"`, `budget_chars=1500`）与 `tool.ssh_exec` / `tool.ssh_transfer`。

- [ ] **Step 1: Write failing tests in `tests/test_ssh_tools.py`**

```python
from pathlib import Path
import pytest
from zenagent.ssh.runner import SshExecResult
from zenagent.ssh.store import SshHost
from zenagent.tools.ssh import build_ssh_tools, format_ssh_hosts_entries

@pytest.mark.asyncio
async def test_ssh_exec_rejects_unknown_or_disabled_host():
    hosts = [SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", enabled=True)]
    tools = {t.name: t for t in build_ssh_tools(host_loader=lambda: hosts)}
    res = await tools["ssh_exec"].execute("c1", {"host": "xiguang", "command": "uptime"}, None)
    assert res.is_error is True
    assert "lingqiai" in res.content[0].text

@pytest.mark.asyncio
async def test_ssh_exec_calls_runner_with_default_cwd(monkeypatch):
    captured = {}
    async def fake_exec(host, command, *, cwd=None, timeout_s=60, max_output_bytes=32768, abort=None):
        captured.update(host=host.id, command=command, cwd=cwd, timeout_s=timeout_s)
        return SshExecResult(host_id=host.id, exit_code=0, stdout="ok\n", stderr="", duration_ms=12)
    monkeypatch.setattr("zenagent.tools.ssh.run_ssh_exec", fake_exec)
    hosts = [SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", default_cwd="/srv/app", enabled=True)]
    tools = {t.name: t for t in build_ssh_tools(host_loader=lambda: hosts)}
    res = await tools["ssh_exec"].execute("c2", {"host": "lingqiai", "command": "pwd"}, None)
    assert res.is_error is False
    assert captured["host"] == "lingqiai"
    assert captured["cwd"] == "/srv/app"

def test_format_ssh_hosts_entries_compact_and_truncates():
    hosts = [
        SshHost(id=f"srv-{i}", label=f"Server {i}", source="manual", hostname="1.2.3.4", description="x" * 100, enabled=True)
        for i in range(20)
    ]
    text = format_ssh_hosts_entries(hosts, max_chars=400)
    assert len(text) <= 400
    assert "srv-0" in text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ssh_tools.py -v`  
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `zenagent/tools/ssh.py` and register prompt blocks**

实现要点：
- `ssh_exec` 与 `ssh_transfer` 的 `approval="write"`（非只读工具），参数 schema 与设计文档 §5.4 严格一致。
- `ssh_transfer` 将相对 `local_path` 基于 `cwd` 解析，相对 `remote_path` 基于 `host.default_cwd` 拼接（POSIX 路径规范）。
- 在 `zenagent/prompts/spec.py` 新增 `ssh_hosts` block（`optional=True`, `required_vars=("entries",)`, `budget_chars=1500`）与 `tool.ssh_exec` / `tool.ssh_transfer`，并在 `zenagent/prompts/__init__.py` 的 `build_system_prompt()` 增加可选参数 `ssh_hosts_entries: str = ""`（为空时不渲染，保证所有现有 prompt golden 测试 100% 通过）。

- [ ] **Step 4: Run test & prompt golden tests**

Run: `uv run pytest tests/test_ssh_tools.py tests/test_prompts*.py -v && uv run mypy zenagent/tools/ssh.py zenagent/prompts`  
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/tools/ssh.py zenagent/prompts/blocks/ssh_hosts.md zenagent/prompts/blocks/tools/ssh_exec.md zenagent/prompts/blocks/tools/ssh_transfer.md zenagent/prompts/spec.py zenagent/prompts/__init__.py tests/test_ssh_tools.py
git commit -m "feat(ssh): add ssh_exec and ssh_transfer tools and prompt blocks"
```

---

### Task 5: 权限与审批集成 (`zenagent/app/permissions.py` & `zenagent/app/safety.py`)

**Files:**
- Modify: `zenagent/app/safety.py`
- Modify: `zenagent/app/permissions.py`
- Test: `tests/test_ssh_permissions.py`

**Interfaces:**
- Consumes: `zenagent.ssh.store.get_ssh_host`, `zenagent.app.safety.classify_read_path`, `classify_write_path`
- Produces:
  - `zenagent.app.safety.remote_destructive_command_reason(command: str) -> str | None`（不含本地路径 `_recursive_rm_reason`，涵盖 `sudo`、`git reset --hard`、`git push --force`、`curl | sh` 等）
  - `tool_target("ssh_exec", args)` → `f"ssh_exec:{host}:{command}"`
  - `tool_target("ssh_transfer", args)` → `f"ssh_transfer:{host}:{direction}"`
  - `PermissionGate.assess` 对 `ssh_exec` / `ssh_transfer` 的完整裁决（含 `host.permission == "auto"` 直接 `allow`）

- [ ] **Step 1: Write failing tests in `tests/test_ssh_permissions.py`**

```python
from pathlib import Path
import pytest
from zenagent.app.permissions import PermissionGate, tool_target
from zenagent.app.safety import GuardPolicy
from zenagent.ssh.store import SshHost, upsert_ssh_host

def test_ssh_tool_targets_exact_command_and_direction():
    assert tool_target("ssh_exec", {"host": "lingqiai", "command": "docker ps"}) == "ssh_exec:lingqiai:docker ps"
    assert tool_target("ssh_transfer", {"host": "lingqiai", "direction": "upload"}) == "ssh_transfer:lingqiai:upload"

def test_ssh_exec_catastrophic_always_refused_even_on_auto_host(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", enabled=True, permission="auto"))
    gate = PermissionGate(mode="auto", assume_yes=True, policy=GuardPolicy(workspace=tmp_path))
    verdict = gate.assess("ssh_exec", {"host": "lingqiai", "command": "rm -rf /"})
    assert verdict.kind == "refuse"

def test_ssh_exec_auto_host_allows_normal_but_confirms_destructive_in_ask_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", enabled=True, permission="auto"))
    gate = PermissionGate(mode="ask", policy=GuardPolicy(workspace=tmp_path))
    assert gate.assess("ssh_exec", {"host": "lingqiai", "command": "docker ps"}).kind == "allow"
    v_dest = gate.assess("ssh_exec", {"host": "lingqiai", "command": "sudo systemctl restart nginx"})
    assert v_dest.kind == "confirm"
    assert v_dest.risk == "destructive"

@pytest.mark.asyncio
async def test_ssh_exec_headless_auto_host_allowed_ask_host_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(id="auto-srv", source="ssh_config", ssh_alias="auto-srv", enabled=True, permission="auto"))
    upsert_ssh_host(SshHost(id="ask-srv", source="ssh_config", ssh_alias="ask-srv", enabled=True, permission="ask"))
    gate = PermissionGate(mode="ask", interactive=False, assume_yes=False, policy=GuardPolicy(workspace=tmp_path))
    ok1, _ = await gate.check("ssh_exec", {"host": "auto-srv", "command": "uptime"})
    ok2, _ = await gate.check("ssh_exec", {"host": "ask-srv", "command": "uptime"})
    assert ok1 is True
    assert ok2 is False

def test_ssh_transfer_upload_blocks_protected_and_symlink_bypass_but_allows_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", enabled=True, permission="auto"))
    fake_home = tmp_path / "home"
    ssh_dir = fake_home / ".ssh"
    ssh_dir.mkdir(parents=True)
    key = ssh_dir / "id_ed25519"
    key.write_text("SECRET", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    link = ws / "innocent.txt"
    link.symlink_to(key)
    dotenv = ws / ".env"
    dotenv.write_text("FOO=bar\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    gate = PermissionGate(mode="auto", assume_yes=True, policy=GuardPolicy(workspace=ws))
    v_link = gate.assess("ssh_transfer", {"host": "lingqiai", "direction": "upload", "local_path": str(link), "remote_path": "/tmp/x"})
    assert v_link.kind == "refuse"
    v_env = gate.assess("ssh_transfer", {"host": "lingqiai", "direction": "upload", "local_path": str(dotenv), "remote_path": "/tmp/.env"})
    assert v_env.kind == "allow"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ssh_permissions.py -v`  
Expected: FAIL。

- [ ] **Step 3: Update `zenagent/app/safety.py` and `zenagent/app/permissions.py`**

实现要点：
- 在 `safety.py` 抽出 `remote_destructive_command_reason(command: str) -> str | None`（复用既有 shell 解析逻辑，排除仅针对本地工作区的 `_recursive_rm_reason`）。
- 在 `permissions.py`：
  - `expects_target` 加入 `"ssh_exec"` 与 `"ssh_transfer"`；`tool_target` 返回精确目标键；`render_approval_prompt` 对 SSH 工具给出清晰预览（`ssh:<host>: <command>` 或 `ssh:<host>: <direction> <local_path> -> <remote_path>`）。
  - `PermissionGate.assess` 按设计文档 §5.6 的 5 步优先级处理 `ssh_exec` 与 `ssh_transfer`；在 `PermissionGate.check` 中若 `assess` 针对 SSH 返回 `allow`（即 `host.permission == "auto"` 且通过所有安全检查），即使非交互无 `--yes` 也直接放行。

- [ ] **Step 4: Run test & existing permission tests**

Run: `uv run pytest tests/test_ssh_permissions.py tests/test_permissions*.py tests/test_safety*.py -v && uv run mypy zenagent/app/permissions.py zenagent/app/safety.py`  
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/safety.py zenagent/app/permissions.py tests/test_ssh_permissions.py
git commit -m "feat(ssh): integrate SSH tools into PermissionGate and safety guards"
```

---

### Task 6: Runtime 按需挂载、热刷新与 Subagent 支持

**Files:**
- Modify: `zenagent/app/runtime/skills_recompose.py`
- Modify: `zenagent/app/runtime/core.py`
- Modify: `zenagent/subagent/policy.py`
- Modify: `zenagent/subagent/tools.py`
- Test: `tests/test_ssh_runtime.py`

**Interfaces:**
- Consumes: `zenagent.ssh.store.enabled_ssh_hosts`, `zenagent.tools.ssh.build_ssh_tools`, `format_ssh_hosts_entries`
- Produces:
  - `Runtime.refresh_ssh_hosts() -> bool`（重新加载启用主机并触发 `_recompose`，若正在 streaming 则延迟/不破坏当前 turn，与 `refresh_skills` 一致）
  - `assemble_child_spec` 当 `child_tools` 包含 `ssh_exec`/`ssh_transfer` 时，自动向子代理系统提示注入 `ssh_hosts` 清单块。

- [ ] **Step 1: Write failing tests in `tests/test_ssh_runtime.py`**

```python
import pytest
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.ssh.store import SshHost, set_ssh_host_enabled, upsert_ssh_host
from zenagent.subagent.policy import assemble_child_spec

@pytest.mark.asyncio
async def test_runtime_mounts_ssh_tools_only_when_hosts_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    rt = await prepare(RuntimeOptions(cwd=tmp_path, no_mcp=True))
    try:
        names = {t.name for t in rt.agent.tools}
        assert "ssh_exec" not in names
        assert "## SSH Hosts" not in rt.agent.system_prompt

        upsert_ssh_host(SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", description="App host", enabled=True))
        rt.refresh_ssh_hosts()
        names2 = {t.name for t in rt.agent.tools}
        assert {"ssh_exec", "ssh_transfer"} <= names2
        assert "lingqiai" in rt.agent.system_prompt

        set_ssh_host_enabled("lingqiai", False)
        rt.refresh_ssh_hosts()
        names3 = {t.name for t in rt.agent.tools}
        assert "ssh_exec" not in names3
    finally:
        await rt.close()

def test_subagent_receives_ssh_hosts_block_when_tools_present(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(id="xiguang", source="ssh_config", ssh_alias="xiguang", description="Worker", enabled=True))
    from zenagent.providers.catalog import load_catalog
    from zenagent.tools.ssh import build_ssh_tools
    model = next(iter(load_catalog().values())).models[0]
    spec = assemble_child_spec(model=model, base_tools=build_ssh_tools(), auto=True, cwd=tmp_path)
    assert any(t.name == "ssh_exec" for t in spec.child_tools)
    assert "xiguang" in spec.system_prompt
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ssh_runtime.py -v`  
Expected: FAIL。

- [ ] **Step 3: Wire SSH tools & prompt block into `skills_recompose.py`, `core.py`, and `subagent/policy.py`**

实现要点：
- 在 `skills_recompose.recompose()` 中调用 `enabled_ssh_hosts()`：非空时追加 `build_ssh_tools(cwd=runtime.cwd, max_output_bytes=runtime.limits.shell_max_output_bytes)` 并设置 `runtime._ssh_hosts_entries = format_ssh_hosts_entries(hosts)`；为空时置为空字符串。
- `Runtime._build_prompt()` 传入 `ssh_hosts_entries=getattr(self, "_ssh_hosts_entries", "")`。
- `Runtime.refresh_ssh_hosts()` 委托给 `skills_recompose.refresh_ssh_hosts(self)`。
- 在 `subagent/policy.py` 中，如果 `child_tools` 含有 `ssh_exec` 或 `ssh_transfer`，将 `render_block("ssh_hosts", entries=format_ssh_hosts_entries(enabled_ssh_hosts()))` 追加到子代理系统提示。

- [ ] **Step 4: Run test & prompt golden verification**

Run: `uv run pytest tests/test_ssh_runtime.py tests/test_prompts*.py -v && uv run mypy zenagent/app/runtime zenagent/subagent`  
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/runtime/skills_recompose.py zenagent/app/runtime/core.py zenagent/subagent/policy.py tests/test_ssh_runtime.py
git commit -m "feat(ssh): mount SSH tools dynamically in runtime and subagents"
```

---

### Task 7: CLI 管理命令 (`zenagent/cli/sshcmd.py` & `zenagent/cli/main.py`)

**Files:**
- Create: `zenagent/cli/sshcmd.py`
- Modify: `zenagent/cli/main.py`
- Test: `tests/test_cli_ssh.py`

**Interfaces:**
- Consumes: `zenagent.ssh.store`, `zenagent.ssh.config_parser`, `zenagent.ssh.runner` (`test_ssh_host`, `close_control_master`)
- Produces: `zenagent.cli.sshcmd.main(argv: list[str]) -> int`，挂载于 `zen ssh`

- [ ] **Step 1: Write failing tests in `tests/test_cli_ssh.py`**

```python
import json
from zenagent.cli.main import main as cli_main

def test_cli_ssh_import_list_enable_edit_remove(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    cfg = tmp_path / "config"
    cfg.write_text("Host lingqiai\n  HostName 1.2.3.4\n  User root\n", encoding="utf-8")

    assert cli_main(["ssh", "import", "--config", str(cfg)]) == 0
    assert cli_main(["ssh", "enable", "lingqiai"]) == 0
    assert cli_main(["ssh", "edit", "lingqiai", "--desc", "Prod API", "--cwd", "/srv/api", "--permission", "auto"]) == 0
    capsys.readouterr()

    assert cli_main(["ssh", "list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["hosts"]) == 1
    assert data["hosts"][0]["enabled"] is True
    assert data["hosts"][0]["description"] == "Prod API"
    assert data["hosts"][0]["permission"] == "auto"

    assert cli_main(["ssh", "disable", "lingqiai"]) == 0
    assert cli_main(["ssh", "remove", "lingqiai"]) == 0

def test_cli_ssh_add_and_test(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    assert cli_main(["ssh", "add", "devbox", "--host", "10.0.0.5", "--user", "dev", "--enable"]) == 0
    from zenagent.ssh.runner import SshTestResult
    async def fake_test(host):
        return SshTestResult(ok=True, latency_ms=42, message="ok")
    monkeypatch.setattr("zenagent.cli.sshcmd.test_ssh_host", fake_test)
    assert cli_main(["ssh", "test", "devbox"]) == 0
    assert "42" in capsys.readouterr().out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli_ssh.py -v`  
Expected: FAIL。

- [ ] **Step 3: Implement `zenagent/cli/sshcmd.py` and dispatch in `zenagent/cli/main.py`**

实现要点：
- 子命令：`list`（默认，支持 `--json`）、`import [--config PATH] [--enable]`、`add <id> --host ... [--user] [--port] [--identity] [--proxy-jump] [--cwd] [--desc] [--label] [--permission ask|auto] [--enable]`、`edit <id> [...]`、`enable <id>`、`disable <id>`、`remove <id>`、`test <id>`。
- `disable` 与 `remove` 调用 `asyncio.run(close_control_master(host))` 清理复用 socket。
- 在 `zenagent/cli/main.py` 的 `_dispatch_early_subcommand()` 中增加 `if head == "ssh":`。

- [ ] **Step 4: Run test & lint**

Run: `uv run pytest tests/test_cli_ssh.py -v && uv run mypy zenagent/cli/sshcmd.py && uv run ruff check zenagent/cli/sshcmd.py tests/test_cli_ssh.py`  
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/sshcmd.py zenagent/cli/main.py tests/test_cli_ssh.py
git commit -m "feat(ssh): add zen ssh CLI management subcommands"
```

---

### Task 8: RPC 协议、`SshOps` 与 Desktop「SSH 主机」设置页

**Files:**
- Create: `zenagent/cli/rpc/ops_ssh.py`
- Modify: `zenagent/cli/rpc/protocol/_views.py` & `zenagent/cli/rpc/protocol/__init__.py`
- Modify: `zenagent/cli/rpc/server.py`
- Regenerate: `desktop/src/rpc/wire.gen.ts`（via `uv run python scripts/gen_rpc_ts.py`）
- Modify: `desktop/src/rpc/client.ts`
- Modify: `desktop/src/i18n/messages.ts`
- Modify: `desktop/src/ui/pages/settingsNav.tsx`
- Modify: `desktop/src/ui/pages/SettingsPage.tsx`
- Create: `desktop/src/ui/pages/SshSettings.tsx`
- Create: `desktop/src/ui/pages/SshSettings.module.css`
- Test: `tests/test_rpc_ssh.py`
- Test: `desktop/src/ui/pages/SshSettings.test.tsx`

**Interfaces:**
- Consumes: `zenagent.ssh.*`, `Runtime.refresh_ssh_hosts`
- Produces:
  - RPC 请求 `{"type": "ssh", "op": "list" | "scan" | "import" | "save" | "toggle" | "remove" | "test", ...}`
  - Desktop `client.sshList()`, `client.sshScan()`, `client.sshImport(aliases?)`, `client.sshSave(host)`, `client.sshToggle(id, enabled)`, `client.sshRemove(id)`, `client.sshTest(id)`
  - Desktop Settings 导航项 `id: 'ssh'`（`group: 'resources'`）

- [ ] **Step 1: Write failing backend RPC test in `tests/test_rpc_ssh.py`**

测试通过 `RpcServer`（复用 `tests/test_rpc_skills.py` 或 `tests/test_rpc_*.py` 的测试脚手架）验证 `ssh` 的 `list` / `scan` / `import` / `save` / `toggle` / `remove` / `test` 7 个 op 的返回帧结构，以及 `toggle` / `save` 后会调用 `runtime.refresh_ssh_hosts()`。

- [ ] **Step 2: Run backend RPC test to verify it fails**

Run: `uv run pytest tests/test_rpc_ssh.py -v`  
Expected: FAIL。

- [ ] **Step 3: Implement RPC protocol types, `ops_ssh.py`, wire into `RpcServer`, and regenerate `wire.gen.ts`**

实现要点：
- 在 `zenagent/cli/rpc/protocol/_views.py` 注册 `SshHostRow`、`SshScanCandidate`、`SshRequest` 及对应响应结构，并导出至 `protocol/__init__.py`。
- 实现 `SshOps` mixin（`zenagent/cli/rpc/ops_ssh.py`）并混入 `RpcServer`（`server.py` 中派发 `kind == "ssh"`）。
- `save` / `toggle` / `remove` / `import` 变更存储后若 `self.runtime is not None`，调用 `self.runtime.refresh_ssh_hosts()`；`toggle(enabled=False)` 与 `remove` 调用 `await close_control_master(host)`。
- 运行 `uv run python scripts/gen_rpc_ts.py` 更新 `desktop/src/rpc/wire.gen.ts`。

- [ ] **Step 4: Verify backend RPC test & wire freshness**

Run: `uv run pytest tests/test_rpc_ssh.py -v && uv run python scripts/gen_rpc_ts.py --check`  
Expected: PASS。

- [ ] **Step 5: Implement Desktop RPC client methods, i18n keys, Settings nav/route, and `SshSettings.tsx`**

实现要点：
- 在 `desktop/src/rpc/client.ts` 添加 7 个 `ssh*` 方法。
- 在 `desktop/src/i18n/messages.ts` 同步添加中英文 `settings.ssh*` 键（确保通过 `python3 scripts/check_i18n.py`）。
- 在 `desktop/src/ui/pages/settingsNav.tsx` 的 `resources` 分组加入 `ssh` 导航项；在 `SettingsPage.tsx` 懒加载 `SshSettings`。
- `SshSettings.tsx` + `SshSettings.module.css` 遵循 `McpSettings.tsx` / `SkillSettings.tsx` 的设计 token 与布局：顶栏导入/添加按钮、缺失 `ssh` 或文件损坏时的 `NoticeBanner`、主机列表（开关、来源/权限徽章、备注/默认目录、测通内联结果、编辑/删除）、`~/.ssh/config` 勾选导入面板、新增/编辑表单。

- [ ] **Step 6: Write Desktop unit test in `desktop/src/ui/pages/SshSettings.test.tsx`**

覆盖：空状态展示导入 CTA、列表渲染与开关切换触发 `sshToggle`、点击测试连接展示延迟、点击导入扫描候选并确认导入。

- [ ] **Step 7: Run full verification gates (Python + Desktop)**

Run:
```bash
bash scripts/check.sh
bash scripts/check-desktop.sh
```
Expected: 全部 lint、mypy、shape budget、wire types freshness、pytest、desktop style guards、eslint、vitest、tsc & build 均 PASS。

- [ ] **Step 8: Commit**

```bash
git add zenagent/cli/rpc/ desktop/src/ tests/test_rpc_ssh.py
git commit -m "feat(ssh): add RPC endpoints and Desktop SSH hosts settings page"
```
