"""Active triggers: unified ``TriggerEnvelope`` and a deterministic ``TriggerScheduler``.

Reuses :mod:`zenagent.automations.schedule` for calendar arithmetic (six kinds,
DST gaps skipped) and :mod:`zenagent.automations.due` semantics (anchor, catch
up only the newest missed slot, stale ``once`` expiry) without the desktop's
single-run concurrency cap.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from zenagent.automations.due import CATCHUP_LATE_S, ONCE_EXPIRY_S
from zenagent.automations.schedule import Schedule, parse_schedule
from zenagent.bot.protocol import DeliveryTarget
from zenagent.bot.spec import BotSpec, TriggerSpec
from zenagent.bot.store import BotStore, TriggerRunRecord, TriggerRunState

logger = logging.getLogger(__name__)

__all__ = [
    "TriggerEnvelope",
    "TriggerScheduler",
    "is_in_quiet_hours",
]

Origin = Literal["cron", "webhook", "event"]
UnattendedPolicy = Literal["read_only", "ask_approval", "deny_writes"]

_QUIET_RE = re.compile(
    r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*-\s*([01]?\d|2[0-3]):([0-5]\d)\s*$"
)


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def _minutes(hour: int, minute: int) -> int:
    return hour * 60 + minute


def is_in_quiet_hours(now: datetime, quiet_hours: str | None, tz_name: str) -> bool:
    """Whether ``now`` falls inside a ``"HH:MM-HH:MM"`` quiet window.

    Handles windows that cross midnight (``22:00-08:00``). Timezone defaults to
    UTC when ``tz_name`` is empty; a naive ``now`` is treated as UTC.
    """
    if quiet_hours is None or not quiet_hours.strip():
        return False
    match = _QUIET_RE.match(quiet_hours)
    if match is None:
        raise ValueError(
            f"quiet_hours must be 'HH:MM-HH:MM', got {quiet_hours!r}"
        )
    tz = ZoneInfo(tz_name) if tz_name else UTC
    local = _ensure_aware(now).astimezone(tz)
    current = _minutes(local.hour, local.minute)
    start = _minutes(int(match.group(1)), int(match.group(2)))
    end = _minutes(int(match.group(3)), int(match.group(4)))
    if start == end:
        return False
    if start < end:
        return start <= current < end
    return current >= start or current < end


@dataclass(frozen=True)
class TriggerEnvelope:
    """Normalized non-human trigger entering the Gateway pipeline."""

    trigger_id: str
    origin: Origin
    idempotency_key: str
    bot_id: str
    tenant_id: str
    project_id: str
    prompt: str
    deliver_to: DeliveryTarget
    unattended_policy: UnattendedPolicy = "read_only"
    scheduled_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    trace_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class _ActiveRun:
    task: asyncio.Task[TriggerRunRecord | None]


@dataclass(frozen=True)
class _ScheduledTrigger:
    spec: BotSpec
    trigger: TriggerSpec
    schedule: Schedule | None


class TriggerScheduler:
    """Cron trigger scheduler with quiet-hours, concurrency, and idempotency."""

    def __init__(
        self,
        bots: Sequence[BotSpec],
        store: BotStore,
        gateway: Any,
        *,
        max_concurrent_triggers: int = 3,
        poll_interval_sec: float = 5.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._gateway = gateway
        self._max_concurrent = max(1, int(max_concurrent_triggers))
        self._poll_interval_sec = max(0.01, float(poll_interval_sec))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._semaphore = asyncio.Semaphore(self._max_concurrent)
        self._items: list[_ScheduledTrigger] = []
        for spec in bots:
            self._register_spec(spec)
        self._anchor_floor = _ensure_aware(self._clock()).timestamp()
        self._loop_task: asyncio.Task[None] | None = None
        self._active: dict[tuple[str, str], _ActiveRun] = {}

    # -- registration / inspection -----------------------------------------

    def _register_spec(self, spec: BotSpec) -> None:
        for trigger in spec.triggers:
            if not trigger.enabled:
                continue
            schedule: Schedule | None = None
            try:
                ZoneInfo(trigger.timezone or "UTC")
            except Exception as exc:  # noqa: BLE001 - bad spec skips this trigger
                logger.warning(
                    "trigger %s/%s has invalid timezone %r: %s",
                    spec.metadata.id,
                    trigger.id,
                    trigger.timezone,
                    exc,
                )
                continue
            if trigger.type == "cron":
                if not trigger.schedule:
                    continue
                try:
                    schedule = parse_schedule(trigger.schedule)
                except ValueError as exc:
                    logger.warning(
                        "trigger %s/%s has invalid schedule %r: %s",
                        spec.metadata.id,
                        trigger.id,
                        trigger.schedule,
                        exc,
                    )
                    continue
            self._items.append(
                _ScheduledTrigger(spec=spec, trigger=trigger, schedule=schedule)
            )

    @property
    def bots(self) -> tuple[BotSpec, ...]:
        return tuple({item.spec.metadata.id: item.spec for item in self._items}.values())

    def list_triggers(self) -> list[dict[str, Any]]:
        """Descriptions used by ``zen bot triggers list``."""
        now_s = _ensure_aware(self._clock()).timestamp()
        rows: list[dict[str, Any]] = []
        for item in self._items:
            anchor = self._anchor_for(item)
            next_slot = (
                item.schedule.next_slot(anchor, tz=self._schedule_tz(item))
                if item.schedule is not None
                else None
            )
            last = self._store.get_last_trigger_run(
                item.trigger.id, bot_id=item.spec.metadata.id
            )
            rows.append(
                {
                    "trigger_id": item.trigger.id,
                    "bot_id": item.spec.metadata.id,
                    "type": item.trigger.type,
                    "schedule": item.trigger.schedule,
                    "timezone": item.trigger.timezone,
                    "quiet_hours": item.trigger.quiet_hours,
                    "concurrency": item.trigger.concurrency,
                    "unattended_policy": item.trigger.unattended_policy,
                    "deliver_to": (
                        {
                            "channel_id": item.trigger.deliver_to.channel_id,
                            "target_id": item.trigger.deliver_to.target_id,
                        }
                        if item.trigger.deliver_to is not None
                        else None
                    ),
                    "next_fire_at": (
                        datetime.fromtimestamp(next_slot, tz=UTC).isoformat()
                        + f" (in {max(0.0, next_slot - now_s):.1f}s)"
                        if next_slot is not None
                        else None
                    ),
                    "last_state": last.state if last is not None else None,
                }
            )
        return rows

    def get_trigger(
        self, trigger_id: str, *, bot_id: str | None = None
    ) -> _ScheduledTrigger | None:
        for item in self._items:
            if item.trigger.id == trigger_id and (
                bot_id is None or item.spec.metadata.id == bot_id
            ):
                return item
        return None

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            return
        grace = max(
            (float(item.spec.runtime.turn_timeout_sec) for item in self._items),
            default=0.0,
        ) + 60.0
        recovered = self._store.fail_running_trigger_runs(
            now=self._clock(),
            older_than_sec=grace,
            scopes=[self._scope(item) for item in self._items],
        )
        if recovered:
            logger.warning(
                "trigger scheduler recovered %d stale running run(s)", recovered
            )
        self._loop_task = asyncio.create_task(self._loop(), name="bot-trigger-scheduler")

    async def stop(self) -> None:
        task = self._loop_task
        self._loop_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        active = list(self._active.values())
        if active:
            for run in active:
                run.task.cancel()
            await asyncio.gather(*(r.task for r in active), return_exceptions=True)
        self._active.clear()

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick_once()
                await asyncio.sleep(self._poll_interval_sec)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("trigger scheduler tick failed", exc_info=True)
                await asyncio.sleep(self._poll_interval_sec)

    # -- scheduling ---------------------------------------------------------

    def _anchor_for(self, item: _ScheduledTrigger) -> float:
        """Effective anchor: newest recorded slot/end, else the process floor."""
        last = self._store.get_last_trigger_run(
            item.trigger.id, bot_id=item.spec.metadata.id
        )
        if last is None:
            return self._anchor_floor
        slot_ts = _ensure_aware(last.scheduled_at).timestamp()
        end_ts = (
            _ensure_aware(last.ended_at).timestamp()
            if last.ended_at is not None
            else 0.0
        )
        return max(slot_ts, end_ts)

    @staticmethod
    def _schedule_tz(item: _ScheduledTrigger) -> str | None:
        if item.schedule is None or item.schedule.kind == "interval":
            return None
        return item.trigger.timezone or "UTC"

    def _due_slot(self, item: _ScheduledTrigger, now_ts: float) -> float | None:
        if item.trigger.type != "cron" or item.schedule is None:
            return None
        anchor = self._anchor_for(item)
        tz = self._schedule_tz(item)
        slot = item.schedule.next_slot(anchor, tz=tz)
        if slot is None or slot > now_ts:
            return None
        if item.schedule.kind == "once":
            if now_ts - slot > ONCE_EXPIRY_S:
                return None
            return slot
        # Catch up only the newest missed slot; older slots are counted, never replayed.
        cursor = slot
        while True:
            nxt = item.schedule.next_slot(cursor, tz=tz)
            if nxt is None or nxt > now_ts:
                break
            cursor = nxt
        return cursor

    async def tick_once(self, now: datetime | None = None) -> list[TriggerRunRecord]:
        """Fire every due trigger once (deterministic seam for unit tests)."""
        if self._loop_task is not None and self._loop_task.done():
            self._loop_task = None
        now_dt = _ensure_aware(now if now is not None else self._clock())
        now_ts = now_dt.timestamp()
        due: list[tuple[float, _ScheduledTrigger]] = []
        for item in self._items:
            slot = self._due_slot(item, now_ts)
            if slot is not None:
                due.append((slot, item))
        due.sort(key=lambda pair: pair[0])
        if not due:
            return []
        tasks = [
            asyncio.create_task(self._fire_item(item, slot, now_dt))
            for slot, item in due
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        records: list[TriggerRunRecord] = []
        for result in results:
            if isinstance(result, BaseException):
                if not isinstance(result, asyncio.CancelledError):
                    logger.warning("trigger run dispatch failed: %s", result)
                continue
            if result is not None:
                records.append(result)
        return records

    def make_envelope(
        self,
        item: _ScheduledTrigger,
        slot: float,
        *,
        origin: Origin = "cron",
        idempotency_key: str | None = None,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TriggerEnvelope:
        trig = item.trigger
        deliver = trig.deliver_to
        channel_id = deliver.channel_id if deliver is not None else (
            item.spec.channels[0].id if item.spec.channels else ""
        )
        target_id = deliver.target_id if deliver is not None else ""
        policy: UnattendedPolicy = (
            "ask_approval" if trig.unattended_policy == "ask" else trig.unattended_policy
        )
        signed_at = datetime.fromtimestamp(slot, tz=UTC)
        return TriggerEnvelope(
            trigger_id=trig.id,
            origin=origin,
            idempotency_key=(
                idempotency_key
                or f"trigger:{item.spec.metadata.id}:{trig.id}:{int(slot)}"
            ),
            bot_id=item.spec.metadata.id,
            tenant_id=item.spec.metadata.tenant_id,
            project_id=item.spec.metadata.project_id,
            prompt=trig.prompt,
            deliver_to=DeliveryTarget(channel_id=channel_id, chat_id=target_id),
            unattended_policy=policy,
            scheduled_at=signed_at,
            trace_id=trace_id or uuid.uuid4().hex,
            metadata=dict(metadata or {}),
        )

    async def _fire_item(
        self,
        item: _ScheduledTrigger,
        slot: float,
        now_dt: datetime,
        envelope: TriggerEnvelope | None = None,
    ) -> TriggerRunRecord | None:
        trig = item.trigger
        bot_id = item.spec.metadata.id
        key = (
            envelope.idempotency_key
            if envelope is not None
            else f"trigger:{bot_id}:{trig.id}:{int(slot)}"
        )
        if self._store.get_trigger_run_by_key(key) is not None:
            return None
        slot_dt = datetime.fromtimestamp(slot, tz=UTC)
        if envelope is None and self._quiet_skips(item, slot, slot_dt):
            return self._record_skip(item, slot_dt, key, "skipped_quiet_hours")

        policy = trig.concurrency
        if policy == "replace":
            await self._cancel_active(item)
        elif policy == "skip" and self._is_busy(item):
            return self._record_skip(
                item, slot_dt, key, "skipped_busy", summary="previous run still running"
            )
        elif policy == "queue":
            await self._wait_active(item)

        env = envelope or self.make_envelope(item, slot)
        record_id = f"tr_{uuid.uuid4().hex[:16]}"
        inserted = self._store.record_trigger_run_if_new(
            trigger_id=trig.id,
            bot_id=bot_id,
            idempotency_key=key,
            scheduled_at=slot_dt,
            started_at=_ensure_aware(now_dt),
            state="running",
            trace_id=env.trace_id,
            run_id=record_id,
        )
        if not inserted:
            return None
        self._audit(env, bot_id, "trigger.started", f"trigger {trig.id} started")
        task = asyncio.create_task(
            self._execute(item, env, record_id, slot_dt),
            name=f"trigger:{trig.id}:{int(slot)}",
        )
        scope = (bot_id, trig.id)
        self._active[scope] = _ActiveRun(task=task)
        try:
            return await task
        finally:
            current = self._active.get(scope)
            if current is not None and current.task is task:
                self._active.pop(scope, None)

    def _quiet_skips(
        self, item: _ScheduledTrigger, slot: float, slot_dt: datetime
    ) -> bool:
        trig = item.trigger
        if not trig.quiet_hours:
            return False
        priority = getattr(trig, "priority", "")
        if priority == "p0":
            return False
        return is_in_quiet_hours(slot_dt, trig.quiet_hours, trig.timezone)

    @staticmethod
    def _scope(item: _ScheduledTrigger) -> tuple[str, str]:
        return (item.spec.metadata.id, item.trigger.id)

    def _is_busy(self, item: _ScheduledTrigger) -> bool:
        run = self._active.get(self._scope(item))
        if run is not None and not run.task.done():
            return True
        return (
            self._store.get_active_trigger_run(
                item.trigger.id, bot_id=item.spec.metadata.id
            )
            is not None
        )

    async def _cancel_active(self, item: _ScheduledTrigger) -> None:
        run = self._active.get(self._scope(item))
        if run is None or run.task.done():
            return
        run.task.cancel()
        await asyncio.gather(run.task, return_exceptions=True)

    async def _wait_active(self, item: _ScheduledTrigger) -> None:
        run = self._active.get(self._scope(item))
        if run is not None and not run.task.done():
            await asyncio.gather(run.task, return_exceptions=True)

    def _record_skip(
        self,
        item: _ScheduledTrigger,
        slot_dt: datetime,
        key: str,
        state: TriggerRunState,
        *,
        summary: str = "",
    ) -> TriggerRunRecord | None:
        inserted = self._store.record_terminal_trigger_run(
            trigger_id=item.trigger.id,
            bot_id=item.spec.metadata.id,
            idempotency_key=key,
            state=state,
            scheduled_at=slot_dt,
            summary=summary or state,
            now=_ensure_aware(self._clock()),
        )
        if not inserted:
            return None
        record = self._store.get_trigger_run_by_key(key)
        self._audit(
            self.make_envelope(item, slot_dt.timestamp(), idempotency_key=key),
            item.spec.metadata.id,
            f"trigger.{state}",
            summary or state,
        )
        return record

    async def _execute(
        self,
        item: _ScheduledTrigger,
        env: TriggerEnvelope,
        record_id: str,
        slot_dt: datetime,
    ) -> TriggerRunRecord | None:
        state: TriggerRunState = "completed"
        summary = ""
        error: str | None = None
        try:
            async with self._semaphore:
                try:
                    result = await self._gateway.handle_trigger(env)
                    summary = str(result)[:500]
                    if summary.startswith("failed:"):
                        state = "failed"
                        error = summary.partition(":")[2].strip() or summary
                    elif summary.startswith("skipped:"):
                        state = "skipped_busy"
                except Exception as exc:  # noqa: BLE001 - failed run is recorded, not raised
                    state = "failed"
                    error = str(exc)
                    summary = f"failed: {exc}"
        except asyncio.CancelledError:
            state = "cancelled"
            summary = "cancelled"
            error = None
            self._store.finish_trigger_run(
                record_id, state="cancelled", summary=summary, ended_at=self._clock()
            )
            self._audit(env, item.spec.metadata.id, "trigger.cancelled", summary)
            raise
        ended = self._clock()
        self._store.finish_trigger_run(
            record_id, state=state, summary=summary, error=error, ended_at=ended
        )
        late = (ended.timestamp() - slot_dt.timestamp()) > CATCHUP_LATE_S
        self._audit(
            env,
            item.spec.metadata.id,
            f"trigger.{state}",
            summary or state,
            detail={"catch_up": late},
        )
        return self._store.get_trigger_run(record_id)

    def _audit(
        self,
        env: TriggerEnvelope,
        bot_id: str,
        event_type: str,
        summary: str,
        *,
        detail: dict[str, Any] | None = None,
    ) -> None:
        session_key = (
            f"{env.tenant_id}:{env.project_id}:{bot_id}:"
            f"trigger:{env.trigger_id}"
        )
        payload = {
            "trigger_id": env.trigger_id,
            "origin": env.origin,
            "idempotency_key": env.idempotency_key,
            "unattended_policy": env.unattended_policy,
            **(detail or {}),
        }
        self._store.append_audit_log(
            trace_id=env.trace_id,
            session_key=session_key,
            bot_id=bot_id,
            event_type=event_type,
            summary=summary[:500],
            detail=payload,
        )

    # -- manual / event entry points ---------------------------------------

    async def run_trigger_now(
        self,
        trigger_id: str,
        *,
        bot_id: str | None = None,
        now: datetime | None = None,
    ) -> TriggerRunRecord | None:
        """Fire one trigger immediately (operator verification; skips quiet hours)."""
        item = self.get_trigger(trigger_id, bot_id=bot_id)
        if item is None:
            raise KeyError(f"unknown trigger {trigger_id!r}")
        now_dt = _ensure_aware(now if now is not None else self._clock())
        slot = now_dt.timestamp()
        key = (
            f"trigger:{item.spec.metadata.id}:{trigger_id}:manual:{int(slot * 1000)}"
        )
        env = self.make_envelope(item, slot, idempotency_key=key, trace_id=uuid.uuid4().hex)
        return await self._fire_item(item, slot, now_dt, envelope=env)

    async def enqueue_event(
        self,
        trigger_id: str,
        *,
        bot_id: str | None = None,
        origin: Origin = "event",
        metadata: dict[str, Any] | None = None,
    ) -> TriggerRunRecord | None:
        """Deliver a non-cron trigger envelope immediately (event bus / webhook)."""
        item = self.get_trigger(trigger_id, bot_id=bot_id)
        if item is None:
            raise KeyError(f"unknown trigger {trigger_id!r}")
        now_dt = _ensure_aware(self._clock())
        slot = now_dt.timestamp()
        key = (
            f"trigger:{item.spec.metadata.id}:{trigger_id}:{origin}:{int(slot * 1000)}"
        )
        env = self.make_envelope(
            item, slot, origin=origin, idempotency_key=key, metadata=metadata
        )
        return await self._fire_item(item, slot, now_dt, envelope=env)
