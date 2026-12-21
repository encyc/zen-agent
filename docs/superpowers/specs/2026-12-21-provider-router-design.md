# Provider Router Design

**Date:** 2026-12-21
**Status:** Approved
**Scope:** Coding Agent (`subagent`), Coding Swarm (`swarm`), Bot (`BotSlot` via shared `Runtime`), Config/RPC/Settings UI

---

## 1. Intent & Why

Zen Agent currently binds every execution unit (main coding agent, subagents, swarm coordinator, swarm workers such as Alice, and bots) to a static `provider/model-id`—either inherited from the parent/coordinator or manually passed as an explicit model string. In practice, most delegated tasks have widely varying difficulty: quick file lookups, log parsing, or small edits do not need an expensive frontier reasoning model, while cross-module refactors or root-cause debugging do.

The goal of the **Provider Router** is to let users **control LLM cost dynamically based on task difficulty** without sacrificing quality or breaking prompt caching on the primary conversation:

- Users configure three capability tiers in Settings—`fast`, `balanced`, and `strong`—each mapped to a `provider/model-id`, plus an explicit **enable/disable toggle**.
- The **primary agent** (Coding main agent, Swarm coordinator, Bot primary session) stays pinned to the model the user/bot selected in the composer or bot spec—never silently switched mid-conversation.
- When delegating work (**Subagent** or **Swarm Worker** such as Alice, including from inside a Bot), the delegator chooses a difficulty tier (`fast` / `balanced` / `strong`), and the Provider Router resolves that tier to the configured `(Model, api_key)` with graceful fallback.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Three-tier user configuration with explicit opt-in**: Users configure `enabled`, `fast`, `balanced`, and `strong` in `~/.zenagent/config.toml` (`[router]`) and via Desktop / TUI Settings. Disabled by default (`enabled = false`).
2. **Unified resolution layer**: A single `ProviderRouter` module resolves `(tier, explicit_model, fallback_model)` across `subagent`, `swarm` (both coordinator→worker and worker→helper), and `bot` (via shared `Runtime`).
3. **Strong-typed `tier` tool parameter**: `subagent` and `swarm` (`action="add"` and `action="model"`) accept `tier: "fast" | "balanced" | "strong"`, separated cleanly from explicit `model: "provider/model-id"`.
4. **Dynamic prompt & schema alignment**: When `router.enabled` is true, coordinator/subagent guidance explicitly instructs the delegator how to pick `fast`/`balanced`/`strong` (overriding the legacy "never pick a different model" rule in `swarm_coordinator.md`). When disabled, prompts and behavior remain unchanged.
5. **Graceful degradation**: If Router is disabled, a requested tier is unconfigured, or the tier's provider lacks a valid API key / was removed from catalog, resolution falls back cleanly to the parent/coordinator's live model and records the fallback reason—never crashing a delegated task unnecessarily.
6. **Observability**: Subagent run records, Swarm `MemberRecord`, and UI surfaces record both `requested_tier` and the resolved `provider/model-id` (plus fallback indicator when applicable).
7. **Hot reload**: Changing `[router]` in Settings takes effect immediately for subsequent dispatches across live runtimes (including active Bot slots) without restarting the app.

### Non-Goals
- **No automatic switching of the primary agent / coordinator / bot main conversation**: Primary sessions always honor the composer-selected or bot-configured model.
- **No LLM-based pre-classifier or heuristic difficulty scorer**: Difficulty judgment belongs to the delegating agent (main agent / coordinator), not an extra latency-adding classifier model.
- **No per-tier multi-model fallback chains, rate-limit circuit breakers, or cost-budget caps in v1**: Each tier maps to a single `provider/model-id` with fallback to parent/coordinator model. (Data structures should remain extensible for multi-candidate chains later.)
- **No automatic routing of internal utility calls** (`compact`, `auto_title`, `btw`, `goal/verifier`): Out of scope for v1; they continue using the main agent's model.

### Anti-Goals (Failure Modes to Avoid)
- **Silent prompt-cache busting**: Never switch the main agent's model mid-turn or mid-session behind the user's back.
- **Contradictory system prompts**: Never leave `swarm_coordinator.md` saying *"Never pick a different model on your own initiative"* while Router mode is enabled.
- **Breaking explicit model overrides**: Passing an explicit `model="provider/model-id"` (e.g., when the user explicitly requests a specific model) must continue to work identically whether Router is enabled or disabled.
- **Project-repo hijacking**: A checked-out repository's `.zenagent/config.toml` must not silently redirect user billing to an arbitrary expensive tier—keep `[router]` consistent with global user settings (see §5.1).

---

## 3. Constraints

- **Kernel dependency discipline**: `zenagent/providers/router.py` must use only Python standard library + existing `zenagent.providers.catalog` types (no new third-party dependencies).
- **Surgical TOML persistence**: Writing `[router]` from Settings UI must preserve comments and unrelated sections in `~/.zenagent/config.toml`, following the exact pattern in `zenagent/providers/config_store.py` (atomic temp-file + `tomllib.loads` validation + `os.replace`).
- **Strict `provider/model-id` identity**: Tier targets stored in config must use qualified `provider/model-id` references (consistent with `resolve_model_ref` across Zen Agent; bare model IDs are rejected on write).
- **Backward compatibility**: Existing `config.toml` files without `[router]`, persisted `SwarmState` / `MemberRecord` JSON without `tier`, and existing `subagent` / `swarm` tool calls without `tier` must continue to load and execute without errors.
- **Five-surface / RPC architecture**: Configuration mutations go through RPC (`zenagent/cli/rpc/`) and broadcast reload to live runtimes + resident slots (matching `ops_providers.py` and `provider_reload.py`).

---

## 4. Approaches Considered

### Approach A: `ProviderRouter` + Overload Existing `model` Parameter (Tier Aliases)
Reuse `subagent(model=...)` and `swarm(..., model=...)` so `model` accepts either `"fast" | "balanced" | "strong"` or `"provider/model-id"`.
- **Pros**: Minimal tool-schema diff; no new fields on `MemberRecord` or `SubagentRun`.
- **Cons**: `model` stays an unconstrained JSON Schema `string` (cannot enforce `enum`), increasing LLM hallucination/typo rate; conflates "difficulty-based routing" with "explicit user model override"; harder for UI to show tier provenance.

### Approach B: `ProviderRouter` + Explicit `tier` Parameter Separated from `model` **(Selected)**
Add a dedicated `tier: enum["fast", "balanced", "strong"]` parameter to `subagent` and `swarm` (`add` / `model`), while keeping `model: "provider/model-id"` strictly for explicit overrides. Resolution layer also tolerates a tier name accidentally passed in `model` as a defensive fallback.
- **Pros**: JSON Schema `enum` enforces valid tiers; clean separation of intent (`model` = explicit override, `tier` = difficulty routing); first-class observability (`tier` + resolved `model` + `fallback_reason`) in `MemberRecord`, `SubagentRun`, and UI; clean foundation for future per-tier cost analytics or fallback lists.
- **Cons**: Slightly wider surface (adds optional `tier` to tool schemas, `MemberRecord`, `SubagentRun`, and transcript metadata), still small and fully backward-compatible.

### Approach C: Built-in Rule Engine / Small-Model Difficulty Classifier *(Rejected)*
Intercept task prompts with a heuristic scorer or fast classifier LLM before spawning workers.
- **Why rejected**: Contradicts the user's decision that the main agent / coordinator judges difficulty; adds latency, extra API dependency, and opaque misclassifications.

**Decision:** The user selected **Approach B**.

---

## 5. Architecture & Detailed Design

### 5.1 Configuration Schema (`~/.zenagent/config.toml`)

Add a new global-only `[router]` table to `UserConfig` (`zenagent/config.py`) and add `"router"` to `_TOP_LEVEL_KEYS` and `_GLOBAL_ONLY_SECTIONS` (so untrusted project repos cannot override the user's cost routing):

```toml
[router]
enabled = true
fast = "google/gemini-2.5-flash"
balanced = "anthropic/claude-sonnet-4-5"
strong = "anthropic/claude-opus-4-6"
```

Data model in `zenagent/providers/router.py`:

```python
TierName = Literal["fast", "balanced", "strong"]
VALID_TIERS: tuple[TierName, ...] = ("fast", "balanced", "strong")

@dataclass(frozen=True)
class RouterConfig:
    enabled: bool = False
    fast: str = ""
    balanced: str = ""
    strong: str = ""

    def target_for(self, tier: TierName) -> str: ...
    def configured_tiers(self) -> dict[TierName, str]: ...
```

Validation rules on load (`config.py`):
- Unknown keys inside `[router]` raise `UnknownConfigField` (matching existing strict config parsing).
- `enabled` must be a `bool` (default `False`).
- `fast`, `balanced`, `strong` must be `str` (default `""`). Empty string means "unconfigured". Non-empty strings must contain `"/"` (`provider/model-id`); malformed values produce a config warning and are treated as unconfigured rather than crashing boot.

Persistence (`zenagent/providers/config_store.py`):
- Add `upsert_router_config(path: Path, config: RouterConfig) -> None` using the existing `_strip_target_tables(..., (("router",),))` + `_splice_block` + `_atomic_write_toml` machinery so comments and other tables in `~/.zenagent/config.toml` remain untouched.

---

### 5.2 Core `ProviderRouter` Resolution Logic (`zenagent/providers/router.py`)

```python
@dataclass(frozen=True)
class RouteDecision:
    model: Model
    api_key: str
    requested_tier: TierName | None = None
    source: Literal["explicit", "tier", "inherit", "fallback"] = "inherit"
    fallback_reason: str | None = None
```

`ProviderRouter.resolve(...)`:
Inputs:
- `catalog: dict[str, ProviderConfig]`
- `config: RouterConfig`
- `fallback_model: Model` (the caller's baseline `Model`: e.g. `profile.model_override` if resolved, else parent agent's live `Model`, or in Swarm the spawning caller's `Model`)
- `fallback_api_key: str` (matching API key for `fallback_model`)
- `explicit_model: str = ""` (from explicit `model` tool argument only — **not** `profile.model_override`)
- `tier: str = ""` (from `tier` tool argument)
- `strict: bool = False` (when `True`, used by `swarm(action="model")`, an unavailable/disabled/unconfigured `tier` raises `ValueError` instead of silently falling back)
- `resolve_key: Callable[[dict[str, ProviderConfig], Model], str | None]` (defaults to `api_key_for`)

**Precedence & Fallback Algorithm:**
1. **Defensive tier-in-`model` normalization**: If `not tier` and `explicit_model.strip().lower() in VALID_TIERS`, treat it as `tier = explicit_model.strip().lower()` and clear `explicit_model`.
2. **Explicit `model` wins**: If `explicit_model.strip()` is non-empty:
   - Resolve via `resolve_model_ref(catalog, explicit_model)` and check `resolve_key`.
   - If invalid or missing API key, raise `ValueError` (preserving existing fail-fast contract for explicit model requests).
   - Return `RouteDecision(model, key, requested_tier=None, source="explicit")`.
3. **No `tier` requested**:
   - Return `RouteDecision(fallback_model, fallback_api_key, requested_tier=None, source="inherit")`.
4. **`tier` requested**:
   - Validate `tier` is in `VALID_TIERS` (if invalid, raise `ValueError`).
   - Determine failure reason if tier cannot be used:
     - `not config.enabled` → `"router_disabled"`
     - `not config.target_for(tier)` → `f"tier_{tier}_unconfigured"`
     - `resolve_model_ref(catalog, target_ref)` fails or `resolve_key(...) is None` → `f"tier_{tier}_unavailable:{target_ref}"`
   - If valid and available:
     - Return `RouteDecision(resolved, key, requested_tier=tier, source="tier")`.
   - If unavailable:
     - When `strict=True`: raise `ValueError` with a clear message naming the reason (preventing no-op/misleading hot-switches).
     - When `strict=False`: return `RouteDecision(fallback_model, fallback_api_key, requested_tier=tier, source="fallback", fallback_reason=reason)`.

**Thinking level derivation**:
- Consistent with existing behavior in `subagent/policy.py` and `app/swarm_wiring.py`:
  - When `source in ("explicit", "tier")`: `thinking = "high" if decision.model.reasoning else "off"`.
  - When `source in ("inherit", "fallback")`: preserve parent/coordinator's `thinking`.

---

### 5.3 Subagent Integration (`zenagent/subagent/` & `zenagent/app/runtime/assembly.py`)

1. **Tool schema (`zenagent/subagent/tools.py`)**:
   - Add optional `tier` property to `_spawn_schema`:
     ```json
     "tier": {
       "type": "string",
       "enum": ["fast", "balanced", "strong"],
       "description": "Task difficulty tier for Provider Router (fast: simple lookup/edit; balanced: standard coding/tests; strong: complex refactor/debugging). Ignored if explicit model is set or router is disabled."
     }
     ```
   - `SubagentProfile` precedence *(builder call)*:
     `explicit args.model` > `args.tier` (when router enabled & available) > `profile.model_override` > `inherit parent`.
   - Implementation contract: `_resolve_model_settings` first resolves the baseline `(fallback_model, fallback_key, fallback_thinking)` — using `profile.model_override` (and `profile.thinking_override`) if defined on the profile, otherwise the parent agent's live model/key/thinking. It then calls `ProviderRouter.resolve(..., explicit_model=args.model, tier=args.tier, fallback_model=fallback_model, fallback_api_key=fallback_key, strict=False)`.
   - Consequence: if `args.tier` falls back (disabled/unconfigured/unavailable), it naturally falls back to `profile.model_override` (when present) or parent model; if `args.tier` resolves to a tier model (`source == "tier"`), `thinking` is derived from the resolved model (`"high" if model.reasoning else "off"`), not `profile.thinking_override` (matching `args.model` override behavior).
2. **Policy resolution (`zenagent/subagent/policy.py`)**:
   - Pass a live `route_model` callback (or `get_router_config` + `catalog`) into `assemble_child_spec` / `_resolve_model_settings` so every dispatch reads the **current** `runtime.user_config.router` and `runtime.catalog` (supporting live Settings toggles without recreating tools).
   - Add `requested_tier: str = ""` and `route_fallback: str = ""` to `ChildSpec` and propagate to `SubagentRun`, `SubagentStore` transcript metadata, and `envelope_text` / tool `details`.
3. **Resume behavior (`subagent(resume=...)`)**:
   - When resuming a finished/stopped subagent without specifying a new `model` or `tier`, keep the previous run's model (existing behavior). If a new `tier` or `model` is explicitly passed on resume, re-resolve through `ProviderRouter`.

---

### 5.4 Swarm Integration (`zenagent/swarm/` & `zenagent/app/swarm_wiring.py`)

1. **Domain metadata (`zenagent/swarm/types.py` & wire types)**:
   - Add two optional fields to `MemberRecord` (serialized in `to_json` / `from_json` with default `""` for backward compatibility, and mirrored in `zenagent/cli/rpc/protocol/_swarm.py` → `desktop/src/rpc/wire.gen.ts`):
     - `tier: str = ""` — set to `"fast" | "balanced" | "strong"` **only** when `source == "tier"` (cleared to `""` on explicit/inherit/fallback so UI never misleads with e.g. `fast → claude-opus`).
     - `route_fallback: str = ""` — non-empty reason (e.g. `"fast:tier_fast_unconfigured"`) when a requested tier fell back on `add`, else `""`.
2. **Tool surface (`zenagent/swarm/tools.py`)**:
   - Add optional `tier` property (`enum: ["fast", "balanced", "strong"]`) to the `swarm` tool schema for both `action="add"` and `action="model"`.
   - In `_exec_swarm_add`: pass `tier=args.get("tier")` to `session.add_members(...)`.
   - In `_exec_swarm_model`: accept either `model` or `tier` (at least one required); pass both to `session.switch_model(...)`.
3. **Host callbacks (`zenagent/swarm/runtime.py` & `zenagent/app/swarm_wiring.py`)**:
   - Extend `SwarmHostCallbacks` with `resolve_worker_route(model_spec: str | None, tier: str | None, *, fallback_model_ref: str, strict: bool = False) -> tuple[str, str, str]` (returning `(resolved_model_ref, effective_tier, route_fallback)`), backed by `ProviderRouter.resolve(...)` reading live `self._runtime.user_config.router` and `self._runtime.catalog`.
   - **Fallback baseline *(builder call)***: `fallback_model_ref` is always the **spawning caller's** model (`coordinator_model` when coordinator calls `add`, or the calling worker's `rec.model` when a worker spawns a helper), preserving existing inheritance semantics.
   - When `action="add"` is called (`strict=False`):
     - Coordinator (or a worker spawning a helper) can pass `tier="fast" | "balanced" | "strong"`.
     - `MemberRecord` stores `model=resolved_model_ref`, `tier=effective_tier`, and `route_fallback=route_fallback`.
     - If `route_fallback` is non-empty, include a concise note in the tool result (e.g. `tier 'fast' unavailable; fell back to <caller_model>`).
   - When `action="model"` is called with `tier` (`strict=True` *(builder call)*):
     - If Router is disabled or the requested tier is unconfigured/unavailable, `resolve_worker_route(..., strict=True)` raises `ValueError` and `swarm(action="model")` returns a tool error **without** stopping/restarting the worker. This prevents misleading "switched" restarts or escalation loops when `strong` is unavailable.
     - On success, updates `member.model`, `member.tier = effective_tier`, `member.route_fallback = ""`, and triggers existing hot-switch / reload behavior.
   - Note on `action="model"` targeting `coordinator` (or omitted `name`):
     - Coordinator stays pinned to the user's composer model unless the user explicitly asks to switch it; `tier` on `action="model"` is primarily for workers (if passed for coordinator, it still resolves via `ProviderRouter(..., strict=True)` if explicitly invoked).
4. **Swarm roster & UI snapshot**:
   - `MemberRecord.to_json()` exposes `tier` and `route_fallback` so Desktop Swarm panel / TUI status can render `Alice · fast → google/gemini-2.5-flash` (when `tier` is set), or show a subtle fallback badge when `route_fallback` is non-empty.

---

### 5.5 Dynamic Prompt Alignment (`zenagent/prompts/` & `zenagent/swarm/prompts.py`)

This is essential so the delegating agent actually uses the tiers when enabled and stays quiet when disabled:

1. **Swarm Coordinator Prompt (`zenagent/prompts/blocks/swarm_coordinator.md` + `zenagent/swarm/prompts.py`)**:
   - Replace the hardcoded `- **Model choice**: ...` line with a template slot `{{model_choice_guidance}}`.
   - When `router.enabled` is `False`: render the exact existing guidance (*"Always omit `model` on `add` so every worker runs on your own model..."*).
   - When `router.enabled` is `True`: render tier-routing guidance listing which tiers are configured (e.g. `fast`, `balanced`, `strong`), explaining when to pick each:
     - `fast`: read-only searches, doc/comment edits, simple boilerplate, straightforward verification.
     - `balanced`: standard feature implementation, unit tests, moderate bug fixes, code review.
     - `strong`: complex architecture, cross-module refactors, tricky concurrency/root-cause debugging.
     - Omit `model` unless the user explicitly requested a specific `provider/model-id`; pass `tier` on `add`, and use `swarm(action="model", name=..., tier="strong")` if a worker hits a harder-than-expected problem.
2. **Coding / Bot System Prompt (`zenagent/prompts/blocks/system/` & `zenagent/app/runtime/`)**:
   - When `router.enabled` is `True`, inject a concise 3–4 line routing block into the main agent's system prompt (alongside subagent guidance) explaining that `subagent(tier="fast"|"balanced"|"strong")` is enabled and when to pick each tier to save cost.
   - When `router.enabled` is toggled via Settings UI / RPC, recompose the system prompt on live runtimes (deferring to idle if currently streaming, matching `skills_recompose.py` / `provider_reload.py`).
3. **Swarm Worker Prompt (`zenagent/prompts/blocks/swarm_worker.md`)**:
   - Workers that spawn helpers also inherit the same `tier` capability on `swarm(action="add", ...)`; include a one-line note when `router.enabled` is `True`.

---

### 5.6 Bot Compatibility

Because `BotSlot` (`zenagent/bot/gateway.py`) boots a standard `Runtime` via `prepare(options, views=True)`:
- The Bot's own conversation model remains `spec.runtime.model` (or session `model_override`), untouched by Router.
- Any `subagent` or `swarm` worker spawned by the Bot automatically reads `runtime.user_config.router` and routes through `ProviderRouter`.
- **Hot-reload scope *(builder call)***:
  - `ops_providers.py` currently only reloads coding `SlotPool` slots; extend router/provider reload to also invoke an in-process `InProcessBotHost` / `BotGateway.reload_providers()` helper that iterates `BotGateway._slots` (`SlotRegistry`) and reloads each live `slot.runtime` (plus system-prompt recompose when idle).
  - External standalone Bot Daemons connected via `control.sock` (`external_bridge` mode) are **not** live-reloaded over IPC in v1; they pick up updated `[router]` settings when new slots boot or on daemon restart. (Adding cross-process reload over `LocalControlPlane` can be a clean follow-up if needed.)

---

### 5.7 RPC & Settings UI

#### RPC (`zenagent/cli/rpc/ops_providers.py` or new `ops_router.py` dispatched via `providers` / `router`)
Expose two simple wire operations (consistent with `ops_providers.py`):
- `router_get` (or included in `providers` `list` snapshot): returns
  ```json
  {
    "enabled": false,
    "fast": "google/gemini-2.5-flash",
    "balanced": "anthropic/claude-sonnet-4-5",
    "strong": "anthropic/claude-opus-4-6"
  }
  ```
- `router_save` *(validation rules — builder call)*:
  - Validates `enabled` (`bool`) and that each non-empty tier is formatted as `provider/model-id`.
  - **Global catalog boundary**: Because `[router]` is stored globally in `~/.zenagent/config.toml`, tier dropdowns and `router_save` validate against the **global catalog** (packaged + global custom providers, excluding `source_layer == "project"`), preventing repo-local custom providers from leaking into global config.
  - **Stale / keyless tier handling**:
    - Missing API keys do **not** block `router_save` (the UI displays an inline warning, and runtime gracefully falls back until the key is configured).
    - When `enabled == False`, unknown/removed models in existing tiers do **not** block saving, so users can always disable Router or clear stale entries without getting trapped.
    - When `enabled == True`, any non-empty tier must exist in the global catalog (empty string `""` is allowed and means "unconfigured / inherit parent").
  - Writes `[router]` to `~/.zenagent/config.toml` via `upsert_router_config`, calls `reload_providers` + system-prompt recompose across live coding runtimes and in-process `BotGateway` slots, and returns the updated router config + `apply_pending` flag if any runtime is mid-stream.

#### Desktop Settings UI (`desktop/src/ui/pages/ModelSettings.tsx`)
Add a **"Model Router" (模型路由)** section at the top of `ModelSettings` (right above or below the Model Providers list):
- **Header + Toggle switch**: Enable / Disable Provider Router (`router.enabled`), with a one-line explanation (*"Main agent / Coordinator stays on the composer model; Subagents and Swarm workers route by task difficulty."*).
- **Three Tier Selectors**: `Fast` / `Balanced` / `Strong` dropdowns populated from the **global** model catalog (filtering out `source_layer === 'project'`, showing provider + model + inline warning badge if a selected model is missing its API key or was removed). Allow clearing a tier to "Unconfigured (inherit parent)".
- **Auto-save or Save button** calling `router_save` with inline feedback.

#### TUI / CLI Surface
- Respect `[router]` from `~/.zenagent/config.toml` automatically.
- Optional `/router` slash command (or subcommand under `/model` / settings) to view status (`on/off` + `fast`/`balanced`/`strong` mappings) and toggle `on`/`off` from TUI.

---

## 6. Testing & Verification Strategy

1. **Unit tests (`tests/test_provider_router.py`)**:
   - Precedence: explicit `model` > `tier` (when enabled) > `profile.model_override` > `inherit`.
   - Defensive tier-in-`model` normalization (`model="fast"` treated as `tier="fast"`).
   - Fallback cases: router disabled, tier unconfigured, tier model removed from catalog, tier provider missing API key.
   - `config.toml` parsing (`load_user_config`), global-only enforcement (project `.zenagent/config.toml` defining `[router]` is rejected), and surgical TOML persistence (`upsert_router_config` preserves comments/unrelated tables).
2. **Subagent & Swarm integration tests**:
   - `subagent(tier="fast")` resolves to fast model, records `requested_tier` and resolved model in `SubagentRun` / details, and falls back cleanly when disabled.
   - `swarm(action="add", name="alice", tier="fast")` and `swarm(action="model", name="alice", tier="strong")` update `MemberRecord.tier` and `MemberRecord.model`, and survive state serialization/deserialization.
   - Dynamic prompt tests: `build_coordinator_prompt` switches model-choice guidance based on `router.enabled`.
3. **RPC & Desktop tests**:
   - `router_get` / `router_save` RPC validation, persistence, and live runtime reload.
   - Desktop `ModelSettings` component renders router toggle + three tier selectors and dispatches `router_save`.

---

## 7. Left to the Builder

- Exact visual styling, spacing, and i18n copy strings in `desktop/src/ui/pages/ModelSettings.tsx` and `messages-settings.ts` (matching existing settings card conventions).
- Whether `router_get` / `router_save` live as actions under `ops_providers.py` or a small dedicated `ops_router.py` mixin (respecting `docs/architecture/budget.json` WMC limits).
- Exact phrasing of the 3–4 line system prompt block for Coding/Bot subagent tier selection (as long as it clearly maps `fast`/`balanced`/`strong` to task difficulty and is omitted when `router.enabled` is `False`).
- Whether TUI `/router` is a standalone slash command or integrated into existing settings/model commands.
