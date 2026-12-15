# Model Provider Settings Redesign

**Date:** 2026-12-15
**Status:** Draft (pending review)

## 1. Intent & Why

Today, `zenagent/catalog.yaml` ships a static list of 17 built-in model providers and their models, while the desktop Settings → Models page (`ModelSettings.tsx`) only lets users paste API keys. Users who want to point a built-in provider at a proxy/relay URL, change or add model IDs, or add a custom OpenAI/Anthropic-compatible provider (or local Ollama/vLLM server) must hand-edit `~/.zenagent/config.toml` — and even in `config.toml`, built-in overrides (`[providers.<id>]`) currently cannot modify the model list.

Because the built-in catalog is a starter preset rather than a cloud-synced registry, users should own and maintain their own provider URLs and model lists directly in the Settings UI, without cluttering the page with dozens of unconfigured providers they never use.

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Custom providers in UI:** Users can add, edit, test, and delete custom model providers (name, base URL, protocol adapter, optional API key, and model list) from Settings.
- **Built-in providers editable & resettable:** Built-in providers keep their official preset URL and model list as starting defaults, but users can freely edit their URL and entire model list (add/rename/remove models) and restore official defaults with one click.
- **Clean configured-only main list:** The Settings → Models page displays **only configured providers** by default, followed by an **「添加新 Provider」** button whose inline panel switches via tabs between **内置服务商 (Built-in)** and **自定义服务商 (Custom)**.
- **Optional `/models` discovery:** Provide an optional「拉取模型列表」action that queries the upstream `/models` endpoint according to protocol, lets users select models to append, and degrades gracefully when a provider does not support `/models`.
- **Single source of truth & hot reload:** Persist structural provider config to `~/.zenagent/config.toml` (shared with CLI/TUI) and secrets to `~/.zenagent/settings.json`, hot-reloading `runtime.catalog` so the desktop model picker reflects changes immediately without restart.

### Non-Goals
- Project-layer (`.zenagent/config.toml`) provider editing from the Settings UI (Settings writes only to the global `~/.zenagent/config.toml`, matching `LimitSettings`).
- Redesigning the Search Providers section (remains as-is below Model Providers).
- Redesigning the TUI `/secrets` screen in this iteration (TUI automatically benefits from the `config.toml` changes on load, and existing `secrets` RPC remains backward-compatible).
- Pricing/cost editing in the basic UI (cost stays optional with 0 defaults for user-added models).

### Anti-Goals
- Never write plaintext API keys into `config.toml` or echo API key values back over RPC.
- Never clobber user comments or unrelated tables (`[limits]`, `[tools]`, `[policy]`, etc.) when writing `config.toml`.
- Never force users to fill in `context_window` / `max_tokens` / `reasoning` just to add a Model ID.
- Never block manual model entry when `/models` discovery fails or is unsupported.

## 3. Constraints

- **Two-file split:** `~/.zenagent/config.toml` holds non-secret configuration; `~/.zenagent/settings.json` (mode `0600`) holds API keys.
- **Surgical TOML writes:** Follow the `zenagent/limits.py` pattern — rewrite only the target `[providers.<id>]` / `[providers.custom.<id>]` blocks atomically, preserving all other bytes in `config.toml`.
- **Wire type parity:** Any new RPC operations added to `zenagent/cli/rpc/protocol/_chat.py` must be reflected in `desktop/src/rpc/wire.gen.ts` via `scripts/gen_rpc_ts.py` (`desktop/tests/wireTypeParity.test.ts` enforces this).
- **UI & i18n checks:** Desktop styles must use existing `--ds-*` / `--dsw-*` tokens (`scripts/check-style-*.mjs`), and all new copy must be added in both `en` and `zh` (`scripts/check_i18n.py`).
- **Multi-protocol gateways:** Built-in providers like `opencode-go` have `adapter == ""` with per-model `adapter` and optional per-model `base_url`; editing must preserve per-model adapter/base_url when present.

## 4. Approaches Considered & Decisions

### A. Built-in Provider Model Editing Semantics
- **Option A (Incremental override):** Keep built-in models as read-only presets with add/rename/hide diffs. Better for automatic catalog upgrades, more complex schema and UI.
- **Option B (Full-list edit + Reset to default — Chosen):** Built-in `catalog.yaml` serves as the starter preset. Once edited, the user's saved model list in `[providers.<id>]` is the source of truth for that provider; clicking「恢复默认」removes the override and restores the packaged preset. Chosen because the built-in catalog rarely changes and Option B gives built-in and custom providers one unified mental model.

### B. Settings Page UI Layout
- **Option 1 (Accordion Inline Editor — Chosen):** Single-column card flow matching `McpSettings` and `LimitSettings`. Configured providers appear as compact cards; clicking「配置」expands the editor inline. Below the list,「添加新 Provider」expands a 2-tab creation panel (`内置服务商` / `自定义服务商`).
- **Option 2 (Slide-over Drawer):** Keeps list compact, but introduces a new interaction pattern absent from all other Settings tabs.
- **Option 3 (Master-Detail Split):** Adding a split inside Settings (which already has a 268px left rail) creates a cramped 3-column layout at typical desktop widths.

## 5. Detailed Design

### 5.1 Configuration Schema (`config.toml` & `catalog.py`)

1. **Relaxed model defaults in `zenagent/providers/catalog.py` (`model_from_mapping`):**
   - For `config.toml` model entries (`model_from_mapping`), only `id` is strictly required (plus `adapter` if the provider itself has no default `adapter`).
   - Default values when omitted:
     - `context_window`: `128000`
     - `max_tokens`: `16384`
     - `reasoning`: `False`
     - `supports_vision`: `False`
     - `cost`: `{}` (all zeros)
     - `compat`: `{}` (dataclass defaults)
   - Packaged `catalog.yaml` (`_provider_from`) keeps strict validation so packaged entries remain complete.

2. **Extended built-in override `[providers.<id>]` in `zenagent/config.py`:**
   - Allowed keys in `[providers.<id>]`: `base_url`, `api_key_env`, and now optional `models` (non-empty array of tables, parsed via `model_from_mapping`).
   - **Per-field layer merging (engineering call):** `_merge_user_configs` merges `provider_overrides[id]` per field (`{**base_override, **layer_override}`) rather than shallow-replacing the provider dict, so a project-level `base_url` override never wipes a global `models` list.
   - **Preserving built-in `compat` / `cost` / `default` (engineering call):**
     - In `providers.save`, if the user only edits the API key of a built-in provider, no `[providers.<id>]` table is written to `config.toml`. If they only edit `base_url` and leave the model list unchanged from packaged defaults, `models` is omitted from `[providers.<id>]`.
     - In `apply_user_config`, when `[providers.<id>]` specifies `models`, any model whose `id` matches a packaged model in that built-in provider automatically inherits the packaged `compat`, `cost`, and `default` unless explicitly overridden in `config.toml`. This ensures editing a built-in provider's model list never silently breaks provider-specific behavior (e.g. DeepSeek `thinking_format`/`requires_reasoning_content_on_assistant` or Z.AI `zai_tool_stream`).
   - Project-layer `.zenagent/config.toml` continues to merge on top of global `~/.zenagent/config.toml` as before.

3. **Custom providers `[providers.custom.<id>]`:**
   - Existing schema (`name`, `base_url`, `api_key_env`, `adapter`, `models`) works with the relaxed model defaults above.
   - Auto-generated provider IDs from UI: slugified from name (lowercase `[a-z0-9-]`, deduplicated if colliding with existing built-in or custom IDs).
   - **`api_key_env` lifecycle & preservation (engineering call):**
     - When creating a custom provider with an API key, assign `ZEN_CUSTOM_<SLUG_UPPER>_API_KEY` (underscores for hyphens) and store the secret in `settings.json`. When created without a key, set `api_key_env = ""` (keyless mode, e.g. Ollama/vLLM). Adding a key later assigns `ZEN_CUSTOM_<SLUG_UPPER>_API_KEY` and updates `config.toml`.
     - Hand-edited `api_key_env` values in `config.toml` (both in `[providers.<id>]` and `[providers.custom.<id>]`) are preserved on UI save rather than overwritten.
     - Clearing a key (`clear_api_key: true`) on a custom provider deletes the stored secret from `settings.json`; if its `api_key_env` is an auto-generated `ZEN_CUSTOM_*_API_KEY`, it also resets `api_key_env = ""` (back to keyless mode). If `api_key_env` was hand-edited, `api_key_env` is preserved and only the stored secret is cleared.
     - Deleting a custom provider (`providers.delete`) only removes keys from `settings.json` whose name starts with `ZEN_CUSTOM_`, never deleting arbitrary shared environment key names.

4. **Surgical TOML Store (`zenagent/providers/config_store.py`):**
   - Functions:
     - `upsert_builtin_override(path, provider_id, *, base_url, api_key_env=None, models=None)` — writes/replaces `[providers.<id>]` and its `[[providers.<id>.models]]` blocks while preserving any existing hand-edited `api_key_env` when `api_key_env is None`. If `base_url` matches packaged default and `models is None` and no custom `api_key_env` exists, removes the redundant table.
     - `delete_builtin_override(path, provider_id)` — removes `[providers.<id>]` and `[[providers.<id>.models]]` (used by「恢复默认」).
     - `upsert_custom_provider(path, provider: ProviderConfig)` — writes/replaces `[providers.custom.<id>]` and `[[providers.custom.<id>.models]]`.
     - `delete_custom_provider(path, provider_id)` — removes `[providers.custom.<id>]` and `[[providers.custom.<id>.models]]`.
   - Preserves all other sections, blank lines, and comments in `~/.zenagent/config.toml`, validates the resulting TOML with `tomllib.loads` before atomic `os.replace`.

### 5.2 Upstream `/models` Discovery (`zenagent/providers/discover.py`)

A dedicated helper `async def fetch_provider_models(base_url: str, adapter: str, api_key: str | None) -> FetchModelsResult`:
- Timeout: 10 seconds, using `default_client()` (respecting proxy/TLS config).
- Protocol dispatch:
  - `openai-completions` / `openai-responses`: `GET {base_url.rstrip("/")}/models`, header `Authorization: Bearer {api_key}` (omitted if no key). Parses `payload["data"][i]["id"]`.
  - `anthropic-messages`: `GET {base_url.rstrip("/")}/v1/models` (or `/models` if `base_url` already ends with `/v1`), headers `x-api-key: {api_key}` + `anthropic-version: 2023-06-01`. Parses `payload["data"][i]["id"]`.
  - `google-generative-ai`: `GET {base_url.rstrip("/")}/models`, query param `key={api_key}`. Parses `payload["models"][i]["name"]` stripping leading `"models/"`.
  - Empty `adapter` (multi-protocol gateway): returns `supported=False` immediately with a clear reason.
- Results are deduplicated and sorted alphabetically.
- Any HTTP 404/405/501, auth error, network error, or unexpected JSON shape returns a structured non-fatal result (`supported: bool`, `models: list[str]`, `message: str`) — never raises an unhandled RPC error.

### 5.3 Runtime Hot-Reload & Multi-Slot Concurrency (`zenagent/app/runtime/core.py` & `zenagent/cli/rpc/host.py`)

Add `Runtime.reload_providers()` to refresh live state after any provider mutation:
1. `Runtime` retains its bootstrap `provider_overrides` (and `options.app`) so reloading never loses host/app-injected providers.
2. Reload packaged catalog (`load_catalog()`), apply `app.providers` + retained `provider_overrides`, then reload global+project `UserConfig` (`load_user_config(cwd=self.root)`) and run `apply_user_config`.
3. Replace `self.catalog` and `self.user_config`.
4. **Streaming concurrency (engineering call):**
   - If `self.agent.is_streaming` is false: immediately reconcile `self.model` (if it still exists in `self.catalog`, rebind `self.model` and `self.agent.model` to the refreshed `Model` object and run `self.reload_api_key()`; if removed, fall back to the first available configured model or `None`).
   - If `self.agent.is_streaming` is true: keep the in-flight turn's `self.agent.model` untouched, replace `self.catalog` immediately so UI listings update, and mark a pending model rebind to apply right after the turn finishes (matching the safe deferred-rebind pattern used by MCP tool refreshes).
5. **Multi-slot broadcast (engineering call):** In `RpcHost`, after `providers.save`, `providers.delete`, or `providers.reset` commits to disk, broadcast `reload_providers()` to all resident `RuntimeSlot` instances so every open project/session stays in sync.

### 5.4 RPC Protocol (`zenagent/cli/rpc/ops_providers.py` & `protocol/_chat.py`)

Add a `providers` op family alongside existing `secrets` (keeping `secrets` intact for Search Providers and backward compatibility):

- **`providers.list`**:
  - Returns:
    - `configured: list[ProviderItem]` — all custom providers, plus any built-in provider that has a configured API key (stored or env), has a `[providers.<id>]` override in `config.toml`, or is the `current` provider. Each item includes `source_layer: "builtin" | "global" | "project"` and `project_overridden: bool` so the UI can surface project-layer shadowing clearly.
    - `available_builtins: list[ProviderPreset]` — remaining unconfigured built-in providers from `catalog.yaml` (id, name, base_url, adapter, api_key_env, models).
  - **Project-layer visibility (engineering call):** Custom providers defined in `<root>/.zenagent/config.toml` (`source_layer == "project"`) are shown with a「项目配置」badge and kept read-only in global Settings (with a hint pointing to `.zenagent/config.toml`). Built-in providers overridden in the project layer show a subtle hint that the current project overrides global settings.
- **`providers.save`**:
  - Payload: `kind: "builtin" | "custom"`, `id?: string` (required for built-in or editing existing custom; optional on create custom), `name?: string`, `base_url: string`, `adapter?: string`, `api_key?: string` (if provided and non-empty, store in `settings.json`; if `clear_api_key: true`, clear stored key), `models: list[ProviderModelInput]`.
  - Validates inputs (non-empty `base_url` with `http://`/`https://`, non-empty `models` list with unique non-empty IDs, valid adapter).
  - Writes `config.toml` + `settings.json`, calls `runtime.reload_providers()`, and returns the refreshed `configured` + `available_builtins` lists plus updated active model ref.
- **`providers.delete`**:
  - Payload: `id: string` (custom provider only).
  - Removes `[providers.custom.<id>]` from `config.toml`, clears its auto-generated `ZEN_CUSTOM_*_API_KEY` from `settings.json` (if present), reloads runtime, returns refreshed lists.
- **`providers.reset`**:
  - Payload: `id: string`, `clear_key?: bool` (built-in provider only).
  - Removes `[providers.<id>]` override from `config.toml`. When `clear_key=true` (used by「移除」to remove a built-in from the configured list), also clears its stored key in `settings.json`. Reloads runtime, returns refreshed lists.
- **`providers.fetch_models`**:
  - Payload: `base_url: string`, `adapter: string`, `provider_id?: string`, `api_key?: string`.
  - Uses draft `api_key` if provided, else looks up stored/env key for `provider_id`. Calls `fetch_provider_models` and returns `{supported, models, message}`.

Regenerate `desktop/src/rpc/wire.gen.ts` using `python3 scripts/gen_rpc_ts.py`.

### 5.5 Desktop Settings UI (`ModelSettings.tsx`)

#### Page Structure
1. **模型服务商 (Model Providers)**
   - **Configured list:** Renders only `configured` providers (custom providers + configured/customized/current built-ins). If empty, shows a concise empty-state prompt.
   - **Collapsed card row:**
     - `28px` monogram | Name + status pills (`当前使用`, `自定义`, `已修改`) | `base_url` (truncated with tooltip) · `{N} 个模型` · Key status (`已配置` / `免 Key` / `环境变量` / `未配置`) | Right actions: `配置` (toggles to `收起`), `测试连接`.
   - **Expanded inline editor (Accordion):**
     - **名称** (editable input for custom; read-only for built-in)
     - **Base URL** (text input; built-in shows a small reset hint if modified from official default)
     - **协议类型 (Adapter)** (dropdown for custom: `OpenAI Completions`, `OpenAI Responses`, `Anthropic Messages`, `Google Gemini`; read-only badge for built-in)
     - **API Key** (password input — placeholder indicates "已配置，留空保持不变" or "可选，留空表示免 Key" + `清除 Key` button when a stored key exists)
     - **模型列表**:
       - Section header with model count + **`拉取模型列表`** button.
       - When fetched: shows an inline filterable checklist of discovered model IDs (already-added ones disabled/checked) with「加入已选 (N)」and「关闭」buttons. On failure/unsupported: shows a subtle inline notice suggesting manual entry.
       - Scrollable model list (`max-height: 260px`): each row has an inline editable `Model ID` input, compact metadata badges (`128K`, `推理`, `视觉`), `高级` toggle (expands `context_window`, `max_tokens`, `reasoning`, `supports_vision`, plus per-model `adapter`/`base_url` for multi-protocol providers), and `删除` button.
       - Quick-add input at bottom: `[ 输入 Model ID，回车添加 ] [ 添加 ]`.
     - **Footer actions:**
       - Left:
         - Customized built-in: `恢复默认` (resets URL & models to preset) and `移除` (clears stored key & override if not env-configured).
         - Uncustomized built-in: `移除` (clears stored key; disabled with tooltip if key comes from environment variable).
         - Custom provider: `删除` (two-click confirm, matching `McpSettings`).
       - Right: `取消`, `保存` (primary button; validates inline before submitting).
   - **Add New Provider trigger & inline panel:**
     - Directly below the configured list: a full-width subtle dashed/tinted **`+ 添加新 Provider`** button.
     - Clicking opens an inline creation card with a **2-Tab switcher**:
       - **Tab 1: 内置服务商 (Built-in)**
         - Search box filtering `available_builtins` by name or ID.
         - Compact selectable list of unconfigured built-in providers (name, default URL, preset model count).
         - Selecting one transitions the tab body into the same inline editor pre-filled with that preset's official URL and models, with focus on the API Key input (plus a「← 返回选择」link). Saving adds it to the configured list.
       - **Tab 2: 自定义服务商 (Custom)**
         - Blank form: Name, Base URL, Protocol selector (default `openai-completions`), API Key (optional), and Model list (with「拉取模型列表」+ manual quick-add). Saving creates `[providers.custom.<id>]` and adds it to the configured list.
2. **搜索服务商 (Search Providers)**
   - Unchanged below Model Providers.

#### Live Model Picker Sync
After any `providers.save`, `providers.delete`, or `providers.reset`, the desktop store refreshes both the providers settings state and the global model picker list (`fetchModels()`), so newly added/edited models appear immediately in the chat composer.

## 6. Left to the Builder

- Exact component decomposition under `desktop/src/ui/pages/` (e.g. splitting `ProviderCard`, `ProviderEditor`, `AddProviderPanel`, `ModelListEditor` to respect `scripts/check_shape.py` file-length budgets).
- Exact CSS token choices, focus rings, and spacing matching `ModelSettings.module.css` and `McpSettings.module.css`.
- Exact English/Chinese copy strings in `desktop/src/i18n/messages-settings.ts` and `zenagent/i18n/`.
- Comprehensive unit & integration test layout (TOML round-trip preservation tests, `apply_user_config` model override tests, `discover.py` protocol mock tests, RPC handler tests, and React/Vitest UI tests).
