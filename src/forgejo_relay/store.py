"""In-memory open-PR state, revisions, replay ring and fencing.

Every method runs on the event loop and never awaits, so each call is atomic
with respect to every other request and background task.
"""

from __future__ import annotations

import asyncio
import secrets
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .clock import Clock, iso_utc
from .model import changed_fields, public_view

Key = tuple[int, int]  # (repo_id, number)

RING_SIZE = 4096
SUBSCRIBER_QUEUE = 1024
TOMBSTONE_TTL_S = 600.0

REMOVAL_REASONS = ("merged", "closed", "not_found", "repo_deleted", "absent_in_resync")


@dataclass
class Event:
    type: str
    revision: int
    data: dict[str, Any]


@dataclass(eq=False)
class Subscriber:
    queue: asyncio.Queue[Event] = field(default_factory=lambda: asyncio.Queue(SUBSCRIBER_QUEUE))
    overflowed: bool = False


@dataclass
class _Stored:
    record: dict[str, Any]
    seq: int


class Store:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.epoch = secrets.token_hex(8)
        self.revision = 0
        self.ready = False
        self._records: dict[Key, _Stored] = {}
        self._tombstones: dict[Key, tuple[int, float]] = {}
        self.ring: deque[Event] = deque(maxlen=RING_SIZE)
        self.subscribers: set[Subscriber] = set()
        self.stale_observations = 0

    # ----- reads -------------------------------------------------------------

    def keys(self) -> list[Key]:
        return list(self._records)

    def get(self, key: Key) -> dict[str, Any] | None:
        stored = self._records.get(key)
        return stored.record if stored else None

    def records(self) -> list[dict[str, Any]]:
        out = [stored.record for stored in self._records.values()]
        out.sort(key=lambda record: (record["repo_full_name"].casefold(), record["number"]))
        return out

    def records_of_repo(self, repo_id: int) -> list[dict[str, Any]]:
        return [s.record for key, s in self._records.items() if key[0] == repo_id]

    def __len__(self) -> int:
        return len(self._records)

    # ----- writes ------------------------------------------------------------

    def upsert(self, record: dict[str, Any], seq: int, cause: dict[str, Any]) -> bool:
        key: Key = (record["repo_id"], record["number"])
        stored = self._records.get(key)
        if stored is not None and seq <= stored.seq:
            self.stale_observations += 1
            return False
        tomb = self._tombstones.get(key)
        if tomb is not None:
            if seq <= tomb[0]:
                self.stale_observations += 1
                return False
            del self._tombstones[key]
        if stored is not None and stored.record == record:
            stored.seq = seq
            return False
        old = stored.record if stored is not None else None
        self._records[key] = _Stored(record=record, seq=seq)
        self.emit(
            "pull.upserted",
            {
                "change": "created" if old is None else "updated",
                "changed_fields": changed_fields(old, record),
                "cause": cause,
                "pull": public_view(record, include_body=False),
            },
        )
        return True

    def remove(self, key: Key, seq: int, reason: str, cause: dict[str, Any]) -> bool:
        assert reason in REMOVAL_REASONS, reason
        stored = self._records.get(key)
        if stored is None:
            tomb = self._tombstones.get(key)
            if tomb is None or seq > tomb[0]:
                self._tombstones[key] = (seq, self.clock.monotonic())
            return False
        if seq <= stored.seq:
            self.stale_observations += 1
            return False
        del self._records[key]
        self._tombstones[key] = (seq, self.clock.monotonic())
        record = stored.record
        self.emit(
            "pull.removed",
            {
                "key": record["key"],
                "owner": record["owner"],
                "repo": record["repo"],
                "repo_id": record["repo_id"],
                "number": record["number"],
                "reason": reason,
                "cause": cause,
            },
        )
        return True

    def remove_repo(self, repo_id: int, seq: int, reason: str, cause: dict[str, Any]) -> int:
        removed = 0
        for key in [key for key in self._records if key[0] == repo_id]:
            removed += self.remove(key, seq, reason, cause)
        return removed

    def purge_tombstones(self) -> None:
        cutoff = self.clock.monotonic() - TOMBSTONE_TTL_S
        for key in [key for key, (_, ts) in self._tombstones.items() if ts < cutoff]:
            del self._tombstones[key]

    # ----- events ------------------------------------------------------------

    def emit(self, event_type: str, data: dict[str, Any]) -> Event | None:
        if not self.ready:
            return None
        self.revision += 1
        payload = {
            "type": event_type,
            "epoch": self.epoch,
            "revision": self.revision,
            "at": iso_utc(self.clock.now_utc()),
            **data,
        }
        event = Event(type=event_type, revision=self.revision, data=payload)
        self.ring.append(event)
        for subscriber in list(self.subscribers):
            if subscriber.overflowed:
                continue
            try:
                subscriber.queue.put_nowait(event)
            except asyncio.QueueFull:
                # The stream generator sees the flag on its next wake-up and
                # ends the stream with resync.required (client_too_slow).
                subscriber.overflowed = True
        return event

    def mark_ready(self) -> None:
        self.revision = 0
        self.ready = True

    def replay_decision(self, last_event_id: str | None) -> tuple[str, list[Event]]:
        """Return (outcome, events). outcome: live|replay|<resync.required reason>."""
        if last_event_id is None:
            return "live", []
        epoch, sep, rev_text = last_event_id.partition(":")
        if (
            not sep
            or len(epoch) != 16
            or any(ch not in "0123456789abcdef" for ch in epoch)
            or not _is_revision(rev_text)
        ):
            return "invalid_last_event_id", []
        if epoch != self.epoch:
            return "epoch_mismatch", []
        last = int(rev_text)
        current = self.revision
        r_min = self.ring[0].revision if self.ring else current + 1
        if last == current:
            return "live", []
        if r_min - 1 <= last < current:
            return "replay", [event for event in self.ring if event.revision > last]
        return "not_replayable", []


def _is_revision(text: str) -> bool:
    if not text or len(text) > 16 or not text.isdigit() or not text.isascii():
        return False
    return text == "0" or text[0] != "0"
