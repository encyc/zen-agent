# 配置与目录

## 目录布局

```
~/.zenagent/                     # 机器级（全局层，不进 git）
├── config.toml          # 模型/默认值/自定义 provider/扩展/工具策略（手写）
├── settings.json         # API key 与 UI 偏好（应用写，0600）
├── mcp.json             # MCP servers
├── keybindings.json     # 键位（可选）
├── skills/<name>/SKILL.md        # 用户级 skills
├── commands/<name>.md            # 用户级提示词模板
├── sessions/*.jsonl              # legacy 会话（只追加）
├── projects/<key>/sessions/      # 按项目隔离的会话
├── projects/<key>/backups/       # 按项目的写入快照（/restore 用）
├── logs/crash-*.log              # 崩溃日志
├── history                       # REPL 历史
└── metrics.jsonl                 # （--metrics 指定时）

<项目根>/.zenagent/              # 项目级（可提交，团队共享）
├── config.toml          # 全局 config.toml 的项目覆盖层（可选）
├── mcp.json             # 项目 MCP server 定义（可选）
├── skills/<name>/SKILL.md        # 项目级 skills
└── commands/<name>.md            # 项目级提示词模板
```

项目根 = 从 cwd 向上最近的含 `.git` 的目录（worktree 的 `.git` 文件也算；非 git 目录就是 cwd 本身）。
项目级 `{config.toml,mcp.json,skills,commands}` 优先于用户级（同名时项目赢，加载规则见下）。

## settings.json（API key 与偏好）

由应用写入，**不要手改**：`/settings` → `Model API keys…` / `Search API keys…` /
`Search provider…` / `Theme…` / `Language…`。模型和 web 搜索共用这一个 store，设一次两边都生效。

```json
{
  "version": 1,
  "api_keys": {"DEEPSEEK_API_KEY": "…", "TAVILY_API_KEY": "…"},
  "prefs": {"search_provider": "deepseek", "theme": "auto", "language": "auto"}
}
```

`prefs.theme` 是界面外观（`auto` / `dark` / `light`，见 [TUI § 外观与主题](tui.md#外观与主题)）；
优先级 `--theme` > `prefs.theme` > `auto`。`auto` 用终端 `COLORFGBG` 判断背景亮暗，
缺失或无法解析时回退 dark。

`prefs.language` 是界面语言（`auto` / `en` / `zh`，见 [界面语言](i18n.md)）；优先级
`--lang` > `prefs.language` > `ZENAGENT_LANG` > `LANG`/`LC_ALL`/`LC_MESSAGES` > en。
`auto` 跟系统 locale，`zh*` 归一成 `zh`。

- 权限 `0600`、目录 `0700`；写入是"临时文件 + rename"，断电不会留下半截文件；
- **设置里的 key 优先于环境变量**（应用里显式设的赢），env 仅作兜底（CI/headless）；
- 文件损坏不会被静默重置：`zen doctor` 的 `secrets` 行会报出来，key 仍从 env 兜底；
- 老版本误写在 `config.toml` 里的 `*_API_KEY="…"` 会在启动时自动迁进来（原文件不删）。

## config.toml（全局层 + 项目层）

默认读取两层：先 `~/.zenagent/config.toml`（机器级），再 `<项目根>/.zenagent/config.toml`
（项目级，可提交），合并后生效；任一层缺失就只用另一层，都缺失就是默认配置。显式传
`load_user_config(path=...)`（嵌入调用/测试）时只读该文件，不叠加项目层。

```toml
# ~/.zenagent/config.toml（全局层）
default_model = "deepseek/deepseek-flash"   # 必须写 provider/模型名

# 1) 只覆盖内置 provider 的地址/密钥来源
[providers.deepseek]
base_url = "https://mirror.example/v1"
api_key_env = "MY_DEEPSEEK_KEY"

# 2) 完全自定义 provider + 模型
[providers.custom.local]
name = "Local Gateway"
base_url = "http://127.0.0.1:8080/v1"
api_key_env = "LOCAL_API_KEY"
adapter = "openai-completions"      # 也支持 anthropic-messages / openai-responses / google-generative-ai

[[providers.custom.local.models]]
id = "my-model"
context_window = 32768
max_tokens = 4096
reasoning = false
supports_vision = true
cost = { input = 0.1, output = 0.2, cache_read = 0.01 }
compat = { thinking_format = "deepseek", supports_reasoning_effort = true }
default = true                       # 可选：该 provider 的默认模型

# 3) 扩展与工具策略
extensions = ["~/work/my-extension.py"]

[tools]
allow = ["read_*", "grep"]           # fnmatch：免确认
deny = ["write_file"]                # fnmatch：永远拒绝
```

项目层最小示例（`<项目根>/.zenagent/config.toml`，随仓库提交）：

```toml
default_model = "deepseek/deepseek-flash"   # 必须写 provider/模型名

[providers.deepseek]
base_url = "https://team-mirror.example/v1"   # 同 id 整条覆盖全局定义（内层不合并）
api_key_env = "TEAM_DEEPSEEK_KEY"             # 所以需要用的键要在这里写全

extensions = ["./tools/team_extension.py"]    # 相对本文件目录（.zenagent/）解析

[tools]
allow = ["apply_patch"]                       # 追加到全局 allow
deny = ["git_push"]                           # 追加到全局 deny；不能移除全局 deny
```

合并规则（全局在前，项目层在后）：

| 键 | 规则 |
| --- | --- |
| `default_model` | 项目层非空则覆盖全局 |
| `[providers.<id>]` | 按 provider id 合并；同 id 由项目层**整条**覆盖，其他 id 保留 |
| `[providers.custom.<id>]` | 同上（按 id 合并，同 id 项目层整条覆盖） |
| `extensions` | 追加：全局在前、项目在后，都保留；相对路径按**各自配置文件所在目录**解析 |
| `[tools] allow` | 追加并去重保序（全局 + 项目） |
| `[tools] deny` | 并集去重保序；项目层只能加严，**不能放宽**全局 deny |
| `[safety]` | **仅全局层**；项目层出现即报错（仓库不能给自己开权限） |
| `[backup]` | **仅全局层**；同上 |
| `[limits]` | **仅全局层**；同上（仓库不能放大所跑机器的提示词预算） |

规则：

- 未知字段、类型错误都会**启动即报错**（不会静默忽略），错误信息带文件路径（项目层报项目文件路径）。
- 自定义 provider 覆盖同 id 的内置 provider 时给 warning。
- 密钥**不能**写进 config.toml，只能通过 `api_key_env` 指环境变量（值来自 env 或
  `~/.zenagent/settings.json`）。
- **项目层会进 git**：只放可共享配置，不要放密钥、账号、个人绝对路径。

### [memory]（全局层 + 项目层）

```toml
[memory]
enabled = true     # 本项目启用项目记忆
```

**项目记忆默认关闭**：不开就不注册 `memory`/`memory_write` 两个工具，也不往 system prompt
注入 `## Project memory` 索引块——模型看不到这个功能存在。存储目录
`<项目根>/.zenagent/memory/` 与 `/memory` 面板、桌面右栏面板不受影响，条目始终可读可改。

与 `[safety]` 相反，这个段**允许写在项目层**：要不要给某个仓库留记忆，是仓库自己的决定，
写进 `<项目根>/.zenagent/config.toml` 就能随 clone 一起走。

优先级（高到低）：

1. `--memory` / `--no-memory`：单次运行；
2. `settings.json` 的 `prefs.memory`（键是 `project_key`，例如
   `{"zen-agent-a1b2c3d4": true}`）：本机覆盖，桌面/TUI 设置页的开关写这里；
3. 项目层 `[memory] enabled`；
4. 未声明 → 关闭。

"关掉"的意思只是模型不再读写：已有条目不会消失，面板顶部会提示还有多少条未启用。

### [task]（仅全局层）

子代理（`task` 工具）的预算，默认值如下：

```toml
[task]
timeout_s = 0                     # 可选的墙钟看门狗（秒），0 = 默认关闭
keep_transcripts = 64             # 每个会话保留的 sidecar 转录条数
max_transcript_bytes = 33554432   # 保留转录的总字节数（32 MiB）
max_transcript_file_bytes = 8388608  # 单条转录超过 8 MiB 就截断并标记
```

- **仅全局层**：和 `[safety]` / `[backup]` 同规则，项目层出现 `[task]` 启动即报错——被检出的仓库
  不能给自己调大预算。
- **子代理没有轮次、花费或时长上限。** 它跑到自己停下、父 agent 用 `wait action="kill"` 停掉它，
  或被原地打转的守卫打断为止。时钟分不清「慢」和「卡住」，所以默认不看时钟。
- `timeout_s` 是**可选**的墙钟看门狗，默认 `0`（关闭）。设成正数后，到点子代理被温和中止
  （wind down），信封报 `status="truncated" reason="timeout"`。留着它是给无人值守场景当保险丝。
- `max_turns` / `max_cost` 已在 0.15 移除：写在文件里不会报错，只忽略并警告一次。
- 各键都会在加载时校验：负数、布尔值、类型不符都会报错并指出 `task.<key>`；`timeout_s` 接受 0
  （关闭），其余必须是正数。
- 子代理的工具面跟随会话权限模式：auto 模式继承主 Agent 的激活工具集（黑名单除外），其他模式只拿
  只读工具（见[工具与权限](tools-permissions.md)）。

### [limits] 与参数页（仅全局层）

提示词 / 主循环的预算值，桌面设置「参数与预算」页读写的就是它们；手写等价：

```toml
[limits.skills]
max_index_bytes = 12288        # 系统提示里技能索引的总大小上限（超出先缩 hint，仍超出就只列名字，再超出才 "more skills omitted"）
description_chars = 90         # 每条 routing hint 的字符上限（首句 + 触发子句，按子句边界截断）
max_body_bytes = 32768         # 单次 read_skill / /skill: 注入正文的上限，超出截断并标注

[limits.context]
max_context_bytes = 32768      # AGENTS.md / CLAUDE.md 注入上下文的总大小上限
compact_threshold = 0.85       # 上下文用到窗口这一比例时触发自动压缩

[limits.agent]
loop_guard_threshold = 5       # 连续几批完全相同的工具调用后打断这次 run
max_result_bytes = 40000       # 单个工具结果超过即只留头尾（全文可溢出到 artifact）

[limits.tools]
shell_max_output_bytes = 30000 # bash 输出保留量，超出只留头尾并标注
```

- **仅全局层**：项目层出现 `[limits]` 启动即报错——被检出的仓库不能放大它所跑机器的提示词预算。

### `[zen]` 与 `[swarm]`（已删除）

0.15 删除了 zen 与 swarm 两个工作区模式，coding 是唯一形态。两个表已退役：写在
`~/.zenagent/config.toml`（或项目层）里不会报错，解析时被忽略，并按表各警告一次；
设置页不再列出它们。旧版本留下的值可以手工删掉，不删也不影响启动。
- 每个键加载时校验范围，越界/类型错误启动即报错（不会静默 clamp）。
- 生效时机分两档，参数页会逐项标注：**立即**（技能索引/正文、loop 护栏、bash 输出，
  `apply_limits()` 热替换）与**新会话**（上下文注入、压缩阈值、工具结果预算）。
- 「恢复默认」= 从文件里删掉这个键，上游改默认值时会跟着走。
- `--no-skills` / `--no-context-files` / `--no-auto-compact` 仍然只覆盖本会话，
  参数页会以"本会话被 … 覆盖"如实标注。
- **主循环没有轮次或花费上限**（`max_turns` / `max_cost` 在 0.15 移除，旧键忽略并警告一次）：
  一次 run 只在模型自己停下、provider 失败、工具要求结束、输出被反复截断，或
  `loop_guard_threshold` 判定原地打转时结束。

### [safety] 与 [backup]（仅全局层）

```toml
[safety]
allow_outside = ["~/scratch", "/tmp/work"]  # 允许写 workspace 之外的这些路径
allow_destructive = false                   # 放行破坏性 shell 命令
allow_protected = false                     # 放行受保护路径的写（读凭据不降级，仍需交互确认）

[backup]
enabled = true
max_file_bytes = 2097152                    # 单文件超过 2 MiB 不存内容
keep_runs = 50                              # 每个项目保留最近 50 次 run 的快照
```

- 这两个表的值会放宽安全边界，所以**只认全局层**：项目层（会进 git）出现
  `[safety]` / `[backup]` 时启动即报错，并提示把配置移到 `~/.zenagent/config.toml`。
- `allow_outside` 的相对路径按配置文件所在目录解析，`~` 展开；目录条目覆盖其下所有路径。
- CLI 的 `--allow-outside PATH` / `--allow-destructive` / `--allow-protected` 与配置取并集
  （flag 只能加、不能减）。
- `[backup] enabled = false` 时文件工具不再写快照，`/restore` 会提示不可用。

## mcp.json（全局层 + 项目层）

```json
{
  "servers": {
    "files": {"command": ["npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
    "remote": {"url": "https://example.com/mcp", "headers": {"authorization": "Bearer ..."}}
  }
}
```

同样读两层：`~/.zenagent/mcp.json`（全局）→ `<项目根>/.zenagent/mcp.json`（项目）。
按 server 名合并，**同名 server 项目层整条覆盖**，不同名的全局 server 保留；两层都缺失
即没有任何 server。CLI 显式传 `--mcp-file PATH` 时只读该文件，不叠加项目层。

项目层要进 git：只放 command/url/非敏感 env，**不要放 token**；需要凭据的 server
把 header/密钥放全局 `~/.zenagent/mcp.json`（不提交），或让 server 进程从环境变量读取。
详见 [MCP](mcp.md)。

## keybindings.json

```json
{"newline": "escape,enter", "submit": "enter", "abort": "c-c"}
```

只暴露安全可覆盖的三个动作；文件坏了回退默认值并 warning。

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `ZENAGENT_TOOL_DOCS` | 工具描述的形态。默认（`lean`）：每个内置工具一句话（≤140 字符，`zenagent/prompts/lean.py`），MCP 工具取描述首句；设为 `full` 还原 `zenagent/prompts/blocks/tools/*.md` 的完整文本（首次接触某工具、或需要长说明的 MCP server 时用）。 |
| `ZENAGENT_SANDBOX` | 进程级 OS 沙箱模式（`auto`/`workspace-write`/`read-only`/`off`），被 `--sandbox` 覆盖。 |

同一台机器、同一模型（`zai-coding-cn/glm-5.3-flash`）、空目录实测的 prompt 体积：
用户开口前 `lean` 21,370 tokens（其中 MCP 16,077），追加上关掉 MCP 后 4,129；
`--no-mcp --no-skills` 下 `lean` 4,129、`full` 5,764（29 个工具块全文多 1,635）。

## 优先级与加载顺序

1. 内置 catalog（`zenagent/catalog.yaml`）——17 个 provider，完整清单见
   [providers.md](../internals/providers.md#内置-provider-清单17-个)
2. `~/.zenagent/config.toml`（全局层）的 provider 覆盖 / 自定义 provider（覆盖内置会 warning）
3. `<项目根>/.zenagent/config.toml`（项目层）：标量/表覆盖，列表追加或并集（见上表）
4. CLI 参数（`-m`、`--thinking`、`--yes`、`--allow-outside` 等）最高

## 源码对照

- 解析与校验：`zenagent/config.py::load_user_config`、`_merge_user_configs`、`apply_user_config`、`_parse_custom_providers`
- 目录路径：`config_path`、`zenagent/project.py::find_project_root`/`project_config_path`/`project_mcp_path`/
  `project_backups_dir`、
  `zenagent/agent/session.py::sessions_dir`、`zenagent/skills.py::default_skill_roots`、
  `zenagent/templates.py::default_template_roots`、`zenagent/mcp/config.py`、`zenagent/cli/keybindings.py::keybindings_path`
- 安全相关解析：`zenagent/config.py`（`[safety]`/`[backup]` 与项目层限制）、
  `zenagent/app/sessions/journal.py::load_backup_policy`
- 对应测试：`tests/test_config.py`、`tests/test_catalog.py`、`tests/test_project.py`、`tests/test_journal.py`、
  `tests/test_skills.py`、`tests/test_templates.py`
