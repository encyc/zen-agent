# 工具与权限

## 内置工具

| 工具 | 能力 | 默认权限 |
|---|---|---|
| `read_file` | 读文本；默认 1000 行/次，可用 `offset`/`limit` 续读（硬上限 5000 行）；`line_numbers` 输出行号 | 只读，免确认 |
| `read_image` | 看图：png/jpeg/gif/webp，按 magic byte 判断（不看扩展名），单张 ≤5MB；把图片本身作为图片块返回给模型，不支持图片的模型收到占位文字 | 只读，免确认 |
| `write_file` | 覆盖写文件；拒绝用"截断的 read 页"回写（防数据丢失）；保留既有文件的可执行位 | 需确认 |
| `edit_file` | 唯一匹配替换（old→new）；`replace_all` 可替换全部匹配 | 需确认 |
| `list_dir` | 列目录（标记目录/文件） | 只读 |
| `bash` | 执行命令（非交互环境、`cwd`、`async` 后台作业），禁止危险模式 | 需确认 |
| `wait` | 等待后台作业并取回结果：`bg_N`（`bash async`）与 `task_N`（`task async`，返回完整子代理信封与花费）；对还在跑的子代理会带进展快照（轮次、已耗时、最后工具与最后一段文本、转录路径），够判断该继续等、收窄任务还是停掉；`action="kill"` 按 `task_N` 停掉一个后台子代理（先温和、到点硬取消），返回它的中止信封（只读、串行） | 只读 |
| `task` | 把自包含子任务交给子代理（独立上下文/转录与成本，深度 1）；子代理的工具面跟随会话权限模式——auto 继承主 Agent 激活工具（黑名单除外），其他模式只读；`async: true` 立即返回 `task_N` 任务号后台并发跑（**会话级寿命**：压缩/undo/fork/clear 不打断在途 child，ESC 只中止同步 child；工具面与模式在派发时冻结——此后降级不中止在途 worker；默认没有时长上限，只能由 `wait action="kill"` 或可选的 `[task].timeout_s` 停下）；`model` 为该子代理指定模型（裸 id 或 `provider/id`，撞 id 时报错列出限定写法）；worker 信封带 `files_touched` 清单（bash 侧写入不可见）；父上下文只收 `<task-result>` envelope | 只读，免确认 |
| `ask` | 向用户发起结构化提问（1–5 题、每题 2–6 个选项，`header`/`multi`/`recommended` 可选）；只有当前端注册了交互 handler 时才弹对话框，否则降级为「按最保守选项继续」 | 只读，免确认 |
| `glob` | 按模式找文件；`limit`（默认 500）、`include_hidden`（.git 永远跳过）、默认跳过根 `.gitignore` 命中的路径（`include_ignored` 可关）、`sort=path|mtime` | 只读 |
| `grep` | 正则搜内容（忽略二进制/大文件）；按文件分页：每页 20 个文件 × 每文件 20 条，`skip` 续页 | 只读 |
| `list_sessions` | 列历史会话（id 是文件名 stem、标题、消息数、日期、项目、fork 来源）；默认本项目，`all` 跨项目 | 只读 |
| `search_sessions` | 正则搜会话正文；按**会话**聚合并分页（`skip` 数会话，每页 20 个）；`include=conversation/tools/all` 逐级升级，某档零命中时直接报出能命中的下一档 | 只读 |
| `read_session` | 按 id 读一个会话，按消息号分页（`offset` 就是列表/搜索里的 `#N`，页尾给 `next_offset`）；thinking 永不返回 | 只读 |
| `web_search` | 联网搜索，返回标题/URL/摘要（DeepSeek → Tavily → Brave → Bing → DuckDuckGo） | 只读，免确认 |
| `fetch` | 抓取 URL 并转成可读文本（优先 article/main、去页面 chrome，12k 字符上限；可选 `timeout_s` 1–45s；`details.method` 报告抽取方式） | 只读，免确认 |
| `read_skill` | 读本地 SKILL.md 正文 | 只读 |
| `lsp` | 语义代码查询（需要外部 server）：`diagnostics` / `symbols` / `references` / `definition` / `rename`（返回 workspace edit，不落盘）；缺 server 时动作报错而不是工具消失 | 只读 |
| `github` | 只读 GitHub 集成（`gh` 存在才注册）：`pr_view` / `pr_diff` / `pr_checks` / `run_logs`（失败 job 日志） | 只读 |
| `checkpoint` | 标记探索起点（`goal`）；之后可用 `rewind` 把这段探索从模型上下文里替换掉 | 只读 |
| `rewind` | 用 `report` 替换 checkpoint 之后的探索上下文；只影响请求投影，磁盘 transcript 保留全量历史 | 只读 |
| `todo` | 会话级任务清单（phases / 按内容寻址 / 9 个 op）；状态写 `<session>.todo.json`，不碰工作区（plan/`--read-only` 下也会写这个会话 sidecar） | 只读 |
| `memory` | 读一条项目记忆（4-hex id）或按关键字检索，内容来自 `<项目根>/.zenagent/memory/`。**仅当项目开启记忆时注册** | 只读，免确认 |
| `memory_write` | 新增/更新/删除项目记忆（决策与原因、约定、反复踩的坑）；每次改动追加进 journal。**仅当项目开启记忆时注册** | 需确认 |

三个会话工具的**数据源是 Runtime 的项目根**，不接受任何文件路径参数：会话文件在
`~/.zenagent/projects/<key>/sessions/`，那是权限门里的 `protected` 类，带路径参数会在第一次
调用就被拦。`id` 只作为 stem 和列表输出比对，永远不会被拼进路径（`../../secrets` 之类只是
匹配不到任何会话）。三个工具都**永不写盘**：列表走 `SessionIndex(cache=False)`，不落
`_index.json`。

每个工具还声明一个能力级（`AgentTool.approval = "read" | "write" | "exec"`）：
权限门读声明决定「plan 是否放行 / 是否需要确认」，而不是维护一份硬编码工具名表；
没声明的工具按 `exec` 处理（最保守）。MCP 工具如果服务器声明了
`annotations.readOnlyHint`，也会被当成 `read`。

装配层还有两个声明位（内核只声明、`ToolRegistry` 决定是否暴露）：
`hidden` 的工具永不进 prompt / 模型可调用集；`default_inactive` 的工具默认不暴露，
可由前端或配置激活。热更新（`/reload`、MCP 后补连接、扩展变更）都走
`Runtime.reconcile()` / `reconcile_async()` 这一条路径，工具集合变化只重建一次 prompt。

工具签名是：

```python
async def execute(tool_call_id, args, abort, on_update=None) -> ToolResultAgent
```

- `abort`：长任务（bash）可提前退出。
- `on_update`：流式部分结果（bash 用它推送运行中输出，TUI 工具卡实时显示）。
- 返回值里 `content` 给模型，`details` 给 UI/日志。

## 运行模式（plan / ask / auto）

启动由 `--mode` 决定（`--yes`→auto、`--read-only`→plan 只是兼容映射，显式 `--mode` 优先）；
会话中 `/mode` 切换，下一次工具调用立即生效；TUI 状态带显示当前模式。

| 模式 | 写/执行工具 | 说明 |
|---|---|---|
| `plan` | 拒绝 | 只读调研；system prompt 要求先调研并给出计划 |
| `ask` | 需确认 | REPL 终端 `[y/n/a]`；TUI 审批框（y/a/n，120s 超时=拒绝）；headless 默认拒绝 |
| `auto` | 全部放行 | 写/执行与三类风险档（destructive / protected / outside）都不再确认，headless 同样放行；**唯一例外是读凭据路径**（见「路径围栏」）；灾难命令仍拒绝（`--allow-dangerous` 可再放行）；`[tools] deny` 永远优先；system prompt 会告诉模型直接执行、不要请示 |

优先级：危险命令、`[tools] deny`、plan、`--read-only` 属于**策略层**，优先于 auto 和会话内
"always allow"。`PermissionBroker` 先跑 `PermissionGate.policy_refusal`，只有 ask 才弹确认。

**"always" 的记忆粒度是目标，不是工具**：文件类工具按解析后的路径记
（`write_file:/abs/x.py` 不会放行 `y.py`）；目录授权覆盖**该目录的直接子项一层**，
不覆盖更深层，也不跨工具泄漏。`bash` 按**完整命令**记（`git status` 不覆盖
`git status --short`、多行脚本或 `git status && …`；安全 > 少问一次）。没有自然目标的
工具才按工具名记；有自然目标但参数为空时不会退化成工具级放行。审批框会显示这次
"always" 实际授权的目标。

## 路径围栏与风险确认

写类工具的 `path` 先 `expanduser()`（`~`）再 `resolve()`（跟随符号链接），然后按
workspace 判定；workspace = 项目根（最近 `.git`，否则 cwd，与 project 规则一致）。

| 风险 | 触发 | 交互式 | headless |
|---|---|---|---|
| `outside` | 解析后不在 workspace 内 | 弹确认，带 `⚠ outside workspace`（auto 不弹） | 拒绝，提示 `--allow-outside PATH`（auto 放行） |
| `protected` | 目标是 `~/.zenagent/**`、`~/.ssh`、`~/.aws`、`~/.config/gcloud`、`~/.kube`、`~/.docker/config.json`、`~/.git-credentials`、`~/.netrc`、`~/.npmrc`、`~/.pypirc` 或 `id_rsa*`/`id_dsa*`/`id_ecdsa*`/`id_ed25519*`/`*.p12`/`*.pfx` | 弹确认，带 `⚠ protected path`（auto 不弹） | 拒绝，提示 `--allow-protected`（auto 放行） |
| `destructive` | bash 命中破坏性命令（见下节） | 弹确认，带 `⚠ destructive command`（auto 不弹） | 拒绝，提示 `--allow-destructive`（auto 放行） |

- `/tmp` 与系统临时目录默认放行，避免临时文件也弹窗。
- **读也走这道围栏，但范围更窄**：`~/.zenagent` 里只有密钥与状态要确认——`settings.json`、
  `config.toml`、`keys/`、`mcp.json`、`projects/`（会话与备份）、`sessions/`、`automations/`、
  `logs/`，以及 `~/.zenagent` 目录本身（列目录/`grep` 会碰到密钥名）；`skills/`、`commands/`、
  `agents/`、`themes/` 可以直接读，模型需要知道本机装了什么。**写**仍然整棵 `~/.zenagent`
  受保护。读围栏在 **auto 下也不降级**：读是静默的，读到的内容能经 `fetch` 外传。
- **ask / `--yes` 之外，confirm 级风险只有 auto 会放行**（读凭据除外：auto 下仍确认）；
  `--yes` 只是等价于 `--mode auto` 的兼容写法；想留在 ask 又少弹某类确认，用单项放行
  （见下一条）。
- `[tools] allow` 与工具级 always 不能绕过风险判定；能放行的只有：目标的会话级 always、
  `--allow-outside PATH` / `--allow-destructive` / `--allow-protected`（只对写生效）、
  `[safety]` 全局配置里的对应项、以及 auto 模式本身（读凭据除外）。
- 项目内 `.env` 等日常文件不受保护（改 `.env` 是正常开发）；受保护清单在 `zenagent/app/safety.py`，
  按调用时的 `HOME` 解析（便于测试与容器）。
- 配置放行项**只允许写在全局层**：项目层出现 `[safety]` 会启动即报错，避免仓库给自己开权限。
- bash 的破坏性识别是 **best-effort**：命令内先 `cd`、变量拼接、子 shell 无法可靠判断；
  真正的兜底要等部署层隔离。

## 快照与 /restore

每次成功的 `write_file` / `edit_file` 在写入前把旧内容存进**项目级**快照日志：

```
~/.zenagent/projects/<project-key>/backups/
  manifest.jsonl                  # 每条：run / turn / path / after sha256 / 是否跳过
  blobs/<sha256[:2]>/<sha256>     # 旧内容，按内容寻址去重；目录 0700、文件 0600
```

- 恢复单位是**一次 run**（一次用户 prompt 触发的整段执行，含中间多个工具轮次）；
  `/restore` 恢复最近一次，`/restore list` 列最近 10 次，`/restore <n>` 恢复列表第 n 次。
- 恢复前校验当前文件哈希等于 agent 写后的哈希：**用户之后手动改过的文件会跳过并报告**，
  不覆盖；没有 force 选项。
- 单文件超过 `[backup] max_file_bytes`（默认 2 MiB）时只记一条"跳过"，工具结果里会写明该文件不可恢复。
- bash 的 `rm`/`mv` 不在快照范围内；只有文件工具的写入有快照。
- `/undo` 只回退会话记录，`/restore` 只回退文件。完整回退一次操作：先 `/restore`，再 `/undo`。

## 权限判定顺序

`PermissionGate.check(tool_name, args, tool=None)`（`zenagent/app/permissions.py`，
`zenagent/cli/permissions.py` 是兼容导入）。`tool` 为解析后的 `AgentTool`
时，其 `approval` 声明优先；`tool=None`（直接按名字调用）时退回
`READ_ONLY_TOOLS` 名表。

`check()` 先调用 `assess()` 得到三档判定（`allow` / `confirm` / `refuse`）：

```
assess()（固定顺序）
灾难命令          ──> refuse（除非 --allow-dangerous）
deny 模式命中      ──> refuse
plan / --read-only ──> refuse（非只读工具）
破坏性 bash 命令   ──> confirm(destructive)
受保护路径写入     ──> confirm(protected)
workspace 外写入   ──> confirm(outside)
其余               ──> allow
```

`confirm` 的处理：

```
目标已在会话内被 always 放行 / CLI、全局配置显式放行？ ── 是 ──> 允许
   │否
交互式前端？ ── 是 ──> 确认（REPL 提示 / TUI 审批框，带风险标签）
   │否
拒绝（原因里点名需要的 flag）
```

`allow` 时继续旧流程：allow 模式 → 放行；只读工具 → 放行；目标已授权 → 放行；
auto / `--yes` → 放行；交互式 → 确认；否则拒绝。

关键点：

1. **allowlist 救不了危险命令**：`allow = ["*"]` 也不能放行 `rm -rf /`（auto 也不行，
   只有 `--allow-dangerous` 可以）。
2. `--read-only` 下，`write_file`、`bash` 等写/执行工具全拒；
   `read_file/read_image/grep/glob/list_dir/web_search/fetch/read_skill` 放行；
   MCP 里声明了 `readOnlyHint` 的工具也放行，其余 MCP 工具仍拒绝。
3. 拒绝不是异常：工具调用收到 `is_error=True` 的结果，模型能看到原因并调整。
4. 交互模式下 REPL 会问 `allow? [y/N]`；headless 没有交互，默认拒绝。
5. `ask` 是唯一会确认的档：普通写/执行和三类风险都走 `confirm`；`auto` 在 `assess()`
   里直接把 `confirm` 档降级为 `allow`，只剩策略层的拒绝。

## 工具结果的形状

```python
ToolResultAgent(
    content=[TextContent(text="...")],  # 发给模型
    details={"path": "..."},            # 只给 UI/日志
    is_error=False,
    terminate=False,                    # True 表示这一轮后结束 run
)
```

- 参数解析失败：`is_error=True`，内容为 "arguments are not valid JSON"。
- schema 校验失败：`is_error=True`，错误里带字段路径（`arguments.text: expected string`）。
- 工具抛异常：loop 捕获，`is_error=True`，异常文本截断到 500 字符。
- **命令退出码不改变 `is_error`**：`bash` 非零退出、超时、被中止都返回普通结果
  （正文里写 `exit code: N`，带 `timed_out`/`aborted` 的 details），模型看到的是信息而不是错误。
  界面上则由 `views.settle_tool_status()` 从 details 推出**展示状态**：
  `timed_out`（超时被杀）、`interrupted`（中途被中止，或外部信号导致负退出码）、
  `error`（真正的工具错误）、其余 `ok`——所以 `grep` 退出 1 仍然显示为正常结果，
  而 `exit code: -9 … [timed out after 120s]` 不会再画成一个绿点。
- 并行执行时，所有结果按 assistant 请求顺序写回，`id` 一一对应。
- `read_image` 的 content 是 `[TextContent, ImageContent]`：图片块不参与文本预算，`apply_result_budget` 原样保留。
- 所有结果（含 MCP/扩展）在写回前统一过内核结果预算：单行 >2000 字符中间截断，
  文本 >40 KB 保留头尾并附截断提示；详见[工具内核](../internals/tools-internals.md)。

## 危险命令与破坏性命令

bash 命令分两档，都在权限门里判定：

**灾难级**（`dangerous_command_reason`）：根路径递归删除、fork bomb、`mkfs`、`dd` 写块设备、
`chmod -R 777 /`、关机/重启。默认直接拒绝，`--yes` 也不放行；只有显式 `--allow-dangerous` 放行。

**破坏性**（`destructive_command_reason`）：`git reset --hard`、`git clean -fdx`、
`git checkout -- .`、`git restore .`、`git stash drop|clear`、`git push --force`、`sudo …`、
`curl|wget … | sh`、解析后落在项目外/祖先目录的 `rm -rf`（`rm -rf ./build` 不触发）、
`find -delete` / `-exec rm`、`truncate -s 0 …`、`shred …`、`dd of=<文件>`。
ask 模式弹确认；auto 直接放行；非交互 ask 拒绝并提示 `--allow-destructive`
（`--allow-dangerous` 同样覆盖这一档）。

两条判定分别在 `zenagent/app/permissions.py` 与 `zenagent/app/safety.py`；命令解析是启发式，
不是 shell 隔离。

## 源码对照

- 工具实现：`zenagent/tools/{fs,bash,search,web}.py`，清单 `zenagent/tools/__init__.py::ALL_TOOLS`
- 权限：`zenagent/app/permissions.py::PermissionGate`（`assess`/`check`）、`PermissionBroker`、
  `zenagent/app/modes.py`（`resolve_mode`/`mode_prompt_note`）、`READ_ONLY_TOOLS`、`dangerous_command_reason`
- 风险模型：`zenagent/app/safety.py`（`GuardPolicy`、`Verdict`、`classify_write_path`、
  `destructive_command_reason`）
- 快照与恢复：`zenagent/app/sessions/journal.py`（`SnapshotJournal`）、`zenagent/app/commands/restore.py`
  （`/restore` 命令核心）、`zenagent/project.py::project_backups_dir`
- 对应测试：`tests/test_safety.py`、`test_journal.py`、`test_restore.py`
- 校验：`zenagent/agent/validate.py::validate_arguments`
- 执行与错误隔离：`zenagent/agent/loop.py`（工具 round）
- 对应测试：`tests/test_tools_fs.py`、`test_tools_bash.py`、`test_tools_search.py`、`test_tools_web.py`、
  `test_permissions.py`、`test_modes.py`、`test_app_permissions.py`、`test_tui_approval.py`、`test_validate.py`
- `web_search` 的 provider 链与配置见 [`docs/internals/web-search.md`](../internals/web-search.md)：有 `DEEPSEEK_API_KEY` 时默认走 DeepSeek，无 key 时退到 Bing/DuckDuckGo；顺序可用 `ZENAGENT_SEARCH_PROVIDERS` 覆盖。
- `/search` 查看 provider 状态，`/search <query>` 手动跑一次。
- 搜索走的是"压空白 + 长度上限"，**不改写原文**（与 omp 一致）；剥 markdown 会吃掉代码里的 `# comment`。
