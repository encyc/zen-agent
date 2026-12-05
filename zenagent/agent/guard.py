"""Runaway detection: interrupt a model that repeats the same call batch.

A model can get stuck re-issuing byte-identical tool calls. The loop cannot tell
"stuck" from "busy" by watching a clock, but it can by watching the calls: a
batch whose signature equals the previous batch's asks the world for the same
thing again, so a run of identical batches means the run cannot make progress.

The detector is deliberately narrow. Poll-shaped calls (``wait``, ``sleep``,
``tail``, ``ps``, ...) observe a changing state, so a batch made only of them
resets the streak instead of extending it.

The detector reports; the loop decides. It returns the reason as a string, so
the run can end with ``loop_detected`` and hand the reason to the caller.
Nothing is written into the transcript and no corrective message ever exists —
which is why this module knows nothing about ``UserMessage``.
"""

from __future__ import annotations

import json
import re

from zenagent.types import ToolCall

__all__ = [
    "LOOP_GUARD_THRESHOLD",
    "POLL_COMMAND",
    "RunawayDetector",
    "calls_signature",
    "is_poll_call",
]

#: Identical batches in a row before the loop intervenes.
LOOP_GUARD_THRESHOLD = 5

#: Commands that are legitimate to repeat: they observe a changing state.
POLL_COMMAND = re.compile(r"^\s*(sleep|wait|tail|ps|pgrep|top|jobs)\b")

#: Longest argument rendering quoted in a run's stopping reason.
_REASON_ARGS_LIMIT = 120
#: Number normalization for semantic tool error fingerprints (line numbers, PIDs, timings).
_ERROR_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_ERROR_WS_RE = re.compile(r"\s+")
#: Generic bash header / summary lines that carry no distinct failure cause.
_EXIT_CODE_LINE = re.compile(r"^exit code:\s*-?\d+\s*$")
_SUMMARY_TAIL_LINE = re.compile(
    r"^(?:=+\s.*=+|Found \d+ errors? in \d+ files?)\s*$", re.IGNORECASE
)
#: Minimum number of A<->B alternations before flagging an oscillating loop.
_MIN_OSCILLATION_ROUNDS = 4


def _error_fingerprint(outcomes: list | None) -> tuple[tuple[str, str], ...] | None:
    """Normalized failure signature for a tool batch, or None when all succeeded.

    Strips generic ``exit code: N`` headers and test-runner summary tails so
    unrelated failing probes (``rg``, different ``pytest`` files) never collide
    onto the same signature.
    """
    if not outcomes:
        return None
    failed: list[tuple[str, str]] = []
    for outcome in outcomes:
        result = getattr(outcome, "result", None)
        call = getattr(outcome, "call", None)
        if result is None or call is None:
            continue
        exit_code = (getattr(result, "details", None) or {}).get("exit_code")
        is_failed = bool(getattr(result, "is_error", False)) or (
            isinstance(exit_code, int) and exit_code != 0
        )
        if not is_failed:
            continue
        blocks = getattr(result, "content", ()) or ()
        raw = "\n".join(
            getattr(b, "text", "") for b in blocks if getattr(b, "text", "")
        ).strip()
        meaningful = [
            line.strip()
            for line in raw.splitlines()
            if line.strip()
            and not _EXIT_CODE_LINE.match(line.strip())
            and not _SUMMARY_TAIL_LINE.match(line.strip())
        ]
        if not meaningful:
            # Output-less non-zero probes (e.g. `rg`, `test -f`, `diff -q`) are
            # normal exploration, not identical tool failures.
            continue
        snippet = (
            f"{meaningful[0]} | {meaningful[-1]}"
            if len(meaningful) > 1
            else meaningful[0]
        )
        norm = _ERROR_WS_RE.sub(" ", _ERROR_NUM_RE.sub("#", snippet))[:180]
        failed.append((call.name, norm))
    return tuple(sorted(failed)) if failed else None


def is_poll_call(call: ToolCall) -> bool:
    """Whether this call is a pure wait/observe poll (exempt from the guard)."""
    if call.name == "wait":
        # Waiting for a background job is exactly the legitimate long poll.
        return True
    if call.name != "bash":
        return False
    return bool(POLL_COMMAND.match(str(call.arguments.get("command", ""))))


def calls_signature(calls: list[ToolCall]) -> tuple:
    """Stable signature of a tool batch, for detecting identical repeats."""
    return tuple(
        sorted(
            (call.name, json.dumps(call.arguments, sort_keys=True, default=str))
            for call in calls
        )
    )


class RunawayDetector:
    """Per-run repeat counter: identical batches, period-2 oscillations, and repeated errors.

    Per run, not per session: a fresh instruction may legitimately ask for the
    same call the previous run made.
    """

    def __init__(self, threshold: int = LOOP_GUARD_THRESHOLD) -> None:
        self.threshold = max(int(threshold), 1)
        self._last: tuple | None = None
        self._streak = 0
        self._prev_sig: tuple | None = None
        self._prev_desc: str = ""
        self._osc_streak = 0
        self._last_error_sig: tuple[tuple[str, str], ...] | None = None
        self._error_streak = 0

    def observe(
        self, calls: list[ToolCall], *, outcomes: list | None = None
    ) -> str | None:
        """Record one tool batch; return the reason when it is a runaway.

        ``None`` means "keep going". A non-empty string is the run's stopping
        detail: identical repeats, A<->B oscillating batches, or consecutive
        identical normalized tool failures.
        """
        if all(is_poll_call(call) for call in calls):
            self._last = None
            self._prev_sig = None
            self._streak = 0
            self._osc_streak = 0
            self._error_streak = 0
            self._last_error_sig = None
            return None

        signature = calls_signature(calls)
        desc = _describe(calls)

        # 1. Exact identical batch repeat.
        if signature == self._last:
            self._streak += 1
            self._prev_sig = None
            self._osc_streak = 0
        else:
            # 2. Period-2 oscillation (A -> B -> A -> B ...).
            if self._prev_sig is not None and signature == self._prev_sig:
                self._osc_streak += 1
            else:
                self._osc_streak = 0
            self._prev_sig = self._last
            self._last = signature
            self._streak = 1

        if self._streak >= self.threshold:
            return f"{self._streak}x {desc}"

        osc_limit = max(self.threshold, _MIN_OSCILLATION_ROUNDS)
        if self._osc_streak >= osc_limit:
            return f"oscillating loop ({self._osc_streak} alternations): {self._prev_desc} <-> {desc}"

        self._prev_desc = desc

        # 3. Repeated identical normalized tool error across consecutive batches.
        err_sig = _error_fingerprint(outcomes)
        if err_sig is not None:
            if err_sig == self._last_error_sig:
                self._error_streak += 1
            else:
                self._last_error_sig = err_sig
                self._error_streak = 1
            if self._error_streak >= self.threshold:
                first_tool, first_msg = err_sig[0]
                return f"{self._error_streak}x repeated error in {first_tool}: {first_msg}"
        else:
            self._last_error_sig = None
            self._error_streak = 0

        return None


def _describe(calls: list[ToolCall]) -> str:
    """Name the first call of a batch, arguments truncated to one line."""
    if not calls:
        return "(empty batch)"
    first = calls[0]
    args = json.dumps(first.arguments, sort_keys=True, default=str)
    if len(args) > _REASON_ARGS_LIMIT:
        args = args[: _REASON_ARGS_LIMIT - 3] + "..."
    return f"{first.name}({args})"
