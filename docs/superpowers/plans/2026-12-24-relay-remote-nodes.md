# Relay 远程节点与隔离环境互通 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 Zen Agent 增加自托管出站 WebSocket 中继（`zen relay serve`）、远端节点代理（`zen node`）与控制端客户端，并把 Relay 节点统一接入现有 `ssh_exec`/`ssh_transfer`、权限审批、CLI 与 Desktop 设置页。

**Architecture:** 新增纯底层包 `zenagent/relay/`（协议、认证、中继服务端、节点代理、控制端客户端、本地护栏，与 `zenagent/ssh/` 同级，禁止导入 `app`/`cli`），`aiohttp` 只在函数内懒导入；把灾难命令判定从 `app/permissions.py` 抽到纯标准库包 `zenagent/command_guard/` 供两侧共用；扩展 `SshHost.kind` 为 `"ssh" | "relay"`，由 `zenagent/tools/ssh.py` 按 `kind` 分派到 OpenSSH 或 Relay 客户端，既有 `PermissionGate` 规则零改动覆盖。

**Tech Stack:** Python 3.11+（`asyncio`、`json`、`hmac`/`hashlib`、`base64`、`tarfile`、`secrets`）、可选依赖 `aiohttp>=3.9`（新 extra `relay`，测试环境已随 `[bot]` 安装）、pytest + `aiohttp.test_utils.TestServer`、ruff、mypy ratchet、React + TypeScript + Vitest/node:test、`scripts/check.sh`、`scripts/check-desktop.sh`。

**Spec:** `docs/superpowers/specs/2026-12-24-relay-remote-nodes-design.md`

## Global Constraints

- 在 `pyproject.toml` 新增 `relay = ["aiohttp>=3.9"]`；内核默认依赖仍只有 `httpx`，不得把 `aiohttp` 引入顶层 import 路径（`zenagent/relay/**` 只能在函数内导入 `aiohttp`）。
- 分层铁律：`zenagent/relay/` 与 `zenagent/command_guard/` 禁止导入 `zenagent.app`、`zenagent.bot`、`zenagent.cli`、`zenagent.agent`、`zenagent.subagent`、`zenagent.swarm`；`zenagent.relay` 只可向下依赖 `zenagent.ssh.store`、`zenagent.project`、`zenagent.settings`、`zenagent.command_guard`、标准库。
- 帧上限 `MAX_FRAME_BYTES = 256 * 1024` 字节（编码后 UTF-8 JSON），文件分片原始大小 `CHUNK_BYTES = 128 * 1024` 字节（base64 后约 174 KiB，仍在帧上限内），单次传输默认上限 `MAX_TRANSFER_BYTES = 100 * 1024 * 1024` 字节。
- 心跳与超时运行期判定统一用墙上时钟 `time.time()`（不用 `time.monotonic()`）；协议常量：心跳间隔 20s、心跳超时 60s、服务端巡检间隔 10s、pending 超时 300s、全服 pending 上限 256、单客户端 pending 上限 64。
- 凭据永不落 `ssh.json`：`admin_secret`/`node_token`/`client_token` 不写入 `ssh.json`、不出现在工具输出、系统提示、日志、CLI `list --json` 或 RPC 返回行中；Mac 端只存 `relay_token_env` 环境变量名，token 值走 `zenagent.settings.set_api_key`（`0600`）或环境变量。
- 配置文件：`~/.zenagent/ssh.json`、`~/.zenagent/relay-secret`、`~/.zenagent/node.json`、`~/.zenagent/node.state.json` 一律同目录临时文件 + `os.replace()` 原子写入，目录 `0700`、文件 `0600`；支持 `ZENAGENT_SSH_CONFIG_PATH`、`ZENAGENT_RELAY_SECRET_PATH`、`ZENAGENT_NODE_CONFIG_PATH`、`ZENAGENT_NODE_STATE_PATH`、`ZENAGENT_SETTINGS_PATH` 覆盖。
- 未启用任何主机/节点时，`ALL_TOOLS` 与默认系统提示渲染结果保持不变（`tests/test_prompt_goldens_capture.py` 必须通过）；SSH 主机条目的 `format_ssh_hosts_entries` 输出保持逐字节不变。
- 所有新增 Python 模块必须通过 `uv run ruff check .`、`uv run mypy zenagent`（禁止向 `pyproject.toml` 的 `ignore_errors` 添加新模块）与 `python3 scripts/check_shape.py`（函数 `cx <= 30`，超阈条目只许降不许涨）；RPC 协议改动后必须运行 `uv run python scripts/gen_rpc_ts.py` 并让 `--check` 通过。
- 依赖 `/bin/sh`、POSIX 权限位或信号的 Python 测试用 `@pytest.mark.skipif(sys.platform == "win32", reason=...)` 标注；其余测试必须跨平台离线通过。
- Desktop 文案同时加入 `desktop/src/i18n/messages-settings.ts` 的 zh 与 en 两份字典，通过 `bash scripts/check-desktop.sh`（7 项 style guards + eslint `--max-warnings=0` + 单测 + `tsc`/vite build）。

## Review Focus

- **恶意/超大帧与连接异常**：对端发来二进制帧、超 256 KiB 帧、坏 JSON、重复 `req_id` 或超过 pending 上限时，中继必须返回明确错误并回收 pending，不得崩溃或内存泄漏（Task 4 测试钉死）。
- **路径穿越与符号链接逃逸**：节点启用 `--workspace-only` 时，`../`、绝对路径、工作区内指向外部的软链、`exec_req.cwd`，以及 `tar` 包中的 `/abs`、`..`、symlink/hardlink 成员都必须被拒绝且不在目标外落任何文件（Task 5/7/9 测试钉死）。
- **半途断连/取消的孤儿**：客户端中途断开上传或 `abort`、节点替换/重连、取消执行时，必须终止子进程、删除临时文件、不留半截目标文件、pending 被清理（Task 6/7/9 测试钉死）。
- **时钟边界与顶号竞态**：心跳用 `time.time()`；旧节点被 `replace=1` 踢下线后其清理逻辑不得从路由表删掉新连接；`replace=0` 必须以 WS close code `4009` 拒绝（Task 4/6 测试钉死）。
- **凭据不泄漏**：`ssh.json`、`ssh list --json`、RPC list/save 响应文本中不得出现明文 token；非法 `relay_token_env` 名被拒绝；`save` 传入 `relay_token` 时只进 settings 密钥槽（Task 3/11/12 测试钉死）。

---

## File Structure

| 文件 | 职责 |
|---|---|
| `zenagent/command_guard/__init__.py` | 导出 shell 解析与灾难命令判定 |
| `zenagent/command_guard/shell_parse.py` | 从 `app/shell_parse.py` 原样迁入的纯标准库 shell 分词器 |
| `zenagent/command_guard/catastrophic.py` | 从 `app/permissions.py` 迁入的 `dangerous_command_reason` 及私有常量/辅助函数 |
| `zenagent/app/shell_parse.py` | 兼容 shim，仅 `from zenagent.command_guard.shell_parse import ...` |
| `zenagent/app/permissions.py` | 删除迁出的实现，改为从 `command_guard.catastrophic` 导入（保持 `__all__`） |
| `zenagent/relay/__init__.py` | 包 docstring（无 eager import） |
| `zenagent/relay/deps.py` | `require_aiohttp()` 懒导入与缺失安装提示 |
| `zenagent/relay/protocol.py` | 帧常量/编解码校验、异常层级、URL 规范化、输出截断 |
| `zenagent/relay/auth.py` | admin secret 读写、HMAC token 签发/校验、一次性 enroll 码内存存储 |
| `zenagent/relay/guard.py` | 节点本地护栏：灾难命令包装、workspace 路径约束、tar 安全校验/打包/解包、目录原子替换 |
| `zenagent/relay/server.py` | `RelayState`、`create_relay_app()`、`run_relay_server()`、HTTP/WS 端点与转发 |
| `zenagent/relay/node.py` | `NodeConfig`/状态文件、`RelayNode` 连接/心跳/退避/exec/cancel/upload/download |
| `zenagent/relay/client.py` | `SshHost(kind="relay")` 客户端：token 解析、enroll HTTP 辅助、exec/transfer/test |
| `zenagent/ssh/store.py` | 扩展 `SshHost`（`kind` 与 `relay_*` 字段）及校验 |
| `zenagent/tools/ssh.py` | 按 `host.kind` 分派执行/传输；提示元数据追加 `via: relay` |
| `zenagent/cli/relaycmd.py` | `zen relay serve/enroll-code/client-token/nodes/service-unit` |
| `zenagent/cli/nodecmd.py` | `zen node enroll/start/status/service-unit` |
| `zenagent/cli/sshcmd.py` / `zenagent/cli/main.py` | `zen ssh add-relay`、`zen ssh set-token`、relay 主机展示与测通分派；挂载 `relay`/`node` 子命令 |
| `zenagent/cli/rpc/protocol/_views.py` / `_chat.py` | `SshHostRow`/`RelayNodeRow`、`SshSaveRequest.relay_token`、`SshRelayNodesRequest` |
| `zenagent/cli/rpc/ops_ssh.py` | payload 解析、token 写 settings、test/toggle/remove 按 kind 分派、`relay_nodes` 查询 |
| `desktop/src/rpc/wire.gen.ts` | 由 `scripts/gen_rpc_ts.py` 重新生成 |
| `desktop/src/ui/pages/sshForm.ts` | 可单测的表单草稿/保存载荷/摘要/测试错误文案映射纯函数 |
| `desktop/src/ui/pages/SshSettings.tsx` | 类型切换、Relay 字段、在线节点拉取选择、Relay 徽章与摘要、分类型测通报错 |
| `desktop/src/i18n/messages-settings.ts` | 新增 zh/en 文案键 |
| `tests/test_command_guard.py` / `tests/test_relay_*.py` / `tests/relay_harness.py` | 新增单测与离线端到端夹具 |
| `tests/test_layering.py` / `tests/test_ssh_*.py` / `tests/test_cli_ssh.py` / `tests/test_rpc_ssh.py` / `desktop/tests/sshForm.test.ts` | 扩展既有门禁 |

---

### Task 1: 抽取共享灾难命令护栏与 relay extra

**Files:**
- Modify: `pyproject.toml`
- Create: `zenagent/command_guard/__init__.py`, `zenagent/command_guard/shell_parse.py`, `zenagent/command_guard/catastrophic.py`
- Modify: `zenagent/app/shell_parse.py`, `zenagent/app/permissions.py`, `zenagent/app/safety.py`
- Test: `tests/test_command_guard.py`, `tests/test_layering.py`

**Interfaces:**
- Consumes: `zenagent/app/shell_parse.py` 现有全部代码；`zenagent/app/permissions.py:297-355` 的 `_dangerous_rm`/`dangerous_command_reason`/`_CATASTROPHIC_TARGETS`/`_DISRUPTIVE_COMMANDS`/`_normalize_rm_target`。
- Produces: `zenagent.command_guard.shell_parse`（`ParsedCommand`、`RmAnalysis`、`analyze_rm`、`parse_shell_commands`）；`zenagent.command_guard.catastrophic.dangerous_command_reason(command: str) -> str | None`；`zenagent.command_guard.__init__` 同时 re-export 以上五个名字。

- [ ] **Step 1: Write failing test `tests/test_command_guard.py`**

```python
import subprocess, sys
from zenagent.command_guard.catastrophic import dangerous_command_reason
from zenagent.command_guard.shell_parse import parse_shell_commands

def test_catastrophic_rules_match_examples():
    assert dangerous_command_reason("rm -rf /") is not None
    assert dangerous_command_reason("sudo mkfs.ext4 /dev/sda1") is not None
    assert dangerous_command_reason("dd if=/dev/zero of=/dev/sda") is not None
    assert dangerous_command_reason("shutdown -h now") is not None
    assert dangerous_command_reason("chmod -R 777 /") is not None
    assert dangerous_command_reason("echo 'rm -rf /'") is None
    assert dangerous_command_reason("docker ps") is None

def test_command_guard_is_importable_without_app():
    probe = subprocess.run(
        [sys.executable, "-c",
         "import sys; import zenagent.command_guard.catastrophic; "
         "assert 'zenagent.app' not in sys.modules"],
        capture_output=True, text=True, check=False,
    )
    assert probe.returncode == 0, probe.stderr
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_command_guard.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'zenagent.command_guard'`).

- [ ] **Step 3: Implement extraction**

- `pyproject.toml` 的 `[project.optional-dependencies]` 新增：
  ```toml
  relay = [
      "aiohttp>=3.9",
  ]
  ```
- 把 `zenagent/app/shell_parse.py` 整文件内容移到 `zenagent/command_guard/shell_parse.py`（`__all__` 不变）；`zenagent/app/shell_parse.py` 只保留 docstring 与 `from zenagent.command_guard.shell_parse import RmAnalysis, ParsedCommand, analyze_rm, parse_shell_commands` + 同样的 `__all__`。
- 在 `zenagent/command_guard/catastrophic.py` 放迁出的常量和函数：`from zenagent.command_guard.shell_parse import analyze_rm, parse_shell_commands`，公开 `dangerous_command_reason(command: str) -> str | None`；`__all__ = ["dangerous_command_reason"]`。
- `zenagent/command_guard/__init__.py` re-export 上述五个名字并定义 `__all__`。
- `zenagent/app/permissions.py` 删除迁出的定义，改 `from zenagent.command_guard.catastrophic import dangerous_command_reason`（保留 `__all__` 中的名字）；`zenagent/app/safety.py` 改为从 `zenagent.command_guard.shell_parse` 导入。

- [ ] **Step 4: Add layering gate in `tests/test_layering.py`**

```python
def test_command_guard_is_leaf():
    guard_dir = APP_DIR.parent / "command_guard"
    for path in sorted(guard_dir.glob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(m for m in mods if m.startswith(
            ("zenagent.app", "zenagent.bot", "zenagent.cli", "zenagent.agent")))
        assert not bad, f"{path.name} imports {bad}"
```

- [ ] **Step 5: Run tests & lint**

Run: `uv run pytest tests/test_command_guard.py tests/test_shell_parse.py tests/test_ssh_permissions.py -v && uv run ruff check zenagent/command_guard zenagent/app/shell_parse.py zenagent/app/permissions.py && uv run mypy zenagent/command_guard`
Expected: PASS。

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml zenagent/command_guard zenagent/app/shell_parse.py zenagent/app/permissions.py zenagent/app/safety.py tests/test_command_guard.py tests/test_layering.py
git commit -m "refactor: extract shared catastrophic command guard"
```

---

### Task 2: Relay 协议、认证与懒依赖

**Files:**
- Create: `zenagent/relay/__init__.py`, `zenagent/relay/deps.py`, `zenagent/relay/protocol.py`, `zenagent/relay/auth.py`
- Test: `tests/test_relay_protocol.py`, `tests/test_layering.py`

**Interfaces:**
- Produces（`zenagent.relay.protocol`）：
  - 常量：`PROTOCOL_VERSION = "zen-relay.v1"`、`MAX_FRAME_BYTES = 262144`、`CHUNK_BYTES = 131072`、`MAX_TRANSFER_BYTES = 104857600`、`MAX_OUTPUT_BYTES_HARD = 65536`、`DEFAULT_HEARTBEAT_INTERVAL_S = 20.0`、`DEFAULT_HEARTBEAT_TIMEOUT_S = 60.0`、`DEFAULT_PENDING_TTL_S = 300.0`、`DEFAULT_MAX_PENDING = 256`、`DEFAULT_MAX_PENDING_PER_CLIENT = 64`、`NODE_ID_RE`（`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`）
  - 帧集合：`CLIENT_REQUEST_FRAMES = frozenset({"exec_req", "upload_start", "download_req", "probe_req"})`、`TERMINAL_FRAMES = frozenset({"exec_res", "transfer_res", "probe_res", "error"})`
  - 异常：`RelayError(RuntimeError)` 及子类 `RelayAuthError`、`RelayUnreachableError`、`RelayNodeOfflineError`、`RelayTimeoutError`、`RelayConfigError`、`RelayDependencyError`；`FrameError(ValueError)`（`__init__(self, code: str, message: str)`，属性 `code`、`message`）
  - `encode_frame(frame: dict[str, Any]) -> str`、`decode_frame(raw: str | bytes) -> dict[str, Any]`、`error_frame(req_id: str | None, code: str, message: str) -> dict[str, Any]`
  - `truncate_output(data: bytes, max_bytes: int) -> tuple[str, bool]`（与 `ssh.runner._truncate_text` 同格式：超限时文本 + `"\n[... output truncated ({len(data)} bytes) ...]"`）
  - `http_base_url(relay_url: str) -> str`、`ws_base_url(relay_url: str) -> str`（仅接受 scheme `ws/wss/http/https`、非空 netloc、path 为空或 `/`、无 query/fragment，去尾部 `/`；`ws→http`、`wss→https`，反向亦然；非法抛 `ValueError`）
- Produces（`zenagent.relay.deps`）：`require_aiohttp() -> Any`（`ImportError` 抛 `RelayDependencyError("Relay support requires aiohttp; install with: pip install 'zenagent-py[relay]'")`）。
- Produces（`zenagent.relay.auth`）：`relay_secret_path() -> Path`、`ensure_admin_secret(path: Path | None = None) -> tuple[str, str]`（source ∈ `"env" | "file" | "generated"`，secret 长度必须 ≥ 32）、`read_admin_secret(path: Path | None = None) -> str`、`sign_token(secret: str, payload: dict[str, Any]) -> str`、`verify_token(secret: str, token: str) -> dict[str, Any] | None`、`sign_node_token(secret: str, node_id: str) -> str`、`sign_client_token(secret: str) -> str`、`EnrollCodeStore`（`create(node_id, ttl_s=600, *, now=None) -> tuple[str, float]`、`redeem(node_id, code, *, now=None) -> bool`、`purge_expired(*, now=None) -> int`）。

- [ ] **Step 1: Write failing tests `tests/test_relay_protocol.py`**

```python
import sys
import pytest
from zenagent.relay.protocol import (
    MAX_FRAME_BYTES, FrameError, decode_frame, encode_frame,
    http_base_url, ws_base_url, truncate_output,
)
from zenagent.relay.auth import (
    EnrollCodeStore, sign_client_token, sign_node_token, verify_token,
)
from zenagent.relay.deps import require_aiohttp
from zenagent.relay.protocol import RelayDependencyError

SECRET = "s" * 32

def test_frames_roundtrip_and_limits():
    assert decode_frame(encode_frame({"type": "ping", "ts": 1.0}))["type"] == "ping"
    with pytest.raises(FrameError) as big:
        encode_frame({"type": "file_chunk", "data_b64": "x" * MAX_FRAME_BYTES})
    assert big.value.code == "frame_too_large"
    with pytest.raises(FrameError) as bad:
        decode_frame("not json")
    assert bad.value.code == "bad_request"

def test_tokens_sign_verify_and_tamper():
    node = sign_node_token(SECRET, "test-env")
    payload = verify_token(SECRET, node)
    assert payload is not None
    assert payload["sub"] == "node" and payload["node_id"] == "test-env" and payload["v"] == 1
    assert verify_token(SECRET, node + "x") is None
    assert verify_token("o" * 32, node) is None
    assert verify_token(SECRET, sign_client_token(SECRET))["sub"] == "client"

def test_enroll_store_one_time_expiry_and_node_mismatch():
    store = EnrollCodeStore()
    code, expires = store.create("test-env", 600, now=100.0)
    assert code.startswith("zen_enroll_") and expires == 700.0
    assert store.redeem("other", code, now=101.0) is False
    assert store.redeem("test-env", code, now=101.0) is True
    assert store.redeem("test-env", code, now=101.0) is False
    code2, _ = store.create("x", 1, now=100.0)
    assert store.redeem("x", code2, now=102.0) is False
    store.create("y", 1, now=200.0)
    assert store.purge_expired(now=300.0) == 1

def test_url_normalization_and_truncation():
    assert http_base_url("wss://relay.example.com/") == "https://relay.example.com"
    assert ws_base_url("https://relay.example.com") == "wss://relay.example.com"
    text, cut = truncate_output(b"x" * 10, 5)
    assert cut is True and text.startswith("xxxxx\n[... output truncated (10 bytes) ...]")
    with pytest.raises(ValueError):
        http_base_url("ftp://relay.example.com")

def test_missing_aiohttp_message(monkeypatch):
    monkeypatch.setitem(sys.modules, "aiohttp", None)
    with pytest.raises(RelayDependencyError) as err:
        require_aiohttp()
    assert "zenagent-py[relay]" in str(err.value)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_relay_protocol.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'zenagent.relay'`).

- [ ] **Step 3: Implement `deps.py`, `protocol.py`, `auth.py`, `__init__.py`**

实现要点：
- token 格式 `{b64url(payload_json_utf8)}.{b64url(hmac_sha256(secret_utf8, payload_b64_bytes))}`，比较用 `hmac.compare_digest`；`verify_token` 校验 `v == 1`、`sub in ("node", "client")`、`sub == "node"` 时 `node_id` 为非空 str；任何解析/格式错误返回 `None`。
- payload：node `{"sub": "node", "node_id": node_id, "iat": time.time(), "v": 1}`；client `{"sub": "client", "iat": time.time(), "v": 1}`。
- `ensure_admin_secret`：先看 `ZEN_RELAY_SECRET`（长度 <32 抛 `ValueError`，source `"env"`）；否则读文件（存在则校验长度，source `"file"`）；否则生成 `secrets.token_urlsafe(32)` 写文件（`0600`，父目录 `0700`，原子写，source `"generated"`）。`path` 缺省为 `relay_secret_path()`。
- `EnrollCodeStore` 内存存 `{sha256_hex(code): (node_id, expires_at)}`；`create` 生成 `"zen_enroll_" + secrets.token_urlsafe(24)`；`redeem` 先用 `now = time.time()`，条目不存在返回 False，`node_id` 不匹配返回 False 且不消费，过期则 pop 并返回 False，有效则 pop 返回 True。
- `zenagent/relay/__init__.py` 只放 docstring，不 import 任何子模块。

- [ ] **Step 4: Add relay layering tests in `tests/test_layering.py`**

```python
def test_relay_never_imports_upward():
    from zenagent.relay import __file__ as relay_init
    relay_dir = Path(relay_init).parent
    for path in sorted(relay_dir.glob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(m for m in mods if m.startswith(
            ("zenagent.app", "zenagent.bot", "zenagent.cli", "zenagent.agent",
             "zenagent.subagent", "zenagent.swarm")))
        assert not bad, f"{path.name} imports {bad}"

def test_relay_import_does_not_load_aiohttp():
    result = _import_probe(
        "import sys, zenagent.relay.protocol, zenagent.relay.auth, zenagent.relay.deps;"
        "assert 'aiohttp' not in sys.modules"
    )
    assert result.returncode == 0, result.stderr
```

- [ ] **Step 5: Run tests & lint**

Run: `uv run pytest tests/test_relay_protocol.py tests/test_layering.py -v && uv run ruff check zenagent/relay && uv run mypy zenagent/relay`
Expected: PASS。

- [ ] **Step 6: Commit**

```bash
git add zenagent/relay tests/test_relay_protocol.py tests/test_layering.py
git commit -m "feat(relay): protocol, token auth, enroll codes"
```

---

### Task 3: 扩展 `SshHost` 支持 `kind="relay"`

**Files:**
- Modify: `zenagent/ssh/store.py`
- Test: `tests/test_ssh_store.py`

**Interfaces:**
- Produces：`SshHost` 末尾新增字段 `relay_url: str | None = None`、`relay_node_id: str | None = None`、`relay_token_env: str | None = None`；`kind: Literal["ssh", "relay"] = "ssh"`。
- 校验规则（`validate_ssh_host`）：
  - `kind == "ssh"`：保持现有规则，且三个 `relay_*` 必须全为 `None`（否则 `ValueError`）。
  - `kind == "relay"`：`source` 必须为 `"manual"`；`ssh_alias`、`hostname`、`user`、`port`、`identity_file`、`proxy_jump` 必须为 `None`；`relay_url` 必填且满足 Task 2 同款 URL 规则（scheme `ws/wss/http/https`，非空 netloc，path 空或 `/`，无 query/fragment，去尾 `/`，禁止控制字符/空白）；`relay_node_id` 必填并匹配 `_HOST_ID_RE`；`relay_token_env` 可选，匹配 `^[A-Za-z_][A-Za-z0-9_]{0,127}$`（空白视为 `None`）。`default_cwd`/`description`/`label`/`enabled`/`permission`/`connect_timeout_s` 照常校验。
  - `_host_from_dict` 读取 `relay_url`/`relay_node_id`/`relay_token_env`（缺失为 `None`），旧文件无 `kind` 仍解析为 `"ssh"`。

- [ ] **Step 1: Add tests in `tests/test_ssh_store.py`**

```python
def test_relay_host_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(
        id="test-env", kind="relay", source="manual",
        relay_url="wss://relay.example.com/", relay_node_id="test-env",
        relay_token_env="ZEN_RELAY_TEST", description="CI box", enabled=True,
    ))
    raw_text = (tmp_path / "ssh.json").read_text(encoding="utf-8")
    assert "Bearer" not in raw_text
    assert "relay_token_env" in raw_text
    host = load_ssh_store().hosts[0]
    assert host.kind == "relay"
    assert host.relay_url == "wss://relay.example.com"
    assert host.relay_node_id == "test-env"
    assert host.relay_token_env == "ZEN_RELAY_TEST"

def test_relay_validation_rejects_bad_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    bad = [
        SshHost(id="r1", kind="relay", source="manual", relay_node_id="n"),  # url missing
        SshHost(id="r2", kind="relay", source="manual", relay_url="ftp://x", relay_node_id="n"),
        SshHost(id="r3", kind="relay", source="manual", relay_url="wss://x", relay_node_id="-bad"),
        SshHost(id="r4", kind="relay", source="manual", relay_url="wss://x", relay_node_id="n",
                hostname="1.2.3.4"),
        SshHost(id="r5", kind="relay", source="manual", relay_url="wss://x", relay_node_id="n",
                relay_token_env="bad name"),
        SshHost(id="r6", source="manual", hostname="1.2.3.4", relay_url="wss://x"),
    ]
    for host in bad:
        with pytest.raises(ValueError):
            upsert_ssh_host(host)

def test_legacy_ssh_json_without_kind_still_loads(tmp_path, monkeypatch):
    path = tmp_path / "ssh.json"
    path.write_text('{"version":1,"hosts":[{"id":"old","source":"manual","hostname":"1.2.3.4"}]}')
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(path))
    host = load_ssh_store().hosts[0]
    assert host.kind == "ssh" and host.relay_url is None
```


- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ssh_store.py -v`
Expected: FAIL（`relay_url` 字段不存在 / 校验拒绝 `kind="relay"`）。

- [ ] **Step 3: Implement store changes**

- 注意 `asdict(host)` 会把 `relay_*` 字段序列化到 JSON 与 RPC 行（值仅为 URL/节点 ID/环境变量名，无明文 token）。
- `SshHost` 新字段放 dataclass 末尾，避免破坏按位置构造的旧调用。

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_ssh_store.py tests/test_ssh_config_parser.py -v && uv run ruff check zenagent/ssh/store.py && uv run mypy zenagent/ssh/store.py`
Expected: PASS（既有测试全绿）。

- [ ] **Step 5: Commit**

```bash
git add zenagent/ssh/store.py tests/test_ssh_store.py
git commit -m "feat(ssh): support relay kind in host store"
```

---

### Task 4: 中继服务端 `zenagent/relay/server.py`

**Files:**
- Create: `zenagent/relay/server.py`, `tests/relay_harness.py`
- Test: `tests/test_relay_server.py`

**Interfaces:**
- Produces：
  - `@dataclass class PendingReq: client_ws: Any; node_id: str; created_at: float`
  - `@dataclass class NodeConn: ws: Any; node_id: str; last_seen_wall: float; connected_at: float; version: str = ""`
  - `class RelayState`：
    - `__init__(self, secret: str, *, heartbeat_timeout_s: float = DEFAULT_HEARTBEAT_TIMEOUT_S, pending_ttl_s: float = DEFAULT_PENDING_TTL_S, max_pending: int = DEFAULT_MAX_PENDING, max_pending_per_client: int = DEFAULT_MAX_PENDING_PER_CLIENT)`
    - 属性 `secret: str`、`enroll: EnrollCodeStore`、`nodes: dict[str, NodeConn]`、`pending: dict[str, PendingReq]`
    - `list_nodes(self) -> list[dict[str, Any]]`（每行 `{"node_id", "last_seen_wall", "connected_at", "version"}`，按 `node_id` 排序）
    - `async def cleanup_once(self, *, now: float | None = None) -> int`：清理过期 enroll 码、超 TTL pending（向该 client 发 `error_frame(req_id, "bad_request", "request timed out")` 后删除）、心跳超时节点（`await ws.close(code=4000, message=b"heartbeat timeout")`、删除节点、向该节点全部 pending 发 `node_offline` 错误并删除）；返回清理数量。
  - `def create_relay_app(secret: str, *, state: RelayState | None = None, cleanup_interval_s: float = 10.0, heartbeat_timeout_s: float = DEFAULT_HEARTBEAT_TIMEOUT_S, pending_ttl_s: float = DEFAULT_PENDING_TTL_S, max_pending: int = DEFAULT_MAX_PENDING) -> Any`（返回 `aiohttp.web.Application`，`app["relay_state"] = state`，`on_startup` 启动 `cleanup_loop`，`on_cleanup` 取消并关闭所有 ws）。
  - `async def run_relay_server(host: str, port: int, secret: str, *, cleanup_interval_s: float = 10.0) -> None`（`web.run_app`/AppRunner+TCPSite 常驻，供 CLI 用）。
- 端点行为（全部 JSON 响应带 `ok` 布尔）：
  - `GET /healthz` → `200 {"ok": true, "protocol": PROTOCOL_VERSION}`。
  - `POST /api/enroll/create`：要求 `Authorization: Bearer <admin_secret>`（`hmac.compare_digest`，否则 401）；body `{"node_id": str, "ttl_s": int=600}`，校验 `NODE_ID_RE` 与 `1 <= ttl_s <= 86400`（否则 400）；返回 `200 {"ok": true, "code": ..., "node_id": ..., "expires_at": ...}`。
  - `POST /api/enroll/redeem`：body `{"node_id", "code"}`；成功 `200 {"ok": true, "node_id": ..., "node_token": sign_node_token(...)}`；失败 `403 {"ok": false, "error": "invalid_or_expired_code"}`。
  - `GET /api/nodes`：Bearer 为 admin secret 或 `verify_token` 的 `client` token，否则 401；返回 `200 {"ok": true, "nodes": state.list_nodes()}`。
  - `GET /ws/node?node_id=<id>&replace=1`：先鉴权（Bearer `verify_token` 为 `node` 且 `payload["node_id"] == query node_id`，否则 HTTP 401）；再 `WebSocketResponse()` `prepare`。若 `node_id` 已在线：`replace == "0"` → 发 `await ws.close(code=4009, message=b"node_id in use")` 后返回；否则（默认 `"1"`）对旧连接 `await old.ws.close(code=4001, message=b"replaced")` 并替换路由表。读循环：每条消息前检查字节数超 `MAX_FRAME_BYTES` → 发 `error_frame(req_id, "frame_too_large", ...)` 后 `close(code=1009)`；`decode_frame` 失败 → 发 `bad_request` 错误并关闭；每帧刷新 `conn.last_seen_wall = time.time()`；`ping` 帧直接回 `{"type": "pong", "ts": frame.get("ts"), "server_ts": time.time()}`；带 `req_id` 的其余帧查 `state.pending` 转发给对应 client（`client_ws.send_str(raw_text)`），找不到则丢弃；无 `req_id` 的未知帧回 `bad_request`。退出循环/异常时：仅当 `state.nodes.get(node_id) is conn` 才删除映射，并把该节点所有 pending 的 client 收到 `node_offline` 错误后删除。记录连接时 `version` 取握手 Header `X-Zen-Node-Version`（缺省空串）。
  - `GET /ws/client`：Bearer 为 admin secret 或 `verify_token` 的 `client` token，否则 401。读循环：解码帧（超限/坏帧同上返回错误并关闭）；客户端帧必须含非空 `node_id` 与 `req_id`：
    - `exec_req`/`upload_start`/`download_req`/`probe_req`：若 `req_id` 已存在 → 回 `error_frame(req_id, "bad_request", "duplicate req_id")`；若该连接 pending 数 ≥ `max_pending_per_client` 或全服 ≥ `max_pending` → 回 `bad_request` "too many pending requests"；目标节点离线 → 回 `error_frame(req_id, "node_offline", f"node {node_id!r} is offline")`；否则登记 `PendingReq(ws, node_id, time.time())` 并转发给节点。
    - `file_chunk`：必须已有同连接、同 `node_id` 的 pending，否则回 `bad_request`；转发给节点。
    - `cancel`：若节点在线直接转发（不登记 pending）。
    - 其他 `type` → 回 `bad_request`。
    - 连接断开：删除该 client 拥有的全部 pending（不发节点消息）。
  - 节点转发容错：转发时节点 ws 已关闭/抛异常 → 按 `node_offline` 回复并清理 pending。
- `tests/relay_harness.py` 提供：

```python
from contextlib import asynccontextmanager
from aiohttp.test_utils import TestServer
from zenagent.relay.server import create_relay_app

SECRET = "s" * 32

@asynccontextmanager
async def relay_server(secret: str = SECRET, **kwargs):
    app = create_relay_app(secret, **kwargs)
    server = TestServer(app)
    await server.start_server()
    try:
        base = f"http://127.0.0.1:{server.port}"
        ws_base = f"ws://127.0.0.1:{server.port}"
        yield base, ws_base, app["relay_state"]
    finally:
        await server.close()
```

- [ ] **Step 1: Write failing tests `tests/test_relay_server.py`**（覆盖：healthz；enroll create 401/400/200；redeem 成功与重复/错 node_id/过期返回 403；nodes 需鉴权且返回不含 token；WS 鉴权 401；`replace=1` 旧连接收 4001、新连接可用；`replace=0` 收 4009；client→node 转发 exec_req 与 node→client exec_res；node 离线立即返回 `node_offline`；节点中途断开使 pending client 收 `node_offline`；重复 req_id 与超 pending 上限返回 `bad_request`；超 256 KiB 帧与坏 JSON 返回错误并关闭；二进制 WS 帧被拒；`cleanup_once(now=...)` 清理过期 enroll/pending/心跳超时节点；旧连接被替换后其清理不删除新连接）。关键片段：

```python
@pytest.mark.asyncio
async def test_replace_and_offline_routing():
    async with relay_server() as (base, ws_base, state):
        ...  # 用 aiohttp.ClientSession 调 /api/enroll/create + /redeem 拿 token
        old = await session.ws_connect(f"{ws_base}/ws/node?node_id=test-env&replace=1", headers=...)
        new = await session.ws_connect(f"{ws_base}/ws/node?node_id=test-env&replace=1", headers=...)
        old_msg = await old.receive()
        assert old_msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED) and old.close_code == 4001
        client = await session.ws_connect(f"{ws_base}/ws/client", headers={"Authorization": f"Bearer {SECRET}"})
        await client.send_str(json.dumps({
            "type": "exec_req", "req_id": "r1", "node_id": "test-env",
            "command": "echo hi", "cwd": None, "timeout_s": 60, "max_output_bytes": 1024,
        }))
        fwd = json.loads((await new.receive()).data)
        assert fwd["req_id"] == "r1"
        await new.send_str(json.dumps({"type": "exec_res", "req_id": "r1", "exit_code": 0,
                                       "stdout": "hi\n", "stderr": "", "duration_ms": 1,
                                       "truncated": False, "timed_out": False, "aborted": False}))
        res = json.loads((await client.receive()).data)
        assert res["type"] == "exec_res" and res["stdout"] == "hi\n"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_relay_server.py -v`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: Implement `server.py` and `relay_harness.py`**

实现要点：
- 所有 handler 在函数内 `aiohttp = require_aiohttp()`；模块顶层不 import aiohttp（可用 `TYPE_CHECKING` + `Any` 标注）。
- 用小函数拆分鉴权/帧校验以保持 `cx <= 30`；`RelayState.cleanup_once` 用 `time.time()` 作默认 `now`。
- 转发节点回包时按 `TERMINAL_FRAMES` 自动 `pending.pop(req_id, None)`；`file_chunk` 保留 pending。
- 替换节点时先 `state.nodes[node_id] = new_conn` 再关闭旧 ws，旧 handler finally 里的身份比较确保不会误删新连接。

- [ ] **Step 4: Run tests & lint**

Run: `uv run pytest tests/test_relay_server.py -v && uv run ruff check zenagent/relay/server.py tests/relay_harness.py && uv run mypy zenagent/relay/server.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/relay/server.py tests/relay_harness.py tests/test_relay_server.py
git commit -m "feat(relay): stateless relay server and ws routing"
```

---

### Task 5: 节点本地护栏 `zenagent/relay/guard.py`

**Files:**
- Create: `zenagent/relay/guard.py`
- Test: `tests/test_relay_guard.py`

**Interfaces:**
- Produces：
  - `class WorkspaceViolation(ValueError)`
  - `catastrophic_command_reason(command: str) -> str | None`（包装 `zenagent.command_guard.catastrophic.dangerous_command_reason`）
  - `resolve_in_workspace(root: Path, raw_path: str, *, base: Path) -> Path`：`expanduser()`；非绝对路径相对 `base` 拼接；`resolve()` 后必须 `is_relative_to(root.resolve())`，否则抛 `WorkspaceViolation`。
  - `validate_tar_member(member: tarfile.TarInfo) -> None`：拒绝含 NUL、绝对路径（`/` 或盘符）、任一路径段为 `..`、`issym()/islnk()/ischr()/isblk()/isfifo()/isdev()`；拒绝时 `ValueError`。
  - `safe_extract_tar(archive: Path, dest_dir: Path) -> None`：先 `tarfile.open(archive, "r:gz")` 遍历全部成员调用 `validate_tar_member` 并确认 `(dest_dir / name).resolve()` 在 `dest_dir.resolve()` 之内，再逐个 `tar.extract(member, dest_dir)`。
  - `make_tar_gz(source_dir: Path, archive_path: Path) -> None`：`tarfile.open(archive_path, "w:gz")`，遍历 `sorted(source_dir.rglob("*"))` 以 `p.relative_to(source_dir).as_posix()` 为 arcname 添加（不 dereference 软链）。
  - `swap_directory(staged_dir: Path, target: Path) -> None`：若 `target` 存在且不是目录抛 `ValueError`；存在则 `os.replace(target, backup)`（backup 名 `target.parent / f".{target.name}.zen-bak-{uuid4().hex}"`）；`os.replace(staged_dir, target)` 失败时尽力恢复 backup；成功后 `shutil.rmtree(backup, ignore_errors=True)`。

- [ ] **Step 1: Write failing tests `tests/test_relay_guard.py`**

```python
import io, tarfile
from pathlib import Path
import pytest
from zenagent.relay.guard import (
    WorkspaceViolation, catastrophic_command_reason, make_tar_gz,
    resolve_in_workspace, safe_extract_tar, swap_directory, validate_tar_member,
)
from zenagent.app.permissions import dangerous_command_reason as app_reason

def test_catastrophic_parity_with_app():
    for cmd in ("rm -rf /", "mkfs.ext4 /dev/sda", "reboot", "chmod -R 777 /", "ls -la"):
        assert catastrophic_command_reason(cmd) == app_reason(cmd)

def test_workspace_containment_blocks_traversal_and_symlink(tmp_path):
    root = tmp_path / "ws"; root.mkdir()
    outside = tmp_path / "secret.txt"; outside.write_text("x")
    (root / "link").symlink_to(outside)
    with pytest.raises(WorkspaceViolation):
        resolve_in_workspace(root, "../secret.txt", base=root)
    with pytest.raises(WorkspaceViolation):
        resolve_in_workspace(root, str(outside), base=root)
    with pytest.raises(WorkspaceViolation):
        resolve_in_workspace(root, "link", base=root)
    assert resolve_in_workspace(root, "sub/a.txt", base=root) == (root / "sub/a.txt").resolve()

def test_safe_extract_rejects_tar_slip_and_links(tmp_path):
    for mode, name, link in (("file", "../evil", None), ("file", "/etc/evil", None),
                             ("sym", "ok", "/etc/passwd"), ("hard", "ok", "x")):
        archive = tmp_path / "bad.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo(name)
            if mode == "file":
                data = b"boom"; info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            elif mode == "sym":
                info.type = tarfile.SYMTYPE; info.linkname = link; tar.addfile(info)
            else:
                info.type = tarfile.LNKTYPE; info.linkname = link; tar.addfile(info)
        dest = tmp_path / "dest"; dest.mkdir()
        with pytest.raises(ValueError):
            safe_extract_tar(archive, dest)
        assert not (tmp_path / "evil").exists()

def test_make_tar_and_swap_directory_roundtrip(tmp_path):
    src = tmp_path / "src"; (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("a"); (src / "sub/b.txt").write_text("b")
    arc = tmp_path / "x.tar.gz"; make_tar_gz(src, arc)
    out = tmp_path / "out"; safe_extract_tar(arc, out)
    assert (out / "a.txt").read_text() == "a" and (out / "sub/b.txt").read_text() == "b"
    target = tmp_path / "target"; target.mkdir(); (target / "old.txt").write_text("old")
    new = tmp_path / "new"; new.mkdir(); (new / "n.txt").write_text("new")
    swap_directory(new, target)
    assert (target / "n.txt").read_text() == "new" and not (target / "old.txt").exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_relay_guard.py -v`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: Implement `guard.py`**

- 全部纯标准库 + `zenagent.command_guard.catastrophic`；不得导入 `zenagent.app`。
- `safe_extract_tar` 先完成全部成员校验再执行任何 `extract`，避免失败时留下部分文件。

- [ ] **Step 4: Run tests & lint**

Run: `uv run pytest tests/test_relay_guard.py -v && uv run ruff check zenagent/relay/guard.py && uv run mypy zenagent/relay/guard.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/relay/guard.py tests/test_relay_guard.py
git commit -m "feat(relay): node-side workspace and tar guards"
```

---

### Task 6: 远端节点核心 — 配置、连接生命周期、exec/cancel/probe

**Files:**
- Create: `zenagent/relay/node.py`
- Test: `tests/test_relay_node.py`

**Interfaces:**
- Produces：
  - `@dataclass(frozen=True) class NodeConfig: node_id: str; relay_url: str; node_token: str; default_cwd: str | None = None; workspace_only: str | None = None; no_upload: bool = False; max_transfer_bytes: int = MAX_TRANSFER_BYTES`
  - `node_config_path() -> Path`（`ZENAGENT_NODE_CONFIG_PATH` 优先，否则 `zenagent_home() / "node.json"`）、`node_state_path() -> Path`（`ZENAGENT_NODE_STATE_PATH` 优先，否则 `zenagent_home() / "node.state.json"`）
  - `load_node_config(path: Path | None = None) -> NodeConfig`、`save_node_config(config: NodeConfig, path: Path | None = None) -> None`（JSON 含 `"version": 1`，`relay_url` 保存前规范化为 `ws_base_url(...)`；`workspace_only` 保存为 `str(Path(...).expanduser().resolve())`；校验 `node_id` 匹配 `NODE_ID_RE`、token 非空、`max_transfer_bytes > 0`；`0600` 原子写）
  - `read_node_state() -> dict[str, Any] | None`、`write_node_state(state: dict[str, Any]) -> None`（`0600` 原子写；state 键：`pid`、`node_id`、`relay_url`、`connected: bool`、`last_pong_ts: float | None`、`updated_at: float`）
  - `class RelayNode`：
    - `__init__(self, config: NodeConfig, *, heartbeat_interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S, heartbeat_timeout_s: float = DEFAULT_HEARTBEAT_TIMEOUT_S, reconnect_base_s: float = 1.0, reconnect_max_s: float = 30.0)`
    - `async def run_forever(self) -> int`：循环连接并运行；`run_forever` 返回 `0`（正常停止）、`2`（被 `4001 replaced` 顶号）、`3`（`4003 auth_failed` 或握手 HTTP 401）；其它断开按指数退避重连（`sleep = min(backoff, reconnect_max_s) * (0.8 + 0.4 * random.random())`，每次 `backoff = min(backoff * 2, reconnect_max_s)`；一次成功建连后重置 `backoff = reconnect_base_s`）。
- 连接行为：
  - 建连 URL `f"{ws_base_url(config.relay_url)}/ws/node?node_id={config.node_id}&replace=1"`，Header `Authorization: Bearer <node_token>` 与 `X-Zen-Node-Version: <zenagent.__version__>`；`aiohttp.WSServerHandshakeError.status == 401` 视为 `RelayAuthError`（永久退出码 3）。
  - 发送用连接内 `asyncio.Lock` 串行化 `ws.send_str`；读循环在收到 `pong` 时更新 `last_pong_wall = time.time()`（墙上时钟）；收到其他帧不更新。
  - 心跳任务：每 `heartbeat_interval_s` 检查 `time.time() - last_pong_wall > heartbeat_timeout_s` 则 `ws.close(code=4000, message=b"heartbeat timeout")` 并退出任务；否则发 `{"type": "ping", "ts": time.time()}`。
  - 状态文件：建连成功写 `connected=True`、断连写 `connected=False`、每个 pong 更新 `last_pong_ts` 与 `updated_at`（写失败吞 `OSError`，不得让连接崩溃）。
  - 断连清理：取消所有在途任务；对运行中的 exec 子进程执行 terminate→(2s)→kill；等待任务收敛后关闭 session。
- 帧处理（`exec_req` / `cancel` / `probe_req`；`upload_start`/`file_chunk`/`download_req` 在此任务中暂回 `error_frame(req_id, "bad_request", "unsupported frame")`，Task 7 替换分发）：
  - `exec_req`：`node_id` 不等于自身 → `error_frame(req_id, "bad_request", "node_id mismatch")`。护栏：`reason = catastrophic_command_reason(command)` 非空 → 回 `exec_res(exit_code=126, stdout="", stderr=f"zen node: refused {reason}", duration_ms=0, truncated=False, timed_out=False, aborted=False)`。`cwd` 解析：有效基目录 = `config.workspace_only`（若设置，默认 `Path(config.default_cwd or workspace_only)`）否则 `config.default_cwd`；若设 `workspace_only`，对 `frame cwd` 或 `default_cwd` 用 `resolve_in_workspace(root, raw, base=root)`，无两者用 `root`；违规 → `exec_res(exit_code=126, stderr="zen node: refused cwd outside workspace", ...)`。命令执行：`asyncio.create_subprocess_exec("/bin/sh", "-c", command, cwd=str(cwd) if cwd else None, stdin=DEVNULL, stdout=PIPE, stderr=PIPE)`；`timeout_s` 夹在 `1..600`（缺省 60）；`max_output_bytes` 夹在 `1..MAX_OUTPUT_BYTES_HARD`（缺省 32768）；用 `wait_for(proc.communicate(), timeout_s)`；超时 → 终止进程，`exit_code=124`、`timed_out=True`、空 stderr 补 `f"command timed out after {eff}s"`；取消集合命中 → 终止进程，`exit_code=143`、`aborted=True`、空 stderr 补 `"command aborted by client"`；输出用 `truncate_output` 分别截断 stdout/stderr，`truncated = out_cut or err_cut`；正常 `exit_code = proc.returncode`。
  - `cancel`：记录 `req_id` 到连接级取消集合，并对其运行中子进程 `terminate()`（2s 后仍未退出再 `kill()`）。
  - `probe_req`：回 `{"type": "probe_res", "req_id": req_id, "ok": True, "hostname": socket.gethostname(), "cwd": str(default_cwd_or_home), "no_upload": config.no_upload}`。
  - 未知 `type` → `error_frame(req_id, "bad_request", f"unsupported frame: {type}")`。

- [ ] **Step 1: Write failing tests `tests/test_relay_node.py`**（POSIX-only 测试用 `skipif(sys.platform == "win32")`）：

```python
@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="node exec uses /bin/sh")
async def test_node_exec_truncate_timeout_cancel_and_guards(tmp_path):
    async with relay_server() as (base, ws_base, state):
        code, _ = state.enroll.create("test-env", 600)
        token = sign_node_token(SECRET, "test-env")
        assert state.enroll.redeem("test-env", code)
        cfg = NodeConfig(node_id="test-env", relay_url=ws_base, node_token=token,
                         default_cwd=str(tmp_path), workspace_only=str(tmp_path))
        node = RelayNode(cfg, heartbeat_interval_s=0.05, heartbeat_timeout_s=1.0)
        task = asyncio.create_task(node.run_forever())
        try:
            host = SshHost(id="test-env", kind="relay", source="manual",
                           relay_url=ws_base, relay_node_id="test-env")
            ...  # 用原始 aiohttp ws 客户端或 Task 8 前的内联 helper 发 exec_req/收 exec_res
            # 断言：echo、exit_code 非 0、截断 truncated=True、
            # "rm -rf /" → exit_code=126 / stderr 含 "refused"、
            # cwd="../" → exit_code=126 / stderr 含 "outside workspace"、
            # sleep 5 timeout_s=1 → timed_out=True / exit_code=124、
            # sleep 5 后发 cancel → aborted=True / exit_code=143、子进程被终止
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
```

其它测试：`load/save_node_config` 权限 `0600` 与 roundtrip、坏字段报错；`run_forever` 收到 401 返回 3；第二个节点 `replace=1` 连接后旧节点 `run_forever` 返回 2；服务端不回 pong 时（自建最小 aiohttp app 接受 `/ws/node` 但不发 pong，`heartbeat_interval_s=0.05, heartbeat_timeout_s=0.15, reconnect_base_s=0.01, reconnect_max_s=0.02`）观察到至少 2 次连接并写入过 `connected=False`；状态文件在连接后 `connected=True` 且含 `last_pong_ts`。

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_relay_node.py -v`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: Implement `node.py`**

- `aiohttp` 只在 `_connect` 内通过 `require_aiohttp()` 导入。
- 拆分 `_exec_task`、`_resolve_exec_cwd`、`_terminate_proc`、`_handle_frame` 等小函数保持 `cx <= 30`。

- [ ] **Step 4: Run tests & lint**

Run: `uv run pytest tests/test_relay_node.py -v && uv run ruff check zenagent/relay/node.py && uv run mypy zenagent/relay/node.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/relay/node.py tests/test_relay_node.py
git commit -m "feat(relay): remote node agent core loop and exec"
```

---

### Task 7: 节点文件传输（上传/下载/递归 tar/断连清理）

**Files:**
- Modify: `zenagent/relay/node.py`
- Test: `tests/test_relay_node_transfer.py`

**Interfaces:**
- 扩展 `RelayNode._handle_frame` 分发 `upload_start` / `file_chunk` / `download_req`；新增内部连接态 `uploads: dict[str, UploadState]`（`temp_path: Path; target: Path; handle: BinaryIO; seq: int; received: int; recursive: bool; mode: int; started: float`）。
- 行为：
  - 路径解析：`_resolve_target(raw: str) -> Path`：若 `workspace_only` 设置用 `resolve_in_workspace(root, raw, base=Path(config.default_cwd or root))`；否则 `Path(raw).expanduser()`，非绝对时相对 `config.default_cwd or Path.home()`；违规/空路径 → 拒绝。
  - `upload_start`：校验 `node_id`；`config.no_upload` → `transfer_res(ok=False, bytes=0, duration_ms=0, error="refused: uploads disabled (--no-upload)")`；路径解析失败/越界 → `transfer_res(ok=False, error=f"refused: {exc}")`；父目录不存在或非目录 → `transfer_res(ok=False, error="parent directory does not exist")`；已存在同 `req_id` 上传 → `error_frame(req_id, "bad_request", "duplicate upload req_id")`；创建同目录临时文件 `target.parent / f".zen-relay-{req_id}.tmp"` 打开 `"wb"`，记录 `seq=0`、`recursive=bool(frame.get("recursive", False))`、`mode=int(frame.get("mode", 0o644)) & 0o777`、`started=time.monotonic()`。
  - `file_chunk`：查 upload，不存在 → `error_frame(req_id, "bad_request", "unknown upload req_id")`；`seq != state.seq` → 清理并 `transfer_res(ok=False, error=f"chunk sequence mismatch: expected {state.seq}")`；base64 解码失败 → 清理并 `transfer_res(ok=False, error="invalid base64 chunk")`；`received + len(chunk) > config.max_transfer_bytes` → 清理并 `transfer_res(ok=False, error=f"file too large (limit {config.max_transfer_bytes} bytes)")`；写入临时文件，`seq += 1`。若 `eof`：
    - 非递归：关闭句柄，`os.chmod(temp, mode)`，`os.replace(temp, target)`，`transfer_res(ok=True, bytes=received, duration_ms=...)`。
    - 递归：关闭句柄，用 `safe_extract_tar(temp, staged_dir)` 解到同目录 `target.parent / f".zen-relay-{req_id}.dir"`；`swap_directory(staged_dir, target)`；删除临时 tar；任一步失败清理临时文件/目录并 `transfer_res(ok=False, error=...)`；成功 `transfer_res(ok=True, bytes=received, duration_ms=...)`。
  - `download_req`：校验 `node_id`；解析路径；不存在 → `transfer_res(ok=False, error="path does not exist")`；`recursive=False` 且非普通文件 → `error="not a regular file"`；`recursive=True` 且非目录 → `error="not a directory"`；非递归 `size = stat().st_size`，`size > max_transfer_bytes` → `error="file too large ..."`；递归先在 `tempfile.mkstemp(prefix="zen-relay-", suffix=".tar.gz")` 打包 `make_tar_gz` 并检查大小。依次发送 `{"type": "file_chunk", "req_id": ..., "node_id": node_id, "seq": i, "data_b64": ..., "eof": last}`（空文件发一帧 `seq=0, data_b64="", eof=True`），最后发 `transfer_res(ok=True, bytes=size, duration_ms=...)`；发送或读取异常 → `transfer_res(ok=False, error=...)`；递归临时包在 `finally` 删除。
  - 断连/任务结束清理：`upload_start` 后的所有未完成 upload 在连接断开或任务取消时关闭句柄并删除临时文件/临时目录；不留下局部目标文件。

- [ ] **Step 1: Write failing tests `tests/test_relay_node_transfer.py`**：用 `relay_server` + `RelayNode` + 原始 aiohttp client ws helper 发帧。覆盖：普通上传落盘/权限位 `0o600`/无 `.zen-relay-*` 残留；父目录缺失报错；`no_upload` 拒绝不落文件；`workspace_only` 越界（`../out.txt` 与指向外部的 symlink）拒绝且外部无文件；chunk `seq` 跳号清理临时文件；超过 `max_transfer_bytes` 清理临时文件；递归目录上传/下载 roundtrip（目标目录已有内容被整体替换）；含 `../evil` 与 symlink 成员的恶意 tar.gz 上传被拒且不落文件；普通/递归下载；超大下载报错；客户端在 `upload_start` + 首片后关闭 ws，等待后临时文件已删除。

```python
# 恶意 tar 片段（测试内部构造 upload_start recursive=True + 1 个 file_chunk）
with tarfile.open(buf := io.BytesIO(), "w:gz") as tar:
    info = tarfile.TarInfo("../evil"); info.size = 4
    tar.addfile(info, io.BytesIO(b"boom"))
await ws.send_str(json.dumps({
    "type": "upload_start", "req_id": "u-bad", "node_id": "test-env",
    "remote_path": str(tmp_path / "dest"), "mode": 0o644, "recursive": True,
}))
await ws.send_str(json.dumps({
    "type": "file_chunk", "req_id": "u-bad", "node_id": "test-env",
    "seq": 0, "data_b64": base64.b64encode(buf.getvalue()).decode(), "eof": True,
}))
assert json.loads((await ws.receive()).data)["ok"] is False
assert not (tmp_path / "evil").exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_relay_node_transfer.py -v`
Expected: FAIL（`upload_start` 等帧返回 unsupported）。

- [ ] **Step 3: Implement transfer handling in `node.py`**

- 复用 `guard.resolve_in_workspace`、`safe_extract_tar`、`make_tar_gz`、`swap_directory`、`protocol.CHUNK_BYTES`/`encode_frame`。
- 清理逻辑集中在 `UploadState.cleanup()`，保证失败/断连走同一条清理路径。

- [ ] **Step 4: Run tests & lint**

Run: `uv run pytest tests/test_relay_node.py tests/test_relay_node_transfer.py -v && uv run ruff check zenagent/relay/node.py && uv run mypy zenagent/relay/node.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/relay/node.py tests/test_relay_node_transfer.py
git commit -m "feat(relay): node file transfer with atomic writes and tar safety"
```

---

### Task 8: 控制端客户端 — token 解析、HTTP 辅助、exec 与测通

**Files:**
- Create: `zenagent/relay/client.py`
- Test: `tests/test_relay_client.py`

**Interfaces:**
- Produces：
  - `resolve_relay_token(host: SshHost) -> str`：`env_name = host.relay_token_env or "ZEN_RELAY_TOKEN"`；`zenagent.settings.get_api_key(env_name)`（已含环境变量回退）；为空抛 `RelayConfigError(f"relay token not configured: set {env_name} in Settings API keys or environment")`。
  - `classify_relay_error(exc: Exception) -> str`：`RelayDependencyError → "missing_dependency"`、`RelayAuthError → "auth_failed"`、`RelayNodeOfflineError → "node_offline"`、`RelayUnreachableError → "unreachable"`、`RelayTimeoutError/TimeoutError → "timeout"`、其余 `"unknown"`。
  - `async def create_enroll_code(relay_url: str, admin_secret: str, node_id: str, ttl_s: int = 600, *, timeout_s: float = 15.0) -> dict[str, Any]` → 返回服务端 body（含 `code`/`node_id`/`expires_at`）；401 抛 `RelayAuthError`，非 200 抛 `RelayError`。
  - `async def redeem_enroll_code(relay_url: str, node_id: str, code: str, *, timeout_s: float = 15.0) -> str` → 返回 `node_token`；401 抛 `RelayAuthError`，403/其他非 200 抛 `RelayError(f"relay refused: {body.get('error') or body.get('message') or status}")`。
  - `async def list_relay_nodes(relay_url: str, token: str, *, timeout_s: float = 15.0) -> list[dict[str, Any]]` → 返回 `body["nodes"]`；401/403 抛 `RelayAuthError`。
  - `async def run_relay_exec(host: SshHost, command: str, *, cwd: str | None = None, timeout_s: int = 60, max_output_bytes: int = 32768, abort: asyncio.Event | None = None) -> SshExecResult`（`SshExecResult` 复用 `zenagent.ssh.runner`）。
  - `async def test_relay_host(host: SshHost) -> SshTestResult`（复用 `zenagent.ssh.runner.SshTestResult`）。
- 行为细节：
  - HTTP 辅助基于 `http_base_url(relay_url)` + aiohttp `ClientSession`；连接类异常（`ClientConnectorError`/`OSError`/`ClientConnectionError`）转 `RelayUnreachableError`，`TimeoutError` 转 `RelayTimeoutError`；`require_aiohttp` 的异常保持 `RelayDependencyError`。
  - `run_relay_exec`：每次调用独立 `ClientSession`，连接 `f"{ws_base_url(host.relay_url)}/ws/client"`，Header `Authorization: Bearer <token>`；`req_id = "r-" + uuid4().hex`；发 `{"type": "exec_req", "req_id", "node_id": host.relay_node_id, "command", "cwd", "timeout_s", "max_output_bytes"}`；同时等待收终局帧（`exec_res`/`error`）、`abort.wait()` 与整体截止时间 `timeout_s + 5`。
  - 返回值映射：`exec_res` → `SshExecResult(host_id=host.id, exit_code=int(frame.get("exit_code", 1)), stdout=str(frame.get("stdout") or ""), stderr=str(frame.get("stderr") or ""), duration_ms=int(frame.get("duration_ms") or 0), truncated=bool(frame.get("truncated")), timed_out=bool(frame.get("timed_out")), aborted=bool(frame.get("aborted")))`；`error` 帧 → `SshExecResult(host_id, exit_code=1, stdout="", stderr=f"relay error ({code}): {message}", duration_ms=elapsed)`；本地超时 → `timed_out=True, exit_code=124, stderr=f"relay command timed out after {timeout_s}s"`；`abort` → 尽力发 `{"type": "cancel", "req_id", "node_id"}` 后返回 `aborted=True, exit_code=143, stderr="relay command aborted"`；`RelayError`（缺 token/依赖/不可达/鉴权）→ `exit_code=1, stderr=str(exc)`（不抛异常）。
  - `test_relay_host`：`ok=False,error_kind="missing_dependency"` when `RelayDependencyError`；否则连接 `/ws/client` 发 `probe_req`（`req_id = "probe-" + uuid4().hex`），等待 `probe_res`/`error`（整体超时 `host.connect_timeout_s + 5` 秒）：`probe_res.ok` → `SshTestResult(ok=True, latency_ms=..., message=f"ok ({hostname})" 若 hostname 否则 "ok")`；`error` 帧 `node_offline` → `error_kind="node_offline"`、message 带错误说明；其他按 `classify_relay_error` 分类，`message` 为 `str(exc)` 或错误帧 message。

- [ ] **Step 1: Write failing tests `tests/test_relay_client.py`**

```python
from dataclasses import replace

@pytest.mark.asyncio
async def test_exec_against_running_node(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    async with relay_server() as (base, ws_base, state):
        node = start_push_node(ws_base, "test-env", cwd=tmp_path, workspace_only=tmp_path)
        try:
            host = SshHost(id="test-env", kind="relay", source="manual",
                           relay_url=ws_base, relay_node_id="test-env",
                           relay_token_env="ZEN_RELAY_TEST")
            monkeypatch.setenv("ZEN_RELAY_TEST", SECRET)
            res = await run_relay_exec(host, "printf hi", timeout_s=5)
            assert res.exit_code == 0 and res.stdout == "hi"
            off = replace(host, relay_node_id="missing")
            bad = await run_relay_exec(off, "true", timeout_s=2)
            assert bad.exit_code == 1 and "node_offline" in bad.stderr
        finally:
            await stop_push_node(node)
```

（`start_push_node/stop_push_node` 写在测试文件内：创建 `NodeConfig` + `sign_node_token` 直接构造 `RelayNode` 并启动 task，等待注册成功轮询 `state.nodes`。）

其它用例：非零退出码、输出截断 `truncated=True`（用超长输出命令）、命令超时 `timed_out=True`（`sleep 5` + `timeout_s=1`）、`abort` 后 `aborted=True`、取消实际终止进程（命令 `echo $$ > pid.txt; sleep 5`，abort 触发后轮询确认 `pid.txt` 中进程已不存在）；缺 token 返回 exit_code=1 且 stderr 含环境变量名；`classify_relay_error` 全部分支；`test_relay_host` 成功/节点离线/错 token `auth_failed`/closed port `unreachable`/依赖缺失 `missing_dependency`；`create_enroll_code → redeem_enroll_code → list_relay_nodes` 闭环与错误 code 抛 `RelayError`。

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_relay_client.py -v`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: Implement `client.py` (exec/probe/HTTP/token)**

- 模块顶层不导入 `aiohttp`；所有网络函数内 `aiohttp = require_aiohttp()`。
- 用 `asyncio.wait` 在收帧任务、abort 任务、超时之间竞速，确保关闭 ws 与 session。
- `test_relay_host` 中 `RelayConfigError` 映射为 `error_kind="auth_failed"`，message 透传缺 token 提示。

- [ ] **Step 4: Run tests & lint**

Run: `uv run pytest tests/test_relay_client.py -v && uv run ruff check zenagent/relay/client.py && uv run mypy zenagent/relay/client.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/relay/client.py tests/test_relay_client.py
git commit -m "feat(relay): client exec, probe and enroll HTTP helpers"
```

---

### Task 9: 控制端文件传输 `run_relay_transfer`

**Files:**
- Modify: `zenagent/relay/client.py`
- Test: `tests/test_relay_client_transfer.py`

**Interfaces:**
- Produces：`async def run_relay_transfer(host: SshHost, *, direction: Literal["upload", "download"], local_path: str, remote_path: str, recursive: bool = False, timeout_s: int = 120, abort: asyncio.Event | None = None) -> SshTransferResult`（`SshTransferResult` 复用 `zenagent.ssh.runner`）。
- 行为：
  - 统一 `req_id = "t-" + uuid4().hex`，整体截止时间 `timeout_s` 秒（`time.monotonic()` 计时）。
  - **upload**：`local = Path(local_path)`；`recursive=True` 要求本地是目录（否则 `exit_code=1, stderr="local path is not a directory"`）；用 `tempfile.TemporaryDirectory()` 中 `x.tar.gz` 调 `make_tar_gz`；非递归要求普通文件（否则 `exit_code=1, stderr="local path is not a file"`）。发 `upload_start {"type", "req_id", "node_id", "remote_path", "mode": st_mode & 0o777, "recursive": recursive}`；后台 reader 任务等待终局 `transfer_res`/`error`；发送循环按 `CHUNK_BYTES` 读文件切片发 `file_chunk`（`seq` 从 0 递增、`eof` 最后一片；空文件发一帧 `seq=0, data_b64="", eof=True`），每片前检查 `abort` 与 reader 是否已结束（如节点早期拒绝则停止发送）；结束后取 reader 结果。`transfer_res.ok` → `exit_code=0, stdout=f"uploaded {bytes} bytes in {duration_ms}ms", stderr=""`；失败 → `exit_code=1, stderr=error or "upload failed"`；`error` 帧 → `exit_code=1, stderr=f"relay error ({code}): {message}"`；本地超时/abort → `exit_code=1, stderr=f"relay transfer timed out after {timeout_s}s"` / `"relay transfer aborted"`；`RelayError` → `exit_code=1, stderr=str(exc)`。
  - **download**：本地父目录必须存在且是目录（否则 `exit_code=1, stderr="local parent directory does not exist"`）；发 `download_req {"type", "req_id", "node_id", "remote_path", "recursive": recursive}`；收到 `file_chunk` 校验 `seq` 连续（不符即 `exit_code=1, stderr=f"chunk sequence mismatch: expected {expected}"`）并写本地临时文件（非递归：`local.parent / f".zen-relay-{req_id}.tmp"`；递归：`TemporaryDirectory` 内 `down.tar.gz` 再 `safe_extract_tar` 到临时目录）；收到 `transfer_res.ok` 后：非递归 `os.replace(temp, local)`；递归 `swap_directory(staged_dir, local)`；最后清理临时物；`transfer_res.ok=False`/`error` 帧/异常 → 清理临时物并 `exit_code=1, stderr=...`。
  - 成功返回 `SshTransferResult(host_id=host.id, direction=direction, local_path=local_path, remote_path=remote_path, exit_code=0, stdout=..., stderr="", duration_ms=...)`。

- [ ] **Step 1: Write failing tests `tests/test_relay_client_transfer.py`**（POSIX 下验证权限位与目录内容；Windows 仅跳过涉及 mode 断言的用例）：上传/下载单文件 roundtrip（node `workspace_only=tmp_path`，remote 路径相对默认 cwd）；递归目录上传/下载 roundtrip（覆盖已有目标目录）；`abort` 提前 set → `exit_code=1` 且 stderr 含 aborted、远端无目标文件；节点 `max_transfer_bytes=1024` 下载 2048 字节文件 → `exit_code=1` 且 stderr 含 "too large"；本地上传路径不存在 → 报错；远端下载路径不存在 → 报错；节点 `no_upload=True` 上传 → `exit_code=1` 且远端无文件。

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_relay_client_transfer.py -v`
Expected: FAIL（`run_relay_transfer` 不存在）。

- [ ] **Step 3: Implement `run_relay_transfer` in `client.py`**

- 复用 `guard.make_tar_gz`、`guard.safe_extract_tar`、`guard.swap_directory`（client 导入 guard 允许：同为 `zenagent.relay` 包内，guard 不反向导入 client）。
- 确保所有临时文件在 `finally` 清理，失败不改动既有目标文件。

- [ ] **Step 4: Run tests & lint**

Run: `uv run pytest tests/test_relay_client.py tests/test_relay_client_transfer.py -v && uv run ruff check zenagent/relay/client.py && uv run mypy zenagent/relay/client.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/relay/client.py tests/test_relay_client_transfer.py
git commit -m "feat(relay): client file transfer with recursive tar and atomic writes"
```

---

### Task 10: 工具路由、提示元数据与权限覆盖

**Files:**
- Modify: `zenagent/tools/ssh.py`
- Test: `tests/test_ssh_tools.py`, `tests/test_ssh_runtime.py`, `tests/test_ssh_permissions.py`

**Interfaces:**
- Consumes：`run_relay_exec` / `run_relay_transfer`（Task 8/9 签名），`SshHost.kind`（Task 3）。
- 行为：
  - `execute_exec`：`if host.kind == "relay": res = await run_relay_exec(host, command, cwd=remote_cwd, timeout_s=timeout_s, max_output_bytes=output_cap, abort=abort) else: res = await run_ssh_exec(...)`，返回值处理与提示文案不变。
  - `execute_transfer`：`if host.kind == "relay": res = await run_relay_transfer(host, direction=direction, local_path=local_path, remote_path=remote_path, recursive=recursive, timeout_s=timeout_s, abort=abort) else: res = await run_ssh_transfer(...)`。
  - `format_ssh_hosts_entries`：当 `host.kind == "relay"` 时 `meta_parts` 以 `f"via: relay, node: {host.relay_node_id}"` 开头，再追加原有 `default_cwd`（如有）与 `permission: ...`；`kind == "ssh"` 输出与现状逐字节一致。
  - `zenagent/app/permissions.py` 无需改动（既有 `_assess_ssh` 已按 host id 读取 host 策略并对 `ssh_exec`/`ssh_transfer` 生效）；仅补测试锁定。

- [ ] **Step 1: Write failing tests**

`tests/test_ssh_tools.py` 追加：

```python
@pytest.mark.asyncio
async def test_relay_host_dispatches_to_relay_client(monkeypatch):
    called = {}
    async def fake_relay_exec(host, command, *, cwd=None, timeout_s=60,
                              max_output_bytes=32768, abort=None):
        called.update(host=host.id, command=command, cwd=cwd)
        return SshExecResult(host_id=host.id, exit_code=0, stdout="ok\n",
                             stderr="", duration_ms=3)
    monkeypatch.setattr("zenagent.tools.ssh.run_relay_exec", fake_relay_exec)
    host = SshHost(id="test-env", kind="relay", source="manual",
                   relay_url="wss://relay.example.com", relay_node_id="test-env",
                   default_cwd="/srv/app", enabled=True)
    tools = {t.name: t for t in build_ssh_tools(host_loader=lambda: [host])}
    res = await tools["ssh_exec"].execute("c1", {"host": "test-env", "command": "pwd"}, None)
    assert res.is_error is False and called == {"host": "test-env", "command": "pwd", "cwd": "/srv/app"}

def test_format_ssh_hosts_entries_marks_relay_but_not_ssh():
    relay = SshHost(id="test-env", kind="relay", source="manual",
                    relay_url="wss://relay.example.com", relay_node_id="test-env")
    ssh = SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai")
    assert "[via: relay, node: test-env, permission: ask]" in format_ssh_hosts_entries([relay])
    assert "via: relay" not in format_ssh_hosts_entries([ssh])
    assert format_ssh_hosts_entries([ssh]) == "- lingqiai (lingqiai) [permission: ask]"
```

`tests/test_ssh_runtime.py` 追加：启用 relay host 后 `refresh_ssh_hosts(rt)` 挂载工具且系统提示包含 `via: relay, node: test-env`。`tests/test_ssh_permissions.py` 追加：relay host（`enabled=True, permission="auto"`）普通命令 `allow`、`rm -rf /` `refuse`、`sudo systemctl restart` `confirm`（`risk="destructive"`）、上传受保护凭证路径 `refuse`、未启用 relay host `refuse`。

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_ssh_tools.py tests/test_ssh_runtime.py tests/test_ssh_permissions.py -v`
Expected: FAIL（relay 主机走了 `run_ssh_exec` / 元数据缺 `via: relay` / store 拒绝 relay 主机前已由 Task 3 通过，故此处 dispatch 断言失败）。

- [ ] **Step 3: Implement dispatch and metadata in `zenagent/tools/ssh.py`**

- 顶层导入 `from zenagent.relay.client import run_relay_exec, run_relay_transfer`（client 模块导入不加载 aiohttp，不破坏冷启动/分层）。

- [ ] **Step 4: Run tests & full Python gate**

Run: `uv run pytest tests/test_ssh_tools.py tests/test_ssh_runtime.py tests/test_ssh_permissions.py tests/test_prompt_goldens_capture.py -v && bash scripts/check.sh`
Expected: PASS（goldens 无变动）。

- [ ] **Step 5: Commit**

```bash
git add zenagent/tools/ssh.py tests/test_ssh_tools.py tests/test_ssh_runtime.py tests/test_ssh_permissions.py
git commit -m "feat(ssh): route relay hosts through relay client"
```

---

### Task 11: CLI（`zen relay`、`zen node`、`zen ssh add-relay`）

**Files:**
- Create: `zenagent/cli/relaycmd.py`, `zenagent/cli/nodecmd.py`
- Modify: `zenagent/cli/sshcmd.py`, `zenagent/cli/main.py`
- Test: `tests/test_cli_relay.py`, `tests/test_cli_ssh.py`

**Interfaces:**
- `zenagent.cli.relaycmd.main(argv: list[str] | None = None) -> int`，argparse prog `"zen relay"`，子命令：
  - `serve --host (default 0.0.0.0) --port (int, default 8765) --secret-file PATH`：`secret, source = ensure_admin_secret(path_or_none)`；stderr 打印监听地址与 secret 来源（不打印 secret 值）；`asyncio.run(run_relay_server(host, port, secret))`；`KeyboardInterrupt` 返回 0。
  - `enroll-code --relay URL --id ID --ttl (int, default 600) [--secret-file PATH]`：`secret = read_admin_secret(...)`；`body = asyncio.run(create_enroll_code(args.relay, secret, args.id, args.ttl))`；stdout 打印一行：`zen node enroll --relay {ws_base_url(args.relay)} --id {args.id} --code {body["code"]}`。
  - `client-token [--secret-file PATH]`：stdout 打印 `sign_client_token(read_admin_secret(...))`。
  - `nodes --relay URL [--secret-file PATH] [--token-env VAR] [--json]`：token 解析顺序：显式 `--secret-file` 或已设 `ZEN_RELAY_SECRET` 时用 `read_admin_secret(...)`；否则用 `zenagent.settings.get_api_key(args.token_env or "ZEN_RELAY_TOKEN")`（缺失报错“set ZEN_RELAY_SECRET or <env>”）；`rows = asyncio.run(list_relay_nodes(args.relay, token))`；`--json` 打印 `json.dumps({"nodes": rows}, ensure_ascii=False, indent=2)`，否则每行 `{node_id:<20} last_seen={last_seen_wall} version={version}`（空列表打印 `No relay nodes online.`）。
  - `service-unit [--host 0.0.0.0] [--port 8765] [--secret-file PATH]`：向 stdout 打印可直接落盘的 systemd 单元示例文本（含 `ExecStart=<sys.executable 同目录的 zen> relay serve --host ... --port ...`、`Restart=on-failure`、`Environment=ZEN_RELAY_SECRET_FILE=...` 注释说明），供只能在服务器上使用 CLI 的用户一键生成守护配置。
  - `ValueError`/`RelayError` → stderr `zen relay: {exc}` 返回 1（argparse 参数错误返回 2 由 argparse 处理）。
- `zenagent.cli.nodecmd.main(argv: list[str] | None = None) -> int`，argparse prog `"zen node"`，子命令：
  - `enroll --relay URL --id ID --code CODE [--cwd DIR] [--workspace-only DIR] [--no-upload] [--config PATH]`：`token = asyncio.run(redeem_enroll_code(args.relay, args.id, args.code))`；`cfg = NodeConfig(node_id=args.id, relay_url=ws_base_url(args.relay), node_token=token, default_cwd=args.cwd, workspace_only=args.workspace_only, no_upload=bool(args.no_upload))`；`save_node_config(cfg, Path(args.config).expanduser() if args.config else None)`；stdout `Enrolled node {id} -> {relay_url}`。
  - `start [--config PATH]`：`cfg = load_node_config(path)`；stderr `Starting zen node {id} -> {relay_url}`；`return asyncio.run(RelayNode(cfg).run_forever())`。
  - `status [--config PATH] [--json]`：缺配置 → stderr + 返回 1；读取 state（缺失为 `{}`）；`pid = int(state.get("pid") or 0)`；`alive = pid > 0 and _pid_alive(pid)`（`os.kill(pid, 0)`，`ProcessLookupError`/`OSError` → False）；`online = alive and state.get("connected") is True and time.time() - float(state.get("updated_at") or 0.0) <= DEFAULT_HEARTBEAT_TIMEOUT_S`；输出字段 `node_id`、`relay_url`、`config_path`、`pid`、`alive`、`connected`（=online）、`last_pong_ts`；`--json` 用 `json.dumps(..., indent=2)`，否则单行摘要。
  - `service-unit [--config PATH]`：向 stdout 打印 systemd 单元示例（含 `ExecStart=<zen 可执行路径> node start --config <绝对路径>`、`Restart=always`、`RestartSec=5`），供服务器仅 CLI 场景使用；不写任何系统文件。
  - `start` 缺配置时 stderr 提示先 `zen node enroll ...` 并返回 1。
- `zenagent.cli.sshcmd`：
  - 新增子命令 `add-relay <id> --relay URL --node NODE_ID [--token-env VAR] [--cwd DIR] [--desc TEXT] [--label TEXT] [--permission ask|auto] [--enable]`：构造 `SshHost(id=..., kind="relay", source="manual", relay_url=args.relay, relay_node_id=args.node, relay_token_env=args.token_env, default_cwd=args.cwd, description=args.desc or "", label=args.label or "", permission=args.permission, enabled=bool(args.enable))` 后 `upsert_ssh_host`，输出 `Added relay node {id} (...) `。
  - `_host_target_summary`：`host.kind == "relay"` 返回 `f"{host.relay_node_id} @ {host.relay_url}"`；`_cmd_list` 的 source 列对 relay 显示 `relay`（列宽沿用 `<10`）。
  - 新增子命令 `set-token <id> [--env VAR] [--token-stdin]`：对已存在的 relay 主机保存 token 到 settings 密钥槽（不写 `ssh.json`、stdout 只打印环境变量名）；token 来源：`--token-stdin` 从 stdin 读一行，否则 `getpass.getpass("Relay token: ")`（非 tty 且未传 `--token-stdin` 时报错返回 2）；env 名默认 `host.relay_token_env or "ZEN_RELAY_TOKEN"`，`--env` 指定时同时更新该主机的 `relay_token_env`。
  - 关闭共享连接助手 `_maybe_close_control_master(host)`：仅 `host.kind == "ssh"` 时 `asyncio.run(close_control_master(host))`，用于 `enable/disable/remove` 与 `edit` 前检查（`edit` 若 `existing.kind == "relay"` 且传入 `--host/--user/--port/--identity/--proxy-jump` 任一 → stderr 报错返回 2）。
  - `test`：`host.kind == "relay"` 用 `test_relay_host(host)`，否则 `test_ssh_host(host)`。
- `zenagent.cli.main`：在 `if head == "ssh"` 之后添加 `relay` 与 `node` 两个懒导入分发分支。

- [ ] **Step 1: Write failing tests `tests/test_cli_relay.py`**（隔离 `ZENAGENT_SSH_CONFIG_PATH`、`ZENAGENT_NODE_CONFIG_PATH`、`ZENAGENT_NODE_STATE_PATH`、`ZENAGENT_RELAY_SECRET_PATH`）：
  - `zen relay client-token --secret-file` 输出可被 `verify_token` 验证为 `client`；`ZEN_RELAY_SECRET` 优先于文件。
  - `zen relay serve --secret-file`（monkeypatch `zenagent.cli.relaycmd.run_relay_server` 为 async noop）生成 `0600` secret 文件并返回 0；stderr 不含 secret 明文值（仅来源）。
  - `zen relay enroll-code`（monkeypatch `zenagent.cli.relaycmd.create_enroll_code` 返回固定 code）打印可粘贴的一行 `zen node enroll --relay ws://... --id test-env --code zen_enroll_x`；`zen relay nodes --json`（monkeypatch `list_relay_nodes`）输出节点 JSON。
  - `zen node enroll`（monkeypatch `zenagent.cli.nodecmd.redeem_enroll_code`）写 `node.json`（`0600`，字段含 node_id/relay_url/node_token/default_cwd/workspace_only/no_upload）；`zen node status --json` 在无 state 时 `alive=false, connected=false`；`zen node start`（monkeypatch `zenagent.cli.nodecmd.RelayNode` 返回固定退出码 0）返回 0。
  - `zen ssh add-relay test-env --relay wss://relay.example.com --node test-env --token-env ZEN_RELAY_TEST --cwd /srv/app --enable` 后 `zen ssh list --json` 含 `kind="relay"`、`relay_url`、`relay_node_id`；`zen ssh test` monkeypatch `zenagent.cli.sshcmd.test_relay_host` 返回 ok；`disable`/`remove` 不调用 `close_control_master`（monkeypatch 记录并断言未调用）；`edit --host x` 对 relay 主机返回非 0。
  - `zen ssh set-token test-env --token-stdin`（stdin 传 token）后 `settings.get_api_key("ZEN_RELAY_TEST")` 等于该 token，`ssh.json` 不含明文，stdout 只含环境变量名；`--env ZEN_OTHER` 同时把主机的 `relay_token_env` 改为 `ZEN_OTHER`。
  - `zen relay service-unit` 与 `zen node service-unit` 输出包含 `ExecStart`、`Restart=` 的文本且退出码 0；`zen relay nodes --relay URL` 在 `ZEN_RELAY_SECRET` 未设、`ZEN_RELAY_TOKEN` 设为 client token 时使用 client token（monkeypatch `list_relay_nodes` 断言传入的 token）。

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli_relay.py -v`
Expected: FAIL（`unknown command: relay` / 模块不存在）。

- [ ] **Step 3: Implement CLI modules and wiring**

- CLI 文件顶层只导入 `relay.protocol`/`auth`/`client`/`node`/`server`（这些模块导入均不触发 aiohttp；`serve` 调用时由 `run_relay_server` 懒导入）。
- 所有错误输出走 `sys.stderr`，stdout 只放可解析结果（`--json` 时是纯 JSON）。

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_cli_relay.py tests/test_cli_ssh.py -v && uv run ruff check zenagent/cli && uv run mypy zenagent/cli/relaycmd.py zenagent/cli/nodecmd.py zenagent/cli/sshcmd.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/relaycmd.py zenagent/cli/nodecmd.py zenagent/cli/sshcmd.py zenagent/cli/main.py tests/test_cli_relay.py tests/test_cli_ssh.py
git commit -m "feat(cli): relay, node and ssh add-relay commands"
```

---

### Task 12: RPC 协议、handler 与 TS 线类型

**Files:**
- Modify: `zenagent/cli/rpc/protocol/_views.py`, `zenagent/cli/rpc/protocol/_chat.py`, `zenagent/cli/rpc/ops_ssh.py`
- Regenerate: `desktop/src/rpc/wire.gen.ts`（仅通过 `uv run python scripts/gen_rpc_ts.py`）
- Test: `tests/test_rpc_ssh.py`（或新增 `tests/test_rpc_ssh_relay.py`）

**Interfaces:**
- `SshHostRow` 增加：`"kind": Field(one_of("ssh", "relay"))`（原为 `one_of("ssh")`）、`"relay_url": Field(STRING, nullable=True)`、`"relay_node_id": Field(STRING, nullable=True)`、`"relay_token_env": Field(STRING, nullable=True)`。
- `_views.py` 新增 shape `RelayNodeRow`：`{"node_id": Field(STRING), "last_seen_wall": Field(FLOAT), "connected_at": Field(FLOAT), "version": Field(STRING)}`。
- `SshSaveRequest.FIELDS` 增加 `"relay_token": Field(STRING)`（非必填，缺席即 `None`）。
- 新增 `class SshRelayNodesRequest(WireRequest)`：`FIELDS = {"relay_url": Field(STRING, required=True), "relay_token_env": Field(STRING), "relay_token": Field(STRING)}`；`_chat.py` 的 `ssh` subs 新增 `"relay_nodes": OpSpec("ssh", SshRelayNodesRequest, {"nodes": Field(list_of(ref("RelayNodeRow")))})`（供 Desktop 表单“从 Relay 获取在线节点”使用；表单里刚输入的 `relay_token` 仅作本次调用参数，不落盘）。
- `ops_ssh._host_from_payload`：读取 `kind = str(raw.get("kind") or "ssh")`，仅允许 `"ssh" | "relay"`；`kind == "relay"` 时强制 `source="manual"`、`ssh_alias/hostname/user/port/identity_file/proxy_jump` 全部置 `None`，读取 `relay_url`、`relay_node_id`、`relay_token_env`（空串转 `None`）；`kind == "ssh"` 时 `relay_*` 置 `None`。
- `dispatch_ssh_op`：
  - `save`：先 `host = _host_from_payload(request.get("host"))`、`upsert_ssh_host(host)`；若 `host.kind == "relay"` 且 `request.get("relay_token")` 为非空字符串：`env_name = host.relay_token_env or "ZEN_RELAY_TOKEN"`、`zenagent.settings.set_api_key(env_name, token.strip())`（不写回 `ssh.json`、响应不含 token）。随后 `_refresh_runtime_ssh` 与 `_ssh_list_payload`。
  - `toggle` / `remove`：仅 `existing.kind == "ssh"` 时 `await close_control_master(...)`。
  - `test`：`existing.kind == "relay"` 时 `test_res = await test_relay_host(existing)`，否则 `test_ssh_host(existing)`。
  - 新增 `op == "relay_nodes"`：token 优先取请求里非空 `relay_token`，否则 `settings.get_api_key(relay_token_env or "ZEN_RELAY_TOKEN")`；缺失、URL 非法、鉴权失败或不可达时返回 error 帧（`{"type":"error","id":request_id,"message":str(exc)}`）；成功返回 `{"type":"result","id":request_id,"ok":True,"nodes": [...]}`。
  - 其余返回形状不变（`asdict(host)` 自动带新字段）。
- 生成文件：`desktop/src/rpc/wire.gen.ts` 中 `SshHostRow` 与 `SshSaveRequest` 更新。

- [ ] **Step 1: Write failing tests `tests/test_rpc_ssh_relay.py`**（沿用 `test_rpc_ssh.py` 的 `_FakeRuntime`/`_make_server` 模式，`isolated_settings` fixture 隔离 settings）：
  - `save` relay host（带 `relay_token: "tok-123"`）→ 响应 `hosts[0]` 含 `kind="relay"`、`relay_url`、`relay_node_id`、`relay_token_env="ZEN_RELAY_TEST"`、`resolved_*` 为 `None`；`ssh.json` 原文不含 `"tok-123"`；`zenagent.settings.get_api_key("ZEN_RELAY_TEST") == "tok-123"`。
  - `save` relay host 不带 `relay_token` → 不修改 settings；`save` ssh host 时携带 `relay_token` 被忽略（不写 settings）。
  - `test` op：relay host 时 monkeypatch `zenagent.cli.rpc.ops_ssh.test_relay_host` 返回 `SshTestResult(ok=False, error_kind="node_offline", ...)`，响应含 `connected=false`、`error_kind="node_offline"`；ssh host 仍走 `test_ssh_host`。
  - `toggle`/`remove` relay host 不调用 `close_control_master`（monkeypatch 为记录函数断言未调用）；ssh host 仍调用。
  - 非法 payload（坏 relay_url、relay 带 hostname、未知 kind）返回 error 帧。
  - `relay_nodes` op：在 `relay_server` 测试夹具下先在表单参数里传 `relay_url + relay_token=SECRET` 查到在线节点 `node_id`；再验证不传 `relay_token` 时回退到 `settings.set_api_key("ZEN_RELAY_TOKEN", SECRET)`；未配置 token 时返回 error 帧；节点离线/坏 URL/错 token 各自返回 error 帧。

- [ ] **Step 2: Run tests & regenerate TS**

Run: `uv run pytest tests/test_rpc_ssh_relay.py tests/test_rpc_ssh.py -v && uv run python scripts/gen_rpc_ts.py && uv run python scripts/gen_rpc_ts.py --check`
Expected: 新测试 FAIL（未实现）→ 实现后 PASS；`wire.gen.ts` 有生成差异。

- [ ] **Step 3: Implement protocol + ops changes and regenerate**

- `ops_ssh.py` 顶部新增 `from zenagent.relay.client import test_relay_host` 与 `from zenagent import settings`（函数内导入亦可，测试 monkeypatch 路径以 `zenagent.cli.rpc.ops_ssh.test_relay_host` 为准，故放模块顶层或 `from ... import` 顶层均可）。

- [ ] **Step 4: Run tests & contract checks**

Run: `uv run pytest tests/test_rpc_ssh_relay.py tests/test_rpc_ssh.py tests/test_rpc_contract.py -v && uv run python scripts/gen_rpc_ts.py --check && uv run ruff check zenagent/cli/rpc && uv run mypy zenagent/cli/rpc/ops_ssh.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/protocol/_views.py zenagent/cli/rpc/protocol/_chat.py zenagent/cli/rpc/ops_ssh.py desktop/src/rpc/wire.gen.ts tests/test_rpc_ssh_relay.py
git commit -m "feat(rpc): relay host fields, token storage and probe routing"
```

---

### Task 13: Desktop 设置页（表单、徽章、文案）

**Files:**
- Create: `desktop/src/ui/pages/sshForm.ts`
- Modify: `desktop/src/ui/pages/SshSettings.tsx`, `desktop/src/ui/pages/SshSettings.module.css`（如需）, `desktop/src/i18n/messages-settings.ts`
- Test: `desktop/tests/sshForm.test.ts`

**Interfaces:**
- `desktop/src/ui/pages/sshForm.ts`：
  - `export type HostKind = 'ssh' | 'relay'`
  - `export interface HostDraft { id, label, kind, source, ssh_alias, hostname, user, port, identity_file, proxy_jump, relay_url, relay_node_id, relay_token_env, relay_token, default_cwd, description, enabled, permission, strict_host_key, connect_timeout_s }`（数值输入保持 string，`relay_token` 初始恒为 `''`）
  - `export function emptyDraft(kind: HostKind = 'ssh'): HostDraft`
  - `export function draftFromRow(row: SshHostRow): HostDraft`：读取 `row.kind ?? 'ssh'` 与 `row.relay_url ?? ''`、`row.relay_node_id ?? ''`、`row.relay_token_env ?? ''`，`relay_token` 恒为 `''`。
  - `export function buildSaveRequest(draft: HostDraft): { host: Record<string, unknown>; relay_token?: string }`：relay 时 `host` 含 `kind:'relay', source:'manual', ssh_alias:null, hostname:null, user:null, port:null, identity_file:null, proxy_jump:null, relay_url:draft.relay_url.trim(), relay_node_id:draft.relay_node_id.trim(), relay_token_env:draft.relay_token_env.trim() || null` 以及公共字段（id/label/default_cwd/description/enabled/permission/connect_timeout_s）；ssh 时 `kind:'ssh'`、`relay_url/relay_node_id/relay_token_env` 为 `null`、不含 `relay_token` 键。仅当 `draft.relay_token.trim()` 非空时在顶层加 `relay_token`。
  - `export function hostSummary(row: SshHostRow): string`：kind relay → `${row.relay_node_id} @ ${row.relay_url}`；ssh 保持现有 `user@host:port` / alias / id 逻辑。
  - `export function relayProbeErrorKey(errorKind: string | null | undefined): string`：`node_offline → 'settings.sshTestErrNodeOffline'`、`auth_failed → 'settings.sshTestErrAuth'`、`unreachable → 'settings.sshTestErrUnreachable'`、`timeout → 'settings.sshTestErrTimeout'`、`missing_dependency → 'settings.sshTestErrMissingDep'`、其余 → `'settings.sshTestFailed'`。
  - `export function buildRelayNodesRequest(draft: HostDraft): { type: 'ssh'; op: 'relay_nodes'; relay_url: string; relay_token_env: string | null; relay_token?: string }`：使用当前表单草稿中的 relay_url / relay_token_env / 非空 relay_token。
- `SshSettings.tsx`：删除本地 `HostDraft`/`emptyDraft`/`draftFromRow`/`hostSummary`，改从 `./sshForm` 导入；表单顶部新增类型下拉（`t('settings.sshFieldKind')`，选项 `ssh`/`relay`，编辑既有行时禁用）；`kind === 'relay'` 时按引导顺序展示：`relay_url`(required)、`relay_token_env`、`relay_token`（`type="password"`, `autoComplete="off"`, value 恒来自 draft 且提交成功后归空，placeholder 用 `t('settings.sshFieldRelayTokenHint')`），旁边一个「获取在线节点」按钮（`t('settings.sshRelayFetchNodes')`）：调用 `client().send(buildRelayNodesRequest(draft))`，成功则把返回的 `nodes` 存到 `relayNodes` state 并以 `<select>` 渲染 `relay_node_id`（保留手动输入能力；失败显示 error banner）；其余字段隐藏 source/alias/hostname/user/port/identity/proxy_jump/host-key，保留 `relay_node_id`（required）、cwd/desc/permission/timeout。提交时把 `buildSaveRequest(draft)` 展开进 `{ type:'ssh', op:'save', ...payload }`；主机卡片在 `row.kind === 'relay'` 时显示 `<span className={css.badge}>{t('settings.sshRelayBadge')}</span>` 与 `hostSummary(row)`；测试连接失败时用 `relayProbeErrorKey(frame.error_kind)` 展示分类型错误文案。
- i18n 键（zh/en 各添加，值自拟但语义一致）：`settings.sshFieldKind`、`settings.sshKindSsh`、`settings.sshKindRelay`、`settings.sshFieldRelayUrl`、`settings.sshFieldRelayNodeId`、`settings.sshFieldRelayTokenEnv`、`settings.sshFieldRelayToken`、`settings.sshFieldRelayTokenHint`、`settings.sshFieldRelayNodeIdSelect`、`settings.sshRelayFetchNodes`、`settings.sshRelayFetchNodesEmpty`、`settings.sshRelayFetchNodesFailed`、`settings.sshRelayBadge`、`settings.sshTestErrNodeOffline`、`settings.sshTestErrAuth`、`settings.sshTestErrUnreachable`、`settings.sshTestErrTimeout`、`settings.sshTestErrMissingDep`。
- **Desktop 连接流程（验收口径）**：用户在设置页选「Relay 节点」→ 填 Relay URL 与 token（或仅 token 环境变量名）→ 如需自动发现点「获取在线节点」→ 选 Node ID → 保存（token 只写不回显）→ 卡片点「测试连接」看到连通/节点离线/认证失败/不可达/超时/缺依赖六种结果之一 → 启用后当前会话工具热刷新即可用。

- [ ] **Step 1: Write failing test `desktop/tests/sshForm.test.ts`**

```ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildRelayNodesRequest, buildSaveRequest, draftFromRow, emptyDraft, hostSummary, relayProbeErrorKey } from '../src/ui/pages/sshForm.ts'

test('relay draft builds save payload without echo of token', () => {
  const draft = { ...emptyDraft('relay'), id: 'test-env',
    relay_url: 'wss://relay.example.com', relay_node_id: 'test-env',
    relay_token_env: 'ZEN_RELAY_TEST', relay_token: 'secret' }
  const payload = buildSaveRequest(draft)
  assert.equal(payload.host.kind, 'relay')
  assert.equal(payload.host.hostname, null)
  assert.equal(payload.relay_token, 'secret')
  assert.equal(buildSaveRequest({ ...draft, relay_token: '   ' }).relay_token, undefined)
})

test('ssh draft payload has no relay_token and null relay fields', () => {
  const payload = buildSaveRequest({ ...emptyDraft('ssh'), id: 'x', hostname: '1.2.3.4' })
  assert.equal(payload.host.kind, 'ssh')
  assert.equal(payload.host.relay_url, null)
  assert.equal('relay_token' in payload, false)
})

test('relay probe error kind maps to localized message keys', () => {
  assert.equal(relayProbeErrorKey('node_offline'), 'settings.sshTestErrNodeOffline')
  assert.equal(relayProbeErrorKey('auth_failed'), 'settings.sshTestErrAuth')
  assert.equal(relayProbeErrorKey('weird'), 'settings.sshTestFailed')
})

test('relay nodes request uses draft fields and only non-empty token', () => {
  const draft = { ...emptyDraft('relay'), relay_url: 'wss://r.example.com', relay_token: 't' }
  assert.deepEqual(buildRelayNodesRequest(draft), {
    type: 'ssh', op: 'relay_nodes', relay_url: 'wss://r.example.com',
    relay_token_env: null, relay_token: 't',
  })
  assert.equal('relay_token' in buildRelayNodesRequest({ ...draft, relay_token: '' }), false)
})

test('draftFromRow maps relay rows and hostSummary formats relay', () => {
  const row = { id: 'test-env', kind: 'relay', label: 'test-env', source: 'manual',
    ssh_alias: null, hostname: null, user: null, port: null, identity_file: null,
    proxy_jump: null, relay_url: 'wss://relay.example.com', relay_node_id: 'test-env',
    relay_token_env: 'ZEN_RELAY_TEST', description: '', default_cwd: null,
    enabled: true, permission: 'ask', strict_host_key: 'accept-new',
    connect_timeout_s: 10, config_missing: false } as const
  const draft = draftFromRow(row as never)
  assert.equal(draft.kind, 'relay')
  assert.equal(draft.relay_token, '')
  assert.equal(hostSummary(row as never), 'test-env @ wss://relay.example.com')
})
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd desktop && node --test tests/sshForm.test.ts`
Expected: FAIL（`sshForm.ts` 不存在）。

- [ ] **Step 3: Implement `sshForm.ts`, update `SshSettings.tsx` and i18n**

- 样式复用现有 `css.grid`/`css.field`/`css.input`/`css.badge`/`css.meta`，不新增魔法数值；如确需新类，只用既有设计 token，保证 7 项 `lint:*` 通过。

- [ ] **Step 4: Run desktop gate**

Run: `bash scripts/check-desktop.sh`
Expected: PASS（style guards、eslint `--max-warnings=0`、node --test、`tsc --noEmit && vite build` 全绿）。

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/pages/sshForm.ts desktop/src/ui/pages/SshSettings.tsx desktop/src/ui/pages/SshSettings.module.css desktop/src/i18n/messages-settings.ts desktop/tests/sshForm.test.ts
git commit -m "feat(desktop): manage relay nodes in ssh settings"
```

---

### Task 14: 端到端集成测试与全量门禁

**Files:**
- Create: `tests/test_relay_e2e.py`
- Test: 全量门禁

**Interfaces:**
- Consumes：前述全部模块（`create_enroll_code`/`redeem_enroll_code`/`save_node_config`/`RelayNode`/`run_relay_exec`/`run_relay_transfer`/`build_ssh_tools`/`create_relay_app`）。

- [ ] **Step 1: Write `tests/test_relay_e2e.py`**（POSIX-only 用例标 `skipif(win32)`）：

```python
@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="node exec uses /bin/sh")
async def test_full_relay_flow_via_ssh_tools(tmp_path, isolated_settings, monkeypatch):
    monkeypatch.setenv("ZENAGENT_NODE_CONFIG_PATH", str(tmp_path / "node.json"))
    monkeypatch.setenv("ZENAGENT_NODE_STATE_PATH", str(tmp_path / "node.state.json"))
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    ws = tmp_path / "ws"; ws.mkdir()
    async with relay_server() as (base, ws_base, state):
        body = await create_enroll_code(ws_base, SECRET, "test-env", 600)
        token = await redeem_enroll_code(ws_base, "test-env", body["code"])
        cfg = NodeConfig(node_id="test-env", relay_url=ws_base, node_token=token,
                         default_cwd=str(ws), workspace_only=str(ws))
        save_node_config(cfg)
        node_task = asyncio.create_task(RelayNode(cfg, heartbeat_interval_s=0.05,
                                                  heartbeat_timeout_s=1.0).run_forever())
        try:
            await wait_until(lambda: "test-env" in state.nodes)
            upsert_ssh_host(SshHost(id="test-env", kind="relay", source="manual",
                                    relay_url=ws_base, relay_node_id="test-env",
                                    relay_token_env="ZEN_RELAY_E2E", default_cwd=str(ws),
                                    enabled=True))
            settings.set_api_key("ZEN_RELAY_E2E", SECRET)
            tools = {t.name: t for t in build_ssh_tools(host_loader=enabled_ssh_hosts)}
            (ws / "in.txt").write_text("upload-me")
            up = await tools["ssh_transfer"].execute("t1", {
                "host": "test-env", "direction": "upload",
                "local_path": str(ws / "in.txt"), "remote_path": str(ws / "up.txt")}, None)
            assert up.is_error is False
            assert (ws / "up.txt").read_text() == "upload-me"
            run = await tools["ssh_exec"].execute("t2", {
                "host": "test-env", "command": "cat up.txt"}, None)
            assert run.is_error is False and "upload-me" in run.content[0].text
            down = await tools["ssh_transfer"].execute("t3", {
                "host": "test-env", "direction": "download",
                "local_path": str(tmp_path / "down.txt"), "remote_path": str(ws / "up.txt")}, None)
            assert down.is_error is False
            assert (tmp_path / "down.txt").read_text() == "upload-me"
        finally:
            node_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await node_task
```

- [ ] **Step 1b: Add CLI-only parity test in `tests/test_relay_e2e.py`**：同一测试夹具下完全通过 CLI 入口完成客户端配置与使用：`cli_main(["ssh", "add-relay", "cli-env", "--relay", ws_base, "--node", "test-env", "--token-env", "ZEN_RELAY_CLI", "--enable"])` → `cli_main(["ssh", "set-token", "cli-env", "--token-stdin"])`（monkeypatch stdin 为 SECRET）→ `cli_main(["ssh", "test", "cli-env"])` 返回 0 → `run_relay_exec(host, "true")` 成功；并验证 `zen node enroll` / `zen node status --json` 在仅 CLI 路径下可完成配置与状态查看（redeem 打桩）。

- [ ] **Step 2: Run e2e test**

Run: `uv run pytest tests/test_relay_e2e.py -v`
Expected: PASS。

- [ ] **Step 3: Run full Python gate**

Run: `bash scripts/check.sh`
Expected: 全部 PASS（`uv sync`、`ruff`、`mypy`、`check_shape.py`、`gen_rpc_ts.py --check`、`check_worktrees.py`、`pytest -q`）。若 `check_shape.py` 报新函数 `cx > 30`，拆分函数修复，不得往 `docs/architecture/budget.json` 新增条目。

- [ ] **Step 4: Run full Desktop gate**

Run: `bash scripts/check-desktop.sh`
Expected: 全部 PASS（7 项 style guards、eslint、单测含 `sshForm.test.ts` 与 i18n call-site guard、`tsc`/vite build）。

- [ ] **Step 5: Commit**

```bash
git add tests/test_relay_e2e.py
git commit -m "test(relay): end-to-end enroll, node and ssh tool flow"
```
