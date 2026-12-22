"""What a run changes in data/events.json: additions, changes, absences, the archive.

The stored events and the events of the run are compared by uid:

* an event of the run that is not stored yet is added;
* a stored event that the run delivered again takes the new values. When
  anything a reader can see has changed, ``sequence`` goes up by one and
  ``last_changed`` becomes the time of the run; both feed the calendar
  files, so a subscriber's client notices the update. Internal values (the
  source keys, how the fields were found, the score behind a pick) do not
  count as a change. A stored all-day meeting that the run delivers only
  as the hours of fewer of its days keeps its days, its type and its
  title, as de-duplication merges the two: the source of the whole days
  no longer lists it (a page drops a meeting once it has begun, and an
  entry of the registry goes once a source lists the meeting), and the
  hours are one of its days, not the meeting. For the same reason a
  source that turns its own all-day meeting into the hours of some of
  its days is not followed. This holds in every later run too, for as
  long as the listing that is left gives hours of at least
  ``MEETING_MIN_TIMED_HOURS`` hours within fewer of those days: a new
  title or type of it, or such hours moved or cut within the days, are
  not followed, while hours over every day or beyond the days, shorter
  hours or hours without an end are. Wrong days are corrected in the
  listing of the whole days, which the run then delivers merged with the
  hours;
* unless the stored event also came from a source that says nothing in
  this run (below) and whose listing the run did not deliver for it. The
  event of the run is then only part of the talk: one source of a merged
  event failed, and what the others list (a "TBA" title, no place, other
  fields) is not news. The stored event stands in for the listing that is
  missing: it keeps everything a reader sees and its keys, takes up the
  new keys of the run and is no longer missing. Only what a listing of
  the run states as a fact goes through, as a change: a new time (start,
  end, all day), a cancellation, and a talk that is on again after it was
  cancelled. A listing that gives no end states none: with the same start
  and all day, the stored end stays; a new start or all day takes the time
  of the listing as a whole, with or without an end. Nor does a listing
  that gives the hours of one or more days of a stored all-day meeting,
  or the whole days of a meeting stored with its hours, and adds no day
  to it (``seminars.pipeline.dedup.within_meeting_days``): it is the
  meeting as one of its sources lists it. When the source is back, its
  listing and the others make the event again. The same holds for a talk
  that has started, both by its stored start and by that of the run, when
  a source that was read in full no longer lists it: pages drop talks once
  they are over. A listing that the run delivered as another event is not
  missing;
* a stored event that the run did not deliver is handled by what is known
  about it:

  - it ended before the window starts (an event without an end: it
    started before the window): it moves to the archive. A meeting of
    several weeks that is still running stays;
  - every source it came from is disabled or no longer configured, and it
    has started already: it moves to the archive as well, now;
  - the run itself excluded it (a filter rule, out of scope): it is
    removed at once;
  - every source it came from is disabled or no longer configured (and
    it lies ahead): it is removed at once, like the events of a deleted
    source, cancelled or not;
  - it has started already, or it is cancelled: it stays as it is. Pages
    drop talks once they are over, and a cancelled talk is kept until
    its time has passed;
  - every source it came from was healthy in this run: ``missing_runs``
    goes up by one, and at ``events.delete_after_missing_runs`` the event
    is removed;
  - otherwise nothing is concluded.

A source says nothing about its events in a run when it is configured and
enabled but not healthy: it failed, delivered no event, was not part of
the run (``--source``), or was not read in full (``healthy_sources`` holds
only the ones that were). A source that is disabled or removed from the
configuration is no source any more: its keys are dropped from the stored
events, and an event is judged by the sources it has left.

Everything counts runs, never days, so a run that was skipped changes
nothing.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from seminars.models import Event, TimeWindow
from seminars.pipeline.dedup import day_span, within_meeting_days
from seminars.pipeline.meetings import has_not_ended_before

UNTRACKED_FIELDS: Final = frozenset(
    {
        "uid",
        "first_seen",
        "last_changed",
        "missing_runs",
        "sequence",
        "picks_score",
        "field_tag_method",
        "extraction",
        "source_ids",
    }
)
"""Fields whose change is not a change a reader can see."""

TRACKED_FIELDS: Final = frozenset(Event.model_fields) - UNTRACKED_FIELDS

TIME_FIELDS: Final = ("start", "end", "all_day")
"""The time of a talk, which a partial listing changes like a full one."""


@dataclass(frozen=True)
class Reconciled:
    """The stored events after a run, and what happened on the way."""

    events: tuple[Event, ...] = ()  # sorted by uid
    archived: tuple[Event, ...] = ()  # sorted by uid
    added: int = 0
    changed: int = 0
    missing: int = 0  # future events the run did not deliver and that are still stored
    removed: int = 0


def visible_content(event: Event) -> dict[str, Any]:
    """The values of ``event`` whose change is an update for subscribers."""
    return event.model_dump(mode="json", include=set(TRACKED_FIELDS))


def _source_of(key: str) -> str:
    return key.partition(":")[0]


@dataclass(frozen=True)
class _Sources:
    """What the sources of a run say: who was healthy, who is configured at all."""

    healthy: frozenset[str]
    enabled: frozenset[str] | None  # None: every source is

    def retired(self, key: str) -> bool:
        """Whether ``key`` belongs to a source that is disabled or removed."""
        return self.enabled is not None and _source_of(key) not in self.enabled

    def silent(self, source_id: str) -> bool:
        """Whether a configured source says nothing about its events in this run."""
        return source_id not in self.healthy and (self.enabled is None or source_id in self.enabled)

    def live_keys(self, event: Event) -> list[str]:
        return [key for key in event.source_ids if not self.retired(key)]


def _as_days_of(stored: Event, fresh: Event) -> Event:
    """``fresh`` as a listing of some days of the stored all-day meeting (see the module).

    When ``stored`` is an all-day meeting and ``fresh`` gives the hours of
    fewer of its days (``within_meeting_days``), the result is ``fresh``
    with the days, the type and the title of ``stored``; otherwise ``fresh``.
    The result is stored, so the next run finds the same all-day meeting
    and keeps its days against the same listing again.
    """
    if not (
        stored.all_day
        and stored.is_meeting
        and within_meeting_days(fresh, stored)
        and day_span(fresh) != day_span(stored)
    ):
        return fresh
    return fresh.evolve(
        start=stored.start,
        end=stored.end,
        all_day=True,
        event_type=stored.event_type,
        title=stored.title,
    )


def _bookkept(stored: Event, fresh: Event, now: datetime) -> tuple[Event, bool]:
    """``fresh`` with the bookkeeping of its stored self; True when it changed."""
    fresh = _as_days_of(stored, fresh)
    changed = visible_content(stored) != visible_content(fresh)
    updated = fresh.evolve(
        first_seen=stored.first_seen,
        last_changed=now if changed else stored.last_changed,
        sequence=stored.sequence + int(changed),
        missing_runs=0,
    )
    return updated, changed


def _new_time(stored: Event, fresh: Event) -> bool:
    """Whether a partial listing states a time other than the stored one.

    A new start or all day is a new time; so is an end the listing gives
    that differs. A listing without an end says nothing about the end, and
    a listing of the whole days or the hours of the stored meeting that
    adds no day to it (``within_meeting_days``) states no new time either.
    """
    if within_meeting_days(fresh, stored):
        return False
    if (stored.start, stored.all_day) != (fresh.start, fresh.all_day):
        return True
    return fresh.end is not None and fresh.end != stored.end


def _asserted(stored: Event, fresh: Event) -> dict[str, Any]:
    """What a partial listing says that differs from the stored event and goes through.

    That is its time (``TIME_FIELDS``, taken together, see ``_new_time``)
    and whether the talk is cancelled or on again.
    """
    changes: dict[str, Any] = {}
    if _new_time(stored, fresh):
        changes.update({name: getattr(fresh, name) for name in TIME_FIELDS})
    if (stored.status == "cancelled") != (fresh.status == "cancelled"):
        changes["status"] = fresh.status
    return changes


def _stand_in(
    stored: Event, fresh: Event, missing: Sequence[str], now: datetime
) -> tuple[Event, bool]:
    """The stored event in place of a partial listing (see the module docstring)."""
    keys = sorted({*fresh.source_ids, *missing})
    changes = _asserted(stored, fresh)
    event = stored.evolve(source_ids=keys, missing_runs=0, **changes)
    if not changes:
        return event, False
    return event.evolve(last_changed=now, sequence=stored.sequence + 1), True


def _delivered(
    stored: Event | None, fresh: Event, now: datetime, sources: _Sources, listed: Collection[str]
) -> tuple[Event, bool]:
    """The event of the run as it is stored after the run; True when it changed.

    ``listed`` are the source keys of every event of the run.
    """
    if stored is None:
        return fresh.evolve(first_seen=now, last_changed=now, sequence=0, missing_runs=0), False
    present = {_source_of(key) for key in fresh.source_ids}
    started = stored.start < now and fresh.start < now
    missing = [
        key
        for key in stored.source_ids
        if _source_of(key) not in present
        and (
            sources.silent(_source_of(key))
            or (started and key not in listed and not sources.retired(key))
        )
    ]
    if missing:
        return _stand_in(stored, fresh, missing, now)
    return _bookkept(stored, fresh, now)


def reconcile(
    previous: Sequence[Event],
    fresh: Sequence[Event],
    *,
    now: datetime,
    window: TimeWindow,
    healthy_sources: Collection[str],
    delete_after_missing_runs: int,
    enabled_sources: Collection[str] | None = None,
    excluded_uids: Collection[str] = (),
    absorbed: Mapping[str, str] | None = None,
) -> Reconciled:
    """Bring the stored events up to date with the events of a run.

    ``healthy_sources`` are the ids of the sources that were read in full
    in this run and delivered events. ``enabled_sources`` are the ids of
    every enabled source of the configuration, also those that were not
    part of the run; ``None`` takes every source for enabled.
    ``excluded_uids`` are events the run decided to leave out, and
    ``absorbed`` maps uids that de-duplication merged into another event to
    that event; neither is kept under its old uid.
    """
    moment = now.astimezone(UTC)
    sources = _Sources(
        frozenset(healthy_sources), None if enabled_sources is None else frozenset(enabled_sources)
    )
    stored_by_uid = {event.uid: event for event in previous}
    listed = {key for event in fresh for key in event.source_ids}
    delivered = [
        _delivered(stored_by_uid.get(event.uid), event, moment, sources, listed) for event in fresh
    ]
    fresh_uids = {event.uid for event in fresh}
    kept = [event for event, _ in delivered]
    archived: list[Event] = []
    missing = removed = 0
    for stored in previous:
        if stored.uid in fresh_uids or stored.uid in (absorbed or {}):
            continue
        keys = sources.live_keys(stored)
        current = stored if keys in (stored.source_ids, []) else stored.evolve(source_ids=keys)
        if not has_not_ended_before(stored.start, stored.end, window.start) or (
            not keys and stored.start < moment
        ):
            archived.append(stored)
        elif stored.uid in excluded_uids or not keys:
            removed += 1
        elif stored.start < moment or stored.status == "cancelled":
            kept.append(current)
        elif {_source_of(key) for key in keys} <= sources.healthy:
            if stored.missing_runs + 1 >= delete_after_missing_runs:
                removed += 1
            else:
                kept.append(current.evolve(missing_runs=stored.missing_runs + 1))
                missing += 1
        else:
            kept.append(current)
            missing += 1
    return Reconciled(
        events=tuple(sorted(kept, key=lambda event: event.uid)),
        archived=tuple(sorted(archived, key=lambda event: event.uid)),
        added=sum(event.uid not in stored_by_uid for event in fresh),
        changed=sum(changed for _, changed in delivered),
        missing=missing,
        removed=removed,
    )
