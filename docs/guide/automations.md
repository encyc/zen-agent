# 自动化任务（automations）

到点自动跑一轮 agent：每轮一个**全新的会话**，跑完把结论写在那里，随时可以打开继续聊。
调度器内置于 Zen 桌面应用的后端进程——**应用关了，任务就停**；关着的时候错过的任务，
下次打开时补跑最近一轮。

## 一条任务有哪些字段

| 字段 | 含义 |
| --- | --- |
| 标题（`--title`） | 唯一短名，列表与工具都用它或 id 找任务。 |
| 指令（`--prompt`） | 让 agent 干什么。原样进入提示词，不被改写。 |
| 项目（`--project`） | 在哪个目录里跑。默认当前项目；任务归属于它，跨项目请各建各的。 |
| 时间表 | 六种写法之一（见下）。 |
| 权限 | `auto`（默认，完全访问）或 `read-only`（只读），边界见下。 |
| 模型 / 思考 | 可选的 `--model provider/id` 与 `--thinking off..max` 覆盖。 |
| 超时（`--timeout`） | 每轮 wall-clock 预算，`30m` / `2h`，默认 30 分钟。到点直接 `abort()`。 |
| 次数上限（`--max-runs`） | 跑满 N 轮（或 `once` 跑完）后任务自动标记 `completed`。 |

## 六种时间表

```
every 5m                    # 每 5 分钟（对齐时钟边缘，不随上轮结束漂移）
daily 09:00
weekly mon-fri@09:00
monthly 1@10:00             # 或 last@10:00
once "2026-12-01 09:00"     # 超过一天没跑成 → expired，不补
cron "0 9 * * 1-5"
```

## 到期规则：一条规则推出四种结果

每个任务有一个起算点 `anchor_at`；"下一次"永远是锚点之后的第一个时间点，
错过的时间点就算到期。于是：

- 刚建、恢复、改过时间的任务等到下一个整点（锚点刚被设成现在）；
- 上一轮跑过了头、越过了下一个点 → 那个点作废，锚点挪到上轮结束（supersede）；
- 应用关着的时候错过 → 打开后补跑**最近**错过的一轮，更早的只计数不重放（catch-up）；
- `once` 晚点超过一天 → 不补，标记 `expired`。

正在跑的任务不会再排进队列；同一时刻只跑一轮，其余到期的排队，手动的排最前。

## 两档权限（无人值守的边界，照实写）

| 档 | 实际边界 |
| --- | --- |
| `auto` 完全访问 | 工作目录内外都能写；破坏性 shell（`rm -rf ./build`、改写 git 历史）照跑；凭证路径的**写**放行。**仍然拒绝**：指向 `/`、`~`、`*` 等的灾难性删除（需要 `--allow-dangerous` 的那一类）、命中全局 `[tools] deny` 的工具、**读取**受保护的凭证文件 |
| `read-only` 只读 | 只能读和分析，不能改文件、不能执行有副作用的命令 |

两档下 `ask` 都直接返回"没有交互界面"，模型按最保守的方案继续。无人值守没有人回答，
所以专用槽把一切需要确认的调用**当场拒绝**，不挂 120 秒等一张不会出现的确认卡。

## CLI

```
zen automations list [--all] [--json]      # 默认当前项目，--all 全部
zen automations show <id|标题> [--json]
zen automations add --title 日报 --prompt "跑取数脚本找异常" --daily 09:00 \
    [--project 目录] [--model M] [--thinking T] [--read-only] [--timeout 30m] [--max-runs N]
zen automations edit <id|标题> [--prompt … --daily 08:00 …]
zen automations enable <id|标题>            # 恢复：从当下重新起算
zen automations disable <id|标题>           # 暂停：正在跑的那轮照跑完
zen automations rm <id|标题>                # 删任务；你说话过的运行会话保留
zen automations history <id|标题> [--json]
zen automations run <id|标题>               # 立即跑一轮（见下）
```

定时只在桌面端发生。`zen automations list` 的输出里写明"desktop app"——CLI 用户能
建、改、看、手动跑，但按计划执行要开着 Zen 桌面应用。`zen daemon` 已退役：敲它只会
打印一句指向桌面应用的话，并顺手清掉旧版残留的 launchd/systemd 单元。

`run` 在桌面端的会话里立刻可见（同一进程的调度器接手）；在终端里是当场无头跑一轮：
新会话、同样的提示词包装、记同一份历史，并把锚点挪到开跑时刻，所以同一个时间点
不会被桌面端再跑一遍。

## agent 工具

会话里的模型有两个工具：`automations`（只读：list / show 本项目的任务）和
`automation_edit`（写：create / update / delete / run）。工具描述写明调度在桌面端；
`run` 在桌面端的会话里立刻可见，在终端里是当场无头跑一轮。

## 两个文件

都在 `~/.zenagent/automations/` 下，机器级（不分项目）：

| 文件 | 谁写 | 说明 |
| --- | --- | --- |
| `tasks.json` | 桌面端 / CLI / agent 工具 | 任务定义。每次写都拿锁、重读磁盘、原子替换，多端并发不互相覆盖。 |
| `runs.jsonl` | 调度器 / CLI 无头运行 | 每轮一行，状态变化时追加，同一 `run_id` 最后一行生效；超出 `keep_runs` 的旧行被裁掉。 |

每轮运行还有一个新会话文件，标题是 `任务标题 · 第 N 次`，带一条 automation 起始记录：
你从侧栏点开它就能看到那一轮的完整执行；你说过话的运行会话从此是普通会话。

## RPC

桌面端通过宿主级的 `automations` 域读写任务：`list` / `get` / `create` / `update` /
`delete` / `set_enabled` / `run_now` / `stop` / `preview`。变化通过推送帧知道，
不用轮询：

```json
{"type": "event", "event": {"type": "automation_changed",
 "reason": "run_started | run_finished | tasks_changed",
 "task_id": "…", "run_id": "…", "status": "…"}}
```

没有活动调度器时（例如另一个 Zen 实例持有调度锁），`run_now` / `stop` 返回
`code="scheduler_inactive"` 的错误，不假装成功。

## v1 迁移

v1（每项目一个 `zen daemon` + `automations.json`）的定义文件在任何一个组件第一次
发现"新文件不存在而 v1 文件存在"时自动迁移一次：`name`→`title`，项目根取自
`meta.json`，时间表换算成新写法，`enabled`→`active`/`paused`，超时换算成分钟。
v1 的逐轮固定会话与状态文件不迁，原地保留。旧版残留的 launchd/systemd 守护单元
会被卸载并删除——不清理的话它们会带着 `KeepAlive` 每几秒拉起一个空进程。
