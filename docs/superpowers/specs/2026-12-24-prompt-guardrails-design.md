# Prompt 护栏与 opencode-go Thinking 回传设计（P1–P8）

**日期**：2026-12-24
**状态**：已批准（用户逐条确认 P1–P8）
**范围**：`zenagent/prompts/blocks/system/tool_policy*.md`、`zenagent/skills.py` / `limits.py`
的索引预算、`zenagent/catalog.yaml` 的 opencode-go thinking 回传、仓库 `AGENTS.md` 的开头说明

## 背景

一次真实会话（231 轮、10.68h 墙钟）里 92% 输出 token 是 thinking、真正编辑只有 19 次；同一个需求在
thinking 里被复述上百次。根因之一是：`opencode-go/*` 的 compat 为空
（`requires_reasoning_content_on_assistant=False`），历史 thinking 不回传，模型每轮从零重新决定。
另外 system prompt 没有任何"信息够了就动手 / 把决定写下来 / 歧义就问一次"的规则，而唯一那条
`3+ steps → todo` 在空转的 34 轮里一次没被调用。

## 措施（用户已逐条批准）

| id | 改哪 | 内容 |
|---|---|---|
| P1 | `tool_policy.md` | `Act:` 信息够了就动手，不重开证据未变的决定 |
| P2 | `tool_policy.md` | `Decide:` 多步改动前把选择/否决/理由写进 todo 或计划，照记录走 |
| P3 | `tool_policy_todo.md` | `Todo:` 3+ 步任务在首次工具调用前就调 todo；保持最新 |
| P4 | `tool_policy.md` | `Ask:` 需求真有分叉时用 ask 问一次并给推荐 |
| P5 | `tool_policy.md` | `Exploration:` 只读到能决定改动为止，然后动手或报告 |
| P6 | `tool_policy.md` | 推翻已做决定要给出改变它的新证据（并入 Ask 行） |
| P7 | `skills.py` / `limits.py` | 技能索引 routing hint 上限 90 → 60 字符（每次会话 3,928 token 的固定税） |
| P8 | `AGENTS.md` | 开头注明这是参考手册、按需查阅，不必开工前逐条核对 |

### 探针结论（2026-12-24，opencode-go/deepseek-v4.1-flash，真实网关）

- 回传 `reasoning_content` 的历史 assistant 消息 **HTTP 200**（纯文本轮次与工具调用轮次都接受）。
- 网关的计费/计数行为：纯文本 assistant 轮的 `reasoning_content` 被**丢弃**（prompt_tokens 不变）；
  带 `tool_calls` 的 assistant 轮的 `reasoning_content` 被**保留计数**（+1400 字符 → prompt_tokens
  348 → 1148；"短推理" → 350）。
- 推论：给 `opencode-go` 的两个 deepseek 模型设 `requires_reasoning_content_on_assistant: true`
  只会在这类轮次上加回 thinking，不会被网关当错误；代价是上下文增长更快（cache 命中高）。

## 非目标

- 不给 `opencode-go` 开 `supports_reasoning_effort`（网关接受，但撤不掉"调低档就少想"的证据，另议）。
- 不引入轮边界注入 / 硬终止等 harness 行为护栏（本轮只动 prompt 文本与配置）。
