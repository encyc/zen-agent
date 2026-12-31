"""Small helpers shared by every frontend (no CLI imports)."""

from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

from zenagent import settings
from zenagent.context_budget import context_occupancy
from zenagent.prompts import PromptContext, compose_system
from zenagent.providers.catalog import (
    Model,
    ModelRefError,
    ProviderConfig,
    find_unique_model,
    model_ref,
    resolve_model_ref,
)
from zenagent.types import AssistantMessage, Usage

__all__ = [
    "api_key_for",
    "cache_hit_ratio",
    "context_occupancy",
    "describe_tools",
    "guard_usage_api",
    "last_usage_api_for",
    "model_api_of",
    "model_id_of",
    "model_ref_of",
    "model_window_of",
    "resolve_model",
    "session_id_for",
    "system_prompt",
    "usage_api_for_message",
]


def describe_tools(tools: list) -> str:
    """One-line-per-tool listing shared by the TUI and REPL ``/tools`` commands.

    Reads ``agent.tools``, so MCP servers, the skills tool and extension tools
    are included exactly as the model sees them (the point of the command).
    """
    if not tools:
        return "tools (0): none registered"
    rows = [f"tools ({len(tools)}):"]
    for tool in tools:
        description = " ".join((getattr(tool, "description", "") or "").split())
        rows.append(f"  {tool.name}: {description}" if description else f"  {tool.name}")
    return "\n".join(rows)


def system_prompt(tool_names: list[str]) -> str:
    """Base prompt: identity, tool list, and the compact tool policy.

    Thin compatibility wrapper around :func:`zenagent.prompts.compose_system`;
    the text lives in ``zenagent/prompts/blocks/system/``.
    """
    context = PromptContext(cwd=Path.cwd(), tool_names=tuple(tool_names))
    return compose_system(context).text


def resolve_model(catalog: dict[str, ProviderConfig], model_id: str | None) -> Model:
    """Pick the model to run: explicit ``provider/id``, else the catalog's
    ``default: true``."""
    if model_id:
        return resolve_model_ref(catalog, model_id)
    for provider in catalog.values():
        for model in provider.models:
            if model.default:
                return model
    for provider in catalog.values():
        if provider.models:
            return provider.models[0]
    raise LookupError("the model catalog is empty")


def api_key_for(catalog: dict[str, ProviderConfig], model: Model) -> str | None:
    provider = catalog.get(model.provider)
    if provider is None:
        return None
    if provider.api_key_env == "":
        return ""
    # Settings (set inside the app) win over the environment; see zenagent.settings.
    return settings.get_api_key(provider.api_key_env)


def model_id_of(model: Model | None) -> str:
    """Tolerant read: the model id, or ``""`` while no model is selected."""
    return model.id if model is not None else ""


def model_api_of(model: Model | None) -> str:
    """Tolerant read: the wire dialect, or ``""`` (no occupancy sizing yet)."""
    return model.api if model is not None else ""


def usage_api_for_message(
    message: AssistantMessage,
    catalog: dict[str, ProviderConfig],
    fallback: str = "",
) -> str:
    """Wire dialect of the model that produced ``message.usage``."""
    provider = catalog.get(message.provider)
    if provider is not None:
        for model in provider.models:
            if model.id == message.model:
                return model.api
    return fallback


def last_usage_api_for(
    messages: list,
    catalog: dict[str, ProviderConfig],
    fallback: str = "",
) -> str:
    """Dialect of the newest assistant message, or the current model fallback."""
    for message in reversed(messages):
        if isinstance(message, AssistantMessage):
            return usage_api_for_message(message, catalog, fallback)
    return fallback


def guard_usage_api(guard: object, model: Model | None) -> str:
    """The dialect for the guard's last usage, falling back to the live model."""
    fallback = model_api_of(model)
    effective = getattr(guard, "effective_usage_api", None)
    if callable(effective):
        return str(effective(fallback))
    return getattr(guard, "last_usage_api", "") or fallback


def model_window_of(model: Model | None) -> int:
    """Tolerant read: the context window, or ``0`` (the meter hides on 0)."""
    return model.context_window if model is not None else 0


def model_ref_of(model: Model | None) -> str:
    """Tolerant read: the ``provider/id`` reference, or ``""`` while no model
    is selected."""
    return model_ref(model) if model is not None else ""


def resolve_configured_model(
    catalog: dict[str, ProviderConfig], raw: str, warnings: list[str]
) -> Model:
    """Resolve a persisted ``default_model``, migrating a legacy bare id once.

    This is the only place a bare id is still read, and only because the config
    file is shared with older binaries that write it that way: the value is
    resolved by unique match, recorded as a warning naming the pinned form, and
    never stored back (rewriting it would break a 0.15.2 client on the same
    machine). An ambiguous bare id is refused. Selection inputs — ``--model``,
    ``/model``, the pickers, ``task(model=...)`` and client prefs — never come
    through here and stay strictly ``provider/model-id``.
    """
    raw = raw.strip()
    if "/" in raw:
        return resolve_model_ref(catalog, raw)
    # Unique match: resolves the same way every run, so it is not news. The
    # pinned form is reported by `zen doctor`, not on every startup (2026-12-25).
    return find_unique_model(catalog, raw)


def resolve_task_model(
    catalog: dict[str, ProviderConfig], raw: str
) -> tuple[Model, str]:
    """Resolve a ``task`` ``model`` argument to ``(model, api_key)``.

    Requires ``provider/model-id`` — the same strict lookup ``/model`` uses,
    through :func:`resolve_model_ref`; a bare id is refused because a model id
    is not an identity across providers. Raises ``ValueError`` with a hint
    naming the missing environment variable when the model, provider or its
    API key is absent — the task tool turns that into a fail-fast error
    envelope before any child runs.
    """
    try:
        model = resolve_model_ref(catalog, raw)
    except ModelRefError as exc:
        # ValueError is the task tool's fail-fast contract.
        raise ValueError(str(exc)) from None
    key = api_key_for(catalog, model)
    if key is None:
        provider = catalog.get(model.provider)
        env = provider.api_key_env if provider else "the provider's key"
        raise ValueError(
            f"model {model.id!r} needs provider {model.provider!r} api key: set {env}"
        )
    return model, key


def session_id_for(
    model: Model | None, provided: str | None = None
) -> str | None:
    """OpenCode's gateway routes on a session id; other providers do not care."""
    if provided:
        return provided
    if model is None:
        return None
    return uuid.uuid4().hex if model.provider == "opencode-go" else None


def cache_hit_ratio(usage: Usage, api: str) -> float | None:
    """Share of prompt tokens served from the provider cache, per wire dialect.

    ``Usage.input`` means different things per adapter: Anthropic reports the
    uncached input only (cache reads/writes are separate fields), while the
    OpenAI-style and Gemini adapters report a prompt total that already includes
    cached tokens. Mixing the two yields the classic half-rate bug (1000 prompt
    tokens with 750 cached must read 75%, not 43%), so the dialect decides the
    denominator. Returns ``None`` when nothing was cached (the segment hides).
    """
    if not usage.cache_read:
        return None
    if api == "anthropic-messages":
        prompt = usage.input + usage.cache_read + usage.cache_write
    else:
        prompt = usage.input
    if prompt <= 0:
        return None
    return usage.cache_read / prompt


def atomic_write_text(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` durably: fsync the temp, then rename.

    ``os.replace`` before the bytes are on disk loses the file on a power cut
    (audit P2): the temp file is fsynced first, and a failed write leaves the
    original untouched.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
