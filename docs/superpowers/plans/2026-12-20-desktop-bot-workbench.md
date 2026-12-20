# Desktop Bot Workbench Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Embed the local Bot engine (`BotGateway`, `TriggerScheduler`, Feishu/DingTalk adapters, and `DesktopRoomAdapter`) directly inside `zen rpc` with automatic Desktop lifecycle management, and upgrade `desktop/src/ui/bot/` into a three-column real-time Bot Command Center with one-click project Skills directory import.

**Architecture:** `InProcessBotHost` runs inside `RpcHost`'s asyncio loop—auto-starting when `~/.zenagent/bots/` has enabled specs, isolating every bot/channel failure from primary coding sessions, and pushing live `type="bot_event"` frames over stdio RPC. On the frontend, `botStore` subscribes to `bot_event` frames to drive a three-column workbench (Roster & Attention rail, Live Schedule Rail + Collaboration Room / Bot Detail center, and on-demand Approval/Transcript/Editor/Importer right drawer) while preserving full `~/.zenagent/bots/*.yaml` (or `.json` fallback) compatibility with `zen bot` CLI.

**Tech Stack:** Python 3.11+ (`asyncio`, `sqlite3`, `httpx`, optional `pyyaml`/`lark-oapi`/`dingtalk-stream`), TypeScript, React 18, Zustand, CSS Modules, Vite, `pytest`, `node --test`, `ruff`, `mypy`.

**Spec:** `docs/superpowers/specs/2026-12-20-desktop-bot-workbench-design.md`

## Global Constraints

- `zen-agent` layering is strictly one-way (`cli/ → bot/ → app/ → tools/ → agent/ → providers/ → types/events`); `app/` and lower layers must never import `zenagent.bot` (`uv run pytest tests/test_layering.py` must pass).
- `pyproject.toml` `[project].dependencies` stays strictly `httpx>=0.28.1`; `pyyaml`, `lark-oapi`, and `dingtalk-stream` remain optional `[bot]` extras loaded lazily.
- `uv run python scripts/check_shape.py` must output `architecture shape: ok` (do not add entries to `desktop/src/i18n/messages.ts`; put all new Desktop copy in `desktop/src/i18n/messages-bot.ts` with zh/en parity).
- Never persist plaintext channel secrets into YAML/JSON specs or logs; UI secret input must go through `secrets.set` and store `secret://...` references only.
- Unattended scheduled triggers default to `unattended_policy = "read_only"`.
- Desktop closing must cleanly stop the in-process Bot engine with no orphaned background processes or stale locks.

## Review Focus

- **External `zen bot up` already running:** When `~/.zenagent/bot/control.sock` is already owned by an external CLI daemon, `InProcessBotHost` must detect it and fall back to read-only bridge mode instead of double-connecting IM channels or colliding on SQLite (covered in Task 4).
- **Missing optional `[bot]` extras (`pyyaml` / `lark-oapi` / `dingtalk-stream`):** Creating/saving bots without `pyyaml` must degrade cleanly to `.json`, and a missing Feishu/DingTalk SDK must mark only that channel `missing_dependency` without blocking other bots or the Desktop room (covered in Task 1 & Task 4).
- **Directory import with no configured LLM or LLM timeout/invalid JSON:** `import.scan_directory` must fall back deterministically to 1:1 `SKILL.md` mapping within 15s and never fail the import modal (covered in Task 2).
- **Channel / bot runtime exception isolation:** A crashing channel adapter or unhandled exception inside a bot turn must emit `bot_event(kind="channel_error"|"bot_error")` and never propagate to `RpcHost`'s main loop (covered in Task 4).
- **Stale/rapid `bot_event` stream ordering & drawer state:** Rapid `room_delta` chunks, nested `delegation_event` updates, and simultaneous IM/Desktop `approval_updated` events must merge idempotently in `botStore` without duplicating messages or leaving resolved tickets clickable (covered in Task 5).

---

### Task 1: Runtime `skill_dirs`, `BotSpec` Extensions (`enabled`, `description`, `extra_dirs`), and JSON-Fallback Persistence

**Files:**
- Modify: `zenagent/app/runtime/agent_profile.py`
- Modify: `zenagent/app/runtime/skills_recompose.py`
- Modify: `zenagent/app/runtime/assembly.py`
- Modify: `zenagent/bot/spec.py`
- Modify: `zenagent/cli/bot_cmd.py`
- Test: `tests/bot/test_spec_extensions.py`

**Interfaces:**
- Consumes: existing `AgentProfile` (`zenagent/app/runtime/agent_profile.py`), `BotSpec` / `BotMetadata` / `SkillsCapabilitySpec` / `build_runtime_config` (`zenagent/bot/spec.py`).
- Produces:
  - `AgentProfile.skill_dirs: tuple[str, ...] = ()`
  - `BotMetadata.enabled: bool = True`, `BotMetadata.description: str = ""`
  - `SkillsCapabilitySpec.extra_dirs: tuple[str, ...] = ()`
  - `DEFAULT_USER_BOTS_DIR: Path = Path("~/.zenagent/bots")`
  - `resolve_default_bots_dir(cwd: Path | None = None) -> Path` (returns `./.zenagent/bots` if it exists and has specs, else `~/.zenagent/bots`)
  - `save_bot_spec(spec: BotSpec, directory: Path, *, prefer_yaml: bool = True) -> Path` (writes `.yaml` when `pyyaml` is available and `prefer_yaml=True`, else `.json`, removing stale opposite-extension file for the same `spec.metadata.id`)
  - `delete_bot_spec(bot_id: str, directory: Path) -> bool`

- [ ] **Step 1: Write the failing tests in `tests/bot/test_spec_extensions.py`**

```python
from pathlib import Path
from zenagent.app import AgentProfile
from zenagent.bot.spec import (
    BotSpec,
    build_runtime_config,
    delete_bot_spec,
    load_bot_spec,
    load_bot_spec_dict,
    resolve_default_bots_dir,
    save_bot_spec,
)

def test_spec_defaults_and_extra_dirs_map_to_agent_profile(tmp_path: Path):
    skill_dir = tmp_path / "skill"
    (skill_dir / "demo-skill").mkdir(parents=True)
    (skill_dir / "demo-skill" / "SKILL.md").write_text("---\nname: demo-skill\ndescription: demo\n---\nbody\n")
    spec = load_bot_spec_dict({
        "apiVersion": "zenbot/v1",
        "kind": "BotSpec",
        "metadata": {"id": "ops", "name": "Ops", "enabled": False, "description": "Monitors metrics"},
        "capabilities": {"skills": {"enabled": True, "allow": ["demo-skill"], "extra_dirs": [str(skill_dir)]}},
    })
    assert spec.metadata.enabled is False
    assert spec.metadata.description == "Monitors metrics"
    assert spec.capabilities.skills.extra_dirs == (str(skill_dir),)
    profile, _ = build_runtime_config(spec)
    assert isinstance(profile, AgentProfile)
    assert profile.skill_dirs == (str(skill_dir),)

def test_save_bot_spec_falls_back_to_json_without_pyyaml(tmp_path: Path, monkeypatch):
    spec = load_bot_spec_dict({
        "apiVersion": "zenbot/v1", "kind": "BotSpec",
        "metadata": {"id": "json-bot", "name": "JSON Bot"},
    })
    monkeypatch.setattr("zenagent.bot.spec._import_yaml", lambda: None)
    saved = save_bot_spec(spec, tmp_path)
    assert saved.suffix == ".json"
    assert load_bot_spec(saved).metadata.id == "json-bot"
    assert delete_bot_spec("json-bot", tmp_path) is True
    assert not saved.exists()

def test_resolve_default_bots_dir_prefers_local_then_user_home(tmp_path: Path, monkeypatch):
    home_bots = tmp_path / "home_bots"
    monkeypatch.setattr("zenagent.bot.spec.DEFAULT_USER_BOTS_DIR", home_bots)
    cwd = tmp_path / "proj"
    cwd.mkdir()
    assert resolve_default_bots_dir(cwd) == home_bots
    local_bots = cwd / ".zenagent" / "bots"
    local_bots.mkdir(parents=True)
    (local_bots / "a.json").write_text("{}")
    assert resolve_default_bots_dir(cwd) == local_bots
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/bot/test_spec_extensions.py -v`
Expected: FAIL (`ImportError` / missing attributes `skill_dirs`, `save_bot_spec`, `enabled`).

- [ ] **Step 3: Extend `AgentProfile` and runtime skill loading**

Add `skill_dirs: tuple[str, ...] = ()` to `AgentProfile` in `zenagent/app/runtime/agent_profile.py`. In `zenagent/app/runtime/skills_recompose.py` and `zenagent/app/runtime/assembly.py`, append any `Path(d).expanduser()` from `runtime.profile.skill_dirs` to the skill roots passed into `discover_skills(...)` without altering `default_skill_roots()` for normal coding sessions.

- [ ] **Step 4: Extend `zenagent/bot/spec.py` and `zenagent/cli/bot_cmd.py`**

Add `enabled: bool = True` and `description: str = ""` to `BotMetadata`, `extra_dirs: tuple[str, ...] = ()` to `SkillsCapabilitySpec`, `bot_spec_to_dict(spec: BotSpec) -> dict[str, Any]`, `save_bot_spec(...)`, `delete_bot_spec(...)`, `DEFAULT_USER_BOTS_DIR`, and `resolve_default_bots_dir(...)`. Wire `build_runtime_config` to pass `skill_dirs=spec.capabilities.skills.extra_dirs`. Update `zenagent/cli/bot_cmd.py` to use `resolve_default_bots_dir()` when `--config` is omitted and skip `spec.metadata.enabled is False` bots in `zen bot up`.

- [ ] **Step 5: Verify tests and layering gate**

Run: `uv run pytest tests/bot/test_spec_extensions.py tests/bot/test_spec.py tests/test_layering.py -v`
Expected: PASS (0 failures).

- [ ] **Step 6: Commit**

```bash
git add zenagent/app/runtime/agent_profile.py zenagent/app/runtime/skills_recompose.py zenagent/app/runtime/assembly.py zenagent/bot/spec.py zenagent/cli/bot_cmd.py tests/bot/test_spec_extensions.py
git commit -m "feat(bot): add AgentProfile.skill_dirs, BotSpec enabled/description/extra_dirs, and JSON fallback save"
```

---

### Task 2: Project Directory Skill Scanner & Lightweight LLM Grouping Importer (`zenagent/bot/importer.py`)

**Files:**
- Create: `zenagent/bot/importer.py`
- Test: `tests/bot/test_importer.py`

**Interfaces:**
- Consumes: `BotSpec`, `load_bot_spec_dict`, `save_bot_spec` (`zenagent/bot/spec.py`); existing frontmatter parser (`zenagent/frontmatter.py`) and provider completion helper (`zenagent/providers/`).
- Produces:
  - `DiscoveredSkill(name: str, description: str, skill_dir: str, file_path: str)`
  - `BotDraft(id: str, name: str, description: str, system_prompt: str, skills_allow: tuple[str, ...], extra_skill_dirs: tuple[str, ...], workspace_root: str, read_only: bool)`
  - `ImportScanResult(directory: str, mode: Literal["llm", "fallback"], skills: list[DiscoveredSkill], shared_skills: list[str], drafts: list[BotDraft], warning: str | None = None)`
  - `discover_directory_skills(directory: Path) -> list[DiscoveredSkill]` (scans `skill/*/SKILL.md`, `skills/*/SKILL.md`, `.agents/skills/*/SKILL.md`, `.zenagent/skills/*/SKILL.md`)
  - `async def scan_directory_for_bots(directory: Path, *, use_llm: bool = True, llm_completer: Callable[[str], Awaitable[str]] | None = None, timeout_sec: float = 15.0) -> ImportScanResult`
  - `apply_bot_drafts(drafts: Sequence[BotDraft], target_dir: Path, *, model: str = "") -> list[Path]`

- [ ] **Step 1: Write failing tests in `tests/bot/test_importer.py`**

Cover: (a) scanning `skill/*/SKILL.md` & `skills/*/SKILL.md` extracts frontmatter `name`/`description`; (b) `scan_directory_for_bots` with mocked `llm_completer` returning grouped JSON identifies shared reference skills (e.g. `zhizu-data-dictionary`) and sets `mode == "llm"`; (c) `llm_completer` raising error, returning malformed JSON, or exceeding `timeout_sec` falls back cleanly to 1:1 mapping with `mode == "fallback"` and non-empty `warning`; (d) `apply_bot_drafts` writes valid specs with `capabilities.skills.extra_dirs` populated and `capabilities.tools_allow` including `delegate_to_bot`.

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/bot/test_importer.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'zenagent.bot.importer'`).

- [ ] **Step 3: Implement `zenagent/bot/importer.py`**

Implement `discover_directory_skills`, deterministic `build_fallback_drafts`, single-turn structured JSON prompt + parser for `scan_directory_for_bots` (with `asyncio.wait_for(..., timeout=timeout_sec)`), and `apply_bot_drafts`. Default `llm_completer` uses the currently configured `zen-agent` default provider/model via a single non-tool completion call; if no provider credentials are configured, immediately falls back to deterministic 1:1 drafts.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/bot/test_importer.py tests/test_layering.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/bot/importer.py tests/bot/test_importer.py
git commit -m "feat(bot): add directory skill scanner and LLM-assisted bot team importer"
```

---

### Task 3: Collaboration Room (`DesktopRoomAdapter`, `room_messages` Store), Peer Discovery, and Shared Room Context

**Files:**
- Modify: `zenagent/bot/store.py`
- Create: `zenagent/bot/channels/desktop_room.py`
- Modify: `zenagent/bot/channels/__init__.py`
- Modify: `zenagent/bot/gateway.py`
- Test: `tests/bot/test_desktop_room.py`

**Interfaces:**
- Consumes: `BotStore` (`store.py`), `ChannelAdapter` / `InboundEnvelope` / `OutboundEnvelope` (`protocol.py`), `BotGateway` (`gateway.py`).
- Produces:
  - `RoomMessageRecord(id, trace_id, source, sender_id, sender_name, bot_id, text, card_json, parent_message_id, created_at)`
  - `BotStore.append_room_message(...) -> RoomMessageRecord`, `BotStore.list_room_messages(limit: int = 100) -> list[RoomMessageRecord]` (auto-prunes beyond 500 rows)
  - `DesktopRoomAdapter(store: BotStore, event_sink: Callable[[dict[str, Any]], None], *, context_limit: int = 10, context_max_chars: int = 4000)`
    - `async def submit_user_message(text: str, *, mentions: Sequence[str] = (), default_bot_id: str | None = None) -> dict[str, Any]`
    - `def build_shared_context_prefix(limit: int = 10, max_chars: int = 4000) -> str`
    - `def mirror_external_activity(source: str, bot_id: str, summary: str, *, trace_id: str = "") -> RoomMessageRecord`
  - `BotGateway` enhancements:
    - `event_listener: Callable[[dict[str, Any]], None] | None` parameter emitting `bot_state`, `delegation_event`, `approval_updated`, and `channel_health` dicts;
    - Automatic peer roster injection into system prompt (`id`, `name`, `description`, `skills`) whenever a bot has `delegate_to_bot` allowed.

- [ ] **Step 1: Write failing tests in `tests/bot/test_desktop_room.py`**

Cover: (a) `BotStore.append_room_message` / `list_room_messages` persistence and 500-row cap; (b) `DesktopRoomAdapter.submit_user_message` routes `@bot-a` to `bot-a`, and routes unmentioned message to `default_bot_id`; (c) `@bot-b` receives recent 10 room messages (capped at 4000 chars) as shared context prefix while scheduled/external sessions remain isolated; (d) `BotGateway` injects peer roster (`id + name + description`) when `delegate_to_bot` is allowed and emits `bot_state` & `delegation_event` to `event_listener`.

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/bot/test_desktop_room.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `room_messages` in `store.py`, `DesktopRoomAdapter` in `channels/desktop_room.py`, and peer injection / event hooks in `gateway.py`**

Keep `DesktopRoomAdapter` pure stdlib + `zenagent.bot` types. Ensure `BotGateway` emits structured `bot_event` payloads (`bot_state`, `delegation_event`, `approval_updated`, `room_delta`, `room_message`) without breaking existing `tests/bot/test_gateway.py` or `tests/bot/test_delegation.py`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/bot/test_desktop_room.py tests/bot/test_gateway.py tests/bot/test_delegation.py tests/bot/test_store.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/bot/store.py zenagent/bot/channels/desktop_room.py zenagent/bot/channels/__init__.py zenagent/bot/gateway.py tests/bot/test_desktop_room.py
git commit -m "feat(bot): add DesktopRoomAdapter, room_messages store, peer discovery, and gateway event hooks"
```

---

### Task 4: In-Process Bot Host (`InProcessBotHost`) & Extended `zen rpc` Bot Protocol

**Files:**
- Create: `zenagent/cli/rpc/bot_host.py`
- Modify: `zenagent/cli/rpc/bot_bridge.py`
- Modify: `zenagent/cli/rpc/host.py`
- Modify: `zenagent/cli/rpc/protocol/_host.py`
- Modify: `desktop/src/rpc/wire.gen.ts` (regenerated via `uv run python scripts/gen_rpc_ts.py`)
- Test: `tests/bot/test_inprocess_bot_host.py`

**Interfaces:**
- Consumes: `BotGateway`, `TriggerScheduler`, `DesktopRoomAdapter`, `save_bot_spec`, `delete_bot_spec`, `scan_directory_for_bots`, `apply_bot_drafts`, `SecretResolver`.
- Produces:
  - `InProcessBotHost(send_event: Callable[[dict[str, Any]], None], *, bots_dir: Path | None = None, data_dir: Path | None = None, socket_path: Path | None = None)`
    - `async def auto_start_if_configured() -> dict[str, Any]`
    - `async def start() -> dict[str, Any]` / `async def stop(grace_sec: float = 10.0) -> dict[str, Any]`
    - `def is_external_gateway_active() -> bool` (probes `control.sock`; when active, enters `mode="external_bridge"` without starting duplicate gateway/adapters)
    - `def set_secret(key: str, value: str) -> str` (stores in `0o600` `~/.zenagent/bot/secrets.json` or Keychain and returns `secret://<key>`)
    - Full `bot` RPC ops handled in `bot_bridge.py`: `status`, `engine.start`, `engine.stop`, `bots.list`, `bots.save`, `bots.delete`, `bots.toggle`, `secrets.set`, `import.scan_directory`, `import.apply`, `room.send`, `room.history`, `triggers.list`, `triggers.run_now`, `sessions.list`, `sessions.read`, `approvals.list`, `approvals.decide`.
  - Push frames via `host._send({"type": "bot_event", "kind": ..., ...})`.

- [ ] **Step 1: Write failing tests in `tests/bot/test_inprocess_bot_host.py`**

Cover: (a) `auto_start_if_configured` starts engine when enabled bots exist and stays idle when dir is empty or all disabled; (b) external `control.sock` active causes graceful fallback to `mode="external_bridge"`; (c) missing optional channel SDK (`lark_oapi`) marks that channel `missing_dependency` while room + other bots stay running; (d) crashing adapter/bot task emits `bot_event(kind="channel_error"|"bot_error")` without crashing host; (e) `secrets.set` writes `0o600` file and returns `secret://...` without echoing plaintext; (f) `RpcHost.close()` cleanly stops `InProcessBotHost`; (g) `bots.save`, `bots.toggle`, `bots.delete`, `room.send`, `triggers.run_now`, `approvals.decide` all work end-to-end through `bot_dispatch`.

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/bot/test_inprocess_bot_host.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `bot_host.py`, wire `bot_bridge.py` & `host.py`, register ops in `protocol/_host.py`, and regenerate `wire.gen.ts`**

Hook `self._bot_host = InProcessBotHost(self._send)` into `RpcHost` (`__init__`, startup auto-start task, and `close()`). Keep all existing `test_rpc_bot_bridge.py` tests passing. Run `uv run python scripts/gen_rpc_ts.py` to update `desktop/src/rpc/wire.gen.ts`.

- [ ] **Step 4: Run tests and checks**

Run: `uv run pytest tests/bot/ tests/test_layering.py -v && uv run ruff check zenagent/bot zenagent/cli/rpc/ && uv run mypy zenagent/bot zenagent/cli/rpc/bot_host.py zenagent/cli/rpc/bot_bridge.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/bot_host.py zenagent/cli/rpc/bot_bridge.py zenagent/cli/rpc/host.py zenagent/cli/rpc/protocol/_host.py desktop/src/rpc/wire.gen.ts tests/bot/test_inprocess_bot_host.py
git commit -m "feat(rpc): host BotGateway in-process inside RpcHost with live bot_event push"
```

---

### Task 5: Desktop `botStore` Refactor for Real-Time `bot_event` Stream & Workbench State

**Files:**
- Modify: `desktop/src/state/botStore.ts`
- Modify: `desktop/src/rpc/client.ts` (dispatch `type === 'bot_event'` frames to registered listener)
- Test: `desktop/tests/botStore.test.ts`

**Interfaces:**
- Consumes: `bot` RPC ops and `bot_event` frames from Task 4 (`wire.gen.ts`).
- Produces:
  - `BotWorkbenchDrawer = null | { kind: 'approval'; ticketId: string } | { kind: 'transcript'; sessionKey: string } | { kind: 'editor'; botId: string | null } | { kind: 'importer' }`
  - `useBotStore` state & actions:
    - State: `engineStatus`, `bots`, `selectedView: 'room' | { botId: string }`, `drawer`, `roomMessages`, `triggers`, `sessions`, `tickets`, `importScanResult`, `busyAction`, `notice`
    - Actions: `bootstrap()`, `handleBotEvent(frame)`, `startEngine()`, `stopEngine()`, `saveBot(spec)`, `toggleBot(botId, enabled)`, `deleteBot(botId)`, `setSecret(key, value)`, `scanDirectory(path, useLlm)`, `applyImport(drafts)`, `sendRoomMessage(text, mentions, defaultBotId)`, `runTriggerNow(triggerId)`, `decideTicket(ticketId, decision)`, `openDrawer(drawer)`, `closeDrawer()`

- [ ] **Step 1: Write failing tests in `desktop/tests/botStore.test.ts`**

Cover: (a) `handleBotEvent` merges rapid `room_delta` chunks idempotently by `message_id`/`trace_id`, attaches `delegation_event` cards under parent message, and updates `bot_state` indicators; (b) `approval_updated` adds pending tickets and marks decided tickets terminal without leaving stale busy state; (c) `saveBot`, `toggleBot`, `deleteBot`, `scanDirectory`, `applyImport`, `sendRoomMessage`, and `runTriggerNow` send the exact RPC ops and update local store state.

- [ ] **Step 2: Run test to verify failure**

Run: `cd /Users/mac/zen-agent/desktop && node --test tests/botStore.test.ts`
Expected: FAIL.

- [ ] **Step 3: Implement `desktop/src/rpc/client.ts` `bot_event` routing and refactor `desktop/src/state/botStore.ts`**

Subscribe `useBotStore.getState().handleBotEvent` to incoming `bot_event` frames so the UI no longer relies on 2-second polling. Keep backward compatibility for existing `setBotTransport` test hook.

- [ ] **Step 4: Run Desktop tests**

Run: `cd /Users/mac/zen-agent/desktop && node --test tests/botStore.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add desktop/src/rpc/client.ts desktop/src/state/botStore.ts desktop/tests/botStore.test.ts
git commit -m "feat(desktop): upgrade botStore to live bot_event stream and workbench state"
```

---

### Task 6: Desktop Three-Column Command Center UI (Top Bar, Roster Rail, Schedule Rail, Room & Bot Detail)

**Files:**
- Modify: `desktop/src/ui/bot/BotPage.tsx`
- Modify: `desktop/src/ui/bot/BotPage.module.css`
- Create: `desktop/src/ui/bot/BotTopBar.tsx`
- Create: `desktop/src/ui/bot/BotRoster.tsx`
- Create: `desktop/src/ui/bot/BotRoomView.tsx`
- Create: `desktop/src/ui/bot/BotDetailView.tsx`
- Modify: `desktop/src/i18n/messages-bot.ts`

**Interfaces:**
- Consumes: `useBotStore` (Task 5), existing `ScheduleRail` (`desktop/src/ui/automations/ScheduleRail.tsx`).
- Produces: Three-column `BotPage` shell matching Spec §3.1/§3.2, with slot for right-hand inspector drawer (completed in Task 7) and zh/en copy in `messages-bot.ts` only.

- [ ] **Step 1: Add zh/en copy keys to `desktop/src/i18n/messages-bot.ts` and verify parity**

Add all workbench labels, statuses, channel health badges, room composer placeholders, and drawer headers in both `botZh` and `botEn` (do not edit `desktop/src/i18n/messages.ts`).

- [ ] **Step 2: Build `BotTopBar.tsx`, `BotRoster.tsx`, `BotRoomView.tsx`, `BotDetailView.tsx`, and wire `BotPage.tsx`**

- `BotTopBar`: engine status pill (`运行中`/`已暂停`/`外部网关只读`), active bot count, Feishu/DingTalk health dots with error tooltip, `[暂停/启动]`, `[从目录导入]`, `[+新建]`.
- `BotRoster`: pinned `⚠ 待审批 (N)` section (collapsed when 0), `# 协作大厅` entry, and team member list with live status dots (`running`/`waiting_approval`/`idle`/`disabled`).
- `BotRoomView`: top `ScheduleRail` showing today's bot triggers (clicking a node opens transcript drawer), live message feed with streaming text, collapsible tool bars, nested `delegation_event` cards, `[飞书]`/`[钉钉]`/`[定时]` activity badges, and `@mention` + default triage selector composer.
- `BotDetailView`: selected bot header (workspace, model, enabled toggle, edit button, run-now button), triggers list, channel bindings, and isolated run history.

- [ ] **Step 3: Run Desktop tests, build, and `check_shape.py`**

Run: `cd /Users/mac/zen-agent/desktop && pnpm test && pnpm build && cd /Users/mac/zen-agent && uv run python scripts/check_shape.py`
Expected: PASS (`architecture shape: ok`).

- [ ] **Step 4: Commit**

```bash
git add desktop/src/ui/bot/ desktop/src/i18n/messages-bot.ts
git commit -m "feat(desktop): build three-column Bot Command Center UI with room and schedule rail"
```

---

### Task 7: Desktop Inspector Drawers (Approval, Transcript, Bot Editor, Directory Importer) & Full Gate Verification

**Files:**
- Create: `desktop/src/ui/bot/BotApprovalDrawer.tsx`
- Create: `desktop/src/ui/bot/BotTranscriptDrawer.tsx`
- Create: `desktop/src/ui/bot/BotEditorDrawer.tsx`
- Create: `desktop/src/ui/bot/BotImportDrawer.tsx`
- Modify: `desktop/src/ui/bot/BotPage.tsx`
- Modify: `desktop/src/ui/bot/BotPage.module.css`
- Test: `desktop/tests/botWorkbench.test.ts`

**Interfaces:**
- Consumes: `useBotStore` actions (Task 5), `ScheduleField` (`desktop/src/ui/automations/ScheduleField.tsx`).
- Produces: Complete right-hand drawer suite wired into `BotPage.tsx` with overlay fallback on narrow viewports (`< 1100px`).

- [ ] **Step 1: Write failing UI/workflow tests in `desktop/tests/botWorkbench.test.ts`**

Verify: (a) editor drawer submits `secrets.set` before `bots.save` so channel config persists only `secret://...` and never plaintext; (b) importer drawer handles `mode="llm"` and `mode="fallback"` drafts, lets user toggle selection/shared skills, and dispatches `import.apply`; (c) approval drawer disables buttons while busy and clears pending badge upon `approval_updated`.

- [ ] **Step 2: Run test to verify failure**

Run: `cd /Users/mac/zen-agent/desktop && node --test tests/botWorkbench.test.ts`
Expected: FAIL.

- [ ] **Step 3: Implement all four drawers and wire them into `BotPage.tsx`**

- `BotApprovalDrawer`: tool name, risk badge, args preview, countdown, source badge, `[允许一次]` / `[本会话允许]` / `[拒绝]`.
- `BotTranscriptDrawer`: read-only banner + `TranscriptBuilder` view rendering.
- `BotEditorDrawer`: name, id, description, workspace root, model, system prompt, Skills multi-select + extra skill dirs, permission mode (`read_only`/`ask`/`auto`), triggers using `ScheduleField`, and Feishu/DingTalk channel binding with secret input routed exclusively through `secrets.set`.
- `BotImportDrawer`: directory path input, "智能分组 (LLM)" / "快速 1:1" toggle, preview checklist with editable bot names/descriptions/shared skills, and batch create button.

- [ ] **Step 4: Run full repository verification gates**

Run:
```bash
cd /Users/mac/zen-agent
uv run pytest tests/bot/ tests/test_layering.py tests/test_mcp_servers_allow.py
uv run python scripts/check_shape.py
uv run ruff check zenagent/bot zenagent/cli/bot_cmd.py zenagent/cli/rpc/ tests/bot
uv run mypy zenagent/bot zenagent/cli/bot_cmd.py zenagent/cli/rpc/bot_host.py zenagent/cli/rpc/bot_bridge.py
cd /Users/mac/zen-agent/desktop && pnpm test && pnpm build
```
Expected: All commands exit 0 (`architecture shape: ok`, 0 ruff/mypy errors, all Python & Desktop tests pass, Vite build succeeds).

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/bot/ desktop/tests/botWorkbench.test.ts
git commit -m "feat(desktop): add Bot workbench drawers for approvals, transcripts, editor, and skill directory import"
```
