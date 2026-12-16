"""Secret resolution and redaction for ``zenagent.bot``.

Credentials are referenced declaratively in ``BotSpec`` (for example
``secret://feishu/ops-bot``, ``env:FEISHU_APP_SECRET`` or ``file:/path/to/key``)
and resolved on demand only inside adapters/runtime. Resolved values are tracked
for redaction so they never leak into logs or LLM context.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

REDACTED = "[REDACTED]"
_MIN_REDACT_LEN = 4
_SECRET_KEY_HINT = re.compile(
    r"(secret|token|password|passwd|api[_-]?key|private[_-]?key)", re.IGNORECASE
)


class SecretResolutionError(RuntimeError):
    """Raised when a secret reference cannot be resolved."""


def _secret_env_var(secret_name: str) -> str:
    """Convert ``feishu/ops-bot`` -> ``ZENBOT_SECRET_FEISHU_OPS_BOT``."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", secret_name).strip("_").upper()
    return f"ZENBOT_SECRET_{cleaned}"


def _mac_keychain_lookup(service: str, account: str) -> str | None:
    """Optional macOS Keychain lookup via the standard ``security`` CLI."""
    if sys.platform != "darwin":
        return None
    proc = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def redact_text(text: str, secrets: Iterable[str], replacement: str = REDACTED) -> str:
    """Replace every non-trivial secret occurrence in ``text`` with ``replacement``."""
    if not text:
        return text
    ordered = sorted(
        {s for s in secrets if isinstance(s, str) and len(s) >= _MIN_REDACT_LEN},
        key=len,
        reverse=True,
    )
    out = text
    for secret in ordered:
        out = out.replace(secret, replacement)
    return out


def redact_value(value: Any, secrets: Iterable[str], replacement: str = REDACTED) -> Any:
    """Recursively redact secret strings and sensitive dict keys from nested data."""
    secret_list = [s for s in secrets if isinstance(s, str) and len(s) >= _MIN_REDACT_LEN]
    if isinstance(value, str):
        return redact_text(value, secret_list, replacement)
    if isinstance(value, list):
        return [redact_value(v, secret_list, replacement) for v in value]
    if isinstance(value, tuple):
        return tuple(redact_value(v, secret_list, replacement) for v in value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and _SECRET_KEY_HINT.search(k) and isinstance(v, str) and v:
                out[k] = replacement
            else:
                out[k] = redact_value(v, secret_list, replacement)
        return out
    return value


class SecretResolver:
    """Resolve secret references from overrides, env vars, files, or macOS Keychain."""

    def __init__(
        self,
        *,
        overrides: Mapping[str, str | Mapping[str, str]] | None = None,
        env: Mapping[str, str] | None = None,
        secrets_dir: Path | str | None = None,
        keychain_service: str = "zenagent-bot",
        enable_keychain: bool = False,
        keychain_lookup: Callable[[str, str], str | None] | None = None,
    ) -> None:
        self._overrides: dict[str, str | dict[str, str]] = {}
        if overrides:
            for k, v in overrides.items():
                self._overrides[k] = dict(v) if isinstance(v, Mapping) else str(v)
        self._env = env if env is not None else os.environ
        self._secrets_dir = Path(secrets_dir).expanduser().resolve() if secrets_dir else None
        self._keychain_service = keychain_service
        self._enable_keychain = enable_keychain
        self._keychain_lookup = keychain_lookup or _mac_keychain_lookup
        self._seen_secrets: set[str] = set()

    def register_secret(self, value: str) -> None:
        """Track a sensitive value for redaction."""
        if isinstance(value, str) and len(value) >= _MIN_REDACT_LEN:
            self._seen_secrets.add(value)

    def _track_resolved(self, value: str | Mapping[str, Any]) -> None:
        if isinstance(value, str):
            self.register_secret(value)
        elif isinstance(value, Mapping):
            for v in value.values():
                if isinstance(v, str):
                    self.register_secret(v)

    def resolve(self, ref: str) -> str:
        """Resolve a secret reference string into its plaintext string value."""
        raw = ref.strip()
        if not raw:
            raise SecretResolutionError("empty secret reference")
        if raw.startswith("env:"):
            return self._resolve_env(raw)
        if raw.startswith("file:"):
            return self._resolve_file(raw)
        if raw.startswith("secret://"):
            return self._resolve_named(raw)
        raise SecretResolutionError(
            f"unsupported secret reference scheme for {raw!r}; "
            "expected 'secret://...', 'env:VAR', or 'file:/path'"
        )

    def resolve_dict(self, ref: str) -> dict[str, str]:
        """Resolve a structured secret reference (JSON object or override mapping)."""
        raw = ref.strip()
        if raw.startswith("secret://"):
            name = raw.removeprefix("secret://").strip("/")
            direct = self._lookup_override(raw, name)
            if isinstance(direct, dict):
                self._track_resolved(direct)
                return dict(direct)
        text = self.resolve(raw)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SecretResolutionError(
                f"secret reference {raw!r} did not resolve to a JSON object"
            ) from exc
        if not isinstance(parsed, dict):
            raise SecretResolutionError(
                f"secret reference {raw!r} must resolve to a JSON object"
            )
        result = {str(k): str(v) for k, v in parsed.items()}
        self._track_resolved(result)
        return result

    def redact(self, text: str) -> str:
        """Redact every secret previously resolved by this instance from ``text``."""
        return redact_text(text, self._seen_secrets)

    def redact_data(self, data: Any) -> Any:
        """Recursively redact resolved secrets and secret-like keys from ``data``."""
        return redact_value(data, self._seen_secrets)

    def logging_filter(self) -> SecretRedactingFilter:
        """Build a :class:`logging.Filter` bound to this resolver's secret set."""
        return SecretRedactingFilter(self)

    def _lookup_override(self, full_ref: str, name: str) -> str | dict[str, str] | None:
        if full_ref in self._overrides:
            return self._overrides[full_ref]
        if name in self._overrides:
            return self._overrides[name]
        return None

    def _resolve_env(self, ref: str) -> str:
        var = ref.removeprefix("env:").removeprefix("//").strip()
        if not var:
            raise SecretResolutionError("empty environment variable name in secret ref")
        override = self._overrides.get(ref)
        if isinstance(override, str):
            self._track_resolved(override)
            return override
        value = self._env.get(var)
        if not value:
            raise SecretResolutionError(f"environment variable {var!r} is not set")
        self._track_resolved(value)
        return value

    def _resolve_file(self, ref: str) -> str:
        raw_path = ref.removeprefix("file:").removeprefix("//")
        path = Path(raw_path).expanduser()
        if not path.is_file():
            raise SecretResolutionError(f"secret file not found for reference {ref!r}")
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            raise SecretResolutionError(f"secret file is empty for reference {ref!r}")
        self._track_resolved(content)
        return content

    def _resolve_named(self, ref: str) -> str:
        name = ref.removeprefix("secret://").strip("/")
        if not name:
            raise SecretResolutionError("empty name in 'secret://' reference")
        override = self._lookup_override(ref, name)
        if override is not None:
            text = json.dumps(override) if isinstance(override, dict) else override
            self._track_resolved(override)
            return text
        file_val = self._read_from_secrets_dir(name)
        if file_val is not None:
            self._track_resolved(file_val)
            return file_val
        env_var = _secret_env_var(name)
        env_val = self._env.get(env_var)
        if env_val:
            self._track_resolved(env_val)
            return env_val
        if self._enable_keychain:
            kc_val = self._keychain_lookup(self._keychain_service, name)
            if kc_val:
                self._track_resolved(kc_val)
                return kc_val
        raise SecretResolutionError(
            f"unable to resolve {ref!r} (checked overrides, secrets_dir, env {env_var}"
            + (", keychain)" if self._enable_keychain else ")")
        )

    def _read_from_secrets_dir(self, name: str) -> str | None:
        if self._secrets_dir is None:
            return None
        parts = Path(name).parts
        if any(p in ("..", "") for p in parts):
            raise SecretResolutionError(f"invalid secret path traversal in {name!r}")
        candidates = [
            self._secrets_dir / name,
            self._secrets_dir / f"{name}.json",
            self._secrets_dir / f"{name}.txt",
        ]
        for candidate in candidates:
            resolved = candidate.resolve()
            if not resolved.is_relative_to(self._secrets_dir):
                raise SecretResolutionError(f"secret path escapes secrets_dir: {name!r}")
            if resolved.is_file():
                content = resolved.read_text(encoding="utf-8").strip()
                if content:
                    return content
        return None


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts resolved secrets from log messages and args."""

    def __init__(self, resolver: SecretResolver) -> None:
        super().__init__()
        self._resolver = resolver

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._resolver.redact(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    self._resolver.redact(a) if isinstance(a, str) else a
                    for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: self._resolver.redact(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


__all__ = [
    "REDACTED",
    "SecretRedactingFilter",
    "SecretResolutionError",
    "SecretResolver",
    "redact_text",
    "redact_value",
]
