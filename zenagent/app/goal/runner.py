"""Frontend-agnostic multi-turn Goal runner (P1.5 decoupling).

Drives ``GoalController`` directly against ``runtime.agent`` without depending
on ``ChatController`` or any interactive UI. Used by headless ``zen -p --goal``
and ACP's single-request ``/goal`` flow so both share identical turn accounting,
hard-budget enforcement, verifier execution, and persisted-check safety rules.
"""

from __future__ import annotations

import os
import time
from dataclasses import replace

from zenagent.app.goal.state import (
    GoalTurnContext,
    goal_tokens,
    render_goal_prompt,
)
from zenagent.app.runtime.types import RuntimeLike
from zenagent.app.support import model_api_of
from zenagent.app.views import GoalView, usage_total
from zenagent.events import AgentEvent

__all__ = ["DEFAULT_HEADLESS_MAX_TURNS", "GoalRunner"]

#: Safety cap applied to unattended headless ``--goal`` runs when
#: ``ZENAGENT_GOAL_MAX_TURNS`` is unset (setting ``ZENAGENT_GOAL_MAX_TURNS=0``
#: explicitly lifts the cap).
DEFAULT_HEADLESS_MAX_TURNS = 20


class GoalRunner:
    """Synchronous-await multi-turn driver over ``runtime.goal`` and ``runtime.agent``."""

    def __init__(self, runtime: RuntimeLike) -> None:
        self.runtime = runtime

    def _apply_default_cap(self, default_max_turns: int | None) -> None:
        if default_max_turns is None or default_max_turns <= 0:
            return
        if "ZENAGENT_GOAL_MAX_TURNS" in os.environ:
            return
        controller = self.runtime.goal
        if controller._limits.max_turns == 0:
            controller._limits = replace(
                controller._limits, max_turns=int(default_max_turns)
            )

    def _prepare_goal(
        self,
        objective: str | None,
        *,
        check: str | None,
        resume_existing: bool,
        trust_persisted_check: bool,
    ) -> str | None:
        controller = self.runtime.goal
        if objective:
            state = controller.set(objective, check=check)
            return render_goal_prompt(state)
        if not resume_existing:
            return None
        state = controller.state
        if state is None:
            return None
        if check is not None:
            state = controller.set(state.objective, check=check)
            return render_goal_prompt(state)
        if state.status == "paused":
            if state.check and not trust_persisted_check:
                # Persisted shell checks stay paused unless explicitly trusted.
                return None
            resumed = controller.resume()
            if resumed is None:
                return None
            return render_goal_prompt(resumed)
        if state.status == "active":
            return render_goal_prompt(state)
        return None

    async def run_to_completion(
        self,
        objective: str | None = None,
        *,
        check: str | None = None,
        resume_existing: bool = False,
        trust_persisted_check: bool = False,
        default_max_turns: int | None = None,
        images=None,
    ) -> GoalView | None:
        """Run turns until the goal reaches a terminal or paused state."""
        self._apply_default_cap(default_max_turns)
        prompt = self._prepare_goal(
            objective,
            check=check,
            resume_existing=resume_existing,
            trust_persisted_check=trust_persisted_check,
        )
        controller = self.runtime.goal
        if prompt is None:
            return controller.snapshot()

        agent = self.runtime.agent
        pending_images = images
        while prompt is not None:
            state = controller.state
            if state is None or state.status != "active":
                break
            tool_calls = 0
            subagent_tokens = 0
            start_usage = usage_total(agent.messages)
            started_at = time.monotonic()

            def _track(event: AgentEvent) -> None:
                nonlocal tool_calls, subagent_tokens
                if event.type == "tool_execution_end":
                    tool_calls += 1
                    details = getattr(getattr(event, "result", None), "details", None)
                    if isinstance(details, dict) and "subagent_tokens" in details:
                        subagent_tokens += int(details.get("subagent_tokens") or 0)

            unsubscribe = agent.subscribe(_track)
            controller.note_turn_start(auto=True)
            try:
                await agent.prompt(prompt, images=pending_images or None)
            finally:
                unsubscribe()
                pending_images = None

            end_usage = usage_total(agent.messages)
            tokens_delta = max(
                0,
                goal_tokens(end_usage, model_api_of(agent.model))
                - goal_tokens(start_usage, model_api_of(agent.model)),
            )
            ctx = GoalTurnContext(
                messages=list(agent.messages),
                auto=True,
                tool_calls=tool_calls,
                termination=agent.termination,
                tokens_delta=tokens_delta,
                subagent_tokens_delta=subagent_tokens,
                elapsed_s=max(0.0, time.monotonic() - started_at),
                user_queued=False,
            )
            controller.settle_turn(ctx)
            if agent.termination in ("aborted", "error", "loop_detected"):
                await controller.after_turn(ctx, account=False)
                break
            decision = await controller.after_turn(ctx, account=False)
            if decision.action == "continue" and decision.prompt:
                prompt = decision.prompt
                continue
            break

        return controller.snapshot()
