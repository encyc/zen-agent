"""Tests for ``zenagent.bot.secrets``."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from zenagent.bot.secrets import (
    REDACTED,
    SecretResolutionError,
    SecretResolver,
    redact_text,
    redact_value,
)


def test_resolve_env_and_file_references(tmp_path: Path) -> None:
    secret_file = tmp_path / "token.txt"
    secret_file.write_text("file_secret_value_123\n", encoding="utf-8")

    resolver = SecretResolver(env={"FEISHU_SECRET": "env_secret_value_456"})
    assert resolver.resolve("env:FEISHU_SECRET") == "env_secret_value_456"
    assert resolver.resolve(f"file:{secret_file}") == "file_secret_value_123"
    assert resolver.resolve(f"file://{secret_file}") == "file_secret_value_123"

    with pytest.raises(SecretResolutionError, match="MISSING_VAR"):
        resolver.resolve("env:MISSING_VAR")

    with pytest.raises(SecretResolutionError, match="not found"):
        resolver.resolve(f"file:{tmp_path / 'nope.txt'}")


def test_resolve_named_secret_precedence_and_keychain_fallback(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    (secrets_dir / "feishu").mkdir(parents=True)
    (secrets_dir / "feishu" / "ops-bot.json").write_text(
        json.dumps({"app_id": "cli_123", "app_secret": "super_secret_abc"}),
        encoding="utf-8",
    )

    resolver = SecretResolver(
        overrides={"secret://feishu/override": {"app_id": "ov_1", "app_secret": "ov_secret_999"}},
        env={"ZENBOT_SECRET_DINGTALK_OPS": "dt_env_secret_777"},
        secrets_dir=secrets_dir,
        enable_keychain=True,
        keychain_lookup=lambda svc, acct: "kc_secret_888" if (svc, acct) == ("zenagent-bot", "slack/bot") else None,
    )

    assert resolver.resolve_dict("secret://feishu/override") == {
        "app_id": "ov_1",
        "app_secret": "ov_secret_999",
    }
    assert resolver.resolve_dict("secret://feishu/ops-bot") == {
        "app_id": "cli_123",
        "app_secret": "super_secret_abc",
    }
    assert resolver.resolve("secret://dingtalk/ops") == "dt_env_secret_777"
    assert resolver.resolve("secret://slack/bot") == "kc_secret_888"

    with pytest.raises(SecretResolutionError, match="secret://unknown/key"):
        resolver.resolve("secret://unknown/key")


def test_secret_dir_blocks_path_traversal(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("leaked_secret", encoding="utf-8")

    resolver = SecretResolver(secrets_dir=secrets_dir)
    with pytest.raises(SecretResolutionError, match="traversal"):
        resolver.resolve("secret://../outside.txt")


def test_redaction_and_logging_filter() -> None:
    resolver = SecretResolver(
        overrides={"secret://feishu/ops": {"app_id": "cli_1", "app_secret": "top_secret_token_xyz"}}
    )
    creds = resolver.resolve_dict("secret://feishu/ops")
    assert creds["app_secret"] == "top_secret_token_xyz"

    msg = "Authorization failed with top_secret_token_xyz for user"
    assert resolver.redact(msg) == f"Authorization failed with {REDACTED} for user"

    nested = {
        "api_key": "raw_api_key_value",
        "nested": ["hello top_secret_token_xyz", {"safe": "ok"}],
    }
    redacted = resolver.redact_data(nested)
    assert redacted["api_key"] == REDACTED
    assert redacted["nested"][0] == f"hello {REDACTED}"
    assert redacted["nested"][1]["safe"] == "ok"

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="token=%s",
        args=("top_secret_token_xyz",),
        exc_info=None,
    )
    log_filter = resolver.logging_filter()
    assert log_filter.filter(record) is True
    assert record.args == (REDACTED,)

    assert redact_text("abc secret_12345 def", ["secret_12345"]) == f"abc {REDACTED} def"
    assert redact_value({"password": "pw_value"}, []) == {"password": REDACTED}
