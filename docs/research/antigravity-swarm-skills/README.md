# Antigravity Swarm Built-in Skills 归档与参考备忘

本目录归档了本机 Antigravity 内置的全部 6 份 Swarm 相关 Skill 文档（英文原版位于当前目录，中文完整译文位于 `zh/` 目录）：

## 文档索引

| 英文原版 | 中文译文 | 说明 |
|---|---|---|
| [native_swarm.md](./native_swarm.md) | [zh/native_swarm.md](./zh/native_swarm.md) | 主 `/swarm` 编排 Skill（基线版） |
| [native_swarm_coordination.md](./native_swarm_coordination.md) | [zh/native_swarm_coordination.md](./zh/native_swarm_coordination.md) | 主 `/swarm` 编排 Skill（协作强化变体：早起 Verifier、无冲突文件优先 `inherit`） |
| [native_swarm_sizing.md](./native_swarm_sizing.md) | [zh/native_swarm_sizing.md](./zh/native_swarm_sizing.md) | 主 `/swarm` 编排 Skill（规模克制变体：松绑 Coordinator 小活、禁止无意义侦察波） |
| [swarm_monitor.md](./swarm_monitor.md) | [zh/swarm_monitor.md](./zh/swarm_monitor.md) | 停滞巡检员 Skill（`*/3` 定时检测全员卡死与自动休眠） |
| [swarm_narrator.md](./swarm_narrator.md) | [zh/swarm_narrator.md](./zh/swarm_narrator.md) | 早期常驻旁白员 Skill（实时维护 `view.json` 与沙盒 `view.html`） |
| [swarm_pane.md](./swarm_pane.md) | [zh/swarm_pane.md](./zh/swarm_pane.md) | 演进后的轻量 Overview 规范（弃用常驻 narrator，改为 Coordinator 写 `plan.json` + 截图标记） |

---

## 待确认的 `zen-agent` Swarm 后续演进建议（仅记录，待用户拍板后再实施）

1. **吸收 `sizing` & `coordination` 防过度拆分纪律（Prompt 优化）**
   - 在 `zenagent/prompts/blocks/swarm_coordinator.md` 中补充：互不重叠文件且无共享构建锁时优先 `inherit`（减少 worktree 合并成本）；避免先派一轮只读侦察波再让作者重读一遍文件；小而串行的活 Coordinator 可直接处理。
2. **确定性 Stall 防卡死巡检（零 token 成本）**
   - 借鉴 `swarm_monitor.md` 的判定逻辑，但不养常驻 LLM 成员；直接在 `SwarmSession` 后端加轻量异步巡检：全员处于 `waiting`/`stopped` 且板面无 `[done]` 持续 N 秒时，自动推送一条系统 `[stall]` 提示给 Coordinator。
3. **升级 Desktop 右侧栏 Swarm 面板（Overview + Graph 拓扑视图）**
   - 在现有「横向成员胶囊 + 调度时间线」纯文字视图之外，增加可切换的 **Graph 拓扑视图**（直观呈现 `coordinator → workers → helpers` 的派生层级、工作区隔离与实时 `@mention` 交接流向）以及基于轻量 `plan.json` 的按目标分组进度（Threads）。
