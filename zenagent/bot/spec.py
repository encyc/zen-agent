"""Declarative ``BotSpec`` loader, validator, runtime mapper, and hot-reload watcher.

Maps ``BotSpec`` onto ``zenagent.app.AgentProfile`` and ``RuntimeOptions`` using
only the public ``zenagent.app`` facade.
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from zenagent.app import AgentProfile, RuntimeOptions
from zenagent.bot.protocol import ChannelType

API_VERSION = "zenbot/v1"
SPEC_KIND = "BotSpec"
DEFAULT_USER_BOTS_DIR: Path = Path("~/.zenagent/bots")
_SPEC_SUFFIXES = frozenset({".yaml", ".yml", ".json"})
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CREDENTIAL_SCHEMES = ("secret://", "env:", "file:")

_VALID_CHANNELS = frozenset(
    {"feishu", "dingtalk", "telegram", "slack", "discord", "web", "webhook", "mock"}
)
_VALID_WORKSPACE_MODES = frozenset({"shared", "per_project", "per_channel", "ephemeral"})
_VALID_DM_POLICIES = frozenset({"open", "allowlist", "disabled"})
_VALID_GROUP_POLICIES = frozenset({"mention_only", "all", "keyword"})
_VALID_SESSION_SCOPES = frozenset({"dm", "chat", "thread"})
_VALID_STREAMING_MODES = frozenset({"card_patch", "edit_message", "chunked", "final_only"})
_VALID_CONCURRENCY_MODES = frozenset({"queue", "coalesce", "steer", "reject_busy"})
_VALID_APPROVAL_MODES = frozenset({"plan", "ask", "auto"})
_VALID_TRIGGER_TYPES = frozenset({"cron", "webhook", "event"})
_VALID_TRIGGER_CONCURRENCY = frozenset({"skip", "queue", "replace"})
_VALID_UNATTENDED_POLICIES = frozenset({"read_only", "ask", "deny_writes"})


class BotSpecError(ValueError):
    """Raised when a BotSpec document fails parsing or validation."""


# ------------------------------------------------------------ spec dataclasses


@dataclass(frozen=True)
class BotMetadata:
    id: str
    name: str
    tenant_id: str = "default"
    project_id: str = "default"
    version: str = "0.1.0"
    enabled: bool = True
    description: str = ""


@dataclass(frozen=True)
class BotRuntimeSpec:
    model: str | None = None
    fallback_models: tuple[str, ...] = ()
    system_prompt: str | None = None
    coding_scaffolding: bool = False
    max_turns: int = 16
    turn_timeout_sec: int = 180
    thinking: str | None = None


@dataclass(frozen=True)
class SkillsCapabilitySpec:
    enabled: bool = False
    allow: tuple[str, ...] | None = None
    extra_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class McpCapabilitySpec:
    enabled: bool = False
    servers: tuple[str, ...] | None = None


@dataclass(frozen=True)
class BotCapabilitiesSpec:
    profile_kind: str = "bot"
    read_only: bool = True
    tools_allow: tuple[str, ...] | None = None
    tools_deny: tuple[str, ...] = ()
    skills: SkillsCapabilitySpec = field(default_factory=SkillsCapabilitySpec)
    mcp: McpCapabilitySpec = field(default_factory=McpCapabilitySpec)
    plugins: bool = False
    context_files: bool = True
    templates: bool = False


@dataclass(frozen=True)
class SandboxSpec:
    enabled: bool = True
    allow_network: bool = False


@dataclass(frozen=True)
class WorkspaceSpec:
    mode: Literal["shared", "per_project", "per_channel", "ephemeral"] = "per_project"
    root: str | None = None
    sandbox: SandboxSpec = field(default_factory=SandboxSpec)


@dataclass(frozen=True)
class ChannelRoutingSpec:
    dm_policy: Literal["open", "allowlist", "disabled"] = "allowlist"
    group_policy: Literal["mention_only", "all", "keyword"] = "mention_only"
    session_scope: Literal["dm", "chat", "thread"] = "thread"
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChannelBindingSpec:
    id: str
    type: ChannelType
    transport: str = "websocket"
    credentials_ref: str = ""
    routing: ChannelRoutingSpec = field(default_factory=ChannelRoutingSpec)


@dataclass(frozen=True)
class StreamingSpec:
    mode: Literal["card_patch", "edit_message", "chunked", "final_only"] = "card_patch"
    throttle_ms: int = 500
    min_delta_chars: int = 24


@dataclass(frozen=True)
class ConcurrencySpec:
    per_session: Literal["queue", "coalesce", "steer", "reject_busy"] = "queue"
    max_queue_depth: int = 5


@dataclass(frozen=True)
class ApprovalSpec:
    mode: Literal["plan", "ask", "auto"] = "ask"
    timeout_sec: int = 600
    approver_roles: tuple[str, ...] = ("admin", "oncall")
    approver_users: tuple[str, ...] = ()


@dataclass(frozen=True)
class InteractionSpec:
    streaming: StreamingSpec = field(default_factory=StreamingSpec)
    concurrency: ConcurrencySpec = field(default_factory=ConcurrencySpec)
    approval: ApprovalSpec = field(default_factory=ApprovalSpec)


@dataclass(frozen=True)
class TriggerDeliverySpec:
    channel_id: str
    target_id: str


@dataclass(frozen=True)
class TriggerSpec:
    id: str
    type: Literal["cron", "webhook", "event"] = "cron"
    schedule: str = ""
    timezone: str = "UTC"
    concurrency: Literal["skip", "queue", "replace"] = "skip"
    quiet_hours: str | None = None
    prompt: str = ""
    deliver_to: TriggerDeliverySpec | None = None
    unattended_policy: Literal["read_only", "ask", "deny_writes"] = "read_only"
    enabled: bool = True


@dataclass(frozen=True)
class AclSpec:
    allowed_users: tuple[str, ...] = ()
    allowed_chats: tuple[str, ...] = ()


@dataclass(frozen=True)
class RateLimitSpec:
    per_user_rpm: int = 15
    per_chat_rpm: int = 40


@dataclass(frozen=True)
class BudgetSpec:
    max_tokens_per_run: int = 64000
    max_daily_usd: float = 20.0


@dataclass(frozen=True)
class DelegationSpec:
    max_hops: int = 3


@dataclass(frozen=True)
class GovernanceSpec:
    acl: AclSpec = field(default_factory=AclSpec)
    rate_limit: RateLimitSpec = field(default_factory=RateLimitSpec)
    budget: BudgetSpec = field(default_factory=BudgetSpec)
    delegation: DelegationSpec = field(default_factory=DelegationSpec)


@dataclass(frozen=True)
class BotSpec:
    """Validated declarative Bot configuration (design spec §3)."""

    metadata: BotMetadata
    api_version: str = API_VERSION
    kind: str = SPEC_KIND
    runtime: BotRuntimeSpec = field(default_factory=BotRuntimeSpec)
    capabilities: BotCapabilitiesSpec = field(default_factory=BotCapabilitiesSpec)
    workspace: WorkspaceSpec = field(default_factory=WorkspaceSpec)
    channels: tuple[ChannelBindingSpec, ...] = ()
    interaction: InteractionSpec = field(default_factory=InteractionSpec)
    triggers: tuple[TriggerSpec, ...] = ()
    governance: GovernanceSpec = field(default_factory=GovernanceSpec)


# ----------------------------------------------------------- parsing helpers


def _as_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise BotSpecError(f"{path} must be a mapping")
    return value


def _as_str_tuple(value: Any, path: str, *, allow_none: bool = False) -> tuple[str, ...] | None:
    if value is None:
        return None if allow_none else ()
    if not isinstance(value, (list, tuple)):
        raise BotSpecError(f"{path} must be a list of strings")
    items: list[str] = []
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise BotSpecError(f"{path}[{i}] must be a non-empty string")
        items.append(item.strip())
    return tuple(items)


def _check_enum(value: Any, allowed: frozenset[str], path: str) -> Any:
    if not isinstance(value, str) or value not in allowed:
        opts = ", ".join(sorted(allowed))
        raise BotSpecError(f"{path} must be one of {{{opts}}}, got {value!r}")
    return value


def _as_pos_int(value: Any, path: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BotSpecError(f"{path} must be an integer")
    if value < 0 or (not allow_zero and value == 0):
        bound = ">= 0" if allow_zero else "> 0"
        raise BotSpecError(f"{path} must be {bound}, got {value}")
    return value


def _parse_metadata(raw: Mapping[str, Any]) -> BotMetadata:
    m = _as_mapping(raw.get("metadata"), "metadata")
    bot_id = m.get("id")
    if not isinstance(bot_id, str) or not _ID_RE.match(bot_id):
        raise BotSpecError(f"metadata.id must match {_ID_RE.pattern!r}, got {bot_id!r}")
    name = m.get("name") or bot_id
    if not isinstance(name, str) or not name.strip():
        raise BotSpecError("metadata.name must be a non-empty string")
    raw_desc = m.get("description", "")
    if raw_desc is None:
        raw_desc = ""
    if not isinstance(raw_desc, str):
        raise BotSpecError("metadata.description must be a string")
    return BotMetadata(
        id=bot_id,
        name=name.strip(),
        tenant_id=str(m.get("tenant_id", "default")),
        project_id=str(m.get("project_id", "default")),
        version=str(m.get("version", "0.1.0")),
        enabled=bool(m.get("enabled", True)),
        description=raw_desc,
    )


def _parse_runtime(raw: Mapping[str, Any]) -> BotRuntimeSpec:
    r = _as_mapping(raw.get("runtime"), "runtime")
    model = r.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise BotSpecError("runtime.model must be a non-empty string or null")
    prompt = r.get("system_prompt")
    if prompt is not None and not isinstance(prompt, str):
        raise BotSpecError("runtime.system_prompt must be a string or null")
    thinking = r.get("thinking")
    if thinking is not None and not isinstance(thinking, str):
        raise BotSpecError("runtime.thinking must be a string or null")
    return BotRuntimeSpec(
        model=model.strip() if isinstance(model, str) else None,
        fallback_models=_as_str_tuple(r.get("fallback_models"), "runtime.fallback_models") or (),
        system_prompt=prompt,
        coding_scaffolding=bool(r.get("coding_scaffolding", False)),
        max_turns=_as_pos_int(r.get("max_turns", 16), "runtime.max_turns"),
        turn_timeout_sec=_as_pos_int(r.get("turn_timeout_sec", 180), "runtime.turn_timeout_sec"),
        thinking=thinking,
    )


def _parse_capabilities(raw: Mapping[str, Any]) -> BotCapabilitiesSpec:
    c = _as_mapping(raw.get("capabilities"), "capabilities")
    sk = _as_mapping(c.get("skills"), "capabilities.skills")
    mc = _as_mapping(c.get("mcp"), "capabilities.mcp")
    return BotCapabilitiesSpec(
        profile_kind=str(c.get("profile_kind", "bot")),
        read_only=bool(c.get("read_only", True)),
        tools_allow=_as_str_tuple(c.get("tools_allow"), "capabilities.tools_allow", allow_none=True),
        tools_deny=_as_str_tuple(c.get("tools_deny"), "capabilities.tools_deny") or (),
        skills=SkillsCapabilitySpec(
            enabled=bool(sk.get("enabled", False)),
            allow=_as_str_tuple(sk.get("allow"), "capabilities.skills.allow", allow_none=True),
            extra_dirs=_as_str_tuple(sk.get("extra_dirs"), "capabilities.skills.extra_dirs") or (),
        ),
        mcp=McpCapabilitySpec(
            enabled=bool(mc.get("enabled", False)),
            servers=_as_str_tuple(mc.get("servers"), "capabilities.mcp.servers", allow_none=True),
        ),
        plugins=bool(c.get("plugins", False)),
        context_files=bool(c.get("context_files", True)),
        templates=bool(c.get("templates", False)),
    )


def _parse_workspace(raw: Mapping[str, Any]) -> WorkspaceSpec:
    w = _as_mapping(raw.get("workspace"), "workspace")
    sb = _as_mapping(w.get("sandbox"), "workspace.sandbox")
    mode = _check_enum(w.get("mode", "per_project"), _VALID_WORKSPACE_MODES, "workspace.mode")
    root = w.get("root")
    if root is not None and (not isinstance(root, str) or not root.strip()):
        raise BotSpecError("workspace.root must be a non-empty string or null")
    return WorkspaceSpec(
        mode=mode,
        root=root.strip() if isinstance(root, str) else None,
        sandbox=SandboxSpec(
            enabled=bool(sb.get("enabled", True)),
            allow_network=bool(sb.get("allow_network", False)),
        ),
    )


def _parse_channels(raw: Mapping[str, Any]) -> tuple[ChannelBindingSpec, ...]:
    items = raw.get("channels")
    if items is None:
        return ()
    if not isinstance(items, list):
        raise BotSpecError("channels must be a list")
    seen_ids: set[str] = set()
    out: list[ChannelBindingSpec] = []
    for idx, entry in enumerate(items):
        ch = _as_mapping(entry, f"channels[{idx}]")
        cid = ch.get("id")
        if not isinstance(cid, str) or not _ID_RE.match(cid):
            raise BotSpecError(f"channels[{idx}].id must match {_ID_RE.pattern!r}")
        if cid in seen_ids:
            raise BotSpecError(f"duplicate channel id {cid!r}")
        seen_ids.add(cid)
        ctype = _check_enum(ch.get("type"), _VALID_CHANNELS, f"channels[{idx}].type")
        cred_ref = str(ch.get("credentials_ref", "")).strip()
        if cred_ref and not cred_ref.startswith(_CREDENTIAL_SCHEMES):
            raise BotSpecError(
                f"channels[{idx}].credentials_ref must use a secret reference "
                f"({', '.join(_CREDENTIAL_SCHEMES)}), never plaintext"
            )
        rt = _as_mapping(ch.get("routing"), f"channels[{idx}].routing")
        routing = ChannelRoutingSpec(
            dm_policy=_check_enum(
                rt.get("dm_policy", "allowlist"), _VALID_DM_POLICIES, f"channels[{idx}].routing.dm_policy"
            ),
            group_policy=_check_enum(
                rt.get("group_policy", "mention_only"),
                _VALID_GROUP_POLICIES,
                f"channels[{idx}].routing.group_policy",
            ),
            session_scope=_check_enum(
                rt.get("session_scope", "thread"),
                _VALID_SESSION_SCOPES,
                f"channels[{idx}].routing.session_scope",
            ),
            keywords=_as_str_tuple(rt.get("keywords"), f"channels[{idx}].routing.keywords") or (),
        )
        out.append(
            ChannelBindingSpec(
                id=cid,
                type=ctype,
                transport=str(ch.get("transport", "websocket")),
                credentials_ref=cred_ref,
                routing=routing,
            )
        )
    return tuple(out)


def _parse_interaction(raw: Mapping[str, Any]) -> InteractionSpec:
    inter = _as_mapping(raw.get("interaction"), "interaction")
    st = _as_mapping(inter.get("streaming"), "interaction.streaming")
    cc = _as_mapping(inter.get("concurrency"), "interaction.concurrency")
    ap = _as_mapping(inter.get("approval"), "interaction.approval")
    return InteractionSpec(
        streaming=StreamingSpec(
            mode=_check_enum(
                st.get("mode", "card_patch"), _VALID_STREAMING_MODES, "interaction.streaming.mode"
            ),
            throttle_ms=_as_pos_int(
                st.get("throttle_ms", 500), "interaction.streaming.throttle_ms", allow_zero=True
            ),
            min_delta_chars=_as_pos_int(
                st.get("min_delta_chars", 24),
                "interaction.streaming.min_delta_chars",
                allow_zero=True,
            ),
        ),
        concurrency=ConcurrencySpec(
            per_session=_check_enum(
                cc.get("per_session", "queue"),
                _VALID_CONCURRENCY_MODES,
                "interaction.concurrency.per_session",
            ),
            max_queue_depth=_as_pos_int(
                cc.get("max_queue_depth", 5), "interaction.concurrency.max_queue_depth"
            ),
        ),
        approval=ApprovalSpec(
            mode=_check_enum(
                ap.get("mode", "ask"), _VALID_APPROVAL_MODES, "interaction.approval.mode"
            ),
            timeout_sec=_as_pos_int(
                ap.get("timeout_sec", 600), "interaction.approval.timeout_sec"
            ),
            approver_roles=(
                _as_str_tuple(ap.get("approver_roles"), "interaction.approval.approver_roles")
                if "approver_roles" in ap
                else ("admin", "oncall")
            )
            or (),
            approver_users=(
                _as_str_tuple(ap.get("approver_users"), "interaction.approval.approver_users") or ()
            ),
        ),
    )


def _parse_triggers(raw: Mapping[str, Any]) -> tuple[TriggerSpec, ...]:
    items = raw.get("triggers")
    if items is None:
        return ()
    if not isinstance(items, list):
        raise BotSpecError("triggers must be a list")
    seen_ids: set[str] = set()
    out: list[TriggerSpec] = []
    for idx, entry in enumerate(items):
        tr = _as_mapping(entry, f"triggers[{idx}]")
        tid = tr.get("id")
        if not isinstance(tid, str) or not _ID_RE.match(tid):
            raise BotSpecError(f"triggers[{idx}].id must match {_ID_RE.pattern!r}")
        if tid in seen_ids:
            raise BotSpecError(f"duplicate trigger id {tid!r}")
        seen_ids.add(tid)
        ttype = _check_enum(tr.get("type", "cron"), _VALID_TRIGGER_TYPES, f"triggers[{idx}].type")
        schedule = str(tr.get("schedule", "")).strip()
        if ttype == "cron" and not schedule:
            raise BotSpecError(f"triggers[{idx}].schedule is required for cron trigger")
        deliver_raw = tr.get("deliver_to")
        deliver_to: TriggerDeliverySpec | None = None
        if deliver_raw is not None:
            dm = _as_mapping(deliver_raw, f"triggers[{idx}].deliver_to")
            deliver_to = TriggerDeliverySpec(
                channel_id=str(dm.get("channel_id", "")).strip(),
                target_id=str(dm.get("target_id", "")).strip(),
            )
            if not deliver_to.channel_id or not deliver_to.target_id:
                raise BotSpecError(
                    f"triggers[{idx}].deliver_to requires channel_id and target_id"
                )
        out.append(
            TriggerSpec(
                id=tid,
                type=ttype,
                schedule=schedule,
                timezone=str(tr.get("timezone", "UTC")),
                concurrency=_check_enum(
                    tr.get("concurrency", "skip"),
                    _VALID_TRIGGER_CONCURRENCY,
                    f"triggers[{idx}].concurrency",
                ),
                quiet_hours=tr.get("quiet_hours"),
                prompt=str(tr.get("prompt", "")),
                deliver_to=deliver_to,
                unattended_policy=_check_enum(
                    tr.get("unattended_policy", "read_only"),
                    _VALID_UNATTENDED_POLICIES,
                    f"triggers[{idx}].unattended_policy",
                ),
                enabled=bool(tr.get("enabled", True)),
            )
        )
    return tuple(out)


def _parse_governance(raw: Mapping[str, Any]) -> GovernanceSpec:
    g = _as_mapping(raw.get("governance"), "governance")
    acl = _as_mapping(g.get("acl"), "governance.acl")
    rl = _as_mapping(g.get("rate_limit"), "governance.rate_limit")
    bg = _as_mapping(g.get("budget"), "governance.budget")
    dg = _as_mapping(g.get("delegation"), "governance.delegation")
    max_usd = bg.get("max_daily_usd", 20.0)
    if isinstance(max_usd, bool) or not isinstance(max_usd, (int, float)) or max_usd < 0:
        raise BotSpecError("governance.budget.max_daily_usd must be a non-negative number")
    return GovernanceSpec(
        acl=AclSpec(
            allowed_users=_as_str_tuple(acl.get("allowed_users"), "governance.acl.allowed_users")
            or (),
            allowed_chats=_as_str_tuple(acl.get("allowed_chats"), "governance.acl.allowed_chats")
            or (),
        ),
        rate_limit=RateLimitSpec(
            per_user_rpm=_as_pos_int(rl.get("per_user_rpm", 15), "governance.rate_limit.per_user_rpm"),
            per_chat_rpm=_as_pos_int(rl.get("per_chat_rpm", 40), "governance.rate_limit.per_chat_rpm"),
        ),
        budget=BudgetSpec(
            max_tokens_per_run=_as_pos_int(
                bg.get("max_tokens_per_run", 64000), "governance.budget.max_tokens_per_run"
            ),
            max_daily_usd=float(max_usd),
        ),
        delegation=DelegationSpec(
            max_hops=_as_pos_int(
                dg.get("max_hops", 3), "governance.delegation.max_hops", allow_zero=True
            ),
        ),
    )


def load_bot_spec_dict(data: Mapping[str, Any]) -> BotSpec:
    """Validate and parse a ``BotSpec`` from a mapping."""
    if not isinstance(data, Mapping):
        raise BotSpecError("BotSpec root document must be a mapping")
    api_version = data.get("apiVersion", API_VERSION)
    if api_version != API_VERSION:
        raise BotSpecError(f"unsupported apiVersion {api_version!r}, expected {API_VERSION!r}")
    kind = data.get("kind", SPEC_KIND)
    if kind != SPEC_KIND:
        raise BotSpecError(f"unsupported kind {kind!r}, expected {SPEC_KIND!r}")
    return BotSpec(
        api_version=api_version,
        kind=kind,
        metadata=_parse_metadata(data),
        runtime=_parse_runtime(data),
        capabilities=_parse_capabilities(data),
        workspace=_parse_workspace(data),
        channels=_parse_channels(data),
        interaction=_parse_interaction(data),
        triggers=_parse_triggers(data),
        governance=_parse_governance(data),
    )


def _import_yaml() -> Any | None:
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return None
    return yaml


def load_bot_spec_text(text: str, *, source: str = "<string>") -> BotSpec:
    """Parse a ``BotSpec`` from JSON or YAML text."""
    stripped = text.strip()
    if not stripped:
        raise BotSpecError(f"{source}: empty BotSpec document")
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise BotSpecError(f"{source}: invalid JSON: {exc}") from exc
        return load_bot_spec_dict(parsed)
    yaml = _import_yaml()
    if yaml is None:
        raise BotSpecError(
            f"{source}: YAML BotSpec requires PyYAML; install optional bot dependencies "
            "with `uv sync --extra bot` (or `pip install pyyaml`), or use JSON format"
        )
    try:
        parsed = yaml.safe_load(stripped)
    except Exception as exc:
        raise BotSpecError(f"{source}: invalid YAML: {exc}") from exc
    return load_bot_spec_dict(parsed)


def load_bot_spec(path: Path | str) -> BotSpec:
    """Load and validate a ``BotSpec`` from a YAML or JSON file."""
    file_path = Path(path)
    if not file_path.is_file():
        raise BotSpecError(f"BotSpec file not found: {file_path}")
    return load_bot_spec_text(file_path.read_text(encoding="utf-8"), source=str(file_path))


def load_bot_specs_from_dir(directory: Path | str) -> list[BotSpec]:
    """Load all ``*.yaml``, ``*.yml``, and ``*.json`` BotSpec files from a directory."""
    base = Path(directory)
    if not base.is_dir():
        return []
    specs: list[BotSpec] = []
    for path in sorted(base.iterdir()):
        if path.is_file() and path.suffix.lower() in _SPEC_SUFFIXES:
            specs.append(load_bot_spec(path))
    return specs


def resolve_default_bots_dir(cwd: Path | None = None) -> Path:
    """Return ``./.zenagent/bots`` when it exists and contains specs, else ``~/.zenagent/bots``."""
    base = Path(cwd) if cwd is not None else Path.cwd()
    local = base / ".zenagent" / "bots"
    if local.is_dir() and any(
        p.is_file() and p.suffix.lower() in _SPEC_SUFFIXES for p in local.iterdir()
    ):
        return local
    return DEFAULT_USER_BOTS_DIR.expanduser()


def bot_spec_to_dict(spec: BotSpec) -> dict[str, Any]:
    """Serialize a ``BotSpec`` into a plain ``zenbot/v1`` JSON/YAML-compatible dict."""
    meta = spec.metadata
    rt = spec.runtime
    caps = spec.capabilities
    ws = spec.workspace
    inter = spec.interaction
    gov = spec.governance
    return {
        "apiVersion": spec.api_version,
        "kind": spec.kind,
        "metadata": {
            "id": meta.id,
            "name": meta.name,
            "tenant_id": meta.tenant_id,
            "project_id": meta.project_id,
            "version": meta.version,
            "enabled": meta.enabled,
            "description": meta.description,
        },
        "runtime": {
            "model": rt.model,
            "fallback_models": list(rt.fallback_models),
            "system_prompt": rt.system_prompt,
            "coding_scaffolding": rt.coding_scaffolding,
            "max_turns": rt.max_turns,
            "turn_timeout_sec": rt.turn_timeout_sec,
            "thinking": rt.thinking,
        },
        "capabilities": {
            "profile_kind": caps.profile_kind,
            "read_only": caps.read_only,
            "tools_allow": list(caps.tools_allow) if caps.tools_allow is not None else None,
            "tools_deny": list(caps.tools_deny),
            "skills": {
                "enabled": caps.skills.enabled,
                "allow": list(caps.skills.allow) if caps.skills.allow is not None else None,
                "extra_dirs": list(caps.skills.extra_dirs),
            },
            "mcp": {
                "enabled": caps.mcp.enabled,
                "servers": list(caps.mcp.servers) if caps.mcp.servers is not None else None,
            },
            "plugins": caps.plugins,
            "context_files": caps.context_files,
            "templates": caps.templates,
        },
        "workspace": {
            "mode": ws.mode,
            "root": ws.root,
            "sandbox": {
                "enabled": ws.sandbox.enabled,
                "allow_network": ws.sandbox.allow_network,
            },
        },
        "channels": [
            {
                "id": ch.id,
                "type": ch.type,
                "transport": ch.transport,
                "credentials_ref": ch.credentials_ref,
                "routing": {
                    "dm_policy": ch.routing.dm_policy,
                    "group_policy": ch.routing.group_policy,
                    "session_scope": ch.routing.session_scope,
                    "keywords": list(ch.routing.keywords),
                },
            }
            for ch in spec.channels
        ],
        "interaction": {
            "streaming": {
                "mode": inter.streaming.mode,
                "throttle_ms": inter.streaming.throttle_ms,
                "min_delta_chars": inter.streaming.min_delta_chars,
            },
            "concurrency": {
                "per_session": inter.concurrency.per_session,
                "max_queue_depth": inter.concurrency.max_queue_depth,
            },
            "approval": {
                "mode": inter.approval.mode,
                "timeout_sec": inter.approval.timeout_sec,
                "approver_roles": list(inter.approval.approver_roles),
                "approver_users": list(inter.approval.approver_users),
            },
        },
        "triggers": [
            {
                "id": tr.id,
                "type": tr.type,
                "schedule": tr.schedule,
                "timezone": tr.timezone,
                "concurrency": tr.concurrency,
                "quiet_hours": tr.quiet_hours,
                "prompt": tr.prompt,
                "deliver_to": (
                    {
                        "channel_id": tr.deliver_to.channel_id,
                        "target_id": tr.deliver_to.target_id,
                    }
                    if tr.deliver_to is not None
                    else None
                ),
                "unattended_policy": tr.unattended_policy,
                "enabled": tr.enabled,
            }
            for tr in spec.triggers
        ],
        "governance": {
            "acl": {
                "allowed_users": list(gov.acl.allowed_users),
                "allowed_chats": list(gov.acl.allowed_chats),
            },
            "rate_limit": {
                "per_user_rpm": gov.rate_limit.per_user_rpm,
                "per_chat_rpm": gov.rate_limit.per_chat_rpm,
            },
            "budget": {
                "max_tokens_per_run": gov.budget.max_tokens_per_run,
                "max_daily_usd": gov.budget.max_daily_usd,
            },
            "delegation": {
                "max_hops": gov.delegation.max_hops,
            },
        },
    }


def save_bot_spec(spec: BotSpec, directory: Path, *, prefer_yaml: bool = True) -> Path:
    """Persist ``spec`` as ``.yaml`` when PyYAML is available, else ``.json``."""
    if not _ID_RE.match(spec.metadata.id):
        raise BotSpecError(f"invalid bot id {spec.metadata.id!r}")
    target_dir = Path(directory).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    data = bot_spec_to_dict(spec)
    yaml = _import_yaml() if prefer_yaml else None
    if yaml is not None:
        out = target_dir / f"{spec.metadata.id}.yaml"
        content = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    else:
        out = target_dir / f"{spec.metadata.id}.json"
        content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    out.write_text(content, encoding="utf-8")
    for ext in _SPEC_SUFFIXES:
        candidate = target_dir / f"{spec.metadata.id}{ext}"
        if candidate != out and candidate.is_file():
            candidate.unlink()
    return out


def delete_bot_spec(bot_id: str, directory: Path) -> bool:
    """Delete any spec file for ``bot_id`` under ``directory``; return whether removed."""
    if not _ID_RE.match(bot_id):
        raise BotSpecError(f"invalid bot id {bot_id!r}")
    target_dir = Path(directory).expanduser()
    if not target_dir.is_dir():
        return False
    removed = False
    for ext in _SPEC_SUFFIXES:
        candidate = target_dir / f"{bot_id}{ext}"
        if candidate.is_file():
            candidate.unlink()
            removed = True
    return removed


# ----------------------------------------------------------- runtime builder


def _extract_tool_name(tool_call: Any, tool: Any = None) -> str:
    if isinstance(tool_call, str):
        return tool_call
    name = getattr(tool_call, "name", None)
    if isinstance(name, str) and name:
        return name
    tool_name = getattr(tool, "name", None)
    if isinstance(tool_name, str) and tool_name:
        return tool_name
    return str(tool_call)


def make_tools_deny_hook(
    tools_deny: tuple[str, ...],
    next_hook: Callable[..., Any] | None = None,
) -> Callable[..., Any] | None:
    """Build a ``before_tool_call`` hook enforcing ``capabilities.tools_deny``."""
    denied = frozenset(tools_deny)
    if not denied:
        return next_hook

    async def _deny_hook(
        tool_call: Any,
        args: dict[str, Any],
        tool: Any = None,
    ) -> dict[str, Any] | None:
        name = _extract_tool_name(tool_call, tool)
        if name in denied:
            return {
                "block": True,
                "reason": f"tool {name!r} is explicitly denied by BotSpec.capabilities.tools_deny",
            }
        if next_hook is None:
            return None
        res = next_hook(tool_call, args, tool)
        if inspect.isawaitable(res):
            return await res
        return res

    return _deny_hook


def compose_before_tool_hooks(
    first: Callable[..., Any] | None,
    second: Callable[..., Any] | None,
) -> Callable[..., Any] | None:
    """Chain two async ``before_tool_call`` hooks, first short-circuiting."""
    if first is None:
        return second
    if second is None:
        return first

    async def _chained(tool_call: Any, args: dict[str, Any], tool: Any = None) -> Any:
        res = first(tool_call, args, tool)
        if inspect.isawaitable(res):
            res = await res
        if res is not None and getattr(res, "get", lambda *_: None)("block") is True:
            return res
        if isinstance(res, dict) and res.get("block") is True:
            return res
        return await second(tool_call, args, tool)

    return _chained


def _profile_field_names() -> frozenset[str]:
    return frozenset(f.name for f in dataclasses.fields(AgentProfile))


def build_runtime_config(
    spec: BotSpec,
    *,
    session_path: Path | str | None = None,
    root: Path | str | None = None,
    extra_tools: tuple[Any, ...] = (),
    before_tool_call: Callable[..., Any] | None = None,
    read_only: bool | None = None,
) -> tuple[AgentProfile, RuntimeOptions]:
    """Map ``BotSpec`` to ``(AgentProfile, RuntimeOptions)`` per design spec §3."""
    caps = spec.capabilities
    deny_set = frozenset(caps.tools_deny)

    effective_allow: tuple[str, ...] | None = None
    if caps.tools_allow is not None:
        effective_allow = tuple(t for t in caps.tools_allow if t not in deny_set)

    skill_filter: Callable[[Any], bool] | None = None
    if caps.skills.allow is not None:
        allow_skills = frozenset(caps.skills.allow)
        def _skill_filter(skill: Any) -> bool:
            return getattr(skill, "name", str(skill)) in allow_skills

        skill_filter = _skill_filter

    profile_kwargs: dict[str, Any] = {
        "id": spec.metadata.id,
        "kind": caps.profile_kind,
        "label": spec.metadata.name,
        "tools_allow": effective_allow,
        "extra_tools": extra_tools,
        "skill_filter": skill_filter,
        "model_override": spec.runtime.model,
        "thinking_override": spec.runtime.thinking,
        "before_tool_call": make_tools_deny_hook(caps.tools_deny, before_tool_call),
        "plugins": caps.plugins,
        "skills": caps.skills.enabled,
        "templates": caps.templates,
        "mcp": caps.mcp.enabled,
        "context_files": caps.context_files,
    }
    profile_fields = _profile_field_names()
    if "mcp_servers_allow" in profile_fields:
        profile_kwargs["mcp_servers_allow"] = caps.mcp.servers
    if "skill_dirs" in profile_fields:
        profile_kwargs["skill_dirs"] = caps.skills.extra_dirs

    runtime_system_prompt = spec.runtime.system_prompt
    if (
        runtime_system_prompt is not None
        and (caps.skills.enabled or caps.context_files)
        and "system_prompt_builder" in profile_fields
    ):
        prompt_text = runtime_system_prompt
        profile_kwargs["system_prompt_builder"] = lambda _ctx, _p=prompt_text: _p
        runtime_system_prompt = None

    profile = AgentProfile(**profile_kwargs)

    resolved_root = root if root is not None else spec.workspace.root
    sandbox_mode = None if spec.workspace.sandbox.enabled else "off"
    mcp_servers = list(caps.mcp.servers) if (caps.mcp.enabled and caps.mcp.servers is not None) else None

    options = RuntimeOptions(
        root=resolved_root,
        model_id=spec.runtime.model,
        thinking=spec.runtime.thinking,
        profile=profile,
        mcp_servers=mcp_servers,
        read_only=caps.read_only if read_only is None else bool(read_only),
        sandbox_mode=sandbox_mode,
        mode=spec.interaction.approval.mode,
        system_prompt=runtime_system_prompt,
        session_path=session_path,
        coding_scaffolding=spec.runtime.coding_scaffolding,
        no_default_model=True,
    )
    return profile, options


# -------------------------------------------------------- hot-reload watcher


@dataclass(frozen=True)
class BotSpecChange:
    """Change event emitted by :class:`BotSpecWatcher.poll`."""

    path: Path
    kind: Literal["added", "updated", "removed", "error"]
    spec: BotSpec | None = None
    error: str | None = None


class BotSpecWatcher:
    """Lightweight mtime + sha256 polling hot-reloader for BotSpec files."""

    def __init__(self, target: Path | str) -> None:
        self._target = Path(target)
        self._fingerprints: dict[Path, tuple[int, str]] = {}
        self._specs: dict[Path, BotSpec] = {}

    @property
    def specs(self) -> dict[Path, BotSpec]:
        """Current valid ``BotSpec`` objects keyed by path."""
        return dict(self._specs)

    def _scan_files(self) -> list[Path]:
        if self._target.is_file():
            return [self._target]
        if self._target.is_dir():
            return sorted(
                p
                for p in self._target.iterdir()
                if p.is_file() and p.suffix.lower() in {".yaml", ".yml", ".json"}
            )
        return []

    def poll(self) -> list[BotSpecChange]:
        """Check for added, updated, or removed BotSpec files since the last poll."""
        changes: list[BotSpecChange] = []
        current_files = set(self._scan_files())

        for removed in sorted(set(self._fingerprints) - current_files):
            self._fingerprints.pop(removed, None)
            old_spec = self._specs.pop(removed, None)
            changes.append(BotSpecChange(path=removed, kind="removed", spec=old_spec))

        for path in sorted(current_files):
            try:
                stat = path.stat()
                raw_bytes = path.read_bytes()
            except OSError as exc:
                changes.append(BotSpecChange(path=path, kind="error", error=str(exc)))
                continue
            digest = hashlib.sha256(raw_bytes).hexdigest()
            fp = (stat.st_mtime_ns, digest)
            prev = self._fingerprints.get(path)
            if prev is not None and prev[1] == digest:
                self._fingerprints[path] = fp
                continue
            try:
                spec = load_bot_spec_text(raw_bytes.decode("utf-8"), source=str(path))
            except (UnicodeDecodeError, BotSpecError) as exc:
                self._fingerprints[path] = fp
                changes.append(BotSpecChange(path=path, kind="error", error=str(exc)))
                continue
            kind: Literal["added", "updated"] = "added" if path not in self._specs else "updated"
            self._fingerprints[path] = fp
            self._specs[path] = spec
            changes.append(BotSpecChange(path=path, kind=kind, spec=spec))

        return changes


__all__ = [
    "API_VERSION",
    "DEFAULT_USER_BOTS_DIR",
    "SPEC_KIND",
    "AclSpec",
    "ApprovalSpec",
    "BotCapabilitiesSpec",
    "BotMetadata",
    "BotRuntimeSpec",
    "BotSpec",
    "BotSpecChange",
    "BotSpecError",
    "BotSpecWatcher",
    "BudgetSpec",
    "ChannelBindingSpec",
    "ChannelRoutingSpec",
    "ConcurrencySpec",
    "DelegationSpec",
    "GovernanceSpec",
    "InteractionSpec",
    "McpCapabilitySpec",
    "RateLimitSpec",
    "SandboxSpec",
    "SkillsCapabilitySpec",
    "StreamingSpec",
    "TriggerDeliverySpec",
    "TriggerSpec",
    "WorkspaceSpec",
    "bot_spec_to_dict",
    "build_runtime_config",
    "delete_bot_spec",
    "load_bot_spec",
    "load_bot_spec_dict",
    "load_bot_spec_text",
    "load_bot_specs_from_dir",
    "make_tools_deny_hook",
    "resolve_default_bots_dir",
    "save_bot_spec",
]
