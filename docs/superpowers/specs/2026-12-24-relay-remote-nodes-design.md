# Relay 远程节点与隔离环境互通设计文档（项目 2）

**日期**：2026-12-24  
**状态**：草稿（待评审）  
**范围**：项目 2 —— 基于出站 WebSocket 中继（Relay）的跨隔离环境远程节点管理、命令执行与文件传输

---

## 1. 背景与目标（Intent & Why）

项目 1 解决了能用系统 OpenSSH 直连的服务器（如 `lingqiai`、`xiguang`）。但在实际研发场景中，测试环境与生产环境往往位于公司堡垒机（Jumpserver）或 NAT 内网之后：

- 本地 Mac 无法直接入站 SSH 连到这些服务器；
- 但测试机与生产机具备**出站公网访问能力**（例如能访问外网或用户自建的公网中继站）。

借鉴 Pi Roam（Radius relay）的「本机优先 + 主动出站中继」架构，本设计的目标是让隔离环境里的服务器也能以极低成本接入 Zen Agent：

1. **零入站端口**：远端节点主动建立出站 WebSocket 连接到用户自托管的无状态中继站（可一行命令跑在用户现有的 `lingqiai` 或 `xiguang` 上）。
2. **统一远程体验**：Mac 上的 Agent 继续通过已有的 `ssh_exec` 与 `ssh_transfer` 工具操作这些远端节点，复用项目 1 的全部安全审批、提示块与 Desktop/CLI 管理界面——不分裂工具，不引入不必要的会话级多 Agent 复杂性。
3. **Relay 只做转发，本地保有授权主权**：中继站不存储业务数据，不替节点做权限判定；凭据永不暴露给模型；远端节点本地可执行二次安全约束（目录限制、灾难命令拦截）。

---

## 2. 目标、非目标与反目标

### 目标（Goals）
- **极简自托管中继（`zen relay serve`）**：内置于 `zen-agent`（纯 Python + 可选 `aiohttp` extra），单进程、无数据库、内存路由；支持一次性 Enroll 接入码签发、节点出站注册、控制端请求转发与流式文件分片。
- **轻量远端节点代理（`zen node`）**：一条命令完成一次性码绑定（`zen node enroll`）并常驻运行（`zen node start`）；支持自动退避重连、`wall-clock` 心跳检测（应对休眠/断网）、`replace=1` 顶号防抢注，以及本地执行安全护栏。
- **统一配置与双端管理**：扩展 `~/.zenagent/ssh.json` 的 `kind` 为 `"ssh" | "relay"`；CLI（`zen ssh` / `zen relay` / `zen node`）与 Desktop 设置页统一管理 SSH 主机和 Relay 节点，支持连通性测试（区分 Relay 不可达、认证失败、目标节点离线）。
- **透明接入现有工具与权限**：`ssh_exec` 与 `ssh_transfer` 根据 `host.kind` 自动路由到 OpenSSH 或 Relay 客户端；`PermissionGate` 审批与安全规则对两类节点一致生效。

### 非目标（Non-Goals）
- **不做会话级 Agent 委派**（远端不启动 LLM 会话或子代理，仅执行命令与文件传输）。
- **不做交互式 PTY 终端**（与项目 1 一致，仅支持非交互命令执行与文件上传/下载）。
- **不做端到端加密协议自研**：传输层加密依托标准 `wss://`（推荐通过 Caddy/nginx/Cloudflare Tunnel 反代提供 TLS）。
- **不做 IM 通道中转**（留作后续可选扩展）。

### 反目标（Anti-Goals）
- **绝不向模型暴露任何 Relay 凭据**：`admin_secret`、`node_token`、`client_token` 绝不写入 `ssh.json`（只存引用名或走 `settings.json` `0600` 密钥槽/环境变量），绝不出现在工具输出、系统提示、日志或 `doctor --report` 中。
- **绝不让 `aiohttp` 泄漏到内核默认导入路径**：`zenagent/relay/` 对 `aiohttp` 采用函数级懒导入，缺失时给出明确安装提示（`pip install 'zenagent-py[relay]'`）。
- **绝不放行远端无护栏执行**：即使中继站被冒用或配置失误，远端 `zen node` 仍独立拒绝灾难性命令（如 `rm -rf /`、`mkfs`、`shutdown`），并支持 `--workspace-only` 限制文件访问范围。

---

## 3. 约束（Constraints）

1. **可选依赖边界**：在 `pyproject.toml` 新增可选 extra `relay = ["aiohttp>=3.9"]`（与现有 `[bot]` 共用 `aiohttp`，不新增内核必选依赖）。
2. **严格分层**（`tests/test_layering.py`、`scripts/check_shape.py`）：
   - 新增独立底层包 `zenagent/relay/`，与 `zenagent/ssh/` 同级，**禁止导入 `zenagent.app` 或 `zenagent.cli`**。
   - `zenagent/tools/ssh.py` 按 `host.kind` 延迟分派到 `zenagent.ssh.runner` 或 `zenagent.relay.client`。
3. **单帧与内存上限**：
   - Relay 控制/数据帧单帧上限 **256 KiB**；文件传输按 **128 KiB** 分片流式发送（带 `seq` 与 `eof` 标记），单次文件传输默认上限 **100 MiB**（可配置），防止大文件撑爆中继站内存。
   - 每个节点同时仅允许一个活跃连接（`replace=1` 踢掉旧连接）；待处理请求设置严格上限与超时清理，防止内存泄漏。
4. **Wall-Clock 心跳**：心跳与超时判定统一使用 `time.time()`（墙上时钟）记录最后活跃时间，避免笔记本合盖休眠后 `monotonic` 冻结导致僵尸连接迟迟不重连。
5. **向前兼容**：现有 `~/.zenagent/ssh.json` 中无 `kind` 或 `kind: "ssh"` 的记录 100% 兼容，无启用主机/节点时默认 Prompt Golden 零变动。

---

## 4. 方案对比与选型（Approaches）

| 方案 | 核心思路 | 权衡 |
|---|---|---|
| **方案 A（已选定）**：内置 `zen relay serve` + `zen node`（`aiohttp` 出站 WS + 复用 `ssh_exec`/`ssh_transfer`） | 中继站与远端代理均内置于 `zen-agent`，复用 `[bot]` 已有的 `aiohttp` 依赖；通过统一 `kind: "relay"` 接入现有 SSH 主机模型、工具、权限和设置页。 | 一套工具链（`uv`/`pip` 装 `zenagent-py[relay]` 即可运行三端），零额外语言栈；Agent 侧零新增工具名，复用全套审批与 UI。依赖 `aiohttp` 可选包。 |
| **方案 B**：独立 Go/Node 编写中继站与代理二进制 | 单独维护一个 Go 服务做 WS 转发和远端执行。 | 远端单二进制部署方便，但引入多语言构建/发版矩阵，且远端安全护栏与协议类型需双份维护，与项目纯 Python 内核定位偏离。 |
| **方案 C**：通过飞书/钉钉 IM 通道中转 | 复用现有 `zenagent/bot/` 长连接通道。 | 无需自建公网机，但受限于平台禁止 Bot 间实时推送（需轮询、2–5s 延迟）、4000 字长度限制与 QPS 频控，不适合命令执行与文件传输。留作未来可选扩展。 |

---

## 5. 详细设计

### 5.1 线协议与认证模型（`zenagent/relay/protocol.py`、`zenagent/relay/auth.py`）

#### 认证与 Token 机制（无数据库、重启不失效）
中继站启动时仅需一个密钥 `admin_secret`（长度 ≥ 32 字节，优先读环境变量 `ZEN_RELAY_SECRET`，否则读 `--secret-file` 或首次生成写入 `~/.zenagent/relay-secret` `0600`）：

1. **一次性 Enroll 码（接入远端节点）**：
   - 控制端（持有 `admin_secret`）调用 `POST /api/enroll/create`（`Authorization: Bearer <admin_secret>`），传入 `{"node_id": "test-env", "ttl_s": 600}`。
   - 中继站生成随机一次性码（如 `zen_enroll_<random>`），**内存中仅存 `sha256(code)`、目标 `node_id` 与过期墙上时间戳**（默认 600 秒，用完即删）。
   - 远端机器执行 `POST /api/enroll/redeem` 传入 `{"node_id": "test-env", "code": "..."}`，校验通过后立即销毁一次性码，并返回一个 **HMAC-SHA256 签名的持久 `node_token`**（payload: `{"sub": "node", "node_id": "test-env", "iat": <ts>, "v": 1}`）。
   - 因为 `node_token` 是基于 `admin_secret` 的无状态签名，中继站重启后已绑定的节点依然可自动重连，无需重新 enroll；如需全量吊销，轮换 `admin_secret` 即可。
2. **控制端鉴权（Mac → Relay）**：
   - Mac 端连接中继站时，在 HTTP/WS Header 携带 `Authorization: Bearer <token>`（支持 `admin_secret` 或由 `zen relay client-token` 离线签发的 HMAC-SHA256 `client_token`，payload `{"sub": "client", "iat": <ts>, "v": 1}`；单人自托管可直接用 `admin_secret`，也可签发独立 `client_token` 避免 Mac 端持有 enroll 签发权限）。
   - Mac 端 token 存储在 `~/.zenagent/settings.json` 的 `api_keys` 密钥槽（例如键名 `ZEN_RELAY_TOKEN_<HOST_ID>` 或统一 `ZEN_RELAY_TOKEN`，权限 `0600`），或在 `ssh.json` 中仅存引用键名 `relay_token_env`，**绝不将明文 token 写入 `ssh.json`**。

#### WebSocket 端点与帧协议（`zen-relay.v1`）
- **节点上行**：`GET /ws/node?node_id=<id>&replace=1`（Header `Authorization: Bearer <node_token>`）
  - 若 `node_id` 已在线且 `replace=1`（默认）：中继站向旧连接发关闭帧（code `4001`, reason `"replaced"`）并替换路由表；若 `replace=0` 则拒绝新连接（code `4009`）。
- **控制端调用**：`GET /ws/client`（Header `Authorization: Bearer <client_token>`），以及状态查询 `GET /api/nodes`（返回在线节点 ID、最后心跳时间与版本，不含任何敏感字段）。
- **JSON 帧格式**（单帧 ≤ 256 KiB，大文件用分片帧）：
  - 心跳：`{"type": "ping", "ts": 1735000000.0}` / `{"type": "pong", "ts": ...}`
  - 执行命令（Client → Relay → Node）：
    ```json
    {"type": "exec_req", "req_id": "r1", "node_id": "test-env", "command": "docker ps", "cwd": "/srv/app", "timeout_s": 60, "max_output_bytes": 32768}
    ```
  - 取消执行（Client → Relay → Node）：
    ```json
    {"type": "cancel", "req_id": "r1", "node_id": "test-env"}
    ```
  - 执行结果（Node → Relay → Client）：
    ```json
    {"type": "exec_res", "req_id": "r1", "exit_code": 0, "stdout": "...", "stderr": "", "duration_ms": 45, "truncated": false, "timed_out": false, "aborted": false}
    ```
  - 文件上传/下载（分片流式，每片原始数据 ≤ 128 KiB）：
    - 上传开始：`{"type": "upload_start", "req_id": "r2", "node_id": "test-env", "remote_path": "/srv/app/a.tar.gz", "mode": 420}`
    - 数据分片：`{"type": "file_chunk", "req_id": "r2", "node_id": "test-env", "seq": 0, "data_b64": "...", "eof": false}`
    - 下载请求：`{"type": "download_req", "req_id": "r3", "node_id": "test-env", "remote_path": "/srv/app/app.log"}` → Node 回发 `file_chunk` 序列，末片 `eof: true`
    - 传输终局：`{"type": "transfer_res", "req_id": "r2", "ok": true, "bytes": 102400, "duration_ms": 120, "error": null}`
  - 连通性探测：`{"type": "probe_req", "req_id": "r4", "node_id": "test-env"}` → Node 立即回复 `{"type": "probe_res", "req_id": "r4", "ok": true, "hostname": "...", "cwd": "...", "no_upload": false}`
  - 中继错误：`{"type": "error", "req_id": "r1", "code": "node_offline" | "auth_failed" | "frame_too_large" | "bad_request", "message": "..."}`

> **目录递归传输（`recursive=true`）**：为复用单文件分片协议并保持简单，当 `ssh_transfer` 对 `relay` 节点传 `recursive=true` 时，客户端/节点端使用标准库 `tarfile`（gzip 流式打包到临时文件或分片）打包/解包目录，同时在解包端严格校验 tar 成员路径（拒绝绝对路径与 `..` 路径穿越）。

### 5.2 中继服务端（`zenagent/relay/server.py`）

- 基于 `aiohttp.web.Application`，暴露：
  - `GET /healthz`（返回 `{"ok": true, "protocol": "zen-relay.v1"}`）
  - `POST /api/enroll/create`（需 `admin_secret`）
  - `POST /api/enroll/redeem`（校验一次性码，签发 `node_token`）
  - `GET /api/nodes`（需 `admin_secret` 或 `client_token`，列出在线节点摘要）
  - `GET /ws/node`（节点出站注册与心跳维护）
  - `GET /ws/client`（控制端按 `req_id` 路由转发到目标 `node_id`）
- **转发路由表**：
  - `nodes: dict[str, NodeConn]`（`node_id -> ws, last_seen_wall, connected_at`）
  - `pending: dict[str, ClientConn]`（`req_id -> client_ws, node_id, created_at`）
  - 当目标节点离线时，立即向 client 返回 `{"type": "error", "req_id": ..., "code": "node_offline"}`；当节点在中途断连时，自动向所有挂在该节点上的 `pending` client 发送 `node_offline` 错误并清理。
  - 后台巡检任务每 10s 用 `time.time()` 检查心跳超时（默认 60s）与过期 enroll 码并清理。

### 5.3 远端节点代理（`zenagent/relay/node.py`）

- 配置文件：`~/.zenagent/node.json`（`0600` 权限，支持 `ZENAGENT_NODE_CONFIG_PATH` 覆盖），保存：
  ```json
  {
    "version": 1,
    "node_id": "test-env",
    "relay_url": "wss://relay.example.com",
    "node_token": "<hmac-signed-token>",
    "default_cwd": "/srv/app",
    "workspace_only": null,
    "no_upload": false
  }
  ```
- 运行行为：
  - `zen node start` 为**前台常驻进程**（交给 `systemd` / `tmux` / `nohup` 托管），同时维护轻量状态文件 `~/.zenagent/node.state.json`（`0600`，记录 `pid`、`node_id`、`relay_url`、`connected`、`last_pong_ts`），供 `zen node status` 离线检查配置、进程存活与在线状态。
  - 主动出站连 `<relay_url>/ws/node?node_id=<id>&replace=1`，断线按指数退避重连（1s → 2s → 4s → … 上限 30s，加随机抖动）；若收到 `4001`（replaced）或 `4003`（auth_failed）则停止无意义狂重连并打印清晰日志。
  - 心跳循环每 20s 发 `ping`，若 `time.time() - last_pong_wall > 60` 主动断开重连。
  - **本地安全护栏（独立于中继站与 Mac 控制端）**：
    - `exec_req`：远端在 `zenagent/relay/guard.py` 独立执行灾难命令检查（不导入 `zenagent.app`，保持分层契约），硬拒绝 `rm -rf /`、`mkfs`、`dd of=/dev/...`、`shutdown`/`reboot`、`chmod -R 777 /`；
    - 若节点以 `--no-upload` 启动，直接拒绝所有 `upload_start` 文件写入请求（不做易误导的 shell 只读启发式过滤，诚实表达边界）；
    - 若配置了 `workspace_only`，所有 `upload_start` / `download_req` 目标路径及 `exec_req.cwd` 必须位于该目录内（`Path.resolve().is_relative_to(...)`），防止路径穿越。
    - `exec_req` 使用 `asyncio.create_subprocess_exec("/bin/sh", "-c", command, cwd=effective_cwd, stdin=DEVNULL)` 执行，支持 `timeout_s`、输出字节截断以及收到 `cancel` 帧时立即终止子进程。
    - 传输写入采用同目录临时文件 + `os.replace()` 原子落盘，失败自动清理临时文件。

### 5.4 控制端客户端与统一数据模型（`zenagent/relay/client.py` & `zenagent/ssh/store.py`）

#### 扩展 `SshHost`（`zenagent/ssh/store.py`）
保持文件名和向后兼容性，扩展 `SshHost` 字段：
- `kind: Literal["ssh", "relay"] = "ssh"`
- 新增 Relay 专用可选字段（`kind == "ssh"` 时均为 `None`）：
  - `relay_url: str | None = None`（校验必须为 `ws://` 或 `wss://` 或 `http://`/`https://`）
  - `relay_node_id: str | None = None`（匹配主机 ID 正则）
  - `relay_token_env: str | None = None`（指向环境变量或 `settings.json` 中的密钥名，默认 `ZEN_RELAY_TOKEN`；绝不存明文 token）
- `validate_ssh_host()`：
  - 当 `kind == "relay"` 时要求 `relay_url` 和 `relay_node_id` 非空，不要求 `hostname`/`ssh_alias`。

#### Relay 客户端（`zenagent/relay/client.py`）
提供与 `zenagent/ssh/runner.py` 完全对称的异步接口（返回相同的 `SshExecResult`、`SshTransferResult`、`SshTestResult`），v1 采用**按次短连接 WebSocket**（每次调用建立 `/ws/client`、发请求、收终局帧后关闭，100% 无状态、CLI/Desktop/测试行为一致、无僵尸连接清理负担）：
- `run_relay_exec(host, command, *, cwd=None, timeout_s=60, max_output_bytes=32_768, abort=None) -> SshExecResult`
- `run_relay_transfer(host, *, direction, local_path, remote_path, recursive=False, timeout_s=120, abort=None) -> SshTransferResult`
- `test_relay_host(host) -> SshTestResult`（错误分类：`auth_failed`、`node_offline`、`unreachable`、`timeout`、`missing_dependency`、`unknown`）
- Token 解析顺序：先查 `zenagent.settings.get_api_key(env_key)`，再查 `os.environ.get(env_key)`（与现有 API Key 规范 100% 一致）。

#### 工具与权限无缝复用
- `zenagent/tools/ssh.py`：`execute_exec` / `execute_transfer` 根据 `host.kind` 自动调用 `run_ssh_*` 或 `run_relay_*`；`format_ssh_hosts_entries` 在元数据中注明 `[via: relay, ...]` 便于模型了解拓扑。
- `zenagent/app/permissions.py`：现有 `ssh_exec` / `ssh_transfer` 的全部审批规则、灾难/破坏性命令拦截、受保护凭证上传硬拒绝无需修改任何安全逻辑即自动覆盖 Relay 节点。

### 5.5 CLI 命令与 Desktop UI

#### CLI（`zenagent/cli/relaycmd.py`、`zenagent/cli/nodecmd.py`、`zenagent/cli/sshcmd.py`）
- **中继站**：
  - `zen relay serve [--host 0.0.0.0] [--port 8765] [--secret-file PATH]`
  - `zen relay enroll-code --relay <url> --id <node_id> [--ttl 600]`（调用 `/api/enroll/create` 并打印可直接粘贴到远端执行的一行 `zen node enroll ...` 命令）
  - `zen relay client-token [--secret-file PATH]`（本地离线用 `admin_secret` 签发 `client_token`，供 Mac 端配置，无需暴露 `admin_secret`）
  - `zen relay nodes --relay <url>`（查看当前在线节点）
- **远端节点**：
  - `zen node enroll --relay <url> --id <node_id> --code <code> [--cwd DIR] [--workspace-only DIR] [--no-upload]`
  - `zen node start [--config PATH]`（前台常驻，维护 `node.state.json`）
  - `zen node status`（读取本地配置、检查进程存活与在线状态）
- **本地主机管理（扩展 `zen ssh`）**：
  - `zen ssh add-relay <id> --relay <url> --node <node_id> [--token-env VAR] [--cwd DIR] [--desc TEXT] [--permission ask|auto] [--enable]`
  - 既有 `zen ssh list` / `enable` / `disable` / `test` / `remove` 自动支持 `kind == "relay"`。

#### RPC 与 Desktop 设置页（`ops_ssh.py` & `SshSettings.tsx`）
- `SshHostRow` 扩展 `kind: "ssh" | "relay"` 与 `relay_url` / `relay_node_id` / `relay_token_env` 字段，运行 `scripts/gen_rpc_ts.py` 同步 `wire.gen.ts`。
- `ops_ssh.py`：
  - `test` 按 `host.kind` 自动调 `test_ssh_host` 或 `test_relay_host`；
  - `save` 若前端传入可选的 `relay_token`（用户输入的一次性填框），写入 `settings.set_api_key(token_env, value)` 而不落盘到 `ssh.json`（与 Provider API Key 保存方式完全一致）。
- `SshSettings.tsx`：
  - 主机卡片根据 `kind` 显示 `relay` 徽章与 `relay_node_id @ relay_url` 摘要；
  - 添加/编辑表单顶部增加类型切换（`SSH 主机` / `Relay 节点`），切到 `Relay 节点` 时展示 Relay URL、Node ID、Token 环境变量名及可选 Token 输入框（仅写不回显）；
  - 测通失败按 `error_kind`（`node_offline`/`auth_failed`/`unreachable`/`timeout`/`missing_dependency`）显示分类型本地化提示。

### 5.6 连接流程与 CLI 对等能力

#### Desktop 连接流程
1. 设置 → SSH 主机 → 添加，类型选「Relay 节点」；
2. 填 Relay URL、Token 环境变量名（默认 `ZEN_RELAY_TOKEN`）与一次性 Token（仅写不回显，保存写入 `settings.json` 密钥槽）；
3. 可点「获取在线节点」（新增 `ssh.relay_nodes` RPC，用当前表单 URL/token 临时查询，不落盘）从下拉选 `relay_node_id`，也可手填；
4. 保存后卡片显示 `Relay` 徽章与 `node_id @ relay_url`；
5. 点「测试连接」看到连通或分类型错误（节点离线/认证失败/Relay 不可达/超时/缺依赖）；
6. 启用后当前会话工具热刷新，`ssh_exec`/`ssh_transfer` 立即可用，审批流程不变。

#### CLI 对等能力（服务器仅有 `zen` CLI 时）
- 中继站与节点全生命周期均可用 CLI 完成：`zen relay serve` / `enroll-code` / `client-token` / `nodes` / `service-unit`，`zen node enroll` / `start` / `status` / `service-unit`（打印 systemd 单元示例，不写系统文件）。
- Mac/控制端 CLI 可用 `zen ssh add-relay ...` 与 `zen ssh set-token <id> [--env VAR] [--token-stdin]`（写入 settings 密钥槽，不写 `ssh.json`）完成与 Desktop 等价的连接配置；`zen relay nodes` 支持用 `ZEN_RELAY_SECRET` 或 client token（`--token-env`，默认 `ZEN_RELAY_TOKEN`）鉴权。

---

## 6. 留给实现者的细节（What's Left to the Builder）

- `zenagent/relay/` 内部灾难命令检查的具体拆分方式（将 `dangerous_command_reason` 的纯逻辑抽至无 `app` 依赖的共享位置，或供 `relay` 与 `app` 共同复用，避免两份规则漂移）。
- `tarfile` 递归传输临时文件的清理与 tar-slip 校验实现细节。
- `aiohttp` 测试夹具（使用 `aiohttp.test_utils.TestServer` 在本地回环端口做 100% 离线端到端测试：enroll → node connect → client exec/transfer/cancel/offline → replace=1）。
- Desktop `SshSettings.tsx` 中英文 i18n 文案键的具体命名与样式组织（满足 `scripts/check-desktop.sh` 全部检查）。
