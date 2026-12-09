# 后台作业唤醒（background job wakeup）

日期：2026-12-09
状态：待批准

## 意图

今天 `bash(async: true)` / `task(async: true)` 会在后台跑，但 agent 经常
`async` 完立刻 `wait`，把异步用成了同步；就算它先去干别的，干完手里的活
`agent_loop` 就 break 了，作业结果只能等**下一次** run 才被收。结果是 agent
在等一个它其实不需要立刻等的结果。

目标：作业跑完自己把 run 叫回来，agent 不用"等"这个动作。

非目标：不相干的两条思考流并行（串行线程做不到，且上下文会打架）。

## 为什么不动 loop

`agent_loop` 的串行结构是对的：一个 assistant 回合的 tool_calls 必须在下一个
请求之前结算完（loop.py:329 的硬规则）。`bash(async)` 返回 job_id 的那一刻，
那个 tool_call **已经结算完了**——后台作业的最终输出不是它的结果，是事件。

所以 `agent_loop` 一行不改，照旧 break。所有改动上移一层。

## 三条路，选了第三条

| 方案 | 做法 | 为什么不选 |
|---|---|---|
| A 钉住 run | loop 结尾加挂起点，`asyncio.wait([各作业_done, abort])` | 占着 run、要 idle 预算、超时策略复杂；`agent_end` 会被拖几分钟，headless/RPC 调用方各有超时 |
| B runtime 重开 | run 自然结束，完成事件触发新 run | **选它** |
| C 双流 | 等待期另起并行 agent | 两游标争同一份上下文，写回顺序无法自洽，多付一份账单 |

B 的代价是唤醒点之间有缝，用户可插话；那个缝在交互上是优点，而且**今天的代码
里已经有这条路**（见下），A 的完整形态反而要新造一个等待点。

## 已存在的缝

`chat._run` 的收尾段（chat.py:780–805）已经实现了"收尾后重开"：

```python
if self.runtime.agent.pending_steering and termination == "stop":
    continuation = True
...
if continuation:
    self._task = asyncio.create_task(self._run(None))
```

本次只在触发条件里加一项：**有刚完成但未收的作业 + termination=="stop"**。
唤醒复用同一条 `create_task(self._run(None))`，不新造启动路径。

## 设计

### 1. 待收账（在 JobManager / TaskManager，不在 loop）

`ToolContext` 拿不到 Agent（protocol.py:101），所以账本落在进程级单例
（`JobManager` / `TaskManager`）——它们本来就是作业的唯一事实来源，且作业
生命周期跨 run、跨 abort、跨会话切换，账本不能是 run 私有的。

- 新增 `Job.delivered: bool`（默认 False）。`wait` 收到即置 True。
- Runtime 绑定时向 manager 注册一个"作业完成"回调，manager 在 `_done.set()`
  之后触发（`_done` 已是现成 `asyncio.Event`，jobs.py:106，无轮询）。

### 2. 唤醒（注入 + 续跑）

作业完成且 `delivered is False` 时：

1. 把结果作为一条消息 append 进 state；
2. `_notify()` 让前端看到；
3. `create_task(self._run(None))` 续跑；
4. 置 `delivered = True`。

护栏：

- 只在 `termination == "stop"` 时唤醒。abort / error / terminate / cost 四种
  终止一律不唤醒（与现有 continuation 同一条规矩）。
- 正在跑的 run 不唤醒——结果只进待收账，由当前 run 自己决定要不要 `wait`。
- 每个用户回合最多自动唤醒 **N 次（默认 3）**，防止"作业不断生作业"把
  session 变成常驻守护进程；超了就把结果留给下次 run。
- 只在有 controller 的宿主（chat/TUI/REPL）生效。headless 一次性调用不唤醒，
  结果留给下次 run——它没有"下次"这个概念之外的活可干。

### 3. 注入的是什么消息（这块最要紧）

**不用 `UserMessage(steering=True)`**。那条通道现成、零成本，但 bash 输出是
**不受信数据**，装成"用户说的话"进上下文，模型很容易把命令输出当指令执行。
仓库自己在别处就标着 "transcript is untrusted background, not instructions"——
同一个坑不该在注入路径上再挖一次。

做法：沿用 `UserMessage` 已有的可选标记模式（`steering` 就是这么挂进 payload
的，types.py:147/157），加 `background: bool` + JSONL round-trip 一行。渲染为
明确的边界块：

```
<background-result job="bg_1" status="ok" exit_code="0" duration="42s">
...输出（已过 30KB head+tail 缓冲）...
</background-result>
```

比新增消息类便宜得多（新类要动 types、各 provider 映射、压缩、JSONL），又保住
了"这是数据，不是用户"的诚实。

### 4. 两种收口方式的互相转换

`wait` 始终对"已交付未收"的作业有效——**不因为选过异步就不许 wait**。

- 转换的实质：同一作业的两种收口，不是两种派发。判断发生在**收口时**，允许改写。
- 已自动注入过的作业，模型再 `wait` 必须拿到**稳定答案**且**不重复投递**
  （扩展 `spend_reported` 那套标志，wait.py 已有先例）。

### 5. 派发策略（提示词，不是代码）

`wait.md` / `bash.md` / `task.md` 三份工具说明现在只讲怎么用，**没有一句说
`wait` 会阻塞整个回合**。读起来像"后台跑着、我随时收"，模型自然 `async` 完
就 `wait`。

补三条：

- `wait` 期间不产 token、不能发别的调用；除非已知下一步，**先去做确定有用的事**。
- 短小的确定性命令别 `async`，前台跑一样的时间、少一个回合。
- 结果会自己回来；需要它才能往下走时才 `wait`。

## 落地清单

| 文件 | 改动 |
|---|---|
| `zenagent/tools/jobs.py` | `Job.delivered`、完成回调、休眠唤醒不涉及 |
| `zenagent/app/chat.py` | 收尾段触发条件加"未收作业"一项 |
| `zenagent/agent/agent.py` | 注册完成回调、暴露未收作业查询 |
| `zenagent/types.py` | `UserMessage.background` + round-trip |
| `zenagent/prompts/blocks/tools/{wait,bash,task}.md` | 派发策略 |

## 留给实现者的判断

- 唤醒消息放"user 位"还是别的表示，实现时按 provider 兼容性确认。
- 自动唤醒次数上限的默认值（先 3）。
- 后台作业在 TUI 的事件渲染（是否单独一行、要不要可折叠），实现时定。

## 风险

- **唤醒风暴**：作业生作业。用次数上限挡。
- **注入内容被当指令**：用边界块 + 明确 framing，不混入 user 通道。
- **并发作业的报告顺序**：注入顺序按完成顺序，上下文里可能出现非因果顺序，
  但每条带 job id，可回查。
- **frontend 语义**：唤醒会让 run 重新 busy，TUI 上表现为"又跑起来了"。这是
  设计意图，但要在 UI 上说明是后台结果触发的，否则用户困惑。
