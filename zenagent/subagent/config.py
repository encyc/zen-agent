"""Subagent retention limits and runtime budget configuration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from zenagent.config import (
    DEFAULT_SUBAGENT_IDLE_TIMEOUT_S,
    DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS,
    DEFAULT_SUBAGENT_MAX_TRANSCRIPT_BYTES,
    DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES,
    DEFAULT_SUBAGENT_RETRIES,
    DEFAULT_SUBAGENT_TIMEOUT_S,
    DEFAULT_SUBAGENT_WIND_DOWN_GRACE_S,
)

if TYPE_CHECKING:
    from zenagent.config import UserConfig

__all__ = [
    "SubagentLimits",
    "SubagentRuntimeConfig",
]

_DEFAULT_LOOP_GUARD_THRESHOLD = 5
_DEFAULT_MAX_RESULT_BYTES = 40000


@dataclass(frozen=True)
class SubagentLimits:
    """Retention caps for one session's persisted subagent transcripts."""

    keep_transcripts: int = DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS
    max_total_bytes: int = DEFAULT_SUBAGENT_MAX_TRANSCRIPT_BYTES
    max_file_bytes: int = DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES

    @classmethod
    def from_user_config(cls, config: UserConfig) -> SubagentLimits:
        """Read the three retention caps off a ``UserConfig``."""
        return cls(
            keep_transcripts=config.subagent_keep_transcripts,
            max_total_bytes=config.subagent_max_transcript_bytes,
            max_file_bytes=config.subagent_max_transcript_file_bytes,
        )


@dataclass(frozen=True)
class SubagentRuntimeConfig:
    """Resolved watchdog, retry, loop-guard, and transcript caps for subagents."""

    idle_timeout_s: int = DEFAULT_SUBAGENT_IDLE_TIMEOUT_S
    timeout_s: int = DEFAULT_SUBAGENT_TIMEOUT_S
    wind_down_grace_s: int = DEFAULT_SUBAGENT_WIND_DOWN_GRACE_S
    retries: int = DEFAULT_SUBAGENT_RETRIES
    loop_guard_threshold: int = _DEFAULT_LOOP_GUARD_THRESHOLD
    max_result_bytes: int = _DEFAULT_MAX_RESULT_BYTES
    limits: SubagentLimits = field(default_factory=SubagentLimits)

    @classmethod
    def from_user_config(
        cls,
        config: UserConfig,
        *,
        loop_guard_threshold: int = _DEFAULT_LOOP_GUARD_THRESHOLD,
        max_result_bytes: int = _DEFAULT_MAX_RESULT_BYTES,
    ) -> SubagentRuntimeConfig:
        """Build a ``SubagentRuntimeConfig`` from ``UserConfig`` and runtime limits."""
        return cls(
            idle_timeout_s=config.subagent_idle_timeout_s,
            timeout_s=config.subagent_timeout_s,
            wind_down_grace_s=config.subagent_wind_down_grace_s,
            retries=config.subagent_retries,
            loop_guard_threshold=loop_guard_threshold,
            max_result_bytes=max_result_bytes,
            limits=SubagentLimits.from_user_config(config),
        )
