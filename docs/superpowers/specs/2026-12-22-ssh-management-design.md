# SSH 主机管理与专用 SSH 工具设计文档

**日期**：2026-12-22  
**状态**：草稿（待评审）  
**范围**：项目 1 —— 本机可直连 SSH 服务器的配置管理、专用 Agent 工具、CLI 与 Desktop 设置界面

---

## 1. 背景与目标（Intent & Why）

Zen Agent 的本地命令沙箱（macOS Seatbelt / Linux Bubblewrap）以及安全护栏（`zenagent.tools.sandbox`、`zenagent.app.safety`）将 `~/.ssh` 划为受保护凭证目录，默认禁止 `bash` 和文件工具读写。这保护了用户私钥不被模型窃取或意外外泄，但也带来两个实际痛点：

1. **Agent 无法使用本机已配置好的 SSH 主机**：用户本机 `~/.ssh/config` 中已经维护了多台常用服务器（如 `lingqiai`、`xiguang` 等），但在沙箱下直接运行 `ssh <host>` 会因无法读取 `~/.ssh/config` 和私钥而失败。
2. **缺乏主机级治理与上下文**：Agent 不知道有哪些服务器可用、各自用途与默认工作目录是什么；用户也缺少统一入口来决定“允许 Agent 连哪几台机器、需不需要每次审批”，无法在 Desktop 和 CLI 双端便捷管理。

本设计的目标是在**不放开 `~/.ssh` 沙箱封锁、不向模型暴露私钥**的前提下，为 Zen Agent 提供一套一等公民的 SSH 主机管理与远程执行能力，同时在数据模型和 UI 入口上为后续**项目 2（基于 Relay 中继的多机 Zen 节点互通）**预留自然扩展位。

---

## 2. 目标、非目标与反目标

### 目标（Goals）
- **一键复用本地配置**：扫描并导入 `~/.ssh/config` 中定义的主机别名（忽略通配符 `Host *`），同时支持手动添加、编辑、删除、启用/禁用与连通性测试。
- **双端统一管理**：Desktop 设置页（Resources 分组）与 CLI（`zen ssh ...`）共享同一份配置源 `~/.zenagent/ssh.json`。
- **专用 SSH 工具**：为 Agent 提供 `ssh_exec`（远程命令执行）与 `ssh_transfer`（上传/下载文件），通过宿主进程调用系统 OpenSSH（`ssh` / `scp`）并利用 `ControlMaster` 复用连接。
- **按需暴露与细粒度安全**：仅当存在至少一台**已启用**主机时，才向会话注册 SSH 工具并注入可用主机清单到系统提示；工具调用接入 `PermissionGate` / `PermissionBroker` 审批流，并复用灾难性命令检测。
- **面向项目 2 的前向兼容**：配置记录包含 `kind: "ssh"` 字段与可扩展结构，后续接入 Relay 节点时无需破坏现有 schema。

### 非目标（Non-Goals）
- 不实现交互式 PTY 终端（如在远程运行 `vim`、`top`、`htop` 或交互式登录密码提示）。
- 不管理、生成、拷贝或存储 SSH 私钥与明文密码（密钥与密码托管完全交给本机 `~/.ssh`、`ssh-agent` 或 macOS Keychain）。
- 不在此项目中实现跨堡垒机/隔离环境的远程 Zen 节点互通（归属项目 2：Relay 模式）。
- 不实现远程 LSP 或将远程目录直接挂载为本地工作区（`read_file`/`edit_file` 仍只操作本地工作区）。

### 反目标（Anti-Goals）
- **绝不向模型泄露凭证**：工具输出、错误信息、系统提示、RPC 响应和日志中绝不包含私钥内容或敏感凭证；本地 `bash` / `read_file` 对 `~/.ssh` 的沙箱封锁保持原样，不开洞。
- **绝不因交互式提示挂死**：所有 `ssh` / `scp` 调用必须强制非交互模式（`BatchMode=yes`、`ConnectTimeout`、严格超时与 abort 取消），避免因等待密码或首次 host key 确认而永久卡死会话。
- **绝不破坏默认 Prompt Golden**：未启用任何 SSH 主机时，默认工具集 `ALL_TOOLS` 与系统提示渲染结果必须与当前版本完全一致。

---

## 3. 约束（Constraints）

1. **零新增第三方 Python 依赖**：只使用 Python 标准库与宿主机系统 OpenSSH 客户端（`ssh` / `scp`）。
2. **严格遵守分层导入边界**（`scripts/import_graph.py`）：
   - 新增独立核心包 `zenagent/ssh/`（配置存储、`~/.ssh/config` 解析、连接复用与执行器），作为底层模块，**不得**导入 `zenagent.app` 或 `zenagent.cli`。
   - `zenagent/tools/ssh.py` 依赖 `zenagent.ssh` 与 `zenagent.agent.protocol`，遵循现有 `zenagent/tools/` 规范。
3. **Prompt 预算与 Golden 门禁**（`scripts/prompt_goldens.py`）：
   - SSH 工具为按需挂载（类似 `session_tools`、`automation_tools`），不加入静态 `ALL_TOOLS`。
   - SSH 主机清单以可选 prompt block（`ssh_hosts`，`optional=True`）注册于 `zenagent/prompts/spec.py`，无启用主机时不渲染。
4. **RPC 契约与 Desktop 质量门禁**：
   - RPC 请求/响应类型定义在 `zenagent/cli/rpc/protocol/`，并通过 `scripts/gen_rpc_ts.py` 同步生成 `desktop/src/rpc/wire.gen.ts`。
   - Desktop UI 遵守现有设计 token（`scripts/check-desktop.sh` 样式检查）与双语 i18n 门禁（`scripts/check_i18n.py`）。
5. **配置文件权限**：`~/.zenagent/ssh.json` 使用原子写入，文件权限 `0600`，目录权限 `0700`（与 `zenagent/settings.py` 一致）。

---

## 4. 方案对比与选型（Approaches）

我们评估了三条实现路径：

| 方案 | 核心思路 | 主要权衡 |
|---|---|---|
| **方案 A（已选定）**：系统 OpenSSH (`ssh`/`scp`) + `ControlMaster` + 独立专用工具与 `~/.zenagent/ssh.json` | 宿主进程直接调用系统 `ssh`/`scp`，复用本机 `~/.ssh/config` 与 `ssh-agent`；独立配置文件存主机元数据与权限策略；内置 `ssh_exec`/`ssh_transfer` 接入现有审批流。 | 零新增依赖；100% 兼容 `ProxyJump`、`Include`、`Match`、Keychain 等本机配置；`ControlMaster` 消除重复握手延迟。依赖系统已安装 OpenSSH（macOS/Linux/Win10+ 均内置）。 |
| **方案 B**：引入 `asyncssh` / `paramiko` 纯 Python SSH 库 | 在 Python 进程内直接建立持久 SSH/SFTP 连接池。 | SFTP 细粒度控制强；但引入 `asyncssh` + `cryptography` 重量级依赖，且对 `~/.ssh/config` 高级语法与 Keychain 密钥兼容性不如 OpenSSH，容易出现“终端能连、Zen 连不上”的割裂体验。 |
| **方案 C**：封装为内置 MCP Server（`zenagent/mcp/builtin`） | 通过 MCP 协议暴露远程执行工具。 | 复用部分 MCP 开关；但增加跨进程通信开销，难以按单台主机权限策略 + 灾难命令规则精细接入 `permissions.py`，且仍需单独开发配置 UI 与 CLI。 |

**结论**：选定 **方案 A**。它最契合用户“直接复用本机 `.ssh` 配置、桌面与 CLI 双端管理、安全可控”的需求，并保持 Zen Agent 零多余依赖、架构清晰的风格。

---

## 5. 详细设计

### 5.1 配置存储与数据模型（`zenagent/ssh/store.py`）

配置文件路径：`~/.zenagent/ssh.json`（支持环境变量 `ZENAGENT_SSH_CONFIG_PATH` 覆盖，便于测试隔离）。

```json
{
  "version": 1,
  "hosts": [
    {
      "id": "lingqiai",
      "kind": "ssh",
      "label": "灵器 AI 服务器",
      "source": "ssh_config",
      "ssh_alias": "lingqiai",
      "hostname": null,
      "user": null,
      "port": null,
      "identity_file": null,
      "proxy_jump": null,
      "description": "灵器 AI 后端与应用服务器",
      "default_cwd": "/srv/lingqiai",
      "enabled": true,
      "permission": "ask",
      "strict_host_key": "accept-new",
      "connect_timeout_s": 10
    }
  ]
}
```

字段语义：
- `id`（必填，唯一，匹配 `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`）：Agent 调用工具时使用的主机标识。导入 `~/.ssh/config` 时默认取其 `Host` 别名。
- `kind`：固定 `"ssh"`（保留字段，供项目 2 扩展 `"relay"` 等远程节点类型）。
- `label`：展示名称（可选，默认同 `id`）。
- `source`：`"ssh_config"`（引用 `~/.ssh/config` 中的 `ssh_alias`）或 `"manual"`（手动填写 `hostname`/`user`/`port`/`identity_file`/`proxy_jump`）。
- `ssh_alias`：当 `source == "ssh_config"` 时传入 `ssh` 的目标别名；`hostname`/`user`/`port`/`identity_file`/`proxy_jump` 为可选覆盖项（非空时通过 `-o` / `-p` / `-i` / `-J` 传给 `ssh`）。
- `description`：用途说明（单行，限 160 字符），会注入系统提示，帮助 Agent 判断该连哪台机器。
- `default_cwd`：远程默认工作目录（可选）。
- `enabled`：布尔值，默认为 `false`（**导入后默认关闭，需用户显式启用后才暴露给 Agent**，降低误触风险）。
- `permission`：单机权限策略，枚举值：
  - `"ask"`（默认）：每次执行或传输均需用户审批（可按会话授权）。
  - `"auto"`：免逐次确认自动放行（**灾难性命令及 `plan`/`read-only` 模式护栏仍然生效，不可绕过**）。
- `strict_host_key`：`"accept-new"`（默认，兼容首次连接同时防御 MITM 变更）或 `"yes"`（严格要求已在 `known_hosts` 中）。
- `connect_timeout_s`：连接超时秒数，默认 `10`（范围 `3..60`）。

损坏与容错：与 `zenagent/settings.py` 一致，若 `ssh.json` 解析失败，不静默清空文件，而是返回非致命 `problem` 错误信息供 CLI/UI 展示，同时拒绝暴露任何主机给 Agent。

### 5.2 `~/.ssh/config` 扫描与解析（`zenagent/ssh/config_parser.py`）

- 默认读取 `~/.ssh/config`（支持递归解析一级 `Include` 指令，跳过不存在的通配路径，防止循环包含）。
- 仅提取具名 `Host` 条目：
  - 拆分空格分隔的多别名 `Host a b` 为独立候选；
  - 跳过包含通配符（`*`、`?`、`!`）的模式条目（如 `Host *`）；
  - 提取常见展示字段：`HostName`、`User`、`Port`、`IdentityFile`、`ProxyJump`（仅用于 UI/CLI 预览与识别，实际连接仍交给 OpenSSH 解析完整 `~/.ssh/config`）。
- **幂等导入**：
  - 重复执行导入时，已存在的 `id`（同 `ssh_alias`）保留用户的 `enabled`、`permission`、`description`、`default_cwd` 等设置，不覆盖；
  - 新发现的别名以 `enabled=false, permission="ask"` 加入；
  - 若 `~/.ssh/config` 中某个已导入别名已被删掉，在列表状态中标为“本地配置缺失”但不自动删除记录，由用户决定移除或改为 `manual`。

### 5.3 执行引擎与连接复用（`zenagent/ssh/runner.py`）

核心执行均通过 `asyncio.create_subprocess_exec` 直接传参列表调用系统 `ssh` / `scp`（**绝不经过本地 shell 拼接**，杜绝本地命令注入）：

1. **通用安全参数**：
   - `-o BatchMode=yes`（禁用交互式密码/passphrase 输入，认证失败立即返回清晰报错）
   - `-o ConnectTimeout=<connect_timeout_s>`
   - `-o StrictHostKeyChecking=<strict_host_key>`
   - `-o ServerAliveInterval=15`、`-o ServerAliveCountMax=3`
   - `-o ClearAllForwardings=yes`（避免本地配置里的端口转发冲突或意外暴露）
2. **ControlMaster 连接复用**（仅 POSIX / macOS & Linux；Windows 自动降级为普通直连）：
   - 控制 socket 存放于用户独占目录（如 `$TMPDIR/zenagent-ssh-<uid>/` 或 `~/.zenagent/run/ssh/`，权限 `0700`，使用短哈希命名避免 Unix domain socket 104 字节路径长度上限）。
   - 参数：`-o ControlMaster=auto -o ControlPersist=300 -o ControlPath=<dir>/%C`（若目标 OpenSSH 版本不支持 `%C`，回退到主机 id 的短 SHA-256 前缀）。
   - 提供 `close_control_master(host)` 在修改/删除/禁用主机或会话关闭时主动执行 `ssh -O exit` 清理复用连接。
3. **远端工作目录与命令包装**：
   - 当指定 `cwd`（优先工具入参 `cwd`，否则主机的 `default_cwd`）时，使用 `shlex.quote(cwd)` 构造 `cd <quoted_cwd> && <command>`；
   - 通过 `stdin=DEVNULL`，分别捕获 `stdout` / `stderr` 并按 `shell_max_output_bytes` 截断（复用现有输出截断约定）；
   - 支持 `timeout_s`（默认 60s，上限 600s）与 `abort` 信号：超时或取消时终止本地 `ssh` 子进程并尝试向远端发出中断，返回清晰的错误分类。
4. **连通性测试（`test_host`）**：
   - 执行 `ssh <opts> <target> -- true`（或 `echo ok`），返回 `{ok, latency_ms, message}`，错误信息做友好归类（超时 / 主机不可达 / 认证失败 / Host Key 校验失败 / OpenSSH 未安装）。

### 5.4 Agent 工具设计（`zenagent/tools/ssh.py`）

提供两个内置专用工具，由 `build_ssh_tools(store_loader, *, cwd, max_output_bytes)` 动态构建：

#### 1. `ssh_exec`
- **用途**：在指定的已启用 SSH 主机上执行单条非交互命令。
- **参数**：
  - `host: string`（必填）：已启用的主机 `id`（必须在白名单内，否则直接报错并列出当前可用 `id`）。
  - `command: string`（必填）：要在远端执行的 shell 命令。
  - `cwd: string`（可选）：远端工作目录，默认使用主机的 `default_cwd`。
  - `timeout: integer`（可选）：超时秒数，默认 60，最大 600。
- **返回**：包含 `exit_code`、`stdout`/`stderr`（截断后）、`host`、`duration_ms` 的结构化 `ToolResultAgent`。

#### 2. `ssh_transfer`
- **用途**：在本机工作区与已启用 SSH 主机之间上传或下载文件/目录。
- **参数**：
  - `host: string`（必填）：已启用的主机 `id`。
  - `direction: "upload" | "download"`（必填）。
  - `local_path: string`（必填）：本机路径（相对路径按当前会话 `cwd` 解析）。
  - `remote_path: string`（必填）：远端路径（相对路径基于主机的 `default_cwd` 解析）。
  - `recursive: boolean`（可选，默认 `false`）：传输目录时置为 `true`（传 `-r` 给 `scp`）。
  - `timeout: integer`（可选）：默认 120，最大 600。
- **安全边界**：
  - `local_path` 复用 `zenagent.app.safety` 路径校验：`upload` 时若命中系统受保护凭证目录/文件（如 `~/.ssh`、`.aws`、`.kube` 等 `classify_read_path` 定义的受保护路径），一律**硬拒绝（`refuse`）**，防止本机私钥与云凭证外泄；项目内的 `.env` 不做硬拒绝（保留正常部署上传能力，走主机审批）。`download` 时若目标在工作区外或命中受保护写入路径，遵循现有 `outside` / `protected` 审批规则。
  - 内部通过 `scp -B`（batch mode）+ 相同的 ControlMaster 参数执行，且对参数使用 `--` 分隔防止以 `-` 开头的文件名被当作选项注入。

#### 按需注册机制（`zenagent/app/runtime/assembly.py`）
- 会话装配时加载 `~/.zenagent/ssh.json`：
  - 若 `enabled_hosts` 为空：不注册 `ssh_exec` / `ssh_transfer`，不注入 `ssh_hosts` prompt block；
  - 若 `enabled_hosts` 非空：注册 `ssh_exec` 和 `ssh_transfer`，并在系统提示渲染 `ssh_hosts` block。
- **子代理（Subagent）支持**：允许子代理继承 `ssh_exec` / `ssh_transfer`（受同一套 `PermissionGate` 约束），并在 `assemble_child_spec` 中同样注入 `ssh_hosts` 清单块，确保子代理能并发排查多台服务器。
- **热生效**：当用户在 Desktop 设置页修改 SSH 主机（启用/禁用/新增/修改备注）时，通知活跃会话刷新工具与系统提示（类似 `skills_recompose.py`），无需重启应用；CLI 则在下次启动或 `/reload` 时生效。

### 5.5 系统提示块（`zenagent/prompts/`）

新增可选 prompt block：`zenagent/prompts/blocks/ssh_hosts.md`，并在 `zenagent/prompts/spec.py` 注册（`id="ssh_hosts"`, `cache_class="session"`, `optional=True`, `budget_chars=1500`）：

```markdown
## SSH Hosts
Use `ssh_exec` and `ssh_transfer` for these enabled remote hosts (do not call local `ssh`/`scp` via `bash`):
{{entries}}
```

每台启用主机占一行，格式紧凑：
`- <id> (<label>): <description> [default_cwd: <default_cwd>, permission: <permission>]`

若条目总长度超出预算，按顺序截断并附注剩余数量。

### 5.6 权限与审批集成（`zenagent/app/permissions.py`）

在 `PermissionGate.assess` 中为 `ssh_exec` 和 `ssh_transfer` 增加明确判定规则（保持既有优先级顺序）：

1. **灾难性命令拦截（最高优先，硬 `refuse`）**：
   - `ssh_exec` 的 `command` 复用 `dangerous_command_reason(command)` 检查。若命中（如 `rm -rf /`、`shutdown`、`mkfs`、`dd of=/dev/...` 等），除非显式 `--allow-dangerous`，否则一律硬拒绝，即使主机 `permission == "auto"` 或会话在 `auto` 模式。
2. **只读/计划模式拦截**：
   - `ssh_exec` 与 `ssh_transfer` 均不属于 `READ_ONLY_TOOLS`；在 `plan` / `--read-only` 模式下直接拒绝。
3. **本地路径凭证保护（针对 `ssh_transfer`）**：
   - `upload` 时对 `local_path` 调用 `safety.classify_read_path` 检查系统级受保护凭证路径（`~/.ssh`、`.aws`、`.kube` 等），命中则**硬拒绝（`refuse`）**；不额外拦截项目内 `.env`，也不改动全局 `safety.py`；
   - `download` 时对 `local_path` 检查工作区外写入（`outside`）与受保护路径写入，沿用现有确认/拒绝策略。
4. **破坏性命令二次确认（针对 `ssh_exec`）**：
   - 抽取不依赖本地路径的远端破坏性命令子集检查（如 `sudo`、`git reset --hard`、`git push --force`、`curl | sh` 等，不套用依赖本地工作区的 `_recursive_rm_reason`）。
   - 在会话处于 `ask`（默认）模式时，即使主机 `permission == "auto"`，命中破坏性命令仍触发 `confirm`；会话处于 `auto`（`--yes`）模式时放行，与本地 `bash` 行为一致。
5. **主机级权限策略与审批目标（`tool_target`）**：
   - 若目标主机 `id` 不存在或未启用：直接拒绝（返回错误，不弹审批）。
   - 若主机 `permission == "auto"`（且未命中上述灾难/破坏性/路径检查）：`assess` 返回 `allow`（在交互与 headless 无 `--yes` 模式下均直接放行，尊重用户对单台主机的显式自动授权）。
   - 若主机 `permission == "ask"`：
     - 在交互默认模式下弹出审批卡片/终端确认，预览清晰显示目标主机与操作，例如：`ssh:lingqiai: docker ps` 或 `ssh:lingqiai: upload ./dist -> /srv/lingqiai/dist`；
     - 在 headless 无 `--yes` 模式下拒绝，提示传入 `--yes` 或将主机权限设为 `auto`；
     - 会话级授权键（`"Always allow"`）：与 `permissions.py` 中 `bash` 现行策略保持一致，`ssh_exec` 按**精确命令匹配** `ssh_exec:<host>:<command>`（避免命令拼接 `&&` / `;` 绕过审批）；`ssh_transfer` 按 `ssh_transfer:<host>:<direction>`。
   - 在会话处于 `auto` 模式（`--yes` / Auto 模式）时：对于 `permission == "ask"` 的主机，遵循会话 `auto` 模式放行（与本地 `bash` 一致）；灾难性命令和受保护凭证上传仍保持硬拒绝。

### 5.7 CLI 管理命令（`zenagent/cli/sshcmd.py`）

在 `zenagent/cli/main.py` 注册 `zen ssh` 子命令组（与 `zen mcp`、`zen projects` 并列）：

- `zen ssh` / `zen ssh list`：表格列出所有已托管主机（`id`、来源、连接目标、启用状态、权限、默认目录、备注），支持 `--json`。
- `zen ssh import [--config PATH]`：扫描 `~/.ssh/config` 并幂等导入，输出新增与已存在条目；支持 `--enable` 导入后直接启用。
- `zen ssh add <id> --host <hostname> [--user U] [--port P] [--identity PATH] [--proxy-jump J] [--cwd DIR] [--desc TEXT] [--permission ask|auto] [--enable]`：手动添加主机。
- `zen ssh edit <id> [--desc ...] [--cwd ...] [--permission ...] [--label ...]`：修改主机属性。
- `zen ssh enable <id>` / `zen ssh disable <id>`：启用或禁用主机（禁用时同时关闭对应的 ControlMaster 连接）。
- `zen ssh remove <id>`：删除主机记录（绝不修改 `~/.ssh/config`）。
- `zen ssh test <id>`：测试连通性并打印延迟或分类错误原因。

### 5.8 RPC 协议与 Desktop 设置页 UI

#### 后端 RPC（`zenagent/cli/rpc/ops_ssh.py` & `zenagent/cli/rpc/protocol/`）
参考 `SkillsOps` / `McpSettings` 模式，新增 `ssh` RPC 域（单入口 `op` 分发），并在 `protocol/` 定义完整类型、运行 `scripts/gen_rpc_ts.py` 更新 `wire.gen.ts`：
- `ssh` (`op: "list"`) → 返回 `{hosts, ssh_config_path, ssh_available, problem}`
- `ssh` (`op: "scan"`) → 扫描 `~/.ssh/config`，返回可导入候选列表（含是否已导入标记）
- `ssh` (`op: "import"`, `aliases?: string[]`) → 导入指定或全部扫描到的主机，返回更新后的列表与导入计数
- `ssh` (`op: "save"`, `host: SshHostInput`) → 新增或更新主机，并触发活跃 Runtime 刷新 SSH 工具与 prompt
- `ssh` (`op: "toggle"`, `id: string`, `enabled: boolean`) → 启用/禁用（禁用时清理 ControlMaster），触发 Runtime 刷新
- `ssh` (`op: "remove"`, `id: string`) → 删除记录并清理 ControlMaster，触发 Runtime 刷新
- `ssh` (`op: "test"`, `id: string`) → 异步测试连通性，返回 `{ok, latency_ms, message}`

#### Desktop UI（`desktop/src/ui/pages/SshSettings.tsx`）
- **入口**：在 `desktop/src/ui/pages/settingsNav.tsx` 的 `resources` 分组下新增 `ssh` 导航项（与 `skills`、`mcp`、`plugins` 并列），图标复用 `TerminalIcon` 或新增简洁服务器图标，中英文文案接入 `desktop/src/i18n/messages.ts`。
- **页面布局**（沿用 `McpSettings.tsx` / `SkillSettings.tsx` 的视觉规范与设计 tokens）：
  1. **顶栏操作区**：标题与说明 + 「从 `~/.ssh/config` 导入」按钮 + 「手动添加主机」按钮；若系统未检测到 `ssh` 可执行文件或配置文件损坏，顶部显示 `NoticeBanner` 提示。
  2. **主机列表**：每行展示启用开关、主机 `id` / `label`、来源徽章（`~/.ssh/config` / `手动`）、权限徽章（`需审批` / `自动放行`）、连接摘要（如 `user@host:port`）、用途备注与默认目录，右侧操作按钮：「测试连接」（内联显示延迟或错误）、「编辑」、「删除」。
  3. **导入弹窗 / 抽屉**：展示从 `~/.ssh/config` 扫描出的候选主机（默认勾选尚未导入的项），一键确认导入。
  4. **新增/编辑表单**：支持填写 `id`、`label`、来源（`ssh_config` 别名或 `manual` 完整参数）、用途备注、`default_cwd`、权限级别（`ask` / `auto`）、Host Key 策略与连接超时。
  5. **空状态**：未配置任何主机时，提供明显的「扫描 `~/.ssh/config` 导入」主 CTA 与「手动添加」次按钮。

---

## 6. 留给实现者的细节（What's Left to the Builder）

以下细节无需再回溯确认，实现者在编写计划和代码时按项目既有惯例自行决定：
- `ssh_exec` / `ssh_transfer` 工具描述文本（`zenagent/prompts/blocks/tools/ssh_*.md`）的具体措辞与字符预算调优。
- ControlMaster socket 目录在 macOS/Linux 上与 `TMPDIR` 长度限制的具体路径构造方式（确保路径长度 < 90 字节且权限 `0700`）。
- Desktop `SshSettings.tsx` 内部子组件拆分（如列表行、编辑表单、导入面板）以及 CSS Module 样式组织（确保通过 `scripts/check-desktop.sh` 全部样式检查）。
- 单元测试的 mock 策略（例如用假 `ssh`/`scp` stub 脚本或 mock subprocess 测试超时、取消、ControlMaster 参数、错误归类与审批拦截）。
- RPC 状态同步的细节（如何在 `RpcServer` / `Slot` 之间广播 SSH 配置变更给当前会话的 `Runtime`）。
