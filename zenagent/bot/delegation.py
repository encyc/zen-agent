"""Structured multi-bot delegation with four non-bypassable guardrails.

Implements design spec §3: cycle detection, max-hop limit, timeout/deadline
inheritance, and token-budget passthrough, exposed as the standard
``delegate_to_bot`` :class:`AgentTool`.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.bot.spec import BotSpec
from zenagent.types import TextContent

__all__ = [
    "DELEGATE_TOOL_NAME",
    "DelegationContext",
    "DelegationError",
    "DelegationGuard",
    "make_delegate_to_bot_tool",
]

DELEGATE_TOOL_NAME = "delegate_to_bot"


@dataclass
class DelegationContext:
    """Provenance/budget bundle carried across delegation hops.

    ``remaining_token_budget`` is debited after each delegated result.
    """

    trace_id: str
    root_session_key: str
    call_chain: tuple[str, ...]
    max_hops: int
    deadline_monotonic: float
    remaining_token_budget: int
    unattended_policy: str | None = None


class DelegationError(Exception):
    """Structured, non-crashing refusal from :class:`DelegationGuard`."""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        chain: tuple[str, ...] = (),
        target_bot_id: str = "",
    ) -> None:
        self.code = code
        self.reason = code
        self.message = message or code
        self.chain = chain
        self.target_bot_id = target_bot_id
        super().__init__(self.message)

    def details(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.chain:
            out["chain"] = list(self.chain)
        if self.target_bot_id:
            out["target_bot_id"] = self.target_bot_id
        return out

    def to_result(self) -> ToolResultAgent:
        return ToolResultAgent(
            content=[TextContent(text=json.dumps(self.details(), ensure_ascii=False))],
            details=self.details(),
            is_error=True,
            error_kind=self.code,
        )


class DelegationGuard:
    """Validate one delegation request against all four guardrails."""

    def __init__(
        self,
        gateway: Any,
        current_bot: BotSpec,
        ctx: DelegationContext,
        *,
        router: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._gateway = gateway
        self._router = router if router is not None else getattr(gateway, "router", None)
        self._current = current_bot
        self._ctx = ctx
        self._clock = clock

    def _find_target(self, target_ref: str) -> BotSpec | None:
        if self._router is None:
            return None
        bots = self._router.list_bots()
        for spec in bots:
            if spec.metadata.id == target_ref:
                return spec
        lowered = target_ref.lower()
        for spec in bots:
            if spec.metadata.name.lower() == lowered:
                return spec
        return None

    def _check_caller(self, target_id: str) -> None:
        caps = self._current.capabilities
        if DELEGATE_TOOL_NAME in caps.tools_deny:
            raise DelegationError(
                "unauthorized",
                "delegate_to_bot is denied by caller capabilities.tools_deny",
                target_bot_id=target_id,
            )
        allow = caps.tools_allow
        if allow is not None and DELEGATE_TOOL_NAME not in allow:
            raise DelegationError(
                "unauthorized",
                "delegate_to_bot is not in caller capabilities.tools_allow",
                target_bot_id=target_id,
            )

    def _resolve_target(self, target_ref: str) -> BotSpec:
        target = self._find_target(target_ref)
        if target is None:
            raise DelegationError(
                "target_not_found",
                f"target bot {target_ref!r} does not exist",
                target_bot_id=target_ref,
            )
        self._check_caller(target.metadata.id)
        if target.metadata.tenant_id != self._current.metadata.tenant_id:
            raise DelegationError(
                "unauthorized",
                "target bot belongs to another tenant",
                target_bot_id=target.metadata.id,
            )
        return target

    def _check_chain_and_hops(self, target_id: str) -> None:
        if target_id in self._ctx.call_chain:
            chain = self._ctx.call_chain + (target_id,)
            raise DelegationError(
                "cycle_detected",
                f"delegation cycle detected: {' -> '.join(chain)}",
                chain=chain,
                target_bot_id=target_id,
            )
        if len(self._ctx.call_chain) >= self._ctx.max_hops:
            raise DelegationError(
                "max_hops_exceeded",
                f"delegation max_hops={self._ctx.max_hops} exceeded",
                chain=self._ctx.call_chain + (target_id,),
                target_bot_id=target_id,
            )

    def _check_deadline(self, requested_timeout: float | None) -> float:
        remaining = self._ctx.deadline_monotonic - self._clock()
        if remaining <= 1.0:
            raise DelegationError(
                "deadline_exceeded",
                f"delegation deadline exhausted (remaining={remaining:.2f}s)",
            )
        cap = max(1.0, remaining)
        if requested_timeout is None:
            return cap
        return min(max(0.0, float(requested_timeout)), cap)

    def _check_budget(self, target: BotSpec) -> int:
        if self._ctx.remaining_token_budget <= 0:
            raise DelegationError(
                "budget_exhausted", "parent token budget is exhausted"
            )
        child_budget = min(
            int(target.governance.budget.max_tokens_per_run),
            int(self._ctx.remaining_token_budget),
        )
        if child_budget <= 0:
            raise DelegationError(
                "budget_exhausted", "child token budget is exhausted"
            )
        return child_budget

    def check(
        self,
        target_bot_id: str,
        *,
        requested_timeout: float | None = None,
    ) -> tuple[BotSpec, float, int]:
        """Return ``(target_spec, child_timeout, child_budget)`` or raise."""
        target = self._resolve_target(target_bot_id)
        self._check_chain_and_hops(target.metadata.id)
        timeout = self._check_deadline(requested_timeout)
        budget = self._check_budget(target)
        return target, timeout, budget


def child_session_key(
    ctx: DelegationContext,
    *,
    tenant_id: str,
    project_id: str,
    target_bot_id: str,
) -> str:
    """Delegation-isolated session key (never collides with the target's chat)."""
    return (
        f"{tenant_id}:{project_id}:{target_bot_id}:delegation:"
        f"{ctx.trace_id}:hop{len(ctx.call_chain)}"
    )


def make_delegate_to_bot_tool(
    gateway: Any,
    current_bot: BotSpec,
    ctx: DelegationContext,
    *,
    ctx_provider: Callable[[], DelegationContext] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AgentTool:
    """Build the standard ``delegate_to_bot`` tool bound to the current turn."""

    async def execute(
        tool_call_id: str,
        args: dict[str, Any],
        abort: Any,
        on_update: Callable[[ToolResultAgent], None] | None = None,
    ) -> ToolResultAgent:
        del tool_call_id, on_update
        active_ctx = ctx_provider() if ctx_provider is not None else ctx
        target_ref = str(args.get("target_bot_id") or "").strip()
        task = str(args.get("task") or "").strip()
        if not target_ref or not task:
            return DelegationError(
                "invalid_arguments",
                "target_bot_id and task are required",
                target_bot_id=target_ref,
            ).to_result()
        if abort is not None and getattr(abort, "aborted", False):
            return DelegationError("cancelled", "delegation aborted").to_result()
        raw_timeout = args.get("timeout_sec")
        try:
            requested_timeout = float(raw_timeout) if raw_timeout is not None else None
        except (TypeError, ValueError):
            return DelegationError(
                "invalid_arguments", "timeout_sec must be a number"
            ).to_result()
        guard = DelegationGuard(
            gateway,
            current_bot,
            active_ctx,
            clock=clock,
        )
        try:
            target, child_timeout, child_budget = guard.check(
                target_ref, requested_timeout=requested_timeout
            )
        except DelegationError as exc:
            return exc.to_result()

        summary = str(args.get("context_summary") or "").strip()
        prompt = f"{task}\n\n[context_summary]\n{summary}" if summary else task
        session_key = child_session_key(
            active_ctx,
            tenant_id=target.metadata.tenant_id,
            project_id=target.metadata.project_id,
            target_bot_id=target.metadata.id,
        )
        child_ctx = DelegationContext(
            trace_id=active_ctx.trace_id,
            root_session_key=active_ctx.root_session_key,
            call_chain=active_ctx.call_chain + (target.metadata.id,),
            max_hops=active_ctx.max_hops,
            deadline_monotonic=active_ctx.deadline_monotonic,
            remaining_token_budget=child_budget,
            unattended_policy=active_ctx.unattended_policy,
        )
        try:
            result = await gateway.run_delegated_turn(
                target_spec=target,
                parent_spec=current_bot,
                prompt=prompt,
                session_key=session_key,
                ctx=child_ctx,
                timeout_sec=child_timeout,
                token_budget=child_budget,
                abort=abort,
            )
        except DelegationError as exc:
            return exc.to_result()
        except Exception as exc:  # noqa: BLE001 - tool failures are results
            return DelegationError(
                "delegation_failed",
                f"{type(exc).__name__}: {exc}",
                target_bot_id=target.metadata.id,
            ).to_result()
        if isinstance(result, dict):
            try:
                spent = int(result.get("tokens_used") or 0)
            except (TypeError, ValueError, OverflowError):
                spent = 0
            if spent > 0:
                active_ctx.remaining_token_budget = max(
                    0, active_ctx.remaining_token_budget - spent
                )
        return _result_to_tool(target.metadata.id, result)

    return AgentTool(
        name=DELEGATE_TOOL_NAME,
        description=(
            "将子任务结构化委托给同租户内的领域专家 Bot 执行并返回结果摘要。"
        ),
        parameters={
            "type": "object",
            "required": ["target_bot_id", "task"],
            "properties": {
                "target_bot_id": {
                    "type": "string",
                    "description": "目标专家 Bot 的 slug 或 id",
                },
                "task": {
                    "type": "string",
                    "description": "清晰、自包含的子任务说明与期望输出格式",
                },
                "context_summary": {
                    "type": "string",
                    "description": "必要的背景摘要（禁止透传密钥）",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "可选子任务超时，不得超过父 Turn 剩余超时",
                },
            },
        },
        execute=execute,
        approval="read",
    )


def _result_to_tool(target_bot_id: str, result: Any) -> ToolResultAgent:
    if not isinstance(result, dict):
        result = {"status": "ok", "target_bot_id": target_bot_id, "text": str(result)}
    payload: dict[str, Any] = {
        "status": str(result.get("status") or "ok"),
        "target_bot_id": str(result.get("target_bot_id") or target_bot_id),
        "text": str(result.get("text") or ""),
        "tokens_used": int(result.get("tokens_used") or 0),
        "trace_id": str(result.get("trace_id") or ""),
    }
    if result.get("error"):
        payload["error"] = str(result["error"])
    is_error = payload["status"] != "ok"
    return ToolResultAgent(
        content=[TextContent(text=json.dumps(payload, ensure_ascii=False))],
        details=payload,
        is_error=is_error,
        error_kind="" if not is_error else payload["status"],
    )
