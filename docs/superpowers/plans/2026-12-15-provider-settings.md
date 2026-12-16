# Model Provider Settings Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable users to add, edit, test, and delete custom model providers and freely override/reset built-in provider URLs and model lists from the desktop Settings UI, backed by surgical `~/.zenagent/config.toml` persistence and live multi-slot runtime hot-reload.

**Architecture:** Extend `config.toml` (`[providers.<id>]` + `[providers.custom.<id>]`) with relaxed model defaults, per-field layer merging, and built-in `compat`/`cost` inheritance; add a surgical TOML store (`zenagent/providers/config_store.py`) and protocol-aware `/models` fetcher (`zenagent/providers/discover.py`); expose a `providers` RPC family with multi-slot reload in `RpcHost`; and rebuild `desktop/src/ui/pages/ModelSettings.tsx` around a configured-only list, accordion inline editor, and 2-tab Add Provider panel.

**Tech Stack:** Python 3.11+ (`tomllib`, `httpx`, `pytest`), TypeScript + React + Zustand + CSS Modules (`vitest`), codegen via `scripts/gen_rpc_ts.py`.

**Spec:** `docs/superpowers/specs/2026-12-15-provider-settings-design.md`

## Global Constraints

- API keys stay exclusively in `~/.zenagent/settings.json` (mode `0600`); never write plaintext keys to `config.toml` and never echo key values over RPC.
- Surgical TOML writes must preserve all comments, blank lines, and unrelated tables in `~/.zenagent/config.toml`, and validate with `tomllib.loads` before atomic `os.replace`.
- Wire types in `desktop/src/rpc/wire.gen.ts` must stay in sync with `zenagent/cli/rpc/protocol/` via `python3 scripts/gen_rpc_ts.py`.
- Desktop CSS must use existing `--ds-*` / `--dsw-*` tokens (`scripts/check-style-*.mjs`), and all new UI strings must exist in both `en` and `zh` (`scripts/check_i18n.py`).
- Existing `secrets` RPC (`list` / `set` / `clear` / `test`) and packaged `catalog.yaml` strict validation remain backward-compatible.

## Review Focus

1. **Duplicate or blank model IDs in a save payload** — `providers.save` rejects duplicate/empty model IDs with a clear error before touching `config.toml` or `settings.json` (pinned in Task 5).
2. **Saving a built-in provider with modified models that still include a packaged model ID (e.g. `deepseek/deepseek-v4-pro`)** — `apply_user_config` preserves the packaged `compat` (`thinking_format`, `requires_reasoning_content_on_assistant`) and `cost` so reasoning/streaming never breaks (pinned in Task 1).
3. **Custom provider with non-ASCII or colliding display name (e.g. `"我的中转"` or `"OpenAI"`)** — slug generator produces a valid ASCII `[a-z0-9-]` ID that never collides with built-in or existing custom provider IDs (pinned in Task 2).
4. **Deleting or renaming the currently active model while a slot is idle vs streaming** — idle slot falls back cleanly to the next configured model (or `None`); streaming slot finishes the in-flight turn untouched and rebinds on turn end (pinned in Task 4).
5. **Project-level `.zenagent/config.toml` overriding a built-in URL while global `config.toml` overrides its models** — `_merge_user_configs` merges per field so global `models` are preserved, and `providers.list` marks `project_overridden: true` / `source_layer: "project"` read-only (pinned in Task 1 & Task 5).

---

### Task 1: Relaxed Model Defaults & Built-in Model Override Merging

**Files:**
- Modify: `zenagent/providers/catalog.py`
- Modify: `zenagent/config.py`
- Test: `tests/test_provider_config_override.py`

**Interfaces:**
- Consumes: `zenagent/providers/catalog.py` (`Model`, `ProviderConfig`, `load_catalog`)
- Produces:
  - `zenagent.providers.catalog.model_from_mapping(provider_id, provider_base_url, provider_adapter, raw, *, allow_defaults=True) -> Model`
  - `zenagent.config.UserConfig.provider_overrides: dict[str, dict]` (now supports `"models": list[dict]`)
  - `zenagent.config.apply_user_config(catalog, config, warnings=None) -> dict[str, ProviderConfig]` (replaces `provider.models` when `"models"` is present while inheriting packaged `compat`/`cost`/`default` for matching model IDs)

- [ ] **Step 1: Write failing tests in `tests/test_provider_config_override.py`**

```python
from pathlib import Path
from zenagent.config import apply_user_config, load_user_config
from zenagent.providers.catalog import load_catalog, model_from_mapping


def test_model_from_mapping_fills_defaults_for_id_only():
    model = model_from_mapping("custom", "https://example.com/v1", "openai-completions", {"id": "gpt-4.1"})
    assert model.id == "gpt-4.1"
    assert model.context_window == 128000
    assert model.max_tokens == 16384
    assert model.reasoning is False
    assert model.supports_vision is False


def test_builtin_override_replaces_models_and_preserves_packaged_compat(tmp_path: Path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[providers.deepseek]\n'
        'base_url = "https://proxy.example.com"\n'
        '[[providers.deepseek.models]]\n'
        'id = "deepseek-v4-pro"\n'
        '[[providers.deepseek.models]]\n'
        'id = "deepseek-custom"\n',
        encoding="utf-8",
    )
    cfg = load_user_config(path=cfg_file)
    catalog = apply_user_config(load_catalog(), cfg)
    ds = catalog["deepseek"]
    assert ds.base_url == "https://proxy.example.com"
    assert [m.id for m in ds.models] == ["deepseek-v4-pro", "deepseek-custom"]
    v4 = ds.models[0]
    assert v4.base_url == "https://proxy.example.com"
    assert v4.compat.thinking_format == "deepseek"
    assert v4.compat.requires_reasoning_content_on_assistant is True
    assert ds.models[1].context_window == 128000


def test_project_layer_merges_provider_overrides_per_field(tmp_path: Path, monkeypatch):
    global_cfg = tmp_path / "global.toml"
    global_cfg.write_text(
        '[providers.deepseek]\n'
        '[[providers.deepseek.models]]\n'
        'id = "my-ds"\n',
        encoding="utf-8",
    )
    proj_dir = tmp_path / "repo" / ".zenagent"
    proj_dir.mkdir(parents=True)
    (proj_dir / "config.toml").write_text(
        '[providers.deepseek]\nbase_url = "https://proj.example.com"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("zenagent.config.config_path", lambda: global_cfg)
    cfg = load_user_config(cwd=tmp_path / "repo")
    assert cfg.provider_overrides["deepseek"]["base_url"] == "https://proj.example.com"
    assert cfg.provider_overrides["deepseek"]["models"] == [{"id": "my-ds"}]
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_provider_config_override.py -v`
Expected: FAIL (`missing required key 'context_window'` and `UnknownConfigField` on `providers.deepseek.models`).

- [ ] **Step 3: Implement changes in `zenagent/providers/catalog.py` and `zenagent/config.py`**
  - In `catalog.py`: add `allow_defaults: bool = False` to `_model_from` (defaulting `context_window=128000`, `max_tokens=16384`, `reasoning=False` when `allow_defaults=True`), and pass `allow_defaults=True` from `model_from_mapping`. Keep `_provider_from` strict (`allow_defaults=False`).
  - In `config.py`:
    - In `_parse_providers_section`, allow `"models"` in `allowed = {"base_url", "api_key_env", "models"}`; validate `"models"` is a non-empty list of dicts and store the raw list in `overrides[provider_id]["models"]` (preserving strings for `base_url`/`api_key_env`).
    - In `_merge_user_configs`, merge `provider_overrides[pid]` per key: `{**merged.get(pid, {}), **override}`.
    - In `apply_user_config`, when `"models"` is in `override`, build each model via `model_from_mapping(provider_id, provider.base_url, provider.adapter, entry)`; if `entry["id"]` matches an existing model in `provider.models` and `entry` did not specify `compat`/`cost`/`default`/`context_window`/`max_tokens`/`reasoning`/`supports_vision`, inherit those omitted fields from the packaged model.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_provider_config_override.py tests/test_config.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/providers/catalog.py zenagent/config.py tests/test_provider_config_override.py
git commit -m "feat(config): support built-in model list overrides and relaxed model defaults"
```

---

### Task 2: Surgical TOML Provider Config Store

**Files:**
- Create: `zenagent/providers/config_store.py`
- Test: `tests/test_provider_config_store.py`

**Interfaces:**
- Consumes: `zenagent/providers/catalog.py` (`Model`, `ProviderConfig`)
- Produces:
  - `slugify_provider_id(name: str, existing_ids: set[str]) -> str`
  - `custom_key_env_for(provider_id: str) -> str` (returns `f"ZEN_CUSTOM_{provider_id.upper().replace('-', '_')}_API_KEY"`)
  - `is_managed_custom_key_env(env_name: str) -> bool` (True iff `env_name.startswith("ZEN_CUSTOM_")`)
  - `upsert_builtin_override(path: Path, provider_id: str, *, base_url: str | None = None, api_key_env: str | None = None, models: list[dict] | None = None) -> None`
  - `delete_builtin_override(path: Path, provider_id: str) -> None`
  - `upsert_custom_provider(path: Path, *, provider_id: str, name: str, base_url: str, adapter: str, api_key_env: str, models: list[dict]) -> None`
  - `delete_custom_provider(path: Path, provider_id: str) -> None`

- [ ] **Step 1: Write failing tests in `tests/test_provider_config_store.py`**

```python
import tomllib
from pathlib import Path
from zenagent.providers.config_store import (
    custom_key_env_for,
    delete_builtin_override,
    delete_custom_provider,
    slugify_provider_id,
    upsert_builtin_override,
    upsert_custom_provider,
)


def test_slugify_handles_unicode_and_collisions():
    assert slugify_provider_id("My Proxy!", {"openai"}) == "my-proxy"
    assert slugify_provider_id("OpenAI", {"openai"}) == "openai-2"
    slug = slugify_provider_id("我的中转", set())
    assert slug.startswith("custom-") and slug.isascii()


def test_upsert_and_delete_preserve_comments_and_other_tables(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '# user header comment\ndefault_model = "deepseek/deepseek-v4-pro"\n\n'
        '[limits]\nmax_turns = 50\n',
        encoding="utf-8",
    )
    upsert_custom_provider(
        cfg,
        provider_id="local-ollama",
        name="Ollama",
        base_url="http://localhost:11434/v1",
        adapter="openai-completions",
        api_key_env="",
        models=[{"id": "qwen3:32b", "context_window": 32768}],
    )
    text = cfg.read_text(encoding="utf-8")
    assert "# user header comment" in text
    parsed = tomllib.loads(text)
    assert parsed["limits"]["max_turns"] == 50
    assert parsed["providers"]["custom"]["local-ollama"]["models"][0]["id"] == "qwen3:32b"

    delete_custom_provider(cfg, "local-ollama")
    parsed_after = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert "custom" not in parsed_after.get("providers", {})
    assert parsed_after["limits"]["max_turns"] == 50


def test_upsert_builtin_preserves_hand_edited_api_key_env(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[providers.deepseek]\napi_key_env = "MY_DS_KEY"\n', encoding="utf-8")
    upsert_builtin_override(cfg, "deepseek", base_url="https://ds.proxy.com")
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["providers"]["deepseek"]["api_key_env"] == "MY_DS_KEY"
    assert parsed["providers"]["deepseek"]["base_url"] == "https://ds.proxy.com"

    delete_builtin_override(cfg, "deepseek")
    assert "deepseek" not in tomllib.loads(cfg.read_text(encoding="utf-8")).get("providers", {})
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_provider_config_store.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'zenagent.providers.config_store'`).

- [ ] **Step 3: Implement `zenagent/providers/config_store.py`**
  - Scan TOML table headers (`[providers.<id>]`, `[[providers.<id>.models]]`, `[providers.custom.<id>]`, `[[providers.custom.<id>.models]]`, supporting both bare and quoted keys) line-by-line, dropping only the target provider's table and its `.models` array-of-tables while keeping all other lines verbatim.
  - Before replacing `[providers.<id>]`, read any existing `api_key_env` in that block so `upsert_builtin_override` preserves it when `api_key_env is None`.
  - Serialize strings with JSON-compatible TOML escaping, validate resulting text with `tomllib.loads`, and write atomically via `NamedTemporaryFile` + `os.fsync` + `os.replace`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_provider_config_store.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/providers/config_store.py tests/test_provider_config_store.py
git commit -m "feat(providers): add surgical TOML config store for built-in and custom providers"
```

---

### Task 3: Upstream `/models` Discovery Helper

**Files:**
- Create: `zenagent/providers/discover.py`
- Test: `tests/test_provider_discover.py`

**Interfaces:**
- Consumes: `zenagent/providers/transport.py` (`default_client`)
- Produces:
  - `FetchModelsResult(supported: bool, models: list[str], message: str)` dataclass
  - `async def fetch_provider_models(base_url: str, adapter: str, api_key: str | None = None, *, client: httpx.AsyncClient | None = None) -> FetchModelsResult`

- [ ] **Step 1: Write failing tests in `tests/test_provider_discover.py`**

```python
import httpx
import pytest
from zenagent.providers.discover import fetch_provider_models


def _mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_fetch_openai_models():
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.example.com/v1/models"
        assert req.headers.get("authorization") == "Bearer sk-test"
        return httpx.Response(200, json={"data": [{"id": "gpt-4.1"}, {"id": "o3-mini"}]})

    async with _mock_client(handler) as client:
        res = await fetch_provider_models("https://api.example.com/v1", "openai-completions", "sk-test", client=client)
    assert res.supported is True
    assert res.models == ["gpt-4.1", "o3-mini"]


@pytest.mark.asyncio
async def test_fetch_anthropic_and_google_models():
    def anth_handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.anthropic.com/v1/models"
        assert req.headers.get("x-api-key") == "sk-ant"
        return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-5"}]})

    async with _mock_client(anth_handler) as client:
        res = await fetch_provider_models("https://api.anthropic.com", "anthropic-messages", "sk-ant", client=client)
    assert res.supported is True and res.models == ["claude-sonnet-4-5"]

    def google_handler(req: httpx.Request) -> httpx.Response:
        assert "key=gk-1" in str(req.url)
        return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-pro"}]})

    async with _mock_client(google_handler) as client:
        res = await fetch_provider_models("https://generativelanguage.googleapis.com/v1beta", "google-generative-ai", "gk-1", client=client)
    assert res.supported is True and res.models == ["gemini-2.5-pro"]


@pytest.mark.asyncio
async def test_fetch_404_and_multi_protocol_degrade_gracefully():
    res_mp = await fetch_provider_models("https://opencode.ai/v1", "", "k")
    assert res_mp.supported is False and res_mp.models == []

    async with _mock_client(lambda _: httpx.Response(404)) as client:
        res_404 = await fetch_provider_models("https://api.example.com/v1", "openai-completions", "k", client=client)
    assert res_404.supported is False and res_404.models == [] and res_404.message
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_provider_discover.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `zenagent/providers/discover.py`**
  - Dispatch on `adapter` (`openai-completions`/`openai-responses`, `anthropic-messages`, `google-generative-ai`, empty/unknown).
  - 10-second timeout; deduplicate & sort model IDs; catch `httpx.HTTPError` / `ValueError` and return `FetchModelsResult(supported=False, models=[], message=...)`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_provider_discover.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/providers/discover.py tests/test_provider_discover.py
git commit -m "feat(providers): add protocol-aware /models discovery helper"
```

---

### Task 4: Runtime Provider Hot-Reload & Streaming-Safe Rebind

**Files:**
- Modify: `zenagent/app/runtime/core.py`
- Modify: `zenagent/app/runtime/assembly.py`
- Modify: `zenagent/app/runtime/run_wiring.py`
- Test: `tests/test_runtime_reload_providers.py`

**Interfaces:**
- Consumes: `zenagent/config.py` (`load_user_config`, `apply_user_config`), `zenagent/providers/catalog.py` (`load_catalog`)
- Produces:
  - `Runtime.reload_providers(self) -> Model | None`
  - `Runtime._apply_pending_provider_rebind(self) -> None` (called at end of an agent run when a reload occurred mid-stream)

- [ ] **Step 1: Write failing tests in `tests/test_runtime_reload_providers.py`**

```python
import pytest
from pathlib import Path
from zenagent.app.runtime.core import Runtime
from zenagent.app.runtime.options import RuntimeOptions
from zenagent.providers.config_store import upsert_custom_provider


@pytest.mark.asyncio
async def test_reload_providers_updates_catalog_and_active_model(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    rt = await Runtime.bootstrap(RuntimeOptions(cwd=tmp_path), allow_missing_key=True)
    try:
        upsert_custom_provider(
            cfg,
            provider_id="my-llm",
            name="My LLM",
            base_url="http://localhost:11434/v1",
            adapter="openai-completions",
            api_key_env="",
            models=[{"id": "llama3"}],
        )
        rt.reload_providers()
        assert "my-llm" in rt.catalog
        assert rt.catalog["my-llm"].models[0].id == "llama3"
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_reload_providers_defers_model_rebind_while_streaming(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    rt = await Runtime.bootstrap(RuntimeOptions(cwd=tmp_path), allow_missing_key=True)
    try:
        before_model = rt.agent.model
        monkeypatch.setattr(type(rt.agent), "is_streaming", property(lambda self: True))
        rt.reload_providers()
        assert rt.agent.model is before_model
        assert rt._pending_provider_rebind is True
    finally:
        await rt.close()
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_runtime_reload_providers.py -v`
Expected: FAIL (`AttributeError: 'Runtime' object has no attribute 'reload_providers'`).

- [ ] **Step 3: Implement `reload_providers()` in `Runtime` and hook deferred rebind**
  - In `assembly.py`: store `runtime._provider_overrides = dict(provider_overrides)` when assembling so reloads never drop host/app overrides.
  - In `core.py`: implement `reload_providers()` to rebuild `self.catalog` from `load_catalog()` + `apply_app_providers` + `apply_user_config(..., load_user_config(cwd=self.root))`. If `self.agent.is_streaming`, set `self._pending_provider_rebind = True` and return `self.model`; otherwise immediately reconcile `self.model` / `self.agent.model` / `self.reload_api_key()` (falling back to first configured model or `None` if current model was deleted).
  - In `run_wiring.py`: on run completion (`finally` / `agent_end`), call `runtime._apply_pending_provider_rebind()` if pending.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_runtime_reload_providers.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/runtime/core.py zenagent/app/runtime/assembly.py zenagent/app/runtime/run_wiring.py tests/test_runtime_reload_providers.py
git commit -m "feat(runtime): add streaming-safe reload_providers hot-reload"
```

---

### Task 5: RPC `providers` Protocol, Handler, Multi-Slot Broadcast & TS Codegen

**Files:**
- Create: `zenagent/cli/rpc/ops_providers.py`
- Modify: `zenagent/cli/rpc/protocol/_chat.py`
- Modify: `zenagent/cli/rpc/protocol/__init__.py`
- Modify: `zenagent/cli/rpc/server.py`
- Modify: `zenagent/cli/rpc/host.py`
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Modify: `desktop/src/rpc/types.ts`
- Test: `tests/test_rpc_providers.py`

**Interfaces:**
- Consumes: Task 1–4 (`config_store`, `discover`, `Runtime.reload_providers`)
- Produces:
  - RPC ops: `providers` with `op` in `{"list", "save", "delete", "reset", "fetch_models"}`
  - Wire types in `desktop/src/rpc/wire.gen.ts`: `ProviderModelItem`, `ProviderItem`, `ProviderPreset`, `ProvidersListResult`, `ProvidersFetchModelsResult`
  - `RpcHost._broadcast_providers_reload()` called after `save` / `delete` / `reset`

- [ ] **Step 1: Write failing tests in `tests/test_rpc_providers.py`**

```python
import pytest
from pathlib import Path
from zenagent.cli.rpc.ops_providers import validate_models_input


def test_validate_models_rejects_empty_and_duplicates():
    with pytest.raises(ValueError, match="at least one"):
        validate_models_input([])
    with pytest.raises(ValueError, match="duplicate"):
        validate_models_input([{"id": "m1"}, {"id": "m1"}])
    with pytest.raises(ValueError, match="non-empty"):
        validate_models_input([{"id": "   "}])
```

Plus an async RPC round-trip test covering:
- `providers.list` returning only configured providers in `configured` and remaining built-ins in `available_builtins`, with `source_layer` and `project_overridden` flags.
- `providers.save` creating a custom provider (auto slug + `ZEN_CUSTOM_*` key in `settings.json`, never in `config.toml`), editing a built-in provider's URL & models, and rejecting bad URLs/duplicate model IDs.
- `providers.reset` restoring a built-in provider to `catalog.yaml` defaults (and `clear_key=True` removing it from `configured`).
- `providers.delete` removing a custom provider and clearing only `ZEN_CUSTOM_*` keys.
- `providers.fetch_models` returning `{supported, models, message}`.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_rpc_providers.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement RPC schema, `ops_providers.py`, `RpcServer`/`RpcHost` wiring, and regenerate TS types**
  - Add `ProviderModelInput`, `ProviderModelItem`, `ProviderItem`, `ProviderPreset`, `ProvidersSaveRequest`, `ProvidersDeleteRequest`, `ProvidersResetRequest`, `ProvidersFetchModelsRequest`, and `"providers"` `OpSpec` in `zenagent/cli/rpc/protocol/_chat.py` (and allowlist write ops in `protocol/__init__.py`).
  - Implement `ProvidersOps` mixin in `zenagent/cli/rpc/ops_providers.py` and compose into `RpcServer` (`server.py`), dispatching `kind == "providers"`.
  - In `RpcHost` (`host.py`), wire an `on_providers_changed` callback (or intercept `providers` mutations) to call `slot.runtime.reload_providers()` across all resident `self.slots.items()`.
  - Run `python3 scripts/gen_rpc_ts.py` and re-export the new provider wire types in `desktop/src/rpc/types.ts`.

- [ ] **Step 4: Run Python & wire parity tests**

Run: `pytest tests/test_rpc_providers.py -v && python3 scripts/gen_rpc_ts.py --check`
Expected: PASS and `wire.gen.ts is fresh`.

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/ desktop/src/rpc/ tests/test_rpc_providers.py
git commit -m "feat(rpc): add providers list/save/delete/reset/fetch_models protocol and multi-slot reload"
```

---

### Task 6: Desktop State Store, Dev Bridge Stub & i18n Copy

**Files:**
- Modify: `desktop/src/state/stores.ts`
- Modify: `desktop/src/state/catalogSlice.ts`
- Modify: `desktop/src/state/appStore.ts`
- Modify: `desktop/src/dev/bridgeSettings.ts`
- Modify: `desktop/src/i18n/messages-settings.ts`

**Interfaces:**
- Consumes: Task 5 wire types (`ProviderItem`, `ProviderPreset`, `ProviderModelInput`)
- Produces:
  - `useProvidersStore` in `desktop/src/state/stores.ts` (`configured: ProviderItem[]`, `availableBuiltins: ProviderPreset[]`, `setProviders(...)`)
  - `AppStore` actions in `catalogSlice.ts`: `refreshProviders()`, `saveProvider(input)`, `deleteProvider(id)`, `resetProvider(id, clearKey?)`, `fetchProviderModels(input)` (each mutation calls `refreshCatalog()` so the model picker updates live)

- [ ] **Step 1: Add store, actions, dev mock handlers, and `zh`/`en` i18n keys**
  - Add `useProvidersStore` to `stores.ts`.
  - Add `refreshProviders`, `saveProvider`, `deleteProvider`, `resetProvider`, `fetchProviderModels` to `catalogSlice.ts` and expose their types on `appStore.ts`.
  - Add mock `providers` responses in `desktop/src/dev/bridgeSettings.ts` so desktop dev/E2E preview works seamlessly.
  - Add all new `settings.provider*` keys to both `zh` and `en` sections of `desktop/src/i18n/messages-settings.ts`.

- [ ] **Step 2: Run i18n and typecheck verification**

Run: `python3 scripts/check_i18n.py && cd desktop && pnpm typecheck`
Expected: PASS with zero missing keys or TS errors.

- [ ] **Step 3: Commit**

```bash
git add desktop/src/state/ desktop/src/dev/bridgeSettings.ts desktop/src/i18n/messages-settings.ts
git commit -m "feat(desktop): add providers store, RPC actions, and i18n copy"
```

---

### Task 7: Redesigned Settings Provider UI & Component Tests

**Files:**
- Create: `desktop/src/ui/pages/ModelListEditor.tsx`
- Create: `desktop/src/ui/pages/ProviderEditor.tsx`
- Create: `desktop/src/ui/pages/AddProviderPanel.tsx`
- Modify: `desktop/src/ui/pages/ModelSettings.tsx`
- Modify: `desktop/src/ui/pages/ModelSettings.module.css`
- Test: `desktop/tests/modelSettings.test.tsx`

**Interfaces:**
- Consumes: Task 6 (`useProvidersStore`, `AppStore` provider actions, `useSecretsStore` for Search Providers)
- Produces:
  - `ModelSettings` page rendering:
    1. Configured Model Providers list (only `configured` items, empty state when none) with accordion inline `ProviderEditor` per card (URL, adapter, API key, `ModelListEditor` with inline rename/delete/advanced toggle/quick-add and optional `拉取模型列表` checklist, plus Save/Cancel/Reset/Remove/Delete).
    2. `+ 添加新 Provider` button below the list opening `AddProviderPanel` with 2-tab switcher (`内置服务商` searchable preset picker → pre-filled editor; `自定义服务商` blank editor).
    3. Project-layer read-only badge/hint when `source_layer === 'project'` or `project_overridden === true`.
    4. Existing Search Providers section unchanged below.

- [ ] **Step 1: Write failing Vitest UI tests in `desktop/tests/modelSettings.test.tsx`**
  - Test 1: Renders only configured providers in the main list (unconfigured built-ins are NOT shown until clicking「添加新 Provider」).
  - Test 2: Clicking「配置」expands the inline editor; editing Base URL + adding a model ID + clicking「保存」calls `saveProvider` with the updated payload.
  - Test 3: Clicking「添加新 Provider」shows the 2 tabs (`内置服务商` / `自定义服务商`), switching to `自定义服务商` and submitting creates a custom provider; selecting a preset in `内置服务商` pre-fills its URL & models.
  - Test 4: Clicking「拉取模型列表」shows fetched models as a selectable checklist and appends checked models without wiping existing ones; unsupported response shows an inline fallback notice.
  - Test 5: Built-in customized provider shows「恢复默认」which calls `resetProvider`; custom provider shows two-click「删除」which calls `deleteProvider`; project-layer custom provider is read-only.

- [ ] **Step 2: Run Vitest to verify failure**

Run: `cd desktop && pnpm vitest run tests/modelSettings.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement `ModelListEditor.tsx`, `ProviderEditor.tsx`, `AddProviderPanel.tsx`, `ModelSettings.tsx`, and `ModelSettings.module.css`**
  - Keep every component modular and within `scripts/check_shape.py` budgets.
  - Use only `--ds-*` / `--dsw-*` tokens in `ModelSettings.module.css` (match `McpSettings.module.css` & `ModelSettings.module.css` visual language: 28px monogram, subtle tinted tiles, clean segmented tab bar, compact scrollable model list with `max-height: 260px`).

- [ ] **Step 4: Run full frontend & repo checks**

Run:
```bash
cd desktop && pnpm vitest run tests/modelSettings.test.tsx tests/wireTypeParity.test.ts tests/locale.test.ts && pnpm typecheck
```
And repo-level style/i18n/python checks:
```bash
node scripts/check-style-tokens.mjs && python3 scripts/check_i18n.py && pytest tests/test_provider_config_override.py tests/test_provider_config_store.py tests/test_provider_discover.py tests/test_runtime_reload_providers.py tests/test_rpc_providers.py -v
```
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/pages/ desktop/tests/modelSettings.test.tsx
git commit -m "feat(desktop): redesign ModelSettings with custom providers, editable built-ins, and /models fetch"
```
