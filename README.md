# ZenAgent

[![PyPI](https://img.shields.io/pypi/v/zenagent-py.svg)](https://pypi.org/project/zenagent-py/)
[![CI](https://github.com/encyc/zen-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/encyc/zen-agent/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)

English · [简体中文](https://github.com/encyc/zen-agent/blob/main/README.zh-CN.md)

A coding agent you can read, embed and change: one pure-Python kernel, one
runtime dependency (`httpx`), five surfaces — TUI, REPL, headless, RPC and ACP
(for editors such as Zed) — plus a desktop app that is just another client of
the same runtime. It reads and edits files, runs commands, searches the web,
hands a self-contained job to a child agent and keeps a task list — from the
desktop app, a terminal, a headless one-shot, or your own program.

Repo <https://github.com/encyc/zen-agent> · PyPI `zenagent-py` (imports as `zenagent`)

![ZenAgent desktop: a session mid-turn, with tool rows, a process group and a task list](https://raw.githubusercontent.com/encyc/zen-agent/main/assets/screenshots/desktop-chat.png)

## One session, one agent

ZenAgent is a coding agent, not a workspace with modes to switch between. A
session is one conversation with one agent in one project. The desktop keeps a
session list per project, and every surface drives the same runtime; there is no
second orchestrator to supervise. Scheduled rounds, a goal that outlives the turn,
recall of earlier sessions and child agents are tools the agent can use inside
that session.

Permissions are the only mode: `plan` (read-only), `ask` (confirm writes and
commands) and `auto` (no prompts). `zen` starts in `ask`; `--mode` sets it.

## Install

```bash
uv tool install "zenagent-py[cli]"   # or: pip install "zenagent-py[cli]"
zen --version
```

Python **3.11+** (3.11–3.14 ship). A kernel-only install (`pip install zenagent-py`)
gives you the SDK without the terminal UI.

API keys are read from the environment, named per provider in
[`zenagent/catalog.yaml`](https://github.com/encyc/zen-agent/blob/main/zenagent/catalog.yaml):

| provider | env var |
|---|---|
| `openai` | `OPENAI_API_KEY` |
| `zai` | `ZAI_API_KEY` |
| `zai-coding-cn` | `ZAI_CODING_CN_API_KEY` |
| `deepseek` | `DEEPSEEK_API_KEY` |
| `kimi` | `KIMI_API_KEY` |
| `moonshotai`, `moonshotai-cn` | `MOONSHOT_API_KEY` |
| `minimax` | `MINIMAX_API_KEY` |
| `minimax-cn` | `MINIMAX_CN_API_KEY` |
| `google` | `GEMINI_API_KEY` |
| `xai` | `XAI_API_KEY` |
| `openrouter` | `OPENROUTER_API_KEY` |
| `xiaomi` | `XIAOMI_API_KEY` |
| `xiaomi-token-plan-cn` | `XIAOMI_TOKEN_PLAN_CN_API_KEY` |
| `xiaomi-token-plan-ams` | `XIAOMI_TOKEN_PLAN_AMS_API_KEY` |
| `xiaomi-token-plan-sgp` | `XIAOMI_TOKEN_PLAN_SGP_API_KEY` |
| `opencode-go` | `OPENCODE_API_KEY` |

Overseas and China endpoints are separate providers sharing one key (`moonshotai` /
`moonshotai-cn`); token-plan endpoints (`zai-coding-cn`, `xiaomi-token-plan-*`) bill 0.

A `[providers.custom.<id>]` table points the same kernel at any OpenAI-compatible
endpoint, a local server included — see
[configuration](https://github.com/encyc/zen-agent/blob/main/docs/guide/config.md).

### First run

```bash
zen                                     # TUI: transcript, tool cards, sidebar
zen --no-tui                            # line-based REPL over the same commands
zen -p "explain this repo" --json       # headless: one JSON object, CI-friendly
```

The TUI checks PyPI at most once an hour and prints one line when a newer release
exists; `-p`/`--json` never check. `ZENAGENT_NO_UPDATE_CHECK=1` turns it off.

## What this is, and why

Coding agents are either closed and vendor-tied, or large enough that changing one
layer means reading ten. ZenAgent is the small one: a Python kernel you can read
in an evening, embed in an afternoon, and change without permission.

- **One dependency.** `types`, `events`, `providers`, `agent` and `tools` import `httpx` and nothing else; the wheel is about a megabyte of source and there is no daemon between you and the model.
- **Pure Python.** No node runtime, no build step — `pip install`, then run it.
- **One kernel, five surfaces.** TUI, REPL, headless (`-p`/`--json`), `zen rpc` (a JSONL protocol) and `zen acp` (Agent Client Protocol for editors) all drive the same runtime the same way.
- **A GUI is a client, not a rewrite.** The RPC surface already existed, so the Tauri desktop app reuses the same kernel instead of forking one — installers for macOS, Windows and Linux.
- **The desktop is a workbench.** The same session with a step-by-step trace of the run, the Git review rail, a terminal, the file tree, project memory, a built-in browser, charts the agent draws inline, and a usage page that reads the ledger the kernel already writes.
- **Embed it in 30 lines.** `Agent(model=..., tools=..., api_key=...)` plus one subscribe callback: your tools, your storage, your event loop.
- **Extend without restarting.** Skills, prompt templates, extensions, MCP servers and custom providers are all files; `/reload` picks them up mid-session.
- **No vendor lock-in.** Four protocol adapters (`openai-completions` — including the zai/deepseek dialects — `openai-responses`, `anthropic-messages`, `google-generative-ai`) plus a packaged catalog carrying prices and context windows.
- **Costs you can see.** `zen usage`, `/usage`, per-request cost in the transcript, and budget knobs in `[limits]`.
- **History is a tool.** `list_sessions`, `search_sessions` and `read_session` let the agent find what an earlier conversation settled instead of asking you to paste it.
- **A schedule is a file.** An automation is a saved prompt plus `daily HH:MM` or `every N<m|h>`; a per-project daemon runs it in a fixed session and leaves the report there.
- **A goal outlives the turn.** `/goal <objective>` keeps working round after round until a check you wrote passes (`--check "cmd"`), the budget runs out, or you pause it — the verdict is that command's exit code, not the model's opinion of itself.
- **Shell commands run in an OS sandbox.** Seatbelt on macOS, bubblewrap on Linux: the workspace writable, credential paths denied, `auto` turning it on wherever a backend exists.

## Features

| | What you get | Where |
|---|---|---|
| **A small kernel** | Seven layers whose dependencies point strictly down; each layer is replaceable on its own | [architecture](https://github.com/encyc/zen-agent/blob/main/docs/architecture.md) |
| **Five surfaces** | TUI (transcript, tool cards, sidebar), REPL, headless one-shot, RPC/SDK, ACP for editors | [CLI](https://github.com/encyc/zen-agent/blob/main/docs/guide/cli.md) · [TUI](https://github.com/encyc/zen-agent/blob/main/docs/guide/tui.md) · [ACP](https://github.com/encyc/zen-agent/blob/main/docs/guide/acp.md) |
| **Built-in tools** | files, bash with background jobs, grep/glob, web search + fetch, child agents, task list, project memory, LSP, GitHub (when `gh` is installed), checkpoint/rewind, cross-session search, charts (desktop) | [tools](https://github.com/encyc/zen-agent/blob/main/docs/guide/tools-permissions.md) |
| **62 commands** | one slash-command surface shared by the TUI and the REPL, with Tab completion | [commands](https://github.com/encyc/zen-agent/blob/main/docs/guide/commands.md) |
| **Extend it** | skills, templates, extensions, MCP servers, plugins, custom providers — all file-driven | [extensions](https://github.com/encyc/zen-agent/blob/main/docs/guide/extensions.md) · [MCP](https://github.com/encyc/zen-agent/blob/main/docs/guide/mcp.md) · [plugins](https://github.com/encyc/zen-agent/blob/main/docs/guide/plugins.md) |
| **Automations** | a per-project daemon runs one round on a schedule; definitions are plain files the CLI and desktop share | [automations](https://github.com/encyc/zen-agent/blob/main/docs/guide/automations.md) |
| **Bots** | the same agent away from the terminal: a `bot.yaml` per bot and a local gateway (`zen bot up`, optional `[bot]` extra) with Feishu, DingTalk and web adapters, scheduled triggers, approvals raised as tickets, and a read-only / deny-writes / ask-first policy for turns nobody watches | [architecture](https://github.com/encyc/zen-agent/blob/main/docs/architecture.md) · [three layers](https://github.com/encyc/zen-agent/blob/main/docs/internals/three-layer-harness.md) |
| **Swarm** | `/swarm <task>`: the session's agent coordinates workers that can be isolated in their own git worktree or branch and share one message board; nothing is mounted until you ask | [commands](https://github.com/encyc/zen-agent/blob/main/docs/guide/commands.md) · [three layers](https://github.com/encyc/zen-agent/blob/main/docs/internals/three-layer-harness.md) |
| **Embed it** | `Agent` + `subscribe` in Python (typed — ships `py.typed`); `zen rpc` for every other language; a composable app SDK on top | [RPC & SDK](https://github.com/encyc/zen-agent/blob/main/docs/guide/rpc-sdk.md) · [downstream apps](https://github.com/encyc/zen-agent/blob/main/docs/guide/downstream-apps.md) |
| **Desktop app** | a Tauri shell over the same `zen rpc`: sessions and projects, split panes, chat and trace views, files, Git review, terminal, memory, a built-in browser, charts, plugins, usage, automations, approvals, self-update | [desktop](https://github.com/encyc/zen-agent/blob/main/desktop/README.md) |

### Desktop

The desktop is the same kernel behind a Tauri shell, and the fullest view of a
session: sessions and projects on the left, the turn in the middle, and a work
panel beside it. The turn has two views — **Chat**, the transcript of tool rows
and process groups, and **Trace**, the run as it was recorded — and the panel
holds the Git review rail, the file tree, a terminal, project memory, plugins and
a built-in browser. A session can be split beside another one or popped out into
its own window, and the host keeps the projects you have open warm.

Work that outlives a turn is drawn as work rather than as something you said: a
`bash async` job is a card from the moment it starts, its result folds back into
that same card, and it re-enters the context on its own — a session does not have
to wait for your next message to notice. Charts the agent draws arrive inline in
the transcript, and Settings → Usage reads back the ledger the kernel writes.

The review rail groups the working tree, opens an inline diff for any changed
file and draws the commit graph, so a change can be read without leaving the
conversation.

![The work panel's Git review rail: grouped changes, an inline diff and the commit graph](https://raw.githubusercontent.com/encyc/zen-agent/main/assets/screenshots/desktop-review.png)

#### Automations

A task is a saved prompt plus a schedule. The board is a timetable: the next 24
hours on one axis, live rounds and the tasks that need attention above the rest.
Opening a task shows its instruction, its last report and the run history beside
the schedule.

![The automations board: a 24-hour rail, a live round and tasks grouped by urgency](https://raw.githubusercontent.com/encyc/zen-agent/main/assets/screenshots/desktop-automations.png)

## Contributing

```bash
uv sync --extra cli      # kernel + terminal UI + dev tools
bash scripts/check.sh    # the only gate: sync + ruff + pytest (CI runs exactly this)
```

The package supports 3.11+, but the repository pins `.python-version` to 3.15 —
that is the `uv` toolchain, not the floor users need.

Where to read next:

| | |
|---|---|
| [Architecture](https://github.com/encyc/zen-agent/blob/main/docs/architecture.md) | The layers and what one request touches |
| [Slash commands](https://github.com/encyc/zen-agent/blob/main/docs/guide/commands.md) | All 62 commands |
| [Configuration](https://github.com/encyc/zen-agent/blob/main/docs/guide/config.md) | `config.toml`, providers, budgets |
| [Automations](https://github.com/encyc/zen-agent/blob/main/docs/guide/automations.md) | Scheduled rounds and the per-project daemon |
| [Plugins](https://github.com/encyc/zen-agent/blob/main/docs/guide/plugins.md) | Capability packs: an external app wired up as tools, one directory and a manifest |
| [ACP](https://github.com/encyc/zen-agent/blob/main/docs/guide/acp.md) | Driving ZenAgent from an editor |
| [Downstream apps](https://github.com/encyc/zen-agent/blob/main/docs/guide/downstream-apps.md) | Embedding the shell, custom gateways, the app SDK |
| [Contracts](https://github.com/encyc/zen-agent/blob/main/docs/reference/contracts.md) | The invariants the kernel is built on |
| [Development](https://github.com/encyc/zen-agent/blob/main/docs/development.md) | Gates, packaging check, releasing |
| [Docs](https://encyc.github.io/zen-agent/) | Browsable product docs with search; [index](https://github.com/encyc/zen-agent/blob/main/docs/README.md) for everything else |

**The sandbox is a fence, not a verdict.** It bounds what a shell command can
touch; it does not tell you whether the instruction behind it was yours.
`/sandbox` prints the mode, the backend and any environment override — and on a
host with neither backend the sandbox is off, not quietly assumed.

MITNC-1.0 (MIT + NO CLAUDE) licensed — see [LICENSE](https://github.com/encyc/zen-agent/blob/main/LICENSE).
