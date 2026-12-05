"""Compaction orchestration for ``ChatController``.

The method that owns a compaction grew past what ``chat.py`` may hold (that
file is on the architecture allowlist and may only shrink), and the split is
honest: everything here is about *when* a summary may run and what happens to
the controller's flags while it does. ``zenagent/app/compact.py`` still owns
what a compaction writes; this module only drives it.

The functions take the controller as their first argument — the same shape as
``goal_chat.py``, not a second state owner.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zenagent.app.compact import KEEP_RECENT_TOKENS, compact, manual_keep_recent
from zenagent.app.views import last_request_usage
from zenagent.events import Aborted, AbortToken
from zenagent.i18n import t

if TYPE_CHECKING:
    from zenagent.app.runtime_types import ChatLike as ChatController

__all__ = ["compact_now"]


async def compact_now(chat: ChatController, *, force: bool = False) -> str | None:
    """Summarize the transcript in place behind a compaction boundary.

    The session file keeps its identity: the summary is appended to the same
    JSONL and the Agent's live context becomes just the summary. Refuses
    mid-run (nested model calls would corrupt the transcript) and on an empty
    transcript. ``force`` is the auto path: the controller already owns the
    busy flag, so only the agent streaming check applies.

    A manual call owns ``_compacting`` for its whole duration too. That is what
    makes ``status.running`` true while the summarizer streams, so a frontend
    shows a stop affordance instead of a dead window, and what makes the host
    route a session switch to a sibling slot instead of swapping messages under
    the in-flight compaction. ``cancel_compaction`` aborts it.
    """
    runtime = chat.runtime
    if not force and (chat._running or chat._compacting):
        return None
    if runtime.agent.is_streaming:
        return None
    if not runtime.agent.messages:
        return None
    before = chat._before_tokens()
    token = AbortToken()
    chat._compact_abort = token
    if not force:
        # The auto path sets the flag around the whole turn (see
        # ``_maybe_auto_compact``); a manual one owns it here.
        chat._compacting = True
        chat._notify()
    try:
        await compact(
            runtime.agent,
            runtime.session,
            reason="auto" if force else "manual",
            tokens_before=before,
            # The automatic path keeps the budget pi tuned (20k of recent
            # context near the limit); an explicit /compact must actually
            # shrink a normal-sized conversation instead of keeping it whole.
            keep_recent_tokens=(
                KEEP_RECENT_TOKENS
                if force
                else manual_keep_recent(runtime.agent.messages)
            ),
            abort=token,
        )
    except Aborted:
        chat._notify()
        return t("notice.compaction_cancelled")
    finally:
        chat._compact_abort = None
        if not force:
            chat._compacting = False
    # The summary replaced the sized transcript; reseed the guard so the
    # auto-compaction check cannot fire again before a real request lands.
    runtime.guard.last_usage = last_request_usage(runtime.agent.messages)
    chat.reload_transcript()
    text = t("notice.compacted", tokens=before)
    chat._notify()
    return text
