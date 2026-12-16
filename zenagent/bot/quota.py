"""Local-mode quota guard wired to ``BotStore.usage_daily``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from zenagent.bot.spec import BotSpec
from zenagent.bot.store import BotStore, UsageDailyRecord

__all__ = ["QuotaDecision", "QuotaGuard"]


@dataclass(frozen=True)
class QuotaDecision:
    """Outcome of a pre-flight budget check."""

    allowed: bool
    reason: str = ""
    used_usd: float = 0.0
    limit_usd: float = 0.0

    def message(self) -> str:
        if self.allowed:
            return ""
        return (
            f"已超出该机器人每日预算上限（今日 ${self.used_usd:.4f} / 上限 ${self.limit_usd:.2f}），"
            "本次请求已被拦截。"
        )


class QuotaGuard:
    """Day-scoped USD budget enforcement backed by SQLite ``usage_daily``."""

    def __init__(self, store: BotStore, *, clock: Any = None) -> None:
        self._store = store
        self._clock = clock or (lambda: datetime.now(UTC))

    def today(self) -> str:
        return self._clock().astimezone(UTC).strftime("%Y-%m-%d")

    def check(self, spec: BotSpec, *, now: datetime | None = None) -> QuotaDecision:
        limit = float(spec.governance.budget.max_daily_usd)
        day = (now.astimezone(UTC) if now is not None else self._clock()).strftime("%Y-%m-%d")
        row = self._store.get_usage_daily(spec.metadata.id, day)
        used = float(row.cost_usd) if row is not None else 0.0
        if limit <= 0:
            return QuotaDecision(allowed=True, used_usd=used, limit_usd=limit)
        if used >= limit:
            return QuotaDecision(
                allowed=False,
                reason="daily_budget_exceeded",
                used_usd=used,
                limit_usd=limit,
            )
        return QuotaDecision(allowed=True, used_usd=used, limit_usd=limit)

    def record(
        self,
        spec: BotSpec,
        *,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        runs: int = 1,
        now: datetime | None = None,
    ) -> UsageDailyRecord:
        day = (now.astimezone(UTC) if now is not None else self._clock()).strftime("%Y-%m-%d")
        return self._store.add_usage_daily(
            bot_id=spec.metadata.id,
            day=day,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost_usd,
            runs=runs,
            now=now,
        )
