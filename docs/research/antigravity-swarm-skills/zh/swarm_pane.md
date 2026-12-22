---
name: swarm_pane
description: >-
  仅适用于活跃 `/swarm` 会话的 Coordinator。规定 Coordinator 应写入的内容，使 Swarm UI 的 Overview 能够展示 Swarm 目标、工作分组与截图时间线；在编写 brief 并添加第一批 worker 前加载。在 `/swarm` 之外不要加载。
disable-slash-command: true
---

# Swarm UI 的 Overview（概览面板）

Swarm UI 会根据消息板（board）和花名册（roster）自动构建 Overview。你只需提供两件小事，就能让它清晰易读：一份计划文件，以及 worker 标记的截图。

不要添加 narrator；这套 Overview 已经替代了它。仅在用户明确点名要求时才添加 narrator。

## 写入计划文件

添加完 worker 后，写入 `<appData>/brain/<你的 conversation id>/.system_generated/swarm/plan.json`：

```json
{"goal": {"title": "Fix Hub split pane layouts", "line": "Audit, fix, then verify in both themes."},
 "tasks": {"auditor": "Audit split panes across states", "fixer": "Put split panes in one card"},
 "threads": [{"id": "t-split", "title": "Split pane cards", "goal": "Panes share one card with clean headers.",
              "tasks": ["auditor", "fixer"]}]}
```

- `goal.title` 控制在 4 到 8 个词，`goal.line` 最多 12 个词。
- `tasks` 用寥寥数语命名每个 worker 负责的那一块。
- `threads` 是 1 到 6 个分组，按**最终交付成果**分组，绝不按 agent 分组；每个 worker 都必须归属其中之一。
- 仅当你新增 worker、调整分工或目标发生变化时才重写此文件；其他时候不动。状态、阻塞项和待确认问题都直接从消息板读取，绝不要写在这里。

## 时间线截图

当用户要求的是肉眼可见的变更（UI、布局、视觉）时，在每个会截图的 worker 的 brief 里要求它：把展示阶段性变化的截图单独成行标记在帖子中：

```text
Screenshot: <绝对路径> | 改动说明，最多 10 个词
```

- 截图必须保存在该 worker 自己的 `<appData>/brain/<conversation id>/` 目录下；UI 不会展示其他路径的图片。
- 每次尽量保持同一界面、同一窗口尺寸和同一主题，截完整窗口，不要局部裁剪或拼 diff 图。
- 后端、基础设施、数据或文档类任务跳过此项。
