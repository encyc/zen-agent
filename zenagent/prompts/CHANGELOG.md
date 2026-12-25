# Prompt CHANGELOG

Every content change bumps `PROMPT_VERSION` (`zenagent/prompts/spec.py`) and gets
one entry here: what changed, why, and the experiment/report that justified it.
P0 extracted the v0.4.1 text verbatim — no behavior change.

## 2026-12-25.1 — lean default (Pi parity)

- `system.closing`: "Answer concisely. Explain what you did when you finish."
  -> "Be concise in your responses." (Pi's only style rule; the old line made
  every turn end in a report — local session median final answer 524 chars vs
  Pi's 194).
- `system.tool_policy`: the six mandatory process rules (Exploration, Act,
  Decide, Ask, History, Delegation) are gone; two lines remain (Specialized
  keeps `must use` / General). Budget 1320 -> 190 chars, word ceiling in
  `tests/test_todo.py` 320 -> 100.
- `system.tool_policy_todo`: removed (block deleted from `spec.py`, order and
  `_render_system`). `todo` the tool stays; "call todo before the first call of
  a 3+ step task" is no longer imposed.
- New `zenagent/prompts/lean.py`: one-line `SNIPPETS` (35 builtin tools: all
  29 `TOOL_BLOCK_NAMES` plus `checkpoint`, `rewind`, `github`, `lsp`, `memory`,
  `memory_write`; <=140 chars, operative clause kept), applied in
  `skills_recompose.recompose` (`_custom_tools` stay verbatim);
  `ZENAGENT_TOOL_DOCS=full` restores the `blocks/tools/*.md` text (and
  `zenagent/mcp/slim.py::docs_full` makes the same knob restore MCP
  descriptions/schemas verbatim).
- Budgets: new `HARNESS_PROMPT_TOKEN_BUDGET = 900` (measured 886 on the real
  25-tool default roster), `TOOL_SCHEMA_TOKEN_BUDGET = 2850` (measured 2,695) —
  ratchet only.
- All goldens regenerated.

## 2026-12-24.2 — skills index names-only fallback

- `tool.read_skill`: the description no longer promises a hint per skill; it
  says the prompt lists them and names alone when the library is large.
- The skills index (`zenagent/skills.py::format_skill_entries`) now falls
  back to a names-only list once the hint ladder (down to 40 chars) does not
  fit the byte budget, instead of truncating with "... more skills omitted".
  A 194-skill library costs 3.6 KB of names rather than 11.4 KB of 40-char
  hints — every skill stays discoverable and `read_skill` loads the body.

## 2026-12-24.1 — act/decide/ask rules + todo-first

- `system.tool_policy`: four new/clarified rules from the 2026-12-24 session
  review — Read only what you need to choose the change, then act or report
  (Exploration); act once you know enough and do not re-open a decision whose
  evidence has not changed (Act); record what you chose and rejected before a
  multi-step change (Decide); ask once with a recommended option at a real
  fork, and name the new evidence if you reverse a decision (Ask).
- `system.tool_policy_todo`: call `todo` before the first tool call of a
  3+ step task, and record the decisions there (the previous wording let a
  34-turn read-only loop go with no todo and no edit at all). The Decide
  line in tool_policy.md names no tool, because that block renders even when
  `todo` is not registered (pinned by test_prompts_frontends).
- Budgets: `system.tool_policy` 860 -> 1320 chars; the rendered-policy word
  ceiling in `tests/test_todo.py` 224 -> 320.

## 2026-12-23.1 — background memory consolidation blocks

- Added two registered blocks for the new background memory consolidator
  (`app/sessions/memory_consolidate.py`): `memory.consolidate` (system, budget
  900, `required_vars=("index",)`) and `memory.consolidate.user` (budget 8000,
  `volatile`, `required_vars=("transcript",)`).
- Both are a second provider call like the title/skill-hint blocks, never part
  of the system prompt, so the assembly order and every golden are unchanged.

## 2026-12-21.1 — Coding Swarm coordinator, worker, and tool blocks

- Moved Coding Swarm protocol prompts into registered blocks:
  `swarm_coordinator` (budget 2400, `optional=True`, session-scoped) and
  `swarm_worker` (budget 1400, `optional=True`, session-scoped), incorporating
  coordinator delegation discipline, `#seq` references, and `@mention` doorbell
  semantics.
- Added 4 on-demand tool description blocks under `blocks/tools/`:
  `tool.swarm`, `tool.post_message`, `tool.read_board`, and `tool.swarm_wait`
  (each <= 900 chars; only mounted when `/swarm` is active, so plain Coding
  sessions pay zero extra tokens).
- Regenerated `tests/golden/prompts/tools.json` with the 4 Swarm tools.

## 2026-12-14.1 — `subagent` & `subagent_control` replace `task`

- Replaced `task_child_system` with `subagent_child_system` and `tool.task` with
  `tool.subagent` (<= 900 chars) and `tool.subagent_control` (<= 900 chars).
- Updated `tool.wait` to be bash-only (`bg_N` jobs; removed `task_N` and `action=kill`).
- Updated `system.tool_policy` delegation wording from `task child` to `subagent`.
- Raised `system.environment` `budget_chars` from 244 to 270 to accommodate
  `subagent, subagent_control` in the rendered tool roster.

## 2026-12-08.1 — `render_chart` joins the roster

- One block is new: `tool.render_chart` (357 chars, budget 900). It documents
  the desktop-only chart tool: call only when a trend/comparison/distribution/
  share is clearly easier to see as a chart, always provide a `summary`, and
  keep numbers finite. The tool itself is gated to the desktop entry point
  (`RuntimeOptions.desktop_charts` × `prefs.desktop_charts`), so TUI / REPL /
  headless / ACP never pay these tokens.
- Golden `tools.json` regenerated; `render_chart` added to `TOOL_GOLDEN_NAMES`
  and the capture script.

## 2026-11-30.1 — skill hints, and one roster stops being duplicated

- `tool.read_skill` stops inlining every skill name. At 115 skills the roster
  was 2,060 B of a 3,209-character tool budget, and it said nothing the skills
  block does not already say — the model lost no information, the prompt lost
  ~2 KB. The variable changed from `skill_names` to `skill_count`, and the
  sentence now points at the system prompt for the roster.
- Two blocks are new: `skill.hint.system` (budget 700) and `skill.hint.user`
  (budget 4000). They drive the background compression of a SKILL.md
  description into a routing hint: ≤12 words, say *when* to use it, keep the
  trigger words, do not restate the name, answer in the description's language.
  Same shape as the title and compaction calls — prose in the blocks, values
  passed by the caller.
- The `skills` block header is unchanged; what it lists changed. Each line is
  now a routing hint (first sentence + trigger clause, or the compressed one
  when cached) instead of a 120-character slice of raw description.
- Index budget: `MAX_INDEX_BYTES` is no longer the binding description of the
  contract, `[limits.skills].description_chars` is. Measured on a 178-skill
  library, 90-character hints render to ~15.2 KB.

## 2026-11-28.2 — `read_image` joins the roster

- One block is new: `tool.read_image` (204 chars, budget 900). It documents the
  read-only tool that returns an image file as an image block, so the model can
  look at a screenshot it captured instead of measuring pixels with a script.
- Why a tool instead of widening `read_file`: `read_file` is text-only by
  contract (paging, the read-before-write gate). Images have none of that and
  ride the kernel's existing image path (budget pass-through, blob spill,
  per-adapter hoisting) unchanged.
- Tool budget impact: total description chars 8020 → 8224 of 20000; the new
  tool's schema is 134 bytes.
- `system.environment` renders the tool roster, so the twelfth builtin grows it
  past its ceiling: budget 240 → 244 (spec comment records the rule).
- `tool.read_file` gains one sentence (images are refused; view them with
  `read_image`); `plan_mode` and `system.tool_policy` name `read_image` among the
  read-only / specialized tools. Why: on 2026-11-18 and 2026-11-28 the model's own
  habit was to `read_file` a screenshot it had just captured and then fall back to
  measuring pixels; naming the tool where that habit lands is what makes it found.

## 2026-11-28.1 — Computer Use enters the roster

- One block is new: `tool.desktop` (889 chars, budget 900). It documents the
  single proxy tool that folds `agent-desktop`'s 75 MCP tools behind one
  `action=` surface.
- Why a proxy instead of the raw tools: the upstream server publishes ~44 KB of
  inputSchema (6× every builtin tool this agent ships, combined) and declares no
  `readOnlyHint` on any of them, so exposing them directly would cost every
  request a large prompt slice while still prompting once per click.
- The pinned upstream version is rendered into the first line
  (`agent-desktop {{version}}`, from `COMPUTE_USE_VERSION`): the guide behind
  `action=help` and the action set itself move with that pin, so the model is
  told which behavior set it has. A bump changes this block, which is honest —
  the zen release that bumps it bumps `PROMPT_VERSION` anyway.
- Tool budget impact: total description chars 6406 → 7295 of 20000; the new
  tool's schema is 1501 bytes.

## 2026-11-26.3 — a new session names itself

- Two blocks are new: `title.system` (134 chars) and `title.user` (31 chars) —
  the prompt for the second provider call that turns a session's first user
  message into a display name. They never join the system prompt; the cache
  class records provenance only. Budgets 400 / 200 are headroom for rewording,
  not measured sizes.
- Why a second call: the derived name today is the first 40 characters of the
  first message (`session.py::brief`), which reads as a truncated sentence in
  the sidebar. Naming is best-effort: a failed call leaves the derived name,
  and `/rename` always wins.
- No existing block changed, so no budget moved.

## 2026-11-26.2 — the agent can read its own history

- Three tool blocks are new: `tool.list_sessions`, `tool.search_sessions`,
  `tool.read_session` (1137 chars together). They describe the escalation the
  tools actually implement: `include=conversation` (what was said) ->
  `tools` (tool names and arguments) -> `all` (tool result bodies). The order
  is measured, not stylistic: on this machine one query matched 5 sessions in
  conversation text and 16 once tool arguments were included, because what a
  session *did* is usually in its arguments rather than in its prose.
- `system.tool_policy` gains a History rule: when the user mentions an earlier
  session, call `search_sessions` before guessing a path. Kept to 21 words:
  `tests/test_todo.py::test_system_prompt_stays_compact` caps this block at
  220 rendered words, and the constraint is worth more than the extra clause.
- Budgets: `system.tool_policy` 700 -> 860 (the block measures 821); the three
  new descriptions take `TOOL_TOTAL_BUDGET_CHARS` 5200 -> 6400. With all 17
  descriptions the measured total is 6374, so the new ceiling is real
  headroom of 26 chars rather than a round number.
- This corrects 2026-11-26.1's closing line ("No budget constants changed",
  "5,827 -> 5,991 of 6,400"): that entry was accurate for its own commit, but
  this one then moved both the policy budget and the description ceiling.

## 2026-11-26.1 — bash stops being the default reader

- `tool.bash` now names the prohibition and the reason: never read files
  through it (`cat`/`head`/`tail`/`sed`), because `read_file` is the tool that
  pages by offset, refuses binaries, and records the read `edit_file` requires.
  Measured on 66 transcripts of this repo: 333 bash calls `cat` a file, and 18
  `edit_file`/`write_file` calls were refused with "the file has not been read
  yet" right after the model had read the file through bash.
- `system.tool_policy` Specialized bullet: `prefer … over shell equivalents` ->
  `must use … instead of shell equivalents`. The omp original this line was
  distilled from says `MUST`; the softened verb is what loses to the habit.
  Same length class, so the block stays inside its 700-char budget.
- `system.environment` states that bash and the file tools already run in the
  working directory. 5,633 of 6,078 bash calls (93%) re-opened with
  `cd /Users/mac/zen-agent &&`, which states a fact the tool already knows.
- No budget constants changed: tool descriptions 5,827 -> 5,991 of 6,400.
  The two additions were paid for by rewording, not by a new allocation.

## 2026-11-25.1 — the swarm protocol block is removed

- Deleted `swarm_protocol` (and its `BlockSpec`) with the swarm orchestration
  mode: only a room role ever rendered it, and there is no room any more. No
  surviving prompt changes, so `PROMPT_VERSION` stays `2026-11-17.1` — a
  content change would bump it, a deletion of unrendered text does not.

## 2026-11-17.1 — the swarm room protocol becomes a block

- New `swarm_protocol` block. It was inline in `zenagent/app/swarm/protocol.py`,
  which the source gate exists to prevent: fixed prompt prose outside
  `prompts/blocks/` has no character budget and no single place to review a
  wording change. `test_prompts_sources.py` now marks it.
- Content change at the same time: the room hands out work as a *reply*
  (at most one role) or a *request* (`swarm_post`, up to four). This matches the
  new message budget (`docs/superpowers/specs/2026-11-17-swarm-message-budget-design.md`),
  which bounds a chain at one role per result, two rounds per pair and 24 tasks.

## 2026-11-13.1 — rename the permission mode from zen to auto

- The `zen_mode` block is now `auto_mode` and its text says `AUTO MODE`; the
  workspace mode named Zen is untouched.
- `plan_mode` and the `task` tool description now point at `auto` instead of
  `zen` for the no-confirmation permission mode.

## 2026-11-10.1 — remove the taiji Router prompt surface

- Removed the `taiji_router` block and the five `tool.*_worker` blocks with
  the taiji feature. The base prompt is back to the project context, skills,
  extensions and mode notes only.

## 2026-11-08.1 — the taiji Router directs, workers edit

- New session-gated block `taiji_router` (rendered only while the taiji
  session is active, via `PromptContext.include_taiji_router`): the Router
  dispatches every repository-changing task with `spawn_worker`, verifies
  milestones, merges — and never edits the main checkout. Justified by the
  2026-11-08 zen-agent session: the Router answered "切换项目 GUI reload 感"
  by implementing the fix itself (26 edits + direct commits to main) without
  spawning a worker — the brief's "执行都在 worker" contract existed only in
  docs, never in the model's instructions.
- `tool.spawn_worker` states the reversed dispatch contract: implementation
  goes to workers by default; direct answers are for questions, diagnosis
  and read-only inspection. The old wording ("use it whenever the user asks
  for parallel or background work") actively told the Router to do code
  changes itself when the user didn't mention parallelism.
- Enforcement rides with the wording: the taiji session's tool set now drops
  `edit_file`/`write_file` (`ROUTER_EXCLUDED_TOOLS` + `router_tool_gate` in
  `zenagent/app/taiji/tools.py`), so the contract holds even when the model
  ignores the prompt.

## 2026-11-07.1 — read-before-write gate on the file tools

- `tool.read_file`, `tool.write_file` and `tool.edit_file` state the new
  harness contract: a successful read marks the file fresh, and edit/write of
  an existing file is refused when the file was never read this session or
  changed on disk since (the enforcement itself is
  `zenagent/tools/read_state.py`; only the model-facing wording lives here).
  Purpose: old_string anchors must come from content the model actually saw,
  and concurrent external modifications (user, formatter, shell) must fail
  loudly instead of silently applying against stale context. The budget gate
  moves with it: `TOOL_TOTAL_BUDGET_CHARS` 4800 → 5200 (single-tool caps and
  every other block untouched).

## 2026-11-05.1 — review dispatch contract: no test runs, chunk large diffs

- `tool.task` and `system.tool_policy` carry the review-dispatch rules that
  real timeout evidence demanded (order-monitor 2026-11-04: a review child
  faithfully ran cargo test + vitest per the old template and was cut by the
  900s watchdog at 1.9M tokens; the re-dispatch without test runs finished):
  reviews receive the implementer's test results and never run suites
  themselves, and diffs over ~600 lines are split into per-file-group
  reviews whose findings the parent merges. Verified-by-reading stays the
  reviewer's job; verified-by-running is the implementer's and the parent's
  join gate.

## 2026-11-04.1 — async parallel subagents: worker contract and dispatch semantics

- `task_child_system` gains the worker contract: stay inside the file scope
  the prompt declares (parallel siblings share the tree), list created or
  changed files in the report, and keep the checkpoint discipline. The
  structured `files_touched` manifest in the envelope is extracted from the
  child's own write/edit calls, so the report list and the manifest
  cross-check. Justified by the 2026-11-04 async-parallel subagents spec
  (shared-tree safety = planning discipline + manifest + parent re-verify).
- `tool.task` documents the new dispatch surface: `async: true` (task id now,
  envelope via `wait`), `model` (bare id or provider/id), the disjoint-file
  rule for parallel workers, and the join-then-verify rule — the parent
  re-runs the full suite after collecting workers, because one worker's green
  is invalidated by its siblings' edits.
- `tool.wait` documents task-id collection (`task_N`).
- `system.tool_policy` carries the disjoint-file and join-verify rules into
  the parent's standing instructions.

## 2026-11-03.1 — super child: mode-following toolset, dispatch checklist, checkpoints

- `task_child_system` rewritten for the mode-following child: the fixed
  "read-only research" identity became a delegated-subagent identity whose
  capability line is dynamic (`{{child_tools}}`, rendered from the parent's
  active set filtered by the session's permission mode). Adds two behaviors
  observed missing in session audits (12 dispatched runs, 67% failed): post a
  short checkpoint every ~10 turns so a budget-cut run still returns usable
  output, and run the relevant tests when you changed code. Justified by the
  2026-11-03 subagent audit: 5 of 8 failures ended `(no output)` after burning
  ~95% of all subagent tokens.
- `tool.task` description now states the mode-following capability and a
  pre-dispatch checklist (confirm referenced files exist; precompute artifacts
  the child cannot produce — write a diff to a file and pass the path; state
  the output contract). Motivated by FM1/FM4 of the same audit: dispatch
  prompts assumed a shell the child never had, and one hallucinated file
  reference sent three reviewers looking for a document that was never written.
- `system.tool_policy` gains one delegation bullet carrying the same checklist
  into the parent's standing instructions.

## 2026-11-02.1 — subagent turn budget

- `task_child_system` now declares the child's turn budget (`{{max_turns}}`,
  rendered from `[task].max_turns`) and tells it to return findings before the
  last turn. Motivated by real runs where three subagents were cut at the old
  hardcoded 12-turn cap while still "doing a final check"; the parent model then
  invented a context-overflow explanation for the `status="truncated"` envelope.

## 2026-11-02.1 — project memory index block

New optional `memory_index` block (after `skills`, before `extensions`): one
`- <id> <title>` line per project-memory entry, newest first, capped at 64
with a pointer to `memory search` beyond the cap. Empty library → the block
disappears entirely (same condition pattern as `context_files`). Bodies never
enter the prompt. Justification: the project-memory spec
(`docs/superpowers/specs/2026-11-02-project-memory-design.md` §3, 索引式注入)
—— agent 需要常驻可见的记忆清单，但记忆全文常驻会随条目数无限吃 prompt 预算。

## 2026-10-31.1 — P0 extraction (behavior-neutral)

- Moved every fixed prompt string into `zenagent/prompts/blocks/`: system
  sub-blocks (identity / environment / tool policy / todo line / parallel line /
  closing), plan mode, project context wrapper, skills index header, compaction
  system/summary/result, the 14 tool descriptions, and the `task` subagent's
  read-only child system prompt (`task_child_system.md`).
- Added the registry (`spec.py`), single-pass renderer, `compose_system()`,
  `compose_compact()`, `tool_description()`, the golden parity suite, the
  source gate and the budget gate.
- No text changed: `scripts/prompt_goldens.py --check` reproduces the v0.4.1
  output byte-for-byte for all nine configurations.

## 2026-11-28.2 — automations redo

- `automations` and `automation_edit` descriptions rewritten for the new
  machine-level store: fresh session per round, tasks fire only while the Zen
  desktop app is open, `run` is live in the desktop app and headless in a
  terminal. Parameter surface moved to the six schedule kinds and the
  auto/read-only permission tiers.
