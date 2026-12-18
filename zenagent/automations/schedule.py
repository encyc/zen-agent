"""Automation schedules: six kinds, one rule for finding the next slot.

``next_slot`` is the only time arithmetic in the automations redesign, and it
is calendar-driven rather than period-driven: every kind lists its candidate
local times day by day (cron's ``*/15`` and ``every 7m`` are the same rule),
so intervals align to the clock edge instead of drifting with each round's
finish, and a local time that does not exist (a DST gap) is skipped by the
calendar rather than raising. All arithmetic uses ``time.mktime`` with local
struct times; ``after`` is always a parameter, never the clock.

Five years is the walk limit: a ``monthly last@`` style schedule always lands
within days, so hitting the limit means a schedule that never fires, and
returning ``None`` says so honestly.
"""

from __future__ import annotations

import calendar
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo

from zenagent.i18n import t

__all__ = [
    "SCHEDULE_KINDS",
    "Schedule",
    "parse_schedule",
]

SCHEDULE_KINDS: tuple[str, ...] = (
    "interval",
    "daily",
    "weekly",
    "monthly",
    "once",
    "cron",
)

#: Five years of calendar days is the walk limit for ``next_slot``.
_MAX_DAYS = 366 * 5

#: ``slots_between`` stops counting here: it exists to say "how many rounds
#: were slept through", and a number beyond this is not a better answer than 999.
_MAX_SLOTS = 999

_WEEKDAY_NAMES = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 7}

_EVERY_MIN = re.compile(r"^every (\d+)m(?:in)?$", re.IGNORECASE)
_EVERY_HOUR = re.compile(r"^every (\d+)h(?:our)?(?:@(\d{1,2}))?$", re.IGNORECASE)
_DAILY = re.compile(r"^daily (\d{1,2}):(\d{2})$")
_WEEKLY = re.compile(r"^weekly ([\w,+-]+)@(\d{1,2}):(\d{2})$")
_MONTHLY = re.compile(r"^monthly (last|\d{1,2})@(\d{1,2}):(\d{2})$")
_ONCE = re.compile(r"^once (\d{4})-(\d{2})-(\d{2}) (\d{1,2}):(\d{2})$")
_CRON = re.compile(r"^cron\s+(.*)$", re.IGNORECASE)
_BARE_CRON = re.compile(r"^\S+\s+\S+\s+\S+\s+\S+\s+\S+$")

_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _parse_at(text: str) -> tuple[int, int]:
    match = _HHMM.match(text.strip())
    if match is None:
        raise ValueError(f"bad time {text!r}: expected HH:MM")
    return int(match.group(1)), int(match.group(2))


def _parse_weekdays(raw: str) -> tuple[int, ...]:
    """``mon-fri`` / ``mon,wed,fri`` / ``1-5`` / ``sat,sun`` → 1–7, Monday first."""
    days: set[int] = set()
    for part in raw.split(","):
        part = part.strip().lower()
        if not part:
            raise ValueError(f"empty weekday in {raw!r}")
        if "-" in part:
            lo_text, hi_text = part.split("-", 1)
            lo = _WEEKDAY_NAMES.get(lo_text) or _as_int(lo_text, raw)
            hi = _WEEKDAY_NAMES.get(hi_text) or _as_int(hi_text, raw)
            if lo > hi:
                raise ValueError(f"weekday range {part!r} goes backwards")
            days.update(range(lo, hi + 1))
        else:
            days.add(_WEEKDAY_NAMES.get(part) or _as_int(part, raw))
    if not days <= set(range(1, 8)):
        raise ValueError(f"weekdays must be 1-7 or mon-sun: {raw!r}")
    return tuple(sorted(days))


def _as_int(text: str, context: str) -> int:
    if not text.isdigit():
        raise ValueError(f"bad weekday {text!r} in {context!r}")
    return int(text)


def _parse_cron(
    expr: str,
) -> tuple[set[int], set[int], set[int], set[int], set[int], bool, bool]:
    """A 5-field cron expression → its matching sets.

    Returns ``(minutes, hours, doms, dows, months, dom_wild, dow_wild)``.
    ``0`` and ``7`` both mean Sunday (the parser folds ``7`` into ``0``).
    When both day fields are restricted, standard cron fires when *either*
    matches.
    """

    def field(
        raw: str, *, low: int, high: int, sunday7: bool = False
    ) -> tuple[set[int], bool]:
        values: set[int] = set()
        wild = False
        for part in raw.split(","):
            part = part.strip()
            if not part:
                raise ValueError(f"empty cron field in {raw!r}")
            step = 1
            body = part
            if "/" in part:
                body, step_text = part.split("/", 1)
                if not step_text.isdigit() or int(step_text) < 1:
                    raise ValueError(f"bad cron step in {part!r}")
                step = int(step_text)
            if body == "*":
                lo, hi = low, high
                wild = True
            elif "-" in body:
                lo_text, hi_text = body.split("-", 1)
                lo, hi = int(lo_text), int(hi_text)
            else:
                if not body.lstrip("-").isdigit():
                    raise ValueError(f"bad cron value {body!r} in {raw!r}")
                lo = hi = int(body)
            if hi > high or lo < low or lo > hi:
                raise ValueError(f"cron value out of range in {part!r}")
            values.update(range(lo, hi + 1, step))
            if sunday7 and high in values:
                values.add(0)
            if sunday7 and 0 in values and high == 7:
                values.discard(7)
        return values, wild

    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"cron needs 5 fields, got {len(parts)}: {expr!r}")
    minutes, _mw = field(parts[0], low=0, high=59)
    hours, _hw = field(parts[1], low=0, high=23)
    doms, dom_wild = field(parts[2], low=1, high=31)
    months, _ = field(parts[3], low=1, high=12)
    dows, dow_wild = field(parts[4], low=0, high=7, sunday7=True)
    return minutes, hours, doms, dows, months, dom_wild, dow_wild


def _zone(tz: str | tzinfo | None) -> tzinfo | None:
    if tz is None:
        return None
    if isinstance(tz, str):
        return ZoneInfo(tz) if tz else UTC
    return tz


def _zone_stamp(
    zone: tzinfo, year: int, month: int, day: int, hour: int, minute: int
) -> float | None:
    """A wall-clock time as an epoch, or None when DST skips that wall clock."""
    candidate = datetime(year, month, day, hour, minute, tzinfo=zone)
    stamp = candidate.timestamp()
    roundtrip = datetime.fromtimestamp(stamp, tz=zone)
    if (
        roundtrip.year,
        roundtrip.month,
        roundtrip.day,
        roundtrip.hour,
        roundtrip.minute,
    ) != (year, month, day, hour, minute):
        return None
    return stamp


@dataclass(frozen=True)
class Schedule:
    """When a task runs; one of :data:`SCHEDULE_KINDS`.

    The fields are one union over all kinds — ``every``/``unit``/``at_minute``
    for intervals, ``at`` for clock times, ``days`` for weekdays, ``day`` for
    month days, ``on`` for ``once``, ``expr`` for cron — because the JSON
    round-trip and the UI both want one shape with a ``kind`` discriminator.
    """

    kind: str
    every: int = 0
    unit: str = "minute"
    at_minute: int = 0
    at: str = "09:00"
    days: tuple[int, ...] = ()
    day: int | str = 1
    on: str = ""
    expr: str = ""

    # -- parsing ------------------------------------------------------------

    @classmethod
    def parse(cls, raw: str) -> Schedule:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("schedule must be a non-empty string")
        text = raw.strip()

        every_min = _EVERY_MIN.match(text)
        if every_min is not None:
            count = int(every_min.group(1))
            if count < 1:
                raise ValueError("every must be at least 1")
            return cls(kind="interval", every=count, unit="minute")

        every_hour = _EVERY_HOUR.match(text)
        if every_hour is not None:
            count, at_minute = int(every_hour.group(1)), every_hour.group(2)
            if count < 1 or count > 23:
                raise ValueError("hourly every must be 1-23")
            minute = int(at_minute) if at_minute is not None else 0
            if not 0 <= minute <= 59:
                raise ValueError("the @minute must be 0-59")
            return cls(kind="interval", every=count, unit="hour", at_minute=minute)

        daily = _DAILY.match(text)
        if daily is not None:
            hour, minute = int(daily.group(1)), int(daily.group(2))
            if not 0 <= hour <= 23 or not 0 <= minute <= 59:
                raise ValueError(f"bad time {text!r}")
            return cls(kind="daily", at=f"{hour:02d}:{minute:02d}")

        weekly = _WEEKLY.match(text)
        if weekly is not None:
            days = _parse_weekdays(weekly.group(1))
            if not days:
                raise ValueError(f"weekly needs at least one day: {text!r}")
            hour, minute = _parse_at(f"{weekly.group(2)}:{weekly.group(3)}")
            return cls(kind="weekly", days=days, at=f"{hour:02d}:{minute:02d}")

        monthly = _MONTHLY.match(text)
        if monthly is not None:
            day_text, hour_text, minute_text = monthly.groups()
            hour, minute = _parse_at(f"{hour_text}:{minute_text}")
            if day_text == "last":
                return cls(kind="monthly", day="last", at=f"{hour:02d}:{minute:02d}")
            day_number = int(day_text)
            if not 1 <= day_number <= 28:
                raise ValueError("monthly day must be 1-28 or last")
            return cls(kind="monthly", day=day_number, at=f"{hour:02d}:{minute:02d}")

        once = _ONCE.match(text)
        if once is not None:
            year, month, dom, hour, minute = (int(part) for part in once.groups())
            # mktime silently normalizes month 13 or day 32 into the next
            # valid date; a created task must not silently fire on a
            # different day than the person typed, so validate up front.
            if not 1 <= month <= 12 or not 1 <= dom <= 31:
                raise ValueError(f"invalid date in {text!r}")
            if not 0 <= hour <= 23 or not 0 <= minute <= 59:
                raise ValueError(f"invalid time in {text!r}")
            stamp = time.mktime((year, month, dom, hour, minute, 0, 0, 0, -1))
            return cls(
                kind="once", on=time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))
            )

        cron = _CRON.match(text)
        if cron is not None:
            expr = cron.group(1).strip()
            _parse_cron(
                expr
            )  # a typo'd expression fails at creation, not at the first slot
            return cls(kind="cron", expr=expr)
        if _BARE_CRON.match(text) is not None:
            return cls(kind="cron", expr=text)

        raise ValueError(f"unknown schedule: {raw!r}")

    # -- JSON ---------------------------------------------------------------

    def to_json(self) -> dict:
        if self.kind == "interval":
            return {
                "kind": self.kind,
                "every": self.every,
                "unit": self.unit,
                "at_minute": self.at_minute,
            }
        if self.kind == "weekly":
            return {"kind": self.kind, "days": list(self.days), "at": self.at}
        if self.kind == "monthly":
            return {"kind": self.kind, "day": self.day, "at": self.at}
        if self.kind == "once":
            return {"kind": self.kind, "on": self.on}
        if self.kind == "cron":
            return {"kind": self.kind, "expr": self.expr}
        return {"kind": self.kind, "at": self.at}

    @classmethod
    def from_json(cls, raw: object) -> Schedule:
        if not isinstance(raw, dict):
            raise TypeError("schedule must be an object")
        kind = raw.get("kind")
        if kind == "interval":
            every, unit = raw.get("every"), raw.get("unit", "minute")
            if not isinstance(every, int) or isinstance(every, bool) or every < 1:
                raise ValueError("every must be a positive integer")
            if unit not in ("minute", "hour"):
                raise ValueError(f"unknown interval unit: {unit!r}")
            at_minute = raw.get("at_minute", 0)
            if (
                not isinstance(at_minute, int)
                or isinstance(at_minute, bool)
                or not 0 <= at_minute <= 59
            ):
                raise ValueError("at_minute must be 0-59")
            if unit == "hour" and not 1 <= every <= 23:
                raise ValueError("hourly every must be 1-23")
            return cls(kind="interval", every=every, unit=unit, at_minute=at_minute)
        if kind == "daily":
            hour, minute = _parse_at(str(raw.get("at", "")))
            return cls(kind="daily", at=f"{hour:02d}:{minute:02d}")
        if kind == "weekly":
            days = raw.get("days")
            if not isinstance(days, list) or not days:
                raise ValueError("weekly needs a non-empty days list")
            parsed = tuple(days)
            if not all(
                isinstance(d, int) and not isinstance(d, bool) and 1 <= d <= 7
                for d in parsed
            ):
                raise ValueError("weekly days must be 1-7")
            hour, minute = _parse_at(str(raw.get("at", "")))
            return cls(
                kind="weekly",
                days=tuple(sorted(set(parsed))),
                at=f"{hour:02d}:{minute:02d}",
            )
        if kind == "monthly":
            day = raw.get("day")
            if day != "last" and (
                not isinstance(day, int) or isinstance(day, bool) or not 1 <= day <= 28
            ):
                raise ValueError("monthly day must be 1-28 or last")
            hour, minute = _parse_at(str(raw.get("at", "")))
            return cls(kind="monthly", day=day, at=f"{hour:02d}:{minute:02d}")
        if kind == "once":
            on = raw.get("on")
            if not isinstance(on, str):
                raise ValueError(f"once needs an 'on' datetime: {on!r}")
            # Re-parse (not just regex): parse bounds-checks the date, so a
            # hand-edited 2026-02-31 cannot normalize into March via mktime.
            return Schedule.parse(f"once {on}")
        if kind == "cron":
            expr = raw.get("expr")
            if not isinstance(expr, str) or not expr.strip():
                raise ValueError("cron needs an expr")
            _parse_cron(expr)
            return cls(kind="cron", expr=expr.strip())
        raise ValueError(f"unknown schedule kind: {kind!r}")

    # -- the one rule ---------------------------------------------------------

    def next_slot(
        self, after: float, tz: str | tzinfo | None = None
    ) -> float | None:
        """The first slot strictly after ``after``, or ``None`` when none comes.

        Walks the local calendar day by day from ``after``'s own day, so every
        kind shares one rule and a DST-gap local time is skipped by mktime's
        normalization instead of raising. An explicit tz uses that ZoneInfo
        calendar instead of the host's local time.
        """
        zone = _zone(tz)
        if self.kind == "once":
            parsed = time.strptime(self.on, "%Y-%m-%d %H:%M")
            once_stamp: float | None
            if zone is None:
                once_stamp = time.mktime(parsed)
            else:
                once_stamp = _zone_stamp(
                    zone,
                    parsed.tm_year,
                    parsed.tm_mon,
                    parsed.tm_mday,
                    parsed.tm_hour,
                    parsed.tm_min,
                )
            if once_stamp is None:
                return None
            return once_stamp if once_stamp > after else None
        if self.kind == "cron":
            fields = _parse_cron(self.expr)
        else:
            fields = None
        hour, minute = self._clock()

        if zone is None:
            local_time = time.localtime(after)
            year, month, day = (
                local_time.tm_year,
                local_time.tm_mon,
                local_time.tm_mday,
            )
        else:
            local_dt = datetime.fromtimestamp(after, tz=zone)
            year, month, day = local_dt.year, local_dt.month, local_dt.day
        for _day_index in range(_MAX_DAYS):
            if self._day_matches(year, month, day, fields):
                for candidate in self._times_that_day(
                    year, month, day, hour, minute, fields
                ):
                    stamp: float | None
                    if zone is None:
                        stamp = time.mktime(
                            (year, month, day, candidate[0], candidate[1], 0, 0, 0, -1)
                        )
                    else:
                        stamp = _zone_stamp(
                            zone, year, month, day, candidate[0], candidate[1]
                        )
                    if stamp is not None and stamp > after:
                        return stamp
            year, month, day = _next_day(year, month, day)
        return None

    def slots_between(
        self,
        start: float,
        end: float,
        tz: str | tzinfo | None = None,
    ) -> int:
        """How many slots fall in ``(start, end]``, counted up to 999."""
        count = 0
        cursor = start
        while count < _MAX_SLOTS:
            slot = self.next_slot(cursor, tz)
            if slot is None or slot > end:
                break
            count += 1
            cursor = slot
        return count

    def describe(self) -> str:
        hour, minute = self._clock()
        at = f"{hour:02d}:{minute:02d}"
        if self.kind == "interval":
            if self.unit == "minute":
                return t("automation.schedule.interval_minute", n=self.every)
            return t(
                "automation.schedule.interval_hour",
                n=self.every,
                minute=f"{self.at_minute:02d}",
            )
        if self.kind == "daily":
            return t("automation.schedule.daily", at=at)
        if self.kind == "weekly":
            return t("automation.schedule.weekly", days=_days_text(self.days), at=at)
        if self.kind == "monthly":
            if self.day == "last":
                return t("automation.schedule.monthly_last", at=at)
            return t("automation.schedule.monthly", day=self.day, at=at)
        if self.kind == "once":
            return t("automation.schedule.once", at=self.on)
        return t("automation.schedule.cron", expr=self.expr)

    # -- internals -----------------------------------------------------------

    def _clock(self) -> tuple[int, int]:
        """The ``(hour, minute)`` this kind fires at; intervals use it lazily."""
        if self.kind in ("daily", "weekly", "monthly"):
            hour, minute = _parse_at(self.at)
            return hour, minute
        return 0, 0

    def _day_matches(self, year: int, month: int, day: int, fields) -> bool:
        if self.kind in ("interval", "daily"):
            return True
        if self.kind == "weekly":
            return calendar.weekday(year, month, day) + 1 in self.days
        if self.kind == "monthly":
            if self.day == "last":
                return day == _last_day_of(year, month)
            return day == self.day
        if self.kind == "cron":
            _minutes, _hours, doms, dows, months, dom_wild, dow_wild = fields
            if month not in months:
                return False
            weekday = calendar.weekday(year, month, day)
            # cron's weekday is 0/7=Sunday … 6=Saturday; tm_wday is
            # 0=Monday … 6=Sunday. The field parser already folds 7 into 0.
            cron_weekday = (weekday + 1) % 7
            dom_hit = day in doms
            dow_hit = cron_weekday in dows
            if dom_wild and dow_wild:
                return True
            if dom_wild:
                return dow_hit
            if dow_wild:
                return dom_hit
            return dom_hit or dow_hit
        return False

    def _times_that_day(self, year, month, day, hour, minute, fields):
        """That day's candidate ``(hour, minute)`` pairs, ascending."""
        if self.kind == "interval":
            if self.unit == "minute":
                return [
                    (h, m) for h in range(24) for m in range(60) if m % self.every == 0
                ]
            return [(h, self.at_minute) for h in range(24) if h % self.every == 0]
        if self.kind == "cron":
            minutes, hours, _doms, _dows, _months, _dw, _ww = fields
            return sorted((h, m) for h in sorted(hours) for m in sorted(minutes))
        return [(hour, minute)]


def _next_day(year: int, month: int, day: int) -> tuple[int, int, int]:
    if day < _last_day_of(year, month):
        return year, month, day + 1
    if month < 12:
        return year, month + 1, 1
    return year + 1, 1, 1


def _last_day_of(year: int, month: int) -> int:
    """The month's length, by the calendar.

    Clock diffs (next month's first noon minus this one's) are wrong in DST
    zones: the spring month is 31 days minus one hour, and flooring by 86400
    turns it into 30 — `_next_day` would then treat the 30th as month-end and
    silently skip the 31st, once a year, for every schedule kind.
    """
    return calendar.monthrange(year, month)[1]


def _days_text(days: tuple[int, ...]) -> str:
    names = {1: "mon", 2: "tue", 3: "wed", 4: "thu", 5: "fri", 6: "sat", 7: "sun"}
    return ",".join(names[day] for day in days)


#: Alias for the CLI and the agent tools, which read better without the class.
parse_schedule = Schedule.parse
